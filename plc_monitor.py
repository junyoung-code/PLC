"""First-stage PLC-to-TXT session, independent of the graphical interface."""

import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import perf_counter

from plc import PlcError
from plc_txt import _replace_txt


ADDRESSES = (9760, 9762, 9764, 9766, 9847)


def validate_interval(value):
    try:
        seconds = float(value)
    except (ValueError, TypeError) as error:
        raise ValueError("확인 주기는 0.1~3600초 사이의 숫자로 입력하세요.") from error
    if not math.isfinite(seconds) or not 0.1 <= seconds <= 3600:
        raise ValueError("확인 주기는 0.1~3600초 사이의 숫자로 입력하세요.")
    return seconds


class MonitorError(Exception):
    pass


@dataclass
class Snapshot:
    values: dict = field(default_factory=dict)
    read_ms: dict = field(default_factory=dict)
    poll_ms: float = 0
    status: str = "연결 중"
    saved_text: str | None = None
    saved_at: str | None = None
    save_ms: float | None = None
    ack_ms: float | None = None
    job_ms: float | None = None
    completed: bool = False


class MonitorSession:
    """Save whenever A=1/B=0; the PLC owns clearing its signals."""

    def __init__(self, plc, path: Path):
        self.plc = plc
        self.path = path
        self.phase = "ready"
        self.last_snapshot = Snapshot()

    def poll_once(self, stop_event=None):
        if self.phase == "failed":
            raise MonitorError("처리가 중단되었습니다. PLC 상태를 확인한 뒤 다시 시작하세요.")
        sample = Snapshot()
        self.last_snapshot = sample
        started = perf_counter()
        stage = "PLC 데이터 읽기 실패"
        try:
            for address in ADDRESSES:
                if stop_event is not None and stop_event.is_set():
                    sample.status = "정지"
                    return sample
                read_started = perf_counter()
                value = self.plc.read(f"%DW{address}")
                if type(value) is not int or not 0 <= value <= 65535:
                    raise ValueError(f"D{address}의 워드 값이 올바르지 않습니다.")
                sample.values[address] = value
                sample.read_ms[address] = (perf_counter() - read_started) * 1000
            sample.poll_ms = (perf_counter() - started) * 1000
            request = sample.values[9760]
            acknowledgement = sample.values[9762]
            if request not in (0, 1) or acknowledgement not in (0, 1):
                raise ValueError("D9760과 D9762는 0 또는 1이어야 합니다.")

            if acknowledgement == 1:
                sample.status = "수신완료 상태 · D9762=0 대기"
                return sample
            if request == 0:
                sample.status = "요청 대기"
                return sample
            if stop_event is not None and stop_event.is_set():
                sample.status = "정지"
                return sample

            # Consume before any side effect. Failure can never retry this request.
            self.phase = "failed"
            value = sample.values[9847]
            formatted = f"{value // 100}.{value % 100:02d}"
            stage = "TXT 저장 실패"
            save_started = perf_counter()
            _replace_txt(self.path, formatted.encode("utf-8"))
            sample.save_ms = (perf_counter() - save_started) * 1000
            sample.saved_text = formatted
            sample.saved_at = datetime.now().astimezone().isoformat(timespec="seconds")

            stage = "파일 저장 완료 · D9762 응답 확인 실패. PLC와 파일을 확인하세요"
            ack_started = perf_counter()
            self.plc.write("%DW9762", 1)
            sample.ack_ms = (perf_counter() - ack_started) * 1000
            sample.job_ms = (perf_counter() - started) * 1000
            sample.completed = True
            sample.status = "저장 및 수신완료 응답 성공 · D9762=0 대기"
            self.phase = "ready"
            return sample
        except (PlcError, OSError, ValueError) as error:
            self.phase = "failed"
            sample.poll_ms = (perf_counter() - started) * 1000
            sample.status = f"{stage} — {error}"
            raise MonitorError(sample.status) from error
