#!/usr/bin/env python3
"""v9.24 能力评测三态独立复核（verified / plausible / failed）回归。

锁定三条事实：

1. 三态必须分开计数：plausible 既不是 verified，也不是 failed（不美化、不误伤）；
2. 历史清单的 pass/fail 口径仍可读，统一归一为 verified/failed；
3. 未提供 recheck 的案例保持“未验证”，不进入任何通过/存疑/失败分子。
"""
from __future__ import annotations

import unittest

import v6_support as F  # noqa: F401  把 scripts/ 加入 sys.path

import capability_eval as CE


def row(case_id: str, verdict: str = "", provided: bool = True) -> dict:
    return {
        "case_id": case_id, "task_id": "t-" + case_id, "available": True,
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
        "recheck": {"provided": provided, "verdict": verdict},
    }


class RecheckStateTests(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(CE._recheck_state({"verdict": "verified"}), "verified")
        self.assertEqual(CE._recheck_state({"verdict": "pass"}), "verified")
        self.assertEqual(CE._recheck_state({"verdict": "plausible"}), "plausible")
        self.assertEqual(CE._recheck_state({"verdict": "failed"}), "failed")
        self.assertEqual(CE._recheck_state({"verdict": "fail"}), "failed")
        self.assertEqual(CE._recheck_state({"verdict": ""}), "")
        self.assertEqual(CE._recheck_state({"state": "plausible",
                                            "verdict": "pass"}), "plausible")

    def test_three_states_are_counted_separately(self):
        summary = CE.summarize([row("C01", "verified"),
                                row("C02", "plausible"),
                                row("C03", "failed"),
                                row("C04", provided=False)])
        values = {item["id"]: item["value"] for item in summary["metrics"]}
        self.assertEqual(values["success_recheck_verified"], 1)
        self.assertEqual(values["success_recheck_plausible"], 1)
        self.assertEqual(values["success_recheck_failed"], 1)
        self.assertAlmostEqual(values["success_recheck_coverage"], 0.75)

    def test_plausible_is_not_failed(self):
        summary = CE.summarize([row("C01", "plausible")])
        values = {item["id"]: item["value"] for item in summary["metrics"]}
        self.assertEqual(values["success_recheck_verified"], 0)
        self.assertEqual(values["success_recheck_plausible"], 1)
        self.assertEqual(values["success_recheck_failed"], 0)

    def test_unrecognized_recheck_does_not_inflate_coverage(self):
        # 提供了 recheck 但状态拼错：既不能算通过，也不能算“已复核”，
        # 否则覆盖率会被无法识别的结论抬高。
        summary = CE.summarize([row("C01", "verified"), row("C02", "verfied")])
        values = {item["id"]: item["value"] for item in summary["metrics"]}
        self.assertEqual(values["success_recheck_verified"], 1)
        self.assertEqual(values["success_recheck_invalid"], 1)
        self.assertAlmostEqual(values["success_recheck_coverage"], 0.5)
        self.assertAlmostEqual(values["success_self_reported_rate"], 1.0)

    def test_unreadable_case_stays_in_denominator(self):
        bad = row("C02", "verified")
        bad["available"] = False
        summary = CE.summarize([row("C01", "verified"), bad])
        values = {item["id"]: item["value"] for item in summary["metrics"]}
        self.assertAlmostEqual(values["success_recheck_coverage"], 0.5)
        self.assertAlmostEqual(values["success_self_reported_rate"], 0.5)

    def test_markdown_marks_unrecognized_recheck(self):
        case = row("C01", "verfied")
        case["category"] = "ordinary"
        text = CE.render_markdown({"metrics_version": "x", "manifest": "m",
                                   "metrics": [], "cases": [case],
                                   "baseline": {"available": False}})
        self.assertIn("| 无法识别 |", text)

    def test_legacy_pass_is_verified(self):
        summary = CE.summarize([row("C01", "pass")])
        values = {item["id"]: item["value"] for item in summary["metrics"]}
        self.assertEqual(values["success_recheck_verified"], 1)
        self.assertEqual(values["success_recheck_plausible"], 0)
        self.assertEqual(values["success_recheck_failed"], 0)


if __name__ == "__main__":
    unittest.main()
