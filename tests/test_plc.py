import socket
import socketserver
import struct
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

import plc


class FakePLC(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(2)
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        while True:
            header = self.rfile.read(20)
            if not header:
                return
            size = int.from_bytes(header[16:18], "little")
            request = self.rfile.read(size)
            self.server.requests.append((header, request))
            command, data_type, _, count, address_size = struct.unpack_from("<5H", request)
            address_end = 10 + address_size
            address = request[10:address_end]
            response = struct.pack("<3H", command + 1, data_type, 0)

            if count != 1 or address not in self.server.memory:
                response += bytes.fromhex("ff ff 21 00")
            elif command == 0x54:
                value = self.server.memory[address]
                response += struct.pack("<2H", 0, 1) + struct.pack("<H", len(value)) + value
            else:
                value_size = int.from_bytes(request[address_end:address_end + 2], "little")
                self.server.memory[address] = request[address_end + 2:address_end + 2 + value_size]
                response += bytes.fromhex("00 00 01 00")

            if self.server.fault == "timeout":
                self.connection.recv(1)
                return
            if self.server.fault == "command":
                response = b"\x59" + response[1:]
            if self.server.fault == "type":
                response = response[:2] + b"\x00" + response[3:]
            if self.server.fault == "count":
                response = response[:8] + b"\x02" + response[9:]
            if self.server.fault == "data_size":
                response = response[:10] + b"\x01" + response[11:]
            if self.server.fault == "length":
                response += b"\xff"

            invoke_id = header[14:16] if self.server.fault != "invoke" else b"\xff\xff"
            reply_header = (
                b"LSIS-XGT\x00\x00\x03\x01\xa0\x11" + invoke_id
                + struct.pack("<H", len(response)) + b"\x01"
            )
            frame = reply_header + bytes([sum(reply_header) & 0xff]) + response
            if self.server.fault == "checksum":
                frame = frame[:19] + b"\x01" + frame[20:]
            if self.server.fault == "disconnect":
                self.connection.sendall(frame[:23])
                return
            if self.server.fault == "fragment":
                for part in (frame[:3], frame[3:20], frame[20:23], frame[23:]):
                    self.connection.sendall(part)
                    time.sleep(0.015)
            else:
                self.connection.sendall(frame)
                if self.server.fault:
                    return


@contextmanager
def fake_plc(fault=None):
    with socketserver.TCPServer(("127.0.0.1", 0), FakePLC) as server:
        server.fault = fault
        server.requests = []
        server.memory = {b"%DW100": b"\x7b\x00", b"%MX100": b"\x00"}
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class XgtClientTests(unittest.TestCase):
    def client_for(self, server, timeout=1):
        return plc.XgtClient(plc.PlcConfig(*server.server_address, timeout))

    def test_word_read_write_and_readback(self):
        with fake_plc() as server, self.client_for(server) as client:
            self.assertEqual(client.read("%DW100"), 123)
            client.write("%DW100", 456)
            self.assertEqual(client.read("%DW100"), 456)

        self.assertEqual(len(server.requests), 3)
        header, request = server.requests[0]
        self.assertEqual(header, bytes.fromhex("4c5349532d58475400000000a03301001000 00 3f"))
        self.assertEqual(request, bytes.fromhex("54000200000001000600") + b"%DW100")
        write_request = bytes.fromhex("58000200000001000600") + b"%DW100\x02\x00\xc8\x01"
        self.assertEqual(server.requests[1][1], write_request)
        invoke_ids = [int.from_bytes(header[14:16], "little") for header, _ in server.requests]
        self.assertEqual(invoke_ids, [1, 2, 3])

    def test_bit_read_write_and_readback(self):
        with fake_plc() as server, self.client_for(server) as client:
            self.assertEqual(client.read("%MX100"), 0)
            client.write("%MX100", 1)
            self.assertEqual(client.read("%MX100"), 1)
        write_request = bytes.fromhex("58000000000001000600") + b"%MX100\x01\x00\x01"
        self.assertEqual(server.requests[1][1], write_request)

    def test_fragmented_header_and_body(self):
        with fake_plc("fragment") as server, self.client_for(server) as client:
            self.assertEqual(client.read("%DW100"), 123)

    def test_plc_error_preserves_status_and_code(self):
        with fake_plc() as server, self.client_for(server) as client:
            for action in (client.read, lambda address: client.write(address, 1)):
                with self.subTest(action=action), self.assertRaises(plc.PlcResponseError) as error:
                    action("%DW999")
                self.assertEqual(error.exception.status, 0xffff)
                self.assertEqual(error.exception.code, 0x21)
            self.assertEqual(client.read("%DW100"), 123)

    def test_rejects_malformed_responses(self):
        for fault in ("command", "type", "invoke", "length", "count", "data_size", "checksum"):
            with self.subTest(fault=fault), fake_plc(fault) as server, self.client_for(server) as client:
                with self.assertRaises(plc.PlcProtocolError):
                    client.read("%DW100")
                with self.assertRaisesRegex(plc.PlcConnectionError, "Open a PLC connection"):
                    client.read("%DW100")

    def test_disconnect_during_response(self):
        with fake_plc("disconnect") as server, self.client_for(server) as client:
            with self.assertRaisesRegex(plc.PlcConnectionError, "closed"):
                client.read("%DW100")

    def test_write_timeout_does_not_retry(self):
        with fake_plc("timeout") as server, self.client_for(server, timeout=0.1) as client:
            with self.assertRaises(plc.PlcTimeoutError):
                client.write("%DW100", 456)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(server.memory[b"%DW100"], b"\xc8\x01")

    def test_invalid_address_and_values_send_no_request(self):
        with fake_plc() as server, self.client_for(server) as client:
            with self.assertRaises(ValueError):
                client.read("DW100")
            for address, value in (("%MX100", 2), ("%DW100", 65536), ("%DW100", -1)):
                with self.assertRaises(ValueError):
                    client.write(address, value)
        self.assertEqual(server.requests, [])

    def test_loads_connection_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plc.json"
            path.write_text('{"host": "127.0.0.1", "port": 24004, "timeout": 0.5}', encoding="utf-8")
            self.assertEqual(plc.PlcConfig.from_json(path), plc.PlcConfig("127.0.0.1", 24004, 0.5))
