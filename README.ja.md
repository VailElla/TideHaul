<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <strong>日本語</strong> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

ブラウザで共有リンクを解析し、画質を選択し、ダウンロードキューを管理し、履歴を確認できます。Windows、macOS、Linuxは同じWebインターフェースを共有しています。TideHaulはVailEllaによって独立して保守されており、上流版とは別に設定情報とダウンロード記録が保存されています。

## ダウンロードと起動

[GitHub Release](https://github.com/VailElla/TideHaul/releases/latest)からプラットフォームパッケージと同名の`.sha256`ファイルをダウンロードしてください。まずSHA-256を比較し、その後フォルダ全体を解凍し、`_internal`を保持してください。ポータブルパッケージにはPython、ビデオ解析コア、Goネットドライブエンジンが含まれており、開発ツールのインストールは不要です。

| プラットフォーム | パッケージ装飾 | 起動方法 |
|---|---|---|
| Windows x64 | `windows-x64.zip` | 解凍ディレクトリで `TideHaul.exe` をダブルクリックするか、`.\TideHaul.exe` を実行する |
| macOS Apple Silicon | `macos-arm64.tar.gz` | `tar -xzf ファイル名` で解凍し、`TideHaul` に移動して `./TideHaul` を実行する |
| Linux x64（Ubuntu 22.04 ビルド） | `linux-x64.tar.gz` | 同上。互換性のある glibc が必要。Alpine/musl は対象外 |

Windowsでは`Get-FileHash ファイル名 -Algorithm SHA256`を実行できます。macOSでは`shasum -a 256 -c ファイル名.sha256`、Linuxでは`sha256sum -c ファイル名.sha256`を使用します。Windowsにはコード署名がありません。macOSではDeveloper ID署名および公証が行われておらず、システムによって実行が阻止される可能性があります。他のアーキテクチャや、プリコンパイル済みパッケージを実行できない場合は、ソースコードから起動してください。

起動後、[127.0.0.1:8787](http://127.0.0.1:8787/)を開き、ターミナルウィンドウを保持したまま Ctrl+C で停止する。音声・映像の統合や変換コーデックには、別途 **FFmpeg と FFprobe** をインストールし `PATH` に追加する必要があり、一部のサイトでは Deno も必要となる。これら3つはパッケージには含まれていない。

## ソースコード起動

Python 3.13、[uv](https://docs.astral.sh/uv/) および FFmpeg（FFprobe を含む）をインストールする。ソースコードのルートディレクトリで実行する

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

同じコンピューターで [127.0.0.1:8787](http://127.0.0.1:8787/) を開き、許可されたリンクを貼り付けて形式を選択してください。Ctrl+C を押してサービスを停止します。ブラウザを閉じてもサービスは引き続き実行されます。オプションの Go エンジンはクラウドストレージ共有と BT をサポートし、コンパイルされていない状態でも動画や画像・文章の処理が可能です。詳細は [プラットフォーム別ガイドと API](web/README.md) をご覧ください。

デフォルトではこの端末でのみ使用されます。0.2.0以降では、[LAN共有ガイド](web/README.md#可选局域网共享)に従って制限されたリバースプロキシを設定でき、スマートフォンからアクセスして、キューや履歴で「このデバイスに保存」を選択することで、登録済みの完成品および添付ファイルを取り出せます。サービスは引き続きIPv4ループバックアドレスのみを監視し、アカウント認証は提供しません。共有ユーザーは同じログイン、設定、バックアップ、キュー、元リンク、エラー詳細、履歴を利用できますが、公衆ネットワークには公開しないでください。履歴、共有アドレス、ログには機密情報が含まれる可能性があるため、アップロードしないでください。WindowsがYouTubeリンクの一部を解析する際、利用可能なJS実行環境がない場合、コアはDeno公式リリースページからダウンロードし、実行環境を検証する可能性があります。

開発ブランチに追加された[ブラウザ機能対照表](web/PARITY.md)および[アカウントとバックアップガイド](web/ACCOUNTS.md)はソースコードに基づくものであり、旧リリースパッケージにこれらの機能が含まれていたことを示すものではない。

## 開発

- [構築、テスト、リリースチェック](RELEASING.md)
- Webインターフェースは [VailEllaの上流PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12)から統合されており、現在のバージョンは `python -m web.server --version` で確認可能。

## 出典とライセンス

[MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623)に基づき、公開された Git履歴を保持。Copyright (C) 2026 MoyerZhang-Claude。元プロジェクトでは、コードの主な作成者は Claude であることが明記されており、クラウドドライブの核心部分は [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing) 由来である。原作者およびすべての貢献者に感謝する。

VailEllaは2026-12-13に元クライアント、インストールプログラム、およびリリース統合を削除し、Web版を独立して維持している。2026-12-14には、上流の[v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673)を選択的に移植し、中断後の再開、ディスクへの部分書き込み、Quarkリンクと抽出コードの認識、プライベートシードTracker、弾幕範囲更新を行い、独立版番号およびローカルデータディレクトリを保持している。モバイル端末、元デスクトップクライアント、およびその自動更新は移植していない。本プロジェクトおよび変更は[GNU GPL第3版](LICENSE)で公開されており、いかなる保証も付随しない。サードパーティ依存ライブラリはそれぞれのライセンスに従い、yt-dlp、anacrolix/torrent、FFmpegを含む。ダウンロード権限があるコンテンツのみを処理してください。
