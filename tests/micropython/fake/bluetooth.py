"""A fake ``bluetooth`` module that mimics MicroPython's low-level BLE API.

Used by ``tests/micropython/test_micropython_backend.py`` so the Pico backend
can be exercised on a desktop MicroPython (unix port) without a radio.

The behaviour follows the official documentation:

* ``gatts_register_services`` returns value handles in definition order;
* remote writes land in a per-characteristic value buffer that
  ``gatts_read`` consumes when the characteristic was registered with
  ``gatts_set_buffer(..., append=True)``;
* events are delivered to the registered IRQ handler *synchronously*, exactly
  like the real stack does from interrupt context -- so a handler that raises
  or blocks shows up as a hard failure in the tests.
"""

FLAG_BROADCAST = 0x0001
FLAG_READ = 0x0002
FLAG_WRITE_NO_RESPONSE = 0x0004
FLAG_WRITE = 0x0008
FLAG_NOTIFY = 0x0010
FLAG_INDICATE = 0x0020

_IRQ_CENTRAL_CONNECT = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE = 3
_IRQ_MTU_EXCHANGED = 21

#: The most recently created BLE instance (the real API is a singleton).
INSTANCE = None

_instance = None


def reset():
    """Drop the singleton so the next ``BLE()`` starts from a clean state."""
    global _instance, INSTANCE
    _instance = None
    INSTANCE = None


class UUID:
    def __init__(self, value):
        self._value = value

    def __eq__(self, other):
        return isinstance(other, UUID) and self._value == other._value

    def __repr__(self):
        return "UUID(%r)" % (self._value,)


class BLE:
    def __new__(cls):
        global _instance
        if _instance is None:
            _instance = object.__new__(cls)
        return _instance

    def __init__(self):
        if getattr(self, "_ready", False):
            return
        self._ready = True
        global INSTANCE
        INSTANCE = self
        self.active_state = False
        self._irq = None
        self._services = None
        self._handles = {}
        self._buffers = {}
        self._values = {}
        self.config_values = {}
        self.advertising = None
        self.adv_data = None
        self.resp_data = None
        self.advertise_calls = 0
        self.notifications = []
        self.disconnects = []
        self.raise_on_notify = None

    # -- configuration ------------------------------------------------------
    def active(self, value=None):
        if value is not None:
            self.active_state = bool(value)
        return self.active_state

    def config(self, *args, **kwargs):
        if args:
            return self.config_values.get(args[0])
        for key in kwargs:
            self.config_values[key] = kwargs[key]
        return None

    def irq(self, handler):
        self._irq = handler

    # -- GATT server --------------------------------------------------------
    def gatts_register_services(self, services):
        self._services = services
        result = []
        handle = 1
        for _uuid, characteristics in services:
            handles = []
            for char_uuid, _flags in characteristics:
                handles.append(handle)
                self._handles[handle] = char_uuid
                self._buffers[handle] = bytearray()
                self._values[handle] = bytearray()
                handle += 1
            result.append(tuple(handles))
        return tuple(result)

    def gatts_set_buffer(self, value_handle, length, append=False):
        self._buffers[value_handle] = bytearray()
        self._buffer_limits = getattr(self, "_buffer_limits", {})
        self._buffer_limits[value_handle] = (length, append)
        return None

    def gatts_read(self, value_handle):
        limit = getattr(self, "_buffer_limits", {}).get(value_handle, (20, False))
        if limit[1]:
            data = bytes(self._buffers[value_handle])
            self._buffers[value_handle] = bytearray()
            return data
        return bytes(self._values.get(value_handle, b""))

    def gatts_write(self, value_handle, data, send_update=False):
        self._values[value_handle] = bytearray(data)

    def gatts_notify(self, conn_handle, value_handle, data=None):
        if self.raise_on_notify is not None:
            raise self.raise_on_notify
        if data is None:
            data = self._values.get(value_handle, b"")
        self.notifications.append((conn_handle, value_handle, bytes(data)))

    # -- advertising / GAP --------------------------------------------------
    def gap_advertise(self, interval_us, adv_data=None, *, resp_data=None, connectable=True):
        self.advertising = interval_us is not None
        if interval_us is None:
            return
        self.advertise_calls += 1
        if adv_data is not None:
            self.adv_data = bytes(adv_data)
        if resp_data is not None:
            self.resp_data = bytes(resp_data)

    def gap_disconnect(self, conn_handle):
        self.disconnects.append(conn_handle)
        return True

    # -- simulation helpers (not part of the real API) ----------------------
    def sim_connect(self, conn_handle=1):
        self._irq(_IRQ_CENTRAL_CONNECT, (conn_handle, 0, b"\x01\x02\x03\x04\x05\x06"))

    def sim_disconnect(self, conn_handle=1):
        self._irq(_IRQ_CENTRAL_DISCONNECT, (conn_handle, 0, b"\x01\x02\x03\x04\x05\x06"))

    def sim_write(self, data, value_handle=None):
        if value_handle is None:
            value_handle = self.rx_handle()
        self._buffers[value_handle].extend(data)
        self._irq(_IRQ_GATTS_WRITE, (1, value_handle))

    def sim_mtu(self, mtu, conn_handle=1):
        self._irq(_IRQ_MTU_EXCHANGED, (conn_handle, mtu))

    def handles_for(self, uuid_text):
        """Handle registered for the characteristic whose UUID ends with it."""
        for handle, registered in self._handles.items():
            if getattr(registered, "_value", "").lower().find(uuid_text) >= 0:
                return handle
        raise KeyError(uuid_text)

    def rx_handle(self):
        return self.handles_for("6e400002")

    def tx_handle(self):
        return self.handles_for("6e400003")
