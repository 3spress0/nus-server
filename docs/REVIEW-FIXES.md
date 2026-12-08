# Review findings and how they were resolved

This page maps every item from the 0.1.0 code review to the change that fixes
it and to the test that would catch a regression. Version stays **0.1.0** and
stays unpublished until the hardware test in `docs/TESTING.md` is done.

| # | Severity | Finding | Resolution | Regression test |
|---|---|---|---|---|
| 1 | Critical | The Pico IRQ path reached `asyncio.Event.set()` and mutated the shared RX buffer. `Event.set()` is not IRQ-safe on MicroPython, so this could corrupt the scheduler or lose data under load. | The IRQ handler now does three cheap things: take the value returned by `gatts_read()` (the stack already hands back a fresh `bytes`), append `(kind, value)` to a small bounded list, and call `ThreadSafeFlag.set()`. One dispatcher task (`_start_dispatcher`) applies the events in normal task context: connection state, RX bytes, MTU, disconnects. Public waiters (`wait_for_connection`, `wait_for_disconnection`, `readline`, `read`) no longer wait on the flag at all — they poll observable state, because MicroPython allows a flag to have exactly one waiter, which is the dispatcher. | `tests/micropython/` → *the IRQ handler never touches asyncio.Event or the receive buffer* (replaces `asyncio.Event` with a class that records any use), plus the whole existing RX/readline/reconnect set |
| 2 | High | `nus-server uninstall` deleted every file under `/lib/nus_server/`, including files the package never installed. | `cmd_uninstall` intersects the device listing with `cli.MICROPYTHON_FILES`. Unknown entries are printed as *left untouched*, the directory is removed only when it is empty, and a failed `fs_rmfile` is reported and counted instead of aborting the loop. | `tests/test_cli.py` → `test_uninstall_keeps_user_files_in_the_package_dir` |
| 3 | Medium | The negotiated ATT MTU (`max_payload`) was computed but `write()` still chunked by `max_tx_chunk`. | `write()` uses `effective_tx_chunk` = `min(max_tx_chunk, negotiated_mtu - 3)`. `max_tx_chunk` is now a documented upper bound rather than a fixed size, and `max_payload`/`effective_tx_chunk` are public diagnostics. | `tests/micropython/` → *notifications respect the negotiated MTU* (20-byte chunks at MTU 23, 185/185/30 at MTU 247 with `max_tx_chunk=185`) |
| 4 | Medium | A second central silently overwrote the connection handle. | `_irq_connect` refuses the extra central with `gap_disconnect()`, increments the new `refused_connections` counter, and leaves the first link and the receive buffer untouched. `_central_claimed()` looks at queued events as well as applied state, so the guard cannot be raced by an event still in the queue. | `tests/micropython/` → *a second central is refused while one is connected* |
| 5 | Medium | The Windows backend ignored `NUSServer(name=...)`. | Not fixable on Windows: `GattServiceProviderAdvertisingParameters` exposes only `IsDiscoverable`, `IsConnectable`, `ServiceData` and the secondary-PHY flags — verified against the PyWinRT 4.x `.pyi` stubs — so no local name can be set. The backend now says so instead of pretending: `advertised_name` returns `None`, `name_warning` returns an explanation, and `start()` raises one `RuntimeWarning` when `name` differs from the default. `nus-client` discovery by service UUID is unaffected. | `tests/test_desktop_backends.py` → `TestWinRTBackend` name tests (default is silent, custom warns once and still starts) |

## Behaviour changes users can observe

* `is_connected()` and `state` on MicroPython change within about one dispatch
  tick (~20 ms) of the interrupt rather than inside the interrupt. Waiters
  return within the same tick.
* `write()` may send smaller notifications than `max_tx_chunk` when the link
  MTU is small, and larger ones when the central negotiated a big MTU.
* `dropped_bytes` now also counts bytes discarded because the event queue was
  full (bounded at 256 events), not just RX-buffer overflow.
* `nus-server uninstall` no longer removes the package directory when it still
  contains files it did not install.
* A custom `name` on Windows emits a `RuntimeWarning` at `start()`.

## Still open before the release tag

1. Real hardware: Pico WH (MicroPython v1.29.0) ↔ `nus-client` on Linux and
   Windows, including the overflow and reconnect rows in `docs/TESTING.md`.
2. Real Windows run of the WinRT backend (only the fake module is exercised
   here) and a real macOS/Linux Bless run.
3. No tag, no PyPI upload until those rows are filled in.
