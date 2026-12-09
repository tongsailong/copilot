#!/usr/bin/env python3
"""v9.30.0 SO1/SO2：生命周期归属（Dot 主导）与“不适用窗口”判定回归。

覆盖两个缺口：

1. Dot 主导的任务（`lifecycle_owner=dot`）不再自动物化 SOL PLAN/CONSULT
   义务；用户明确要求的评审优化强制主模型义务仍必须物化。
2. 收口时普通 A/B/C/E 窗口按“不适用”结算（`skipped` / `not-applicable`，
   不计漏调），已关闭的历史义务不被改写；真正的漏调（auto 策略、强制主模型
   义务）仍按事实识别。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

import v6_support as F

G = F.G
import cognition_schedule as SCH  # noqa: E402  v6_support 已把 scripts/ 加入 sys.path
import copilot_dispatch as CD  # noqa: E402

CONTRACT = """## 完成条件
- 产出可复核的结果文件
"""


def _state(owner: str = "dot", obligations: list[dict] | None = None,
           **extra) -> dict:
    state = {
        "task_id": "t-lifecycle-owner", "goal": "g", "risk": "medium",
        "task_kind": "standard", "contract_sha256": "c",
        "lifecycle_owner": owner,
        "contract": {"criteria": []}, "actions": [], "evidence": [],
        "cognition_calls": [],
        "cognition_schedule": {"schema": SCH.SCHEDULE_SCHEMA, "next_id": 9,
                               "obligations": list(obligations or [])},
    }
    state.update(extra)
    return state


def _obligation(**fields) -> dict:
    row = {"obligation_id": "SO1", "family": "B", "event": "plan-needed",
           "mode": "PLAN", "instance": "i1", "status": "due",
           "window": "open", "level": "recommended",
           "opened_at": "2026-12-09T00:00:00Z", "cycle": 1}
    row.update(fields)
    return row


CONSULT_ADVICE = {"action": "consult", "family": "A", "event": "startup",
                  "instance": "start", "mode": "CONSULT",
                  "stage": "understanding", "level": "recommended",
                  "question": "目标是否理解正确", "reason": "启动窗口"}
PLAN_ADVICE = {"action": "plan", "family": "B", "event": "plan-needed",
               "instance": "plan-1", "mode": "PLAN", "stage": "planning",
               "level": "recommended", "question": "方案是否成立",
               "reason": "方案类任务"}


class DotLedMaterializationTests(unittest.TestCase):
    def test_dot_led_does_not_materialize_sol_windows(self):
        state = _state(owner="dot")
        changes = SCH.sync(SCH.ensure_schedule(state), state,
                           CONSULT_ADVICE, now="2026-12-09T01:00:00Z")
        self.assertEqual(SCH.obligations(state), [])
        self.assertFalse(any("新增调度义务" in item for item in changes), changes)

    def test_zcode_led_still_materializes_the_same_window(self):
        # 对照：同一建议在非 Dot 主导任务里照常物化，行为与 v9.29 一致。
        state = _state(owner="zcode")
        SCH.sync(SCH.ensure_schedule(state), state, CONSULT_ADVICE,
                 now="2026-12-09T01:00:00Z")
        rows = SCH.obligations(state)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["family"], "A")

    def test_dot_led_still_materializes_review_optimization_obligation(self):
        # 评审优化是用户明确要求：强制主模型义务不受生命周期归属影响。
        state = _state(owner="dot")
        advice = dict(CONSULT_ADVICE)
        advice.update({"event": "review-optimization",
                       "require_primary_model": True,
                       "required_model": "gpt-6.2-sol"})
        SCH.sync(SCH.ensure_schedule(state), state, advice,
                 now="2026-12-09T01:00:00Z")
        rows = SCH.obligations(state)
        self.assertEqual(len(rows), 1)
        self.assertTrue(SCH.obligation_requires_primary(rows[0]))

    def test_dot_led_plan_window_is_not_materialized(self):
        state = _state(owner="dot")
        SCH.sync(SCH.ensure_schedule(state), state, PLAN_ADVICE,
                 now="2026-12-09T01:00:00Z")
        self.assertEqual(SCH.obligations(state), [])


class DotLedClosureTests(unittest.TestCase):
    def test_dot_led_closes_open_windows_as_not_applicable(self):
        state = _state(owner="dot", obligations=[_obligation()])
        changes = SCH.sync(SCH.ensure_schedule(state), state,
                           {"action": "none"}, now="2026-12-09T02:00:00Z",
                           closed=True)
        row = SCH.obligations(state)[0]
        self.assertEqual(row["status"], "skipped")
        self.assertEqual(row["skip_by"], "not-applicable")
        self.assertEqual(row["disposition"], "skipped")
        self.assertFalse(SCH.is_missed(row))
        summary = SCH.summary(state)
        self.assertEqual(summary["missed"], 0)
        self.assertEqual(summary["dispositions"]["skipped"], 1)
        self.assertTrue(any("不适用（Dot 主导）" in item for item in changes),
                        changes)

    def test_zcode_led_closure_keeps_not_executed_semantics(self):
        # 对照：同一窗口在 zcode 主导任务里仍按“未执行”结算（不计漏调只因
        # 默认 advise；处置类型必须仍是 not-executed）。
        state = _state(owner="zcode", obligations=[_obligation()])
        SCH.sync(SCH.ensure_schedule(state), state, {"action": "none"},
                 now="2026-12-09T02:00:00Z", closed=True)
        row = SCH.obligations(state)[0]
        self.assertEqual(row["disposition"], "not-executed")
        self.assertFalse(SCH.is_missed(row))

    def test_dot_led_does_not_rewrite_closed_history(self):
        # 已关闭且已记漏调的历史义务：Dot 主导的收口不得改写。
        closed = _obligation(status="due", window="closed",
                             closed_reason="task-closed",
                             disposition="not-executed", missed=True,
                             disposition_reason="历史事实",
                             disposition_at="2026-12-08T00:00:00Z")
        state = _state(owner="dot", obligations=[closed])
        SCH.sync(SCH.ensure_schedule(state), state, {"action": "none"},
                 now="2026-12-09T02:00:00Z", closed=True)
        row = SCH.obligations(state)[0]
        self.assertEqual(row["disposition"], "not-executed")
        self.assertTrue(row["missed"])
        self.assertEqual(row["disposition_reason"], "历史事实")
        self.assertEqual(SCH.summary(state)["missed"], 1)

    def test_dot_led_primary_obligation_still_missed_at_close(self):
        primary = _obligation(family="A", event="review-optimization",
                              mode="CONSULT", require_primary_model=True,
                              required_model="gpt-6.2-sol")
        state = _state(owner="dot", obligations=[primary])
        SCH.sync(SCH.ensure_schedule(state), state, {"action": "none"},
                 now="2026-12-09T02:00:00Z", closed=True)
        row = SCH.obligations(state)[0]
        self.assertEqual(row["disposition"], "not-executed")
        self.assertTrue(SCH.is_missed(row))
        self.assertIn("强制主模型义务未执行", row["disposition_basis"])

    def test_dot_led_auto_window_keeps_real_miss(self):
        # F2：窗口打开时策略为 auto（当时确实被要求自动执行），之后任务改为
        # Dot 主导，也不能把已经成立的真实漏调改判成“不适用”。
        auto = _obligation(
            policy_at_open={"value": "auto", "auto_execution": True,
                            "at": "2026-12-09T00:00:00Z"})
        state = _state(owner="dot", obligations=[auto])
        SCH.sync(SCH.ensure_schedule(state), state, {"action": "none"},
                 now="2026-12-09T02:00:00Z", closed=True)
        row = SCH.obligations(state)[0]
        self.assertEqual(row["disposition"], "not-executed")
        self.assertTrue(row["missed"])
        self.assertIn("策略为 auto", row["disposition_basis"])
        self.assertNotEqual(row.get("skip_by"), "not-applicable")


class LifecycleOwnerStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        G.start_state(
            self.state_path, goal="交付可复核结果", contract=CONTRACT,
            risk="medium", task_id="lifecycle-owner", workspace=self.dir,
            task_kind="standard")

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CD.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_start_state_rejects_unknown_owner(self):
        path = os.path.join(self.dir, "other.json")
        with self.assertRaises(G.GovernanceError):
            G.start_state(path, goal="g", task_id="t-other",
                          workspace=self.dir, lifecycle_owner="reviewer")

    def test_set_owner_requires_reason(self):
        with self.assertRaises(G.GovernanceError):
            G.set_lifecycle_owner(self.state_path, owner="dot", reason="")

    def test_set_owner_records_history(self):
        G.set_lifecycle_owner(self.state_path, owner="dot",
                              reason="Dot 负责任务判断与收口",
                              by="zcode")
        state = self.state()
        self.assertEqual(state["lifecycle_owner"], "dot")
        history = [item for item in state.get("history") or []
                   if item.get("event") == "lifecycle_owner_set"]
        self.assertEqual(len(history), 1)
        detail = history[0]["detail"]
        self.assertEqual(detail["previous"], "zcode")
        self.assertEqual(detail["value"], "dot")
        self.assertIn("Dot", detail["reason"])

    def test_set_owner_rejected_after_close(self):
        state = self.state()
        state["closure"] = {"closed": True}
        G.save_state(self.state_path, state)
        with self.assertRaises(G.GovernanceError):
            G.set_lifecycle_owner(self.state_path, owner="dot",
                                  reason="已收口任务不再变更归属")

    def _state_bytes(self) -> bytes:
        with open(self.state_path, "rb") as fh:
            return fh.read()

    def test_cli_start_records_owner_and_skips_window(self):
        path = os.path.join(self.dir, "owner.json")
        contract = os.path.join(self.dir, "contract.md")
        with open(contract, "w", encoding="utf-8") as fh:
            fh.write(CONTRACT)
        code, out, err = self.run_cli([
            "start", "--state", path, "--goal", "交付可复核结果",
            "--contract-file", contract, "--task-id", "cli-owner",
            "--lifecycle-owner", "dot", "--workspace", self.dir])
        self.assertEqual(code, 0, err)
        state = G.load_state(path)
        self.assertEqual(state["lifecycle_owner"], "dot")
        # Dot 主导：启动 CONSULT 窗口在架构上不适用，不再物化“幽灵义务”。
        self.assertEqual(SCH.obligations(state), [])
        self.assertIn("认知等级", out)

    def test_cli_view_is_read_only(self):
        before = self._state_bytes()
        code, out, _err = self.run_cli(
            ["lifecycle-owner", "--state", self.state_path, "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["lifecycle_owner"], "zcode（缺省）")
        self.assertEqual(self._state_bytes(), before)

    def test_cli_set_owner_and_closes_open_window_as_not_applicable(self):
        state = self.state()
        schedule = SCH.ensure_schedule(state)
        schedule["obligations"].append(_obligation())
        G.save_state(self.state_path, state)
        code, out, _err = self.run_cli(
            ["lifecycle-owner", "--state", self.state_path, "--owner", "dot",
             "--reason", "Dot 负责任务判断与收口"])
        self.assertEqual(code, 0)
        self.assertIn("生命周期归属已更新：dot", out)
        state = self.state()
        self.assertEqual(state["lifecycle_owner"], "dot")
        # 设置归属本身不改写既有窗口事实；它们保持打开，收口时按“不适用”
        # 结算（`skipped` / `not-applicable`），不计漏调。
        row = SCH.obligations(state)[0]
        self.assertEqual(row["window"], "open")
        self.assertFalse(SCH.is_missed(row))


if __name__ == "__main__":
    unittest.main()
