# Hardware testing and acceptance matrix

This file is the honest record of on-device verification. The project rule is
simple: **a platform is only called "supported" once the rows below have been
executed and the results are written down here.** Passing unit tests, loading
the wheel, or having a dependency install successfully does *not* count.

Fill in the table, commit it, and update the status column in `README.md` in the
same commit. Until then the README says "pending" for that platform.

## 1. Server matrix

| # | Server | Backend | Firmware / OS | Central client | Result | Date | Notes |
|---|---|---|---|---|---|---|---|
| 1 | Pico WH | `bluetooth.BLE` | MicroPython v1.29.0 | `nus-client` (Raspberry Pi DMZ) | ☐ pending | | |
| 2 | Windows PC | WinRT `GattServiceProvider` | Windows 11, Python 3.1x | `nus-client` on a second host | ☐ pending | | |
| 3 | Linux desktop | Bless / BlueZ | Debian 13, BlueZ 5.x | `nus-client` on a second host | ☐ pending | | |
| 4 | macOS desktop | Bless / Core Bluetooth | macOS 1x | compatible NUS central | ☐ pending | | |

For every row, run through checks A–H below **in both directions**.

## 2. Per-platform checks

| Check | What to do | Pass criteria |
|---|---|---|
| A. Discoverable | `nus-client --scan` | The device appears; NUS is recognised (marked `*`). |
| B. Connect | `nus-client --name "<name>"` | Connects within the scan timeout; the server prints "client connected". |
| C. RX (central → server) | Type `hello` in the client | `readline()` returns `hello\n`; `any()` drops back to 0. |
| D. TX (server → central) | `await nus.write("hello\n")` | Text appears in the client, no extra characters, no missing bytes. |
| E. Long message | Send 1 KiB both ways, compare hex dumps | Byte-identical, correct order, no truncation. |
| F. Line across packets | Send a 200-byte line in small pieces | `readline()` returns the complete line exactly once. |
| G. Disconnect / reconnect | `Ctrl-]` in the client, connect again | Server keeps running, re-advertises, a second session works. |
| H. Clean shutdown | `await nus.close()` then `start()` again | No exception, no stale state, no leaked radio handle. |

Record the ATT MTU reported by the client in the notes column; it explains
`max_tx_chunk` behaviour.

## 3. What is already verified automatically (no hardware)

Reproduce with `pytest` and the MicroPython runner; see README.

| Area | How |
|---|---|
| Public API on CPython (start/close/write/read/readline/any/errors) | `tests/test_api.py` against an in-memory backend |
| Buffering, overflow accounting, line framing (`\n`, `\r\n`, lone `\r`) | `tests/test_buffer.py` |
| UUIDs, advertising payload limits, chunking helpers | `tests/test_common.py` |
| Runtime / OS detection and backend selection | `tests/test_runtime_detection.py` |
| `nus-server` CLI install / uninstall / status, file set, verification | `tests/test_cli.py` |
| MicroPython-only syntax and imports; `mpy-cross -march=armv6m` for all shipped files | `tests/test_firmware_compat.py` |
| Pico backend behaviour (activation, services, advertising, IRQs, writes, notifications, MTU, reconnect, cleanup) | `tests/micropython/` on a real MicroPython interpreter with a fake `bluetooth` module |
| Import of the package on MicroPython **without** a BLE radio | same suite (`firmware without BLE support fails with a clear error`) |
| IRQ handler never uses `asyncio.Event` and never touches the RX buffer | `tests/micropython/` — `asyncio.Event` is replaced by a class that records any use |
| A second central is refused, the first link survives | `tests/micropython/` — `a second central is refused while one is connected` |
| Notifications respect the negotiated MTU (`effective_tx_chunk`) | `tests/micropython/` and `tests/test_api.py` |
| Event-queue overflow is counted in `dropped_bytes`, memory stays bounded | `tests/micropython/` — `event queue overflow is counted, state is kept` |
| `nus-server uninstall` removes only package files, keeps user files | `tests/test_cli.py` — `test_uninstall_keeps_user_files_in_the_package_dir` |
| Windows name limitation is reported, not silently ignored (`advertised_name`, `name_warning`, one `RuntimeWarning`) | `tests/test_desktop_backends.py` — `TestWinRTBackend` name tests |

Counts at the time of writing: **183 passed, 4 skipped** on CPython 3.13 and
**26 tests, 0 failures** on the MicroPython unix port. The skipped tests are the
Bless/WinRT runtime ones that need the real packages on the matching OS.

Environment used for the automated runs:

```
CPython 3.13.18 (linux)
MicroPython 3.4.0 / unix port, built from micropython/micropython @ 3a103aeee568
  with MICROPY_PY_ASYNCIO, frozen extmod/asyncio, MICROPY_FLOAT_IMPL_DOUBLE,
  MICROPY_PY_TIME, MICROPY_PY_SELECT (a deliberately reduced feature set)
mpy-cross 1.29.0
```

## 4. Interoperability with an unmodified NUS client

The acceptance test is an **unmodified** `nus-client` (PyPI, SimplePyBLE):

| Server | Expected |
|---|---|
| Pico WH | discover → connect → both directions → long messages → reconnect |
| Windows PC | same |
| Linux desktop | same (any compatible NUS central) |
| macOS desktop | same (any compatible NUS central) |

What `nus-client` 0.1.1 expects from a server (verified by reading its source):

* NUS **service** UUID `6e400001-…` must be present in the GATT table.
* It subscribes to TX `6e400003-…` via `notify()` — the characteristic must
  have the **notify** property (this library uses notify only, not indicate).
* It writes to RX `6e400002-…` and prefers *write without response* when the
  characteristic advertises that property — hence both `WRITE` and
  `WRITE_WITHOUT_RESPONSE` are registered.
* Its payload size is `MTU - 3`, falling back to 20 bytes — matching our
  default `max_tx_chunk=20`.
* It discovers devices by advertised name (`identifier()`), so the name must be
  in the advertising payload — see the Windows limitation.

## 5. Reporting a result

When you fill in a row, include:

* firmware/OS version, Python version, BLE adapter,
* the client, its version, and the host it ran on,
* the negotiated MTU,
* `dropped_bytes` and `last_error` at the end of the run,
* anything that had to be configured outside the library (BlueZ D-Bus policy,
  macOS privacy settings, Windows Bluetooth on/off).
