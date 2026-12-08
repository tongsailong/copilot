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
import dot_store as S  # noqa: E402

SCRIPT = os.path.join(SCRIPTS, "dot_control.py")


def run(ws: str, *args, timeout: float = 60.0):
    proc = subprocess.run(
        [sys.executable, "-B", SCRIPT, "--root", ws, *args],
        capture_output=True, text=True, timeout=timeout)
    payload = {}
    if proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {"raw": proc.stdout}
    return proc.returncode, payload, proc.stderr


def run_many(ws: str, argvs, timeout: float = 60.0):
    procs = [subprocess.Popen(
        [sys.executable, "-B", SCRIPT, "--root", ws, *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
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
