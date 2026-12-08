"""Packaging invariants: PyPI wheel, sdist and the MIP manifest must agree.

No network access and no build step: the files are inspected where they live.
"""

import json
import os
import re
import tarfile
import zipfile

import pytest

from nus_server import _common, cli

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")


class TestMipManifest:
    @pytest.fixture(scope="class")
    def manifest(self):
        with open(os.path.join(ROOT, "package.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_is_valid_json_with_version_and_urls(self, manifest):
        assert manifest["version"] == _common.__version__
        assert isinstance(manifest["urls"], list) and manifest["urls"]
        assert manifest.get("deps") == []

    def test_installs_exactly_the_micropython_files(self, manifest):
        destinations = [entry[0] for entry in manifest["urls"]]
        assert len(destinations) == len(set(destinations)), "duplicate destination"
        expected = {"nus_server/" + name for name in cli.MICROPYTHON_FILES}
        assert set(destinations) == expected

    def test_sources_exist_and_use_forward_slashes(self, manifest):
        for destination, source in manifest["urls"]:
            assert "\\" not in source, "MIP requires forward slashes: %r" % (source,)
            assert os.path.isfile(os.path.join(ROOT, source)), source
            assert source.split("/")[-1] == destination.split("/")[-1]

    def test_manifest_never_installs_desktop_code(self, manifest):
        for destination, _source in manifest["urls"]:
            assert "desktop" not in destination
            assert not destination.endswith("cli.py")
            assert not destination.endswith("__main__.py")


class TestCliFileList:
    def test_matches_the_manifest(self):
        with open(os.path.join(ROOT, "package.json"), encoding="utf-8") as handle:
            manifest = json.load(handle)
        manifest_names = sorted(entry[0].split("/", 1)[1] for entry in manifest["urls"])
        assert sorted(cli.MICROPYTHON_FILES) == manifest_names

    def test_every_file_is_importable_on_micropython(self):
        """Every shipped module must be reachable from the package __init__."""
        import ast

        needed = set()
        for name in cli.MICROPYTHON_FILES:
            path = os.path.join(SRC, "nus_server", name)
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                    needed.add(node.module + ".py")
        shipped = set(cli.MICROPYTHON_FILES)
        assert needed <= shipped, "modules missing from the manifest: %s" % (
            needed - shipped,
        )


class TestVersionConsistency:
    def test_pyproject_version_matches_module(self):
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as handle:
            text = handle.read()
        version = re.search(r'^version = "([^"]+)"', text, re.MULTILINE).group(1)
        assert version == _common.__version__

    def test_changelog_mentions_the_version(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as handle:
            text = handle.read()
        assert "## [%s]" % (_common.__version__,) in text

    def test_readme_exists_and_documents_the_api(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
            text = handle.read()
        for needle in (
            "from nus_server import NUSServer",
            "GattServiceProvider",
            "Bless",
            "nus-client",
            "6E400001-B5A3-F393-E0A9-E50E24DCCA9E",
            "Known limitations",
            "MIT",
        ):
            assert needle in text, needle


ARCHIVE = os.path.join(ROOT, "dist")


@pytest.mark.skipif(
    not os.path.isdir(ARCHIVE) or not os.listdir(ARCHIVE),
    reason="run `python -m build` first (checked in CI)",
)
class TestBuiltArchives:
    @pytest.fixture(scope="class")
    def wheel(self):
        from glob import glob

        wheels = glob(os.path.join(ARCHIVE, "*.whl"))
        if not wheels:
            pytest.skip("no wheel built")
        return zipfile.ZipFile(wheels[0])

    def test_wheel_has_the_whole_package(self, wheel):
        names = set(wheel.namelist())
        for name in cli.MICROPYTHON_FILES:
            assert "nus_server/" + name in names
        assert "nus_server/cli.py" in names
        assert "nus_server/_desktop_bless.py" in names
        assert "nus_server/_desktop_windows.py" in names

    def test_wheel_declares_the_console_script(self, wheel):
        name = [n for n in wheel.namelist() if n.endswith("entry_points.txt")][0]
        assert b"nus-server = nus_server.cli:main" in wheel.read(name)

    def test_wheel_metadata(self, wheel):
        name = [n for n in wheel.namelist() if n.endswith("METADATA")][0]
        meta = wheel.read(name).decode()
        assert "Name: micropython-nus-server" in meta
        assert "Requires-Dist: mpremote" in meta
        assert re.search(r"^License-Expression: MIT$|^License: MIT$", meta, re.M)

    def test_sdist_contains_sources_manifest_and_license(self):
        from glob import glob

        sdists = glob(os.path.join(ARCHIVE, "*.tar.gz"))
        if not sdists:
            pytest.skip("no sdist built")
        with tarfile.open(sdists[0]) as archive:
            names = archive.getnames()
        joined = "\n".join(names)
        assert "/src/nus_server/_micropython.py" in joined
        assert "/package.json" in joined
        assert any(name.endswith("/LICENSE") for name in names)
        assert any(name.endswith("/README.md") for name in names)
