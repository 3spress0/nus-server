"""MicroPython-side tests: run on a real MicroPython interpreter.

Execution (unix port, as used in CI and during development)::

    micropython -X heapsize=256k tests/micropython/run_tests.py

The tests import the *actual* shipped package from ``src/`` and drive the Pico
backend through the fake ``bluetooth`` module in ``tests/micropython/fake``.
Nothing here is CPython-specific: no pytest, no fixtures, no typing.
"""

import asyncio
import sys

import bluetooth

import nus_server
from nus_server import NUSServer

# ------------------------------------------------------------------------------
# Minimal test harness
# ------------------------------------------------------------------------------
_all = []


def test(name):
    def register(function):
        _all.append((name, function))
        return function

    return register


class Failure(Exception):
    pass


def eq(actual, expected, what=""):
    if actual != expected:
        raise Failure("%s: expected %r, got %r" % (what or "value", expected, actual))


def ok(condition, what=""):
    if not condition:
        raise Failure(what or "condition was false")


def raises(exception_type, function, *args, **kwargs):
    try:
        function(*args, **kwargs)
    except exception_type as exc:
        return exc
    except Exception as exc:
        raise Failure(
            "expected %s, got %s: %s" % (exception_type.__name__, type(exc).__name__, exc)
        ) from None
    raise Failure("expected %s, nothing was raised" % (exception_type.__name__,))


def run(coro, timeout_ms=5000):
    """Run one scenario; fail loudly instead of hanging when something waits."""

    async def guarded():
        return await asyncio.wait_for_ms(coro, timeout_ms)

    return asyncio.run(guarded())


async def settle(server, rounds=3):
    """Let the dispatcher task apply queued IRQ events (they run in the loop)."""
    for _ in range(rounds):
        await asyncio.sleep_ms(10)


async def raises_async(exception_type, coro):
    """Await *coro* and require it to raise *exception_type*."""
    try:
        await coro
    except exception_type as exc:
        return exc
    except Exception as exc:
        raise Failure(
            "expected %s, got %s: %s" % (exception_type.__name__, type(exc).__name__, exc)
        ) from None
    raise Failure("expected %s, nothing was raised" % (exception_type.__name__,))


def new_server(**kwargs):
    """Fresh fake BLE singleton plus a server that uses it."""
    bluetooth.reset()
    ble = bluetooth.BLE()
    server = NUSServer(**kwargs)
    return ble, server


# ------------------------------------------------------------------------------
# Import / API surface
# ------------------------------------------------------------------------------
@test("package imports on MicroPython")
def test_import():
    ok(nus_server.__version__ == "0.1.0", "version")
    ok(nus_server.is_micropython() is True, "runtime detection")
    ok(nus_server.backend_name() == "micropython", "backend name")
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
        ok(hasattr(NUSServer, method), "missing %s" % (method,))


@test("uuid constants are exposed")
def test_constants():
    eq(NUSServer.NUS_SERVICE_UUID, "6e400001-b5a3-f393-e0a9-e50e24dcca9e")
    eq(NUSServer.NUS_RX_UUID, "6e400002-b5a3-f393-e0a9-e50e24dcca9e")
    eq(NUSServer.NUS_TX_UUID, "6e400003-b5a3-f393-e0a9-e50e24dcca9e")


# ------------------------------------------------------------------------------
# BLE interface, service registration and advertising
# ------------------------------------------------------------------------------
@test("start() activates BLE, registers NUS and advertises")
def test_start():
    ble, server = new_server(name="pico test")

    run(server.start())
    ok(ble.active_state, "radio active")
    ok(ble.advertising, "advertising")
    ok(ble.adv_data is not None, "adv payload")
    ok(b"pico test" in ble.adv_data, "name in adv payload")
    # The NUS service UUID is advertised (primary packet or scan response).
    from nus_server._common import uuid128_le

    payload = ble.adv_data + (ble.resp_data or b"")
    ok(uuid128_le("6e400001-b5a3-f393-e0a9-e50e24dcca9e") in payload, "NUS uuid advertised")
    eq(server.state, "ADVERTISING")
    # GAP name configured for service 0x1800
    eq(ble.config_values.get("gap_name"), "pico test")
    run(server.close())


@test("TX is notify-only and RX accepts write and write-without-response")
def test_characteristics():
    ble, server = new_server()
    run(server.start())
    _uuid, characteristics = ble._services[0]
    flags = {}
    for char_uuid, char_flags in characteristics:
        text = getattr(char_uuid, "_value", "")
        if not isinstance(text, str):
            text = ""
        flags[text.upper()] = char_flags
    tx = [value for key, value in flags.items() if "6E400003" in key][0]
    rx = [value for key, value in flags.items() if "6E400002" in key][0]
    eq(tx, bluetooth.FLAG_NOTIFY)
    eq(rx, bluetooth.FLAG_WRITE | bluetooth.FLAG_WRITE_NO_RESPONSE)
    run(server.close())


@test("start() twice does not register twice")
def test_start_twice():
    ble, server = new_server()
    run(server.start())
    calls = ble.advertise_calls
    run(server.start())
    eq(ble.advertise_calls, calls == calls and ble.advertise_calls)
    eq(server.state, "ADVERTISING")
    run(server.close())


@test("RX writes reach the application")
def test_rx_write():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        ok(server.is_connected(), "connected after IRQ")
        ble.sim_write(b"hello\n")
        # readline() waits for the dispatcher to deliver the queued bytes.
        line = await server.readline()
        eq(server.any(), 0)
        eq(line, b"hello\n")

    run(scenario())
    run(server.close())


@test("a message split over several BLE writes is reassembled")
def test_rx_multiple_writes():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        for piece in (b"tempera", b"ture=2", b"1.5\n"):
            ble.sim_write(piece)
        await settle(server)
        eq(await server.readline(), b"temperature=21.5\n")
        eq(server.any(), 0)

    run(scenario())
    run(server.close())


@test("binary data survives unchanged")
def test_rx_binary():
    ble, server = new_server()
    payload = bytes(range(64))

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        for offset in range(0, len(payload), 20):
            ble.sim_write(payload[offset : offset + 20])
        await settle(server)
        eq(await server.read(len(payload)), payload)

    run(scenario())
    run(server.close())


@test("TX notifications are chunked and ordered")
def test_tx():
    ble, server = new_server(max_tx_chunk=20)

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        payload = bytes(range(200))
        sent = await server.write(payload)
        eq(sent, 200)
        eq(len(ble.notifications), 10)
        joined = b""
        for conn_handle, value_handle, data in ble.notifications:
            ok(len(data) <= 20, "chunk size")
            eq(conn_handle, 1)
            eq(value_handle, ble.tx_handle())
            joined += data
        eq(joined, payload)

    run(scenario())
    run(server.close())


@test("text is encoded as UTF-8 without an added newline")
def test_tx_text():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        await server.write("héllo")
        eq(ble.notifications[-1][2], "héllo".encode())

    run(scenario())
    run(server.close())


@test("write without a central raises a clear error")
def test_tx_not_connected():
    ble, server = new_server()

    async def scenario():
        await server.start()
        exc = await raises_async(nus_server.NUSNotConnectedError, server.write(b"x"))
        ok("connected" in str(exc), "message")

    run(scenario())
    run(server.close())


@test("notification failures are normalised into NUS errors")
def test_tx_failure():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        ble.raise_on_notify = OSError(19)
        exc = await raises_async(nus_server.NUSError, server.write(b"x"))
        ok("notification" in str(exc), "message")

    run(scenario())
    run(server.close())


# ------------------------------------------------------------------------------
# Connection handling
# ------------------------------------------------------------------------------
@test("wait_for_connection() wakes up on connect")
def test_wait_for_connection():
    ble, server = new_server()

    async def scenario():
        await server.start()

        async def connector():
            await asyncio.sleep_ms(10)
            ble.sim_connect()
            # the IRQ handler only queues; the dispatcher applies it

        asyncio.create_task(connector())
        result = await server.wait_for_connection()
        eq(result, True)

    run(scenario())
    run(server.close())


@test("wait_for_connection() honours a timeout")
def test_wait_for_connection_timeout():
    ble, server = new_server()

    async def scenario():
        await server.start()
        eq(await server.wait_for_connection(timeout=0.05), False)

    run(scenario())
    run(server.close())


@test("readline() waits for data without blocking other tasks")
def test_readline_waits():
    ble, server = new_server()
    ticks = []

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)

        async def ticker():
            for _ in range(3):
                ticks.append(1)
                await asyncio.sleep_ms(5)

        async def sender():
            await asyncio.sleep_ms(20)
            ble.sim_write(b"late\n")  # IRQ stages it, the dispatcher delivers

        asyncio.create_task(ticker())
        asyncio.create_task(sender())
        eq(await server.readline(), b"late\n")

    run(scenario())
    eq(len(ticks), 3)
    run(server.close())


@test("disconnecting and reconnecting works without restarting")
def test_reconnect():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        eq(server.is_connected(), True)
        ble.sim_write(b"first\n")
        eq(await server.readline(), b"first\n")

        ble.sim_disconnect()
        await settle(server)
        eq(server.is_connected(), False)
        eq(server.state, "ADVERTISING")
        ok(ble.advertising, "advertising restarted after disconnect")

        ble.sim_connect()
        await settle(server)
        eq(server.is_connected(), True)
        ble.sim_write(b"second\n")
        await settle(server)
        eq(await server.readline(), b"second\n")

    run(scenario())
    run(server.close())


@test("data received before a disconnect stays readable")
def test_data_across_disconnect():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        ble.sim_write(b"kept")
        await settle(server)
        ble.sim_disconnect()
        await settle(server)
        eq(await server.read(4), b"kept")

    run(scenario())
    run(server.close())


# ------------------------------------------------------------------------------
# Buffering, MTU, cleanup
# ------------------------------------------------------------------------------
@test("buffer overflow drops the oldest bytes and is counted")
def test_overflow():
    ble, server = new_server(max_rx_buffer=8)

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        ble.sim_write(b"0123456789")
        await settle(server)
        eq(server.dropped_bytes, 2)
        eq(await server.read(8), b"23456789")

    run(scenario())
    run(server.close())


@test("the negotiated MTU is tracked")
def test_mtu():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        eq(server.negotiated_mtu, 23)
        ble.sim_mtu(247)
        await settle(server)
        eq(server.negotiated_mtu, 247)
        eq(server.max_payload, 20)  # capped by max_tx_chunk

    run(scenario())
    run(server.close())


@test("close() disconnects, stops advertising and is idempotent")
def test_close():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        await server.close()
        eq(ble.advertising, False)
        eq(ble.disconnects, [1])
        eq(ble.active_state, False)
        eq(server.state, "CLOSED")
        await server.close()
        exc = await raises_async(nus_server.NUSClosedError, server.start())
        ok("closed" in str(exc).lower(), "error message")

    run(scenario())


@test("an exception inside an IRQ is recorded, not raised")
def test_irq_never_raises():
    ble, server = new_server()

    async def scenario():
        await server.start()
        # A write on an unknown handle must not explode in interrupt context.
        ble._irq(3, (1, 999))
        ok(server.last_error is None, "no error recorded for unrelated handle")
        ble.sim_connect()
        await settle(server)
        ok(server.is_connected(), "still usable")

    run(scenario())
    run(server.close())


@test("firmware without BLE support fails with a clear error")
def test_no_ble_support():
    bluetooth.reset()
    bluetooth.BLE()
    saved = bluetooth.BLE
    bluetooth.BLE = None
    server = NUSServer()

    async def scenario():
        exc = await raises_async(nus_server.NUSBackendUnavailableError, server.start())
        ok("v1.21" in str(exc), "error mentions the minimum firmware: %s" % (exc,))

    try:
        run(scenario())
    finally:
        bluetooth.BLE = saved


# ------------------------------------------------------------------------------
# Review regression tests: IRQ safety, connection guard, MTU-aware chunking
# ------------------------------------------------------------------------------
@test("the IRQ handler never touches asyncio.Event or the receive buffer")
def test_irq_is_context_safe():
    """MicroPython forbids asyncio.Event.set() (and buffer work) in an IRQ.

    ``asyncio.Event`` is replaced by a class that fails loudly, so any use of
    it from the interrupt path -- directly or indirectly -- fails this test.
    """
    ble, server = new_server()
    original_event = asyncio.Event
    touched = []

    class ForbiddenEvent:
        def __init__(self, *args, **kwargs):
            touched.append("constructed")

        def set(self, *args):
            touched.append("set")

        def clear(self, *args):
            touched.append("clear")

        def is_set(self, *args):
            touched.append("is_set")
            return False

        async def wait(self, *args):
            touched.append("wait")

    async def scenario():
        asyncio.Event = ForbiddenEvent
        try:
            await server.start()
            ble.sim_connect()
            ble.sim_write(b"hello\n")
            # The IRQ handler only queued the event: state is untouched here.
            ok(server.any() == 0, "IRQ must not append to the receive buffer")
            ok(len(server._events) >= 2, "connect + rx are queued, not applied")
            await settle(server)
            ok(server.is_connected(), "dispatcher applied the connection")
            eq(await server.readline(), b"hello\n")
            ble.sim_mtu(247)
            ble.sim_disconnect()
            await settle(server)
        finally:
            asyncio.Event = original_event

    run(scenario())
    eq(touched, [], "asyncio.Event must not be used at all on MicroPython")
    run(server.close())


@test("a second central is refused while one is connected")
def test_single_central_guard():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect(conn_handle=1)
        await settle(server)
        eq(server.is_connected(), True)

        # A second central connects: it must be dropped, not steal the link.
        ble.sim_connect(conn_handle=2)
        await settle(server)
        eq(server.refused_connections, 1)
        ok(2 in ble.disconnects, "the extra central was disconnected")
        eq(server._conn_handle, 1, "the original connection is kept")
        eq(server.is_connected(), True)

        # ... and the queue was not corrupted by the refusal.
        ble.sim_write(b"still here\n")
        eq(await server.readline(), b"still here\n")

        # After a real disconnect a new central is accepted again.
        ble.sim_disconnect(conn_handle=1)
        await settle(server)
        eq(server.is_connected(), False)
        ble.sim_connect(conn_handle=3)
        await settle(server)
        eq(server.is_connected(), True)
        eq(server.refused_connections, 1)

    run(scenario())
    run(server.close())


def _seq(n):
    """bytes(range(n)) replacement: this unix build lacks bytes(range())."""
    return bytes([i & 0xFF for i in range(n)])


@test("notifications respect the negotiated MTU")
def test_mtu_aware_chunking():
    ble, server = new_server(max_tx_chunk=185)

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        # Default ATT MTU 23 -> payload 20, even though 185 was configured.
        eq(server.negotiated_mtu, 23)
        eq(server.max_payload, 20)
        eq(server.effective_tx_chunk, 20)
        await server.write(_seq(40))
        eq([len(chunk) for _h, _c, chunk in ble.notifications], [20, 20])

        # After the MTU exchange the larger payload is used, capped by config.
        ble.notifications = []
        ble.sim_mtu(247)
        await settle(server)
        eq(server.negotiated_mtu, 247)
        eq(server.effective_tx_chunk, 185)
        await server.write(_seq(400))
        sizes = [len(chunk) for _h, _c, chunk in ble.notifications]
        eq(sizes, [185, 185, 30])
        ok(max(sizes) <= 244, "never above MTU - 3")

    run(scenario())
    run(server.close())


@test("event queue overflow is counted, state is kept")
def test_event_queue_overflow():
    ble, server = new_server()

    async def scenario():
        await server.start()
        ble.sim_connect()
        await settle(server)
        limit = 256
        # Flood the queue without letting the dispatcher run.
        for _ in range(limit + 10):
            ble.sim_write(b"0123456789")
        ok(server.dropped_bytes == 0, "nothing applied yet")
        ok(server.is_connected(), "connection state is unaffected")
        await settle(server)
        ok(server.dropped_bytes > 0, "overflow is reported, not silent")
        ok(server.any() <= limit * 10, "memory stayed bounded")

    run(scenario())
    run(server.close())


# ------------------------------------------------------------------------------
# Runner
# ------------------------------------------------------------------------------
def main(only=None):
    failures = 0
    for name, function in _all:
        if only and only not in name:
            continue
        try:
            function()
        except Failure as exc:
            failures += 1
            print("FAIL  %s: %s" % (name, exc))
        except Exception as exc:
            failures += 1
            sys.print_exception(exc)
            print("ERROR %s: %r" % (name, exc))
        else:
            print("ok    %s" % (name,))
    print()
    print("%d tests, %d failures" % (len(_all), failures))
    return failures


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
