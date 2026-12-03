"""Framing and validation shared by the adapter and the worker."""

import json
import re
import struct
from time import monotonic

VERSION = "0.2.0"
PROTOCOL = 1
LIMIT = 256 * 1024
NATIVE = struct.Struct("=I")
LOCAL = struct.Struct("!I")
ERRORS = {"incompatible", "unauthorized", "invalid_message", "worker_unavailable"}
VERSION_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")
TOKEN_PATTERN = re.compile(r"[0-9a-f]{64}")
ACCOUNT_FIELDS = {"id": 128, "type": 32}


def read_frame(read, header, timeout=None):
    deadline = None if timeout is None else monotonic() + timeout

    def exact(size, *, allow_eof=False):
        data = bytearray()
        while len(data) < size:
            remaining = None if deadline is None else deadline - monotonic()
            if remaining is not None and remaining <= 0:
                raise TimeoutError
            chunk = read(size - len(data), remaining)
            if not chunk:
                if allow_eof and not data:
                    raise EOFError
                raise ValueError("truncated frame")
            data.extend(chunk)
        return data

    size, = header.unpack(exact(header.size, allow_eof=True))
    if not 0 < size <= LIMIT:
        raise ValueError("invalid frame size")
    value = json.loads(exact(size).decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return value


def frame(message, header):
    data = json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("frame too large")
    return header.pack(len(data)) + data


def receive(sock, timeout):
    def read(size, remaining):
        sock.settimeout(remaining)
        return sock.recv(size)

    return read_frame(read, LOCAL, timeout)


def send(sock, message):
    sock.settimeout(2)
    sock.sendall(frame(message, LOCAL))


def valid_version(value):
    return isinstance(value, str) and len(value) <= 24 and bool(VERSION_PATTERN.fullmatch(value))


def valid_token(value):
    return isinstance(value, str) and bool(TOKEN_PATTERN.fullmatch(value))


def valid_accounts(value):
    if not isinstance(value, list) or len(value) > 128:
        return False
    ids = set()
    for account in value:
        if not isinstance(account, dict) or account.keys() != ACCOUNT_FIELDS.keys():
            return False
        for key, limit in ACCOUNT_FIELDS.items():
            field = account[key]
            if not isinstance(field, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", field):
                return False
            if len(field) > limit:
                return False
        if account["id"] in ids:
            return False
        ids.add(account["id"])
    return True


def error(code):
    return {"type": "error", "code": code}
