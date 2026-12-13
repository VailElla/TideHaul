# TideHaul

用本机浏览器解析分享链接、选择清晰度、管理下载队列和查看历史。Windows、macOS 和 Linux 共用同一个 Web 界面。TideHaul 由 VailElla 独立维护，与上游发行版分开存储设置和下载记录。

## 快速启动

安装 Python 3.13、[uv](https://docs.astral.sh/uv/) 和 FFmpeg（含 FFprobe）。在源码根目录运行

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

在同一台电脑打开 [127.0.0.1:8787](http://127.0.0.1:8787/)，粘贴获许可的链接并选取格式。按 Ctrl+C 停止服务。浏览器关闭后服务仍会运行。可选的 Go 引擎支持网盘分享和 BT，未编译时仍可处理视频和图文。详见[分平台指南和 API](web/README.md)。

服务只监听 IPv4 回环地址，信任本机进程，不提供账号认证。不要对公网或局域网开放。下载历史、分享地址和日志可能包含敏感信息，请勿上传。Windows 解析部分 YouTube 链接时，若没有可用的 JS 运行时，核心可能从 Deno 官方发行页下载并校验运行时。

## 开发

- [构建、测试与发布检查](RELEASING.md)
- Web 界面整合自 [VailElla 的上游 PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12)，当前版本可用 `python -m web.server --version` 查询。此版本仍在审查，尚未正式发布。

## 来源和许可

基于 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623)，保留公开 Git 历史。Copyright (C) 2026 MoyerZhang-Claude。原项目注明代码主要由 Claude 编写，网盘核心来自 [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing)。感谢原作者和所有贡献者。

VailElla 于 2026-12-13 移除原客户端、安装程序和发布集成，独立维护 Web 版本。本项目及修改以 [GNU GPL 第 3 版](LICENSE) 发布，不附带任何担保。第三方依赖遵循各自许可，包括 yt-dlp、anacrolix/torrent 和 FFmpeg。请只处理有权下载的内容。
