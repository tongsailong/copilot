#!/usr/bin/env python3
"""v9.17.1 强制认知义务完整性（P1-A / P1-B）回归。

不变量：**任何被识别为评审优化的任务，从任何事件入口（A/B/C/E、复用、手动
材料）进入，都必须建立一条有效的“真实主模型”义务；只有指定主模型真实答复
（成功、无兜底、actual_model 与义务要求一致、任务归属一致）才能核销。**

分组：

A. 事件入口：C/E/B/复用/手动建议都不能绕过 A；调度层兜底与建议层给出同一契约。
B. 模型身份：required_model 固化、Astra 兜底/显式 Astra/缺身份/跨任务都不核销；
   普通刷新不覆盖、已结算义务保持原身份。
C. 回归：T0 仍 0 调用、T0 评审优化仍强制 A、等级窗口不变、无误报、正式 REVIEW
   不变、advisory 不进入 Finding 台账、G1–G3 不变、用户取消语义不受影响。

本文件所有认知通道都是替身，不发起任何真实模型请求。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import v6_support as F

G = F.G
import review_policy as RP  # noqa: E402
import cognition_call as CC  # noqa: E402
import cognition_schedule as SCH  # noqa: E402
import copilot_stop_guard as SG  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"
REVIEW_OPT_INTENT = "请对当前工具函数做一次评审，并优化最明显的问题"
PLAIN_OPT_GOAL = "优化启动速度，缩短冷启动耗时"


def think_result(*, requested: str = "", actual: str = "",
                 fallback: bool = False, mode: str = "CONSULT") -> dict:
    """构造一次已完成的认知调用结果（默认真实主模型答复）。"""
    requested = requested or CC.DEFAULT_MODEL
    actual = actual or requested
    return {
        "schema": CC.THINK_SCHEMA, "mode": mode,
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


class IntegrityBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    # ── 状态构造 ─────────────────────────────────────────────────────────
    def start_state(self, *, goal: str = "交付可复核结果", kind: str = "mechanical",
                    risk: str = "low", intent: str = "",
                    review_opt: bool | None = None) -> dict:
        return G.start_state(
            self.state_path, goal=goal, contract=CONTRACT, risk=risk,
            task_id="integrity-task", workspace=self.dir, task_kind=kind,
            intent=intent, review_opt=review_opt,
            test_policy={"required": False})

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def obligations(self, family: str = "") -> list[dict]:
        return [item for item in SCH.obligations(self.state())
                if isinstance(item, dict)
                and (not family or str(item.get("family")) == family)]

    def sync(self, advice: dict | None = None, *, origin: str = "") -> dict:
        state = self.state()
        synced = G.sync_cognition_schedule(
            state,
            advice=advice if isinstance(advice, dict)
            else G.cognition_advice_summary(state),
            policy="advise", auto_execution=False, origin=origin)
        if synced["changes"]:
            G.save_state(self.state_path, state)
        return synced

    def record_call(self, *, requested: str = "", actual: str = "",
                    fallback: bool = False, obligation_id: str = "",
                    raw: dict | None = None) -> dict:
        record = raw if isinstance(raw, dict) else think_result(
            requested=requested, actual=actual, fallback=fallback)
        return G.record_cognition_call(
            self.state_path, record, mode="CONSULT",
            materials_sha256="e" * 64, obligation_id=obligation_id)

    def add_evidence(self, text: str = "构建与测试输出摘要") -> None:
        state = self.state()
        G.register_evidence(state, "E1", kind="text", text=text)
        G.save_state(self.state_path, state)


# ── A. 事件入口：任何入口都不能绕过强制 A ─────────────────────────────────
class EventEntryTests(IntegrityBase):
    def test_a1_start_forces_a_for_review_opt_t0(self):
        self.start_state(kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        advice = G.cognition_advice_summary(self.state())
        self.assertEqual(advice["family"], "A")
        self.assertTrue(advice["require_primary_model"])
        self.assertEqual(advice["required_model"], CC.primary_model_identity())
        self.sync(origin="start")
        rows = self.obligations("A")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["require_primary_model"])
        self.assertTrue(rows[0]["review_optimization"])
        self.assertEqual(rows[0]["required_model"], CC.primary_model_identity())

    def test_a2_c_event_cannot_bypass_unproven_a(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        ob = self.obligations("A")[0]
        # 兜底答复不满足 A（模型真实性）。
        self.record_call(requested=CC.DEFAULT_MODEL, actual="gpt-6.2-astra",
                         fallback=True, obligation_id=ob["obligation_id"])
        # 之后出现一个真实 C 事件：决策点。
        G.add_decision(self.state_path, "需要在两个方向之间取舍")
        advice = G.cognition_advice_summary(self.state())
        self.assertEqual(advice["family"], "A",
                         "A 未被真实主模型答复前，C 事件不能取代启动义务")
        self.assertEqual(advice["event"], "startup")

    def test_a3_closure_ready_cannot_bypass_a(self):
        self.start_state(kind="feature", risk="low", intent=REVIEW_OPT_INTENT)
        self.add_evidence()
        state = self.state()
        advice = G.cognition_advice_summary(
            state, closure_ready={"ready": True, "digest": "d" * 16})
        self.assertEqual(advice["family"], "A",
                         "收口就绪也不能跳过未完成的强制 A")
        self.assertTrue(advice["require_primary_model"])

    def test_a4_schedule_backstop_creates_a_instead_of_c(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(
            {"action": "consult", "family": "C", "event": "decision-point",
             "instance": "manual-c", "mode": "CONSULT",
             "stage": "development", "level": "recommended"},
            origin="record")
        rows = SCH.obligations(self.state())
        families = [str(item.get("family")) for item in rows]
        self.assertEqual(families, ["A"],
                         "C 建议进入时调度层必须先建立 A，且不追加 C 义务")
        self.assertEqual(rows[0]["required_model"], CC.primary_model_identity())

    def test_a5_schedule_backstop_creates_a_instead_of_plan(self):
        self.start_state(kind="feature", intent=REVIEW_OPT_INTENT)
        self.sync(
            {"action": "plan", "family": "B", "event": "plan-needed",
             "instance": "manual-b", "mode": "PLAN", "stage": "planning",
             "level": "recommended"},
            origin="plan")
        rows = SCH.obligations(self.state())
        self.assertEqual([str(item.get("family")) for item in rows], ["A"])

    def test_a6_external_forced_advice_gets_canonical_model(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        state = self.state()
        instance = RP.sha256_text(RP.canonical_json(
            [state["contract_sha256"], "startup"]))[:16]
        self.sync(
            {"action": "consult", "family": "A", "event": "startup",
             "instance": instance, "mode": "CONSULT",
             "stage": "understanding", "level": "recommended",
             "question": "q", "reason": "r",
             "review_optimization_required": True,
             "require_primary_model": True},
            origin="manual")
        rows = self.obligations("A")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["required_model"], CC.primary_model_identity(),
                         "外部建议缺模型标识时必须由调度层补齐规范身份")

    def test_a7_genuine_a_then_c_event_proceeds(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        ob = self.obligations("A")[0]
        self.record_call(obligation_id=ob["obligation_id"])
        G.add_decision(self.state_path, "需要在两个方向之间取舍")
        advice = G.cognition_advice_summary(self.state())
        self.assertEqual(advice["family"], "C")
        self.sync(advice, origin="record")
        rows = SCH.obligations(self.state())
        self.assertEqual(len([item for item in rows
                              if item.get("family") == "A"]), 1,
                         "A 已核销后不得重复建立")
        self.assertEqual(len([item for item in rows
                              if item.get("family") == "C"]), 1)

    def test_a8_reuse_advice_creates_a_when_missing(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(
            {"action": "reuse", "review_optimization": {"hit": True},
             "reuse_primary_ok": True, "covered": {"CONSULT": True}},
            origin="record")
        rows = SCH.obligations(self.state())
        self.assertEqual([str(item.get("family")) for item in rows], ["A"],
                         "复用建议不能在没有 A 义务时冒充已满足")
        self.assertEqual(rows[0]["status"], "due")


# ── B. 模型身份：只有指定主模型真实答复才能核销 ───────────────────────────
class ModelIdentityTests(IntegrityBase):
    def setUp(self):
        super().setUp()
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        self.ob_id = self.obligations("A")[0]["obligation_id"]

    def test_b1_obligation_records_required_identity(self):
        row = self.obligations("A")[0]
        self.assertTrue(row["require_primary_model"])
        self.assertTrue(row["review_optimization"])
        self.assertEqual(row["required_model"], CC.primary_model_identity())

    def test_b2_primary_answer_settles(self):
        record = self.record_call(obligation_id=self.ob_id)
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["source"], "executed")
        self.assertEqual(row["call_id"], record["call_id"])
        self.assertEqual(record["required_model"], CC.primary_model_identity())
        self.assertTrue(record["required_model_confirmed"])

    def test_b3_fallback_answer_does_not_settle(self):
        record = self.record_call(requested=CC.DEFAULT_MODEL,
                                  actual="gpt-6.2-astra", fallback=True,
                                  obligation_id=self.ob_id)
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["source"], "degraded-fallback")
        self.assertNotEqual(row["status"], "satisfied")
        self.assertFalse(record["required_model_confirmed"])

    def test_b4_explicit_alternate_model_does_not_settle(self):
        """显式 Astra 是它自己的主模型，但不能核销要求 SOL 的义务。"""
        record = self.record_call(requested="gpt-6.2-astra",
                                  actual="gpt-6.2-astra",
                                  obligation_id=self.ob_id)
        self.assertTrue(RP.call_is_primary(record), "显式 Astra 自身是主模型答复")
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["source"], "model-mismatch")
        self.assertFalse(record["required_model_confirmed"])

    def test_b5_missing_actual_model_does_not_settle(self):
        raw = think_result()
        raw.update({"actual_model": "", "model": "", "model_resolved": ""})
        record = self.record_call(raw=raw, obligation_id=self.ob_id)
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["source"], "model-identity-missing")
        self.assertFalse(record["required_model_confirmed"])

    def test_b7_refresh_never_overwrites_required_model(self):
        state = self.state()
        G.sync_cognition_schedule(
            state,
            advice={"action": "consult", "family": "A", "event": "startup",
                    "instance": self.obligations("A")[0]["instance"],
                    "mode": "CONSULT", "stage": "understanding",
                    "level": "recommended", "question": "q2", "reason": "r2",
                    "require_primary_model": True,
                    "review_optimization_required": True,
                    "required_model": "gpt-6.2-astra"},
            policy="advise", auto_execution=False, origin="drive")
        G.sync_cognition_schedule(
            state,
            advice={"action": "consult", "family": "A", "event": "startup",
                    "instance": self.obligations("A")[0]["instance"],
                    "mode": "CONSULT", "stage": "understanding",
                    "level": "recommended", "question": "q3", "reason": "r3",
                    "require_primary_model": True,
                    "review_optimization_required": True},
            policy="advise", auto_execution=False, origin="drive")
        row = [item for item in SCH.obligations(state)
               if item.get("obligation_id") == self.ob_id][0]
        self.assertEqual(row["required_model"], CC.primary_model_identity(),
                         "普通刷新不得覆盖或清空已固化的模型身份")

    def test_b8_reuse_requires_locatable_primary_record(self):
        state = self.state()
        schedule = SCH.ensure_schedule(state)
        primary = self.record_call(obligation_id="")
        state = self.state()
        schedule = SCH.ensure_schedule(state)
        SCH.sync(schedule, state,
                 {"action": "reuse", "reuse_primary_ok": True,
                  "covered": {"CONSULT": True}}, now=G.now_iso(),
                 policy="advise", auto_execution=False, origin="record")
        row = [item for item in SCH.obligations(state)
               if item.get("obligation_id") == self.ob_id][0]
        self.assertNotEqual(row["status"], "satisfied",
                            "无法定位调用记录的复用不能核销")
        SCH.sync(schedule, state,
                 {"action": "reuse", "reuse_primary_ok": True,
                  "call_id": primary["call_id"],
                  "covered": {"CONSULT": True}}, now=G.now_iso(),
                 policy="advise", auto_execution=False, origin="record")
        row = [item for item in SCH.obligations(state)
               if item.get("obligation_id") == self.ob_id][0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["source"], "reuse")

    def test_b9_cross_task_record_never_settles(self):
        model = CC.primary_model_identity()
        probe = {"require_primary_model": True, "required_model": model,
                 "task_id": "integrity-task"}
        own = {"status": "completed", "requested_model": model,
               "actual_model": model, "fallback_used": False,
               "task_id": "integrity-task"}
        other = dict(own, task_id="other-task")
        self.assertTrue(RP.obligation_answer_is_primary(probe, own))
        self.assertFalse(RP.obligation_answer_is_primary(probe, other))

    def test_b10_settled_identity_is_preserved(self):
        first = self.record_call(obligation_id=self.ob_id)
        self.sync(origin="record")
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["call_id"], first["call_id"])
        self.assertEqual(row["required_model"], CC.primary_model_identity())
        self.assertEqual(int(row.get("reopen_count") or 0), 0)


class LegacyObligationTests(IntegrityBase):
    """B6：缺 required_model 的历史义务不得被自动推断为已满足。"""

    def test_b6_legacy_obligation_without_model_fails_closed(self):
        self.start_state(kind="feature", risk="low")
        self.sync(origin="start")
        state = self.state()
        row = SCH.obligations(state)[0]
        self.assertEqual(str(row.get("family")), "A")
        row["require_primary_model"] = True
        row["review_optimization"] = True
        row.pop("required_model", None)
        G.save_state(self.state_path, state)
        record = self.record_call(obligation_id=row["obligation_id"])
        after = self.obligations("A")[0]
        self.assertEqual(after["status"], "failed")
        self.assertEqual(after["source"], "required-model-missing")
        self.assertFalse(RP.obligation_answer_is_primary(row, record))


# ── C. 回归：原有判定不被改宽或改窄 ───────────────────────────────────────
class RegressionTests(IntegrityBase):
    def test_c1_plain_t0_still_zero_calls(self):
        self.start_state(kind="mechanical", risk="low", goal=PLAIN_OPT_GOAL)
        advice = G.cognition_advice_summary(self.state())
        self.assertEqual(advice["action"], "none")
        self.sync(origin="start")
        self.assertEqual(SCH.obligations(self.state()), [])

    def test_c2_t0_review_opt_still_forces_a(self):
        self.start_state(kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        profile = RP.task_complexity(self.state())
        self.assertEqual(profile["tier"], "T0")
        self.assertIn("A", profile["windows"])
        self.assertEqual(G.cognition_advice_summary(self.state())["family"], "A")

    def test_c3_tier_windows_unchanged_without_review_opt(self):
        self.start_state(kind="mechanical", risk="low")
        profile = RP.task_complexity(self.state())
        self.assertEqual(profile["tier"], "T0")
        self.assertEqual(profile["windows"], [])

    def test_c4_plain_optimization_not_forced(self):
        self.start_state(kind="mechanical", risk="low", goal=PLAIN_OPT_GOAL)
        profile = RP.task_complexity(self.state())
        self.assertFalse(profile["review_optimization"]["hit"])
        self.assertFalse(profile["cognition_forced"])
        self.assertEqual(profile["windows"], [])

    def test_c5_c_event_suppressed_while_a_open(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        self.sync({"action": "consult", "family": "C",
                   "event": "decision-point", "instance": "manual-c",
                   "mode": "CONSULT", "stage": "development",
                   "level": "recommended"}, origin="record")
        rows = SCH.obligations(self.state())
        self.assertEqual([str(item.get("family")) for item in rows], ["A"])

    def test_c6_degraded_does_not_count_as_covered(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        ob = self.obligations("A")[0]
        self.record_call(requested=CC.DEFAULT_MODEL, actual="gpt-6.2-astra",
                         fallback=True, obligation_id=ob["obligation_id"])
        advice = G.cognition_advice_summary(self.state())
        self.assertFalse(advice["covered"]["CONSULT"]
                         and advice["action"] == "reuse")
        self.assertFalse(advice["reuse_primary_ok"])

    def test_c7_formal_review_path_unchanged(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        advice = G.cognition_advice_summary(self.state(), review_requested=True)
        self.assertEqual(advice["mode"], "REVIEW")
        self.assertFalse(advice.get("require_primary_model"))

    def test_c8_advisory_not_in_finding_ledger(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        ob = self.obligations("A")[0]
        self.record_call(obligation_id=ob["obligation_id"])
        state = self.state()
        self.assertEqual(RP.ledger_summary(state)["items"], [])

    def test_c9_g1_g3_unaffected_by_obligation(self):
        self.start_state(intent=REVIEW_OPT_INTENT)
        before = G.closure_readiness(self.state())
        self.sync(origin="start")
        after = G.closure_readiness(self.state())
        self.assertEqual(before["digest"], after["digest"])
        self.assertFalse(after["ready"])

    def test_c10_user_cancel_semantics_unchanged(self):
        self.assertTrue(SG._review_opt_cancel_prompt("取消"))
        self.assertFalse(SG._review_opt_cancel_prompt(REVIEW_OPT_INTENT))


if __name__ == "__main__":
    unittest.main()
