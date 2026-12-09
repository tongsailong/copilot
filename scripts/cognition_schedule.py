#!/usr/bin/env python3
"""认知生命周期调度：调度义务、窗口事实、自动材料与覆盖率统计。

本模块只做**确定性策略与投影**，三件事绝对不做：

- 不发网络请求、不导入任何网络客户端（认知通道只存在于 `cognition_call.py`）；
- 不读写状态文件（调用方传入 dict，调用方负责落盘）；
- 不判定工程完成、不改变阶段、不影响 G1–G3。

设计要点（与认知 CONSULT/PLAN 的结论一致）：

1. **义务 vs 复用是两把键**。义务键标识“在哪个生命周期窗口欠了一次认知判断”
   （任务、合同指纹、family、事件、发生实例）；复用键仍由 `cognition_call` 的
   subject 摘要决定“同一份材料与问题是否可以不再付费”。一个义务可以被真实调用
   满足、被复用满足、被显式跳过，或因为窗口关闭而成为漏调。
2. **窗口只按已持久化的事实关闭**。窗口在任务收口、或被更晚窗口的“已满足”取代时
   关闭；不在当前状态上倒推历史，也不把“待执行”当成“已放弃”。
3. **漏调是派生的，不是写死的**。`due` / `claimed` 状态在窗口关闭时即为漏调；
   `in_flight`（已发出请求但未落盘）单列为未决，不冒充成功也不冒充漏调。
4. **命令必须可直接执行**。建议命令一律带完整路径与阶段（由 `copilot_dispatch.py`
   的 `_obligation_argv` 与 `review_policy._advice_command` 生成），材料缺省时由
   `build_materials()` 从状态生成，不留给调用方补占位符。
"""
from __future__ import annotations

import os

import review_policy as RP

OBLIGATION_SCHEMA = "copilot-cognition-obligation/v1"
SCHEDULE_SCHEMA = "copilot-cognition-schedule/v1"
STATS_SCHEMA = "copilot-cognition-stats/v2"
# 材料口径版本。v2：合同正文改读 `contract["done_criteria_text"]`（`body` 兼容回退），
# 正文缺失时显式标注“（未登记）”。该版本参与 `closure_verification_digest`，所以
# 材料内容变化会让旧收口判断停止覆盖新结果，而不是靠“代码改过了”想当然。
MATERIALS_SCHEMA = "copilot-cognition-schedule-materials/v5"

# 义务状态：due 未执行 / claimed 已被本进程领取 / in_flight 已发出请求未落盘 /
# satisfied 已满足（含复用）/ failed 真实失败 / skipped 显式跳过（须有理由）。
OBLIGATION_STATUSES = ("due", "claimed", "in_flight", "satisfied", "failed",
                       "skipped")
# 窗口关闭时这些状态构成漏调：领取过但从未发出请求与“一直没动”等价。
MISSED_STATUSES = ("due", "claimed")
# 强制主模型义务的合法“非答复”终态：用户明确放弃、真实外部阻塞、被新计划/新
# 合同取代。这些跳过不由调度层重新打开（否则收口同步会把用户的放弃改写成漏调，
# 或用一次普通刷新让强制要求静默消失）。
PRIMARY_SKIP_SOURCES = ("user-waived", "external-block", "superseded-by-newer",
                        "contract-amended",
                        # v9.30.1：用户原始意图明确禁止该模式时，强制义务不可能被
                        # 补做满足；按“未授权”结算既保留拒绝事实，又不制造永远
                        # 无法收口的死结（不是漏调、不是成功）。
                        "not-authorized")
# 终态处置：窗口关闭后每个义务都必须落到一个可复核的结果。处置是**派生的观察
# 事实**，不是完成证明、不是门禁：completed 只说“窗口有结论”，covered/skipped
# 只说“不需要独立调用”并带可查理由，not-executed 只说“关闭时仍未执行”。
DISPOSITION_KINDS = ("completed", "covered", "skipped", "failed",
                     "not-executed", "unsettled")
FAMILY_INDEX = {name: index for index, name in enumerate(RP.COGNITION_FAMILIES)}
DEFAULT_MATERIALS_CHARS = 24_000
# 每周期保留的策略变更历史条数上限：只用于解释“窗口打开时是什么策略”，
# 不参与调度判定，超出上限丢弃最旧记录（不是审计台账）。
POLICY_HISTORY_LIMIT = 50
# 自动调度路径等待任务认知锁的上限（秒）：拿不到锁说明另一个进程正在调用，
# 本次放弃执行、义务保持 due，而不是无限阻塞工程命令。手动调用不设默认上限；
# `COPILOT_COGNITION_LOCK_TIMEOUT` 可覆盖。自动路径的“有界”是双重的：1 条义务、
# 1 次请求，以及这条锁等待上限（不是请求本身的时长上限）。
AUTO_LOCK_WAIT_S = 120.0

# ── 认知调度策略：两个作用域，不能互相写回（v9.13.1） ────────────────────────
# `auto`   自动：recommended 义务直接执行（会真实计费）
# `advise` 建议：只给可直接粘贴的命令，不发起调用
# `off`    禁用：只记录义务，不打印、不执行
# 作用域规则（用户明确要求）：
#   1. 命令行 `--cognition` / 环境变量 `COPILOT_COGNITION` 只决定**本次调用**的
#      有效策略，绝不写任务级策略，也不影响后续 A/B/C/E 调度；
#   2. 任务级策略只由显式入口（`start --cognition`、`cognition-policy`）持久化，
#      存在 `state["cognition_policy"]`，记录操作者/时间/原值/原因；
#   3. 未显式指定时继承任务级策略；任务级也没有记录（历史任务）才回退到周期快照，
#      最后才用命令默认。
POLICIES = ("off", "advise", "auto")
POLICY_ALIASES = {
    "auto": "auto", "on": "auto", "enable": "auto", "enabled": "auto",
    "advise": "advise", "advisory": "advise", "suggest": "advise",
    "off": "off", "disable": "off", "disabled": "off", "none": "off",
}
# v9.29（Dot 主导）：默认从 `auto` 收紧为 `advise`。任务未显式声明策略时，
# 生命周期 A/B/E 的普通 CONSULT/PLAN 义务**只给可直接执行的命令，不再自动发起
# 真实模型调用**——这正是“禁止自动触发 SOL PLAN、SOL CONSULT”的确定性落点。
# 评审优化强制义务（`require_primary_model`）仍按用户明确的复核请求自动执行，
# 因为那是“Copilot 仅保留的 ZCode 工程现场 REVIEW”。需要旧行为时用显式
# `--cognition auto` 或 `start --cognition auto` 逐任务开启，本常量不改写任何
# 既有任务级策略。
DEFAULT_POLICY = "advise"
# 纯登记/报告/查询命令的默认：只物化义务并给建议，绝不隐式发起付费调用。
REGISTRATION_POLICY = "advise"
# 命令级覆盖审计环长度：只用于解释“某条命令为什么没有调用”，不是策略来源。
POLICY_OVERRIDE_LIMIT = 20


def _text(value: object) -> str:
    return str(value or "").strip()


def _contract_body(state: dict) -> str:
    """合同正文的唯一来源：`done_criteria_text`（与合同指纹同源）。

    `body` 不是状态里的键；保留它只作为旧状态的兼容回退。
    """
    contract = state.get("contract") or {}
    if not isinstance(contract, dict):
        return ""
    return _text(contract.get("done_criteria_text")) or _text(contract.get("body"))


def _sha(value: object) -> str:
    return RP.sha256_text(RP.canonical_json(value))


def family_index(family: str) -> int:
    return FAMILY_INDEX.get(_text(family), len(FAMILY_INDEX))


# ── 义务模型 ───────────────────────────────────────────────────────────────
# v9.10.0 之前的任务只有 `sol_schedule`：只读回退，不迁移、不回写。
LEGACY_SCHEDULE_KEY = "sol_schedule"


def schedule_raw(state: dict) -> dict | None:
    """只读取调度结构：当前键优先，旧任务回退到 `sol_schedule`。

    两个键同时存在时以 `cognition_schedule` 为准（v9.10.0 起新写入只落在该键；
    旧键里的同名义务是历史快照，不参与当前判定，也不删除）。
    """
    for key in ("cognition_schedule", LEGACY_SCHEDULE_KEY):
        raw = state.get(key)
        if isinstance(raw, dict):
            return raw
    return None


def empty_schedule() -> dict:
    return {"schema": SCHEDULE_SCHEMA, "next_id": 1, "obligations": []}


def ensure_schedule(state: dict) -> dict:
    """返回可写的调度结构；旧状态没有该字段时按空调度处理（不落盘）。"""
    raw = state.get("cognition_schedule")
    if not isinstance(raw, dict):
        raw = empty_schedule()
        state["cognition_schedule"] = raw
    raw.setdefault("schema", SCHEDULE_SCHEMA)
    if not isinstance(raw.get("obligations"), list):
        raw["obligations"] = []
    try:
        next_id = int(raw.get("next_id") or 1)
    except (TypeError, ValueError):
        next_id = 1
    raw["next_id"] = max(1, next_id)
    return raw


def obligations(state: dict) -> list[dict]:
    """只读视图：旧状态没有调度字段时返回空列表，不在查询路径创建字段。"""
    raw = schedule_raw(state)
    if not isinstance(raw, dict):
        return []
    items = raw.get("obligations")
    return items if isinstance(items, list) else []


def schedule_view(state: dict) -> dict | None:
    """只读调度结构（不创建）：用于读取策略快照等旁证。"""
    return schedule_raw(state)


def obligation_key(state: dict, family: str, event: str, instance: str) -> str:
    """义务键：任务 + 合同指纹 + family + 事件 + 发生实例。

    同一认知窗口在重复求值时只会刷新同一个义务；合同修订会改变指纹，因此旧合同
    下的义务不会被新合同“继承”，但也不会被改写或删除（审计保留）。
    """
    return _sha([_text(state.get("task_id")), _text(state.get("contract_sha256")),
                 _text(family), _text(event), _text(instance)])[:24]


def _next_obligation_id(schedule: dict) -> str:
    used = {_text(item.get("obligation_id"))
            for item in schedule["obligations"] if isinstance(item, dict)}
    index = int(schedule.get("next_id") or 1)
    while f"SO{index}" in used:
        index += 1
    schedule["next_id"] = index + 1
    return f"SO{index}"


def _new_obligation(state: dict, advice: dict, *, now: str,
                    origin: str = "") -> dict:
    family = _text(advice.get("family"))
    event = _text(advice.get("event"))
    instance = _text(advice.get("instance"))
    return {
        "schema": OBLIGATION_SCHEMA,
        "obligation_id": "",
        "key": obligation_key(state, family, event, instance),
        "task_id": _text(state.get("task_id")),
        "contract_sha256": _text(state.get("contract_sha256")),
        "family": family,
        "mode": _text(advice.get("mode")),
        "stage": _text(advice.get("stage")),
        "event": event,
        "instance": instance,
        "level": _text(advice.get("level")) or "recommended",
        # 认知等级（T0–T3）：义务打开时的分级快照，只用于归因与统计；
        # 等级变化不重写旧义务（审计保留当时的判断依据）。
        "tier": _text(advice.get("tier")),
        "question": _text(advice.get("question")),
        "reason": _text(advice.get("reason")),
        # 评审优化任务（v9.17）：义务类别与模型要求随建议一起固化到义务上。
        # `require_primary_model` 表示该窗口只能由主模型真实答复满足；兜底
        # （Astra 接管）可以给出建议但不算满足，必须标记降级。
        # `required_model` 是规范模型标识（v9.17.1 P1-B）：只有实际答复模型与它
        # 逐字一致才算核销；显式替代模型的自身答复也不能冒充主模型。
        "review_optimization": bool(advice.get("review_optimization_required")),
        "require_primary_model": bool(advice.get("require_primary_model")),
        "required_model": (_text(advice.get("required_model"))
                           if (advice.get("require_primary_model")
                               or advice.get("review_optimization_required"))
                           else ""),
        # 收口周期：重开后新建的义务属于新周期，旧义务保持原周期与原始事实。
        "cycle": current_cycle(state),
        "opened_at": now,
        # 打开窗口的生命周期环节（start/plan/record/drive/closure/...）：漏调
        # 定位用的是“哪个命令先发现这个窗口”，不是猜测。
        "opened_by": _text(origin),
        "window": "open",
        "closed_at": "",
        "closed_reason": "",
        "status": "due",
        "attempts": 0,
        "source": "",
        "call_id": "",
        "reuse_of": "",
        "skip_reason": "",
        "skip_by": "",
        "failure": "",
        "started_at": "",
        "finished_at": "",
    }


def find_obligation(state: dict, *, family: str = "", event: str = "",
                    instance: str = "", obligation_id: str = "") -> dict | None:
    for item in obligations(state):
        if not isinstance(item, dict):
            continue
        if obligation_id and _text(item.get("obligation_id")) == obligation_id:
            return item
        if family and _text(item.get("family")) != family:
            continue
        if _text(item.get("event")) != _text(event):
            continue
        if _text(item.get("instance")) != _text(instance):
            continue
        if family:
            return item
    return None


def obligation_requires_primary(obligation: dict) -> bool:
    """义务是否要求“真实主模型答复”（评审优化任务，v9.17）。"""
    return bool(obligation.get("require_primary_model"))


def _refresh(obligation: dict, advice: dict, *, now: str) -> bool:
    """刷新同一义务的建议内容；不改变已有状态与窗口事实。

    评审优化要求是**单向升级**（v9.17.1 修复 P1-C）：任务先创建、用户之后才补录
    评审优化原始意图时，同一个 A 窗口义务必须升级为 `require_primary_model`；
    后续普通刷新绝不能把强制标记降级，否则一次普通评估就能让强制要求静默消失。
    """
    changed = False
    for field, source in (("question", "question"), ("reason", "reason"),
                          ("level", "level"), ("mode", "mode"),
                          ("stage", "stage")):
        value = _text(advice.get(source))
        if value and obligation.get(field) != value:
            obligation[field] = value
            changed = True
    required = bool(advice.get("require_primary_model")
                    or advice.get("review_optimization_required"))
    if required:
        upgraded = False
        if obligation.get("review_optimization") is not True:
            obligation["review_optimization"] = True
            upgraded = True
        if obligation.get("require_primary_model") is not True:
            obligation["require_primary_model"] = True
            upgraded = True
        # 规范模型身份（v9.17.1 P1-B）：只在为空时回填，普通刷新绝不覆盖、绝不
        # 清空已有身份——否则一次普通评估就能把“只认哪个模型答复”悄悄改掉。
        model = _text(advice.get("required_model"))
        if model and not _text(obligation.get("required_model")):
            obligation["required_model"] = model
            obligation["required_model_at"] = now
            changed = True
        if upgraded:
            # 升级事实单独留痕：义务在什么时点从“普通建议”变成“只认主模型答复”。
            obligation["upgraded_at"] = now
            obligation["upgrade_reason"] = (
                "补录评审优化意图：义务升级为强制主模型答复（只升不降）")
            changed = True
    if changed:
        obligation["refreshed_at"] = now
    return changed


def _satisfied_by_primary(state: dict, obligation: dict) -> bool:
    """已关闭义务的既有答复能否证明“真实主模型”（用于是否重开）。

    判定复用 `review_policy.obligation_answer_is_primary`（唯一权威口径）：义务
    必须已固化 `required_model`，调用记录必须真实成功、无兜底、`actual_model`
    与义务要求的模型逐字一致且任务归属一致。缺 `required_model` 的历史义务无法
    证明身份，按失败关闭处理（不猜模型、不自动推断为已满足）；复用满足但定位
    不到原始调用（`subject-reuse`）同样保守地视为不能证明。
    """
    refs = [_text(obligation.get("call_id")), _text(obligation.get("reuse_of"))]
    wanted = {ref for ref in refs if ref and ref != "subject-reuse"}
    if not wanted:
        return False
    probe = {
        "require_primary_model": True,
        "required_model": _text(obligation.get("required_model")),
        "task_id": _text(obligation.get("task_id")),
    }
    calls = state.get("cognition_calls")
    for record in calls if isinstance(calls, list) else []:
        if not isinstance(record, dict):
            continue
        if _text(record.get("call_id")) in wanted:
            return RP.obligation_answer_is_primary(probe, record)
    return False


def obligation_satisfied_by_primary(state: dict, obligation: dict) -> bool:
    """公开的只读判定：该义务是否真的由要求的模型答复过（收口准入共用）。

    收口准入与“是否重开”必须使用同一口径：只要有一处按宽松口径核销，强制主模型
    要求就能被绕开。这里直接委托 `_satisfied_by_primary`，不复制判定逻辑。
    """
    return _satisfied_by_primary(state, obligation)


def _reopen_for_primary(obligation: dict, *, now: str,
                        required_model: str = "") -> bool:
    """把一个已关闭但**不能满足**强制主模型要求的义务重新打开（保留历史）。

    覆盖两种真实场景：普通义务已被非主模型答复满足（或已失败/跳过），之后用户
    才补录评审优化意图。旧事实（尝试次数、失败原因、原终态）写入
    `reopen_history`，义务回到 `due` 并保留同一 `obligation_id`，因此重复同步
    不会再新建第二条义务（幂等）。
    """
    if obligation.get("window") != "closed":
        return False
    history = obligation.get("reopen_history")
    history = list(history) if isinstance(history, list) else []
    history.append({
        "at": now,
        "status": _text(obligation.get("status")),
        "closed_reason": _text(obligation.get("closed_reason")),
        "source": _text(obligation.get("source")),
        "call_id": _text(obligation.get("call_id")),
        "failure": _text(obligation.get("failure")),
        "disposition": _text(obligation.get("disposition")),
    })
    obligation["reopen_history"] = history[-10:]
    obligation["reopen_count"] = int(obligation.get("reopen_count") or 0) + 1
    obligation["window"] = "open"
    obligation["status"] = "due"
    obligation["closed_at"] = ""
    obligation["closed_reason"] = ""
    obligation["finished_at"] = ""
    obligation["call_id"] = ""
    obligation["source"] = ""
    obligation["reuse_of"] = ""
    # 终态处置被推翻：清除后由下一次结算重新写入（旧值已进 reopen_history）。
    for field in ("disposition", "disposition_reason", "disposition_at",
                  "disposition_basis", "missed", "terminal"):
        obligation.pop(field, None)
    obligation["review_optimization"] = True
    obligation["require_primary_model"] = True
    if required_model and not _text(obligation.get("required_model")):
        obligation["required_model"] = required_model
        obligation["required_model_at"] = now
    obligation["upgraded_at"] = now
    obligation["upgrade_reason"] = (
        "既有答复不能证明主模型身份：义务重新打开，等待真实主模型答复")
    # 重开是新一轮等待：`opened_at` 保留原始事实（审计口径不变），另记
    # `reopened_at` 供 Stop 钩子判断“这次重开之后是否真的被主模型答复”，
    # 避免旧答复时间戳让重开义务永远清不掉机械提醒。
    obligation["reopened_at"] = now
    obligation["refreshed_at"] = now
    return True


def _primary_model_advice(state: dict, required_model: str) -> dict:
    """构造“强制 A 窗口”的建议形状（供调度层兜底建立/升级义务使用）。

    只在建议层没有给出 A 窗口时补位，因此材料里没有用户问题原文的要求：问题
    用确定性模板，理由明确写成“调度层补齐”，避免与建议层产出的 A 义务混淆。
    """
    contract = _text(state.get("contract_sha256"))
    instance = RP.sha256_text(RP.canonical_json([contract, "startup"]))[:16]
    return {
        "family": "A", "event": "startup", "instance": instance,
        # v9.30.1：评审优化要求的独立评审由 REVIEW 兑现（不再是 CONSULT——
        # CONSULT/PLAN 是 Dot 的生命周期判断，Copilot 不替 Dot 派生）。
        "mode": "REVIEW", "stage": "review", "level": "recommended",
        "question": RP.question_for("startup"),
        "reason": ("评审优化任务：A 窗口必须由真实主模型的独立 REVIEW 答复。该义务"
                   "由调度层在事件入口（B/C/E 或手动路径）统一补齐，避免绕过启动"
                   "义务；是否允许发起由调用边界按用户授权判定。结论仍是 advisory，"
                   "不进入 Finding 台账、不改 G1–G3。"),
        "review_optimization_required": True,
        "require_primary_model": True,
        "required_model": required_model,
    }


def _ensure_primary_obligation(schedule: dict, state: dict, *, now: str,
                               required_model: str, origin: str = "") -> str:
    """确保当前合同存在一条**有效**的强制主模型 A 义务（兜底，不另建调度器）。

    返回 `created` / `upgraded` / `reopened` / `""`（无需变化）。

    这是 P1-A 的第二道防线：建议层已经保证评审优化任务在任何事件入口先返回 A，
    但如果建议来自外部材料、手动路径或某条分支漏判，调度层仍要保证同一合同下
    存在且只存在一条 A 义务，并且它带规范模型身份。已由真实主模型答复满足的
    义务保持原样（不重开、不重复付费）；不能证明身份的历史义务按事实重开。
    """
    if not _text(required_model):
        return ""
    contract = _text(state.get("contract_sha256"))
    cycle = current_cycle(state)
    rows = [item for item in obligations(state)
            if isinstance(item, dict)
            and _text(item.get("family")) == "A"
            and _text(item.get("event")) == "startup"
            and _text(item.get("contract_sha256")) == contract]
    open_rows = [item for item in rows if item.get("window") == "open"]
    if open_rows:
        item = sorted(open_rows, key=lambda r: _text(r.get("opened_at")))[-1]
        needs_upgrade = (not obligation_requires_primary(item)
                         or not _text(item.get("required_model")))
        if needs_upgrade:
            _refresh(item, _primary_model_advice(state, required_model), now=now)
            return "upgraded"
        return ""
    if rows:
        item = sorted(rows, key=lambda r: _text(r.get("opened_at")))[-1]
        changed = False
        if item.get("review_optimization") is not True:
            item["review_optimization"] = True
            changed = True
        if not obligation_requires_primary(item):
            item["require_primary_model"] = True
            changed = True
        if not _text(item.get("required_model")):
            item["required_model"] = required_model
            item["required_model_at"] = now
            changed = True
        if _satisfied_by_primary(state, item):
            # 既有答复本身就是真实主模型：保持 satisfied，只补身份/标记事实。
            return "upgraded" if changed else ""
        if _reopen_for_primary(item, now=now, required_model=required_model):
            return "reopened"
        return "upgraded" if changed else ""
    advice = _primary_model_advice(state, required_model)
    obligation = _new_obligation(state, advice, now=now, origin=origin)
    obligation["obligation_id"] = _next_obligation_id(schedule)
    current_policy = policy_snapshot(schedule, cycle)
    if _text(current_policy.get("value")):
        obligation["policy_at_open"] = {
            "value": _text(current_policy.get("value")),
            "auto_execution": current_policy.get("auto_execution"),
            "at": _text(current_policy.get("at")),
        }
    schedule["obligations"].append(obligation)
    return "created"


def due_obligations(state: dict, *, recommended_only: bool = True) -> list[dict]:
    """当前可执行的义务，按窗口先后与打开时间排序（先到先得，不被新事件抢占）。"""
    rows = [item for item in obligations(state)
            if isinstance(item, dict)
            and item.get("window") == "open"
            and _text(item.get("status")) == "due"
            # 评审优化的强制义务以 REVIEW 模式物化（v9.30.1 起不再借用 CONSULT
            # 通道冒充独立评审），因此 REVIEW 也是可执行义务的模式。
            and _text(item.get("mode")) in ("CONSULT", "PLAN", "REVIEW")]
    if recommended_only:
        rows = [item for item in rows
                if _text(item.get("level")) == "recommended"]
    rows.sort(key=lambda item: (family_index(_text(item.get("family"))),
                                _text(item.get("opened_at")),
                                _text(item.get("obligation_id"))))
    return rows


def is_missed(obligation: dict) -> bool:
    """窗口关闭且从未执行 = 漏调（仅限“本应执行”的窗口）。

    不计漏调的窗口：任务级策略 `off`（义务从未被要求执行）、策略 `advise`
    （机制只物化义务并打印命令，不自动付费，未执行属“已提示未采纳”）、以及
    显式跳过/覆盖（`disposition=skipped/covered`）。强制主模型义务
    （`require_primary_model`，评审优化）与策略 `auto` 下未执行仍计漏调。

    口径以窗口**打开时**的策略为准：单次命令的 `--cognition off` 覆盖不影响
    该判定，事后把配置改回 `auto` 也不会追溯改变历史窗口。
    """
    if obligation.get("window") != "closed":
        return False
    if _text(obligation.get("status")) not in MISSED_STATUSES:
        return False
    if obligation.get("missed") is False:
        return False
    return _text(obligation.get("disposition")) not in ("skipped", "covered")


def is_unresolved_in_flight(obligation: dict) -> bool:
    return (obligation.get("window") == "closed"
            and _text(obligation.get("status")) == "in_flight")


# ── 收口周期与终态处置 ────────────────────────────────────────────────────
def current_cycle(state: dict) -> int:
    """收口周期编号：1 + 已授权重开次数。

    重开产生新周期；旧周期的义务保持原样（不改写、不重算、不删除），新周期的
    义务带新编号，避免把“重开前的漏调”与“重开后的进展”混成一个统计。
    """
    closure = state.get("closure")
    history = closure.get("reopen_history") if isinstance(closure, dict) else None
    return 1 + (len(history) if isinstance(history, list) else 0)


def obligation_cycle(obligation: dict) -> int:
    """义务所属周期；历史义务没有该字段时按第 1 个周期处理（不落盘改写）。"""
    try:
        value = int(obligation.get("cycle") or 1)
    except (TypeError, ValueError):
        value = 1
    return max(1, value)


def policy_snapshot(schedule: dict | None, cycle: int) -> dict:
    """读取该周期的调度策略快照（`off` / `advise` / `auto`）。

    历史上没有快照的义务返回空：不能拿“现在的配置”倒推“当时为什么没调用”。
    """
    if not isinstance(schedule, dict):
        return {}
    store = schedule.get("policy_snapshots")
    if not isinstance(store, dict):
        return {}
    entry = store.get(str(int(cycle)))
    return dict(entry) if isinstance(entry, dict) else {}


def normalize_policy(value: object) -> str:
    """把用户输入归一为 `off` / `advise` / `auto`；未知值返回空串（不猜）。"""
    return POLICY_ALIASES.get(_text(value).strip().lower(), "")


def task_policy_record(state: dict | None) -> dict:
    """任务级认知策略记录（`state["cognition_policy"]`）；没有时返回空 dict。

    这是任务级策略的**唯一**权威来源：只有 `start --cognition` 与
    `cognition-policy` 会写它，任何命令级 `--cognition` 覆盖都不写。历史任务没有
    该字段时返回空 dict，由 `task_policy_value` 按周期快照回退（不迁移、不改写）。
    """
    if not isinstance(state, dict):
        return {}
    raw = state.get("cognition_policy")
    if not isinstance(raw, dict):
        return {}
    value = normalize_policy(raw.get("value"))
    if not value:
        return {}
    return {
        "value": value,
        "source": _text(raw.get("source")) or "unknown",
        "set_by": _text(raw.get("set_by")) or "unknown",
        "set_at": _text(raw.get("set_at")),
        "reason": _text(raw.get("reason")),
        "previous": normalize_policy(raw.get("previous")),
    }


def task_policy_value(state: dict | None) -> str:
    """当前任务的有效任务级策略；都没有记录时返回空串（由命令默认决定）。

    读取顺序：`state["cognition_policy"]` → 周期策略快照（历史任务兼容，取最近
    一个周期里有值的快照）→ 空串。快照回退只服务于升级前创建的任务：升级后快照
    只记录任务级策略，不再被单次命令覆盖污染，所以回退不会把单次 `off` 当成任务
    级策略。
    """
    record = task_policy_record(state)
    if record.get("value"):
        return str(record["value"])
    if not isinstance(state, dict):
        return ""
    schedule = schedule_view(state)
    if not isinstance(schedule, dict):
        return ""
    for cycle in range(current_cycle(state), 0, -1):
        value = normalize_policy(policy_snapshot(schedule, cycle).get("value"))
        if value:
            return value
    return ""


def note_policy(schedule: dict, *, policy: str, auto_execution: bool | None,
                now: str, cycle: int) -> bool:
    """记录本周期的**任务级**调度策略，供事后解释“为什么没有调用”。

    只记录事实（策略、自动执行是否允许），不据此推断历史，也不改变任何义务状态。
    这里的 `policy` 必须是任务级策略：命令级 `--cognition` 覆盖不能被写进来，
    否则一次 `cognition off` 的证据登记就会把整条任务的后续窗口全部关掉。
    """
    value = _text(policy).lower()
    if not value:
        return False
    store = schedule.get("policy_snapshots")
    if not isinstance(store, dict):
        store = {}
        schedule["policy_snapshots"] = store
    key = str(int(cycle))
    entry = dict(store.get(key) or {})
    auto = None if auto_execution is None else bool(auto_execution)
    if _text(entry.get("value")) == value and entry.get("auto_execution") == auto:
        return False
    entry["first_seen_at"] = _text(entry.get("first_seen_at")) or now
    entry["value"] = value
    entry["auto_execution"] = auto
    entry["at"] = now
    # 策略变更历史：只追加“当时生效了什么”，供义务窗口打开时点回溯。没有它，
    # 事后只能用周期内最后一次策略解释更早打开的窗口（会把 advise 下的漏调
    # 误标成 auto）。
    history = entry.get("history")
    history = list(history) if isinstance(history, list) else []
    history.append({"value": value, "auto_execution": auto, "at": now})
    entry["history"] = history[-POLICY_HISTORY_LIMIT:]
    store[key] = entry
    return True


def note_policy_override(schedule: dict, *, value: str, task_policy: str,
                         command: str, source: str, now: str) -> bool:
    """记录一次**命令级**策略覆盖（只读审计事实，不改变任何策略来源）。

    单次 `--cognition off` 必须能在事后被解释清楚（哪条命令、什么值、当时任务级
    策略是什么），但它不是任务级策略的一部分：这里只追加到独立的
    `policy_overrides` 环，绝不写入 `policy_snapshots`，也不参与 `_task_policy`
    的读取顺序。
    """
    normalized = normalize_policy(value)
    if not normalized:
        return False
    store = schedule.get("policy_overrides")
    rows = list(store) if isinstance(store, list) else []
    rows.append({
        "value": normalized,
        "task_policy": normalize_policy(task_policy) or "unknown",
        "command": _text(command),
        "source": _text(source) or "command",
        "at": now,
    })
    schedule["policy_overrides"] = rows[-POLICY_OVERRIDE_LIMIT:]
    return True


def note_deferral(obligation: dict, *, now: str, reason: str) -> None:
    """记录“条件成立但本次未能调度”（例如认知锁被占用、参数前置不成立）。

    只计数并留因：义务仍保持 due（调度失败不等于不该调用），也不结算成失败；
    窗口关闭时这条事实会写进终态处置，不会被静默清除。
    """
    if not isinstance(obligation, dict):
        return
    obligation["deferrals"] = int(obligation.get("deferrals") or 0) + 1
    obligation["last_deferral_reason"] = str(reason or "")[:500]
    obligation["last_deferred_at"] = now


def _policy_at_open(obligation: dict, schedule: dict | None) -> dict:
    """推导义务窗口打开时实际生效的调度策略（只读，不写状态）。

    优先用义务自带的 `policy_at_open`（新义务在 `sync` 内记录）。历史义务回退到
    周期策略快照的变更历史：取打开时刻及之前最后一次变更；快照本身不晚于打开
    时刻时它就是打开时的策略。无法确定时返回空 dict（记 unknown），绝不用当前
    配置倒推。
    """
    recorded = obligation.get("policy_at_open")
    if isinstance(recorded, dict) and _text(recorded.get("value")):
        return dict(recorded)
    opened_at = _text(obligation.get("opened_at"))
    snapshot = policy_snapshot(schedule, obligation_cycle(obligation))
    if not _text(snapshot.get("value")):
        return {}
    history = snapshot.get("history")
    best: dict = {}
    if isinstance(history, list):
        for item in sorted(
                (row for row in history if isinstance(row, dict)),
                key=lambda row: _text(row.get("at"))):
            if not _text(item.get("value")):
                continue
            at = _text(item.get("at"))
            if opened_at and at and at > opened_at:
                continue
            best = dict(item)
    if best:
        return best
    at = _text(snapshot.get("at"))
    if not opened_at or not at or at <= opened_at:
        return {"value": _text(snapshot.get("value")),
                "auto_execution": snapshot.get("auto_execution"),
                "at": at}
    return {}


def _policy_suffix(policy: dict) -> str:
    """策略值的可读后缀：按策略值本身说明是否会自动执行。

    早期实现只看 `auto_execution`，于是 `off` 也会渲染成“（允许自动执行）”，
    与本意相反。这里以 value 为准，auto_execution 只用于区分 auto 是否被临时禁用。
    """
    value = _text(policy.get("value"))
    auto = policy.get("auto_execution")
    if value == "off":
        return "（调度关闭，不会自动执行）"
    if value == "advise":
        return "（仅建议，不自动执行）"
    if value == "auto":
        return "（允许自动执行）" if auto is not False \
            else "（auto，但本次自动执行被禁用）"
    if auto is True:
        return "（允许自动执行）"
    if auto is False:
        return "（不自动执行）"
    return ""


def _disposition_facts(obligation: dict, schedule: dict | None) -> tuple[str, str]:
    """按已持久化的事实推导（终态, 理由）；没有终态时返回 ("", "")。"""
    status = _text(obligation.get("status"))
    closed_reason = _text(obligation.get("closed_reason")) or status
    if status == "satisfied":
        if _text(obligation.get("source")) == "reuse":
            return "completed", ("同一认知对象的既有结论复用满足（"
                                 + (_text(obligation.get("reuse_of"))
                                    or "subject-reuse") + "）")
        mode = _text(obligation.get("mode")) or "认知"
        call_id = _text(obligation.get("call_id"))
        return "completed", (f"已执行 {mode} 调用"
                             + (f"（{call_id}）" if call_id else "（未记 call_id）"))
    if status == "failed":
        detail = _text(obligation.get("failure")) or _text(obligation.get("result_note"))
        return "failed", (f"执行失败：{detail}" if detail
                          else f"执行失败（{closed_reason}）")
    if status == "skipped":
        reason = _text(obligation.get("skip_reason"))
        if _text(obligation.get("skip_by")) == "closure-covered":
            return "covered", reason or "收口综合判断已覆盖该窗口的认知对象"
        return "skipped", reason or f"显式跳过（{closed_reason}）"
    if status in MISSED_STATUSES:
        opened = _policy_at_open(obligation, schedule)
        opened_value = _text(opened.get("value"))
        parts = [f"窗口关闭（{closed_reason}）时仍未执行"]
        if opened_value:
            parts.append(f"当时调度策略={opened_value}" + _policy_suffix(opened))
        else:
            parts.append("当时调度策略未记录（unknown）")
        # 周期内策略后来变过：如实补记，不改变“打开时”的口径，也不让事后看到的
        # 最新配置冒充窗口打开时的策略。
        latest = policy_snapshot(schedule, obligation_cycle(obligation))
        latest_value = _text(latest.get("value"))
        if latest_value and latest_value != opened_value:
            at = _text(latest.get("at"))
            if opened_value:
                parts.append(f"周期内调度策略后改为={latest_value}"
                             + _policy_suffix(latest)
                             + (f"（{at}）" if at else ""))
            else:
                parts.append(f"周期内记录的调度策略={latest_value}"
                             + _policy_suffix(latest)
                             + (f"（{at}）" if at else ""))
        deferrals = int(obligation.get("deferrals") or 0)
        if deferrals:
            parts.append(f"周期内 {deferrals} 次未能调度，最后一次："
                         f"{_text(obligation.get('last_deferral_reason')) or '未记原因'}")
        return "not-executed", "；".join(parts)
    if status == "in_flight":
        return "unsettled", "已发出请求但未落盘：结果未决（既不算完成也不算漏调）"
    return "", ""


def obligation_disposition(obligation: dict, schedule: dict | None = None) -> dict:
    """只读视图：优先用持久化处置；历史义务按窗口事实现算，不改状态。

    历史任务没有 `disposition` 字段也可以得到终态：推导只读当前义务与策略快照，
    不需要回写历史状态，也不需要重跑任何命令。
    """
    stored = _text(obligation.get("disposition"))
    if stored in DISPOSITION_KINDS:
        return {"kind": stored,
                "reason": _text(obligation.get("disposition_reason")),
                "at": _text(obligation.get("disposition_at")),
                "stored": True}
    if obligation.get("window") != "closed":
        return {"kind": "", "reason": "", "at": "", "stored": False}
    kind, reason = _disposition_facts(obligation, schedule)
    return {"kind": kind, "reason": reason,
            "at": _text(obligation.get("closed_at")), "stored": False}


def _stamp_disposition(obligation: dict, *, now: str,
                       schedule: dict | None = None,
                       closing_policy: str = "",
                       closing_source: str = "") -> bool:
    """窗口关闭时落一次终态处置；已写过的不覆盖（只增不改）。

    `not-executed` 也需要可审计的终态事实：责任方、解除条件、处置依据与
    是否计入漏调。此前只写 kind/reason，收口报告无法回答“为什么没做、谁该做、
    什么条件下才算解决”，于是未执行义务看起来像被静默遗忘。
    """
    if _text(obligation.get("disposition")) in DISPOSITION_KINDS:
        return False
    if obligation.get("window") != "closed":
        return False
    kind, reason = _disposition_facts(obligation, schedule)
    if not kind:
        return False
    obligation["disposition"] = kind
    obligation["disposition_reason"] = reason[:500]
    obligation["disposition_at"] = now
    if kind == "not-executed":
        obligation["terminal"] = "window-closed"
        # 漏调口径：只把“本应执行而没执行”的窗口计为漏调。
        #   * 策略 auto：机制被授权自动执行，未执行就是漏做；
        #   * 强制主模型义务（评审优化）：无论策略如何都必须由主模型真实答复；
        #   * 策略 advise：机制只物化义务并打印命令、不自动付费，未执行属于
        #     “已提示未采纳”，不是 agent 漏调（v9.30 起，旧口径把它算漏调，
        #     导致不适用/被用户禁止的 PLAN/CONSULT 窗口被误报）；
        #   * 策略 off：义务从未被要求执行，不计漏调。
        opened_value = _text(_policy_at_open(obligation, schedule).get("value"))
        required_primary = obligation_requires_primary(obligation)
        obligation["missed"] = (opened_value == "auto") or required_primary
        obligation.setdefault("responsible", "zcode")
        obligation.setdefault(
            "resolution_condition",
            "补做该窗口对应的认知判断，或在用户明确批准后放弃；"
            "补做/放弃都要写成新的认知事实，不能只改状态")
        basis = (
            f"窗口关闭（{_text(obligation.get('closed_reason')) or 'closed'}）时"
            f"仍未执行；策略={opened_value or 'unknown'}"
            + ("；强制主模型义务未执行，计为漏调" if required_primary
               else "；策略为 auto，义务本应自动执行，计为漏调"
               if opened_value == "auto"
               else "；策略为 advise，机制只物化命令、未要求自动执行，不计漏调"
               if opened_value == "advise"
               else "；策略为 off，义务未被要求执行，不计漏调"
               if opened_value == "off"
               else "；打开时的策略不可证（历史义务缺快照），按默认 advise"
                    " 不计漏调，但义务未执行的事实保留"))
        # 关闭窗口的这次命令如果用了命令级覆盖（如 `closure --cognition off`），
        # 必须写进依据：否则事后只能看到任务级策略（auto），无法解释“为什么这次
        # 收口没有执行”，也就无法区分“agent 漏做”与“调用方主动在这次命令里关掉”。
        closing_value = normalize_policy(closing_policy)
        if closing_value == "off" and opened_value != "off":
            basis += (f"；本次关闭命令的有效策略为 off"
                      + (f"（来源 {_text(closing_source)}）" if _text(closing_source) else "")
                      + "，义务在收口时未被调度")
        obligation["disposition_basis"] = basis
    elif kind == "skipped":
        obligation["missed"] = False
        obligation["terminal"] = "window-closed"
        obligation["disposition_basis"] = (
            f"窗口关闭（{_text(obligation.get('closed_reason')) or 'closed'}）时"
            f"策略={_text(_policy_at_open(obligation, schedule).get('value')) or 'unknown'}；"
            "按策略未要求执行")
    return True


def _mark_terminal(obligation: dict, *, now: str) -> None:
    """所有关闭路径都补齐 `finished_at`，避免只有部分 skip 路径有结束时间。"""
    if not _text(obligation.get("finished_at")):
        obligation["finished_at"] = now


def settle(obligation: dict, *, status: str, now: str, reason: str = "",
           schedule: dict | None = None) -> None:
    """结算义务：状态一旦落定（成功/失败/跳过/复用），窗口随即关闭。

    结算不是完成证明，只是“这个认知窗口已经有结果”。不关闭窗口会让已执行义务
    永远停在 open，收口时被误算成“关闭前仍未执行”，也会掩盖后续漏调的窗口边界。
    结算同时写一次终态处置（`schedule` 只用于读取当时策略快照）。
    """
    obligation["status"] = status
    _mark_terminal(obligation, now=now)
    if obligation.get("window") == "closed":
        _stamp_disposition(obligation, now=now, schedule=schedule)
        return
    obligation["window"] = "closed"
    obligation["closed_at"] = now
    obligation["closed_reason"] = str(reason or status)
    _stamp_disposition(obligation, now=now, schedule=schedule)


# ── 同步：把生命周期建议物化为义务、按事实关闭窗口 ────────────────────────
def _close(schedule: dict, obligation: dict, *, now: str, reason: str,
           closing_policy: str = "", closing_source: str = "") -> None:
    if obligation.get("window") == "closed":
        return
    obligation["window"] = "closed"
    obligation["closed_at"] = now
    obligation["closed_reason"] = reason
    _mark_terminal(obligation, now=now)
    _stamp_disposition(obligation, now=now, schedule=schedule,
                       closing_policy=closing_policy,
                       closing_source=closing_source)


def _advance_windows(schedule: dict, *, now: str) -> list[str]:
    """更晚窗口已经“满足”时，关闭更早仍未满足的窗口（漏调因此可见）。

    只在确实有更晚窗口成功执行/复用后才关闭：刚创建、被提示但未执行、预算耗尽
    都不关闭窗口，避免把“还没来得及做”误判成漏调。比较只在同一收口周期内进行：
    重开后的收口判断覆盖的是重开后的认知对象，不能追溯性地宣布上一周期的窗口
    已被覆盖。

    返回变更说明：关闭窗口本身会改变“漏调”事实，调用方按 `changes` 决定是否
    落盘；静默修改会让这条事实随内存副本一起丢失（观察到 missed 只在某些命令
    后才出现）。
    """
    changes: list[str] = []
    satisfied = [item for item in schedule["obligations"]
                 if isinstance(item, dict) and item.get("window") == "closed"
                 and _text(item.get("status")) == "satisfied"]
    if not satisfied:
        return changes
    # 收口综合判断覆盖了规划比较（B）与里程碑复盘（D）的认知对象：目标达成、
    # 方案是否仍成立、遗漏与下一阶段方向都已在收口判断里综合。**只要同周期的
    # E 窗口已满足就成立**，不能用“最早已满足窗口”的门槛去判断——启动 CONSULT
    # （A）几乎总在该周期内先满足，用 min() 会让这条覆盖永远不触发，最后一批
    # 进展刚打开 B/D 就收口时会白跑一次调用。
    closure_cycles = {obligation_cycle(item) for item in satisfied
                      if family_index(_text(item.get("family")))
                      == family_index("E")}
    frontiers: dict[int, int] = {}
    for item in satisfied:
        cycle = obligation_cycle(item)
        index = family_index(_text(item.get("family")))
        frontiers[cycle] = min(index, frontiers.get(cycle, index))
    for item in schedule["obligations"]:
        if not isinstance(item, dict) or item.get("window") != "open":
            continue
        cycle = obligation_cycle(item)
        family = family_index(_text(item.get("family")))
        if cycle in closure_cycles and _text(item.get("family")) in ("B", "D"):
            item["status"] = "skipped"
            item["skip_by"] = "closure-covered"
            item["skip_reason"] = "收口综合判断已覆盖该窗口的认知对象"
            item["finished_at"] = now
            _close(schedule, item, now=now, reason="closure-covered")
            changes.append(f"义务 {item.get('obligation_id')} 由收口判断覆盖")
            continue
        frontier = frontiers.get(cycle)
        if frontier is None or family >= frontier:
            continue
        _close(schedule, item, now=now, reason="superseded")
        changes.append(f"义务 {item.get('obligation_id')} 被更晚窗口取代（漏调）")
    return changes


def _expire_superseded(schedule: dict, state: dict, *, now: str) -> list[str]:
    """合同修订后，旧合同下未执行的义务不再适用：显式记为跳过（带原因）。

    不静默删除、也不改写成漏调：旧合同的“应调用”事实保留在审计里，但不进入新
    合同的覆盖率分母（分母只统计当前合同下的义务）。
    """
    current = _text(state.get("contract_sha256"))
    changes: list[str] = []
    for item in schedule["obligations"]:
        if not isinstance(item, dict) or item.get("window") != "open":
            continue
        recorded = _text(item.get("contract_sha256"))
        # 缺少合同指纹的历史义务按“覆盖当前合同”处理（宁可不重复付费），
        # 只有明确记录了旧合同指纹的才随修订失效。
        if not recorded or recorded == current:
            continue
        item["status"] = "skipped"
        item["skip_by"] = "contract-amended"
        item["skip_reason"] = "合同已修订：旧合同下的义务不再适用（未执行）"
        item["finished_at"] = now
        _close(schedule, item, now=now, reason="contract-amended")
        changes.append(f"义务 {item['obligation_id']} 因合同修订跳过")
    return changes


REUSE_FAMILIES = ("A", "C", "E")


def _supersede_older(schedule: dict, fresh: dict, *, now: str) -> list[str]:
    """同一 family+event 的旧窗口被新窗口取代：旧窗口记 skipped，而不是漏调。

    里程碑复盘（D）与方案规划（B）的实例随进展变化：如果不收掉旧窗口，每记录一次
    进展就多一个永久打开的义务，收口前会被成批记成“漏调”，也会让自动执行按记录
    次数重复付费。新窗口覆盖的是同一认知对象的最新事实，旧窗口从未执行的事实仍以
    `skip_by=superseded-by-newer` 留在审计里。执行中的窗口（in_flight / claimed）
    不动，避免打断正在跑的请求。
    """
    changes: list[str] = []
    family = _text(fresh.get("family"))
    event = _text(fresh.get("event"))
    if not family or not event:
        return changes
    for item in schedule["obligations"]:
        if not isinstance(item, dict) or item is fresh:
            continue
        if item.get("window") != "open":
            continue
        if _text(item.get("family")) != family or _text(item.get("event")) != event:
            continue
        if _text(item.get("status")) not in ("due", "claimed"):
            continue
        item["status"] = "skipped"
        item["skip_by"] = "superseded-by-newer"
        item["skip_reason"] = "同一认知窗口出现更新的进展：旧窗口未执行即被取代"
        item["finished_at"] = now
        _close(schedule, item, now=now, reason="superseded-by-newer")
        changes.append(f"义务 {item['obligation_id']} 被更新窗口取代（未执行）")
    return changes



def _collapse_duplicate_windows(schedule: dict, *, now: str) -> list[str]:
    """同一 family+event 只保留最新的一个打开窗口（含历史遗留的堆积）。

    新窗口取代旧窗口时已就地标记；这里处理“先于本逻辑产生的多条打开窗口”，
    避免它们在被更晚窗口关闭时成批记成漏调。只处理 due/claimed，in_flight 不动。
    """
    changes: list[str] = []
    groups: dict[tuple[str, str], list[dict]] = {}
    for item in schedule["obligations"]:
        if not isinstance(item, dict) or item.get("window") != "open":
            continue
        if _text(item.get("status")) not in ("due", "claimed"):
            continue
        key = (_text(item.get("family")), _text(item.get("event")))
        if not key[0] or not key[1]:
            continue
        groups.setdefault(key, []).append(item)
    for key, rows in groups.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda item: (_text(item.get("opened_at")),
                                    _text(item.get("obligation_id"))))
        for stale in rows[:-1]:
            stale["status"] = "skipped"
            stale["skip_by"] = "superseded-by-newer"
            stale["skip_reason"] = "同一认知窗口有更新的未执行窗口：旧的被取代"
            stale["finished_at"] = now
            _close(schedule, stale, now=now, reason="superseded-by-newer")
            changes.append(f"义务 {stale['obligation_id']} 被更新窗口取代（未执行）")
    return changes


def sync(schedule: dict, state: dict, advice: dict, *, now: str,
         closed: bool = False, policy: str = "",
         auto_execution: bool | None = None, origin: str = "",
         task_policy: str = "", command_policy: str = "",
         command_source: str = "") -> list[str]:
    """把当前建议物化为调度义务，并按已发生的事实关闭窗口。

    返回人类可读的变更说明（供状态历史/输出使用）。函数只改动传入的 schedule。

    策略分两个作用域，写入口不同：

    - `policy` / `task_policy`：**任务级**策略（`task_policy` 优先，缺省回退到
      `policy` 以兼容旧调用方）。只有它会写周期快照与义务的 `policy_at_open`；
    - `command_policy` / `command_source`：**本次命令**的有效策略（可能来自
      `--cognition` 或环境变量）。它只追加到 `policy_overrides` 审计环，绝不
      写快照、绝不成为后续命令的默认。

    单次 `cognition off` 只应影响本次命令是否执行义务，因此把覆盖写进任务级
    快照会让整条任务后续的 A/B/C/E 全部静默（v9.13.0 的真实缺陷）。
    `auto_execution` 记录“这次进程是否允许自动执行”，是某一时刻的观察事实。
    """
    changes: list[str] = []
    if not isinstance(schedule.get("obligations"), list):
        schedule["obligations"] = []
    cycle = current_cycle(state)
    task_value = _text(task_policy) or _text(policy)
    if note_policy(schedule, policy=task_value, auto_execution=auto_execution,
                   now=now, cycle=cycle):
        changes.append(f"认知调度策略（周期 {cycle}，任务级）："
                       f"{_text(task_value).lower()}"
                       + ("，允许自动执行" if auto_execution else
                          "，不自动执行" if auto_execution is False else ""))
    override = normalize_policy(command_policy)
    if override and override != normalize_policy(task_value):
        if note_policy_override(schedule, value=override,
                                task_policy=task_value,
                                command=origin or _text(origin),
                                source=command_source, now=now):
            changes.append(
                f"本次命令策略覆盖：{override}（只影响本次命令；任务级策略仍为 "
                f"{normalize_policy(task_value) or 'unknown'}）")
    changes.extend(_expire_superseded(schedule, state, now=now))
    changes.extend(_collapse_duplicate_windows(schedule, now=now))
    action = _text(advice.get("action"))
    family = _text(advice.get("family"))
    event = _text(advice.get("event"))
    instance = _text(advice.get("instance"))
    # 评审优化要求：建议层可能在 consult / reuse 两种动作下都命中（已有真实主模型
    # 答复时走复用），因此升级判定不依赖 action。
    review_opt = advice.get("review_optimization")
    if not isinstance(review_opt, dict):
        # 建议可能来自外部材料或手动路径，不带评审优化命中标记；此时按状态事实
        # 现算（确定性、零模型调用）。调度层不能因为“建议没写”就失去强制约束。
        review_opt = RP.review_optimization(state)
    required = bool(advice.get("require_primary_model")
                    or advice.get("review_optimization_required")
                    or (isinstance(review_opt, dict) and review_opt.get("hit")))
    required_model = (_text(advice.get("required_model"))
                      or _text((review_opt or {}).get("required_model")
                               if isinstance(review_opt, dict) else ""))
    # 建议层若能自己给出 A 窗口（评审优化强制路径），就走常规创建路径，保留它的
    # 问题与理由；其余事件入口（B/C/E、复用、手动材料）由调度层兜底保证 A 义务
    # 存在——两条路径最终落到同一套义务契约，不存在“某个入口可以绕过 A”。
    advice_is_primary_window = (action in ("consult", "plan", "review")
                               and family == "A"
                               and bool(advice.get("require_primary_model")))
    primary_change = ""
    if required and not advice_is_primary_window:
        primary_change = _ensure_primary_obligation(
            schedule, state, now=now, required_model=required_model,
            origin=origin)
        if primary_change == "created":
            changes.append("新增强制主模型 A 义务（事件入口统一补齐）")
        elif primary_change == "upgraded":
            changes.append("强制主模型 A 义务升级：固化规范模型身份")
        elif primary_change == "reopened":
            changes.append("强制主模型 A 义务重新打开：既有答复不能证明主模型身份")
    # 兜底刚建立/重开 A，或 A 仍未核销时，本命令不再追加 B/C/E 义务：一条命令
    # 最多一个义务、一次请求；A 结算后的下一次评估再按正常生命周期派生后续窗口。
    open_primary = any(
        isinstance(item, dict) and item.get("window") == "open"
        and _text(item.get("family")) == "A"
        and obligation_requires_primary(item)
        for item in schedule["obligations"])
    suppress_advice_window = (required and family != "A" and open_primary)
    # Dot 主导任务（`lifecycle_owner=dot`）：任务生命周期、PLAN 与收口判断由 Dot
    # 负责，SOL PLAN/CONSULT 窗口在架构上不适用，不物化这类义务（避免制造永远
    # 不会被执行的“幽灵义务”）。唯一例外是用户明确要求的评审优化强制主模型
    # 义务：它必须由主模型真实答复，不受生命周期归属影响。
    dot_led = _text(state.get("lifecycle_owner")).lower() == "dot"
    dot_led_suppresses = dot_led and not (required and family == "A")
    if action in ("consult", "plan", "review") \
            and family in RP.COGNITION_FAMILIES \
            and event and not suppress_advice_window \
            and not dot_led_suppresses:
        existing = find_obligation(state, family=family, event=event,
                                   instance=instance)
        if existing is None or existing.get("contract_sha256") != \
                _text(state.get("contract_sha256")):
            obligation = _new_obligation(state, advice, now=now, origin=origin)
            obligation["obligation_id"] = _next_obligation_id(schedule)
            # 打开时点策略：note_policy 已在本轮同步开头记录当前策略，这里把
            # “打开这一刻生效什么”固化到义务上，后续策略变更不覆盖它。
            current_policy = policy_snapshot(schedule, cycle)
            if _text(current_policy.get("value")):
                obligation["policy_at_open"] = {
                    "value": _text(current_policy.get("value")),
                    "auto_execution": current_policy.get("auto_execution"),
                    "at": _text(current_policy.get("at")),
                }
            changes.extend(_supersede_older(schedule, obligation, now=now))
            schedule["obligations"].append(obligation)
            changes.append(
                f"新增调度义务 {obligation['obligation_id']}"
                f"（{family}/{event}）")
        else:
            # 评审优化要求是单向升级：同一窗口的义务升级，不另建付费对象。
            # “已证明”只认证据：义务必须有 required_model，且既有调用记录真实成功、
            # 无兜底、实际模型与要求一致（旧记录缺模型身份不能自动推断为已满足）。
            proved = _satisfied_by_primary(state, existing)
            # 合法的非答复终态（用户明确放弃 / 外部阻塞 / 被新计划取代）不容许被
            # 重新打开：否则收口同步会把用户的放弃改写成“未执行”，或一次普通
            # 刷新让强制要求静默消失。
            terminal_skip = (existing.get("status") == "skipped"
                             and _text(existing.get("skip_by"))
                             in PRIMARY_SKIP_SOURCES)
            if required and existing.get("window") == "closed" \
                    and not terminal_skip \
                    and not (existing.get("status") == "satisfied" and proved):
                # 已关闭但不足以证明主模型答复：重新打开同一义务（幂等，
                # 旧尝试/失败/原终态写入 reopen_history 供审计）。
                if _reopen_for_primary(existing, now=now,
                                       required_model=required_model):
                    changes.append(
                        f"义务 {existing['obligation_id']} 重新打开："
                        "既有答复不能证明主模型身份")
                _refresh(existing, advice, now=now)
            else:
                upgrade = required and not obligation_requires_primary(existing)
                if _refresh(existing, advice, now=now):
                    existing["refreshed_at"] = now
                if upgrade and obligation_requires_primary(existing):
                    changes.append(
                        f"义务 {existing['obligation_id']} 升级为强制主模型答复"
                        "（单向，不降级）")
    elif action == "reuse":
        # 复用即满足：同一认知对象已有有效结论，不需要再付费。复用只能满足
        # “已被覆盖的模式”对应的义务：CONSULT 的 A/C/E 与 PLAN 的 B。
        covered = advice.get("covered") or {}
        # 评审优化义务只认“真实主模型答复”的复用：兜底降级结论即使同材料也
        # 不能用来核销这次要求（`reuse_primary_ok` 由建议层按调用记录判定）。
        reuse_primary_ok = advice.get("reuse_primary_ok", True)
        for item in schedule["obligations"]:
            if not isinstance(item, dict):
                continue
            if item.get("window") != "open":
                # 已关闭义务只做单向升级（补录评审优化意图后的既有结论）。强制要求
                # 只落在 A 窗口：B/C/E 是普通生命周期窗口，不因为评审优化被改成
                # 只认主模型（否则一次识别会额外打开多次付费义务）。只处理当前
                # 合同：旧合同的 A 义务保持原样（审计保留，不重新打开）。
                if required and _text(item.get("family")) == "A" \
                        and _text(item.get("contract_sha256")) == \
                        _text(state.get("contract_sha256")):
                    changed = False
                    if not _text(item.get("required_model")) and required_model:
                        item["required_model"] = required_model
                        item["required_model_at"] = now
                        changed = True
                    if item.get("status") == "satisfied" \
                            and _satisfied_by_primary(state, item):
                        if not obligation_requires_primary(item):
                            item["review_optimization"] = True
                            item["require_primary_model"] = True
                            item["upgraded_at"] = now
                            item["upgrade_reason"] = (
                                "补录评审优化意图：既有答复已是真实主模型，"
                                "义务升级为强制主模型答复（只升不降）")
                            changed = True
                        if changed:
                            changes.append(
                                f"义务 {item['obligation_id']} 升级为强制主模型答复"
                                "（既有答复已满足）")
                    elif item.get("status") == "skipped" \
                            and _text(item.get("skip_by")) in PRIMARY_SKIP_SOURCES:
                        # 用户放弃/外部阻塞/被取代是合法终态：不因补录意图重开。
                        pass
                    elif _reopen_for_primary(item, now=now,
                                             required_model=required_model):
                        changes.append(
                            f"义务 {item['obligation_id']} 重新打开："
                            "既有答复不能证明主模型身份")
                    elif changed:
                        changes.append(
                            f"义务 {item['obligation_id']} 补齐规范模型身份")
                continue
            if obligation_requires_primary(item):
                # 复用同样受模型身份约束：必须能定位到真实调用记录，且该记录
                # 通过唯一权威判定（成功、无兜底、实际模型 == 义务要求的模型）。
                probe = dict(item)
                probe["call_id"] = _text(advice.get("call_id"))
                probe["reuse_of"] = ""
                if not reuse_primary_ok or not _satisfied_by_primary(state, probe):
                    continue
            row_family = _text(item.get("family"))
            if row_family in REUSE_FAMILIES and covered.get("CONSULT"):
                pass
            elif row_family == "B" and covered.get("PLAN"):
                pass
            else:
                continue
            item["status"] = "satisfied"
            item["source"] = "reuse"
            item["reuse_of"] = _text(advice.get("call_id") or "subject-reuse")
            item["finished_at"] = now
            _close(schedule, item, now=now, reason="reuse")
            changes.append(f"义务 {item['obligation_id']} 由复用满足")
    if closed:
        # 收口前先把“更晚窗口已满足”的事实结算掉：否则更早的里程碑窗口会被
        # 直接 close 成漏调，而它其实已被收口判断覆盖。
        changes.extend(_advance_windows(schedule, now=now))
        # 本次收口命令的有效策略（命令级覆盖优先）：只用于写清“为什么收口时
        # 没有执行”，不写任务级策略与快照。
        closing_value = normalize_policy(command_policy) or normalize_policy(task_value)
        closing_source = _text(command_source)
        # 用户原始意图的授权方向：明确禁止的模式不可能被“补做”满足，收口时按
        # not-authorized 结算（终态、不算漏调、不阻断收口），拒绝原话一并留档。
        intent_auth = RP.call_authorization(state)
        for item in schedule["obligations"]:
            if not isinstance(item, dict) or item.get("window") != "open":
                continue
            if obligation_requires_primary(item) \
                    and str((intent_auth.get("modes") or {}).get(
                        _text(item.get("mode")) or "CONSULT") or "") == "denied":
                quotes = [str(row.get("quote") or "")
                          for row in intent_auth.get("denials") or []
                          if (_text(item.get("mode")) or "CONSULT")
                          in (row.get("modes") or [])]
                item["status"] = "skipped"
                item["skip_by"] = "not-authorized"
                item["skip_reason"] = (
                    "用户原始意图明确不授权该模式的模型调用"
                    + (f"（{quotes[0][:160]}）" if quotes else "")
                    + "：义务不可能被补做满足，收口按用户禁令结算")
                item["finished_at"] = now
                _close(schedule, item, now=now, reason="not-authorized",
                       closing_policy=closing_value,
                       closing_source=closing_source)
                changes.append(
                    f"义务 {item['obligation_id']} 未授权（用户禁止），收口时跳过")
                continue
            if dot_led and not obligation_requires_primary(item) \
                    and _text(_policy_at_open(item, schedule).get("value")) \
                    != "auto":
                # Dot 主导：普通 A/B/C/E 窗口在架构上不适用（生命周期判断由 Dot
                # 负责），收口时按“不适用”结算，不写成未执行的漏调。
                # 例外：窗口打开时策略为 auto——那一刻义务确实被要求自动执行，
                # 归属变更只影响之后不再物化，不能把已成立的真实漏调改判成
                # “不适用”（F2）。
                item["status"] = "skipped"
                item["skip_by"] = "not-applicable"
                item["skip_reason"] = (
                    "Dot 主导任务：SOL PLAN/CONSULT 窗口在架构上不适用"
                    "（任务判断由 Dot 负责）")
                item["finished_at"] = now
                _close(schedule, item, now=now, reason="not-applicable",
                       closing_policy=closing_value,
                       closing_source=closing_source)
                changes.append(
                    f"义务 {item['obligation_id']} 不适用（Dot 主导），收口时跳过")
                continue
            if _text(item.get("status")) in ("due", "claimed") \
                    and _text(item.get("level")) != "recommended":
                # 非必需窗口（历史 optional 义务）收口时按“合理跳过”结算：
                # 漏调只统计确实应当执行而未执行的窗口。
                item["status"] = "skipped"
                item["skip_by"] = "not-required"
                item["skip_reason"] = "非必需认知窗口：任务收口时按合理跳过结算"
                item["finished_at"] = now
                _close(schedule, item, now=now, reason="not-required",
                       closing_policy=closing_value,
                       closing_source=closing_source)
                changes.append(f"义务 {item['obligation_id']} 非必需，收口时跳过")
                continue
            _close(schedule, item, now=now, reason="task-closed",
                   closing_policy=closing_value,
                   closing_source=closing_source)
    elif action != "none":
        changes.extend(_advance_windows(schedule, now=now))
    return changes


def summary(state: dict) -> dict:
    """给 evaluate/status 的只读摘要：未闭合义务与下一条可执行项。"""
    rows = obligations(state)
    raw = schedule_raw(state)
    pending = [item for item in rows
               if isinstance(item, dict) and item.get("window") == "open"
               and _text(item.get("status")) in ("due", "claimed", "in_flight")]
    missed = [item for item in rows if isinstance(item, dict) and is_missed(item)]
    next_item = due_obligations(state)
    # 终态处置与周期分布只是可观测值：它们不进入 total/pending/missed，也不参与
    # 覆盖率分母；历史义务没有持久化处置时按窗口事实现算，不改历史状态。
    dispositions = {kind: 0 for kind in DISPOSITION_KINDS}
    by_cycle: dict[int, dict] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        cycle = obligation_cycle(item)
        row = by_cycle.setdefault(cycle, {
            "cycle": cycle, "obligations": 0, "open": 0, "missed": 0,
            "dispositions": {kind: 0 for kind in DISPOSITION_KINDS}})
        row["obligations"] += 1
        if item.get("window") == "open":
            row["open"] += 1
        if is_missed(item):
            row["missed"] += 1
        disposition = obligation_disposition(item, raw)
        if disposition["kind"]:
            dispositions[disposition["kind"]] += 1
            row["dispositions"][disposition["kind"]] += 1
    current = current_cycle(state)
    record = task_policy_record(state)
    return {
        "schema": SCHEDULE_SCHEMA,
        "total": len(rows),
        "pending": len(pending),
        "missed": len(missed),
        "cycle": current,
        # `task_policy` 是任务级策略的唯一权威口径；`policy` 是本周期的策略快照
        # （历史任务只读兼容）。`command_overrides` 只统计命令级覆盖次数。
        "task_policy": record.get("value") or "",
        "task_policy_record": record,
        "command_overrides": len(raw.get("policy_overrides") or [])
        if isinstance(raw, dict) else 0,
        "policy": policy_snapshot(raw, current),
        "dispositions": dispositions,
        "by_cycle": [by_cycle[key] for key in sorted(by_cycle)],
        "pending_obligations": [
            {"obligation_id": item.get("obligation_id"),
             "family": item.get("family"), "event": item.get("event"),
             "stage": item.get("stage"), "level": item.get("level"),
             "status": item.get("status"),
             "opened_by": _text(item.get("opened_by")),
             "cycle": obligation_cycle(item)}
            for item in pending],
        "next": ({"obligation_id": next_item[0].get("obligation_id"),
                  "family": next_item[0].get("family"),
                  "event": next_item[0].get("event"),
                  "mode": next_item[0].get("mode"),
                  "stage": next_item[0].get("stage"),
                  "opened_by": _text(next_item[0].get("opened_by"))}
                 if next_item else None),
    }


# ── 可直接执行的命令 ──────────────────────────────────────────────────────
def audit_rows(state: dict) -> list[dict]:
    """逐条义务的只读审计视图：状态、终态处置、责任方、解除条件、漏调口径。

    用于回答“这条未执行义务为什么没做、谁该做、什么条件下才算解决”。
    只读：不补写任何历史行；缺失的终态事实按窗口事实现算。
    """
    raw = schedule_raw(state)
    rows: list[dict] = []
    for item in obligations(state):
        if not isinstance(item, dict):
            continue
        disposition = obligation_disposition(item, raw)
        opened = _policy_at_open(item, raw)
        # 历史行没有持久化责任方/解除条件时按窗口事实现算（只读），保证 SO6 这类
        # 旧义务也能回答“为什么没做、谁该做、什么条件下才算解决”。
        responsible = _text(item.get("responsible"))
        resolution = _text(item.get("resolution_condition"))
        if disposition.get("kind") == "not-executed":
            responsible = responsible or "zcode"
            resolution = resolution or (
                "补做该窗口对应的认知判断，或在用户明确批准后放弃；"
                "补做/放弃都要写成新的认知事实，不能只改状态")
        rows.append({
            "obligation_id": _text(item.get("obligation_id")),
            "family": _text(item.get("family")),
            "event": _text(item.get("event")),
            "stage": _text(item.get("stage")),
            "cycle": obligation_cycle(item),
            "mode": _text(item.get("mode")),
            "level": _text(item.get("level")),
            "status": _text(item.get("status")),
            "window": _text(item.get("window")),
            "opened_at": _text(item.get("opened_at")),
            "opened_by": _text(item.get("opened_by")),
            "closed_at": _text(item.get("closed_at")),
            "closed_reason": _text(item.get("closed_reason")),
            "finished_at": _text(item.get("finished_at")),
            "disposition": disposition.get("kind") or "",
            "disposition_reason": disposition.get("reason") or "",
            "disposition_basis": _text(item.get("disposition_basis")),
            "policy_at_open": _text(opened.get("value")) or "unknown",
            "policy_auto_execution": opened.get("auto_execution"),
            "responsible": responsible,
            "resolution_condition": resolution,
            "missed": is_missed(item),
            "call_id": _text(item.get("call_id")),
            # 强制义务的模型身份：null 表示无该要求。审计要说清“只认哪个模型”，
            # 否则无法判断一条 satisfied 是否真的由主模型答复。
            "require_primary_model": obligation_requires_primary(item),
            "required_model": _text(item.get("required_model")),
            "failure": _text(item.get("failure")),
            "skip_by": _text(item.get("skip_by")),
            "skip_reason": _text(item.get("skip_reason")),
        })
    return rows


def audit_summary(state: dict) -> dict:
    """审计汇总：未执行/未终结/漏调各多少，并给出责任与解除条件覆盖缺口。"""
    rows = audit_rows(state)
    unexecuted = [row for row in rows if row["disposition"] == "not-executed"]
    open_rows = [row for row in rows if row["window"] == "open"]
    dangling = [row for row in rows
                if row["window"] == "closed" and not row["disposition"]]
    missing_audit = [row for row in rows
                     if row["disposition"] == "not-executed"
                     and not (row["responsible"] and row["resolution_condition"])]
    # 状态与 `cognition-audit.jsonl` 的一致性：调用记录说审计写失败时，台账里
    # 只有状态事实、没有对应审计行。这里只读列出缺口，不补写、不改终态。
    calls = [item for item in state.get("cognition_calls") or []
             if isinstance(item, dict)]
    audit_gaps = [str(item.get("call_id") or item.get("review_id")
                      or item.get("advisory_id") or "")
                  for item in calls if item.get("audit_written") is False]
    return {
        "schema": "copilot-cognition-audit/v1",
        "total": len(rows),
        "open": len(open_rows),
        "unexecuted": len(unexecuted),
        "dangling": len(dangling),
        "missing_audit": len(missing_audit),
        "missed": len([row for row in rows if row["missed"]]),
        "calls_without_audit": len(audit_gaps),
        "audit_gap_call_ids": audit_gaps[:20],
        "rows": rows,
    }


# ── 自动材料（结构化、确定性、限长）────────────────────────────────────────
def _evidence_rows(state: dict, limit: int = 40) -> list[str]:
    rows = []
    for item in state.get("evidence") or []:
        if not isinstance(item, dict) or item.get("dropped"):
            continue
        rows.append(f"- {item.get('id')} [{_text(item.get('kind')) or 'file'}] "
                    f"{_text(item.get('note'))[:160]}")
    return rows[:limit]


def _action_rows(state: dict) -> list[str]:
    rows = []
    for item in state.get("actions") or []:
        if not isinstance(item, dict):
            continue
        result = _text(item.get("result"))
        rows.append(f"- {item.get('id')} [{_text(item.get('status')) or 'pending'}] "
                    f"{_text(item.get('title'))[:80]}"
                    + (f" → {result[:160]}" if result else ""))
    return rows


def _criteria_rows(state: dict) -> list[str]:
    rows = []
    for item in (state.get("contract") or {}).get("criteria") or []:
        if not isinstance(item, dict):
            continue
        rows.append(f"- {item.get('criterion_id')} "
                    f"[{_text(item.get('status')) or 'pending'}] "
                    f"{_text(item.get('description'))[:200]}")
    return rows


def _delta_rows(state: dict, obligation: dict) -> list[str]:
    """本次相对最后一次认知调用的实质变化（只列可归因事实）。"""
    calls = [item for item in state.get("cognition_calls") or []
             if isinstance(item, dict) and item.get("status") == "completed"]
    if not calls:
        return ["- 本任务尚无已完成的认知调用：这是该窗口的首次判断。"]
    last = max(calls, key=lambda item: _text(item.get("created_at")))
    rows = []
    current = RP.cognition_event_snapshot(state)
    previous = last.get("cognition_event_snapshot") or {}
    if previous:
        new_regressed = [x for x in current["regressed"]
                         if x not in set(previous.get("regressed") or [])]
        invalidated = [x for x in (previous.get("met") or [])
                       if x not in set(current["met"])]
        new_replans = [x for x in current["replans"]
                       if x not in set(previous.get("replans") or [])]
        if new_regressed:
            rows.append("- 修复后复现的 finding：" + "、".join(new_regressed))
        if invalidated:
            rows.append("- 回退为未核销的完成条件：" + "、".join(sorted(invalidated)))
        if new_replans:
            rows.append("- 新增重规划工作项：" + "、".join(new_replans))
        new_decisions = [x for x in current["decisions"]
                         if x not in set(previous.get("decisions") or [])]
        if new_decisions:
            rows.append("- 新增未决决策：" + "、".join(new_decisions))
        previous_blocks = {str(item.get("block_id")): item
                           for item in previous.get("blocks") or []
                           if isinstance(item, dict)}
        changed_blocks = [item for item in current.get("blocks") or []
                          if item.get("active")
                          and previous_blocks.get(str(item.get("block_id"))) != item]
        if changed_blocks:
            rows.append("- 未解除阻塞发生变化：" + "、".join(
                str(item.get("block_id")) for item in changed_blocks))
        if previous.get("contract_sha256") and \
                previous["contract_sha256"] != current["contract_sha256"]:
            rows.append("- 合同指纹已变化：旧结论不覆盖当前合同。")
        if previous.get("risk") != current.get("risk"):
            rows.append(f"- 风险等级：{previous.get('risk') or '-'} → "
                        f"{current.get('risk') or '-'}")
    previous_evidence = set(previous.get("evidence_ids") or [])
    current_evidence = [str(item.get("id")) for item in state.get("evidence") or []
                        if isinstance(item, dict) and not item.get("dropped")]
    added = [eid for eid in current_evidence if eid not in previous_evidence]
    if added:
        rows.append("- 新增证据（仅身份，不自动视为实质变化）：" + "、".join(added))
    if not rows:
        rows.append("- 自上次调用以来没有可归因的实质变化。")
    return rows


def _intent_lines(state: dict) -> list[str]:
    """原始意图区块：只陈述是否登记，不把目标摘要伪装成原始意图。"""
    intent = _text(state.get("intent"))
    if not intent:
        return ["- 原始意图：未登记（按目标、合同与声明触发分类；不得据此假定"
                "用户只要求了合同摘要所述的范围）。"]
    return [
        f"- 原始意图（{_text(state.get('intent_source')) or 'explicit'}，"
        f"{len(intent)} 字符，sha={_text(state.get('intent_sha256'))[:16]}…）：",
        "",
        *["  " + line for line in intent.splitlines()[:40]],
    ]


def _outcome_rows(state: dict) -> list[str]:
    """E 阶段的成果事实：条件、工作项、证据与未闭合问题的可复核计数。"""
    criteria = [item for item in (state.get("contract") or {}).get("criteria") or []
                if isinstance(item, dict)]
    met = [item for item in criteria
           if _text(item.get("status")) == "met"]
    actions = [item for item in state.get("actions") or []
               if isinstance(item, dict)]
    done = [item for item in actions
            if _text(item.get("status")) in RP.TERMINAL_STATUSES]
    evidence = [item for item in state.get("evidence") or []
                if isinstance(item, dict) and not item.get("dropped")]
    ledger = state.get("finding_ledger") or {}
    open_findings = [item for item in ledger.get("items") or []
                     if isinstance(item, dict)
                     and _text(item.get("status")) in ("open", "regressed")]
    rows = [
        f"- 完成条件：{len(met)}/{len(criteria)} 已核销",
        f"- 工作项：{len(done)}/{len(actions)} 终态",
        f"- 已登记证据：{len(evidence)} 条",
        f"- 未闭合 finding：{len(open_findings)} 条",
        f"- 收口状态：{'已收口' if (state.get('closure') or {}).get('closed') else '未收口'}",
    ]
    if open_findings:
        rows.append("- 未闭合问题：" + "、".join(
            f"{item.get('finding_id')}({item.get('severity')})"
            for item in open_findings[:10]))
    return rows


def _site_block(state: dict, out: dict | None = None,
                exclude: list[str] | None = None) -> list[str]:
    """工程现场事实（只读、确定性、可降级）：让认知看到判断所依赖的现场是否仍成立。

    失败不允许阻断认知材料生成：采集不可用时显式写明“未采集”，而不是让材料里
    悄悄缺少现场、被当成“现场没有问题”。`out`（可选）回填采集状态与摘要，供调用
    方登记到认知记录里，避免为了拿摘要而二次采集。
    """
    workspace = _text(state.get("workspace"))
    header = ["## 工程现场事实（Copilot 自动采集）", ""]

    def _fill(status: str, digest: str = "", chars: int = 0) -> None:
        if out is not None:
            out["site_status"] = status
            out["site_digest"] = digest
            out["site_chars"] = chars

    if not workspace or not os.path.isdir(workspace):
        _fill("no-workspace")
        return header + [
            "- 未采集：任务未绑定工作区或工作区不可读；不得据此假定现场状态。",
            "",
        ]
    try:
        import context_engine as CE  # 惰性导入：只有生成材料时才付加载成本
        result = CE.site_digest(workspace, state=state, include_recall=True,
                                exclude=exclude)
    except Exception as exc:  # noqa: BLE001 - 现场采集是增益能力，不是材料准入
        _fill("failed")
        return header + [
            f"- 采集失败（{type(exc).__name__}）：不得据此假定现场状态；"
            "需要时由主代理在 --materials 中补充现场事实。",
            "",
        ]
    if str(result.get("text") or "").strip().startswith("## "):
        # site_digest 自带同级标题（含“确定性采集”口径）：直接沿用，避免材料里
        # 出现两个相邻标题把同一件事说两遍。
        lines = str(result["text"]).rstrip().splitlines()
    else:
        lines = header + [str(result.get("text") or "").rstrip()]
    for note in (result.get("notes") or [])[:3]:
        lines.append(f"- 采集说明：{note}")
    lines.append("")
    _fill(str(result.get("status") or ""), str(result.get("digest") or ""),
          len("\n".join(lines)))
    return lines


def build_materials(state: dict, obligation: dict, *,
                    max_chars: int = DEFAULT_MATERIALS_CHARS,
                    readiness: dict | None = None,
                    site: bool = False,
                    site_out: dict | None = None,
                    site_exclude: list[str] | None = None) -> str:
    """从状态生成认知材料：结构化、确定性排序、限长、不含敏感载荷。

    材料不是状态转储：它必须回答“本次需要判断什么、相对上次变了什么”。信息不足
    时显式标注，而不是用套话制造形式化覆盖。`readiness`（最终工程验证准入事实）
    由调用方算好后传入，收口材料据此写明验证摘要与各项验证状态。`site=True` 时
    追加确定性现场事实（Git 基线/改动内容摘要/证据一致性/历史线索）；现场是
    “判断所依赖的事实”，不是新的任务状态，也不改变任何门禁。`site_out` 回填现场
    采集状态与摘要，供调用方登记到认知记录（不二次采集）。
    """
    event = _text(obligation.get("event")) or "startup"
    family = _text(obligation.get("family")) or "C"
    # 历史判断与未处理议程：让认知判断做增量，而不是从零重问同一问题。只取
    # 最近三次判断的核心结论与采纳状态，不注入完整回复。
    prior = RP.prior_cognition(state.get("cognition_calls"), limit=3)
    agenda = RP.open_agenda(state.get("cognition_calls"))
    prior_lines: list[str] = []
    if prior:
        prior_lines = ["", "## 上次认知判断与采纳", ""]
        for item in prior:
            line = (f"- {item['call_id']}（{item['mode']}/{item['stage']}，采纳："
                    f"{item['acceptance']}"
                    + (f"，决策：{item['decision']}" if item["decision"] else "")
                    + f"）：{item['judgment'] or '（无判断文本）'}")
            if item["delta"]:
                line += f"；实际差异：{item['delta']}"
            prior_lines.append(line)
    agenda_lines: list[str] = []
    if agenda:
        agenda_lines = ["", "## 未处理议程（上次认知提出，仍相关才继续判断）", ""]
        agenda_lines += [f"- [{entry['kind']}] {entry['text']}"
                         for entry in agenda]
    lines = [
        f"# 认知{family} 阶段材料（{_text(obligation.get('mode'))} / "
        f"{_text(obligation.get('stage'))}）",
        "",
        f"- 材料口径：{MATERIALS_SCHEMA}",
        "",
        "## 本次需要判断的事项",
        "",
        _text(obligation.get("question")) or RP.question_for(event),
        "",
        "## 触发事实与前后变化",
        "",
        f"- 生命周期窗口：{family}（{event}）",
        f"- 触发原因：{_text(obligation.get('reason')) or RP.COGNITION_EVENTS.get(event, '-')}",
        *_delta_rows(state, obligation),
        *prior_lines,
        *agenda_lines,
        "",
        "## 用户原始任务意图",
        "",
        *_intent_lines(state),
        "",
        *(_site_block(state, site_out, site_exclude) if site else []),
        "## 任务目标与合同约束",
        "",
        f"- 目标：{_text(state.get('goal'))}",
        f"- 类型：{_text(state.get('task_kind')) or RP.DEFAULT_TASK_KIND}"
        f" · 风险：{_text(state.get('risk')) or '-'}",
        # 合同正文存放在 `done_criteria_text`（与合同指纹同源）；`body` 是不存在的
        # 键，读取它会让每份材料都印出 “None”，认知因此看不到合同正文。
        "- 合同正文摘要：" + (_contract_body(state)[:800] or "（未登记）"),
        "- 声明触发：" + ("、".join(
            _text(item.get("name"))
            for item in state.get("admission_triggers") or []
            if isinstance(item, dict) and item.get("name")) or "无"),
        "- 授权边界与已知约束："
        + (_text((state.get("contract") or {}).get("boundaries"))[:600]
           or "合同未单独声明边界；按任务目标与既有授权范围执行"),
        "",
    ]
    if family == "B":
        # B 的材料必须能支撑“比较方案”：已有 A 结论（见上）+ 调查事实。
        # 候选方案只来自状态里已登记的事实，不由 Copilot 生成新方案。
        lines += [
            "## 调查事实与候选方案",
            "",
            "### 已登记的现场事实",
            "",
            *(_evidence_rows(state, limit=20) or ["- 尚未登记证据"]),
            "",
            "### 候选方案来源",
            "",
            "- 候选方案必须来自用户意图、合同约束与上述现场事实；材料未列出的",
            "  方案视为未调查，不得用泛化最佳实践代替真实取舍。",
            "",
        ]
    if family == "C":
        lines += [
            "## 本次决策问题与新增事实",
            "",
            "- 本次只判断与上次结论不同的部分：既有结论仍然成立的部分不需要重复",
            "  论证；如认为旧结论已失效，请指出证据与影响范围。",
            "",
        ]
    if family == "E" or _text(obligation.get("stage")) == "closure":
        lines += [
            "## 最终成果与完成情况",
            "",
            *_outcome_rows(state),
            "",
        ]
    lines += [
        "## 完成条件",
        "",
        *(_criteria_rows(state) or ["- 无"]),
        "",
        "## 计划与工作项",
        "",
        *(_action_rows(state) or ["- 尚未登记计划"]),
        "",
        "## 关键证据（身份与备注）",
        "",
        *(_evidence_rows(state) or ["- 尚未登记证据"]),
    ]
    policy = (state.get("contract") or {}).get("test_policy") or {}
    lines += ["", "## 必要测试（合同约定）", ""]
    if policy.get("required"):
        commands = [str(item).strip() for item in policy.get("commands") or []
                    if str(item).strip()]
        lines.append("- 合同要求执行：" + ("；".join(commands) or "未声明命令"))
        if isinstance(readiness, dict):
            lines.append("- 验证证据："
                         + ("已登记（来源 "
                            + _text(readiness.get("tests_source"))
                            + "）" if readiness.get("required_tests_completed")
                            else "尚未登记"))
    else:
        lines.append("- 合同未要求执行测试（不适用）")
    if family == "E" or _text(obligation.get("stage")) == "closure":
        lines += ["", "## 最终验证状态（收口准入事实）", ""]
        if isinstance(readiness, dict):
            lines += [
                f"- 最终验证摘要：{_text(readiness.get('digest'))}"
                f"（义务实例 {_text(obligation.get('instance'))}）",
                "- 工作项全部终态："
                + ("是" if readiness.get("all_actions_terminal") else "否"),
                "- 完成条件全部核销且证据齐全："
                + ("是" if readiness.get("criteria_satisfied") else "否"),
                "- 收口门禁（不含用户对质量报告的接受）："
                + ("通过" if readiness.get("verification_passed") else "未通过"),
                "- 验证准入：" + ("已完成" if readiness.get("ready")
                                  else "未完成（" + "；".join(
                                      _text(item) for item in
                                      readiness.get("blockers") or [])
                                  + "）"),
            ]
        else:
            lines.append("- 最终验证摘要：未提供（不得据此假定验证已完成）")
    blocked = [item for item in state.get("blocks") or []
               if isinstance(item, dict) and not item.get("resolved_at")]
    if blocked:
        lines += ["", "## 阻塞", ""]
        lines += [f"- {item.get('block_id')}：{_text(item.get('reason'))[:200]}"
                  f"（需要：{_text(item.get('needs'))[:120]}）" for item in blocked]
    ledger = state.get("finding_ledger") or {}
    items = [item for item in ledger.get("items") or []
             if isinstance(item, dict)
             and _text(item.get("status")) in ("open", "regressed", "fixed")]
    if items:
        lines += ["", "## 未闭合 finding", ""]
        lines += [f"- {item.get('finding_id')} [{_text(item.get('status'))}] "
                  f"{_text(item.get('summary'))[:160]}" for item in items[:20]]
    lines += [
        "",
        "## 输入说明",
        "",
        "以上材料由 Copilot 从任务状态自动生成：只含目标、合同、条件、工作项状态、"
        "证据身份与可归因的变化，不含仓库正文、日志或凭据。若判断所需信息不足，"
        "请在 unverified 中明确列出，不要猜测。",
        "",
    ]
    text = "\n".join(lines)
    if len(text) > max_chars:
        # 截断必须在稳定位置并显式标注，避免静默丢信息。
        text = text[:max_chars] + \
            f"\n\n[材料已按 {max_chars} 字符上限截断：需要更多信息请由主代理补充 --materials]"
    return text


# ── 覆盖率统计 ────────────────────────────────────────────────────────────
def _usage(record: dict) -> dict:
    usage = record.get("usage") or {}
    try:
        return {"tokens": int(usage.get("total_tokens") or 0),
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0)}
    except (TypeError, ValueError):
        return {"tokens": 0, "input_tokens": 0, "output_tokens": 0}


def _call_subject(record: dict) -> str:
    """重复调用判定用的认知对象键：优先显式 subject，退化到上下文/材料摘要。"""
    for name in ("subject", "subject_sha256", "context_sha256",
                 "materials_sha256"):
        value = _text(record.get(name))
        if value:
            return value
    return ""


def _reasoning_tokens(record: dict) -> int:
    usage = record.get("usage") or {}
    try:
        return int(usage.get("reasoning_tokens") or 0)
    except (TypeError, ValueError):
        return 0


def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1,
                       int((len(ordered) - 1) * fraction + 0.5)))
    return ordered[index]


def _window_covered(rows: dict) -> int:
    """任务级窗口的覆盖计数：每个任务/窗口最多计 1 次（满足＝执行或复用）。

    分子必须与分母同单位。任务级窗口（A 启动 / B 规划 / E 收口）的分母是
    “该窗口对本任务是否适用”（0/1），因此分子也只能是 0/1；直接取满足义务的
    条数会把多轮 reopen 的多次收口判断算成 `rate=3.0`（3 次收口 ÷ 1 个任务）。
    义务条数仍完整保留在 `by_family[...]["satisfied"]`，用于解释“覆盖了几次”。
    """
    return 1 if rows["satisfied"] else 0


def task_stats(state: dict) -> dict:
    """单个任务的调度覆盖率与口径；分母显式，跳过与漏调分开统计。

    两个口径必须一致：任务级窗口（A/B/E）的分母是“是否适用”（0/1），分子也是
    0/1；事件窗口（C）的分母是适用义务条数，合理跳过的窗口不进入分母。
    """
    rows = [item for item in obligations(state) if isinstance(item, dict)]
    calls = [item for item in state.get("cognition_calls") or []
             if isinstance(item, dict)]
    # v9.10 更名前的 SOL 调用是只读历史：单独计数，不并入 cognition 指标，
    # 也不进入任何分子分母，避免改写历史口径或制造“漏调”。
    legacy_calls = [item for item in state.get("sol_calls") or []
                    if isinstance(item, dict)]
    legacy_by_mode: dict[str, int] = {}
    for item in legacy_calls:
        mode = _text(item.get("mode")).upper() or "-"
        legacy_by_mode[mode] = legacy_by_mode.get(mode, 0) + 1
    completed = [item for item in calls if item.get("status") == "completed"]
    failed_calls = [item for item in calls if item.get("status") == "failed"]
    request_attempted = [item for item in calls
                         if item.get("request_attempted") is True]
    response_received = [item for item in calls
                         if item.get("send_observed") == "response_received"]
    send_unknown = [item for item in calls
                    if item.get("request_attempted") is True
                    and item.get("send_observed") == "unknown"]
    send_not_attempted = [item for item in calls
                          if item.get("request_attempted") is False]
    admission = RP.plan_admission(
        state, triggers=[_text(t.get("name"))
                         for t in state.get("admission_triggers") or []
                         if isinstance(t, dict) and t.get("name")],
        workspace=_text(state.get("workspace")))
    tier = admission.get("tier") or "T1"
    # 启动窗口对 T1/T2/T3 适用（A 是默认认知协作者的入口）；只有 T0 是 0 调用。
    # 评审优化任务例外：即使 T0 也强制一次真实主模型 CONSULT（v9.17）。
    review_opt_hit = bool(
        (admission.get("review_optimization") or {}).get("hit"))
    cognition_applicable = tier != "T0" or review_opt_hit
    progressed = RP.has_substantive_progress(state)
    # 收口窗口的适用条件必须与建议口径逐字一致（`cognition_advice` 的 E：复杂度
    # 中/高 + 有实质进展）。不沿用任务类别（`non_simple`）：真实信号决定复杂度，
    # 简单类别 + 高风险的真实任务同样会创建 E 义务。两处口径不一致会产生双向
    # 失真——分母要求却永远创建不出义务（假漏调），或义务已满足却不进分母，
    # 让多任务聚合覆盖率超过 100% 或掩盖其它任务的漏调。
    closure_eligible = bool(tier in ("T2", "T3") and progressed)

    by_family: dict[str, dict] = {}
    for family in RP.COGNITION_FAMILIES:
        subset = [item for item in rows
                  if _text(item.get("family")) == family]
        by_family[family] = {
            "obligations": len(subset),
            "due": len([i for i in subset if _text(i.get("status")) == "due"]),
            "satisfied": len([i for i in subset
                              if _text(i.get("status")) == "satisfied"]),
            "failed": len([i for i in subset
                           if _text(i.get("status")) == "failed"]),
            "skipped": len([i for i in subset
                            if _text(i.get("status")) == "skipped"]),
            "missed": len([i for i in subset if is_missed(i)]),
            "in_flight": len([i for i in subset
                              if is_unresolved_in_flight(i)]),
            "reused": len([i for i in subset
                           if _text(i.get("source")) == "reuse"]),
            "executed": len([i for i in subset
                             if _text(i.get("source")) in ("auto", "manual",
                                                           "executed")]),
        }
    by_event: dict[str, int] = {}
    for item in rows:
        code = _text(item.get("event")) or "-"
        by_event[code] = by_event.get(code, 0) + 1

    # 生命周期口径（可观测）：triggered → invoked → succeeded/failed/skipped/missed。
    # 它把义务的既有状态翻译成一句可核对的话（是否发起过请求、成功/失败/跳过/漏调），
    # 不改变 coverage 的分子分母，也不把“未调用”一律算成正常跳过：
    #   * invoked 只认带真实 call_id 的义务（请求进入认知通道并留下调用记录）；
    #   * failed 包含“请求失败”和“前置条件连续失败后终止”两种，后者另有计数；
    #   * skipped 按 skip_by 归类；missed 按打开窗口的生命周期环节（opened_by）归类。
    lifecycle = {
        "triggered": len(rows),
        "invoked": len([item for item in rows if _text(item.get("call_id"))]),
        "succeeded": len([item for item in rows
                          if _text(item.get("status")) == "satisfied"
                          and _text(item.get("call_id"))]),
        "failed": len([item for item in rows
                       if _text(item.get("status")) == "failed"]),
        "failed_before_request": len([item for item in rows
                                      if _text(item.get("status")) == "failed"
                                      and not _text(item.get("call_id"))]),
        "skipped": len([item for item in rows
                        if _text(item.get("status")) == "skipped"]),
        "missed": len([item for item in rows if is_missed(item)]),
        "deferred": len([item for item in rows if item.get("deferrals")]),
        # 复用是“没有重复付费”的事实，不是调用成功；与 succeeded 分开计数。
        "reused": len([item for item in rows
                       if _text(item.get("source")) == "reuse"]),
        "skip_reasons": {},
        "missed_by_origin": {},
    }
    for item in rows:
        if _text(item.get("status")) == "skipped":
            reason = (_text(item.get("skip_by"))
                      or _text(item.get("skip_reason")) or "-")
            lifecycle["skip_reasons"][reason] = \
                lifecycle["skip_reasons"].get(reason, 0) + 1
        if is_missed(item):
            origin = _text(item.get("opened_by")) or "-"
            lifecycle["missed_by_origin"][origin] = \
                lifecycle["missed_by_origin"].get(origin, 0) + 1

    # 终态处置与周期分布：只做观测，不进入 coverage 的分子分母，也不改变 missed
    # 口径。历史义务没有持久化处置时按窗口事实现算（只读，不回写历史状态）。
    raw_schedule = schedule_raw(state)
    dispositions = {kind: 0 for kind in DISPOSITION_KINDS}
    by_cycle: dict[int, dict] = {}
    for item in rows:
        cycle = obligation_cycle(item)
        row = by_cycle.setdefault(cycle, {
            "cycle": cycle, "obligations": 0,
            "dispositions": {kind: 0 for kind in DISPOSITION_KINDS}})
        row["obligations"] += 1
        kind = obligation_disposition(item, raw_schedule)["kind"]
        if kind:
            dispositions[kind] += 1
            row["dispositions"][kind] += 1

    # 分母：只统计“适用”的任务/窗口，并显式给出理由；跳过不进入分子，但仍保留
    # 原始义务计数，避免通过缩小分母制造覆盖率。
    coverage = {
        "startup": {
            # 与建议口径一致：启动窗口对 T1/T2/T3 适用（A 是默认认知入口）。
            # 只有 T0（显式机械、无信号、无高影响范围）按设计 0 调用；评审优化
            # 任务（含 T0）例外，强制一次真实主模型 CONSULT（v9.17）。
            "denominator": 1 if cognition_applicable else 0,
            "reason": ((f"启动 CONSULT 适用：认知等级 {tier}"
                        + ("（评审优化任务强制调用）" if review_opt_hit
                           else "（按任务计 1 次）"))
                       if cognition_applicable else
                       f"启动 CONSULT 不适用：认知等级 {tier}（T0 保持 0 调用）"),
            "numerator": _window_covered(by_family["A"]),
            "skipped": by_family["A"]["skipped"],
            "missed": by_family["A"]["missed"],
        },
        "plan": {
            "denominator": 1 if admission["required"] else 0,
            "reason": (f"PLAN 适用：{admission['reason']}（按任务计 1 次）"
                       if admission["required"]
                       else f"PLAN 不适用：{admission['reason']}"),
            "numerator": _window_covered(by_family["B"]),
            "skipped": by_family["B"]["skipped"],
            "missed": by_family["B"]["missed"],
        },
        "closure": {
            "denominator": 1 if closure_eligible else 0,
            "reason": ("有实质进展的 T2/T3 任务（收口 CONSULT 适用；"
                       "按任务计 1 次）" if closure_eligible else
                       f"收口 CONSULT 不适用：认知等级 {tier} 或无实质进展"),
            "numerator": _window_covered(by_family["E"]),
            "skipped": by_family["E"]["skipped"],
            "missed": by_family["E"]["missed"],
        },
        "events": {
            # 每个事件窗口都是一条义务；合理跳过（合同修订、被更新窗口取代、
            # 非必需、已被收口覆盖）的窗口不进入分母，与 _expire_superseded /
            # sync 的口径一致，避免用“已失效窗口”拉低覆盖率。
            "denominator": max(0, by_family["C"]["obligations"]
                               - by_family["C"]["skipped"]),
            "reason": "已识别的重大事件（每出现一次构成一个适用窗口；"
                      "合理跳过的窗口不进入分母）",
            "numerator": by_family["C"]["satisfied"],
            "skipped": by_family["C"]["skipped"],
            "missed": by_family["C"]["missed"],
        },
    }
    for row in coverage.values():
        denom = int(row["denominator"] or 0)
        row["rate"] = (round(int(row["numerator"]) / denom, 4)
                       if denom else None)

    acceptance = {"accepted": 0, "modified": 0, "rejected": 0, "unrecorded": 0}
    for record in completed:
        verdict = _text((record.get("acceptance") or {}).get("status"))
        if verdict in ("accepted", "modified", "rejected"):
            acceptance[verdict] += 1
        else:
            acceptance["unrecorded"] += 1
    tokens = sum(_usage(item)["tokens"] for item in completed)
    latency = [float(item.get("latency_ms") or 0)
               for item in completed if item.get("latency_ms")]
    ordered_latency = sorted(latency)
    # 议程/采纳/收口后调用是可观测值，不是价值证明：议程条数多不代表判断有效，
    # 采纳率高也不代表结论正确；它们用于发现“判断沉睡”和“收口后重复付费”。
    agenda_calls = [item for item in completed
                    if RP.normalize_agenda(item.get("agenda"))]
    agenda_items = sum(len(RP.normalize_agenda(item.get("agenda")))
                       for item in completed)
    closure_calls = [item for item in completed
                     if _text(item.get("stage")) == "closure"]
    # 收口后调用只在“收口判断之后、下一次授权 reopen 之前”的区间内计数。重开会
    # 合法地重新打开认知窗口，把重开后的 C/D 调用算成“收口后重复付费”会制造
    # 假阳性，让这个观察值失去意义。
    closure_times = sorted(_text(item.get("created_at")) for item in closure_calls)
    reopen_times = sorted(
        _text(entry.get("at"))
        for entry in (state.get("closure") or {}).get("reopen_history") or []
        if isinstance(entry, dict) and _text(entry.get("at")))
    post_closure_calls = []
    for item in completed:
        created = _text(item.get("created_at"))
        if not created or _text(item.get("stage")) == "closure":
            continue
        if _text(item.get("mode")).upper() not in ("CONSULT", "PLAN"):
            continue
        prior = [value for value in closure_times if value < created]
        if not prior:
            continue
        last_closure = prior[-1]
        if any(last_closure < value <= created for value in reopen_times):
            continue
        post_closure_calls.append(item)
    # 模型级调用指标：模型只是观测维度，不是门禁。同一任务可能先后使用不同模型，
    # 因此按 model_key 分别汇总耗时/Token；历史记录没有 model 字段时归到 "-"，
    # 不把旧认知记录冒充成当前默认模型的调用证据。重复调用用同一模型下重复的
    # subject 计：completed − 去重 subject，>0 即存在同材料重复付费。
    by_model: dict[str, dict] = {}
    latency_by_model: dict[str, list[float]] = {}
    subjects_by_model: dict[str, set[str]] = {}
    for item in calls:
        key = (_text(item.get("model_key")) or _text(item.get("model"))
               or "-")
        row = by_model.setdefault(key, {
            "model_key": key,
            "model": _text(item.get("model")),
            "provider": _text(item.get("provider")),
            "calls": 0,
            "completed": 0,
            "failed": 0,
            "total_tokens": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "subjects": 0,
            "repeat_calls": 0,
        })
        row["calls"] += 1
        if item.get("status") == "completed":
            row["completed"] += 1
            usage = _usage(item)
            row["total_tokens"] += usage["tokens"]
            row["input_tokens"] += usage["input_tokens"]
            row["output_tokens"] += usage["output_tokens"]
            row["reasoning_tokens"] += _reasoning_tokens(item)
            subject = _call_subject(item)
            if subject:
                subjects_by_model.setdefault(key, set()).add(subject)
            if item.get("latency_ms"):
                latency_by_model.setdefault(key, []).append(
                    float(item.get("latency_ms") or 0))
        elif item.get("status") == "failed":
            row["failed"] += 1
    for key, row in by_model.items():
        row["subjects"] = len(subjects_by_model.get(key) or ())
        row["repeat_calls"] = max(0, row["completed"] - row["subjects"])
        latencies = sorted(int(value) for value in latency_by_model.get(key) or [])
        row["latency_ms_p50"] = _percentile(latencies, 0.50)
        row["latency_ms_p95"] = _percentile(latencies, 0.95)
    # 复用命中：只登记“未重复付费”的事实，命中的条目来自 state["cognition_reuses"]，
    # 与 by_family[*]["reused"] 同一口径（义务级复用），两者都不是价值证明。
    # 历史 `sol_reuses` 键只读合并，不迁移、不回写。
    reuse_rows = [item for key in ("cognition_reuses", "sol_reuses")
                  for item in state.get(key) or []
                  if isinstance(item, dict)]
    reuse_by_model: dict[str, int] = {}
    for item in reuse_rows:
        key = (_text(item.get("model_key")) or _text(item.get("model"))
               or "-")
        reuse_by_model[key] = reuse_by_model.get(key, 0) + 1
    reuse = {
        "hits": len(reuse_rows),
        "by_family": {family: by_family[family]["reused"]
                      for family in RP.COGNITION_FAMILIES},
        "by_model": [{"model_key": key, "hits": reuse_by_model[key]}
                     for key in sorted(reuse_by_model)],
    }
    # ── 期望窗口与实际调用（v9.12 统一口径）────────────────────────────
    # expected 是“按等级应该发生的窗口数”，由等级窗口决定；triggered 是实际
    # 物化的义务；invoked 只认真实调用记录（有 call_id 的义务）。三者不能互相
    # 冒充：建议次数、义务条数与真实请求数是三种不同的事实。
    expected = sum(int(row["denominator"] or 0)
                   for row in coverage.values())
    by_window = {family: dict(by_family[family])
                 for family in RP.COGNITION_FAMILIES}
    # 自动 vs 手动：新记录以 dispatch 为准（手动 `--obligation` 是
    # manual-obligation）；历史记录没有 dispatch 时回退到 obligation_id 归属。
    def _auto_call(item: dict) -> bool:
        dispatch = _text(item.get("dispatch"))
        if dispatch:
            return dispatch == "auto-obligation"
        return bool(_text(item.get("obligation_id")))

    auto_calls = [item for item in calls if _auto_call(item)]
    auto_ids = {id(item) for item in auto_calls}
    manual_calls = [item for item in calls if id(item) not in auto_ids]
    # 模式分布：CONSULT / PLAN / REVIEW 各自真实请求数、成功/失败与用量。
    # THINK 是 CONSULT 的历史别名，只读归并；这是调用维度，不是窗口维度。
    by_mode: dict[str, dict] = {}
    for mode in ("CONSULT", "PLAN", "REVIEW"):
        mode_calls = [
            item for item in calls
            if ("CONSULT" if _text(item.get("mode")).upper() == "THINK"
                else _text(item.get("mode")).upper()) == mode]
        usage = [_usage(item) for item in mode_calls
                 if item.get("status") == "completed"]
        by_mode[mode] = {
            "calls": len(mode_calls),
            "succeeded": len([item for item in mode_calls
                              if item.get("status") == "completed"]),
            "failed": len([item for item in mode_calls
                           if item.get("status") == "failed"]),
            "tokens": sum(row["tokens"] for row in usage),
            "latency_ms_total": sum(
                int(float(item["latency_ms"])) for item in mode_calls
                if item.get("latency_ms")),
        }
    risks_total = sum(len(item.get("risks") or []) for item in completed
                      if isinstance(item.get("risks"), list))
    findings_total = sum(int((item.get("findings_count") or {}).get(key) or 0)
                         for item in completed
                         if isinstance(item.get("findings_count"), dict)
                         for key in ("blocking", "major", "minor", "info"))
    effect = {
        "accepted": acceptance["accepted"],
        "modified": acceptance["modified"],
        "rejected": acceptance["rejected"],
        "unrecorded": acceptance["unrecorded"],
        "risks_total": risks_total,
        "findings_total": findings_total,
        # 采纳时登记的实际差异条数：只统计 ZCode 明确写下的影响，不根据
        # 代码改动或测试通过推断“建议产生了效果”。
        "material_delta": sum(
            1 for item in completed
            if isinstance(item.get("acceptance"), dict)
            and _text(item["acceptance"].get("delta"))),
    }
    # 派生率只由已计入的分母算出，分母为 0 时记 null（不是 0%）：成功率的分母
    # 是“真实发起的请求”，漏调率的分母是“应按等级发生的窗口”，两者不可互换。
    metrics = {
        "expected": expected,
        "triggered": len(rows),
        "invoked": lifecycle["invoked"],
        "succeeded": lifecycle["succeeded"],
        "failed": lifecycle["failed"],
        "reused": lifecycle["reused"],
        "deferred": lifecycle["deferred"],
        "skipped": lifecycle["skipped"],
        "missed": lifecycle["missed"],
        "auto_invoked": len([item for item in auto_calls
                             if item.get("status") == "completed"]),
        "manual_invoked": len([item for item in manual_calls
                               if item.get("status") == "completed"]),
    }
    metrics["success_rate"] = round(
        metrics["succeeded"] / metrics["invoked"], 4) \
        if metrics["invoked"] else None
    metrics["missed_rate"] = round(metrics["missed"] / metrics["expected"], 4) \
        if metrics["expected"] else None
    # 单次兜底口径：主模型失败后是否真的由备用模型接管，以及四种真实结局
    # （接管成功 / 双模型均失败 / 因禁止条件未兜底 / 因退避窗口跳过）。
    # 兜底成功只说明“这一次拿到了可用回复”，不证明结论正确，也不影响门禁。
    fallback = {
        "used": 0,
        "succeeded": 0,
        "failed": 0,
        "exhausted": 0,
        "denied": 0,
        "skipped": 0,
        "attempts": 0,
        "by_route": {},
    }
    for item in calls:
        if item.get("fallback_used"):
            fallback["used"] += 1
            if item.get("status") == "completed":
                fallback["succeeded"] += 1
            else:
                fallback["failed"] += 1
            route = (f"{_text(item.get('requested_model')) or _text(item.get('model'))}"
                     f"->{_text(item.get('actual_model')) or _text(item.get('model'))}")
            fallback["by_route"][route] = fallback["by_route"].get(route, 0) + 1
        if item.get("fallback_exhausted"):
            fallback["exhausted"] += 1
        if _text(item.get("fallback_denied")):
            fallback["denied"] += 1
        if _text(item.get("fallback_skipped")):
            fallback["skipped"] += 1
        fallback["attempts"] += int(item.get("attempt_count") or 1)
    return {
        "task_id": _text(state.get("task_id")),
        "closed": bool((state.get("closure") or {}).get("closed")),
        # 历史 SOL 口径单独成块：只读兼容，不参与覆盖率与成功率。
        "legacy": {
            "calls": len(legacy_calls),
            "by_mode": dict(sorted(legacy_by_mode.items())),
            "note": "v9.10 更名前写入的 sol_calls：只读兼容，不并入 cognition 指标。",
        },
        # 认知适用＝存在真实的认知价值信号（中/高复杂度），不是“任务类别非
        # 简单”：`risk=medium` 默认值不构成任何适用性。启动窗口先于调查，因此
        # 不看 `plan_admission().required`（那个判定还要求已经调查出事实）。
        "eligible": bool(cognition_applicable),
        "plan_eligible": bool(admission["required"]),
        "progressed": bool(progressed),
        "closure_eligible": closure_eligible,
        "level": admission["level"],
        "tier": tier,
        "tier_reason": _text(admission.get("tier_reason")),
        "windows": list(admission.get("windows") or ()),
        "review_optimization": admission.get("review_optimization")
        or RP.review_optimization(state),
        "cognition_forced": bool(
            (admission.get("review_optimization") or {}).get("hit")),
        "intent": RP.intent_routing(state),
        "task_kind": admission["task_kind"],
        "obligations": len(rows),
        # 统一口径：期望窗口 / 实际物化义务 / 真实请求 / 复用 / 失败 / 跳过 / 漏调。
        "metrics": metrics,
        "by_window": by_window,
        "by_mode": by_mode,
        "effect": effect,
        # “应登记而未登记”只适用于本应拥有启动窗口的任务：低认知价值任务
        # （0 信号）按设计要求不产生任何义务，不能算作登记缺口。
        "not_registered": bool(cognition_applicable
                               and not by_family["A"]["obligations"]),
        "by_family": by_family,
        "by_event": by_event,
        "lifecycle": lifecycle,
        "cycle": current_cycle(state),
        "dispositions": dispositions,
        "by_cycle": [by_cycle[key] for key in sorted(by_cycle)],
        "coverage": coverage,
        "calls": {"completed": len(completed), "failed": len(failed_calls),
                  "total": len(calls),
                  "request_attempted": len(request_attempted),
                  "response_received": len(response_received),
                  "send_unknown": len(send_unknown),
                  "not_attempted": len(send_not_attempted),
                  "transport_observation_missing": len(calls) - len(
                      request_attempted) - len(send_not_attempted)},
        "acceptance": acceptance,
        "agenda": {"calls": len(agenda_calls),
                   "items": agenda_items,
                   "open": len(RP.open_agenda(calls))},
        "pending_acceptance": len(RP.pending_acceptance(completed, limit=10000)),
        "post_closure_calls": len(post_closure_calls),
        "usage": {"total_tokens": tokens,
                  "input_tokens": sum(_usage(i)["input_tokens"]
                                      for i in completed),
                  "output_tokens": sum(_usage(i)["output_tokens"]
                                       for i in completed),
                  "reasoning_tokens": sum(_reasoning_tokens(i)
                                          for i in completed),
                  "recorded_calls": len([i for i in completed
                                         if _usage(i)["tokens"]]),
                  "latency_ms_recorded": len(ordered_latency),
                  "latency_ms_p50": _percentile(
                      [int(value) for value in ordered_latency], 0.50),
                  "latency_ms_p95": _percentile(
                      [int(value) for value in ordered_latency], 0.95)},
        "by_model": [by_model[key] for key in sorted(by_model)],
        "reuse": reuse,
        "fallback": fallback,
    }


def stats(states: list[dict], *, scope: str = "") -> dict:
    """多任务聚合：每个任务一份明细，并给出显式分母的总体覆盖率。"""
    details = [task_stats(state) for state in states]
    totals = {
        "tasks": len(details),
        "eligible_tasks": sum(1 for d in details if d["eligible"]),
        "plan_eligible_tasks": sum(1 for d in details if d["plan_eligible"]),
        "closure_eligible_tasks": sum(1 for d in details
                                      if d["closure_eligible"]),
        "progressed_tasks": sum(1 for d in details
                                if d["eligible"] and d["progressed"]),
        "not_registered_tasks": sum(1 for d in details if d["not_registered"]),
        "obligations": sum(d["obligations"] for d in details),
        "dispositions": {
            kind: sum(d["dispositions"][kind] for d in details)
            for kind in DISPOSITION_KINDS
        },
        "reopened_tasks": sum(1 for d in details if d["cycle"] > 1),
        # 等级分布：统计口径的维度之一，不参与评分也不构成门禁。
        "tier_tasks": {
            tier: sum(1 for d in details if d.get("tier") == tier)
            for tier in RP.TIERS
        },
        "intent_registered_tasks": sum(
            1 for d in details if (d.get("intent") or {}).get("available")),
        # 任务类型覆盖：按声明类型统计任务数（含未产生认知调用者），用于看
        # 等级与调用是否只落在少数类别上；这是覆盖面观察值，不评分也不构成门禁。
        "task_kind_tasks": {
            kind: sum(1 for d in details if d.get("task_kind") == kind)
            for kind in RP.TASK_KINDS
        },
    }
    coverage = {}
    for key in ("startup", "plan", "closure", "events"):
        denominator = sum(int(d["coverage"][key]["denominator"] or 0)
                          for d in details)
        numerator = sum(int(d["coverage"][key]["numerator"] or 0)
                        for d in details)
        missed = sum(int(d["coverage"][key]["missed"] or 0) for d in details)
        skipped = sum(int(d["coverage"][key]["skipped"] or 0) for d in details)
        coverage[key] = {
            "denominator": denominator,
            "numerator": numerator,
            "missed": missed,
            "skipped": skipped,
            "rate": round(numerator / denominator, 4) if denominator else None,
        }
    by_event: dict[str, int] = {}
    for detail in details:
        for code, count in detail["by_event"].items():
            by_event[code] = by_event.get(code, 0) + count
    # 生命周期口径跨任务合并：触发/调用/成功/失败/跳过/漏调分开计数，跳过原因与
    # 漏调位置（opened_by）按来源聚合，便于定位“命中但没分发”的环节。
    lifecycle = {
        key: sum(d["lifecycle"][key] for d in details)
        for key in ("triggered", "invoked", "succeeded", "failed",
                    "failed_before_request", "skipped", "missed", "deferred")
    }
    skip_reasons: dict[str, int] = {}
    missed_by_origin: dict[str, int] = {}
    for detail in details:
        for key, count in detail["lifecycle"]["skip_reasons"].items():
            skip_reasons[key] = skip_reasons.get(key, 0) + count
        for key, count in detail["lifecycle"]["missed_by_origin"].items():
            missed_by_origin[key] = missed_by_origin.get(key, 0) + count
    lifecycle["skip_reasons"] = dict(sorted(skip_reasons.items()))
    lifecycle["missed_by_origin"] = dict(sorted(missed_by_origin.items()))
    metric_keys = ("expected", "triggered", "invoked", "succeeded", "failed",
                   "reused", "deferred", "skipped", "missed",
                   "auto_invoked", "manual_invoked")
    metrics = {key: sum(int(d["metrics"][key]) for d in details)
               for key in metric_keys}
    # 聚合率必须用聚合后的分子分母重算，不能把任务级比率求平均。
    metrics["success_rate"] = round(
        metrics["succeeded"] / metrics["invoked"], 4) \
        if metrics["invoked"] else None
    metrics["missed_rate"] = round(
        metrics["missed"] / metrics["expected"], 4) \
        if metrics["expected"] else None
    by_window = {
        family: {
            key: sum(int(d["by_window"][family][key]) for d in details)
            for key in ("obligations", "due", "satisfied", "failed", "skipped",
                        "missed", "in_flight", "reused", "executed")
        }
        for family in RP.COGNITION_FAMILIES
    }
    # 模式分布跨任务合并：CONSULT / PLAN / REVIEW 的请求数、成功/失败与用量。
    # 延迟用全量调用样本重算分位（与 by_model 同口径），不用“均值之和”。
    mode_calls: dict[str, list[dict]] = {}
    for state in states:
        for item in state.get("cognition_calls") or []:
            if not isinstance(item, dict):
                continue
            mode = _text(item.get("mode")).upper()
            mode = "CONSULT" if mode == "THINK" else mode
            if mode not in ("CONSULT", "PLAN", "REVIEW"):
                continue
            mode_calls.setdefault(mode, []).append(item)
    by_mode = {}
    for mode in ("CONSULT", "PLAN", "REVIEW"):
        items = mode_calls.get(mode, [])
        done = [item for item in items if item.get("status") == "completed"]
        latencies = sorted(int(float(item["latency_ms"]))
                           for item in done if item.get("latency_ms"))
        by_mode[mode] = {
            "calls": len(items),
            "succeeded": len(done),
            "failed": len([item for item in items
                           if item.get("status") == "failed"]),
            "tokens": sum(_usage(item)["tokens"] for item in done),
            "latency_ms_recorded": len(latencies),
            "latency_ms_p50": _percentile(latencies, 0.50),
            "latency_ms_p95": _percentile(latencies, 0.95),
        }
    effect = {
        key: sum(int(d["effect"][key]) for d in details)
        for key in ("accepted", "modified", "rejected", "unrecorded",
                    "risks_total", "findings_total", "material_delta")
    }
    # 模型级聚合：跨任务按 model_key 合并，耗时用全量样本重算分位，避免“平均值
    # 的平均”掩盖长尾；复用命中同样按模型合并，历史无 model 的记录归 "-"。
    model_rows: dict[str, dict] = {}
    for state in states:
        for item in state.get("cognition_calls") or []:
            if not isinstance(item, dict):
                continue
            key = (_text(item.get("model_key")) or _text(item.get("model"))
                   or "-")
            row = model_rows.setdefault(key, {
                "model_key": key, "model": _text(item.get("model")),
                "provider": _text(item.get("provider")),
                "calls": 0, "completed": 0, "failed": 0,
                "total_tokens": 0, "input_tokens": 0, "output_tokens": 0,
                "reasoning_tokens": 0, "_latency": [],
            })
            row["calls"] += 1
            if item.get("status") == "completed":
                row["completed"] += 1
                usage = _usage(item)
                row["total_tokens"] += usage["tokens"]
                row["input_tokens"] += usage["input_tokens"]
                row["output_tokens"] += usage["output_tokens"]
                row["reasoning_tokens"] += _reasoning_tokens(item)
                if item.get("latency_ms"):
                    row["_latency"].append(int(float(item["latency_ms"])))
            elif item.get("status") == "failed":
                row["failed"] += 1
    reuse_by_model: dict[str, int] = {}
    for state in states:
        for item in state.get("cognition_reuses") or []:
            if not isinstance(item, dict):
                continue
            key = (_text(item.get("model_key")) or _text(item.get("model"))
                   or "-")
            reuse_by_model[key] = reuse_by_model.get(key, 0) + 1
    by_model = []
    for key in sorted(model_rows):
        row = model_rows[key]
        latencies = sorted(row.pop("_latency"))
        row["latency_ms_p50"] = _percentile(latencies, 0.50)
        row["latency_ms_p95"] = _percentile(latencies, 0.95)
        by_model.append(row)
    call_keys = ("completed", "failed", "total", "request_attempted",
                 "response_received", "send_unknown", "not_attempted",
                 "transport_observation_missing")
    # 兜底跨任务聚合：按任务明细求和，路由键保留“请求模型->实际模型”。
    fallback_totals = {
        key: sum(int(d["fallback"][key]) for d in details)
        for key in ("used", "succeeded", "failed", "exhausted", "denied",
                    "skipped", "attempts")
    }
    fallback_routes: dict[str, int] = {}
    for detail in details:
        for route, count in detail["fallback"]["by_route"].items():
            fallback_routes[route] = fallback_routes.get(route, 0) + count
    fallback_totals["by_route"] = dict(sorted(fallback_routes.items()))
    return {
        "schema": STATS_SCHEMA,
        "scope": scope,
        "totals": totals,
        "coverage": coverage,
        "by_event": dict(sorted(by_event.items())),
        "lifecycle": lifecycle,
        # v9.12 统一口径：expected / triggered / invoked / … 与 by_window / effect
        # 是 Prometheus 式可核对集合，不是一个包办一切的“成功率”。
        "metrics": metrics,
        "by_window": by_window,
        "by_mode": by_mode,
        "effect": effect,
        "calls": {
            key: sum(d["calls"][key] for d in details) for key in call_keys
        },
        "acceptance": {
            key: sum(d["acceptance"][key] for d in details)
            for key in ("accepted", "modified", "rejected", "unrecorded")
        },
        "agenda": {
            "calls": sum(d["agenda"]["calls"] for d in details),
            "items": sum(d["agenda"]["items"] for d in details),
            "open": sum(d["agenda"]["open"] for d in details),
        },
        "pending_acceptance": sum(d["pending_acceptance"] for d in details),
        "post_closure_calls": sum(d["post_closure_calls"] for d in details),
        "usage": {
            "total_tokens": sum(d["usage"]["total_tokens"] for d in details),
            "input_tokens": sum(d["usage"]["input_tokens"] for d in details),
            "output_tokens": sum(d["usage"]["output_tokens"] for d in details),
            "reasoning_tokens": sum(d["usage"]["reasoning_tokens"]
                                    for d in details),
            "recorded_calls": sum(d["usage"]["recorded_calls"]
                                  for d in details),
            "latency_ms_recorded": sum(d["usage"]["latency_ms_recorded"]
                                       for d in details),
            "latency_ms_p50": _percentile([
                int(item.get("latency_ms") or 0)
                for state in states
                for item in state.get("cognition_calls") or []
                if isinstance(item, dict) and item.get("status") == "completed"
                and item.get("latency_ms")], 0.50),
            "latency_ms_p95": _percentile([
                int(item.get("latency_ms") or 0)
                for state in states
                for item in state.get("cognition_calls") or []
                if isinstance(item, dict) and item.get("status") == "completed"
                and item.get("latency_ms")], 0.95),
        },
        "tasks": details,
        # 历史 SOL 口径跨任务汇总：与 cognition 指标分开，不进入任何比率。
        "legacy": {
            "calls": sum(d["legacy"]["calls"] for d in details),
            "tasks_with_legacy": sum(1 for d in details
                                     if d["legacy"]["calls"]),
            "legacy_only_tasks": sum(1 for d in details
                                     if d["legacy"]["calls"]
                                     and not d["calls"]["total"]),
            "by_mode": {
                mode: sum(d["legacy"]["by_mode"].get(mode, 0) for d in details)
                for mode in sorted({mode for d in details
                                    for mode in d["legacy"]["by_mode"]})
            },
            "note": ("v9.10 更名前写入的 sol_calls 只读兼容：单列计数，"
                     "不并入 metrics/coverage，也不改写历史记录。"),
        },
        "by_model": by_model,
        "reuse": {"hits": sum(d["reuse"]["hits"] for d in details),
                  "by_model": [{"model_key": key, "hits": reuse_by_model[key]}
                               for key in sorted(reuse_by_model)]},
        "fallback": fallback_totals,
        "notes": [
            "metrics 是任务级统一口径：expected（按 T0–T3 应发生的窗口数）/ "
            "triggered（实际物化义务）/ invoked（有真实 call_id 的义务）/ "
            "succeeded / failed / reused / deferred / skipped / missed，"
            "另分 auto_invoked（调度义务自动执行）与 manual_invoked（主代理手动）。"
            "success_rate = succeeded/invoked、missed_rate = missed/expected，"
            "分母为 0 时记 null（不是 0%）。"
            "建议或命令文本不算 invoked，也不计入 succeeded。",
            "by_window 按 A/B/C/E 给出义务条数与状态；effect 只汇总 ZCode 显式登记的"
            "采纳结果与差异，不根据代码改动或测试通过推断采纳。",
            "by_mode 按 CONSULT / PLAN / REVIEW 给出真实请求数、成功/失败、tokens 与"
            "延迟分位（THINK 历史别名归入 CONSULT）；模式分布与窗口分布是两个维度，"
            "A 窗口的咨询仍记 CONSULT。totals.task_kind_tasks 是任务类型覆盖面，"
            "两类都是观察值，不评分、不构成门禁。",
            "覆盖率分母只含适用任务/窗口：简单任务、无实质方案决策的 PLAN、"
            "未发生的事件、无合格里程碑、尚无实质进展的收口都不进入分母。",
            "跳过（skipped）需有可审计理由并单列：任务级窗口（A/B/E）的跳过不进入"
            "分子、仍计入该窗口的分母（任务只有 0/1 次机会）；事件窗口（C）每出现一次"
            "事件才构成一个适用窗口，因此合理跳过不进入分母，漏调仍单列。",
            "任务级窗口的分子按任务计 1 次（满足＝真实执行或复用）；义务条数与"
            "执行/复用/跳过的分项仍完整保留在 by_family，用于解释“覆盖了几次”。",
            "漏调（missed）＝窗口关闭时仍未执行且无有效复用；in_flight 单列为未决。",
            "not_registered 表示“应当登记却没有义务记录”，与“已登记未执行”不同。",
            "calls 是状态台账记录数，不等价于 HTTP 请求数；request_attempted 只表示进入 transport，"
            "response_received 表示收到了 HTTP 响应，send_unknown 不推断请求字节是否出站；"
            "历史记录缺观测字段单列，不从成功/失败补造。",
            "agenda / pending_acceptance / post_closure_calls 是可观测值而非价值证明："
            "议程条数与采纳率都不说明判断正确；post_closure_calls 是调度缺陷信号"
            "（收口判断之后仍追加非收口认知调用），应为 0。",
            "acceptance.unrecorded 只表示调用已完成但未回填采纳，不等于“被忽略”，"
            "也不影响 G1–G3；认知采纳只是可选审计记录，不是收口门禁。",
            "dispositions / by_cycle 是观察值而非门禁：completed/covered/skipped/"
            "failed/not-executed/unsettled 只描述窗口关闭时的实际结果，不改 coverage "
            "分子分母、不改 missed、不阻止收口；not-executed 的理由里若没有当时的"
            "策略快照，一律记 unknown，不用当前配置倒推。",
            "fallback 是单次兜底的观测口径：used/succeeded 是备用模型真实接管，"
            "exhausted 是两次尝试都失败，denied 是按错误分类禁止回退（认证/额度/"
            "4xx/质量问题），skipped 是备用模型处于自己的退避窗口；attempts 是全部"
            "尝试数。兜底成功不证明结论正确，也不是门禁。",
        ],
    }
