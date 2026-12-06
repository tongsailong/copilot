#!/usr/bin/env python3
"""capability_eval.py — Copilot 真实能力评测（只读、可重复、不调用模型）。

回答一个具体问题：**Copilot 的参与是否让 ZCode 的任务更准确、更省事、更少返工？**
做法不是另建评测平台，而是把已有任务台账（`.copilot-tasks/*/state.json`）当作
评测数据集：冻结案例清单 → 从台账计算五维指标 → 与历史基线比较 → 输出可复核结果。

五维指标（每项都标注口径）：

1. 任务成功：收口结论（自报）与独立复核（清单显式提供 `recheck` 时才算实测）；
2. 认知增益：调用次数/Token/延迟、建议处置（采纳/部分/拒绝/暂缓）、复核新问题数；
   没有反事实对照，增益只能作为代理，不能单独证明因果；
3. 执行效率：时长、工作项完成/失败/重跑、重开、认知调用与 Token；
4. 人工介入：阻塞、用户输入（`.user-inputs.jsonl`）、多会话、用户授权重开；
5. 证据质量：引用覆盖、归档、文件型证据的当下重读结果（存在/摘要一致）。

口径标签沿用 `efficiency_report.py`：`measured`（台账/文件直接计数或派生）、
`proxy`（间接代理，不能单独证明结论）、`unavailable`（没有可靠来源，不猜测）。
缺数据只降级为 `unavailable`，**不排除失败案例、不改评分规则**；案例不可读也计入
分母并在结果里列出。

用法：

    python3 -B scripts/capability_eval.py --select
    python3 -B scripts/capability_eval.py --manifest docs/capability-eval/cases.json
    python3 -B scripts/capability_eval.py --write-baseline
    python3 -B scripts/capability_eval.py --write-baseline-v2 --stamp
    python3 -B scripts/capability_eval.py --verify-baseline-v2
    python3 -B scripts/capability_eval.py --markdown docs/capability-eval/report.md

退出码：0 = 已输出；2 = 参数/清单错误；3 = 逐文件基线核对有 added/modified/
missing；1 = 内部错误。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import efficiency_report as ER  # noqa: E402

SCHEMA = "copilot-capability-eval/v1"
METRICS_VERSION = "2026-12-06.1"
RECHECK_STATES = ("verified", "plausible", "failed")
DEFAULT_MANIFEST = "docs/capability-eval/cases.json"
DEFAULT_BASELINE = "docs/capability-eval/baseline.json"
MAX_CASES_DEFAULT = 16

# v9.22 R3：逐文件基线。与 v1 聚合基线并存——v1 不覆盖、不改写，历史报告
# 的数字可以继续复核；v2 才记录“哪个文件的哪个版本”，使不一致可定位。
BASELINE_V2_SCHEMA = "copilot-capability-baseline/v2"
BASELINE_V2_RULES = "2026-12-04.1"
DEFAULT_BASELINE_V2 = "docs/capability-eval/baseline-v2.json"
DIFF_CLASSES = ("unchanged", "added", "modified", "missing", "evolved")
MAX_DIFF_ROWS = 200

# 选择顺序固定：先保证稀缺类别（视觉/多会话/干预），再补普通与发布类。
CATEGORY_ORDER = (
    "visual", "cross_session", "intervention", "cognition", "long_running",
    "complex", "bugfix", "release", "mechanical", "ordinary",
)


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _round(value, digits: int = 3):
    if isinstance(value, float):
        return round(value, digits)
    return value


def _resolve(path: str, base: str) -> str:
    path = os.path.expanduser(str(path or ""))
    if not path:
        return ""
    return path if os.path.isabs(path) else os.path.join(base, path)


def _metric(metric_id: str, label: str, value, *, unit: str = "",
            basis: str = "measured", note: str = "",
            denominator=None) -> dict:
    return {"id": metric_id, "label": label, "value": _round(value),
            "unit": unit, "basis": basis, "note": note,
            "denominator": denominator}


def _task_catalog(workspaces: list[str], tasks_roots: list[str]) -> list[dict]:
    roots = list(tasks_roots)
    for workspace in workspaces:
        roots.append(os.path.join(os.path.abspath(
            os.path.expanduser(workspace)), ".copilot-tasks"))
    paths: list[str] = []
    for root in roots:
        paths.extend(sorted(glob.glob(os.path.join(root, "*", "state.json"))))
    catalog: list[dict] = []
    seen: set[str] = set()
    for path in dict.fromkeys(os.path.abspath(item) for item in paths):
        if path in seen:
            continue
        seen.add(path)
        state = ER._read_json(path)
        if not state or not state.get("task_id"):
            continue
        catalog.append({"path": path, "state": state,
                        "row": ER._task_row(path, state)})
    return sorted(catalog, key=lambda item: item["row"]["task_id"])


def _user_input_count(task_dir: str) -> int:
    path = os.path.join(task_dir, ".user-inputs.jsonl")
    try:
        with open(path, encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
    except OSError:
        return 0


def _session_count(task_dir: str) -> int:
    data = ER._read_json(os.path.join(task_dir, "session.json")) or {}
    rows = data.get("sessions")
    return len(rows) if isinstance(rows, list) else (1 if rows else 0)


def _advice_counts(state: dict) -> dict:
    counts = {"total": 0, "accepted": 0, "partially_accepted": 0,
              "rejected": 0, "deferred": 0, "pending": 0}
    for record in state.get("cognition_calls") or []:
        if not isinstance(record, dict):
            continue
        items = [item for item in record.get("advice") or []
                 if isinstance(item, dict)]
        if not items:
            continue
        counts["total"] += len(items)
        for item in items:
            disposition = str(item.get("disposition") or "")
            if disposition in counts:
                counts[disposition] += 1
            else:
                counts["pending"] += 1
    return counts


def _signals(item: dict) -> dict:
    state = item["state"]
    row = item["row"]
    task_dir = os.path.dirname(item["path"])
    calls = [c for c in state.get("cognition_calls") or []
             if isinstance(c, dict)]
    blocks = [b for b in state.get("blocks") or [] if isinstance(b, dict)]
    advice = _advice_counts(state)
    findings = 0
    for call in calls:
        counts = call.get("findings_count")
        if isinstance(counts, dict):
            findings += sum(int(counts.get(k) or 0)
                            for k in ("blocking", "major", "minor", "info"))
    quality_reports = [q for q in state.get("quality_reports") or []
                       if isinstance(q, dict)]
    quality_warnings = sum(len(q.get("warnings") or [])
                           for q in quality_reports)
    # 质量报告自身的 verdict 才是 PWW 的事实来源；closure.quality.verdict 记的是
    # 用户接受状态（unrecorded/accepted…），不能混用。
    quality_verdict = ""
    for report in quality_reports:
        quality_verdict = str(report.get("verdict") or quality_verdict)
    categories: list[str] = []

    def add(name: str, hit: bool) -> None:
        if hit and name not in categories:
            categories.append(name)

    add("visual", any(c.get("images") or c.get("image_delivery") for c in calls))
    add("cross_session", _session_count(task_dir) > 1)
    add("intervention", bool(blocks) or _user_input_count(task_dir) > 0
        or int(row.get("reopens") or 0) > 0)
    add("cognition", bool(calls))
    add("long_running", (row.get("duration_hours") or 0) >= 1.0)
    add("complex", row.get("risk") == "high"
        and (len(calls) >= 2 or int(row.get("actions_total") or 0) >= 5))
    add("bugfix", row.get("task_kind") == "bugfix")
    add("release", row.get("task_kind") in ("release", "docs"))
    add("mechanical", row.get("task_kind") in ("mechanical", "standard")
        and row.get("risk") == "low")
    add("ordinary", not categories)
    primary = next((name for name in CATEGORY_ORDER if name in categories),
                   "ordinary")
    return {
        "categories": categories, "primary": primary,
        "rows": {
            "task_id": row["task_id"],
            "task_kind": row["task_kind"],
            "risk": row["risk"],
            "closed": row["closed"],
            "verdict": row["verdict"],
            "cognition_calls": len(calls),
            "images": sum(1 for c in calls if c.get("images")),
            "blocks": len(blocks),
            "blocks_resolved": sum(1 for b in blocks if b.get("resolved_at")),
            "user_inputs": _user_input_count(task_dir),
            "sessions": _session_count(task_dir),
            "advice": advice,
            "findings": findings,
            "quality_verdict": quality_verdict,
            "quality_warnings": quality_warnings,
        },
    }


def _case_record(item: dict, case_id: str, workspace: str) -> dict:
    signals = _signals(item)
    path = item["path"]
    rel = os.path.relpath(path, workspace) if workspace else path
    return {
        "case_id": case_id,
        "task_id": item["row"]["task_id"],
        "state_path": rel,
        "state_sha256": _sha256_file(path),
        "category": signals["primary"],
        "categories": list(signals["categories"]),
        "goal_excerpt": str(item["state"].get("goal") or "")[:200],
    }


def select_cases(catalog: list[dict], workspace: str, *,
                 max_cases: int = MAX_CASES_DEFAULT,
                 include_open: bool = False,
                 exclude_task: str = "") -> list[dict]:
    """确定性分层选择：每个非空类别先取一个，再按 task_id 补齐到上限。"""
    candidates = []
    for item in catalog:
        row = item["row"]
        if row["task_id"] == exclude_task:
            continue
        if not include_open and not row["closed"]:
            continue
        candidates.append(item)
    grouped: dict[str, list[dict]] = {}
    for item in candidates:
        signals = _signals(item)
        grouped.setdefault(signals["primary"], []).append(item)
    picked: list[dict] = []
    seen: set[str] = set()
    for category in CATEGORY_ORDER:
        for item in grouped.get(category) or []:
            tid = item["row"]["task_id"]
            if tid in seen:
                continue
            picked.append(item)
            seen.add(tid)
            break
    for item in candidates:
        if len(picked) >= max_cases:
            break
        tid = item["row"]["task_id"]
        if tid in seen:
            continue
        picked.append(item)
        seen.add(tid)
    picked = picked[:max_cases]
    return [_case_record(item, f"C{index:02d}", workspace)
            for index, item in enumerate(picked, 1)]


def load_manifest(path: str) -> dict:
    data = ER._read_json(os.path.abspath(os.path.expanduser(path)))
    if not data or data.get("schema") != SCHEMA:
        raise ValueError(f"清单不是 {SCHEMA}：{path}")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("清单没有 cases。")
    ids = [str(case.get("case_id") or "") for case in cases]
    if len(set(ids)) != len(ids) or not all(ids):
        raise ValueError("清单 case_id 缺失或重复。")
    return data


def write_manifest(path: str, cases: list[dict], *, workspace: str,
                   stamp: bool = False, note: str = "") -> dict:
    payload = {
        "schema": SCHEMA,
        "metrics_version": METRICS_VERSION,
        "workspace": os.path.abspath(workspace) if workspace else "",
        "selection": {
            "rule": "确定性分层：按固定类别顺序各取一个，再按 task_id 补齐；"
                    "排除未收口任务与评测任务自身。",
            "max_cases": MAX_CASES_DEFAULT,
            "categories": list(CATEGORY_ORDER),
        },
        "note": note or "冻结案例清单：state_sha256 用于发现案例数据漂移；"
                        "新增案例只追加，不改写既有 case_id。",
        "cases": cases,
    }
    if stamp:
        import datetime
        payload["frozen_at"] = datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec="seconds")
    target = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    return payload


def _recheck_state(recheck: dict) -> str:
    """独立复核三态归一：verified / plausible / failed；未提供时为 ""。

    `plausible` 只表示“证据方向成立但存在未覆盖部分”，不能算通过，也不是失败。
    历史清单里的 `pass`/`fail` 仍按同一口径读取，不需要改写旧清单。
    """
    data = recheck if isinstance(recheck, dict) else {}
    state = str(data.get("state") or "").strip().lower()
    if state in ("verified", "plausible", "failed"):
        return state
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict in ("pass", "verified"):
        return "verified"
    if verdict == "plausible":
        return "plausible"
    if verdict in ("fail", "failed"):
        return "failed"
    return ""


def _evidence_recheck(state: dict) -> dict:
    """只读重读文件型证据：存在性 + 摘要。历史文件缺失是事实，不是猜测。"""
    checked = ok = mismatch = missing = 0
    inline = 0
    for entry in state.get("evidence") or []:
        if not isinstance(entry, dict) or entry.get("dropped"):
            continue
        hint = str(entry.get("path_hint") or "")
        if not hint or hint == "<inline>":
            inline += 1
            continue
        checked += 1
        if not os.path.isfile(hint):
            missing += 1
        elif _sha256_file(hint) == str(entry.get("sha256") or ""):
            ok += 1
        else:
            mismatch += 1
    return {"files_checked": checked, "files_ok": ok,
            "files_mismatch": mismatch, "files_missing": missing,
            "inline": inline}


def evaluate_case(case: dict, base: str, *, workspace: str) -> dict:
    path = _resolve(case.get("state_path") or "", workspace or base)
    state = ER._read_json(path)
    case_id = str(case.get("case_id") or "")
    task_id = str(case.get("task_id") or "")
    if not state:
        return {"case_id": case_id, "task_id": task_id,
                "category": case.get("category") or "",
                "available": False,
                "reason": f"状态不可读：{path or '(空路径)'}"}
    signals = _signals({"state": state, "row": ER._task_row(path, state),
                        "path": path})
    row = signals["rows"]
    erow = ER._task_row(path, state)
    digest = _sha256_file(path)
    expected = str(case.get("state_sha256") or "")
    closure = state.get("closure") if isinstance(state.get("closure"), dict) else {}
    contract = state.get("contract") if isinstance(state.get("contract"), dict) else {}
    criteria = [c for c in contract.get("criteria") or [] if isinstance(c, dict)]
    recheck = case.get("recheck") if isinstance(case.get("recheck"), dict) else {}
    quality_reports = [q for q in state.get("quality_reports") or []
                       if isinstance(q, dict)]
    result = {
        "case_id": case_id,
        "task_id": task_id,
        "category": case.get("category") or "",
        "categories": signals["categories"],
        "available": True,
        "closed": bool(closure.get("closed")),
        "verdict": str(closure.get("verdict") or ""),
        "duration_hours": erow.get("duration_hours"),
        "goal": str(state.get("goal") or "")[:300],
        "intent_available": bool(state.get("intent")),
        "criteria_total": len(criteria),
        "criteria_met": sum(1 for c in criteria
                            if str(c.get("status")) == "met"),
        "criteria_with_evidence": sum(
            1 for c in criteria if c.get("evidence_refs")),
        "actions_total": erow.get("actions_total", 0),
        "actions_done": erow.get("actions_done", 0),
        "actions_failed": erow.get("actions_failed", 0),
        "reruns": erow.get("reruns", 0),
        "reopens": erow.get("reopens", 0),
        "evidence_total": erow.get("evidence_total", 0),
        "evidence_dropped": erow.get("evidence_dropped", 0),
        "evidence_refs": erow.get("evidence_refs", 0),
        "evidence_unique": erow.get("evidence_unique", 0),
        "evidence_recheck": _evidence_recheck(state),
        "cognition_calls": erow.get("cognition_calls", 0),
        "cognition_tokens": erow.get("cognition_tokens", 0),
        "cognition_latencies": erow.get("cognition_latencies") or [],
        "images": row.get("images", 0),
        "advice": row.get("advice"),
        "findings": row.get("findings", 0),
        "blocks": row.get("blocks", 0),
        "blocks_resolved": row.get("blocks_resolved", 0),
        "user_inputs": row.get("user_inputs", 0),
        "sessions": row.get("sessions", 0),
        "quality_verdict": erow.get("quality_verdict", ""),
        "quality_warnings": row.get("quality_warnings", 0),
        "tests_required": bool((contract.get("test_policy") or {})
                               .get("commands")),
        "tests_recorded": bool(erow.get("quality_verdict")),
        "data_drift": bool(expected and digest and expected != digest),
        "recheck": {
            "provided": bool(recheck),
            "verdict": str(recheck.get("verdict") or ""),
            "state": _recheck_state(recheck),
            "basis": str(recheck.get("basis") or ""),
            "note": str(recheck.get("note") or ""),
        },
        "goal_deviation": str(case.get("goal_deviation") or "unverified"),
        "delivered_defects": case.get("delivered_defects"),
    }
    return result


def _latency(rows: list[float], q: float):
    return ER._percentile([float(v) for v in rows], q)


def summarize(cases: list[dict], *, metrics_version: str = METRICS_VERSION) -> dict:
    available = [c for c in cases if c.get("available")]
    unavailable = [c for c in cases if not c.get("available")]
    closed_pass = [c for c in available
                   if c["closed"] and c["verdict"] == "pass"]
    provided = [c for c in available if c["recheck"]["provided"]]
    # 只有归一后落在 verified/plausible/failed 的复核才算“有复核”：空串、拼写
    # 错误或未知状态不能进入覆盖率分子，否则覆盖率会被无法识别的结论抬高。
    def _state(case: dict) -> str:
        return _recheck_state(case.get("recheck") or {})
    rechecked = [c for c in provided if _state(c) in RECHECK_STATES]
    recheck_invalid = [c for c in provided if _state(c) not in RECHECK_STATES]
    recheck_verified = [c for c in rechecked if _state(c) == "verified"]
    recheck_plausible = [c for c in rechecked if _state(c) == "plausible"]
    recheck_failed = [c for c in rechecked if _state(c) == "failed"]
    with_calls = [c for c in available if c["cognition_calls"] > 0]
    latencies = [value for c in available
                 for value in c["cognition_latencies"]]
    advice_ids = ("accepted", "partially_accepted", "rejected", "deferred")
    advice = {key: sum(int((c.get("advice") or {}).get(key) or 0)
                       for c in available)
              for key in ("total",) + advice_ids + ("pending",)}
    disposed = sum(advice[key] for key in advice_ids)
    quality_warn = [c for c in available
                    if c["quality_verdict"] == "pass_with_warnings"]
    defect_known = [c for c in available
                    if c.get("delivered_defects") is not None]
    defect_count = sum(int(c.get("delivered_defects") or 0)
                       for c in defect_known)
    deviation = {}
    for case in available:
        key = case.get("goal_deviation") or "unverified"
        deviation[key] = deviation.get(key, 0) + 1
    durations = [c["duration_hours"] for c in available
                 if isinstance(c.get("duration_hours"), (int, float))]
    tokens = sum(int(c.get("cognition_tokens") or 0) for c in available)
    calls = sum(int(c.get("cognition_calls") or 0) for c in available)
    evidence_files = {"checked": 0, "ok": 0, "mismatch": 0, "missing": 0}
    for case in available:
        row = case["evidence_recheck"]
        evidence_files["checked"] += row["files_checked"]
        evidence_files["ok"] += row["files_ok"]
        evidence_files["mismatch"] += row["files_mismatch"]
        evidence_files["missing"] += row["files_missing"]
    categories: dict[str, int] = {}
    for case in cases:
        categories[case.get("category") or "unknown"] = \
            categories.get(case.get("category") or "unknown", 0) + 1
    metrics = [
        _metric("cases_total", "评测案例", len(cases),
                note="冻结清单里的全部案例；不可读案例仍计入分母。"),
        _metric("cases_available", "可评估案例", len(available),
                denominator=len(cases)),
        _metric("cases_unavailable", "不可读案例", len(unavailable),
                note="不排除、不替换；原因逐案列出。"),
        _metric("cases_drift", "案例数据漂移",
                sum(1 for c in available if c.get("data_drift")),
                note="state.json 与冻结时摘要不同：结果仍按当前数据计算并显式标记。"),
        # 1. 任务成功
        _metric("success_self_reported_pass", "自报收口 PASS", len(closed_pass),
                basis="proxy", denominator=len(available),
                note="收口结论来自 ZCode 自检；没有独立复核时不能当作真实验收。"),
        _metric("success_self_reported_rate", "自报成功率",
                len(closed_pass) / len(cases) if cases else None,
                basis="proxy", unit="ratio", denominator=len(cases),
                note="分母是清单全部案例：不可读案例不能被当作成功，也不剔除。"),
        _metric("success_recheck_verified", "独立复核通过", len(recheck_verified),
                denominator=len(rechecked),
                note="只有清单显式提供 recheck 且判为 verified 的案例才算通过；"
                     "其余标注未验证或存疑。"),
        _metric("success_recheck_plausible", "独立复核存疑",
                len(recheck_plausible), denominator=len(rechecked),
                note="plausible 表示证据方向成立但存在未覆盖部分，不能与 verified 合并。"),
        _metric("success_recheck_failed", "独立复核未通过", len(recheck_failed),
                denominator=len(rechecked)),
        _metric("success_recheck_invalid", "复核结论无法识别",
                len(recheck_invalid), denominator=len(provided),
                note="提供了 recheck 但状态为空/未知的案例不计入覆盖率，单独计数待修清单。"),
        _metric("success_recheck_coverage", "独立复核覆盖率",
                len(rechecked) / len(cases) if cases else None,
                unit="ratio", denominator=len(cases),
                note="分母是清单全部案例（不可读案例不剔除）；"
                     "只有 verified/plausible/failed 三态计入覆盖率，只有 verified 计入通过。"),
        # 2. 认知增益
        _metric("cognition_cases_with_calls", "有认知调用的案例", len(with_calls),
                denominator=len(available)),
        _metric("cognition_calls", "认知调用次数", calls),
        _metric("cognition_tokens", "认知 Token 合计", tokens,
                note="只汇总台账里有 usage 的调用；缺 usage 的调用不猜测。"),
        _metric("cognition_latency_p50", "调用延迟 P50", _latency(latencies, 0.5),
                unit="ms", basis="measured" if latencies else "unavailable"),
        _metric("cognition_latency_p95", "调用延迟 P95", _latency(latencies, 0.95),
                unit="ms", basis="measured" if latencies else "unavailable"),
        _metric("advice_total", "可行动建议", advice["total"]),
        _metric("advice_accepted", "建议采纳", advice["accepted"]),
        _metric("advice_modified", "建议部分采纳", advice["partially_accepted"]),
        _metric("advice_rejected", "建议拒绝", advice["rejected"]),
        _metric("advice_deferred", "建议暂缓", advice["deferred"]),
        _metric("advice_pending", "建议未处置", advice["pending"]),
        _metric("advice_disposed_rate", "建议处置率",
                disposed / advice["total"] if advice["total"] else None,
                unit="ratio", basis="measured" if advice["total"] else "unavailable"),
        _metric("review_findings", "复核发现的问题", sum(
            int(c.get("findings") or 0) for c in available), basis="proxy",
            note="来自复核调用的 findings_count；不代表全部被修复或有效。"),
        # 3. 执行效率
        _metric("efficiency_duration_p50", "任务时长 P50",
                _latency(durations, 0.5), unit="h",
                basis="measured" if durations else "unavailable"),
        _metric("efficiency_duration_p95", "任务时长 P95",
                _latency(durations, 0.95), unit="h",
                basis="measured" if durations else "unavailable"),
        _metric("efficiency_actions_done", "工作项完成",
                sum(int(c["actions_done"]) for c in available),
                denominator=sum(int(c["actions_total"]) for c in available)),
        _metric("efficiency_actions_failed", "工作项失败",
                sum(int(c["actions_failed"]) for c in available)),
        _metric("efficiency_reruns", "工作项重跑",
                sum(int(c["reruns"]) for c in available)),
        _metric("efficiency_reopens", "任务重开",
                sum(int(c["reopens"]) for c in available)),
        _metric("efficiency_tokens_per_call", "每次认知 Token",
                tokens / calls if calls else None, unit="tokens",
                basis="proxy" if calls else "unavailable"),
        _metric("tests_required_cases", "要求测试的案例",
                sum(1 for c in available if c["tests_required"])),
        # 4. 人工介入
        _metric("intervention_blocks", "阻塞", sum(int(c["blocks"]) for c in available)),
        _metric("intervention_blocks_resolved", "已解除阻塞",
                sum(int(c["blocks_resolved"]) for c in available)),
        _metric("intervention_user_inputs", "用户输入条数",
                sum(int(c["user_inputs"]) for c in available)),
        _metric("intervention_multi_session_cases", "多会话案例",
                sum(1 for c in available if c["sessions"] > 1)),
        _metric("intervention_reopened_cases", "发生重开的案例",
                sum(1 for c in available if c["reopens"] > 0)),
        # 5. 证据质量
        _metric("evidence_total", "证据总数",
                sum(int(c["evidence_total"]) for c in available)),
        _metric("evidence_dropped", "归档证据",
                sum(int(c["evidence_dropped"]) for c in available)),
        _metric("evidence_refs", "证据引用",
                sum(int(c["evidence_refs"]) for c in available)),
        _metric("evidence_unique_ratio", "引用去重率",
                (sum(int(c["evidence_unique"]) for c in available)
                 / sum(int(c["evidence_refs"]) for c in available))
                if sum(int(c["evidence_refs"]) for c in available) else None,
                unit="ratio"),
        _metric("evidence_criteria_coverage", "条件证据覆盖",
                (sum(int(c["criteria_with_evidence"]) for c in available)
                 / sum(int(c["criteria_total"]) for c in available))
                if sum(int(c["criteria_total"]) for c in available) else None,
                unit="ratio"),
        _metric("evidence_files_checked", "文件型证据重读", evidence_files["checked"],
                note="评测时点重读：历史文件可能已被清理，缺失按事实记录。"),
        _metric("evidence_files_ok", "重读一致", evidence_files["ok"],
                denominator=evidence_files["checked"]),
        _metric("evidence_files_mismatch", "重读不符", evidence_files["mismatch"],
                denominator=evidence_files["checked"]),
        _metric("evidence_files_missing", "文件已缺失", evidence_files["missing"],
                denominator=evidence_files["checked"]),
        # 阶段与缺陷
        _metric("quality_pass_with_warnings", "PWW 案例", len(quality_warn)),
        _metric("quality_warnings", "质量报告警告",
                sum(int(c["quality_warnings"]) for c in available)),
        _metric("delivered_defects_known", "已知交付缺陷", defect_count,
                denominator=len(defect_known),
                note="只有清单显式提供 delivered_defects 的案例才算已知；"
                     "其余标注未验证。"),
        _metric("goal_deviation_unverified", "目标偏差未验证",
                deviation.get("unverified", 0), denominator=len(available),
                note="台账没有客观的目标偏差标注；不自动猜测，需人工复核。"),
        _metric("goal_deviation_minor", "目标偏差（轻微）",
                deviation.get("minor", 0)),
        _metric("goal_deviation_major", "目标偏差（严重）",
                deviation.get("major", 0)),
    ]
    return {
        "schema": SCHEMA,
        "metrics_version": metrics_version,
        "case_ids": [str(c.get("case_id") or "") for c in cases],
        "categories": dict(sorted(categories.items())),
        "metrics": metrics,
        "unavailable_cases": [
            {"case_id": c.get("case_id"), "task_id": c.get("task_id"),
             "reason": c.get("reason")} for c in unavailable],
        "limitations": [
            "历史任务全部为自报 PASS，没有 PARTIAL/BLOCKED 终态案例；"
            "成功率不能据此推断真实成功率。",
            "独立复核只有 verified 计入通过；plausible 表示证据方向成立但存在"
            "未覆盖部分，既不算通过也不算失败。",
            "认知增益没有反事实对照；调用次数、建议处置只是代理指标，"
            "不能单独证明 Copilot 带来了多少增量。",
            "交付缺陷与目标偏差缺少客观标注；未标注一律计为未验证。",
            "文件型证据按评测时点重读；历史文件被清理会产生 missing，"
            "这只说明现在不可复核，不反推登记时无效。",
        ],
    }


def _baseline_values(summary: dict) -> dict:
    return {row["id"]: row["value"] for row in summary["metrics"]
            if isinstance(row.get("value"), (int, float))}


# ── v9.22 R3：逐文件基线（baseline-v2） ─────────────────────────────────────
#
# 目的：v1 基线只保存聚合值，无法回答“175/4 与 173/6 差在哪两个文件”。v2 为
# 每个案例保存状态、证据、报告与任务产物的 path/sha256/size/version，并绑定
# 生成时的 Git commit 与 tree。规则：
#
# * 只读生成；不跟随符号链接（记录 link_target），不读不可读文件；
# * 路径在工作区内记相对路径，工作区外记绝对路径并标 scope=external；
# * `version=git` 仅表示该文件受 Git 跟踪，不表示内容与 HEAD 一致；
# * 生成顺序确定（按 path/role 排序），`--stamp` 才写 generated_at；
# * 核对区分 unchanged/added/modified/missing/evolved；只有“任务生命周期确实
#   推进（status 或 closed_at 变化）”的 state.json 变化算 evolved，其余差异
#   一律失败关闭，不用“看起来合理”替代证据。
# * 基线登记过内容、当前已读不到内容的文件记为 missing（不能因为路径仍能从
#   state 里枚举出来就降级成 modified）。
# * scope=external 的文件（任务证据指向工作区外，例如 /tmp 下的命令输出）不受
#   本仓库控制，可能被系统清理；其 missing 单列在 `external` 里如实报出，
#   不计入 corpus 身份失败，但其**内容变化仍失败关闭**。工作区内文件的
#   missing/modified/added 一律失败关闭，口径不放松。

def _git_snapshot(workspace: str) -> dict:
    """只读记录 Git 基线；不可用时不猜，available=False。"""
    snapshot = {"available": False, "commit": "", "tree": "",
                "worktree_clean": None, "dirty_entries": 0}

    def _run(args: list[str]) -> str | None:
        try:
            result = subprocess.run(
                ["git", "-C", workspace, *args],
                capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout if result.returncode == 0 else None

    if not workspace or not os.path.isdir(workspace):
        return snapshot
    commit = _run(["rev-parse", "HEAD"])
    tree = _run(["rev-parse", "HEAD^{tree}"])
    if commit is None or tree is None:
        return snapshot
    status = _run(["status", "--porcelain"])
    dirty = len([line for line in (status or "").splitlines() if line.strip()])
    snapshot.update({
        "available": True,
        "commit": commit.strip(),
        "tree": tree.strip(),
        "worktree_clean": dirty == 0,
        "dirty_entries": dirty,
    })
    return snapshot


def _git_tracked(workspace: str) -> set[str]:
    try:
        result = subprocess.run(
            ["git", "-C", workspace, "ls-files", "-z"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return set()
    if result.returncode != 0:
        return set()
    return {item for item in result.stdout.split("\0") if item}


def _v2_file_entry(path: str, *, role: str, workspace: str,
                   tracked: set[str]) -> dict:
    """单个文件的版本记录；不可读/符号链接按事实记录，不跟随。"""
    is_link = os.path.islink(path)
    # 符号链接按链接自身的位置归属工作区，不用 realpath（会跟随到外部目标）。
    located = os.path.abspath(path) if is_link else os.path.realpath(path)
    root = os.path.realpath(workspace) if workspace else ""
    inside = bool(root) and (located == root or located.startswith(root + os.sep))
    rel = os.path.relpath(located, root) if inside else ""
    entry = {
        "path": (rel.replace(os.sep, "/") if inside else located),
        "role": role,
        "scope": "workspace" if inside else "external",
        "symlink": is_link,
        "readable": False,
        "sha256": "",
        "size": None,
        "version": ("git" if inside and not is_link
                    and rel.replace(os.sep, "/") in tracked else "worktree"),
    }
    if is_link:
        # 不跟随：符号链接可以指向工作区外，跟随会让基线内容依赖外部状态。
        try:
            entry["link_target"] = os.readlink(path)
        except OSError:
            entry["link_target"] = ""
        return entry
    if os.path.isfile(path):
        entry["sha256"] = _sha256_file(path)
        try:
            entry["size"] = os.path.getsize(path)
        except OSError:
            entry["size"] = None
        entry["readable"] = bool(entry["sha256"])
    return entry


def _task_files(task_dir: str) -> list[str]:
    """任务目录下的普通文件（递归，确定顺序）；排除字节码与版本库元数据。"""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(task_dir):
        dirnames[:] = sorted(name for name in dirnames
                             if name not in ("__pycache__", ".git"))
        for name in sorted(filenames):
            if name.endswith((".pyc", ".pyo")):
                continue
            out.append(os.path.join(dirpath, name))
    return out


def build_case_snapshot(case: dict, base: str, *, workspace: str,
                        tracked: set[str]) -> dict:
    # 与 evaluate_case 同一解析口径：案例路径相对工作区；工作区未提供时回退
    # 到清单目录。
    state_path = _resolve(case.get("state_path") or "", workspace or base)
    state = ER._read_json(state_path) if state_path else None
    files: list[dict] = []
    seen: set[str] = set()

    def _add(path: str, role: str) -> None:
        if not path:
            return
        real = os.path.realpath(path)
        if real in seen:
            return
        seen.add(real)
        files.append(_v2_file_entry(path, role=role, workspace=workspace,
                                    tracked=tracked))

    case_dir = os.path.dirname(state_path) if state_path else ""
    if state_path and os.path.isfile(state_path):
        _add(state_path, "state")
    if case_dir and os.path.isdir(case_dir):
        for path in _task_files(case_dir):
            if os.path.realpath(path) == os.path.realpath(state_path or ""):
                continue
            name = os.path.basename(path)
            if name == ".user-inputs.jsonl":
                role = "user-input"
            elif name.startswith(("closure", "report")) or "report" in name:
                role = "report"
            else:
                role = "artifact"
            _add(path, role)
    for entry in (state or {}).get("evidence") or []:
        if not isinstance(entry, dict) or entry.get("dropped"):
            continue
        hint = str(entry.get("path_hint") or "")
        if not hint or hint == "<inline>":
            continue
        _add(hint, "evidence")
    files.sort(key=lambda item: (item["path"], item["role"]))
    rel_state = state_path
    if state_path and workspace:
        root = os.path.realpath(workspace)
        real_state = os.path.realpath(state_path)
        if real_state == root or real_state.startswith(root + os.sep):
            rel_state = os.path.relpath(real_state, root)
    return {
        "case_id": str(case.get("case_id") or ""),
        "task_id": str(case.get("task_id") or ""),
        "category": str(case.get("category") or ""),
        "state_path": rel_state,
        "state_sha256": _sha256_file(state_path) if state_path else "",
        "status": str((state or {}).get("status") or ""),
        "closed_at": str((state or {}).get("closed_at") or ""),
        "files": files,
    }


def build_baseline_v2(*, manifest_path: str, workspace: str,
                      stamp: bool = False) -> dict:
    manifest = load_manifest(manifest_path)
    base = os.path.dirname(os.path.abspath(manifest_path))
    tracked = _git_tracked(workspace)
    cases = [build_case_snapshot(case, base, workspace=workspace,
                                 tracked=tracked)
             for case in manifest["cases"]]
    payload = {
        "schema": BASELINE_V2_SCHEMA,
        "metrics_version": METRICS_VERSION,
        "rules_version": BASELINE_V2_RULES,
        "workspace": os.path.abspath(workspace) if workspace else "",
        "manifest": os.path.abspath(manifest_path),
        "git": _git_snapshot(workspace),
        "case_ids": [case["case_id"] for case in cases],
        "cases": cases,
    }
    if stamp:
        import datetime
        payload["generated_at"] = datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec="seconds")
    return payload


def write_baseline_v2(path: str, payload: dict) -> str:
    target = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    return target


def _lifecycle_advanced(base_case: dict, current: dict) -> bool:
    """任务生命周期是否确实推进：只有 status/closed_at 变化才算可解释演进。"""
    return (str(base_case.get("status") or "") != str(current.get("status") or "")
            or str(base_case.get("closed_at") or "")
            != str(current.get("closed_at") or ""))


def verify_baseline_v2(baseline: dict, *, manifest_path: str,
                       workspace: str) -> dict:
    if baseline.get("schema") != BASELINE_V2_SCHEMA:
        raise ValueError(f"基线不是 {BASELINE_V2_SCHEMA}："
                         f"{baseline.get('schema')!r}")
    manifest = load_manifest(manifest_path)
    base = os.path.dirname(os.path.abspath(manifest_path))
    tracked = _git_tracked(workspace)
    manifest_by_id = {str(case.get("case_id") or ""): case
                      for case in manifest["cases"]}
    counts = {name: 0 for name in DIFF_CLASSES}
    rows: list[dict] = []
    missing_cases: list[str] = []
    for base_case in baseline.get("cases") or []:
        case_id = str(base_case.get("case_id") or "")
        case = manifest_by_id.get(case_id)
        if case is None:
            missing_cases.append(case_id)
            continue
        current = build_case_snapshot(case, base, workspace=workspace,
                                      tracked=tracked)
        base_files = {item["path"]: item for item in base_case.get("files") or []}
        now_files = {item["path"]: item for item in current.get("files") or []}
        for path, before in base_files.items():
            after = now_files.get(path)
            if after is None or (before.get("sha256")
                                 and not after.get("sha256")):
                cls = "missing"
            elif (before.get("sha256") == after.get("sha256")
                  and before.get("size") == after.get("size")):
                cls = "unchanged"
            elif (path == str(base_case.get("state_path") or "")
                  and _lifecycle_advanced(base_case, current)):
                cls = "evolved"
            else:
                cls = "modified"
            counts[cls] += 1
            if cls != "unchanged":
                rows.append({"case_id": case_id, "path": path,
                             "role": before.get("role"), "class": cls,
                             "scope": before.get("scope"),
                             "sha256": before.get("sha256"),
                             "current_sha256": (after or {}).get("sha256")})
        for path, after in now_files.items():
            if path in base_files:
                continue
            counts["added"] += 1
            rows.append({"case_id": case_id, "path": path,
                         "role": after.get("role"), "class": "added",
                         "scope": after.get("scope"),
                         "sha256": "", "current_sha256": after.get("sha256")})
    current_git = _git_snapshot(workspace)
    base_git = baseline.get("git") or {}
    git_drift = bool(base_git.get("available")) and (
        base_git.get("commit") != current_git.get("commit")
        or base_git.get("tree") != current_git.get("tree"))
    external_missing = [row for row in rows
                        if row["class"] == "missing"
                        and row.get("scope") == "external"]
    failures = (counts["added"] + counts["modified"] + counts["missing"]
                - len(external_missing))
    return {
        "schema": "copilot-capability-baseline-verify/v1",
        "baseline_schema": BASELINE_V2_SCHEMA,
        "rules_version": BASELINE_V2_RULES,
        "ok": failures == 0 and not missing_cases,
        "counts": counts,
        "failures": failures,
        "external": {
            "missing": len(external_missing),
            "rows": external_missing[:MAX_DIFF_ROWS],
            "note": ("工作区外（scope=external）的文件不受本仓库控制，"
                     "缺失时如实列出但不计入 corpus 身份失败；"
                     "其内容变化仍按 modified 失败关闭。"),
        },
        "missing_cases": missing_cases,
        "git": {
            "baseline": base_git,
            "current": current_git,
            "drift": git_drift,
        },
        "diffs": rows[:MAX_DIFF_ROWS],
        "diffs_truncated": len(rows) > MAX_DIFF_ROWS,
        "total_diffs": len(rows),
    }


def build_report(*, manifest_path: str, workspace: str,
                 tasks_roots: list[str], baseline_path: str,
                 write_baseline: bool = False, stamp: bool = False) -> dict:
    manifest = load_manifest(manifest_path)
    base = os.path.dirname(os.path.abspath(manifest_path))
    cases = [evaluate_case(case, base, workspace=workspace)
             for case in manifest["cases"]]
    summary = summarize(cases)
    summary["manifest"] = os.path.abspath(manifest_path)
    summary["workspace"] = os.path.abspath(workspace) if workspace else ""
    summary["cases"] = cases
    baseline = ER._read_json(os.path.abspath(
        os.path.expanduser(baseline_path))) if baseline_path else None
    comparison = {"path": os.path.abspath(
        os.path.expanduser(baseline_path)) if baseline_path else "",
        "available": bool(baseline), "comparable": False, "deltas": {}}
    if baseline:
        same_cases = baseline.get("case_ids") == summary["case_ids"]
        same_version = baseline.get("metrics_version") == METRICS_VERSION
        comparison["comparable"] = bool(same_cases and same_version)
        comparison["same_case_set"] = same_cases
        comparison["same_metrics_version"] = same_version
        if comparison["comparable"]:
            current = _baseline_values(summary)
            previous = baseline.get("values") or {}
            comparison["deltas"] = {
                key: _round(current.get(key) - value)
                for key, value in sorted(previous.items())
                if isinstance(value, (int, float))
                and isinstance(current.get(key), (int, float))}
    summary["baseline"] = comparison
    if write_baseline and baseline_path:
        payload = {
            "schema": SCHEMA,
            "metrics_version": METRICS_VERSION,
            "case_ids": summary["case_ids"],
            "values": _baseline_values(summary),
            "cases": {case["case_id"]: {
                "task_id": case.get("task_id"),
                "category": case.get("category"),
                "closed": case.get("closed"),
                "verdict": case.get("verdict"),
            } for case in cases},
        }
        if stamp:
            import datetime
            payload["frozen_at"] = datetime.datetime.now(
                datetime.timezone.utc).isoformat(timespec="seconds")
        target = os.path.abspath(os.path.expanduser(baseline_path))
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2,
                      sort_keys=True)
            fh.write("\n")
        summary["baseline"]["written"] = target
    if stamp:
        import datetime
        summary["generated_at"] = datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec="seconds")
    return summary


def render_markdown(report: dict) -> str:
    lines = [
        "# Copilot 真实能力评测结果",
        "",
        f"- 指标口径版本：`{report['metrics_version']}`",
        f"- 案例数：{len(report['cases'])}"
        f"（可评估 {sum(1 for c in report['cases'] if c.get('available'))}）",
        f"- 清单：`{report['manifest']}`",
        "",
        "## 五维指标",
        "",
        "| 指标 | 值 | 单位 | 口径 | 分母 | 说明 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in report["metrics"]:
        value = row["value"]
        shown = "—" if value is None else (
            f"{value:.3f}" if isinstance(value, float) else str(value))
        lines.append(
            f"| {row['label']} | {shown} | {row['unit'] or '-'} | "
            f"{row['basis']} | {row['denominator'] if row['denominator'] is not None else '-'} | "
            f"{row['note'] or ''} |")
    lines += ["", "## 案例", "",
              "| 案例 | 任务 | 类别 | 收口 | 认知调用 | Token | 证据 | 复核 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for case in report["cases"]:
        if not case.get("available"):
            lines.append(f"| {case['case_id']} | {case['task_id']} | "
                         f"{case.get('category') or ''} | 不可读 | - | - | - | - |")
            continue
        recheck = case["recheck"]
        lines.append(
            f"| {case['case_id']} | {case['task_id']} | {case['category']} | "
            f"{case['verdict'] or 'open'} | {case['cognition_calls']} | "
            f"{case['cognition_tokens']} | {case['evidence_total']} | "
            f"{'未验证' if not recheck['provided'] else (recheck.get('state') or '无法识别')} |")
    baseline = report.get("baseline") or {}
    lines += ["", "## 与历史基线", ""]
    if not baseline.get("available"):
        lines.append("未找到基线文件；本次结果可作为首个基线。")
    elif not baseline.get("comparable"):
        lines.append("基线案例集或指标版本不同，**不做数值比较**（避免用不同分母制造提升）。")
    else:
        deltas = baseline.get("deltas") or {}
        lines.append("案例集与指标版本一致，以下为相对基线的变化：")
        lines += ["", "| 指标 | 变化 |", "| --- | --- |"]
        for key, value in deltas.items():
            lines.append(f"| {key} | {value:+} |")
    lines += ["", "## 限制", ""]
    lines += [f"- {item}" for item in report.get("limitations") or []]
    unavailable = report.get("unavailable_cases") or []
    if unavailable:
        lines += ["", "## 不可读案例", ""]
        lines += [f"- {row['case_id']} {row['task_id']}：{row['reason']}"
                  for row in unavailable]
    lines.append("")
    return "\n".join(lines)


def render_text(report: dict) -> str:
    lines = [f"Copilot 能力评测（{report['metrics_version']}）："
             f"{len(report['cases'])} 个冻结案例"]
    for row in report["metrics"]:
        value = row["value"]
        shown = "—" if value is None else (
            f"{value:.3f}" if isinstance(value, float) else str(value))
        lines.append(f"- {row['label']}: {shown}"
                     f"{(' ' + row['unit']) if row['unit'] else ''}"
                     f" [{row['basis']}]")
    baseline = report.get("baseline") or {}
    if baseline.get("available") and not baseline.get("comparable"):
        lines.append("基线不可比：案例集或指标版本不同，未做数值比较。")
    lines.extend(f"限制：{item}" for item in report.get("limitations") or [])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Copilot 真实能力评测（只读、可重复）")
    parser.add_argument("--workspace", default=os.getcwd(),
                        help="工作区根（默认当前目录），案例路径相对它解析")
    parser.add_argument("--tasks-root", action="append", default=[],
                        help="额外任务台账根，可重复")
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST)
    parser.add_argument("--baseline", default=DEFAULT_BASELINE)
    parser.add_argument("--select", action="store_true",
                        help="按确定性规则重建冻结案例清单")
    parser.add_argument("--max-cases", type=int, default=MAX_CASES_DEFAULT)
    parser.add_argument("--include-open", action="store_true",
                        help="选择时纳入未收口任务（默认排除，避免清单随工作漂移）")
    parser.add_argument("--exclude-task", default="")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--baseline-v2", default=DEFAULT_BASELINE_V2,
                        help="逐文件基线路径（默认 docs/capability-eval/baseline-v2.json）")
    parser.add_argument("--write-baseline-v2", action="store_true",
                        help="生成逐文件基线（不改写 v1 baseline.json）")
    parser.add_argument("--verify-baseline-v2", action="store_true",
                        help="按逐文件基线核对 current；有 added/modified/missing 时退出码 3")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--markdown", default="",
                        help="把 Markdown 结果写到指定路径")
    parser.add_argument("--stamp", action="store_true",
                        help="在清单/基线/结果里写入生成时间（默认确定性输出）")
    args = parser.parse_args(argv)
    try:
        workspace = os.path.abspath(os.path.expanduser(args.workspace))
        if args.select:
            catalog = _task_catalog([workspace], args.tasks_root)
            if not catalog:
                raise ValueError("没有找到可读任务台账。")
            cases = select_cases(catalog, workspace,
                                 max_cases=max(1, args.max_cases),
                                 include_open=args.include_open,
                                 exclude_task=args.exclude_task)
            if not cases:
                raise ValueError("按当前规则没有选中任何案例。")
            write_manifest(args.manifest, cases, workspace=workspace,
                           stamp=args.stamp)
            print(f"已写入冻结清单：{os.path.abspath(args.manifest)}"
                  f"（{len(cases)} 例）")
            return 0
        report = build_report(
            manifest_path=args.manifest, workspace=workspace,
            tasks_roots=args.tasks_root, baseline_path=args.baseline,
            write_baseline=args.write_baseline, stamp=args.stamp)
        if args.write_baseline_v2:
            payload = build_baseline_v2(
                manifest_path=args.manifest, workspace=workspace,
                stamp=args.stamp)
            target = write_baseline_v2(args.baseline_v2, payload)
            files = sum(len(case["files"]) for case in payload["cases"])
            print(f"已写入逐文件基线：{target}"
                  f"（{len(payload['cases'])} 例 / {files} 个文件；"
                  f"git {payload['git'].get('commit') or 'unavailable'}）")
            baseline = payload if args.verify_baseline_v2 else None
        else:
            baseline = None
        if args.verify_baseline_v2:
            baseline_path = (target if args.write_baseline_v2
                             else os.path.abspath(os.path.expanduser(
                                 args.baseline_v2)))
            baseline = baseline or ER._read_json(baseline_path)
            if not baseline:
                raise ValueError(f"逐文件基线不可读：{baseline_path}")
            result = verify_baseline_v2(
                baseline, manifest_path=args.manifest, workspace=workspace)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2,
                                 sort_keys=True))
            else:
                counts = result["counts"]
                print("逐文件基线核对：" + ("PASS" if result["ok"] else "FAIL"))
                print("  " + " / ".join(f"{key}={value}"
                                        for key, value in counts.items()))
                git = result["git"]
                print(f"  git 基线 {git['baseline'].get('commit') or '-'}"
                      f"（tree {git['baseline'].get('tree') or '-'}）"
                      f"；当前 {git['current'].get('commit') or '-'}"
                      f"；漂移={'yes' if git['drift'] else 'no'}")
                for row in result["diffs"]:
                    print(f"  - [{row['class']}] {row['case_id']} "
                          f"{row['path']} ({row['role']}"
                          f"{'; 工作区外' if row.get('scope') == 'external' else ''})")
                external = result.get("external") or {}
                if external.get("missing"):
                    print(f"  工作区外文件缺失 {external['missing']} 项"
                          "（如实列出，不计入 corpus 身份失败）：")
                    for row in external.get("rows") or []:
                        print(f"  - [missing/external] {row['case_id']} "
                              f"{row['path']} ({row['role']})")
                if result["diffs_truncated"]:
                    print(f"  …共 {result['total_diffs']} 条差异，仅显示前 "
                          f"{MAX_DIFF_ROWS} 条")
                if result.get("missing_cases"):
                    print("  缺失案例：" + ", ".join(result["missing_cases"]))
            report["baseline_v2"] = result
            if not result["ok"]:
                return 3
        if args.markdown:
            target = os.path.abspath(os.path.expanduser(args.markdown))
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(render_markdown(report))
            print(f"已写入评测报告：{target}")
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2,
                             sort_keys=True))
        elif not args.markdown:
            print(render_text(report))
        return 0
    except (ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI 兜底，保留真实原因
        print(f"内部错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
