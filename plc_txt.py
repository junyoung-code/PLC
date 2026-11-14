"""Save PLC data as TXT before acknowledging the request."""

import argparse
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

from plc import PlcError


_LINE_ENDINGS = {"LF": "\n", "CRLF": "\r\n"}


@dataclass(frozen=True)
class TxtConfig:
    a_address: str
    b_address: str
    data_addresses: tuple[str, ...]
    data_format: str
    path: Path
    encoding: str
    line_ending: str
    replace_policy: str

    def __post_init__(self):
        if any(not isinstance(address, str) or not re.fullmatch(r"%[A-Z]X[0-9]{1,13}", address)
               for address in (self.a_address, self.b_address)):
            raise ValueError("A and B must be XGT bit addresses")
        if self.a_address == self.b_address:
            raise ValueError("A and B must use different addresses")
        if not self.data_addresses or any(
            not isinstance(address, str) or not re.fullmatch(r"%[A-Z]W[0-9]{1,13}", address)
            for address in self.data_addresses
        ):
            raise ValueError("Provide an ordered list of XGT word addresses")
        if len(set(self.data_addresses)) != len(self.data_addresses):
            raise ValueError("Each PLC data word must use a different address")
        if self.data_format != "uint16_decimal_lines":
            raise ValueError("Supported data format: uint16_decimal_lines")
        if self.line_ending not in _LINE_ENDINGS:
            raise ValueError("Supported line endings: LF, CRLF")
        if self.replace_policy != "atomic_replace":
            raise ValueError("Supported replacement policy: atomic_replace")
        "".encode(self.encoding)  # Validate that this is a text encoding.


class TxtJobError(Exception):
    """Processing stopped. Check the PLC and TXT before resuming."""


class _State(Enum):
    STARTUP = auto()
    READY = auto()
    HELD = auto()
    STOPPED = auto()


def _replace_txt(path: Path, data: bytes) -> None:
    temporary = None
    try:
        # Use the target directory so the rename stays on the same filesystem.
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as error:
                logging.warning("Could not remove temporary TXT %s: %s", temporary, error)
        raise


def _is_word(value) -> bool:
    return type(value) is int and 0 <= value <= 0xFFFF


def save_and_acknowledge(plc, config: TxtConfig) -> None:
    """Save one accepted request and write B only after the TXT is replaced."""
    stage = "PLC data read failed"
    try:
        values = []
        for address in config.data_addresses:
            value = plc.read(address)
            if not _is_word(value):
                raise ValueError(f"invalid unsigned 16-bit word at {address}: {value!r}")
            values.append(value)

        stage = "TXT save failed"
        newline = _LINE_ENDINGS[config.line_ending]
        data = "".join(f"{value}{newline}" for value in values).encode(config.encoding)
        _replace_txt(config.path, data)

        stage = "TXT saved, but B=1 is unconfirmed; check the PLC before resuming"
        plc.write(config.b_address, 1)
    except (PlcError, OSError, ValueError) as error:
        raise TxtJobError(f"{stage}: {error}") from error


class TxtJob:
    """Poll sequentially using a PLC with read(address) and write(address, value).

    The simulated handshake allows a new request after observing A=0.
    Signal resets are owned by the simulated PLC; this job only writes B=1.
    """

    def __init__(self, plc, config: TxtConfig):
        self.plc = plc
        self.config = config
        self._state = _State.STARTUP

    def poll_once(self) -> bool:
        """Return True after a new TXT is saved and B is acknowledged."""
        if self._state is _State.STOPPED:
            raise TxtJobError("TXT job is stopped; check the TXT and PLC before resuming")

        config = self.config
        try:
            request = self.plc.read(config.a_address)
            if request not in (0, 1):
                raise ValueError(f"expected A to be 0 or 1, got {request!r}")
        except (PlcError, OSError, ValueError) as error:
            self._state = _State.STOPPED
            raise TxtJobError(f"PLC request read failed: {error}") from error

        if request == 0:
            self._state = _State.READY
            return False
        if self._state is _State.STARTUP:
            self._state = _State.STOPPED
            raise TxtJobError("A is already 1 at startup; check the PLC before resuming")
        if self._state is _State.HELD:
            return False

        self._state = _State.STOPPED
        save_and_acknowledge(self.plc, config)
        self._state = _State.HELD
        return True


class MockPlc:
    def __init__(self, memory):
        self.memory = memory

    def read(self, address):
        return self.memory[address]

    def write(self, address, value):
        self.memory[address] = value


def load_mock_settings(config_path: Path) -> tuple[TxtConfig, list[int]]:
    settings = json.loads(config_path.read_text(encoding="utf-8"))
    txt = settings["txt"]
    if not isinstance(txt["data_addresses"], list):
        raise ValueError("data_addresses must be a list")
    if not isinstance(txt["path"], str) or not txt["path"].strip():
        raise ValueError("provide a TXT output path")
    config = TxtConfig(**{
        **txt, "path": config_path.resolve().parent / txt["path"],
        "data_addresses": tuple(txt["data_addresses"]),
    })
    values = settings["mock_data_values"]
    if not isinstance(values, list) or len(values) != len(config.data_addresses):
        raise ValueError("provide one mock value per PLC data address")
    if not all(_is_word(value) for value in values):
        raise ValueError("mock values must be unsigned 16-bit words")
    return config, values


def _run_mock(config_path: Path) -> None:
    config, values = load_mock_settings(config_path)
    plc = MockPlc(dict(zip(config.data_addresses, values)))
    plc.memory[config.b_address] = 0
    job = TxtJob(plc, config)
    for request in (0, 1, 1):
        plc.memory[config.a_address] = request
        if job.poll_once():
            print(f"Mock PLC: saved {config.path}; B={plc.memory[config.b_address]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one PLC-to-TXT request with mock data.")
    parser.add_argument("--mock-config", required=True, type=Path, help="path to the simulation JSON")
    args = parser.parse_args()
    try:
        _run_mock(args.mock_config)
    except (TxtJobError, OSError, TypeError, ValueError, LookupError) as error:
        logging.error("Mock PLC stopped: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
