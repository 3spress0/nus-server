# Examples

All examples use the same public API:

```python
from nus_server import NUSServer
```

Nothing else changes between a Raspberry Pi Pico W and a desktop PC.

| File | What it shows |
|---|---|
| `basic_server.py` | Minimum viable server: advertise, wait for a client, send and receive lines. |
| `echo_server.py` | Bidirectional echo; verifies both directions and reconnects automatically. |
| `desktop_server.py` | The same API on CPython, with a tiny command interpreter (`ping`, `time`, `echo`, `quit`). |

## Running on a Pico W

```console
$ pip install micropython-nus-server
$ nus-server install --port COM3
$ mpremote connect COM3 run examples/basic_server.py
```

## Running on a desktop

```console
$ pip install "micropython-nus-server[desktop]"
$ python examples/desktop_server.py
```

## Connecting a central

The client from the `nus-client` package works out of the box:

```console
$ pip install nus-client
$ nus-client --scan              # NUS devices are marked with *
$ nus-client --name "sensor one"
```
