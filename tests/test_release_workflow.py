"""Offline release rehearsals with synthetic assets and GitHub review responses."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/verify_release_bundle.py"
COMMIT = "a" * 40
RUN_ID = "26"
RECORD = "RELEASE_RECORD.json"
SUMS = "SHA256SUMS.txt"
NOTICES = "THIRD_PARTY_NOTICES.txt"
TARGETS = {
    "macos-arm64": ("dmg", "zip"),
    "macos-x64": ("dmg", "zip"),
    "windows-x64": ("exe",),
    "linux-x64": ("AppImage", "deb"),
}


def run_gate(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)], check=False, capture_output=True, text=True,
    )


def assert_passed(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stderr


def write_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def sha512(data: bytes) -> str:
    return base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_candidate(tmp_path: Path, tag: str, target: str) -> tuple[Path, str]:
    version = tag[1:]
    _, arch = target.split("-", 1)
    channel = "beta" if "-beta." in tag else "latest"
    update_suffix = {"macos": "-mac", "windows": "", "linux": "-linux"}[target.split("-")[0]]
    update_name = f"{channel}{update_suffix}.yml"
    dist = tmp_path / "builder-dist" / target
    dist.mkdir(parents=True)
    assets = {}
    for extension in TARGETS[target]:
        artifact_arch = {"AppImage": "x86_64", "deb": "amd64"}.get(extension, arch)
        name = f"Coding-Agent-Harness-{version}-{artifact_arch}.{extension}"
        assets[extension] = name
        (dist / name).write_bytes(f"synthetic candidate for {target}: {name}\n".encode())
        if extension in {"zip", "exe"}:
            (dist / f"{name}.blockmap").write_bytes(b"synthetic block map")
    # electron-builder writes both AppImage and Debian entries into the Linux manifest.
    updates = [name for ext, name in assets.items() if ext in {"zip", "exe", "AppImage", "deb"}]
    lines = [f"version: {version}", "files:"]
    for name in updates:
        data = (dist / name).read_bytes()
        lines.extend([f"  - url: {name}", f"    sha512: {sha512(data)}", f"    size: {len(data)}"])
    lines.extend([f"path: {updates[0]}", f"sha512: {sha512((dist / updates[0]).read_bytes())}",
                  "releaseDate: '2000-01-01T00:00:00.000Z'"])
    (dist / update_name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (dist / "builder-debug.yml").write_text("build-only: true\n", encoding="utf-8")
    return dist, update_name


def stage(tmp_path: Path, tag: str, target: str, *checks: str) -> subprocess.CompletedProcess[str]:
    return run_gate(
        "stage-target", "--tag", tag, "--commit", COMMIT, "--target", target,
        "--dist-dir", tmp_path / "builder-dist" / target, "--out-dir", tmp_path / "staging" / target,
        *checks,
    )


def make_matrix(tmp_path: Path, tag: str) -> Path:
    for target in TARGETS:
        make_candidate(tmp_path, tag, target)
        checks = {
            "macos": ("--signed", "--notarized"),
            "windows": ("--signed",),
            "linux": (),
        }[target.split("-")[0]]
        assert_passed(stage(tmp_path, tag, target, "--verified", *checks))
    return tmp_path / "staging"


def assemble(tmp_path: Path, tag: str) -> subprocess.CompletedProcess[str]:
    return run_gate(
        "assemble", "--staging-root", tmp_path / "staging", "--out-dir", tmp_path / "bundle",
        "--tag", tag, "--commit", COMMIT, "--run-id", RUN_ID, "--run-number", "6",
        "--notices", ROOT / NOTICES,
    )


def seal(tmp_path: Path, *, state: str = "approved", comment: str | None = None) -> tuple[Path, Path]:
    record = tmp_path / RECORD
    record.write_bytes((tmp_path / "bundle" / RECORD).read_bytes())
    reviews = write_json(tmp_path / "reviews.json", [{
        "state": state,
        "comment": f"Release record SHA-256: {checksum(record)}" if comment is None else comment,
        "user": {"type": "User", "login": "synthetic-reviewer"},
        "environments": [{"name": "release-approval"}],
    }])
    return record, reviews


def publish(tmp_path: Path, tag: str, record: Path, reviews: Path) -> subprocess.CompletedProcess[str]:
    return run_gate(
        "verify-publish", "--bundle-dir", tmp_path / "bundle", "--record", record,
        "--tag", tag, "--commit", COMMIT, "--run-id", RUN_ID, "--reviews", reviews,
    )


@pytest.mark.parametrize(("tag", "channel", "update_channel", "beta"), [
    ("v1.3.0-beta.1", "beta", "beta", True),
    ("v1.3.0", "stable", "latest", False),
])
def test_release_rehearsal(tmp_path: Path, tag: str, channel: str, update_channel: str, beta: bool) -> None:
    manifest = write_json(tmp_path / "package.json", {"version": tag[1:]})
    result = run_gate("check-tag", "--tag", tag, "--package-json", manifest)
    assert_passed(result)
    assert json.loads(result.stdout) == {
        "tag": tag, "version": tag[1:], "channel": channel, "prerelease": beta,
    }
    staging = make_matrix(tmp_path, tag)
    assert not list(staging.glob("*/builder-debug.yml"))
    assert_passed(assemble(tmp_path, tag))
    bundle = tmp_path / "bundle"
    assert {path.name for path in bundle.glob("*.yml")} == {
        f"{update_channel}.yml", f"{update_channel}-mac.yml", f"{update_channel}-linux.yml",
    }
    record, reviews = seal(tmp_path)
    raw_record = json.loads(record.read_text())
    assert raw_record["approval"] == {"approved": False, "approved_by": None}
    assert set(raw_record["targets"]) == set(TARGETS)
    assert raw_record["checksums_sha256"] == checksum(bundle / SUMS)
    assert raw_record["assets"] == {
        path.name: checksum(path) for path in bundle.iterdir() if path.name not in {SUMS, RECORD}
    }
    result = publish(tmp_path, tag, record, reviews)
    assert_passed(result)
    assert json.loads(result.stdout) == {
        "tag": tag, "commit": COMMIT, "record_sha256": checksum(record),
        "approval": {"approved": True, "approved_by": "synthetic-reviewer"},
    }


@pytest.mark.parametrize(("tag", "version"), [
    ("v1.3.0-beta.1", "1.3.0"), ("v1.3.0-rc.1", "1.3.0-rc.1"), ("v1.3.0-beta.01", "1.3.0-beta.01"),
])
def test_refuses_tag_and_version_mismatches(tmp_path: Path, tag: str, version: str) -> None:
    manifest = write_json(tmp_path / "package.json", {"version": version})
    assert run_gate("check-tag", "--tag", tag, "--package-json", manifest).returncode == 1


def test_missing_signature_blocks_native_staging_and_draft(tmp_path: Path) -> None:
    tag = "v1.3.0-beta.1"
    unsigned = tmp_path / "unsigned"
    make_candidate(unsigned, tag, "windows-x64")
    unverified = stage(unsigned, tag, "windows-x64", "--verified")
    assert "signed must be true" in unverified.stderr
    assert unverified.returncode == 1

    matrix = make_matrix(tmp_path, tag)
    evidence_path = matrix / "windows-x64" / "build-metadata.json"
    evidence = json.loads(evidence_path.read_text())
    evidence["signed"] = False
    write_json(evidence_path, evidence)
    result = assemble(tmp_path, tag)
    assert result.returncode == 1
    assert "signed must be true" in result.stderr
    assert not (tmp_path / "bundle").exists()


def test_missing_architecture_blocks_draft(tmp_path: Path) -> None:
    tag = "v1.3.0"
    matrix = make_matrix(tmp_path, tag)
    (matrix / "macos-x64").rename(tmp_path / "omitted")
    result = assemble(tmp_path, tag)
    assert result.returncode == 1
    assert "exactly the four native target directories" in result.stderr


def test_changed_draft_asset_blocks_publication(tmp_path: Path) -> None:
    tag = "v1.3.0-beta.1"
    make_matrix(tmp_path, tag)
    assert_passed(assemble(tmp_path, tag))
    record, reviews = seal(tmp_path)
    asset = next((tmp_path / "bundle").glob("*.exe"))
    asset.write_bytes(asset.read_bytes() + b"modified after signing")
    result = publish(tmp_path, tag, record, reviews)
    assert result.returncode == 1
    assert "SHA-256 mismatch" in result.stderr


@pytest.mark.parametrize(("state", "comment"), [("rejected", None), ("approved", "Wrong candidate")])
def test_missing_candidate_approval_blocks_publication(tmp_path: Path, state: str, comment: str | None) -> None:
    tag = "v1.3.0"
    make_matrix(tmp_path, tag)
    assert_passed(assemble(tmp_path, tag))
    record, reviews = seal(tmp_path, state=state, comment=comment)
    result = publish(tmp_path, tag, record, reviews)
    assert result.returncode == 1
    assert "requires release-approval from a human" in result.stderr


def test_mac_update_files_merge_without_overwrite(tmp_path: Path) -> None:
    tag = "v1.3.0-beta.1"
    matrix = make_matrix(tmp_path, tag)
    sources = [
        matrix / target / "beta-mac.yml"
        for target in ("macos-arm64", "macos-x64")
    ]
    originals = [path.read_bytes() for path in sources]
    native_metadata = [yaml.safe_load(original) for original in originals]
    assert_passed(assemble(tmp_path, tag))
    manifest = tmp_path / "bundle" / "beta-mac.yml"
    merged = yaml.safe_load(manifest.read_text())
    assert merged["files"] == [metadata["files"][0] for metadata in native_metadata]
    assert merged["path"] == native_metadata[0]["path"]
    assert merged["sha512"] == native_metadata[0]["sha512"]
    assert [path.read_bytes() for path in sources] == originals
    sealed = manifest.read_bytes()
    assert assemble(tmp_path, tag).returncode == 1
    assert manifest.read_bytes() == sealed


@pytest.mark.parametrize("case", ["missing-manifest", "foreign-zip", "wrong-hash", "duplicate-entry"])
def test_refuses_incomplete_or_overlapping_mac_updates(tmp_path: Path, case: str) -> None:
    tag = "v1.3.0"
    matrix = make_matrix(tmp_path, tag)
    x64 = matrix / "macos-x64"
    metadata = x64 / "latest-mac.yml"
    content = metadata.read_text()
    x64_zip = next(x64.glob("*.zip"))
    if case == "missing-manifest":
        metadata.unlink()
    elif case == "foreign-zip":
        arm64_zip = next((matrix / "macos-arm64").glob("*.zip"))
        (x64 / arm64_zip.name).write_bytes(arm64_zip.read_bytes())
        metadata.write_text(content.replace(x64_zip.name, arm64_zip.name))
    elif case == "wrong-hash":
        x64_zip.write_bytes(b"changed update payload")
    else:
        entry = content.split("files:\n", 1)[1].split("\npath:", 1)[0]
        metadata.write_text(content.replace("\npath:", f"\n{entry}\npath:"))
    assert assemble(tmp_path, tag).returncode == 1
    assert not (tmp_path / "bundle").exists()


def test_release_and_ci_workflow_permissions_and_gates() -> None:
    release = yaml.load((ROOT / ".github/workflows/release.yml").read_text(), Loader=yaml.BaseLoader)
    jobs = release["jobs"]
    assert release["on"] == {"push": {"tags": ["v*"]}}
    assert release["permissions"] == {"contents": "read"}
    assert set(jobs) == {"verify", "build-matrix", "assemble-draft", "publish-release"}
    assert jobs["build-matrix"]["needs"] == "verify"
    assert jobs["assemble-draft"]["needs"] == ["verify", "build-matrix"]
    assert jobs["publish-release"]["needs"] == ["verify", "assemble-draft"]
    assert jobs["publish-release"]["environment"]["name"] == "release-approval"
    assert {name: job["permissions"] for name, job in jobs.items() if "permissions" in job} == {
        "assemble-draft": {"contents": "write"},
        "publish-release": {"contents": "write", "actions": "read"},
    }
    matrix = jobs["build-matrix"]["strategy"]["matrix"]["include"]
    assert {row["target"]: row["runner-arch"] for row in matrix} == {
        "macos-arm64": "ARM64", "macos-x64": "X64", "windows-x64": "X64", "linux-x64": "X64",
    }
    assert len({row["runner"] for row in matrix}) == len(TARGETS)

    def commands(job: dict[str, object]) -> str:
        return "\n".join(step.get("run", "") for step in job["steps"])

    assert "GITHUB_REF_PROTECTED" in commands(jobs["verify"])
    matrix_steps = jobs["build-matrix"]["steps"]
    assert [step["with"]["path"] for step in matrix_steps
            if step.get("uses", "").startswith("actions/upload-artifact@")] == ["candidate/"]
    for step in matrix_steps:
        if any("secrets." in value for value in step.get("env", {}).values()):
            assert "sign" in step["name"].lower()
            assert step["if"] in {"runner.os == 'macOS'", "runner.os == 'Windows'"}
    for command in ("notarytool submit", "stapler validate", "Get-AuthenticodeSignature",
                    "dpkg-deb -x", "--publish never", "stage-target"):
        assert command in commands(jobs["build-matrix"])
    draft = commands(jobs["assemble-draft"])
    assert draft.index("verify_release_bundle.py assemble") < draft.index("--draft")
    publication = commands(jobs["publish-release"])
    assert publication.index("/approvals") < publication.index("verify-publish") < publication.index("--method PATCH")

    ci = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)
    python_gate = commands(ci["jobs"]["lint-and-test"])
    assert "ruff check src tests scripts" in python_gate
    assert "mypy src/harness scripts/verify_release_bundle.py" in python_gate
    assert "scripts/generate_release_checksums.py scripts/build_desktop_backend.py" in python_gate
    assert "--cov-fail-under=85" in python_gate
    assert "npm --prefix desktop ci && npm --prefix desktop test" in commands(ci["jobs"]["desktop-test"])


def markdown_anchors(path: Path) -> set[str]:
    content = path.read_text(encoding="utf-8")
    anchors = set(re.findall(r'<a\s+id="([^"]+)"', content))
    seen: dict[str, int] = {}
    outside_code = True
    for line in content.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            outside_code = not outside_code
        if not outside_code or not (header := re.match(r"^#{1,6}\s+(.+?)\s*#*$", line)):
            continue
        slug = "".join(char for char in header[1].strip().lower().replace(" ", "-")
                       if char in "-_" or unicodedata.category(char)[0] in "LMN")
        repeats = seen.get(slug, 0)
        anchors.add(f"{slug}-{repeats}" if repeats else slug)
        seen[slug] = repeats + 1
    return anchors


def test_compliance_files_and_relative_documentation_links() -> None:
    paths = [
        ROOT / "README.md", ROOT / "docs/desktop-guide.md", ROOT / "docs/privacy-policy.md",
        ROOT / "docs/quickstart-3min.md", ROOT / "docs/release-signoff-template.md",
    ]
    for path in paths:
        content = path.read_text(encoding="utf-8")
        for link in re.findall(r"!?(?:\[[^\]]*\])\(([^)]+)\)", content):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            dest = (path.parent / unquote(url.path)).resolve() if url.path else path
            assert dest.is_relative_to(ROOT) and dest.exists(), f"{path.name}: broken link {link}"
            if url.fragment and dest.suffix == ".md":
                assert unquote(url.fragment) in markdown_anchors(dest), f"{path.name}: unknown anchor {link}"

    notice = (ROOT / NOTICES).read_text()
    package = json.loads((ROOT / "desktop/package.json").read_text())
    lock = json.loads((ROOT / "desktop/package-lock.json").read_text())["packages"]
    for name, metadata in lock.items():
        if name and (not metadata.get("dev") or name == "node_modules/electron"):
            assert name.split("/")[-1] in notice.lower()
            assert metadata["version"] in notice
            assert metadata["license"] in notice
    resources = {item["to"]: item["from"] for item in package["build"]["extraResources"]}
    assert resources[NOTICES] == "../THIRD_PARTY_NOTICES.txt"
    assert resources["PRIVACY_POLICY.md"] == "../docs/privacy-policy.md"
    assert "Python Software Foundation License Version 2" in notice
    privacy = (ROOT / "docs/privacy-policy.md").read_text()
    assert all(section in privacy for section in ("## 中文", "## English", "无遥测", "No telemetry",
                                                  "history.sqlite", "GitHub Releases", "Diagnostics"))
    quickstart = (ROOT / "docs/quickstart-3min.md").read_text()
    assert all(section in quickstart for section in ("中文演示", "English demo", "测试连接", "Undo changes"))
    signoff = (ROOT / "docs/release-signoff-template.md").read_text()
    assert len(re.findall(r"^\| [1-9] \|", signoff, re.MULTILINE)) == 9
    assert len(re.findall(r"^\| Day [1-7] \|", signoff, re.MULTILINE)) == 7


PREVIEW_WORKFLOW = ROOT / ".github/workflows/desktop-preview.yml"


@pytest.fixture
def preview_workflow() -> dict:
    return yaml.load(PREVIEW_WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_desktop_preview_dispatch_permissions_and_gates(preview_workflow: dict) -> None:
    assert preview_workflow["name"] == "Desktop unsigned preview"
    assert set(preview_workflow["on"]) == {"workflow_dispatch"}
    inputs = preview_workflow["on"]["workflow_dispatch"]["inputs"]
    assert {key: (value["type"], value["default"]) for key, value in inputs.items()} == {
        "create_draft_release": ("boolean", "false"), "preview_tag": ("string", ""),
    }
    assert preview_workflow["permissions"] == {"contents": "read"}
    assert preview_workflow["concurrency"] == {
        "group": "desktop-preview-${{ github.ref }}", "cancel-in-progress": "false",
    }
    assert preview_workflow["env"] == {"PYTHON_VERSION": "3.12", "NODE_VERSION": "24", "PYINSTALLER_VERSION": "6.22.3"}
    assert "secrets." not in PREVIEW_WORKFLOW.read_text(encoding="utf-8").lower()

    jobs = preview_workflow["jobs"]
    assert set(jobs) == {"verify", "build-matrix", "assemble-preview"}
    assert {name: job["permissions"] for name, job in jobs.items() if "permissions" in job} == {
        "assemble-preview": {"contents": "write"},
    }
    assert jobs["build-matrix"]["needs"] == "verify"
    assert jobs["assemble-preview"]["needs"] == ["verify", "build-matrix"]
    for name, job in jobs.items():
        ref = "github.sha" if name == "verify" else "needs.verify.outputs.commit"
        assert job["steps"][0] == {
            "uses": "actions/checkout@v4", "with": {"ref": f"${{{{ {ref} }}}}", "persist-credentials": "false"},
        }
        for step in job["steps"]:
            assert not re.search(r"\$\{\{[^}]*\binputs\s*[.\[]", step.get("run", ""), re.IGNORECASE)

    verify = jobs["verify"]["steps"]
    version_step = next(step for step in verify if step.get("id") == "version")
    assert version_step["env"] == {"PREVIEW_TAG_INPUT": "${{ inputs.preview_tag }}"}
    commands = "\n".join(step.get("run", "") for step in verify)
    for command in (
        ".venv/bin/ruff check src tests scripts",
        (".venv/bin/mypy src/harness scripts/verify_release_bundle.py "
         "scripts/generate_release_checksums.py scripts/build_desktop_backend.py"),
        ".venv/bin/pytest -q tests/test_desktop_server.py tests/test_desktop_history.py tests/test_release_workflow.py",
        "npm --prefix desktop ci && npm --prefix desktop test",
    ):
        assert command in commands


def test_desktop_preview_native_unsigned_builds(preview_workflow: dict) -> None:
    build = preview_workflow["jobs"]["build-matrix"]
    assert build["runs-on"] == "${{ matrix.runner }}"
    assert build["timeout-minutes"] == "60"
    assert build["strategy"]["fail-fast"] == "false"
    assert [(row["target"], row["runner"], row["arch"], row["runner-arch"])
            for row in build["strategy"]["matrix"]["include"]] == [
        ("macos-arm64", "macos-15", "arm64", "ARM64"),
        ("macos-x64", "macos-15-intel", "x64", "X64"),
        ("windows-x64", "windows-2025", "x64", "X64"),
        ("linux-x64", "ubuntu-22.04", "x64", "X64"),
    ]
    steps = build["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    assert commands.index("scripts/build_desktop_backend.py --verify-only") < commands.index("npm --prefix desktop ci")
    platform_steps = {step["if"]: step for step in steps if "if" in step}
    mac = platform_steps["runner.os == 'macOS'"]
    windows = platform_steps["runner.os == 'Windows'"]
    linux = platform_steps["runner.os == 'Linux'"]
    for step in (mac, windows, linux):
        assert "--publish never" in step["run"]
        assert "desktop-preview.json" in step["run"]
        assert "app-update.yml" in step["run"]
    for step in (mac, windows):
        assert step["env"]["CSC_IDENTITY_AUTO_DISCOVERY"] == "false"
    for option in ('--mac dmg zip "--$RELEASE_ARCH"', "-c.mac.forceCodeSigning=false", "-c.mac.identity=null",
                   "-c.mac.hardenedRuntime=false", "-c.dmg.sign=false", "lipo -archs"):
        assert option in mac["run"]
    assert windows["shell"] == "pwsh"
    assert '--win nsis --x64 --publish never "-c.win.forceCodeSigning=false"' in windows["run"]
    assert not re.search(r"(?<!\S)-c\.win\.forceCodeSigning=false(?=\s|$)", windows["run"])
    assert "--linux AppImage deb --x64" in linux["run"]
    assert "dpkg-deb -x" in linux["run"] and "--appimage-extract" in linux["run"]
    assert [step["with"] for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")] == [
        {"name": "preview-${{ matrix.target }}-${{ github.run_attempt }}", "path": "candidate/",
         "if-no-files-found": "error", "compression-level": "0"},
    ]


def test_desktop_preview_bundle_checksums_and_optional_draft(preview_workflow: dict) -> None:
    steps = preview_workflow["jobs"]["assemble-preview"]["steps"]
    assert [step["with"] for step in steps if step.get("uses", "").startswith("actions/download-artifact@")] == [
        {"pattern": "preview-*-${{ github.run_attempt }}", "path": "native-artifacts", "merge-multiple": "false"},
    ]
    assemble = next(step for step in steps if step.get("name") == "Assemble and verify the preview bundle")
    checksums = "python scripts/generate_release_checksums.py --dir bundle"
    assert assemble["run"].strip().splitlines()[-2:] == [
        f"{checksums} --output bundle/{SUMS} --all-files", f"{checksums} --verify bundle/{SUMS}",
    ]
    upload = next(step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload["with"] == {
        "name": "desktop-unsigned-preview-${{ github.run_number }}", "path": "bundle/",
        "if-no-files-found": "error", "compression-level": "0",
    }
    draft = steps[-1]
    assert draft["if"] == "${{ inputs.create_draft_release }}"
    assert steps.index(assemble) < steps.index(upload) < steps.index(draft)
    assert draft["run"].index('"refs/tags/$PREVIEW_TAG"') < draft["run"].index('gh release create "$PREVIEW_TAG"')
    assert '--draft --prerelease --title "Coding Agent Harness $PREVIEW_TAG (Unsigned Preview)"' in draft["run"]
    assert "--notes-file - bundle/*" in draft["run"]
    assert "gh release edit" not in draft["run"]


def run_preview_python(step: dict, cwd: Path) -> subprocess.CompletedProcess[str]:
    _, script = step["run"].split("python - <<'PY'\n", 1)
    return subprocess.run([sys.executable, "-c", script.split("\nPY\n", 1)[0]],
                          cwd=cwd, check=False, capture_output=True, text=True)


def test_desktop_preview_writes_unsigned_builder_config(
    preview_workflow: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    step = next(step for step in preview_workflow["jobs"]["build-matrix"]["steps"]
                if step.get("name") == "Write unsigned preview builder config")
    assert_passed(run_preview_python(step, ROOT))

    config = json.loads((tmp_path / "desktop-preview.json").read_text(encoding="utf-8"))
    assert config["publish"] is None
    assert config["mac"]["forceCodeSigning"] is False
    assert config["mac"]["identity"] is None
    assert config["mac"]["hardenedRuntime"] is False
    assert config["dmg"]["sign"] is False
    assert config["win"]["forceCodeSigning"] is False


@pytest.mark.parametrize(("tag", "accepted"), [
    ("", True), ("v1.4.0-preview.QA-1.2", True), ("v1.4.0", False), ("v1.4.0-beta.1", False),
    ("v01.4.0-preview.1", False), ("v1.4.0-preview.1..2", False), ("v1.4.0-preview.1\nversion=bad", False),
    ("v1.4.0-preview.1$(false)", False),
])
def test_desktop_preview_validates_tags_offline(
    preview_workflow: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tag: str, accepted: bool,
) -> None:
    output = tmp_path / "outputs"
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    monkeypatch.setenv("GITHUB_SHA", commit)
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "42")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("PREVIEW_TAG_INPUT", tag)
    step = next(step for step in preview_workflow["jobs"]["verify"]["steps"] if step.get("id") == "version")
    result = run_preview_python(step, ROOT)
    if accepted:
        assert_passed(result)
        version = json.loads((ROOT / "desktop/package.json").read_text())["version"]
        assert output.read_text().splitlines() == [
            f"commit={commit}", f"version={version}", f"preview-tag={tag or f'v{version}-preview.42'}",
        ]
    else:
        assert result.returncode != 0
        assert not output.exists()


@pytest.mark.parametrize(("case", "error"), [
    ("complete", ""), ("missing-target", "four native preview artifacts"),
    ("latest.yml", "Unexpected update metadata"), ("installer.exe.blockmap", "Unexpected update metadata"),
    ("wrong-commit", "Invalid unsigned preview metadata"), ("wrong-version", "Invalid unsigned preview metadata"),
    ("signed", "Invalid unsigned preview metadata"), ("notarized", "Invalid unsigned preview metadata"),
    ("numeric-flag", "Invalid unsigned preview metadata"), ("wrong-assets", "Invalid unsigned preview metadata"),
])
def test_desktop_preview_assembles_allowlisted_assets_offline(
    preview_workflow: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, error: str,
) -> None:
    version = "1.4.0"
    attempt = "2"
    monkeypatch.setenv("RELEASE_COMMIT", COMMIT)
    monkeypatch.setenv("RELEASE_VERSION", version)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    (tmp_path / NOTICES).write_bytes(b"synthetic notices")
    expected_bundle = {NOTICES}
    for target, extensions in TARGETS.items():
        if target == "macos-x64" and case == "missing-target":
            continue
        dist, _ = make_candidate(tmp_path, f"v{version}", target)
        directory = tmp_path / "native-artifacts" / f"preview-{target}-{attempt}"
        directory.mkdir(parents=True)
        assets = sorted(path.name for path in dist.iterdir() if path.suffix[1:] in extensions)
        for name in assets:
            (directory / name).write_bytes((dist / name).read_bytes())
        expected_bundle.update(assets)
        metadata = {
            "target": target, "arch": target.rsplit("-", 1)[1], "version": version, "commit": COMMIT,
            "signed": False, "notarized": False, "unsigned_preview": True, "assets": assets,
        }
        if target == "windows-x64":
            if case.endswith((".yml", ".blockmap")):
                (directory / case).write_bytes(b"synthetic update metadata")
            metadata.update({
                "wrong-commit": {"commit": "b" * 40}, "wrong-version": {"version": "1.4.1"},
                "signed": {"signed": True}, "notarized": {"notarized": True},
                "numeric-flag": {"unsigned_preview": 1}, "wrong-assets": {"assets": []},
            }.get(case, {}))
        write_json(directory / "preview-metadata.json", metadata)

    step = next(step for step in preview_workflow["jobs"]["assemble-preview"]["steps"]
                if step.get("name") == "Assemble and verify the preview bundle")
    result = run_preview_python(step, tmp_path)
    bundle = tmp_path / "bundle"
    if error:
        assert result.returncode != 0
        assert error in result.stderr
        assert not bundle.exists()
    else:
        assert_passed(result)
        assert {path.name for path in bundle.iterdir()} == expected_bundle
