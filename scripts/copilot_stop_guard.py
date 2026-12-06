#!/usr/bin/env python3
"""Copilot Stop 续跑守卫：把本地续跑判定接到 ZCode 的 Stop 钩子上。

ZCode 的 Stop 钩子返回退出码 2 会让宿主继续当前回合（单回合最多自动续跑 3 次）。
Copilot 的 `EXIT_CONTINUE=10` 只是命令退出码，模型可以忽略它并直接结束回合；
本守卫补上这一层机械约束：Stop 时读取工作区 `.copilot-tasks/*/state.json`，
只要仍有 `continuation.required=true` 的任务，就以退出码 2 要求继续。

绑定关系（避免“该拦不拦”与“永久误拦”两种相反风险）：

* 工作区：从钩子事件里的 `cwd`（回退 `ZCODE_PROJECT_DIR`）向上有限层找
  `.copilot-tasks`，只判定该工作区的任务；其它工作区的任务不参与。
* 会话：Copilot CLI 每次处理任务时把当前 `ZCODE_SESSION_ID` 记到任务目录的
  `session.json`；守卫只对“本会话真正处理过”的任务生效。上一会话遗留的旧任务
  不会被本会话拦下——不是靠时间过期，而是靠会话归属。旧任务仍可在 `status`
  中看到；要继续它，先在本会话跑一次 `drive` 或其它会改写状态的命令建立绑定
  （`status` 等只读命令不写绑定）。
* 显式放行：`COPILOT_STOP_GUARD=0`、工作区 `.copilot-tasks/.stop-guard-off`、
  任务目录 `.stop-guard-off`、任务 state 里 `stop_guard=false`，以及
  `disable` 子命令（用户明确要求停止时由主代理执行）。

异常（state 损坏、绑定文件损坏、任务目录不可读、钩子输入非法）不做静默放行，
也不伪造 PASS：一律以退出码 2 给出可恢复的处理命令（修复或 `disable`）。

只读任务状态、不调用模型。退出码：0 放行，2 要求续跑。

恢复注入（SessionStart）区分两类事件：`source=resume|compact` 给绑定本会话且仍有可执行
工作的任务一段只读快照（阶段、未闭合条件、可粘贴的续接命令）；`source=startup` 或会话
尚未绑定任何任务时只给“存在未闭合任务”的只读指针（含阻塞原因/所需条件），不注入任务正文、
不绑定、不写状态、不消费 Stop 次数。任何异常一律退出 0 且不注入，不阻断会话启动。

用法：
  copilot_stop_guard.py                     # Stop 钩子模式（stdin 读事件 JSON）
  copilot_stop_guard.py session-start       # SessionStart 恢复注入（stdin 读事件 JSON）
  copilot_stop_guard.py status [--workspace DIR] [--session ID]
  copilot_stop_guard.py config [--workspace DIR]
  copilot_stop_guard.py install --workspace DIR [--apply]
  copilot_stop_guard.py install --user [--apply]        # 用户级 ~/.zcode/cli/config.json
  copilot_stop_guard.py install --config PATH [--apply]
  copilot_stop_guard.py uninstall (--workspace DIR | --user | --config PATH) [--apply]
  copilot_stop_guard.py disable (--state PATH | --task-dir DIR | --workspace DIR) --reason TEXT
  copilot_stop_guard.py enable  (--state PATH | --task-dir DIR | --workspace DIR)

工作区级 Stop 钩子需要宿主授予 workspaceHookAdmission；未获授权时钩子不会触发，
此时应用 `--user` 装到用户级配置（对全部工作区生效，用户级配置不需要该授权）。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

_GOVERNANCE = None


def _governance():
    """惰性导入 governance（含 code_scope，约 33ms）。

    三个钩子事件每回合都会调起本脚本，而“工作区没有需要续跑的任务”是最常见的
    情况：这条路径只做目录检查就退出，不该为状态模块付导入成本。
    """
    global _GOVERNANCE
    if _GOVERNANCE is None:
        import governance as module  # noqa: PLC0415 - 钩子高频路径的惰性导入
        _GOVERNANCE = module
    return _GOVERNANCE


TASKS_DIR = ".copilot-tasks"
OFF_MARKER = ".stop-guard-off"
# 评审优化接线标记：UserPromptSubmit 记录、Stop 反复提醒到上限（只写治理元数据）。
# 上限取 3：宿主的续跑预算也是 3，用尽即放行并保留标记，避免无限阻断。
REVIEW_OPT_PENDING_DIR = ".review-opt-pending"
REVIEW_OPT_PENDING_SCHEMA = "copilot-review-opt-pending/v1"
REVIEW_OPT_NUDGE_MAX = 3
SESSION_FILE = "session.json"
USER_CONFIG_ENV = "ZCODE_USER_CONFIG"
TRUTHY_OFF = {"0", "off", "false", "no", "disabled"}
SESSION_ENV_KEYS = ("ZCODE_SESSION_ID", "CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID")
# 宿主单回合最多自动续跑 3 次（zcode.cjs: xmc=3，硬编码、不可配置）；守卫拿不到
# 已用/剩余次数，只在注入文本里陈述上限，不推测剩余次数，也不持久化计数器。
MAX_CONTINUATIONS = 3
# 宿主把 stderr 截断到 4000 字符作为继续原因。
REASON_LIMIT = 3900
# SessionStart 只在这些事件注入恢复快照：resume/compact 是上下文真正丢失的时点。
# startup 不推断旧任务的归属（避免把无关会话引向旧任务），clear 尊重用户的清空动作。
SESSION_START_SOURCES = ("resume", "compact")
# startup 也必须在 matcher 内：宿主在新会话启动时只发 source=startup，
# 排除它会让“全新会话发现未闭合任务”这条路径根本触发不到钩子。
SESSION_START_MATCHER = "startup|resume|compact"
# 新会话（startup）与换了会话标识的 resume/compact 只拿到“有未闭合任务”的指针，
# 不注入任务正文、不绑定、不强制续跑；由用户/主代理决定是否接管。
POINTER_SOURCES = ("startup", "resume", "compact")
SESSION_START_LIMIT = 1600
POINTER_LIMIT = 1200
CONTEXT_HINT_MAX = 720
SESSION_START_MAX_TASKS = 2
# 注入文本里单条任务行与单条阻塞的展示上限：真实任务的阻塞原因常常是一次事故的
# 全文（实测单条 600+ 字），直接拼进指针会把后面的行动指引挤出预算，让会话只看到
# “有任务”却看不到“该怎么做”。完整原因仍由 status/next 与 state.json 提供。
ROW_LINE_LIMIT = 300
BLOCK_REASON_LIMIT = 150
BLOCK_NEEDS_LIMIT = 80
SESSION_START_OPEN = "<copilot-session-recovery>"
SESSION_START_CLOSE = "</copilot-session-recovery>"
POINTER_OPEN = "<copilot-task-pointer>"
POINTER_CLOSE = "</copilot-task-pointer>"
# UserPromptSubmit：用户每回合都能带进新授权/决策/条件，因此逐回合重新提示
# 未闭合任务（含 BLOCKED 的原因与需要）。只在有未闭合任务时注入，且不把用户
# 输入或快照当作用户授权。
USER_PROMPT_EVENT = "UserPromptSubmit"
USER_PROMPT_LIMIT = 1800
USER_PROMPT_MAX_TASKS = 3
# 收口/阻塞后的 Capture 提示：只在任务真实终止后要求一次评估，不改变任务状态，
# 也不把“已提示”当成“已沉淀”。回执按终止版本幂等，重复 Stop 不再重复要求。
CAPTURE_ACK_FILE = ".capture.json"
CAPTURE_ACK_SCHEMA = "copilot-capture-ack/v1"
CAPTURE_PROMPT_LIMIT = 1700
CAPTURE_STATUSES = ("done", "skipped", "failed")


def _env_off() -> bool:
    return str(os.environ.get("COPILOT_STOP_GUARD", "")).strip().lower() in TRUTHY_OFF


def _read_payload() -> tuple[dict, str]:
    """返回 (payload, error)；stdin 为空表示手工调用，不是异常。"""
    try:
        raw = sys.stdin.read()
    except (OSError, ValueError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    raw = (raw or "").strip()
    if not raw:
        return {}, ""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        return {}, f"钩子输入不是合法 JSON（{type(exc).__name__}）"
    if not isinstance(data, dict):
        return {}, "钩子输入不是 JSON 对象"
    return data, ""


def _session_from(payload: dict) -> str:
    for key in ("session_id", "sessionId"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    for key in SESSION_ENV_KEYS:
        value = str(os.environ.get(key) or "").strip()
        if value:
            return value
    return ""


def _cwd_from_payload(payload: dict) -> str:
    for key in ("cwd", "workspace", "project_dir"):
        value = str(payload.get(key) or "").strip()
        if value and os.path.isdir(value):
            return value
    for key in ("ZCODE_PROJECT_DIR", "CLAUDE_PROJECT_DIR"):
        value = str(os.environ.get(key) or "").strip()
        if value and os.path.isdir(value):
            return value
    return os.getcwd()


def find_tasks_root(start: str, *, max_up: int = 4) -> str:
    """从 cwd 向上有限层查找 `.copilot-tasks`；不扫全盘，也不越过 Git 根。

    Git 根是项目边界：再往上找到的 `.copilot-tasks` 属于别的项目（例如共享父目录
    里的任务集）。把它们算进当前工作区会让 Stop 误拦、SessionStart 误注入。
    """
    current = os.path.abspath(start)
    seen = 0
    while current and seen <= max_up:
        if os.path.isdir(os.path.join(current, TASKS_DIR)):
            return current
        if os.path.isdir(os.path.join(current, ".git")):
            break
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
        seen += 1
    return ""


def _parse_time(value: str) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _task_disabled(state: dict) -> bool:
    value = state.get("stop_guard")
    if isinstance(value, dict):
        if value.get("off") is True:
            return True
        value = value.get("enabled", True)
    return value is False


def _recorded_sessions(task_dir: str) -> tuple[set[str], str]:
    """读取任务目录的会话绑定；返回 (session id 集合, 错误描述)。"""
    path = os.path.join(task_dir, SESSION_FILE)
    if not os.path.isfile(path):
        return set(), ""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return set(), f"{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return set(), "session.json 不是 JSON 对象"
    ids: set[str] = set()
    raw = data.get("sessions")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                sid = str(item.get("session_id") or "").strip()
            else:
                sid = str(item or "").strip()
            if sid:
                ids.add(sid)
    single = str(data.get("session_id") or "").strip()
    if single:
        ids.add(single)
    return ids, ""


def _session_bound_at(task_dir: str, session: str) -> float:
    """本会话在该任务目录的绑定时间；用于排除“绑定前就已收口”的旧任务。"""
    path = os.path.join(task_dir, SESSION_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0.0
    if not isinstance(data, dict):
        return 0.0
    stamps: list[float] = []
    for item in data.get("sessions") or []:
        if isinstance(item, dict) and str(item.get("session_id") or "") == session:
            stamps.append(_parse_time(str(item.get("at") or "")))
    if not stamps and str(data.get("session_id") or "") == session:
        stamps.append(_parse_time(str(data.get("updated") or "")))
    return max(stamps or [0.0])


def _read_capture_ack(task_dir: str) -> dict:
    path = os.path.join(task_dir, CAPTURE_ACK_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _capture_fingerprint(state: dict, phase: str) -> str:
    closure = state.get("closure") or {}
    if phase == "CLOSED":
        return "closed:" + str(closure.get("closed_at") or state.get("updated") or "")
    return "blocked:" + str(state.get("updated") or "")


def _capture_targets(root: str, session: str) -> list[dict]:
    """本会话负责、已真实终止（收口或阻塞）且尚未写 Capture 回执的任务。"""
    base = os.path.join(root, TASKS_DIR)
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    targets: list[dict] = []
    for name in names:
        task_dir = os.path.join(base, name)
        if not os.path.isdir(task_dir):
            continue
        if os.path.exists(os.path.join(task_dir, OFF_MARKER)):
            continue
        ids, _ = _recorded_sessions(task_dir)
        if session not in ids:
            continue
        path = os.path.join(task_dir, "state.json")
        if not os.path.isfile(path):
            continue
        G = _governance()
        try:
            state = G.load_state(path)
        except (G.GovernanceError, OSError, ValueError, TypeError):
            continue
        if _task_disabled(state):
            continue
        closure = state.get("closure") or {}
        if closure.get("closed"):
            phase = "CLOSED"
            terminal_at = _parse_time(str(closure.get("closed_at") or ""))
            reason = ""
        else:
            try:
                cont = G.continuation(state)
            except Exception:  # noqa: BLE001 - Capture 提示不是状态权威，异常时跳过
                continue
            if str(cont.get("phase") or "") != "BLOCKED":
                continue
            phase = "BLOCKED"
            terminal_at = _parse_time(str(state.get("updated") or ""))
            reason = str(cont.get("reason") or "")
        bound_at = _session_bound_at(task_dir, session)
        # 绑定前就已终止的任务不属于本会话的成果，不要求它补 Capture。
        if bound_at and terminal_at and terminal_at < bound_at - 60:
            continue
        fingerprint = _capture_fingerprint(state, phase)
        ack = _read_capture_ack(task_dir)
        if (str(ack.get("schema") or "") == CAPTURE_ACK_SCHEMA
                and str(ack.get("fingerprint") or "") == fingerprint
                and str(ack.get("status") or "") in CAPTURE_STATUSES):
            continue
        targets.append({
            "task_id": str(state.get("task_id") or name),
            "task_dir": task_dir,
            "state_path": path,
            "phase": phase,
            "verdict": str(closure.get("verdict") or ""),
            "reason": reason,
            "fingerprint": fingerprint,
            "updated": str(state.get("updated") or ""),
        })
    targets.sort(key=lambda row: _parse_time(row["updated"]), reverse=True)
    return targets


def _capture_text(row: dict, *, root: str, total: int = 1) -> str:
    """Stop 阶段的一次性 Capture 提示：只提出评估与回执要求，不伪造结论。"""
    engine = os.path.join(HERE, "context_engine.py")
    guard = os.path.join(HERE, "copilot_stop_guard.py")
    state = shlex.quote(row["state_path"])
    task_dir = shlex.quote(row["task_dir"])
    phase_text = ("任务已收口" if row["phase"] == "CLOSED"
                  else "任务处于真实阻塞（不是完成）")
    verdict = f" · verdict {row['verdict']}" if row["verdict"] else ""
    lines = [
        "<copilot-capture-required>",
        f"{phase_text}（本地状态只读判定，不是新的完成证明）：{row['task_id']}"
        f"{verdict} · 回执键 {row['fingerprint']}",
        "本轮 Stop 不结束，因为还欠一次【Capture 评估】；不是继续开发，也不改变任务状态。",
        "1) 只沉淀已验证、可复用、跨会话有价值的内容；过程日志、未验证推测、"
        "一次性状态不写。",
        "2) 项目 Memory：仅当结论会影响后续会话时，更新 `MEMORY.md` 指针 + 同目录"
        "卡片（一事实一卡，简短）。",
        "3) Vault：先生成候选草稿（只写任务目录，不写正式区）：",
        f"   python3 -B {shlex.quote(engine)} capture --workspace {shlex.quote(root)}"
        f" --state {state} --keywords '<词1|词2>' --title '<标题>'",
        "   再按 knowledge-manager 的 Evaluate/Capture 处理候选；正式卡写入需用户授权，"
        "不得自行正式化。",
        "4) 去重：先查同主题既有卡，优先更新/纠错；冲突标注现场证据；敏感信息不写入。",
        "5) 完成后写回执（幂等键见上）：",
        f"   python3 -B {shlex.quote(guard)} capture-ack --task-dir {task_dir}"
        " --status done|skipped|failed --artifact '<路径>' --reason '<一句话>'",
        "   无沉淀价值 → status=skipped 并说明；评估失败 → failed，不得伪造 done。",
    ]
    if row["phase"] == "BLOCKED":
        lines.insert(3, "   阻塞任务只沉淀原因、解除条件与可复用教训；不声称已完成。")
    if total > 1:
        lines.append(f"- 另有 {total - 1} 个本会话终止任务待评估；本次先处理这一个。")
    lines.append("</copilot-capture-required>")
    text = "\n".join(lines)
    if len(text) <= CAPTURE_PROMPT_LIMIT:
        return text
    return text[:CAPTURE_PROMPT_LIMIT - 16] + "\n...（已截断）"


def cmd_capture_ack(args) -> int:
    """写 Capture 回执：幂等键绑定任务当前终止版本；不改任务状态。"""
    task_dir = os.path.abspath(args.task_dir)
    state_path = os.path.join(task_dir, "state.json")
    G = _governance()
    try:
        state = G.load_state(state_path)
    except (G.GovernanceError, OSError, ValueError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False))
        return 2
    closure = state.get("closure") or {}
    phase = "CLOSED" if closure.get("closed") else "BLOCKED"
    status = str(args.status or "").strip().lower()
    if status not in CAPTURE_STATUSES:
        print(json.dumps({"ok": False,
                          "error": "status 必须是 done|skipped|failed"},
                         ensure_ascii=False))
        return 2
    payload = {
        "schema": CAPTURE_ACK_SCHEMA,
        "task_id": str(state.get("task_id") or os.path.basename(task_dir)),
        "trigger": phase,
        "fingerprint": _capture_fingerprint(state, phase),
        "status": status,
        "artifact": str(args.artifact or ""),
        "reason": str(args.reason or ""),
        "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    path = os.path.join(task_dir, CAPTURE_ACK_FILE)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
        os.replace(tmp, path)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, **payload}, ensure_ascii=False))
    return 0


def _unmet_criteria(state: dict) -> list[str]:
    """未闭合完成条件（只读，用于恢复快照；不改写条件状态）。"""
    criteria = (state.get("contract") or {}).get("criteria") or []
    return [str(item.get("criterion_id") or "") for item in criteria
            if isinstance(item, dict)
            and str(item.get("status") or "") != "met"
            and str(item.get("criterion_id") or "")]


def _open_blocks(state: dict) -> list[dict]:
    """未解除阻塞（只读）：恢复/提示时给出原因与所需条件，便于用户补齐授权。"""
    out: list[dict] = []
    for block in state.get("blocks") or []:
        if not isinstance(block, dict) or block.get("resolved_at"):
            continue
        out.append({
            "id": str(block.get("id") or block.get("block_id") or ""),
            "reason": str(block.get("reason") or ""),
            "needs": str(block.get("needs") or block.get("need") or ""),
            "work_items": [str(item) for item in block.get("work_items") or []
                           if str(item or "").strip()],
            "criteria": [str(item) for item in block.get("criteria") or []
                         if str(item or "").strip()],
            "scope": str(block.get("scope") or ""),
        })
    return out


def _inbox():
    try:
        import copilot_inbox  # 同目录模块；无网络依赖
        return copilot_inbox
    except Exception:  # noqa: BLE001 - 收件箱可选，缺失不阻断钩子
        return None


def _pending_inputs(task_dir: str, state: dict) -> list[dict]:
    """未处置的用户输入（只读投影）；模块缺失或解析失败返回空列表。"""
    path = os.path.join(task_dir, "state.json")
    module = _inbox()
    if module is None:
        return []
    try:
        if not os.path.isfile(module.inbox_path(path)):
            return []
        rows = module.pending(path)
    except Exception:  # noqa: BLE001 - 钩子高频路径不得因收件箱异常 fail-closed
        return []
    return [{
        "input_id": str(row.get("input_id") or ""),
        "at": str(row.get("at") or ""),
        "quote": module.quote(str(row.get("text") or ""), 200),
        "actionable": bool(row.get("actionable")),
        "session": str(row.get("session") or ""),
    } for row in rows if str(row.get("input_id") or "")]


def collect(root: str, *, session: str = "",
            include_open: bool = False, include_pending: bool = False,
            stats: dict | None = None,
            ) -> tuple[list[dict], list[dict]]:
    """返回 (要求续跑的任务, 异常)。

    任务是否“要求续跑”只由 Copilot 的本地判定决定；这里的会话绑定只决定
    本会话是否为该任务的负责方。未绑定（旧任务）与其它会话的任务不拦截。

    `include_open=True` 额外纳入“没有续跑动作但仍有未解除阻塞”的任务（BLOCKED），
    用于恢复提示与用户回合提示；不改变 Stop 的拦截口径。

    `include_pending=True` 额外纳入“没有续跑动作但有未处置且可处置的用户输入”的
    任务：Stop 必须先把用户刚给出的授权/决策落地（`input --consume/--dismiss`），
    否则“用户说继续”会在回合结束时被静默丢弃。

    `stats` 可选：调用方传入空字典时回填按会话过滤时的绑定计数
    （`bound`/`corrupt`/`others`），用于在不读其它任务状态的前提下给出
    “另有其它会话任务”的提示。
    """
    rows: list[dict] = []
    anomalies: list[dict] = []
    counts = stats if isinstance(stats, dict) else None
    base = os.path.join(root, TASKS_DIR)
    try:
        names = sorted(os.listdir(base))
    except OSError as exc:
        anomalies.append({"kind": "tasks-dir", "path": base,
                          "detail": f"{type(exc).__name__}: {exc}"})
        return rows, anomalies
    for name in names:
        task_dir = os.path.join(base, name)
        if not os.path.isdir(task_dir):
            continue
        path = os.path.join(task_dir, "state.json")
        # 先判归属再读 state：会话模式下，不能归属本会话的任务根本不参与判定。
        # 否则其它会话/旧任务的 state 损坏会被当成本工作区的异常，误拦所有会话；
        # 同时省掉无关任务的 state 解析与合同校验开销（Stop 每次都会跑）。
        # 归属读取必须在“守卫关闭/状态缺失”跳过之前完成：这两类任务不产出行，
        # 但绑定事实仍成立；若先跳过，`has_binding` 会漏掉它们，全量回退后用户
        # 原话就可能被写到无关的未绑定任务（复核发现的残余误归属路径）。
        ids, bind_error = _recorded_sessions(task_dir)
        if bind_error:
            # 绑定文件坏了，无法证明该任务属于谁：按本会话负责处理（fail-closed），
            # 同时把修复命令给出来，而不是悄悄跳过这条任务。
            binding = "corrupt"
        elif not ids:
            binding = "unbound"
        elif session and session in ids:
            binding = "bound"
        elif not session:
            binding = "unknown-session"
        else:
            binding = "foreign"
        if not os.path.isfile(path) or os.path.exists(
                os.path.join(task_dir, OFF_MARKER)):
            # 守卫关闭或状态缺失：不产出候选行，也（与既有语义一致）不计入
            # “其它会话任务”披露；但只按已证明的归属记 bound/corrupt，供调用方
            # 判断是否允许回退到未绑定候选。
            if (counts is not None and session
                    and binding in ("bound", "corrupt")):
                counts["corrupt" if binding == "corrupt" else "bound"] = \
                    int(counts.get("corrupt" if binding == "corrupt"
                                   else "bound") or 0) + 1
            continue
        if session and binding not in ("bound", "corrupt"):
            if counts is not None:
                counts["others"] = int(counts.get("others") or 0) + 1
            continue
        if counts is not None:
            counts["corrupt" if binding == "corrupt" else "bound"] = \
                int(counts.get("corrupt" if binding == "corrupt" else "bound")
                    or 0) + 1
        if bind_error:
            anomalies.append({"kind": "binding", "task_id": name,
                              "task_dir": task_dir, "state_path": path,
                              "binding": binding, "detail": bind_error})
        G = _governance()
        try:
            state = G.load_state(path)
        except (G.GovernanceError, OSError, ValueError, TypeError) as exc:
            anomalies.append({"kind": "state", "task_id": name,
                              "task_dir": task_dir, "state_path": path,
                              "binding": binding,
                              "detail": f"{type(exc).__name__}: {exc}"})
            continue
        if (counts is not None and binding == "bound"
                and (state.get("closure") or {}).get("closed")):
            # 只统计“已确认属于本会话且已收口”的任务：用于判断无候选行时
            # 是否还需要全量回退（见 cmd_user_prompt）。读取状态失败不计入，
            # 因此异常任务仍走回退，不会被静默略过。
            counts["bound_closed"] = int(counts.get("bound_closed") or 0) + 1
        if _task_disabled(state):
            continue
        try:
            # `G.continuation(state)` 内部先跑一次完整 evaluate，而 evaluate 尾部
            # 又会算一遍 continuation（实测 78 个任务 = eval 78 / cont 156）。
            # 直接取 evaluate 的结果：语义等价，少一遍重复计算。
            cont = G.evaluate(state).get("continuation") or {}
        except Exception as exc:  # noqa: BLE001 - 任何异常都不能变成静默放行
            anomalies.append({"kind": "evaluate", "task_id": name,
                              "task_dir": task_dir, "state_path": path,
                              "binding": binding,
                              "detail": f"{type(exc).__name__}: {exc}"})
            continue
        if not cont.get("required"):
            # BLOCKED 只在显式要求提示时纳入：Stop 不能因“等用户授权”反复续跑。
            # 但如果本任务有未处置的用户输入（用户刚给出批准/条件），必须纳入：
            # 这正是“用户说继续，回合却直接结束”的断点。
            blocks = _open_blocks(state)
            pending_inputs = _pending_inputs(task_dir, state)
            actionable_inputs = [row for row in pending_inputs if row.get("actionable")]
            if not ((include_open and blocks)
                    or (include_pending and actionable_inputs)):
                continue
        else:
            pending_inputs = _pending_inputs(task_dir, state)
            actionable_inputs = [row for row in pending_inputs if row.get("actionable")]
        rows.append({
            "task_id": str(state.get("task_id") or name),
            "task_dir": task_dir,
            "state_path": path,
            "phase": cont.get("phase"),
            "action": cont.get("action"),
            "required": bool(cont.get("required")),
            "reason": cont.get("reason") or "",
            "executable": list(cont.get("executable") or []),
            "derivable": list(cont.get("derivable") or []),
            "blocked_items": list(cont.get("blocked_items") or []),
            "unattributed_criteria": list(cont.get("unattributed_criteria") or []),
            "unmet_criteria": _unmet_criteria(state),
            "blocks": _open_blocks(state),
            "cognition": _cognition_brief(state),
            "pending_inputs": pending_inputs,
            "actionable_inputs": actionable_inputs,
            "next_command": cont.get("next_command") or "",
            "updated": str(state.get("updated") or ""),
            "binding": binding,
            "sessions": sorted(ids),
        })
    rows.sort(key=lambda row: _parse_time(row["updated"]), reverse=True)
    return rows, anomalies


def _binding_note(row: dict) -> str:
    if row["binding"] == "bound":
        return "本会话"
    if row["binding"] == "corrupt":
        return "绑定文件损坏，无法核对归属（fail-closed 拦截）；修好或 disable 后重试"
    if row["binding"] == "unknown-session":
        return "会话标识不可用，无法核对归属（仅唯一候选任务时按本会话处理）"
    return "未绑定"


def _resume_command(row: dict) -> str:
    """可原样粘贴的续接命令：用满自动续跑后由用户在新回合执行。"""
    script = os.path.join(HERE, "copilot_auto.py")
    return (f"python3 -B {shlex.quote(script)} drive --state "
            f"{shlex.quote(row['state_path'])}")


def _input_commands(row: dict) -> list[str]:
    """处置未决用户输入的可执行命令（consume / dismiss）。"""
    dispatch = os.path.join(HERE, "copilot_dispatch.py")
    base = f"python3 -B {shlex.quote(dispatch)} input --state {shlex.quote(row['state_path'])}"
    lines: list[str] = []
    for item in row.get("actionable_inputs") or []:
        iid = item.get("input_id") or "U?"
        lines.append(f"{base} --consume {iid} --block-id <B...> --reason \"<用户原话满足了哪条 needs>\"")
        lines.append(f"{base} --dismiss {iid} --reason \"<与任务无关/不构成授权>\"")
    return lines


def _input_block_text(row: dict) -> str:
    """Stop 拦截文本：用户输入尚未落地，先处置再续跑。

    这是 v9.13 的核心修复。此前 BLOCKED 任务的 `continuation.required=False`，
    用户批准后模型可以直接结束回合，授权随上下文一起丢失。现在把“未处置的用户
    输入”本身作为拦截条件：要么用原话解除对应阻塞，要么显式标记与任务无关。
    """
    lines = [
        f"[COPILOT 用户输入待处置] 任务 {row['task_id']} 有未处置的用户输入：",
    ]
    ids = []
    for item in (row.get("actionable_inputs") or [])[:3]:
        ids.append(item.get("input_id") or "")
        lines.append(f"- {item.get('input_id') or 'U?'}（{item.get('at') or '-'}）："
                     f"{item.get('quote') or ''}")
    for block in (row.get("blocks") or [])[:3]:
        scope = "、".join(block.get("work_items") or block.get("criteria") or []) or "任务级"
        lines.append(f"- 待解除阻塞 {block.get('id') or '（未编号）'}（{scope}）："
                     f"需要 {block.get('needs') or '未写明'}")
    lines.append("- 必须用真实用户原话处置，不得推断授权：")
    for command in _input_commands(row)[:4]:
        lines.append("  " + command)
    lines.append("- 处置完（阻塞解除、工作项恢复可执行）再跑 drive 继续；"
                 "不要直接结束回合，也不要把“已理解”当成已执行。")
    if row.get("blocked_items"):
        lines.append("- 只解除被这条输入真正满足的阻塞；其它阻塞与工作项保持原状。")
    return _fit_lines(lines, REASON_LIMIT, "- 处置后用 drive 继续。")


def render(row: dict, *, total: int = 1, anomalies: list[dict] | None = None,
           continued: bool = False) -> str:
    lines = [
        f"[COPILOT 续跑守卫] 任务 {row['task_id']} 仍在 {row['phase']}："
        f"{row['reason'] or '仍有必须继续的工作'}",
        f"- 归属：{_binding_note(row)} · 宿主每回合最多接受 {MAX_CONTINUATIONS} 次自动"
        "续跑（硬编码、不可配置）；守卫拿不到已用/剩余次数，不声明“还剩几次”，也不"
        "断言这是最后一次。",
    ]
    detail = []
    if row["executable"]:
        detail.append("可执行：" + "、".join(row["executable"]))
    if row["derivable"]:
        detail.append("可派生：" + "、".join(row["derivable"]))
    if detail:
        lines.append(f"- 下一步动作：{row['action']}（" + "；".join(detail) + "）")
    if row["unattributed_criteria"]:
        lines.append("- 未归属完成条件：" + "、".join(row["unattributed_criteria"])
                     + "；若确由已阻塞工作项承载，先用 block --work-item ... "
                       "--criterion ... 归属")
    for block in row.get("blocks") or []:
        # 续跑原因是单次注入（不是逐回合），可以给更长的正文；但仍封顶，
        # 避免一条超长事故描述把后面的停止条件挤出宿主 4000 字上限。
        lines.append("- " + _block_line(block, reason_limit=600, needs_limit=200))
    if row.get("actionable_inputs"):
        lines.append("- 另有未处置的用户输入："
                     + "、".join(str(item.get("input_id") or "")
                                for item in row["actionable_inputs"])
                     + "；若它满足某条阻塞的解除条件，先用 `input --consume` 落地再继续。")
    if row["next_command"]:
        lines.append("- 下一步命令：" + row["next_command"].replace(
            "<state>", row["state_path"]))
    lines.append("- 可原样粘贴的续接命令：" + _resume_command(row)
                 + "（自动续跑用满后由用户在新回合执行）")
    if total > 1:
        lines.append(f"- 本工作区还有 {total - 1} 个任务同时要求续跑；先处理最近更新的这个。")
    if anomalies:
        lines.append(f"- 另有 {len(anomalies)} 处状态异常；先按 fix 提示处理，"
                     "不得忽略，也不得伪造 PASS。")
    for item in (anomalies or [])[:1]:
        where = item.get("state_path") or item.get("path") or ""
        lines.append(f"- 异常（{item['kind']}）：{item.get('task_id') or ''} {item['detail']}".strip())
        if where:
            lines.append(f"  fix：检查/恢复 {where}；该任务已废弃则执行 "
                         f"disable --state {where} --reason \"<原因>\"")
    lines.append("- 现在就用工具执行，优先完成一个最小可验证工作单元（一个工作项或一条"
                 "完成条件）：领取 → 实施改动 → 跑定向测试 → 登记证据并 criterion met "
                 "→ 再跑 drive 重新求值。不要用只读核对、重复计划或长篇说明代替实际进展。")
    lines.append("- 每次续跑结束前必须落盘：进展与结论用 record/report 写入，证据先 "
                 "evidence --add 再引用，未完成工作项保留 pending/blocked 并写明原因；"
                 "新回合先 status --json 核实，只继续真正未完成的部分，不重做已完成工作、"
                 "不覆盖既有证据。")
    lines.append("- 阶段报告、计划、只给命令不执行、单个工具失败、子代理返回 PARTIAL "
                 "都不是终点；工具失败先分析原因并换一条合法路径，无进展按 AUTO-REPLAN "
                 "换路线，不得降低验收标准。")
    lines.append("- 停下来的条件只有两个：PASS 收口，或剩余工作全部真实 BLOCKED（每条有 "
                 "reason/needs）。不得为结束回合把 PARTIAL 改写成 BLOCKED 或 PASS 来规避"
                 "续跑上限：改状态规避等同于伪造结论，PASS 只在 G1–G3 通过后由收口产生；"
                 "需要用户授权/决策时先 block 该工作项再 drive。")
    if continued:
        lines.append("- 本回合 Stop 已被强制续跑过至少一次；剩余次数未知，不要假设还有"
                     "机会，也不要假设这就是最后一次。请立即执行，不要重复输出计划。")
    lines.append("- 用户明确要求停止或紧急退出：先执行 disable（--state/--workspace 加 "
                 "--reason \"用户原话\"）再如实报告；守卫不应覆盖用户的明确决定。")
    text = "\n".join(lines)
    return text if len(text) <= REASON_LIMIT else text[:REASON_LIMIT - 20] + "\n...（已截断）"


def _anomaly_reason(anomalies: list[dict]) -> str:
    head = anomalies[0]
    where = head.get("state_path") or head.get("path") or ""
    lines = [
        "[COPILOT 续跑守卫] 无法确认任务是否还有可执行工作，本次不放行（fail-closed）：",
        f"- 异常（{head['kind']}）：{head.get('task_id') or ''} {head['detail']}".strip(),
    ]
    if where:
        lines.append(f"- fix：检查并恢复 {where}")
        lines.append(f"- 若该任务已废弃：disable --state {where} --reason \"<原因>\"")
    lines.append("- 若整个工作区都有问题：disable --workspace <工作区> --reason \"<原因>\"")
    lines.append(f"- 共 {len(anomalies)} 处异常；这不是任务完成，也不代表 PASS。")
    text = "\n".join(lines)
    return text if len(text) <= REASON_LIMIT else text[:REASON_LIMIT - 20] + "\n...（已截断）"


def _log(exit_code: int, root: str, task_id: str = "", note: str = "",
         session: str = "") -> None:
    """可选调试日志（COPILOT_STOP_GUARD_LOG）：记录每次判定，默认不写任何文件。"""
    path = str(os.environ.get("COPILOT_STOP_GUARD_LOG", "")).strip()
    if not path:
        return
    row = {
        "at": datetime.now(timezone.utc).isoformat(),
        "exit": exit_code,
        "root": root,
        "task_id": task_id,
        "session": session,
        "note": note,
    }
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _block(text: str) -> int:
    # 退出码 2：ZCode 取 stderr 作为继续原因；stdout 必须保持非 JSON 文本。
    sys.stderr.write(text + "\n")
    return 2


def cmd_check() -> int:
    """Stop 钩子入口：钩子契约只有 0/2，任何内部异常都按 fail-closed 返回 2。"""
    try:
        return _check()
    except Exception as exc:  # noqa: BLE001 - traceback + 退出码 1 会破坏 0/2 契约
        _log(2, "", note=f"internal-error:{type(exc).__name__}")
        return _block(
            "[COPILOT 续跑守卫] 内部异常，本次不放行（fail-closed）：\n"
            f"- {type(exc).__name__}: {exc}\n"
            "- fix：检查 .copilot-tasks 下的状态与绑定文件；确认无误后重试。\n"
            "- 临时退出：COPILOT_STOP_GUARD=0 或创建 .copilot-tasks/.stop-guard-off"
        )


def _check() -> int:
    if _env_off():
        _log(0, "", note="env-off")
        return 0
    payload, payload_error = _read_payload()
    if payload_error:
        _log(2, "", note="payload-error")
        return _block(
            "[COPILOT 续跑守卫] 钩子输入异常，无法判定任务状态，本次不放行：\n"
            f"- {payload_error}\n"
            "- fix：检查 Stop 钩子配置（命令必须是 copilot_stop_guard.py，"
            "且 stdin 由宿主提供）\n"
            "- 临时退出：COPILOT_STOP_GUARD=0 或创建 .copilot-tasks/.stop-guard-off"
        )
    session = _session_from(payload)
    continued = bool(payload.get("stop_hook_active"))
    start = _cwd_from_payload(payload)
    root = find_tasks_root(start)
    if not root:
        _log(0, start, note="no-tasks-dir", session=session)
        return 0
    base = os.path.join(root, TASKS_DIR)
    if os.path.exists(os.path.join(base, OFF_MARKER)):
        _log(0, root, note="marker-off", session=session)
        return 0
    rows, anomalies = collect(root, session=session, include_pending=True)

    # 评审优化接线：提示词里的“必须”接通不了控制流，这里把它接到 Stop 上。
    # 未核销就反复阻断（上限 REVIEW_OPT_NUDGE_MAX）；已由真实主模型义务核销则清除。
    pending = _review_opt_pending(root, session) if session else None
    if pending:
        if _review_opt_settled(root, rows, session,
                               not_before=_review_opt_ts(pending.get("at"))):
            _review_opt_clear(root, session)
        else:
            nudges = int(pending.get("nudges") or 0)
            if nudges < REVIEW_OPT_NUDGE_MAX:
                pending["nudges"] = nudges + 1
                try:
                    with open(_review_opt_pending_path(root, session), "w",
                              encoding="utf-8") as fh:
                        json.dump(pending, fh, ensure_ascii=False, indent=2)
                except OSError:
                    pass
                _log(2, root, note="review-opt-nudge", session=session)
                return _block(_review_opt_nudge_text(pending))
            # 提醒用尽：放行但保留标记，事实留给审计；下一次用户原话命中会重新计数。

    if session:
        enforced = [row for row in rows if row["binding"] in ("bound", "corrupt")]
        input_rows = [row for row in enforced if row.get("actionable_inputs")]
        cont_rows = [row for row in enforced if row.get("required")]
        if input_rows:
            # 用户刚给出批准/授权/条件：先把原话落地，再判断是否续跑。这是把
            # “用户说继续 → 回合结束 → 授权丢失”接通的机械环节。
            _log(2, root, task_id=input_rows[0]["task_id"], session=session,
                 note=f"input-pending:{len(input_rows)}")
            return _block(_input_block_text(input_rows[0]))
        if not cont_rows:
            # 没有本会话负责的续跑任务：不拦截。其它会话/旧任务的责任不转嫁给
            # 当前会话，否则旧任务会永久堵住工作区。
            if anomalies:
                _log(2, root, note="anomaly", session=session)
                return _block(_anomaly_reason(anomalies))
            targets = _capture_targets(root, session)
            if targets:
                _log(2, root, task_id=targets[0]["task_id"], session=session,
                     note=f"capture-required:{targets[0]['phase']}:{len(targets)}")
                return _block(_capture_text(targets[0], root=root,
                                            total=len(targets)))
            _log(0, root, note=f"out-of-scope:{len(rows)}", session=session)
            return 0
        enforced = cont_rows
    else:
        # 手工调用或宿主未提供会话标识：无法判定归属。只有“恰好一个候选任务”时才
        # 安全回退；多个任务时不替任一会话选人——按“最近更新”选等于替别人的任务
        # 强制续跑，也不把别人的状态异常当成本会话的责任。
        input_rows = [row for row in rows if row.get("actionable_inputs")]
        if len(rows) > 1:
            note = f"ambiguous-no-session:{len(rows)}:anomalies={len(anomalies)}"
            if anomalies:
                # 不选任务，但状态异常本身无法归给某个会话，仍 fail-closed。
                _log(2, root, note=note, session="")
                return _block(_anomaly_reason(anomalies))
            if len(input_rows) == 1:
                _log(2, root, task_id=input_rows[0]["task_id"], session="",
                     note="input-pending")
                return _block(_input_block_text(input_rows[0]))
            _log(0, root, note=note, session="")
            return 0
        enforced = rows[:1]
        if not enforced:
            if anomalies:
                _log(2, root, note="anomaly", session="")
                return _block(_anomaly_reason(anomalies))
            _log(0, root, note="no-continuation", session="")
            return 0
        if enforced[0].get("actionable_inputs") and not enforced[0].get("required"):
            _log(2, root, task_id=enforced[0]["task_id"], session="",
                 note="input-pending")
            return _block(_input_block_text(enforced[0]))
        _log(2, root, task_id=enforced[0]["task_id"], session="",
             note=f"{enforced[0]['phase']}/{enforced[0]['action']}"
                  f"/{enforced[0]['binding']}")
        return _block(render(enforced[0], total=len(rows), anomalies=anomalies,
                             continued=continued))
    _log(2, root, task_id=enforced[0]["task_id"], session=session,
         note=f"{enforced[0]['phase']}/{enforced[0]['action']}"
              f"/{enforced[0]['binding']}")
    return _block(render(enforced[0], total=len(enforced), anomalies=anomalies,
                         continued=continued))


def _project_context(root: str, row: dict) -> list[str]:
    """恢复快照里的项目现场片段：只读、确定、可失败省略。

    原生 Memory 每轮注入只发生在主会话启动时；compaction/resume 之后会话容易只剩
    任务状态而丢失“这是哪个项目、基线是什么、记忆在哪”。这里用 Context Engine 的
    只读定位补齐这三点，并给出召回/交接命令。任何异常都返回空列表：恢复注入的
    可用性优先于附加信息，不得因为缺少上下文模块而阻断会话启动。
    """
    try:
        import context_engine as CE  # 同目录模块，惰性导入
    except Exception:  # noqa: BLE001 - 可选能力
        return []
    try:
        # SessionStart 钩子有 10s 超时：单次 git 调用收紧到 1s，最坏 4s 仍留足余量。
        info = CE.resolve(root, cwd=root, git_timeout=1.0)
    except Exception:  # noqa: BLE001 - 可选能力
        return []
    lines: list[str] = []
    git = info.get("git") or {}
    if git.get("available"):
        head = (git.get("head") or "")[:12] or "未知"
        dirty, untracked = git.get("dirty"), git.get("untracked")
        if dirty is None or untracked is None:
            state = "未知"  # git status 失败不是 clean
        else:
            state = "clean" if not dirty and not untracked else f"已修改 {dirty} · 未跟踪 {untracked}"
        lines.append(f"- 项目现场：{info['project']['root']} · "
                     f"{git.get('branch') or '未知'}@{head} · 工作区 {state}")
    entries = [m for m in info.get("memory") or [] if m.get("role") == "root"]
    memory = next((m for m in entries if m.get("stable")), {})
    if memory.get("status") == "available":
        mem_text = (f"available（索引 {memory.get('index_lines') or 0} 行 / "
                    f"{memory.get('index_pointers') or 0} 条指针）")
    elif memory.get("status"):
        mem_text = f"{memory.get('status')}（不是零命中）"
    elif any(m.get("status") == "unreadable" for m in entries):
        mem_text = "unreadable（不是 absent）"
    else:
        mem_text = "absent（不是零命中）"
    vault_text = (info.get("vault") or {}).get("status") or "未知"
    lines.append(f"- 原生 Memory：{mem_text} · Vault：{vault_text}")
    engine = os.path.join(HERE, "context_engine.py")
    state_path = shlex.quote(row["state_path"])
    lines.append("- 历史召回（确定性）：python3 -B " + shlex.quote(engine)
                 + f" recall --workspace {shlex.quote(info['project']['root'])}"
                 " --keywords '词1|词2' --state " + state_path)
    lines.append("- 子 Agent 交接包：python3 -B " + shlex.quote(engine)
                 + " pack --state " + state_path
                 + " --target subagent --out "
                 + shlex.quote(os.path.join(row["task_dir"], "context", "subagent-pack.md")))
    kept: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > CONTEXT_HINT_MAX:
            break
        kept.append(line)
        used += len(line) + 1
    return kept


def _shorten(text: object, limit: int) -> str:
    """把单段文本压到 limit 字符以内；尾部用省略号表示“完整内容在 state/status 里”。"""
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:max(limit - 1, 1)].rstrip() + "…"


COGNITION_BRIEF_JUDGMENT_LIMIT = 200
COGNITION_BRIEF_AGENDA_LIMIT = 2


def _cognition_brief(state: dict) -> dict:
    """最近一次已完成的认知判断与未处理议程（只读、有界）。

    恢复会话最容易被丢掉的是“上一轮已经判断过什么”：重新推理会浪费调用、甚至
    推翻仍然成立的结论。这里只取最近一条 completed CONSULT/PLAN 的核心判断、
    采纳结论与至多两条议程，并标注“可能已过时，需按现场核对”；不写状态、不构成
    授权、完成证明或新的工作项。
    """
    calls = [item for item in state.get("cognition_calls") or []
             if isinstance(item, dict)
             and str(item.get("status") or "") == "completed"
             and str(item.get("mode") or "").upper() in ("CONSULT", "PLAN")
             and str(item.get("judgment") or "").strip()]
    if not calls:
        return {}
    latest = max(calls, key=lambda item: str(item.get("completed_at") or ""))
    judgment = str(latest.get("judgment") or "").strip()
    if not judgment:
        return {}
    agenda: list[dict] = []
    for entry in latest.get("agenda") or []:
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        agenda.append({"kind": str(entry.get("kind") or ""),
                       "text": str(entry.get("text") or "").strip()})
    acceptance = latest.get("acceptance")
    status = str((acceptance or {}).get("status") or "") \
        if isinstance(acceptance, dict) else ""
    return {
        "mode": str(latest.get("mode") or "").upper(),
        "stage": str(latest.get("stage") or ""),
        "completed_at": str(latest.get("completed_at") or ""),
        "judgment": judgment,
        "acceptance_status": status,
        "agenda": agenda[:COGNITION_BRIEF_AGENDA_LIMIT],
    }


def _block_line(block: dict, *, reason_limit: int = BLOCK_REASON_LIMIT,
                needs_limit: int = BLOCK_NEEDS_LIMIT) -> str:
    """一条阻塞的单行摘要：作用对象 + 原因 + 需要什么才能解除（两项都封顶）。"""
    scope = "、".join(block.get("work_items") or block.get("criteria") or []) or "任务级"
    return (f"阻塞 {block.get('id') or '（未编号）'}（{scope}）："
            f"{_shorten(block.get('reason') or '原因未记录', reason_limit)}；需要："
            f"{_shorten(block.get('needs') or '未写明', needs_limit)}")


def _row_open_line(row: dict, *, limit: int = ROW_LINE_LIMIT) -> str:
    """任务的一行现状：阶段 + 可执行下一步 + 未解除阻塞（原因/需要）。

    阻塞只展开第一条并给出其余条数：钩子注入的空间是每回合都要付的固定成本，
    逐条全文只会挤掉后面的行动指引；完整列表用 status/next 查看。
    """
    parts: list[str] = []
    if row["executable"]:
        parts.append("可执行 " + "、".join(row["executable"]))
    elif row["derivable"]:
        parts.append("可派生 " + "、".join(row["derivable"]))
    elif not row["blocks"] and not row.get("actionable_inputs"):
        parts.append(row["reason"] or "仍有未完成工作")
    if row.get("actionable_inputs"):
        parts.append("待处置用户输入 "
                     + "、".join(str(item.get("input_id") or "")
                                for item in row["actionable_inputs"]))
    if row["blocks"]:
        suffix = ""
        if len(row["blocks"]) > 1:
            suffix = f"（另有 {len(row['blocks']) - 1} 条阻塞，用 status 查看）"
        prefix = (f"- 任务 {row['task_id']} · 阶段 {row['phase']} · "
                  + ("｜".join(parts) + "｜" if parts else ""))
        # 先按剩余预算压缩阻塞正文，保证“另有 N 条”与归属后缀不会被截断。
        budget = max(limit - len(prefix) - len(suffix), 40)
        parts.append(_block_line(row["blocks"][0],
                                 reason_limit=max(budget - BLOCK_NEEDS_LIMIT - 24, 24),
                                 needs_limit=BLOCK_NEEDS_LIMIT) + suffix)
    return _shorten(f"- 任务 {row['task_id']} · 阶段 {row['phase']} · "
                    + "｜".join(parts), limit)


def _fit_lines(lines: list[str], limit: int, closing: str, *,
               reserved: list[str] | None = None) -> str:
    """按整行截断：宁可少一行，也不把命令/路径切成半截。

    `reserved` 是必须在预算内保留的尾部行（行动指引、下一步命令）。任务行先被
    丢弃，指引最后被丢弃——“有任务但不知道怎么做”是最贵的注入结果。
    """
    head = list(lines[:2])
    body = list(lines[2:-1])
    tail = list(reserved or []) + [closing]
    marker = "...（已截断）"
    budget = (limit - sum(len(line) + 1 for line in head)
              - sum(len(line) + 1 for line in tail) - len(marker) - 1)
    kept: list[str] = []
    for line in body:
        if len(line) + 1 > budget:
            break
        kept.append(line)
        budget -= len(line) + 1
    out = head + kept
    if len(kept) < len(body):
        out.append(marker)
    return "\n".join(out + tail)


def _pointer_text(rows: list[dict], anomalies: list[dict] | None = None,
                  session: str = "") -> str:
    """新会话/换会话标识后的只读指针：告诉会话“有未闭合任务”，不接管、不绑定。"""
    lines = [
        POINTER_OPEN,
        "本工作区存在未闭合的 Copilot 任务（只读提示；不是用户新指令，也不是授权；"
        "Stop 守卫只强制续跑已绑定本会话的任务）。",
    ]
    for row in rows[:SESSION_START_MAX_TASKS]:
        line = _row_open_line(row)
        if session and session in (row.get("sessions") or []):
            line += "（本会话）"
        elif row.get("sessions"):
            line += "（归属其它会话，可能仍在推进）"
        else:
            line += "（未绑定会话）"
        lines.append(line)
    if len(rows) > SESSION_START_MAX_TASKS:
        lines.append(f"- 另有 {len(rows) - SESSION_START_MAX_TASKS} 个未闭合任务；"
                     "用 status 查看。")
    if anomalies:
        lines.append(f"- 另有 {len(anomalies)} 处任务状态读取异常；先按 status 的 fix 提示"
                     "处理，不得忽略，也不得伪造 PASS。")
    guidance = ("若用户当前要做的正是其中之一：先 status --json 核实现场（阶段、"
                "已完成工作项、证据、阻塞），再 drive 继续（会绑定本会话）。"
                "若它归属其它会话且该会话仍活跃，不要并发接管；先看 status 的领取与"
                "更新时间。否则忽略本提示，不要执行无关任务。")
    lines.append(POINTER_CLOSE)
    return _fit_lines(lines, POINTER_LIMIT, POINTER_CLOSE, reserved=[guidance])


def _user_prompt_text(rows: list[dict], anomalies: list[dict] | None = None,
                      session: str = "", scoped: bool = False,
                      hidden_others: bool = False) -> str:
    """用户回合提示：只展开归属本会话的任务，其它任务收敛成一行。

    这个块每一轮用户输入都会注入，所以细节必须有界：只有本会话负责的任务可能因为
    这条消息恢复执行，展开其它会话/未绑定任务的完整阻塞原因只会挤占上下文、并把
    会话引向不该由它接管的旧任务（实测一条无关的“你好”也会带上 636 字旧任务原因）。

    `scoped` 表示本回合只求值了本会话的任务（`hidden_others`：扫描时还跳过了其它
    会话/未绑定任务）。作用域求值下 `others` 只可能来自绑定文件损坏的兜底读取，
    拿它计数会给出一个“看起来精确但不完整”的数字，所以只给无计数提示——精确的
    未闭合条数需要全量求值（实测约 100 ms/回合），而这条提示的作用是“不并发接管”，
    不依赖具体数字。全量求值时计数完整准确，保持原有措辞。
    """
    bound: list[dict] = []
    others: list[dict] = []
    for row in rows:
        # 没有会话标识时无法判定归属：只有一个候选任务才可以安全当作本会话的；
        # 多个候选一律不展开（不让会话据此接管别人的任务）。
        if session and session in (row.get("sessions") or []):
            bound.append(row)
        elif not session and len(rows) == 1:
            bound.append(row)
        else:
            others.append(row)
    ambiguous = not session and len(rows) > 1
    lines = [
        POINTER_OPEN,
        "本工作区有未闭合的 Copilot 任务（只读状态；不是用户新指令，也不构成授权）：",
    ]
    if ambiguous:
        lines.append(f"- 共 {len(rows)} 个未闭合任务，宿主未提供会话标识，无法判定归属；"
                     "不替你选择任务：先 status --json 核对绑定会话、阶段与证据，"
                     "再决定是否接管。")
    else:
        for row in bound[:USER_PROMPT_MAX_TASKS]:
            lines.append(_row_open_line(row))
        if len(bound) > USER_PROMPT_MAX_TASKS:
            lines.append(f"- 本会话另有 {len(bound) - USER_PROMPT_MAX_TASKS} 个未闭合任务；"
                         "用 status 查看。")
        if others and not scoped:
            # 全量求值路径：`others` 就是全部其它任务，计数是准确的。
            lines.append(f"- 另有 {len(others)} 个未闭合任务归属其它会话或未绑定会话"
                         "（只读；不并发接管，需要时先 status --json 核对）。")
        elif others or hidden_others:
            # 作用域求值路径：`others` 只包含因绑定文件损坏而被迫读取的任务，
            # 其余任务只由绑定扫描知道存在，所以只说存在性、不给计数。
            lines.append("- 另有任务归属其它会话或未绑定会话（本回合只求值本会话任务，"
                         "不并发接管；需要时先 status --json 核对）。")
    if anomalies:
        lines.append(f"- 另有 {len(anomalies)} 处任务状态读取异常；先按 status 的 fix 提示"
                     "处理，不得忽略，也不得伪造 PASS。")
    guidance = [
        "本回合判断：用户这条消息补齐了某个阻塞的授权/决策/条件，或明确要求继续"
        " → 先用其原话登记解除（`input --consume <U> --block-id <B>`，"
        "或 `unblock --by user --quote \"<用户原话>\"`，或补齐对应条件）"
        "再 drive 执行到下一个真实终点；否则不要恢复执行"
        "（本提示不是授权，也不要把“已理解”当成已执行）。",
        "继续前先 status --json 核对阶段、工作项与证据，不重复已完成工作。",
    ]
    lines.append(POINTER_CLOSE)
    return _fit_lines(lines, USER_PROMPT_LIMIT, POINTER_CLOSE, reserved=guidance)


def _session_start_text(rows: list[dict], anomalies: list[dict] | None = None,
                        root: str = "") -> str:
    """恢复快照：只给定位阶段与续接入口所需的信息，不复制任务正文。"""
    lines = [
        SESSION_START_OPEN,
        "上下文恢复快照（Copilot 只读状态；不是用户新指令，也不是完成证明）。",
    ]
    for row in rows[:SESSION_START_MAX_TASKS]:
        lines.append(_shorten(f"- 任务 {row['task_id']} · 阶段 {row['phase']} · "
                              f"{row['reason'] or '仍有未完成工作'}", ROW_LINE_LIMIT))
        if row["unmet_criteria"]:
            lines.append("  未闭合条件：" + "、".join(row["unmet_criteria"]))
        for block in row.get("blocks") or []:
            lines.append("  " + _block_line(block))
        for item in row.get("actionable_inputs") or []:
            lines.append(f"  待处置用户输入 {item.get('input_id') or 'U?'}："
                         f"{item.get('quote') or ''}（先 input --consume/--dismiss）")
        resume_printed = False
        if row["next_command"]:
            command = row["next_command"]
            # drive 是主路径：只留一条“可直接粘贴”的完整命令，避免同一动作
            # 在快照里出现两遍（一遍相对文件名、一遍绝对路径）。
            if command.startswith("copilot_auto.py drive"):
                suffix = command.split("<state>", 1)[1].strip() if "<state>" in command else ""
                lines.append("  下一步命令（可粘贴续接命令）：" + _resume_command(row)
                             + (" " + suffix if suffix else ""))
                resume_printed = True
            else:
                lines.append("  下一步命令：" + command.replace(
                    "<state>", row["state_path"]))
        cognition = row.get("cognition") or {}
        if cognition:
            stamp = str(cognition.get("completed_at") or "")[:16]
            tag = "/".join(part for part in (cognition.get("mode"),
                                             cognition.get("stage")) if part)
            accepted = str(cognition.get("acceptance_status") or "")
            lines.append(
                f"  最近认知判断（{tag}{' ' + stamp if stamp else ''}"
                f"{' · 采纳 ' + accepted if accepted else ''}；可能已过时，"
                "按现场核对）："
                + _shorten(cognition.get("judgment"),
                           COGNITION_BRIEF_JUDGMENT_LIMIT))
            for entry in cognition.get("agenda") or []:
                lines.append("  认知议程（advisory，不是工作项）："
                             f"[{entry.get('kind') or '-'}] "
                             + _shorten(entry.get("text"), 160))
        if not resume_printed:
            lines.append("  可粘贴续接命令：" + _resume_command(row))
    if rows and root:
        lines.extend(_project_context(root, rows[0]))
    if len(rows) > SESSION_START_MAX_TASKS:
        lines.append(f"- 另有 {len(rows) - SESSION_START_MAX_TASKS} 个本会话任务要求续跑；"
                     "用 status 查看。")
    if anomalies:
        lines.append(f"- 另有 {len(anomalies)} 处任务状态读取异常；先按 status 的 fix 提示"
                     "处理，不得忽略，也不得伪造 PASS。")
    guidance = ["先核对现场（阶段、已完成工作项与证据）再继续；已完成工作与已登记证据"
                "直接复用，不重做、不重复读取。"]
    lines.append(SESSION_START_CLOSE)
    return _fit_lines(lines, SESSION_START_LIMIT, SESSION_START_CLOSE,
                      reserved=guidance)


def _recall_snapshot(session: str, root: str) -> str:
    """resume/compact 时重放本会话已召回的精简结论，不重新检索。"""
    try:
        import prompt_recall as PR
    except Exception:  # noqa: BLE001 - 可选能力
        return ""
    try:
        lines = PR.session_recall_lines(session, root, limit=2)
    except Exception:  # noqa: BLE001 - 恢复注入优先
        return ""
    if not lines:
        return ""
    text = "\n".join([
        "<copilot-recall-state>",
        "本会话已进入过上下文的历史召回（恢复后直接复用，不重复检索）：",
        *lines,
        "</copilot-recall-state>",
    ])
    return text[:700]


def cmd_session_start() -> int:
    """SessionStart 钩子模式：只读恢复快照；任何异常都放行且不注入。

    resume/compact 且任务绑定本会话：注入完整恢复快照。
    startup，或没有任何任务绑定本会话：只注入“存在未闭合任务”的只读指针，
    不绑定、不接管、不强制续跑（换会话标识后的重启也能重新发现现场）。
    """
    try:
        if _env_off():
            _log(0, "", note="session-start-env-off")
            return 0
        payload, payload_error = _read_payload()
        if payload_error:
            _log(0, "", note="session-start-payload-error")
            return 0
        source = str(payload.get("source") or payload.get("hook_source") or "").strip().lower()
        if source not in POINTER_SOURCES:
            _log(0, "", note=f"session-start-skip:{source or 'unknown'}")
            return 0
        session = _session_from(payload)
        if not session:
            # 无法判定归属时不注入：不把旧任务引向无关会话，也不自动绑定。
            _log(0, "", note="session-start-no-session")
            return 0
        start = _cwd_from_payload(payload)
        root = find_tasks_root(start)
        if not root:
            _log(0, start, note="session-start-no-tasks-dir", session=session)
            return 0
        if os.path.exists(os.path.join(root, TASKS_DIR, OFF_MARKER)):
            _log(0, root, note="session-start-marker-off", session=session)
            return 0
        rows, anomalies = collect(root, session=session, include_pending=True)
        bound = [row for row in rows if row["binding"] == "bound"]
        # 只披露本会话任务目录的异常：其它任务的异常不属于本会话，不应诱导它越界处理。
        # 本会话任务自己的状态/绑定损坏时仍要提示修复——静默跳过会让会话以为没有
        # 待续跑任务，从而丢掉真正需要处理的那个任务。
        bound_anomalies = [item for item in anomalies
                           if item.get("binding") in ("bound", "corrupt")]
        if bound or bound_anomalies:
            if source not in SESSION_START_SOURCES:
                # startup 不重复注入：本回合已有会话级上下文，避免启动噪音。
                _log(0, root, note=f"session-start-startup-bound:{len(bound)}",
                     session=session)
                return 0
            text = _session_start_text(bound, bound_anomalies, root=root)
            if source in SESSION_START_SOURCES:
                snapshot = _recall_snapshot(session, root)
                if snapshot:
                    text = text + "\n" + snapshot
            _log(0, root, task_id=bound[0]["task_id"] if bound else "",
                 session=session, note=f"session-start-inject:{source}")
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": text,
            }}, ensure_ascii=False))
            return 0
        # 没有本会话任务：给只读指针（含 BLOCKED 的原因/需要），不自动绑定。
        # 归属其它会话的任务也列出并标注，否则重启换了会话标识就再也发现不了现场；
        # 是否接管由用户/主代理判断，Stop 仍只强制绑定本会话的任务。
        all_rows, all_anomalies = collect(root, session="", include_open=True,
                                          include_pending=True)
        if not all_rows:
            _log(0, root, note="session-start-no-open-task", session=session)
            return 0
        text = _pointer_text(all_rows, all_anomalies, session=session)
        if source in SESSION_START_SOURCES:
            snapshot = _recall_snapshot(session, root)
            if snapshot:
                text = text + "\n" + snapshot
        _log(0, root, task_id=all_rows[0]["task_id"], session=session,
             note=f"session-start-pointer:{source}:{len(all_rows)}")
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        }}, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001 - 恢复注入失败不得阻断会话启动
        _log(0, "", note=f"session-start-error:{type(exc).__name__}")
        return 0


def _recall_block(payload: dict) -> tuple[str, str]:
    """工程任务首轮的有界召回。可选能力：缺失/失败都只返回空块。"""
    try:
        import prompt_recall as PR
    except Exception:  # noqa: BLE001 - 召回不是守卫的必需依赖
        return "", "module-missing"
    try:
        outcome = PR.maybe_inject(payload)
    except Exception as exc:  # noqa: BLE001 - 召回失败不得影响用户回合
        return "", f"error:{type(exc).__name__}"
    return str(outcome.get("text") or ""), str(outcome.get("reason") or "")


def _review_opt_block(payload: dict) -> tuple[str, str]:
    """评审优化意图 → 注入“必须经 Copilot 治理”的入口提示。

    v9.17.0 的强制真实主模型义务只在 Copilot 任务内由调度器落地：用户用自然语言
    提出「评审优化」时，如果主代理不建任务（直接做一次临时自查），就没有义务可核销，
    强制规则等于不存在。这里只做**只读识别与提示**：不调用模型、不写任务状态，
    识别复用 `review_policy.review_optimization` 的确定性口径，因此与 `start`/`plan`
    内部的识别不会分叉；需要落盘的只有一个“待核销”标记（见 `_review_opt_mark`），
    由 Stop 侧用一次机械提醒接通控制流。
    """
    text = str(payload.get("prompt") or "").strip()
    if not text:
        return "", "no-prompt"
    try:
        import review_policy as RP
    except Exception:  # noqa: BLE001 - 识别不是守卫的必需依赖
        return "", "module-missing"
    try:
        outcome = RP.review_optimization({"intent": text})
    except Exception as exc:  # noqa: BLE001 - 识别失败不得影响用户回合
        return "", f"error:{type(exc).__name__}"
    if not outcome.get("hit"):
        return "", "no-hit"
    phrases = "、".join(outcome.get("phrases") or []) or str(
        outcome.get("source") or "")
    block = "\n".join([
        "<copilot-review-opt>",
        f"本机 Copilot 接线（机械要求，不是建议）：本轮用户原话是一次评审请求"
        f"（规则证据：{phrases}），必须经 Copilot 治理，不能只做一次性临时自查。",
        "它与“只评审、不修改文件”不冲突：Copilot 只把治理元数据写到 .copilot-tasks/"
        "（Git 忽略），工程文件保持不动。",
        "识别口径是确定性的且只读用户原始意图：机制名称（评审优化/review-opt）与"
        "“实现/修复/介绍/更新该机制”的任务都不会命中；命中说明原话里有“评审 <对象>”"
        "或“评审并优化”的动作语义。已配置 Provider 内的正常 API 调用属于任务运行"
        "成本，不需要逐次请示。",
        "1) 立即建任务：python3 -B ~/.zcode/skills/copilot/scripts/copilot_dispatch.py "
        "start --state .copilot-tasks/<task-id>/state.json --goal \"<一句话目标>\" "
        "--intent \"<用户原话>\"（不要用 --review-opt 显式标志代替自然语言识别）。",
        "2) 在同一任务上完成至少一次真实主模型 CONSULT；Astra 兜底或降级不计入、"
        "不核销，也不得当作真实 SOL 评审。",
        "3) 若用户只要这一次评审，A 窗口满足后用 cognition-policy --policy advise "
        "关闭后续自动窗口（需写原因，会进审计），避免 B/E 额外付费。",
        "4) 认知结论只是 advisory：不写 Finding 台账、不改 G1–G3；正式 REVIEW 仍须"
        "用户明确要求。",
        "</copilot-review-opt>",
    ])
    return block, f"hit:{outcome.get('source') or ''}"


REVIEW_OPT_CANCEL_TERMS = (
    "取消", "停止", "终止", "放弃", "中断", "算了", "不用了", "不要再", "别继续",
    "先停", "不要了", "stop", "cancel", "abort", "never mind", "nevermind",
)
REVIEW_OPT_CANCEL_MAX_CHARS = 40
REVIEW_OPT_CANCEL_RESIDUAL_MAX = 4


def _review_opt_cancel_prompt(text: str) -> bool:
    """用户原话是否是一次显式的取消/停止（只读判定）。

    Stop 的机械提醒不能盖过用户控制权：用户明确取消、叫停或放弃时，标记立即清除，
    不再提醒。判定要求“几乎只有取消语义”（去掉取消词与标点后残余 ≤ 4 个字符），
    避免把“评审批次并优化，然后停止服务”这类正常请求误判成取消。
    清除标记只影响提醒，不影响任务状态：未核销的义务仍以既有状态留档。
    """
    t = str(text or "").strip()
    if not t or len(t) > REVIEW_OPT_CANCEL_MAX_CHARS:
        return False
    low = t.lower()
    if not any(term in low for term in REVIEW_OPT_CANCEL_TERMS):
        return False
    residual = low
    for term in REVIEW_OPT_CANCEL_TERMS:
        residual = residual.replace(term, "")
    residual = re.sub(r"[\s\W_]+", "", residual, flags=re.UNICODE)
    return len(residual) <= REVIEW_OPT_CANCEL_RESIDUAL_MAX


def _review_opt_pending_path(root: str, session: str) -> str:
    safe = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in session)
    return os.path.join(root, TASKS_DIR, REVIEW_OPT_PENDING_DIR,
                        (safe or "unknown") + ".json")


def _review_opt_mark(root: str, session: str, text: str, source: str) -> str:
    """记录“本轮命中评审优化、真实认知义务尚未核销”。

    只写治理元数据（`.copilot-tasks/` 内、Git 忽略），不写任务状态、不调用模型。
    没有工作区任务根或没有会话标识时无法判定归属，直接放弃，不影响用户回合。
    """
    if not root:
        return "no-root"
    if not session:
        return "no-session"
    try:
        path = _review_opt_pending_path(root, session)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "schema": REVIEW_OPT_PENDING_SCHEMA,
            "session": session,
            "source": source,
            "prompt": text[:400],
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "nudges": 0,
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        return "marked"
    except OSError:
        return "error:OSError"


def _review_opt_pending(root: str, session: str) -> dict | None:
    if not root or not session:
        return None
    try:
        with open(_review_opt_pending_path(root, session), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _review_opt_clear(root: str, session: str) -> None:
    try:
        os.unlink(_review_opt_pending_path(root, session))
    except OSError:
        pass


def _review_opt_ts(value: object):
    """解析义务时间戳；无法解析返回 None（不猜测）。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _review_opt_obligation_opened_at(item: dict):
    """义务窗口的**本轮**打开时点；缺时间戳返回 None。

    “本请求建立的新义务”只能由窗口打开时间证明：一次在请求**之前**就已打开、
    却因调用迟到而在请求之后才完成的旧义务，不能替新请求结清（2026-12-02 评审
    指出的交错反例）。重开义务保留原始 `opened_at`，但 `reopened_at` 才是当前
    这一轮等待的起点；取两者较晚值，既保留 `opened_at` 语义，也不会让重开后
    的真实主模型答复一直被判定为“早于请求”。缺时间戳按关联不明处理，不清标记。
    """
    points = []
    for key in ("opened_at", "window_opened_at", "created_at", "reopened_at"):
        parsed = _review_opt_ts(item.get(key))
        if parsed is not None:
            points.append(parsed)
    return max(points) if points else None


def _review_opt_settled(root: str, rows: list[dict], session: str,
                        not_before=None) -> bool:
    """本会话是否有**本次请求之后**由真实主模型答复核销的评审优化义务（只读）。

    不能只看 `collect()` 的行：已收口任务（`continuation.required=false`、无阻塞、
    无待处置输入）不进 rows，但它的义务核销事实同样成立。真实 GUI 实测（2026-11-30）
    因此在收口后仍被机械提醒，且提醒文本与事实不符。这里按会话绑定直接扫描任务目录，
    与 Stop 的拦截口径分开。

    `not_before` 是待核销标记的写入时间：只认**窗口在该时点之后打开**并已满足的
    义务。同一会话里上一次评审请求留下的义务，不能替这一次请求清标记——否则第二次
    请求会被静默放行、义务从未建立；一次早于请求打开、却因调用迟到而在其后完成的
    旧义务同样不算（2026-12-02 评审发现的两个交错反例）。打开时间缺失时按“关联
    不明”处理，不凭旧证据清标记；代价只是多提醒几次（上限仍是 3 次），不会伪造核销。
    """
    G = _governance()
    paths: list[str] = [str(row.get("state_path") or "") for row in rows
                        if session and session in (row.get("sessions") or [])]
    base = os.path.join(root, TASKS_DIR) if root else ""
    if base and os.path.isdir(base):
        try:
            names = sorted(os.listdir(base))
        except OSError:
            names = []
        for name in names:
            task_dir = os.path.join(base, name)
            if name.startswith(".") or not os.path.isdir(task_dir):
                continue
            state_path = os.path.join(task_dir, "state.json")
            if not os.path.isfile(state_path):
                continue
            ids, bind_error = _recorded_sessions(task_dir)
            if bind_error or not ids or session not in ids:
                continue
            paths.append(state_path)

    for path in dict.fromkeys(item for item in paths if item):
        try:
            state = G.load_state(path)
        except Exception:  # noqa: BLE001 - 读不到不等于已核销
            continue
        schedule = state.get("cognition_schedule")
        items = (schedule or {}).get("obligations") if isinstance(schedule, dict) else None
        for item in items or []:
            if not isinstance(item, dict) or not item.get("require_primary_model"):
                continue
            if str(item.get("status") or "").lower() != "satisfied":
                continue
            # 收口只认当前合同的强制义务；同一任务改过合同后，旧合同下的 satisfied
            # 不能替这次请求清标记（两侧都有值时严格比对，缺失值不猜测）。
            current_contract = str(state.get("contract_sha256") or "")
            recorded_contract = str(item.get("contract_sha256") or "")
            if (current_contract and recorded_contract
                    and recorded_contract != current_contract):
                continue
            if not_before is None:
                return True
            opened_at = _review_opt_obligation_opened_at(item)
            if opened_at is None or opened_at < not_before:
                continue
            return True
    return False


def _review_opt_nudge_text(marker: dict) -> str:
    """Stop 的机械提醒：提示词里的“必须”不足以接通控制流（见 AGENTS §5）。

    真实 GUI 实测（2026-11-30）：只提醒一次时，主代理会以“这是评审优化机制的名字、
    不是评审优化请求”为由自行豁免，并把“需要单独授权真实模型调用”当作拒绝理由。
    因此这里明确三点：确定性识别口径是权威、本次调用属于机制自身任务成本、
    只写 Git 忽略的治理元数据。不设“直接结束回合”的等价出口。
    """
    source = str(marker.get("source") or "").strip() or "自然语言"
    attempt = int(marker.get("nudges") or 1)
    return "\n".join([
        "[COPILOT 评审优化接线] 本轮用户原话是一次评审请求"
        f"（{source}），但本会话还没有任何 Copilot 任务由真实主模型认知核销该义务。",
        f"第 {attempt}/{REVIEW_OPT_NUDGE_MAX} 次机械提醒（不是建议，不能由执行模型自行豁免）：",
        "- 识别口径是确定性的，与 start/plan 共用同一规则，且只读用户原始意图；"
        "机制名称与“实现/修复/介绍/更新该机制”的任务不会命中，所以命中不是误判。",
        "- 只写 .copilot-tasks/ 治理元数据（Git 忽略），工程文件保持不动，"
        "因此与「只评审、不修改文件」不冲突。",
        "- 这次认知调用是 Copilot 机制自身的任务成本（已配置 Provider 内的正常调用），"
        "不属于需要每次调用单独请示的情形。",
        "- 建任务：python3 -B ~/.zcode/skills/copilot/scripts/copilot_dispatch.py "
        "start --state .copilot-tasks/<task-id>/state.json "
        "--goal \"<一句话目标>\" --intent \"<用户原话>\"",
        "- 再在同一任务上执行一次真实主模型 CONSULT；Astra 兜底或降级不计入、不核销。",
        "- 若只要这一次评审，A 窗口满足后用 cognition-policy --policy advise 关闭"
        "后续自动窗口（需写原因，会进审计）。",
        f"- 未核销将持续提醒回合结束，至多 {REVIEW_OPT_NUDGE_MAX} 次；"
        "用尽后放行并保留标记供审计。用户明确取消/停止时立即放行。",
    ])


def _record_prompt(root: str, session: str, payload: dict,
                   rows: list[dict], has_binding: bool = False) -> str:
    """把本回合用户原话落到候选任务的收件箱（只记录，不推断授权）。

    - 本会话负责的任务：记录；
    - 没有绑定任务、且工作区唯一的未闭合任务没有绑定其它会话：记录（跨会话恢复时
      用户可能直接在旧任务上回话）；
    - 多个候选、或唯一候选属于其它会话：不记录，避免把授权写到错的 task_id；
    - 本会话已绑定任务、但作用域扫描没能产出任何有效行（读取失败/被禁用/
      守卫关闭/求值异常）：不写入未绑定候选，否则用户原话会被错记到无关任务。

    记录是“用户说了什么”的审计事实；是否解除阻塞仍由主代理用 `input --consume`
    显式决定，钩子不解除任何阻塞。
    """
    text = str(payload.get("prompt") or "").strip()
    if not text:
        return "no-prompt"
    module = _inbox()
    if module is None:
        return "no-inbox"
    bound = [row for row in rows
             if session and session in (row.get("sessions") or [])]
    if bound:
        targets = bound
    elif has_binding:
        # 绑定任务存在但这次扫描没产出可用行：绑定归属仍然成立，凭“唯一未绑定
        # 候选”回退记录会污染别的任务，宁可不记录（用户原话仍留在宿主会话里）。
        return "bound-scan-incomplete"
    elif not rows:
        return "no-candidate"
    elif len(rows) == 1:
        # 唯一候选若已属于别的会话，本会话的这句话不是它的输入：
        # 记录会污染别的 task_id 的待处置队列并误导 Stop 拦截。
        foreign = [item for item in (rows[0].get("sessions") or [])
                   if item and item != session]
        if foreign:
            return f"foreign-session:{rows[0].get('task_id') or ''}"
        targets = rows[:1]
    else:
        return f"ambiguous:{len(rows)}"
    G = _governance()
    recorded: list[str] = []
    for row in targets:
        try:
            state = G.load_state(row["state_path"])
        except Exception:  # noqa: BLE001 - 记录失败不阻断用户回合
            continue
        try:
            # 只记录可处置的输入：寒暄/无关内容不进入待处置队列，避免 Stop 反复拦截。
            if not module.actionable(text, state):
                continue
            event = module.record(row["state_path"], text, session=session,
                                  task_id=row["task_id"], state=state)
        except Exception:  # noqa: BLE001 - 收件箱不是钩子的必需依赖
            continue
        iid = str((event or {}).get("input_id") or "")
        if not iid:
            continue
        existing = {item.get("input_id")
                    for item in row.get("pending_inputs") or []}
        if iid in existing:
            recorded.append(iid)
            continue
        projected = {
            "input_id": iid,
            "at": str(event.get("at") or ""),
            "quote": module.quote(text, 200),
            "actionable": bool(event.get("actionable")),
            "session": session,
        }
        row.setdefault("pending_inputs", []).append(projected)
        if projected["actionable"]:
            row.setdefault("actionable_inputs", []).append(projected)
        recorded.append(iid)
    return ",".join(recorded) if recorded else "not-actionable"


def _scoped_scan_sufficient(stats: dict) -> bool:
    """本会话作用域扫描是否足以替代全量回退（只读判定）。

    仅当“本会话至少绑定一个任务、全部已收口、且没有绑定损坏”时成立：此时全量
    回退对本会话的可见结果仍为空（逐回合提示只收本会话任务，已收口任务没有续跑
    行），唯一差别是对“工作区唯一未绑定候选”的隐式收件箱记录；而该记录规则只
    适用于没有绑定任务的会话。任何未收口、读取失败或损坏绑定都保持全量路径，
    避免把恢复发现或异常吞掉。
    """
    bound = int(stats.get("bound") or 0)
    return bool(bound
                and bound == int(stats.get("bound_closed") or 0)
                and not stats.get("corrupt"))


def cmd_user_prompt() -> int:
    """UserPromptSubmit 钩子模式：逐回合提示未闭合任务 + 工程任务首轮召回。

    任何异常都放行；`.stop-guard-off`/环境变量关闭时两部分都不注入。
    """
    try:
        if _env_off():
            _log(0, "", note="user-prompt-env-off")
            return 0
        payload, payload_error = _read_payload()
        if payload_error:
            _log(0, "", note="user-prompt-payload-error")
            return 0
        session = _session_from(payload)
        start = _cwd_from_payload(payload)
        root = find_tasks_root(start)
        if root and os.path.exists(os.path.join(root, TASKS_DIR, OFF_MARKER)):
            _log(0, root, note="user-prompt-marker-off", session=session)
            return 0
        recall_text, recall_note = _recall_block(payload)
        if _review_opt_cancel_prompt(payload.get("prompt")):
            # 用户明确取消/停止：先清标记再继续，任何后续提醒都不能压过用户控制权。
            if root and session:
                _review_opt_clear(root, session)
            review_text, review_note = "", "cancelled"
        else:
            review_text, review_note = _review_opt_block(payload)
        if review_text:
            review_note = "/".join(filter(None, [
                review_note,
                _review_opt_mark(root, session,
                                 str(payload.get("prompt") or "").strip(),
                                 review_note)]))
        task_text = ""
        tasks_n = 0
        input_note = "none"
        if root:
            stats: dict = {}
            has_binding = False
            if session:
                # 有会话标识时只求值本会话的任务：全量求值要解析工作区里所有
                # 任务的 state JSON（实测 78 个任务 / 8 MB ≈ 100 ms/回合），
                # 而过滤后只需要 1 个任务（≈ 9 ms）。选中行为完全相同。
                rows, anomalies = collect(root, session=session, include_open=True,
                                          include_pending=True, stats=stats)
                # 绑定事实以“扫描到归属”为准：读取失败/禁用/守卫关闭的任务不再
                # 产出行，但本会话仍然有绑定，不能借回退把用户原话写进别的任务。
                has_binding = bool(stats.get("bound") or stats.get("corrupt"))
                if not rows and not _scoped_scan_sufficient(stats):
                    # 没有本会话任务时退回全量视图：保留“工作区唯一未绑定候选”
                    # 的记录语义与归属判定，这类会话本来就要求值全部任务。
                    # 绑定任务全部已收口时不再回退：逐回合可见结果相同，而全量
                    # 扫描要重读所有任务（实测 86 个任务约 +120 ms/回合）。
                    rows, anomalies = collect(root, session="", include_open=True,
                                              include_pending=True)
                    stats = {}
            else:
                rows, anomalies = collect(root, session="", include_open=True,
                                          include_pending=True)
            # 先把本回合用户原话落到候选任务（只记录，不解除阻塞）：用户批准/授权
            # 必须成为可审计的任务事实，否则模型漏跑一次 unblock 就会随上下文丢失。
            input_note = _record_prompt(root, session, payload, rows,
                                        has_binding=has_binding)
            # 逐回合只提示本会话负责的任务，以及归属无法确认（Stop 会 fail-closed 拦截）
            # 的任务：其它会话的旧任务由 SessionStart 指针披露一次即可，不必每轮重复，
            # 否则一条无关的“你好”也会带上别处旧任务的完整阻塞原因。
            if session:
                mine = [row for row in rows
                        if session in (row.get("sessions") or [])]
                ambiguous = False
            else:
                # 无会话标识：只有恰好一个候选任务才能安全回退；多个任务只报计数，
                # 不替任一会话选择“最近任务”（见 _user_prompt_text 的 ambiguous 分支）。
                mine = rows if len(rows) == 1 else []
                ambiguous = len(rows) > 1
            corrupt = [item for item in anomalies if item.get("binding") == "corrupt"]
            if mine or corrupt or ambiguous:
                task_text = _user_prompt_text(
                    rows, anomalies if (mine or ambiguous) else corrupt,
                    session=session, scoped=bool(stats),
                    hidden_others=bool(stats.get("others")))
                tasks_n = len(mine)
        if not task_text and not recall_text and not review_text:
            _log(0, root or start, session=session,
                 note=f"user-prompt-skip:tasks={tasks_n}:recall={recall_note}"
                      f":review={review_note}:input={input_note}")
            return 0
        text = "\n".join(part for part in (review_text, task_text, recall_text)
                         if part)
        _log(0, root or start, task_id="", session=session,
             note=f"user-prompt-inject:tasks={tasks_n}:recall={recall_note}"
                  f":review={review_note}:input={input_note}")
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": USER_PROMPT_EVENT,
            "additionalContext": text,
        }}, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001 - 提示注入失败不得阻断用户回合
        _log(0, "", note=f"user-prompt-error:{type(exc).__name__}")
        return 0


def cmd_status(args) -> int:
    start = args.workspace or os.getcwd()
    root = find_tasks_root(start)
    if not root:
        print(f"未找到 {TASKS_DIR}：{start}")
        return 0
    session = str(getattr(args, "session", "") or "") or _session_from({})
    rows, anomalies = collect(root, session=session, include_pending=True)
    print(f"工作区：{root}")
    print(f"会话：{session or '（不可用；仅唯一候选任务时判定归属，多个任务不选）'}")
    if not rows:
        print("没有要求续跑的任务。")
    for row in rows:
        if row.get("actionable_inputs") and not row.get("required"):
            print(_input_block_text(row))
        else:
            print(render(row, total=len(rows)))
        print(f"- 阶段：{row['phase']} · 绑定：{row['binding']} · 更新：{row['updated']}\n")
    if anomalies:
        print(_anomaly_reason(anomalies))
    return 0


def _runtime_script() -> str:
    return os.path.join(os.path.expanduser("~"), ".zcode", "skills", "copilot",
                        "scripts", "copilot_stop_guard.py")


def _print_runtime_hint() -> None:
    target = _runtime_script()
    if os.path.isfile(target):
        print(f"钩子目标：{target}")
    else:
        print(f"警告：运行时脚本不存在：{target}\n"
              "      先执行 scripts-sync/sync_runtime.py --apply 下发运行时，否则钩子会失败。")


def _hook_command(*, subcommand: str = "") -> str:
    suffix = f" {subcommand}" if subcommand else ""
    return ('python3 -B "$HOME/.zcode/skills/copilot/scripts/copilot_stop_guard.py"'
            + suffix)


def _hook_group(*, subcommand: str = "", matcher: str = "") -> dict:
    group = {"hooks": [{"type": "command",
                        "command": _hook_command(subcommand=subcommand),
                        "timeout": 10}]}
    if matcher:
        group = dict({"matcher": matcher}, **group)
    return group


def _install_targets() -> tuple[tuple[str, dict], ...]:
    """三个事件各一条：Stop 管回合内续跑，SessionStart 管恢复快照，
    UserPromptSubmit 管用户新回合带来的授权/决策重新评估。"""
    return (
        ("Stop", _hook_group()),
        ("SessionStart", _hook_group(subcommand="session-start",
                                     matcher=SESSION_START_MATCHER)),
        (USER_PROMPT_EVENT, _hook_group(subcommand="user-prompt")),
    )


def _config_payload() -> dict:
    return {"hooks": {"enabled": True, "events": {
        event: [group] for event, group in _install_targets()}}}


def _config_path(workspace: str) -> str:
    candidate = os.path.join(workspace, ".zcode", "config.json")
    legacy = os.path.join(workspace, "zcode.json")
    if os.path.isfile(candidate):
        return candidate
    if os.path.isfile(legacy):
        return legacy
    return candidate


def _user_config_path() -> str:
    """用户级配置：ZCode 的整个 CLI 配置（hooks/mcp/plugins 同一文件）。"""
    override = str(os.environ.get(USER_CONFIG_ENV) or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".zcode", "cli", "config.json")


def _target_config_path(args) -> str:
    """--config 显式路径 > --user 用户级 > 工作区默认。"""
    explicit = str(getattr(args, "config", "") or "").strip()
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    if getattr(args, "user", False):
        return _user_config_path()
    workspace = os.path.abspath(getattr(args, "workspace", "") or os.getcwd())
    return _config_path(workspace)


def _scope_note(path: str) -> str:
    user_path = _user_config_path()
    return "用户级（对所有工作区生效）" if os.path.abspath(path) == user_path else "工作区级"


def cmd_config(args) -> int:
    print(json.dumps(_config_payload(), ensure_ascii=False, indent=2))
    return 0


def _load_config(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def _write_config(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _require_target(args) -> str:
    """校验已给出安装目标；缺失时返回空串由调用方报错。"""
    if getattr(args, "config", "") or getattr(args, "user", False):
        return _target_config_path(args)
    if getattr(args, "workspace", ""):
        return _target_config_path(args)
    return ""


def _is_guard_group(group: object) -> bool:
    return "copilot_stop_guard.py" in json.dumps(group, ensure_ascii=False)


def cmd_install(args) -> int:
    path = _require_target(args)
    if not path:
        sys.stderr.write("需要指定安装目标：--workspace DIR（工作区级）、--user（用户级）"
                         "或 --config PATH。\n")
        return 2
    data = _load_config(path)
    hooks = data.setdefault("hooks", {})
    hooks["enabled"] = True
    events = hooks.setdefault("events", {})
    changed: list[str] = []
    removed = 0
    for event, wanted in _install_targets():
        groups = events.setdefault(event, [])
        existing = [group for group in groups if _is_guard_group(group)]
        if len(existing) == 1 and existing[0] == wanted:
            continue
        # 幂等：先移除本守卫在该事件下的旧条目（可能指向过期路径或重复多份），再写一条。
        kept = [group for group in groups if not _is_guard_group(group)]
        removed += len(groups) - len(kept)
        kept.append(wanted)
        events[event] = kept
        changed.append(event)
    if not changed:
        # 重复安装不产生重复 Hook，也不重复备份/改写配置。
        print(f"已存在 Copilot 续跑守卫与恢复注入：{path}（{_scope_note(path)}）")
        _print_runtime_hint()
        return 0
    if not args.apply:
        if removed:
            print(f"{path} 已有 {removed} 条 Copilot 守卫记录，将被收敛为每事件 1 条"
                  "（未加 --apply，不做修改）")
        else:
            print(f"将写入 {path}（{_scope_note(path)}；未加 --apply，不做修改）：")
            print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    backup = ""
    if os.path.isfile(path):
        backup = path + ".bak-" + datetime.now().strftime("%Y%m%d%H%M%S")
        with open(path, "rb") as src, open(backup, "wb") as dst:
            dst.write(src.read())
    _write_config(path, data)
    print(f"已安装 Stop 续跑守卫、SessionStart 恢复注入（{SESSION_START_MATCHER}）"
          f"与 UserPromptSubmit 回合提示：{path}（{_scope_note(path)}）")
    if removed:
        print(f"已收敛 {removed} 条重复/过期记录为每事件 1 条")
    if backup:
        print(f"原配置备份：{backup}")
    _print_runtime_hint()
    print("新会话生效（配置在会话启动时加载）；可用 status 子命令验证判定。")
    return 0


def cmd_uninstall(args) -> int:
    path = _require_target(args)
    if not path:
        sys.stderr.write("需要指定卸载目标：--workspace DIR、--user 或 --config PATH。\n")
        return 2
    data = _load_config(path)
    hooks = data.get("hooks") or {}
    events = hooks.get("events") or {}
    removed = 0
    for event in ("Stop", "SessionStart", USER_PROMPT_EVENT):
        groups = events.get(event) or []
        kept = [group for group in groups if not _is_guard_group(group)]
        removed += len(groups) - len(kept)
        if event in events:
            events[event] = kept
    if not removed:
        print(f"未安装 Copilot 续跑守卫：{path}")
        return 0
    if not args.apply:
        print(f"将从 {path} 移除 Copilot 续跑守卫与恢复注入（未加 --apply，不做修改）")
        return 0
    _write_config(path, data)
    print(f"已移除 Copilot 续跑守卫与恢复注入：{path}")
    return 0


def _marker_dir(args) -> str:
    """disable/enable 的目标目录：state 所在任务目录，或工作区 .copilot-tasks。"""
    state = str(getattr(args, "state", "") or "").strip()
    if state:
        return os.path.dirname(os.path.abspath(os.path.expanduser(state)))
    task_dir = str(getattr(args, "task_dir", "") or "").strip()
    if task_dir:
        return os.path.abspath(os.path.expanduser(task_dir))
    workspace = str(getattr(args, "workspace", "") or "").strip()
    if workspace:
        root = find_tasks_root(os.path.abspath(os.path.expanduser(workspace)))
        base = os.path.join(root or os.path.abspath(os.path.expanduser(workspace)),
                            TASKS_DIR)
        return base
    return ""


def _write_marker(directory: str, reason: str, by: str) -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, OFF_MARKER)
    payload = {"reason": reason, "by": by, "at": datetime.now(timezone.utc).isoformat()}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


def cmd_disable(args) -> int:
    directory = _marker_dir(args)
    if not directory:
        sys.stderr.write("需要指定目标：--state PATH、--task-dir DIR 或 --workspace DIR。\n")
        return 2
    reason = str(args.reason or "").strip()
    if not reason:
        sys.stderr.write("disable 必须写明原因（--reason），便于审计为什么放行。\n")
        return 2
    path = _write_marker(directory, reason, str(args.by or "agent"))
    print(f"已临时放行 Stop 守卫：{path}")
    print("该目录下的任务不再拦截回合；恢复用 enable。")
    return 0


def cmd_enable(args) -> int:
    directory = _marker_dir(args)
    if not directory:
        sys.stderr.write("需要指定目标：--state PATH、--task-dir DIR 或 --workspace DIR。\n")
        return 2
    path = os.path.join(directory, OFF_MARKER)
    if not os.path.exists(path):
        print(f"本来就没有放行标记：{path}")
        return 0
    os.unlink(path)
    print(f"已恢复 Stop 守卫：{path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    # 钩子高频路径先分派：argparse 导入约 11ms，Stop/SessionStart/UserPromptSubmit
    # 每回合都会调起，没必要为了三个固定子命令付这份成本。
    if not args_list:
        return cmd_check()
    if len(args_list) == 1:
        if args_list[0] == "session-start":
            return cmd_session_start()
        if args_list[0] == "user-prompt":
            return cmd_user_prompt()
    import argparse  # noqa: PLC0415 - 仅命令行子命令需要
    parser = argparse.ArgumentParser(description="Copilot Stop 续跑守卫")
    sub = parser.add_subparsers(dest="command")
    p_status = sub.add_parser("status", help="只读列出要求续跑的任务")
    p_status.add_argument("--workspace", default="")
    p_status.add_argument("--session", default="",
                          help="按指定会话判定归属（默认读 ZCODE_SESSION_ID）")
    sub.add_parser("session-start",
                   help="SessionStart 恢复注入（resume|compact 快照；startup 只给指针）")
    sub.add_parser("user-prompt",
                   help="UserPromptSubmit 逐回合提示未闭合任务并注入有界召回（只读、失败放行）")
    p_ack = sub.add_parser("capture-ack",
                           help="写入收口/阻塞后的 Capture 回执（幂等，不改任务状态）")
    p_ack.add_argument("--task-dir", required=True)
    p_ack.add_argument("--status", required=True, choices=CAPTURE_STATUSES)
    p_ack.add_argument("--artifact", default="")
    p_ack.add_argument("--reason", default="")
    p_config = sub.add_parser("config", help="打印 Stop/SessionStart/UserPromptSubmit 钩子配置片段")
    p_config.add_argument("--workspace", default="")
    p_install = sub.add_parser("install", help="把守卫写入工作区/用户级配置")
    p_install.add_argument("--workspace", default="", help="工作区级：写入 <ws>/.zcode/config.json")
    p_install.add_argument("--user", action="store_true",
                           help="用户级：写入 ~/.zcode/cli/config.json（可用 ZCODE_USER_CONFIG 覆盖）")
    p_install.add_argument("--config", default="", help="显式指定配置文件路径")
    p_install.add_argument("--apply", action="store_true")
    p_uninstall = sub.add_parser("uninstall", help="从工作区/用户级配置移除守卫")
    p_uninstall.add_argument("--workspace", default="")
    p_uninstall.add_argument("--user", action="store_true")
    p_uninstall.add_argument("--config", default="")
    p_uninstall.add_argument("--apply", action="store_true")
    for name, help_text in (("disable", "临时放行（用户明确要求停止/紧急退出）"),
                            ("enable", "恢复拦截")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--state", default="", help="任务 state.json 路径")
        p.add_argument("--task-dir", default="", help="任务目录")
        p.add_argument("--workspace", default="", help="整个工作区")
        if name == "disable":
            p.add_argument("--reason", default="", help="为什么放行（必填，审计用）")
            p.add_argument("--by", default="agent", help="谁决定的（默认 agent）")
    args = parser.parse_args(argv)
    if args.command == "session-start":
        return cmd_session_start()
    if args.command == "user-prompt":
        return cmd_user_prompt()
    if args.command == "capture-ack":
        return cmd_capture_ack(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "config":
        return cmd_config(args)
    if args.command == "install":
        return cmd_install(args)
    if args.command == "uninstall":
        return cmd_uninstall(args)
    if args.command == "disable":
        return cmd_disable(args)
    if args.command == "enable":
        return cmd_enable(args)
    return cmd_check()


if __name__ == "__main__":
    sys.exit(main())
