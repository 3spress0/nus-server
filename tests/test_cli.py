"""Tests for the ``nus-server`` command line installer (no hardware needed)."""

import os
import re
import subprocess
import sys

import pytest

from nus_server import cli


class FakeTransport:
    """Minimal stand-in for ``mpremote.transport.Transport``."""

    def __init__(self, files=None, dirs=None):
        self.files = dict(files or {})
        self.dirs = set(dirs or ("/", "/lib"))
        self.raw = False
        self.closed = False
        self.mkdirs = []
        self.sys_path = ["", ".frozen", "/lib", "/"]

    # -- mpremote compatible surface ---------------------------------------
    def enter_raw_repl(self, soft_reset=True):
        self.raw = True

    def exit_raw_repl(self):
        self.raw = False

    def close(self):
        self.closed = True

    def eval(self, expression):
        if expression == "sys.path" or expression.endswith("'sys').path"):
            return list(self.sys_path)
        match = re.search(r"stat\((['\"])(.*?)\1\)", expression)
        if match:
            path = match.group(2)
            return path in self.dirs or path in self.files
        if "implementation.version" in expression:
            return (1, 29, 0)
        if "__version__" in expression:
            return "0.1.0"
        return None

    def exec(self, command, data_consumer=None):
        return None

    def fs_mkdir(self, path):
        self.mkdirs.append(path)
        self.dirs.add(path)

    def fs_listdir(self, path=""):
        if path.rstrip("/") not in self.dirs:
            raise OSError(2, "ENOENT")
        entries = []
        prefix = path.rstrip("/") + "/"
        for name in sorted(self.files):
            if name.startswith(prefix):
                rest = name[len(prefix) :]
                if "/" in rest:
                    continue
                entries.append(
                    type(
                        "DirEntry",
                        (),
                        {"name": rest, "st_size": len(self.files[name]), "st_mode": 0},
                    )()
                )
        return entries

    def fs_writefile(self, dest, data, chunk_size=256, progress_callback=None):
        self.files[dest] = bytes(data)

    def fs_readfile(self, src, chunk_size=256, progress_callback=None):
        try:
            return self.files[src]
        except KeyError:
            raise OSError(2, "ENOENT") from None

    def fs_hashfile(self, path, algo, chunk_size=256):
        import hashlib

        return hashlib.new(algo, self.files[path]).digest()

    def fs_rmfile(self, path):
        del self.files[path]

    def fs_rmdir(self, path):
        self.dirs.discard(path)


@pytest.fixture
def device(monkeypatch):
    transport = FakeTransport()
    monkeypatch.setattr(cli, "open_device", lambda port=None: transport)
    return transport


class TestPackagingHelpers:
    def test_every_declared_file_exists(self):
        paths = cli.micropython_file_paths()
        names = sorted(os.path.basename(path) for path in paths)
        assert names == sorted(cli.MICROPYTHON_FILES)

    def test_no_desktop_backend_is_shipped_to_the_device(self):
        for name in cli.MICROPYTHON_FILES:
            assert "desktop" not in name
            assert name != "cli.py"
            assert name != "_desktop_bless.py"
            assert name != "_desktop_windows.py"

    def test_device_paths(self):
        assert cli._device_path("/lib", "__init__.py") == "/lib/nus_server/__init__.py"
        assert cli._device_path("", "x.py") == "nus_server/x.py"
        assert cli._device_path("/lib/", "x.py") == "/lib/nus_server/x.py"


class TestInstall:
    def test_install_copies_every_file_and_verifies(self, device, capsys):
        assert cli.main(["install", "--port", "COM3"]) == 0
        assert len(device.files) == len(cli.MICROPYTHON_FILES)
        for name in cli.MICROPYTHON_FILES:
            assert "/lib/nus_server/" + name in device.files
        assert "/lib/nus_server" in device.dirs
        assert device.closed is True
        out = capsys.readouterr().out
        assert "verified" in out

    def test_unrelated_files_are_preserved(self, device):
        device.files["/main.py"] = b"print('hi')\n"
        device.files["/lib/other/keep.py"] = b"x = 1\n"
        assert cli.main(["install", "--port", "COM3"]) == 0
        assert device.files["/main.py"] == b"print('hi')\n"
        assert device.files["/lib/other/keep.py"] == b"x = 1\n"

    def test_no_verify_skips_the_readback(self, device, monkeypatch, capsys):
        calls = []
        monkeypatch.setattr(cli, "_verify_install", lambda *a: calls.append(a))
        assert cli.main(["install", "--no-verify"]) == 0
        assert calls == []

    def test_custom_target_is_used_when_it_is_importable(self, device):
        device.sys_path = ["", "/lib", "/app/lib"]
        device.dirs.add("/app/lib")
        assert cli.main(["install", "--target", "/app/lib"]) == 0
        assert "/app/lib/nus_server/__init__.py" in device.files

    def test_non_importable_target_falls_back_to_lib(self, device, capsys):
        assert cli.main(["install", "--target", "/nowhere"]) == 0
        assert "/lib/nus_server/__init__.py" in device.files
        assert "not on the device's sys.path" in capsys.readouterr().out

    def test_target_defaults_to_the_device_lib_path(self, device):
        device.sys_path = ["", "/flash/lib", "/"]
        assert cli.main(["install"]) == 0
        assert "/flash/lib/nus_server/__init__.py" in device.files

    def test_connect_failure_is_reported_without_traceback(self, monkeypatch, capsys):
        def fail(port=None):
            raise RuntimeError("no device found")

        monkeypatch.setattr(cli, "open_device", fail)
        assert cli.main(["install"]) == 1
        err = capsys.readouterr().err
        assert "no device found" in err
        assert "Traceback" not in err

    def test_transfer_failure_is_reported(self, device, monkeypatch, capsys):
        def boom(dest, data, **kwargs):
            raise OSError(28, "ENOSPC")

        monkeypatch.setattr(device, "fs_writefile", boom)
        assert cli.main(["install"]) == 1
        assert "ENOSPC" in capsys.readouterr().err
        assert device.closed is True

    def test_verification_failure_is_reported(self, device, monkeypatch, capsys):
        def corrupt(dest, data, **kwargs):
            device.files[dest] = b"corrupted"

        monkeypatch.setattr(device, "fs_writefile", corrupt)
        assert cli.main(["install"]) == 1
        assert "verification failed" in capsys.readouterr().err


class TestUninstall:
    def test_uninstall_removes_only_package_files(self, device):
        assert cli.main(["install"]) == 0
        device.files["/main.py"] = b"app\n"
        assert cli.main(["uninstall", "--yes"]) == 0
        assert device.files == {"/main.py": b"app\n"}
        assert "/lib/nus_server" not in device.dirs

    def test_uninstall_keeps_user_files_in_the_package_dir(self, device, capsys):
        """Review finding: uninstall must not wipe the whole directory."""
        assert cli.main(["install"]) == 0
        device.files["/lib/nus_server/notes.txt"] = b"mine\n"
        device.files["/lib/nus_server/__pycache__/x.pyc"] = b"\x00"
        assert cli.main(["uninstall", "--yes"]) == 0
        out = capsys.readouterr().out
        assert device.files["/lib/nus_server/notes.txt"] == b"mine\n"
        assert device.files["/lib/nus_server/__pycache__/x.pyc"] == b"\x00"
        for name in cli.MICROPYTHON_FILES:
            assert "/lib/nus_server/" + name not in device.files
        assert "left untouched" in out
        assert "/lib/nus_server" in device.dirs, "directory kept because it is not empty"

    def test_uninstall_when_not_installed(self, device, capsys):
        assert cli.main(["uninstall", "--yes"]) == 0
        assert "not installed" in capsys.readouterr().out

    def test_uninstall_is_idempotent(self, device):
        cli.main(["install"])
        assert cli.main(["uninstall", "--yes"]) == 0
        assert cli.main(["uninstall", "--yes"]) == 0


class TestStatus:
    def test_status_before_install(self, device, capsys):
        assert cli.main(["status"]) == 0
        out = capsys.readouterr().out
        assert "not installed" in out
        assert "MicroPython (1, 29, 0)" in out

    def test_status_after_install(self, device, capsys):
        cli.main(["install"])
        assert cli.main(["status"]) == 0
        out = capsys.readouterr().out
        assert "__init__.py" in out
        assert "0.1.0" in out


class TestOtherCommands:
    def test_mip_prints_the_github_package_url(self, capsys):
        assert cli.main(["mip"]) == 0
        out = capsys.readouterr().out
        assert "github:3spress0/nus-server" in out

    def test_version(self, capsys):
        assert cli.main(["version"]) == 0
        out = capsys.readouterr().out
        assert "micropython-nus-server 0.1.0" in out

    def test_no_command_prints_help(self, capsys):
        assert cli.main([]) == 2
        assert "usage: nus-server" in capsys.readouterr().out

    def test_console_script_entry_point(self):
        # The documented command must be runnable as a module as well.
        result = subprocess.run(
            [sys.executable, "-m", "nus_server", "version"],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": os.path.join("src")},
        )
        assert result.returncode == 0
        assert "micropython-nus-server" in result.stdout
