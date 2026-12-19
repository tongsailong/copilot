#!/usr/bin/env python3
"""task_metrics.py — 任务级效率归因（只读；不写状态、不调用模型、不是门禁）。

`scripts/efficiency_report.py` 给的是"台账/注入面/宿主库"的各自聚合；本工具补的是
**任务级归因**：把 `.copilot-tasks/<task>/state.json` 与 `session.json` 的会话绑定，
联到宿主库的 `model_usage` / `tool_usage` / `turn_usage`，得到每个任务的

    墙钟时长 · 模型秒数 · 工具秒数 · 请求数 · 工具调用数 · 失败工具调用 · 上下文规模

从而把两类改善分开（这是本工具存在的核心理由）：

- **命令级改善**（command-level）：单条命令变快，例如测试套件从 120 s 降到 30 s。
  它的上限是"该命令在任务里占用的时间"，不会变成更多收益。
- **任务级改善**（task-level）：任务墙钟变短。命令级改善只有在**被真实执行路径采用**
  时才转化为任务级收益；否则只是"能更快，但没跑"。

因此每个数字都带口径标签：`measured`（台账/库的直接计数或派生）、`proxy`（间接代理，
不能单独证明结论）、`unavailable`（缺来源，不猜）。`--scan-commands` 会额外读取任务绑定
会话的 Bash 命令文本（只读 `part.data`），用于统计全量测试运行次数、`--help/--version`
与重复命令；不开启时这些指标标记 `unavailable`。

用法：

    python3 -B tools/task_metrics.py --workspace . --days 30
    python3 -B tools/task_metrics.py --host-db ~/.zcode/cli/db/db.sqlite --days 7 --json
    python3 -B tools/task_metrics.py --scan-commands --suite-seconds 150.2 \
        --parallel-seconds 28.0 --jobs 16

退出码：0 = 已输出（允许部分指标 unavailable）；2 = 参数/路径错误；1 = 内部错误。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import platform
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone

SCHEMA = "copilot-task-metrics/v1"
DEFAULT_HOST_DB = "~/.zcode/cli/db/db.sqlite"
FULL_SUITE = "unittest discover -s tests -p 'test_*.py'"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _iso_ms(value: str | None) -> int | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def _metric(value, kind: str = "measured", note: str = "") -> dict:
    return {"value": value, "kind": kind, "note": note}


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def _p90(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))], 2)


def _count_criteria(state: dict) -> int:
    criteria = state.get("criteria")
    if isinstance(criteria, list):
        return len(criteria)
    if isinstance(criteria, dict):
        return len(criteria)
    return 0


def _count_work_items(state: dict) -> int:
    items = state.get("work_items")
    if isinstance(items, list):
        return len(items)
    if isinstance(items, dict):
        return len(items)
    return 0


def load_tasks(workspace: str) -> list[dict]:
    """读取任务台账（本地文件；缺失/损坏跳过并记录数量）。"""
    tasks, broken = [], 0
    for path in sorted(glob.glob(os.path.join(workspace, ".copilot-tasks", "*", "state.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            broken += 1
            continue
        created = _iso_ms(state.get("created"))
        closure = state.get("closure") or {}
        closed = _iso_ms(closure.get("closed_at") or closure.get("at"))
        sessions = []
        sess_path = os.path.join(os.path.dirname(path), "session.json")
        if os.path.exists(sess_path):
            try:
                with open(sess_path, encoding="utf-8") as fh:
                    payload = json.load(fh)
                sessions = [item.get("session_id") for item in payload.get("sessions") or []
                            if item.get("session_id")]
            except (OSError, ValueError):
                sessions = []
        contract = state.get("contract") or {}
        criteria = contract.get("criteria") or []
        actions = [item for item in state.get("actions") or []
                   if isinstance(item, dict)]
        tasks.append({
            "task_id": state.get("task_id") or os.path.basename(os.path.dirname(path)),
            "kind": state.get("task_kind"),
            "risk": state.get("risk"),
            "phase": (state.get("state") or state.get("phase") or ""),
            "created_ms": created,
            "closed_ms": closed,
            "sessions": sessions,
            "criteria": _count_criteria(state),
            "work_items": _count_work_items(state),
            "history": len(state.get("history") or []),
            "evidence": len(state.get("evidence") or []),
            "cognition_calls": len(state.get("cognition_calls") or state.get("sol_calls") or []),
            "blocks": len(state.get("blocks") or []),
            # 质量与返工口径（台账直接计数）：最终测试要求、收口结论、条件达成、
            # 重规划/重跑/失败工作项、计划与报告次数。它们回答“交付质量是否保持”，
            # 不能只看速度。
            "test_policy_required": bool((contract.get("test_policy") or {})
                                         .get("required")),
            "closure_verdict": str(closure.get("verdict") or ""),
            "closed": bool(closure.get("closed")),
            "criteria_total": len(criteria),
            "criteria_met": sum(1 for item in criteria
                                if str(item.get("status") or "") == "met"),
            "plans": len(state.get("plans") or []),
            "reports": len(state.get("reports") or []),
            "reruns": sum(len(item.get("rerun_history") or []) for item in actions),
            "replans": sum(1 for item in actions
                           if str(item.get("id") or "").startswith("AUTO-REPLAN")),
            "failed_items": sum(1 for item in actions
                                if str(item.get("status") or "") == "failed"),
        })
    return tasks, broken


def open_db(path: str) -> sqlite3.Connection | None:
    resolved = os.path.abspath(os.path.expanduser(path)) if path else ""
    if not resolved or not os.path.exists(resolved):
        return None
    try:
        conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("select count(*) from sqlite_master where type='table' and name=?",
                       (name,)).fetchone()
    return bool(row and row[0])


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """宿主库跨版本容忍：缺列时跳过依赖它的派生统计，不让整行归因归零。"""
    try:
        return {str(row[1]) for row in conn.execute(f"pragma table_info({table})")}
    except sqlite3.Error:
        return set()


def host_rows(conn: sqlite3.Connection | None, task: dict, now_ms: int) -> dict:
    """一个任务窗口内、绑定会话上的宿主库聚合（只读数字列）。"""
    empty = {"model": None, "tool": None, "turns": None,
             "models": [], "tool_types": [], "versions": []}
    if conn is None or not task["sessions"] or task["created_ms"] is None:
        return empty
    low = task["created_ms"]
    high = task["closed_ms"] or now_ms
    ids = task["sessions"]
    marks = ",".join("?" * len(ids))
    args = [low, high] + ids
    try:
        if _has_table(conn, "model_usage"):
            empty["model"] = dict(conn.execute(
                f"""select count(*) n, coalesce(sum(duration_ms),0) ms,
                           coalesce(sum(input_tokens),0) inp,
                           coalesce(sum(cache_read_input_tokens),0) cache,
                           coalesce(sum(output_tokens),0) outp,
                           coalesce(sum(tool_call_count),0) tools,
                           sum(case when query_source='compact' then 1 else 0 end) comp
                    from model_usage where started_at>=? and started_at<=?
                      and session_id in ({marks})""", args).fetchone())
            # 真实模型与 Provider：任务级对照必须能证明两侧跑的是同一个模型。
            cols = _columns(conn, "model_usage")
            if {"model_id", "provider_id"} <= cols:
                empty["models"] = [dict(row) for row in conn.execute(
                    f"""select model_id model, provider_id provider, count(*) n,
                               coalesce(sum(input_tokens),0) input_tokens,
                               coalesce(sum(output_tokens),0) output_tokens,
                               coalesce(sum(cache_read_input_tokens),0) cache_read
                        from model_usage where started_at>=? and started_at<=?
                          and session_id in ({marks})
                        group by model_id, provider_id order by n desc""", args)]
        if _has_table(conn, "tool_usage"):
            empty["tool"] = dict(conn.execute(
                f"""select count(*) n, coalesce(sum(duration_ms),0) ms,
                           sum(case when status!='completed' then 1 else 0 end) failed,
                           sum(case when tool_name='Bash' then 1 else 0 end) bash,
                           coalesce(sum(case when tool_name='Bash' then duration_ms else 0 end),0) bash_ms,
                           coalesce(sum(output_bytes),0) outb
                    from tool_usage where started_at>=? and started_at<=?
                      and session_id in ({marks})""", args).fetchone())
            # 工具类型分布：只看总数会把“Bash 少而编辑多”与“Bash 多”混为一谈。
            empty["tool_types"] = [dict(row) for row in conn.execute(
                f"""select tool_name tool, count(*) n,
                           coalesce(sum(duration_ms),0) ms,
                           sum(case when status!='completed' then 1 else 0 end) failed
                    from tool_usage where started_at>=? and started_at<=?
                      and session_id in ({marks})
                    group by tool_name order by n desc""", args)]
        if _has_table(conn, "turn_usage"):
            empty["turns"] = dict(conn.execute(
                f"""select count(*) n, coalesce(sum(duration_ms),0) ms,
                           coalesce(sum(model_request_count),0) reqs,
                           coalesce(sum(tool_call_count),0) tools
                    from turn_usage where started_at>=? and started_at<=?
                      and session_id in ({marks})""", args).fetchone())
        if _has_table(conn, "session") and "version" in _columns(conn, "session"):
            # 每个任务自己跑在哪个 CLI 版本上：跨版本对照必须逐任务可证。
            empty["versions"] = [dict(row) for row in conn.execute(
                f"""select version, count(*) n from session
                    where id in ({marks}) group by version order by n desc""",
                ids)]
    except sqlite3.Error:
        return {"model": None, "tool": None, "turns": None,
                "models": [], "tool_types": [], "versions": []}
    return empty


def enrich(task: dict, conn: sqlite3.Connection | None, now_ms: int) -> dict:
    host = host_rows(conn, task, now_ms)
    model, tool, turns = host["model"], host["tool"], host["turns"]
    wall_min = None
    if task["created_ms"] is not None:
        end = task["closed_ms"] or now_ms
        wall_min = round(max(0, end - task["created_ms"]) / 60000.0, 1)
    row = dict(task)
    row.update({
        "wall_min": wall_min,
        "sessions": len(task["sessions"]),
        "requests": model["n"] if model else None,
        "model_h": round((model or {}).get("ms", 0) / 3.6e6, 2) if model else None,
        "input_m": round((model or {}).get("inp", 0) / 1e6, 1) if model else None,
        "cache_pct": (round(100.0 * model.get("cache", 0) / max(model.get("inp", 0), 1), 1)
                      if model else None),
        "output_k": round((model or {}).get("outp", 0) / 1e3, 1) if model else None,
        "compactions": (model or {}).get("comp", 0) if model else None,
        "tools": tool["n"] if tool else None,
        "tool_h": round((tool or {}).get("ms", 0) / 3.6e6, 2) if tool else None,
        "tool_failed": tool["failed"] if tool else None,
        "bash": tool["bash"] if tool else None,
        "tool_out_mb": round((tool or {}).get("outb", 0) / 1e6, 1) if tool else None,
        "bash_h": round((tool or {}).get("bash_ms", 0) / 3.6e6, 2) if tool else None,
        "turns": turns["n"] if turns else None,
        "models": host.get("models") or [],
        "providers": sorted({str(item.get("provider") or "")
                             for item in host.get("models") or []}),
        "zcode_versions": [str(item.get("version") or "")
                           for item in host.get("versions") or []],
        "tool_types": (host.get("tool_types") or [])[:8],
    })
    if row["requests"] and row["model_h"] is not None:
        row["model_s_per_req"] = round(row["model_h"] * 3600 / row["requests"], 2)
    if row["tools"] and row["requests"]:
        row["tools_per_req"] = round(row["tools"] / row["requests"], 2)
    if row["tools"] and row["tool_h"] and row["requests"]:
        row["model_s_per_tool"] = round(row["model_h"] * 3600 / row["tools"], 2)
    if row["wall_min"] and row["model_h"] is not None and row["tool_h"] is not None:
        active_h = row["model_h"] + row["tool_h"]
        row["active_min"] = round(active_h * 60, 1)
        row["active_share"] = (round(100.0 * active_h * 60 / max(row["wall_min"], 0.1), 1))
        row["tool_share_of_active"] = round(100.0 * row["tool_h"] / max(active_h, 1e-9), 1)
        # 等待时间（proxy）：墙钟减去模型+工具活动时间。并发会话/子代理会让活动
        # 时间重叠，因此只能作为“非活动占比”的近似，不能当关键路径。
        row["idle_min"] = round(max(0.0, row["wall_min"] - active_h * 60), 1)
    row["quality"] = {
        "closed": bool(task.get("closed")),
        "verdict": task.get("closure_verdict") or "",
        "criteria_met": task.get("criteria_met"),
        "criteria_total": task.get("criteria_total"),
        "test_policy_required": task.get("test_policy_required"),
        "plans": task.get("plans"),
        "reports": task.get("reports"),
        "reruns": task.get("reruns"),
        "replans": task.get("replans"),
        "failed_items": task.get("failed_items"),
    }
    return row


FIRST_VERB_SKIP = {"cd", "export", "set", "true", "false", "pwd", "echo", "printf",
                   "source", ".", "test", "[", "fi", "done", "then", "do", "else",
                   "if", "for", "while", "until", "time", "ulimit", "umask", "trap",
                   "local", "shift", "read", "unset", "wait", ":", "elif", "}"}
FIRST_VERB_WRAP = {"timeout", "nice", "nohup", "env", "command", "exec", "sudo",
                   "bash", "sh", "xargs", "taskset", "stdbuf"}

# 执行级识别（旧口径只看子串，见 _suite_executions 的说明）
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
SEG_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\n|\|)\s*")
SUITE_RE = re.compile(r"-m\s+unittest\s+discover\s+-s\s+(tests|legacy/tests)\b")
TESTPY_RE = re.compile(r"-p\s+['\"]test_\*\.py['\"]")
PY_RE = re.compile(r"^(?:\S*/)?python3?(?:\.\d+)?$")
LOOP_RE = re.compile(r"^for\s+\w+\s+in\s+(.+)$")
_WRAP_TIMEOUT = re.compile(r"^timeout\s+\d+[smh]?\s+")
_WRAP_TIME = re.compile(
    r"^(?:\S*/)?time(?:\s+-(?:f|o|a|v|p)\s+(?:\"[^\"]*\"|'[^']*'|\S+))*\s+")
_WRAP_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
_WRAP_LEAD = re.compile(r"^(?:nice|\{|\}|\(|if|then|do|else|elif|fi|env|command|exec)\b\s*")


def _strip_heredoc(command: str) -> str:
    """去掉 heredoc 正文：`cat > intent.md <<'EOF' … EOF` 里的内容不是命令。"""
    out, lines, i = [], command.splitlines(), 0
    while i < len(lines):
        out.append(lines[i])
        match = HEREDOC_RE.search(lines[i])
        i += 1
        if not match:
            continue
        delim = match.group(2)
        while i < len(lines) and lines[i].strip() != delim:
            i += 1
        if i < len(lines):
            i += 1
    return "\n".join(out)


def _strip_wrappers(segment: str) -> str:
    """剥掉 timeout/time/env 赋值/if-do 等包装，让第一个 token 是真正被执行的程序。"""
    seg = segment
    for _ in range(8):
        prev = seg
        seg = seg.strip()
        for rx in (_WRAP_TIMEOUT, _WRAP_TIME, _WRAP_ASSIGN, _WRAP_LEAD):
            seg = rx.sub("", seg, count=1)
        if seg == prev:
            break
    return seg


def _unittest_argv(tail: str) -> str:
    """解释器参数里只有 `-m unittest …` 算执行；脚本名、`-c "…"`、`-m pytest` 都不算。

    这条判断挡住最常见的一类假阳性：`evidence --add --note "-m unittest …"`——
    套件文本只是 note 参数，真正执行的是 dispatch 脚本。
    """
    tokens = tail.split()
    i = 0
    while i < len(tokens) and tokens[i].startswith("-") and tokens[i] != "-m":
        i += 2 if tokens[i] in ("-W", "-X", "-Q") and i + 1 < len(tokens) else 1
    return " ".join(tokens[i:]) if i < len(tokens) and tokens[i] == "-m" else ""


def _suite_executions(command: str) -> dict:
    """按命令段判断是否**真的执行**了套件，返回各口径的执行次数。

    旧口径用子串匹配数调用，会把"写了这条命令"的调用算成一次运行：写入 intent 的
    heredoc、`evidence --add --note` 里引用的命令、grep 参数、统计脚本自身。实测
    30 天里这类"只提及"约占 6%，却直接进了收益投影的分母。执行级口径另外把三件事
    单独记账，否则分子分母都不对：

    - `for i in 1 2 3; do …; done` 要按迭代次数展开（一次调用可能跑 3 遍）；
    - `evidence --capture-cmd "<套件>"` 由 dispatch 真跑，算执行；它同时属于收口证据，
      按采用边界不可用并行命令替代，单独记 `capture`；
    - `-s legacy/tests` 是另一套件，不并入主套件次数。
    """
    clean = _strip_heredoc(command)
    runs = {"suite": 0, "capture": 0, "legacy": 0}
    loops: list[int] = []
    for raw in SEG_SPLIT_RE.split(clean):
        seg = raw.strip()
        if not seg:
            continue
        loop = LOOP_RE.match(seg)
        if loop:
            items = [x for x in loop.group(1).split() if x not in ("do", "done")]
            loops.append(max(1, len(items)))
            continue
        if seg == "done":
            if loops:
                loops.pop()
            continue
        mult = 1
        for n in loops:
            mult *= n
        if "--capture-cmd" in seg:
            if SUITE_RE.search(seg) and TESTPY_RE.search(seg):
                runs["legacy" if "legacy/tests" in seg else "capture"] += mult
            continue
        tokens = _strip_wrappers(seg).split()
        if not tokens or not PY_RE.match(tokens[0].strip("\"'()")):
            continue
        argv = _unittest_argv(" ".join(tokens[1:]))
        found = SUITE_RE.search(argv) if argv else None
        if found and TESTPY_RE.search(argv):
            runs["legacy" if found.group(1) == "legacy/tests" else "suite"] += mult
    return runs


def _split_segments(command: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"\s*(?:&&|\|\||;|\n)\s*", command) if seg.strip()]


def _first_verb(command: str) -> str:
    for segment in _split_segments(command):
        tokens = segment.split()
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=\S*$", tokens[0]):
            tokens = tokens[1:]
        if not tokens:
            continue
        base = os.path.basename(tokens[0])
        if base == "cd":
            continue
        if base in FIRST_VERB_WRAP:
            idx = 1
            while idx < len(tokens) and (tokens[idx].startswith("-")
                                         or re.match(r"^\d+[smhd]?$", tokens[idx])):
                idx += 1
            if idx < len(tokens):
                return os.path.basename(tokens[idx])
            continue
        if base in FIRST_VERB_SKIP:
            continue
        return base
    return "(none)"


def scan_commands(conn: sqlite3.Connection | None, tasks: list[dict], low_ms: int) -> dict | None:
    """一次性读取窗口内 Bash 命令文本，按会话映射到任务（只读 part.data）。"""
    if conn is None or not _has_table(conn, "part"):
        return None
    session_to_task = {}
    for task in tasks:
        for sid in task["sessions"]:
            session_to_task.setdefault(sid, task["task_id"])
    if not session_to_task:
        return {}
    stats: dict[str, dict] = {}
    ids = list(session_to_task)
    marks = ",".join("?" * len(ids))
    query = (f"""select p.session_id, p.data from part p
                 where p.time_created>=? and p.session_id in ({marks})
                   and json_extract(p.data,'$.type')='tool'
                   and json_extract(p.data,'$.tool')='Bash'""")
    cursor = conn.execute(query, [low_ms] + ids)
    commands: dict[str, list[str]] = {}
    while True:
        batch = cursor.fetchmany(2000)
        if not batch:
            break
        for session_id, data in batch:
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            command = ((payload.get("state") or {}).get("input") or {}).get("command") or ""
            command = command.strip()
            if not command:
                continue
            task_id = session_to_task.get(session_id)
            if not task_id:
                continue
            row = stats.setdefault(task_id, {"bash": 0, "full_suite_runs": 0,
                                             "full_suite_calls": 0, "capture_runs": 0,
                                             "legacy_runs": 0, "full_suite_mentions": 0,
                                             "scoped_suite_runs": 0, "help": 0,
                                             "version": 0, "segments": 0, "roots": {}})
            row["bash"] += 1
            row["segments"] += len(_split_segments(command))
            runs = _suite_executions(command)
            executed = runs["suite"] + runs["capture"] + runs["legacy"]
            row["full_suite_runs"] += runs["suite"] + runs["capture"]
            row["capture_runs"] += runs["capture"]
            row["legacy_runs"] += runs["legacy"]
            if runs["suite"] + runs["capture"]:
                row["full_suite_calls"] += 1
            elif FULL_SUITE in command and not executed:
                row["full_suite_mentions"] += 1
            if not executed and "unittest" in command and "discover" in command:
                row["scoped_suite_runs"] += 1
            if "--help" in command:
                row["help"] += 1
            if "--version" in command:
                row["version"] += 1
            verb = _first_verb(command)
            row["roots"][verb] = row["roots"].get(verb, 0) + 1
            commands.setdefault(task_id, []).append(command)
    for task_id, items in commands.items():
        seen: dict[str, int] = {}
        for item in items:
            seen[item] = seen.get(item, 0) + 1
        stats[task_id]["duplicate_extra"] = sum(v - 1 for v in seen.values() if v > 1)
    return stats


def environment_versions(conn: sqlite3.Connection | None,
                         tasks: list[dict]) -> dict:
    """运行环境：ZCode CLI 版本（按绑定会话）与 Python/平台。

    版本来自宿主 `session.version`，不是模型自报；缺失时如实留空。
    """
    info = {"python": sys.version.split()[0], "platform": platform.platform(),
            "zcode_versions": []}
    if conn is None or not tasks or not _has_table(conn, "session"):
        return info
    ids = sorted({sid for task in tasks for sid in task["sessions"]})
    if not ids:
        return info
    marks = ",".join("?" * len(ids))
    try:
        info["zcode_versions"] = [
            {"version": str(row["version"] or ""), "sessions": row["n"]}
            for row in conn.execute(
                f"select version, count(*) n from session where id in ({marks}) "
                "group by version order by n desc", ids)]
    except sqlite3.Error:
        pass
    return info


def build_report(workspace: str, host_db: str, days: int, scan: bool,
                 suite_seconds: float | None, jobs: int,
                 parallel_seconds: float | None = None) -> dict:
    now_ms = _now_ms()
    cutoff = now_ms - days * 86400 * 1000
    tasks, broken = load_tasks(workspace)
    in_window = [t for t in tasks if t["created_ms"] and t["created_ms"] >= cutoff]
    conn = open_db(host_db)
    rows = [enrich(task, conn, now_ms) for task in in_window]
    if scan and conn is not None:
        command_stats = scan_commands(conn, in_window, cutoff) or {}
        for row in rows:
            stats = command_stats.get(row["task_id"])
            if not stats:
                continue
            row["scan"] = {k: v for k, v in stats.items() if k != "roots"}
            row["scan"]["top_roots"] = sorted(stats["roots"].items(),
                                             key=lambda kv: -kv[1])[:5]
    environment = environment_versions(conn, in_window)
    if conn is not None:
        conn.close()

    measured = [r for r in rows if r["requests"] is not None]
    totals = {
        "tasks": len(rows),
        "bound_sessions": sum(1 for r in rows if r["sessions"]),
        "requests": sum(r["requests"] or 0 for r in measured),
        "model_h": round(sum(r["model_h"] or 0 for r in measured), 2),
        "tool_h": round(sum(r["tool_h"] or 0 for r in measured), 2),
        "bash_h": round(sum(r["bash_h"] or 0 for r in measured), 2),
        "tool_calls": sum(r["tools"] or 0 for r in measured),
        "tool_failed": sum(r["tool_failed"] or 0 for r in measured),
        "compactions": sum(r["compactions"] or 0 for r in measured),
        "input_m": round(sum(r["input_m"] or 0 for r in measured), 1),
    }
    totals["model_share_of_active"] = (
        round(100.0 * totals["model_h"] / max(totals["model_h"] + totals["tool_h"], 1e-9), 1))
    totals["tools_per_req"] = round(totals["tool_calls"] / max(totals["requests"], 1), 2)
    totals["median_requests"] = _median([r["requests"] for r in measured])
    totals["p90_requests"] = _p90([r["requests"] for r in measured])
    if scan:
        totals["full_suite_runs"] = sum((r.get("scan") or {}).get("full_suite_runs", 0)
                                        for r in rows)
        totals["full_suite_calls"] = sum((r.get("scan") or {}).get("full_suite_calls", 0)
                                         for r in rows)
        totals["capture_runs"] = sum((r.get("scan") or {}).get("capture_runs", 0)
                                     for r in rows)
        totals["legacy_runs"] = sum((r.get("scan") or {}).get("legacy_runs", 0)
                                    for r in rows)
        totals["full_suite_mentions"] = sum(
            (r.get("scan") or {}).get("full_suite_mentions", 0) for r in rows)
        totals["scoped_suite_runs"] = sum((r.get("scan") or {}).get("scoped_suite_runs", 0)
                                          for r in rows)
        totals["duplicate_extra_calls"] = sum((r.get("scan") or {}).get("duplicate_extra", 0)
                                              for r in rows)

    projection = {"kind": "projection", "note": "命令级节省只有在被真实执行路径采用时才成为任务级收益"}
    if scan and totals.get("full_suite_runs") and suite_seconds and parallel_seconds:
        runs = totals["full_suite_runs"]
        capture = totals.get("capture_runs", 0)
        # 收口证据用规范串行命令采集（_command_covers 只认规范命令），这部分不可用
        # 并行替代，因此只对"可替代的运行"计算节省上界。
        replaceable = max(runs - capture, 0)
        actual_h = round(runs * suite_seconds / 3600, 2)
        best_case_h = round((replaceable * parallel_seconds + capture * suite_seconds) / 3600, 2)
        projection.update({
            "suite_seconds": suite_seconds,
            "parallel_seconds": parallel_seconds,
            "speedup": round(suite_seconds / parallel_seconds, 2),
            "full_suite_runs": runs,
            "capture_runs": capture,
            "replaceable_runs": replaceable,
            "estimated_test_wall_h": actual_h,
            "parallel_wall_h": best_case_h,
            "upper_bound_saved_h": round(
                replaceable * (suite_seconds - parallel_seconds) / 3600, 2),
            "adopted_saved_h": 0.0,
            "caveats": ["按每次全量运行都接近实测套件时长估算，是上界",
                        "并行耗时用实测值（--parallel-seconds），不按分片数线性推算",
                        "收口证据（--capture-cmd）保持串行，不计入可替代次数",
                        "未采用该命令时任务级收益为 0"],
        })
    elif scan and totals.get("full_suite_runs") and suite_seconds:
        # 没有实测并行耗时时不推算：按分片数线性相除（suite/jobs）会把 16 分片当成
        # 16 倍加速，而实测只有 5.3–5.8 倍，会系统性高估节省。
        projection.update({"status": "unavailable",
                           "reason": "parallel_seconds_required",
                           "full_suite_runs": totals["full_suite_runs"],
                           "suite_seconds": suite_seconds,
                           "note": "需要 --parallel-seconds（实测并行墙钟）才能估算；"
                                   "不按分片数线性推算加速比"})
    else:
        projection.update({"status": "unavailable",
                           "note": "需要 --scan-commands 与 --suite-seconds 才能估算"})

    limitations = [
        "任务时间窗取台账 created→closed；多会话重叠时墙钟不能相加",
        "模型/工具秒数是窗口内绑定会话的宿主库聚合，不等于任务关键路径",
        "active_share 可能 >100%：并发会话与子代理会让模型/工具时间重叠",
        "未绑定会话的任务只出现在台账行，不计入宿主聚合",
        "命令级改善（单命令变快）与任务级改善（任务墙钟变短）必须分开陈述",
    ]
    if broken:
        limitations.append(f"有 {broken} 个 state.json 无法解析，已跳过")
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_days": days,
        "workspace": os.path.abspath(workspace),
        "sources": {
            "task_ledger": os.path.join(os.path.abspath(workspace), ".copilot-tasks"),
            "host_db": os.path.abspath(os.path.expanduser(host_db)) if host_db else "",
        },
        "environment": environment,
        "coverage": {"tasks": len(tasks), "in_window": len(rows),
                     "bound_sessions": totals["bound_sessions"], "broken": broken},
        "totals": totals,
        "projection": projection,
        "tasks": sorted(rows, key=lambda r: -(r["model_h"] or 0)),
        "limitations": limitations,
    }


def render(report: dict, limit: int) -> str:
    totals = report["totals"]
    lines = [
        f"任务级效率归因（{report['window_days']} 天）· {report['workspace']}",
        f"台账 {report['coverage']['tasks']} 个 · 窗口内 {report['coverage']['in_window']} 个 · "
        f"绑定会话任务 {totals['bound_sessions']} 个",
        f"请求 {totals['requests']} · 模型 {totals['model_h']} h · 工具 {totals['tool_h']} h · "
        f"工具调用 {totals['tool_calls']}（失败 {totals['tool_failed']}）· "
        f"压缩 {totals['compactions']} 次",
        f"模型占活动时间 {totals['model_share_of_active']}% · 每请求 {totals['tools_per_req']} 次工具 · "
        f"每任务请求中位 {totals['median_requests']} / p90 {totals['p90_requests']}",
    ]
    if "full_suite_runs" in totals:
        lines.append(
            f"全量测试执行 {totals['full_suite_runs']} 次（其中收口证据 {totals.get('capture_runs', 0)} 次）"
            f" · 只提及未执行 {totals.get('full_suite_mentions', 0)} 次 · "
            f"legacy {totals.get('legacy_runs', 0)} 次 · 定向 {totals['scoped_suite_runs']} 次 · "
            f"重复整命令多出 {totals['duplicate_extra_calls']} 次")
    projection = report["projection"]
    if projection.get("status") == "unavailable":
        detail = projection.get("note") or projection.get("reason") or ""
        lines.append(f"命令级→任务级投影：unavailable（{detail}）")
    else:
        lines.append(
            f"命令级→任务级投影（上界）：测试墙钟约 {projection['estimated_test_wall_h']} h，"
            f"实测并行（{projection['parallel_seconds']} s/次，{projection['speedup']}×）"
            f"最好约 {projection['parallel_wall_h']} h，最多回收 "
            f"{projection['upper_bound_saved_h']} h（可替代 {projection['replaceable_runs']} 次，"
            f"实际采用 {projection['adopted_saved_h']} h）")
    head = f"{'task':40s}{'wall_min':>9s}{'reqs':>7s}{'model_h':>9s}{'tool_h':>8s}{'tools':>8s}{'fail':>6s}{'tool%':>8s}"
    lines += ["", head, "-" * len(head)]
    for row in report["tasks"][:limit]:
        lines.append(
            f"{str(row['task_id'])[:39]:40s}{row['wall_min'] if row['wall_min'] is not None else '-':>9}"
            f"{row['requests'] if row['requests'] is not None else '-':>7}"
            f"{row['model_h'] if row['model_h'] is not None else '-':>9}"
            f"{row['tool_h'] if row['tool_h'] is not None else '-':>8}"
            f"{row['tools'] if row['tools'] is not None else '-':>8}"
            f"{row['tool_failed'] if row['tool_failed'] is not None else '-':>6}"
            f"{row.get('tool_share_of_active', '-'):>8}")
    lines += ["", "limitations:"]
    lines += [f"  - {item}" for item in report["limitations"]]
    return "\n".join(lines)


# ── O11：Copilot 调用分层统计与 CPA 对账（只读；不改变调用行为） ───────────
CALL_SCHEMA = "copilot-call-usage/v1"
CALL_VERDICTS = ("partial", "pass", "blocked")
CALL_NONFORMAL_SCOPES = ("validation", "test", "nonformal", "non_task")


def _canonical_digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _parse_iso_utc(value: str | None) -> datetime | None:
    """解析 ISO 时间并归一到 UTC；CPA 纳秒小数按微秒截断，不丢时区。"""
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        text += "T00:00:00+00:00"
    text = text.replace("Z", "+00:00")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _in_window(moment: datetime | None, since: datetime | None,
               until: datetime | None) -> bool:
    if moment is None:
        return True
    if since is not None and moment < since:
        return False
    if until is not None and moment >= until:
        return False
    return True


def _is_call_record(obj: object) -> bool:
    if not isinstance(obj, dict):
        return False
    mode = str(obj.get("mode") or "").upper()
    if mode not in ("CONSULT", "REVIEW"):
        return False
    schema = str(obj.get("schema") or "")
    if "journal" in schema.lower():
        return False
    if not ("ok" in obj or "reply_text" in obj or "verdict" in obj):
        return False
    return (schema.startswith("copilot-sol") or "request_key" in obj
            or "attempts" in obj)


def _load_call_records(dirs: list[str], record_class: str,
                       since: datetime | None,
                       until: datetime | None) -> tuple[list[dict], dict]:
    """读取调用记录并按逻辑调用去重（同一 request_key 的副本只计一次）。"""
    entries: list[dict] = []
    broken = 0
    files = 0
    undated = 0
    for raw_dir in dirs:
        root = os.path.abspath(os.path.expanduser(str(raw_dir)))
        if not os.path.isdir(root):
            continue
        for path in sorted(glob.glob(os.path.join(root, "**", "*.json"),
                                     recursive=True)):
            try:
                with open(path, encoding="utf-8") as fh:
                    obj = json.load(fh)
            except (OSError, ValueError):
                broken += 1
                continue
            if not _is_call_record(obj):
                continue
            stamp = None
            for key in ("completed_at", "failed_at", "created_at", "timestamp"):
                stamp = _parse_iso_utc(obj.get(key))
                if stamp is not None:
                    break
            if stamp is None:
                undated += 1
            elif not _in_window(stamp, since, until):
                continue
            files += 1
            entries.append({"record": obj, "path": path, "class": record_class,
                            "content_sha256": _canonical_digest(obj),
                            "timestamp": stamp})
    groups: dict[str, list[dict]] = {}
    for entry in entries:
        rec = entry["record"]
        key = str(rec.get("request_key") or "").strip()
        gid = f"request_key:{key}" if key else f"content:{entry['content_sha256']}"
        groups.setdefault(gid, []).append(entry)
    canonical: list[dict] = []
    duplicate_copies = 0
    conflicts = 0
    for gid, group in groups.items():
        group.sort(key=lambda item: (str(item["record"].get("completed_at")
                                         or item["record"].get("failed_at") or ""),
                                     item["path"]))
        representative = group[0]
        copies = len(group) - 1
        duplicate_copies += copies
        distinct = sorted({item["content_sha256"] for item in group})
        if len(distinct) > 1:
            conflicts += 1
        item = dict(representative)
        item["logical_id"] = gid
        item["duplicate_copies"] = copies
        item["conflicting_copies"] = max(len(distinct) - 1, 0)
        # 记录自身的类别/范围字段优先（只对显式枚举生效）。
        scope = str(representative["record"].get("record_class")
                    or representative["record"].get("scope") or "").lower()
        if scope in CALL_NONFORMAL_SCOPES:
            item["class"] = "nonformal"
        canonical.append(item)
    facts = {"files_scanned": files, "canonical": len(canonical),
             "duplicate_copies": duplicate_copies,
             "conflicting_groups": conflicts, "broken_json": broken,
             "undated_records": undated}
    return canonical, facts


def _load_task_map(path: str) -> dict:
    if not str(path or "").strip():
        return {}
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    mapping: dict[str, str] = {}
    for group_key in ("by_request_key", "by_record", "by_record_name", "records"):
        part = raw.get(group_key)
        if isinstance(part, dict):
            mapping.update({str(k): str(v) for k, v in part.items()})
    for key, value in raw.items():
        if key not in ("by_request_key", "by_record", "by_record_name",
                       "records") and isinstance(value, str):
            mapping[str(key)] = value
    return mapping


def _record_attempts(record: dict) -> list[dict]:
    rows = record.get("attempts")
    if isinstance(rows, list) and rows:
        return [item for item in rows if isinstance(item, dict)]
    # 旧记录/手写记录没有 attempts：按顶层事实合成一条，不丢记录。
    synth = {
        "model": record.get("actual_model") or record.get("model")
        or record.get("requested_model") or "",
        "ok": bool(record.get("ok")),
        "request_attempted": record.get("request_attempted"),
        "send_observed": record.get("send_observed") or "",
        "latency_ms": record.get("latency_ms"),
        "usage": record.get("usage"),
    }
    return [synth]


def _attempt_sent(attempt: dict) -> bool:
    if "request_attempted" in attempt:
        return bool(attempt.get("request_attempted"))
    observed = str(attempt.get("send_observed") or "")
    return observed in ("sent", "response_received", "send_unknown")


def _normalize_call_verdict(value: object) -> str:
    value = str(value or "").strip().lower()
    return "partial" if value == "continue" else value


def _sha_text(value: object) -> str:
    text = str(value or "")
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _logical_input_fingerprint(rec: dict, mode: str) -> str:
    """分析用逻辑输入指纹；不是 request_key/授权/缓存/去重身份。

    只投影输入内容（材料/候选/问题/背景/授权锚点/条件摘要），刻意排除模型、
    版本、时间与 request_key，使跨版本/跨模型的相同输入可对照。缺关键内容时
    返回空串，不把未知记录归成重复。
    """
    inputs = rec.get("request_inputs") if isinstance(
        rec.get("request_inputs"), dict) else {}
    materials = str(inputs.get("materials_sha256") or "")
    candidate = str(inputs.get("candidate_sha256") or "")
    question = str(inputs.get("question_sha256") or "")
    context = str(inputs.get("context_sha256") or "")
    criteria = str(inputs.get("criteria_sha256") or "")
    # 旧记录可能没有 request_inputs，无法证明问题/背景/条件是否相同；宁可
    # 不进入“精确重复”分组，也不把未知字段当成空串制造假重复。新记录即使
    # 条件为空也会保存 criteria_sha256 键，因此按“键存在 + 核心摘要非空”判断。
    if (not all(key in inputs for key in (
            "materials_sha256", "question_sha256", "context_sha256",
            "criteria_sha256"))
            or not (materials and question and context)):
        return ""
    basis = {
        "mode": mode,
        "materials_sha256": materials,
        "candidate_sha256": candidate,
        "question_sha256": question,
        "context_sha256": context,
        "criteria_sha256": criteria,
        "goal_context_sha256": str(rec.get("goal_context_sha256") or ""),
    }
    return hashlib.sha256(json.dumps(
        basis, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _record_facts(entry: dict, task_map: dict) -> dict:
    rec = entry["record"]
    attempts = _record_attempts(rec)
    http_requests = sum(1 for attempt in attempts if _attempt_sent(attempt))
    successful = sum(1 for attempt in attempts if attempt.get("ok") is True)
    response_received = sum(
        1 for attempt in attempts
        if str(attempt.get("send_observed") or "") == "response_received")
    sent = before = None
    sent = any(_attempt_sent(attempt) for attempt in attempts)
    if not sent and rec.get("request_attempted") is True:
        sent = True
    requested_model = str(rec.get("requested_model") or "")
    actual_model = str(rec.get("actual_model") or "")
    fallback_used = bool(rec.get("fallback_used"))
    mode = str(rec.get("mode") or "").upper()
    ok = bool(rec.get("ok"))
    ruling_valid = bool(mode == "REVIEW" and ok and rec.get("ruling_valid") is True
                        and _normalize_call_verdict(rec.get("verdict"))
                        in CALL_VERDICTS)
    verdict = _normalize_call_verdict(rec.get("verdict")) if ruling_valid else ""
    # Token/耗时只取顶层汇总（不把 attempts 再次累加），耗时优先逐次尝试相加
    # 是因为 fallback 前失败的尝试也有真实耗时。
    usage = rec.get("usage") if isinstance(rec.get("usage"), dict) else {}
    token_keys = ("input_tokens", "output_tokens", "reasoning_tokens",
                  "total_tokens")
    tokens = {key: usage.get(key) for key in token_keys
              if isinstance(usage.get(key), (int, float))
              and not isinstance(usage.get(key), bool)}
    def _num(value: object) -> float | int | None:
        return (value if isinstance(value, (int, float))
                and not isinstance(value, bool) else None)

    latencies = [_num(attempt.get("latency_ms")) for attempt in attempts]
    latencies = [value for value in latencies if value is not None]
    latency = sum(latencies) if latencies else _num(rec.get("latency_ms"))
    success_attempt_latency = sum(
        _num(attempt.get("latency_ms")) or 0 for attempt in attempts
        if attempt.get("ok") is True and _num(attempt.get("latency_ms")) is not None)
    failed_attempt_latency = sum(
        _num(attempt.get("latency_ms")) or 0 for attempt in attempts
        if attempt.get("ok") is False and _num(attempt.get("latency_ms")) is not None)
    fallback_attempt_latency = sum(
        _num(attempt.get("latency_ms")) or 0
        for index, attempt in enumerate(attempts)
        if index > 0 and str(attempt.get("model") or "") != requested_model
        and _num(attempt.get("latency_ms")) is not None)
    total_latency = _num(rec.get("total_latency_ms"))
    request_wait = (total_latency if total_latency is not None
                    else latency)
    # 任务组默认取记录显式字段；否则查 --task-map；无法归组则 unassigned。
    task_group = str(rec.get("task_group") or rec.get("task_id") or "").strip()
    if not task_group:
        task_group = str(task_map.get(str(rec.get("request_key") or ""))
                         or task_map.get(os.path.basename(entry["path"]))
                         or task_map.get(entry["path"]) or "").strip()
    if not task_group:
        task_group = "unassigned"
    return {
        "logical_id": entry["logical_id"],
        "path": entry["path"],
        "class": entry["class"],
        "task_group": task_group,
        "mode": mode,
        "ok": ok,
        "sent": bool(sent),
        "http_requests": http_requests,
        "successful_responses": successful,
        "responses_received": response_received,
        "additional_attempts": max(len(attempts) - 1, 0),
        "fallback_used": fallback_used,
        "fallback_attempts": sum(
            1 for index, attempt in enumerate(attempts)
            if index > 0 and str(attempt.get("model") or "") != requested_model),
        "retry_attempts": sum(
            1 for index, attempt in enumerate(attempts)
            if index > 0 and str(attempt.get("model") or "") == requested_model),
        "requested_model": requested_model,
        "actual_model": actual_model,
        "valid_ruling": ruling_valid,
        "verdict": verdict,
        "tokens": tokens,
        "latency_ms": latency,
        "request_wait_ms": request_wait,
        "success_attempt_latency_ms": success_attempt_latency,
        "failed_attempt_latency_ms": failed_attempt_latency,
        "fallback_attempt_latency_ms": fallback_attempt_latency,
        "sent_failed_attempts": sum(
            1 for attempt in attempts
            if _attempt_sent(attempt) and attempt.get("ok") is False),
        "sent_fallback_attempts": sum(
            1 for index, attempt in enumerate(attempts)
            if index > 0 and _attempt_sent(attempt)
            and str(attempt.get("model") or "") != requested_model),
        "budget_exhausted": bool(
            rec.get("budget_exhausted")
            or str(rec.get("error") or "") == "cognition_total_wait_budget_exhausted"),
        "logical_fingerprint": _logical_input_fingerprint(rec, mode),
        "materials_sha256": str(
            rec.get("materials_sha256")
            or (rec.get("request_inputs") if isinstance(
                rec.get("request_inputs"), dict) else {}).get(
                    "materials_sha256") or ""),
        "candidate_sha256": str(
            rec.get("candidate_sha256")
            or (rec.get("request_inputs") if isinstance(
                rec.get("request_inputs"), dict) else {}).get(
                    "candidate_sha256") or ""),
        "duplicate_copies": entry.get("duplicate_copies", 0),
        "conflicting_copies": entry.get("conflicting_copies", 0),
    }


def _aggregate_call_facts(rows: list[dict]) -> dict:
    task_groups = sorted({row["task_group"] for row in rows
                          if row["task_group"] != "unassigned"})
    totals = {
        "records": len(rows),
        "task_groups": len(task_groups),
        "task_group_ids": task_groups,
        "unassigned_records": sum(1 for row in rows
                                   if row["task_group"] == "unassigned"),
        "sent_records": sum(1 for row in rows if row["sent"]),
        "pre_send_rejected_records": sum(1 for row in rows if not row["sent"]),
        "http_requests": sum(row["http_requests"] for row in rows),
        "successful_responses": sum(row["successful_responses"] for row in rows),
        "responses_received": sum(row["responses_received"] for row in rows),
        "additional_attempts": sum(row["additional_attempts"] for row in rows),
        "retry_attempts": sum(row["retry_attempts"] for row in rows),
        "fallback_records": sum(1 for row in rows if row["fallback_used"]),
        "fallback_attempts": sum(row["fallback_attempts"] for row in rows),
        "fallback_success_records": sum(
            1 for row in rows if row["fallback_used"] and row["ok"]),
        "valid_rulings": sum(1 for row in rows if row["valid_ruling"]),
        "valid_rulings_by_verdict": {
            verdict: sum(1 for row in rows
                         if row["valid_ruling"] and row["verdict"] == verdict)
            for verdict in CALL_VERDICTS},
        "consult_records": sum(1 for row in rows if row["mode"] == "CONSULT"),
        "review_records": sum(1 for row in rows if row["mode"] == "REVIEW"),
        "ok_records": sum(1 for row in rows if row["ok"]),
        "failed_records": sum(1 for row in rows if not row["ok"]),
        "duplicate_copies": sum(row["duplicate_copies"] for row in rows),
        "conflicting_copies": sum(row["conflicting_copies"] for row in rows),
        "successful_by_actual_model": {},
        "valid_rulings_by_actual_model": {},
        "tokens": {},
        "token_coverage": {"records_with_total_tokens": 0,
                           "records_with_usage": 0},
        "latency_coverage": {"records_with_latency": 0},
        "latency_ms": 0,
        "latency_by_model": {},
        "request_wait_ms_total": 0,
        "request_wait_coverage": {"records_with_wait": 0},
        "attempt_latency_breakdown": {
            "success_ms": 0, "failed_ms": 0, "fallback_ms": 0},
        "failed_attempts": {
            "sent": 0, "latency_ms": 0, "fallback_sent": 0,
            "records_budget_exhausted": 0},
        "logical_fingerprints": {
            "duplicate_groups": 0, "duplicate_records": 0,
            "groups": []},
    }
    fingerprint_groups: dict[str, list[dict]] = {}
    for row in rows:
        fp = str(row.get("logical_fingerprint") or "")
        if fp:
            fingerprint_groups.setdefault(fp, []).append(row)
    for row in rows:
        if row["successful_responses"]:
            model = row["actual_model"] or "(unknown)"
            totals["successful_by_actual_model"][model] = (
                totals["successful_by_actual_model"].get(model, 0) + 1)
        if row["valid_ruling"]:
            model = row["actual_model"] or "(unknown)"
            totals["valid_rulings_by_actual_model"][model] = (
                totals["valid_rulings_by_actual_model"].get(model, 0) + 1)
        if row["tokens"]:
            totals["token_coverage"]["records_with_usage"] += 1
            for key, value in row["tokens"].items():
                totals["tokens"][key] = totals["tokens"].get(key, 0) + value
            if "total_tokens" in row["tokens"]:
                totals["token_coverage"]["records_with_total_tokens"] += 1
        if row["latency_ms"] is not None:
            totals["latency_coverage"]["records_with_latency"] += 1
            totals["latency_ms"] += row["latency_ms"]
            model = row["actual_model"] or "(unknown)"
            totals["latency_by_model"][model] = (
                totals["latency_by_model"].get(model, 0) + row["latency_ms"])
        if row.get("request_wait_ms") is not None:
            totals["request_wait_coverage"]["records_with_wait"] += 1
            totals["request_wait_ms_total"] += row["request_wait_ms"]
        breakdown = totals["attempt_latency_breakdown"]
        breakdown["success_ms"] += row.get("success_attempt_latency_ms", 0)
        breakdown["failed_ms"] += row.get("failed_attempt_latency_ms", 0)
        breakdown["fallback_ms"] += row.get("fallback_attempt_latency_ms", 0)
        failed = totals["failed_attempts"]
        failed["sent"] += row.get("sent_failed_attempts", 0)
        failed["fallback_sent"] += row.get("sent_fallback_attempts", 0)
        failed["latency_ms"] += row.get("failed_attempt_latency_ms", 0)
        failed["records_budget_exhausted"] += (
            1 if row.get("budget_exhausted") else 0)
    duplicate_groups = [
        {"fingerprint": fp, "records": len(group),
         "request_keys": sorted({str(item.get("logical_id") or "")
                                 for item in group}),
         "modes": sorted({str(item.get("mode") or "") for item in group})}
        for fp, group in sorted(fingerprint_groups.items())
        if len(group) > 1]
    totals["logical_fingerprints"] = {
        "duplicate_groups": len(duplicate_groups),
        "duplicate_records": sum(group["records"] for group in duplicate_groups),
        "groups": duplicate_groups,
    }
    material_groups: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        material = str(row.get("materials_sha256") or "")
        candidate = str(row.get("candidate_sha256") or "")
        if not (material or candidate):
            continue
        key = (str(row.get("mode") or ""), material, candidate)
        material_groups.setdefault(key, []).append(row)
    same_materials = []
    for (mode, material, candidate), group in sorted(material_groups.items()):
        if len(group) <= 1:
            continue
        fingerprints = {
            str(item.get("logical_fingerprint") or "") for item in group}
        same_materials.append({
            "mode": mode,
            "materials_sha256": material,
            "candidate_sha256": candidate,
            "records": len(group),
            "request_keys": sorted({str(item.get("logical_id") or "")
                                    for item in group}),
            "same_exact_inputs": bool(
                fingerprints and "" not in fingerprints
                and len(fingerprints) == 1),
        })
    totals["logical_fingerprints"]["same_material_groups"] = same_materials
    totals["logical_fingerprints"]["same_material_duplicate_records"] = sum(
        group["records"] for group in same_materials)
    totals["logical_fingerprints"]["same_material_groups_count"] = len(
        same_materials)
    return totals


def _cpa_events(db_path: str, model_prefix: str, since: datetime | None,
                until: datetime | None) -> tuple[dict, list[dict]]:
    resolved = os.path.abspath(os.path.expanduser(str(db_path)))
    if not os.path.isfile(resolved):
        return {"available": False, "reason": "cpa-db-not-found"}, []
    try:
        conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as exc:
        return {"available": False, "reason": f"cpa-db-open-failed:{exc}"}, []
    columns = ("timestamp", "model", "reasoning_effort", "endpoint",
               "request_id", "failed", "total_tokens")
    try:
        rows = conn.execute(
            "select timestamp, model, reasoning_effort, endpoint, request_id, "
            "failed, total_tokens from usage_events").fetchall()
    except sqlite3.Error as exc:
        conn.close()
        return {"available": False, "reason": f"cpa-db-query-failed:{exc}"}, []
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    events = []
    for raw in rows:
        timestamp, model, effort, endpoint, request_id, failed, tokens = raw
        if model_prefix and not str(model or "").startswith(model_prefix):
            continue
        stamp = _parse_iso_utc(timestamp)
        if not _in_window(stamp, since, until):
            continue
        events.append({"timestamp": timestamp, "time": stamp,
                       "model": model, "reasoning_effort": effort or "",
                       "endpoint": endpoint or "",
                       "request_id": request_id or "",
                       "failed": bool(failed), "total_tokens": tokens or 0})
    return {"available": True, "path": resolved,
            "model_prefix": model_prefix, "events": len(events)}, events


def _record_trace_ids(record: dict) -> set[str]:
    ids: set[str] = set()
    pattern = re.compile(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
    for key in ("trace_id", "request_id", "response_id"):
        value = str(record.get(key) or "")
        for match in pattern.findall(value):
            ids.add(match.lower())
    attempt_rows = record.get("attempts")
    if isinstance(attempt_rows, list):
        for attempt in attempt_rows:
            if isinstance(attempt, dict):
                for key in ("trace_id", "request_id"):
                    for match in pattern.findall(str(attempt.get(key) or "")):
                        ids.add(match.lower())
    return ids


def _cpa_reconcile(events: list[dict], canonical: list[dict], *,
                   formal_entries: list[dict] | None = None,
                   nonformal_entries: list[dict] | None = None) -> dict:
    responses = [e for e in events if e["endpoint"] == "POST /v1/responses"]
    chat = [e for e in events
            if e["endpoint"] == "POST /v1/chat/completions"]
    other_events = [e for e in events
                    if e["endpoint"] not in (
                        "POST /v1/responses", "POST /v1/chat/completions")]
    def _block(items: list[dict], **extra) -> dict:
        failed = sum(1 for e in items if e["failed"])
        return {"count": len(items), "success": len(items) - failed,
                "failed": failed,
                "total_tokens": sum(int(e["total_tokens"] or 0)
                                    for e in items), **extra}
    formal_ids = set()
    nonformal_ids = set()
    for entry in canonical:
        ids = _record_trace_ids(entry["record"])
        if entry["class"] == "formal":
            formal_ids |= ids
        else:
            nonformal_ids |= ids
    matched_formal = [e for e in responses
                      if e["request_id"].lower() in formal_ids]
    matched_nonformal = [e for e in responses
                         if e["request_id"].lower() in nonformal_ids
                         and e["request_id"].lower() not in formal_ids]
    matched_ids = {e["request_id"].lower() for e in matched_formal} | {
        e["request_id"].lower() for e in matched_nonformal}
    unlinked = [e for e in responses
                if e["request_id"].lower() not in matched_ids]
    response_block = _block(
        responses,
        unique_request_ids=len({e["request_id"] for e in responses
                                if e["request_id"]}),
        duplicate_event_rows=len(responses) - len({
            e["request_id"] for e in responses if e["request_id"]}))
    chat_block = _block(
        chat, classification="non_copilot_auxiliary_traffic",
        note=("Copilot 只请求 POST /v1/responses；/v1/chat/completions 不计入 "
              "Copilot 调用层，也不是模型路由降级。"))
    linked_responses = len(matched_formal) + len(matched_nonformal)
    record_with_trace = sum(
        1 for entry in (formal_entries or []) + (nonformal_entries or [])
        if _record_trace_ids(entry["record"]))
    return {
        "responses_endpoint": response_block,
        "chat_completions_endpoint": chat_block,
        "other_endpoints": _block(other_events),
        "gpt6_endpoint_total": len(events),
        "link_coverage": {
            "linked_responses": linked_responses,
            "responses_total": len(responses),
            "unlinked_responses": len(unlinked),
            "linked_ratio": (round(linked_responses / len(responses), 4)
                             if responses else None),
            "records_with_trace_id": record_with_trace,
            "note": ("仅唯一 trace/request ID 匹配才计入关联；未关联不是 Copilot "
                     "专属成本，可能是探针/其他调用"),
        },
        "related_http_traffic_total": {
            "value": len(responses) + len(chat),
            "formula": "responses_endpoint.count + chat_completions_endpoint.count",
            "note": ("这是同模型前缀下两个端点的相关 HTTP 总量，不是 Copilot 调用数；"
                     "Copilot 只走 /v1/responses。"),
        },
        "record_linked": {
            "formal_responses": len(matched_formal),
            "nonformal_responses": len(matched_nonformal),
            "formal_success": sum(1 for e in matched_formal if not e["failed"]),
            "formal_failed": sum(1 for e in matched_formal if e["failed"]),
            "nonformal_success": sum(
                1 for e in matched_nonformal if not e["failed"]),
        },
        "unlinked_responses": {
            "count": len(unlinked),
            "success": sum(1 for e in unlinked if not e["failed"]),
            "failed": sum(1 for e in unlinked if e["failed"]),
            "classification": "probe_other_or_unrecorded_traffic",
        },
    }


def _metric(value: object, *, objective: str, denominator: str, source: str,
            dedup: str, relation: str, kind: str = "measured") -> dict:
    return {"value": value, "kind": kind, "object": objective,
            "denominator": denominator, "source": source, "dedup": dedup,
            "relation": relation}


def build_call_report(*, records: list[str], nonformal_records: list[str],
                      task_map_path: str = "", cpa_db: str = "",
                      since: str = "", until: str = "",
                      cpa_model_prefix: str = "gpt-6",
                      record_source_mode: str = "explicit") -> dict:
    """O11：把调用记录与 CPA 原始事件分层计数，每项带口径元数据。"""
    since_dt = _parse_iso_utc(since)
    until_dt = _parse_iso_utc(until)
    task_map = _load_task_map(task_map_path)
    formal_entries, formal_scan = _load_call_records(
        records, "formal", since_dt, until_dt)
    nonformal_entries, nonformal_scan = _load_call_records(
        nonformal_records, "nonformal", since_dt, until_dt)
    # 同一条记录即使出现在两个目录，也按 request_key 归并，formal 优先。
    formal_rows = [_record_facts(entry, task_map)
                   for entry in formal_entries
                   if entry["class"] == "formal"]
    nonformal_rows = [_record_facts(entry, task_map)
                      for entry in nonformal_entries]
    # 跨正式/非正式入口也按逻辑调用去重：同一 request_key 只保留一条，formal 优先。
    merged: dict[str, dict] = {}
    cross_duplicates = 0
    for entry in formal_entries + nonformal_entries:
        key = entry["logical_id"]
        if key not in merged:
            merged[key] = dict(entry)
            continue
        kept = merged[key]
        cross_duplicates += 1 + int(entry.get("duplicate_copies") or 0)
        if kept["class"] != "formal" and entry["class"] == "formal":
            replacement = dict(entry)
            replacement["duplicate_copies"] = (
                int(replacement.get("duplicate_copies") or 0)
                + int(kept.get("duplicate_copies") or 0) + 1)
            merged[key] = replacement
        else:
            kept["duplicate_copies"] = (
                int(kept.get("duplicate_copies") or 0)
                + int(entry.get("duplicate_copies") or 0) + 1)
        if kept["content_sha256"] != entry["content_sha256"]:
            kept["conflicting_copies"] = int(
                kept.get("conflicting_copies") or 0) + 1
    move_entries = [entry for entry in merged.values()
                    if entry["class"] == "nonformal"
                    and entry in formal_entries]
    formal_rows = [_record_facts(entry, task_map)
                   for entry in merged.values()
                   if entry["class"] == "formal"]
    nonformal_rows = [_record_facts(entry, task_map)
                      for entry in merged.values()
                      if entry["class"] == "nonformal"]
    moved = [entry for entry in move_entries]
    formal = _aggregate_call_facts(formal_rows)
    nonformal = _aggregate_call_facts(nonformal_rows)
    cpa_meta, cpa_events = ({"available": False, "reason": "not-requested"}, [])
    effective_since, effective_until = since_dt, until_dt
    if str(cpa_db or "").strip():
        window_source = "explicit"
        if since_dt is None and until_dt is None:
            stamps = [entry["timestamp"]
                      for entry in formal_entries + nonformal_entries
                      if entry.get("timestamp") is not None]
            if stamps:
                # 未显式给窗口时只用已加载记录覆盖区间，绝不全时期扫描把无关
                # gpt-6 流量算成 Copilot 成本。
                effective_since = min(stamps)
                effective_until = max(stamps) + timedelta(seconds=1)
                window_source = "record_coverage"
            else:
                cpa_meta = {"available": False,
                            "reason": "cpa-window-required"}
                window_source = "unavailable"
        if window_source != "unavailable":
            cpa_meta, cpa_events = _cpa_events(
                cpa_db, str(cpa_model_prefix or ""),
                effective_since, effective_until)
            cpa_meta["window_source"] = window_source
            if effective_since is not None:
                cpa_meta["effective_since"] = effective_since.isoformat()
            if effective_until is not None:
                cpa_meta["effective_until"] = effective_until.isoformat()
    reconcile = (_cpa_reconcile(cpa_events, list(merged.values()),
                                formal_entries=formal_entries,
                                nonformal_entries=nonformal_entries)
                 if cpa_events else {})
    token_total = formal["tokens"].get("total_tokens")
    latency_total = formal["latency_ms"]
    metrics = {
        "task_groups": _metric(
            formal["task_groups"],
            objective="正式任务记录的任务组去重计数",
            denominator="正式 canonical 记录（task_group/task_id 或 --task-map）",
            source="调用记录显式字段与可选 --task-map",
            dedup="按 task_group 去重；unassigned 不虚构任务组",
            relation="仅 formal 层；unassigned_records="
                     f"{formal['unassigned_records']}，不代表没有任务"),
        "canonical_records": _metric(
            formal["records"],
            objective="正式 canonical 原始记录数",
            denominator="扫描到的正式调用记录文件",
            source="调用 JSON 记录",
            dedup=("同一 request_key 的多份副本折叠为一条；无 request_key 时按"
                   "内容 SHA-256 折叠；duplicate_copies="
                   f"{formal['duplicate_copies']}，conflicts="
                   f"{formal['conflicting_copies']}"),
            relation="每条 canonical 记录对应一次可核验命令结果；被覆盖/孤儿命令无法恢复"),
        "call_commands": _metric(
            formal["records"],
            objective="调用命令数（有记录可证的命令）",
            denominator="正式 canonical 记录",
            source="调用 JSON 记录",
            dedup="与 canonical_records 同一去重口径",
            relation=("记录持久化成功时一次命令一条记录；无记录命令（历史同名覆盖/孤"
                      "儿）不计入，保持 NOT VERIFIED")),
        "actual_sent": _metric(
            formal["sent_records"],
            objective="至少有一次实际传输尝试的正式调用数",
            denominator="正式 canonical 记录",
            source="记录 attempts[].request_attempted / request_attempted",
            dedup="按 canonical 记录计，重试不新增调用数",
            relation=f"pre_send_rejected_records={formal['pre_send_rejected_records']}"),
        "http_requests": _metric(
            formal["http_requests"],
            objective="实际 HTTP 请求次数",
            denominator="正式 canonical 记录的 attempts[]",
            source="记录 attempts[].request_attempted",
            dedup="同一尝试只计一次；重试/fallback 是额外 HTTP 请求，但不是额外任务或记录",
            relation=("http_requests >= actual_sent；"
                      f"additional_attempts={formal['additional_attempts']}")),
        "successful_responses": _metric(
            formal["successful_responses"],
            objective="上游返回成功的响应次数（attempt.ok=true）",
            denominator="正式 canonical 记录的 attempts[]",
            source="记录 attempts[].ok",
            dedup="按尝试计；失败尝试不计成功；successful_responses<=http_requests",
            relation=f"responses_received={formal['responses_received']}（含被拒收但已收到的响应）"),
        "valid_cognitive_rulings": _metric(
            formal["valid_rulings"],
            objective="有效认知裁定数（REVIEW 且 ruling_valid=true 且 verdict 有效）",
            denominator="正式 REVIEW canonical 记录",
            source="记录 ruling_valid / verdict / ok",
            dedup="按 canonical REVIEW 记录计；CONSULT 建议与失败记录不是裁定",
            relation=("不等同于记录数或成功响应数；按裁定词分布="
                      f"{formal['valid_rulings_by_verdict']}；按实际模型="
                      f"{formal['valid_rulings_by_actual_model']}")),
        "nonformal_records": _metric(
            nonformal["records"],
            objective="测试/验证及其他非正式任务流量记录数",
            denominator="显式 --nonformal-records 目录或 scope=validation/test/nonformal 的记录",
            source="非正式记录目录/记录 scope 字段",
            dedup="与正式层同一 request_key/内容去重；正式入口中的非正式 scope 不双计",
            relation=("单独成层，不混入正式任务组/裁定/Token；"
                      f"HTTP requests={nonformal['http_requests']}")),
        "retries_and_fallbacks": _metric(
            {"http_retries": formal["retry_attempts"],
             "fallback_records": formal["fallback_records"],
             "fallback_attempts": formal["fallback_attempts"],
             "fallback_success_records": formal["fallback_success_records"]},
            objective="重试及 fallback 计数",
            denominator="正式 canonical 记录的额外 attempts",
            source="记录 attempts[]、fallback_used",
            dedup="重试/兜底按额外尝试计，不从任务/记录/裁定中重复增加",
            relation=("fallback 成功单独列在 fallback_success_records 与实际模型分布，"
                      "不与主模型成功混同")),
        "tokens_total": _metric(
            token_total,
            objective="记录 usage.total_tokens 总和",
            denominator=(f"含 usage.total_tokens 的正式记录 "
                         f"{formal['token_coverage']['records_with_total_tokens']}/"
                         f"{formal['records']}"),
            source="记录顶层 usage（不累加 attempts）",
            dedup="每 canonical 记录只取一次顶层 usage",
            relation=(f"缺失记录的 Token 不推测；full usage="
                      f"{formal['tokens']}；覆盖={formal['token_coverage']}；"
                      f"失败且无 usage 的记录="
                      f"{sum(1 for row in formal_rows if not row['ok'] and not row['tokens'])}"),
        ),
        "failure_and_fallback_cost": _metric(
            {"failed_attempts": formal["failed_attempts"]["sent"],
             "failed_attempt_latency_ms":
                 formal["attempt_latency_breakdown"]["failed_ms"],
             "fallback_attempt_latency_ms":
                 formal["attempt_latency_breakdown"]["fallback_ms"],
             "fallback_records": formal["fallback_records"],
             "fallback_success_records": formal["fallback_success_records"],
             "budget_exhausted_records":
                 formal["failed_attempts"]["records_budget_exhausted"]},
            objective="失败尝试与回退的额外等待成本（毫秒）",
            denominator="正式 canonical 记录的 attempts[]（含失败/回退尝试）",
            source="记录 attempts[].ok/latency_ms/fallback_used",
            dedup="每次尝试只计一次；失败/回退不增加逻辑调用数",
            relation=("失败尝试延迟来自 attempts[].latency_ms；回退延迟为备用"
                      "模型尝试耗时；未知缺失不推测")),
        "logical_input_duplicates": _metric(
            {"duplicate_groups":
                 formal["logical_fingerprints"]["duplicate_groups"],
             "duplicate_records":
                 formal["logical_fingerprints"]["duplicate_records"],
             "groups": formal["logical_fingerprints"]["groups"],
             "same_material_groups_count":
                 formal["logical_fingerprints"].get(
                     "same_material_groups_count", 0),
             "same_material_duplicate_records":
                 formal["logical_fingerprints"].get(
                     "same_material_duplicate_records", 0),
             "same_material_groups":
                 formal["logical_fingerprints"].get("same_material_groups", [])},
            objective="分析用逻辑输入指纹的重复组（跨 request_key 对照）",
            denominator="有材料/候选/问题/背景摘要的正式 canonical 记录",
            source="记录输入摘要（材料/候选/问题/上下文/条件/目标锚点）",
            dedup=("分析指纹排除模型、版本、时间与 request_key；只作成本/返工"
                   "观察，绝不作为缓存、授权、去重或核验身份"),
            relation=("重复组可能对应正当重复验证或候选未变；不能自动判为浪费，"
                      "也不能据此免调用")),
        "request_wait_ms_total": _metric(
            formal["request_wait_ms_total"],
            objective="逻辑调用端到端等待合计（毫秒，记录层）",
            denominator=(f"含等待时间的正式记录 "
                         f"{formal['request_wait_coverage']['records_with_wait']}/"
                         f"{formal['records']}"),
            source="顶层 total_latency_ms 优先；缺失时用 attempts[].latency_ms 合计",
            dedup="每个 canonical 调用只计一次，不用未去重的 HTTP 尝试数重复计",
            relation=("与 latency_ms_total 的旧口径（逐 attempts 相加）并列；"
                      "两者不等说明存在重试/回退或旧记录缺字段")),
        "latency_ms_total": _metric(
            latency_total,
            objective="记录层真实耗时合计（毫秒）",
            denominator=(f"含 latency_ms 的正式记录 "
                         f"{formal['latency_coverage']['records_with_latency']}/"
                         f"{formal['records']}"),
            source="逐次 attempts[].latency_ms 相加；缺失逐次值时用顶层 latency_ms",
            dedup="每尝试只计一次；fallback/重试耗时包含在尝试耗时中，不重复算任务",
            relation=f"按实际模型={formal['latency_by_model']}"),
    }
    limitations = [
        "任务组数依赖显式 task_group/task_id 或 --task-map；未提供映射时记 unassigned，不猜测分组",
        "canonical 记录去重按 request_key；没有 request_key 的历史/手写记录按内容摘要去重",
        "调用命令数只能覆盖有落盘记录的命令；同名覆盖/孤儿命令无法从记录恢复",
        "Token/耗时是记录自报覆盖集合统计，缺失不算 0；不能替代 CPA 原始账单",
        "分析用逻辑输入指纹只用于发现同输入重复，不是请求身份、缓存键或授权依据",
        "失败/回退成本只覆盖记录自报 attempts 延迟；缺失 attempts 的历史记录不推测",
        "CPA /v1/chat/completions 属于同模型前缀的其他流量，不是 Copilot /responses 调用",
        "HTTP 重试/fallback 不新增任务、记录或有效裁定；fallback 实际模型单列",
    ]
    if moved:
        limitations.append(f"{len(moved)} 条记录按自身 scope 归入非正式桶，未重复计入正式层")
    if cross_duplicates:
        limitations.append(
            f"正式/非正式目录间有 {cross_duplicates} 份重复副本，已按 request_key 折叠")
    if since_dt is None and since:
        limitations.append(f"since 无法解析：{since}")
    if until_dt is None and until:
        limitations.append(f"until 无法解析：{until}")
    records_configured = bool(records or nonformal_records)
    if not records_configured:
        limitations.append(
            "未提供任何记录目录：canonical_records=0 是未加载占位，不是真实零调用")
    return {
        "schema": CALL_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window": {"since": since, "until": until,
                   "semantics": "[since, until)；无时区按 UTC；since/until 可空"},
        "source_status": {
            "records_configured": records_configured,
            "record_source_mode": record_source_mode,
            "records_dirs": len(records),
            "nonformal_records_dirs": len(nonformal_records),
            "cpa_window_source": cpa_meta.get("window_source", ""),
            "note": ("records_configured=false 时所有记录计数为空占位，"
                     "不得解读为真实零；CPA 未显式给窗口时只用记录覆盖区间或拒绝"),
        },
        "sources": {
            "formal_record_dirs": [os.path.abspath(os.path.expanduser(x))
                                   for x in records],
            "nonformal_record_dirs": [os.path.abspath(os.path.expanduser(x))
                                      for x in nonformal_records],
            "task_map": os.path.abspath(os.path.expanduser(task_map_path))
            if task_map_path else "",
            "cpa_db": cpa_meta.get("path", ""),
        },
        "coverage": {
            "formal_files": formal_scan["files_scanned"],
            "nonformal_files": nonformal_scan["files_scanned"],
            "formal_scan": formal_scan,
            "nonformal_scan": nonformal_scan,
            "cpa": cpa_meta,
        },
        "metrics": metrics,
        "formal": formal,
        "nonformal": nonformal,
        "cpa_reconciliation": reconcile,
        "limitations": limitations,
    }


def render_call_report(report: dict) -> str:
    metrics = report["metrics"]
    def _val(name: str) -> object:
        return metrics[name]["value"]
    status = report.get("source_status") or {}
    lines = [
        "Copilot 调用分层统计（只读；不改变调用行为）",
        f"记录源：{'已配置' if status.get('records_configured') else '未配置（零为未加载占位）'}"
        f"（{status.get('record_source_mode') or 'explicit'}）"
        f" · CPA 窗口={status.get('cpa_window_source') or '未请求'}",
        f"窗口：{report['window']['since'] or '(all)'} → "
        f"{report['window']['until'] or '(all)'}",
        f"任务组 {_val('task_groups')} · Canonical 记录 {_val('canonical_records')} · "
        f"调用命令 {_val('call_commands')} · 实际发送 {_val('actual_sent')} · "
        f"HTTP 请求 {_val('http_requests')} · 成功响应 {_val('successful_responses')}",
        f"有效认知裁定 {_val('valid_cognitive_rulings')} · 非正式记录 "
        f"{_val('nonformal_records')} · Token {_val('tokens_total')} · "
        f"耗时 {_val('latency_ms_total')} ms",
        f"重试/fallback：{_val('retries_and_fallbacks')}",
    ]
    cpa = report.get("cpa_reconciliation") or {}
    if cpa:
        lines += [
            "",
            "CPA 端点对账：",
            f"  /v1/responses: {cpa['responses_endpoint']}",
            f"  /v1/chat/completions: {cpa['chat_completions_endpoint']}",
            f"  相关 HTTP 总量: {cpa['related_http_traffic_total']}",
            f"  记录关联: {cpa['record_linked']}",
            f"  未关联 /responses: {cpa['unlinked_responses']}",
        ]
    lines += ["", "口径："]
    for name, item in metrics.items():
        lines.append(f"  - {name}: {item['value']} | object={item['object']} | "
                     f"denominator={item['denominator']} | source={item['source']} | "
                     f"dedup={item['dedup']} | relation={item['relation']}")
    lines += ["", "limitations:"] + [f"  - {x}" for x in report["limitations"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="任务级效率归因（只读）")
    parser.add_argument("--workspace", default=os.getcwd(), help="含 .copilot-tasks 的工作区")
    parser.add_argument("--host-db", default=DEFAULT_HOST_DB, help="宿主库（只读）")
    parser.add_argument("--days", type=int, default=30, help="窗口天数（默认 30）")
    parser.add_argument("--limit", type=int, default=15, help="表格最多行数")
    parser.add_argument("--scan-commands", action="store_true",
                        help="额外读取任务会话的 Bash 命令文本（只读）")
    parser.add_argument("--suite-seconds", type=float, default=None,
                        help="实测全量套件墙钟秒数（用于命令级投影）")
    parser.add_argument("--parallel-seconds", type=float, default=None,
                        help="实测并行墙钟秒数（投影必需；不按分片数线性推算）")
    parser.add_argument("--jobs", type=int, default=8,
                        help="投影时参考的并行分片数（仅记录，不参与计算）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--copilot-usage", action="store_true",
                        help="O11：输出 Copilot 调用分层统计与 CPA 对账（只读）")
    parser.add_argument("--records", action="append", default=[],
                        help="正式 Copilot 调用记录目录，可重复")
    parser.add_argument("--nonformal-records", action="append", default=[],
                        help="测试/验证/其他非正式记录目录，可重复")
    parser.add_argument("--task-map", default="",
                        help="可选 JSON：request_key/记录文件名 -> 任务组")
    parser.add_argument("--cpa-db", default="",
                        help="CPA usage.db（只读对账；不写、不读凭据）")
    parser.add_argument("--since", default="", help="窗口起点 ISO（含）")
    parser.add_argument("--until", default="", help="窗口终点 ISO（不含）")
    parser.add_argument("--cpa-model-prefix", default="gpt-6",
                        help="CPA 模型前缀过滤（默认 gpt-6）")
    args = parser.parse_args(argv)
    if args.copilot_usage:
        records = list(args.records)
        source_mode = "explicit"
        if not records:
            default_dir = os.path.join(
                os.path.abspath(os.path.expanduser(args.workspace)),
                ".copilot-sol")
            if os.path.isdir(default_dir):
                records = [default_dir]
                source_mode = "default_current_workspace"
        report = build_call_report(
            records=records, nonformal_records=args.nonformal_records,
            task_map_path=args.task_map, cpa_db=args.cpa_db,
            since=args.since, until=args.until,
            cpa_model_prefix=args.cpa_model_prefix,
            record_source_mode=source_mode)
        print(json.dumps(report, ensure_ascii=False, indent=2)
              if args.json else render_call_report(report))
        return 0
    if args.days < 1:
        print("错误：--days 必须 >= 1", file=sys.stderr)
        return 2
    if not os.path.isdir(os.path.join(args.workspace, ".copilot-tasks")):
        print(f"错误：未找到任务台账：{args.workspace}/.copilot-tasks", file=sys.stderr)
        return 2
    try:
        report = build_report(args.workspace, args.host_db, args.days,
                              args.scan_commands, args.suite_seconds, max(1, args.jobs),
                              args.parallel_seconds)
    except (OSError, sqlite3.Error) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        print(render(report, args.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
