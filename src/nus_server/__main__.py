"""Allow ``python -m nus_server`` to behave like the ``nus-server`` command."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
