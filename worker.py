"""Local API supervised worker and private Thunderbird snapshot receiver."""

from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import json
import re
from importlib.resources import files
import os
from pathlib import Path
import socket
import stat
import struct
from time import monotonic, time
from threading import Event, Lock, Thread
from uuid import uuid4

from bridge import PROTOCOL, VERSION, error, receive, send, valid_accounts, valid_token, valid_version
from local_api_sdk import DescriptorChannel, Response, run_worker
from event_channel import EventChannel
from mail_data import MailData, TOPICS, valid_mail, identifier, MESSAGE

SUPPORTED = {"0.1.0", "0.2.0", VERSION}
COMMANDS = ("open", "mark_read", "mark_unread")
COMMAND_STATUS = {"ok": 204, "not_found": 404, "permission_required": 403, "mail_unavailable": 503}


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
    def __init__(self, publish=lambda *_: None, update_status=None):
        self.lock = Lock()
        self.extension_version = None
        self.adapter_version = None
        self.state = "disconnected"
        self.last_sync = None
        self.snapshot = None
        self.mail = MailData()
        self.publish = publish
        self.update_status = update_status
        self.commands = None

    def transition(self, state):
        if state != self.state:
            self.state = state
            self.publish("connection.changed.v1", {"connectionState": state})

    def mail_handler(self, operation):
        def read(request, publish):
            with self.lock:
                return self.mail.read(operation, request)
        return read

    def command_handler(self, operation):
        def execute(request, publish):
            done = Event()
            key = str(uuid4())
            message_id = request.path["messageId"]
            with self.lock:
                if (self.commands is None or self.commands or not self.mail.snapshot
                        or self.mail.freshness() in ("offline", "stale")):
                    return Response(503, {"code": "mail_unavailable"})
                if not identifier(message_id, MESSAGE) or not any(
                    item["id"] == message_id for item in self.mail.snapshot["messages"]
                ):
                    return Response(404, {"code": "not_found"})
                task = {"command": {"id": key, "operation": operation, "messageId": message_id},
                        "done": done, "sent": False, "result": "mail_unavailable",
                        "deadline": min(request.deadline - 0.1, monotonic() + 3.5),
                        "cancelled": request.cancelled}
                self.commands[key] = task
            while not request.cancelled.is_set():
                remaining = task["deadline"] - monotonic()
                if remaining <= 0 or done.wait(min(remaining, 0.05)):
                    break
            with self.lock:
                # A dispatched operation owns the slot until its result or disconnect,
                # even if the HTTP caller has stopped waiting.
                if self.commands is not None and not task["sent"]:
                    self.commands.pop(key, None)
                result = task["result"] if not request.cancelled.is_set() else "mail_unavailable"
            return Response(204) if result == "ok" else Response(COMMAND_STATUS[result], {"code": result})
        return execute

    def append_command(self, reply):
        with self.lock:
            task = next(iter(self.commands.values()), None)
            if task and not task["sent"] and not task["cancelled"].is_set():
                remaining = task["deadline"] - monotonic()
                if remaining > 0 and self.mail.snapshot and self.mail.freshness() == "local":
                    task["sent"] = True
                    reply["command"] = {**task["command"], "expiresAt": int((time() + remaining) * 1000)}

    def available_version(self):
        if self.update_status is not None:
            try:
                with self.update_status.open("rb") as stream:
                    version = json.loads(stream.read(4096)).get("available")
                if isinstance(version, str) and re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6}){2}", version):
                    return version
            except (OSError, ValueError, AttributeError):
                pass
        return None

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
            mail_enabled = all(value in ("0.2.0", VERSION)
                               for value in (self.extension_version, self.adapter_version))
            command_enabled = self.extension_version == self.adapter_version == VERSION
            if command_enabled:
                with self.lock:
                    self.commands = {}
            welcome = {"type": "welcome", "protocol": PROTOCOL}
            if mail_enabled:
                welcome["mail"] = 1
            if command_enabled:
                welcome["commands"] = 1
            send(peer, welcome)
            while True:
                message = receive(peer, 15)
                if command_enabled and message.get("type") == "commandResult":
                    result = message.get("result")
                    key = message.get("id")
                    if (message.keys() != {"type", "result", "id"} or not isinstance(result, str)
                            or result not in COMMAND_STATUS or not identifier(key, MESSAGE)):
                        send(peer, error("invalid_message"))
                        return
                    with self.lock:
                        task = self.commands.get(key)
                        if task and task["sent"]:
                            if monotonic() < task["deadline"] and not task["cancelled"].is_set():
                                task["result"] = result
                            self.commands.pop(key)
                            task["done"].set()
                    send(peer, {"type": "commandAcknowledged"})
                    continue
                if command_enabled and message == {"type": "poll"}:
                    reply = {"type": "synced", "available": self.snapshot is not None, "poll": True}
                    self.append_command(reply)
                    send(peer, reply)
                    continue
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
                if command_enabled:
                    self.append_command(reply)
                    reply["availableVersion"] = self.available_version()
                send(peer, reply)
        finally:
            if authenticated:
                with self.lock:
                    if self.commands is not None:
                        for task in self.commands.values():
                            task["done"].set()
                    self.commands = None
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
    bridge = Bridge(channel.publish, Path(TOKEN_FILE).with_name("update-status.json"))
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
                }, **{name: bridge.command_handler(name) for name in COMMANDS}},
                topics=TOPICS,
            )
        finally:
            socket_path.unlink(missing_ok=True)
