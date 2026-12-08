"""Minimal NUS server -- identical code on a Pico W and on a desktop PC.

Run on a Pico W (after ``nus-server install``)::

    mpremote connect COM3 run examples/basic_server.py

Run on a desktop::

    python examples/basic_server.py

Then connect a central, e.g. with the ``nus-client`` package::

    nus-client --name "sensor one"
"""

import asyncio

from nus_server import NUSServer


async def main():
    nus = NUSServer(name="sensor one")

    await nus.start()
    print("Advertising as 'sensor one'")

    await nus.wait_for_connection()
    print("Client connected")

    await nus.write("Hello from NUS Server\n")

    counter = 0
    while True:
        # React to anything the central sends us.
        if nus.any():
            message = await nus.readline()
            print("RX:", message)

        # ... and push a reading once per second.
        counter += 1
        await nus.write("tick %d\n" % (counter,))
        await asyncio.sleep(1)


try:
    asyncio.run(main())
finally:
    # On a Pico the REPL stays usable after Ctrl-C; the radio is released by
    # close() because the object is garbage collected or closed explicitly.
    print("bye")
