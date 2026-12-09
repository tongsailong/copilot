#!/usr/bin/env python3
"""v10.0 收口主体绑定：`--by dot` 必须能核对到 Dot 的回执。

`--by dot` 曾经只是写一个来源字符串：执行方可以把任意结论记成“Dot 裁定”，
任务里没有任何可核对证据。现在它必须绑定同一任务、已 DISPOSED 且
disposition=accepted 的 Bridge 请求与回执摘要；缺任何一项都失败关闭，且校验
发生在收口门禁之前（不能靠“门禁本来就没过”掩盖绑定缺口）。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import v6_support as F

G = F.G
import copilot_dispatch as D  # noqa: E402
import dot_bridge as B  # noqa: E402
import dot_store as S  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"
TASK_ID = "v100-close"


def ruling(**overrides) -> dict:
    record = {
        "request_id": "DRQ-20261001-ruling-1",
        "kind": "POST_PASS_REVIEW",
        "task_id": TASK_ID,
        "state": "DISPOSED",
        "disposition": "accepted",
        "reply_sha256": "a" * 64,
        "reply_verified": True,
        "reply_problems": [],
        "reply_binding_level": "request-marker",
    }
    record.update(overrides)
    return record


class ValidateDotRulingTests(unittest.TestCase):
    def state(self) -> dict:
        return {"task_id": TASK_ID}

    def test_non_dot_subject_ignores_and_rejects_ruling(self):
        self.assertIsNone(G._validate_dot_ruling(self.state(), by="zcode-native",
                                                 ruling=None))
        with self.assertRaises(G.GovernanceError):
            G._validate_dot_ruling(self.state(), by="zcode-native",
                                   ruling=ruling())

    def test_dot_without_binding_is_refused(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            G._validate_dot_ruling(self.state(), by="dot", ruling=None)
        self.assertIn("缺少可核对绑定", str(ctx.exception))

    def test_each_field_is_required(self):
        cases = [
            ({"request_id": ""}, "缺少 Dot 裁定请求 id"),
            ({"kind": "UPDATE"}, "不是 POST_PASS_REVIEW"),
            ({"task_id": "other-task"}, "不属于本任务"),
            ({"state": "RECEIVED"}, "未处置"),
            ({"disposition": "tracking"}, "不是 accepted"),
            ({"reply_sha256": "short"}, "缺少可核对回执摘要"),
            ({"reply_verified": False}, "回执原文摘要未复核通过"),
            ({"reply_binding_level": "rendered"}, "未在首行回显"),
        ]
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(G.GovernanceError) as ctx:
                    G._validate_dot_ruling(self.state(), by="dot",
                                           ruling=ruling(**overrides))
                self.assertIn(message, str(ctx.exception))

    def test_accepted_binding_is_returned(self):
        record = G._validate_dot_ruling(self.state(), by="dot", ruling=ruling())
        self.assertEqual(record["request_id"], "DRQ-20261001-ruling-1")


class CloseByDotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        G.start_state(self.state_path, goal="收口主体绑定", contract=CONTRACT,
                      risk="low", task_id=TASK_ID, workspace=self.dir,
                      task_kind="mechanical",
                      test_policy={"required": False})

    def ready(self) -> None:
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E1", kind="text", text="构建输出")
        G.save_state(self.state_path, state)
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E1"])

    def test_missing_binding_fails_before_gates(self):
        # 未 ready（门禁本来也会失败）：错误必须是绑定缺口，不能被门禁错误掩盖。
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path, by="dot")
        self.assertIn("缺少可核对绑定", str(ctx.exception))
        self.assertFalse(bool((G.load_state(self.state_path).get("closure")
                               or {}).get("closed")))

    def test_bound_ruling_is_persisted_with_request(self):
        self.ready()
        closure = G.close_task(self.state_path, by="dot", dot_ruling=ruling())
        self.assertTrue(closure["closed"])
        self.assertEqual(closure["closed_by"], "dot")
        self.assertEqual(closure["dot_ruling"]["request_id"],
                         "DRQ-20261001-ruling-1")
        state = G.load_state(self.state_path)
        closed = [item for item in state.get("history") or []
                  if item.get("event") == "task_closed"]
        self.assertEqual(closed[-1]["detail"]["dot_request"],
                         "DRQ-20261001-ruling-1")

    def test_ruling_from_other_task_is_refused(self):
        self.ready()
        with self.assertRaises(G.GovernanceError):
            G.close_task(self.state_path, by="dot",
                         dot_ruling=ruling(task_id="another-task"))


class RulingBindingExtractionTests(unittest.TestCase):
    """`_dot_ruling_binding` 只从磁盘读取事实；判定仍由 governance 统一执行。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = self.tmp.name
        self.root = S.dot_root(self.ws)

    def disposed_request(self, *, message="请复核",
                         reply_text="复核结论：通过", record_sha=None) -> dict:
        prepared = B.prepare(self.root, kind="POST_PASS_REVIEW",
                             dot_id="dot1", chat_id="chat1", tab_id=42,
                             message=message, task_id=TASK_ID,
                             request_id="DRQ-20261001-ruling-1")
        request = prepared["request"]
        os.makedirs(B.results_dir(self.root), exist_ok=True)
        reply_path = os.path.join(B.results_dir(self.root),
                                 "reply-1.txt")
        with open(reply_path, "w", encoding="utf-8") as fh:
            fh.write(reply_text)
        request["state"] = "DISPOSED"
        request["recorded"] = {"at": S.now_iso(), "disposition": "accepted"}
        request["disposed"] = {"at": S.now_iso(), "disposition": "accepted"}
        request["reply"] = {
            "path": reply_path,
            "sha256": record_sha if record_sha is not None
            else S.sha256_file(reply_path),
            "length": len(reply_text),
            "binding": {"level": "request-marker"},
        }
        B.save_request(self.root, request)
        return request

    def test_binding_is_read_from_disk(self):
        self.disposed_request()
        binding = D._dot_ruling_binding({"workspace": self.ws},
                                        "DRQ-20261001-ruling-1")
        self.assertEqual(binding["task_id"], TASK_ID)
        self.assertEqual(binding["state"], "DISPOSED")
        self.assertEqual(binding["disposition"], "accepted")
        self.assertTrue(binding["reply_verified"])
        self.assertEqual(binding["reply_sha256"],
                         S.sha256_file(binding["reply_path"]))
        self.assertEqual(binding["reply_binding_level"], "request-marker")
        self.assertEqual(binding["source"], "copilot-dot-request")

    def test_tampered_reply_file_is_not_verified(self):
        request = self.disposed_request()
        with open(request["reply"]["path"], "a", encoding="utf-8") as fh:
            fh.write("（事后追加）")
        binding = D._dot_ruling_binding({"workspace": self.ws},
                                        "DRQ-20261001-ruling-1")
        self.assertFalse(binding["reply_verified"])
        self.assertTrue(binding["reply_problems"])
        with self.assertRaises(G.GovernanceError) as ctx:
            G._validate_dot_ruling({"task_id": TASK_ID}, by="dot",
                                   ruling=binding)
        self.assertIn("回执原文摘要未复核通过", str(ctx.exception))

    def test_missing_reply_file_is_not_verified(self):
        request = self.disposed_request()
        os.remove(request["reply"]["path"])
        binding = D._dot_ruling_binding({"workspace": self.ws},
                                        "DRQ-20261001-ruling-1")
        self.assertFalse(binding["reply_verified"])
        self.assertIn("回执原文已不存在", "；".join(binding["reply_problems"]))

    def test_update_kind_cannot_be_used_as_ruling(self):
        prepared = B.prepare(self.root, kind="UPDATE", dot_id="dot1",
                             chat_id="chat1", tab_id=42, message="进度更新",
                             task_id=TASK_ID,
                             request_id="DRQ-20261001-update-1")
        request = prepared["request"]
        os.makedirs(B.results_dir(self.root), exist_ok=True)
        reply_path = os.path.join(B.results_dir(self.root), "reply-2.txt")
        with open(reply_path, "w", encoding="utf-8") as fh:
            fh.write("收到")
        request["state"] = "DISPOSED"
        request["recorded"] = {"at": S.now_iso(), "disposition": "accepted"}
        request["disposed"] = {"at": S.now_iso(), "disposition": "accepted"}
        request["reply"] = {"path": reply_path,
                            "sha256": S.sha256_file(reply_path),
                            "length": 2,
                            "binding": {"level": "request-marker"}}
        B.save_request(self.root, request)
        binding = D._dot_ruling_binding({"workspace": self.ws},
                                        "DRQ-20261001-update-1")
        with self.assertRaises(G.GovernanceError) as ctx:
            G._validate_dot_ruling({"task_id": TASK_ID}, by="dot",
                                   ruling=binding)
        self.assertIn("不是 POST_PASS_REVIEW", str(ctx.exception))

    def test_missing_request_is_a_cli_error(self):
        with self.assertRaises(D.CLIError):
            D._dot_ruling_binding({"workspace": self.ws}, "DRQ-NOT-EXIST")

    def test_empty_request_id_is_a_cli_error(self):
        with self.assertRaises(D.CLIError):
            D._dot_ruling_binding({"workspace": self.ws}, "")


if __name__ == "__main__":
    unittest.main()
