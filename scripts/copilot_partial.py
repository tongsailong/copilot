#!/usr/bin/env python3
"""Copilot CLI copilot_partial module (V13.0.0 split)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import unicodedata
try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None
from datetime import datetime, timedelta, timezone
import sol_call as SC
from copilot_cli_common import (BindingStateError, CliUsageError, _stamp, read_json)
from copilot_journal import (JOURNAL_COMPLETED, JOURNAL_INVALID, JOURNAL_NOT_SENT, JOURNAL_PREPARED, _journal_at, journal_path)

PARTIAL_EVENT_SCHEMA = "copilot-partial-event/v1"


PARTIAL_EVENT_REQUIRED = ("task_id", "event_time", "trigger_source",
                          "finding_id", "evidence", "status_transition")


PARTIAL_EVENT_OPTIONAL = ("consult_attempted", "session_id",
                          "source_message_id", "source_message",
                          "partial_kind", "corrections")


PARTIAL_EVENT_KINDS = ("engineering", "evidence_gap")


PARTIAL_EVENT_TRIGGERS = ("zcode", "review", "test", "consult", "user", "other")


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
        if not SC.decide_record_use(record, "consult_partial").get("allowed"):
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


