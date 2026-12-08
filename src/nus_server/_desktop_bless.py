"""Desktop backend for Linux and macOS, built on Bless.

Bless wraps BlueZ (Linux, over D-Bus) and Core Bluetooth (macOS).  Both can act
as a BLE GATT peripheral, but they expose connection state differently:

* Linux/BlueZ: the application knows which characteristics are subscribed, so
  "connected" effectively means "a central subscribed to TX".  We can query
  that synchronously.
* macOS/Core Bluetooth: subscriptions are tracked by the peripheral manager
  delegate; we poll ``server.is_connected()`` every 200 ms instead.

Because of those differences the state is *polled* as well as derived from the
write/subscribe callbacks, and :meth:`is_connected` never blocks.
"""

import asyncio
import sys

from ._common import NUS_RX_UUID, NUS_SERVICE_UUID, NUS_TX_UUID, same_uuid
from ._core import NUSServer as _CoreNUSServer
from ._errors import (
    NUSBackendUnavailableError,
    NUSError,
    NUSNotConnectedError,
    NUSNotifyNotSubscribedError,
)

# Bless identifies characteristics by their canonical (lower case) UUID text.
_SVC_KEY = NUS_SERVICE_UUID
_RX_KEY = NUS_RX_UUID
_TX_KEY = NUS_TX_UUID

#: How often the connection state is re-checked when the OS does not push it.
_POLL_INTERVAL_S = 0.2


class NUSServer(_CoreNUSServer):
    """NUS peripheral implemented with Bless (BlueZ / Core Bluetooth)."""

    BACKEND_NAME = "bless"

    def __init__(self, *args, **kwargs):
        _CoreNUSServer.__init__(self, *args, **kwargs)
        self._server = None
        self._tx_char = None
        self._poll_task = None
        self._stopping = False

    # -- backend primitives -------------------------------------------------
    async def _ble_start(self, name):
        try:
            from bless import (
                BlessServer,
                GATTAttributePermissions,
                GATTCharacteristicProperties,
            )
        except Exception as exc:  # noqa: BLE001 - optional dependency
            raise NUSBackendUnavailableError(
                "the Bless backend needs the 'bless' package: "
                "pip install micropython-nus-server[linux] "
                "(or [macos]); original error: %s" % (exc,)
            ) from exc

        self._stopping = False
        loop = asyncio.get_event_loop()
        server = BlessServer(name=name, loop=loop)
        await server.setup_task

        # Bless calls these synchronously from its D-Bus / Core Bluetooth
        # callbacks; they must therefore never block or await.
        server.read_request_func = self._on_read_request
        server.write_request_func = self._on_write_request

        gatt = {
            _SVC_KEY: {
                _RX_KEY: {
                    "Properties": (
                        GATTCharacteristicProperties.write
                        | GATTCharacteristicProperties.write_without_response
                    ),
                    "Permissions": (
                        GATTAttributePermissions.readable
                        | GATTAttributePermissions.writeable
                    ),
                    "Value": None,
                },
                _TX_KEY: {
                    "Properties": GATTCharacteristicProperties.notify,
                    "Permissions": GATTAttributePermissions.readable,
                    "Value": bytearray(),
                },
            }
        }

        try:
            await server.add_gatt(gatt)
            started = await server.start()
        except Exception as exc:  # noqa: BLE001 - BlueZ/CB errors are generic
            try:
                await server.stop()
            except Exception:  # noqa: BLE001 - already down
                pass
            raise NUSError(_start_error_message(exc)) from exc

        if not started:
            try:
                await server.stop()
            except Exception:  # noqa: BLE001
                pass
            raise NUSError(_start_error_message(None))

        self._server = server
        self._tx_char = server.get_characteristic(_TX_KEY)
        self._poll_task = asyncio.create_task(self._poll_connection())

    async def _ble_stop(self):
        self._stopping = True
        task = self._poll_task
        self._poll_task = None
        if task is not None:
            try:
                task.cancel()
            except Exception:  # noqa: BLE001 - already finished
                pass
        server = self._server
        self._server = None
        self._tx_char = None
        if server is not None:
            try:
                await server.stop()
            except Exception as exc:  # noqa: BLE001 - keep closing anyway
                self._last_error = exc
        self._conn_handle = None

    async def _ble_notify(self, conn_handle, chunk):
        server = self._server
        characteristic = self._tx_char
        if server is None or characteristic is None:
            raise NUSNotConnectedError("Bless server is not running")
        if not _has_subscriber(server):
            raise NUSNotifyNotSubscribedError()
        try:
            characteristic.value = bytearray(chunk)
            server.update_value(_SVC_KEY, _TX_KEY)
        except Exception as exc:  # noqa: BLE001 - D-Bus failures
            raise NUSError("Bless notification failed: %s" % (exc,)) from exc
        # Yield to the event loop so D-Bus / Core Bluetooth callbacks run and
        # so long payloads do not starve other tasks.
        await asyncio.sleep(0)

    def _ble_connected(self):
        return _has_subscriber(self._server)

    def _ble_can_notify(self):
        if self._conn_handle is None:
            return False
        server = self._server
        if server is None:
            return False
        subs = _subscriptions(server)
        if subs is None:
            return None  # backend does not expose it -> unknown
        return len(subs) > 0

    # -- Bless callbacks (synchronous!) -------------------------------------
    def _on_read_request(self, characteristic):
        try:
            if characteristic is not None and same_uuid(
                getattr(characteristic, "uuid", None), NUS_TX_UUID
            ):
                return bytearray()
        except Exception:  # noqa: BLE001
            pass
        return bytearray()

    def _on_write_request(self, characteristic, value):
        """Called by Bless for every write on any of our characteristics."""
        try:
            if characteristic is None or value is None:
                return
            if not same_uuid(getattr(characteristic, "uuid", None), NUS_RX_UUID):
                return
            data = bytes(value)
            # A write proves a central is connected and talking to us.
            if self._conn_handle is None:
                self._on_connect(0)
            self._on_rx(data)
        except Exception as exc:  # noqa: BLE001 - never raise into Bless
            self._last_error = exc

    # -- connection tracking ------------------------------------------------
    async def _poll_connection(self):
        """Fallback connection detection for stacks that do not push events."""
        while not self._stopping:
            try:
                await asyncio.sleep(_POLL_INTERVAL_S)
                if self._stopping or self._server is None:
                    continue
                connected = bool(await self._server.is_connected())
                if connected and self._conn_handle is None:
                    self._on_connect(0)
                elif not connected and self._conn_handle is not None:
                    self._on_disconnect(0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - polling must not die
                self._last_error = exc


# ------------------------------------------------------------------------------
# Bless introspection helpers
# ------------------------------------------------------------------------------
def _subscriptions(server):
    """Return the subscribed-characteristics container, or ``None``."""
    if server is None:
        return None
    app = getattr(server, "app", None)
    if app is None:
        return None
    return getattr(app, "subscribed_characteristics", None)


def _has_subscriber(server):
    subs = _subscriptions(server)
    if subs is None:
        return False
    try:
        return len(subs) > 0
    except Exception:  # noqa: BLE001
        return False


def _start_error_message(exc):
    platform = sys.platform
    hint = ""
    if platform.startswith("linux"):
        hint = (
            " Check that BlueZ is running, that the adapter supports LE "
            "advertising (hciconfig / bluetoothctl show) and that your user may "
            "use the system bus (D-Bus policy)."
        )
    elif platform == "darwin":
        hint = (
            " Check that Bluetooth is enabled and that the terminal (or Python) "
            "application is allowed to use Bluetooth in System Settings > "
            "Privacy & Security > Bluetooth."
        )
    detail = "" if exc is None else " (%s)" % (exc,)
    return "could not start the BLE peripheral with Bless%s.%s" % (detail, hint)
