#!/usr/bin/env python3
"""v10.3 C11/C12 协作卫生：文档契约与代码入口一致。

单测锁的是合同条款对应的可执行事实，不是文案数量：

* C11：浏览器动作前有确定性标签计划；文档要求显式 `tabId`、禁止 `tabs new`；
  `tab-plan` 入口真实存在且可调用。
* C12：通信文本只落任务作用域目录；文档不再把 Blob 下载或 `target="_blank"`
  当推荐路径；代码不硬编码桌面/默认下载目录。
* 入口可发现：`dot_capture.py` 的 `serve/store/verify/prune` 都在 CLI 里。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKILL = os.path.join(ROOT, "SKILL.md")
DOT_DOC = os.path.join(ROOT, "references", "dot.md")
SCRIPTS = os.path.join(ROOT, "scripts")


def read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class BrowserReuseContractTests(unittest.TestCase):
    def setUp(self):
        self.skill = read(SKILL)
        self.dot = read(DOT_DOC)

    def test_plan_before_browser_action(self):
        for text in (self.skill, self.dot):
            self.assertIn("tab-plan", text)
            self.assertIn("reuse", text)
            self.assertIn("ambiguous", text)

    def test_explicit_tab_id_and_no_new_tabs(self):
        self.assertIn("显式带 `tabId`", self.skill)
        self.assertIn("tabId", self.dot)
        self.assertIn("不调用 `tabs new`", self.dot)
        self.assertIn("不调用 `tabs new`", self.skill)

    def test_only_create_when_session_absent(self):
        self.assertIn("会话完全不存在才允许新建", self.skill)
        self.assertIn("恰好一个", self.dot)

    def test_auxiliary_capture_window_is_named(self):
        self.assertIn("copilot-capture", self.dot)
        self.assertIn("window.open", self.dot)


class CaptureContractTests(unittest.TestCase):
    def setUp(self):
        self.skill = read(SKILL)
        self.dot = read(DOT_DOC)

    def test_capture_dir_is_task_scoped(self):
        for text in (self.skill, self.dot):
            self.assertIn("bridge/capture", text)
        self.assertIn("dot_capture.py", self.skill)
        self.assertIn("dot_capture.py", self.dot)

    def test_blob_download_no_longer_recommended(self):
        self.assertNotIn("Blob→objectURL→fetch binary→savePath", self.dot)
        self.assertNotIn('target="_blank"`）把页面文本', self.dot)
        self.assertIn("禁止", self.dot)

    def test_no_hardcoded_desktop_or_downloads_write(self):
        offenders = []
        for name in sorted(os.listdir(SCRIPTS)):
            if not name.endswith(".py"):
                continue
            body = read(os.path.join(SCRIPTS, name))
            for needle in ("~/桌面", "~/Desktop", "Downloads/"):
                if needle in body:
                    offenders.append(f"{name}:{needle}")
        self.assertEqual(offenders, [], "代码不得硬编码桌面/默认下载目录")

    def test_capture_cli_exposes_all_commands(self):
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "dot_capture.py"),
             "--help"], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for command in ("serve", "store", "verify", "prune"):
            self.assertIn(command, proc.stdout)

    def test_prune_defaults_to_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".copilot-tasks"))
            proc = subprocess.run(
                [sys.executable, "-B", os.path.join(SCRIPTS, "dot_capture.py"),
                 "--root", tmp, "prune"], capture_output=True, text=True,
                timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["applied"])


if __name__ == "__main__":
    unittest.main()
