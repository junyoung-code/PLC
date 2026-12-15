import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from plc import PlcTimeoutError
from plc_data_monitor import MonitorSession, MonitorError, validate_interval
from plc_txt import _replace_txt


class DataPlc:
    def __init__(self):
        self.values = {9760: 0, 9762: 0, 9847: 1234, 9850: 1}
        self.reads = []
        self.writes = []
        self.on_write = None

    def read(self, address):
        self.reads.append(address)
        return self.values[int(address[3:])]

    def write(self, address, value):
        if address != '%DW9762':
            raise AssertionError('Only D9762 may be written')
        self.writes.append((address, value))
        if self.on_write:
            self.on_write(value)
        self.values[9762] = value


class DataMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'save.txt'
        self.side_path = self.path.with_name('RL.txt')
        self.path.write_bytes(b'old')
        self.plc = DataPlc()
        self.session = MonitorSession(self.plc, self.path, decimal_places=2)

    def test_two_full_handshakes_save_both_files_before_acknowledging(self):
        for raw, side, text, side_text in [(1234, 1, b'12.34', b'RH'), (7, 2, b'0.07', b'LH')]:
            def check_files(value):
                if value == 1:
                    self.assertEqual(self.path.read_bytes(), text)
                    self.assertTrue(self.side_path.is_file())
                    self.assertEqual(self.side_path.read_bytes(), side_text)

            self.plc.values.update({9760: 1, 9847: raw, 9850: side})
            self.plc.on_write = check_files
            sample = self.session.poll_once()
            self.assertTrue(sample.completed)
            self.assertEqual(sample.saved_text.encode(), text)
            self.assertEqual(self.plc.values[9762],1)
            self.assertFalse(self.session.poll_once().completed)
            self.plc.values[9760]=0
            self.session.poll_once()
            self.assertEqual(self.plc.values[9762],0)
        self.assertEqual(self.plc.writes,[('%DW9762',1),('%DW9762',0)]*2)
        self.assertEqual(set(self.plc.reads), {'%DW9760', '%DW9762', '%DW9847', '%DW9850'})
        self.assertEqual(self.plc.reads.count('%DW9850'), 6)

    def test_idle_poll_repairs_side_file_and_avoids_repeated_writes(self):
        self.side_path.write_bytes(b'LH')
        for value, expected in ((1, b'RH'), (2, b'LH')):
            self.plc.values[9850] = value
            sample = self.session.poll_once()
            self.assertEqual(sample.values[9850], value)
            self.assertEqual(self.side_path.read_bytes(), expected)
            self.assertIsNotNone(sample.side_save_ms)
            with patch('plc_data_monitor._replace_txt') as replace:
                self.session.poll_once()
                replace.assert_not_called()
        self.side_path.unlink()
        self.session.poll_once()
        self.assertEqual(self.side_path.read_bytes(), b'LH')
        self.assertEqual(self.path.read_bytes(), b'old')
        self.assertEqual(self.plc.writes, [])

    def test_held_request_never_repeats_even_if_ack_is_cleared(self):
        self.plc.values[9760]=1
        self.session.poll_once()
        self.plc.values.update({9762: 0, 9847: 9999, 9850: 2})
        self.assertFalse(self.session.poll_once().completed)
        self.assertEqual(self.path.read_bytes(),b'12.34')
        self.assertTrue(self.side_path.is_file())
        self.assertEqual(self.side_path.read_bytes(), b'LH')
        self.assertEqual(self.plc.writes,[('%DW9762',1)])

    def test_startup_high_ack_waits_for_release_even_if_externally_cleared(self):
        self.plc.values.update({9760:1,9762:1})
        self.session.poll_once()
        self.plc.values[9762]=0
        self.session.poll_once()
        self.assertEqual(self.plc.writes,[])
        self.assertEqual(self.path.read_bytes(),b'old')

    def test_startup_low_request_clears_ack_without_saving(self):
        self.plc.values[9762]=1
        self.session.poll_once()
        self.session.poll_once()
        self.assertEqual(self.path.read_bytes(),b'old')
        self.assertEqual(self.plc.writes,[('%DW9762',0)])

    def test_failed_numeric_save_keeps_file_and_never_acknowledges(self):
        self.plc.values[9760] = 1

        def fail_numeric_save(path, data):
            if path == self.path:
                raise OSError('busy')
            _replace_txt(path, data)

        with patch('plc_data_monitor._replace_txt', side_effect=fail_numeric_save):
            with self.assertRaises(MonitorError):
                self.session.poll_once()
        self.assertEqual(self.path.read_bytes(),b'old')
        self.assertEqual(self.plc.writes,[])
        with self.assertRaises(MonitorError): self.session.poll_once()

    def test_failed_side_save_keeps_numeric_file_and_never_acknowledges(self):
        self.plc.values[9760] = 1
        self.side_path.mkdir()

        with self.assertRaises(MonitorError):
            self.session.poll_once()

        self.assertEqual(self.path.read_bytes(), b'old')
        self.assertEqual(self.plc.writes, [])

    def test_invalid_side_keeps_both_files_and_never_acknowledges(self):
        self.plc.values.update({9760: 1, 9850: 0})
        self.side_path.write_bytes(b'LH')

        with self.assertRaises(MonitorError):
            self.session.poll_once()
        self.assertEqual(self.path.read_bytes(), b'old')
        self.assertEqual(self.side_path.read_bytes(), b'LH')
        self.assertEqual(self.plc.writes, [])

    def test_failed_ack_preserves_saved_txt_and_is_not_retried(self):
        self.plc.values[9760]=1
        self.plc.on_write = lambda value: (_ for _ in ()).throw(PlcTimeoutError('lost'))
        with self.assertRaises(MonitorError): self.session.poll_once()
        self.assertEqual(self.path.read_bytes(),b'12.34')
        with self.assertRaises(MonitorError): self.session.poll_once()
        self.assertEqual(self.plc.writes,[('%DW9762',1)])

    def test_failed_reset_is_not_retried_or_followed_by_save(self):
        self.plc.values[9762]=1
        self.plc.on_write = lambda value: (_ for _ in ()).throw(PlcTimeoutError('lost reset'))
        with self.assertRaises(MonitorError): self.session.poll_once()
        self.plc.values.update({9760:1,9762:0})
        with self.assertRaises(MonitorError): self.session.poll_once()
        self.assertEqual(self.plc.writes,[('%DW9762',0)])
        self.assertEqual(self.path.read_bytes(),b'old')

    def test_stop_before_poll_has_no_side_effects(self):
        self.plc.values[9760]=1
        stop=threading.Event();stop.set()
        self.session.poll_once(stop)
        self.assertEqual(self.plc.reads,[])
        self.assertEqual(self.plc.writes,[])

    def test_stop_during_accepted_save_still_completes_ack(self):
        import plc_data_monitor
        self.plc.values[9760]=1
        stop=threading.Event()
        save=plc_data_monitor._replace_txt
        def save_then_stop(*args):
            save(*args);stop.set()
        with patch('plc_data_monitor._replace_txt',side_effect=save_then_stop):
            sample=self.session.poll_once(stop)
        self.assertTrue(sample.completed)
        self.assertEqual(self.plc.writes,[('%DW9762',1)])

    def test_bad_signals_do_not_write(self):
        self.plc.values[9760]=2
        with self.assertRaises(MonitorError): self.session.poll_once()
        self.assertEqual(self.plc.writes,[])

    def test_selected_decimal_places_are_saved_exactly(self):
        for places, expected in enumerate([b'1818', b'181.8', b'18.18', b'1.818', b'0.1818']):
            with self.subTest(places=places):
                self.plc.values.update({9760: 1, 9762: 0, 9847: 1818})
                session = MonitorSession(self.plc, self.path, decimal_places=places)
                session.poll_once()
                self.assertEqual(self.path.read_bytes(), expected)
                self.assertEqual(self.plc.values[9762], 1)

    def test_format_boundaries(self):
        for value, expected in [(0,b'0.00'),(65535,b'655.35')]:
            self.plc.values.update({9760:0,9762:0})
            self.session.poll_once()
            self.plc.values.update({9760:1,9847:value})
            self.session.poll_once()
            self.assertEqual(self.path.read_bytes(),expected)

    def test_interval_validation(self):
        self.assertEqual(validate_interval('.2'),.2)
        for value in ['nan','inf','0','.01','3601','bad']:
            with self.assertRaises(ValueError): validate_interval(value)
