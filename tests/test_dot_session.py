#!/usr/bin/env python3
"""v10.2 Dot 连接可靠性：会话发现、显式绑定、任务归属与连接核验。

覆盖：
* 发现只从标签 URL 解析身份，忽略非 Dot 标签，同一会话多标签判为歧义；
* 绑定必须显式确认、唯一匹配，其他工作区/其他任务的在用标签一律拒绝；
* 身份相同时的标签换绑允许，身份不同必须显式 --rebind；
* 工作区作用域：--root 与 --workspace 等价，冲突直接拒绝（v10.1 的 --root
  被 attach/config-show 静默丢弃，是跨工作区误绑通道）；
* attach 在身份为空时不再报 attached=true，并给出可执行的下一步；
* doctor 不再把“文件缺失”误判成 schema 错误，并检查身份与真实往返；
* 核验区分 local-precheck 与真实往返（DISPOSED + 已接受 + 有发送证明）。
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

import dot_bridge as BRIDGE  # noqa: E402
import dot_progress as PROGRESS  # noqa: E402
import dot_session as SESSION  # noqa: E402
import dot_store as STORE  # noqa: E402

SCRIPT = os.path.join(SCRIPTS, "dot_control.py")

DOT_A = "a" * 64
CHAT_1 = "1" * 32
CHAT_2 = "2" * 32


def dot_url(dot_id: str = DOT_A, chat_id: str = CHAT_1) -> str:
    return f"https://chatgpt.com/dots/{dot_id}~{chat_id}"


def run(ws: str, *args, cwd: str | None = None, timeout: float = 60.0):
    proc = subprocess.run(
        [sys.executable, "-B", SCRIPT, "--root", ws, *args],
        capture_output=True, text=True, timeout=timeout,
        cwd=cwd or ROOT)
    payload = {}
    if proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {"raw": proc.stdout}
    return proc.returncode, payload, proc.stderr


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = os.path.join(self.tmp.name, "ws")
        os.makedirs(os.path.join(self.ws, ".copilot-tasks"))
        self.root = STORE.dot_root(self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def configure(self, *, chat_id: str = CHAT_1, tab_id: str = "7",
                  auto_send: bool = False) -> dict:
        return PROGRESS.configure(self.root, dot_id=DOT_A, chat_id=chat_id,
                                  display_name="Dot", tab_id=tab_id,
                                  auto_send=auto_send)

    def active_request(self, *, tab_id="7", task_id="t-active",
                       chat_id: str = CHAT_1, state: str = "SENT") -> dict:
        request = BRIDGE.prepare(
            self.root, kind="CONSULT", dot_id=DOT_A, chat_id=chat_id,
            tab_id=tab_id, message="非敏感测试消息", task_id=task_id)["request"]
        request["state"] = state
        BRIDGE.save_request(self.root, request)
        return request

    def disposed_round_trip(self, *, tab_id="7") -> dict:
        request = BRIDGE.prepare(
            self.root, kind="CONSULT", dot_id=DOT_A, chat_id=CHAT_1,
            tab_id=tab_id, message="非敏感测试消息", task_id="t-rt")["request"]
        request["state"] = "DISPOSED"
        request["reply"] = {"sha256": "c" * 64, "length": 12}
        request["sent_proof"] = {"level": "rendered"}
        request["disposed"] = {"disposition": "accepted"}
        BRIDGE.save_request(self.root, request)
        return request


class DiscoverTests(Base):
    def test_groups_by_url_identity_and_ignores_non_dot_tabs(self):
        found = SESSION.discover(self.root, tabs=[
            {"tab_id": "1", "url": dot_url(), "title": "稳稳"},
            {"tab_id": "2", "url": "https://example.com/x"},
            {"tab_id": "3", "url": dot_url(chat_id=CHAT_2)},
        ])
        self.assertEqual(found["observed_tabs"], 3)
        self.assertEqual(found["ignored_tabs"], 1)
        self.assertEqual(found["dot_sessions"], 2)
        first = [item for item in found["sessions"]
                 if item["chat_id"] == CHAT_1][0]
        self.assertEqual(first["tab_ids"], ["1"])
        self.assertEqual(first["status"], "available")

    def test_same_session_in_two_tabs_is_ambiguous(self):
        found = SESSION.discover(self.root, tabs=[
            {"tab_id": "1", "url": dot_url()},
            {"tab_id": "2", "url": dot_url()},
        ])
        self.assertEqual(found["sessions"][0]["status"], "ambiguous")

    def test_bound_here_is_reported(self):
        self.configure(tab_id="7")
        found = SESSION.discover(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()}])
        self.assertTrue(found["sessions"][0]["bound_here"])
        self.assertEqual(found["sessions"][0]["status"], "bound_here")

    def test_active_request_marks_in_use_task(self):
        self.configure(tab_id="9")
        self.active_request(tab_id="7", task_id="t-other")
        found = SESSION.discover(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()}])
        self.assertEqual(found["sessions"][0]["status"], "in_use_task")

    def test_peer_workspace_claim_is_visible(self):
        peer = os.path.join(self.tmp.name, "peer")
        os.makedirs(os.path.join(peer, ".copilot-tasks"))
        peer_root = STORE.dot_root(peer)
        PROGRESS.configure(peer_root, dot_id=DOT_A, chat_id=CHAT_1,
                           tab_id="7")
        request = BRIDGE.prepare(
            peer_root, kind="CONSULT", dot_id=DOT_A, chat_id=CHAT_1,
            tab_id="7", message="非敏感测试消息", task_id="t-peer")["request"]
        request["state"] = "WAITING"
        BRIDGE.save_request(peer_root, request)
        found = SESSION.discover(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()}], peers=[peer_root])
        self.assertEqual(found["sessions"][0]["status"], "in_use_peer")


class BindTests(Base):
    def test_requires_explicit_confirm(self):
        tabs = [{"tab_id": "7", "url": dot_url()}]
        with self.assertRaises(STORE.DotError):
            SESSION.bind(self.root, tabs=tabs)
        # 未确认时不得写入任何身份。
        self.assertFalse(PROGRESS.config_identity(self.root)["dot_id"])

    def test_binds_identity_from_url_not_title(self):
        tabs = [{"tab_id": "7", "url": dot_url(), "title": "随便什么标题"}]
        result = SESSION.bind(self.root, tabs=tabs, confirm=True,
                              task_id="t1")
        self.assertEqual(result["status"], "bound")
        identity = PROGRESS.config_identity(self.root)
        self.assertEqual(identity["dot_id"], DOT_A)
        self.assertEqual(identity["chat_id"], CHAT_1)
        self.assertEqual(identity["tab_id"], "7")
        self.assertFalse(identity["auto_send"])
        config = PROGRESS.load_config(self.root)
        self.assertEqual(config["identity_source"], "observed-tab-url")
        self.assertEqual(config["link_history"][-1]["source"],
                         "observed-tab-url")
        binding = SESSION.load_binding(self.root, "t1")
        self.assertEqual((binding["dot_id"], binding["chat_id"]),
                         (DOT_A, CHAT_1))

    def test_multiple_sessions_require_explicit_selection(self):
        tabs = [{"tab_id": "7", "url": dot_url()},
                {"tab_id": "8", "url": dot_url(chat_id=CHAT_2)}]
        with self.assertRaises(STORE.DotError):
            SESSION.bind(self.root, tabs=tabs, confirm=True)
        result = SESSION.bind(self.root, tabs=tabs, confirm=True,
                              select=f"{DOT_A}~{CHAT_2}")
        self.assertEqual(result["session"]["chat_id"], CHAT_2)

    def test_tab_must_be_a_real_dot_session(self):
        tabs = [{"tab_id": "7", "url": "https://chatgpt.com/c/abc"}]
        with self.assertRaises(STORE.DotError):
            SESSION.bind(self.root, tabs=tabs, tab_id="7", confirm=True)

    def test_peer_resting_binding_does_not_block(self):
        # 本机只有一个 Dot 会话：其他工作区的静态绑定只是休息中的归属，
        # 不能永久独占标签（否则任何新工作区都绑不上同一个 Dot）。
        peer = os.path.join(self.tmp.name, "peer")
        os.makedirs(os.path.join(peer, ".copilot-tasks"))
        peer_root = STORE.dot_root(peer)
        PROGRESS.configure(peer_root, dot_id=DOT_A, chat_id=CHAT_1,
                           tab_id="7")
        result = SESSION.bind(
            self.root, tabs=[{"tab_id": "7", "url": dot_url()}],
            confirm=True, peers=[peer_root])
        self.assertEqual(result["status"], "bound")
        self.assertEqual(result["bound_elsewhere"], [peer])
        self.assertIn("静态绑定", result["detail"])

    def test_refuses_peer_active_request(self):
        peer = os.path.join(self.tmp.name, "peer")
        os.makedirs(os.path.join(peer, ".copilot-tasks"))
        peer_root = STORE.dot_root(peer)
        request = BRIDGE.prepare(
            peer_root, kind="CONSULT", dot_id=DOT_A, chat_id=CHAT_1,
            tab_id="7", message="非敏感测试消息", task_id="t-peer")["request"]
        request["state"] = "SENT"
        BRIDGE.save_request(peer_root, request)
        with self.assertRaises(STORE.DotConflict):
            SESSION.bind(self.root, tabs=[{"tab_id": "7", "url": dot_url()}],
                         confirm=True, peers=[peer_root])
        self.assertEqual(PROGRESS.config_identity(self.root)["dot_id"], "")

    def test_refuses_other_task_active_request(self):
        self.active_request(tab_id="7", task_id="t-other")
        with self.assertRaises(STORE.DotConflict):
            SESSION.bind(self.root, tabs=[{"tab_id": "7", "url": dot_url()}],
                         confirm=True, task_id="t-mine")

    def test_stale_claim_from_reused_tab_does_not_block(self):
        # 旧请求的定位器是这个标签，但身份已经不同：说明标签被复用。
        self.active_request(tab_id="7", task_id="t-old", chat_id=CHAT_2)
        result = SESSION.bind(self.root, tabs=[{"tab_id": "7", "url": dot_url()}],
                              confirm=True)
        self.assertEqual(result["status"], "bound")

    def test_same_identity_new_tab_recovers_without_rebind(self):
        # 标签被关闭后在同一会话里开新标签：身份未变，允许直接换绑。
        self.configure(chat_id=CHAT_1, tab_id="7")
        result = SESSION.bind(
            self.root, tabs=[{"tab_id": "9", "url": dot_url()}],
            confirm=True, tab_id="9", note="原标签已关闭")
        self.assertEqual(result["status"], "bound")
        identity = PROGRESS.config_identity(self.root)
        self.assertEqual(identity["tab_id"], "9")
        history = PROGRESS.load_config(self.root)["link_history"]
        self.assertEqual((history[-1]["from_tab_id"],
                          history[-1]["to_tab_id"]), ("7", "9"))

    def test_repeated_bind_is_idempotent(self):
        tabs = [{"tab_id": "7", "url": dot_url()}]
        first = SESSION.bind(self.root, tabs=tabs, confirm=True,
                             task_id="t1")
        self.assertTrue(first["applied"])
        again = SESSION.bind(self.root, tabs=tabs, confirm=True,
                             task_id="t1")
        self.assertEqual(again["status"], "already-bound")
        self.assertFalse(again["applied"])

    def test_switching_identity_requires_rebind(self):
        self.configure(chat_id=CHAT_1, tab_id="7")
        with self.assertRaises(STORE.DotConflict):
            SESSION.bind(self.root, tabs=[
                {"tab_id": "8", "url": dot_url(chat_id=CHAT_2)}],
                confirm=True)
        result = SESSION.bind(self.root, tabs=[
            {"tab_id": "8", "url": dot_url(chat_id=CHAT_2)}],
            confirm=True, rebind=True)
        self.assertEqual(result["session"]["chat_id"], CHAT_2)


class VerifyTests(Base):
    def test_identity_missing(self):
        out = SESSION.verify(self.root)
        self.assertEqual(out["status"], "identity-missing")
        self.assertTrue(out["next"])

    def test_tab_missing(self):
        self.configure(tab_id="")
        out = SESSION.verify(self.root)
        self.assertEqual(out["status"], "tab-missing")

    def test_tab_mismatch(self):
        self.configure(tab_id="7")
        out = SESSION.verify(self.root, tabs=[
            {"tab_id": "7", "url": dot_url(chat_id=CHAT_2)}])
        self.assertEqual(out["status"], "tab-mismatch")

    def test_unverified_without_round_trip(self):
        self.configure(tab_id="7")
        out = SESSION.verify(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()}])
        self.assertEqual(out["status"], "unverified")
        self.assertFalse(out["round_trip"]["verified"])

    def test_ready_only_with_real_round_trip(self):
        self.configure(tab_id="7")
        request = self.disposed_round_trip(tab_id="7")
        out = SESSION.verify(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()}])
        self.assertEqual(out["status"], "ready")
        self.assertEqual(out["round_trip"]["request_id"],
                         request["request_id"])
        self.assertEqual(out["round_trip"]["sent_proof"], "rendered")

    def test_claimed_only_is_not_round_trip(self):
        self.configure(tab_id="7")
        request = BRIDGE.prepare(
            self.root, kind="CONSULT", dot_id=DOT_A, chat_id=CHAT_1,
            tab_id="7", message="非敏感测试消息")["request"]
        request["state"] = "DISPOSED"
        request["reply"] = {"sha256": "d" * 64, "length": 3}
        request["sent_proof"] = {"level": "claimed"}
        request["disposed"] = {"disposition": "accepted"}
        BRIDGE.save_request(self.root, request)
        out = SESSION.verify(self.root, tabs=[
            {"tab_id": "7", "url": dot_url()}])
        self.assertEqual(out["status"], "unverified")


class ScopeTests(Base):
    """--root 与 --workspace 必须指向同一工作区（v10.2 修复）。"""

    def test_root_is_honored_for_config_show(self):
        self.configure(chat_id=CHAT_1, tab_id="7")
        other = os.path.join(self.tmp.name, "other")
        os.makedirs(os.path.join(other, ".copilot-tasks"))
        PROGRESS.configure(STORE.dot_root(other), dot_id=DOT_A,
                           chat_id=CHAT_2, tab_id="8")
        code, payload, err = run(self.ws, "config-show", cwd=other)
        self.assertEqual(code, 0, payload or err)
        self.assertEqual(payload["identity"]["chat_id"], CHAT_1)

    def test_conflicting_root_and_workspace_are_rejected(self):
        other = os.path.join(self.tmp.name, "other")
        os.makedirs(os.path.join(other, ".copilot-tasks"))
        code, payload, _ = run(self.ws, "config-show", "--workspace", other)
        self.assertEqual(code, 2, payload)
        self.assertIn("不同工作区", payload["error"])

    def test_attach_reports_identity_missing_instead_of_attached(self):
        code, payload, err = run(self.ws, "attach")
        self.assertEqual(code, 0, payload or err)
        self.assertFalse(payload["attached"])
        self.assertEqual(payload["status"], "identity-missing")
        self.assertTrue(any("discover" in item for item in payload["next"]))

    def test_attach_ready_after_bind_and_round_trip(self):
        tabs = [{"tab_id": "7", "url": dot_url()}]
        code, payload, err = run(
            self.ws, "bind-session", "--tabs-json", json.dumps(tabs),
            "--confirm")
        self.assertEqual(code, 0, payload or err)
        code, payload, err = run(self.ws, "attach")
        self.assertEqual(code, 0, payload or err)
        self.assertTrue(payload["attached"])
        self.assertEqual(payload["status"], "unverified")
        self.disposed_round_trip(tab_id="7")
        code, payload, err = run(self.ws, "attach")
        self.assertTrue(payload["attached"])
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["status"], "ready")


class DoctorTests(Base):
    def test_missing_registry_files_are_not_false_failures(self):
        code, payload, err = run(self.ws, "doctor")
        self.assertEqual(code, 0, payload or err)
        checks = {item["name"]: item for item in payload["checks"]}
        self.assertTrue(checks["legacy-v1"]["ok"], checks["legacy-v1"])
        self.assertTrue(checks["registry-v2"]["ok"], checks["registry-v2"])
        self.assertFalse(checks["identity"]["ok"])
        self.assertFalse(checks["round-trip"]["ok"])

    def test_fully_bound_workspace_passes(self):
        self.configure(tab_id="7")
        self.disposed_round_trip(tab_id="7")
        code, payload, err = run(self.ws, "doctor")
        self.assertEqual(code, 0, payload or err)
        checks = {item["name"]: item for item in payload["checks"]}
        self.assertTrue(checks["identity"]["ok"], checks["identity"])
        self.assertTrue(checks["round-trip"]["ok"], checks["round-trip"])
        self.assertTrue(payload["ok"], payload)


class SessionLockTests(Base):
    """跨工作区互斥（v10.2）：静态绑定可共存，发送前一刻必须整机互斥。

    本机只有一个 Dot 会话时，工作区内的在途请求与租约彼此不可见；整机锁按
    会话身份 + profile 分键，是“另一个工作区正在这个会话里发送”的唯一可见
    事实。这里覆盖：争用、失败方不写、释放后接管、写锁过期的人工接管条件、
    以及 CLI 发送门（bridge-permit）与关闭（bridge-close）的接线。
    """

    def setUp(self):
        super().setUp()
        self.lockdir = os.path.join(self.tmp.name, "machine-locks")
        self._old_lock_root = os.environ.get(SESSION.SESSION_LOCK_ENV)
        os.environ[SESSION.SESSION_LOCK_ENV] = self.lockdir
        self.peer_ws = os.path.join(self.tmp.name, "peer")
        os.makedirs(os.path.join(self.peer_ws, ".copilot-tasks"))
        self.peer_root = STORE.dot_root(self.peer_ws)

    def tearDown(self):
        if self._old_lock_root is None:
            os.environ.pop(SESSION.SESSION_LOCK_ENV, None)
        else:
            os.environ[SESSION.SESSION_LOCK_ENV] = self._old_lock_root
        super().tearDown()

    def lock(self, *, holder="h1", workspace=None, ttl_s=120.0, write=True,
             **kwargs):
        return SESSION.acquire_session_lock(
            (DOT_A, CHAT_1), "google-chrome",
            workspace=workspace or self.ws, holder=holder, ttl_s=ttl_s,
            write=write, **kwargs)

    def status(self):
        return SESSION.read_session_lock((DOT_A, CHAT_1), "google-chrome")

    def test_second_workspace_blocked_then_takes_over_after_release(self):
        self.lock(holder="h1", request_id="R1")
        self.assertTrue(self.status()["held"])
        self.assertEqual(self.status()["workspace"], self.ws)
        with self.assertRaises(STORE.DotConflict) as caught:
            self.lock(holder="h2", workspace=self.peer_ws)
        self.assertIn(self.ws, str(caught.exception))
        # 冲突方不写：锁仍属于 h1，peer 没有抢到任何东西。
        self.assertEqual(self.status()["holder"], "h1")
        SESSION.release_session_lock((DOT_A, CHAT_1), "google-chrome",
                                     holder="h1")
        taken = self.lock(holder="h2", workspace=self.peer_ws)
        self.assertEqual(taken["holder"], "h2")
        self.assertEqual(self.status()["workspace"], self.peer_ws)

    def test_expired_write_lock_needs_break_and_confirmation(self):
        self.lock(holder="h1", ttl_s=-5.0)
        with self.assertRaises(STORE.DotNeedsUser):
            self.lock(holder="h2", workspace=self.peer_ws)
        with self.assertRaises(STORE.DotNeedsUser):
            self.lock(holder="h2", workspace=self.peer_ws,
                      break_stale_write=True)
        taken = self.lock(holder="h2", workspace=self.peer_ws,
                          break_stale_write=True,
                          old_executor_confirmed_stopped=True)
        self.assertTrue(taken["preempted_stale_write"])
        self.assertEqual(taken["preempted_from"], "h1")

    def test_expired_read_lock_can_be_taken_over(self):
        self.lock(holder="h1", ttl_s=-5.0, write=False)
        taken = self.lock(holder="h2", workspace=self.peer_ws)
        self.assertEqual(taken["holder"], "h2")
        self.assertEqual(taken["preempted_from"], "h1")
        self.assertFalse(taken["preempted_stale_write"])

    def test_release_requires_matching_holder(self):
        self.lock(holder="h1")
        with self.assertRaises(STORE.DotConflict):
            SESSION.release_session_lock((DOT_A, CHAT_1), "google-chrome",
                                         holder="h2")
        out = SESSION.release_session_lock((DOT_A, CHAT_1), "google-chrome",
                                           holder="h1")
        self.assertTrue(out["released"])
        self.assertFalse(self.status()["held"])

    def permit_ready(self, root: str, *, task_id: str) -> dict:
        request = BRIDGE.prepare(
            root, kind="CONSULT", dot_id=DOT_A, chat_id=CHAT_1, tab_id="7",
            message="非敏感测试消息", task_id=task_id)["request"]
        BRIDGE.enable_foreground(root, request["request_id"])
        return request

    def cli(self, ws: str, *args):
        env = {**os.environ, SESSION.SESSION_LOCK_ENV: self.lockdir}
        proc = subprocess.run(
            [sys.executable, "-B", SCRIPT, "--root", ws, *args],
            capture_output=True, text=True, timeout=60, cwd=ROOT, env=env)
        payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return proc.returncode, payload, proc.stderr

    def test_bridge_permit_is_blocked_across_workspaces(self):
        own = self.permit_ready(self.root, task_id="t-own")
        peer = self.permit_ready(self.peer_root, task_id="t-peer")
        code, payload, err = self.cli(self.ws, "bridge-permit",
                                      "--id", own["request_id"],
                                      "--holder", "h1")
        self.assertEqual(code, 0, payload or err)
        self.assertEqual(payload["session_lock"]["workspace"], self.ws)
        self.assertEqual(payload["session_lock"]["request_id"],
                         own["request_id"])
        code, payload, err = self.cli(self.peer_ws, "bridge-permit",
                                      "--id", peer["request_id"],
                                      "--holder", "h2")
        self.assertEqual(code, 4, payload or err)
        self.assertIn(self.ws, json.dumps(payload, ensure_ascii=False))
        # 失败方没有任何写入：许可未消费、信封仍是 PREPARED、锁仍属 h1。
        stored = BRIDGE.load_request(self.peer_root, peer["request_id"])
        self.assertEqual(stored["state"], "PREPARED")
        self.assertEqual(stored["single_send_permit"]["state"], "unused")
        self.assertEqual(self.status()["holder"], "h1")

    def test_bridge_close_releases_the_machine_lock(self):
        request = self.permit_ready(self.root, task_id="t-own")
        code, payload, err = self.cli(self.ws, "bridge-permit",
                                      "--id", request["request_id"],
                                      "--holder", "h1")
        self.assertEqual(code, 0, payload or err)
        stored = BRIDGE.load_request(self.root, request["request_id"])
        stored["state"] = "RECEIVED"
        stored["reply"] = {"sha256": "c" * 64, "length": 12}
        BRIDGE.save_request(self.root, stored)
        code, payload, err = self.cli(self.ws, "bridge-close",
                                      "--id", request["request_id"],
                                      "--disposition", "accepted")
        self.assertEqual(code, 0, payload or err)
        self.assertTrue(payload["session_lock"]["released"],
                        payload["session_lock"])
        self.assertFalse(self.status()["held"])

    def test_rebind_keeps_permit_and_does_not_reissue(self):
        """在途标签恢复只换定位器：许可仍已消费、不重发、锁不动。"""
        import dot_link as LINK
        request = self.permit_ready(self.root, task_id="t-own")
        code, payload, err = self.cli(self.ws, "bridge-permit",
                                      "--id", request["request_id"],
                                      "--holder", "h1")
        self.assertEqual(code, 0, payload or err)
        before = BRIDGE.load_request(self.root, request["request_id"])
        LINK.rebind_request(self.root, request_id=request["request_id"],
                            tab_id="99", observed_url=dot_url())
        after = BRIDGE.load_request(self.root, request["request_id"])
        self.assertEqual(after["state"], before["state"])
        self.assertEqual(after["single_send_permit"],
                         before["single_send_permit"])
        self.assertEqual(after["message"]["sha256"],
                         before["message"]["sha256"])
        self.assertEqual(after["permit_reissues"], before["permit_reissues"])
        self.assertEqual(after["browser"]["tab_id"], "99")
        self.assertEqual(after["session_lock"], before["session_lock"])


if __name__ == "__main__":
    unittest.main()
