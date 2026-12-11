#!/usr/bin/env python3
"""sync_runtime.py — Copilot 源码 → ZCode 运行时副本的单向同步工具。

唯一源码：本仓库（`Project/copilot`）。运行时副本是构建产物：

    ~/.zcode/skills/copilot        ← SKILL.md、scripts/、references/

旧 Reviewer 全局 Profile 已退役；工作区只读权限载体
（`.zcode/agents/independent-readonly.md`）属于项目工作区配置，不属于本工具的
分发范围。

用法：

    python3 scripts-sync/sync_runtime.py --check
    python3 scripts-sync/sync_runtime.py --apply
    python3 scripts-sync/sync_runtime.py --apply --prune --prune-from OLD.sha256
    python3 scripts-sync/sync_runtime.py --baseline

退出码：0 = 一致或写入成功；1 = 存在漂移或写入失败；2 = 参数、路径或安全校验错误。

默认不删除运行时多出的文件；`--prune` 必须与 `--apply` 和 `--prune-from`
（旧版受管清单）一起显式使用，且只删除清单内、内容未被本地改动的退役文件。
默认同步**只写受管文件**：不写 `__pycache__` 等构建产物，也不触碰运行时多出的未受管
文件；同步的写入范围因此可以逐文件核对。

分发范围：只允许 SKILL.md、scripts/、references/。
tests/、docs/、manifests/、scripts-sync/、README.md、AGENTS.md 属于源码仓库的
开发与项目管理内容，不进入运行时。`.env*`、凭据、`.audit/` 审计日志、`__pycache__`、
临时状态和符号链接一律不同步——`.audit/` 即使出现在运行时目标里也会被忽略且不会被
`--prune` 删除。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_SKILL_DEST = "~/.zcode/skills/copilot"

# 参与分发的 Skill 顶层条目；其余源码目录/文件不进入运行时。
DISTRIBUTED_TOP = ("SKILL.md", "scripts", "references")
BASELINE_PATH = "manifests/source-baseline.sha256"

# 运行时目标里允许存在但不受管理的目录：不参与比较，也不会被 --prune 删除。
SKIP_DIR_NAMES = {
    "__pycache__", ".git", ".pytest_cache", ".mypy_cache",
    ".audit", ".zcode", ".idea", ".vscode", "node_modules",
}
SKIP_SUFFIXES = (".pyc", ".pyo", ".swp", ".tmp", ".bak", "~", ".lock")
SKIP_NAMES = {".DS_Store", "state.json", "dispatch.json", "dry-run.json"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")


class SyncError(Exception):
    """安全校验或同步失败；CLI 以退出码 2 结束。"""


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_secret(name: str) -> bool:
    lowered = name.lower()
    if lowered == ".env" or lowered.startswith(".env."):
        return True
    if lowered.endswith(SECRET_SUFFIXES):
        return True
    return "credential" in lowered or "secret" in lowered


def _is_skipped_file(name: str) -> bool:
    return (name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES)
            or _is_secret(name))


def _ensure_regular(path: str, label: str) -> None:
    if os.path.islink(path):
        raise SyncError(f"{label} 是符号链接，拒绝同步：{path}")
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        raise SyncError(f"{label} 无法读取：{path}（{exc}）") from exc
    if not stat.S_ISREG(mode):
        raise SyncError(f"{label} 不是普通文件：{path}")


def _walk_files(root: str, label: str):
    """遍历 root 下的普通文件，拒绝符号链接；跳过受管跳过项。"""
    if os.path.islink(root):
        raise SyncError(f"{label} 是符号链接，拒绝同步：{root}")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        keep = []
        for name in sorted(dirnames):
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                raise SyncError(f"{label} 含符号链接目录，拒绝同步：{path}")
            if name not in SKIP_DIR_NAMES:
                keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if _is_skipped_file(name) or name in SKIP_DIR_NAMES:
                continue
            _ensure_regular(path, label)
            yield path


def source_manifest(root: str) -> dict[str, str]:
    """供分发的源码文件 → SHA-256。只读取 DISTRIBUTED_TOP 下的内容。"""
    root = os.path.abspath(root)
    result: dict[str, str] = {}
    for top in DISTRIBUTED_TOP:
        path = os.path.join(root, top)
        if not os.path.exists(path):
            raise SyncError(f"源码缺少分发条目：{top}（{root}）")
        if os.path.islink(path):
            raise SyncError(f"源码分发条目是符号链接，拒绝同步：{path}")
        if os.path.isfile(path):
            _ensure_regular(path, "源码文件")
            result[top] = sha256(path)
            continue
        for file_path in _walk_files(path, "源码目录"):
            rel = os.path.relpath(file_path, root).replace(os.sep, "/")
            result[rel] = sha256(file_path)
    return result


def target_manifest(root: str) -> dict[str, str]:
    """运行时目标中所有受管理文件 → SHA-256；跳过项不参与比较。"""
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise SyncError(f"运行时目标不是目录：{root}")
    result: dict[str, str] = {}
    for file_path in _walk_files(root, "运行时目标"):
        rel = os.path.relpath(file_path, root).replace(os.sep, "/")
        result[rel] = sha256(file_path)
    return result


def compare_maps(src: dict[str, str], dst: dict[str, str]):
    missing = sorted(set(src) - set(dst))
    different = sorted(k for k in set(src) & set(dst) if src[k] != dst[k])
    extra = sorted(set(dst) - set(src))
    return missing, different, extra


def load_managed_manifest(path: str) -> dict[str, str]:
    """读取旧版受管清单（`<sha256>  <相对路径>` 每行一条）。

    `--prune` 只按这份清单删除**已被新版取代的旧受管文件**：运行时里多出来的
    未受管内容（用户文件、历史证据、扩展数据）不在此列，不能被“整树清理”带走。
    """
    try:
        with open(os.path.abspath(os.path.expanduser(path)), "r",
                  encoding="utf-8") as fh:
            lines = [line.rstrip("\n") for line in fh]
    except OSError as exc:
        raise SyncError(f"无法读取旧受管清单 {path}：{exc}") from exc
    recorded: dict[str, str] = {}
    for line in lines:
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]) \
                or not parts[1].strip():
            raise SyncError(f"旧受管清单格式非法：{line!r}")
        rel = _safe_rel(parts[1])
        if rel in recorded:
            raise SyncError(f"旧受管清单重复路径：{rel}")
        recorded[rel] = parts[0]
    if not recorded:
        raise SyncError("旧受管清单为空：没有可核对的退役文件，拒绝删除任何运行时文件")
    return recorded


def prune_candidates(source: dict[str, str], target: dict[str, str],
                     old_manifest: dict[str, str]) -> tuple[list[str], list[str]]:
    """返回 (可安全删除的旧受管退役文件, 保留的未受管或已改动文件)。

    删除条件同时满足：该路径在旧受管清单里、现在仍是“源码之外的多余文件”、
    且运行时内容与旧清单摘要一致（说明它没有被本地改过）。只比路径会把用户
    改过的旧文件一起删掉，所以内容摘要必须参与判定。
    """
    _, _, extra = compare_maps(source, target)
    plan = [rel for rel in extra
            if rel in old_manifest and target.get(rel) == old_manifest[rel]]
    kept = [rel for rel in extra if rel not in plan]
    return plan, kept


def _safe_rel(rel: str) -> str:
    norm = os.path.normpath(rel).replace(os.sep, "/")
    if norm.startswith("/") or norm in ("", ".") or norm == ".." or norm.startswith("../"):
        raise SyncError(f"不安全的目标相对路径：{rel!r}")
    return norm


def _existing(path: str) -> str:
    """向上找到第一个已存在的路径（不跟随末端，用于尚未创建的目标根）。"""
    probe = path
    while not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return probe


def _safe_dest(root: str, rel: str) -> str:
    rel = _safe_rel(rel)
    root_real = os.path.realpath(root)
    dest = os.path.join(root_real, *rel.split("/"))
    if os.path.islink(dest):
        raise SyncError(f"目标文件是符号链接，拒绝写入：{dest}")
    parent = os.path.dirname(dest)
    probe = _existing(parent)
    probe_real = os.path.realpath(probe)
    if os.path.isdir(root_real):
        # 目标根已存在：父路径解析后必须仍在根内。只接受 common == root_real；
        # 不能再把"根的祖先"当作合法分支——否则根内某个父目录符号链接到根的
        # 祖先时，dest 会落到根外，而 common == probe_real 恰好放行。
        try:
            common = os.path.commonpath([probe_real, root_real])
        except ValueError:
            common = ""
        if common != root_real:
            raise SyncError(f"目标路径越出运行时目录：{dest}")
    else:
        # 目标根尚未创建：dest 现有祖先必须与根的现有祖先解析到同一位置，
        # 等价于"沿着根的真实路径创建"，不允许经由别处的符号链接落地。
        root_probe_real = os.path.realpath(_existing(root_real))
        if probe_real != root_probe_real:
            raise SyncError(f"目标路径越出运行时目录：{dest}")
    return dest


def copy_atomic(src: str, dest: str) -> None:
    parent = os.path.dirname(dest)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".sync-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        shutil.copymode(src, tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _assert_disjoint(source: str, target: str) -> None:
    source_real = os.path.realpath(source)
    target_real = os.path.realpath(target)
    try:
        common = os.path.commonpath([source_real, target_real])
    except ValueError:
        return
    if common in (source_real, target_real):
        raise SyncError(
            f"源码与运行时目标相同或互为祖先/后代，拒绝同步：{source_real} ↔ {target_real}")


def apply_tree(source_root: str, target_root: str, prune: bool = False,
               prune_from: dict[str, str] | None = None) -> dict[str, object]:
    source_root = os.path.abspath(source_root)
    target_root = os.path.abspath(target_root)
    if prune and not prune_from:
        raise SyncError(
            "--prune 需要旧版受管清单（--prune-from）：只删除已核对的旧受管"
            "退役文件，不按“运行时多出”整树清理未受管内容。")
    _assert_disjoint(source_root, target_root)
    src = source_manifest(source_root)
    if os.path.isdir(target_root):
        dst = target_manifest(target_root)
    else:
        dst = {}
    missing, different, extra = compare_maps(src, dst)
    plan: list[str] = []
    kept: list[str] = []
    if prune:
        plan, kept = prune_candidates(src, dst, prune_from or {})
    # 未受管文件是运行时里不属于 Copilot 分发范围的内容（其它 Skill 的残留、
    # 用户自己放的文件等）。除 `--prune` 已核对过的退役文件外，同步不得改动它们；
    # 写入前记下字节摘要，写入后逐个复核，任何变化都中止并保留现场。
    protected = {rel: sha256(_safe_dest(target_root, rel))
                 for rel in extra if rel not in set(plan)
                 and os.path.isfile(_safe_dest(target_root, rel))}
    for rel in missing + different:
        copy_atomic(os.path.join(source_root, rel),
                    _safe_dest(target_root, rel))
    for rel in plan:
        dest = _safe_dest(target_root, rel)
        _ensure_regular(dest, "待清理的运行时文件")
        os.remove(dest)
    for rel, digest in protected.items():
        dest = _safe_dest(target_root, rel)
        if not os.path.isfile(dest) or sha256(dest) != digest:
            raise SyncError(
                f"同步改动了未受管文件：{rel}；已中止，请检查同步实现，"
                "不要删除该文件。")
    # 写入后必须重新校验，不允许“命令成功但内容不同”。
    src_after = source_manifest(source_root)
    dst_after = target_manifest(target_root) if os.path.isdir(target_root) else {}
    m2, d2, _ = compare_maps(src_after, dst_after)
    if m2 or d2:
        raise SyncError(f"同步后仍有漂移：缺失 {len(m2)}，不同 {len(d2)}")
    return {"written": len(missing) + len(different), "pruned": len(plan),
            "prune_plan": plan, "prune_kept": kept,
            "unmanaged_preserved": len(protected),
            "extra": len(extra) - len(plan)}


def _looks_like_copilot_skill(target: str) -> bool:
    skill_md = os.path.join(target, "SKILL.md")
    if not os.path.isfile(skill_md):
        return False
    try:
        with open(skill_md, encoding="utf-8", errors="replace") as fh:
            return re.search(r"(?m)^name:\s*copilot\s*$", fh.read(4096)) is not None
    except OSError:
        return False


def tracked_source_files(repo_root: str) -> set[str]:
    """返回 Git 跟踪的受管文件相对路径。

    manifest 是提交树的一部分，必须能从版本库复现；未跟踪的本地文件即使位于
    `scripts/` 下也不进入 baseline（它们不会随提交发布）。
    """
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, "ls-files", "-z", "--",
             "SKILL.md", "scripts", "references"],
            capture_output=True, check=False)
    except OSError as exc:
        raise SyncError(f"无法调用 git 读取跟踪文件：{exc}") from exc
    if proc.returncode != 0:
        raise SyncError(
            "读取 Git 跟踪文件失败："
            + proc.stderr.decode("utf-8", "replace").strip())
    return {item for item in proc.stdout.decode("utf-8").split("\0") if item}


def write_baseline(repo_root: str) -> tuple[str, int, list[str]]:
    src = source_manifest(repo_root)
    tracked = tracked_source_files(repo_root)
    missing = sorted(tracked - set(src))
    if missing:
        raise SyncError(
            "Git 跟踪的受管文件在磁盘不存在，拒绝写入不完整基线："
            + ", ".join(missing))
    untracked = sorted(set(src) - tracked)
    out = os.path.join(repo_root, BASELINE_PATH)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    lines = [f"{src[rel]}  {rel}\n" for rel in sorted(tracked)]
    fd, tmp = tempfile.mkstemp(prefix=".baseline-", dir=os.path.dirname(out))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out, len(tracked), untracked


def verify_baseline(repo_root: str) -> list[str]:
    """校验 manifest 与当前 Git 跟踪源码一致；返回问题列表（空表示通过）。"""
    path = os.path.join(repo_root, BASELINE_PATH)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = [line.rstrip("\n") for line in fh if line.strip()]
    except OSError as exc:
        return [f"无法读取基线 {path}：{exc}"]
    recorded: dict[str, str] = {}
    problems: list[str] = []
    for line in lines:
        parts = line.split("  ", 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            problems.append(f"格式非法：{line!r}")
            continue
        digest, rel = parts
        if rel in recorded:
            problems.append(f"重复路径：{rel}")
        recorded[rel] = digest
    src = source_manifest(repo_root)
    tracked = tracked_source_files(repo_root)
    for rel in sorted(tracked - set(recorded)):
        problems.append(f"基线缺少跟踪文件：{rel}")
    for rel in sorted(set(recorded) - tracked):
        problems.append(f"基线包含未跟踪或不存在文件：{rel}")
    for rel in sorted(set(recorded) & tracked):
        if recorded[rel] != src.get(rel):
            problems.append(f"摘要不一致：{rel}")
    return problems


def _git(repo_root: str, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(["git", "-C", repo_root, *args],
                              capture_output=True, check=False)
    except OSError:
        return 127, ""
    return proc.returncode, proc.stdout.decode("utf-8", "replace").strip()


def _read_version(path: str) -> str:
    """从 copilot_sol.py 的 __version__ 或 SKILL.md 的 “Copilot vX.Y.Z” 读版本。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return ""
    match = re.search(r'__version__\s*=\s*"(\d+\.\d+\.\d+)"', text)
    if match:
        return match.group(1)
    match = re.search(r"Copilot v(\d+\.\d+\.\d+)", text)
    return match.group(1) if match else ""


def _version_tuple(version: str):
    try:
        return tuple(int(part) for part in str(version).split("."))
    except (ValueError, AttributeError):
        return None


def source_identity(repo_root: str) -> dict:
    """同步源身份：HEAD / 分支 / 受分发文件是否脏 / 版本。

    `dirty` 为 None 表示无法判定（非 git 仓库或无提交），此时不做脏检查，
    以免把无法核验的临时目录误判为安全；只有可判定为脏时才拒绝。
    """
    rc, head = _git(repo_root, "rev-parse", "HEAD")
    head = head if rc == 0 else ""
    rc, branch = _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    branch = branch if rc == 0 else ""
    dirty = None
    if head:
        rc, status = _git(repo_root, "status", "--porcelain", "--",
                          "SKILL.md", "scripts", "references")
        if rc == 0:
            dirty = bool([line for line in status.splitlines() if line.strip()])
    version = (_read_version(os.path.join(repo_root, "scripts",
                                          "copilot_sol.py"))
               or _read_version(os.path.join(repo_root, "SKILL.md")))
    return {"head": head[:12], "branch": branch, "dirty": dirty,
            "version": version}


def target_version(skill_dest: str) -> str:
    return (_read_version(os.path.join(skill_dest, "scripts",
                                       "copilot_sol.py"))
            or _read_version(os.path.join(skill_dest, "SKILL.md")))


def _identity_line(identity: dict) -> str:
    dirty = identity.get("dirty")
    dirty_text = ("工作区脏" if dirty is True
                  else "工作区干净" if dirty is False else "git 状态未知")
    return (f"源身份：HEAD {identity.get('head') or '（非 git 或无提交）'}"
            f" · 分支 {identity.get('branch') or '?'}"
            f" · 版本 {identity.get('version') or '未知'} · {dirty_text}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Copilot 源码 → 运行时单向下发")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只检查漂移（默认）")
    mode.add_argument("--apply", action="store_true", help="写入缺失/不同的文件")
    mode.add_argument("--baseline", action="store_true",
                      help=f"记录 Git 跟踪分发文稿的 SHA-256 基线到 {BASELINE_PATH}")
    mode.add_argument("--verify-baseline", action="store_true",
                      help=f"校验 {BASELINE_PATH} 与 Git 跟踪源码一致")
    ap.add_argument("--prune", action="store_true",
                    help="配合 --apply 与 --prune-from：只删除旧版受管清单里、"
                         "当前内容未被改动的退役文件（默认关闭）")
    ap.add_argument("--prune-from", default="",
                    help="旧版受管清单（`<sha256>  <相对路径>` 格式）；--prune 必填")
    ap.add_argument("--skill-dest", default=DEFAULT_SKILL_DEST,
                    help=f"Skill 运行时目录（默认 {DEFAULT_SKILL_DEST}）")
    ap.add_argument("--force", action="store_true",
                    help="目标还不是 Copilot skill 时仍允许写入（仅首次安装/测试用）")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="源工作区有未提交的受分发文件改动时仍允许 --apply（显式授权；"
                         "默认拒绝，避免把 WIP 同步进运行时）")
    ap.add_argument("--allow-downgrade", action="store_true",
                    help="源版本低于运行时版本时仍允许 --apply（显式回滚；默认拒绝降级）")
    ap.add_argument("--allow-unknown-version", action="store_true",
                    help="源或已安装运行时的版本无法判定时仍允许 --apply"
                         "（显式确认不是降级；默认拒绝写入无法核验版本的运行时）")
    args = ap.parse_args(argv)

    if args.prune and not args.apply:
        print("错误：--prune 只能与 --apply 一起使用。", file=sys.stderr)
        return 2
    prune_from: dict[str, str] = {}
    if args.prune:
        if not args.prune_from:
            print("错误：--prune 必须同时给出 --prune-from（旧版受管清单）："
                  "不允许按“运行时多出”删除未受管文件。", file=sys.stderr)
            return 2
        try:
            prune_from = load_managed_manifest(args.prune_from)
        except (SyncError, OSError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

    if args.verify_baseline:
        try:
            problems = verify_baseline(REPO_ROOT)
        except (SyncError, OSError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        if problems:
            print("基线校验失败：", file=sys.stderr)
            for item in problems:
                print(f"  ! {item}", file=sys.stderr)
            return 1
        print("基线校验通过：manifest 与 Git 跟踪源码一致。")
        print(_identity_line(source_identity(REPO_ROOT)))
        return 0

    if args.baseline:
        try:
            path, count, untracked = write_baseline(REPO_ROOT)
        except (SyncError, OSError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        print(f"已写入基线：{path}（{count} 个 Git 跟踪文件）")
        if untracked:
            print("未跟踪、未写入基线的分发文件（保持本地，不进入提交）："
                  + ", ".join(untracked))
        print(_identity_line(source_identity(REPO_ROOT)))
        return 0

    skill_dest = os.path.abspath(os.path.expanduser(args.skill_dest))

    try:
        _assert_disjoint(REPO_ROOT, skill_dest)
        src = source_manifest(REPO_ROOT)
        if os.path.isdir(skill_dest):
            dst = target_manifest(skill_dest)
        else:
            dst = {}
    except (SyncError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    missing, different, extra = compare_maps(src, dst)
    src_id = source_identity(REPO_ROOT)
    tgt_ver = target_version(skill_dest)
    installed = _looks_like_copilot_skill(skill_dest)
    src_ver = _version_tuple(src_id.get("version") or "")
    tgt_ver_t = _version_tuple(tgt_ver or "")
    downgrade = bool(src_ver and tgt_ver_t and src_ver < tgt_ver_t)
    # 版本不可判定 ≠ 安全：已安装运行时读不出版本时无法证明“不是降级”，
    # 因此默认拒绝写入，要求显式 --allow-unknown-version（首次安装不受影响，
    # 那时根本没有已安装版本可比）。只打印“未知”不构成拦截。
    version_unknown = src_ver is None or (installed and tgt_ver_t is None)
    print(f"源码：{REPO_ROOT}（分发 {len(src)} 个文件）")
    print(f"Skill：{skill_dest}（运行时版本 {tgt_ver or '未知'}）")
    print(_identity_line(src_id))
    if downgrade:
        print(f"⚠ 降级风险：源版本 {src_id.get('version')} < 运行时 {tgt_ver}；"
              "默认拒绝 --apply，确需回滚请显式加 --allow-downgrade。")
    if version_unknown:
        print(f"⚠ 版本不可判定：源 {src_id.get('version') or '未知'} / "
              f"运行时 {tgt_ver or '未知'}"
              + ("（已安装但读不出版本）" if installed and tgt_ver_t is None else "")
              + "；默认拒绝 --apply，确需写入请显式加 --allow-unknown-version。")
    print(f"缺失：{len(missing)} · 不同：{len(different)} · "
          f"运行时不参与分发/多出：{len(extra)}")
    for rel in missing:
        print(f"  + {rel}")
    for rel in different:
        print(f"  ~ {rel}")
    for rel in extra:
        print(f"  - {rel}（不在源码分发范围）")
    prune_plan: list[str] = []
    prune_kept: list[str] = []
    if args.prune:
        prune_plan, prune_kept = prune_candidates(src, dst, prune_from)
        print(f"\n预检：旧受管清单 {len(prune_from)} 条；可清理 {len(prune_plan)} 个，"
              f"保留 {len(prune_kept)} 个（未受管或已被本地改动）。")
        for rel in prune_plan:
            print(f"  prune: {rel}")
        for rel in prune_kept:
            print(f"  keep: {rel}")

    if not args.apply:
        if missing or different:
            print("\n结论：存在漂移。确认后用 --apply 单向写入。")
            return 1
        print("\n结论：受管理文件一致（缺失 0，不同 0）。")
        return 0

    if not args.force and not installed:
        print(f"错误：{skill_dest} 不像 Copilot skill（缺 SKILL.md 或 name: copilot）；"
              "确认目标后用 --force。", file=sys.stderr)
        return 2

    if downgrade and not args.allow_downgrade:
        print("错误：拒绝降级同步（源版本低于运行时版本，会把运行时写回旧版）；"
              "如确需回滚请显式加 --allow-downgrade。", file=sys.stderr)
        return 2
    if version_unknown and not args.allow_unknown_version:
        print("错误：版本不可判定（源或已安装运行时读不出版本），无法证明不是降级，"
              "拒绝写入；确认安全后请显式加 --allow-unknown-version。",
              file=sys.stderr)
        return 2
    if src_id.get("dirty") is True and not args.allow_dirty:
        print("错误：源工作区存在未提交的受分发文件改动，拒绝同步（避免 WIP 污染"
              "运行时）；请在干净提交树执行，或显式加 --allow-dirty。",
              file=sys.stderr)
        return 2

    try:
        result = apply_tree(REPO_ROOT, skill_dest, prune=args.prune,
                            prune_from=prune_from)
    except (SyncError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    print(f"\n已写入 Skill：{result['written']} 个文件"
          + (f"，清理旧受管退役文件 {result['pruned']} 个"
             if args.prune else "；未清理运行时多出文件"))
    if args.prune and result["prune_kept"]:
        print(f"保留了 {len(result['prune_kept'])} 个未受管或已改动文件"
              "（不在旧受管清单内，或内容与清单不一致）。")
    if result["extra"] and not args.prune:
        print(f"运行时仍有 {result['extra']} 个未受管理文件（默认保留）。")

    # 写后复查：受管理文件必须一致。
    try:
        src2 = source_manifest(REPO_ROOT)
        dst2 = target_manifest(skill_dest)
        m2, d2, _ = compare_maps(src2, dst2)
    except (SyncError, OSError) as exc:
        print(f"错误：同步后复查失败：{exc}", file=sys.stderr)
        return 1
    if m2 or d2:
        print(f"错误：同步后复查不一致（Skill 缺失 {len(m2)}，不同 {len(d2)}）。",
              file=sys.stderr)
        return 1
    print("同步后复查：Skill 缺失 0、不同 0。")

    return 0


if __name__ == "__main__":
    sys.exit(main())
