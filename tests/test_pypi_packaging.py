"""Tests for PyPI wheel/sdist packaging and CLI entrypoints."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from argparse import Namespace
from pathlib import Path
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPI_BUILDER_PATH = REPO_ROOT / "deploy" / "packaging" / "pypi" / "build_pypi_packages.py"
PUBLIC_PYPI_BUILDER_PATH = REPO_ROOT / "deploy" / "packaging" / "pypi" / "build_public_pypi_bundle.py"

SPEC = importlib.util.spec_from_file_location("build_pypi_packages", PYPI_BUILDER_PATH)
PYPI_BUILDER = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(PYPI_BUILDER)

PUB_SPEC = importlib.util.spec_from_file_location("build_public_pypi_bundle", PUBLIC_PYPI_BUILDER_PATH)
PUBLIC_PYPI_BUILDER = importlib.util.module_from_spec(PUB_SPEC)
assert PUB_SPEC and PUB_SPEC.loader
PUB_SPEC.loader.exec_module(PUBLIC_PYPI_BUILDER)


class PyPIPackagingTests(unittest.TestCase):
    def test_all_13_packages_build_clean_wheels_and_sdists(self) -> None:
        with tempfile.TemporaryDirectory(prefix=".test-pypi-") as tmp:
            out_dir = Path(tmp) / "pypi"
            args = Namespace(
                package=None,
                source_revision="a" * 40,
                output_dir=str(out_dir),
                force=False,
            )
            manifest = PYPI_BUILDER.build_all(args)
            self.assertEqual(manifest["package_count"], 13)
            self.assertTrue((out_dir / "SHA256SUMS").is_file())
            self.assertTrue((out_dir / "release.json").is_file())

            wheels = list(out_dir.glob("*.whl"))
            sdists = list(out_dir.glob("*.tar.gz"))
            self.assertEqual(len(wheels), 13)
            self.assertEqual(len(sdists), 13)

            # Ensure caller_sms wheel includes caller_sms/backend/
            (sms_wheel,) = out_dir.glob("caller_sms-*.whl")
            with zipfile.ZipFile(sms_wheel, "r") as zf:
                self.assertIn("caller_sms/backend/twilio.py", zf.namelist())
                self.assertIn("caller_sms/backend/rust_on_premise.py", zf.namelist())

            # Ensure py_phone_caller_ui wheel includes blueprints and templates
            (ui_wheel,) = out_dir.glob("py_phone_caller_ui-*.whl")
            with zipfile.ZipFile(ui_wheel, "r") as zf:
                names = zf.namelist()
                self.assertIn("py_phone_caller_ui/calls/__init__.py", names)
                self.assertIn("py_phone_caller_ui/calls/constants.py", names)
                self.assertTrue(any(n.startswith("py_phone_caller_ui/templates/") for n in names))
                self.assertTrue(any(n.startswith("py_phone_caller_ui/translations/") for n in names))

    def test_public_single_package_pypi_bundle_builds_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory(prefix=".test-pypi-pub-") as tmp:
            out_dir = Path(tmp) / "pypi-public"
            manifest = PUBLIC_PYPI_BUILDER.build_public_bundle(out_dir, force=False)
            self.assertEqual(manifest["package"], "py-phone-caller")
            self.assertEqual(len(manifest["bundled_modules"]), 13)

            (wheel_path,) = out_dir.glob("py_phone_caller-*.whl")
            (sdist_path,) = out_dir.glob("py_phone_caller-*.tar.gz")
            self.assertTrue(sdist_path.is_file())

            with zipfile.ZipFile(wheel_path, "r") as zf:
                names = zf.namelist()
                self.assertIn("py_phone_caller/cli.py", names)
                self.assertIn("py_phone_caller/config/settings.toml", names)
                self.assertIn("py_phone_caller_utils/config.py", names)
                self.assertIn("caller_sms/backend/twilio.py", names)
                self.assertTrue(any(n.startswith("py_phone_caller_ui/templates/") for n in names))
                self.assertTrue(any(n.startswith("py_phone_caller_ui/translations/") for n in names))
                self.assertFalse(any(n.endswith((".so", ".pyd")) for n in names))

                ep_file = next(n for n in names if n.endswith(".dist-info/entry_points.txt"))
                ep_text = zf.read(ep_file).decode("utf-8")
                for cli_bin in (
                    "py-phone-caller",
                    "ppc-asterisk-caller",
                    "ppc-generate-audio",
                    "ppc-caller-register",
                    "ppc-ui",
                ):
                    self.assertIn(cli_bin, ep_text)

                meta_file = next(n for n in names if n.endswith(".dist-info/METADATA"))
                meta_text = zf.read(meta_file).decode("utf-8")
                self.assertIn("Project-URL: Documentation, https://jcfdeb.github.io/py-phone-caller/manual/", meta_text)

    def test_meta_package_cli_list_services(self) -> None:
        cli_path = REPO_ROOT / "deploy" / "packaging" / "pypi" / "meta_package" / "py_phone_caller" / "cli.py"
        pkg_init = REPO_ROOT / "deploy" / "packaging" / "pypi" / "meta_package" / "py_phone_caller" / "__init__.py"
        sys.path.insert(0, str(pkg_init.parents[1]))
        try:
            spec = importlib.util.spec_from_file_location("py_phone_caller.cli", cli_path)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            spec.loader.exec_module(mod)
            self.assertEqual(len(mod.SERVICE_REGISTRY), 11)
            self.assertEqual(mod.main(["list-services"]), 0)
        finally:
            sys.path.pop(0)

    def test_pypi_publish_workflow_and_minimal_venv_resilience(self) -> None:
        wf_path = REPO_ROOT / ".github" / "workflows" / "pypi-publish.yml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        setup_step = next(
            step
            for step in wf["jobs"]["build-public-dist"]["steps"]
            if "sync workspace" in step.get("name", "").lower()
        )
        self.assertIn("setuptools", setup_step["run"])

        root_ver = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        with tempfile.TemporaryDirectory(prefix=".test-min-venv-") as tmp:
            tmp_path = Path(tmp)
            min_venv = tmp_path / "min-venv"
            out_dir = tmp_path / "out"
            subprocess.run(
                ["uv", "venv", str(min_venv), "--python", "3.14"],
                cwd=REPO_ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            env = {**os.environ, "VIRTUAL_ENV": str(min_venv)}
            subprocess.run(
                [
                    str(min_venv / "bin" / "python"),
                    str(PUBLIC_PYPI_BUILDER_PATH),
                    "--output-dir",
                    str(out_dir),
                    "--force",
                ],
                cwd=REPO_ROOT,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertTrue((out_dir / f"py_phone_caller-{root_ver}-py3-none-any.whl").is_file())
            self.assertTrue((out_dir / f"py_phone_caller-{root_ver}.tar.gz").is_file())


if __name__ == "__main__":
    unittest.main()
