#!/usr/bin/env python3
"""v9.25 批量证据登记：一条命令登记多条证据，仍然只有一次保存。

锁定的事实：

1. `evidence --batch` 把 N 条证据登记合并成一次加载、一次保存（save_seq 只 +1）。
2. 任一条非法或与历史摘要冲突时整批不写入：磁盘状态不变，没有半批证据。
3. 批次不能与 --add/--drop/--list/--next-id/--id/--file/--text/--capture-cmd 混用。
4. 批次内 auto id 连续分配，输出下一条可用 id（省掉单独的 --next-id 往返）。

这是模型往返优化：每次独立 `evidence --add` 都是一次 agent↔模型往返，
批量登记不改变任何证据语义（摘要、幂等、归档规则都沿用单条路径）。
"""
from __future__ import annotations

import json
import os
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
"""


class BatchEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.state_path = os.path.join(self.dir, "state.json")
        G.start_state(self.state_path, goal="批量证据", contract=CONTRACT,
                      risk="low", task_id="batch", workspace=self.dir,
                      task_kind="mechanical")
        self.first = os.path.join(self.dir, "first.txt")
        with open(self.first, "w", encoding="utf-8") as fh:
            fh.write("第一条证据\n")
        self.second = os.path.join(self.dir, "second.txt")
        with open(self.second, "w", encoding="utf-8") as fh:
            fh.write("第二条证据\n")

    def write_batch(self, items) -> str:
        path = os.path.join(self.dir, "batch.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False)
        return path

    def run_batch(self, batch_path: str):
        return F.run_cli("copilot_dispatch.py", "evidence",
                         "--state", self.state_path,
                         "--batch", batch_path, "--cognition", "off")

    def test_multi_entry_registers_with_single_save(self):
        seq_before = G.load_state(self.state_path)["save_seq"]
        batch = self.write_batch([
            {"file": self.first, "note": "文件证据"},
            {"text": "内联证据", "note": "文本证据"},
            {"id": "E5", "file": self.second, "kind": "file"},
        ])
        proc = self.run_batch(batch)
        self.assertIn(proc.returncode, (0, 10), proc.stderr)
        state = G.load_state(self.state_path)
        ids = [entry["id"] for entry in state["evidence"]]
        self.assertEqual(ids, ["E1", "E2", "E5"])
        # 证据登记本身只用一次保存；调度步可能另外落一次义务状态。
        self.assertLessEqual(state["save_seq"], seq_before + 2)
        self.assertIn("批次登记完成：3 条（一次保存）", proc.stdout)
        self.assertIn("下一条证据 id：E3", proc.stdout)

    def test_batch_helper_saves_state_exactly_once(self):
        import copilot_dispatch as CD
        batch = self.write_batch([{"text": "a"}, {"text": "b"}, {"text": "c"}])
        saved = []
        real = G.save_state
        G.save_state = lambda *a, **k: (saved.append(a), real(*a, **k))[1]
        try:
            entries = CD._batch_evidence(G.load_state(self.state_path),
                                         self.state_path, batch)
        finally:
            G.save_state = real
        self.assertEqual(len(entries), 3)
        self.assertEqual(len(saved), 1)

    def test_invalid_entry_aborts_whole_batch(self):
        seq_before = G.load_state(self.state_path)["save_seq"]
        batch = self.write_batch([
            {"text": "合法的一条"},
            {"file": self.first, "text": "两种来源"},
        ])
        proc = self.run_batch(batch)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("必须且只能提供", proc.stderr)
        state = G.load_state(self.state_path)
        self.assertEqual(state["evidence"], [])
        self.assertEqual(state["save_seq"], seq_before)

    def test_digest_conflict_aborts_without_partial_write(self):
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E1", text="原始内容")
        G.save_state(self.state_path, state)
        seq_before = G.load_state(self.state_path)["save_seq"]
        batch = self.write_batch([
            {"text": "新增的第二条"},
            {"id": "E1", "text": "冲突内容"},
        ])
        proc = self.run_batch(batch)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("摘要不同", proc.stderr)
        state = G.load_state(self.state_path)
        self.assertEqual([entry["id"] for entry in state["evidence"]], ["E1"])
        self.assertEqual(state["save_seq"], seq_before)

    def test_batch_rejects_mixed_flags(self):
        batch = self.write_batch([{"text": "一条"}])
        proc = F.run_cli("copilot_dispatch.py", "evidence",
                         "--state", self.state_path, "--batch", batch,
                         "--add", "--cognition", "off")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--batch 不能与 --add", proc.stderr)

    def test_batch_accepts_items_wrapper_and_auto_ids(self):
        batch = self.write_batch({"items": [{"text": "a"}, {"text": "b"}]})
        proc = self.run_batch(batch)
        self.assertIn(proc.returncode, (0, 10), proc.stderr)
        state = G.load_state(self.state_path)
        self.assertEqual([entry["id"] for entry in state["evidence"]],
                         ["E1", "E2"])


if __name__ == "__main__":
    unittest.main()
