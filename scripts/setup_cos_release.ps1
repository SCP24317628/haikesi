[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')][string]$Version = '4.3.8',
    [string]$Installer = '',
    [ValidateSet('ap-guangzhou')][string]$Region = 'ap-guangzhou',
    [string]$CosCli = ''
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptRoot
if (-not $CosCli) { $CosCli = Join-Path (Split-Path -Parent $repoRoot) 'tools\coscli\coscli.exe' }
if (-not (Test-Path -LiteralPath $CosCli -PathType Leaf)) { throw "coscli not found: $CosCli" }

if (-not $Installer) {
    $candidate = Join-Path $repoRoot "delivery\update-flow-$Version\archives\Haikesi-Setup.exe"
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { $Installer = $candidate }
}
if (-not $Installer) { $Installer = Read-Host '安装包路径（文件名必须为 Haikesi-Setup.exe）' }
$installerPath = [IO.Path]::GetFullPath($Installer)
if (-not (Test-Path -LiteralPath $installerPath -PathType Leaf)) { throw "Installer not found: $installerPath" }
if ((Get-Item -LiteralPath $installerPath).Name -ne 'Haikesi-Setup.exe') { throw 'Installer must be named Haikesi-Setup.exe' }

function ConvertTo-YamlDoubleQuoted([string]$Value) {
    if ($null -eq $Value) { return '""' }
    return '"' + $Value.Replace('\', '\\').Replace('"', '\"').Replace("`r", '').Replace("`n", '\n') + '"'
}
function Read-SecretText([string]$Prompt, [switch]$Optional) {
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

$appid = Read-Host '腾讯云 AppID（控制台“账号信息”中的数字）'
if ($appid -notmatch '^[0-9]+$') { throw 'AppID 必须是数字' }
$defaultBucket = "haikesi-release-$appid"
$bucketBase = Read-Host "桶名称前缀（回车使用 $defaultBucket）"
if (-not $bucketBase) { $bucketBase = $defaultBucket }
$bucket = if ($bucketBase -match "-$appid$") { $bucketBase } else { "$bucketBase-$appid" }
if ($bucket -notmatch '^[a-z0-9][a-z0-9-]{1,48}-[0-9]+$') { throw "桶名格式不合法: $bucket" }

$secretId = Read-Host 'SecretId'
if (-not $secretId) { throw 'SecretId 不能为空' }
$secretKey = Read-SecretText 'SecretKey（输入时不会回显）'
if (-not $secretKey) { throw 'SecretKey 不能为空' }
$sessionToken = Read-SecretText 'SessionToken（临时密钥必填，没有则直接回车）'

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ("haikesi-cos-" + [guid]::NewGuid().ToString('N'))
$configPath = Join-Path $tempRoot 'cos.yaml'
New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
$yaml = @(
    'cos:'
    '  base:'
    ('    secretid: ' + (ConvertTo-YamlDoubleQuoted $secretId))
    ('    secretkey: ' + (ConvertTo-YamlDoubleQuoted $secretKey))
    ('    sessiontoken: ' + (ConvertTo-YamlDoubleQuoted $sessionToken))
    '    protocol: https'
    '    mode: SecretKey'
    '    disableencryption: true'
    '  buckets:'
    ('    - name: ' + (ConvertTo-YamlDoubleQuoted $bucket))
    '      alias: release'
    ('      region: ' + (ConvertTo-YamlDoubleQuoted $Region))
    ('      endpoint: ' + (ConvertTo-YamlDoubleQuoted ('cos.{0}.myqcloud.com' -f $Region)))
    '      ofs: false'
    '      customized: false'
) -join [Environment]::NewLine
[IO.File]::WriteAllText($configPath, $yaml, [Text.UTF8Encoding]::new($false))

try {
    $bucketUri = 'cos://{0}' -f $bucket
    $publicBase = 'https://{0}.cos.{1}.myqcloud.com' -f $bucket, $Region
    Write-Host ('Creating or checking bucket {0} ({1})...' -f $bucket, $Region)
    & $CosCli -c $configPath mb $bucketUri -r $Region --acl public-read --disable-log 2>&1 | Write-Host
    $mbExit = $LASTEXITCODE
    & $CosCli -c $configPath ls $bucketUri --disable-log 2>&1 | Write-Host
    if ($LASTEXITCODE -ne 0) {
        throw ('Cannot access bucket {0}; create exit code: {1}' -f $bucket, $mbExit)
    }

    $publish = Join-Path $scriptRoot 'publish_mirror.ps1'
    & $publish -Installer $installerPath -Version $Version -BucketUri $bucketUri -PublicBaseUrl ('{0}/haikesi' -f $publicBase) -CosCli $CosCli -CosConfigPath $configPath
    if ($LASTEXITCODE -ne 0) { throw '上传脚本失败' }

    $latest = '{0}/haikesi/latest.json' -f $publicBase
    Write-Host ('Checking public manifest URL: {0}' -f $latest)
    $head = Invoke-WebRequest -Uri $latest -Method Head -UseBasicParsing
    if ($head.StatusCode -ne 200) { throw 'latest.json HTTP error' }
    Write-Host ('Bucket ready. Installer URL: {0}/haikesi/v{1}/Haikesi-Setup.exe' -f $publicBase, $Version)
    Write-Host 'COS direct URL is active. CDN has not been configured. Measure actual download speed before enabling the mirror.'
}
finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    $secretId = $null
    $secretKey = $null
    $sessionToken = $null
}
