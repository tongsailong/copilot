#!/usr/bin/env python3
"""v9.19 P10：逐条建议身份、四态处置与证据—验证—收口串联。

锁定十类事实（不联网、不调用模型）：

1. 建议身份由调用 + 栏目位置决定，改写文本不会产生“新建议”；
2. ACCEPTED 必须有实际修改证据；验证结论独立记录（默认 pending，待验证）；
3. PARTIALLY_ACCEPTED 必须分别说明做了/没做；
4. REJECTED 必须有理由；
5. DEFERRED 必须有理由与可检查的后续触发；
6. 未登记 / 已归档证据不能充当处置依据；
7. 不属于该调用的建议 ID、只完成一半的调用都不能登记；
8. 处置或证据换绑会改变最终验证摘要（旧收口结论失效）；
9. 处置历史追加保留，建议本身不因处置而消失；
10. 未启用逐条处置的历史/普通任务保持原有收口语义，普通收口不被阻断。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import v6_support as F

G = F.G
import cognition_call as CC  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"


def think_record(*, strategy: str = "先测后改",
                 priority: list[str] | None = None,
                 decisions: list[str] | None = None,
                 mode: str = "CONSULT") -> dict:
    return {
        "schema": CC.THINK_SCHEMA, "mode": mode,
        "model": CC.MODEL, "model_resolved": CC.MODEL,
        "requested_model": CC.MODEL, "actual_model": CC.MODEL,
        "fallback_used": False, "attempts": 1, "attempt_count": 1,
        "reasoning_effort": "high", "reasoning_mode": "standard",
        "reasoning_resolved": {"effort": "high"}, "reasoning_verified": True,
        "zero_tool": True, "request_id": "req-1", "trace_id": "trace-1",
        "response_id": "resp-1", "materials_sha256": "e" * 64,
        "materials_chars": 10, "request_sha256": "r" * 64,
        "reply_text": "judgment: ok", "reply_sha256": "a" * 64,
        "reply_chars": 10, "usage": {"total_tokens": 42},
        "usage_available": True, "latency_ms": 1,
        "judgment": "先补测试", "goal_understanding": "确认交付可靠",
        "essence": "缺少验证", "strategy": strategy,
        "priorities": [], "priority": list(priority or []),
        "decisions": list(decisions or []),
        "tradeoffs": [], "risks": [], "verify": [], "reconsult": [],
        "unverified": [], "completed_at": G.now_iso(),
    }


class AdviceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    def start(self, *, tracked: bool = True) -> dict:
        state = G.start_state(
            self.state_path, goal="整理构建脚本", contract=CONTRACT,
            risk="low", task_id="v919-advice", workspace=self.dir,
            task_kind="standard", review_opt=False,
            test_policy={"required": False})
        if tracked:
            G.enable_advice_tracking(self.state_path, reason="测试逐条处置",
                                     by="zcode")
        return state

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def save(self, state: dict) -> None:
        G.save_state(self.state_path, state)

    def evidence(self, eid: str, text: str) -> None:
        state = self.state()
        G.register_evidence(state, eid, kind="text", text=text)
        self.save(state)

    def meet(self, eid: str = "E1") -> None:
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=[eid])

    def record_call(self, **kwargs) -> str:
        G.record_cognition_call(
            self.state_path, think_record(**kwargs), mode="CONSULT",
            materials_sha256="e" * 64)
        state = self.state()
        return G.cognition_call_id(state["cognition_calls"][-1])

    def advice_ids(self, call_id: str) -> list[str]:
        record = next(item for item in self.state()["cognition_calls"]
                      if G.cognition_call_id(item) == call_id)
        return [item["advice_id"] for item in G.advice_items(record)]

    def dispose(self, call_id: str, advice_id: str, **kwargs) -> dict:
        return G.record_advice_disposition(
            self.state_path, call_id, advice_id, **kwargs)


class AdviceIdentityTests(AdviceBase):
    def test_advice_ids_are_stable_and_positional(self):
        self.start()
        call_id = self.record_call(strategy="逐屏核对")
        record = next(item for item in self.state()["cognition_calls"]
                      if G.cognition_call_id(item) == call_id)
        first = G.advice_items(record)
        self.assertEqual(len(first), 1)
        again = G.advice_items(record)
        self.assertEqual([item["advice_id"] for item in first],
                         [item["advice_id"] for item in again])
        rewritten = dict(record)
        rewritten["strategy"] = "完全不同的建议文本"
        changed = G.advice_items(rewritten)
        self.assertEqual(changed[0]["advice_id"], first[0]["advice_id"],
                         "同一栏目位置改写文本不产生新建议")
        self.assertNotEqual(changed[0]["text_sha256"],
                            first[0]["text_sha256"],
                            "文本摘要用于发现“同位置被换成了别的话”")
        # 栏目与位置决定身份：priority 的第 0 条与 strategy 不是同一条。
        two = self.record_call(priority=["先跑回归"])
        self.assertEqual(len(self.advice_ids(two)), 2)
        self.assertNotEqual(self.advice_ids(two)[0], self.advice_ids(two)[1])


class AdviceDispositionTests(AdviceBase):
    def setUp(self):
        super().setUp()
        self.start()
        self.call_id = self.record_call(priority=["先补测试", "再改实现"])
        self.ids = self.advice_ids(self.call_id)
        self.evidence("E1", "修改后的实现文件")
        self.evidence("E2", "定向测试输出")

    def test_accepted_requires_change_evidence_and_defaults_to_pending(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="accepted",
                         decision="先写失败测试")
        self.assertIn("修改证据", str(ctx.exception))
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="accepted",
                              decision="先写失败测试再改实现",
                              evidence_refs=["E1"])
        entry = result["advice"]
        self.assertEqual(entry["disposition"], "accepted")
        self.assertEqual(result["status_label"], "ACCEPTED")
        self.assertEqual(entry["evidence_resolution"]["linked"], ["E1"])
        # 采纳不等于验证通过：默认待验证，且不能以“零验证证据”冒充通过。
        self.assertEqual(entry["verification"]["status"], "pending")
        self.assertEqual(result["verification_status"], "pending")
        self.assertEqual(entry["verification"]["evidence_refs"], [])

    def test_verification_states_require_matching_evidence(self):
        for status in ("passed", "partial", "failed"):
            with self.assertRaises(G.GovernanceError) as ctx:
                self.dispose(self.call_id, self.ids[0],
                             disposition="accepted", decision="已实现",
                             evidence_refs=["E1"],
                             verification_status=status,
                             outcome="验证结果")
            self.assertIn("验证证据", str(ctx.exception))
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="accepted",
                         decision="已实现", evidence_refs=["E1"],
                         verification_status="failed",
                         verification_refs=["E2"])
        self.assertIn("实际结果", str(ctx.exception))
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="accepted", decision="已实现",
                              evidence_refs=["E1"],
                              verification_status="passed",
                              verification_refs=["E2"],
                              outcome="定向测试 12/12 通过")
        self.assertEqual(result["verification_label"], "PASSED")
        self.assertEqual(result["advice"]["verification"]["outcome"],
                         "定向测试 12/12 通过")

    def test_partial_verification_needs_outcome_and_not_done(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0],
                         disposition="partially_accepted",
                         decision="补了单测", not_done="端到端未验",
                         evidence_refs=["E1"],
                         verification_status="partial",
                         verification_refs=["E2"])
        self.assertIn("实际结果", str(ctx.exception))
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="partially_accepted",
                              decision="补了单测", not_done="端到端未验",
                              evidence_refs=["E1"],
                              verification_status="partial",
                              verification_refs=["E2"],
                              outcome="单测通过，端到端覆盖缺失")
        self.assertEqual(result["verification_status"], "partial")

    def test_rejected_or_deferred_cannot_carry_verification(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="rejected",
                         reason="无关", verification_status="passed",
                         verification_refs=["E2"])
        self.assertIn("只有 accepted", str(ctx.exception))

    def test_verification_status_moves_digest(self):
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"])
        pending = G.closure_verification_digest(self.state())
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"],
                     verification_status="failed",
                     verification_refs=["E2"],
                     outcome="回归失败 3 项")
        failed = G.closure_verification_digest(self.state())
        self.assertNotEqual(pending, failed,
                            "验证结论必须进入摘要，失败不能被隐藏")
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"],
                     verification_status="passed",
                     verification_refs=["E2"],
                     outcome="修复后通过")
        passed = G.closure_verification_digest(self.state())
        self.assertNotIn(passed, (pending, failed))
        entry = self.state()["cognition_calls"][-1]["advice"][0]
        self.assertEqual(len(entry["verification"]["history"]), 2,
                         "验证状态变更保留历史，失败不被覆盖抹掉")

    def test_verification_gaps_block_new_style_closure(self):
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"])
        gaps = G.advice_verification_gaps(self.state())
        self.assertEqual([gap["advice_id"] for gap in gaps], [self.ids[0]])
        self.assertEqual(gaps[0]["verification_status"], "pending")
        # 有据的 failed（结果说明 + 验证证据）是合法验证终态：不再算“未完成
        # 验证”缺口，但仍会进入摘要并在收口摘要显式列出（v9.22.x）。
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"],
                     verification_status="failed",
                     verification_refs=["E2"], outcome="回归失败")
        self.assertEqual(G.advice_verification_gaps(self.state()), [])
        self.assertEqual(
            [item["advice_id"]
             for item in G.advice_failed_verifications(self.state())],
            [self.ids[0]])
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"],
                     verification_status="passed",
                     verification_refs=["E2"], outcome="修复后通过")
        self.assertEqual(G.advice_verification_gaps(self.state()), [])
        self.assertEqual(G.advice_failed_verifications(self.state()), [])

    def test_malformed_failed_is_still_a_gap(self):
        # 残缺的 failed（缺结果说明）不是合法终态，仍是未完成验证缺口；直接注入
        # 以绕开登记入口的必填校验，模拟历史/手工畸形数据。
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"])
        state = self.state()
        entry = state["cognition_calls"][-1]["advice"][0]
        entry["verification"] = {
            "schema": G.ADVICE_VERIFICATION_SCHEMA,
            "status": "failed", "outcome": "", "evidence_refs": ["E2"],
        }
        self.save(state)
        gaps = G.advice_verification_gaps(self.state())
        self.assertEqual([gap["advice_id"] for gap in gaps], [self.ids[0]])
        self.assertIn("结果说明", gaps[0]["reason"])
        self.assertEqual(G.advice_failed_verifications(self.state()), [])

    def test_legacy_disposition_without_verification_is_not_a_gap(self):
        # 升级前登记的历史条目没有 verification 字段：只读展示 legacy_unknown，
        # 不追溯判成失败，也不阻断旧任务。
        self.state()
        state = self.state()
        state["cognition_calls"][0]["advice"] = [{
            "schema": G.ADVICE_SCHEMA, "advice_id": self.ids[0],
            "kind": "priority", "index": 0, "text_sha256": "x",
            "disposition": "accepted", "decision": "历史做法",
            "evidence_refs": ["E1"], "verification_refs": ["E2"],
        }]
        state.pop("advice_verification", None)
        self.save(state)
        self.assertEqual(G.advice_verification_gaps(self.state()), [])
        view = G.advice_view(self.state(), self.call_id)["advice"][0]
        self.assertEqual(view["verification_status"], "legacy_unknown")
        self.assertNotIn("verification", self.state()["cognition_calls"][0]["advice"][0])

    def test_partially_accepted_requires_done_and_not_done(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0],
                         disposition="partially_accepted",
                         decision="只在本地补了测试")
        self.assertIn("没做什么", str(ctx.exception))
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="partially_accepted",
                              decision="补了一个失败用例",
                              not_done="端到端截图尚未补齐")
        self.assertEqual(result["status_label"], "PARTIALLY_ACCEPTED")
        self.assertEqual(result["advice"]["not_done"],
                         "端到端截图尚未补齐")

    def test_rejected_requires_reason(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="rejected")
        self.assertIn("理由", str(ctx.exception))
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="rejected",
                              reason="该建议与当前交付目标无关")
        self.assertEqual(result["status_label"], "REJECTED")

    def test_deferred_requires_reason_and_trigger(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="deferred",
                         reason="本轮不处理")
        self.assertIn("触发条件", str(ctx.exception))
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="deferred", reason="本轮不处理",
                              trigger="下一轮合同新增性能条件时")
        self.assertEqual(result["status_label"], "DEFERRED")
        self.assertEqual(result["advice"]["trigger"],
                         "下一轮合同新增性能条件时")

    def test_unregistered_or_archived_evidence_is_refused(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="accepted",
                         decision="已修改", evidence_refs=["E99"],
                         verification_refs=["E2"])
        self.assertIn("未登记", str(ctx.exception))
        state = self.state()
        G.drop_evidence(state, "E2", "测试归档")
        self.save(state)
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, self.ids[0], disposition="accepted",
                         decision="已修改", evidence_refs=["E1"],
                         verification_refs=["E2"])
        self.assertIn("已归档", str(ctx.exception))

    def test_closure_rechecks_verification_evidence_still_valid(self):
        # 登记时通过、登记后验证证据被归档：收口复核必须重新发现，不能只凭
        # “注册时有效”放行（v9.22.x：R1 验证闭环的证据有效性复核）。
        self.dispose(self.call_id, self.ids[0], disposition="accepted",
                     decision="已实现", evidence_refs=["E1"],
                     verification_status="passed",
                     verification_refs=["E2"], outcome="定向测试通过")
        self.assertEqual(G.advice_verification_gaps(self.state()), [])
        state = self.state()
        G.drop_evidence(state, "E2", "证据文件被替换，需重新采集")
        self.save(state)
        gaps = G.advice_verification_gaps(self.state())
        self.assertEqual([gap["advice_id"] for gap in gaps], [self.ids[0]])
        self.assertIn("已归档", gaps[0]["reason"])

    def test_malformed_verification_refs_are_not_expanded(self):
        # `list("E2")` → ['E','2']、`list({"E2": 1})` → 键集合：畸形引用一旦被
        # 展开，就可能在收口时被当成本任务的有效验证证据。
        view = G.advice_verification_of({
            "verification": {"status": "passed", "outcome": "x",
                             "evidence_refs": "E2"}})
        self.assertEqual(view["evidence_refs"], [])
        view = G.advice_verification_of({
            "verification": {"status": "failed", "outcome": "x",
                             "evidence_refs": {"E2": 1}}})
        self.assertEqual(view["evidence_refs"], [])
        view = G.advice_verification_of({
            "verification": {"status": "passed", "outcome": "x",
                             "evidence_refs": ["E2", 3, None, " "]}})
        self.assertEqual(view["evidence_refs"], ["E2"])

    def test_unknown_advice_or_unfinished_call_is_refused(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose(self.call_id, "ADV-0000000000",
                         disposition="rejected", reason="不存在")
        self.assertIn("不属于调用", str(ctx.exception))
        with self.assertRaises(G.GovernanceError) as ctx:
            self.dispose("SCdoesnotexist", self.ids[0],
                         disposition="rejected", reason="不存在")
        self.assertIn("不存在", str(ctx.exception))

    def test_disposition_history_is_appended_not_deleted(self):
        self.dispose(self.call_id, self.ids[0], disposition="rejected",
                     reason="暂不处理")
        result = self.dispose(self.call_id, self.ids[0],
                              disposition="deferred", reason="排到下一轮",
                              trigger="下一轮开始")
        entry = result["advice"]
        self.assertEqual(entry["disposition"], "deferred")
        self.assertEqual(len(entry["history"]), 1)
        self.assertEqual(entry["history"][0]["disposition"], "rejected")
        # 建议集合来自冻结回答：处置不会“删掉”任何一条建议。
        self.assertEqual(len(self.advice_ids(self.call_id)), 3)
        self.assertEqual(result["pending"], self.ids[1:])


class AdviceDigestTests(AdviceBase):
    def setUp(self):
        super().setUp()
        self.start()
        self.call_id = self.record_call()
        self.advice_id = self.advice_ids(self.call_id)[0]
        self.evidence("E1", "修改文件 A")
        self.evidence("E2", "验证输出 1")
        self.evidence("E3", "验证输出 2")

    def digest(self) -> str:
        return G.closure_verification_digest(self.state())

    def test_disposition_and_relink_change_digest(self):
        pending = self.digest()
        self.dispose(self.call_id, self.advice_id, disposition="rejected",
                     reason="与目标无关")
        rejected = self.digest()
        self.assertNotEqual(pending, rejected,
                            "建议状态变化必须使旧摘要失效")
        self.dispose(self.call_id, self.advice_id,
                     disposition="accepted", decision="按建议改了实现",
                     evidence_refs=["E1"], verification_refs=["E2"])
        accepted = self.digest()
        self.assertNotEqual(rejected, accepted)
        self.assertEqual(accepted, self.digest(), "无变化时摘要稳定")
        self.dispose(self.call_id, self.advice_id,
                     disposition="accepted", decision="按建议改了实现",
                     evidence_refs=["E1"], verification_refs=["E3"])
        relinked = self.digest()
        self.assertNotEqual(accepted, relinked,
                            "验证证据换绑必须产生新摘要")

    def test_digest_contains_advice_rows_only_when_tracked(self):
        tracked = self.state()
        self.assertTrue(G.advice_tracking_enabled(tracked))
        self.assertEqual(len(G.advice_digest_rows(tracked)), 1)
        tracked["advice_tracking"] = ""
        self.assertFalse(G.advice_tracking_enabled(tracked))
        self.assertEqual(G.advice_digest_rows(tracked), [])
        self.assertNotEqual(G.closure_verification_digest(tracked),
                            G.closure_verification_digest(self.state()))


class AdviceClosureTests(AdviceBase):
    def _ready(self) -> None:
        self.evidence("E1", "可复核的结果文件")
        self.meet()

    def test_pending_advice_blocks_closure_until_disposed(self):
        self.start()
        self.call_id = self.record_call()
        advice_id = self.advice_ids(self.call_id)[0]
        self._ready()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        message = str(ctx.exception)
        self.assertIn(advice_id, message)
        self.assertIn("cognition-accept", message)
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))
        self.dispose(self.call_id, advice_id, disposition="rejected",
                     reason="该建议不在本轮交付范围")
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])

    def test_pending_verification_blocks_closure_until_passed(self):
        self.start()
        self.call_id = self.record_call()
        advice_id = self.advice_ids(self.call_id)[0]
        self._ready()
        self.evidence("E2", "定向验证输出")
        self.dispose(self.call_id, advice_id, disposition="accepted",
                     decision="已实现建议", evidence_refs=["E1"])
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        message = str(ctx.exception)
        self.assertIn(advice_id, message)
        self.assertIn("验证未闭环", message)
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))
        self.dispose(self.call_id, advice_id, disposition="accepted",
                     decision="已实现建议", evidence_refs=["E1"],
                     verification_status="passed",
                     verification_refs=["E2"], outcome="定向测试通过")
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])
        self.assertTrue(closure["cognition_acceptance"]["advice_verification"])
        self.assertEqual(
            closure["cognition_acceptance"]["advice_verification_gaps"], 0)

    def test_iteration_change_does_not_hide_pending_advice(self):
        self.start()
        self.call_id = self.record_call()
        advice_id = self.advice_ids(self.call_id)[0]
        state = self.state()
        G.begin_iteration(state, note="重开后的新一轮")
        self.save(state)
        self._ready()
        # 迭代更替不是处置：已纳入账本的未处置建议必须继续阻断收口。
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        self.assertIn(advice_id, str(ctx.exception))
        self.dispose(self.call_id, advice_id, disposition="rejected",
                     reason="该建议不在本轮交付范围")
        self.assertTrue(G.close_task(self.state_path)["closed"])

    def test_untracked_task_keeps_old_closure_semantics(self):
        self.start(tracked=False)
        self.record_call()
        self._ready()
        state = self.state()
        self.assertFalse(G.advice_tracking_enabled(state))
        self.assertEqual(G.advice_pending(state), [])
        before = G.closure_verification_digest(state)
        closure = G.close_task(self.state_path)
        self.assertTrue(closure["closed"])
        self.assertEqual(before,
                         G.closure_verification_digest(self.state()))


class ClosureReanchorTests(AdviceBase):
    """v9.20.0 收口重锚定：只允许“建议行自身变化”重锚，交付物变化仍失败关闭。

    2026-12-02 评审发现这两个行为没有测试覆盖：收口调用的摘要既记录调用前的
    最终验证摘要，又包含该调用自己的建议行，于是“处置自己的建议”会让摘要永远
    过期。修复后的边界必须锁住——交付物（条件证据/测试/报告）先变了再处置，
    不能把旧判断洗成新判断。
    """

    def setUp(self):
        super().setUp()
        self.start()
        self.evidence("E1", "可复核的结果文件")
        self.meet()
        self.call_id = self.record_closure_call()
        self.advice_id = self.advice_ids(self.call_id)[0]

    def record_closure_call(self) -> str:
        record = think_record(priority=[])
        record["stage"] = "closure"
        G.record_cognition_call(
            self.state_path, record, mode="CONSULT",
            materials_sha256="e" * 64)
        return G.cognition_call_id(self.state()["cognition_calls"][-1])

    def call_record(self) -> dict:
        return next(item for item in self.state()["cognition_calls"]
                    if G.cognition_call_id(item) == self.call_id)

    def events(self) -> list[str]:
        return [str(item.get("event") or "")
                for item in self.state().get("history") or []]

    def test_disposing_own_advice_reanchors_to_current_digest(self):
        self.dispose(self.call_id, self.advice_id,
                     disposition="rejected", reason="不在本轮交付范围")
        self.assertEqual(self.call_record()["final_verification_digest"],
                         G.closure_verification_digest(self.state()))
        self.assertIn("closure_cognition_reanchored", self.events())

    def test_delivery_change_before_disposition_blocks_reanchor(self):
        before = self.call_record()["final_verification_digest"]
        # 交付物先变：新增条件证据使“排除本调用建议行”的摘要也移动。
        self.evidence("E2", "新增的验证输出")
        G.record_criterion(self.state_path, "C1", "met",
                           evidence_ids=["E1", "E2"])
        self.assertNotEqual(G.closure_verification_digest(self.state()), before)
        self.dispose(self.call_id, self.advice_id,
                     disposition="rejected", reason="不在本轮交付范围")
        self.assertEqual(self.call_record()["final_verification_digest"], before,
                         "交付物变化后不得重锚定旧判断")
        self.assertNotIn("closure_cognition_reanchored", self.events())
        with self.assertRaises(G.GovernanceError):
            G.close_task(self.state_path)


class EvidencePathTests(AdviceBase):
    def test_relative_path_uses_workspace_base_and_records_identity(self):
        os.makedirs(os.path.join(self.dir, "docs"))
        with open(os.path.join(self.dir, "docs", "out.log"), "w",
                  encoding="utf-8") as fh:
            fh.write("结果一\n")
        self.start(tracked=False)
        state = self.state()
        entry = G.register_evidence(state, "E1", file_path="docs/out.log",
                                    task_dir=self.dir)
        self.save(state)
        self.assertEqual(entry["path_base"], "workspace")
        self.assertEqual(entry["path_input"], "docs/out.log")
        self.assertEqual(entry["path_key"],
                         os.path.realpath(os.path.join(self.dir, "docs",
                                                       "out.log")))

    def test_same_basename_different_bytes_is_recorded_not_merged(self):
        for name, body in (("a", "一"), ("b", "二")):
            os.makedirs(os.path.join(self.dir, name))
            with open(os.path.join(self.dir, name, "out.log"), "w",
                      encoding="utf-8") as fh:
                fh.write(body)
        self.start(tracked=False)
        state = self.state()
        G.register_evidence(state, "E1", file_path="a/out.log",
                            task_dir=self.dir)
        entry = G.register_evidence(state, "E2", file_path="b/out.log",
                                    task_dir=self.dir)
        self.save(state)
        self.assertEqual(entry["name_collision_with"], ["E1"])
        self.assertNotEqual(
            G.load_state(self.state_path)["evidence"][0]["sha256"],
            entry["sha256"])

    def test_relative_escape_is_refused(self):
        outside = os.path.join(os.path.dirname(self.dir), "outside.log")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("外部文件\n")
        self.addCleanup(lambda: os.path.exists(outside) and os.unlink(outside))
        self.start(tracked=False)
        state = self.state()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.register_evidence(state, "E1", file_path="../outside.log",
                                task_dir=self.dir)
        self.assertIn("逃逸", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
