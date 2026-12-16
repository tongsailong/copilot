#!/usr/bin/env python3
"""Copilot CLI copilot_journal module (V13.0.0 split)."""
from __future__ import annotations

import errno
import json
import os
import stat
import tempfile
try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None
from copilot_cli_common import (CliFsError, __version__, _stamp)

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


JOURNAL_UNRESOLVED = (JOURNAL_PREPARED, JOURNAL_IN_FLIGHT,
                      JOURNAL_RESPONSE_LOST, JOURNAL_INDETERMINATE)


def journal_path(out_dir: str, request_key: str) -> str:
    return os.path.join(out_dir, JOURNAL_DIRNAME,
                        f"{str(request_key or '')[:32] or 'unknown'}.json")


def _default_fsync_dir(path: str, *, strict: bool = False) -> bool:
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


def _fsync_dir(path: str, *, strict: bool = False) -> bool:
    """Directory fsync entry; resolves CLI override for test/monkeypatch compatibility."""
    import sys as _sys
    cli = _sys.modules.get("copilot_sol")
    override = getattr(cli, "_fsync_dir", None) if cli is not None else None
    target = override if callable(override) and override is not _fsync_dir else _default_fsync_dir
    return target(path, strict=strict)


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


