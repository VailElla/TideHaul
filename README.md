<p align="center">
  <strong>English</strong> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

Parse share links using the browser, select resolution, manage download queues, and view history. The same web interface is shared across Windows, macOS, and Linux. TideHaul is independently maintained by VailElla, with settings and download records stored separately from the upstream distribution.

## Download and Launch

Download the platform package and its corresponding `.sha256` file from [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest). First, compare the SHA-256 hash, then extract the entire folder, keeping `_internal`. The portable package includes Python, the video parsing core, and the Go cloud storage engine—no development tools are required.

| Platform | Filename suffix | How to start |
|---|---|---|
| Windows x64 | `windows-x64.zip` | Double-click `TideHaul.exe` in the extraction directory, or run `.\TideHaul.exe` |
| macOS Apple Silicon | `macos-arm64.tar.gz` | Extract using `tar -xzf filename`, navigate into `TideHaul`, and run `./TideHaul` |
| Linux x64 (Ubuntu 22.04 build) | `linux-x64.tar.gz` | Same as above; requires compatible glibc; Alpine/musl is not applicable |

On Windows, run `Get-FileHash filename -Algorithm SHA256`; on macOS, use `shasum -a 256 -c filename.sha256`; on Linux, use `sha256sum -c filename.sha256`. The Windows package is unsigned and the macOS package has neither a Developer ID signature nor notarization, so the system may block execution. If the package is compiled for other architectures or cannot be run, start it from the source code.

After startup, open [127.0.0.1:8787](http://127.0.0.1:8787/), keep the terminal window open, and press Ctrl+C to stop. Merging audio and video and transcoding require installing **FFmpeg and FFprobe** separately and adding them to `PATH`; some sites also require Deno, and none of these three tools are included with the package.

## Run from source

Install Python 3.13, [uv](https://docs.astral.sh/uv/) and FFmpeg (including FFprobe). Run from the source root directory

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

Open [127.0.0.1:8787](http://127.0.0.1:8787/) on the same computer, paste the link you have permission to download, and select the format. Press Ctrl+C to stop the service. The service will continue running even after the browser closes. The optional Go engine supports cloud storage sharing and BT; video and image downloads work without it. See [Platform-Specific Guides and API](web/README.md) for details.

By default, it is used only on the local machine. Starting with version 0.2.0, a restricted reverse proxy can be configured via [Anleitung zur Freigabe im lokalen Netzwerk](web/README.md#可选局域网共享), allowing access via mobile devices; in the queue or history, click "Save to This Device" to retrieve completed downloads and attachments. The service still only listens on IPv4 loopback addresses and does not provide account authentication; shared users can use the same login, settings, backups, queue, original links, error details, and history, and it should not be exposed to the public internet. Download history, sharing addresses, and logs may contain sensitive information, so do not upload them. When Windows parses certain YouTube links, if no JavaScript runtime is available, the core may download and validate the runtime from the official Deno release page.

The newly added [Browser Feature Comparison Table](web/PARITY.md) and [Account and Backup Guide](web/ACCOUNTS.md) in the development branch are based on the source code and do not imply that these features were already included in the previous release package.

## Development

- [Build, Testing, and Release Checks](RELEASING.md)
- The web interface is integrated from [VailElla's upstream PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12); the current version can be queried using `python -m web.server --version`.

## Source and Licensing

Based on [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623), public Git history is preserved. Copyright (C) 2026 MoyerZhang-Claude. The original project indicated that the code was primarily written by Claude, and the cloud drive core comes from [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing). Thank you to the original author and all contributors.

VailElla removed the original client, installer, and release integration on 2026-12-13, and independently maintains the Web version. On 2026-12-14, VailElla selectively ported fixes for interrupted downloads, short disk writes, Quark links and extraction codes, private torrent trackers, and timed comment ranges from the upstream [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673), while retaining the independent version number and local data directory. The mobile app, the original desktop client, and its automatic updates were not ported. This project and its modifications are released under [GNU GPL v3](LICENSE) with no warranties. Third-party dependencies follow their respective licenses, including yt-dlp, anacrolix/torrent, and FFmpeg. Please only handle content that is authorized for download.
