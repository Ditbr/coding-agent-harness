"""Tests for zero-leakage verifier-guided regression repair."""

from unittest.mock import MagicMock, Mock

from harness.eval.models import AgentTask
from harness.eval.repair import build_repair_prompt, repair_regression_candidate, select_repair_seed
from harness.eval.selector import CandidateVerdict
from harness.llm.client import LLMResponse
from harness.runtime.base import CommandResult

SEED_PATCH = """diff --git a/pkg/printer.py b/pkg/printer.py
--- a/pkg/printer.py
+++ b/pkg/printer.py
@@ -1 +1 @@
-old
+buggy_fix
"""

REPAIRED_PATCH = """diff --git a/pkg/printer.py b/pkg/printer.py
--- a/pkg/printer.py
+++ b/pkg/printer.py
@@ -1 +1 @@
-old
+clean_fix
"""


def _task() -> AgentTask:
    return AgentTask(
        instance_id="example__repo-1",
        repo="example/repo",
        base_commit="a" * 40,
        problem_statement="Fix matrix subtraction printing without breaking element printing.",
        docker_image="example:latest",
    )


def test_select_repair_seed_respects_tier_and_picks_cleanest_regression_seed():
    tier1 = CandidateVerdict(
        "verified", source_paths=["a.py"], regression_status="clean", reproduction_status="passed",
    )
    reg_wide = CandidateVerdict(
        "regression", source_paths=["a.py", "b.py"], regression_status="regression",
        reproduction_status="passed", regressions=["t1", "t2"],
    )
    reg_narrow = CandidateVerdict(
        "regression", source_paths=["a.py"], regression_status="regression",
        reproduction_status="passed", regressions=["t1", "t2"],
    )
    tier3 = CandidateVerdict(
        "reproduction_failed", source_paths=["a.py"], regression_status="clean",
        reproduction_status="failed",
    )
    assert select_repair_seed([(tier1, 1, "p1"), (reg_narrow, 2, "p2")]) is None
    assert select_repair_seed([(tier3, 1, "p1"), (reg_wide, 2, "p2"), (reg_narrow, 3, "p3")]) == (
        reg_narrow, 3, "p3",
    )
    assert select_repair_seed([(reg_narrow, 1, "p1")], max_regressions=1) is None
    spec_change = CandidateVerdict(
        "regression", source_paths=["a.py"], regression_status="regression",
        reproduction_status="passed", regressions=[f"t{i}" for i in range(9)],
    )
    assert select_repair_seed([(spec_change, 1, "p1")]) is None


def test_repair_prompt_includes_only_public_issue_and_verifier_regressions():
    verdict = CandidateVerdict(
        "regression",
        modules=["pkg/tests/test_printer.py"],
        regressions=["pkg/tests/test_printer.py:test_element"],
        source_paths=["pkg/printer.py"],
        regression_status="regression",
        reproduction_status="passed",
    )
    prompt = build_repair_prompt(_task(), verdict, reproducers={"sub": "def check():\n    return True"})
    assert "Fix matrix subtraction printing" in prompt
    assert "pkg/tests/test_printer.py:test_element" in prompt
    assert "pkg/printer.py" in prompt
    assert "def check():" in prompt
    assert "FAIL_TO_PASS" not in prompt and "test_patch" not in prompt


def test_repair_accepts_tier1_and_rejects_revert_that_breaks_reproducer():
    seed_verdict = CandidateVerdict(
        "regression",
        modules=["pkg/tests/test_printer.py"],
        regressions=["pkg/tests/test_printer.py:test_element"],
        source_paths=["pkg/printer.py"],
        regression_status="regression",
        reproduction_status="passed",
    )

    def make_runtime(git_diff_out: str, test_out: CommandResult, repro_out: CommandResult):
        repair_rt, base_rt, cand_rt, repro_rt = (MagicMock() for _ in range(4))
        for rt in (repair_rt, base_rt, cand_rt, repro_rt):
            rt.__enter__.return_value = rt
        repair_rt.git_diff.return_value = git_diff_out
        base_rt.list_files.return_value = ["pkg/printer.py", "pkg/tests/test_printer.py"]
        base_rt.run_command.return_value = CommandResult("10 passed", "", 0, 10)
        cand_rt.run_command.return_value = test_out
        repro_rt.run_command.return_value = repro_out
        return Mock(side_effect=[repair_rt, base_rt, cand_rt, repro_rt]), repair_rt

    llm = Mock()
    llm.chat.return_value = LLMResponse(content="Fixed the regression.")

    # Case 1: Repaired patch passes BOTH full module tests AND reproducer -> accepted (Tier 1)
    factory, repair_rt = make_runtime(
        REPAIRED_PATCH,
        CommandResult("10 passed", "", 0, 10),
        CommandResult("HARNESS_REPRODUCER_PASS\n", "", 0, 5),
    )
    outcome = repair_regression_candidate(
        factory, llm, _task(), seed_verdict, 3, SEED_PATCH,
        reproducers={"check": "def check(): return True"},
        baseline_reproductions={"check": "failed"},
    )
    repair_rt.apply_patch.assert_called_once_with(SEED_PATCH)
    assert outcome.accepted is True
    assert outcome.patch == REPAIRED_PATCH
    assert outcome.verdict is not None and outcome.verdict.tier == 1

    # Case 2: Repaired patch clears regressions ONLY by reverting the bug fix -> MUST reject!
    factory2, _ = make_runtime(
        REPAIRED_PATCH,
        CommandResult("10 passed", "", 0, 10),
        CommandResult("HARNESS_REPRODUCER_FAIL\n", "", 1, 5),
    )
    outcome2 = repair_regression_candidate(
        factory2, llm, _task(), seed_verdict, 3, SEED_PATCH,
        reproducers={"check": "def check(): return True"},
        baseline_reproductions={"check": "failed"},
    )
    assert outcome2.accepted is False
    assert outcome2.patch == ""
    assert outcome2.verdict is not None and outcome2.verdict.tier == 3
