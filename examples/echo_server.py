"""Echo server: everything received on RX is sent back on TX.

This is the NUS equivalent of a loopback cable and is the quickest way to
verify that both data directions work with any NUS central.

* Pico W:  ``mpremote connect COM3 run examples/echo_server.py``
* Desktop: ``python examples/echo_server.py``
* Client:  ``nus-client --name "echo"``  (type something, see it come back)

It also demonstrates the two supported reading styles:

* line based (``readline``) for text protocols, and
* chunk based (``read``) for binary protocols and half-duplex terminals.

Set ``LINE_MODE = False`` for a byte-exact echo that never waits for a newline.
"""

import asyncio

from nus_server import NUSServer

LINE_MODE = True
NAME = "echo"
READ_TIMEOUT_MS = 200


async def echo_lines(nus):
    while nus.is_connected():
        line = await nus.readline(timeout=READ_TIMEOUT_MS / 1000)
        if line:
            await nus.write(b"echo: " + line)
        # readline() returns b"" when nothing completed in time: just loop.


async def echo_bytes(nus):
    while nus.is_connected():
        # read(n) waits for data (read() without a size never waits), so this
        # loop yields to asyncio instead of spinning on an empty buffer.
        data = await nus.read(4096, timeout=READ_TIMEOUT_MS / 1000)
        if data:
            await nus.write(data)


async def main():
    nus = NUSServer(name=NAME)
    await nus.start()
    print("Echo server advertising as %r" % (NAME,))

    while True:
        await nus.wait_for_connection()
        print("client connected")
        try:
            if LINE_MODE:
                await echo_lines(nus)
            else:
                await echo_bytes(nus)
        except Exception as exc:  # noqa: BLE001 - keep serving after a drop
            print("session ended: %s" % (exc,))
        await nus.wait_for_disconnection()
        print("client disconnected; waiting for the next one")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nstopped")
