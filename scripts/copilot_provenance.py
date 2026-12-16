#!/usr/bin/env python3
"""Copilot copilot_provenance module (V13.0.0 refactor).

记录实际执行入口与完整分发模块集合的来源证据，不保存绝对路径。
旧字段（runtime_source/runtime_script_sha256/runtime_script）保持原语义；
新字段给出稳定模块清单、逐文件 SHA 与聚合摘要，供调用前快照与调用期间漂移校验。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

RUNTIME_SOURCES = ("installed_runtime", "workspace_source", "test_fixture",
                   "unknown")
RUNTIME_MANIFEST_SCHEMA = "copilot-runtime/v1"
# 稳定的分发脚本清单：覆盖两个入口、网络/调用入口、候选身份、公共库与全部
# 影响调用/校验/投影/持久化的 copilot_* 模块。新增分发模块时只在此追加。
DISTRIBUTION_SCRIPTS = (
    "sol_call.py",
    "copilot_sol.py",
    "candidate_identity.py",
    "lib_common.py",
    "copilot_stop_guard.py",
    "copilot_common.py",
    "copilot_policy.py",
    "copilot_provenance.py",
    "copilot_inputs.py",
    "copilot_visual.py",
    "copilot_outputs.py",
    "copilot_prompts.py",
    "copilot_payload.py",
    "copilot_request.py",
    "copilot_review_context.py",
    "copilot_verification.py",
    "copilot_cli_common.py",
    "copilot_journal.py",
    "copilot_partial.py",
    "copilot_render.py",
    "copilot_preflight.py",
    "copilot_records.py",
)


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha_file(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ""


def _module_dir(script_path: str | None) -> str:
    """优先入口所在目录；无分发模块时回退到本模块所在目录（测试临时路径）。"""
    base = os.path.dirname(os.path.realpath(script_path or __file__))
    if any(os.path.isfile(os.path.join(base, name))
           for name in DISTRIBUTION_SCRIPTS):
        return base
    return os.path.dirname(os.path.realpath(__file__))


def runtime_modules_snapshot(script_path: str | None = None) -> dict:
    """读取当前分发模块集合的逐文件 SHA（只含文件名，不含绝对路径）。"""
    base = _module_dir(script_path)
    modules = {}
    for name in DISTRIBUTION_SCRIPTS:
        digest = _sha_file(os.path.join(base, name))
        if digest:
            modules[name] = digest
    return {
        "runtime_manifest_schema": RUNTIME_MANIFEST_SCHEMA,
        "runtime_modules": modules,
        "runtime_modules_sha256": hashlib.sha256(
            _canonical(modules).encode("utf-8")).hexdigest() if modules else "",
    }


def manifest_digest(modules: object) -> str:
    if not isinstance(modules, dict) or not modules:
        return ""
    return hashlib.sha256(
        _canonical(modules).encode("utf-8")).hexdigest()


def loaded_module_origins_ok(script_path: str | None = None) -> bool:
    """已加载的项目分发模块是否都来自本次入口所在分发目录。

    只核对已加载且带 __file__ 的项目模块，不记录绝对路径；用于发现旧副本、
    测试夹具与工作区模块混载或模块拆分后的来源分叉。
    """
    base = _module_dir(script_path)
    stems = {os.path.splitext(name)[0] for name in DISTRIBUTION_SCRIPTS}
    for module_name, module in list(sys.modules.items()):
        if module_name not in stems:
            continue
        module_file = getattr(module, "__file__", None)
        if not module_file:
            continue
        if os.path.dirname(os.path.realpath(module_file)) != base:
            return False
    return True


def runtime_provenance(script_path: str | None = None) -> dict:
    """返回一次调用/写入时的运行时来源快照（不保存绝对路径）。

    入口脚本字节 SHA 与模块清单在**调用开始时**捕获一次；调用结束时可再次
    比较清单摘要，记录 `runtime_modules_stable` 说明本次调用期间运行代码是否
    变化。历史记录缺失新字段时由核验层按版本兼容。
    """
    path = os.path.realpath(script_path or __file__)
    name = os.path.basename(path) or "sol_call.py"
    digest = _sha_file(path)
    isolated = (os.environ.get("COPILOT_SOL_TEST_ISOLATION") == "1"
                or "copilot-test-home-" in path)
    installed_marker = (os.sep + ".zcode" + os.sep + "skills"
                        + os.sep + "copilot" + os.sep)
    installed_root = os.path.realpath(
        os.path.expanduser("~/.zcode/skills/copilot")) + os.sep
    if path.startswith(installed_root) or installed_marker in path:
        source = "installed_runtime"
    elif isolated:
        source = "test_fixture"
    elif digest:
        source = "workspace_source"
    else:
        source = "unknown"
    return {"runtime_source": source,
            "runtime_script_sha256": digest,
            "runtime_script": name,
            **runtime_modules_snapshot(script_path),
            "runtime_module_origins_ok": bool(
                loaded_module_origins_ok(script_path))}


def runtime_snapshot_matches(snapshot: dict, script_path: str | None = None) -> bool:
    """检查调用期间分发模块清单（及清单内入口脚本字节）是否发生变化。"""
    if not isinstance(snapshot, dict):
        return False
    current = runtime_modules_snapshot(script_path)
    if (str(snapshot.get("runtime_modules_sha256") or "")
            != str(current.get("runtime_modules_sha256") or "")):
        return False
    script_name = str(snapshot.get("runtime_script") or "")
    modules = snapshot.get("runtime_modules")
    if not script_name or script_name not in DISTRIBUTION_SCRIPTS:
        return False
    if not isinstance(modules, dict) or script_name not in modules:
        return False
    base = _module_dir(script_path)
    current_entry = _sha_file(os.path.join(base, script_name))
    if not current_entry:
        return False
    if str(modules.get(script_name) or "") != current_entry:
        return False
    if str(snapshot.get("runtime_script_sha256") or "") != current_entry:
        return False
    return True
