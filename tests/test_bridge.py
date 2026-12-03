import hashlib
import os
import select
import subprocess
from io import BytesIO
from pathlib import Path
import socket
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from uuid import uuid4
from zipfile import ZipFile

from bridge import LIMIT, NATIVE, PROTOCOL, VERSION, frame, read_frame, valid_accounts
from build import HOST, ROOT, build
import local_api_sdk
from local_api_sdk import DescriptorChannel, run_worker

from adapter import relay
from worker import Bridge, negotiate

TOKEN = "a" * 64
HELLO = {"type": "hello", "protocol": PROTOCOL, "extensionVersion": "0.1.0", "token": TOKEN}
ACCOUNTS = [{"id": "account1", "type": "imap"}]


def read(stream):
    return read_frame(lambda size, _: stream.read(size), NATIVE)


class Stream:
    """Socket-pair test transport using descriptor I/O."""

    def __init__(self, sock):
        self.sock = sock
        self.timeout = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self, size):
        if not select.select([self.sock], [], [], self.timeout)[0]:
            raise TimeoutError
        return os.read(self.sock.fileno(), size)

    def sendall(self, data):
        while data:
            data = data[os.write(self.sock.fileno(), data):]


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge()

    def test_native_framing(self):
        message = {"text": "Łódź"}
        encoded = frame(message, NATIVE)
        self.assertEqual(NATIVE.unpack(encoded[:4])[0], len(encoded[4:]))
        source = BytesIO(encoded)
        self.assertEqual(read_frame(lambda size, _: source.read(min(size, 1)), NATIVE), message)
        for malformed in (encoded[:-1], NATIVE.pack(0), NATIVE.pack(LIMIT + 1), NATIVE.pack(1) + b"\xff"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                read(BytesIO(malformed))
        with self.assertRaises(EOFError):
            read(BytesIO())

    def test_negotiation(self):
        hello = HELLO | {"adapterVersion": VERSION}
        self.assertIsNone(negotiate(hello, TOKEN))
        for invalid in (False, 2, "1"):
            self.assertEqual(negotiate(hello | {"protocol": invalid}, TOKEN), "incompatible")
        self.assertEqual(negotiate(hello | {"token": "b" * 64}, TOKEN), "unauthorized")
        self.assertEqual(negotiate(hello | {"adapterVersion": []}, TOKEN), "invalid_message")
        self.assertEqual(negotiate(hello | {"adapterVersion": "9.0.0"}, TOKEN), "incompatible")

    def exchange(self, messages):
        worker, adapter = socket.socketpair()
        def serve():
            with Stream(worker) as peer:
                try:
                    self.bridge.session(peer, TOKEN)
                except EOFError:
                    pass

        thread = Thread(target=serve, daemon=True)
        thread.start()
        source = BytesIO(b"".join(frame(message, NATIVE) for message in messages))
        output = BytesIO()
        with adapter:
            relay(source, output, lambda: Stream(adapter))
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        output.seek(0)
        return output

    def test_connection_and_reconnection(self):
        for _ in range(2):
            output = self.exchange([HELLO, {"type": "sync", "accounts": ACCOUNTS}])
            self.assertEqual(read(output), {"type": "welcome", "protocol": PROTOCOL})
            self.assertEqual(read(output), {"type": "synced", "available": True})
            status = self.bridge.status(None, None).body
            self.assertEqual(status["connectionState"], "disconnected")
            self.assertFalse(status["thunderbirdAvailable"])
            self.assertEqual(status["extensionVersion"], "0.1.0")
            self.assertEqual(status["adapterVersion"], VERSION)
            self.assertIsNotNone(status["lastSuccessfulSynchronization"])
            self.assertEqual(self.bridge.accounts(None, None).status, 503)

    def test_mixed_version_retains_read_only_mail(self):
        hello = HELLO | {"extensionVersion": "0.2.0"}
        output = self.exchange([hello, {"type": "sync", "accounts": ACCOUNTS}])
        self.assertEqual(read(output), {"type": "welcome", "protocol": PROTOCOL, "mail": 1})
        self.assertTrue(read(output)["available"])
        request = SimpleNamespace(path={"messageId": "irrelevant"})
        self.assertEqual(self.bridge.command_handler("open")(request, None).status, 503)

    def test_new_adapter_can_negotiate_with_v02_worker(self):
        from bridge import error, receive, send

        pairs = [socket.socketpair(), socket.socketpair()]

        def legacy():
            for (worker, _), expected in zip(pairs, (VERSION, "0.2.0"), strict=True):
                with Stream(worker) as peer:
                    hello = receive(peer, 1)
                    self.assertEqual(hello["adapterVersion"], expected)
                    if expected != "0.2.0":
                        send(peer, error("incompatible"))
                    else:
                        send(peer, {"type": "welcome", "protocol": 1, "mail": 1})
                        self.assertEqual(receive(peer, 1)["accounts"], ACCOUNTS)
                        send(peer, {"type": "synced", "available": True})

        thread = Thread(target=legacy, daemon=True)
        thread.start()
        source = BytesIO(frame(HELLO | {"extensionVersion": "0.2.0"}, NATIVE)
                         + frame({"type": "sync", "accounts": ACCOUNTS}, NATIVE))
        output = BytesIO()
        adapters = iter(Stream(adapter) for _, adapter in pairs)
        relay(source, output, lambda: next(adapters))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        output.seek(0)
        self.assertEqual(read(output), {"type": "welcome", "protocol": 1, "mail": 1})
        self.assertEqual(read(output), {"type": "synced", "available": True})

    def test_commands_under_short_budget_and_after_reconnect(self):
        from bridge import receive, send
        from tests.test_mail import snapshot

        mail = snapshot()
        summaries = [{"id": account, "type": "imap"} for account in mail["accounts"]]
        message_id = mail["messages"][0]["id"]
        request = SimpleNamespace(path={"messageId": message_id}, deadline=monotonic() + 2, cancelled=Event())
        self.assertEqual(self.bridge.command_handler("open")(request, None).status, 503)

        def start_command(operation, budget=1.9):
            request = SimpleNamespace(path={"messageId": message_id}, deadline=monotonic() + budget,
                                      cancelled=Event())
            replies = []
            handler = self.bridge.command_handler(operation)
            thread = Thread(target=lambda: replies.append(handler(request, None)), daemon=True)
            thread.start()
            for _ in range(100):
                with self.bridge.lock:
                    if self.bridge.commands:
                        break
                sleep(0.001)
            else:
                self.fail("command did not enter the queue")
            return request, thread, replies

        def status(call, expected):
            _, thread, replies = call
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(replies[0].status, expected)

        for attempt in range(2):
            worker, adapter = socket.socketpair()

            def serve():
                with Stream(worker) as peer:
                    try:
                        self.bridge.session(peer, TOKEN)
                    except EOFError:
                        pass

            session = Thread(target=serve, daemon=True)
            session.start()
            with Stream(adapter) as peer:
                def exchange(message):
                    send(peer, message)
                    return receive(peer, 1)

                def finish(command, result):
                    self.assertEqual(exchange({"type": "commandResult", "id": command["id"], "result": result}),
                                     {"type": "commandAcknowledged"})

                poll = {"type": "poll"}
                self.assertEqual(exchange(HELLO | {"extensionVersion": VERSION, "adapterVersion": VERSION})["commands"], 1)
                self.assertTrue(exchange({"type": "sync", "accounts": summaries, "mail": mail})["available"])
                missing = SimpleNamespace(path={"messageId": str(uuid4())}, deadline=request.deadline,
                                          cancelled=Event())
                self.assertEqual(self.bridge.command_handler("open")(missing, None).status, 404)
                for operation, result, expected in (("open", "ok", 204), ("mark_read", "ok", 204),
                                                     ("mark_unread", "ok", 204),
                                                     ("mark_read", "permission_required", 403)):
                    call = start_command(operation)
                    command = exchange(poll)["command"]
                    self.assertEqual(command["messageId"], message_id)
                    self.assertEqual(command["operation"], operation)
                    self.assertIn("expiresAt", command)
                    self.assertNotIn("command", exchange(poll))
                    finish(command, result)
                    status(call, expected)

                call = start_command("open", budget=0.25)
                status(call, 503)
                self.assertNotIn("command", exchange(poll))

                call = start_command("open")
                call[0].cancelled.set()
                status(call, 503)
                self.assertNotIn("command", exchange(poll))

                call = start_command("open", budget=0.35)
                late = exchange(poll)["command"]
                status(call, 503)
                self.assertNotIn("command", exchange(poll))
                self.assertEqual(self.bridge.command_handler("open")(request, None).status, 503)
                finish(late, "ok")

                call = start_command("mark_read")
                cancelled = exchange(poll)["command"]
                call[0].cancelled.set()
                status(call, 503)
                self.assertNotIn("command", exchange(poll))
                finish(cancelled, "ok")

                if attempt == 0:
                    interrupted = start_command("open")
                    self.assertIn("command", exchange(poll))
            session.join(2)
            self.assertFalse(session.is_alive())
            if attempt == 0:
                status(interrupted, 503)

    def test_connection_failure(self):
        def connect():
            raise ConnectionRefusedError

        output = BytesIO()
        relay(BytesIO(frame(HELLO, NATIVE)), output, connect)
        self.assertEqual(read(BytesIO(output.getvalue())), {"type": "error", "code": "worker_unavailable"})
        refused = self.exchange([HELLO | {"token": "b" * 64}])
        self.assertEqual(read(refused), {"type": "error", "code": "unauthorized"})

    def test_account_response_validation(self):
        self.assertTrue(valid_accounts([]))
        self.assertTrue(valid_accounts(ACCOUNTS))
        for rejected in (ACCOUNTS * 2, [{}], [{"id": "a@invalid.test", "type": "imap"}],
                         [ACCOUNTS[0] | {"name": "Private account"}], [{"id": "x", "type": 4}]):
            self.assertFalse(valid_accounts(rejected))
        output = self.exchange([HELLO, {"type": "sync", "accounts": [{}]}])
        self.assertEqual(read(output)["type"], "welcome")
        self.assertEqual(read(output), {"type": "error", "code": "invalid_message"})
        self.assertIsNone(self.bridge.status(None, None).body["lastSuccessfulSynchronization"])

    def test_sdk_registration_and_status(self):
        contract = (ROOT / "openapi.json").read_bytes()
        left, right = socket.socketpair()
        done = []
        session_id = str(uuid4())

        def run():
            run_worker(
                DescriptorChannel(right.detach()), plugin_id="thunderbird", release=VERSION,
                contract_sha256=hashlib.sha256(contract).hexdigest(),
                handlers={"status": self.bridge.status, "accounts": self.bridge.accounts},
            )
            done.append(True)

        channel = DescriptorChannel(left.detach())
        try:
            thread = Thread(target=run, daemon=True)
            thread.start()
            self.assertEqual(channel.receive(timeout=3), {
                "type": "hello", "pluginId": "thunderbird", "release": VERSION, "versions": ["1.0"],
            })
            channel.send({"type": "welcome", "version": "1.0", "sessionId": session_id})
            registration = channel.receive(timeout=3)
            self.assertEqual(registration, {
                "type": "register", "sessionId": session_id, "topics": [],
                "contractSha256": hashlib.sha256(contract).hexdigest(),
                "operations": ["accounts", "status"],
            })
            channel.send({"type": "registered", "sessionId": session_id})
            channel.send({
                "type": "invoke", "id": str(uuid4()), "sessionId": session_id, "operationId": "status",
                "path": {}, "query": {}, "budgetMs": 1500,
            })
            response = channel.receive(timeout=3)
            self.assertEqual(response["status"], 200)
            self.assertEqual(response["body"], {
                "extensionVersion": None, "adapterVersion": None, "connectionState": "disconnected",
                "thunderbirdAvailable": False, "lastSuccessfulSynchronization": None,
            })
        finally:
            channel.close()
        thread.join(timeout=3)
        self.assertEqual(done, [True])

    def test_build(self):
        sdk = Path(local_api_sdk.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            out = path / "artifacts"
            build(out, sdk, path / "missing", path / "token")
            reproducible = path / "second"
            build(reproducible, sdk, path / "missing", path / "token")
            for artifact in (HOST, "bundle/plugin.json", "bundle/bin/thunderbird", "local-api-thunderbird.xpi"):
                self.assertEqual((out / artifact).read_bytes(), (reproducible / artifact).read_bytes())
            self.assertTrue(os.access(out / "bundle/bin/thunderbird", os.X_OK))
            with ZipFile(out / "local-api-thunderbird.xpi") as archive:
                self.assertIn("manifest.json", archive.namelist())
            result = subprocess.run([out / HOST], input=frame(HELLO, NATIVE),
                                    capture_output=True, timeout=5, check=True)
            self.assertEqual(read(BytesIO(result.stdout)), {"type": "error", "code": "worker_unavailable"})
