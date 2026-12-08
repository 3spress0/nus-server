"""MicroPython NUS Server -- a Nordic UART Service peripheral for Pico W and PC.

One import, one public API, one NUS protocol implementation, several internal
BLE backends::

    import asyncio
    from nus_server import NUSServer

    async def main():
        nus = NUSServer(name="sensor one")
        await nus.start()
        await nus.wait_for_connection()
        await nus.write("Hello from NUS Server\\n")
        while True:
            if nus.any():
                print(await nus.readline())
            await asyncio.sleep(0.05)   # MicroPython also has sleep_ms()

The same code runs on a Raspberry Pi Pico W / Pico WH (MicroPython) and on
CPython for Windows, Linux and macOS.  The backend is selected automatically.
"""

from ._common import (
    DEFAULT_MAX_RX_BUFFER,
    DEFAULT_MAX_TX_CHUNK,
    DEFAULT_NAME,
    NUS_RX_UUID,
    NUS_SERVICE_UUID,
    NUS_TX_UUID,
    __version__,
)
from ._errors import (
    NUSBackendUnavailableError,
    NUSClosedError,
    NUSError,
    NUSNotConnectedError,
    NUSNotifyNotSubscribedError,
    NUSNotStartedError,
    NUSStateError,
    NUSUnsupportedRuntimeError,
)
from ._runtime import (
    NUSServer,
    backend_name,
    is_micropython,
    platform_label,
    resolve_backend,
)

__all__ = [
    "NUSServer",
    "NUSError",
    "NUSStateError",
    "NUSNotStartedError",
    "NUSNotConnectedError",
    "NUSNotifyNotSubscribedError",
    "NUSClosedError",
    "NUSBackendUnavailableError",
    "NUSUnsupportedRuntimeError",
    "NUS_SERVICE_UUID",
    "NUS_RX_UUID",
    "NUS_TX_UUID",
    "DEFAULT_NAME",
    "DEFAULT_MAX_RX_BUFFER",
    "DEFAULT_MAX_TX_CHUNK",
    "backend_name",
    "is_micropython",
    "platform_label",
    "resolve_backend",
    "__version__",
]
