"""Emit unsolicited plugin events alongside the SDK's request-driven traffic."""

from queue import Empty, Full, Queue
from threading import Event, Lock, Thread


class EventChannel:
    def __init__(self, channel):
        self.channel = channel
        self.writer = Lock()
        self.closed = Event()
        self.events = Queue(maxsize=64)
        self.candidate = None
        self.session = None
        self.thread = None

    def publish(self, topic, data):
        if self.session and not self.closed.is_set():
            try:
                self.events.put_nowait((topic, data))
            except Full:
                pass  # The event stream is best effort.

    def send(self, message):
        with self.writer:
            self.channel.send(message)

    def receive(self, *args, **kwargs):
        # The next read after the acknowledgement starts only once the SDK
        # validates registration and launches its steady-state reader.
        if self.candidate is not None:
            self.session = self.candidate
        message = self.channel.receive(*args, **kwargs)
        if kwargs.get("frame_budget") == 5 and message.get("type") == "registered":
            self.candidate = message.get("sessionId")
        return message

    def start(self):
        self.thread = Thread(target=self._deliver, daemon=True)
        self.thread.start()

    def _deliver(self):
        while not self.closed.is_set():
            try:
                topic, data = self.events.get(timeout=0.1)
            except Empty:
                continue
            try:
                self.send({"type": "publish", "sessionId": self.session, "topic": topic, "data": data})
            except OSError:
                return
            self.closed.wait(0.025)

    def close(self):
        self.closed.set()
        if self.thread:
            self.thread.join()
        self.channel.close()
