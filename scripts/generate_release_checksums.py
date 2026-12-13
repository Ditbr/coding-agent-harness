"""Generate or verify a SHA-256 manifest for a flat release asset directory."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

ARTIFACT_SUFFIXES = (
    ".dmg", ".zip", ".exe", ".msi", ".appimage", ".deb", ".rpm", ".tar.gz", ".blockmap", ".yml",
)
CHECKSUM_LINE = re.compile(r"([0-9a-f]{64})  (.+)")


def _validate_filename(name: str) -> None:
    if (
        name in {"", "-", ".", ".."} or any(char in name for char in "/\\:")
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
    ):
        raise ValueError(f"invalid artifact filename {name!r}")


def _reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _sha256(path: Path) -> str:
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or _reparse_point(info):
            raise ValueError("symbolic links and reparse points are forbidden")
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected a regular file")
        with path.open("rb") as source:
            if not os.path.samestat(info, os.fstat(source.fileno())):
                raise ValueError("file changed while opening it")
            return hashlib.file_digest(source, "sha256").hexdigest()
    except OSError as exc:
        raise ValueError(exc.strerror or type(exc).__name__) from exc


def _artifact_names(
    directory: Path, root: Path, output: Path, files: list[Path], *, all_files: bool,
) -> list[str]:
    if files:
        names = []
        for path in files:
            if (
                ".." in path.parts or (path.anchor and not path.is_absolute())
                or path.absolute().parent not in {directory, root}
            ):
                raise ValueError(f"expected a file directly in the artifact directory: {path.name!r}")
            _validate_filename(path.name)
            if root / path.name == output:
                raise ValueError("the output manifest cannot be listed as an artifact")
            names.append(path.name)
        if len(set(names)) != len(names):
            raise ValueError("duplicate artifact filenames")
    else:
        names = []
        for path in root.iterdir():
            if path == output or not (all_files or path.name.lower().endswith(ARTIFACT_SUFFIXES)):
                continue
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode) and not _reparse_point(info):
                continue
            _validate_filename(path.name)
            names.append(path.name)
    if not names:
        raise ValueError("no release artifacts found")
    return sorted(names)


def _generate(directory: Path, root: Path, output: Path, files: list[Path], *, all_files: bool) -> None:
    output = output.parent.resolve(strict=True) / output.name
    lines = []
    for name in _artifact_names(directory, root, output, files, all_files=all_files):
        try:
            digest = _sha256(root / name)
        except ValueError as exc:
            raise ValueError(f"{name!r}: {exc}") from exc
        lines.append(f"{digest}  {name}\n")
    with tempfile.TemporaryDirectory(dir=output.parent) as staging:
        temporary = Path(staging) / output.name
        temporary.write_text("".join(lines), encoding="utf-8", newline="\n")
        temporary.replace(output)


def _verify(manifest: Path, root: Path) -> int:
    seen: set[str] = set()
    failed = False
    with manifest.open("rb") as source:
        for number, raw in enumerate(source, start=1):
            try:
                line = raw.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8")
                match = CHECKSUM_LINE.fullmatch(line)
                if not raw.endswith(b"\n") or match is None:
                    raise ValueError("invalid SHA-256 manifest line")
                expected, name = match.groups()
                _validate_filename(name)
                if name in seen:
                    raise ValueError(f"duplicate artifact filename {name!r}")
                seen.add(name)
                try:
                    actual = _sha256(root / name)
                except ValueError as exc:
                    raise ValueError(f"{name!r}: {exc}") from exc
                if actual != expected:
                    raise ValueError(f"{name!r}: SHA-256 mismatch (expected {expected}, got {actual})")
            except (UnicodeError, ValueError) as exc:
                print(f"Manifest line {number}: {exc}", file=sys.stderr)
                failed = True
    if not seen and not failed:
        print("Manifest is empty", file=sys.stderr)
        return 1
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="specific files from one directory")
    parser.add_argument("--dir", type=Path, help="directory containing the release assets")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="write the SHA-256 manifest to this file")
    mode.add_argument("--verify", type=Path, help="verify an existing SHA-256 manifest")
    parser.add_argument("--all-files", action="store_true", help="include all regular files in a scan")
    args = parser.parse_args()
    if args.verify is not None and (args.files or args.all_files):
        parser.error("--verify cannot be combined with files or --all-files")

    directory = args.dir
    files = args.files
    if directory is not None:
        files = [directory / path if path.parent == Path(".") else path for path in files]
    elif args.verify is not None:
        directory = args.verify.parent
    else:
        directory = files[0].parent if files else Path.cwd()
    directory = directory.absolute()
    try:
        root = directory.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("expected an artifact directory")
        if args.verify is not None:
            return _verify(args.verify, root)
        _generate(directory, root, args.output, files, all_files=args.all_files)
    except OSError as exc:
        print(exc.strerror or type(exc).__name__, file=sys.stderr)
        return 1
    except (RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
