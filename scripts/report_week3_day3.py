"""Build the Day 3 paired matrix from the official reports and traces."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from harness.eval.artifacts import atomic_write, write_json
from harness.eval.runner import EVALUATION_INTERRUPTED, read_jsonl

ROOT = Path("runs/week3")
DAY = ROOT / "day3"
BASE = Path("runs/week2")
GROUPS = (
    ("baseline-36steps", BASE / "baseline-36steps", BASE / "baseline-36steps-score"),
    ("ablation-harness-nothink", ROOT / "ablation-harness-nothink", ROOT / "ablation-harness-nothink-score"),
    ("boost-30", ROOT / "boost-30", DAY / "boost-30-rescore"),
    ("ablation-fullprefix", ROOT / "ablation-fullprefix", ROOT / "ablation-fullprefix-score"),
)
CATEGORIES = ("PASS", "E1", "E2", "E3", "E4", "E5", "E6", "环境噪声", "噪声题超时", "噪声题评测中断", "评测中断", "待人工复核")
CONTEXT_ERROR = re.compile(
    r"context[_ -]length[_ -]exceeded|maximum context length|context window exceeded", re.IGNORECASE,
)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def map_rows(rows):
    by_id = {row["instance_id"]: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError("Duplicate instance IDs")
    return by_id


def failures(row, key):
    return set((row.get(key) or {}).get("failure", []))


def diff_paths(patch):
    return set(re.findall(r"^(?:--- a/|\+\+\+ b/)([^\t\n]+)", patch, re.MULTILINE))


def classify(grade, gold, task, prediction, run, stats, trajectory, *, noise_ids=frozenset()):
    if grade["resolved"]:
        return "PASS", "官方目标及回归测试通过"
    if grade["status"] in EVALUATION_INTERRUPTED:
        if grade["instance_id"] in noise_ids:
            category = "噪声题超时" if grade["status"] == "timeout" else "噪声题评测中断"
            return category, f"噪声审计已排除该题，官方评分状态为 {grade['status']}"
        return "评测中断", f"官方评分状态为 {grade['status']}"
    if grade["status"] == "patch_apply_failed":
        return "E2", "官方评测无法应用补丁"

    contexts = [
        event["step"] for event in trajectory
        if event["event_type"] == "error" and CONTEXT_ERROR.search(event["payload"].get("message", ""))
    ]
    if contexts:
        return "E3", f"第 {contexts[0]} 步有明确的上下文窗口错误"
    if stats["empty_patch"]:
        edit_errors = sum(
            event["event_type"] == "observation" and event["payload"].get("tool") == "edit_file"
            and event["payload"].get("status") == "error" for event in trajectory
        )
        edit_success = any(
            event["event_type"] == "observation" and event["payload"].get("tool") == "edit_file"
            and event["payload"].get("status") == "ok" for event in trajectory
        )
        if edit_errors >= 3 and not edit_success:
            return "E2", f"编辑失败 {edit_errors} 次，未产生可用补丁"
        if run["status"] in {"max_steps", "loop_detected"}:
            return "E6", f"因 {run['status']} 终止并留下空补丁"
        return "待人工复核", f"状态 {run['status']}，留下空补丁"

    f2p, p2p = (failures(grade, key) for key in ("fail_to_pass", "pass_to_pass"))
    gold_f2p, gold_p2p = (failures(gold, key) for key in ("fail_to_pass", "pass_to_pass"))
    if (f2p or p2p) and f2p <= gold_f2p and p2p <= gold_p2p and (
        grade.get("network_failure_evidence") and gold.get("network_failure_evidence")
    ):
        return "环境噪声", "失败在 Gold 中也出现，且两边日志都记录了网络故障"
    if not f2p and p2p - gold_p2p:
        return "E5", f"目标用例通过，另有 {len(p2p - gold_p2p)} 个回归失败在 Gold 中未出现"
    if f2p - gold_f2p:
        if not diff_paths(task["patch"]) & diff_paths(prediction["model_patch"]):
            return "E1", "目标用例仍失败，提交路径与 Gold 不重合，疑似定位偏差"
        detail = "局部测试通过，仍漏掉目标用例" if stats["has_passing_test_after_last_observed_edit"] else "最终编辑后未记录通过，目标用例失败"
        return "E4", detail
    return "待人工复核", "目标或回归失败与环境证据无法区分"


def main():
    data = load(DAY / "comparison.json")
    all_stats = {"baseline-36steps": data["baseline"], **data["variants"]}
    task = map_rows(read_jsonl(Path("data/swebench_verified_30.jsonl")))
    audit = load(ROOT / "day1/controls-audit.json")
    noise = set(audit["external_noise_ids"])
    gold = map_rows(load(BASE / "gold-30-offline-pip/summary.json")["instances"])
    measures = []
    classified = {}
    outcomes = {}

    lines = [
        "# Week 3 Day 3 四组消融",
        "",
        ("三组 Boost 配置使用 40 步、pipefail、循环恢复和 16,384 有效输出上限。"
        "实验 A 关闭 Thinking，实验 B 关闭历史观察遮蔽（窗口取 0）。"
        "Week 2 历史基线为 36 步，基线到实验 A 的差值包含整套 Harness 和步数变化。"
        "历史 Boost 超时题在独立目录补评。每组只有一次模型采样。"),
        "",
        "| 组 | 官方 Pass@1 | 去噪 Pass@1 | 输入 / 缓存 / 输出 Token | 缓存命中率 | 总成本 | 单题 / 每通过一题 | 平均步数 | 空补丁 / 循环 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, run_dir, score_dir in GROUPS:
        stats = all_stats[name]
        scores = map_rows(load(score_dir / "summary.json")["instances"])
        records = map_rows(read_jsonl(run_dir / "results.jsonl"))
        predictions = map_rows(read_jsonl(run_dir / "predictions.jsonl"))
        per_task = map_rows(stats["instances"])
        if not (scores.keys() == records.keys() == predictions.keys() == per_task.keys() == gold.keys() == task.keys()):
            raise ValueError(f"{name} does not cover the frozen sample")
        outcomes[name] = {iid for iid, score in scores.items() if score["resolved"]}
        adjusted = outcomes[name] - noise
        adjusted_total = len(task.keys() - noise)
        pricing = stats["pricing"]
        step_mean = sum(r["steps"] for r in records.values()) / len(records)
        archive_score = "../../" + str(score_dir.relative_to("runs")) if score_dir.parent == BASE else "../" + score_dir.name
        if score_dir.parent == DAY:
            archive_score = score_dir.name
        unit_resolved = pricing["cost_per_resolved"]
        resolved_cost = "—" if unit_resolved is None else f"¥{unit_resolved:.4f}"
        lines.append(
            f"| [{name}]({archive_score}/summary.json) | {stats['resolved']}/{stats['total']} ({stats['pass_at_1']:.1%}) | "
            f"{len(adjusted)}/{adjusted_total} ({len(adjusted)/adjusted_total:.1%}) | {stats['total_prompt_tokens']:,} / "
            f"{stats['total_cached_tokens']:,} / {stats['total_completion_tokens']:,} | {stats['cache_hit_rate']:.2%} | "
            f"¥{pricing['total_cost']:.4f} | ¥{pricing['cost_per_task']:.4f} / {resolved_cost} | "
            f"{step_mean:.1f} | {stats['empty_patches']} / {stats['loops_detected']} |"
        )
        measures.append({
            "group": name, "resolved": stats["resolved"], "total": stats["total"],
            "noise_adjusted_resolved": len(adjusted), "noise_adjusted_total": adjusted_total,
            "cache_hit_rate": stats["cache_hit_rate"], "cost_cny": pricing["total_cost"],
        })
        classified[name] = {}
        for iid, grade in scores.items():
            trajectory = read_jsonl(run_dir / records[iid]["trajectory"])
            code, evidence = classify(
                grade, gold[iid], task[iid], predictions[iid], records[iid], per_task[iid], trajectory, noise_ids=noise,
            )
            classified[name][iid] = {"category": code, "evidence": evidence, "score_status": grade["status"]}

    lines += ["", "成本统一按每百万 Token 的未缓存输入 ¥2.0、缓存输入 ¥0.2、输出 ¥2.0 重算。",
              "", "## 配对变化", ""]
    for before, after, label in (
        ("baseline-36steps", "ablation-harness-nothink", "Harness 配置组合"),
        ("ablation-harness-nothink", "boost-30", "Thinking"),
        ("boost-30", "ablation-fullprefix", "关闭观察遮蔽"),
    ):
        added, removed = sorted(outcomes[after] - outcomes[before]), sorted(outcomes[before] - outcomes[after])
        lines += [f"- {label}新增通过 {len(added)} 题，失去 {len(removed)} 题。",
                  f"  - 新增 {', '.join(added) or '无'}。", f"  - 失去 {', '.join(removed) or '无'}。"]
    boost, full = measures[-2:]
    lines += ["", (f"全前缀组缓存命中 {full['cache_hit_rate']:.2%}，"
              f"总成本 ¥{full['cost_cny']:.4f}（相对复评 Boost {full['cost_cny']-boost['cost_cny']:+.4f} 元），"
              f"通过数变化 {full['resolved']-boost['resolved']:+d} 题。"),
              "", "## 可观测失败归因", "",
              ("E1～E6 由官方结果、Gold 对照、工具事件和最终补丁辅助归类。路径不重合的 E1 属疑似定位偏差。"
              "日志证据不足的样本保留待人工复核。噪声审计已排除的题仍保留原始评分状态，验收以干净子集是否完整出分为准。"),
              "", "| 组 | " + " | ".join(CATEGORIES) + " |", "| --- |" + " ---: |" * len(CATEGORIES)]
    for name, cases in classified.items():
        counts = Counter(row["category"] for row in cases.values())
        lines.append(f"| {name} | " + " | ".join(str(counts[key]) for key in CATEGORIES) + " |")
    lines += ["", "[逐题归因](attribution.json) · [数据明细](comparison.json) · [运行日志](run.log)"]
    write_json(DAY / "attribution.json", classified)
    atomic_write(DAY / "report.md", "\n".join(lines) + "\n")
    update_week_plan(classified)


def update_week_plan(classified):
    if any(row["category"] == "评测中断" for cases in classified.values() for row in cases.values()):
        print("Score interruptions remain. Kept the Day 3 acceptance boxes open.")
        return
    path = Path("docs/week3-plan.md")
    old = path.read_text(encoding="utf-8")
    anchors = (
        ("- [ ] **实验 A · 纯 Harness 增益拆因", "- [x] **实验 A · 纯 Harness 增益拆因"),
        ("- [ ] **实验 B · 零前缀破坏全缓存验证", "- [x] **实验 B · 零前缀破坏全缓存验证"),
        ("Day 3 评测正在后台运行。 [后台日志](../runs/week3/day3/run.log)",
         "Day 3 四组官方评测和报告已完成。 [实验矩阵](../runs/week3/day3/report.md)"),
    )
    if all(new in old for _, new in anchors[:2]):
        return
    if any(old.count(key) != 1 for key, _ in anchors):
        print("Day 3 checklist changed; see the generated report.")
        return
    updated = old
    for key, value in anchors:
        updated = updated.replace(key, value, 1)
    if path.read_text(encoding="utf-8") != old:
        print("Day 3 checklist changed while updating; see the generated report.")
        return
    mode = path.stat().st_mode
    atomic_write(path, updated)
    path.chmod(mode)


if __name__ == "__main__":
    main()
