#!/usr/bin/env python3
"""v9.28 自动接管、责任/活动账本、Dispatcher 与 GitHub 交付步骤机回归。

覆盖 C1–C14 的可自动化部分：配置驱动自动初始化、PASS 自动交接与完整上下文、
责任幂等 upsert、活动事件去重、BLOCKED 分类、巡检推进、交付十二步的授权门禁、
Head/CI/合并/远端核验、分支清理安全、交付包与 ChatGPT 回传能力标注。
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

import dot_bridge as D_BRIDGE  # noqa: E402
import dot_events as EV  # noqa: E402
import dot_delivery as D  # noqa: E402
import dot_progress as P  # noqa: E402
import dot_registry as REG  # noqa: E402
import dot_store as S  # noqa: E402
import governance as G  # noqa: E402

TASK_ID = "task-v928"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        self.git("init", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "tester")
        with open(os.path.join(self.ws, "README.md"), "w",
                  encoding="utf-8") as fh:
            fh.write("init\n")
        self.git("add", "--", "README.md")
        self.git("commit", "-m", "init")
        self.task_dir = os.path.join(self.ws, ".copilot-tasks", TASK_ID)
        os.makedirs(self.task_dir)
        self.state_path = os.path.join(self.task_dir, "state.json")
        self.root = S.dot_root(self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args: str) -> str:
        proc = subprocess.run(["git", "-C", self.ws, *args],
                              capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        return proc.stdout

    def make_state(self, *, met: bool = False, task_id: str = TASK_ID) -> str:
        G.start_state(
            self.state_path, "测试目标：Dot 自动接管与交付协议",
            contract="## 边界\n- 只改本任务工作区\n- 不执行未授权 Git 操作",
            criteria=[{"criterion_id": "C1", "description": "完成实现"},
                      {"criterion_id": "C2", "description": "通过测试"}],
            test_policy={"required": False}, workspace=self.ws,
            task_id=task_id,
            intent="用户要求 Dot 执行最终 POST_PASS_REVIEW 独立复核")
        state = G.load_state(self.state_path)
        G.register_evidence(state, "E1", text="实现完成")
        if met:
            for cid in ("C1", "C2"):
                G.record_criterion_state(state, cid, "met",
                                         evidence_ids=["E1"])
        G.save_state(self.state_path, state)
        return self.state_path

    def configure_dot(self):
        return P.configure(self.root, dot_id="dot1", chat_id="chat1",
                           display_name="Dot", tab_id="42", auto_loop=True)


class AutoLoopTests(Base):
    def test_configure_then_advance_auto_initializes(self):
        self.make_state()
        self.configure_dot()
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "request_created")
        loop = P.load_progress(self.root, TASK_ID)
        self.assertIsNotNone(loop)
        self.assertEqual(loop["dot_identity"]["dot_id"], "dot1")
        self.assertEqual(loop["browser"]["tab_id"], "42")

    def test_without_config_advance_still_refuses(self):
        self.make_state()
        with self.assertRaises(S.DotError):
            P.progress_advance(self.root, state_path=self.state_path)

    def test_pass_auto_creates_post_pass_with_full_context(self):
        self.make_state(met=True)
        self.configure_dot()
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(result["action"], "request_created")
        request = D_BRIDGE.load_request(self.root, result["request_id"])
        self.assertEqual(request["kind"], "POST_PASS_REVIEW")
        body = request["message"]["body"]
        for token in ("task_id", "iteration_id", "original_objective",
                      "current_status", "completion_conditions",
                      "completed_conditions", "pending_conditions", "must_do",
                      "project_repo", "zcode_report", "evidence_index",
                      "closure_readiness", "known_constraints",
                      "authorization_scope", "next_action", "requested_output"):
            self.assertIn(token, body)
        self.assertIn("[COPILOT-POST-PASS-END:" + TASK_ID + "]", body)

    def test_repeat_pass_does_not_duplicate_post_pass_or_responsibility(self):
        self.make_state(met=True)
        self.configure_dot()
        first = P.progress_advance(self.root, state_path=self.state_path)
        second = P.progress_advance(self.root, state_path=self.state_path)
        self.assertEqual(first["request_id"], second["request_id"])
        self.assertEqual(len(D_BRIDGE.list_requests(self.root)), 1)
        items = [item for item in REG.load(self.root)["responsibilities"]
                 if (item.get("task_ref") or {}).get("source_task_id") == TASK_ID]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["state"], "UPDATE_READY")

    def test_partial_responsibility_active_and_events_recorded(self):
        self.make_state()
        self.configure_dot()
        P.progress_advance(self.root, state_path=self.state_path)
        item = REG.find_by_task(self.root, TASK_ID)
        self.assertEqual(item["state"], "ACTIVE")
        ref = item["task_ref"]
        for key in ("source_task_id", "task_name", "goal",
                    "completion_conditions", "phase", "stage", "next_step",
                    "roles", "authorization_scope", "dependencies", "blockers",
                    "evidence_index", "last_activity", "updated_at",
                    "final_delivery"):
            self.assertIn(key, ref)
        types = [row["event_type"] for row in EV.list_events(self.root,
                                                             task_id=TASK_ID)]
        self.assertIn("RESPONSIBILITY_CREATED", types)
        self.assertIn("GUIDANCE_ISSUED", types)

    def test_event_ledger_dedupes_same_key(self):
        first = EV.append_event(self.root, "GUIDANCE_ISSUED", task_id=TASK_ID,
                                key="K1", result="PREPARED")
        second = EV.append_event(self.root, "GUIDANCE_ISSUED", task_id=TASK_ID,
                                 key="K1", result="PREPARED")
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(len(EV.list_events(self.root, task_id=TASK_ID)), 1)

    def test_event_ledger_key_dedupes_across_state_evolution(self):
        """同一事实的状态演化不产生新的同类事件（C5 幂等）。"""
        first = EV.append_event(
            self.root, "POST_PASS_REVIEW_STARTED", task_id=TASK_ID, key="REQ1",
            result="requested", detail="PASS 后审查已启动：REQ1；digest=abc")
        second = EV.append_event(
            self.root, "POST_PASS_REVIEW_STARTED", task_id=TASK_ID, key="REQ1",
            result="PREPARED", detail="POST_PASS_REVIEW_STARTED：POST_PASS_REVIEW 请求 REQ1")
        third = EV.append_event(
            self.root, "POST_PASS_REVIEW_STARTED", task_id=TASK_ID, key="REQ2",
            result="PREPARED", detail="另一个请求")
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertTrue(third["created"])
        rows = EV.list_events(self.root, task_id=TASK_ID)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["key"], "REQ1")

    def test_unknown_event_type_rejected(self):
        with self.assertRaises(S.DotError):
            EV.append_event(self.root, "MADE_UP", task_id=TASK_ID)

    def test_closed_task_loop_not_auto_created(self):
        self.make_state(met=True)
        self.configure_dot()
        state = G.load_state(self.state_path)
        state["closure"] = {"closed": True, "verdict": "pass"}
        G.save_state(self.state_path, state)
        enabled = P.loop_enabled_for_state(G.load_state(self.state_path))
        self.assertFalse(enabled)

    def test_registry_records_dot_identity(self):
        self.make_state()
        self.configure_dot()
        P.progress_advance(self.root, state_path=self.state_path)
        registry = REG.load(self.root)
        self.assertEqual(registry["dot_identity"]["dot_id"], "dot1")
        self.assertEqual(registry["dot_identity"]["chat_id"], "chat1")
        item = REG.find_by_task(self.root, TASK_ID)
        self.assertEqual(item["dot_id"], "dot1")
        self.assertEqual(item["dot_chat_id"], "chat1")


class BlockedTests(Base):
    def test_blocked_classified_and_event_recorded(self):
        self.make_state()
        self.configure_dot()
        G.add_block(self.state_path, reason="需要用户授权 push 到远端仓库",
                    needs="用户授权 push")
        result = P.progress_advance(self.root, state_path=self.state_path)
        self.assertIn(result["action"], ("blocked", "blocked_unchanged"))
        self.assertEqual(result["block_category"], "authorization")
        events = EV.list_events(self.root, task_id=TASK_ID,
                                event_type="BLOCKED")
        self.assertEqual(len(events), 1)
        self.assertIn("authorization", events[0]["detail"])
        item = REG.find_by_task(self.root, TASK_ID)
        self.assertEqual(item["state"], "WAITING")


class DispatchTests(Base):
    def test_dispatch_advances_enabled_task_only(self):
        self.make_state()
        self.configure_dot()
        # 已收口任务不推进（历史只读）
        other_dir = os.path.join(self.ws, ".copilot-tasks", "other-task")
        os.makedirs(other_dir)
        other = os.path.join(other_dir, "state.json")
        G.start_state(other, "另一个任务", contract="## 边界\n- 无",
                      criteria=[{"criterion_id": "C1", "description": "x"}],
                      test_policy={"required": False}, workspace=self.ws,
                      task_id="other-task")
        closed_state = G.load_state(other)
        closed_state["closure"] = {"closed": True, "verdict": "pass"}
        G.save_state(other, closed_state)
        result = P.progress_dispatch(self.root, workspace=self.ws)
        by_task = {row["task_id"]: row for row in result["rows"]}
        self.assertEqual(by_task[TASK_ID]["action"], "request_created")
        self.assertTrue(by_task[TASK_ID]["needs_send"])
        self.assertEqual(by_task["other-task"]["action"], "skipped")
        # 幂等：再次巡检不会新建第二个请求
        again = P.progress_dispatch(self.root, workspace=self.ws)
        self.assertEqual(again["needs_send"][0]["request_id"],
                         result["needs_send"][0]["request_id"])
        self.assertEqual(len(D_BRIDGE.list_requests(self.root)), 1)

    def test_dispatch_reports_cross_session_next_step(self):
        self.make_state()
        self.configure_dot()
        P.progress_dispatch(self.root, workspace=self.ws)
        result = P.progress_dispatch(self.root, workspace=self.ws)
        row = next(item for item in result["rows"]
                   if item["task_id"] == TASK_ID)
        self.assertTrue(row["responsibility_id"].startswith("DRT-"))
        self.assertTrue(row["next_step"])


class FakeAdapter:
    """测试替身：只在内存里模拟远端，不访问网络。"""

    def __init__(self, *, head="commit1", ci="PASSED", pr_head=None,
                 mergeable=True, merge_ok=True, remote_ok=True,
                 already_merged=False, merge_commit="merge1"):
        self.calls = []
        self.head = head
        self.ci = ci
        self.pr_head_sha = pr_head or head
        self.mergeable = mergeable
        self.merge_ok = merge_ok
        self.remote_ok = remote_ok
        self.already_merged = already_merged
        self.merge_commit = merge_commit

    def preflight(self, ledger):
        self.calls.append("preflight")
        return {"ok": True, "head": self.head, "branch": "feat-x",
                "dirty": 0}

    def commit(self, ledger):
        self.calls.append("commit")
        return {"sha": self.head, "files": ledger.get("files") or []}

    def push(self, ledger):
        self.calls.append("push")
        return {"ok": True, "remote_sha": self.head}

    def create_pr(self, ledger):
        self.calls.append("create_pr")
        return {"number": 7, "url": "https://example.test/pr/7",
                "head_sha": self.pr_head_sha}

    def ci_status(self, ledger, number):
        self.calls.append("ci")
        return {"state": self.ci, "checks": [{"name": "test", "state": self.ci}]}

    def pr_head(self, ledger, number):
        self.calls.append("pr_head")
        return {"head_sha": self.pr_head_sha}

    def mergeability(self, ledger, number):
        self.calls.append("mergeability")
        return {"mergeable": self.mergeable, "conflicts": not self.mergeable}

    def merge(self, ledger, number, method):
        self.calls.append("merge")
        return ({"merged": True, "merge_commit": self.merge_commit}
                if self.merge_ok else {"merged": False, "reason": "conflict"})

    def pr_merged(self, ledger, number):
        self.calls.append("pr_merged")
        return {"merged": self.already_merged,
                "merge_commit": self.merge_commit if self.already_merged else "",
                "state": "MERGED" if self.already_merged else "OPEN"}

    def remote_state(self, ledger):
        self.calls.append("remote_state")
        return {"ok": self.remote_ok,
                "target_head": "merge1" if self.remote_ok else "other"}

    def cleanup(self, ledger):
        self.calls.append("cleanup")
        return {"branches": [{"branch": "feat-x", "scope": "local",
                              "state": "DELETED"},
                             {"branch": "feat-x", "scope": "remote",
                              "state": "DELETED"}]}


class DeliveryHelpers:
    def make_plan(self, adapter=None, acceptance=None):
        result = D.plan(
            self.root, task_id=TASK_ID, workspace=self.ws, repo="org/repo",
            target_branch="main", feature_branch="feat-x",
            files=["README.md"], candidate=acceptance or {"git_head": "commit1"})
        self.assertTrue(result["created"])
        return result["ledger"]

    def authorize_all(self, ledger):
        for action in ("commit", "push", "pr", "merge", "delete_branch"):
            D.authorize(self.root, task_id=TASK_ID, action=action,
                        by="user", note="用户授权：隔离测试仓库交付演练")

    def run_steps(self, adapter, steps, acceptance=None):
        out = []
        for step in steps:
            out.append(D.execute(self.root, task_id=TASK_ID, step=step,
                                 adapter=adapter, acceptance=acceptance))
        return out


class DeliveryTests(DeliveryHelpers, Base):

    def test_merge_reconciles_external_success_without_remerge(self):
        """外部已合并、本地未落账：只读核对后记 DONE，绝不重复合并。"""
        self.make_plan()
        for action in ("commit", "push", "pr", "merge"):
            D.authorize(self.root, task_id=TASK_ID, action=action,
                        by="user", note="用户授权：隔离测试仓库交付演练")
        adapter = FakeAdapter(already_merged=True)
        steps = ["PREFLIGHT", "AUTHORIZATION", "COMMIT", "PUSH_BRANCH",
                 "PULL_REQUEST", "CI_VERIFY", "HEAD_BINDING", "MERGEABILITY"]
        self.run_steps(adapter, steps, acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="MERGE",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "DONE")
        self.assertTrue(result.get("reconciled"))
        self.assertNotIn("merge", adapter.calls)
        ledger = D.load_ledger(self.root, TASK_ID)
        self.assertEqual(ledger["merge_commit"], "merge1")
        self.assertEqual(ledger["steps"]["MERGE"]["state"], "DONE")

    def test_full_protocol_success_and_binding(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()
        steps = [step for step in D.STEPS if step != "REPORT"]
        results = self.run_steps(adapter, steps,
                                 acceptance={"git_head": "commit1"})
        for result in results:
            self.assertEqual(result["state"], "DONE", msg=str(result))
        package = D.build_package(self.root, task_id=TASK_ID)
        self.assertTrue(package["delivery_complete"])
        self.assertEqual(package["git_evidence"]["merge"]["merge_commit"],
                         "merge1")
        self.assertEqual(package["chatgpt_return"]["state"], "NOT_AVAILABLE")
        status = D.status(self.root, task_id=TASK_ID)
        self.assertTrue(status["delivery_complete"])

    def test_chatgpt_return_reports_investigated_channels(self):
        """回传能力必须给出可复核的渠道调查，而不是只有一个默认值。"""
        self.make_plan()
        capability = D.chatgpt_return_capability(self.root)
        self.assertEqual(capability["state"], "NOT_AVAILABLE")
        self.assertTrue(capability["dot_activity_is_not_chatgpt_receipt"])
        by_channel = {row["channel"]: row["result"]
                      for row in capability["investigated"]}
        self.assertEqual(
            by_channel["dot/config.json:chatgpt_return_channel"],
            "not_configured")
        self.assertEqual(by_channel["dot-activity"], "not_chatgpt_receipt")
        self.assertEqual(by_channel["zcode-session-report"], "manual_relay_only")
        self.assertIn("zcode-session-report", capability["available_channel"])
        self.assertIn("verification_ceiling", capability)
        self.assertIn("外部服务", capability["verification_ceiling"])

    def test_authorization_missing_blocks_at_boundary(self):
        self.make_plan()
        D.authorize(self.root, task_id=TASK_ID, action="commit", by="user",
                    note="只授权 commit 的隔离演练")
        adapter = FakeAdapter()
        _, auth = self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION"])
        self.assertEqual(auth["state"], "BLOCKED")
        self.assertEqual(sorted(auth["result"]["missing"]),
                         ["merge", "pr", "push"])
        with self.assertRaises(S.DotConflict):
            D.execute(self.root, task_id=TASK_ID, step="COMMIT",
                      adapter=adapter)
        self.assertNotIn("commit", adapter.calls)

    def test_authorization_requires_user_and_note(self):
        self.make_plan()
        with self.assertRaises(S.DotError):
            D.authorize(self.root, task_id=TASK_ID, action="commit",
                        by="copilot", note="自己批准自己")
        with self.assertRaises(S.DotError):
            D.authorize(self.root, task_id=TASK_ID, action="commit",
                        by="user", note="短")

    def test_step_order_enforced(self):
        self.make_plan()
        self.authorize_all(None)
        with self.assertRaises(S.DotConflict):
            D.execute(self.root, task_id=TASK_ID, step="MERGE",
                      adapter=FakeAdapter())

    def test_head_mismatch_blocks_before_merge(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter(pr_head="someone-else")
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH", "PULL_REQUEST", "CI_VERIFY"],
                       acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="HEAD_BINDING",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "BLOCKED")
        self.assertNotIn("merge", adapter.calls)

    def test_ci_failure_blocks_and_no_bypass(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter(ci="FAILED")
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH", "PULL_REQUEST"],
                       acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="CI_VERIFY",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "BLOCKED")
        with self.assertRaises(S.DotConflict):
            D.execute(self.root, task_id=TASK_ID, step="MERGE",
                      adapter=adapter, acceptance={"git_head": "commit1"})

    def test_cleanup_requires_verified_merge(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter(merge_ok=False)
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH", "PULL_REQUEST", "CI_VERIFY",
                                 "HEAD_BINDING", "MERGEABILITY"],
                       acceptance={"git_head": "commit1"})
        merge = D.execute(self.root, task_id=TASK_ID, step="MERGE",
                          adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(merge["state"], "BLOCKED")
        cleanup = D.execute(self.root, task_id=TASK_ID, step="CLEANUP",
                            adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(cleanup["state"], "BLOCKED")
        self.assertNotIn("cleanup", adapter.calls)

    def test_acceptance_change_invalidates_old_evidence(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION"],
                       acceptance={"git_head": "commit1"})
        with self.assertRaises(S.DotConflict):
            D.execute(self.root, task_id=TASK_ID, step="COMMIT",
                      adapter=adapter, acceptance={"git_head": "commit2"})

    def test_merge_attempt_bounded(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter(merge_ok=False)
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH", "PULL_REQUEST", "CI_VERIFY",
                                 "HEAD_BINDING", "MERGEABILITY"],
                       acceptance={"git_head": "commit1"})
        D.execute(self.root, task_id=TASK_ID, step="MERGE", adapter=adapter,
                  acceptance={"git_head": "commit1"})
        with self.assertRaises(S.DotNeedsUser):
            D.execute(self.root, task_id=TASK_ID, step="MERGE",
                      adapter=adapter, acceptance={"git_head": "commit1"})

    def test_report_lists_not_verified_steps(self):
        self.make_plan()
        self.authorize_all(None)
        package = D.build_package(self.root, task_id=TASK_ID)
        self.assertFalse(package["delivery_complete"])
        self.assertTrue(package["not_verified"])
        report = D.render_report(package)
        self.assertIn("未验证项", report)
        self.assertIn("NOT_AVAILABLE", report)

    def test_each_mutating_step_needs_its_own_authorization(self):
        """授权逐项：其他动作已授权不等于 merge 已授权，缺失即停在边界。"""
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH", "PULL_REQUEST", "CI_VERIFY",
                                 "HEAD_BINDING", "MERGEABILITY"],
                       acceptance={"git_head": "commit1"})
        # 模拟 merge 授权缺失（例如只批了 commit/push/pr）：其余授权不能替代。
        ledger = D.load_ledger(self.root, TASK_ID)
        ledger["authorization"].pop("merge", None)
        D.save_ledger(self.root, ledger)
        with self.assertRaises(S.DotNeedsUser) as ctx:
            D.execute(self.root, task_id=TASK_ID, step="MERGE",
                      adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertIn("merge", str(ctx.exception))
        self.assertNotIn("merge", adapter.calls)
        self.assertIn("commit", adapter.calls)
        self.assertIn("push", adapter.calls)

    def test_external_merge_success_with_local_ledger_loss_recovers(self):
        """外部合并成功、本地没落账：只读核对后收敛为 DONE，不重复合并。"""
        self.make_plan()
        for action in ("commit", "push", "pr", "merge"):
            D.authorize(self.root, task_id=TASK_ID, action=action, by="user",
                        note="隔离演练：允许核对既有合并结果")
        adapter = FakeAdapter()
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH", "PULL_REQUEST", "CI_VERIFY",
                                 "HEAD_BINDING", "MERGEABILITY"],
                       acceptance={"git_head": "commit1"})
        # 崩溃窗口：远端已合并，本地 MERGE 未落账。
        adapter.already_merged = True
        ledger = D.load_ledger(self.root, TASK_ID)
        self.assertEqual(ledger["steps"]["MERGE"]["state"], "PENDING")
        first = D.execute(self.root, task_id=TASK_ID, step="MERGE",
                          adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertTrue(first.get("reconciled"))
        self.assertNotIn("merge", adapter.calls)
        second = D.execute(self.root, task_id=TASK_ID, step="MERGE",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(second["state"], "DONE")
        self.assertEqual(D.load_ledger(self.root, TASK_ID)["merge_commit"],
                         "merge1")



class BlockedCategoryTests(unittest.TestCase):
    """C3：阻塞必须能归入五类，而不是一句自由文本。"""

    def test_five_categories_classified(self):
        cases = {
            "authorization": {
                "reason": "Git 推送需要用户单独授权",
                "blocks": [{"needs": "授权 push", "responsible": "user"}]},
            "user-decision": {
                "reason": "需要用户选择交付范围",
                "blocks": [{"needs": "由用户决定取舍", "responsible": "user"}]},
            "external-resource": {
                "reason": "外部 CI 服务不可用，等待恢复",
                "blocks": [{"needs": "外部资源恢复", "responsible": "external"}]},
            "technical-dead-end": {
                "reason": "已尝试全部技术路径，仍然不可行",
                "tried": ["headless chrome", "CDP 直连"],
                "blocks": [{"needs": "换技术路径", "responsible": "zcode"}]},
            "insufficient-evidence": {
                "reason": "真实设备证据不足，无法核实",
                "blocks": [{"needs": "补真机验证证据", "responsible": "zcode"}]},
        }
        for expected, info in cases.items():
            self.assertEqual(P._classify_block(info), expected, msg=expected)

    def test_every_category_has_requirement_text(self):
        for name in P.BLOCK_CATEGORIES:
            self.assertTrue(str(P.BLOCK_CATEGORIES[name]).strip())


class WriteGapRecoveryTests(Base):
    """C4/C14：Registry / Activity 写失败不得丢失推进状态，恢复后收敛。"""

    def test_registry_write_failure_keeps_loop_and_converges(self):
        self.make_state()
        self.configure_dot()
        original = REG.upsert_task

        def boom(*args, **kwargs):
            raise S.DotError("registry locked")

        REG.upsert_task = boom
        try:
            first = P.progress_advance(self.root, state_path=self.state_path)
        finally:
            REG.upsert_task = original
        self.assertEqual(first["action"], "request_created")
        loop = P.load_progress(self.root, TASK_ID)
        self.assertIn("last_responsibility_error", loop)
        second = P.progress_advance(self.root, state_path=self.state_path)
        self.assertTrue(second.get("request_id"))
        item = REG.find_by_task(self.root, TASK_ID)
        self.assertIsNotNone(item)
        self.assertEqual(item["responsibility_id"],
                         P.load_progress(self.root, TASK_ID)["responsibility_id"])

    def test_activity_write_failure_keeps_progress_and_converges(self):
        self.make_state()
        self.configure_dot()
        original = EV.append_event

        def boom(*args, **kwargs):
            raise S.DotError("activity ledger read-only")

        EV.append_event = boom
        try:
            first = P.progress_advance(self.root, state_path=self.state_path)
        finally:
            EV.append_event = original
        self.assertEqual(first["action"], "request_created")
        loop = P.load_progress(self.root, TASK_ID)
        self.assertIn("last_event_error", loop)
        self.assertTrue(loop.get("responsibility_id"))
        P.progress_advance(self.root, state_path=self.state_path)
        types = [row["event_type"] for row in
                 EV.list_events(self.root, task_id=TASK_ID)]
        self.assertTrue({"RESPONSIBILITY_CREATED",
                         "RESPONSIBILITY_UPDATED"} & set(types), msg=types)
        self.assertIn("GUIDANCE_ISSUED", types)

    def test_concurrent_advance_single_request_and_stable_id(self):
        from concurrent.futures import ThreadPoolExecutor

        self.make_state()
        self.configure_dot()

        def run(_):
            return P.progress_advance(self.root, state_path=self.state_path)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(run, range(4)))
        ids = {row.get("request_id") for row in results if row.get("request_id")}
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(D_BRIDGE.list_requests(self.root)), 1)
        items = [item for item in REG.load(self.root)["responsibilities"]
                 if (item.get("task_ref") or {}).get("source_task_id") == TASK_ID]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["responsibility_id"],
                         P.load_progress(self.root, TASK_ID)["responsibility_id"])


class StageSemanticsTests(Base):
    """F3/F12：回执与复核要机器可分，阶段语义必须显式落盘。"""

    def test_event_rows_carry_stage_and_external_flag(self):
        self.make_state()
        self.configure_dot()
        EV.append_event(self.root, "HANDOFF_RECEIVED", task_id=TASK_ID,
                        detail="bridge reply absorbed")
        EV.append_event(self.root, "COPILOT_REVIEW_COMPLETED", task_id=TASK_ID,
                        detail="disposition recorded")
        rows = {row["event_type"]: row for row in
                EV.list_events(self.root, task_id=TASK_ID)}
        handoff = rows["HANDOFF_RECEIVED"]
        review = rows["COPILOT_REVIEW_COMPLETED"]
        self.assertEqual(handoff["stage"], "handoff")
        self.assertTrue(handoff["external"])
        self.assertEqual(review["stage"], "review")
        self.assertFalse(review["external"])
        self.assertNotEqual(handoff["event_id"], review["event_id"])

    def test_stage_mismatch_rejected(self):
        self.make_state()
        with self.assertRaises(S.DotError):
            EV.append_event(self.root, "ZCODE_EXECUTION_REPORTED",
                            task_id=TASK_ID, stage="delivery")


class DeliveryExtensionTests(DeliveryHelpers, Base):
    """F6/F15：Release/Deploy 与十二步同样逐项授权，且不得凭空声明成功。"""

    def make_full_ledger(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()
        steps = [step for step in D.STEPS if step != "REPORT"]
        self.run_steps(adapter, steps, acceptance={"git_head": "commit1"})
        self.run_steps(adapter, ["REPORT"], acceptance={"git_head": "commit1"})
        return D.load_ledger(self.root, TASK_ID)

    def test_authorization_reports_release_and_deploy(self):
        self.make_plan()
        adapter = FakeAdapter()
        self.run_steps(adapter, ["PREFLIGHT"], acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="AUTHORIZATION",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        actions = {row["action"]: row["state"]
                   for row in result["result"]["per_action"]}
        self.assertEqual(set(actions), set(D.AUTHORIZATION_ACTIONS))
        self.assertEqual(actions["release"], "NOT_AUTHORIZED")
        self.assertEqual(actions["deploy"], "NOT_AUTHORIZED")
        self.assertEqual(result["result"]["post_delivery"]["deploy"]["state"],
                         "NOT_AUTHORIZED")

    def test_post_delivery_requires_own_authorization(self):
        self.make_full_ledger()
        with self.assertRaises(S.DotNeedsUser):
            D.execute_post_delivery(self.root, task_id=TASK_ID, step="RELEASE",
                                    adapter=FakeAdapter(),
                                    acceptance={"git_head": "commit1"})

    def test_post_delivery_without_adapter_capability_is_unavailable(self):
        self.make_full_ledger()
        D.authorize(self.root, task_id=TASK_ID, action="release", by="user",
                    note="用户授权：登记发布动作但不执行真实发布")
        result = D.execute_post_delivery(self.root, task_id=TASK_ID,
                                         step="RELEASE", adapter=FakeAdapter(),
                                         acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "UNAVAILABLE")
        ledger = D.load_ledger(self.root, TASK_ID)
        self.assertEqual(ledger["extensions"]["RELEASE"]["state"], "UNAVAILABLE")
        package = D.build_package(self.root, task_id=TASK_ID)
        self.assertEqual(package["extensions"]["RELEASE"]["state"], "UNAVAILABLE")

    def test_post_delivery_records_real_result_when_adapter_implements(self):
        class Releasing(FakeAdapter):
            def release(self, ledger):
                self.calls.append("release")
                return {"ok": True, "tag": "v1.2.3",
                        "evidence": [{"kind": "release", "tag": "v1.2.3"}]}

        self.make_full_ledger()
        D.authorize(self.root, task_id=TASK_ID, action="release", by="user",
                    note="用户授权：隔离测试仓库的发布演练")
        adapter = Releasing()
        result = D.execute_post_delivery(self.root, task_id=TASK_ID,
                                         step="RELEASE", adapter=adapter,
                                         acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "DONE")
        ledger = D.load_ledger(self.root, TASK_ID)
        self.assertEqual(ledger["extensions"]["RELEASE"]["result"]["tag"],
                         "v1.2.3")
        again = D.execute_post_delivery(self.root, task_id=TASK_ID,
                                        step="RELEASE", adapter=adapter,
                                        acceptance={"git_head": "commit1"})
        self.assertTrue(again.get("reused"))
        self.assertEqual(adapter.calls.count("release"), 1)


class DeliveryReconcileTests(DeliveryHelpers, Base):
    """F5/F14：外部已成功的 Commit/PR 在本地回执丢失时可对账，不重复执行。"""

    def test_commit_reconcile_when_head_already_committed(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()

        def present(ledger):
            adapter.calls.append("commit_present")
            return {"sha": "commit1",
                    "evidence": [{"kind": "git_commit", "sha": "commit1"}]}

        adapter.commit_present = present
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION"],
                       acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="COMMIT",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "DONE")
        self.assertTrue(result.get("reconciled"))
        self.assertNotIn("commit", adapter.calls)
        self.assertEqual(D.load_ledger(self.root, TASK_ID)["commit_sha"],
                         "commit1")

    def test_pull_request_reconcile_existing_pr(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()

        def find(ledger):
            adapter.calls.append("find_pr")
            return {"number": 7, "url": "https://example.test/pr/7",
                    "head_sha": "commit1",
                    "evidence": [{"kind": "pull_request",
                                  "url": "https://example.test/pr/7"}]}

        adapter.find_pr = find
        steps = ["PREFLIGHT", "AUTHORIZATION", "COMMIT", "PUSH_BRANCH"]
        self.run_steps(adapter, steps, acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="PULL_REQUEST",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "DONE")
        self.assertTrue(result.get("reconciled"))
        self.assertNotIn("create_pr", adapter.calls)
        ledger = D.load_ledger(self.root, TASK_ID)
        self.assertEqual(ledger["pr"]["number"], 7)


class CrossProcessTests(Base):
    """F13：跨进程并发只允许一个推进者产生同一逻辑请求。"""

    def test_cross_process_advance_creates_single_request(self):
        self.make_state()
        self.configure_dot()
        code = (
            "import sys\n"
            f"sys.path.insert(0, {SCRIPTS!r})\n"
            "import dot_progress as P\n"
            f"out = P.progress_advance({self.root!r}, "
            f"state_path={self.state_path!r})\n"
            "print(out.get('request_id') or '')\n"
        )
        procs = [subprocess.Popen([sys.executable, "-B", "-c", code],
                                  stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
                 for _ in range(3)]
        ids, errors = [], []
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            if proc.returncode != 0:
                errors.append(err.strip()[-500:])
            ids.append(out.strip())
        self.assertEqual(errors, [])
        self.assertEqual(len({item for item in ids if item}), 1, msg=str(ids))
        self.assertEqual(len(D_BRIDGE.list_requests(self.root)), 1)
        loop = P.load_progress(self.root, TASK_ID)
        self.assertEqual(len(loop["guidance_rounds"]), 1)


class DispatchRecoveryTests(Base):
    """F21：未发送的交接请求在进程重启后由巡检找回，且不产生第二个请求。"""

    def test_unsent_prepared_handoff_recovered_after_restart(self):
        self.make_state()
        self.configure_dot()
        first = P.progress_advance(self.root, state_path=self.state_path)
        self.assertTrue(first["request_id"])
        self.assertFalse(first.get("send_allowed"))
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "dot_control.py"),
             "--root", self.ws, "progress-dispatch", "--workspace", self.ws],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr[-800:])
        payload = json.loads(proc.stdout)
        self.assertEqual(len(payload["needs_send"]), 1)
        self.assertEqual(payload["needs_send"][0]["request_id"],
                         first["request_id"])
        self.assertIn("bridge-permit",
                      payload["needs_send"][0]["command"])
        self.assertEqual(len(D_BRIDGE.list_requests(self.root)), 1)


class DeliveryReconcileBindingTests(DeliveryHelpers, Base):
    """F23：对账必须能区分本任务的同一次交付，不能只凭标题/分支。"""

    def test_commit_present_rejects_commit_touching_other_files(self):
        adapter = D.GitCliAdapter()
        ledger = {"workspace": self.ws, "task_id": TASK_ID, "files": ["README.md"],
                  "message": "deliver task-v928"}
        with open(os.path.join(self.ws, "other.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("x\n")
        self.git("add", "--", "other.txt")
        self.git("commit", "-m", "deliver task-v928")
        self.assertEqual(adapter.commit_present(ledger), {})

    def test_commit_present_accepts_matching_commit(self):
        adapter = D.GitCliAdapter()
        ledger = {"workspace": self.ws, "task_id": TASK_ID, "files": ["README.md"],
                  "message": "deliver task-v928"}
        with open(os.path.join(self.ws, "README.md"), "a",
                  encoding="utf-8") as fh:
            fh.write("more\n")
        self.git("add", "--", "README.md")
        self.git("commit", "-m", "deliver task-v928")
        found = adapter.commit_present(ledger)
        self.assertTrue(found.get("sha"))

    def test_pr_reconcile_rejects_head_mismatch(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()

        def find(ledger):
            adapter.calls.append("find_pr")
            return {"number": 7, "url": "https://example.test/pr/7",
                    "head_sha": "someone-else"}

        adapter.find_pr = find
        self.run_steps(adapter, ["PREFLIGHT", "AUTHORIZATION", "COMMIT",
                                 "PUSH_BRANCH"],
                       acceptance={"git_head": "commit1"})
        result = D.execute(self.root, task_id=TASK_ID, step="PULL_REQUEST",
                           adapter=adapter, acceptance={"git_head": "commit1"})
        self.assertEqual(result["state"], "DONE")
        self.assertFalse(result.get("reconciled"))
        self.assertIn("create_pr", adapter.calls)

    def test_status_exposes_extension_state(self):
        self.make_plan()
        self.authorize_all(None)
        adapter = FakeAdapter()
        steps = [step for step in D.STEPS if step != "REPORT"]
        self.run_steps(adapter, steps, acceptance={"git_head": "commit1"})
        self.run_steps(adapter, ["REPORT"], acceptance={"git_head": "commit1"})
        D.authorize(self.root, task_id=TASK_ID, action="deploy", by="user",
                    note="用户授权：隔离环境部署演练（适配器无能力）")
        D.execute_post_delivery(self.root, task_id=TASK_ID, step="DEPLOY",
                                adapter=adapter,
                                acceptance={"git_head": "commit1"})
        status = D.status(self.root, task_id=TASK_ID)
        self.assertEqual(status["extensions"]["DEPLOY"], "UNAVAILABLE")


class DeliveryRemoteNameTests(Base):
    """REMOTE_VERIFY 会把 ledger['remote'] 写成核对结果（dict）；CLEANUP 仍须定位远端名。"""

    def _adapter(self, calls):
        def runner(workspace, argv):
            calls.append(list(argv))
            return 0, "", ""
        return D.GitCliAdapter(runner=runner)

    def test_cleanup_uses_remote_name_after_remote_verify(self):
        ledger = {"workspace": self.ws, "remote_name": "origin",
                  "remote": {"verified": True, "target_head": "x"},
                  "feature_branch": "feat/x"}
        calls = []
        result = self._adapter(calls).cleanup(ledger)
        push = [c for c in calls if c[:2] == ["git", "push"]]
        self.assertTrue(push, calls)
        self.assertEqual(push[0][2], "origin")
        self.assertIn("--delete", push[0])
        self.assertEqual(result["branches"][0]["state"], "ABSENT")

    def test_cleanup_falls_back_to_legacy_remote_string(self):
        ledger = {"workspace": self.ws, "remote": "upstream",
                  "feature_branch": "feat/x"}
        calls = []
        self._adapter(calls).cleanup(ledger)
        push = [c for c in calls if c[:2] == ["git", "push"]]
        self.assertTrue(push, calls)
        self.assertEqual(push[0][2], "upstream")

    def test_plan_freezes_remote_name(self):
        result = D.plan(self.root, task_id=TASK_ID, workspace=self.ws,
                        repo="o/r", target_branch="main",
                        feature_branch="feat/x", remote="upstream")
        self.assertEqual(result["ledger"]["remote_name"], "upstream")


if __name__ == "__main__":
    unittest.main()
