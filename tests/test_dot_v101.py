#!/usr/bin/env python3
"""v10.1 连接可靠性回归：会话重连、在途请求换标签重绑、SessionStart 索引。

覆盖：
* URL 会话身份解析只认 `chatgpt.com/dots/<dot_id>~<chat_id>`；
* `reconnect` 只在唯一匹配时改写 config.tab_id，0 个/多个匹配不猜；
* `rebind_request` 只换定位器：状态、许可、正文、dot/chat 身份都不变，
  错会话/错 profile/终态请求一律拒绝；
* 回执校验接受“经 URL 身份核验”的历史标签，未核验的仍按 wrong_tab 拒绝；
* `task_index` 缓存的只读投影与全量求值逐行一致，输入变化立即失效。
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
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import copilot_stop_guard as HOOK  # noqa: E402
import dot_bridge as BRIDGE  # noqa: E402
import dot_link as LINK  # noqa: E402
import dot_progress as PROGRESS  # noqa: E402
import dot_store as STORE  # noqa: E402
import governance as GOV  # noqa: E402
import task_index as INDEX  # noqa: E402

DOT_ID = "a" * 64
CHAT_ID = "b" * 32


def dot_url(dot_id: str = DOT_ID, chat_id: str = CHAT_ID) -> str:
    return f"https://chatgpt.com/dots/{dot_id}~{chat_id}"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        os.makedirs(os.path.join(self.ws, ".copilot-tasks"))
        self.root = STORE.dot_root(self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def configure(self, *, tab_id: str = "42") -> dict:
        return PROGRESS.configure(self.root, dot_id=DOT_ID, chat_id=CHAT_ID,
                                  display_name="Dot", tab_id=tab_id)


class ParseUrlTests(unittest.TestCase):
    def test_accepts_canonical_dot_url(self):
        self.assertEqual(LINK.parse_dot_url(dot_url()),
                         {"dot_id": DOT_ID, "chat_id": CHAT_ID})

    def test_accepts_trailing_slash_and_query(self):
        self.assertEqual(
            LINK.parse_dot_url(dot_url() + "/?model=auto"),
            {"dot_id": DOT_ID, "chat_id": CHAT_ID})

    def test_rejects_other_hosts_and_plain_chats(self):
        for url in ("https://example.com/dots/" + DOT_ID + "~" + CHAT_ID,
                    "https://chatgpt.com/c/abc",
                    "https://chatgpt.com/dots/" + DOT_ID,
                    "",
                    "not a url"):
            self.assertEqual(LINK.parse_dot_url(url), {}, url)


class ReconnectTests(Base):
    def test_unchanged_when_config_already_points_at_session_tab(self):
        self.configure(tab_id="42")
        out = LINK.reconnect(self.root, tabs=[{"tab_id": "42",
                                               "url": dot_url()}])
        self.assertEqual(out["status"], "unchanged")
        self.assertFalse(out["applied"])

    def test_rebinds_only_locator_and_keeps_identity(self):
        self.configure(tab_id="42")
        out = LINK.reconnect(self.root, tabs=[
            {"tab_id": "99", "url": dot_url()},
            {"tab_id": "7", "url": "https://chatgpt.com/c/other"},
        ], reason="tab closed")
        self.assertEqual(out["status"], "rebound")
        self.assertTrue(out["applied"])
        config = PROGRESS.load_config(self.root)
        self.assertEqual(config["tab_id"], "99")
        self.assertEqual(config["dot_id"], DOT_ID)
        self.assertEqual(config["chat_id"], CHAT_ID)
        self.assertEqual(config["link_history"][-1]["from_tab_id"], "42")
        self.assertEqual(config["link_history"][-1]["reason"], "tab closed")

    def test_not_found_does_not_touch_config(self):
        self.configure(tab_id="42")
        before = PROGRESS.load_config(self.root)
        out = LINK.reconnect(self.root, tabs=[
            {"tab_id": "5", "url": dot_url("c" * 64, "d" * 32)}])
        self.assertEqual(out["status"], "not_found")
        self.assertEqual(PROGRESS.load_config(self.root)["tab_id"],
                         before["tab_id"])

    def test_ambiguous_does_not_guess(self):
        self.configure(tab_id="42")
        out = LINK.reconnect(self.root, tabs=[
            {"tab_id": "1", "url": dot_url()},
            {"tab_id": "2", "url": dot_url()}])
        self.assertEqual(out["status"], "ambiguous")
        self.assertEqual(len(out["candidates"]), 2)
        self.assertEqual(PROGRESS.load_config(self.root)["tab_id"], "42")

    def test_dry_run_reports_without_writing(self):
        self.configure(tab_id="42")
        out = LINK.reconnect(self.root, tabs=[{"tab_id": "99",
                                               "url": dot_url()}],
                             apply=False)
        self.assertEqual(out["status"], "would_rebind")
        self.assertEqual(PROGRESS.load_config(self.root)["tab_id"], "42")

    def test_missing_identity_is_reported(self):
        out = LINK.reconnect(self.root, tabs=[{"tab_id": "99",
                                               "url": dot_url()}])
        self.assertEqual(out["status"], "identity_missing")

    def test_other_sessions_are_listed_not_matched(self):
        self.configure(tab_id="42")
        out = LINK.reconnect(self.root, tabs=[
            {"tab_id": "8", "url": dot_url("c" * 64, "d" * 32)},
            {"tab_id": "99", "url": dot_url()}])
        self.assertEqual(out["status"], "rebound")
        self.assertEqual(out["other_sessions"][0]["tab_id"], "8")


class RebindTests(Base):
    def setUp(self):
        super().setUp()
        self.configure(tab_id="42")
        payload = BRIDGE.prepare(
            self.root, kind="ASSIGN", dot_id=DOT_ID, chat_id=CHAT_ID,
            tab_id="42", message="请给出计划。", task_id="task-v101",
            request_id="DRQ-v101-rebind")
        self.request_id = payload["request"]["request_id"]

    def request(self) -> dict:
        return BRIDGE.load_request(self.root, self.request_id)

    def test_rebind_keeps_state_permit_message_and_identity(self):
        before = self.request()
        BRIDGE.consume_permit(self.root, self.request_id, "holder")
        consumed = self.request()
        self.assertEqual(consumed["single_send_permit"]["state"], "consumed")
        out = LINK.rebind_request(
            self.root, request_id=self.request_id, tab_id="99",
            observed_url=dot_url(), reason="tab closed")
        self.assertEqual(out["status"], "rebound")
        after = self.request()
        self.assertEqual(after["state"], "PREPARED")
        self.assertEqual(after["single_send_permit"]["state"], "consumed")
        self.assertEqual(after["single_send_permit"]["permit_id"],
                         consumed["single_send_permit"]["permit_id"])
        self.assertEqual(after["message"]["sha256"], before["message"]["sha256"])
        self.assertEqual(after["dot_identity"], before["dot_identity"])
        self.assertEqual(after["browser"]["tab_id"], "99")
        self.assertEqual(after["browser"]["tab_id_history"], ["42"])
        self.assertEqual(after["rebind_history"][-1]["from_tab_id"], "42")
        self.assertTrue(after["rebind_history"][-1]["identity_verified"])

    def test_rebind_rejects_other_conversation(self):
        with self.assertRaises(STORE.DotError):
            LINK.rebind_request(self.root, request_id=self.request_id,
                                tab_id="99",
                                observed_url=dot_url("c" * 64, "d" * 32))
        self.assertEqual(self.request()["browser"]["tab_id"], "42")

    def test_rebind_requires_parseable_url(self):
        with self.assertRaises(STORE.DotError):
            LINK.rebind_request(self.root, request_id=self.request_id,
                                tab_id="99",
                                observed_url="https://chatgpt.com/c/abc")
        self.assertEqual(self.request()["browser"]["tab_id"], "42")

    def test_rebind_rejects_profile_mismatch(self):
        with self.assertRaises(STORE.DotError):
            LINK.rebind_request(self.root, request_id=self.request_id,
                                tab_id="99", observed_url=dot_url(),
                                profile="other-profile")
        self.assertEqual(self.request()["browser"]["tab_id"], "42")

    def test_rebind_rejects_final_state(self):
        request = self.request()
        request["state"] = "DISPOSED"
        BRIDGE.save_request(self.root, request)
        with self.assertRaises(STORE.DotConflict):
            LINK.rebind_request(self.root, request_id=self.request_id,
                                tab_id="99", observed_url=dot_url())

    def test_same_tab_is_unchanged(self):
        out = LINK.rebind_request(self.root, request_id=self.request_id,
                                  tab_id="42", observed_url=dot_url())
        self.assertEqual(out["status"], "unchanged")
        self.assertFalse(self.request().get("rebind_history"))

    def test_identity_check_allows_only_verified_history(self):
        BRIDGE.consume_permit(self.root, self.request_id, "holder")
        LINK.rebind_request(self.root, request_id=self.request_id,
                            tab_id="99", observed_url=dot_url())
        request = self.request()
        allowed = BRIDGE.allowed_tab_ids(request)
        self.assertEqual(allowed, {"42", "99"})
        result = {"observed_dot_id": DOT_ID, "observed_chat_id": CHAT_ID,
                  "tab_id": "42", "profile": request["browser"]["profile"]}
        BRIDGE._identity_ok(request, result)  # 历史标签可读取回执
        with self.assertRaises(STORE.DotError):
            BRIDGE._identity_ok(request, dict(result, tab_id="7"))
        # 没有 identity_verified 标记的历史标签不算数
        request["rebind_history"][-1]["identity_verified"] = False
        with self.assertRaises(STORE.DotError):
            BRIDGE._identity_ok(request, result)

    def test_ingest_sent_from_new_tab_after_rebind(self):
        BRIDGE.consume_permit(self.root, self.request_id, "holder")
        out = LINK.rebind_request(self.root, request_id=self.request_id,
                                  tab_id="99", observed_url=dot_url())
        self.assertEqual(out["status"], "rebound")
        text = self.request()["message"]["text"]
        path = os.path.join(self.ws, "observed.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        payload = BRIDGE.ingest_result(self.root, result={
            "schema": BRIDGE.RESULT_SCHEMA,
            "request_id": self.request_id, "result_id": "RES-2",
            "state": "SENT",
            "observed_dot_id": DOT_ID, "observed_chat_id": CHAT_ID,
            "tab_id": "99", "profile": "google-chrome",
            "message": {"seen_self": True, "text_path": path},
        })
        self.assertEqual(payload["state"], "SENT")
        self.assertEqual(self.request()["sent_proof"]["level"], "strict")


class IndexTests(Base):
    def make_task(self, task_id: str, *, closed: bool = False) -> str:
        task_dir = os.path.join(self.ws, ".copilot-tasks", task_id)
        os.makedirs(task_dir, exist_ok=True)
        state_path = os.path.join(task_dir, "state.json")
        GOV.start_state(state_path, f"目标 {task_id}",
                        contract="## 边界\n- 只改本任务工作区",
                        criteria=[{"criterion_id": "C1",
                                   "description": "完成"}],
                        test_policy={"required": False}, workspace=self.ws,
                        task_id=task_id)
        state = GOV.load_state(state_path)
        if closed:
            state.setdefault("closure", {})["closed"] = True
            GOV.save_state(state_path, state)
        return state_path

    def collect(self, cache=None):
        return HOOK.collect(self.ws, session="", include_open=True,
                            include_pending=True, cache=cache)

    def test_cache_matches_full_evaluation(self):
        self.make_task("task-a")
        self.make_task("task-b", closed=True)
        plain_rows, plain_anomalies = self.collect()
        cache = INDEX.load(self.ws)
        cold_rows, cold_anomalies = self.collect(cache=cache)
        INDEX.save(self.ws, cache)
        warm_cache = INDEX.load(self.ws)
        warm_rows, warm_anomalies = self.collect(cache=warm_cache)
        self.assertEqual(plain_rows, cold_rows)
        self.assertEqual(plain_rows, warm_rows)
        self.assertEqual(plain_anomalies, warm_anomalies)

    def test_state_change_invalidates_entry(self):
        state_path = self.make_task("task-a")
        cache = INDEX.load(self.ws)
        first, _ = self.collect(cache=cache)
        INDEX.save(self.ws, cache)
        state = GOV.load_state(state_path)
        GOV.register_evidence(state, "E1", text="完成")
        GOV.record_criterion_state(state, "C1", "met", evidence_ids=["E1"])
        GOV.save_state(state_path, state)
        warm = INDEX.load(self.ws)
        after, _ = self.collect(cache=warm)
        self.assertNotEqual(first, after)

    def test_corrupt_index_falls_back(self):
        self.make_task("task-a")
        with open(INDEX.index_path(self.ws), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        cache = INDEX.load(self.ws)
        self.assertEqual(cache["tasks"], {})
        rows, anomalies = self.collect(cache=cache)
        plain, _ = self.collect()
        self.assertEqual(rows, plain)
        self.assertEqual(anomalies, [])

    def test_session_start_output_is_identical_and_writes_index(self):
        self.make_task("task-a")
        payload = json.dumps({"source": "startup", "session_id": "s-bench",
                              "cwd": self.ws})

        def run(script):
            return subprocess.run(
                [sys.executable, "-B", script, "session-start"],
                input=payload, capture_output=True, text=True,
                env={**os.environ, "COPILOT_COGNITION_AUTO": "off"})

        baseline = run(os.path.join(SCRIPTS, "copilot_stop_guard.py"))
        self.assertEqual(baseline.returncode, 0, baseline.stderr)
        second = run(os.path.join(SCRIPTS, "copilot_stop_guard.py"))
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(baseline.stdout, second.stdout)
        self.assertTrue(os.path.isfile(INDEX.index_path(self.ws)))

    def test_index_does_not_pollute_workspace_root(self):
        # 索引是运行时状态：必须落在已由 .gitignore 覆盖的 `.copilot-tasks/` 内，
        # 否则每次 SessionStart 都会在用户仓库根造一个未跟踪文件。
        self.make_task("task-a")
        payload = json.dumps({"source": "startup", "session_id": "s-bench",
                              "cwd": self.ws})
        out = subprocess.run(
            [sys.executable, "-B",
             os.path.join(SCRIPTS, "copilot_stop_guard.py"), "session-start"],
            input=payload, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(os.path.isfile(INDEX.index_path(self.ws)))
        self.assertTrue(INDEX.index_path(self.ws).startswith(
            os.path.join(self.ws, ".copilot-tasks") + os.sep))
        self.assertFalse(os.path.exists(
            os.path.join(self.ws, ".readonly-index.json")))


class CliTests(Base):
    def test_reconnect_cli_rebinds(self):
        self.configure(tab_id="42")
        out = subprocess.run(
            [sys.executable, "-B",
             os.path.join(SCRIPTS, "dot_control.py"), "--root", self.ws,
             "reconnect", "--tabs-json",
             json.dumps([{"tab_id": "99", "url": dot_url()}])],
            capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        payload = json.loads(out.stdout)
        self.assertEqual(payload["status"], "rebound")
        self.assertEqual(PROGRESS.load_config(self.root)["tab_id"], "99")


if __name__ == "__main__":
    unittest.main()
