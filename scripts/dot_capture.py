#!/usr/bin/env python3
"""Dot 通信文本的任务作用域落地（v10.3，C11/C12）。

根因（实测）：页面对 `127.0.0.1` 的 `fetch` 被 CSP/PNA 拦，历史绕法是

* 页面 `Blob → objectURL → 下载`：文件落到浏览器默认下载目录（本机为桌面），
  每次收发都新增 sent/reply/final 文本；
* 表单 POST 到 `target="_blank"` 的临时接收端：每次捕获新开一个空白标签。

两条路都随通信次数线性增长。本模块给出确定性替代：文本直接写入任务作用域的
`<dot_root>/bridge/capture/`，页面侧与本地侧用同一个规范化 SHA 对账。

* `serve`：一次性 loopback 接收端；写盘后按页面声明 SHA 校验；达到捕获数或
  空闲超时即退出——**不是常驻服务**，不监听公网，不给浏览器下载。
* `store`：浏览器之外已拿到文本（例如 read_text/eval 结果）时写入同一目录。
* `verify`：规范化（`\r\n` → `\n`）后比对 SHA，两侧口径一致。
* `prune`：只删除已 DISPOSED 且正文 SHA 与请求台账一致的捕获文件；`--apply`
  才真删，默认只报告。

安全边界：只写 `bridge/capture/`（真实路径必须落在 dot_root 内），拒绝越界
request_id，限制单条大小；不读凭据、不联网、不调用模型。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

import dot_bridge as BRIDGE
import dot_store as STORE

CAPTURE_SCHEMA = "copilot-dot-capture/v1"
CAPTURE_KINDS = ("sent", "reply", "final", "other")
MAX_BODY = 4 * 1024 * 1024
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")


def capture_dir(root: str | None = None) -> str:
    base = root or STORE.dot_root()
    return os.path.join(base, "bridge", "capture")


def normalize_text(text: str) -> str:
    """表单 POST 会把 `\\n` 规范化成 `\\r\\n`；两侧都先收敛成 `\\n` 再算 SHA。"""
    return str(text or "").replace("\r\n", "\n")


def text_sha(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def _safe_id(value: str, *, field: str) -> str:
    text = str(value or "").strip()
    if not _SAFE_ID.match(text):
        raise STORE.DotError(f"{field} 非法（只允许字母数字与 _.-，≤120）：{value!r}")
    return text


def capture_path(root: str | None, request_id: str, kind: str) -> str:
    kind = kind if kind in CAPTURE_KINDS else "other"
    name = f"{_safe_id(request_id, field='request_id')}-{kind}.txt"
    path = os.path.join(capture_dir(root), name)
    base = os.path.realpath(capture_dir(root))
    parent = os.path.realpath(os.path.dirname(path))
    if parent != base:
        raise STORE.DotError(f"捕获路径越界：{path}")
    return path


def store_capture(root: str | None, *, request_id: str, kind: str, text: str,
                  expected_sha: str = "") -> dict:
    """把文本写入任务作用域目录；返回规范化 SHA、长度与是否与声明一致。"""
    normalized = normalize_text(text)
    digest = text_sha(normalized)
    path = capture_path(root, request_id, kind)
    STORE.ensure_dir(os.path.dirname(path))
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalized)
    return {
        "schema": CAPTURE_SCHEMA,
        "ok": True,
        "path": path,
        "kind": kind if kind in CAPTURE_KINDS else "other",
        "request_id": request_id,
        "sha256": digest,
        "length": len(normalized),
        "match": (digest == str(expected_sha or "").strip().lower()
                  if expected_sha else None),
    }


class _Handler(BaseHTTPRequestHandler):
    server_version = "dot-capture/1"

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._reply(413, {"ok": False, "error": "body 为空或过大"})
            return
        raw = self.rfile.read(length)
        form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
        text = (form.get("text") or [""])[0]
        request_id = (form.get("request_id") or [""])[0]
        kind = (form.get("kind") or ["other"])[0]
        expected = (form.get("sha256") or [""])[0]
        try:
            record = store_capture(self.server.workspace, request_id=request_id,
                                   kind=kind, text=text, expected_sha=expected)
        except STORE.DotError as exc:
            self._reply(400, {"ok": False, "error": str(exc)})
            return
        if record["match"] is False:
            # 页面侧 SHA 与本地规范化 SHA 不一致：文件保留供核对，但明确拒绝入账。
            self._reply(409, dict(record, ok=False,
                                  error="页面 SHA 与本地规范化 SHA 不一致"))
        else:
            self._reply(200, record)
        self.server.captured += 1

    def do_GET(self):  # noqa: N802
        # 只读探测页：不返回任何任务数据，也不触发下载。
        body = json.dumps({"ok": True, "service": "dot-capture",
                           "usage": "POST text+request_id+kind"}, ensure_ascii=False)
        self._reply(200, body, content_type="application/json; charset=utf-8")

    def _reply(self, code: int, payload: dict, *,
               content_type: str = "application/json; charset=utf-8") -> None:
        body = (payload if isinstance(payload, str)
                else json.dumps(payload, ensure_ascii=False)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "null")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):  # 不写 stderr 噪音
        pass


def serve(root: str | None, *, port: int = 0, max_captures: int = 1,
          idle_timeout: float = 180.0) -> dict:
    """一次性接收端：达到捕获数或空闲超时退出（非常驻服务）。"""
    if max_captures < 1:
        raise STORE.DotError("--max-captures 至少为 1")
    workspace = root or STORE.dot_root()
    STORE.ensure_dir(capture_dir(workspace))
    server = HTTPServer(("127.0.0.1", int(port)), _Handler)
    server.workspace = workspace
    server.captured = 0
    server.timeout = 1.0
    deadline = time.monotonic() + max(1.0, float(idle_timeout))
    actual = server.server_address[1]
    print(json.dumps({"ok": True, "event": "listening", "port": actual,
                      "dir": capture_dir(workspace),
                      "max_captures": max_captures,
                      "idle_timeout": float(idle_timeout)},
                     ensure_ascii=False), flush=True)
    try:
        while server.captured < max_captures and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    return {"ok": server.captured > 0, "captured": server.captured,
            "port": actual, "dir": capture_dir(workspace),
            "reason": ("captured" if server.captured >= max_captures
                       else "idle-timeout")}


def _request_header(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line.startswith("["):
                return ""
            match = re.search(r"\[COPILOT-REQ:([A-Za-z0-9_.-]+)\]", line)
            if match:
                return match.group(1)
    return ""


def prune(root: str | None, *, apply: bool = False) -> dict:
    """只清理已 DISPOSED 且正文 SHA 与请求台账一致的捕获文件。"""
    workspace = root or STORE.dot_root()
    directory = capture_dir(workspace)
    rows: list[dict] = []
    removed: list[str] = []
    kept: list[dict] = []
    if not os.path.isdir(directory):
        return {"ok": True, "dir": directory, "candidates": [], "removed": [],
                "kept": [], "applied": bool(apply)}
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".txt"):
            continue
        path = os.path.join(directory, name)
        stem = name[:-len(".txt")]
        if "-" not in stem:
            kept.append({"path": path, "reason": "文件名无法解析请求标识"})
            continue
        request_id, kind = stem.rsplit("-", 1)
        if not _SAFE_ID.match(request_id):
            kept.append({"path": path, "reason": "文件名无法解析请求标识"})
            continue
        if kind not in CAPTURE_KINDS:
            kept.append({"path": path, "reason": "文件名无法解析正文类型"})
            continue
        try:
            request = BRIDGE.load_request(workspace, request_id)
        except STORE.DotError:
            request = None
        if not request:
            kept.append({"path": path, "reason": "请求台账中不存在该 request_id"})
            continue
        if str(request.get("state") or "") != "DISPOSED":
            kept.append({"path": path, "reason": "请求未 DISPOSED"})
            continue
        digest = STORE.sha256_file(path)
        with open(path, "r", encoding="utf-8", newline="") as handle:
            text = handle.read()
        # 台账里的发送摘要按 normalize_message 口径；回执摘要按原始字节。
        local = {digest, STORE.sha256_text(STORE.normalize_message(text))}
        message = request.get("message") or {}
        # 摘要按正文类型绑定对应台账字段（v10.3 REVIEW F2）：发送稿只比发送摘要，
        # 回执只比回执摘要；final/other 没有台账摘要槽，一律保留，绝不因“同请求
        # 另一类型正文的 SHA 恰好相同”而被清理。
        recorded: set[str] = set()
        if kind == "sent":
            recorded = {
                str(message.get(key) or "").lower()
                for key in ("sha256", "sha256_equivalent", "rendered_sha256")
            }
        elif kind == "reply":
            recorded = {str(((request.get("reply") or {}).get("sha256")
                             or "")).lower()}
        recorded.discard("")
        if not recorded:
            kept.append({"path": path,
                         "reason": f"{kind} 类型没有对应台账摘要，保留不删"})
            continue
        if not (local & recorded):
            kept.append({"path": path,
                         "reason": "SHA 与请求台账不一致（保留供核对）"})
            continue
        rows.append({"path": path, "request_id": request_id, "sha256": digest})
        if apply:
            os.remove(path)
            removed.append(path)
    return {"ok": True, "dir": directory, "candidates": rows,
            "removed": removed, "kept": kept, "applied": bool(apply)}


def _cmd_store(args) -> dict:
    if args.text_file:
        with open(args.text_file, "r", encoding="utf-8", newline="") as handle:
            text = handle.read()
    elif args.text:
        text = args.text
    else:
        text = sys.stdin.read()
    return store_capture(args.root, request_id=args.request_id, kind=args.kind,
                         text=text, expected_sha=args.sha256)


def _cmd_verify(args) -> dict:
    with open(args.file, "r", encoding="utf-8", newline="") as handle:
        text = handle.read()
    digest = text_sha(text)
    return {"ok": True, "file": args.file, "sha256": digest,
            "match": digest == str(args.sha256 or "").strip().lower()}


def _cmd_prune(args) -> dict:
    return prune(args.root, apply=bool(args.apply))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dot 通信文本任务作用域落地")
    parser.add_argument("--root", default="", help="工作区（默认当前目录）")
    sub = parser.add_subparsers(dest="group", required=True)

    p = sub.add_parser("serve", help="一次性 loopback 接收端")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--max-captures", type=int, default=1)
    p.add_argument("--idle-timeout", type=float, default=180.0)

    p = sub.add_parser("store", help="把文本写入任务作用域目录")
    p.add_argument("--request-id", required=True)
    p.add_argument("--kind", default="other", choices=CAPTURE_KINDS)
    p.add_argument("--text", default="")
    p.add_argument("--text-file", default="")
    p.add_argument("--sha256", default="")

    p = sub.add_parser("verify", help="规范化后比对 SHA")
    p.add_argument("--file", required=True)
    p.add_argument("--sha256", required=True)

    p = sub.add_parser("prune", help="清理已 DISPOSED 且已持久化的捕获文件")
    p.add_argument("--apply", action="store_true")

    args = parser.parse_args(argv)
    # 省略 --root 时由 dot_store 从当前目录向上找工作区，不猜测别的路径。
    # 库函数按 `<workspace>/.copilot-tasks/.dot` 工作；CLI 的 --root 是工作区，
    # 因此这里显式解析成 dot root（也容忍直接传 dot root，避免写出仓库根）。
    if args.root:
        workspace = os.path.abspath(os.path.expanduser(args.root))
        if os.path.basename(workspace) != ".dot":
            workspace = STORE.dot_root(workspace)
        args.root = workspace
    else:
        args.root = ""
    if args.group == "serve":
        result = serve(args.root, port=args.port,
                       max_captures=args.max_captures,
                       idle_timeout=args.idle_timeout)
    elif args.group == "store":
        result = _cmd_store(args)
    elif args.group == "verify":
        result = _cmd_verify(args)
    else:
        result = _cmd_prune(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 2


if __name__ == "__main__":
    raise SystemExit(main())
