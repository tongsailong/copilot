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
import json
import os
import platform
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timezone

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
    args = parser.parse_args(argv)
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
