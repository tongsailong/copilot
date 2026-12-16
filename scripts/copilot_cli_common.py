#!/usr/bin/env python3
"""Copilot CLI copilot_cli_common module (V13.0.0 split)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone

__version__ = "13.0.0"


class CliUsageError(Exception):
    """用户输入/参数错误：统一退出码 2，不再用字符串 SystemExit 落成 1。

    只承接“调用方给了坏输入”这一层；运行期占用、绑定状态损坏、候选漂移等
    现场问题仍按各自专用退出码处理，避免把内部故障误报成用法错误。
    """


class BindingStateError(Exception):
    """首次绑定登记区不可读/结构未知/身份冲突：拒绝发送，退出码 9。"""


class CliFsError(Exception):
    """文件系统与持久化 I/O 错误：统一退出码 7（审计/记录写入失败）。

    只承接“读写磁盘失败”这一层：输入解码错误仍属调用方输入问题（退出码 2），
    绑定登记/锁冲突等既有专用错误仍走各自退出码。调用点显式转换，不在 main
    里泛捕 `OSError`，避免把程序缺陷也伪装成 I/O 失败。
    """


AUTHORIZATION_BOUNDARY = (
    "FINAL REVIEW PASS 仅为工程质量裁定，不产生 COMMIT / PUSH / PR / MERGE / "
    "RELEASE / DEPLOY 或任何新的操作授权；这些动作仍须由用户分别授权。")


CAPABILITY_BOUNDARY = (
    "零工具：评审者不能执行命令、读取仓库、重算 SHA-256 或复算 HTTP 信封；"
    "材料是唯一依据。",
    "单轮：不能追问；材料缺失只能写进 unverified，或在 blocked 的 next_actions "
    "中列出需要用户决定/提供的事项。",
    "一次给全：同一份材料能判断的发现必须在同一次裁定内全部给出，不得分批保留。",
)


EVIDENCE_MARKERS = {
    "candidate_sha256": "候选身份摘要",
    "materials_sha256": "材料摘要",
    "reply_sha256": "回复原文摘要",
    "requested_model": "请求模型",
    "actual_model": "实际模型回显",
    "fallback": "兜底标记",
    "request_key": "请求指纹",
    "Ran ": "测试原始输出",
    "release_conditions": "解除条件",
}


def read_text(path: str, label: str) -> str:
    """读取调用方输入文本。

    错误分类按既有退出码契约：非 UTF-8 属于输入解码错误（2）；文件不存在、
    权限不足与其他读取失败属于文件系统 I/O 错误（7）。两条路径都不允许把
    Python traceback 暴露给用户。
    """
    if path == "-":
        try:
            return sys.stdin.read()
        except UnicodeDecodeError as exc:
            raise CliUsageError(
                f"{label} 从 stdin 读到的内容不是 UTF-8 文本（{exc.reason}，"
                f"位置 {exc.start}）：请改为 UTF-8 输入") from None
        except OSError as exc:
            raise CliFsError(f"{label} 读取 stdin 失败：{exc}") from None
    resolved = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(resolved):
        raise CliFsError(f"{label} 不存在或不是普通文件：{resolved}")
    try:
        with open(resolved, "r", encoding="utf-8") as handle:
            return handle.read()
    except UnicodeDecodeError as exc:
        raise CliUsageError(
            f"{label} 不是 UTF-8 文本（{exc.reason}，位置 {exc.start}）："
            f"请转成 UTF-8 后重试：{resolved}") from None
    except OSError as exc:
        raise CliFsError(f"{label} 读取失败：{resolved}：{exc}") from None


def read_materials(paths: list[str]) -> str:
    chunks: list[str] = []
    for path in paths:
        text = read_text(path, "--materials")
        if len(paths) > 1:
            chunks.append(f"### 材料：{os.path.basename(path) or path}\n\n{text}")
        else:
            chunks.append(text)
    materials = "\n\n".join(chunks)
    # 空材料不能靠“拼装后的提示词”间接兜底：提示词自带模板，永远非空。
    if not materials.strip():
        raise CliUsageError("--materials 为空：CONSULT/REVIEW 必须提供实际工程材料。")
    return materials


def read_json(path: str, label: str) -> dict:
    text = read_text(path, label)
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise CliUsageError(f"{label} 不是合法 JSON：{exc}")
    if not isinstance(value, dict):
        raise CliUsageError(f"{label} 必须是 JSON 对象")
    return value


def require_force_reason(args: argparse.Namespace) -> None:
    """强制重跑必须说明“哪里变了”：没有理由的 --force 是重复付费与重复评审的入口。"""
    if getattr(args, "force", False) and not str(args.reason or "").strip():
        print(
            "sol-error: force_reason_required: --force 必须同时给出 --reason：写明材料/"
            "候选/条件/问题相较上次的实质变化点（只改措辞、只重跑同一份材料不构成"
            "变化点）。未发送请求。", file=sys.stderr)
        raise SystemExit(2)


def _stamp() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _out_dir(path: str) -> str:
    target = os.path.abspath(os.path.expanduser(path or DEFAULT_OUT))
    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        raise CliFsError(f"输出目录不可用（创建失败）：{target}：{exc}") from None
    return target


def _file_sha256(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ""


