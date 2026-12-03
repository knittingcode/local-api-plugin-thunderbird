"""Real engine and adapter test with a synthetic Thunderbird stdio client."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from bridge import NATIVE, PROTOCOL, VERSION, frame, read_frame
from build import HOST, ROOT, build

TOKEN = "a" * 64
ACCOUNT = {"id": "account1", "type": "imap"}


def wait_for(check, seconds=12):
    until = monotonic() + seconds
    while monotonic() < until:
        try:
            if result := check():
                return result
        except (ConnectionError, http.client.HTTPException):
            pass
        sleep(0.05)
    raise AssertionError(f"Timed out waiting for {check.__name__}")


@contextmanager
def process(args, **options):
    with subprocess.Popen(args, **options) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def exchange(adapter, message):
    adapter.stdin.write(frame(message, NATIVE))
    adapter.stdin.flush()

    def read(size, remaining):
        if not select.select([adapter.stdout], [], [], remaining)[0]:
            raise TimeoutError
        return os.read(adapter.stdout.fileno(), size)

    return read_frame(read, NATIVE, 5)


def run(binary, sdk, root):
    runtime = root / "run"
    runtime.mkdir(mode=0o700)
    env = os.environ | {
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_RUNTIME_DIR": str(runtime),
        # Exercise the actual engine deadline below the old worker dispatch threshold.
        "LOCAL_API_TIMEOUT_MS": os.environ.get("LOCAL_API_TIMEOUT_MS", "2000"),
    }
    out = root / "artifacts"
    token_file = root / "token"
    token_file.write_text(TOKEN + "\n")
    token_file.chmod(0o600)
    build(out, sdk, runtime / "bridge", token_file)

    approved = subprocess.run(
        [binary, "plugins", "install", out / "bundle", "--alias", "--scope", "accounts.read",
         "--scope", "mail.messages.read", "--scope", "mail.events.read",
         "--scope", "mail.messages.open", "--scope", "mail.messages.write"],
        env=env, check=True, capture_output=True, text=True,
    )
    assert "Approved and enabled thunderbird" in approved.stdout
    print("Real engine accepted the bundle and scope", flush=True)

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]

    credential = (root / "config/local-api/read.token").read_text().strip()

    write_credential = (root / "config/local-api/write.token").read_text().strip()

    def get(path, authenticated=True, method="GET", grant=credential):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            headers = {"Authorization": f"Bearer {grant}"} if authenticated else {}
            conn.request(method, path, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
        finally:
            conn.close()

    def status_is(state):
        code, body = get("/thunderbird/status")
        return body if code == 200 and body["connectionState"] == state else None

    def engine():
        return process([binary, "serve", "--port", str(port)], env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def thunderbird():
        return process([out / HOST], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def synchronize(adapter):
        assert exchange(adapter, {
            "type": "hello", "protocol": PROTOCOL, "extensionVersion": "0.1.0", "token": TOKEN,
        }) == {"type": "welcome", "protocol": PROTOCOL}
        assert exchange(adapter, {"type": "sync", "accounts": [ACCOUNT]}) == {
            "type": "synced", "available": True,
        }
        status = wait_for(lambda: status_is("connected"))
        assert status["extensionVersion"] == "0.1.0" and status["adapterVersion"] == VERSION
        assert status["thunderbirdAvailable"] and status["lastSuccessfulSynchronization"]
        assert get("/thunderbird/accounts") == (200, {"accounts": [ACCOUNT]})
        assert get("/api/v1/plugins/thunderbird/accounts") == (200, {"accounts": [ACCOUNT]})

    with thunderbird() as adapter:
        with engine():
            registered = wait_for(lambda: status_is("disconnected"))
            assert registered["lastSuccessfulSynchronization"] is None
            assert get("/thunderbird/status", authenticated=False)[0] == 401
            assert get("/thunderbird/other")[0] == 404
            assert get("/thunderbird/accounts") == (503, {"code": "accounts_unavailable"})
            synchronize(adapter)
        # The old adapter was still running when the engine stopped.
        adapter.stdin.write(frame({"type": "sync", "accounts": [ACCOUNT]}, NATIVE))
        adapter.stdin.flush()
        adapter.wait(timeout=5)

    with engine():
        assert wait_for(lambda: status_is("disconnected"))["lastSuccessfulSynchronization"] is None
        with thunderbird() as adapter:
            synchronize(adapter)
            assert exchange(adapter, {"type": "sync", "accounts": [ACCOUNT | {"secret": "fake"}]}) == {
                "type": "error", "code": "invalid_message",
            }
        wait_for(lambda: status_is("disconnected"))
        with thunderbird() as adapter:
            synchronize(adapter)
            adapter.stdin.close()
            adapter.wait(timeout=5)
        wait_for(lambda: status_is("disconnected"))
        assert get("/thunderbird/accounts") == (503, {"code": "accounts_unavailable"})
        with thunderbird() as adapter:
            synchronize(adapter)
        with thunderbird() as adapter:
            from tests.test_mail import snapshot
            mail = snapshot()
            mail["accounts"] = ["account1"]
            assert exchange(adapter, {
                "type": "hello", "protocol": PROTOCOL, "extensionVersion": VERSION, "token": TOKEN,
            }) == {"type": "welcome", "protocol": PROTOCOL, "mail": 1, "commands": 1}
            path = "/thunderbird/messages/" + mail["messages"][0]["id"]
            assert get(path + "/open", method="POST", grant=write_credential) == (503, {"code": "mail_unavailable"})
            assert exchange(adapter, {"type": "sync", "accounts": [ACCOUNT], "mail": mail})["mailAvailable"]
            assert get("/thunderbird/messages/unread")[1]["total"] == 2
            assert get("/thunderbird/messages/recent?limit=1")[1]["messages"] == mail["messages"]
            assert get("/thunderbird/messages/id/" + mail["messages"][0]["id"])[0] == 200
            assert get("/thunderbird/accounts/account1/folders")[0] == 403
            assert get(path + "/open", method="POST")[0] == 403
            assert get("/thunderbird/messages/00000000-0000-0000-0000-000000000000/open",
                       method="POST", grant=write_credential)[0] == 404
            with ThreadPoolExecutor(max_workers=1) as pool:
                response = pool.submit(get, path + "/open", True, "POST", write_credential)
                expired = wait_for(lambda: exchange(adapter, {"type": "poll"}).get("command"))
                assert response.result() == (503, {"code": "mail_unavailable"})
                assert "command" not in exchange(adapter, {"type": "poll"})
                assert exchange(adapter, {"type": "commandResult", "id": expired["id"], "result": "ok"}) == {
                    "type": "commandAcknowledged",
                }
                for route, operation, result, status in (
                    ("open", "open", "ok", 204),
                    ("mark-read", "mark_read", "permission_required", 403),
                    ("mark-read", "mark_read", "ok", 204),
                    ("mark-unread", "mark_unread", "ok", 204),
                ):
                    response = pool.submit(get, path + "/" + route, True, "POST", write_credential)
                    command = wait_for(lambda: exchange(adapter, {"type": "poll"}).get("command"))
                    assert command["operation"] == operation
                    assert command["expiresAt"] > 0
                    assert exchange(adapter, {"type": "commandResult", "id": command["id"],
                                              "result": result}) == {"type": "commandAcknowledged"}
                    assert response.result()[0] == status
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/api/v1/events?topic=thunderbird%2Fmessage.received.v1",
                             headers={"Authorization": f"Bearer {credential}"})
                stream = conn.getresponse()
                assert stream.status == 200
                event = {key: mail["messages"][0][key]
                         for key in ("id", "accountId", "folderId", "read", "starred")}
                mail["events"] = [{"kind": "received", "message": event}]
                assert exchange(adapter, {"type": "sync", "accounts": [ACCOUNT], "mail": mail})["mailAvailable"]
                for _ in range(4):
                    if b"event: thunderbird/message.received.v1" in stream.readline():
                        payload = stream.readline().removeprefix(b"data: ")
                        assert json.loads(payload) == event
                        break
                else:
                    raise AssertionError("Expected message.received.v1 SSE event")
            finally:
                conn.close()

    print("Engine registration, HTTP contracts, engine restart and synthetic Thunderbird restart passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-e2e-") as directory:
        run(Path(shutil.which(sys.argv[1]) or sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() if len(sys.argv) > 2
            else ROOT.parent / "local-api-sdk", Path(directory))
