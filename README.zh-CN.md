<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

用浏览器解析分享链接、选择清晰度、管理下载队列和查看历史。Windows、macOS 和 Linux 共用同一个 Web 界面。TideHaul 由 VailElla 独立维护，与上游发行版分开存储设置和下载记录。

## 下载与启动

从 [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest) 下载平台包和同名 `.sha256`。先比对 SHA-256，再解压整个文件夹，保留 `_internal`。便携包已带 Python、视频解析核心与 Go 网盘引擎，不需要安装开发工具。

| 平台 | 包尾缀 | 启动方式 |
|---|---|---|
| Windows x64 | `windows-x64.zip` | 在解压目录双击 `TideHaul.exe` 或运行 `.\TideHaul.exe` |
| macOS Apple Silicon | `macos-arm64.tar.gz` | 用 `tar -xzf 文件名` 解压，进入 `TideHaul` 运行 `./TideHaul` |
| Linux x64（Ubuntu 22.04 构建） | `linux-x64.tar.gz` | 同上，需要兼容的 glibc，不适用 Alpine/musl |

Windows 可运行 `Get-FileHash 文件名 -Algorithm SHA256`，macOS 用 `shasum -a 256 -c 文件名.sha256`，Linux 用 `sha256sum -c 文件名.sha256`。Windows 无代码签名，macOS 未做 Developer ID 签名及公证，系统可能阻止运行。其他架构或无法运行预编译包时请从源码启动。

启动后打开 [127.0.0.1:8787](http://127.0.0.1:8787/)，保留终端窗口，按 Ctrl+C 停止。合并音视频、转码需要另装 **FFmpeg 和 FFprobe** 并加入 `PATH`，某些站点还需要 Deno，三者均不随包提供。

## 源码启动

安装 Python 3.13、[uv](https://docs.astral.sh/uv/) 和 FFmpeg（含 FFprobe）。在源码根目录运行

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

在同一台电脑打开 [127.0.0.1:8787](http://127.0.0.1:8787/)，粘贴获许可的链接并选取格式。按 Ctrl+C 停止服务。浏览器关闭后服务仍会运行。可选的 Go 引擎支持网盘分享和 BT，未编译时仍可处理视频和图文。详见[分平台指南和 API](web/README.md)。

默认仅在本机使用。0.2.0 起可按[局域网共享指南](web/README.md#可选局域网共享)配置受限反向代理，用手机访问，在队列或历史中点“保存到此设备”取回已登记成品及附件。服务仍只监听 IPv4 回环地址，不提供账号认证；共享用户能使用相同的登录、设置、备份、队列、原链接、错误详情和历史，不要对公网开放。下载历史、分享地址和日志可能包含敏感信息，请勿上传。Windows 解析部分 YouTube 链接时，若没有可用的 JS 运行时，核心可能从 Deno 官方发行页下载并校验运行时。

开发分支新增的 [浏览器功能对照表](web/PARITY.md) 和 [账号与备份指南](web/ACCOUNTS.md) 以源码为准，不代表旧发行包已包含这些功能。

## 开发

- [构建、测试与发布检查](RELEASING.md)
- Web 界面整合自 [VailElla 的上游 PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12)，当前版本可用 `python -m web.server --version` 查询。

## 来源和许可

基于 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623)，保留公开 Git 历史。Copyright (C) 2026 MoyerZhang-Claude。原项目注明代码主要由 Claude 编写，网盘核心来自 [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing)。感谢原作者和所有贡献者。

VailElla 于 2026-12-13 移除原客户端、安装程序和发布集成，独立维护 Web 版本。2026-12-14 选择性移植上游 [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673) 的断连续传、磁盘短写、夸克及提取码识别、私有种子 Tracker 和弹幕范围更新，保留独立版本号和本机数据目录。未移植手机端、原桌面客户端及其自动更新。本项目及修改以 [GNU GPL 第 3 版](LICENSE) 发布，不附带任何担保。第三方依赖遵循各自许可，包括 yt-dlp、anacrolix/torrent 和 FFmpeg。请只处理有权下载的内容。
