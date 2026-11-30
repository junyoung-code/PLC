import tempfile
import unittest
from pathlib import Path

from gpio_input import GpioState
from plc import PlcTimeoutError
from plc_monitor import MonitorSession, MonitorError
from test_plc_monitor import FakePlc


class MarkingInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.plc = FakePlc()
        self.state = GpioState()
        self.now = 10.0
        self.state.update(1, self.now, 1)
        self.session = MonitorSession(self.plc, Path(self.temp.name)/'save.txt',
            gpio=lambda: self.state.get(self.now, 1), clock=lambda: self.now)

    def poll(self): return self.session.poll_once()

    def level(self, value):
        self.now += .05
        self.state.update(value, self.now, 1)

    def request(self):
        self.plc.values[9764] = 1
        self.poll()

    def edge(self):
        self.level(1)
        self.level(0)

    def test_active_request_falling_edge_writes_once_and_resets(self):
        self.request()
        self.edge()
        self.poll()
        self.poll()
        self.assertEqual(self.plc.writes, [('%DW9766', 1)])
        self.plc.values[9766] = 0  # external clear must not retrigger held request
        self.edge()
        self.poll()
        self.assertEqual(len(self.plc.writes), 1)
        self.plc.values.update({9764: 0, 9766: 1})
        self.poll()
        self.assertEqual(self.plc.writes[-1], ('%DW9766', 0))
        self.request()
        self.edge()
        self.poll()
        self.assertEqual(self.plc.writes, [('%DW9766', 1), ('%DW9766', 0), ('%DW9766', 1)])

    def test_startup_low_and_idle_edge_cannot_acknowledge(self):
        self.edge()
        self.poll()
        self.request()
        self.level(0)
        self.poll()
        self.assertEqual(self.plc.writes, [])
        self.edge()
        self.poll()
        self.assertEqual(self.plc.writes, [('%DW9766', 1)])

    def test_short_sampled_pulse_survives_slow_plc_poll(self):
        self.request()
        self.edge()
        self.level(1)
        self.poll()
        self.assertEqual(self.plc.writes, [('%DW9766', 1)])

    def test_edge_during_remaining_plc_reads_is_not_lost(self):
        self.plc.values[9764] = 1
        original = self.plc.read
        pulsed = False
        def read(address):
            nonlocal pulsed
            if address == '%DW9766' and not pulsed:
                pulsed = True
                self.edge()
                self.level(1)
            return original(address)
        self.plc.read = read
        self.poll()
        self.assertEqual(self.plc.writes, [('%DW9766', 1)])

    def test_cancelled_request_drops_pending_edge(self):
        self.request()
        self.edge()
        self.plc.values[9764] = 0
        self.poll()
        self.request()
        self.poll()
        self.assertEqual(self.plc.writes, [])

    def test_final_request_recheck_blocks_stale_completion(self):
        self.request()
        self.edge()
        original = self.plc.read
        count = 0
        def read(address):
            nonlocal count
            if address == '%DW9764':
                count += 1
                if count == 2: self.plc.values[9764] = 0
            return original(address)
        self.plc.read = read
        self.poll()
        self.assertEqual(self.plc.writes, [])

    def test_gpio_fault_and_stale_input_stop_without_ack(self):
        self.request()
        self.edge()
        self.state.fail(OSError('USB disconnected'))
        with self.assertRaises(MonitorError): self.poll()
        self.assertEqual(self.plc.writes, [])
        with self.assertRaises(MonitorError): self.poll()

    def test_lost_completion_ack_is_not_retried(self):
        self.request()
        self.edge()
        def fail(): raise PlcTimeoutError('write response lost')
        self.plc.on_write = fail
        with self.assertRaises(MonitorError): self.poll()
        with self.assertRaises(MonitorError): self.poll()
        self.assertEqual(self.plc.writes, [('%DW9766', 1)])
