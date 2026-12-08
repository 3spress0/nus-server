"""Desktop (CPython) NUS server -- exactly the same API as on the Pico W.

Install the desktop backend first::

    pip install "micropython-nus-server[desktop]"   # Bless on Linux/macOS,
                                                    # WinRT bindings on Windows

Run::

    python examples/desktop_server.py

Then, from another terminal on a *second* machine (a laptop with a BLE
adapter, or the Raspberry Pi in the DMZ)::

    nus-client --name "desktop one"

The script behaves like a small command shell so both directions are visible:

    ping          -> pong
    time          -> the server clock
    echo <text>   -> <text>
    quit          -> disconnects the client

Press Ctrl-C to stop the server.
"""

import asyncio

from nus_server import NUSServer, backend_name, platform_label


async def handle(nus, line):
    """Return the reply for one received command line (or None)."""
    command = line.decode("utf-8", "replace").strip()
    if not command:
        return None
    if command == "ping":
        return b"pong\n"
    if command == "time":
        import time

        return ("%d\n" % (int(time.time()),)).encode()
    if command == "quit":
        return b"bye\n"
    if command.startswith("echo "):
        return (command[5:] + "\n").encode()
    return ("unknown command: %s\n" % (command,)).encode()


async def session(nus):
    while nus.is_connected():
        line = await nus.readline(timeout=0.5)
        if not line:
            continue
        print("RX:", line)
        reply = await handle(nus, line)
        if reply is not None:
            await nus.write(reply)


async def main():
    print("runtime: %s" % (platform_label(),))
    print("backend: %s" % (backend_name(),))

    nus = NUSServer(name="desktop one")
    await nus.start()
    print("Advertised as 'desktop one'. Connect with: nus-client --name \"desktop one\"")

    try:
        while True:
            await nus.wait_for_connection()
            print("client connected")
            try:
                await session(nus)
            except Exception as exc:  # noqa: BLE001 - a drop must not stop the server
                print("session ended: %s" % (exc,))
            print("client disconnected; advertising again")
    finally:
        await nus.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nstopped")
