"""Reject candidate regressions using only existing tests in fresh worktrees."""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from os.path import commonpath
from pathlib import PurePosixPath

from harness.runtime.base import CommandResult
from harness.runtime.docker import DockerSandboxRuntime
from harness.tools.verification import patch_changes

FAILURE_LINE = re.compile(r"^(?:FAILED|ERROR) ([^\n]+?::[^\n]+?)(?: - .*)?$", re.MULTILINE)
UNITTEST_FAILURE = re.compile(r"^(?:FAIL|ERROR): (.+)$", re.MULTILINE)
SYMPY_FAILURE = re.compile(r"^_+ (\S+\.py:test_\w+) _+$", re.MULTILINE)
TEST_PASS = re.compile(r"\b[1-9]\d* passed\b|^OK(?: \([^\n]+\))?$", re.MULTILINE)


@dataclass
class CandidateVerdict:
    status: str
    modules: list[str] = field(default_factory=list)
    baseline_failures: list[str] = field(default_factory=list)
    candidate_failures: list[str] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)
    detail: str = ""


def related_modules(source_paths: set[str], files: list[str]) -> list[str]:
    """Find whole test modules by source stem and package proximity."""
    tests = [
        PurePosixPath(name) for name in files
        if name.endswith(".py")
        and (PurePosixPath(name).stem.startswith("test_") or PurePosixPath(name).name == "tests.py")
    ]
    modules: set[str] = set()
    for name in sorted(source_paths):
        source = PurePosixPath(name)
        stems = {source.stem, f"{source.parent.name}_{source.stem}"}
        if source.name == "__init__.py":
            stems.add(source.parent.name)
        matched = [
            test for test in tests if test.stem.removeprefix("test_") in stems
            or test.name == "tests.py" and test.parent.name in stems
        ]
        if not matched:
            adjacent = [test for test in tests if source.parent / "tests" in test.parents]
            if not adjacent:
                return []
            modules.update(test.as_posix() for test in adjacent)
            continue

        scores = {test: len(PurePosixPath(commonpath((source.parent, test.parent))).parts) for test in matched}
        best = max(scores.values())
        modules.update(test.as_posix() for test, score in scores.items() if score == best)
    return sorted(modules)


def _test_command(repo: str, modules: list[str]) -> str:
    if repo == "django/django" and all(path.startswith("tests/") for path in modules):
        targets = [module.removeprefix("tests/").removesuffix(".py").replace("/", ".") for module in modules]
        return shlex.join(["python", "tests/runtests.py", "--parallel", "1", *targets])
    if repo == "sympy/sympy":
        return shlex.join(["python", "-W", "ignore::DeprecationWarning", "bin/test", *modules])
    return shlex.join(["python", "-m", "pytest", "-q", "--tb=no", "-r", "fE", "--disable-warnings", *modules])


def _failures(result: CommandResult, *, runner: str) -> set[str] | None:
    if result.timed_out or result.truncated:
        return None
    output = result.combined_output
    if result.exit_code == 0 and TEST_PASS.search(output):
        return set()
    if result.exit_code == 1:
        if runner == "sympy":
            summary = output.rpartition("tests finished:")[2]
            ids = SYMPY_FAILURE.findall(output)
            count = sum(map(int, re.findall(r"\b(\d+) (?:failed|exceptions?)\b", summary)))
            if TEST_PASS.search(summary) and count == len(ids):
                return set(ids)
            return None
        ids = (UNITTEST_FAILURE if runner == "django" else FAILURE_LINE).findall(output)
        if ids:
            return set(ids)
    return None


def verify_candidate(
    runtime_factory: Callable[[], DockerSandboxRuntime], repo: str, patch: str, timeout: int = 300,
) -> CandidateVerdict:
    if not patch.strip():
        return CandidateVerdict("empty_patch")
    try:
        changes = patch_changes(patch)
    except (SyntaxError, ValueError, UnicodeError) as exc:
        return CandidateVerdict("invalid_patch", detail=str(exc))
    if not changes.source_paths or changes.non_source_paths or changes.source != patch:
        return CandidateVerdict("non_source_changes")

    try:
        with runtime_factory() as baseline:
            modules = related_modules(changes.source_paths, baseline.list_files("."))
            if not modules:
                return CandidateVerdict("no_existing_test_modules")
            command = _test_command(repo, modules)
            runner = "sympy" if repo == "sympy/sympy" else (
                "django" if command.startswith("python tests/runtests.py ") else "pytest"
            )
            before = _failures(baseline.run_command(command, timeout=timeout), runner=runner)
            if before is None:
                return CandidateVerdict("baseline_unverified", modules)
        with runtime_factory() as candidate:
            try:
                candidate.apply_patch(patch)
            except RuntimeError as exc:
                return CandidateVerdict("patch_apply_failed", modules, detail=str(exc)[:400])
            after = _failures(candidate.run_command(command, timeout=timeout), runner=runner)
            if after is None:
                return CandidateVerdict("candidate_unverified", modules, sorted(before))
    except (OSError, RuntimeError) as exc:
        return CandidateVerdict("runtime_error", detail=str(exc)[:400])

    regressions = sorted(after - before)
    return CandidateVerdict(
        "regression" if regressions else "verified", modules, sorted(before), sorted(after), regressions,
    )
