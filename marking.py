"""Submit one TXT snapshot to the simulated marking SDK."""

import argparse
import json
import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from threading import Lock
from typing import Optional


class MarkingOutcome(Enum):
    """Application outcomes; these values do not describe any vendor API."""

    COMPLETED = "completed"
    STOPPED = "stopped"
    ERROR = "error"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class MarkingResult:
    outcome: MarkingOutcome
    detail: str = ""


class MarkingJob:
    """One in-process request. A new, authorized request needs a new job.

    The application adapter's mark(data) takes TXT bytes and returns a
    MarkingOutcome. This interface makes no assumptions about the real SDK.
    """

    def __init__(self, path: Path, sdk):
        self.path = path
        self.sdk = sdk
        self._lock = Lock()
        self._result: Optional[MarkingResult] = None

    def run(self) -> MarkingResult:
        """Read at execution time and submit at most once, regardless of outcome."""
        with self._lock:
            if self._result is None:
                self._run_once()
            return self._result

    def _run_once(self) -> None:
        try:
            data = self.path.read_bytes()
        except OSError as error:
            self._result = MarkingResult(MarkingOutcome.ERROR, f"TXT read failed: {error}")
            return
        if not data:
            self._result = MarkingResult(MarkingOutcome.ERROR, "TXT is empty; marking was not requested")
            return

        # If an interruption propagates during the call, this job still cannot resubmit.
        self._result = MarkingResult(MarkingOutcome.UNKNOWN, "Marking completion was not confirmed")
        try:
            outcome = self.sdk.mark(data)
        except Exception as error:
            self._result = MarkingResult(
                MarkingOutcome.UNKNOWN, f"Marking call raised {type(error).__name__}: {error}"
            )
        else:
            if isinstance(outcome, MarkingOutcome):
                self._result = MarkingResult(outcome)
            else:
                self._result = MarkingResult(MarkingOutcome.UNKNOWN, "Unrecognized marking response")


class MockSdk:
    """In-memory SDK stand-in that records the bytes received by each call."""

    def __init__(self, outcome: MarkingOutcome):
        self.outcome = outcome
        self.requests: list[bytes] = []

    def mark(self, data: bytes) -> MarkingOutcome:
        self.requests.append(data)
        return self.outcome


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate one marking job using the PLC-to-TXT output.")
    parser.add_argument("--mock-config", required=True, type=Path, help="PLC-to-TXT simulation JSON")
    parser.add_argument("--outcome", choices=[outcome.value for outcome in MarkingOutcome],
                        default=MarkingOutcome.COMPLETED.value, help="simulated marking outcome")
    args = parser.parse_args()
    try:
        settings = json.loads(args.mock_config.read_text(encoding="utf-8"))
        txt_path = settings["txt"]["path"]
        if not isinstance(txt_path, str) or not txt_path.strip():
            raise ValueError("provide a TXT path")
        path = args.mock_config.resolve().parent / txt_path
    except (OSError, KeyError, TypeError, ValueError) as error:
        logging.error("Mock SDK configuration failed: %s", error)
        return 1

    sdk = MockSdk(MarkingOutcome(args.outcome))
    result = MarkingJob(path, sdk).run()
    print(f"Mock SDK: outcome={result.outcome.value} requests={len(sdk.requests)} path={path}")
    for data in sdk.requests:
        print(f"TXT payload: {data!r}")
    if result.detail:
        print(result.detail)
    return 0 if result.outcome is MarkingOutcome.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
