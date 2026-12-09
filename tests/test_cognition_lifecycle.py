#!/usr/bin/env python3
"""v9.0.0 SOL-first 默认认知引擎回归：生命周期、路由、交接与主代理边界。

覆盖 v9 的核心契约：

1. 简单/机械任务 0 调用；未声明或非简单任务默认进入 SOL 认知流程。
2. 生命周期：启动 CONSULT → 调查后 PLAN → 执行期新信号动态 CONSULT →
   高复杂任务阶段复盘 → 收口综合判断。
3. 同一合同内无新信息不重复；计划/合同实质变化或用户明确要求才追加。
4. 输出交回 ZCode：建议进入 evaluate/next_commands，不派生工作项、不改门禁；
   采纳结论由主代理用 cognition-accept 显式登记。
5. 失败只降级：真实失败被记录，任务继续推进，不伪造完成。
6. PARTIAL 恢复复用既有结论；项级阻塞不冻结其余工作；正式 REVIEW 仅用户授权。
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
import review_policy as RP  # noqa: E402  v6_support 已把 scripts/ 加入 sys.path
import cognition_call as CC  # noqa: E402
import cognition_schedule as SCH  # noqa: E402
import copilot_dispatch as CD  # noqa: E402

CONTRACT = """## 完成条件
- 产出可复核的结果文件
"""


class CognitionLifecycleBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        self.materials = os.path.join(self.dir, "materials.md")
        with open(self.materials, "w", encoding="utf-8") as fh:
            fh.write("## 现场事实\n- 已核实入口与现状\n")

    def start(self, *, risk: str = "medium", kind: str = "standard",
              triggers: list[str] | None = None) -> str:
        G.start_state(
            self.state_path, goal="交付可复核结果", contract=CONTRACT,
            risk=risk, task_id="sol-first", workspace=self.dir,
            task_kind=kind, triggers=triggers,
            test_policy={"required": False} if risk == "high" else None)
        F.allow_cognition(self.state_path)
        return self.state_path

    def plan(self, actions: int, *, deps: bool = False) -> None:
        items = []
        for index in range(1, actions + 1):
            item = {"id": f"A{index}", "title": f"工作{index}",
                    "goal": f"目标{index}", "expected_evidence": "证据"}
            if deps and index > 1:
                item["depends_on"] = [f"A{index - 1}"]
            items.append(item)
        G.plan_state(self.state_path, {"summary": "计划", "actions": items})

    def evidence(self, modules: int = 1, count: int | None = None) -> list[str]:
        total = count or max(modules, 1)
        state = G.load_state(self.state_path)
        ids = []
        for index in range(total):
            folder = os.path.join(self.dir, f"mod{index % max(modules, 1) + 1}")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"e{index}.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"证据{index}\n")
            eid = G.next_evidence_id(state)
            G.register_evidence(state, eid, file_path=path, note="测试证据")
            ids.append(eid)
        G.save_state(self.state_path, state)
        return ids

    def done(self, count: int) -> None:
        ids = self.evidence()
        state = G.load_state(self.state_path)
        for action in (state.get("actions") or [])[:count]:
            G.record_action(self.state_path, action["id"], status="done",
                            result="完成", evidence_ids=[ids[0]])

    def close_all(self) -> None:
        ids = self.evidence()
        state = G.load_state(self.state_path)
        for action in state.get("actions") or []:
            G.record_action(self.state_path, action["id"], status="done",
                            result="完成", evidence_ids=[ids[0]])
        state = G.load_state(self.state_path)
        for criterion in state["contract"]["criteria"]:
            G.record_criterion(self.state_path, criterion["criterion_id"],
                               "met", evidence_ids=[ids[0]])

    def record(self, mode: str, *, signals: list[str] | None = None,
               stage: str = "", progress_digest: str = "",
               trigger: str = "", contract: str | None = None,
               usage: dict | None = None, latency_ms: int | None = None,
               status: str = "completed") -> dict:
        state = G.load_state(self.state_path)
        call = {
            "call_id": f"SC{mode.lower()}{len(state.get('cognition_calls') or [])}",
            "mode": mode,
            "status": status,
            "stage": stage,
            "progress_digest": progress_digest,
            "trigger": trigger,
            "question": "本次需要判断的事项",
            "contract_sha256": contract
            if contract is not None else state.get("contract_sha256") or "",
            "materials_sha256": "m" * 64,
            "summary": "建议",
            "verdict": "pass" if mode == "REVIEW" else "",
            "findings": [],
            "findings_count": {},
            "completed_at": G.now_iso(),
        }
        if signals is not None:
            call["complexity"] = "medium"
            call["complexity_signals"] = list(signals)
        if usage is not None:
            call["usage"] = usage
        if latency_ms is not None:
            call["latency_ms"] = latency_ms
        return G.record_cognition_call(self.state_path, call, mode=mode,
                                 materials_sha256="m" * 64, trigger=trigger)

    def advice(self, **kwargs) -> dict:
        return G.cognition_advice_summary(G.load_state(self.state_path), **kwargs)

    def inject_replan(self) -> None:
        """模拟主代理登记重规划：AUTO-REPLAN 是升级型信号，但不属于计划项。"""
        state = G.load_state(self.state_path)
        state.setdefault("actions", []).append({
            "id": "AUTO-REPLAN-1", "title": "重规划", "goal": "重规划",
            "status": "pending", "origin": "replan"})
        G.save_state(self.state_path, state)

    def run_consult(self, *, result=None, error=None, json_output: bool = True):
        """在本进程内执行 cognition-consult，可注入成功结果或真实失败。"""
        args = argparse.Namespace(
            state=self.state_path, materials=self.materials,
            question="该方案是否可行？", stage="", reason="", trigger="",
            force=False, dry_run=False, list=False, json=json_output,
            timeout=5, max_output_tokens=100, audit_log="", output_dir="",
            knowledge_file="")
        out, err = io.StringIO(), io.StringIO()
        patch = (mock.patch("cognition_call.run_consult", return_value=dict(result))
                 if result is not None else
                 mock.patch("cognition_call.run_consult", side_effect=error))
        with patch, contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = CD.cmd_cognition_consult(args)
        return code, out.getvalue(), err.getvalue()


class RoutingTests(CognitionLifecycleBase):
    def test_simple_mechanical_task_gets_zero_calls(self):
        self.start(risk="low", kind="trivial")
        self.plan(1)
        self.evidence()
        advice = self.advice()
        self.assertEqual(advice["action"], "none")
        self.assertEqual(advice["recommended_action"], "not_needed")
        self.assertFalse([cmd for cmd in
                          G.evaluate(G.load_state(self.state_path)).get(
                              "next_commands") or [] if "sol-" in cmd])

    def test_undeclared_standard_task_is_t1_startup_consult(self):
        # 未声明 task_kind（standard）＋默认 risk=medium 不构成中/高价值信号，
        # 因此不升级 T2/T3；但也不是显式机械类型，性质无法可靠分类时按 T1
        # 给一次启动判断，而不是直接 0 调用。
        self.start()
        state = G.load_state(self.state_path)
        advice = self.advice()
        self.assertEqual(advice["task_kind"], "standard")
        self.assertEqual(advice["tier"], "T1")
        self.assertEqual(advice["action"], "consult")
        self.assertEqual(advice["family"], "A")
        self.assertEqual(advice["mode"], "CONSULT")
        self.assertIn("cognition-consult", advice["command"])
        synced = G.sync_cognition_schedule(state, advice=advice)
        self.assertTrue(synced["changes"])
        families = [row["family"] for row in SCH.obligations(state)]
        self.assertEqual(families, ["A"])

    def test_plan_is_suggested_after_investigation(self):
        # 方案价值的来源是真实信号（这里声明核心逻辑触发），不是工作项数量。
        self.start(kind="feature", triggers=["core-logic"])
        self.record("CONSULT")
        self.plan(2)
        self.evidence()
        advice = self.advice()
        self.assertEqual(advice["action"], "plan")
        self.assertEqual(advice["mode"], "PLAN")
        self.assertEqual(advice["stage"], "planning")
        self.assertIn("cognition-plan", advice["command"])
        self.assertIn("--question", advice["command"])

    def test_product_design_gets_default_consult(self):
        self.start(kind="product-design")
        advice = self.advice()
        self.assertEqual(advice["tier"], "T3")
        self.assertEqual(advice["action"], "consult")
        self.assertEqual(advice["stage"], "understanding")
        self.assertIn("认知等级 T3", advice["reason"])

    def test_architecture_task_gets_consult_then_plan(self):
        self.start(kind="architecture")
        first = self.advice()
        self.assertEqual(first["action"], "consult")
        self.record("CONSULT")
        self.plan(1)  # 架构类任务即使只有一个计划项也属于需要规划的类型
        self.evidence()
        second = self.advice()
        self.assertEqual(second["action"], "plan")
        self.assertEqual(second["mode"], "PLAN")

    def test_declared_trigger_is_a_signal_but_not_a_gate(self):
        self.start(risk="low", kind="feature", triggers=["architecture"])
        profile = self.advice()["complexity"]
        self.assertIn("declared-trigger", profile["signal_codes"])
        self.assertEqual(profile["level"], "medium")

    def test_new_escalation_signal_allows_dynamic_consult(self):
        self.start(kind="feature")
        self.record("CONSULT", signals=["multi-module"])
        self.plan(2)
        self.evidence(modules=2, count=2)
        self.record("PLAN", signals=["multi-module"])
        self.inject_replan()
        advice = self.advice()
        self.assertEqual(advice["action"], "consult")
        self.assertEqual(advice["phase"], "development")
        self.assertIn("replan-history", advice["new_signals"])
        self.assertIn("--force", advice["command"])

    def test_ordinary_execution_steps_do_not_trigger(self):
        self.start(kind="feature", triggers=["core-logic"])
        self.record("CONSULT", signals=[])
        self.plan(3)
        self.evidence()
        self.record("PLAN", signals=[])
        self.done(1)
        self.assertEqual(self.advice()["action"], "reuse")

    def test_no_repeat_without_new_information(self):
        self.start(kind="feature", triggers=["core-logic"])
        self.record("CONSULT", signals=[])
        self.plan(3)
        self.evidence()
        self.record("PLAN", signals=[])
        self.done(2)
        advice = self.advice()
        self.assertEqual(advice["action"], "reuse")
        self.assertEqual(advice["command"], "")

    def test_contract_change_allows_new_plan(self):
        self.start(kind="feature", triggers=["core-logic"])
        self.record("CONSULT")
        self.plan(2)
        self.evidence()
        self.assertEqual(self.advice()["action"], "plan")
        self.record("PLAN")
        self.assertEqual(self.advice()["action"], "reuse")
        # 计划/合同实质变化后，旧记录不再覆盖当前合同：先重新 CONSULT 理解，
        # 再允许新的 PLAN；不能用旧结论冒充已覆盖。
        G.amend_contract(self.state_path,
                         contract=CONTRACT + "- 新增：交付迁移说明\n")
        after = self.advice()
        self.assertEqual(after["action"], "consult")
        self.assertTrue(after["second_round"])
        self.record("CONSULT", signals=[])
        replanned = self.advice()
        self.assertEqual(replanned["action"], "plan")
        self.assertTrue(replanned["second_round"])
        self.assertIn("--force", replanned["command"])

    def test_new_decision_is_reconsulted_on_user_request(self):
        self.start(kind="feature")
        self.record("CONSULT", signals=[])
        self.plan(2)
        self.evidence()
        self.record("PLAN", signals=[])
        advice = self.advice(user_request=True)
        self.assertEqual(advice["action"], "consult")
        self.assertEqual(advice["mode"], "CONSULT")
        self.assertIn("--force", advice["command"])
        self.assertIn("user-request", advice["trigger"])


class HandoffTests(CognitionLifecycleBase):
    def test_advice_is_handed_back_to_zcode_without_creating_work(self):
        self.start(kind="architecture")
        state = G.load_state(self.state_path)
        evaluation = G.evaluate(state)
        self.assertEqual(evaluation["cognition"]["action"], "consult")
        self.assertTrue(any("cognition-consult" in cmd
                            for cmd in evaluation.get("next_commands") or []))
        # 建议不派生工作项：derive_work 只处理真实缺口。
        G.derive_work(state)
        state = G.load_state(self.state_path)
        self.assertFalse([item for item in state.get("actions") or []
                          if "SOL" in str(item.get("id") or "")])

    def test_acceptance_is_explicit_and_does_not_change_state(self):
        self.start(kind="feature")
        first = self.record("CONSULT")
        second = self.record("PLAN")
        third = self.record("CONSULT")
        G.record_cognition_acceptance(self.state_path, G.cognition_call_id(first),
                                status="accepted", note="采纳目标理解")
        G.record_cognition_acceptance(self.state_path, G.cognition_call_id(second),
                                status="modified", note="只采纳优先级",
                                reason="原方案范围过大",
                                delta="去掉范围过大的部分")
        G.record_cognition_acceptance(self.state_path, G.cognition_call_id(third),
                                status="rejected", reason="与现场证据冲突")
        state = G.load_state(self.state_path)
        self.assertEqual([item["acceptance"]["status"]
                          for item in state["cognition_calls"]],
                         ["accepted", "modified", "rejected"])
        self.assertEqual(G.evaluate(state)["phase"], "PARTIAL")
        metrics = G.review_metrics(state)["cognition"]
        self.assertEqual(metrics["acceptance"],
                         {"accepted": 1, "modified": 1, "rejected": 1,
                          "pending": 0})
        self.assertEqual(metrics["adopted"], 2)

    def test_acceptance_allows_optional_work_item_cross_references(self):
        self.start(kind="feature")
        self.plan(1)
        call = self.record("CONSULT")
        result = G.record_cognition_acceptance(
            self.state_path, G.cognition_call_id(call), status="accepted",
            decision="先实现 A1", rationale="与调查结论一致",
            work_item_refs=["A1", "A-missing"])
        entry = result["acceptance"]
        self.assertEqual(entry["work_item_refs"], ["A1"])
        self.assertEqual(entry["work_item_resolution"], {
            "linked": ["A1"], "unresolved": ["A-missing"]})
        self.assertNotEqual(G.evaluate(G.load_state(self.state_path))["phase"],
                            "BLOCKED")
        self.assertEqual(G.review_metrics(G.load_state(self.state_path))
                         ["cognition"]["acceptance"]["accepted"], 1)

    def test_acceptance_requires_completed_call(self):
        self.start(kind="feature")
        failed = G.record_cognition_call_failure(
            self.state_path, mode="CONSULT", error_code="cognition_timeout")
        with self.assertRaises(G.GovernanceError):
            G.record_cognition_acceptance(self.state_path, failed["call_id"],
                                    status="accepted")

    def test_zero_tool_for_every_mode(self):
        for mode in CC.CALL_MODES:
            with self.subTest(mode=mode):
                payload = CC.build_payload("材料", mode=mode)
                self.assertNotIn("tools", payload)
                self.assertNotIn("functions", payload)
                self.assertEqual(payload["tool_choice"], "none")
                self.assertEqual(payload["reasoning"], {"effort": "high"})
                CC.assert_zero_tool(payload)

    def test_consult_reply_contains_cognitive_superset(self):
        parsed = CC.parse_think_output(
            json.dumps({"schema": CC.THINK_SCHEMA, "judgment": "先验证",
                        "goal_understanding": "交付可靠结果",
                        "essence": "缺少端到端验证", "strategy": "先补测试",
                        "alternatives": ["直接合并"],
                        "tradeoffs": ["速度换验证"],
                        "risks": ["遗漏集成路径"],
                        "priority": ["P1 测试"],
                        "investigation": ["检查调用方"],
                        "phase_goals": ["阶段一完成验证"],
                        "assumptions": ["现有接口稳定"],
                        "omissions": ["未覆盖回滚"],
                        "decisions": ["是否扩大范围"],
                        "verify": ["定向测试通过"],
                        "reconsult": ["出现并发写入"],
                        "unverified": []}, ensure_ascii=False))
        self.assertEqual(parsed["judgment"], "先验证")
        self.assertEqual(parsed["alternatives"], ["直接合并"])


class AcceptanceEvidenceTests(CognitionLifecycleBase):
    """采纳记录 v2：实际决策/理由/多证据关联、非阻断提示与历史兼容。"""

    def accept(self, call, **kwargs) -> dict:
        return G.record_cognition_acceptance(
            self.state_path, G.cognition_call_id(call), **kwargs)

    def quality(self) -> dict:
        return G.review_metrics(
            G.load_state(self.state_path))["cognition"]["acceptance_quality"]

    def test_v2_record_links_registered_evidence_and_tracks_advice(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        first, second = self.evidence(count=2)
        result = self.accept(
            call, status="accepted", decision="按建议先调查再实施",
            rationale="现场证据支持该路线", evidence_refs=[f"{first},{second}"],
            evidence_note="测试与现场一致")
        entry = result["acceptance"]
        self.assertEqual(entry["schema"], G.ACCEPTANCE_SCHEMA)
        self.assertEqual(entry["evidence_refs"], [first, second])
        self.assertEqual(entry["evidence_resolution"],
                         {"linked": [first, second], "unresolved": [],
                          "archived": []})
        self.assertEqual(result["evidence_status"], "linked")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["hints"], [])
        self.assertTrue(G.acceptance_is_complete(entry))
        # 原建议沿 call_id 引用，不复制正文。
        self.assertEqual(entry["advice_ref"]["call_id"], G.cognition_call_id(call))
        self.assertEqual(entry["advice_ref"]["judgment"], "建议")
        self.assertNotIn("summary", entry)
        event = [h for h in G.load_state(self.state_path)["history"]
                 if h["event"] == "cognition_call_acceptance"][-1]
        self.assertEqual(event["detail"]["evidence_refs"], [first, second])
        self.assertEqual(event["detail"]["evidence_status"], "linked")
        self.assertTrue(event["detail"]["decision_recorded"])

    def test_unregistered_evidence_stays_pending_and_is_not_blocking(self):
        self.start(kind="feature")
        call = self.record("PLAN")
        first = self.evidence()[0]
        result = self.accept(
            call, status="modified", decision="只采纳排序建议",
            rationale="原方案范围过大", delta="去掉新增模块",
            evidence_refs=[first, "E9"])
        self.assertEqual(result["evidence_status"], "partial")
        self.assertIn("evidence_unregistered", result["warnings"])
        self.assertTrue(result["hints"])
        entry = result["acceptance"]
        self.assertEqual(entry["evidence_resolution"]["unresolved"], ["E9"])
        self.assertEqual(entry["registration_count"], 1)
        # 未登记引用不自动补登记，也不进入状态证据表。
        ids = [item["id"] for item in G.load_state(self.state_path)["evidence"]]
        self.assertNotIn("E9", ids)
        quality = self.quality()
        self.assertEqual(quality["records"], 1)
        self.assertEqual(quality["unresolved_records"], 1)
        self.assertEqual(quality["complete_rate"], 1.0)
        self.assertEqual(quality["evidence_link_rate"], 1.0)

    def test_missing_evidence_is_recorded_as_is(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        result = self.accept(
            call, status="rejected", decision="不采纳原路线",
            rationale="与现场证据冲突")
        self.assertEqual(result["evidence_status"], "none")
        self.assertIn("evidence_missing", result["warnings"])
        self.assertTrue(result["hints"])
        self.assertTrue(G.acceptance_is_complete(result["acceptance"]))
        state = G.load_state(self.state_path)
        self.assertEqual(state["cognition_calls"][0]["acceptance"]["status"],
                         "rejected")
        quality = self.quality()
        self.assertEqual(quality["no_evidence"], 1)
        self.assertEqual(quality["evidence_link_rate"], 0.0)

    def test_source_reference_without_evidence_is_allowed(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        result = self.accept(
            call, status="modified", decision="分两阶段实施",
            rationale="降低回归风险", delta="延后批量迁移",
            source_refs=["报告 §3 差异分析", "src/app/flow.py:120"])
        self.assertEqual(result["evidence_status"], "source_only")
        self.assertNotIn("evidence_missing", result["warnings"])
        self.assertEqual(result["acceptance"]["source_refs"],
                         ["报告 §3 差异分析", "src/app/flow.py:120"])
        self.assertEqual(self.quality()["source_only"], 1)
        self.assertEqual(self.quality()["no_evidence"], 0)

    def test_modified_without_delta_is_rejected_before_write(self):
        self.start(kind="feature")
        call = self.record("PLAN")
        before = G.load_state(self.state_path)
        with self.assertRaises(G.GovernanceError) as ctx:
            self.accept(call, status="modified",
                        decision="调整执行顺序",
                        rationale="先做低风险项")
        self.assertIn("--delta", str(ctx.exception))
        # 失败发生在写入前：磁盘状态不变，不会留下半条采纳记录。
        after = G.load_state(self.state_path)
        self.assertEqual(after["cognition_calls"][0].get("acceptance"),
                         {"status": "pending"})
        self.assertEqual(before.get("save_seq"), after.get("save_seq"))
        self.assertEqual(self.quality()["modified"], 0)

    def test_legacy_modified_without_delta_still_shows_incomplete(self):
        """历史记录只读：既有缺 delta 的结论不被改判，但仍按口径算不完整。"""
        self.start(kind="feature")
        call = self.record("PLAN")
        state = G.load_state(self.state_path)
        record = [item for item in state["cognition_calls"]
                  if G.cognition_call_id(item) == G.cognition_call_id(call)][0]
        record["acceptance"] = {
            "schema": "copilot-cognition-acceptance/v2",
            "status": "modified", "decision": "旧记录", "rationale": "旧记录",
            "delta": "", "at": "2026-01-01T00:00:00+00:00",
            "first_registered_at": "2026-01-01T00:00:00+00:00",
            "registration_count": 1,
        }
        G.save_state(self.state_path, state)
        quality = self.quality()
        self.assertEqual(quality["modified"], 1)
        self.assertEqual(quality["modified_with_delta"], 0)
        self.assertFalse(G.acceptance_is_complete(
            G.load_state(self.state_path)["cognition_calls"][0]["acceptance"]))

    def test_archived_evidence_is_reported_but_not_linked(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        first = self.evidence()[0]
        state = G.load_state(self.state_path)
        G.drop_evidence(state, first, "已被新证据替代")
        G.save_state(self.state_path, state)
        result = self.accept(call, status="accepted", decision="采纳",
                             rationale="证据充分", evidence_refs=[first])
        self.assertEqual(result["evidence_status"], "archived_only")
        self.assertIn("evidence_archived", result["warnings"])
        self.assertEqual(result["acceptance"]["evidence_resolution"],
                         {"linked": [], "unresolved": [], "archived": [first]})
        quality = self.quality()
        self.assertEqual(quality["archived_records"], 1)
        self.assertEqual(quality["evidence_linked"], 0)

    def test_work_item_refs_are_optional_and_unresolved_is_nonblocking(self):
        self.start(kind="feature")
        self.plan(1)
        call = self.record("CONSULT")
        result = self.accept(
            call, status="accepted", decision="沿计划推进",
            rationale="当前证据支持", work_item_refs=["A1", "A9"])
        resolution = result["acceptance"]["work_item_resolution"]
        self.assertEqual(resolution,
                         {"linked": ["A1"], "unresolved": ["A9"]})
        self.assertEqual(self.quality()["records"], 1)
        self.assertNotEqual(G.evaluate(G.load_state(self.state_path))["phase"],
                            "BLOCKED")

    def test_invalid_evidence_id_is_rejected(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        for bad in ("E0", "X1", "E1.5"):
            with self.subTest(ref=bad):
                with self.assertRaises(G.GovernanceError):
                    self.accept(call, status="accepted", decision="采纳",
                                evidence_refs=[bad])

    def test_reregistration_keeps_history_snapshot_and_counts_once(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        first = self.accept(call, status="accepted", decision="按建议执行",
                            rationale="现场一致")
        stamp = first["acceptance"]["at"]
        second = self.accept(call, status="rejected", decision="暂不执行",
                             rationale="范围变化")
        entry = second["acceptance"]
        self.assertEqual(entry["registration_count"], 2)
        self.assertEqual(entry["first_registered_at"], stamp)
        self.assertEqual(entry["decision"], "暂不执行")
        state = G.load_state(self.state_path)
        events = [h for h in state["history"]
                  if h["event"] == "cognition_call_acceptance"]
        self.assertEqual([e["detail"]["status"] for e in events],
                         ["accepted", "rejected"])
        # 第一次登记快照未被改写：历史里仍可还原上一版决定。
        self.assertEqual(events[0]["detail"]["acceptance"]["decision"],
                         "按建议执行")
        self.assertEqual(state["cognition_calls"][0]["acceptance"]["status"],
                         "rejected")
        metrics = G.review_metrics(state)["cognition"]
        self.assertEqual(metrics["acceptance"],
                         {"accepted": 0, "modified": 0, "rejected": 1,
                          "pending": 0})
        self.assertEqual(metrics["acceptance_quality"]["records"], 1)

    def test_legacy_acceptance_is_readable_and_excluded_from_quality(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        state = G.load_state(self.state_path)
        legacy_at = G.now_iso()
        state["cognition_calls"][0]["acceptance"] = {
            "status": "accepted", "note": "旧记录", "reason": "",
            "decided_by": "zcode", "at": legacy_at,
            "basis": "zcode-judgment"}
        G.save_state(self.state_path, state)
        quality = self.quality()
        self.assertEqual(quality["records"], 0)
        self.assertEqual(quality["legacy_records"], 1)
        self.assertIsNone(quality["complete_rate"])
        self.assertIsNone(quality["evidence_link_rate"])
        metrics = G.review_metrics(state)["cognition"]
        self.assertEqual(metrics["acceptance"]["accepted"], 1)
        self.assertEqual(metrics["adopted"], 1)
        self.assertEqual(
            G.acceptance_evidence_status(
                state["cognition_calls"][0]["acceptance"]), "unrecorded")
        self.assertFalse(G.acceptance_is_complete(
            state["cognition_calls"][0]["acceptance"]))
        # 历史记录仍可重新登记为 v2（当前为准，旧值不被隐式继承）。
        result = self.accept(call, status="accepted", decision="采纳",
                             rationale="复核后确认")
        self.assertEqual(result["acceptance"]["schema"],
                         G.ACCEPTANCE_SCHEMA)
        # first_registered_at 沿用历史登记时间；registration_count 只计 v2
        # 登记次数（升级前次数不可知，不冒充全量）。
        self.assertEqual(result["acceptance"]["first_registered_at"], legacy_at)
        self.assertEqual(result["acceptance"]["registration_count"], 1)

    def test_cli_accept_prints_hints_and_exits_zero(self):
        self.start(kind="feature")
        call = self.record("CONSULT")
        proc = F.run_cli("copilot_dispatch.py", "cognition-accept",
                         "--state", self.state_path,
                         "--call-id", G.cognition_call_id(call),
                         "--status", "accepted",
                         "--decision", "按建议先调查",
                         "--rationale", "现场一致",
                         "--evidence-ref", "E7",
                         "--source-ref", "报告 §2")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("待核 E7", proc.stdout)
        self.assertIn("提示（非阻断", proc.stdout)
        self.assertIn("E7", proc.stdout)
        entry = G.load_state(self.state_path)["cognition_calls"][0]["acceptance"]
        self.assertEqual(entry["evidence_resolution"]["unresolved"], ["E7"])
        self.assertEqual(entry["source_refs"], ["报告 §2"])
        self.assertEqual(entry["decision"], "按建议先调查")


class FailureTests(CognitionLifecycleBase):
    def test_failed_consult_is_recorded_and_task_continues(self):
        self.start(kind="feature")
        code, _out, err = self.run_consult(
            error=CC.CognitionTimeoutError("cognition_timeout", "上游超时"))
        self.assertEqual(code, 0)  # CONSULT 失败只降级
        self.assertIn("cognition_timeout", err)
        state = G.load_state(self.state_path)
        self.assertEqual(state["cognition_calls"][-1]["status"], "failed")
        self.assertEqual(state["cognition_calls"][-1]["mode"], "CONSULT")
        self.assertNotEqual(G.evaluate(state)["phase"], "BLOCKED")

    def test_provider_unavailable_is_not_faked_as_completed(self):
        self.start(kind="feature")
        self.run_consult(error=CC.CognitionUpstreamError("cognition_network",
                                                   "无法连接 Provider"))
        state = G.load_state(self.state_path)
        self.assertFalse([item for item in state["cognition_calls"]
                          if item.get("status") == "completed"])
        metrics = G.review_metrics(state)["cognition"]
        self.assertEqual(metrics["failed"], 1)
        self.assertEqual(metrics["consult_completed"], 0)
        self.assertFalse(metrics["default_covered"])

    def test_partial_recovery_reuses_existing_conclusions(self):
        self.start(kind="feature", triggers=["core-logic"])
        self.record("CONSULT", signals=[])
        self.plan(2)
        self.evidence()
        self.record("PLAN", signals=[])
        state = G.load_state(self.state_path)
        self.assertIn(G.evaluate(state)["phase"], ("RUNNING", "PARTIAL"))
        # 上下文恢复后重新加载状态：既有 CONSULT/PLAN 被复用，不重新付费。
        advice = self.advice()
        self.assertEqual(advice["action"], "reuse")
        self.assertEqual(advice["mode"], "CONSULT")

    def test_legacy_think_record_counts_as_consult(self):
        self.start(kind="feature")
        self.record("THINK", signals=[])
        advice = self.advice()
        self.assertTrue(advice["covered"]["CONSULT"])
        self.assertNotEqual(advice["action"], "consult")

    def test_lightweight_metrics_mark_unavailable_latency(self):
        self.start(kind="feature")
        self.record("CONSULT", signals=[], usage={"input_tokens": 10,
                                                  "output_tokens": 20},
                    latency_ms=1200)
        metrics = G.review_metrics(G.load_state(self.state_path))
        self.assertEqual(metrics["schema"], "copilot-review-metrics/v2")
        cognitive = metrics["cognition"]
        self.assertTrue(cognitive["non_simple"])
        self.assertTrue(cognitive["default_covered"])
        self.assertEqual(cognitive["usage"],
                         {"input_tokens": 10, "output_tokens": 20})
        self.assertFalse(cognitive["latency_unavailable"])
        self.assertEqual(cognitive["latency_ms_avg"], 1200.0)

    def test_latency_is_unavailable_without_samples(self):
        self.start(kind="feature")
        self.record("CONSULT", signals=[])
        cognitive = G.review_metrics(
            G.load_state(self.state_path))["cognition"]
        self.assertTrue(cognitive["latency_unavailable"])
        self.assertIsNone(cognitive["latency_ms_avg"])


class BoundaryTests(CognitionLifecycleBase):
    def test_work_item_block_does_not_freeze_other_work(self):
        self.start(kind="feature", triggers=["core-logic"])
        self.record("CONSULT")
        self.plan(2)
        self.evidence()
        self.record("PLAN")
        G.add_block(self.state_path, "缺少发布授权", "用户授权",
                    work_items=["A2"])
        advice = self.advice()
        self.assertIn(advice["action"], ("reuse", "consult"))
        self.assertNotIn("BLOCKED", advice["reason"])

    def test_task_level_block_stops_new_cognition_calls(self):
        self.start(kind="feature")
        G.add_block(self.state_path, "缺少用户决策", "用户确认范围")
        advice = self.advice()
        self.assertEqual(advice["action"], "none")
        self.assertIn("BLOCKED", advice["reason"])

    def test_closure_consult_is_deduplicated_by_final_verification(self):
        # 收口判断按最终验证摘要去重：同一份最终验证不重复付费，验证事实变化才
        # 打开新窗口。阶段复盘（D）不再自动生成，因此普通进度推进不产生义务。
        self.start(risk="high", kind="feature")
        self.record("CONSULT", signals=["risk-high", "plan-kind"])
        self.plan(4)
        self.evidence(modules=2, count=2)
        self.done(2)
        self.record("PLAN", signals=["risk-high", "plan-kind"])
        mid = self.advice()
        self.assertNotEqual(mid["stage"], "stage")
        self.assertNotEqual(mid["family"], "D")
        self.close_all()
        first = self.advice(gates_passed=True)
        self.assertEqual(first["stage"], "closure")
        self.assertEqual(first["recommended_action"], "recommended")
        self.record("CONSULT", signals=["risk-high", "plan-kind"],
                    stage="closure")
        state = G.load_state(self.state_path)
        target = [item for item in state["cognition_calls"]
                  if item.get("stage") == "closure"][-1]
        target["final_verification_digest"] = (
            G.closure_readiness(G.load_state(self.state_path))["digest"])
        G.save_state(self.state_path, state)
        second = self.advice(gates_passed=True)
        self.assertEqual(second["action"], "reuse")

    def test_closure_consult_precedes_review(self):
        self.start(risk="high", kind="feature")
        self.plan(1)
        self.close_all()
        advice = self.advice(gates_passed=True)
        self.assertEqual(advice["action"], "consult")
        self.assertEqual(advice["stage"], "closure")
        self.assertIn("cognition-consult", advice["command"])
        self.assertNotIn("cognition-review", advice["command"])

    def test_formal_review_requires_user_request(self):
        self.start(kind="feature")
        self.record("CONSULT", signals=[])
        self.plan(2)
        self.evidence()
        self.record("PLAN", signals=[])
        self.assertNotEqual(self.advice()["action"], "review")
        requested = self.advice(review_requested=True)
        self.assertEqual(requested["action"], "review")
        self.assertEqual(requested["mode"], "REVIEW")
        self.assertIn("cognition-review", requested["command"])
        self.assertIn("用户明确要求", requested["reason"])

    def test_run_cognition_marks_received_response_but_does_not_claim_wire_bytes(self):
        reply = {
            "id": "resp-test", "status": "completed", "model": CC.MODEL,
            "reasoning": {"effort": "high", "mode": "standard"},
            "usage": {"total_tokens": 3},
            "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps({
                    "schema": CC.THINK_SCHEMA, "judgment": "保留最小改动",
                    "goal_understanding": "完成调用闭环"}, ensure_ascii=False)}]}],
        }
        result = CC.run_cognition(
            "材料", mode="CONSULT", api_key="dummy",
            base_url="http://127.0.0.1:8317/v1",
            transport=lambda *_args: dict(reply))
        self.assertTrue(result["request_attempted"])
        self.assertEqual(result["send_observed"], "response_received")

    def test_g1_g3_are_unaffected_by_cognitive_calls(self):
        self.start(risk="medium", kind="standard")
        self.plan(2)
        self.close_all()
        state = G.load_state(self.state_path)
        before = G.closure_check(state)
        self.assertTrue(before["passed"])
        self.assertEqual(G.evaluate(state)["phase"], "PASS")
        self.record("CONSULT", signals=[], stage="closure")
        self.record("PLAN", signals=[])
        state = G.load_state(self.state_path)
        self.assertTrue(G.closure_check(state)["passed"])
        self.assertEqual(G.evaluate(state)["phase"], "PASS")

    def test_consult_requires_explicit_question(self):
        self.start(kind="feature")
        proc = F.run_cli("copilot_dispatch.py", "cognition-consult",
                         "--state", self.state_path,
                         "--materials", self.materials,
                         "--dry-run", "--json")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--question", proc.stderr)

    def test_plan_defaults_to_planning_stage_and_consult_to_development(self):
        self.assertEqual(CC.normalize_stage("", mode="PLAN"), "planning")
        self.assertEqual(CC.normalize_stage("", mode="CONSULT"), "development")
        with self.assertRaises(CC.CognitionUsageError):
            CC.normalize_stage("invented", mode="CONSULT")

    def test_dry_run_is_mode_aware_and_zero_tool(self):
        self.start(kind="feature")
        cases = {
            "cognition-consult": ("copilot-cognition-consult-dry-run/v1", "CONSULT",
                            "development"),
            "cognition-plan": ("copilot-cognition-plan-dry-run/v1", "PLAN", "planning"),
        }
        before = open(self.state_path, "rb").read()
        for command, (schema, mode, stage) in cases.items():
            with self.subTest(command=command):
                proc = F.run_cli("copilot_dispatch.py", command,
                                 "--state", self.state_path,
                                 "--materials", self.materials,
                                 "--question", "本次需要判断的事项",
                                 "--dry-run", "--json")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout)
                self.assertEqual(payload["schema"], schema)
                self.assertEqual(payload["mode"], mode)
                self.assertEqual(payload["stage"], stage)
                self.assertTrue(payload["zero_tool"])
                self.assertEqual(payload["tool_keys_present"], [])
                self.assertEqual(payload["model"], CC.DEFAULT_MODEL)
        self.assertEqual(open(self.state_path, "rb").read(), before)

    def test_review_is_not_auto_derived_from_complexity(self):
        self.start(risk="high", kind="architecture")
        self.plan(5, deps=True)
        self.evidence(modules=2, count=2)
        profile = self.advice()["complexity"]
        self.assertEqual(profile["level"], "high")
        self.assertNotEqual(self.advice()["action"], "review")


if __name__ == "__main__":
    unittest.main()
