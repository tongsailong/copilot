"""v9.22 R2：Finding 来源追踪（发现者 / 登记者 / 修复者分离）。

已确认 bug：复核合并进来的 Finding 没有来源字段，"谁发现的"与"谁修的"
在台账里无法区分；历史记录既不能推断，也不能被后续观察悄悄改写。

覆盖：
1. 新条目默认 source=unknown（无声明不猜）；
2. 认知 REFERENCE/REVIEW 模式合并 → copilot_sol；
3. 显式 source 声明生效并被规范化；
4. 历史条目（缺字段）读取为 unknown，merge 不回写 source；
5. 后续复核不覆盖首次来源，只追加 source_history；
6. declare_finding_source 是唯一 unknown → 可证来源的入口，且留原值；
7. transition 记录 fixed_by，缺省 zcode，显式声明优先；
8. ledger_summary 按发现者/登记者/修复者分别计数。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
sys.path.insert(0, os.path.dirname(__file__))

import review_policy as RP  # noqa: E402


def _review(findings, *, mode="THINK", source="", sha="sha-a"):
    body = {
        "mode": mode,
        "verdict": "partial",
        "findings": findings,
        "result_sha256": sha,
        "received": "2026-12-04T00:00:00Z",
    }
    if source:
        body["source"] = source
    return body


def _finding(summary, *, severity="minor", fid=""):
    item = {"summary": summary, "severity": severity,
            "root_cause": summary, "file": "scripts/x.py", "line": 1}
    if fid:
        item["id"] = fid
    return item


class FindingSourceTests(unittest.TestCase):
    def setUp(self):
        self.state = {}

    def test_default_source_is_unknown(self):
        merge = RP.merge_review(self.state, _review([_finding("a")]))
        item = RP.get_item(self.state, merge["created"][0])
        self.assertEqual(item["source"], "unknown")
        self.assertEqual(item["recorded_by"], "zcode")
        self.assertEqual(item["fixed_by"], "")

    def test_review_mode_maps_to_copilot_sol(self):
        merge = RP.merge_review(
            self.state, _review([_finding("b")], mode="REVIEW"))
        item = RP.get_item(self.state, merge["created"][0])
        self.assertEqual(item["source"], "copilot_sol")
        self.assertEqual(item["discovered_by"]["actor"], "copilot_sol")

    def test_explicit_source_is_normalized(self):
        merge = RP.merge_review(
            self.state, _review([_finding("c")], source="tests"))
        item = RP.get_item(self.state, merge["created"][0])
        self.assertEqual(item["source"], "tool")
        # 未知别名不得猜测成 zcode/copilot_sol。
        merge2 = RP.merge_review(
            self.state, _review([_finding("d")], source="mystery", sha="sha-b"))
        item2 = RP.get_item(self.state, merge2["created"][0])
        self.assertEqual(item2["source"], "unknown")

    def test_legacy_item_stays_unknown_and_merge_does_not_write_source(self):
        merge = RP.merge_review(self.state, _review([_finding("e")]))
        item = RP.get_item(self.state, merge["created"][0])
        # 模拟 v9.22 之前的历史条目：没有 source/discovered_by 字段。
        for key in ("source", "discovered_by", "recorded_by", "fixed_by",
                    "fixed_by_source", "source_history"):
            item.pop(key, None)
        RP.merge_review(self.state,
                        _review([_finding("e")], mode="REVIEW",
                                source="copilot_sol", sha="sha-b"))
        self.assertNotIn("source", item)
        self.assertEqual(RP.finding_source(item), "unknown")
        attribution = RP.finding_attribution(item)
        self.assertEqual(attribution["source"], "unknown")
        self.assertEqual(attribution["recorded_by"], "unknown")
        self.assertEqual(attribution["fixed_by"], "unknown")

    def test_subsequent_review_does_not_override_first_source(self):
        merge = RP.merge_review(
            self.state, _review([_finding("f")], source="zcode"))
        item = RP.get_item(self.state, merge["created"][0])
        RP.merge_review(self.state,
                        _review([_finding("f")], mode="REVIEW",
                                source="copilot_sol", sha="sha-b"))
        self.assertEqual(item["source"], "zcode")
        history = item.get("source_history") or []
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["source"], "copilot_sol")
        self.assertEqual(history[0]["review_sha256"], "sha-b")

    def test_declare_source_is_the_only_upgrade_path(self):
        merge = RP.merge_review(self.state, _review([_finding("g")]))
        item = RP.get_item(self.state, merge["created"][0])
        self.assertEqual(item["source"], "unknown")
        RP.declare_finding_source(self.state, item["finding_id"], "user",
                                  detail="用户口语报告", by="zcode",
                                  note="用户口述")
        self.assertEqual(item["source"], "user")
        self.assertEqual(item["discovered_by"]["actor"], "user")
        self.assertEqual(item["source_history"][-1]["previous"], "unknown")
        with self.assertRaises(RP.ReviewPolicyError):
            RP.declare_finding_source(self.state, item["finding_id"], "unknown")
        with self.assertRaises(RP.ReviewPolicyError):
            RP.declare_finding_source(self.state, "F-404", "user")

    def test_transition_records_fixer_separately(self):
        merge = RP.merge_review(
            self.state, _review([_finding("h")], source="copilot_sol"))
        item = RP.get_item(self.state, merge["created"][0])
        RP.transition(self.state, item["finding_id"], "fixed",
                      evidence_ids=["E1"], note="修了")
        self.assertEqual(item["fixed_by"], "zcode")
        self.assertEqual(item["fixed_by_source"], "default")
        self.assertEqual(item["source"], "copilot_sol")
        RP.transition(self.state, item["finding_id"], "verified",
                      evidence_ids=["E2"], fixed_by="user")
        self.assertEqual(item["fixed_by"], "user")
        self.assertEqual(item["fixed_by_source"], "declared")
        # 历史快照里也能区分修复者，而不是只有当前值。
        fixed_entry = next(entry for entry in item["history"]
                           if entry["status"] == "fixed")
        self.assertEqual(fixed_entry["fixed_by"], "zcode")
        self.assertEqual(fixed_entry["fixed_by_source"], "default")

    def test_summary_counts_three_roles_separately(self):
        m1 = RP.merge_review(self.state,
                             _review([_finding("i")], source="zcode"))
        m2 = RP.merge_review(self.state,
                             _review([_finding("j")], mode="REVIEW",
                                     sha="sha-b"))
        item1 = RP.get_item(self.state, m1["created"][0])
        RP.transition(self.state, item1["finding_id"], "fixed",
                      evidence_ids=["E1"], fixed_by="user")
        summary = RP.ledger_summary(self.state)
        self.assertEqual(summary["by_source"],
                         {"copilot_sol": 1, "zcode": 1})
        self.assertEqual(summary["by_discovered_by"],
                         {"copilot_sol": 1, "zcode": 1})
        self.assertEqual(summary["by_recorded_by"], {"zcode": 2})
        self.assertEqual(summary["by_fixed_by"], {"user": 1})


if __name__ == "__main__":
    unittest.main()
