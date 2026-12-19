# 产品网站

网站源码位于 `website/`，使用 GitHub Pages 发布。

## 页面

- `index.html` 是产品首页
- `download.html` 提供 COS 主下载和 GitHub 备用下载
- `updates.html` 展示面向玩家的版本说明
- `help.html` 提供安装和使用帮助

## 发布方式

`.github/workflows/pages.yml` 会在 `main` 分支的 `website/` 内容变化后自动部署。仓库设置中需要把 Pages 的 Source 设为 **GitHub Actions**。

项目网站地址为 `https://scp24317628.github.io/haikesi/`。

安装包主地址使用腾讯云 COS：

`https://haikesi-release-1566466014.cos.ap-guangzhou.myqcloud.com/haikesi/v4.3.9/Haikesi-Setup.exe`

GitHub Release 作为备用地址。发布新版本时，同时更新网站中的版本号和 COS 地址。
