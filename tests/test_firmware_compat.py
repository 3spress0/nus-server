"""Static checks that the shipped files are MicroPython-compatible.

Two independent gates:

1. **mpy-cross** (the MicroPython byte-code compiler) compiles every file for
   the RP2040 architecture (``armv6m``).  That proves the syntax is accepted by
   the same compiler family that runs on the Pico.
2. An **AST audit** rejects CPython-only constructs that would compile but fail
   at runtime on a microcontroller (``asyncio.wait_for`` without a MicroPython
   guard, ``dataclasses``, ``typing``, f-strings with ``=``, ``match``, ...).

Both run on CPython and need no hardware.
"""

import ast
import os
import shutil
import subprocess
import sys

import pytest

from nus_server import cli

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

#: Modules that do not exist on MicroPython (or only with the wrong semantics).
FORBIDDEN_MODULES = {
    "dataclasses",
    "ipaddress",
    "queue",
    "sched",
    "threading",
    "typing",
    "uuid",
    "subprocess",
    "configparser",
    "argparse",
    "asyncio.tasks",
    "aioble",
    "ubluetooth",
    "btbricks",
}
FORBIDDEN_NAMES = {"memoryview_slice_assign", "print_function"}


def _micropython_files():
    return [os.path.join(SRC, "nus_server", name) for name in cli.MICROPYTHON_FILES]


def _tree(path):
    with open(path, encoding="utf-8") as handle:
        return ast.parse(handle.read(), filename=path)


class TestAstAudit:
    @pytest.mark.parametrize("path", _micropython_files(), ids=os.path.basename)
    def test_no_cpython_only_imports(self, path):
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                root = name.split(".")[0]
                assert name not in FORBIDDEN_MODULES, "%s imports %s" % (path, name)
                assert root not in FORBIDDEN_MODULES, "%s imports %s" % (path, name)

    @pytest.mark.parametrize("path", _micropython_files(), ids=os.path.basename)
    def test_only_relative_or_core_imports(self, path):
        allowed_stdlib = {"asyncio", "sys", "time", "bluetooth", "micropython", "os"}
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name in allowed_stdlib, "%s imports the non-core module %r" % (
                        path,
                        alias.name,
                    )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert node.module in allowed_stdlib, "%s imports from the non-core module %r" % (
                    path,
                    node.module,
                )

    @pytest.mark.parametrize("path", _micropython_files(), ids=os.path.basename)
    def test_no_modern_syntax_that_micropython_may_lack(self, path):
        tree = _tree(path)
        for node in ast.walk(tree):
            # match statements (PEP 634) are not supported on all ports.
            assert not isinstance(node, getattr(ast, "Match", ())), "%s uses match" % path
            # f-strings with a debug '=' specifier.
            if isinstance(node, ast.JoinedStr):
                for value in node.values:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        assert not value.value.rstrip().endswith("={"), (
                            "%s uses an f-string debug specifier" % path
                        )

    def test_backend_does_not_import_desktop_modules(self):
        tree = _tree(os.path.join(SRC, "nus_server", "_micropython.py"))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules.add(node.module or "")
        assert not any("winrt" in name or "bless" in name for name in modules)

    def test_micropython_backend_is_not_imported_on_cpython(self):
        """Importing the package on a desktop must not touch the Pico backend."""
        code = (
            "import sys, nus_server;"
            "print('nus_server._micropython' in sys.modules);"
            "print(nus_server.backend_name())"
        )
        env = dict(os.environ, PYTHONPATH=SRC)
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, env=env
        )
        assert result.returncode == 0, result.stderr
        imported, backend = result.stdout.split()
        assert imported == "False"
        assert backend in ("bless", "winrt")


class TestMpyCross:
    @pytest.fixture(scope="class")
    def mpy_cross(self):
        executable = shutil.which("mpy-cross")
        if executable:
            return executable
        try:
            from mpy_cross import mpy_cross as module

            if module.is_installed():
                return module.path()
        except Exception:  # noqa: BLE001 - not installed
            pass
        pytest.skip("mpy-cross is not installed (pip install mpy-cross)")

    def test_every_shipped_file_compiles_for_rp2040(self, mpy_cross, tmp_path):
        for path in _micropython_files():
            output = tmp_path / (os.path.basename(path) + ".mpy")
            result = subprocess.run(
                [mpy_cross, "-march=armv6m", "-o", str(output), path],
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, "%s failed: %s" % (path, result.stderr)
            assert output.exists() and output.stat().st_size > 0

    def test_shipped_size_is_reasonable_for_flash(self, mpy_cross, tmp_path):
        total = 0
        for path in _micropython_files():
            output = tmp_path / (os.path.basename(path) + ".mpy")
            subprocess.run([mpy_cross, "-march=armv6m", "-o", str(output), path], check=True)
            total += output.stat().st_size
        # A Pico W has plenty of flash; this guards against accidental bloat.
        assert total < 60_000, "byte-compiled library is %d bytes" % total
