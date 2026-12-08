# MicroPython NUS Server

A Nordic UART Service (NUS) BLE **peripheral/server** for
**Raspberry Pi Pico W / Pico WH (MicroPython)** and **CPython desktops
(Windows, Linux, macOS)** — with **one package, one import and one public API**.

```python
from nus_server import NUSServer
```

The same application code runs on a Pico WH and on a PC. Only the installation
and the runtime differ; the BLE implementation behind the API is chosen
automatically.

```
              micropython-nus-server
                       │
             Public NUSServer API
                       │
              Runtime detection
                       │
              ┌────────┴────────┐
         MicroPython          CPython
              │                 │
          Pico W / WH      Desktop PC
              │                 │
       bluetooth.BLE       OS BLE backend
              │           (WinRT / Bless)
              └────────┬────────┘
              Nordic UART Service
                       │
                BLE Central
                       │
                  nus-client
```

> **Independent project.** This library is maintained under the personal GitHub
> account [`3spress0`](https://github.com/3spress0). It is not associated with,
> endorsed by or derived from any other organisation, course or project. NUS is
> an open, de-facto standard protocol; this package is a from-scratch
> implementation of it and does not depend on any particular NUS client.

---

## Contents

1. [What it does](#what-it-does)
2. [Supported platforms](#supported-platforms)
3. [Compatibility requirements](#compatibility-requirements)
4. [Installation](#installation)
5. [Quick start](#quick-start)
6. [API reference](#api-reference)
7. [NUS UUID specification](#nus-uuid-specification)
8. [Data handling rules](#data-handling-rules)
9. [Examples](#examples)
10. [Testing the installation](#testing-the-installation)
11. [Troubleshooting](#troubleshooting)
12. [Known limitations](#known-limitations)
13. [Project layout](#project-layout)
14. [License](#license)

---

## What it does

* Advertises a device name and the standard NUS service.
* Accepts one BLE central at a time (v0.1.0) and re-advertises automatically
  after a disconnect, so reconnecting never requires a reboot.
* Turns BLE writes on RX into a **byte stream** you read with `read()` /
  `readline()`, and turns `write()` into ordered **notifications** on TX.
* Buffers, frames and chunks data for you: no GATT, no IRQ handlers, no
  advertising payloads, no MTU arithmetic in application code.

It is *not* a client library, not a protocol framework, and it does not do
JSON, MQTT, HTTP, sensors or provisioning. Those belong to your application.

## Supported platforms

| Server platform | Backend | Status in this tree |
|---|---|---|
| Raspberry Pi Pico W / Pico WH, MicroPython ≥ 1.21 | `bluetooth.BLE` (NimBLE) | Implemented; test-suite passes on a real MicroPython interpreter; **on-device BLE run pending** (see [Known limitations](#known-limitations)) |
| Windows 10/11, Python ≥ 3.9 | WinRT `GattServiceProvider` | Implemented against the published PyWinRT API; **not yet run on hardware in this checkout** |
| Linux (BlueZ, Python ≥ 3.9) | Bless | Implemented; **not yet run on hardware in this checkout** |
| macOS (Core Bluetooth, Python ≥ 3.9) | Bless | Implemented; **not yet run on hardware in this checkout** |

Automatic backend selection:

| Runtime / OS | Backend module |
|---|---|
| MicroPython (any port) | `nus_server._micropython` |
| CPython on Windows (`sys.platform == "win32"`) | `nus_server._desktop_windows` |
| CPython on Linux / macOS | `nus_server._desktop_bless` |

`nus_server.backend_name()` tells you which one is active.

## Compatibility requirements

**Pico W / Pico WH**

* MicroPython **≥ 1.21.0** — BLE support (and the un-prefixed `bluetooth`
  module name) first appeared for the Pico W in that release. v1.29.0 is the
  reference firmware this backend is developed and tested against.
* The plain **Pico (without "W") has no radio**: `start()` raises
  `NUSBackendUnavailableError` with that explanation.

**Desktop**

* CPython **≥ 3.9**.
* Windows: PyWinRT packages `winrt-Windows.Devices.Bluetooth`,
  `…GenericAttributeProfile`, `…Storage.Streams`, `…Foundation`,
  `…Foundation.Collections` (3.x bindings on Python 3.9/3.10, 4.x on 3.11+).
* Linux: BlueZ (≥ 5.50 recommended) and `dbus-next`, installed by Bless.
* macOS: Core Bluetooth, using the same Bless package.

**Central (client)** — any NUS central works, for example
[`nus-client`](https://pypi.org/project/nus-client/). No dependency in either
direction.

## Installation

### Desktop: PyPI

```powershell
pip install micropython-nus-server            # CLI installer + package
pip install "micropython-nus-server[desktop]" # ... plus the BLE backend for your OS
```

`[desktop]` installs Bless on Linux/macOS and the WinRT bindings on Windows.
Equivalent explicit extras: `[linux]`, `[macos]`, `[windows]`.

### Pico W: USB installation (recommended)

```powershell
pip install micropython-nus-server
nus-server install --port COM3        # Windows
nus-server install                    # auto-detect the port
nus-server install --port /dev/ttyACM0  # Linux / macOS
```

The installer copies **only the MicroPython part** of the package into
`/lib/nus_server/` on the device, verifies every file by checksum, and keeps
everything else on the device untouched. It talks to the Pico over USB — no
Wi-Fi or internet access on the device is needed.

```console
$ nus-server status   --port COM3     # what is installed, which firmware
$ nus-server uninstall --port COM3    # removes /lib/nus_server only
```

> `pip install` installs the *desktop* package on your PC. It does not put
> anything on the microcontroller; `nus-server install` does that.

### Pico W: direct MIP installation

The repository root contains a valid [MIP](https://docs.micropython.org/en/latest/reference/packages.html)
`package.json`, so the MicroPython component can be installed without pip:

```powershell
# From a connected PC (recommended)
mpremote connect COM3 mip install github:3spress0/nus-server
```

```python
# Or from the device REPL (the Pico needs network access for this)
import mip
mip.install("github:3spress0/nus-server")
```

Both routes install the same seven source files into `lib/nus_server/`.

## Quick start

```python
import asyncio
from nus_server import NUSServer


async def main():
    nus = NUSServer(name="sensor one")

    await nus.start()
    print("Advertising as 'sensor one'")

    await nus.wait_for_connection()
    print("Client connected")

    await nus.write("Hello from NUS Server\n")

    while True:
        if nus.any():
            message = await nus.readline()   # includes the newline
            print("RX:", message)
        await asyncio.sleep_ms(50)           # CPython: await asyncio.sleep(0.05)


asyncio.run(main())
```

Connect from a second machine (or from the same PC, using a *different*
adapter):

```console
$ pip install nus-client
$ nus-client --scan
$ nus-client --name "sensor one"
```

`asyncio.sleep_ms()` is a MicroPython extension. On CPython use
`await asyncio.sleep(0.05)`; the examples do this in a portable way.

## API reference

### `NUSServer(name="MicroPython NUS", max_rx_buffer=4096, max_tx_chunk=20, tx_delay_ms=0, debug=False)`

| Argument | Meaning |
|---|---|
| `name` | Advertised BLE name (≤ 248 UTF-8 bytes). |
| `max_rx_buffer` | Maximum buffered receive bytes. When full, the oldest bytes are dropped and counted in `dropped_bytes`. |
| `max_tx_chunk` | Upper bound for the notification payload (bytes). It is an upper bound only: `write()` uses `effective_tx_chunk` = `min(max_tx_chunk, negotiated MTU - 3)`, so raising it is safe and never overflows the link. **20** matches the default 23-byte ATT MTU. |
| `tx_delay_ms` | Optional pause between notifications. `0` = back to back. A few ms help some OS stacks with bursts. |
| `debug` | Reserved for backend diagnostics. |

### Lifecycle

| Member | Behaviour |
|---|---|
| `await start()` | Activates BLE, registers the NUS service and starts advertising. Idempotent. Raises `NUSBackendUnavailableError` when the platform has no usable BLE backend. |
| `await close()` | Stops advertising, disconnects the central, releases the radio. Safe to call twice and safe before `start()`. |
| `async with NUSServer(...) as nus:` | Calls `start()` and `close()` for you. |
| `is_connected()` | Synchronous `bool`. On MicroPython the state is updated by the event dispatcher, so it reflects a connection within ~20 ms of the interrupt. |
| `await wait_for_connection(timeout=None)` | Returns `True` when a central is connected, `False` on timeout (`None` waits forever). Other tasks keep running and RX keeps buffering. |
| `await wait_for_disconnection(timeout=None)` | Returns `True` when the link is gone (immediately if it already is). |

### Sending

| Member | Behaviour |
|---|---|
| `await write(data)` | Accepts `bytes`, `bytearray`, `bytearray`/`memoryview` where available, or `str` (UTF-8). Splits into `effective_tx_chunk` notifications, preserves order, never truncates. No newline is appended. Returns the number of bytes sent. |
| exception `NUSNotConnectedError` | No central connected. |
| exception `NUSNotifyNotSubscribedError` | The backend can *prove* that nobody subscribed to TX (Windows, Linux/BlueZ). |
| exception `NUSError` | Delivery failed after some bytes were already sent — a partial write is never reported as success. |

### Receiving

| Member | Behaviour |
|---|---|
| `await read()` | Returns everything currently buffered (`b""` if nothing) without waiting. |
| `await read(n, timeout=None)` | Returns 1…`n` bytes, waiting asynchronously until data arrives. With `timeout` the result may be shorter (or empty). |
| `await readline(timeout=None)` | Returns one complete line **including** its terminator, reassembled across BLE packets. `\r\n` counts as one terminator. Waits for the terminator; with `timeout` returns `b""` if the line did not complete. |
| `any()` | Number of buffered bytes. |
| `await flush_rx()` | Discards buffered bytes. |

### Diagnostics

| Member | Meaning |
|---|---|
| `state` | `"IDLE"`, `"STARTING"`, `"ADVERTISING"`, `"CONNECTED"` or `"CLOSED"`. |
| `negotiated_mtu` | ATT MTU of the current link (23 until the central exchanges one). |
| `max_payload` | Largest notification payload the link allows (`MTU - 3`). |
| `effective_tx_chunk` | What `write()` actually uses: `min(max_tx_chunk, max_payload)`. |
| `advertised_name` | The name a scanner shows — or `None` on Windows, where the OS owns it. |
| `name_warning` | `None`, or a sentence explaining that `name` cannot be advertised (Windows). |
| `refused_connections` | Connections turned away because a central was already connected (MicroPython backend). |
| `dropped_bytes` | Bytes lost to a full RX buffer. |
| `rx_buffer_size` | Configured buffer size. |
| `last_error` | Last error reported by the BLE stack (MicroPython cannot raise from an IRQ, so it is recorded here). |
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

## NUS UUID specification

| Element | UUID | Direction | Properties |
|---|---|---|---|
| Service | `6E400001-B5A3-F393-E0A9-E50E24DCCA9E` | — | — |
| TX | `6E400003-B5A3-F393-E0A9-E50E24DCCA9E` | server → central | Notify |
| RX | `6E400002-B5A3-F393-E0A9-E50E24DCCA9E` | central → server | Write, Write Without Response |

Identical on every backend. This library is the **peripheral/server**; the
connecting device is the **central/client**.

Advertising: the device name is placed in the primary advertising packet, and
the 128-bit NUS service UUID is appended to the same packet when it fits or
moved to the 31-byte scan response when it does not (so the name is never
sacrificed). Active scanners — BlueZ, WinRT, Android, iOS — receive both.

## Data handling rules

* Data is a **byte stream**, not a packet protocol: BLE write boundaries carry
  no application meaning.
* Multiple writes are readable as one continuous stream; a line split across
  packets is returned as one line.
* Outgoing data is chunked in order and never silently truncated.
* **Buffer overflow:** the oldest bytes are dropped and counted in
  `dropped_bytes` (the newest data — the only data a central can still be
  waiting for — is kept). Choose `max_rx_buffer` large enough for your line
  length.
* A disconnect never corrupts state: buffered data stays readable and the
  server advertises again.
* MicroPython: the Bluetooth IRQ handler only copies the received value into
  the buffer and never raises; all waiting, chunking and dispatching happens in
  asyncio tasks.

## Examples

| File | Purpose |
|---|---|
| [`examples/basic_server.py`](examples/basic_server.py) | Advertise, wait for a client, send and receive lines. |
| [`examples/echo_server.py`](examples/echo_server.py) | Echo everything back; verifies both directions and reconnects. |
| [`examples/desktop_server.py`](examples/desktop_server.py) | The same API on CPython with a tiny `ping`/`time`/`echo`/`quit` shell. |

```powershell
mpremote connect COM3 run examples/echo_server.py   # Pico W
python examples/echo_server.py                      # desktop
```

## Testing the installation

```console
$ nus-server status --port COM3
$ mpremote connect COM3 run examples/echo_server.py
$ nus-client --name echo
```

Type a line in the client; `echo: <line>` should come back.

Automated tests:

```console
$ pip install -e ".[dev]"
$ pytest                       # 183 CPython tests, no hardware needed
                               # (4 skip unless a wheel/sdist was built)
```

MicroPython tests run on a MicroPython interpreter (unix port or a Pico):

```console
$ micropython tests/micropython/run_tests.py
```

They load the shipped package and drive the Pico backend through a fake
`bluetooth` module, checking activation, service registration, advertising,
connection handling, writes, notifications, buffering, reconnection and
cleanup. `mpy-cross` compilation for `armv6m` (RP2040) is part of the CPython
suite.

The acceptance matrix for real hardware — and the worksheet to record it — is
in [`docs/TESTING.md`](docs/TESTING.md). Every item from the 0.1.0 code review,
with the change and the regression test that covers it, is listed in
[`docs/REVIEW-FIXES.md`](docs/REVIEW-FIXES.md).

## Troubleshooting

**`ImportError: no module named 'bluetooth'` / `NUSBackendUnavailableError`**
The firmware has no BLE support. Install MicroPython ≥ 1.21 for the **Pico W**
from <https://micropython.org/download/RPI_PICO_W/>. A plain Pico has no radio.

**The device is visible but the client cannot connect**
Another central may already be connected (one client at a time in v0.1.0). A
second central is refused: the Pico disconnects it and increments
`refused_connections`, so the existing link is never stolen.
Check `nus-server status`, then reset the board. On Linux, make sure no other
BlueZ client holds the adapter.

**Not found by `nus-client --name ...` but visible in `--scan`**
The name is advertised, so this usually means the scan window was too short;
`nus-client --timeout 20` helps. Very long names are truncated to fit the
31-byte advertising payload (26 bytes with the default layout).

**Windows: the device is discoverable but the name is missing**
Windows does not advertise a custom local name for a GATT service provider; the
OS uses the machine name. This is a platform limit, not a bug: the WinRT
``GattServiceProviderAdvertisingParameters`` type has no local-name field. The
backend therefore does not pretend — `advertised_name` returns `None`,
`name_warning` explains the difference, and `start()` emits a single
`RuntimeWarning` when `name` is not the default. Discovery by the **NUS service UUID** still works, so
`nus-client --scan` finds it. Use `--addr` (or the machine name) to connect —
or run the server on a Pico W / Linux / macOS when the advertised name matters.

**Linux: `start()` fails with a D-Bus or advertising error**
BlueZ must be running, the adapter must support LE advertising
(`bluetoothctl show` → `Roles: peripheral`), and your user needs access to the
system bus (add yourself to the `bluetooth` group, or run the app as a service
with the right D-Bus policy).

**macOS: nothing is advertised**
Allow Bluetooth for the terminal (or the Python binary) in *System Settings →
Privacy & Security → Bluetooth*.

**`nus-server install` cannot find the device**
Use a data cable (not charge-only), close Thonny/other REPL sessions, and pass
the port explicitly: `COM3` on Windows, `/dev/ttyACM0` on Linux (add yourself to
the `dialout` group), `/dev/tty.usbmodem…` on macOS. The Pico must not be in
BOOTSEL mode.

**Long messages arrive broken**
Raise `max_tx_chunk` only if the central really negotiated a larger ATT MTU,
and/or add a small `tx_delay_ms`. On the receive side, make sure
`max_rx_buffer` exceeds your longest line and check `dropped_bytes`.

**Calling the API from a non-async context**
Every I/O method is a coroutine. From synchronous code use
`asyncio.create_task(nus.write(b"x"))` and keep the event loop running; from
another thread use `asyncio.run_coroutine_threadsafe(coro, loop)`.

## Known limitations

* **One central at a time** (v0.1.0). A second central is not refused, but only
  the most recent connection is served.
* **MicroPython cannot see TX subscriptions.** The low-level `bluetooth` module
  does not expose the CCCD state, so `write()` never raises
  `NUSNotifyNotSubscribedError` on a Pico; notifications to a non-subscribed
  central are silently dropped by the stack. On Windows/Linux the subscription
  state *is* known and the error is raised.
* **`is_connected()` is defined per backend.** MicroPython uses the
  connect/disconnect events; Bless combines its own subscription view with the
  polled session state; WinRT uses the TX `subscribed_clients` view because the
  OS does not expose the GATT link state to a service provider.
* **Windows advertising** is owned by the OS: `is_discoverable` /
  `is_connectable` are set, the local name is not.
* **No pairing or bonding.** Characteristics are exposed with plain protection
  level; anything that needs encryption has to be added by the application
  (out of scope for 0.1.0).
* **Hardware verification is deliberately marked "pending"** in this tree. The
  code paths are implemented and exercised through test doubles, `mpy-cross`
  and a real MicroPython interpreter, but a release is only declared
  "supported" for a platform after the matrix in `docs/TESTING.md` has been run
  and recorded. This README is updated in the same commit as those results.

## Project layout

```
src/nus_server/
├── __init__.py            # public API surface
├── _common.py             # UUIDs, defaults, helpers (runtime neutral)
├── _core.py               # the NUSServer implementation shared by all backends
├── _errors.py             # exception hierarchy
├── _micropython.py        # Pico W backend (bluetooth.BLE)
├── _desktop_bless.py      # Linux / macOS backend (Bless)
├── _desktop_windows.py    # Windows backend (WinRT GattServiceProvider)
├── _runtime.py            # runtime detection + backend selection
├── _stream.py             # byte-stream buffer and line framing
└── cli.py                 # the `nus-server` installer
```

`package.json` is the MIP manifest and lists exactly the seven files that are
installed on a microcontroller (the same list the USB installer uses).

## License

MIT — see [LICENSE](LICENSE).
