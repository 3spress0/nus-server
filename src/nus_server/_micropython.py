"""MicroPython backend: Nordic UART Service on ``bluetooth.BLE``.

This module is imported **only** on MicroPython; it must never be imported on
CPython (it depends on the ``bluetooth`` and ``micropython`` built-in modules
that only exist in MicroPython firmware).

It is the only backend that touches interrupt context, so it follows
MicroPython's rules for IRQ handlers strictly:

* the IRQ handler does exactly two things: read the characteristic value
  (which the stack already hands over as a copy) and append it to the core's
  bounded event queue, then call ``asyncio.ThreadSafeFlag.set()`` -- the single
  asyncio primitive allowed outside the event loop ("other threads, IRQs or
  scheduler callbacks").  ``asyncio.Event.set()``, task creation, buffer growth
  and any work on the shared receive buffer are forbidden there and never
  happen;
* everything else -- appending to the receive buffer, framing, waiting,
  chunking, printing -- runs in the dispatcher task, in the normal asyncio
  context;
* the handler never raises: stack errors are stored in ``NUSServer.last_error``
  instead of escaping the interrupt;
* a second central that connects is explicitly refused (one client at a time);
* the negotiated ATT MTU is forwarded to the core, which sizes notifications
  accordingly;
* advertising is restarted on disconnect so a central can reconnect without
  restarting the device or the program.

Firmware support
----------------
The ``bluetooth`` module and BLE peripheral role were added for the Pico W in
MicroPython **v1.21.0** (NimBLE on the CYW43439).  v1.21 also introduced the
``bluetooth``/``asyncio`` names used here (the older ``ubluetooth`` name is
deliberately *not* used).  v1.29.0 is the reference firmware this backend is
developed and tested against; v1.22+ should behave identically.
"""

import asyncio

from ._common import ATT_HEADER_BYTES, DEFAULT_ATT_MTU, build_advertising_data
from ._core import _EVENT_CONNECT, _EVENT_DISCONNECT, _sleep_ms
from ._core import NUSServer as _CoreNUSServer
from ._errors import NUSBackendUnavailableError, NUSNotConnectedError

# ``bluetooth`` exists only on ports whose firmware was built with BLE support.
# Importing it lazily keeps ``from nus_server import NUSServer`` working even on
# a board without BLE -- the error then appears when start() is called, with an
# explanation instead of a bare ImportError.
try:
    import bluetooth

    from micropython import const
except ImportError as _import_error:  # pragma: no cover - needs such a board
    bluetooth = None
    _BLUETOOTH_IMPORT_ERROR = _import_error

    def const(value):
        return value

else:
    _BLUETOOTH_IMPORT_ERROR = None  # type: ignore[assignment]

# --- Event ids (they are not exported by the firmware to save space) ----------
_IRQ_CENTRAL_CONNECT = const(1)
_IRQ_CENTRAL_DISCONNECT = const(2)
_IRQ_GATTS_WRITE = const(3)
_IRQ_MTU_EXCHANGED = const(21)

# --- Characteristic flags ----------------------------------------------------
_FLAG_WRITE_NO_RESPONSE = const(0x0004)
_FLAG_WRITE = const(0x0008)
_FLAG_NOTIFY = const(0x0010)

# --- GATT definitions --------------------------------------------------------
# Built once at import time when the firmware has BLE support; ``None`` makes
# start() fail with a readable message on firmware that does not.
if bluetooth is not None:

    def _nus_service():
        service_uuid = bluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
        tx = (
            bluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E"),
            _FLAG_NOTIFY,
        )
        rx = (
            bluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E"),
            _FLAG_WRITE | _FLAG_WRITE_NO_RESPONSE,
        )
        return (service_uuid, (tx, rx))

    _NUS_SERVICE = _nus_service()
else:  # pragma: no cover - only on firmware without BLE
    _NUS_SERVICE = None

#: Advertising interval in microseconds (500 ms -- the value used by the
#: official MicroPython UART example; a compromise between latency and power).
_ADV_INTERVAL_US = const(500000)


class NUSServer(_CoreNUSServer):
    """NUS peripheral for MicroPython boards with ``bluetooth.BLE`` support."""

    BACKEND_NAME = "micropython"

    def __init__(self, *args, **kwargs):
        _CoreNUSServer.__init__(self, *args, **kwargs)
        self._ble = None
        self._tx_handle = None
        self._rx_handle = None
        self._advertising = False
        self._closing = False
        self._rx_char_buffer = 0
        #: ATT MTU reported by the stack for the current connection.
        self.negotiated_mtu = DEFAULT_ATT_MTU
        #: Connections refused because another central was already active.
        self.refused_connections = 0

    # -- backend primitives -------------------------------------------------
    async def _ble_start(self, name):
        if _BLUETOOTH_IMPORT_ERROR is not None or getattr(bluetooth, "BLE", None) is None:
            raise NUSBackendUnavailableError(
                "this firmware has no bluetooth.BLE support (%s). The Pico W / "
                "Pico WH need MicroPython v1.21.0 or newer; a plain Pico (no "
                "'W') has no radio at all. See the README."
                % (_BLUETOOTH_IMPORT_ERROR or "no BLE radio",)
            )
        if self._ble is not None:
            return
        self._closing = False
        self._ble = bluetooth.BLE()
        self._ble.active(True)
        self._ble.irq(self._irq)

        # Registering services replaces any previous table, so this is also
        # safe after a stop/start cycle on a reused BLE object.
        ((tx_handle, rx_handle),) = self._ble.gatts_register_services((_NUS_SERVICE,))
        self._tx_handle = tx_handle
        self._rx_handle = rx_handle

        # Make the RX characteristic accept more than 20 bytes per write and
        # append mode so nothing is lost between two IRQ events.
        buffer_size = self.rx_buffer_size
        if buffer_size > 512:
            buffer_size = 512
        if buffer_size < 64:
            buffer_size = 64
        self._rx_char_buffer = buffer_size
        try:
            self._ble.gatts_set_buffer(self._rx_handle, buffer_size, True)
        except Exception as exc:  # noqa: BLE001 - not fatal, just smaller writes
            self._last_error = exc

        # Larger event ring buffer: bursty writes then survive long tasks.
        try:
            self._ble.config(rxbuf=max(256, buffer_size))
        except Exception:  # noqa: BLE001 - tuning only
            pass

        # GAP device name (service 0x1800, characteristic 0x2A00) and a short
        # MTU for the *central* role only; as a peripheral we advertise.
        try:
            self._ble.config(gap_name=name)
        except Exception:  # noqa: BLE001 - cosmetic only
            pass

        self._advertise()
        self._mtu_payload = self.max_payload  # default ATT MTU until negotiated

    @property
    def max_payload(self):
        """Largest notification payload the current connection allows.

        Never bigger than ``max_tx_chunk``: the ATT MTU can only lower it.
        """
        payload = self.negotiated_mtu - ATT_HEADER_BYTES
        if payload > self.max_tx_chunk:
            return self.max_tx_chunk
        if payload < 1:
            return 1
        return payload

    async def _ble_stop(self):
        ble = self._ble
        if ble is None:
            return
        self._closing = True
        try:
            if self._advertising:
                ble.gap_advertise(None)
                self._advertising = False
        except Exception as exc:  # noqa: BLE001
            self._last_error = exc
        conn_handle = self._conn_handle
        if conn_handle is not None:
            try:
                ble.gap_disconnect(conn_handle)
            except Exception as exc:  # noqa: BLE001 - already gone
                self._last_error = exc
        # Give the stack a moment to finish the disconnect before the radio
        # is switched off; this keeps the next start() clean.
        await _sleep_ms(10)
        try:
            ble.active(False)
        except Exception as exc:  # noqa: BLE001
            self._last_error = exc
        self._ble = None
        self._tx_handle = None
        self._rx_handle = None
        self._advertising = False
        self._conn_handle = None

    async def _ble_notify(self, conn_handle, chunk):
        ble = self._ble
        if ble is None or self._tx_handle is None:
            raise NUSNotConnectedError("BLE stack is not active")
        try:
            ble.gatts_notify(conn_handle, self._tx_handle, chunk)
        except OSError as exc:
            # The central disconnected between two notifications.  Treat every
            # OSError here as a lost link: the core turns it into a clear
            # NUSNotConnectedError, and start() keeps advertising either way.
            raise NUSNotConnectedError("notification failed: %s" % (exc,)) from exc
        # Yield so that the IRQ handler and other tasks can run while sending a
        # long message; keeps RX responsive on a single-core device.
        await asyncio.sleep_ms(0)

    def _ble_connected(self):
        # MicroPython exposes connection state only through IRQ events, which
        # are already tracked by the core.
        return False

    def _ble_can_notify(self):
        # The CCCD subscription state of the central is not observable through
        # the low-level bluetooth module.  Unknown -> do not block TX.
        return None

    # -- advertising --------------------------------------------------------
    def _advertise(self):
        """(Re)start connectable advertising with name + NUS service UUID."""
        ble = self._ble
        if ble is None or self._closing:
            return
        adv_data, resp_data = build_advertising_data(self.name)
        try:
            ble.gap_advertise(
                _ADV_INTERVAL_US,
                adv_data=adv_data,
                resp_data=resp_data,
                connectable=True,
            )
        except TypeError:
            # Firmware without the resp_data/connectable keyword arguments.
            ble.gap_advertise(_ADV_INTERVAL_US, adv_data=adv_data)
        self._advertising = True

    # -- interrupt handler --------------------------------------------------
    def _irq(self, event, data):
        """Bluetooth stack callback -- interrupt context.

        Allowed here: reading the characteristic, appending to the preallocated
        staging buffer, ``ThreadSafeFlag.set()``.  Nothing else.  Exceptions are
        recorded, never raised into the interrupt.
        """
        try:
            if event == _IRQ_CENTRAL_CONNECT:
                self._irq_connect(data[0])
            elif event == _IRQ_CENTRAL_DISCONNECT:
                self._on_disconnect(data[0])
                # Advertise again so a new central can connect immediately.
                self._advertise()
            elif event == _IRQ_GATTS_WRITE:
                if data[1] == self._rx_handle:
                    # gatts_read() already returns a copy; queueing it is all
                    # the handler does.  The shared receive buffer is only
                    # touched later, by the dispatcher task.
                    self._on_rx(self._ble.gatts_read(self._rx_handle))
            elif event == _IRQ_MTU_EXCHANGED:
                mtu = data[1]
                if mtu:
                    self.negotiated_mtu = mtu
                    self._on_mtu(self.max_payload)
        except Exception as exc:  # noqa: BLE001 - never raise from an IRQ
            self._last_error = exc

    # -- connection guard ---------------------------------------------------
    def _irq_connect(self, conn_handle):
        """Accept the first central; refuse any further one (one at a time)."""
        if self._central_claimed():
            self.refused_connections += 1
            try:
                self._ble.gap_disconnect(conn_handle)
            except Exception:  # noqa: BLE001 - the stack may be done with it
                pass
            self._on_extra_connection(conn_handle)
            return
        self.negotiated_mtu = DEFAULT_ATT_MTU
        self._on_mtu(self.max_payload)
        self._on_connect(conn_handle)

    def _central_claimed(self):
        """True when a central is connected, queued or already applied."""
        for kind, _value in self._events:
            if kind == _EVENT_CONNECT:
                return True
            if kind == _EVENT_DISCONNECT:
                return False
        return self._conn_handle is not None
