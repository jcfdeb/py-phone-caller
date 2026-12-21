#!/usr/bin/env python3
"""Build a unified, self-contained 'py-phone-caller' wheel and sdist for public PyPI.org."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

SERVICE_MODULES: tuple[tuple[str, str, str], ...] = (
    ("asterisk_caller", "src/asterisk_caller", "ppc-asterisk-caller = asterisk_caller.asterisk_caller:main"),
    ("asterisk_recaller", "src/asterisk_recaller", "ppc-asterisk-recaller = asterisk_recaller.asterisk_recaller:main"),
    (
        "asterisk_ws_monitor",
        "src/asterisk_ws_monitor",
        "ppc-asterisk-ws-monitor = asterisk_ws_monitor.asterisk_ws_monitor:cli_main",
    ),
    (
        "caller_address_book",
        "src/caller_address_book",
        "ppc-caller-address-book = caller_address_book.caller_address_book:main",
    ),
    (
        "caller_prometheus_webhook",
        "src/caller_prometheus_webhook",
        "ppc-caller-prometheus-webhook = caller_prometheus_webhook.caller_prometheus_webhook:main",
    ),
    ("caller_register", "src/caller_register", "ppc-caller-register = caller_register.caller_register:main"),
    ("caller_scheduler", "src/caller_scheduler", "ppc-caller-scheduler = caller_scheduler.caller_scheduler:main"),
    ("caller_sms", "src/caller_sms", "ppc-caller-sms = caller_sms.caller_sms:main"),
    ("celery_worker", "src/celery_worker", "ppc-celery-worker = celery_worker:main"),
    ("generate_audio", "src/generate_audio", "ppc-generate-audio = generate_audio.generate_audio:main"),
    ("py_phone_caller_ui", "src/py_phone_caller_ui", "ppc-ui = py_phone_caller_ui.app:main"),
)

EXCLUDED_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "build",
    "dist",
    "pre_trained_models",
    "audio",
    "target",
    "rust_engine",
    "pyproject.toml",
}

FORBIDDEN_SUBSTRINGS = (
    "Dockerfile",
    ".secrets",
    "secrets.toml",
    ".local.toml",
    ".vault_pass",
    "pypi.txt",
    "pre_trained_models/",
    ".so",
    ".pyd",
)


def _ignore_copy(_directory: str, contents: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in contents:
        if (
            name in EXCLUDED_NAMES
            or name.startswith("Dockerfile")
            or name.endswith((".egg-info", ".pyc", ".pyo", ".bak", ".orig", ".so", ".pyd", ".local.toml"))
            or ".secrets" in name
        ):
            ignored.add(name)
    return ignored


def _render_pypi_readme(version: str) -> str:
    return f"""# py-phone-caller (`v{version}`)

<p align="center">
  <img src="https://raw.githubusercontent.com/jcfdeb/py-phone-caller/main/docs/assets/og-py-phone-caller.png" alt="py-phone-caller & OpenAlert Banner" width="820">
</p>

Sovereign emergency alerting, **Asterisk 22** outbound voice telephony, offline neural **Text-to-Speech (TTS)**, and dual-channel **SMS / RFC 3428 SIP `MESSAGE`** notification suite for production NOC and air-gapped environments.

- **Documentation Manual**: https://jcfdeb.github.io/py-phone-caller/manual/
- **Interactive OpenAPI 3.0 Explorer**: https://jcfdeb.github.io/py-phone-caller/manual/api-explorer/
- **Suite & OpenAlert Mesh Showcase**: https://jcfdeb.github.io/py-phone-caller/
- **Source Repository**: https://github.com/jcfdeb/py-phone-caller

---

## Installation

```bash
# Core services, Asterisk ARI caller, webhooks, scheduler, SMS & unified CLI:
pip install py-phone-caller

# Include the multilingual Flask Management Web UI (:5000):
pip install "py-phone-caller[ui]"

# Include offline neural TTS engines (Kokoro-82M, Silero, Piper ONNX, MMS, Polly, gTTS):
pip install "py-phone-caller[audio]"

# Install everything in one command:
pip install "py-phone-caller[all]"
```

---

## Quick CLI Usage

```bash
# Check installed version
py-phone-caller --version

# Inspect all 11 bundled microservices and their ports
py-phone-caller list-services

# Start any microservice via the unified dispatcher (or dedicated ppc-* binaries)
export CALLER_CONFIG=/etc/py-phone-caller/settings.toml
py-phone-caller run caller-register
py-phone-caller run asterisk-caller
py-phone-caller run ui
```

### Bundled CLI Entrypoints

| Command | Unified Equivalent | Default Port | Purpose |
| :--- | :--- | :--- | :--- |
| `py-phone-caller` | `py-phone-caller list-services` | — | Unified service launcher & CLI inspector |
| `ppc-asterisk-caller` | `py-phone-caller run asterisk-caller` | `8081` | Outbound voice calls & active-channel checks via Asterisk ARI |
| `ppc-generate-audio` | `py-phone-caller run generate-audio` | `8082` | Multi-engine offline/cloud neural TTS (`8 kHz` WAV) |
| `ppc-caller-register` | `py-phone-caller run caller-register` | `8083` | Call registry, DTMF `'4'`/`'5'`/`'6'` ACK/escalation & Piccolo DB migrations |
| `ppc-caller-prometheus-webhook` | `py-phone-caller run caller-prometheus-webhook` | `8084` | Prometheus Alertmanager & OpenAlert webhook receiver |
| `ppc-caller-sms` | `py-phone-caller run caller-sms` | `8085` | Dual-channel SMS (USB GSM UCS-2 / Twilio) & SIP `MESSAGE` |
| `ppc-caller-scheduler` | `py-phone-caller run caller-scheduler` | `8086` | Celery/Redis scheduled & `p0_emergency` call dispatcher |
| `ppc-caller-address-book` | `py-phone-caller run caller-address-book` | `8087` | Contacts & time-windowed `oncall` rotation directory |
| `ppc-ui` | `py-phone-caller run ui` | `5000` | Multilingual Web Console (`12` languages + RTL) |
| `ppc-asterisk-ws-monitor` | `py-phone-caller run asterisk-ws-monitor` | *(worker)* | Asterisk Stasis WebSocket event consumer |
| `ppc-asterisk-recaller` | `py-phone-caller run asterisk-recaller` | *(worker)* | Unacknowledged call retry & backup escalation loop |
| `ppc-celery-worker` | `py-phone-caller run celery-worker` | *(worker)* | Priority queue & scheduled task execution worker |

---

## License

Released under the **BSD 3-Clause License**. Companion `OpenAlert` (`openalertd`) Rust mesh daemon is dual-licensed under **MIT OR Apache-2.0**.
"""


def _render_pyproject_toml(version: str) -> str:
    scripts_lines = ['py-phone-caller = "py_phone_caller.cli:main"']
    for _, _, script_spec in SERVICE_MODULES:
        key, target = [part.strip() for part in script_spec.split("=", 1)]
        scripts_lines.append(f'{key} = "{target}"')
    scripts_block = "\n".join(scripts_lines)

    return f"""[build-system]
requires = ["setuptools>=68.0"]
build-backend = "setuptools.build_meta"

[project]
name = "py-phone-caller"
version = "{version}"
description = "Sovereign Asterisk 22 voice alerting, offline neural TTS, and SMS/SIP notification platform"
readme = "README.md"
license = {{ text = "BSD-3-Clause" }}
authors = [{{ name = "Jorge Carlos Franco & py-phone-caller contributors" }}]
requires-python = ">=3.12"
keywords = [
    "asterisk",
    "ari",
    "voip",
    "sip",
    "alerting",
    "prometheus",
    "alertmanager",
    "tts",
    "sms",
    "incident-response",
]
classifiers = [
    "Development Status :: 5 - Production/Stable",
    "Intended Audience :: System Administrators",
    "Intended Audience :: Telecommunications Industry",
    "License :: OSI Approved :: BSD License",
    "Operating System :: POSIX :: Linux",
    "Programming Language :: Python :: 3",
    "Programming Language :: Python :: 3.12",
    "Programming Language :: Python :: 3.13",
    "Programming Language :: Python :: 3.14",
    "Topic :: Communications :: Telephony",
    "Topic :: System :: Monitoring",
]
dependencies = [
    "aiohttp>=3.9.0",
    "aiobreaker>=1.2.0",
    "asyncpg>=0.30.0",
    "billiard>=4.2.0",
    "celery[redis]>=5.4.0",
    "click<8.2.0",
    "dynaconf>=3.2.0",
    "flask-login>=0.6.3",
    "kombu[redis]>=5.4.0",
    "opentelemetry-api>=1.24.0",
    "opentelemetry-exporter-otlp>=1.24.0",
    "opentelemetry-exporter-prometheus>=0.45b0",
    "opentelemetry-instrumentation-aiohttp-client>=0.45b0",
    "opentelemetry-instrumentation-aiohttp-server>=0.45b0",
    "opentelemetry-instrumentation-asyncpg>=0.45b0",
    "opentelemetry-instrumentation-celery>=0.45b0",
    "opentelemetry-instrumentation-flask>=0.45b0",
    "opentelemetry-instrumentation-requests>=0.45b0",
    "opentelemetry-instrumentation-system-metrics>=0.45b0",
    "opentelemetry-sdk>=1.24.0",
    "piccolo>=1.28.0",
    "prometheus-client>=0.20.0",
    "pydantic>=2.0.0",
    "PyJWT[crypto]>=2.8.0",
    "pytz>=2024.1",
    "requests>=2.31.0",
    "twilio>=9.0.0",
    "websockets>=13.0",
    "werkzeug>=3.0.0",
]

[project.optional-dependencies]
services = [
    "aiohttp>=3.9.0",
    "aiobreaker>=1.2.0",
]
ui = [
    "asgiref>=3.8.0",
    "flask>=3.0.0",
    "flask[async]>=3.0.0",
    "flask-babel>=4.0.0",
    "flask-session>=0.8.0",
    "gunicorn>=21.2.0",
    "hypercorn>=0.16.0",
]
audio = [
    "audioop-lts>=0.2.1; python_version >= '3.13'",
    "boto3>=1.34.0",
    "gTTS>=2.5.4",
    "huggingface-hub>=0.24.0",
    "kokoro>=0.9.4",
    "num2words>=0.5.13,<0.5.15",
    "numpy>=2.0.0",
    "piper-tts>=1.2.0",
    "pydub>=0.25.1",
    "scipy>=1.13.0",
    "soundfile>=0.12.1",
    "torch>=2.4.0",
    "torchaudio>=2.4.0",
    "torchvision>=0.19.0",
    "transformers>=4.44.0",
]
all = [
    "asgiref>=3.8.0",
    "audioop-lts>=0.2.1; python_version >= '3.13'",
    "boto3>=1.34.0",
    "flask>=3.0.0",
    "flask[async]>=3.0.0",
    "flask-babel>=4.0.0",
    "flask-session>=0.8.0",
    "gTTS>=2.5.4",
    "gunicorn>=21.2.0",
    "huggingface-hub>=0.24.0",
    "hypercorn>=0.16.0",
    "kokoro>=0.9.4",
    "num2words>=0.5.13,<0.5.15",
    "numpy>=2.0.0",
    "piper-tts>=1.2.0",
    "pydub>=0.25.1",
    "scipy>=1.13.0",
    "soundfile>=0.12.1",
    "torch>=2.4.0",
    "torchaudio>=2.4.0",
    "torchvision>=0.19.0",
    "transformers>=4.44.0",
]

[project.urls]
Homepage = "https://jcfdeb.github.io/py-phone-caller/"
Documentation = "https://jcfdeb.github.io/py-phone-caller/manual/"
"API Explorer" = "https://jcfdeb.github.io/py-phone-caller/manual/api-explorer/"
Repository = "https://github.com/jcfdeb/py-phone-caller"
Changelog = "https://github.com/jcfdeb/py-phone-caller/blob/main/CHANGELOG.md"
Issues = "https://github.com/jcfdeb/py-phone-caller/issues"

[project.scripts]
{scripts_block}

[tool.setuptools.packages.find]
where = ["."]
include = [
    "py_phone_caller*",
    "py_phone_caller_utils*",
    "asterisk_caller*",
    "asterisk_recaller*",
    "asterisk_ws_monitor*",
    "caller_address_book*",
    "caller_prometheus_webhook*",
    "caller_register*",
    "caller_scheduler*",
    "caller_sms*",
    "celery_worker*",
    "generate_audio*",
    "py_phone_caller_ui*",
]

[tool.setuptools.package-data]
"*" = ["*.toml", "*.json", "*.sql", "*.html", "*.css", "*.js", "*.svg", "*.png", "*.ico", "*.po", "*.mo", "README.md"]
"""


def _verify_pure_archive_members(names: list[str], archive_name: str) -> None:
    for member in names:
        for bad in FORBIDDEN_SUBSTRINGS:
            if bad in member:
                raise ValueError(f"Forbidden member {member!r} ({bad}) inside {archive_name}")


def build_public_bundle(output_dir: Path | None = None, *, force: bool = False) -> dict[str, object]:
    repo_root = Path(__file__).resolve().parents[3]
    version = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    out_dir = output_dir.resolve() if output_dir else repo_root / "dist" / "pypi-public"

    if out_dir.exists() and any(out_dir.iterdir()) and not force:
        raise ValueError(f"Output directory {out_dir} is not empty; pass --force or a new --output-dir")
    out_dir.mkdir(parents=True, exist_ok=True)
    if force:
        for item in out_dir.iterdir():
            if item.is_file():
                item.unlink()

    with tempfile.TemporaryDirectory(prefix=".public-pypi-", dir=out_dir) as tmp:
        stage = Path(tmp) / "py-phone-caller"
        stage.mkdir(parents=True)

        # 1. Umbrella CLI package + sanitized default settings.toml
        meta_src = repo_root / "deploy" / "packaging" / "pypi" / "meta_package" / "py_phone_caller"
        shutil.copytree(meta_src, stage / "py_phone_caller", ignore=_ignore_copy)
        cfg_dir = stage / "py_phone_caller" / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo_root / "src" / "config" / "settings.toml", cfg_dir / "settings.toml")

        # 2. Shared py_phone_caller_utils package (pure Python, no .so/.pyd)
        utils_src = repo_root / "src" / "py-phone-caller-utils" / "py_phone_caller_utils"
        shutil.copytree(utils_src, stage / "py_phone_caller_utils", ignore=_ignore_copy)

        # 3. All 11 microservice packages
        for pkg_mod, rel_path, _ in SERVICE_MODULES:
            svc_src = repo_root / rel_path
            dest_pkg = stage / pkg_mod
            shutil.copytree(svc_src, dest_pkg, ignore=_ignore_copy)
            init_py = dest_pkg / "__init__.py"
            if not init_py.exists():
                init_py.write_text(f'"""{pkg_mod} microservice package."""\n', encoding="utf-8")

        # 4. Root metadata files (LICENSE, README.md, pyproject.toml, MANIFEST.in)
        shutil.copyfile(repo_root / "LICENSE", stage / "LICENSE")
        (stage / "README.md").write_text(_render_pypi_readme(version), encoding="utf-8")
        (stage / "pyproject.toml").write_text(_render_pyproject_toml(version), encoding="utf-8")
        (stage / "MANIFEST.in").write_text(
            "include LICENSE\n"
            "include README.md\n"
            "recursive-include py_phone_caller *.toml\n"
            "recursive-include py_phone_caller_ui templates/* static/* translations/* *.html *.css *.js *.po *.mo\n"
            "global-exclude *.py[cod] __pycache__ *.so *.pyd Dockerfile* *.secrets* *.local.toml\n",
            encoding="utf-8",
        )

        built_dir = Path(tmp) / "built"
        built_dir.mkdir()
        uv_build_cmd = ["uv", "build"]
        if importlib.util.find_spec("setuptools") is not None:
            uv_build_cmd.append("--no-build-isolation")
        uv_build_cmd.extend(["--no-build-logs", "--out-dir", str(built_dir), str(stage)])
        subprocess.run(
            uv_build_cmd,
            cwd=repo_root,
            check=True,
        )

        wheels = list(built_dir.glob("*.whl"))
        sdists = list(built_dir.glob("*.tar.gz"))
        if len(wheels) != 1 or len(sdists) != 1:
            raise ValueError(f"Expected 1 wheel and 1 sdist, got {wheels} and {sdists}")

        wheel_path = wheels[0]
        sdist_path = sdists[0]

        with zipfile.ZipFile(wheel_path, "r") as zf:
            names = zf.namelist()
            _verify_pure_archive_members(names, wheel_path.name)
            for mod_name, _, _ in SERVICE_MODULES:
                if not any(n.startswith(f"{mod_name}/") for n in names):
                    raise ValueError(f"Wheel missing bundled service module {mod_name}")
            if not any(n.startswith("py_phone_caller_utils/") for n in names):
                raise ValueError("Wheel missing bundled py_phone_caller_utils")
            if not any(n.startswith("py_phone_caller_ui/templates/") for n in names):
                raise ValueError("Wheel missing py_phone_caller_ui templates")

        with tarfile.open(sdist_path, "r:gz") as tf:
            _verify_pure_archive_members(tf.getnames(), sdist_path.name)

        final_wheel = out_dir / wheel_path.name
        final_sdist = out_dir / sdist_path.name
        shutil.copyfile(wheel_path, final_wheel)
        shutil.copyfile(sdist_path, final_sdist)

    checksums: list[str] = []
    artifacts: list[dict[str, object]] = []
    for artifact in (final_wheel, final_sdist):
        with artifact.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        checksums.append(f"{digest}  {artifact.name}")
        artifacts.append({"filename": artifact.name, "sha256": digest, "size": artifact.stat().st_size})

    (out_dir / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    manifest = {
        "package": "py-phone-caller",
        "version": version,
        "bundled_modules": ["py_phone_caller", "py_phone_caller_utils", *(m for m, _, _ in SERVICE_MODULES)],
        "artifacts": artifacts,
    }
    (out_dir / "release.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Built unified public PyPI package py-phone-caller=={version} in {out_dir}")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", help="Output directory (default: dist/pypi-public)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing distributions in output-dir")
    args = parser.parse_args()
    out = Path(args.output_dir) if args.output_dir else None
    try:
        build_public_bundle(out, force=args.force)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Public PyPI bundle error: {exc}\n")


if __name__ == "__main__":
    main()
