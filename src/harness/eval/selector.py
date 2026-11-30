"""Verify candidates against existing tests and independent issue reproducers."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from os.path import commonpath
from pathlib import Path, PurePosixPath

from harness.runtime.base import CommandResult
from harness.runtime.docker import DockerSandboxRuntime
from harness.tools.verification import patch_changes

FAILURE_LINE = re.compile(r"^(?:FAILED|ERROR) ([^\n]+?::[^\n]+?)(?: - .*)?$", re.MULTILINE)
UNITTEST_FAILURE = re.compile(r"^(?:FAIL|ERROR): (.+)$", re.MULTILINE)
SYMPY_FAILURE = re.compile(r"^_+ (\S+\.py:test_\w+) _+$", re.MULTILINE)
REPRODUCER_RUNNER = """
import sys
scope = {"__name__": "__main__"}
exec(compile(sys.argv[1], "<issue reproducer>", "exec"), scope)
result = scope["check"]()
if type(result) is not bool:
    raise TypeError("check() must return a bool")
print("HARNESS_REPRODUCER_PASS" if result else "HARNESS_REPRODUCER_FAIL")
sys.exit(0 if result else 1)
"""
TEST_PASS = re.compile(r"\b[1-9]\d* passed\b|^OK(?: \([^\n]+\))?$", re.MULTILINE)


@dataclass
class CandidateVerdict:
    status: str
    modules: list[str] = field(default_factory=list)
    baseline_failures: list[str] = field(default_factory=list)
    candidate_failures: list[str] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)
    detail: str = ""
    reproductions: dict[str, str] = field(default_factory=dict)
    source_paths: list[str] = field(default_factory=list)


def load_reproducers(path: Path, instance_ids: set[str]) -> dict[str, dict[str, str]]:
    """Load independently prepared, named Python checks for every task."""
    reproducers = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(reproducers, dict):
        raise TypeError("Reproducers must be a JSON object keyed by instance ID")
    for iid in sorted(instance_ids):
        checks = reproducers.get(iid)
        if not isinstance(checks, dict) or not checks or any(
            not name.strip() or not isinstance(source, str) or not source.strip()
            or "\0" in source or len(source.encode("utf-8")) > 16_000
            for name, source in checks.items()
        ):
            raise ValueError(f"{iid} requires named Python reproducers of at most 16 KB each")
    return reproducers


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


def _run_reproducer(runtime: DockerSandboxRuntime, source: str, timeout: int) -> str:
    command = shlex.join(["python", "-c", REPRODUCER_RUNNER, source])
    result = runtime.run_command(command, timeout=timeout)
    if result.timed_out or result.truncated:
        return "unverified"
    outcome = result.stdout.rstrip().splitlines()[-1:]
    if result.exit_code == 0 and outcome == ["HARNESS_REPRODUCER_PASS"]:
        return "passed"
    if result.exit_code == 1 and outcome == ["HARNESS_REPRODUCER_FAIL"]:
        return "failed"
    return "unverified"


def check_baseline_reproducers(
    runtime_factory: Callable[[], DockerSandboxRuntime], reproducers: dict[str, str], timeout: int,
) -> dict[str, str]:
    """Only a completed check that returns False demonstrates the bug on the baseline."""
    outcomes = {}
    for name, source in reproducers.items():
        try:
            with runtime_factory() as baseline:
                outcomes[name] = _run_reproducer(baseline, source, timeout)
        except (OSError, RuntimeError):
            outcomes[name] = "unverified"
    return outcomes


def verify_candidate(
    runtime_factory: Callable[[], DockerSandboxRuntime], repo: str, patch: str, timeout: int = 300,
    *, reproducers: dict[str, str] | None = None,
    baseline_reproductions: dict[str, str] | None = None,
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
    verdict = CandidateVerdict(
        "regression" if regressions else "reproduction_missing",
        modules, sorted(before), sorted(after), regressions,
        source_paths=sorted(changes.source_paths),
    )
    if regressions or not reproducers:
        return verdict

    if baseline_reproductions is None:
        baseline_reproductions = check_baseline_reproducers(runtime_factory, reproducers, timeout)
    if any(baseline_reproductions.get(name) != "failed" for name in reproducers):
        verdict.status = "reproduction_baseline_unverified"
        return verdict

    for name, source in reproducers.items():
        try:
            with runtime_factory() as candidate:
                candidate.apply_patch(patch)
                verdict.reproductions[name] = _run_reproducer(candidate, source, timeout)
        except (OSError, RuntimeError) as exc:
            verdict.reproductions[name] = "unverified"
            verdict.detail = str(exc)[:400]

    outcomes = set(verdict.reproductions.values())
    if "failed" in outcomes:
        verdict.status = "reproduction_failed"
    elif "unverified" in outcomes:
        verdict.status = "reproduction_candidate_unverified"
    else:
        verdict.status = "verified"
    return verdict
