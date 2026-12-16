"""CLI 契约：失败不产生裁定、记录核验、无 Dot 依赖、证据命令。"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
CLI = os.path.join(SCRIPTS, "copilot_sol.py")

# 1x1 PNG：用于图片材料契约测试。
PNG_1X1 = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
           b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
           b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")


# 终审材料的必需小节：缺任一项都应被拒绝发送（与 sol_call.validate_materials 同口径）。
REVIEW_MATERIALS = ("## 1. 评审范围\n候选工作区。\n"
                    "## 评审问题\n本轮是否满足条件并应给出什么结论？\n"
                    "## 2. 关键证据\n测试通过；Ran 1 test OK。\n"
                    "## 3. 未验证事项\n无\n"
                    "## 4. 剩余风险\n无\n")

# 最小合规回复：用于“直接入口 / 授权隔离”两项契约，不联网、不落盘。
CONSULT_MIN = {
    "schema": "copilot-sol-consult/v1",
    "judgment": "先修根因",
    "essence": "缓存键与候选身份未绑定",
    "root_cause": "复用键只含材料摘要",
    "root_cause_evidence": "候选变化后旧记录仍被命中",
    "approach_problems": "只补材料摘要无法覆盖候选变化",
    "strategy": "把候选摘要纳入复用键",
    "alternatives": ["每次强制重问（成本高）", "纳入候选摘要（推荐）"],
    "tradeoffs": ["强制重问：结果新鲜但每次都付费", "纳入候选摘要：需保证指纹完整"],
    "next_steps": ["加入候选摘要", "回归失败路径"],
    "risks": ["旧记录被误复用"],
    "unverified": [],
}

REVIEW_PASS_MIN = {
    "schema": "copilot-sol-final-review/v1",
    "verdict": "pass",
    "summary": "全部条件满足",
    "candidate_sha256": "abc123",
    "scope": ["scripts/"],
    "criteria": [{"id": "C1", "status": "met", "evidence": "测试通过"}],
    "findings": [],
    "unverified": [],
    "residual_risks": [],
    "next_actions": [],
    "materials_reviewed": ["候选工作区。"],
}

# 只读 git 子命令白名单：分发脚本不得具备任何交付/改写仓库的能力。
# `hash-object` 不带 `-w` 时只计算 oid，用于核对暂存内容与工作区是否一致。
READ_ONLY_GIT_VERBS = {"rev-parse", "ls-tree", "ls-files", "status", "log",
                       "diff", "show", "cat-file", "describe",
                       "hash-object"}


def _stub_transport(text: str, model: str | None = None):
    """默认回显请求里的模型，让假上游与真实上游行为一致；显式传入可模拟身份不符。"""
    def _transport(url, key, body, timeout):
        return {
            "id": "resp_test", "model": model or body.get("model"),
            "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
            "status": "completed",
            "output": [{"type": "message", "status": "completed",
                        "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            "_http_status": 200,
        }
    return _transport


CONSULT_V2_MIN = {
    "schema": "copilot-sol-consult/v2",
    "assessment": "先修 A",
    "next_actions": ["做 A"],
}


def _consult_transport(SC, reply_obj: dict | None = None, *,
                       fallback: bool = False):
    """返回完整 CONSULT 链路的隔离传输；fallback=True 先模拟主模型身份不符。"""
    reply = json.dumps(reply_obj or CONSULT_V2_MIN, ensure_ascii=False)
    if not fallback:
        return _stub_transport(reply)

    def _fallback_transport(url, key, body, timeout):
        # 首轮返回错误的模型身份，触发可归因的模型级兜底；第二轮才是授权备用。
        model = ("gpt-other" if body.get("model") == SC.DEFAULT_MODEL
                 else SC.FALLBACK_MODELS[0])
        return _stub_transport(reply, model=model)(url, key, body, timeout)

    return _fallback_transport


def _complete_consult(SC, materials: str = "材料",
                      question: str = "下一步？", *, reply_obj: dict | None = None,
                      fallback: bool = False, **kwargs) -> dict:
    """走真实解析/归一化链路生成完整、可核验的 CONSULT 记录。"""
    kwargs = dict(kwargs)
    kwargs.setdefault("api_key", "test")
    kwargs.setdefault("transport", _consult_transport(
        SC, reply_obj, fallback=fallback))
    return SC.run_consult(materials, question=question, **kwargs)


def _wrapped_consult(SC, original, *, calls: list | None = None,
                     reply_obj: dict | None = None,
                     fallback: bool = False):
    """包装真实 run_consult（记录调用次数），仅替换传输层，保留 journal 钩子。"""
    def fake(materials, **kwargs):
        if calls is not None:
            calls.append(1)
        kwargs = dict(kwargs)
        kwargs["transport"] = _consult_transport(
            SC, reply_obj, fallback=fallback)
        kwargs["api_key"] = "test"
        return original(materials, **kwargs)
    return fake


def run_cli(args: list[str], *, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", CLI] + args,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=env, timeout=60)


class FailurePathTests(unittest.TestCase):
    def test_missing_credentials_fails_without_verdict(self):
        """调用失败必须非零退出、写失败记录，且记录里没有 verdict。"""
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, "home")
            out = os.path.join(tmp, "records")
            os.makedirs(home)
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            env = {key: value for key, value in os.environ.items()
                   if key != "CUSTOM_127_API_KEY"}
            env["HOME"] = home
            proc = run_cli(["consult", "--materials", materials,
                            "--out", out], env=env)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"sol-error", proc.stderr)
            files = [name for name in os.listdir(out) if name.endswith(".json")]
            self.assertEqual(len(files), 1)
            with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                record = json.load(fh)
            self.assertFalse(record["ok"])
            self.assertNotIn("verdict", record)
            self.assertEqual(record["mode"], "CONSULT")

    def test_review_without_candidate_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            proc = run_cli(["review", "--materials", materials,
                            "--criteria", materials])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"--candidate", proc.stderr)

    def test_unknown_model_rejected_before_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            proc = run_cli(["consult", "--materials", materials,
                            "--model", "gpt-5", "--out",
                            os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_model_unsupported", proc.stderr)

    def test_missing_image_rejected_before_send(self):
        """图片材料缺失必须在发送前失败，不产生任何记录。"""
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            out = os.path.join(tmp, "out")
            proc = run_cli(["consult", "--materials", materials,
                            "--image", os.path.join(tmp, "nope.png"),
                            "--out", out])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_image_missing", proc.stderr)
            self.assertFalse(os.path.isdir(out) and os.listdir(out))

    def test_image_note_count_mismatch_rejected(self):
        """图片与说明数量不一致必须在发送前拒绝，不产生任何记录。"""
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            png = os.path.join(tmp, "a.png")
            with open(png, "wb") as fh:
                fh.write(PNG_1X1)
            out = os.path.join(tmp, "out")
            proc = run_cli(["consult", "--materials", materials,
                            "--image", png, "--image-note", "图一",
                            "--image-note", "多余", "--out", out])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_image_label_mismatch", proc.stderr)
            self.assertFalse(os.path.isdir(out) and os.listdir(out))


class VisualGuardTests(unittest.TestCase):
    """没有像素证据不得产出视觉判断：文字材料不能冒充“已看画面”。"""

    def _materials(self, tmp: str) -> str:
        path = os.path.join(tmp, "m.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("## 现状\n界面布局与配色见附录。\n")
        return path

    def test_visual_consult_without_images_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            out = os.path.join(tmp, "out")
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "评审这个界面的布局是否合格",
                            "--out", out])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_visual_images_required", proc.stderr)
            self.assertFalse(os.path.isdir(out) and os.listdir(out))

    def test_reason_without_allow_flag_still_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "评审这个界面的布局是否合格",
                            "--reason", "只有文字材料",
                            "--out", os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_visual_images_required", proc.stderr)

    def test_allow_flag_without_reason_still_rejected(self):
        """降级必须同时给标志与理由：只给 `--allow-text-visual` 不足以合法降级。"""
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "评审这个界面的布局是否合格",
                            "--allow-text-visual",
                            "--out", os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_visual_images_required", proc.stderr)

    def test_rejected_consult_never_reaches_send(self):
        """拒绝路径必须在发送前止步：发送入口一次都不能被调用。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        calls: list[tuple] = []

        def _boom(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("拒绝路径不应调用发送入口")

        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            original = SC.run_consult
            SC.run_consult = _boom
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    code = CLImod.main(
                        ["consult", "--materials", materials,
                         "--question", "评审这个界面的布局是否合格", "--visual",
                         "--out", os.path.join(tmp, "out")])
            finally:
                SC.run_consult = original
            self.assertEqual(code, 2)
            self.assertEqual(calls, [])

    def test_text_downgrade_is_recorded_as_unsatisfied(self):
        """显式降级必须留证：记录 visual_review.satisfied=false 与理由。"""
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            out = os.path.join(tmp, "out")
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {key: value for key, value in os.environ.items()
                   if key != "CUSTOM_127_API_KEY"}
            env["HOME"] = home
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "评审这个界面的布局是否合格",
                            "--allow-text-visual", "--reason", "只有文字材料",
                            "--out", out], env=env)
            self.assertNotEqual(proc.returncode, 0)
            files = [name for name in os.listdir(out) if name.endswith(".json")]
            with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                record = json.load(fh)
            visual = record["visual_review"]
            self.assertTrue(visual["required"])
            self.assertFalse(visual["satisfied"])
            self.assertEqual(visual["downgrade"]["reason"], "只有文字材料")

    def _admit(self, **overrides):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
        finally:
            sys.path.pop(0)
        args = argparse.Namespace(
            command="consult", image=[], image_note=[], image_auto=False,
            visual=False, allow_text_visual=False, reason="")
        for key, value in overrides.items():
            setattr(args, key, value)
        return CLImod.admit_visual(args, materials="材料", question="",
                                   context="", bases=[])

    def test_explicit_visual_without_images_rejected_for_review(self):
        """REVIEW 与 CONSULT 同一准入：声明视觉判断却没有图片必须拒绝。"""
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(self._admit(command="review", visual=True))
        self.assertIn("cognition_visual_images_required", err.getvalue())

    def test_visual_image_requires_scene_note(self):
        """视觉判断的每张图都要有场景说明；缺失直接拒绝，不静默附空白图。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertIsNone(self._admit(visual=True, image=[path]))
            self.assertIn("cognition_image_scene_required", err.getvalue())
            admitted = self._admit(visual=True, image=[path],
                                   image_note=["首页-正常状态"])
            self.assertIsNotNone(admitted)
            images, visual, _sha = admitted
            self.assertEqual(len(images), 1)
            self.assertTrue(visual["required"])
            self.assertTrue(visual["satisfied"])
            self.assertTrue(visual["labels_complete"])
            self.assertFalse(visual["understanding"]["verified"])


class ConsultRenderTests(unittest.TestCase):
    """默认报告必须直接展示六项结论，不能要求读者去原始 JSON 里找。"""

    def test_consult_markdown_shows_six_sections(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = {
            "mode": "CONSULT", "requested_model": "gpt-6.2-sol",
            "actual_model": "gpt-6.2-sol", "fallback_used": False,
            "identity_valid": True, "response_valid": True,
            "attempts_count": 1, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "先修 A", "essence": "本质是状态错位",
            "root_cause": "缓存未失效", "root_cause_evidence": "日志 12:01 命中旧值",
            "approach_problems": "重试掩盖了根因",
            "alternatives": ["方案甲", "方案乙"], "tradeoffs": ["甲快乙稳"],
            "risks": ["并发"], "priority": ["先修缓存键", "再补回归"],
            "next_steps": ["先修缓存键"],
        }
        original = SC.run_consult
        reply = {
            "schema": "copilot-sol-consult/v1",
            "judgment": "先修 A", "essence": "本质是状态错位",
            "root_cause": "缓存未失效", "root_cause_evidence": "日志 12:01 命中旧值",
            "approach_problems": "重试掩盖了根因",
            "strategy": "先修缓存键",
            "alternatives": ["方案甲", "方案乙"], "tradeoffs": ["甲快乙稳"],
            "risks": ["并发"], "priority": ["先修缓存键", "再补回归"],
            "next_steps": ["先修缓存键"], "unverified": [],
        }
        SC.run_consult = _wrapped_consult(SC, original, reply_obj=reply)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                out = os.path.join(tmp, "out")
                CLImod.main(["consult", "--materials", materials,
                             "--question", "根因为何？", "--out", out])
                md = [name for name in os.listdir(out) if name.endswith(".md")][0]
                with open(os.path.join(out, md), encoding="utf-8") as fh:
                    text = fh.read()
                self.assertIn("# CONSULT（建议，不是审批）", text)
                for label in ("问题本质", "根因依据", "当前做法的问题",
                              "备选方案", "关键取舍", "优先级",
                              "建议的下一步"):
                    self.assertIn(label, text)
        finally:
            SC.run_consult = original


class PartialEventTests(unittest.TestCase):
    """v11.11.2：首次工程 PARTIAL 事件必须与真实 CONSULT 调用显式绑定。"""

    def setUp(self):
        # 绑定登记区是用户级持久状态；测试必须用独立 scope，不能污染真实登记。
        self._scope = tempfile.TemporaryDirectory()
        self._scope_env = os.environ.get("COPILOT_PARTIAL_SCOPE")
        os.environ["COPILOT_PARTIAL_SCOPE"] = self._scope.name

    def tearDown(self):
        if self._scope_env is None:
            os.environ.pop("COPILOT_PARTIAL_SCOPE", None)
        else:
            os.environ["COPILOT_PARTIAL_SCOPE"] = self._scope_env
        self._scope.cleanup()

    def _event(self, tmp: str, **overrides) -> str:
        event = {
            "task_id": "sess_02e502d1-dfd4-4c02-b618-56d4ab03055c",
            "event_time": "2026-12-13T21:38:08+08:00",
            "trigger_source": "review",
            "finding_id": "REVIEW-1/F9",
            "evidence": "review-1.json verdict=partial；13 findings（11 major）",
            "status_transition": "in_progress → PARTIAL",
            "consult_attempted": True,
        }
        event.update(overrides)
        path = os.path.join(tmp, "partial-event.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(event, fh, ensure_ascii=False)
        return path

    def _record(self) -> dict:
        return {
            "mode": "CONSULT", "requested_model": "gpt-6.3-astra",
            "actual_model": "gpt-6.3-astra", "fallback_used": False,
            "identity_valid": True, "response_valid": True,
            "attempts_count": 1, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "先修 A", "essence": "本质", "root_cause": "根因",
            "root_cause_evidence": "依据", "approach_problems": "问题",
            "alternatives": ["甲", "乙"], "tradeoffs": ["取舍"],
            "next_steps": ["做 A"], "risks": ["风险"],
        }

    def _materials(self, tmp: str) -> str:
        path = os.path.join(tmp, "m.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("任务：修复缓存键。根因尚未完全定位。")
        return path

    def _run(self, CLImod, materials: str, out: str, event: str) -> int:
        return CLImod.main(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event, "--out", out])

    def test_event_binds_request_key_identity_and_result(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        original = SC.run_consult
        calls = []
        SC.run_consult = _wrapped_consult(SC, original, calls=calls)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                event = self._event(tmp)
                out = os.path.join(tmp, "out")
                self.assertEqual(self._run(CLImod, materials, out, event), 0)
                files = [name for name in os.listdir(out)
                         if name.endswith(".json")]
                with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                    record = json.load(fh)
                block = record["partial_event"]
                self.assertEqual(block["actual_model"], record["actual_model"])
                self.assertFalse(block["fallback_used"])
                self.assertEqual(block["consult_result"], "ok")
                self.assertTrue(block["consult_attempted"])
                self.assertEqual(block["event_time"],
                                 "2026-12-13T21:38:08+08:00")
                self.assertEqual(block["status_transition"],
                                 "in_progress → PARTIAL")
                self.assertEqual(len(block["event_sha256"]), 64)
                journal_dir = os.path.join(out, "journal")
                journal_name = [name for name in os.listdir(journal_dir)
                                if name.endswith(".json")][0]
                with open(os.path.join(journal_dir, journal_name),
                          encoding="utf-8") as fh:
                    journal = json.load(fh)
                self.assertEqual(block["request_key"],
                                 journal["request_key"])
                self.assertEqual(journal["partial_event"]["event_sha256"],
                                 block["event_sha256"])
                # 同一 task_id 已成功绑定：唯一性约束拒绝再次绑定。
                self.assertEqual(self._run(CLImod, materials, out, event), 2)
                self.assertEqual(len(calls), 1)
                # 换 task_id 带事件：必须真实调用，不能复用同一请求的缓存。
                event2 = self._event(tmp, task_id="sess-other-task")
                self.assertEqual(self._run(CLImod, materials, out, event2), 0)
                self.assertEqual(len(calls), 2)
        finally:
            SC.run_consult = original

    def test_event_time_without_timezone_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp, event_time="2026-12-13T21:38:08")
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event,
                            "--out", os.path.join(tmp, "out")])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"event_time", proc.stderr)
            self.assertFalse(os.path.isdir(os.path.join(tmp, "out"))
                             and os.listdir(os.path.join(tmp, "out")))

    def test_transition_must_point_to_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp, status_transition="in_progress → PASS")
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event,
                            "--out", os.path.join(tmp, "out")])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"status_transition", proc.stderr)

    def test_partial_self_and_multi_transition_are_rejected(self):
        """首次进入 PARTIAL 不接受 PARTIAL→PARTIAL 或多段状态链。"""
        for transition in ("PARTIAL → PARTIAL", "in_progress → PARTIAL → PASS"):
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                event = self._event(tmp, status_transition=transition)
                proc = run_cli(["consult", "--materials", materials,
                                "--question", "根因为何？",
                                "--partial-event", event,
                                "--out", os.path.join(tmp, "out")])
                self.assertNotEqual(proc.returncode, 0, transition)
                self.assertIn(b"status_transition", proc.stderr)

    def test_false_consult_attempted_is_rejected(self):
        """consult_attempted=false 与“正在发起真实调用”矛盾，必须在发送前拒绝。"""
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp, consult_attempted=False)
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event,
                            "--out", os.path.join(tmp, "out")])
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"consult_attempted", proc.stderr)
            self.assertFalse(os.path.isdir(os.path.join(tmp, "out"))
                             and os.listdir(os.path.join(tmp, "out")))

    def test_failed_consult_keeps_event_record(self):
        """调用失败也必须留下真实失败与事件关联，不伪造模型结果。"""
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            out = os.path.join(tmp, "out")
            home = os.path.join(tmp, "home")
            os.makedirs(home)
            env = {key: value for key, value in os.environ.items()
                   if key != "CUSTOM_127_API_KEY"}
            env["HOME"] = home
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event, "--out", out], env=env)
            self.assertNotEqual(proc.returncode, 0)
            files = [name for name in os.listdir(out) if name.endswith(".json")]
            self.assertTrue(files, "失败也必须写记录")
            with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                record = json.load(fh)
            self.assertFalse(record["ok"])
            block = record["partial_event"]
            self.assertEqual(block["consult_result"], "failed")
            self.assertTrue(block["consult_attempted"])
            self.assertTrue(block.get("error"))
            self.assertEqual(block["request_key"], record["request_key"])
            # 首次绑定失败后，不带 --force 的重试被拒绝，且不产生第二条记录。
            retry = run_cli(["consult", "--materials", materials,
                             "--question", "根因为何？",
                             "--partial-event", event, "--out", out], env=env)
            self.assertEqual(retry.returncode, 2)
            self.assertIn(b"retry", retry.stderr)
            self.assertEqual(len([name for name in os.listdir(out)
                                  if name.endswith(".json")]), 1)
            # 明确 --force --reason 才允许重试同一事件；新记录与原失败记录并存。
            forced = run_cli(["consult", "--materials", materials,
                              "--question", "根因为何？",
                              "--partial-event", event, "--out", out,
                              "--force", "--reason", "重试同一事件"],
                             env=env)
            self.assertNotEqual(forced.returncode, 0)
            records = [name for name in os.listdir(out)
                       if name.endswith(".json")]
            self.assertEqual(len(records), 2)


    def test_future_event_time_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp, event_time="2099-01-01T00:00:00+00:00")
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event,
                            "--out", os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            self.assertIn("晚于当前实际时间", proc.stderr.decode("utf-8"))
            self.assertFalse(os.path.isdir(os.path.join(tmp, "out"))
                             and os.listdir(os.path.join(tmp, "out")))

    def test_evidence_gap_kind_cannot_trigger_engineering_partial_consult(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp, partial_kind="evidence_gap")
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？",
                            "--partial-event", event,
                            "--out", os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            text = proc.stderr.decode("utf-8")
            self.assertIn("evidence_gap", text)
            self.assertIn("不是首次真实工程 PARTIAL", text)
            self.assertFalse(os.path.isdir(os.path.join(tmp, "out"))
                             and os.listdir(os.path.join(tmp, "out")))

    def test_source_trace_and_corrections_are_preserved(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        original = SC.run_consult
        SC.run_consult = _wrapped_consult(SC, original)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                event = self._event(
                    tmp,
                    session_id="sess-raw-01",
                    source_message_id="msg-42",
                    source_message="ZCode 确认测试失败导致实质工程 PARTIAL",
                    partial_kind="engineering",
                    corrections=[{
                        "corrected_at": "2026-12-13T21:40:00+08:00",
                        "field": "finding_id",
                        "previous": "REVIEW-1/F9",
                        "current": "REVIEW-1/F9 corrected",
                        "reason": "补充原始 Finding 标识",
                    }])
                out = os.path.join(tmp, "out")
                self.assertEqual(self._run(CLImod, materials, out, event), 0)
                files = [name for name in os.listdir(out)
                         if name.endswith(".json")]
                with open(os.path.join(out, files[0]),
                          encoding="utf-8") as fh:
                    record = json.load(fh)
                block = record["partial_event"]
                self.assertEqual(block["partial_kind"], "engineering")
                trace = block["source_trace"]
                self.assertEqual(trace["session_id"], "sess-raw-01")
                self.assertEqual(trace["source_message_id"], "msg-42")
                self.assertIn("实质工程 PARTIAL", trace["source_message"])
                self.assertEqual(trace["finding_id"], "REVIEW-1/F9")
                self.assertTrue(block["event_received_at"])
                self.assertGreaterEqual(
                    block["event_confirmation_to_receipt_seconds"], 0)
                # 更正保留原值、修改时间与理由，并规范化 UTC 时间。
                self.assertEqual(block["finding_id"], "REVIEW-1/F9")
                corr = block["corrections"][0]
                self.assertEqual(corr["previous"], "REVIEW-1/F9")
                self.assertEqual(corr["current"], "REVIEW-1/F9 corrected")
                self.assertEqual(corr["corrected_at_utc"],
                                 "2026-12-13T13:40:00+00:00")
                self.assertIn("补充原始 Finding", corr["reason"])
        finally:
            SC.run_consult = original


class ConsultFallbackTests(unittest.TestCase):
    """V11.14.0：授权备用模型成功接管是有效结果，仍透明标注来源。"""

    def test_fallback_consult_is_valid_and_exits_0(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = {
            "mode": "CONSULT", "requested_model": SC.DEFAULT_MODEL,
            "actual_model": SC.FALLBACK_MODEL, "fallback_used": True,
            "identity_valid": True, "response_valid": True,
            "attempts_count": 2, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "兜底判断", "essence": "本质",
            "root_cause": "根因", "next_steps": ["做 A"], "risks": ["风险"],
        }
        original = SC.run_consult
        SC.run_consult = _wrapped_consult(
            SC, original,
            reply_obj={"schema": "copilot-sol-consult/v2",
                       "assessment": "兜底判断", "next_actions": ["做 A"]},
            fallback=True)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                out = os.path.join(tmp, "out")
                code = CLImod.main(["consult", "--materials", materials,
                                    "--question", "根因为何？",
                                    "--out", out])
                self.assertEqual(code, 0)
                files = [name for name in os.listdir(out)
                         if name.endswith(".json")]
                with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                    written = json.load(fh)
                self.assertTrue(written["fallback_used"])
                self.assertTrue(written["identity_valid"])
                self.assertTrue(written["response_valid"])
                md = files[0][:-5] + ".md"
                with open(os.path.join(out, md), encoding="utf-8") as fh:
                    text = fh.read()
                self.assertIn("授权备用模型", text)
                self.assertNotIn("不是主模型结论", text)
        finally:
            SC.run_consult = original

    def test_unauthorized_fallback_identity_still_exits_9(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = {
            "mode": "CONSULT", "requested_model": SC.DEFAULT_MODEL,
            "actual_model": "gpt-unauthorized", "fallback_used": True,
            "identity_valid": False, "response_valid": False,
            "attempts_count": 2, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "判断", "essence": "本质",
            "root_cause": "根因", "next_steps": ["做 A"], "risks": ["风险"],
        }
        original = SC.run_consult
        SC.run_consult = lambda *args, **kwargs: dict(record)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                code = CLImod.main(["consult", "--materials", materials,
                                    "--question", "根因为何？",
                                    "--out", os.path.join(tmp, "out")])
                self.assertEqual(code, 9)
        finally:
            SC.run_consult = original


class ConsultIdentityTests(unittest.TestCase):
    """identity_valid=false 的 CONSULT 不能以 0 退出（哪怕没有发生兜底）。"""

    def test_identity_invalid_exits_9(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = {
            "mode": "CONSULT", "requested_model": "gpt-6.2-sol",
            "actual_model": "gpt-6.2-sol", "fallback_used": False,
            "identity_valid": False, "attempts_count": 1, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "判断", "essence": "本质", "root_cause": "根因",
            "root_cause_evidence": "依据", "approach_problems": "问题",
            "alternatives": ["甲", "乙"], "tradeoffs": ["取舍"],
            "next_steps": ["做 A"], "risks": ["风险"],
        }
        original = SC.run_consult
        SC.run_consult = lambda *args, **kwargs: dict(record)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                code = CLImod.main(["consult", "--materials", materials,
                                    "--question", "根因为何？",
                                    "--out", os.path.join(tmp, "out")])
                self.assertEqual(code, 9)
        finally:
            SC.run_consult = original


class ReviewDriftTests(unittest.TestCase):
    """调用期间现场变化：返回的裁定对当前候选无效，必须非零退出。"""

    def test_post_call_drift_invalidates_ruling(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(root)
            for args in (["init", "-q"],
                         ["config", "user.email", "t@example.com"],
                         ["config", "user.name", "tester"]):
                subprocess.run(["git", "-C", root] + args, check=True,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            with open(os.path.join(root, "a.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("v1\n")
            subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            candidate = CI.capture(root)
            cand_path = os.path.join(tmp, "c.json")
            with open(cand_path, "w", encoding="utf-8") as fh:
                json.dump(candidate, fh)
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            criteria = os.path.join(tmp, "cr.md")
            with open(criteria, "w", encoding="utf-8") as fh:
                fh.write("A1: 条件一\n")
            out = os.path.join(tmp, "out")
            sha = candidate["candidate_sha256"]
            record = {
                "mode": "REVIEW", "verdict": "pass", "summary": "全部满足",
                "scope": ["a.txt"], "criteria": [{"id": "A1", "status": "met",
                                                  "evidence": "测试通过"}],
                "findings": [], "next_actions": [],
                "candidate_sha256": sha, "candidate_sha256_echo": sha,
                "requested_model": "gpt-6.2-sol",
                "actual_model": "gpt-6.2-sol", "fallback_used": False,
                "identity_valid": True, "ruling_valid": True,
                "binding_problems": [], "criteria_problems": [],
                "attempts": [], "attempts_count": 1, "latency_ms": 1,
                "reply_text": json.dumps({"candidate_sha256": sha}),
                "materials_sha256": "m" * 64,
            }
            original_review = SC.run_review
            original_capture = CI.capture
            calls = {"n": 0}

            def fake_capture(*args, **kwargs):
                calls["n"] += 1
                base = original_capture(*args, **kwargs)
                if calls["n"] == 1:
                    return base
                drifted = dict(base)
                drifted["candidate_sha256"] = "f" * 64
                return drifted

            SC.run_review = lambda *args, **kwargs: dict(record)
            CI.capture = fake_capture
            try:
                code = CLImod.main(["review", "--materials", materials,
                                    "--candidate", cand_path,
                                    "--criteria", criteria, "--out", out])
            finally:
                SC.run_review = original_review
                CI.capture = original_capture
            self.assertEqual(code, 9)
            files = [name for name in os.listdir(out)
                     if name.endswith(".json")]
            with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                written = json.load(fh)
            self.assertFalse(written["ruling_valid"])
            self.assertIn("candidate-drift-during-call",
                          written["binding_problems"])
            self.assertEqual(written["candidate_drift"]["recorded"], sha)
            freeze = written["candidate_freeze"]
            self.assertEqual(freeze["schema"], "copilot-candidate-freeze/v1")
            self.assertEqual(freeze["candidate_sha256"], sha)
            self.assertEqual(freeze["frozen_at"], freeze["frozen_at"])  # 非空
            self.assertTrue(freeze["frozen_at"])
            self.assertTrue(freeze["start_verified"])
            self.assertFalse(freeze["end_verified"])
            self.assertEqual(freeze["end_candidate_sha256"], "f" * 64)
            self.assertTrue(freeze["drift"])
            journal_dir = os.path.join(out, "journal")
            journal_name = [name for name in os.listdir(journal_dir)
                            if name.endswith(".json")][0]
            with open(os.path.join(journal_dir, journal_name),
                      encoding="utf-8") as fh:
                journal = json.load(fh)
            journal_freeze = journal["candidate_freeze"]
            self.assertEqual(journal_freeze["schema"],
                             "copilot-candidate-freeze/v1")
            self.assertEqual(journal_freeze["candidate_sha256"], sha)
            self.assertEqual(journal_freeze["workspace"], root)
            self.assertEqual(journal_freeze["state"], "frozen")


def _review_record(candidate_sha: str, criteria_ids: list[str]) -> dict:
    """一份最小的有效 REVIEW 记录（只给假 transport 用，不联网）。"""
    return {
        "mode": "REVIEW", "verdict": "pass", "summary": "全部满足",
        "scope": ["workspace"],
        "criteria": [{"id": cid, "status": "met", "evidence": "测试通过"}
                     for cid in criteria_ids],
        "findings": [], "next_actions": [],
        "candidate_sha256": candidate_sha, "candidate_sha256_echo": candidate_sha,
        "requested_model": "gpt-6.2-sol", "actual_model": "gpt-6.2-sol",
        "fallback_used": False, "identity_valid": True, "ruling_valid": True,
        "binding_problems": [], "criteria_problems": [],
        "attempts": [], "attempts_count": 1, "latency_ms": 1,
        "reply_text": json.dumps({"candidate_sha256": candidate_sha}),
        "materials_sha256": "m" * 64,
    }


class PostCallGateTests(unittest.TestCase):
    """M2：SOL 返回后必须重跑完整门禁，不能只看父仓库摘要。

    子模块在调用窗口内变脏、移指针或不可读，而 `submodule.<name>.ignore=all`
    让父 porcelain 与候选摘要都不变；只比摘要的旧实现会把它当成有效裁定。
    """

    def _git(self, root: str, *args: str) -> str:
        proc = subprocess.run(["git", "-C", root] + list(args),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=True)
        return proc.stdout.decode().strip()

    def _parent_with_submodule(self, tmp: str) -> tuple[str, str]:
        root = os.path.join(tmp, "repo")
        os.makedirs(root)
        for args in (["init", "-q"],
                     ["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            self._git(root, *args)
        with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        self._git(root, "add", "a.txt")
        self._git(root, "commit", "-q", "-m", "init")
        inner = os.path.join(tmp, "inner")
        os.makedirs(inner)
        for args in (["init", "-q"],
                     ["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            self._git(inner, *args)
        with open(os.path.join(inner, "i.txt"), "w", encoding="utf-8") as fh:
            fh.write("inner\n")
        self._git(inner, "add", "i.txt")
        self._git(inner, "commit", "-q", "-m", "inner")
        self._git(root, "-c", "protocol.file.allow=always", "submodule",
                  "add", "-q", inner, "sub")
        self._git(root, "commit", "-q", "-m", "sub")
        # 父仓库配置忽略子模块改动：porcelain 为空，摘要不变。
        self._git(root, "config", "submodule.sub.ignore", "all")
        sub = os.path.join(root, "sub")
        self._git(sub, "config", "user.email", "t@example.com")
        self._git(sub, "config", "user.name", "tester")
        return root, sub

    def _run(self, tmp: str, mutate, restore=None) -> tuple[int, dict]:
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        root, _sub = self._parent_with_submodule(tmp)
        candidate = CI.capture(root)
        cand_path = os.path.join(tmp, "c.json")
        with open(cand_path, "w", encoding="utf-8") as fh:
            json.dump(candidate, fh)
        materials = os.path.join(tmp, "m.md")
        with open(materials, "w", encoding="utf-8") as fh:
            fh.write("材料")
        criteria = os.path.join(tmp, "cr.md")
        with open(criteria, "w", encoding="utf-8") as fh:
            fh.write("A1: 条件一\n")
        out = os.path.join(tmp, "out")
        record = _review_record(candidate["candidate_sha256"], ["A1"])
        original = SC.run_review

        def fake(*args, **kwargs):
            mutate(_sub)
            return dict(record)

        SC.run_review = fake
        try:
            code = CLImod.main(["review", "--materials", materials,
                                "--candidate", cand_path,
                                "--criteria", criteria, "--out", out])
        finally:
            SC.run_review = original
            if restore is not None:
                restore(_sub)
        files = [name for name in os.listdir(out) if name.endswith(".json")]
        with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
            written = json.load(fh)
        return code, written

    def test_dirty_submodule_during_call_invalidates_ruling(self):
        def mutate(sub: str) -> None:
            with open(os.path.join(sub, "i.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("edited\n")

        with tempfile.TemporaryDirectory() as tmp:
            code, written = self._run(tmp, mutate)
        self.assertEqual(code, 9)
        self.assertFalse(written["ruling_valid"])
        self.assertIn("candidate-index-mixed-during-call",
                      written["binding_problems"])
        self.assertEqual(written["candidate_drift"]["reason"],
                         "index-worktree-mixed")
        self.assertEqual(written["candidate_drift"]["mixed"], ["sub"])

    def test_moved_submodule_pointer_during_call_invalidates_ruling(self):
        def mutate(sub: str) -> None:
            with open(os.path.join(sub, "j.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("moved\n")
            self._git(sub, "add", "j.txt")
            self._git(sub, "commit", "-q", "-m", "moved")

        with tempfile.TemporaryDirectory() as tmp:
            code, written = self._run(tmp, mutate)
        self.assertEqual(code, 9)
        self.assertFalse(written["ruling_valid"])
        self.assertEqual(written["candidate_drift"]["mixed"], ["sub"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root 不受目录权限限制，无法真实制造 EACCES")
    def test_unreadable_submodule_during_call_invalidates_ruling(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, written = self._run(
                tmp, lambda sub: os.chmod(sub, 0o000),
                restore=lambda sub: os.chmod(sub, 0o755))
        self.assertEqual(code, 9)
        self.assertFalse(written["ruling_valid"])
        self.assertEqual(written["candidate_drift"]["mixed"], ["sub"])

    def test_unchanged_scene_keeps_ruling_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, written = self._run(tmp, lambda sub: None)
        self.assertEqual(code, 0)
        self.assertTrue(written["ruling_valid"])
        self.assertNotIn("candidate_drift", written)
        freeze = written["candidate_freeze"]
        self.assertTrue(freeze["start_verified"])
        self.assertTrue(freeze["end_verified"])
        self.assertFalse(freeze["drift"])
        self.assertEqual(freeze["end_candidate_sha256"],
                         written["candidate_sha256"])


class RequestKeyParityTests(unittest.TestCase):
    """C6：preflight 显示的 request_key 必须与 review 实际记录身份一致。"""

    def _setup(self, tmp: str, criteria: bool = False
               ) -> tuple[str, str, str, str]:
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        root = os.path.join(tmp, "repo")
        os.makedirs(root)
        for args in (["init", "-q"],
                     ["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            subprocess.run(["git", "-C", root] + args, check=True,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                       check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        candidate = CI.capture(root)
        cand_path = os.path.join(tmp, "c.json")
        with open(cand_path, "w", encoding="utf-8") as fh:
            json.dump(candidate, fh)
        materials = os.path.join(tmp, "m.md")
        with open(materials, "w", encoding="utf-8") as fh:
            fh.write(REVIEW_MATERIALS)
        criteria_path = ""
        if criteria:
            criteria_path = os.path.join(tmp, "cr.md")
            with open(criteria_path, "w", encoding="utf-8") as fh:
                fh.write("A1: 条件一\n")
        return root, cand_path, materials, criteria_path

    def _journal_keys(self, tmp: str, cand_path: str, materials: str,
                      criteria_path: str) -> set[str]:
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        with open(cand_path, encoding="utf-8") as fh:
            sha = json.load(fh)["candidate_sha256"]
        record = _review_record(sha, ["A1"] if criteria_path else [])
        out = os.path.join(tmp, "out")
        argv = ["review", "--materials", materials,
                "--candidate", cand_path, "--out", out]
        if criteria_path:
            argv += ["--criteria", criteria_path]
        original = SC.run_review
        SC.run_review = lambda *args, **kwargs: dict(record)
        try:
            code = CLImod.main(argv)
        finally:
            SC.run_review = original
        self.assertEqual(code, 0)
        keys: set[str] = set()
        journal_dir = os.path.join(out, "journal")
        for name in os.listdir(journal_dir):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(journal_dir, name),
                      encoding="utf-8") as fh:
                keys.add(json.load(fh)["request_key"])
        return keys

    def test_preflight_matches_review_without_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, cand, materials, _cr = self._setup(tmp)
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate", cand, "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            facts = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(facts["criteria"]["count"], 0)
            self.assertEqual(facts["criteria"]["mode"], "none")
            keys = self._journal_keys(tmp, cand, materials, "")
        self.assertEqual(keys, {facts["request_key"]})

    def test_preflight_matches_review_with_criteria(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, cand, materials, criteria = self._setup(tmp, criteria=True)
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate", cand, "--criteria", criteria,
                            "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            facts = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(facts["criteria"]["count"], 1)
            self.assertEqual(facts["criteria"]["mode"], "custom")
            keys = self._journal_keys(tmp, cand, materials, criteria)
        self.assertEqual(keys, {facts["request_key"]})

    def test_images_enter_preflight_request_key(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import sol_call as SC
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            _root, cand, materials, _cr = self._setup(tmp)
            image = os.path.join(tmp, "shot.png")
            with open(image, "wb") as fh:
                fh.write(PNG_1X1)
            plain = run_cli(["preflight", "--materials", materials,
                             "--candidate", cand, "--json"])
            with_image = run_cli(["preflight", "--materials", materials,
                                  "--candidate", cand,
                                  "--image", image, "--image-note", "首页",
                                  "--json"])
            self.assertEqual(plain.returncode, 0, plain.stderr)
            self.assertEqual(with_image.returncode, 0, with_image.stderr)
            base = json.loads(plain.stdout.decode("utf-8"))
            loaded = json.loads(with_image.stdout.decode("utf-8"))
            expected_images_sha = SC.images_digest(
                SC.load_images([image], labels=["首页"]))
        self.assertNotEqual(base["request_key"], loaded["request_key"])
        self.assertEqual(loaded["images_sha256"], expected_images_sha)

    def test_review_visual_without_images_rejected_before_send(self):
        """REVIEW 缺图的拒绝同样发生在发送前：发送入口调用次数为零。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        calls: list[tuple] = []

        def _boom(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("拒绝路径不应调用发送入口")

        with tempfile.TemporaryDirectory() as tmp:
            _root, cand, materials, _cr = self._setup(tmp)
            out = os.path.join(tmp, "out")
            original = SC.run_review
            SC.run_review = _boom
            try:
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    code = CLImod.main(
                        ["review", "--materials", materials, "--candidate", cand,
                         "--visual", "--out", out])
            finally:
                SC.run_review = original
            self.assertEqual(code, 2)
            self.assertIn("cognition_visual_images_required", err.getvalue())
            self.assertEqual(calls, [])
            self.assertFalse(os.path.isdir(out) and os.listdir(out))

    def test_review_visual_image_needs_scene_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, cand, materials, _cr = self._setup(tmp)
            image = os.path.join(tmp, "shot.png")
            with open(image, "wb") as fh:
                fh.write(PNG_1X1)
            proc = run_cli(["review", "--materials", materials,
                            "--candidate", cand, "--visual",
                            "--image", image, "--out", os.path.join(tmp, "out")])
            self.assertEqual(proc.returncode, 2)
            self.assertIn(b"cognition_image_scene_required", proc.stderr)

    def test_review_record_carries_visual_facts(self):
        """REVIEW 成功记录必须带同构 visual_review，且不宣称模型已理解画面。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            _root, cand, materials, _cr = self._setup(tmp)
            with open(cand, encoding="utf-8") as fh:
                sha = json.load(fh)["candidate_sha256"]
            image = os.path.join(tmp, "shot.png")
            with open(image, "wb") as fh:
                fh.write(PNG_1X1)
            out = os.path.join(tmp, "out")
            record = _review_record(sha, [])
            original = SC.run_review
            SC.run_review = lambda *a, **k: dict(record)
            try:
                code = CLImod.main(
                    ["review", "--materials", materials, "--candidate", cand,
                     "--visual", "--image", image,
                     "--image-note", "首页-正常状态", "--out", out])
            finally:
                SC.run_review = original
            self.assertEqual(code, 0)
            files = [name for name in os.listdir(out) if name.endswith(".json")]
            with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                written = json.load(fh)
            visual = written["visual_review"]
            self.assertTrue(visual["required"])
            self.assertTrue(visual["satisfied"])
            self.assertTrue(visual["labels_complete"])
            self.assertEqual(visual["image_count"], 1)
            self.assertEqual(visual["scene_descriptions"][0]["label"],
                             "首页-正常状态")
            self.assertFalse(visual["understanding"]["verified"])


class VerifyTests(unittest.TestCase):
    def _record(self, **overrides) -> dict:
        """用真实调用路径生成一条 REVIEW 记录（不联网：注入假 transport）。

        候选必须是现场真正采集出来的身份（含 workspace），这样 verify 才能按
        原候选重采集；手搓一个没有 workspace 的摘要本身就是无效记录。
        """
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
            import sol_call as SC
        finally:
            sys.path.pop(0)
        ws = tempfile.TemporaryDirectory()
        self.addCleanup(ws.cleanup)
        root = ws.name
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
        candidate = CI.capture(root)
        review = {
            "schema": "copilot-sol-final-review/v1",
            "verdict": "pass",
            "summary": "全部条件满足",
            "candidate_sha256": candidate["candidate_sha256"],
            "scope": ["scripts/"],
            "criteria": [{"id": "C1", "status": "met", "evidence": "测试通过"}],
            "findings": [],
            "unverified": [],
            "residual_risks": [],
            "next_actions": [],
            "materials_reviewed": ["材料"],
        }
        text = json.dumps(review, ensure_ascii=False)

        def transport(url, key, body, timeout):
            return {
                "id": "resp_test", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1,
                          "total_tokens": 2},
                "_http_status": 200,
            }

        record = SC.run_review(
            REVIEW_MATERIALS, candidate=candidate,
            criteria=[{"id": "C1", "text": "x"}],
            api_key="test", transport=transport)
        record.update(overrides)
        self.workspace = root
        return record

    def _verify(self, record: dict) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            return run_cli(["verify", "--record", path])

    def test_valid_record(self):
        proc = self._verify(self._record())
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue(json.loads(proc.stdout)["valid"])

    def test_verify_recaptures_bound_apk(self):
        """记录里绑定的 APK 必须在 verify 时重算：只改 APK 也要报出来。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        record = self._record()
        apk = os.path.join(self.workspace, "app.apk")
        with open(apk, "wb") as fh:
            fh.write(b"apk-v1")
        record["candidate"] = CI.capture(self.workspace, apk=[apk])
        with open(apk, "wb") as fh:
            fh.write(b"apk-v2")
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        self.assertIn("live:changed:apk_sha256",
                      json.loads(proc.stdout)["problems"])

    def test_live_candidate_change_detected_without_candidate_flag(self):
        """只给 --record 也必须按记录里的候选重采集：现场变了要报出来。"""
        record = self._record()
        with open(os.path.join(self.workspace, "a.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("v2\n")
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertIn("live:candidate-changed", problems)

    def test_record_without_workspace_is_invalid(self):
        record = self._record()
        record["candidate"] = {"candidate_sha256": record["candidate_sha256"]}
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        self.assertIn("live:workspace-missing",
                      json.loads(proc.stdout)["problems"])

    def test_record_without_candidate_is_invalid(self):
        """REVIEW 记录没有候选就无法判断审的是不是现在的现场，不得静默跳过。"""
        record = self._record()
        record.pop("candidate", None)
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        self.assertIn("record:no-candidate",
                      json.loads(proc.stdout)["problems"])

    def test_consult_record_without_candidate_is_valid(self):
        """CONSULT 的候选是可选的：没有候选是正常形态，不是无效记录。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import sol_call as SC
        finally:
            sys.path.pop(0)
        consult = {
            "schema": "copilot-sol-consult/v1",
            "judgment": "先修根因",
            "essence": "复用键未绑定候选",
            "root_cause": "复用键只含材料摘要",
            "root_cause_evidence": "候选变化后旧记录仍被命中",
            "approach_problems": "只补材料摘要覆盖不全",
            "strategy": "把候选摘要纳入复用键",
            "alternatives": ["强制重问", "纳入候选摘要（推荐）"],
            "tradeoffs": ["强制重问：新鲜但每次都付费",
                          "纳入候选摘要：可复用，需指纹完整"],
            "next_steps": ["加入候选摘要", "回归失败路径"],
            "risks": ["旧记录被误复用"],
            "unverified": [],
        }
        text = "```json\n" + json.dumps(consult, ensure_ascii=False) + "\n```"

        def transport(url, key, body, timeout):
            return {
                "id": "resp_consult", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1,
                          "total_tokens": 2},
                "_http_status": 200,
            }

        record = SC.run_consult("材料", question="为什么复用命中",
                                api_key="test", transport=transport)
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue(json.loads(proc.stdout)["valid"])

    def test_fallback_record_invalid(self):
        proc = self._verify(self._record(fallback_used=True,
                                         actual_model="gpt-6.2-astra"))
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertTrue(any("fallback" in item for item in problems))

    def test_freeze_not_verified_invalid(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = self._record()
        sha = record["candidate_sha256"]
        record["candidate_freeze"] = {
            "schema": "copilot-candidate-freeze/v1",
            "frozen_at": "2026-12-16T00:00:00+00:00",
            "candidate_sha256": sha,
            "workspace": self.workspace,
            "start_verified": True,
            "post_call_checked_at": "2026-12-16T00:01:00+00:00",
            "end_candidate_sha256": sha,
            "end_verified": True,
            "drift": {},
        }
        self.assertEqual(SC.record_problem(record), [],
                         "有效冻结核验不应引入问题")
        record["candidate_freeze"]["end_verified"] = False
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertIn("candidate-freeze-not-verified", problems)
        self.assertIn("ruling-flag-not-recomputed", problems)

    def test_response_valid_false_invalid(self):
        record = self._record()
        record["response_valid"] = False
        record["model_identity"]["response_valid"] = False
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertIn("response-flag-not-valid", problems)

    def test_fake_pass_without_raw_reply_invalid(self):
        proc = self._verify(self._record(reply_text="", reply_sha256=""))
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertIn("raw-reply-missing", problems)

    def test_noncompliant_original_reply_is_invalid(self):
        """原文漏报条件、记录如实保存：verify 仍必须判无效并退出 9。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import sol_call as SC
        finally:
            sys.path.pop(0)
        base = self._record()
        text = json.dumps({"schema": "copilot-sol-final-review/v1",
                           "verdict": "partial", "summary": "缺 C2",
                           "candidate_sha256": base["candidate_sha256"],
                           "scope": ["scripts/"],
                           "criteria": [{"id": "C1", "status": "met",
                                         "evidence": "测试通过"}],
                           "findings": [], "unverified": [],
                           "residual_risks": [], "next_actions": ["补齐 C2"],
                           "materials_reviewed": ["材料"]},
                          ensure_ascii=False)

        def transport(url, key, body, timeout):
            return {
                "id": "resp_test", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1,
                          "total_tokens": 2},
                "_http_status": 200,
            }

        record = SC.run_review(
            REVIEW_MATERIALS, candidate=base["candidate"],
            criteria=[{"id": "C1", "text": "x"}, {"id": "C2", "text": "y"}],
            api_key="test", transport=transport)
        self.assertFalse(record["ruling_valid"])
        proc = self._verify(record)
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertIn("criteria:criterion-missing:C2", problems)

    def test_hand_edited_verdict_invalid(self):
        """把 pass 手工改成 blocked：原文仍是 pass，必须被判无效。"""
        proc = self._verify(self._record(verdict="blocked"))
        self.assertEqual(proc.returncode, 9)
        problems = json.loads(proc.stdout)["problems"]
        self.assertIn("verdict-not-derived-from-reply", problems)


class PairedPassConsumptionTests(unittest.TestCase):
    """C4/C8 成对证据：完整 CLI 路径下有效 PASS 被消费，原始 PASS 不合规被拒绝。

    不是解析层单测：走 `review` 子命令的真实入口（候选重采集、请求指纹、记录落盘、
    退出码），再把落盘记录交给 `verify` 子命令重放原文。运输层用桩，不联网。
    """

    def _workspace(self) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "repo")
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
        return root

    def _review(self, root: str, reply: dict, *,
                materials_text: str = REVIEW_MATERIALS,
                out: str = "", expect_records: int = 1
                ) -> tuple[int, dict, str, str]:
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        candidate = CI.capture(root)
        cand_path = os.path.join(tmp.name, "candidate.json")
        with open(cand_path, "w", encoding="utf-8") as fh:
            json.dump(candidate, fh)
        materials = os.path.join(tmp.name, "materials.md")
        with open(materials, "w", encoding="utf-8") as fh:
            fh.write(materials_text)
        criteria = os.path.join(tmp.name, "criteria.md")
        with open(criteria, "w", encoding="utf-8") as fh:
            fh.write("A1: 条件一\nA2: 条件二\n")
        out = out or os.path.join(tmp.name, "out")
        text = json.dumps(reply, ensure_ascii=False)

        def transport(url, key, body, timeout):
            return {
                "id": "resp_test", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1,
                          "total_tokens": 2},
                "_http_status": 200,
            }

        # 只替换运输层：其余（发送前重采集、request_key、硬化、落盘、退出码）
        # 全部走真实实现。
        real = SC.run_review

        def fake(materials_text, **kwargs):
            kwargs.pop("transport", None)
            # 测试只替换运输层：显式注入固定测试 Key，避免读取本机 Provider 凭据。
            # 生产 CLI 不传该参数，仍走 resolve_api_key() 的失败关闭路径。
            kwargs["api_key"] = "test"
            return real(materials_text, transport=transport, **kwargs)

        SC.run_review = fake
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out_buf:
                with contextlib.redirect_stderr(io.StringIO()):
                    code = CLImod.main(["review", "--materials", materials,
                                        "--candidate", cand_path,
                                        "--criteria", criteria, "--out", out])
        finally:
            SC.run_review = real
        files = [name for name in os.listdir(out) if name.endswith(".json")]
        self.assertEqual(len(files), expect_records, files)
        newest = max(files, key=lambda name: os.path.getmtime(os.path.join(out, name)))
        path = os.path.join(out, newest)
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        return code, record, path, out_buf.getvalue()

    def _reply(self, criteria: list[dict], sha: str) -> dict:
        return {
            "schema": "copilot-sol-final-review/v1",
            "verdict": "pass",
            "summary": "全部条件满足",
            "candidate_sha256": sha,
            "scope": ["a.txt"],
            "criteria": criteria,
            "findings": [],
            "unverified": [],
            "residual_risks": [],
            "next_actions": [],
            "materials_reviewed": ["材料"],
        }

    def test_valid_pass_is_consumed_offline(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        root = self._workspace()
        sha = CI.capture(root)["candidate_sha256"]
        reply = self._reply(
            [{"id": "A1", "status": "met", "evidence": "测试一通过"},
             {"id": "A2", "status": "met", "evidence": "测试二通过"}], sha)
        code, record, path, cli_out = self._review(root, reply)
        self.assertEqual(code, 0)
        self.assertTrue(record["ruling_valid"])
        self.assertEqual(record["verdict"], "pass")
        self.assertIn("verdict=pass valid=True", cli_out)
        proc = run_cli(["verify", "--record", path])
        self.assertEqual(proc.returncode, 0, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["valid"])
        self.assertEqual(data["verdict"], "pass")
        # 材料也参与消费核验：同一份材料通过，改过材料即失效。
        with tempfile.TemporaryDirectory() as tmp:
            same = os.path.join(tmp, "same.md")
            with open(same, "w", encoding="utf-8") as fh:
                fh.write(REVIEW_MATERIALS)
            proc = run_cli(["verify", "--record", path, "--materials", same])
            self.assertEqual(proc.returncode, 0, proc.stdout)
            changed = os.path.join(tmp, "changed.md")
            with open(changed, "w", encoding="utf-8") as fh:
                fh.write(REVIEW_MATERIALS + "\n## 5. 补充\n新证据。\n")
            proc = run_cli(["verify", "--record", path, "--materials", changed])
            self.assertEqual(proc.returncode, 9, proc.stdout)
            self.assertIn("materials-changed", json.loads(proc.stdout)["problems"])

    def test_original_pass_missing_criterion_keeps_raw_and_rejects(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        root = self._workspace()
        sha = CI.capture(root)["candidate_sha256"]
        # 原始回复自称 pass，却漏报 A2：记录必须保原文、把裁定判无效并拒绝消费。
        reply = self._reply(
            [{"id": "A1", "status": "met", "evidence": "测试一通过"}], sha)
        reply["next_actions"] = ["补齐 A2 的证据后重新提交"]
        code, record, path, cli_out = self._review(root, reply)
        self.assertEqual(code, 9)
        self.assertFalse(record["ruling_valid"])
        self.assertEqual(record["verdict"], "partial")
        self.assertIn("pass_with_criteria_problems", record["verdict_adjusted"])
        raw = json.dumps(reply, ensure_ascii=False)
        self.assertEqual(record["reply_text"], raw)
        self.assertEqual(record["reply_sha256"],
                         hashlib.sha256(raw.encode("utf-8")).hexdigest())
        self.assertIn("criterion-missing:A2", record["criteria_problems"])
        # 人读输出以有效性为先：无效结果不得显示成正式 PASS/BLOCKED。
        self.assertIn("无有效裁定", cli_out)
        self.assertIn("original_verdict=pass", cli_out)
        # 摘要与授权提示也不得脱离有效性：无效结果不能出现未限定的 summary 或
        # “SOL PASS 仅…”的正式裁定语。
        self.assertIn("original_summary（无效，不作为结论）: 全部条件满足", cli_out)
        self.assertNotIn("summary: 全部满足", cli_out)
        self.assertNotIn("SOL PASS 仅为工程质量裁定", cli_out)
        with open(path[:-5] + ".md", encoding="utf-8") as fh:
            report = fh.read()
        first = report.splitlines()[0]
        self.assertTrue(first.startswith("# FINAL REVIEW — 无有效裁定"), first)
        self.assertNotIn("# FINAL REVIEW — PASS", report)
        self.assertIn("原始回复裁词：PASS（无效，不作为裁定）", report)
        self.assertIn("原始摘要：全部条件满足", report)
        self.assertIn("本记录无有效裁定", report)
        self.assertNotIn("SOL PASS 仅为工程质量裁定", report)
        proc = run_cli(["verify", "--record", path])
        self.assertEqual(proc.returncode, 9)
        data = json.loads(proc.stdout)
        self.assertFalse(data["valid"])
        self.assertIn("criteria:criterion-missing:A2", data["problems"])

    def test_same_candidate_changed_materials_is_a_new_request(self):
        """同候选同合同换材料：历史提示保留，但不得复用旧裁定。"""
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        root = self._workspace()
        sha = CI.capture(root)["candidate_sha256"]
        reply = self._reply(
            [{"id": "A1", "status": "met", "evidence": "测试一通过"},
             {"id": "A2", "status": "met", "evidence": "测试二通过"}], sha)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            code, first, first_path, _ = self._review(root, reply, out=out)
            self.assertEqual(code, 0)
            self.assertTrue(first["ruling_valid"])
            code, second, second_path, _ = self._review(
                root, reply, out=out, expect_records=2,
                materials_text=REVIEW_MATERIALS + "\n## 5. 补充\n新证据。\n")
        self.assertEqual(code, 0)
        self.assertNotEqual(first_path, second_path)
        self.assertNotEqual(first["materials_sha256"], second["materials_sha256"])
        self.assertNotEqual(first["request_key"], second["request_key"])
        self.assertEqual(first["candidate_sha256"], second["candidate_sha256"])
        self.assertEqual(first["criteria"], second["criteria"])


class RetainedCapabilityTests(unittest.TestCase):
    """C7/C8 未退役能力的代表性回归：CLI 面固定，离线命令仍可用。"""

    def test_cli_surface_is_the_retained_set(self):
        import argparse
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
        finally:
            sys.path.pop(0)
        parser = CLImod.build_parser()
        names: set[str] = set()
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                names.update(action.choices)
        self.assertEqual(names, {"consult", "review", "criteria", "preflight",
                                 "evidence", "verify", "doctor"})

    def test_offline_commands_still_work(self):
        """criteria / preflight 是不联网能力；退役旧架构不得把它们一起删掉。"""
        proc = run_cli(["criteria", "--json"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        contract = json.loads(proc.stdout)
        self.assertEqual(contract["ids"], [f"C{i}" for i in range(1, 11)])
        self.assertTrue(contract["contract_ok"])
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "materials.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write(REVIEW_MATERIALS)
            candidate = os.path.join(tmp, "candidate.json")
            proc = run_cli(["evidence", "--workspace", ROOT, "--out", candidate])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            proc = run_cli(["preflight", "--materials", materials,
                            "--candidate", candidate, "--criteria", "original",
                            "--json"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ready"], report)
            self.assertEqual(report["criteria"]["count"], 10)
            self.assertEqual(report["criteria"]["mode"], "original")


class PriorReviewGuardTests(unittest.TestCase):
    """同一候选同一条件合同不得重复完整 REVIEW：本地扫描既有有效记录。"""

    def test_find_prior_review_matches_candidate_and_contract(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        criteria = [{"id": "C1", "text": "x"}]
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=criteria, api_key="test",
            transport=_stub_transport(json.dumps(REVIEW_PASS_MIN,
                                                 ensure_ascii=False)))
        self.assertTrue(record["ruling_valid"])
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "r.json"), "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            sha = SC.criteria_identity(criteria)
            self.assertIsNotNone(CLImod.find_prior_review(
                tmp, candidate_sha="abc123", criteria_sha=sha))
            self.assertIsNone(CLImod.find_prior_review(
                tmp, candidate_sha="abc123", criteria_sha="other"))
            self.assertIsNone(CLImod.find_prior_review(
                tmp, candidate_sha="new", criteria_sha=sha))

    def test_duplicate_review_is_only_a_hint(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(root)
            for args in (["init", "-q"],
                         ["config", "user.email", "t@example.com"],
                         ["config", "user.name", "tester"]):
                subprocess.run(["git", "-C", root] + args, check=True,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as fh:
                fh.write("v1\n")
            subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            candidate = CI.capture(root)
            cand_path = os.path.join(tmp, "c.json")
            with open(cand_path, "w", encoding="utf-8") as fh:
                json.dump(candidate, fh)
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write(REVIEW_MATERIALS)
            criteria_path = os.path.join(tmp, "cr.md")
            with open(criteria_path, "w", encoding="utf-8") as fh:
                fh.write("A1: 条件一\n")
            criteria = [{"id": "A1", "text": "条件一"}]
            prior = SC.run_review(
                REVIEW_MATERIALS, candidate=candidate, criteria=criteria,
                api_key="test",
                transport=_stub_transport(json.dumps(
                    {**REVIEW_PASS_MIN, "candidate_sha256":
                     candidate["candidate_sha256"],
                     "criteria": [{"id": "A1", "status": "met",
                                   "evidence": "测试通过"}]},
                    ensure_ascii=False)))
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            with open(os.path.join(out, "review-prior.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(prior, fh)
            original = SC.run_review
            calls = {"n": 0}

            def fake_review(*args, **kwargs):
                calls["n"] += 1
                return dict(prior)

            SC.run_review = fake_review
            out_buf, err_buf = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out_buf), \
                        contextlib.redirect_stderr(err_buf):
                    code = CLImod.main(["review", "--materials", materials,
                                        "--candidate", cand_path,
                                        "--criteria", criteria_path,
                                        "--out", out])
            finally:
                SC.run_review = original
            # 提示不改变发送资格；同一完整请求命中既有记录时直接复用，不重复付费。
            self.assertEqual(code, 0)
            self.assertIn("review-duplicate", err_buf.getvalue())
            self.assertEqual(calls["n"], 0)
            self.assertIn("reuse:", out_buf.getvalue())


class CommandTests(unittest.TestCase):
    def test_doctor_reports_config_facts(self):
        proc = run_cli(["doctor"])
        self.assertIn(proc.returncode, (0, 2))
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema"], "copilot-sol-doctor/v1")
        self.assertEqual(data["default_model"], "gpt-6.3-astra-medium")
        self.assertEqual(data["default_effort"], "medium")
        self.assertEqual(data["fallback_models"],
                         ["gpt-6.3-astra", "gpt-6.2-sol"])
        self.assertEqual(data["fallback_efforts"], ["medium", "high"])
        self.assertEqual(data["max_model_attempts"], 3)
        self.assertEqual(data["model_aliases"],
                         {"gpt-6.3-astra-medium": "gpt-6.3-astra"})
        self.assertIn("credentials_present", data)

    def test_evidence_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "c.json")
            proc = run_cli(["evidence", "--workspace", ROOT,
                            "--out", target])
            self.assertEqual(proc.returncode, 0)
            with open(target, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["kind"], "git")
            self.assertEqual(len(data["candidate_sha256"]), 64)

    def test_cli_has_no_dot_dependency(self):
        for name in sorted(os.listdir(SCRIPTS)):
            if not name.endswith(".py"):
                continue
            self.assertFalse(name.startswith("dot_"),
                             f"Dot 模块仍在分发脚本中：{name}")
            with open(os.path.join(SCRIPTS, name), encoding="utf-8") as fh:
                text = fh.read()
            for forbidden in ("import dot_", "import governance",
                              "import copilot_dispatch", "import cognition_schedule",
                              "import review_policy", "import native_bridge"):
                self.assertNotIn(forbidden, text,
                                 f"{name} 仍依赖已退役模块：{forbidden}")

    def test_distributed_files_are_only_sol_layer(self):
        expected = {
            "sol_call.py", "candidate_identity.py", "copilot_sol.py",
            "copilot_stop_guard.py", "lib_common.py", "copilot_common.py",
            "copilot_policy.py", "copilot_provenance.py", "copilot_inputs.py",
            "copilot_visual.py", "copilot_outputs.py", "copilot_prompts.py",
            "copilot_payload.py", "copilot_request.py",
            "copilot_review_context.py", "copilot_verification.py",
            "copilot_cli_common.py", "copilot_journal.py",
            "copilot_partial.py", "copilot_render.py",
            "copilot_preflight.py", "copilot_records.py",
        }
        actual = {name for name in os.listdir(SCRIPTS) if name.endswith(".py")}
        self.assertEqual(actual, expected)


class DirectEntryTests(unittest.TestCase):
    """C2：CONSULT 与 FINAL REVIEW 直接入口在没有任何 Dot 状态的目录里即可完成。"""

    def test_entries_run_without_dot_state(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import sol_call as SC
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                consult = SC.run_consult(
                    "目标与条件：验证直接入口不依赖 Dot。",
                    question="没有 Dot 状态时 CONSULT 能否完成？",
                    api_key="test",
                    transport=_stub_transport(
                        json.dumps(CONSULT_MIN, ensure_ascii=False)))
                review = SC.run_review(
                    REVIEW_MATERIALS,
                    candidate={"candidate_sha256": "abc123"},
                    criteria=[{"id": "C1", "text": "条件一"}],
                    api_key="test",
                    transport=_stub_transport(
                        json.dumps(REVIEW_PASS_MIN, ensure_ascii=False)))
            finally:
                os.chdir(cwd)
            self.assertTrue(consult["ok"], consult.get("error"))
            self.assertEqual(consult["mode"], "CONSULT")
            self.assertEqual(review["verdict"], "pass")
            self.assertTrue(review["ruling_valid"])
            # 空目录起步就完成两次调用：既不读也不建任何 Dot 状态目录/文件。
            self.assertEqual(os.listdir(tmp), [],
                             "直接入口不得在工作目录留下任何状态")


class AuthorizationIsolationTests(unittest.TestCase):
    """C8：有效 PASS 只是工程质量判断，不产生也不可代执行任何交付授权。"""

    def test_valid_pass_output_declares_no_authorization(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as COPILOT
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "条件一"}], api_key="test",
            transport=_stub_transport(
                json.dumps(REVIEW_PASS_MIN, ensure_ascii=False)))
        self.assertEqual(record["verdict"], "pass")
        self.assertTrue(record["ruling_valid"])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            COPILOT.print_summary(record, ("/tmp/r.json", "/tmp/r.md"))
        output = buffer.getvalue()
        self.assertIn(
            "不产生 COMMIT / PUSH / PR / MERGE / RELEASE / DEPLOY", output)
        # 裁定记录只携带结论与证据，不含任何交付动作字段。
        for key in ("commit", "push", "pull_request", "merge", "release",
                    "deploy"):
            self.assertNotIn(key, record)

    def test_distributed_git_usage_is_read_only(self):
        """分发脚本只允许只读 git 子命令：PASS 之后不存在可代执行的交付路径。"""
        path = os.path.join(SCRIPTS, "candidate_identity.py")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        calls = re.findall(r"_run_git\((.{0,240}?)\)", text, re.S)
        self.assertTrue(calls, "未找到 _run_git 调用，测试需同步更新")
        for call in calls:
            for verb in re.findall(r'\[\s*"([^"]+)"', call):
                if verb == "config":
                    # 只允许读取 core.fileMode / core.symlinks（判断可执行位与
                    # 符号链接占位检出是否参与暂存），不允许任何写配置的形态。
                    self.assertRegex(
                        call,
                        r'\["config",\s*"--bool",\s*"core\.(fileMode|symlinks)"\]',
                        "分发脚本只允许读取 core.fileMode / core.symlinks")
                    continue
                self.assertIn(verb, READ_ONLY_GIT_VERBS,
                              f"出现非只读 git 子命令：{verb}")


class ImageMaterialTests(unittest.TestCase):
    """图片能力必须真的可用：完整图片进入请求，截断图片在本地就被挡下。"""

    def _sol(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import sol_call as SC
        finally:
            sys.path.pop(0)
        return SC

    def test_valid_png_is_loaded_and_delivered(self):
        SC = self._sol()
        with tempfile.TemporaryDirectory() as tmp:
            png = os.path.join(tmp, "a.png")
            with open(png, "wb") as fh:
                fh.write(PNG_1X1)
            images = SC.load_images([png], labels=["页面"])
            self.assertEqual(len(images), 1)
            self.assertEqual(images[0]["mime"], "image/png")
            self.assertEqual((images[0]["width"], images[0]["height"]), (1, 1))
            self.assertTrue(images[0]["data_url"].startswith(
                "data:image/png;base64,"))
            payload = SC.build_payload("材料", images=images)
            attached = SC.verify_payload_images(payload, images)
            self.assertTrue(attached["verified"], attached)
            delivery = SC.image_delivery(images, payload)
            self.assertEqual(delivery["schema"], "copilot-image-delivery/v1")

    def test_truncated_png_rejected(self):
        SC = self._sol()
        with tempfile.TemporaryDirectory() as tmp:
            png = os.path.join(tmp, "broken.png")
            with open(png, "wb") as fh:
                fh.write(PNG_1X1[:-12])  # 截掉 IEND：开头仍是合法魔术字节
            with self.assertRaises(SC.CognitionError) as ctx:
                SC.load_images([png])
            self.assertEqual(ctx.exception.code,
                             "cognition_image_integrity_failed")


class StaleCandidateGuardTests(unittest.TestCase):
    """传入旧候选 JSON 时必须在发送前拒绝：不能靠历史候选复用旧 pass。"""

    def test_review_refuses_stale_candidate_json(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(root)
            for args in (["init", "-q"],
                         ["config", "user.email", "t@example.com"],
                         ["config", "user.name", "tester"]):
                subprocess.run(["git", "-C", root] + args, check=True,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            with open(os.path.join(root, "a.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("v1\n")
            subprocess.run(["git", "-C", root, "add", "a.txt"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["git", "-C", root, "commit", "-q", "-m", "init"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            candidate = CI.capture(root)
            path = os.path.join(tmp, "candidate.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(candidate, fh)
            with open(os.path.join(root, "a.txt"), "w",
                      encoding="utf-8") as fh:
                fh.write("v2\n")
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            criteria = os.path.join(tmp, "c.txt")
            with open(criteria, "w", encoding="utf-8") as fh:
                fh.write("A1: 条件一\n")
            out = os.path.join(tmp, "out")
            proc = run_cli(["review", "--materials", materials,
                            "--candidate", path, "--criteria", criteria,
                            "--out", out])
            self.assertEqual(proc.returncode, 9)
            self.assertIn(b"candidate-changed", proc.stderr)
            self.assertFalse(os.path.isdir(out) and os.listdir(out))


class MixedIndexGuardTests(unittest.TestCase):
    """暂存内容未被候选摘要覆盖时，review 与 preflight 都必须在付费前拒绝。

    状态全部由真实 Git 操作产生：两侧都变的普通混合态（`MM`/`AM`/`RM`），以及
    `assume-unchanged` 把 index 分歧压成单侧 `M ` 的隐藏态；`filemode-alias` 与
    `submodule-moved`/`submodule-dirty` 覆盖本轮新增的暂存模式与子模块内部状态边界。
    """

    STATES = {
        "MM": "a.txt",
        "AM": "n.txt",
        "RM": "b.txt",
        "hidden-M ": "a.txt",
        "hidden-mode": "a.txt",
        "filemode-alias": "a.txt",
        "submodule-moved": "sub",
        "submodule-dirty": "sub",
    }

    @staticmethod
    def _git(root: str, *args: str, data: bytes | None = None) -> bytes:
        proc = subprocess.run(["git", "-C", root] + list(args), input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=True)
        return proc.stdout

    def _repo_with_state(self, root: str, state: str) -> str:
        for args in (["init", "-q"],
                     ["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            self._git(root, *args)
        if state == "filemode-alias":
            # core.fileMode=false 时 Git 忽略物理可执行位：暂存模式只能靠
            # HEAD 基准证明，物理证据不足以证明 755 是用户本意。
            self._git(root, "config", "core.fileMode", "false")
        a_path = os.path.join(root, "a.txt")
        with open(a_path, "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        self._git(root, "add", "a.txt")
        self._git(root, "commit", "-q", "-m", "init")
        path = "a.txt"
        if state == "MM":
            with open(a_path, "w", encoding="utf-8") as fh:
                fh.write("v2\n")
            self._git(root, "add", "a.txt")
            with open(a_path, "w", encoding="utf-8") as fh:
                fh.write("v1\n")
        elif state == "AM":
            path = "n.txt"
            with open(os.path.join(root, path), "w", encoding="utf-8") as fh:
                fh.write("staged\n")
            self._git(root, "add", path)
            with open(os.path.join(root, path), "w", encoding="utf-8") as fh:
                fh.write("worktree\n")
        elif state == "RM":
            self._git(root, "mv", "a.txt", "b.txt")
            path = "b.txt"
            with open(os.path.join(root, path), "w", encoding="utf-8") as fh:
                fh.write("worktree\n")
        elif state == "hidden-M ":
            oid = self._git(root, "hash-object", "-w", "--stdin",
                            data=b"staged-only\n").decode().strip()
            self._git(root, "update-index", "--cacheinfo",
                      f"100644,{oid},a.txt")
            self._git(root, "update-index", "--assume-unchanged", "a.txt")
        elif state == "hidden-mode":
            os.chmod(a_path, 0o755)
            self._git(root, "add", "a.txt")
            os.chmod(a_path, 0o644)
            self._git(root, "update-index", "--assume-unchanged", "a.txt")
        elif state == "filemode-alias":
            # 暂存 +x 但物理文件仍是 0644：porcelain 只报 `M `，摘要不变。
            self._git(root, "update-index", "--chmod=+x", "a.txt")
        elif state in ("submodule-moved", "submodule-dirty"):
            path = "sub"
            sub = self._add_submodule(root)
            if state == "submodule-moved":
                with open(os.path.join(sub, "j.txt"), "w",
                          encoding="utf-8") as fh:
                    fh.write("moved\n")
                self._git(sub, "add", "j.txt")
                self._git(sub, "commit", "-q", "-m", "moved")
            else:
                # 脏工作区被 `submodule.<name>.ignore=all` 从父 porcelain 隐藏：
                # 旧判据放行，新判据必须在付费前拒绝。
                self._git(root, "config", "submodule.sub.ignore", "all")
                with open(os.path.join(sub, "i.txt"), "w",
                          encoding="utf-8") as fh:
                    fh.write("edited\n")
        else:
            raise AssertionError(state)
        return path

    def _add_submodule(self, root: str) -> str:
        inner = os.path.join(os.path.dirname(root), "inner-repo")
        os.makedirs(inner)
        for args in (["init", "-q"],
                     ["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            self._git(inner, *args)
        with open(os.path.join(inner, "i.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("inner\n")
        self._git(inner, "add", "i.txt")
        self._git(inner, "commit", "-q", "-m", "inner")
        self._git(root, "-c", "protocol.file.allow=always",
                  "submodule", "add", "-q", inner, "sub")
        self._git(root, "commit", "-q", "-m", "add sub")
        sub = os.path.join(root, "sub")
        for args in (["config", "user.email", "t@example.com"],
                     ["config", "user.name", "tester"]):
            self._git(sub, *args)
        return sub

    def _candidate_file(self, root: str, tmp: str) -> str:
        sys.path.insert(0, SCRIPTS)
        try:
            import candidate_identity as CI
        finally:
            sys.path.pop(0)
        candidate = CI.capture(root)
        path = os.path.join(tmp, "candidate.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(candidate, fh)
        return path

    def test_review_refuses_mixed_index_before_send(self):
        for state, expected in self.STATES.items():
            with self.subTest(state=state):
                with tempfile.TemporaryDirectory() as tmp:
                    root = os.path.join(tmp, "repo")
                    os.makedirs(root)
                    self.assertEqual(
                        self._repo_with_state(root, state), expected)
                    path = self._candidate_file(root, tmp)
                    materials = os.path.join(tmp, "m.md")
                    with open(materials, "w", encoding="utf-8") as fh:
                        fh.write("材料")
                    out = os.path.join(tmp, "out")
                    proc = run_cli(["review", "--materials", materials,
                                    "--candidate", path, "--out", out])
                    self.assertEqual(proc.returncode, 9)
                    self.assertIn("暂存区内容未被候选摘要覆盖",
                                  proc.stderr.decode("utf-8"))
                    self.assertIn(expected, proc.stderr.decode("utf-8"))
                    self.assertFalse(os.path.isdir(out) and os.listdir(out))

    def test_preflight_reports_mixed_index(self):
        for state, expected in self.STATES.items():
            with self.subTest(state=state):
                with tempfile.TemporaryDirectory() as tmp:
                    root = os.path.join(tmp, "repo")
                    os.makedirs(root)
                    self.assertEqual(
                        self._repo_with_state(root, state), expected)
                    path = self._candidate_file(root, tmp)
                    materials = os.path.join(tmp, "m.md")
                    with open(materials, "w", encoding="utf-8") as fh:
                        fh.write(REVIEW_MATERIALS)
                    criteria = os.path.join(tmp, "c.txt")
                    with open(criteria, "w", encoding="utf-8") as fh:
                        fh.write("A1: 条件一\n")
                    proc = run_cli(["preflight", "--materials", materials,
                                    "--candidate", path,
                                    "--criteria", criteria, "--json"])
                    self.assertEqual(proc.returncode, 2)
                    facts = json.loads(proc.stdout.decode("utf-8"))
                    self.assertEqual(
                        facts["candidate"]["index_worktree_mixed"], [expected])
                    self.assertTrue(any("暂存区内容未被候选摘要覆盖" in item
                                        for item in facts["problems"]))


class FailureRecordTests(unittest.TestCase):
    """失败记录必须如实写出兜底与实际模型，不能把兜底失败伪装成主模型失败。"""

    def test_failure_record_reports_fallback_and_attempts(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CS
            import sol_call as SC
        finally:
            sys.path.pop(0)
        exc = SC.CognitionTimeoutError("cognition_timeout", "上游超时")
        exc.attempts = [{"model": "gpt-6.2-sol", "ok": False},
                        {"model": "gpt-6.2-astra", "ok": False}]
        exc.model_resolved = ""
        with tempfile.TemporaryDirectory() as tmp:
            path = CS.write_failure(tmp, mode="REVIEW", exc=exc,
                                    materials="材料", candidate=None,
                                    model="gpt-6.2-sol")
            with open(path, encoding="utf-8") as fh:
                record = json.load(fh)
        self.assertFalse(record["ok"])
        self.assertTrue(record["fallback_used"])
        self.assertEqual(record["requested_model"], "gpt-6.2-sol")
        self.assertEqual(len(record["attempts"]), 2)
        self.assertNotIn("verdict", record)

    def test_failure_record_keeps_received_reply(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CS
            import sol_call as SC
        finally:
            sys.path.pop(0)
        exc = SC.CognitionResponseError("cognition_candidate_binding_mismatch",
                                        "回显不符")
        exc.reply_text = '{"verdict": "pass"}'
        exc.reply_sha256 = hashlib.sha256(
            exc.reply_text.encode("utf-8")).hexdigest()
        exc.model_resolved = "gpt-6.2-sol"
        with tempfile.TemporaryDirectory() as tmp:
            path = CS.write_failure(tmp, mode="REVIEW", exc=exc,
                                    materials="材料", candidate=None,
                                    model="gpt-6.2-sol")
            with open(path, encoding="utf-8") as fh:
                record = json.load(fh)
        self.assertEqual(record["reply_text"], exc.reply_text)
        self.assertEqual(record["reply_sha256"], exc.reply_sha256)
        self.assertEqual(record["actual_model"], "gpt-6.2-sol")
        self.assertNotIn("verdict", record)

    def test_failure_record_three_tier_attempt_order_and_tier(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CS
            import sol_call as SC
        finally:
            sys.path.pop(0)
        exc = SC.CognitionTimeoutError("cognition_timeout", "全部失败")
        exc.attempts = [
            {"attempt_index": 1, "fallback_tier": 0,
             "model": SC.DEFAULT_MODEL, "ok": False,
             "reasoning_effort": "medium"},
            {"attempt_index": 2, "fallback_tier": 1,
             "model": SC.ASTRA_MODEL, "ok": False,
             "reasoning_effort": "medium"},
            {"attempt_index": 3, "fallback_tier": 2,
             "model": SC.LEGACY_PRIMARY_MODEL, "ok": False,
             "reasoning_effort": "high"},
        ]
        exc.model_resolved = ""
        exc.fallback_tier = 2
        with tempfile.TemporaryDirectory() as tmp:
            path = CS.write_failure(tmp, mode="CONSULT", exc=exc,
                                    materials="材料", candidate=None,
                                    model=SC.DEFAULT_MODEL)
            with open(path, encoding="utf-8") as fh:
                record = json.load(fh)
        self.assertFalse(record["ok"])
        self.assertTrue(record["fallback_used"])
        self.assertEqual(record["fallback_tier"], 2)
        self.assertEqual(record["fallback_model"], SC.LEGACY_PRIMARY_MODEL)
        self.assertEqual(record["attempts_count"], 3)
        self.assertEqual(record["model_attempt_order"],
                         [SC.DEFAULT_MODEL, SC.ASTRA_MODEL,
                          SC.LEGACY_PRIMARY_MODEL])
        self.assertTrue(all(item["ok"] is False for item in record["attempts"]))
        self.assertNotIn("verdict", record)
        self.assertNotIn("ruling_valid", record)


class CriteriaOwnershipLoadingTests(unittest.TestCase):
    def test_load_criteria_preserves_owner_check_and_evidence(self):
        import copilot_sol as CLImod
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "criteria.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"criteria": [
                    {"id": "C1", "text": "普通条件"},
                    {"id": "C2", "text": "评审身份已核销", "owner": "tool",
                     "check": "review_identity"},
                    {"id": "C3", "text": "真实产品效果", "owner": "executor",
                     "status": "not_met", "evidence": "任务边界禁止修改业务项目"},
                ]}, fh, ensure_ascii=False)
            rows = CLImod.load_criteria(path)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id["C1"], {"id": "C1", "text": "普通条件",
                                       "status": ""})
        self.assertEqual(by_id["C2"]["owner"], "tool")
        self.assertEqual(by_id["C2"]["check"], "review_identity")
        self.assertEqual(by_id["C3"]["status"], "not_met")
        self.assertEqual(by_id["C3"]["evidence"], "任务边界禁止修改业务项目")


class PartialBindingUniquenessTests(unittest.TestCase):
    """F2：同一 task_id 的首次 PARTIAL 绑定在登记 scope 内全局唯一。

    `--out` 只是记录目录，不是唯一性权威；换目录、换事件身份、并发调用都不能
    绕过首次绑定，也不能在成功后再次绑定。
    """

    TASK = "sess-f2-binding-uniqueness"

    def setUp(self):
        self._scope = tempfile.TemporaryDirectory()
        self._scope_env = os.environ.get("COPILOT_PARTIAL_SCOPE")
        os.environ["COPILOT_PARTIAL_SCOPE"] = self._scope.name
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        self.CLI = CLImod
        self.SC = SC
        self._original = SC.run_consult

    def tearDown(self):
        self.SC.run_consult = self._original
        if self._scope_env is None:
            os.environ.pop("COPILOT_PARTIAL_SCOPE", None)
        else:
            os.environ["COPILOT_PARTIAL_SCOPE"] = self._scope_env
        self._scope.cleanup()

    def _materials(self, tmp: str) -> str:
        path = os.path.join(tmp, "m.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("任务：修复 F2。根因尚未完全定位。")
        return path

    def _event(self, tmp: str, name: str = "event.json", **overrides) -> str:
        event = {
            "task_id": self.TASK,
            "event_time": "2026-12-13T21:38:08+08:00",
            "trigger_source": "review",
            "finding_id": "REVIEW-1/F2",
            "evidence": "review verdict=partial",
            "status_transition": "in_progress → PARTIAL",
            "consult_attempted": True,
        }
        event.update(overrides)
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(event, fh, ensure_ascii=False)
        return path

    def _record(self) -> dict:
        return {
            "mode": "CONSULT", "requested_model": "gpt-6.3-astra",
            "actual_model": "gpt-6.3-astra", "fallback_used": False,
            "identity_valid": True, "response_valid": True,
            "attempts_count": 1, "latency_ms": 1,
            "request_attempted": True, "response_received": True,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "先修 A", "essence": "本质", "root_cause": "根因",
            "root_cause_evidence": "依据", "approach_problems": "问题",
            "alternatives": ["甲", "乙"], "tradeoffs": ["取舍"],
            "next_steps": ["做 A"], "risks": ["风险"],
        }

    def _fake(self, calls: list | None = None):
        def runner(materials, **kwargs):
            if calls is not None:
                calls.append(1)
            kwargs = dict(kwargs)
            kwargs["transport"] = _consult_transport(self.SC)
            kwargs["api_key"] = "test"
            return self._original(materials, **kwargs)
        return runner

    def _run(self, materials: str, out: str, event: str,
             *extra: str) -> int:
        return self.CLI.main(["consult", "--materials", materials,
                              "--question", "根因为何？",
                              "--partial-event", event, "--out", out,
                              *extra])

    def _records(self, out: str) -> list[tuple[str, dict]]:
        rows = []
        if not os.path.isdir(out):
            return rows
        for name in sorted(os.listdir(out)):
            if name.endswith(".json"):
                path = os.path.join(out, name)
                with open(path, encoding="utf-8") as fh:
                    rows.append((path, json.load(fh)))
        return rows

    def test_cross_out_duplicate_rejected_without_second_call(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            out_a = os.path.join(tmp, "out-a")
            out_b = os.path.join(tmp, "out-b")
            self.assertEqual(self._run(materials, out_a, event), 0)
            # 换 --out 不是新的绑定对象：登记区与输出目录无关。
            self.assertEqual(self._run(materials, out_b, event), 2)
            self.assertEqual(self._run(materials, out_b, event, "--force",
                                      "--reason", "换目录重绑"), 2)
            self.assertEqual(len(calls), 1)
            self.assertEqual(self._records(out_b), [])

    def test_retry_requires_readable_not_sent_journal(self):
        """登记里的 transport_entered=false 不能单独放行重试。"""
        def fail(*args, **kwargs):
            raise self.SC.CognitionError("probe_not_sent", "未进入传输层")

        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            out = os.path.join(tmp, "out")
            self.SC.run_consult = fail
            self.assertEqual(self._run(materials, out, event), 3)
            entry = self.CLI.read_partial_binding(self.TASK)["attempts"][-1]
            self.assertEqual(entry["state"], "failed")
            self.assertFalse(entry["transport_entered"])
            os.unlink(entry["journal_path"])
            calls = []
            self.SC.run_consult = self._fake(calls)
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "journal 丢失后重试"), 9)
            self.assertEqual(calls, [])

    def test_confirmed_not_sent_failure_allows_same_event_retry(self):
        def fail(*args, **kwargs):
            raise self.SC.CognitionError("probe_not_sent", "未进入传输层")

        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            sha = self.CLI.load_partial_event(event)["event_sha256"]
            out = os.path.join(tmp, "out")
            self.SC.run_consult = fail
            self.assertEqual(self._run(materials, out, event), 3)
            # 首次失败后无声重试被拒绝，且不产生第二条记录。
            self.assertEqual(self._run(materials, out, event), 2)
            self.assertEqual(len(self._records(out)), 1)
            self.SC.run_consult = self._fake()
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "按原事件重试"), 0)
            records = self._records(out)
            self.assertEqual(len(records), 2)
            failed = [row for _, row in records
                      if row["partial_event"]["consult_result"] == "failed"]
            ok = [row for _, row in records
                  if row["partial_event"]["consult_result"] == "ok"]
            self.assertEqual(len(failed), 1)
            self.assertEqual(len(ok), 1)
            self.assertEqual(failed[0]["partial_event"]["binding_state"],
                             "failed")
            self.assertFalse(failed[0]["partial_event"]["transport_entered"])
            block = ok[0]["partial_event"]
            self.assertEqual(block["binding_state"], "ok")
            self.assertEqual(block["binding_attempt"], 2)
            self.assertEqual(block["event_sha256"], sha)
            self.assertEqual(block["original_event_sha256"], sha)

    def test_changed_event_identity_cannot_retry_failed_binding(self):
        def fail(*args, **kwargs):
            raise self.SC.CognitionError("probe_not_sent", "未进入传输层")

        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            sha = self.CLI.load_partial_event(event)["event_sha256"]
            out = os.path.join(tmp, "out")
            self.SC.run_consult = fail
            self.assertEqual(self._run(materials, out, event), 3)
            changed = self._event(tmp, "changed.json",
                                  finding_id="REVIEW-1/OTHER",
                                  evidence="另一条证据")
            self.SC.run_consult = self._fake()
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = self._run(materials, out, changed, "--force",
                               "--reason", "换身份重试")
            self.assertEqual(rc, 2)
            self.assertIn("identity_conflict", stderr.getvalue())
            # 原事件仍可按既有身份重试。
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "原身份重试"), 0)
            registry = self.CLI.read_partial_binding(self.TASK)
            self.assertEqual(registry["original_event_sha256"], sha)
            self.assertEqual([row["state"] for row in registry["attempts"]],
                             ["failed", "ok"])
            self.assertEqual(len(self._records(out)), 2)

    def test_event_time_is_part_of_frozen_identity(self):
        """改 event_time 也是改事件身份：不能借 --force 绕过首次绑定。"""
        def fail(*args, **kwargs):
            raise self.SC.CognitionError("probe_not_sent", "未进入传输层")

        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            out = os.path.join(tmp, "out")
            self.SC.run_consult = fail
            self.assertEqual(self._run(materials, out, event), 3)
            moved = self._event(tmp, "moved.json",
                                event_time="2026-12-13T21:38:09+08:00")
            self.SC.run_consult = self._fake()
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = self._run(materials, out, moved, "--force",
                               "--reason", "改时间重试")
            self.assertEqual(rc, 2)
            self.assertIn("identity_conflict", stderr.getvalue())
            # 只有原始事件身份可以重试。
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "原身份重试"), 0)

    def test_concurrent_binding_is_busy_without_calling_model(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            handle = self.CLI.acquire_partial_binding_lock(self.TASK)
            self.assertIsNotNone(handle)
            try:
                rc = self._run(materials, os.path.join(tmp, "out"), event)
            finally:
                self.CLI.release_partial_binding_lock(handle)
            self.assertEqual(rc, 9)
            self.assertEqual(calls, [])
            self.assertEqual(self._records(
                os.path.join(tmp, "out")), [])

    def _reserve(self, tmp: str, event: str, journal_status: str) -> dict:
        """直接构造“进程崩溃后留下的未决登记 + journal”，不需要真实发送。"""
        loaded = self.CLI.load_partial_event(event)
        journal = os.path.join(tmp, "journal.json")
        with open(journal, "w", encoding="utf-8") as fh:
            json.dump({"schema": self.CLI.CALL_JOURNAL_SCHEMA,
                       "status": journal_status}, fh)
        self.CLI.append_binding_attempt(
            self.TASK, loaded, request_key="probe", journal_path=journal)
        return loaded

    def test_interrupted_after_send_is_unresolved_even_with_force(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            self._reserve(tmp, event, self.CLI.JOURNAL_IN_FLIGHT)
            out = os.path.join(tmp, "out")
            self.assertEqual(self._run(materials, out, event), 9)
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "强制接管"), 9)
            self.assertEqual(calls, [])
            self.assertEqual(self._records(out), [])
            registry = self.CLI.read_partial_binding(self.TASK)
            self.assertEqual(registry["attempts"][-1]["state"], "unresolved")

    def test_crash_before_send_is_retryable_only_by_force(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            self._reserve(tmp, event, self.CLI.JOURNAL_PREPARED)
            out = os.path.join(tmp, "out")
            self.assertEqual(self._run(materials, out, event), 2)
            self.assertEqual(calls, [])
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "未发送，按原事件重试"), 0)
            self.assertEqual(len(calls), 1)
            states = [row["state"] for row in
                      self.CLI.read_partial_binding(self.TASK)["attempts"]]
            self.assertEqual(states, ["failed", "ok"])

    def test_completed_journal_recovers_duplicate_without_new_call(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            loaded = self._reserve(tmp, event,
                                   self.CLI.JOURNAL_COMPLETED)
            record = os.path.join(tmp, "record.json")
            record_data = self._original(
                "任务：修复 F2。根因尚未完全定位。",
                question="根因为何？", api_key="test",
                transport=_consult_transport(self.SC))
            record_data["partial_event"] = {
                "event_sha256": loaded["event_sha256"],
                "consult_result": "ok"}
            with open(record, "w", encoding="utf-8") as fh:
                json.dump(record_data, fh)
            journal = os.path.join(tmp, "journal.json")
            with open(journal, "w", encoding="utf-8") as fh:
                json.dump({"schema": self.CLI.CALL_JOURNAL_SCHEMA,
                           "status": self.CLI.JOURNAL_COMPLETED,
                           "record_path": record}, fh)
            self.assertEqual(
                self._run(materials, os.path.join(tmp, "out"), event), 2)
            self.assertEqual(calls, [])

    def test_corrupt_registry_fails_closed(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            path = self.CLI.partial_binding_path(self.TASK)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertEqual(self._run(materials,
                                       os.path.join(tmp, "out"), event), 9)
            self.assertEqual(calls, [])

    def _legacy(self, out: str, block: dict) -> str:
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, "consult-legacy.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"ok": True, "partial_event": block}, fh,
                      ensure_ascii=False)
        return path

    def test_legacy_out_record_prevents_rebind_after_upgrade(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            sha = self.CLI.load_partial_event(event)["event_sha256"]
            out = os.path.join(tmp, "out")
            self._legacy(out, {"task_id": self.TASK, "event_sha256": sha,
                               "consult_result": "ok"})
            self.assertEqual(self._run(materials, out, event), 2)
            self.assertEqual(calls, [])

    def test_legacy_failed_record_without_journal_is_unresolved(self):
        calls = []
        self.SC.run_consult = self._fake(calls)
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            event = self._event(tmp)
            sha = self.CLI.load_partial_event(event)["event_sha256"]
            out = os.path.join(tmp, "out")
            self._legacy(out, {"task_id": self.TASK, "event_sha256": sha,
                               "consult_result": "failed"})
            # 旧记录没有 journal，无法证明未发送：即使 --force 也失败关闭。
            self.assertEqual(self._run(materials, out, event), 9)
            self.assertEqual(self._run(materials, out, event, "--force",
                                      "--reason", "原身份重试"), 9)
            self.assertEqual(calls, [])
            self.assertEqual(len(self._records(out)), 1)
            # 改身份仍按冲突拒绝。
            changed = self._event(tmp, "changed.json",
                                  finding_id="REVIEW-1/OTHER")
            self.assertEqual(self._run(materials, out, changed, "--force",
                                      "--reason", "换身份"), 2)
            self.assertEqual(calls, [])


class PartialTransitionContractTests(unittest.TestCase):
    """F6：状态转换按正式枚举全匹配，只有一次合法转换。"""

    ACCEPTED = ("in_progress → PARTIAL",
                "in_progress -> PARTIAL",
                " in_progress → PARTIAL ",
                "in_progress  ->  PARTIAL")
    REJECTED = (
        "IN_PROGRESS → PARTIAL",
        "in_progress → partial",
        "banana → PARTIAL",
        "PASS → PARTIAL",
        "BLOCKED → PARTIAL",
        "PARTIAL → PARTIAL",
        "in_progress → PARTIAL → PASS",
        "in_progress -> PARTIAL → PASS",
        "in_progress → PARTIAL extra",
        "in_progress → PARTIAL\n",
        "in_progress\t→ PARTIAL",
        "in_progress\u200b → PARTIAL",
        "in_pro\u200bgress → PARTIAL",
        "in_progress →\u200b PARTIAL",
        "in_progress ➔ PARTIAL",
        "in\u2011progress → PARTIAL",
        "in_progress\u00a0→ PARTIAL",
        "in_progress → PARTIAL\u202e",
    )

    def _load(self, transition: str) -> dict:
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "event.json")
            event = {
                "task_id": "sess-f6",
                "event_time": "2026-12-13T21:38:08+08:00",
                "trigger_source": "review",
                "finding_id": "F6",
                "evidence": "evidence",
                "status_transition": transition,
                "consult_attempted": True,
            }
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(event, fh, ensure_ascii=False)
            return CLImod.load_partial_event(path)

    def test_legal_transitions_normalize_to_one_canonical_form(self):
        shas = set()
        for transition in self.ACCEPTED:
            parsed = self._load(transition)
            self.assertEqual(parsed["status_transition"],
                             "in_progress → PARTIAL", transition)
            shas.add(parsed["event_sha256"])
        # `->` 与 `→` 是同一正式转换，不能产生两个事件身份。
        self.assertEqual(len(shas), 1)

    def test_unknown_multi_segment_and_disguised_transitions_rejected(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
        finally:
            sys.path.pop(0)
        for transition in self.REJECTED:
            with self.assertRaises(CLImod.CliUsageError, msg=repr(transition)):
                self._load(transition)

    def test_rejected_transition_exits_2_in_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = os.path.join(tmp, "m.md")
            with open(materials, "w", encoding="utf-8") as fh:
                fh.write("材料")
            for transition in ("PASS → PARTIAL", "in_progress → PARTIAL → PASS",
                               "in_pro\u200bgress → PARTIAL"):
                event = os.path.join(tmp, "event.json")
                with open(event, "w", encoding="utf-8") as fh:
                    json.dump({
                        "task_id": "sess-f6-subprocess",
                        "event_time": "2026-12-13T21:38:08+08:00",
                        "trigger_source": "review",
                        "finding_id": "F6",
                        "evidence": "evidence",
                        "status_transition": transition,
                        "consult_attempted": True,
                    }, fh, ensure_ascii=False)
                proc = run_cli(["consult", "--materials", materials,
                                "--question", "根因为何？",
                                "--partial-event", event,
                                "--out", os.path.join(tmp, "out")])
                self.assertEqual(proc.returncode, 2, (transition,
                                                      proc.stderr))
                self.assertIn(b"status_transition", proc.stderr)
                self.assertNotIn(b"SystemExit", proc.stderr)


class ConsultStageSemanticsTests(unittest.TestCase):
    """F8：consult_attempted 只声明“尝试”，成功/失败由传输事实派生。"""

    TASK = "sess-f8-stage-semantics"

    def setUp(self):
        self._scope = tempfile.TemporaryDirectory()
        self._scope_env = os.environ.get("COPILOT_PARTIAL_SCOPE")
        os.environ["COPILOT_PARTIAL_SCOPE"] = self._scope.name
        self._key_env = os.environ.get("CUSTOM_127_API_KEY")
        self._home_env = os.environ.get("HOME")
        os.environ["CUSTOM_127_API_KEY"] = "test-key"
        self._fallback_env = os.environ.get("COPILOT_SOL_FALLBACK")
        os.environ.pop("COPILOT_SOL_FALLBACK", None)
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        self.CLI = CLImod
        self.SC = SC
        self._original_post = SC._post_once
        self._original_key = SC.resolve_api_key
        # 单元测试绝不触碰真实网络：任何未显式替换的发送都直接失败。
        SC._post_once = self._network_guard

    @staticmethod
    def _network_guard(*args, **kwargs):
        raise AssertionError("单元测试不得发起真实网络调用")

    def tearDown(self):
        self.SC._post_once = self._original_post
        self.SC.resolve_api_key = self._original_key
        for name, value in (("CUSTOM_127_API_KEY", self._key_env),
                            ("HOME", self._home_env),
                            ("COPILOT_SOL_FALLBACK", self._fallback_env),
                            ("COPILOT_PARTIAL_SCOPE", self._scope_env)):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._scope.cleanup()

    def _materials(self, tmp: str) -> str:
        path = os.path.join(tmp, "m.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("任务：修复 F8。根因尚未完全定位。")
        return path

    def _event(self, tmp: str) -> str:
        path = os.path.join(tmp, "event.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({
                "task_id": self.TASK,
                "event_time": "2026-12-13T21:38:08+08:00",
                "trigger_source": "review",
                "finding_id": "REVIEW-1/F8",
                "evidence": "review verdict=partial",
                "status_transition": "in_progress → PARTIAL",
                "consult_attempted": True,
            }, fh, ensure_ascii=False)
        return path

    def _run(self, tmp: str, event: str, *extra: str) -> int:
        return self.CLI.main([
            "consult", "--materials", self._materials(tmp),
            "--question", "根因为何？", "--partial-event", event,
            "--out", os.path.join(tmp, "out"), *extra])

    def _envelope(self, text: str, model: str) -> dict:
        return {
            "id": "resp_probe", "model": model,
            "reasoning": {"effort": "medium", "mode": "standard"},
            "status": "completed",
            "output": [{"type": "message", "status": "completed",
                        "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 1, "output_tokens": 1,
                      "total_tokens": 2},
            "_http_status": 200,
        }

    def _single_record(self, tmp: str) -> tuple[str, dict]:
        out = os.path.join(tmp, "out")
        paths = [os.path.join(out, name) for name in sorted(os.listdir(out))
                 if name.endswith(".json")]
        self.assertEqual(len(paths), 1)
        with open(paths[0], encoding="utf-8") as fh:
            return paths[0], json.load(fh)

    def test_success_records_transport_journal_and_registry_consistency(self):
        text = json.dumps(CONSULT_MIN, ensure_ascii=False)
        self.SC._post_once = lambda url, key, body, timeout: self._envelope(
            text, body.get("model"))
        with tempfile.TemporaryDirectory() as tmp:
            event = self._event(tmp)
            self.assertEqual(self._run(tmp, event), 0)
            path, record = self._single_record(tmp)
            block = record["partial_event"]
            self.assertTrue(block["consult_attempted"])
            self.assertEqual(block["consult_state"], "succeeded")
            self.assertTrue(block["transport_entered"])
            self.assertTrue(block["response_received"])
            self.assertEqual(block["consult_journal_status"], "completed")
            self.assertEqual(record["call_journal"]["status"], "completed")
            with open(record["call_journal"]["path"], encoding="utf-8") as fh:
                journal = json.load(fh)
            self.assertEqual(journal["status"], "completed")
            self.assertEqual(journal["request_key"], record["request_key"])
            registry = self.CLI.read_partial_binding(self.TASK)
            entry = registry["attempts"][-1]
            self.assertEqual(entry["state"], "ok")
            self.assertEqual(entry["record_path"], path)
            self.assertEqual(entry["event_sha256"], block["event_sha256"])
            self.assertTrue(entry["transport_entered"])
            self.assertTrue(entry["response_received"])

    def test_responded_but_identity_invalid_is_not_success(self):
        text = json.dumps(CONSULT_MIN, ensure_ascii=False)
        self.SC._post_once = lambda url, key, body, timeout: self._envelope(
            text, "gpt-other")
        os.environ["COPILOT_SOL_FALLBACK"] = "off"
        with tempfile.TemporaryDirectory() as tmp:
            event = self._event(tmp)
            self.assertEqual(self._run(tmp, event), 9)
            _, record = self._single_record(tmp)
            self.assertFalse(record["ok"])
            block = record["partial_event"]
            # 事件仍声明“尝试过”，但没有成功结果；不能把 responded 当成功。
            self.assertTrue(block["consult_attempted"])
            self.assertEqual(block["consult_result"], "failed")
            self.assertEqual(block["error"],
                             "cognition_model_identity_mismatch")
            self.assertEqual(block["consult_state"], "responded")
            self.assertTrue(block["transport_entered"])
            self.assertTrue(block["response_received"])
            self.assertEqual(block["consult_journal_status"], "invalid")
            self.assertEqual(block["binding_state"], "failed")

    def test_pre_send_credential_failure_is_not_attempted_transport(self):
        # 凭据缺失发生在传输入口之前；用受控异常证明“未发送”，不走真实解析。
        def missing_key(*args, **kwargs):
            raise self.SC.CognitionUsageError(
                "cognition_credentials_missing", "no key")
        self.SC.resolve_api_key = missing_key
        with tempfile.TemporaryDirectory() as tmp:
            event = self._event(tmp)
            self.assertEqual(self._run(tmp, event), 2)
            _, record = self._single_record(tmp)
            block = record["partial_event"]
            self.assertTrue(block["consult_attempted"])
            self.assertEqual(block["consult_state"],
                             "failed_before_send")
            self.assertFalse(block["transport_entered"])
            self.assertFalse(block["response_received"])
            self.assertEqual(block["consult_journal_status"], "not_sent")
            self.assertEqual(block["binding_state"], "failed")

    def test_timeout_after_send_is_unknown_not_sent(self):
        def timeout(url, key, body, request_timeout):
            raise self.SC.CognitionTimeoutError(
                "cognition_timeout", "timeout", error_class="client_timeout")
        self.SC._post_once = timeout
        with tempfile.TemporaryDirectory() as tmp:
            event = self._event(tmp)
            self.assertEqual(self._run(tmp, event), 4)
            _, record = self._single_record(tmp)
            block = record["partial_event"]
            self.assertTrue(block["consult_attempted"])
            # 进入传输层但未收到响应：可能是连接前失败，也可能是已发出后丢结果，
            # 不能断言“已发送”，只能记发送状态不明。
            self.assertEqual(block["consult_state"], "send_unknown")
            self.assertTrue(block["transport_entered"])
            self.assertFalse(block["response_received"])
            self.assertEqual(block["consult_journal_status"],
                             "response_lost")
            self.assertEqual(block["binding_state"], "failed")

    def test_connection_stage_failure_is_unknown_and_not_retryable(self):
        def refused(url, key, body, request_timeout):
            raise self.SC.CognitionUpstreamError(
                "cognition_transport_error", "connection refused",
                error_class=self.SC.NETWORK_ERROR)
        self.SC._post_once = refused
        with tempfile.TemporaryDirectory() as tmp:
            event = self._event(tmp)
            self.assertEqual(self._run(tmp, event), 3)
            _, record = self._single_record(tmp)
            block = record["partial_event"]
            self.assertEqual(block["consult_state"], "send_unknown")
            self.assertTrue(block["transport_entered"])
            self.assertFalse(block["response_received"])
            self.assertEqual(block["consult_journal_status"],
                             "response_lost")
            self.assertEqual(block["binding_state"], "failed")
            # 发送状态不明的失败不得仅凭 --force 重发。
            self.SC._post_once = self._network_guard
            calls = []
            original = self.CLI.SC.run_consult
            self.CLI.SC.run_consult = lambda *a, **k: (calls.append(1) or {})
            try:
                self.assertEqual(self._run(tmp, event, "--force",
                                           "--reason", "强制重试"), 9)
            finally:
                self.CLI.SC.run_consult = original
            self.assertEqual(calls, [])


class ExitCodeConsistencyTests(unittest.TestCase):
    """F9：参数/事件校验失败统一 2，不再落成 Python 的 1。"""

    def test_partial_event_validation_failures_exit_2(self):
        cases = {
            "event_time": ("event_time", "2026-12-13T21:38:08"),
            "transition": ("status_transition", "PASS → PARTIAL"),
            "missing_field": ("finding_id", ""),
            "unknown_field": ("unknown_field", "x"),
            "not_attempted": ("consult_attempted", False),
        }
        for label, (key, value) in cases.items():
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                event = {
                    "task_id": "sess-f9-" + label,
                    "event_time": "2026-12-13T21:38:08+08:00",
                    "trigger_source": "review",
                    "finding_id": "F9",
                    "evidence": "evidence",
                    "status_transition": "in_progress → PARTIAL",
                    "consult_attempted": True,
                }
                if key in event:
                    event[key] = value
                else:
                    event[key] = value
                path = os.path.join(tmp, "event.json")
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(event, fh, ensure_ascii=False)
                out = os.path.join(tmp, "out")
                proc = run_cli(["consult", "--materials", materials,
                                "--question", "根因为何？",
                                "--partial-event", path, "--out", out])
                self.assertEqual(proc.returncode, 2, (label, proc.stderr))
                self.assertIn(b"sol-error:", proc.stderr)
                self.assertFalse(os.path.isdir(out) and os.listdir(out),
                                 label)

    def test_usage_errors_are_typed_not_string_systemexit(self):
        with open(CLI, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIsNone(re.search(r'SystemExit\(\s*[f]?["\']', source))
        with open(os.path.join(SCRIPTS, "copilot_cli_common.py"),
                  encoding="utf-8") as fh:
            source += fh.read()
        self.assertIn("class CliUsageError", source)


class CliErrorContractTests(unittest.TestCase):
    """C2/C3/C4：文件读取与持久化异常遵守退出码契约，不伪造成功。"""

    def _materials(self, tmp: str,
                   text: str = "任务：排查根因。根因待定位。\n") -> str:
        path = os.path.join(tmp, "m.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _env(self, tmp: str) -> dict:
        home = os.path.join(tmp, "home")
        os.makedirs(home, exist_ok=True)
        env = {key: value for key, value in os.environ.items()
               if key != "CUSTOM_127_API_KEY"}
        env["HOME"] = home
        return env

    def _assert_clean_error(self, proc, code: int) -> None:
        self.assertEqual(proc.returncode, code,
                         proc.stderr.decode("utf-8", "replace"))
        self.assertIn(b"sol-error:", proc.stderr)
        self.assertNotIn(b"Traceback", proc.stderr)

    def test_non_utf8_materials_is_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.md")
            with open(path, "wb") as fh:
                fh.write(b"materials \xff\xfe not utf-8")
            out = os.path.join(tmp, "out")
            proc = run_cli(["consult", "--materials", path,
                            "--question", "根因为何？", "--out", out],
                           env=self._env(tmp))
            self._assert_clean_error(proc, 2)
            self.assertFalse(os.path.isdir(out) and os.listdir(out))

    def test_missing_materials_is_filesystem_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "nope.md")
            out = os.path.join(tmp, "out")
            proc = run_cli(["consult", "--materials", missing,
                            "--question", "根因为何？", "--out", out],
                           env=self._env(tmp))
            self._assert_clean_error(proc, 7)

    def test_unreadable_materials_is_filesystem_error(self):
        if os.geteuid() == 0:
            self.skipTest("root 忽略文件权限位")
        with tempfile.TemporaryDirectory() as tmp:
            path = self._materials(tmp)
            os.chmod(path, 0o000)
            try:
                proc = run_cli(["consult", "--materials", path,
                                "--question", "根因为何？",
                                "--out", os.path.join(tmp, "out")],
                               env=self._env(tmp))
            finally:
                os.chmod(path, 0o644)
            self._assert_clean_error(proc, 7)

    def test_readonly_output_dir_is_filesystem_error(self):
        if os.geteuid() == 0:
            self.skipTest("root 忽略目录权限位")
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            os.chmod(out, 0o555)
            try:
                proc = run_cli(["consult", "--materials", materials,
                                "--question", "根因为何？", "--out", out],
                               env=self._env(tmp))
            finally:
                os.chmod(out, 0o755)
            self._assert_clean_error(proc, 7)
            self.assertNotIn(b"record:", proc.stdout)

    def test_journal_write_failure_exits_7_before_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            materials = self._materials(tmp)
            out = os.path.join(tmp, "out")
            os.makedirs(out)
            # journal 目录位置被普通文件占用 → makedirs/open 必然失败。
            with open(os.path.join(out, "journal"), "w",
                      encoding="utf-8") as fh:
                fh.write("not a directory")
            proc = run_cli(["consult", "--materials", materials,
                            "--question", "根因为何？", "--out", out],
                           env=self._env(tmp))
            self._assert_clean_error(proc, 7)
            self.assertNotIn(b"record:", proc.stdout)
            self.assertFalse([name for name in os.listdir(out)
                              if name.endswith(".json")])

    def _load_cli(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        return CLImod, SC

    @staticmethod
    def _consult_record() -> dict:
        return {
            "mode": "CONSULT", "requested_model": "gpt-6.3-astra",
            "actual_model": "gpt-6.3-astra", "fallback_used": False,
            "identity_valid": True, "response_valid": True,
            "attempts_count": 1, "latency_ms": 1,
            "request_attempted": True, "response_received": True,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "先修 A", "essence": "本质", "root_cause": "根因",
            "root_cause_evidence": "依据", "approach_problems": "问题",
            "alternatives": ["甲", "乙"], "tradeoffs": ["取舍"],
            "next_steps": ["做 A"], "risks": ["风险"],
        }

    def test_record_write_failure_exits_7_and_blocks_resend(self):
        CLImod, SC = self._load_cli()
        original_run, original_write = SC.run_consult, CLImod.write_record
        calls: list[int] = []

        def fake_run(materials_text, **kwargs) -> dict:
            calls.append(1)
            hook = kwargs.get("journal_hook")
            hook({"phase": "send", "model": "gpt-6.3-astra",
                  "request_sha256": "s" * 64, "mode": "CONSULT"})
            hook({"phase": "raw", "reply_text": "{}",
                  "reply_sha256": hashlib.sha256(b"{}").hexdigest(),
                  "response_id": "resp_1", "model_resolved": "gpt-6.3-astra",
                  "http_status": 200, "reply_source": "upstream_text"})
            return dict(self._consult_record())

        def boom(*args, **kwargs):
            raise CLImod.CliFsError("测试注入：记录写入失败")

        SC.run_consult = fake_run
        CLImod.write_record = boom
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                argv = ["consult", "--materials", materials,
                        "--question", "根因为何？", "--out", out]
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = CLImod.main(argv)
                self.assertEqual(code, 7)
                self.assertIn("cognition_audit_write_failed",
                              errors.getvalue())
                self.assertNotIn("Traceback", errors.getvalue())
                self.assertFalse([name for name in os.listdir(out)
                                  if name.endswith(".json")])
                journals = [name for name in os.listdir(
                    os.path.join(out, "journal")) if name.endswith(".json")]
                self.assertEqual(len(journals), 1, journals)
                with open(os.path.join(out, "journal", journals[0]),
                          encoding="utf-8") as fh:
                    stored = json.load(fh)
                # 已进入传输但记录没写：不得记成 completed 或 failed_before_send。
                self.assertEqual(stored["status"], "in_flight")
                # 同请求再次执行不会自动重发。
                with contextlib.redirect_stderr(io.StringIO()):
                    retry = CLImod.main(argv)
                self.assertEqual(retry, 9)
                self.assertEqual(len(calls), 1)
        finally:
            SC.run_consult = original_run
            CLImod.write_record = original_write

    def test_failure_record_write_failure_exits_7_and_blocks_resend(self):
        CLImod, SC = self._load_cli()
        original_run = SC.run_consult
        original_write = CLImod.write_failure
        calls: list[int] = []

        def fake_run(materials_text, **kwargs) -> dict:
            calls.append(1)
            hook = kwargs.get("journal_hook")
            hook({"phase": "send", "model": "gpt-6.3-astra",
                  "request_sha256": "s" * 64, "mode": "CONSULT"})
            exc = SC.CognitionTimeoutError("cognition_timeout", "超时")
            exc.request_attempted = True
            raise exc

        def boom(*args, **kwargs):
            raise CLImod.CliFsError("测试注入：失败记录写入失败")

        SC.run_consult = fake_run
        CLImod.write_failure = boom
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                argv = ["consult", "--materials", materials,
                        "--question", "根因为何？", "--out", out]
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = CLImod.main(argv)
                self.assertEqual(code, 7)
                text = errors.getvalue()
                self.assertIn("cognition_audit_write_failed", text)
                self.assertIn("cognition_timeout", text)
                self.assertNotIn("Traceback", text)
                self.assertFalse([name for name in os.listdir(out)
                                  if name.endswith(".json")])
                journals = [name for name in os.listdir(
                    os.path.join(out, "journal")) if name.endswith(".json")]
                with open(os.path.join(out, "journal", journals[0]),
                          encoding="utf-8") as fh:
                    stored = json.load(fh)
                # 进入传输但无原文：保持 response_lost，不伪造 not_sent。
                self.assertEqual(stored["status"], "response_lost")
                with contextlib.redirect_stderr(io.StringIO()):
                    retry = CLImod.main(argv)
                self.assertEqual(retry, 9)
                self.assertEqual(len(calls), 1)
        finally:
            SC.run_consult = original_run
            CLImod.write_failure = original_write


class JournalFailCloseTests(unittest.TestCase):
    """V11.11.6：journal 损坏/不可读失败关闭、并发锁、发送前持久化失败阻止发送。"""

    def _load_cli(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        return CLImod, SC

    def _materials(self, tmp: str,
                   text: str = "任务：排查根因。根因待定位。\n") -> str:
        path = os.path.join(tmp, "m.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _key(self, SC, text: str = "任务：排查根因。根因待定位。\n",
             question: str = "根因为何？") -> str:
        return SC.request_identity(
            mode="CONSULT",
            materials_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            candidate_sha256="", model=SC.resolve_model(""),
            images_sha256=SC.images_digest([]), context="", question=question,
            criteria=None, problem_type="",
            reasoning_effort=SC.effort_for_model(SC.resolve_model("")))

    def _seed(self, CLI, out: str, key: str, payload) -> str:
        path = CLI.journal_path(out, key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(payload if isinstance(payload, str)
                     else json.dumps(payload, ensure_ascii=False))
        return path

    def _run(self, CLI, materials: str, out: str, **extra) -> int:
        argv = ["consult", "--materials", materials, "--question", "根因为何？",
                "--out", out]
        for flag, value in extra.items():
            argv.extend([flag, value])
        return CLI.main(argv)

    def test_corrupt_journal_blocks_resend_without_calling_model(self):
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        calls: list[int] = []
        SC.run_consult = lambda *a, **k: (calls.append(1) or {})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                path = self._seed(CLI, out, key, '{"schema": "copilot-sol-')
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = self._run(CLI, materials, out)
                self.assertEqual(code, 9)
                self.assertEqual(calls, [], "损坏 journal 不等于从未调用")
                text = errors.getvalue()
                self.assertIn("invalid-json", text)
                self.assertIn("未自动重发", text)
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), '{"schema": "copilot-sol-',
                                     "损坏证据不得被覆盖或清理")
        finally:
            SC.run_consult = original_run

    def test_unreadable_journal_blocks_resend(self):
        if os.geteuid() == 0:
            self.skipTest("root 忽略文件权限位")
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        calls: list[int] = []
        SC.run_consult = lambda *a, **k: (calls.append(1) or {})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                path = self._seed(CLI, out, key, {
                    "schema": CLI.CALL_JOURNAL_SCHEMA,
                    "status": CLI.JOURNAL_IN_FLIGHT})
                os.chmod(path, 0o000)
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        code = self._run(CLI, materials, out)
                finally:
                    os.chmod(path, 0o644)
                self.assertEqual(code, 9)
                self.assertEqual(calls, [])
        finally:
            SC.run_consult = original_run

    def test_journal_directory_and_unknown_status_fail_closed(self):
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        calls: list[int] = []
        SC.run_consult = lambda *a, **k: (calls.append(1) or {})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                path = CLI.journal_path(out, key)
                os.makedirs(path)
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(self._run(CLI, materials, out), 9)
                self.assertEqual(calls, [])
                os.rmdir(path)
                self._seed(CLI, out, key, {
                    "schema": CLI.CALL_JOURNAL_SCHEMA, "status": "weird"})
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(self._run(CLI, materials, out), 9)
                self.assertEqual(calls, [])
        finally:
            SC.run_consult = original_run

    def test_completed_without_record_blocks_resend(self):
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        calls: list[int] = []
        SC.run_consult = lambda *a, **k: (calls.append(1) or {})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                self._seed(CLI, out, key, {
                    "schema": CLI.CALL_JOURNAL_SCHEMA,
                    "status": CLI.JOURNAL_COMPLETED, "request_key": key})
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(self._run(CLI, materials, out), 9)
                self.assertEqual(calls, [])
        finally:
            SC.run_consult = original_run

    def test_journal_lock_busy_preserves_completed_state(self):
        """并发同键：拿不到锁的一侧退出 9，不覆盖已完成状态、不发送。"""
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        calls: list[int] = []
        SC.run_consult = lambda *a, **k: (calls.append(1) or {})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                record_path = os.path.join(tmp, "record.json")
                with open(record_path, "w", encoding="utf-8") as fh:
                    fh.write("{}")
                path = self._seed(CLI, out, key, {
                    "schema": CLI.CALL_JOURNAL_SCHEMA,
                    "status": CLI.JOURNAL_COMPLETED,
                    "request_key": key, "record_path": record_path})
                before = open(path, encoding="utf-8").read()
                handle = CLI.acquire_journal_lock(path)
                self.assertIsNotNone(handle)
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        code = self._run(CLI, materials, out)
                finally:
                    CLI.release_journal_lock(handle)
                self.assertEqual(code, 9)
                self.assertEqual(calls, [])
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), before)
                # 锁释放后同请求正常进入复用判定（不重复发送）。
                original_reuse = CLI.find_reusable
                valid_record = original_run(
                    "任务：排查根因。根因待定位。\n", question="根因为何？",
                    api_key="test", transport=_consult_transport(SC))
                # 复用路径与正式消费共用同一核验：伪造/无效记录不能返回 0。
                CLI.find_reusable = lambda *a, **k: {
                    "path": record_path, "record": {"mode": "CONSULT"}}
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(self._run(CLI, materials, out), 9)
                    CLI.find_reusable = lambda *a, **k: {
                        "path": record_path, "record": valid_record}
                    with contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(self._run(CLI, materials, out), 0)
                finally:
                    CLI.find_reusable = original_reuse
                self.assertEqual(calls, [])
        finally:
            SC.run_consult = original_run

    def test_send_hook_persistence_failure_never_enters_transport(self):
        """真实 sol_call 路径：发送阶段钩子落盘失败 ⇒ 传输层调用次数为 0。"""
        CLI, SC = self._load_cli()
        transport_calls: list[int] = []

        def transport(url, key, payload, timeout):
            transport_calls.append(1)
            raise AssertionError("发送前落盘失败时不得进入传输层")

        def hook(event):
            if event.get("phase") == "send":
                raise CLI.CliFsError("测试注入：发送前 journal 落盘失败")

        with self.assertRaises(CLI.CliFsError) as caught:
            SC.run_consult("材料：现场事实。", question="根因为何？",
                           transport=transport, api_key="test-key",
                           base_url="http://127.0.0.1:8317/v1",
                           timeout=5, journal_hook=hook)
        self.assertEqual(transport_calls, [])
        self.assertTrue(getattr(caught.exception, "journal_persist_failed",
                                False))
        self.assertFalse(getattr(caught.exception, "request_attempted", True))

    def test_corrupt_journal_blocks_even_with_force(self):
        """C4：损坏 journal 连 --force 也不放行，且不删除、不覆盖、不归档。"""
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        calls: list[int] = []
        SC.run_consult = lambda *a, **k: (calls.append(1) or {})
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                path = self._seed(CLI, out, self._key(SC),
                                  '{"schema": "copilot-sol-call-journal/v1",')
                before = open(path, encoding="utf-8").read()
                argv = ["consult", "--materials", materials,
                        "--question", "根因为何？", "--out", out,
                        "--force", "--reason", "已人工核实"]
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = CLI.main(argv)
                self.assertEqual(code, 9)
                self.assertIn("call-indeterminate", errors.getvalue())
                self.assertIn("problem: invalid-json", errors.getvalue())
                self.assertEqual(calls, [], "损坏 journal 不得触发任何调用")
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), before, "不得覆盖损坏的 journal")
                leftovers = [name for name in os.listdir(
                    os.path.dirname(path))
                    if name.endswith(".json") and name != os.path.basename(path)]
                self.assertEqual(leftovers, [], "不得自动归档/移动")
        finally:
            SC.run_consult = original_run

    def test_review_broken_journal_blocks_even_with_force(self):
        """C4：REVIEW 入口同样对 broken journal 失败关闭（--force 不放行）。"""
        CLI, SC = self._load_cli()
        original_review = SC.run_review
        calls: list[int] = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = os.path.join(tmp, "repo")
                os.makedirs(root)
                for args in (["init", "-q"],
                             ["config", "user.email", "t@example.com"],
                             ["config", "user.name", "tester"]):
                    subprocess.run(["git", "-C", root] + args, check=True,
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
                with open(os.path.join(root, "a.txt"), "w",
                          encoding="utf-8") as fh:
                    fh.write("v1\n")
                subprocess.run(["git", "-C", root, "add", "a.txt"],
                               check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                subprocess.run(["git", "-C", root, "commit", "-q", "-m",
                                "init"], check=True,
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                sys.path.insert(0, SCRIPTS)
                try:
                    import candidate_identity as CI
                finally:
                    sys.path.pop(0)
                candidate = CI.capture(root)
                cand_path = os.path.join(tmp, "c.json")
                with open(cand_path, "w", encoding="utf-8") as fh:
                    json.dump(candidate, fh)
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write(REVIEW_MATERIALS)
                criteria = os.path.join(tmp, "cr.md")
                with open(criteria, "w", encoding="utf-8") as fh:
                    fh.write("A1: 条件一\n")

                def fake_review(*args, **kwargs):
                    calls.append(1)
                    return _review_record(candidate["candidate_sha256"],
                                          ["A1"])

                SC.run_review = fake_review
                out = os.path.join(tmp, "out")
                argv = ["review", "--materials", materials,
                        "--candidate", cand_path, "--criteria", criteria,
                        "--out", out]
                with contextlib.redirect_stderr(io.StringIO()):
                    first = CLI.main(argv)
                self.assertEqual(first, 0)
                journal_dir = os.path.join(out, "journal")
                journals = [name for name in os.listdir(journal_dir)
                            if name.endswith(".json")]
                self.assertEqual(len(journals), 1, journals)
                path = os.path.join(journal_dir, journals[0])
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("{broken")
                calls.clear()
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    second = CLI.main(argv + ["--force", "--reason",
                                              "已人工核实"])
                self.assertEqual(second, 9)
                self.assertIn("call-indeterminate", errors.getvalue())
                self.assertEqual(calls, [], "损坏 journal 不得触发 REVIEW")
                with open(path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), "{broken")
        finally:
            SC.run_review = original_review

    def test_cli_journal_persist_failure_exits_7_keeps_prepared_and_blocks(self):
        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        original_save = CLI.CallJournal.save
        calls: list[int] = []

        def fake_run(materials_text, **kwargs) -> dict:
            calls.append(1)
            hook = kwargs["journal_hook"]
            try:
                hook({"phase": "send", "model": "gpt-6.3-astra",
                      "request_sha256": "s" * 64, "mode": "CONSULT"})
            except Exception as exc:
                exc.journal_persist_failed = True
                exc.request_attempted = False
                exc.send_observed = "not_attempted"
                raise
            raise AssertionError("发送阶段落盘失败必须中止")

        def flaky_save(self):
            if self.state.get("status") == CLI.JOURNAL_IN_FLIGHT:
                raise CLI.CliFsError("测试注入：发送前 journal 落盘失败")
            original_save(self)

        SC.run_consult = fake_run
        CLI.CallJournal.save = flaky_save
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = self._run(CLI, materials, out)
                self.assertEqual(code, 7)
                self.assertIn("cognition_journal_persist_failed",
                              errors.getvalue())
                self.assertNotIn("Traceback", errors.getvalue())
                with open(CLI.journal_path(out, key),
                          encoding="utf-8") as fh:
                    self.assertEqual(json.load(fh)["status"],
                                     CLI.JOURNAL_PREPARED,
                                     "磁盘状态保持 prepared，不伪装已发送")
                self.assertFalse([name for name in os.listdir(out)
                                  if name.endswith(".json")])
                with contextlib.redirect_stderr(io.StringIO()):
                    retry = self._run(CLI, materials, out)
                self.assertEqual(retry, 9)
                self.assertEqual(len(calls), 1, "不得自动重发")
        finally:
            SC.run_consult = original_run
            CLI.CallJournal.save = original_save

    def test_cli_dir_fsync_failure_after_replace_blocks_and_reports_disk_truth(
            self):
        """C6：真实 save 路径在 os.replace 之后目录 fsync 失败 → 退出 7、
        传输零调用、磁盘状态如实报告（in_flight）、不会自动重发。"""
        import errno

        CLI, SC = self._load_cli()
        original_run = SC.run_consult
        original_fsync_dir = CLI._fsync_dir
        calls: list[int] = []
        strict_calls: list[int] = []

        def flaky_dir(path, *, strict=False):
            if strict:
                strict_calls.append(1)
                if len(strict_calls) == 2:
                    raise OSError(errno.EIO, "测试注入：目录 fsync 失败")
            return original_fsync_dir(path, strict=strict)

        def fake_run(materials_text, **kwargs) -> dict:
            calls.append(1)
            hook = kwargs["journal_hook"]
            try:
                hook({"phase": "send", "model": "gpt-6.3-astra",
                      "request_sha256": "s" * 64, "mode": "CONSULT"})
            except Exception as exc:
                exc.journal_persist_failed = True
                exc.request_attempted = False
                exc.send_observed = "not_attempted"
                raise
            raise AssertionError("目录 fsync 失败必须中止发送")

        SC.run_consult = fake_run
        CLI._fsync_dir = flaky_dir
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = self._materials(tmp)
                out = os.path.join(tmp, "out")
                key = self._key(SC)
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = self._run(CLI, materials, out)
                self.assertEqual(code, 7)
                text = errors.getvalue()
                self.assertIn("cognition_journal_persist_failed", text)
                self.assertNotIn("Traceback", text)
                # os.replace 已发生：磁盘上是真实状态 in_flight（不是 prepared）。
                with open(CLI.journal_path(out, key),
                          encoding="utf-8") as fh:
                    self.assertEqual(json.load(fh)["status"],
                                     CLI.JOURNAL_IN_FLIGHT)
                self.assertIn("in_flight", text,
                              "诊断必须报告磁盘真实状态，不得谎称 prepared")
                self.assertFalse([name for name in os.listdir(
                    os.path.join(out, "journal")) if ".tmp." in name])
                with contextlib.redirect_stderr(io.StringIO()):
                    retry = self._run(CLI, materials, out)
                self.assertEqual(retry, 9, "in_flight 同样阻止自动重发")
                self.assertEqual(len(calls), 1, "不得自动重发")
        finally:
            SC.run_consult = original_run
            CLI._fsync_dir = original_fsync_dir


class RecordPersistenceTests(unittest.TestCase):
    """V11.14.0 O4：排他创建，不覆盖历史记录与失败记录。"""

    def setUp(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CS
            import sol_call as SC
        finally:
            sys.path.pop(0)
        self.CS = CS
        self.SC = SC

    def _record(self, text: str = "原始回复") -> dict:
        return {
            "mode": "CONSULT", "ok": True,
            "requested_model": self.SC.DEFAULT_MODEL,
            "actual_model": self.SC.DEFAULT_MODEL,
            "fallback_used": False, "identity_valid": True,
            "response_valid": True,
            "materials_sha256": "a" * 64,
            "candidate_sha256": "",
            "request_key": "b" * 64,
            "reply_text": text,
            "reply_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "copilot_version": self.CS.__version__,
        }

    def test_explicit_name_refuses_overwrite_and_keeps_both_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = self._record("第一版")
            json_path, md_path = self.CS.write_record(
                tmp, original, name="same")
            with open(json_path, "rb") as fh:
                before_json = fh.read()
            with open(md_path, "rb") as fh:
                before_md = fh.read()
            with self.assertRaises(self.CS.CliFsError):
                self.CS.write_record(tmp, self._record("第二版"), name="same")
            with open(json_path, "rb") as fh:
                self.assertEqual(fh.read(), before_json)
            with open(md_path, "rb") as fh:
                self.assertEqual(fh.read(), before_md)
            stored = json.loads(before_json.decode("utf-8"))
            self.assertEqual(
                stored["reply_sha256"],
                hashlib.sha256(stored["reply_text"].encode("utf-8")).hexdigest())

    def test_auto_named_concurrent_writes_never_overwrite(self):
        import concurrent.futures
        with tempfile.TemporaryDirectory() as tmp:
            def write(index: int) -> str:
                record = self._record(f"回复-{index}")
                path, _ = self.CS.write_record(tmp, record)
                return path
            with mock.patch.object(
                    self.CS, "_stamp", return_value="20261216T000000Z"):
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    paths = list(pool.map(write, range(4)))
            self.assertEqual(len(set(paths)), 4)
            for index, path in enumerate(paths):
                with open(path, encoding="utf-8") as fh:
                    stored = json.load(fh)
                self.assertEqual(stored["reply_text"], f"回复-{index}")
                self.assertEqual(
                    stored["reply_sha256"],
                    hashlib.sha256(stored["reply_text"].encode("utf-8"))
                    .hexdigest())

    def test_failure_records_coexist_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            exc = self.SC.CognitionUpstreamError("upstream_failed", "失败")
            exc.reply_text = "原始错误回复"
            exc.reply_sha256 = hashlib.sha256(
                exc.reply_text.encode("utf-8")).hexdigest()
            with mock.patch.object(
                    self.CS, "_stamp", return_value="20261216T000000Z"):
                p1 = self.CS.write_failure(
                    tmp, mode="CONSULT", exc=exc, materials="材料",
                    candidate=None, model=self.SC.DEFAULT_MODEL,
                    request_key="c" * 64)
                p2 = self.CS.write_failure(
                    tmp, mode="CONSULT", exc=exc, materials="材料二",
                    candidate=None, model=self.SC.DEFAULT_MODEL,
                    request_key="c" * 64)
            self.assertNotEqual(p1, p2)
            self.assertTrue(os.path.isfile(p1))
            self.assertTrue(os.path.isfile(p2))
            with open(p1, encoding="utf-8") as fh:
                stored = json.load(fh)
            self.assertEqual(stored["reply_sha256"],
                             hashlib.sha256(stored["reply_text"].encode("utf-8"))
                             .hexdigest())


class JournalReconcileTests(unittest.TestCase):
    """V11.14.0 O8：journal 中断后的只读对账。"""

    def _write(self, path: str, payload) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            if isinstance(payload, str):
                fh.write(payload)
            else:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
        return path

    def _journal(self, tmp: str, **overrides) -> str:
        state = {
            "schema": "copilot-sol-call-journal/v1",
            "request_key": "d" * 64,
            "mode": "CONSULT",
            "materials_sha256": "e" * 64,
            "candidate_sha256": "f" * 64,
            "requested_model": "gpt-6.3-astra",
            "request_inputs": {},
            "status": "in_flight",
            "attempts": 1,
            "request_sha256": "1" * 64,
            "raw": None,
            "events": [{"at": "2026-12-16T01:02:03+00:00",
                        "phase": "send", "model": "gpt-6.3-astra"}],
            "created_at": "2026-12-16T01:02:00+00:00",
            "updated_at": "2026-12-16T01:02:03+00:00",
        }
        state.update(overrides)
        return self._write(os.path.join(tmp, "journal", "j.json"), state)

    def _reconcile(self, path: str) -> tuple[int, dict, bytes]:
        with open(path, "rb") as fh:
            before = fh.read()
        proc = run_cli(["verify", "--journal", path])
        with open(path, "rb") as fh:
            after = fh.read()
        self.assertEqual(after, before)
        return proc.returncode, json.loads(proc.stdout), before

    def test_in_flight_is_unknown_readonly_and_never_resends(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._journal(tmp)
            code, facts, before = self._reconcile(path)
            self.assertEqual(code, 9)
            self.assertEqual(facts["classification"], "UNKNOWN")
            self.assertEqual(facts["request_key"], "d" * 64)
            self.assertEqual(facts["sent_at"], "2026-12-16T01:02:03+00:00")
            self.assertEqual(facts["request_sha256"], "1" * 64)
            self.assertEqual(facts["candidate_sha256"], "f" * 64)
            self.assertEqual(facts["auto_resend"], 0)
            self.assertEqual(facts["journal_sha256_before"],
                             facts["journal_sha256_after"])
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), before)
            self.assertFalse(os.path.exists(os.path.join(tmp, "out")))

    def test_indeterminate_prepared_and_corrupt_stay_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            for status in ("indeterminate", "prepared", "response_lost"):
                with self.subTest(status=status):
                    path = self._journal(
                        os.path.join(tmp, status), status=status)
                    code, facts, before = self._reconcile(path)
                    self.assertEqual(code, 9)
                    self.assertEqual(facts["classification"], "UNKNOWN")
                    self.assertEqual(facts["auto_resend"], 0)
                    with open(path, "rb") as fh:
                        self.assertEqual(fh.read(), before)
            bad = self._write(os.path.join(tmp, "bad", "journal", "j.json"),
                              "{not-json")
            code, facts, before = self._reconcile(bad)
            self.assertEqual(code, 9)
            self.assertEqual(facts["classification"], "UNKNOWN")
            self.assertTrue(any("journal-unusable" in item
                                for item in facts["problems"]))
            with open(bad, "rb") as fh:
                self.assertEqual(fh.read(), before)

    def test_invalid_and_not_sent_are_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            for status in ("invalid", "not_sent"):
                with self.subTest(status=status):
                    path = self._journal(
                        os.path.join(tmp, status), status=status)
                    code, facts, _ = self._reconcile(path)
                    self.assertEqual(code, 9)
                    self.assertEqual(facts["classification"], "failure")
                    self.assertEqual(facts["auto_resend"], 0)

    def test_completed_with_missing_record_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._journal(
                tmp, status="completed",
                record_path=os.path.join(tmp, "missing.json"))
            code, facts, _ = self._reconcile(path)
            self.assertEqual(code, 9)
            self.assertEqual(facts["classification"], "UNKNOWN")
            self.assertIn("completed-record-not-found", facts["problems"])

    def test_completed_with_valid_record_is_success(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copy
            import copilot_sol as CS
            import sol_call as SC
        finally:
            sys.path.pop(0)
        text = json.dumps(CONSULT_MIN, ensure_ascii=False)

        def transport(url, key, body, timeout):
            return {
                "id": "resp_ok", "model": body.get("model"),
                "reasoning": {"effort": (body.get("reasoning") or {}).get("effort", "medium"), "mode": "standard"},
                "status": "completed",
                "output": [{"type": "message", "status": "completed",
                            "content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": 1, "output_tokens": 1,
                          "total_tokens": 2}, "_http_status": 200,
            }
        record = SC.run_consult("材料", question="为什么？", api_key="test",
                                transport=transport)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "out")
            os.makedirs(out_dir)
            record_path, _ = CS.write_record(out_dir, record)
            path = self._journal(
                tmp, status="completed",
                request_key=record["request_key"],
                materials_sha256=record["materials_sha256"],
                candidate_sha256=record.get("candidate_sha256", ""),
                request_sha256=record.get("request_sha256", ""),
                record_path=record_path)
            code, facts, before = self._reconcile(path)
            self.assertEqual(code, 0, facts)
            self.assertEqual(facts["classification"], "success")
            self.assertTrue(facts["record_verified"])
            self.assertEqual(facts["auto_resend"], 0)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), before)

    def test_verify_rejects_missing_and_conflicting_selectors(self):
        proc = run_cli(["verify"])
        self.assertEqual(proc.returncode, 2)
        with tempfile.TemporaryDirectory() as tmp:
            record = self._write(os.path.join(tmp, "r.json"), {})
            journal = self._journal(tmp)
            proc = run_cli(["verify", "--record", record,
                            "--journal", journal])
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
