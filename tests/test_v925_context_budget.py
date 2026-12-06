#!/usr/bin/env python3
"""v9.25 注入面预算：锁住自动注入与状态视图的上下文上限。

上下文效率不是“看起来短”，而是可核对的字符上限：

1. SessionStart 恢复快照 ≤ 1600 字符（`SESSION_START_LIMIT`）。
2. UserPromptSubmit 回合提示 ≤ 1800 字符（`USER_PROMPT_LIMIT`）。
3. `status` 纯文本 ≤ 3500 字符，且同一条采纳提醒只出现一次。
4. 子 Agent 交接包 ≤ 4096 字符（pack 只放定位信息，不复制任务正文）。

超过上限应改动注入内容的取舍，而不是悄悄放宽这里的断言。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import governance as G  # noqa: E402
import v6_support as F  # noqa: E402

CONTRACT = """## 完成条件
- C1 条件一
- C2 条件二
"""

SESSION = "sess_context_budget"


class ContextBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.task_dir = os.path.join(self.dir, ".copilot-tasks", "budget")
        os.makedirs(self.task_dir)
        self.state_path = os.path.join(self.task_dir, "state.json")
        extra = {"ZCODE_SESSION_ID": SESSION, "ZCODE_PROJECT_DIR": self.dir}
        self.env = {**os.environ, **extra}
        self.saved = {key: os.environ.get(key) for key in extra}
        os.environ.update(extra)
        self.addCleanup(self._restore_env)
        G.start_state(self.state_path, goal="上下文预算任务（只用于上限回归）",
                      contract=CONTRACT, risk="medium", task_id="budget",
                      workspace=self.dir, task_kind="standard")
        G.touch_session(self.state_path, session=SESSION)

    def _restore_env(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def guard(self, mode: str, prompt: str = "") -> str:
        payload = {"cwd": self.dir, "session_id": SESSION,
                   "source": "resume", "prompt": prompt}
        proc = subprocess.run(
            [sys.executable, "-B",
             os.path.join(os.path.dirname(HERE), "scripts", "copilot_stop_guard.py"),
             mode],
            input=json.dumps(payload), capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.strip()
        if not out:
            return ""
        return json.loads(out)["hookSpecificOutput"]["additionalContext"]

    def test_session_start_snapshot_is_bounded(self):
        text = self.guard("session-start")
        self.assertIn("上下文恢复快照", text)
        self.assertLessEqual(len(text), 1600)

    def test_user_prompt_hint_is_bounded(self):
        text = self.guard("user-prompt", "继续推进这个任务")
        self.assertTrue(text)
        self.assertLessEqual(len(text), 1800)

    def test_status_is_bounded_and_acceptance_hint_appears_once(self):
        state = G.load_state(self.state_path)
        call = {
            "call_id": "SCbudget", "mode": "CONSULT", "status": "completed",
            "stage": "understanding", "question": "测试",
            "contract_sha256": state.get("contract_sha256") or "",
            "materials_sha256": "m" * 64, "summary": "建议", "findings": [],
            "completed_at": G.now_iso(),
        }
        G.record_cognition_call(self.state_path, call, mode="CONSULT",
                                materials_sha256="m" * 64)
        proc = F.run_cli("copilot_dispatch.py", "status",
                         "--state", self.state_path,
                         env={"ZCODE_SESSION_ID": SESSION})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLessEqual(len(proc.stdout), 3500)
        self.assertEqual(proc.stdout.count("认知采纳待回填"), 1)

    def test_subagent_pack_is_bounded(self):
        out = os.path.join(self.dir, "pack.md")
        proc = subprocess.run(
            [sys.executable, "-B",
             os.path.join(os.path.dirname(HERE), "scripts", "context_engine.py"),
             "pack", "--state", self.state_path, "--target", "subagent",
             "--out", out],
            capture_output=True, text=True, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(out, encoding="utf-8") as fh:
            self.assertLessEqual(len(fh.read()), 4096)


if __name__ == "__main__":
    unittest.main()
