"""Candidate filtering compares whole existing suites in independent worktrees."""

from unittest.mock import MagicMock, Mock

from harness.eval.selector import check_baseline_reproducers, related_modules, verify_candidate
from harness.runtime.base import CommandResult

PATCH = """diff --git a/pkg/figure.py b/pkg/figure.py
--- a/pkg/figure.py
+++ b/pkg/figure.py
@@ -1 +1 @@
-old
+new
"""


def test_related_modules_prefer_package_and_preserve_distinct_touched_modules():
    files = [
        "pkg/tests/test_figure.py", "other/tests/test_figure.py",
        "pkg/sub/tests/test_pretty.py", "pkg/sub/tests/test_other.py",
    ]
    assert related_modules({"pkg/figure.py", "pkg/sub/pretty.py"}, files) == [
        "pkg/sub/tests/test_pretty.py", "pkg/tests/test_figure.py",
    ]
    assert related_modules({"missing/unknown.py"}, files) == []


def test_candidate_rejected_for_new_failure_with_spaced_parameter():
    baseline, candidate = MagicMock(), MagicMock()
    baseline.__enter__.return_value = baseline
    candidate.__enter__.return_value = candidate
    baseline.list_files.return_value = ["pkg/figure.py", "pkg/tests/test_figure.py"]
    baseline.run_command.return_value = CommandResult("FAILED pkg/tests/test_figure.py::test_old\n1 failed", "", 1, 30)
    candidate.run_command.return_value = CommandResult(
        "FAILED pkg/tests/test_figure.py::test_old\n"
        "FAILED pkg/tests/test_figure.py::test_layout[wide panels] - AssertionError\n2 failed",
        "", 1, 30,
    )
    factory = Mock(side_effect=[baseline, candidate])
    result = verify_candidate(factory, "example/repo", PATCH)
    assert result.status == "regression"
    assert result.regressions == ["pkg/tests/test_figure.py::test_layout[wide panels]"]
    assert factory.call_count == 2
    candidate.apply_patch.assert_called_once_with(PATCH)
    original_command = baseline.run_command.call_args
    assert original_command == candidate.run_command.call_args
    assert original_command.args[0].endswith("pkg/tests/test_figure.py")
    assert " -k " not in original_command.args[0]


def test_candidate_with_test_edits_is_rejected_before_creating_a_sandbox():
    extra = PATCH.replace("pkg/figure.py", "pkg/tests/test_figure.py")
    factory = Mock()
    assert verify_candidate(factory, "example/repo", PATCH + extra).status == "non_source_changes"
    factory.assert_not_called()


def test_sympy_verifier_uses_native_modules_and_compares_failure_ids():
    baseline, candidate = MagicMock(), MagicMock()
    baseline.__enter__.return_value = baseline
    candidate.__enter__.return_value = candidate
    baseline.list_files.return_value = ["sympy/printing/str.py", "sympy/printing/tests/test_str.py"]
    baseline.run_command.return_value = CommandResult(
        "____ sympy/printing/tests/test_str.py:test_existing ____\n"
        "tests finished: 32 passed, 1 exceptions, in 1 second", "", 1, 50,
    )
    candidate.run_command.return_value = CommandResult(
        "____ sympy/printing/tests/test_str.py:test_existing ____\n"
        "____ sympy/printing/tests/test_str.py:test_new_regression ____\n"
        "tests finished: 31 passed, 1 failed, 1 exceptions, in 1 second", "", 1, 50,
    )
    patch = PATCH.replace("pkg/figure.py", "sympy/printing/str.py")
    verdict = verify_candidate(Mock(side_effect=[baseline, candidate]), "sympy/sympy", patch)
    assert verdict.status == "regression"
    assert verdict.regressions == ["sympy/printing/tests/test_str.py:test_new_regression"]
    assert "bin/test sympy/printing/tests/test_str.py" in candidate.run_command.call_args.args[0]


def test_clean_candidate_must_pass_every_baseline_failing_reproducer():
    baseline, candidate = MagicMock(), MagicMock()
    baseline.__enter__.return_value = baseline
    candidate.__enter__.return_value = candidate
    baseline.list_files.return_value = ["pkg/figure.py", "pkg/tests/test_figure.py"]
    success = CommandResult("5 passed", "", 0, 10)
    mismatch = CommandResult("HARNESS_REPRODUCER_FAIL\n", "", 1, 10)
    fixed = CommandResult("HARNESS_REPRODUCER_PASS\n", "", 0, 10)
    baseline.run_command.side_effect = [success, mismatch, mismatch]
    candidate.run_command.side_effect = [success, fixed, mismatch]
    checks = {"main": "def check(): return True", "sibling": "def check(): return False"}
    factory = Mock(side_effect=[baseline, candidate, baseline, baseline, candidate, candidate])

    verdict = verify_candidate(factory, "example/repo", PATCH, reproducers=checks)

    assert verdict.status == "reproduction_failed"
    assert verdict.regressions == []
    assert verdict.reproductions == {"main": "passed", "sibling": "failed"}
    assert baseline.run_command.call_args_list[1:] == candidate.run_command.call_args_list[1:]

    baseline.run_command.side_effect = [success]
    candidate.run_command.side_effect = [success, fixed, fixed]
    verdict = verify_candidate(
        Mock(side_effect=[baseline, candidate, candidate, candidate]),
        "example/repo", PATCH, reproducers=checks,
        baseline_reproductions={"main": "failed", "sibling": "failed"},
    )
    assert verdict.status == "verified"


def test_reproducer_crash_or_existing_pass_does_not_demonstrate_a_bug():
    baseline = MagicMock()
    baseline.__enter__.return_value = baseline
    baseline.run_command.side_effect = [
        CommandResult("HARNESS_REPRODUCER_PASS", "", 0, 10),
        CommandResult("", "ModuleNotFoundError", 1, 10),
        CommandResult("HARNESS_REPRODUCER_FAIL", "", 1, 10, timed_out=True),
    ]
    checks = dict.fromkeys(("already_fixed", "crash", "timeout"), "def check(): return True")
    outcomes = check_baseline_reproducers(Mock(return_value=baseline), checks, 30)

    assert outcomes == {"already_fixed": "passed", "crash": "unverified", "timeout": "unverified"}
