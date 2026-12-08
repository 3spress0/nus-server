# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **MicroPython interrupt safety.** The Pico IRQ handler no longer calls
  `asyncio.Event.set()` and no longer appends to the shared receive buffer.
  It now only hands the value returned by `gatts_read()` (already copied by the
  stack) and a handle to a small bounded event queue, and raises
  `asyncio.ThreadSafeFlag`. A single dispatcher task applies the events, so
  receive buffers, connection state and waiters are only ever touched from
  normal task context. This fixes a crash-class bug: `Event.set()` is not
  IRQ-safe on MicroPython.
- `write()` now chunks by `effective_tx_chunk` = `min(max_tx_chunk, MTU - 3)`
  instead of always using `max_tx_chunk`. The negotiated ATT MTU is honoured
  automatically; `max_tx_chunk` became a pure upper bound.
- `nus-server uninstall` removes only the seven files in
  `cli.MICROPYTHON_FILES`. Anything else in `/lib/nus_server/` (for example
  `__pycache__` or a hand-edited module) is listed as *left untouched* and kept,
  and the directory is removed only when it is empty.
- A second central on the Pico is now explicitly refused
  (`gap_disconnect`, counted in the new `refused_connections`) instead of
  silently overwriting the connection handle.

### Added

- `negotiated_mtu`, `max_payload`, `effective_tx_chunk` and
  `refused_connections` for diagnostics.
- `advertised_name` and `name_warning` on every server. On Windows the platform
  cannot advertise a custom local name; `advertised_name` is `None`,
  `name_warning` explains why, and `start()` emits one `RuntimeWarning` when
  `name` differs from the default. Previously the argument was silently ignored.
- Regression tests for all five review findings (MicroPython interop, CLI
  uninstall, MTU chunking and the Windows name).
- Hardware/acceptance worksheet (`docs/TESTING.md`) to record the results of
  the on-device interoperability runs that must be completed before 0.1.0 is
  tagged.

## [0.1.0] — unreleased

First release. One package, one import, one public API, several internal BLE
backends. The same application code runs on a Raspberry Pi Pico W / Pico WH
(MicroPython) and on CPython desktops (Windows, Linux, macOS).

### Added

- `NUSServer` public API: `start()`, `close()`, `is_connected()`,
  `wait_for_connection()`, `wait_for_disconnection()`, `write()`, `read()`,
  `readline()`, `any()`, plus `state`, `dropped_bytes`, `last_error`,
  `rx_buffer_size` and `flush_rx()`.
- Standard Nordic UART Service (NUS) GATT service with the official UUIDs:
  - service `6E400001-B5A3-F393-E0A9-E50E24DCCA9E`
  - RX `6E400002-…` (write / write without response, central → server)
  - TX `6E400003-…` (notify only, server → central)
- MicroPython backend for `bluetooth.BLE` (NimBLE on the Pico W):
  - IRQ handler that never raises and does no allocation-heavy work,
  - append-mode RX characteristic buffer,
  - advertising payload builder that keeps the name in the primary packet and
    moves the NUS service UUID to the scan response when space is tight,
  - automatic re-advertising after a disconnect, MTU tracking.
- Windows backend using the WinRT `GattServiceProvider` APIs (PyWinRT 3.x and
  4.x binding generations).
- Linux/macOS backend using Bless (BlueZ / Core Bluetooth).
- Shared, runtime-independent byte-stream buffer with line framing (`\n`,
  `\r\n`, lone `\r`), bounded size with counted overflow, and non-blocking
  `read()`/`readline()` semantics implemented on `asyncio`.
- Runtime detection via `sys.implementation.name`, plus OS-based backend
  selection with a lazy public class so no desktop dependency is ever imported
  on a microcontroller.
- Explicit exception hierarchy (`NUSError`, `NUSStateError`,
  `NUSNotConnectedError`, `NUSNotifyNotSubscribedError`, `NUSClosedError`,
  `NUSBackendUnavailableError`, `NUSUnsupportedRuntimeError`).
- `nus-server` CLI: `install`, `uninstall`, `status`, `mip`, `version`
  (USB transfer through `mpremote`, read-back verification, only the
  MicroPython-compatible files are copied).
- MIP manifest (`package.json`) for
  `mip.install("github:3spress0/nus-server")`.
- Examples: `basic_server.py`, `echo_server.py`, `desktop_server.py`.
- Test-suite: 183 CPython tests (API, buffering, framing, chunking, CLI,
  runtime detection, packaging, both desktop backends against faithful
  WinRT/Bless doubles, `mpy-cross` compilation for `armv6m`) and 26 MicroPython
  tests that run on a real MicroPython interpreter against a fake `bluetooth`
  module.

[Unreleased]: https://github.com/3spress0/nus-server/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/3spress0/nus-server/releases/tag/v0.1.0
