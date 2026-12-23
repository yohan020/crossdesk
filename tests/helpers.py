import threading
import time


class FakeOutput:
    def __init__(self):
        self.events = []
        self.position_value = None

    def position(self, point):
        self.position_value = point
        self.events.append(("position", point))

    def key(self, name, down):
        self.events.append(("key", name, down))
        return True

    def button(self, name, down):
        self.events.append(("button", name, down))
        return True

    def scroll(self, dx, dy):
        self.events.append(("scroll", dx, dy))


class FakeChannel:
    def __init__(self):
        self.closed = threading.Event()
        self.messages = []

    def send(self, message):
        if self.closed.is_set():
            return False
        self.messages.append(message)
        return True


class FakeHost:
    def __init__(self, peers):
        self.peers = peers

    def get(self, side):
        return self.peers.get(side)


def eventually(predicate, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "Timed out waiting for asynchronous operation"
