import hashlib
import importlib.util
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest


@pytest.fixture
def builder():
    script = Path(__file__).resolve().parents[1] / "scripts" / "build_desktop_backend.py"
    spec = importlib.util.spec_from_file_location(script.stem, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dry_run_needs_no_installer_or_output_directory(builder, tmp_path, capsys, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Dry run must not invoke or look up PyInstaller")

    monkeypatch.setattr(builder.importlib.util, "find_spec", unexpected)
    monkeypatch.setattr(builder.subprocess, "run", unexpected)
    output = tmp_path / "not-created" / "backend"
    assert builder.main(["--dry-run", "--output-dir", str(output)]) == 0
    command = capsys.readouterr().out
    assert "-m PyInstaller --onedir --noconfirm --clean --name coding-harness" in command
    assert "index.html:harness/dashboard/assets" in command
    assert all(f"--exclude-module {name}" in command for name in ("tests", "pytest", "ruff", "mypy", "swebench"))
    assert command.rstrip().endswith("entry.py'")
    assert not output.parent.exists()
    assert builder.DEFAULT_OUTPUT == builder.ROOT / "desktop/build/backend"


def test_requires_python_311_and_reports_missing_installer(builder, tmp_path, capsys, monkeypatch):
    output = tmp_path / "backend"
    with monkeypatch.context() as patch:
        patch.setattr(builder.sys, "version_info", (3, 10, 0))
        assert builder.main(["--dry-run"]) != 0
    assert "Python 3.11" in capsys.readouterr().err
    monkeypatch.setattr(builder.importlib.util, "find_spec", lambda _: None)
    assert builder.main(["--output-dir", str(output)]) != 0
    assert "python -m pip install pyinstaller" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize(("target_platform", "machine", "arch", "suffix"), [
    ("darwin", "arm64", "arm64", ""), ("linux", "x86_64", "x64", ""),
    ("win32", "AMD64", "x64", ".exe"),
])
def test_build_stages_manifest_and_verifies_bytes(builder, tmp_path, monkeypatch, target_platform, machine, arch, suffix):
    output = tmp_path / "build output" / "backend"
    executable = "coding-harness" + suffix
    payload = b"synthetic frozen launcher"

    def freeze(command, *, cwd, env, check):
        assert command[:3] == [sys.executable, "-m", "PyInstaller"]
        entry = Path(command[-1])
        assert "from harness.__main__ import main" in entry.read_text(encoding="utf-8")
        assert "raise SystemExit(main())" in entry.read_text(encoding="utf-8")
        assert cwd == builder.ROOT and check
        assert Path(env["PYINSTALLER_CONFIG_DIR"]).parent == entry.parent
        dist = Path(command[command.index("--distpath") + 1])
        bundle = dist / "coding-harness"
        assets = bundle / "_internal" / builder.ASSET_DESTINATION
        assets.mkdir(parents=True)
        (assets / "index.html").write_text("<html></html>", encoding="utf-8")
        (bundle / executable).write_bytes(payload)

    with monkeypatch.context() as patch:
        patch.setattr(builder.importlib.util, "find_spec", lambda _: True)
        patch.setattr(builder.subprocess, "run", freeze)
        patch.setattr(builder.sys, "platform", target_platform)
        patch.setattr(builder.platform, "machine", lambda: machine)
        assert builder.main(["--output-dir", str(output)]) == 0
        (output / "stale-file").touch()
        assert builder.main(["--output-dir", str(output)]) == 0
        assert not (output / "stale-file").exists()

    assert list(output.parent.iterdir()) == [output]
    project = tomllib.loads((builder.ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert json.loads((output / "manifest.json").read_text(encoding="utf-8")) == {
        "version": project["version"], "platform": target_platform, "arch": arch,
        "executable": executable, "sha256": hashlib.sha256(payload).hexdigest(), "files_count": 2,
    }
    monkeypatch.setattr(builder.importlib.util, "find_spec", lambda _: None)
    verify = ["--verify-only", "--output-dir", str(output)]
    assert builder.main(verify) == 0
    (output / executable).write_bytes(b"modified")
    assert builder.main(verify) != 0
    (output / executable).unlink()
    assert builder.main(verify) != 0


def test_failed_build_keeps_the_previous_bundle(builder, tmp_path, capsys, monkeypatch):
    output = tmp_path / "backend"
    output.mkdir()
    manifest = output / "manifest.json"
    manifest.write_text("{malformed", encoding="utf-8")

    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(3, command)

    monkeypatch.setattr(builder.importlib.util, "find_spec", lambda _: True)
    monkeypatch.setattr(builder.subprocess, "run", fail)
    options = ["--output-dir", str(output)]
    assert builder.main(options) != 0
    assert "exit code 3" in capsys.readouterr().err
    assert manifest.read_text(encoding="utf-8") == "{malformed"
    assert list(tmp_path.iterdir()) == [output]
    assert builder.main(["--verify-only", *options]) != 0
    assert "not valid JSON" in capsys.readouterr().err


def test_verify_rejects_missing_manifest_and_escaping_executable(builder, tmp_path, capsys):
    output = tmp_path / "backend"
    output.mkdir()
    verify = ["--verify-only", "--output-dir", str(output)]
    assert builder.main(verify) != 0
    assert "manifest is missing" in capsys.readouterr().err
    (output / "manifest.json").write_text('{"executable":"../coding-harness"}', encoding="utf-8")
    assert builder.main(verify) != 0
    assert "invalid executable name" in capsys.readouterr().err
