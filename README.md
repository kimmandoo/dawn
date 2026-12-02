<p align="center">
  <img src="dawn/icon.png" width="80" alt="Dawn 로고">
</p>

<h1 align="center">Dawn</h1>

<p align="center">영상과 음원을 간편하게 저장하는 데스크톱 다운로더</p>

<p align="center">
  <a href="https://github.com/kimmandoo/dawn/releases/latest">다운로드</a> ·
  <a href="#사용법">사용법</a> ·
  <a href="#개발">개발</a> ·
  <a href="https://github.com/kimmandoo/dawn/issues">문제 제보</a> ·
  <a href="https://github.com/kimmandoo/dawn/actions/workflows/release.yml">빌드 상태</a>
</p>

Dawn은 [yt-dlp](https://github.com/yt-dlp/yt-dlp)와 [PySide6](https://doc.qt.io/qtforpython-6/) 기반의 Windows·macOS 앱입니다. 링크를 붙여넣고 형식과 저장 위치를 선택하면 영상 또는 음원을 다운로드할 수 있습니다.

## 다운로드

[최신 릴리스](https://github.com/kimmandoo/dawn/releases/latest)에서 운영체제에 맞는 파일을 받으세요. FFmpeg와 Deno가 포함되어 있어 Python이나 변환 도구를 따로 설치할 필요가 없습니다.

| 플랫폼 | 다운로드 | 실행 |
| --- | --- | --- |
| Windows x64 | [Dawn.exe](https://github.com/kimmandoo/dawn/releases/latest/download/Dawn.exe) | 받은 파일 하나를 바로 실행 |
| macOS Apple Silicon · ARM64 | [Dawn-macos-arm64.zip](https://github.com/kimmandoo/dawn/releases/latest/download/Dawn-macos-arm64.zip) | 압축 해제 후 `Dawn.app` |

Windows에서는 옆에 둘 폴더나 설치할 드라이버가 없습니다. `Dawn.exe`만 다른 폴더로 옮겨도 됩니다. macOS에서는 압축을 풀고 `Dawn.app` 하나를 응용 프로그램 폴더로 옮기세요.

- 배포 앱은 서명되지 않았습니다. macOS에서 실행이 차단되면 시스템의 **개인정보 보호 및 보안** 안내를 확인하세요. 보안 기능을 전체적으로 해제하지 마세요.
- macOS Intel과 Linux용 공식 배포 파일은 제공하지 않습니다. 소스 실행 및 해당 환경의 우회 엔진 지원은 공식 배포 지원 범위와 별개입니다.

## 주요 기능

| 기능 | 설명 |
| --- | --- |
| 영상 저장 | MP4, 최고 화질·1080p·720p·480p 선택 |
| 음원 추출 | MP3·M4A·FLAC, 음질 선택, 메타데이터와 정사각형 앨범아트 |
| 작업 목록 | 대기 순서 드래그, 다음으로 받기, 대기열 멈춤·계속, 검색·필터·일괄 관리 |
| 다운로드 프리셋 | 자주 쓰는 형식·품질·자막·폴더 조합을 이름으로 저장·적용 |
| 결과 찾기·기록 | 완료 파일을 탐색기·Finder에서 선택하거나 재생목록 폴더 열기, 선택형 최근 기록 100건 |
| 형식별 저장 기록 | 같은 링크의 영상과 음원을 각각 저장, MP3·M4A·FLAC 기록 분리 |
| 재생목록·구간 | 전체 재생목록 또는 개별 영상 선택, 시작·종료 시간 지정 |
| 로그인·자막 | 브라우저 쿠키 또는 `cookies.txt`, 한국어·영어 자막 저장 |
| 네트워크 설정 | 수동 프록시, 실행 중인 HTTP 프록시 자동 감지, macOS의 선택형 내장 DPI 우회 |

지원 사이트와 추출 가능 여부는 yt-dlp 및 각 사이트의 정책에 따라 달라집니다. 원본에 없는 화질·자막·메타데이터를 생성하지 않습니다.

## 사용법

1. **다운로드 링크**에 입력하거나 창으로 끌어옵니다. 여러 링크는 공백이나 줄바꿈으로 구분합니다. **붙여넣기** 버튼은 기존 입력을 지우지 않고 끝에 링크를 추가합니다.
2. 같은 카드에서 **저장 형식**(영상 / 음원), 화질·음질, **저장 위치**를 확인합니다.
3. **다운로드**를 누르거나 링크 입력란에서 `Enter`를 누릅니다. 넓은 창에서는 입력과 **작업 목록**을 나란히 봅니다. 좁은 창에서는 작업을 추가하면 목록 탭이 열리며, **새 다운로드**로 돌아가도 입력 중인 내용이 유지됩니다.

**앨범아트:** 음원에 들어 있는 앞표지와 사이트가 제공하는 이미지를 비교해, 정사각형으로 잘랐을 때 실제 해상도가 더 높은 쪽을 MP3·M4A·FLAC 파일 안에 저장합니다. 작은 이미지를 확대하지 않습니다. 호환되는 정사각형 JPEG는 원본 그대로 보존하고, 변환이 필요한 이미지는 최대 4096×4096의 고품질 JPEG로 저장합니다. 표지를 구하거나 기록할 수 없으면 음원은 보존하고 완료 항목에 이유를 표시합니다.

목록에서 제목이나 링크를 검색하고 **진행 중 / 완료·건너뜀 / 실패·취소**로 좁힐 수 있습니다. 검색과 필터는 파일이나 작업 자체를 변경하지 않습니다.

기본값은 수동 시작입니다. **설정 → 다운로드**에서 붙여넣기·끌어오기 자동 다운로드를 켜면 링크를 추가한 뒤 0.7초 후 시작합니다. 직접 타이핑할 때는 자동으로 시작하지 않습니다. 링크를 복사하기만 해도 받으려면 별도 옵션인 **클립보드 감시**를 켜세요.

### 내 다운로드 프리셋

예를 들어 영상 `720p`와 **자막도 저장**, 강의 폴더를 고르고 **새 다운로드 → 프리셋 → 현재 설정을 새 프리셋으로 저장**에서 `강의`라는 이름을 붙입니다. 음원 `FLAC`과 음악 폴더는 별도 이름으로 저장할 수 있습니다. 이후 **프리셋 → 이름**을 누르면 다음 다운로드에 네 설정만 적용됩니다. 링크, 쿠키, 프록시, 자동 시작 설정은 바꾸지 않으며 이미 대기 중인 작업에도 영향을 주지 않습니다.

**프리셋 관리**에서는 이름을 바꾸거나 현재 설정으로 덮어쓰고 삭제할 수 있습니다.

### 여러 작업 관리

**작업 목록**에서 `Shift`로 범위를, `Ctrl`(macOS는 `⌘`)로 개별 항목을 선택한 뒤 **관리**를 엽니다. 검색이나 필터로 목록을 먼저 좁힐 수 있습니다.

- **대기열 멈춤**은 새 작업의 시작만 멈춥니다. 이미 시작한 다운로드·변환은 끝까지 진행합니다. 새 링크도 대기열에 추가할 수 있으며, **계속 받기**를 누르면 이어서 시작합니다.
- 전체 목록에서 대기 항목을 다른 대기 항목의 위나 아래로 끌어 순서를 바꿉니다. 검색·필터 중에는 드래그 대신 **관리 → 다음으로 받기**로 선택한 대기 작업을 맨 앞으로 옮깁니다. 여러 항목을 옮기면 서로의 순서는 유지됩니다.

| 선택 작업에 적용할 동작 | 대상 |
| --- | --- |
| 취소 | 대기·진행 중인 작업 |
| 다시 시도 | 실패·취소된 작업. 이미 저장해서 건너뛴 항목은 강제로 다시 받지 않습니다. |
| 목록에서 제거 | 종료된 작업. 진행 중인 작업이나 실제 파일은 건드리지 않습니다. |

선택 동작은 **현재 보이는 항목**에만 적용됩니다. **관리 → 목록 전체의 완료·건너뜀·취소 정리**만 검색 결과와 관계없이 동작하며, 실패한 작업은 남겨 둡니다.

### 앱을 닫은 뒤에도 기록 보기

**작업 목록 → 기록**에서 이 기기에 결과를 남길지 선택합니다. 기본값은 꺼짐입니다. 켠 뒤 종료된 작업의 제목, 시각, 상태, 형식, 로컬 저장 경로(파일명 포함)를 최근 100건까지 보관합니다. 원본 링크·쿠키·프록시·오류 원문은 이 기록에 저장하지 않습니다.

기록에서 폴더를 열거나 선택한 기록만 지울 수 있습니다. 기록을 끄면 전체 기록을 지울지 먼저 확인합니다. 어느 쪽이든 내려받은 파일과 형식별 중복 방지 기록은 그대로입니다. 앱을 다시 열어도 예전 작업을 자동으로 다운로드하지 않습니다.

작업 목록과 기록에서 **파일 위치 보기**를 누르면 재생하지 않고 Windows 탐색기·macOS Finder에서 실제 결과 파일을 선택합니다. 재생목록이면 결과가 들어 있는 폴더를 엽니다. 이전 기록이나 파일 경로를 모르는 건너뜀 항목은 저장 폴더만 엽니다.

v0.4에서 이미 기록을 켜 둔 경우에는 기존처럼 폴더까지만 보관합니다. **기록 → 파일 경로도 기록**을 선택하면 그때부터 완료되는 항목에 파일명도 남깁니다.

### 중복·재시도 동작

- 한 번에 입력한 동일한 링크는 한 번만 추가합니다. 같은 저장 위치·링크·형식의 작업이 이미 진행 중이면 해당 항목으로 이동하고, 새로 추가하지 않은 링크는 입력란에 남깁니다.
- 같은 링크라도 영상과 음원은 별도 작업입니다. 서로 다른 음원 형식도 각각 받을 수 있습니다.
- 저장 기록이 있는 형식은 **건너뜀**으로 표시합니다. 다시 저장하려면 해당 항목의 **다시 받기**를 누르세요.
- 실패했을 때 **다시 시도**는 같은 설정을 사용합니다. **오류 보기**에서는 오류 원문을 복사하거나 **로그인 정보 확인 / 저장 폴더 변경 / 연결 설정 확인**으로 원인에 맞게 수정할 수 있습니다. **이 설정으로 다시 시도**를 눌러야 원래 링크로 재시도하며, 다른 작업과 앱 기본 설정은 바뀌지 않습니다.

기존 `.dawn-archive.txt`에는 형식 정보가 없어 새 형식별 기록으로 합치지 않습니다. 기존 영상·음원 파일은 유지됩니다.

### 키보드

| 동작 | Windows | macOS |
| --- | --- | --- |
| 링크 입력란 이동 | `Ctrl+L` | `⌘+L` |
| 작업 목록 검색 | `Ctrl+F` | `⌘+F` |
| 설정 열기 | `Ctrl+,` | `⌘+,` |
| 붙여넣기 | `Ctrl+V` | `⌘+V` |
| 입력한 링크 다운로드 | 링크 입력란에서 `Enter` | 링크 입력란에서 `Enter` |
| 링크 입력란에서 줄바꿈 | `Shift+Enter` | `Shift+Enter` |

### 로그인과 쿠키

로그인이 필요한 콘텐츠는 **설정 → 로그인**에서 로그인된 브라우저 또는 `cookies.txt`를 선택합니다. 브라우저 쿠키 데이터베이스가 잠겨 있다면 브라우저를 종료한 뒤 다시 시도하세요. 쿠키 접근 가능 여부는 운영체제와 브라우저 버전에 따라 달라질 수 있습니다.

> 쿠키 파일에는 계정 접근 정보가 포함될 수 있습니다. 저장소·이슈·공개 로그에 업로드하지 마세요. 자신에게 접근 권한이 있는 콘텐츠에만 사용하세요.

## 네트워크와 DPI 우회

Windows에서는 **설정 → 네트워크**에서 직접 입력한 프록시 또는 HTTP 프록시 자동 감지를 사용합니다. 단일 실행 파일 배포로 전환하면서 GoodbyeDPI·WinDivert와 관리자 권한 요청을 제거했습니다. 이전 버전에서 내장 우회를 켰다면 업그레이드 시 자동 시작과 클립보드 감시가 꺼집니다. 연결 설정을 확인한 뒤 필요한 옵션만 다시 켜세요.

macOS 앱과 지원되는 Linux 소스 환경에서는 **설정 → 네트워크 → DPI 우회 사용**으로 내장 [SpoofDPI](https://github.com/xvzc/spoofdpi/releases/tag/v1.5.5)를 선택할 수 있습니다. 기본값은 꺼짐입니다. 켜면 수동·자동 프록시 대신 다운로드별 로컬 프록시를 사용하고 작업 종료 시 정리합니다. 시스템 프록시는 바꾸지 않으며, 엔진 시작 실패 시 직접 연결하지 않고 오류를 표시합니다.

**VPN이 아니며 우회를 보장하지 않습니다.** IP 자체 차단, 계정·연령 확인, 유료 콘텐츠 접근 권한은 별개입니다. `geo-bypass`도 DPI 우회와 다른 yt-dlp 옵션입니다. 실제 ISP 차단 환경은 별도 검증이 필요합니다.

## 다운로드 속도

동시 작업 수는 **설정 → 다운로드**에서 조절합니다. 내려받은 표지는 미리보기와 앨범아트에 재사용하며, 변환용 임시 파일은 작업별로 분리합니다.

사이트의 속도 제한, 회선, 프록시·우회 경로, 원본 형식에 따라 속도가 달라집니다. 다운로드 이후의 변환·태그 처리 시간은 네트워크 전송 시간과 별개이며, 동시 작업 수를 늘려도 항상 빨라지는 것은 아닙니다.

## 개발

기준 환경은 **Python 3.12**입니다. 의존성은 [`requirements.txt`](requirements.txt)에서 관리합니다. YouTube의 JavaScript 챌린지 처리를 위해 [Deno](https://docs.deno.com/runtime/getting_started/installation/)를 설치하고 `PATH`에 등록하는 것을 권장합니다.

```bash
git clone https://github.com/kimmandoo/dawn.git
cd dawn
```

### macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
```

### Windows · PowerShell

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python main.py
```

`Dawn.command`와 `Dawn.bat`도 사용할 수 있습니다. 런처는 필요한 개발 환경을 준비하고, `dist`에 빌드 결과가 있으면 소스 대신 해당 앱을 실행합니다. 소스 변경을 바로 확인할 때는 위의 `main.py` 실행 명령을 사용하세요.

macOS/Linux 소스 환경에서 내장 DPI 우회를 사용하려면 가상환경의 Python으로 `scripts/fetch_bypass.py`를 먼저 실행합니다. Windows에서는 필요하지 않습니다.

### 검사

macOS에서는 다음을 실행합니다. Windows에서는 `.venv/bin/python`을 `.venv\Scripts\python`으로 바꿉니다.

```bash
.venv/bin/python -m unittest discover -s tests -v
```

검사는 외부 사이트 대신 로컬 HTTP 서버와 FFmpeg를 사용합니다. 다운로드 형식·기록과 기존 파일 보존을 확인하고, Qt 화면에서 붙여넣기·끌어오기, 중복 링크, 취소·재시도, 완료 항목 정리도 검사합니다.

### 빌드

빌드 전 Deno를 설치하고 `PATH`에 등록하세요. 배포본을 사용하는 사람은 Deno를 설치할 필요가 없습니다.

**macOS**

```bash
./build.sh
# dist/Dawn.app
```

**Windows · PowerShell**

```powershell
.venv\Scripts\python -m PyInstaller dawn.spec --noconfirm
# dist\Dawn.exe
```

macOS의 내장 우회 엔진은 빌드 준비 단계에서 공식 릴리스의 SHA256을 검증하고 라이선스와 함께 묶습니다.

Windows에서는 `python scripts/smoke_packaged.py`로 실행 파일 하나만 빈 폴더에 복사해 실제 변환을 실행하고, MP3·M4A·FLAC 안에서 표지를 다시 읽어 해상도와 픽셀을 검사합니다. 관리자 권한은 필요하지 않습니다. macOS에서 앱 내부 엔진까지 검사하려면 다음을 실행합니다.

```bash
.venv/bin/python scripts/smoke_packaged.py --dpi-bypass
```

`--source`를 추가하면 빌드된 앱 대신 현재 소스로 검사합니다.

[릴리스 워크플로](.github/workflows/release.yml)는 Windows x64와 macOS 15 ARM64에서 빌드하고 필수 검사를 통과한 패키지를 배포합니다. 외부 사이트 검사는 네트워크·사이트 정책의 영향을 받으므로 로컬 패키지 검사와 구분합니다.

### 로고와 팔레트

로고 원본은 [`dawn/logo.svg`](dawn/logo.svg)입니다. 수평선 위로 떠오르는 해와 다운로드 트레이를 하나의 표식으로 사용합니다. 화면은 코발트 `#315BE8` 하나를 강조색으로, 선택 배경에는 `#EDF1FF`, 본문에는 `#182033`, 작업 공간에는 `#F4F6FA`를 사용합니다. 색상과 스타일은 [`dawn/theme.py`](dawn/theme.py)에서 관리합니다.

다음 명령으로 PNG·Windows ICO·macOS ICNS를 함께 생성합니다.

```bash
.venv/bin/python scripts/render_icons.py
```

### 프로젝트 구조

| 경로 | 역할 |
| --- | --- |
| `dawn/app.py`, `dawn/queueing.py` | 작업 화면, 대기열과 병렬 실행 |
| `dawn/presets.py`, `dawn/recovery.py`, `dawn/results.py` | 프리셋, 작업별 재시도 설정, 실제 결과 위치 열기 |
| `dawn/history.py` | 이 기기에 보관하는 작업 결과와 기록 창 |
| `dawn/downloader.py`, `dawn/artwork.py` | 다운로드·변환, 저장 기록, 메타데이터·앨범아트 |
| `dawn/bypass.py` | 지원 플랫폼의 내장 프록시 탐색·실행·종료 |
| `dawn/logo.svg`, `dawn/theme.py` | 로고 원본과 UI 팔레트 |
| `scripts/` | 엔진 준비, 아이콘 생성, 패키지 검사 |
| `tests/` | 실제 로컬 다운로드를 사용하는 회귀 검사 |
| `dawn.spec` | PyInstaller 패키징 설정 |
| `.github/workflows/release.yml` | 크로스플랫폼 릴리스 빌드 |

## 기여와 문제 제보

[Issues](https://github.com/kimmandoo/dawn/issues)에 운영체제·아키텍처, 앱 버전, 재현 단계, 오류 메시지를 함께 남겨 주세요. 비공개 링크, 쿠키, 계정 정보는 제거하세요.

Pull Request에는 변경 이유와 확인한 동작을 적어 주세요. 동작 변경 시 관련 검사와 문서를 함께 갱신하고, UI 변경은 화면과 작은 창에서의 표시를 확인해 주세요.

## 라이선스와 의존성

프로젝트 자체의 라이선스는 아직 별도 `LICENSE` 파일로 지정되지 않았습니다. 재배포·재사용 전 조건을 확인해 주세요. 공개 저장소라는 사실만으로 별도의 라이선스 권한이 부여되지는 않습니다.

Dawn은 다음 프로젝트를 사용하며, 각각의 라이선스와 배포 조건이 적용됩니다.

- [yt-dlp](https://github.com/yt-dlp/yt-dlp), [yt-dlp-ejs](https://github.com/yt-dlp/ejs)
- [PySide6 / Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)
- [FFmpeg](https://ffmpeg.org/legal.html), [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg)
- [Deno](https://github.com/denoland/deno), [Mutagen](https://github.com/quodlibet/mutagen), [Pillow](https://github.com/python-pillow/Pillow)
- [SpoofDPI](https://github.com/xvzc/spoofdpi) (macOS 배포본)

동봉한 우회 엔진의 라이선스와 저작권 고지는 배포 파일에 유지됩니다. 다운로드 대상의 이용약관과 저작권, 적용되는 법률을 준수하세요.
