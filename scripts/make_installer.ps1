[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BuildDirectory,
    [string]$InnoCompiler = '',
    [string]$SigningThumbprint = $env:HAIKESI_SIGNING_THUMBPRINT
)

$ErrorActionPreference = 'Stop'
$certificate = $null
if ($SigningThumbprint) {
    if ($SigningThumbprint -notmatch '^[a-fA-F0-9]{40}$') {
        throw 'Provide the 40-character thumbprint of a trusted CurrentUser code-signing certificate.'
    }
    $certificate = Get-ChildItem -LiteralPath 'Cert:\CurrentUser\My' -CodeSigningCert |
        Where-Object { $_.Thumbprint -eq $SigningThumbprint } | Select-Object -First 1
    if (!$certificate -or !$certificate.HasPrivateKey -or !$certificate.Verify() -or
        $certificate.NotBefore -gt (Get-Date) -or $certificate.NotAfter -le (Get-Date)) {
        throw 'The requested trusted code-signing certificate with a private key is unavailable or expired.'
    }
}

function Set-HaikesiReleaseSignature {
    param([Parameter(Mandatory)][string]$File)
    $signed = Set-AuthenticodeSignature -LiteralPath $File -Certificate $certificate -HashAlgorithm SHA256
    $verified = Get-AuthenticodeSignature -LiteralPath $File
    if ($signed.Status -ne 'Valid' -or $verified.Status -ne 'Valid' -or
        $verified.SignerCertificate.Thumbprint -ne $SigningThumbprint) {
        throw "Failed to verify the requested Authenticode signature: $File"
    }
}

$BuildDirectory = (Resolve-Path -LiteralPath $BuildDirectory).Path
$app = Join-Path $BuildDirectory 'portable\Haikesi'
$archive = Join-Path $BuildDirectory 'archives'
$exe = Get-Item -LiteralPath (Join-Path $app 'Haikesi.exe')
$version = $exe.VersionInfo.ProductVersion
if ($version -cnotmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[1-9][0-9]*)?$') { throw 'Expected a release version' }
$zip = Join-Path $archive "Haikesi-$version-win-x64.zip"
$hash = (Get-FileHash -LiteralPath $zip).Hash
foreach ($check in 'archive','portable-matrix') {
    $result = Get-Content -LiteralPath (Join-Path $BuildDirectory "verification\$check.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    if (!$result.passed -or $hash -ne $result.archive_sha256 -or $version -ne $result.version) {
        throw "Required distribution check did not pass: $check"
    }
    if ($check -eq 'archive') {
        # Already validated against the release number by check_archive.py.
        $windowsVersion = $result.file_version
        if ($windowsVersion -notmatch '^[0-9]{1,5}(\.[0-9]{1,5}){3}$') { throw 'Invalid Windows version' }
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
$stagedExe = Join-Path $staged 'Haikesi.exe'
$appInfo = (Get-Item -LiteralPath $stagedExe).VersionInfo
$appFixed = @($appInfo.FileMajorPart, $appInfo.FileMinorPart, $appInfo.FileBuildPart, $appInfo.FilePrivatePart) -join '.'
if ($appInfo.ProductVersion -cne $version -or $appInfo.FileVersion -cne $version -or $appFixed -ne $windowsVersion) {
    throw 'Staged executable version mismatch'
}
if ($certificate) {
    # Only sign the installation copy. The verified portable ZIP stays unchanged.
    $inventory = Join-Path $staged '_internal\FILES.sha256'
    $rows = [IO.File]::ReadAllLines($inventory)
    $oldEntry = (Get-FileHash -LiteralPath $stagedExe).Hash.ToLowerInvariant() + '  Haikesi.exe'
    $index = [Array]::IndexOf($rows, $oldEntry)
    if ($index -lt 0) { throw 'The staged executable does not match its verified file inventory.' }
    Set-HaikesiReleaseSignature -File $stagedExe
    $rows[$index] = (Get-FileHash -LiteralPath $stagedExe).Hash.ToLowerInvariant() + '  Haikesi.exe'
    [IO.File]::WriteAllLines($inventory, $rows, [Text.UTF8Encoding]::new($false))
} else {
    Write-Output 'No signing certificate requested. Building an unsigned installer.'
}
$script = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\packaging\Haikesi.iss')).Path
& $compiler '/Q' "/DAppVersion=$version" "/DWindowsVersion=$windowsVersion" "/DAppSource=$staged" "/O$archive" $script
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $setup)) { throw 'Installer compilation failed' }
if ($certificate) { Set-HaikesiReleaseSignature -File $setup }
$info = (Get-Item -LiteralPath $setup).VersionInfo
$numericVersion = @($info.ProductMajorPart, $info.ProductMinorPart, $info.ProductBuildPart, $info.ProductPrivatePart) -join '.'
$fileVersion = @($info.FileMajorPart, $info.FileMinorPart, $info.FileBuildPart, $info.FilePrivatePart) -join '.'
if ($numericVersion -ne $windowsVersion -or $info.ProductVersion.Trim() -cne $version) {
    throw 'Installer version mismatch'
}
$digest = (Get-FileHash -LiteralPath $setup).Hash.ToLowerInvariant()
$manifest = Join-Path $archive 'DELIVERY.json'
$delivery = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
$delivery.archives += [ordered]@{file='Haikesi-Setup.exe'; bytes=(Get-Item -LiteralPath $setup).Length; sha256=$digest; signed=[bool]$certificate}
$payloadFiles = Get-ChildItem -LiteralPath $archive -Filter 'Haikesi-Setup-*.bin' -File -ErrorAction SilentlyContinue
foreach ($payload in $payloadFiles) {
    $payloadDigest = (Get-FileHash -LiteralPath $payload.FullName).Hash.ToLowerInvariant()
    $delivery.archives += [ordered]@{file=$payload.Name; bytes=$payload.Length; sha256=$payloadDigest; signed=$false}
}
$delivery | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $manifest -Encoding utf8
Add-Content -LiteralPath (Join-Path $archive 'SHA256SUMS.txt') -Value "$digest  Haikesi-Setup.exe" -Encoding ascii
foreach ($payload in $payloadFiles) {
    $payloadDigest = (Get-FileHash -LiteralPath $payload.FullName).Hash.ToLowerInvariant()
    Add-Content -LiteralPath (Join-Path $archive 'SHA256SUMS.txt') -Value "$payloadDigest  $($payload.Name)" -Encoding ascii
}
Write-Output "Installer: $setup ($digest)"
