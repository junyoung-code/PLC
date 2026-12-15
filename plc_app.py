"""Windows GUI for the first-stage PLC to save.txt workflow."""

import ctypes
import hashlib
import json
import re
import sys
import threading
from datetime import datetime
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView, QAbstractItemView, QScrollArea, QLayout,
)

from plc import PlcConfig, XgtClient
from plc_monitor import ADDRESSES, MonitorSession, validate_interval
from plc_txt import _replace_txt
from gpio_input import GpioSampler, validate_io_interval


LABELS = ("데이터 전송요구", "데이터 수신완료", "각인요청", "각인완료", "저장할 데이터")


class PollWorker(QThread):
    sample = Signal(object)
    connected = Signal(float)
    failed = Signal(str)
    io_sample = Signal(object)

    def __init__(self, config, target, interval, parent=None, io_interval=.05, io_port='COM3'):
        super().__init__(parent)
        self.config = config
        self.target = target
        self.interval = interval
        self.io_interval = io_interval
        self.io_port = io_port
        self.stop_event = threading.Event()

    def run(self):
        session = None
        last_emitted = None
        try:
            with GpioSampler(self.io_port, self.io_interval, self.stop_event, self.io_sample.emit) as gpio:
                if self.stop_event.is_set():
                    return
                started = perf_counter()
                with XgtClient(self.config) as client:
                    self.connected.emit((perf_counter() - started) * 1000)
                    session = MonitorSession(client, self.target, gpio=gpio.get_sample)
                    while not self.stop_event.is_set():
                        tick = perf_counter()
                        result = session.poll_once(self.stop_event)
                        last_emitted = result
                        self.sample.emit(result)
                        remaining = max(0, self.interval - (perf_counter() - tick))
                        self.stop_event.wait(remaining)
                    if gpio.state.error is not None:
                        gpio.get_sample()
        except Exception as error:
            if session is not None and session.last_snapshot is not last_emitted:
                self.sample.emit(session.last_snapshot)
            self.failed.emit(str(error))


class PlcWindow(QMainWindow):
    def __init__(self, directory):
        super().__init__()
        self.directory = Path(directory).resolve()
        self.target = self.directory / "save.txt"
        self.worker = None
        self.closing = False
        self.fault = False
        self.completed_count = 0
        self.config = None
        self.last_status = ""
        self.last_marking_status = ""
        self.settings_path = self.directory / 'gui-settings.json'
        self.setWindowTitle("PLC 데이터 저장")
        self.resize(1000, 850)
        self.setMinimumSize(840, 650)
        self.build_ui()
        try:
            self.config = PlcConfig.from_json(self.directory / "plc-config.json")
            if self.settings_path.exists():
                settings = json.loads(self.settings_path.read_text(encoding='utf-8'))
                plc_interval = validate_interval(settings['plc_interval'])
                io_interval = validate_io_interval(settings['io_interval'])
                port = self.validate_port(settings['io_port'])
                self.interval_edit.setText(f'{plc_interval:g}')
                self.io_interval_edit.setText(f'{io_interval:g}')
                self.io_port_edit.setText(port)
            self.endpoint.setText(f"PLC   {self.config.host}   ·   TCP {self.config.port}")
            self.status.setText("정지 · 시작 버튼을 눌러 연결하세요")
        except Exception as error:
            self.config = None
            self.status.setText("PLC 또는 주기 설정 파일을 확인하세요")
            self.start_button.setEnabled(False)
            self.log(f"설정 오류 — {error}")
        self.refresh_saved_file()

    def build_ui(self):
        shell = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(shell)
        self.setCentralWidget(scroll)
        main = QVBoxLayout(shell)
        main.setContentsMargins(24, 20, 24, 18)
        main.setSizeConstraint(QLayout.SetMinimumSize)
        main.setSpacing(10)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("PLC 데이터 저장")
        title.setObjectName("title")
        titles.addWidget(title)
        self.endpoint = QLabel("PLC 설정 확인 중")
        self.endpoint.setObjectName("muted")
        titles.addWidget(self.endpoint)
        heading.addLayout(titles)
        heading.addStretch()
        self.connection = QLabel("연결 대기")
        self.connection.setObjectName("badge")
        heading.addWidget(self.connection)
        main.addLayout(heading)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("PLC 확인 주기"))
        self.interval_edit = QLineEdit("0.2")
        self.interval_edit.setObjectName("interval")
        self.interval_edit.setMaximumWidth(100)
        self.interval_edit.setAccessibleName("확인 주기 초")
        controls.addWidget(self.interval_edit)
        controls.addWidget(QLabel("초"))
        controls.addStretch()
        self.start_button = QPushButton("시작")
        self.start_button.setObjectName("primary")
        self.stop_button = QPushButton("정지")
        self.stop_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_polling)
        self.stop_button.clicked.connect(self.stop_polling)
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        main.addLayout(controls)
        io_controls = QHBoxLayout()
        io_controls.addWidget(QLabel('IO7 확인 주기'))
        self.io_interval_edit = QLineEdit('0.05')
        self.io_interval_edit.setMaximumWidth(100)
        self.io_interval_edit.setAccessibleName('IO7 확인 주기 초')
        io_controls.addWidget(self.io_interval_edit)
        io_controls.addWidget(QLabel('초'))
        io_controls.addSpacing(24)
        io_controls.addWidget(QLabel('IO 카드 포트'))
        self.io_port_edit = QLineEdit('COM3')
        self.io_port_edit.setMaximumWidth(100)
        self.io_port_edit.setAccessibleName('IO 카드 COM 포트')
        io_controls.addWidget(self.io_port_edit)
        io_controls.addStretch()
        io_controls.addWidget(QLabel('설정은 시작 시 저장됩니다'))
        main.addLayout(io_controls)
        self.io_value = QLabel('IO7 — · 연결 대기')
        self.io_value.setObjectName('badge')
        main.addWidget(self.io_value)
        self.marking_status = QLabel('각인요청 대기 · EZCAD 실행은 별도')
        self.marking_status.setWordWrap(True)
        main.addWidget(self.marking_status)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("status")
        self.status.setMinimumHeight(44)
        main.addWidget(self.status)

        section = QHBoxLayout()
        section.addWidget(QLabel("현재 PLC 값"))
        section.addStretch()
        self.sample_time = QLabel("최근 읽기 —")
        self.sample_time.setObjectName("muted")
        section.addWidget(self.sample_time)
        main.addLayout(section)
        self.table = QTableWidget(5, 4)
        self.table.setHorizontalHeaderLabels(["주소", "항목", "최근 읽은 값", "읽기 시간"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMinimumHeight(222)
        self.table.setMaximumHeight(232)
        for row, (address, meaning) in enumerate(zip(ADDRESSES, LABELS)):
            for column, text in enumerate((f"D{address}", meaning, "—", "—")):
                item = QTableWidgetItem(text)
                if column != 1:
                    item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, column, item)
            self.table.setRowHeight(row, 36)
        main.addWidget(self.table)

        cards = QHBoxLayout()
        self.current_value = self.make_card(cards, "D9847 변환값", "—")
        self.saved_value = self.make_card(cards, "save.txt 저장값", "—")
        self.job_time = self.make_card(cards, "최근 작업 시간", "—")
        main.addLayout(cards)
        self.detail = QLabel("파일 저장 —   ·   수신완료 응답 —   ·   완료 0건")
        self.detail.setObjectName("muted")
        main.addWidget(self.detail)

        file_row = QHBoxLayout()
        self.path_label = QLabel(str(self.target))
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setObjectName("muted")
        file_row.addWidget(self.path_label, 1)
        self.open_button = QPushButton("저장 파일 열기")
        self.open_button.clicked.connect(self.open_file)
        file_row.addWidget(self.open_button)
        main.addLayout(file_row)
        main.addWidget(QLabel("작업 기록"))
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumBlockCount(300)
        self.history.setMinimumHeight(85)
        self.history.setMaximumHeight(150)
        main.addWidget(self.history, 1)
        self.hint = QLabel("D9760=0 → D9762=0 / D9764=0 → D9766=0. 각인요청 중 IO7의 새 1 → 0 변화에만 D9766=1을 보냅니다.\nIO7=0: 접점 닫힘 / 1: 접점 열림. 짧은 펄스는 놓칠 수 있으므로 실제 입력 유지 시간을 확인하세요.")
        self.hint.setWordWrap(True)
        self.hint.setObjectName("muted")
        main.addWidget(self.hint)

    @staticmethod
    def make_card(layout, title, value):
        card = QFrame()
        card.setObjectName("card")
        content = QVBoxLayout(card)
        content.setContentsMargins(18, 12, 18, 12)
        label = QLabel(title)
        label.setObjectName("muted")
        content.addWidget(label)
        number = QLabel(value)
        number.setObjectName("number")
        number.setTextInteractionFlags(Qt.TextSelectableByMouse)
        content.addWidget(number)
        layout.addWidget(card, 1)
        return number

    def log(self, message):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.history.appendPlainText(f"{stamp}  {message}")

    def refresh_saved_file(self):
        try:
            text = self.target.read_text(encoding="utf-8-sig").strip()
            self.saved_value.setText(text[:24] or "(빈 파일)")
            self.saved_value.setToolTip(text)
        except FileNotFoundError:
            self.saved_value.setText("저장 대기")
        except (OSError, UnicodeError) as error:
            self.saved_value.setText("읽기 오류")
            self.log(f"기존 저장 파일 확인 실패 — {error}")

    def start_polling(self):
        if self.worker is not None or self.config is None:
            return
        try:
            interval = validate_interval(self.interval_edit.text())
            io_interval = validate_io_interval(self.io_interval_edit.text())
            io_port = self.validate_port(self.io_port_edit.text())
            settings = {'plc_interval': interval, 'io_interval': io_interval, 'io_port': io_port}
            _replace_txt(self.settings_path, json.dumps(settings, indent=2).encode('utf-8'))
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            self.interval_edit.setFocus()
            return
        self.fault = False
        self.last_status = ""
        self.last_marking_status = ""
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.interval_edit.setEnabled(False)
        self.io_interval_edit.setEnabled(False)
        self.io_port_edit.setEnabled(False)
        self.io_value.setText('IO7 — · 연결 중')
        self.status.setText("IO 카드 및 PLC 연결 중")
        self.connection.setText("연결 중")
        self.log(f"시작 · PLC {interval:g}초 / IO7 {io_interval:g}초 / {io_port}")
        self.worker = PollWorker(self.config, self.target, interval, self,
                                 io_interval=io_interval, io_port=io_port)
        self.worker.connected.connect(self.on_connected)
        self.worker.sample.connect(self.on_sample)
        self.worker.io_sample.connect(self.on_io_sample)
        self.worker.failed.connect(self.on_failure)
        self.worker.finished.connect(self.on_finished)
        self.worker.start()

    @staticmethod
    def validate_port(value):
        if not isinstance(value, str) or not re.fullmatch(r'COM[1-9][0-9]*', value.strip().upper()):
            raise ValueError('IO 카드 포트를 COM3처럼 입력하세요.')
        return value.strip().upper()

    def on_io_sample(self, sample):
        if self.fault:
            return
        contact = '접점 닫힘' if sample.level == 0 else '접점 열림'
        gap = f'{sample.gap_ms:.1f} ms' if sample.gap_ms is not None else '—'
        self.io_value.setText(f'IO7 = {sample.level} · {contact} · 읽기 {sample.read_ms:.1f} ms · 실제 간격 {gap}')

    def stop_polling(self):
        if self.worker is not None:
            self.worker.stop_event.set()
            self.stop_button.setEnabled(False)
            self.status.setText("현재 처리 완료 후 정지 중")

    def on_connected(self, milliseconds):
        self.connection.setText("연결됨")
        self.log(f"PLC 연결 성공 · {milliseconds:.2f} ms")

    def on_sample(self, sample):
        for event in sample.events:
            self.log(event)
        self.marking_status.setText(sample.marking_status)
        if sample.marking_status != self.last_marking_status:
            self.last_marking_status = sample.marking_status
            self.log(sample.marking_status)
        for row, address in enumerate(ADDRESSES):
            if address in sample.values:
                self.table.item(row, 2).setText(str(sample.values[address]))
                self.table.item(row, 3).setText(f"{sample.read_ms[address]:.2f} ms")
        if 9847 in sample.values:
            raw = sample.values[9847]
            self.current_value.setText(f"{raw // 100}.{raw % 100:02d}")
        if sample.values:
            now = datetime.now().strftime("%H:%M:%S")
            self.sample_time.setText(f"최근 읽기 {now} · {sample.poll_ms:.2f} ms")
        if sample.saved_text is not None:
            self.saved_value.setText(sample.saved_text)
            self.saved_value.setToolTip(f"저장 시각 {sample.saved_at}")
        if sample.completed:
            self.completed_count += 1
            self.job_time.setText(f"{sample.job_ms:.2f} ms")
            self.detail.setText(
                f"파일 저장 {sample.save_ms:.2f} ms   ·   수신완료 응답 {sample.ack_ms:.2f} ms"
                f"   ·   완료 {self.completed_count}건"
            )
            self.log(f"저장 {sample.saved_text} · D9762=1 응답 확인 · {sample.job_ms:.2f} ms")
        if not (self.worker and self.worker.stop_event.is_set()):
            self.status.setText(sample.status)
        if sample.status != self.last_status:
            self.last_status = sample.status
            self.log(sample.status)

    def on_failure(self, message):
        self.fault = True
        self.connection.setText("오류 · 연결 종료")
        self.io_value.setText('IO7 — · 감시 중단 · 이전 값을 현재 값으로 사용하지 않습니다')
        self.status.setText(f"중단 — {message}")
        self.log(f"오류로 중단 — {message}")

    def on_finished(self):
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()
        self.interval_edit.setEnabled(True)
        self.io_interval_edit.setEnabled(True)
        self.io_port_edit.setEnabled(True)
        self.start_button.setEnabled(self.config is not None)
        self.stop_button.setEnabled(False)
        if not self.fault:
            self.io_value.setText('IO7 — · 감시 정지')
            self.connection.setText("연결 종료")
            self.status.setText("정지 · 시작 버튼으로 다시 연결할 수 있습니다")
            self.log("정지 완료")
        if self.closing:
            QTimer.singleShot(0, self.close)

    def open_file(self):
        if not self.target.exists():
            QMessageBox.information(self, "저장 파일", "첫 데이터 저장 후 save.txt를 열 수 있습니다.")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.target))):
            QMessageBox.warning(self, "저장 파일", f"파일을 열 수 없습니다.\n{self.target}")

    def closeEvent(self, event):
        if self.worker is not None:
            self.closing = True
            self.stop_polling()
            event.ignore()
        else:
            event.accept()


STYLE = """
QMainWindow, QWidget { background: #f4f6f9; color: #172839; font-size: 14px; }
QLabel#title { font-size: 25px; font-weight: 700; }
QLabel#muted { color: #607285; font-size: 12px; }
QLabel#badge { color: #1e5877; background: #e4edf4; border-radius: 8px; padding: 9px 16px; }
QLabel#status { background: #e8eef5; border-radius: 6px; padding: 8px 12px; }
QLineEdit { background: white; border: 1px solid #b6c5d3; padding: 9px; border-radius: 5px; }
QPushButton { background: white; border: 1px solid #b6c5d3; border-radius: 5px; padding: 9px 22px; }
QPushButton:hover { background: #e8eef5; }
QPushButton#primary { background: #1c5684; color: white; border-color: #1c5684; }
QPushButton#primary:hover { background: #17466c; }
QPushButton:disabled { color: #8695a3; background: #e9edf2; border-color: #dbe2e9; }
QTableWidget { background: white; alternate-background-color: #f8fafc; border: 1px solid #dce4eb; border-radius: 6px; }
QTableWidget::item { padding: 4px 10px; }
QHeaderView::section { background: #eaf0f6; color: #3d5367; border: none; padding: 9px; font-weight: 600; }
QFrame#card { background: white; border: 1px solid #dce4eb; border-radius: 8px; }
QFrame#card QLabel { background: white; }
QLabel#number { font-size: 27px; font-weight: 650; color: #1c5684; }
QPlainTextEdit { background: #ffffff; border: 1px solid #dce4eb; border-radius: 6px; padding: 8px; font-size: 12px; }
"""


class InstanceLock:
    def __init__(self, endpoint):
        self.handle = None
        if sys.platform != "win32":
            return
        from ctypes import wintypes
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        digest = hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:24]
        self.handle = self.kernel.CreateMutexW(None, False, "Local\\PLC_TXT_" + digest)
        error = ctypes.get_last_error()
        if not self.handle:
            raise ctypes.WinError(error)
        if error == 183:
            self.close()
            raise RuntimeError("같은 PLC에 연결하는 프로그램이 이미 실행 중입니다.")

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(STYLE)
    directory = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    window = PlcWindow(directory)
    lock = None
    if window.config:
        try:
            lock = InstanceLock(f"{window.config.host.lower()}:{window.config.port}")
        except (OSError, RuntimeError) as error:
            QMessageBox.warning(None, "PLC 데이터 저장", str(error))
            return 1
    window.show()
    try:
        return app.exec()
    finally:
        if lock:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())

