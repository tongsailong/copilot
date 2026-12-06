#!/usr/bin/env python3
"""v9.25 治理写入语义回归：追加/替换、写入前校验、幂等与并发、历史口径。

锁定的都是“写入事实”，不是提示：

1. `criterion` 默认**追加**引用并按 id 去重；只有 `--replace-evidence` 才替换。
2. `modified` 缺少 `--delta` 时在**保存前**拒绝，磁盘状态不变。
3. 证据登记同 id 同摘要幂等、同 id 异摘要失败；并发陈旧写入失败关闭，不丢更新。
4. 首次登记时间只从已决结论继承，pending 复核不制造跨秒时间差。
5. 历史 `sol_calls` 单列统计，不并入 cognition 指标。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import governance as G  # noqa: E402
import cognition_schedule as SCH  # noqa: E402
import v6_support as F  # noqa: E402

CONTRACT = """## 完成条件
- C1 条件一
- C2 条件二
"""


class WriteSemanticsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.state_path = os.path.join(self.dir, "state.json")
        G.start_state(self.state_path, goal="写入语义", contract=CONTRACT,
                      risk="low", task_id="writes", workspace=self.dir,
                      task_kind="mechanical")

    def add_evidence(self, state: dict, eid: str, text: str) -> dict:
        entry = G.register_evidence(state, eid, text=text)
        G.save_state(self.state_path, state)
        return entry

    def criterion(self, cid: str = "C1") -> dict:
        return G._criterion(G.load_state(self.state_path), cid)

    def record_call(self, *, at: str) -> str:
        state = G.load_state(self.state_path)
        call = {
            "call_id": "SCtest-writes",
            "mode": "CONSULT",
            "status": "completed",
            "stage": "understanding",
            "question": "测试",
            "contract_sha256": state.get("contract_sha256") or "",
            "materials_sha256": "m" * 64,
            "summary": "建议",
            "findings": [],
            "completed_at": at,
        }
        G.record_cognition_call(self.state_path, call, mode="CONSULT",
                                materials_sha256="m" * 64)
        return call["call_id"]


class CriterionEvidenceTests(WriteSemanticsBase):
    def test_append_is_default_and_deduplicates(self):
        state = G.load_state(self.state_path)
        self.add_evidence(state, "E1", "first")
        self.add_evidence(G.load_state(self.state_path), "E2", "second")
        state = G.load_state(self.state_path)
        G.record_criterion_state(state, "C1", "met", evidence_ids=["E1"])
        G.save_state(self.state_path, state)
        state = G.load_state(self.state_path)
        G.record_criterion_state(state, "C1", "met", evidence_ids=["E2"])
        G.save_state(self.state_path, state)
        self.assertEqual([r["id"] for r in self.criterion()["evidence_refs"]],
                         ["E1", "E2"])
        # 重复补充同一条不产生重复引用。
        state = G.load_state(self.state_path)
        G.record_criterion_state(state, "C1", "met", evidence_ids=["E1"])
        G.save_state(self.state_path, state)
        self.assertEqual([r["id"] for r in self.criterion()["evidence_refs"]],
                         ["E1", "E2"])

    def test_replace_requires_explicit_mode(self):
        state = G.load_state(self.state_path)
        self.add_evidence(state, "E1", "first")
        self.add_evidence(G.load_state(self.state_path), "E2", "second")
        state = G.load_state(self.state_path)
        G.record_criterion_state(state, "C1", "met", evidence_ids=["E1"])
        G.save_state(self.state_path, state)
        state = G.load_state(self.state_path)
        G.record_criterion_state(state, "C1", "met", evidence_ids=["E2"],
                                 evidence_mode="replace")
        G.save_state(self.state_path, state)
        self.assertEqual([r["id"] for r in self.criterion()["evidence_refs"]],
                         ["E2"])

    def test_invalid_mode_is_rejected(self):
        state = G.load_state(self.state_path)
        with self.assertRaises(G.GovernanceError):
            G.record_criterion_state(state, "C1", "met", evidence_ids=[],
                                     evidence_mode="merge")

    def test_met_still_requires_evidence(self):
        state = G.load_state(self.state_path)
        with self.assertRaises(G.GovernanceError):
            G.record_criterion_state(state, "C1", "met", evidence_ids=[])

    def test_cli_append_then_replace(self):
        self.add_evidence(G.load_state(self.state_path), "E1", "first")
        self.add_evidence(G.load_state(self.state_path), "E2", "second")
        first = F.run_cli("copilot_dispatch.py", "criterion",
                          "--state", self.state_path, "--id", "C1",
                          "--status", "met", "--evidence", "E1",
                          "--cognition", "off")
        self.assertIn(first.returncode, (0, 10), first.stderr)
        second = F.run_cli("copilot_dispatch.py", "criterion",
                           "--state", self.state_path, "--id", "C1",
                           "--status", "met", "--evidence", "E2",
                           "--cognition", "off")
        self.assertIn(second.returncode, (0, 10), second.stderr)
        self.assertEqual([r["id"] for r in self.criterion()["evidence_refs"]],
                         ["E1", "E2"])
        third = F.run_cli("copilot_dispatch.py", "criterion",
                          "--state", self.state_path, "--id", "C1",
                          "--status", "met", "--evidence", "E2",
                          "--replace-evidence", "--cognition", "off")
        self.assertIn(third.returncode, (0, 10), third.stderr)
        self.assertIn("替换引用", third.stdout)
        self.assertEqual([r["id"] for r in self.criterion()["evidence_refs"]],
                         ["E2"])


class AcceptanceDeltaTests(WriteSemanticsBase):
    def test_modified_without_delta_does_not_write(self):
        call_id = self.record_call(at="2026-01-01T00:00:00+00:00")
        before = G.load_state(self.state_path)
        with self.assertRaises(G.GovernanceError) as ctx:
            G.record_cognition_acceptance(self.state_path, call_id,
                                          status="modified",
                                          decision="部分采纳")
        self.assertIn("--delta", str(ctx.exception))
        after = G.load_state(self.state_path)
        record = [item for item in after["cognition_calls"]
                  if G.cognition_call_id(item) == call_id][0]
        self.assertEqual(record.get("acceptance"), {"status": "pending"})
        self.assertEqual(before.get("save_seq"), after.get("save_seq"))

    def test_first_registration_ignores_pending_review_stamp(self):
        call_id = self.record_call(at="2026-01-01T00:00:00+00:00")
        state = G.load_state(self.state_path)
        record = [item for item in state["cognition_calls"]
                  if G.cognition_call_id(item) == call_id][0]
        # 模拟一次历史 pending 复核：只有 at，没有 first_registered_at。
        record["acceptance"] = {
            "schema": "copilot-cognition-acceptance/v2",
            "status": "pending", "origin": "historical-review",
            "at": "2026-01-01T00:00:00+00:00",
        }
        G.save_state(self.state_path, state)

        real_now = G.now_iso
        G.now_iso = lambda: "2026-01-01T00:00:01+00:00"
        try:
            result = G.record_cognition_acceptance(
                self.state_path, call_id, status="accepted",
                decision="采纳", rationale="有记录")
        finally:
            G.now_iso = real_now
        entry = result["acceptance"]
        # pending 不是登记：首次登记时间就是本次写入时间，不是 pending 的 at。
        self.assertEqual(entry["first_registered_at"],
                         "2026-01-01T00:00:01+00:00")
        self.assertEqual(entry["at"], "2026-01-01T00:00:01+00:00")
        self.assertEqual(entry["registration_count"], 1)

        G.now_iso = lambda: "2026-01-01T00:00:02+00:00"
        try:
            second = G.record_cognition_acceptance(
                self.state_path, call_id, status="accepted",
                decision="再次确认", rationale="复审")
        finally:
            G.now_iso = real_now
        # 第二次登记保留首次时间，只增加登记次数。
        self.assertEqual(second["acceptance"]["first_registered_at"],
                         "2026-01-01T00:00:01+00:00")
        self.assertEqual(second["acceptance"]["registration_count"], 2)


class EvidenceIdempotencyTests(WriteSemanticsBase):
    def test_same_id_same_digest_is_idempotent(self):
        state = G.load_state(self.state_path)
        first = G.register_evidence(state, "E1", text="same")
        G.save_state(self.state_path, state)
        state = G.load_state(self.state_path)
        again = G.register_evidence(state, "E1", text="same")
        G.save_state(self.state_path, state)
        self.assertEqual(first["sha256"], again["sha256"])
        state = G.load_state(self.state_path)
        self.assertEqual([e["id"] for e in state["evidence"]], ["E1"])

    def test_same_id_different_digest_is_rejected(self):
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E1", text="same")
        G.save_state(self.state_path, state)
        state = G.load_state(self.state_path)
        with self.assertRaises(G.GovernanceError):
            G.register_evidence(state, "E1", text="different")

    def test_stale_concurrent_write_fails_closed(self):
        state_a = G.load_state(self.state_path)
        state_b = G.load_state(self.state_path)
        G.register_evidence(state_a, "E1", text="a")
        G.save_state(self.state_path, state_a)
        G.register_evidence(state_b, "E2", text="b")
        with self.assertRaises(G.GovernanceError) as ctx:
            G.save_state(self.state_path, state_b)
        self.assertIn("save_seq", str(ctx.exception))
        state = G.load_state(self.state_path)
        self.assertEqual([e["id"] for e in state["evidence"]], ["E1"])


class LegacyAccountingTests(WriteSemanticsBase):
    def test_legacy_sol_calls_are_counted_separately(self):
        state = G.load_state(self.state_path)
        state["sol_calls"] = [{"mode": "CONSULT"}, {"mode": "PLAN"},
                              {"mode": "CONSULT"}]
        stats = SCH.task_stats(state)
        self.assertEqual(stats["legacy"]["calls"], 3)
        self.assertEqual(stats["legacy"]["by_mode"], {"CONSULT": 2, "PLAN": 1})
        self.assertEqual(stats["metrics"]["invoked"], 0)
        self.assertEqual(stats["calls"]["total"], 0)
        aggregate = SCH.stats([state])
        self.assertEqual(aggregate["legacy"]["calls"], 3)
        self.assertEqual(aggregate["legacy"]["tasks_with_legacy"], 1)


if __name__ == "__main__":
    unittest.main()
