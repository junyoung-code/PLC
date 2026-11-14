"""Single-address XGT FEnet bit and word access for the XGK PLC."""

import json
import math
import re
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path


_COMPANY_ID = b"LSIS-XGT\x00\x00"
_HEADER = struct.Struct("<10sHBBHHBB")
_XGK = 0xA0
_CLIENT_SOURCE = 0x33
_PLC_SOURCE = 0x11
_READ = 0x0054
_WRITE = 0x0058
_ADDRESS = re.compile(r"%[A-Z]([XW])[0-9]{1,13}")
_DATA_TYPES = {"X": (0x0000, 1), "W": (0x0002, 2)}


class PlcError(Exception):
    """Base class for PLC communication failures."""


class PlcConnectionError(PlcError):
    """The TCP connection could not be opened or was interrupted."""


class PlcTimeoutError(PlcConnectionError):
    """A connection or request exceeded its timeout."""


class PlcProtocolError(PlcError):
    """The response is malformed or does not match the request."""


class PlcResponseError(PlcError):
    """The PLC returned a negative acknowledgement."""

    def __init__(self, status: int, code: int):
        self.status = status
        self.code = code
        super().__init__(f"PLC rejected the request (status 0x{status:04X}, code 0x{code:04X})")


@dataclass(frozen=True)
class PlcConfig:
    host: str
    port: int
    timeout: float

    def __post_init__(self):
        if not isinstance(self.host, str) or not self.host.strip():
            raise ValueError("PLC host must be a nonempty string")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("PLC port must be an integer from 1 to 65535")
        if type(self.timeout) not in (int, float) or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("PLC timeout must be a positive number of seconds")

    @classmethod
    def from_json(cls, path: Path):
        return cls(**json.loads(path.read_text(encoding="utf-8")))


def _address_fields(address: str):
    match = _ADDRESS.fullmatch(address)
    if not match:
        raise ValueError("Use an uppercase XGT direct bit or word address, such as %MX100 or %DW100")
    data_type, width = _DATA_TYPES[match[1]]
    return address.encode("ascii"), data_type, width


def _recv_exact(sock: socket.socket, size: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise socket.timeout()
        sock.settimeout(remaining)
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise PlcConnectionError("PLC closed the connection during the response")
        data.extend(chunk)
    return bytes(data)


class XgtClient:
    """Use one TCP connection in a with block and make requests sequentially."""

    def __init__(self, config: PlcConfig):
        self.config = config
        self._socket = None
        self._invoke_id = 0

    def __enter__(self):
        if self._socket is not None:
            raise PlcConnectionError("PLC connection is already open")
        try:
            self._socket = socket.create_connection((self.config.host, self.config.port), self.config.timeout)
        except socket.timeout as error:
            raise PlcTimeoutError("PLC connection timed out") from error
        except OSError as error:
            raise PlcConnectionError(f"Could not connect to the PLC: {error}") from error
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        if self._socket is not None:
            sock, self._socket = self._socket, None
            sock.close()

    def read(self, address: str) -> int:
        name, data_type, width = _address_fields(address)
        data = self._exchange(_READ, name, data_type, width)
        value = int.from_bytes(data, "little")
        return value & 1 if data_type == 0 else value

    def write(self, address: str, value: int) -> None:
        name, data_type, width = _address_fields(address)
        maximum = 1 if data_type == 0 else 0xFFFF
        if not isinstance(value, int) or not 0 <= value <= maximum:
            raise ValueError(f"{address} requires an integer from 0 to {maximum}")
        self._exchange(_WRITE, name, data_type, width, value.to_bytes(width, "little"))

    def _exchange(self, command: int, name: bytes, data_type: int, width: int, value: bytes = b"") -> bytes:
        sock = self._socket
        if sock is None:
            raise PlcConnectionError("Open a PLC connection before sending requests")

        request = struct.pack("<5H", command, data_type, 0, 1, len(name)) + name
        if command == _WRITE:
            request += struct.pack("<H", width) + value
        self._invoke_id = (self._invoke_id + 1) & 0xFFFF
        header = _HEADER.pack(_COMPANY_ID, 0, _XGK, _CLIENT_SOURCE, self._invoke_id, len(request), 0, 0)
        frame = header[:-1] + bytes([sum(header[:-1]) & 0xFF]) + request

        try:
            deadline = time.monotonic() + self.config.timeout
            sock.settimeout(self.config.timeout)
            sock.sendall(frame)
            return self._read_response(sock, deadline, command, data_type, width)
        except socket.timeout as error:
            self.close()
            raise PlcTimeoutError("PLC request timed out") from error
        except OSError as error:
            self.close()
            raise PlcConnectionError(f"PLC connection failed during the request: {error}") from error
        except (PlcConnectionError, PlcProtocolError):
            self.close()
            raise

    def _read_response(self, sock, deadline, command, data_type, width):
        header = _recv_exact(sock, _HEADER.size, deadline)
        company, _, _, source, invoke_id, size, _, bcc = _HEADER.unpack(header)
        if company != _COMPANY_ID or source != _PLC_SOURCE:
            raise PlcProtocolError("Invalid XGT response header")
        if bcc not in (0, sum(header[:-1]) & 0xFF):
            raise PlcProtocolError("Invalid XGT header checksum")
        if invoke_id != self._invoke_id:
            raise PlcProtocolError("XGT response ID does not match the request")

        # A write ACK or a PLC error has a 10-byte body. Read ACKs also carry the value.
        success_size = 12 + width if command == _READ else 10
        if size not in (10, success_size):
            raise PlcProtocolError(f"Invalid XGT response length: {size} bytes")
        response = _recv_exact(sock, size, deadline)
        reply_command, reply_type, _, status, count_or_code = struct.unpack_from("<5H", response)
        if reply_command != command + 1 or reply_type != data_type:
            raise PlcProtocolError("XGT response command or data type does not match the request")
        if status:
            if size != 10:
                raise PlcProtocolError("Invalid XGT error response length")
            raise PlcResponseError(status, count_or_code)
        if count_or_code != 1 or size != success_size:
            raise PlcProtocolError("XGT response block count or length does not match the request")
        if command == _READ and struct.unpack_from("<H", response, 10)[0] != width:
            raise PlcProtocolError("XGT response value length does not match the request")
        return response[12:]
