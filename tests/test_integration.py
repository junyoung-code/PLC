import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from integration import IntegrationError, IntegrationJob
from marking import MarkingOutcome, MockSdk
from plc import PlcTimeoutError
from plc_txt import TxtConfig


PROJECT = Path(__file__).resolve().parents[1]
A, B, C, D = "%MX100", "%MX101", "%MX102", "%MX103"
WORDS = ("%DW100", "%DW101", "%DW102")


class FakePlc:
    def __init__(self, target):
        self.target = target
        self.events = []
        self.memory = dict.fromkeys((A, B, C, D), 0)
        self.memory.update(zip(WORDS, (123, 0, 65535)))
        self.failed_read = None
        self.failed_write = None
        self.apply_failed_write = False

    def read(self, address):
        if address == self.failed_read:
            raise PlcTimeoutError("simulated read timeout")
        return self.memory[address]

    def write(self, address, value):
        self.events.append(("write", address, value, self.target.read_bytes()))
        if address == self.failed_write:
            if self.apply_failed_write:
                self.memory[address] = value
            raise PlcTimeoutError("simulated missing write acknowledgement")
        self.memory[address] = value

    def reset(self):
        self.memory.update(dict.fromkeys((A, B, C, D), 0))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "mark.txt"
        self.config = TxtConfig(A, B, WORDS, "uint16_decimal_lines", self.target,
                                "utf-8", "LF", "atomic_replace")
        self.plc = FakePlc(self.target)
        plc = self.plc

        class RecordingSdk(MockSdk):
            def mark(self, data):
                result = super().mark(data)
                plc.events.append(("mark", plc.memory[B], plc.memory[C], result, data))
                return result

        self.sdk = RecordingSdk(MarkingOutcome.COMPLETED)
        self.job = self.new_controller()

    def new_controller(self):
        return IntegrationJob(self.plc, self.config, C, D, self.sdk)

    def save_and_wait_for_c(self):
        self.assertFalse(self.job.poll_once())
        self.plc.memory[A] = 1
        self.assertFalse(self.job.poll_once())

    def assert_halted(self):
        events = self.plc.events.copy()
        self.plc.reset()
        with self.assertRaisesRegex(IntegrationError, "stopped"):
            self.job.poll_once()
        self.plc.memory[A] = 1
        with self.assertRaisesRegex(IntegrationError, "stopped"):
            self.job.poll_once()
        self.assertEqual(self.plc.events, events)

    def test_held_requests_mark_once_and_next_cycle_uses_fresh_txt(self):
        self.target.write_bytes(b"stale")
        self.save_and_wait_for_c()
        first = b"123\n0\n65535\n"
        self.assertFalse(self.job.poll_once())
        self.assertEqual(self.plc.events, [("write", B, 1, first)])
        self.plc.memory[C] = 1
        self.assertTrue(self.job.poll_once())
        self.assertFalse(self.job.poll_once())
        self.assertFalse(self.job.poll_once())
        self.assertEqual(self.plc.events, [
            ("write", B, 1, first),
            ("mark", 1, 1, MarkingOutcome.COMPLETED, first),
            ("write", D, 1, first),
        ])
        self.plc.memory.update({A: 0, C: 0})
        self.assertFalse(self.job.poll_once())  # B and D still belong to the first job.
        self.plc.memory[A] = 1
        self.assertFalse(self.job.poll_once())
        self.assertEqual(len(self.plc.events), 3)

        self.plc.reset()
        self.plc.memory.update(zip(WORDS, (456, 7, 9)))
        self.save_and_wait_for_c()
        self.plc.memory[C] = 1
        self.assertTrue(self.job.poll_once())
        second = b"456\n7\n9\n"
        self.assertEqual(self.sdk.requests, [first, second])
        self.assertEqual(self.plc.events[3:], [
            ("write", B, 1, second),
            ("mark", 1, 1, MarkingOutcome.COMPLETED, second),
            ("write", D, 1, second),
        ])

    def test_c_before_b_blocks_both_simultaneous_and_c_only_requests(self):
        self.target.write_bytes(b"stale")
        for a in (0, 1):
            with self.subTest(a=a):
                self.plc.reset()
                self.job = self.new_controller()
                self.assertFalse(self.job.poll_once())
                self.plc.memory.update({A: a, C: 1})
                with self.assertRaises(IntegrationError):
                    self.job.poll_once()
                self.assertEqual(self.plc.events, [])
                self.assertEqual(self.target.read_bytes(), b"stale")

    def test_restart_blocks_any_stale_signal_and_never_marks_old_txt(self):
        self.target.write_bytes(b"stale")
        for address in (A, B, C, D):
            with self.subTest(address=address):
                self.plc.reset()
                self.plc.memory[address] = 1
                self.job = self.new_controller()
                with self.assertRaisesRegex(IntegrationError, "startup"):
                    self.job.poll_once()
                self.assert_halted()
                self.assertEqual(self.plc.events, [])
                self.assertEqual(self.target.read_bytes(), b"stale")

    def test_restart_after_success_does_not_mark_again_and_low_start_is_idle(self):
        self.save_and_wait_for_c()
        self.plc.memory[C] = 1
        self.assertTrue(self.job.poll_once())
        events = self.plc.events.copy()
        with self.assertRaisesRegex(IntegrationError, "startup"):
            self.new_controller().poll_once()
        self.plc.reset()
        self.assertFalse(self.new_controller().poll_once())
        self.assertEqual(self.plc.events, events)

    def test_d_ack_failure_never_retries_d_or_marks_again_even_on_restart(self):
        for applied in (False, True):
            with self.subTest(applied=applied):
                self.plc.reset()
                self.plc.events.clear()
                self.job = self.new_controller()
                self.save_and_wait_for_c()
                self.plc.memory[C] = 1
                self.plc.failed_write, self.plc.apply_failed_write = D, applied
                with self.assertRaisesRegex(IntegrationError, "D=1 is unconfirmed"):
                    self.job.poll_once()
                self.assertEqual(self.plc.memory[D], int(applied))
                with self.assertRaisesRegex(IntegrationError, "startup"):
                    self.new_controller().poll_once()
                self.assert_halted()
                self.assertEqual([event[0] for event in self.plc.events], ["write", "mark", "write"])
                self.assertEqual(self.plc.events[-1][1:3], (D, 1))

    def test_unsuccessful_marking_halts_without_d_even_if_c_stays_high(self):
        for outcome in (MarkingOutcome.STOPPED, MarkingOutcome.ERROR, MarkingOutcome.UNKNOWN):
            with self.subTest(outcome=outcome):
                self.plc.reset()
                self.plc.events.clear()
                self.job = self.new_controller()
                self.sdk.outcome = outcome
                self.save_and_wait_for_c()
                self.plc.memory[C] = 1
                with self.assertRaisesRegex(IntegrationError, outcome.value):
                    self.job.poll_once()
                with self.assertRaisesRegex(IntegrationError, "stopped"):
                    self.job.poll_once()
                self.assert_halted()
                self.assertEqual([event[0] for event in self.plc.events], ["write", "mark"])
                self.assertEqual(self.plc.memory[D], 0)

    def test_save_failure_keeps_previous_txt_without_b_marking_or_d(self):
        self.target.write_bytes(b"stale")
        self.assertFalse(self.job.poll_once())
        self.plc.memory[A] = 1
        with patch("plc_txt.os.replace", side_effect=PermissionError("simulated save failure")):
            with self.assertRaisesRegex(IntegrationError, "TXT save failed"):
                self.job.poll_once()
        self.assertEqual(self.target.read_bytes(), b"stale")
        self.assert_halted()
        self.assertEqual(self.plc.events, [])

    def test_lost_b_ack_halts_even_if_plc_applies_b_and_raises_c(self):
        self.assertFalse(self.job.poll_once())
        self.plc.memory[A] = 1
        self.plc.failed_write, self.plc.apply_failed_write = B, True
        with self.assertRaisesRegex(IntegrationError, "B=1 is unconfirmed"):
            self.job.poll_once()
        self.assertEqual(self.plc.memory[B], 1)
        self.plc.memory[C] = 1
        with self.assertRaisesRegex(IntegrationError, "stopped"):
            self.job.poll_once()
        self.assert_halted()
        self.assertEqual(self.plc.events, [("write", B, 1, b"123\n0\n65535\n")])

    def test_plc_disconnect_while_waiting_for_c_halts_without_marking(self):
        self.save_and_wait_for_c()
        self.plc.failed_read = C
        with self.assertRaisesRegex(IntegrationError, "C.*read"):
            self.job.poll_once()
        self.plc.failed_read = None
        self.plc.memory[C] = 1
        with self.assertRaisesRegex(IntegrationError, "stopped"):
            self.job.poll_once()
        self.assert_halted()
        self.assertEqual(self.plc.events, [("write", B, 1, b"123\n0\n65535\n")])

    def test_mock_cli_reports_one_complete_cycle_and_failed_marking(self):
        settings = json.loads((PROJECT / "txt-mock-config.json").read_text(encoding="utf-8"))
        settings["txt"]["path"] = self.target.name
        config_path = self.target.parent / "mock.json"
        config_path.write_text(json.dumps(settings), encoding="utf-8")
        for outcome, code in (("completed", 0), ("unknown", 1)):
            with self.subTest(outcome=outcome):
                result = subprocess.run(
                    [sys.executable, "-B", str(PROJECT / "integration.py"), "--mock-config",
                     config_path.name, "--outcome", outcome],
                    cwd=config_path.parent, capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn("requests=1", result.stdout)
                self.assertIn(f"D={int(code == 0)}", result.stdout)
                self.assertIn(outcome, result.stdout + result.stderr)
                self.assertEqual(self.target.read_bytes(), b"123\n0\n65535\n")
