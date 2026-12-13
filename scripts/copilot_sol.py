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
import hashlib
import json
import os
import sys

import candidate_identity as CI
import sol_call as SC

__version__ = "11.11.1"

DEFAULT_OUT = ".copilot-sol"
TIMEOUT_DEFAULT = SC.DEFAULT_TIMEOUT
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
    if path == "-":
        return sys.stdin.read()
    resolved = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(resolved):
        raise SystemExit(f"{label} 不存在：{resolved}")
    with open(resolved, "r", encoding="utf-8") as handle:
        return handle.read()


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
        raise SystemExit("--materials 为空：CONSULT/REVIEW 必须提供实际工程材料。")
    return materials


def read_json(path: str, label: str) -> dict:
    text = read_text(path, label)
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise SystemExit(f"{label} 不是合法 JSON：{exc}")
    if not isinstance(value, dict):
        raise SystemExit(f"{label} 必须是 JSON 对象")
    return value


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
            raise SystemExit(f"--criteria 不是合法 JSON：{exc}")
        if isinstance(value, dict):
            value = value.get("criteria")
        if not isinstance(value, list):
            raise SystemExit("--criteria 必须是数组或含 criteria 数组的对象")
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
                raise SystemExit("--criteria 元素必须是字符串或对象")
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
        raise SystemExit("--criteria 为空：最终裁定必须逐项对照强制完成条件")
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
    os.makedirs(target, exist_ok=True)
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
    JOURNAL_PREPARED: "已登记、尚未确认发出",
    JOURNAL_IN_FLIGHT: "已发出、尚未拿到可核对原文",
    JOURNAL_COMPLETED: "已解析并写入记录",
    JOURNAL_INVALID: "收到原文但被拒绝或不可解析（原文已保全）",
    JOURNAL_RESPONSE_LOST: "确认发出但没有拿到可核对原文",
    JOURNAL_NOT_SENT: "发送前失败，请求未发出",
    JOURNAL_INDETERMINATE: "中断且无法判定是否产生有效结果",
}
# 未收敛状态：不能自动重发同一请求，除非显式 --force --reason。
JOURNAL_UNRESOLVED = (JOURNAL_PREPARED, JOURNAL_IN_FLIGHT,
                      JOURNAL_RESPONSE_LOST, JOURNAL_INDETERMINATE)


def journal_path(out_dir: str, request_key: str) -> str:
    return os.path.join(out_dir, JOURNAL_DIRNAME,
                        f"{str(request_key or '')[:32] or 'unknown'}.json")


def read_journal(out_dir: str, request_key: str) -> dict | None:
    """读取同一请求的既有 journal；不存在或损坏时返回 None（不猜测状态）。"""
    path = journal_path(out_dir, request_key)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def archive_journal(path: str) -> str:
    """覆盖前把旧 journal 移走：中断证据不因重试被销毁。"""
    if not os.path.exists(path):
        return ""
    stem, ext = os.path.splitext(path)
    target = f"{stem}.{_stamp()}{ext}"
    try:
        os.replace(path, target)
    except OSError:
        return ""
    return target


def unresolved_call(out_dir: str, request_key: str) -> dict | None:
    """返回会阻止自动重发的既有调用；completed 但记录文件丢失同样算无法确认。"""
    prior = read_journal(out_dir, request_key)
    if not prior:
        return None
    status = str(prior.get("status") or "")
    if status in JOURNAL_UNRESOLVED:
        return prior
    if status == JOURNAL_COMPLETED:
        record_path = str(prior.get("record_path") or "")
        if record_path and not os.path.exists(record_path):
            return prior
    return None


def render_unresolved_call(prior: dict, path: str) -> str:
    """未收敛调用的说明：先核实本地证据，再决定是否显式重试。"""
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
        """原子写入：中断时宁可保留上一版完整 journal，也不留下半截 JSON。

        首次写入前把同键旧日志移走留档：`invalid` / `not_sent` 等状态允许重试，但
        旧日志里已收到的原文不能因为新一轮调用被覆盖。未收敛分支上层已显式归档，
        这里对已移走的路径是空操作。
        """
        if not self._saved:
            archive_journal(self.path)
            self._saved = True
        directory = os.path.dirname(self.path)
        os.makedirs(directory, exist_ok=True)
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(self.state, handle, ensure_ascii=False, indent=1,
                      sort_keys=True)
            handle.write("\n")
        os.replace(temporary, self.path)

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
    """失败落 journal：原文已在 → invalid；确认发出无原文 → response_lost。"""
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


def write_failure(out_dir: str, *, mode: str, exc: Exception,
                  materials: str, candidate: dict | None,
                  model: str, request_key: str = "",
                  extra: dict | None = None) -> str:
    """失败也留证据：只记录事实，不写 verdict（失败不能被当成裁定）。

    如果失败发生在**收到回复之后**（身份不符、解析失败、候选回显不符），已收到的
    原文与摘要同样落盘：失败不销毁证据。
    """
    attempts = getattr(exc, "attempts", []) or []
    # 失败记录也必须如实写出“实际打到了哪个模型、是否发生兜底”：把这两个字段写死
    # 成空 / False，会让一次兜底失败看起来像一次主模型失败。
    actual = str(getattr(exc, "model_resolved", "") or "")
    fallback_used = any(str(item.get("model") or "") != model
                        for item in attempts if isinstance(item, dict))
    record = {
        "schema": SC.SCHEMA_VERSION,
        "mode": mode,
        "ok": False,
        "requested_model": model,
        "actual_model": actual,
        "fallback_used": fallback_used,
        "fallback_allowed": bool(getattr(exc, "fallback_allowed", False)),
        "fallback_reason": str(getattr(exc, "fallback_reason", "") or ""),
        "attempts": attempts,
        "error": str(getattr(exc, "code", "") or type(exc).__name__),
        "error_class": str(getattr(exc, "error_class", "") or ""),
        "http_status": getattr(exc, "http_status", None),
        "detail": str(getattr(exc, "detail", "") or ""),
        "materials_sha256": hashlib.sha256(materials.encode("utf-8")).hexdigest(),
        "candidate_sha256": str((candidate or {}).get("candidate_sha256") or ""),
        "request_key": request_key,
        "copilot_version": __version__,
        "failed_at": _stamp(),
    }
    reply_text = getattr(exc, "reply_text", "")
    if isinstance(reply_text, str) and reply_text:
        record["reply_text"] = reply_text
        record["reply_sha256"] = str(getattr(exc, "reply_sha256", "") or "")
        record["reply_chars"] = len(reply_text)
        # 失败原文可能来自上游正文、HTTP 响应体或响应信封：来源必须写明，
        # 不能把“解析失败时保存的响应体”当成模型原文。
        record["reply_source"] = str(getattr(exc, "reply_source", "") or "")
    if getattr(exc, "response_id", ""):
        record["response_id"] = str(exc.response_id)
    # 中性身份块与成功记录同形；失败也如实写出打到哪个模型、是否兜底。
    record["model_identity"] = {
        "requested_model": model,
        "actual_model": actual,
        "fallback_used": fallback_used,
        "identity_valid": None,
        "reply_sha256": str(record.get("reply_sha256") or ""),
    }
    for key, value in (extra or {}).items():
        if value is not None:
            record.setdefault(key, value)
    stem = f"{_stamp()}-{mode.lower()}-failed-{record['materials_sha256'][:8]}"
    path = os.path.join(out_dir, stem + ".json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=1, sort_keys=True)
        handle.write("\n")
    return path


def write_record(out_dir: str, record: dict, *, name: str = "") -> tuple[str, str]:
    mode = str(record.get("mode") or "consult").lower()
    digest = str(record.get("prompt_sha256")
                 or record.get("materials_sha256") or "")[:8]
    stem = name or f"{_stamp()}-{mode}-{digest}"
    # 记录自报调用器版本：历史记录与当前制品的证据要能区分（例如三态夹具）。
    record.setdefault("copilot_version", __version__)
    json_path = os.path.join(out_dir, stem + ".json")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=1, sort_keys=True)
        handle.write("\n")
    md_path = os.path.join(out_dir, stem + ".md")
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write(render_markdown(record))
    return json_path, md_path


def _bullets(items: list[str], empty: str = "（无）") -> list[str]:
    return [f"- {item}" for item in items] if items else [empty]


def _invalid_reasons(record: dict) -> list[str]:
    """无效裁定的可见原因（只用于人读报告标题与结论行，不改变记录字段）。"""
    reasons: list[str] = []
    if record.get("fallback_used"):
        reasons.append("兜底结果")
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
        return [f"- 推理强度：{effort}（仅请求参数已验证：出站请求显式携带 high 并绑定"
                " request_sha256；上游未回显 effort/mode，未做上游验证）"]
    # 历史记录（11.6.0 之前）没有证据分层字段：照原样展示回显，不追加新主张。
    return [f"- 推理强度：{effort}（回显 {record.get('reasoning_resolved')}）"]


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
        title = "# CONSULT（建议，不是审批）"
        if record.get("fallback_used"):
            title += " — 兜底结果（不是主模型结论）"
    identity_lines = [
        f"- 结束时间：{record.get('completed_at') or ''}",
        "## MODEL_IDENTITY",
        f"- 请求模型：{record.get('requested_model') or ''}",
        f"- 实际模型：{record.get('actual_model') or ''}",
        f"- fallback：{record.get('fallback_used')}",
    ]
    if "identity_valid" in record:
        identity_lines.append(f"- 身份有效：{record.get('identity_valid')}")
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
        lines += ["## 完成条件", ""]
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
                lines.append(f"- [{item.get('severity')}] {item.get('id')} "
                             f"({item.get('kind') or 'defect'}) "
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
        if record.get("ruling_valid"):
            lines += ["", f"> {AUTHORIZATION_BOUNDARY}", ""]
        else:
            lines += ["", "> 本记录无有效裁定：上方的原始回复与原始摘要不作为结论，"
                          "Copilot PASS 提示不适用，且不产生任何操作授权；任何操作仍须由"
                          "用户单独授权。", ""]
    else:
        if "assessment" in record:
            # V5.4 CONSULT_RESPONSE 形态（11.5.0 起）。
            lines += ["", f"**独立判断**：{record.get('assessment') or ''}", "",
                      f"**根因**：{record.get('root_cause') or ''}", "",
                      f"**推荐方案**：{record.get('recommendation') or ''}", ""]
            if record.get("quality_hints"):
                lines.append(
                    f"- 质量提示：{'、'.join(record['quality_hints'])}（诊断提示，"
                    "不阻塞消费；消费方须核对 `evidence_gaps` 是否列全缺失证据）")
            lines += ["## 建议的下一步（next_actions）", ""]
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
                    lines += ["", f"## {label}", ""]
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
            lines += ["", "> 结论是认知输入，不是工程决策；由 ZCode 核实并决定是否采纳。"
                          "技术取舍由 ZCode 自主决定，确需用户授权的事项须单独取得授权。", ""]
            lines += ["", "## 原始回复", "", "```text", record.get("reply_text") or "",
                      "```", ""]
            return "\n".join(lines)
        lines += ["", f"**判断**：{record.get('judgment') or ''}", "",
                  f"**问题本质**：{record.get('essence') or ''}", "",
                  f"**根因**：{record.get('root_cause') or ''}", "",
                  f"**根因依据**：{record.get('root_cause_evidence') or ''}", "",
                  f"**当前做法的问题**：{record.get('approach_problems') or ''}", "",
                  f"**推荐方向**：{record.get('strategy') or ''}", ""]
        priority = [str(item) for item in record.get("priority") or [] if item]
        if priority:
            lines += ["**优先级**", ""]
            lines += _bullets(priority)
            lines.append("")
        lines += ["## 建议的下一步", ""]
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
                lines += ["", f"## {label}", ""]
                lines += _bullets(items)
        lines += ["", "> 结论是认知输入，不是工程决策；由 ZCode 核实并决定是否采纳。"
                      "技术取舍由 ZCode 自主决定，确需用户授权的事项须单独取得授权。", ""]
    lines += ["", "## 原始回复", "", "```text", record.get("reply_text") or "",
              "```", ""]
    return "\n".join(lines)


def find_reusable(out_dir: str, *, mode: str, materials_sha: str,
                  candidate_sha: str, model: str, request_key: str,
                  images_sha: str = "") -> dict | None:
    """复用判定按**完整请求指纹**（材料/候选/模型/图片/背景/问题/条件）比对。

    只比材料与候选不够：同一份材料换一个问题、换一组条件或换一段背景，就是另一个
    请求，必须重新付费调用。
    """
    for name in sorted(os.listdir(out_dir), reverse=True):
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
        if record.get("fallback_used"):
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
    for name in sorted(os.listdir(out_dir), reverse=True):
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
        if record.get("fallback_used") or not record.get("ruling_valid"):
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
    print(f"mode={mode} MODEL_IDENTITY requested={record.get('requested_model')} "
          f"actual={record.get('actual_model')} "
          f"fallback={record.get('fallback_used')} "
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
        findings = record.get("findings") or []
        if findings:
            print("findings: " + ", ".join(
                f"{item.get('id')}/{item.get('severity')}" for item in findings))
        if record.get("next_actions"):
            print("next_actions:")
            for item in record["next_actions"]:
                print(f"  - {item}")
        if valid:
            print(AUTHORIZATION_BOUNDARY)
        else:
            print("无有效裁定：原始回复与摘要不作为结论，Copilot PASS 提示不适用，"
                  "且不产生任何操作授权；任何操作仍须由用户单独授权。")
    else:
        if record.get("problem_type"):
            print(f"problem_type={record.get('problem_type')}")
        v2 = "assessment" in record
        if v2:
            print(f"assessment: {record.get('assessment') or ''}")
            if record.get("root_cause"):
                print(f"root_cause: {record['root_cause']}")
            if record.get("recommendation"):
                print(f"recommendation: {record['recommendation']}")
            if record.get("quality_hints"):
                print("quality_hints: " + ", ".join(record["quality_hints"])
                      + "（诊断提示，不阻塞消费；由 ZCode 核对缺口是否列全）")
        else:
            print(f"judgment: {record.get('judgment') or ''}")
            if record.get("essence"):
                print(f"essence: {record['essence']}")
            if record.get("root_cause"):
                print(f"root_cause: {record['root_cause']}")
        visual = record.get("visual_review") or {}
        if visual.get("required"):
            print(f"visual_review: satisfied={visual.get('satisfied')} "
                  f"images={visual.get('image_count', 0)}")
        if record.get("fallback_used"):
            print("fallback: 本次 CONSULT 由备用模型兜底，结论无效。")
        steps_key = "next_actions" if v2 else "next_steps"
        if record.get(steps_key):
            print(f"{steps_key}:")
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
    feedback_text = ""
    if getattr(args, "feedback", ""):
        feedback_text = read_text(args.feedback, "--feedback").strip()
    feedback_sha = SC.feedback_digest(prior_consult, feedback_text)
    # 视觉准入先于取图：视觉判断没有像素证据时拒绝调用，而不是让纯文字结果
    # 冒充视觉评审。显式降级必须给理由，并记录 satisfied=false。
    intent = SC.visual_intent(question, context)
    image_paths = list(args.image)
    image_notes = list(args.image_note)
    if not image_paths and (args.image_auto or intent["required"]):
        bases = [str((candidate or {}).get("workspace") or ""), os.getcwd()]
        auto_paths, auto_skipped = SC.auto_image_paths(materials, bases)
        image_paths = auto_paths
        intent["auto_image"] = {"enabled": True,
                                "attached": len(auto_paths),
                                "skipped": auto_skipped[:10]}
    downgrade_reason = ""
    if not image_paths and intent["required"]:
        reason = str(args.reason or "").strip()
        if not (args.allow_text_visual and reason):
            print(
                "sol-error: cognition_visual_images_required: 本次咨询属于视觉判断"
                f"（信号：{'、'.join(intent['signals'])}），但没有任何图片："
                "文字材料不能代替像素证据。用 --image 指定关键截图，或用 "
                "--image-auto 自动附加材料中已存在的图片路径；确需文字咨询时显式加 "
                "--allow-text-visual --reason \"...\"，该记录不会被记为视觉评审。",
                file=sys.stderr)
            return 2
        downgrade_reason = reason
        intent["images_required"] = False
    images = _load_images(args, image_paths, image_notes)
    visual = SC.visual_review_facts(intent, images,
                                    downgrade_reason=downgrade_reason)
    images_sha = SC.images_digest(images)
    materials_sha = hashlib.sha256(materials.encode("utf-8")).hexdigest()
    candidate_sha = str((candidate or {}).get("candidate_sha256") or "")
    problem_type = str(getattr(args, "problem_type", "") or "")
    request_key = SC.request_identity(
        mode="CONSULT", materials_sha256=materials_sha,
        candidate_sha256=candidate_sha, model=model, images_sha256=images_sha,
        context=context, question=question, criteria=None,
        problem_type=problem_type, feedback_sha256=feedback_sha)
    out_dir = _out_dir(args.out)
    prior_call = unresolved_call(out_dir, request_key)
    if prior_call is not None and not args.force:
        print(render_unresolved_call(
            prior_call, journal_path(out_dir, request_key)), file=sys.stderr)
        return 9
    if prior_call is not None:
        archive_journal(journal_path(out_dir, request_key))
    if not args.force:
        hit = find_reusable(out_dir, mode="CONSULT", materials_sha=materials_sha,
                            candidate_sha=candidate_sha, model=model,
                            request_key=request_key, images_sha=images_sha)
        if hit:
            print(f"reuse: 相同请求已有 CONSULT 记录，未重复调用 -> {hit['path']}")
            if args.json:
                print(json.dumps(hit["record"], ensure_ascii=False, indent=1))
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
            problem_type=problem_type, feedback_sha256=feedback_sha),
        problem_type=problem_type)
    journal.save()
    try:
        record = SC.run_consult(
            materials, question=question, candidate=candidate,
            context=context, model=model,
            timeout=args.timeout, images=images, problem_type=problem_type,
            prior_consult=prior_consult, feedback=feedback_text,
            journal_hook=journal.hook)
    except SC.CognitionError as exc:
        path = write_failure(out_dir, mode="CONSULT", exc=exc,
                             materials=materials, candidate=candidate,
                             model=model, request_key=request_key,
                             extra={"visual_review": visual})
        journal.finish(journal_failure_status(journal, exc),
                       record_path=path,
                       error=str(getattr(exc, "code", "") or ""))
        print(f"failure-record: {path}", file=sys.stderr)
        raise
    except BaseException:
        mark_interrupted(journal)
        raise
    record["visual_review"] = visual
    if prior_consult is not None or feedback_text:
        # 记录只留引用与摘要，不复制父记录或反馈原文；原文已随本次请求发送。
        record.setdefault("feedback", {}).update({
            "prior_record": str(getattr(args, "prior_consult", "") or ""),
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
    paths = write_record(out_dir, record, name=args.name)
    journal.finish(
        JOURNAL_COMPLETED, record_path=paths[0],
        extra={"request_sha256": journal.state.get("request_sha256", ""),
               "actual_model": record.get("actual_model"),
               "fallback_used": record.get("fallback_used")})
    if args.json:
        print(json.dumps(record, ensure_ascii=False, indent=1))
    else:
        print_summary(record, paths)
    if not record.get("identity_valid"):
        # 身份不成立（兜底、回显不符等）就不是指定主模型的结论：CONSULT 也必须
        # 按无效结果返回非零，不能因为“CONSULT 没有裁定”就让无效输出以 0 退出。
        print("身份无效（identity_valid=false，fallback_used="
              f"{record.get('fallback_used')}）：不是指定主模型的 CONSULT 结论，"
              "不得作为 Copilot 建议使用。", file=sys.stderr)
        return 9
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    require_force_reason(args)
    materials = read_materials(args.materials)
    if not args.candidate:
        raise SystemExit("review 必须提供 --candidate（候选身份 JSON）")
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
    images = _load_images(args)
    images_sha = SC.images_digest(images)
    context = "\n\n".join(args.context)
    materials_sha = hashlib.sha256(materials.encode("utf-8")).hexdigest()
    candidate_sha = str(candidate.get("candidate_sha256") or "")
    request_key = SC.request_identity(
        mode="REVIEW", materials_sha256=materials_sha,
        candidate_sha256=candidate_sha, model=model, images_sha256=images_sha,
        context=context, question="", criteria=criteria)
    out_dir = _out_dir(args.out)
    prior_call = unresolved_call(out_dir, request_key)
    if prior_call is not None and not args.force:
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
    journal = CallJournal(
        out_dir, request_key=request_key, mode="REVIEW",
        materials_sha256=materials_sha, candidate_sha256=candidate_sha,
        requested_model=model,
        request_inputs=SC.request_input_facts(
            mode="REVIEW", materials_sha256=materials_sha,
            candidate_sha256=candidate_sha, model=model,
            images_sha256=images_sha, context=context, question="",
            criteria=criteria))
    journal.save()
    try:
        record = SC.run_review(
            materials, candidate=candidate, criteria=criteria,
            context=context, model=model,
            timeout=args.timeout, images=images,
            journal_hook=journal.hook)
    except SC.CognitionError as exc:
        path = write_failure(out_dir, mode="REVIEW", exc=exc,
                             materials=materials, candidate=candidate,
                             model=model, request_key=request_key)
        journal.finish(journal_failure_status(journal, exc),
                       record_path=path,
                       error=str(getattr(exc, "code", "") or ""))
        print(f"failure-record: {path}", file=sys.stderr)
        raise
    except BaseException:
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
    if drift:
        record["candidate_drift"] = drift
        # 候选漂移同时使工具核销的 candidate_binding 条件失效：按调用后的现场重算
        # 条件状态，再记录绑定问题，保证记录与 verify 重放同一口径。
        SC.apply_criteria_ownership(
            record, criteria, identity_valid=record.get("identity_valid"),
            candidate_echo_ok=True, candidate_drift=True)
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
    paths = write_record(out_dir, record, name=args.name)
    journal.finish(
        JOURNAL_COMPLETED, record_path=paths[0],
        extra={"request_sha256": journal.state.get("request_sha256", ""),
               "actual_model": record.get("actual_model"),
               "fallback_used": record.get("fallback_used"),
               "ruling_valid": record.get("ruling_valid")})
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
        reasons = ", ".join(record.get("binding_problems") or []) or (
            "请求模型与实际模型不一致或发生了 fallback")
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
    try:
        images = _load_images(args)
    except SystemExit as exc:
        problems.append(f"images: 无法读取图片材料（{exc.code}）")
    images_sha = SC.images_digest(images)
    facts["images_sha256"] = images_sha
    materials_sha = (hashlib.sha256(materials.encode("utf-8")).hexdigest()
                     if materials else "")
    context = "\n\n".join(args.context)
    candidate_sha = str((candidate or {}).get("candidate_sha256") or "")
    facts["materials_sha256"] = materials_sha
    facts["materials_chars"] = len(materials)
    facts["model"] = model
    if model and materials:
        facts["request_inputs"] = SC.request_input_facts(
            mode="REVIEW", materials_sha256=materials_sha,
            candidate_sha256=candidate_sha, model=model,
            images_sha256=images_sha,
            context=context, question="", criteria=criteria)
        facts["request_key"] = SC.request_key_from_inputs(
            facts["request_inputs"])
    facts["evidence_presence"] = {
        key: (key in materials) for key in EVIDENCE_MARKERS}
    facts["evidence_missing"] = [
        f"{key}（{label}）" for key, label in EVIDENCE_MARKERS.items()
        if key not in materials]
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
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        if not args.json:
            print(target)
    if args.json or not args.out:
        print(text)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    record = read_json(args.record, "--record")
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
    print(json.dumps({"record": args.record,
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
        "fallback_model": SC.FALLBACK_MODEL,
        "fallback_enabled": SC.fallback_enabled(),
        "legacy_primary_model": SC.LEGACY_PRIMARY_MODEL,
        "primary_model_history": [
            {"since": "11.8.0", "model": SC.DEFAULT_MODEL}],
        "reasoning": {"effort": SC.REASONING_EFFORT,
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
        help="问题类型（默认 auto 按问题文本分类）：决定必填输出字段")
    consult.add_argument(
        "--prior-consult", default="",
        help="父 CONSULT 记录 JSON：把上一轮有效判断关联进本次请求（可选）")
    consult.add_argument(
        "--feedback", default="",
        help="ZCode 执行反馈文件：真实执行结果/变化点/新证据（可选，CONSULT）")
    consult.set_defaults(func=cmd_consult)

    review = sub.add_parser("review", help="对最终候选发起一次 FINAL REVIEW")
    _common_call_args(review)
    review.add_argument("--criteria", default="",
                        help="强制完成条件：`original`（历史合同 C1–C10）、"
                             "`v113`（V11.3.0 版本化合同）或条件文件"
                             "（JSON 或逐行 `A1: 文本`；保留编号须逐字一致）")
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
    verify.add_argument("--record", required=True)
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
