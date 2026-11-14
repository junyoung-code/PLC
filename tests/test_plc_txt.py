import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from plc import PlcResponseError, PlcTimeoutError
from plc_txt import TxtConfig, TxtJob, TxtJobError


A, B = "%MX100", "%MX101"
DATA = ("%DW100", "%DW101", "%DW102")


class FakePlc:
    def __init__(self, target):
        self.memory = {A: 0, B: 0, **dict(zip(DATA, (123, 0, 65535)))}
        self.target = target
        self.requests = []
        self.txt_at_ack = []
        self.read_failure = None
        self.lose_ack = False

    def read(self, address):
        self.requests.append(("read", address))
        if address == self.read_failure:
            raise PlcResponseError(0xFFFF, 0x21)
        return self.memory[address]

    def write(self, address, value):
        self.requests.append(("write", address, value))
        self.txt_at_ack.append(self.target.read_bytes())
        self.memory[address] = value
        if self.lose_ack:
            raise PlcTimeoutError("simulated missing write acknowledgement")


class TxtJobTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "mark.txt"
        self.plc = FakePlc(self.target)
        self.job = self.make_job()

    def make_job(self, encoding="utf-8", line_ending="LF"):
        return TxtJob(self.plc, TxtConfig(
            a_address=A, b_address=B, data_addresses=DATA,
            data_format="uint16_decimal_lines", path=self.target,
            encoding=encoding, line_ending=line_ending, replace_policy="atomic_replace",
        ))

    def request(self):
        self.assertFalse(self.job.poll_once())
        self.plc.memory[A] = 1

    def assert_stopped(self):
        before = self.plc.requests.copy()
        for level in (1, 0, 1):
            self.plc.memory[A] = level
            with self.assertRaisesRegex(TxtJobError, "stopped"):
                self.job.poll_once()
        self.assertEqual(self.plc.requests, before)

    def test_reads_in_order_and_replaces_txt_before_writing_b(self):
        self.target.write_bytes(b"old file with trailing bytes")
        self.request()
        self.assertTrue(self.job.poll_once())
        self.assertEqual(self.target.read_bytes(), b"123\n0\n65535\n")
        self.assertEqual(self.plc.txt_at_ack, [b"123\n0\n65535\n"])
        self.assertEqual(self.plc.requests, [
            ("read", A), ("read", A), ("read", DATA[0]), ("read", DATA[1]),
            ("read", DATA[2]), ("write", B, 1),
        ])
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_uses_configured_encoding_and_line_ending(self):
        self.job = self.make_job(encoding="utf-16-le", line_ending="CRLF")
        self.request()
        self.assertTrue(self.job.poll_once())
        self.assertEqual(self.target.read_bytes(), bytes.fromhex(
            "31 00 32 00 33 00 0d 00 0a 00 30 00 0d 00 0a 00 "
            "36 00 35 00 35 00 33 00 35 00 0d 00 0a 00"
        ))

    def test_replace_failure_preserves_old_txt_and_stops_without_b(self):
        self.target.write_bytes(b"old")
        self.request()

        def reject_replacement(temporary, target):
            self.assertEqual(Path(temporary).parent, self.target.parent)
            self.assertEqual(Path(temporary).read_bytes(), b"123\n0\n65535\n")
            self.assertEqual(Path(target).read_bytes(), b"old")
            raise PermissionError("simulated replacement failure")

        with patch("plc_txt.os.replace", side_effect=reject_replacement) as replace:
            with self.assertRaisesRegex(TxtJobError, "TXT save"):
                self.job.poll_once()
            self.assert_stopped()
        self.assertEqual(replace.call_count, 1)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])
        self.assertFalse(self.plc.txt_at_ack)
        self.assertEqual(self.plc.memory[B], 0)

    def test_held_request_does_not_repeat_and_observed_low_rearms(self):
        self.request()
        self.assertTrue(self.job.poll_once())
        # A rewrite on the held request must be visible even if it reused old data.
        self.target.write_bytes(b"observer marker")
        self.plc.memory[DATA[0]] = 456
        before = self.plc.requests.copy()
        self.assertFalse(self.job.poll_once())
        self.assertFalse(self.job.poll_once())
        self.assertEqual(self.target.read_bytes(), b"observer marker")
        self.assertEqual(self.plc.requests, before + [("read", A), ("read", A)])

        # Only the simulated PLC resets A/B. The application never writes zero.
        self.plc.memory.update({A: 0, B: 0})
        self.request()
        self.assertTrue(self.job.poll_once())
        self.assertEqual(self.plc.txt_at_ack, [b"123\n0\n65535\n", b"456\n0\n65535\n"])

    def test_missing_b_ack_keeps_txt_and_stops_without_retry(self):
        self.request()
        self.plc.lose_ack = True
        with self.assertRaisesRegex(TxtJobError, "B.*unconfirmed"):
            self.job.poll_once()
        self.assertEqual(self.target.read_bytes(), b"123\n0\n65535\n")
        self.assertEqual(self.plc.memory[B], 1)  # The PLC may have applied the write.
        self.assertEqual(self.plc.txt_at_ack, [b"123\n0\n65535\n"])
        self.assert_stopped()

    def test_startup_with_a_high_stops_without_processing(self):
        self.plc.memory[A] = 1
        with self.assertRaisesRegex(TxtJobError, "A is already 1 at startup"):
            self.job.poll_once()
        self.assertEqual(self.plc.requests, [("read", A)])
        self.assertFalse(self.target.exists())
        self.assert_stopped()

    def test_data_read_failure_leaves_previous_txt_and_never_writes_b(self):
        self.target.write_bytes(b"old")
        self.request()
        self.plc.read_failure = DATA[1]
        with self.assertRaisesRegex(TxtJobError, "PLC data read"):
            self.job.poll_once()
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse(self.plc.txt_at_ack)
        self.assert_stopped()


class MockCliTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(__file__).resolve().parents[1]
        self.config = Path(folder.name) / "mock.json"
        self.target = self.config.parent / "txt-demo-output.txt"
        self.config.write_bytes((self.project / "txt-mock-config.json").read_bytes())

    def run_mock(self):
        return subprocess.run(
            [sys.executable, "-B", str(self.project / "plc_txt.py"),
             "--mock-config", str(self.config)],
            cwd=self.project, capture_output=True, text=True, timeout=5,
        )

    def test_mock_config_runs_from_another_directory(self):
        result = self.run_mock()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), b"123\n0\n65535\n")
        self.assertEqual(result.stdout.count("B=1"), 1)

    def test_mock_rejects_duplicate_data_addresses_without_replacing_txt(self):
        settings = json.loads(self.config.read_text(encoding="utf-8"))
        addresses = settings["txt"]["data_addresses"]
        addresses[1] = addresses[0]
        self.config.write_text(json.dumps(settings), encoding="utf-8")
        self.target.write_bytes(b"old")

        result = self.run_mock()
        self.assertEqual(result.returncode, 1, (result.stdout, self.target.read_bytes()))
        self.assertIn("different", result.stderr)
        self.assertNotIn("B=1", result.stdout)
        self.assertEqual(self.target.read_bytes(), b"old")
