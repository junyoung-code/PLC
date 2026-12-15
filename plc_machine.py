"""Offline startup check for the registered TXT receiver."""

import ctypes
import hashlib


# Digest of the 16 UUID bytes in the registered machine's SMBIOS Type 1 record.
REGISTERED_UUID_DIGEST = "67d7aed60b9d4a30dc7c7ee94ed23378997e1684c4d8d1c15bc8692a37dac277"


def uuid_from_table(raw):
    if len(raw) < 8 or int.from_bytes(raw[4:8], "little") != len(raw) - 8:
        raise ValueError("Invalid SMBIOS header")
    offset = 8
    while offset + 4 <= len(raw):
        kind, length = raw[offset:offset + 2]
        if length < 4 or offset + length > len(raw) or kind == 127:
            break
        if kind == 1 and length >= 24:
            value = raw[offset + 8:offset + 24]
            if value in (bytes(16), b"\xff" * 16):
                break
            return value
        end = raw.find(b"\0\0", offset + length)
        if end < 0:
            break
        offset = end + 2
    raise ValueError("Missing system UUID")


def read_uuid():
    get_table = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemFirmwareTable
    get_table.argtypes = (ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32)
    get_table.restype = ctypes.c_uint32
    provider = int.from_bytes(b"RSMB", "big")
    size = get_table(provider, 0, None, 0)
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_string_buffer(size)
    if get_table(provider, 0, buffer, size) != size:
        raise OSError("Could not read the SMBIOS table")
    return uuid_from_table(buffer.raw)


def require_registered_pc():
    try:
        digest = hashlib.sha256(read_uuid()).hexdigest()
    except (OSError, ValueError, AttributeError) as exc:
        raise RuntimeError("이 PC의 시스템 UUID를 확인할 수 없습니다.") from exc
    if digest != REGISTERED_UUID_DIGEST:
        raise RuntimeError("등록되지 않은 PC입니다.")
