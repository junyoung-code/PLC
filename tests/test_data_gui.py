import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
if importlib.util.find_spec('PySide6') is None:
    raise unittest.SkipTest('GUI tests require PySide6-Essentials')
from PySide6.QtWidgets import QApplication, QComboBox
from PySide6.QtGui import QFont,QFontDatabase
from PySide6.QtTest import QTest
from plc_data_app import PlcWindow,STYLE,InstanceLock
from test_plc import fake_plc


class DataGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        QFontDatabase.addApplicationFont('C:/Windows/Fonts/malgun.ttf')
        cls.app.setFont(QFont('Malgun Gothic',10))
        cls.app.setStyleSheet(STYLE)

    def wait_for(self,condition):
        until=time.monotonic()+4
        while time.monotonic()<until:
            self.app.processEvents()
            if condition(): return
            QTest.qWait(10)
        self.fail('GUI condition timed out')

    def test_last_saved_side_appears_in_second_row_on_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / 'save.txt').write_bytes(b'12.34')
            (folder / 'RL.txt').write_bytes(b'LH')
            window = PlcWindow(folder)
            try:
                window.show()
                self.app.processEvents()
                number_card = window.saved_value.parentWidget()
                side_card = window.saved_side.parentWidget()
                self.assertGreater(side_card.geometry().top(), number_card.geometry().bottom())
                self.assertEqual(side_card.geometry().left(), number_card.geometry().left())
                self.assertEqual(window.saved_side.text(), 'LH')
            finally:
                window.close()

    def test_no_serial_needed_two_cycles_and_saved_interval(self):
        with tempfile.TemporaryDirectory() as directory, fake_plc() as server:
            folder=Path(directory)
            server.memory={
                b'%DW9760': b'\0\0', b'%DW9762': b'\0\0',
                b'%DW9847': (1818).to_bytes(2, 'little'), b'%DW9850': b'\1\0',
            }
            (folder/'plc-config.json').write_text(json.dumps({'host':server.server_address[0],'port':server.server_address[1],'timeout':.3}))
            (folder/'RL.txt').write_bytes(b'LH')
            (folder/'txt-only-settings.json').write_text('{"plc_interval":0.2}')
            window=PlcWindow(folder)
            try:
                decimals = window.findChild(QComboBox)
                self.assertIsNotNone(decimals)
                self.assertEqual(decimals.currentText(), '1자리')
                self.assertEqual(window.table.rowCount(),4)
                self.assertEqual(window.table.item(3, 0).text(), 'D9850')
                self.assertFalse(hasattr(window,'io_interval_edit'))
                self.assertEqual(server.requests,[])
                window.interval_edit.setText('.1')
                window.start_polling()
                self.assertFalse(decimals.isEnabled())
                self.wait_for(lambda: window.saved_side.text() == 'RH')
                self.assertEqual(window.current_value.text(), '181.8')
                self.assertEqual(window.current_side.text(), '1')
                self.assertEqual((folder/'RL.txt').read_bytes(), b'RH')
                self.assertFalse((folder/'save.txt').exists())
                self.assertEqual(window.completed_count, 0)
                server.memory[b'%DW9760'] = b'\1\0'
                self.wait_for(lambda:window.completed_count==1)
                self.assertEqual((folder/'save.txt').read_bytes(),b'181.8')
                self.assertEqual(window.saved_value.text(), '181.8')
                self.assertEqual((folder/'RL.txt').read_bytes(), b'RH')
                self.assertEqual(window.current_side.text(), '1')
                self.assertEqual(window.table.item(3, 2).text(), '1')
                self.assertRegex(window.table.item(3, 3).text(), r'^\d+\.\d{2} ms$')
                self.assertEqual(window.saved_side.text(), 'RH')
                QTest.qWait(200);self.app.processEvents()
                self.assertEqual(window.completed_count,1)
                window.stop_polling()
                self.wait_for(lambda:window.worker is None)
                self.assertTrue(decimals.isEnabled())
                decimals.setCurrentText('2자리')
                server.memory[b'%DW9762']=b'\0\0'
                window.start_polling()
                self.wait_for(lambda:'D9760=0 대기' in window.status.text())
                QTest.qWait(150);self.app.processEvents()
                self.assertEqual(window.completed_count,1)
                self.assertEqual((folder/'save.txt').read_bytes(), b'181.8')
                self.assertEqual(window.current_value.text(), '18.18')
                # Restore acknowledgement before exercising the normal request release.
                server.memory[b'%DW9762']=b'\1\0'
                server.memory[b'%DW9760']=b'\0\0'
                self.wait_for(lambda:server.memory[b'%DW9762']==b'\0\0')
                server.memory[b'%DW9847']=(7).to_bytes(2,'little')
                server.memory[b'%DW9850']=b'\2\0'
                server.memory[b'%DW9760']=b'\1\0'
                self.wait_for(lambda:window.completed_count==2)
                self.assertEqual(window.saved_value.text(),'0.07')
                self.assertEqual((folder/'save.txt').read_bytes(), b'0.07')
                self.assertEqual((folder/'RL.txt').read_bytes(), b'LH')
                self.assertEqual(window.current_side.text(), '2')
                self.assertEqual(window.saved_side.text(), 'LH')
                self.assertIn('ms',window.job_time.text())
                self.assertRegex(window.side_job_time.text(), r'^\d+\.\d{2} ms$')
                window.stop_polling()
                self.wait_for(lambda:window.worker is None)
                writes=[r for _,r in server.requests if r[:2]==b'\x58\x00']
                self.assertEqual(len(writes),3)
                self.assertTrue(all(b'%DW9762' in r for r in writes))
                self.assertTrue(all(b'%DW9764' not in r and b'%DW9766' not in r for _,r in server.requests))
                settings=json.loads((folder/'txt-only-settings.json').read_text())
                self.assertEqual(settings,{'plc_interval':.1, 'decimal_places':2})
                restored=PlcWindow(folder)
                self.assertEqual(restored.interval_edit.text(),'0.1')
                self.assertEqual(restored.findChild(QComboBox).currentText(), '2자리')
                restored.close()
            finally:
                window.stop_polling()
                self.wait_for(lambda:window.worker is None)
                window.close()

    def test_invalid_interval_and_bad_settings_prevent_start(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            (folder/'plc-config.json').write_text('{"host":"127.0.0.1","port":2004,"timeout":0.3}')
            window=PlcWindow(folder)
            window.interval_edit.setText('nan');window.start_polling()
            self.assertIsNone(window.worker)
            window.close()
            (folder/'txt-only-settings.json').write_text('{invalid')
            window=PlcWindow(folder)
            self.assertFalse(window.start_button.isEnabled())
            window.close()

    def test_mutex_blocks_second_receiver(self):
        lock=InstanceLock('test-both-variants:12121')
        try:
            with self.assertRaises(RuntimeError): InstanceLock('test-both-variants:12121')
        finally: lock.close()
