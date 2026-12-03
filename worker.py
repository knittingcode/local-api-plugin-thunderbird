"""Local API supervised worker and private Thunderbird snapshot receiver."""

from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
from importlib.resources import files
import os
from pathlib import Path
import socket
import stat
import struct
from threading import Lock, Thread

from bridge import PROTOCOL, VERSION, error, receive, send, valid_accounts, valid_token, valid_version
from local_api_sdk import DescriptorChannel, Response, run_worker
from event_channel import EventChannel
from mail_data import MailData, TOPICS, valid_mail

SUPPORTED = {"0.1.0", VERSION}


def negotiate(message, token):
    if message.keys() != {"type", "protocol", "extensionVersion", "adapterVersion", "token"}:
        return "invalid_message"
    if message["type"] != "hello":
        return "invalid_message"
    if type(message["protocol"]) is not int or message["protocol"] != PROTOCOL:
        return "incompatible"
    if not all(valid_version(message[key]) for key in ("extensionVersion", "adapterVersion")):
        return "invalid_message"
    if not valid_token(message["token"]) or not hmac.compare_digest(token, message["token"]):
        return "unauthorized"
    if any(message[key] not in SUPPORTED for key in ("extensionVersion", "adapterVersion")):
        return "incompatible"
    return None


class Bridge:
    def __init__(self, publish=lambda *_: None):
        self.lock = Lock()
        self.extension_version = None
        self.adapter_version = None
        self.state = "disconnected"
        self.last_sync = None
        self.snapshot = None
        self.mail = MailData()
        self.publish = publish

    def transition(self, state):
        if state != self.state:
            self.state = state
            self.publish("connection.changed.v1", {"connectionState": state})

    def mail_handler(self, operation):
        def read(request, publish):
            with self.lock:
                return self.mail.read(operation, request)
        return read

    def status(self, request, publish):
        with self.lock:
            return Response(200, {
                "extensionVersion": self.extension_version,
                "adapterVersion": self.adapter_version,
                "connectionState": self.state,
                "thunderbirdAvailable": self.state != "disconnected",
                "lastSuccessfulSynchronization": self.last_sync,
            })

    def accounts(self, request, publish):
        with self.lock:
            if self.snapshot is None:
                return Response(503, {"code": "accounts_unavailable"})
            return Response(200, {"accounts": self.snapshot})

    def session(self, peer, token):
        authenticated = False
        try:
            hello = receive(peer, 3)
            failure = negotiate(hello, token)
            if failure:
                send(peer, error(failure))
                return
            authenticated = True
            with self.lock:
                self.extension_version = hello["extensionVersion"]
                self.adapter_version = hello["adapterVersion"]
                self.transition("connecting")
            mail_enabled = self.extension_version == self.adapter_version == VERSION
            welcome = {"type": "welcome", "protocol": PROTOCOL}
            if mail_enabled:
                welcome["mail"] = 1
            send(peer, welcome)
            while True:
                message = receive(peer, 15)
                allowed = {"type", "accounts", "mail"} if mail_enabled else {"type", "accounts"}
                if not {"type", "accounts"} <= message.keys() <= allowed or message["type"] != "sync":
                    send(peer, error("invalid_message"))
                    return
                accounts = message["accounts"]
                if accounts is not None and not valid_accounts(accounts):
                    send(peer, error("invalid_message"))
                    return
                snapshot = message.get("mail")
                if snapshot is not None and not valid_mail(snapshot, accounts):
                    send(peer, error("invalid_message"))
                    return
                with self.lock:
                    self.snapshot = accounts
                    self.transition("connected" if accounts is not None else "degraded")
                    if accounts is not None:
                        self.last_sync = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    self.mail.update(snapshot, self.last_sync, self.publish)
                reply = {"type": "synced", "available": accounts is not None}
                if "mail" in message:
                    reply["mailAvailable"] = snapshot is not None and not snapshot["offline"]
                send(peer, reply)
        finally:
            if authenticated:
                with self.lock:
                    self.snapshot = None
                    self.mail.clear()
                    self.transition("disconnected")

    def serve_peer(self, peer, token):
        with peer:
            try:
                credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                _, uid, _ = struct.unpack("3i", credentials)
                if uid == os.getuid():
                    self.session(peer, token)
            except (EOFError, OSError, ValueError, RecursionError):
                pass

    def listen(self, listener, token_file):
        while True:
            try:
                peer, _ = listener.accept()
            except OSError:
                return
            try:
                token = token_file.read_text(encoding="ascii").strip()
                if not valid_token(token):
                    raise ValueError("invalid bridge credential")
            except (OSError, ValueError):
                peer.close()
                continue
            # One listener thread serves the active profile. Additional connections
            # wait in a small kernel backlog until the active lease closes.
            self.serve_peer(peer, token)


def main():
    from settings import SOCKET, TOKEN_FILE

    channel = EventChannel(DescriptorChannel())
    bridge = Bridge(channel.publish)
    socket_path = Path(SOCKET)
    directory = socket_path.parent
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("expected a private bridge directory")
    contract = files("contract").joinpath("openapi.json").read_bytes()
    with (directory / "worker.lock").open("a") as lock, socket.socket(socket.AF_UNIX) as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        socket_path.unlink(missing_ok=True)
        listener.bind(SOCKET)
        try:
            listener.listen(2)
            Thread(target=bridge.listen, args=(listener, Path(TOKEN_FILE)), daemon=True).start()
            channel.start()
            run_worker(
                channel, plugin_id="thunderbird", release=VERSION,
                contract_sha256=hashlib.sha256(contract).hexdigest(),
                handlers={"status": bridge.status, "accounts": bridge.accounts, **{
                    name: bridge.mail_handler(name) for name in ("folders", "message", "recent", "unread")
                }},
                topics=TOPICS,
            )
        finally:
            socket_path.unlink(missing_ok=True)
