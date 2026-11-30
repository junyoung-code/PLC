import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from plc import PlcTimeoutError
from plc_monitor import MonitorSession, MonitorError, validate_interval


class FakePlc:
    def __init__(self):
        self.values = {address: 0 for address in (9760, 9762, 9764, 9766, 9847)}
        self.writes = []
        self.on_write = None
        self.read_error = None

    def read(self, address):
        if self.read_error:
            raise self.read_error
        return self.values[int(address[3:])]

    def write(self, address, value):
        self.writes.append((address, value))
        self.values[int(address[3:])] = value
        if self.on_write:
            self.on_write()


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "save.txt"
        self.path.write_bytes(b"old")
        self.plc = FakePlc()
        self.session = MonitorSession(self.plc, self.path)

    def arm(self):
        self.session.poll_once()
        self.plc.values[9760] = 1

    def test_format_save_before_ack_and_held_request_once(self):
        self.arm()
        self.plc.values[9847] = 1234
        self.plc.on_write = lambda: self.assertEqual(self.path.read_bytes(), b"12.34")
        first = self.session.poll_once()
        self.assertTrue(first.completed)
        self.assertEqual(first.saved_text, "12.34")
        self.assertGreaterEqual(first.job_ms, 0)
        self.assertEqual(set(first.read_ms), {9760, 9762, 9764, 9766, 9847})
        self.assertFalse(self.session.poll_once().completed)
        self.assertEqual(self.plc.writes, [("%DW9762", 1)])

    def test_request_reset_clears_ack_and_next_request_saves(self):
        self.arm()
        self.session.poll_once()
        self.plc.values[9760] = 0
        self.session.poll_once()
        self.plc.values[9760] = 1
        self.session.poll_once()
        self.assertEqual(self.plc.writes, [("%DW9762", 1), ("%DW9762", 0), ("%DW9762", 1)])
        self.plc.values[9762] = 0
        self.plc.values[9847] = 7
        self.assertTrue(self.session.poll_once().completed)
        self.assertEqual(self.path.read_bytes(), b"0.07")
        self.assertEqual(len(self.plc.writes), 4)

    def test_startup_request_saves_without_observing_both_zero(self):
        self.plc.values[9760] = 1
        self.plc.values[9847] = 1234
        self.assertTrue(self.session.poll_once().completed)
        self.assertEqual(self.path.read_bytes(), b"12.34")
        self.assertEqual(self.plc.writes, [("%DW9762", 1)])

    def test_restart_uses_current_signals_without_reset(self):
        self.plc.values[9760] = self.plc.values[9762] = 1
        self.assertFalse(self.session.poll_once().completed)
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(self.plc.writes, [])
        self.plc.values[9762] = 0
        self.plc.values[9847] = 1234
        restarted = MonitorSession(self.plc, self.path)
        self.assertTrue(restarted.poll_once().completed)
        self.assertEqual(self.path.read_bytes(), b"12.34")
        self.assertEqual(self.plc.writes, [("%DW9762", 1)])

    def test_no_request_does_not_save_for_either_ack_value(self):
        for acknowledgement in (0, 1):
            self.plc.values[9762] = acknowledgement
            self.assertFalse(self.session.poll_once().completed)
            self.assertEqual(self.path.read_bytes(), b"old")
            self.assertEqual(self.plc.writes, [] if acknowledgement == 0 else [("%DW9762", 0)])

    def test_both_completion_signals_reset_only_when_requests_are_zero(self):
        self.plc.values.update({9762: 1, 9766: 1})
        self.session.poll_once()
        self.session.poll_once()
        self.assertEqual(self.plc.writes, [("%DW9762", 0), ("%DW9766", 0)])

    def test_held_requests_preserve_completion_signals(self):
        self.plc.values.update({9760: 1, 9762: 1, 9764: 1, 9766: 1})
        self.session.poll_once()
        self.assertEqual(self.plc.writes, [])

    def test_save_failure_keeps_old_file_and_no_ack(self):
        self.arm()
        with patch("plc_txt.os.replace", side_effect=PermissionError("file is open")):
            with self.assertRaises(MonitorError):
                self.session.poll_once()
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(self.plc.writes, [])
        self.assertEqual(list(self.path.parent.glob(".*.tmp")), [])
        with self.assertRaises(MonitorError):
            self.session.poll_once()

    def test_lost_write_ack_preserves_txt_without_retransmit(self):
        self.arm()
        self.plc.values[9847] = 1200
        def lose_ack():
            raise PlcTimeoutError("response lost")
        self.plc.on_write = lose_ack
        with self.assertRaises(MonitorError):
            self.session.poll_once()
        self.assertEqual(self.path.read_bytes(), b"12.00")
        self.assertEqual(self.session.last_snapshot.saved_text, "12.00")
        with self.assertRaises(MonitorError):
            self.session.poll_once()
        self.assertEqual(self.plc.writes, [("%DW9762", 1)])
        restarted = MonitorSession(self.plc, self.path)
        restarted.poll_once()
        self.assertEqual(len(self.plc.writes), 1)

    def test_invalid_signal_and_read_failure_cannot_ack(self):
        self.arm()
        self.plc.values[9760] = 2
        with self.assertRaises(MonitorError):
            self.session.poll_once()
        self.assertEqual(self.plc.writes, [])
        session = MonitorSession(self.plc, self.path)
        self.plc.read_error = PlcTimeoutError("disconnected")
        with self.assertRaises(MonitorError):
            session.poll_once()
        self.assertEqual(self.path.read_bytes(), b"old")

    def test_stop_before_transaction_does_not_save_or_ack(self):
        self.arm()
        stop = threading.Event()
        stop.set()
        self.assertFalse(self.session.poll_once(stop).completed)
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(self.plc.writes, [])

    def test_zero_and_maximum_values(self):
        for raw, text in [(0, "0.00"), (65535, "655.35")]:
            self.plc.values[9760] = self.plc.values[9762] = 0
            self.session.poll_once()
            self.plc.values[9760] = 1
            self.plc.values[9847] = raw
            self.session.poll_once()
            self.assertEqual(self.path.read_text(), text)

    def test_interval_validation(self):
        self.assertEqual(validate_interval("0.2"), 0.2)
        for value in ("nan", "inf", "-1", "0", "0.09", "3601", "hello"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_interval(value)


if __name__ == "__main__":
    unittest.main()
