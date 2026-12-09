#!/usr/bin/env python3
"""v9.18 收口时序与强制主模型义务回归。

不变量：
1. `require_primary_model` 义务不能在未兑现时被写成 CLOSED/PASS：未执行、失败、
   兜底降级、身份无法证明都必须失败关闭，并给出可执行的补救命令。
2. 合法的非答复终态（用户明确放弃 / 外部阻塞 / 被新计划取代）不被收口同步或
   后续普通刷新重新打开。
3. 普通 advisory 义务仍然不是门禁：收口可以继续，但未执行事实必须可见。
4. 命令级 `--cognition off` 只影响本次命令，且要如实写进处置依据。
5. capture_cmd 不再静默截断；长命令仍能与合同命令对应。
6. 收口认知结论绑定的最终验证摘要变化后，旧结论被标记为不覆盖当前交付物。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import v6_support as F

G = F.G
import cognition_call as CC  # noqa: E402
import cognition_schedule as SCH  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"
REVIEW_OPT_INTENT = "请评审并优化当前工具函数最明显的问题"
PLAIN_GOAL = "整理构建脚本"


def think_result(*, requested: str = "", actual: str = "",
                 fallback: bool = False, stage: str = "") -> dict:
    requested = requested or CC.DEFAULT_MODEL
    actual = actual or requested
    record = {
        "schema": CC.THINK_SCHEMA, "mode": "CONSULT",
        "model": actual, "model_resolved": actual,
        "requested_model": requested, "actual_model": actual,
        "fallback_used": fallback, "attempts": 1, "attempt_count": 1,
        "reasoning_effort": "high", "reasoning_mode": "standard",
        "reasoning_resolved": {"effort": "high"}, "reasoning_verified": True,
        "zero_tool": True, "request_id": "req-1", "trace_id": "trace-1",
        "response_id": "resp-1", "materials_sha256": "e" * 64,
        "materials_chars": 10, "request_sha256": "r" * 64,
        "reply_text": "judgment: ok", "reply_sha256": "a" * 64,
        "reply_chars": 10, "usage": {"total_tokens": 42},
        "usage_available": True, "latency_ms": 1, "judgment": "先补测试",
        "essence": "缺少验证", "strategy": "先测后改", "tradeoffs": [],
        "risks": [], "priority": [], "verify": [], "reconsult": [],
        "unverified": [], "completed_at": G.now_iso(),
    }
    if stage:
        record["stage"] = stage
    return record


class ClosureBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    # ── 状态构造 ─────────────────────────────────────────────────────────
    def start(self, *, intent: str = "", goal: str = PLAIN_GOAL,
              task_kind: str = "mechanical",
              test_policy: dict | None = None) -> dict:
        state = G.start_state(
            self.state_path, goal=goal, contract=CONTRACT, risk="low",
            task_id="v918-task", workspace=self.dir, task_kind=task_kind,
            intent=intent, test_policy=test_policy or {"required": False})
        F.allow_cognition(self.state_path)
        return state

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def sync(self, *, policy: str = "advise", origin: str = "test") -> dict:
        state = self.state()
        synced = G.sync_cognition_schedule(
            state, advice=G.cognition_advice_summary(state),
            policy=policy, auto_execution=False, origin=origin)
        if synced["changes"]:
            G.save_state(self.state_path, state)
        return synced

    def add_evidence(self, eid: str = "E1", text: str = "构建输出",
                     capture_cmd: str = "") -> None:
        state = self.state()
        G.register_evidence(state, eid, kind="text", text=text,
                            capture_cmd=capture_cmd)
        G.save_state(self.state_path, state)

    def meet(self, cid: str = "C1", evidence: str = "E1") -> None:
        G.record_criterion(self.state_path, cid, "met", evidence_ids=[evidence])

    def dispose_advice(self, disposition: str = "rejected",
                       reason: str = "回归测试：该条建议不是本任务的交付对象") -> None:
        """评审优化任务的逐条建议在收口前必须有明确处置（v9.19）。"""
        state = self.state()
        for record in state.get("cognition_calls") or []:
            if not isinstance(record, dict):
                continue
            if str(record.get("status") or "") != "completed":
                continue
            for item in G.advice_items(record):
                G.record_advice_disposition(
                    self.state_path, G.cognition_call_id(record),
                    item["advice_id"], disposition=disposition,
                    reason=reason)

    def forced(self) -> dict:
        rows = [item for item in SCH.obligations(self.state())
                if isinstance(item, dict)
                and SCH.obligation_requires_primary(item)]
        self.assertTrue(rows, "测试前提：应存在强制主模型义务")
        return rows[0]


# ── A. 缺口识别 ──────────────────────────────────────────────────────────
class GapDetectionTests(ClosureBase):
    def test_open_forced_obligation_is_gap(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        gaps = G.forced_cognition_gaps(self.state())
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["obligation_id"], "SO1")
        self.assertEqual(gaps[0]["status"], "due")
        self.assertEqual(gaps[0]["required_model"], CC.DEFAULT_MODEL)

    def test_primary_answer_clears_gap(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        G.record_cognition_call(
            self.state_path, think_result(), mode="CONSULT",
            materials_sha256="e" * 64,
            obligation_id=str(obligation["obligation_id"]))
        self.assertEqual(G.forced_cognition_gaps(self.state()), [])

    def test_fallback_answer_does_not_clear_gap(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        G.record_cognition_call(
            self.state_path,
            think_result(actual=CC.EXPLICIT_MODELS[0], fallback=True),
            mode="CONSULT", materials_sha256="e" * 64,
            obligation_id=str(obligation["obligation_id"]))
        gaps = G.forced_cognition_gaps(self.state())
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["status"], "failed")

    def test_failed_forced_obligation_is_gap(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        state = self.state()
        G.resolve_cognition_obligation(
            state, str(obligation["obligation_id"]), status="failed",
            source="transport-error", reason="上游中断")
        G.save_state(self.state_path, state)
        gaps = G.forced_cognition_gaps(self.state())
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["disposition"], "failed")

    def test_user_waiver_is_not_gap(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        state = self.state()
        G.resolve_cognition_obligation(
            state, str(obligation["obligation_id"]), status="skipped",
            source="user-waived", reason="用户批准放弃")
        G.save_state(self.state_path, state)
        self.assertEqual(G.forced_cognition_gaps(self.state()), [])

    def test_non_forced_obligation_is_not_gap(self):
        # 非机械类型 → T1（有 A 窗口），但普通任务不强制主模型答复。
        self.start(task_kind="standard")
        self.sync()
        rows = SCH.obligations(self.state())
        self.assertTrue(rows, "测试前提：T1 任务应物化 A 窗口")
        self.assertEqual(G.forced_cognition_gaps(self.state()), [])

    def test_old_contract_forced_obligation_ignored(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        state = self.state()
        row = [item for item in SCH.obligations(state)
               if item.get("obligation_id") == "SO1"][0]
        row["contract_sha256"] = "old-contract"
        G.save_state(self.state_path, state)
        self.assertEqual(G.forced_cognition_gaps(self.state()), [])


# ── B. 收口行为 ──────────────────────────────────────────────────────────
class ClosureBehaviourTests(ClosureBase):
    def _ready(self) -> None:
        self.add_evidence()
        self.meet()

    def test_close_refused_with_actionable_remedy(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        self._ready()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        message = str(ctx.exception)
        self.assertIn("强制主模型认知义务尚未完成", message)
        self.assertIn("SO1", message)
        self.assertIn("cognition-review", message)
        self.assertIn("cognition-skip", message)
        # 失败收口不能把任务写成 CLOSED。
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))

    def test_close_time_created_obligation_also_blocks(self):
        # 评审优化意图存在、但从未同步：收口同步会补建 A 义务，补建后未执行
        # 同样不能收口（否则“补建 + 关闭”就是绕过强制要求的新通道）。
        self.start(intent=REVIEW_OPT_INTENT)
        self._ready()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        self.assertIn("强制主模型", str(ctx.exception))

    def test_user_waiver_allows_close_and_is_preserved(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        state = self.state()
        G.resolve_cognition_obligation(
            state, str(obligation["obligation_id"]), status="skipped",
            source="user-waived", reason="用户批准放弃")
        G.save_state(self.state_path, state)
        self._ready()
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])
        closed = [item for item in SCH.obligations(self.state())
                  if item.get("obligation_id") == obligation["obligation_id"]][0]
        # 收口同步不得把用户的放弃改写成“未执行/漏调”。
        self.assertEqual(closed["status"], "skipped")
        self.assertEqual(closed["skip_by"], "user-waived")
        self.assertFalse(SCH.is_missed(closed))

    def test_primary_answer_allows_close(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        G.record_cognition_call(
            self.state_path, think_result(), mode="CONSULT",
            materials_sha256="e" * 64,
            obligation_id=str(obligation["obligation_id"]))
        self.dispose_advice()
        self._ready()
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])

    def test_non_forced_due_obligation_does_not_block(self):
        self.start(task_kind="standard")
        self.sync()
        self._ready()
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])
        warnings = G.cognition_schedule_warnings(self.state())
        self.assertTrue(any("认知调度" in item for item in warnings))

    def test_command_off_attribution_is_recorded(self):
        self.start(task_kind="standard")
        self.sync(policy="advise")
        self._ready()
        G.close_task(self.state_path, cognition_policy="advise",
                     command_policy="off", command_source="command")
        rows = [item for item in SCH.obligations(self.state())
                if item.get("window") == "closed"]
        basis = "\n".join(str(item.get("disposition_basis") or "")
                          for item in rows)
        self.assertIn("本次关闭命令的有效策略为 off", basis)

    def test_drive_pass_returns_execute_when_forced_pending(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        self._ready()
        proc = F.run_cli("copilot_auto.py", "drive", "--state", self.state_path,
                         "--cognition", "off")
        self.assertEqual(proc.returncode, 10, proc.stdout + proc.stderr)
        self.assertIn("暂不能收口", proc.stdout)
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))


# ── C. 调度可见性 ────────────────────────────────────────────────────────
class ScheduleVisibilityTests(ClosureBase):
    def test_policy_off_prints_pending_and_forced_warning(self):
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        self.add_evidence()
        proc = F.run_cli("copilot_dispatch.py", "criterion", "--state",
                         self.state_path, "--id", "C1", "--status", "met",
                         "--evidence", "E1", "--cognition", "off")
        combined = proc.stdout + proc.stderr
        self.assertIn("本次命令策略为 off", combined)
        self.assertIn("强制主模型义务", combined)


# ── D. capture_cmd 长度与匹配 ────────────────────────────────────────────
class CaptureCommandTests(ClosureBase):
    def test_long_capture_command_is_stored_in_full(self):
        command = "python3 -B -m unittest " + " ".join(
            f"tests.test_module_{index}" for index in range(60))
        self.assertGreater(len(command), 500)
        self.start()
        self.add_evidence(capture_cmd=command)
        entry = self.state()["evidence"][0]
        self.assertEqual(entry["capture_cmd"], command)

    def test_over_limit_capture_command_is_rejected(self):
        self.start()
        state = self.state()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.register_evidence(state, "E1", kind="text", text="x",
                                capture_cmd="y" * (G.CAPTURE_CMD_MAX + 1))
        self.assertIn("过长", str(ctx.exception))
        self.assertIn("不会被静默截断", str(ctx.exception))

    def test_required_tests_matched_for_long_command(self):
        command = "python3 -B -m unittest " + " ".join(
            f"tests.test_module_{index}" for index in range(60))
        self.start(test_policy={"required": True, "commands": [command]})
        self.add_evidence(capture_cmd=command)
        self.meet()
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])


# ── E. 收口结论的时效性 ──────────────────────────────────────────────────
class StaleClosureTests(ClosureBase):
    def test_stale_closure_cognition_detected(self):
        self.start()
        self.add_evidence(eid="E1", capture_cmd="cmd-one")
        self.meet()
        G.record_cognition_call(
            self.state_path, think_result(stage="closure"), mode="CONSULT",
            materials_sha256="e" * 64)
        self.assertIsNone(G.stale_closure_cognition(self.state()))
        # 新的测试采集证据改变最终验证摘要：旧收口判断不再覆盖当前交付物。
        self.add_evidence(eid="E2", text="第二次采集", capture_cmd="cmd-two")
        stale = G.stale_closure_cognition(self.state())
        self.assertIsNotNone(stale)
        self.assertEqual(stale["recorded_digest"][:8],
                         stale["recorded_digest"][:8])
        self.assertNotEqual(stale["recorded_digest"],
                            stale["current_digest"])

    def test_matching_digest_is_not_stale(self):
        self.start()
        self.add_evidence(capture_cmd="cmd-one")
        self.meet()
        G.record_cognition_call(
            self.state_path, think_result(stage="closure"), mode="CONSULT",
            materials_sha256="e" * 64)
        self.assertIsNone(G.stale_closure_cognition(self.state()))

    def test_stale_answer_forces_close_refused(self):
        # SOL 反例：强制义务“已核销”，但答复绑定的是旧最终验证摘要。
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        G.record_cognition_call(
            self.state_path, think_result(), mode="CONSULT",
            materials_sha256="e" * 64,
            obligation_id=str(obligation["obligation_id"]))
        self.add_evidence(eid="E1", capture_cmd="cmd-one")
        self.meet()
        G.record_cognition_call(
            self.state_path, think_result(stage="closure"), mode="CONSULT",
            materials_sha256="e" * 64)
        # 收口结论之后最终验证又变了（新采集证据）→ 旧结论不覆盖当前交付物。
        self.add_evidence(eid="E2", text="第二次采集", capture_cmd="cmd-two")
        self.dispose_advice()
        self.assertTrue(G.forced_primary_task(self.state()))
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        message = str(ctx.exception)
        self.assertIn("已不覆盖当前交付版本", message)
        self.assertIn("--trigger new-evidence", message)
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))

    def test_remedy_trigger_is_accepted_by_cli(self):
        # 打印出来的补救命令必须真能被 CLI 接受：实测踩过 `--trigger` 用了调度事件名
        # 而不是 CLI 触发值，照抄就报 invalid choice。
        import argparse
        import copilot_dispatch as D
        parser = D.build_parser()
        sub = next(action for action in parser._actions
                   if isinstance(action, argparse._SubParsersAction))
        consult = sub.choices["cognition-consult"]
        trigger = next(action for action in consult._actions
                       if "--trigger" in (action.option_strings or [])).choices
        message = G._stale_forced_message({
            "call_id": "SCtest", "recorded_digest": "a" * 64,
            "current_digest": "b" * 64, "called_at": "2026-12-01T00:00:00+08:00"})
        used = message.split("--trigger ")[1].split(" ")[0]
        self.assertIn(used, trigger)

    def test_forced_task_without_closure_call_closes(self):
        # 没有收口认知结论时不存在“过期结论”，不得凭空阻断收口。
        self.start(intent=REVIEW_OPT_INTENT)
        self.sync()
        obligation = self.forced()
        G.record_cognition_call(
            self.state_path, think_result(), mode="CONSULT",
            materials_sha256="e" * 64,
            obligation_id=str(obligation["obligation_id"]))
        self.add_evidence(capture_cmd="cmd-one")
        self.meet()
        self.dispose_advice()
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])

    def test_stale_closure_does_not_block_plain_task(self):
        # 普通任务：认知不是门禁，过期结论只提示。
        self.start()
        self.add_evidence(eid="E1", capture_cmd="cmd-one")
        self.meet()
        G.record_cognition_call(
            self.state_path, think_result(stage="closure"), mode="CONSULT",
            materials_sha256="e" * 64)
        self.add_evidence(eid="E2", text="第二次采集", capture_cmd="cmd-two")
        self.assertIsNotNone(G.stale_closure_cognition(self.state()))
        self.assertFalse(G.forced_primary_task(self.state()))
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])


class ManualStageMaterialsTests(ClosureBase):
    """补救命令必须真能执行：手动 `--stage closure` 不需要先手写材料。"""

    def _args(self, **kwargs):
        import argparse
        return argparse.Namespace(**{"stage": "", "question": "", "reason": "",
                                     **kwargs})

    def test_closure_stage_synthesizes_materials_obligation(self):
        import copilot_dispatch as D
        self.start()
        obligation = D._manual_stage_obligation(self._args(stage="closure"),
                                               "CONSULT")
        self.assertIsNotNone(obligation)
        self.assertEqual(obligation["family"], "E")
        self.assertEqual(obligation["stage"], "closure")
        self.assertTrue(obligation["question"], "收口窗口应带默认问题")
        self.assertEqual(obligation["obligation_id"], "",
                         "手动调用不得产生调度义务")
        materials = SCH.build_materials(self.state(), obligation,
                                        readiness=G.closure_readiness(self.state()),
                                        site=False)
        self.assertIn("认知E", materials)

    def test_custom_question_wins(self):
        import copilot_dispatch as D
        obligation = D._manual_stage_obligation(
            self._args(stage="closure", question="只看证据是否支持结论"), "CONSULT")
        self.assertEqual(obligation["question"], "只看证据是否支持结论")

    def test_missing_or_unknown_stage_keeps_materials_requirement(self):
        import copilot_dispatch as D
        self.assertIsNone(D._manual_stage_obligation(self._args(), "CONSULT"))
        self.assertIsNone(
            D._manual_stage_obligation(self._args(stage="nonsense"), "CONSULT"))

    def test_other_stages_map_to_their_windows(self):
        import copilot_dispatch as D
        for stage, family in (("understanding", "A"), ("planning", "B"),
                              ("development", "C"), ("stage", "C")):
            obligation = D._manual_stage_obligation(
                self._args(stage=stage), "CONSULT")
            self.assertEqual(obligation["family"], family, stage)


class CaptureTimeoutTests(unittest.TestCase):
    """证据采集超时必须可配置：120s 默认值对全量回归偏紧，超时会产出空证据。"""

    def test_default_and_env_override(self):
        import unittest.mock as mock
        import copilot_dispatch as D
        # 默认值断言必须显式移除环境变量：外层用 COPILOT_EVIDENCE_TIMEOUT 放大
        # 采集超时时，测试进程会继承它，否则这条断言测到的是外层设置而不是默认值。
        with mock.patch.dict(os.environ):
            os.environ.pop(D.CAPTURE_TIMEOUT_ENV, None)
            self.assertEqual(D.capture_timeout(), D.CAPTURE_TIMEOUT_DEFAULT)
        with mock.patch.dict(os.environ, {D.CAPTURE_TIMEOUT_ENV: "42"}):
            self.assertEqual(D.capture_timeout(), 42.0)
        with mock.patch.dict(os.environ, {D.CAPTURE_TIMEOUT_ENV: "abc"}):
            self.assertEqual(D.capture_timeout(), D.CAPTURE_TIMEOUT_DEFAULT)
        with mock.patch.dict(os.environ, {D.CAPTURE_TIMEOUT_ENV: "-3"}):
            self.assertEqual(D.capture_timeout(), D.CAPTURE_TIMEOUT_DEFAULT)


if __name__ == "__main__":
    unittest.main()
