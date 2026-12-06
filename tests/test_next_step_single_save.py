#!/usr/bin/env python3
"""续跑收尾的单次落盘：调度变化与 next_step 合并成一次写入。

v9.24 之后每条生命周期命令在 `_print_continuation` 里最多写三次 state
（调度变化、next_step、执行后的认知记录）。这里验证 `defer_save` 合并口径：
没有真的执行认知时只写一次；真的执行了认知时仍重读磁盘，不用过期快照覆盖
审计轨迹。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import v6_support as F  # noqa: E402

G = F.G
import copilot_dispatch as CD  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"

CONT = {"phase": "RUNNING", "action": "execute", "required": True,
        "reason": "仍有可执行工作项", "next_command": "drive", "executable": ["A1"]}


class NextStepSingleSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        G.start_state(self.state_path, goal="交付可复核结果", contract=CONTRACT,
                      task_id="next-step", workspace=self.dir)

    def read_bytes(self) -> bytes:
        with open(self.state_path, "rb") as fh:
            return fh.read()

    def test_update_next_step_is_memory_only(self):
        state = G.load_state(self.state_path)
        before = self.read_bytes()
        self.assertTrue(G.update_next_step(state, self.state_path, CONT))
        self.assertEqual(state["next_step"]["action"], "execute")
        self.assertEqual(self.read_bytes(), before)
        # 内容未变：不报告变化，调用方不必写盘。
        self.assertFalse(G.update_next_step(state, self.state_path, CONT))

    def test_persist_next_step_unchanged_keeps_save_seq(self):
        G.persist_next_step(self.state_path, CONT)
        seq = G.load_state(self.state_path)["save_seq"]
        again = G.persist_next_step(self.state_path, CONT)
        self.assertEqual(again.get("action"), "execute")
        self.assertEqual(G.load_state(self.state_path)["save_seq"], seq)

    def test_print_continuation_merges_into_single_save(self):
        state = G.load_state(self.state_path)
        saves: list[str] = []
        real_save = G.save_state

        def counting(path, payload, expect=None):
            saves.append(path)
            return real_save(path, payload, expect)

        step = {"state": state, "schedule_changed": True, "executed": ""}
        out = io.StringIO()
        with mock.patch.object(CD, "_cognition_schedule_step", return_value=step), \
                mock.patch.object(CD.G, "save_state", side_effect=counting), \
                contextlib.redirect_stdout(out):
            code = CD._print_continuation(
                self.state_path, argparse.Namespace(command="record"))
        self.assertEqual(code, CD.EXIT_CONTINUE)
        self.assertEqual(len(saves), 1)
        fresh = G.load_state(self.state_path)
        self.assertEqual(fresh["next_step"]["action"],
                         G.continuation(fresh)["action"])
        # 调度事实与 next_step 在同一次写入里落到磁盘。
        self.assertEqual(fresh["next_step"]["required"], True)

    def test_print_continuation_reloads_after_cognition_execution(self):
        state = G.load_state(self.state_path)
        stale = json.loads(json.dumps(state))
        fresh = json.loads(json.dumps(state))
        fresh.setdefault("cognition_calls", []).append(
            {"call_id": "CALL-1", "mode": "CONSULT", "status": "ok"})
        G.save_state(self.state_path, fresh)
        step = {"state": stale, "schedule_changed": True, "executed": "OB-1"}
        with mock.patch.object(CD, "_cognition_schedule_step", return_value=step), \
                contextlib.redirect_stdout(io.StringIO()):
            CD._print_continuation(self.state_path,
                                   argparse.Namespace(command="record"))
        after = G.load_state(self.state_path)
        calls = [item for item in after.get("cognition_calls") or []
                 if isinstance(item, dict)]
        self.assertTrue(any(item.get("call_id") == "CALL-1" for item in calls))
        self.assertEqual(after["next_step"]["action"],
                         G.continuation(after)["action"])


if __name__ == "__main__":
    unittest.main()
