"""Candidate filtering compares whole existing suites in independent worktrees."""

from unittest.mock import MagicMock, Mock

import pytest

from harness.eval.selector import (
    CandidateVerdict,
    _failures,
    _parse_review_choice,
    check_baseline_reproducers,
    rank_candidates,
    related_modules,
    review_tied_candidates,
    source_candidate,
    verify_candidate,
)
from harness.llm.client import LLMResponse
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


def test_related_modules_match_flattened_package_path_for_sphinx_extension():
    source = {"sphinx/ext/napoleon/docstring.py"}
    files = [
        "tests/test_ext_napoleon.py",
        "tests/test_ext_napoleon_docstring.py",
        "tests/test_ext_napoleon_iterators.py",
        "tests/test_other_napoleon_docstring.py",
        "tests/test_ext_napoleon_docstring_helpers.py",
    ]
    assert related_modules(source, files) == ["tests/test_ext_napoleon_docstring.py"]
    exact = "sphinx/ext/napoleon/tests/test_docstring.py"
    assert related_modules(source, [*files, exact]) == [exact]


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


def test_reproduction_runs_independently_when_regression_baseline_is_unavailable():
    baseline, candidate = MagicMock(), MagicMock()
    baseline.__enter__.return_value = baseline
    candidate.__enter__.return_value = candidate
    baseline.list_files.return_value = ["pkg/figure.py"]
    candidate.run_command.return_value = CommandResult("HARNESS_REPRODUCER_PASS", "", 0, 1)

    verdict = verify_candidate(
        Mock(side_effect=[baseline, candidate, candidate]), "example/repo", PATCH,
        reproducers={"issue": "def check(): return True"}, baseline_reproductions={"issue": "failed"},
    )

    assert verdict.status == "no_existing_test_modules"
    assert verdict.regression_status == "unverified"
    assert verdict.reproduction_status == "passed"
    assert verdict.tier == 2
    candidate.run_command.assert_called_once()


def test_four_tiers_keep_usable_fallbacks_and_prefer_unverified_over_known_regression():
    def entry(number, regression, reproduction="unavailable", valid=True):
        verdict = CandidateVerdict(
            "candidate", source_paths=["code.py"] if valid else [],
            regression_status=regression, reproduction_status=reproduction,
        )
        return verdict, number, str(number)

    known_regression = entry(1, "regression", "passed")
    fallback = entry(2, "unverified")
    clean = entry(3, "clean", "failed")
    reproduced = entry(4, "unverified", "passed")
    verified = entry(5, "clean", "passed")
    invalid = entry(6, "clean", "passed", valid=False)
    ordered = [known_regression, fallback, clean, reproduced, verified]
    assert [row[0].tier for row in ordered] == [4, 4, 3, 2, 1]
    for count in range(1, len(ordered) + 1):
        assert rank_candidates([invalid, *ordered[:count]]) == (count, str(count))
    assert rank_candidates([invalid]) == (None, "")


def test_pytest_failures_are_parsed_despite_a_separate_stderr_warning():
    result = CommandResult(
        "FAILED pkg/tests/test_figure.py::test_spacing[wide panels] - AssertionError\n"
        "===== 1 failed, 13 passed in 0.08s =====\n",
        "deprecated dependency warning\n", 1, 80,
    )
    assert _failures(result, runner="pytest") == {"pkg/tests/test_figure.py::test_spacing[wide panels]"}


def test_tier_two_tie_prefers_primary_candidate_over_smaller_patch():
    verdict = CandidateVerdict(
        "baseline_unverified", source_paths=["code.py"], reproduction_status="passed",
    )
    assert rank_candidates([(verdict, 1, "complete change"), (verdict, 2, "short")]) == (
        1, "complete change",
    )


def test_source_candidate_removes_ancillary_hunks_and_keeps_source_patch():
    test_edit = PATCH.replace("pkg/figure.py", "pkg/tests/test_figure.py")
    assert source_candidate(PATCH + test_edit) == (PATCH, ["pkg/tests/test_figure.py"])
    assert source_candidate(test_edit) == (test_edit, [])


def test_llm_reviewer_breaks_same_tier_tie_for_more_complete_patch():
    verdict = CandidateVerdict(
        "reproduction_missing", source_paths=["src/_pytest/mark/expression.py"],
        baseline_failures=["test_example::test_preexisting"],
        candidate_failures=["test_example::test_preexisting"],
        regression_status="clean", reproduction_status="unavailable",
    )
    short_partial = "diff --git a/src/_pytest/mark/expression.py b/src/_pytest/mark/expression.py\n+only True\n"
    full_fix = "diff --git a/src/_pytest/mark/expression.py b/src/_pytest/mark/expression.py\n+handles True False None\n"
    llm = Mock()
    llm.chat.return_value = LLMResponse(
        content='```json\n{"selected": 3, "reason": "Candidate 3 handles True, False, and None cleanly."}\n```',
    )
    review_meta = {}
    chosen, patch = rank_candidates(
        [(verdict, 1, short_partial), (verdict, 3, full_fix)],
        reviewer=lambda tied: review_tied_candidates(
            llm, repo="pytest-dev/pytest", problem_statement="Handle True, False, None", candidates=tied,
        ),
        review_out=review_meta,
    )
    assert (chosen, patch) == (3, full_fix)
    assert review_meta["selected"] == 3
    assert review_meta["used_fallback"] is False
    assert review_meta["candidates"] == [1, 3]
    system, user = llm.chat.call_args.kwargs["messages"]
    assert "bare JSON object" in system["content"]
    assert "Do not include Markdown code fences or any surrounding text" in system["content"]
    prompt = user["content"]
    assert "Handle True, False, None" in prompt
    assert "Candidate 1" in prompt and "Candidate 3" in prompt
    assert prompt.count("- Existing-test failures: 1 -> 1") == 2
    assert "test_example::test_preexisting" not in prompt


@pytest.mark.parametrize("content", [
    '{"selected": 2, "reason": "Keeps {} intact."}',
    '```json\n{"selected": 2, "reason": "Keeps {} intact."}\n```',
    (
        'Review notes {invalid} {"note": "checked"}\n'
        '```json\n{"selected": "2", "reason": "Keeps {} intact."}\n```\nEnd of review.'
    ),
])
def test_parse_review_choice_accepts_json_in_surrounding_text(content):
    assert _parse_review_choice(content, {1, 2}) == (2, "Keeps {} intact.")


@pytest.mark.parametrize("selected", ["true", "2.0", '"2.0"', '" 2"', '"3"'])
def test_parse_review_choice_rejects_invalid_candidate_numbers(selected):
    number, _ = _parse_review_choice(f'{{"selected": {selected}}}', {1, 2})
    assert number is None


def test_llm_reviewer_skipped_when_tier_already_decides():
    tier1 = CandidateVerdict(
        "verified", source_paths=["code.py"], regression_status="clean", reproduction_status="passed",
        reproductions={"check": "passed"},
    )
    tier3 = CandidateVerdict(
        "reproduction_failed", source_paths=["code.py"], regression_status="clean", reproduction_status="failed",
    )
    reviewer = Mock()
    assert rank_candidates([(tier3, 1, "a"), (tier1, 2, "bb")], reviewer=reviewer) == (2, "bb")
    reviewer.assert_not_called()


def test_same_tier_prefers_fewer_regressions_over_more_passing_reproducers():
    more_regressions = CandidateVerdict(
        "regression", source_paths=["code.py"], regression_status="regression",
        regressions=["first", "second"], reproductions={"check": "passed"},
    )
    fewer_regressions = CandidateVerdict(
        "regression", source_paths=["code.py"], regression_status="regression", regressions=["first"],
    )
    reviewer = Mock()
    entries = [(more_regressions, 1, "short"), (fewer_regressions, 2, "longer change")]
    assert rank_candidates(entries, reviewer=reviewer) == (2, "longer change")
    reviewer.assert_not_called()


def test_same_tier_prefers_more_passing_reproducers_even_when_gate_failed():
    fewer_passed = CandidateVerdict(
        "reproduction_failed", source_paths=["code.py"], regression_status="clean",
        reproduction_status="failed", reproductions={"main": "failed", "sibling": "unverified"},
    )
    more_passed = CandidateVerdict(
        "reproduction_failed", source_paths=["code.py"], regression_status="clean",
        reproduction_status="failed", reproductions={"main": "failed", "sibling": "passed"},
    )
    reviewer = Mock()
    entries = [(fewer_passed, 1, "short"), (more_passed, 2, "longer change")]
    assert rank_candidates(entries, reviewer=reviewer) == (2, "longer change")
    reviewer.assert_not_called()


def test_same_tier_prefers_more_resolved_baseline_failures_without_reviewer():
    baseline_failures = ["test_example::test_first", "test_example::test_second"]
    fewer_resolved = CandidateVerdict(
        "reproduction_missing", source_paths=["code.py"], regression_status="clean",
        baseline_failures=baseline_failures, candidate_failures=baseline_failures[1:],
    )
    more_resolved = CandidateVerdict(
        "reproduction_missing", source_paths=["code.py"], regression_status="clean",
        baseline_failures=baseline_failures, candidate_failures=[],
    )
    assert fewer_resolved.tier == more_resolved.tier == 3
    reviewer = Mock()
    entries = [(fewer_resolved, 1, "first change"), (more_resolved, 2, "second change")]
    assert rank_candidates(entries, reviewer=reviewer) == (2, "second change")
    reviewer.assert_not_called()


def test_llm_reviewer_falls_back_cleanly_on_invalid_output_or_error():
    verdict = CandidateVerdict(
        "reproduction_missing", source_paths=["code.py"], regression_status="clean",
    )
    llm = Mock()
    llm.chat.return_value = LLMResponse(content='{"selected": 99, "reason": "bad id"}')
    review_meta = {}
    entries = [(verdict, 2, "short"), (verdict, 1, "longer patch")]
    chosen, patch = rank_candidates(
        entries,
        reviewer=lambda tied: review_tied_candidates(
            llm, repo="example/repo", problem_statement="bug", candidates=tied,
        ),
        review_out=review_meta,
    )
    assert (chosen, patch) == (1, "longer patch")
    assert review_meta["used_fallback"] is True

    llm.chat.side_effect = RuntimeError("gateway timeout")
    chosen2, patch2 = rank_candidates(
        entries,
        reviewer=lambda tied: review_tied_candidates(
            llm, repo="example/repo", problem_statement="bug", candidates=tied,
        ),
    )
    assert (chosen2, patch2) == (1, "longer patch")
