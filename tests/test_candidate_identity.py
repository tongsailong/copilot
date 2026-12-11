"""候选身份：稳定摘要、变更检测、APK 与证据文件绑定。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import candidate_identity as CI  # noqa: E402


def git(root: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", root] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True)
    return proc.stdout.decode("utf-8", errors="replace").strip()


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


if __name__ == "__main__":
    unittest.main()
