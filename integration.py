"""Run the A/B/C/D handshake against a simulated PLC and marking SDK."""

import argparse
import logging
import re
from enum import Enum, auto
from pathlib import Path
from threading import Lock

from marking import MarkingJob, MarkingOutcome, MockSdk
from plc import PlcError
from plc_txt import MockPlc, TxtConfig, TxtJobError, load_mock_settings, save_and_acknowledge


_MOCK_C = "%MX102"
_MOCK_D = "%MX103"


class IntegrationError(Exception):
    """Processing halted. Inspect the PLC, TXT and marking result before resuming."""


class _State(Enum):
    STARTUP = auto()
    WAIT_A = auto()
    WAIT_C = auto()
    WAIT_RESET = auto()
    STOPPED = auto()


class IntegrationJob:
    """One controller for the mock PLC handshake.

    The PLC holds A through completion, raises C after B and resets all four
    bits after checking D. A new controller must first observe all bits low.
    """

    def __init__(self, plc, txt_config: TxtConfig, c_address: str, d_address: str, sdk):
        addresses = (txt_config.a_address, txt_config.b_address, c_address, d_address)
        if any(not isinstance(address, str) or not re.fullmatch(r"%[A-Z]X[0-9]{1,13}", address)
               for address in (c_address, d_address)):
            raise ValueError("C and D must be XGT bit addresses")
        if len(set(addresses)) != 4:
            raise ValueError("A, B, C and D must use different addresses")
        self._plc = plc
        self._txt = txt_config
        self._addresses = addresses
        self._sdk = sdk
        self._state = _State.STARTUP
        self._lock = Lock()

    def _read_bit(self, signal: str, address: str) -> int:
        try:
            value = self._plc.read(address)
        except (PlcError, OSError, ValueError) as error:
            raise IntegrationError(f"{signal} read failed: {error}") from error
        if type(value) is not int or value not in (0, 1):
            raise IntegrationError(f"{signal} must be 0 or 1, got {value!r}")
        return value

    def poll_once(self) -> bool:
        """Return True only when this poll receives acknowledgement of D=1."""
        with self._lock:
            if self._state is _State.STOPPED:
                raise IntegrationError("Integration stopped; check the PLC, TXT and marking result")
            try:
                return self._poll_once()
            except BaseException:
                self._state = _State.STOPPED
                raise

    def _poll_once(self) -> bool:
        a, b, c, d = (self._read_bit(signal, address)
                      for signal, address in zip("ABCD", self._addresses))
        all_low = not (a or b or c or d)

        if self._state is _State.STARTUP:
            if not all_low:
                raise IntegrationError(f"Nonzero signals at startup (A={a} B={b} C={c} D={d})")
            self._state = _State.WAIT_A
            return False

        if self._state is _State.WAIT_RESET:
            if all_low:
                self._state = _State.WAIT_A
            return False

        if self._state is _State.WAIT_A:
            if b or c or d:
                raise IntegrationError(f"Unexpected signal before B acknowledgement (B={b} C={c} D={d})")
            if a:
                try:
                    save_and_acknowledge(self._plc, self._txt)
                except TxtJobError as error:
                    raise IntegrationError(str(error)) from error
                self._state = _State.WAIT_C
            return False

        if not a or not b or d:
            raise IntegrationError(f"Unexpected signal while waiting for C (A={a} B={b} D={d})")
        if not c:
            return False

        result = MarkingJob(self._txt.path, self._sdk).run()
        if result.outcome is not MarkingOutcome.COMPLETED:
            detail = f" ({result.detail})" if result.detail else ""
            raise IntegrationError(f"Marking {result.outcome.value}{detail}")
        try:
            self._plc.write(self._addresses[3], 1)
        except (PlcError, OSError, ValueError) as error:
            raise IntegrationError(f"Marking completed, but D=1 is unconfirmed: {error}") from error
        self._state = _State.WAIT_RESET
        return True


def _run_mock(config_path: Path, outcome: MarkingOutcome) -> bool:
    config, values = load_mock_settings(config_path)
    a, b = config.a_address, config.b_address
    plc = MockPlc(dict(zip(config.data_addresses, values)))
    sdk = MockSdk(outcome)
    job = IntegrationJob(plc, config, _MOCK_C, _MOCK_D, sdk)
    plc.memory.update(dict.fromkeys((a, b, _MOCK_C, _MOCK_D), 0))

    try:
        job.poll_once()
        plc.memory[a] = 1
        job.poll_once()
        if plc.memory[b] == 1:
            plc.memory[_MOCK_C] = 1
        completed = job.poll_once()
        job.poll_once()  # Keep A and C high for another poll.
        return completed
    finally:
        print(f"Mock integration: B={plc.memory[b]} D={plc.memory[_MOCK_D]} requests={len(sdk.requests)}")
        for data in sdk.requests:
            print(f"TXT payload: {data!r}")
        if plc.memory[_MOCK_D] == 1:
            print("Marking completed")


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate one complete PLC marking cycle.")
    parser.add_argument("--mock-config", required=True, type=Path, help="PLC-to-TXT simulation JSON")
    parser.add_argument("--outcome", type=MarkingOutcome, choices=list(MarkingOutcome),
                        default=MarkingOutcome.COMPLETED, metavar="{completed,stopped,error,unknown}")
    args = parser.parse_args()
    try:
        return 0 if _run_mock(args.mock_config, args.outcome) else 1
    except (IntegrationError, OSError, TypeError, ValueError, LookupError) as error:
        logging.error("Mock integration stopped: %s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
