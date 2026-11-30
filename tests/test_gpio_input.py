import threading
import time
import unittest
from types import SimpleNamespace

from gpio_input import GpioError, GpioState, NumatoInput, GpioSampler, validate_io_interval


class SerialFixture:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.writes = []

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def read_until(self, expected, size):
        return self.chunks.pop(0) if self.chunks else b''


class InputTests(unittest.TestCase):
    def test_fragmented_numeric_and_text_replies(self):
        for body, expected in [(b'0', 0), (b'1', 1), (b'off', 0), (b'on', 1)]:
            reader = NumatoInput('COM3')
            reader.serial = SerialFixture([b'gpio re', b'ad 7\n\r', body, b'\n\r>'])
            self.assertEqual(reader.read_io7(), expected)
            self.assertEqual(reader.serial.writes, [b'gpio read 7\r'])

    def test_wrong_echo_bad_value_and_timeout_never_mean_low(self):
        for response in [b'gpio read 0\r0\r>', b'gpio read 7\r2\r>',
                         b'gpio read 7\r0\r1\r>', b'>', b'gpio read 7\r0']:
            reader = NumatoInput('COM3', timeout=0.005)
            reader.serial = SerialFixture([response])
            with self.subTest(response=response), self.assertRaises(GpioError):
                reader.read_io7()

    def test_latches_falling_edge_even_after_reopening(self):
        state = GpioState()
        state.update(1, 10, 2)
        state.update(0, 10.05, 3)
        state.update(1, 10.10, 4)
        sample = state.get(10.11, 1)
        self.assertEqual(sample.level, 1)
        self.assertEqual(sample.fall_at, 10.05)
        self.assertEqual(sample.fall_high_at, 10)
        self.assertAlmostEqual(sample.gap_ms, 50)

    def test_initial_low_is_not_an_edge_and_fault_or_stale_is_error(self):
        state = GpioState()
        state.update(0, 10, 2)
        self.assertIsNone(state.get(10.1, 1).fall_at)
        with self.assertRaises(GpioError):
            state.get(12, 1)
        state.fail(OSError('USB removed'))
        with self.assertRaisesRegex(GpioError, 'USB removed'):
            state.get(10.2, 1)

    def test_independent_sampler_latches_and_stops(self):
        class Reader:
            reads = 0
            closed = False
            def __enter__(self): return self
            def __exit__(self, *args): self.closed = True
            def read_io7(self):
                self.reads += 1
                return 0 if self.reads == 2 else 1
        reader = Reader()
        stop = threading.Event()
        sampler = GpioSampler('COM3', .01, stop, reader_factory=lambda port: reader)
        with sampler:
            end = time.monotonic() + 1
            while reader.reads < 4 and time.monotonic() < end:
                time.sleep(.005)
            self.assertIsNotNone(sampler.get_sample().fall_at)
            self.assertGreaterEqual(reader.reads, 4)
        self.assertTrue(reader.closed)
        self.assertFalse(sampler.thread.is_alive())

    def test_io_interval_validation(self):
        self.assertEqual(validate_io_interval('.05'), .05)
        for value in ['nan', 'inf', '0', '.001', '-1', '3601', 'bad']:
            with self.assertRaises(ValueError): validate_io_interval(value)


if __name__ == '__main__': unittest.main()
