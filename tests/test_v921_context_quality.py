#!/usr/bin/env python3
"""v9.21 长期运行：召回质量与沉淀质量（只读、确定性）。

锁定：

1. 历史线索带可信度（verified / unverified / stale）与原因，过期状态、
   基线漂移、核验时间过久都显式提示；
2. 项目记忆里引用的仓库路径已不存在时标为“可能过期”，不当作当前事实；
3. 历史线索永远不覆盖现场，`precedence` 与冲突提示都进入结果；
4. 召回缓存保存命中的可信度字段，缓存命中不丢质量信息；
5. 沉淀草稿有确定性质量检查（事实来源、出处、必需补全、去重状态），
   并在没有任何已闭合条件时明确 `durable_ready=false`。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

import v6_support as F  # noqa: F401  把 scripts/ 加入 sys.path

import context_engine as CE
import test_context_engine as T

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")


class FreshnessTests(unittest.TestCase):
    def test_verified_card(self):
        meta = {"last_verified": "2026-11-01", "source_commit": "a" * 40,
                "status": "active"}
        row = CE._freshness_of(meta, "a" * 40, "2026-12-03")
        self.assertEqual(row["state"], "verified")
        self.assertEqual(row["reasons"], [])

    def test_deprecated_status_is_stale(self):
        meta = {"last_verified": "2026-11-01", "source_commit": "a" * 40,
                "status": "superseded"}
        row = CE._freshness_of(meta, "a" * 40, "2026-12-03")
        self.assertEqual(row["state"], "stale")
        self.assertTrue(any("superseded" in reason for reason in row["reasons"]))

    def test_commit_drift_is_stale(self):
        meta = {"last_verified": "2026-11-01", "source_commit": "a" * 40}
        row = CE._freshness_of(meta, "b" * 40, "2026-12-03")
        self.assertEqual(row["state"], "stale")
        self.assertTrue(any("HEAD" in reason for reason in row["reasons"]))

    def test_missing_provenance_is_unverified(self):
        row = CE._freshness_of({}, "a" * 40, "2026-12-03")
        self.assertEqual(row["state"], "unverified")
        self.assertEqual(len(row["reasons"]), 2)

    def test_aged_verification_is_stale(self):
        meta = {"last_verified": "2020-01-01", "source_commit": "a" * 40}
        row = CE._freshness_of(meta, "a" * 40, "2026-12-03")
        self.assertEqual(row["state"], "stale")
        self.assertTrue(any("距今" in reason for reason in row["reasons"]))

    def test_path_conflict_detection_is_conservative(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            with open(os.path.join(tmp, "scripts", "real.py"), "w",
                      encoding="utf-8") as fh:
                fh.write("x = 1\n")
            self.assertEqual(CE._snippet_conflicts(
                tmp, ["见 scripts/real.py 与 scripts/gone.py"]),
                ["引用路径不存在：scripts/gone.py"])
            # 裸文件名歧义太大，不做存在性判断。
            self.assertEqual(CE._snippet_conflicts(tmp, ["见 gone.py 的说明"]), [])


class RecallQualityTests(T.ContextEngineBase):
    def setUp(self):
        super().setUp()
        self.ws = self.make_workspace("demo")
        self.head = T.git(self.ws, "rev-parse", "HEAD")

    def make_card(self, rel: str, text: str) -> str:
        path = os.path.join(self.vault_root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_recall_marks_deprecated_card_as_stale(self):
        self.make_card("15-Engineering-Memory/demo/old.md",
                       T.CARD.format(commit=self.head)
                       .replace("status: active", "status: deprecated"))
        result = self.recall(self.ws, "原子替换", scope=["vault"])
        self.assertEqual(result["status"], "ok")
        hit = result["hits"][0]
        self.assertEqual(hit["freshness"]["state"], "stale")
        self.assertGreaterEqual(result["quality"]["stale"], 1)
        self.assertIn("过期线索", " ".join(result["notes"]))
        self.assertIn("以现场为准", result["quality"]["precedence"])

    def test_recall_marks_drifted_commit_as_stale(self):
        self.make_card("15-Engineering-Memory/demo/deploy.md",
                       T.CARD.format(commit="b" * 40))
        result = self.recall(self.ws, "原子替换", scope=["vault"])
        self.assertEqual(result["hits"][0]["freshness"]["state"], "stale")
        self.assertTrue(any("HEAD" in reason
                            for reason in result["hits"][0]["freshness"]["reasons"]))

    def test_recall_marks_unverified_card(self):
        self.make_card("15-Engineering-Memory/demo/raw.md",
                       "# 原始笔记\n\n原子替换 尚未核验\n")
        result = self.recall(self.ws, "原子替换", scope=["vault"])
        self.assertEqual(result["hits"][0]["freshness"]["state"], "unverified")
        self.assertGreaterEqual(result["quality"]["unverified"], 1)

    def test_memory_path_conflict_is_reported(self):
        self.make_memory(
            self.ws,
            index="# Memory Index\n\n- 部署脚本 scripts/gone.py 使用原子替换\n")
        real = os.path.join(self.ws, "scripts")
        os.makedirs(real)
        with open(os.path.join(real, "real.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1\n")
        result = self.recall(self.ws, "原子替换", scope=["memory"])
        self.assertEqual(result["status"], "ok")
        hit = result["hits"][0]
        self.assertEqual(hit["conflicts"], ["引用路径不存在：scripts/gone.py"])
        self.assertGreaterEqual(result["quality"]["conflicting"], 1)
        self.assertIn("不覆盖当前现场", " ".join(result["notes"]))

    def test_cached_payload_keeps_quality_fields(self):
        self.make_card("15-Engineering-Memory/demo/old.md",
                       T.CARD.format(commit=self.head)
                       .replace("status: active", "status: obsolete"))
        cache = os.path.join(self.base, "cache")
        first = self.recall(self.ws, "原子替换", cache_dir=cache,
                            scope=["vault"])
        self.assertEqual(first["cache"], "miss")
        second = self.recall(self.ws, "原子替换", cache_dir=cache,
                             scope=["vault"])
        self.assertEqual(second["cache"], "hit")
        self.assertEqual(second["hits"][0]["freshness"]["state"], "stale")
        self.assertEqual(second["quality"]["stale"],
                         first["quality"]["stale"])

    def test_human_output_marks_stale_hits(self):
        self.make_card("15-Engineering-Memory/demo/old.md",
                       T.CARD.format(commit=self.head)
                       .replace("status: active", "status: deprecated"))
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "context_engine.py"),
             "recall", "--workspace", self.ws, "--keywords", "原子替换",
             "--memory-root", self.memory_root,
             "--vault-root", self.vault_root],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("stale", proc.stdout)


class PackQualityTests(T.ContextEngineBase):
    def setUp(self):
        super().setUp()
        self.ws = self.make_workspace("demo")
        self.make_memory(self.ws)

    def test_pack_flags_deprecated_card(self):
        project = self.resolve(self.ws)
        hits = [{"source": "vault", "path": "/x/a.md",
                 "rel": "15-Engineering-Memory/a.md", "line": 1, "score": 2,
                 "snippet": "L1: 部署旧结论",
                 "meta": {"last_verified": "2026-11-01",
                          "source_commit": "a" * 40,
                          "status": "deprecated"}}]
        text, _ = CE.build_pack(
            project=project, target="subagent",
            snapshot={"task_id": "t", "goal": "g", "boundaries": "",
                      "criteria": [], "evidence": [], "phase": "RUNNING",
                      "updated": ""},
            hits=hits, recall_status=None, terms=["部署"])
        self.assertIn("已标记过期", text)

    def test_pack_flags_missing_memory_path(self):
        project = self.resolve(self.ws)
        hits = [{"source": "memory", "path": "/m/MEMORY.md",
                 "rel": "memory/MEMORY.md", "line": 3, "score": 2,
                 "snippet": "L3: 部署脚本 scripts/gone.py",
                 "meta": {"last_verified": "2026-11-01",
                          "source_commit": "a" * 40,
                          "status": "active"}}]
        text, _ = CE.build_pack(
            project=project, target="subagent",
            snapshot={"task_id": "t", "goal": "g", "boundaries": "",
                      "criteria": [], "evidence": [], "phase": "RUNNING",
                      "updated": ""},
            hits=hits, recall_status=None, terms=["部署"])
        self.assertIn("冲突提示", text)
        self.assertIn("scripts/gone.py", text)


class CaptureQualityTests(T.ContextEngineBase):
    def setUp(self):
        super().setUp()
        self.ws = self.make_workspace("demo")
        self.state = os.path.join(self.base, "task", "state.json")
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump({
                "task_id": "task-test",
                "goal": "沉淀测试",
                "workspace": self.ws,
                "contract": {
                    "boundaries": "只读",
                    "criteria": [
                        {"criterion_id": "C1", "description": "实现",
                         "status": "met", "evidence_refs": ["E1"]},
                        {"criterion_id": "C2", "description": "验证",
                         "status": "pending", "evidence_refs": []}],
                },
                "evidence": [{"id": "E1", "kind": "text",
                              "text": "pytest 输出", "sha256": "c" * 64}],
            }, fh)

    def build(self) -> tuple[str, dict]:
        project = self.resolve(self.ws)
        snapshot = CE._state_snapshot(self.state)
        return CE.build_capture(project=project, snapshot=snapshot,
                                state_path=self.state, terms=["部署"],
                                title="部署基线", dedupe=None)

    def test_capture_reports_quality_gate(self):
        text, summary = self.build()
        quality = summary["quality"]
        self.assertTrue(quality["durable_ready"])
        self.assertTrue(quality["draft_only"])
        self.assertIn("可复用范围", quality["missing_required"])
        self.assertIn("沉淀质量检查", text)
        self.assertIn("未闭合条件 1 条不得写成已确认结论", text)
        self.assertIn("验证前不得作为长期事实沉淀", text)

    def test_capture_without_met_criteria_is_not_ready(self):
        with open(self.state, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        state["contract"]["criteria"] = [
            {"criterion_id": "C1", "description": "实现", "status": "pending",
             "evidence_refs": []}]
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        text, summary = self.build()
        self.assertFalse(summary["quality"]["durable_ready"])
        self.assertIn("无已闭合完成条件", text)


if __name__ == "__main__":
    unittest.main()
