"""Assemble verified native candidates and recheck their bytes before publication."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TypedDict

from generate_release_checksums import _sha256

TARGETS = {
    "macos-arm64": ("arm64", (".dmg", ".zip"), ("signed", "notarized", "verified"), "-mac"),
    "macos-x64": ("x64", (".dmg", ".zip"), ("signed", "notarized", "verified"), "-mac"),
    "windows-x64": ("x64", (".exe",), ("signed", "verified"), ""),
    "linux-x64": ("x64", (".AppImage", ".deb"), ("verified",), "-linux"),
}
SEMVER_NUMBER = r"(?:0|[1-9][0-9]*)"
TAG = re.compile(rf"v{SEMVER_NUMBER}\.{SEMVER_NUMBER}\.{SEMVER_NUMBER}(?:-beta\.{SEMVER_NUMBER})?")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
SHA512 = re.compile(r"[A-Za-z0-9+/]{86}==")
METADATA = "build-metadata.json"
NOTICES = "THIRD_PARTY_NOTICES.txt"
SUMS = "SHA256SUMS.txt"
RECORD = "RELEASE_RECORD.json"


class Version(TypedDict):
    tag: str
    version: str
    channel: str
    prerelease: bool


def version_info(tag: str) -> Version:
    if TAG.fullmatch(tag) is None:
        raise ValueError("expected vX.Y.Z or vX.Y.Z-beta.N")
    beta = "-beta." in tag
    return {"tag": tag, "version": tag[1:], "channel": "beta" if beta else "stable",
            "prerelease": beta}


def safe_name(name: str) -> str:
    if NAME.fullmatch(name) is None or name.endswith("."):
        raise ValueError(f"unsafe release filename {name!r}")
    return name


def check_path(path: Path, *, directory: bool = False) -> None:
    if ".." in path.parts:
        raise ValueError("path traversal is forbidden")
    info = path.lstat()
    if stat.S_IFMT(info.st_mode) != (
        stat.S_IFDIR if directory else stat.S_IFREG
    ) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"expected a regular {'directory' if directory else 'file'}: {path.name!r}")


def read_json(path: Path) -> dict[str, object]:
    check_path(path)
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise TypeError(f"{path.name}: expected a JSON object")
    return value


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def names_in(directory: Path) -> set[str]:
    check_path(directory, directory=True)
    names: set[str] = set()
    for path in directory.iterdir():
        check_path(path)
        names.add(safe_name(path.name))
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("case-insensitive asset filename collision")
    return names


def check_target(
    target: str, metadata: dict[str, object], version: Version, commit: str,
) -> None:
    arch, _, checks, _ = TARGETS[target]
    for key, expected in (("target", target), ("arch", arch), ("tag", version["tag"]),
                          ("version", version["version"]), ("commit", commit)):
        if metadata.get(key) != expected:
            raise ValueError(f"{target}: inconsistent {key}")
    for flag in checks:
        if metadata.get(flag) is not True:
            raise ValueError(f"{target}: {flag} must be true")
    if metadata.keys() - {"target", "arch", "tag", "version", "commit", "assets", *checks}:
        raise ValueError(f"{target}: unexpected build metadata field")


def update_name(target: str, version: Version) -> str:
    channel = "beta" if version["prerelease"] else "latest"
    return f"{channel}{TARGETS[target][3]}.yml"


def required_assets(target: str, version: Version) -> set[str]:
    arch, extensions, _, _ = TARGETS[target]
    # electron-builder expands ${arch} according to the target extension.
    arch_names = {".AppImage": "x86_64", ".deb": "amd64"}
    prefix = f"Coding-Agent-Harness-{version['version']}"
    return {f"{prefix}-{arch_names.get(ext, arch)}{ext}" for ext in extensions} | {
        update_name(target, version),
    }


def allowed_assets(required: set[str]) -> set[str]:
    return required | {f"{name}.blockmap" for name in required if name.endswith((".zip", ".exe"))}


def check_target_assets(target: str, names: set[str], version: Version) -> None:
    required = required_assets(target, version)
    if missing := required - names:
        raise ValueError(f"{target}: missing candidate assets {sorted(missing)}")
    if unexpected := names - allowed_assets(required):
        raise ValueError(f"{target}: unexpected candidate assets {sorted(unexpected)}")


def stage_target(args: argparse.Namespace) -> None:
    version = version_info(args.tag)
    target, dist, output = args.target, args.dist_dir, args.out_dir
    if COMMIT.fullmatch(args.commit) is None:
        raise ValueError("expected a full Git commit SHA")
    arch, _, checks, _ = TARGETS[target]
    evidence: dict[str, object] = {
        "target": target, "arch": arch, "tag": args.tag, "version": version["version"],
        "commit": args.commit, **{flag: getattr(args, flag) for flag in checks},
    }
    check_target(target, evidence, version, args.commit)
    check_path(dist, directory=True)
    names = {path.name for path in dist.iterdir()} & allowed_assets(required_assets(target, version))
    check_target_assets(target, names, version)
    for name in names:
        check_path(dist / name)
    candidate_updates(dist / update_name(target, version), target, version, names)
    output.mkdir(parents=True)
    for name in sorted(names):
        shutil.copyfile(dist / name, output / name)
    (output / METADATA).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


def read_update(path: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    # Accept only the flat scalar fields and files sequence emitted by our builder config.
    fields: dict[str, str] = {}
    files: list[dict[str, str]] = []
    in_files = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        if line == "files:" and not files and not in_files:
            in_files = True
            continue
        entry = re.fullmatch(r" {0,2}- (url): (.+)", line) if in_files else None
        if entry:
            files.append({"url": safe_name(entry[2])})
            continue
        attribute = re.fullmatch(r" {2,4}(sha512|size|blockMapSize): (.+)", line)
        if in_files and files and attribute and attribute[1] not in files[-1]:
            files[-1][attribute[1]] = attribute[2]
            continue
        field = re.fullmatch(r"(version|path|sha512|releaseDate|stagingPercentage): (.+)", line)
        if field is None or field[1] in fields:
            raise ValueError(f"{path.name}: unsupported or duplicate update metadata field")
        in_files = False
        fields[field[1]] = field[2]
    if not files:
        raise ValueError(f"{path.name}: missing update files")
    return fields, files


def candidate_updates(
    path: Path, target: str, version: Version, assets: set[str],
) -> tuple[dict[str, str], list[dict[str, str]]]:
    fields, files = read_update(path)
    if fields.get("version") != version["version"]:
        raise ValueError(f"{path.name}: wrong update version")
    if "releaseDate" in fields and not re.fullmatch(
        r"'?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z'?", fields["releaseDate"],
    ):
        raise ValueError(f"{path.name}: invalid release date")
    rollout = fields.get("stagingPercentage")
    if rollout is not None and (not re.fullmatch(r"[0-9]{1,3}", rollout) or int(rollout) > 100):
        raise ValueError(f"{path.name}: invalid staging percentage")
    primary_suffix = {"macos-arm64": ".zip", "macos-x64": ".zip",
                      "windows-x64": ".exe", "linux-x64": ".AppImage"}[target]
    suffixes = (primary_suffix, ".deb") if target == "linux-x64" else (primary_suffix,)
    referenced: set[str] = set()
    for entry in files:
        name, digest = entry["url"], entry.get("sha512", "")
        if (name not in assets or name in referenced or not name.endswith(suffixes)
                or not SHA512.fullmatch(digest)):
            raise ValueError(f"{path.name}: invalid update entry for {name!r}")
        referenced.add(name)
        asset = path.parent / name
        with asset.open("rb") as stream:
            actual = base64.b64encode(hashlib.file_digest(stream, "sha512").digest()).decode("ascii")
        size = str(asset.stat().st_size)
        if digest != actual or entry.get("size", size) != size:
            raise ValueError(f"{path.name}: update asset digest or size mismatch")
        if "blockMapSize" in entry and not re.fullmatch(r"[1-9][0-9]*", entry["blockMapSize"]):
            raise ValueError(f"{path.name}: invalid block map size")
    if not any(name.endswith(primary_suffix) for name in referenced):
        raise ValueError(f"{path.name}: missing {primary_suffix} update entry")
    if (fields.get("path"), fields.get("sha512")) != (files[0]["url"], files[0]["sha512"]):
        raise ValueError(f"{path.name}: inconsistent legacy update fields")
    return fields, files


def merge_mac_updates(
    output: Path, updates: list[tuple[dict[str, str], list[dict[str, str]]]],
) -> None:
    entries: dict[str, dict[str, str]] = {}
    fields = updates[0][0]
    for header, files in updates:
        if header.get("stagingPercentage") != fields.get("stagingPercentage"):
            raise ValueError("macOS update metadata disagrees on staging percentage")
        for entry in files:
            if entry["url"] in entries:
                raise ValueError("duplicate macOS update entry")
            entries[entry["url"]] = entry
    lines = [f"version: {fields['version']}", "files:"]
    for entry in entries.values():
        lines.append(f"  - url: {entry['url']}")
        lines.extend(f"    {key}: {value}" for key, value in entry.items() if key != "url")
    lines.extend(f"{key}: {value}" for key, value in fields.items() if key != "version")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def checksums(directory: Path, *args: str) -> None:
    script = Path(__file__).with_name("generate_release_checksums.py")
    subprocess.run([sys.executable, str(script), "--dir", str(directory), *args], check=True)


def asset_digests(directory: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for line in (directory / SUMS).read_text(encoding="utf-8").splitlines():
        digest, sep, name = line.partition("  ")
        if not sep or SHA256.fullmatch(digest) is None or safe_name(name) in digests:
            raise ValueError("invalid checksum manifest")
        digests[name] = digest
    return digests


def assemble(args: argparse.Namespace) -> None:
    version = version_info(args.tag)
    root, out, notices = args.staging_root, args.out_dir, args.notices
    if COMMIT.fullmatch(args.commit) is None:
        raise ValueError("expected a full Git commit SHA")
    check_path(root, directory=True)
    check_path(notices)
    if {path.name for path in root.iterdir()} != set(TARGETS):
        raise ValueError("expected exactly the four native target directories")
    if ".." in out.parts or out.resolve().is_relative_to(root.resolve()):
        raise ValueError("output must be outside staging and contain no traversal")
    if out.exists() or out.is_symlink():
        check_path(out, directory=True)
        if any(out.iterdir()):
            raise ValueError("output directory must be empty")

    summaries: dict[str, dict[str, object]] = {}
    sources: dict[str, Path] = {}
    seen: set[str] = set()
    mac_updates: list[tuple[dict[str, str], list[dict[str, str]]]] = []
    for target in TARGETS:
        directory = root / target
        names = names_in(directory)
        metadata = read_json(directory / METADATA)
        check_target(target, metadata, version, args.commit)
        names.remove(METADATA)
        check_target_assets(target, names, version)
        if "assets" in metadata:
            raise ValueError(f"{target}: staging metadata cannot declare release assets")
        summaries[target] = {**metadata, "assets": sorted(names)}
        update = update_name(target, version)
        parsed = candidate_updates(directory / update, target, version, names)
        if target.startswith("macos-"):
            mac_updates.append(parsed)
            names.remove(update)
        for name in sorted(names):
            if name.casefold() in seen:
                raise ValueError(f"duplicate candidate filename {name!r}")
            seen.add(name.casefold())
            sources[name] = directory / name
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".release-") as temp:
        output = Path(temp) / "bundle"
        output.mkdir()
        for name, source in sources.items():
            shutil.copyfile(source, output / name)
        shutil.copyfile(notices, output / NOTICES)
        merge_mac_updates(output / update_name("macos-arm64", version), mac_updates)
        checksums(output, "--all-files", "--output", str(output / SUMS))
        checksums(output, "--verify", str(output / SUMS))
        record = {
            **version, "commit": args.commit, "run_id": args.run_id, "run_number": args.run_number,
            "targets": summaries, "assets": asset_digests(output), "checksums_file": SUMS,
            "checksums_sha256": _sha256(output / SUMS),
            "approval": {"approved": False, "approved_by": None},
        }
        (output / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        output.rename(out)


def approval_reviewer(path: Path, record_sha256: str) -> str:
    check_path(path)
    reviews = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not isinstance(reviews, list):
        raise TypeError("expected GitHub environment review history")
    for review in reviews:
        if not isinstance(review, dict) or review.get("state") != "approved":
            continue
        comment = review.get("comment")
        if not isinstance(comment, str) or comment.strip() != f"Release record SHA-256: {record_sha256}":
            continue
        user = review.get("user", {})
        login = user.get("login") if isinstance(user, dict) else None
        environments = review.get("environments", [])
        if (isinstance(user, dict) and user.get("type") == "User"
                and isinstance(login, str) and re.fullmatch(r"[A-Za-z0-9-]{1,39}", login)
                and isinstance(environments, list) and any(
                    isinstance(env, dict) and env.get("name") == "release-approval"
                    for env in environments
                )):
            return login
    raise ValueError("publication requires release-approval from a human for this record SHA-256")


def verify_publish(args: argparse.Namespace) -> None:
    record_sha256 = _sha256(args.record)
    reviewer = approval_reviewer(args.reviews, record_sha256)
    directory = args.bundle_dir
    names = names_in(directory)
    record = read_json(args.record)
    if (directory / RECORD).read_bytes() != args.record.read_bytes():
        raise ValueError("draft release record differs from the sealed record")
    tag, commit = args.tag, args.commit
    if (COMMIT.fullmatch(commit) is None or record.get("commit") != commit
            or record.get("run_id") != args.run_id):
        raise ValueError("release record differs from the approved workflow run or commit")
    version = version_info(tag)
    if any(record.get(key) != value for key, value in version.items()):
        raise ValueError("inconsistent release version or channel")
    targets = record.get("targets")
    if not isinstance(targets, dict) or targets.keys() != TARGETS.keys():
        raise ValueError("release record is missing a native target")
    claimed: set[str] = {NOTICES}
    for target, metadata in targets.items():
        if not isinstance(metadata, dict):
            raise TypeError(f"{target}: invalid matrix record")
        check_target(target, metadata, version, commit)
        assets = metadata.get("assets")
        if not isinstance(assets, list) or any(not isinstance(name, str) for name in assets):
            raise ValueError(f"{target}: invalid asset list")
        target_names = {safe_name(name) for name in assets}
        if len(target_names) != len(assets):
            raise ValueError(f"{target}: duplicate recorded asset")
        check_target_assets(target, target_names, version)
        shared = claimed & target_names
        if shared and (target != "macos-x64" or shared != {update_name(target, version)}):
            raise ValueError(f"{target}: conflicting asset ownership")
        claimed |= target_names
    if names != claimed | {SUMS, RECORD}:
        raise ValueError("bundle has missing or unrecorded files")
    if record.get("checksums_file") != SUMS or _sha256(directory / SUMS) != record.get("checksums_sha256"):
        raise ValueError("SHA-256 manifest differs from the release record")
    checksums(directory, "--verify", str(directory / SUMS))
    digests = asset_digests(directory)
    if digests.keys() != claimed or digests != record.get("assets"):
        raise ValueError("SHA-256 entries do not match the release record")
    print(json.dumps({"tag": tag, "commit": commit, "record_sha256": record_sha256,
                      "approval": {"approved": True, "approved_by": reviewer}}))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check-tag")
    check.add_argument("--tag", required=True)
    check.add_argument("--package-json", type=Path, required=True)
    stage = commands.add_parser("stage-target")
    stage.add_argument("--target", choices=TARGETS, required=True)
    for option in ("dist-dir", "out-dir"):
        stage.add_argument(f"--{option}", type=Path, required=True)
    for option in ("tag", "commit"):
        stage.add_argument(f"--{option}", required=True)
    for option in ("signed", "notarized", "verified"):
        stage.add_argument(f"--{option}", action="store_true")
    assembly = commands.add_parser("assemble")
    for option in ("staging-root", "out-dir", "notices"):
        assembly.add_argument(f"--{option}", type=Path, required=True)
    for option in ("tag", "commit", "run-id", "run-number"):
        assembly.add_argument(f"--{option}", required=True)
    publish = commands.add_parser("verify-publish")
    for option in ("bundle-dir", "record", "reviews"):
        publish.add_argument(f"--{option}", type=Path, required=True)
    for option in ("tag", "commit", "run-id"):
        publish.add_argument(f"--{option}", required=True)
    args = parser.parse_args()
    try:
        if args.command == "check-tag":
            version = version_info(args.tag)
            if read_json(args.package_json).get("version") != version["version"]:
                raise ValueError("tag must match desktop/package.json version")
            print(json.dumps(version))
        elif args.command == "stage-target":
            stage_target(args)
        elif args.command == "assemble":
            assemble(args)
        else:
            verify_publish(args)
    except (OSError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Release gate: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
