#!/usr/bin/env python3
"""dot_control CLI 回归：退出码、并发单次发送许可、租约竞争与断连恢复。

并发用例用**真实进程**同时抢同一个文件，避免只测到函数级锁的假并发；
断连用例只用本地故障注入（不连浏览器、不发消息）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import dot_bridge as B  # noqa: E402
import dot_control as C  # noqa: E402
import dot_store as S  # noqa: E402

SCRIPT = os.path.join(SCRIPTS, "dot_control.py")


def lock_env(ws: str) -> dict:
    """每个测试工作区自带整机会话锁目录（默认整机共享，测试之间不串）。"""
    return {"COPILOT_DOT_LOCK_ROOT": os.path.join(ws, ".test-session-locks")}


def run(ws: str, *args, timeout: float = 60.0):
    proc = subprocess.run(
        [sys.executable, "-B", SCRIPT, "--root", ws, *args],
        capture_output=True, text=True, timeout=timeout,
        env={**os.environ, **lock_env(ws)})
    payload = {}
    if proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {"raw": proc.stdout}
    return proc.returncode, payload, proc.stderr


def read_file(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def run_many(ws: str, argvs, timeout: float = 60.0):
    env = {**os.environ, **lock_env(ws)}
    procs = [subprocess.Popen(
        [sys.executable, "-B", SCRIPT, "--root", ws, *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        for args in argvs]
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=timeout)
        try:
            payload = json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            payload = {"raw": out}
        results.append((proc.returncode, payload, err))
    return results


class ControlBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        self.root = S.dot_root(self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, message="非敏感测试消息", **kwargs):
        return B.prepare(self.root, kind="CONSULT", dot_id="dot1",
                         chat_id="chat1", tab_id=42, message=message,
                         **kwargs)["request"]


class CliBasicsTests(ControlBase):
    def test_registry_roundtrip_via_cli(self):
        code, payload, _ = run(
            self.ws, "registry-create", "--objective", "长期竞品研究",
            "--dot-id", "dot1", "--chat-id", "chat1", "--state", "ASSIGNED")
        self.assertEqual(code, 0, payload)
        rid = payload["responsibility"]["responsibility_id"]
        code, payload, _ = run(self.ws, "registry-transition", "--id", rid,
                               "--op", "activate")
        self.assertEqual(code, 0, payload)
        code, payload, _ = run(self.ws, "registry-show", "--id", rid)
        self.assertEqual(payload["state"], "ACTIVE")
        code, payload, _ = run(self.ws, "registry-status")
        self.assertEqual(code, 0)
        self.assertEqual(payload["counts"].get("ACTIVE"), 1)

    def test_error_exit_codes(self):
        code, payload, _ = run(self.ws, "registry-show", "--id", "R-NOPE")
        self.assertEqual(code, 2, payload)
        request = self.prepare()
        code, payload, _ = run(self.ws, "bridge-permit", "--id",
                               request["request_id"], "--holder", "h1")
        self.assertEqual(code, 0, payload)
        code, payload, _ = run(self.ws, "bridge-permit", "--id",
                               request["request_id"], "--holder", "h2")
        self.assertEqual(code, 4, payload)
        self.assertIn("conflict", payload)

    def test_draft_only_permit_refused(self):
        request = self.prepare(policy="background-draft-only")
        code, payload, _ = run(self.ws, "bridge-permit", "--id",
                               request["request_id"], "--holder", "h1")
        self.assertEqual(code, 4, payload)


class ConcurrencyTests(ControlBase):
    def test_exactly_one_permit_winner(self):
        request = self.prepare()
        results = run_many(self.ws, [
            ("bridge-permit", "--id", request["request_id"],
             "--holder", f"h{index}") for index in range(8)])
        winners = [item for item in results if item[0] == 0]
        conflicts = [item for item in results if item[0] == 4]
        self.assertEqual(len(winners), 1,
                         [(code, payload) for code, payload, _ in results])
        self.assertEqual(len(conflicts), 7)
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")
        self.assertTrue(stored["write_in_flight"])

    def test_exactly_one_lease_holder(self):
        results = run_many(self.ws, [
            ("lease-acquire", "--profile", "google-chrome", "--tab-id", "42",
             "--holder", f"h{index}") for index in range(8)])
        winners = [item for item in results if item[0] == 0]
        self.assertEqual(len(winners), 1,
                         [(code, payload) for code, payload, _ in results])
        status = S.lease_status(self.root, "google-chrome", 42)
        self.assertEqual(status["lease"]["holder"],
                         winners[0][1]["holder"])

    def test_parallel_lease_readers_are_serialized_not_corrupted(self):
        S.acquire_lease(self.root, "google-chrome", 42, "owner", "test")
        with ThreadPoolExecutor(max_workers=6) as pool:
            files = list(pool.map(
                lambda _: S.lease_status(self.root, "google-chrome", 42),
                range(12)))
        self.assertTrue(all(item["lease"]["holder"] == "owner"
                            for item in files))
        self.assertFalse(any(item.get("corrupt") for item in files))


class SendUnknownTests(ControlBase):
    def sent_request(self):
        request = self.prepare()
        code, payload, _ = run(self.ws, "bridge-permit", "--id",
                               request["request_id"], "--holder", "h1")
        self.assertEqual(code, 0, payload)
        result = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request["request_id"],
            "result_id": "R1", "state": "SENT",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome",
            "message": {"sha256": request["message"]["sha256"],
                        "seen_self": True},
        }
        code, payload, _ = run(self.ws, "bridge-ingest",
                               "--result-json", json.dumps(result))
        self.assertEqual(code, 0, payload)
        return request

    def test_send_unknown_requires_screenshot(self):
        request = self.sent_request()
        payload = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request["request_id"],
            "result_id": "R2", "state": "SEND_UNKNOWN",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome",
            "reason": "no receipt",
        }
        code, out, _ = run(self.ws, "bridge-ingest",
                           "--result-json", json.dumps(payload))
        self.assertEqual(code, 2, out)
        self.assertEqual(B.show(self.root, request["request_id"])["state"],
                         "SENT")

    def test_reconcile_never_resends_via_cli(self):
        request = self.sent_request()
        payload = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request["request_id"],
            "result_id": "R2", "state": "SEND_UNKNOWN",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome",
            "reason": "no receipt",
            "evidence": {"screenshot": "/tmp/shot.png"},
        }
        code, out, _ = run(self.ws, "bridge-ingest",
                           "--result-json", json.dumps(payload))
        self.assertEqual(code, 0, out)
        code, out, _ = run(self.ws, "bridge-reconcile", "--id",
                           request["request_id"], "--verdict", "not_found")
        self.assertEqual(code, 0, out)
        self.assertFalse(out["resent"])
        self.assertEqual(out["state"], "NEEDS_USER")
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")

    def test_disconnect_platform_failure_is_retryable_but_never_auto_resent(
            self):
        request = self.sent_request()
        payload = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request["request_id"],
            "result_id": "R2", "state": "FAILED",
            "observed_dot_id": "dot1", "observed_chat_id": "chat1",
            "tab_id": "42", "profile": "google-chrome",
            "error": "browser disconnected: target closed",
        }
        code, out, _ = run(self.ws, "bridge-ingest",
                           "--result-json", json.dumps(payload))
        self.assertEqual(code, 0, out)
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["state"], "FAILED")
        self.assertEqual(stored["error_class"], "PLATFORM")
        self.assertTrue(stored["retryable"])
        # 失败不会把单次发送许可复位；已消费许可的暂停信封恢复后只能进入
        # SEND_UNKNOWN（是否已送达未知，只能对账），既不回到 PREPARED，
        # 也不会自动重发。
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")
        code, out, _ = run(self.ws, "bridge-pause", "--id",
                           request["request_id"])
        self.assertEqual(code, 0, out)
        code, out, _ = run(self.ws, "bridge-resume", "--id",
                           request["request_id"])
        self.assertEqual(code, 0, out)
        self.assertEqual(out["state"], "SEND_UNKNOWN")
        self.assertEqual(out["basis"]["reason"], "permit_consumed")
        self.assertNotEqual(out["state"], "PREPARED")
        self.assertEqual(B.show(self.root, request["request_id"])["state"],
                         "SEND_UNKNOWN")

    def test_stale_write_takeover_needs_explicit_break_via_cli(self):
        request = self.prepare()
        run(self.ws, "bridge-permit", "--id", request["request_id"],
            "--holder", "h1")
        S.acquire_lease(self.root, "google-chrome", 42, "A", "test",
                        ttl_s=-1.0, write=True)
        code, out, _ = run(self.ws, "lease-acquire", "--profile",
                           "google-chrome", "--tab-id", "42",
                           "--holder", "B", "--write")
        self.assertEqual(code, 3, out)
        code, out, _ = run(self.ws, "lease-acquire", "--profile",
                           "google-chrome", "--tab-id", "42",
                           "--holder", "B", "--write",
                           "--break-stale-write")
        self.assertEqual(code, 3, out)
        code, out, _ = run(self.ws, "lease-acquire", "--profile",
                           "google-chrome", "--tab-id", "42",
                           "--holder", "B", "--write",
                           "--break-stale-write",
                           "--old-executor-confirmed-stopped")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["preempted_stale_write"])


class StatusTests(ControlBase):
    def test_status_and_doctor_are_read_only(self):
        self.prepare()
        before = sorted(os.listdir(self.root))
        code, out, _ = run(self.ws, "status")
        self.assertEqual(code, 0, out)
        code, out, _ = run(self.ws, "doctor")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(os.listdir(self.root)), before)


if __name__ == "__main__":
    unittest.main()


class AttachTests(ControlBase):
    """热连接入口（v10.0）：一次调用给出身份、会话与活动请求。

    身份每次都从 config.json 重读；热缓存只记录上次连接事实，不是凭证。
    """

    def configure(self, tab="42"):
        code, payload, err = run(self.ws, "configure", "--workspace", self.ws,
                                 "--dot-id", "dot1", "--chat-id", "chat1",
                                 "--tab-id", tab)
        self.assertEqual(code, 0, payload or err)
        return payload

    def attach(self, *extra):
        code, payload, err = run(self.ws, "attach", "--workspace", self.ws, *extra)
        self.assertEqual(code, 0, payload or err)
        return payload

    def test_attach_reports_identity_and_warms_cache(self):
        self.configure()
        first = self.attach()
        self.assertTrue(first["attached"])
        self.assertEqual(first["identity"]["dot_id"], "dot1")
        self.assertEqual(first["identity"]["identity_source"], "config.json")
        self.assertEqual(first["warm"]["state"], "absent")
        # 只是本地预检：不宣告浏览器已连接或已复用（v10.0 REVIEW F4）。
        self.assertEqual(first["connection"], "local-precheck")
        self.assertFalse(first["browser_verified"])
        self.assertTrue(first["warm"]["written"])
        self.assertFalse(first["cost"]["browser"])
        self.assertEqual(first["cost"]["model_calls"], 0)
        second = self.attach()
        self.assertEqual(second["warm"]["state"], "ok")
        self.assertEqual(second["warm"]["attach_count"], 2)

    def test_identity_is_reread_every_time(self):
        self.configure("42")
        self.attach()
        self.configure("77")
        payload = self.attach()
        self.assertEqual(payload["identity"]["tab_id"], "77")
        self.assertTrue(payload["warm"]["identity_changed"])

    def test_corrupt_cache_does_not_block_attach(self):
        self.configure()
        cache = os.path.join(self.root, "session.json")
        with open(cache, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        payload = self.attach()
        self.assertTrue(payload["attached"])
        self.assertEqual(payload["warm"]["state"], "corrupt")
        # 损坏缓存被重建为可用缓存。
        with open(cache, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["schema"], "copilot-dot-session/v1")

    def test_active_requests_are_limited_but_counted(self):
        self.configure()
        for index in range(3):
            self.prepare(message=f"请求 {index}")
        payload = self.attach("--max-active", "2")
        self.assertEqual(payload["active_count"], 3)
        self.assertEqual(len(payload["active_requests"]), 2)

    def test_attach_does_not_materialize_cognition(self):
        import governance as G
        self.configure()
        task_dir = os.path.join(self.ws, ".copilot-tasks", "t1")
        os.makedirs(task_dir, exist_ok=True)
        path = os.path.join(task_dir, "state.json")
        G.start_state(path, goal="连接入口不触发认知", contract="## 完成条件\n- 完成\n",
                      test_policy={"required": False}, workspace=self.ws,
                      cognition_policy="advise")
        before = read_file(path)
        payload = self.attach("--task-id", "t1", "--state", path)
        self.assertEqual(payload["task"]["task_id"], G.load_state(path)["task_id"])
        self.assertFalse(payload["task"]["closed"])
        self.assertEqual(read_file(path), before, "连接入口不得改写任务状态")
        self.assertEqual(payload["cost"]["model_calls"], 0)


class BridgeOpenCloseTests(ControlBase):
    def open_request(self, message="请确认收到。", request_id=""):
        args = ["bridge-open", "--kind", "CONSULT", "--dot-id", "dot1",
                "--chat-id", "chat1", "--tab-id", "42",
                "--message", message, "--section", "结论"]
        if request_id:
            args += ["--request-id", request_id]
        code, payload, err = run(self.ws, *args)
        self.assertEqual(code, 0, payload or err)
        return payload

    def result(self, request, state, *, result_id="R", **extra):
        payload = {
            "schema": B.RESULT_SCHEMA,
            "request_id": request["request_id"],
            "result_id": result_id,
            "observed_dot_id": "dot1",
            "observed_chat_id": "chat1",
            "tab_id": "42",
            "profile": "google-chrome",
            "state": state,
        }
        payload.update(extra)
        return payload

    def test_open_prepares_without_consuming_permit(self):
        payload = self.open_request(request_id="DRQ-TEST-OPEN-1")
        request = payload["request"]
        self.assertEqual(request["state"], "PREPARED")
        self.assertEqual(payload["send_checklist"]["permit_state"], "unused")
        self.assertEqual(payload["send_checklist"]["request_id"],
                         request["request_id"])
        code, _, _ = run(self.ws, "bridge-permit", "--id", request["request_id"],
                         "--holder", "h1")
        self.assertEqual(code, 0)
        self.assertEqual(B.show(self.root, request["request_id"])
                         ["single_send_permit"]["state"], "consumed")

    def test_checklist_marks_prepare_only_and_flags_render_hazards(self):
        payload = self.open_request(
            message="见 scripts/*.py 与 tests/*.py", request_id="DRQ-TEST-OPEN-3")
        checklist = payload["send_checklist"]
        self.assertEqual(checklist["mode"], "prepare-only")
        self.assertIn("未许可、未发送", checklist["notice"])
        self.assertEqual(checklist["render_hazards"], ["*.py 与 tests/*"])
        # 顺序安全：消耗许可必须排在正文核对之后。
        steps = checklist["before_click"]
        self.assertTrue(any("正文" in step for step in steps))
        self.assertTrue(any("bridge-permit" in step for step in steps))
        self.assertGreater(
            [i for i, step in enumerate(steps) if "bridge-permit" in step][0],
            [i for i, step in enumerate(steps) if "正文" in step][0])

    def test_close_refuses_before_received(self):
        payload = self.open_request(request_id="DRQ-TEST-OPEN-2")
        run(self.ws, "bridge-permit", "--id", payload["request"]["request_id"],
            "--holder", "h1")
        code, refused, _ = run(self.ws, "bridge-close", "--id",
                               payload["request"]["request_id"],
                               "--disposition", "accepted")
        self.assertNotEqual(code, 0)
        self.assertTrue(refused.get("error") or refused.get("conflict"))
        # 许可已消耗（不可复位），但状态不会因许可而推进：仍是 PREPARED。
        stored = B.show(self.root, payload["request"]["request_id"])
        self.assertEqual(stored["state"], "PREPARED")
        self.assertEqual(stored["single_send_permit"]["state"], "consumed")

    def test_close_records_and_disposes_in_one_call(self):
        payload = self.open_request(request_id="DRQ-TEST-OPEN-3")
        request = payload["request"]
        run(self.ws, "bridge-permit", "--id", request["request_id"], "--holder", "h1")
        B.ingest_result(self.root, result=self.result(
            request, "SENT", result_id="R1",
            message={"sha256": request["message"]["sha256"], "seen_self": True}))
        B.ingest_result(self.root, result=self.result(
            request, "WAITING", result_id="R2"))
        reply = os.path.join(self.tmp.name, "reply.txt")
        text = f"{request['message']['marker']}\n结论：已核对。\n"
        with open(reply, "w", encoding="utf-8") as fh:
            fh.write(text)
        import hashlib
        with open(reply, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        B.ingest_result(self.root, result=self.result(
            request, "RECEIVED", result_id="R3",
            reply={"text_path": reply, "sha256": digest,
                   "length": len(text),
                   "stability": {"reads": 5, "window_s": 40, "stable": True,
                                 "stop_control_absent": True,
                                 "typing_absent": True},
                   "marker_match": True},
            sections_expected=[],
            end_marker=""))
        code, payload, err = run(self.ws, "bridge-close", "--id",
                                 request["request_id"],
                                 "--disposition", "accepted", "--note", "已核对")
        self.assertEqual(code, 0, payload or err)
        self.assertEqual(payload["state"], "DISPOSED")
        self.assertEqual(payload["recorded"]["disposition"], "accepted")
        self.assertEqual(payload["disposed"]["disposition"], "accepted")
        stored = B.show(self.root, request["request_id"])
        self.assertEqual(stored["state"], "DISPOSED")
        self.assertEqual(stored["disposed"]["disposition"], "accepted")
        self.assertTrue(stored["recorded"]["at"])


class BridgeListAndBatchTests(ControlBase):
    def test_list_is_compact_by_default(self):
        self.prepare(message="这是一段很长的正文 " * 20)
        code, payload, _ = run(self.ws, "bridge-list")
        self.assertEqual(code, 0)
        self.assertEqual(payload["count"], 1)
        row = payload["requests"][0]
        self.assertNotIn("message", row)
        self.assertEqual(row["permit"], "unused")
        code, full, _ = run(self.ws, "bridge-list", "--full")
        self.assertIn("message", full["requests"][0])
        self.assertGreater(len(full["requests"][0]["message"]["text"]), 100)

    def test_batch_ingest_applies_in_order_and_stops_on_rejection(self):
        request = self.prepare()
        run(self.ws, "bridge-permit", "--id", request["request_id"], "--holder", "h1")
        good = os.path.join(self.tmp.name, "sent.json")
        with open(good, "w", encoding="utf-8") as fh:
            json.dump({"schema": B.RESULT_SCHEMA,
                       "request_id": request["request_id"], "result_id": "R1",
                       "observed_dot_id": "dot1", "observed_chat_id": "chat1",
                       "tab_id": "42", "profile": "google-chrome",
                       "state": "SENT",
                       "message": {"sha256": request["message"]["sha256"],
                                   "seen_self": True}}, fh)
        bad = os.path.join(self.tmp.name, "wrong-dot.json")
        with open(bad, "w", encoding="utf-8") as fh:
            json.dump({"schema": B.RESULT_SCHEMA,
                       "request_id": request["request_id"], "result_id": "R2",
                       "observed_dot_id": "other", "observed_chat_id": "chat1",
                       "tab_id": "42", "profile": "google-chrome",
                       "state": "WAITING"}, fh)
        code, payload, err = run(self.ws, "bridge-ingest",
                                 "--result-file", good, "--result-file", bad)
        self.assertNotEqual(code, 0)
        self.assertIn("error", payload)
        # 非事务批处理：报出已入账文件与失败位置，而不是笼统失败（REVIEW F10）。
        self.assertIn("此前已入账", payload["error"])
        self.assertIn("sent.json", payload["error"])
        # 第一个已生效，第二个被拒：状态停在 SENT，没有跨步套用。
        self.assertEqual(B.show(self.root, request["request_id"])["state"], "SENT")

    def test_compact_request_keeps_full_reply_sha(self):
        request = self.prepare()
        request["reply"] = {"sha256": "c" * 64, "length": 3}
        row = C._compact_request(request)
        # 截断摘要不能当完整性依据（REVIEW F11）。
        self.assertEqual(row["reply_sha256"], "c" * 64)
