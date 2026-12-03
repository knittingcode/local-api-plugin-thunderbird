from queue import Queue
from socket import socketpair
from threading import Thread
import unittest
from uuid import uuid4

from event_channel import EventChannel
from local_api_sdk import DescriptorChannel, Response, run_worker


class EventChannelTests(unittest.TestCase):
    def test_publishes_without_an_http_invocation_after_registration(self):
        left, right = socketpair()
        channel = EventChannel(DescriptorChannel(right.detach()))
        engine = DescriptorChannel(left.detach())
        failures = Queue()

        def run():
            try:
                run_worker(channel, plugin_id="thunderbird", release="0.2.0",
                           contract_sha256="0" * 64, handlers={"status": lambda *_: Response(200)},
                           topics=["connection.changed.v1"])
            except Exception as error:
                failures.put(error)

        session = str(uuid4())
        thread = Thread(target=run, daemon=True)
        channel.start()
        thread.start()
        try:
            self.assertEqual(engine.receive(timeout=2)["type"], "hello")
            engine.send({"type": "welcome", "sessionId": session, "version": "1.0"})
            self.assertEqual(engine.receive(timeout=2)["topics"], ["connection.changed.v1"])
            engine.send({"type": "registered", "sessionId": session})
            ping = {"id": str(uuid4()), "sessionId": session}
            engine.send({"type": "ping", **ping})
            self.assertEqual(engine.receive(timeout=2), {"type": "pong", **ping})
            data = {"connectionState": "connected"}
            channel.publish("connection.changed.v1", data)
            self.assertEqual(engine.receive(timeout=2), {
                "type": "publish", "sessionId": session, "topic": "connection.changed.v1", "data": data,
            })
        finally:
            engine.close()
            thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(failures.empty())
