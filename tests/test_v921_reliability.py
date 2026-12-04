#!/usr/bin/env python3
"""v9.21 可靠性加固：证据完整性与义务审计口径。

锁定三类事实（不联网、不调用模型）：

1. 工作项/执行结果引用的证据在回填后被归档、改动或摘要过期时，收口 G2 失败
   关闭，不再只留一条非阻断提醒；
2. 重开义务保留原始 `opened_at`，另记 `reopened_at`，Stop 以当前这一轮为准；
3. `cognition-audit` 如实暴露“有状态记录但审计日志写入失败”的调用。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import v6_support as F

G = F.G
import cognition_schedule as SCH  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"


def file_evidence(tmp: str, eid: str = "E1", text: str = "结果\n") -> dict:
    path = os.path.join(tmp, eid + ".md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return {"id": eid, "task_id": "v921-task", "kind": "file",
            "path_hint": path, "sha256": G._sha256_file(path)}


class ActionEvidenceGateTests(unittest.TestCase):
    def test_archived_action_evidence_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = file_evidence(tmp)
            state = {"task_id": "v921-task", "evidence": [evidence],
                     "actions": [{"id": "A1", "status": "done",
                                  "evidence_ids": ["E1"]}]}
            ok = G._gate_action_evidence(state)
            self.assertTrue(ok["passed"], ok)
            evidence["dropped"] = True
            blocked = G._gate_action_evidence(state)
            self.assertFalse(blocked["passed"])
            self.assertIn("evidence_missing",
                          [row["code"] for row in blocked["reasons"]])
            self.assertTrue(any("A1" in row["detail"]
                                for row in blocked["reasons"]))

    def test_tampered_action_evidence_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = file_evidence(tmp)
            state = {"task_id": "v921-task", "evidence": [evidence],
                     "actions": [{"id": "A1", "status": "done",
                                  "evidence_ids": ["E1"]}]}
            with open(evidence["path_hint"], "w", encoding="utf-8") as fh:
                fh.write("被改过的内容\n")
            blocked = G._gate_action_evidence(state)
            self.assertFalse(blocked["passed"])
            self.assertIn("evidence_tampered",
                          [row["code"] for row in blocked["reasons"]])

    def test_native_result_evidence_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = file_evidence(tmp)
            state = {
                "task_id": "v921-task", "evidence": [evidence],
                "actions": [{"id": "A1", "status": "done"}],
                "native_results": [{
                    "work_item_id": "A1",
                    "evidence": [{"id": "E1",
                                  "sha256": evidence["sha256"]}],
                }],
            }
            self.assertTrue(G._gate_action_evidence(state)["passed"])
            evidence["dropped"] = True
            blocked = G._gate_action_evidence(state)
            self.assertFalse(blocked["passed"])
            self.assertTrue(any("A1 执行结果" in row["detail"]
                                for row in blocked["reasons"]))


class FinalAcceptanceActionEvidenceTests(unittest.TestCase):
    """端到端：条件证据完好，但已回填的工作项证据被归档 → G2 阻断收口。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    def test_archived_action_evidence_fails_g2(self):
        G.start_state(self.state_path, goal="验证证据完整性",
                      contract=CONTRACT, risk="low", task_id="v921-task",
                      workspace=self.dir, task_kind="standard",
                      test_policy={"required": False})
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E1", kind="text", text="工作项产出")
        G.register_evidence(state, "E2", kind="text", text="条件结论")
        G.save_state(self.state_path, state)
        G.plan_state(self.state_path, {"summary": "实现", "actions": [
            {"id": "A1", "title": "实现", "goal": "完成实现",
             "expected_evidence": "产出"}]})
        G.record_action(self.state_path, "A1", "done", result="完成",
                        evidence_ids=["E1"])
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E2"])
        state = G.load_state(self.state_path)
        G.drop_evidence(state, "E1", "模拟回填后归档")
        G.save_state(self.state_path, state)
        result = G.final_acceptance(G.load_state(self.state_path), deep=True)
        self.assertFalse(result["gates"]["G2"]["passed"])
        self.assertIn("evidence_missing",
                      [row["code"] for row in result["gates"]["G2"]["reasons"]])
        self.assertFalse(result["ready"])


class ReopenTimestampTests(unittest.TestCase):
    def test_reopen_keeps_opened_at_and_records_reopened_at(self):
        obligation = {
            "window": "closed", "status": "satisfied",
            "opened_at": "2026-01-01T00:00:00+00:00",
            "closed_at": "2026-01-01T00:01:00+00:00",
            "require_primary_model": True,
        }
        changed = SCH._reopen_for_primary(
            obligation, now="2026-12-03T10:00:00+00:00")
        self.assertTrue(changed)
        self.assertEqual(obligation["opened_at"],
                         "2026-01-01T00:00:00+00:00",
                         "重开不得改写原始打开时间")
        self.assertEqual(obligation["reopened_at"],
                         "2026-12-03T10:00:00+00:00")
        self.assertEqual(obligation["window"], "open")
        self.assertEqual(obligation["status"], "due")


class CognitionAuditGapTests(unittest.TestCase):
    def test_calls_without_audit_are_reported(self):
        state = {
            "task_id": "v921-task",
            "cognition_calls": [
                {"call_id": "SCok", "status": "completed",
                 "audit_written": True},
                {"call_id": "SCgap", "status": "completed",
                 "audit_written": False},
            ],
        }
        summary = SCH.audit_summary(state)
        self.assertEqual(summary["calls_without_audit"], 1)
        self.assertEqual(summary["audit_gap_call_ids"], ["SCgap"])


if __name__ == "__main__":
    unittest.main()
