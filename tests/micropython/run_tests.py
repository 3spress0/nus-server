"""Run the MicroPython test-suite on a MicroPython interpreter.

Usage (desktop MicroPython, e.g. the unix port or mpy-cross' host tooling)::

    PYTHONPATH=src:tests/micropython/fake micropython tests/micropython/run_tests.py

The same file can be copied to a Pico W (with the fake ``bluetooth`` module
*not* copied -- the real one is used) to smoke-test the imports there.
"""

import sys

sys.path.append("src")
sys.path.append("tests/micropython/fake")

import test_micropython_backend  # noqa: E402

if len(sys.argv) > 1:
    raise SystemExit(test_micropython_backend.main(sys.argv[1]))
raise SystemExit(test_micropython_backend.main())
