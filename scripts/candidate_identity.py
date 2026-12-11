#!/usr/bin/env python3
"""候选身份与证据绑定：把“这次审的是哪个候选”变成可复核的摘要。

最终裁定的有效性只覆盖实际审查的候选。本模块只做本地、确定性计算：

* Git 工作区：HEAD、分支、跟踪树摘要、脏改动逐文件 SHA-256（含未跟踪文件），
  以及这些事实的根摘要 `candidate_sha256`；
* 产物文件：APK 等显式证据文件的 SHA-256；
* 非 Git 目录：显式文件清单的摘要。

它不读网络、不调用模型、不写任何状态；输出是纯 JSON，可交给
`copilot_sol.py review --candidate` 绑定到 SOL 裁定。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys

SCHEMA = "copilot-candidate/v1"


class CandidateError(Exception):
    """候选身份无法计算（仓库损坏、路径不可读等）。"""


def _run_git(workspace: str, args: list[str]) -> tuple[int, bytes]:
    try:
        proc = subprocess.run(["git", "-C", workspace] + args,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=False)
    except OSError as exc:
        raise CandidateError(f"无法执行 git：{exc}") from None
    return proc.returncode, proc.stdout


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _mode_fact(path: str) -> str:
    """工作区文件类型与权限位。

    只比内容会漏掉「可执行位变化」：脚本内容不变、状态字母不变，但交付行为已变。
    这里把类型（普通文件/符号链接）与权限位一并纳入候选指纹。
    """
    try:
        info = os.lstat(path)
    except OSError:
        return ""
    kind = "l" if stat.S_ISLNK(info.st_mode) else (
        "f" if stat.S_ISREG(info.st_mode) else "o")
    return f"{kind}:{stat.S_IMODE(info.st_mode):04o}"


def _canonical(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _parse_status(raw: bytes) -> list[dict]:
    """解析 `git status --porcelain=v1 -z`。

    `-z` 格式下重命名/复制条目是两段：`XY <新路径>\\0<旧路径>\\0`（没有 `->`）。
    必须把紧跟的第二段当作来源路径消费掉，否则来源路径会被误当成一条独立记录
    （旧实现会把 `scripts/cognition_call.py` 解析成 status=`sc`、path=`ipts/...`）。
    """
    chunks = [item for item in raw.split(b"\x00")]
    rows: list[dict] = []
    index = 0
    while index < len(chunks):
        item = chunks[index]
        index += 1
        if not item:
            continue
        text = item.decode("utf-8", errors="replace")
        if len(text) < 4 or text[2] != " ":
            continue
        status, path = text[:2].strip(), text[3:]
        row = {"status": status, "path": path}
        if status[:1] in ("R", "C") and index < len(chunks):
            origin = chunks[index].decode("utf-8", errors="replace")
            index += 1
            if origin:
                row["from"] = origin
        rows.append(row)
    return rows


def _is_git_repo(workspace: str) -> bool:
    """是否为 Git 工作区；只看 `rev-parse --git-dir`，不看是否有提交。"""
    code, _ = _run_git(workspace, ["rev-parse", "--git-dir"])
    return code == 0


def _git_facts(workspace: str) -> dict:
    # 从子目录跑 `git status` 只报该子目录下的改动，所以先定位仓库根，之后所有
    # git 命令都在根上执行；否则根目录文件的改动会完全漏出候选指纹。
    code_root, root_raw = _run_git(workspace, ["rev-parse", "--show-toplevel"])
    if code_root != 0:
        raise CandidateError("git rev-parse --show-toplevel 失败：无法确定仓库根")
    toplevel = root_raw.decode("utf-8", errors="replace").strip()
    if not toplevel:
        raise CandidateError("git rev-parse --show-toplevel 返回空路径")
    code, head = _run_git(toplevel, ["rev-parse", "HEAD"])
    if code != 0:
        raise CandidateError(
            "git rev-parse HEAD 失败：仓库没有提交（HEAD 未出生）或仓库损坏；"
            "无法绑定跟踪树")
    code, branch = _run_git(toplevel, ["rev-parse", "--abbrev-ref", "HEAD"])
    code_status, status_raw = _run_git(
        toplevel, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    if code_status != 0:
        raise CandidateError("git status 失败")
    code_tree, tree_raw = _run_git(toplevel, ["ls-tree", "-r", "-z", "HEAD"])
    if code_tree != 0:
        raise CandidateError("git ls-tree 失败")
    entries = _parse_status(status_raw)
    files: list[dict] = []
    for entry in entries:
        path = entry["path"]
        absolute = os.path.join(toplevel, path)
        if os.path.isfile(absolute):
            files.append({"status": entry["status"], "path": path,
                          "sha256": sha256_file(absolute),
                          "mode": _mode_fact(absolute)})
        else:
            # 删除/重命名来源等路径已不在工作区：只记录状态，不伪报价。
            files.append({"status": entry["status"], "path": path,
                          "sha256": "", "mode": ""})
        if entry.get("from"):
            files.append({"status": "from", "path": entry["from"],
                          "sha256": "", "mode": ""})
    files.sort(key=lambda item: (item["path"], item["status"]))
    return {
        "kind": "git",
        "workspace": toplevel,
        "git_head": head.decode("utf-8", errors="replace").strip(),
        "git_branch": branch.decode("utf-8", errors="replace").strip(),
        "git_status_sha256": _sha256_text(
            status_raw.decode("utf-8", errors="surrogateescape")),
        "tracked_sha256": _sha256_text(
            tree_raw.decode("utf-8", errors="surrogateescape")),
        "changed_files": files,
        "dirty": bool(entries),
    }


def _file_facts(paths: list[str]) -> dict:
    rows: dict[str, str] = {}
    for raw in paths:
        path = os.path.abspath(os.path.expanduser(str(raw)))
        if not os.path.isfile(path):
            raise CandidateError(f"证据文件不存在：{path}")
        rows[path] = sha256_file(path)
    return dict(sorted(rows.items()))


def capture(workspace: str = ".", *, apk: list[str] | None = None,
            files: list[str] | None = None,
            captured_at: str = "") -> dict:
    """计算候选身份摘要；不写任何文件。

    Git 工作区里采集失败一律抛出，不再降级成 `files`：静默降级会让“审的是哪个
    候选”失真。明确不是 Git 仓库时才走 `files` 形态，且必须显式给出证据文件
    （否则身份里没有任何被绑定的内容）。
    """
    root = os.path.abspath(os.path.expanduser(workspace))
    if not os.path.isdir(root):
        raise CandidateError(f"工作区不是目录：{root}")
    facts: dict = {"workspace": root}
    if _is_git_repo(root):
        facts.update(_git_facts(root))
    else:
        if not [item for item in (files or []) if str(item).strip()]:
            raise CandidateError(
                f"{root} 不是 Git 仓库：非 Git 候选必须用 --file 显式绑定证据文件")
        facts.update({"kind": "files", "git_head": "", "git_branch": "",
                      "git_status_sha256": "", "tracked_sha256": "",
                      "changed_files": [], "dirty": False})
    apk_map = _file_facts(apk or [])
    file_map = _file_facts(files or [])
    facts["apk_sha256"] = apk_map
    facts["files"] = file_map
    identity = {
        "kind": facts["kind"],
        "git_head": facts["git_head"],
        "git_branch": facts["git_branch"],
        "git_status_sha256": facts["git_status_sha256"],
        "tracked_sha256": facts["tracked_sha256"],
        "changed_files": [[item["path"], item["status"], item["sha256"],
                           item["mode"]]
                          for item in facts["changed_files"]],
        "apk_sha256": apk_map,
        "files": file_map,
    }
    facts["candidate_sha256"] = _sha256_text(_canonical(identity))
    facts["captured_at"] = captured_at or _now()
    facts["schema"] = SCHEMA
    # 明确摘要覆盖范围：工作区内容（含未跟踪文件）+ 暂存区状态字母 + HEAD 跟踪树；
    # 不覆盖暂存区 blob 内容（`git add` 后的文件以工作区内容入住）。
    facts["covers"] = ("worktree-files+index-status+head-tree+worktree-mode"
                       if facts["kind"] == "git" else "explicit-files")
    return facts


def compare(expected: dict, current: dict) -> dict:
    """比较两个候选身份；返回是否一致及具体差异（用于旧评审失效判定）。"""
    problems: list[str] = []
    if not isinstance(expected, dict) or not isinstance(current, dict):
        return {"same": False, "problems": ["candidate-not-object"],
                "expected": "", "current": ""}
    expected_sha = str(expected.get("candidate_sha256") or "")
    current_sha = str(current.get("candidate_sha256") or "")
    if not expected_sha:
        problems.append("expected-candidate-missing")
    if not current_sha:
        problems.append("current-candidate-missing")
    if expected_sha and current_sha and expected_sha != current_sha:
        problems.append("candidate-changed")
    for key in ("git_head", "git_branch", "tracked_sha256",
                "git_status_sha256", "apk_sha256", "files"):
        if expected.get(key) != current.get(key):
            problems.append(f"changed:{key}")
    return {"same": not problems, "problems": problems,
            "expected": expected_sha, "current": current_sha}


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="candidate_identity.py",
        description="计算并输出候选身份摘要（只读，不调用模型）。")
    parser.add_argument("--workspace", default=".", help="Git 工作区目录")
    parser.add_argument("--apk", action="append", default=[],
                        help="APK 路径（可重复）")
    parser.add_argument("--file", action="append", default=[],
                        help="关键证据文件（可重复）")
    parser.add_argument("--out", default="", help="输出文件；省略则打印到 stdout")
    args = parser.parse_args(argv)
    try:
        candidate = capture(args.workspace, apk=args.apk, files=args.file)
    except CandidateError as exc:
        print(f"candidate-error: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(candidate, ensure_ascii=False, indent=1)
    if args.out:
        target = os.path.abspath(os.path.expanduser(args.out))
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        print(target)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
