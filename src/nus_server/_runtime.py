"""Runtime and platform detection.

Two questions are answered here:

1. Which Python runtime are we on (MicroPython or CPython)?
2. Which BLE backend should be used for this runtime?

The answer is cached after the first call, so importing this module is cheap
even in a tight loop.
"""

import sys

from ._errors import NUSUnsupportedRuntimeError

_IS_MICROPYTHON = None
_BACKEND = None


def is_micropython():
    """True when running on any MicroPython port."""
    global _IS_MICROPYTHON
    if _IS_MICROPYTHON is None:
        try:
            name = sys.implementation.name
        except AttributeError:  # pragma: no cover - very old MicroPython
            name = ""
        _IS_MICROPYTHON = name == "micropython"
    return _IS_MICROPYTHON


def platform_label():
    """Short human readable runtime label, e.g. ``"CPython 3.12 on win32"``."""
    if is_micropython():
        try:
            return "MicroPython %s on %s" % (sys.implementation.version, sys.platform)
        except Exception:  # noqa: BLE001 - purely cosmetic
            return "MicroPython"
    return "CPython %d.%d.%d on %s" % (
        sys.version_info[0],
        sys.version_info[1],
        sys.version_info[2],
        sys.platform,
    )


def resolve_backend():
    """Return the backend module for the current runtime.

    * MicroPython -> :mod:`nus_server._micropython` (``bluetooth.BLE``)
    * Windows     -> :mod:`nus_server._desktop_windows` (WinRT GATT server)
    * Linux/macOS -> :mod:`nus_server._desktop_bless` (Bless)
    """
    global _BACKEND
    if _BACKEND is not None:
        return _BACKEND

    if is_micropython():
        from . import _micropython as backend
    elif sys.platform == "win32":
        from . import _desktop_windows as backend
    elif sys.platform.startswith("linux") or sys.platform == "darwin":
        from . import _desktop_bless as backend
    else:
        raise NUSUnsupportedRuntimeError(
            "no BLE backend for platform %r (supported: MicroPython boards, "
            "Windows, Linux, macOS)" % (sys.platform,)
        )

    _BACKEND = backend
    return backend


def backend_name():
    """Name of the backend selected for this runtime (e.g. ``"bless"``)."""
    return resolve_backend().NUSServer.BACKEND_NAME


class _LazyServer:
    """Allows ``from nus_server import NUSServer`` to import the backend lazily.

    Importing ``nus_server`` on a Pico must not drag in desktop dependencies,
    and importing it on a desktop must not fail when the WinRT or Bless modules
    are missing.  The real class is only resolved on first use, so a missing
    optional dependency surfaces as a clear error at that point instead of an
    ``ImportError`` at import time.
    """

    def __call__(self, *args, **kwargs):
        return resolve_backend().NUSServer(*args, **kwargs)

    def _target(self):
        return resolve_backend().NUSServer

    # -- introspection ---------------------------------------------------------
    @property
    def __name__(self):
        return "NUSServer"

    def __repr__(self):
        try:
            return "<NUSServer factory for %s>" % backend_name()
        except Exception:  # noqa: BLE001 - no backend for this platform
            return "<NUSServer factory (no backend for this platform)>"

    def __getattr__(self, item):
        # Class attributes (e.g. ``NUSServer.NUS_SERVICE_UUID``) still resolve.
        return getattr(self._target(), item)

    def __instancecheck__(self, instance):
        return isinstance(instance, self._target())

    def __subclasscheck__(self, subclass):
        return issubclass(subclass, self._target())


NUSServer = _LazyServer()
