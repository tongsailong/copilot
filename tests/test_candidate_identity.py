"""候选身份：稳定摘要、变更检测、APK 与证据文件绑定。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import candidate_identity as CI  # noqa: E402


def git(root: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", root] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=False)
    if proc.returncode != 0:
        # 带上 stderr：只报退出码时，CI 与本地环境差异（例如 clone 出的子模块
        # 没有配置身份）无法定位。
        raise RuntimeError(
            "git %s 失败（%d）：%s" % (
                " ".join(args), proc.returncode,
                proc.stderr.decode("utf-8", errors="replace").strip()))
    return proc.stdout.decode("utf-8", errors="replace").strip()


def git_allow_fail(root: str, *args: str,
                   data: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", root] + list(args), input=data,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=False)


def porcelain_entries(root: str) -> list[str]:
    """`git status --porcelain=v1 -z` 的原始分片（含重命名来源段）。"""
    proc = subprocess.run(
        ["git", "-C", root, "status", "--porcelain=v1", "-z",
         "--untracked-files=all"],
        stdout=subprocess.PIPE, check=True)
    return [chunk.decode("utf-8", errors="replace")
            for chunk in proc.stdout.split(b"\x00") if chunk]


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "tester")
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        git(self.root, "add", "a.txt")
        git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def test_git_candidate_is_stable(self):
        first = CI.capture(self.root)
        second = CI.capture(self.root)
        self.assertEqual(first["kind"], "git")
        self.assertEqual(first["git_head"],
                         git(self.root, "rev-parse", "HEAD"))
        self.assertEqual(first["candidate_sha256"],
                         second["candidate_sha256"])
        self.assertFalse(first["dirty"])
        self.assertEqual(first["changed_files"], [])

    def test_worktree_change_changes_identity(self):
        before = CI.capture(self.root)
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v2\n")
        after = CI.capture(self.root)
        self.assertTrue(after["dirty"])
        self.assertNotEqual(before["candidate_sha256"],
                            after["candidate_sha256"])
        self.assertEqual([item["path"] for item in after["changed_files"]],
                         ["a.txt"])
        self.assertEqual(len(after["changed_files"][0]["sha256"]), 64)

    def test_untracked_file_changes_identity(self):
        before = CI.capture(self.root)
        with open(os.path.join(self.root, "new.txt"), "w", encoding="utf-8") as fh:
            fh.write("new\n")
        after = CI.capture(self.root)
        self.assertNotEqual(before["candidate_sha256"],
                            after["candidate_sha256"])
        self.assertIn("new.txt",
                      [item["path"] for item in after["changed_files"]])

    def test_apk_digest_bound(self):
        apk = os.path.join(self.root, "app.apk")
        with open(apk, "wb") as fh:
            fh.write(b"apk-bytes")
        candidate = CI.capture(self.root, apk=[apk])
        self.assertEqual(candidate["apk_sha256"][os.path.abspath(apk)],
                         CI.sha256_file(apk))
        self.assertIn("apk_sha256", json.dumps(candidate))

    def test_missing_evidence_file_fails(self):
        with self.assertRaises(CI.CandidateError):
            CI.capture(self.root, files=[os.path.join(self.root, "nope.bin")])

    def test_non_git_directory(self):
        with tempfile.TemporaryDirectory() as plain:
            path = os.path.join(plain, "x.bin")
            with open(path, "wb") as fh:
                fh.write(b"x")
            candidate = CI.capture(plain, files=[path])
            self.assertEqual(candidate["kind"], "files")
            self.assertEqual(candidate["git_head"], "")
            self.assertEqual(candidate["covers"], "explicit-files")
            self.assertEqual(len(candidate["candidate_sha256"]), 64)

    def test_non_git_without_files_rejected(self):
        """非 Git 目录没有显式文件时，身份里没有任何被绑定内容，必须拒绝。"""
        with tempfile.TemporaryDirectory() as plain:
            with self.assertRaises(CI.CandidateError):
                CI.capture(plain)

    def test_git_failure_is_not_degraded(self):
        """Git 仓库但 HEAD 未出生：必须报错，不得悄悄降级为 files 形态。"""
        with tempfile.TemporaryDirectory() as empty_repo:
            git(empty_repo, "init", "-q")
            with self.assertRaises(CI.CandidateError):
                CI.capture(empty_repo)

    def test_rename_parsed_as_one_entry(self):
        """porcelain -z 的重命名是两段（新路径\\0旧路径\\0），不能拆成两条记录。"""
        os.makedirs(os.path.join(self.root, "scripts"), exist_ok=True)
        with open(os.path.join(self.root, "scripts", "old_name.py"), "w",
                  encoding="utf-8") as fh:
            fh.write("x = 1\n")
        git(self.root, "add", "scripts/old_name.py")
        git(self.root, "commit", "-q", "-m", "add script")
        git(self.root, "mv", "scripts/old_name.py", "scripts/new_name.py")
        candidate = CI.capture(self.root)
        paths = {(item["path"], item["status"])
                 for item in candidate["changed_files"]}
        self.assertIn(("scripts/new_name.py", "R"), paths)
        self.assertIn(("scripts/old_name.py", "from"), paths)
        # 旧实现会把旧路径解析成 status=sc / path=ipts/... 这样的伪记录。
        for path, status in paths:
            self.assertNotIn("/", status)
            self.assertFalse(path.startswith("ipts/"))

    def test_capture_from_subdirectory_matches_toplevel(self):
        """porcelain 路径相对仓库根：从子目录采集不得漏掉根目录文件的改动。"""
        sub = os.path.join(self.root, "pkg")
        os.makedirs(sub)
        with open(os.path.join(self.root, "a.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("v2\n")
        top = CI.capture(self.root)
        nested = CI.capture(sub)
        self.assertEqual(nested["workspace"], self.root)
        self.assertEqual(top["candidate_sha256"], nested["candidate_sha256"])
        self.assertEqual(len(nested["changed_files"][0]["sha256"]), 64)
        before = nested["candidate_sha256"]
        with open(os.path.join(self.root, "a.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("v3\n")
        after = CI.capture(sub)
        self.assertNotEqual(before, after["candidate_sha256"])

    def test_worktree_content_and_covers_declared(self):
        candidate = CI.capture(self.root)
        self.assertEqual(
            candidate["covers"],
            "worktree-files+index-status+head-tree+worktree-mode")

    def test_mode_change_changes_identity(self):
        """内容与状态字母不变、只改可执行位，也必须让候选摘要变化。"""
        script = os.path.join(self.root, "run.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho hi\n")
        git(self.root, "add", "run.sh")
        git(self.root, "commit", "-q", "-m", "add script")
        before = CI.capture(self.root)
        os.chmod(script, 0o755)
        after = CI.capture(self.root)
        self.assertTrue(after["dirty"])
        self.assertNotEqual(before["candidate_sha256"],
                            after["candidate_sha256"])
        modes = [item["mode"] for item in after["changed_files"]
                 if item["path"] == "run.sh"]
        self.assertIn("f:0755", modes)

    def test_compare_detects_change(self):
        before = CI.capture(self.root)
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v3\n")
        after = CI.capture(self.root)
        same = CI.compare(before, after)
        self.assertFalse(same["same"])
        self.assertIn("candidate-changed", same["problems"])
        self.assertTrue(CI.compare(after, after)["same"])

    def test_cli_writes_file(self):
        target = os.path.join(self.root, "candidate.json")
        code = CI.main(["--workspace", self.root, "--out", target])
        self.assertEqual(code, 0)
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data["schema"], CI.SCHEMA)
        self.assertEqual(len(data["candidate_sha256"]), 64)


class EvidencePathResolutionTests(unittest.TestCase):
    """C1：`--apk` / `--file` 的相对路径以候选基准目录解析，不回退到进程 CWD。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.repo = os.path.join(self.base, "repo")
        os.makedirs(os.path.join(self.repo, "build"))
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "tester")
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")
        self.apk = os.path.join(self.repo, "build", "app.apk")
        with open(self.apk, "wb") as fh:
            fh.write(b"repo-apk")
        # CWD 下放同名文件：旧实现（`abspath` 按 CWD）会静默绑到它。
        self.cwd = os.path.join(self.base, "elsewhere")
        os.makedirs(os.path.join(self.cwd, "build"))
        self.decoy = os.path.join(self.cwd, "build", "app.apk")
        with open(self.decoy, "wb") as fh:
            fh.write(b"cwd-apk")
        self._old_cwd = os.getcwd()
        os.chdir(self.cwd)

    def tearDown(self):
        os.chdir(self._old_cwd)
        self.tmp.cleanup()

    def test_relative_apk_binds_workspace_not_cwd(self):
        candidate = CI.capture(self.repo, apk=["build/app.apk"])
        self.assertEqual(list(candidate["apk_sha256"]), [self.apk])
        self.assertEqual(candidate["apk_sha256"][self.apk],
                         CI.sha256_file(self.apk))
        self.assertNotEqual(candidate["apk_sha256"][self.apk],
                            CI.sha256_file(self.decoy))

    def test_relative_evidence_never_falls_back_to_cwd(self):
        """工作区里没有、只在 CWD 里有的文件必须报错，不得静默绑定 CWD 文件。"""
        with open(os.path.join(self.cwd, "only-cwd.apk"), "wb") as fh:
            fh.write(b"x")
        with self.assertRaises(CI.CandidateError):
            CI.capture(self.repo, apk=["only-cwd.apk"])

    def test_relative_apk_from_subdirectory_uses_repo_root(self):
        sub = os.path.join(self.repo, "pkg")
        os.makedirs(sub)
        candidate = CI.capture(sub, apk=["build/app.apk"])
        self.assertEqual(list(candidate["apk_sha256"]), [self.apk])

    def test_absolute_evidence_path_is_unchanged(self):
        """历史记录里存的是绝对路径：绝对路径必须原样使用，不受 CWD 影响。"""
        candidate = CI.capture(self.repo, apk=[self.decoy])
        self.assertEqual(list(candidate["apk_sha256"]), [self.decoy])

    def test_relative_file_in_non_git_directory(self):
        plain = os.path.join(self.base, "plain")
        os.makedirs(plain)
        target = os.path.join(plain, "notes.txt")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("notes")
        with open(os.path.join(self.cwd, "notes.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("decoy")
        candidate = CI.capture(plain, files=["notes.txt"])
        self.assertEqual(candidate["kind"], "files")
        self.assertEqual(list(candidate["files"]), [target])

    def test_cli_relative_apk_uses_workspace(self):
        out = os.path.join(self.base, "candidate.json")
        code = CI.main(["--workspace", self.repo, "--apk", "build/app.apk",
                        "--out", out])
        self.assertEqual(code, 0)
        with open(out, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(list(data["apk_sha256"]), [self.apk])


class NonGitApkOnlyTests(unittest.TestCase):
    """C2：非 Git 目录只给 `--apk` 也是有效绑定，APK 内容进入身份摘要。"""

    def test_apk_only_is_allowed_and_content_bound(self):
        with tempfile.TemporaryDirectory() as plain:
            apk = os.path.join(plain, "app.apk")
            with open(apk, "wb") as fh:
                fh.write(b"v1")
            first = CI.capture(plain, apk=[apk])
            self.assertEqual(first["kind"], "files")
            self.assertEqual(first["apk_sha256"], {apk: CI.sha256_file(apk)})
            self.assertEqual(first["files"], {})
            self.assertEqual(first["covers"], "explicit-files")
            with open(apk, "wb") as fh:
                fh.write(b"v2")
            second = CI.capture(plain, apk=[apk])
            self.assertNotEqual(first["candidate_sha256"],
                                second["candidate_sha256"])

    def test_missing_apk_errors(self):
        with tempfile.TemporaryDirectory() as plain:
            with self.assertRaises(CI.CandidateError):
                CI.capture(plain, apk=[os.path.join(plain, "nope.apk")])

    def test_apk_only_does_not_hide_workspace_argument(self):
        """workspace 不存在时仍报错，不能因只给 APK 就绕过目录校验。"""
        with self.assertRaises(CI.CandidateError):
            CI.capture("/nonexistent/copilot-workspace-xyz",
                       apk=[__file__])


class IgnoredArtifactTests(unittest.TestCase):
    """C3：被忽略的产物默认不进身份；显式 `--apk` 绑定后才算候选内容。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "tester")
        with open(os.path.join(self.root, ".gitignore"), "w",
                  encoding="utf-8") as fh:
            fh.write("*.apk\nbuild/\n")
        git(self.root, "add", ".gitignore")
        git(self.root, "commit", "-q", "-m", "init")
        os.makedirs(os.path.join(self.root, "build"))
        self.apk = os.path.join(self.root, "build", "app.apk")
        with open(self.apk, "wb") as fh:
            fh.write(b"v1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ignored_apk_invisible_without_binding(self):
        before = CI.capture(self.root)
        with open(self.apk, "wb") as fh:
            fh.write(b"v2")
        after = CI.capture(self.root)
        self.assertEqual(before["candidate_sha256"],
                         after["candidate_sha256"])
        self.assertEqual(after["apk_sha256"], {})
        self.assertNotIn(self.apk,
                         [item["path"] for item in after["changed_files"]])
        self.assertFalse(after["dirty"])

    def test_explicit_apk_binding_changes_digest(self):
        before = CI.capture(self.root, apk=["build/app.apk"])
        with open(self.apk, "wb") as fh:
            fh.write(b"v2")
        after = CI.capture(self.root, apk=["build/app.apk"])
        self.assertNotEqual(before["candidate_sha256"],
                            after["candidate_sha256"])
        self.assertNotEqual(before["apk_sha256"], after["apk_sha256"])


class StagedBlobTests(unittest.TestCase):
    """C4：暂存区 blob 不被 V1 摘要覆盖；混合态由 review/preflight 失败关闭。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "t@example.com")
        git(self.root, "config", "user.name", "tester")
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        git(self.root, "add", "a.txt")
        git(self.root, "commit", "-q", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def _stage_behind_worktree(self, staged: str) -> None:
        """让 index 内容 = staged、工作区内容 = HEAD，状态归一为 `MM`。"""
        path = os.path.join(self.root, "a.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(staged)
        git(self.root, "add", "a.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("v1\n")

    def test_staged_blob_change_keeps_candidate_digest(self):
        self._stage_behind_worktree("v2\n")
        first = CI.capture(self.root)
        staged_first = git(self.root, "diff", "--cached")
        self._stage_behind_worktree("v3\n")
        second = CI.capture(self.root)
        staged_second = git(self.root, "diff", "--cached")
        self.assertNotEqual(staged_first, staged_second)
        # 已文档化的边界：同一工作区内容 + 同一状态字母，仅 index blob 不同。
        self.assertEqual(first["candidate_sha256"],
                         second["candidate_sha256"])
        self.assertEqual(first["git_status_sha256"],
                         second["git_status_sha256"])
        self.assertEqual(CI.index_worktree_mixed(self.root), ["a.txt"])

    def test_index_worktree_mixed_only_flags_both_sides(self):
        path = os.path.join(self.root, "a.txt")
        self.assertEqual(CI.index_worktree_mixed(self.root), [])
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("v2\n")
        self.assertEqual(CI.index_worktree_mixed(self.root), [])  # ` M`
        git(self.root, "add", "a.txt")
        self.assertEqual(CI.index_worktree_mixed(self.root), [])  # `M `
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("v1\n")
        self.assertEqual(CI.index_worktree_mixed(self.root), ["a.txt"])  # `MM`
        with open(os.path.join(self.root, "new.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("new\n")
        self.assertEqual(CI.index_worktree_mixed(self.root), ["a.txt"])

    def test_index_worktree_mixed_non_git_is_empty(self):
        with tempfile.TemporaryDirectory() as plain:
            self.assertEqual(CI.index_worktree_mixed(plain), [])


class _StateRepoCase(unittest.TestCase):
    """用真实 Git 操作构造 XY 状态的公共夹具（不伪造 porcelain 输出）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _repo(self) -> str:
        root = tempfile.mkdtemp(dir=self.base)
        git(root, "init", "-q")
        git(root, "config", "user.email", "t@example.com")
        git(root, "config", "user.name", "tester")
        self._write(root, "a.txt", "base\n")
        self._write(root, "keep.txt", "keep\n")
        git(root, "add", "a.txt", "keep.txt")
        git(root, "commit", "-q", "-m", "init")
        return root

    @staticmethod
    def _write(root: str, name: str, text: str) -> None:
        with open(os.path.join(root, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    @staticmethod
    def _write_bytes(root: str, name: str, data: bytes) -> None:
        with open(os.path.join(root, name), "wb") as fh:
            fh.write(data)

    @staticmethod
    def _link(root: str, name: str, target: str) -> None:
        path = os.path.join(root, name)
        if os.path.lexists(path):
            os.remove(path)
        os.symlink(target, path)

    def _reindex(self, root: str, path: str, text: str) -> None:
        """绕过工作区直接改写 index blob（plumbing 状态构造）。"""
        proc = subprocess.run(["git", "-C", root, "hash-object", "-w",
                               "--stdin"], input=text.encode("utf-8"),
                              stdout=subprocess.PIPE, check=True)
        oid = proc.stdout.decode("utf-8").strip()
        git(root, "update-index", "--cacheinfo", f"100644,{oid},{path}")

    def _conflict(self, delete_base: bool) -> tuple[str, str]:
        root = self._repo()
        head = git(root, "rev-parse", "--abbrev-ref", "HEAD")
        git(root, "checkout", "-q", "-b", "other")
        self._write(root, "a.txt", "other\n")
        git(root, "add", "a.txt")
        git(root, "commit", "-q", "-m", "other")
        git(root, "checkout", "-q", head)
        if delete_base:
            git(root, "rm", "-q", "a.txt")
        else:
            self._write(root, "a.txt", "ours\n")
            git(root, "add", "a.txt")
        git(root, "commit", "-q", "-m", "base")
        proc = git_allow_fail(root, "merge", "other")
        self.assertNotEqual(proc.returncode, 0,
                            proc.stdout.decode() + proc.stderr.decode())
        return root, "a.txt"

    def _state(self, state: str) -> tuple[str, str]:
        """按目标 XY 状态生成真实仓库；返回 (仓库根, 关键路径)。"""
        if state in ("UU", "DU"):
            return self._conflict(delete_base=state == "DU")
        root = self._repo()
        path = "a.txt"
        if state == " M":
            self._write(root, path, "changed\n")
        elif state == "M ":
            self._write(root, path, "changed\n")
            git(root, "add", path)
        elif state == " D":
            os.remove(os.path.join(root, path))
        elif state == "D ":
            git(root, "rm", "-q", path)
        elif state == "A ":
            path = "new.txt"
            self._write(root, path, "new\n")
            git(root, "add", path)
        elif state == "R ":
            git(root, "mv", "a.txt", "b.txt")
            path = "b.txt"
        elif state == "T ":
            self._link(root, path, "target-one")
            git(root, "add", path)
        elif state == "??":
            path = "untracked.txt"
            self._write(root, path, "untracked\n")
        elif state == "MM":
            self._write(root, path, "staged\n")
            git(root, "add", path)
            self._write(root, path, "worktree\n")
        elif state == "AM":
            path = "new.txt"
            self._write(root, path, "staged\n")
            git(root, "add", path)
            self._write(root, path, "worktree\n")
        elif state == "AD":
            path = "new.txt"
            self._write(root, path, "staged\n")
            git(root, "add", path)
            os.remove(os.path.join(root, path))
        elif state == "MD":
            self._write(root, path, "staged\n")
            git(root, "add", path)
            os.remove(os.path.join(root, path))
        elif state == "RM":
            git(root, "mv", "a.txt", "b.txt")
            path = "b.txt"
            self._write(root, path, "worktree\n")
        elif state == "TM":
            self._link(root, path, "target-one")
            git(root, "add", path)
            self._link(root, path, "target-two")
        else:
            raise AssertionError(f"未知状态：{state}")
        return root, path


class IndexStateMatrixTests(_StateRepoCase):
    """C4 补充：合法 XY 状态的识别矩阵，全部由真实 Git 操作产生。"""

    FLAGGED = ("MM", "AM", "AD", "MD", "RM", "TM", "UU", "DU")
    SAFE = (" M", "M ", " D", "D ", "A ", "R ", "T ", "??")

    def test_state_matrix(self):
        for state in self.FLAGGED + self.SAFE:
            with self.subTest(state=state):
                root, path = self._state(state)
                seen = [item[:2] for item in porcelain_entries(root)]
                self.assertIn(state, seen, f"{state}: {seen}")
                mixed = CI.index_worktree_mixed(root)
                if state in self.FLAGGED:
                    self.assertEqual(mixed, [path])
                else:
                    self.assertEqual(mixed, [], f"{state}: {mixed}")

    def test_intent_to_add_cannot_commit_empty_blob(self):
        """`A `（intent-to-add）没有隐藏内容：Git 拒绝直接提交空 blob。"""
        root = self._repo()
        self._write(root, "new.txt", "content\n")
        git(root, "add", "-N", "new.txt")
        self.assertIn(" A", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), [])
        failed = git_allow_fail(root, "commit", "-q", "-m", "empty")
        self.assertNotEqual(failed.returncode, 0)
        git(root, "commit", "-q", "-a", "-m", "with content")
        self.assertEqual(git(root, "show", "HEAD:new.txt"), "content")

    def test_staged_blob_alias_is_flagged(self):
        """同一工作区、同一 XY 字母、不同 index blob：摘要相同且必须被拒绝。"""
        for state in ("MM", "AM", "AD", "MD"):
            with self.subTest(state=state):
                root, path = self._state(state)
                first = CI.capture(root)
                first_status = porcelain_entries(root)
                first_cached = git(root, "diff", "--cached", "--", path)
                self._reindex(root, path, "alias-two\n")
                second = CI.capture(root)
                self.assertNotEqual(
                    first_cached,
                    git(root, "diff", "--cached", "--", path))
                self.assertEqual(first["candidate_sha256"],
                                 second["candidate_sha256"])
                self.assertEqual(porcelain_entries(root), first_status)
                self.assertEqual(CI.index_worktree_mixed(root), [path])


class SymlinkContentTests(_StateRepoCase):
    """C4 补充：符号链接的内容是目标串，必须进入候选摘要。"""

    def test_staged_target_change_changes_digest(self):
        root = self._repo()
        self._link(root, "a.txt", "target-one")
        git(root, "add", "a.txt")
        first = CI.capture(root)
        self.assertIn("T ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), [])
        self._link(root, "a.txt", "target-two")
        git(root, "add", "a.txt")
        second = CI.capture(root)
        self.assertIn("T ", [item[:2] for item in porcelain_entries(root)])
        self.assertNotEqual(first["candidate_sha256"],
                            second["candidate_sha256"])
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_dangling_target_is_still_hashed(self):
        root = self._repo()
        self._link(root, "a.txt", "no-such-target")
        git(root, "add", "a.txt")
        candidate = CI.capture(root)
        shas = [item["sha256"] for item in candidate["changed_files"]
                if item["path"] == "a.txt"]
        self.assertEqual(shas,
                         [hashlib.sha256(b"no-such-target").hexdigest()])

    def test_retarget_between_equal_content_files_changes_digest(self):
        """目标文件内容相同：旧实现按目标文件字节哈希，会把两种链接混为一谈。"""
        root = self._repo()
        for name in ("t1.txt", "t2.txt", "t3.txt"):
            self._write(root, name, "same\n")
        git(root, "add", "t1.txt", "t2.txt", "t3.txt")
        git(root, "commit", "-q", "-m", "targets")
        self._link(root, "a.txt", "t3.txt")
        git(root, "add", "a.txt")
        git(root, "commit", "-q", "-m", "link")
        self._link(root, "a.txt", "t1.txt")
        git(root, "add", "a.txt")
        first = CI.capture(root)
        self._link(root, "a.txt", "t2.txt")
        git(root, "add", "a.txt")
        second = CI.capture(root)
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertNotEqual(first["candidate_sha256"],
                            second["candidate_sha256"])
        self.assertEqual(CI.index_worktree_mixed(root), [])


class HiddenIndexStateTests(_StateRepoCase):
    """C4 补充：assume-unchanged / skip-worktree 隐藏差异时的归属判定。"""

    def test_hidden_worktree_edit_is_unbound_for_review(self):
        """隐藏标志让评审读到未绑定内容：提交不会带走它，但 gate 必须拒绝。"""
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                root = self._repo()
                git(root, "update-index", f"--{flag}", "a.txt")
                before = CI.capture(root)
                head_tree = git(root, "rev-parse", "HEAD^{tree}")
                self._write(root, "a.txt", "edited\n")
                hidden = CI.capture(root)
                # 摘要不变：工作区新内容既不在 HEAD 也不是 index 内容。
                self.assertEqual(hidden["candidate_sha256"],
                                 before["candidate_sha256"])
                self.assertEqual(porcelain_entries(root), [])
                self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])
                index_before = git(root, "ls-files", "-s", "a.txt")
                git_allow_fail(root, "add", "a.txt")
                self.assertEqual(git(root, "ls-files", "-s", "a.txt"),
                                 index_before)
                git(root, "commit", "-q", "--allow-empty", "-a",
                    "-m", "hidden")
                self.assertEqual(git(root, "rev-parse", "HEAD^{tree}"),
                                 head_tree)

    def test_hidden_index_divergence_is_flagged(self):
        """index 写入未评审内容、工作区仍是旧内容时，隐藏标志把状态压成 `M `。"""
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                root = self._repo()
                self._reindex(root, "a.txt", "staged-only\n")
                git(root, "update-index", f"--{flag}", "a.txt")
                seen = [item[:2] for item in porcelain_entries(root)]
                self.assertIn("M ", seen, seen)
                self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])
                # 提交会取 index 里的 staged-only 内容，评审看到的却是工作区旧内容。
                index_oid = git(root, "ls-files", "-s", "a.txt").split()[1]
                worktree_oid = git(root, "hash-object", "a.txt")
                self.assertNotEqual(index_oid, worktree_oid)

    def test_staged_content_matching_worktree_is_safe(self):
        root = self._repo()
        self._write(root, "a.txt", "v9\n")
        self._reindex(root, "a.txt", "v9\n")
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), [])
        before = CI.capture(root)
        self._write(root, "a.txt", "v10\n")
        after = CI.capture(root)
        self.assertNotEqual(before["candidate_sha256"],
                            after["candidate_sha256"])

    def test_staged_divergence_without_flag_is_mixed(self):
        """同样的 index 分歧，没有隐藏标志时 porcelain 自己就报 `MM`。"""
        root = self._repo()
        self._reindex(root, "a.txt", "staged-only\n")
        self.assertIn("MM", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_hidden_mode_divergence_is_flagged(self):
        """chmod 后暂存、再改回工作区；隐藏标志同样会把模式差异压成 `M `。"""
        root = self._repo()
        path = os.path.join(root, "a.txt")
        os.chmod(path, 0o755)
        git(root, "add", "a.txt")
        os.chmod(path, 0o644)
        self.assertIn("MM", [item[:2] for item in porcelain_entries(root)])
        git(root, "update-index", "--assume-unchanged", "a.txt")
        seen = [item[:2] for item in porcelain_entries(root)]
        self.assertIn("M ", seen, seen)
        self.assertEqual(git(root, "ls-files", "-s", "a.txt").split()[0],
                         "100755")
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_staged_mode_matching_worktree_is_safe(self):
        root = self._repo()
        path = os.path.join(root, "a.txt")
        os.chmod(path, 0o755)
        git(root, "add", "a.txt")
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), [])
        self.assertEqual(
            [item["mode"] for item in CI.capture(root)["changed_files"]
             if item["path"] == "a.txt"], ["f:0755"])

    def test_filemode_disabled_ignores_exec_bit(self):
        """`core.fileMode=false` 时 Git 不记录可执行位，不得误判为混合态。"""
        root = self._repo()
        git(root, "config", "core.fileMode", "false")
        path = os.path.join(root, "run.sh")
        self._write(root, "run.sh", "#!/bin/sh\n")
        os.chmod(path, 0o755)
        git(root, "add", "run.sh")
        self.assertEqual(git(root, "ls-files", "-s", "run.sh").split()[0],
                         "100644")
        self.assertEqual(CI.index_worktree_mixed(root), [])


class SubmoduleGitlinkTests(_StateRepoCase):
    """子模块 gitlink 的提交内容不在候选摘要里，暂存后必须失败关闭。"""

    def test_staged_submodule_gitlink_is_mixed(self):
        root = self._repo()
        inner = tempfile.mkdtemp(dir=self.base, prefix="inner-")
        git(inner, "init", "-q")
        git(inner, "config", "user.email", "t@example.com")
        git(inner, "config", "user.name", "tester")
        self._write(inner, "a.txt", "inner-v1\n")
        git(inner, "add", "a.txt")
        git(inner, "commit", "-q", "-m", "inner")
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "sub")
        git(root, "commit", "-q", "-m", "add submodule")
        sub = os.path.join(root, "sub")
        git(sub, "config", "user.email", "t@example.com")
        git(sub, "config", "user.name", "tester")
        self._write(sub, "b.txt", "inner-v2\n")
        git(sub, "add", "b.txt")
        git(sub, "commit", "-q", "-m", "inner2")
        git(root, "add", "sub")
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])


class FilterFidelityTests(_StateRepoCase):
    """暂存内容核验必须按 Git 过滤器规则，不能把正常 CRLF 检出误判为混合态。"""

    def test_crlf_staged_file_is_not_mixed(self):
        root = self._repo()
        git(root, "config", "core.autocrlf", "true")
        self._write_bytes(root, "crlf.txt", b"line1\r\nline2\r\n")
        git(root, "add", "crlf.txt")
        self.assertIn("A ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), [])


class FileModeAliasTests(_StateRepoCase):
    """R3：`core.fileMode=false` 时 index 模式变化不能靠物理执行位证明。

    Git 在此配置下忽略工作区执行位：`git add` 不会改暂存模式，但
    `git add --chmod` / `update-index --chmod` 仍会写 index。此时两个不同的
    提交内容会产生同一个候选摘要（状态字母不变、工作区不变），必须失败关闭。
    """

    def _filemode_repo(self) -> str:
        root = self._repo()
        git(root, "config", "core.fileMode", "false")
        return root

    def test_staged_exec_bit_change_is_mixed(self):
        root = self._filemode_repo()
        git(root, "update-index", "--chmod=+x", "a.txt")
        self.assertEqual(
            git(root, "ls-files", "-s", "a.txt").split()[0], "100755")
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_staged_exec_bit_removal_is_mixed(self):
        root = self._filemode_repo()
        git(root, "add", "--chmod=+x", "a.txt")
        git(root, "commit", "-q", "-m", "exec")
        git(root, "update-index", "--chmod=-x", "a.txt")
        self.assertEqual(
            git(root, "ls-files", "-s", "a.txt").split()[0], "100644")
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_mode_alias_keeps_candidate_digest(self):
        """两个不同的 index 模式（644 与 755）给出同一个 candidate_sha256。"""
        root = self._filemode_repo()
        self._write(root, "n.sh", "echo hi\n")
        git(root, "add", "n.sh")
        first = CI.capture(root)
        mode_before = git(root, "ls-files", "-s", "n.sh").split()[0]
        git(root, "update-index", "--chmod=+x", "n.sh")
        mode_after = git(root, "ls-files", "-s", "n.sh").split()[0]
        second = CI.capture(root)
        self.assertEqual((mode_before, mode_after), ("100644", "100755"))
        self.assertEqual(first["candidate_sha256"],
                         second["candidate_sha256"])
        self.assertEqual(CI.index_worktree_mixed(root), ["n.sh"])

    def test_default_mode_for_new_file_is_regular(self):
        root = self._filemode_repo()
        self._write(root, "plain.txt", "plain\n")
        git(root, "add", "plain.txt")
        self.assertEqual(CI.index_worktree_mixed(root), [])
        self._write(root, "run.sh", "#!/bin/sh\n")
        git(root, "add", "--chmod=+x", "run.sh")
        self.assertEqual(CI.index_worktree_mixed(root), ["run.sh"])

    def test_filemode_enabled_staged_mode_must_match_worktree(self):
        root = self._repo()
        path = os.path.join(root, "a.txt")
        os.chmod(path, 0o755)
        git(root, "add", "a.txt")
        self.assertEqual(CI.index_worktree_mixed(root), [])
        os.chmod(path, 0o644)
        self.assertIn("MM", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_head_tree_only_read_when_mode_or_submodule_needed(self):
        """普通 fileMode=true 且无子模块时不做全树 ls-tree（性能边界）。"""
        root = self._repo()
        self._write(root, "a.txt", "changed\n")
        git(root, "add", "a.txt")
        with mock.patch.object(CI, "_head_facts",
                               side_effect=AssertionError("不应读取 HEAD 树")):
            self.assertEqual(CI.index_worktree_mixed(root), [])


class SymlinkIndexModeTests(_StateRepoCase):
    """C5/R2：普通文件与 index 120000 的组合、core.symlinks=false 占位检出。

    旧测试用 clone 进程的 `GIT_CONFIG_*` 环境注入 `core.symlinks=false`；该配置
    只在进程内生效、不写进仓库，检出仍是真链接且状态为 ` T`，测试从未进入
    `symlinks=False` 分支。这里改用仓库本地配置（clone 后读回确认），并要求
    占位文件不是符号链接、状态干净。
    """

    def _symlink_source(self) -> str:
        source = self._repo()
        self._link(source, "a.txt", "keep.txt")
        git(source, "add", "a.txt")
        git(source, "commit", "-q", "-m", "link")
        return source

    def _placeholder_clone(self, name: str = "clone") -> str:
        """真实占位检出：clone -c 把 core.symlinks=false 写进仓库本地配置。"""
        clone = os.path.join(self.base, name)
        subprocess.run(["git", "clone", "-q", "-c", "core.symlinks=false",
                        self._symlink_source(), clone], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return clone

    def _new_path_repo(self, mode: str, name: str, base: str = "") -> str:
        """新增路径：物理文件是普通文件，内容等于链接目标串。

        `base` 给定时从该仓库 `clone`（clone 保留同一 HEAD），用于构造只在
        index 模式上不同的两个候选；否则新建一个独立仓库。两个独立仓库的
        `init` 提交会因时间戳不同而有不同 HEAD，摘要必然不同。
        """
        if base:
            root = os.path.join(self.base, name)
            git(self.base, "clone", "-q", "--no-hardlinks", base, root)
            git(root, "config", "user.email", "t@example.com")
            git(root, "config", "user.name", "tester")
        else:
            root = self._repo()
        git(root, "config", "core.symlinks", "false")
        self._write(root, "new.txt", "target\n")
        oid = subprocess.run(
            ["git", "-C", root, "hash-object", "-w", "--stdin"],
            input=b"target\n", stdout=subprocess.PIPE, check=True,
        ).stdout.decode().strip()
        git(root, "update-index", "--add", "--cacheinfo",
            f"{mode},{oid},new.txt")
        return root

    def test_regular_worktree_with_staged_symlink_is_mixed(self):
        root = self._repo()
        self._write(root, "a.txt", "target-one")
        oid = subprocess.run(
            ["git", "-C", root, "hash-object", "-w", "--stdin"],
            input=b"target-one", stdout=subprocess.PIPE, check=True
        ).stdout.decode().strip()
        git(root, "update-index", "--cacheinfo", f"120000,{oid},a.txt")
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_symlink_worktree_with_staged_symlink_is_safe(self):
        root = self._repo()
        self._link(root, "a.txt", "target-one")
        git(root, "add", "a.txt")
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_placeholder_clone_really_disables_symlinks(self):
        """配置落盘、占位不是链接、状态干净（不是靠 ` T` 偶然通过）。"""
        root = self._placeholder_clone()
        self.assertEqual(git(root, "config", "--bool", "core.symlinks"), "false")
        self.assertFalse(CI._symlinks_enabled(root))
        path = os.path.join(root, "a.txt")
        self.assertFalse(os.path.islink(path))
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "keep.txt")
        self.assertEqual(git(root, "ls-files", "-s", "a.txt").split()[0],
                         "120000")
        self.assertEqual(porcelain_entries(root), [])

    def test_placeholder_checkout_of_existing_link_is_safe(self):
        root = self._placeholder_clone()
        self.assertEqual(CI.index_worktree_mixed(root), [])
        before = CI.capture(root)["candidate_sha256"]
        # 占位文件内容变化：工作区内容进入摘要，提交内容仍是 120000。
        self._write(root, "a.txt", "other.txt")
        self.assertEqual(CI.index_worktree_mixed(root), [])
        self.assertNotEqual(before, CI.capture(root)["candidate_sha256"])

    def test_new_path_regular_file_is_allowed(self):
        root = self._new_path_repo("100644", "regular")
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_new_path_symlink_without_head_baseline_is_mixed(self):
        root = self._new_path_repo("120000", "symlink")
        self.assertEqual(CI.index_worktree_mixed(root), ["new.txt"])

    def test_new_path_alias_shares_digest_but_gate_rejects_symlink(self):
        """F1 回归：同一内容可暂存成 100644/120000，摘要相同、提交对象不同。

        两个候选必须共享同一 HEAD（一个仓库 clone 出两份），否则 `init` 提交
        的时间戳差异会让摘要必然不同，这个断言就变成碰运气的同秒竞态。
        """
        base = self._repo()
        regular = self._new_path_repo("100644", "regular-alias", base=base)
        symlink = self._new_path_repo("120000", "symlink-alias", base=base)
        self.assertEqual(git(regular, "rev-parse", "HEAD"),
                         git(symlink, "rev-parse", "HEAD"))
        self.assertEqual(CI.capture(regular)["candidate_sha256"],
                         CI.capture(symlink)["candidate_sha256"])
        self.assertEqual(CI.index_worktree_mixed(regular), [])
        self.assertEqual(CI.index_worktree_mixed(symlink), ["new.txt"])
        git(regular, "commit", "-q", "-m", "alias")
        git(symlink, "commit", "-q", "-m", "alias")
        self.assertEqual(git(regular, "ls-tree", "HEAD", "new.txt").split()[0],
                         "100644")
        self.assertEqual(git(symlink, "ls-tree", "HEAD", "new.txt").split()[0],
                         "120000")

    def test_existing_regular_file_switched_to_symlink_is_mixed(self):
        root = self._repo()
        git(root, "config", "core.symlinks", "false")
        oid = subprocess.run(
            ["git", "-C", root, "hash-object", "-w", "--stdin"],
            input=b"base\n", stdout=subprocess.PIPE, check=True,
        ).stdout.decode().strip()
        git(root, "update-index", "--cacheinfo", f"120000,{oid},a.txt")
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])

    def test_dangling_symlink_is_safe_and_hashed_by_target(self):
        root = self._repo()
        self._link(root, "a.txt", "missing-target")
        git(root, "add", "a.txt")
        self.assertEqual(CI.index_worktree_mixed(root), [])
        changed = CI.capture(root)["changed_files"][0]
        self.assertEqual(changed["sha256"],
                         hashlib.sha256(b"missing-target").hexdigest())
        self.assertTrue(changed["mode"].startswith("l:"))

    def test_placeholder_with_skip_worktree_needs_head_link_baseline(self):
        """隐藏标志分支同样要求 HEAD 同路径是 120000（新增路径不可证明）。"""
        root = self._new_path_repo("120000", "hidden")
        git(root, "update-index", "--skip-worktree", "new.txt")
        oid = git(root, "ls-files", "-s", "new.txt").split()[1]
        index_facts = {"new.txt": ("120000", oid)}
        self.assertEqual(
            CI._hidden_flag_mixed(root, index_facts, True, False,
                                  {"a.txt": ("100644", "0" * 40)}),
            ["new.txt"])
        self.assertEqual(
            CI._hidden_flag_mixed(root, index_facts, True, False,
                                  {"new.txt": ("120000", oid)}), [])

    def test_placeholder_with_staged_target_change_is_mixed(self):
        root = self._placeholder_clone()
        oid = subprocess.run(
            ["git", "-C", root, "hash-object", "-w", "--stdin"],
            input=b"other.txt", stdout=subprocess.PIPE, check=True
        ).stdout.decode().strip()
        git(root, "update-index", "--cacheinfo", f"120000,{oid},a.txt")
        self.assertEqual(CI.index_worktree_mixed(root), ["a.txt"])


class UnreadablePathTests(_StateRepoCase):
    """M3：只有 ENOENT 才算稀疏缺失；权限/类型/循环错误一律失败关闭。"""

    def test_worktree_type_distinguishes_errors(self):
        root = self._repo()
        self.assertEqual(CI._worktree_type(root, "a.txt"), ("file", ""))
        self.assertEqual(CI._worktree_type(root, "absent.txt"), ("missing", ""))
        self.assertEqual(CI._worktree_type(root, "a.txt/child"),
                         ("unreadable", ""))       # ENOTDIR
        os.symlink("loop-b", os.path.join(root, "loop-a"))
        os.symlink("loop-a", os.path.join(root, "loop-b"))
        self.assertEqual(CI._worktree_type(root, "loop-a/child"),
                         ("unreadable", ""))       # ELOOP

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root 不受目录权限限制，无法真实制造 EACCES")
    def test_unreadable_directory_is_not_sparse_missing(self):
        root = self._repo()
        os.makedirs(os.path.join(root, "d"))
        self._write(root, "d/f.txt", "x\n")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "d")
        git(root, "update-index", "--skip-worktree", "d/f.txt")
        self.assertEqual(CI.index_worktree_mixed(root), [])
        directory = os.path.join(root, "d")
        os.chmod(directory, 0o000)
        try:
            self.assertEqual(CI.index_worktree_mixed(root), ["d/f.txt"])
        finally:
            os.chmod(directory, 0o755)
        self.assertEqual(CI.index_worktree_mixed(root), [])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root 不受目录权限限制，无法真实制造 EACCES")
    def test_unreadable_submodule_is_mixed(self):
        root = self._repo()
        inner = tempfile.mkdtemp(dir=self.base, prefix="inner-")
        git(inner, "init", "-q")
        git(inner, "config", "user.email", "t@example.com")
        git(inner, "config", "user.name", "tester")
        self._write(inner, "i.txt", "inner\n")
        git(inner, "add", "i.txt")
        git(inner, "commit", "-q", "-m", "inner")
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "sub")
        git(root, "commit", "-q", "-m", "sub")
        self.assertEqual(CI.index_worktree_mixed(root), [])
        sub = os.path.join(root, "sub")
        os.chmod(sub, 0o000)
        try:
            self.assertEqual(CI.index_worktree_mixed(root), ["sub"])
        finally:
            os.chmod(sub, 0o755)
        self.assertEqual(CI.index_worktree_mixed(root), [])


class SubmodulePointerTests(_StateRepoCase):
    """R4：父 HEAD gitlink / index gitlink / 子模块 HEAD 三路必须一致。"""

    def _parent(self) -> str:
        root = self._repo()
        inner = tempfile.mkdtemp(dir=self.base, prefix="inner-")
        git(inner, "init", "-q")
        git(inner, "config", "user.email", "t@example.com")
        git(inner, "config", "user.name", "tester")
        self._write(inner, "i.txt", "inner\n")
        git(inner, "add", "i.txt")
        git(inner, "commit", "-q", "-m", "inner")
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "sub")
        git(root, "commit", "-q", "-m", "add sub")
        sub = os.path.join(root, "sub")
        git(sub, "config", "user.email", "t@example.com")
        git(sub, "config", "user.name", "tester")
        return root

    def _commit_in_sub(self, root: str, text: str) -> str:
        sub = os.path.join(root, "sub")
        self._write(sub, f"{text}.txt", text + "\n")
        git(sub, "add", f"{text}.txt")
        git(sub, "commit", "-q", "-m", text)
        return git(sub, "rev-parse", "HEAD")

    def test_clean_initialized_submodule_is_safe(self):
        root = self._parent()
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_unstaged_pointer_move_is_mixed(self):
        root = self._parent()
        self._commit_in_sub(root, "m2")
        self.assertIn(" M", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_two_pointers_share_candidate_digest(self):
        """父 HEAD/index 不变、只移子模块 HEAD：摘要相同，必须拒绝。"""
        root = self._parent()
        self._commit_in_sub(root, "m2")
        first = CI.capture(root)
        self._commit_in_sub(root, "m3")
        second = CI.capture(root)
        self.assertEqual(first["candidate_sha256"],
                         second["candidate_sha256"])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_ignore_all_cannot_hide_pointer_move(self):
        """`submodule.<name>.ignore=all` 让 porcelain 完全不报指针移动。"""
        root = self._parent()
        self._commit_in_sub(root, "m2")
        git(root, "config", "submodule.sub.ignore", "all")
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_staged_new_gitlink_is_mixed(self):
        root = self._parent()
        self._commit_in_sub(root, "m2")
        git(root, "add", "sub")
        self.assertIn("M ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_index_and_sub_head_mismatch_is_mixed(self):
        root = self._parent()
        old = git(os.path.join(root, "sub"), "rev-parse", "HEAD")
        self._commit_in_sub(root, "m2")
        git(root, "add", "sub")
        git(os.path.join(root, "sub"), "checkout", "-q", old)
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_missing_submodule_directory_is_mixed(self):
        root = self._parent()
        shutil.rmtree(os.path.join(root, "sub"))
        self.assertIn(" D", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_uninitialized_submodule_directory_is_mixed(self):
        root = self._parent()
        sub = os.path.join(root, "sub")
        shutil.rmtree(sub)
        os.makedirs(sub)      # fresh clone 的未初始化形态：内容不可证明
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_dirty_submodule_worktree_is_mixed(self):
        """子模块工作区脏文件不被父仓库摘要绑定：评审内容与提交内容可能不同。"""
        root = self._parent()
        self._write(os.path.join(root, "sub"), "dirty.txt", "dirty\n")
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_dirty_submodule_worktree_keeps_candidate_digest(self):
        """脏子模块工作区不改变父仓库摘要，必须靠失败关闭兜住。"""
        root = self._parent()
        git(root, "config", "submodule.sub.ignore", "all")
        before = CI.capture(root)["candidate_sha256"]
        self._write(os.path.join(root, "sub"), "i.txt", "edited\n")
        after = CI.capture(root)["candidate_sha256"]
        self.assertEqual(before, after)
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_ignore_all_cannot_hide_dirty_worktree(self):
        root = self._parent()
        git(root, "config", "submodule.sub.ignore", "all")
        self._write(os.path.join(root, "sub"), "i.txt", "edited\n")
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_staged_modification_is_mixed(self):
        root = self._parent()
        sub = os.path.join(root, "sub")
        self._write(sub, "i.txt", "staged\n")
        git(sub, "add", "i.txt")
        git(root, "config", "submodule.sub.ignore", "all")
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_staged_deletion_is_mixed(self):
        root = self._parent()
        sub = os.path.join(root, "sub")
        git(sub, "rm", "-q", "i.txt")
        git(root, "config", "submodule.sub.ignore", "all")
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_untracked_file_is_mixed(self):
        root = self._parent()
        self._write(os.path.join(root, "sub"), "u.txt", "untracked\n")
        git(root, "config", "submodule.sub.ignore", "untracked")
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_ignored_artifact_is_safe(self):
        """忽略的构建产物不是提交内容，也不能让常规评审污染失败关闭。"""
        root = self._repo()
        inner = tempfile.mkdtemp(dir=self.base, prefix="inner-")
        git(inner, "init", "-q")
        git(inner, "config", "user.email", "t@example.com")
        git(inner, "config", "user.name", "tester")
        self._write(inner, ".gitignore", "build/\n")
        git(inner, "add", ".gitignore")
        git(inner, "commit", "-q", "-m", "ignore")
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "sub")
        git(root, "commit", "-q", "-m", "add sub")
        os.makedirs(os.path.join(root, "sub", "build"))
        self._write(os.path.join(root, "sub"), "build/out.bin", "artifact\n")
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_submodule_assume_unchanged_cannot_hide_edit(self):
        root = self._parent()
        sub = os.path.join(root, "sub")
        git(sub, "update-index", "--assume-unchanged", "i.txt")
        self._write(sub, "i.txt", "hidden\n")
        git(root, "config", "submodule.sub.ignore", "all")
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_skip_worktree_cannot_hide_edit(self):
        root = self._parent()
        sub = os.path.join(root, "sub")
        git(sub, "update-index", "--skip-worktree", "i.txt")
        self._write(sub, "i.txt", "hidden\n")
        git(root, "config", "submodule.sub.ignore", "all")
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_clean_sparse_checkout_is_safe(self):
        """子模块内部的正常稀疏检出（skip-worktree 且文件缺失）不得误判。"""
        root = self._repo()
        inner = tempfile.mkdtemp(dir=self.base, prefix="inner-")
        git(inner, "init", "-q")
        git(inner, "config", "user.email", "t@example.com")
        git(inner, "config", "user.name", "tester")
        self._write(inner, "i.txt", "i\n")
        self._write(inner, "other.txt", "o\n")
        git(inner, "add", "i.txt", "other.txt")
        git(inner, "commit", "-q", "-m", "inner")
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "sub")
        git(root, "commit", "-q", "-m", "add sub")
        sub = os.path.join(root, "sub")
        if git_allow_fail(sub, "sparse-checkout", "set", "--no-cone",
                          "/i.txt").returncode != 0:
            self.skipTest("当前 Git 不支持 sparse-checkout")
        markers = git(sub, "ls-files", "-v").splitlines()
        self.assertTrue(any(item.startswith("S ") for item in markers),
                        markers)
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_new_submodule_without_head_baseline_is_mixed(self):
        root = self._repo()
        inner = tempfile.mkdtemp(dir=self.base, prefix="inner-")
        git(inner, "init", "-q")
        git(inner, "config", "user.email", "t@example.com")
        git(inner, "config", "user.name", "tester")
        self._write(inner, "i.txt", "inner\n")
        git(inner, "add", "i.txt")
        git(inner, "commit", "-q", "-m", "inner")
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "sub")
        # 尚未提交：父 HEAD 没有同路径 gitlink 基准。
        self.assertIn("A ", [item[:2] for item in porcelain_entries(root)])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_submodule_without_commits_is_mixed(self):
        root = self._parent()
        sub = os.path.join(root, "sub")
        shutil.rmtree(sub)
        os.makedirs(sub)
        git(sub, "init", "-q")
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])


class NestedSubmoduleTests(_StateRepoCase):
    """C3：嵌套 gitlink 必须逐层可证明，否则失败关闭。"""

    @staticmethod
    def _module(root: str, name: str, text: str) -> str:
        git(root, "init", "-q")
        git(root, "config", "user.email", "t@example.com")
        git(root, "config", "user.name", "tester")
        with open(os.path.join(root, name), "w", encoding="utf-8") as fh:
            fh.write(f"{text}\n")
        git(root, "add", name)
        git(root, "commit", "-q", "-m", text)
        return root

    def _nested_parent(self, init: bool) -> str:
        inner = self._module(
            tempfile.mkdtemp(dir=self.base, prefix="inner-"), "n.txt", "n")
        middle = self._module(
            tempfile.mkdtemp(dir=self.base, prefix="middle-"),
            "m.txt", "m")
        git(middle, "-c", "protocol.file.allow=always", "submodule", "add",
            inner, "nested")
        git(middle, "commit", "-q", "-m", "add nested")
        root = self._repo()
        git(root, "-c", "protocol.file.allow=always", "submodule", "add",
            middle, "sub")
        git(root, "commit", "-q", "-m", "add sub")
        if init:
            git(root, "-c", "protocol.file.allow=always", "submodule",
                "update", "--init", "--recursive")
            # `submodule update` 是 clone：不继承源仓库的本地身份；宿主没有
            # 可用身份时（例如空 GECOS 的账号）git 会以退出码 128 拒绝提交。
            # 显式配置，避免测试依赖运行环境。
            for name in ("sub", os.path.join("sub", "nested")):
                checkout = os.path.join(root, name)
                git(checkout, "config", "user.email", "t@example.com")
                git(checkout, "config", "user.name", "tester")
        return root

    def test_nested_clean_is_safe(self):
        root = self._nested_parent(init=True)
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), [])

    def test_nested_dirty_worktree_is_mixed(self):
        root = self._nested_parent(init=True)
        git(root, "config", "submodule.sub.ignore", "all")
        self._write(os.path.join(root, "sub", "nested"), "n.txt", "dirty\n")
        self.assertEqual(porcelain_entries(root), [])
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_nested_pointer_move_is_mixed(self):
        root = self._nested_parent(init=True)
        nested = os.path.join(root, "sub", "nested")
        self._write(nested, "n2.txt", "n2\n")
        git(nested, "add", "n2.txt")
        git(nested, "commit", "-q", "-m", "n2")
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_nested_uninitialized_is_mixed(self):
        root = self._nested_parent(init=False)
        nested = os.path.join(root, "sub", "nested")
        shutil.rmtree(nested)
        os.makedirs(nested)
        self.assertEqual(CI.index_worktree_mixed(root), ["sub"])

    def test_depth_limit_fails_closed(self):
        root = self._nested_parent(init=True)
        with mock.patch.object(CI, "_MAX_SUBMODULE_DEPTH", 0):
            self.assertEqual(CI.index_worktree_mixed(root), ["sub"])


class StagedWithoutIndexEntryTests(unittest.TestCase):
    """R1：非删除条目取不到 stage-0 时必须失败关闭，不能静默放行。"""

    def _mixed(self, status: bytes, index_facts: dict) -> list[str]:
        with mock.patch.object(CI, "_is_git_repo", return_value=True), \
                mock.patch.object(CI, "_git_root", return_value="/tmp/fake"), \
                mock.patch.object(CI, "_status_raw", return_value=status), \
                mock.patch.object(CI, "_index_facts",
                                  return_value=index_facts), \
                mock.patch.object(CI, "_filemode_enabled", return_value=True), \
                mock.patch.object(CI, "_symlinks_enabled", return_value=True), \
                mock.patch.object(CI, "_hidden_flag_mixed",
                                  return_value=[]):
            return CI.index_worktree_mixed(".")

    def test_staged_non_deletion_without_stage0_is_mixed(self):
        self.assertEqual(
            self._mixed(b"M  a.txt\x00", {}), ["a.txt"])
        self.assertEqual(
            self._mixed(b"R  b.txt\x00a.txt\x00", {}), ["b.txt"])

    def test_staged_deletion_without_stage0_is_allowed(self):
        self.assertEqual(self._mixed(b"D  a.txt\x00", {}), [])


class SparseCheckoutTests(_StateRepoCase):
    """C4：正常稀疏检出（skip-worktree 条目）不得误判为混合态。"""

    def test_clean_sparse_checkout_is_not_mixed(self):
        root = self._repo()
        self._write(root, "b.txt", "b\n")
        git(root, "add", "b.txt")
        git(root, "commit", "-q", "-m", "b")
        if git_allow_fail(root, "sparse-checkout", "set", "--no-cone",
                          "/keep.txt").returncode != 0:
            self.skipTest("当前 Git 不支持 sparse-checkout")
        markers = git(root, "ls-files", "-v").splitlines()
        self.assertTrue(any(item.startswith("S ") for item in markers),
                        markers)     # 确认真的处在 skip-worktree 稀疏态
        self.assertEqual(CI.index_worktree_mixed(root), [])


if __name__ == "__main__":
    unittest.main()
