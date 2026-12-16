#!/usr/bin/env python3
"""Copilot copilot_verification module (V13.0.0 refactor)."""
from __future__ import annotations

import hashlib
import os
import re
from copilot_common import _context_text, _sha256_json, _sha256_text, _text
from copilot_policy import CALL_MODES, CONSULT_SCHEMA, SUPPORTED_MODELS, CognitionError, CognitionUsageError, EFFORT_CHANGE_VERSION, LEGACY_REASONING_EFFORT, REASONING_MODE, REVIEW_CONTEXT_SCHEMA, VERDICTS, _version_tuple, authorized_model_identity, failure_route_problems, normalize_mode, normalize_verdict, primary_model_problems, record_expected_effort, route_derived_problems
from copilot_provenance import (DISTRIBUTION_SCRIPTS,
                               RUNTIME_MANIFEST_SCHEMA, RUNTIME_SOURCES,
                               manifest_digest)
from copilot_inputs import apply_criteria_ownership, criteria_identity
from copilot_outputs import CONSULT_FLEXIBLE_SINCE, CONSULT_LIST_FIELDS, CONSULT_PROBLEM_TYPES, CONSULT_TEXT_FIELDS, CONSULT_V5_LIST_FIELDS, CONSULT_V5_TEXT_FIELDS, GENERAL_CONSULT_TYPE, LEGACY_CONSULT_TYPE, _current_needs_comparison, _needs_comparison_for, parse_consult_output, parse_review_output
from copilot_request import CONSULT_FEEDBACK_BINDING_SCHEMA, GOAL_HISTORY_SOURCES, GOAL_SOURCE_REF_KEYS, PRIOR_CONSULT_FIELDS, _goal_history_copy, _goal_increment_history_copy, _goal_source_ref_copy, feedback_binding_digest, request_key_from_inputs
from copilot_review_context import CONSULT_PRIOR_REVIEW_SCHEMA, LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS, consult_prior_review_digest, review_context_digest, validate_consult_prior_review

def extract_prior_consult(record: object) -> dict:
    """把一条父 CONSULT 记录压缩成可关联的最小摘要；无效记录直接拒绝。

    V13.0.0 起父记录必须通过统一记录核验与完整原文重放（含版本化主/备身份、
    请求指纹、字段与回复原文一致性、运行来源），不再只看身份字段摘要。只接受
    可消费的 CONSULT（含已授权的备用接管）；历史合法记录按版本兼容。
    """
    if not isinstance(record, dict):
        raise CognitionUsageError("cognition_prior_consult_invalid",
                                  "父记录不是 JSON 对象，未发送请求。")
    try:
        record_mode = normalize_mode(str(record.get("mode") or ""))
    except CognitionError:
        record_mode = ""
    if record_mode != "CONSULT":
        raise CognitionUsageError(
            "cognition_prior_consult_invalid",
            "父记录不是 CONSULT；执行反馈只关联咨询记录，不冒充 FINAL REVIEW。")
    decision = decide_record_use(record, "consult_parent")
    if not decision.get("allowed"):
        reasons = "、".join(str(item) for item in
                            (decision.get("reasons") or [])[:4])
        problems = ", ".join(str(item) for item in
                             (decision.get("problems") or [])[:4])
        raise CognitionUsageError(
            "cognition_prior_consult_invalid",
            "父记录未通过完整核验或原文重放（"
            + (reasons or problems or "记录无效")
            + "）；不能作为本轮认知起点，未发送请求。")
    requested = _text(record.get("requested_model"))
    actual = _text(record.get("actual_model"))
    request_key = _text(record.get("request_key"))
    reply_sha = _text(record.get("reply_sha256"))
    prior = {
        "request_key": request_key,
        "reply_sha256": reply_sha,
        "actual_model": actual or requested,
        "copilot_version": _text(record.get("copilot_version")),
    }
    # 记录核验已从 reply_text 重放并逐字段确认下列字段与原文一致；只读取已核验字段。
    for key in PRIOR_CONSULT_FIELDS:
        value = record.get(key)
        if value:
            prior[key] = value
    goal_context = (_context_text(record.get("goal_context"), 1200)
                    or _context_text(record.get("context_text"), 1200))
    if goal_context:
        prior["goal_context"] = goal_context
    goal_source = _text(record.get("goal_context_source"))
    if goal_source:
        prior["goal_context_source"] = goal_source
    if isinstance(record.get("goal_context_history"), list) and \
            record.get("goal_context_history"):
        prior["goal_context_history"] = _goal_history_copy(
            record.get("goal_context_history"))
    goal_increment = _context_text(record.get("goal_increment"), 1200)
    if goal_increment:
        prior["goal_increment"] = goal_increment
    if isinstance(record.get("goal_increment_history"), list) and \
            record.get("goal_increment_history"):
        prior["goal_increment_history"] = _goal_increment_history_copy(
            record.get("goal_increment_history"))
    if "goal_increment" in prior or "goal_increment_history" in prior:
        prior["goal_increment_pending"] = True
    question_excerpt = _context_text(record.get("question_text"), 600)
    if question_excerpt:
        prior["question_excerpt"] = question_excerpt
    if "assessment" not in prior and record.get("judgment"):
        prior["assessment"] = record.get("judgment")
    if "next_actions" not in prior and record.get("next_steps"):
        prior["next_actions"] = record.get("next_steps")
    return prior


RECORD_FIELDS = ("schema_version", "mode", "requested_model", "actual_model",
                 "fallback_used", "reply_sha256", "reply_text")
def _record_is_typed(record: dict) -> bool:
    """记录是否属于类型化契约（v11.3.0 起）。

    不能只看 ``problem_type``：新记录被截断时该字段也会丢。版本 ≥ 11.3.0 或请求
    指纹里带类型，都说明它本应带可核对原文；真正的历史记录（11.2.x）没有这些
    字段，仍按存储值重放。
    """
    if _version_tuple(record.get("copilot_version"))[:2] >= (11, 3):
        return True
    if record.get("problem_type"):
        return True
    inputs = record.get("request_inputs")
    return isinstance(inputs, dict) and bool(inputs.get("problem_type"))
CONSULT_USE_PURPOSES = ("consult_output", "consult_cache",
                        "consult_parent", "consult_partial")
REVIEW_USE_PURPOSES = ("review_output", "review_cache", "review_parent")
FAILURE_USE_PURPOSES = ("failure_audit",)
USE_PURPOSES = (*CONSULT_USE_PURPOSES, *REVIEW_USE_PURPOSES,
                *FAILURE_USE_PURPOSES, "verify")


def _consult_validity_parts(record: dict, base_problems: list[str]) -> dict:
    """从记录事实与既有核验问题计算 CONSULT 正式可消费性。"""
    problems: list[str] = []
    reasons: list[str] = []
    mode = str(record.get("mode") or "").strip().upper()
    if mode and mode != "CONSULT":
        problems.append(f"mode-not-consult:{mode}")
        reasons.append("模式不是 CONSULT")
    if record.get("ok") is False:
        problems.append("call-failed")
        reasons.append("调用失败")
    version = _version_tuple(record.get("copilot_version"))
    requested = _text(record.get("requested_model"))
    actual = _text(record.get("actual_model"))
    fallback_value = record.get("fallback_used")
    new_contract = (
        (version and version >= (11, 14, 0))
        or ("response_valid" in record and not version))
    attempts = record.get("attempts") if isinstance(
        record.get("attempts"), list) else None
    authorized = False
    if new_contract:
        if "identity_valid" not in record:
            problems.append("identity-validity-missing")
            reasons.append("身份有效性缺失")
        elif record.get("identity_valid") is not True:
            problems.append("identity-invalid")
            reasons.append("模型身份不符")
        if "response_valid" not in record:
            problems.append("response-validity-missing")
            reasons.append("响应有效性缺失")
        elif record.get("response_valid") is not True:
            problems.append("response-invalid")
            reasons.append("响应无效")
        authorized, identity_problems = authorized_model_identity(
            requested, actual, fallback_value, attempts,
            record_version=record.get("copilot_version"))
        if not authorized:
            problems.extend(identity_problems or ["identity-not-authorized"])
            reasons.append("模型身份或授权备用校验失败")
        if fallback_value is True and not (
                authorized
                and record.get("identity_valid") is True
                and record.get("response_valid") is True):
            problems.append("fallback-not-authorized")
            reasons.append("未授权备用接管")
        identity_ok = bool(authorized and record.get("identity_valid") is True)
        response_ok = record.get("response_valid") is True
    else:
        fallback_forbidden = fallback_value is not False
        if fallback_forbidden:
            problems.append("legacy-fallback-not-allowed")
            reasons.append("历史契约不允许备用接管")
        if not requested or not actual or requested != actual:
            problems.append("model-identity-mismatch")
            reasons.append("模型身份不符")
        if "identity_valid" in record and record.get("identity_valid") is not True:
            problems.append("identity-invalid")
            reasons.append("模型身份不符")
        if "response_valid" in record and record.get("response_valid") is not True:
            problems.append("response-invalid")
            reasons.append("响应无效")
        if record.get("fallback_used") is True:
            if "未授权备用接管" not in reasons:
                problems.append("fallback-not-authorized")
                reasons.append("未授权备用接管")
        identity_ok = bool(not fallback_forbidden and requested
                           and requested == actual
                           and record.get("identity_valid") is not False)
        response_ok = record.get("response_valid") is not False
    binding = [str(item) for item in record.get("binding_problems") or []
               if str(item)]
    if binding:
        problems.extend(f"binding:{item}" for item in binding)
        reasons.append("绑定问题:" + ",".join(binding[:3]))
    if record.get("candidate_drift"):
        problems.append("candidate-drift")
        reasons.append("候选漂移")
    if not isinstance(record.get("request_key"), str) or not \
            str(record.get("request_key") or "").strip():
        if "request-key-missing" not in problems:
            problems.append("request-key-missing")
            reasons.append("缺少请求身份 request_key")
    if not isinstance(record.get("reply_sha256"), str) or not \
            str(record.get("reply_sha256") or "").strip():
        if "reply-sha256-missing" not in problems:
            problems.append("reply-sha256-missing")
            reasons.append("缺少回复摘要 reply_sha256")
    reply_text_value = record.get("reply_text")
    if not isinstance(reply_text_value, str) or not reply_text_value.strip():
        if "reply-text-missing" not in problems:
            problems.append("reply-text-missing")
            reasons.append("缺少原始回复 reply_text")
    for item in base_problems:
        if item not in problems:
            problems.append(item)
    if base_problems:
        reasons.append("记录核验未通过：" + ",".join(base_problems[:3]))
    valid = bool(identity_ok and response_ok and not problems)
    if not valid and not reasons:
        reasons.append("未通过有效性校验")
    return {
        "valid": valid,
        "reasons": reasons,
        "problems": problems,
        "authorized_fallback_success": bool(
            valid and fallback_value is True and authorized
            and record.get("identity_valid") is True
            and record.get("response_valid") is True),
    }


def failure_evidence_problems(record: object, *,
                              candidate: dict | None = None,
                              materials: str | None = None) -> list[str]:
    """核验失败记录的证据完整性（与成功结果核验分流，永不产生正式结论）。

    失败记录（ok=false）不是可消费的 CONSULT/REVIEW 结果；这里只回答“它是否
    如实、完整地记录了失败事实”：模式/请求模型/错误、尝试链与回退策略推导、
    记录级派生字段、已收到原文摘要、模型身份块，以及不得携带 verdict/ruling_valid
    等正式结论字段。零成功链是合法的失败链，不套用成功终止约束。
    """
    if not isinstance(record, dict):
        return ["record-not-object"]
    problems: list[str] = []
    if record.get("ok") is not False:
        problems.append("failure-ok-invalid")
    mode = str(record.get("mode") or "").strip().upper()
    if mode not in CALL_MODES:
        problems.append(f"mode-invalid:{mode or '(missing)'}")
    for key in ("verdict", "ruling_valid"):
        if key in record:
            problems.append(f"failure-conclusion-forbidden:{key}")
    requested = _text(record.get("requested_model"))
    if not requested:
        problems.append("failure-requested-model-missing")
    elif requested not in SUPPORTED_MODELS:
        problems.append("failure-requested-model-unsupported")
    actual = record.get("actual_model")
    if not isinstance(actual, str):
        problems.append("failure-actual-model-invalid")
    if (not isinstance(record.get("error"), str)
            or not _text(record.get("error"))):
        problems.append("failure-error-missing")
    if not isinstance(record.get("error_class"), str):
        problems.append("failure-error-class-invalid")
    version = _version_tuple(record.get("copilot_version"))
    if version >= (13, 0, 0):
        if record.get("response_valid") is not False:
            problems.append("failure-response-flag-invalid")
        identity = record.get("model_identity")
        if not isinstance(identity, dict):
            problems.append("failure-model-identity-missing")
    identity = record.get("model_identity")
    if identity is not None:
        if not isinstance(identity, dict):
            problems.append("failure-model-identity-invalid")
        else:
            expected_identity = {
                "requested_model": record.get("requested_model"),
                "actual_model": record.get("actual_model"),
                "fallback_used": record.get("fallback_used"),
                "response_valid": record.get("response_valid"),
                "reply_sha256": str(record.get("reply_sha256") or ""),
            }
            for key, expected in expected_identity.items():
                if key in identity and identity.get(key) != expected:
                    problems.append(
                        f"failure-model-identity-mismatch:{key}")
    reply_text = record.get("reply_text")
    if reply_text is not None:
        if not isinstance(reply_text, str):
            problems.append("failure-reply-text-invalid")
        elif reply_text:
            digest = hashlib.sha256(reply_text.encode("utf-8")).hexdigest()
            if digest != str(record.get("reply_sha256") or ""):
                problems.append("failure-reply-digest-mismatch")
        elif str(record.get("reply_sha256") or ""):
            problems.append("failure-reply-text-missing")
    elif str(record.get("reply_sha256") or ""):
        problems.append("failure-reply-text-missing")
    attempts = record.get("attempts")
    attempts_rows = attempts if isinstance(attempts, list) else None
    if attempts_rows is None:
        problems.append("attempts-row-invalid")
    else:
        problems.extend(failure_route_problems(
            record, requested, attempts_rows))
    materials_sha = record.get("materials_sha256")
    if materials_sha is not None and not re.fullmatch(
            r"[0-9a-f]{64}", str(materials_sha or "")):
        problems.append("failure-materials-sha256-invalid")
    candidate_sha = record.get("candidate_sha256")
    if candidate_sha not in (None, "") and not re.fullmatch(
            r"[0-9a-f]{64}", str(candidate_sha)):
        problems.append("failure-candidate-sha256-invalid")
    if candidate is not None:
        if str(record.get("candidate_sha256") or "") != str(
                candidate.get("candidate_sha256") or ""):
            problems.append("candidate-changed")
    if materials is not None:
        if str(record.get("materials_sha256") or "") != \
                hashlib.sha256(materials.encode("utf-8")).hexdigest():
            problems.append("materials-changed")
    return problems


def verify_failure_record(record: object, *,
                          candidate: dict | None = None,
                          materials: str | None = None) -> dict:
    """失败记录审计入口：核验失败证据完整性，不授予正式消费资格。"""
    problems = failure_evidence_problems(
        record, candidate=candidate, materials=materials)
    mode = ""
    if isinstance(record, dict):
        try:
            mode = normalize_mode(str(record.get("mode") or ""))
        except CognitionError:
            mode = str(record.get("mode") or "").strip().upper()
    return {
        "mode": mode,
        "ok": (record.get("ok") if isinstance(record, dict) else None),
        "failure_evidence_valid": not problems,
        "problems": problems,
    }


def verify_record(record: object, *, candidate: dict | None = None,
                  materials: str | None = None) -> dict:
    """统一记录核验（纯函数）：一次产出结构/重放/绑定/路由/消费事实。

    `problems` 是记录自身的核验问题（含候选/材料漂移，如果提供了现场）；
    `consult_valid` 与 `review_ruling_valid` 分别给出两种模式的正式可用性；
    `decide_record_use` 再按用途（输出、复用、父继承、partial、verify）裁决，
    不让所有路径各自拼装判断。
    """
    if not isinstance(record, dict):
        return {
            "mode": "",
            "problems": ["record-not-object"],
            "failure_evidence_valid": False,
            "failure_problems": ["record-not-object"],
            "consult_valid": False,
            "consult_reasons": ["记录不是对象"],
            "consult_problems": ["record-not-object"],
            "authorized_fallback_success": False,
            "review_ruling_valid": False,
        }
    if record.get("ok") is False:
        failure_problems = failure_evidence_problems(
            record, candidate=candidate, materials=materials)
        try:
            mode = normalize_mode(str(record.get("mode") or ""))
        except CognitionError:
            mode = str(record.get("mode") or "").strip().upper()
        return {
            "mode": mode,
            "problems": ["call-failed", *failure_problems],
            "failure_evidence_valid": not failure_problems,
            "failure_problems": failure_problems,
            "consult_valid": False,
            "consult_reasons": ["调用失败"],
            "consult_problems": ["call-failed"],
            "authorized_fallback_success": False,
            "review_ruling_valid": False,
        }
    full_problems = record_problem(record, candidate=candidate,
                                   materials=materials)
    base_problems = [item for item in full_problems
                     if item not in ("candidate-changed", "materials-changed")]
    try:
        mode = normalize_mode(str(record.get("mode") or ""))
    except CognitionError:
        mode = str(record.get("mode") or "").strip().upper()
    consult = _consult_validity_parts(record, base_problems)
    verdict = normalize_verdict(record.get("verdict"))
    review_valid = bool(
        mode == "REVIEW" and not full_problems and verdict in VERDICTS
        and record.get("ruling_valid") is True)
    return {
        "mode": mode,
        "problems": full_problems,
        "failure_evidence_valid": False,
        "failure_problems": [],
        "consult_valid": bool(mode == "CONSULT" and consult["valid"]),
        "consult_reasons": consult["reasons"],
        "consult_problems": consult["problems"],
        "authorized_fallback_success": bool(consult["authorized_fallback_success"]),
        "review_ruling_valid": review_valid,
    }


def decide_record_use(record: object, purpose: str, *,
                      candidate: dict | None = None,
                      materials: str | None = None) -> dict:
    """按用途统一裁决记录能否使用；返回 allowed/reasons/problems/facts。"""
    if purpose not in USE_PURPOSES:
        return {"allowed": False, "purpose": purpose,
                "reasons": ["未知使用用途"], "problems": ["use-purpose-invalid"],
                "facts": {}}
    facts = verify_record(record, candidate=candidate, materials=materials)
    problems = list(facts["problems"])
    reasons: list[str] = []
    if purpose in FAILURE_USE_PURPOSES:
        if not isinstance(record, dict) or record.get("ok") is not False:
            return {"allowed": False, "purpose": purpose,
                    "reasons": ["不是失败记录，不能按失败证据审计"],
                    "problems": ["not-a-failure-record"], "facts": facts}
        failure_problems = list(facts.get("failure_problems") or [])
        allowed = bool(facts.get("failure_evidence_valid")
                       and not failure_problems)
        if not allowed:
            reasons = [f"失败证据核验未通过：{', '.join(failure_problems[:3])}"] \
                if failure_problems else ["失败证据无效"]
        return {"allowed": allowed, "purpose": purpose,
                "reasons": reasons, "problems": failure_problems,
                "facts": facts}
    if purpose in CONSULT_USE_PURPOSES:
        allowed = bool(facts["consult_valid"] and not facts["problems"])
        if not allowed:
            # 保留完整记录核验问题（含现场 candidate/materials 漂移），再合并
            # CONSULT 自身的有效性问题；不能因用 consult_problems 覆盖而丢失现场
            # 漂移诊断，同时保持“记录自身有效”与“当前现场可用”两个事实分离。
            merged = list(problems)
            for item in facts["consult_problems"]:
                if item not in merged:
                    merged.append(item)
            problems = merged
            reasons = list(facts["consult_reasons"])
            if "candidate-changed" in problems and not any(
                    "候选" in str(item) for item in reasons):
                reasons.append("候选现场已变化")
            if "materials-changed" in problems and not any(
                    "材料" in str(item) for item in reasons):
                reasons.append("材料现场已变化")
            if "candidate-drift" in problems and not any(
                    "候选" in str(item) for item in reasons):
                reasons.append("候选发生漂移")
            if problems and not reasons:
                reasons.append("记录核验未通过："
                               + ",".join(problems[:3]))
    elif purpose in REVIEW_USE_PURPOSES:
        allowed = bool(facts["review_ruling_valid"] and not facts["problems"])
        if not allowed:
            reasons = [f"记录核验未通过：{', '.join(problems[:3])}"] \
                if problems else ["REVIEW 记录无有效裁定"]
    else:  # verify
        allowed = not facts["problems"]
        reasons = [f"记录核验未通过：{', '.join(problems[:3])}"] if problems else []
    return {"allowed": bool(allowed), "purpose": purpose,
            "reasons": reasons, "problems": problems, "facts": facts}


def consult_result_validity(record: object) -> dict:
    """CONSULT 正式可消费性（兼容入口；直接委托 decide_record_use）。"""
    decision = decide_record_use(record, "consult_output")
    facts = decision.get("facts") or {}
    return {
        "valid": bool(decision.get("allowed")),
        "reasons": list(decision.get("reasons") or []),
        "problems": list(decision.get("problems") or []),
        "authorized_fallback_success": bool(
            facts.get("authorized_fallback_success")),
    }



def _identity_route_problems(record: dict, requested: str, actual: str,
                             attempts_rows: list | None, new_validity: bool,
                             record_version: tuple) -> tuple[list[str], bool]:
    """模型身份/回退派生/尝试链问题与 identity_authorized。"""
    problems: list[str] = []
    identity_authorized = False
    if "fallback_used" not in record:
        problems.append("fallback-flag-missing")
        fallback_value = None
    else:
        fallback_value = record.get("fallback_used")
        if not isinstance(fallback_value, bool):
            problems.append("fallback-flag-invalid")
    if new_validity:
        if not requested or not actual:
            problems.append("model-identity-missing")
        elif isinstance(fallback_value, bool):
            identity_authorized, identity_problems = authorized_model_identity(
                requested, actual, fallback_value, attempts_rows,
                record_version=record.get("copilot_version"))
            problems.extend(identity_problems)
    else:
        if not requested or not actual:
            problems.append("model-identity-missing")
        elif requested != actual:
            problems.append(f"model-identity-mismatch:{requested}!={actual}")
        # 旧口径：fallback 必须是显式布尔 false。
        if "fallback_used" in record and record.get("fallback_used") is not False:
            problems.append("fallback-used:not-a-primary-model-result")
        identity_authorized = bool(
            requested and requested == actual
            and record.get("fallback_used") is False)
    problems.extend(primary_model_problems(record, requested))
    problems.extend(route_derived_problems(
        record, requested, actual, fallback_value, attempts_rows))
    return problems, identity_authorized


def _runtime_provenance_problems(record: dict) -> list[str]:
    """record_problem 分段：_runtime_provenance_problems。"""
    problems: list[str] = []
    # O10/V13：运行来源（历史记录没有这些字段仍可复核；有字段则必须合法）。
    if "runtime_source" in record or "runtime_script_sha256" in record:
        runtime_source = str(record.get("runtime_source") or "")
        runtime_sha = str(record.get("runtime_script_sha256") or "")
        if runtime_source not in RUNTIME_SOURCES:
            problems.append(f"runtime-source-invalid:{runtime_source or '(missing)'}")
        if not re.fullmatch(r"[0-9a-f]{64}", runtime_sha):
            problems.append("runtime-script-sha256-invalid")
        if "runtime_script" in record:
            script_name = str(record.get("runtime_script") or "")
            if not script_name or os.path.basename(script_name) != script_name:
                problems.append("runtime-script-name-invalid")
    modules_present = ("runtime_modules" in record
                       or "runtime_modules_sha256" in record)
    if modules_present:
        modules = record.get("runtime_modules")
        modules_sha = str(record.get("runtime_modules_sha256") or "")
        if (not isinstance(modules, dict) or not modules
                or any(not isinstance(name, str)
                       or not re.fullmatch(r"[A-Za-z0-9_]+\.py", name)
                       or not re.fullmatch(r"[0-9a-f]{64}", str(value or ""))
                       for name, value in modules.items())
                or set(modules) != set(DISTRIBUTION_SCRIPTS)):
            problems.append("runtime-modules-invalid")
        else:
            if not re.fullmatch(r"[0-9a-f]{64}", modules_sha) or \
                    modules_sha != manifest_digest(modules):
                problems.append("runtime-modules-digest-mismatch")
            script_name = str(record.get("runtime_script") or "")
            if script_name:
                if script_name not in modules:
                    problems.append("runtime-entry-not-in-modules")
                elif str(modules.get(script_name) or "") != \
                        str(record.get("runtime_script_sha256") or ""):
                    problems.append("runtime-entry-sha-mismatch")
        if "runtime_manifest_schema" in record and \
                str(record.get("runtime_manifest_schema") or "") != \
                RUNTIME_MANIFEST_SCHEMA:
            problems.append("runtime-manifest-schema-invalid")
        if "runtime_modules_stable" in record and \
                record.get("runtime_modules_stable") is not True:
            problems.append("runtime-manifest-unstable")
    version_for_runtime = _version_tuple(record.get("copilot_version"))
    if version_for_runtime >= (13, 0, 0):
        if not modules_present:
            problems.append("runtime-modules-missing")
        if str(record.get("runtime_manifest_schema") or "") != \
                RUNTIME_MANIFEST_SCHEMA:
            if "runtime-manifest-schema-invalid" not in problems:
                problems.append("runtime-manifest-schema-invalid")
        if (not str(record.get("runtime_source") or "")
                or record.get("runtime_source") not in RUNTIME_SOURCES):
            if "runtime-source-missing-or-invalid" not in problems:
                problems.append("runtime-source-missing-or-invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", str(
                record.get("runtime_script_sha256") or "")):
            if "runtime-script-sha256-invalid" not in problems:
                problems.append("runtime-script-sha256-invalid")
        script_name_v13 = str(record.get("runtime_script") or "")
        if (not script_name_v13
                or os.path.basename(script_name_v13) != script_name_v13):
            if "runtime-script-name-invalid" not in problems:
                problems.append("runtime-script-name-invalid")
        elif script_name_v13:
            modules_map = (record.get("runtime_modules")
                           if isinstance(record.get("runtime_modules"), dict)
                           else {})
            if script_name_v13 not in modules_map:
                if "runtime-entry-not-in-modules" not in problems:
                    problems.append("runtime-entry-not-in-modules")
            elif str(modules_map.get(script_name_v13) or "") != str(
                    record.get("runtime_script_sha256") or ""):
                if "runtime-entry-sha-mismatch" not in problems:
                    problems.append("runtime-entry-sha-mismatch")
        if record.get("runtime_modules_stable") is not True:
            if "runtime-manifest-unstable" not in problems:
                problems.append("runtime-manifest-unstable")
        if record.get("runtime_module_origins_ok") is not True:
            problems.append("runtime-module-origins-unverified")
    # 新记录带中性 `model_identity`；它可以被核对但不能自说自话。历史记录的
    # `sol_identity` 只按旧名读取，不因字段名变化被判无效。
    identity = record.get("model_identity")
    if identity is not None:
        if not isinstance(identity, dict):
            problems.append("model-identity-field-invalid")
        else:
            for key in ("requested_model", "actual_model", "fallback_used",
                        "identity_valid", "response_valid", "reply_sha256"):
                if key in identity and identity[key] != record.get(key):
                    problems.append(f"model-identity-field-mismatch:{key}")
    legacy_identity = record.get("sol_identity")
    if legacy_identity is not None and not isinstance(legacy_identity, dict):
        problems.append("legacy-sol-identity-invalid")
    return problems


def _reasoning_problems(record: dict, requested: str, actual: str, record_version: tuple) -> list[str]:
    """record_problem 分段：_reasoning_problems。"""
    problems: list[str] = []
    # 推理强度/模式也必须能从记录本身复核。两种可接受形态：
    # ① 新记录带 `reasoning_evidence.level="request"`：出站请求显式 high 且绑定
    #    request_sha256，上游未回显——只能声称“请求参数已验证”；
    # ② 有上游回显：effort/mode 必须与固定参数一致。
    # 旧记录既无 evidence 也无回显时仍按原口径拒绝，历史有效性不变。
    effort_model = actual or requested
    expected_effort = (record_expected_effort(record, effort_model)
                       if effort_model else LEGACY_REASONING_EFFORT)
    if expected_effort and str(record.get("reasoning_effort") or "") != expected_effort:
        problems.append("reasoning-effort-mismatch")
    reason_echo = record.get("reasoning_resolved")
    echo_effort = (_text(reason_echo.get("effort")).lower()
                   if isinstance(reason_echo, dict) else "")
    evidence = record.get("reasoning_evidence")
    evidence_level = (str(evidence.get("level") or "")
                      if isinstance(evidence, dict) else "")
    if isinstance(evidence, dict):
        # 不得把回显（或 reasoning tokens）升级成“上游实际算力已独立验证”。
        if evidence.get("actual_effort_independently_verified") is not False:
            problems.append("reasoning-independent-claim-invalid")
        if expected_effort and str(evidence.get("requested_effort") or "") != expected_effort:
            problems.append("reasoning-evidence-effort-mismatch")
        request_sha = str(evidence.get("request_sha256") or "")
        if not request_sha:
            problems.append("reasoning-evidence-unbound")
        elif request_sha != str(record.get("request_sha256") or ""):
            problems.append("reasoning-evidence-not-bound-to-request")
    # 新记录的请求身份必须带 reasoning_effort（历史记录没有该字段，原指纹不变）；
    # 带该字段时必须与该版本/请求模型应有的档位一致，避免伪造或错配。
    stored_inputs = record.get("request_inputs")
    if isinstance(stored_inputs, dict):
        input_effort = str(stored_inputs.get("reasoning_effort") or "").strip().lower()
        input_model = str(stored_inputs.get("model") or requested or "").strip()
        if input_effort:
            try:
                input_expected = record_expected_effort(record, input_model)
            except CognitionUsageError:
                input_expected = ""
            if input_expected and input_effort != input_expected:
                problems.append("request-input-reasoning-effort-mismatch")
        elif record_version >= EFFORT_CHANGE_VERSION:
            problems.append("request-input-reasoning-effort-missing")
    if echo_effort:
        if expected_effort and echo_effort != expected_effort:
            problems.append("reasoning-echo-effort-mismatch")
        if _text(reason_echo.get("mode")).lower() != REASONING_MODE:
            problems.append("reasoning-echo-mode-mismatch")
        if isinstance(evidence, dict) and evidence_level != "request+echo":
            problems.append("reasoning-evidence-level-mismatch")
    elif isinstance(evidence, dict) and evidence_level == "request":
        # 显式声明的“仅请求参数已验证”可以消费；这不是上游验证。
        pass
    else:
        problems.append("reasoning-echo-missing")
    return problems


def _review_replay_problems(record: dict, reply_text: str, raw_digest: str, mode: str, requested: str, new_validity: bool, identity_authorized: bool) -> list[str]:
    """record_problem 分段：_review_replay_problems。"""
    problems: list[str] = []
    # 旧记录把 PARTIAL 写成 continue：读取时归一，不回写记录、不改写原文，
    # 因此历史记录仍可照常复核。
    verdict = normalize_verdict(record.get("verdict"))
    if not verdict:
        problems.append(
            "verdict-invalid:"
            f"{str(record.get('verdict') or '').strip().lower() or '(missing)'}")
    if not record.get("candidate_sha256"):
        problems.append("candidate-missing")
    if str(record.get("candidate_sha256_echo") or "") != \
            str(record.get("candidate_sha256") or ""):
        problems.append("candidate-echo-mismatch")
    # 原请求条件清单是回放的唯一依据：没有它就无法证明“当时的条件”与存储
    # 结论一致，这样的记录不能标记为可复核。
    requested_rows = [item for item in record.get("criteria_requested") or []
                      if isinstance(item, dict)]
    requested_ids = [str(item.get("id") or "") for item in requested_rows
                     if item.get("id")]
    if not requested_rows or not requested_ids:
        problems.append("criteria-request-missing")
    stored_problems = [str(item) for item in record.get("criteria_problems") or []]
    problems.extend(f"criteria:{item}" for item in stored_problems)
    # 输入指纹必须能在记录内部重算，并与存储字段交叉一致；条件摘要要覆盖
    # 存下来的原请求清单，而不是任意一份清单。
    inputs = record.get("request_inputs")
    if not isinstance(inputs, dict) or not inputs:
        problems.append("request-fingerprint-missing")
    else:
        if request_key_from_inputs(inputs) != str(record.get("request_key") or ""):
            problems.append("request-key-not-recomputed")
        for key, value in (("mode", mode),
                           ("materials_sha256", record.get("materials_sha256")),
                           ("candidate_sha256", record.get("candidate_sha256")),
                           ("model", record.get("requested_model")),
                           ("images_sha256", record.get("images_sha256"))):
            got = str(inputs.get(key) or "")
            want = str(value or "")
            if key == "mode":
                got, want = normalize_mode(got), normalize_mode(want)
            if got != want:
                problems.append(f"request-input-mismatch:{key}")
        if requested_rows and str(inputs.get("criteria_sha256") or "") != \
                criteria_identity(requested_rows):
            problems.append("criteria-request-not-fingerprinted")
    # 可选增量上下文：有则必须结构/摘要/候选匹配，并与请求指纹一致；
    # 历史记录没有该字段时不做任何要求。
    stored_context = record.get("review_context")
    input_context_sha = (str(inputs.get("review_context_sha256") or "")
                         if isinstance(inputs, dict) else "")
    if stored_context is not None or input_context_sha:
        if not isinstance(stored_context, dict) or \
                stored_context.get("schema") != REVIEW_CONTEXT_SCHEMA:
            problems.append("review-context-invalid")
        else:
            stored_sha = str(stored_context.get("sha256") or "")
            if not stored_sha or stored_sha != review_context_digest(
                    stored_context):
                problems.append("review-context-digest-mismatch")
            if str(stored_context.get("current_candidate_sha256") or "") \
                    != str(record.get("candidate_sha256") or ""):
                problems.append("review-context-candidate-mismatch")
            if not input_context_sha or input_context_sha != stored_sha:
                problems.append("review-context-not-fingerprinted")
    replayed_problems: list[str] | None = None
    # 存储的裁定必须来自存储的原文，而且必须是对**原请求条件清单**的回复：
    # 用记录里的 criteria_requested 重放；重放得到的绑定问题还要和记录逐条
    # 对账，不能直接采信记录里写的 criteria_problems。
    if raw_digest:
        identity_ok_early = bool(identity_authorized)
        try:
            reparsed = parse_review_output(
                reply_text, expected_criteria=requested_rows or None)
        except CognitionError as exc:
            problems.append(
                f"reply-not-parseable:{str(getattr(exc, 'code', '') or exc)}")
            reparsed = None
        if reparsed is not None:
            parsed_echo = str(reparsed.get("candidate_sha256_echo") or "")
            # 条件归属必须在重放阶段按同一规则重新落定，否则“记录里工具核销
            # 为 met”无法从原文与工具事实复算出来。
            apply_criteria_ownership(
                reparsed, requested_rows,
                identity_valid=identity_ok_early,
                candidate_echo_ok=(parsed_echo
                                   == str(record.get("candidate_sha256") or "")),
                candidate_drift=bool(record.get("candidate_drift")),
                fallback_used=(bool(record.get("fallback_used"))
                               if new_validity else None))
            if reparsed["verdict"] != verdict:
                problems.append("verdict-not-derived-from-reply")
            recorded_rows = [item for item in record.get("criteria") or []
                             if isinstance(item, dict)]
            # 新记录保存了归属与模型自报状态；历史记录只有 id/status/evidence，
            # 按旧三元组逐字比较。
            extended = any("owner" in item for item in recorded_rows)
            if extended:
                recorded = [(str(item.get("id") or ""),
                             str(item.get("status") or ""),
                             str(item.get("evidence") or ""),
                             str(item.get("owner") or ""),
                             str(item.get("check") or ""),
                             str(item.get("model_status") or ""))
                            for item in recorded_rows]
                replayed = [(row["id"], row["status"], row["evidence"],
                             row.get("owner", ""), row.get("check", ""),
                             row.get("model_status", ""))
                            for row in reparsed["criteria"]]
            else:
                recorded = [(str(item.get("id") or ""),
                             str(item.get("status") or ""),
                             str(item.get("evidence") or ""))
                            for item in recorded_rows]
                replayed = [(row["id"], row["status"], row["evidence"])
                            for row in reparsed["criteria"]]
            if recorded != replayed:
                # 只比 id 不够：同一 id 被改写状态或依据，就等于改写了结论。
                problems.append("criteria-not-derived-from-reply")
            if "history" in record and [
                    (str(item.get("id") or ""),
                     str(item.get("status") or ""),
                     str(item.get("basis") or ""))
                    for item in record.get("history") or []
                    if isinstance(item, dict)] != [
                    (item["id"], item["status"], item["basis"])
                    for item in reparsed.get("history") or []]:
                problems.append("history-not-derived-from-reply")
            for optional_key, problem_code in (
                    ("root_cause_analysis",
                     "root-cause-not-derived-from-reply"),
                    ("next_step", "next-step-not-derived-from-reply")):
                if optional_key in record and record.get(optional_key) != \
                        reparsed.get(optional_key):
                    problems.append(problem_code)
            # 记录里的主要结果字段必须来自原文；否则篡改摘要/findings/建议后
            # 仍能通过核验并进入后续复用（CONSULT 参考、终端消费）。
            # 现行契约要求字段存在；只有明确早于字段引入版本的旧记录才允许
            # 对应字段缺省。字段别名不得以未参与对账的副本覆盖已核验字段。
            recorded_version = _version_tuple(
                record.get("copilot_version"))
            legacy_v1_schema = (
                str(record.get("schema") or "")
                == "copilot-sol-final-review/v1")
            trust_version = (recorded_version
                             if recorded_version else (12, 0, 0))
            if "review_scope" in record:
                alias_scope = record.get("review_scope")
                if not isinstance(alias_scope, list) or alias_scope != \
                        reparsed.get("scope"):
                    problems.append("review-scope-alias-conflict")

            def _comparable_findings(items, *, recorded_side):
                # 旧版本记录没有当时尚未引入的派生字段（kind 自 v11.10.0、
                # scope 自 v11.19.0）；重放会补齐默认值。仅在记录版本明确
                # 早于引入版本（或 v1 合同）时对重放侧做兼容投影；新版本
                # 记录仍要求逐键一致，避免篡改。
                if recorded_side or not isinstance(items, list):
                    return items
                out = []
                for item in items:
                    if not isinstance(item, dict):
                        out.append(item)
                        continue
                    projected = dict(item)
                    if "kind" in projected and (
                            legacy_v1_schema or (
                                recorded_version
                                and recorded_version < (11, 10))):
                        projected.pop("kind", None)
                    if "scope" in projected and (
                            legacy_v1_schema or (
                                recorded_version
                                and recorded_version < (11, 19))):
                        projected.pop("scope", None)
                    out.append(projected)
                return out

            reparsed_v2 = "must_fix" in reparsed
            if reparsed_v2:
                required_fields = [
                    "summary", "scope", "findings", "history", "must_fix",
                    "next_actions", "not_verified", "unverified",
                    "recommendations", "residual_risks",
                    "materials_reviewed"]
                if trust_version < (11, 12):
                    required_fields.remove("history")
            else:
                required_fields = [
                    "summary", "scope", "findings", "next_actions",
                    "unverified", "residual_risks", "materials_reviewed"]
            for field_name in required_fields:
                if field_name not in record:
                    problems.append(
                        f"review-field-missing:{field_name}")
            optional_replay_fields = []
            for optional_name in ("root_cause_analysis", "next_step"):
                if optional_name in reparsed and trust_version >= (11, 19):
                    optional_replay_fields.append(optional_name)
            for field_name in optional_replay_fields:
                if field_name not in record:
                    problems.append(
                        f"review-field-missing:{field_name}")
            replay_fields = list(dict.fromkeys([
                "summary", "scope", "findings", "history", "must_fix",
                "next_actions", "not_verified", "unverified",
                "recommendations", "residual_risks", "materials_reviewed",
                "root_cause_analysis", "next_step",
                *optional_replay_fields]))
            for field_name in replay_fields:
                if field_name not in record or field_name not in reparsed:
                    continue
                recorded_value = record.get(field_name)
                replayed_value = reparsed.get(field_name)
                if field_name == "findings":
                    recorded_value = _comparable_findings(
                        recorded_value, recorded_side=True)
                    replayed_value = _comparable_findings(
                        replayed_value, recorded_side=False)
                if recorded_value != replayed_value:
                    code = {
                        "summary": "summary-not-derived-from-reply",
                        "scope": "review-scope-not-derived-from-reply",
                        "findings": "findings-not-derived-from-reply",
                        "history": "history-not-derived-from-reply",
                        "must_fix": "must-fix-not-derived-from-reply",
                        "next_actions": "must-fix-not-derived-from-reply",
                        "not_verified": "not-verified-not-derived-from-reply",
                        "unverified": "not-verified-not-derived-from-reply",
                        "recommendations":
                            "recommendations-not-derived-from-reply",
                        "residual_risks":
                            "residual-risks-not-derived-from-reply",
                        "materials_reviewed":
                            "materials-reviewed-not-derived-from-reply",
                        "root_cause_analysis":
                            "root-cause-not-derived-from-reply",
                        "next_step":
                            "next-step-not-derived-from-reply",
                    }[field_name]
                    if code not in problems:
                        problems.append(code)
            replayed_problems = [str(item)
                                 for item in reparsed["criteria_problems"]]
            if replayed_problems != stored_problems:
                problems.append("criteria-problems-not-recomputed")
            # 回显必须是**原文里的**候选摘要，而不只是两个记录字段彼此相等。
            parsed_echo = str(reparsed.get("candidate_sha256_echo") or "")
            if parsed_echo != str(record.get("candidate_sha256") or ""):
                problems.append("candidate-echo-not-from-reply")
            # 记录里的条件行必须覆盖原请求清单，不能被删减后仍算“逐项对应”。
            if requested_ids:
                recorded_ids = {str(item.get("id") or "").casefold()
                                for item in record.get("criteria") or []}
                want_ids = {item.casefold() for item in requested_ids}
                if recorded_ids != want_ids:
                    problems.append("criteria-not-matching-request")
    # 调用期间现场漂移：远程调用返回后现场已变，说明这份裁定审的是过去的候选，
    # 不能作为当前候选的终态。
    if record.get("candidate_drift"):
        problems.append("candidate-drift-during-call")
    freeze = record.get("candidate_freeze")
    if freeze is not None:
        if not isinstance(freeze, dict):
            problems.append("candidate-freeze-invalid")
        else:
            if str(freeze.get("candidate_sha256") or "") != \
                    str(record.get("candidate_sha256") or ""):
                problems.append("candidate-freeze-sha-mismatch")
            end_sha = str(freeze.get("end_candidate_sha256") or "")
            if (freeze.get("start_verified") is not True
                    or freeze.get("end_verified") is not True
                    or end_sha != str(record.get("candidate_sha256") or "")
                    or freeze.get("drift")):
                problems.append("candidate-freeze-not-verified")
    # 绑定有效性与 review 时的计算走同一条规则重算：身份、主模型、重放出的
    # 条件问题、裁定词与调用期间漂移全部纳入，避免“记录里写着 valid”与
    # “按当前字段重算无效”两种口径并存。
    recomputed_identity = bool(identity_authorized)
    recomputed_binding = list(
        replayed_problems if replayed_problems is not None
        else stored_problems)
    recomputed_binding.extend(primary_model_problems(record, requested))
    freeze_block = record.get("candidate_freeze")
    freeze_ok = True
    if isinstance(freeze_block, dict):
        freeze_ok = bool(
            freeze_block.get("start_verified") is True
            and freeze_block.get("end_verified") is True
            and str(freeze_block.get("candidate_sha256") or "")
            == str(record.get("candidate_sha256") or "")
            and str(freeze_block.get("end_candidate_sha256") or "")
            == str(record.get("candidate_sha256") or "")
            and not freeze_block.get("drift"))
    recomputed_ruling = bool(
        recomputed_identity
        and (not new_validity or record.get("response_valid") is True)
        and freeze_ok
        and verdict in VERDICTS
        and not recomputed_binding
        and not record.get("candidate_drift"))
    if not new_validity:
        if "identity_valid" not in record:
            problems.append("identity-flag-missing")
        elif bool(record.get("identity_valid")) != recomputed_identity:
            problems.append("identity-flag-not-recomputed")
    if "ruling_valid" not in record:
        problems.append("ruling-flag-missing")
    elif bool(record.get("ruling_valid")) != recomputed_ruling:
        problems.append("ruling-flag-not-recomputed")
    return problems


def _consult_replay_problems(record: dict, mode: str, record_version: tuple, requested: str, raw_digest: str, reply_text: str) -> list[str]:
    """record_problem 分段：_consult_replay_problems。"""
    problems: list[str] = []
    # CONSULT 是建议，没有 ruling；但记录里展示的结论必须能从原文重放出来，
    # 否则“记录说推荐了 X”无法证明是 Copilot 说的。
    # 重放必须用记录里声明的问题类型：v11.2.1 记录没有该字段，按 legacy
    # 严格九项重放；v11.3.0 类型化记录按当时的比较意图重放；11.3.1 起的记录
    # 按灵活契约重放（不再用关键词推导比较）。声明了类型但指纹里也有类型时
    # 两者必须一致，否则记录被改过。
    record_type = str(record.get("problem_type") or "").strip().lower()
    if record_type and record_type not in CONSULT_PROBLEM_TYPES:
        problems.append(f"problem-type-invalid:{record_type}")
        record_type = LEGACY_CONSULT_TYPE
    recorded_version = _version_tuple(record.get("copilot_version"))
    if recorded_version:
        current_contract = recorded_version >= CONSULT_FLEXIBLE_SINCE
    else:
        # 版本缺失时用记录 schema 判别：v2 是当前契约，不能按 v11.3.0 的
        # 关键词比较口径重放，否则同一条 run_consult 结果会出现两套结论。
        current_contract = record.get("schema") == CONSULT_SCHEMA
    legacy_style = not current_contract
    stored_inputs = record.get("request_inputs")
    stored_type = ""
    if isinstance(stored_inputs, dict):
        stored_type = str(stored_inputs.get("problem_type") or "").strip().lower()
    if stored_type and stored_type != record_type:
        problems.append("problem-type-mismatch")
    # 比较意图必须能从记录保存的原请求重算，而不是只采信 needs_comparison。
    # 当前契约按类型确定性重算（只有 option_choice 以比较为前提）；v11.3.0 及
    # 更早记录仍用当时的文本判定重放，原文先与请求指纹摘要核对；旧记录没有
    # 原文时退回存储值（缺字段按严格口径），保持历史兼容。
    stored_needs = bool(record.get("needs_comparison", True))
    needs_comparison = stored_needs
    question_text = record.get("question_text")
    context_text = record.get("context_text")
    if isinstance(question_text, str) and isinstance(context_text, str):
        stored_inputs = (stored_inputs
                         if isinstance(stored_inputs, dict) else {})
        stored_q_sha = str(stored_inputs.get("question_sha256") or "")
        stored_c_sha = str(stored_inputs.get("context_sha256") or "")
        question_raw_ok = hashlib.sha256(
            question_text.encode("utf-8")).hexdigest() == stored_q_sha
        context_raw_ok = hashlib.sha256(
            context_text.encode("utf-8")).hexdigest() == stored_c_sha
        question_ok = hashlib.sha256(
            question_text.strip().encode("utf-8")).hexdigest() == stored_q_sha
        context_ok = hashlib.sha256(
            context_text.strip().encode("utf-8")).hexdigest() == stored_c_sha
        canonical_text_required = record_version >= (13, 0, 0)
        text_ok = (question_ok and context_ok
                   and (not canonical_text_required
                        or (question_raw_ok and context_raw_ok)))
        if not text_ok:
            problems.append("request-text-mismatch")
        else:
            if current_contract:
                recomputed_needs = _current_needs_comparison(
                    record_type or GENERAL_CONSULT_TYPE)
            else:
                recomputed_needs = _needs_comparison_for(
                    record_type or LEGACY_CONSULT_TYPE,
                    question_text, context_text, None)
            if recomputed_needs != stored_needs:
                problems.append("comparison-intent-mismatch")
            needs_comparison = recomputed_needs
    elif _record_is_typed(record):
        # 新记录必须带可核对原文；声明了类型（或版本已进入类型化契约）却没有
        # 原文是记录被截断/篡改，不再静默退回存储值；只有真正的旧记录才走兼容分支。
        problems.append("request-text-missing")
    if isinstance(stored_inputs, dict) and stored_inputs:
        if request_key_from_inputs(stored_inputs) != str(
                record.get("request_key") or ""):
            problems.append("request-key-not-recomputed")
        for input_key, input_value in (
                ("mode", mode),
                ("materials_sha256", record.get("materials_sha256")),
                ("candidate_sha256", record.get("candidate_sha256")),
                ("model", record.get("requested_model")),
                ("images_sha256", record.get("images_sha256"))):
            got = str(stored_inputs.get(input_key) or "")
            want = str(input_value or "")
            if input_key == "mode":
                got, want = normalize_mode(got), normalize_mode(want)
            if got != want:
                problems.append(f"request-input-mismatch:{input_key}")
        if isinstance(question_text, str) and str(
                stored_inputs.get("question_sha256") or "") != hashlib.sha256(
                question_text.strip().encode("utf-8")).hexdigest():
            problems.append("request-input-mismatch:question_sha256")
        if isinstance(context_text, str) and str(
                stored_inputs.get("context_sha256") or "") != hashlib.sha256(
                context_text.strip().encode("utf-8")).hexdigest():
            problems.append("request-input-mismatch:context_sha256")
    elif record.get("request_key"):
        problems.append("request-fingerprint-missing")
    prior_review_block = record.get("consult_prior_review")
    fb_meta = record.get("feedback")
    fb_meta_invalid = fb_meta is not None and not isinstance(fb_meta, dict)
    if fb_meta_invalid:
        problems.append("feedback-meta-invalid")
    fb_meta_dict = fb_meta if isinstance(fb_meta, dict) else {}
    if not isinstance(stored_inputs, dict):
        stored_inputs = {}
    all_pr_schemas = (CONSULT_PRIOR_REVIEW_SCHEMA,
                      *LEGACY_CONSULT_PRIOR_REVIEW_SCHEMAS)
    stored_pr_sha = ""
    if prior_review_block is not None:
        if not isinstance(prior_review_block, dict) or \
                prior_review_block.get("schema") not in all_pr_schemas:
            problems.append("consult-prior-review-invalid")
        else:
            stored_pr_sha = str(
                prior_review_block.get("sha256") or "")
            if not stored_pr_sha or stored_pr_sha != \
                    consult_prior_review_digest(prior_review_block):
                problems.append("consult-prior-review-digest-mismatch")
            if str(prior_review_block.get("current_candidate_sha256")
                   or "") != str(record.get("candidate_sha256") or ""):
                problems.append("consult-prior-review-candidate-mismatch")
            try:
                validate_consult_prior_review(
                    prior_review_block,
                    str(record.get("candidate_sha256") or ""),
                    require_current=(
                        prior_review_block.get("schema")
                        == CONSULT_PRIOR_REVIEW_SCHEMA))
            except CognitionUsageError as exc:
                if exc.code == "cognition_consult_prior_review_candidate_mismatch":
                    if "consult-prior-review-candidate-mismatch" not in problems:
                        problems.append("consult-prior-review-candidate-mismatch")
                elif "consult-prior-review-digest-mismatch" not in problems:
                    problems.append("consult-prior-review-invalid")
            if not isinstance(fb_meta, dict):
                problems.append("consult-prior-review-not-recorded")
            else:
                if str(fb_meta.get("prior_review_sha256") or "") != \
                        stored_pr_sha:
                    problems.append("consult-prior-review-not-recorded")
                if fb_meta.get("has_prior_review") is not True:
                    problems.append("consult-prior-review-not-recorded")
                if str(fb_meta.get("prior_review_request_key") or "") != \
                        str((prior_review_block.get("source") or {})
                            .get("request_key") or ""):
                    problems.append("consult-prior-review-not-recorded")
                if str(stored_inputs.get("feedback_sha256") or "") != \
                        str(fb_meta.get("sha256") or ""):
                    problems.append("consult-prior-review-not-fingerprinted")
    if isinstance(fb_meta, dict) and \
            fb_meta.get("has_prior_review") is True and \
            prior_review_block is None:
        problems.append("consult-prior-review-missing")
    if isinstance(fb_meta, dict) and prior_review_block is None and \
            fb_meta.get("has_prior_review") not in (None, False):
        if "consult-prior-review-missing" not in problems:
            problems.append("consult-prior-review-missing")
    if isinstance(fb_meta, dict):
        if str(stored_inputs.get("feedback_sha256") or "") != \
                str(fb_meta.get("sha256") or ""):
            if "consult-prior-review-not-fingerprinted" not in problems:
                problems.append("feedback-not-fingerprinted")

    problems.extend(_feedback_binding_problems(
        record, stored_inputs, fb_meta, fb_meta_dict, prior_review_block,
        stored_pr_sha, context_text))
    try:
        reparsed_consult = parse_consult_output(
            reply_text,
            problem_type=record_type or LEGACY_CONSULT_TYPE,
            needs_comparison=needs_comparison,
            legacy_style=legacy_style)
    except CognitionError as exc:
        problems.append(
            f"reply-not-parseable:{str(getattr(exc, 'code', '') or exc)}")
    else:
        # 按原文实际使用的契约比对存储字段：v2 记录比 assessment 九项，v1
        # 记录比旧字段（含 11.2.1 的严格九项与 11.3.x 类型化契约）。
        if "assessment" in reparsed_consult:
            text_fields = CONSULT_V5_TEXT_FIELDS
            list_fields = CONSULT_V5_LIST_FIELDS
        else:
            text_fields = CONSULT_TEXT_FIELDS
            list_fields = CONSULT_LIST_FIELDS
        for key in text_fields:
            if str(record.get(key) or "") != reparsed_consult[key]:
                problems.append("consult-not-derived-from-reply")
                break
        else:
            for key in list_fields:
                stored = record.get(key)
                if stored is None:
                    continue
                if [str(item) for item in stored] != reparsed_consult[key]:
                    problems.append("consult-not-derived-from-reply")
                    break
    return problems


def _feedback_binding_problems(record: dict, stored_inputs: dict,
                               fb_meta: object, fb_meta_dict: dict,
                               prior_review_block: object, stored_pr_sha: str,
                               context_text: object) -> list[str]:
    """record_problem 分段：目标锚点与反馈组件绑定闭合校验。"""
    problems: list[str] = []
    # F2/F3：目标锚点来源、待核实增量、目标替代历史与可重算反馈组件绑定。
    # 新契约（带 feedback_binding_sha256/feedback_binding）必须闭合；历史无
    # 新增字段记录按原版本只做已有来源一致性核对，不追溯要求无法重算字段。
    binding_block = record.get("feedback_binding")
    input_binding_sha = str(
        stored_inputs.get("feedback_binding_sha256") or "")
    has_binding_contract = bool(
        "feedback_binding_sha256" in stored_inputs
        or binding_block is not None)
    if (isinstance(prior_review_block, dict)
            and prior_review_block.get("schema")
            == CONSULT_PRIOR_REVIEW_SCHEMA
            and not has_binding_contract):
        problems.append("feedback-binding-missing")
    if bool(input_binding_sha) != (binding_block is not None):
        problems.append("feedback-binding-presence-mismatch")
    context_norm = (context_text.strip()
                    if isinstance(context_text, str) else "")
    goal_text = str(record.get("goal_context") or "").strip()
    goal_source = str(record.get("goal_context_source") or "")
    goal_inc = str(record.get("goal_increment") or "").strip()
    goal_ref_raw = record.get("goal_context_source_ref")
    goal_ref_norm = _goal_source_ref_copy(goal_ref_raw)
    goal_history_raw = record.get("goal_context_history")
    goal_history_norm = _goal_history_copy(goal_history_raw)
    goal_increment_history_raw = record.get("goal_increment_history")
    goal_increment_history_norm = _goal_increment_history_copy(
        goal_increment_history_raw)
    goal_pending_flag = bool(record.get("goal_increment_pending", False))
    if goal_ref_raw is not None and not isinstance(goal_ref_raw, dict):
        if "goal-context-source-mismatch" not in problems:
            problems.append("goal-context-source-mismatch")
    if goal_history_raw is not None and not isinstance(
            goal_history_raw, list):
        problems.append("goal-history-invalid")
    elif isinstance(goal_history_raw, list):
        for entry in goal_history_raw:
            if not isinstance(entry, dict):
                problems.append("goal-history-invalid")
                break
            entry_text = str(entry.get("text") or "").strip()
            if not entry_text:
                problems.append("goal-history-invalid")
                break
            if str(entry.get("sha256") or "") != _sha256_text(entry_text):
                problems.append("goal-history-digest-mismatch")
                break
            if str(entry.get("source") or "") not in GOAL_HISTORY_SOURCES:
                problems.append("goal-history-source-invalid")
                break
            if str(entry.get("superseded_by") or "") != "explicit_replace":
                problems.append("goal-history-superseded-invalid")
                break
    if goal_increment_history_raw is not None and not isinstance(
            goal_increment_history_raw, list):
        problems.append("goal-increment-history-invalid")
    elif isinstance(goal_increment_history_raw, list):
        for entry in goal_increment_history_raw:
            if not isinstance(entry, dict):
                problems.append("goal-increment-history-invalid")
                break
            entry_text = str(entry.get("text") or "").strip()
            if not entry_text or str(entry.get("sha256") or "") != \
                    _sha256_text(entry_text):
                problems.append("goal-increment-history-invalid")
                break
            if not str(entry.get("source_request_key") or "").strip() or \
                    not str(entry.get("source_reply_sha256") or "").strip():
                problems.append("goal-increment-history-source-invalid")
                break
    expected_pending = bool(goal_inc or goal_increment_history_norm)
    if ("goal_increment_pending" in record or has_binding_contract) and \
            goal_pending_flag != expected_pending:
        problems.append("goal-increment-pending-mismatch")
    if goal_text:
        if has_binding_contract:
            if str(record.get("goal_context_sha256") or "") != \
                    _sha256_text(goal_text):
                problems.append("goal-context-digest-mismatch")
        if goal_source == "current_context":
            if not isinstance(context_text, str) or \
                    goal_text != context_norm:
                problems.append("goal-context-source-mismatch")
            if goal_inc:
                problems.append("goal-increment-mismatch")
            if goal_ref_norm or goal_ref_raw not in (None, {}):
                problems.append("goal-context-source-mismatch")
            if goal_history_norm:
                problems.append("goal-history-unexpected")
            if goal_increment_history_norm:
                problems.append("goal-increment-history-unexpected")
            if has_binding_contract and str(
                    record.get("goal_increment_sha256") or "") != "":
                problems.append("goal-increment-digest-mismatch")
        elif goal_source == "explicit_replace":
            if str(record.get("goal_replace_text") or "").strip() != \
                    goal_text:
                problems.append("goal-context-source-mismatch")
            if goal_ref_norm or goal_ref_raw not in (None, {}):
                problems.append("goal-context-source-mismatch")
            expected_inc = (
                context_norm
                if context_norm and context_norm != goal_text else "")
            if goal_inc != expected_inc:
                problems.append("goal-increment-mismatch")
            if goal_increment_history_norm:
                problems.append("goal-increment-history-unexpected")
            if has_binding_contract:
                if str(record.get("goal_increment_sha256") or "") != \
                        _sha256_text(goal_inc):
                    problems.append("goal-increment-digest-mismatch")
        elif goal_source == "inherited_from_prior":
            ref = record.get("goal_context_source_ref")
            if not isinstance(ref, dict):
                problems.append("goal-context-source-mismatch")
            else:
                if any(not str(ref.get(key) or "").strip()
                       for key in GOAL_SOURCE_REF_KEYS):
                    problems.append("goal-context-source-mismatch")
                extra_ref_keys = set(ref.keys()) - set(GOAL_SOURCE_REF_KEYS)
                if extra_ref_keys:
                    problems.append("goal-context-source-mismatch")
                prior_key = str(
                    fb_meta_dict.get("prior_request_key") or "")
                prior_reply = str(
                    fb_meta_dict.get("prior_reply_sha256") or "")
                if not prior_key or not prior_reply:
                    problems.append("goal-context-source-mismatch")
                if str(ref.get("prior_request_key") or "") != prior_key:
                    problems.append("goal-context-source-mismatch")
                if str(ref.get("prior_reply_sha256") or "") != prior_reply:
                    problems.append("goal-context-source-mismatch")
                if str(ref.get("prior_goal_context_sha256") or "") != \
                        _sha256_text(goal_text):
                    problems.append("goal-context-source-mismatch")
                if has_binding_contract and isinstance(
                        binding_block, dict):
                    if str(binding_block.get("prior_request_key") or "") \
                            != str(ref.get("prior_request_key") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("prior_reply_sha256") or "") \
                            != str(ref.get("prior_reply_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if not binding_block.get("has_prior_consult"):
                        problems.append("goal-context-source-mismatch")
            expected_inc = (
                context_norm
                if context_norm and context_norm != goal_text else "")
            if goal_inc != expected_inc:
                problems.append("goal-increment-mismatch")
            if has_binding_contract:
                if str(record.get("goal_increment_sha256") or "") != \
                        _sha256_text(goal_inc):
                    problems.append("goal-increment-digest-mismatch")
        else:
            problems.append("goal-context-source-mismatch")
    else:
        if (goal_source or goal_inc or record.get("goal_context_sha256")
                or goal_ref_raw not in (None, {})
                or record.get("goal_context_history")
                or record.get("goal_increment_history")
                or goal_pending_flag):
            problems.append("goal-context-source-mismatch")
    if binding_block is not None and isinstance(binding_block, dict) and \
            binding_block.get("schema") == CONSULT_FEEDBACK_BINDING_SCHEMA:
        # 目标替代与增量历史语义：不仅核对两处可同步修改的副本，还要求
        # 来源、存在性与替代标识符合生成规则。
        prior_anchor_sha = str(
            binding_block.get("prior_goal_context_sha256") or "")
        prior_anchor_source = str(
            binding_block.get("prior_goal_context_source") or "")
        prior_increment_sha = str(
            binding_block.get("prior_goal_increment_sha256") or "")
        prior_key_b = str(
            binding_block.get("prior_request_key") or "")
        prior_reply_b = str(
            binding_block.get("prior_reply_sha256") or "")
        if goal_source == "inherited_from_prior":
            if not binding_block.get("has_prior_consult"):
                problems.append("goal-context-source-mismatch")
            if prior_anchor_sha and prior_anchor_sha != \
                    _sha256_text(goal_text):
                problems.append("goal-context-source-mismatch")
            if prior_increment_sha:
                matched = any(
                    str(entry.get("sha256") or "") == prior_increment_sha
                    and str(entry.get("source_request_key") or "")
                    == prior_key_b
                    and str(entry.get("source_reply_sha256") or "")
                    == prior_reply_b
                    for entry in goal_increment_history_norm)
                if not matched:
                    problems.append("goal-increment-history-invalid")
        elif goal_source == "explicit_replace":
            if binding_block.get("has_prior_consult"):
                if prior_anchor_sha and prior_anchor_sha != \
                        _sha256_text(goal_text):
                    matched = any(
                        str(entry.get("sha256") or "") == prior_anchor_sha
                        and str(entry.get("source") or "")
                        == prior_anchor_source
                        and str(entry.get("superseded_by") or "")
                        == "explicit_replace"
                        for entry in goal_history_norm)
                    if not matched:
                        problems.append("goal-history-invalid")
            elif goal_history_norm:
                problems.append("goal-history-invalid")
    if binding_block is not None:
        if not isinstance(binding_block, dict) or binding_block.get(
                "schema") != CONSULT_FEEDBACK_BINDING_SCHEMA:
            problems.append("feedback-binding-invalid")
        else:
            bsha = str(binding_block.get("sha256") or "")
            if not bsha or bsha != feedback_binding_digest(binding_block):
                problems.append("feedback-binding-digest-mismatch")
            if not input_binding_sha or input_binding_sha != bsha:
                problems.append("feedback-binding-not-fingerprinted")
            if not isinstance(fb_meta, dict):
                problems.append("feedback-binding-not-recorded")
            else:
                if str(fb_meta.get("binding_sha256") or "") != bsha:
                    problems.append("feedback-binding-not-recorded")
                if bool(binding_block.get("has_execution_feedback")) != \
                        bool(fb_meta.get("has_execution_feedback")):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("feedback_text_sha256") or "") \
                        != str(fb_meta.get("feedback_text_sha256") or ""):
                    problems.append("feedback-binding-component-mismatch")
                if bool(binding_block.get("has_prior_consult")) != \
                        bool(fb_meta.get("has_prior_consult")):
                    problems.append("feedback-binding-component-mismatch")
                if binding_block.get("has_prior_consult"):
                    if not str(binding_block.get("prior_consult_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if not str(binding_block.get("prior_request_key") or "") \
                            or not str(binding_block.get("prior_reply_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("prior_request_key") or "") \
                            != str(fb_meta.get("prior_request_key") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("prior_reply_sha256") or "") \
                            != str(fb_meta.get("prior_reply_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                else:
                    if str(binding_block.get("prior_consult_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(binding_block.get("prior_request_key") or "") \
                            or str(binding_block.get("prior_reply_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                    if str(fb_meta.get("prior_request_key") or "") or \
                            str(fb_meta.get("prior_reply_sha256") or ""):
                        problems.append("feedback-binding-component-mismatch")
                if bool(binding_block.get("has_prior_review")) != \
                        (prior_review_block is not None):
                    problems.append("feedback-binding-component-mismatch")
                if bool(fb_meta.get("has_prior_review")) != \
                        (prior_review_block is not None):
                    problems.append("feedback-binding-component-mismatch")
                if binding_block.get("has_prior_review"):
                    if str(binding_block.get("prior_review_sha256") or "") \
                            != stored_pr_sha:
                        problems.append("feedback-binding-component-mismatch")
                elif str(binding_block.get("prior_review_sha256") or ""):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("goal_context_source") or "") \
                        != goal_source:
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("goal_context_sha256") or "") \
                        != _sha256_text(goal_text):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("goal_increment_sha256") or "") \
                        != _sha256_text(goal_inc):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("goal_context_source_ref_sha256")
                       or "") != _sha256_json(goal_ref_norm):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("goal_context_history_sha256")
                       or "") != _sha256_json(goal_history_norm):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get(
                        "goal_increment_history_sha256") or "") != \
                        _sha256_json(goal_increment_history_norm):
                    problems.append("feedback-binding-component-mismatch")
                if bool(binding_block.get("goal_increment_pending")) != \
                        expected_pending:
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("context_sha256") or "") != \
                        _sha256_text(context_text):
                    problems.append("feedback-binding-component-mismatch")
                if str(binding_block.get("feedback_block_sha256") or "") \
                        != str(fb_meta.get("sha256") or ""):
                    problems.append("feedback-binding-component-mismatch")
                if str(stored_inputs.get("feedback_sha256") or "") != \
                        str(fb_meta.get("sha256") or ""):
                    problems.append("feedback-binding-component-mismatch")
    return problems


def _validity_flag_problems(record: dict, new_validity: bool, identity_authorized: bool, raw_digest: str) -> list[str]:
    """record_problem 分段：_validity_flag_problems。"""
    problems: list[str] = []
    if not new_validity:
        return problems
    if "identity_valid" not in record:
        problems.append("identity-flag-missing")
    elif not isinstance(record.get("identity_valid"), bool):
        problems.append("identity-flag-invalid")
    elif record.get("identity_valid") != identity_authorized:
        problems.append("identity-flag-not-recomputed")
    response_flag = record.get("response_valid")
    if not isinstance(response_flag, bool):
        problems.append("response-flag-invalid")
    elif response_flag is not True:
        problems.append("response-flag-not-valid")
    if response_flag is True and (
            not raw_digest
            or raw_digest != str(record.get("reply_sha256") or "")):
        problems.append("response-not-backed-by-raw")
    return problems


def record_problem(record: dict, *, candidate: dict | None = None,
                   materials: str | None = None) -> list[str]:
    """检查一条调用记录能否作为有效 Copilot 结果；返回问题列表（空表示有效）。

    只做确定性核对：模型身份、fallback、原始结果完整性、候选与材料是否仍与记录
    一致。它不重新判断工程质量，也不把记录升级成通过。各阶段拆为独立 helper，
    便于维护与定位；行为与历史兼容口径保持不变。
    """
    problems: list[str] = []
    if not isinstance(record, dict):
        return ["record-not-object"]
    mode = str(record.get("mode") or "").strip().upper()
    if mode not in CALL_MODES:
        problems.append(f"mode-invalid:{mode or '(missing)'}")
    # V11.14.0 新记录显式带 response_valid；它也是新旧有效性口径的版本标记。
    # 历史记录（版本 < 11.14.0 或没有 response_valid）继续按当时的口径复核，
    # 不改写原文件。
    record_version = _version_tuple(record.get("copilot_version"))
    new_validity = ("response_valid" in record
                    and (not record_version
                         or record_version >= (11, 14, 0)))
    if (mode in CALL_MODES and record_version >= (11, 14, 0)
            and "response_valid" not in record):
        problems.append("response-validity-missing")
    requested = str(record.get("requested_model") or "").strip()
    actual = str(record.get("actual_model") or "").strip()
    attempts_value = record.get("attempts")
    attempts_rows = attempts_value if isinstance(attempts_value, list) else None
    identity_problems, identity_authorized = _identity_route_problems(
        record, requested, actual, attempts_rows, new_validity, record_version)
    problems.extend(identity_problems)
    problems.extend(_runtime_provenance_problems(record))
    problems.extend(_reasoning_problems(record, requested, actual, record_version))
    reply_text = record.get("reply_text")
    raw_digest = ""
    if not isinstance(reply_text, str) or not reply_text.strip():
        problems.append("raw-reply-missing")
    else:
        raw_digest = hashlib.sha256(reply_text.encode("utf-8")).hexdigest()
        if raw_digest != str(record.get("reply_sha256") or ""):
            problems.append("raw-reply-digest-mismatch")
    if mode == "REVIEW":
        problems.extend(_review_replay_problems(
            record, reply_text, raw_digest, mode, requested, new_validity,
            identity_authorized))
    elif raw_digest:
        problems.extend(_consult_replay_problems(
            record, mode, record_version, requested, raw_digest, reply_text))
    problems.extend(_validity_flag_problems(
        record, new_validity, identity_authorized, raw_digest))
    if candidate is not None:
        expected = str(record.get("candidate_sha256") or "")
        current = str(candidate.get("candidate_sha256") or "")
        if expected != current:
            problems.append("candidate-changed")
    if materials is not None:
        if str(record.get("materials_sha256") or "") != \
                hashlib.sha256(materials.encode("utf-8")).hexdigest():
            problems.append("materials-changed")
    return problems
