"""Real engine and adapter test with a synthetic Thunderbird stdio client."""

from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import select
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
    }
    out = root / "artifacts"
    token_file = root / "token"
    token_file.write_text(TOKEN + "\n")
    token_file.chmod(0o600)
    build(out, sdk, runtime / "bridge", token_file)

    approved = subprocess.run(
        [binary, "plugins", "install", out / "bundle", "--alias", "--scope", "accounts.read"],
        env=env, check=True, capture_output=True, text=True,
    )
    assert "Approved and enabled thunderbird" in approved.stdout
    print("Real engine accepted the bundle and scope", flush=True)

    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]

    credential = (root / "config/local-api/read.token").read_text().strip()

    def get(path, authenticated=True):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            headers = {"Authorization": f"Bearer {credential}"} if authenticated else {}
            conn.request("GET", path, headers=headers)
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
            "type": "hello", "protocol": PROTOCOL, "extensionVersion": VERSION, "token": TOKEN,
        }) == {"type": "welcome", "protocol": PROTOCOL}
        assert exchange(adapter, {"type": "sync", "accounts": [ACCOUNT]}) == {
            "type": "synced", "available": True,
        }
        status = wait_for(lambda: status_is("connected"))
        assert status["extensionVersion"] == status["adapterVersion"] == VERSION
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

    print("Engine registration, HTTP contracts, engine restart and synthetic Thunderbird restart passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-e2e-") as directory:
        run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() if len(sys.argv) > 2
            else ROOT.parent / "local-api-sdk", Path(directory))
