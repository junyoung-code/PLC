# PLC 데이터 저장 프로그램

## 현재 사용 구조: TXT 저장 전용

PLC가 마킹 시작과 완료 신호를 직접 처리하는 현장에서는 **`PLC_TXT_Only.exe`**를 사용합니다. 사용법과 빌드는 [README-TXT-Only.md](README-TXT-Only.md)를 참조하세요.

1. `D9760=1`, `D9762=0`인 새 요청이면 `D9847`을 두 자리 소수 형식으로 `save.txt`에 저장합니다.
2. 저장 성공 후 `D9762=1`을 씁니다. 요청이 1인 동안에는 같은 작업을 반복하지 않습니다.
3. `D9760=0`을 확인하면 `D9762=0`으로 초기화하고 다음 요청을 기다립니다.

이 버전은 D9764·D9766, COM3·IO7 및 EZCAD를 사용하지 않습니다. 화면의 현재 D9847 값과 마지막으로 저장한 TXT 값은 다를 수 있습니다. PLC는 D9847을 먼저 설정한 뒤 요청을 올리고 수신완료까지 데이터를 유지해야 합니다.

2026-11-30 현재 소스로 전체 **82개 테스트 통과**(GUI 포함, 실제 PLC 쓰기 없음). EXE·실제 TXT 데이터·실행 설정·암호 압축파일은 Git에 올리지 않으며, 두 버전의 소스와 빌드 spec을 보관합니다.

`PLC PowerShell.cmd`는 현장에 설치한 `.plc-tools`의 Git/Python을 사용하는 보조 실행 파일입니다. 해당 도구는 저장소에 포함되지 않으며, GUI 빌드는 아래 Python 3.12 환경을 사용합니다.

## 이전 IO7 연동 버전

아래 설명은 별도로 보관한 `PLC_DataSaver.exe`에만 적용됩니다.

LS PLC의 D9847 값을 TXT로 저장하고, Numato IO7 접점으로 각인 완료를 전달하는 Windows 프로그램입니다. 현재 진행 상황과 EZCAD 연결 확인 결과는 [progress.md](progress.md)에 있습니다.

## 실행

현장에 배포한 `PLC_DataSaver.exe`와 `plc-config.json`을 같은 폴더에 둔 뒤 EXE를 열고 **시작**을 누릅니다. 실행 파일은 Python 설치 없이 사용할 수 있으며, 창을 여는 것만으로 PLC 작업을 시작하지는 않습니다.

- PLC 확인 주기(기본 0.2초, 0.1~3600초)와 IO7 확인 주기(기본 0.05초, 0.01~3600초)를 별도로 설정합니다. IO 카드 포트는 기본 COM3입니다.
- 시작 시 주기와 포트를 EXE 옆 `gui-settings.json`에 저장하고 다음 실행 때 복원합니다. 실행 중 설정을 바꾸려면 정지 후 변경하고 다시 시작합니다.
- IO7 현재 값, 읽기 시간, 실제 샘플 간격 및 각인 완료 대기 상태를 표시합니다.
- D9760, D9762, D9764, D9766, D9847의 최근 값과 읽기 시간, D9847 변환값, 파일 저장값, 처리 시간을 표시합니다.
- D9760=1, D9762=0이면 D9847을 두 자리 소수 형식으로 `save.txt`에 저장한 뒤 D9762=1을 씁니다.
- 예를 들어 1234는 `12.34`, 0은 `0.00`입니다. 파일은 EXE 옆에 UTF-8, BOM·줄바꿈 없이 저장합니다.
- 두 신호가 모두 0이었던 이력은 필요 없습니다. D9762=1인 동안에는 추가 저장하지 않습니다.
- 같은 PLC에 대한 중복 프로그램 실행을 막습니다. 통신·저장 오류 시 중단하며 자동 재시도하지 않습니다.
- D9760=0/D9762=1이면 D9762=0, D9764=0/D9766=1이면 D9766=0으로 초기화합니다. 요청 주소 D9760/D9764는 쓰지 않습니다.
- D9764=1/D9766=0에서 요청 관측 후 IO7의 1을 읽고 이어서 0으로 변한 것을 확인하면 D9766=1을 한 번 씁니다. 시작부터 0이거나 요청 전에 발생한 변화는 완료로 처리하지 않습니다.
- IO7을 별도 스레드에서 조회하며, 감지한 하강 변화를 다음 PLC 조회까지 보관합니다. 완료 쓰기 직전 D9764/D9766을 재확인합니다.
- 같은 요청에서 D9766이 외부에서 내려가더라도 다시 완료를 쓰지 않습니다. D9764=0을 확인하면 다음 요청을 받을 수 있습니다.
- EZCAD에 TXT 반영 및 마킹 실행은 아직 별도로 진행해야 합니다.

PC가 완료 신호의 1/0을 담당합니다. PLC는 완료=1을 확인하고 요청을 0으로 내린 뒤, 완료=0을 확인하고 다음 요청을 올려야 합니다. 두 요청 신호를 너무 짧게 내리면 PC가 해제를 놓칠 수 있습니다. 오류 후에는 PLC와 파일 상태를 확인한 뒤 다시 시작합니다.

## IO 카드 및 입력 조건

- 현장 확인 모델: Numato Lab 8 Channel USB GPIO Module, USB VID 2A19/PID 0800. 다른 장치가 선택되면 시작하지 않습니다.
- 무전압 접점은 보드 IO7과 보드 GND 사이에 연결합니다. 열림=1, 닫힘=0입니다. 24V를 연결하지 않습니다.
- 시리얼 명령은 `gpio read 7`과 CR이며 해당 핀을 입력 모드로 전환합니다. 출력 구동 명령은 보내지 않습니다. 숫자 0/1 및 on/off 응답을 검증하고, 시간 초과·불완전 응답·USB 분리는 오류로 처리합니다.
- COM3를 다른 프로그램이 사용 중이거나 IO 카드가 없으면 감시를 시작할 수 없습니다. PLC와 IO 카드 중 하나라도 통신 오류가 나면 전체 감시를 중단합니다.
- 확인 주기는 목표 간격입니다. Windows/USB 지연이 있으며, 실제 샘플 사이에 끝나는 펄스는 놓칠 수 있습니다. IO7에서 감지한 완료의 PLC 전달은 PLC 주기와 통신 시간만큼 늦어질 수 있습니다. 화면의 실제 간격을 확인하고 완료 접점이 충분히 유지되도록 하세요.
- 현장에서는 IO7 접점 1→0→1 및 COM3 읽기까지만 확인했습니다. 실제 마킹 완료 출력 배선과 전체 사이클은 별도 검증이 필요합니다.
- [Numato 제조사 설명서](https://docs.numato.com/docs/8-channel-usb-gpio-module-with-analog-inputs/), [pySerial API](https://pyserial.readthedocs.io/en/latest/pyserial_api.html)

## 소스 실행 및 EXE 빌드

Windows 10/11에서 Python 3.12로 검증했습니다. `plc_gui.spec`은 외부 도구의 ICU DLL이 잘못 포함되는 것을 방지하고 Windows 제공 ICU를 사용합니다. 아래 명령은 프로젝트 폴더에서 실행합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-gui.txt
.\.venv\Scripts\python.exe -B plc_app.py
```

EXE 생성 명령입니다. 결과는 `dist\PLC_DataSaver.exe`에 만들어집니다.

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm plc_gui.spec
```

PowerShell 스크립트를 실행할 수 있는 환경에서는 다음 명령도 사용할 수 있습니다.

```powershell
.\build_gui.ps1 -Python .\.venv\Scripts\python.exe
```

실행 파일·빌드 폴더·현장 저장 데이터는 Git에서 제외합니다. 파일을 배포할 때에는 EXE와 `plc-config.json`을 함께 둡니다. `save.txt`는 처음 저장할 때 만들어집니다.

## 테스트

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

2026-11-23 전체 67개 테스트를 통과했습니다. GUI 테스트는 가짜 TCP PLC와 모의 IO 입력을 이용하며 실제 PLC에 쓰지 않습니다. 요청 해제 초기화, 시작부터 낮은 IO7, 짧은 감지 펄스 보관, 요청 취소, 중복 완료 방지, USB 오류와 설정 저장을 포함합니다. PySide6가 없는 환경에서는 GUI 테스트 모듈을 건너뜁니다.

## 코드

- `plc.py`: XGT 워드·비트 통신.
- `plc_monitor.py`: 읽기·저장·수신완료, 요청 기반 완료 초기화 및 각인완료 판단.
- `gpio_input.py`: Numato IO7 시리얼 조회, 독립 주기 감시 및 변화 기록.
- `plc_app.py`: 화면, 작업 스레드, 단일 실행 제어.
- `plc_txt.py`, `marking.py`, `integration.py`: 기존 콘솔·모의 처리. 해당 초기 신호 규칙은 현재 EXE와 다를 수 있습니다.
