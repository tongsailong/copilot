"""C11/C12/C13 契约：原始条件单一来源、发送前自检、强制重跑理由与请求复用。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
CLI = os.path.join(SCRIPTS, "copilot_sol.py")

sys.path.insert(0, SCRIPTS)
import candidate_identity as CI  # noqa: E402
import copilot_sol as CS  # noqa: E402
import sol_call as SC  # noqa: E402

REVIEW_MATERIALS = ("## 1. 评审范围\n候选工作区。\n"
                    "## 评审问题\n本轮是否满足条件并应给出什么结论？\n"
                    "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
                    "## 3. 未验证事项\n无\n"
                    "## 4. 剩余风险\n无\n")


def run_cli(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", CLI] + args,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=60)


def make_repo(tmp: str) -> dict:
    root = os.path.join(tmp, "repo")
    os.makedirs(root)
    for args in (["init", "-q"],
                 ["config", "user.email", "t@example.com"],
                 ["config", "user.name", "tester"]):
        subprocess.run(["git", "-C", root] + args, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("v1\n")
    subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                   check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    return CI.capture(root)


def write(path: str, text: str) -> str:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


class OriginalContractTests(unittest.TestCase):
    def test_ids_and_order_are_fixed(self):
        self.assertEqual(list(SC.ORIGINAL_CONDITION_IDS),
                         [f"C{index}" for index in range(1, 11)])
        self.assertEqual([cid for cid, _t, _x in SC.ORIGINAL_CONDITIONS],
                         list(SC.ORIGINAL_CONDITION_IDS))

    def test_digest_is_recomputable_from_texts(self):
        payload = [[cid, text] for cid, _title, text in SC.ORIGINAL_CONDITIONS]
        digest = hashlib.sha256(
            SC._canonical_text(payload).encode("utf-8")).hexdigest()
        self.assertEqual(digest, SC.ORIGINAL_CONDITIONS_SHA256)

    def test_c9_is_runtime_sync_not_a_history_entry(self):
        text = SC.ORIGINAL_CONDITION_TEXTS["C9"]
        self.assertIn("同步", text)
        self.assertIn("运行时版本", text)
        for word in ("历史", "H1", "prune", "删除", "事故"):
            self.assertNotIn(word, text)

    def test_c10_requires_real_sol_pass(self):
        text = SC.ORIGINAL_CONDITION_TEXTS["C10"]
        self.assertIn("实际调用指定 SOL 主模型", text)
        self.assertIn("真实 SOL PASS", text)

    def test_c2_is_runtime_decoupling_not_history(self):
        text = SC.ORIGINAL_CONDITION_TEXTS["C2"]
        self.assertEqual(SC.ORIGINAL_CONDITION_TITLES["C2"],
                         "完全解除 Dot 运行依赖")
        self.assertIn("完整移除", text)
        self.assertIn("无需任何 Dot 状态", text)
        # v11.1 曾把原始任务 C2 的「处理原则」拼进正文，使历史完整性变成 C2 的
        # 验收子项（第八轮据此判 blocked）。原文 C2 的完成要求只有运行时解耦。
        for word in ("历史", "未删除"):
            self.assertNotIn(word, text)

    def test_original_criteria_have_no_prefilled_status(self):
        rows = SC.original_criteria()
        self.assertEqual(len(rows), 10)
        self.assertTrue(all("status" not in row for row in rows))
        self.assertEqual(SC.validate_contract_criteria(rows), rows)
        self.assertEqual(SC.criteria_contract_problems(rows), [])

    def test_text_drift_is_detected(self):
        rows = SC.original_criteria()
        rows[8]["text"] = "首次 --prune 删除了未受管文件，已恢复。"
        problems = SC.criteria_contract_problems(rows)
        self.assertIn("contract-text-drift:C9", problems)
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.validate_contract_criteria(rows)
        self.assertEqual(ctx.exception.code, "criteria_contract_mismatch")

    def test_missing_criterion_is_detected(self):
        rows = SC.original_criteria()[:-1]
        self.assertIn("contract-id-set-mismatch",
                      SC.criteria_contract_problems(rows))

    def test_extra_criterion_is_detected(self):
        rows = SC.original_criteria() + [{"id": "C11", "text": "新增条件"}]
        problems = SC.criteria_contract_problems(rows)
        self.assertIn("contract-mixed-ids", problems)
        self.assertIn("contract-id-set-mismatch", problems)

    def test_reorder_is_detected(self):
        rows = SC.original_criteria()
        rows[0], rows[1] = rows[1], rows[0]
        self.assertIn("contract-id-set-mismatch",
                      SC.criteria_contract_problems(rows))

    def test_non_contract_ids_are_allowed(self):
        rows = [{"id": "A1", "text": "条件一"}, {"id": "A2", "text": "条件二"}]
        self.assertEqual(SC.criteria_contract_problems(rows), [])

    def test_whitespace_folding_is_not_drift(self):
        rows = SC.original_criteria()
        self.assertIn("ChatGPT 定目标", rows[0]["text"])
        rows[0]["text"] = rows[0]["text"].replace("ChatGPT 定目标",
                                                  "ChatGPT\n   定目标")
        self.assertEqual(SC.criteria_contract_problems(rows), [])


CONDITIONS_DOC = os.path.join(ROOT, "references", "conditions.md")


def parse_conditions_doc(text: str) -> dict:
    """从 conditions.md 的 `### Cn 标题` 小节取 (标题, 正文)。"""
    rows: dict = {}
    for match in re.finditer(r"^### (C\d+) ([^\n]+)\n\n([^\n]+)$", text, re.M):
        rows[match.group(1)] = (match.group(2).strip(), match.group(3).strip())
    return rows


class ConditionsDocTests(unittest.TestCase):
    """文档正文与代码合同必须是同一份：任一改动都会在这里显形。"""

    def test_doc_texts_match_contract_source(self):
        with open(CONDITIONS_DOC, encoding="utf-8") as fh:
            rows = parse_conditions_doc(fh.read())
        self.assertEqual(list(rows), list(SC.ORIGINAL_CONDITION_IDS))
        for cid, (title, body) in rows.items():
            self.assertEqual(title, SC.ORIGINAL_CONDITION_TITLES[cid])
            self.assertEqual(" ".join(body.split()),
                             " ".join(SC.ORIGINAL_CONDITION_TEXTS[cid].split()),
                             cid)

    def test_doc_records_recomputable_contract_digest(self):
        with open(CONDITIONS_DOC, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(f"CONTRACT-SHA256: {SC.ORIGINAL_CONDITIONS_SHA256}", text)


class ReviewContractTests(unittest.TestCase):
    def _review_data(self, severity: str = "minor") -> dict:
        criteria = [{"id": cid, "status": "met", "evidence": "材料 §2"}
                    for cid in SC.ORIGINAL_CONDITION_IDS]
        return {
            "schema": SC.REVIEW_SCHEMA,
            "candidate_sha256": "a" * 64,
            "verdict": "blocked",
            "summary": "存在阻塞项",
            "scope": ["scripts/sol_call.py"],
            "criteria": criteria,
            "findings": [{"id": "F1", "severity": severity,
                          "summary": "问题", "evidence": "材料 §2",
                          "impact": "影响", "release_conditions": ["修复"]}],
            "unverified": [],
            "residual_risks": [],
            "next_actions": ["修复 F1"],
            "materials_reviewed": ["材料"],
        }

    def test_critical_severity_is_mapped_to_blocking(self):
        parsed = SC.normalize_review(self._review_data("critical"),
                                     expected_ids=list(SC.ORIGINAL_CONDITION_IDS))
        self.assertEqual(parsed["findings"][0]["severity"], "blocking")
        self.assertEqual(parsed["verdict"], "blocked")

    def test_review_prompt_requires_one_pass_and_states_boundary(self):
        prompt = SC.build_prompt(
            REVIEW_MATERIALS, mode="REVIEW", criteria=SC.original_criteria(),
            candidate={"candidate_sha256": "a" * 64, "workspace": "/tmp/x"})
        for token in ("一次评审给全", "能力边界", "零工具"):
            self.assertIn(token, prompt)
        for cid in SC.ORIGINAL_CONDITION_IDS:
            self.assertIn(cid, prompt)


class CriteriaCliTests(unittest.TestCase):
    def test_print_original_contract(self):
        proc = run_cli(["criteria", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        facts = json.loads(proc.stdout)
        self.assertTrue(facts["contract_ok"])
        self.assertTrue(facts["contract_mode"])
        self.assertEqual(facts["count"], 10)
        self.assertEqual(facts["contract_sha256"],
                         SC.ORIGINAL_CONDITIONS_SHA256)

    def test_task_criteria_may_use_c_numbers(self):
        """V5.3 ACCEPTANCE 用 C1..Cn：自定义文件按任务书解析，不套历史合同正文。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = write(os.path.join(tmp, "c.txt"),
                         "C1: 三方职责清晰\nC2: 接口字段与 V5.3 一致\n")
            proc = run_cli(["criteria", "--file", path, "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout)
            self.assertTrue(facts["contract_ok"])
            self.assertEqual(facts["ids"], ["C1", "C2"])
            # 自定义条件不等于 C1–C10 合同：不得显示历史合同摘要。
            self.assertEqual(facts["contract"], "custom")
            self.assertEqual(facts["contract_sha256"], "")

    def test_explicit_contract_is_still_validated(self):
        """显式选择历史合同仍按合同正文校验；自定义文件不受影响。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = write(os.path.join(tmp, "c.txt"), "C1: 三方职责清晰\n")
            proc = run_cli(["criteria", "--file", path, "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            proc = run_cli(["criteria", "--contract", "original", "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["contract_ok"])

    def test_custom_file_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(os.path.join(tmp, "c.txt"), "A1: 条件一\nA2: 条件二\n")
            proc = run_cli(["criteria", "--file", path, "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["contract_ok"])


class ForceReasonTests(unittest.TestCase):
    def test_force_without_reason_exits_before_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = write(os.path.join(tmp, "m.md"), REVIEW_MATERIALS)
            proc = run_cli(["review", "--materials", materials,
                            "--criteria", "original", "--force",
                            "--out", os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"force_reason_required", proc.stderr)
            self.assertFalse(os.path.isdir(os.path.join(tmp, "out")))

    def test_force_with_reason_passes_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = write(os.path.join(tmp, "m.md"), REVIEW_MATERIALS)
            proc = run_cli(["review", "--materials", materials,
                            "--criteria", "original", "--force",
                            "--reason", "候选变化：重新采集了候选身份",
                            "--out", os.path.join(tmp, "out")])
            # 没有候选仍会在下一道门被拒，但不再是 force 理由缺失。
            self.assertNotIn(b"force_reason_required", proc.stderr)


class PreflightTests(unittest.TestCase):
    def _candidate_file(self, tmp: str, candidate: dict) -> str:
        return write(os.path.join(tmp, "c.json"),
                     json.dumps(candidate, ensure_ascii=False))

    def test_ready_when_materials_candidate_and_contract_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            materials = write(
                os.path.join(tmp, "m.md"),
                REVIEW_MATERIALS
                + "candidate_sha256=" + candidate["candidate_sha256"] + "\n"
                + "reply_sha256=" + "b" * 64 + "\n"
                + "requested_model=gpt-6.2-sol actual_model=gpt-6.2-sol "
                  "fallback=false\n"
                + "Ran 181 tests\n")
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--criteria", "original", "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout)
            self.assertTrue(facts["ready"])
            self.assertTrue(facts["candidate"]["equal"])
            self.assertEqual(facts["criteria"]["count"], 10)
            self.assertEqual(facts["criteria"]["contract_sha256"],
                             SC.ORIGINAL_CONDITIONS_SHA256)
            self.assertEqual(len(facts["request_key"]), 64)
            self.assertTrue(facts["evidence_presence"]["candidate_sha256"])
            self.assertTrue(facts["evidence_presence"]["reply_sha256"])

    def test_default_criteria_matches_review(self):
        """C6：不传 `--criteria` 时 preflight 与 review 都不附加条件。"""
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            materials = write(os.path.join(tmp, "m.md"), REVIEW_MATERIALS)
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout)
            self.assertEqual(facts["criteria"]["mode"], "none")
            self.assertEqual(facts["criteria"]["count"], 0)
            self.assertEqual(facts["criteria"]["contract_sha256"], "")

    def test_custom_task_criteria_with_v5_aliases_are_ready(self):
        """V5.3：REVIEW_SCOPE / EVIDENCE / NOT_VERIFIED / RESIDUAL_RISKS 小节
        加自定义 C1..Cn 条件应当 ready，且不冒充历史合同摘要。"""
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            materials = write(
                os.path.join(tmp, "m.md"),
                "## REVIEW_SCOPE\nscripts/sol_call.py\n"
                "## 评审问题\n是否满足接口字段并应给出通过结论？\n"
                "## EVIDENCE\nRan 385 tests OK\n"
                "## NOT_VERIFIED\n真实 SOL 调用\n"
                "## RESIDUAL_RISKS\n无\n")
            criteria = write(os.path.join(tmp, "criteria.json"),
                             json.dumps([{"id": "C1", "text": "接口字段",
                                          "status": "met"}],
                                        ensure_ascii=False))
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--criteria", criteria, "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout)
            self.assertTrue(facts["ready"], facts.get("problems"))
            self.assertEqual(facts["criteria"]["mode"], "custom")
            self.assertEqual(facts["criteria"]["count"], 1)
            self.assertEqual(facts["criteria"]["contract_sha256"], "")

    def test_parenthetical_required_headings_are_accepted(self):
        materials = ("## 1. 评审范围（scope）\n候选工作区。\n"
                     "## 2. 关键证据（命令与输出）\n测试通过。\n"
                     "## 3. 未验证事项（NOT VERIFIED）\n无\n"
                     "## 4. 剩余风险（risk）\n无\n")
        self.assertEqual(SC.validate_materials(materials, "REVIEW"), materials)

    def test_unrelated_prefix_heading_does_not_satisfy_section(self):
        materials = ("## 评审范围之外\n候选。\n"
                     "## 关键证据\n测试。\n"
                     "## 未验证事项\n无\n"
                     "## 剩余风险\n无\n")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.validate_materials(materials, "REVIEW")
        self.assertEqual(ctx.exception.code, "cognition_materials_incomplete")

    def test_missing_required_section_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            materials = write(os.path.join(tmp, "m.md"), "材料")
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate), "--json"])
            self.assertEqual(proc.returncode, 2)
            facts = json.loads(proc.stdout)
            self.assertFalse(facts["ready"])
            self.assertTrue(any("materials_incomplete" in item
                                for item in facts["problems"]))

    def test_stale_candidate_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            path = self._candidate_file(tmp, candidate)
            materials = write(os.path.join(tmp, "m.md"), REVIEW_MATERIALS)
            write(os.path.join(tmp, "repo", "a.txt"), "v2\n")
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate", path, "--json"])
            self.assertEqual(proc.returncode, 2)
            facts = json.loads(proc.stdout)
            self.assertFalse(facts["candidate"]["equal"])
            self.assertTrue(any("stale" in item for item in facts["problems"]))

    def test_missing_evidence_markers_are_disclosed_not_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            materials = write(os.path.join(tmp, "m.md"), REVIEW_MATERIALS)
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate), "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout)
            self.assertTrue(facts["ready"])
            self.assertTrue(facts["evidence_missing"])


class PreflightSelfSufficiencyTests(unittest.TestCase):
    def _candidate_file(self, tmp: str, candidate: dict) -> str:
        return write(os.path.join(tmp, "c.json"),
                     json.dumps(candidate, ensure_ascii=False))

    def _preflight(self, tmp: str, candidate: dict, materials_text: str,
                   *extra: str) -> tuple[int, dict]:
        materials = write(os.path.join(tmp, "m.md"), materials_text)
        proc = run_cli(["preflight", "--materials", materials,
                        "--candidate", self._candidate_file(tmp, candidate),
                        "--json", *extra])
        return proc.returncode, json.loads(proc.stdout)

    def test_declared_candidate_sha_mismatch_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            code, facts = self._preflight(
                tmp, candidate,
                REVIEW_MATERIALS + "candidate_sha256=" + "0" * 64 + "\n")
            self.assertEqual(code, 2)
            self.assertFalse(facts["ready"])
            self.assertTrue(any("candidate_sha256" in item
                                and "不一致" in item
                                for item in facts["problems"]))

    def test_evidence_path_exists_and_sha_are_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            evidence = write(os.path.join(tmp, "raw.log"), "Ran 1 test OK\n")
            digest = hashlib.sha256(b"Ran 1 test OK\n").hexdigest()
            code, facts = self._preflight(
                tmp, candidate,
                REVIEW_MATERIALS
                + f"Evidence-Path: {evidence} | sha256={digest}\n")
            self.assertEqual(code, 0, facts["problems"])
            self.assertTrue(facts["evidence_paths"][0]["exists"])
            self.assertEqual(facts["evidence_paths"][0]["actual_sha256"], digest)
            missing = os.path.join(tmp, "missing.log")
            code, facts = self._preflight(
                tmp, candidate,
                REVIEW_MATERIALS + f"Evidence-Path: {missing}\n")
            self.assertEqual(code, 2)
            self.assertTrue(any("原始证据路径不存在" in item
                                for item in facts["problems"]))
            code, facts = self._preflight(
                tmp, candidate,
                REVIEW_MATERIALS
                + f"Evidence-Path: {evidence} | sha256={'f' * 64}\n")
            self.assertEqual(code, 2)
            self.assertTrue(any("原始证据 SHA-256 不一致" in item
                                for item in facts["problems"]))

    def test_claim_only_test_result_blocks_until_raw_output_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            claimed = ("## 1. 评审范围\n候选。\n"
                       "## 评审问题\n是否应该给出通过结论？\n"
                       "## 2. 关键证据\n测试通过。\n"
                       "## 3. 未验证事项\n无\n"
                       "## 4. 剩余风险\n无\n")
            code, facts = self._preflight(tmp, candidate, claimed)
            self.assertEqual(code, 2)
            self.assertTrue(facts["test_evidence"]["claim_only"])
            self.assertTrue(any("没有真实执行记录" in item
                                for item in facts["problems"]))
            raw = claimed.replace("测试通过。", "测试通过。\nRan 3 tests OK\n")
            code, facts = self._preflight(tmp, candidate, raw)
            self.assertEqual(code, 0, facts["problems"])
            self.assertTrue(facts["test_evidence"]["raw_execution_marker"])

    def test_review_focus_required_and_must_be_decision_relevant(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            no_focus = ("## 1. 评审范围\n候选。\n"
                        "## 2. 关键证据\nRan 1 test OK\n"
                        "## 3. 未验证事项\n无\n"
                        "## 4. 剩余风险\n无\n")
            code, facts = self._preflight(tmp, candidate, no_focus)
            self.assertEqual(code, 2)
            self.assertIn("review: 缺少明确的评审问题", "\n".join(
                facts["problems"]))
            vague = no_focus.replace(
                "## 1. 评审范围\n",
                "## 评审问题\n请描述一下。\n## 1. 评审范围\n")
            code, facts = self._preflight(tmp, candidate, vague)
            self.assertEqual(code, 2)
            self.assertTrue(any("未指向可能改变判断" in item
                                for item in facts["problems"]))

    def test_event_timeline_requires_iso_timezone_and_not_future(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            bad = REVIEW_MATERIALS + "事件时间：2026-12-16 10:00\n"
            code, facts = self._preflight(tmp, candidate, bad)
            self.assertEqual(code, 2)
            self.assertTrue(any("ISO 8601" in item
                                for item in facts["problems"]))
            naive = REVIEW_MATERIALS + "event_time: 2026-12-16T10:00:00\n"
            code, facts = self._preflight(tmp, candidate, naive)
            self.assertEqual(code, 2)
            self.assertTrue(any("缺少时区" in item
                                for item in facts["problems"]))
            future = REVIEW_MATERIALS + (
                "event_time: 2099-01-01T00:00:00+00:00\n")
            code, facts = self._preflight(tmp, candidate, future)
            self.assertEqual(code, 2)
            self.assertTrue(any("晚于当前时间" in item
                                for item in facts["problems"]))
            good = REVIEW_MATERIALS + (
                "事件时间：2026-12-16T00:00:00+08:00\n")
            code, facts = self._preflight(tmp, candidate, good)
            self.assertEqual(code, 0, facts["problems"])
            self.assertEqual(len(facts["event_timeline"]), 1)

    def _prior_record(self, candidate: dict, materials: str, *,
                      verdict: str, findings: list[dict]) -> dict:
        criteria = [{"id": "C1", "text": "条件一"}]
        reply = {
            "schema": SC.REVIEW_SCHEMA,
            "candidate_sha256": candidate["candidate_sha256"],
            "verdict": verdict,
            "summary": "测试",
            "scope": ["candidate"],
            "criteria": [{"id": "C1", "status": "met", "evidence": "材料"}],
            "findings": findings,
            "must_fix": ([] if verdict == "pass" else ["补充直接证据"]),
            "unverified": [],
            "residual_risks": [],
            "next_actions": ([] if verdict == "pass" else ["补充直接证据"]),
            "materials_reviewed": ["材料"],
        }
        text = json.dumps(reply, ensure_ascii=False)

        def transport(url, key, body, timeout):
            return {"id": "resp_test", "model": body.get("model"),
                    "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                    "status": "completed",
                    "output": [{"type": "message", "status": "completed",
                                "content": [{"type": "output_text",
                                             "text": text}]}],
                    "usage": {"input_tokens": 1, "output_tokens": 1,
                              "total_tokens": 2},
                    "_http_status": 200}

        return SC.run_review(materials, candidate=candidate,
                             criteria=criteria, api_key="test",
                             transport=transport)

    def test_prior_findings_require_disposition_new_evidence_and_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            other_materials = (
                "## 1. 评审范围\n候选。\n"
                "## 评审问题\n是否应该给出通过结论？\n"
                "## 2. 关键证据\n测试通过；Ran 2 tests OK。\n"
                "## 3. 未验证事项\n无\n"
                "## 4. 剩余风险\n无\n")
            prior = self._prior_record(
                candidate, other_materials, verdict="partial",
                findings=[{"id": "F1", "severity": "blocking",
                           "kind": "evidence_gap", "summary": "缺证据"}])
            prior_path = write(os.path.join(tmp, "prior.json"),
                               json.dumps(prior, ensure_ascii=False))
            materials = write(
                os.path.join(tmp, "m.md"),
                REVIEW_MATERIALS
                + "F1 新增证据：scripts/sol_call.py 已补 runtime 证据；"
                  "希望改变判断是否应给 PASS。\n")
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--prior-review", prior_path,
                            "--criteria", "original", "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            facts = json.loads(proc.stdout)
            self.assertTrue(facts["ready"])
            self.assertEqual(facts["prior_review"]["prior_finding_ids"], ["F1"])
            # 缺 F1 处置与新增证据时必须本地阻断。
            missing = write(os.path.join(tmp, "missing.md"), REVIEW_MATERIALS)
            proc = run_cli(["preflight", "--materials", missing,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--prior-review", prior_path, "--json"])
            self.assertEqual(proc.returncode, 2)
            facts = json.loads(proc.stdout)
            self.assertTrue(any("Finding F1" in item
                                for item in facts["problems"]))
            # 显式处置记录必须带证据；open/reopened 还必须有新增证据。
            materials2 = write(
                os.path.join(tmp, "m2.md"),
                REVIEW_MATERIALS + "F1 新增证据：新日志；希望改变判断。\n")
            disp = write(os.path.join(tmp, "d.json"), json.dumps(
                [{"id": "F1", "status": "open", "evidence": "已有材料"}],
                ensure_ascii=False))
            proc = run_cli(["preflight", "--materials", materials2,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--prior-review", prior_path,
                            "--finding-disposition", disp, "--json"])
            self.assertEqual(proc.returncode, 2)
            facts = json.loads(proc.stdout)
            self.assertTrue(any("缺少新增证据" in item
                                for item in facts["problems"]))
            resolved = write(os.path.join(tmp, "d2.json"), json.dumps(
                [{"id": "F1", "status": "resolved", "evidence": "新日志"}],
                ensure_ascii=False))
            proc = run_cli(["preflight", "--materials", materials2,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--prior-review", prior_path,
                            "--finding-disposition", resolved, "--json"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_prior_partial_requires_new_evidence_and_decision_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            other_materials = (
                "## 1. 评审范围\n候选。\n"
                "## 评审问题\n是否应该给出通过结论？\n"
                "## 2. 关键证据\n测试通过；Ran 2 tests OK。\n"
                "## 3. 未验证事项\n无\n"
                "## 4. 剩余风险\n无\n")
            prior = self._prior_record(
                candidate, other_materials, verdict="partial",
                findings=[{"id": "F1", "severity": "blocking",
                           "kind": "evidence_gap", "summary": "缺证据"}])
            prior_path = write(os.path.join(tmp, "prior.json"),
                               json.dumps(prior, ensure_ascii=False))
            # 只改了文字、没有新证据与希望改变的判断，不能重复付费评审。
            materials = write(os.path.join(tmp, "m.md"),
                              REVIEW_MATERIALS + "F1 处置：格式调整。\n")
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate",
                            self._candidate_file(tmp, candidate),
                            "--prior-review", prior_path, "--json"])
            self.assertEqual(proc.returncode, 2)
            facts = json.loads(proc.stdout)
            self.assertTrue(any("必须说明本次新增证据" in item
                                for item in facts["problems"]))
            self.assertTrue(any("必须说明希望改变的判断" in item
                                for item in facts["problems"]))

    def test_same_candidate_valid_pass_blocks_unless_forced_with_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            prior = self._prior_record(candidate, REVIEW_MATERIALS,
                                       verdict="pass", findings=[])
            prior_path = write(os.path.join(tmp, "prior.json"),
                               json.dumps(prior, ensure_ascii=False))
            changed = REVIEW_MATERIALS + "\n## 补充说明\n新增风险评估。\n"
            code, facts = self._preflight(
                tmp, candidate, changed, "--prior-review", prior_path)
            self.assertEqual(code, 2)
            self.assertTrue(any("同一候选已有有效 PASS" in item
                                for item in facts["problems"]))
            code, facts = self._preflight(
                tmp, candidate, changed, "--prior-review", prior_path,
                "--force", "--reason", "用户明确要求复核重大新风险")
            self.assertEqual(code, 0, facts["problems"])
            # 完全相同的材料应提示复用，而不是重复付费。
            code, facts = self._preflight(
                tmp, candidate, REVIEW_MATERIALS,
                "--prior-review", prior_path)
            self.assertEqual(code, 2)
            self.assertTrue(any("材料与上一轮完全相同" in item
                                for item in facts["problems"]))


class ReuseTests(unittest.TestCase):
    def _record(self, candidate: dict, materials: str) -> dict:
        criteria = SC.original_criteria()
        reply = {
            "schema": SC.REVIEW_SCHEMA,
            "candidate_sha256": candidate["candidate_sha256"],
            "verdict": "pass",
            "summary": "全部条件满足",
            "scope": ["scripts/"],
            "criteria": [{"id": row["id"], "status": "met", "evidence": "材料"}
                         for row in criteria],
            "findings": [],
            "unverified": [],
            "residual_risks": [],
            "next_actions": [],
            "materials_reviewed": ["材料"],
        }
        text = json.dumps(reply, ensure_ascii=False)

        def transport(url, key, body, timeout):
            return {"id": "resp_test", "model": body.get("model"),
                    "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                    "status": "completed",
                    "output": [{"type": "message", "status": "completed",
                                "content": [{"type": "output_text",
                                             "text": text}]}],
                    "usage": {"input_tokens": 1, "output_tokens": 1,
                              "total_tokens": 2},
                    "_http_status": 200}

        return SC.run_review(materials, candidate=candidate, criteria=criteria,
                             api_key="test", transport=transport)

    def test_same_request_is_reused_and_changes_are_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            record = self._record(candidate, REVIEW_MATERIALS)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            CS.write_record(out, record)
            hit = CS.find_reusable(
                out, mode="REVIEW",
                materials_sha=record["materials_sha256"],
                candidate_sha=candidate["candidate_sha256"],
                model=record["requested_model"], request_key=record["request_key"],
                images_sha=str(record.get("images_sha256") or ""))
            self.assertIsNotNone(hit)
            # 同材料换背景：请求指纹不同，不能复用。
            changed = dict(record["request_inputs"])
            changed["context_sha256"] = hashlib.sha256(b"new context").hexdigest()
            self.assertIsNone(CS.find_reusable(
                out, mode="REVIEW",
                materials_sha=record["materials_sha256"],
                candidate_sha=candidate["candidate_sha256"],
                model=record["requested_model"],
                request_key=SC.request_key_from_inputs(changed),
                images_sha=str(record.get("images_sha256") or "")))
            # 兜底记录不算有效裁定，永不复用。
            fallback = dict(record)
            fallback["fallback_used"] = True
            out2 = os.path.join(tmp, "out-fallback")
            os.makedirs(out2)
            CS.write_record(out2, fallback)
            self.assertIsNone(CS.find_reusable(
                out2, mode="REVIEW",
                materials_sha=fallback["materials_sha256"],
                candidate_sha=candidate["candidate_sha256"],
                model=fallback["requested_model"], request_key=fallback["request_key"],
                images_sha=str(fallback.get("images_sha256") or "")))

    def test_authorized_fallback_review_record_is_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            criteria = SC.original_criteria()
            reply = {
                "schema": SC.REVIEW_SCHEMA,
                "candidate_sha256": candidate["candidate_sha256"],
                "verdict": "pass", "summary": "全部条件满足",
                "scope": ["scripts/"],
                "criteria": [{"id": row["id"], "status": "met",
                              "evidence": "材料"} for row in criteria],
                "findings": [], "unverified": [], "residual_risks": [],
                "next_actions": [], "materials_reviewed": ["材料"],
            }
            text = json.dumps(reply, ensure_ascii=False)

            def transport(url, key, body, timeout):
                if body.get("model") == SC.DEFAULT_MODEL:
                    return {"id": "r1", "model": "gpt-other",
                            "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                            "status": "completed", "output": [], "_http_status": 200}
                return {"id": "r2", "model": SC.FALLBACK_MODEL,
                        "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                        "status": "completed",
                        "output": [{"type": "message", "status": "completed",
                                    "content": [{"type": "output_text",
                                                 "text": text}]}],
                        "usage": {"input_tokens": 1, "output_tokens": 1,
                                  "total_tokens": 2}, "_http_status": 200}

            record = SC.run_review(
                REVIEW_MATERIALS, candidate=candidate, criteria=criteria,
                api_key="test", transport=transport)
            self.assertTrue(record["fallback_used"])
            self.assertTrue(record["ruling_valid"])
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            CS.write_record(out, record)
            hit = CS.find_reusable(
                out, mode="REVIEW",
                materials_sha=record["materials_sha256"],
                candidate_sha=candidate["candidate_sha256"],
                model=record["requested_model"],
                request_key=record["request_key"],
                images_sha=str(record.get("images_sha256") or ""))
            self.assertIsNotNone(hit)
            self.assertEqual(hit["record"]["actual_model"], SC.FALLBACK_MODEL)

    def test_reasoning_config_cannot_be_reused_when_downgraded(self):
        # 命中前必须仍通过当前记录校验：异常档位 / 自报独立验证都不复用。
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            record = self._record(candidate, REVIEW_MATERIALS)
            for name, mutate in (
                ("effort", lambda rec: rec.update(reasoning_effort="high")),
                ("independent", lambda rec: rec["reasoning_evidence"].update(
                    actual_effort_independently_verified=True)),
            ):
                broken = copy.deepcopy(record)
                mutate(broken)
                out = os.path.join(tmp, f"out-{name}")
                os.makedirs(out)
                CS.write_record(out, broken)
                self.assertIsNone(CS.find_reusable(
                    out, mode="REVIEW",
                    materials_sha=broken["materials_sha256"],
                    candidate_sha=candidate["candidate_sha256"],
                    model="gpt-6.2-sol", request_key=broken["request_key"],
                    images_sha=str(broken.get("images_sha256") or "")),
                    f"{name}: 异常推理记录不得复用")


    def test_historical_high_record_not_reused_by_new_medium_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = make_repo(tmp)
            current = self._record(candidate, REVIEW_MATERIALS)
            self.assertEqual(current["request_inputs"]["reasoning_effort"],
                             "medium")
            self.assertEqual(SC.record_problem(current), [])
            legacy = copy.deepcopy(current)
            legacy["copilot_version"] = "11.17.3"
            # V12.1.0 前主模型是 gpt-6.3-astra（非新别名）。
            legacy["requested_model"] = SC.ASTRA_MODEL
            legacy["actual_model"] = SC.ASTRA_MODEL
            legacy["request_inputs"]["model"] = SC.ASTRA_MODEL
            legacy["model_identity"]["requested_model"] = SC.ASTRA_MODEL
            legacy["model_identity"]["actual_model"] = SC.ASTRA_MODEL
            for item in legacy.get("attempts") or []:
                if isinstance(item, dict):
                    item["model"] = SC.ASTRA_MODEL
                    item["model_resolved"] = SC.ASTRA_MODEL
            legacy["reasoning_effort"] = "high"
            if isinstance(legacy.get("reasoning_resolved"), dict):
                legacy["reasoning_resolved"] = {
                    "effort": "high", "mode": "standard"}
            legacy["reasoning_evidence"]["requested_effort"] = "high"
            if isinstance(legacy["reasoning_evidence"].get("upstream_echo"),
                          dict):
                legacy["reasoning_evidence"]["upstream_echo"]["effort"] = "high"
            config = legacy.get("reasoning_config")
            if isinstance(config, dict):
                config["configured_effort"] = "high"
                config["resolved_effort"] = "high"
                config["serialized_effort"] = "high"
            legacy["request_inputs"].pop("reasoning_effort", None)
            legacy["request_key"] = SC.request_key_from_inputs(
                legacy["request_inputs"])
            self.assertEqual(SC.record_problem(legacy), [])
            self.assertNotEqual(legacy["request_key"], current["request_key"])
            out = os.path.join(tmp, "out-history")
            os.makedirs(out)
            CS.write_record(out, legacy)
            hit = CS.find_reusable(
                out, mode="REVIEW",
                materials_sha=current["materials_sha256"],
                candidate_sha=candidate["candidate_sha256"],
                model=current["requested_model"],
                request_key=current["request_key"],
                images_sha=str(current.get("images_sha256") or ""))
            self.assertIsNone(hit)


if __name__ == "__main__":
    unittest.main()
