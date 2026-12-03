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
            response = handshake(sock, hello, VERSION)
            if response.get("code") != "incompatible" or hello["extensionVersion"] != "0.2.0":
                forward(source, reply, sock, response)
                return
        with connect() as sock:
            forward(source, reply, sock, handshake(sock, hello, "0.2.0"))
    except EOFError:
        return
    except (OSError, ValueError, RecursionError):
        try:
            reply(error("worker_unavailable"))
        except OSError:
            pass


def handshake(sock, hello, version):
    send(sock, {**hello, "adapterVersion": version})
    return receive(sock, 3)


def forward(source, reply, sock, response):
    reply(response)
    if response.get("type") != "welcome":
        return
    allowed = {"type", "accounts", "mail"} if response.get("mail") == 1 else {"type", "accounts"}
    commands = response.get("commands") == 1
    while True:
        message = read_frame(lambda size, _: source.read(size), NATIVE)
        valid_sync = message.get("type") == "sync" and {"type", "accounts"} <= message.keys() <= allowed
        valid_result = (commands and message.get("type") == "commandResult"
                        and message.keys() == {"type", "id", "result"})
        if not (valid_sync or valid_result or (commands and message == {"type": "poll"})):
            reply(error("invalid_message"))
            return
        send(sock, message)
        response = receive(sock, 3)
        reply(response)
        if response.get("type") == "error" and response.get("code") in ERRORS:
            return


def main():
    if sys.argv[1:] == ["--version"]:
        print(VERSION)
        return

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
