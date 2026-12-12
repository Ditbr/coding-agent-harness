"""Build the native PyInstaller backend staged for Electron's extraResources."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "desktop" / "build" / "backend"
NAME = "coding-harness"
MINIMUM_PYTHON = (3, 11)
ASSET_DESTINATION = Path("harness/dashboard/assets")
EXCLUDED_MODULES = ("tests", "pytest", "ruff", "mypy", "swebench")
ENTRY_POINT = 'from harness.__main__ import main\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'


def build_command(staging: Path, assets: list[Path]) -> list[str]:
    command = [
        sys.executable, "-m", "PyInstaller", "--onedir", "--noconfirm", "--clean", "--name", NAME,
        "--paths", str(ROOT / "src"), "--distpath", str(staging / "dist"),
        "--workpath", str(staging / "work"), "--specpath", str(staging),
    ]
    for asset in assets:
        command.extend(("--add-data", f"{asset}:{ASSET_DESTINATION.as_posix()}"))
    for module in EXCLUDED_MODULES:
        command.extend(("--exclude-module", module))
    return [*command, str(staging / "entry.py")]


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_manifest(bundle: Path, executable: str) -> None:
    import tomllib

    with (ROOT / "pyproject.toml").open("rb") as stream:
        version = tomllib.load(stream)["project"]["version"]
    machine = platform.machine().lower()
    manifest = {
        "version": version,
        "platform": sys.platform,
        "arch": {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(machine, machine),
        "executable": executable,
        "sha256": sha256(bundle / executable),
        "files_count": sum(path.is_file() for path in bundle.rglob("*")),
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def verify_bundle(output: Path) -> None:
    directory = output.resolve()
    manifest_path = directory / "manifest.json"
    if not manifest_path.resolve().is_relative_to(directory) or not manifest_path.is_file():
        raise ValueError("The backend manifest is missing or invalid.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("executable") not in (NAME, NAME + ".exe"):
        raise ValueError("The backend manifest has an invalid executable name.")
    executable = directory / manifest["executable"]
    if not executable.resolve().is_relative_to(directory) or not executable.is_file():
        raise ValueError("The backend executable is missing or invalid.")
    if manifest.get("sha256") != sha256(executable):
        raise ValueError("The backend executable SHA-256 does not match the manifest.")


def build_backend(output: Path, assets: list[Path]) -> None:
    output = output.absolute()
    if output.is_symlink() or (output.exists() and (
        not output.is_dir() or (any(output.iterdir()) and not (output / "manifest.json").is_file())
    )):
        raise ValueError("Choose an empty output directory or an existing backend build directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".harness-backend-", dir=output.parent) as temporary:
        staging = Path(temporary)
        (staging / "entry.py").write_text(ENTRY_POINT, encoding="utf-8")
        env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(staging / "cache")}
        subprocess.run(build_command(staging, assets), cwd=ROOT, env=env, check=True)
        bundle = staging / "dist" / NAME
        executable = NAME + ".exe" if sys.platform == "win32" else NAME
        if not (bundle / executable).is_file():
            raise ValueError("PyInstaller did not produce the backend executable.")
        for asset in assets:
            if not any((directory / ASSET_DESTINATION / asset.name).is_file()
                       for directory in (bundle / "_internal", bundle)):
                raise ValueError("PyInstaller did not collect all Dashboard HTML assets.")
        write_manifest(bundle, executable)
        # Publish the complete onedir tree with its modes and symlinks intact.
        previous = staging / "previous"
        if output.exists():
            output.rename(previous)
        try:
            bundle.rename(output)
        except OSError:
            if previous.exists() and not output.exists():
                previous.rename(output)
            raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT, help="Output backend directory")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Print the build command without writing files")
    mode.add_argument("--verify-only", action="store_true", help="Check an existing backend bundle")
    args = parser.parse_args(argv)
    if sys.version_info < MINIMUM_PYTHON:
        print("需要 Python 3.11 或更新版本。 / Python 3.11 or later is required.", file=sys.stderr)
        return 1
    try:
        if args.verify_only:
            verify_bundle(args.output_dir)
            print("Desktop backend verified.")
            return 0
        asset_dir = ROOT / "src" / ASSET_DESTINATION
        assets = sorted(asset for asset in asset_dir.glob("*.html") if asset.is_file())
        if asset_dir / "index.html" not in assets:
            raise ValueError("Dashboard HTML assets are missing from src/harness/dashboard/assets.")
        if args.dry_run:
            command = build_command(Path("<staging>"), assets)
            command[0] = "python"
            print(shlex.join([arg.replace(str(ROOT), "<repo>") for arg in command]))
            return 0
        if importlib.util.find_spec("PyInstaller") is None:
            print("请先安装 PyInstaller。 / Install PyInstaller with `python -m pip install pyinstaller`.",
                  file=sys.stderr)
            return 1
        build_backend(args.output_dir, assets)
        print("Desktop backend built and manifest written.")
    except subprocess.CalledProcessError as exc:
        print(f"PyInstaller failed with exit code {exc.returncode}.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as exc:
        print(f"Unable to access the backend build files ({type(exc).__name__}).", file=sys.stderr)
        return 1
    except json.JSONDecodeError:
        print("The backend manifest is not valid JSON.", file=sys.stderr)
        return 1
    except UnicodeError:
        print("A backend build file contains invalid text encoding.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
