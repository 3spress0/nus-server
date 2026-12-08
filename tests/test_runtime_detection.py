"""Tests for runtime/platform detection and backend selection."""

import sys

import pytest

import nus_server
from nus_server import _desktop_bless, _desktop_windows, _runtime


@pytest.fixture(autouse=True)
def reset_detection(monkeypatch):
    """Make sure every test starts from an undetected runtime."""
    monkeypatch.setattr(_runtime, "_IS_MICROPYTHON", None)
    monkeypatch.setattr(_runtime, "_BACKEND", None)
    yield
    monkeypatch.setattr(_runtime, "_IS_MICROPYTHON", None)
    monkeypatch.setattr(_runtime, "_BACKEND", None)


class _FakeImplementation:
    name = "micropython"
    cache_tag = "mpy-1.29"
    version = (1, 29, 0)


def test_cpython_is_detected():
    assert nus_server.is_micropython() is False


def test_micropython_is_detected(monkeypatch):
    monkeypatch.setattr(_runtime.sys, "implementation", _FakeImplementation())
    assert nus_server.is_micropython() is True


def test_detection_is_cached(monkeypatch):
    monkeypatch.setattr(_runtime.sys, "implementation", _FakeImplementation())
    assert _runtime.is_micropython() is True
    monkeypatch.setattr(_runtime.sys, "implementation", sys.implementation)
    # The cached answer is still used.
    assert _runtime.is_micropython() is True


def test_linux_selects_bless():
    if sys.platform.startswith("linux"):
        assert nus_server.resolve_backend() is _desktop_bless
        assert nus_server.backend_name() == "bless"


def test_macos_selects_bless(monkeypatch):
    monkeypatch.setattr(_runtime.sys, "platform", "darwin")
    assert nus_server.resolve_backend() is _desktop_bless


def test_windows_selects_winrt(monkeypatch):
    monkeypatch.setattr(_runtime.sys, "platform", "win32")
    assert nus_server.resolve_backend() is _desktop_windows
    assert nus_server.backend_name() == "winrt"


def test_micropython_selects_the_pico_backend(monkeypatch):
    bluetooth = type(sys)("bluetooth")
    bluetooth.UUID = lambda value: value
    bluetooth.BLE = type("BLE", (), {})
    micropython = type(sys)("micropython")
    micropython.const = lambda value: value
    monkeypatch.setitem(sys.modules, "bluetooth", bluetooth)
    monkeypatch.setitem(sys.modules, "micropython", micropython)
    monkeypatch.setattr(_runtime.sys, "implementation", _FakeImplementation())
    backend = nus_server.resolve_backend()
    assert backend.NUSServer.BACKEND_NAME == "micropython"


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(_runtime.sys, "platform", "emscripten")
    with pytest.raises(nus_server.NUSUnsupportedRuntimeError):
        nus_server.resolve_backend()


def test_platform_label_mentions_the_os():
    label = nus_server.platform_label()
    assert "CPython" in label
    assert sys.platform in label


def test_public_class_proxies_backend_attributes():
    # Class-level constants must be readable without instantiating the server.
    assert nus_server.NUSServer.NUS_SERVICE_UUID == nus_server.NUS_SERVICE_UUID
    assert nus_server.NUSServer.__name__ == "NUSServer"


def test_public_class_is_instantiable_on_this_platform():
    server = nus_server.NUSServer(name="proxy")
    assert server.name == "proxy"
    assert isinstance(server, nus_server.resolve_backend().NUSServer)
    from nus_server import _core

    assert isinstance(server, _core.NUSServer)


def test_all_public_names_are_importable():
    for name in nus_server.__all__:
        assert hasattr(nus_server, name), name
