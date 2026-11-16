import json
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if importlib.util.find_spec("PySide6") is None:
    raise unittest.SkipTest("GUI tests require PySide6-Essentials")

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QFontDatabase, QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from plc_app import PlcWindow, STYLE, InstanceLock
from test_plc import fake_plc


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/malgun.ttf")
        cls.app.setFont(QFont("Malgun Gothic", 10))
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def wait_for(self, condition, timeout=4):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.processEvents()
            if condition():
                return
            QTest.qWait(10)
        self.fail("GUI condition timed out")

    def test_ui_cycle_stop_restart_and_disconnect(self):
        with tempfile.TemporaryDirectory() as directory, fake_plc() as server:
            folder = Path(directory)
            server.memory = {f"%DW{n}".encode(): b"\x00\x00" for n in (9760, 9762, 9764, 9766, 9847)}
            server.memory[b"%DW9847"] = (1234).to_bytes(2, "little")
            server.memory[b"%DW9760"] = b"\x01\x00"
            (folder / "save.txt").write_bytes(b"0.00")
            (folder / "plc-config.json").write_text(json.dumps({
                "host": server.server_address[0], "port": server.server_address[1], "timeout": 0.3
            }))
            window = PlcWindow(folder)
            window.show()
            try:
                self.assertEqual(server.requests, [])
                self.assertEqual(window.saved_value.text(), "0.00")
                window.interval_edit.setText("nan")
                QTest.mouseClick(window.start_button, Qt.LeftButton)
                self.assertIsNone(window.worker)
                window.interval_edit.setText("0.1")
                QTest.mouseClick(window.start_button, Qt.LeftButton)
                self.wait_for(lambda: window.completed_count == 1)
                self.assertEqual((folder / "save.txt").read_bytes(), b"12.34")
                self.assertEqual(server.memory[b"%DW9762"], b"\x01\x00")
                self.assertEqual(window.saved_value.text(), "12.34")
                self.assertEqual(window.current_value.text(), "12.34")
                self.assertIn("ms", window.job_time.text())
                self.app.processEvents()
                QTest.qWait(100)
                self.app.processEvents()
                window.grab().save(str(folder / "gui-test.png"))
                QTest.qWait(250)
                self.assertEqual(window.completed_count, 1)
                QTest.mouseClick(window.stop_button, Qt.LeftButton)
                self.wait_for(lambda: window.worker is None)
                count = len(server.requests)
                QTest.qWait(150)
                self.assertEqual(len(server.requests), count)
                self.assertTrue(window.interval_edit.isEnabled())
                QTest.mouseClick(window.start_button, Qt.LeftButton)
                self.wait_for(lambda: "수신완료 상태" in window.status.text())
                self.assertEqual(window.completed_count, 1)
                server.memory[b"%DW9847"] = (7).to_bytes(2, "little")
                server.memory[b"%DW9762"] = b"\x00\x00"
                self.wait_for(lambda: window.completed_count == 2)
                self.assertEqual((folder / "save.txt").read_bytes(), b"0.07")
                server.fault = "disconnect"
                self.wait_for(lambda: window.worker is None)
                self.assertTrue(window.fault)
                self.assertTrue(window.start_button.isEnabled())
                writes = [request for _, request in server.requests if request[:2] == b"\x58\x00"]
                self.assertEqual(len(writes), 2)
                self.assertTrue(all(b"%DW9762" in request for request in writes))
            finally:
                window.stop_polling()
                self.wait_for(lambda: window.worker is None)
                window.close()

    def test_small_window_keeps_data_and_saved_value_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "plc-config.json").write_text(
                '{"host":"127.0.0.1","port":2004,"timeout":1}'
            )
            window = PlcWindow(folder)
            window.show()
            window.resize(840, 740)
            self.app.processEvents()
            table_bottom = window.table.mapTo(window, QPoint(0, window.table.height())).y()
            cards_top = window.current_value.parentWidget().mapTo(window, QPoint(0, 0)).y()
            self.assertLessEqual(table_bottom, cards_top)
            window.close()

    def test_single_instance_mutex(self):
        key = "test-instance:45454"
        with_lock = InstanceLock(key)
        try:
            with self.assertRaises(RuntimeError):
                InstanceLock(key)
        finally:
            with_lock.close()
        reacquired = InstanceLock(key)
        reacquired.close()


if __name__ == "__main__":
    unittest.main()





