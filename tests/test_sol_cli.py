"""CLI 契约：失败不产生裁定、记录核验、无 Dot 依赖、证据命令。"""
from __future__ import annotations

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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
CLI = os.path.join(SCRIPTS, "copilot_sol.py")

# 1x1 PNG：用于图片材料契约测试。
PNG_1X1 = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
           b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
           b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")


# 终审材料的必需小节：缺任一项都应被拒绝发送（与 sol_call.validate_materials 同口径）。
REVIEW_MATERIALS = ("## 1. 评审范围\n候选工作区。\n"
                    "## 2. 关键证据\n测试通过。\n"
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
            "reasoning": {"effort": "high", "mode": "standard"},
            "status": "completed",
            "output": [{"type": "message", "status": "completed",
                        "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            "_http_status": 200,
        }
    return _transport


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
        SC.run_consult = lambda *args, **kwargs: dict(record)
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


class ConsultFallbackTests(unittest.TestCase):
    """兜底 CONSULT 不是主模型结论：必须非零退出并在报告里标明。"""

    def test_fallback_consult_exits_9(self):
        sys.path.insert(0, SCRIPTS)
        try:
            import copilot_sol as CLImod
            import sol_call as SC
        finally:
            sys.path.pop(0)
        record = {
            "mode": "CONSULT", "requested_model": "gpt-6.2-sol",
            "actual_model": "gpt-6.2-astra", "fallback_used": True,
            "attempts_count": 2, "latency_ms": 1,
            "materials_sha256": "m" * 64, "reply_text": "{}",
            "judgment": "兜底判断", "essence": "本质",
            "root_cause": "根因", "next_steps": ["做 A"], "risks": ["风险"],
        }
        original = SC.run_consult
        SC.run_consult = lambda *args, **kwargs: dict(record)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                materials = os.path.join(tmp, "m.md")
                with open(materials, "w", encoding="utf-8") as fh:
                    fh.write("材料")
                out = os.path.join(tmp, "out")
                code = CLImod.main(["consult", "--materials", materials,
                                    "--question", "根因为何？",
                                    "--out", out])
                self.assertEqual(code, 9)
                files = [name for name in os.listdir(out)
                         if name.endswith(".json")]
                with open(os.path.join(out, files[0]), encoding="utf-8") as fh:
                    written = json.load(fh)
                self.assertTrue(written["fallback_used"])
                md = files[0][:-5] + ".md"
                with open(os.path.join(out, md), encoding="utf-8") as fh:
                    self.assertIn("兜底结果", fh.read())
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
                                  "--image", image, "--json"])
            self.assertEqual(plain.returncode, 0, plain.stderr)
            self.assertEqual(with_image.returncode, 0, with_image.stderr)
            base = json.loads(plain.stdout.decode("utf-8"))
            loaded = json.loads(with_image.stdout.decode("utf-8"))
            expected_images_sha = SC.images_digest(SC.load_images([image]))
        self.assertNotEqual(base["request_key"], loaded["request_key"])
        self.assertEqual(loaded["images_sha256"], expected_images_sha)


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
                "reasoning": {"effort": "high", "mode": "standard"},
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
                "reasoning": {"effort": "high", "mode": "standard"},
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
                "reasoning": {"effort": "high", "mode": "standard"},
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
                "reasoning": {"effort": "high", "mode": "standard"},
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
        self.assertEqual(data["default_model"], "gpt-6.3-astra")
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
        expected = {"sol_call.py", "candidate_identity.py", "copilot_sol.py",
                    "copilot_stop_guard.py", "lib_common.py"}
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


if __name__ == "__main__":
    unittest.main()
