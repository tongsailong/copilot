#!/usr/bin/env python3
"""v9.17 评审优化任务强制真实主模型认知（A–E 五组回归）。

覆盖：

A. 强制触发：普通简单任务仍在 T0 保持 0 调用；明确的评审优化任务不论等级
   （含 T0）都强制一个 A 窗口；普通“优化”不被误判；显式开关可覆盖识别；
   同任务不重复建义务。
B. 模型真实性：真实主模型答复满足义务；兜底降级如实标记且不核销义务；
   失败不核销；复用的身份口径与 `call_is_primary` 一致；不写死模型名。
C. 现场材料：强制义务的材料带用户原始意图、目标、合同与审查问题，且现场
   事实（Git 基线）按需附加。
D. 流程治理：评审优化仍是 advisory（不进入 Finding 台账、不建 REVIEW 义务、
   不改 T0 统计口径）；正式 REVIEW 的显式要求路径不变。
E. 验收事实：真实调用记录保留 requested/actual/fallback/attempt 与调用身份，
   采纳登记只记录事实，不因代码或测试通过推断采纳。

本文件所有认知通道都用替身，不发起任何真实模型请求。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import v6_support as F

G = F.G
import review_policy as RP  # noqa: E402
import cognition_call as CC  # noqa: E402
import cognition_schedule as SCH  # noqa: E402
import copilot_dispatch as CD  # noqa: E402

CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"
# 明确的评审请求：用户原始意图里是“评审 <对象>”的动作（v9.17.1 起只认原始意图
# 的评审动作，不再凭机制名或目标文字触发）。
REVIEW_OPT_INTENT = "请对当前工具函数做一次评审，并优化最明显的问题"
REVIEW_OPT_GOAL = REVIEW_OPT_INTENT
# 普通优化目标：只出现优化类词，不出现评审类词。
PLAIN_OPT_GOAL = "优化启动速度，缩短冷启动耗时"


def think_result(*, requested: str = CC.MODEL, actual: str = "",
                 fallback: bool = False, mode: str = "CONSULT") -> dict:
    """构造一次已完成的认知调用结果（默认真实主模型答复）。"""
    actual = actual or requested
    payload = {
        "schema": CC.THINK_SCHEMA, "mode": mode,
        "model": actual, "model_resolved": actual,
        "requested_model": requested, "actual_model": actual,
        "fallback_used": fallback, "attempts": 1, "attempt_count": 1,
        "reasoning_effort": "high", "reasoning_mode": "standard",
        "reasoning_resolved": {"effort": "high"}, "reasoning_verified": True,
        "zero_tool": True, "request_id": "req-1", "trace_id": "trace-1",
        "response_id": "resp-1", "materials_sha256": "e" * 64,
        "materials_chars": 10, "request_sha256": "r" * 64,
        "reply_text": "judgment: ok", "reply_sha256": "a" * 64,
        "reply_chars": 10, "usage": {"total_tokens": 42},
        "usage_available": True, "latency_ms": 1, "judgment": "先补测试",
        "essence": "缺少验证", "strategy": "先测后改", "tradeoffs": [],
        "risks": [], "priority": [], "verify": [], "reconsult": [],
        "unverified": [], "completed_at": G.now_iso(),
    }
    if mode == "REVIEW":
        payload.update({
            "schema": CC.REVIEW_SCHEMA, "verdict": "pass",
            "findings": [], "findings_count": {"blocking": 0, "major": 0,
                                              "minor": 0, "info": 0},
            "materials_reviewed": [], "verdict_adjusted": [],
        })
    return payload


class ReviewOptBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        self.contract_path = os.path.join(self.dir, "contract.md")
        with open(self.contract_path, "w", encoding="utf-8") as fh:
            fh.write(CONTRACT)

    # ── 状态构造 ─────────────────────────────────────────────────────────
    def start_state(self, *, goal: str = "交付可复核结果", kind: str = "docs",
                    risk: str = "low", intent: str = "",
                    review_opt: bool | None = None) -> dict:
        return G.start_state(
            self.state_path, goal=goal, contract=CONTRACT, risk=risk,
            task_id="review-opt-task", workspace=self.dir, task_kind=kind,
            intent=intent, review_opt=review_opt,
            test_policy={"required": False})

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def obligations(self, family: str = "") -> list[dict]:
        return [item for item in SCH.obligations(self.state())
                if isinstance(item, dict)
                and (not family or str(item.get("family")) == family)]

    def calls(self) -> list[dict]:
        return [item for item in self.state().get("cognition_calls") or []
                if isinstance(item, dict)]

    def sync(self, *, origin: str = "", policy: str = "advise") -> dict:
        state = self.state()
        synced = G.sync_cognition_schedule(
            state, advice=G.cognition_advice_summary(state),
            policy=policy, auto_execution=False, origin=origin)
        if synced["changes"]:
            G.save_state(self.state_path, state)
        return synced

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CD.main(argv)
        return code, out.getvalue(), err.getvalue()

    @contextlib.contextmanager
    def channel(self, *, auto: str = "on", error: Exception | None = None):
        calls = {"count": 0, "modes": []}

        def fake(mode: str):
            def run(*_args, **_kwargs):
                calls["count"] += 1
                calls["modes"].append(mode)
                if error is not None:
                    raise error
                return think_result(mode=mode)
            return run

        with mock.patch.dict(os.environ, {"COPILOT_COGNITION_AUTO": auto}), \
                mock.patch.object(CC, "run_consult", side_effect=fake("CONSULT")), \
                mock.patch.object(CC, "run_plan", side_effect=fake("PLAN")), \
                mock.patch.object(CC, "run_review", side_effect=fake("REVIEW")):
            yield calls

    def record_call(self, *, requested: str = CC.MODEL, actual: str = "",
                    fallback: bool = False, obligation_id: str = "",
                    mode: str = "REVIEW") -> dict:
        return G.record_cognition_call(
            self.state_path, think_result(requested=requested, actual=actual,
                                          fallback=fallback, mode=mode),
            mode=mode, materials_sha256="e" * 64, obligation_id=obligation_id)


# ── A. 强制触发 ───────────────────────────────────────────────────────────
class ForcedTriggerTests(ReviewOptBase):
    def test_plain_optimization_is_not_review_opt(self):
        """普通优化不是评审优化：T0 任务保持 0 调用、0 义务。"""
        self.start_state(goal=PLAIN_OPT_GOAL, kind="mechanical", risk="low")
        profile = RP.task_complexity(self.state())
        self.assertFalse(profile["review_optimization"]["hit"])
        self.assertFalse(profile["cognition_forced"])
        self.assertEqual(profile["tier"], "T0")
        self.assertEqual(profile["windows"], [])
        self.assertEqual(G.cognition_advice_summary(self.state())["action"],
                         "none")
        self.sync(origin="start")
        self.assertEqual(SCH.obligations(self.state()), [])
        self.assertEqual(SCH.task_stats(self.state())["metrics"]["expected"], 0)

    def test_t0_review_opt_forces_startup_review(self):
        """T0 评审优化任务：等级仍是 T0，但强制 A 窗口与主模型 REVIEW 义务。"""
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        state = self.state()
        profile = RP.task_complexity(state)
        self.assertEqual(profile["tier"], "T0")
        self.assertTrue(profile["review_optimization"]["hit"])
        self.assertEqual(profile["review_optimization"]["source"],
                         "intent-request")
        self.assertEqual(profile["windows"], ["A"])
        self.assertIn("评审优化", profile["tier_reason"])
        advice = G.cognition_advice_summary(state)
        # 专项三：评审优化执行的是独立 REVIEW，不再自动派生 CONSULT。
        self.assertEqual(advice["action"], "review")
        self.assertEqual(advice["mode"], "REVIEW")
        self.assertEqual(advice["family"], "A")
        self.assertTrue(advice["review_optimization_required"])
        self.assertTrue(advice["require_primary_model"])
        self.assertIn("评审优化", advice["reason"])
        self.sync(origin="start")
        rows = self.obligations("A")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["review_optimization"])
        self.assertTrue(rows[0]["require_primary_model"])
        stats = SCH.task_stats(self.state())
        self.assertTrue(stats["cognition_applicable"]
                        if "cognition_applicable" in stats else True)
        self.assertEqual(stats["coverage"]["startup"]["denominator"], 1)
        self.assertIn("评审优化", stats["coverage"]["startup"]["reason"])
        self.assertTrue(stats["cognition_forced"])

    def test_t2_review_opt_keeps_existing_windows(self):
        """非 T0 的评审优化任务不改变原窗口，只追加强制标记。"""
        self.start_state(goal="交付可复核结果", kind="standard", risk="high",
                         intent="请对这份实现做一次评审，并给出改进建议")
        profile = RP.task_complexity(self.state())
        self.assertEqual(profile["tier"], "T2")
        self.assertEqual(profile["windows"], ["A", "B", "E"])
        self.assertTrue(profile["review_optimization"]["hit"])
        self.assertEqual(profile["review_optimization"]["source"],
                         "intent-request")

    def test_explicit_flag_overrides_text_detection(self):
        """显式 --review-opt 强制、--no-review-opt 关闭（压掉误判）。"""
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         review_opt=True)
        profile = RP.task_complexity(self.state())
        self.assertTrue(profile["review_optimization"]["hit"])
        self.assertEqual(profile["review_optimization"]["source"], "explicit-on")
        self.assertEqual(profile["windows"], ["A"])

        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        path = os.path.join(other.name, "state.json")
        F.init_git_workspace(other.name)
        G.start_state(path, goal=REVIEW_OPT_GOAL, contract=CONTRACT,
                      risk="low", task_id="off-task", workspace=other.name,
                      task_kind="mechanical", review_opt=False,
                      test_policy={"required": False})
        off_state = G.load_state(path)
        off_profile = RP.task_complexity(off_state)
        self.assertFalse(off_profile["review_optimization"]["hit"])
        self.assertEqual(off_profile["review_optimization"]["source"],
                         "explicit-off")
        self.assertEqual(off_profile["windows"], [])

    def test_combo_detection_only_uses_original_intent(self):
        """评审请求只看用户原始意图：目标/合同文字不参与，意图缺失时不臆测。"""
        self.start_state(goal="整理说明", kind="mechanical", risk="low",
                         intent="请评审这次改动并优化")
        intent_profile = RP.task_complexity(self.state())
        self.assertTrue(intent_profile["review_optimization"]["hit"])
        self.assertEqual(intent_profile["review_optimization"]["source"],
                         "intent-request")

        not_hit = RP.review_optimization(
            {"goal": "请评审这次改动并优化", "intent": ""})
        self.assertFalse(not_hit["hit"])
        self.assertEqual(not_hit["source"], "none")

    def test_same_task_reuse_does_not_open_second_obligation(self):
        """同一任务同一窗口只建一条义务：真实答复后不再追加。"""
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        rows = self.obligations("A")
        self.assertEqual(len(rows), 1)
        self.record_call(obligation_id=rows[0]["obligation_id"])
        self.sync(origin="record")
        self.assertEqual(len(self.obligations("A")), 1)
        advice = G.cognition_advice_summary(self.state())
        self.assertNotEqual(advice.get("family"), "A")

    def test_auto_start_invokes_real_channel_once(self):
        """start --cognition auto：T0 评审优化任务真的发一次请求并记录。"""
        with self.channel() as calls:
            code, out, _err = self.run_cli([
                "start", "--state", self.state_path, "--goal", REVIEW_OPT_GOAL,
                "--contract-file", self.contract_path,
                "--task-kind", "mechanical", "--workspace", self.dir,
                "--intent", REVIEW_OPT_INTENT, "--cognition", "auto"])
        self.assertEqual(code, 0, out)
        self.assertEqual(calls["count"], 1)
        self.assertIn("评审优化任务：是", out)
        completed = [item for item in self.calls()
                     if item.get("status") == "completed"]
        self.assertEqual(len(completed), 1)
        record = completed[0]
        self.assertEqual(record["mode"], "REVIEW")
        self.assertEqual(record["dispatch"], "auto-obligation")
        self.assertEqual(record["cognition_family"], "A")
        self.assertTrue(record["primary_model_confirmed"])
        self.assertFalse(record["degraded"])
        obligation = self.obligations("A")[0]
        self.assertEqual(obligation["status"], "satisfied")
        self.assertEqual(obligation["source"], "executed")


# ── A4. 自动派发：强制义务不被 advise 静默降级 ──────────────────────────────
class AutoDispatchTests(ReviewOptBase):
    """评审优化强制义务必须真正进入 `auto-obligation` 路径（v9.17.1 P1-D）。

    真实 GUI 暴露的缺口：主代理常用 `--cognition advise`（任务级或命令级）保守
    避免自动付费，结果这条 `require_primary_model` 义务只被打印、由主代理手工执行，
    `dispatch` 记成 `manual-obligation`。`advise` 只应约束普通义务；强制义务只有
    显式 `off` 或用户取消才能阻止，且失败必须如实记录、不核销。
    """

    def _start(self, cognition: str | None) -> tuple[int, str, str]:
        argv = ["start", "--state", self.state_path, "--goal", REVIEW_OPT_GOAL,
                "--contract-file", self.contract_path,
                "--task-kind", "mechanical", "--workspace", self.dir,
                "--intent", REVIEW_OPT_INTENT]
        if cognition is not None:
            argv += ["--cognition", cognition]
        return self.run_cli(argv)

    def _completed(self) -> list[dict]:
        return [item for item in self.calls() if item.get("status") == "completed"]

    def test_default_policy_auto_dispatches(self):
        """省略 --cognition：任务默认 auto，A 义务自动执行并核销。"""
        with self.channel() as calls:
            code, _out, err = self._start(None)
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 1)
        record = self._completed()[0]
        self.assertEqual(record["dispatch"], "auto-obligation")
        self.assertTrue(record["primary_model_confirmed"])
        self.assertEqual(record["requested_model"], record["actual_model"])
        self.assertFalse(record["fallback_used"])
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["source"], "executed")

    def test_advise_does_not_downgrade_mandatory_obligation(self):
        """Agent 内部默认 advise：强制义务仍自动执行并核销，不落 manual。"""
        with self.channel() as calls:
            code, _out, err = self._start("advise")
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 1)
        record = self._completed()[0]
        self.assertEqual(record["dispatch"], "auto-obligation")
        self.assertNotEqual(record["dispatch"], "manual-obligation")
        self.assertTrue(record["primary_model_confirmed"])
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["source"], "executed")
        # 自动执行不等于改写用户的策略选择：任务级策略仍是 advise。
        self.assertEqual(self.state()["cognition_policy"]["value"], "advise")

    def test_advise_keeps_plain_obligation_manual(self):
        """普通任务 + advise：保持原行为（只给命令、不付费、无强制标记）。"""
        with self.channel() as calls:
            code, out, err = self.run_cli([
                "start", "--state", self.state_path, "--goal", "交付可复核结果",
                "--contract-file", self.contract_path,
                "--task-kind", "architecture", "--workspace", self.dir,
                "--cognition", "advise"])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 0)
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "due")
        self.assertFalse(row.get("require_primary_model"))
        self.assertIn("可直接执行", out)

    def test_off_still_blocks_mandatory_obligation(self):
        """显式关闭认知：尊重用户选择，强制义务也不自动执行。"""
        with self.channel() as calls:
            code, out, err = self._start("off")
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 0)
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "due")
        self.assertEqual(row["window"], "open")
        self.assertNotIn("可直接执行", out)

    def test_auto_dispatch_failure_is_recorded_not_satisfied(self):
        """自动派发失败：如实记录失败，不核销 SOL 义务、不伪造成功。"""
        with self.channel(
                error=CC.CognitionAuthError("auth", "bad key")) as calls:
            code, _out, err = self._start("advise")
        self.assertEqual(code, 0, err)  # CONSULT 失败只降级，不阻断工程
        self.assertEqual(calls["count"], 1)
        self.assertEqual(self._completed(), [])
        failed = [item for item in self.calls() if item.get("status") == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["dispatch"], "auto-obligation")
        row = self.obligations("A")[0]
        self.assertNotEqual(row["status"], "satisfied")
        self.assertTrue(row.get("failure"))


# ── B. 模型真实性 ─────────────────────────────────────────────────────────
# ── A2. 识别作用域：只读原始意图 ────────────────────────────────────────────
POSITIVE_INTENTS = (
    "请对这份实现做一次评审，并优化最明显的问题",
    "请你评审一下当前的调度逻辑，指出问题",
    "对当前实现做一次轻量评审。",
    "请审查我这次的改动，看看有没有缺陷",
    "帮我 review 一下这个模块的正确性",
    "Review the current implementation and identify improvements.",
    "请评审并优化这份方案",
    # “评审优化”作为动作（不是机制名）时也必须命中。
    "帮我评审优化一下当前代码",
)

NEGATIVE_INTENTS = (
    # 用户明确要求的 6 个负向案例：任务本身是“关于该机制的工作”，不是评审请求。
    "实现 Copilot 评审优化强制 SOL 功能",
    "修复 review-opt 调度机制",
    "介绍评审优化能力",
    "讨论如何设计评审优化系统",
    "更新评审优化相关文档",
    "优化 Copilot 启动速度",
    # 其它容易误判的近邻表达
    "实现代码评审功能",
    "介绍评审流程与规则",
    "检查构建是否成功",
    "文档中提到评审流程和优化方案",
    "implement review of the code",
)


class IntentScopeTests(ReviewOptBase):
    """P1-B：识别只看用户原始意图，机制名与“建设该机制”的任务不触发。

    v9.17 初版把 `--goal` 也算进识别，并把裸机制名当强短语，结果“实现/介绍/更新
    评审优化机制”这类任务会被判成评审请求（真实 GUI 里就是这条误判让主代理有理由
    拒绝建任务）。这里锁定收窄后的口径。
    """

    def detect(self, text: str) -> dict:
        return RP.review_optimization({"intent": text})

    def test_positive_intents_hit(self):
        for text in POSITIVE_INTENTS:
            with self.subTest(text=text):
                out = self.detect(text)
                self.assertTrue(out["hit"], text)
                self.assertIn(out["source"],
                              ("intent-request", "intent-executional"))

    def test_negative_intents_do_not_hit(self):
        for text in NEGATIVE_INTENTS:
            with self.subTest(text=text):
                out = self.detect(text)
                self.assertFalse(out["hit"], f"{text} → {out}")
                # 纯引用/讨论框架的子句会在 source 上写明 `intent-reference`
                # （v9.30.1：回顾与讨论不再被当成本轮评审请求）；两者都是不命中。
                self.assertIn(out["source"], ("none", "intent-reference"))

    def test_quoted_reference_does_not_create_paid_call(self):
        """引用/转述一段评审请求不是本轮要求：不建义务、不产生付费调用。

        开发“评审优化机制”时，用户常整段引用一段评审请求（例如作为验收输入示例）。
        识别只处理本轮的真实请求：引号内、且由“上一条/原文/示例…”引导的转述不参与
        判定，因此不会因此自动发起一次真实主模型调用。
        """
        intent = ("用户上一条说“请评审这段代码”，那已经完成了。"
                  "本轮只修复构建失败。")
        self.assertFalse(self.detect(intent)["hit"])
        with self.channel() as calls:
            code, _out, err = self.run_cli([
                "start", "--state", self.state_path, "--goal", "修复构建失败",
                "--contract-file", self.contract_path,
                "--task-kind", "mechanical", "--risk", "low",
                "--workspace", self.dir, "--intent", intent])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["count"], 0)
        self.assertEqual(self.obligations(), [])

    def test_gui_prompt_hits(self):
        out = self.detect(
            "请对当前 Copilot v9.17.0 的评审优化强制 SOL 调用机制进行一次轻量评审，"
            "检查自然语言识别、T0–T3 调度、SOL/Astra 模型身份和正式 REVIEW 边界，"
            "指出最值得改进的问题。本次只读工程源码、配置和文档，不修改任何工程文件。")
        self.assertTrue(out["hit"])
        self.assertEqual(out["source"], "intent-request")

    def test_goal_text_never_triggers_detection(self):
        # 目标是一句话摘要，可能是主代理自己写的：不能作为触发依据。
        self.assertFalse(RP.review_optimization(
            {"goal": "请对实现做一次评审"})["hit"])
        self.assertFalse(RP.review_optimization(
            {"goal": "评审并优化", "intent": "交付可复核结果"})["hit"])
        # 只有意图命中才成立。
        self.assertTrue(RP.review_optimization(
            {"goal": "交付可复核结果",
             "intent": "请对实现做一次评审"})["hit"])

    def test_explicit_flags_win(self):
        on = RP.review_optimization({"intent": "优化启动速度", "review_opt": True})
        self.assertEqual(on["source"], "explicit-on")
        self.assertTrue(on["hit"])
        off = RP.review_optimization(
            {"intent": "请对实现做一次评审", "review_opt": False})
        self.assertEqual(off["source"], "explicit-off")
        self.assertFalse(off["hit"])

    def test_hit_forces_a_window_even_at_t0(self):
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent="请对这份实现做一次评审")
        info = RP.task_complexity(self.state())
        self.assertEqual(info["tier"], "T0")
        self.assertIn("A", info["windows"])
        self.assertTrue(info["review_optimization"]["hit"])
        self.assertTrue(info["cognition_forced"])

    def test_negative_intent_keeps_t0_zero_calls(self):
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent="优化 Copilot 启动速度")
        info = RP.task_complexity(self.state())
        self.assertFalse(info["review_optimization"]["hit"])
        self.assertEqual(info["windows"], [])
        with self.channel() as calls:
            self.sync(origin="start")
        self.assertEqual(calls["count"], 0)
        self.assertEqual(self.obligations(), [])


class RecognitionTighteningTests(unittest.TestCase):
    """F1（2026-12-02 评审）：对象词误匹配与通用动词误报的定向反例。

    真实语料里 62 个命中中有 26 个是“提交前审查 diff”“检查 provider/ZCode”
    这类工程步骤；而“请评审系统架构”这种真实请求必须保留。这里只锁定行为，
    不引用内部实现标识符。
    """

    def detect(self, text: str) -> dict:
        return RP.review_optimization({"intent": text})

    def test_ascii_object_terms_need_word_boundary(self):
        for text in ("检查 provider 配置是否正确",
                     "核对 ZCode 的配置文件",
                     "确认 prompt 模板是否一致"):
            with self.subTest(text=text):
                self.assertFalse(self.detect(text)["hit"], text)

    def test_process_steps_and_nominal_forms_are_not_requests(self):
        for text in ("提交前审查完整 staged diff",
                     "推送前检查所有测试",
                     "不提交应用审核或发布",
                     "增长任务进入人工审核",
                     "核对 Skill 完整性检查结果",
                     "用 DesignWise 评审后实施修复",
                     "说明评审机制与评审流程的设计"):
            with self.subTest(text=text):
                self.assertFalse(self.detect(text)["hit"], text)

    def test_genuine_requests_survive_tightening(self):
        for text in ("请评审系统架构、技术选型与范围控制方案",
                     "帮我审查一下这个模块的正确性",
                     "请评审这份交付报告",
                     "帮我评审优化当前代码",
                     "Please review the PR diff."):
            with self.subTest(text=text):
                out = self.detect(text)
                self.assertTrue(out["hit"], text)
                self.assertIn(out["source"],
                              ("intent-request", "intent-executional"))

    def test_explicit_flags_still_win(self):
        self.assertTrue(self.detect("优化启动速度")["hit"] is False)
        self.assertEqual(
            RP.review_optimization({"intent": "优化启动速度",
                                    "review_opt": True})["source"],
            "explicit-on")
        self.assertEqual(
            RP.review_optimization({"intent": "请评审系统架构",
                                    "review_opt": False})["source"],
            "explicit-off")


# ── A3. 等级回归：T1/T2/T3 判定不变，只有 A 窗口被强制 ────────────────────
class TierRegressionTests(ReviewOptBase):
    """评审优化只追加 A 窗口，不改写 T1/T2/T3 的原有窗口集合。"""

    INTENT = "请对这份实现做一次评审，并优化最明显的问题"

    def test_t1_keeps_single_startup_window(self):
        self.start_state(kind="standard", intent=self.INTENT)
        info = RP.task_complexity(self.state())
        self.assertEqual(info["tier"], "T1")
        self.assertEqual(info["windows"], ["A"])
        advice = G.cognition_advice_summary(self.state())
        self.assertEqual(advice["family"], "A")
        self.assertTrue(advice.get("require_primary_model"))

    def test_t3_keeps_ab_e_without_extra_windows(self):
        self.start_state(kind="governance", intent=self.INTENT, risk="medium")
        info = RP.task_complexity(self.state())
        self.assertEqual(info["tier"], "T3")
        self.assertEqual(info["windows"], ["A", "B", "E"],
                         "评审优化不得增删 T3 的原有窗口")

    def test_forced_requirement_only_applies_to_a_window(self):
        self.start_state(kind="governance", intent=self.INTENT, risk="medium")
        self.sync(origin="start")
        items = self.obligations()
        self.assertEqual(len(items), 1, "start 只应物化当前 A 窗口的义务")
        self.assertEqual(items[0]["family"], "A")
        self.assertTrue(items[0]["require_primary_model"])


# ── B2. 强制标记单向升级（P1-C）────────────────────────────────────────────
class ObligationUpgradeTests(ReviewOptBase):
    """P1-C：既有义务随补录的评审优化意图升级，且永不降级、不重复付费。

    真实场景：任务先建、用户之后才补录/更正原始意图；或普通义务已被一次兜底答复
    “满足”。若刷新会降级、或重建第二条义务，强制要求就会被一次普通评估静默绕过。
    """

    PLAIN_INTENT = "实现 Copilot 评审优化强制 SOL 功能"

    def open_plain_obligation(self) -> dict:
        self.start_state(kind="feature", intent=self.PLAIN_INTENT)
        self.sync(origin="start")
        items = self.obligations()
        self.assertEqual(len(items), 1, items)
        self.assertFalse(items[0].get("require_primary_model"))
        return items[0]

    def upgrade_intent(self) -> None:
        G.record_intent(self.state_path, REVIEW_OPT_INTENT, replace=True)
        self.sync(origin="intent")

    def test_open_obligation_is_upgraded_in_place(self):
        before = self.open_plain_obligation()
        self.upgrade_intent()
        after = self.obligations()
        self.assertEqual(len(after), 1, "升级不得新建第二条件义务")
        self.assertEqual(after[0]["obligation_id"], before["obligation_id"])
        self.assertTrue(after[0]["require_primary_model"])
        self.assertTrue(after[0]["review_optimization"])
        self.assertTrue(after[0].get("upgraded_at"))
        self.assertIn("评审优化", after[0].get("upgrade_reason", ""))

    def test_repeated_refresh_is_idempotent(self):
        self.open_plain_obligation()
        self.upgrade_intent()
        first = dict(self.obligations()[0])
        for _ in range(3):
            self.sync(origin="drive")
        items = self.obligations()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["obligation_id"], first["obligation_id"])
        self.assertEqual(items[0]["upgraded_at"], first["upgraded_at"],
                         "重复刷新不得重写升级事实")

    def test_forced_flag_is_never_downgraded(self):
        self.open_plain_obligation()
        self.upgrade_intent()
        # 用户之后又把意图改回普通任务：普通刷新也不能降级已升级的义务。
        G.record_intent(self.state_path, self.PLAIN_INTENT, replace=True)
        self.sync(origin="plan")
        item = self.obligations()[0]
        self.assertTrue(item["require_primary_model"], "强制标记不得被普通刷新清除")
        self.assertTrue(item["review_optimization"])

    def test_closed_obligation_with_non_primary_answer_is_reopened(self):
        plain = self.open_plain_obligation()
        # 普通义务被一次兜底答复“满足”（此时它还不是强制义务）。
        self.record_call(requested=CC.MODEL, actual="gpt-6.2-astra",
                         fallback=True, obligation_id=plain["obligation_id"])
        closed = self.obligations()[0]
        self.assertEqual(closed["status"], "satisfied")
        self.assertEqual(closed["window"], "closed")
        self.upgrade_intent()
        reopened = self.obligations()[0]
        self.assertEqual(reopened["obligation_id"], closed["obligation_id"])
        self.assertEqual(reopened["window"], "open")
        self.assertEqual(reopened["status"], "due")
        self.assertEqual(reopened["reopen_count"], 1)
        self.assertEqual(reopened["call_id"], "")
        self.assertEqual(len(reopened["reopen_history"]), 1)
        self.assertTrue(reopened["require_primary_model"])

    def test_reopened_obligation_rejects_another_fallback(self):
        plain = self.open_plain_obligation()
        self.record_call(requested=CC.MODEL, actual="gpt-6.2-astra",
                         fallback=True, obligation_id=plain["obligation_id"])
        self.upgrade_intent()
        ob_id = self.obligations()[0]["obligation_id"]
        self.record_call(requested=CC.MODEL, actual="gpt-6.2-astra",
                         fallback=True, obligation_id=ob_id)
        item = self.obligations()[0]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["source"], "degraded-fallback")

    def test_primary_reuse_satisfies_upgraded_obligation(self):
        plain = self.open_plain_obligation()
        call = self.record_call(obligation_id=plain["obligation_id"])
        self.assertTrue(call)
        self.upgrade_intent()  # 既有答复本身就是真实主模型 → 不需要重开
        item = self.obligations()[0]
        self.assertEqual(item["status"], "satisfied")
        self.assertEqual(item["window"], "closed")
        self.assertEqual(item.get("reopen_count", 0), 0)
        self.assertTrue(item["require_primary_model"])

    def test_plain_then_upgraded_then_primary_call_settles(self):
        """契约要求的完整路径：先普通 A → 后补评审意图 → 升级 → 真实主模型答复核销。"""
        plain = self.open_plain_obligation()
        self.upgrade_intent()
        upgraded = self.obligations()[0]
        self.assertEqual(upgraded["obligation_id"], plain["obligation_id"])
        self.assertTrue(upgraded["require_primary_model"])
        self.assertEqual(upgraded["required_model"], CC.primary_model_identity())
        call = self.record_call(obligation_id=upgraded["obligation_id"])
        self.assertTrue(call)
        item = self.obligations()[0]
        self.assertEqual(item["status"], "satisfied")
        self.assertEqual(item["source"], "executed")
        self.assertEqual(item["call_id"], call["call_id"])
        self.assertEqual(item["required_model"], CC.primary_model_identity())

    def test_different_tasks_do_not_share_obligations(self):
        self.open_plain_obligation()
        other = os.path.join(self.dir, "other-state.json")
        other_contract = os.path.join(self.dir, "other-contract.md")
        with open(other_contract, "w", encoding="utf-8") as fh:
            fh.write(CONTRACT)
        G.start_state(other, goal="交付可复核结果", contract=CONTRACT,
                      risk="low", task_id="other-task", workspace=self.dir,
                      task_kind="feature", intent=self.PLAIN_INTENT,
                      test_policy={"required": False})
        other_state = G.load_state(other)
        G.sync_cognition_schedule(
            other_state, advice=G.cognition_advice_summary(other_state),
            policy="advise", auto_execution=False, origin="start")
        G.save_state(other, other_state)
        self.upgrade_intent()
        self.assertEqual(len(self.obligations()), 1)
        self.assertTrue(self.obligations()[0]["require_primary_model"])
        other_items = [item for item in SCH.obligations(G.load_state(other))
                       if isinstance(item, dict)]
        self.assertEqual(len(other_items), 1)
        self.assertFalse(other_items[0].get("require_primary_model"),
                         "另一个任务的义务不受影响")


class ModelTruthTests(ReviewOptBase):
    def setUp(self):
        super().setUp()
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        self.obligation_id = self.obligations("A")[0]["obligation_id"]

    def test_primary_call_satisfies_obligation(self):
        record = self.record_call(obligation_id=self.obligation_id)
        self.assertTrue(record["primary_model_confirmed"])
        self.assertFalse(record["degraded"])
        self.assertEqual(record["obligation_link"], "linked")
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["source"], "executed")
        self.assertEqual(row["call_id"], record["call_id"])

    def test_fallback_call_is_degraded_and_does_not_satisfy(self):
        """Astra 兜底成功也不核销评审优化义务，且如实标记降级。"""
        record = self.record_call(
            requested=CC.DEFAULT_MODEL, actual="gpt-6.2-astra", fallback=True,
            obligation_id=self.obligation_id)
        self.assertFalse(record["primary_model_confirmed"])
        self.assertTrue(record["degraded"])
        self.assertTrue(record.get("review_optimization_degraded"))
        self.assertEqual(record["obligation_link"], "degraded")
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["source"], "degraded-fallback")
        self.assertTrue(row["failure"])
        # 降级不等于满足：义务终态不是 satisfied。
        self.assertNotEqual(row["status"], "satisfied")

    def test_failure_record_does_not_satisfy(self):
        G.record_cognition_call_failure(
            self.state_path, mode="CONSULT", error_code="timeout",
            detail="上游超时", materials_sha256="e" * 64,
            model=CC.DEFAULT_MODEL, obligation_id=self.obligation_id,
            dispatch="auto-obligation", requested_model=CC.DEFAULT_MODEL,
            attempt_count=1)
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "failed")
        # 失败可审计（保留失败记录），但不能被当成一次成功答复。
        failed = [item for item in self.calls()
                  if item.get("status") == "failed"]
        self.assertEqual(len(failed), 1)
        self.assertFalse(any(item.get("status") == "completed"
                             for item in self.calls()))
        self.assertNotEqual(row["status"], "satisfied")

    def test_reuse_gate_rejects_fallback_conclusion(self):
        """同材料复用只在能证明真实主模型答复时核销：兜底与无记录都不算。"""
        degraded = self.record_call(
            requested=CC.DEFAULT_MODEL, actual="gpt-6.2-astra", fallback=True,
            obligation_id=self.obligation_id)
        primary = self.record_call(obligation_id="")
        state = self.state()
        # 重新打开同类义务（模拟兜底后仍未满足的窗口），复用判定必须拒绝降级结论。
        row = dict(self.obligations("A")[0])
        row.update({"window": "open", "status": "due", "finished_at": "",
                    "call_id": "", "reuse_of": "", "obligation_id": "SO99"})
        state.setdefault("cognition_schedule", {}).setdefault(
            "obligations", []).append(row)

        # 1) 复用记录是兜底降级：即使给出可定位的 call_id 也不能核销。
        G.sync_cognition_schedule(
            state, advice={"action": "reuse", "family": "A",
                           "event": "startup", "review_optimization": True,
                           "reuse_primary_ok": False,
                           "call_id": degraded["call_id"],
                           "covered": {"CONSULT": True}},
            policy="advise", auto_execution=False, origin="record")
        reopened = [item for item in SCH.obligations(state)
                    if item.get("window") == "open"
                    and item.get("require_primary_model")]
        self.assertTrue(reopened)
        for item in reopened:
            self.assertNotEqual(item.get("status"), "satisfied")

        # 2) 复用没有可定位的调用记录（subject-reuse）：无法证明模型身份，不核销。
        G.sync_cognition_schedule(
            state, advice={"action": "reuse", "family": "A",
                           "event": "startup", "review_optimization": True,
                           "reuse_primary_ok": True, "covered": {"CONSULT": True}},
            policy="advise", auto_execution=False, origin="record")
        row = [item for item in SCH.obligations(state)
               if item.get("obligation_id") == "SO99"][0]
        self.assertNotEqual(row.get("status"), "satisfied")

        # 3) 真实主模型答复（可定位 call_id 且模型身份一致）的复用可以核销。
        G.sync_cognition_schedule(
            state, advice={"action": "reuse", "family": "A",
                           "event": "startup", "review_optimization": True,
                           "reuse_primary_ok": True,
                           "call_id": primary["call_id"],
                           "covered": {"CONSULT": True}},
            policy="advise", auto_execution=False, origin="record")
        satisfied = [item for item in SCH.obligations(state)
                     if item.get("obligation_id") == "SO99"
                     and item.get("source") == "reuse"]
        self.assertTrue(satisfied)
        self.assertEqual(satisfied[0].get("status"), "satisfied")

    def test_call_is_primary_is_model_name_agnostic(self):
        """口径不写死 SOL：显式 Astra 的自身答复也算主模型答复。"""
        self.assertTrue(RP.call_is_primary(
            {"status": "completed", "requested_model": "gpt-6.2-astra",
             "actual_model": "gpt-6.2-astra", "fallback_used": False}))
        self.assertTrue(RP.call_is_primary(
            {"status": "completed", "requested_model": CC.DEFAULT_MODEL,
             "actual_model": CC.DEFAULT_MODEL, "fallback_used": False}))
        self.assertFalse(RP.call_is_primary(
            {"status": "completed", "requested_model": CC.DEFAULT_MODEL,
             "actual_model": "", "fallback_used": False}))
        self.assertFalse(RP.call_is_primary(
            {"status": "completed", "requested_model": CC.DEFAULT_MODEL,
             "actual_model": "gpt-6.2-astra", "fallback_used": False}))
        self.assertFalse(RP.call_is_primary(
            {"status": "failed", "requested_model": CC.DEFAULT_MODEL,
             "actual_model": CC.DEFAULT_MODEL}))
        self.assertFalse(RP.call_is_primary({}))


# ── C. 现场材料 ───────────────────────────────────────────────────────────
class MaterialsTests(ReviewOptBase):
    def test_forced_material_carries_intent_goal_contract_and_site(self):
        intent = "请对这次的认知调度代码做评审优化，并在下一次重大决策前给出结论"
        self.start_state(goal=REVIEW_OPT_GOAL, kind="mechanical", risk="low",
                         intent=intent)
        self.sync(origin="start")
        state = self.state()
        obligation = self.obligations("A")[0]
        site_out: dict = {}
        materials = SCH.build_materials(state, obligation, site=True,
                                        site_out=site_out)
        self.assertIn("用户原始任务意图", materials)
        self.assertIn(intent[:30], materials)
        self.assertIn(REVIEW_OPT_GOAL, materials)
        self.assertIn("完成条件", materials)
        self.assertIn("评审优化", materials)
        # 现场事实：Git 基线按需附加，不是任务状态的转储。
        self.assertIn("现场", materials)
        self.assertTrue(site_out)


# ── D. 流程治理 ───────────────────────────────────────────────────────────
class GovernanceBoundaryTests(ReviewOptBase):
    def test_review_opt_advice_stays_advisory(self):
        """评审优化走独立 REVIEW，但结论仍是 advisory：不进台账、不改阶段。"""
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        state = self.state()
        ledger = state.get("finding_ledger") or {}
        self.assertEqual(ledger.get("items") or [], [])
        # 未执行前没有调用记录；强制义务本身以 REVIEW 模式物化（独立评审，
        # 不再借用 CONSULT 通道）。
        self.assertEqual([item for item in self.calls()
                          if item.get("mode") == "REVIEW"], [])
        rows = self.obligations("A")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mode"], "REVIEW")
        self.assertTrue(rows[0]["require_primary_model"])
        self.assertIn(G.evaluate(state)["phase"], ("RUNNING", "PARTIAL"))

    def test_formal_review_request_path_unchanged(self):
        """用户明确要求正式 REVIEW 时仍走 REVIEW，评审优化识别不改变它。"""
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        advice = RP.cognition_advice(
            self.state(), calls=[], review_requested=True)
        self.assertEqual(advice["mode"], "REVIEW")
        self.assertEqual(advice["action"], "review")
        self.assertFalse(advice.get("review_optimization_required"))

    def test_explicit_review_opt_flag_in_cli(self):
        code, out, err = self.run_cli([
            "start", "--state", self.state_path, "--goal", "交付可复核结果",
            "--contract-file", self.contract_path, "--task-kind", "mechanical",
            "--workspace", self.dir, "--review-opt", "--cognition", "advise"])
        self.assertEqual(code, 0, err)
        self.assertIn("评审优化任务：是（来源：explicit-on）", out)
        self.assertTrue(self.state()["review_opt"])
        self.assertEqual(len(self.obligations("A")), 1)

    def test_no_review_opt_flag_suppresses_detection(self):
        code, out, err = self.run_cli([
            "start", "--state", self.state_path, "--goal", "交付可复核结果",
            "--contract-file", self.contract_path, "--task-kind", "mechanical",
            "--workspace", self.dir, "--intent", REVIEW_OPT_INTENT,
            "--no-review-opt", "--cognition", "advise"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("评审优化任务：是", out)
        self.assertFalse(self.state()["review_opt"])
        self.assertEqual(self.obligations("A"), [])


# ── E. 验收事实 ───────────────────────────────────────────────────────────
class AcceptanceTruthTests(ReviewOptBase):
    def test_call_identity_and_model_truth_fields_are_preserved(self):
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        obligation = self.obligations("A")[0]
        payload = think_result()
        payload.update({
            "site_digest": "7" * 16, "site_captured": True,
            "prompt_version": CC.PROMPT_VERSION,
            "usage": {"total_tokens": 1234}, "latency_ms": 4321,
            "stage": "understanding",
        })
        record = G.record_cognition_call(
            self.state_path, payload, mode="CONSULT",
            materials_sha256="e" * 64,
            obligation_id=obligation["obligation_id"])
        stored = [item for item in self.calls()
                  if item.get("call_id") == record["call_id"]][0]
        self.assertEqual(stored["mode"], "CONSULT")
        self.assertEqual(stored["status"], "completed")
        self.assertEqual(stored["task_id"], "review-opt-task")
        self.assertEqual(stored["family"], "A")
        self.assertEqual(stored["event"], "startup")
        self.assertEqual(stored["requested_model"], CC.DEFAULT_MODEL)
        self.assertEqual(stored["actual_model"], CC.DEFAULT_MODEL)
        self.assertFalse(stored["fallback_used"])
        self.assertEqual(stored["site_digest"], "7" * 16)
        self.assertEqual(stored["prompt_version"], CC.PROMPT_VERSION)
        self.assertEqual(stored["usage"], {"total_tokens": 1234})
        self.assertEqual(stored["latency_ms"], 4321)
        self.assertTrue(stored["primary_model_confirmed"])
        self.assertFalse(stored["degraded"])

    def test_acceptance_records_fact_only(self):
        """采纳登记只记录采纳事实，不因测试通过或义务满足被推断。"""
        self.start_state(goal="交付可复核结果", kind="mechanical", risk="low",
                         intent=REVIEW_OPT_INTENT)
        self.sync(origin="start")
        obligation = self.obligations("A")[0]
        record = self.record_call(obligation_id=obligation["obligation_id"])
        result = G.record_cognition_acceptance(
            self.state_path, record["call_id"], status="accepted",
            rationale="结论与实际实现一致，按建议调整了识别阈值")
        self.assertEqual(result["acceptance"]["status"], "accepted")
        # 采纳事实不能反向改写义务终态（义务由真实调用结算）。
        row = self.obligations("A")[0]
        self.assertEqual(row["status"], "satisfied")
        self.assertEqual(row["source"], "executed")


if __name__ == "__main__":
    unittest.main()
