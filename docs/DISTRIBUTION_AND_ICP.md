# 国内分发与网站备案方案

## 当前方案

- 源码与正式 Release 继续放在 GitHub。
- 安装包上传到腾讯云 COS。
- 通过 CDN 使用 `download.<域名>/haikesi/v版本号/Haikesi-Setup.exe` 分发。
- 客户端先向 GitHub 校验正式版本，下载时优先使用随包配置的 CDN 地址，CDN 不可用时自动回退 GitHub。
- 每次下载仍校验版本、文件大小、SHA-256 和 Windows 安装包版本资源。

当前版本将广州 COS 直连地址作为优先下载源，GitHub Release 作为自动回退源。安装包仍会校验版本、大小、SHA-256 和 Windows 文件版本。

## 你需要在腾讯云完成

1. 个人账号实名认证。
2. 注册并实名认证域名。建议优先尝试 `haikesi.cn`，也可以选择包含 `haikesi` 的其他可注册域名。不要在域名可用性确认前购买。
3. 购买中国大陆腾讯云轻量应用服务器，按备案页面显示的包月时长和剩余有效期要求准备备案资源。
4. 确认备案省份。个人备案省份需要按你的身份证件、居住和腾讯云管局要求确定，不能由程序代选。
5. 在腾讯云 ICP 备案提交个人主体、网站负责人、域名和网站用途资料。
6. 备案通过后，在网站底部展示 ICP 备案号，并按要求完成公安联网备案。

## 个人静态网站材料

- 个人身份证件和实名认证信息
- 域名实名认证信息
- 网站名称、首页内容和网站用途说明
- 网站负责人联系方式与核验信息
- 腾讯云备案资源信息

不要把身份证照片、短信验证码、云 API 密钥或 COS SecretKey 发到聊天中。它们只应填写在腾讯云控制台或本机安全环境中。

## 发布流程

首次创建广州桶并上传当前安装包，可以使用仓库内的本机脚本。脚本在终端中读取密钥，使用临时配置文件，上传完成后删除该文件。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/setup_cos_release.ps1 -Version 4.3.8
```

脚本会创建公有读桶并校验 `latest.json`。当前脚本使用 COS 直连地址，15 秒目标需要以实际三次下载测速为准。117 MiB 安装包要在 15 秒内完成，客户端到下载地址需要持续约 65.6 Mbps，实际验收建议按 100 Mbps 以上留出协议和磁盘开销。接入 CDN 后，客户端配置中的 `asset_url_template` 再切换到 CDN 地址。

```powershell
pwsh scripts/publish_mirror.ps1 `
  -Installer delivery/<build>/archives/Haikesi-Setup.exe `
  -Version 4.3.8 `
  -BucketUri cos://<bucket>-<appid>.<region> `
  -PublicBaseUrl https://download.<your-domain>/haikesi
```

脚本只依赖本机已经登录的 `coscli`，不会在参数、日志或仓库里保存密钥。上传前可运行 `scripts/verify_mirror.py` 检查清单与安装包是否一致。

## 官方资料

- [腾讯云 ICP 备案流程](https://cloud.tencent.com/document/product/243/18909)
- [备案云资源要求](https://cloud.tencent.com/document/product/243/18908)
- [备案所需材料](https://cloud.tencent.com/document/product/243/18914)
- [公安联网备案流程](https://cloud.tencent.com/document/product/243/19142)
