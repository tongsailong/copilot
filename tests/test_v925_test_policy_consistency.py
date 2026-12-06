#!/usr/bin/env python3
"""v9.25 测试策略一致性：合同文档、权威 state 与收口门禁必须同一口径。

背景（真实缺陷）：`copilot-comprehensive-upgrade-2026-12-06` 的 contract.md 在
「## 测试策略」里声明 `required=true`，但建任务时没有传 `--test-policy`，state 里
是 `test_policy.required=false`；收口门禁只读 state，于是“文档要求必测”没有变成
可执行约束。

本文件固定四条不变量：

1. 权威来源唯一：`state.contract.test_policy`；文档声明只用于一致性校验。
2. 新建/修订时文档与 CLI 必须一致；只给文档时采用文档，非法 JSON 直接拒绝。
3. 文档与 state 不一致时不写入任何状态（失败发生在保存之前）。
4. 必测任务缺有效执行证据收口失败关闭；非必测任务不因缺测试被挡。

所有用例都在临时 git 工作区内运行，不联网、不调用模型、不触碰真实任务状态。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import governance as G  # noqa: E402
import v6_support as F  # noqa: E402

COMMAND = "python3 -B -m unittest discover -s tests -p 'test_*.py'"
LEGACY = "python3 -B -m unittest discover -s legacy/tests -p 'test_*.py'"


def contract(required: bool = True, commands: list[str] | None = None) -> str:
    payload = {"required": required,
               "commands": commands if commands is not None else [COMMAND]}
    return ("## 完成条件\n- 产出可复核的结果文件\n\n## 测试策略\n\n"
            + json.dumps(payload, ensure_ascii=False) + "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")

    def start(self, *, body: str | None = None,
              test_policy: dict | None = None,
              risk: str = "medium") -> dict:
        return G.start_state(
            self.state_path, goal="交付可复核结果",
            contract=contract() if body is None else body,
            risk=risk, task_id="policy", workspace=self.dir,
            task_kind="standard", test_policy=test_policy)

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def policy(self) -> dict:
        return self.state()["contract"]["test_policy"]


class StartConsistencyTests(Base):
    def test_document_policy_is_adopted_when_cli_is_absent(self):
        self.start(body=contract(required=True, commands=[COMMAND, LEGACY]))
        policy = self.policy()
        self.assertTrue(policy["required"])
        self.assertEqual(policy["commands"], [COMMAND, LEGACY])
        self.assertEqual(policy["source"], "contract-doc")
        self.assertTrue(policy["captured"])

    def test_document_and_cli_must_agree(self):
        with self.assertRaises(G.GovernanceError) as ctx:
            self.start(body=contract(required=True),
                       test_policy={"required": False})
        self.assertIn("contract_test_policy_mismatch", str(ctx.exception))
        # 失败发生在写入之前：不会留下半创建的任务状态。
        self.assertFalse(os.path.exists(self.state_path))

    def test_document_and_cli_matching_is_accepted(self):
        self.start(body=contract(required=True, commands=[COMMAND, LEGACY]),
                   test_policy={"required": True, "commands": [LEGACY, COMMAND]})
        policy = self.policy()
        self.assertTrue(policy["required"])
        self.assertEqual(sorted(policy["commands"]), sorted([COMMAND, LEGACY]))

    def test_invalid_document_policy_is_rejected(self):
        body = "## 完成条件\n- 产出可复核的结果文件\n\n## 测试策略\n\n跑一下单元测试。\n"
        with self.assertRaises(G.GovernanceError) as ctx:
            self.start(body=body)
        self.assertIn("contract_test_policy_invalid", str(ctx.exception))
        self.assertFalse(os.path.exists(self.state_path))

    def test_no_declaration_keeps_tests_optional(self):
        body = "## 完成条件\n- 产出可复核的结果文件\n"
        self.start(body=body)
        policy = self.policy()
        self.assertFalse(policy["required"])
        self.assertEqual(policy["commands"], [])
        self.assertIsNone(policy["captured"])

    def test_cli_only_required_policy_is_accepted(self):
        body = "## 完成条件\n- 产出可复核的结果文件\n"
        self.start(body=body, test_policy={"required": True,
                                           "commands": [COMMAND]})
        policy = self.policy()
        self.assertTrue(policy["required"])
        self.assertEqual(policy["commands"], [COMMAND])

    def test_high_risk_accepts_document_declared_policy(self):
        """risk=high 的“必须有 captured 策略”可以由文档声明满足。"""
        self.start(body=contract(required=True), risk="high")
        self.assertTrue(self.policy()["captured"])

    def test_fenced_document_policy_is_parsed(self):
        payload = json.dumps({"required": True, "commands": [COMMAND]})
        body = ("## 完成条件\n- 产出可复核的结果文件\n\n## 测试策略\n\n"
                "```json\n" + payload + "\n```\n")
        self.start(body=body)
        self.assertTrue(self.policy()["required"])


class AmendConsistencyTests(Base):
    def test_document_change_without_cli_is_rejected(self):
        self.start(body=contract(required=True))
        before = self.state()
        with self.assertRaises(G.GovernanceError) as ctx:
            G.amend_contract(
                self.state_path, contract=contract(required=False, commands=[]))
        self.assertIn("contract_test_policy_mismatch", str(ctx.exception))
        after = self.state()
        self.assertEqual(before["contract"]["test_policy"],
                         after["contract"]["test_policy"])
        self.assertEqual(before["contract_sha256"], after["contract_sha256"])

    def test_matching_explicit_update_is_applied(self):
        self.start(body=contract(required=True))
        G.amend_contract(
            self.state_path,
            contract=contract(required=True, commands=[COMMAND, LEGACY]),
            test_policy={"required": True, "commands": [COMMAND, LEGACY]})
        self.assertEqual(sorted(self.policy()["commands"]),
                         sorted([COMMAND, LEGACY]))

    def test_amend_without_contract_keeps_policy(self):
        self.start(body=contract(required=True))
        G.amend_contract(self.state_path, contract=contract(required=True),
                         test_policy={"required": True, "commands": [COMMAND]})
        self.assertEqual(self.policy()["commands"], [COMMAND])

    def test_closed_task_is_not_modified(self):
        self.start(body=contract(required=True))
        state = self.state()
        eid = G.next_evidence_id(state)
        G.register_evidence(state, eid, text="结果", note="交付")
        G.save_state(self.state_path, state)
        criterion = self.state()["contract"]["criteria"][0]["criterion_id"]
        G.record_criterion(self.state_path, criterion, "met", evidence_ids=[eid])
        log = os.path.join(self.dir, "tests.log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("Ran 7 tests\nOK\n")
        state = self.state()
        tid = G.next_evidence_id(state)
        G.register_evidence(state, tid, kind="capture", file_path=log,
                            note="测试输出", capture_cmd=COMMAND)
        G.save_state(self.state_path, state)
        G.close_task(self.state_path)
        before = self.state()
        with self.assertRaises(G.GovernanceError):
            G.amend_contract(
                self.state_path, contract=contract(required=False, commands=[]),
                test_policy={"required": False}, authorized_by="user",
                authorization_note="用户要求")
        after = self.state()
        self.assertTrue(after["closure"]["closed"])
        self.assertEqual(before["contract_sha256"], after["contract_sha256"])


class ClosureGateTests(Base):
    def finish(self, *, tests: bool) -> None:
        state = self.state()
        eid = G.next_evidence_id(state)
        G.register_evidence(state, eid, text="结果", note="交付")
        G.save_state(self.state_path, state)
        criterion = state["contract"]["criteria"][0]["criterion_id"]
        G.record_criterion(self.state_path, criterion, "met", evidence_ids=[eid])
        if tests:
            log = os.path.join(self.dir, "tests.log")
            with open(log, "w", encoding="utf-8") as fh:
                fh.write("Ran 7 tests\nOK\n")
            state = self.state()
            tid = G.next_evidence_id(state)
            G.register_evidence(state, tid, kind="capture", file_path=log,
                                note="测试输出", capture_cmd=COMMAND)
            G.save_state(self.state_path, state)

    def test_required_tests_missing_blocks_closure(self):
        self.start(body=contract(required=True))
        self.finish(tests=False)
        readiness = G.closure_readiness(self.state())
        self.assertFalse(readiness["ready"])
        self.assertIn("required_tests_missing",
                      [item["code"] for item in readiness["blockers"]])
        with self.assertRaises(G.GovernanceError) as ctx:
            G.close_task(self.state_path)
        self.assertIn("测试", str(ctx.exception))
        self.assertFalse(self.state()["closure"]["closed"])

    def test_required_tests_with_capture_evidence_close(self):
        self.start(body=contract(required=True))
        self.finish(tests=True)
        readiness = G.closure_readiness(self.state())
        self.assertTrue(readiness["ready"], readiness.get("blockers"))
        self.assertEqual(G.close_task(self.state_path)["verdict"], "pass")

    def test_optional_tests_do_not_block_closure(self):
        self.start(body=contract(required=False, commands=[]))
        self.finish(tests=False)
        readiness = G.closure_readiness(self.state())
        self.assertTrue(readiness["ready"], readiness.get("blockers"))
        self.assertEqual(G.close_task(self.state_path)["verdict"], "pass")

    def test_uncaptured_evidence_is_not_test_proof(self):
        """普通文件证据不能冒充“命令真的执行过”。"""
        self.start(body=contract(required=True))
        self.finish(tests=False)
        state = self.state()
        eid = G.next_evidence_id(state)
        G.register_evidence(state, eid, text="Ran 7 tests\nOK\n", note="测试输出")
        G.save_state(self.state_path, state)
        readiness = G.closure_readiness(self.state())
        self.assertIn("required_tests_missing",
                      [item["code"] for item in readiness["blockers"]])


if __name__ == "__main__":
    unittest.main()
