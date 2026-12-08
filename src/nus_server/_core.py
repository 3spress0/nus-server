"""The public :class:`NUSServer` API, implemented once for every runtime.

This module owns *all* protocol-independent behaviour:

* the state machine (``IDLE -> STARTING -> ADVERTISING <-> CONNECTED -> CLOSED``)
* connection bookkeeping
* RX buffering and line framing (:class:`nus_server._stream.ByteStream`)
* TX chunking and ordering
* the documented API and error semantics

Only a handful of small primitives are delegated to a backend:

======================================  =======================================
Primitive                               Meaning
======================================  =======================================
``_ble_start(name)``                    register GATT services, advertise
``_ble_stop()``                         stop advertising, release resources
``_ble_notify(conn_handle, chunk)``     send one notification payload
``_ble_connected()``                    is a central connected right now?
``_ble_can_notify()``                   ``True``/``False``/``None`` (unknown)
======================================  =======================================

Backends report events by calling :meth:`NUSServer._on_connect`,
:meth:`NUSServer._on_disconnect` and :meth:`NUSServer._on_rx`.
"""

import asyncio
import time

from ._common import (
    DEFAULT_MAX_RX_BUFFER,
    DEFAULT_MAX_TX_CHUNK,
    DEFAULT_NAME,
    NUS_RX_UUID,
    NUS_SERVICE_UUID,
    NUS_TX_UUID,
    normalize_bytes,
)
from ._errors import (
    NUSClosedError,
    NUSError,
    NUSNotConnectedError,
    NUSNotifyNotSubscribedError,
    NUSNotStartedError,
)
from ._runtime import is_micropython as _is_micropython
from ._stream import ByteStream

# ------------------------------------------------------------------------------
# Runtime shims
# ------------------------------------------------------------------------------
try:  # MicroPython: integer millisecond clock, wrap-around safe
    _ticks_ms = time.ticks_ms  # type: ignore[attr-defined]
    _ticks_diff = time.ticks_diff  # type: ignore[attr-defined]
except AttributeError:  # CPython

    def _ticks_ms():
        return int(time.monotonic() * 1000)

    def _ticks_diff(later, earlier):
        return later - earlier


_EVENT_CONNECT = 1
_EVENT_DISCONNECT = 2
_EVENT_RX = 3
_EVENT_MTU = 4
_EVENT_EXTRA_CONNECTION = 5

#: Connection handle used by backends that cannot expose a numeric handle.
_ANY_CONNECTION = 0

#: Maximum number of queued backend events.  Bounds memory when the event loop
#: is busy (e.g. the application blocks in a long computation): the oldest
#: received data is dropped and counted instead of growing without limit.
_EVENT_QUEUE_LIMIT = 256

#: Granularity at which public waiting methods re-check the observable state.
#: Small enough to be imperceptible, large enough to keep the CPU idle.
_POLL_INTERVAL_MS = 20

_HAVE_SLEEP_MS = hasattr(asyncio, "sleep_ms")


async def _sleep_ms(milliseconds):
    """Sleep without blocking other tasks on either runtime."""
    if _HAVE_SLEEP_MS:
        await asyncio.sleep_ms(int(milliseconds))
    else:  # pragma: no cover - CPython always has sleep()
        await asyncio.sleep(milliseconds / 1000.0)


def _next_deadline(timeout):
    """Absolute deadline (ms) for a timeout in seconds, or ``None``."""
    if timeout is None:
        return None
    return _ticks_ms() + int(float(timeout) * 1000)


def _remaining_ms(deadline):
    """Milliseconds left until *deadline* (<= 0 when it has passed)."""
    if deadline is None:
        return None
    return _ticks_diff(deadline, _ticks_ms())


class _ThreadSafeFlag(object):
    """A self-clearing wake-up that may be set from a different context.

    On MicroPython this is :class:`asyncio.ThreadSafeFlag`, the primitive the
    documentation *requires* for "other threads, IRQs or scheduler callbacks":
    it is the only asyncio object that may be signalled outside the event loop.

    On CPython there are no IRQ handlers, and ``asyncio.Event`` is not
    thread-safe, so the equivalent is an ``Event`` fed through
    ``call_soon_threadsafe`` from foreign threads.

    MicroPython additionally allows only **one** task to wait on a
    ``ThreadSafeFlag`` at a time, which is why :class:`NUSServer` runs exactly
    one dispatcher task and has every public waiting method observe plain state
    (``is_connected()``, ``any()``) instead of waiting on its own flag.
    """

    __slots__ = ("_flag", "_loop", "_event", "_pending")

    def __init__(self):
        self._flag = asyncio.ThreadSafeFlag() if _is_micropython() else None
        self._loop = None
        self._event = None
        self._pending = False

    def _bind(self):
        """Create the CPython event inside the running loop (first wait)."""
        if self._event is None:
            self._loop = asyncio.get_event_loop()
            self._event = asyncio.Event()
        return self._event

    def set(self):
        """Wake the waiting task; safe from IRQ/thread context on MicroPython."""
        if self._flag is not None:
            self._flag.set()
            return
        # pragma: no cover - CPython path
        event = self._event
        if event is None:
            # No waiter has registered yet: remember the signal.
            self._pending = True
            return
        try:
            if self._loop.is_closed():
                return
            self._loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # loop gone during shutdown
            pass

    async def wait(self):
        """Wait for, and consume, the next signal."""
        if self._flag is not None:
            await self._flag.wait()
            return
        # pragma: no cover - CPython path
        event = self._bind()
        if self._pending:
            self._pending = False
            return
        await event.wait()
        event.clear()


class NUSServer:
    """A Nordic UART Service peripheral (server) for MicroPython and CPython.

    The object behaves like a wireless serial port: bytes written by the
    connected central become available through :meth:`read` and
    :meth:`readline`; bytes passed to :meth:`write` are sent to the central as
    notifications on the NUS TX characteristic.

    One central at a time is supported (version 0.1.0).  Reconnection after a
    disconnect is automatic -- the server simply advertises again.

    Parameters
    ----------
    name:
        Name used in advertising; this is what a scanner displays.
    max_rx_buffer:
        Maximum number of received bytes kept in memory.  When the buffer is
        full the oldest bytes are dropped and counted in :attr:`dropped_bytes`.
    max_tx_chunk:
        Maximum notification payload size.  ``20`` fits the default ATT MTU of
        23 bytes and works on every stack.  Use a larger value only when the
        central really negotiates a larger MTU.
    tx_delay_ms:
        Delay between notifications.  ``0`` sends chunks back to back; a small
        value (1-10 ms) helps some OS stacks that drop bursts.
    debug:
        When true, backend diagnostics are printed with ``print()``.
    """

    #: Identifies the selected backend implementation.
    BACKEND_NAME = "base"

    NUS_SERVICE_UUID = NUS_SERVICE_UUID
    NUS_RX_UUID = NUS_RX_UUID
    NUS_TX_UUID = NUS_TX_UUID

    # -- construction ---------------------------------------------------------
    def __init__(
        self,
        name=DEFAULT_NAME,
        max_rx_buffer=DEFAULT_MAX_RX_BUFFER,
        max_tx_chunk=DEFAULT_MAX_TX_CHUNK,
        tx_delay_ms=0,
        debug=False,
    ):
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a non-empty string")
        if len(name.encode("utf-8")) > 248:
            raise ValueError("name must be at most 248 UTF-8 bytes")
        max_rx_buffer = int(max_rx_buffer)
        if max_rx_buffer < 1:
            raise ValueError("max_rx_buffer must be >= 1")
        max_tx_chunk = int(max_tx_chunk)
        if max_tx_chunk < 1:
            raise ValueError("max_tx_chunk must be >= 1")
        if max_tx_chunk > 512:
            raise ValueError("max_tx_chunk must be <= 512 (ATT payload limit)")

        self.name = name
        self.max_tx_chunk = max_tx_chunk
        self.tx_delay_ms = max(0, int(tx_delay_ms))
        self.debug = bool(debug)

        self._rx = ByteStream(max_rx_buffer)
        self._state = "IDLE"
        self._conn_handle = None
        self._started = False
        self._closed = False
        self._last_error = None
        #: Notification payload size reported by the backend (``None``=unknown).
        self._mtu_payload = None
        # Event queue written by backends, drained by the dispatcher task.
        # Append-only lists: safe from an IRQ/thread as long as nothing is
        # removed while it runs.  Only the dispatcher (event loop) removes.
        self._events = []
        self._event_lock = False
        # Bytes dropped because the event queue overflowed (IRQ context).
        self._pending_dropped = 0
        self._wake = _ThreadSafeFlag()
        self._dispatcher = None
        self._extra_connection_reports = 0

    # -- introspection -------------------------------------------------------
    @property
    def state(self):
        """``"IDLE"``, ``"STARTING"``, ``"ADVERTISING"``, ``"CONNECTED"`` or ``"CLOSED"``."""
        return self._state

    @property
    def rx_buffer_size(self):
        """Configured maximum receive buffer size, in bytes."""
        return self._rx.max_buffer

    @property
    def dropped_bytes(self):
        """Bytes discarded so far because the receive buffer overflowed."""
        return self._rx.dropped

    @property
    def last_error(self):
        """Last error reported by the BLE stack, or ``None``.

        MicroPython cannot raise exceptions from its Bluetooth interrupt
        handler, so stack errors are recorded here instead of crashing the
        application.
        """
        return self._last_error

    @property
    def advertised_name(self):
        """Name a scanner shows, or ``None`` when the platform owns it.

        MicroPython and Bless advertise the configured ``name``; Windows
        generates its own advertisement and reports ``None`` here.
        """
        return self.name

    @property
    def name_warning(self):
        """Human-readable note about the advertised name, or ``None``.

        Only platforms that cannot honour ``name`` set this; it is ``None``
        everywhere else, so checking it is optional.
        """
        return None

    def is_connected(self):
        """``True`` while a central is connected.  Synchronous and cheap."""
        if self._conn_handle is not None:
            return True
        if not self._started:
            return False
        try:
            return bool(self._ble_connected())
        except Exception as exc:  # noqa: BLE001 - a query must never raise
            self._last_error = exc
            return False

    def any(self):
        """Number of buffered bytes waiting to be read."""
        return self._rx.any()

    @property
    def effective_tx_chunk(self):
        """Notification payload actually used by :meth:`write`.

        The configured ``max_tx_chunk``, lowered to the payload size the
        backend reports for the current link (``min(max_tx_chunk, MTU - 3)``).
        On MicroPython this follows the negotiated ATT MTU; on desktops the
        backend reports what the OS stack allows.
        """
        limit = self._mtu_payload
        if limit and limit < self.max_tx_chunk:
            return limit
        return self.max_tx_chunk

    # -- lifecycle -----------------------------------------------------------
    async def start(self):
        """Activate BLE, register the NUS service and start advertising.

        Idempotent: calling it again is a no-op.  Returns ``self`` so it can be
        chained.
        """
        if self._closed:
            raise NUSClosedError()
        if self._started:
            return self
        self._state = "STARTING"
        try:
            await self._ble_start(self.name)
        except NUSError:
            self._state = "IDLE"
            raise
        except Exception as exc:  # noqa: BLE001 - normalise backend failures
            self._state = "IDLE"
            self._last_error = exc
            raise NUSError("failed to start BLE: %s" % (exc,)) from exc
        self._started = True
        self._state = "ADVERTISING"
        self._start_dispatcher()
        return self

    async def close(self):
        """Stop advertising, disconnect the central and release resources.

        Safe to call twice and safe to call before :meth:`start`.
        """
        if self._closed:
            return
        self._closed = True
        try:
            if self._started:
                await self._ble_stop()
        finally:
            await self._stop_dispatcher()
            self._state = "CLOSED"
            self._conn_handle = None
            self._mtu_payload = None

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    # -- connection handling --------------------------------------------------
    async def wait_for_connection(self, timeout=None):
        """Wait asynchronously until a central connects.

        Returns ``True`` when a connection exists (immediately if one is
        already active).  With *timeout* in seconds, returns ``False`` if the
        time expires first; without it, waits forever.  Other tasks keep
        running and incoming data keeps being buffered while waiting.
        """
        self._check_usable()
        deadline = _next_deadline(timeout)
        while not self.is_connected():
            if self._closed:
                raise NUSClosedError()
            remaining = _remaining_ms(deadline)
            if remaining is not None and remaining <= 0:
                return self.is_connected()
            await self._wait_tick(remaining)
        return True

    async def wait_for_disconnection(self, timeout=None):
        """Wait until the central disconnects; ``False`` on timeout."""
        self._check_usable()
        deadline = _next_deadline(timeout)
        while self.is_connected():
            if self._closed:
                return True
            remaining = _remaining_ms(deadline)
            if remaining is not None and remaining <= 0:
                return not self.is_connected()
            await self._wait_tick(remaining)
        return True

    # -- reading -------------------------------------------------------------
    async def read(self, size=None, timeout=None):
        """Read received bytes.

        * ``read()`` -- return every buffered byte, without waiting
          (possibly ``b""``).
        * ``read(n)`` -- return between 1 and ``n`` bytes, waiting
          asynchronously until data is available.
        * ``timeout`` in seconds bounds the wait; the result may then be
          shorter than requested, or empty.

        Unread bytes stay buffered, in order.
        """
        self._check_usable()
        if size is not None:
            size = int(size)
            if size < 0:
                raise ValueError("size must be >= 0")
        if size is None:
            return self._rx.read()
        if size == 0:
            return b""
        if not self.any():
            await self._wait_for_data(timeout)
        return self._rx.read(size)

    async def readline(self, timeout=None):
        """Read one newline-terminated line, terminator included.

        Lines are reconstructed across BLE packets.  Waits asynchronously for
        the terminator; with *timeout* it returns whatever is buffered
        (possibly ``b""``) when time is up.  Further lines stay buffered.
        """
        self._check_usable()
        if timeout is not None:
            timeout = float(timeout)
            if timeout < 0:
                raise ValueError("timeout must be >= 0")
        deadline = _next_deadline(timeout)
        while True:
            if self._rx.has_line():
                return self._rx.readline()
            if self._closed or not self.is_connected():
                # Nothing can complete the line any more: hand back what we
                # have instead of blocking forever.  The bytes stay buffered.
                return self._rx.readline()
            remaining = _remaining_ms(deadline)
            if remaining is not None and remaining <= 0:
                return self._rx.readline()
            await self._wait_tick(remaining)

    # -- writing -------------------------------------------------------------
    async def write(self, data):
        """Send bytes or text to the connected central.

        ``bytes``, ``bytearray``, ``memoryview`` and ``str`` (UTF-8) are
        accepted.  The payload is split into ``max_tx_chunk`` notifications,
        in order, without truncation; no newline is appended.

        Returns the number of bytes sent.

        Raises
        ------
        NUSNotStartedError
            :meth:`start` was not called.
        NUSNotConnectedError
            No central is connected.
        NUSNotifyNotSubscribedError
            The backend knows no central subscribed to TX notifications.
        NUSError
            Delivery failed after some bytes were already sent.
        """
        self._check_usable()
        if not self._started:
            raise NUSNotStartedError()
        payload = normalize_bytes(data, "data")
        if not payload:
            return 0

        conn_handle = self._require_connection()
        self._check_notify_supported()

        total = len(payload)
        chunk_size = self.effective_tx_chunk
        offset = 0
        while offset < total:
            end = offset + chunk_size
            if end > total:
                end = total
            chunk = payload[offset:end]
            try:
                await self._ble_notify(conn_handle, chunk)
            except NUSError:
                raise
            except Exception as exc:  # noqa: BLE001 - normalise backend failure
                self._last_error = exc
                if offset:
                    raise NUSError(
                        "notification failed after %d of %d bytes: %s" % (offset, total, exc)
                    ) from exc
                raise NUSNotConnectedError("notification failed: %s" % (exc,)) from exc
            offset = end
            if self.tx_delay_ms and offset < total:
                await _sleep_ms(self.tx_delay_ms)
        return total

    async def flush_rx(self):
        """Discard all buffered received bytes."""
        self._rx.clear()

    # -- event plumbing ------------------------------------------------------
    # Backends (and MicroPython IRQ handlers) only ever *queue* events.  Every
    # state change and every buffer append happens in the dispatcher task, i.e.
    # in the normal asyncio context.  That is what MicroPython requires:
    # ``asyncio.Event.set`` must not be called from an IRQ, only
    # ``ThreadSafeFlag.set`` may be.
    def _post(self, kind, value=None):
        """Queue an event for the dispatcher (IRQ/thread safe on MicroPython).

        This is the *only* thing an interrupt handler does besides reading the
        characteristic.  The queue is bounded; when it is full the oldest
        received data is dropped and counted, connection state is never lost.
        """
        events = self._events
        if len(events) >= _EVENT_QUEUE_LIMIT:
            for index in range(len(events)):
                if events[index][0] == _EVENT_RX:
                    self._pending_dropped += len(events[index][1] or b"")
                    events.pop(index)
                    break
            else:
                # Nothing droppable: refuse the newest event but keep the count
                # so the overflow stays visible to the application.
                self._pending_dropped += len(value or b"")
                self._wake.set()
                return
        events.append((kind, value))
        self._wake.set()

    def _start_dispatcher(self):
        if self._dispatcher is None:
            self._dispatcher = asyncio.create_task(self._dispatch())

    async def _stop_dispatcher(self):
        task = self._dispatcher
        self._dispatcher = None
        if task is not None:
            try:
                task.cancel()
            except Exception:  # noqa: BLE001 - already finished
                pass
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._drain_events()

    async def _dispatch(self):
        """Consume queued events and apply them in the asyncio context."""
        while True:
            if not self._event_lock:
                self._drain_events()
            await self._wake.wait()

    def _flush_events(self):
        """Apply queued events immediately (tests and non-IRQ backends)."""
        self._drain_events()

    def _drain_events(self):
        self._event_lock = True
        try:
            if self._pending_dropped:
                self._rx.dropped += self._pending_dropped
                self._pending_dropped = 0
            while self._events:
                kind, value = self._events.pop(0)
                if kind == _EVENT_CONNECT:
                    self._apply_connect(value)
                elif kind == _EVENT_DISCONNECT:
                    self._apply_disconnect(value)
                elif kind == _EVENT_RX:
                    self._apply_rx(value)
                elif kind == _EVENT_MTU:
                    self._apply_mtu(value)
                elif kind == _EVENT_EXTRA_CONNECTION:
                    self._apply_extra_connection(value)
        finally:
            self._event_lock = False

    def _apply_connect(self, conn_handle):
        if conn_handle is None:
            conn_handle = _ANY_CONNECTION
        self._conn_handle = conn_handle
        if not self._closed:
            self._state = "CONNECTED"

    def _apply_disconnect(self, conn_handle):
        if conn_handle is None or conn_handle == self._conn_handle:
            self._conn_handle = None
        if not self._closed:
            self._state = "ADVERTISING"

    def _apply_rx(self, data):
        if data:
            self._rx.append(data)

    def _apply_mtu(self, payload):
        # Payload size per notification as reported by the backend.
        self._mtu_payload = payload

    def _apply_extra_connection(self, conn_handle):
        self._extra_connection_reports += 1
        self._state = "CONNECTED"
        try:
            self._refuse_extra_connection(conn_handle)
        except Exception as exc:  # noqa: BLE001 - a refusal must never crash
            self._last_error = exc

    def _refuse_extra_connection(self, conn_handle):  # pragma: no cover - abstract
        return None

    # -- hooks used by backends ----------------------------------------------
    def _on_connect(self, conn_handle=None):
        """Backend -> core: a central connected (queued, IRQ safe)."""
        self._post(_EVENT_CONNECT, conn_handle)

    def _on_disconnect(self, conn_handle=None):
        """Backend -> core: the central disconnected (queued, IRQ safe)."""
        self._post(_EVENT_DISCONNECT, conn_handle)

    def _on_rx(self, data):
        """Backend -> core: bytes arrived from the central (queued, IRQ safe)."""
        if data:
            self._post(_EVENT_RX, bytes(data))

    def _on_mtu(self, payload):
        """Backend -> core: usable notification payload size (queued)."""
        if payload:
            self._post(_EVENT_MTU, int(payload))

    def _on_extra_connection(self, conn_handle=None):
        """Backend -> core: a second central tried to connect (queued)."""
        self._post(_EVENT_EXTRA_CONNECTION, conn_handle)

    # -- internal helpers ----------------------------------------------------
    def _check_usable(self):
        if self._closed:
            raise NUSClosedError()
        if not self._started:
            raise NUSNotStartedError()

    def _require_connection(self):
        if self._conn_handle is None:
            raise NUSNotConnectedError()
        return self._conn_handle

    def _check_notify_supported(self):
        try:
            possible = self._ble_can_notify()
        except Exception:  # noqa: BLE001 - a failed probe must not block TX
            return
        if possible is False:
            raise NUSNotifyNotSubscribedError()

    async def _wait_tick(self, remaining_ms=None):
        """Yield until something changes or the remaining time is used up.

        Waiting never touches the flag directly: a single dispatcher task owns
        the only ``ThreadSafeFlag`` waiter (MicroPython allows exactly one), so
        public methods poll the observable state and sleep in between.  A
        completions is therefore noticed within at most one tick (~20 ms).
        """
        slice_ms = _POLL_INTERVAL_MS
        if remaining_ms is not None and remaining_ms < slice_ms:
            slice_ms = remaining_ms
        if slice_ms <= 0:
            return
        await _sleep_ms(slice_ms)

    async def _wait_for_data(self, timeout=None):
        """Wait until at least one byte is buffered."""
        deadline = _next_deadline(timeout)
        while not self.any():
            if self._closed or not self.is_connected():
                return False
            remaining = _remaining_ms(deadline)
            if remaining is not None and remaining <= 0:
                return False
            await self._wait_tick(remaining)
        return True

    def __repr__(self):
        return "<NUSServer name=%r backend=%s state=%s connected=%s rx=%d>" % (
            self.name,
            self.BACKEND_NAME,
            self._state,
            self.is_connected(),
            self.any(),
        )

    # -- backend primitives (implemented by subclasses) ----------------------
    async def _ble_start(self, name):  # pragma: no cover - abstract
        raise NotImplementedError

    async def _ble_stop(self):  # pragma: no cover - abstract
        raise NotImplementedError

    async def _ble_notify(self, conn_handle, chunk):  # pragma: no cover - abstract
        raise NotImplementedError

    def _ble_connected(self):  # pragma: no cover - abstract
        raise NotImplementedError

    def _ble_can_notify(self):  # pragma: no cover - abstract
        return None
