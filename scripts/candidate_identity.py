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


def _run_git(workspace: str, args: list[str],
             data: bytes | None = None) -> tuple[int, bytes]:
    try:
        proc = subprocess.run(["git", "-C", workspace] + args, input=data,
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
        # 原始两字符 XY 单独保留：`MM`（暂存与工作区都变）与 ` M` / `M ` 在身份里
        # 都归一成 M，但只有前者的 index blob 内容不被摘要覆盖，需要单独判断。
        row = {"status": status, "path": path, "xy": text[:2]}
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


def _git_root(workspace: str) -> str:
    """定位仓库根：从子目录跑 `git status` 只报该子树，必须以根为基准。"""
    code, raw = _run_git(workspace, ["rev-parse", "--show-toplevel"])
    if code != 0:
        raise CandidateError("git rev-parse --show-toplevel 失败：无法确定仓库根")
    toplevel = raw.decode("utf-8", errors="replace").strip()
    if not toplevel:
        raise CandidateError("git rev-parse --show-toplevel 返回空路径")
    return toplevel


def _status_raw(toplevel: str) -> bytes:
    code, raw = _run_git(
        toplevel, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    if code != 0:
        raise CandidateError("git status 失败")
    return raw


def _symlink_target_sha(path: str) -> str:
    """符号链接的“内容”是链接指向的目标串，而不是目标文件的内容。

    `os.path.isfile` 会跟随链接：悬空链接得到空摘要，指向普通文件的链接会把目标文件
    字节当成候选内容。两种都会让「两个不同目标、同一状态字母」得到同一摘要（暂存目标
    A 与 B 都报 `T `），评审后的重定向就无法被 `review` 的前后漂移检测发现。
    这里按目标串取摘要；读取失败失败关闭。
    """
    try:
        target = os.readlink(os.fsencode(path))
    except OSError as exc:
        raise CandidateError(f"读取符号链接失败：{path}（{exc}）") from None
    return hashlib.sha256(target).hexdigest()


def _git_facts(workspace: str) -> dict:
    # 从子目录跑 `git status` 只报该子目录下的改动，所以先定位仓库根，之后所有
    # git 命令都在根上执行；否则根目录文件的改动会完全漏出候选指纹。
    toplevel = _git_root(workspace)
    code, head = _run_git(toplevel, ["rev-parse", "HEAD"])
    if code != 0:
        raise CandidateError(
            "git rev-parse HEAD 失败：仓库没有提交（HEAD 未出生）或仓库损坏；"
            "无法绑定跟踪树")
    code, branch = _run_git(toplevel, ["rev-parse", "--abbrev-ref", "HEAD"])
    status_raw = _status_raw(toplevel)
    code_tree, tree_raw = _run_git(toplevel, ["ls-tree", "-r", "-z", "HEAD"])
    if code_tree != 0:
        raise CandidateError("git ls-tree 失败")
    entries = _parse_status(status_raw)
    files: list[dict] = []
    for entry in entries:
        path = entry["path"]
        absolute = os.path.join(toplevel, path)
        if os.path.islink(absolute):
            # 链接目标串才是内容；见 `_symlink_target_sha`。
            files.append({"status": entry["status"], "path": path,
                          "sha256": _symlink_target_sha(absolute),
                          "mode": _mode_fact(absolute)})
        elif os.path.isfile(absolute):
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


def _resolve_path(raw: str, base: str) -> str:
    """把证据路径解析成绝对路径：相对路径一律以调用方给定的基准目录为基准。

    不能回退到进程当前工作目录：`--workspace /repo --apk build/app.apk` 从任意
    目录执行都必须绑到 `/repo/build/app.apk`，否则 CWD 下同名文件会被静默绑错。
    """
    path = os.path.expanduser(str(raw))
    if not os.path.isabs(path):
        path = os.path.join(base, path)
    return os.path.abspath(path)


def _file_facts(paths: list[str], base: str) -> dict:
    rows: dict[str, str] = {}
    for raw in paths:
        path = _resolve_path(raw, base)
        if not os.path.isfile(path):
            raise CandidateError(f"证据文件不存在：{path}")
        rows[path] = sha256_file(path)
    return dict(sorted(rows.items()))


def _index_facts(toplevel: str) -> dict[str, tuple[str, str]]:
    """暂存区 stage 0：path → (mode, blob oid)（只读）。"""
    code, raw = _run_git(toplevel, ["ls-files", "-s", "-z", "--stage"])
    if code != 0:
        raise CandidateError("git ls-files 失败：无法读取暂存区内容")
    facts: dict[str, tuple[str, str]] = {}
    for chunk in raw.split(b"\x00"):
        if not chunk:
            continue
        meta, sep, path = chunk.decode(
            "utf-8", errors="surrogateescape").partition("\t")
        fields = meta.split()
        if not sep or len(fields) != 3 or fields[2] != "0":
            continue
        facts[path] = (fields[0], fields[1])
    return facts


def _worktree_blob_oid(toplevel: str, path: str) -> str:
    """工作区路径按 `git add` 的规则算出的 blob oid（只读）。

    符号链接的 blob 是链接目标串，Git 不对它应用过滤；普通文件必须走
    `hash-object --path` 才能与 index 的过滤器结果（CRLF、clean filter）对齐。
    文件缺失或不是可哈希文件返回空串。
    """
    absolute = os.path.join(toplevel, path)
    if os.path.islink(absolute):
        target = os.readlink(os.fsencode(absolute))
        code, raw = _run_git(toplevel, ["hash-object", "--stdin"], data=target)
    elif os.path.isfile(absolute):
        code, raw = _run_git(
            toplevel, ["hash-object", f"--path={path}", "--", path])
    else:
        return ""
    if code != 0:
        # 读不到/无法哈希（EACCES、坏 filter 等）：返回空串，调用方按「与 index
        # 不一致」失败关闭——不能把无法读取的内容当成与暂存一致的证据。
        return ""
    return raw.decode("utf-8", errors="replace").strip()


def _filemode_enabled(toplevel: str) -> bool:
    """`core.fileMode` 为 false 时 Git 忽略可执行位，暂存模式沿用旧值。"""
    code, raw = _run_git(toplevel, ["config", "--bool", "core.fileMode"])
    if code != 0:
        return True
    return raw.decode("utf-8", errors="replace").strip().lower() != "false"


def _symlinks_enabled(toplevel: str) -> bool:
    """`core.symlinks=false` 时 Git 把符号链接检出成“内容是目标串”的普通文件。"""
    code, raw = _run_git(toplevel, ["config", "--bool", "core.symlinks"])
    if code != 0:
        return True
    return raw.decode("utf-8", errors="replace").strip().lower() != "false"


def _head_facts(toplevel: str) -> dict[str, tuple[str, str]]:
    """HEAD 跟踪树：path → (mode, blob/gitlink oid)（只读）。"""
    code, raw = _run_git(toplevel, ["ls-tree", "-r", "-z", "HEAD"])
    if code != 0:
        raise CandidateError("git ls-tree 失败：无法核验 HEAD 模式基准")
    facts: dict[str, tuple[str, str]] = {}
    for chunk in raw.split(b"\x00"):
        if not chunk:
            continue
        meta, sep, path = chunk.decode(
            "utf-8", errors="surrogateescape").partition("\t")
        fields = meta.split()
        if not sep or len(fields) != 3:
            continue
        facts[path] = (fields[0], fields[2])
    return facts


def _worktree_type(toplevel: str, path: str) -> tuple[str, str]:
    """工作区路径的物理类型：missing / unreadable / file / symlink / dir / other。

    固定模式只对符号链接（120000）、目录（160000）有意义；普通文件的执行位
    需要结合 `core.fileMode` 判断，因此这里返回空串，由调用方决定。

    只有 `ENOENT`（确认不存在）才返回 `missing`：`EACCES`、`ENOTDIR`、`ELOOP`
    等其他错误一律 `unreadable`，由调用方失败关闭。把权限不足当成稀疏检出的
    “文件缺失”会让无法读取的内容被当成“有意不检出”而放行。
    """
    try:
        info = os.lstat(os.path.join(toplevel, path))
    except FileNotFoundError:
        return "missing", ""
    except OSError:
        return "unreadable", ""
    if stat.S_ISLNK(info.st_mode):
        return "symlink", "120000"
    if stat.S_ISDIR(info.st_mode):
        return "dir", "160000"
    if stat.S_ISREG(info.st_mode):
        return "file", ""
    return "other", ""


_MAX_SUBMODULE_DEPTH = 4


def _status_raw_strict(toplevel: str) -> bytes:
    """子模块内部状态：不忽略任何嵌套子模块改动。

    `submodule.<name>.ignore`（含 `all`）会让 `git status` 不报告子模块内容
    变化；`--ignore-submodules=none` 显式覆盖该配置，使脏工作区、暂存修改与
    未跟踪文件都出现在输出里。
    """
    code, raw = _run_git(
        toplevel, ["status", "--porcelain=v1", "-z", "--untracked-files=all",
                   "--ignore-submodules=none"])
    if code != 0:
        raise CandidateError("git status 失败：无法核验子模块内部状态")
    return raw


def _hidden_flag_mixed(toplevel: str, index_facts: dict[str, tuple[str, str]],
                       filemode: bool, symlinks: bool,
                       head_facts: dict[str, tuple[str, str]] | None = None
                       ) -> list[str]:
    """assume-unchanged / skip-worktree 掩盖了与 index 不一致的工作区内容。

    这两类标志让 `git status` / `git diff` 不再检查对应文件，评审读取的磁盘
    内容可能既不是 HEAD、也不是随后写入提交的 index 内容。只对带标志的路径
    重算工作区 blob（不做全盘扫描）：

    * skip-worktree 且文件缺失是稀疏检出的正常形态，放行；只有确认 `ENOENT`
      才算缺失（`EACCES` 等其他错误见 `_worktree_type`，失败关闭）；
    * 其他缺失（assume-unchanged 隐藏的删除）失败关闭；
    * 内容或类型与 index 不一致失败关闭；
    * `core.symlinks=false` 下的普通文件占位只有在 HEAD 同路径也是 `120000`
      时才能证明它是链接（新增/改类型的路径无法区分普通文件与符号链接）；
    * gitlink 交给三路指针与递归核验，不在这里按 blob 比较。

    `head_facts` 缺省时按需读取一次（子模块内没有便宜的现成副本）。
    """
    code, raw = _run_git(toplevel, ["ls-files", "-v", "-z"])
    if code != 0:
        raise CandidateError("git ls-files -v 失败：无法核验隐藏标志")
    mixed: list[str] = []
    for chunk in raw.split(b"\x00"):
        if not chunk:
            continue
        text = chunk.decode("utf-8", errors="surrogateescape")
        if len(text) < 3:
            continue
        tag, path = text[0], text[2:]
        if not path:
            continue
        skip_worktree = tag in ("S", "s")
        assume_unchanged = tag.islower()     # 小写标签 = assume-unchanged
        if not (skip_worktree or assume_unchanged):
            continue
        staged = index_facts.get(path)
        if staged is None:
            mixed.append(path)
            continue
        mode, oid = staged
        if mode == "160000":
            continue                         # 由 `_submodule_mixed` 三路核验
        physical, fixed_mode = _worktree_type(toplevel, path)
        if physical == "missing":
            if skip_worktree and not assume_unchanged:
                continue                     # 稀疏检出：索引内容有意不检出
            mixed.append(path)
            continue
        if physical in ("dir", "other", "unreadable"):
            mixed.append(path)
            continue
        if physical == "symlink":
            if mode != fixed_mode:
                mixed.append(path)
                continue
        elif mode == "120000":
            if symlinks:
                mixed.append(path)
                continue
            if head_facts is None:
                head_facts = _head_facts(toplevel)
            if head_facts.get(path, (None, ""))[0] != "120000":
                mixed.append(path)
                continue
        elif mode in ("100644", "100755"):
            if filemode:
                try:
                    info = os.stat(os.path.join(toplevel, path))
                except OSError:
                    mixed.append(path)
                    continue
                expected = "100755" if info.st_mode & 0o100 else "100644"
                if expected != mode:
                    mixed.append(path)
                    continue
        else:
            mixed.append(path)
            continue
        if _worktree_blob_oid(toplevel, path) != oid:
            mixed.append(path)
    return mixed


def _submodule_content_mixed(repo: str, depth: int) -> bool:
    """子模块目录内部是否可证明「评审内容 == 提交内容」。

    父仓库 porcelain 只看得到子模块指针与（受 ignore 配置影响的）粗粒度脏
    标记，读不到子模块内部的 index/工作区关系；这里直接在子模块仓库上核验：

    * 内部 `git status` 有任何条目（暂存修改、未暂存修改、未跟踪非忽略文件、
      嵌套子模块改动）即失败关闭；
    * 隐藏标志下的跟踪文件与 index 不一致（见 `_hidden_flag_mixed`）；
    * 嵌套 gitlink 三路不一致、未初始化或无法读取；
    * 超过递归深度同样失败关闭。
    """
    if depth > _MAX_SUBMODULE_DEPTH:
        return True
    if _status_raw_strict(repo):
        return True
    index_facts = _index_facts(repo)
    if _hidden_flag_mixed(repo, index_facts, _filemode_enabled(repo),
                          _symlinks_enabled(repo)):
        return True
    if not any(mode == "160000" for mode, _ in index_facts.values()):
        return False
    return bool(_submodule_mixed(repo, index_facts, _head_facts(repo), depth))


def _submodule_mixed(toplevel: str,
                     index_facts: dict[str, tuple[str, str]],
                     head_facts: dict[str, tuple[str, str]],
                     depth: int = 0) -> list[str]:
    """子模块 gitlink 的内容一致性（父 HEAD / index / 子模块 HEAD / 内部状态）。

    V1 摘要不记录子模块目录里的指针 SHA 与内容（`_git_facts` 对目录只记状态），
    因此无法证明「评审看到的内容」与「提交会写入的 gitlink」一致时必须失败关闭：

    * index 与父 HEAD 的 gitlink 不同（新增或已暂存新指针）；
    * 子模块目录缺失（`git commit -a` 会把删除写入提交）；
    * 路径存在但不是目录 / 是符号链接（类型不可证明）；
    * 子模块未初始化（目录存在但不是仓库），或仓库上层不是该目录本身；
    * 已初始化但读不到 HEAD；
    * 子模块 HEAD 与 index 指针不同（移指针但未暂存）；
    * 子模块内部 index/工作区/嵌套 gitlink 不一致（`_submodule_content_mixed`），
      包括 `submodule.<name>.ignore=all` 隐藏的脏工作区。

    干净、已初始化且内部一致的子模块正常放行。
    """
    mixed: list[str] = []
    for path, (mode, oid) in index_facts.items():
        if mode != "160000":
            continue
        head = head_facts.get(path)
        if head is None or head[0] != "160000" or head[1] != oid:
            mixed.append(path)
            continue
        absolute = os.path.join(toplevel, path)
        if not os.path.lexists(absolute):
            mixed.append(path)
            continue
        if os.path.islink(absolute) or not os.path.isdir(absolute):
            mixed.append(path)
            continue
        # 未初始化的子模块目录会让 `git -C sub ...` 向上发现父仓库，因此
        # 必须核对仓库顶层是否就是子模块目录本身，不能只看 `--git-dir` 成败。
        code_top, raw_top = _run_git(absolute, ["rev-parse", "--show-toplevel"])
        if code_top != 0:
            mixed.append(path)          # 不是仓库：未初始化，内容不可证明
            continue
        top = raw_top.decode("utf-8", errors="surrogateescape").strip()
        if not top or os.path.realpath(top) != os.path.realpath(absolute):
            mixed.append(path)          # 发现的是上层仓库：未初始化
            continue
        code_head, raw = _run_git(absolute, ["rev-parse", "HEAD"])
        if code_head != 0:
            mixed.append(path)          # 已初始化但没有可核验的 HEAD
            continue
        if raw.decode("utf-8", errors="replace").strip() != oid:
            mixed.append(path)
            continue
        if _submodule_content_mixed(absolute, depth + 1):
            mixed.append(path)
    return mixed


def index_worktree_mixed(workspace: str = ".") -> list[str]:
    """返回暂存区内容未被候选摘要覆盖的路径（只读）。

    V1 摘要覆盖工作区内容、状态字母与 HEAD 树，不覆盖 index blob、index 模式
    与子模块工作区指针。以下情况会让随后提交的内容与评审看到的内容不同：

    * 两侧都变（`MM`、`AM`、`AD`、`MD`、`RM`、`TM`、冲突 `UU`/`DU`……）：
      index blob 既不是 HEAD 也不是工作区；
    * 单侧暂存（`M `/`A `/`R `/`T `）但工作区内容或模式与 index 不同：正常
      porcelain 只会报 ` M`，`assume-unchanged`/`skip-worktree` 会把这种差异隐藏成
      单侧状态，所以按 `git hash-object` 重算工作区 blob，再与暂存区 oid 核对；
    * `core.fileMode=false` 时无法从物理执行位证明 index 模式：已有路径以 HEAD
      同路径模式为基准，新增文件以 Git 默认 100644 为基准，其他暂存模式失败关闭；
    * `core.symlinks=false` 时普通文件是 `120000` 的占位检出：只有 HEAD 同路径
      也是 `120000` 才能证明链接身份；新增路径或改类型失败关闭（否则同一工作区
      可按 100644 / 120000 提交成不同对象而摘要相同）；
    * 路径无法读取（`EACCES`、`ENOTDIR`、`ELOOP` 等）与目录/特殊文件一样失败
      关闭：只有确认 `ENOENT` 才按缺失处理，不能把权限错误当成稀疏检出；
    * 带 assume-unchanged / skip-worktree 标志的跟踪文件与 index 不一致
      （`git status` 不检查这些文件，评审会读到未绑定内容；稀疏检出除外）；
    * 子模块 gitlink：父 HEAD / index / 子模块 HEAD 三路不一致，或子模块内部
      存在暂存/未暂存/未跟踪/隐藏改动与不可证明的嵌套 gitlink 时失败关闭
      （见 `_submodule_mixed` 与 `_submodule_content_mixed`）。

    删除类（`D `）没有隐藏的第三份内容：提交内容就是“不存在”，状态字母已完整
    表达。`??` / `!!` 不是暂存态，排除。非删除条目却取不到 stage-0 时同样
    失败关闭（`D ` 是唯一允许的“无 stage-0”暂存态）。

    FINAL REVIEW 在这类状态下失败关闭（见 `copilot_sol.cmd_review`），不改变身份
    Schema、不影响历史 `verify`。
    """
    if not _is_git_repo(workspace):
        return []
    toplevel = _git_root(workspace)
    entries = _parse_status(_status_raw(toplevel))
    index_facts = _index_facts(toplevel)
    filemode = _filemode_enabled(toplevel)
    symlinks = _symlinks_enabled(toplevel)
    need_head = (not filemode) or (not symlinks) or any(
        mode == "160000" for mode, _ in index_facts.values())
    head_facts = _head_facts(toplevel) if need_head else {}
    mixed: list[str] = []
    for entry in entries:
        xy = str(entry.get("xy") or "")
        path = str(entry.get("path") or "")
        if len(xy) != 2 or xy in ("??", "!!") or xy[0] == " " or not path:
            continue
        if xy[1] != " ":
            mixed.append(path)          # 两侧都变
            continue
        staged = index_facts.get(path)
        if staged is None:
            if xy[0] == "D":
                continue                # 暂存的删除：没有 blob 可隐藏
            mixed.append(path)          # 非删除却没有 stage-0：失败关闭
            continue
        staged_mode, staged_oid = staged
        if staged_mode == "160000":
            # 子模块 gitlink 的提交内容不进候选摘要，无法按 blob 核验。
            mixed.append(path)
            continue
        physical, fixed_mode = _worktree_type(toplevel, path)
        if physical in ("missing", "dir", "other", "unreadable"):
            # 工作区缺失/目录/特殊文件/无法读取：无法按 blob 证明暂存内容。
            mixed.append(path)
            continue
        if physical == "symlink":
            if staged_mode != fixed_mode:
                mixed.append(path)
                continue
        elif staged_mode == "120000":
            # 普通文件对 index 120000：只有 core.symlinks=false 的占位检出
            # 是正常状态（文件内容就是链接目标串），且必须由 HEAD 同路径历史
            # 模式证明它本来就是链接。新增路径或 HEAD 不是 120000 时，同一
            # 工作区内容可以分别以 100644 / 120000 暂存并提交成不同对象，
            # 摘要却相同——无法证明链接身份，失败关闭。
            if symlinks:
                mixed.append(path)
                continue
            if head_facts.get(path, (None, ""))[0] != "120000":
                mixed.append(path)
                continue
        elif staged_mode in ("100644", "100755"):
            if filemode:
                try:
                    info = os.stat(os.path.join(toplevel, path))
                except OSError:
                    mixed.append(path)
                    continue
                expected = "100755" if info.st_mode & 0o100 else "100644"
                if expected != staged_mode:
                    mixed.append(path)
                    continue
            else:
                baseline = head_facts.get(path, (None, ""))[0]
                if baseline is None:
                    allowed = "100644"   # Git 对新增普通文件的默认模式
                elif baseline in ("100644", "100755"):
                    allowed = baseline   # 已有路径以 HEAD 模式为唯一基准
                else:
                    # HEAD 是链接/gitlink、index 却是普通文件：类型变化
                    # 无法从物理执行位证明，失败关闭。
                    mixed.append(path)
                    continue
                if staged_mode != allowed:
                    mixed.append(path)
                    continue
        else:
            mixed.append(path)
            continue
        if _worktree_blob_oid(toplevel, path) != staged_oid:
            mixed.append(path)          # 单侧状态但工作区与暂存内容不一致
    mixed.extend(_hidden_flag_mixed(toplevel, index_facts, filemode, symlinks,
                                    head_facts))
    mixed.extend(_submodule_mixed(toplevel, index_facts, head_facts))
    return sorted(set(item for item in mixed if item))


def capture(workspace: str = ".", *, apk: list[str] | None = None,
            files: list[str] | None = None,
            captured_at: str = "") -> dict:
    """计算候选身份摘要；不写任何文件。

    Git 工作区里采集失败一律抛出，不再降级成 `files`：静默降级会让“审的是哪个
    候选”失真。明确不是 Git 仓库时才走 `files` 形态，且必须用 `--file` 或
    `--apk` 显式绑定证据文件（否则身份里没有任何被绑定的内容）。

    `apk` / `files` 中的相对路径以候选基准目录为基准：Git 工作区是仓库根，非 Git
    目录是给定工作区目录；绝对路径保持原样。
    """
    root = os.path.abspath(os.path.expanduser(workspace))
    if not os.path.isdir(root):
        raise CandidateError(f"工作区不是目录：{root}")
    if _is_git_repo(root):
        facts: dict = {"workspace": root}
        facts.update(_git_facts(root))
    else:
        if (not [item for item in (files or []) if str(item).strip()]
                and not [item for item in (apk or []) if str(item).strip()]):
            raise CandidateError(
                f"{root} 不是 Git 仓库：非 Git 候选必须用 --file 或 --apk "
                "显式绑定证据文件")
        facts = {"kind": "files", "workspace": root, "git_head": "",
                 "git_branch": "", "git_status_sha256": "",
                 "tracked_sha256": "", "changed_files": [], "dirty": False}
    base = str(facts["workspace"])
    apk_map = _file_facts(apk or [], base)
    file_map = _file_facts(files or [], base)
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
