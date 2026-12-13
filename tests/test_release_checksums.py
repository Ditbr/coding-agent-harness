"""CLI tests for release asset integrity manifests."""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_release_checksums.py"


def checksums(directory, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        cwd=directory, capture_output=True, text=True, encoding="utf-8", check=False,
    )


def line(name, content):
    return f"{hashlib.sha256(content).hexdigest()}  {name}\n"


def test_generates_sorted_manifest_and_verifies(tmp_path):
    files = {
        "zipped.tar.gz": b"archive",
        "latest.yml": b"metadata",
        "Harness Setup.exe.blockmap": b"map",
        "Harness.AppImage": b"linux",
        "Harness.deb": b"debian",
        "Harness.dmg": b"mac",
        "Harness.zip": b"zip",
        "Harness Setup.exe": b"windows",
        "Harness.msi": b"msi",
        "Harness.rpm": b"rpm",
    }
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    (tmp_path / "notes.txt").write_bytes(b"excluded from default scan")
    (tmp_path / "directory.deb").mkdir()
    (tmp_path / "directory.deb" / "nested.deb").write_bytes(b"excluded subdirectory")

    manifest = tmp_path / "SHA256SUMS.txt"
    result = checksums(tmp_path, "--dir", tmp_path, "--output", manifest)
    assert result.returncode == 0, result.stderr
    assert manifest.read_bytes() == "".join(line(name, files[name]) for name in sorted(files)).encode()
    verified = checksums(tmp_path, "--verify", manifest, "--dir", tmp_path)
    assert verified.returncode == 0, verified.stderr
    if executable := shutil.which("sha256sum"):
        subprocess.run([executable, "-c", manifest.name], cwd=tmp_path, check=True, capture_output=True)
    if executable := shutil.which("shasum"):
        subprocess.run([executable, "-a", "256", "-c", manifest.name], cwd=tmp_path, check=True, capture_output=True)


def test_accepts_explicit_files_and_all_files_excludes_output(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "release.zip").write_bytes(b"zip")
    (artifacts / "版本 with spaces.txt").write_bytes(b"text")
    manifest = artifacts / "SHA256SUMS.txt"
    result = checksums(tmp_path, artifacts / "版本 with spaces.txt", "--output", manifest)
    assert result.returncode == 0, result.stderr
    assert manifest.read_bytes() == line("版本 with spaces.txt", b"text").encode()

    result = checksums(tmp_path, "--dir", artifacts, "release.zip", "--output", manifest)
    assert result.returncode == 0, result.stderr
    assert manifest.read_bytes() == line("release.zip", b"zip").encode()

    result = checksums(tmp_path, "--dir", artifacts, "--all-files", "--output", manifest)
    assert result.returncode == 0, result.stderr
    expected = line("release.zip", b"zip") + line("版本 with spaces.txt", b"text")
    assert manifest.read_bytes() == expected.encode()


def test_verify_reports_tampered_and_missing_files(tmp_path):
    asset = tmp_path / "changed.deb"
    asset.write_bytes(b"tampered")
    manifest = tmp_path / "SHA256SUMS.txt"
    manifest.write_bytes((line(asset.name, b"original") + line("missing.zip", b"missing")).encode())
    result = checksums(tmp_path, "--verify", manifest, "--dir", tmp_path)
    assert result.returncode == 1
    assert "'changed.deb': SHA-256 mismatch" in result.stderr
    assert "'missing.zip':" in result.stderr


@pytest.mark.parametrize("name", ["../outside.zip", "nested/file.zip", "/file.zip", r"..\outside.zip", "C:file.zip"])
def test_verify_rejects_paths(tmp_path, name):
    manifest = tmp_path / "SHA256SUMS.txt"
    manifest.write_bytes(line(name, b"synthetic").encode())
    result = checksums(tmp_path, "--verify", manifest, "--dir", tmp_path)
    assert result.returncode == 1
    assert "invalid artifact filename" in result.stderr


@pytest.mark.parametrize("name", ["../outside.zip", "nested/file.zip", "nested/../release.zip"])
def test_generate_rejects_paths_outside_flat_directory(tmp_path, name):
    manifest = tmp_path / "SHA256SUMS.txt"
    result = checksums(tmp_path, "--dir", tmp_path, "--output", manifest, name)
    assert result.returncode == 1
    assert "expected a file directly in the artifact directory" in result.stderr
    assert not manifest.exists()


def test_explicit_paths_must_share_one_artifact_directory(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "release.zip").write_bytes(b"zip")
    (artifacts / "outside.zip").write_bytes(b"inside")
    (tmp_path / "outside.zip").write_bytes(b"outside")
    manifest = artifacts / "SHA256SUMS.txt"
    result = checksums(tmp_path, "--output", manifest, "artifacts/release.zip", "outside.zip")
    assert result.returncode == 1
    assert "expected a file directly in the artifact directory" in result.stderr
    assert not manifest.exists()


def test_generate_and_verify_reject_symlink_escape(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    outside = tmp_path / "outside.zip"
    outside.write_bytes(b"synthetic")
    link = artifacts / "link.zip"
    try:
        link.symlink_to(outside)
    except (NotImplementedError, OSError):
        pytest.skip("symlink creation is unavailable")

    manifest = artifacts / "SHA256SUMS.txt"
    result = checksums(tmp_path, "--dir", artifacts, "--output", manifest)
    assert result.returncode == 1
    assert "'link.zip': symbolic links" in result.stderr
    assert not manifest.exists()

    manifest.write_bytes(line(link.name, b"synthetic").encode())
    result = checksums(tmp_path, "--verify", manifest, "--dir", artifacts)
    assert result.returncode == 1
    assert "'link.zip': symbolic links" in result.stderr


@pytest.mark.parametrize("content", [
    b"", b"bad\n", b"\xff\n", b"a" * 64 + b" file.zip\n", b"A" * 64 + b"  file.zip\n",
    b"a" * 64 + b"  file.zip",
])
def test_verify_rejects_malformed_manifests(tmp_path, content):
    manifest = tmp_path / "SHA256SUMS.txt"
    manifest.write_bytes(content)
    result = checksums(tmp_path, "--verify", manifest, "--dir", tmp_path)
    assert result.returncode == 1
    assert result.stderr
