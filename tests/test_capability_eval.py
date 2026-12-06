#!/usr/bin/env python3
"""capability_eval.py 真实能力评测回归（只读、不调用模型）。

锁定五类事实：

1. 案例选择是确定性的，且默认排除未收口任务（清单不随工作漂移）；
2. 失败与不可读案例计入分母，不被排除或替换（不靠筛案例美化成功率）；
3. 案例数据摘要漂移只标记、不丢案例，结果仍按当前数据计算；
4. 基线只在案例集与指标版本都一致时才比较数值，否则显式不可比；
5. 文件型证据重读的 missing / mismatch 是事实，不是猜测；
   评测本身不写工作区。
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

import v6_support as F  # noqa: F401  把 scripts/ 加入 sys.path

import capability_eval as CE


def write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


def make_state(*, task_id: str, closed: bool = True, verdict: str = "pass",
               task_kind: str = "standard", risk: str = "medium",
               created: str = "2026-12-01T00:00:00+00:00",
               updated: str = "2026-12-01T02:00:00+00:00",
               criteria: list | None = None, actions: list | None = None,
               evidence: list | None = None,
               cognition_calls: list | None = None,
               blocks: list | None = None,
               quality_reports: list | None = None) -> dict:
    return {
        "task_id": task_id,
        "workspace": "/tmp/ws",
        "task_kind": task_kind,
        "risk": risk,
        "created": created,
        "updated": updated,
        "closure": ({"closed": True, "verdict": verdict,
                     "closed_at": updated, "quality": {},
                     "reopen_history": []} if closed else
                    {"closed": False, "verdict": "", "quality": {}}),
        "contract": {"criteria": criteria or [],
                     "test_policy": {"commands": ["python3 -V"]}},
        "actions": actions or [],
        "evidence": evidence or [],
        "cognition_calls": cognition_calls or [],
        "blocks": blocks or [],
        "quality_reports": quality_reports or [],
    }


def make_task(workspace: str, state: dict) -> str:
    path = os.path.join(workspace, ".copilot-tasks",
                        state["task_id"], "state.json")
    write_json(path, state)
    return path


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = self.tmp.name
        make_task(self.ws, make_state(task_id="t-visual", risk="high",
                                      cognition_calls=[{"images": ["a.png"]}]))
        make_task(self.ws, make_state(task_id="t-plain-1", risk="low",
                                      task_kind="mechanical"))
        make_task(self.ws, make_state(task_id="t-plain-2", risk="low",
                                      task_kind="mechanical"))
        make_task(self.ws, make_state(task_id="t-open", closed=False))

    def test_selection_is_deterministic(self):
        catalog = CE._task_catalog([self.ws], [])
        first = CE.select_cases(catalog, self.ws, max_cases=3)
        second = CE.select_cases(catalog, self.ws, max_cases=3)
        self.assertEqual([c["case_id"] for c in first],
                         [c["case_id"] for c in second])
        self.assertEqual([c["task_id"] for c in first],
                         [c["task_id"] for c in second])
        self.assertNotIn("t-open", [c["task_id"] for c in first],
                         "默认不纳入未收口任务")

    def test_open_task_can_be_included_explicitly(self):
        catalog = CE._task_catalog([self.ws], [])
        cases = CE.select_cases(catalog, self.ws, max_cases=10,
                                include_open=True)
        self.assertIn("t-open", [c["task_id"] for c in cases])

    def test_manifest_roundtrip_rejects_duplicate_ids(self):
        path = os.path.join(self.ws, "cases.json")
        cases = [{"case_id": "C01", "task_id": "t-visual",
                  "state_path": ".copilot-tasks/t-visual/state.json",
                  "state_sha256": "", "category": "visual"},
                 {"case_id": "C01", "task_id": "t-plain-1",
                  "state_path": ".copilot-tasks/t-plain-1/state.json",
                  "state_sha256": "", "category": "mechanical"}]
        CE.write_manifest(path, cases, workspace=self.ws)
        with self.assertRaises(ValueError):
            CE.load_manifest(path)


class SummaryTests(unittest.TestCase):
    def test_failures_and_unavailable_stay_in_denominator(self):
        cases = [
            {"case_id": "C01", "task_id": "ok", "available": True,
             "closed": True, "verdict": "pass", "duration_hours": 1.0,
             "cognition_calls": 0, "cognition_tokens": 0,
             "cognition_latencies": [], "advice": None, "findings": 0,
             "actions_total": 1, "actions_done": 1, "actions_failed": 0,
             "reruns": 0, "reopens": 0, "evidence_total": 0,
             "evidence_dropped": 0, "evidence_refs": 0, "evidence_unique": 0,
             "evidence_recheck": {"files_checked": 0, "files_ok": 0,
                                  "files_mismatch": 0, "files_missing": 0},
             "criteria_total": 1, "criteria_with_evidence": 1,
             "blocks": 0, "blocks_resolved": 0, "user_inputs": 0,
             "sessions": 1, "quality_verdict": "", "quality_warnings": 0,
             "tests_required": True, "goal_deviation": "unverified",
             "delivered_defects": None,
             "recheck": {"provided": False, "verdict": ""}},
            {"case_id": "C02", "task_id": "bad", "available": True,
             "closed": True, "verdict": "fail", "duration_hours": 2.0,
             "cognition_calls": 0, "cognition_tokens": 0,
             "cognition_latencies": [], "advice": None, "findings": 0,
             "actions_total": 2, "actions_done": 1, "actions_failed": 1,
             "reruns": 0, "reopens": 0, "evidence_total": 0,
             "evidence_dropped": 0, "evidence_refs": 0, "evidence_unique": 0,
             "evidence_recheck": {"files_checked": 0, "files_ok": 0,
                                  "files_mismatch": 0, "files_missing": 0},
             "criteria_total": 1, "criteria_with_evidence": 0,
             "blocks": 0, "blocks_resolved": 0, "user_inputs": 0,
             "sessions": 1, "quality_verdict": "", "quality_warnings": 0,
             "tests_required": True, "goal_deviation": "unverified",
             "delivered_defects": None,
             "recheck": {"provided": False, "verdict": ""}},
            {"case_id": "C03", "task_id": "gone", "available": False,
             "reason": "状态不可读"},
        ]
        summary = CE.summarize(cases)
        values = {row["id"]: row["value"] for row in summary["metrics"]}
        self.assertEqual(values["cases_total"], 3)
        self.assertEqual(values["cases_available"], 2)
        self.assertEqual(values["cases_unavailable"], 1)
        self.assertEqual(values["success_self_reported_pass"], 1)
        # 不可读案例留在分母：它不能被算作成功，剔除分母会把成功率抬高。
        self.assertAlmostEqual(values["success_self_reported_rate"], 1 / 3,
                               places=3)
        self.assertEqual(values["efficiency_actions_failed"], 1)
        self.assertEqual(len(summary["unavailable_cases"]), 1)

    def test_drift_is_flagged_and_case_still_evaluated(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = make_state(task_id="drift")
            path = make_task(tmp, state)
            case = {"case_id": "C01", "task_id": "drift",
                    "state_path": os.path.relpath(path, tmp),
                    "state_sha256": "0" * 64, "category": "ordinary"}
            result = CE.evaluate_case(case, tmp, workspace=tmp)
            self.assertTrue(result["available"])
            self.assertTrue(result["data_drift"])
            summary = CE.summarize([result])
            values = {row["id"]: row["value"] for row in summary["metrics"]}
            self.assertEqual(values["cases_drift"], 1)
            self.assertEqual(values["success_self_reported_pass"], 1)


class BaselineTests(unittest.TestCase):
    def _workspace(self, tmp: str) -> None:
        make_task(tmp, make_state(
            task_id="t1", criteria=[{"id": "C1", "status": "met",
                                     "evidence_refs": [{"id": "E1"}]}],
            evidence=[{"id": "E1", "sha256": "abc"}]))

    def _manifest(self, tmp: str, task_id: str = "t1") -> str:
        path = os.path.join(tmp, "cases.json")
        CE.write_manifest(path, [{
            "case_id": "C01", "task_id": task_id,
            "state_path": os.path.join(".copilot-tasks", task_id,
                                       "state.json"),
            "state_sha256": "", "category": "ordinary"}], workspace=tmp)
        return path

    def test_different_case_set_is_not_compared(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(tmp)
            manifest = self._manifest(tmp)
            make_task(tmp, make_state(task_id="t2"))
            baseline = os.path.join(tmp, "baseline.json")
            write_json(baseline, {"schema": CE.SCHEMA,
                                  "metrics_version": CE.METRICS_VERSION,
                                  "case_ids": ["C09"], "values": {"cases_total": 1}})
            report = CE.build_report(manifest_path=manifest, workspace=tmp,
                                     tasks_roots=[],
                                     baseline_path=baseline)
            self.assertTrue(report["baseline"]["available"])
            self.assertFalse(report["baseline"]["comparable"])
            self.assertEqual(report["baseline"]["deltas"], {})

    def test_same_case_set_reports_deltas(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(tmp)
            manifest = self._manifest(tmp)
            baseline = os.path.join(tmp, "baseline.json")
            write_json(baseline, {"schema": CE.SCHEMA,
                                  "metrics_version": CE.METRICS_VERSION,
                                  "case_ids": ["C01"],
                                  "values": {"cases_total": 0}})
            report = CE.build_report(manifest_path=manifest, workspace=tmp,
                                     tasks_roots=[],
                                     baseline_path=baseline)
            self.assertTrue(report["baseline"]["comparable"])
            self.assertEqual(report["baseline"]["deltas"]["cases_total"], 1)

    def test_write_baseline_refuses_unstable_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._workspace(tmp)
            manifest = self._manifest(tmp)
            baseline = os.path.join(tmp, "baseline.json")
            write_json(baseline, {"schema": CE.SCHEMA,
                                  "metrics_version": "old",
                                  "case_ids": ["C01"],
                                  "values": {"cases_total": 0}})
            report = CE.build_report(manifest_path=manifest, workspace=tmp,
                                     tasks_roots=[],
                                     baseline_path=baseline)
            self.assertFalse(report["baseline"]["comparable"])
            self.assertEqual(report["baseline"]["deltas"], {})


class EvidenceRecheckTests(unittest.TestCase):
    def test_missing_and_mismatch_are_facts(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = os.path.join(tmp, "keep.md")
            with open(keep, "w", encoding="utf-8") as fh:
                fh.write("原始内容\n")
            sha = CE._sha256_file(keep)
            gone = os.path.join(tmp, "gone.md")
            changed = os.path.join(tmp, "changed.md")
            with open(changed, "w", encoding="utf-8") as fh:
                fh.write("现在的内容\n")
            state = {"evidence": [
                {"id": "E1", "path_hint": keep, "sha256": sha},
                {"id": "E2", "path_hint": gone, "sha256": "x"},
                {"id": "E3", "path_hint": changed, "sha256": "y"},
                {"id": "E4", "path_hint": "<inline>", "sha256": ""},
                {"id": "E5", "path_hint": keep, "sha256": sha,
                 "dropped": True},
            ]}
            row = CE._evidence_recheck(state)
            self.assertEqual(row["files_checked"], 3)
            self.assertEqual(row["files_ok"], 1)
            self.assertEqual(row["files_missing"], 1)
            self.assertEqual(row["files_mismatch"], 1)
            self.assertEqual(row["inline"], 1)


class AdviceTests(unittest.TestCase):
    def test_advice_dispositions_are_counted(self):
        state = {"cognition_calls": [
            {"advice": [
                {"id": "ADV-1", "disposition": "accepted"},
                {"id": "ADV-2", "disposition": "partially_accepted"},
                {"id": "ADV-3", "disposition": "rejected"},
                {"id": "ADV-4", "disposition": "deferred"},
                {"id": "ADV-5"},
            ]},
        ]}
        counts = CE._advice_counts(state)
        self.assertEqual(counts["total"], 5)
        self.assertEqual(counts["accepted"], 1)
        self.assertEqual(counts["partially_accepted"], 1)
        self.assertEqual(counts["rejected"], 1)
        self.assertEqual(counts["deferred"], 1)
        self.assertEqual(counts["pending"], 1)


class ReadOnlyTests(unittest.TestCase):
    def test_evaluation_does_not_write_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_task(tmp, make_state(task_id="t1"))
            manifest = os.path.join(tmp, "cases.json")
            CE.write_manifest(manifest, [{
                "case_id": "C01", "task_id": "t1",
                "state_path": ".copilot-tasks/t1/state.json",
                "state_sha256": "", "category": "ordinary"}], workspace=tmp)
            before = sorted(os.path.join(root, name)
                            for root, _, names in os.walk(tmp)
                            for name in names)
            CE.build_report(manifest_path=manifest, workspace=tmp,
                            tasks_roots=[],
                            baseline_path=os.path.join(tmp, "baseline.json"))
            after = sorted(os.path.join(root, name)
                           for root, _, names in os.walk(tmp)
                           for name in names)
            self.assertEqual(before, after, "评测应只读，不创建基线或报告")


if __name__ == "__main__":
    unittest.main()
