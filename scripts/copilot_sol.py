#!/usr/bin/env python3
"""copilot_sol.py — Copilot Skill 的唯一命令行入口：SOL CONSULT / FINAL REVIEW。

    copilot_sol.py consult  --materials M.md [--question Q] [--candidate C.json]
    copilot_sol.py review   --materials M.md --candidate C.json --criteria original
    copilot_sol.py preflight --materials M.md --candidate C.json [--criteria FILE|original|v113]
    copilot_sol.py criteria [--file CR.json]
    copilot_sol.py evidence [--workspace DIR] [--apk A.apk]
    copilot_sol.py verify   --record R.json [--candidate C.json]
    copilot_sol.py doctor

设计边界：本工具只做“发一次 Copilot 请求 / 校验一次记录 / 计算候选身份”。它不登记
任务、不维护状态机、不调用 Dot、不启动浏览器、不改授权。CONSULT 与 REVIEW 都是
建议与评审，工程执行与技术决策仍在 ZCode。
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import socket
import stat
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone

try:  # 仅本机 POSIX 锁；Windows 没有 flock 时显式拒绝绑定，不退化成无锁。
    import fcntl
except ImportError:  # pragma: no cover - 本技能只在 POSIX 运行
    fcntl = None

import candidate_identity as CI
import sol_call as SC

__version__ = "12.1.0"

DEFAULT_OUT = ".copilot-sol"
TIMEOUT_DEFAULT = SC.DEFAULT_TIMEOUT


class CliUsageError(Exception):
    """用户输入/参数错误：统一退出码 2，不再用字符串 SystemExit 落成 1。

    只承接“调用方给了坏输入”这一层；运行期占用、绑定状态损坏、候选漂移等
    现场问题仍按各自专用退出码处理，避免把内部故障误报成用法错误。
    """


class BindingStateError(Exception):
    """首次绑定登记区不可读/结构未知/身份冲突：拒绝发送，退出码 9。"""


class CliFsError(Exception):
    """文件系统与持久化 I/O 错误：统一退出码 7（审计/记录写入失败）。

    只承接“读写磁盘失败”这一层：输入解码错误仍属调用方输入问题（退出码 2），
    绑定登记/锁冲突等既有专用错误仍走各自退出码。调用点显式转换，不在 main
    里泛捕 `OSError`，避免把程序缺陷也伪装成 I/O 失败。
    """
AUTHORIZATION_BOUNDARY = (
    "FINAL REVIEW PASS 仅为工程质量裁定，不产生 COMMIT / PUSH / PR / MERGE / "
    "RELEASE / DEPLOY 或任何新的操作授权；这些动作仍须由用户分别授权。")
# 零工具评审者的能力边界：一次性评审前必须先向调用方与评审者说清，避免把“材料
# 声称”当成“独立复算”，也避免为了同一材料反复付费补证据。
CAPABILITY_BOUNDARY = (
    "零工具：评审者不能执行命令、读取仓库、重算 SHA-256 或复算 HTTP 信封；"
    "材料是唯一依据。",
    "单轮：不能追问；材料缺失只能写进 unverified，或在 blocked 的 next_actions "
    "中列出需要用户决定/提供的事项。",
    "一次给全：同一份材料能判断的发现必须在同一次裁定内全部给出，不得分批保留。",
)
# 材料里出现这些标识，说明原始件已内联，评审者可以做交叉核对而不是只看转述。
EVIDENCE_MARKERS = {
    "candidate_sha256": "候选身份摘要",
    "materials_sha256": "材料摘要",
    "reply_sha256": "回复原文摘要",
    "requested_model": "请求模型",
    "actual_model": "实际模型回显",
    "fallback": "兜底标记",
    "request_key": "请求指纹",
    "Ran ": "测试原始输出",
    "release_conditions": "解除条件",
}


# ── 输入 ───────────────────────────────────────────────────────────────────
def read_text(path: str, label: str) -> str:
    """读取调用方输入文本。

    错误分类按既有退出码契约：非 UTF-8 属于输入解码错误（2）；文件不存在、
    权限不足与其他读取失败属于文件系统 I/O 错误（7）。两条路径都不允许把
    Python traceback 暴露给用户。
    """
    if path == "-":
        try:
            return sys.stdin.read()
        except UnicodeDecodeError as exc:
            raise CliUsageError(
                f"{label} 从 stdin 读到的内容不是 UTF-8 文本（{exc.reason}，"
                f"位置 {exc.start}）：请改为 UTF-8 输入") from None
        except OSError as exc:
            raise CliFsError(f"{label} 读取 stdin 失败：{exc}") from None
    resolved = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(resolved):
        raise CliFsError(f"{label} 不存在或不是普通文件：{resolved}")
    try:
        with open(resolved, "r", encoding="utf-8") as handle:
            return handle.read()
    except UnicodeDecodeError as exc:
        raise CliUsageError(
            f"{label} 不是 UTF-8 文本（{exc.reason}，位置 {exc.start}）："
            f"请转成 UTF-8 后重试：{resolved}") from None
    except OSError as exc:
        raise CliFsError(f"{label} 读取失败：{resolved}：{exc}") from None


def read_materials(paths: list[str]) -> str:
    chunks: list[str] = []
    for path in paths:
        text = read_text(path, "--materials")
        if len(paths) > 1:
            chunks.append(f"### 材料：{os.path.basename(path) or path}\n\n{text}")
        else:
            chunks.append(text)
    materials = "\n\n".join(chunks)
    # 空材料不能靠“拼装后的提示词”间接兜底：提示词自带模板，永远非空。
    if not materials.strip():
        raise CliUsageError("--materials 为空：CONSULT/REVIEW 必须提供实际工程材料。")
    return materials


def read_json(path: str, label: str) -> dict:
    text = read_text(path, label)
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise CliUsageError(f"{label} 不是合法 JSON：{exc}")
    if not isinstance(value, dict):
        raise CliUsageError(f"{label} 必须是 JSON 对象")
    return value


PARTIAL_EVENT_SCHEMA = "copilot-partial-event/v1"
PARTIAL_EVENT_REQUIRED = ("task_id", "event_time", "trigger_source",
                          "finding_id", "evidence", "status_transition")
PARTIAL_EVENT_OPTIONAL = ("consult_attempted", "session_id",
                          "source_message_id", "source_message",
                          "partial_kind", "corrections")
PARTIAL_EVENT_KINDS = ("engineering", "evidence_gap")
PARTIAL_EVENT_TRIGGERS = ("zcode", "review", "test", "consult", "user", "other")
# 正式状态转换表：只承认任务执行态进入结果态 PARTIAL。当前现场唯一的正式转换
# 是 `in_progress → PARTIAL`；其他来源（PASS/BLOCKED/未知状态）不是首次进入，
# 不能拿来绑定首次 PARTIAL 咨询。
PARTIAL_TRANSITIONS = {"in_progress": "PARTIAL"}
PARTIAL_TRANSITION_CANONICAL = "in_progress → PARTIAL"
_TRIGGER_ALIASES = {
    "评审": "review", "咨询": "consult", "测试": "test",
    "用户": "user", "其他": "other", "其它": "other",
}


def _forbidden_control_char(text: str) -> str:
    """返回第一个不允许出现在状态转换里的字符；没有则返回空串。

    零宽字符、Unicode 格式字符（Cf）和双向控制符可以把 `banana` 伪装成合法
    状态，也可以在渲染时隐藏非法来源。这里按码点拒绝，而不是先 normalize 再
    接受：规范化会把“看起来像”的输入变成另一个身份，掩盖真实输入。
    """
    for ch in text:
        if ch in "\u200b\u200c\u200d\u2060\ufeff":
            return f"U+{ord(ch):04X}"
        if unicodedata.category(ch) == "Cf":
            return f"U+{ord(ch):04X}"
        if "\u202a" <= ch <= "\u202e" or "\u2066" <= ch <= "\u2069":
            return f"U+{ord(ch):04X}"
        if ch.isspace() and ch != " ":
            return f"U+{ord(ch):04X}"
    return ""


def load_partial_event(path: str) -> dict | None:
    """首次工程 PARTIAL 事件记录：与本次 CONSULT 显式绑定，不靠时间接近推断。

    只校验“事件记录本身可核对”：必填字段、时间带时区、状态迁移指向 PARTIAL、
    触发来源在已知集合内。事件是否真实发生由 ZCode 按执行记录负责，工具不
    凭材料自述代替真实证据，只把事件与本次真实调用绑定后落盘。
    """
    raw_path = str(path or "").strip()
    if not raw_path:
        return None
    event = read_json(raw_path, "--partial-event")
    missing = [key for key in PARTIAL_EVENT_REQUIRED
               if not str(event.get(key) or "").strip()]
    if missing:
        raise CliUsageError("--partial-event 缺少必填字段：" + "、".join(missing))
    unknown = sorted(set(event) - set(PARTIAL_EVENT_REQUIRED)
                     - set(PARTIAL_EVENT_OPTIONAL))
    if unknown:
        raise CliUsageError("--partial-event 含未知字段：" + "、".join(unknown))
    stamp_raw = str(event["event_time"]).strip()
    try:
        parsed = datetime.fromisoformat(stamp_raw.replace("Z", "+00:00"))
    except ValueError:
        raise CliUsageError("--partial-event.event_time 必须是 ISO 8601 时间")
    if parsed.tzinfo is None:
        raise CliUsageError("--partial-event.event_time 必须带时区（如 +08:00 或 Z）")
    # 事件时间应不晚于实际收到事件的时刻（允许少量时钟偏差），防止预填未来时间
    # 或事后倒填出“先于确认”的假时间线；更早的历史事件仍保留原时间并如实记录延迟。
    received_dt = datetime.now(timezone.utc)
    if parsed.astimezone(timezone.utc) > received_dt.astimezone(timezone.utc) \
            + timedelta(minutes=5):
        raise CliUsageError(
            "--partial-event.event_time 晚于当前实际时间超过 5 分钟："
            "事件必须使用实际生成时间，不得预填/伪造未来时间")
    partial_kind = str(event.get("partial_kind") or "engineering").strip().lower()
    if partial_kind not in PARTIAL_EVENT_KINDS:
        raise CliUsageError(
            "--partial-event.partial_kind 只能是 engineering / evidence_gap")
    if partial_kind == "evidence_gap":
        raise CliUsageError(
            "--partial-event.partial_kind=evidence_gap 表示材料/证据缺口，"
            "不是首次真实工程 PARTIAL；不得用它触发强制 CONSULT")
    source = str(event["trigger_source"]).strip().lower()
    source = _TRIGGER_ALIASES.get(source, source)
    if source not in PARTIAL_EVENT_TRIGGERS:
        raise CliUsageError("--partial-event.trigger_source 只能是 "
                            + "/".join(PARTIAL_EVENT_TRIGGERS))
    transition_raw = str(event["status_transition"])
    bad_char = _forbidden_control_char(transition_raw)
    if bad_char:
        raise CliUsageError(
            "--partial-event.status_transition 含不允许的控制/零宽字符 "
            f"({bad_char})：状态转换只能用可见 ASCII 空格与正式箭头书写")
    # 只允许明确列出的转换；不 strip 任意空白，不用大小写折叠，不用 substring。
    transition = transition_raw.strip(" ")
    if not re.fullmatch(r"in_progress *(?:→|->) *PARTIAL", transition):
        raise CliUsageError(
            "--partial-event.status_transition 只允许正式转换 "
            f"`{PARTIAL_TRANSITION_CANONICAL}`（来源必须是 "
            + "、".join(sorted(PARTIAL_TRANSITIONS))
            + "；目标必须是 PARTIAL；只能有一次转换）")
    consulted = event.get("consult_attempted", True)
    if not isinstance(consulted, bool):
        raise CliUsageError("--partial-event.consult_attempted 必须是布尔值")
    corrections = event.get("corrections")
    normalized_corrections: list[dict] = []
    if corrections is not None:
        if not isinstance(corrections, list):
            raise CliUsageError("--partial-event.corrections 必须是数组")
        for index, item in enumerate(corrections, start=1):
            if not isinstance(item, dict):
                raise CliUsageError(
                    f"--partial-event.corrections 第 {index} 项必须是对象")
            required_corr = ("corrected_at", "reason", "field",
                             "previous", "current")
            missing_corr = [key for key in required_corr
                            if key not in item]
            if missing_corr:
                raise CliUsageError(
                    f"--partial-event.corrections 第 {index} 项缺少："
                    + "、".join(missing_corr))
            corr_time = str(item.get("corrected_at") or "").strip()
            try:
                corr_dt = datetime.fromisoformat(
                    corr_time.replace("Z", "+00:00"))
            except ValueError:
                raise CliUsageError(
                    f"--partial-event.corrections 第 {index} 项 corrected_at "
                    "必须是 ISO 8601 时间")
            if corr_dt.tzinfo is None:
                raise CliUsageError(
                    f"--partial-event.corrections 第 {index} 项 corrected_at "
                    "必须带时区")
            if corr_dt.astimezone(timezone.utc) > received_dt + timedelta(minutes=5):
                raise CliUsageError(
                    f"--partial-event.corrections 第 {index} 项 corrected_at "
                    "晚于实际当前时间，不得伪造未来更正时间")
            if not str(item.get("reason") or "").strip() or \
                    not str(item.get("field") or "").strip():
                raise CliUsageError(
                    f"--partial-event.corrections 第 {index} 项必须写明 "
                    "field 与 reason")
            normalized_corrections.append({
                "corrected_at": corr_time,
                "corrected_at_utc": corr_dt.astimezone(timezone.utc).isoformat(),
                "field": str(item["field"]).strip(),
                "previous": item["previous"],
                "current": item["current"],
                "reason": str(item["reason"]).strip(),
            })
    normalized = {
        "task_id": str(event["task_id"]).strip(),
        "event_time": stamp_raw,
        "event_time_utc": parsed.astimezone(timezone.utc).isoformat(),
        "trigger_source": source,
        "finding_id": str(event["finding_id"]).strip(),
        "evidence": str(event["evidence"]).strip(),
        # 等义箭头统一成同一规范表示，避免 `->` 与 `→` 产生两个事件身份。
        "status_transition": PARTIAL_TRANSITION_CANONICAL,
        "consult_attempted": consulted,
        "partial_kind": partial_kind,
        "event_received_at": received_dt.astimezone().isoformat(
            timespec="seconds"),
    }
    for key in ("session_id", "source_message_id", "source_message"):
        if event.get(key) is not None and str(event.get(key)).strip():
            normalized[key] = str(event.get(key)).strip()
    if normalized_corrections:
        normalized["corrections"] = normalized_corrections
    # 事件身份沿用原字段集合；只有显式提供的新增来源字段进入身份，旧事件 SHA 不变。
    # corrections 是审计元数据，不改变原事件身份。
    canonical_obj = {key: normalized[key] for key in
                     ("task_id", "event_time", "event_time_utc",
                      "trigger_source", "finding_id", "evidence",
                      "status_transition", "consult_attempted")}
    if "partial_kind" in event:
        canonical_obj["partial_kind"] = partial_kind
    for key in ("session_id", "source_message_id", "source_message"):
        if key in normalized:
            canonical_obj[key] = normalized[key]
    canonical = json.dumps(canonical_obj, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    normalized["event_sha256"] = hashlib.sha256(
        canonical.encode("utf-8")).hexdigest()
    return normalized


def partial_event_facts(event: dict, *, request_key: str, actual_model: str,
                        fallback_used: bool, result: str,
                        error: str = "", transport_entered: bool | None = None,
                        response_received: bool | None = None,
                        journal_status: str = "",
                        binding: dict | None = None) -> dict:
    """把事件与本次调用的真实身份、请求键和结果写在同一块记录里。

    `consult_attempted` 保留已发布含义：事件声明“本次咨询已尝试”，不能单独
    证明请求已发出。传输事实另列 `transport_entered` / `response_received` /
    `consult_journal_status`，`consult_state` 只由这些事实派生，不凭结果猜测。
    """
    facts = {key: event[key] for key in PARTIAL_EVENT_REQUIRED}
    for key in ("session_id", "source_message_id", "source_message",
                "corrections"):
        if event.get(key):
            facts[key] = event[key]
    facts.update({
        "schema": PARTIAL_EVENT_SCHEMA,
        "consult_attempted": bool(event.get("consult_attempted", True)),
        "partial_kind": event.get("partial_kind", "engineering"),
        "event_time_utc": event.get("event_time_utc", ""),
        "event_received_at": event.get("event_received_at", ""),
        "event_sha256": event.get("event_sha256", ""),
        "original_event_sha256": (binding or {}).get(
            "original_event_sha256", event.get("event_sha256", "")),
        "binding_attempt": (binding or {}).get("attempt"),
        "binding_state": (binding or {}).get("state", ""),
        "request_key": request_key,
        "actual_model": actual_model,
        "fallback_used": bool(fallback_used),
        "consult_result": result,
        "transport_entered": transport_entered,
        "response_received": response_received,
        "consult_journal_status": journal_status,
        "consult_state": _consult_state(result, transport_entered,
                                        response_received),
    })
    if error:
        facts["error"] = error
    if binding and binding.get("record_path"):
        facts["record_path"] = binding["record_path"]
    facts["recorded_at"] = _stamp()
    facts["recorded_at_utc"] = datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds")
    facts["source_trace"] = {
        "task_id": facts.get("task_id", ""),
        "session_id": facts.get("session_id", ""),
        "finding_id": facts.get("finding_id", ""),
        "source_message_id": facts.get("source_message_id", ""),
        "source_message": facts.get("source_message", ""),
    }
    try:
        event_dt = datetime.fromisoformat(
            str(facts.get("event_time") or "").replace("Z", "+00:00"))
        received_dt = datetime.fromisoformat(
            str(facts.get("event_received_at") or ""))
        facts["event_confirmation_to_receipt_seconds"] = round(
            (received_dt - event_dt).total_seconds(), 3)
    except (TypeError, ValueError):
        facts["event_confirmation_to_receipt_seconds"] = None
    return facts


def _consult_state(result: str, transport_entered: bool | None,
                   response_received: bool | None) -> str:
    """由“传输是否进入 / 是否收到响应 / 业务结果”派生，不新增平行状态机。

    进入传输层（`transport_entered=true`）只证明调用已经交给传输函数，不证明
    请求已写出（连接建立前的 DNS/拒绝连接同样落在这里）。因此无响应时记
    `send_unknown`，不能记成“已发送”；该状态也禁止仅凭 --force 重发。
    """
    if result == "ok":
        return "succeeded"
    if result == "invalid_identity":
        return "responded"
    if transport_entered is False:
        return "failed_before_send"
    if transport_entered is True and response_received is True:
        return "responded"
    if transport_entered is True:
        return "send_unknown"
    return "unknown"


# ── 首次 PARTIAL 绑定登记区：与 --out 无关的唯一性权威 ────────────────────
# 记录目录可以按任务/子命令切换（--out），绑定唯一性不能随之分裂。登记区放在
# 用户级稳定目录，按 task_id 分文件；同一任务的“查重 + 预留 + 结果提交”由
# 不删除的锁文件串行化。scope 可显式覆盖（测试/隔离验证），因此本机制只承诺
# “同一有效 scope 内唯一”，不宣称跨 scope 或抵抗可修改登记区的同权限用户。
PARTIAL_BINDINGS_SCHEMA = "copilot-partial-bindings/v1"
PARTIAL_SCOPE_ENV = "COPILOT_PARTIAL_SCOPE"
BINDING_STATES = ("reserved", "ok", "invalid_identity", "failed", "unresolved")
BINDING_SUCCESS_STATES = ("ok", "invalid_identity")


def partial_binding_scope() -> str:
    override = str(os.environ.get(PARTIAL_SCOPE_ENV) or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    base = str(os.environ.get("XDG_STATE_HOME") or "").strip()
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(os.path.abspath(os.path.expanduser(base)),
                        "copilot-sol", "partial-events")


def _task_digest(task_id: str) -> str:
    return hashlib.sha256(str(task_id).encode("utf-8")).hexdigest()


def partial_binding_path(task_id: str) -> str:
    return os.path.join(partial_binding_scope(), _task_digest(task_id) + ".json")


def _binding_lock_path(task_id: str) -> str:
    return os.path.join(partial_binding_scope(), ".locks",
                        _task_digest(task_id) + ".lock")


def acquire_partial_binding_lock(task_id: str):
    """非阻塞拿同任务锁；拿不到返回 None（调用方按“进行中”退出 9）。

    锁文件只增不删：删除会让两个进程各自拿到新 inode 的锁。
    """
    if fcntl is None:  # pragma: no cover - POSIX 专用
        raise BindingStateError("当前平台不支持 flock，无法保证首次绑定唯一性")
    path = _binding_lock_path(task_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        handle = open(path, "a+", encoding="utf-8")
    except OSError as exc:
        raise BindingStateError(f"绑定登记区不可用：{exc}") from exc
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    except OSError as exc:
        handle.close()
        raise BindingStateError(f"绑定锁不可用：{exc}") from exc
    return handle


def release_partial_binding_lock(handle) -> None:
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()


def read_partial_binding(task_id: str) -> dict:
    """读取登记；不存在返回空登记，损坏/未知 schema/任务不符一律拒绝发送。"""
    path = partial_binding_path(task_id)
    if not os.path.exists(path):
        return {"schema": PARTIAL_BINDINGS_SCHEMA, "task_id": task_id,
                "original_event_sha256": "", "attempts": [],
                "created_at": "", "updated_at": ""}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise BindingStateError(f"绑定登记不可读：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise BindingStateError(f"绑定登记不是 JSON 对象：{path}")
    if str(data.get("schema") or "") != PARTIAL_BINDINGS_SCHEMA:
        raise BindingStateError(
            f"绑定登记 schema 未知（{data.get('schema')!r}）：{path}")
    if str(data.get("task_id") or "") != str(task_id):
        raise BindingStateError(f"绑定登记 task_id 不符：{path}")
    attempts = data.get("attempts")
    if not isinstance(attempts, list):
        raise BindingStateError(f"绑定登记 attempts 不是数组：{path}")
    for entry in attempts:
        if not isinstance(entry, dict) or entry.get("state") not in BINDING_STATES:
            raise BindingStateError(f"绑定登记含未知尝试状态：{path}")
    original = str(data.get("original_event_sha256") or "")
    if attempts and not original:
        raise BindingStateError(f"绑定登记缺 original_event_sha256：{path}")
    return data


def save_partial_binding(reg: dict) -> None:
    """原子替换 + fsync：宁可保留上一版完整登记，也不留下半截 JSON。"""
    directory = partial_binding_scope()
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        raise BindingStateError(f"绑定登记区不可写：{exc}") from exc
    path = os.path.join(directory, _task_digest(reg["task_id"]) + ".json")
    temporary = path + ".tmp." + str(os.getpid())
    reg["updated_at"] = _stamp()
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(reg, handle, ensure_ascii=False, indent=1,
                      sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise BindingStateError(f"绑定登记写入失败：{exc}") from exc


def append_binding_attempt(task_id: str, event: dict, *, request_key: str,
                           journal_path: str) -> dict:
    """在锁内追加一条未决尝试；首次登记同时冻结原始事件身份。"""
    reg = read_partial_binding(task_id)
    if not reg.get("attempts"):
        reg["created_at"] = _stamp()
    if not reg.get("original_event_sha256"):
        reg["original_event_sha256"] = event["event_sha256"]
    entry = {
        "attempt": len(reg["attempts"]) + 1,
        "state": "reserved",
        "event_sha256": event["event_sha256"],
        "event": {key: event.get(key) for key in PARTIAL_EVENT_REQUIRED},
        "request_key": request_key,
        "journal_path": journal_path,
        "record_path": "",
        "consult_result": "",
        "transport_entered": None,
        "response_received": None,
        "error": "",
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "at": _stamp(),
    }
    reg["attempts"].append(entry)
    save_partial_binding(reg)
    return entry


def update_binding_attempt(task_id: str, attempt: int, **fields) -> dict:
    reg = read_partial_binding(task_id)
    for entry in reg["attempts"]:
        if entry.get("attempt") == attempt:
            entry.update(fields)
            entry["updated_at"] = _stamp()
            save_partial_binding(reg)
            return entry
    raise BindingStateError(f"绑定登记找不到 attempt={attempt}："
                            f"{partial_binding_path(task_id)}")


def _inspect_journal_file(path: str) -> tuple[str, dict | None, str]:
    """严格读取 journal：`absent` / `ok` / `broken`。

    “读不到”不等于“不存在”：只有 lstat 明确 ENOENT 才是 absent；权限不足、
    I/O 错误、截断/非法 JSON、非普通文件、未知 schema 或未知 status 一律
    broken。调用方对 broken 失败关闭，不能把它当成“从未调用”而自动重发。
    """
    if not path:
        return "broken", None, "empty-path"
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "absent", None, ""
    except OSError as exc:
        return "broken", None, f"lstat:{exc.errno}:{exc.strerror}"
    if not stat.S_ISREG(info.st_mode):
        kind = ("symlink" if stat.S_ISLNK(info.st_mode)
                else "directory" if stat.S_ISDIR(info.st_mode)
                else "non-regular")
        return "broken", None, f"not-regular-file:{kind}"
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        return "broken", None, f"read:{exc.errno}:{exc.strerror}"
    except ValueError:
        return "broken", None, "invalid-json"
    if not isinstance(data, dict):
        return "broken", None, "not-a-mapping"
    schema = str(data.get("schema") or "")
    if schema and schema != CALL_JOURNAL_SCHEMA:
        return "broken", None, f"unknown-schema:{schema}"
    status_value = str(data.get("status") or "")
    if status_value not in JOURNAL_STATUS_LABELS:
        return "broken", None, f"unknown-status:{status_value or '(missing)'}"
    return "ok", data, ""


def _journal_owned(data: dict, *, request_key: str = "",
                   event_sha256: str = "") -> str:
    """归属校验：journal 里显式写了身份却与本请求不符时不可作为重试证据。"""
    stored_key = str(data.get("request_key") or "")
    if request_key and stored_key and stored_key != request_key:
        return "request-key-mismatch"
    block = data.get("partial_event")
    stored_sha = (str(block.get("event_sha256") or "")
                  if isinstance(block, dict) else "")
    if event_sha256 and stored_sha and stored_sha != event_sha256:
        return "event-identity-mismatch"
    return ""


def _journal_at(path: str, *, request_key: str = "",
                event_sha256: str = "") -> dict | None:
    """读取指定路径的 journal：不可用（缺失/损坏/归属不符）一律返回 None。"""
    state, data, _reason = _inspect_journal_file(path)
    if state != "ok":
        return None
    if _journal_owned(data, request_key=request_key,
                      event_sha256=event_sha256):
        return None
    return data


def _reconcile_pending_attempt(task_id: str, entry: dict) -> str:
    """恢复未决尝试：只在本地证据能证明结果/未发送时收敛，否则保持未决。

    返回 `duplicate`（已成功，禁止重发）、`not_sent`（可走失败重试判定）、
    `unresolved`（发送结果不明，禁止仅凭 --force 接管）。
    """
    journal = _journal_at(
        str(entry.get("journal_path") or ""),
        request_key=str(entry.get("request_key") or ""),
        event_sha256=str(entry.get("event_sha256") or ""))
    if journal is None:
        return "unresolved"
    status = str(journal.get("status") or "")
    if status == JOURNAL_COMPLETED:
        record_path = str(journal.get("record_path") or "")
        try:
            with open(record_path, encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            return "unresolved"
        block = record.get("partial_event") if isinstance(record, dict) else None
        if not isinstance(block, dict):
            return "unresolved"
        if str(block.get("event_sha256") or "") != str(entry.get("event_sha256")):
            return "unresolved"
        update_binding_attempt(
            task_id, int(entry["attempt"]), state="ok",
            record_path=record_path,
            consult_result=str(block.get("consult_result") or "ok"),
            transport_entered=True, response_received=True, error="")
        return "duplicate"
    if status in (JOURNAL_PREPARED, JOURNAL_NOT_SENT):
        # journal 在发送前落盘，send hook 之前中断/失败 → 传输层未进入。
        update_binding_attempt(
            task_id, int(entry["attempt"]), state="failed",
            transport_entered=False, response_received=None,
            consult_result="failed", error=status or "interrupted")
        return "not_sent"
    if status == JOURNAL_INVALID:
        update_binding_attempt(
            task_id, int(entry["attempt"]), state="failed",
            transport_entered=True, response_received=True,
            consult_result="invalid_identity", error=status)
        return "unresolved"
    # in_flight / response_lost / indeterminate / 未知：无法证明未发送。
    update_binding_attempt(
        task_id, int(entry["attempt"]), state="unresolved",
        transport_entered=True, consult_result="failed", error=status)
    return "unresolved"


def partial_binding_decision(task_id: str, reg: dict, event: dict, *,
                             force: bool) -> tuple[str, dict | None]:
    """锁内判定：new / retry / duplicate / conflict / retry_requires_force /
    unresolved。调用方按返回值决定 rc 与提示，不在这里发请求。"""
    digest = event["event_sha256"]
    original = str(reg.get("original_event_sha256") or "")
    if original and original != digest:
        return "conflict", None
    attempts = reg.get("attempts") or []
    terminal = [item for item in attempts
                if item.get("state") in BINDING_SUCCESS_STATES]
    if terminal:
        return "duplicate", terminal[-1]
    pending = [item for item in attempts
               if item.get("state") in ("reserved", "unresolved")]
    if pending:
        outcome = _reconcile_pending_attempt(task_id, pending[-1])
        reg = read_partial_binding(task_id)
        if outcome == "duplicate":
            return "duplicate", [item for item in reg["attempts"]
                                 if item.get("state") in BINDING_SUCCESS_STATES][-1]
        if outcome != "not_sent":
            return "unresolved", pending[-1]
        attempts = reg.get("attempts") or []
    failed = [item for item in attempts if item.get("state") == "failed"]
    if failed:
        last = failed[-1]
        # 重试许可不能只信登记里的布尔值：必须仍有一份可读 journal 证明上次
        # 停在发送之前。否则（journal 丢失/损坏/已被推进到 in_flight）一律按
        # 未决处理，防止“尝试记录已写、journal 终态未提交”的崩溃窗口被 --force
        # 当成未发送而重复付费。
        journal = _journal_at(
            str(last.get("journal_path") or ""),
            request_key=str(last.get("request_key") or ""))
        journal_status = str((journal or {}).get("status") or "")
        if (last.get("transport_entered") is not False
                or journal_status not in (JOURNAL_PREPARED, JOURNAL_NOT_SENT)):
            return "unresolved", last
        if not force:
            return "retry_requires_force", last
        return "retry", last
    return "new", None


def find_partial_binding(out_dir: str, task_id: str) -> tuple[str, dict] | None:
    """查找同一 task_id 的既有首次绑定：登记区优先，当前 out 历史记录兜底。

    登记区与 `--out` 无关，换目录不能绕过；当前 out 扫描只用于兼容修复前写入
    的记录，不能反过来覆盖登记区的终态。
    """
    reg = read_partial_binding(task_id)
    terminal = [item for item in reg.get("attempts") or []
                if item.get("state") in BINDING_SUCCESS_STATES]
    if terminal:
        entry = terminal[-1]
        return (str(entry.get("record_path") or partial_binding_path(task_id)),
                _binding_entry_block(entry))
    fallback = None
    if os.path.isdir(out_dir):
        for name in sorted(os.listdir(out_dir)):
            if not name.endswith(".json"):
                continue
            path = os.path.join(out_dir, name)
            try:
                with open(path, encoding="utf-8") as handle:
                    record = json.load(handle)
            except (OSError, ValueError):
                continue
            block = (record.get("partial_event")
                     if isinstance(record, dict) else None)
            if not isinstance(block, dict):
                continue
            if str(block.get("task_id") or "") != task_id:
                continue
            result = str(block.get("consult_result") or "")
            if result in BINDING_SUCCESS_STATES:
                return path, block
            if result == "failed" and fallback is None:
                fallback = (path, block)
    if fallback is not None:
        return fallback
    failed = [item for item in reg.get("attempts") or []
              if item.get("state") == "failed"]
    if failed:
        return partial_binding_path(task_id), _binding_entry_block(failed[-1])
    return None


def _binding_entry_block(entry: dict) -> dict:
    state = str(entry.get("state") or "")
    return {
        "schema": PARTIAL_EVENT_SCHEMA,
        "task_id": (entry.get("event") or {}).get("task_id", ""),
        "event_sha256": entry.get("event_sha256", ""),
        "consult_result": (str(entry.get("consult_result") or "")
                           or ("ok" if state in BINDING_SUCCESS_STATES
                               else "failed")),
        "binding_state": state,
        "record_path": entry.get("record_path", ""),
        "error": entry.get("error", ""),
    }


def load_criteria(path: str) -> list[dict]:
    """完成条件文件：JSON 数组 / `{"criteria": [...]}` / 逐行 `C1: 文本`。

    特殊值 `original` 表示原始合同 C1–C10，`v113` 表示 V11.3.0 版本化合同
    （两者唯一合法来源都在 `sol_call.py`，分别管理）。自定义文件的编号由任务
    自行定义：V5.4 的 ACCEPTANCE 就按 C1、C2、C3 编号，因此文件里的 C1..Cn 不再
    被当作保留编号比对；只有显式 `--criteria original` / `--criteria v113` 才绑定
    历史合同正文，并由 `validate_contract_criteria` 逐字校验。
    """
    mode = str(path or "").strip().lower()
    if mode == SC.CONTRACT_MODE:
        return SC.original_criteria()
    if mode == SC.RELEASE_CONTRACT_ID:
        return SC.release_criteria()
    text = read_text(path, "--criteria")
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise CliUsageError(f"--criteria 不是合法 JSON：{exc}")
        if isinstance(value, dict):
            value = value.get("criteria")
        if not isinstance(value, list):
            raise CliUsageError("--criteria 必须是数组或含 criteria 数组的对象")
        rows = []
        for index, item in enumerate(value, start=1):
            if isinstance(item, str):
                rows.append({"id": f"A{index}", "text": item})
            elif isinstance(item, dict):
                row = {"id": str(item.get("id") or f"A{index}"),
                       "text": str(item.get("text")
                                   or item.get("description") or ""),
                       "status": str(item.get("status") or "")}
                for key in ("owner", "check", "evidence"):
                    if item.get(key):
                        row[key] = str(item[key])
                rows.append(row)
            else:
                raise CliUsageError("--criteria 元素必须是字符串或对象")
        return rows
    rows = []
    for line in text.splitlines():
        item = line.strip().lstrip("-*").strip()
        if not item:
            continue
        cid, sep, rest = item.partition(":")
        if sep and cid.strip():
            rows.append({"id": cid.strip(), "text": rest.strip() or cid.strip()})
        else:
            rows.append({"id": f"A{len(rows) + 1}", "text": item})
    if not rows:
        raise CliUsageError("--criteria 为空：最终裁定必须逐项对照强制完成条件")
    return rows


def require_force_reason(args: argparse.Namespace) -> None:
    """强制重跑必须说明“哪里变了”：没有理由的 --force 是重复付费与重复评审的入口。"""
    if getattr(args, "force", False) and not str(args.reason or "").strip():
        print(
            "sol-error: force_reason_required: --force 必须同时给出 --reason：写明材料/"
            "候选/条件/问题相较上次的实质变化点（只改措辞、只重跑同一份材料不构成"
            "变化点）。未发送请求。", file=sys.stderr)
        raise SystemExit(2)


# ── 记录输出 ───────────────────────────────────────────────────────────────
def _stamp() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _out_dir(path: str) -> str:
    target = os.path.abspath(os.path.expanduser(path or DEFAULT_OUT))
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        raise CliFsError(f"输出目录不可用（创建失败）：{target}：{exc}") from None
    return target


# ── 调用日志（journal）：发送前登记、原文优先落盘、中断不盲重发 ──────────────
# 只回答三个事实：请求是否真的发出、是否收到可核对原文、是否已经产出有效记录。
# HTTP 200 或上游已经产生 usage 都不等于存在有效裁定——status 只有在解析成功并写下
# 记录之后才是 completed。journal 写到 out_dir 下（默认 .copilot-sol，已 Git 忽略），
# 复用现有记录输出位置，不新建数据库、后台服务或第二套状态机。
CALL_JOURNAL_SCHEMA = "copilot-sol-call-journal/v1"
JOURNAL_DIRNAME = "journal"
JOURNAL_PREPARED = "prepared"
JOURNAL_IN_FLIGHT = "in_flight"
JOURNAL_COMPLETED = "completed"
JOURNAL_INVALID = "invalid"
JOURNAL_RESPONSE_LOST = "response_lost"
JOURNAL_NOT_SENT = "not_sent"
JOURNAL_INDETERMINATE = "indeterminate"
JOURNAL_STATUS_LABELS = {
    JOURNAL_PREPARED: "已登记、尚未进入传输",
    # 进入传输函数不等于请求已经写出：连接建立前的 DNS/拒绝连接同样停在
    # in_flight。这里只陈述已核实的事实，不推断上游是否收到请求。
    JOURNAL_IN_FLIGHT: "已进入传输，但未拿到可核对原文（发送结果未知）",
    JOURNAL_COMPLETED: "已解析并写入记录",
    JOURNAL_INVALID: "收到原文但被拒绝或不可解析（原文已保全）",
    JOURNAL_RESPONSE_LOST: "已进入传输，没有拿到可核对原文（发送结果未知）",
    JOURNAL_NOT_SENT: "发送前失败，未进入传输",
    JOURNAL_INDETERMINATE: "中断且无法判定是否产生有效结果",
}
# 未收敛状态：不能自动重发同一请求，除非显式 --force --reason。
JOURNAL_UNRESOLVED = (JOURNAL_PREPARED, JOURNAL_IN_FLIGHT,
                      JOURNAL_RESPONSE_LOST, JOURNAL_INDETERMINATE)


def journal_path(out_dir: str, request_key: str) -> str:
    return os.path.join(out_dir, JOURNAL_DIRNAME,
                        f"{str(request_key or '')[:32] or 'unknown'}.json")


def _fsync_dir(path: str, *, strict: bool = False) -> bool:
    """同步目录项。

    部分文件系统不支持对目录 fsync（EINVAL/ENOTSUP），这不算失败；其余错误在
    `strict` 下抛出——发送前的关键状态不能带着“目录项可能未持久化”的不确定性
    进入网络。
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        if strict:
            raise
        return False
    try:
        os.fsync(fd)
        return True
    except OSError as exc:
        if strict and exc.errno not in (errno.EINVAL, errno.ENOTSUP,
                                        errno.EOPNOTSUPP, errno.EBADF):
            raise
        return False
    finally:
        os.close(fd)


def _journal_lock_path(path: str) -> str:
    return path + ".lock"


def acquire_journal_lock(path: str):
    """非阻塞 per-request 锁：检查 → 发送 → 终态提交期间串行化同一请求。

    拿不到锁返回 None（调用方按“另一进程正在处理”退出 9，不等待、不发送）。
    锁文件只增不删：删除会让两个进程各自拿到新 inode 的锁。
    """
    if fcntl is None:  # pragma: no cover - POSIX 专用
        raise CliFsError("当前平台不支持 flock，无法保证同一请求的并发安全；"
                         "未发送请求。")
    lock_path = _journal_lock_path(path)
    try:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        handle = open(lock_path, "a+", encoding="utf-8")
    except OSError as exc:
        raise CliFsError(f"journal 锁不可用：{lock_path}：{exc}") from None
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    except OSError as exc:
        handle.close()
        raise CliFsError(f"journal 锁不可用：{lock_path}：{exc}") from None
    return handle


def release_journal_lock(handle) -> None:
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()


def inspect_journal(out_dir: str, request_key: str) -> tuple[str, dict | None, str]:
    """读取同一请求的 journal：`absent` / `ok` / `broken`（含归属校验）。"""
    state, data, reason = _inspect_journal_file(
        journal_path(out_dir, request_key))
    if state == "ok":
        reason = _journal_owned(data, request_key=request_key)
        if reason:
            return "broken", None, reason
    return state, data, reason


def archive_journal(path: str) -> str:
    """覆盖前把旧 journal **复制**留档：中断证据不因重试被销毁。

    不把主路径移走：主路径只由 `os.replace` 原子替换，避免“旧日志已归档、
    新状态尚未写入”之间出现路径消失，被后来的进程误判成从未调用而自动重发。
    复制失败且源文件存在时抛出 CliFsError——宁可停止，也不静默销毁发送结果
    不明的证据。
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise CliFsError(f"旧 journal 状态不明，拒绝覆盖：{path}：{exc}") from None
    if stat.S_ISDIR(info.st_mode):
        # 目录不是可用 journal：留给后续 os.replace 失败关闭，不在这里删除。
        return ""
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
        return ""
    stem, ext = os.path.splitext(path)
    target = f"{stem}.{_stamp()}{ext}"
    directory = os.path.dirname(path) or "."
    temporary = ""
    try:
        with open(path, encoding="utf-8") as source:
            raw = source.read()
        handle, temporary = tempfile.mkstemp(
            dir=directory, prefix=os.path.basename(target) + ".tmp.")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = ""
        _fsync_dir(directory, strict=False)
    except OSError as exc:
        raise CliFsError(f"旧 journal 留档失败，拒绝覆盖：{path}：{exc}") from None
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return target


def unresolved_call(out_dir: str, request_key: str) -> dict | None:
    """返回会阻止自动重发的既有调用。

    只有明确不存在才返回 None。损坏/不可读/归属不明的 journal 同样阻止重发
    （保守失败关闭）；`completed` 但没有可核对记录文件也按无法确认处理。
    """
    path = journal_path(out_dir, request_key)
    state, prior, reason = inspect_journal(out_dir, request_key)
    if state == "absent":
        return None
    if state == "broken":
        return {"path": path, "broken": True, "broken_reason": reason}
    status = str(prior.get("status") or "")
    if status in JOURNAL_UNRESOLVED:
        return prior
    if status == JOURNAL_COMPLETED:
        record_path = str(prior.get("record_path") or "")
        if not record_path or not os.path.isfile(record_path):
            return dict(prior, broken=True, broken_reason=(
                "completed-without-record" if not record_path
                else "completed-record-missing"))
    return None


def _journal_disk_status(out_dir: str, request_key: str) -> str:
    """诊断用：只报告磁盘上可读到的 journal 状态，绝不据此放行发送。"""
    try:
        state, data, reason = inspect_journal(out_dir, request_key)
    except Exception:  # noqa: BLE001 - 诊断信息不得掩盖原始异常
        return "(unreadable)"
    if state == "ok" and isinstance(data, dict):
        return str(data.get("status") or "(missing)")
    if state == "absent":
        return "(absent)"
    return f"(unusable: {reason or 'unknown'})"


def render_unresolved_call(prior: dict, path: str) -> str:
    """未收敛调用的说明：先核实本地证据，再决定是否显式重试。"""
    if prior.get("broken"):
        reason = str(prior.get("broken_reason") or "unreadable")
        lines = [
            "call-indeterminate: 相同请求的本地 journal 存在但不可用"
            "（损坏/不可读/归属不明/记录缺失），未自动重发。",
            f"  journal: {path}",
            f"  problem: {reason}",
            f"  status: {prior.get('status') or '(unknown)'}",
            f"  requested_model: {prior.get('requested_model') or ''}",
            f"  request_sha256: {prior.get('request_sha256') or ''}",
            "  journal 损坏、不可读或归属不明时无法证明请求尚未发送：本轮禁止"
            "自动或显式重发（--force 也不放行），也不删除、不覆盖该文件。"
            "先人工核对该文件与已有记录（必要时恢复到可读状态），再由你决定"
            "后续动作；工具不会替你销毁这份证据。",
        ]
        return "\n".join(lines)
    status = str(prior.get("status") or "")
    label = JOURNAL_STATUS_LABELS.get(status, status or "(missing)")
    raw = prior.get("raw") if isinstance(prior.get("raw"), dict) else {}
    raw_sha = str(raw.get("reply_sha256") or "")
    lines = [
        "call-indeterminate: 相同请求已有未收敛的调用记录，未自动重发。",
        f"  journal: {path}",
        f"  status: {status}（{label}）",
        f"  requested_model: {prior.get('requested_model') or ''}",
        f"  request_sha256: {prior.get('request_sha256') or ''}",
        f"  raw_saved: {'yes reply_sha256=' + raw_sha if raw_sha else 'no'}",
        f"  record_path: {prior.get('record_path') or '(none)'}",
        "  先核对已有记录与 journal：status=completed 且记录通过核验时直接复用；"
        "原文已保全但没有有效记录时，不要盲目重发。确认没有有效结果且确有必要"
        "重试时，用 --force --reason \"...\" 说明变化点或重试理由。",
    ]
    return "\n".join(lines)


class CallJournal:
    """一次真实调用的本地日志：发送前登记，收到原文立刻落盘（解析之前）。"""

    def __init__(self, out_dir: str, *, request_key: str, mode: str,
                 materials_sha256: str, candidate_sha256: str,
                 requested_model: str, request_inputs: dict,
                 problem_type: str = ""):
        self.path = journal_path(out_dir, request_key)
        self._saved = False
        now = _stamp()
        self.state = {
            "schema": CALL_JOURNAL_SCHEMA,
            "request_key": request_key,
            "request_inputs": dict(request_inputs or {}),
            "mode": mode,
            "problem_type": problem_type,
            "materials_sha256": materials_sha256,
            "candidate_sha256": candidate_sha256,
            "requested_model": requested_model,
            "reasoning_effort": str(
                (request_inputs or {}).get("reasoning_effort") or ""),
            "status": JOURNAL_PREPARED,
            "attempts": 0,
            "request_sha256": "",
            "raw": None,
            "raw_responses": [],
            "events": [],
            "copilot_version": __version__,
            "created_at": now,
            "updated_at": now,
        }

    def save(self) -> None:
        """原子持久化：唯一临时文件 + 文件 fsync + 原子替换 + 目录 fsync。

        中断时宁可保留上一版完整 journal，也不留下半截 JSON；唯一临时名避免同一
        请求的并发写互相覆盖。首次写入前把旧日志**复制**留档（不移动主路径），
        否则“归档完成、新状态未写入”之间的路径消失会被误判成从未调用。目录项
        持久化失败按 I/O 失败处理（退出码 7）：发送前的关键状态不能带着“可能
        未落盘”的不确定性进入网络。
        """
        if not self._saved:
            archive_journal(self.path)
            self._saved = True
        directory = os.path.dirname(self.path) or "."
        temporary = ""
        try:
            os.makedirs(directory, exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                dir=directory, prefix=os.path.basename(self.path) + ".tmp.")
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(self.state, stream, ensure_ascii=False, indent=1,
                          sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = ""
            _fsync_dir(directory, strict=True)
        except CliFsError:
            raise
        except OSError as exc:
            # 落盘失败不能当作已登记：调用方按退出码 7 处理，且不据此认为请求
            # 未发送。磁盘上的旧 journal（若有）保持原状，不做破坏性清理。
            raise CliFsError(f"journal 写入失败：{self.path}：{exc}") from None
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def _raw_entry(self, event: dict, at: str) -> dict:
        text = str(event.get("reply_text") or "")
        return {
            "reply_text": text,
            "reply_sha256": str(event.get("reply_sha256") or ""),
            "reply_chars": len(text),
            "response_id": str(event.get("response_id") or ""),
            "model_resolved": str(event.get("model_resolved") or ""),
            "http_status": int(event.get("http_status") or 0),
            "reply_source": str(event.get("reply_source") or ""),
            "reasoning": (event.get("reasoning")
                          if isinstance(event.get("reasoning"), dict) else {}),
            "usage": (event.get("usage")
                      if isinstance(event.get("usage"), dict) else {}),
            "request_id": str(event.get("request_id") or ""),
            "trace_id": str(event.get("trace_id") or ""),
            "latency_ms": event.get("latency_ms"),
            "saved_at": at,
        }

    def hook(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        phase = str(event.get("phase") or "")
        at = _stamp()
        entry = {"at": at, "phase": phase}
        for key in ("model", "mode", "request_sha256", "reply_sha256",
                    "response_id", "model_resolved", "http_status",
                    "reply_source", "request_attempted", "send_observed",
                    "response_received", "error", "latency_ms"):
            if key in event:
                entry[key] = event[key]
        self.state["events"].append(entry)
        if phase == "send":
            self.state["status"] = JOURNAL_IN_FLIGHT
            self.state["attempts"] = int(self.state.get("attempts") or 0) + 1
            self.state["request_sha256"] = str(event.get("request_sha256") or "")
            self.state["sent_at"] = at
        elif phase == "raw":
            raw = self._raw_entry(event, at)
            self.state["raw"] = raw
            self.state["raw_responses"].append(raw)
            # 原文已保全，但还没解析/裁定校验：不是 completed。
            self.state["status"] = JOURNAL_IN_FLIGHT
        elif phase == "attempt_failed":
            if str(event.get("reply_text") or ""):
                raw = self._raw_entry(event, at)
                self.state["raw"] = raw
                self.state["raw_responses"].append(raw)
                self.state["status"] = JOURNAL_INVALID
            elif event.get("request_attempted"):
                self.state["status"] = JOURNAL_RESPONSE_LOST
            else:
                self.state["status"] = JOURNAL_NOT_SENT
            self.state["last_error"] = str(event.get("error") or "")
        self.save()

    def finish(self, status: str, *, record_path: str = "", error: str = "",
               extra: dict | None = None) -> None:
        self.state["status"] = status
        if record_path:
            self.state["record_path"] = record_path
        if error:
            self.state["last_error"] = str(error)
        if extra:
            self.state.update(extra)
        self.state["updated_at"] = _stamp()
        self.save()


def journal_failure_status(journal: CallJournal, exc: Exception) -> str:
    """失败落 journal：原文已在 → invalid；进入传输无原文 → response_lost。

    `response_lost` 只表示“已进入传输、但没有可核对原文”，不表示确认发出。
    """
    raw = journal.state.get("raw")
    if isinstance(raw, dict) and str(raw.get("reply_text") or ""):
        return JOURNAL_INVALID
    if bool(getattr(exc, "request_attempted", False)):
        return JOURNAL_RESPONSE_LOST
    return JOURNAL_NOT_SENT


def mark_interrupted(journal: CallJournal) -> None:
    """进程被中断（Ctrl-C、宿主退出等）：无法判定上游是否已产生结果。

    此时既不能声称调用失败（请求可能已被处理），也不能声称有结论；标
    `indeterminate` 让同键请求停下，等核实已有原文/上游状态后再决定是否重试。
    写日志失败不掩盖原始异常。
    """
    try:
        journal.finish(JOURNAL_INDETERMINATE, error="interrupted")
    except Exception:
        pass


def _safe_finish(journal: CallJournal, status: str, *, record_path: str = "",
                 error: str = "", extra: dict | None = None) -> str:
    """收敛 journal 状态；失败返回说明而不是抛出。

    用于“退出码已经由更根本的原因决定”的分支（如绑定登记失败仍须以 9 退出）：
    journal 终态写不进去只能如实报告，不能掩盖原错误，也不能假装已收敛。
    """
    try:
        journal.finish(status, record_path=record_path, error=error, extra=extra)
    except CliFsError as exc:
        return str(exc)
    return ""


def write_failure(out_dir: str, *, mode: str, exc: Exception,
                  materials: str, candidate: dict | None,
                  model: str, request_key: str = "",
                  extra: dict | None = None) -> str:
    """失败也留证据：只记录事实，不写 verdict（失败不能被当成裁定）。

    如果失败发生在**收到回复之后**（身份不符、解析失败、候选回显不符），已收到的
    原文与摘要同样落盘：失败不销毁证据。
    """
    attempts = [item for item in (getattr(exc, "attempts", []) or [])
                if isinstance(item, dict)]
    # 失败记录也必须如实写出“实际打到了哪个模型、是否发生兜底”：把这两个字段写死
    # 成空 / False，会让一次兜底失败看起来像一次主模型失败。
    actual = str(getattr(exc, "model_resolved", "") or "")
    attempted_models = [str(item.get("model") or "") for item in attempts]
    fallback_used = any(attempted != model for attempted in attempted_models)
    fallback_tier = getattr(exc, "fallback_tier", None)
    if not isinstance(fallback_tier, int):
        tiers = [item.get("fallback_tier") for item in attempts
                 if isinstance(item.get("fallback_tier"), int)]
        fallback_tier = (tiers[-1] if tiers
                         else max(len(attempts) - 1, 0))
    fallback_model = (attempted_models[-1]
                      if fallback_used and attempted_models else "")
    record = {
        "schema": SC.SCHEMA_VERSION,
        "mode": mode,
        "ok": False,
        "requested_model": model,
        "actual_model": actual,
        "fallback_used": fallback_used,
        "fallback_model": fallback_model,
        "fallback_tier": int(fallback_tier),
        "fallback_allowed": bool(getattr(exc, "fallback_allowed", False)),
        "fallback_reason": str(getattr(exc, "fallback_reason", "") or ""),
        "response_valid": False,
        "attempts": attempts,
        "attempts_count": len(attempts),
        "model_attempt_order": attempted_models,
        "error": str(getattr(exc, "code", "") or type(exc).__name__),
        "error_class": str(getattr(exc, "error_class", "") or ""),
        "http_status": getattr(exc, "http_status", None),
        "detail": str(getattr(exc, "detail", "") or ""),
        "materials_sha256": hashlib.sha256(materials.encode("utf-8")).hexdigest(),
        "candidate_sha256": str((candidate or {}).get("candidate_sha256") or ""),
        "request_key": request_key,
        "copilot_version": __version__,
        "failed_at": _stamp(),
        **SC.runtime_provenance(os.path.abspath(__file__)),
    }
    reply_text = getattr(exc, "reply_text", "")
    if isinstance(reply_text, str) and reply_text:
        record["reply_text"] = reply_text
        record["reply_sha256"] = str(getattr(exc, "reply_sha256", "") or "")
        record["reply_chars"] = len(reply_text)
        # 失败原文可能来自上游正文、HTTP 响应体或响应信封：来源必须写明，
        # 不能把“解析失败时保存的响应体”当成模型原文。
        record["reply_source"] = str(getattr(exc, "reply_source", "") or "")
    config = getattr(exc, "reasoning_config", None)
    if isinstance(config, dict):
        record["reasoning_config"] = dict(config)
        record["reasoning_effort"] = str(
            config.get("resolved_effort") or config.get("serialized_effort") or "")
        record["reasoning_mode"] = SC.REASONING_MODE
        if getattr(exc, "request_sha256", ""):
            record["request_sha256"] = str(exc.request_sha256)
        elif config.get("request_sha256"):
            record["request_sha256"] = str(config.get("request_sha256"))
    if getattr(exc, "response_id", ""):
        record["response_id"] = str(exc.response_id)
    # 中性身份块与成功记录同形；失败也如实写出打到哪个模型、是否兜底。
    record["model_identity"] = {
        "requested_model": model,
        "actual_model": actual,
        "fallback_used": fallback_used,
        "identity_valid": None,
        "response_valid": False,
        "reply_sha256": str(record.get("reply_sha256") or ""),
    }
    for key, value in (extra or {}).items():
        if value is not None:
            record.setdefault(key, value)
    stem = f"{_stamp()}-{mode.lower()}-failed-{record['materials_sha256'][:8]}"
    payload = json.dumps(record, ensure_ascii=False, indent=1,
                         sort_keys=True) + "\n"
    index = 0
    while True:
        candidate = stem if index == 0 else f"{stem}-{index}"
        path = os.path.join(out_dir, candidate + ".json")
        try:
            _write_exclusive(path, payload)
            return path
        except FileExistsError:
            # 并发/同秒冲突：换下一个唯一名字，绝不覆盖既有失败记录。
            index += 1
            continue
        except OSError as exc:
            raise CliFsError(f"失败记录写入失败：{path}：{exc}") from None


def _write_exclusive(path: str, text: str) -> None:
    """排他创建并写入完整内容；路径已存在抛出 FileExistsError，不覆盖历史。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    created = True
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        created = False
    finally:
        if created:
            try:
                os.unlink(path)
            except OSError:
                pass


def unique_stem(out_dir: str, stem: str) -> str:
    """兼容查询：返回当前未被占用的自动记录名（真正写入仍用排他创建）。"""
    candidate = stem
    index = 1
    while os.path.exists(os.path.join(out_dir, candidate + ".json")):
        index += 1
        candidate = f"{stem}-{index}"
    return candidate


def write_record(out_dir: str, record: dict, *, name: str = "") -> tuple[str, str]:
    mode = str(record.get("mode") or "consult").lower()
    digest = str(record.get("prompt_sha256")
                 or record.get("materials_sha256") or "")[:8]
    base_stem = name or f"{_stamp()}-{mode}-{digest}"
    # 记录自报调用器版本：历史记录与当前制品的证据要能区分（例如三态夹具）。
    record.setdefault("copilot_version", __version__)
    # O10：由实际写记录的 CLI 入口覆盖为当前脚本字节摘要，不保存绝对路径。
    record.update(SC.runtime_provenance(os.path.abspath(__file__)))
    payload = json.dumps(record, ensure_ascii=False, indent=1,
                         sort_keys=True) + "\n"
    markdown = render_markdown(record)
    index = 0
    while True:
        stem = base_stem if index == 0 else f"{base_stem}-{index}"
        json_path = os.path.join(out_dir, stem + ".json")
        md_path = os.path.join(out_dir, stem + ".md")
        try:
            _write_exclusive(json_path, payload)
        except FileExistsError:
            if name:
                # 显式同名：明确拒绝覆盖，不静默改写历史记录。
                raise CliFsError(
                    f"调用记录已存在，拒绝覆盖：{json_path}") from None
            index += 1
            continue
        except OSError as exc:
            # 记录写入失败不是成功：调用方据此返回 7，且不把 journal 标成 completed。
            raise CliFsError(f"调用记录写入失败：{json_path}：{exc}") from None
        try:
            _write_exclusive(md_path, markdown)
        except FileExistsError:
            try:
                os.unlink(json_path)
            except OSError:
                pass
            raise CliFsError(
                f"调用报告已存在，拒绝覆盖：{md_path}") from None
        except OSError as exc:
            try:
                os.unlink(json_path)
            except OSError:
                pass
            raise CliFsError(f"调用记录写入失败：{md_path}：{exc}") from None
        return json_path, md_path


def _bullets(items: list[str], empty: str = "（无）") -> list[str]:
    return [f"- {item}" for item in items] if items else [empty]


def _invalid_reasons(record: dict) -> list[str]:
    """无效裁定的可见原因（只用于人读报告标题与结论行，不改变记录字段）。"""
    reasons: list[str] = []
    if record.get("response_valid") is False:
        reasons.append("响应无效")
    if record.get("identity_valid") is False:
        reasons.append("模型身份不符")
    drift = record.get("candidate_drift")
    if isinstance(drift, dict) and drift:
        reasons.append("调用期间候选漂移")
    problems = [str(item) for item in record.get("binding_problems") or [] if item]
    criteria = [str(item) for item in record.get("criteria_problems") or [] if item]
    problems = [item for item in problems if item not in criteria]
    if problems:
        reasons.append("绑定问题:" + ",".join(problems))
    if criteria:
        reasons.append("条件问题:" + ",".join(criteria))
    adjusted = [str(item) for item in record.get("verdict_adjusted") or [] if item]
    if adjusted:
        reasons.append("确定性收窄:" + ",".join(adjusted))
    return reasons or ["未通过有效性校验"]


def _consult_result_valid(record: dict) -> bool:
    """CONSULT 结果是否可作为建议消费：与正式记录/传输层使用同一判定。"""
    return bool(SC.consult_result_validity(record).get("valid"))


def _consult_invalid_reasons(record: dict) -> list[str]:
    status = SC.consult_result_validity(record)
    return list(status.get("reasons") or ["未通过有效性校验"])


def _reasoning_lines(record: dict) -> list[str]:
    """推理强度证据分层：请求参数已验证 ≠ 上游实际算力已独立验证。"""
    effort = record.get("reasoning_effort")
    evidence = record.get("reasoning_evidence")
    if isinstance(evidence, dict):
        level = str(evidence.get("level") or "")
        echo = evidence.get("upstream_echo") or {}
        if level == "request+echo":
            return [f"- 推理强度：{effort}（请求参数已验证；上游回显 "
                    f"effort={echo.get('effort')}/mode={echo.get('mode')} 一致——"
                    "回显只证明服务端接受了该参数，不等于对上游实际算力的独立验证）"]
        return [f"- 推理强度：{effort}（仅请求参数已验证：出站请求显式携带 {effort} 并绑定"
                " request_sha256；上游未回显 effort/mode，未做上游验证）"]
    # 历史记录（11.6.0 之前）没有证据分层字段：照原样展示回显，不追加新主张。
    return [f"- 推理强度：{effort}（回显 {record.get('reasoning_resolved')}）"]


def _next_step_lines(next_step: object) -> list[str]:
    """把 REVIEW 的可选 next_step 渲染为确定性条目；缺失返回空列表。"""
    if not isinstance(next_step, dict) or not next_step:
        return []
    labels = (
        ("action", "action"),
        ("reason", "reason"),
        ("why_self_verify_insufficient", "自验为何不足"),
        ("rereview_focus", "下轮焦点"),
        ("minimal_evidence", "最小必要证据"),
        ("stop_condition", "停止条件"),
    )
    lines: list[str] = []
    seen: set[str] = set()
    for key, label in labels:
        value = next_step.get(key)
        if value in (None, ""):
            continue
        seen.add(key)
        lines.append(f"- {label}：{value}")
    for key, value in next_step.items():
        if key in seen or value in (None, ""):
            continue
        if isinstance(value, (list, tuple)):
            value = "；".join(str(item) for item in value)
        lines.append(f"- {key}：{value}")
    return lines


def _root_cause_blocks(items: object) -> list[list[str]]:
    """把可选 root_cause_analysis 渲染成按项分组的条目；缺失返回空列表。"""
    if not isinstance(items, list):
        return []
    labels = (
        ("cause", "共同根因"),
        ("related_findings", "关联 Findings"),
        ("evidence", "依据"),
        ("applicability_limits", "适用限制"),
        ("systemic_limitations", "系统性局限"),
        ("local_fix_tradeoff", "局部修复取舍"),
        ("recommended_action", "建议动作"),
        ("rationale", "理由"),
        ("verification", "验证"),
    )
    blocks: list[list[str]] = []
    for item in items:
        if not isinstance(item, dict) or not item:
            continue
        rows: list[str] = []
        seen: set[str] = set()
        for key, label in labels:
            value = item.get(key)
            if value in (None, "", []):
                continue
            seen.add(key)
            if isinstance(value, (list, tuple)):
                value = "、".join(str(entry) for entry in value)
            rows.append(f"- {label}：{value}")
        for key, value in item.items():
            if key in seen or value in (None, "", []):
                continue
            if isinstance(value, (list, tuple)):
                value = "、".join(str(entry) for entry in value)
            rows.append(f"- {key}：{value}")
        if rows:
            blocks.append(rows)
    return blocks


def render_markdown(record: dict) -> str:
    mode = str(record.get("mode") or "CONSULT")
    verdict = str(record.get("verdict") or "").upper()
    if mode == "REVIEW":
        # 有效性优先：无效裁定（兜底、条件问题、绑定问题、候选漂移等）不得在标题里
        # 显示为正式 PASS/BLOCKED。原始 verdict 与原文仍完整保留，另行标注。
        title = f"# FINAL REVIEW — {verdict}"
        if not record.get("ruling_valid"):
            title = "# FINAL REVIEW — 无有效裁定"
            reasons = _invalid_reasons(record)
            if reasons:
                title += "（" + "、".join(reasons) + "）"
    else:
        if _consult_result_valid(record):
            title = "# CONSULT（建议，不是审批）"
        else:
            title = ("# CONSULT（无效结果，不作为建议："
                     + "、".join(_consult_invalid_reasons(record)) + "）")
    identity_lines = [
        f"- 结束时间：{record.get('completed_at') or ''}",
        "## MODEL_IDENTITY",
        f"- 请求模型：{record.get('requested_model') or ''}",
        f"- 实际模型：{record.get('actual_model') or ''}",
        f"- fallback：{record.get('fallback_used')}",
    ]
    if record.get("fallback_used"):
        identity_lines.append(
            f"- 回退层级：第 {record.get('fallback_tier', '?')} 级备用"
            f"（{record.get('fallback_model') or record.get('requested_model') or ''}）")
    attempt_order = record.get("model_attempt_order")
    if isinstance(attempt_order, list) and attempt_order:
        identity_lines.append(
            "- 尝试顺序：" + " → ".join(str(item) for item in attempt_order))
    if "identity_valid" in record:
        identity_lines.append(f"- 身份有效：{record.get('identity_valid')}")
    if "response_valid" in record:
        identity_lines.append(f"- 响应有效：{record.get('response_valid')}")
    consult_status = SC.consult_result_validity(record) \
        if mode != "REVIEW" else {}
    if mode == "REVIEW":
        if record.get("fallback_used"):
            identity_lines.append("- 结果来源：fallback_used=True（需按裁定有效性"
                                  "与授权备用核验判断，不单独构成成功接管声明）")
    elif consult_status.get("authorized_fallback_success"):
        identity_lines.append("- 结果来源：授权备用模型（fallback）成功接管，"
                              "不等同于主模型回复")
    elif record.get("fallback_used"):
        identity_lines.append("- 结果来源：fallback_used=True，但未通过授权备用/"
                              "有效性核验，不作为成功接管依据")
    lines = [title, "", *identity_lines,
             *_reasoning_lines(record),
             f"- 零工具：{record.get('zero_tool')}",
             f"- 尝试次数：{record.get('attempts_count')}",
             f"- 响应 ID：{record.get('response_id') or ''}",
             f"- 请求摘要：{record.get('request_sha256') or ''}",
             f"- 回复摘要：{record.get('reply_sha256') or ''}",
             f"- 材料摘要：{record.get('materials_sha256') or ''}"]
    if record.get("candidate_sha256"):
        lines.append(f"- 候选摘要：{record.get('candidate_sha256')}")
    if mode == "CONSULT" and record.get("problem_type"):
        lines.append(f"- 问题类型：{record.get('problem_type')}")
    if mode == "REVIEW":
        lines.append(f"- 裁定有效：{record.get('ruling_valid')}")
        if record.get("ruling_valid"):
            lines += ["", f"**{verdict}**：{record.get('summary') or ''}", ""]
        else:
            original = str(record.get("verdict_original")
                           or record.get("verdict") or "").upper()
            lines += ["", f"**原始回复裁词：{original or '（无）'}（无效，不作为裁定）**", "",
                      f"原始摘要：{record.get('summary') or ''}", ""]
        if record.get("verdict_adjusted"):
            lines += ["确定性收窄：" + ", ".join(record["verdict_adjusted"]), ""]
        next_step = record.get("next_step")
        if isinstance(next_step, dict) and next_step:
            heading = "## 退出建议（next_step）"
            if not record.get("ruling_valid"):
                heading += "（无效记录原始内容，不作为建议）"
            lines += ["", heading, ""]
            lines += _next_step_lines(next_step)
        lines += ["", "## 完成条件", ""]
        criteria = record.get("criteria") or []
        if criteria:
            lines += ["| ID | 归属 | 状态 | 模型自报 | 依据 |", "|---|---|---|---|---|"]
            for item in criteria:
                owner = str(item.get("owner") or "model")
                if item.get("check"):
                    owner += f"/{item['check']}"
                lines.append(
                    f"| {item.get('id')} | {owner} | {item.get('status')} | "
                    f"{item.get('model_status') or '-'} | "
                    f"{(item.get('evidence') or '').replace('|', '/')} |")
        else:
            lines.append("（未返回完成条件逐项结果）")
        if record.get("history"):
            lines += ["", "## 历史问题核销", ""]
            lines += ["| ID | 状态 | 依据 |", "|---|---|---|"]
            for item in record.get("history") or []:
                lines.append(f"| {item.get('id')} | {item.get('status')} | "
                             f"{(item.get('basis') or '').replace('|', '/')} |")
        lines += ["", "## Findings", ""]
        findings = record.get("findings") or []
        if findings:
            for item in findings:
                where = item.get("file") or ""
                if item.get("line"):
                    where += f":{item['line']}"
                scope = item.get("scope")
                scope_text = f"/{scope}" if scope else ""
                lines.append(f"- [{item.get('severity')}] {item.get('id')} "
                             f"({item.get('kind') or 'defect'}{scope_text}) "
                             f"{where} {item.get('summary') or ''}".rstrip())
                if item.get("evidence"):
                    lines.append(f"  - 依据：{item['evidence']}")
                if item.get("impact"):
                    lines.append(f"  - 影响：{item['impact']}")
                if item.get("suggestion"):
                    lines.append(f"  - 建议：{item['suggestion']}")
                for condition in item.get("release_conditions") or []:
                    lines.append(f"  - 解除条件：{condition}")
        else:
            lines.append("（无）")
        root_causes = _root_cause_blocks(record.get("root_cause_analysis"))
        if root_causes:
            heading = "## 根因分析（root_cause_analysis）"
            if not record.get("ruling_valid"):
                heading += "（无效记录原始内容，不作为结论）"
            lines += ["", heading, ""]
            for index, rows in enumerate(root_causes, start=1):
                if index > 1:
                    lines.append("")
                lines.append(f"### 根因 {index}")
                lines += rows
        lines += ["", "## MUST_FIX / 下一步 / 待决事项", ""]
        lines += _bullets(record.get("must_fix") or record.get("next_actions")
                          or [])
        if record.get("recommendations"):
            lines += ["", "## 建议（不阻塞 PASS）", ""]
            lines += _bullets(record.get("recommendations") or [])
        lines += ["", "## 未验证", ""]
        lines += _bullets(record.get("not_verified")
                          or record.get("unverified") or [])
        lines += ["", "## 剩余风险", ""]
        lines += _bullets(record.get("residual_risks") or [])
        lines += ["", "## 审查范围", ""]
        lines += _bullets(record.get("scope") or [])
        visual = record.get("visual_review") or {}
        if visual:
            lines += ["", "## 视觉评审", ""]
            lines.append(
                f"- 需要真实图片：{visual.get('required')}；"
                f"带图：{visual.get('image_count', 0)} 张；"
                f"满足：{visual.get('satisfied')}；"
                f"场景说明齐全：{visual.get('labels_complete')}")
            if visual.get("signals"):
                lines.append(f"- 判定信号：{'、'.join(visual['signals'])}")
            downgrade = visual.get("downgrade") or {}
            if downgrade:
                lines.append(f"- 文字降级理由：{downgrade.get('reason') or ''}")
            lines.append("- 模型是否理解画面：未验证（工具只证明带图请求被上游接受；"
                         "需对照原图独立核实回复中的画面特征）")
        if record.get("ruling_valid"):
            lines += ["", f"> {AUTHORIZATION_BOUNDARY}", ""]
        else:
            lines += ["", "> 本记录无有效裁定：上方的原始回复与原始摘要不作为结论，"
                          "Copilot PASS 提示不适用，且不产生任何操作授权；任何操作仍须由"
                          "用户单独授权。", ""]
    else:
        consult_valid = _consult_result_valid(record)
        bad = "" if consult_valid else "（无效记录原始内容，不作为建议）"
        if not consult_valid:
            lines += ["", "> 本记录无效：以下原始内容仅供诊断，不作为建议，"
                          "也不进入后续复用或决策依据。", ""]
        if "assessment" in record:
            # V5.4 CONSULT_RESPONSE 形态（11.5.0 起）。
            lines += ["", f"**独立判断**{bad}：{record.get('assessment') or ''}", "",
                      f"**根因**{bad}：{record.get('root_cause') or ''}", "",
                      f"**推荐方案**{bad}：{record.get('recommendation') or ''}", ""]
            if record.get("quality_hints"):
                lines.append(
                    f"- 质量提示{bad}：{'、'.join(record['quality_hints'])}（诊断提示，"
                    "不阻塞有效记录的消费；无效记录不得据此恢复为有效建议）")
            lines += [f"## 建议的下一步（next_actions）{bad}", ""]
            lines += _bullets(record.get("next_actions") or [])
            for key, label in (("solution", "可执行方案（按优先级）"),
                               ("discoveries", "主动发现（材料未问但影响目标）"),
                               ("challenges", "对现有假设与方案的挑战"),
                               ("options", "可行方案（收益 / 代价）"),
                               ("risks", "风险"),
                               ("evidence_gaps", "证据缺口（NOT_VERIFIED）"),
                               ("user_decision", "需要用户决定的事项")):
                items = record.get(key) or []
                if items:
                    lines += ["", f"## {label}{bad}", ""]
                    lines += _bullets(items)
            visual = record.get("visual_review") or {}
            if visual:
                lines += ["", "## 视觉评审", ""]
                lines.append(
                    f"- 需要真实图片：{visual.get('required')}；"
                    f"带图：{visual.get('image_count', 0)} 张；"
                    f"满足：{visual.get('satisfied')}")
                if visual.get("signals"):
                    lines.append(f"- 判定信号：{'、'.join(visual['signals'])}")
                downgrade = visual.get("downgrade") or {}
                if downgrade:
                    lines.append(f"- 文字降级理由：{downgrade.get('reason') or ''}")
            if consult_valid:
                lines += ["", "> 结论是认知输入，不是工程决策；由 ZCode 核实并决定是否采纳。"
                              "技术取舍由 ZCode 自主决定，确需用户授权的事项须单独取得授权。", ""]
            else:
                lines += ["", "> 本记录无效：以上内容仅为原始诊断，不作为建议，"
                              "不进入后续复用或决策依据。", ""]
            lines += ["", "## 原始回复", "", "```text", record.get("reply_text") or "",
                      "```", ""]
            return "\n".join(lines)
        lines += ["", f"**判断**{bad}：{record.get('judgment') or ''}", "",
                  f"**问题本质**{bad}：{record.get('essence') or ''}", "",
                  f"**根因**{bad}：{record.get('root_cause') or ''}", "",
                  f"**根因依据**{bad}：{record.get('root_cause_evidence') or ''}", "",
                  f"**当前做法的问题**{bad}：{record.get('approach_problems') or ''}", "",
                  f"**推荐方向**{bad}：{record.get('strategy') or ''}", ""]
        priority = [str(item) for item in record.get("priority") or [] if item]
        if priority:
            lines += [f"**优先级**{bad}", ""]
            lines += _bullets(priority)
            lines.append("")
        lines += [f"## 建议的下一步{bad}", ""]
        lines += _bullets(record.get("next_steps") or [])
        visual = record.get("visual_review") or {}
        if visual:
            lines += ["", "## 视觉评审", ""]
            lines.append(
                f"- 需要真实图片：{visual.get('required')}；"
                f"带图：{visual.get('image_count', 0)} 张；"
                f"满足：{visual.get('satisfied')}")
            if visual.get("signals"):
                lines.append(f"- 判定信号：{'、'.join(visual['signals'])}")
            downgrade = visual.get("downgrade") or {}
            if downgrade:
                lines.append(f"- 文字降级理由：{downgrade.get('reason') or ''}")
        for key, label in (("risks", "风险"), ("tradeoffs", "关键取舍"),
                           ("alternatives", "备选方案"),
                           ("investigation", "优先调查"),
                           ("challenges", "对当前方案的挑战"),
                           ("assumptions", "关键假设"),
                           ("decisions", "待决事项（区分用户授权与 ZCode 技术取舍）"),
                           ("verify", "验证信号"),
                           ("reconsult", "需要重新咨询的条件"),
                           ("unverified", "未验证")):
            items = record.get(key) or []
            if items:
                lines += ["", f"## {label}{bad}", ""]
                lines += _bullets(items)
        lines += ["", "> 结论是认知输入，不是工程决策；由 ZCode 核实并决定是否采纳。"
                      "技术取舍由 ZCode 自主决定，确需用户授权的事项须单独取得授权。", ""]
    lines += ["", "## 原始回复", "", "```text", record.get("reply_text") or "",
              "```", ""]
    return "\n".join(lines)


def _record_names(out_dir: str) -> list[str]:
    """列出输出目录内的记录文件；目录不可读按持久化 I/O 错误（7）处理。"""
    try:
        return sorted(os.listdir(out_dir), reverse=True)
    except OSError as exc:
        raise CliFsError(f"输出目录不可读：{out_dir}：{exc}") from None


def find_reusable(out_dir: str, *, mode: str, materials_sha: str,
                  candidate_sha: str, model: str, request_key: str,
                  images_sha: str = "") -> dict | None:
    """复用判定按**完整请求指纹**（材料/候选/模型/图片/背景/问题/条件）比对。

    只比材料与候选不够：同一份材料换一个问题、换一组条件或换一段背景，就是另一个
    请求，必须重新付费调用。
    """
    for name in _record_names(out_dir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(out_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if str(record.get("mode") or "").upper() != mode:
            continue
        if str(record.get("request_key") or "") != request_key:
            continue
        if record.get("materials_sha256") != materials_sha:
            continue
        if str(record.get("candidate_sha256") or "") != candidate_sha:
            continue
        if str(record.get("requested_model") or "") != model:
            continue
        if str(record.get("images_sha256") or "") != images_sha:
            continue
        if SC.record_problem(record):
            continue
        return {"path": path, "record": record}
    return None


def find_prior_review(out_dir: str, *, candidate_sha: str,
                      criteria_sha: str) -> dict | None:
    """查找同一候选、同一条件合同的既有有效 REVIEW 记录。

    同一候选已经完整评审过时，换一份材料重跑不产生新信息，只是重复付费并可能
    换来一个措辞不同的答案。这里只做本地记录扫描：`--force --reason` 可显式
    放行（用于实质新证据驱动的增量复核），不需要新增任何台账。
    """
    for name in _record_names(out_dir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(out_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if str(record.get("mode") or "").upper() != "REVIEW":
            continue
        if str(record.get("candidate_sha256") or "") != candidate_sha:
            continue
        if not record.get("ruling_valid"):
            continue
        if SC.record_problem(record):
            continue
        contract = record.get("criteria_contract")
        prior_sha = ""
        if isinstance(contract, dict):
            prior_sha = str(contract.get("criteria_sha256") or "")
        if not prior_sha:
            rows = [item for item in record.get("criteria_requested") or []
                    if isinstance(item, dict)]
            prior_sha = SC.criteria_identity(rows) if rows else ""
        if prior_sha != criteria_sha:
            continue
        return {"path": path, "record": record}
    return None


def print_summary(record: dict, paths: tuple[str, str]) -> None:
    mode = str(record.get("mode") or "CONSULT")
    tier = record.get("fallback_tier")
    tier_text = (f" fallback_tier={tier}"
                 if isinstance(tier, int) and record.get("fallback_used") else "")
    print(f"mode={mode} MODEL_IDENTITY requested={record.get('requested_model')} "
          f"actual={record.get('actual_model')} "
          f"fallback={record.get('fallback_used')}{tier_text} "
          f"attempts={record.get('attempts_count')} "
          f"latency={record.get('latency_ms')}ms")
    evidence = record.get("reasoning_evidence")
    if isinstance(evidence, dict):
        print(f"reasoning_effort={record.get('reasoning_effort')} "
              f"evidence={evidence.get('level')} "
              f"upstream_echo_matched={evidence.get('upstream_echo_matched')} "
              "(请求参数已验证；不构成上游实际算力的独立验证)")
    if mode == "REVIEW":
        if record.get("ruling_valid"):
            print(f"verdict={record.get('verdict')} valid=True")
        else:
            original = str(record.get("verdict_original")
                           or record.get("verdict") or "")
            print(f"verdict=无有效裁定 original_verdict={original} "
                  f"valid=False reason={'、'.join(_invalid_reasons(record))}")
        valid = bool(record.get("ruling_valid"))
        if record.get("summary"):
            # 无效裁定的摘要只是原始回复的一部分，不能以未限定的 summary 呈现。
            label = "summary" if valid else "original_summary（无效，不作为结论）"
            print(f"{label}: {record['summary']}")
        # 退出建议优先于 Findings 展示，避免换方案/自验/定向复审/停止建议被列表淹没。
        next_step = record.get("next_step")
        if isinstance(next_step, dict) and next_step:
            label = "next_step" if valid else "original_next_step（无效，不作为建议）"
            print(f"{label}:")
            for row in _next_step_lines(next_step):
                print(f"  {row}")
        root_causes = _root_cause_blocks(record.get("root_cause_analysis"))
        if root_causes:
            label = ("root_cause_analysis" if valid
                     else "original_root_cause_analysis（无效，不作为结论）")
            print(f"{label}:")
            for index, rows in enumerate(root_causes, start=1):
                print(f"  [{index}]")
                for row in rows:
                    print(f"    {row}")
        must_fix = record.get("must_fix") or record.get("next_actions") or []
        if must_fix:
            label = "must_fix" if valid else "original_must_fix（无效，不作为建议）"
            print(f"{label}:")
            for item in must_fix:
                print(f"  - {item}")
        findings = record.get("findings") or []
        if findings:
            label = "findings" if valid else "original_findings（无效，不作为有效发现）"
            print(label + ": " + ", ".join(
                f"{item.get('id')}/{item.get('severity')}"
                + (f"/{item.get('kind')}" if item.get("kind") else "")
                + (f"/{item.get('scope')}" if item.get("scope") else "")
                for item in findings))
        for key, label in (("recommendations", "recommendations"),
                           ("not_verified", "not_verified"),
                           ("residual_risks", "residual_risks")):
            values = record.get(key) or []
            if values:
                prefix = label if valid else f"original_{label}（无效，仅原始内容）"
                print(f"{prefix}:")
                for item in values:
                    print(f"  - {item}")
        if valid:
            print(AUTHORIZATION_BOUNDARY)
        else:
            print("无有效裁定：原始回复与摘要不作为结论，Copilot PASS 提示不适用，"
                  "且不产生任何操作授权；任何操作仍须由用户单独授权。")
    else:
        consult_valid = _consult_result_valid(record)
        if not consult_valid:
            print("result_valid=False reason="
                  + "、".join(_consult_invalid_reasons(record))
                  + "；以下为无效记录原始内容，不作为建议")
        bad = "" if consult_valid else "（无效，不作为建议）"
        if record.get("problem_type"):
            print(f"problem_type={record.get('problem_type')}")
        v2 = "assessment" in record
        if v2:
            print(f"assessment{bad}: {record.get('assessment') or ''}")
            if record.get("root_cause"):
                print(f"root_cause{bad}: {record['root_cause']}")
            if record.get("recommendation"):
                print(f"recommendation{bad}: {record['recommendation']}")
            if record.get("quality_hints"):
                print("quality_hints" + bad + ": "
                      + ", ".join(record["quality_hints"])
                      + "（诊断提示；无效记录不得据此恢复为有效建议）")
            # 关键执行指导必须在终端可见：否则 ZCode 只消费 assessment 会遗漏
            # solution / evidence_gaps / user_decision 等可直接推进工程的字段。
            for key in ("solution", "next_actions", "evidence_gaps",
                        "user_decision", "discoveries", "challenges", "risks",
                        "options"):
                values = record.get(key) or []
                if values:
                    print(f"{key}{bad}:")
                    for item in values:
                        print(f"  - {item}")
        else:
            print(f"judgment{bad}: {record.get('judgment') or ''}")
            if record.get("essence"):
                print(f"essence{bad}: {record['essence']}")
            if record.get("root_cause"):
                print(f"root_cause{bad}: {record['root_cause']}")
        visual = record.get("visual_review") or {}
        if visual.get("required"):
            print(f"visual_review: satisfied={visual.get('satisfied')} "
                  f"images={visual.get('image_count', 0)}")
        consult_status = SC.consult_result_validity(record)
        if consult_status.get("authorized_fallback_success"):
            print("fallback: 本次 CONSULT 由授权备用模型成功接管"
                  f"（actual={record.get('actual_model')}）；"
                  "字段如实保留，未被冒充为主模型。")
        elif record.get("fallback_used"):
            print("fallback: fallback_used=True，但未通过授权备用/有效性核验"
                  "（actual="
                  f"{record.get('actual_model')}），不得视为授权备用成功接管。")
        steps_key = "next_actions" if v2 else "next_steps"
        if not v2 and record.get(steps_key):
            print(f"{steps_key}{bad}:")
            for item in record[steps_key]:
                print(f"  - {item}")
    print(f"record: {paths[0]}")
    print(f"report: {paths[1]}")


# ── 命令 ───────────────────────────────────────────────────────────────────
def _common_call_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--materials", action="append", default=[],
                        required=True,
                        help="材料文件（可重复；`-` 表示 stdin）")
    parser.add_argument("--context", action="append", default=[],
                        help="任务背景/原始目标（可重复，纯文本）")
    parser.add_argument("--candidate", default="",
                        help="candidate_identity.py 生成的候选身份 JSON")
    parser.add_argument("--out", default=DEFAULT_OUT, help="证据输出目录")
    parser.add_argument("--name", default="", help="记录文件名（不含扩展名）")
    parser.add_argument("--model", default="",
                        help="显式模型（仅注册表内模型）")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_DEFAULT)
    parser.add_argument("--force", action="store_true",
                        help="忽略相同请求指纹的已完成记录重新调用（必须配 --reason）")
    parser.add_argument("--image", action="append", default=[],
                        help="图片材料（可重复，最多 6 张；PNG/JPEG/WebP）")
    parser.add_argument("--image-note", action="append", default=[],
                        help="与 --image 顺序一一对应的说明")
    parser.add_argument("--image-auto", action="store_true",
                        help="从材料中的真实图片路径自动附加（最多 6 张）")
    parser.add_argument("--visual", action="store_true",
                        help="显式声明本次是视觉判断：没有真实图片就拒绝发送"
                             "（CONSULT / REVIEW 同一口径）")
    parser.add_argument("--allow-text-visual", action="store_true",
                        help="允许对视觉问题做纯文字咨询（必须配 --reason；"
                             "该记录 visual_review.satisfied=false）")
    parser.add_argument("--reason", default="",
                        help="理由：--force 时必须写明相较上次的实质变化点；"
                             "与 --allow-text-visual 一起时作为显式降级理由")
    parser.add_argument("--json", action="store_true", help="stdout 输出完整记录 JSON")


def _load_images(args: argparse.Namespace, paths: list[str] | None = None,
                 notes: list[str] | None = None) -> list[dict]:
    """读取图片材料；错误转成可读的 sol-error，不在参数阶段抛栈。"""
    try:
        return SC.load_images(
            args.image if paths is None else paths,
            labels=(args.image_note if notes is None else notes) or None)
    except SC.CognitionError as exc:
        print(f"sol-error: {exc.code}: {exc.detail}", file=sys.stderr)
        raise SystemExit(exc.exit_code)
    except OSError as exc:
        print(f"sol-error: cognition_image_unreadable: {exc}", file=sys.stderr)
        raise SystemExit(2)


def admit_visual(args: argparse.Namespace, *, materials: str, question: str,
                 context: str, bases: list[str]) -> tuple[list[dict], dict, str] | None:
    """CONSULT / REVIEW 共用的视觉准入。

    顺序固定：判定是否视觉问题 → 按需自动发现图片 → 读取像素 → 校验每张图的
    场景说明 → 落盘 `visual_review` 事实。视觉问题缺图时拒绝发送；显式降级
    必须带理由，记录 `satisfied=false`，不把文字结论记成视觉评审。
    返回 (images, visual, images_sha)；拒绝时返回 None（错误已打印）。
    """
    intent = SC.visual_intent(question, context)
    if getattr(args, "visual", False):
        intent["required"] = True
        intent["images_required"] = True
        intent["signals"] = list(intent.get("signals") or []) + ["explicit:visual"]
    image_paths = list(args.image)
    image_notes = list(args.image_note)
    if not image_paths and (args.image_auto or intent["required"]):
        auto_paths, auto_skipped, auto_notes = SC.auto_image_paths(
            materials, bases)
        image_paths = auto_paths
        image_notes = auto_notes
        intent["auto_image"] = {"enabled": True,
                                "attached": len(auto_paths),
                                "skipped": auto_skipped[:10]}
    downgrade_reason = ""
    if not image_paths and intent["required"]:
        reason = str(args.reason or "").strip()
        if not (args.allow_text_visual and reason):
            print(
                "sol-error: cognition_visual_images_required: 本次属于视觉判断"
                f"（模式 {args.command}，信号：{'、'.join(intent['signals'])}），"
                "但没有任何图片：文字材料不能代替像素证据。用 --image 指定关键"
                "截图，或用 --image-auto 自动附加材料中已存在的图片路径；确需文字"
                "咨询时显式加 --allow-text-visual --reason \"...\"，该记录不会被"
                "记为视觉评审。",
                file=sys.stderr)
            return None
        downgrade_reason = reason
        intent["images_required"] = False
    images = _load_images(args, image_paths, image_notes)
    if images:
        missing = [str(index) for index, item in enumerate(images, start=1)
                   if not str(item.get("label") or "").strip()]
        if missing:
            print(
                "sol-error: cognition_image_scene_required: 每张图片都必须有场景"
                f"说明；第 {'、'.join(missing)} 张缺少 --image-note。请写清页面与"
                "状态（例如「首页-正常状态」「隐私同意页-滚动到底」）；没有说明，"
                "模型无法区分页面、版本与运行状态。",
                file=sys.stderr)
            return None
    visual = SC.visual_review_facts(intent, images,
                                    downgrade_reason=downgrade_reason)
    return images, visual, SC.images_digest(images)


def cmd_consult(args: argparse.Namespace) -> int:
    require_force_reason(args)
    materials = read_materials(args.materials)
    candidate = read_json(args.candidate, "--candidate") if args.candidate else None
    model = SC.resolve_model(args.model)
    context = "\n\n".join(args.context)
    # 判断事项、问题类型与执行反馈必须先统一解析：CLI 用它们算请求指纹与 journal，
    # 传输层再按同一份值发送。任何一侧单独重解析（尤其材料内小节）都会让预登记
    # 身份与成功记录身份不一致，破坏缓存、对账与恢复。
    question = SC.resolve_consult_question(materials, args.question)
    prior_consult = None
    if getattr(args, "prior_consult", ""):
        prior_consult = SC.extract_prior_consult(
            read_json(args.prior_consult, "--prior-consult"))
    prior_review_context = None
    if getattr(args, "prior_review", ""):
        prior_review_context = SC.build_consult_prior_review(
            read_json(args.prior_review, "--prior-review"),
            current_candidate_sha=str(
                (candidate or {}).get("candidate_sha256") or ""))
    feedback_text = ""
    if getattr(args, "feedback", ""):
        feedback_text = read_text(args.feedback, "--feedback").strip()
    goal_replace = str(getattr(args, "goal_replace", "") or "").strip()
    goal_context = SC.resolve_goal_context(
        context, prior_consult, goal_replace)
    feedback_binding = None
    if (prior_consult is not None or feedback_text
            or prior_review_context is not None or goal_replace):
        feedback_binding = SC.build_feedback_binding(
            prior_consult, feedback_text, prior_review_context,
            context, goal_context)
    feedback_binding_sha = str(
        (feedback_binding or {}).get("sha256") or "")
    feedback_sha = SC.feedback_digest(
        prior_consult, feedback_text, prior_review_context)
    # 首次工程 PARTIAL 事件必须与本次真实调用的 request_key 绑定；带事件时
    # 不复用历史缓存，避免把事件之前（或无关的）调用倒算成本次咨询。
    partial_event = load_partial_event(getattr(args, "partial_event", ""))
    if partial_event is not None and not partial_event.get("consult_attempted", True):
        print("sol-error: cognition_partial_event_not_attempted: 事件声明 "
              "consult_attempted=false，不能用它绑定本次真实调用；事件应在发起"
              "首次 PARTIAL 咨询时写入并把该字段置为 true。", file=sys.stderr)
        return 2
    # 视觉准入先于取图：视觉判断没有像素证据时拒绝调用，而不是让纯文字结果
    # 冒充视觉评审。显式降级必须给理由，并记录 satisfied=false。
    bases = [str((candidate or {}).get("workspace") or ""), os.getcwd()]
    admission = admit_visual(args, materials=materials, question=question,
                             context=context, bases=bases)
    if admission is None:
        return 2
    images, visual, images_sha = admission
    materials_sha = hashlib.sha256(materials.encode("utf-8")).hexdigest()
    candidate_sha = str((candidate or {}).get("candidate_sha256") or "")
    problem_type = str(getattr(args, "problem_type", "") or "")
    request_key = SC.request_identity(
        mode="CONSULT", materials_sha256=materials_sha,
        candidate_sha256=candidate_sha, model=model, images_sha256=images_sha,
        context=context, question=question, criteria=None,
        problem_type=problem_type, feedback_sha256=feedback_sha,
        reasoning_effort=SC.effort_for_model(model),
        feedback_binding_sha256=feedback_binding_sha)
    out_dir = _out_dir(args.out)
    binding_lock = None
    journal_lock = None
    binding_entry = None
    task_id = partial_event["task_id"] if partial_event is not None else ""
    if partial_event is not None:
        binding_lock = acquire_partial_binding_lock(task_id)
        if binding_lock is None:
            print("sol-error: cognition_partial_binding_busy: 任务 "
                  f"{task_id} 的首次绑定正在另一进程中进行；并发调用不能各自"
                  "建立成功绑定，请等该调用结束后再核实。", file=sys.stderr)
            return 9
        try:
            registry = read_partial_binding(task_id)
            action, detail = partial_binding_decision(
                task_id, registry, partial_event, force=bool(args.force))
            if action == "new":
                # 兼容修复前写入的记录：登记区为空时，当前 `--out` 里同一任务的
                # 历史记录仍是既有绑定的证据，不能在升级后被二次绑定。
                legacy = find_partial_binding(out_dir, task_id)
                if legacy is not None:
                    legacy_path, legacy_block = legacy
                    legacy_result = str(
                        legacy_block.get("consult_result") or "")
                    legacy_sha = str(
                        legacy_block.get("event_sha256") or "")
                    if legacy_result in BINDING_SUCCESS_STATES:
                        action, detail = "duplicate", {
                            "record_path": legacy_path, "attempt": None}
                    elif legacy_result == "failed":
                        # 旧记录没有本次登记区里的 journal 路径，无法证明“未发送”。
                        # 失败关闭：只认身份冲突；其余一律按未决处理，不靠 --force
                        # 放行，避免升级后把已发送的旧失败再发一次。
                        if legacy_sha and legacy_sha != partial_event["event_sha256"]:
                            action, detail = "conflict", {
                                "original_event_sha256": legacy_sha}
                        else:
                            action, detail = "unresolved", {
                                "attempt": None, "journal_path": ""}
        except (BindingStateError, OSError) as exc:
            release_partial_binding_lock(binding_lock)
            print(f"sol-error: cognition_partial_binding_state: {exc}",
                  file=sys.stderr)
            return 9
        if action == "conflict":
            release_partial_binding_lock(binding_lock)
            frozen = str(registry.get("original_event_sha256")
                         or (detail or {}).get("original_event_sha256") or "")
            print("sol-error: cognition_partial_event_identity_conflict: 任务 "
                  f"{task_id} 的首次事件身份已冻结为 "
                  f"{frozen}，本次提交的 "
                  f"event_sha256={partial_event['event_sha256']} 不同。首次 "
                  "PARTIAL 事件不可替换，换 finding_id/evidence/event_time "
                  "不能作为同一事件的重试。", file=sys.stderr)
            return 2
        if action == "duplicate":
            release_partial_binding_lock(binding_lock)
            path = str((detail or {}).get("record_path")
                       or partial_binding_path(task_id))
            print("sol-error: cognition_partial_event_duplicate: 任务 "
                  f"{task_id} 已有首次 PARTIAL 绑定（{path}）；同一任务只能"
                  "绑定一次，--force 不放行已成功绑定，后续新缺口按需咨询。",
                  file=sys.stderr)
            return 2
        if action == "unresolved":
            release_partial_binding_lock(binding_lock)
            entry = detail or {}
            print("sol-error: cognition_partial_binding_unresolved: 任务 "
                  f"{task_id} 存在发送结果未定的尝试（attempt="
                  f"{entry.get('attempt')}，journal="
                  f"{entry.get('journal_path') or '(missing)'}）；未拿到可核对"
                  "结果前禁止仅凭 --force 重发，请先按 journal/记录对账。",
                  file=sys.stderr)
            return 9
        if action == "retry_requires_force":
            release_partial_binding_lock(binding_lock)
            entry = detail or {}
            print("sol-error: cognition_partial_event_retry: 任务 "
                  f"{task_id} 的首次绑定曾失败（attempt="
                  f"{entry.get('attempt')}，journal="
                  f"{entry.get('journal_path') or '(missing)'}）；只有确认未"
                  "发送（transport_entered=false）的失败才可用 --force --reason "
                  "按原事件身份重试，并与原失败记录并存。", file=sys.stderr)
            return 2
        # 检查通过：锁持有到调用结束与登记提交完成，期间同任务并发调用退出 9。
    try:
        # 同一请求的“检查 → 发送 → 终态提交”串行化：并发同键调用中只有一个
        # 进程能进入网络；拿不到锁的一侧退出 9，不等待、不发送。
        journal_lock = acquire_journal_lock(
            journal_path(out_dir, request_key))
        if journal_lock is None:
            print("sol-error: cognition_call_in_progress: 同一请求正在另一进程"
                  "中执行（journal 锁被占用）；未自动重发，请等该调用结束后"
                  "再核实。", file=sys.stderr)
            return 9
        prior_call = unresolved_call(out_dir, request_key)
        if prior_call is not None and (prior_call.get("broken")
                                       or not args.force):
            # 损坏/不可读/归属不明的 journal 连 --force 也不放行：无法证明
            # 请求尚未发送时，任何自动或显式重发都可能重复付费。
            print(render_unresolved_call(
                prior_call, journal_path(out_dir, request_key)), file=sys.stderr)
            return 9
        if prior_call is not None:
            archive_journal(journal_path(out_dir, request_key))
        if not args.force and partial_event is None:
            hit = find_reusable(out_dir, mode="CONSULT",
                                materials_sha=materials_sha,
                                candidate_sha=candidate_sha, model=model,
                                request_key=request_key,
                                images_sha=images_sha)
            if hit:
                print(f"reuse: 相同请求已有 CONSULT 记录，未重复调用 -> "
                      f"{hit['path']}")
                if args.json:
                    print(json.dumps(hit["record"], ensure_ascii=False,
                                     indent=1))
                return 0
        journal = CallJournal(
            out_dir, request_key=request_key, mode="CONSULT",
            materials_sha256=materials_sha, candidate_sha256=candidate_sha,
            requested_model=model,
            request_inputs=SC.request_input_facts(
                mode="CONSULT", materials_sha256=materials_sha,
                candidate_sha256=candidate_sha, model=model,
                images_sha256=images_sha, context=context,
                question=question, criteria=None,
                problem_type=problem_type, feedback_sha256=feedback_sha,
                reasoning_effort=SC.effort_for_model(model),
                feedback_binding_sha256=feedback_binding_sha),
            problem_type=problem_type)
        if partial_event is not None:
            journal.state["partial_event"] = partial_event
        journal.save()
        if partial_event is not None:
            try:
                binding_entry = append_binding_attempt(
                    task_id, partial_event, request_key=request_key,
                    journal_path=journal.path)
            except (BindingStateError, OSError) as exc:
                note = _safe_finish(journal, JOURNAL_NOT_SENT,
                                    error="binding_reserve_failed")
                print(f"sol-error: cognition_partial_binding_state: {exc}",
                      file=sys.stderr)
                if note:
                    print(f"sol-error: cognition_audit_write_failed: journal "
                          f"未收敛（{note}）；未发送请求。", file=sys.stderr)
                return 9
        binding_fact = {
            "attempt": (binding_entry or {}).get("attempt"),
            "state": "reserved",
            "original_event_sha256": (partial_event or {}).get(
                "event_sha256", ""),
        }
        try:
            record = SC.run_consult(
                materials, question=question, candidate=candidate,
                context=context, model=model,
                timeout=args.timeout, images=images,
                problem_type=problem_type,
                prior_consult=prior_consult, feedback=feedback_text,
                consult_prior_review=prior_review_context,
                goal_replace=goal_replace,
                journal_hook=journal.hook)
        except SC.CognitionError as exc:
            attempts = getattr(exc, "attempts", []) or []
            journal_status = journal_failure_status(journal, exc)
            transport_entered = bool(
                getattr(exc, "request_attempted", False))
            response_received = bool(
                getattr(exc, "response_received", False))
            error_code = str(getattr(exc, "code", "") or type(exc).__name__)
            failure_extra = {"visual_review": visual,
                             "call_journal": {
                                 "schema": CALL_JOURNAL_SCHEMA,
                                 "path": journal.path,
                                 "status": journal_status,
                                 "request_sha256": journal.state.get(
                                     "request_sha256", ""),
                                 "attempts": journal.state.get("attempts", 0)}}
            if partial_event is not None:
                failure_extra["partial_event"] = partial_event_facts(
                    partial_event, request_key=request_key,
                    actual_model=str(getattr(exc, "model_resolved", "") or ""),
                    fallback_used=any(
                        str(item.get("model") or "") != model
                        for item in attempts if isinstance(item, dict)),
                    result="failed", error=error_code,
                    transport_entered=transport_entered,
                    response_received=response_received,
                    journal_status=journal_status,
                    binding={**binding_fact, "state": "failed"})
            try:
                path = write_failure(out_dir, mode="CONSULT", exc=exc,
                                     materials=materials, candidate=candidate,
                                     model=model, request_key=request_key,
                                     extra=failure_extra)
            except CliFsError as io_exc:
                # 失败记录写不进去：不伪造记录，也不掩盖原始错误；journal 保持
                # 真实传输状态（未收敛状态会阻止自动重发）。
                note = _safe_finish(journal, journal_status, error=error_code)
                print(
                    "sol-error: cognition_audit_write_failed: 失败记录未写入"
                    f"（{io_exc}）；原始错误 {error_code}。journal 保持 "
                    f"{journal_status}，发送结果不明时不会自动重发。"
                    + (f" journal 终态也写入失败：{note}" if note else ""),
                    file=sys.stderr)
                raise
            if partial_event is not None:
                try:
                    update_binding_attempt(
                        task_id, int(binding_entry["attempt"]),
                        state="failed", consult_result="failed",
                        record_path=path, error=error_code,
                        transport_entered=transport_entered,
                        response_received=response_received)
                except (BindingStateError, OSError) as bind_exc:
                    note = _safe_finish(
                        journal, JOURNAL_INDETERMINATE, record_path=path,
                        error="binding_commit_failed")
                    print("sol-error: cognition_partial_binding_state: "
                          f"{bind_exc}；失败记录已写，但绑定终态未提交，按未决"
                          "处理。"
                          + (f" journal 终态写入失败：{note}" if note else ""),
                          file=sys.stderr)
            note = _safe_finish(journal, journal_status, record_path=path,
                                error=error_code)
            print(f"failure-record: {path}", file=sys.stderr)
            if note:
                raise CliFsError(
                    f"journal 终态写入失败：{note}；原始错误 {error_code}；"
                    "失败记录已写，但发送状态未收敛，不允许自动重发")
            raise
        except BaseException as exc:
            if getattr(exc, "journal_persist_failed", False):
                # 发送前 journal 未能可靠持久化：传输未进入，磁盘 journal 保持
                # 上一版 prepared（该状态本身阻止自动重发）。不把“没能写盘”
                # 伪装成已发送，也不额外改写磁盘状态。
                if partial_event is not None:
                    try:
                        update_binding_attempt(
                            task_id, int(binding_entry["attempt"]),
                            state="failed", consult_result="failed",
                            error="journal_persist_failed",
                            transport_entered=False,
                            response_received=None)
                    except (BindingStateError, OSError):
                        pass
                print(
                    "sol-error: cognition_journal_persist_failed: 发送前的 "
                    "journal 状态未能可靠持久化，已阻止发送（传输未进入）；"
                    f"磁盘 journal 当前为 {_journal_disk_status(out_dir, request_key)}"
                    f"（{JOURNAL_PREPARED} / {JOURNAL_IN_FLIGHT} 都阻止自动重发）。"
                    f"请先修复 {journal.path} 的写入条件（权限/磁盘/目录）后核实。",
                    file=sys.stderr)
                raise
            mark_interrupted(journal)
            if partial_event is not None:
                try:
                    update_binding_attempt(
                        task_id, int(binding_entry["attempt"]),
                        state="unresolved", consult_result="failed",
                        error="interrupted")
                except (BindingStateError, OSError):
                    pass
            raise
        record["visual_review"] = visual
        if partial_event is not None:
            record["partial_event"] = partial_event_facts(
                partial_event, request_key=request_key,
                actual_model=str(record.get("actual_model") or ""),
                fallback_used=bool(record.get("fallback_used")),
                result=("ok" if SC.consult_result_validity(record).get("valid")
                        else "invalid_identity"),
                transport_entered=bool(record.get("request_attempted", True)),
                response_received=True,
                journal_status=JOURNAL_COMPLETED,
                binding={**binding_fact, "state": (
                    "ok" if SC.consult_result_validity(record).get("valid")
                    else "invalid_identity")})
        if (prior_consult is not None or feedback_text
                or prior_review_context is not None or goal_replace):
            # 记录只留引用与摘要，不复制父记录或反馈原文；原文已随本次请求发送。
            record.setdefault("feedback", {}).update({
                "prior_record": str(getattr(args, "prior_consult", "") or ""),
                "prior_review_record": str(
                    getattr(args, "prior_review", "") or ""),
                "feedback_file": str(getattr(args, "feedback", "") or ""),
                "feedback_text_sha256": (
                    hashlib.sha256(feedback_text.encode("utf-8")).hexdigest()
                    if feedback_text else ""),
            })
        record["call_journal"] = {
            "schema": CALL_JOURNAL_SCHEMA,
            "path": journal.path,
            "status": JOURNAL_COMPLETED,
            "request_sha256": journal.state.get("request_sha256", ""),
            "attempts": journal.state.get("attempts", 0),
            "raw_saved": bool(journal.state.get("raw")),
        }
        try:
            paths = write_record(out_dir, record, name=args.name)
        except CliFsError as io_exc:
            # 已收到响应但记录没写进去：不生成成功记录，journal 保持真实传输
            # 状态（未收敛），同键请求不会被自动重发。
            print(f"sol-error: cognition_audit_write_failed: 已收到响应，但调用"
                  f"记录未写入（{io_exc}）；journal 保持 "
                  f"{journal.state.get('status')}，不会伪造成成功记录，也不会"
                  "自动重发。", file=sys.stderr)
            raise
        if partial_event is not None:
            try:
                update_binding_attempt(
                    task_id, int(binding_entry["attempt"]),
                    state=("ok" if SC.consult_result_validity(record).get("valid")
                           else "invalid_identity"),
                    consult_result=("ok" if SC.consult_result_validity(record).get("valid")
                                    else "invalid_identity"),
                    record_path=paths[0], error="",
                    transport_entered=True, response_received=True)
            except (BindingStateError, OSError) as exc:
                _safe_finish(journal, JOURNAL_INDETERMINATE,
                             record_path=paths[0],
                             error="binding_commit_failed")
                print(f"sol-error: cognition_partial_binding_state: {exc}；"
                      "记录已写，但绑定终态未提交，按未决处理。",
                      file=sys.stderr)
                return 9
        note = _safe_finish(
            journal, JOURNAL_COMPLETED, record_path=paths[0],
            extra={"request_sha256": journal.state.get("request_sha256", ""),
                   "actual_model": record.get("actual_model"),
                   "fallback_used": record.get("fallback_used")})
        if note:
            # 记录已落盘，但 journal 终态没写进去：不宣称成功，按持久化失败退出；
            # 磁盘上的 journal 仍是未收敛状态，同键请求不会被自动重发。
            print(f"sol-error: cognition_audit_write_failed: 记录已写入 "
                  f"{paths[0]}，但 journal 终态未提交（{note}）；"
                  "该状态不会自动重发，请先按记录与 journal 对账。",
                  file=sys.stderr)
            return 7
    finally:
        release_journal_lock(journal_lock)
        release_partial_binding_lock(binding_lock)
    if args.json:
        print(json.dumps(record, ensure_ascii=False, indent=1))
    else:
        print_summary(record, paths)
    consult_status = SC.consult_result_validity(record)
    if not consult_status.get("valid"):
        # 真正无效或无法确认（身份/响应/授权备用/绑定/记录一致性）才拒绝消费；
        # 授权备用模型的合法 fallback 结果仍正常消费并透明标注。
        print("身份或响应无效（identity_valid="
              f"{record.get('identity_valid')}，response_valid="
              f"{record.get('response_valid')}，fallback_used="
              f"{record.get('fallback_used')}；reason="
              + "、".join(consult_status.get("reasons") or [])
              + "）：不是可用的 Copilot CONSULT 结论，不得作为 Copilot 建议使用。",
              file=sys.stderr)
        return 9
    return 0


def _load_review_context(prior_path: str, disposition_path: str,
                         current_candidate_sha: str) -> dict | None:
    """读取上一轮 REVIEW 记录与 Finding 处置，构建工具校验过的增量上下文。"""
    prior_path = str(prior_path or "").strip()
    disposition_path = str(disposition_path or "").strip()
    if not prior_path:
        if disposition_path:
            raise CliUsageError(
                "--finding-disposition 必须与 --prior-review 一起使用")
        return None
    prior = read_json(prior_path, "--prior-review")
    dispositions = None
    if disposition_path:
        text = read_text(disposition_path, "--finding-disposition")
        try:
            dispositions = json.loads(text)
        except ValueError as exc:
            raise CliUsageError(
                f"--finding-disposition 不是合法 JSON：{exc}") from None
    try:
        return SC.build_review_context(
            prior, dispositions, current_candidate_sha=current_candidate_sha)
    except SC.CognitionUsageError as exc:
        raise CliUsageError(f"{exc.code}: {exc.detail}") from None


def cmd_review(args: argparse.Namespace) -> int:
    require_force_reason(args)
    materials = read_materials(args.materials)
    if not args.candidate:
        raise CliUsageError("review 必须提供 --candidate（候选身份 JSON）")
    candidate = read_json(args.candidate, "--candidate")
    workspace = str(candidate.get("workspace") or "")
    if not workspace:
        print("candidate-error: 候选缺少 workspace，无法在现场重采集；拒绝发送。",
              file=sys.stderr)
        return 9
    # 传入的候选 JSON 可能是旧的：发送前必须在同一工作区重采集一次。否则一份历史
    # 候选就能复用旧的 pass，哪怕代码早已改变。
    try:
        current = CI.capture(workspace,
                             apk=list((candidate.get("apk_sha256") or {}).keys()),
                             files=list((candidate.get("files") or {}).keys()))
    except CI.CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 9
    if str(current.get("candidate_sha256") or "") != \
            str(candidate.get("candidate_sha256") or ""):
        print("candidate-changed: 传入的候选 JSON 与现场不一致，拒绝发送；"
              "请重新采集候选身份后重试。", file=sys.stderr)
        print(json.dumps({"recorded": candidate.get("candidate_sha256"),
                          "live": current.get("candidate_sha256")},
                         ensure_ascii=False, indent=1), file=sys.stderr)
        return 9
    # 候选摘要不覆盖 index blob：`MM` 这类路径的暂存内容既不是 HEAD 也不是工作区。
    # FINAL REVIEW 在这类状态下失败关闭，保证「被评审的工作区内容」与随后由 index
    # 产生的提交内容不会出现未被摘要绑定的第三份内容。
    try:
        mixed = CI.index_worktree_mixed(workspace)
    except CI.CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 9
    if mixed:
        print("candidate-error: 暂存区内容未被候选摘要覆盖（index 与工作区不一致）："
              + ", ".join(mixed)
              + "；请先 `git add` 或 `git restore --staged` 统一暂存区后重新采集候选，"
              "再发起评审。", file=sys.stderr)
        return 9
    candidate = current
    criteria = load_criteria(args.criteria) if args.criteria else []
    criteria_mode = str(args.criteria or "").strip().lower()
    contract_mode = criteria_mode in SC.CONTRACT_MODES
    if contract_mode:
        SC.validate_contract_criteria(criteria)
    model = SC.resolve_model(args.model)
    context = "\n\n".join(args.context)
    # 与 CONSULT 同一准入口径：REVIEW 的视觉判断同样必须有真实图片；缺少图片
    # 只能显式降级并留证，不能因为调用成功就当成视觉评审通过。
    admission = admit_visual(args, materials=materials, question="",
                             context=context,
                             bases=[workspace, os.getcwd()])
    if admission is None:
        return 2
    images, visual, images_sha = admission
    materials_sha = hashlib.sha256(materials.encode("utf-8")).hexdigest()
    candidate_sha = str(candidate.get("candidate_sha256") or "")
    review_context = _load_review_context(
        str(getattr(args, "prior_review", "") or ""),
        str(getattr(args, "finding_disposition", "") or ""), candidate_sha)
    review_context_sha = str((review_context or {}).get("sha256") or "")
    request_key = SC.request_identity(
        mode="REVIEW", materials_sha256=materials_sha,
        candidate_sha256=candidate_sha, model=model, images_sha256=images_sha,
        context=context, question="", criteria=criteria,
        reasoning_effort=SC.effort_for_model(model),
        review_context_sha256=review_context_sha)
    out_dir = _out_dir(args.out)
    journal_lock = acquire_journal_lock(journal_path(out_dir, request_key))
    if journal_lock is None:
        print("sol-error: cognition_call_in_progress: 同一请求正在另一进程"
              "中执行（journal 锁被占用）；未自动重发，请等该调用结束后再"
              "核实。", file=sys.stderr)
        return 9
    try:
        return _review_locked(
            args, materials=materials, candidate=candidate, criteria=criteria,
            contract_mode=contract_mode, model=model, images=images,
            context=context, materials_sha=materials_sha,
            candidate_sha=candidate_sha, images_sha=images_sha,
            out_dir=out_dir, request_key=request_key, workspace=workspace,
            visual=visual, review_context=review_context)
    finally:
        release_journal_lock(journal_lock)

def _review_locked(args: argparse.Namespace, *, materials: str,
                   candidate: dict, criteria: list[dict], contract_mode: bool,
                   model: str, images: list[dict], context: str,
                   materials_sha: str, candidate_sha: str, images_sha: str,
                   out_dir: str, request_key: str, workspace: str,
                   visual: dict | None = None,
                   review_context: dict | None = None) -> int:
    """review 后半段：在 journal 锁内完成检查、发送、终态提交与漂移复核。"""
    prior_call = unresolved_call(out_dir, request_key)
    if prior_call is not None and (prior_call.get("broken") or not args.force):
        # 损坏/不可读/归属不明的 journal 连 --force 也不放行（同 consult）。
        print(render_unresolved_call(
            prior_call, journal_path(out_dir, request_key)), file=sys.stderr)
        return 9
    if prior_call is not None:
        archive_journal(journal_path(out_dir, request_key))
    if not args.force:
        prior = find_prior_review(out_dir, candidate_sha=candidate_sha,
                                  criteria_sha=SC.criteria_identity(criteria))
        if prior:
            # 只是提示，不改变发送资格：是否重复完整评审由调用方决定，工具不设门禁。
            print(
                f"review-duplicate: 同一候选与同一强制条件合同存在历史 FINAL REVIEW"
                f"（verdict={prior['record'].get('verdict')}）→ {prior['path']}；"
                "该提示只用于定位历史记录：仅当本次完整请求指纹（材料/背景/问题/"
                "模型/条件）与该记录逐项一致且记录通过核验时才复用，否则按新请求处理。"
                "确有实质新证据、新问题或候选变化时，用 --force --reason 说明变化点再做"
                "定向复核，不要为同一候选重做完整评审。",
                file=sys.stderr)
        hit = find_reusable(out_dir, mode="REVIEW", materials_sha=materials_sha,
                            candidate_sha=candidate_sha, model=model,
                            request_key=request_key, images_sha=images_sha)
        if hit:
            print(f"reuse: 相同请求已有 FINAL REVIEW 记录，未重复调用 -> "
                  f"{hit['path']}")
            record = hit["record"]
            if args.json:
                print(json.dumps(record, ensure_ascii=False, indent=1))
            else:
                print(f"verdict={record.get('verdict')} "
                      f"valid={record.get('ruling_valid')}")
            return 0 if record.get("ruling_valid") else 9
    frozen_at = _stamp()
    journal = CallJournal(
        out_dir, request_key=request_key, mode="REVIEW",
        materials_sha256=materials_sha, candidate_sha256=candidate_sha,
        requested_model=model,
        request_inputs=SC.request_input_facts(
            mode="REVIEW", materials_sha256=materials_sha,
            candidate_sha256=candidate_sha, model=model,
            images_sha256=images_sha, context=context, question="",
            criteria=criteria,
            reasoning_effort=SC.effort_for_model(model),
            review_context_sha256=str((review_context or {}).get("sha256") or "")))
    journal.state["candidate_freeze"] = {
        "schema": "copilot-candidate-freeze/v1",
        "frozen_at": frozen_at,
        "candidate_sha256": candidate_sha,
        "workspace": workspace,
        "state": "frozen",
    }
    journal.save()
    try:
        record = SC.run_review(
            materials, candidate=candidate, criteria=criteria,
            context=context, model=model,
            timeout=args.timeout, images=images,
            journal_hook=journal.hook, review_context=review_context)
    except SC.CognitionError as exc:
        try:
            path = write_failure(out_dir, mode="REVIEW", exc=exc,
                                 materials=materials, candidate=candidate,
                                 model=model, request_key=request_key,
                                 extra={"visual_review": visual or {}})
        except CliFsError as io_exc:
            note = _safe_finish(
                journal, journal_failure_status(journal, exc),
                error=str(getattr(exc, "code", "") or ""))
            print(
                "sol-error: cognition_audit_write_failed: 失败记录未写入"
                f"（{io_exc}）；原始错误 "
                f"{str(getattr(exc, 'code', '') or type(exc).__name__)}。"
                "journal 保持真实传输状态，发送结果不明时不会自动重发。"
                + (f" journal 终态也写入失败：{note}" if note else ""),
                file=sys.stderr)
            raise
        note = _safe_finish(
            journal, journal_failure_status(journal, exc), record_path=path,
            error=str(getattr(exc, "code", "") or ""))
        print(f"failure-record: {path}", file=sys.stderr)
        if note:
            raise CliFsError(
                f"journal 终态写入失败：{note}；原始错误 "
                f"{str(getattr(exc, 'code', '') or '')}；失败记录已写，但发送"
                "状态未收敛，不允许自动重发")
        raise
    except BaseException as exc:
        if getattr(exc, "journal_persist_failed", False):
            # 发送前 journal 未能可靠持久化：传输未进入，磁盘 journal 保持
            # prepared（该状态本身阻止自动重发）；不改写磁盘状态、不伪装成功。
            print(
                "sol-error: cognition_journal_persist_failed: 发送前的 journal "
                "状态未能可靠持久化，已阻止发送（传输未进入）；磁盘 journal 当前为 "
                f"{_journal_disk_status(out_dir, request_key)}"
                f"（{JOURNAL_PREPARED} / {JOURNAL_IN_FLIGHT} 都阻止自动重发）。"
                f"请先修复 {journal.path} 的写入条件（权限/磁盘/目录）后核实。",
                file=sys.stderr)
            raise
        mark_interrupted(journal)
        raise
    # 远程裁定可能耗时一分多钟：返回后必须再采一次现场。期间候选变了，这份裁定
    # 审的就是过去的现场，只能作为无效证据保留，不能作为当前候选的终态。
    # 只比摘要不够：子模块工作区在调用窗口内变脏、而父仓库配置了
    # `submodule.<name>.ignore=all` 时，父 porcelain 与摘要都不变，但提交内容已
    # 不再等于评审内容。因此返回后必须重跑完整门禁（含子模块递归与隐藏标志）。
    drift = None
    try:
        after = CI.capture(workspace,
                           apk=list((candidate.get("apk_sha256") or {}).keys()),
                           files=list((candidate.get("files") or {}).keys()))
        mixed_after = CI.index_worktree_mixed(workspace)
    except CI.CandidateError as exc:
        drift = {"recorded": candidate_sha, "live": "",
                 "error": str(exc), "at": _stamp()}
    else:
        live = str(after.get("candidate_sha256") or "")
        if live != candidate_sha:
            drift = {"recorded": candidate_sha, "live": live, "at": _stamp()}
        elif mixed_after:
            drift = {"recorded": candidate_sha, "live": live,
                     "reason": "index-worktree-mixed",
                     "mixed": mixed_after, "at": _stamp()}
    freeze = {
        "schema": "copilot-candidate-freeze/v1",
        "frozen_at": frozen_at,
        "candidate_sha256": candidate_sha,
        "workspace": workspace,
        "start_verified": True,
        "post_call_checked_at": _stamp(),
        "end_candidate_sha256": (str((after or {}).get("candidate_sha256") or "")
                                 if 'after' in locals() else ""),
        "end_verified": not bool(drift),
        "drift": drift or {},
    }
    record["candidate_freeze"] = freeze
    if drift:
        record["candidate_drift"] = drift
        # 候选漂移同时使工具核销的 candidate_binding 条件失效：按调用后的现场重算
        # 条件状态，再记录绑定问题，保证记录与 verify 重放同一口径。
        SC.apply_criteria_ownership(
            record, criteria, identity_valid=record.get("identity_valid"),
            candidate_echo_ok=True, candidate_drift=True,
            fallback_used=bool(record.get("fallback_used")))
        binding = list(record.get("criteria_problems") or [])
        if str(record.get("requested_model")) != SC.DEFAULT_MODEL:
            binding.append("model-not-primary")
        binding.append("candidate-index-mixed-during-call"
                       if drift.get("reason") == "index-worktree-mixed"
                       else "candidate-drift-during-call")
        record["binding_problems"] = binding
        record["ruling_valid"] = False
    if contract_mode:
        contract = SC.contract_by_name(criteria_mode)
        record["criteria_contract"] = {
            "mode": contract["name"],
            "count": len(criteria),
            "ids": [item.get("id") for item in criteria],
            "criteria_sha256": SC.criteria_identity(criteria),
            "contract_sha256": contract["sha256"],
        }
    if args.force:
        record["force_reason"] = str(args.reason).strip()
    record["call_journal"] = {
        "schema": CALL_JOURNAL_SCHEMA,
        "path": journal.path,
        "status": JOURNAL_COMPLETED,
        "request_sha256": journal.state.get("request_sha256", ""),
        "attempts": journal.state.get("attempts", 0),
        "raw_saved": bool(journal.state.get("raw")),
    }
    record["visual_review"] = visual or {}
    try:
        paths = write_record(out_dir, record, name=args.name)
    except CliFsError as io_exc:
        print(f"sol-error: cognition_audit_write_failed: 已收到裁定，但调用记录"
              f"未写入（{io_exc}）；journal 保持 "
              f"{journal.state.get('status')}，不会伪造成成功记录，也不会"
              "自动重发。", file=sys.stderr)
        raise
    note = _safe_finish(
        journal, JOURNAL_COMPLETED, record_path=paths[0],
        extra={"request_sha256": journal.state.get("request_sha256", ""),
               "actual_model": record.get("actual_model"),
               "fallback_used": record.get("fallback_used"),
               "ruling_valid": record.get("ruling_valid")})
    if note:
        print(f"sol-error: cognition_audit_write_failed: 记录已写入 "
              f"{paths[0]}，但 journal 终态未提交（{note}）；"
              "该状态不会自动重发，请先按记录与 journal 对账。",
              file=sys.stderr)
        return 7
    if args.json:
        print(json.dumps(record, ensure_ascii=False, indent=1))
    else:
        print_summary(record, paths)
    if drift:
        if drift.get("reason") == "index-worktree-mixed":
            print("candidate-index-mixed: 调用期间候选现场出现暂存/子模块/隐藏标志"
                  "混合态（摘要无法覆盖），该裁定对当前候选无效；"
                  "请统一暂存区与子模块状态后重新采集候选并重新评审。",
                  file=sys.stderr)
        else:
            print("candidate-drift: 调用期间现场候选已变化，该裁定对当前候选无效；"
                  "请重新采集候选身份后重新评审。", file=sys.stderr)
        print(json.dumps(drift, ensure_ascii=False, indent=1), file=sys.stderr)
        return 9
    if not record.get("ruling_valid"):
        reasons = ", ".join(
            record.get("binding_problems") or record.get("criteria_problems")
            or []) or _invalid_reasons(record)[0]
        print(f"裁定无效（{reasons}）：该结果不得作为 Copilot 最终评审结论。",
              file=sys.stderr)
        return 9
    return 0


def cmd_criteria(args: argparse.Namespace) -> int:
    """打印原始合同（或校验一个自定义条件文件），不联网、不写文件。"""
    if args.file:
        try:
            rows = load_criteria(args.file)
        except SystemExit as exc:
            facts = {"schema": "copilot-sol-criteria/v1",
                     "contract_mode": False, "contract_ok": False,
                     "problems": [str(exc)]}
            print(json.dumps(facts, ensure_ascii=False, indent=1))
            return 2
        contract = {"name": "custom", "titles": {},
                    # 自定义条件不属于任何保留合同：不冒充 C1–C10 的摘要。
                    "sha256": ""}
        # 自定义条件（任务书 ACCEPTANCE）只做结构校验：编号由任务定义，正文不套
        # 历史合同（C1–C10 / V113-xx 只在显式选择合同时逐字校验）。
        problems = []
    else:
        contract = SC.contract_by_name(getattr(args, "contract", "") or
                                       SC.CONTRACT_MODE)
        rows = (SC.release_criteria() if contract["name"] == SC.RELEASE_CONTRACT_ID
                else SC.original_criteria())
        problems = SC.criteria_contract_problems(rows)
    facts = {
        "schema": "copilot-sol-criteria/v1",
        "contract_mode": not args.file,
        "contract": contract["name"],
        "count": len(rows),
        "ids": [str(item.get("id") or "") for item in rows],
        "criteria_sha256": SC.criteria_identity(rows),
        "contract_sha256": contract["sha256"],
        "contract_ok": not problems,
        "problems": problems,
    }
    if args.json:
        print(json.dumps(facts, ensure_ascii=False, indent=1))
    else:
        for item in rows:
            cid = str(item.get("id") or "")
            title = contract["titles"].get(cid.upper(), "")
            label = f"{cid} {title}：" if title else f"{cid}："
            print(f"{label}{item.get('text') or ''}")
        print("")
        print(f"count={facts['count']} contract_ok={facts['contract_ok']}")
        print(f"criteria_sha256={facts['criteria_sha256']}")
        if facts["contract_sha256"]:
            print(f"contract_sha256={facts['contract_sha256']}")
        else:
            print(f"contract={facts['contract']}（自定义条件，无保留合同摘要）")
        if problems:
            print("problems: " + ", ".join(problems))
    return 0 if not problems else 2


_PREFLIGHT_FOCUS_HEADINGS = ("评审问题", "本次问题", "审查问题", "review_focus",
                              "review question", "focus")
_PREFLIGHT_DECISION_RE = re.compile(
    r"(是否|能否|应否|改变|决策|判断|确认|核对|建议|结论|"
    r"whether|should|decide|decision|verdict|accept|change)", re.IGNORECASE)
_PREFLIGHT_RAW_TEST_RE = re.compile(
    r"(Ran\s+\d+\s+tests?|pytest\s+.*(passed|failed|ok)|"
    r"\d+\s+passed|unittest.*\b(OK|FAILED)\b|exit[_ ]?code\s*[=:]\s*\d+)",
    re.IGNORECASE)
_PREFLIGHT_TEST_CLAIM_RE = re.compile(
    r"(测试通过|测试全部通过|所有测试通过|tests?\s+(all\s+)?pass(ed)?|"
    r"test\s+suite\s+passed|回归通过)", re.IGNORECASE)
_PREFLIGHT_NEW_EVIDENCE_RE = re.compile(
    r"(新增证据|新证据|补充证据|new[_ ]evidence|additional evidence)",
    re.IGNORECASE)
_PREFLIGHT_DECISION_CHANGE_RE = re.compile(
    r"(希望改变|改变判断|目标判断|决策变化|是否改变|reopen|decision[_ ]change|"
    r"changes?[_ ]judgment|why.*change)", re.IGNORECASE)
_PREFLIGHT_EVENT_LINE_RE = re.compile(
    r"(?m)^\s*(?:[-*]\s*)?(?:事件时间|event[_ ]time)\s*[:：=]\s*([^\n]+)",
    re.IGNORECASE)
_PREFLIGHT_EVIDENCE_PATH_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:Evidence-Path|证据路径|原始证据路径)"
    r"\s*[:：=]\s*([^\s|]+)(?:\s*[|,;]?\s*sha256\s*[:=]\s*([0-9a-fA-F]{64}))?"
)
_PREFLIGHT_SHA_LINE_RE = re.compile(
    r"(?im)^\s*(?:[-*]\s*)?(?:candidate_sha256|候选摘要|候选 SHA-256)"
    r"\s*[:：=]\s*([0-9a-fA-F]{64})\b")


def _extract_markdown_section(materials: str, headings: tuple[str, ...]) -> str:
    wanted = {re.sub(r"[\s_-]+", "", h).casefold() for h in headings}
    current = None
    level = 0
    buf: list[str] = []
    found: list[str] = []
    fenced = False
    for line in materials.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            if current is not None:
                buf.append(line)
            continue
        heading = None if fenced else re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if not heading:
            if current is not None:
                buf.append(line)
            continue
        this_level = len(heading.group(1))
        label = re.sub(r"[\s_-]+", "", heading.group(2).strip()).casefold()
        if current is not None and this_level > level:
            buf.append(line)
            continue
        if current is not None:
            found.append("\n".join(buf).strip())
        if label in wanted:
            current, level, buf = label, this_level, []
        else:
            current, level, buf = None, this_level, []
    if current is not None:
        found.append("\n".join(buf).strip())
    return "\n".join(item for item in found if item).strip()


def _preflight_self_sufficiency(
        materials: str, *, candidate: dict | None, candidate_sha: str,
        prior_review_path: str, disposition_path: str,
        force: bool, reason: str) -> tuple[list[str], dict]:
    """O2：离线可发现的自足性问题；返回 (problems, facts)。"""
    problems: list[str] = []
    facts: dict = {}
    # 1) 材料中显式写的候选 SHA 必须与当前候选一致。
    declared = sorted({m.group(1).lower() for m in
                       _PREFLIGHT_SHA_LINE_RE.finditer(materials)})
    facts["declared_candidate_sha256"] = declared
    if candidate_sha:
        mismatched = [value for value in declared if value != candidate_sha.lower()]
        if mismatched:
            problems.append(
                "materials: 材料声明的 candidate_sha256 与当前候选不一致："
                + ", ".join(mismatched))
    # 2) 明确的原始证据路径与可选 SHA-256。
    bases = []
    if isinstance(candidate, dict) and candidate.get("workspace"):
        bases.append(str(candidate["workspace"]))
    bases.append(os.getcwd())
    evidence_rows: list[dict] = []
    for match in _PREFLIGHT_EVIDENCE_PATH_RE.finditer(materials):
        raw_path = match.group(1).strip().strip("`'\"")
        declared_sha = (match.group(2) or "").lower()
        resolved = ""
        if os.path.isabs(os.path.expanduser(raw_path)):
            resolved = os.path.expanduser(raw_path)
        else:
            for base in bases:
                candidate_path = os.path.join(base, raw_path)
                if os.path.exists(candidate_path):
                    resolved = candidate_path
                    break
            if not resolved:
                resolved = os.path.join(bases[0], raw_path)
        exists = os.path.isfile(resolved)
        actual_sha = ""
        if exists:
            with open(resolved, "rb") as handle:
                actual_sha = hashlib.sha256(handle.read()).hexdigest()
        row = {"path": raw_path, "resolved": resolved, "exists": exists,
               "declared_sha256": declared_sha, "actual_sha256": actual_sha}
        evidence_rows.append(row)
        if not exists:
            problems.append(f"evidence: 原始证据路径不存在：{raw_path}")
        elif declared_sha and declared_sha != actual_sha:
            problems.append(
                f"evidence: 原始证据 SHA-256 不一致：{raw_path}")
    facts["evidence_paths"] = evidence_rows
    # 3) 测试结果必须是真实执行记录；只有“测试通过”式声称没有原始记录时阻断。
    raw_tests = bool(_PREFLIGHT_RAW_TEST_RE.search(materials))
    test_claim = bool(_PREFLIGHT_TEST_CLAIM_RE.search(materials))
    facts["test_evidence"] = {
        "raw_execution_marker": raw_tests,
        "claim_only": bool(test_claim and not raw_tests),
    }
    if test_claim and not raw_tests:
        problems.append(
            "tests: 材料声称测试通过但没有真实执行记录（需含命令输出如 "
            "`Ran N tests OK` / exit code）")
    # 4) REVIEW 问题必须明确且指向可能改变判断的事项。
    focus = _extract_markdown_section(materials, _PREFLIGHT_FOCUS_HEADINGS)
    if not focus:
        inline = re.search(
            r"(?im)^\s*(?:[-*]\s*)?(?:Review-Focus|评审问题|本次问题|审查问题)"
            r"\s*[:：=]\s*(.+)$", materials)
        focus = inline.group(1).strip() if inline else ""
    decision_relevant = bool(focus and _PREFLIGHT_DECISION_RE.search(focus))
    facts["review_focus"] = {
        "text": focus,
        "present": bool(focus),
        "decision_relevant": decision_relevant,
    }
    if not focus:
        problems.append("review: 缺少明确的评审问题（## 评审问题 或 Review-Focus）")
    elif not decision_relevant:
        problems.append(
            "review: 评审问题未指向可能改变判断/决策的事项，无法确认本次评审价值")
    # 5) 事件时间线（若材料显式给出）：必须是带时区的 ISO 时间且不晚于当前。
    timeline: list[dict] = []
    now = datetime.now(timezone.utc)
    for index, match in enumerate(_PREFLIGHT_EVENT_LINE_RE.finditer(materials), 1):
        raw = match.group(1).strip().strip("`'\",;")
        if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", raw):
            problems.append(
                f"timeline: 事件时间不是 ISO 8601（需 YYYY-MM-DDTHH:MM[:SS]）：{raw}")
            timeline.append({"raw": raw, "valid": False})
            continue
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            problems.append(f"timeline: 事件时间不是 ISO 8601：{raw}")
            timeline.append({"raw": raw, "valid": False})
            continue
        if parsed.tzinfo is None:
            problems.append(f"timeline: 事件时间缺少时区：{raw}")
            timeline.append({"raw": raw, "valid": False})
            continue
        future = parsed.astimezone(timezone.utc) > now + timedelta(minutes=5)
        if future:
            problems.append(f"timeline: 事件时间晚于当前时间：{raw}")
        timeline.append({"raw": raw, "utc": parsed.astimezone(
            timezone.utc).isoformat(), "future": future})
    facts["event_timeline"] = timeline
    # 6) 补证复审：对应上一轮 Finding、新增证据、希望改变的判断；同候选 PASS 不重复。
    prior_path = str(prior_review_path or "").strip()
    dispositions: list[dict] = []
    if disposition_path:
        try:
            raw_disp = json.loads(read_text(disposition_path,
                                            "--finding-disposition"))
            if isinstance(raw_disp, dict):
                raw_disp = raw_disp.get("findings")
            if not isinstance(raw_disp, list):
                problems.append("prior-review: --finding-disposition 必须是数组或含 findings 数组的对象")
            else:
                dispositions = [item for item in raw_disp if isinstance(item, dict)]
        except (CliUsageError, CliFsError, ValueError) as exc:
            problems.append(f"prior-review: --finding-disposition 无法解析：{exc}")
    facts["finding_dispositions"] = dispositions
    # O12：复用既有 Finding 处置结构，只在调用方提供结构化字段时校验价值证据链：
    # GPT 建议/发现 -> ZCode 判断 -> 实际变化 -> 验证结果 -> 原问题是否解决。
    # 普通低风险/旧格式处置保持兼容，不新增价值管理系统，也不强制所有任务填写。
    value_trace: list[dict] = []
    trace_fields = ("decision", "reason", "change_evidence",
                    "verification_status", "verification_evidence",
                    "problem_resolved")
    for disp in dispositions:
        if not any(key in disp for key in trace_fields):
            continue
        fid = str(disp.get("id") or "").upper() or "(missing-id)"
        status = str(disp.get("status") or "").lower()
        decision = str(disp.get("decision") or "").strip().upper()
        reason = str(disp.get("reason") or "").strip()
        change_evidence = str(disp.get("change_evidence") or "").strip()
        verify_status = str(disp.get("verification_status") or "").strip().lower()
        verify_evidence = str(disp.get("verification_evidence") or "").strip()
        problem_resolved = str(disp.get("problem_resolved") or "").strip().lower()
        if decision and decision not in ("ADOPTED", "MODIFIED", "REJECTED"):
            problems.append(
                f"value-trace: Finding {fid} decision 必须是 ADOPTED/MODIFIED/REJECTED")
        if decision == "REJECTED" and not reason:
            problems.append(f"value-trace: Finding {fid} 拒绝建议必须保留理由")
        if verify_status and verify_status not in (
                "passed", "failed", "not_verified", "not_run"):
            problems.append(
                f"value-trace: Finding {fid} verification_status 未知：{verify_status}")
        if problem_resolved and problem_resolved not in (
                "resolved", "partially_resolved", "not_resolved", "not_verified"):
            problems.append(
                f"value-trace: Finding {fid} problem_resolved 未知：{problem_resolved}")
        if verify_status == "passed" and not verify_evidence:
            problems.append(
                f"value-trace: Finding {fid} 声明验证通过必须提供 verification_evidence")
        if status == "resolved" and ("decision" in disp
                                     or "verification_status" in disp
                                     or "problem_resolved" in disp):
            if decision in ("ADOPTED", "MODIFIED") and not change_evidence:
                problems.append(
                    f"value-trace: Finding {fid} 已采纳/修改必须提供实际变化证据 change_evidence")
            if verify_status != "passed" or not verify_evidence:
                problems.append(
                    f"value-trace: Finding {fid} 标记 resolved 必须有实际验证通过"
                    "（verification_status=passed 与 verification_evidence）；"
                    "ADOPTED 不等于修复成功")
        if problem_resolved == "resolved" and (
                verify_status != "passed" or not verify_evidence):
            problems.append(
                f"value-trace: Finding {fid} problem_resolved=resolved 需要实际验证通过")
        value_trace.append({
            "id": fid, "status": status,
            "decision": decision, "reason": reason,
            "change_evidence": change_evidence,
            "verification_status": verify_status,
            "verification_evidence": verify_evidence,
            "problem_resolved": problem_resolved,
        })
    facts["value_trace"] = value_trace
    if prior_path:
        prior = None
        prior_problems: list[str] = []
        try:
            prior = read_json(prior_path, "--prior-review")
        except (CliUsageError, CliFsError) as exc:
            problems.append(f"prior-review: {exc}")
        if isinstance(prior, dict):
            if str(prior.get("mode") or "").upper() != "REVIEW":
                problems.append("prior-review: 指定记录不是 FINAL REVIEW")
                prior_problems.append("mode-invalid")
            prior_problems.extend(SC.record_problem(prior))
            if prior_problems:
                problems.append(
                    "prior-review: 上一轮记录未通过核验：" + ", ".join(prior_problems))
            if not prior_problems:
                try:
                    context_obj = SC.build_review_context(
                        prior, dispositions or None,
                        current_candidate_sha=candidate_sha)
                except SC.CognitionUsageError as exc:
                    problems.append(
                        f"prior-review: {exc.code}: {exc.detail}")
                else:
                    facts["review_context"] = {
                        "sha256": context_obj["sha256"],
                        "round": context_obj["round"],
                        "candidate_relation": context_obj[
                            "candidate_relation"],
                        "unresolved_prior_findings": context_obj[
                            "unresolved_prior_findings"],
                        "missing_dispositions": context_obj[
                            "missing_dispositions"],
                    }
                    facts["review_context_sha256"] = context_obj["sha256"]
            prior_candidate = str(prior.get("candidate_sha256") or "")
            prior_findings = [item for item in prior.get("findings") or []
                              if isinstance(item, dict)]
            unresolved = [
                item for item in prior_findings
                if str(item.get("severity") or "").lower() in ("blocking", "major")
                and str(item.get("kind") or "defect").lower() in ("defect", "evidence_gap")
            ]
            facts["prior_review"] = {
                "candidate_sha256": prior_candidate,
                "verdict": prior.get("verdict"),
                "ruling_valid": prior.get("ruling_valid"),
                "materials_sha256": prior.get("materials_sha256"),
                "prior_finding_ids": [str(item.get("id") or "")
                                      for item in unresolved],
            }
            if prior_candidate and candidate_sha \
                    and prior_candidate == candidate_sha \
                    and prior.get("verdict") == "pass" \
                    and prior.get("ruling_valid"):
                if not (force and str(reason or "").strip()):
                    problems.append(
                        "prior-review: 同一候选已有有效 PASS；PASS 后默认停止，"
                        "只有用户明确要求或重大新风险才重开（--force --reason 说明）")
            if (prior.get("materials_sha256")
                    and str(prior.get("materials_sha256"))
                    == hashlib.sha256(materials.encode("utf-8")).hexdigest()):
                problems.append(
                    "prior-review: 材料与上一轮完全相同；应复用既有记录，"
                    "不得为文字/格式变化重复付费评审")
            if unresolved:
                if dispositions:
                    by_id = {str(item.get("id") or "").upper(): item
                             for item in dispositions}
                    for item in unresolved:
                        fid = str(item.get("id") or "").upper()
                        disp = by_id.get(fid)
                        if disp is None:
                            problems.append(
                                f"prior-review: 上一轮 Finding {fid} 缺少处置记录")
                            continue
                        status = str(disp.get("status") or "").lower()
                        if status not in ("resolved", "open", "unverifiable",
                                          "reopened"):
                            problems.append(
                                f"prior-review: Finding {fid} 处置状态未知：{status}")
                        if not str(disp.get("evidence") or "").strip():
                            problems.append(
                                f"prior-review: Finding {fid} 处置缺少证据")
                        if status in ("open", "reopened") and not str(
                                disp.get("new_evidence") or "").strip():
                            problems.append(
                                f"prior-review: 未解决 Finding {fid} 缺少新增证据")
                else:
                    for item in unresolved:
                        fid = str(item.get("id") or "").upper()
                        if not re.search(r"(?i)\b" + re.escape(fid) + r"\b",
                                         materials):
                            problems.append(
                                f"prior-review: 材料未说明上一轮 Finding {fid} 的处置")
                    if unresolved and not _PREFLIGHT_NEW_EVIDENCE_RE.search(materials):
                        problems.append(
                            "prior-review: 补证复审缺少本次新增证据说明")
                    if unresolved and not _PREFLIGHT_DECISION_CHANGE_RE.search(
                            materials + "\n" + focus):
                        problems.append(
                            "prior-review: 未说明本轮希望改变的判断/决策")
                if str(prior.get("verdict") or "").lower() in ("partial", "blocked"):
                    if not (_PREFLIGHT_NEW_EVIDENCE_RE.search(materials)
                            or any(str(item.get("new_evidence") or "").strip()
                                   for item in dispositions)):
                        problems.append(
                            "prior-review: 上一轮 PARTIAL/BLOCKED 后的复审必须说明本次新增证据")
                    if not (_PREFLIGHT_DECISION_CHANGE_RE.search(materials + "\n" + focus)
                            or any(str(item.get("decision_change")
                                        or item.get("changes_judgment") or "").strip()
                                   for item in dispositions)):
                        problems.append(
                            "prior-review: 上一轮 PARTIAL/BLOCKED 后的复审必须说明希望改变的判断/决策")
    facts["self_sufficiency_checked"] = True
    return problems, facts


def cmd_preflight(args: argparse.Namespace) -> int:
    """FINAL REVIEW 发送前的本地自检：不联网、不读凭据、不写任何文件。

    它把“材料是否够评审、候选是否还是现场、条件是否原合同、请求指纹是否可复算”
    一次问清，避免用一次付费调用去发现本可本地发现的问题（一次性评审的第一道闸）。
    """
    problems: list[str] = []
    facts: dict = {"schema": "copilot-sol-preflight/v1", "mode": "REVIEW"}
    materials = ""
    try:
        materials = read_materials(args.materials)
    except SystemExit as exc:
        problems.append(f"materials:{exc}")
    if materials:
        try:
            SC.validate_materials(materials, "REVIEW")
        except SC.CognitionError as exc:
            problems.append(f"{exc.code}: {exc.detail}")
    candidate = None
    if not args.candidate:
        problems.append("candidate: 缺少 --candidate（REVIEW 必须绑定候选）")
    else:
        try:
            candidate = read_json(args.candidate, "--candidate")
        except SystemExit as exc:
            problems.append(f"candidate: {exc}")
    if isinstance(candidate, dict):
        workspace = str(candidate.get("workspace") or "")
        recorded = str(candidate.get("candidate_sha256") or "")
        if not workspace:
            problems.append("candidate: 缺少 workspace，无法重采集现场")
        else:
            try:
                current = CI.capture(
                    workspace,
                    apk=list((candidate.get("apk_sha256") or {}).keys()),
                    files=list((candidate.get("files") or {}).keys()))
            except CI.CandidateError as exc:
                problems.append(f"candidate: 现场重采集失败：{exc}")
            else:
                live = str(current.get("candidate_sha256") or "")
                facts["candidate"] = {
                    "recorded_sha256": recorded,
                    "live_sha256": live,
                    "equal": live == recorded,
                    "dirty": bool(current.get("dirty")),
                    "changed_files": len(current.get("changed_files") or []),
                }
                if live != recorded:
                    problems.append(
                        "candidate: 传入的候选 JSON 与现场不一致（stale），"
                        "需重新采集后再评审")
                # 与 `review` 保持同一判据：暂存内容既不是 HEAD 也不是工作区时，
                # 身份摘要绑不住它，发送前就应当拒绝（review 侧同样 exit 9）。
                try:
                    mixed = CI.index_worktree_mixed(workspace)
                except CI.CandidateError as exc:
                    problems.append(f"candidate: 暂存区状态不可判定：{exc}")
                else:
                    facts["candidate"]["index_worktree_mixed"] = mixed
                    if mixed:
                        problems.append(
                            "candidate: 暂存区内容未被候选摘要覆盖（index 与工作区"
                            "不一致）：" + ", ".join(mixed)
                            + "；review 会拒绝发送")
    criteria: list[dict] = []
    criteria_arg = str(args.criteria or "").strip()
    rows: list[dict] = []
    if criteria_arg:
        try:
            criteria = load_criteria(criteria_arg)
        except SystemExit as exc:
            problems.append(f"criteria: {exc}")
    # 与 `review` 同一口径：没有显式给条件时不做任何合同校验（review 侧同样
    # criteria=[]）；只有显式条件才参与请求指纹，否则 preflight 显示的
    # request_key 与实际记录身份必然不同。
    if criteria:
        try:
            rows = SC.validate_criteria(criteria)
        except SC.CognitionError as exc:
            problems.append(f"{exc.code}: {exc.detail}")
            rows = []
        # 只有显式选择历史合同（original / v113）才逐字校验正文；任务自定义条件
        # 文件（如 V5.4 ACCEPTANCE 的 C1..Cn）由任务书定义，不套用历史合同文本。
        if rows and criteria_arg.lower() in SC.CONTRACT_MODES:
            problems += [f"criteria: {item}"
                         for item in SC.criteria_contract_problems(rows)]
    requested_mode = criteria_arg.lower() if criteria_arg else "none"
    contract_name = (requested_mode if requested_mode in SC.CONTRACT_MODES
                     else ("custom" if criteria else "none"))
    facts["criteria"] = {
        "mode": contract_name,
        "count": len(rows),
        "criteria_sha256": SC.criteria_identity(rows) if rows else "",
        # 只有显式选择保留合同才有合同摘要；自定义条件（V5.4 ACCEPTANCE 的
        # C1..Cn）由任务书定义，不能显示成 C1–C10 的摘要。
        "contract_sha256": (SC.contract_by_name(contract_name)["sha256"]
                            if contract_name in SC.CONTRACT_MODES else ""),
    }
    try:
        model = SC.resolve_model(args.model)
    except SC.CognitionError as exc:
        problems.append(f"{exc.code}: {exc.detail}")
        model = ""
    images: list[dict] = []
    images_sha = ""
    context = "\n\n".join(args.context)
    # 与 review 同一准入与自动发现口径，否则带图/自动发现的评审请求指纹
    # 会在 preflight 与实际发送之间不一致。
    admission = None
    try:
        admission = admit_visual(
            args, materials=materials, question="", context=context,
            bases=[str((candidate or {}).get("workspace") or ""), os.getcwd()])
    except SystemExit as exc:
        problems.append(f"images: 无法读取图片材料（{exc.code}）")
    if admission is None:
        if not problems:
            problems.append("visual: 视觉准入未通过（见 stderr 错误码）")
    else:
        images, visual, images_sha = admission
        facts["visual_review"] = visual
    facts["images_sha256"] = images_sha
    materials_sha = (hashlib.sha256(materials.encode("utf-8")).hexdigest()
                     if materials else "")
    candidate_sha = str((candidate or {}).get("candidate_sha256") or "")
    facts["materials_sha256"] = materials_sha
    facts["materials_chars"] = len(materials)
    facts["model"] = model
    facts["evidence_presence"] = {
        key: (key in materials) for key in EVIDENCE_MARKERS}
    facts["evidence_missing"] = [
        f"{key}（{label}）" for key, label in EVIDENCE_MARKERS.items()
        if key not in materials]
    extra_problems, extra_facts = _preflight_self_sufficiency(
        materials, candidate=candidate, candidate_sha=candidate_sha,
        prior_review_path=str(getattr(args, "prior_review", "") or ""),
        disposition_path=str(getattr(args, "finding_disposition", "") or ""),
        force=bool(getattr(args, "force", False)),
        reason=str(getattr(args, "reason", "") or ""))
    problems.extend(extra_problems)
    facts.update(extra_facts)
    # 与 review 同一请求身份：上一轮增量上下文摘要纳入可选指纹字段。
    if model and materials:
        facts["request_inputs"] = SC.request_input_facts(
            mode="REVIEW", materials_sha256=materials_sha,
            candidate_sha256=candidate_sha, model=model,
            images_sha256=images_sha,
            context=context, question="", criteria=criteria,
            reasoning_effort=SC.effort_for_model(model),
            review_context_sha256=str(
                facts.get("review_context_sha256") or ""))
        facts["request_key"] = SC.request_key_from_inputs(
            facts["request_inputs"])
    if isinstance(candidate, dict):
        facts["candidate_diff"] = {
            "git_head": candidate.get("git_head", ""),
            "git_branch": candidate.get("git_branch", ""),
            "dirty": bool(candidate.get("dirty")),
            "changed_files": candidate.get("changed_files") or [],
        }
    facts["capability_boundary"] = list(CAPABILITY_BOUNDARY)
    facts["ready"] = not problems
    facts["problems"] = problems
    if args.json:
        print(json.dumps(facts, ensure_ascii=False, indent=1))
    else:
        contract_sha = facts.get("criteria", {}).get("contract_sha256", "")
        contract_label = (contract_sha[:16] + "…" if contract_sha
                          else f"{facts.get('criteria', {}).get('mode', 'none')}"
                               "（无保留合同摘要）")
        print(f"ready={facts['ready']} model={model} "
              f"criteria={facts.get('criteria', {}).get('count', 0)} "
              f"contract={contract_label}")
        if facts.get("candidate"):
            cand = facts["candidate"]
            print(f"candidate equal={cand['equal']} dirty={cand['dirty']} "
                  f"changed={cand['changed_files']} sha={cand['recorded_sha256'][:16]}…")
        if facts.get("request_key"):
            print(f"request_key={facts['request_key']}")
        if facts["evidence_missing"]:
            print("evidence missing: " + "; ".join(facts["evidence_missing"]))
        for item in problems:
            print(f"problem: {item}")
        for item in CAPABILITY_BOUNDARY:
            print(f"boundary: {item}")
    return 0 if not problems else 2


def cmd_evidence(args: argparse.Namespace) -> int:
    candidate = CI.capture(args.workspace, apk=args.apk, files=args.file)
    text = json.dumps(candidate, ensure_ascii=False, indent=1)
    if args.out:
        target = os.path.abspath(os.path.expanduser(args.out))
        try:
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
        except OSError as exc:
            raise CliFsError(f"证据文件写入失败：{target}：{exc}") from None
        if not args.json:
            print(target)
    if args.json or not args.out:
        print(text)
    return 0


def _file_sha256(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ""


def reconcile_journal(path: str) -> dict:
    """只读对账一份现有 journal，不改写文件、不发送请求、不伪造模型响应。

    返回 success / failure / UNKNOWN 三态；只有可核对终态才不是 UNKNOWN。
    in_flight / response_lost / indeterminate / prepared / 损坏 journal 及
    completed 但记录缺失或不可读都保留 UNKNOWN；原 journal 字节不变。
    """
    target = os.path.abspath(os.path.expanduser(str(path or "")))
    before_sha = _file_sha256(target)
    result: dict = {
        "schema": "copilot-sol-journal-reconcile/v1",
        "journal": target,
        "classification": "UNKNOWN",
        "request_key": "",
        "sent_at": "",
        "request_sha256": "",
        "candidate_sha256": "",
        "materials_sha256": "",
        "requested_model": "",
        "status": "",
        "record_path": "",
        "record_verified": None,
        "raw_reply_sha256": "",
        "auto_resend": 0,
        "problems": [],
        "journal_sha256_before": before_sha,
    }
    state, data, reason = _inspect_journal_file(target)
    if state != "ok" or not isinstance(data, dict):
        result["problems"].append(
            "journal-absent" if state == "absent"
            else f"journal-unusable:{reason or 'invalid'}")
        result["journal_sha256_after"] = _file_sha256(target)
        return result
    status = str(data.get("status") or "")
    result.update({
        "request_key": str(data.get("request_key") or ""),
        "status": status,
        "request_sha256": str(data.get("request_sha256") or ""),
        "candidate_sha256": str(data.get("candidate_sha256") or ""),
        "materials_sha256": str(data.get("materials_sha256") or ""),
        "requested_model": str(data.get("requested_model") or ""),
        "mode": str(data.get("mode") or ""),
        "request_inputs": data.get("request_inputs")
        if isinstance(data.get("request_inputs"), dict) else {},
        "created_at": str(data.get("created_at") or ""),
        "updated_at": str(data.get("updated_at") or ""),
    })
    events = [item for item in data.get("events") or [] if isinstance(item, dict)]
    send_events = [item for item in events if item.get("phase") == "send"]
    if send_events:
        result["sent_at"] = str(send_events[0].get("at") or "")
    else:
        result["sent_at"] = str(data.get("sent_at") or "")
    if not result["request_key"]:
        result["problems"].append("journal-request-key-missing")
    raw = data.get("raw") if isinstance(data.get("raw"), dict) else {}
    result["raw_reply_sha256"] = str(raw.get("reply_sha256") or "")
    result["raw_reply_saved"] = bool(raw.get("reply_text"))
    record_path = str(data.get("record_path") or "")
    result["record_path"] = record_path
    if status == "completed":
        if not record_path or not os.path.isfile(record_path):
            result["problems"].append(
                "completed-record-missing" if not record_path
                else "completed-record-not-found")
        else:
            try:
                with open(record_path, encoding="utf-8") as handle:
                    record = json.load(handle)
            except (OSError, ValueError) as exc:
                result["problems"].append(f"completed-record-unreadable:{exc}")
            else:
                if not isinstance(record, dict):
                    result["problems"].append("completed-record-not-object")
                else:
                    problems = SC.record_problem(record)
                    if str(record.get("request_key") or "") != result["request_key"]:
                        problems.append("record-request-key-mismatch")
                    result["record_verified"] = not problems
                    result["record_problems"] = problems
                    if problems:
                        result["classification"] = "failure"
                    else:
                        result["classification"] = "success"
    elif status in ("invalid", "not_sent"):
        result["classification"] = "failure"
    else:
        # prepared / in_flight / response_lost / indeterminate：没有可核对终态，
        # 保留 UNKNOWN，绝不自动重发。
        result["classification"] = "UNKNOWN"
    result["journal_sha256_after"] = _file_sha256(target)
    if before_sha and result["journal_sha256_after"] != before_sha:
        result["problems"].append("journal-changed-during-read")
        result["classification"] = "UNKNOWN"
    return result


def cmd_verify(args: argparse.Namespace) -> int:
    journal_arg = str(getattr(args, "journal", "") or "")
    record_arg = str(getattr(args, "record", "") or "")
    if journal_arg and record_arg:
        raise CliUsageError("verify 的 --record 与 --journal 不能同时使用")
    if not journal_arg and not record_arg:
        raise CliUsageError("verify 必须提供 --record 或 --journal")
    if journal_arg:
        facts = reconcile_journal(journal_arg)
        print(json.dumps(facts, ensure_ascii=False, indent=1))
        return 0 if facts.get("classification") == "success" else 9
    record = read_json(record_arg, "--record")
    stored = (record.get("candidate")
              if isinstance(record.get("candidate"), dict) else None)
    candidate = read_json(args.candidate, "--candidate") if args.candidate else stored
    materials = read_materials(args.materials) if args.materials else None
    problems = SC.record_problem(record, candidate=candidate, materials=materials)
    if not candidate:
        # REVIEW 必须绑定候选：候选对象缺失就无法判断“审的是不是现在的现场”，
        # 不能静默跳过现场核验。CONSULT 的候选是可选的，没有候选属正常形态。
        if str(record.get("mode") or "").strip().upper() == "REVIEW":
            problems.append("record:no-candidate")
    else:
        # 未显式给 --workspace 时，以候选记录里的工作区为准，避免在错误目录上比对。
        workspace = (args.workspace
                     or str(candidate.get("workspace") or ""))
        if not workspace:
            problems.append("live:workspace-missing")
        else:
            # 现场重采集必须带上原候选绑定的 APK 与显式文件，否则“文件还在不在”
            # 根本没被核验，差异会被漏报。
            apk = list((candidate.get("apk_sha256") or {}).keys())
            files = list((candidate.get("files") or {}).keys())
            try:
                current = CI.capture(workspace, apk=apk, files=files)
            except CI.CandidateError as exc:
                problems.append(f"live:candidate-unavailable:{exc}")
            else:
                problems += [f"live:{item}" for item in
                             CI.compare(candidate, current)["problems"]]
    print(json.dumps({"record": record_arg,
                      "mode": record.get("mode"),
                      "verdict": record.get("verdict"),
                      "valid": not problems,
                      "problems": problems}, ensure_ascii=False, indent=1))
    return 0 if not problems else 9


def cmd_doctor(args: argparse.Namespace) -> int:
    facts: dict = {
        "schema": "copilot-sol-doctor/v1",
        "provider": SC.PROVIDER,
        "models": list(SC.SUPPORTED_MODELS),
        "default_model": SC.resolve_model(""),
        "default_effort": SC.effort_for_model(SC.DEFAULT_MODEL),
        "fallback_models": list(SC.FALLBACK_MODELS),
        "fallback_model": SC.FALLBACK_MODEL,
        "fallback_enabled": SC.fallback_enabled(),
        "fallback_efforts": [SC.effort_for_model(item)
                             for item in SC.FALLBACK_MODELS],
        "max_model_attempts": SC.MAX_MODEL_ATTEMPTS,
        "model_aliases": dict(SC.MODEL_ALIASES),
        "legacy_primary_model": SC.LEGACY_PRIMARY_MODEL,
        "primary_model_history": [
            {"since": "12.1.0", "model": SC.DEFAULT_MODEL},
            {"since": "11.8.0", "model": SC.ASTRA_MODEL}],
        "reasoning": {"effort": SC.REASONING_EFFORT,
                      "model_efforts": dict(SC.MODEL_REASONING_EFFORTS),
                      "mode": SC.REASONING_MODE,
                      "zero_tool": True},
        "contract": {"count": len(SC.ORIGINAL_CONDITION_IDS),
                     "ids": list(SC.ORIGINAL_CONDITION_IDS),
                     "sha256": SC.ORIGINAL_CONDITIONS_SHA256},
    }
    problems: list[str] = []
    try:
        facts["base_url"] = SC.resolve_base_url()
    except SC.CognitionError as exc:
        facts["base_url"] = ""
        problems.append(exc.code)
    try:
        SC.resolve_api_key()
        facts["credentials_present"] = True
    except SC.CognitionError as exc:
        facts["credentials_present"] = False
        problems.append(exc.code)
    facts["provider_config"] = os.path.isfile(SC.ZCODE_PROVIDER_FILE)
    facts["ok"] = not problems
    facts["problems"] = problems
    print(json.dumps(facts, ensure_ascii=False, indent=1))
    return 0 if not problems else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copilot_sol.py",
        description="Copilot 调用入口：CONSULT 现场咨询 / FINAL REVIEW 独立评审。")
    sub = parser.add_subparsers(dest="command", required=True)

    consult = sub.add_parser("consult", help="向 Copilot 发起一次现场技术咨询")
    _common_call_args(consult)
    consult.add_argument("--question", default="", help="本次需要判断的事项")
    consult.add_argument(
        "--problem-type", default="auto",
        choices=["auto"] + list(SC.CONSULT_PROBLEM_TYPES),
        help="问题类型（默认 auto 视为 general，不按问题文本分类；显式指定时决定必填输出字段）")
    consult.add_argument(
        "--prior-consult", default="",
        help="父 CONSULT 记录 JSON：把上一轮有效判断关联进本次请求（可选；"
             "不接受 REVIEW 记录）")
    consult.add_argument(
        "--prior-review", default="",
        help="上一轮有效 FINAL REVIEW 记录 JSON：抽取最小参考材料注入本次"
             "CONSULT（findings/根因聚合/下一步/处置；旧判断不是新证据，"
             "不替代本轮独立判断）")
    consult.add_argument(
        "--feedback", default="",
        help="ZCode 执行反馈文件：真实执行结果/变化点/新证据（可选，CONSULT）")
    consult.add_argument(
        "--goal-replace", default="",
        help="显式替代当前有效目标/约束锚点（仅 CONSULT）：保留旧锚点为来源"
             "历史，不靠自由文本关键词推断；普通 --context 在父记录存在时只作"
             "本轮增量，不覆盖稳定锚点")
    consult.add_argument(
        "--partial-event", default="",
        help="首次工程 PARTIAL 事件 JSON：把 event_time/finding_id/evidence 与"
             "本次真实调用的 request_key、模型身份和结果绑定（可选，CONSULT；"
             "带事件时不复用历史缓存）。同一 task_id 在用户级登记区内只能成功"
             "绑定一次，换 --out 不能绕过；事件身份首次登记后冻结；只有确认"
             "未发送的失败可按原身份 --force --reason 重试。校验失败退出码 2")
    consult.set_defaults(func=cmd_consult)

    review = sub.add_parser("review", help="对最终候选发起一次 FINAL REVIEW")
    _common_call_args(review)
    review.add_argument("--criteria", default="",
                        help="强制完成条件：`original`（历史合同 C1–C10）、"
                             "`v113`（V11.3.0 版本化合同）或条件文件"
                             "（JSON 或逐行 `A1: 文本`；保留编号须逐字一致）")
    review.add_argument("--prior-review", default="",
                        help="上一轮有效 FINAL REVIEW 记录 JSON：由工具抽取最小"
                             "增量上下文注入本次请求（旧判断不是新证据）")
    review.add_argument("--finding-disposition", default="",
                        help="上一轮 Finding 处置 JSON 数组（需配 --prior-review；"
                             "resolved 以证据为准，open/reopened 需新证据）")
    review.set_defaults(func=cmd_review)

    criteria_cmd = sub.add_parser(
        "criteria", help="打印保留合同（C1–C10 / V113-xx），或校验条件文件（不联网）")
    criteria_cmd.add_argument("--file", default="",
                              help="要校验的条件文件（省略则打印保留合同）")
    criteria_cmd.add_argument("--contract", default=SC.CONTRACT_MODE,
                              choices=list(SC.CONTRACT_MODES),
                              help="要打印的保留合同：original（C1–C10，默认）"
                                   "或 v113（V11.3.0 版本化合同）")
    criteria_cmd.add_argument("--json", action="store_true")
    criteria_cmd.set_defaults(func=cmd_criteria)

    preflight = sub.add_parser(
        "preflight", help="FINAL REVIEW 发送前自检：材料/候选/条件/请求指纹（不联网）")
    preflight.add_argument("--materials", action="append", default=[],
                           required=True, help="材料文件（可重复；`-` 表示 stdin）")
    preflight.add_argument("--candidate", default="",
                           help="candidate_identity.py 生成的候选身份 JSON")
    preflight.add_argument("--criteria", default="",
                           help="条件文件或保留合同名（`original` / `v113`）；"
                                "省略时与 `review` 一致，不附加任何条件")
    preflight.add_argument("--context", action="append", default=[])
    preflight.add_argument("--model", default="")
    preflight.add_argument("--image", action="append", default=[],
                           help="图片材料（与 review 同一口径，参与请求指纹）")
    preflight.add_argument("--image-note", action="append", default=[])
    preflight.add_argument("--image-auto", action="store_true",
                           help="与 review 一致：从材料中的真实图片路径自动附加")
    preflight.add_argument("--visual", action="store_true",
                           help="与 review 一致：显式声明视觉判断")
    preflight.add_argument("--allow-text-visual", action="store_true")
    preflight.add_argument("--reason", default="")
    preflight.add_argument("--prior-review", default="",
                           help="上一轮 FINAL REVIEW 记录 JSON：检查 Finding 处置、"
                                "新增证据与是否重复评审")
    preflight.add_argument("--finding-disposition", default="",
                           help="上一轮 Findings 处置 JSON 数组")
    preflight.add_argument("--force", action="store_true",
                           help="已有同候选 PASS 时显式重开（需 --reason）")
    preflight.add_argument("--json", action="store_true")
    preflight.set_defaults(func=cmd_preflight)

    evidence = sub.add_parser("evidence", help="计算候选身份摘要")
    evidence.add_argument("--workspace", default=".")
    evidence.add_argument("--apk", action="append", default=[])
    evidence.add_argument("--file", action="append", default=[])
    evidence.add_argument("--out", default="")
    evidence.add_argument("--json", action="store_true")
    evidence.set_defaults(func=cmd_evidence)

    verify = sub.add_parser("verify", help="核验一条调用记录是否有效")
    verify.add_argument("--record", default="")
    verify.add_argument("--journal", default="",
                        help="只读对账一份 journal（不改写、不发送），输出 "
                             "success/failure/UNKNOWN")
    verify.add_argument("--workspace", default="",
                        help="工作区（默认取候选记录里的工作区，其次当前目录）")
    verify.add_argument("--candidate", default="")
    verify.add_argument("--materials", action="append", default=[])
    verify.set_defaults(func=cmd_verify)

    doctor = sub.add_parser("doctor", help="检查 Provider/模型/凭据配置（不联网）")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CliUsageError as exc:
        # 用户输入/参数问题统一退出码 2（与 argparse 和文档一致）。
        print(f"sol-error: {exc}", file=sys.stderr)
        return 2
    except CliFsError as exc:
        # 文件系统/持久化 I/O 失败统一退出码 7：不伪装成用法错误，也不暴露
        # Python traceback。写入失败绝不返回 0。
        print(f"sol-error: cli_io_error: {exc}", file=sys.stderr)
        return 7
    except SC.CognitionError as exc:
        # 失败如实报告；不写任何带 verdict 的记录（C8.11）。
        print(f"sol-error: {exc.code}: {exc.detail}", file=sys.stderr)
        attempts = getattr(exc, "attempts", None)
        if attempts:
            print("attempts: " + json.dumps(attempts, ensure_ascii=False),
                  file=sys.stderr)
        return exc.exit_code
    except CI.CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
