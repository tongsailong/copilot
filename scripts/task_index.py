#!/usr/bin/env python3
"""新会话只读指针的求值索引（v10.1）。

SessionStart 的普通新会话只需要“存在哪些未闭合任务”的只读摘要，v10.0 却每次都把
全部 `state.json`（实测 113 个、53MB）解析一遍并跑 `governance.evaluate`
（冷 442ms / 热 214ms）。这里把**已经算出来的只读投影**连同输入文件的 stat 签名
写入一个可重建的索引文件：

* 索引不是第二份任务状态：Stop 的强制口径仍以 `state.json` 为准，索引只服务于
  SessionStart 的只读指针；
* 每次命中前都用 `state.json`、收件箱文件的 mtime+size 校验；任何输入变化（或索引
  缺失、损坏、版本不符）都对该任务重新求值，未命中的任务仍走完整路径；
* 索引写失败、读失败一律退化为全量求值，不阻断注入，也不改变判定。

因此“加速”只来自跳过未变化任务，不会改变任何一行指针文本：同一份输入必须得到与
全量求值完全相同的结果。
"""
from __future__ import annotations

import os

import dot_store as STORE

INDEX_SCHEMA = "copilot-task-index/v1"
INDEX_FILE = ".readonly-index.json"
TASKS_DIR = ".copilot-tasks"


def index_path(root: str) -> str:
    """索引落在 `.copilot-tasks/` 内：该目录已被 .gitignore 覆盖。

    放在工作区根会让每次 SessionStart 在用户仓库里造出一个未跟踪文件
    （`.gitignore` 只忽略 `.copilot-tasks/`），污染 `git status` 并可能被误提交。
    """
    return os.path.join(root, TASKS_DIR, INDEX_FILE)


def signature(state_path: str, inbox_path: str = "") -> dict | None:
    """输入文件的 stat 签名；状态文件不存在时返回 None。"""
    try:
        stat = os.stat(state_path)
    except OSError:
        return None
    sig = {"state": [int(stat.st_mtime_ns), int(stat.st_size)], "inbox": None}
    if inbox_path:
        try:
            inbox = os.stat(inbox_path)
        except OSError:
            sig["inbox"] = None
        else:
            sig["inbox"] = [int(inbox.st_mtime_ns), int(inbox.st_size)]
    return sig


def load(root: str) -> dict:
    """读索引；缺失/损坏/版本不符都返回空索引（调用方随后全量求值）。"""
    try:
        data = STORE.load_json(index_path(root), {})
    except (STORE.DotError, OSError):
        return {"schema": INDEX_SCHEMA, "tasks": {}}
    if not isinstance(data, dict) or data.get("schema") != INDEX_SCHEMA:
        return {"schema": INDEX_SCHEMA, "tasks": {}}
    tasks = data.get("tasks")
    if not isinstance(tasks, dict):
        tasks = {}
    return {"schema": INDEX_SCHEMA, "tasks": tasks}


def lookup(cache: dict, name: str, sig: dict | None) -> dict | None:
    """签名完全一致才命中；否则返回 None（该任务必须重新求值）。"""
    if not sig:
        return None
    entry = (cache.get("tasks") or {}).get(name)
    if not isinstance(entry, dict):
        return None
    if entry.get("sig") != sig:
        return None
    return entry


def store(cache: dict, name: str, sig: dict | None, entry: dict) -> None:
    if not sig:
        return
    entry = dict(entry)
    entry["sig"] = sig
    cache.setdefault("tasks", {})[name] = entry


def save(root: str, cache: dict, *, keep: set[str] | None = None) -> bool:
    """原子写回；只保留仍然存在的任务目录。失败返回 False（不影响注入）。"""
    tasks = cache.get("tasks")
    if not isinstance(tasks, dict):
        return False
    if keep is not None:
        cache["tasks"] = {name: row for name, row in tasks.items()
                          if name in keep}
    cache["schema"] = INDEX_SCHEMA
    cache["updated_at"] = STORE.now_iso()
    try:
        STORE.ensure_dir(os.path.dirname(index_path(root)))
        STORE.write_json_atomic(index_path(root), cache)
    except (OSError, STORE.DotError):
        return False
    return True
