"""Offline CI healing tests with real Git clones and an in-process sandbox runtime."""

from __future__ import annotations

import asyncio
import json
import stat
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.ci import CIHealer, FailedJobLog, GitHubClient, HealRequest, WorkflowRunInfo
from harness.config import HarnessConfig, LLMConfig, SandboxConfig
from harness.events.schema import TokenUsage, ToolCallRequest
from harness.llm import LLMResponse, MockLLMClient
from harness.runtime.base import CommandResult
from harness.runtime.local import LocalWorkspaceRuntime
from harness.runtime.pool import SandboxPool, SandboxPoolConfig

REPO = "example/project"
REMOTE = f"https://github.com/{REPO}.git"
TOKEN = "fake-github-credential-1"
API_KEY = "fake-model-credential-2"
SECOND_KEY = "fake-model-credential-3"
SECRETS = (TOKEN, API_KEY, SECOND_KEY)
RAW_LOG = f"FAILED tests/test_value.py::test_value - AssertionError: {TOKEN}"
REPRO = "python -c 'from value import value; assert value() == 2'"
REGRESSION = "python -c 'from value import value; assert isinstance(value(), int)'"
WORKFLOW = ".github/workflows/ci.yml"


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-b", "main")
    git(source, "config", "user.name", "CI test")
    git(source, "config", "user.email", "ci@example.test")
    (source / "value.py").write_text("def value():\n    return 1\n")
    (source / "tests").mkdir()
    (source / "tests/test_value.py").write_text("def test_value():\n    assert True\n")
    (source / WORKFLOW).parent.mkdir(parents=True)
    (source / WORKFLOW).write_text("name: CI\n")
    (source / ".gitignore").write_text(".scratch\n__pycache__/\n")
    git(source, "add", "-A")
    git(source, "commit", "-m", "baseline")
    return source


class FakeRuntime(LocalWorkspaceRuntime):
    def __init__(self, *, case, **options):
        assert options["host_mount"] is None
        assert options["workdir"] == "/ci-workspace"
        super().__init__(options["workspace_src"], options["config"])
        self.case = case
        self.options = options
        self.container_name = f"fake-{len(case.runtimes)}"
        self.calls = []
        self.stopped = False
        self.applied = False

    def start(self):
        super().start()
        assert not (self.workspace_root / ".scratch").exists()
        assert not (self.workspace_root / "untracked-host.txt").exists()
        assert not git(self.workspace_root, "status", "--porcelain")
        assert git(self.workspace_root, "rev-parse", "HEAD") == self.options["base_commit"]
        assert all(not path.exists() for path in self.case.auth_paths)
        self.case.assert_redacted((self.workspace_root / ".git/config").read_text())

    def stop(self):
        self.stopped = True

    def run_command(self, command, timeout=None):
        self.calls.append(command)
        if command == self.case.repro:
            if self.workspace_root.name == "repair":
                assert not self.applied
                (self.workspace_root / ".scratch").write_text("repair-only file")
                code = self.case.before
            else:
                assert self.applied
                assert not (self.workspace_root / ".scratch").exists()
                assert self.read_file("value.py") == "def value():\n    return 2\n"
                code = self.case.after
            return CommandResult(f"reproduction {code}: {TOKEN}", API_KEY, code, 1)
        assert command == REGRESSION
        assert self.applied
        return CommandResult(f"regression: {SECOND_KEY}", "", self.case.regression, 1)

    def read_file(self, rel_path):
        if rel_path == ".scratch":
            return TOKEN
        return super().read_file(rel_path)

    def git_diff(self):
        if self.case.agent_crashes:
            raise RuntimeError(f"Agent could not collect its diff: {API_KEY}")
        return super().git_diff()

    def apply_patch(self, patch):
        assert self.workspace_root.name == "verify"
        assert self.case.runtimes[0].stopped
        assert not git(self.workspace_root, "status", "--porcelain")
        if self.case.apply_fails:
            raise RuntimeError(f"Could not apply: {TOKEN}")
        self.applied = True
        super().apply_patch(patch)


class OfflineCase:
    def __init__(self, repo, tmp_path):
        self.repo = repo
        self.out_dir = tmp_path / "out"
        self.sha = git(repo, "rev-parse", "HEAD")
        self.before, self.after, self.regression = 1, 0, 0
        self.agent_crashes = self.apply_fails = self.push_fails = False
        self.clone_fails = False
        self.edit = ("value.py", "    return 1", "    return 2")
        self.repro = REPRO
        self.runtimes = []
        self.auth_paths = []
        self.pushes = []
        self.remote_clones = []
        self.github = Mock(spec=GitHubClient)
        self.github.find_existing_autofix_pr.return_value = None
        self.github.create_draft_pr.side_effect = self.create_pr
        self.config = HarnessConfig(
            llm=LLMConfig(model="offline-model", api_key=API_KEY, api_keys=(SECOND_KEY,)),
            sandbox=SandboxConfig(backend="local", network_disabled=False),
        )
        self.llm_factory = Mock(side_effect=self.make_llm)
        self.pool = SandboxPool(
            SandboxPoolConfig(), runtime_factory=lambda **kw: self.make_runtime(**kw),
        )
        self.healer = CIHealer(
            self.pool, self.llm_factory, self.github, self.config,
            git_runner=self.git_runner, github_token=TOKEN,
        )

    @staticmethod
    def assert_redacted(text):
        assert all(secret not in text for secret in SECRETS)

    def make_runtime(self, **options):
        runtime = FakeRuntime(case=self, **options)
        self.runtimes.append(runtime)
        return runtime

    def make_llm(self, config):
        assert threading.current_thread() is not threading.main_thread()
        assert (config.max_steps, config.max_cost_usd) == (12, 0.25)
        scripted = [LLMResponse(
            tool_calls=[ToolCallRequest("read", "view_file", {"path": ".scratch"})],
            usage=TokenUsage(cost_usd=0.002),
        )]
        if self.edit is not None:
            path, old, new = self.edit
            scripted.append(LLMResponse(tool_calls=[ToolCallRequest(
                "edit", "edit_file", {"path": path, "old_str": old, "new_str": new},
            )]))
        scripted.append(LLMResponse(
            content=f"diagnosis {API_KEY}",
            tool_calls=[ToolCallRequest("finish", "finish", {"summary": f"Fixed calculation: {TOKEN}"})],
            usage=TokenUsage(cost_usd=0.003),
        ))
        client = MockLLMClient(scripted)
        chat = client.chat

        def check_messages(messages, tools=None):
            self.assert_redacted(json.dumps(messages))
            return chat(messages, tools)

        client.chat = check_messages
        return client

    def git_runner(self, args, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        self.assert_redacted(" ".join(args))
        assert kwargs.pop("check") is False
        env = kwargs["env"]
        if "GIT_ASKPASS" in env:
            script = Path(env["GIT_ASKPASS"])
            assert stat.S_IMODE(script.stat().st_mode) == 0o700
            self.assert_redacted(script.read_text())
            assert subprocess.check_output(
                [str(script), "Username for 'https://github.com':"], env=env, text=True,
            ).strip() == "x-access-token"
            assert subprocess.check_output(
                [str(script), "Password for 'https://x-access-token@github.com':"], env=env, text=True,
            ).strip() == TOKEN
            self.auth_paths.append(script)
        else:
            assert "CI_HEALER_GITHUB_TOKEN" not in env
            assert all(not path.exists() for path in self.auth_paths)
        if args[5] == "clone" and args[-2] == REMOTE:
            assert "GIT_ASKPASS" in env
            self.remote_clones.append(args[-2])
            if self.clone_fails:
                return subprocess.CompletedProcess(args, 128, "", f"clone failed: {TOKEN}")
            return subprocess.run([*args[:-2], str(self.repo), args[-1]], check=False, **kwargs)
        if args[5] == "push":
            cwd = kwargs["cwd"]
            self.pushes.append(args[5:])
            assert cwd.name == "delivery"
            assert git(cwd, "remote", "get-url", "origin") == REMOTE
            assert git(cwd, "rev-parse", "HEAD^") == self.sha
            assert git(cwd, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD") == "value.py"
            assert git(cwd, "status", "--porcelain") == ""
            self.assert_redacted((cwd / ".git/config").read_text())
            return subprocess.CompletedProcess(args, int(self.push_fails), "", f"push result: {API_KEY}")
        return subprocess.run(args, check=False, **kwargs)

    def create_pr(self, repo, **kwargs):
        assert repo == REPO
        assert all(not path.exists() for path in self.auth_paths)
        self.assert_redacted(kwargs["body"])
        self.assert_redacted(kwargs["title"])
        return {"number": 42, "html_url": f"https://github.com/{REPO}/pull/42?echo={TOKEN}"}

    def request(self, **overrides):
        request = HealRequest(
            REPO, run_id="run/42", commit_sha=self.sha, local_repo=self.repo, raw_log=RAW_LOG,
            repro_cmd=self.repro, regression_cmd=REGRESSION, out_dir=self.out_dir,
            explorer_mode=None, max_steps=12, max_cost_usd=0.25,
            commit_message=f"Introduce calculation: {SECOND_KEY}",
        )
        return replace(request, **overrides)

    def assert_no_publish(self):
        assert self.pushes == []
        self.github.create_draft_pr.assert_not_called()
        self.github.post_pr_comment.assert_not_called()


@pytest.fixture
def case(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_USD_TO_CNY", "7.2")
    monkeypatch.delenv("CI_HEALER_GITHUB_TOKEN", raising=False)
    return OfflineCase(repo, tmp_path)


def test_existing_pr_short_circuits_before_logs_or_runtime(case):
    case.github.find_existing_autofix_pr.return_value = {
        "number": 19, "html_url": f"https://github.com/{REPO}/pull/19?echo={TOKEN}",
    }
    report = case.healer.heal_sync(case.request(dry_run=False, raw_log=None, local_repo=None))
    assert report.status == "skipped_duplicate"
    assert report.branch_name == "ci-autofix/run42"
    assert report.pr_number == 19
    assert report.cost_usd == report.steps == case.pool.metrics().acquired_total == 0
    case.assert_redacted(report.pr_url)
    case.github.find_existing_autofix_pr.assert_called_once_with(REPO, head_branch=report.branch_name)
    case.github.get_workflow_run.assert_not_called()
    case.llm_factory.assert_not_called()
    case.assert_no_publish()


def test_baseline_success_does_not_call_agent(case):
    case.before = 0
    report = case.healer.heal_sync(case.request())
    assert report.status == "not_reproduced"
    assert len(case.runtimes) == case.pool.metrics().released_total == 1
    assert case.runtimes[0].calls == [REPRO]
    case.llm_factory.assert_not_called()
    case.assert_no_publish()


@pytest.mark.parametrize("crashes", [False, True])
def test_agent_failure_for_empty_patch_or_runtime_error(case, crashes):
    case.edit = None
    case.agent_crashes = crashes
    report = case.healer.heal_sync(case.request(dry_run=False))
    assert report.status == "agent_failed"
    assert report.steps == 2
    assert report.cost_usd == pytest.approx(0.005)
    assert len(case.runtimes) == 1
    assert len(report.errors) == 1
    assert ("collect its diff" if crashes else "empty patch") in report.errors[0]
    case.assert_redacted(json.dumps(report.to_dict()))
    case.assert_no_publish()


@pytest.mark.parametrize(
    ("edit", "violation"),
    [
        ((WORKFLOW, "name: CI", "name: altered"), "Forbidden patch path"),
        (
            ("tests/test_value.py", "def test_value():", "@pytest.mark.skip\ndef test_value():"),
            "Test skip marker",
        ),
        (("value.py", "    return 1", f"    return 2  # {SECOND_KEY}"), "configured credential"),
    ],
)
def test_patch_guardrails_prevent_verification_and_publish(case, edit, violation):
    case.edit = edit
    report = case.healer.heal_sync(case.request(dry_run=False))
    assert report.status == "guardrail_rejected"
    assert any(violation in item for item in report.violations)
    assert report.changed_files == [edit[0]]
    assert len(case.runtimes) == 1
    case.assert_redacted(report.patch)
    report_path = case.out_dir / "report.json"
    assert report.artifacts["report"] == str(report_path)
    contents = report_path.read_text(encoding="utf-8")
    case.assert_redacted(contents)
    saved_report = json.loads(contents)
    assert "[redacted]" in saved_report["repro_before_output"]
    assert saved_report == report.to_dict()
    case.assert_no_publish()


@pytest.mark.parametrize(
    ("apply_fails", "after", "regression", "calls"),
    [(True, 0, 0, []), (False, 1, 0, [REPRO]), (False, 0, 1, [REPRO, REGRESSION])],
)
def test_verification_failure_blocks_publish(case, apply_fails, after, regression, calls):
    case.apply_fails, case.after, case.regression = apply_fails, after, regression
    report = case.healer.heal_sync(case.request(dry_run=False))
    assert report.status == "regression_failed"
    assert case.runtimes[1].calls == calls
    assert case.pool.metrics().released_total == 2
    assert not (case.out_dir / "fix.patch").exists()
    case.assert_redacted(json.dumps(report.to_dict()))
    case.assert_no_publish()


def test_dry_run_uses_independent_workspaces_and_writes_redacted_artifacts(case, tmp_path):
    (case.repo / "value.py").write_text("uncommitted host data\n")
    (case.repo / "untracked-host.txt").write_text("local-only file\n")
    host_status = git(case.repo, "status", "--porcelain")
    case.repro = "pytest -q tests/test_value.py::test_value"
    request = case.request(
        repro_cmd=None, run_id="..run/42.lock", docker_image="offline-ci-image",
        log_file=tmp_path / "unused-log.txt",
    )
    report = asyncio.run(case.healer.heal(request))
    assert report.status == "fixed_dry_run"
    assert report.commit_sha == case.sha
    assert report.branch_name == "ci-autofix/run42"
    assert report.changed_files == ["value.py"]
    assert report.model == "offline-model"
    assert report.steps == 3
    assert report.cost_usd == pytest.approx(0.005)
    assert report.cost_cny == pytest.approx(0.036)
    assert report.repro_cmd == case.repro
    repair, verify = case.runtimes
    assert repair.workspace_root != verify.workspace_root
    assert repair.calls == [case.repro]
    assert verify.calls == [case.repro, REGRESSION]
    assert all(runtime.stopped for runtime in case.runtimes)
    assert all(not runtime.workspace_root.exists() for runtime in case.runtimes)
    for runtime in case.runtimes:
        assert runtime.config.backend == "docker"
        assert runtime.config.network_disabled is True
        assert runtime.options["image"] == "offline-ci-image"
    assert case.config.sandbox.backend == "local"
    assert case.config.sandbox.network_disabled is False
    assert git(case.repo, "status", "--porcelain") == host_status
    assert git(case.repo, "rev-parse", "HEAD") == case.sha
    assert not (case.repo / ".scratch").exists()
    assert (case.repo / "value.py").read_text() == "uncommitted host data\n"
    assert request.to_dict()["local_repo"] == str(case.repo)
    assert json.loads((case.out_dir / "report.json").read_text()) == report.to_dict()
    assert (case.out_dir / "fix.patch").read_text() == report.patch
    assert "## CI self-healing report" in (case.out_dir / "pr_body.md").read_text()
    trajectory = case.out_dir / "trajectories/run42.jsonl"
    events = [json.loads(line) for line in trajectory.read_text().splitlines()]
    assert events[0]["event_type"] == "task_started"
    assert events[-1]["event_type"] == "task_finished"
    assert all(event["instance_id"] == "run42" for event in events)
    assert set(report.artifacts) == {"report", "patch", "pr_body", "trajectory"}
    assert sorted(path for path in case.out_dir.rglob("*") if path.is_file()) == sorted(
        Path(path) for path in report.artifacts.values()
    )
    for artifact in report.artifacts.values():
        contents = Path(artifact).read_text()
        case.assert_redacted(contents)
    assert "[redacted]" in trajectory.read_text()
    assert case.github.mock_calls == []
    case.assert_no_publish()


def test_remote_delivery_uses_temporary_credentials_and_only_pushes_repair_branch(case):
    case.github.get_workflow_run.return_value = WorkflowRunInfo(
        42, REPO, case.sha, "feature", "failure", "completed",
        f"https://github.com/{REPO}/actions/runs/42", "CI", "push", [],
    )
    case.github.fetch_failed_job_logs.return_value = [FailedJobLog(3, "tests", "failure", "", RAW_LOG)]
    case.github.get_default_branch.return_value = "trunk"
    report = case.healer.heal_sync(case.request(
        dry_run=False, run_id=42, local_repo=None, raw_log=None, commit_sha="", base_branch="",
    ))
    assert report.status == "fixed_pr_created"
    assert report.pr_number == 42
    case.assert_redacted(report.pr_url)
    assert report.commit_sha == case.sha
    assert case.remote_clones == [REMOTE]
    assert len(set(case.auth_paths)) == 2
    assert all(not path.exists() and not path.parent.exists() for path in case.auth_paths)
    assert case.pushes == [["push", "origin", "HEAD:refs/heads/ci-autofix/42"]]
    case.github.get_workflow_run.assert_called_once_with(REPO, 42)
    case.github.fetch_failed_job_logs.assert_called_once_with(REPO, 42)
    case.github.get_default_branch.assert_called_once_with(REPO)
    case.github.create_draft_pr.assert_called_once_with(
        REPO, title="CI autofix for run 42", body=(case.out_dir / "pr_body.md").read_text(),
        head="ci-autofix/42", base="trunk", draft=True,
    )
    case.github.post_pr_comment.assert_not_called()
    for path in report.artifacts.values():
        case.assert_redacted(Path(path).read_text())


@pytest.mark.parametrize("stage", ["push", "pr"])
def test_delivery_errors_and_review_artifacts_are_redacted(case, stage):
    if stage == "push":
        case.push_fails = True
    else:
        case.github.create_draft_pr.side_effect = RuntimeError(f"API failure: {TOKEN}, {SECOND_KEY}")
    report = case.healer.heal_sync(case.request(dry_run=False))
    assert report.status == "error"
    assert "[redacted]" in report.errors[0]
    if stage == "push":
        case.github.create_draft_pr.assert_not_called()
    assert len(case.auth_paths) == 1
    assert not case.auth_paths[0].exists()
    assert json.loads((case.out_dir / "report.json").read_text()) == report.to_dict()
    for path in report.artifacts.values():
        case.assert_redacted(Path(path).read_text())


def test_remote_clone_failure_removes_askpass_before_return(case):
    case.clone_fails = True
    report = case.healer.heal_sync(case.request(local_repo=None))
    assert report.status == "error"
    assert case.remote_clones == [REMOTE]
    assert "git clone failed" in report.errors[0]
    case.assert_redacted(report.errors[0])
    assert len(case.auth_paths) == 1
    assert not case.auth_paths[0].parent.exists()
    assert case.pool.metrics().acquired_total == 0
    case.llm_factory.assert_not_called()
    case.assert_no_publish()


def test_log_file_and_exact_commit_take_precedence_over_remote_and_host_head(case, tmp_path):
    log_file = tmp_path / "ci.log"
    log_file.write_text(RAW_LOG)
    (case.repo / "value.py").write_text("def value():\n    return 99\n")
    git(case.repo, "add", "value.py")
    git(case.repo, "commit", "-m", "later commit")
    head = git(case.repo, "rev-parse", "HEAD")
    report = case.healer.heal_sync(case.request(raw_log=None, log_file=log_file, regression_cmd=""))
    assert report.status == "fixed_dry_run"
    assert report.commit_sha == case.sha
    assert case.runtimes[1].calls == [REPRO]
    assert git(case.repo, "rev-parse", "HEAD") == head
    assert case.github.mock_calls == []
    case.assert_no_publish()


def test_missing_log_returns_error_before_sandbox(case):
    report = case.healer.heal_sync(case.request(raw_log=None, run_id="local"))
    assert report.status == "error"
    assert "No usable CI failure log" in report.errors[0]
    assert case.pool.metrics().acquired_total == 0
    case.llm_factory.assert_not_called()
    case.assert_no_publish()
