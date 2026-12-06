"""Text search shared by the local and Docker runtimes.

The CLI in this module also runs inside historical SWE-bench Python environments.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

IGNORED_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache"}


_LocalSearchResult = tuple[int, dict[str, int], dict[str, list[tuple[int, str]]]]


def _workspace_symlink_file(root: Path, path: Path) -> bool:
    try:
        target = path.resolve(strict=True)
        target.relative_to(root)
        return target.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def workspace_files(root: Path, base: Path, *, regular_only: bool = False) -> Iterator[str]:
    if base.is_symlink() and not _workspace_symlink_file(root, base):
        return
    if base.is_file():
        yield base.relative_to(root).as_posix()
        return
    pending = [base]
    while pending:
        directory = pending.pop()
        if directory != base and directory.is_symlink():
            continue
        try:
            with os.scandir(directory) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
        except OSError:
            continue
        prefix = "" if directory == root else directory.relative_to(root).as_posix() + "/"
        subdirs = []
        for entry in ordered:
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in IGNORED_DIRS:
                    subdirs.append(directory / entry.name)
                continue
            if entry.name == ".git":
                continue
            if entry.is_symlink():
                if not _workspace_symlink_file(root, directory / entry.name):
                    continue
            elif regular_only and not entry.is_file(follow_symlinks=False):
                continue
            yield prefix + entry.name
        pending.extend(reversed(subdirs))


def search_files(
    query: str, file_glob: str, paths: Iterable[str], read_file: Callable[[str], str],
    max_matches: int,
) -> _LocalSearchResult:
    prefilter: Callable[[str], re.Match[str] | None] | None
    try:
        pattern = re.compile(query)
    except re.error:
        pattern = re.compile(re.escape(query))
        prefilter = pattern.search
    else:
        # A match from an independently scanned line also exists within the
        # file for these context-free expressions. Skip escapes, anchors,
        # groups and repeats, including expressions that depend on a line
        # boundary or could backtrack across splitlines() separators.
        prefilter = None if re.search(r"[\\^$()*+?{]", query) else pattern.search

    match = pattern.search

    counts: dict[str, int] = {}
    excerpts: dict[str, list[tuple[int, str]]] = {}
    total = 0
    for path in paths:
        if file_glob and not (
            fnmatch.fnmatch(path, file_glob) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], file_glob)
        ):
            continue
        try:
            text = read_file(path)
        except (UnicodeDecodeError, OSError):
            continue
        if prefilter is not None and not prefilter(text):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if match(line):
                counts[path] = counts.get(path, 0) + 1
                total += 1
                if total <= max_matches:
                    excerpts.setdefault(path, []).append((number, line.strip()[:160]))
    return total, counts, excerpts


if __name__ == "__main__":
    root = Path.cwd()
    query, rel_dir, file_glob, max_matches = sys.argv[1:]
    relative = Path(rel_dir)
    if relative.is_absolute():
        raise SystemExit("Expected a repository-relative path")
    try:
        base = (root / relative).resolve()
        base.relative_to(root)
    except (RuntimeError, ValueError):
        raise SystemExit("Path escapes the repository")

    def read_workspace_file(rel_path: str) -> str:
        path = (root / rel_path).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            raise PermissionError(rel_path)
        if not path.is_file():
            raise FileNotFoundError(rel_path)
        return path.read_text(encoding="utf-8")

    print(json.dumps(search_files(
        query, file_glob, workspace_files(root, base), read_workspace_file, int(max_matches),
    )))
