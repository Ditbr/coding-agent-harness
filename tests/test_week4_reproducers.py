"""The default Week 4 export uses only public task inputs and clean baselines."""

import json
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from harness.eval import runner
from harness.eval.artifacts import write_json


def test_default_reproducer_export_does_not_read_official_answers(monkeypatch, tmp_path):
    forbidden = {"patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"}

    class GuardedRow(dict):
        def __getitem__(self, key):
            assert key not in forbidden, key
            return super().__getitem__(key)

        def get(self, key, default=None):
            assert key not in forbidden, key
            return super().get(key, default)

    dataset = tmp_path / "tasks.jsonl"
    rows = [
        {"instance_id": iid, "repo": "example/repo", "problem_statement": f"Issue {iid}",
         "base_commit": "a" * 40, "docker_image": iid,
         **dict.fromkeys(forbidden, "official answer")}
        for iid in ("fails", "unverified")
    ]
    dataset.write_text("".join(f"{json.dumps(row)}\n" for row in rows))
    read_jsonl = runner.read_jsonl
    monkeypatch.setattr(runner, "read_jsonl", lambda path: [GuardedRow(row) for row in read_jsonl(path)])

    output = tmp_path / "output"
    old_checkpoints = output / "qualification"
    old_checkpoints.mkdir(parents=True)
    write_json(old_checkpoints / "unverified.json", {
        "instance_id": "unverified", "draft": {"name": "old", "source": "historical source"},
    })
    main = runpy.run_path("scripts/prepare_week4_reproducers.py")["main"]
    source = "def check(): return False"
    client = Mock()
    client.chat_report.return_value = SimpleNamespace(content=json.dumps({"name": "public", "source": source}))
    sandboxes = {iid: MagicMock() for iid in ("fails", "unverified")}
    for sandbox in sandboxes.values():
        sandbox.apply_patch.side_effect = AssertionError("Export must use a clean baseline")
        sandbox.__enter__.return_value = sandbox
    monkeypatch.setitem(main.__globals__, "OpenAICompatibleClient", lambda cfg: client)
    monkeypatch.setitem(main.__globals__, "DockerSandboxRuntime", lambda *, image, **kw: sandboxes[image])
    monkeypatch.setitem(main.__globals__, "_run_reproducer", lambda work, source, timeout: (
        "failed" if work is sandboxes["fails"] else "unverified"
    ))
    monkeypatch.setattr(sys, "argv", ["prepare", "--dataset", str(dataset), "--output-dir", str(output)])

    main()
    assert json.loads((output / "reproducers.json").read_text()) == {"fails": {"public": source}}
    summary = json.loads((output / "qualification-summary.json").read_text())
    assert summary["statuses"] == {"baseline_failed": 1, "baseline_unverified": 1}
    assert client.chat_report.call_count == 4
    assert "official answer" not in str(client.chat_report.call_args_list)
