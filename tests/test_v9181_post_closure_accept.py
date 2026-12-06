#!/usr/bin/env python3
"""v9.18.1 收口后采纳提示回归。

不变量：
1. 采纳提示只在**当前状态可执行**时给出命令：任务已 CLOSED 时必须带
   `--historical`（历史回填通道），未收口时用普通登记。v9.18.0 在收口之后
   提示普通命令，照抄必然 EXIT=2。
2. 采纳仍是 advisory：登记（含历史回填）不改变 verdict、G1–G3、条件与最终
   验证摘要，也不成为收口前置。
3. 收口被拒绝（强制义务缺口等）时不打印收口后的采纳提示，避免把“没发生
   的收口”说成已收口。
4. `closure --close` 与 `drive` 的 PASS 路径行为一致。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import v6_support as F

G = F.G
import cognition_call as CC  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"
REVIEW_OPT_INTENT = "请评审并优化当前工具函数最明显的问题"
PLAN = {"summary": "实现并验证", "actions": [
    {"id": "A1", "title": "实现", "goal": "产出结果",
     "expected_evidence": "结果文件"},
]}


def read_json(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str, payload) -> str:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


def think_result(*, stage: str = "", requested: str = "",
                 actual: str = "", fallback: bool = False) -> dict:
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


class AcceptHintBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    def start(self, *, intent: str = "", task_kind: str = "mechanical") -> dict:
        return G.start_state(
            self.state_path, goal="目标", contract=CONTRACT, risk="low",
            task_id="v9181-task", workspace=self.dir, task_kind=task_kind,
            intent=intent, test_policy={"required": False})

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def ready_open_task(self) -> None:
        """条件已核销、无强制义务的普通任务（收口只差一次调用）。"""
        self.start()
        state = self.state()
        G.register_evidence(state, "E1", kind="text", text="结果")
        G.save_state(self.state_path, state)
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E1"])

    def record_closure_call(self, *, digest: str = "") -> str:
        """记一条 completed 的收口调用（digest 缺省自动取当前最终验证摘要）。"""
        G.record_cognition_call(
            self.state_path, think_result(stage="closure"), mode="CONSULT",
            materials_sha256="e" * 64)
        state = self.state()
        call = state["cognition_calls"][-1]
        if digest:
            call["final_verification_digest"] = digest
            G.save_state(self.state_path, state)
        return str(call["call_id"])


class HintTextTests(AcceptHintBase):
    def test_open_task_command_has_no_historical(self):
        self.start()
        command = G.cognition_accept_command(self.state(), "SCtest")
        self.assertIn("--call-id SCtest", command)
        self.assertNotIn("--historical", command)

    def test_closed_task_command_requires_historical(self):
        self.ready_open_task()
        G.close_task(self.state_path)
        state = self.state()
        self.assertTrue(state["closure"]["closed"])
        command = G.cognition_accept_command(state, "SCtest")
        self.assertIn("--historical", command)

    def test_status_hint_only_on_open_task(self):
        # 未收口任务：status 提示普通登记命令（该状态确实可执行）。
        self.ready_open_task()
        self.record_closure_call()
        open_proc = F.run_cli("copilot_dispatch.py", "status",
                              "--state", self.state_path)
        self.assertEqual(open_proc.returncode, 0, open_proc.stderr)
        self.assertIn("认知采纳待回填", open_proc.stdout)
        self.assertNotIn("--historical", open_proc.stdout)

        # 收口后：status 不再提示任何采纳命令——若提示就必须带 --historical，
        # 否则就是一条必然失败的死命令（v9.18.0 的 closure 输出即为反例）。
        G.close_task(self.state_path)
        closed_proc = F.run_cli("copilot_dispatch.py", "status",
                                "--state", self.state_path)
        self.assertEqual(closed_proc.returncode, 0, closed_proc.stderr)
        self.assertIn("CLOSED", closed_proc.stdout)
        for line in closed_proc.stdout.splitlines():
            if "cognition-accept" in line:
                self.assertIn("--historical", line)


class ClosureCommandHintTests(AcceptHintBase):
    def test_close_prints_executable_hint_and_command_works(self):
        self.ready_open_task()
        call_id = self.record_closure_call()
        proc = F.run_cli("copilot_dispatch.py", "closure", "--state",
                         self.state_path, "--close", "--cognition", "off")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("任务已收口", proc.stdout)
        # 提示必须带 --historical：此刻任务已 CLOSED，普通登记会被拒绝。
        self.assertIn(call_id, proc.stdout)
        self.assertIn("--historical", proc.stdout)
        self.assertTrue(self.state()["closure"]["closed"])

        # 普通登记在 CLOSED 上确实失败（证明提示若不带 --historical 就是死命令）。
        plain = F.run_cli("copilot_dispatch.py", "cognition-accept", "--state",
                          self.state_path, "--call-id", call_id,
                          "--status", "accepted", "--rationale", "采纳")
        self.assertEqual(plain.returncode, 2)
        self.assertIn("已收口", plain.stderr + plain.stdout)

        backfill = F.run_cli("copilot_dispatch.py", "cognition-accept", "--state",
                             self.state_path, "--call-id", call_id,
                             "--status", "modified", "--rationale", "部分采纳",
                             "--delta", "只采纳与现场一致的部分",
                             "--historical")
        self.assertEqual(backfill.returncode, 0, backfill.stdout + backfill.stderr)
        acceptance = [c for c in self.state()["cognition_calls"]
                      if c["call_id"] == call_id][0]["acceptance"]
        self.assertEqual(acceptance["status"], "modified")
        self.assertEqual(acceptance.get("origin"), "historical-backfill")

    def test_historical_accept_does_not_change_verdict_or_digest(self):
        self.ready_open_task()
        call_id = self.record_closure_call()
        self.assertEqual(F.run_cli("copilot_dispatch.py", "closure", "--state",
                                   self.state_path, "--close", "--cognition", "off"
                                   ).returncode, 0)
        before = self.state()
        digest_before = G.closure_verification_digest(before)
        verdict_before = before["closure"]["verdict"]
        gate_before = (before["closure"].get("gate") or {}).get("passed")

        proc = F.run_cli("copilot_dispatch.py", "cognition-accept", "--state",
                         self.state_path, "--call-id", call_id,
                         "--status", "accepted", "--rationale", "采纳",
                         "--historical")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        after = self.state()
        self.assertEqual(after["closure"]["verdict"], verdict_before)
        self.assertEqual((after["closure"].get("gate") or {}).get("passed"),
                         gate_before)
        self.assertEqual(G.closure_verification_digest(after), digest_before)
        self.assertTrue(after["closure"]["closed"])

    def test_refused_closure_prints_no_post_close_hint(self):
        # 强制主模型义务未兑现：收口被拒绝，不能打印“已收口后”的提示。
        self.start(intent=REVIEW_OPT_INTENT)
        state = self.state()
        G.register_evidence(state, "E1", kind="text", text="结果")
        G.save_state(self.state_path, state)
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E1"])
        self.record_closure_call()
        proc = F.run_cli("copilot_dispatch.py", "closure", "--state",
                         self.state_path, "--close", "--cognition", "off")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("不能收口", proc.stdout + proc.stderr)
        self.assertNotIn("--historical", proc.stdout)
        self.assertFalse(self.state()["closure"]["closed"])


class DriveHintTests(AcceptHintBase):
    def test_drive_pass_prints_historical_hint(self):
        self.start()
        plan = write_json(os.path.join(self.dir, "plan.json"), PLAN)
        self.assertEqual(F.run_cli("copilot_dispatch.py", "plan", "--state",
                                   self.state_path, "--plan", plan).returncode, 10)
        # 领取工作项 → 登记证据 → 回填 → 核销条件。
        self.assertEqual(F.run_cli("copilot_auto.py", "drive", "--state",
                                   self.state_path).returncode, 10)
        evidence = os.path.join(self.dir, "result.txt")
        with open(evidence, "w", encoding="utf-8") as fh:
            fh.write("done\n")
        F.run_cli("copilot_dispatch.py", "evidence", "--state", self.state_path,
                  "--add", "--id", "E1", "--file", evidence)
        F.run_cli("copilot_dispatch.py", "record", "--state", self.state_path,
                  "--id", "A1", "--status", "done", "--result", "完成",
                  "--evidence", "E1")
        F.run_cli("copilot_dispatch.py", "criterion", "--state", self.state_path,
                  "--id", "C1", "--status", "met", "--evidence", "E1")
        call_id = self.record_closure_call()

        proc = F.run_cli("copilot_auto.py", "drive", "--state", self.state_path)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("G1–G3 通过", proc.stdout)
        self.assertIn(call_id, proc.stdout)
        self.assertIn("--historical", proc.stdout)
        self.assertTrue(self.state()["closure"]["closed"])


if __name__ == "__main__":
    unittest.main()
