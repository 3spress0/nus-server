"""Shared pytest fixtures: a fake BLE backend that needs no hardware.

The fake exercises the *real* :class:`nus_server._core.NUSServer`, so every
test covers the actual buffering, framing, chunking and error semantics that
both hardware backends use.
"""

import asyncio

import pytest

from nus_server import _core


class FakeBackend(_core.NUSServer):
    """In-memory NUS server used to test the shared API layer."""

    BACKEND_NAME = "fake"

    def __init__(self, *args, **kwargs):
        self.can_notify = kwargs.pop("can_notify", None)
        self.started = 0
        self.stopped = 0
        self.notifications = []
        self.fail_after = None
        self.connected_externally = False
        super().__init__(*args, **kwargs)

    async def _ble_start(self, name):
        self.started += 1
        self.started_name = name

    async def _ble_stop(self):
        self.stopped += 1

    async def _ble_notify(self, conn_handle, chunk):
        if self.fail_after is not None and len(self.notifications) >= self.fail_after:
            raise OSError(19, "ENODEV")
        self.notifications.append(bytes(chunk))

    def _ble_connected(self):
        return self.connected_externally

    def _ble_can_notify(self):
        return self.can_notify

    # -- helpers used by the tests -------------------------------------------
    # Backends queue events; they are applied by the dispatcher task, so tests
    # "deliver" an event and then let the loop run once (see flush()).
    def connect(self, conn_handle=1):
        self.connected_externally = True
        self._on_connect(conn_handle)

    def disconnect(self, conn_handle=1):
        self.connected_externally = False
        self._on_disconnect(conn_handle)

    def receive(self, data):
        self._on_rx(data)

    def report_mtu(self, payload):
        self._on_mtu(payload)

    def flush(self):
        """Apply everything queued so far (the dispatcher normally does this)."""
        self._drain_events()

    def sent(self):
        return b"".join(self.notifications)


@pytest.fixture
def fake():
    """A started fake server with a connected central."""
    server = FakeBackend(name="test")
    return server


@pytest.fixture
async def started(fake):
    await fake.start()
    return fake


@pytest.fixture
async def connected(started):
    started.connect()
    started.flush()
    return started


@pytest.fixture
def run():
    """Run a coroutine to completion on a fresh event loop."""

    def _run(coro):
        return asyncio.run(coro)

    return _run
