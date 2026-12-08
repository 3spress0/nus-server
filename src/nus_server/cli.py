"""Command line utility: ``nus-server``.

Commands
--------
``nus-server install [--port PORT] [--target DIR] [--no-verify]``
    Copy the MicroPython part of this package to a Pico W over USB.

``nus-server uninstall [--port PORT] [--target DIR] [--yes]``
    Remove *only* the files installed by this package.

``nus-server status [--port PORT]``
    Show which MicroPython files are present on the device.

``nus-server mip``
    Print the command that installs the package with MIP instead of USB.

``nus-server version``
    Print the package version and the runtime information.

The USB transfer is done with ``mpremote`` (a declared dependency) using its
stable ``SerialTransport`` API, so no shell quoting or temporary scripts are
involved.  Files are written into ``/lib`` -- or another directory that is on
``sys.path`` of the device -- and nothing outside that package directory is
touched.
"""

import argparse
import os
import sys

from ._common import __version__

PACKAGE_DIR_NAME = "nus_server"
DEFAULT_TARGET = "/lib"

#: Every file of the MicroPython component, relative to the package directory.
MICROPYTHON_FILES = (
    "__init__.py",
    "_common.py",
    "_core.py",
    "_errors.py",
    "_micropython.py",
    "_runtime.py",
    "_stream.py",
)

_EXIT_OK = 0
_EXIT_ERROR = 1
_EXIT_USAGE = 2


# ------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------
def _package_dir():
    return os.path.dirname(os.path.abspath(__file__))


def micropython_file_paths():
    """Absolute paths of the files that belong on the device, in copy order."""
    base = _package_dir()
    paths = []
    for name in MICROPYTHON_FILES:
        path = os.path.join(base, name)
        if not os.path.isfile(path):
            raise FileNotFoundError(
                "packaging error: %s is missing from the installed package" % (path,)
            )
        paths.append(path)
    return paths


def _device_path(target, name):
    target = target.rstrip("/") or ""
    if not target:
        return "%s/%s" % (PACKAGE_DIR_NAME, name)
    return "%s/%s/%s" % (target, PACKAGE_DIR_NAME, name)


def _ensure_device_dir(transport, path):
    """Create *path* (recursively) on the device; ignore "already exists"."""
    if not path or path == "/":
        return
    parts = [part for part in path.split("/") if part]
    current = ""
    for part in parts:
        current = current + "/" + part
        try:
            exists = transport.eval("__import__('os').stat(%r)[0] & 0x4000" % (current,))
        except Exception:  # noqa: BLE001 - stat failed => treat as missing
            exists = False
        if not exists:
            try:
                transport.fs_mkdir(current)
            except Exception:  # noqa: BLE001 - raced or already there
                pass


def _ask_yes_no(question, default=False):
    if not sys.stdin.isatty():
        return default
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        answer = input(question + suffix).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return default
    if not answer:
        return default
    return answer in ("y", "yes")


# ------------------------------------------------------------------------------
# Device plumbing
# ------------------------------------------------------------------------------
def open_device(port=None):
    """Open a raw-REPL connection to a MicroPython device via mpremote."""
    try:
        from mpremote.transport_serial import SerialTransport
    except Exception as exc:  # noqa: BLE001 - missing or incompatible mpremote
        raise RuntimeError(
            "the USB installer needs 'mpremote' (pip install mpremote): %s" % (exc,)
        ) from exc

    device = port or "auto"
    if device in ("auto", "list"):
        device = _autodetect_port()
    try:
        transport = SerialTransport(device, baudrate=115200)
    except Exception as exc:  # noqa: BLE001 - serial errors are generic
        raise RuntimeError(_connect_error_message(port or "auto", exc)) from exc
    transport.enter_raw_repl()
    return transport


def _autodetect_port():
    try:
        import serial.tools.list_ports as list_ports
    except Exception as exc:  # noqa: BLE001 - pyserial is an mpremote dependency
        raise RuntimeError(
            "could not detect a serial port (pyserial is missing: %s). "
            "Pass --port explicitly." % (exc,)
        ) from exc
    candidates = []
    for info in sorted(list_ports.comports()):
        vid = getattr(info, "vid", None)
        pid = getattr(info, "pid", None)
        if vid is None or pid is None:
            continue
        # Raspberry Pi: 0x2E8A.  Also accept any CDC device so that Pico-like
        # boards from other vendors work too.
        if vid == 0x2E8A or getattr(info, "product", "") in (
            "Board in FS mode",
            "MicroPython Board in FS mode",
        ):
            candidates.insert(0, info.device)
        else:
            candidates.append(info.device)
    if not candidates:
        raise RuntimeError(
            "no MicroPython device found on USB. Connect the Pico W, check the "
            "cable (data, not charge-only) or pass --port COM3 / /dev/ttyACM0."
        )
    return candidates[0]


def _connect_error_message(port, exc):
    text = str(exc)
    hint = "Is the Pico connected, not in BOOTSEL mode, and not in use by Thonny?"
    if sys.platform == "win32":
        hint += " On Windows the port looks like COM3, COM4, ..."
    elif sys.platform == "darwin":
        hint += " On macOS it looks like /dev/tty.usbmodem1101."
    else:
        hint += " On Linux it looks like /dev/ttyACM0 (add yourself to the dialout group)."
    return "could not open %r: %s\n%s" % (port, text, hint)


def _close_quietly(transport):
    if transport is None:
        return
    try:
        transport.exit_raw_repl()
    except Exception:  # noqa: BLE001 - device may be gone
        pass
    try:
        transport.close()
    except Exception:  # noqa: BLE001
        pass


def _device_lib_paths(transport):
    """Directories that are on the device's ``sys.path`` and writable."""
    try:
        paths = transport.eval("__import__('sys').path")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("could not read sys.path from the device: %s" % (exc,)) from exc
    usable = []
    for path in paths:
        if not isinstance(path, str):
            continue
        if path.startswith("/rom"):
            continue
        if path in ("", "."):
            continue
        usable.append(path.rstrip("/"))
    return usable


def _resolve_target(transport, target):
    """Turn ``--target`` into a device directory that is importable."""
    if target:
        resolved = target.rstrip("/") or "/"
        if not any(
            resolved == path or path.startswith(resolved + "/")
            for path in _device_lib_paths(transport)
        ):
            # Not importable as-is: /lib usually is, so place it there instead.
            print(
                "warning: %s is not on the device's sys.path; installing to %s instead"
                % (resolved, DEFAULT_TARGET)
            )
            return DEFAULT_TARGET
        return resolved
    lib_paths = [path for path in _device_lib_paths(transport) if path.endswith("/lib")]
    if lib_paths:
        return lib_paths[0]
    return DEFAULT_TARGET


# ------------------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------------------
def cmd_install(args):
    transport = None
    try:
        paths = micropython_file_paths()
        print("opening device %s ..." % (args.port or "auto",))
        transport = open_device(args.port)
        target = _resolve_target(transport, args.target)
        package_dir = "%s/%s" % (target.rstrip("/"), PACKAGE_DIR_NAME)

        print("installing to %s on the device" % (package_dir,))
        _ensure_device_dir(transport, package_dir)
        for path in paths:
            name = os.path.basename(path)
            with open(path, "rb") as handle:
                data = handle.read()
            destination = _device_path(target, name)
            print("  %-16s -> %s (%d bytes)" % (name, destination, len(data)))
            transport.fs_writefile(destination, data)

        if not args.no_verify:
            _verify_install(transport, target, paths)
        print(
            "\nInstalled. On the Pico, import it with:\n"
            "    from nus_server import NUSServer\n"
            "Run your application with:\n"
            "    mpremote connect %s run main.py" % (args.port or "auto",)
        )
        return _EXIT_OK
    except Exception as exc:  # noqa: BLE001 - report, do not traceback
        print("error: %s" % (exc,), file=sys.stderr)
        return _EXIT_ERROR
    finally:
        _close_quietly(transport)


def _verify_install(transport, target, paths):
    """Re-read every file and compare it with the local copy."""
    print("verifying ...")
    import hashlib

    for path in paths:
        name = os.path.basename(path)
        device_path = _device_path(target, name)
        with open(path, "rb") as handle:
            expected = hashlib.sha256(handle.read()).digest()
        try:
            actual = (
                transport.fs_hashfile(device_path, "sha256")
                if hasattr(transport, "fs_hashfile")
                else None
            )
        except Exception:  # noqa: BLE001 - fall back to a size check
            actual = None
        if actual is None:
            remote = transport.fs_readfile(device_path)
            actual = hashlib.sha256(bytes(remote)).digest()
        elif isinstance(actual, str):  # older mpremote returned a hex digest
            actual = bytes.fromhex(actual)
        if actual != expected:
            raise RuntimeError("verification failed for %s (checksum mismatch)" % (device_path,))
    print("  all %d files verified" % (len(paths),))


def cmd_uninstall(args):
    transport = None
    try:
        transport = open_device(args.port)
        target = _resolve_target(transport, args.target)
        package_dir = "%s/%s" % (target.rstrip("/"), PACKAGE_DIR_NAME)
        try:
            entries = transport.fs_listdir(package_dir)
        except Exception:  # noqa: BLE001 - not installed
            print("%s is not installed on this device" % (package_dir,))
            return _EXIT_OK
        present = sorted(entry.name for entry in entries)
        # Only ever delete files this package installed.  Anything else in the
        # package directory (a stray ``__pycache__``, notes, a patched module)
        # belongs to the user and is reported, never removed.
        names = [name for name in present if name in MICROPYTHON_FILES]
        unknown = [name for name in present if name not in MICROPYTHON_FILES]
        if not names:
            print("no files installed by nus-server were found in %s" % (package_dir,))
            if unknown:
                print("left untouched: %s" % (", ".join(unknown),))
            return _EXIT_OK
        print("the following files will be removed from %s:" % (package_dir,))
        for name in names:
            print("  %s" % (name,))
        if unknown:
            print("left untouched (not installed by nus-server): %s" % (", ".join(unknown),))
        if not args.yes and not _ask_yes_no("remove them?"):
            print("aborted; nothing was removed")
            return _EXIT_OK
        remaining = list(unknown)
        for name in names:
            try:
                transport.fs_rmfile("%s/%s" % (package_dir, name))
            except Exception as exc:  # noqa: BLE001 - report and keep going
                print("warning: could not remove %s: %s" % (name, exc), file=sys.stderr)
                remaining.append(name)
        removed = len(names) - len([n for n in remaining if n in names])
        if not remaining:
            try:
                transport.fs_rmdir(package_dir)
            except Exception:  # noqa: BLE001 - not empty or unsupported
                pass
        print("removed %d file(s)" % (removed,))
        if remaining:
            print("%d file(s) left in place: %s" % (len(remaining), ", ".join(sorted(remaining))))
        return _EXIT_OK
    except Exception as exc:  # noqa: BLE001
        print("error: %s" % (exc,), file=sys.stderr)
        return _EXIT_ERROR
    finally:
        _close_quietly(transport)


def cmd_status(args):
    transport = None
    try:
        transport = open_device(args.port)
        target = _resolve_target(transport, args.target)
        package_dir = "%s/%s" % (target.rstrip("/"), PACKAGE_DIR_NAME)
        print("device: %s" % (args.port or "auto",))
        try:
            version = transport.eval("__import__('sys').implementation.version")
        except Exception:  # noqa: BLE001
            version = "unknown"
        print("firmware: MicroPython %s" % (version,))
        try:
            entries = transport.fs_listdir(package_dir)
        except Exception:  # noqa: BLE001 - not installed
            print("nus_server: not installed in %s" % (target,))
            return _EXIT_OK
        print("nus_server in %s:" % (target,))
        for entry in sorted(entries, key=lambda item: item.name):
            print("  %-16s %d bytes" % (entry.name, entry.st_size))
        try:
            installed = transport.eval(
                "getattr(__import__('nus_server'), '__version__', 'unknown')"
            )
            print("installed version: %s" % (installed,))
        except Exception as exc:  # noqa: BLE001
            print("installed version: unknown (%s)" % (exc,))
        return _EXIT_OK
    except Exception as exc:  # noqa: BLE001
        print("error: %s" % (exc,), file=sys.stderr)
        return _EXIT_ERROR
    finally:
        _close_quietly(transport)


def cmd_mip(args):
    print("Install the MicroPython component with MIP:")
    print()
    print("  mpremote connect %s mip install github:3spress0/nus-server" % (args.port or "COM3",))
    print()
    print("or from the device REPL (needs network access on the Pico):")
    print()
    print("  import mip")
    print('  mip.install("github:3spress0/nus-server")')
    return _EXIT_OK


def cmd_version(args):
    from ._runtime import platform_label

    print("micropython-nus-server %s" % (__version__,))
    print("runtime: %s" % (platform_label(),))
    try:
        from ._runtime import backend_name

        print("backend: %s" % (backend_name(),))
    except Exception as exc:  # noqa: BLE001
        print("backend: unavailable (%s)" % (exc,))
    return _EXIT_OK


# ------------------------------------------------------------------------------
# Argument parsing
# ------------------------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(
        prog="nus-server",
        description=(
            "Install the MicroPython Nordic UART Service server onto a "
            "Raspberry Pi Pico W / WH, and inspect the installation."
        ),
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = parser.add_subparsers(dest="command")

    install = sub.add_parser("install", help="copy the MicroPython files to a device")
    install.add_argument("-p", "--port", help="serial port (default: auto-detect)")
    install.add_argument("-t", "--target", help="device directory to install into (default: /lib)")
    install.add_argument("--no-verify", action="store_true", help="skip the read-back verification")
    install.set_defaults(func=cmd_install)

    uninstall = sub.add_parser("uninstall", help="remove the files from a device")
    uninstall.add_argument("-p", "--port", help="serial port (default: auto-detect)")
    uninstall.add_argument("-t", "--target", help="device directory")
    uninstall.add_argument("-y", "--yes", action="store_true", help="do not ask")
    uninstall.set_defaults(func=cmd_uninstall)

    status = sub.add_parser("status", help="show the installation state")
    status.add_argument("-p", "--port", help="serial port (default: auto-detect)")
    status.add_argument("-t", "--target", help="device directory")
    status.set_defaults(func=cmd_status)

    mip = sub.add_parser("mip", help="print the equivalent MIP install command")
    mip.add_argument("-p", "--port", help="serial port")
    mip.set_defaults(func=cmd_mip)

    version = sub.add_parser("version", help="print version information")
    version.set_defaults(func=cmd_version)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return _EXIT_USAGE
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
