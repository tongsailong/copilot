#!/usr/bin/env python3
"""model-inference/v1：通用推理协议、身份、fallback、Schema、CLI 与安全边界。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import cognition_call as CC  # noqa: E402
import model_inference as MI  # noqa: E402


def request(**overrides) -> dict:
    base = {
        "protocol_version": MI.PROTOCOL_VERSION,
        "request_id": "req-00000001",
        "caller": "app-growth-engine",
        "task_type": "growth_probe",
        "instructions": "只根据输入回答。",
        "input": "合成输入：1+1 等于几？",
        "data_classification": "internal",
        "output_schema": {
            "type": "object",
            "required": ["answer"],
            "properties": {"answer": {"type": "string"}},
            "additionalProperties": False,
        },
    }
    base.update(overrides)
    return base


def channel(text: str = '{"answer":"2"}', model: str = CC.DEFAULT_MODEL,
            usage: dict | None = None) -> dict:
    return {
        "model": model,
        "status": "completed",
        "output": [{
            "type": "message", "status": "completed",
            "content": [{"type": "output_text", "text": text}],
        }],
        "usage": usage or {"input_tokens": 10, "output_tokens": 3,
                           "total_tokens": 13},
        "_http_status": 200,
        "_request_id": "upstream-request",
        "_trace_id": "upstream-trace",
    }


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, url, key, payload, timeout):
        self.calls.append({"url": url, "key": key, "payload": payload,
                           "timeout": timeout})
        if not self.responses:
            raise AssertionError("unexpected extra model call")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def overload() -> Exception:
    return CC.CognitionOverloadedError(
        "cognition_upstream_overloaded", "upstream overloaded",
        error_class=CC.UPSTREAM_OVERLOADED, http_status=502)


def timeout() -> Exception:
    return CC.CognitionTimeoutError(
        "cognition_timeout", "timeout", error_class=CC.CLIENT_TIMEOUT)


class ModelInferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.audit = os.path.join(self.dir, "model-inference.jsonl")
        self.env = mock.patch.dict(os.environ, {
            MI.CALLERS_ENV: "app-growth-engine",
            MI.CONCURRENCY_ENV: "2",
            "COPILOT_COGNITION_MODEL": "",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def infer(self, transport, **overrides):
        return MI.infer(request(**overrides), audit_log=self.audit,
                        transport=transport, api_key="test-key",
                        base_url="http://127.0.0.1:8317/v1")

    def audit_lines(self) -> list[dict]:
        with open(self.audit, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    # 1 成功响应契约
    def test_success_response_contract(self):
        channel_ = FakeTransport(channel())
        response = self.infer(channel_)
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["protocol_version"], MI.PROTOCOL_VERSION)
        self.assertEqual(response["request_id"], "req-00000001")
        self.assertTrue(response["invocation_id"].startswith("MI"))
        self.assertEqual(response["provider"], "codex")
        self.assertEqual(response["requested_model"], "gpt-6.2-sol")
        self.assertEqual(response["actual_model"], "gpt-6.2-sol")
        self.assertTrue(response["identity_verified"])
        self.assertFalse(response["fallback_used"])
        self.assertEqual(response["output"], {"answer": "2"})
        self.assertEqual(response["token_usage"]["total_tokens"], 13)
        self.assertTrue(response["phases"]["request_accepted"])
        self.assertTrue(response["phases"]["call_sent"])
        self.assertTrue(response["phases"]["model_returned"])
        self.assertTrue(response["phases"]["output_validated"])
        self.assertTrue(response["phases"]["success"])
        self.assertTrue(response["log_written"])
        self.assertEqual(len(response["request_digest"]), 64)
        expected = MI._digest({"answer": "2"})
        self.assertEqual(response["response_digest"], expected)

    # 2 默认模型不受认知环境变量影响
    def test_default_model_is_sol(self):
        os.environ["COPILOT_COGNITION_MODEL"] = "gpt-6.2-astra"
        channel_ = FakeTransport(channel())
        response = self.infer(channel_)
        self.assertEqual(response["requested_model"], "gpt-6.2-sol")
        self.assertEqual(channel_.calls[0]["payload"]["model"], "gpt-6.2-sol")

    # 3 显式选择已注册模型
    def test_explicit_registered_model(self):
        channel_ = FakeTransport(channel(model="gpt-6.2-astra"))
        response = self.infer(channel_, requested_model="gpt-6.2-astra")
        self.assertEqual(response["actual_model"], "gpt-6.2-astra")
        self.assertTrue(response["identity_verified"])

    # 4 未注册模型在发送前拒绝
    def test_unsupported_model_invalid_request(self):
        channel_ = FakeTransport()
        response = self.infer(channel_, requested_model="gpt-9.0-unknown")
        self.assertEqual(response["status"], "invalid_request")
        self.assertEqual(response["error"]["code"], "requested_model_unsupported")
        self.assertEqual(channel_.calls, [])

    # 5 严格身份不匹配
    def test_identity_mismatch_is_not_consumed(self):
        channel_ = FakeTransport(channel(model="gpt-6.2-astra"))
        response = self.infer(channel_)
        self.assertEqual(response["status"], "identity_mismatch")
        self.assertFalse(response["identity_verified"])
        self.assertIsNone(response["output"])
        self.assertEqual(len(channel_.calls), 1)

    # 6 缺少可信模型元数据
    def test_identity_unverified_when_model_missing(self):
        raw = channel()
        raw.pop("model")
        response = self.infer(FakeTransport(raw))
        self.assertEqual(response["status"], "identity_unverified")
        self.assertFalse(response["identity_verified"])
        self.assertIsNone(response["output"])

    # 7 严格模式禁止 fallback
    def test_strict_mode_never_falls_back(self):
        channel_ = FakeTransport(overload())
        response = self.infer(channel_)
        self.assertEqual(response["status"], "model_unavailable")
        self.assertFalse(response["fallback_used"])
        self.assertEqual(len(channel_.calls), 1)

    # 8 显式允许时 fallback 成功，不冒充主模型
    def test_permissive_fallback_success(self):
        channel_ = FakeTransport(overload(),
                                  channel(model="gpt-6.2-astra"))
        response = self.infer(
            channel_, request_id="req-00000002", require_exact_model=False)
        self.assertEqual(response["status"], "fallback_used")
        self.assertTrue(response["fallback_used"])
        self.assertEqual(response["requested_model"], "gpt-6.2-sol")
        self.assertEqual(response["actual_model"], "gpt-6.2-astra")
        self.assertTrue(response["identity_verified"])
        self.assertEqual(response["output"], {"answer": "2"})
        self.assertEqual(MI.exit_code(response), 6)
        self.assertEqual(len(channel_.calls), 2)

    # 9 fallback 也失败时如实记录
    def test_permissive_fallback_failure(self):
        channel_ = FakeTransport(overload(), timeout())
        response = self.infer(
            channel_, request_id="req-00000003", require_exact_model=False)
        self.assertEqual(response["status"], "timeout")
        self.assertTrue(response["fallback_used"])
        self.assertIsNone(response["output"])
        self.assertEqual(len(channel_.calls), 2)

    # 10 超时
    def test_timeout_status(self):
        response = self.infer(FakeTransport(timeout()))
        self.assertEqual(response["status"], "timeout")
        self.assertTrue(response["error"]["retryable"])
        self.assertFalse(response["phases"]["model_returned"])

    # 11 取消
    def test_cancelled_status(self):
        response = self.infer(FakeTransport(KeyboardInterrupt()))
        self.assertEqual(response["status"], "cancelled")
        self.assertEqual(MI.exit_code(response), 130)

    # 12 上游故障
    def test_upstream_failure_is_model_unavailable(self):
        exc = CC.CognitionUpstreamError(
            "cognition_upstream_error", "HTTP 503",
            error_class=CC.UPSTREAM_SERVER, http_status=503)
        response = self.infer(FakeTransport(exc))
        self.assertEqual(response["status"], "model_unavailable")
        self.assertEqual(response["error"]["http_status"], 503)

    # 13 非法 JSON 输出
    def test_output_not_json(self):
        response = self.infer(FakeTransport(channel("not-json")))
        self.assertEqual(response["status"], "output_invalid")
        self.assertEqual(response["error"]["code"], "output_not_json")
        self.assertIsNone(response["output"])

    # 14 Schema 不匹配
    def test_output_schema_mismatch(self):
        response = self.infer(FakeTransport(channel('{"answer":1}')))
        self.assertEqual(response["status"], "output_invalid")
        self.assertIn("$.answer", response["error"]["message"])
        self.assertNotIn("1", response["error"]["message"])

    # 15 无 Schema 时返回原始文本
    def test_without_schema_returns_text(self):
        response = self.infer(
            FakeTransport(channel("plain text")),
            request_id="req-00000004", output_schema=None)
        self.assertEqual(response["status"], "success")
        self.assertEqual(response["output"], "plain text")

    # 16–19 大小限制
    def test_instructions_too_large(self):
        response = self.infer(FakeTransport(),
                              instructions="x" * (MI.MAX_INSTRUCTIONS_CHARS + 1))
        self.assertEqual(response["status"], "invalid_request")
        self.assertEqual(response["error"]["code"], "field_too_large")

    def test_input_too_large(self):
        response = self.infer(FakeTransport(),
                              input="x" * (MI.MAX_INPUT_CHARS + 1))
        self.assertEqual(response["error"]["code"], "input_too_large")

    def test_schema_too_large(self):
        schema = {"type": "object",
                  "properties": {f"k{i}": {"type": "string"}
                                 for i in range(5000)}}
        response = self.infer(FakeTransport(),
                              request_id="req-00000005",
                              output_schema=schema)
        self.assertEqual(response["status"], "invalid_request")
        self.assertIn(response["error"]["code"],
                      ("schema_too_large", "schema_invalid"))

    def test_output_too_large(self):
        response = self.infer(
            FakeTransport(channel("x" * (MI.MAX_OUTPUT_BYTES + 1))),
            request_id="req-00000006", output_schema={"type": "string"})
        self.assertEqual(response["status"], "output_invalid")
        self.assertEqual(response["error"]["code"], "output_too_large")

    # 20 远程/任意 $ref 拒绝
    def test_ref_is_rejected(self):
        response = self.infer(
            FakeTransport(), request_id="req-00000007",
            output_schema={"type": "object",
                           "properties": {"a": {"$ref": "https://x/y"}}})
        self.assertEqual(response["status"], "invalid_request")
        self.assertEqual(response["error"]["code"], "schema_invalid")

    # 21 调用方未授权
    def test_caller_not_authorized(self):
        channel_ = FakeTransport()
        response = self.infer(channel_, request_id="req-00000008",
                              caller="unknown-system")
        self.assertEqual(response["status"], "caller_not_authorized")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(MI.exit_code(response), 2)

    # 22 日志不含原始输入/输出
    def test_audit_contains_only_metadata(self):
        response = self.infer(
            FakeTransport(channel('{"answer":"2"}')),
            request_id="req-00000009",
            instructions="SECRET-INSTRUCTION-ALPHA",
            input="SECRET-INPUT-BETA")
        self.assertEqual(response["status"], "success")
        lines = self.audit_lines()
        self.assertEqual(len(lines), 1)
        raw = json.dumps(lines[0], ensure_ascii=False)
        self.assertNotIn("SECRET-INSTRUCTION-ALPHA", raw)
        self.assertNotIn("SECRET-INPUT-BETA", raw)
        self.assertNotIn('"answer"', raw)
        self.assertIn("request_digest", lines[0])
        self.assertIn("response_digest", lines[0])
        self.assertIn("invoked_at", lines[0])

    # 23 request_id 冲突
    def test_request_id_conflict(self):
        first = self.infer(FakeTransport(channel()), request_id="req-00000010")
        self.assertEqual(first["status"], "success")
        second_channel = FakeTransport()
        second = self.infer(second_channel, request_id="req-00000010",
                            input="different input")
        self.assertEqual(second["status"], "invalid_request")
        self.assertEqual(second["error"]["code"], "request_id_conflict")
        self.assertEqual(second_channel.calls, [])

    # 24 相同请求重放：允许并标记 duplicate
    def test_duplicate_same_digest_is_marked(self):
        first = self.infer(FakeTransport(channel()), request_id="req-00000011")
        self.assertEqual(first["duplicate_request"], False)
        second = self.infer(FakeTransport(channel()), request_id="req-00000011")
        self.assertEqual(second["status"], "success")
        self.assertTrue(second["duplicate_request"])

    # 25 零工具、store=false、单轮
    def test_zero_tool_and_store_false(self):
        channel_ = FakeTransport(channel())
        self.infer(channel_)
        payload = channel_.calls[0]["payload"]
        self.assertIs(payload["store"], False)
        self.assertIs(payload["stream"], False)
        self.assertEqual(payload["tool_choice"], "none")
        self.assertNotIn("tools", payload)
        self.assertNotIn("functions", payload)
        self.assertEqual(payload["reasoning"]["effort"], "high")
        self.assertIn("input", payload)
        self.assertIn("instructions", payload)
        self.assertNotIn("temperature", payload)

    # 26 并发槽位
    def test_concurrency_limit(self):
        os.environ[MI.CONCURRENCY_ENV] = "1"
        channel_ = FakeTransport()
        with MI._slot(1):
            response = self.infer(channel_)
        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["error"]["code"], "concurrency_limit")
        self.assertEqual(channel_.calls, [])

    # 27 请求结构校验
    def test_missing_and_unknown_fields(self):
        missing = request()
        missing.pop("caller")
        self.assertEqual(MI.infer(missing, audit_log=self.audit)["error"]["code"],
                         "missing_field")
        unknown = request()
        unknown["unexpected"] = True
        self.assertEqual(MI.infer(unknown, audit_log=self.audit)["error"]["code"],
                         "unknown_field")
        bad_version = request(protocol_version="model-inference/v2")
        self.assertEqual(
            MI.infer(bad_version, audit_log=self.audit)["error"]["code"],
            "protocol_version_unsupported")

    # 28 请求/响应摘要
    def test_digests_are_stable_and_distinct(self):
        first = self.infer(FakeTransport(channel()), request_id="req-00000012")
        second = self.infer(FakeTransport(channel()), request_id="req-00000013")
        self.assertNotEqual(first["request_digest"], second["request_digest"])
        self.assertEqual(first["response_digest"], second["response_digest"])

    # 29 审计不可写时仍返回真实结果
    def test_audit_failure_does_not_hide_result(self):
        blocker = os.path.join(self.dir, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        response = MI.infer(
            request(request_id="req-00000014"),
            audit_log=os.path.join(blocker, "audit.jsonl"),
            transport=FakeTransport(channel()), api_key="test-key",
            base_url="http://127.0.0.1:8317/v1")
        self.assertEqual(response["status"], "success")
        self.assertFalse(response["log_written"])
        self.assertEqual(response["log_error"], "audit_write_failed")

    # 30 CLI：stdout 只有机器可解析 JSON
    def test_cli_invalid_request_is_machine_readable(self):
        env = dict(os.environ)
        env[MI.CALLERS_ENV] = "app-growth-engine"
        env[MI.AUDIT_ENV] = self.audit
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(
                os.path.dirname(HERE), "scripts", "copilot_dispatch.py"),
             "model", "infer", "--input", "-"],
            input="{not-json", text=True, capture_output=True, env=env,
            cwd=os.path.dirname(HERE))
        self.assertEqual(proc.returncode, 2)
        response = json.loads(proc.stdout)
        self.assertEqual(response["status"], "invalid_request")
        self.assertEqual(response["error"]["code"], "request_not_json")
        self.assertIn("model infer:", proc.stderr)

    def test_cli_help_lists_model_command(self):
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(
                os.path.dirname(HERE), "scripts", "copilot_dispatch.py"),
             "model", "infer", "--help"],
            text=True, capture_output=True, cwd=os.path.dirname(HERE))
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--input-file", proc.stdout)


if __name__ == "__main__":
    unittest.main()
