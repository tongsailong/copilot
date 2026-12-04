#!/usr/bin/env python3
"""model-inference/v1：通用推理协议、身份、fallback、Schema、CLI 与安全边界。"""
from __future__ import annotations

import contextlib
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
        # 发送前先落盘 prepared（未发送）、dispatched（已发送），最后才是终态行。
        self.assertEqual([row.get("status") for row in lines],
                         ["prepared", "dispatched", "success"])
        self.assertFalse(lines[0]["phases"]["call_sent"])
        self.assertTrue(lines[1]["phases"]["call_sent"])
        for row in lines:
            raw = json.dumps(row, ensure_ascii=False)
            self.assertNotIn("SECRET-INSTRUCTION-ALPHA", raw)
            self.assertNotIn("SECRET-INPUT-BETA", raw)
            self.assertNotIn('"answer"', raw)
        terminal = lines[-1]
        self.assertIn("request_digest", terminal)
        self.assertIn("response_digest", terminal)
        self.assertIn("invoked_at", terminal)
        self.assertTrue(terminal["intent_persisted"])
        self.assertFalse(terminal["idempotency_degraded"])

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

    # 24 相同请求重复：不重新调用模型，回放已校验结果
    def test_duplicate_same_digest_does_not_call_model(self):
        first = self.infer(FakeTransport(channel()), request_id="req-00000011")
        self.assertEqual(first["status"], "success")
        self.assertFalse(first["duplicate_request"])
        second_channel = FakeTransport()
        second = self.infer(second_channel, request_id="req-00000011")
        # 关键行为：命中幂等键后不得再发一次真实请求（不产生第二次费用）。
        self.assertEqual(second_channel.calls, [])
        self.assertEqual(second["status"], "duplicate")
        self.assertTrue(second["duplicate_request"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["replay_of"], first["invocation_id"])
        self.assertEqual(second["output"], {"answer": "2"})
        self.assertEqual(second["response_digest"], first["response_digest"])
        self.assertFalse(second["phases"]["call_sent"])
        self.assertFalse(second["phases"]["model_returned"])
        self.assertTrue(second["log_written"])
        self.assertEqual(MI.exit_code(second), 0)

    # 24b 回放关闭：仍不重复调用，但明确“拿不到原输出”
    def test_duplicate_without_replay_cache_does_not_call_model(self):
        self.infer(FakeTransport(channel()), request_id="req-00000012")
        # 删除结果缓存，保留审计：模拟“记录在、原输出不在”的场景。
        result_dir = os.path.join(os.path.dirname(self.audit),
                                  "model-inference-results")
        for name in os.listdir(result_dir):
            os.unlink(os.path.join(result_dir, name))
        second_channel = FakeTransport()
        second = self.infer(second_channel, request_id="req-00000012")
        self.assertEqual(second_channel.calls, [])
        self.assertEqual(second["status"], "duplicate")
        self.assertFalse(second["replayed"])
        self.assertIsNone(second["output"])
        self.assertEqual(second["error"]["code"],
                         "duplicate_result_unavailable")

    # 24c 结果未知：默认不再花钱重试，显式 allow_retry 才允许一次
    def test_unknown_outcome_requires_explicit_retry(self):
        first_channel = FakeTransport(timeout())
        first = self.infer(first_channel, request_id="req-00000013")
        self.assertEqual(first["status"], "timeout")
        self.assertEqual(len(first_channel.calls), 1)

        second_channel = FakeTransport()
        second = self.infer(second_channel, request_id="req-00000013")
        self.assertEqual(second_channel.calls, [])
        self.assertEqual(second["status"], "unknown_outcome")
        self.assertEqual(second["error"]["code"], "previous_outcome_unknown")
        self.assertEqual(second["previous"]["status"], "timeout")
        self.assertEqual(MI.exit_code(second), 7)

        retry_channel = FakeTransport(channel())
        retry = self.infer(retry_channel, request_id="req-00000013",
                           allow_retry=True)
        self.assertEqual(len(retry_channel.calls), 1)
        self.assertEqual(retry["status"], "success")
        self.assertEqual(retry["retry_of"], first["invocation_id"])

    # 24c-2 未发送的校验失败不得占住 request_id（真实事故回归，v9.22）
    def test_unsent_conflict_row_does_not_poison_retry(self):
        first_channel = FakeTransport(timeout())
        first = self.infer(first_channel, request_id="req-00000016")
        self.assertEqual(first["status"], "timeout")
        # 同 id 不同内容 → 冲突且未发送；审计仍保留这次失败事实
        conflict = self.infer(FakeTransport(), request_id="req-00000016",
                              input="different input")
        self.assertEqual(conflict["status"], "invalid_request")
        self.assertFalse(conflict["phases"]["call_sent"])
        # 回到正确内容 + 显式 allow_retry：不应被“未发送的失败行”挡住
        retry_channel = FakeTransport(channel())
        retry = self.infer(retry_channel, request_id="req-00000016",
                           allow_retry=True)
        self.assertEqual(retry["status"], "success")
        self.assertEqual(len(retry_channel.calls), 1)
        self.assertEqual(retry["retry_of"], first["invocation_id"])

    # 24c-3 旧审计行没有 phases 字段：仍按“已发送”保守处理
    def test_legacy_audit_row_without_phases_still_blocks(self):
        parsed = MI.parse_request(request(request_id="req-00000017"))
        with open(self.audit, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "invocation_id": "MIlegacy0001",
                "caller": "app-growth-engine",
                "request_id": "req-00000017",
                "request_digest": parsed["request_digest"],
                "status": "timeout",
            }) + "\n")
        channel_ = FakeTransport()
        result = self.infer(channel_, request_id="req-00000017")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(result["status"], "unknown_outcome")
        self.assertEqual(result["previous"]["invocation_id"], "MIlegacy0001")

    # 24c-4 崩溃窗口：只有 prepared（call_sent=false）→ 可证明未发送，允许发送
    def test_prepared_only_is_provably_not_sent(self):
        parsed = MI.parse_request(request(request_id="req-00000020"))
        with open(self.audit, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "invocation_id": "MIprepared01",
                "caller": "app-growth-engine",
                "request_id": "req-00000020",
                "request_digest": parsed["request_digest"],
                "status": "prepared",
                "intent_phase": "prepared",
                "phases": {"request_accepted": True, "call_sent": False},
            }) + "\n")
        channel_ = FakeTransport(channel())
        result = self.infer(channel_, request_id="req-00000020")
        self.assertEqual(len(channel_.calls), 1)
        self.assertEqual(result["status"], "success")

    # 24c-5 崩溃窗口：dispatched（已发送）但无终态 → unknown，不静默重发
    def test_dispatched_without_terminal_is_unknown(self):
        parsed = MI.parse_request(request(request_id="req-00000021"))
        with open(self.audit, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "invocation_id": "MIdispatch01",
                "caller": "app-growth-engine",
                "request_id": "req-00000021",
                "request_digest": parsed["request_digest"],
                "status": "dispatched",
                "intent_phase": "dispatched",
                "phases": {"request_accepted": True, "call_sent": True},
            }) + "\n")
        channel_ = FakeTransport()
        result = self.infer(channel_, request_id="req-00000021")
        # 上游可能已受理：不得静默再发一次（默认 unknown_outcome，exit 7）
        self.assertEqual(channel_.calls, [])
        self.assertEqual(result["status"], "unknown_outcome")
        self.assertEqual(result["error"]["code"], "previous_outcome_unknown")
        self.assertEqual(result["previous"]["status"], "dispatched")
        self.assertEqual(MI.exit_code(result), 7)

    # 24c-6 崩溃窗口：dispatched 但本机已有成功回放缓存 → 回放，不重发
    def test_dispatched_with_cache_is_replayed(self):
        first = self.infer(FakeTransport(channel()), request_id="req-00000022")
        self.assertEqual(first["status"], "success")
        # 模拟“发送成功并写了缓存，但终态审计行未落盘就崩溃”：只剩
        # prepared + dispatched。
        lines = self.audit_lines()
        kept = [row for row in lines if row.get("status") in
                ("prepared", "dispatched")]
        with open(self.audit, "w", encoding="utf-8") as handle:
            for row in kept:
                handle.write(json.dumps(row) + "\n")
        second_channel = FakeTransport()
        second = self.infer(second_channel, request_id="req-00000022")
        self.assertEqual(second_channel.calls, [])
        self.assertEqual(second["status"], "duplicate")
        self.assertTrue(second["replayed"])
        self.assertEqual(second["output"], {"answer": "2"})

    # 24c-7 审计历史不可读（路径是目录）→ 保护性停止，不发新请求
    def test_unreadable_audit_blocks_new_send(self):
        audit_dir = os.path.join(self.dir, "audit_as_dir")
        os.makedirs(audit_dir)
        channel_ = FakeTransport()
        result = MI.infer(
            request(request_id="req-00000023"), audit_log=audit_dir,
            transport=channel_, api_key="test-key",
            base_url="http://127.0.0.1:8317/v1")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(result["status"], "unknown_outcome")
        self.assertEqual(result["error"]["code"], "audit_unreadable")
        self.assertEqual(MI.exit_code(result), 7)

    # 24d allow_retry 不改变幂等摘要，旧记录仍可复用
    def test_allow_retry_is_not_part_of_digest(self):
        base = MI.parse_request(request(request_id="req-00000014"))
        retry = MI.parse_request(request(request_id="req-00000014",
                                         allow_retry=True))
        self.assertEqual(base["request_digest"], retry["request_digest"])

    # 24e 执行中：同一 request_id 已有进程持锁，不发第二次请求
    def test_in_flight_duplicate_is_not_sent(self):
        parsed = MI.parse_request(request(request_id="req-00000015"))
        key = MI._lock_key(parsed)
        lock_dir = os.path.join(os.path.dirname(self.audit), ".request-locks")
        os.makedirs(lock_dir, mode=0o700, exist_ok=True)
        handle = open(os.path.join(lock_dir, key + ".lock"), "a+",
                      encoding="utf-8")
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            transport = FakeTransport()
            response = self.infer(transport, request_id="req-00000015")
        finally:
            handle.close()
        self.assertEqual(transport.calls, [])
        self.assertEqual(response["status"], "in_flight")
        self.assertEqual(response["error"]["code"], "request_in_flight")
        self.assertEqual(MI.exit_code(response), 7)

    # 24e-2 执行中（跨进程）：另一个真实进程持锁时，本进程不得再发请求。
    # 同进程双句柄只能证明 flock 用法；这里的子进程才区分“跨进程接管”。
    def test_in_flight_is_detected_across_processes(self):
        parsed = MI.parse_request(request(request_id="req-00000016"))
        key = MI._lock_key(parsed)
        lock_dir = os.path.join(os.path.dirname(self.audit), ".request-locks")
        os.makedirs(lock_dir, mode=0o700, exist_ok=True)
        lock_path = os.path.join(lock_dir, key + ".lock")
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,sys,time;"
             "h=open(sys.argv[1],'a+');"
             "fcntl.flock(h.fileno(), fcntl.LOCK_EX|fcntl.LOCK_NB);"
             "print('locked', flush=True); time.sleep(30)",
             lock_path],
            stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "locked")
            transport = FakeTransport()
            response = self.infer(transport, request_id="req-00000016")
        finally:
            child.kill()
            child.wait(timeout=10)
        # 关键行为：另一个进程正在执行同一 request_id 时，不产生第二次真实调用。
        self.assertEqual(transport.calls, [])
        self.assertEqual(response["status"], "in_flight")
        self.assertFalse(response["phases"]["call_sent"])

    # 24e-3 锁域按逻辑请求（caller + request_id），不按含 digest 的缓存键：同 request_id、
    # 不同内容的并发请求也不得同时发送（SOL 反例）。持锁时另一 digest 也必须 in_flight。
    def test_different_digest_is_blocked_by_logical_request_lock(self):
        digest_a = MI.parse_request(request(request_id="req-00000017",
                                            input="合成输入 A"))
        digest_b = MI.parse_request(request(request_id="req-00000017",
                                            input="合成输入 B"))
        # 前提：两请求同 request_id 但 digest 不同，缓存键也不同
        self.assertNotEqual(digest_a["request_digest"], digest_b["request_digest"])
        self.assertNotEqual(MI._request_key(digest_a), MI._request_key(digest_b))
        # 但逻辑请求锁键相同
        self.assertEqual(MI._lock_key(digest_a), MI._lock_key(digest_b))
        key = MI._lock_key(digest_a)
        lock_dir = os.path.join(os.path.dirname(self.audit), ".request-locks")
        os.makedirs(lock_dir, mode=0o700, exist_ok=True)
        handle = open(os.path.join(lock_dir, key + ".lock"), "a+",
                      encoding="utf-8")
        try:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            transport = FakeTransport()
            # 用与持锁者不同的 digest 发起，仍必须被挡下、不发送
            response = self.infer(transport, request_id="req-00000017",
                                  input="合成输入 B")
        finally:
            handle.close()
        self.assertEqual(transport.calls, [])
        self.assertEqual(response["status"], "in_flight")
        self.assertFalse(response["phases"]["call_sent"])

    # 24f 调用方边界是声明式白名单，响应如实标注
    def test_caller_trust_is_declared_not_authenticated(self):
        response = self.infer(FakeTransport(channel()))
        trust = response["caller_trust"]
        self.assertEqual(trust["level"], "declared")
        self.assertFalse(trust["authenticated"])
        self.assertEqual(trust["allowlist_source"], "env")
        self.assertIn("不构成身份认证", trust["note"])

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

    # 29 审计不可写时 fail-closed：不发送、不产生结果
    def test_audit_write_failure_fails_closed_without_send(self):
        path = os.path.join(self.dir, "readonly-audit.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("")
        os.chmod(path, 0o400)
        self.addCleanup(os.chmod, path, 0o600)
        channel_ = FakeTransport(channel())
        response = MI.infer(
            request(request_id="req-00000014"), audit_log=path,
            transport=channel_, api_key="test-key",
            base_url="http://127.0.0.1:8317/v1")
        # 意图无法落盘就发送 → 崩溃后磁盘零记录、恢复时静默重复计费。
        self.assertEqual(channel_.calls, [])
        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["error"]["code"], "audit_write_failed")
        self.assertFalse(response["phases"]["call_sent"])
        self.assertEqual(MI.exit_code(response), MI.EXIT_CODES["failed"])

    # 29b 锁不可用（锁目录无法建立）→ fail-closed，不发送
    def test_lock_unavailable_fails_closed_without_send(self):
        blocker = os.path.join(self.dir, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        channel_ = FakeTransport(channel())
        response = MI.infer(
            request(request_id="req-00000018"),
            audit_log=os.path.join(blocker, "audit.jsonl"),
            transport=channel_, api_key="test-key",
            base_url="http://127.0.0.1:8317/v1")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["error"]["code"], "lock_unavailable")
        self.assertTrue(response["error"]["retryable"])

    # 29c 审计内容无法解码（非 OSError）→ 按不可读保护性停止
    def test_undecodable_audit_blocks_new_send(self):
        with open(self.audit, "wb") as handle:
            handle.write(b"\xff\xfe\x00bad\n")
        channel_ = FakeTransport()
        result = self.infer(channel_, request_id="req-00000019")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(result["status"], "unknown_outcome")
        self.assertEqual(result["error"]["code"], "audit_unreadable")
        self.assertEqual(MI.exit_code(result), 7)

    # 29d 意图记录形态：缺 call_sent 不能当成“未发送”
    def test_was_sent_is_conservative_without_call_sent(self):
        self.assertTrue(MI._was_sent({}))
        self.assertTrue(MI._was_sent({"phases": {}}))
        self.assertTrue(MI._was_sent({"phases": {"call_sent": True}}))
        self.assertFalse(MI._was_sent({"phases": {"call_sent": False}}))

    # 29e 回放必须保留 fallback 事实，不能把兜底结论伪装成主模型结果
    def test_replay_restores_fallback_used(self):
        first = self.infer(
            FakeTransport(overload(), channel(model="gpt-6.2-astra")),
            request_id="req-00000024", require_exact_model=False)
        self.assertEqual(first["status"], "fallback_used")
        self.assertTrue(first["fallback_used"])
        second_channel = FakeTransport()
        second = self.infer(second_channel, request_id="req-00000024",
                            require_exact_model=False)
        self.assertEqual(second_channel.calls, [])
        self.assertEqual(second["status"], "duplicate")
        self.assertTrue(second["replayed"])
        self.assertTrue(second["fallback_used"])
        self.assertEqual(second["actual_model"], "gpt-6.2-astra")

    # 29f 回放关闭时不写结果缓存（不制造用不上的本地副本）
    def test_replay_disabled_writes_no_cache(self):
        os.environ[MI.REPLAY_ENV] = "off"
        self.addCleanup(os.environ.pop, MI.REPLAY_ENV, None)
        response = self.infer(FakeTransport(channel()),
                              request_id="req-00000025")
        self.assertEqual(response["status"], "success")
        self.assertFalse(response["cache_written"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "model-inference-results")))

    # 29g 已发送调用的终态审计必须在释放请求锁之前落盘
    def test_terminal_record_written_before_lock_release(self):
        order = []
        original_lock = MI._request_lock
        original_append = MI._append_audit

        @contextlib.contextmanager
        def spy_lock(audit_log, key):
            with original_lock(audit_log, key) as acquired:
                try:
                    yield acquired
                finally:
                    order.append("lock-released")

        def spy_append(path, record):
            order.append("audit:" + str(record.get("status")))
            return original_append(path, record)

        with mock.patch.object(MI, "_request_lock", spy_lock), \
                mock.patch.object(MI, "_append_audit", spy_append):
            response = self.infer(FakeTransport(channel()),
                                  request_id="req-00000026")
        self.assertEqual(response["status"], "success")
        self.assertIn("audit:success", order)
        self.assertLess(order.index("audit:success"),
                        order.index("lock-released"))

    # 29h 无并发槽位时根本没发送：不得留下 prepared/dispatched 意图行
    def test_no_slot_leaves_no_dispatched_intent(self):
        with mock.patch.object(MI, "_max_concurrency", return_value=0):
            blocked = self.infer(FakeTransport(), request_id="req-00000027")
        self.assertEqual(blocked["status"], "failed")
        self.assertEqual(blocked["error"]["code"], "concurrency_limit")
        statuses = [r.get("status") for r in self.audit_lines()
                    if r.get("request_id") == "req-00000027"]
        self.assertNotIn("dispatched", statuses)
        self.assertNotIn("prepared", statuses)
        # 调用方修复后不必 allow_retry：同 request_id 直接重试就该真正发送，
        # 而不是被一条“已发送”的幽灵意图判成 unknown_outcome。
        retry_channel = FakeTransport(channel())
        retried = self.infer(retry_channel, request_id="req-00000027")
        self.assertEqual(len(retry_channel.calls), 1)
        self.assertEqual(retried["status"], "success")

    # 29i flock 的非竞争错误不是 in_flight：按锁不可用 fail-closed
    def test_lock_oserror_is_not_reported_as_in_flight(self):
        import fcntl
        channel_ = FakeTransport()
        with mock.patch.object(fcntl, "flock",
                               side_effect=OSError("lock failed")):
            response = self.infer(channel_, request_id="req-00000028")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["error"]["code"], "lock_unavailable")

    # 29j 锁被占用（BlockingIOError）才是 in_flight
    def test_lock_contention_is_in_flight(self):
        import fcntl
        with mock.patch.object(fcntl, "flock",
                               side_effect=BlockingIOError()):
            response = self.infer(FakeTransport(), request_id="req-00000029")
        self.assertEqual(response["status"], "in_flight")
        self.assertEqual(response["error"]["code"], "request_in_flight")

    # 29k 审计含损坏行：可能正是被截断的 dispatched/终态，不能跳过当无历史
    def test_corrupt_audit_line_blocks_new_send(self):
        with open(self.audit, "w", encoding="utf-8") as handle:
            handle.write('{"caller": "app-growth-engine", "request_id": "req-\n')
        channel_ = FakeTransport()
        result = self.infer(channel_, request_id="req-00000030")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(result["status"], "unknown_outcome")
        self.assertEqual(result["error"]["code"], "audit_unreadable")

    # 29l 畸形 call_sent（null）不能当“可证明未发送”
    def test_null_call_sent_is_treated_as_sent(self):
        normalized = MI.parse_request(request(request_id="req-00000031"))
        MI._append_audit(self.audit, {
            "invocation_id": "MIdeadbeef",
            "caller": normalized["caller"],
            "request_id": normalized["request_id"],
            "request_digest": normalized["request_digest"],
            "status": "dispatched",
            "phases": {"call_sent": None},
        })
        result = self.infer(FakeTransport(), request_id="req-00000031")
        self.assertEqual(result["status"], "unknown_outcome")
        self.assertFalse(result["phases"]["call_sent"])

    # 29m 回放缓存按审计文件命名空间隔离（日志轮转/换 --audit-log）
    def test_replay_cache_is_namespaced_by_audit_path(self):
        response = self.infer(FakeTransport(channel()),
                              request_id="req-00000032")
        self.assertTrue(response["cache_written"])
        key = MI._request_key(
            MI.parse_request(request(request_id="req-00000032")))
        rotated = os.path.join(self.dir, "rotated-audit.jsonl")
        self.assertIsNotNone(MI._read_cached_result(self.audit, key))
        self.assertIsNone(MI._read_cached_result(rotated, key))

    # 29n 回放必须由产生结果的那次发送回放，不能认给同键的其他调用
    def test_replay_requires_producing_invocation(self):
        first = self.infer(FakeTransport(channel()),
                           request_id="req-00000033")
        normalized = MI.parse_request(request(request_id="req-00000033"))
        MI._append_audit(self.audit, {
            "invocation_id": "MIfabricated",
            "caller": normalized["caller"],
            "request_id": normalized["request_id"],
            "request_digest": normalized["request_digest"],
            "status": "success",
            "response_digest": first["response_digest"],
            "phases": {"call_sent": True},
        })
        channel_ = FakeTransport()
        second = self.infer(channel_, request_id="req-00000033")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(second["status"], "duplicate")
        self.assertFalse(second["replayed"])
        self.assertEqual(second["error"]["code"],
                         "duplicate_result_unavailable")

    # 29o 缓存输出被改写：摘要重算不符就不回放
    def test_tampered_replay_cache_is_not_served(self):
        self.infer(FakeTransport(channel()), request_id="req-00000034")
        key = MI._request_key(
            MI.parse_request(request(request_id="req-00000034")))
        path = os.path.join(self.dir, "model-inference-results",
                            key + ".json")
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        payload["output"] = {"answer": "3"}
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        channel_ = FakeTransport()
        second = self.infer(channel_, request_id="req-00000034")
        self.assertEqual(channel_.calls, [])
        self.assertEqual(second["status"], "duplicate")
        self.assertFalse(second["replayed"])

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
