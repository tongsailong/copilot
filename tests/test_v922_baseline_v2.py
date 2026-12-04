"""v9.22 R3：评测基线逐文件完整性（baseline-v2）。

已确认缺口：v1 `baseline.json` 只保存聚合值，`_evidence_recheck` 只统计
checked/ok/mismatch/missing，无法回答“报告里的 175/4 与 173/6 差在哪两个
文件”。baseline-v2 为每个案例保存逐文件 path/sha256/size/version，并绑定
生成时的 Git commit/tree。

覆盖：
1. 生成：逐案例逐文件、state/report/evidence 角色、路径相对工作区；
2. 可重复：无 --stamp 时两次生成逐字节相同；
3. 核对：unchanged 通过；modified/added/missing 失败关闭；
4. evolved 只认“任务生命周期确实推进”的 state.json 变化；
5. 符号链接不跟随、不可读文件按事实记录；
6. Git 不可用时 available=False，不猜 commit/tree。
"""

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import capability_eval as CE  # noqa: E402
import v6_support as F  # noqa: E402

MANIFEST_SCHEMA = CE.SCHEMA


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class BaselineV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = self.tmp.name
        F.init_git_workspace(self.ws)
        self.task_dir = os.path.join(self.ws, ".copilot-tasks", "t1")
        self.evidence = os.path.join(self.ws, "scripts", "mod.py")
        _write(self.evidence, "VALUE = 1\n")
        self.state = {
            "task_id": "t1",
            "status": "CLOSED",
            "closed_at": "2026-12-01T00:00:00+00:00",
            "goal": "demo",
            "evidence": [{
                "id": "E1",
                "path_hint": self.evidence,
                "sha256": CE._sha256_file(self.evidence),
            }],
        }
        self.state_path = os.path.join(self.task_dir, "state.json")
        _write(self.state_path, json.dumps(self.state))
        _write(os.path.join(self.task_dir, "report.md"), "# report\n")
        self.manifest = os.path.join(self.ws, "docs", "eval", "cases.json")
        _write(self.manifest, json.dumps({
            "schema": MANIFEST_SCHEMA,
            "metrics_version": CE.METRICS_VERSION,
            "cases": [{
                "case_id": "C01",
                "task_id": "t1",
                "state_path": ".copilot-tasks/t1/state.json",
                "category": "ordinary",
            }],
        }))

    def _build(self, *, stamp=False):
        return CE.build_baseline_v2(manifest_path=self.manifest,
                                    workspace=self.ws, stamp=stamp)

    def _files(self, payload):
        return {item["path"]: item
                for item in payload["cases"][0]["files"]}

    def test_generates_per_file_entries(self):
        payload = self._build()
        self.assertEqual(payload["schema"], CE.BASELINE_V2_SCHEMA)
        self.assertEqual(payload["rules_version"], CE.BASELINE_V2_RULES)
        self.assertNotIn("generated_at", payload)
        self.assertTrue(payload["git"]["available"])
        files = self._files(payload)
        self.assertEqual(files[".copilot-tasks/t1/state.json"]["role"], "state")
        self.assertEqual(files[".copilot-tasks/t1/report.md"]["role"], "report")
        self.assertEqual(files["scripts/mod.py"]["role"], "evidence")
        self.assertEqual(files[".copilot-tasks/t1/state.json"]["version"],
                         "worktree")  # .gitignore 排除了 *.json
        self.assertGreater(files["scripts/mod.py"]["size"], 0)
        # 证据条目按登记摘要生成，可直接用于定位不一致。
        self.assertEqual(files["scripts/mod.py"]["sha256"],
                         self.state["evidence"][0]["sha256"])

    def test_regeneration_is_byte_identical_without_stamp(self):
        first = json.dumps(self._build(), sort_keys=True)
        second = json.dumps(self._build(), sort_keys=True)
        self.assertEqual(first, second)
        stamped = self._build(stamp=True)
        self.assertIn("generated_at", stamped)

    def test_verify_unchanged_passes(self):
        payload = self._build()
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"]["modified"], 0)
        self.assertEqual(result["counts"]["unchanged"],
                         sum(len(c["files"]) for c in payload["cases"]))

    def test_modified_added_missing_fail_closed(self):
        payload = self._build()
        _write(self.evidence, "VALUE = 2\n")
        _write(os.path.join(self.task_dir, "new.log"), "new\n")
        os.remove(os.path.join(self.task_dir, "report.md"))
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"]["modified"], 1)
        self.assertEqual(result["counts"]["added"], 1)
        self.assertEqual(result["counts"]["missing"], 1)
        classes = {(row["class"], row["path"]) for row in result["diffs"]}
        self.assertIn(("modified", "scripts/mod.py"), classes)
        self.assertIn(("added", ".copilot-tasks/t1/new.log"), classes)
        self.assertIn(("missing", ".copilot-tasks/t1/report.md"), classes)

    def test_state_change_with_lifecycle_advance_is_evolved(self):
        payload = self._build()
        state = dict(self.state, status="RUNNING")
        state.pop("closed_at", None)
        _write(self.state_path, json.dumps(state))
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"]["evolved"], 1)
        self.assertEqual(result["counts"]["modified"], 0)

    def test_state_change_without_lifecycle_advance_is_modified(self):
        payload = self._build()
        state = dict(self.state, goal="demo edited")
        _write(self.state_path, json.dumps(state))
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"]["modified"], 1)
        self.assertEqual(result["counts"]["evolved"], 0)

    def test_deleted_evidence_file_is_missing_not_modified(self):
        payload = self._build()
        os.remove(self.evidence)
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        # 证据路径仍能从 state 枚举出来，但内容已读不到：必须记 missing，
        # 不能因为“路径还在”就降级成 modified。
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"]["missing"], 1)
        self.assertEqual(result["counts"]["modified"], 0)
        rows = {(row["class"], row["path"]) for row in result["diffs"]}
        self.assertIn(("missing", "scripts/mod.py"), rows)

    def _state_with_external(self, external_path):
        state = dict(self.state)
        state["evidence"] = list(self.state["evidence"]) + [{
            "id": "E2",
            "path_hint": external_path,
            "sha256": CE._sha256_file(external_path),
        }]
        _write(self.state_path, json.dumps(state))

    def test_external_evidence_missing_is_reported_not_corpus_failure(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        external = os.path.join(outside.name, "run.log")
        _write(external, "suite OK\n")
        self._state_with_external(external)
        payload = self._build()
        entry = self._files(payload)["/".join(external.split(os.sep))]
        self.assertEqual(entry["scope"], "external")
        os.remove(external)
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        # 工作区外文件被系统清理：如实记 missing 并单列，不冒充 corpus 漂移。
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"]["missing"], 1)
        self.assertEqual(result["external"]["missing"], 1)
        self.assertEqual(result["external"]["rows"][0]["scope"], "external")

    def test_external_evidence_content_change_still_fails(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        external = os.path.join(outside.name, "run.log")
        _write(external, "suite OK\n")
        self._state_with_external(external)
        payload = self._build()
        _write(external, "suite FAILED\n")
        result = CE.verify_baseline_v2(payload, manifest_path=self.manifest,
                                       workspace=self.ws)
        # 口径只放宽“外部文件缺失”，内容变化仍失败关闭。
        self.assertFalse(result["ok"])
        self.assertEqual(result["counts"]["modified"], 1)
        self.assertEqual(result["external"]["missing"], 0)

    def test_symlink_is_not_followed(self):
        outside = os.path.join(self.tmp.name, "outside-secret.txt")
        _write(outside, "secret\n")
        link = os.path.join(self.task_dir, "link.txt")
        os.symlink(outside, link)
        payload = self._build()
        entry = self._files(payload)[".copilot-tasks/t1/link.txt"]
        self.assertTrue(entry["symlink"])
        self.assertFalse(entry["readable"])
        self.assertEqual(entry["sha256"], "")
        self.assertTrue(entry.get("link_target"))

    def test_git_unavailable_is_recorded_not_guessed(self):
        plain_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(plain_tmp.cleanup)
        plain = plain_tmp.name
        task_dir = os.path.join(plain, ".copilot-tasks", "t1")
        _write(os.path.join(task_dir, "state.json"),
               json.dumps({"task_id": "t1", "status": "CLOSED"}))
        manifest = os.path.join(plain, "cases.json")
        _write(manifest, json.dumps({
            "schema": MANIFEST_SCHEMA,
            "metrics_version": CE.METRICS_VERSION,
            "cases": [{"case_id": "C01", "task_id": "t1",
                       "state_path": ".copilot-tasks/t1/state.json",
                       "category": "ordinary"}],
        }))
        payload = CE.build_baseline_v2(manifest_path=manifest,
                                       workspace=plain)
        self.assertFalse(payload["git"]["available"])
        self.assertEqual(payload["git"]["commit"], "")
        for entry in payload["cases"][0]["files"]:
            self.assertEqual(entry["version"], "worktree")


class BaselineV2CliTests(unittest.TestCase):
    def test_cli_verify_returns_three_on_drift(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = tmp.name
        F.init_git_workspace(ws)
        task_dir = os.path.join(ws, ".copilot-tasks", "t1")
        _write(os.path.join(task_dir, "state.json"),
               json.dumps({"task_id": "t1", "status": "CLOSED"}))
        manifest = os.path.join(ws, "cases.json")
        _write(manifest, json.dumps({
            "schema": MANIFEST_SCHEMA,
            "metrics_version": CE.METRICS_VERSION,
            "cases": [{"case_id": "C01", "task_id": "t1",
                       "state_path": ".copilot-tasks/t1/state.json",
                       "category": "ordinary"}],
        }))
        baseline = os.path.join(ws, "baseline-v2.json")
        code = CE.main(["--workspace", ws, "--manifest", manifest,
                        "--write-baseline-v2", "--baseline-v2", baseline,
                        "--json"])
        self.assertEqual(code, 0)
        _write(os.path.join(task_dir, "state.json"),
               json.dumps({"task_id": "t1", "status": "CLOSED",
                           "goal": "drift"}))
        code = CE.main(["--workspace", ws, "--manifest", manifest,
                        "--verify-baseline-v2", "--baseline-v2", baseline,
                        "--json"])
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
