"""Structural tests for the desktop backends using fake Bless / WinRT modules.

These cannot replace an interoperability test on real hardware, but they do
execute every backend code path -- service registration, event handlers,
notification sending, subscription tracking, shutdown -- against doubles that
reproduce the vendor API signatures that were inspected when this backend was
written.  A wrong attribute name, a forgotten ``await`` or a swapped argument
order fails here instead of on a user's laptop.
"""

import asyncio
import sys
import types

import pytest

from nus_server import (
    NUSError,
    NUSNotConnectedError,
    NUSNotifyNotSubscribedError,
)

SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


# ------------------------------------------------------------------------------
# Fake Bless
# ------------------------------------------------------------------------------
class _Flags:
    """Stand-in for the IntFlag enums Bless exposes."""

    write = 0x08
    write_without_response = 0x04
    notify = 0x10
    readable = 0x02
    writeable = 0x01


class FakeBlessCharacteristic:
    def __init__(self, uuid_text, properties, permissions, value):
        self.uuid = uuid_text
        self.properties = properties
        self.permissions = permissions
        self.value = value
        self.notifications = 0

    def __repr__(self):
        return "FakeBlessCharacteristic(%s)" % (self.uuid,)


class FakeBlessApp:
    def __init__(self):
        self.subscribed_characteristics = []


class FakeBlessServer:
    def __init__(self, name, loop=None):
        self.name = name
        self.loop = loop
        self.services = {}
        self.app = FakeBlessApp()
        self.read_request_func = None
        self.write_request_func = None
        self.started = False
        self.stopped = False
        self.updates = []
        self.start_result = True

        async def _setup():
            return loop

        self.setup_task = _setup()

    async def add_gatt(self, tree):
        for service_uuid, characteristics in tree.items():
            service = {"characteristics": {}}
            for char_uuid, info in characteristics.items():
                char = FakeBlessCharacteristic(
                    char_uuid, info["Properties"], info["Permissions"], info["Value"]
                )
                service["characteristics"][char_uuid] = char
            self.services[service_uuid] = service

    async def start(self):
        self.started = True
        return self.start_result

    async def stop(self):
        self.stopped = True
        return True

    async def is_connected(self):
        return len(self.app.subscribed_characteristics) > 0

    def get_characteristic(self, uuid_text):
        for service in self.services.values():
            if uuid_text in service["characteristics"]:
                return service["characteristics"][uuid_text]
        return None

    def update_value(self, service_uuid, char_uuid):
        self.updates.append((service_uuid, char_uuid))
        return True

    def subscribe(self):
        characteristic = self.get_characteristic(TX)
        self.app.subscribed_characteristics.append(characteristic)

    def unsubscribe(self):
        self.app.subscribed_characteristics.clear()


@pytest.fixture
def bless_module(monkeypatch):
    fake = types.ModuleType("bless")
    fake.BlessServer = FakeBlessServer
    fake.GATTCharacteristicProperties = _Flags
    fake.GATTAttributePermissions = _Flags
    fake.CREATED_SERVERS = []
    original = FakeBlessServer.__init__

    def recording_init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        fake.CREATED_SERVERS.append(self)

    FakeBlessServer.__init__ = recording_init
    monkeypatch.setitem(sys.modules, "bless", fake)
    yield fake
    FakeBlessServer.__init__ = original


@pytest.fixture
def bless_server(bless_module):
    from nus_server import _desktop_bless

    return _desktop_bless.NUSServer(name="bless test")


class TestBlessBackend:
    async def test_start_registers_the_nus_service(self, bless_server, bless_module):
        await bless_server.start()
        server = bless_module.CREATED_SERVERS[-1]
        assert server.started is True
        rx = server.get_characteristic(RX)
        tx = server.get_characteristic(TX)
        assert rx.properties == (_Flags.write | _Flags.write_without_response)
        assert tx.properties == _Flags.notify
        assert bless_server.state == "ADVERTISING"
        assert bless_server.is_connected() is False
        await bless_server.close()

    async def test_write_requires_a_subscriber(self, bless_server, bless_module):
        await bless_server.start()
        server = bless_module.CREATED_SERVERS[-1]
        with pytest.raises(NUSNotConnectedError):
            await bless_server.write(b"hello")
        server.subscribe()
        await asyncio.sleep(0.25)  # let the polling task notice the subscriber
        assert bless_server.is_connected() is True
        assert await bless_server.write(b"hello") == 5
        assert server.updates
        await bless_server.close()

    async def test_notify_without_subscription_is_detected(
        self, bless_server, bless_module
    ):
        await bless_server.start()
        bless_server._on_connect(0)  # a write arrived, so we believe we are connected
        bless_server._flush_events()
        with pytest.raises(NUSNotifyNotSubscribedError):
            await bless_server.write(b"x")
        await bless_server.close()

    async def test_chunks_respect_max_tx_chunk(self, bless_module):
        from nus_server import _desktop_bless

        server = _desktop_bless.NUSServer(name="chunky", max_tx_chunk=4)
        await server.start()
        transport = bless_module.CREATED_SERVERS[-1]
        transport.subscribe()
        await asyncio.sleep(0.25)
        await server.write(b"0123456789")
        characteristic = transport.get_characteristic(TX)
        assert len(transport.updates) == 3
        assert characteristic.value == bytearray(b"89")  # last chunk
        assert len(characteristic.value) <= 4
        await server.close()

    async def test_incoming_write_is_buffered_and_framed(
        self, bless_server, bless_module
    ):
        await bless_server.start()
        transport = bless_module.CREATED_SERVERS[-1]
        rx = transport.get_characteristic(RX)
        for piece in (b"tempera", b"ture=21\n"):
            transport.write_request_func(rx, bytearray(piece))
        bless_server._flush_events()
        assert bless_server.is_connected() is True
        assert await bless_server.readline() == b"temperature=21\n"

    async def test_writes_to_other_characteristics_are_ignored(
        self, bless_server, bless_module
    ):
        await bless_server.start()
        transport = bless_module.CREATED_SERVERS[-1]
        tx = transport.get_characteristic(TX)
        transport.write_request_func(tx, bytearray(b"nope"))
        assert bless_server.any() == 0

    async def test_close_stops_the_server(self, bless_server, bless_module):
        await bless_server.start()
        transport = bless_module.CREATED_SERVERS[-1]
        await bless_server.close()
        assert transport.stopped is True
        assert bless_server.state == "CLOSED"

    async def test_missing_bless_package_is_reported(self, monkeypatch):
        from nus_server import NUSBackendUnavailableError, _desktop_bless

        monkeypatch.setitem(sys.modules, "bless", None)
        server = _desktop_bless.NUSServer()
        with pytest.raises(NUSBackendUnavailableError) as info:
            await server.start()
        assert "bless" in str(info.value)


# ------------------------------------------------------------------------------
# Fake WinRT
# ------------------------------------------------------------------------------
class _Enum:
    def __init__(self, **members):
        self.__dict__.update(members)


class FakeWriter:
    def __init__(self):
        self.data = bytearray()

    def write_bytes(self, value):
        self.data.extend(bytes(value))

    def detach_buffer(self):
        return bytes(self.data)


class FakeReader:
    def __init__(self, buffer):
        self.buffer = bytes(buffer)
        self.offset = 0

    @classmethod
    def from_buffer(cls, buffer):
        return cls(buffer)

    @property
    def unconsumed_buffer_length(self):
        return len(self.buffer) - self.offset

    def read_bytes(self, target):
        chunk = self.buffer[self.offset : self.offset + len(target)]
        target[: len(chunk)] = chunk
        self.offset += len(chunk)


class FakeLocalCharacteristic:
    def __init__(self, uuid_text, parameters):
        self.uuid = uuid_text
        self.parameters = parameters
        self.subscribed_clients = []
        self.sent = []
        self._write_handler = None
        self._clients_handler = None

    def add_write_requested(self, handler):
        self._write_handler = handler

    def add_subscribed_clients_changed(self, handler):
        self._clients_handler = handler

    async def notify_value_async(self, buffer):
        self.sent.append(bytes(buffer))
        return ()


class FakeLocalService:
    def __init__(self):
        self.characteristics = {}

    async def create_characteristic_async(self, uuid_value, parameters):
        characteristic = FakeLocalCharacteristic(str(uuid_value), parameters)
        self.characteristics[str(uuid_value)] = characteristic
        return _Enum(error=0, characteristic=characteristic)


class FakeServiceProvider:
    def __init__(self, uuid_value):
        self.uuid = str(uuid_value)
        self.service = FakeLocalService()
        self.advertising = None
        self.stopped = 0

    def start_advertising_with_parameters(self, parameters):
        self.advertising = parameters

    def stop_advertising(self):
        self.stopped += 1

    @classmethod
    async def create_async(cls, uuid_value):
        return _Enum(error=0, service_provider=cls(uuid_value))


class FakeWriteRequest:
    def __init__(self, data):
        self.value = bytes(data)
        self.responded = False

    def respond(self):
        self.responded = True


class FakeDeferral:
    def __init__(self):
        self.completed = False

    def complete(self):
        self.completed = True


class FakeWriteArgs:
    def __init__(self, data):
        self.deferral = FakeDeferral()
        self.request = FakeWriteRequest(data)

    def get_deferral(self):
        return self.deferral

    async def get_request_async(self):
        return self.request


@pytest.fixture
def winrt_modules(monkeypatch):
    import uuid as uuid_module

    bluetooth = types.ModuleType("winrt.windows.devices.bluetooth")
    bluetooth.BluetoothError = _Enum(SUCCESS=0, OTHER=1)
    gatt = types.ModuleType("winrt.windows.devices.bluetooth.genericattributeprofile")
    gatt.GattCharacteristicProperties = _Enum(
        WRITE=0x08, WRITE_WITHOUT_RESPONSE=0x04, NOTIFY=0x10, READ=0x02
    )
    gatt.GattCommunicationStatus = _Enum(SUCCESS=0, UNREACHABLE=1)
    gatt.GattProtectionLevel = _Enum(PLAIN=0)
    gatt.GattServiceProvider = FakeServiceProvider
    gatt.GattServiceProviderAdvertisingParameters = lambda: _Enum(
        is_discoverable=False, is_connectable=False
    )
    gatt.GattLocalCharacteristicParameters = lambda: _Enum(
        characteristic_properties=0,
        write_protection_level=None,
        read_protection_level=None,
        user_description="",
        static_value=None,
    )
    streams = types.ModuleType("winrt.windows.storage.streams")
    streams.DataWriter = FakeWriter
    streams.DataReader = FakeReader
    foundation = types.ModuleType("winrt.windows.foundation")

    packages = {
        "winrt": types.ModuleType("winrt"),
        "winrt.windows": types.ModuleType("winrt.windows"),
        "winrt.windows.devices": types.ModuleType("winrt.windows.devices"),
        "winrt.windows.devices.bluetooth": bluetooth,
        "winrt.windows.devices.bluetooth.genericattributeprofile": gatt,
        "winrt.windows.storage": types.ModuleType("winrt.windows.storage"),
        "winrt.windows.storage.streams": streams,
        "winrt.windows.foundation": foundation,
    }
    for name, module in packages.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(gatt, "uuid_module", uuid_module, raising=False)
    yield packages


@pytest.fixture
def winrt_server(winrt_modules):
    """Default name: the name warning has its own tests above."""
    from nus_server import _desktop_windows

    return _desktop_windows.NUSServer()


class TestWinRTBackend:
    """Review finding: the ignored name must be visible, not a README note."""

    def test_the_default_name_is_accepted_silently(self, winrt_modules):
        from nus_server import _desktop_windows

        server = _desktop_windows.NUSServer()
        assert server.name == "MicroPython NUS"
        assert server.name_warning is None
        assert server.advertised_name is None

    def test_a_custom_name_reports_a_warning_and_still_starts(self, winrt_modules):
        import warnings

        from nus_server import _desktop_windows

        server = _desktop_windows.NUSServer(name="bench unit")

        async def scenario():
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                await server.start()
            assert server.state in ("ADVERTISING", "CONNECTED")
            await server.close()
            return [str(w.message) for w in caught]

        messages = asyncio.run(scenario())
        assert any("bench unit" in m and "advertised name" in m for m in messages)

    def test_a_custom_name_warns_only_once(self, winrt_modules):
        import warnings

        from nus_server import _desktop_windows

        server = _desktop_windows.NUSServer(name="bench unit")

        async def scenario():
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                await server.start()
                await server.start()  # idempotent, must not warn twice
                await server.close()
            return [str(w.message) for w in caught]

        messages = asyncio.run(scenario())
        assert len([m for m in messages if "advertised name" in m]) == 1

    async def _start(self, server):
        await server.start()
        return server._provider

    async def test_start_creates_characteristics_and_advertises(self, winrt_server):
        provider = await self._start(winrt_server)
        assert provider.uuid == SERVICE
        assert provider.advertising.is_discoverable is True
        assert provider.advertising.is_connectable is True
        rx = provider.service.characteristics[RX]
        tx = provider.service.characteristics[TX]
        assert rx.parameters.characteristic_properties & 0x08  # write
        assert rx.parameters.characteristic_properties & 0x04  # write without response
        assert tx.parameters.characteristic_properties == 0x10  # notify only
        assert winrt_server.state == "ADVERTISING"
        await winrt_server.close()

    async def test_write_request_is_read_answered_and_buffered(self, winrt_server):
        provider = await self._start(winrt_server)
        rx = provider.service.characteristics[RX]
        args = FakeWriteArgs(b"hello\n")
        rx._write_handler(None, args)  # called on a foreign thread in reality
        await asyncio.sleep(0.05)
        assert args.request.responded is True
        assert args.deferral.completed is True
        assert winrt_server.is_connected() is True
        assert await winrt_server.readline() == b"hello\n"
        await winrt_server.close()

    async def test_subscription_tracking_and_ordered_notifications(self, winrt_server):
        provider = await self._start(winrt_server)
        tx = provider.service.characteristics[TX]
        with pytest.raises(NUSNotConnectedError):
            await winrt_server.write(b"x")

        tx.subscribed_clients.append(object())
        tx._clients_handler(None, None)
        await asyncio.sleep(0.05)
        assert winrt_server.is_connected() is True

        winrt_server.max_tx_chunk = 4
        assert await winrt_server.write(b"0123456789") == 10
        assert tx.sent == [b"0123", b"4567", b"89"]

        tx.subscribed_clients.clear()
        tx._clients_handler(None, None)
        await asyncio.sleep(0.05)
        assert winrt_server.is_connected() is False
        await winrt_server.close()

    async def test_lost_subscription_raises_a_clear_error(self, winrt_server):
        provider = await self._start(winrt_server)
        winrt_server._on_connect(0)
        winrt_server._flush_events()
        tx = provider.service.characteristics[TX]
        tx.subscribed_clients = []
        with pytest.raises(NUSNotifyNotSubscribedError):
            await winrt_server.write(b"x")
        await winrt_server.close()

    async def test_close_stops_advertising(self, winrt_server):
        provider = await self._start(winrt_server)
        await winrt_server.close()
        assert provider.stopped == 1
        assert winrt_server.state == "CLOSED"

    async def test_missing_winrt_packages_are_reported(self, monkeypatch):
        from nus_server import NUSBackendUnavailableError, _desktop_windows

        monkeypatch.setitem(sys.modules, "winrt.windows.storage.streams", None)
        server = _desktop_windows.NUSServer()
        with pytest.raises(NUSBackendUnavailableError) as info:
            await server.start()
        assert "PyWinRT" in str(info.value)

    async def test_notification_errors_are_normalised(self, winrt_server):
        provider = await self._start(winrt_server)
        tx = provider.service.characteristics[TX]
        tx.subscribed_clients.append(object())
        tx._clients_handler(None, None)
        await asyncio.sleep(0.05)

        async def boom(buffer):
            raise OSError("device gone")

        tx.notify_value_async = boom
        with pytest.raises(NUSError):
            await winrt_server.write(b"x")
        await winrt_server.close()
