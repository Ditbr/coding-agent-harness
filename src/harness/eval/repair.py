"""Zero-leakage verifier-guided repair for candidates that fix the issue but regress existing tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from harness.agent.controller import AgentController
from harness.config import ContextConfig, HarnessConfig
from harness.eval.models import AgentTask
from harness.eval.selector import (
    CandidateVerdict,
    RegressionBaseline,
    source_candidate,
    verify_candidate,
)
from harness.llm.client import LLMClient
from harness.runtime.docker import DockerSandboxRuntime
from harness.tools.aci import build_default_tool_registry

DEFAULT_MAX_REPAIR_REGRESSIONS = 4


@dataclass
class RepairOutcome:
    seed_candidate: int
    accepted: bool
    patch: str = ""
    verdict: CandidateVerdict | None = None
    status: str = "skipped"
    steps: int = 0
    cost_usd: float = 0.0
    removed_non_source_paths: list[str] = field(default_factory=list)


def select_repair_seed(
    entries: list[tuple[CandidateVerdict, int, str]],
    *,
    max_regressions: int = DEFAULT_MAX_REPAIR_REGRESSIONS,
) -> tuple[CandidateVerdict, int, str] | None:
    """Choose a seed candidate only when no Tier 1/2 patch exists and a repro-passing patch regressed."""
    if any(verdict.tier in (1, 2) for verdict, _, _ in entries):
        return None
    repairable = [
        entry for entry in entries
        if entry[0].reproduction_status == "passed"
        and entry[0].regression_status == "regression"
        and 1 <= len(entry[0].regressions) <= max_regressions
    ]
    if not repairable:
        return None
    return min(repairable, key=lambda entry: (
        len(entry[0].regressions),
        len(entry[0].source_paths),
        entry[1],
    ))


def build_repair_prompt(
    task: AgentTask,
    verdict: CandidateVerdict,
    reproducers: dict[str, str] | None = None,
) -> str:
    """Construct a zero-leakage repair brief from public issue text and verifier regression evidence."""
    modules = "\n".join(f"- `{mod}`" for mod in verdict.modules) or "- (none)"
    regressions = "\n".join(f"- `{item}`" for item in verdict.regressions) or "- (none)"
    touched = "\n".join(f"- `{path}`" for path in verdict.source_paths) or "- (none)"
    repro_section = ""
    if reproducers:
        blocks = [
            f"### Reproducer `{name}` (must return `True`)\n```python\n{src.strip()}\n```"
            for name, src in reproducers.items()
        ]
        repro_section = (
            "\n## Issue Reproducer Checks (MUST Still Return True)\n"
            + "\n\n".join(blocks)
            + "\n"
        )
    return (
        "A candidate patch for the issue below is ALREADY applied in the current working tree.\n"
        "Independent verification confirmed this candidate fixes the reported issue, "
        "BUT running the existing repository test modules introduced a small number of regressions.\n\n"
        "Your goal is to fix ALL listed regressions cleanly in production source code "
        "WITHOUT breaking or weakening the fix for the reported issue.\n\n"
        "## Original Issue Description\n"
        f"{task.problem_statement}\n\n"
        "## Currently Modified Source Files\n"
        f"{touched}\n\n"
        "## Existing Test Modules Verified\n"
        f"{modules}\n\n"
        "## Newly Failing Existing Tests (Regressions to Fix)\n"
        f"{regressions}\n"
        f"{repro_section}\n"
        "## Repair Discipline\n"
        "1. First inspect `git_status_diff` to understand the currently applied patch.\n"
        "2. Run the failing existing test(s) listed above to inspect their exact failure output and assertions.\n"
        "3. Adjust the production source code so BOTH the reported issue remains fully fixed AND all listed "
        "existing tests pass with zero regressions. Do NOT modify repository test files, and do NOT revert "
        "or special-case away the general fix (if an existing test literally asserts the old buggy output "
        "that the issue asks to change, explain that clearly instead of reverting the fix).\n"
        "4. Before calling `finish`, verify BOTH (a) the issue reproducer check(s) return `True` AND "
        "(b) the listed failing existing tests / affected existing test module(s) pass with zero regressions.\n"
    )


def repair_regression_candidate(
    runtime_factory: Callable[[], DockerSandboxRuntime],
    llm: LLMClient,
    task: AgentTask,
    seed_verdict: CandidateVerdict,
    seed_candidate_number: int,
    seed_patch: str,
    *,
    base_config: HarnessConfig | None = None,
    max_steps: int = 24,
    max_cost_usd: float = 0.30,
    timeout: int = 300,
    reproducers: dict[str, str] | None = None,
    baseline_reproductions: dict[str, str] | None = None,
    regression_baselines: dict[tuple[str, ...], set[str] | None] | None = None,
    regression_baseline: RegressionBaseline | None = None,
) -> RepairOutcome:
    """Run a bounded repair agent on top of a repro-passing regression candidate, then re-verify."""
    cfg = replace(base_config) if base_config is not None else HarnessConfig()
    cfg.max_steps = max_steps
    cfg.max_cost_usd = max_cost_usd
    cfg.recover_tool_loops = True
    cfg.context = ContextConfig(keep_recent_observations=0, mask_threshold_chars=3000)

    prompt = build_repair_prompt(task, seed_verdict, reproducers=reproducers)
    try:
        with runtime_factory() as runtime:
            runtime.apply_patch(seed_patch)
            tools = build_default_tool_registry(runtime, repo_map_query=task.problem_statement)
            controller = AgentController(llm=llm, runtime=runtime, tools=tools, config=cfg)
            result = controller.run(prompt, instance_id=task.instance_id, run_id=f"repair-{seed_candidate_number}")
    except (OSError, RuntimeError, ValueError) as exc:
        return RepairOutcome(
            seed_candidate=seed_candidate_number,
            accepted=False,
            status=f"repair_runtime_error: {str(exc)[:200]}",
        )

    cleaned_patch, removed = source_candidate(result.patch)
    if not cleaned_patch.strip() or cleaned_patch == seed_patch:
        return RepairOutcome(
            seed_candidate=seed_candidate_number,
            accepted=False,
            patch=cleaned_patch,
            status="unchanged_or_empty",
            steps=result.steps,
            cost_usd=result.total_cost_usd,
            removed_non_source_paths=removed,
        )

    repaired_verdict = verify_candidate(
        runtime_factory, task.repo, cleaned_patch, timeout,
        reproducers=reproducers,
        baseline_reproductions=baseline_reproductions,
        regression_baselines=regression_baselines,
        regression_baseline=regression_baseline,
    )
    # Monotonic acceptance invariant: only accept repairs that pass BOTH gates (Tier 1).
    # Rejects reverts that clear regressions only by breaking the issue fix.
    accepted = repaired_verdict.tier == 1
    return RepairOutcome(
        seed_candidate=seed_candidate_number,
        accepted=accepted,
        patch=cleaned_patch if accepted else "",
        verdict=repaired_verdict,
        status="accepted_tier1" if accepted else f"rejected_{repaired_verdict.status}",
        steps=result.steps,
        cost_usd=result.total_cost_usd,
        removed_non_source_paths=removed,
    )
