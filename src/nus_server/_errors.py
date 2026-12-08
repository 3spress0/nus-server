"""Exception hierarchy of :mod:`nus_server`.

The module is shared between CPython and MicroPython, so it only uses plain
exception classes -- no typing, no dataclasses, no ``ExceptionGroup``.

All errors derive from :class:`NUSError`, so an application can catch the
whole family with a single ``except nus_server.NUSError``.  Errors that mean
"you are using this object at the wrong time" derive from
:class:`NUSStateError`.

MicroPython note: raise these classes with exactly one argument (or none), as
the constructors do.  Multi-argument ``raise`` is not portable across ports.
"""


class NUSError(Exception):
    """Base class of every error raised by :mod:`nus_server`."""


class NUSStateError(NUSError):
    """The server was used in a state where the operation makes no sense."""


class NUSNotStartedError(NUSStateError):
    """``start()`` has not completed yet (or has not been called)."""

    def __init__(self, message=None):
        if message is None:
            message = "NUSServer.start() has not been called yet"
        # ``super()`` is used on purpose: MicroPython exception types do not
        # always expose ``__init__`` through their class attribute, but
        # ``super()`` resolves the base implementation correctly.
        super().__init__(message)


class NUSClosedError(NUSStateError):
    """The server has been closed and can no longer be used."""

    def __init__(self, message=None):
        if message is None:
            message = "NUSServer is closed"
        super().__init__(message)


class NUSNotConnectedError(NUSStateError):
    """No BLE central is connected, so data cannot be sent."""

    def __init__(self, message=None):
        if message is None:
            message = "no BLE central is connected"
        super().__init__(message)


class NUSNotifyNotSubscribedError(NUSNotConnectedError):
    """A central is connected but has not subscribed to notifications on TX.

    Raised by :meth:`nus_server.NUSServer.write` when the backend can prove
    that no central listens on the TX characteristic.  Documented per backend:
    MicroPython cannot observe subscriptions and therefore never raises this.
    """

    def __init__(self, message=None):
        if message is None:
            message = (
                "the connected central has not subscribed to the NUS TX "
                "characteristic, so notifications cannot be delivered"
            )
        super().__init__(message)


class NUSBackendUnavailableError(NUSError):
    """The BLE backend for this platform/runtime is missing or unusable."""


class NUSUnsupportedRuntimeError(NUSError):
    """The runtime (firmware version, interpreter) is not supported."""
