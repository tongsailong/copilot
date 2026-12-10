#!/usr/bin/env python3
"""Copilot 持续推进器：本地阶段机 + 工作单 + 原生执行信封回填。

它不做远程判断，也不等待外部裁决；唯一可能发起模型调用的是认知生命周期
调度：默认策略 `advise`（只物化义务并打印命令，不付费）；`--cognition auto` 或任务级
`auto` 下每条命令最多消费 1 条 recommended 义务（1 次请求，失败只记录、不阻断），
`--cognition off|advise` 或测试进程不调用。`lifecycle_owner=dot` 时 PASS 不由本地自动收口。

* `drive`：读取状态 → 本地求值 → 命中 PASS 就收口；命中 BLOCKED/CLOSED 就停下
  报告；有可领取工作项就输出工作单并以 EXIT_EXECUTE 退出；PARTIAL 则本地派生
  下一步工作项后继续（不是任务终点）。
* `ingest`：把 `native_agent.py` 生成的执行信封校验后回填状态。认知与用户要求的
  独立复核由 `cognition_call.py` 承担；G4 原生复核信封已随 G4 退役，本模块不再接受。

退出码
------
* 0  ：任务已 CLOSED 或本次已收口；
* 10 ：有工作项需要 ZCode 执行（工作单已打印）；
* 11 ：等待用户（真实 BLOCKED 或任务已 CLOSED 需授权重开）；
* 12 ：本地内部错误（状态不一致、信封被拒、派生上限等），需人工检查。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import governance as G  # noqa: E402
import native_bridge as NB  # noqa: E402

try:  # 推进循环是可选的：模块缺失时完全保持旧行为
    import dot_progress as PROGRESS  # noqa: E402
    import dot_store as DOT_STORE  # noqa: E402
except Exception:  # noqa: BLE001
    PROGRESS = None
    DOT_STORE = None

EXIT_DONE = 0
EXIT_EXECUTE = 10
EXIT_WAIT = 11
EXIT_ERROR = 12

MAX_DRIVE_STEPS = 32


class AutoError(Exception):
    pass


def _load_json(path: str) -> object:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        raise AutoError(f"无法读取 {path}：{exc}") from None
    except ValueError as exc:
        raise AutoError(f"无法解析 JSON {path}：{exc}") from None


def _state_path(args) -> str:
    value = str(getattr(args, "state", "") or os.environ.get("COPILOT_STATE", "")).strip()
    if not value:
        raise AutoError("缺少 --state（或用 COPILOT_STATE 指定任务状态文件）。")
    return value


def _pending_inputs(path: str) -> list[dict]:
    """任务目录里未处置的用户输入（只读）；模块缺失时不阻断驱动。"""
    try:
        import copilot_inbox as INBOX
        return INBOX.pending(path)
    except Exception:  # noqa: BLE001 - 收件箱是增强能力，不是 drive 的前置
        return []


# ── 工作单 ─────────────────────────────────────────────────────────────────
def work_order(state: dict, action: dict, state_path: str,
               next_eid: str = "E1") -> str:
    constraints = str(action.get("constraints") or "").strip()
    match = re.match(r"^AUTO-(C[1-9][0-9]{0,2})", str(action.get("id") or ""))
    unmet = [str(item.get("criterion_id") or "")
             for item in (state.get("contract") or {}).get("criteria") or []
             if isinstance(item, dict)
             and str(item.get("status") or "pending") != "met"]
    # 条件提示必须来自本工作项的真实归属，不能一律写 C1：计划动作可用
    # target_criteria 声明条件，AUTO-C<n> 天然承载 C<n>，其余动作才回退到
    # 第一条未闭合条件（仍可能与本项无关，故用占位说明而非假装确定）。
    targets = [str(cid) for cid in (action.get("target_criteria") or [])
               if str(cid).strip()]
    target_unmet = [cid for cid in targets if cid in unmet]
    if target_unmet:
        criterion_hint = target_unmet[0]
        criterion_extra = target_unmet[1:]
    elif match:
        criterion_hint = match.group(1)
        criterion_extra = []
    elif unmet:
        criterion_hint = unmet[0]
        criterion_extra = []
    else:
        criterion_hint = "<C?>"
        criterion_extra = []
    blocked = G._blocked_items_summary(state)
    claim = G.active_claims(state).get(str(action.get("id") or ""))
    field = []
    if unmet:
        field.append("- 未闭合完成条件：" + "、".join(unmet))
    if blocked:
        field.append("- 已阻塞工作项：" + "；".join(
            f"{item['id']}（{item['block_id']}）原因 {item['reason']}；需要 "
            f"{item['needs']}" for item in blocked))
    if claim:
        handoff = int(claim.get("handoff_count") or 0)
        field.append(f"- 本次调度已领取：{claim.get('claim_id')} · 领取方 "
                     f"{claim.get('owner')} · 第 {handoff} 次交办 · 租约到期 "
                     f"{claim.get('expires_at')}")
        if handoff >= 3:
            field.append("- 注意：同一工作项已多次交办仍未回填。先判断是否真的受阻；"
                         "受阻就 block 写明原因/所需条件，路线失败就 record failed "
                         "让运行时派生 AUTO-REPLAN，不要原样重复。")
    lines = [
        f"# 工作项 {action.get('id')} · {action.get('title')}",
        "",
        f"- 任务：{state.get('task_id')}",
        f"- 目标：{state.get('goal')}",
        f"- 执行方：{action.get('assignee')}（由 ZCode 主代理执行或派发原生子代理）",
        f"- 风险：{state.get('risk')} · 后端：{state.get('execution_backend')}",
        "",
        "## 要做的事",
        str(action.get("goal") or "").strip(),
        "",
        "## 约束",
        constraints or "（无额外约束；仍须遵守用户原始授权与项目规则）",
        "",
    ]
    if field:
        lines.extend(["## 任务现场", *field, ""])
    origin = str(action.get("origin") or "").strip()
    if origin:
        lines.extend(["## 交接来源", f"- 来源：{origin}（由运行时派生，不是用户新指令）", ""])
    lines.extend([
        "## 期望证据",
        str(action.get("expected_evidence") or "").strip(),
        "",
        "## 回填方式",
        f"1. 登记原始证据：`copilot_dispatch.py evidence --state {state_path} "
        f"--add --id {next_eid} --file <绝对路径>`（或 `--capture-cmd` 采集命令输出）",
        f"2. 回填工作项：`copilot_dispatch.py record --state {state_path} "
        f"--id {action.get('id')} --status done --result \"实际结果\" --evidence {next_eid}`",
        f"3. 若完成条件因此闭合：`copilot_dispatch.py criterion --state ... "
        f"--id {criterion_hint} --status met --evidence {next_eid}`"
        + (f"（本工作项还对应 {'、'.join(criterion_extra)}，分别执行同一命令）"
           if criterion_extra else ""),
        "4. 继续推进：`copilot_auto.py drive --state ...`（回填会返回续跑码 10；"
        "必须再次 drive，不以工作单/报告为终点）",
        "",
        "## 交接约束",
        "- 本工作项已写入调度领取（短租约）：不要重复派发同一项，也不要新建同义工作项。",
        "- 失败或受阻时：`record --status failed` 让运行时派生替换路线，或 `block "
        "--work-item ... --reason ... --needs ...` 只冻结本项；不要静默跳过。",
        "- 完成后立即 `record` + `drive`；不得只输出“下一步计划”就结束回合。",
        "",
        "## 授权提醒",
        "工作单不是授权：不得越过用户原始授权；commit / push / 发布 / 部署 / 付费 / "
        "生产数据 / Provider 或安全策略修改仍需用户明确授权。",
    ])
    return "\n".join(lines)


def _print_work_orders(state: dict, actions: list[dict], state_path: str,
                       dispatch_path: str = "") -> None:
    next_eid = G.next_evidence_id(state)
    for index, action in enumerate(actions):
        if index:
            print("\n---\n")
        print(work_order(state, action, state_path,
                         next_eid if index == 0 else f"E{int(next_eid[1:]) + index}"))
    if dispatch_path:
        print(f"\n原生派发已写入：{dispatch_path}")
        print("执行：用 Executor 子代理完成工作项后，运行")
        print("  native_agent.py execution --state ... --dispatch ... --work-item ...")
        print("  copilot_auto.py ingest --state ... --result-file <execution.json>")


def _write_dispatch(state: dict, ready: list[dict], path: str,
                    args) -> str:
    # 只有「计划内」工作项走原生派发；PARTIAL 本地派生的恢复/复核工作项由
    # ZCode 主代理直接执行并用 CLI 回填，不属于任何计划。
    plan_id = str(ready[0].get("plan_id") or "")
    batch = [a for a in ready if str(a.get("plan_id") or "") == plan_id]
    if not batch:
        raise AutoError("原生派发没有可派发的工作项。")
    plan = NB._plan_record(state, plan_id) if plan_id else None
    existing = state.get("native_dispatch")
    env = NB.build_dispatch(state, batch, plan=plan, existing=existing)
    state = G.load_state(path)
    # 求值与写入之间另一进程可能已收口；CLOSED 状态不允许再写入派发。
    if bool((state.get("closure") or {}).get("closed")):
        raise AutoError("任务已收口（CLOSED），不能写入原生派发。")
    state["native_dispatch"] = env
    G.save_state(path, state)
    out = args.dispatch_out or (os.path.splitext(path)[0] + ".dispatch.json")
    out = os.path.abspath(out)
    directory = os.path.dirname(out) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".dispatch-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(env, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out


# ── drive ──────────────────────────────────────────────────────────────────
def _dispatch_module():
    """惰性导入调度执行器：模块级不引入网络客户端（cognition_call）。

    `copilot_dispatch` 会导入 `cognition_call`（唯一允许访问网络与凭据的模块）；
    `copilot_auto` 的模块级依赖必须保持零网络，所以只在真正调度时才导入。
    """
    import copilot_dispatch as D
    return D


def _drive_cognition_step(path: str, args, *, gates_passed: bool = False,
                    prefer_family: str = "",
                    closure_ready: dict | None = None,
                    cache: dict | None = None) -> dict:
    """drive 内的有界调度步：失败只打印，不改变 drive 的退出码与阶段。"""
    try:
        D = _dispatch_module()
        # 传 `execute=None`：由调度层按“有效策略 + 本命令是否为调度点”判定。
        # drive 是调度点，`--cognition` 省略时按任务策略（v9.29 起默认 advise：只打印，
        # 不付费；任务级或命令行 auto 才执行，显式 off/advise 都不付费）。
        return D._cognition_schedule_step(
            path, args, gates_passed=gates_passed,
            prefer_family=prefer_family,
            closure_ready=closure_ready, cache=cache)
    except Exception as exc:  # noqa: BLE001 — 认知不可用不阻断工程推进
        print(f"认知调度未完成（{exc}）；按本地证据继续，不阻断。", file=sys.stderr)
        return {"executed": "", "error": str(exc)}


def _progress_enabled(state: dict) -> bool:
    """推进循环是否生效：显式初始化，或配置启用自动接管（v9.28）。"""
    if PROGRESS is None:
        return False
    try:
        return bool(PROGRESS.loop_enabled_for_state(state))
    except Exception:  # noqa: BLE001 - 推进循环损坏不应阻断常规 drive
        return False


def _progress_root(state: dict) -> str:
    return DOT_STORE.dot_root(state.get("workspace") or "")


def _progress_advance(path: str, state: dict, *, source: str = "drive") -> dict:
    if not _progress_enabled(state):
        return {}
    try:
        return PROGRESS.progress_advance(
            _progress_root(state), state_path=path, source=source)
    except (G.GovernanceError, ValueError, OSError) as exc:
        print(f"推进循环：本地错误（不阻断主流程）：{exc}")
        return {"action": "error", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - DotError/NeedsUser/Conflict
        print(f"推进循环：{exc}")
        return {"action": "needs_user", "error": str(exc)}


def _print_progress_result(result: dict) -> None:
    if not result:
        return
    action = result.get("action")
    kind = str(result.get("kind") or "GUIDANCE")
    if action in ("request_created", "request_reused", "post_pass_requested",
                  "requested"):
        if kind == "POST_PASS_REVIEW" or action == "post_pass_requested":
            print(f"推进循环：POST_PASS_REVIEW {action} "
                  f"request_id={result.get('request_id')}")
        else:
            print(f"推进循环：GUIDANCE {action} "
                  f"request_id={result.get('request_id')} "
                  f"（gap {str(result.get('gap_id') or '')[:12]}，"
                  f"iteration {result.get('iteration_id')}）")
        if result.get("send_allowed"):
            print(f"  下一步（前台）：{result.get('command')}")
        elif kind != "POST_PASS_REVIEW":
            print("  当前为后台草稿（send_allowed=false）；前台会话中运行："
                  f"dot_control.py progress-advance --state <state> --foreground")
        elif result.get("command"):
            print(f"  下一步：{result.get('command')}")
    elif action in ("blocked", "blocked_unchanged"):
        notification = result.get("notification") or {}
        if action == "blocked_unchanged":
            print("推进循环：同一阻塞没有实质变化，不重复通知用户。")
            if notification.get("block"):
                print(f"  阻塞点：{notification.get('block')}")
            if notification.get("needs"):
                print(f"  需要：{notification.get('needs')}")
        else:
            print("推进循环：该项需要用户处理（只暂停受影响事项，其余已授权工作继续）。")
            print(f"  阻塞点：{notification.get('block') or '（未记录）'}")
            if notification.get("evidence"):
                print("  证据：" + "、".join(notification["evidence"]))
            if notification.get("tried"):
                for line in notification["tried"]:
                    print(f"  已尝试：{line}")
            if notification.get("recommended"):
                print(f"  推荐：{notification.get('recommended')}")
            if notification.get("needs"):
                print(f"  需要的决定/资源：{notification.get('needs')}")
        print("  解除后从原任务续跑（input --consume / unblock），不另开任务。")
    elif action == "skipped":
        print(f"推进循环：本轮不需要咨询 Dot（{result.get('reason')}）")


def _print_delivery_status(path: str, state: dict) -> None:
    """工程 PASS 与交付分别陈述：未授权的交付只标记为“未执行”。"""
    if PROGRESS is None:
        return
    try:
        loop = PROGRESS.load_progress(_progress_root(state),
                                      str(state.get("task_id") or ""))
    except Exception:  # noqa: BLE001 - 只读展示失败不影响收口
        return
    post = loop.get("post_pass") or {}
    plan = post.get("delivery_plan") or {}
    if not plan:
        return
    delivery = loop.get("delivery") or {}
    candidate = plan.get("candidate") or {}
    print("Git 交付状态（工程 PASS 与交付是两件事）：")
    print(f"  候选绑定：verification_digest="
          f"{str(candidate.get('verification_digest') or '')[:16]} "
          f"HEAD={str(candidate.get('git_head') or '')[:12]} "
          f"branch={candidate.get('git_branch') or '-'}")
    files = ((plan.get("commit") or {}).get("files")) or []
    print("  只暂存：" + ("、".join(files) if files else "（无）"))
    if not delivery:
        print("  执行状态：未执行（未获 commit/push 授权，只保留指令）。")
        print(f"  已授权后执行：dot_control.py progress-deliver --state {path} "
              "--commit [--push --repo <r> --branch <b> --scope <s>] "
              "--authorized-by user --authorization-note '<授权依据>'")
        return
    commit = delivery.get("commit") or {}
    push = delivery.get("push") or {}
    print(f"  执行状态：{delivery.get('state')}")
    if commit.get("executed"):
        print(f"  本地提交：{str(commit.get('sha') or '')[:12]}（未推送不等于已交付）")
    else:
        print("  本地提交：未执行")
    if push.get("executed"):
        print(f"  推送：{push.get('remote')}/{push.get('branch')} "
              f"远端 SHA={str(push.get('remote_sha') or '')[:12]} "
              f"核验={push.get('remote_verify')}")
    else:
        print("  推送：未执行" + (f"（{push.get('blocked_by')}）"
                                   if push.get("blocked_by") else ""))
    if delivery.get("state") == "PUSH_BLOCKED":
        if push.get("blocked_by") == "branch_protection":
            print("  分支保护拒绝推送：停止该交付步骤，不绕过保护、不自行创建 PR。")
        else:
            print("  推送被拒绝（非保护类）：停止该交付步骤，不 --force、不改走 PR。")


def drive(args) -> int:
    path = _state_path(args)
    # 领取方必须是任务归属会话（子代理回落到父会话）：否则子代理领取的工作项
    # 会以另一个身份隐藏 1800s，父会话的 Stop 守卫看到 wait/required=False，
    # 回合就此结束——这正是“打印了 NEXT 却没人执行”的根因之一。
    owner = G.effective_owner(path)
    # 单次驱动内工作区不会被本进程改写：代码快照与证据摘要只算一次，
    # 后续求值/派生/收口复用同一份，避免同一命令里重复扫描 git 工作区。
    cache: dict = {}
    # 生命周期调度（v9.6）：drive 是有界消费点，每条命令最多执行 1 个义务。
    # 收口前的窗口（family E）在 PASS 分支单独处理，不占用这个额度。
    cognition_used = False
    # 固定步数只是“单进程内的有界工作量”，不是任务完成上限：跑满步数时按
    # 进展摘要判断是“还在推进”还是“原地打转”，前者继续、后者才报错。
    progress_start = G.progress_digest(G.load_state(path))
    for step in range(MAX_DRIVE_STEPS):
        state = G.load_state(path)
        evaluation = G.evaluate(state, cache=cache, owner=owner)
        phase = evaluation.get("phase")
        print(f"[{step}] {state.get('task_id')} → {phase}：{evaluation.get('reason')}")
        cognition_advice = evaluation.get("cognition") or {}
        # 非 PASS 阶段：把建议显示为调度义务（auto 时由调度步真正执行）。
        if phase != "PASS" and cognition_advice.get("action") in ("consult", "plan", "review"):
            print(f"认知 {cognition_advice.get('mode')} 建议（{cognition_advice.get('recommended_action')}，"
                  f"阶段 {cognition_advice.get('stage') or '-'}，"
                  f"复杂度 {(cognition_advice.get('complexity') or {}).get('level') or '-'}）："
                  f"{cognition_advice.get('reason')}")
            if cognition_advice.get("command"):
                print(f"  可选调用：{cognition_advice['command']}")
            print("  说明：认知只是 advisory；不影响阶段、门禁与收口判定。")
        if phase == "CLOSED":
            print(G.render_status(state, evaluation, cache=cache))
            if _progress_enabled(state):
                try:
                    PROGRESS.mark_closed(_progress_root(state), state_path=path)
                except Exception:  # noqa: BLE001 - 只读标记失败不影响收口
                    pass
            return EXIT_DONE
        if phase == "BLOCKED":
            print(G.render_status(state, evaluation, cache=cache))
            if _progress_enabled(state):
                _print_progress_result(_progress_advance(path, state))
            # 用户可能刚好在这一回合补齐了授权：先把未处置的用户输入指出来，
            # 让主代理用原话解除对应阻塞，而不是在“等用户”里结束回合。
            pending_inputs = _pending_inputs(path)
            actionable = [row for row in pending_inputs if row.get("actionable")]
            for row in pending_inputs:
                quote_text = str(row.get("text") or "").replace("\n", " ")
                quote_text = quote_text[:200] + ("…" if len(quote_text) > 200 else "")
                print(f"未处置用户输入 {row.get('input_id')}：{quote_text}")
                print("  → copilot_dispatch.py input --state "
                      f"{path} --consume {row.get('input_id')} "
                      "--block-id <B...> --reason \"<依据>\"")
                print("  → 与任务无关时：copilot_dispatch.py input --state "
                      f"{path} --dismiss {row.get('input_id')} "
                      "--reason \"<原因>\"")
            G.persist_next_step(path, evaluation.get("continuation") or {},
                                phase=phase,
                                pending_inputs=[str(row.get("input_id") or "")
                                                for row in pending_inputs])
            if actionable:
                # 用户刚给出可处置的输入：不能以“等用户”结束，必须先落地授权。
                print("本回合有未处置的用户输入：先用原话解除对应阻塞（或 dismiss），"
                      "再 drive；不要直接结束回合。")
                return EXIT_EXECUTE
            # continuation() 对 BLOCKED 恒给出 required=False；若这里仍要求继续，
            # 说明求值口径不一致（例如阻塞范围标记错误），报错而不是空转到上限。
            if (evaluation.get("continuation") or {}).get("required"):
                raise AutoError(
                    "阶段为 BLOCKED 但续跑判定仍要求继续："
                    "请检查阻塞范围（--work-item）与完成条件归属。")
            return EXIT_WAIT
        if phase == "PASS":
            # 收口顺序：最终工程验证（PASS + 验证完成）→ 按需的收口认知判断 →
            # 收口。验证缺口（合同要求的测试没有执行痕迹）时暂不收口：交给
            # continuation 的 verify 动作，由主代理先补齐验证。
            readiness = evaluation.get("closure_readiness")
            if not isinstance(readiness, dict):
                readiness = G.closure_readiness(state, cache=cache)
            if not readiness.get("ready"):
                print("G1–G3 已通过，但最终工程验证尚未完成："
                      "暂不执行认知收口判断、暂不收口。")
                for blocker in G.closure_blockers_text(readiness):
                    print(f"- {blocker}")
                print("先补齐上述验证缺口（必要测试的执行证据、条件核销、证据登记"
                      "或质量报告的用户接受），再重新 drive。")
                G.persist_next_step(path,
                                    evaluation.get("continuation") or {},
                                    phase=phase)
                return EXIT_EXECUTE
            # PASS 后处理（仅启用了推进循环的任务）：首次 PASS 必须自动进入
            # POST_PASS_REVIEW；审查/裁定/交付计划未完成前不得自动收口。
            if _progress_enabled(state):
                gate = _progress_advance(path, state)
                action = gate.get("action") or ""
                if action in ("request_created", "request_reused", "requested"):
                    _print_progress_result(gate)
                    print("任务首次达到 PASS：已进入 POST_PASS_REVIEW。"
                          "先按上述请求获取 Dot 的独立分析，审查完成（或登记跳过）"
                          "并生成 Git 交付计划后再 drive 收口。")
                    G.persist_next_step(
                        path,
                        {"required": True, "action": "execute",
                         "reason": "PASS 后审查/交付计划尚未完成",
                         "next_command": gate.get("command") or ""},
                        phase=phase)
                    return EXIT_EXECUTE
                if action in ("awaiting_review", "awaiting_adjudication",
                              "awaiting_delivery", "needs_user"):
                    print(f"PASS 后处理未完成（{action}）：")
                    if gate.get("command"):
                        print(f"  下一步：{gate.get('command')}")
                    if gate.get("items"):
                        print("  待裁定的必须修复项：" + "、".join(gate["items"]))
                    G.persist_next_step(
                        path,
                        {"required": True, "action": "execute",
                         "reason": f"PASS 后处理未完成：{action}",
                         "next_command": gate.get("command") or ""},
                        phase=phase)
                    return EXIT_EXECUTE
                if action in ("blocked_must_fix", "blocked_unverified"):
                    if action == "blocked_unverified":
                        print("POST_PASS_REVIEW 的必须修复项本地无法核实："
                              "补证后重新裁定，不得据此收口。")
                        if gate.get("items"):
                            print("  待补证：" + "、".join(gate["items"]))
                        print(f"  下一步：{gate.get('command')}")
                    else:
                        print("POST_PASS_REVIEW 发现本地已确认的必须修复项："
                              "任务不能带着该缺口收口。")
                        for item in gate.get("must_fix") or []:
                            print(f"- {item.get('item_id')} {item.get('text')}")
                        print("先回到唯一状态机修复并重新求值："
                              f"{gate.get('command')}")
                    G.persist_next_step(
                        path,
                        {"required": True, "action": "execute",
                         "reason": ("存在无法核实的必须修复项"
                                    if action == "blocked_unverified"
                                    else "存在已确认的必须修复项"),
                         "next_command": gate.get("command") or ""},
                        phase=phase)
                    return EXIT_EXECUTE
                if action == "ready":
                    _print_delivery_status(path, state)
                if action == "error":
                    print("推进循环本地出错：为不绕过门禁，暂不自动收口。")
                    return EXIT_EXECUTE
            if str(state.get("lifecycle_owner") or "") == "dot":
                # Dot 主导：工程 PASS 只说明条件与 G1–G3 已过，收口裁定归 Dot。
                # 本地 drive 不替 Dot 写 CLOSED（v10.3），把下一步固定为
                # “请求 POST_PASS_REVIEW 并按裁定收口”，required=False 让 Stop
                # 守卫不再以“必须收口”为由反复续跑。
                print("工程 PASS 已就绪；lifecycle_owner=dot：收口裁定归 Dot，"
                      "本地不自行 CLOSED。")
                print("下一步：准备 POST_PASS_REVIEW 材料并通过 Bridge 请求 Dot 裁定"
                      "（dot_control.py bridge-open --kind POST_PASS_REVIEW …）；"
                      "裁定后 closure --close --by dot --dot-request <request_id>。")
                G.persist_next_step(
                    path,
                    {"required": False, "action": "wait",
                     "reason": "工程 PASS 已就绪，等待 Dot POST_PASS_REVIEW 与收口裁定",
                     "next_command": ("dot_control.py bridge-open --kind "
                                      "POST_PASS_REVIEW …")},
                    phase=phase)
                return EXIT_DONE
            # 这里必须消费调度，否则收口 CONSULT 在 drive 路径上永远不可达。
            step = _drive_cognition_step(path, args, gates_passed=True,
                                         prefer_family="E",
                                         closure_ready=readiness, cache=cache)
            # 认知收口判断是 advisory：采纳只是可选审计记录，不阻塞收口。
            # 调度步返回的内存状态可直接复用；但它真执行了认知调用时，新记录由
            # 子进程写入磁盘，内存副本已过期，必须重读。
            fresh = step.get("state") if isinstance(step, dict) else None
            if not isinstance(fresh, dict) or step.get("executed"):
                fresh = G.load_state(path)
            # 采纳提示不在这里打印命令：drive 随后立即收口，操作者拿回控制权时
            # 普通 `cognition-accept` 已被 CLOSED 拒绝（v9.18.0 实测 EXIT=2）。
            # 提示在收口成功后按实际状态给出可执行命令（见下）。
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
            # 收口快照要记录真实生效的**任务级**调度策略与自动执行事实，否则
            # drive 路径收口的任务在审计里只能看到 unknown/默认值。命令级
            # `--cognition off` 只是本次覆盖，不能写进任务级快照。
            try:
                D = _dispatch_module()
                policy = D._task_policy(fresh)
                auto_exec = D._auto_execution_allowed()
                # 本次 drive 的有效策略（命令级 --cognition 优先）：只用于处置
                # 依据，不写任务级快照。
                resolution = D._policy_resolution(args, fresh)
                command_policy = str(resolution.get("override") or "")
                command_source = str(resolution.get("source") or "")
            except Exception:  # noqa: BLE001 - 策略记录失败不阻断收口
                policy, auto_exec = "", None
                command_policy, command_source = "", ""
            try:
                closure = G.close_task(path, cache=cache, cognition_entry="drive",
                                       cognition_policy=policy,
                                       cognition_auto=auto_exec,
                                       command_policy=command_policy,
                                       command_source=command_source)
            except G.GovernanceError as exc:
                # 强制主模型义务未完成是“还有可做的下一步”，不是内部错误：
                # 打印补救命令并以 EXIT_EXECUTE 继续，而不是以 12 结束回合。
                print(f"暂不能收口：{exc}")
                return EXIT_EXECUTE
            print(f"G1–G3 通过，任务已收口：verdict={closure.get('verdict')} "
                  f"iteration={closure['iteration_id']} by={closure['closed_by']}")
            if _progress_enabled(state):
                try:
                    PROGRESS.mark_closed(_progress_root(state), state_path=path)
                except Exception:  # noqa: BLE001 - 只读标记失败不影响收口
                    pass
            quality = closure.get("quality") or {}
            if quality.get("verdict") == "pass_with_warnings":
                print("质量结论："
                      f"{str(quality.get('raw_verdict') or 'PASS_WITH_WARNINGS').upper()}"
                      "（原始结论保留，不改写为 PASS）")
            closed_state = G.load_state(path)
            for warning in G.cognition_schedule_warnings(closed_state):
                print(f"提醒（非阻断）：{warning}")
            # 采纳是可选审计事实：提示只在当前状态可执行时给出命令。此刻任务已
            # CLOSED，普通登记会被拒绝，因此走既有的 `--historical` 回填通道。
            pending_acceptance = G.closure_acceptance_pending(closed_state)
            if pending_acceptance:
                print("提醒（非阻断）：收口阶段的认知判断尚未登记采纳：")
                print(f"- 调用：{pending_acceptance['call_id']}"
                      f"（stage=closure，最终验证摘要 "
                      f"{pending_acceptance['digest']}）")
                print("可选：" + G.cognition_accept_command(
                    closed_state, pending_acceptance["call_id"]))
                print("不登记采纳不影响收口，也不改变 G1–G3；任务已 CLOSED，"
                      "该命令走历史回填通道（--historical）。")
            return EXIT_DONE
        if phase == "RUNNING":
            cont = evaluation.get("continuation") or {}
            if cont.get("required"):
                print(f"续跑：{cont.get('action')} —— {cont.get('reason')}")
            if not cognition_used:
                # 有界消费：先兑现当前的认知窗口（最多 1 次），再交付工作单，
                # 这样认知判断能影响本次执行而不是事后补记。
                cognition_used = True
                before_seq = state.get("save_seq")
                _drive_cognition_step(path, args)
                if G.load_state(path).get("save_seq") != before_seq:
                    # 调度步可能已写入调用记录：重新读取，避免领取被 CAS 拒绝。
                    state = G.load_state(path)
            ready = G.ready_actions(state, owner=owner)
            if not ready:
                print("阶段为 RUNNING 但没有可领取工作项；重新求值。")
                continue
            chosen = ready[: int(args.max_actions or 1)]
            dispatch_path = ""
            dispatchable = [a for a in chosen if str(a.get("plan_id") or "")]
            if state.get("execution_backend") == "native" and dispatchable:
                # 原生 dispatch 一次只覆盖一个计划；工作单必须与 dispatch 同集合，
                # 不能出现“打印了工作项但 dispatch 文件里没有”的情况。
                anchor = str(dispatchable[0].get("plan_id") or "")
                chosen = [a for a in chosen
                          if not str(a.get("plan_id") or "")
                          or str(a.get("plan_id") or "") == anchor]
                dispatchable = [a for a in chosen
                                if str(a.get("plan_id") or "") == anchor]
                try:
                    dispatch_path = _write_dispatch(state, dispatchable, path, args)
                except NB.BridgeError as exc:
                    raise AutoError(f"生成原生派发失败 [{exc.code}]：{exc}") from None
                # 原生派发已改写状态（save_seq 递增），必须重新读取再领取，
                # 否则领取写入会被 CAS 拒绝。
                state = G.load_state(path)
            # 调度领取落盘：同一工作项不会同时交给两个会话；租约到期自动失效，
            # 崩溃不会永久锁死工作。领取只是交办事实，不是执行完成。
            try:
                claimed = G.claim_actions(state, [a["id"] for a in chosen],
                                          owner=owner)
                if claimed["claimed"]:
                    G.save_state(path, state)
            except G.GovernanceError as exc:
                raise AutoError(
                    "状态在求值与领取之间被其它会话推进；请重新运行 drive："
                    f"{exc}") from None
            if not claimed["claimed"]:
                # 另一个会话刚领取了这些项：回到求值，不要重复打印。
                print("工作项已被其它会话领取；重新求值。")
                continue
            print(f"调度领取：{', '.join(claimed['claimed'])}（领取方 "
                  f"{claimed['owner']}，租约 {claimed['ttl']}s；回填后自动释放）")
            if claimed["busy"]:
                print("未领取（其它会话持有有效租约）：" + "、".join(claimed["busy"]))
            _print_work_orders(state, chosen, path, dispatch_path)
            G.persist_next_step(path, cont, phase=phase,
                                pending_inputs=[str(row.get("input_id") or "")
                                                for row in _pending_inputs(path)])
            return EXIT_EXECUTE
        # PARTIAL：本地派生下一步，不等待任何外部判断。
        cont = evaluation.get("continuation") or {}
        if not cont.get("required") and cont.get("action") == "wait":
            # 唯一可能：工作项已被其它会话领取且没有其它可派生缺口。等待对方的
            # 回填或租约到期即可，这不是整体 BLOCKED，也不需要用户授权。
            print(f"等待其它会话回填：{cont.get('reason')}")
            G.persist_next_step(path, cont, phase=phase)
            return EXIT_WAIT
        before = G.progress_digest(state)
        created = G.derive_work(state, cache=cache)
        if not created:
            print("PARTIAL 但无法派生新的工作项（派生上限或状态异常）；"
                  "请检查未闭合条件与停摆项。", file=sys.stderr)
            return EXIT_ERROR
        G.begin_iteration(state, note=str(evaluation.get("reason") or ""))
        G.save_state(path, state)
        print("已派生工作项：" + ", ".join(a["id"] for a in created))
        after = G.progress_digest(G.load_state(path))
        if after == before and not any(a["origin"] == "partial-next"
                                       for a in created):
            print("警告：本次派生没有改变进展摘要；下一轮若重复，将记录替代方案要求。")
        # PARTIAL 不停摆：派生工作项之后，为启用了推进循环的任务生成/复用
        # GUIDANCE 草稿（只创建信封，不发送）。幂等键保证同一缺口不重复外发。
        if _progress_enabled(state):
            _print_progress_result(_progress_advance(path, state))
    state = G.load_state(path)
    final_eval = G.evaluate(state, cache=cache, owner=owner)
    G.persist_next_step(path, final_eval.get("continuation") or {},
                        phase=str(final_eval.get("phase") or ""))
    if G.progress_digest(state) != progress_start:
        # 本次驱动确实推进了进展（派生/回填/条件核销），只是单进程步数用完：
        # 这是“继续”而不是错误，下一轮 drive 从新状态接着走。
        print(f"本次已推进进展，达到单进程 {MAX_DRIVE_STEPS} 步上限；"
              "状态已保存，继续执行下一轮 drive。")
        return EXIT_EXECUTE
    print(f"连续 {MAX_DRIVE_STEPS} 步没有产生任何进展；状态已保留，"
          "请检查工作项是否被反复派生同一任务。", file=sys.stderr)
    return EXIT_ERROR

# ── ingest ─────────────────────────────────────────────────────────────────
def _existing_result(state: dict, sha: str) -> dict | None:
    for rec in state.get("native_results") or []:
        if isinstance(rec, dict) and str(rec.get("result_sha256") or "") == sha:
            return rec
    return None


def _record_attempt(path: str, kind: str, envelope: dict, code: str,
                    message: str) -> None:
    """把被拒的信封尝试追加到任务目录的 review-attempts.jsonl（只记元数据）。

    实现复用 `governance.log_attempt`，让执行 ingest 被拒与信封生成被拒落在同一份
    尝试记录里，`review-metrics` 口径一致。
    """
    G.log_attempt(path, kind, code, message, envelope)


def _ingest_execution(path: str, envelope: dict) -> int:
    state = G.load_state(path)
    dispatch = state.get("native_dispatch")
    try:
        normalized = NB.validate_execution_result(envelope, dispatch, state)
    except NB.BridgeError as exc:
        _record_attempt(path, "execution", envelope, exc.code, exc.message)
        raise AutoError(f"执行信封被拒绝 [{exc.code}]：{exc}") from None
    sha = normalized["result_sha256"]
    if _existing_result(state, sha):
        print(f"执行结果已回填（{sha[:16]}…），幂等跳过。")
        return EXIT_DONE
    for item in normalized["evidence"]:
        try:
            G.register_evidence(state, item["id"], kind=item.get("kind") or "file",
                                file_path=item["file"], note=item.get("note") or "")
        except G.GovernanceError as exc:
            raise AutoError(f"证据 {item.get('id')} 登记失败：{exc}") from None
    result_text = f"{normalized['summary']}\n\n{normalized['result']}"
    # 证据、工作项回填、native_results 与 binding 消费在同一次 save_state 落盘：
    # 任一步失败都不留下“action=done 但无结果/未消费”的单边成功。
    try:
        G.record_action_state(
            state, normalized["work_item_id"], normalized["status"],
            result=result_text,
            evidence_ids=[item["id"] for item in normalized["evidence"]])
    except G.GovernanceError as exc:
        raise AutoError(f"工作项回填失败：{exc}") from None
    binding = dict(normalized.get("execution_binding") or {})
    if binding:
        stored = G.find_execution_binding(state, str(binding.get("binding_id") or ""))
        if stored is None:
            raise AutoError(
                f"执行 binding {binding.get('binding_id')} 不存在；不能回填该执行结果。")
        if stored.get("consumed"):
            raise AutoError(
                "执行 binding 已被消费；同一 binding 不能重放另一份执行结果。")
        if str(stored.get("nonce") or "") != str(binding.get("nonce") or ""):
            raise AutoError("执行 binding nonce 与状态记录不一致。")
        stored["consumed"] = True
        stored["consumed_by_result_sha256"] = sha
        stored["consumed_at"] = G.now_iso()
    state.setdefault("native_results", []).append({
        "result_sha256": sha,
        "task_id": normalized.get("task_id") or "",
        "work_item_id": normalized["work_item_id"],
        "dispatch_id": normalized["dispatch_id"],
        "plan_id": normalized["plan_id"],
        "plan_sha256": normalized["plan_sha256"],
        "iteration_id": normalized["iteration_id"],
        "status": normalized["status"],
        "summary": normalized["summary"],
        "result": normalized["result"][:G.MAX_RESULT_CHARS],
        "evidence": normalized["evidence"],
        "executor": normalized["executor"],
        "executor_metadata_path": normalized.get("executor_metadata_path") or "",
        "timing": normalized["timing"],
        "usage": normalized["usage"],
        "test_commands": normalized.get("test_commands") or [],
        "test_artifacts": normalized.get("test_artifacts") or [],
        "code_scope_sha256": normalized.get("code_scope_sha256") or "",
        "code_scope_excluded_paths": normalized.get(
            "code_scope_excluded_paths") or [],
        "execution_binding": binding,
        "received": G.now_iso(),
    })
    G._history(state, "native_result_ingested", {
        "work_item_id": normalized["work_item_id"],
        "result_sha256": sha,
        "dispatch_id": normalized["dispatch_id"],
        "status": normalized["status"],
        "evidence_ids": [item["id"] for item in normalized["evidence"]],
    })
    G.save_state(path, state)
    print(f"执行结果已回填：{normalized['work_item_id']} → {normalized['status']} "
          f"sha256={sha[:16]}… 证据 {', '.join(i['id'] for i in normalized['evidence'])}")
    return EXIT_DONE


def ingest(args) -> int:
    path = _state_path(args)
    if not args.result_file:
        raise AutoError("请提供 --result-file（执行信封）。原生复核信封已随 G4 "
                        "退役；独立复核请用 copilot_dispatch.py cognition-review。")
    envelope = _load_json(args.result_file)
    kind = NB.classify_native_result(envelope)
    if kind != "execution":
        raise AutoError("--result-file 不是执行结果信封。")
    _ingest_execution(path, envelope)
    return EXIT_DONE


# ── CLI ────────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="copilot_auto.py",
        description="Copilot 持续推进器（--cognition auto 时每条命令最多 1 次建议性调用）")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("drive", help="推进任务：收口 / 输出工作单 / 派生下一步")
    p.add_argument("--state", required=True)
    p.add_argument("--dispatch-out", default="",
                   help="native 后端的 dispatch 输出路径")
    p.add_argument("--cognition", default="",
                   choices=("", "off", "advise", "auto"),
                   help="认知生命周期调度：auto（默认，有界执行 1 个义务）/ "
                        "advise（只给命令）/ off（只记录义务）")
    p.add_argument("--max-actions", type=int, default=1,
                   help="一次输出的工作单数量（默认 1，避免并行改写冲突）")
    p.set_defaults(func=drive)

    p = sub.add_parser("ingest", help="回填原生执行信封")
    p.add_argument("--state", required=True)
    p.add_argument("--result-file", default="")
    p.set_defaults(func=ingest)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        code = args.func(args) or 0
    except (AutoError, G.GovernanceError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"ERROR: 状态写入/文件操作失败：{exc}", file=sys.stderr)
        return EXIT_ERROR
    # 会话绑定：drive/ingest 成功推进（0/10/11）后才表示本会话负责该任务。
    # 出错（12）时状态未推进，不留下会把 Stop 误触发到本会话的绑定。
    if code != EXIT_ERROR:
        try:
            G.touch_session(str(getattr(args, "state", "") or ""))
        except Exception:  # noqa: BLE001 - 旁路绑定失败不能改变命令结论
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
