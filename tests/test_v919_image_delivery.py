#!/usr/bin/env python3
"""v9.19 P7：视觉认知的图片交付证据（路径登记 / 请求附着 / 上游响应）。

本文件锁定七类事实，不发起任何真实模型请求：

1. 纯文字调用的请求体形状不变，交付三态如实为“没有图片”；
2. 真实图片字节进入 payload，逐块解码后的数量、顺序与 SHA-256 与登记一致；
3. payload 与登记图片不一致时，请求根本不发出（拒绝假成功）；
4. 视觉判断任务没有图片时拒绝调用，并给出可执行的补救方式；
5. 图片缺失 / 不可读 / 格式不支持在调用前失败，仍登记失败事实；
6. 显式文字降级只记录 `satisfied=false`，不得被当成视觉评审；
7. 普通文字任务不受影响，`--image-auto` 只附加材料里真实存在的图片。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from unittest import mock

import v6_support as F

G = F.G
import cognition_call as CC  # noqa: E402
import copilot_dispatch as CD  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CONTRACT = "## 完成条件\n- 产出可复核的结果文件\n"


def png_bytes(width: int = 2, height: int = 2,
              rgba: tuple[int, int, int, int] = (160, 79, 29, 255)) -> bytes:
    raw = b""
    for _ in range(height):
        raw += b"\x00" + bytes(rgba) * width

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def think_result() -> dict:
    return {
        "schema": CC.THINK_SCHEMA, "mode": "CONSULT",
        "model": CC.MODEL, "model_resolved": CC.MODEL,
        "reasoning_effort": "high", "reasoning_mode": "standard",
        "reasoning_resolved": {"effort": "high"}, "reasoning_verified": True,
        "zero_tool": True, "attempts": 1, "request_id": "req-1",
        "trace_id": "trace-1", "response_id": "resp-1",
        "materials_sha256": "e" * 64, "materials_chars": 10,
        "request_sha256": "r" * 64, "reply_text": "judgment: ok",
        "reply_sha256": "a" * 64, "reply_chars": 10,
        "usage": {"total_tokens": 42}, "usage_available": True,
        "latency_ms": 1, "judgment": "先看真实像素", "essence": "依赖画面",
        "strategy": "逐屏核对", "tradeoffs": [], "risks": [], "priority": [],
        "verify": [], "reconsult": [], "unverified": [],
        "completed_at": G.now_iso(),
    }


def fake_transport(response_text: str, seen: list | None = None):
    def transport(url, key, body, timeout):
        if seen is not None:
            seen.append(body)
        return {
            "model": CC.MODEL,
            "status": "completed",
            "output": [{"type": "message", "status": "completed",
                        "content": [{"type": "output_text",
                                     "text": response_text}]}],
            "usage": {"input_tokens": 10, "output_tokens": 20},
            "_http_status": 200,
            "_request_id": "req-img",
            "_trace_id": "trace-img",
        }
    return transport


# ── 一、请求体与交付三态（单元） ─────────────────────────────────────────
class DeliveryUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name: str, data: bytes) -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_text_payload_has_no_image_delivery(self):
        payload = CC.build_payload("only text")
        self.assertIsInstance(payload["input"], str)
        delivery = CC.image_delivery(None, payload)
        self.assertEqual(delivery["path_registered"]["count"], 0)
        self.assertFalse(delivery["payload_attached"]["verified"])
        self.assertFalse(delivery["received_by_model"]["confirmed"])
        self.assertEqual(delivery["received_by_model"]["basis"], "no-image-payload")

    def test_real_bytes_are_verified_in_payload_order(self):
        first = self.write("a.png", png_bytes(3, 4))
        second = self.write("b.png", png_bytes(5, 6, (10, 20, 30, 255)))
        images = CC.load_images([first, second])
        payload = CC.build_payload("materials", images=images)
        facts = CC.verify_payload_images(payload, images)
        self.assertTrue(facts["verified"])
        self.assertEqual(facts["payload_image_count"], 2)
        self.assertEqual(facts["payload_images_sha256"],
                         [item["sha256"] for item in images])
        delivery = CC.image_delivery(images, payload, received=True,
                                     basis="test transport accepted")
        self.assertTrue(delivery["received_by_model"]["confirmed"])
        # 三态是递进的：路径登记不等于请求附着，请求附着也不等于模型看见。
        self.assertEqual(delivery["path_registered"]["count"], 2)
        self.assertTrue(delivery["payload_attached"]["verified"])

    def test_payload_mismatch_never_sends_request(self):
        path = self.write("a.png", png_bytes())
        images = CC.load_images([path])
        seen: list = []
        original = CC.build_payload

        def tampered(materials, **kwargs):
            payload = original(materials, **kwargs)
            payload["input"][0]["content"][1]["image_url"] = (
                "data:image/png;base64," + "AAAA")
            return payload

        with mock.patch.object(CC, "build_payload", side_effect=tampered):
            with self.assertRaises(CC.CognitionUsageError) as ctx:
                CC.run_cognition(
                    "materials", mode="CONSULT", images=images,
                    transport=fake_transport("{}", seen),
                    api_key="test-key", base_url="http://127.0.0.1:8317/v1")
        self.assertEqual(ctx.exception.code, "cognition_image_payload_mismatch")
        self.assertEqual(seen, [], "payload 不一致时不得发出请求")

    def test_delivery_records_preflight_failure(self):
        delivery = CC.image_delivery(
            None, None, failure={"stage": "preflight",
                                 "code": "cognition_image_missing",
                                 "path_registered": 1})
        self.assertEqual(delivery["path_registered"]["count"], 0)
        self.assertFalse(delivery["payload_attached"]["verified"])
        self.assertFalse(delivery["received_by_model"]["confirmed"])
        self.assertEqual(delivery["failure"]["stage"], "preflight")


# ── 二、dispatch 准入与真实记录 ──────────────────────────────────────────
class VisualAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        F.init_git_workspace(self.dir)
        self.state_path = os.path.join(self.dir, "state.json")
        self.materials_path = os.path.join(self.dir, "materials.md")
        self.screens = os.path.join(self.dir, "screens")
        os.makedirs(self.screens)
        with open(self.materials_path, "w", encoding="utf-8") as fh:
            fh.write("# 材料\n\n当前原型说明。\n")

    # ── 夹具 ──────────────────────────────────────────────────────────
    def start(self, *, kind: str = "product-design",
              goal: str = "评审页面布局质量") -> dict:
        state = G.start_state(
            self.state_path, goal=goal, contract=CONTRACT, risk="low",
            task_id="v919-image", workspace=self.dir, task_kind=kind)
        F.allow_cognition(self.state_path)
        return state

    def state(self) -> dict:
        return G.load_state(self.state_path)

    def calls(self) -> list[dict]:
        return [item for item in self.state().get("cognition_calls") or []
                if isinstance(item, dict)]

    def run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CD.main(argv)
        return code, out.getvalue(), err.getvalue()

    def consult(self, *extra: str) -> tuple[int, str, str]:
        return self.run_cli([
            "cognition-consult", "--state", self.state_path,
            "--materials", self.materials_path, "--site", "off",
            "--question", "评审这个界面的布局质量", *extra])

    @contextlib.contextmanager
    def channel(self):
        calls: list[dict] = []

        def fake(materials, **kwargs):
            images = kwargs.get("images")
            payload = CC.build_payload(materials, max_output_tokens=1000,
                                       images=images)
            result = think_result()
            result.update({
                "images": CC.image_public_metadata(images),
                "image_count": len(images or []),
                "images_sha256": CC.images_digest(images),
                "input_type": "content_blocks" if images else "text",
                "image_delivery": CC.image_delivery(
                    images, payload, received=True,
                    basis="test transport accepted"),
            })
            calls.append(result)
            return result

        with mock.patch.object(CC, "run_consult", side_effect=fake):
            yield calls

    def screenshot(self, name: str = "home.png") -> str:
        path = os.path.join(self.screens, name)
        with open(path, "wb") as fh:
            fh.write(png_bytes(4, 5))
        return path

    # ── 场景 ──────────────────────────────────────────────────────────
    def test_visual_task_without_images_is_refused(self):
        self.start()
        with self.channel() as calls:
            code, _out, err = self.consult()
        self.assertEqual(code, 2)
        self.assertIn("cognition_visual_images_required", err)
        self.assertEqual(calls, [])
        self.assertEqual(self.calls(), [])

    def test_explicit_text_downgrade_is_not_a_visual_review(self):
        self.start()
        with self.channel() as calls:
            code, _out, _err = self.consult(
                "--allow-text-visual",
                "--reason", "截图不属于本轮改动，仅核对文字结论")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        record = self.calls()[0]
        self.assertEqual(record["input_type"], "text")
        self.assertFalse(record["visual_review"]["satisfied"])
        self.assertFalse(record["visual_review"]["images_required"])
        self.assertEqual(record["visual_review"]["downgrade"]["reason"],
                         "截图不属于本轮改动，仅核对文字结论")

    def test_auto_attach_adds_existing_screenshots(self):
        self.screenshot("home.png")
        self.screenshot("empty.png")
        with open(self.materials_path, "a", encoding="utf-8") as fh:
            fh.write("\n![home](screens/home.png)\n![empty](screens/empty.png)\n")
        self.start()
        with self.channel() as calls:
            code, _out, _err = self.consult()
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        record = self.calls()[0]
        self.assertEqual(record["image_count"], 2)
        self.assertEqual(record["input_type"], "content_blocks")
        self.assertTrue(record["visual_review"]["satisfied"])
        delivery = record["image_delivery"]
        self.assertTrue(delivery["payload_attached"]["verified"])
        self.assertTrue(delivery["received_by_model"]["confirmed"])
        self.assertEqual(delivery["path_registered"]["count"], 2)
        blob = json.dumps(record, ensure_ascii=False)
        self.assertNotIn("base64", blob)
        self.assertNotIn(self.screens, blob, "图片路径不进入调用记录")
        self.assertNotIn("data_url", blob)

    def test_missing_image_fails_before_request_and_is_recorded(self):
        self.start()
        missing = os.path.join(self.dir, "nope.png")
        with self.channel() as calls:
            code, _out, err = self.consult("--image", missing)
        self.assertEqual(code, 2)
        self.assertIn("cognition_image_missing", err)
        self.assertEqual(calls, [], "取图失败不得发出请求")
        records = self.calls()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "failed")
        self.assertEqual(records[0]["error"], "cognition_image_missing")
        self.assertFalse(records[0]["request_attempted"])
        self.assertEqual(records[0]["send_observed"], "not_attempted")
        self.assertEqual(records[0]["image_delivery"]["failure"]["stage"],
                         "preflight")
        self.assertTrue(records[0]["visual_review"]["required"])
        self.assertFalse(records[0]["visual_review"]["satisfied"])

    def test_unsupported_image_format_is_recorded_as_failure(self):
        self.start()
        gif = os.path.join(self.dir, "fake.gif")
        with open(gif, "wb") as fh:
            fh.write(b"GIF89a" + b"\x00" * 32)
        with self.channel() as calls:
            code, _out, err = self.consult("--image", gif)
        self.assertEqual(code, 2)
        self.assertIn("cognition_image_format_unsupported", err)
        self.assertEqual(calls, [])
        record = self.calls()[0]
        self.assertEqual(record["status"], "failed")
        self.assertFalse(record["request_attempted"])
        self.assertEqual(record["image_delivery"]["failure"]["stage"],
                         "preflight")

    def test_plain_text_task_is_unaffected(self):
        self.start(kind="standard", goal="整理构建脚本")
        with self.channel() as calls:
            code, _out, _err = self.run_cli([
                "cognition-consult", "--state", self.state_path,
                "--materials", self.materials_path, "--site", "off",
                "--question", "方案取舍与风险"])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        record = self.calls()[0]
        self.assertEqual(record["input_type"], "text")
        self.assertFalse(record["visual_review"]["required"])
        self.assertFalse(record["visual_review"]["satisfied"])
        self.assertEqual(record["image_delivery"]["path_registered"]["count"], 0)

    def test_auto_image_skips_unresolvable_paths(self):
        self.screenshot("home.png")
        with open(self.materials_path, "a", encoding="utf-8") as fh:
            fh.write("\n![a](screens/home.png)\n![b](screens/missing.png)\n")
        self.start()
        with self.channel() as calls:
            code, _out, _err = self.consult()
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        record = self.calls()[0]
        self.assertEqual(record["image_count"], 1)
        self.assertEqual(record["visual_review"]["auto_image"]["attached"], 1)
        self.assertIn("screens/missing.png",
                      record["visual_review"]["auto_image"]["skipped"])

    def test_auto_image_strips_markdown_wrapping(self):
        path = self.screenshot("home.png")
        with open(self.materials_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n真实帧：`{path}`\n")
        self.start()
        with self.channel() as calls:
            code, _out, _err = self.consult()
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        record = self.calls()[0]
        self.assertEqual(record["image_count"], 1)
        self.assertEqual(record["visual_review"]["auto_image"]["attached"], 1)
        self.assertEqual(record["visual_review"]["auto_image"]["skipped"], [])


if __name__ == "__main__":
    unittest.main()
