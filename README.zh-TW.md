<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <strong>繁體中文</strong> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

用瀏覽器解析分享連結、選擇清晰度、管理下載佇列和檢視歷史。Windows、macOS 和 Linux 共用同一個 Web 介面。TideHaul 由 VailElla 獨立維護，與上游發行版分開儲存設定和下載記錄。

## 下載與啟動

從 [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest) 下載平臺包和同名 `.sha256`。先比對 SHA-256，再解壓整個資料夾，保留 `_internal`。便攜包已帶 Python、影片解析核心與 Go 網盤引擎，不需要安裝開發工具。

| 平臺 | 包尾綴 | 啟動方式 |
|---|---|---|
| Windows x64 | `windows-x64.zip` | 在解壓目錄雙擊 `TideHaul.exe` 或執行 `.\TideHaul.exe` |
| macOS Apple Silicon | `macos-arm64.tar.gz` | 用 `tar -xzf 檔名` 解壓，進入 `TideHaul` 執行 `./TideHaul` |
| Linux x64（Ubuntu 22.04 構建） | `linux-x64.tar.gz` | 同上，需要相容的 glibc，不適用 Alpine/musl |

Windows 可執行 `Get-FileHash 檔名 -Algorithm SHA256`，macOS 用 `shasum -a 256 -c 檔名.sha256`，Linux 用 `sha256sum -c 檔名.sha256`。Windows 無程式碼簽名，macOS 未做 Developer ID 簽名及公證，系統可能阻止執行。其他架構或無法執行預編譯包時請從原始碼啟動。

啟動後開啟 [127.0.0.1:8787](http://127.0.0.1:8787/)，保留終端視窗，按 Ctrl+C 停止。合併音影片、轉碼需要另裝 **FFmpeg 和 FFprobe** 並加入 `PATH`，某些站點還需要 Deno，三者均不隨包提供。

## 原始碼啟動

安裝 Python 3.13、[uv](https://docs.astral.sh/uv/) 和 FFmpeg（含 FFprobe）。在原始碼根目錄執行

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

在同一臺電腦開啟 [127.0.0.1:8787](http://127.0.0.1:8787/)，貼上獲許可的連結並選取格式。按 Ctrl+C 停止服務。瀏覽器關閉後服務仍會執行。可選的 Go 引擎支援網盤分享和 BT，未編譯時仍可處理影片和圖文。詳見[分平臺指南和 API](web/README.md)。

預設僅在本機使用。0.2.0 起可按[區域網共享指南](web/README.md#可选局域网共享)配置受限反向代理，用手機訪問，在佇列或歷史中點“儲存到此裝置”取回已登記成品及附件。服務仍只監聽 IPv4 迴環地址，不提供賬號認證；共享使用者能使用相同的登入、設定、備份、佇列、原連結、錯誤詳情和歷史，不要對公網開放。下載歷史、分享地址和日誌可能包含敏感資訊，請勿上傳。Windows 解析部分 YouTube 連結時，若沒有可用的 JS 執行時，核心可能從 Deno 官方發行頁下載並校驗執行時。

開發分支新增的 [瀏覽器功能對照表](web/PARITY.md) 和 [賬號與備份指南](web/ACCOUNTS.md) 以原始碼為準，不代表舊發行包已包含這些功能。

## 開發

- [構建、測試與釋出檢查](RELEASING.md)
- Web 介面整合自 [VailElla 的上游 PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12)，當前版本可用 `python -m web.server --version` 查詢。

## 來源和許可

基於 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623)，保留公開 Git 歷史。Copyright (C) 2026 MoyerZhang-Claude。原專案註明程式碼主要由 Claude 編寫，網盤核心來自 [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing)。感謝原作者和所有貢獻者。

VailElla 於 2026-12-13 移除原客戶端、安裝程式和釋出整合，獨立維護 Web 版本。2026-12-14 選擇性移植上游 [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673) 的斷連續傳、磁碟短寫、夸克及提取碼識別、私有種子 Tracker 和彈幕範圍更新，保留獨立版本號和本機資料目錄。未移植手機端、原桌面客戶端及其自動更新。本專案及修改以 [GNU GPL 第 3 版](LICENSE) 釋出，不附帶任何擔保。第三方依賴遵循各自許可，包括 yt-dlp、anacrolix/torrent 和 FFmpeg。請只處理有權下載的內容。
