#!/usr/bin/env python3
"""v10.3 C11/C12：浏览器标签复用与通信文本任务作用域落地。

覆盖合同条款：
* C11-1/2/4：已绑定标签存在时 `tab-plan` 判定 `reuse`，并明确禁止新建/省略 tabId；
* C11-5：标签丢失但会话仍在 → `rebind`；会话完全不存在 → 才允许 `create`（恰好一个）；
* C11-6：同一会话多标签 → `ambiguous`，不替调用方挑；
* C11-7：计划只读，不改 config / 不碰浏览器；
* C12-1/3：捕获文本写入任务作用域目录，不产生下载、不落桌面；
* C12-6/7：`prune` 只删已 DISPOSED 且 SHA 与台账一致的文件；
* C12-8：SHA 不一致时拒绝入账但保留文件供核对。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import dot_bridge as BRIDGE  # noqa: E402
import dot_capture as CAP  # noqa: E402
import dot_link as LINK  # noqa: E402
import dot_progress as PROGRESS  # noqa: E402
import dot_store as STORE  # noqa: E402

DOT = "a" * 64
CHAT = "1" * 32


def dot_url(dot_id: str = DOT, chat_id: str = CHAT) -> str:
    return f"https://chatgpt.com/dots/{dot_id}~{chat_id}"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = os.path.join(self.tmp.name, "ws")
        os.makedirs(os.path.join(self.ws, ".copilot-tasks"))
        self.root = STORE.dot_root(self.ws)

    def configure(self, *, tab_id: str = "7") -> dict:
        return PROGRESS.configure(self.root, dot_id=DOT, chat_id=CHAT,
                                  display_name="Dot", tab_id=tab_id)


class TabPlanTests(Base):
    def test_reuse_bound_tab_without_new_tab(self):
        self.configure(tab_id="7")
        plan = LINK.plan_tabs(self.root, tabs=[
            {"tab_id": "3", "url": "https://example.com/"},
            {"tab_id": "7", "url": dot_url()},
        ])
        self.assertEqual(plan["action"], "reuse")
        self.assertEqual(plan["tab_id"], "7")
        self.assertIn("tabId=7", plan["instruction"])
        self.assertNotIn("新建", plan["instruction"])

    def test_rebind_when_bound_tab_changed(self):
        self.configure(tab_id="7")
        plan = LINK.plan_tabs(self.root, tabs=[{"tab_id": "9", "url": dot_url()}])
        self.assertEqual(plan["action"], "rebind")
        self.assertEqual(plan["tab_id"], "9")

    def test_create_only_when_session_absent(self):
        self.configure(tab_id="7")
        plan = LINK.plan_tabs(self.root, tabs=[
            {"tab_id": "3", "url": "https://example.com/"},
            {"tab_id": "4", "url": dot_url(chat_id="2" * 32)},
        ])
        self.assertEqual(plan["action"], "create")
        self.assertIn("恰好一个", plan["instruction"])
        self.assertEqual(plan["other_sessions"][0]["chat_id"], "2" * 32)

    def test_ambiguous_session_does_not_pick_or_create(self):
        self.configure(tab_id="7")
        plan = LINK.plan_tabs(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()},
            {"tab_id": "8", "url": dot_url()},
        ])
        self.assertEqual(plan["action"], "ambiguous")
        self.assertEqual(plan["tab_id"], "")
        self.assertNotIn("新建一个", plan["instruction"])

    def test_missing_identity_asks_discover_first(self):
        plan = LINK.plan_tabs(self.root, tabs=[{"tab_id": "7", "url": dot_url()}])
        self.assertEqual(plan["action"], "discover")
        self.assertIn("bind-session", plan["instruction"])

    def test_plan_is_read_only(self):
        self.configure(tab_id="7")
        path = os.path.join(self.root, "config.json")
        with open(path, encoding="utf-8") as handle:
            before = handle.read()
        LINK.plan_tabs(self.root, tabs=[{"tab_id": "9", "url": dot_url()}])
        with open(path, encoding="utf-8") as handle:
            after = handle.read()
        self.assertEqual(before, after, "tab-plan 不得改写 config")


class CaptureStoreTests(Base):
    def test_store_normalizes_crlf_and_writes_task_scope(self):
        rec = CAP.store_capture(self.root, request_id="DRQ-x1", kind="reply",
                                text="第一行\r\n第二行\r\n")
        self.assertTrue(rec["ok"])
        path = rec["path"]
        self.assertTrue(path.startswith(CAP.capture_dir(self.root) + os.sep))
        with open(path, "rb") as handle:
            raw = handle.read()
        self.assertNotIn(b"\r\n", raw)
        self.assertEqual(rec["sha256"], STORE.sha256_file(path))
        self.assertEqual(rec["length"], len("第一行\n第二行\n"))
        # 不在桌面/下载目录留下任何副本
        self.assertNotIn(os.path.expanduser("~/桌面"), path)
        self.assertNotIn("Downloads", path)

    def test_store_detects_sha_mismatch(self):
        rec = CAP.store_capture(self.root, request_id="DRQ-x2", kind="reply",
                                text="hello", expected_sha="0" * 64)
        self.assertFalse(rec["match"])
        self.assertTrue(os.path.exists(rec["path"]),
                        "SHA 不一致时保留文件供核对")

    def test_request_id_traversal_refused(self):
        with self.assertRaises(STORE.DotError):
            CAP.store_capture(self.root, request_id="../escape", kind="reply",
                              text="x")

    def test_verify_matches_page_sha_after_normalization(self):
        page_sha = CAP.text_sha("line1\r\nline2")
        path = os.path.join(self.tmp.name, "reply.txt")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write("line1\r\nline2")
        with open(path, "r", encoding="utf-8", newline="") as handle:
            loaded = handle.read()
        self.assertEqual(CAP.text_sha(loaded), page_sha)

    def test_serve_receives_once_and_exits(self):
        import socket
        import time
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        result: dict = {}

        def run():
            import contextlib
            import io
            with contextlib.redirect_stdout(io.StringIO()):
                result.update(CAP.serve(self.root, port=port, max_captures=1,
                                        idle_timeout=20.0))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        data = urllib.parse.urlencode({
            "text": "回复正文\n第二段", "request_id": "DRQ-srv1",
            "kind": "reply"}).encode()
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/capture", data=data,
                timeout=10) as resp:
            payload = json.loads(resp.read().decode())
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive(), "达到捕获数后接收端必须退出")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result["reason"], "captured")
        self.assertTrue(os.path.exists(payload["path"]))
        self.assertEqual(payload["sha256"], STORE.sha256_file(payload["path"]))

    def test_cli_root_is_workspace_and_prune_reaches_ledger(self):
        """CLI `--root <ws>` 必须落到 `<ws>/.copilot-tasks/.dot`，不能写到仓库根。"""
        import contextlib
        import io
        request = BRIDGE.prepare(self.root, kind="CONSULT", dot_id=DOT,
                                 chat_id=CHAT, tab_id="7",
                                 message="测试消息", task_id="t3")["request"]
        request["state"] = "DISPOSED"
        request["disposed"] = {"disposition": "accepted"}
        BRIDGE.save_request(self.root, request)
        with contextlib.redirect_stdout(io.StringIO()):
            code = CAP.main(["--root", self.ws, "store",
                             "--request-id", request["request_id"],
                             "--kind", "sent", "--text",
                             request["message"]["text"]])
        self.assertEqual(code, 0)
        expected = os.path.join(self.ws, ".copilot-tasks", ".dot",
                                "bridge", "capture",
                                f"{request['request_id']}-sent.txt")
        self.assertTrue(os.path.exists(expected), expected)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "bridge")),
                         "不得写到工作区根的 bridge/")
        with contextlib.redirect_stdout(io.StringIO()):
            CAP.main(["--root", self.ws, "prune", "--apply"])
        self.assertFalse(os.path.exists(expected), "已 DISPOSED 且 SHA 一致的捕获应被清理")

    def test_store_is_idempotent_per_request_kind(self):
        """C13-4：同一请求同一类型重复捕获不产生第二份文件（重试不重复落盘）。"""
        first = CAP.store_capture(self.root, request_id="DRQ-x3", kind="sent",
                                  text="重试正文")
        second = CAP.store_capture(self.root, request_id="DRQ-x3", kind="sent",
                                   text="重试正文")
        self.assertEqual(first["path"], second["path"])
        self.assertEqual(first["sha256"], second["sha256"])
        names = os.listdir(CAP.capture_dir(self.root))
        self.assertEqual(names, ["DRQ-x3-sent.txt"])

    def test_prune_keeps_live_and_unverified(self):
        request = BRIDGE.prepare(self.root, kind="CONSULT", dot_id=DOT,
                                 chat_id=CHAT, tab_id="7",
                                 message="测试消息", task_id="t1")["request"]
        active = CAP.store_capture(self.root, request_id=request["request_id"],
                                   kind="sent", text=request["message"]["text"])
        self.assertTrue(os.path.exists(active["path"]))
        report = CAP.prune(self.root, apply=True)
        self.assertEqual(report["removed"], [])
        reasons = [row["reason"] for row in report["kept"]]
        self.assertTrue(any("DISPOSED" in text for text in reasons))

    def test_prune_removes_only_verified_disposed(self):
        request = BRIDGE.prepare(self.root, kind="CONSULT", dot_id=DOT,
                                 chat_id=CHAT, tab_id="7",
                                 message="测试消息", task_id="t2")["request"]
        request["state"] = "DISPOSED"
        request["disposed"] = {"disposition": "accepted"}
        BRIDGE.save_request(self.root, request)
        good = CAP.store_capture(self.root, request_id=request["request_id"],
                                 kind="sent", text=request["message"]["text"])
        stale = os.path.join(CAP.capture_dir(self.root),
                             f"{request['request_id']}-final.txt")
        with open(stale, "w", encoding="utf-8") as handle:
            handle.write("与台账不一致的旧副本")
        report = CAP.prune(self.root, apply=True)
        self.assertIn(good["path"], report["removed"])
        self.assertFalse(os.path.exists(good["path"]))
        self.assertTrue(os.path.exists(stale), "SHA 不一致/无摘要槽的文件必须保留")
        self.assertTrue(any("没有对应台账摘要" in row["reason"]
                            for row in report["kept"]))

    def test_prune_binds_digest_to_capture_kind(self):
        """REVIEW F2：同请求其他类型的 SHA 相同，也不能清掉无摘要槽的 final。"""
        request = BRIDGE.prepare(self.root, kind="CONSULT", dot_id=DOT,
                                 chat_id=CHAT, tab_id="7",
                                 message="测试消息", task_id="t4")["request"]
        request["state"] = "DISPOSED"
        request["disposed"] = {"disposition": "accepted"}
        request["reply"] = {"sha256": "a" * 64, "path": "/tmp/x", "length": 1}
        BRIDGE.save_request(self.root, request)
        final = os.path.join(CAP.capture_dir(self.root),
                             f"{request['request_id']}-final.txt")
        os.makedirs(os.path.dirname(final), exist_ok=True)
        with open(final, "w", encoding="utf-8") as handle:
            handle.write(request["message"]["text"])
        self.assertEqual(CAP.prune(self.root, apply=True)["removed"], [])
        self.assertTrue(os.path.exists(final), "final 没有台账摘要槽，必须保留")

        reply = CAP.store_capture(self.root, request_id=request["request_id"],
                                  kind="reply", text="x")
        report = CAP.prune(self.root, apply=True)
        self.assertNotIn(reply["path"], report["removed"],
                         "回执正文 SHA 与台账不符时必须保留")
        self.assertTrue(os.path.exists(reply["path"]))


if __name__ == "__main__":
    unittest.main()
