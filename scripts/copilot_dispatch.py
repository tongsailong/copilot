#!/usr/bin/env python3
"""Copilot 任务治理 CLI（ZCode Autonomous Development Edition）。

Copilot 做轻量协作治理：任务合同、工作项、证据、审计、本地 G1–G3，以及认知
生命周期调度（A 启动 / B 规划 / C 事件 / D 里程碑 / E 收口）。
`cognition-consult` / `cognition-plan` / `cognition-review` 是显式模型调用入口；其余生命周期命令
（`start` / `plan` / `record` / `criterion` / `closure` 等）和 `drive` 在默认策略 `advise`
下只物化义务并打印命令，不发起付费调用；`--cognition auto` 或任务级 `auto` 才顺带执行
**至多 1 条** recommended 调度义务（1 次请求，失败只记录、不阻断）。`lifecycle_owner=dot`
的任务由 Dot 判断与收口，本地 `close_task` 拒绝 `by != dot` 的收口。认知结论只是参考输入，工程执行与技术决策始终由 ZCode 主代理完成。

常用命令::

    copilot_dispatch.py start --state S --goal G --contract-file C.md
    copilot_dispatch.py plan --state S --plan P.json
    copilot_dispatch.py next --state S
    copilot_dispatch.py evidence --state S --add --id E1 --text "..."
    copilot_dispatch.py record --state S --id W1 --status done --result "..." --evidence E1
    copilot_dispatch.py criterion --state S --id C1 --status met --evidence E1
    copilot_dispatch.py cognition-schedule --state S
    copilot_dispatch.py cognition-consult --state S --materials M.md --question "..."
    copilot_dispatch.py cognition-plan --state S --materials M.md --question "..."
    copilot_dispatch.py cognition-review --state S --materials M.md   # 仅用户明确要求
    copilot_dispatch.py cognition-accept --state S --call-id SC... --status accepted
    copilot_dispatch.py cognition-stats --state S
    copilot_dispatch.py closure-check --state S
    copilot_dispatch.py closure --state S --close
    copilot_dispatch.py legacy-status --state old.json --audit-log old.jsonl --ledger ledger.json

历史 v1/v2 SOL 状态与审计只能通过 `legacy-status` 只读查看，v6+ 不会驱动它们；
`cognition-consult` 是 v8.4–v8.5 的只读别名，读取时归一为 CONSULT。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import governance as G  # noqa: E402
import review_policy as RP  # noqa: E402
import cognition_call as CC  # noqa: E402
import cognition_schedule as SCH  # noqa: E402
import model_inference as MI  # noqa: E402
# `agent_policy` 只服务 `agent-policy` 子命令，且不参与 `build_parser` 的默认值，
# 因此在命令内部按需导入（其余三个模块被 argparse 默认值引用，顶层导入无法省）。

__version__ = "10.3.0"


class CLIError(Exception):
    pass


def _knowledge_module():
    """知识交接是本地可选扩展：仓库不跟踪，只在用到 `--knowledge-file` 时才需要。"""
    try:
        import knowledge_handoff as module
    except ImportError:
        return None
    return module


def _read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        raise CLIError(f"无法读取 {path}：{exc}") from None


def _compose_materials(materials: str, knowledge_file: str) -> tuple[str, dict]:
    """把已校验的知识交接块追加到认知 materials；路径不能替代正文。"""
    if not knowledge_file:
        return materials, {}
    module = _knowledge_module()
    if module is None:
        raise CLIError("[KNOWLEDGE_EXTENSION_MISSING] 知识交接扩展未安装（"
                       "缺少 scripts/knowledge_handoff.py）；去掉 --knowledge-file，"
                       "或恢复该文件后重试。")
    try:
        block = module.render_file(knowledge_file, target="sol")
    except module.HandoffError as exc:
        raise CLIError(f"[{exc.code}] {exc.message}") from None
    if any(line.strip() == "<!-- copilot-knowledge-handoff -->"
           for line in materials.splitlines()):
        raise CLIError("[KNOWLEDGE_BLOCK_DUPLICATE] materials 已包含知识交接块，"
                       "不要再传 --knowledge-file。")
    composed = materials.rstrip() + "\n\n" + block
    return composed, {
        "knowledge_file": os.path.abspath(knowledge_file),
        "knowledge_block_sha256": module.block_sha256(block),
        "knowledge_entries": sum(1 for line in block.splitlines()
                                 if line.startswith("### ")),
    }


SITE_MARKER = "<!-- copilot-site-digest -->"


def _compose_site(materials: str, state: dict, *, recall: bool = True,
                  keywords: str = "", max_chars: int | None = None,
                  exclude: list[str] | None = None) -> tuple[str, dict]:
    """把手写的材料补齐确定性现场事实：现场是判断依据，不是可选项。

    主代理整理材料时很容易只写“我做了什么”，而遗漏“现场现在是什么样”。这里用
    与自动材料同一个 `context_engine.site_digest` 采集（只读、有界、脱敏、零模型
    调用），追加到材料末尾并留下标记，重复使用 `--site` 不会重复追加。采集失败
    只追加一行“未采集”，不阻断调用。
    """
    meta = {"site_applied": False, "site_status": "", "site_digest": "",
            "site_chars": 0}
    if SITE_MARKER in materials:
        meta["site_status"] = "already-present"
        return materials, meta
    workspace = str(state.get("workspace") or "")
    try:
        import context_engine as CE
        result = CE.site_digest(
            workspace, state=state, keywords=keywords, include_recall=recall,
            exclude=exclude,
            **({"max_chars": max_chars} if max_chars else {}))
        text = str(result.get("text") or "").rstrip()
        status = str(result.get("status") or "")
        digest = str(result.get("digest") or "")
    except Exception as exc:  # noqa: BLE001 - 现场采集是增益，不是调用准入
        text = ("## 工程现场事实（采集失败）\n\n"
                f"- 采集异常：{type(exc).__name__}；不得据此假定现场状态。")
        status, digest = "unavailable", ""
    block = f"\n\n{SITE_MARKER}\n{text}\n"
    meta.update({"site_applied": True, "site_status": status,
                 "site_digest": digest, "site_chars": len(block)})
    return materials.rstrip() + block, meta


def _compose_image_block(materials: str, images: list[dict]) -> str:
    """把图片清单追加到材料：与请求中的 input_image 顺序一一对应。

    只写文件名、尺寸、sha256 与调用方给出的说明，不写本地路径或 base64。
    清单进入提示词后，材料摘要自然包含图片指纹：换图不会被当成“同一材料”复用。
    """
    if not images:
        return materials
    lines = [
        "",
        "## 图像材料（与请求中的 input_image 顺序一一对应）",
        "只依据这些真实像素判断；不要从文件名、文字或代码推断画面。"
        "看不清或被裁切的细节写“无法判断”，不要补全。",
    ]
    for index, item in enumerate(images, start=1):
        width, height = item.get("width"), item.get("height")
        dims = f"{width}x{height}" if width and height else "未知尺寸"
        label = item.get("label") or "未标注"
        lines.append(
            f"图{index}：{item.get('name') or ''}；{dims}；"
            f"sha256={item.get('sha256') or ''}；说明={label}")
    return materials.rstrip() + "\n" + "\n".join(lines) + "\n"


# 视觉认知准入：只有“视觉对象 + 判断动作”同时出现才要求真实图片。
# 只看问题与任务目标，不扫材料全文——材料里的历史截图路径与文档标题常含
# 视觉词，扫描会把普通文字咨询误判成视觉评审。
_VISUAL_NOUNS = ("ui", "ux", "icon", "screenshot", "layout", "render",
                 "css", "color", "contrast", "figma", "mockup", "prototype",
                 "visual", "界面", "图标", "截图", "布局", "渲染", "视觉",
                 "配色", "字体", "间距", "对比度", "原型", "样式", "像素",
                 "组件", "页面", "动效", "设计稿", "视觉资产")
_VISUAL_ACTIONS = ("评审", "评估", "检查", "判断", "质量", "效果", "优化",
                   "对比", "差异", "是否", "问题", "验收", "打分", "review",
                   "evaluate", "assess", "compare", "critique", "audit")
_VISUAL_TASK_KINDS = ("product-design",)
_IMAGE_PATH_RE = re.compile(
    r"[^\s\"'<>()\[\]{}，。；：、,;]+?\.(?:png|jpe?g|webp)", re.IGNORECASE)


def _visual_token_hit(blob: str, token: str) -> bool:
    if token.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])",
                         blob) is not None
    return token in blob


def _visual_intent(state: dict, question: str) -> dict:
    """判定本次认知是否属于视觉判断（true → 必须有真实图片）。"""
    blob = " ".join([str(state.get("goal") or ""), question or ""]).lower()
    nouns = [token for token in _VISUAL_NOUNS
             if _visual_token_hit(blob, token)]
    actions = [token for token in _VISUAL_ACTIONS
               if _visual_token_hit(blob, token)]
    kind = str(state.get("task_kind") or "")
    required = kind in _VISUAL_TASK_KINDS or bool(nouns and actions)
    signals = ([f"task_kind:{kind}"] if kind in _VISUAL_TASK_KINDS else [])
    signals += [f"noun:{token}" for token in nouns]
    signals += [f"action:{token}" for token in actions]
    return {"schema": "copilot-visual-review/v1", "required": required,
            "images_required": required, "signals": signals,
            "satisfied": False}


def _auto_image_paths(materials: str, state: dict, task_dir: str,
                      *, limit: int = 6) -> tuple[list[str], list[str]]:
    """从材料解析已存在的图片路径（出现顺序，最多 limit 张）。

    只接受真实存在的 PNG/JPEG/WebP；相对路径依次按工作区、任务目录、当前
    目录解析，去重后返回。未命中的写法记入 skipped 供调用记录说明。
    """
    bases = [str(state.get("workspace") or ""), task_dir, os.getcwd()]
    seen: set[str] = set()
    found: list[str] = []
    skipped: list[str] = []
    for match in _IMAGE_PATH_RE.finditer(materials or ""):
        # Markdown 包裹符（反引号、引号、括号）不属于路径本身。
        raw = match.group(0).strip().strip("`\"'<>()[]{}*")
        if not raw:
            continue
        candidates = ([raw] if os.path.isabs(raw) else
                      [os.path.join(base, raw) for base in bases if base])
        resolved = ""
        for candidate in candidates:
            if os.path.isfile(candidate):
                resolved = os.path.realpath(candidate)
                break
        if not resolved:
            skipped.append(raw)
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if len(found) >= limit:
            skipped.append(raw)
            continue
        found.append(resolved)
    return found, skipped


def _load_json_doc(text: str, name: str):
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 2 and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise CLIError(f"{name} 不是合法 JSON：{exc}") from None


def _load_test_policy(args):
    """合同测试策略：--test-policy JSON 或 --test-policy-file；两者都空则不设置。"""
    inline = str(getattr(args, "test_policy", "") or "").strip()
    path = str(getattr(args, "test_policy_file", "") or "").strip()
    if inline and path:
        raise CLIError("--test-policy 与 --test-policy-file 只能给一个。")
    if not inline and not path:
        return None
    text = _read_text(path) if path else inline
    value = _load_json_doc(text, "测试策略")
    if not isinstance(value, dict):
        raise CLIError("测试策略必须是 JSON 对象。")
    return value


def _load_criteria(path: str):
    text = _read_text(path)
    try:
        return json.loads(text)
    except ValueError:
        items = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            line = line.lstrip("-*+ ").strip()
            if line:
                items.append(line)
        return items


def _evidence_ids(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def _merge_ids(existing: list[str], added: list[str]) -> list[str]:
    out = list(existing)
    for item in added:
        if item not in out:
            out.append(item)
    return out


def _inline_sources(args) -> list[str]:
    """`--file/--text/--capture-cmd` 里实际给出的来源（按 evidence 子命令同义）。"""
    sources = []
    if getattr(args, "file", ""):
        sources.append("file")
    if getattr(args, "text", None) is not None:
        sources.append("text")
    if getattr(args, "capture_cmd", ""):
        sources.append("capture_cmd")
    return sources


# 证据采集的单条命令超时。bridge_evidence 自己的默认值是 120s，这对全量回归偏紧：
# 1352 项用例在正常机器上约 105-115s，负载一高就被判超时，采集变成空证据，而
# 合同要求的测试"跑过但没有结果"，收口时表现为莫名其妙的失败。这里把上限放宽
# 到 600s，并允许用 `COPILOT_EVIDENCE_TIMEOUT` 覆盖；超时仍然显式报错、不静默
# 通过（bridge 会把超时命令列进"未纳入证据"）。
CAPTURE_TIMEOUT_DEFAULT = 600.0
CAPTURE_TIMEOUT_ENV = "COPILOT_EVIDENCE_TIMEOUT"


def capture_timeout() -> float:
    """证据采集超时（秒）：默认 600，环境变量可覆盖；非法值回落默认。"""
    raw = os.environ.get(CAPTURE_TIMEOUT_ENV, "").strip()
    if not raw:
        return CAPTURE_TIMEOUT_DEFAULT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return CAPTURE_TIMEOUT_DEFAULT
    return value if value > 0 else CAPTURE_TIMEOUT_DEFAULT


def _capture_evidence(state: dict, path: str, eid: str, command: str,
                      note: str = "") -> dict:
    """经 bridge_evidence 采集命令输出并登记为证据；返回 evidence entry。"""
    capture_dir = os.path.join(os.path.dirname(os.path.abspath(path)), "evidence")
    os.makedirs(capture_dir, exist_ok=True)
    out_path = os.path.join(capture_dir, f"{eid}.md")
    cmd = [sys.executable, "-B", os.path.join(HERE, "bridge_evidence.py"),
           "--cmd", command, "--out", out_path,
           "--cwd", os.getcwd(), "--goal", f"任务 {state.get('task_id')} 证据 {eid}",
           "--timeout", str(capture_timeout())]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise CLIError(f"证据采集失败（exit {proc.returncode}）："
                       f"{(proc.stderr or proc.stdout).strip()[:1000]}")
    return G.register_evidence(state, eid, kind="capture", file_path=out_path,
                               note=note, capture_cmd=command,
                               task_dir=os.path.dirname(os.path.abspath(path)))


def _apply_inline_evidence(state: dict, path: str, args, *, target) -> list[dict]:
    """把 `--file/--text/--capture-cmd` 写进内存状态，返回证据记录；不落盘、不打印。

    每核销一条完成条件原本要两次 CLI（`evidence --add` + `criterion --evidence`），这是
    最密集的治理成本。合并成一次调用时，证据与回填必须在**同一次保存**里生效：先校验
    目标（工作项/条件）确实存在，再登记证据；回填本身仍由治理层失败关闭，命令失败时
    状态不会留下一条与该命令绑定的证据记录。
    """
    sources = _inline_sources(args)
    if not sources:
        return []
    if len(sources) > 1:
        raise CLIError("内联证据 --file/--text/--capture-cmd 只能选一个。")
    if target is not None:
        target(state)
    eid = (getattr(args, "evidence_id", "") or "").strip() or G.next_evidence_id(state)
    note = getattr(args, "note", "") or ""
    kind = (getattr(args, "kind", "") or "").strip()
    if sources[0] == "capture_cmd":
        if any(str(e.get("id") or "") == eid for e in state.get("evidence") or []):
            # 与 `evidence --add --capture-cmd` 同一约束：重采会覆盖已登记文件。
            raise CLIError(f"证据 {eid} 已登记或已归档；--capture-cmd 会覆盖证据文件。"
                           "请用 --evidence-id 指定新的 id。")
        entry = _capture_evidence(state, path, eid, args.capture_cmd, note)
    elif sources[0] == "file":
        entry = G.register_evidence(state, eid, kind=kind or "file",
                                    file_path=args.file, note=note,
                                    task_dir=os.path.dirname(os.path.abspath(path)))
    else:
        entry = G.register_evidence(state, eid, kind=kind or "text",
                                    text=args.text, note=note)
    return [entry]


def _print_inline_entries(entries: list[dict]) -> None:
    for entry in entries:
        print(f"{entry['id']} 已登记（内联）：{entry['kind']} size={entry['size']} "
              f"sha256={entry['sha256'][:16]}…")


def _state_path(args) -> str:
    value = getattr(args, "state", "") or os.environ.get("COPILOT_STATE", "")
    value = str(value).strip()
    if not value:
        raise CLIError("缺少 --state（或用 COPILOT_STATE 指定任务状态文件）。")
    return value


def _print(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


EXIT_CONTINUE = 10

# 只读命令不写任何文件（含 session.json 会话绑定）：它们的契约是“只看不改”。
READ_ONLY_COMMANDS = frozenset({
    "closure-check", "review-metrics", "review-admission", "agent-policy",
    "handoff", "legacy-status", "next", "status", "quality",
    "cognition-stats", "cognition-audit", "cognition-advice",
})


def _is_read_only(args) -> bool:
    """按实际动作判定只读：查看旧任务不能被当成本会话“负责”这个任务。

    `evidence --list/--next-id` 与 `contract --show` 是纯读取；`--add/--drop/--amend`
    才写状态。按命令名一刀切会让查看动作留下会话绑定，进而触发 Stop 误拦。
    """
    command = str(getattr(args, "command", "") or "")
    if command in READ_ONLY_COMMANDS:
        return True
    if command == "authorize-cognition":
        # 只查看授权台账是纯读取；`--mode/--revoke` 才是可审计的写入。
        return not (str(getattr(args, "mode", "") or "").strip()
                    or str(getattr(args, "revoke", "") or "").strip())
    if command == "evidence":
        return not (getattr(args, "add", None) or getattr(args, "drop", None))
    if command == "contract":
        return not getattr(args, "amend", None)
    if command == "cognition-schedule":
        # 只读查看调度；--execute 会发起一次真实调用，属于写动作。
        return not getattr(args, "execute", False)
    if command == "cognition-policy":
        # 只查看任务级策略是纯读取；`--policy` 才是持久化写入。
        return not str(getattr(args, "policy", "") or "").strip()
    if command == "lifecycle-owner":
        # 只查看生命周期归属是纯读取；`--owner` 才是可审计的状态变更。
        return not str(getattr(args, "owner", "") or "").strip()
    if command == "advice-tracking":
        # 只查看是纯读取；`--enable` 才是可审计的状态变更。
        return not getattr(args, "enable", False)
    return False


# ── 认知生命周期调度（v9.6）───────────────────────────────────────────────
# 调度不是新的调用通道：义务只是「应调用」的持久化事实，执行仍然走
# `_run_cognition_channel`（同一 cognition_call 通道、同一 cognition_calls 台账、同一把锁）。
# 三条硬边界：
#   1. 每条命令最多执行 1 个义务、最多 1 次请求（有界）；
#   2. 只自动执行 recommended 级；optional 级只提示；
#   3. 读命令永不执行；认知失败只记录，不改变命令退出码。
# 三种模式的明确语义（模型无关）：
# 认知策略的常量定义在 `cognition_schedule`（调度层是唯一权威），这里只做别名，
# 避免“命令层一套、调度层一套”导致作用域语义漂移。
POLICIES = SCH.POLICIES
POLICY_ALIASES = SCH.POLICY_ALIASES
DEFAULT_POLICY = SCH.DEFAULT_POLICY
# 纯登记/报告/查询命令的默认：只物化义务并给建议，绝不隐式发起付费调用。
# v9.29 起生命周期命令（start / drive / plan / closure / cognition-schedule --execute）
# 也默认 advise：只物化并打印命令，任务级或命令行 auto 才自动执行。
REGISTRATION_POLICY = SCH.REGISTRATION_POLICY
# 可以在本命令内真正消费一条义务的命令：它们都改变任务的生命周期事实（计划登记、
# 工作项回填、条件核销、重试、解除阻塞、重开、收口、驱动）。纯记录命令
# （judgment / evidence / report / accept / decide / finding / contract 等）不属于
# 调度点：写日志不应顺带产生费用，只有命令行显式 `--cognition auto` 才执行。
DISPATCH_COMMANDS = frozenset({
    "start", "plan", "record", "rerun", "criterion", "unblock", "reopen",
    "closure", "cognition-schedule", "drive",
})

# 策略来源：显式命令参数 / 环境变量 / 任务级策略 / 命令默认。
POLICY_SCOPE_COMMAND = "command"
POLICY_SCOPE_ENV = "environment"
POLICY_SCOPE_TASK = "task"
POLICY_SCOPE_DEFAULT = "default"


def _task_policy(state: dict | None) -> str:
    """任务级调度策略；没有记录时返回空串（由命令自身默认值决定）。

    读取顺序由调度层统一维护（`state.cognition_policy` → 周期快照兼容 →
    空串）：命令级 `--cognition` 覆盖**永远不**参与这里，因此一次 `criterion
    --cognition off` 不会改变整条任务的后续窗口。
    """
    return SCH.task_policy_value(state)


def _policy_resolution(args, state: dict | None = None) -> dict:
    """解析本次命令的有效策略及其作用域（唯一求值入口）。

    - `value`：本次命令实际使用的策略（决定是否执行义务）；
    - `scope`：`command`（`--cognition` 显式）/ `environment`
      （`COPILOT_COGNITION`）/ `task`（任务级策略）/ `default`（命令默认）；
    - `task_value`：任务级策略（写快照与义务 `policy_at_open` 的口径）；
    - `override`：本次是否有“非任务级”的覆盖（用于审计环，不写任务级）。

    这样“单次覆盖”与“任务策略”是两个独立事实：前者只决定本次调用行为，后者
    决定后续生命周期默认行为。
    """
    raw = str(getattr(args, "cognition", "") or "")
    default = str(getattr(args, "cognition_default", "") or DEFAULT_POLICY)
    task_value = _task_policy(state)
    if raw.strip():
        value, scope = SCH.normalize_policy(raw), POLICY_SCOPE_COMMAND
        source_text = raw
    else:
        env = str(os.environ.get("COPILOT_COGNITION") or "")
        if env.strip():
            value, scope = SCH.normalize_policy(env), POLICY_SCOPE_ENV
            source_text = env
        elif task_value:
            value, scope = task_value, POLICY_SCOPE_TASK
            source_text = task_value
        else:
            value, scope = SCH.normalize_policy(default), POLICY_SCOPE_DEFAULT
            source_text = default
    if value not in POLICIES:
        print(f"提示：未知认知调用策略 {source_text!r}；按 "
              f"{default} 处理。", file=sys.stderr)
        value = SCH.normalize_policy(default) or DEFAULT_POLICY
        scope = POLICY_SCOPE_DEFAULT
    return {
        "value": value,
        "scope": scope,
        "task_value": task_value,
        "override": value if scope in (POLICY_SCOPE_COMMAND, POLICY_SCOPE_ENV)
        and value != task_value else "",
        "source": scope,
    }


def _cognition_policy(args, state: dict | None = None) -> str:
    """本次命令的有效策略（命令级覆盖 > 环境变量 > 任务策略 > 命令默认）。

    只返回**本次调用**应使用的值：它不会被写回任务级策略，也不会影响后续命令。
    需要任务级策略时用 `_task_policy(state)` / `SCH.task_policy_value(state)`。
    """
    return str(_policy_resolution(args, state)["value"])


def _auto_dispatch(args) -> bool:
    """本命令是否可以自动消费一条义务（仍需有效策略为 auto）。

    两条明确边界：
    - 命令行显式给了 `--cognition`：尊重调用方（显式 auto 在任何命令上都执行）。
    - 否则只有生命周期命令是调度点；纯记录命令只物化义务、给可执行命令，绝不
      因为环境变量或任务默认而在“写日志”时隐式产生费用。
    """
    if str(getattr(args, "cognition", "") or "").strip():
        return True
    return str(getattr(args, "command", "") or "") in DISPATCH_COMMANDS


def _dispatch_label(args) -> str:
    """调用来源标记：调度自动执行 / 手动指定义务 / 手动咨询。

    “有 obligation_id”不等于“自动执行”：主代理也可以手动执行某条义务。
    统计要区分两者，否则 `manual_invoked` 会被系统性低估。
    """
    if bool(getattr(args, "auto_scheduled", False)):
        return "auto-obligation"
    if str(getattr(args, "obligation_id", "") or "").strip():
        return "manual-obligation"
    return "manual"


def _auto_execution_allowed() -> bool:
    """是否允许自动执行（会真实计费）。

    `COPILOT_COGNITION_AUTO=off` 是显式离线开关；测试进程（`unittest` 已加载）默认
    只记录义务、不发起付费请求——单元测试不得因为调度而访问模型。需要验证自动
    执行的测试显式设 `COPILOT_COGNITION_AUTO=on` 并替换认知通道。
    """
    value = str(os.environ.get("COPILOT_COGNITION_AUTO") or "").strip().lower()
    if value in ("off", "0", "false", "no"):
        return False
    if value in ("on", "1", "true", "yes"):
        return True
    return "unittest" not in sys.modules


def _obligation_round_two(state: dict, obligation: dict) -> bool:
    """同一模式已有已完成记录时，再调用必须声明 --force/--trigger/--reason。"""
    mode = str(obligation.get("mode") or "CONSULT").upper()
    return any(isinstance(item, dict) and G.cognition_ref_mode(item) == mode
               and str(item.get("status") or "") == "completed"
               for item in G.iter_cognition_calls(state))


def _auto_lock_wait() -> float:
    """自动调度路径等待任务认知锁的上限（秒）。

    `COPILOT_COGNITION_LOCK_TIMEOUT` 可覆盖；非法/非正值回落到 `SCH.AUTO_LOCK_WAIT_S`。
    拿不到锁时 `_execute_obligation` 把义务保持 `due` 并退出 0（不付费、不阻断），
    而不是让工程命令无限等待另一个进程的请求。
    """
    raw = str(os.environ.get("COPILOT_COGNITION_LOCK_TIMEOUT") or "").strip()
    try:
        value = float(raw) if raw else SCH.AUTO_LOCK_WAIT_S
    except ValueError:
        value = SCH.AUTO_LOCK_WAIT_S
    return value if value > 0 else SCH.AUTO_LOCK_WAIT_S


def _obligation_argv(path: str, obligation: dict, *,
                     round_two: bool) -> list[str]:
    mode = str(obligation.get("mode") or "CONSULT").upper()
    sub = {"PLAN": "cognition-plan", "REVIEW": "cognition-review"}.get(mode, "cognition-consult")
    argv = [sub, "--state", path,
            "--obligation", str(obligation.get("obligation_id") or ""),
            "--lock-timeout", f"{_auto_lock_wait():g}"]
    if round_two:
        trigger = RP.COGNITION_EVENT_TRIGGERS.get(
            str(obligation.get("event")), "new-evidence")
        argv += ["--force", "--trigger", trigger, "--reason",
                 str(obligation.get("reason")
                     or "同一认知对象出现新的现场事实，需要重新判断")]
    return argv


def _backoff_text(status: dict) -> str:
    if not status.get("active"):
        return ""
    cls = str(status.get("error_class") or "")
    label = CC.ERROR_CLASS_LABEL.get(cls, "")
    reason = f"分类 {cls}" + (f"（{label}）" if label else "") if cls \
        else str(status.get("reason") or "")
    model = str(status.get("model") or "")
    return (f"上游退避窗口内（模型 {model or '-'}，至 {status.get('until')}，剩余 "
            f"{status.get('remaining_seconds', 0):g}s，{reason or '未知原因'}）")


def _defer_for_backoff(path: str, obligation_id: str, status: dict) -> None:
    """退避窗口内不发送请求：只给义务留一次推迟痕迹（保持待执行、不结算）。"""
    current = G.load_state(path)
    row = SCH.find_obligation(current, obligation_id=obligation_id)
    if row is not None:
        SCH.note_deferral(row, now=G.now_iso(),
                         reason="upstream-backoff: " + _backoff_text(status))
        G.save_state(path, current)


def _execute_obligation(path: str, obligation: dict, *,
                        task_policy: str = "") -> int:
    """执行一个调度义务：复用既有通道，一次请求，失败只记录不阻断。

    `task_policy` 是本次调度已经解析出的有效策略：义务的 argv 不带 `--cognition`，
    授权边界不能再从 argv 反推（那会得到任务默认值），必须沿用调用方的解析结果。
    """
    state = G.load_state(path)
    obligation_id = str(obligation.get("obligation_id") or "")
    mode = str(obligation.get("mode") or "CONSULT").upper()
    # 上游明确要求等待时（502 过载 / 凭据冷却 / 流中断）不发送注定失败的请求：
    # 义务保持 due，窗口关闭后自动恢复；不重试、不换 Provider、不改阶段。
    # 窗口按模型隔离：另一个模型的过载不会冻结本义务。
    backoff = G.cognition_backoff_status(state, model=CC.model_key())
    if backoff.get("active"):
        _defer_for_backoff(path, obligation_id, backoff)
        print(f"认知调度：{_backoff_text(backoff)}，本次不发起请求；"
              "义务保持待执行，窗口关闭后继续。", file=sys.stderr)
        return 0
    argv = _obligation_argv(path, obligation,
                            round_two=_obligation_round_two(state, obligation))
    try:
        ns = build_parser().parse_args(argv)
        # 只有这条路径是调度自动执行；手动 `--obligation` 仍记为 manual-obligation。
        ns.auto_scheduled = True
    except SystemExit:
        print(f"认知调度：义务 {obligation_id} 的参数不合法；保持待执行。",
              file=sys.stderr)
        return 0
    print(f"认知调度：执行义务 {obligation_id}"
          f"（{obligation.get('family')}/{obligation.get('event')} → "
          f"{mode} stage={obligation.get('stage')}）", file=sys.stderr)
    try:
        return _run_cognition_channel(ns, mode, task_policy=task_policy)
    except G.LockBusyError as exc:
        # 条件成立但本次没能调度：只留痕（次数与真实原因），不结算、不改状态，
        # 也不阻断工程命令；窗口关闭时这条事实会写进终态处置。
        current = G.load_state(path)
        row = SCH.find_obligation(current, obligation_id=obligation_id)
        if row is not None:
            SCH.note_deferral(row, now=G.now_iso(), reason=str(exc))
            G.save_state(path, current)
        print(f"认知调度：{exc}；本次不执行，义务保持待执行。", file=sys.stderr)
        return 0
    except CLIError as exc:
        # 前置条件不成立（材料超限、任务已收口等）：记一次尝试；连续失败后
        # 终止该义务，避免每条命令都重复打印同一条错误。
        current = G.load_state(path)
        row = G.record_cognition_obligation_error(current, obligation_id, str(exc))
        if row is not None:
            G.save_state(path, current)
        print(f"认知调度：义务 {obligation_id} 未能执行（{exc}）；"
              "工程进展不受影响。", file=sys.stderr)
        return 0


def _note_schedule_denial(path: str, state: dict, obligation: dict,
                          decision: dict) -> None:
    """调度预检拒绝：义务保持待执行，拒绝事实写授权台账（同一原因只记一次）。"""
    obligation_id = str(obligation.get("obligation_id") or "")
    source = str(decision.get("source") or "")
    reason = str(decision.get("reason") or "")
    previous = str(obligation.get("denied_source") or "")
    if previous != source:
        G.note_cognition_denial(
            state, {**decision, "mode": str(obligation.get("mode") or ""),
                    "dispatch": "auto-obligation",
                    "obligation_id": obligation_id})
    obligation["denied_at"] = G.now_iso()
    obligation["denied_source"] = source
    obligation["denied_reason"] = reason[:400]
    G.save_state(path, state)
    print(f"认知调度：义务 {obligation_id} 未授权执行（{source}）：{reason}"
          "；本次不发起请求，义务保持待执行。")


def _cognition_schedule_step(path: str, args, *, gates_passed: bool = False,
                       execute: bool | None = None, prefer_family: str = "",
                       closure_ready: dict | None = None,
                       cache: dict | None = None,
                       origin: str = "",
                       defer_save: bool = False) -> dict:
    """生命周期命令的统一调度步：物化义务 → 显示 →（auto 时）有界执行 1 个。

    `execute=None` 时按命令类型判定（`_auto_dispatch`）：生命周期命令是调度点，
    纯记录命令只给建议。显式传入布尔值只用于调用方确有独立根据的场景（如
    `cognition-schedule --execute`）。

    `closure_ready` 是 E 阶段（收口 CONSULT）的唯一准入事实，这里只算一次并原样
    交给建议层：最后一个工作项关闭不等于最终工程验证完成，因此不能由工作项耗尽
    触发收口判断。未给出时按当前状态现算（只读、可缓存）。

    `prefer_family` 用于收口：收口前的认知窗口是 E（收口综合判断），不能被更早
    的未执行窗口挤掉；更早的窗口仍按窗口事实记为漏调。
    """
    state = G.load_state(path)
    resolution = _policy_resolution(args, state)
    policy = str(resolution["value"])
    if execute is None:
        execute = _auto_dispatch(args)
    origin = origin or str(getattr(args, "command", "") or "")
    if bool((state.get("closure") or {}).get("closed")):
        return {"policy": policy, "closed": True, "executed": "", "state": state}
    readiness = closure_ready if isinstance(closure_ready, dict) \
        else G.closure_readiness(state, cache=cache)
    advice = G.cognition_advice_summary(state, gates_passed=gates_passed,
                                  closure_ready=readiness, cache=cache)
    # 只有任务级策略写快照与义务 `policy_at_open`；本次命令的覆盖只进审计环。
    # 否则一条 `evidence --cognition off` 会把整条任务的后续 A/B/C/E 静默掉。
    synced = G.sync_cognition_schedule(
        state, advice=advice, policy=str(resolution["task_value"]),
        auto_execution=_auto_execution_allowed(), origin=origin,
        task_policy=str(resolution["task_value"]),
        command_policy=str(resolution["override"]),
        command_source=str(resolution["source"]))
    schedule_changed = bool(synced["changes"])
    if schedule_changed and not defer_save:
        G.save_state(path, state)
    due = SCH.due_obligations(state)
    if prefer_family:
        preferred = [item for item in due
                     if str(item.get("family") or "") == prefer_family]
        if preferred:
            due = preferred
    optional = [item for item in SCH.obligations(state)
                if isinstance(item, dict) and item.get("window") == "open"
                and str(item.get("status") or "") == "due"
                and str(item.get("level") or "") != "recommended"]
    # `state` 是本次调度后的内存状态（需要时已落盘）：调用方继续求值/收口时
    # 直接复用，不再重新读一遍 state.json（大任务的状态可达数百 KB）。
    result = {"policy": policy, "advice": advice.get("action"),
              "schedule": synced["schedule"], "executed": "", "command": "",
              "state": state, "schedule_changed": schedule_changed,
              "closure_ready": readiness.get("ready"),
              "closure_blockers": list(readiness.get("blockers") or []),
              "optional": [str(item.get("obligation_id")) for item in optional]}
    if not due:
        if optional and policy != "off":
            print("认知调度：可选义务 " + "、".join(result["optional"])
                  + "（`cognition-schedule` 查看命令）")
        return result
    # 评审优化强制义务（`require_primary_model`）不受 `advise` 静默降级：
    # `advise` 的语义是“普通义务只打印命令、不自动付费”，但强制主模型义务是评审
    # 优化任务成立的条件本身。主代理常以 `--cognition advise`（任务级或命令级）
    # 保守避免自动付费，结果这条义务只能被手工执行、dispatch 记成 manual-obligation。
    # 因此 `advise` 下优先选中强制义务并自动执行；普通义务仍严格遵循 advise，
    # 显式 `off` 与用户取消依旧完全阻止（off 不走这里）。
    target = due[0]
    mandatory = [item for item in due if SCH.obligation_requires_primary(item)]
    if policy == "advise" and mandatory:
        target = mandatory[0]
    force_primary = (policy == "advise"
                     and SCH.obligation_requires_primary(target))
    if (policy == "auto" or force_primary) and execute and _auto_execution_allowed():
        # 真的要走认知时，调度变化必须先落盘：执行链路会重新从磁盘读 state，
        # 只在内存里改的话新的义务/窗口事实会被覆盖掉。没有执行的分支则交给
        # 调用方与 next_step 合并成一次保存（`defer_save`）。
        if schedule_changed and defer_save:
            G.save_state(path, state)
        backoff = G.cognition_backoff_status(state, model=CC.model_key())
        if backoff.get("active"):
            # 上游要求等待：不发起请求、不结算义务，只留推迟痕迹。
            _defer_for_backoff(path, str(target.get("obligation_id") or ""),
                               backoff)
            result["deferred"] = {"obligation": str(target.get("obligation_id")),
                                  "until": backoff.get("until"),
                                  "remaining_seconds": backoff.get("remaining_seconds"),
                                  "error_class": backoff.get("error_class")}
            print(f"认知调度：{_backoff_text(backoff)}，本次不执行"
                  f"{target.get('obligation_id')}；义务保持待执行。")
            return result
        # 授权预检（只读，不消费授权）：用户意图禁止或没有授权时**不发起请求**。
        # 义务不结算、不改窗口——授权补齐后同一条义务仍可执行；拒绝事实写入
        # 授权台账（同一原因只记一次），不会把“没调用”记成调用。
        target_mode = str(target.get("mode") or "CONSULT").upper()
        precheck = G.cognition_call_allowed(
            state, target_mode, dispatch="auto-obligation",
            obligation_id=str(target.get("obligation_id") or ""),
            task_policy=policy, forced=force_primary)
        if not precheck.get("allowed"):
            _note_schedule_denial(path, state, target, precheck)
            result["denied"] = {
                "obligation": str(target.get("obligation_id") or ""),
                "mode": target_mode,
                "source": str(precheck.get("source") or ""),
                "reason": str(precheck.get("reason") or ""),
            }
            return result
        result["executed"] = str(target.get("obligation_id"))
        result["exit"] = _execute_obligation(path, target, task_policy=policy)
        return result
    if policy == "off":
        # `off` 的作用域是“本次命令不发起付费调用”，不是“把窗口当作不存在”。
        # 静默返回会让主代理误以为调度已处理完毕；历史上因此出现“收口时 E 窗口
        # 从未执行、报告里也看不到”的漏调。这里只做零成本的可见性提示，并明确
        # 强制主模型义务不因 off 免除（收口时仍会失败关闭）。
        ids = "、".join(str(item.get("obligation_id")) for item in due[:6])
        print(f"认知调度：本次命令策略为 off，未执行 {len(due)} 个待执行义务"
              f"（{ids}）。")
        forced = [item for item in due if SCH.obligation_requires_primary(item)]
        if forced:
            fids = "、".join(str(item.get("obligation_id")) for item in forced[:6])
            print(f"注意：其中强制主模型义务 {len(forced)} 个（{fids}）不因 off "
                  "免除；评审优化任务收口前必须由真实主模型答复满足，"
                  "或由用户明确授权后用 cognition-skip --kind waiver 放弃。")
        result["pending"] = [str(item.get("obligation_id")) for item in due]
        return result
    command = "python3 -B " + shlex.join(
        [os.path.abspath(__file__)]
        + _obligation_argv(path, target,
                           round_two=_obligation_round_two(state, target)))
    result["command"] = command
    print(f"认知调度：义务 {target.get('obligation_id')}"
          f"（{target.get('family')}/{target.get('event')}）待执行")
    print("可直接执行：" + command)
    print("提示：不执行也可以继续工程推进；该义务会按窗口事实计入覆盖率。")
    return result


def _print_continuation(path: str, args=None) -> int:
    """回填类命令的统一续跑判定：仍有可执行工作时返回 10。

    阶段报告与工作项回填都是进度记录，不是任务终点。退出码 10 沿用 `drive`
    的口径（有待执行工作），调用方必须继续而不是收束回合。
    """
    cache: dict = {}
    step: dict = {}
    if args is not None:
        # 调度步放在续跑判定之前：先给出（或执行完）当前的认知窗口。是否真的
        # 付费由“有效策略 + 本命令是否为调度点”共同决定：生命周期命令（计划、
        # 回填、核销、重开、收口）按任务策略执行；纯记录命令只在显式
        # `--cognition auto` 时执行。同一个 cache 让调度步与求值共用同一条
        # 命令内已经算出的验收事实（证据摘要、质量结论），不重复扫描。
        # `defer_save` 把调度产生的变化留在内存里，和下面的 next_step 合并成
        # 一次落盘；真的执行了认知时调度步自己会先落盘（见分支内注释）。
        step = _cognition_schedule_step(path, args, cache=cache, defer_save=True)
    state = step.get("state") if isinstance(step.get("state"), dict) \
        else G.load_state(path)
    # 认知真的执行或被推迟时，执行链路已重新加载并写盘（含调用记录与义务
    # 处置）；内存快照过期，必须重读后再求值与收尾，否则会覆盖审计轨迹。
    reloaded = bool(step.get("executed") or step.get("deferred"))
    if reloaded:
        state = G.load_state(path)
    owner = G.effective_owner(path)
    ev = G.evaluate(state, cache=cache, owner=owner)
    cont = ev.get("continuation") or {}
    pending = _inbox_pending(path)
    inputs = [str(row.get("input_id") or "") for row in pending]
    if reloaded:
        G.persist_next_step(path, cont, phase=str(ev.get("phase") or ""),
                            pending_inputs=inputs)
    else:
        changed = G.update_next_step(state, path, cont,
                                     phase=str(ev.get("phase") or ""),
                                     pending_inputs=inputs)
        if changed or step.get("schedule_changed"):
            G.save_state(path, state)
    if pending:
        print("未处置用户输入："
              + "、".join(str(row.get("input_id") or "") for row in pending)
              + "（先 input --consume/--dismiss 处置，再判断续跑）")
    if cont.get("required"):
        print(f"续跑：必须继续（{cont.get('action')}）—— {cont.get('reason')}")
        if cont.get("executable"):
            print("可执行工作项：" + "、".join(cont["executable"]))
        if cont.get("derivable"):
            print("可派生工作项：" + "、".join(cont["derivable"]))
        if cont.get("unattributed_criteria"):
            print("未归属完成条件：" + "、".join(cont["unattributed_criteria"])
                  + "（若由已阻塞工作项承载，先 block --criterion 归属，"
                    "不要反复派生执行不了的 AUTO-C）")
        if cont.get("next_command"):
            print(f"下一步：{cont.get('next_command')}")
        print("提示：该动作未完成前不要结束回合；报告与阶段结论都不是任务终点。")
        return EXIT_CONTINUE
    if cont.get("action") == "wait":
        print(f"续跑：等待外部条件 —— {cont.get('reason')}")
        return 0
    print(f"续跑：无需继续（{cont.get('reason')}）")
    return 0


# ── 命令实现 ───────────────────────────────────────────────────────────────
def _under_tasks_dir(path: str) -> bool:
    parts = os.path.abspath(path).split(os.sep)
    return ".copilot-tasks" in parts


def _inbox_module():
    import copilot_inbox  # 同目录模块；不含网络依赖
    return copilot_inbox


def _inbox_pending(path: str) -> list[dict]:
    try:
        return _inbox_module().pending(path)
    except Exception:  # noqa: BLE001 - 收件箱缺失不阻断既有命令
        return []


def cmd_input(args) -> int:
    """用户输入收件箱：查看 / 处置本回合的用户原话。

    这是“用户批准 → 解除对应阻塞 → 恢复工作项 → 继续执行”的唯一落地入口。
    只处理显式指定的输入与 block_id；不按模糊语义自动解除授权（授权不能由
    模型推断），但会把候选阻塞与原话一起展示，避免主代理漏掉。
    """
    path = _state_path(args)
    INBOX = _inbox_module()
    state = G.load_state(path)
    show = str(getattr(args, "show", "") or "").strip()
    consume = str(getattr(args, "consume", "") or "").strip()
    dismiss = str(getattr(args, "dismiss", "") or "").strip()
    if consume and dismiss:
        raise CLIError("--consume 与 --dismiss 只能选一个。")
    if consume:
        event, done = INBOX.get(path, consume)
        if not event:
            raise CLIError(f"输入事件不存在：{consume}")
        if done:
            raise CLIError(f"输入 {consume} 已处置（{done.get('op')}），不能重复处置。")
        block_ids = [str(item) for item in getattr(args, "block_id", None) or []
                     if str(item or "").strip()]
        if not block_ids and getattr(args, "auto", False):
            matches = INBOX.candidates(state, str(event.get("text") or ""))
            unique = [row for row in matches if row.get("score", 0) > 0]
            block_ids = [row["block_id"] for row in unique]
        if not block_ids:
            matches = INBOX.candidates(state, str(event.get("text") or ""))
            print(f"输入 {consume} 尚未处置。原话：{INBOX.quote(event.get('text', ''))}")
            if not matches:
                print("当前没有未解除阻塞；若这条输入只是补充信息/与任务无关：")
                print(f"  python3 -B {__file__} input --state {path} --dismiss "
                      f"{consume} --reason \"<原因>\"")
                return 2
            print("候选阻塞（按条件词命中排序；选择真正被这条输入满足的那一条）：")
            for row in matches:
                print(f"- {row['block_id']}（{'、'.join(row['work_items']) or row['scope'] or '任务级'}）"
                      f" 需要：{row['needs'] or '未写明'}"
                      f"；命中：{'、'.join(row['matched']) or '无'}")
            for command in INBOX.suggested_commands(path, state, event, matches):
                print("  " + command)
            return 2
        reason = str(getattr(args, "reason", "") or "").strip()
        if not reason:
            raise CLIError("--consume 必须说明依据（--reason：用户原话满足了哪条 needs）。")
        quote = str(getattr(args, "quote", "") or "").strip() \
            or str(event.get("text") or "")
        by = str(getattr(args, "by", "") or "user").strip().lower()
        resolved_ids: list[str] = []
        resumed: list[str] = []
        for block_id in block_ids:
            result = G.resolve_block(path, reason, block_id=block_id, by=by,
                                     quote=quote, input_id=consume)
            resolved_ids.extend(result.get("block_ids") or [])
            resumed.extend(result.get("resumed") or [])
        decision = G.add_decision(path, str(event.get("text") or ""),
                                  source="user", allow_blocked=True,
                                  input_id=consume, block_ids=resolved_ids,
                                  quote=quote)
        INBOX.consume(path, consume, block_ids=resolved_ids, reason=reason,
                      by=by, decision_id=decision.get("decision_id") or "",
                      authorization_source="user-input-event")
        print(f"已处置输入 {consume}：解除 {len(resolved_ids)} 条阻塞"
              + (f"（{'、'.join(resolved_ids)}）" if resolved_ids else ""))
        print(f"决策已关联：{decision.get('decision_id')} · 授权原话已写入阻塞记录"
              "（authorization_source=user-input-event）")
        if resumed:
            print("已恢复工作项：" + "、".join(resumed) + "（重新进入可执行）")
        return _print_continuation(path, args)
    if dismiss:
        event, done = INBOX.get(path, dismiss)
        if not event:
            raise CLIError(f"输入事件不存在：{dismiss}")
        if done:
            print(f"输入 {dismiss} 已处置（{done.get('op')}）：{done.get('reason') or ''}")
            return 0
        reason = str(getattr(args, "reason", "") or "").strip()
        if not reason:
            raise CLIError("--dismiss 必须说明原因（--reason）。")
        INBOX.dismiss(path, dismiss, reason=reason,
                      by=str(getattr(args, "by", "") or "zcode"))
        print(f"输入 {dismiss} 已标记为不处置：{reason}")
        return 0
    pending = INBOX.pending(path)
    if not pending:
        print("没有未处置的用户输入。")
        return 0
    for row in pending:
        flag = "需处置" if row.get("actionable") else "仅记录"
        print(f"- {row.get('input_id')}（{flag}，{row.get('at')}，会话 "
              f"{row.get('session') or '-'}）：{INBOX.quote(row.get('text', ''))}")
        matches = INBOX.candidates(state, str(row.get("text") or ""))
        scored = [item for item in matches if item.get("score", 0) > 0]
        if scored:
            print("  候选阻塞：" + "、".join(
                f"{item['block_id']}（命中 {'、'.join(item['matched'])}）"
                for item in scored[:3]))
        for command in INBOX.suggested_commands(path, state, row, matches)[-1:]:
            print("  无关时：" + command)
    if show:
        event, done = INBOX.get(path, show)
        if not event:
            raise CLIError(f"输入事件不存在：{show}")
        print(f"\n{show} 原文（{event.get('chars')} 字）：\n{event.get('text')}")
        if done:
            print(f"处置：{done.get('op')} by {done.get('by')} · {done.get('reason')}")
    return 0


def cmd_start(args) -> int:
    contract = _read_text(args.contract_file) if args.contract_file else ""
    criteria = _load_criteria(args.criteria_file) if args.criteria_file else None
    intent = (_read_text(args.intent_file).strip() if args.intent_file else "") \
        or str(getattr(args, "intent", "") or "").strip()
    state_path = _state_path(args)
    workspace = args.workspace or G._git_workspace(
        os.path.dirname(os.path.abspath(state_path)))
    # 同一 task_id 只允许一个任务状态。用户批准/授权必须落到原任务；新建一个
    # 同名任务会让授权写进新状态，而原任务仍停在 BLOCKED（v9.13 之前的真实故障）。
    explicit_task_id = str(args.task_id or "").strip()
    if explicit_task_id:
        existing = G.find_task_state(workspace, explicit_task_id)
        if existing and os.path.abspath(existing) != os.path.abspath(state_path):
            raise CLIError(
                f"task_id={explicit_task_id} 已存在：{existing}\n"
                "用户批准/继续请直接驱动原任务（`drive --state <该文件>`），"
                "不要新建重复任务；确需新任务请换一个 task_id。")
    state = G.start_state(
        state_path, args.goal, contract=contract, criteria=criteria,
        risk=args.risk, execution_backend=args.backend,
        task_id=args.task_id or "", mode=args.mode or "", note=args.note or "",
        contract_source=args.contract_file or "",
        workspace=workspace,
        test_policy=_load_test_policy(args),
        task_kind=args.task_kind or "",
        triggers=args.trigger or [],
        intent=intent,
        # 评审优化标记：True 强制、False 关闭、None 按用户原始意图自动识别。
        review_opt=getattr(args, "review_opt", None),
        # 任务级认知策略：`start --cognition` 是唯一创建入口（v9.29 起省略落默认
        # `advise`：只物化并打印命令、不自动付费；`auto` 才自动调用）。
        # 这是持久化动作，与后续命令的 `--cognition` 单次覆盖语义不同。
        cognition_policy=str(args.cognition or ""),
        # 生命周期归属：`dot` 表示任务判断与推进由 Dot 负责，机制据此不再自动
        # 派生 SOL PLAN/CONSULT 义务（架构上不适用），也不把这些窗口计为漏调。
        lifecycle_owner=str(getattr(args, "lifecycle_owner", "") or ""))
    print(f"任务已创建：{state['task_id']}")
    print(f"状态文件：{os.path.abspath(state_path)}")
    if not _under_tasks_dir(state_path):
        print("提示：状态文件不在 .copilot-tasks/ 下。Stop/SessionStart/UserPromptSubmit 只扫描"
              " <workspace>/.copilot-tasks/*/state.json，该任务不会被钩子发现、也不会自动"
              "续跑或恢复；建议移到 .copilot-tasks/<task>/state.json。")
    if state.get("workspace"):
        print(f"任务工作区：{state['workspace']}")
    print(f"完成条件：{len(state['contract']['criteria'])} 条 "
          f"（{', '.join(c['criterion_id'] for c in state['contract']['criteria'])}）")
    print(f"风险：{state['risk']} · 类型：{state['task_kind']} "
          f"· 执行后端：{state['execution_backend']}")
    profile = RP.task_complexity(
        state, triggers=[t.get("name") for t in state.get("admission_triggers") or []],
        workspace=str(state.get("workspace") or ""))
    print(f"认知等级：{profile['tier']}（{profile['tier_reason']}）；"
          f"窗口：{'、'.join(profile['windows']) or '无'}；"
          f"原始意图：{'已登记' if profile['intent']['available'] else '未登记（按目标与合同分类）'}")
    review_opt = profile.get("review_optimization") or {}
    if review_opt.get("hit"):
        print(f"评审优化任务：是（来源：{review_opt.get('source')}）——"
              "不受等级限制，至少一次真实主模型 CONSULT/PLAN（兜底降级不算）")
    # 生命周期调度（v9.6）：启动认知窗口在 start 自身事务内兑现——`--cognition auto` 时真的
    # 执行一次 CONSULT，而不是只打印命令等主代理记得跑；`advise` 给无占位符的可执行
    # 命令；`off` 明确静默。
    step = _cognition_schedule_step(state_path, args)
    advice = G.cognition_advice_summary(state)
    if step.get("executed"):
        print(f"认知调度：已执行义务 {step['executed']}（启动认知判断，记录见 cognition_calls）")
    elif step.get("command"):
        print(f"认知默认流程：{advice['action'].upper()}（{advice.get('stage') or '-'}）")
        print(f"理由：{advice.get('reason')}")
    elif step.get("policy") == "off":
        print("认知默认流程：跳过（--cognition off）")
    elif advice.get("action") in ("consult", "plan", "review"):
        print(f"认知默认流程：{advice['action'].upper()}（{advice.get('stage') or '-'}）")
        print(f"理由：{advice.get('reason')}")
        if advice.get("command"):
            print(f"下一步：{advice['command']}")
    else:
        print(f"认知默认流程：跳过（{advice.get('reason')}）")
    # 启动即写一次下一步快照：新会话或宿主续跑上限之后，`state.next_step` 是唯一的
    # 下一步事实来源。只在 `start` 上补，不改变任何判定；失败只提示，不影响创建。
    try:
        fresh = G.load_state(state_path)
        cont = G.continuation(fresh)
        G.persist_next_step(state_path, cont,
                            phase=str(cont.get("phase") or ""))
    except Exception as exc:  # noqa: BLE001 - 快照失败不阻断任务创建
        print(f"提示：下一步快照未写入（{type(exc).__name__}）；"
              "任务已创建，可稍后 drive 重新生成。")
    return 0


def cmd_intent(args) -> int:
    """登记用户原始任务意图（已有任务补录；默认不可覆盖）。"""
    path = _state_path(args)
    text = _read_text(args.file).strip() if args.file else \
        str(getattr(args, "text", "") or "").strip()
    if not text:
        raise CLIError("需要 --text 或 --file 提供用户原始意图。")
    state = G.record_intent(path, text, replace=bool(args.replace))
    profile = RP.task_complexity(
        state, triggers=[t.get("name") for t in state.get("admission_triggers") or []],
        workspace=str(state.get("workspace") or ""))
    print(f"原始意图已登记：{state['intent_sha256'][:16]}…（{len(text)} 字符）")
    print(f"认知等级：{profile['tier']}（{profile['tier_reason']}）；"
          f"窗口：{'、'.join(profile['windows']) or '无'}")
    return 0


def _context_hint(state_path: str, state: dict) -> str:
    """status 的人工输出附一行上下文提示（非阻断、可选能力）。

    JSON 契约不变：结构化输出里不混入提示。Context Engine 缺失或任何异常都返回空串，
    status 的可用性不依赖它。
    """
    try:
        import context_engine as CE
        workspace = str(state.get("workspace") or "")
        if not workspace:
            return ""
        info = CE.resolve(workspace)
    except Exception:  # noqa: BLE001 - 可选能力，失败即不提示
        return ""
    try:
        entries = [m for m in info.get("memory") or [] if m.get("role") == "root"]
        memory = next((m for m in entries if m.get("stable")), {})
        mem = memory.get("status") or "未知"
        if mem == "available":
            mem = f"available（索引 {memory.get('index_lines') or 0} 行）"
        elif not memory and any(m.get("status") == "unreadable" for m in entries):
            mem = "unreadable（不是 absent）"
        git = info.get("git") or {}
        head = (git.get("head") or "")[:12] if git.get("available") else ""
        where = info["project"]["root"] + (f" · {git.get('branch')}@{head}" if head else "")
        engine = os.path.join(HERE, "context_engine.py")
        return ("上下文（可选）：" + where + f" · 原生 Memory {mem}\n"
                "  需要历史证据或子 Agent 交接包时：python3 -B " + shlex.quote(engine)
                + f" recall --workspace {shlex.quote(info['project']['root'])}"
                  " --keywords '词1|词2' --state " + shlex.quote(state_path))
    except Exception:  # noqa: BLE001
        return ""


def cmd_next(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    cache: dict = {}
    owner = G.effective_owner(path)
    ev = G.evaluate(state, cache=cache, owner=owner)
    pending = _inbox_pending(path)
    actionable = [row for row in pending if row.get("actionable")]
    obligations = {}
    try:
        obligations = SCH.summary(state)
    except Exception:  # noqa: BLE001 - 只读视图不因调度模块异常整体失败
        obligations = {}
    if args.json:
        env = {"task_id": state.get("task_id"), **ev,
               "pending_inputs": [
                   {"input_id": row.get("input_id"), "at": row.get("at"),
                    "quote": str(row.get("text") or "")[:200],
                    "actionable": bool(row.get("actionable"))}
                   for row in pending],
               "cognition_obligations": {
                   "pending": obligations.get("pending", 0),
                   "missed": obligations.get("missed", 0),
                   "pending_obligations": obligations.get("pending_obligations") or [],
               }}
        _print(env)
        return 0
    print(G.render_status(state, ev, cache=cache))
    if actionable:
        print("未处置用户输入（先 input --consume / --dismiss，再 drive）：")
        for row in actionable:
            text = str(row.get("text") or "").replace("\n", " ")
            print(f"- {row.get('input_id')}：{text[:200]}"
                  + ("…" if len(text) > 200 else ""))
    elif pending:
        print("另有仅记录的用户输入（不构成授权）："
              + "、".join(str(row.get("input_id") or "") for row in pending))
    if obligations.get("pending"):
        print(f"认知义务未终结：{obligations.get('pending')} 条"
              f"（漏调 {obligations.get('missed', 0)}）；只读审计："
              f"cognition-audit --state {path}")
    hint = _context_hint(path, state)
    if hint:
        print(hint)
    return 0


def cmd_plan(args) -> int:
    text = _read_text(args.plan) if args.plan else sys.stdin.read()
    plan = _load_json_doc(text, "计划")
    result = G.plan_state(_state_path(args), plan, source=args.source or "zcode")
    if result["idempotent"]:
        print(f"计划已存在（{result['plan']['plan_id']}），未重复登记。")
        return _print_continuation(_state_path(args), args)
    print(f"计划已登记：{result['plan']['plan_id']}")
    for action in result["actions"]:
        print(f"- {action['id']} [{action['assignee']}] {action['title']}")
    return _print_continuation(_state_path(args), args)


def cmd_record(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    inline = _apply_inline_evidence(state, path, args,
                                    target=lambda s: G._by_id(s, args.id))
    action = G.record_action_state(
        state, args.id, args.status, result=args.result or "",
        evidence_ids=_merge_ids(_evidence_ids(args.evidence),
                                [entry["id"] for entry in inline]))
    G.save_state(path, state)
    _print_inline_entries(inline)
    print(f"{action['id']} → {action['status']}"
          + (f"；证据 {', '.join(action['evidence_ids'])}"
             if action["evidence_ids"] else ""))
    return _print_continuation(path, args)


def cmd_rerun(args) -> int:
    action = G.rerun_action(_state_path(args), args.id, reason=args.reason or "")
    print(f"{action['id']} → pending（第 {action['rerun_count']} 次重开）；"
          "旧结果已保存在 rerun_history。")
    return _print_continuation(_state_path(args), args)


def cmd_criterion(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    inline = _apply_inline_evidence(state, path, args,
                                    target=lambda s: G._criterion(s, args.id))
    # 默认追加：补充证据不会覆盖既有引用；只有显式 --replace-evidence 才替换。
    mode = "replace" if getattr(args, "replace_evidence", False) else "append"
    criterion = G.record_criterion_state(
        state, args.id, args.status,
        evidence_ids=_merge_ids(_evidence_ids(args.evidence),
                                [entry["id"] for entry in inline]),
        evidence_mode=mode)
    G.save_state(path, state)
    _print_inline_entries(inline)
    print(f"{criterion['criterion_id']} → {criterion['status']}"
          + (f"；证据 {', '.join(r['id'] for r in criterion['evidence_refs'])}"
             if criterion["evidence_refs"] else "")
          + ("（替换引用）" if mode == "replace" else ""))
    return _print_continuation(path, args)


def cmd_judgment(args) -> int:
    entry = G.record_judgment(
        _state_path(args), args.status, args.summary,
        evidence_ids=_evidence_ids(args.evidence))
    print(f"判断已记录：{entry['judgment_id']}（{entry['status']}）")
    # 判断只是审计记录，不是调度点：只有显式 `--cognition auto` 才消费义务。
    _cognition_schedule_step(_state_path(args), args)
    return 0


def cmd_report(args) -> int:
    path = _state_path(args)
    verify_file = str(getattr(args, "verify_report", "") or "").strip()
    summary = str(getattr(args, "summary", "") or "").strip()
    if not verify_file and not summary:
        raise CLIError("report 需要 --summary 或 --verify-report 之一。")
    if verify_file:
        result = G.ingest_quality_report(path, verify_file, note=args.reason or "",
                                         summary=summary,
                                         workspace=getattr(args, "workspace", "") or "")
        report = result["report"]
        if result["idempotent"]:
            print(f"质量报告已接入（幂等，未重复登记）：{report.get('report_id')} "
                  f"verdict={report.get('raw_verdict')} "
                  f"acceptance={report.get('acceptance_status')}")
        else:
            print(f"质量报告已接入：{report.get('report_id')} "
                  f"verdict={report.get('raw_verdict')} "
                  f"acceptance={report.get('acceptance_status')}")
        if report.get("supersedes_report_id"):
            supersede = report.get("supersede") or {}
            print(f"替代关系：{report.get('supersedes_report_id')} → "
                  f"{report.get('report_id')}；继承 "
                  f"{'、'.join(supersede.get('carried_ids') or []) or '无'}；"
                  f"解决 {'、'.join(supersede.get('resolved_ids') or []) or '无'}")
        if report.get("code_scope_sha256"):
            print(f"代码范围已绑定：commit={report.get('code_scope', {}).get('git_head')} "
                  f"sha256={report.get('code_scope_sha256')[:16]}…")
        required = [entry.get("id") for entry in G._report_unresolved(report)]
        if required:
            criterion = result.get("criterion") or {}
            if not report.get("binding_sha256"):
                print("警告：报告绑定缺失；请重新接入后再接受。")
            state = G.load_state(path)
            if G.quality_summary(state).get("binding_current") is False:
                print("警告：该报告与当前目标/合同/条件不一致（绑定已过期）；"
                      "请重新验收并接入新报告，旧接受不继承。")
            print(f"已自动登记用户接受条件：{criterion.get('criterion_id')} "
                  f"（待接受 {'、'.join(required)}）")
            print("用户明确接受后运行：copilot_dispatch.py accept --state <state> "
                  f"--report {report.get('report_id')} --accept "
                  f"{','.join(required)} --by user --quote \"<用户原话>\"")
            print("未接受前 G2 拒绝收口；verify/执行方不得代替用户接受。")
        elif report.get("acceptance_required"):
            print("警告：PWW 报告没有可接受的 W/R；按 fail-closed 处理。")
        if summary:
            print("报告已登记：已随质量报告一并写入（同一保存轮次）。")
        return _print_continuation(path, args)
    entry = G.add_report(path, summary,
                         blocked=bool(args.blocked), reason=args.reason or "")
    print(f"报告已登记：sha256={entry['report_sha256'][:16]}…")
    print("注意：报告是进度记录，不是任务终点；以续跑判定为准。")
    return _print_continuation(path, args)


def cmd_accept(args) -> int:
    result = G.accept_pww(
        _state_path(args), report_id=args.report or "",
        ids=_evidence_ids(args.accept), accepted_by=args.by or "",
        quote=args.quote or "", note=args.note or "")
    report = result["report"]
    print(f"用户接受已登记：{report.get('report_id')} → {result['status']}")
    print(f"已接受：{'、'.join((report.get('acceptance') or {}).get('accepted_ids') or []) or '无'}")
    if result["pending_ids"]:
        print(f"仍未接受：{'、'.join(result['pending_ids'])}；G2 继续拒绝收口。")
    else:
        print("全部警告/残余风险已接受；原始 verdict 保持 "
              f"{report.get('raw_verdict')}，不改写为 PASS。")
    return _print_continuation(_state_path(args), args)


def cmd_quality(args) -> int:
    state = G.load_state(_state_path(args))
    summary = G.quality_summary(state)
    if args.json:
        _print({"task_id": state.get("task_id"), **summary,
                "reports": state.get("quality_reports") or []})
        return 0
    print(f"任务 {state.get('task_id')} 质量结论："
          f"{str(summary.get('raw_verdict') or summary.get('verdict')).upper()}")
    if summary.get("verdict") == "unrecorded":
        print("- 未接入 verify 结构化质量报告；不推断接受状态。")
    else:
        print(f"- 报告：{summary.get('report_id')}")
        if summary.get("supersedes_report_id"):
            print(f"- 替代：{summary.get('supersedes_report_id')} → "
                  f"{summary.get('report_id')}")
        print(f"- 接受状态：{summary.get('acceptance_status')}")
        if summary.get("accepted_ids"):
            print(f"- 已接受：{'、'.join(summary.get('accepted_ids'))}")
        if summary.get("unresolved_ids"):
            print(f"- 未解决：{'、'.join(summary.get('unresolved_ids'))}")
        if summary.get("code_scope_declared"):
            if summary.get("code_scope_sha256"):
                print(f"- 代码范围：{summary.get('code_scope_sha256')[:16]}…"
                      f"（{summary.get('code_scope_status') or 'unknown'}；"
                      "G2 收口时重算）")
                if summary.get("workspace"):
                    print(f"- 工作区：{summary.get('workspace')}"
                          f"（{summary.get('workspace_source') or 'unknown'}）")
                if summary.get("code_scope_captured_at"):
                    print("- 快照来源：Copilot ingest 重算 "
                          f"{summary.get('code_scope_captured_at')}；"
                          "不是报告生成时刻证明")
            else:
                print("- 代码范围：历史报告未绑定快照")
        elif summary.get("workspace"):
            print(f"- 工作区：{summary.get('workspace')}"
                  f"（{summary.get('workspace_source') or 'unknown'}）")
        if not summary.get("binding_current"):
            print("- 绑定已过期：目标/合同/条件/工作区变化，原接受不继承。")
    return 0


def cmd_decide(args) -> int:
    path = _state_path(args)
    # 用户可以在一项任务已阻塞时给出决策/授权（例如批准方案 A、同意 push）。
    # 决策必须能写进原 task_id，否则授权只存在于对话里，恢复后无从核对。
    # 但决策记录不自动解除阻塞：解除必须显式走 `input --consume` / `unblock`，
    # 授权不能被“记录决策”这个动作推断出来。
    entry = G.add_decision(path, args.text, source=args.source,
                           allow_blocked=True)
    print(f"决策已记录（{entry['source']}）：{entry['text'][:120]}")
    print("提示：决策本身不解除阻塞；若它同时满足了某条阻塞的解除条件，"
          "用 `input --consume <U> --block-id <B>`（或 `unblock --block-id`）显式解除。")
    # 用户决策是 decision-point 的可归因事实：这里同步一次调度窗口。
    _cognition_schedule_step(path, args)
    return _print_continuation(path, args)


def cmd_block(args) -> int:
    items = list(getattr(args, "work_item", None) or [])
    scope = str(getattr(args, "scope", "") or "").strip()
    if not items and scope != "task":
        raise CLIError(
            "block 必须指定作用范围：--work-item <id>（推荐，只阻塞该工作项）"
            " 或 --scope task（仅当目标/资源整体不可推进时才允许）。"
            "单条授权缺口（commit / push / 部署 / 生产数据 / 付费 / 用户决策）"
            "不得冻结整个任务。")
    if items and scope == "task":
        raise CLIError("--work-item 与 --scope task 不能同时使用。")
    if scope == "task" and not getattr(args, "force", False):
        # 任务级阻塞会把仍有可执行路径的工作一起冻结。只有在目标/资源整体不可
        # 推进时才允许；仍有可领取项时必须显式 --force，并优先改写为项级阻塞。
        state = G.load_state(_state_path(args))
        ready = [str(a.get("id") or "") for a in
                 G.ready_actions(state, include_claimed=True)]
        if ready:
            raise CLIError(
                "仍有可执行工作项（" + "、".join(ready) + "），不得直接用 "
                "--scope task 冻结整个任务。请改成 --work-item <id> 只阻塞受阻项；"
                "只有确认目标/资源整体不可推进时，才加 --force 登记任务级阻塞。")
    block = G.add_block(_state_path(args), args.reason, args.needs,
                        work_items=items,
                        criteria=list(getattr(args, "criterion", None) or []),
                        force=bool(getattr(args, "force", False)))
    if block.get("work_items"):
        print(f"已阻塞工作项：{', '.join(block['work_items'])}（{block['block_id']}）")
    else:
        print(f"已进入任务级 BLOCKED：{block['block_id']}")
    if block.get("criteria"):
        print(f"同时卡住的完成条件：{', '.join(block['criteria'])}")
    elif block.get("work_items"):
        # 条件归属缺口：本项被阻塞却没有声明它承载哪些条件，未闭合条件会继续被
        # 派生为 AUTO-C<n>，任务永远到不了 BLOCKED。这里把缺口直接说清楚。
        state = G.load_state(_state_path(args))
        pending = [str(c.get("criterion_id") or "")
                   for c in (state.get("contract") or {}).get("criteria") or []
                   if str(c.get("status") or "pending") != "met"]
        if pending:
            print(f"警告：本次阻塞未归属完成条件；仍未闭合：{', '.join(pending)}")
            print("若这些条件正由本工作项承载，请补登记归属："
                  f"copilot_dispatch.py block --state <state> --work-item "
                  f"{block['work_items'][0]} --criterion {pending[0]} "
                  "--reason \"<为何由该项承载>\" --needs \"<解除条件>\"；"
                  "否则每一轮都会派生执行不了的 AUTO-C。")
    print(f"原因：{block['reason']}")
    print(f"所需条件：{block['needs']}")
    print("提示：未阻塞的工作项继续执行；不要因单项阻塞结束回合。")
    return _print_continuation(_state_path(args), args)


def cmd_unblock(args) -> int:
    path = _state_path(args)
    input_id = str(getattr(args, "from_input", "") or "").strip()
    quote = str(args.quote or "").strip()
    if input_id:
        INBOX = _inbox_module()
        event, done = INBOX.get(path, input_id)
        if not event:
            raise CLIError(f"输入事件不存在：{input_id}")
        if done:
            raise CLIError(f"输入 {input_id} 已处置（{done.get('op')}），不能重复解除。")
        quote = quote or str(event.get("text") or "")
    result = G.resolve_block(path, args.reason,
                             block_id=args.block_id or "",
                             by=args.by or "zcode",
                             quote=quote,
                             input_id=input_id)
    print(f"已解除 {result['resolved']} 条阻塞：{result['reason']}")
    print(f"解除方：{result.get('resolved_by') or 'zcode'}"
          + ("（调用方声明；原话已记录）" if result.get("resolved_by") == "user"
             else ""))
    if result.get("block_ids"):
        print("block_id：" + ", ".join(result["block_ids"]))
    if result.get("resumed"):
        print("已恢复工作项：" + ", ".join(result["resumed"]) + "（重新进入可执行）")
    if input_id:
        decision = G.add_decision(path, quote or args.reason, source="user",
                                  allow_blocked=True, input_id=input_id,
                                  block_ids=list(result.get("block_ids") or []),
                                  quote=quote)
        _inbox_module().consume(path, input_id,
                                block_ids=list(result.get("block_ids") or []),
                                reason=args.reason, by=args.by or "zcode",
                                decision_id=decision.get("decision_id") or "",
                                authorization_source="user-input-event")
        print(f"输入 {input_id} 已处置，决策 {decision.get('decision_id')} 已关联原任务。")
    return _print_continuation(path, args)


def _load_evidence_batch(source: str) -> list[dict]:
    """读取批量证据清单：非空 JSON 数组，或 {"items": [...]}。"""
    try:
        with open(source, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise CLIError(f"无法读取证据批次文件：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise CLIError(f"证据批次不是合法 JSON：{exc}") from exc
    if isinstance(data, dict):
        data = data.get("items")
    if not isinstance(data, list) or not data:
        raise CLIError("证据批次必须是非空 JSON 数组（或 {\"items\": [...]}）。")
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise CLIError(f"证据批次第 {index} 条不是对象。")
        sources = [key for key in ("file", "text", "capture_cmd")
                   if item.get(key) not in (None, "")]
        if len(sources) != 1:
            raise CLIError(
                f"证据批次第 {index} 条必须且只能提供 file/text/capture_cmd 之一。")
    return data


def _batch_evidence(state: dict, path: str, source: str) -> list[dict]:
    """一次加载、一次保存地登记多条证据；任一条失败则整批不落盘。"""
    items = _load_evidence_batch(source)
    task_dir = os.path.dirname(os.path.abspath(path))
    registered: list[dict] = []
    for item in items:
        eid = str(item.get("id") or "").strip() or G.next_evidence_id(state)
        existed = any(str(entry.get("id") or "") == eid
                      for entry in state.get("evidence") or [])
        note = str(item.get("note") or "")
        if item.get("capture_cmd"):
            if existed:
                raise CLIError(
                    f"证据 {eid} 已登记或已归档；capture_cmd 会覆盖证据文件。"
                    "请使用新的 id 采集（归档证据的文件不会删除）。")
            entry = _capture_evidence(state, path, eid,
                                      str(item["capture_cmd"]), note)
        elif item.get("file"):
            entry = G.register_evidence(
                state, eid, kind=str(item.get("kind") or "file"),
                file_path=str(item["file"]), note=note, task_dir=task_dir,
                review_artifact=bool(item.get("review_artifact")))
        else:
            entry = G.register_evidence(
                state, eid, kind=str(item.get("kind") or "text"),
                text=str(item.get("text")), note=note,
                review_artifact=bool(item.get("review_artifact")))
        registered.append(entry)
    G.save_state(path, state)
    return registered


def cmd_evidence(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    if args.batch:
        for flag, given in (("--add", args.add), ("--drop", args.drop),
                            ("--list", args.list), ("--next-id", args.next_id),
                            ("--id", args.id), ("--file", args.file),
                            ("--capture-cmd", args.capture_cmd),
                            ("--text", args.text is not None)):
            if given:
                raise CLIError(f"--batch 不能与 {flag} 同时使用。")
        registered = _batch_evidence(state, path, args.batch)
        for entry in registered:
            print(f"{entry['id']} 已登记：{entry['kind']} size={entry['size']} "
                  f"sha256={entry['sha256'][:16]}… {entry.get('note') or ''}")
        print(f"批次登记完成：{len(registered)} 条（一次保存）；"
              f"下一条证据 id：{G.next_evidence_id(state)}")
        _cognition_schedule_step(path, args)
        return 0
    if args.list:
        if not state.get("evidence"):
            print("（尚无证据）")
            return 0
        for entry in state["evidence"]:
            mark = "已归档" if entry.get("dropped") else "有效"
            print(f"{entry['id']} [{mark}] {entry['kind']} "
                  f"sha256={entry['sha256'][:16]}… {entry.get('path_hint')}")
        return 0
    if args.next_id:
        print(G.next_evidence_id(state))
        return 0
    if args.add and args.drop:
        raise CLIError("--add 与 --drop 只能选一个。")
    if args.drop:
        if not args.id:
            raise CLIError("--drop 需要 --id。")
        G.drop_evidence(state, args.id, args.reason or "")
        G.save_state(path, state)
        print(f"{args.id} 已归档。")
        _cognition_schedule_step(path, args)
        return 0
    if not args.add:
        raise CLIError("请指定 --add / --drop / --list / --next-id。")
    eid = (args.id or "").strip() or G.next_evidence_id(state)
    existed = any(str(e.get("id") or "") == eid for e in state.get("evidence") or [])
    if args.capture_cmd and existed:
        # 采集会先写 <evidence>/<id>.md 再校验摘要；同 id 重采会覆盖已登记文件，
        # 即使随后报“摘要不同”，磁盘上的证据也已经被改写（G2 会判篡改）。
        # 已归档（--drop）的证据文件仍作为历史材料保留，同样不能被覆盖，所以
        # 这里的处置只能是换新 id。
        raise CLIError(f"证据 {eid} 已登记或已归档；--capture-cmd 会覆盖证据文件。"
                       "请使用新的 id 采集（归档证据的文件不会删除）。")
    if args.capture_cmd:
        if args.file or args.text is not None:
            raise CLIError("--capture-cmd 不能与 --file/--text 同时使用。")
        entry = _capture_evidence(state, path, eid, args.capture_cmd, args.note or "")
    elif args.file:
        entry = G.register_evidence(
            state, eid, kind=args.kind or "file",
            file_path=args.file, note=args.note or "",
            task_dir=os.path.dirname(os.path.abspath(path)),
            review_artifact=bool(getattr(args, "review_artifact", False)))
    elif args.text is not None:
        entry = G.register_evidence(state, eid, kind=args.kind or "text",
                                    text=args.text, note=args.note or "",
                                    review_artifact=bool(getattr(args, "review_artifact", False)))
    else:
        raise CLIError("--add 需要 --file、--text 或 --capture-cmd 之一。")
    G.save_state(path, state)
    if existed:
        # 幂等登记不新增记录：明确说清楚，避免误以为又登记了一份证据。
        peers = [str(e.get("id")) for e in state.get("evidence") or []
                 if str(e.get("id") or "") != entry["id"]
                 and not e.get("dropped")
                 and str(e.get("sha256") or "") == entry["sha256"]]
        extra = f"；与 {'/'.join(peers)} 内容相同" if peers else ""
        print(f"{entry['id']} 已存在且摘要一致（未新增，sha256={entry['sha256'][:16]}…{extra}）")
    else:
        print(f"{entry['id']} 已登记：{entry['kind']} size={entry['size']} "
              f"sha256={entry['sha256'][:16]}…；下一条证据 id：{G.next_evidence_id(state)}")
    # 证据登记是最密集的生命周期动作：在这里给出（或执行）当前认知窗口，
    # 但普通证据追加本身不会产生新义务（是否触发由事件判据决定）。
    _cognition_schedule_step(path, args)
    return 0


def cmd_closure_check(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    check = G.closure_check(
        state, task_dir=os.path.dirname(os.path.abspath(path)))
    # 门禁结果必须体现在退出码上：FAIL 仍返回 0 会让调用方（和管道后的 shell）
    # 把“检查过”误当“通过了”。PASS=0，FAIL=1。
    exit_code = 0 if check.get("passed") else 1
    try:
        obligations = SCH.summary(state)
    except Exception:  # noqa: BLE001 - 认知摘要不改变 G1–G3 结论
        obligations = {}
    if args.json:
        _print({"task_id": state.get("task_id"), **check,
                "cognition_obligations": {
                    "pending": obligations.get("pending", 0),
                    "missed": obligations.get("missed", 0),
                    "dispositions": obligations.get("dispositions") or {},
                }})
        return exit_code
    print(f"任务 {state.get('task_id')} 三道门检查："
          f"{'PASS' if check['passed'] else 'FAIL'}")
    for name in ("G1", "G2", "G3"):
        gate = check["gates"][name]
        print(f"- {name}: {'PASS' if gate.get('passed') else 'FAIL'}")
        for reason in gate.get("reasons") or []:
            print(f"    {reason.get('code')}: {reason.get('detail')}")
    quality = check.get("quality") or {}
    if quality.get("verdict") and quality.get("verdict") != "unrecorded":
        print(f"- 质量结论：{str(quality.get('raw_verdict') or quality.get('verdict')).upper()}"
              f"（接受状态 {quality.get('acceptance_status')}；"
              f"已接受 {'、'.join(quality.get('accepted_ids') or []) or '无'}）")
    for warning in check.get("warnings") or []:
        print(f"- 提醒（不阻断）：{warning}")
    if obligations.get("pending"):
        print(f"- 提醒（不阻断）：认知义务仍未终结 {obligations.get('pending')} 条；"
              f"收口会按窗口事实记为未执行/漏调（审计：cognition-audit --state {path}）")
    if obligations.get("missed"):
        print(f"- 已记漏调：{obligations.get('missed')} 条（只读口径，不影响 G1–G3）")
    if exit_code:
        print("门禁未通过：这不是任务终点；按 drive 的下一步继续处理缺口，"
              "不要以本次检查结果收束回合。")
    return exit_code


def cmd_review_metrics(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    metrics = G.review_metrics(
        state, task_dir=os.path.dirname(os.path.abspath(path)))
    _print(metrics)
    return 0


def cmd_finding(args) -> int:
    path = _state_path(args)
    if args.list or not args.id:
        state = G.load_state(path)
        summary = G.list_findings(state)
        if args.json:
            _print(summary)
        else:
            items = summary.get("items") or []
            print(f"Finding 台账：{summary.get('total', 0)} 条；"
                  f"未闭合 blocking/major：{len(summary.get('blocking') or [])}")
            by_source = summary.get("by_source") or {}
            if by_source:
                print("来源分布：" + ", ".join(
                    f"{key}={value}" for key, value in by_source.items()))
            for item in items:
                where = str(item.get("file") or "")
                if item.get("line") is not None:
                    where += f":{item.get('line')}"
                attribution = RP.finding_attribution(item)
                print(f"- {item.get('finding_id')} [{item.get('severity')}] "
                      f"{item.get('status')} {where} {item.get('summary')}")
                print(f"  来源={attribution['source']}"
                      f" 发现={attribution['discovered_by']['actor']}"
                      f" 登记={attribution['recorded_by']}"
                      f" 修复={attribution['fixed_by']}"
                      + (f"（{attribution['fixed_by_source']}）"
                         if attribution["fixed_by_source"] else ""))
        return 0
    if args.source:
        if args.status:
            raise CLIError("--source 只登记来源，不能与 --status 同时使用。")
        item = G.declare_finding_source(
            path, args.id, args.source,
            detail=args.source_detail, by=args.declare_by, note=args.note)
        attribution = RP.finding_attribution(item)
        print(f"Finding {item['finding_id']} 来源 → "
              f"{attribution['source']}（发现者 "
              f"{attribution['discovered_by']['actor']}）")
        return _print_continuation(path, args)
    if not args.status:
        raise CLIError("更新 finding 需要 --status（或 --source 登记来源）。")
    item = G.record_finding_status(
        path, args.id, args.status,
        evidence_ids=_evidence_ids(args.evidence), note=args.note,
        fixed_by=args.fixed_by,
        fixed_by_source="declared" if args.fixed_by else "")
    print(f"Finding {item['finding_id']} → {item['status']}"
          f"（{item.get('severity')}）")
    if item.get("fixed_by"):
        print(f"修复者：{item['fixed_by']}"
              f"（来源 {item.get('fixed_by_source') or '-'}）")
    if item["status"] == "fixed":
        print("下一步：运行定向测试/检查并登记证据，再标记 verified；"
              "不需要重新派发完整复核。")
    return _print_continuation(path, args)


def cmd_review_admission(args) -> int:
    """认知主动介入建议（只读，不是门禁；复杂度 + 覆盖 + 门禁事实）。"""
    path = _state_path(args)
    state = G.load_state(path)
    try:
        decision = G.review_admission(
            state, triggers=args.trigger, reason=args.reason,
            user_request=bool(getattr(args, "user_request", False)),
            review_requested=bool(getattr(args, "review_request", False)))
    except (RP.ReviewPolicyError, CC.CognitionUsageError) as exc:
        raise CLIError(str(exc)) from None
    if args.json:
        _print(decision)
    else:
        advice = decision.get("advice") or {}
        complexity = advice.get("complexity") or {}
        signals = [item.get("code") for item in complexity.get("signals") or []]
        print(f"任务类型：{advice.get('task_kind') or decision.get('task_kind') or '-'}")
        print(f"任务复杂度：{complexity.get('level') or '-'}"
              f"（信号：{', '.join(signals) if signals else '无'}）")
        windows = list(advice.get("windows") or [])
        print(f"认知等级：{advice.get('tier') or complexity.get('tier') or '-'}"
              f"（窗口：{'/'.join(windows) if windows else '无'}）")
        intent = advice.get("intent") or {}
        if intent.get("available"):
            print(f"原始意图：已登记（{intent.get('chars')} 字符，"
                  f"来源 {intent.get('source') or '-'}）")
        elif intent.get("goal_fallback"):
            print("原始意图：未登记（按目标推断；用 `intent --text` 补录）")
        else:
            print("原始意图：未登记")
        if advice.get("tier_reason") or complexity.get("tier_reason"):
            print("等级依据：" + (advice.get("tier_reason")
                                 or complexity.get("tier_reason") or ""))
        print(f"认知建议：{advice.get('action') or '-'}"
              f"（mode={advice.get('mode') or '-'}，"
              f"stage={advice.get('stage') or advice.get('phase') or '-'}）")
        print(advice.get("reason") or "")
        if advice.get("new_signals"):
            print("新增信号：" + ", ".join(advice["new_signals"]))
        if advice.get("second_round") and advice.get("trigger"):
            print(f"第二轮触发：{advice['trigger']}")
        if advice.get("command"):
            print("调用：" + advice["command"])
        if decision.get("recommended_action"):
            print(f"最终建议：{decision['recommended_action']}")
        print(f"风险策略：{decision['decision']}"
              f"（tier={decision.get('tier') or decision['risk']}）"
              f" — {decision.get('detail') or ''}")
        if decision.get("triggers"):
            print("触发因素：" + ", ".join(decision["triggers"]))
        by_mode = decision.get("cognition_calls_by_mode") or {}
        print(f"已有认知调用：{decision.get('cognition_calls_total', 0)} 次"
              f"（CONSULT {by_mode.get('CONSULT', 0)} / "
              f"PLAN {by_mode.get('PLAN', 0)} / "
              f"REVIEW {by_mode.get('REVIEW', 0)}）")
        print("说明：CONSULT/PLAN 是默认认知输入（advisory），REVIEW 仅在用户明确"
              "要求时执行；都不构成收口门禁，单轮调用、不自动二审。")
    return 0


def _write_atomic(path: str, text: str) -> str:
    path = os.path.abspath(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    # mkstemp 使用不可预测文件名与 O_EXCL，避免同机攻击者预置符号链接截断目标。
    fd, tmp = tempfile.mkstemp(prefix=".write-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise CLIError(f"无法写入 {path}：{exc}") from None
    return path


def _pending_result_path(task_dir: str, digest: str,
                         subdir: str = "cognition-reviews") -> str:
    return os.path.join(task_dir, subdir, f"pending-{digest}.json")


def _load_pending_result(task_dir: str, digest: str,
                         subdir: str = "cognition-reviews",
                         prompt: str = "") -> dict | None:
    """读取已取得响应但尚未登记完成的认知结果，避免再次付费。"""
    path = _pending_result_path(task_dir, digest, subdir)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    # pending 文件名使用 subject 摘要；`materials_sha256` 是 run_cognition() 对实际
    # 提示词文本的哈希，二者不是同一个值。
    if value.get("subject_sha256"):
        if str(value["subject_sha256"]) != digest:
            return None
    else:
        # 旧格式没有 subject_sha256：只有能重算出同一提示词哈希时才恢复，
        # 不能仅凭文件名接受一份可能属于其他材料的 pending。
        recorded = str(value.get("materials_sha256") or "")
        if not prompt or recorded != hashlib.sha256(
                prompt.encode("utf-8")).hexdigest():
            return None
    if not str(value.get("reply_sha256") or ""):
        return None
    return value


def _attempt_facts(model: str, status: str, latency_ms: int, *, exc=None,
                   result: dict | None = None) -> dict:
    """一次模型尝试的脱敏事实（成功或失败），供调用记录与审计追溯。

    两次尝试必须分别可读：各自的模型身份、追踪 ID 与错误，不能只保留最后一次的
    结果，否则“到底哪一次失败、哪一次接管”无法从记录本身判断。
    """
    facts = {"model": model, "model_key": CC.model_key(model),
             "provider": CC.PROVIDER, "status": status,
             "latency_ms": int(latency_ms)}
    if result is not None:
        facts.update({
            "request_id": str(result.get("request_id") or ""),
            "trace_id": str(result.get("trace_id") or ""),
            "response_id": str(result.get("response_id") or ""),
            "request_attempted": bool(result.get("request_attempted")),
            "send_observed": str(result.get("send_observed") or ""),
            "usage": result.get("usage"),
            "reply_sha256": str(result.get("reply_sha256") or ""),
            "input_type": str(result.get("input_type") or ""),
            "image_delivery": result.get("image_delivery") or {},
        })
    if exc is not None:
        facts.update({
            "error": str(getattr(exc, "code", "") or ""),
            "error_class": str(getattr(exc, "error_class", "") or ""),
            "http_status": getattr(exc, "http_status", None),
            "retry_after": getattr(exc, "retry_after", None),
            "retry_after_raw": str(getattr(exc, "retry_after_raw", "") or ""),
            "upstream_code": str(getattr(exc, "upstream_code", "") or ""),
            "request_id": str(getattr(exc, "request_id", "") or ""),
            "trace_id": str(getattr(exc, "trace_id", "") or ""),
            "request_attempted": bool(getattr(exc, "request_attempted", True)),
            "send_observed": str(getattr(exc, "send_observed", "unknown")),
            "detail": str(getattr(exc, "detail", "") or "")[:500],
            "image_delivery": getattr(exc, "image_delivery", {}) or {},
        })
    return facts


def _sum_usage(trail: list[dict]) -> dict | None:
    """链路上所有尝试的数值用量之和；没有任何用量时返回 None（不补零）。"""
    totals: dict = {}
    for item in trail:
        usage = item.get("usage")
        if not isinstance(usage, dict):
            continue
        for key, value in usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + value
    return totals or None


def _run_model_chain(*, state_path: str, prompt: str, digest: str, mode: str,
                     args, audit_log: str, stage: str,
                     images: list[dict] | None, chain: list[str],
                     fallback_disabled: bool = False,
                     authorization: dict | None = None,
                     visual_review: dict | None = None) -> tuple[dict | None, int]:
    """按 `chain` 顺序尝试模型：主模型一次，备用模型至多一次。

    - 只有 `CC.fallback_decision` 允许的故障才切换模型；认证、账户额度、请求
      构造与回答质量问题一律不回退，避免用换模型掩盖真实问题。
    - 备用模型处于该模型自己的退避窗口时不发注定失败的请求，只记录跳过原因。
    - 两次尝试同属一个认知对象：材料、模式、推理等级与零工具约束完全相同，
      只有模型不同；结果记录同时保留两次请求的追踪 ID。
    """
    call = {
        "REVIEW": CC.run_review,
        "PLAN": CC.run_plan,
        "CONSULT": CC.run_consult,
        "THINK": CC.run_consult,
    }.get(mode, CC.run_consult)
    requested = chain[0]
    trail: list[dict] = []
    primary_exc = None
    primary_decision: dict = {}
    # 链上没有备用模型时，要能区分“显式选了别的模型（不反向回退）”与
    # “兜底被运维关闭”，而不是把 allowed 的故障误记成 denied。
    if len(chain) > 1:
        fallback_unavailable = ""
    elif fallback_disabled:
        fallback_unavailable = "disabled-by-authorization"
    elif not CC.fallback_enabled():
        fallback_unavailable = "disabled"
    else:
        fallback_unavailable = "explicit-model"
    started = time.monotonic()
    for index, attempt_model in enumerate(chain):
        if index > 0:
            backoff = G.cognition_backoff_status(
                G.load_state(state_path), model=CC.model_key(attempt_model))
            if backoff.get("active"):
                trail.append({
                    "model": attempt_model,
                    "model_key": CC.model_key(attempt_model),
                    "provider": CC.PROVIDER, "status": "skipped",
                    "reason": "backoff-window",
                    "latency_ms": 0,
                    "fallback_skip": _backoff_text(backoff),
                })
                print(f"认知{mode}：备用模型 {attempt_model} 处于退避窗口"
                      f"（{_backoff_text(backoff)}），本次不发起兜底请求；"
                      "主模型失败已如实记录。", file=sys.stderr)
                break
        attempt_started = time.monotonic()
        try:
            attempt = call(prompt, audit_log=audit_log,
                           max_output_tokens=args.max_output_tokens,
                           timeout=args.timeout, images=images or None,
                           model=attempt_model)
        except CC.CognitionError as exc:
            latency = int((time.monotonic() - attempt_started) * 1000)
            decision = CC.fallback_decision(exc)
            trail.append(_attempt_facts(attempt_model, "failed", latency, exc=exc))
            if index == 0:
                primary_exc, primary_decision = exc, decision
                if len(chain) > 1 and decision.get("allow"):
                    trail[-1]["fallback"] = {
                        "used": True, "model": chain[1],
                        "reason": decision["reason"]}
                    print(f"认知{mode}：{attempt_model} 失败 [{exc.code}]"
                          f"（{decision['reason']}）；按单次兜底改用 "
                          f"{chain[1]} 重取同一材料（不重试原模型、不再找第三个模型）。",
                          file=sys.stderr)
                    continue
            return _record_chain_failure(
                state_path=state_path, mode=mode, args=args, digest=digest,
                stage=stage, chain=chain, trail=trail, exc=exc,
                decision=decision, primary_exc=primary_exc,
                primary_decision=primary_decision,
                fallback_unavailable=fallback_unavailable,
                authorization=authorization,
                visual_review=visual_review,
                total_ms=int((time.monotonic() - started) * 1000))
        latency = int((time.monotonic() - attempt_started) * 1000)
        trail.append(_attempt_facts(attempt_model, "completed", latency,
                                    result=attempt))
        usage_total = _sum_usage(trail)
        enriched = {
            **attempt,
            "requested_model": requested,
            "actual_model": attempt_model,
            # `model` 始终是**实际**产出结论的模型：兜底结果不得冒充主模型结果。
            "model": attempt_model,
            "model_key": CC.model_key(attempt_model),
            "fallback_used": index > 0,
            "fallback_reason": (str((trail[0].get("fallback") or {}).get("reason") or "")
                                if index > 0 else ""),
            "primary_error": trail[0] if index > 0 else None,
            "fallback_error": None,
            "attempt_count": len(trail),
            "attempts": len(trail),
            "attempt_trail": trail,
            "latency_total_ms": int((time.monotonic() - started) * 1000),
            "usage_total": usage_total,
            "usage": usage_total if usage_total else attempt.get("usage"),
        }
        if index > 0:
            print(f"认知{mode}：{attempt_model} 接管成功"
                  f"（主模型 {requested} 失败，fallback_reason="
                  f"{enriched['fallback_reason'] or '-'}；"
                  f"attempts={len(trail)}，总耗时 "
                  f"{enriched['latency_total_ms']} ms）。", file=sys.stderr)
        return enriched, 0
    # 链路在真正发出备用请求之前结束（退避窗口跳过）：主失败仍然必须登记。
    return _record_chain_failure(
        state_path=state_path, mode=mode, args=args, digest=digest,
        stage=stage, chain=chain, trail=trail, exc=primary_exc,
        decision=primary_decision, primary_exc=primary_exc,
        primary_decision=primary_decision,
        fallback_unavailable=fallback_unavailable,
        authorization=authorization,
        total_ms=int((time.monotonic() - started) * 1000))


def _record_chain_failure(*, state_path: str, mode: str, args, digest: str,
                          stage: str, chain: list[str], trail: list[dict],
                          exc, decision: dict, primary_exc,
                          primary_decision: dict,
                          fallback_unavailable: str = "",
                          authorization: dict | None = None,
                          visual_review: dict | None = None,
                          total_ms: int) -> tuple[None, int]:
    """登记一次认知失败（主模型失败；备用未执行、被跳过或也失败）。

    失败记录保留两次请求各自的追踪 ID 与错误；`fallback_used` / `fallback_denied`
    / `fallback_skipped` / `fallback_exhausted` 区分四种真实结局，不把“没有回退”
    写成“回退失败”，也不在双失败时伪造成功记录。
    """
    failed = [item for item in trail if item.get("status") == "failed"]
    final = failed[-1] if failed else _attempt_facts(str(chain[0]), "failed", 0,
                                                     exc=exc)
    score = dict(primary_decision or {})
    fallback_attempted = len(failed) > 1
    exhausted = fallback_attempted
    skipped = any(item.get("status") == "skipped" for item in trail)
    requested = chain[0]
    last_model = str(final.get("model") or requested)
    detail_parts = []
    if exhausted:
        detail_parts.append(
            f"主模型 {requested} 与备用模型 {last_model} 均失败"
            f"（{final.get('detail') or ''}）；未再尝试第三个模型、未切换 Provider。")
    else:
        detail_parts.append(str(getattr(exc, "detail", "") or ""))
        if score:
            detail_parts.append(f"未自动兜底：{score.get('reason') or '-'}。")
    if skipped:
        skip_row = next(item for item in trail if item.get("status") == "skipped")
        detail_parts.append(
            f"备用模型 {skip_row.get('model')} 因"
            f"（{skip_row.get('fallback_skip') or '退避窗口'}）未发起请求。")
    detail = " ".join(part for part in detail_parts if part)
    error_code = str(getattr(exc, "code", "") or "cognition_error")
    if fallback_attempted or skipped:
        denied = ""
    elif fallback_unavailable:
        denied = f"unavailable:{fallback_unavailable}"
    else:
        denied = str(score.get("reason") or "")
    record = G.record_cognition_call_failure(
        state_path, mode=mode, error_code=error_code, detail=detail,
        materials_sha256=digest, model=last_model, provider=CC.PROVIDER,
        requested_model=requested, actual_model=last_model,
        obligation_id=str(getattr(args, "obligation_id", "") or ""),
        dispatch=_dispatch_label(args), stage=stage,
        request_attempted=bool(final.get("request_attempted", True)),
        send_observed=str(final.get("send_observed") or "unknown"),
        http_status=(final.get("http_status")
                     if isinstance(final.get("http_status"), int) else None),
        retry_after=(final.get("retry_after")
                     if isinstance(final.get("retry_after"), (int, float)) else None),
        retry_after_raw=str(final.get("retry_after_raw") or ""),
        upstream_code=str(final.get("upstream_code") or ""),
        error_class=str(final.get("error_class") or ""),
        request_id=str(final.get("request_id") or ""),
        trace_id=str(final.get("trace_id") or ""),
        fallback_used=fallback_attempted,
        fallback_denied=denied,
        fallback_skipped="backoff-window" if skipped else "",
        fallback_exhausted=exhausted,
        attempt_trail=trail, attempt_count=len(trail) or 1,
        authorization=authorization,
        image_delivery=(final.get("image_delivery") or {}),
        visual_review=visual_review)
    label = CC.ERROR_CLASS_LABEL.get(str(record.get("error_class") or ""), "")
    facts = [f"模型 {last_model}"]
    if final.get("http_status"):
        facts.append(f"HTTP {final.get('http_status')}")
    if record.get("error_class"):
        facts.append(f"分类 {record.get('error_class')}"
                     + (f"（{label}）" if label else ""))
    if record.get("retry_after"):
        facts.append(f"Retry-After {record['retry_after']:g}s")
    if final.get("upstream_code"):
        facts.append(f"上游 code {final.get('upstream_code')}")
    if final.get("trace_id"):
        facts.append(f"trace {final.get('trace_id')}")
    if exhausted:
        facts.append(f"主模型 trace {trail[0].get('trace_id') or '-'}")
    print(f"认知{mode} 失败 [{error_code}]"
          + (f" {' · '.join(facts)}" if facts else "")
          + f"：{detail}", file=sys.stderr)
    if mode == "REVIEW":
        print("已记录真实失败原因，未自动重试、未切换 Provider；"
              "独立复核未完成，如实报告，不伪造结论。", file=sys.stderr)
        return None, int(getattr(exc, "exit_code", 1) or 1)
    print("已记录真实失败原因，未自动重试、未切换 Provider；"
          "认知不可用不阻断工程推进：主代理按现有判断继续，"
          "新增关键信息后可人工重新发起。", file=sys.stderr)
    if getattr(args, "json", False):
        _print({
            "schema": "copilot-cognition-cognitive-degraded/v1",
            "status": "unavailable",
            "action": "continue",
            "mode": mode,
            "provider": CC.PROVIDER,
            "model": last_model,
            "requested_model": requested,
            "actual_model": last_model,
            "error": error_code,
            "error_class": record.get("error_class"),
            "http_status": record.get("http_status"),
            "retry_after": record.get("retry_after"),
            "retry_after_raw": record.get("retry_after_raw"),
            "upstream_code": record.get("upstream_code"),
            "fallback_used": fallback_attempted,
            "fallback_denied": record.get("fallback_denied") or "",
            "fallback_skipped": record.get("fallback_skipped") or "",
            "fallback_exhausted": exhausted,
            "attempt_count": record.get("attempt_count"),
            "attempt_trail": trail,
            "latency_total_ms": total_ms,
            "detail": record.get("detail"),
            "materials_sha256": digest,
        })
    return None, 0


def _authorization_gate(state_path: str, mode: str, args, *,
                        obligation_id: str = "",
                        task_policy: str = "") -> dict:
    """Provider 请求前的最后一道授权检查（唯一网络边界，不可绕过）。

    判定由 `governance.authorize_cognition_call` 给出：用户意图的**禁止**优先，
    其次意图授权 / 未用尽的显式授权，否则拒绝。允许时消费一次显式授权；拒绝时
    只写授权台账的拒绝记录（不是一次调用尝试、不记为成功）。
    """
    state = G.load_state(state_path)
    obligation = SCH.find_obligation(state, obligation_id=obligation_id) \
        if obligation_id else None
    forced = bool(obligation and SCH.obligation_requires_primary(obligation))
    # 调度自动执行路径已经解析过有效策略并显式传入；**只有**这条路径的策略事实
    # 可以用来判“本次是否允许自动付费”。义务 argv 不带 `--cognition`，从它反推
    # 会得到任务默认值（advise），把 auto 误杀成未授权。手动路径的授权判定与
    # 策略无关（`authorize_cognition_call` 只对 auto-obligation 施加策略闸）。
    decision = G.authorize_cognition_call(
        state, mode, dispatch=_dispatch_label(args),
        obligation_id=obligation_id,
        task_policy=str(task_policy), forced=forced)
    if decision.get("recorded"):
        G.save_state(state_path, state)
    return decision


def _invoke_cognition_once(*, state_path: str, task_dir: str, prompt: str,
                     digest: str, mode: str, args, audit_log: str,
                     audit_subdir: str,
                     stage: str = "",
                     images: list[dict] | None = None,
                     model: str = "",
                     visual_review: dict | None = None,
                     obligation_id: str = "",
                     task_policy: str = "") -> tuple[dict | None, int]:
    """共享的一次调用路径：pending 恢复 → 一次认知调用（至多一次兜底）→ 落可恢复结果。

    返回 `(result, exit_code)`；result 为 None 表示失败且已打印真实原因。

    认知调用链：主模型一次请求；只有可明确归因的模型级/传输级故障才由备用模型
    接管一次（同一材料、同一问题、同一推理等级、零工具），任何时候都不会有第三次
    尝试、不切换 Provider、不修改默认模型。

    CONSULT / PLAN 是默认认知引擎（`THINK` 只是归一为 CONSULT 的历史别名）：
    失败时只记录并降级（返回 0），主代理按已有信息继续，认知不可用不构成工程
    阻断。REVIEW 是用户明确要求的独立结论：失败仍返回真实非零退出码，不伪造
    PASS。
    """
    recovered = False
    gate: dict = {}
    result = _load_pending_result(task_dir, digest, audit_subdir, prompt)
    if result is not None:
        recovered = True
        print("发现已取得、尚未登记完成的认知结果：直接恢复登记，"
              "不重复发起请求。", file=sys.stderr)
    else:
        # 授权判定只在“真的要发一次请求”之前执行：已取得的 pending 结果属于恢复
        # 登记（不产生新请求），不受本次授权影响。
        gate = _authorization_gate(state_path, mode, args,
                                   obligation_id=obligation_id,
                                   task_policy=task_policy)
        if not gate.get("allowed"):
            print(f"认知调用未执行（{gate.get('source')}）：{gate.get('reason')}",
                  file=sys.stderr)
            # REVIEW 是明确要求的独立结论：未执行就是失败（真实非零退出码）；
            # CONSULT / PLAN 属建议层，未授权只降级，不阻断工程推进。
            return None, (2 if mode == "REVIEW" else 0)
        requested = CC.resolve_model(model)
        chain = [requested]
        # REVIEW 的授权只覆盖“一次指定模型的正式复核”：默认不追加兜底出站，
        # 只有用户/操作者显式 `--allow-fallback` 才允许同一调用内的单次接管。
        no_fallback = bool(getattr(args, "no_fallback", False))
        if mode == "REVIEW" and not bool(getattr(args, "allow_fallback", False)):
            no_fallback = True
        candidate = "" if no_fallback else CC.fallback_model(requested)
        if candidate and candidate != requested:
            chain.append(candidate)
        # 授权事实随调用记录留档（成功与失败同一口径）：本次是哪个来源的授权
        # （意图 / 显式台账）、授权覆盖的模型，以及是否关闭了兜底。
        authorization = {
            "source": str(gate.get("source") or ""),
            "grant_id": str(gate.get("grant_id") or ""),
            "mode": str(gate.get("mode") or mode),
            "dispatch": str(gate.get("dispatch") or ""),
            "obligation_id": str(gate.get("obligation_id") or ""),
            "authorized_model": requested,
            "fallback_disabled": no_fallback,
        }
        result, code = _run_model_chain(
            state_path=state_path, prompt=prompt, digest=digest, mode=mode,
            args=args, audit_log=audit_log, stage=stage,
            images=images or None, chain=chain,
            fallback_disabled=no_fallback,
            authorization=authorization,
            visual_review=visual_review)
        if result is None:
            return None, code
        result["authorization"] = authorization
        # 远程已成功：先落一份可恢复结果，再写状态。状态/审计落盘失败时，
        # 下一次同材料调用直接恢复这份结果，不会再次付费。
        # pending 以 subject 摘要命名，必须显式保存该键；`materials_sha256`
        # 仍保留提示词文本摘要用于审计，两者不能混用。
        pending = {**result, "subject_sha256": digest}
        try:
            _write_atomic(
                _pending_result_path(task_dir, digest, audit_subdir),
                json.dumps(pending, ensure_ascii=False, sort_keys=True))
        except CLIError as exc:
            print(f"警告：无法写入待登记结果（不影响本次登记）：{exc}",
                  file=sys.stderr)
    result["recovered_from_pending"] = recovered
    return result, 0


def _cognition_channel_config(mode: str) -> dict:
    """认知各模式的少量差异（原始输出目录、文案与预检 schema）。

    记录、审计与互斥锁已统一：所有模式写入同一 `cognition_calls` 流、同一
    `cognition-audit.jsonl` 与同一 `.cognition.lock`，不再按模式复制一套通道。
    """
    if mode == "REVIEW":
        return {
            "subdir": "cognition-reviews",
            "label": "复核",
            "dry_run_schema": "copilot-cognition-review-dry-run/v1",
            "closed_note": "任务已收口；新复核需先由用户授权 reopen",
        }
    if mode == "PLAN":
        return {
            "subdir": "cognition-plans",
            "label": "方案规划",
            "dry_run_schema": "copilot-cognition-plan-dry-run/v1",
            "closed_note": "任务已收口；新的方案规划需先由用户授权 reopen",
        }
    return {
        "subdir": "cognition-consult",
        "label": "认知咨询",
        "dry_run_schema": "copilot-cognition-consult-dry-run/v1",
        "closed_note": "任务已收口；新的认知咨询需先由用户授权 reopen",
    }


# 手动（无义务）认知的 `--stage` → 生命周期窗口：材料模板与默认问题按窗口取，
# 与调度义务使用同一套模板，避免两套口径。
MANUAL_STAGE_EVENT = {
    "understanding": ("startup", "A"),
    "planning": ("plan-needed", "B"),
    "development": ("milestone", "C"),
    "stage": ("milestone", "C"),
    "closure": ("closure", "E"),
}


def _manual_stage_obligation(args, mode: str) -> dict | None:
    """手动认知给了 `--stage` 时，合成一个只用于生成材料的义务形状。

    它不写入调度、不产生义务、不影响 G1–G3；只是让“补做一次收口判断”这类手
    动调用不必先手写材料文件（材料的验证事实与收口准入仍由调用方同源计算）。
    """
    stage = str(getattr(args, "stage", "") or "").strip()
    if stage not in MANUAL_STAGE_EVENT:
        return None
    event, family = MANUAL_STAGE_EVENT[stage]
    return {
        "obligation_id": "",
        "event": event,
        "family": family,
        "mode": mode,
        "stage": stage,
        "level": "manual",
        "question": (str(getattr(args, "question", "") or "").strip()
                     or RP.question_for(event)),
        "reason": str(getattr(args, "reason", "") or "").strip(),
    }


def _cognition_list(args, state: dict, mode: str, cfg: dict) -> int:
    records = G.list_cognition_calls(state, mode=mode)
    if args.json:
        _print({"task_id": state.get("task_id"), "mode": mode,
                "cognition_calls": records})
    else:
        print(f"认知{cfg['label']}记录：{len(records)} 条")
        for item in records:
            detail = (f"verdict={item.get('verdict')}"
                      if mode == "REVIEW"
                      else f"mode={item.get('mode')}")
            print(f"- {G.cognition_call_id(item)} [{item.get('status')}] {detail} "
                  f"{item.get('created_at') or ''}")
    return 0


def _cognition_reuse_or_refuse(decision: dict, args, mode: str, cfg: dict, *,
                         state_path: str = "", model: str = "",
                         subject: str = "", stage: str = "",
                         record: bool = True) -> int | None:
    if decision["action"] == "refuse":
        raise CLIError(f"[{decision['code']}] {decision['note']}")
    if decision["action"] != "reuse":
        return None
    existing = decision["review"]
    reused_model = str(existing.get("model") or model)
    if record and state_path:
        # 复用命中只登记事实：它说明这次本可以不复用（=多一次付费），
        # 不证明结论正确，也不改变任务状态与门禁。
        try:
            G.record_cognition_reuse(state_path, mode=mode, model=reused_model,
                               model_key=CC.model_key(reused_model), subject=subject,
                               stage=stage,
                               requested_model=str(existing.get("requested_model")
                                                   or model))
        except Exception as exc:  # noqa: BLE001 — 观测失败不影响复用结果
            print(f"提示：复用命中未登记（{exc}）；本次仍未发起请求。",
                  file=sys.stderr)
    if args.json:
        _print(existing)
    else:
        detail = (f"verdict={existing.get('verdict')}" if mode == "REVIEW"
                  else f"mode={existing.get('mode')}")
        if reused_model and reused_model != model:
            # 防御性披露：正常路径下复用要求 requested_model 与 actual_model
            # 都与本次请求模型一致（兜底记录不复用），因此这里不应命中。
            detail += f" · 实际模型 {reused_model}（本次请求模型 {model}）"
        print(f"认知{cfg['label']}已完成：{G.cognition_call_id(existing)} {detail}")
        print(decision["note"])
    return 0


def _run_cognition_channel(args, mode: str, *,
                           task_policy: str = "") -> int:
    """认知两模式共用的一次调用路径；模式差异只在提示词、记录结构与失败语义。

    `task_policy` 只由调度自动执行路径传入：它是本次命令已解析的有效策略，避免
    授权边界在义务 argv 上重新解析出任务默认值。
    """
    path = _state_path(args)
    state = G.load_state(path)
    # 单次调用内复用证据摘要：收口准入在锁外预检、锁内复核都读同一份缓存。
    readiness_cache: dict = {}
    if G.is_legacy_state(state):
        raise CLIError("v1/v2 SOL 历史状态只读；请为新任务创建 v6+ 状态。")
    cfg = _cognition_channel_config(mode)
    if args.list:
        return _cognition_list(args, state, mode, cfg)
    # 模型在整条链路里只有一个值：请求、复用判定、退避查询与记录共用它。
    # 默认 SOL；显式选择（`COPILOT_COGNITION_MODEL`）在这里一次性固定。
    model = CC.resolve_model()
    model_slot = CC.model_key(model)
    obligation = None
    obligation_id = str(getattr(args, "obligation_id", "") or "").strip()
    if obligation_id:
        obligation = SCH.find_obligation(state, obligation_id=obligation_id)
        if obligation is None:
            raise CLIError(
                f"当前任务的调度义务中不存在 {obligation_id}；"
                "用 `cognition-schedule` 查看可执行义务。")
    site_mode = str(getattr(args, "site", "auto") or "auto").strip().lower()
    site_recall = bool(getattr(args, "site_recall", True))
    site_keywords = str(getattr(args, "site_keywords", "") or "")
    site_max_chars = getattr(args, "site_max_chars", None)
    # 任务账本（state/原始输出/审计）不属于工程现场：把它排除在现场摘要之外，
    # 否则每次调用都改写自己的账本，同一认知对象永远不会复用。
    site_exclude = [os.path.dirname(os.path.abspath(path))]
    site_meta: dict = {"site_applied": False, "site_status": "off",
                       "site_digest": "", "site_chars": 0}
    if not args.materials:
        manual = False
        if obligation is None:
            # 手动调用给了 --stage 时，材料同样可由状态确定性生成（收口窗口含完整
            # 最终验证准入）：否则补做一次收口判断得先手写材料，打印出来的补救
            # 命令就不可执行。没给 --stage 的手动调用仍要求 --materials。
            obligation = _manual_stage_obligation(args, mode)
            manual = obligation is not None
        if obligation is None:
            raise CLIError(
                {"REVIEW": "cognition-review", "PLAN": "cognition-plan"}.get(mode, "cognition-consult")
                + " 需要 --materials（或 --list）。")
        # 调度执行时材料由状态确定性生成：主代理不必先写材料文件，也不会因为
        # 懒于写材料而放弃一次真实调用。
        # 材料里的验证事实与收口准入同源：非收口窗口只给必要测试的验证状态
        # （便宜、不重算证据摘要），收口窗口给完整的最终验证准入。
        tests_ok, tests_source = G.test_verification_evidence(state)
        facts: dict = {"required_tests_completed": tests_ok,
                       "tests_source": tests_source}
        if str(obligation.get("family") or "") == "E" \
                or str(obligation.get("stage") or "") == "closure":
            facts = G.closure_readiness(state)
        materials = SCH.build_materials(state, obligation, readiness=facts,
                                        site=site_mode != "off",
                                        site_out=site_meta,
                                        site_exclude=site_exclude)
        if site_mode != "off":
            site_meta["site_applied"] = True
        print(f"材料：按{'阶段 ' + str(obligation.get('stage')) if manual else '调度义务 ' + obligation_id} 自动生成 "
              f"（{len(materials)} 字符）", file=sys.stderr)
    else:
        materials = _read_text(args.materials)
        if site_mode != "off":
            materials, site_meta = _compose_site(
                materials, state, recall=site_recall,
                keywords=site_keywords, max_chars=site_max_chars,
                exclude=site_exclude)
    materials, knowledge_meta = _compose_materials(
        materials, str(getattr(args, "knowledge_file", "") or ""))
    if not materials.strip():
        raise CLIError("材料为空。")
    question = str(getattr(args, "question", "") or "").strip()
    stage = str(getattr(args, "stage", "") or "").strip().lower()
    if obligation is not None:
        question = question or str(obligation.get("question") or "")
        stage = stage or str(obligation.get("stage") or "")
    task_dir = os.path.dirname(os.path.abspath(path))
    # 视觉准入先于取图：视觉判断没有像素证据时拒绝调用，而不是让纯文字
    # 结果冒充视觉评审。显式降级必须给理由，并记录 satisfied=false。
    visual = _visual_intent(state, question)
    image_paths = list(getattr(args, "image", None) or [])
    image_labels = list(getattr(args, "image_note", None) or [])
    if not image_paths and (bool(getattr(args, "image_auto", False))
                            or visual["required"]):
        auto_paths, auto_skipped = _auto_image_paths(
            materials, state, task_dir)
        image_paths = auto_paths
        visual["auto_image"] = {"enabled": True,
                                "attached": len(auto_paths),
                                "skipped": auto_skipped[:10]}
    if not image_paths and visual["required"]:
        downgrade_reason = str(getattr(args, "reason", "") or "").strip()
        if not (bool(getattr(args, "allow_text_visual", False))
                and downgrade_reason):
            raise CLIError(
                "[cognition_visual_images_required] 本次认知属于视觉判断"
                f"（信号：{'、'.join(visual['signals'])}），但没有任何图片："
                "文字材料不能代替像素证据。用 --image 指定关键截图，或让"
                "材料中的图片路径由 --image-auto 自动附加；确需文字咨询时"
                "显式加 --allow-text-visual --reason \"...\"，"
                "该调用不会被记为视觉评审。")
        visual["images_required"] = False
        visual["downgrade"] = {"allowed": True, "reason": downgrade_reason}
    try:
        images = CC.load_images(image_paths, labels=image_labels or None)
    except CC.CognitionUsageError as exc:
        # 取图发生在任何 HTTP 之前：仍然登记一条失败记录，留证“本次没有
        # 图片进入请求”，而不是静默退出让下游误以为只是没调用。
        G.record_cognition_call_failure(
            path, mode=mode, error_code=exc.code, detail=str(exc.detail),
            materials_sha256=CC.review_digest(materials),
            model=model, provider=CC.PROVIDER,
            obligation_id=obligation_id, dispatch=_dispatch_label(args),
            stage=stage, request_attempted=False, send_observed="not_attempted",
            image_delivery=CC.image_delivery(
                None, None, failure={"stage": "preflight",
                                     "code": exc.code,
                                     "detail": str(exc.detail)[:300],
                                     "path_registered": len(image_paths)}),
            visual_review=visual)
        raise CLIError(f"[{exc.code}] {exc.detail}") from None
    visual["image_count"] = len(images)
    materials = _compose_image_block(materials, images)
    if mode in ("CONSULT", "PLAN"):
        stage = CC.normalize_stage(stage, mode=mode)
        # 收口阶段的准入先于其它参数校验：材料与问题都齐也不能拿未完成的最终
        # 验证去问收口问题。锁内会用同一份缓存复核一次，避免重复重读证据文件。
        if mode == "CONSULT" and stage == "closure":
            early = G.closure_readiness(state, cache=readiness_cache)
            if not early.get("ready"):
                raise CLIError(
                    "最终工程验证尚未完成，不能执行收口 CONSULT："
                    + "；".join(G.closure_blockers_text(early))
                    + "。先完成必要测试、证据登记与条件核销。")
        if not question:
            raise CLIError(
                f"认知{mode} 需要 --question：必须写明本次真正需要判断的事项；"
                "没有明确问题时不要调用认知。")

    def prepare(current: dict) -> tuple[str, str, str, dict]:
        # 各模式共用同一上下文构造：合同、完成条件、工作项与证据登记自动注入，
        # 主代理只需提供本次增量的材料与具体问题。
        prompt_text = CC.build_prompt(current, materials, mode=mode,
                                      question=question, stage=stage,
                                      model=model)
        subject = CC.review_subject_sha256(
            current, materials, mode=mode, question=question, stage=stage,
            model=model)
        # 上限口径与真实调用一致（认知模式比 REVIEW 更紧）：超限拒绝而非截断。
        limit = CC.MATERIALS_LIMITS[mode]
        if len(prompt_text) > CC.MATERIALS_WARN[mode]:
            print(f"提示：材料 {len(prompt_text)} 字符，较大；"
                  f"上限 {limit}，超限会拒绝而不是静默截断。",
                  file=sys.stderr)
        context = CC.review_digest(prompt_text)
        decision = CC.single_round_decision(
            current, subject, force=bool(args.force),
            reason=args.reason, trigger=args.trigger,
            records_key="cognition_calls", mode=mode, model=model)
        return prompt_text, subject, context, decision

    if args.dry_run:
        prompt, digest, _context, decision = prepare(state)
        outcome = _cognition_reuse_or_refuse(
            decision, args, mode, cfg, state_path=path, model=model,
            subject=digest, stage=stage, record=False)
        if outcome is not None:
            return outcome
        payload = CC.build_payload(
            prompt, mode=mode, max_output_tokens=args.max_output_tokens,
            images=images)
        info = {
            "schema": cfg["dry_run_schema"],
            "mode": mode,
            "provider": CC.PROVIDER,
            "model": model,
            "model_key": model_slot,
            "reasoning_effort": payload["reasoning"]["effort"],
            "endpoint": CC.resolve_base_url() + CC.ENDPOINT,
            "materials_sha256": digest,
            "materials_chars": len(prompt),
            "images": CC.image_public_metadata(images),
            "image_count": len(images),
            "images_sha256": CC.images_digest(images),
            "input_type": "content_blocks" if images else "text",
            "image_delivery_preflight": CC.verify_payload_images(payload, images),
            "visual_review": visual,
            "question": question,
            "stage": stage,
            # 缓存/复用口径：这些成分变化即不再复用旧结论。
            "prompt_version": CC.PROMPT_VERSION,
            "cache_key_components": ["prompt_version", "task_id", "provider",
                                     "model", "reasoning_effort", "goal",
                                     "contract", "criteria", "evidence_digest",
                                     "materials", "mode", "question", "stage"],
            "evidence_digest": CC.evidence_digest(state),
            "evidence_entries": len(state.get("evidence") or []),
            "action_entries": len(state.get("actions") or []),
            "knowledge_file": knowledge_meta.get("knowledge_file") or "",
            "knowledge_block_sha256": knowledge_meta.get(
                "knowledge_block_sha256") or "",
            "knowledge_entries": knowledge_meta.get("knowledge_entries") or 0,
            "site_mode": site_mode,
            "site_status": site_meta.get("site_status") or "",
            "site_digest": site_meta.get("site_digest") or "",
            "site_chars": site_meta.get("site_chars") or 0,
            "zero_tool": True,
            "payload_keys": sorted(payload),
            "tool_keys_present": [key for key in payload
                                  if key in CC.TOOL_KEYS],
            "unsupported_params_present": [
                key for key in payload if key in CC.UNSUPPORTED_PARAMS],
            "max_output_tokens": payload.get("max_output_tokens"),
        }
        if args.json:
            _print(info)
        else:
            print(f"认知{mode} 预检：model={info['model']} "
                  f"effort={info['reasoning_effort']} "
                  f"materials={info['materials_chars']} 字符 sha={digest[:16]}…")
            if info["image_count"]:
                print(f"图像材料：{info['image_count']} 张 "
                      f"（{info['input_type']}），"
                      f"images_sha={info['images_sha256'][:16]}…")
            print(f"共享上下文：提示词 {info['prompt_version']}，"
                  f"证据 {info['evidence_entries']} 条，"
                  f"工作项 {info['action_entries']} 个")
            print("零工具：请求体不含 tools/functions；tool_choice=none")
        return 0

    # 跨进程互斥：同一任务只允许一个认知调用走“检查—调用—登记”临界区，
    # 避免并发进程在完成记录写入前各自发起一次付费请求（三模式共用一把锁）。
    # 生命周期命令使用 `--lock-timeout` 有界等待：拿不到锁说明另一个调用正在
    # 进行，本次放弃执行（义务保持待执行），而不是阻塞工程命令。
    with G.task_lock(task_dir, ".cognition.lock",
                     timeout=getattr(args, "lock_timeout", None)):
        state = G.load_state(path)
        # 收口阶段（E 窗口）的唯一执行前提：最终工程验证真的完成，且待执行义务
        # 对应的就是当前这份验证摘要。两条都不满足时不得付费调用，也不把旧摘要
        # 的结论当成新结果的结论。
        final_digest = ""
        if mode == "CONSULT" and stage == "closure":
            readiness = G.closure_readiness(state, cache=readiness_cache)
            if not readiness.get("ready"):
                raise CLIError(
                    "最终工程验证尚未完成，不能执行收口 CONSULT："
                    + "；".join(G.closure_blockers_text(readiness))
                    + "。先完成必要测试、证据登记与条件核销。")
            final_digest = str(readiness.get("digest") or "")
            expected = str((obligation or {}).get("instance") or "")
            if expected and expected != final_digest:
                raise CLIError(
                    f"调度义务 {obligation_id} 对应的最终验证摘要已变化"
                    f"（义务 {expected} / 当前 {final_digest}）：旧摘要的判断不能"
                    "覆盖新结果；重新执行生命周期命令以刷新义务后再调用。")
        prompt, digest, context_sha, decision = prepare(state)
        outcome = _cognition_reuse_or_refuse(
            decision, args, mode, cfg, state_path=path, model=model,
            subject=digest, stage=stage)
        if outcome is not None:
            if outcome == 0 and obligation is not None:
                # 同一认知对象已有有效结论：义务由复用满足，不再付费。评审优化
                # 义务只接受**模型身份与义务一致**的真实答复（唯一权威判定，
                # 与执行路径同一口径）：兜底降级、显式替代模型或无法定位原始
                # 调用（`subject-reuse`）都不核销。
                current = G.load_state(path)
                existing = decision.get("review") or {}
                genuine = RP.obligation_answer_is_primary(obligation, existing)
                if not genuine:
                    required_model = str(obligation.get("required_model") or "")
                    actual = str((existing or {}).get("actual_model") or "")
                    if isinstance(existing, dict) and (existing.get("fallback_used")
                                                      or (actual and actual != required_model)):
                        source = "degraded-fallback"
                    elif actual and required_model:
                        source = "model-mismatch"
                    elif not required_model:
                        source = "required-model-missing"
                    else:
                        source = "reuse-unverifiable"
                    G.resolve_cognition_obligation(
                        current, obligation_id, status="failed",
                        source=source,
                        call_id=(G.cognition_call_id(existing)
                                 if isinstance(existing, dict) else ""),
                        reason=("评审优化要求真实主模型答复（"
                                + (required_model or "-")
                                + "）；可复用的既有结论不满足模型身份条件（原因 "
                                + source + "），不核销该义务。"))
                else:
                    G.resolve_cognition_obligation(
                        current, obligation_id, status="satisfied", source="reuse",
                        call_id=(G.cognition_call_id(existing)
                                 if isinstance(existing, dict) else ""))
                G.save_state(path, current)
            return outcome
        if (state.get("closure") or {}).get("closed"):
            raise CLIError(cfg["closed_note"] + "（--list 仍可只读查看）。")
        # 已知上游要求等待时，手动路径也不发射注定失败的请求（复用判定在前：
        # 已有结论的复用不需要付费，不受窗口影响）。
        if getattr(args, "ignore_backoff", False):
            # 显式越过窗口是一次可审计的例外事实，不是新的默认行为。
            overridden = G.cognition_backoff_status(
                state, model=model_slot)
            if overridden.get("active"):
                G._history(state, "cognition_backoff_overridden", {
                    "mode": mode,
                    "model_key": model_slot,
                    "until": overridden.get("until"),
                    "remaining_seconds": overridden.get("remaining_seconds"),
                    "error_class": overridden.get("error_class"),
                })
                G.save_state(path, state)
        else:
            backoff = G.cognition_backoff_status(
                state, model=model_slot)
            if backoff.get("active"):
                raise CLIError(
                    f"认知调用被上游退避窗口推迟（模型 {model_slot}）："
                    f"{_backoff_text(backoff)}；"
                    "本次未发起请求，既有失败原因已记录。窗口关闭后重新执行即可；"
                    "确需立即重试（上游已确认恢复）时显式加 --ignore-backoff。")
        audit_log = args.audit_log or os.path.join(task_dir, "cognition-audit.jsonl")
        result, code = _invoke_cognition_once(
            state_path=path, task_dir=task_dir, prompt=prompt,
            digest=digest, mode=mode, args=args, audit_log=audit_log,
            audit_subdir=cfg["subdir"], stage=stage, images=images,
            model=model, visual_review=visual, obligation_id=obligation_id,
            task_policy=task_policy)
        if result is None:
            return code
        reply_text = result.pop("reply_text", "")
        result["reply_sha256"] = result.get("reply_sha256") or ""
        output_dir = args.output_dir or os.path.join(task_dir, cfg["subdir"])
        record_id = "SC" + secrets.token_hex(12)
        raw_path = ""
        raw_error = ""
        try:
            raw_path = _write_atomic(
                os.path.join(output_dir, f"{record_id}.raw.txt"),
                reply_text + "\n")
        except CLIError as exc:
            raw_error = str(exc)
            print(f"警告：原始输出写入失败（结构化结果仍登记）：{exc}",
                  file=sys.stderr)
        # 统一的调用记录：各模式共享同一状态流与同一字段口径；模式差异只在
        # 结果字段（REVIEW 的 findings / 认知模式的判断与方案结构）。
        # `complexity_signals` 是调用时刻的复杂度快照：后续判断“是否出现新的
        # 认知信号”只需要比较快照，不需要重新推理。
        complexity = RP.task_complexity(
            state,
            triggers=[str(t.get("name") or "")
                      for t in state.get("admission_triggers") or []
                      if isinstance(t, dict) and t.get("name")],
            workspace=str(state.get("workspace") or ""))
        # 视觉评审是否成立只看交付证据：有图 + payload 校验通过 + 上游返回
        # 成功响应。任一不成立都如实记 satisfied=false，不把文字结果当成
        # 视觉判断。
        delivery = result.get("image_delivery") or {}
        received = bool(((delivery.get("received_by_model") or {})
                         .get("confirmed")))
        visual["image_count"] = len(images)
        visual["satisfied"] = bool(images) and received
        if images and not visual["satisfied"]:
            visual["failure"] = str(visual.get("failure")
                                    or "image_delivery_unconfirmed")
            print("警告：图片未确认为随请求送达（payload 或响应证据不足）；"
                  "本次调用不构成视觉评审。", file=sys.stderr)
        record = {
            # 原始输出文件名与统一记录 ID 必须一致，审计才能按 call_id 直接定位。
            "call_id": record_id,
            "task_id": state.get("task_id") or "",
            "contract_sha256": state.get("contract_sha256") or "",
            "risk": state.get("risk") or "",
            "task_kind": str(state.get("task_kind") or RP.DEFAULT_TASK_KIND),
            "complexity": complexity["level"],
            "complexity_signals": complexity["signal_codes"],
            "tier": complexity.get("tier") or "",
            # 调用来源：调度义务自动执行 / 手动指定义务 / 手动咨询。统计口径要能
            # 区分三者，不能把“生成过命令/建议”当成真实调用。
            "dispatch": _dispatch_label(args),
            "obligation_id": obligation_id,
            # A/B/C/E 生命周期归因：手动调用可能没有义务（未知时留空）。
            "cognition_family": str((obligation or {}).get("family") or ""),
            "status": "completed",
            "mode": mode,
            "stage": stage if mode in ("CONSULT", "PLAN") else "",
            # 收口判断的身份：E 的去重与失效都以这份最终验证摘要为准。
            "final_verification_digest": final_digest,
            "question": question,
            "progress_digest": (RP.cognition_progress_key(state)
                                if mode in ("CONSULT", "PLAN") else ""),
            "prompt_version": CC.PROMPT_VERSION,
            "evidence_digest": CC.evidence_digest(state),
            "model": result["model"],
            # 请求模型与实际产出模型分开记录：Astra 兜底接管时两者不同，
            # 记录必须如实反映“谁答的”，也要保留“本来问的是谁”。
            "requested_model": result.get("requested_model") or result["model"],
            "actual_model": result.get("actual_model") or result["model"],
            "fallback_used": bool(result.get("fallback_used")),
            "fallback_reason": str(result.get("fallback_reason") or ""),
            # 授权事实（来源/授权模型/兜底是否关闭）：恢复登记没有新授权，留空。
            "authorization": result.get("authorization") or {},
            "primary_error": result.get("primary_error"),
            "fallback_error": result.get("fallback_error"),
            "attempt_count": int(result.get("attempt_count") or 1),
            "attempt_trail": result.get("attempt_trail") or [],
            "model_key": CC.model_key(result["model"]),
            "provider": result.get("provider") or CC.PROVIDER,
            "model_resolved": result.get("model_resolved"),
            "reasoning_effort": result.get("reasoning_effort"),
            "reasoning_mode": result.get("reasoning_mode"),
            "reasoning_resolved": result.get("reasoning_resolved"),
            "reasoning_verified": result.get("reasoning_verified"),
            "request_attempted": result.get("request_attempted"),
            "send_observed": result.get("send_observed", "unknown"),
            # 只保留路由摘要：不回显 userinfo、查询参数或凭据。
            "endpoint": CC.resolve_base_url() + CC.ENDPOINT,
            "materials_sha256": result["materials_sha256"],
            "context_sha256": context_sha,
            "materials_chars": result["materials_chars"],
            "knowledge_file": knowledge_meta.get("knowledge_file") or "",
            "knowledge_block_sha256": knowledge_meta.get(
                "knowledge_block_sha256") or "",
            "knowledge_entries": knowledge_meta.get("knowledge_entries") or 0,
            # 现场事实随材料一起进入复用键；这里只登记采集口径与摘要（不含路径）。
            "site_mode": site_mode,
            "site_status": site_meta.get("site_status") or "",
            "site_digest": site_meta.get("site_digest") or "",
            "site_chars": site_meta.get("site_chars") or 0,
            "images": result.get("images") or [],
            "image_count": result.get("image_count") or 0,
            "images_sha256": result.get("images_sha256") or "",
            # 三态交付证据：登记路径 / 请求实际附着 / 上游成功响应。
            "input_type": (result.get("input_type")
                           or ("content_blocks" if images else "text")),
            "image_delivery": delivery,
            "visual_review": visual,
            "request_sha256": result.get("request_sha256"),
            "request_id": result.get("request_id") or "",
            "trace_id": result.get("trace_id") or "",
            "response_id": result.get("response_id") or "",
            "reply_sha256": result.get("reply_sha256"),
            "reply_chars": result.get("reply_chars"),
            "reply_path": raw_path,
            "raw_write_error": raw_error,
            "usage": result.get("usage"),
            "usage_available": result.get("usage_available"),
            "usage_total": result.get("usage_total"),
            "latency_ms": result.get("latency_ms"),
            "latency_total_ms": result.get("latency_total_ms"),
            "summary": (result.get("summary")
                        or result.get("judgment") or ""),
            "unverified": result.get("unverified") or [],
            "audit_written": result.get("audit_written", True),
            "audit_error": result.get("audit_error") or "",
            "recovered_from_pending": result.get("recovered_from_pending", False),
            "zero_tool": True,
            "attempts": int(result.get("attempt_count") or 1),
            "completed_at": result.get("completed_at"),
        }
        if mode == "REVIEW":
            record.update({
                "schema": CC.REVIEW_SCHEMA,
                "verdict": result["verdict"],
                "findings": result.get("findings") or [],
                "findings_count": result.get("findings_count") or {},
                "materials_reviewed": result.get("materials_reviewed") or [],
                "verdict_adjusted": result.get("verdict_adjusted") or [],
            })
        else:
            record.update({
                "schema": CC.THINK_SCHEMA,
                "judgment": result.get("judgment") or "",
                "goal_understanding": result.get("goal_understanding") or "",
                "essence": result.get("essence") or "",
                "strategy": result.get("strategy") or "",
                "contradictions": result.get("contradictions") or [],
                "alternatives": result.get("alternatives") or [],
                "tradeoffs": result.get("tradeoffs") or [],
                "risks": result.get("risks") or [],
                "priority": result.get("priority") or [],
                "investigation": result.get("investigation") or [],
                "phase_goals": result.get("phase_goals") or [],
                "acceptance_focus": result.get("acceptance_focus") or [],
                "assumptions": result.get("assumptions") or [],
                "omissions": result.get("omissions") or [],
                "challenges": result.get("challenges") or [],
                "decisions": result.get("decisions") or [],
                "verify": result.get("verify") or [],
                "reconsult": result.get("reconsult") or [],
                "agenda": result.get("agenda") or [],
            })
        record = G.record_cognition_call(
            path, record, mode=mode, materials_sha256=digest,
            trigger=decision.get("trigger") or "",
            reason=decision.get("reason") or "",
            obligation_id=obligation_id)
        try:
            os.unlink(_pending_result_path(task_dir, digest, cfg["subdir"]))
        except OSError:
            pass
        record_id = G.cognition_call_id(record)
        if args.json:
            _print(record)
        elif mode == "REVIEW":
            counts = record.get("findings_count") or {}
            print(f"认知复核完成：{record_id} verdict={record['verdict']}")
            if record.get("fallback_used"):
                print(f"兜底：主模型 {record.get('requested_model')} 失败"
                      f"（{record.get('fallback_reason') or '-'}），"
                      f"由 {record.get('actual_model')} 接管；"
                      f"attempts={record.get('attempt_count')}")
            print("findings：" + "，".join(
                f"{key}={counts.get(key, 0)}"
                for key in ("blocking", "major", "minor", "info")))
            if record.get("unverified"):
                print(f"未验证事项：{len(record['unverified'])} 条（见结果 JSON）")
            print(f"原始输出：{raw_path or '(写入失败，见结构化结果)'}")
            if not record.get("audit_written", True):
                print("警告：审计日志写入失败；复核结果已登记，"
                      f"错误 {record.get('audit_error') or '-'}。", file=sys.stderr)
            print("说明：认知只提供建议；主代理核实、修复并用定向测试验证，"
                  "不自动发起第二轮复核。")
        else:
            label = cfg["label"]
            print(f"认知{mode}（{label}）完成：{record_id}"
                  + (f" stage={record.get('stage')}" if record.get("stage") else ""))
            if record.get("fallback_used"):
                print(f"兜底：主模型 {record.get('requested_model')} 失败"
                      f"（{record.get('fallback_reason') or '-'}），"
                      f"由 {record.get('actual_model')} 接管；"
                      f"attempts={record.get('attempt_count')}")
            print(f"核心判断：{record.get('judgment') or '(无)'}")
            if record.get("goal_understanding"):
                print(f"目标理解：{record['goal_understanding']}")
            if record.get("strategy"):
                print(f"推荐策略：{record['strategy']}")
            print("产出：" + "，".join([
                f"alternatives={len(record.get('alternatives') or [])}",
                f"tradeoffs={len(record.get('tradeoffs') or [])}",
                f"risks={len(record.get('risks') or [])}",
                f"priority={len(record.get('priority') or [])}",
                f"omissions={len(record.get('omissions') or [])}",
                f"challenges={len(record.get('challenges') or [])}",
                f"verify={len(record.get('verify') or [])}"]))
            if record.get("challenges"):
                print("方案挑战（advisory，不替代主代理判断）：")
                for item in record["challenges"]:
                    print(f"- {item}")
            if record.get("agenda"):
                print("议程（advisory，不是工作项）：")
                for item in record["agenda"]:
                    print(f"- [{item.get('kind')}] {item.get('text')}")
            if record.get("unverified"):
                print(f"未验证事项：{len(record['unverified'])} 条（见结果 JSON）")
            print(f"原始输出：{raw_path or '(写入失败，见结构化结果)'}")
            if not record.get("audit_written", True):
                print("警告：审计日志写入失败；认知结果已登记，"
                      f"错误 {record.get('audit_error') or '-'}。", file=sys.stderr)
            print("说明：认知只提供认知输入；是否采纳、如何实现与验证由主代理决定。"
                  f"采纳结论用 cognition-accept --call-id {record_id} 登记。")
        return 0


def cmd_cognition_review(args) -> int:
    """认知零工具单轮复核：材料 → 一次请求 → 结构化结果 → 建议性 findings。"""
    return _run_cognition_channel(args, "REVIEW")


def cmd_cognition_consult(args) -> int:
    """认知默认认知咨询：目标理解、问题本质、方案取舍与风险；失败只降级。"""
    return _run_cognition_channel(args, "CONSULT")


def cmd_cognition_plan(args) -> int:
    """认知方案规划：调查后比较方案、优先级与验收关注点；失败只降级。"""
    return _run_cognition_channel(args, "PLAN")


def cmd_cognition_accept(args) -> int:
    """回填主代理对认知建议的采纳结论（事实记录，不改变任务状态与门禁）。

    两种粒度共用同一入口：整次调用级 `--status`（历史口径）与逐条
    `--advice + --disposition`（可行动建议的完整处置链）。逐条处置要求
    实际修改证据与匹配验证证据，不接受“只声明已做”。
    """
    path = _state_path(args)
    advice_id = str(getattr(args, "advice", "") or "").strip()
    if advice_id:
        result = G.record_advice_disposition(
            path, args.call_id, advice_id,
            disposition=str(getattr(args, "disposition", "") or ""),
            decision=args.decision or "",
            not_done=str(getattr(args, "not_done", "") or ""),
            reason=args.reason or "",
            trigger=str(getattr(args, "trigger", "") or ""),
            evidence_refs=args.evidence_ref or [],
            verification_refs=getattr(args, "verification", None) or [],
            verification_status=str(
                getattr(args, "verification_status", "") or ""),
            outcome=str(getattr(args, "outcome", "") or ""),
            work_item_refs=getattr(args, "work_item_ref", None) or [],
            note=args.note or "")
        if args.json:
            _print(result)
            return 0
        entry = result["advice"]
        print(f"建议处置已登记：{result['call_id']} {entry['advice_id']}"
              f" → {result['status_label']}")
        print(f"建议原文：{result['text']}")
        if entry.get("decision"):
            print(f"实际做法：{entry['decision']}")
        if entry.get("not_done"):
            print(f"未做部分：{entry['not_done']}")
        if entry.get("reason"):
            print(f"理由：{entry['reason']}")
        if entry.get("trigger"):
            print(f"后续触发：{entry['trigger']}")
        print("证据关联：" + "，".join([
            "修改 " + ("、".join(entry.get("evidence_refs") or []) or "无"),
            "验证 " + ("、".join(entry.get("verification_refs") or []) or "无"),
            "工作项 " + ("、".join(entry.get("work_item_refs") or []) or "无")]))
        if result.get("verification_status"):
            outcome = str((entry.get("verification") or {}).get("outcome") or "")
            print(f"验证结论：{result['verification_label']}"
                  + (f"（{outcome}）" if outcome else ""))
        if result.get("pending"):
            print("仍待处置的建议（收口前必须逐条给出处置）："
                  + "、".join(result["pending"]))
            print(f"下一条：python3 -B {os.path.abspath(__file__)} "
                  f"cognition-accept --state {shlex.quote(os.path.abspath(path))} "
                  f"--call-id {result['call_id']} "
                  f"--advice {result['pending'][0]} --disposition <...>")
        else:
            print("本轮可行动建议已全部处置。")
        return 0
    if not str(getattr(args, "status", "") or ""):
        raise CLIError(
            "cognition-accept 需要 --status（整次采纳）或 "
            "--advice + --disposition（逐条处置）。")
    result = G.record_cognition_acceptance(
        path, args.call_id, status=args.status,
        note=args.note or "", reason=args.reason or "",
        decision=args.decision or "", rationale=args.rationale or "",
        delta=args.delta or "",
        evidence_refs=args.evidence_ref or [],
        source_refs=args.source_ref or [],
        work_item_refs=getattr(args, "work_item_ref", None) or [],
        evidence_note=args.evidence_note or "",
        decided_by=args.decided_by or "zcode",
        historical=bool(getattr(args, "historical", False)),
        reason_code=getattr(args, "reason_code", "") or "")
    entry = result["acceptance"]
    if result.get("duplicate"):
        print(f"重复执行：{result['call_id']} 已有相同记录（{entry.get('status')}），"
              "本次未写入、未追加历史。")
        if args.json:
            _print(result)
        return 0
    if entry.get("status") == "pending":
        print(f"历史复核已登记：{result['call_id']} 保留 pending"
              f"（原因码 {entry.get('reason_code') or '未分类'}）")
        print(f"原因：{entry.get('reason')}")
        print("说明：pending 只表示复核过、但任务记录无法证明采纳；"
              "不改变任务状态、结论与 G1–G3。")
        if args.json:
            _print(result)
        return 0
    if args.json:
        _print(result)
    else:
        print(f"认知采纳结论已登记：{result['call_id']} → {entry['status']}"
              + (f"（{entry['note']}）" if entry.get("note") else ""))
        print("记录：" + "，".join([
            f"实际决策={'有' if entry.get('decision') else '缺'}",
            f"理由={'有' if G.acceptance_rationale(entry) else '缺'}",
            f"差异={'有' if entry.get('delta') else '缺'}"]))
        resolution = entry.get("evidence_resolution") or {}
        print("证据关联：" + "，".join([
            "已登记 " + ("、".join(resolution.get("linked") or []) or "无"),
            "待核 " + ("、".join(resolution.get("unresolved") or []) or "无"),
            "已归档 " + ("、".join(resolution.get("archived") or []) or "无"),
            "来源定位 " + str(len(entry.get("source_refs") or [])) + " 条"]))
        if result["hints"]:
            print("提示（非阻断，不影响登记与任务推进）：")
            for hint in result["hints"]:
                print(f"- {hint}")
        work_items = entry.get("work_item_resolution") or {}
        print("工作项交叉引用（非因果/非完成证明）：" + "，".join([
            "已登记 " + ("、".join(work_items.get("linked") or []) or "无"),
            "待核 " + ("、".join(work_items.get("unresolved") or []) or "无")]))
        print("说明：这是主代理对建议的事实判断记录；不是用户授权，也不改变 G1–G3。")
        print("说明：采纳只表示接受该次成果，**不构成对这次调用的授权或事后追认**；"
              "未授权的调用仍按授权台账与历史记录保留。")
    return 0


def cmd_cognition_advice(args) -> int:
    """只读查看可行动建议与处置状态（不写状态，不改变任何门禁）。"""
    path = _state_path(args)
    state = G.load_state(path)
    call_id = str(getattr(args, "call_id", "") or "").strip()
    if call_id:
        view = G.advice_view(state, call_id)
        if args.json:
            _print(view)
            return 0
        print(f"调用 {view['call_id']} 的可行动建议：{len(view['advice'])} 条")
        for item in view["advice"]:
            print(f"- {item['advice_id']} [{item['kind']}] "
                  f"{item['status_label']}")
            print(f"  {item['text']}")
            if item.get("decision"):
                print(f"  实际做法：{item['decision']}")
            if item.get("not_done"):
                print(f"  未做部分：{item['not_done']}")
            if item.get("reason"):
                print(f"  理由：{item['reason']}")
            if item.get("trigger"):
                print(f"  后续触发：{item['trigger']}")
            refs = [ref for key in ("evidence_refs", "verification_refs")
                    for ref in item.get(key) or []]
            if refs:
                print(f"  证据：{'、'.join(refs)}")
        return 0
    rows = []
    for record in state.get("cognition_calls") or []:
        if not isinstance(record, dict):
            continue
        if str(record.get("status") or "") != "completed":
            continue
        if G.cognition_call_mode(record) not in ("CONSULT", "PLAN"):
            continue
        view = G.advice_view(state, G.cognition_call_id(record))
        for item in view["advice"]:
            rows.append({
                "call_id": view["call_id"],
                "created_at": str(record.get("created_at") or ""),
                "advice_id": item["advice_id"],
                "kind": item["kind"],
                "text": item["text"],
                "status": item["disposition"] or "pending",
                "status_label": item["status_label"],
            })
    pending = [item["advice_id"] for item in G.advice_pending(state)]
    if args.json:
        _print({"schema": "copilot-advice-list/v1",
                "tracking": G.advice_tracking_enabled(state),
                "advice": rows, "pending": pending,
                "total": len(rows), "disposed": len(rows) - len(pending)})
        return 0
    print(f"逐条建议处置：{'已启用' if G.advice_tracking_enabled(state) else '未启用'}"
          f"；建议 {len(rows)} 条，待处置 {len(pending)} 条")
    for row in rows:
        print(f"- {row['advice_id']} [{row['kind']}] {row['status_label']} "
              f"({row['call_id']}) {row['text'][:80]}")
    if not rows:
        print("当前没有可行动建议（strategy / priority / decisions）。")
    if not G.advice_tracking_enabled(state):
        print("说明：未启用逐条处置的任务不收口阻断；启用用 "
              "advice-tracking --enable --reason '...'。")
    return 0


def cmd_advice_tracking(args) -> int:
    """查看或为在建任务启用逐条建议处置（可审计的状态变更）。"""
    path = _state_path(args)
    state = G.load_state(path)
    if not getattr(args, "enable", False):
        pending = G.advice_pending(state)
        print(f"逐条建议处置：{'已启用' if G.advice_tracking_enabled(state) else '未启用'}"
              f"（{state.get('advice_tracking') or '-'}）；"
              f"待处置 {len(pending)} 条")
        for item in pending[:10]:
            print(f"- {item['advice_id']} [{item['kind']}] {item['text'][:80]}")
        return 0
    result = G.enable_advice_tracking(
        path, reason=args.reason, by=str(args.by or "zcode"))
    if args.json:
        _print(result)
        return 0
    if result.get("changed"):
        print(f"逐条建议处置已启用（{result.get('previous') or '无'} → "
              f"{result.get('version')}）；后续收口要求每条可行动建议都有处置。")
    else:
        print("逐条建议处置已处于启用状态；未重复写入。")
    pending = G.advice_pending(G.load_state(path))
    if pending:
        print(f"当前待处置建议 {len(pending)} 条；用 cognition-advice 查看。")
    return 0


def _cognition_schedule_view(state: dict, path: str) -> dict:
    """调度视图（只读）：义务清单、下一条可执行项与可直接执行的命令。"""
    due = SCH.due_obligations(state)
    rows = []
    for item in SCH.obligations(state):
        if not isinstance(item, dict):
            continue
        disposition = SCH.obligation_disposition(item, SCH.schedule_view(state))
        rows.append({
            "obligation_id": item.get("obligation_id"),
            "family": item.get("family"),
            "event": item.get("event"),
            "mode": item.get("mode"),
            "stage": item.get("stage"),
            "level": item.get("level"),
            "tier": item.get("tier"),
            "opened_by": item.get("opened_by"),
            "status": item.get("status"),
            "window": item.get("window"),
            "cycle": SCH.obligation_cycle(item),
            "missed": SCH.is_missed(item),
            "disposition": disposition["kind"],
            "disposition_reason": disposition["reason"],
            "source": item.get("source"),
            "call_id": item.get("call_id"),
            "opened_at": item.get("opened_at"),
            "closed_reason": item.get("closed_reason"),
            "skip_reason": item.get("skip_reason"),
            "failure": item.get("failure"),
            "deferrals": int(item.get("deferrals") or 0),
            "last_deferral_reason": item.get("last_deferral_reason") or "",
        })
    command = ""
    if due:
        command = "python3 -B " + shlex.join(
            [os.path.abspath(__file__)]
            + _obligation_argv(path, due[0],
                               round_two=_obligation_round_two(state, due[0])))
    return {"schema": SCH.SCHEDULE_SCHEMA, "summary": SCH.summary(state),
            "obligations": rows,
            "next": (due[0].get("obligation_id") if due else ""),
            "command": command,
            # 上游退避窗口是调度事实而不是门禁：只读展示，到期自动失效。
            # 只显示当前默认模型的窗口；其它模型的窗口不互相牵连。
            "backoff": G.cognition_backoff_status(state, model=CC.model_key())}


def cmd_cognition_policy(args) -> int:
    """查看或设置**任务级**认知调度策略（唯一持久化入口）。

    与其它命令上的 `--cognition` 语义不同：这里的结果会写进任务状态，决定该任务
    后续所有生命周期命令的默认行为；因此必须给出 `--reason`，并记录操作者、
    时间、原策略与新策略。命令级覆盖只影响一次调用，不写任务级策略。
    """
    path = _state_path(args)
    if args.policy:
        state = G.set_cognition_policy(
            path, policy=args.policy, reason=args.reason,
            by=str(args.by or "zcode"))
        print(f"任务级认知策略已更新：{args.policy} → "
              f"{SCH.task_policy_value(state)}")
        # 策略变更后同步一次快照（只记录事实，不发起调用）：下一次生命周期命令
        # （drive / record / criterion 等）才按新策略真正消费待执行窗口。
        synced = G.sync_cognition_schedule(
            state, policy=str(SCH.task_policy_value(state) or ""),
            auto_execution=_auto_execution_allowed(), origin="cognition-policy")
        if synced.get("changes"):
            G.save_state(path, state)
    else:
        # 纯查看必须严格只读：历史任务不能因为“看一眼”被补字段或补义务。
        state = G.load_state(path)
    view = G.cognition_policy_view(state)
    if args.json:
        _print({"schema": "copilot-cognition-policy/v1",
                "cognition_policy": view,
                "summary": SCH.summary(state)})
        return 0
    value = view.get("value") or "（未设置：按命令默认决定）"
    print(f"任务级认知策略：{value}"
          f"（来源：{view.get('origin')} / {view.get('source')}）")
    if view.get("set_at"):
        print(f"设置时间：{view['set_at']} · 操作者：{view.get('set_by') or '-'}")
    if view.get("previous"):
        print(f"原策略：{view['previous']}")
    if view.get("reason"):
        print(f"原因：{view['reason']}")
    summary = SCH.summary(state)
    print(f"调度义务：{summary['total']} 个（未闭合 {summary['pending']}，"
          f"漏调 {summary['missed']}）；命令级覆盖记录 "
          f"{summary.get('command_overrides', 0)} 条")
    print("说明：命令行的 --cognition 只影响当次命令；要改变整条任务的策略请用本命令。")
    return 0


def cmd_lifecycle_owner(args) -> int:
    """查看或设置任务的生命周期归属（`dot` / `zcode`）。

    `dot` 表示任务计划、推进与收口判断由 Dot 负责：机制不再自动派生 SOL
    PLAN/CONSULT 义务（这类窗口在架构上不适用），已打开的义务在收口时按
    “不适用”结算，不计漏调。用户明确要求的评审优化强制主模型义务不受影响。
    设置是持久化动作，必须给出 `--reason` 并写入历史；省略 `--owner` 只查看。
    """
    path = _state_path(args)
    if args.owner:
        state = G.set_lifecycle_owner(
            path, owner=args.owner, reason=args.reason,
            by=str(args.by or "zcode"))
        print(f"生命周期归属已更新：{args.owner}")
        # 归属变更后同步一次调度快照（只结算义务状态，不发起认知调用）：
        # dot 主导时已打开的 SOL PLAN/CONSULT 义务按“不适用”关闭。
        synced = G.sync_cognition_schedule(
            state, policy=str(SCH.task_policy_value(state) or ""),
            auto_execution=_auto_execution_allowed(), origin="lifecycle-owner")
        if synced.get("changes"):
            G.save_state(path, state)
        for change in synced.get("changes") or []:
            print(f"调度：{change}")
    else:
        state = G.load_state(path)
    owner = str(state.get("lifecycle_owner") or "") or "zcode（缺省）"
    if args.json:
        _print({"schema": "copilot-lifecycle-owner/v1",
                "task_id": state.get("task_id"),
                "lifecycle_owner": owner,
                "summary": SCH.summary(state)})
        return 0
    print(f"生命周期归属：{owner}")
    summary = SCH.summary(state)
    print(f"调度义务：{summary['total']} 个（未闭合 {summary['pending']}，"
          f"漏调 {summary['missed']}）")
    print("说明：dot 表示任务判断与推进由 Dot 负责，机制不再派生 SOL PLAN/CONSULT 义务。")
    return 0


def cmd_cognition_schedule(args) -> int:
    """认知生命周期调度：显示（或执行）当前应做的认知窗口。"""
    path = _state_path(args)
    state = G.load_state(path)
    advice = G.cognition_advice_summary(state)
    synced = G.sync_cognition_schedule(state, advice=advice,
                                 policy=str(_policy_resolution(args, state)["task_value"]),
                                 auto_execution=_auto_execution_allowed(),
                                 origin="cognition-schedule")
    if args.execute:
        # 显式执行：先落盘义务事实，再执行一个（有界），便于脚本按需推进。
        if synced["changes"]:
            G.save_state(path, state)
        due = SCH.due_obligations(state)
        if not due:
            print("认知调度：当前没有 recommended 级待执行义务。")
        else:
            _execute_obligation(path, due[0])
        state = G.load_state(path)
    view = _cognition_schedule_view(state, path)
    if args.json:
        _print({**view, "advice": advice})
        return 0
    summary = view["summary"]
    print(f"认知调度：义务 {summary['total']} 个"
          f"（未闭合 {summary['pending']}，漏调 {summary['missed']}，"
          f"周期 {summary['cycle']}）")
    for row in view["obligations"]:
        mark = ("漏调" if row["missed"]
                else row["status"] if row["window"] != "closed"
                else (row["disposition"] or row["status"]))
        extra = ""
        if row.get("call_id"):
            extra = f" call={row['call_id']}"
        elif row.get("disposition_reason"):
            extra = f"（{row['disposition_reason']}）"
        elif row.get("failure"):
            extra = f"（失败：{row['failure']}）"
        if row.get("deferrals"):
            extra += f" 未调度 {row['deferrals']} 次"
        print(f"- {row['obligation_id']} [{mark}] {row['family']}/{row['event']} "
              f"{row['mode']} {row['level']} tier={row['tier'] or '-'}"
              f" stage={row['stage'] or '-'}"
              f" cycle={row['cycle']}{extra}")
    if view["command"]:
        print("下一条可执行：" + str(view["next"]))
        print("可直接执行：" + view["command"])
    else:
        print("当前没有待执行的 recommended 级义务。")
    if (view.get("backoff") or {}).get("active"):
        print(f"上游退避窗口：{_backoff_text(view['backoff'])}，"
              "窗口内不发起新请求。")
    print("说明：调度义务是「应调用」的事实记录；认知仍是 advisory，不构成门禁。")
    return 0


def _iter_task_states(root: str) -> list[tuple[str, dict]]:
    tasks_dir = os.path.join(root, ".copilot-tasks")
    found: list[tuple[str, dict]] = []
    if not os.path.isdir(tasks_dir):
        return found
    for name in sorted(os.listdir(tasks_dir)):
        candidate = os.path.join(tasks_dir, name, "state.json")
        if not os.path.isfile(candidate):
            continue
        try:
            found.append((candidate, G.load_state(candidate)))
        except G.GovernanceError:
            continue
    return found


def cmd_cognition_authorization(args) -> int:
    """查看/登记/撤销模型调用授权（意图没有明确授权时的唯一显式入口）。

    授权只补“用户没说”的部分：用户原话里的禁止永远优先，台账不能把它改写成
    许可；一次授权按模式、按次数消费，不跨模式扩大。登记必须带用户原话
    （`--quote`），否则视为无法核实的授权，调用边界仍会拒绝。
    """
    path = _state_path(args)
    state = G.load_state(path)
    if args.revoke:
        row = G.revoke_cognition_grant(state, args.revoke, reason=args.reason)
        G.save_state(path, state)
        print(f"授权已撤销：{row['grant_id']}（{row['mode']}）")
        return 0
    if not str(args.mode or "").strip():
        summary = G.authorization_summary(state)
        if args.json:
            _print({"task_id": state.get("task_id"), **summary})
            return 0
        modes = summary["intent"]["modes"]
        print("意图授权方向："
              + "、".join(f"{mode}={value}" for mode, value in modes.items()))
        print("当前可调用："
              + "、".join(f"{mode}={'是' if row.get('allowed') else '否'}"
                          f"（{row.get('source') or '-'}）"
                          for mode, row in (summary.get("callable") or {}).items()))
        if summary["open_grants"]:
            for row in summary["open_grants"]:
                print(f"- 可用授权 {row['grant_id']} {row['mode']} "
                      f"{row['used']}/{row['count']}（{row['by']}，{row['granted_at']}）")
            print("  说明：余额只是台账事实；意图禁止或次数用尽时仍不可调用。")
        else:
            print("- 无未使用的显式授权")
        if summary["denials"]:
            print(f"累计拒绝 {summary['denials']} 次"
                  f"（当前环内可见 {summary['denials_recent']} 次）：")
            for row in summary["recent_denials"]:
                print(f"- {row.get('at')} {row.get('mode')} {row.get('source')}"
                      f"：{str(row.get('reason') or '')[:120]}")
        return 0
    grant = G.grant_cognition_authorization(
        state, args.mode, count=args.count, by=str(args.by or "user"),
        quote=args.quote, reason=args.reason)
    G.save_state(path, state)
    print(f"已登记显式授权 {grant['grant_id']}：{grant['mode']} "
          f"{grant['count']} 次（{grant['by']}）；调用边界消费后即失效。")
    print("提示：该授权只覆盖指定模式与次数；用户原话里的禁止仍优先。")
    return 0


def cmd_cognition_stats(args) -> int:
    """认知调度覆盖率（显式分母）：建议/执行/复用/跳过/失败/漏调分开统计。"""
    if args.workspace:
        root = os.path.abspath(args.workspace)
        pairs = _iter_task_states(root)
        if not pairs:
            raise CLIError(f"{root} 下没有找到可读的任务状态（.copilot-tasks/*/state.json）。")
        scoped = [state for _path, state in pairs]
        scope = f"workspace:{root}"
    else:
        path = _state_path(args)
        scoped = [G.load_state(path)]
        scope = f"state:{os.path.abspath(path)}"
    result = SCH.stats(scoped, scope=scope)
    # 授权事实单独统计：被拒绝的调用既不是“成功”也不是“漏调”，必须可区分。
    result["authorization"] = G.authorization_stats(scoped)
    _print(result)
    return 0


def cmd_cognition_audit(args) -> int:
    """只读审计认知义务：状态、终态处置、责任方、解除条件、漏调口径。"""
    path = _state_path(args)
    state = G.load_state(path)
    audit = SCH.audit_summary(state)
    if args.json:
        _print({"task_id": state.get("task_id"), **audit})
        return 0
    print(f"任务 {state.get('task_id')} 认知义务审计：共 {audit['total']} 条"
          f"（未终结 {audit['open']}、未执行 {audit['unexecuted']}、"
          f"漏调 {audit['missed']}、无终态 {audit['dangling']}、"
          f"缺审计字段 {audit['missing_audit']}、"
          f"缺审计日志 {audit['calls_without_audit']}）")
    if audit["calls_without_audit"]:
        print("警告：以下调用有状态记录但审计日志写入失败（审计行缺失，不能当作"
              "已留痕）：" + "、".join(audit["audit_gap_call_ids"]))
    for row in audit["rows"]:
        label = row["disposition"] or ("未终结" if row["window"] == "open"
                                       else "无终态")
        line = (f"- {row['obligation_id']} {row['family']}/{row['event']}"
                f"（周期 {row['cycle']}）{row['status']}/{row['window']} → {label}")
        if row["missed"]:
            line += " · 计入漏调"
        print(line)
        if row["disposition_reason"]:
            print(f"    处置依据：{row['disposition_reason']}")
        if row["disposition"] in ("not-executed", "failed", "skipped"):
            print(f"    责任方：{row['responsible'] or '未记录'}；"
                  f"解除条件：{row['resolution_condition'] or '未记录'}")
        if row["window"] == "open":
            print("    未终结：先 cognition-schedule --execute 或按策略处置，"
                  "收口前必须有终态依据")
    if audit["dangling"]:
        print("警告：存在已关闭窗口但没有终态处置的义务；这是审计缺口，不能当作已解决。")
    return 0


def cmd_cognition_skip(args) -> int:
    """显式终止一条认知义务：用户批准放弃 / 真实外部阻塞 / 被新计划取代。

    这是 4.5 要求的合法终态入口：不能只把义务留在“非门禁、未执行”里，也不能
    靠改 status 假装完成。必须写清来源、依据与解除条件。
    """
    path = _state_path(args)
    kind = str(args.kind or "waiver")
    mapping = {
        "waiver": ("user-waived", "用户批准放弃"),
        "external": ("external-block", "真实外部阻塞"),
        "replaced": ("superseded-by-newer", "被新计划取代"),
    }
    source, label = mapping.get(kind, ("user-waived", "用户批准放弃"))
    by = str(getattr(args, "by", "") or "").strip().lower()
    if source == "user-waived":
        if by != "user":
            raise CLIError("用户批准放弃必须显式 --by user，并给出 --quote 用户原话。")
        if not str(getattr(args, "quote", "") or "").strip():
            raise CLIError("--by user 必须给出 --quote 用户授权放弃的原话。")
    reason = str(args.reason or "").strip()
    if not reason:
        raise CLIError("必须说明依据（--reason）。")
    state = G.load_state(path)
    record = G.resolve_cognition_obligation(
        state, args.obligation_id, status="skipped",
        source=source, reason=f"{label}：{reason}")
    if record is None:
        raise CLIError(f"当前任务不存在该义务：{args.obligation_id}")
    if source == "user-waived":
        record["authorization_quote"] = str(args.quote or "")[:1000]
        record["authorization_by"] = "user"
    record["terminal"] = "skipped"
    record["resolution_condition"] = reason[:500]
    G.save_state(path, state)
    disposition = SCH.obligation_disposition(record, SCH.schedule_view(state))
    print(f"{args.obligation_id} → skipped（{source}）：{reason}")
    print(f"处置：{disposition.get('kind')} · {disposition.get('reason')}")
    print("说明：这是认知义务的终态记录，不是工程完成证据，也不改变 G1–G3。")
    return 0


def cmd_agent_policy(args) -> int:
    """只读调度建议：主代理默认执行，Explore/general-purpose 按需。

    这是决策支持，不是调度器：不创建任务、不派发子代理、不设调用配额。
    """
    import agent_policy as AP

    decision = AP.dispatch_advice(
        needs_independent_context=bool(args.needs_independent_context),
        parallelizable=bool(args.parallel),
        independent_deliverable=bool(args.independent_deliverable),
        write_conflict=bool(args.write_conflict),
        saves_time=bool(args.saves_time),
        research_only=bool(args.research_only),
        subagent_unavailable=bool(args.subagent_unavailable),
    )
    decision["schema"] = "copilot-agent-dispatch-advice/v1"
    decision["note"] = (
        "建议而非门禁；主代理可按现场证据否决，但不得为“体现协作”强制调用子代理。"
        "内置 Explore 不注入 AGENTS.md，派发时必须提供项目背景与范围；"
        "general-purpose 拥有完整工具与 MCP，不能当作只读复核者。")
    if args.json:
        _print(decision)
    else:
        print(f"建议执行方：{decision['executor']}")
        print(f"理由：{decision['reason']}")
        for item in decision.get("prompt_requirements") or []:
            print(f"- {item}")
        print("说明：" + decision["note"])
    return 0


def _dot_ruling_binding(state: dict, request_id: str) -> dict:
    """把 Dot 裁定请求读成可核对的绑定（v10.0）。

    只做读取与事实提取，判定在 `governance._validate_dot_ruling` 里统一执行；
    读不到请求就当作“无法核对”，不降级成只看来源字符串。

    只读请求记录里的摘要还不够：记录是本地可写的，摘要本身不能证明回执
    确实存在过。这里重新读取已保存的回执原文并重算摘要（REVIEW F1），
    核对结果写进 `reply_verified`；核对不了就如实记为 False，由
    governance 失败关闭，不做“摘要看起来是 64 位”的降级判断。
    """
    request_id = str(request_id or "").strip()
    if not request_id:
        raise CLIError("--by dot 必须同时给出 --dot-request（Dot 裁定所在的 "
                       "Bridge 请求 id）")
    import dot_bridge as BRIDGE
    import dot_store as STORE
    root = STORE.dot_root(str(state.get("workspace") or "") or None)
    try:
        request = BRIDGE.load_request(root, request_id)
    except Exception as exc:  # noqa: BLE001 - 统一转成绑定缺失
        raise CLIError(f"找不到 Dot 裁定请求 {request_id}：{exc}") from exc
    recorded = request.get("recorded") or {}
    disposed = request.get("disposed") or {}
    reply = request.get("reply") or {}
    stored_sha = str(reply.get("sha256") or "")
    reply_path = str(reply.get("path") or "")
    reply_binding = reply.get("binding") or {}
    if reply_path and not os.path.isabs(reply_path):
        reply_path = os.path.join(BRIDGE.results_dir(root), reply_path)
    actual_sha = ""
    reply_problems: list[str] = []
    if not reply_path:
        reply_problems.append("请求没有保存回执原文路径")
    elif not os.path.exists(reply_path):
        reply_problems.append("回执原文已不存在")
    else:
        try:
            actual_sha = STORE.sha256_file(reply_path)
        except OSError as exc:
            reply_problems.append(f"回执原文读取失败：{exc}")
    if not reply_problems and actual_sha != stored_sha:
        reply_problems.append(
            f"回执原文摘要与记录不符（{actual_sha[:12]}… != {stored_sha[:12]}…）")
    return {
        "request_id": str(request.get("request_id") or ""),
        "kind": str(request.get("kind") or ""),
        "task_id": str(request.get("task_id") or ""),
        "state": str(request.get("state") or ""),
        "disposition": str(disposed.get("disposition")
                           or recorded.get("disposition") or ""),
        "reply_sha256": stored_sha,
        "reply_length": int(reply.get("length") or 0),
        "reply_path": reply_path,
        "reply_verified": not reply_problems,
        "reply_problems": reply_problems,
        "reply_binding_level": str(reply_binding.get("level") or ""),
        "recorded_at": str(recorded.get("at") or ""),
        "disposed_at": str(disposed.get("at") or ""),
        "source": "copilot-dot-request",
    }


def cmd_closure(args) -> int:
    path = _state_path(args)
    if not args.close:
        return cmd_closure_check(args)
    # 收口顺序：最终工程验证（G1–G3）→ 按需的收口认知判断 → 收口。
    # 认知没有 PASS 批准权，也不阻断收口：`cognition-accept` 只是可选的采纳
    # 审计记录，未登记采纳、甚至完全不调用认知，都不影响收口（见 P0-1）。
    state = G.load_state(path)
    cache: dict = {}
    gates = G.closure_check(state,
                            task_dir=os.path.dirname(os.path.abspath(path)),
                            cache=cache)
    if gates.get("passed"):
        # 收口前的统一准入：只有最终工程验证真的完成（工作项终态、条件核销、
        # 证据与必要测试齐备）才允许执行 E，也才允许直接收口。`--close` 因此
        # 不能绕过验证与 E 阶段调度。
        readiness = G.closure_readiness(state, cache=cache)
        if not readiness.get("ready"):
            print("最终工程验证尚未完成，不能收口：")
            for blocker in G.closure_blockers_text(readiness):
                print(f"- {blocker}")
            print("先补齐上述验证（测试执行结果、证据登记或条件核销），"
                  "再执行 closure --close；收口 CONSULT 会在验证完成后自动调度。")
            return 1
        step = _cognition_schedule_step(path, args, gates_passed=True,
                                        prefer_family="E", origin="closure",
                                        closure_ready=readiness, cache=cache)
        # 认知收口判断只是 advisory：采纳与否属于可选审计事实（accepted /
        # modified / rejected），不是工程验收的一部分。这里只提示，不等待。
        # 调度步返回的内存状态就是刚写入的事实，可直接复用；但它真执行了认知
        # 调用时，新记录由子进程写入磁盘，内存副本已过期，必须重读。
        fresh = step.get("state") if isinstance(step, dict) else None
        if not isinstance(fresh, dict) or step.get("executed"):
            fresh = G.load_state(path)
        # 采纳提示不能在这里打印命令：本命令紧接着写入 CLOSED，操作者拿回控制权
        # 时普通 `cognition-accept` 会被 `_assert_open` 拒绝（v9.18.0 实测
        # EXIT=2）。提示在收口成功后按**实际状态**给出可执行命令（见下）。
        stale = G.stale_closure_cognition(fresh)
        if stale:
            print("提醒（非阻断）：最新收口认知结论已不覆盖当前交付物"
                  f"（{stale['call_id']} 基于摘要 "
                  f"{stale['recorded_digest'][:12]}，当前为 "
                  f"{stale['current_digest'][:12]}）。")
            print("旧结论不能声称“当前版本经过独立复审”；若改动属于 P0/P1、"
                  "关键架构、数据或安全，建议按风险再执行一次收口认知判断：")
            print("  copilot_dispatch.py cognition-consult --state <state> "
                  "--stage closure --force --trigger new-evidence "
                  "--reason '最终验证摘要已变化'")
    resolution = _policy_resolution(args, state)
    deviation = {}
    # 偏差字段是一个整体：只给 --deviation-quote/--deviation-scope 而不给
    # --deviation 时，若静默忽略就成了“无保留 PASS”——这正是最危险的误读。
    # 任何偏差附属字段单独出现都拒绝，绝不把半个偏差收口成普通 PASS。
    deviation_extras = {
        "--deviation-accepted-by": str(
            getattr(args, "deviation_accepted_by", "") or "").strip(),
        "--deviation-quote": str(getattr(args, "deviation_quote", "") or "").strip(),
        "--deviation-scope": str(getattr(args, "deviation_scope", "") or "").strip(),
    }
    if str(getattr(args, "deviation", "") or "").strip():
        deviation = {
            "text": str(args.deviation or "").strip(),
            "accepted_by": deviation_extras["--deviation-accepted-by"],
            "quote": deviation_extras["--deviation-quote"],
            "scope": deviation_extras["--deviation-scope"],
        }
    else:
        stray = [name for name, value in deviation_extras.items() if value]
        if stray:
            raise CLIError("、".join(stray) + " 必须与 --deviation 同时使用："
                           "没有偏差说明就不存在偏差事实；只给附属字段会被"
                           "静默收口成无保留 PASS，因此拒绝。")
    dot_ruling = None
    if str(getattr(args, "dot_request", "") or "").strip():
        dot_ruling = _dot_ruling_binding(state, args.dot_request)
    closure = G.close_task(path, by=args.by, cache=cache,
                           dot_ruling=dot_ruling,
                           cognition_entry="closure-command",
                           # 任务级策略（不是本次命令的覆盖）：收口快照要解释
                           # “为什么这个窗口没被自动执行”，不能把单次 off 写进去。
                           cognition_policy=_task_policy(state),
                           cognition_auto=_auto_execution_allowed(),
                           # 本次命令的有效策略单独传递：只用于处置依据（如实
                           # 说明“这次收口为什么没执行”），不写任务级快照。
                           command_policy=str(resolution["override"]),
                           command_source=str(resolution["source"]),
                           deviation=deviation or None)
    quality = closure.get("quality") or {}
    if closure.get("verdict") == G.DEVIATION_VERDICT:
        record = closure.get("deviation") or {}
        print(f"任务已收口：verdict={closure['verdict']} "
              f"iteration={closure['iteration_id']} by={closure['closed_by']}")
        print(f"偏差：{str(record.get('text') or '')[:300]}")
        print(f"接受主体：{record.get('accepted_by')}"
              + (f"（原话：{str(record.get('quote') or '')[:160]}）"
                 if record.get("quote") else ""))
        print("说明：该结论不是无保留 PASS；已接受的偏差与历史授权偏差记录保持原样，"
              "接受不构成事后授权。")
    else:
        print(f"任务已收口：verdict={closure['verdict']} "
              f"iteration={closure['iteration_id']} by={closure['closed_by']}")
    # 认知不是门禁，但未执行窗口必须留下可见事实（不只藏在 state.json 里）。
    closed_state = G.load_state(path)
    for warning in G.cognition_schedule_warnings(closed_state):
        print(f"提醒（非阻断）：{warning}")
    # 采纳是可选审计事实：提示必须给**当前状态可执行**的命令。此刻任务已
    # CLOSED，普通登记会被拒绝，因此走既有的 `--historical` 历史回填通道。
    pending_acceptance = G.closure_acceptance_pending(closed_state)
    if pending_acceptance:
        print("提醒（非阻断）：收口阶段的认知判断尚未登记采纳：")
        print(f"- 调用：{pending_acceptance['call_id']}"
              f"（stage=closure，最终验证摘要 {pending_acceptance['digest']}）")
        print("可选：" + G.cognition_accept_command(
            closed_state, pending_acceptance["call_id"]))
        print("不登记采纳不影响收口，也不改变 G1–G3；任务已 CLOSED，"
              "该命令走历史回填通道（--historical）。")
    if quality.get("verdict") == "pass_with_warnings":
        print(f"质量结论：{str(quality.get('raw_verdict') or 'PASS_WITH_WARNINGS').upper()}"
              "（原始结论保留，不改写为 PASS；已接受 "
              f"{'、'.join(quality.get('accepted_ids') or []) or '无'}）")
    return 0


def cmd_reopen(args) -> int:
    G.reopen_task(_state_path(args), args.reason,
                  authorized_by=args.authorized_by)
    print("任务已重开；历史收口记录保留在 closure.reopen_history。")
    return _print_continuation(_state_path(args), args)


# ── 交付清单（只读） ──────────────────────────────────────────────────────
_HANDOFF_ARTIFACT_EXTS = frozenset({
    ".apk", ".aab", ".png", ".jpg", ".jpeg", ".webp", ".gif",
    ".log", ".txt", ".mp4", ".webm", ".har", ".trace", ".hprof",
})


def _git_read(cwd: str, *args: str) -> str | None:
    """只读执行 git 查询；禁用可选锁，失败返回 None（不抛异常、不写工作区）。

    `errors="replace"`：`git status -z` 原样输出路径字节，非 UTF-8 文件名在严格
    解码下会抛 UnicodeDecodeError 并让整个清单崩溃；替换字符只影响展示。
    """
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    try:
        proc = subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd,
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env)
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _parse_git_status(raw: str) -> list[dict]:
    """解析 `git status --porcelain=v1 -z`；重命名/复制记录的第二段是原路径。"""
    entries: list[dict] = []
    tokens = (raw or "").split("\0")
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        idx += 1
        if len(token) < 4:
            continue
        code, path = token[:2], token[3:]
        entry = {"code": code, "path": path}
        if code[0] in "RC" or code[1] in "RC":
            if idx < len(tokens) and tokens[idx]:
                entry["from"] = tokens[idx]
                idx += 1
        entries.append(entry)
    return entries


def _handoff_bucket(path: str, *, evidence: set[str], task_root: str) -> str:
    """把未跟踪文件归入可解释的类别；Copilot 只分类，不删除、不 ignore。"""
    if task_root and (path == task_root or path.startswith(task_root + "/")):
        return "治理记录（任务状态/证据；通常由忽略规则保留）"
    if path in evidence:
        return "任务证据（已登记；按证据链保留）"
    ext = os.path.splitext(path)[1].lower()
    if ext in _HANDOFF_ARTIFACT_EXTS:
        return "验收产物（截图/日志/安装包；确认是否交付或保留）"
    return "未分类（需 ZCode / 用户判断）"


def _resolve_handoff_cwd(state_dir: str) -> str:
    """优先使用任务所在仓库根目录；否则回落到当前目录。

    从任务目录本身开始向上探测，并用 `git rev-parse --show-toplevel` 判断——
    直接检查 `.git` 目录会漏掉 worktree/submodule（`.git` 是文件）以及状态文件
    直接放在仓库根的情况。
    """
    if state_dir:
        candidate = state_dir
        for _ in range(3):
            if not candidate:
                break
            top = (_git_read(candidate, "rev-parse", "--show-toplevel") or "").strip()
            if top:
                return top
            parent = os.path.dirname(candidate)
            if parent == candidate:
                break
            candidate = parent
    return os.getcwd()


def cmd_handoff(args) -> int:
    state = None
    state_path = os.path.abspath(args.state) if args.state else ""
    if state_path:
        state = G.load_state(state_path)
    task_dir = os.path.dirname(state_path) if state_path else ""
    cwd = os.path.abspath(args.cwd) if args.cwd else _resolve_handoff_cwd(task_dir)

    top = (_git_read(cwd, "rev-parse", "--show-toplevel") or "").strip()
    git_ok = bool(top)
    branch = head = upstream = divergence = ""
    entries: list[dict] = []
    if git_ok:
        branch = (_git_read(cwd, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
        head = (_git_read(cwd, "log", "-1", "--format=%h %s") or "").strip()
        upstream = (_git_read(
            cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name",
            "@{upstream}") or "").strip()
        divergence = (_git_read(
            cwd, "rev-list", "--left-right", "--count", "@{upstream}...HEAD")
            or "").strip()
        entries = _parse_git_status(
            _git_read(cwd, "status", "--porcelain=v1", "-z",
                      "--untracked-files=all") or "")

    staged, unstaged, untracked = [], [], []
    for entry in entries:
        code, path = entry["code"], entry["path"]
        if code == "??":
            untracked.append(entry)
            continue
        if code[0] != " ":
            staged.append(entry)
        if code[1] != " ":
            unstaged.append(entry)

    task_root = ""
    if task_dir and git_ok:
        relative = os.path.relpath(task_dir, top)
        if not relative.startswith(".."):
            task_root = relative.replace(os.sep, "/")
    evidence_paths: set[str] = set()
    evidence_warnings: list[str] = []
    missing_evidence: list[str] = []
    task_summary: dict = {}
    if isinstance(state, dict):
        for item in state.get("evidence") or []:
            hint = str(item.get("path_hint") or "")
            if not hint or hint == "<inline>":
                continue
            if git_ok:
                relative = os.path.relpath(hint, top)
                if not relative.startswith(".."):
                    evidence_paths.add(relative.replace(os.sep, "/"))
            # 已归档证据的文件被清理是正常收尾，不再报“缺失（需处理）”。
            if not item.get("dropped") and not os.path.exists(hint):
                missing_evidence.append(f"{item.get('id')}：{hint}")
        evidence_warnings = G.evidence_warnings(state)
        closed = bool((state.get("closure") or {}).get("closed"))
        task_summary = {
            "task_id": state.get("task_id"),
            "goal": str(state.get("goal") or "")[:200],
            "phase": "CLOSED" if closed else G.evaluate(state).get("phase"),
            "risk": state.get("risk"),
            "closed_by": (state.get("closure") or {}).get("closed_by"),
            "evidence_live": len([e for e in state.get("evidence") or []
                                  if not e.get("dropped")]),
            "evidence_dropped": len([e for e in state.get("evidence") or []
                                     if e.get("dropped")]),
        }

    buckets: dict[str, list[str]] = {}
    for entry in untracked:
        bucket = _handoff_bucket(entry["path"], evidence=evidence_paths,
                                 task_root=task_root)
        buckets.setdefault(bucket, []).append(entry["path"])

    behind = ahead = None
    if divergence:
        parts = divergence.split()
        if len(parts) == 2:
            behind, ahead = parts[0], parts[1]

    report = {
        "cwd": cwd,
        "repo": top.strip(),
        "git_available": git_ok,
        "branch": branch,
        "head": head,
        "upstream": upstream,
        "behind": behind,
        "ahead": ahead,
        "staged": [{"code": e["code"], "path": e["path"],
                    **({"from": e["from"]} if e.get("from") else {})}
                   for e in staged],
        "unstaged": [{"code": e["code"], "path": e["path"],
                      **({"from": e["from"]} if e.get("from") else {})}
                     for e in unstaged],
        "untracked": [{"path": e["path"],
                       "bucket": _handoff_bucket(e["path"], evidence=evidence_paths,
                                                 task_root=task_root)}
                      for e in untracked],
        "untracked_buckets": {name: sorted(paths) for name, paths in buckets.items()},
        "task": task_summary,
        "evidence_warnings": evidence_warnings,
        "missing_evidence_files": missing_evidence,
        "note": ("只读清单：Copilot 不提交、不删除、不改写 .gitignore；"
                 "已提交内容不在清单里，未列出的忽略项也不受影响。"),
    }

    if args.json:
        _print(report)
        return 0

    if git_ok:
        sync = ""
        if behind is not None and ahead is not None:
            sync = f"，落后上游 {behind} / 领先 {ahead}"
        print(f"## 工作区交付清单（只读）\n")
        print(f"- 仓库：{report['repo']}")
        print(f"- 分支：{branch}（HEAD {head}）{sync}")
        if upstream:
            print(f"- 上游：{upstream}")
        total = len(staged) + len(unstaged) + len(untracked)
        print(f"- 变更：已暂存 {len(staged)} / 未暂存 {len(unstaged)} / "
              f"未跟踪 {len(untracked)}（共 {total}）")
        for title, items in (("已暂存（下次提交会包含）", staged),
                             ("已修改未暂存", unstaged)):
            print(f"\n### {title}")
            if not items:
                print("- （无）")
            for entry in items:
                origin = f" ← {entry['from']}" if entry.get("from") else ""
                print(f"- `{entry['code']}` {entry['path']}{origin}")
        print("\n### 未跟踪文件（按类别）")
        if not buckets:
            print("- （无）")
        for name in sorted(buckets):
            print(f"- {name}：{len(buckets[name])} 项")
            for path in sorted(buckets[name])[:args.limit]:
                print(f"    - {path}")
            if len(buckets[name]) > args.limit:
                print(f"    - …（其余 {len(buckets[name]) - args.limit} 项省略）")
    else:
        print(f"## 工作区交付清单（只读）\n\n- 目录 {cwd} 不是可用 git 仓库，"
              "仅列出任务状态。")
    if task_summary:
        print(f"\n### 任务状态")
        print(f"- {task_summary['task_id']}：{task_summary['phase']} "
              f"（风险 {task_summary['risk']}，收口人 {task_summary['closed_by'] or '-'}）")
        print(f"- 目标：{task_summary['goal']}")
        print(f"- 证据：有效 {task_summary['evidence_live']} / "
              f"已归档 {task_summary['evidence_dropped']}")
    if missing_evidence:
        print("\n### 证据文件缺失（需处理）")
        for item in missing_evidence[:args.limit]:
            print(f"- {item}")
    if evidence_warnings:
        print("\n### 证据提醒（不阻断）")
        for item in evidence_warnings[:args.limit]:
            print(f"- {item}")
    print(f"\n{report['note']}")
    return 0

def cmd_contract(args) -> int:
    path = _state_path(args)
    state = G.load_state(path)
    if args.show:
        contract = state.get("contract") or {}
        print(f"合同指纹：{state.get('contract_sha256')}")
        print(f"条件状态：{contract.get('criteria_state')}")
        if state.get("workspace"):
            print(f"任务工作区：{state['workspace']}（{state.get('workspace_source') or 'unknown'}）")
        print("完成条件：")
        for criterion in contract.get("criteria") or []:
            refs = ", ".join(r.get("id") for r in criterion.get("evidence_refs") or [])
            print(f"- {criterion['criterion_id']} [{criterion['status']}] "
                  f"{criterion['description']}"
                  + (f" ← {refs}" if refs else ""))
        if contract.get("boundaries"):
            print("边界：")
            print(contract["boundaries"])
        return 0
    if not args.amend:
        raise CLIError("请指定 --show 或 --amend。")
    contract_text = (_read_text(args.contract_file)
                     if args.contract_file else "")
    criteria = _load_criteria(args.criteria_file) if args.criteria_file else None
    result = G.amend_contract(path, contract=contract_text, criteria=criteria,
                              contract_source=args.contract_file or "",
                              test_policy=_load_test_policy(args),
                              task_kind=args.task_kind or "",
                              triggers=args.trigger or [],
                              authorized_by=args.authorized_by or "",
                              authorization_note=args.authorization_note or "")
    print(f"合同已修订：criteria_sha256={result['criteria_sha256'][:16]}…")
    for criterion in result["criteria"]:
        print(f"- {criterion['criterion_id']} [{criterion['status']}] "
              f"{criterion['description']}")
    return _print_continuation(path, args)


def cmd_authorize_review(args) -> int:
    entry = G.authorize_formal_review(
        _state_path(args), authorized_by=args.authorized_by,
        reason=args.reason, scope=args.scope or "")
    print(f"已记录用户对正式 REVIEW 的授权：{entry['reason'][:120]}")
    print("授权只登记用户要求；正式 REVIEW 不是普通开发的强制门禁。")
    return 0


def cmd_formal_review(args) -> int:
    entry = G.record_formal_review(
        _state_path(args), verdict=args.verdict or "", summary=args.summary or "",
        review_ref=args.review_ref or "", reviewer=args.reviewer,
        amend=args.amend or "", supersedes=args.supersedes or "",
        reason=args.reason or "")
    if "amendment" in entry:
        amendment = entry["amendment"]
        print(f"正式 REVIEW amendment 已登记：{entry['review_id']} → "
              f"{amendment['amendment_id']}；原 {entry['verdict']} 结论未覆盖。")
        print(f"原因：{amendment['reason'][:160]}")
    elif entry.get("supersedes"):
        print(f"正式 REVIEW 新结论已登记：{entry['review_id']} → {entry['verdict']}")
        print(f"已关联 supersedes={entry['supersedes']}；旧记录原样保留。")
    else:
        print(f"正式 REVIEW 已登记：{entry['review_id']} → {entry['verdict']}")
    return 0


def cmd_legacy_status(args) -> int:
    if not (args.state or args.audit_log or args.ledger):
        raise CLIError("至少提供 --state / --audit-log / --ledger 之一。")
    data = G.legacy_status(args.state or "", args.audit_log or "",
                           args.ledger or "")
    if args.json:
        _print(data)
        return 0
    print("历史 SOL 通道（只读；v6 不再调用）")
    if data["state"]:
        item = data["state"]
        print(f"状态：{item['path']}")
        print(f"任务：{item.get('task_id')} · v{item.get('version')} · "
              f"backend={item.get('execution_backend')}")
        print(f"轮次：{len(item['rounds'])}；证据：{item['evidence_count']}；"
              f"工作项：{item['action_count']}")
        for round_ in item["rounds"]:
            print(f"- {round_.get('round_id')} verdict={round_.get('verdict')} "
                  f"call={round_.get('call_id')}")
        print(f"说明：{item['note']}")
    if data["audit"]:
        item = data["audit"]
        print(f"审计：{item['path']} requests={item['requests']} "
              f"results={item['results']} models={item['models']}")
        print(f"说明：{item['note']}")
    if data["ledger"]:
        item = data["ledger"]
        print(f"REVIEW 台账：{item['path']} rounds={len(item['rounds'])}")
        for round_ in item["rounds"]:
            print(f"- {round_.get('round_id')} verdict={round_.get('verdict')}")
        print(f"说明：{item['note']}")
    return 0


# ── 通用模型推理 CLI（不属于任务治理生命周期） ─────────────────────────────
def cmd_model_infer(args) -> int:
    """`copilot model infer`：stdin/文件输入，stdout 只输出一个 JSON 响应。"""
    if args.input_file:
        if args.input not in ("", "-"):
            raise CLIError("--input 与 --input-file 只能二选一。")
        try:
            with open(args.input_file, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError as exc:
            raise CLIError(f"无法读取请求文件：{exc}") from None
    else:
        if args.input not in ("", "-"):
            raise CLIError("--input 只接受 -（stdin）；文件请用 --input-file。")
        raw = sys.stdin.read()
    response = MI.infer(raw, audit_log=args.audit_log)
    print(json.dumps(response, ensure_ascii=False, sort_keys=True))
    if response.get("status") != "success":
        code = ((response.get("error") or {}).get("code") or "")
        print(f"model infer: status={response.get('status')}"
              + (f" error={code}" if code else ""), file=sys.stderr)
    return MI.exit_code(response)


# ── CLI ────────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="copilot_dispatch.py",
        description="Copilot 本地任务治理（认知调度默认 advise：只物化并打印命令，auto 才自动调用；每条命令最多 1 次建议性调用）")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    def _add_cognition_policy(parser, *, default: str = DEFAULT_POLICY) -> None:
        help_text = ("认知调用策略：auto（自动执行 1 条 recommended 义务）/ "
                     "advise（只给可执行命令，不调用）/ off（只记录义务，不调用）")
        parser.add_argument(
            "--cognition", dest="cognition", default="",
            metavar="MODE", help=help_text + "。")
        # 纯登记/报告命令默认 advise：记录事实不得隐式产生付费调用。
        parser.set_defaults(cognition_default=default)

    def _add_inline_evidence(parser) -> None:
        """回填与证据合并成一次调用：`record`/`criterion` 直接登记新证据。"""
        parser.add_argument("--file", default="",
                            help="内联登记文件证据（等价于 evidence --add --file）")
        parser.add_argument("--text", default=None,
                            help="内联登记文本证据（等价于 evidence --add --text）")
        parser.add_argument("--capture-cmd", default="",
                            help="内联执行命令并采集输出为证据（等价于 evidence --add "
                                 "--capture-cmd）")
        parser.add_argument("--kind", default="", help="内联证据类型；默认 file/text")
        parser.add_argument("--note", default="", help="内联证据备注")
        parser.add_argument("--evidence-id", default="",
                            help="内联证据 id；省略则自动取下一个 E 编号")

    p = sub.add_parser("start", help="创建任务合同与状态")
    p.add_argument("--state", required=True)
    p.add_argument("--goal", required=True)
    p.add_argument("--intent", default="",
                   help="用户原始任务意图（原文或等价摘要）：认知分级的第一输入；"
                        "省略时按目标与合同分类，无法可靠分类时至少 T1")
    p.add_argument("--intent-file", default="", help="用户原始意图文本文件")
    p.add_argument("--contract-file", default="", help="合同 Markdown；`## 完成条件` 列表")
    p.add_argument("--criteria-file", default="", help="条件 JSON 数组或逐行文本")
    p.add_argument("--test-policy", default="",
                   help="合同测试策略 JSON（required/commands/report/artifacts/require_*）")
    p.add_argument("--test-policy-file", default="",
                   help="合同测试策略 JSON 文件")
    p.add_argument("--risk", default="medium", choices=G.RISKS,
                   help="low/medium/high 决定认知复杂度：high 在启动/规划窗口给出"
                        "CONSULT 准入建议（advisory）；REVIEW 只在用户明确要求时执行")
    p.add_argument("--backend", default="legacy", choices=G.BACKENDS)
    p.add_argument("--task-id", default="")
    p.add_argument("--task-kind", default="",
                   choices=sorted(RP.TASK_KINDS),
                   help="任务类型；省略按 standard（非简单，默认进入认知流程）；"
                        "trivial/mechanical/docs/format 明确声明才跳过")
    p.add_argument("--trigger", action="append", default=[],
                   help="声明触发因素（可多次）：new-evidence/new-risk/scope-changed 等")
    opt = p.add_mutually_exclusive_group()
    opt.add_argument("--review-opt", dest="review_opt", action="store_true",
                     default=None,
                     help="显式标记为评审优化任务：不受 T0–T3 限制，至少一次真实"
                          "主模型 CONSULT/PLAN（兜底降级不算）")
    opt.add_argument("--no-review-opt", dest="review_opt", action="store_false",
                     help="显式关闭评审优化识别（压掉文本误判）")
    p.add_argument("--mode", default="")
    p.add_argument("--note", default="")
    p.add_argument("--lifecycle-owner", dest="lifecycle_owner", default="",
                   choices=["", "dot", "zcode"],
                   help="任务生命周期归属：dot 表示任务判断与推进由 Dot 负责，"
                        "机制不再自动派生 SOL PLAN/CONSULT 义务；省略为 zcode/无归属")
    p.add_argument("--workspace", default="",
                   help="任务实际 git 工作区；省略时取状态文件所在目录的 git 根")
    p.set_defaults(func=cmd_start)
    _add_cognition_policy(p)

    p = sub.add_parser("intent", help="登记用户原始任务意图（缺口补录，默认不可覆盖）")
    p.add_argument("--state", required=True)
    p.add_argument("--text", default="", help="用户原始要求的原文或等价摘要")
    p.add_argument("--file", default="", help="原始意图文本文件")
    p.add_argument("--replace", action="store_true",
                   help="显式更正已登记的意图（旧值指纹写入历史）")
    p.set_defaults(func=cmd_intent)

    p = sub.add_parser("plan", help="登记 ZCode 本地计划（JSON）")
    p.add_argument("--state", required=True)
    p.add_argument("--plan", default="", help="计划 JSON 路径；默认读 stdin")
    p.add_argument("--source", default="zcode")
    p.set_defaults(func=cmd_plan)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    # `brief`/`render` 曾是 `next` 的同义别名，没有任何调用者或外部契约；
    # v9.10.0 收敛为 `status`（渲染视图）与 `next`（只看下一步）。
    for name in ("next", "status"):
        p = sub.add_parser(name, help="查看阶段、工作项、G1–G3 与下一步")
        p.add_argument("--state", required=True)
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=cmd_next)

    p = sub.add_parser("record", help="回填工作项状态与证据")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--status", required=True, choices=G.STATUSES)
    p.add_argument("--result", default="")
    p.add_argument("--evidence", action="append", default=[],
                   help="已登记证据 id（逗号分隔或重复传入）")
    _add_inline_evidence(p)
    p.set_defaults(func=cmd_record)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("rerun", help="把已终结工作项重开为 pending（修复后重新验证）")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_rerun)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("criterion", help="核销完成条件")
    p.add_argument("--state", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--status", required=True, choices=G.CRITERION_STATUSES)
    p.add_argument("--evidence", action="append", default=[],
                   help="已登记证据 id（逗号分隔或重复传入；默认追加到既有引用）")
    p.add_argument("--replace-evidence", action="store_true",
                   help="用本次引用整体替换既有引用（默认是追加并按 id 去重）")
    _add_inline_evidence(p)
    p.set_defaults(func=cmd_criterion)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("judgment", help="记录 ZCode 自我判断（仅审计）")
    p.add_argument("--state", required=True)
    p.add_argument("--status", required=True, choices=G.VERDICTS)
    p.add_argument("--summary", required=True)
    p.add_argument("--evidence", action="append", default=[])
    p.set_defaults(func=cmd_judgment)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("evidence", help="登记 / 归档 / 列出证据")
    p.add_argument("--state", required=True)
    p.add_argument("--add", action="store_true")
    p.add_argument("--drop", action="store_true")
    p.add_argument("--list", action="store_true")
    p.add_argument("--next-id", action="store_true")
    p.add_argument("--batch", default="",
                   help="从 JSON 批量登记多条证据（一次加载、一次保存；"
                        "任一条失败则整批不写入）")
    p.add_argument("--id", default="")
    p.add_argument("--file", default="")
    p.add_argument("--text", default=None)
    p.add_argument("--capture-cmd", default="",
                   help="经 bridge_evidence 采集命令输出（脱敏/截断/清单）")
    p.add_argument("--kind", default="")
    p.add_argument("--review-artifact", action="store_true",
                   help="标记为 POST_PASS_REVIEW 自身的请求/回复记录：仍是有效证据，"
                        "但不参与材料绑定（否则登记审查证据会作废它自己的审查）")
    p.add_argument("--note", default="")
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_evidence)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("report", help="登记执行报告或接入 verify 质量报告")
    p.add_argument("--state", required=True)
    p.add_argument("--summary", default="",
                   help="执行报告摘要；单独使用或与 --verify-report 同用")
    p.add_argument("--verify-report", default="",
                   help="verify 结构化质量报告文件；PWW 自动登记用户接受条件")
    p.add_argument("--workspace", default="",
                   help="代码类质量报告的实际工作区；纯文档报告可省略")
    p.add_argument("--blocked", action="store_true")
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_report)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("accept", help="登记用户对 PWW 的明确接受")
    p.add_argument("--state", required=True)
    p.add_argument("--report", default="", help="质量报告 report_id；仅一份时可省略")
    p.add_argument("--accept", action="append", default=[],
                   help="用户接受的 W/R id，逗号分隔或重复传入")
    p.add_argument("--by", required=True,
                   help="必须是 user；执行方/子代理/verify 不得代为接受")
    p.add_argument("--quote", required=True,
                   help="用户接受的原话（原样记录，不能只写调用方结论）")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_accept)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("quality", help="查看质量结论与 PWW 接受状态")
    p.add_argument("--state", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_quality)

    p = sub.add_parser("decide", help="记录用户/任务决策")
    p.add_argument("--state", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--source", default="user")
    p.set_defaults(func=cmd_decide)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("block", help="记录真实阻塞（缺少授权/决策/资源/外部限制）")
    p.add_argument("--state", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--needs", required=True)
    p.add_argument("--work-item", action="append", default=[],
                   help="只阻塞指定工作项（可重复）；授权缺口默认用它")
    p.add_argument("--criterion", action="append", default=[],
                   help="同时卡住的完成条件（可重复）；避免该条件被反复派生")
    p.add_argument("--scope", choices=["task"], default="",
                   help="任务级阻塞；仅当目标/资源整体不可推进时使用")
    p.add_argument("--force", action="store_true",
                   help="仍存在可执行工作项时强制登记任务级阻塞（需先确认整体不可推进）")
    p.set_defaults(func=cmd_block)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("unblock", help="解除阻塞")
    p.add_argument("--state", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--block-id", default="",
                   help="存在多条未解除阻塞时必填，只解除指定 block")
    p.add_argument("--by", choices=["user", "zcode", "agent"], default="zcode",
                   help="解除方；只有用户授权解除时用 user，并须给出 --quote")
    p.add_argument("--quote", default="",
                   help="用户授权解除的原话（--by user 时必填）")
    p.add_argument("--from-input", default="",
                   help="用收件箱里的用户输入（U<n>）作为授权原话并标记已处置")
    p.set_defaults(func=cmd_unblock)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("input", help="查看/处置用户回合输入（授权承接的唯一落地入口）")
    p.add_argument("--state", required=True)
    p.add_argument("--show", default="", help="显示某条输入的完整原文与处置记录")
    p.add_argument("--consume", default="", help="处置某条输入（需配 --block-id 或 --auto）")
    p.add_argument("--dismiss", default="", help="标记输入与任务无关/不构成授权")
    p.add_argument("--block-id", action="append", default=[],
                   help="这条输入满足的阻塞（可重复）；只解除显式指定的阻塞")
    p.add_argument("--auto", action="store_true",
                   help="仅当输入与唯一/多个未解除阻塞的条件词命中时自动选 block")
    p.add_argument("--reason", default="", help="依据：用户原话满足了哪条 needs")
    p.add_argument("--quote", default="", help="授权原话（默认为输入原文）")
    p.add_argument("--by", default="user", choices=["user", "zcode", "agent"])
    p.set_defaults(func=cmd_input)

    p = sub.add_parser("closure-check", help="检查 G1–G3")
    p.add_argument("--state", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_closure_check)

    p = sub.add_parser("review-metrics",
                       help="统计真实复核轮次/重复 finding/无效信封等效率指标")
    p.add_argument("--state", required=True)
    p.add_argument("--json", action="store_true", help="输出 JSON（默认即为 JSON）")
    p.set_defaults(func=cmd_review_metrics)

    p = sub.add_parser("review-admission",
                       help="认知主动介入建议（只读；不是门禁、不写状态）")
    p.add_argument("--state", required=True)
    p.add_argument("--trigger", action="append", default=[],
                   help="实质风险触发因素（如 security/core-logic/data-integrity）")
    p.add_argument("--reason", default="", help="准入原因")
    p.add_argument("--user-request", action="store_true",
                   help="用户明确要求认知判断：建议一次 CONSULT 调用")
    p.add_argument("--review-request", action="store_true",
                   help="用户明确要求独立复核：建议一次 REVIEW（不由阶段或风险自动派生）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_review_admission)

    def _add_site_args(parser) -> None:
        """现场事实参数：三种认知模式的同一口径（现场随材料进入复用键）。"""
        parser.add_argument("--site", default="auto", choices=("auto", "off"),
                            help="现场事实：auto（默认）自动采集 Git 基线/改动内容摘要/"
                                 "证据一致性并入材料；off 关闭（离线或现场不可读时）")
        parser.add_argument("--site-recall", default=True,
                            action=argparse.BooleanOptionalAction,
                            help="现场采集中是否包含 Memory/Vault 有界召回（默认开；"
                                 "--no-site-recall 关闭）")
        parser.add_argument("--site-keywords", default="",
                            help="现场召回的显式关键词（| 分隔）；省略时从目标/材料抽取")
        parser.add_argument("--site-max-chars", type=int, default=None,
                            help="现场事实块字符上限（200–20000，默认 3000）")

    p = sub.add_parser(
        "cognition-review",
        help="认知零工具单轮独立复核（用户明确要求时）：一次调用、不自动重试")
    p.add_argument("--state", required=True)
    p.add_argument("--materials", default="",
                   help="主代理整理的审查材料文件（- 表示 stdin）；--list 时可省略")
    # 评审优化的强制 A 义务以 REVIEW 模式物化（v9.30.1），与手动 REVIEW 走同一
    # 通道：义务编号用于补齐材料/问题并把结果结算回该义务。
    p.add_argument("--obligation", dest="obligation_id", default="",
                   help="按调度义务执行（cognition-schedule 给出编号）：材料/问题/"
                        "阶段缺省时从义务补齐，并把结果结算到该义务")
    p.add_argument("--knowledge-file", default="",
                   help="知识交接 JSON（由 knowledge_handoff.py 校验）；摘录追加到 materials")
    _add_site_args(p)
    p.add_argument("--image", action="append", default=[],
                   help="真实图片材料（PNG/JPEG/WebP，可重复，最多 6 张）：作为 "
                        "Responses API input_image 提交；不做 OCR 或文字替代")
    p.add_argument("--image-note", action="append", default=[],
                   help="与 --image 一一对应的说明（页面/状态/档位/本次变化）")
    p.add_argument("--image-auto", action="store_true",
                   help="从材料中解析已存在的图片路径并自动附加（最多 6 张）；"
                        "视觉判断任务默认开启")
    p.add_argument("--allow-text-visual", action="store_true",
                   help="视觉判断任务确需文字咨询时显式降级（须配 --reason）；"
                        "该调用记录 visual_review.satisfied=false，不算视觉评审")
    p.add_argument("--reason", default="", help="再次复核的具体原因")
    p.add_argument("--trigger", default="",
                   choices=("", *sorted(CC.RETRY_TRIGGERS)),
                   help="再次复核的实质原因类型")
    p.add_argument("--force", action="store_true",
                   help="已有结论且材料不同时，允许按 --trigger/--reason 再调用一次")
    p.add_argument("--ignore-backoff", action="store_true",
                   help="忽略上游退避窗口强制发起请求（默认窗口内不发请求；"
                        "仅在上游已确认恢复时使用，仍然只发一次、不重试）")
    p.add_argument("--no-fallback", action="store_true",
                   help="禁止单次兜底接管（REVIEW 默认即为禁止；显式声明可审计）")
    p.add_argument("--allow-fallback", action="store_true",
                   help="REVIEW 显式允许同一调用内的一次兜底接管（默认禁止："
                        "授权只覆盖指定模型时，失败即结束、不追加出站请求）")
    p.add_argument("--dry-run", action="store_true",
                   help="只构建并校验请求（零工具/材料大小），不发请求、不写状态")
    p.add_argument("--list", action="store_true", help="只读列出生效的认知复核记录")
    p.add_argument("--json", action="store_true")
    # 与认知命令同一把锁、同一等待口径：显式调用默认一直等待，调度路径带上限。
    p.add_argument("--lock-timeout", type=float, default=None,
                   help="等待任务认知锁的秒数；省略则一直等待（手动调用）。"
                        "调度路径固定带上限（默认 "
                        f"{SCH.AUTO_LOCK_WAIT_S:g}s，COPILOT_COGNITION_LOCK_TIMEOUT 覆盖），"
                        "拿不到锁时义务保持待执行、不付费")
    p.add_argument("--timeout", type=float, default=CC.DEFAULT_TIMEOUT,
                   help="单次请求超时秒数（不重试）")
    p.add_argument("--max-output-tokens", type=int,
                   default=CC.DEFAULT_MAX_OUTPUT_TOKENS)
    p.add_argument("--audit-log", default="",
                   help="审计日志路径；默认任务目录 cognition-audit.jsonl（三模式共用）")
    p.add_argument("--output-dir", default="",
                   help="原始输出目录；默认任务目录 cognition-reviews/")
    p.set_defaults(func=cmd_cognition_review)

    def _add_cognition_args(parser, *, subdir: str) -> None:
        parser.add_argument("--state", required=True)
        parser.add_argument("--materials", default="",
                            help="主代理整理的材料文件（- 表示 stdin）；--list 时可省略；"
                                 "按 --obligation 调度执行时省略则从状态自动生成")
        parser.add_argument("--obligation", dest="obligation_id", default="",
                            help="按调度义务执行（cognition-schedule 给出编号）：材料/问题/"
                                 "阶段缺省时从义务补齐，并把结果结算到该义务")
        parser.add_argument("--lock-timeout", type=float, default=None,
                            help="等待任务认知锁的秒数；省略则一直等待（手动调用）。"
                                 "生命周期调度的自动路径固定带上限"
                                 f"（默认 {SCH.AUTO_LOCK_WAIT_S:g}s，"
                                 "COPILOT_COGNITION_LOCK_TIMEOUT 覆盖），拿不到锁时"
                                 "义务保持待执行、不付费")
        parser.add_argument("--knowledge-file", default="",
                            help="知识交接 JSON（由 knowledge_handoff.py 校验）；"
                                 "摘录追加到 materials")
        _add_site_args(parser)
        parser.add_argument("--image", action="append", default=[],
                            help="真实图片材料（PNG/JPEG/WebP，可重复，最多 6 张）："
                                 "作为 Responses API input_image 提交；"
                                 "不做 OCR 或文字替代")
        parser.add_argument("--image-note", action="append", default=[],
                            help="与 --image 一一对应的说明（页面/状态/档位/本次变化）")
        parser.add_argument("--image-auto", action="store_true",
                            help="从材料中解析已存在的图片路径并自动附加（最多 6 张）；"
                                 "视觉判断任务默认开启")
        parser.add_argument("--allow-text-visual", action="store_true",
                            help="视觉判断任务确需文字咨询时显式降级（须配 --reason）；"
                                 "该调用记录 visual_review.satisfied=false，"
                                 "不算视觉评审")
        parser.add_argument("--question", default="",
                            help="本次真正需要认知判断的事项（必填；越具体越好）")
        parser.add_argument("--stage", default="",
                            choices=("", *CC.COGNITION_STAGES),
                            help="生命周期阶段：understanding/planning/development/"
                                 "stage/closure；省略按模式默认")
        parser.add_argument("--reason", default="", help="再次调用的具体原因")
        parser.add_argument("--trigger", default="",
                            choices=("", *sorted(CC.RETRY_TRIGGERS)),
                            help="再次调用的实质原因类型")
        parser.add_argument("--force", action="store_true",
                            help="已有同模式结论且材料不同时，按 --trigger/--reason "
                                 "再调用一次（声明决策价值，不是次数上限）")
        parser.add_argument("--ignore-backoff", action="store_true",
                            help="忽略上游退避窗口强制发起请求（默认窗口内不发请求；"
                                 "仅在上游已确认恢复时使用，仍然只发一次、不重试）")
        parser.add_argument("--no-fallback", action="store_true",
                            help="禁止单次兜底接管（REVIEW 默认即为禁止；显式声明可审计）")
        parser.add_argument("--allow-fallback", action="store_true",
                            help="REVIEW 显式允许同一调用内的一次兜底接管"
                                 "（默认禁止）")
        parser.add_argument("--dry-run", action="store_true",
                            help="只构建并校验请求（零工具/材料预算/推理强度），"
                                 "不发请求、不写状态")
        parser.add_argument("--list", action="store_true", help="只读列出记录")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--timeout", type=float, default=CC.DEFAULT_TIMEOUT,
                            help="单次请求超时秒数（不重试）")
        parser.add_argument("--max-output-tokens", type=int,
                            default=CC.DEFAULT_MAX_OUTPUT_TOKENS)
        parser.add_argument("--audit-log", default="",
                            help="审计日志路径；默认任务目录 cognition-audit.jsonl")
        parser.add_argument("--output-dir", default="",
                            help=f"原始输出目录；默认任务目录 {subdir}/")

    p = sub.add_parser(
        "cognition-consult",
        help="认知默认认知咨询：目标理解、问题本质、方案取舍与风险；失败只降级")
    _add_cognition_args(p, subdir="cognition-consult")
    p.set_defaults(func=cmd_cognition_consult)

    p = sub.add_parser(
        "cognition-plan",
        help="认知方案规划：调查后比较方案、优先级与验收关注点；失败只降级")
    _add_cognition_args(p, subdir="cognition-plans")
    p.set_defaults(func=cmd_cognition_plan)

    p = sub.add_parser(
        "cognition-accept",
        help="回填认知建议的采纳结论（accepted/modified/rejected；事实记录）")
    p.add_argument("--state", required=True)
    p.add_argument("--call-id", required=True, help="认知记录的 call_id")
    p.add_argument("--status", default="",
                   choices=("", "accepted", "modified", "rejected", "pending"),
                   help="整次采纳结论；pending 仅用于 --historical 记录未解决原因。"
                        "逐条处置时改用 --advice + --disposition")
    p.add_argument("--advice", default="",
                   help="逐条处置的建议 ID（ADV-xxxxxxxxxx，见 cognition-advice）")
    p.add_argument("--disposition", default="",
                   choices=("", *G.ADVICE_DISPOSITIONS),
                   help="建议处置：accepted/partially_accepted/rejected/deferred")
    p.add_argument("--not-done", default="",
                   help="PARTIALLY_ACCEPTED 未做的部分")
    p.add_argument("--trigger", default="",
                   help="DEFERRED 的后续触发条件（可检查的事实）")
    p.add_argument("--verification", action="append", default=[],
                   help="匹配的验证证据编号（与 --evidence 分开登记）；可重复")
    p.add_argument("--verification-status", default="",
                   choices=("", *G.ADVICE_VERIFICATION_STATUSES),
                   help="验证结论：pending（默认，待验证）/passed/partial/failed；"
                        "passed/partial/failed 必须同时给 --verification")
    p.add_argument("--outcome", default="",
                   help="验证结果说明：failed/partial 必填，passed 可选")
    p.add_argument("--note", default="", help="实际采用范围或补充说明")
    p.add_argument("--reason", default="",
                   help="拒绝或修改的理由（--rationale 省略时作为理由）")
    p.add_argument("--decision", default="",
                   help="ZCode 实际采取的做法（最终决策，不是认知原建议）")
    p.add_argument("--rationale", default="",
                   help="采纳/修改/拒绝的依据（省略时回落 --reason）")
    p.add_argument("--delta", default="",
                   help="modified 时相对原建议的差异")
    p.add_argument("--evidence-ref", "--evidence", action="append", default=[],
                   help="关联本任务已登记证据编号；可重复或逗号分隔（E1,E3）")
    p.add_argument("--source-ref", action="append", default=[],
                   help="报告章节/文件路径等来源定位（只记录，不做证据核验）")
    p.add_argument("--work-item-ref", "--work-item", action="append",
                   default=[],
                   help="可选工作项交叉引用（不代表因果或完成证明）")
    p.add_argument("--evidence-note", default="", help="证据补充说明")
    p.add_argument("--decided-by", default="zcode")
    p.add_argument("--historical", action="store_true",
                   help="已收口任务的历史回填：只写采纳记录，不改阶段/结论/门禁；"
                        "重复执行幂等，不覆盖既有结论")
    p.add_argument("--reason-code", default="",
                   help="历史复核的原因分类（如 no-attribution / superseded）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cognition_accept)

    p = sub.add_parser(
        "cognition-advice",
        help="只读查看可行动建议与逐条处置状态（不写状态）")
    p.add_argument("--state", required=True)
    p.add_argument("--call-id", default="",
                   help="只查看指定调用；省略时列出全部 CONSULT/PLAN 建议")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cognition_advice)

    p = sub.add_parser(
        "advice-tracking",
        help="查看或为在建任务启用逐条建议处置（可审计）")
    p.add_argument("--state", required=True)
    p.add_argument("--enable", action="store_true",
                   help="为升级前创建的在建任务启用逐条处置；须给 --reason")
    p.add_argument("--reason", default="",
                   help="启用原因（写入历史事件）")
    p.add_argument("--by", default="zcode", choices=("user", "zcode", "agent"))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_advice_tracking)

    p = sub.add_parser("agent-policy",
                       help="只读调度建议：主代理默认，Explore/general-purpose 按需")
    p.add_argument("--needs-independent-context", action="store_true",
                   help="调查需要独立上下文（跨模块/调用链/独立复核）")
    p.add_argument("--parallel", action="store_true",
                   help="存在可真正并行的独立工作")
    p.add_argument("--independent-deliverable", action="store_true",
                   help="有边界清晰、可独立验收的交付物")
    p.add_argument("--write-conflict", action="store_true",
                   help="工作范围与主代理正在修改的文件冲突；冲突时建议主代理")
    p.add_argument("--saves-time", action="store_true",
                   help="并行收益明显高于上下文与集成成本（覆盖第 4、5 问）")
    p.add_argument("--research-only", action="store_true",
                   help="只读调查，不修改工程文件；只建议 Explore，不交给全工具代理")
    p.add_argument("--subagent-unavailable", action="store_true",
                   help="Profile/类型不可用或权限不满足；建议主代理继续")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_agent_policy)

    p = sub.add_parser("finding",
                       help="查看/更新 Finding 台账（修复与定向验证，不触发复核）")
    p.add_argument("--state", required=True)
    p.add_argument("--list", action="store_true")
    p.add_argument("--id", default="")
    p.add_argument("--status", choices=RP.FINDING_STATUSES)
    p.add_argument("--evidence", action="append", default=[],
                   help="修复/定向验证证据 id（fixed/verified/regressed 必填）")
    p.add_argument("--note", default="", help="状态变更说明（regressed/dropped/open 必填）")
    p.add_argument("--source", choices=RP.FINDING_SOURCES, default="",
                   help="显式登记来源（只改来源，不改状态；unknown 不可声明）")
    p.add_argument("--source-detail", default="",
                   help="来源说明（例如触发方式/报告标识）")
    p.add_argument("--declare-by", default="zcode",
                   help="来源声明的执行者（记录为登记者，默认 zcode）")
    p.add_argument("--fixed-by", default="",
                   help="修复者（fixed/verified/closed；缺省记 zcode）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_finding)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("closure", help="收口任务（必须 G1–G3 通过）")
    p.add_argument("--state", required=True)
    p.add_argument("--close", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--by", default="zcode-native")
    p.add_argument("--dot-request", default="",
                   help="--by dot 必填：Dot 裁定所在的 Bridge 请求 id"
                        "（必须同任务、已 DISPOSED 且 accepted）")
    p.add_argument("--deviation", default="",
                   help="已接受偏差的内容：收口结论记为 pass_with_accepted_deviation（非无保留 PASS）")
    p.add_argument("--deviation-accepted-by", default="",
                   choices=["", "user", "dot"],
                   help="偏差接受主体：user / dot（不能由执行方自行接受）")
    p.add_argument("--deviation-quote", default="",
                   help="接受主体的原话（--deviation-accepted-by user 必填）")
    p.add_argument("--deviation-scope", default="",
                   help="偏差影响范围（可选，写入收口记录）")
    p.set_defaults(func=cmd_closure)
    _add_cognition_policy(p)

    p = sub.add_parser("reopen", help="用户授权后重开已收口任务")
    p.add_argument("--state", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--authorized-by", required=True,
                   help="必须显式写 user：重开需要用户授权")
    p.set_defaults(func=cmd_reopen)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("cognition-schedule",
                       help="认知生命周期调度：当前义务、漏调与可直接执行的命令")
    p.add_argument("--state", default="",
                   help="任务状态文件（与 --workspace 二选一）")
    p.add_argument("--execute", action="store_true",
                   help="执行一个 recommended 义务（一次请求；默认只显示）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cognition_schedule)
    _add_cognition_policy(p)

    p = sub.add_parser("cognition-policy",
                       help="查看或设置任务级认知调度策略（持久化；单次 --cognition 只影响当次命令）")
    p.add_argument("--state", required=True)
    p.add_argument("--policy", default="",
                   help=f"任务级策略：{' / '.join(SCH.POLICIES)}；省略时只查看")
    p.add_argument("--reason", default="",
                   help="变更原因（--policy 必填）：写入任务状态的审计记录")
    p.add_argument("--by", default="zcode", help="操作者标记（默认 zcode）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cognition_policy)

    p = sub.add_parser("lifecycle-owner",
                       help="查看或设置任务生命周期归属（dot / zcode）：dot 不派生 SOL PLAN/CONSULT 义务")
    p.add_argument("--state", required=True)
    p.add_argument("--owner", default="",
                   help="dot / zcode；省略时只查看")
    p.add_argument("--reason", default="",
                   help="变更原因（--owner 必填）：写入任务状态的审计记录")
    p.add_argument("--by", default="zcode", help="操作者标记（默认 zcode）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_lifecycle_owner)

    p = sub.add_parser("authorize-cognition",
                       help="查看/登记/撤销模型调用授权（意图未明确授权时的显式入口）")
    p.add_argument("--state", required=True)
    p.add_argument("--mode", default="",
                   help="REVIEW / CONSULT / PLAN；省略时只查看")
    p.add_argument("--count", type=int, default=1,
                   help="授权次数（默认 1，消费一次即失效）")
    p.add_argument("--quote", default="",
                   help="用户原话（--mode 必填）：无法核实的授权不得用于付费调用")
    p.add_argument("--reason", default="", help="授权用途/范围说明")
    p.add_argument("--by", default="user", help="授权来源标记（默认 user）")
    p.add_argument("--revoke", default="", help="撤销指定 grant_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cognition_authorization)

    p = sub.add_parser("cognition-stats",
                       help="认知调度覆盖率：应调用/执行/复用/跳过/失败/漏调（显式分母）")
    p.add_argument("--state", default="", help="单个任务状态文件")
    p.add_argument("--workspace", default="",
                   help="工作区根目录：聚合 .copilot-tasks/*/state.json")
    p.add_argument("--json", action="store_true", help="输出 JSON（默认即为 JSON）")
    p.set_defaults(func=cmd_cognition_stats)

    p = sub.add_parser("cognition-audit",
                       help="只读审计每条认知义务的状态/终态/责任方/解除条件/漏调")
    p.add_argument("--state", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cognition_audit)

    p = sub.add_parser("cognition-skip",
                       help="显式终止一条认知义务（用户放弃/外部阻塞/被新计划取代）")
    p.add_argument("--state", required=True)
    p.add_argument("--obligation-id", required=True)
    p.add_argument("--kind", choices=["waiver", "external", "replaced"],
                   default="waiver")
    p.add_argument("--reason", required=True)
    p.add_argument("--by", default="")
    p.add_argument("--quote", default="")
    p.set_defaults(func=cmd_cognition_skip)

    p = sub.add_parser("handoff", help="只读列出生效交付清单与未提交/未跟踪文件")
    p.add_argument("--state", default="", help="任务状态文件（可选）")
    p.add_argument("--cwd", default="", help="仓库目录（默认取任务所在仓库）")
    p.add_argument("--limit", type=int, default=20, help="每类最多列出的条目数")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_handoff)

    p = sub.add_parser("contract", help="查看或修订合同与完成条件")
    p.add_argument("--state", required=True)
    p.add_argument("--show", action="store_true")
    p.add_argument("--amend", action="store_true")
    p.add_argument("--contract-file", default="")
    p.add_argument("--criteria-file", default="")
    p.add_argument("--test-policy", default="",
                   help="修订合同测试策略 JSON（省略则保留原策略）")
    p.add_argument("--test-policy-file", default="")
    p.add_argument("--task-kind", default="", choices=("", *sorted(RP.TASK_KINDS)),
                   help="修订任务类型（影响认知默认认知路由）")
    p.add_argument("--trigger", action="append", default=[],
                   help="追加剧情的触发因素（可多次）")
    p.add_argument("--authorized-by", default="",
                   help="破坏性修订（删除条件/放松测试要求）必须写 user；"
                        "该字段是调用方自报声明，不是可验证凭证")
    p.add_argument("--authorization-note", default="",
                   help="破坏性修订必填：用户原话或明确要求，写入合同历史供审计核对")
    p.set_defaults(func=cmd_contract)
    _add_cognition_policy(p, default=REGISTRATION_POLICY)

    p = sub.add_parser("authorize-review", help="记录用户对正式 REVIEW 的明确授权")
    p.add_argument("--state", required=True)
    p.add_argument("--authorized-by", required=True,
                   help="必须显式写 user：该字段是调用方对用户要求的声明，不是凭证")
    p.add_argument("--reason", required=True)
    p.add_argument("--scope", default="")
    p.set_defaults(func=cmd_authorize_review)

    p = sub.add_parser("formal-review",
                       help="登记正式 REVIEW 结论，或对既有结论追加 amendment")
    p.add_argument("--state", required=True)
    p.add_argument("--verdict", choices=G.VERDICTS,
                   help="新结论必填；--amend 时继承原结论，不要传")
    p.add_argument("--summary", default="",
                   help="新结论必填；amendment 可只改引用或写修订说明")
    p.add_argument("--review-ref", default="")
    # G4 native 复核已退役：默认标签只标注“由 ZCode 在用户要求下登记”，
    # 不再暗示存在原生 Reviewer 通道。
    p.add_argument("--reviewer", default="zcode")
    p.add_argument("--amend", default="",
                   help="对既有 review_id 追加非实质修订（目标摘要必须未变）")
    p.add_argument("--supersedes", default="",
                   help="实质变化后登记新结论，并关联旧 review_id")
    p.add_argument("--reason", default="",
                   help="amendment / supersede 必填，说明修订或失效原因")
    p.set_defaults(func=cmd_formal_review)

    p = sub.add_parser("legacy-status", help="只读查看 v1/v2 SOL 历史状态与台账")
    p.add_argument("--state", default="")
    p.add_argument("--audit-log", default="")
    p.add_argument("--ledger", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_legacy_status)

    p = sub.add_parser(
        "model",
        help="通用模型推理（model-inference/v1）：不创建任务、不进入认知生命周期")
    model_sub = p.add_subparsers(dest="model_command", required=True)
    q = model_sub.add_parser(
        "infer", help="执行一次无状态、零工具、结构化输出的模型调用")
    q.add_argument("--input", default="-",
                   help="请求 JSON 来源：- 表示 stdin（默认）")
    q.add_argument("--input-file", default="",
                   help="从文件读取请求 JSON；与 --input 二选一")
    q.add_argument("--audit-log", default="",
                   help="调用记录路径；默认 "
                        f"{MI.DEFAULT_AUDIT}（只写元数据与摘要）")
    q.set_defaults(func=cmd_model_infer)
    return ap


# v9.10.0 起 `sol-*` 命令名整体移除（没有保留跳转表：帮助、错误信息与执行路径
# 都只有 `cognition-*` 一套，避免旧名形成第二条入口）。历史任务数据仍可只读查看，
# 见 `legacy-status` 与 `governance` 的历史键读取。
def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(
        list(sys.argv[1:] if argv is None else argv))
    try:
        code = args.func(args) or 0
    except (G.GovernanceError, CLIError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except CC.CognitionError as exc:
        # 认知前置校验（材料大小、本机路由、凭据）失败也必须显式退出，
        # 不能把 traceback 或未脱敏详情抛给调用方。
        print(f"ERROR: [{exc.code}] {exc.detail}", file=sys.stderr)
        return exc.exit_code
    # 会话绑定：只在实际推进成功（0/10）之后写。命令失败、参数错误或用户拒绝工具调用
    # 时状态没有变化，不应把任务算到本会话名下，否则 Stop 会强制续跑一个没人推进的任务。
    # 只读命令（含 --list/--show）不写绑定；绑定失败也不影响命令结果。
    if code in (0, EXIT_CONTINUE) and not _is_read_only(args):
        try:
            G.touch_session(str(getattr(args, "state", "") or ""))
        except Exception:  # noqa: BLE001 - 旁路绑定失败不能改变命令结论
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
