<p align="center">
  <a href="./README.md">English</a> &nbsp;·&nbsp; <a href="./README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="./README.zh-TW.md">繁體中文</a> &nbsp;·&nbsp; <a href="./README.ja.md">日本語</a> &nbsp;·&nbsp; <strong>한국어</strong><br>
  <a href="./README.es.md">Español</a> &nbsp;·&nbsp; <a href="./README.fr.md">Français</a> &nbsp;·&nbsp; <a href="./README.de.md">Deutsch</a> &nbsp;·&nbsp; <a href="./README.ru.md">Русский</a> &nbsp;·&nbsp; <a href="./README.pt-BR.md">Português</a>
</p>

# TideHaul

브라우저를 사용해 공유 링크를 분석하고, 해상도를 선택하며, 다운로드 대기열을 관리하고, 과거 기록을 확인할 수 있습니다. Windows, macOS 및 Linux는 동일한 웹 인터페이스를 공유합니다. TideHaul은 VailElla가 독립적으로 유지 관리하며, 상위 배포판과는 별도로 설정 및 다운로드 기록을 저장합니다.

## 다운로드 및 시작

[GitHub Release](https://github.com/VailElla/TideHaul/releases/latest)에서 플랫폼 패키지와 동명의 `.sha256` 파일을 다운로드하세요. 먼저 SHA-256을 비교한 후, 전체 폴더를 압축 해제하고 `_internal`을 유지하세요. 휴대용 패키지에는 Python, 비디오 분석 핵심 코드 및 Go 클라우드 저장 엔진이 포함되어 있어 개발 도구를 설치할 필요가 없습니다.

| 플랫폼 | 포장 마무리 장식 | 시작 방법 |
|---|---|---|
| Windows x64 | `windows-x64.zip` | 압축 해제 디렉터리에서 `TideHaul.exe`를 두 번 클릭하거나 `.\TideHaul.exe`를 실행하세요 |
| macOS Apple Silicon | `macos-arm64.tar.gz` | `tar -xzf 파일명`로 압축을 해제한 후 `TideHaul`로 진입하여 `./TideHaul`을 실행하세요 |
| Linux x64 (Ubuntu 22.04 빌드) | `linux-x64.tar.gz` | 위와 동일하며, 호환 가능한 glibc가 필요합니다. Alpine/musl은 적용되지 않습니다 |

Windows에서는 `Get-FileHash 파일명 -Algorithm SHA256`를 실행할 수 있으며, macOS에서는 `shasum -a 256 -c 파일명.sha256`를 사용하고, Linux에서는 `sha256sum -c 파일명.sha256`를 사용합니다. Windows용 패키지에는 코드 서명이 없으며, macOS는 Developer ID 서명 및 공증이 이루어지지 않아 시스템이 실행을 차단할 수 있습니다. 다른 아키텍처에서 또는 미리 컴파일된 패키지를 실행할 수 없는 경우 소스 코드로부터 시작하십시오.

실행 후 [127.0.0.1:8787](http://127.0.0.1:8787/)을 열고 터미널 창을 유지한 채 Ctrl+C를 눌러 중지하세요. 음성과 영상을 합치고 변환 코덱을 적용하려면 **FFmpeg와 FFprobe**를 별도로 설치하여 `PATH`에 추가해야 하며, 일부 사이트에서는 Deno도 필요합니다. 이 세 가지는 패키지에 포함되어 제공되지 않습니다.

## 소스 코드 시작

Python 3.13, [uv](https://docs.astral.sh/uv/) 및 FFmpeg(FFprobe 포함)를 설치합니다. 소스 코드 루트 디렉터리에서 실행

```sh
uv venv --python 3.13
uv pip install -r web/requirements.txt
uv run --no-project --offline python -m web.server
```

동일한 컴퓨터에서 [127.0.0.1:8787](http://127.0.0.1:8787/)을 열고, 허가된 링크를 붙여넣고 형식을 선택하세요. Ctrl+C를 눌러 서비스를 중지하세요. 브라우저를 닫아도 서비스는 계속 실행됩니다. 선택 가능한 Go 엔진은 클라우드 저장소 공유와 BT를 지원하며, 컴파일되지 않았을 때도 비디오와 이미지 처리를 수행할 수 있습니다. 자세한 내용은 [플랫폼별 가이드 및 API](web/README.md)를 참조하세요.

기본적으로는 본 기기에서만 사용됩니다. 0.2.0부터 [LAN 공유 안내](web/README.md#可选局域网共享)를 통해 제한된 리버스 프록시를 구성할 수 있으며, 휴대폰으로 접속하여 대기열이나 이력에서 "이 기기에 저장"을 클릭하면 등록된 완성품 및 부속 파일을 복원할 수 있습니다. 서비스는 여전히 IPv4 루프백 주소만 감시하며, 계정 인증은 제공하지 않습니다. 공유 사용자는 동일한 로그인, 설정, 백업, 대기열, 원본 링크, 오류 세부 정보 및 이력을 사용할 수 있으며, 공용 네트워크에 공개해서는 안 됩니다. 다운로드된 이력, 공유 주소 및 로그에는 민감한 정보가 포함될 수 있으므로 업로드하지 마십시오. Windows가 YouTube 링크의 일부를 해석할 때 사용 가능한 JS 런타임이 없으면, 코어는 Deno 공식 출시 페이지에서 런타임을 다운로드하고 검증할 수 있습니다.

개발 브랜치에 새로 추가된 [브라우저 기능 대조표](web/PARITY.md)와 [계정 및 백업 가이드](web/ACCOUNTS.md)는 소스 코드를 기준으로 하며, 이전 릴리스 패키지에 이러한 기능이 포함되어 있다는 것을 의미하지 않습니다.

## 개발

- [구축, 테스트 및 배포 검사](RELEASING.md)
- 웹 인터페이스는 [VailElla의 upstream PR #12](https://github.com/MoyerZhang-Claude/link-downloader/pull/12)에서 가져왔으며, 현재 버전은 `python -m web.server --version`로 확인할 수 있습니다.

## 출처 및 라이선스

[MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader/tree/414e6e7ec1558bf1efbc98ebc94941184c6bc623)를 기반으로 공개 Git 이력은 유지됩니다. 저작권 (C) 2026 MoyerZhang-Claude. 원 프로젝트에서는 코드가 주로 Claude가 작성되었으며, 클라우드 드라이브 핵심은 [PanDL](https://github.com/MoyerZhang-Claude/cloud-drive-link-parsing)에서 가져왔습니다. 원작자와 모든 기여자들에게 감사드립니다.

VailElla는 2026-12-13에 기존 클라이언트, 설치 프로그램 및 배포 통합을 제거하고 웹 버전을 독립적으로 유지 관리했다. 2026-12-14에는 상류 [v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673)의 연속 전송 끊김, 디스크 짧은 쓰기, 퀵크 및 추출 코드 인식, 프라이빗 시드 트래커 및 버스터 범위 업데이트를 선택적으로 이식했으며, 독립 버전 번호와 로컬 데이터 디렉터리를 유지했다. 모바일 버전, 기존 데스크톱 클라이언트 및 자동 업데이트는 이식하지 않았다. 이 프로젝트와 수정 사항은 [GNU GPL 버전 3](LICENSE)으로 배포되며 어떠한 보증도 포함하지 않는다. 서드파티 의존성은 yt-dlp, anacrolix/torrent 및 FFmpeg를 포함하여 각자의 라이선스에 따라 적용된다. 다운로드 권한이 있는 콘텐츠만 처리하시기 바란다.
