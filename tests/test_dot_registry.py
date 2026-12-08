#!/usr/bin/env python3
"""Dot 长期责任注册表回归：九态、三层状态、旧表迁移与到期判定。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import dot_registry as R  # noqa: E402
import dot_store as S  # noqa: E402


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **kwargs):
        base = dict(dot_id="dot1", dot_chat_id="chat1",
                    objective="长期竞品研究", state="ACTIVE")
        base.update(kwargs)
        return R.create(self.root, **base)["responsibility"]

    def test_create_is_idempotent_for_same_open_objective(self):
        first = self.make()
        second = R.create(self.root, dot_id="dot1", dot_chat_id="chat1",
                          objective="长期竞品研究", state="ACTIVE")
        self.assertFalse(second["created"])
        self.assertEqual(second["responsibility"]["responsibility_id"],
                         first["responsibility_id"])

    def test_terminal_responsibility_is_not_reused(self):
        first = self.make()
        R.transition(self.root, first["responsibility_id"], "complete",
                     close_reason="done")
        second = R.create(self.root, dot_id="dot1", dot_chat_id="chat1",
                          objective="长期竞品研究", state="ACTIVE")
        self.assertTrue(second["created"])
        self.assertNotEqual(second["responsibility"]["responsibility_id"],
                            first["responsibility_id"])

    def test_update_history_records_real_before_value(self):
        item = self.make()
        R.update(self.root, item["responsibility_id"],
                 objective="新的长期目标", note="改目标")
        updated = R.show(self.root, item["responsibility_id"])
        entry = [row for row in updated["history"] if row["op"] == "update"][-1]
        self.assertIn("长期竞品研究", entry["before"])
        self.assertIn("新的长期目标", entry["after"])

    def test_lifecycle_transitions_and_pause_resume(self):
        item = self.make(state="PROPOSED")
        rid = item["responsibility_id"]
        self.assertTrue(R.transition(self.root, rid, "assign")["changed"])
        self.assertTrue(R.transition(self.root, rid, "activate")["changed"])
        self.assertTrue(R.transition(self.root, rid, "pause")["changed"])
        resumed = R.transition(self.root, rid, "resume")
        self.assertEqual(resumed["responsibility"]["state"], "ACTIVE")

    def test_terminal_requires_reason_and_blocks_updates(self):
        item = self.make()
        rid = item["responsibility_id"]
        with self.assertRaises(S.DotError):
            R.transition(self.root, rid, "complete")
        R.transition(self.root, rid, "complete", close_reason="done")
        with self.assertRaises(S.DotConflict):
            R.update(self.root, rid, objective="x")
        with self.assertRaises(S.DotConflict):
            R.transition(self.root, rid, "activate")

    def test_observation_layer_does_not_change_lifecycle(self):
        item = self.make()
        rid = item["responsibility_id"]
        result = R.set_observation(
            self.root, rid, observed_status="WAITING",
            observation_id="obs1")
        self.assertTrue(result["updated"])
        updated = R.show(self.root, rid)
        self.assertEqual(updated["state"], "ACTIVE")
        self.assertEqual(updated["observed_status"], "WAITING")
        self.assertEqual(updated["dot_state"], "UNKNOWN")
        duplicate = R.set_observation(
            self.root, rid, observed_status="WAITING",
            observation_id="obs1")
        self.assertFalse(duplicate["updated"])

    def test_dot_state_requires_reference(self):
        item = self.make()
        rid = item["responsibility_id"]
        with self.assertRaises(S.DotError):
            R.set_observation(self.root, rid, observed_status="ACTIVE",
                              observation_id="obs2", dot_state="ACTIVE")
        result = R.set_observation(
            self.root, rid, observed_status="ACTIVE", observation_id="obs3",
            dot_state="ACTIVE", dot_state_reference="dot://native#3")
        self.assertEqual(result["responsibility"]["dot_state"], "ACTIVE")

    def test_reconcile_reports_drift_without_mutating(self):
        item = self.make()
        rid = item["responsibility_id"]
        R.set_observation(self.root, rid, observed_status="WAITING",
                          observation_id="obs1")
        report = R.reconcile(self.root)
        self.assertEqual(len(report["drifts"]), 1)
        self.assertEqual(R.show(self.root, rid)["state"], "ACTIVE")

    def test_due_only_active_and_explicit_refresh(self):
        active = self.make(objective="A", state="ACTIVE",
                           next_review_at="2020-01-01T00:00:00+08:00")
        waiting = self.make(objective="B", state="ASSIGNED",
                            next_review_at="2020-01-01T00:00:00+08:00")
        R.transition(self.root, waiting["responsibility_id"], "activate")
        R.transition(self.root, waiting["responsibility_id"], "wait")
        due = R.due_responsibilities(self.root)
        self.assertEqual([item["responsibility_id"] for item in due],
                         [active["responsibility_id"]])
        refreshed = R.due_responsibilities(self.root, explicit_refresh=True)
        self.assertEqual({item["responsibility_id"] for item in refreshed},
                         {active["responsibility_id"],
                          waiting["responsibility_id"]})

    def test_future_review_not_due(self):
        future = (datetime.now().astimezone()
                  + timedelta(days=1)).isoformat()
        self.make(next_review_at=future)
        self.assertEqual(R.due_responsibilities(self.root), [])

    def test_status_counts(self):
        self.make()
        status = R.status(self.root)
        self.assertEqual(status["counts"].get("ACTIVE"), 1)


class LegacyImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.legacy = S.load_json(R.legacy_path(self.root), None)
        self.payload = {
            "schema": "copilot-dot-registry/v1",
            "updated_at": "2026-12-07T10:00:00+08:00",
            "dot": {"name": "稳稳", "dot_id": "dot1", "chat_id": "chat1"},
            "responsibilities": [{
                "id": "RESP-GP-1",
                "title": "Google Play 申诉跟踪",
                "state": "closed",
                "observed_state": "DENIED_TERMINAL",
                "close_reason": "final_decision_denied",
                "next_review_at": None,
            }],
        }
        S.ensure_dir(os.path.dirname(R.legacy_path(self.root)))
        S.write_json_atomic(R.legacy_path(self.root), self.payload)

    def tearDown(self):
        self.tmp.cleanup()

    def _read_legacy(self) -> bytes:
        with open(R.legacy_path(self.root), "rb") as handle:
            return handle.read()

    def test_import_maps_closed_to_completed_and_preserves_v1(self):
        before = self._read_legacy()
        result = R.import_legacy(self.root)
        self.assertTrue(result["imported"])
        after = self._read_legacy()
        self.assertEqual(before, after, "v1 文件必须只读")
        registry = R.load(self.root)
        item = registry["responsibilities"][0]
        self.assertEqual(item["state"], "COMPLETED")
        self.assertEqual(item["observed_status"], "UNKNOWN")
        self.assertEqual(item["dot_state"], "UNKNOWN")
        self.assertEqual(item["close_reason"], "final_decision_denied")
        self.assertEqual(item["legacy"]["observed_state"], "DENIED_TERMINAL")
        self.assertEqual(item["legacy"]["id"], "RESP-GP-1")

    def test_import_is_idempotent(self):
        R.import_legacy(self.root)
        second = R.import_legacy(self.root)
        self.assertFalse(second["imported"])
        self.assertEqual(second["reason"], "v2_exists")

    def test_create_loads_imported_registry(self):
        R.create(self.root, dot_id="dot1", dot_chat_id="chat1",
                 objective="新目标", state="ACTIVE")
        registry = R.load(self.root)
        self.assertEqual(len(registry["responsibilities"]), 2)


if __name__ == "__main__":
    unittest.main()
