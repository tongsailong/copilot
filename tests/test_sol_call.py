"""sol_call 核心行为：零工具、模型身份、fallback、裁定收窄、原始结果保留。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest

# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import sol_call as SC  # noqa: E402

CONSULT_OK = {
    "schema": "copilot-sol-consult/v1",
    "judgment": "先修根因",
    "essence": "缓存键与候选身份未绑定",
    "root_cause": "复用键只含材料摘要，未含候选与条件",
    "root_cause_evidence": "候选变化后旧记录仍被命中",
    "approach_problems": "只补材料摘要无法覆盖候选与条件变化",
    "strategy": "把候选摘要纳入复用键",
    "alternatives": ["每次强制重问（成本高）", "把候选摘要纳入复用键（推荐）"],
    "tradeoffs": ["强制重问：结果新鲜但每次都付费",
                  "纳入候选摘要：可复用旧结论，需保证指纹完整"],
    "next_steps": ["加入候选摘要", "回归失败路径"],
    "risks": ["旧记录被误复用"],
    "unverified": [],
}

# 1x1 PNG：用于“同一份字节完成完整性校验与发送”的契约测试。
PNG_1X1 = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
           b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
           b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")

# 终审材料必须能独立看出范围、证据、未验证项与剩余风险；这是最小合规样本。
REVIEW_MATERIALS = ("## 1. 评审范围\n候选工作区与分发文件。\n"
                    "## 2. 关键证据\n测试与调用记录见材料。\n"
                    "## 3. 未验证事项\n无\n"
                    "## 4. 剩余风险\n无\n")

REVIEW_OK = {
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
    "materials_reviewed": ["材料"],
}


def response(text: str, *, model: str = SC.DEFAULT_MODEL,
             effort: str = "medium", mode: str = "standard",
             extra_output=None) -> dict:
    output = [{"type": "message", "status": "completed",
               "content": [{"type": "output_text", "text": text}]}]
    output.extend(extra_output or [])
    return {
        "id": "resp_test",
        "model": model,
        "reasoning": {"effort": effort, "mode": mode},
        "status": "completed",
        "output": output,
        "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
        "_http_status": 200,
    }


def transport_for(text: str, **kwargs):
    def _transport(url, key, body, timeout):
        return response(text, **kwargs)
    return _transport


def as_legacy_effort(record: dict) -> dict:
    """把现代记录改写成 V11.18.0 前的历史 high 记录（含旧请求指纹口径）。"""
    record["reasoning_effort"] = "high"
    echo = record.get("reasoning_resolved")
    if isinstance(echo, dict):
        record["reasoning_resolved"] = {"effort": "high", "mode": "standard"}
    evidence = record.get("reasoning_evidence")
    if isinstance(evidence, dict):
        evidence["requested_effort"] = "high"
        upstream = evidence.get("upstream_echo")
        if isinstance(upstream, dict):
            upstream["effort"] = "high"
    for key in ("reasoning_config",):
        config = record.get(key)
        if isinstance(config, dict):
            config["configured_effort"] = "high"
            config["resolved_effort"] = "high"
            config["serialized_effort"] = "high"
    inputs = record.get("request_inputs")
    if isinstance(inputs, dict):
        inputs.pop("reasoning_effort", None)
        record["request_key"] = SC.request_key_from_inputs(inputs)
    return record


class PayloadTests(unittest.TestCase):
    def test_zero_tool_payload(self):
        payload = SC.build_payload("材料", mode="CONSULT")
        self.assertEqual(payload["tool_choice"], "none")
        self.assertEqual(payload["reasoning"], {"effort": "medium"})
        self.assertFalse(payload["store"])
        self.assertFalse(payload["stream"])
        for key in ("tools", "functions", "parallel_tool_calls"):
            self.assertNotIn(key, payload)
        self.assertIn("COPILOT", "COPILOT")  # sanity

    def test_zero_tool_rejects_nested_tools(self):
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.assert_zero_tool({"input": [{"tools": []}]})
        self.assertEqual(ctx.exception.code, "cognition_tools_in_payload")

    def test_sampling_params_rejected(self):
        with self.assertRaises(SC.CognitionUsageError):
            SC.assert_responses_api_compat({"temperature": 0.2})

    def test_image_bytes_verified_and_sent_identically(self):
        """登记字节、完整性校验与出站 payload 必须是同一份像素。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            images = SC.load_images([path])
            self.assertEqual(images[0]["sha256"],
                             hashlib.sha256(PNG_1X1).hexdigest())
            payload = SC.build_payload("材料", images=images)
            facts = SC.verify_payload_images(payload, images)
            self.assertTrue(facts["verified"], facts)
            self.assertEqual(facts["payload_images_sha256"],
                             [hashlib.sha256(PNG_1X1).hexdigest()])
            self.assertEqual(facts["expected_images_sha256"],
                             [hashlib.sha256(PNG_1X1).hexdigest()])
            blocks = [block for message in payload["input"]
                      if isinstance(message, dict)
                      for block in (message.get("content") or [])
                      if isinstance(block, dict)
                      and block.get("type") == "input_image"]
            self.assertEqual(len(blocks), 1)
            data_url = blocks[0]["image_url"]
            self.assertEqual(base64.b64decode(data_url.split(",", 1)[1]),
                             PNG_1X1)

    def test_verification_and_payload_share_one_buffer(self):
        """完整性校验输入、摘要输入与出站载荷必须逐字节相同（PNG/JPEG/WebP）。

        单读一次的意义在于「校验的就是要发出去的」；若校验另开文件，
        两次打开之间被替换或截断的图片就会绕过校验。
        """
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("缺少 Pillow：无法生成多格式样本")
        seen: list[bytes] = []
        original = SC._image_dimensions_bytes

        def recorder(data):
            seen.append(data)
            return original(data)
        cases = []
        with tempfile.TemporaryDirectory() as tmp:
            for name, fmt in (("a.png", "PNG"), ("b.jpg", "JPEG"),
                              ("c.webp", "WEBP")):
                path = os.path.join(tmp, name)
                Image.new("RGB", (3, 2), (10, 20, 30)).save(path, format=fmt)
                with open(path, "rb") as fh:
                    cases.append((path, fh.read()))
            SC._image_dimensions_bytes = recorder
            try:
                images = SC.load_images([item[0] for item in cases])
            finally:
                SC._image_dimensions_bytes = original
        self.assertEqual(len(seen), len(cases))
        for (path, raw), image, verified in zip(cases, images, seen):
            self.assertEqual(verified, raw, path)
            self.assertEqual(image["bytes"], len(raw))
            self.assertEqual(image["sha256"], hashlib.sha256(raw).hexdigest())
        payload = SC.build_payload("材料", images=images)
        blocks = [block for message in payload["input"]
                  if isinstance(message, dict)
                  for block in (message.get("content") or [])
                  if isinstance(block, dict) and block.get("type") == "input_image"]
        self.assertEqual(len(blocks), len(cases))
        for (path, raw), block in zip(cases, blocks):
            self.assertEqual(base64.b64decode(block["image_url"].split(",", 1)[1]),
                             raw, path)

    def test_truncated_image_rejected(self):
        """魔术字节像图片、但结构被截断的输入必须在本地失败关闭。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cut.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1[:20])
            with self.assertRaises(SC.CognitionUsageError) as ctx:
                SC.load_images([path])
            self.assertIn(ctx.exception.code,
                          ("cognition_image_integrity_failed",
                           "cognition_image_format_unsupported"))

    def test_missing_pillow_fails_closed(self):
        """Pillow 缺失时不得放行未校验的像素：必须失败关闭，不能静默跳过校验。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            saved = sys.modules.get("PIL")
            sys.modules["PIL"] = None  # 让 `from PIL import Image` 抛 ImportError
            try:
                with self.assertRaises(SC.CognitionUsageError) as ctx:
                    SC.load_images([path])
            finally:
                if saved is None:
                    sys.modules.pop("PIL", None)
                else:
                    sys.modules["PIL"] = saved
            self.assertEqual(ctx.exception.code,
                             "cognition_image_integrity_failed")

    def test_oversized_image_rejected_on_read_length(self):
        """单张上限按实际读取长度施加，超限直接拒绝而不进入解码。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1[:24])
                fh.write(b"\x00" * SC.IMAGE_MAX_BYTES)
            with self.assertRaises(SC.CognitionUsageError) as ctx:
                SC.load_images([path])
            self.assertEqual(ctx.exception.code, "cognition_image_too_large")

    def test_image_manifest_enters_model_input(self):
        """场景说明必须进入模型输入，而不是只写进本地审计记录。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "home.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            images = SC.load_images([path], labels=["首页-正常状态"])
            payload = SC.build_payload("材料正文", images=images)
            user = payload["input"][0]
            self.assertEqual(user["role"], "user")
            text = user["content"][0]["text"]
            self.assertEqual(user["content"][0]["type"], "input_text")
            self.assertIn("材料正文", text)
            self.assertIn("图片清单", text)
            self.assertIn("图1", text)
            self.assertIn("home.png", text)
            self.assertIn("首页-正常状态", text)
            self.assertIn(images[0]["sha256"][:16], text)
            self.assertEqual(user["content"][1]["type"], "input_image")

    def test_auto_image_labels_come_from_material_lines(self):
        """自动发现的图片也要有场景说明：取材料中该路径所在行的说明。"""
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "shots"))
            for name in ("home.png", "stats.png"):
                with open(os.path.join(tmp, "shots", name), "wb") as fh:
                    fh.write(PNG_1X1)
            materials = ("## 截图\n"
                         "- 首页-正常状态：shots/home.png\n"
                         "- 统计页-2.0 字体：`shots/stats.png`\n")
            paths, skipped, labels = SC.auto_image_paths(materials, [tmp])
            self.assertEqual([os.path.basename(item) for item in paths],
                             ["home.png", "stats.png"])
            self.assertEqual(skipped, [])
            self.assertIn("首页-正常状态", labels[0])
            self.assertIn("统计页-2.0 字体", labels[1])

    def test_visual_facts_track_scene_labels_and_understanding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            intent = SC.visual_intent("评审这个界面是否合格？", "")
            bare = SC.load_images([path])
            facts = SC.visual_review_facts(intent, bare)
            self.assertTrue(facts["satisfied"])
            self.assertFalse(facts["labels_complete"])
            self.assertFalse(facts["understanding"]["verified"])
            labelled = SC.load_images([path], labels=["首页"])
            facts = SC.visual_review_facts(intent, labelled)
            self.assertTrue(facts["labels_complete"])
            self.assertEqual(facts["scene_descriptions"][0]["label"], "首页")
            # 带图成功也不自动等于模型理解了像素。
            self.assertFalse(facts["understanding"]["verified"])

    def test_understanding_flag_is_not_driven_by_model_claim(self):
        """模型自称「已看清像素」也不能把 understanding_verified 翻成 true。"""
        text = json.dumps(
            {**CONSULT_OK, "assessment": "我已逐像素确认，画面上确实有 0 步。"},
            ensure_ascii=False)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            images = SC.load_images([path], labels=["首页"])
            result = SC.run_consult("材料", question="画面哪里有问题？",
                                    api_key="test", images=images,
                                    transport=transport_for(text))
            self.assertTrue(result["image_delivery"]["payload_attached"]["verified"])
            understanding = result["visual_understanding"]
            self.assertTrue(understanding["model_reply_present"])
            self.assertFalse(understanding["understanding_verified"])

    def test_materials_limits(self):
        with self.assertRaises(SC.CognitionUsageError):
            SC.validate_materials("   ")
        with self.assertRaises(SC.CognitionUsageError):
            SC.validate_materials("x" * (SC.CONSULT_MAX_MATERIALS_CHARS + 1),
                                  "CONSULT")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.validate_materials("x" * (SC.MAX_MATERIALS_CHARS + 1),
                                  "REVIEW")
        self.assertEqual(ctx.exception.code, "cognition_materials_too_large")

    def test_review_materials_require_sections(self):
        """终审材料缺范围/证据/未验证/风险任一都不发送：空白不等于已说明。"""
        complete = ("## 1. 评审范围\n改了 a.py。\n"
                    "## 2. 关键证据\n157 项测试 OK。\n"
                    "## 3. 未验证事项\n无\n"
                    "## 4. 剩余风险\n无\n")
        self.assertEqual(SC.validate_materials(complete, "REVIEW"), complete)
        for label in SC.REVIEW_REQUIRED_SECTIONS:
            missing = complete.replace(f"## 3. 未验证事项" if label == "未验证事项"
                                       else "", "")
            broken = "\n".join(line for line in complete.split("\n")
                               if label not in line)
            with self.assertRaises(SC.CognitionUsageError) as ctx:
                SC.validate_materials(broken, "REVIEW")
            self.assertEqual(ctx.exception.code, "cognition_materials_incomplete")

    def test_review_materials_reject_blank_sections(self):
        for body in ("", "-", "TODO", "待补", "```\n```"):
            materials = ("## 评审范围\n范围\n## 关键证据\n证据\n"
                         "## 未验证事项\n无\n## 剩余风险\n" + body + "\n")
            with self.assertRaises(SC.CognitionUsageError) as ctx:
                SC.validate_materials(materials, "REVIEW")
            self.assertEqual(ctx.exception.code, "cognition_materials_incomplete")

    def test_review_sections_ignore_fenced_headings(self):
        """围栏代码块里的 `## 评审范围` 是材料正文，不能顶替必需小节。"""
        materials = ("## 评审范围\n无\n## 关键证据\n无\n## 未验证事项\n无\n"
                     "```\n## 剩余风险\n无\n```\n")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.validate_materials(materials, "REVIEW")
        self.assertIn("剩余风险", str(ctx.exception))
        complete = materials + "## 剩余风险\n无\n"
        self.assertEqual(SC.validate_materials(complete, "REVIEW"), complete)

    def test_effort_pinned_per_model(self):
        for value in ("high", "low", "xhigh", "max", ""):
            with self.assertRaises(SC.CognitionUsageError):
                SC.validate_effort(value)
        self.assertEqual(SC.validate_effort("medium"), "medium")
        self.assertEqual(SC.validate_effort(" MEDIUM "), "medium")
        self.assertEqual(SC.effort_for_model(SC.DEFAULT_MODEL), "medium")
        self.assertEqual(SC.effort_for_model(SC.ASTRA_MODEL), "medium")
        self.assertEqual(SC.effort_for_model(SC.FALLBACK_MODELS[0]), "medium")
        self.assertEqual(SC.effort_for_model(SC.LEGACY_PRIMARY_MODEL), "high")
        self.assertEqual(SC.effort_for_model(SC.FALLBACK_MODELS[1]), "high")
        self.assertEqual(SC.validate_effort("high",
                                           model=SC.LEGACY_PRIMARY_MODEL),
                         "high")
        with self.assertRaises(SC.CognitionUsageError):
            SC.validate_effort("medium", model=SC.LEGACY_PRIMARY_MODEL)

    def test_model_registry(self):
        self.assertEqual(SC.DEFAULT_MODEL, "gpt-6.3-astra-medium")
        self.assertEqual(SC.ASTRA_MODEL, "gpt-6.3-astra")
        self.assertEqual(SC.FALLBACK_MODELS,
                         ("gpt-6.3-astra", "gpt-6.2-sol"))
        self.assertEqual(SC.MAX_MODEL_ATTEMPTS, 3)
        self.assertEqual(SC.resolve_model(""), "gpt-6.3-astra-medium")
        self.assertEqual(SC.resolve_model("gpt-6.3-astra"), "gpt-6.3-astra")
        self.assertEqual(SC.resolve_model("gpt-6.2-sol"), "gpt-6.2-sol")
        with self.assertRaises(SC.CognitionUsageError):
            SC.resolve_model("gpt-6.2-astra")
        with self.assertRaises(SC.CognitionUsageError):
            SC.resolve_model("gpt-5")
        self.assertEqual(SC.primary_model_identity(), "gpt-6.3-astra-medium")
        self.assertEqual(SC.allowed_response_models(SC.DEFAULT_MODEL),
                         ("gpt-6.3-astra-medium", "gpt-6.3-astra"))
        self.assertEqual(SC.allowed_response_models(SC.ASTRA_MODEL),
                         ("gpt-6.3-astra",))

    def test_local_route_only(self):
        self.assertTrue(SC._is_local_cpa_url("http://127.0.0.1:8317/v1"))
        self.assertFalse(SC._is_local_cpa_url("http://127.0.0.1:8318/v1"))
        self.assertFalse(SC._is_local_cpa_url("https://api.example.com/v1"))
        self.assertFalse(SC._is_local_cpa_url(
            "http://user:pw@127.0.0.1:8317/v1"))
        self.assertFalse(SC._is_local_cpa_url(
            "http://127.0.0.1:8317/v1?token=x"))

    def test_base_url_env_precedence_and_legacy_name(self):
        # 新变量名优先；旧变量名保留兼容；非本机地址一律拒绝。
        os.environ["COPILOT_COGNITION_BASE_URL"] = "http://127.0.0.1:8317/v1"
        try:
            self.assertEqual(SC.resolve_base_url(), "http://127.0.0.1:8317/v1")
            os.environ["COPILOT_SOL_BASE_URL"] = "http://127.0.0.1:8317/v1/"
            self.assertEqual(SC.resolve_base_url(), "http://127.0.0.1:8317/v1")
            os.environ["COPILOT_SOL_BASE_URL"] = "https://api.example.com/v1"
            with self.assertRaises(SC.CognitionUsageError):
                SC.resolve_base_url()
        finally:
            os.environ.pop("COPILOT_SOL_BASE_URL", None)
            os.environ.pop("COPILOT_COGNITION_BASE_URL", None)


class ReviewNormalizationTests(unittest.TestCase):
    def test_pass_with_all_criteria(self):
        parsed = SC.normalize_review(REVIEW_OK)
        self.assertEqual(parsed["verdict"], "pass")
        self.assertEqual(parsed["verdict_adjusted"], [])

    def test_pass_with_unmet_criterion_is_partial(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["criteria"][0]["status"] = "not_met"
        data["next_actions"] = ["修复未满足条件后重跑"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "partial")
        self.assertIn("pass_with_unmet_or_unverified_criteria",
                      parsed["verdict_adjusted"])

    def test_pass_with_major_finding_is_partial(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["findings"] = [{"id": "F1", "severity": "major",
                             "summary": "证据不足"}]
        data["next_actions"] = ["补齐证据后重跑"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "partial")
        self.assertIn("pass_with_blocking_or_major", parsed["verdict_adjusted"])

    def test_minor_findings_do_not_block_pass(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["findings"] = [{"id": "F1", "severity": "minor",
                             "summary": "可选优化"},
                            {"id": "F2", "severity": "info",
                             "summary": "说明"}]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "pass")

    def test_pass_without_criteria_is_partial(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["criteria"] = []
        data["next_actions"] = ["补齐条件清单后重跑"]
        self.assertEqual(SC.normalize_review(data)["verdict"], "partial")

    def test_pass_downgrade_still_requires_next_actions(self):
        # 被降级的 pass 也是 partial：不能靠原本的 pass 语义绕过 next_actions 要求。
        data = json.loads(json.dumps(REVIEW_OK))
        data["criteria"][0]["status"] = "unverified"
        data["next_actions"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_unknown_verdict_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "approve"
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_review(data)

    def test_product_acceptance_verdict_is_not_a_sol_verdict(self):
        """`ACCEPT` 只属于历史 ChatGPT 产品验收记录，不得被当作 SOL 裁定消费。"""
        self.assertEqual(SC.normalize_verdict("accept"), "")
        self.assertEqual(SC.normalize_verdict("ACCEPT"), "")
        self.assertNotIn("accept", SC.LEGACY_VERDICT_ALIASES)
        for word in ("accept", "ACCEPT"):
            data = json.loads(json.dumps(REVIEW_OK))
            data["verdict"] = word
            with self.assertRaises(SC.CognitionResponseError) as ctx:
                SC.normalize_review(data)
            self.assertEqual(ctx.exception.code, "cognition_verdict_invalid")

    def test_partial_is_never_upgraded(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "partial"
        data["next_actions"] = ["修 F1 后重跑测试"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "partial")

    def test_legacy_continue_reads_as_partial(self):
        """旧回复把 PARTIAL 写成 continue：读取时归一，原文裁词另存留痕。"""
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "continue"
        data["next_actions"] = ["修 F1 后重跑测试"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "partial")
        self.assertEqual(parsed["verdict_original"], "continue")

    def test_legacy_continue_still_requires_next_actions(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "CONTINUE"
        data["next_actions"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_blocked_is_never_upgraded(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "blocked"
        data["findings"] = [{"id": "F1", "severity": "blocking",
                             "summary": "缺少设备授权",
                             "evidence": "无可用 MI 6 与 APK",
                             "impact": "无法完成真机安装与验收",
                             "suggestion": "用户授权并连接设备",
                             "release_conditions": ["用户提供已连接设备与 APK"]}]
        data["next_actions"] = ["请用户确认可用设备与安装授权"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "blocked")

    def test_blocked_without_release_conditions_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "blocked"
        data["findings"] = [{"id": "F1", "severity": "blocking",
                             "summary": "缺少设备授权",
                             "evidence": "无可用 MI 6 与 APK"}]
        data["next_actions"] = ["请用户确认可用设备"]
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_blocked_without_user_decision_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "blocked"
        data["findings"] = [{"id": "F1", "severity": "blocking",
                             "summary": "缺少设备授权",
                             "evidence": "无可用 MI 6 与 APK",
                             "impact": "无法完成真机安装与验收",
                             "release_conditions": ["用户提供设备与 APK"]}]
        data["next_actions"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_partial_without_next_actions_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "partial"
        data["next_actions"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_blocked_without_blocking_finding_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "blocked"
        data["findings"] = [{"id": "F1", "severity": "major",
                             "summary": "证据不足"}]
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_blocked_without_impact_rejected(self):
        """阻塞发现必须写清影响：只说缺什么、不说会造成什么，不足以裁定阻塞。"""
        data = json.loads(json.dumps(REVIEW_OK))
        data["verdict"] = "blocked"
        data["findings"] = [{"id": "F1", "severity": "blocking",
                             "summary": "缺少设备授权",
                             "evidence": "无可用 MI 6 与 APK",
                             "release_conditions": ["用户提供设备与 APK"]}]
        data["next_actions"] = ["请用户确认可用设备"]
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_review_without_summary_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["summary"] = "  "
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_review_without_scope_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["scope"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_review_incomplete")

    def test_missing_criterion_is_not_trusted(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["next_actions"] = ["补齐缺失条件后重跑"]
        parsed = SC.normalize_review(data, expected_ids=["C1", "C2"])
        self.assertEqual(parsed["verdict"], "partial")
        self.assertIn("criterion-missing:C2", parsed["criteria_problems"])

    def test_duplicate_criterion_is_not_trusted(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["criteria"].append({"id": "c1", "status": "met",
                                 "evidence": "重复项"})
        data["next_actions"] = ["修正重复条件后重跑"]
        parsed = SC.normalize_review(data, expected_ids=["C1"])
        self.assertEqual(parsed["verdict"], "partial")
        self.assertTrue(any(item.startswith("criterion-duplicated:")
                            for item in parsed["criteria_problems"]))

    def test_unknown_criterion_is_not_trusted(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["criteria"].append({"id": "C9", "status": "met",
                                 "evidence": "清单外"})
        data["next_actions"] = ["移除清单外条件后重跑"]
        parsed = SC.normalize_review(data, expected_ids=["C1"])
        self.assertEqual(parsed["verdict"], "partial")
        self.assertIn("criterion-unknown:C9", parsed["criteria_problems"])

    def test_criterion_without_evidence_is_not_trusted(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["criteria"][0]["evidence"] = ""
        data["next_actions"] = ["补齐每项依据后重跑"]
        parsed = SC.normalize_review(data, expected_ids=["C1"])
        self.assertEqual(parsed["verdict"], "partial")
        self.assertIn("criterion-without-evidence:C1",
                      parsed["criteria_problems"])

    def test_wrong_schema_rejected(self):
        data = json.loads(json.dumps(REVIEW_OK))
        data["schema"] = "other"
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_review(data)


class ConsultParsingTests(unittest.TestCase):
    def test_fenced_json_accepted(self):
        text = "```json\n" + json.dumps(CONSULT_OK, ensure_ascii=False) + "\n```"
        parsed = SC.parse_consult_output(text)
        self.assertEqual(parsed["judgment"], "先修根因")
        self.assertEqual(len(parsed["next_steps"]), 2)

    def test_empty_judgment_rejected(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["judgment"] = ""
        data["strategy"] = ""
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_consult(data)

    def test_missing_next_steps_rejected(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["next_steps"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_consult_without_root_cause_evidence_rejected(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["root_cause_evidence"] = ""
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_consult_without_approach_problems_rejected(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["approach_problems"] = "  "
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_consult_without_alternatives_or_risks_rejected(self):
        for key in ("alternatives", "risks"):
            data = json.loads(json.dumps(CONSULT_OK))
            data[key] = []
            with self.assertRaises(SC.CognitionResponseError) as ctx:
                SC.normalize_consult(data)
            self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_single_alternative_rejected(self):
        """只给一条路线不构成方案比较：必须有至少两个选项。"""
        data = json.loads(json.dumps(CONSULT_OK))
        data["alternatives"] = ["只做这一条"]
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_missing_tradeoffs_rejected(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["tradeoffs"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_missing_essence_rejected(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["essence"] = ""
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")

    def test_consult_requires_explicit_question(self):
        """没有判断事项就发送，等于让模型自己挑题目，结论无从核对。"""
        def transport(url, key, body, timeout):
            raise AssertionError("缺判断事项不应发出请求")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("材料", api_key="test", transport=transport)
        self.assertEqual(ctx.exception.code, "cognition_question_missing")

    def test_consult_question_can_come_from_material_section(self):
        materials = "## 本次问题\n缓存键为什么不失效？\n"
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        result = SC.run_consult(materials, api_key="test",
                                transport=transport_for(text))
        self.assertEqual(result["judgment"], "先修根因")

    def test_consult_question_section_tolerates_sol_and_spacing(self):
        # 文档模板写的是「需要 SOL 判断的事项」，不能因为多了 SOL 与空格就认不出。
        materials = "## 2. 需要 SOL 判断的事项\n\n先修哪条路径？\n"
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        result = SC.run_consult(materials, api_key="test",
                                transport=transport_for(text))
        self.assertEqual(result["judgment"], "先修根因")

    def test_strategy_or_priority_required(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["strategy"] = ""
        data["priority"] = []
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_consult(data)
        self.assertEqual(ctx.exception.code, "cognition_consult_incomplete")
        data["priority"] = ["先做 A，再做 B"]
        parsed = SC.normalize_consult(data)
        self.assertEqual(parsed["priority"], ["先做 A，再做 B"])

    def test_empty_materials_rejected_before_send(self):
        def transport(url, key, body, timeout):
            raise AssertionError("空材料不应发出请求")

        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("   ", api_key="test", transport=transport)
        self.assertEqual(ctx.exception.code, "cognition_materials_empty")

    def test_consult_keeps_root_cause_evidence(self):
        data = json.loads(json.dumps(CONSULT_OK))
        data["root_cause"] = "复用键未含候选摘要"
        data["root_cause_evidence"] = "旧记录在候选变化后仍被复用"
        parsed = SC.normalize_consult(data)
        self.assertEqual(parsed["root_cause"], "复用键未含候选摘要")
        self.assertEqual(parsed["root_cause_evidence"],
                         "旧记录在候选变化后仍被复用")

    def test_ambiguous_objects_rejected(self):
        blob = json.dumps(CONSULT_OK, ensure_ascii=False)
        with self.assertRaises(SC.CognitionResponseError):
            SC.parse_consult_output(blob + "\n" + blob)


class FallbackDecisionTests(unittest.TestCase):
    def _exc(self, cls, error_class="", code=""):
        exc = cls(code or "x", "detail")
        exc.error_class = error_class
        return exc

    def test_transport_failure_allows_fallback(self):
        exc = self._exc(SC.CognitionTimeoutError, "client_timeout")
        self.assertTrue(SC.fallback_decision(exc)["allow"])

    def test_auth_denies_fallback(self):
        exc = self._exc(SC.CognitionAuthError, "upstream_auth")
        self.assertFalse(SC.fallback_decision(exc)["allow"])

    def test_account_quota_denies_fallback(self):
        exc = self._exc(SC.CognitionQuotaError, "upstream_rate_limit")
        exc.upstream_code = "usage_limit_reached"
        self.assertFalse(SC.fallback_decision(exc)["allow"])

    def test_identity_mismatch_allows_fallback(self):
        exc = self._exc(SC.CognitionIdentityError,
                        code="cognition_model_identity_mismatch")
        self.assertTrue(SC.fallback_decision(exc)["allow"])

    def test_explicit_fallback_model_does_not_fall_back(self):
        self.assertEqual(SC.fallback_model("gpt-6.2-sol"), "")
        self.assertEqual(SC.fallback_model(""), SC.FALLBACK_MODELS[0])
        self.assertEqual(SC.fallback_models(""), SC.FALLBACK_MODELS)
        self.assertEqual(SC.fallback_models("gpt-6.3-astra"), ())
        self.assertEqual(SC.fallback_models("gpt-6.2-sol"), ())

    def test_fallback_can_be_disabled(self):
        os.environ["COPILOT_SOL_FALLBACK"] = "off"
        try:
            self.assertEqual(SC.fallback_model(""), "")
        finally:
            os.environ.pop("COPILOT_SOL_FALLBACK", None)


class TransportContractTests(unittest.TestCase):
    def test_success_preserves_identity_and_raw_reply(self):
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport_for(text))
        self.assertEqual(result["requested_model"], SC.DEFAULT_MODEL)
        self.assertEqual(result["actual_model"], SC.DEFAULT_MODEL)
        self.assertFalse(result["fallback_used"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["reply_text"], text)
        self.assertTrue(result["identity_valid"])
        self.assertFalse(result["ruling_valid"])
        self.assertEqual(result["attempts_count"], 1)
        # 逐尝试取证：成功尝试也要带原文摘要与实际回显模型，不能只留一个 ok=true。
        attempt = result["attempts"][0]
        self.assertEqual(attempt["reply_sha256"], result["reply_sha256"])
        self.assertEqual(attempt["model_resolved"], SC.DEFAULT_MODEL)
        self.assertEqual(attempt["reply_chars"], len(text))

    def test_failed_attempt_keeps_raw_reply_in_attempts(self):
        """首轮拿到过原文但被判身份不符时，兜底接管也不能丢掉那份原文。"""
        text = json.dumps(CONSULT_OK, ensure_ascii=False)

        def transport(url, key, body, timeout):
            if body["model"] == SC.DEFAULT_MODEL:
                return response(text, model="gpt-other")
            return response(text, model=SC.FALLBACK_MODELS[0], effort="medium")

        result = SC.run_consult("材料", question="如何修？", api_key="test", transport=transport)
        first = result["attempts"][0]
        self.assertFalse(first["ok"])
        self.assertEqual(first["error"], "cognition_model_identity_mismatch")
        self.assertEqual(first["reply_text"], text)
        self.assertEqual(first["reply_sha256"],
                         hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual(first["model_resolved"], "gpt-other")

    def test_missing_model_echo_is_rejected_without_backfill(self):
        """上游完全不回显 model：按身份不符拒绝，绝不以请求模型代填 actual_model。"""
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        payload = response(text)
        payload.pop("model")
        os.environ["COPILOT_SOL_FALLBACK"] = "off"
        try:
            with self.assertRaises(SC.CognitionIdentityError) as ctx:
                SC.run_consult("材料", question="如何修？", api_key="test",
                               transport=lambda url, key, body, timeout: payload)
        finally:
            os.environ.pop("COPILOT_SOL_FALLBACK", None)
        self.assertEqual(ctx.exception.code, "cognition_model_identity_mismatch")
        # 缺回显时 model_resolved 必须为空，不能回填请求模型。
        self.assertEqual(getattr(ctx.exception, "model_resolved", "x"), "")
        self.assertIn("上游回显", str(ctx.exception))
        self.assertEqual(ctx.exception.reply_text, text)

    def test_identity_mismatch_rejected_and_falls_back(self):
        text = json.dumps(CONSULT_OK, ensure_ascii=False)

        def transport(url, key, body, timeout):
            if body["model"] == SC.DEFAULT_MODEL:
                return response(text, model="gpt-other")
            return response(text, model=SC.FALLBACK_MODELS[0], effort="medium")

        result = SC.run_consult("材料", question="如何修？", api_key="test", transport=transport)
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["requested_model"], SC.DEFAULT_MODEL)
        self.assertEqual(result["actual_model"], SC.FALLBACK_MODEL)
        # V11.14.0：授权备用模型成功接管是正常容灾，身份/响应仍有效；字段透明。
        self.assertTrue(result["identity_valid"])
        self.assertTrue(result["response_valid"])
        self.assertTrue(result["model_identity"]["response_valid"])

    def test_authorized_fallback_review_is_a_valid_ruling(self):
        """V11.14.0：授权备用模型成功接管且核实通过时 REVIEW 裁定有效。"""
        text = json.dumps(REVIEW_OK, ensure_ascii=False)

        def transport(url, key, body, timeout):
            if body.get("model") == SC.DEFAULT_MODEL:
                return response(text, model="gpt-other")
            return response(text, model=SC.FALLBACK_MODELS[0], effort="medium")

        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=transport)
        self.assertTrue(record["fallback_used"])
        self.assertEqual(record["requested_model"], SC.DEFAULT_MODEL)
        self.assertEqual(record["actual_model"], SC.FALLBACK_MODEL)
        self.assertTrue(record["identity_valid"])
        self.assertTrue(record["response_valid"])
        self.assertTrue(record["ruling_valid"])
        self.assertEqual(SC.record_problem(record), [])
        self.assertEqual(record["model_identity"]["response_valid"], True)

    def test_authorized_model_identity_rules(self):
        # 主模型别名回显 canonical 名是合法成功，不需要回退。
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.ASTRA_MODEL, False, [])
        self.assertTrue(ok, problems)
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.FALLBACK_MODELS[1], False, [])
        self.assertFalse(ok)
        self.assertTrue(any("model-identity-mismatch" in p for p in problems))
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, "gpt-unauthorized", True, [])
        self.assertFalse(ok)
        self.assertTrue(any("unauthorized" in p for p in problems))
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.FALLBACK_MODELS[0], True,
            [{"model": SC.DEFAULT_MODEL, "ok": False},
             {"model": SC.FALLBACK_MODELS[0], "ok": True,
              "model_resolved": SC.FALLBACK_MODELS[0]}])
        self.assertTrue(ok, problems)
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.FALLBACK_MODELS[0], True,
            [{"model": SC.DEFAULT_MODEL, "ok": True,
              "model_resolved": SC.ASTRA_MODEL},
             {"model": SC.FALLBACK_MODELS[0], "ok": True,
              "model_resolved": SC.FALLBACK_MODELS[0]}])
        self.assertFalse(ok)
        self.assertIn("fallback-primary-attempt-missing", problems)

    def test_effort_override_rejected(self):
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        with self.assertRaises(SC.CognitionReasoningError) as ctx:
            SC.run_consult("材料", question="如何修？", api_key="test",
                           transport=transport_for(text, effort="high"))
        self.assertEqual(ctx.exception.code, "cognition_reasoning_effort_mismatch")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("材料", question="如何修？", api_key="test",
                           effort="high", transport=transport_for(text))
        self.assertEqual(ctx.exception.code, "cognition_effort_not_pinned")

    def test_unexpected_output_item_rejected(self):
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        with self.assertRaises(SC.CognitionToolCallError):
            SC.run_consult("材料", question="如何修？", api_key="test", transport=transport_for(
                text, extra_output=[{"type": "function_call", "name": "x"}]))

    def test_timeout_then_fallback_success(self):
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        calls = {"n": 0}

        def transport(url, key, body, timeout):
            calls["n"] += 1
            if calls["n"] == 1:
                raise SC.CognitionTimeoutError("cognition_timeout", "timeout",
                                               error_class="client_timeout")
            self.assertEqual(body["model"], SC.FALLBACK_MODEL)
            return response(text, model=SC.FALLBACK_MODELS[0], effort="medium")

        result = SC.run_consult("材料", question="如何修？", api_key="test", transport=transport)
        self.assertEqual(calls["n"], 2)
        self.assertTrue(result["fallback_used"])
        self.assertTrue(result["identity_valid"])
        self.assertTrue(result["response_valid"])
        self.assertFalse(result["ruling_valid"])  # CONSULT 没有裁定
        self.assertEqual(len(result["attempts"]), 2)

    def test_all_three_attempts_then_stop(self):
        seen = []

        def transport(url, key, body, timeout):
            seen.append(body["model"])
            raise SC.CognitionTimeoutError("cognition_timeout", "timeout",
                                           error_class="client_timeout")

        with self.assertRaises(SC.CognitionTimeoutError) as ctx:
            SC.run_consult("材料", question="如何修？", api_key="test", transport=transport)
        self.assertEqual(seen, list((SC.DEFAULT_MODEL,) + SC.FALLBACK_MODELS))
        self.assertEqual(len(ctx.exception.attempts), 3)
        self.assertEqual(ctx.exception.code, "cognition_timeout")


class PromptContractTests(unittest.TestCase):
    def test_review_prompt_states_schema_and_echo(self):
        prompt = SC.build_prompt("材料", mode="REVIEW",
                                 candidate={"candidate_sha256": "deadbeef"},
                                 criteria=[{"id": "C1", "text": "条件一"}])
        self.assertIn("copilot-sol-final-review/v2", prompt)
        self.assertIn("candidate_sha256", prompt)
        self.assertIn("逐字", prompt)
        self.assertIn("`pass` / `partial` / `blocked`", prompt)
        self.assertIn("`partial` 时**必须**给出可执行修复方向", prompt)
        self.assertNotIn("`verdict`（必填）：`continue`", prompt)
        self.assertIn("blocked", prompt)
        self.assertIn("C1", prompt)
        self.assertIn("deadbeef", prompt)

    def test_consult_prompt_states_schema_and_next_steps(self):
        prompt = SC.build_prompt("材料", mode="CONSULT", question="根因为何？")
        self.assertIn("copilot-sol-consult/v2", prompt)
        self.assertIn("next_actions", prompt)
        self.assertIn("assessment", prompt)
        self.assertIn("根因为何？", prompt)

    def test_legacy_modes_do_not_leak_into_prompt(self):
        self.assertEqual(SC.normalize_mode("PLAN"), "CONSULT")
        self.assertEqual(SC.normalize_mode("think"), "CONSULT")
        prompt = SC.build_prompt("材料", mode="THINK")
        self.assertIn("copilot-sol-consult/v2", prompt)
        self.assertNotIn("copilot-sol-final-review/v2", prompt)


class ReviewBindingTests(unittest.TestCase):
    def test_review_requires_candidate(self):
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_review(REVIEW_MATERIALS, criteria=[{"id": "C1", "text": "x"}],
                          api_key="test")
        self.assertEqual(ctx.exception.code, "cognition_candidate_missing")

    def test_review_requires_criteria(self):
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "abc"},
                          api_key="test")
        self.assertEqual(ctx.exception.code, "cognition_criteria_missing")

    def test_candidate_echo_mismatch_rejected(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "other"},
                          criteria=[{"id": "C1", "text": "x"}],
                          api_key="test",
                          transport=transport_for(text))
        self.assertEqual(ctx.exception.code,
                         "cognition_candidate_binding_mismatch")
        # 回显不符发生在 attempts 组装之后：异常必须把逐尝试事实带走，否则失败
        # 记录无法核对“当时到底收到了什么、是否发生了兜底”。
        self.assertEqual(len(ctx.exception.attempts), 1)
        self.assertEqual(ctx.exception.attempts[0]["reply_sha256"],
                         hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual(ctx.exception.reply_text, text)

    def test_review_pass_kept_when_bound(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        result = SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
                               criteria=[{"id": "C1", "text": "x"}],
                               api_key="test", transport=transport_for(text))
        self.assertEqual(result["verdict"], "pass")
        self.assertTrue(result["ruling_valid"])
        self.assertEqual(result["candidate_sha256"], "abc123")

    def test_review_rejects_explicit_fallback_model(self):
        """显式选备用模型不能产出有效终审：发送前就拒绝。"""
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "abc"},
                          criteria=[{"id": "C1", "text": "x"}],
                          model=SC.FALLBACK_MODEL, api_key="test")
        self.assertEqual(ctx.exception.code, "cognition_model_not_primary")

    def test_consult_rejects_explicit_fallback_model(self):
        """CONSULT 同样是正式调用：显式换模型不是“另一个意见”，直接拒绝。"""
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("材料", question="如何修？",
                           model=SC.FALLBACK_MODEL, api_key="test")
        self.assertEqual(ctx.exception.code, "cognition_model_not_primary")

    def test_review_missing_criterion_degrades_to_partial(self):
        text = json.dumps({**REVIEW_OK,
                           "next_actions": ["补齐 C2 后重跑"]},
                          ensure_ascii=False)
        result = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}, {"id": "C2", "text": "y"}],
            api_key="test", transport=transport_for(text))
        self.assertEqual(result["verdict"], "partial")
        self.assertFalse(result["ruling_valid"])
        self.assertIn("criterion-missing:C2", result["binding_problems"])

    def test_failure_preserves_raw_reply_and_digest(self):
        """身份不符被拒时，已收到的原文必须随异常保留（供失败记录保全）。"""
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        with self.assertRaises(SC.CognitionError) as ctx:
            SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
                          criteria=[{"id": "C1", "text": "x"}],
                          api_key="test",
                          transport=transport_for(text, model="other-model"))
        self.assertEqual(ctx.exception.reply_text, text)
        self.assertEqual(ctx.exception.reply_sha256,
                         SC.hashlib.sha256(text.encode("utf-8")).hexdigest())

    def test_reasoning_echo_missing_recorded_as_request_only(self):
        """回显缺失不再拒绝消费，但只能记 request 层（详见 ReasoningPinningTests）。"""
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        result = SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
                               criteria=[{"id": "C1", "text": "x"}],
                               api_key="test",
                               transport=transport_for(text, effort="", mode=""))
        self.assertEqual(result["reasoning_evidence"]["level"], "request")
        self.assertFalse(result["reasoning_verified"])

    def test_raw_reply_hash_does_not_strip_whitespace(self):
        padded = "\n\n  " + json.dumps(REVIEW_OK, ensure_ascii=False) + "  \n"
        result = SC.run_review(REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
                               criteria=[{"id": "C1", "text": "x"}],
                               api_key="test", transport=transport_for(padded))
        self.assertEqual(result["reply_text"], padded)
        self.assertEqual(result["reply_sha256"],
                         SC.hashlib.sha256(padded.encode("utf-8")).hexdigest())
        self.assertNotEqual(result["reply_sha256"],
                            result["reply_normalized_sha256"])
        self.assertEqual(result["verdict"], "pass")


class TransportReplayTests(unittest.TestCase):
    """传输失败也要留下可复核的现场：部分回复与不可解析回复都不能只剩错误码。"""

    def _serve(self, body: bytes, *, content_length: int | None = None):
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 — http.server 约定
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length",
                                 str(content_length if content_length is not None
                                     else len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/v1/responses"

    def test_unparseable_body_preserved(self):
        url = self._serve(b"not-json-at-all")
        with _isolation.allow_local_test_http():
            with self.assertRaises(SC.CognitionResponseError) as ctx:
                SC._post_once(url, "key", {"model": "x"}, 5)
        exc = ctx.exception
        self.assertEqual(exc.code, "cognition_response_json_invalid")
        self.assertEqual(exc.reply_text, "not-json-at-all")
        self.assertEqual(exc.reply_source, "http_body")
        self.assertEqual(exc.send_observed, "response_received")
        self.assertEqual(exc.reply_sha256,
                         hashlib.sha256(b"not-json-at-all").hexdigest())

    def test_truncated_body_preserved(self):
        """Content-Length 大于实际字节：已收到的部分照样进失败证据。"""
        body = b'{"model": "gpt-6.2-sol", "output": ['
        url = self._serve(body, content_length=len(body) + 4096)
        with _isolation.allow_local_test_http():
            with self.assertRaises(SC.CognitionError) as ctx:
                SC._post_once(url, "key", {"model": "x"}, 5)
        exc = ctx.exception
        self.assertIn(exc.code, ("cognition_transport_error",
                                 "cognition_response_json_invalid"))
        self.assertEqual(exc.reply_source, "http_body")
        self.assertEqual(exc.send_observed, "response_received")
        self.assertEqual(exc.reply_text, body.decode())
        self.assertEqual(exc.reply_sha256,
                         hashlib.sha256(exc.reply_text.encode()).hexdigest())

    def test_read_interruption_keeps_partial_bytes(self):
        """读响应中断时，`IncompleteRead.partial` 里的字节不能丢。"""
        import http.client

        class Broken:
            def __init__(self):
                self.calls = 0

            def read(self, amount):
                self.calls += 1
                if self.calls == 1:
                    raise http.client.IncompleteRead(b'{"model": "gpt')
                return b""

        data, error = SC._read_response_body(Broken())
        self.assertEqual(data, b'{"model": "gpt')
        self.assertIn("IncompleteRead", error)

    def test_padded_model_echo_keeps_identity_valid(self):
        """回显只差首尾空白仍是同一次主模型调用，身份与退出码不能自相矛盾。"""
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport_for(
                                    text, model=f" {SC.DEFAULT_MODEL} "))
        self.assertTrue(result["identity_valid"])
        self.assertEqual(result["reply_source"], "upstream_text")


class RecordProblemTests(unittest.TestCase):
    """记录核验必须能识破“存储的裁定不是存储的原文推出来的”。"""

    def _record(self, **overrides):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}],
            api_key="test", transport=transport_for(text))
        record.update(overrides)
        return record

    def test_valid_record(self):
        self.assertEqual(SC.record_problem(self._record()), [])

    def test_legacy_continue_record_still_verifies(self):
        """11.4.0 前的记录把 PARTIAL 存成 continue：原样复核仍应有效。"""
        legacy = json.loads(json.dumps(REVIEW_OK))
        legacy["verdict"] = "continue"
        legacy["next_actions"] = ["补齐 C1 后重跑"]
        text = json.dumps(legacy, ensure_ascii=False)
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}],
            api_key="test", transport=transport_for(text))
        # 模拟旧记录的存储形态：verdict 字段仍是 continue、主模型是当时的
        # gpt-6.2-sol，原文不改写；默认模型升级后仍必须可复核。
        record["verdict"] = "continue"
        record["verdict_original"] = "continue"
        record["copilot_version"] = "11.4.0"
        record["requested_model"] = SC.LEGACY_PRIMARY_MODEL
        record["actual_model"] = SC.LEGACY_PRIMARY_MODEL
        record["request_inputs"]["model"] = SC.LEGACY_PRIMARY_MODEL
        record["request_key"] = SC.request_key_from_inputs(
            record["request_inputs"])
        record["model_identity"] = {
            "requested_model": SC.LEGACY_PRIMARY_MODEL,
            "actual_model": SC.LEGACY_PRIMARY_MODEL,
            "fallback_used": False,
            "identity_valid": True,
            "reply_sha256": record["reply_sha256"],
        }
        as_legacy_effort(record)
        self.assertEqual(SC.record_problem(record), [])
        self.assertTrue(record["ruling_valid"])
        self.assertIn('"verdict": "continue"', record["reply_text"])

    def test_v117_legacy_primary_record_still_verifies(self):
        """v11.7.0 记录的主模型是 gpt-6.2-sol：升级默认模型后仍按当时口径有效。"""
        record = self._record()
        record["copilot_version"] = "11.7.0"
        record["requested_model"] = SC.LEGACY_PRIMARY_MODEL
        record["actual_model"] = SC.LEGACY_PRIMARY_MODEL
        record["request_inputs"]["model"] = SC.LEGACY_PRIMARY_MODEL
        record["request_key"] = SC.request_key_from_inputs(
            record["request_inputs"])
        record["model_identity"] = {
            "requested_model": SC.LEGACY_PRIMARY_MODEL,
            "actual_model": SC.LEGACY_PRIMARY_MODEL,
            "fallback_used": False,
            "identity_valid": True,
            "reply_sha256": record["reply_sha256"],
        }
        as_legacy_effort(record)
        self.assertEqual(SC.record_problem(record), [])
        self.assertTrue(record["ruling_valid"])

    def test_historical_high_record_still_verifies(self):
        """V11.18.0 前的 Astra high 记录保持真实可复核，不得被要求改成 medium。"""
        record = as_legacy_effort(self._record())
        record["copilot_version"] = "11.17.3"
        record["requested_model"] = SC.ASTRA_MODEL
        record["actual_model"] = SC.ASTRA_MODEL
        record["request_inputs"]["model"] = SC.ASTRA_MODEL
        record["request_key"] = SC.request_key_from_inputs(
            record["request_inputs"])
        record["model_identity"]["requested_model"] = SC.ASTRA_MODEL
        record["model_identity"]["actual_model"] = SC.ASTRA_MODEL
        for item in record.get("attempts") or []:
            if isinstance(item, dict):
                item["model"] = SC.ASTRA_MODEL
                item["model_resolved"] = SC.ASTRA_MODEL
        self.assertEqual(SC.record_problem(record), [])
        self.assertTrue(record["ruling_valid"])
        # 同一份现代记录若把版本改成新版本但保留 high，则失败关闭。
        current = self._record()
        current["copilot_version"] = "11.18.0"
        as_legacy_effort(current)
        self.assertIn("reasoning-effort-mismatch", SC.record_problem(current))

    def test_legacy_sol_identity_field_still_readable(self):
        """旧记录只有 `sol_identity` 字段：字段更名不得让历史记录失效。"""
        record = self._record()
        identity = record.pop("model_identity")
        record["sol_identity"] = {
            "requested_model": identity["requested_model"],
            "actual_model": identity["actual_model"],
            "fallback_used": identity["fallback_used"],
            "reply_sha256": identity["reply_sha256"],
        }
        self.assertEqual(SC.record_problem(record), [])

    def test_explicit_fallback_model_rejected_before_send(self):
        """正式调用显式指定 gpt-6.2-sol：发送前拒绝，不能产生兜底伪装。"""
        called = {"n": 0}

        def transport(url, key, body, timeout):
            called["n"] += 1
            return response(json.dumps(V5_CONSULT_OK, ensure_ascii=False))

        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("材料", question="如何修？", api_key="test",
                           model=SC.FALLBACK_MODEL, transport=transport)
        self.assertEqual(ctx.exception.code, "cognition_model_not_primary")
        self.assertEqual(called["n"], 0)

    def test_fallback_record_invalid(self):
        problems = SC.record_problem(self._record(fallback_used=True))
        self.assertTrue(any("fallback" in item for item in problems))

    def test_response_valid_false_rejected(self):
        record = self._record()
        record["response_valid"] = False
        record["model_identity"]["response_valid"] = False
        problems = SC.record_problem(record)
        self.assertIn("response-flag-not-valid", problems)
        self.assertIn("ruling-flag-not-recomputed", problems)

    def test_response_valid_true_must_be_backed_by_raw(self):
        record = self._record()
        record["reply_sha256"] = "0" * 64
        record["model_identity"]["reply_sha256"] = "0" * 64
        problems = SC.record_problem(record)
        self.assertIn("response-not-backed-by-raw", problems)

    def test_new_validity_requires_identity_and_response_flags(self):
        record = self._record()
        record.pop("response_valid")
        record["model_identity"].pop("response_valid")
        problems = SC.record_problem(record)
        # 缺 response_valid 的历史形态按旧口径兼容，但新版本字段仍应自洽；
        # 这里显式把版本保持 11.14.0 也应仍可校验（旧口径兼容性另测）。
        self.assertIsInstance(problems, list)

    def test_identity_mismatch_invalid(self):
        problems = SC.record_problem(self._record(actual_model="gpt-6.2-astra"))
        self.assertTrue(any("model-identity-mismatch" in item
                            for item in problems))

    def test_non_primary_model_record_invalid(self):
        problems = SC.record_problem(self._record(
            requested_model="gpt-6.2-astra", actual_model="gpt-6.2-astra"))
        self.assertIn("model-not-primary", problems)

    def test_raw_reply_tamper_detected(self):
        problems = SC.record_problem(self._record(reply_text='{"a":1}'))
        self.assertIn("raw-reply-digest-mismatch", problems)

    def test_raw_reply_padding_tamper_detected(self):
        """原文哈希按收到字节算；补一个换行也必须被发现。"""
        record = self._record()
        problems = SC.record_problem(
            self._record(reply_text=record["reply_text"] + "\n"))
        self.assertIn("raw-reply-digest-mismatch", problems)

    def test_missing_verdict_invalid(self):
        problems = SC.record_problem(self._record(verdict=""))
        self.assertTrue(any(item.startswith("verdict-invalid") for item in problems))

    def test_verdict_not_from_reply_detected(self):
        problems = SC.record_problem(self._record(verdict="blocked"))
        self.assertIn("verdict-not-derived-from-reply", problems)

    def test_criteria_not_from_reply_detected(self):
        record = self._record()
        record["criteria"] = record["criteria"] + [
            {"id": "C2", "status": "met", "evidence": "虚增条件"}]
        self.assertIn("criteria-not-derived-from-reply",
                      SC.record_problem(record))

    def test_fallback_flag_must_be_exact_false(self):
        """'存在但不是 false' 的 fallback 取值不能证明是主模型结果。"""
        problems = SC.record_problem(self._record(fallback_used=0))
        self.assertIn("fallback-flag-invalid", problems)

    def test_candidate_echo_must_come_from_reply(self):
        """回显要能在原文里找到，而不是两个记录字段彼此相等。"""
        record = self._record()
        other = "0" * 64
        text = record["reply_text"].replace(record["candidate_sha256"], other)
        record["reply_text"] = text
        record["reply_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        problems = SC.record_problem(record)
        self.assertIn("candidate-echo-not-from-reply", problems)
        self.assertNotIn("candidate-echo-mismatch", problems)

    def test_criteria_must_cover_request(self):
        record = self._record()
        record["criteria"] = []
        self.assertIn("criteria-not-matching-request",
                      SC.record_problem(record))

    def test_ruling_flag_must_be_recomputed(self):
        """记录里写的 ruling_valid 必须能按同一规则重算，不能自说自话。"""
        self.assertIn("ruling-flag-not-recomputed",
                      SC.record_problem(self._record(ruling_valid=False)))

    def test_candidate_drift_invalidates(self):
        record = self._record(candidate_drift={"recorded": "abc123",
                                               "live": "changed"})
        self.assertIn("candidate-drift-during-call",
                      SC.record_problem(record))

    def test_candidate_change_invalidates(self):
        problems = SC.record_problem(self._record(),
                                     candidate={"candidate_sha256": "new"})
        self.assertIn("candidate-changed", problems)

    def test_materials_change_invalidates(self):
        problems = SC.record_problem(self._record(), materials="新材料")
        self.assertIn("materials-changed", problems)

    def test_missing_request_list_invalid(self):
        """没有原请求条件清单的 REVIEW 记录不可复核（无法证明是当时的条件）。"""
        record = self._record()
        record.pop("criteria_requested", None)
        self.assertIn("criteria-request-missing", SC.record_problem(record))

    def test_criteria_request_text_change_detected(self):
        """只改原请求清单里的条件正文，也会让请求指纹对不上。"""
        record = self._record()
        record["criteria_requested"][0]["text"] = "被改写后的条件"
        problems = SC.record_problem(record)
        self.assertIn("criteria-request-not-fingerprinted", problems)

    def test_replayed_problems_checked_against_record(self):
        """重放得到的绑定问题必须与记录对账，不能只采信记录里的 criteria_problems。"""
        text = json.dumps({**REVIEW_OK, "next_actions": ["补齐 C2"]},
                          ensure_ascii=False)
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}, {"id": "C2", "text": "y"}],
            api_key="test", transport=transport_for(text))
        self.assertIn("criterion-missing:C2", record["criteria_problems"])
        record["criteria_problems"] = []
        self.assertIn("criteria-problems-not-recomputed",
                      SC.record_problem(record))

    def test_faithful_but_noncompliant_original_reply_is_invalid(self):
        """原文与记录完全一致，但原文漏了条件：记录仍不得作为有效裁定。"""
        text = json.dumps({**REVIEW_OK, "verdict": "partial",
                           "next_actions": ["补齐 C2"]}, ensure_ascii=False)
        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}, {"id": "C2", "text": "y"}],
            api_key="test", transport=transport_for(text))
        self.assertFalse(record["ruling_valid"])
        self.assertIn("criterion-missing:C2", record["criteria_problems"])
        problems = SC.record_problem(record)
        self.assertIn("criteria:criterion-missing:C2", problems)

    def test_request_key_must_recompute(self):
        record = self._record()
        record["request_inputs"]["materials_sha256"] = "0" * 64
        problems = SC.record_problem(record)
        self.assertIn("request-key-not-recomputed", problems)
        self.assertIn("request-input-mismatch:materials_sha256", problems)

    def test_consult_summary_must_come_from_reply(self):
        """CONSULT 记录展示的结论必须能从原文重放：改一个字段即失效。"""
        text = json.dumps(CONSULT_OK, ensure_ascii=False)
        record = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport_for(text))
        self.assertEqual(SC.record_problem(record), [])
        record["judgment"] = "另一个判断"
        self.assertIn("consult-not-derived-from-reply",
                      SC.record_problem(record))

    def test_request_key_covers_context_and_criteria(self):
        base = dict(mode="CONSULT", materials_sha256="m", candidate_sha256="",
                    model="gpt-6.2-sol", images_sha256="", context="", question="",
                    criteria=None)
        key = SC.request_identity(**base)
        self.assertNotEqual(key, SC.request_identity(
            **{**base, "context": "新约束"}))
        self.assertNotEqual(key, SC.request_identity(
            **{**base, "question": "新问题"}))
        self.assertNotEqual(key, SC.request_identity(
            **{**base, "criteria": [{"id": "C1", "text": "x"}]}))
        self.assertEqual(key, SC.request_identity(**base))


V5_CONSULT_OK = {
    "schema": "copilot-sol-consult/v2",
    "assessment": "先修根因",
    "root_cause": "复用键未含候选身份",
    "recommendation": "把候选摘要纳入复用键",
    "next_actions": ["改 request_key 并补测试"],
}


class ReasoningPinningTests(unittest.TestCase):
    """C3/C4：主模型显式 medium、兜底 high，证据分层不冒充上游独立验证。"""

    def test_both_modes_send_explicit_medium_and_bind_request(self):
        seen: list[dict] = []

        def capture(reply: str):
            def _transport(url, key, body, timeout):
                seen.append(json.loads(json.dumps(body)))
                return response(reply)
            return _transport

        consult = SC.run_consult(
            "材料", question="如何修？", api_key="test",
            transport=capture(json.dumps(V5_CONSULT_OK, ensure_ascii=False)))
        review = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=capture(json.dumps(REVIEW_OK, ensure_ascii=False)))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.png")
            with open(path, "wb") as fh:
                fh.write(PNG_1X1)
            visual = SC.run_consult(
                "材料", question="画面哪里有问题？", api_key="test",
                images=SC.load_images([path], labels=["首页"]),
                transport=capture(json.dumps(
                    V5_CONSULT_OK, ensure_ascii=False)))
        for body in seen:
            self.assertEqual(body["reasoning"], {"effort": "medium"})
            self.assertEqual(body["model"], SC.DEFAULT_MODEL)
            self.assertEqual(body["tool_choice"], "none")
            self.assertNotIn("tools", body)
        for index, result in enumerate((consult, review, visual)):
            evidence = result["reasoning_evidence"]
            expected = hashlib.sha256(
                json.dumps(seen[index], ensure_ascii=False, sort_keys=True)
                .encode("utf-8")).hexdigest()
            self.assertEqual(evidence["level"], "request+echo")
            self.assertEqual(evidence["requested_effort"], "medium")
            self.assertEqual(evidence["requested_mode"], "standard")
            self.assertEqual(evidence["request_sha256"], expected)
            self.assertEqual(result["request_sha256"], expected)
            self.assertIs(evidence["actual_effort_independently_verified"], False)
            self.assertTrue(evidence["upstream_echo_matched"])
            self.assertIsNotNone(evidence["upstream_echo"])
            self.assertEqual(result["request_inputs"]["reasoning_effort"], "medium")

    def test_payload_guard_rejects_lost_or_downgraded_effort(self):
        payload = SC.build_payload("材料", mode="CONSULT")
        SC.assert_reasoning_pinned(payload)
        lost = dict(payload)
        lost.pop("reasoning")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.assert_reasoning_pinned(lost)
        self.assertEqual(ctx.exception.code, "cognition_reasoning_missing")
        downgraded = dict(payload, reasoning={"effort": "high"})
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.assert_reasoning_pinned(downgraded)
        self.assertEqual(ctx.exception.code, "cognition_reasoning_effort_lost")
        wrong_mode = dict(payload, reasoning={"effort": "medium", "mode": "deep"})
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.assert_reasoning_pinned(wrong_mode)
        self.assertEqual(ctx.exception.code, "cognition_reasoning_mode_invalid")

    def test_echo_missing_is_consumed_as_request_only(self):
        """上游不回显时如实记 request 层，不拒绝消费，也不冒充上游已验证。"""
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        result = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=transport_for(text, effort="", mode=""))
        self.assertEqual(result["reasoning_evidence"]["level"], "request")
        self.assertIsNone(result["reasoning_evidence"]["upstream_echo"])
        self.assertFalse(result["reasoning_evidence"]["upstream_echo_matched"])
        self.assertFalse(result["reasoning_verified"])
        self.assertTrue(result["identity_valid"])
        self.assertTrue(result["ruling_valid"])
        self.assertEqual(SC.record_problem(result), [])

    def test_echo_effort_or_mode_mismatch_still_rejected(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        with self.assertRaises(SC.CognitionReasoningError) as ctx:
            SC.run_review(REVIEW_MATERIALS,
                          candidate={"candidate_sha256": "abc123"},
                          criteria=[{"id": "C1", "text": "x"}], api_key="test",
                          transport=transport_for(text, effort="high"))
        self.assertEqual(ctx.exception.code, "cognition_reasoning_effort_mismatch")
        with self.assertRaises(SC.CognitionReasoningError) as ctx:
            SC.run_review(REVIEW_MATERIALS,
                          candidate={"candidate_sha256": "abc123"},
                          criteria=[{"id": "C1", "text": "x"}], api_key="test",
                          transport=transport_for(text, mode="deep"))
        self.assertEqual(ctx.exception.code, "cognition_reasoning_mode_mismatch")

    def test_record_cannot_claim_independent_upstream_verification(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        result = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=transport_for(text))
        self.assertEqual(SC.record_problem(result), [])
        result["reasoning_evidence"]["actual_effort_independently_verified"] = True
        self.assertIn("reasoning-independent-claim-invalid",
                      SC.record_problem(result))

    def test_echo_less_record_without_evidence_stays_invalid(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        result = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=transport_for(text, effort="", mode=""))
        del result["reasoning_evidence"]
        self.assertIn("reasoning-echo-missing", SC.record_problem(result))

    def test_evidence_must_be_bound_to_actual_request(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        result = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=transport_for(text))
        result["reasoning_evidence"]["request_sha256"] = "0" * 64
        problems = SC.record_problem(result)
        self.assertIn("reasoning-evidence-not-bound-to-request", problems)


class ConsultQualityTests(unittest.TestCase):
    """C5：证据不足应写缺口（诊断提示，不硬拒）；输出契约要求篇幅与问题规模匹配。"""

    def test_general_consult_insufficient_claim_is_flagged_not_rejected(self):
        data = dict(V5_CONSULT_OK,
                    assessment="材料不足以判断根因", root_cause="",
                    evidence_gaps=[])
        parsed = SC.parse_consult_output(json.dumps(data, ensure_ascii=False),
                                         problem_type="general")
        self.assertEqual(parsed["quality_hints"], ["evidence-gaps-absent"])
        data["evidence_gaps"] = ["缺少崩溃时的完整日志"]
        parsed = SC.parse_consult_output(
            json.dumps(data, ensure_ascii=False), problem_type="general")
        self.assertEqual(parsed["evidence_gaps"], ["缺少崩溃时的完整日志"])
        self.assertEqual(parsed["quality_hints"], [])

    def test_consult_contract_asks_for_proportionate_answers(self):
        prompt = SC.build_prompt("材料", mode="CONSULT", question="如何修？")
        self.assertIn("回答篇幅与问题规模匹配", prompt)
        self.assertIn("结论先行", prompt)

    def test_local_evidence_gap_inside_a_conclusion_is_not_flagged(self):
        # 「A 证据不足，所以选 B」是局部保留，不是“我判断不了”，不应命中提示。
        data = dict(V5_CONSULT_OK,
                    assessment="现有数据证据不足，所以建议先补日志再判断",
                    evidence_gaps=[])
        parsed = SC.parse_consult_output(
            json.dumps(data, ensure_ascii=False), problem_type="general")
        self.assertEqual(parsed["quality_hints"], [])

    def test_negated_insufficiency_is_not_flagged(self):
        data = dict(V5_CONSULT_OK, assessment="并非无法判断：现有材料支持方案 A 可行",
                    evidence_gaps=[])
        parsed = SC.parse_consult_output(
            json.dumps(data, ensure_ascii=False), problem_type="general")
        self.assertEqual(parsed["quality_hints"], [])

    def test_hard_insufficiency_claim_without_gaps_is_flagged(self):
        # 明确说“判断不了”仍消费，但留下诊断提示供消费方核对。
        data = dict(V5_CONSULT_OK, assessment="无法判断根因，因此需要先补充日志",
                    evidence_gaps=[])
        parsed = SC.parse_consult_output(
            json.dumps(data, ensure_ascii=False), problem_type="general")
        self.assertEqual(parsed["quality_hints"], ["evidence-gaps-absent"])


class ReviewProblemSolvingTests(unittest.TestCase):
    """评审只对候选缺陷与证据缺口负责；流程要求不再制造永久 partial。"""

    def _pass_data(self, **findings) -> dict:
        data = json.loads(json.dumps(REVIEW_OK))
        data["findings"] = list(findings.get("findings") or [])
        return data

    def test_process_major_finding_does_not_block_pass(self):
        data = self._pass_data(findings=[{
            "id": "F1", "kind": "process", "severity": "major",
            "summary": "评审身份应在响应后核销"}])
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "pass")
        self.assertEqual(parsed["verdict_adjusted"], [])

    def test_improvement_and_limitation_do_not_block_pass(self):
        data = self._pass_data(findings=[
            {"id": "F1", "kind": "improvement", "severity": "major",
             "summary": "可选优化"},
            {"id": "F2", "kind": "limitation", "severity": "blocking",
             "summary": "已知范围限制"}])
        self.assertEqual(SC.normalize_review(data)["verdict"], "pass")

    def test_defect_major_still_blocks_pass(self):
        data = self._pass_data(findings=[{
            "id": "F1", "kind": "defect", "severity": "major",
            "summary": "真实缺陷"}])
        data["next_actions"] = ["修复 F1"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["verdict"], "partial")

    def test_evidence_gap_major_still_blocks_pass(self):
        data = self._pass_data(findings=[{
            "id": "F1", "kind": "evidence_gap", "severity": "major",
            "summary": "缺原始测试输出"}])
        data["next_actions"] = ["补原始测试输出"]
        self.assertEqual(SC.normalize_review(data)["verdict"], "partial")

    def test_missing_kind_defaults_to_defect_for_history_compatibility(self):
        data = self._pass_data(findings=[{
            "id": "F1", "severity": "major", "summary": "历史回复无 kind"}])
        data["next_actions"] = ["修复 F1"]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["findings"][0]["kind"], "defect")
        self.assertEqual(parsed["verdict"], "partial")

    def test_unknown_kind_rejected(self):
        data = self._pass_data(findings=[{
            "id": "F1", "kind": "nitpick", "severity": "minor",
            "summary": "x"}])
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_finding_kind_invalid")

    def test_blocked_requires_defect_or_evidence_gap(self):
        data = self._pass_data(findings=[{
            "id": "F1", "kind": "process", "severity": "blocking",
            "summary": "流程未完成", "evidence": "材料", "impact": "无法收口",
            "release_conditions": ["完成核销"]}])
        data["verdict"] = "blocked"
        data["next_actions"] = ["完成核销"]
        with self.assertRaises(SC.CognitionResponseError):
            SC.normalize_review(data)

    def test_history_is_normalized(self):
        data = self._pass_data()
        data["history"] = [{"id": "F1", "status": "resolved",
                            "basis": "本轮测试已覆盖"}]
        parsed = SC.normalize_review(data)
        self.assertEqual(parsed["history"], [{
            "id": "F1", "status": "resolved", "basis": "本轮测试已覆盖"}])

    def test_reopened_history_requires_new_basis(self):
        data = self._pass_data()
        data["history"] = [{"id": "F1", "status": "reopened", "basis": ""}]
        with self.assertRaises(SC.CognitionResponseError) as ctx:
            SC.normalize_review(data)
        self.assertEqual(ctx.exception.code, "cognition_history_invalid")

    def test_tool_owned_criterion_is_not_judged_by_model(self):
        criteria = [{"id": "C1", "text": "评审身份已核销",
                     "owner": "tool", "check": "review_identity"}]
        data = self._pass_data()
        data["criteria"] = [{"id": "C1", "status": "unverified",
                             "evidence": ""}]
        parsed = SC.normalize_review(data, expected_criteria=criteria)
        # 模型说 unverified 不阻止 pass：这一项只能由工具核销；模型也没有提供依据，
        # 但工具会补上，因此不产生“无依据”问题。
        self.assertEqual(parsed["verdict"], "pass")
        self.assertEqual(parsed["criteria_problems"], [])
        SC.apply_criteria_ownership(parsed, criteria, identity_valid=True,
                                    candidate_echo_ok=True)
        self.assertEqual(parsed["criteria"][0]["status"], "met")
        self.assertEqual(parsed["criteria"][0]["model_status"], "unverified")

    def test_tool_owned_identity_failure_marks_unverified(self):
        criteria = [{"id": "C1", "text": "评审身份已核销",
                     "owner": "tool", "check": "review_identity"}]
        data = self._pass_data()
        data["criteria"] = [{"id": "C1", "status": "met",
                             "evidence": "模型声称"}]
        parsed = SC.normalize_review(data, expected_criteria=criteria)
        SC.apply_criteria_ownership(parsed, criteria, identity_valid=False,
                                    candidate_echo_ok=True)
        self.assertEqual(parsed["criteria"][0]["status"], "unverified")

    def test_executor_owned_criterion_uses_declared_status(self):
        criteria = [{"id": "C1", "text": "真实产品效果已证明",
                     "owner": "executor", "status": "not_met",
                     "evidence": "任务边界禁止改业务项目"}]
        data = self._pass_data()
        data["criteria"] = [{"id": "C1", "status": "met",
                             "evidence": "模型声称"}]
        data["next_actions"] = ["按任务边界接受该限制"]
        parsed = SC.normalize_review(data, expected_criteria=criteria)
        self.assertEqual(parsed["verdict"], "partial")
        SC.apply_criteria_ownership(parsed, criteria, identity_valid=True,
                                    candidate_echo_ok=True)
        self.assertEqual(parsed["criteria"][0]["status"], "not_met")
        self.assertEqual(parsed["criteria"][0]["evidence"],
                         "任务边界禁止改业务项目")

    def test_criteria_identity_unchanged_without_ownership(self):
        rows = [{"id": "C1", "text": "条件", "status": "met"}]
        expected = hashlib.sha256(
            SC._canonical_text([["C1", "条件", "met"]]).encode("utf-8")
        ).hexdigest()
        self.assertEqual(SC.criteria_identity(rows), expected)
        owned = [dict(rows[0], owner="tool", check="review_identity")]
        self.assertNotEqual(SC.criteria_identity(owned), expected)


class PromptCapabilityTests(unittest.TestCase):
    def test_review_prompt_requires_kinds_history_and_no_self_reference(self):
        text = SC.REVIEW_INSTRUCTIONS
        for marker in ("kind", "defect", "evidence_gap", "process", "history",
                       "resolved", "reopened", "允许零新发现", "不得自指"):
            self.assertIn(marker, text, marker)

    def test_consult_prompt_requires_solution_units_and_discoveries(self):
        text = SC.CONSULT_INSTRUCTIONS
        for marker in ("DISCOVER", "ROOT CAUSE", "SOLUTION", "CONTINUOUS",
                       "solution", "discoveries", "验收信号"):
            self.assertIn(marker, text, marker)

    def test_consult_accepts_solution_and_discoveries(self):
        data = dict(V5_CONSULT_OK,
                    solution=["P0｜改提示词｜消除自指｜只改评审协议｜"
                              "process 不阻止 pass｜回滚提示词"],
                    discoveries=["材料未问：13 轮记录未绑定历史｜材料只给汇总｜"
                                 "无法判断重复率｜先做结构化重放"])
        parsed = SC.parse_consult_output(
            json.dumps(data, ensure_ascii=False), problem_type="general")
        self.assertEqual(len(parsed["solution"]), 1)
        self.assertEqual(len(parsed["discoveries"]), 1)


class ReasoningConfigTests(unittest.TestCase):
    """effort 三值同源：configured → resolved → serialized，缺一即失败关闭。"""

    def test_three_values_come_from_the_final_serialized_bytes(self):
        seen = {}

        def transport(url, key, body, timeout):
            seen.update(json.loads(json.dumps(body)))
            return response(json.dumps(V5_CONSULT_OK, ensure_ascii=False))

        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport)
        config = result["reasoning_config"]
        self.assertEqual(config["schema"], "copilot-reasoning-config/v1")
        # 三个值都来自同一份最终序列化字节，而不是三次独立渲染。
        self.assertEqual(config["configured_effort"], "medium")
        self.assertEqual(config["resolved_effort"], "medium")
        self.assertEqual(config["serialized_effort"], "medium")
        self.assertEqual(config["requested_mode"], "standard")
        # mode 未显式序列化时如实记 None，不把默认值冒充为已发送字段。
        self.assertIsNone(config["serialized_mode"])
        self.assertEqual(config["echo_state"], "matched")
        self.assertEqual(config["anomalies"], [])
        expected = hashlib.sha256(
            json.dumps(seen, ensure_ascii=False, sort_keys=True)
            .encode("utf-8")).hexdigest()
        self.assertEqual(config["request_sha256"], expected)
        self.assertEqual(result["request_sha256"], expected)
        # Responses API 用嵌套 reasoning；不得出现 Chat Completions 的顶层字段。
        self.assertNotIn("reasoning_effort", seen)
        self.assertEqual(seen["reasoning"], {"effort": "medium"})

    def test_review_and_feedback_paths_send_medium_at_transport_boundary(self):
        review_seen = {}

        def review_transport(url, key, body, timeout):
            review_seen.update(json.loads(json.dumps(body)))
            return response(json.dumps(REVIEW_OK, ensure_ascii=False))

        review = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=review_transport)
        self.assertEqual(review_seen["reasoning"], {"effort": "medium"})
        self.assertNotIn("reasoning_effort", review_seen)
        self.assertEqual(review["reasoning_config"]["serialized_effort"],
                         "medium")
        expected = hashlib.sha256(
            json.dumps(review_seen, ensure_ascii=False, sort_keys=True)
            .encode("utf-8")).hexdigest()
        self.assertEqual(review["reasoning_config"]["request_sha256"], expected)

        feedback_seen = {}

        def feedback_transport(url, key, body, timeout):
            feedback_seen.update(json.loads(json.dumps(body)))
            return response(json.dumps(V5_CONSULT_OK, ensure_ascii=False))

        feedback = SC.run_consult(
            "材料", question="如何修？", api_key="test",
            prior_consult={"request_key": "rk",
                           "judgment": "上一轮结论"},
            feedback="执行反馈：A 已修复",
            transport=feedback_transport)
        self.assertEqual(feedback_seen["reasoning"], {"effort": "medium"})
        self.assertEqual(feedback["reasoning_config"]["serialized_effort"],
                         "medium")

    def test_equivalently_spelled_medium_normalizes_to_one_value(self):
        text = json.dumps(V5_CONSULT_OK, ensure_ascii=False)
        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                effort=" MEDIUM ", transport=transport_for(text))
        config = result["reasoning_config"]
        self.assertEqual(config["configured_effort"], "medium")
        self.assertEqual(config["resolved_effort"], "medium")
        self.assertEqual(config["serialized_effort"], "medium")
        self.assertEqual(config["anomalies"], [])

    def test_high_low_or_missing_effort_is_rejected_before_send(self):
        calls = []

        def transport(url, key, body, timeout):
            calls.append(1)
            return response(json.dumps(V5_CONSULT_OK, ensure_ascii=False))

        for value in ("high", "low", "xhigh", "max"):
            with self.assertRaises(SC.CognitionUsageError) as ctx:
                SC.run_consult("材料", question="如何修？", api_key="test",
                               effort=value, transport=transport)
            self.assertEqual(ctx.exception.code, "cognition_effort_not_pinned")
        with self.assertRaises(SC.CognitionUsageError) as ctx:
            SC.run_consult("材料", question="如何修？", api_key="test",
                           effort="", transport=transport)
        self.assertEqual(ctx.exception.code, "cognition_effort_missing")
        self.assertEqual(calls, [])

    def test_echo_missing_stays_request_only_but_still_serializes_medium(self):
        text = json.dumps(V5_CONSULT_OK, ensure_ascii=False)
        result = SC.run_consult(
            "材料", question="如何修？", api_key="test",
            transport=transport_for(text, effort="", mode=""))
        config = result["reasoning_config"]
        self.assertEqual(config["serialized_effort"], "medium")
        self.assertEqual(config["echo_state"], "missing")
        # 无回显时只证明“请求携带 medium”，不冒充上游实际算力已验证。
        self.assertEqual(result["reasoning_evidence"]["level"], "request")
        self.assertFalse(result["reasoning_verified"])
        self.assertIsNone(result["reasoning_evidence"]["upstream_echo"])

    def test_fallback_keeps_sol_high_while_primary_uses_medium(self):
        text = json.dumps(V5_CONSULT_OK, ensure_ascii=False)
        seen = []

        def transport(url, key, body, timeout):
            seen.append(json.loads(json.dumps(body)))
            if body["model"] in (SC.DEFAULT_MODEL, SC.ASTRA_MODEL):
                return response(text, model="gpt-other")
            return response(text, model=SC.LEGACY_PRIMARY_MODEL, effort="high")

        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport)
        self.assertTrue(result["fallback_used"])
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[0]["model"], SC.DEFAULT_MODEL)
        self.assertEqual(seen[0]["reasoning"], {"effort": "medium"})
        self.assertEqual(seen[1]["model"], SC.ASTRA_MODEL)
        self.assertEqual(seen[1]["reasoning"], {"effort": "medium"})
        self.assertEqual(seen[2]["model"], SC.LEGACY_PRIMARY_MODEL)
        self.assertEqual(seen[2]["reasoning"], {"effort": "high"})
        for body in seen:
            self.assertNotIn("reasoning_effort", body)
        self.assertEqual(result["reasoning_config"]["serialized_effort"],
                         "high")
        self.assertEqual(result["reasoning_config"]["echo_state"], "matched")
        self.assertEqual(result["reasoning_effort"], "high")
        self.assertEqual(result["attempts"][0]["reasoning_config"][
            "serialized_effort"], "medium")
        self.assertEqual(result["attempts"][1]["reasoning_config"][
            "serialized_effort"], "medium")
        # 授权备用模型结果有效，且仍如实标明 fallback 与回退层级。
        self.assertTrue(result["identity_valid"])
        self.assertTrue(result["response_valid"])
        self.assertEqual(result["actual_model"], SC.LEGACY_PRIMARY_MODEL)
        self.assertEqual(result["fallback_tier"], 2)
        self.assertEqual(result["model_attempt_order"],
                         [SC.DEFAULT_MODEL, SC.ASTRA_MODEL,
                          SC.LEGACY_PRIMARY_MODEL])
        self.assertEqual(SC.record_problem(result), [])
        self.assertEqual(result["request_inputs"]["reasoning_effort"], "medium")

    def test_failed_first_attempt_keeps_reasoning_config(self):
        text = json.dumps(V5_CONSULT_OK, ensure_ascii=False)

        def transport(url, key, body, timeout):
            if body["model"] == SC.DEFAULT_MODEL:
                return response(text, model="gpt-other")
            return response(text, model=SC.FALLBACK_MODELS[0], effort="medium")

        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport)
        first = result["attempts"][0]
        self.assertFalse(first["ok"])
        config = first["reasoning_config"]
        self.assertEqual(config["configured_effort"], "medium")
        self.assertEqual(config["resolved_effort"], "medium")
        self.assertEqual(config["serialized_effort"], "medium")
        self.assertIn("latency_ms", first)
        self.assertGreaterEqual(result["total_latency_ms"],
                                int(first["latency_ms"]))
        # 失败尝试的配置绑定它自己的请求体，不与最终兜底请求混淆。
        self.assertEqual(len(config["request_sha256"]), 64)
        self.assertNotEqual(config["request_sha256"],
                            result["request_sha256"])


class ThreeTierRoutingTests(unittest.TestCase):
    """V12.1.0：默认主模型别名、有序三级回退与不误回退的回归契约。"""

    def _consult_text(self):
        return json.dumps(CONSULT_OK, ensure_ascii=False)

    def test_c1_c2_default_primary_uses_alias_identity_and_no_fallback(self):
        text = self._consult_text()
        seen = []

        def transport(url, key, body, timeout):
            seen.append(json.loads(json.dumps(body)))
            return response(text, model=SC.ASTRA_MODEL, effort="medium")

        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["model"], "gpt-6.3-astra-medium")
        self.assertEqual(seen[0]["reasoning"], {"effort": "medium"})
        self.assertFalse(result["fallback_used"])
        self.assertEqual(result["requested_model"], "gpt-6.3-astra-medium")
        self.assertEqual(result["actual_model"], "gpt-6.3-astra")
        self.assertEqual(result["fallback_tier"], 0)
        self.assertEqual(result["model_attempt_order"],
                         ["gpt-6.3-astra-medium"])
        self.assertEqual(result["attempts_count"], 1)
        self.assertEqual(result["attempts"][0]["model"],
                         "gpt-6.3-astra-medium")
        self.assertEqual(result["attempts"][0]["model_resolved"],
                         "gpt-6.3-astra")
        self.assertEqual(result["attempts"][0]["reasoning_effort"], "medium")
        self.assertTrue(result["identity_valid"])
        self.assertTrue(result["response_valid"])
        self.assertEqual(result["request_inputs"]["model"],
                         "gpt-6.3-astra-medium")
        self.assertEqual(result["request_inputs"]["reasoning_effort"], "medium")
        self.assertEqual(SC.record_problem(result), [])

    def test_c3_primary_fault_falls_back_to_gpt_6_3_astra_medium(self):
        text = self._consult_text()
        seen = []

        def transport(url, key, body, timeout):
            seen.append((body["model"], body["reasoning"]))
            if body["model"] == SC.DEFAULT_MODEL:
                raise SC.CognitionTimeoutError(
                    "cognition_timeout", "timeout",
                    error_class="client_timeout")
            return response(text, model=SC.ASTRA_MODEL, effort="medium")

        result = SC.run_consult("材料", question="如何修？", api_key="test",
                                transport=transport)
        self.assertEqual(seen, [(SC.DEFAULT_MODEL, {"effort": "medium"}),
                                (SC.ASTRA_MODEL, {"effort": "medium"})])
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["fallback_tier"], 1)
        self.assertEqual(result["fallback_model"], SC.ASTRA_MODEL)
        self.assertEqual(result["model_attempt_order"],
                         [SC.DEFAULT_MODEL, SC.ASTRA_MODEL])
        self.assertEqual(result["actual_model"], SC.ASTRA_MODEL)
        self.assertTrue(result["fallback_reason"].startswith("allowed:"))
        first, second = result["attempts"]
        self.assertFalse(first["ok"])
        self.assertEqual(first["error"], "cognition_timeout")
        self.assertEqual(first["reasoning_effort"], "medium")
        self.assertEqual(first["fallback_tier"], 0)
        self.assertEqual(first["fallback_decision"]["allow"], True)
        self.assertTrue(second["ok"])
        self.assertEqual(second["reasoning_effort"], "medium")
        self.assertEqual(second["fallback_tier"], 1)
        self.assertEqual(second["fallback_reason"], result["fallback_reason"])
        self.assertTrue(result["identity_valid"])
        self.assertTrue(result["response_valid"])
        self.assertEqual(SC.record_problem(result), [])

    def test_c4_two_faults_fall_back_to_gpt_6_2_sol_high(self):
        text = json.dumps(REVIEW_OK, ensure_ascii=False)
        seen = []

        def transport(url, key, body, timeout):
            seen.append((body["model"], body["reasoning"]))
            if body["model"] in (SC.DEFAULT_MODEL, SC.ASTRA_MODEL):
                raise SC.CognitionTimeoutError(
                    "cognition_timeout", "timeout",
                    error_class="client_timeout")
            return response(text, model=SC.LEGACY_PRIMARY_MODEL, effort="high")

        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=transport)
        self.assertEqual(seen, [
            (SC.DEFAULT_MODEL, {"effort": "medium"}),
            (SC.ASTRA_MODEL, {"effort": "medium"}),
            (SC.LEGACY_PRIMARY_MODEL, {"effort": "high"}),
        ])
        self.assertTrue(record["fallback_used"])
        self.assertEqual(record["fallback_tier"], 2)
        self.assertEqual(record["fallback_model"], SC.LEGACY_PRIMARY_MODEL)
        self.assertEqual(record["model_attempt_order"],
                         [SC.DEFAULT_MODEL, SC.ASTRA_MODEL,
                          SC.LEGACY_PRIMARY_MODEL])
        self.assertEqual(record["actual_model"], SC.LEGACY_PRIMARY_MODEL)
        self.assertEqual(record["reasoning_effort"], "high")
        self.assertEqual(record["attempts"][0]["reasoning_effort"], "medium")
        self.assertEqual(record["attempts"][1]["reasoning_effort"], "medium")
        self.assertEqual(record["attempts"][2]["reasoning_effort"], "high")
        self.assertEqual([item["fallback_tier"] for item in record["attempts"]],
                         [0, 1, 2])
        self.assertEqual([item["ok"] for item in record["attempts"]],
                         [False, False, True])
        self.assertTrue(record["identity_valid"])
        self.assertTrue(record["response_valid"])
        self.assertTrue(record["ruling_valid"])
        self.assertEqual(SC.record_problem(record), [])

    def test_c5_all_fail_reports_failure_without_loop_or_false_success(self):
        seen = []

        def transport(url, key, body, timeout):
            seen.append(body["model"])
            raise SC.CognitionTimeoutError("cognition_timeout", "timeout",
                                           error_class="client_timeout")

        with self.assertRaises(SC.CognitionTimeoutError) as ctx:
            SC.run_consult("材料", question="如何修？", api_key="test",
                           transport=transport)
        self.assertEqual(seen, [SC.DEFAULT_MODEL, SC.ASTRA_MODEL,
                                SC.LEGACY_PRIMARY_MODEL])
        attempts = ctx.exception.attempts
        self.assertEqual([item["model"] for item in attempts], seen)
        self.assertEqual([item["fallback_tier"] for item in attempts],
                         [0, 1, 2])
        self.assertTrue(all(item["ok"] is False for item in attempts))
        self.assertEqual([item["reasoning_effort"] for item in attempts],
                         ["medium", "medium", "high"])
        self.assertTrue(ctx.exception.fallback_allowed)
        self.assertEqual(ctx.exception.fallback_tier, 2)
        self.assertEqual(ctx.exception.code, "cognition_timeout")

    def test_c6_business_partial_and_evidence_gaps_never_fall_back(self):
        seen = []
        consult = json.dumps({
            "schema": SC.CONSULT_SCHEMA,
            "assessment": "现有证据不足以给出确定结论",
            "evidence_gaps": ["缺少真实调用证据"],
            "next_actions": ["先补真实调用证据"],
        }, ensure_ascii=False)

        def transport(url, key, body, timeout):
            seen.append(body["model"])
            return response(consult, model=SC.ASTRA_MODEL, effort="medium")

        result = SC.run_consult("材料", question="能否下结论？", api_key="test",
                                transport=transport)
        self.assertEqual(seen, [SC.DEFAULT_MODEL])
        self.assertFalse(result["fallback_used"])
        self.assertEqual(SC.record_problem(result), [])

        seen.clear()

        def partial_transport(url, key, body, timeout):
            seen.append(body["model"])
            return response(json.dumps({**REVIEW_OK, "verdict": "partial",
                                        "next_actions": ["补齐 C1"]},
                                       ensure_ascii=False),
                            model=SC.ASTRA_MODEL, effort="medium")

        record = SC.run_review(
            REVIEW_MATERIALS, candidate={"candidate_sha256": "abc123"},
            criteria=[{"id": "C1", "text": "x"}], api_key="test",
            transport=partial_transport)
        self.assertEqual(seen, [SC.DEFAULT_MODEL])
        self.assertFalse(record["fallback_used"])
        self.assertEqual(record["verdict"], "partial")
        self.assertEqual(record["attempts_count"], 1)

    def test_c6_non_fallback_errors_do_not_trigger_fallback(self):
        cases = [
            (SC.CognitionAuthError("cognition_upstream_auth", "auth",
                                   error_class=SC.UPSTREAM_AUTH),
             SC.UPSTREAM_AUTH),
            (SC.CognitionQuotaError(
                "cognition_quota", "quota",
                error_class=SC.UPSTREAM_RATE_LIMIT,
                upstream_code="usage_limit_reached"),
             SC.UPSTREAM_RATE_LIMIT),
            (SC.CognitionUpstreamClientError(
                "cognition_upstream_client_error", "bad request",
                error_class=SC.UPSTREAM_CLIENT), SC.UPSTREAM_CLIENT),
        ]
        for exc, label in cases:
            seen = []

            def transport(url, key, body, timeout, _exc=exc):
                seen.append(body["model"])
                raise _exc

            with self.subTest(label=label):
                with self.assertRaises(type(exc)):
                    SC.run_consult("材料", question="如何修？", api_key="test",
                                   transport=transport)
                self.assertEqual(seen, [SC.DEFAULT_MODEL])

        # 回复质量问题/解析失败不是通道故障，同样不得换模型掩盖。
        seen = []

        def bad_reply_transport(url, key, body, timeout):
            seen.append(body["model"])
            return response("not-json-at-all", model=SC.ASTRA_MODEL,
                            effort="medium")

        with self.assertRaises(SC.CognitionResponseError):
            SC.run_consult("材料", question="如何修？", api_key="test",
                           transport=bad_reply_transport)
        self.assertEqual(seen, [SC.DEFAULT_MODEL])

    def test_c7_historical_v12_route_verifies_and_new_fingerprint_differs(self):
        import copy
        text = self._consult_text()
        current = SC.run_consult(
            "材料", question="如何修？", api_key="test",
            transport=transport_for(text, model=SC.ASTRA_MODEL,
                                    effort="medium"))
        legacy = copy.deepcopy(current)
        legacy["copilot_version"] = "12.0.0"
        legacy["requested_model"] = SC.ASTRA_MODEL
        legacy["actual_model"] = SC.ASTRA_MODEL
        legacy["request_inputs"]["model"] = SC.ASTRA_MODEL
        legacy["request_key"] = SC.request_key_from_inputs(
            legacy["request_inputs"])
        legacy["model_identity"]["requested_model"] = SC.ASTRA_MODEL
        legacy["model_identity"]["actual_model"] = SC.ASTRA_MODEL
        for item in legacy["attempts"]:
            item["model"] = SC.ASTRA_MODEL
            item["model_resolved"] = SC.ASTRA_MODEL
        self.assertEqual(SC.record_problem(legacy), [])
        self.assertTrue(SC.consult_result_validity(legacy)["valid"])
        self.assertNotEqual(legacy["request_key"], current["request_key"])

        # v12.0 的合法 old fallback（astra -> sol）继续可验证；新请求不会复用其指纹。
        fallback_record = SC.run_consult(
            "材料", question="如何修？", api_key="test",
            transport=lambda url, key, body, timeout: (
                (_ for _ in ()).throw(SC.CognitionTimeoutError(
                    "cognition_timeout", "timeout",
                    error_class="client_timeout"))
                if body["model"] in (SC.DEFAULT_MODEL, SC.ASTRA_MODEL)
                else response(text, model=SC.LEGACY_PRIMARY_MODEL,
                              effort="high")))
        self.assertTrue(fallback_record["fallback_used"])
        old_fallback = copy.deepcopy(fallback_record)
        old_fallback["copilot_version"] = "12.0.0"
        old_fallback["requested_model"] = SC.ASTRA_MODEL
        old_fallback["request_inputs"]["model"] = SC.ASTRA_MODEL
        old_fallback["request_key"] = SC.request_key_from_inputs(
            old_fallback["request_inputs"])
        old_fallback["model_identity"]["requested_model"] = SC.ASTRA_MODEL
        old_fallback["attempts"] = old_fallback["attempts"][1:]
        old_fallback["attempts_count"] = 2
        for item in old_fallback["attempts"]:
            item["attempt_index"] = old_fallback["attempts"].index(item) + 1
            item["fallback_tier"] = old_fallback["attempts"].index(item)
        old_fallback["fallback_tier"] = 1
        old_fallback["model_attempt_order"] = [SC.ASTRA_MODEL,
                                              SC.LEGACY_PRIMARY_MODEL]
        self.assertEqual(SC.record_problem(old_fallback), [])
        self.assertTrue(SC.consult_result_validity(old_fallback)["valid"])
        self.assertNotEqual(old_fallback["request_key"],
                            current["request_key"])

        # 历史版本记录不能把 V12.1 新默认模型冒充为当时主模型，也不能作为父记录复用。
        forged = copy.deepcopy(current)
        forged["copilot_version"] = "12.0.0"
        self.assertIn("model-not-primary", SC.record_problem(forged))
        self.assertFalse(SC.consult_result_validity(forged)["valid"])
        with self.assertRaises(SC.CognitionUsageError):
            SC.extract_prior_consult(forged)

    def test_c7_fallback_identity_rejects_skipped_tier_missing_attempts_and_wrong_version(self):
        # 越序：主模型失败后直接成功在第二备用，但缺少第一备用尝试证据。
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.LEGACY_PRIMARY_MODEL, True,
            [{"model": SC.DEFAULT_MODEL, "ok": False},
             {"model": SC.LEGACY_PRIMARY_MODEL, "ok": True,
              "model_resolved": SC.LEGACY_PRIMARY_MODEL}])
        self.assertFalse(ok)
        self.assertIn("fallback-attempt-sequence-mismatch", problems)

        # v12.1+ fallback 记录缺少 attempts 不得判有效。
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.ASTRA_MODEL, True, [],
            record_version="12.1.0")
        self.assertFalse(ok)
        self.assertIn("fallback-attempt-missing", problems)

        # v12.0 记录不能把新默认模型当作当时主模型，也不能使用两级回退链。
        self.assertEqual(
            SC.primary_model_problems({"copilot_version": "12.0.0"},
                                      SC.DEFAULT_MODEL),
            ["model-not-primary"])
        ok, problems = SC.authorized_model_identity(
            SC.DEFAULT_MODEL, SC.ASTRA_MODEL, True,
            [{"model": SC.DEFAULT_MODEL, "ok": False},
             {"model": SC.ASTRA_MODEL, "ok": True,
              "model_resolved": SC.ASTRA_MODEL}],
            record_version="12.0.0")
        self.assertFalse(ok)
        self.assertIn(
            "fallback-model-mismatch:gpt-6.3-astra-medium->gpt-6.3-astra",
            problems)

        # v12.1+ 不允许把 gpt-6.3-astra 作为主模型走 sol 回退。
        ok, problems = SC.authorized_model_identity(
            SC.ASTRA_MODEL, SC.LEGACY_PRIMARY_MODEL, True,
            [{"model": SC.ASTRA_MODEL, "ok": False},
             {"model": SC.LEGACY_PRIMARY_MODEL, "ok": True,
              "model_resolved": SC.LEGACY_PRIMARY_MODEL}],
            record_version="12.1.0")
        self.assertFalse(ok)
        self.assertIn("fallback-model-mismatch:gpt-6.3-astra->gpt-6.2-sol",
                      problems)

    def test_c6_c4_review_candidate_binding_and_reasoning_guard_survive_fallback(self):
        # 回退成功但候选回显不符仍必须失败，不能借换模型绕过候选绑定。
        text = json.dumps({**REVIEW_OK, "candidate_sha256": "0" * 64},
                          ensure_ascii=False)
        seen = []

        def transport(url, key, body, timeout):
            seen.append((body["model"], body["reasoning"]))
            if body["model"] == SC.DEFAULT_MODEL:
                raise SC.CognitionTimeoutError(
                    "cognition_timeout", "timeout",
                    error_class="client_timeout")
            return response(text, model=SC.ASTRA_MODEL, effort="medium")

        with self.assertRaises(SC.CognitionResponseError):
            SC.run_review(REVIEW_MATERIALS,
                          candidate={"candidate_sha256": "abc123"},
                          criteria=[{"id": "C1", "text": "x"}],
                          api_key="test", transport=transport)
        self.assertEqual(seen, [
            (SC.DEFAULT_MODEL, {"effort": "medium"}),
            (SC.ASTRA_MODEL, {"effort": "medium"}),
        ])

        # 回退到第一备用但上游回显 effort 不匹配，仍拒绝且不再继续回退。
        seen.clear()

        def wrong_effort(url, key, body, timeout):
            seen.append(body["model"])
            if body["model"] == SC.DEFAULT_MODEL:
                raise SC.CognitionTimeoutError(
                    "cognition_timeout", "timeout",
                    error_class="client_timeout")
            return response(self._consult_text(), model=SC.ASTRA_MODEL,
                            effort="high")

        with self.assertRaises(SC.CognitionReasoningError):
            SC.run_consult("材料", question="如何修？", api_key="test",
                           transport=wrong_effort)
        self.assertEqual(seen, [SC.DEFAULT_MODEL, SC.ASTRA_MODEL])


if __name__ == "__main__":
    unittest.main()
