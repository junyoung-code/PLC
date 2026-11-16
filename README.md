# PLC 데이터 저장 프로그램

LS PLC의 D9847 값을 읽어 TXT로 저장하고 D9762로 수신완료를 알리는 1차 Windows 프로그램입니다. 현재 진행 상황과 EZCAD 연결 확인 결과는 [progress.md](progress.md)에 있습니다.

## 실행

현장에 배포한 `PLC_DataSaver.exe`와 `plc-config.json`을 같은 폴더에 둔 뒤 EXE를 열고 **시작**을 누릅니다. 실행 파일은 Python 설치 없이 사용할 수 있으며, 창을 여는 것만으로 PLC 작업을 시작하지는 않습니다.

- 확인 주기를 설정하고 시작·정지할 수 있습니다.
- D9760, D9762, D9764, D9766, D9847의 최근 값과 읽기 시간, D9847 변환값, 파일 저장값, 처리 시간을 표시합니다.
- D9760=1, D9762=0이면 D9847을 두 자리 소수 형식으로 `save.txt`에 저장한 뒤 D9762=1을 씁니다.
- 예를 들어 1234는 `12.34`, 0은 `0.00`입니다. 파일은 EXE 옆에 UTF-8, BOM·줄바꿈 없이 저장합니다.
- 두 신호가 모두 0이었던 이력은 필요 없습니다. D9762=1인 동안에는 추가 저장하지 않습니다.
- 같은 PLC에 대한 중복 프로그램 실행을 막습니다. 통신·저장 오류 시 중단하며 자동 재시도하지 않습니다.
- D9764 마킹 요청, EZCAD 실행, 완료 신호 감지와 D9766 쓰기는 아직 구현하지 않았습니다.

D9762를 0으로 초기화하는 담당과 시점은 PLC 측과 정해야 합니다. 오류 후에는 PLC와 파일 상태를 확인한 뒤 다시 시작합니다.

## 소스 실행 및 EXE 빌드

Windows에서 Python 3.12로 검증했습니다. 아래 명령은 프로젝트 폴더에서 실행합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-gui.txt
.\.venv\Scripts\python.exe -B plc_app.py
```

EXE 생성 명령입니다. 결과는 `dist\PLC_DataSaver.exe`에 만들어집니다.

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --onefile --windowed --name PLC_DataSaver --exclude-module tkinter plc_app.py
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

전체 48개 테스트를 통과했습니다. GUI 테스트는 가짜 TCP PLC를 이용하며 실제 PLC에 쓰지 않습니다. PySide6가 없는 환경에서는 GUI 테스트 모듈을 건너뜁니다.

## 코드

- `plc.py`: XGT 워드·비트 통신.
- `plc_monitor.py`: 현재 EXE의 읽기·저장·수신완료 처리.
- `plc_app.py`: 화면, 작업 스레드, 단일 실행 제어.
- `plc_txt.py`, `marking.py`, `integration.py`: 기존 콘솔·모의 처리. 해당 초기 신호 규칙은 현재 EXE와 다를 수 있습니다.
