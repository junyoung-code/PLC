import unittest
from unittest.mock import patch

import plc_machine


def firmware_table(uuid_bytes):
    # One unrelated structure followed by the Type 1 system information.
    payload = b"\x00\x04\x00\x00Vendor\x00\x00"
    payload += b"\x01\x18" + bytes(6) + uuid_bytes + bytes(2)
    return bytes(4) + len(payload).to_bytes(4, "little") + payload


class MachineBindingTests(unittest.TestCase):
    def test_reads_only_system_uuid(self):
        value = bytes(range(16))
        self.assertEqual(plc_machine.uuid_from_table(firmware_table(value)), value)

    def test_missing_or_invalid_firmware_identity(self):
        for raw in (b"", firmware_table(bytes(16)), firmware_table(b"\xff" * 16),
                    firmware_table(bytes(range(16)))[:-1]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                plc_machine.uuid_from_table(raw)

    def test_startup_stops_before_receiver_on_mismatch_or_read_failure(self):
        import plc_data_app
        for error in (None, OSError("read failed")):
            with self.subTest(error=error), \
                 patch.object(plc_machine, "read_uuid", return_value=bytes(range(16)), side_effect=error), \
                 patch.object(plc_data_app, "QApplication"), \
                 patch.object(plc_data_app.QMessageBox, "warning") as warning, \
                 patch.object(plc_data_app, "PlcWindow") as receiver:
                self.assertEqual(plc_data_app.main(), 1)
                warning.assert_called_once()
                receiver.assert_not_called()
