"""Behavioural tests for the public API, run against the in-memory backend."""

import asyncio

import pytest

import nus_server
from nus_server import (
    NUSClosedError,
    NUSError,
    NUSNotConnectedError,
    NUSNotifyNotSubscribedError,
    NUSNotStartedError,
)

from .conftest import FakeBackend


class TestConstruction:
    def test_defaults(self, fake):
        assert fake.name == "test"
        assert fake.max_tx_chunk == 20
        assert fake.rx_buffer_size == 4096
        assert fake.is_connected() is False
        assert fake.any() == 0
        assert fake.state == "IDLE"

    def test_public_api_surface(self):
        for method in (
            "start",
            "close",
            "is_connected",
            "wait_for_connection",
            "write",
            "read",
            "readline",
            "any",
        ):
            assert hasattr(nus_server.NUSServer, method), method

    def test_invalid_arguments(self):
        with pytest.raises(ValueError):
            FakeBackend(name="")
        with pytest.raises(ValueError):
            FakeBackend(name="x" * 300)
        with pytest.raises(ValueError):
            FakeBackend(max_rx_buffer=0)
        with pytest.raises(ValueError):
            FakeBackend(max_tx_chunk=0)
        with pytest.raises(ValueError):
            FakeBackend(max_tx_chunk=999)

    def test_repr(self, connected):
        assert "NUSServer" in repr(connected)
        assert "connected=True" in repr(connected)


class TestLifecycle:
    async def test_start_is_idempotent(self, fake):
        await fake.start()
        await fake.start()
        assert fake.started == 1
        assert fake.state == "ADVERTISING"

    async def test_close_is_idempotent(self, fake):
        await fake.start()
        await fake.close()
        await fake.close()
        assert fake.stopped == 1
        assert fake.state == "CLOSED"

    async def test_close_before_start(self, fake):
        await fake.close()
        assert fake.state == "CLOSED"
        assert fake.stopped == 0

    async def test_context_manager(self, fake):
        async with fake as server:
            assert server is fake
            assert server.state == "ADVERTISING"
        assert fake.state == "CLOSED"

    async def test_methods_after_close(self, fake):
        await fake.start()
        await fake.close()
        with pytest.raises(NUSClosedError):
            await fake.start()
        with pytest.raises(NUSClosedError):
            await fake.write(b"x")
        with pytest.raises(NUSClosedError):
            await fake.wait_for_connection()

    async def test_start_failure_is_normalised(self, fake):
        async def boom(name):
            raise RuntimeError("radio off")

        fake._ble_start = boom
        with pytest.raises(NUSError) as info:
            await fake.start()
        assert "radio off" in str(info.value)
        assert fake.state == "IDLE"
        assert isinstance(fake.last_error, RuntimeError)


class TestConnectionState:
    async def test_wait_for_connection_returns_when_connected(self, started):
        task = asyncio.create_task(started.wait_for_connection())
        await asyncio.sleep(0.01)
        started.connect()
        started.flush()
        assert await asyncio.wait_for(task, 1) is True
        assert started.is_connected()

    async def test_wait_for_connection_returns_immediately_when_connected(self, connected):
        assert await asyncio.wait_for(connected.wait_for_connection(), 0.5) is True

    async def test_wait_for_connection_timeout(self, started):
        assert await started.wait_for_connection(timeout=0.05) is False

    async def test_wait_for_connection_requires_start(self, fake):
        with pytest.raises(NUSNotStartedError):
            await fake.wait_for_connection()

    async def test_wait_for_connection_does_not_block_other_tasks(self, started):
        ticks = []

        async def ticker():
            for _ in range(5):
                ticks.append(1)
                await asyncio.sleep(0.01)

        task = asyncio.create_task(started.wait_for_connection())
        await ticker()
        started.connect()
        started.flush()
        started.flush()
        assert await asyncio.wait_for(task, 1) is True
        assert len(ticks) == 5

    async def test_wait_for_disconnection(self, connected):
        task = asyncio.create_task(connected.wait_for_disconnection())
        await asyncio.sleep(0.01)
        connected.disconnect()
        connected.flush()
        assert await asyncio.wait_for(task, 1) is True
        assert not connected.is_connected()
        assert connected.state == "ADVERTISING"

    async def test_reconnect_after_disconnect(self, connected):
        connected.disconnect()
        connected.flush()
        assert not connected.is_connected()
        connected.connect()
        connected.flush()
        assert connected.is_connected()

    async def test_is_connected_falls_back_to_the_backend(self, started):
        started.connected_externally = True
        assert started.is_connected() is True
        started.connected_externally = False
        assert started.is_connected() is False


class TestWrite:
    async def test_writes_are_split_into_chunks(self, connected):
        connected.max_tx_chunk = 4
        sent = await connected.write(b"0123456789")
        assert sent == 10
        assert connected.notifications == [b"0123", b"4567", b"89"]
        assert connected.sent() == b"0123456789"

    async def test_text_is_utf8_encoded_without_newline(self, connected):
        await connected.write("héllo")
        assert connected.sent() == "héllo".encode()
        assert not connected.sent().endswith(b"\n")

    async def test_bytearray_and_memoryview(self, connected):
        await connected.write(bytearray(b"aa"))
        await connected.write(memoryview(b"bb"))
        assert connected.sent() == b"aabb"

    async def test_empty_payload_writes_nothing(self, connected):
        assert await connected.write(b"") == 0
        assert connected.notifications == []

    async def test_exact_chunk_multiple_has_no_empty_tail(self, connected):
        connected.max_tx_chunk = 5
        await connected.write(b"0123456789")
        assert connected.notifications == [b"01234", b"56789"]

    async def test_long_message_is_never_truncated(self, connected):
        connected.max_tx_chunk = 20
        payload = bytes(range(256)) * 8
        sent = await connected.write(payload)
        assert sent == len(payload)
        assert connected.sent() == payload
        assert all(len(chunk) <= 20 for chunk in connected.notifications)

    async def test_write_without_connection_raises(self, started):
        with pytest.raises(NUSNotConnectedError):
            await started.write(b"x")

    async def test_write_before_start_raises(self, fake):
        with pytest.raises(NUSNotStartedError):
            await fake.write(b"x")

    async def test_write_rejects_bad_type(self, connected):
        with pytest.raises(TypeError):
            await connected.write(1234)

    async def test_notify_not_subscribed_error(self, started):
        started.can_notify = False
        started.connect()
        started.flush()
        with pytest.raises(NUSNotifyNotSubscribedError):
            await started.write(b"x")

    async def test_unknown_subscription_state_does_not_block(self, connected):
        assert connected.can_notify is None
        assert await connected.write(b"ok") == 2

    async def test_partial_failure_is_reported_as_error(self, connected):
        connected.max_tx_chunk = 2
        connected.fail_after = 1
        with pytest.raises(NUSError) as info:
            await connected.write(b"abcdef")
        assert "after 2 of 6 bytes" in str(info.value)
        assert connected.notifications == [b"ab"]

    async def test_immediate_failure_is_reported_as_not_connected(self, connected):
        connected.fail_after = 0
        with pytest.raises(NUSNotConnectedError):
            await connected.write(b"abc")

    async def test_tx_delay_does_not_change_payload(self, connected):
        connected.max_tx_chunk = 2
        connected.tx_delay_ms = 1
        await connected.write(b"abcdef")
        assert connected.sent() == b"abcdef"


class TestRead:
    async def test_read_all_returns_buffer_without_waiting(self, connected):
        assert await connected.read() == b""
        connected.receive(b"abc")
        connected.flush()
        assert await connected.read() == b"abc"
        assert await connected.read() == b""

    async def test_read_size_waits_for_data(self, connected):
        task = asyncio.create_task(connected.read(3))
        await asyncio.sleep(0.01)
        connected.receive(b"hello")
        connected.flush()
        assert await asyncio.wait_for(task, 1) == b"hel"
        assert await connected.read() == b"lo"

    async def test_read_size_returns_available_bytes_when_fewer(self, connected):
        connected.receive(b"ab")
        connected.flush()
        assert await connected.read(10) == b"ab"

    async def test_read_size_zero(self, connected):
        connected.receive(b"ab")
        connected.flush()
        assert await connected.read(0) == b""

    async def test_read_timeout(self, connected):
        assert await connected.read(5, timeout=0.05) == b""

    async def test_disconnect_unblocks_read(self, connected):
        task = asyncio.create_task(connected.read(1))
        await asyncio.sleep(0.01)
        connected.disconnect()
        connected.flush()
        assert await asyncio.wait_for(task, 1) == b""

    async def test_read_negative_size(self, connected):
        with pytest.raises(ValueError):
            await connected.read(-1)

    async def test_data_arriving_in_packets_is_a_continuous_stream(self, connected):
        for piece in (b"0123", b"4567", b"89"):
            connected.receive(piece)
        connected.flush()
        assert await connected.read(5) == b"01234"
        assert await connected.read() == b"56789"


class TestReadline:
    async def test_immediate_line(self, connected):
        connected.receive(b"hello\n")
        connected.flush()
        assert await connected.readline() == b"hello\n"

    async def test_waits_for_terminator(self, connected):
        connected.receive(b"par")
        connected.flush()
        task = asyncio.create_task(connected.readline())
        await asyncio.sleep(0.01)
        assert not task.done()
        connected.receive(b"tial\nrest\n")
        connected.flush()
        assert await asyncio.wait_for(task, 1) == b"partial\n"
        assert await connected.readline() == b"rest\n"

    async def test_multiple_lines_preserved(self, connected):
        connected.receive(b"a\nb\nc\n")
        connected.flush()
        assert await connected.readline() == b"a\n"
        assert await connected.readline() == b"b\n"
        assert await connected.readline() == b"c\n"

    async def test_timeout_returns_partial_data_only_when_complete(self, connected):
        connected.receive(b"no newline")
        connected.flush()
        assert await connected.readline(timeout=0.05) == b""
        assert connected.any() == 10

    async def test_crlf(self, connected):
        connected.receive(b"win\r\n")
        connected.flush()
        assert await connected.readline() == b"win\r\n"

    async def test_disconnect_unblocks_readline(self, connected):
        connected.receive(b"partial")
        connected.flush()
        task = asyncio.create_task(connected.readline())
        await asyncio.sleep(0.01)
        connected.disconnect()
        connected.flush()
        assert await asyncio.wait_for(task, 1) == b""
        assert connected.any() == 7

    async def test_any_reports_buffered_bytes(self, connected):
        connected.receive(b"12345")
        connected.flush()
        assert connected.any() == 5
        # An incomplete line is not consumed by a timed-out readline().
        assert await connected.readline(timeout=0.02) == b""
        assert connected.any() == 5


class TestBuffering:
    async def test_overflow_is_counted_not_silent(self):
        server = FakeBackend(name="small", max_rx_buffer=8)
        await server.start()
        server.connect()
        server.flush()
        server.receive(b"0123456789")
        server.flush()
        assert server.dropped_bytes == 2
        assert await server.read() == b"23456789"

    async def test_flush_rx(self, connected):
        connected.receive(b"junk")
        connected.flush()
        await connected.flush_rx()
        assert connected.any() == 0

    async def test_state_survives_disconnect(self, connected):
        connected.receive(b"keep\nme\n")
        connected.flush()
        connected.disconnect()
        connected.flush()
        assert await connected.readline() == b"keep\n"
        assert await connected.readline() == b"me\n"
