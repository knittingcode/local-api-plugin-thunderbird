"""Thunderbird-launched Native Messaging stdio host."""

import socket
import sys

from bridge import ERRORS, NATIVE, VERSION, error, frame, read_frame, receive, send


def relay(source, output, connect):
    def reply(message):
        output.write(frame(message, NATIVE))
        output.flush()

    try:
        hello = read_frame(lambda size, _: source.read(size), NATIVE)
        if hello.get("type") != "hello" or set(hello) != {
            "type", "protocol", "extensionVersion", "token",
        }:
            reply(error("invalid_message"))
            return
        with connect() as sock:
            send(sock, {**hello, "adapterVersion": VERSION})
            response = receive(sock, 3)
            reply(response)
            if response.get("type") != "welcome":
                return
            allowed = {"type", "accounts", "mail"} if response.get("mail") == 1 else {"type", "accounts"}
            while True:
                message = read_frame(lambda size, _: source.read(size), NATIVE)
                if message.get("type") != "sync" or not {"type", "accounts"} <= message.keys() <= allowed:
                    reply(error("invalid_message"))
                    return
                send(sock, message)
                response = receive(sock, 3)
                reply(response)
                if response.get("type") == "error" and response.get("code") in ERRORS:
                    return
    except EOFError:
        return
    except (OSError, ValueError, RecursionError):
        try:
            reply(error("worker_unavailable"))
        except OSError:
            pass


def main():
    from settings import SOCKET

    def connect():
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.settimeout(2)
            sock.connect(SOCKET)
        except OSError:
            sock.close()
            raise
        return sock

    relay(sys.stdin.buffer, sys.stdout.buffer, connect)
