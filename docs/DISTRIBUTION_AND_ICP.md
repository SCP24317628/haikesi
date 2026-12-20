# 分发方案

- 源码、正式版本、安装包和版本说明统一放在 GitHub Releases。
- 客户端启动时读取 GitHub Releases API，并校验版本、文件大小、SHA-256 和 Windows 安装包版本资源。
- 网站下载按钮使用 GitHub Release 的 latest/download/Haikesi-Setup.exe 地址。
- 腾讯云 COS 下载源已停用，不再作为主源或回退源。

COS 历史脚本 setup_cos_release.ps1、publish_mirror.ps1 和旧版清单仅保留作历史记录，不应在新发布流程中调用。不要在仓库、本机日志或聊天中保存 COS 密钥。
