[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Installer,
    [Parameter(Mandatory=$true)][ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')][string]$Version,
    [Parameter(Mandatory=$true)][string]$BucketUri,
    [Parameter(Mandatory=$true)][string]$PublicBaseUrl,
    [string]$CosCli = 'coscli',
    [string]$CosConfigPath = '',
    [string]$ReleaseUrl = ''
)

$ErrorActionPreference = 'Stop'
$installerPath = [IO.Path]::GetFullPath($Installer)
if (-not (Test-Path -LiteralPath $installerPath -PathType Leaf)) { throw "Installer not found: $installerPath" }
$file = Get-Item -LiteralPath $installerPath
if ($file.Name -ne 'Haikesi-Setup.exe') { throw 'Installer must be named Haikesi-Setup.exe' }
$hash = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
$base = $PublicBaseUrl.TrimEnd('/')
$assetUrl = "$base/v$Version/Haikesi-Setup.exe"
if (-not ([Uri]$assetUrl).IsAbsoluteUri -or ([Uri]$assetUrl).Scheme -ne 'https') { throw 'PublicBaseUrl must produce an HTTPS URL' }
$manifest = [ordered]@{
    schema = 1
    version = $Version
    filename = 'Haikesi-Setup.exe'
    size = [int64]$file.Length
    sha256 = $hash
    download = $assetUrl
    release = $(if ($ReleaseUrl) { $ReleaseUrl } else { "https://github.com/SCP24317628/haikesi/releases/tag/v$Version" })
}
$temp = Join-Path ([IO.Path]::GetTempPath()) ("haikesi-manifest-$Version.json")
$cosArgs = @()
if ($CosConfigPath) {
    $configPath = [IO.Path]::GetFullPath($CosConfigPath)
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) { throw "COS config not found: $configPath" }
    $cosArgs += @('-c', $configPath)
}
try {
    [IO.File]::WriteAllText($temp, ($manifest | ConvertTo-Json -Depth 3), [Text.UTF8Encoding]::new($false))
    $remoteDir = "$($BucketUri.TrimEnd('/'))/haikesi/v$Version"
    & $CosCli @cosArgs cp $installerPath "$remoteDir/Haikesi-Setup.exe"
    if ($LASTEXITCODE -ne 0) { throw 'coscli failed to upload the installer' }
    & $CosCli @cosArgs cp $temp "$($BucketUri.TrimEnd('/'))/haikesi/latest.json"
    if ($LASTEXITCODE -ne 0) { throw 'coscli failed to upload latest.json' }
    Write-Output ($manifest | ConvertTo-Json -Depth 3)
}
finally {
    Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
}
