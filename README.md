# nus-server

BLE Nordic UART Service (NUS) server for MicroPython and CPython.

Turn a Raspberry Pi Pico W / Pico WH or a desktop into a BLE serial peripheral that any NUS central can connect to, with one package, one import and one public API. Application code reads and writes a byte stream; the BLE backend is selected automatically at runtime.

```python
from nus_server import NUSServer
```

## Installation

The distribution is `micropython-nus-server`, the import is `nus_server` and the command is `nus-server`.

### Desktop

The BLE backend is an optional extra, so install the one for your OS:

```bash
pip install "micropython-nus-server[linux]"    # Linux, BlueZ >= 5.50
pip install "micropython-nus-server[macos]"    # macOS
pip install "micropython-nus-server[windows]"  # Windows 10/11
```

`[desktop]` selects the right backend for the current OS and is safe to use on any platform.

### Raspberry Pi Pico W

With the Pico connected over USB:

```bash
pip install micropython-nus-server
nus-server install --port COM3
```

`install` copies the package to `/lib` and verifies every file. Use `nus-server status --port COM3` to inspect the installation, or `nus-server uninstall --port COM3` to remove it.

Alternatively, install straight from the repository with MIP:

```bash
mpremote connect COM3 mip install github:3spress0/nus-server
```

Or from the Pico REPL, if it has network access:

```python
import mip
mip.install("github:3spress0/nus-server")
```

### From source

```bash
git clone https://github.com/3spress0/nus-server.git
cd nus-server
pip install -e ".[dev]"
```

## Quick start

```python
import asyncio
from nus_server import NUSServer


async def main():
    nus = NUSServer(name="sensor one")

    await nus.start()
    print("advertising as 'sensor one'")

    await nus.wait_for_connection()
    await nus.write("Hello from NUS Server\n")

    while True:
        if nus.any():
            print("RX:", await nus.readline())
        await asyncio.sleep_ms(50)           # CPython: await asyncio.sleep(0.05)


asyncio.run(main())
```

Connect from any NUS central, for example [`nus-client`](https://pypi.org/project/nus-client/):

```bash
pip install nus-client
nus-client --scan
nus-client --name "sensor one"
```

### Echo server

```bash
mpremote connect COM3 run examples/echo_server.py   # Pico W
python examples/echo_server.py                      # desktop
```

Then, from another terminal:

```bash
nus-client --name echo
```

Type a line; `echo: <line>` comes back. The same file runs on both runtimes.

## CLI reference

```
usage: nus-server [-h] [--version] {install,uninstall,status,mip,version} ...

Install the MicroPython Nordic UART Service server onto a Raspberry Pi Pico W
/ WH, and inspect the installation.

positional arguments:
  {install,uninstall,status,mip,version}
    install             copy the MicroPython files to a device
    uninstall           remove the files from a device
    status              show the installation state
    mip                 print the equivalent MIP install command
    version             print version information

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
```

| Option | Commands | Meaning |
|---|---|---|
| `-p, --port PORT` | all | serial port (default: auto-detect) |
| `-t, --target DIR` | `install`, `uninstall`, `status` | device directory (default: `/lib`) |
| `--no-verify` | `install` | skip the read-back checksum verification |
| `-y, --yes` | `uninstall` | do not ask before removing |

```bash
nus-server status --port COM3     # files present, firmware version
nus-server uninstall --port COM3  # removes only the files it installed
nus-server mip                    # prints the MIP command instead
nus-server version                # package, runtime and active backend
```

## API reference

### `NUSServer(name="MicroPython NUS", max_rx_buffer=4096, max_tx_chunk=20, tx_delay_ms=0, debug=False)`

| Argument | Meaning |
|---|---|
| `name` | Advertised BLE name (≤ 248 UTF-8 bytes). |
| `max_rx_buffer` | Maximum buffered receive bytes. When full, the oldest bytes are dropped and counted in `dropped_bytes`. |
| `max_tx_chunk` | Upper bound for a notification payload. `write()` uses `min(max_tx_chunk, MTU - 3)`, so raising it is safe. **20** fits the default 23-byte ATT MTU. |
| `tx_delay_ms` | Optional pause between notifications. `0` sends them back to back; a few ms help some OS stacks with bursts. |
| `debug` | Reserved for backend diagnostics (currently unused). |

### Lifecycle

| Member | Behaviour |
|---|---|
| `await start()` | Activates BLE, registers the NUS service and starts advertising. Idempotent; returns `self`. |
| `await close()` | Stops advertising, disconnects the central and releases the radio. Safe to call twice and before `start()`. |
| `async with NUSServer(...) as nus:` | Calls `start()` and `close()` for you. |
| `is_connected()` | Synchronous `bool`; cheap enough for a loop. |
| `await wait_for_connection(timeout=None)` | `True` when a central connects, `False` on timeout (`None` waits forever). Other tasks keep running and RX keeps buffering. |
| `await wait_for_disconnection(timeout=None)` | `True` when the link is gone, `False` on timeout. |

### Sending and receiving

| Member | Behaviour |
|---|---|
| `await write(data)` | Accepts `bytes`, `bytearray`, `memoryview` (where available) or `str` (UTF-8). Splits into ordered notifications, never truncates, appends no newline. Returns bytes sent. |
| `await read()` | Returns everything currently buffered (`b""` if nothing) without waiting. |
| `await read(n, timeout=None)` | Returns 1…`n` bytes, waiting asynchronously for data. With `timeout` the result may be shorter or empty. |
| `await readline(timeout=None)` | Returns one complete line **including** its terminator, reassembled across BLE packets. `\r\n` counts as one terminator. With `timeout` it returns what is buffered if the line did not complete. |
| `any()` | Number of buffered bytes. |
| `await flush_rx()` | Discards buffered bytes. |

### Diagnostics

| Member | Meaning |
|---|---|
| `state` | `"IDLE"`, `"STARTING"`, `"ADVERTISING"`, `"CONNECTED"` or `"CLOSED"`. |
| `effective_tx_chunk` | Notification payload `write()` actually uses. |
| `advertised_name` | The name a scanner shows, or `None` on Windows, where the OS owns the advertisement. |
| `name_warning` | `None`, or a sentence explaining why `name` cannot be advertised. |
| `dropped_bytes` | Bytes lost to a full RX buffer. |
| `rx_buffer_size` | Configured buffer size. |
| `last_error` | Last error reported by the BLE stack. |
| `backend_name()` | `"micropython"`, `"winrt"` or `"bless"`. |

### Exceptions

```
NUSError
├── NUSStateError
│   ├── NUSNotStartedError
│   ├── NUSClosedError
│   └── NUSNotConnectedError
│       └── NUSNotifyNotSubscribedError
├── NUSBackendUnavailableError
└── NUSUnsupportedRuntimeError
```

## How it works

The Nordic UART Service is a de-facto standard (UUID `6e400001-b5a3-f393-e0a9-e50e24dcca9e`) implemented by Nordic nRF SDKs, Zephyr and many custom firmware stacks. This library is the **peripheral/server** side:

| Element | UUID | Direction | Properties |
|---|---|---|---|
| Service | `6E400001-B5A3-F393-E0A9-E50E24DCCA9E` | n/a | n/a |
| RX | `6E400002-B5A3-F393-E0A9-E50E24DCCA9E` | central → server | Write, Write Without Response |
| TX | `6E400003-B5A3-F393-E0A9-E50E24DCCA9E` | server → central | Notify |

Bytes written by the central to RX become available through `read()` and `readline()`; bytes passed to `write()` are sent as notifications on TX.

Data is a **byte stream**, not a packet protocol: BLE write boundaries carry no application meaning, a line split across packets is returned as one line, and outgoing data is chunked in order and never silently truncated. If the RX buffer overflows, the oldest bytes are dropped and counted in `dropped_bytes`.

One central at a time is served (0.1.0). After a disconnect the server advertises again automatically, so reconnecting never requires a reboot.

### Backend selection

| Runtime / OS | Backend | Implementation |
|---|---|---|
| MicroPython | `nus_server._micropython` | `bluetooth.BLE` (NimBLE) |
| Windows | `nus_server._desktop_windows` | WinRT `GattServiceProvider` |
| Linux / macOS | `nus_server._desktop_bless` | Bless → BlueZ / Core Bluetooth |

The backend is chosen at first use, so a missing optional dependency surfaces as a clear error instead of an `ImportError` at import time.

## Platform support

| Platform | Server | Status |
|---|---|---|
| Raspberry Pi Pico W / Pico WH, MicroPython ≥ 1.21 | Yes | Verified on hardware (MicroPython 1.29.0) |
| Windows 10/11, Python ≥ 3.9 | Yes | Implemented; hardware run pending |
| Linux (BlueZ ≥ 5.50), Python ≥ 3.9 | Yes | Implemented; hardware run pending |
| macOS, Python ≥ 3.9 | Yes | Implemented; hardware run pending |

The plain **Pico (without "W") has no radio**: `start()` raises `NUSBackendUnavailableError`.

## Known limitations

* **One central at a time** (0.1.0). While a central is connected, a second one is refused.
* **MicroPython cannot see TX subscriptions.** A notification sent before the central subscribes is silently dropped by the stack, so let the central write first or retry.
* **Windows owns the advertisement**: `name` is not broadcast there, `advertised_name` is `None` and `name_warning` explains it.
* **No pairing or bonding.** Characteristics use the plain protection level; encryption belongs to the application.
* **Desktop hardware verification is pending.** The Pico W path is verified; the Windows, Linux and macOS backends still need a run on real hardware.

## Development

```bash
pip install -e ".[dev]"

# Lint
ruff check src/ tests/
ruff format --check src/ tests/

# Type check
mypy src/

# Test
pytest
```

The MicroPython suite runs on a MicroPython interpreter:

```bash
micropython tests/micropython/run_tests.py
```

The CPython suite drives the Pico backend through a fake `bluetooth` module; `mpy-cross` compilation for `armv6m` (RP2040) is part of it.

## License

MIT. See [LICENSE](LICENSE).
