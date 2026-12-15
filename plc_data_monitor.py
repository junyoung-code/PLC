"""TXT-only handshake: reads A/B/data and writes B, never marking or GPIO."""

import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import perf_counter

from plc import PlcError
from plc_txt import _replace_txt


ADDRESSES = (9760, 9762, 9847, 9850)
SIDE_FILENAME = 'RL.txt'
SIDE_TEXT = {1: 'RH', 2: 'LH'}
DECIMAL_PLACES = range(5)


def format_d9847(value, places):
    if places == 0:
        return str(value)
    whole, fraction = divmod(value, 10 ** places)
    return f'{whole}.{fraction:0{places}d}'


def validate_interval(value):
    try:
        seconds = float(value)
    except (ValueError, TypeError) as error:
        raise ValueError("확인 주기는 0.1~3600초 사이의 숫자로 입력하세요.") from error
    if not math.isfinite(seconds) or not .1 <= seconds <= 3600:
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
    current_text: str | None = None
    saved_text: str | None = None
    saved_side: str | None = None
    saved_at: str | None = None
    save_ms: float | None = None
    side_save_ms: float | None = None
    ack_ms: float | None = None
    job_ms: float | None = None
    completed: bool = False
    events: list = field(default_factory=list)


class MonitorSession:
    def __init__(self, plc, path: Path, await_release=False, *, decimal_places=1):
        self.decimal_places = decimal_places
        self.plc = plc
        self.path = path
        self.side_path = path.with_name(SIDE_FILENAME)
        self.phase = 'ready'
        self.await_release = await_release
        self.last_snapshot = Snapshot()

    def poll_once(self, stop_event=None):
        if self.phase == 'failed':
            raise MonitorError('처리가 중단되었습니다. PLC와 파일 상태를 확인한 뒤 다시 시작하세요.')
        sample = Snapshot()
        self.last_snapshot = sample
        started = perf_counter()
        stage = 'PLC 데이터 읽기 실패'
        try:
            for address in ADDRESSES:
                if stop_event is not None and stop_event.is_set():
                    sample.status = '정지'
                    return sample
                read_started = perf_counter()
                value = self.plc.read(f'%DW{address}')
                if type(value) is not int or not 0 <= value <= 65535:
                    raise ValueError(f'D{address}의 워드 값이 올바르지 않습니다.')
                sample.values[address] = value
                sample.read_ms[address] = (perf_counter()-read_started)*1000
                if address == 9847:
                    sample.current_text = format_d9847(value, self.decimal_places)
            sample.poll_ms = (perf_counter()-started)*1000
            request, ack = sample.values[9760], sample.values[9762]
            if request not in (0, 1) or ack not in (0, 1):
                raise ValueError('D9760·D9762는 0 또는 1이어야 합니다.')
            if stop_event is not None and stop_event.is_set():
                sample.status = '정지'
                return sample

            side = SIDE_TEXT.get(sample.values[9850])
            if side is not None:
                stage = 'RL.txt 동기화 실패'
                expected = side.encode('ascii')
                try:
                    with self.side_path.open('rb') as stream:
                        matches = stream.read(len(expected) + 1) == expected
                except FileNotFoundError:
                    matches = False
                if not matches:
                    side_started = perf_counter()
                    _replace_txt(self.side_path, expected)
                    sample.side_save_ms = (perf_counter() - side_started) * 1000
                sample.saved_side = side

            if request == 0:
                if ack == 1:
                    stage = 'D9762=0 초기화 응답 확인 실패'
                    self.plc.write('%DW9762', 0)
                    sample.events.append('D9760=0 확인 → D9762=0 초기화 완료')
                self.await_release = False
                sample.status = '다음 데이터 요청 대기 · D9760=1 대기'
                return sample

            if ack == 1 or self.await_release:
                self.await_release = True
                sample.status = '수신완료 처리됨 · D9760=0 대기'
                return sample

            # An accepted request cannot be replayed after any uncertain side effect.
            self.phase = 'failed'
            self.await_release = True
            if side is None:
                raise ValueError(f"D9850은 1(RH) 또는 2(LH)여야 합니다. 읽은 값: {sample.values[9850]}")
            save_started = perf_counter()
            stage = 'TXT 저장 실패'
            _replace_txt(self.path, sample.current_text.encode('utf-8'))
            sample.save_ms = (perf_counter()-save_started)*1000
            sample.saved_text = sample.current_text
            sample.saved_at = datetime.now().astimezone().isoformat(timespec='seconds')
            # Finish this accepted save/ack even if Stop arrives during file replacement.
            stage = '파일 저장 완료 · D9762 응답 확인 실패. PLC와 파일을 확인하세요'
            ack_started = perf_counter()
            self.plc.write('%DW9762', 1)
            sample.ack_ms = (perf_counter()-ack_started)*1000
            sample.job_ms = (perf_counter()-started)*1000
            sample.completed = True
            sample.status = '저장 및 수신완료 응답 성공 · D9760=0 대기'
            self.phase = 'ready'
            return sample
        except (PlcError, OSError, ValueError) as error:
            self.phase = 'failed'
            sample.poll_ms = (perf_counter()-started)*1000
            sample.status = f'{stage} — {error}'
            raise MonitorError(sample.status) from error
