[CmdletBinding()]
param(
    [string]$Python = '',
    [string]$OutputDirectory = '',
    [switch]$Installer,
    [string]$InnoCompiler = '',
    [switch]$SingleFile,
    [switch]$ValidateOnly,
    [switch]$ResumeBuild
)

$ErrorActionPreference = 'Stop'
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if (-not $Python) { $Python = Join-Path $projectRoot '.venv\Scripts\python.exe' }
$Python = [System.IO.Path]::GetFullPath($Python)
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Python environment missing. Install Python 3.13.18 x64, create .venv, and run uv pip sync --python .venv/Scripts/python.exe requirements.lock.'
}
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $projectRoot ('delivery\' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
$outputRoot = [System.IO.Path]::GetFullPath($OutputDirectory)
# Each build has an isolated destination. Existing releases are never deleted.
if ((Test-Path -LiteralPath $outputRoot) -and (Get-ChildItem -LiteralPath $outputRoot -Force | Select-Object -First 1)) {
    if (-not $ResumeBuild -or -not (Test-Path -LiteralPath (Join-Path $outputRoot 'verification\tests.xml')) -or
        -not (Test-Path -LiteralPath (Join-Path $outputRoot 'portable\Haikesi\Haikesi.exe'))) {
        throw "Output directory is not empty; -ResumeBuild is only valid for a previously verified build: $outputRoot"
    }
    if (Get-ChildItem -LiteralPath (Join-Path $outputRoot 'archives') -Filter '*.zip' -ErrorAction SilentlyContinue) {
        throw 'Existing release archives are preserved. Choose a new output directory.'
    }
}
New-Item -ItemType Directory -Path $outputRoot -Force | Out-Null
$evidence = Join-Path $outputRoot 'verification'
New-Item -ItemType Directory -Path $evidence -Force | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:UV_CACHE_DIR = Join-Path (Split-Path $projectRoot -Parent) 'tools\uv-cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path (Split-Path $projectRoot -Parent) 'tools\python'

function Invoke-PythonChecked {
    param([string[]]$Arguments)
    & $Python @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python step failed ($LASTEXITCODE): $($Arguments -join ' ')" }
}

Push-Location $projectRoot
try {
    $check = @'
import importlib.metadata as m
import platform,sys
from pathlib import Path
if sys.version_info[:3] != (3,13,18) or platform.architecture()[0] != '64bit':
    raise SystemExit('Build requires validated Python 3.13.18 x64')
expected = dict(line.strip().split('==',1) for line in Path('requirements.lock').read_text(encoding='utf-8').splitlines() if line.strip() and not line.startswith('#'))
for name, version in expected.items():
    if m.version(name) != version: raise SystemExit('Dependency version differs from lock: '+name)
actual = {d.metadata['Name'].lower().replace('_','-') for d in m.distributions()}
if 'opencv-python' in actual: raise SystemExit('Remove duplicate opencv-python; reinstall the locked headless wheel')
print('Validated Python and all '+str(len(expected))+' locked dependencies')
'@
    Invoke-PythonChecked -Arguments @('-c', $check)
    Invoke-PythonChecked -Arguments @('scripts\collect_licenses.py')
    Invoke-PythonChecked -Arguments @('-m', 'pytest', 'tests', '-q', '--junitxml', (Join-Path $evidence 'tests.xml'))
    Invoke-PythonChecked -Arguments @('-m', 'haikesi', '--self-test', (Join-Path $evidence 'source-self-test.json'), '--smoke-test', (Join-Path $evidence 'source-ui.png'))
    if ($ValidateOnly) {
        Write-Output "Validation complete: $evidence"
        return
    }
    $work = Join-Path $outputRoot 'build-work'
    $dist = Join-Path $outputRoot 'portable'
    Invoke-PythonChecked -Arguments @('-m', 'PyInstaller', '--noconfirm', '--clean', '--workpath', $work, '--distpath', $dist, 'packaging\Haikesi.spec')
    $appDirectory = Join-Path $dist 'Haikesi'
    $executable = Join-Path $appDirectory 'Haikesi.exe'
    $frozenReport = Join-Path $evidence 'exe-self-test.json'
    $frozenImage = Join-Path $evidence 'exe-ui.png'
    $startInfo = [System.Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $executable
    $startInfo.WorkingDirectory = $appDirectory
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    foreach ($argument in @('--self-test', $frozenReport, '--smoke-test', $frozenImage)) {
        [void]$startInfo.ArgumentList.Add($argument)
    }
    $process = [System.Diagnostics.Process]::Start($startInfo)
    if (-not $process.WaitForExit(90000)) {
        Stop-Process -Id $process.Id
        throw 'Packaged offline self-test timed out (90 seconds)'
    }
    $process.Refresh()
    if ($process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $frozenReport)) {
        throw 'Packaged offline self-test failed. Inspect verification/exe-self-test.json if present.'
    }
    $result = Get-Content -LiteralPath $frozenReport -Raw | ConvertFrom-Json
    if (-not $result.passed -or -not $result.frozen) { throw 'Packaged self-test did not confirm a frozen offline run' }
    Invoke-PythonChecked -Arguments @('scripts\check_packaged_startup.py', '--exe', $executable, '--output', (Join-Path $evidence 'exe-normal-startup.json'))
    if ($SingleFile) {
        $singleDir = Join-Path $outputRoot 'single'
        Invoke-PythonChecked -Arguments @('-m', 'PyInstaller', '--noconfirm', '--clean', '--workpath', (Join-Path $outputRoot 'single-work'), '--distpath', $singleDir, 'packaging\Haikesi.spec', '--', '--single')
        $singleExe = Join-Path $singleDir 'Haikesi.exe'
        Invoke-PythonChecked -Arguments @('scripts\check_single_exe.py', '--exe', $singleExe, '--output', (Join-Path $evidence 'single-exe.json'))
        Write-Output "Standalone executable: $singleExe"
    }
    Invoke-PythonChecked -Arguments @('scripts\package_release.py', '--app', $appDirectory, '--output', (Join-Path $outputRoot 'archives'), '--verification', $evidence)
    $portableZip = (Get-ChildItem -LiteralPath (Join-Path $outputRoot 'archives') -Filter '*-win-x64.zip' -File).FullName
    Invoke-PythonChecked -Arguments @('scripts\check_archive.py', '--archive', $portableZip, '--output', (Join-Path $evidence 'archive.json'))
    Invoke-PythonChecked -Arguments @('scripts\check_portable_matrix.py', '--archive', $portableZip, '--output', (Join-Path $evidence 'portable-matrix.json'))
    if ($Installer) {
        & "$PSScriptRoot\make_installer.ps1" -BuildDirectory $outputRoot -InnoCompiler $InnoCompiler
    }
    Write-Output "Delivery archives: $(Join-Path $outputRoot 'archives')"
    Write-Output "Validation evidence: $evidence"
}
finally {
    Pop-Location
}
