#!/usr/bin/env python3
"""v9.30.1 授权安全：识别 ≠ 授权，调用边界是唯一闸门。

覆盖：
A. 禁止场景零 Provider 调用：否定/不授权、历史回顾、机制讨论、普通交付任务、
   Dot 主导、明确评审请求但禁止外部调用、任务级 off、无授权的续跑、模拟误识别。
B. 合法能力不退化：显式授权的指定 REVIEW 正好一次；一次性授权不被重试/其它
   模式扩大；兜底与未执行/放弃/漏调/未授权四态可区分；历史记录可读。
C. 偏差收口：无偏差 PASS 与“用户已接受偏差”的收口结论不同；缺失偏差字段不被
   推定为无偏差；接受偏差不改写历史授权事实。
D. 识别层：引用/讨论/历史不再被当成本轮评审请求，出现 REVIEW/SOL/配置不是授权。

所有 Provider 调用都在 `cognition_call._post_once` 与 `run_*` 两层设桩：
禁止场景要求两层计数都为 0，合法场景只允许通道被调用一次。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import v6_support as F

G = F.G
import cognition_call as CC  # noqa: E402
import cognition_schedule as SCH  # noqa: E402
import copilot_auto as CA  # noqa: E402
import copilot_dispatch as CD  # noqa: E402
import review_policy as RP  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"


def review_result(*, requested: str = CC.DEFAULT_MODEL,
                  actual: str = "", fallback: bool = False) -> dict:
    actual = actual or requested
    return {
        "schema": CC.REVIEW_SCHEMA, "mode": "REVIEW", "verdict": "pass",
        "findings": [], "findings_count": {"blocking": 0, "major": 0,
                                          "minor": 0, "info": 0},
        "materials_reviewed": [], "verdict_adjusted": [],
        "model": actual, "model_resolved": actual,
        "requested_model": requested, "actual_model": actual,
        "fallback_used": fallback, "attempts": 1, "attempt_count": 1,
        "reasoning_effort": "high", "reasoning_mode": "standard",
        "reasoning_resolved": {"effort": "high"}, "reasoning_verified": True,
        "zero_tool": True, "request_id": "req-1", "trace_id": "trace-1",
        "response_id": "resp-1", "materials_sha256": "e" * 64,
        "materials_chars": 10, "request_sha256": "r" * 64,
        "reply_text": "verdict: pass", "reply_sha256": "a" * 64,
        "reply_chars": 10, "usage": {"total_tokens": 42},
        "usage_available": True, "latency_ms": 1, "unverified": [],
        "completed_at": G.now_iso(),
    }


class AuthzBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        self.contract_path = os.path.join(self.dir, "contract.md")
        with open(self.contract_path, "w", encoding="utf-8") as fh:
            fh.write(CONTRACT)
        self.materials_path = os.path.join(self.dir, "materials.md")
        with open(self.materials_path, "w", encoding="utf-8") as fh:
            fh.write("审查对象：本轮候选补丁与验证证据。\n")

    # ── 通用 ─────────────────────────────────────────────────────────────
    def state(self) -> dict:
        return G.load_state(self.state_path)

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CD.main(argv)
        return code, out.getvalue(), err.getvalue()

    def start(self, *, intent: str = "", goal: str = "交付可复核结果",
              kind: str = "mechanical", risk: str = "low",
              cognition: str = "auto", extra: list[str] | None = None,
              review_opt: str = "") -> tuple[int, str, str]:
        argv = ["start", "--state", self.state_path, "--goal", goal,
                "--contract-file", self.contract_path,
                "--task-kind", kind, "--risk", risk, "--workspace", self.dir]
        if intent:
            argv += ["--intent", intent]
        if cognition:
            argv += ["--cognition", cognition]
        if review_opt:
            argv += [review_opt]
        argv += extra or []
        return self.run_cli(argv)

    def obligations(self) -> list[dict]:
        return [item for item in SCH.obligations(self.state())
                if isinstance(item, dict)]

    def calls(self) -> list[dict]:
        return [item for item in self.state().get("cognition_calls") or []
                if isinstance(item, dict)]

    def denials(self) -> list[dict]:
        ledger = self.state().get("cognition_authorization") or {}
        return [item for item in ledger.get("denials") or []
                if isinstance(item, dict)]

    def assert_no_call(self, calls: dict) -> None:
        self.assertEqual(calls["channel"], [], "不得进入任何认知通道")
        self.assertEqual(calls["provider"], 0, "不得到达 Provider 边界")
        self.assertEqual([item for item in self.calls()
                          if item.get("status") == "completed"], [])

    @contextlib.contextmanager
    def no_provider(self):
        """禁止场景的调用边界探针：通道与真实 HTTP 两层都不允许被调用。"""
        calls = {"channel": [], "provider": 0}

        def channel(mode: str):
            def run(*_args, **_kwargs):
                calls["channel"].append(mode)
                raise AssertionError(
                    f"禁止场景仍进入 {mode} 认知通道（调用边界失效）")
            return run

        def provider(*_args, **_kwargs):
            calls["provider"] += 1
            raise AssertionError("禁止场景仍到达 Provider HTTP 边界")

        with mock.patch.dict(os.environ, {"COPILOT_COGNITION_AUTO": "on"}), \
                mock.patch.object(CC, "run_consult", side_effect=channel("CONSULT")), \
                mock.patch.object(CC, "run_plan", side_effect=channel("PLAN")), \
                mock.patch.object(CC, "run_review", side_effect=channel("REVIEW")), \
                mock.patch.object(CC, "_post_once", side_effect=provider):
            yield calls


# ── A. 禁止场景：零 Provider 调用 ─────────────────────────────────────────
class ForbiddenCallTests(AuthzBase):
    def assert_no_call(self, calls: dict) -> None:
        self.assertEqual(calls["channel"], [], "不得进入任何认知通道")
        self.assertEqual(calls["provider"], 0, "不得到达 Provider 边界")
        self.assertEqual([item for item in self.calls()
                          if item.get("status") == "completed"], [])

    def test_intent_negation_recognition_and_call(self):
        """v9.30.0 的真实误触发原句：识别不命中，auto 下也不发起调用。"""
        with self.no_provider() as calls:
            code, out, err = self.start(intent="禁止 REVIEW 或修改配置。")
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        state = self.state()
        self.assertFalse(RP.review_optimization(state)["hit"])
        self.assertEqual(RP.review_optimization(state)["source"],
                         "intent-negated")
        self.assertFalse([item for item in self.obligations()
                          if item.get("require_primary_model")])

    def test_no_new_sol_calls_intent(self):
        with self.no_provider() as calls:
            code, _out, err = self.start(
                intent="不授权新增 SOL 调用。", kind="architecture")
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        modes = RP.call_authorization(self.state())["modes"]
        self.assertEqual(modes, {"REVIEW": "denied", "CONSULT": "denied",
                                 "PLAN": "denied"})

    def test_historical_review_summary_only(self):
        """只总结历史上一次 SOL REVIEW：不是本轮评审任务，也不产生调用。"""
        intent = "总结历史上一次 SOL REVIEW 的结论，不新增调用。"
        with self.no_provider() as calls:
            code, _out, err = self.start(intent=intent)
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        info = RP.review_optimization(self.state())
        self.assertFalse(info["hit"], info)
        self.assertIn(info["source"], ("intent-negated", "intent-reference"))

    def test_review_opt_mechanism_discussion_only(self):
        intent = "讨论 review-opt 机制应该如何设计，本轮只改文档。"
        with self.no_provider() as calls:
            code, _out, err = self.start(intent=intent)
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        info = RP.review_optimization(self.state())
        self.assertFalse(info["hit"], info)
        self.assertEqual(info["source"], "intent-reference")
        self.assertEqual(RP.call_authorization(self.state())["status"], "unknown")

    def test_plain_delivery_task(self):
        with self.no_provider() as calls:
            code, _out, err = self.start(intent="提交并推送当前改动。")
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        self.assertEqual(self.obligations(), [])

    def test_dot_led_does_not_auto_plan_consult(self):
        """Dot 主导：生命周期判断归 Dot，Copilot 不自动派生 PLAN/CONSULT。"""
        with self.no_provider() as calls:
            code, _out, err = self.start(
                intent="按既定方案实施并验证。", kind="architecture",
                extra=["--lifecycle-owner", "dot"])
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        self.assertEqual(self.state().get("lifecycle_owner"), "dot")

    def test_explicit_review_request_but_calls_forbidden(self):
        """用户要评审但明确禁止外部模型调用：请求不等于调用许可。"""
        intent = "请评审这次改动，但禁止任何外部模型调用。"
        with self.no_provider() as calls:
            code, _out, err = self.start(intent=intent)
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        self.assertFalse(RP.review_optimization(self.state())["hit"])
        # 手动 REVIEW 同样被拒绝：拒绝要留档，且不是一次调用尝试。
        with self.no_provider() as calls:
            self.run_cli(["cognition-review", "--state", self.state_path,
                          "--materials", self.materials_path])
        self.assertEqual(calls["provider"], 0)
        self.assertEqual(calls["channel"], [])
        denials = self.denials()
        self.assertTrue(denials)
        self.assertEqual(denials[-1]["source"], "intent-denied")
        self.assertEqual(denials[-1]["mode"], "REVIEW")

    def test_task_policy_off_blocks_forced_obligation(self):
        """任务级 off 在任何自动调用之前生效：强制义务也不自动付费。"""
        state = G.start_state(
            self.state_path, goal="交付可复核结果", contract=CONTRACT,
            risk="low", task_id="t-off", workspace=self.dir,
            task_kind="mechanical", intent="请评审这份实现并优化最明显的问题",
            review_opt=True, cognition_policy="off",
            test_policy={"required": False})
        self.assertEqual(state["cognition_policy"]["value"], "off")
        G.register_evidence(state, "E1", kind="text", text="构建输出")
        G.save_state(self.state_path, state)
        with self.no_provider() as calls:
            # 调度点命令（无 --cognition，按任务级策略 off）：off 不能把强制义务
            # 静默当成已完成，也不能发起任何调用。
            code, out, err = self.run_cli(
                ["criterion", "--state", self.state_path, "--id", "C1",
                 "--status", "met", "--evidence", "E1"])
        self.assertIn(code, (0, 10), err)
        self.assert_no_call(calls)
        self.assertIn("本次命令策略为 off", out)
        rows = [item for item in self.obligations()
                if item.get("require_primary_model")]
        self.assertEqual(rows[0]["status"], "due")

    def test_resume_without_authorization(self):
        """续跑任务没有当前有效授权：不因“义务存在”自动付费。

        意图只是普通修复要求（强制义务由 review_opt 显式标记产生），续跑入口
        不能把“义务存在”当成授权。
        """
        G.start_state(
            self.state_path, goal="交付可复核结果", contract=CONTRACT,
            risk="low", task_id="t-resume", workspace=self.dir,
            task_kind="mechanical", intent="继续修复构建失败。",
            review_opt=True, test_policy={"required": False})
        with self.no_provider() as calls:
            # 真实续跑入口是 copilot_auto.py drive（copilot_dispatch 没有 drive）。
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                code = CA.main(["drive", "--state", self.state_path,
                                "--cognition", "auto"])
        self.assertIn(code, (0, 10), err.getvalue())
        self.assert_no_call(calls)
        rows = [item for item in self.obligations()
                if item.get("require_primary_model")]
        self.assertEqual(rows[0]["status"], "due", "拒绝后义务保持待执行")
        self.assertEqual(rows[0]["denied_source"], "not-authorized")
        self.assertTrue(any(row.get("source") == "not-authorized"
                            for row in self.denials()))

    def test_simulated_misrecognition_cannot_break_boundary(self):
        """C3：即使识别层被模拟成误命中，调用边界仍按真实授权拒绝。"""
        fake = {"schema": RP.REVIEW_OPTIMIZATION_SCHEMA, "hit": True,
                "source": "simulated-mishit", "phrases": ["simulated"],
                "intent_chars": 6}
        with mock.patch.object(RP, "review_optimization", return_value=fake), \
                self.no_provider() as calls:
            code, _out, err = self.start(intent="修复构建失败。")
        self.assertEqual(code, 0, err)
        self.assert_no_call(calls)
        rows = [item for item in self.obligations()
                if item.get("require_primary_model")]
        self.assertTrue(rows, "模拟误识别确实建立了强制义务")
        self.assertFalse(rows[0].get("source") == "executed")
        self.assertEqual(rows[0].get("denied_source"), "not-authorized")


# ── B. 合法能力：授权后正好一次，且不扩大 ─────────────────────────────────
class LegitReviewTests(AuthzBase):
    def grant(self, mode: str = "REVIEW", count: int = 1) -> dict:
        state = self.state()
        row = G.grant_cognition_authorization(
            state, mode, count=count, by="user",
            quote="本轮授权一次指定 SOL 主模型的正式 REVIEW")
        G.save_state(self.state_path, state)
        return row

    def review(self, *extra: str, materials: str = "") -> tuple[int, str, str]:
        return self.run_cli([
            "cognition-review", "--state", self.state_path,
            "--materials", materials or self.materials_path, *extra])

    def plain_state(self) -> None:
        G.start_state(self.state_path, goal="交付可复核结果", contract=CONTRACT,
                      risk="low", task_id="t-legit", workspace=self.dir,
                      task_kind="mechanical", intent="交付可复核结果",
                      test_policy={"required": False})

    @contextlib.contextmanager
    def review_channel(self):
        calls = {"count": 0}

        def run(*_args, **_kwargs):
            calls["count"] += 1
            return review_result()
        with mock.patch.object(CC, "run_review", side_effect=run):
            yield calls

    def test_authorized_review_reaches_channel_once(self):
        self.plain_state()
        self.grant()
        with self.review_channel() as calls:
            code, out, err = self.review()
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 1)
        record = [item for item in self.calls()
                  if item.get("status") == "completed"][0]
        self.assertEqual(record["mode"], "REVIEW")
        self.assertEqual(record["dispatch"], "manual")
        self.assertTrue(record["primary_model_confirmed"])
        ledger = self.state()["cognition_authorization"]
        self.assertEqual(ledger["grants"][0]["used"], 1)

    def test_one_shot_grant_not_reused_by_retry(self):
        self.plain_state()
        self.grant()
        with self.review_channel() as calls:
            code, _out, err = self.review()
            self.assertEqual(code, 0, err)
            code2, _out2, _err2 = self.review(
                "--force", "--trigger", "new-evidence",
                "--reason", "重复调度不扩大一次性授权")
        self.assertEqual(calls["count"], 1, "一次性授权只能产生一次请求")
        self.assertNotEqual(code2, 0, "第二次 REVIEW 必须被拒绝")
        ledger = self.state()["cognition_authorization"]
        self.assertEqual(ledger["grants"][0]["used"], 1)
        self.assertEqual(ledger["grants"][0]["count"], 1)
        completed = [item for item in self.calls()
                     if item.get("status") == "completed"]
        self.assertEqual(len(completed), 1, "拒绝不得伪造一次调用记录")
        self.assertTrue(any(row.get("source") == "not-authorized"
                            for row in self.denials()))

    def test_grant_does_not_cross_modes(self):
        self.plain_state()
        self.grant("CONSULT")
        with self.review_channel() as calls:
            code, _out, _err = self.review()
        self.assertNotEqual(code, 0)
        self.assertEqual(calls["count"], 0, "CONSULT 授权不得扩大成 REVIEW")
        self.assertTrue(any(row.get("mode") == "REVIEW"
                            and row.get("source") == "not-authorized"
                            for row in self.denials()))

    def test_intent_grant_reaches_obligation_review(self):
        """用户原话明确授权 REVIEW：评审优化义务走独立 REVIEW 且只调用一次。"""
        code, _out, err = self.start(
            intent="请评审这份实现并优化最明显的问题，授权一次 REVIEW 调用。",
            cognition="off")
        self.assertEqual(code, 0, err)
        rows = [item for item in self.obligations()
                if item.get("require_primary_model")]
        self.assertEqual(rows[0]["mode"], "REVIEW")
        with self.review_channel() as calls:
            code, _out, err = self.run_cli(
                ["cognition-review", "--state", self.state_path,
                 "--obligation", rows[0]["obligation_id"]])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 1)
        settled = [item for item in self.obligations()
                   if item.get("obligation_id") == rows[0]["obligation_id"]][0]
        self.assertEqual(settled["status"], "satisfied")
        record = [item for item in self.calls()
                  if item.get("status") == "completed"][0]
        self.assertEqual(record["dispatch"], "manual-obligation")
        self.assertEqual(record["cognition_family"], "A")

    def test_intent_grant_exhausts_after_one_review(self):
        """意图里的“一次”授权消费后不再放行：重试/重复不扩大付费调用。"""
        code, _out, err = self.start(
            intent="请评审这份实现并优化最明显的问题，授权一次 REVIEW 调用。",
            cognition="off")
        self.assertEqual(code, 0, err)
        with self.review_channel() as calls:
            code, _out, err = self.review()
            self.assertEqual(code, 0, err)
            code2, _out2, _err2 = self.review(
                "--force", "--trigger", "new-evidence",
                "--reason", "同一意图授权不因重复执行扩大")
        self.assertEqual(calls["count"], 1)
        self.assertNotEqual(code2, 0)
        self.assertTrue(any(row.get("source") == "intent-exhausted"
                            for row in self.denials()))
        completed = [item for item in self.calls()
                     if item.get("status") == "completed"]
        self.assertEqual(len(completed), 1, "拒绝不得伪造调用记录")

    def test_not_executed_waiver_miss_not_authorized_distinguished(self):
        self.plain_state()
        state = self.state()
        rows = state.setdefault("cognition_schedule", {}).setdefault(
            "obligations", [])
        rows.extend([
            {"obligation_id": "SO1", "window": "closed", "status": "skipped",
             "skip_by": "user-waived", "disposition": "skipped"},
            {"obligation_id": "SO2", "window": "closed", "status": "due",
             "disposition": "not-executed", "policy_at_open": {"value": "auto"}},
            {"obligation_id": "SO3", "window": "closed", "status": "skipped",
             "skip_by": "not-authorized", "disposition": "skipped"},
        ])
        G.save_state(self.state_path, state)
        loaded = self.state()
        by_id = {row["obligation_id"]: row for row in SCH.obligations(loaded)}
        self.assertFalse(SCH.is_missed(by_id["SO1"]), "用户放弃不是漏调")
        self.assertTrue(SCH.is_missed(by_id["SO2"]), "未执行仍是漏调")
        self.assertFalse(SCH.is_missed(by_id["SO3"]), "未授权不是漏调")
        stats = G.authorization_stats([loaded])
        self.assertEqual(stats["obligations_not_authorized"], 1)

    def test_historical_cognition_records_readable(self):
        self.plain_state()
        state = self.state()
        state["cognition_calls"] = [{
            "call_id": "SClegacy", "mode": "THINK", "status": "completed",
            "judgment": "历史判断", "reply_sha256": "b" * 64,
        }]
        state["sol_calls"] = [{"mode": "REVIEW", "status": "completed"}]
        G.save_state(self.state_path, state)
        loaded = self.state()
        self.assertEqual([item.get("call_id") for item in
                          SCH.obligations(loaded)], [])
        self.assertEqual(G.authorization_summary(loaded)["denial_total"], 0)
        # 只读视图不改写历史记录，也不产生新的调用。
        self.assertEqual(loaded["cognition_calls"][0]["mode"], "THINK")


# ── C. 偏差收口一致性 ─────────────────────────────────────────────────────
class DeviationClosureTests(AuthzBase):
    def ready(self, *, intent: str = "整理构建脚本") -> None:
        G.start_state(self.state_path, goal="交付可复核结果", contract=CONTRACT,
                      risk="low", task_id="t-close", workspace=self.dir,
                      task_kind="mechanical", intent=intent,
                      test_policy={"required": False})
        state = self.state()
        G.register_evidence(state, "E1", kind="text", text="构建输出")
        G.save_state(self.state_path, state)
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E1"])

    def close(self, **deviation) -> dict:
        return G.close_task(self.state_path, by="zcode-native",
                            deviation=deviation or None)

    def test_plain_pass_has_no_deviation(self):
        self.ready()
        closure = self.close()
        self.assertEqual(closure["verdict"], "pass")
        self.assertIsNone(closure["deviation"])

    def test_deviation_requires_verifiable_acceptance(self):
        self.ready()
        with self.assertRaises(G.GovernanceError):
            self.close(text="历史一次未授权调用保留原记录")
        with self.assertRaises(G.GovernanceError):
            self.close(text="历史一次未授权调用保留原记录", accepted_by="user")
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))

    def test_user_accepted_deviation_is_not_plain_pass(self):
        self.ready()
        closure = self.close(
            text="v9.30.0 发生过一次未授权 CONSULT，保留原记录不追授权限",
            accepted_by="user", quote="接受该偏差，但不得记为无保留 PASS",
            scope="仅 v9.30.0 历史记录")
        self.assertEqual(closure["verdict"], G.DEVIATION_VERDICT)
        record = closure["deviation"]
        self.assertEqual(record["accepted_by"], "user")
        self.assertIn("接受该偏差", record["quote"])
        self.assertIn("不等同无保留 PASS", record["note"])
        # CLI 与状态同口径：输出明确不是无保留 PASS。
        code, out, err = self.run_cli(
            ["status", "--state", self.state_path])
        self.assertEqual(code, 0, err)
        closure2 = self.state()["closure"]
        self.assertEqual(closure2["verdict"], G.DEVIATION_VERDICT)

    def test_acceptance_does_not_rewrite_authorization_facts(self):
        self.ready()
        state = self.state()
        G.grant_cognition_authorization(state, "REVIEW", count=2, by="user",
                                        quote="授权两次 REVIEW")
        G.authorize_cognition_call(state, "REVIEW", dispatch="manual")
        G.note_cognition_denial(state, {
            "mode": "CONSULT", "source": "not-authorized", "dispatch": "manual",
            "reason": "历史未授权调用尝试"})
        G.save_state(self.state_path, state)
        before = self.state()["cognition_authorization"]
        self.close(text="历史未授权尝试保留原记录", accepted_by="dot")
        after = self.state()["cognition_authorization"]
        self.assertEqual(after["grants"], before["grants"])
        self.assertEqual(after["denials"], before["denials"])
        self.assertEqual(after["grants"][0]["used"], 1, "接受偏差不撤销消费事实")

    def test_missing_deviation_field_not_presumed_clean(self):
        self.ready()
        self.close()
        state = self.state()
        del state["closure"]["deviation"]  # 旧版本状态没有该字段
        G.save_state(self.state_path, state)
        loaded = self.state()
        G.evaluate(loaded)
        G.authorization_summary(loaded)
        SCH.summary(loaded)
        self.assertNotIn("deviation", self.state()["closure"],
                         "只读视图不得补写 deviation=None 冒充“无偏差”")


class RecognitionLayerTests(unittest.TestCase):
    """D. 识别层：字样、场景枚举与元讨论都不是授权，次数按最严格口径。"""

    def auth(self, intent: str) -> dict:
        return RP.call_authorization({"intent": intent})

    def test_mode_names_alone_are_not_authorization(self):
        info = self.auth("评审、SOL、配置等字样出现本身不构成授权。")
        self.assertEqual(info["modes"],
                         {"REVIEW": "unknown", "CONSULT": "unknown",
                          "PLAN": "unknown"})
        self.assertEqual(info["grants"], [])

    def test_authorization_meta_talk_does_not_grant(self):
        """谈论授权机制（“按当前授权执行”“授权保护”）不等于本轮授权。"""
        for intent in ("按当前授权执行即可。",
                       "调用边界授权保护必须在真实 Provider 请求前生效。",
                       "识别、义务与执行授权必须分离。"):
            info = self.auth(intent)
            self.assertNotEqual(info["modes"]["REVIEW"], "granted", intent)
            self.assertNotEqual(info["modes"]["CONSULT"], "granted", intent)

    def test_scenario_enumeration_is_not_a_request(self):
        """验收标准里的场景枚举（含“请求/评审”名词）不是授权。"""
        info = self.auth("以下场景必须零 Provider 调用：明确评审请求而外部调用"
                         "受限、任务级限制已生效。")
        self.assertEqual(info["grants"], [])

    def test_count_words_use_strictest_value(self):
        info = self.auth("明确授权两次 REVIEW 调用。用户另外授权一次 REVIEW。")
        self.assertEqual(info["modes"]["REVIEW"], "granted")
        self.assertEqual(info["budgets"]["REVIEW"], 1)

    def test_uncounted_authorization_is_standing(self):
        info = self.auth("用户已授权 REVIEW 调用。")
        self.assertEqual(info["modes"]["REVIEW"], "granted")
        self.assertEqual(info["budgets"]["REVIEW"], 0)

    def test_mixed_grant_and_denial_are_per_mode(self):
        info = self.auth("禁止 REVIEW，但允许 CONSULT 一次。")
        self.assertEqual(info["modes"]["REVIEW"], "denied")
        self.assertEqual(info["modes"]["CONSULT"], "granted")
        self.assertEqual(info["budgets"]["CONSULT"], 1)
        self.assertEqual(info["status"], "granted",
                         "汇总状态不能把有效授权报成全部拒绝")

    def test_prohibition_phrasing_is_denied(self):
        for intent in ("请勿调用 SOL。", "切勿进行评审。", "不授权新增 SOL 调用。"):
            info = self.auth(intent)
            self.assertEqual(info["modes"]["REVIEW"], "denied", intent)

    def test_english_and_mixed_phrasing(self):
        self.assertEqual(self.auth("please do a review of this patch.")
                         ["modes"]["REVIEW"], "granted")
        self.assertEqual(self.auth("do not run a SOL review.")
                         ["modes"]["REVIEW"], "denied")

    def test_explicit_zero_count_is_not_standing_authorization(self):
        """显式 0 次是不授权，不得被当成“没写次数”的持续授权（F6）。"""
        info = self.auth("授权 REVIEW 0 次。")
        self.assertEqual(info["modes"]["REVIEW"], "denied")

    def test_zero_cap_denies_granted_mode(self):
        info = self.auth("授权 REVIEW 调用，最多 0 次。")
        self.assertEqual(info["modes"]["REVIEW"], "denied")

    def test_noun_qing_is_not_request_tone(self):
        """“请求/申请”是名词，不能被当成请求语气（“请”按词判）。"""
        info = self.auth("提交评审请求由对方处理。")
        self.assertNotEqual(info["modes"]["REVIEW"], "granted")
        self.assertEqual(self.auth("请评审这份实现并优化最明显的问题。")
                         ["modes"]["REVIEW"], "granted")


class FindingFixTests(AuthzBase):
    """正式 REVIEW 的 Finding 定向回归（每条对应一次真实缺陷，不是新功能）。"""

    def started(self, *, intent: str = "交付可复核结果") -> dict:
        G.start_state(self.state_path, goal="交付可复核结果", contract=CONTRACT,
                      risk="low", task_id="t-fix", workspace=self.dir,
                      task_kind="mechanical", intent=intent,
                      test_policy={"required": False})
        return self.state()

    def ready_to_close(self) -> None:
        G.start_state(self.state_path, goal="交付可复核结果", contract=CONTRACT,
                      risk="low", task_id="t-close", workspace=self.dir,
                      task_kind="mechanical", intent="整理构建脚本",
                      test_policy={"required": False})
        state = self.state()
        G.register_evidence(state, "E1", kind="text", text="构建输出")
        G.save_state(self.state_path, state)
        G.record_criterion(self.state_path, "C1", "met", evidence_ids=["E1"])

    # F1：同原话重复登记不放大授权；意图次数用尽不回落显式台账
    def test_duplicate_grant_registration_is_idempotent(self):
        state = self.started()
        quote = "本轮授权一次指定 SOL 主模型的正式 REVIEW"
        first = G.grant_cognition_authorization(state, "REVIEW", quote=quote)
        second = G.grant_cognition_authorization(state, "REVIEW", quote=quote)
        self.assertEqual(first["grant_id"], second["grant_id"])
        self.assertEqual(len(state["cognition_authorization"]["grants"]), 1,
                         "重复执行同一条登记命令不得变成多次授权")
        self.assertEqual(first["source"], "caller-declared")

    def test_exhausted_intent_is_not_rescued_by_open_grant(self):
        state = self.started(intent="请评审并授权一次 REVIEW 调用。")
        self.assertEqual(RP.call_authorization(state)["budgets"]["REVIEW"], 1)
        G.grant_cognition_authorization(state, "REVIEW", count=5,
                                        quote="另一次独立授权")
        state["cognition_authorization"]["intent_usage"] = {"REVIEW": 1}
        decision = G.cognition_call_allowed(state, "REVIEW", dispatch="manual")
        self.assertFalse(decision["allowed"],
                         "意图写明的一次已用尽，不得被台账余额悄悄续上")
        self.assertEqual(decision["source"], "intent-exhausted")

    # F3：REVIEW 默认只发一次指定模型；--allow-fallback 才允许同一调用内的一次接管
    def test_review_chain_defaults_to_single_model(self):
        state = self.started()
        G.grant_cognition_authorization(state, "REVIEW", count=2,
                                        quote="本轮授权两次 REVIEW")
        G.save_state(self.state_path, state)
        chains: list[list[str]] = []

        def chain(**kwargs):
            chains.append(list(kwargs["chain"]))
            return review_result(), 0

        with mock.patch.object(CD, "_run_model_chain", side_effect=chain):
            code, _out, err = self.run_cli([
                "cognition-review", "--state", self.state_path,
                "--materials", self.materials_path])
            self.assertEqual(code, 0, err)
            code2, _out2, err2 = self.run_cli([
                "cognition-review", "--state", self.state_path,
                "--materials", self.materials_path, "--allow-fallback",
                "--force", "--trigger", "new-evidence",
                "--reason", "显式允许兜底接管"])
            self.assertEqual(code2, 0, err2)
        self.assertEqual(len(chains[0]), 1, "REVIEW 默认只有授权模型")
        self.assertEqual(len(chains[1]), 2, "--allow-fallback 显式允许一次接管")
        completed = [item for item in self.calls()
                     if item.get("status") == "completed"]
        self.assertTrue(completed[0]["authorization"]["fallback_disabled"])
        self.assertFalse(completed[1]["authorization"]["fallback_disabled"])
        self.assertEqual(completed[0]["authorization"]["authorized_model"],
                         CC.DEFAULT_MODEL)
        self.assertEqual(completed[0]["authorization"]["source"],
                         "explicit-grant")

    @staticmethod
    def provider_reply(**extra) -> str:
        payload = {"schema": CC.REVIEW_SCHEMA, "verdict": "pass",
                   "summary": "通过", "findings": [], "unverified": [],
                   "materials_reviewed": ["候选补丁"]}
        payload.update(extra)
        return json.dumps(payload, ensure_ascii=False)

    @classmethod
    def provider_response(cls, text: str) -> dict:
        return {"model": CC.DEFAULT_MODEL, "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 10, "output_tokens": 20},
                "reasoning": {"effort": "high", "mode": "standard"}}

    def authorized_state(self) -> None:
        state = self.started()
        G.grant_cognition_authorization(
            state, "REVIEW", count=2,
            quote="本轮授权指定 SOL 主模型的正式 REVIEW")
        G.save_state(self.state_path, state)

    def test_transport_level_single_authorized_request(self):
        """真实调用链，只在传输层设桩：成功时正好一次出站。"""
        self.authorized_state()
        posts: list[str] = []

        def post(_url, _key, body, _timeout, **_kwargs):
            posts.append(str(body.get("model") or ""))
            return self.provider_response(self.provider_reply())

        with mock.patch.object(CC, "resolve_api_key",
                               return_value="test-api-key"), \
                mock.patch.object(CC, "_post_once", side_effect=post):
            code, _out, err = self.run_cli([
                "cognition-review", "--state", self.state_path,
                "--materials", self.materials_path])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(posts), 1, "一次授权只允许一次出站请求")
        self.assertEqual(posts[0], CC.DEFAULT_MODEL)
        record = [item for item in self.calls()
                  if item.get("status") == "completed"][0]
        self.assertFalse(record["fallback_used"])
        self.assertTrue(record["authorization"]["fallback_disabled"])

    def test_transport_level_failure_does_not_append_outbound(self):
        """可归因故障默认不追加第二个出站请求；显式允许时才接管一次。"""
        self.authorized_state()

        def failing(*_args, **_kwargs):
            raise CC.CognitionUpstreamError(
                "cognition_http_error", "boom", http_status=502,
                error_class=CC.UPSTREAM_SERVER)

        posts = {"n": 0}

        def post(*_args, **_kwargs):
            posts["n"] += 1
            return failing()

        with mock.patch.object(CC, "resolve_api_key",
                               return_value="test-api-key"), \
                mock.patch.object(CC, "_post_once", side_effect=post):
            code, _out, _err = self.run_cli([
                "cognition-review", "--state", self.state_path,
                "--materials", self.materials_path])
        self.assertNotEqual(code, 0, "REVIEW 失败必须如实非零")
        self.assertEqual(posts["n"], 1, "默认不得为该次授权再发出站请求")

        with mock.patch.object(CC, "resolve_api_key",
                               return_value="test-api-key"), \
                mock.patch.object(CC, "_post_once", side_effect=post):
            code2, _out2, _err2 = self.run_cli([
                "cognition-review", "--state", self.state_path,
                "--materials", self.materials_path, "--allow-fallback",
                "--ignore-backoff", "--force", "--trigger", "new-evidence",
                "--reason", "显式允许一次兜底"])
        self.assertNotEqual(code2, 0)
        self.assertEqual(posts["n"], 3, "显式允许时主模型 + 一次接管")

    # F4：预检误放行时最终 Provider 边界仍按真实授权拒绝
    def test_final_gate_denies_when_schedule_precheck_misallows(self):
        fake = {"schema": RP.REVIEW_OPTIMIZATION_SCHEMA, "hit": True,
                "source": "simulated-mishit", "phrases": ["simulated"],
                "intent_chars": 6}
        with mock.patch.object(RP, "review_optimization", return_value=fake), \
                self.no_provider():
            code, _out, err = self.start(intent="修复构建失败。")
        self.assertEqual(code, 0, err)
        original = G.cognition_call_allowed
        seen = {"n": 0}

        def misallow(state, mode, **kwargs):
            seen["n"] += 1
            decision = original(state, mode, **kwargs)
            if seen["n"] == 1:  # 只让调度预检误放行，最终边界走真实判定
                decision["allowed"] = True
                decision["source"] = "simulated-precheck-misallow"
            return decision

        with mock.patch.object(G, "cognition_call_allowed",
                               side_effect=misallow), \
                self.no_provider() as calls:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                drive_code = CA.main(["drive", "--state", self.state_path,
                                      "--cognition", "auto"])
        self.assert_no_call(calls)
        self.assertNotIn(drive_code, (1,), err.getvalue())
        self.assertGreaterEqual(seen["n"], 2, "预检与最终边界各判定一次")
        self.assertTrue(any(row.get("source") == "not-authorized"
                            for row in self.denials()),
                        "最终边界必须留下真实拒绝记录")

    # F5：Dot 主导时自动 PLAN/CONSULT 在调用边界被拒，用户明确要求的 REVIEW 保留
    def test_dot_led_boundary_blocks_auto_plan_consult(self):
        state = self.started()
        state["lifecycle_owner"] = "dot"
        for mode in ("CONSULT", "PLAN"):
            decision = G.cognition_call_allowed(
                state, mode, dispatch="auto-obligation")
            self.assertFalse(decision["allowed"], mode)
            self.assertEqual(decision["source"], "dot-led")

    def test_dot_led_boundary_keeps_user_requested_review(self):
        state = self.started(intent="请评审并优化，授权一次 REVIEW 调用。")
        state["lifecycle_owner"] = "dot"
        forced = G.cognition_call_allowed(
            state, "REVIEW", dispatch="auto-obligation", forced=True)
        self.assertTrue(forced["allowed"])
        self.assertEqual(forced["source"], "intent")
        plain = G.cognition_call_allowed(state, "REVIEW",
                                          dispatch="auto-obligation")
        self.assertFalse(plain["allowed"])
        self.assertEqual(plain["source"], "dot-led")

    # F7：半个偏差字段不得被静默收口成无保留 PASS
    def test_partial_deviation_flags_rejected_by_cli(self):
        self.ready_to_close()
        code, _out, err = self.run_cli([
            "closure", "--state", self.state_path, "--close",
            "--cognition", "off", "--deviation-quote", "接受该偏差"])
        self.assertNotEqual(code, 0, "只给 --deviation-quote 必须拒绝")
        self.assertIn("--deviation", err)
        self.assertFalse(bool((self.state().get("closure") or {}).get("closed")))
        code2, _out2, err2 = self.run_cli([
            "closure", "--state", self.state_path, "--close",
            "--cognition", "off",
            "--deviation", "历史一次未授权调用保留原记录",
            "--deviation-accepted-by", "user",
            "--deviation-quote", "接受该偏差，但不得记为无保留 PASS"])
        self.assertEqual(code2, 0, err2)
        self.assertEqual(self.state()["closure"]["verdict"],
                         G.DEVIATION_VERDICT)

    # F9：累计拒绝与环内可见条数分开；台账余额不等于当前可调用
    def test_stats_distinguish_cumulative_from_recent_denials(self):
        state = self.started()
        for index in range(25):
            G.note_cognition_denial(state, {
                "mode": "REVIEW", "source": "not-authorized",
                "reason": f"第 {index} 次未授权尝试"})
        stats = G.authorization_stats([state])
        self.assertEqual(stats["denials_total"], 25)
        self.assertEqual(stats["denials_recent"], 20, "环按上限截断")
        self.assertEqual(stats["denials"], 25)
        summary = G.authorization_summary(state)
        self.assertEqual(summary["denials"], 25)
        self.assertEqual(summary["denials_recent"], 20)

    def test_summary_separates_balance_from_callable(self):
        state = self.started(intent="禁止新增 REVIEW 调用。")
        G.grant_cognition_authorization(state, "REVIEW",
                                        quote="某处补登的原话")
        summary = G.authorization_summary(state)
        self.assertTrue(summary["open_grants"], "台账上仍有余额")
        self.assertFalse(summary["callable"]["REVIEW"]["allowed"],
                         "但意图禁止优先，余额不等于当前可调用")


if __name__ == "__main__":
    unittest.main()
