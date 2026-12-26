<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <a href="./README.ko.md">한국어</a><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <strong>Deutsch</strong> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

Analysieren Sie Freigabelinks im Browser, wählen Sie die Auflösung, verwalten Sie Download-Warteschlangen und sehen Sie sich den Verlauf an. Die gleiche Web-Oberfläche ist auf Windows, macOS und Linux gemeinsam nutzbar. TideHaul wird unabhängig von VailElla betreut, wobei Einstellungen und Download-Protokolle getrennt von der upstream-Verbreitung gespeichert werden.

## Herunterladen und Starten

Laden Sie das Plattform-Paket und die entsprechende `.sha256`-Datei von [GitHub Release](https://github.com/VailElla/TideHaul/releases/latest) herunter. Vergleichen Sie zuerst den SHA-256-Hash, extrahieren Sie anschließend das gesamte Verzeichnis, wobei `_internal` erhalten bleibt. Das portable Paket enthält Python, den Kern zur Videoverarbeitung und den Go-Cloud-Speicher-Engineer—keine Entwicklungswerkzeuge sind erforderlich.

| Plattform | Dateinamenendung | Start |
|---|---|---|
| Windows x64 | `windows-x64.zip` | Doppelklicken Sie auf `TideHaul.exe` im Extraktionsverzeichnis oder führen Sie `.\TideHaul.exe` aus |
| macOS Apple Silicon | `macos-arm64.tar.gz` | Extrahieren Sie mit `tar -xzf Dateiname`, navigieren Sie in `TideHaul` und führen Sie `./TideHaul` aus |
| Linux x64 (Ubuntu 22.04 Build) | `linux-x64.tar.gz` | Wie oben; erfordert kompatible glibc; Alpine/musl ist nicht anwendbar |

Auf Windows: Führen Sie `Get-FileHash Dateiname -Algorithm SHA256` aus; auf macOS: Verwenden Sie `shasum -a 256 -c Dateiname.sha256`; auf Linux: Verwenden Sie `sha256sum -c Dateiname.sha256`. Das Windows-Paket ist ungesigniert und das macOS-Paket hat weder eine Developer-ID-Signatur noch Notarisation, sodass das System die Ausführung blockieren kann. Wenn das Paket für andere Architekturen kompiliert wurde oder nicht ausgeführt werden kann, starten Sie es aus dem Quellcode.

Nach dem Start öffnen Sie [127.0.0.1:8787](http://127.0.0.1:8787/), halten die Terminalfenster geöffnet und drücken Sie Ctrl+C, um zu stoppen. Die Zusammenführung von Audio und Video sowie die Transkodierung erfordern die separate Installation von **FFmpeg und FFprobe** und deren Hinzufügen zu `PATH`; einige Websites erfordern außerdem Deno, und keines dieser drei Tools ist im Paket enthalten.

## Run from Source

Installiere Python 3.13, [uv](https://docs.astral.sh/uv/) und FFmpeg (einschließlich FFprobe). Führe es aus dem Source-Root-Verzeichnis.

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

Öffnen Sie [127.0.0.1:8787](http://127.0.0.1:8787/) auf demselben Computer, fügen Sie den Link ein, den Sie zum Herunterladen berechtigt sind, und wählen Sie das Format aus. Drücken Sie Ctrl+C, um den Dienst zu beenden. Der Dienst läuft weiter, selbst nachdem der Browser geschlossen wurde. Die optionalen Go-Engine unterstützt Cloud-Speicherfreigabe und BT; Video- und Bilddownloads funktionieren ohne sie. Details finden Sie in [Plattform-spezifischen Guides und API](web/README.md).

Standardmäßig wird es nur auf dem lokalen Gerät verwendet. Ab Version 0.2.0 kann ein eingeschränkter Reverse Proxy über [Anleitung zur Freigabe im lokalen Netzwerk](web/README.md#可选局域网共享) konfiguriert werden, der Zugriff über mobile Geräte ermöglicht; in der Warteschlange oder im Verlauf klicken Sie auf „Save to This Device“, um abgeschlossene Downloads und Anhänge abzurufen. Die Dienstleistung hört weiterhin nur auf IPv4-Loopback-Adressen zu und bietet keine Account-Authentifizierung; gemeinsam genutzte Benutzer können denselben Login, die gleichen Einstellungen, Backups, Warteschlange, Originallinks, Fehlerdetails und Verlauf verwenden, und sie sollte nicht dem öffentlichen Internet zugänglich sein. Der Downloadverlauf, die Teilungsadressen und Protokolle können sensible Informationen enthalten, daher sollten Sie sie nicht hochladen. Wenn Windows bestimmte YouTube-Links analysiert, kann der Kern, falls kein JavaScript-Runtime verfügbar ist, die Runtime von der offiziellen Deno-Veröffentlichungsseite herunterladen und validieren.

Die neu hinzugefügten [Browser-Feature-Vergleichstabelle](web/PARITY.md) und [Account- und Backup-Anleitung](web/ACCOUNTS.md) im Entwicklungsbranch basieren auf dem Quellcode und geben nicht an, dass diese Funktionen bereits im Paket der vorherigen Veröffentlichung enthalten waren.

## Entwicklung

- [Build-, Testing- und Release-Checks](RELEASING.md)
- Die Web-Oberfläche ist über [VailElla's upstream PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12) integriert; die aktuelle Version kann mit `python -m web.server --version` abgefragt werden.

## Quelle und Lizenzierung

Basierend auf [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623) wird die öffentliche Git-Historie erhalten. Copyright (C) 2026 MoyerZhang-Claude. Das ursprüngliche Projekt gab an, dass der Code hauptsächlich von Claude geschrieben wurde, und der Kern des Cloud-Drives stammt von [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing). Vielen Dank an den ursprünglichen Autor und alle Mitwirkenden.

VailElla entfernte am 2026-12-13 die ursprüngliche Client-, Installer- und Release-Integration und unterhält die Webversion unabhängig. Am 2026-12-14 portierte VailElla gezielt Fixes für unterbrochene Downloads, kurze Festplattenschreibvorgänge, Quark-Links und Extraktionscodes, private Torrent-Tracker sowie zeitgesteuerte Kommentarbereiche aus dem upstream [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673), wobei sie die unabhängige Versionnummer und den lokalen Datenordner beibehielt. Die mobile App, der ursprüngliche Desktop-Client und seine automatischen Updates wurden nicht portiert. Dieses Projekt und seine Modifikationen werden unter [GNU GPL v3](LICENSE) veröffentlicht, ohne jegliche Garantien. Drittanbieter-Abhängigkeiten folgen ihren jeweiligen Lizensen, darunter yt-dlp, anacrolix/torrent und FFmpeg. Bitte bearbeiten Sie nur Inhalte, für deren Herunterladen eine Genehmigung vorliegt.
