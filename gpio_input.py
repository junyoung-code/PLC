"""Numato IO7 input sampling. No output or power-on configuration commands."""

import math
import re
import threading
from dataclasses import dataclass
from time import perf_counter

import serial
from serial.tools import list_ports


class GpioError(Exception):
    pass


def validate_io_interval(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("IO7 확인 주기는 0.01~3600초 사이의 숫자로 입력하세요.") from error
    if not math.isfinite(seconds) or not .01 <= seconds <= 3600:
        raise ValueError("IO7 확인 주기는 0.01~3600초 사이의 숫자로 입력하세요.")
    return seconds


class NumatoInput:
    def __init__(self, port, timeout=.5):
        self.port = port
        self.timeout = timeout
        self.serial = None

    def __enter__(self):
        device = next((p for p in list_ports.comports() if p.device.upper() == self.port.upper()), None)
        if device is None or (device.vid, device.pid) != (0x2A19, 0x0800):
            raise GpioError(f"{self.port}: Numato 8채널 GPIO 장치를 찾을 수 없습니다.")
        connection = serial.Serial(port=None, baudrate=9600, timeout=.02,
                                   write_timeout=self.timeout, xonxoff=False,
                                   rtscts=False, dsrdtr=False)
        connection.dtr = False
        connection.rts = False
        connection.port = self.port
        try:
            connection.open()
            connection.reset_input_buffer()
        except Exception:
            connection.close()
            raise
        self.serial = connection
        return self

    def __exit__(self, *args):
        if self.serial is not None:
            self.serial.close()

    def read_io7(self):
        command = b'gpio read 7\r'
        if self.serial.write(command) != len(command):
            raise GpioError("IO7 조회 명령을 모두 전송하지 못했습니다.")
        deadline = perf_counter() + self.timeout
        response = bytearray()
        while perf_counter() < deadline and len(response) < 128:
            response.extend(self.serial.read_until(b'>', size=128-len(response)))
            if b'>' in response:
                match = re.fullmatch(rb'gpio read 7[\r\n]+(0|1|on|off)[\r\n]+>', response)
                if match is None:
                    raise GpioError(f"IO7 응답 형식 오류: {bytes(response)!r}")
                return int(match[1] in (b'1', b'on'))
        raise GpioError("IO7 응답 시간 초과 또는 응답 길이 오류")


@dataclass(frozen=True)
class InputSample:
    level: int
    at: float
    read_ms: float
    gap_ms: float | None
    last_high_at: float | None
    fall_at: float | None
    fall_high_at: float | None


class GpioState:
    """Thread-safe latest level plus latched falling-edge timestamp."""
    def __init__(self):
        self.lock = threading.Lock()
        self.sample = None
        self.error = None

    def update(self, level, at, read_ms):
        if type(level) is not int or level not in (0, 1):
            raise GpioError("IO7 값은 0 또는 1이어야 합니다.")
        with self.lock:
            old = self.sample
            high = at if level == 1 else old.last_high_at if old else None
            fall = old.fall_at if old else None
            fall_high = old.fall_high_at if old else None
            if old and old.level == 1 and level == 0:
                fall, fall_high = at, old.last_high_at
            self.sample = InputSample(level, at, read_ms,
                (at-old.at)*1000 if old else None, high, fall, fall_high)
            return self.sample

    def fail(self, error):
        with self.lock:
            self.error = str(error)

    def get(self, now, max_age):
        with self.lock:
            if self.error is not None:
                raise GpioError(f"IO7 통신 오류 — {self.error}")
            if self.sample is None or now-self.sample.at > max_age:
                raise GpioError("IO7 최신 입력을 확인할 수 없습니다.")
            return self.sample


class GpioSampler:
    def __init__(self, port, interval, stop_event, on_sample=None, reader_factory=None):
        self.port = port
        self.interval = validate_io_interval(interval)
        self.stop = stop_event
        self.on_sample = on_sample
        self.reader_factory = reader_factory or NumatoInput
        self.state = GpioState()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.run, name='IO7 input', daemon=True)

    def __enter__(self):
        self.thread.start()
        if not self.ready.wait(2):
            self.stop.set()
            self.thread.join()
            raise GpioError("IO7 연결 시간 초과")
        try:
            self.get_sample()
        except Exception:
            self.stop.set()
            self.thread.join()
            raise
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join()

    def get_sample(self):
        return self.state.get(perf_counter(), max(1, self.interval*3))

    def run(self):
        try:
            with self.reader_factory(self.port) as reader:
                while not self.stop.is_set():
                    started = perf_counter()
                    value = reader.read_io7()
                    now = perf_counter()
                    sample = self.state.update(value, now, (now-started)*1000)
                    self.ready.set()
                    if self.on_sample:
                        self.on_sample(sample)
                    self.stop.wait(max(0, self.interval-(perf_counter()-started)))
        except Exception as error:
            self.state.fail(error)
            self.stop.set()
        finally:
            self.ready.set()
