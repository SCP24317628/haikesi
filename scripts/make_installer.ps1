[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BuildDirectory,
    [string]$InnoCompiler = ''
)

$ErrorActionPreference = 'Stop'
$BuildDirectory = (Resolve-Path -LiteralPath $BuildDirectory).Path
$app = Join-Path $BuildDirectory 'portable\Haikesi'
$archive = Join-Path $BuildDirectory 'archives'
$exe = Get-Item -LiteralPath (Join-Path $app 'Haikesi.exe')
$version = $exe.VersionInfo.ProductVersion
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Expected a release version' }
$zip = Join-Path $archive "Haikesi-$version-win-x64.zip"
$hash = (Get-FileHash -LiteralPath $zip).Hash
foreach ($check in 'archive','portable-matrix') {
    $result = Get-Content -LiteralPath (Join-Path $BuildDirectory "verification\$check.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    if (!$result.passed -or $hash -ne $result.archive_sha256 -or $version -ne $result.version) {
        throw "Required distribution check did not pass: $check"
    }
}
if (!$InnoCompiler) {
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $InnoCompiler = @($command.Source, "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
                      "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") |
        Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
}
if (!$InnoCompiler) { throw 'Install Inno Setup 6.7 or specify -InnoCompiler with the path to ISCC.exe.' }
$compiler = (Resolve-Path -LiteralPath $InnoCompiler).Path
$setup = Join-Path $archive 'Haikesi-Setup.exe'
if (Test-Path -LiteralPath $setup) { throw 'Setup output already exists. Choose a fresh build directory.' }

# Use the exact ZIP that passed integrity and isolated profile checks.
$source = Join-Path $BuildDirectory 'installer-input'
if (Test-Path -LiteralPath $source) { throw 'Installer staging directory already exists.' }
[IO.Compression.ZipFile]::ExtractToDirectory($zip, $source)
$staged = Join-Path $source "Haikesi-$version-win-x64"
$script = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\packaging\Haikesi.iss')).Path
& $compiler '/Q' "/DAppVersion=$version" "/DAppSource=$staged" "/O$archive" $script
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $setup)) { throw 'Installer compilation failed' }
$info = (Get-Item -LiteralPath $setup).VersionInfo
$numericVersion = @($info.ProductMajorPart, $info.ProductMinorPart, $info.ProductBuildPart, $info.ProductPrivatePart) -join '.'
if ($numericVersion -ne "$version.0" -or $info.ProductVersion.Trim() -ne "$version.0") {
    throw 'Installer version mismatch'
}
$digest = (Get-FileHash -LiteralPath $setup).Hash.ToLowerInvariant()
$manifest = Join-Path $archive 'DELIVERY.json'
$delivery = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
$delivery.archives += [ordered]@{file='Haikesi-Setup.exe'; bytes=(Get-Item -LiteralPath $setup).Length; sha256=$digest}
$delivery | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $manifest -Encoding utf8
Add-Content -LiteralPath (Join-Path $archive 'SHA256SUMS.txt') -Value "$digest  Haikesi-Setup.exe" -Encoding ascii
Write-Output "Installer: $setup ($digest)"
