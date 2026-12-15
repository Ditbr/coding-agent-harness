"""Validate repair patches and render reviewable Draft PR descriptions."""

from __future__ import annotations

import codecs
import ntpath
import re
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from typing import cast
from urllib.parse import urlsplit

from harness.config import redact_api_keys

from .log_parser import _bounded_excerpt

_GIT_QUOTED_PATH = r'"(?:[^"\\]|\\(?:[abfnrtv"\\]|[0-7]{3}))*"'
_DIFF_HEADER = re.compile(rf"^diff --git ({_GIT_QUOTED_PATH}|a/.*?) ({_GIT_QUOTED_PATH}|b/.+)$")
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@(?: .*)?$")
_FILE_MODE = re.compile(r"^(old mode|new mode|new file mode|deleted file mode) (100644|100755)$")
_INDEX = re.compile(r"^index [0-9a-f]+\.\.[0-9a-f]+(?: ([0-7]{6}))?$")
_FORBIDDEN_MODE = re.compile(r"^(?:old mode|new mode|new file mode|deleted file mode) (120000|160000)$")
_NONREGULAR_MODES = {"120000": "symbolic link", "160000": "submodule"}
_TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(")
_SKIP_MARKER = re.compile(
    r"\bpytest\s*\.\s*mark\s*\.\s*(?:skip|skipif|xfail)\b"
    r"|\bpytest\s*\.\s*(?:skip|xfail)\s*\("
    r"|@\s*unittest\s*\.\s*skip(?:If|Unless)?\b"
    r"|\bself\s*\.\s*skipTest\s*\("
)


@dataclass
class PatchPolicy:
    max_files: int = 10
    max_patch_bytes: int = 50_000
    forbidden_prefixes: tuple[str, ...] = (".github/workflows/", ".github/actions/")
    forbidden_filenames: tuple[str, ...] = (
        ".env", ".env.local", ".env.production", "id_rsa", "id_ed25519",
        ".gitattributes", ".gitmodules", ".pre-commit-config.yaml",
    )
    allow_test_deletions: bool = False
    allow_skip_markers: bool = False


@dataclass
class PatchValidationResult:
    ok: bool
    files: list[str]
    patch_bytes: int
    violations: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass
class _FileDiff:
    git_paths: tuple[str, str] | None = None
    old_path: str | None = None
    new_path: str | None = None
    rename_from: str | None = None
    rename_to: str | None = None
    modes: set[str] = field(default_factory=set)
    added_lines: list[str] = field(default_factory=list)
    removed_lines: list[str] = field(default_factory=list)

    def paths(self) -> list[str]:
        return [
            path for path in [
                *(self.git_paths or ()), self.old_path, self.new_path,
                self.rename_from, self.rename_to,
            ] if path is not None and path != "/dev/null"
        ]


def _diff_path(value: str, prefix: str = "") -> str:
    if value.startswith('"'):
        if not re.fullmatch(_GIT_QUOTED_PATH, value):
            raise ValueError("Invalid quoted path")
        escape_decode = cast(Callable[[bytes], tuple[bytes, int]], codecs.escape_decode)
        value = escape_decode(value[1:-1].encode())[0].decode("utf-8", errors="surrogateescape")
    return value.removeprefix(prefix)


def _is_test_path(path: str) -> bool:
    parts = path.split("/")
    return "tests" in parts[:-1] or any(
        fnmatchcase(parts[-1], pattern) for pattern in ("test_*.py", "*_test.py")
    )


def _parse_patch(patch: str, violations: list[str]) -> list[_FileDiff]:
    sections: list[_FileDiff] = []
    current: _FileDiff | None = None
    remaining = (0, 0)
    malformed = False
    for line in patch.split("\n"):
        line = line.removesuffix("\r")
        if line == r"\ No newline at end of file":
            continue
        if any(remaining):
            if line.startswith((" ", "-", "+")):
                old, new = remaining
                if line.startswith(("-", " ")):
                    old -= 1
                if line.startswith(("+", " ")):
                    new -= 1
                if min(old, new) < 0:
                    malformed = True
                remaining = (max(old, 0), max(new, 0))
                if line.startswith("+"):
                    cast(_FileDiff, current).added_lines.append(line[1:])
                elif line.startswith("-"):
                    cast(_FileDiff, current).removed_lines.append(line[1:])
                continue
            malformed = True
            remaining = (0, 0)

        try:
            if line.startswith("diff --git "):
                current = _FileDiff()
                sections.append(current)
                match = _DIFF_HEADER.fullmatch(line)
                if not match:
                    raise ValueError("Invalid Git header")
                current.git_paths = (_diff_path(match[1], "a/"), _diff_path(match[2], "b/"))
            elif line.startswith("--- "):
                if current is None or current.old_path is not None:
                    current = _FileDiff()
                    sections.append(current)
                current.old_path = _diff_path(line[4:].split("\t", 1)[0], "a/")
            elif line.startswith("+++ ") and current and current.new_path is None:
                current.new_path = _diff_path(line[4:].split("\t", 1)[0], "b/")
            elif line.startswith(("rename from ", "copy from ")) and current:
                if current.rename_from is not None:
                    raise ValueError("Duplicate source path")
                current.rename_from = _diff_path(line.split(" ", 2)[2])
            elif line.startswith(("rename to ", "copy to ")) and current:
                if current.rename_to is not None:
                    raise ValueError("Duplicate destination path")
                current.rename_to = _diff_path(line.split(" ", 2)[2])
            elif current and current.git_paths and (mode := _FILE_MODE.fullmatch(line)):
                current.modes.add(mode[1])
            elif current and current.git_paths and (mode := _FORBIDDEN_MODE.fullmatch(line)):
                violations.append(f"Forbidden file mode {mode[1]} ({_NONREGULAR_MODES[mode[1]]})")
            elif current and current.git_paths and (index := _INDEX.fullmatch(line)):
                file_mode = index[1]
                if file_mode in _NONREGULAR_MODES:
                    violations.append(f"Forbidden file mode {file_mode} ({_NONREGULAR_MODES[file_mode]})")
                elif file_mode not in (None, "100644", "100755"):
                    malformed = True
            elif current and current.old_path is not None and current.new_path is not None and (
                hunk := _HUNK_HEADER.fullmatch(line)
            ):
                remaining = (int(hunk[1] or 1), int(hunk[2] or 1))
            elif line and not (
                current and current.git_paths and line.startswith((
                    "similarity index ", "dissimilarity index ",
                ))
            ):
                malformed = True
        except ValueError:
            malformed = True

    for section in sections:
        if not (
            section.added_lines or section.removed_lines or section.rename_from is not None
            or {"old mode", "new mode"} <= section.modes
            or section.modes & {"new file mode", "deleted file mode"}
        ):
            malformed = True
        for before, after in [
            (section.old_path, section.new_path), (section.rename_from, section.rename_to),
        ]:
            if (before is None) != (after is None) or before == after == "/dev/null":
                malformed = True
            if before is not None and section.git_paths is not None:
                git_before, git_after = section.git_paths
                if before not in ("/dev/null", git_before) or after not in ("/dev/null", git_after):
                    malformed = True
        if (
            section.git_paths
            and section.git_paths[0] != section.git_paths[1]
            and section.rename_from is None
        ):
            malformed = True
        if (
            section.git_paths and "/dev/null" in section.git_paths
            or section.rename_from == "/dev/null" or section.rename_to == "/dev/null"
        ):
            malformed = True
    if malformed or any(remaining) or not sections:
        violations.append("Malformed or unsupported unified diff")
    return sections


def validate_ci_patch(patch: str, policy: PatchPolicy | None = None) -> PatchValidationResult:
    """Check a unified diff without applying it or inspecting the working tree."""
    policy = policy if policy is not None else PatchPolicy()
    patch_bytes = len(patch.encode("utf-8"))
    violations: list[str] = []
    if patch_bytes > policy.max_patch_bytes:
        violations.append(f"Patch exceeds max_patch_bytes ({patch_bytes} > {policy.max_patch_bytes})")
    if not patch.strip():
        violations.append("Empty patch")
        return PatchValidationResult(False, [], patch_bytes, violations)

    sections = _parse_patch(patch, violations)
    forbidden_prefixes = tuple(prefix.casefold() for prefix in policy.forbidden_prefixes)
    forbidden_filenames = {name.casefold() for name in policy.forbidden_filenames}
    paths = list(dict.fromkeys(path for section in sections for path in section.paths()))
    files: list[str] = []
    for path in paths:
        portable_path = path.replace("\\", "/")
        parts = portable_path.split("/")
        if (
            not path or portable_path.startswith("/") or ntpath.splitdrive(path)[0]
            or ".." in parts or any(unicodedata.category(c) in ("Cc", "Cs") for c in path)
        ):
            violations.append(f"Unsafe patch path: {path!r}")
            files.append(path)
            continue
        normalized = "/".join(part for part in parts if part not in ("", "."))
        if not normalized:
            violations.append(f"Unsafe patch path: {path!r}")
            files.append(path)
            continue
        files.append(normalized)
        folded = normalized.casefold()
        if (
            folded.startswith(forbidden_prefixes)
            or folded in forbidden_filenames
            or folded.rsplit("/", 1)[-1] in forbidden_filenames
        ):
            violations.append(f"Forbidden patch path: {normalized}")

    files = list(dict.fromkeys(files))
    if not files:
        violations.append("Patch has no changed files")
    if len(files) > policy.max_files:
        violations.append(f"Patch exceeds max_files ({len(files)} > {policy.max_files})")

    for section in sections:
        test_paths = [path for path in section.paths() if _is_test_path(path.replace("\\", "/"))]
        if not test_paths:
            continue
        test_path = test_paths[0]
        if not policy.allow_test_deletions:
            if "deleted file mode" in section.modes or section.new_path == "/dev/null":
                violations.append(f"Test file deletion: {test_path}")
            removed = {
                match[1] for line in section.removed_lines if (match := _TEST_DEF.match(line))
            }
            added = {
                match[1] for line in section.added_lines if (match := _TEST_DEF.match(line))
            }
            for name in sorted(removed - added):
                violations.append(f"Test function deletion: {test_path} ({name})")
        if not policy.allow_skip_markers:
            for line in section.added_lines:
                if match := _SKIP_MARKER.search(line):
                    violations.append(f"Test skip marker: {test_path} ({match[0]})")

    return PatchValidationResult(not violations, files, patch_bytes, list(dict.fromkeys(violations)))


@dataclass
class PRReportData:
    repo: str
    run_id: int | str
    run_url: str
    commit_sha: str
    branch_name: str
    root_cause: str
    changed_files: list[str]
    repro_cmd: str
    repro_before_output: str
    repro_after_output: str
    regression_cmd: str
    regression_output: str
    steps: int
    seconds: float
    cost_cny: float
    model: str


def _inline_code(value: str) -> str:
    value = " ".join(value.splitlines())
    fence = "`" * (1 + max((len(run) for run in re.findall(r"`+", value)), default=0))
    return f"{fence} {value} {fence}"


def _output_block(value: str) -> str:
    output = _bounded_excerpt(value, 3000)
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", output)), default=0))
    return f"{fence}text\n{output}\n{fence}"


def render_pr_body(data: PRReportData, *, secrets: tuple[str, ...] = ()) -> str:
    """Render Markdown with credentials removed before formatting and truncation."""
    secrets = tuple(secret for secret in secrets if secret)

    def redact(value: int | str) -> str:
        return redact_api_keys(str(value), secrets)

    safe_url = redact(data.run_url)
    try:
        parsed_url = urlsplit(safe_url)
        linkable = (
            parsed_url.scheme in ("https", "http") and bool(parsed_url.hostname)
            and not re.search(r"[\s<>]", safe_url)
        )
    except ValueError:
        linkable = False
    run_url = f"<{safe_url}>" if linkable else _inline_code(safe_url)
    root_cause = " ".join(redact(data.root_cause).split())
    root_cause = re.sub(r"([&<>\\`*_{}\[\]()#+!|~])", r"\\\1", root_cause)
    changed = "\n".join(f"- {_inline_code(redact(path))}" for path in data.changed_files)

    report = "\n".join([
        "## CI self-healing report",
        "",
        f"- Repository: {_inline_code(redact(data.repo))}",
        f"- Workflow run {_inline_code(redact(data.run_id))}: {run_url}",
        f"- Failing commit: {_inline_code(redact(data.commit_sha))}",
        f"- Repair branch: {_inline_code(redact(data.branch_name))}",
        "",
        "## Root cause",
        "",
        root_cause,
        "",
        "## Changed files",
        "",
        changed or "No changed files recorded.",
        "",
        "## Verification",
        "",
        f"### Before the fix\n\n{_inline_code(redact(data.repro_cmd))}\n",
        _output_block(redact(data.repro_before_output)),
        "",
        f"### After the fix\n\n{_inline_code(redact(data.repro_cmd))}\n",
        _output_block(redact(data.repro_after_output)),
        "",
        f"### Regression checks\n\n{_inline_code(redact(data.regression_cmd))}\n",
        _output_block(redact(data.regression_output)),
        "",
        "## Execution",
        "",
        f"- Model: {_inline_code(redact(data.model))}",
        f"- Steps: {data.steps} · Elapsed: {data.seconds:.1f}s · Cost: ¥{data.cost_cny:.4f}",
        "",
        "## Review checklist",
        "",
        "- [ ] Confirm the root cause and review the full diff.",
        "- [ ] Confirm the reproduction and regression results.",
        "- [ ] Confirm workflows and test coverage are preserved.",
        "",
    ])
    return redact_api_keys(report, secrets)
