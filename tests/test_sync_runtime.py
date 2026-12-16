#!/usr/bin/env python3
"""sync_runtime.py 回归：分发范围、漂移检测、原子写入、prune、安全边界。

测试只操作临时目录；不读取也不写入真实的 ~/.zcode/skills/copilot。阶段九起旧
Reviewer 全局 Profile 已退役，不再参与分发。CLI 场景通过 --skill-dest 指向临时目标。
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
# 普通单测隔离：真实网络默认失败、凭据清除、HOME 指向临时目录。
_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(HERE)
SYNC_PATH = os.path.join(ROOT, "scripts-sync", "sync_runtime.py")


def load_sync():
    spec = importlib.util.spec_from_file_location("copilot_sync_runtime", SYNC_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


S = load_sync()


def write(path: str, text: str, mode: int = 0o664) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, mode)
    return path


def make_repo(root: str) -> None:
    write(os.path.join(root, "SKILL.md"),
          "---\nname: copilot\n---\n\n# test skill\n")
    write(os.path.join(root, "scripts", "a.py"), "print('a')\n", 0o755)
    write(os.path.join(root, "scripts", "b.py"), "print('b')\n")
    write(os.path.join(root, "references", "ref.md"), "# ref\n")
    # 以下都不参与分发
    write(os.path.join(root, "README.md"), "# readme\n")
    write(os.path.join(root, "docs", "X.md"), "# doc\n")
    write(os.path.join(root, "tests", "test_x.py"), "# test\n")
    write(os.path.join(root, "scripts-sync", "sync_runtime.py"), "# sync\n")
    write(os.path.join(root, "manifests", "source-baseline.sha256"), "")
    write(os.path.join(root, "scripts", "__pycache__", "a.pyc"), "pyc")
    write(os.path.join(root, "scripts", ".env"), "TOKEN=secret\n")
    write(os.path.join(root, "scripts", "id_rsa.key"), "KEY\n")


class ManifestScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        make_repo(self.root)

    def test_source_manifest_distributes_only_skill_scripts_references(self):
        manifest = S.source_manifest(self.root)
        self.assertEqual(sorted(manifest), [
            "SKILL.md", "references/ref.md", "scripts/a.py", "scripts/b.py",
        ])
        self.assertNotIn(".env", " ".join(manifest))
        self.assertFalse(any(k.endswith(".key") for k in manifest))

    def test_target_manifest_skips_audit_cache_and_temp_state(self):
        target = os.path.join(self.root, "runtime")
        write(os.path.join(target, "SKILL.md"), "x")
        write(os.path.join(target, "scripts", "a.py"), "x")
        write(os.path.join(target, ".audit", "copilot.jsonl"), "log")
        write(os.path.join(target, "scripts", "__pycache__", "a.pyc"), "pyc")
        write(os.path.join(target, "state.json"), "{}")
        manifest = S.target_manifest(target)
        self.assertEqual(sorted(manifest), ["SKILL.md", "scripts/a.py"])

    def test_compare_reports_missing_different_extra(self):
        target = os.path.join(self.root, "runtime")
        write(os.path.join(target, "SKILL.md"),
              "---\nname: copilot\n---\n\n# test skill\n")
        write(os.path.join(target, "scripts", "b.py"), "changed\n")
        write(os.path.join(target, "junk.txt"), "junk\n")
        src = S.source_manifest(self.root)
        dst = S.target_manifest(target)
        missing, different, extra = S.compare_maps(src, dst)
        self.assertEqual(missing, ["references/ref.md", "scripts/a.py"])
        self.assertEqual(different, ["scripts/b.py"])
        self.assertEqual(extra, ["junk.txt"])


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "repo")
        make_repo(self.root)
        self.target = os.path.join(self.tmp.name, "runtime")

    def test_apply_writes_and_preserves_extra(self):
        write(os.path.join(self.target, "SKILL.md"), "old\n")
        junk = write(os.path.join(self.target, "junk.txt"), "keep\n")
        before = S.sha256(junk)
        result = S.apply_tree(self.root, self.target)
        self.assertEqual(result["written"], 4)
        self.assertEqual(result["pruned"], 0)
        self.assertTrue(os.path.exists(junk))
        self.assertEqual(S.sha256(junk), before)
        self.assertEqual(result["unmanaged_preserved"], 1)
        src = S.source_manifest(self.root)
        dst = S.target_manifest(self.target)
        for rel, digest in src.items():
            self.assertEqual(dst[rel], digest)
        self.assertEqual(
            stat.S_IMODE(os.stat(os.path.join(self.target, "scripts", "a.py")).st_mode),
            0o755)
        self.assertFalse(os.path.exists(os.path.join(self.target, "scripts", ".env")))
        self.assertFalse(os.path.exists(os.path.join(self.target, "README.md")))

    def test_apply_aborts_if_unmanaged_file_changes(self):
        """未受管文件只读：同步实现哪怕只是“顺带”改它，也必须中止而不是静默通过。"""
        junk = write(os.path.join(self.target, "junk.txt"), "keep\n")
        original = S.copy_atomic

        def tampering(src: str, dest: str) -> None:
            original(src, dest)
            with open(junk, "a", encoding="utf-8") as fh:
                fh.write("tampered\n")

        S.copy_atomic = tampering
        try:
            with self.assertRaises(S.SyncError) as ctx:
                S.apply_tree(self.root, self.target)
        finally:
            S.copy_atomic = original
        self.assertIn("未受管文件", str(ctx.exception))
        self.assertIn("junk.txt", str(ctx.exception))

    def test_apply_creates_missing_destination_tree(self):
        nested = os.path.join(self.target, "deep", "skill")
        result = S.apply_tree(self.root, nested)
        self.assertGreater(result["written"], 0)
        self.assertTrue(os.path.isfile(os.path.join(nested, "SKILL.md")))

    def test_prune_requires_old_managed_manifest(self):
        """没有旧受管清单就不删任何东西：不能按“运行时多出”整树清理。"""
        write(os.path.join(self.target, "junk.txt"), "keep\n")
        with self.assertRaises(S.SyncError):
            S.apply_tree(self.root, self.target, prune=True)
        self.assertTrue(os.path.exists(os.path.join(self.target, "junk.txt")))

    def test_prune_only_removes_verified_old_managed_files(self):
        """只删旧受管清单内、内容未被本地改动的退役文件。"""
        retired = "old_module.py"
        write(os.path.join(self.target, retired), "old-module\n")
        write(os.path.join(self.target, "scripts", "kept.py"), "本地改过\n")
        write(os.path.join(self.target, "junk.txt"), "未受管\n")
        write(os.path.join(self.target, ".audit", "copilot.jsonl"), "audit\n")
        write(os.path.join(self.target, "state.json"), "{}\n")
        write(os.path.join(self.target, "scripts", ".env"), "TOKEN=secret\n")
        manifest = {
            retired: hashlib.sha256(b"old-module\n").hexdigest(),
            "scripts/kept.py": hashlib.sha256("原始内容\n".encode("utf-8")).hexdigest(),
        }
        result = S.apply_tree(self.root, self.target, prune=True,
                              prune_from=manifest)
        self.assertEqual(result["prune_plan"], [retired])
        self.assertEqual(result["pruned"], 1)
        self.assertFalse(os.path.exists(os.path.join(self.target, retired)))
        self.assertTrue(os.path.exists(os.path.join(self.target, "junk.txt")))
        self.assertTrue(os.path.exists(
            os.path.join(self.target, "scripts", "kept.py")))
        self.assertTrue(os.path.exists(
            os.path.join(self.target, ".audit", "copilot.jsonl")))
        self.assertTrue(os.path.exists(os.path.join(self.target, "state.json")))
        self.assertTrue(os.path.exists(
            os.path.join(self.target, "scripts", ".env")))

    def test_apply_rejects_same_or_nested_destination(self):
        with self.assertRaises(S.SyncError):
            S.apply_tree(self.root, self.root)
        with self.assertRaises(S.SyncError):
            S.apply_tree(self.root, os.path.join(self.root, "scripts", "nested"))
        with self.assertRaises(S.SyncError):
            S.apply_tree(self.root, self.tmp.name)


class SymlinkAndPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "repo")
        make_repo(self.root)

    def test_source_symlink_file_is_rejected(self):
        link = os.path.join(self.root, "scripts", "link.py")
        os.symlink(os.path.join(self.root, "scripts", "a.py"), link)
        with self.assertRaises(S.SyncError):
            S.source_manifest(self.root)

    def test_target_symlink_file_is_rejected(self):
        target = os.path.join(self.tmp.name, "runtime")
        write(os.path.join(target, "SKILL.md"), "x")
        os.symlink(os.path.join(self.root, "SKILL.md"),
                   os.path.join(target, "linked.md"))
        with self.assertRaises(S.SyncError):
            S.target_manifest(target)

    def test_symlinked_target_root_is_rejected(self):
        real = os.path.join(self.tmp.name, "real")
        write(os.path.join(real, "SKILL.md"), "x")
        link = os.path.join(self.tmp.name, "runtime-link")
        os.symlink(real, link)
        with self.assertRaises(S.SyncError):
            S.target_manifest(link)

    def test_destination_escape_is_rejected(self):
        target = os.path.join(self.tmp.name, "runtime")
        os.makedirs(target)
        with self.assertRaises(S.SyncError):
            S._safe_dest(target, "../outside.txt")
        with self.assertRaises(S.SyncError):
            S._safe_dest(target, "/etc/passwd")

    def test_symlinked_parent_escaping_root_is_rejected(self):
        target = os.path.join(self.tmp.name, "runtime")
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(target)
        os.makedirs(outside)
        os.symlink(outside, os.path.join(target, "scripts"))
        with self.assertRaises(S.SyncError):
            S._safe_dest(target, "scripts/a.py")

    def test_symlinked_parent_to_root_ancestor_is_rejected(self):
        """根内父目录链接到根的祖先时，旧实现会因 common == probe_real 放行。"""
        target = os.path.join(self.tmp.name, "runtime")
        os.makedirs(target)
        os.symlink(self.tmp.name, os.path.join(target, "scripts"))
        with self.assertRaises(S.SyncError):
            S._safe_dest(target, "scripts/a.py")

    def test_missing_root_is_created_along_existing_ancestor(self):
        target = os.path.join(self.tmp.name, "new", "runtime")
        dest = S._safe_dest(target, "SKILL.md")
        self.assertEqual(dest, os.path.join(os.path.realpath(target), "SKILL.md"))
        S.copy_atomic(os.path.join(self.root, "SKILL.md"), dest)
        self.assertTrue(os.path.isfile(dest))

    def test_nested_new_directory_inside_existing_root_is_allowed(self):
        target = os.path.join(self.tmp.name, "runtime")
        os.makedirs(target)
        dest = S._safe_dest(target, "references/new.md")
        self.assertTrue(dest.startswith(os.path.realpath(target) + os.sep))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_root = self.tmp.name
        self.skill_dest = os.path.join(self.tmp_root, "skill")
        # 用真实源码构造一份完整运行时副本，验证 CLI 的 check/apply 行为。
        for rel in S.source_manifest(ROOT):
            S.copy_atomic(os.path.join(ROOT, rel), os.path.join(self.skill_dest, rel))

    def run_cli(self, *args):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = S.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_check_reports_clean_and_drift(self):
        code, out, _ = self.run_cli("--check", "--skill-dest", self.skill_dest)
        self.assertEqual(code, 0, out)
        write(os.path.join(self.skill_dest, "SKILL.md"), "drifted\n")
        code, out, _ = self.run_cli("--check", "--skill-dest", self.skill_dest)
        self.assertEqual(code, 1, out)
        self.assertIn("SKILL.md", out)

    def test_apply_syncs_target_and_reruns_clean(self):
        write(os.path.join(self.skill_dest, "SKILL.md"), "drifted\n")
        # 该用例故意从工作区（在开发/CI 中都可能是脏的）同步，显式允许脏源；
        # 干净树上 --allow-dirty 为无操作。
        code, out, _ = self.run_cli("--apply", "--skill-dest", self.skill_dest,
                                    "--force", "--allow-dirty")
        self.assertEqual(code, 0, out)
        code, out, _ = self.run_cli("--check", "--skill-dest", self.skill_dest)
        self.assertEqual(code, 0, out)
        self.assertIn("缺失 0，不同 0", out)

    def test_apply_writes_only_managed_files_by_default(self):
        """默认同步的写入范围必须等于受管文件集合：不产生清单外 __pycache__。"""
        write(os.path.join(self.skill_dest, "SKILL.md"), "drifted\n")

        def tree():
            found = set()
            for dirpath, dirnames, filenames in os.walk(self.skill_dest):
                dirnames[:] = [name for name in dirnames if name != "__pycache__"]
                for name in filenames:
                    found.add(os.path.relpath(os.path.join(dirpath, name),
                                              self.skill_dest))
            return found

        before = tree()
        code, out, err = self.run_cli("--apply", "--skill-dest", self.skill_dest,
                                      "--force", "--allow-dirty")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(tree(), before)
        self.assertFalse(os.path.exists(
            os.path.join(self.skill_dest, "scripts", "__pycache__")))
        manifest = S.source_manifest(ROOT)
        actual = {os.path.relpath(os.path.join(dirpath, name), self.skill_dest)
                  for dirpath, _, filenames in os.walk(self.skill_dest)
                  for name in filenames
                  if "__pycache__" not in dirpath}
        self.assertEqual(actual, set(manifest))

    def test_prune_requires_apply(self):
        code, _, err = self.run_cli("--prune", "--skill-dest", self.skill_dest)
        self.assertEqual(code, 2)
        self.assertIn("--prune", err)

    def test_prune_without_manifest_refused(self):
        code, _, err = self.run_cli("--apply", "--prune",
                                    "--skill-dest", self.skill_dest,
                                    "--force", "--allow-dirty")
        self.assertEqual(code, 2)
        self.assertIn("--prune-from", err)

    def test_prune_from_limits_deletions(self):
        retired = "scripts/old-module.py"
        write(os.path.join(self.skill_dest, retired), "old\n")
        write(os.path.join(self.skill_dest, "junk.txt"), "keep\n")
        manifest = os.path.join(self.tmp_root, "old.sha256")
        with open(manifest, "w", encoding="utf-8") as fh:
            fh.write(hashlib.sha256(b"old\n").hexdigest() + "  " + retired + "\n")
        code, out, err = self.run_cli("--apply", "--prune",
                                      "--prune-from", manifest,
                                      "--skill-dest", self.skill_dest,
                                      "--force", "--allow-dirty")
        self.assertEqual(code, 0, out + err)
        self.assertIn("prune: " + retired, out)
        self.assertFalse(os.path.exists(os.path.join(self.skill_dest, retired)))
        self.assertTrue(os.path.exists(os.path.join(self.skill_dest, "junk.txt")))

    def test_apply_refuses_unknown_target_without_force(self):
        other = os.path.join(self.tmp_root, "other")
        os.makedirs(other)
        code, _, err = self.run_cli("--apply", "--skill-dest", other)
        self.assertEqual(code, 2)
        self.assertIn("不像 Copilot skill", err)


class RealDistributionTests(unittest.TestCase):
    """真实仓库的分发范围：SOL 层进入运行时，历史/测试目录不进入。"""

    def test_sol_layer_is_distributed_and_legacy_is_not(self):
        manifest = S.source_manifest(ROOT)
        for rel in ("SKILL.md", "scripts/sol_call.py",
                    "scripts/candidate_identity.py", "scripts/copilot_sol.py",
                    "scripts/copilot_stop_guard.py", "scripts/lib_common.py",
                    "references/final-review.md"):
            self.assertIn(rel, manifest)
        self.assertFalse([k for k in manifest if k.startswith("legacy/")])
        self.assertFalse([k for k in manifest if k.startswith("tests/")])
        self.assertNotIn("agents/reviewer.md", manifest)
        # 工作区只读 Profile 由项目工作区加载，不分发。
        self.assertNotIn("agents/independent-readonly.md", manifest)
        self.assertFalse([k for k in manifest if k.startswith(".zcode/")])
        # Dot / 治理层已退役，不得重新进入分发集合。
        retired = ("scripts/dot_control.py", "scripts/dot_bridge.py",
                   "scripts/governance.py", "scripts/cognition_call.py",
                   "scripts/cognition_schedule.py", "scripts/copilot_dispatch.py",
                   "scripts/review_policy.py", "scripts/native_bridge.py",
                   "scripts/call_gpt.py", "scripts/review_ledger.py",
                   "scripts/reply_protocol.py")
        for rel in retired:
            self.assertNotIn(rel, manifest)

    def test_real_manifest_matches_git_tracked_source(self):
        self.assertEqual(S.verify_baseline(ROOT), [])


class BaselineGenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        make_repo(self.root)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "add", "SKILL.md",
                        "scripts/a.py", "scripts/b.py", "references/ref.md"],
                       check=True)

    def test_untracked_distributed_file_is_not_in_baseline(self):
        path = os.path.join(self.root, "scripts", "local_only.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("print('local')\n")
        out, count, untracked = S.write_baseline(self.root)
        self.assertEqual(count, 4)
        self.assertEqual(untracked, ["scripts/local_only.py"])
        self.assertEqual(S.verify_baseline(self.root), [])
        with open(out, encoding="utf-8") as fh:
            self.assertNotIn("local_only.py", fh.read())

    def test_missing_tracked_file_refuses_baseline(self):
        os.remove(os.path.join(self.root, "scripts", "b.py"))
        with self.assertRaises(S.SyncError):
            S.write_baseline(self.root)


class DowngradeAndDirtyGuardTests(unittest.TestCase):
    """防降级与 WIP 防污染：源版本低于运行时、或源工作区脏时默认拒绝 --apply。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        make_repo(self.repo)
        write(os.path.join(self.repo, "scripts", "copilot_sol.py"),
              '__version__ = "9.29.0"\n')
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.repo, "-c", "user.email=t@t",
                        "-c", "user.name=t", "commit", "-qm", "init"], check=True)
        self.target = os.path.join(self.tmp.name, "target")
        write(os.path.join(self.target, "SKILL.md"),
              "---\nname: copilot\n---\n")
        write(os.path.join(self.target, "scripts", "copilot_sol.py"),
              '__version__ = "9.29.0"\n')
        self._orig_repo = S.REPO_ROOT
        S.REPO_ROOT = self.repo
        self.addCleanup(lambda: setattr(S, "REPO_ROOT", self._orig_repo))

    def run_cli(self, *args):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = S.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_check_prints_source_identity_and_target_version(self):
        code, out, _ = self.run_cli("--check", "--skill-dest", self.target)
        self.assertIn("源身份：HEAD", out)
        self.assertIn("运行时版本 9.29.0", out)
        self.assertIn("工作区干净", out)

    def test_apply_refuses_downgrade(self):
        write(os.path.join(self.target, "scripts", "copilot_sol.py"),
              '__version__ = "9.30.0"\n')
        code, out, err = self.run_cli("--apply", "--skill-dest", self.target)
        self.assertEqual(code, 2, err)
        self.assertIn("拒绝降级同步", err)
        self.assertIn("降级风险", out)

    def test_allow_downgrade_proceeds(self):
        write(os.path.join(self.target, "scripts", "copilot_sol.py"),
              '__version__ = "9.30.0"\n')
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target,
                                    "--allow-downgrade")
        self.assertEqual(code, 0, err)

    def test_apply_refuses_dirty_source(self):
        write(os.path.join(self.repo, "scripts", "a.py"), "print('changed')\n")
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target)
        self.assertEqual(code, 2, err)
        self.assertIn("未提交的受分发文件改动", err)

    def test_allow_dirty_proceeds(self):
        write(os.path.join(self.repo, "scripts", "a.py"), "print('changed')\n")
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target,
                                    "--allow-dirty")
        self.assertEqual(code, 0, err)

    def test_apply_refuses_unknown_target_version(self):
        # 已安装（有 SKILL.md/name: copilot）但读不出版本：无法证明不是降级。
        write(os.path.join(self.target, "scripts", "copilot_sol.py"),
              "print('no version')\n")
        code, out, err = self.run_cli("--apply", "--skill-dest", self.target)
        self.assertEqual(code, 2, err)
        self.assertIn("版本不可判定", err)
        self.assertIn("无法证明不是降级", err)

    def test_apply_refuses_unknown_source_version(self):
        write(os.path.join(self.repo, "scripts", "copilot_sol.py"),
              "print('no version')\n")
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target)
        self.assertEqual(code, 2, err)
        self.assertIn("版本不可判定", err)

    def test_allow_unknown_version_proceeds(self):
        write(os.path.join(self.repo, "scripts", "copilot_sol.py"),
              "print('no version')\n")
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target,
                                    "--allow-dirty", "--allow-unknown-version")
        self.assertEqual(code, 0, err)

    def test_first_install_without_target_version_is_allowed(self):
        # 首次安装（目标还不存在）没有“已安装版本”可比，不要求版本覆盖开关。
        fresh = os.path.join(self.tmp.name, "fresh")
        code, _, err = self.run_cli("--apply", "--skill-dest", fresh,
                                    "--force")
        self.assertEqual(code, 0, err)

    def test_allow_dirty_does_not_bypass_version_guard(self):
        write(os.path.join(self.repo, "scripts", "copilot_sol.py"),
              "print('no version')\n")
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target,
                                    "--allow-dirty")
        self.assertEqual(code, 2, err)
        self.assertIn("版本不可判定", err)

    def test_allow_unknown_version_does_not_bypass_dirty_guard(self):
        write(os.path.join(self.repo, "scripts", "a.py"), "print('changed')\n")
        code, _, err = self.run_cli("--apply", "--skill-dest", self.target,
                                    "--allow-unknown-version")
        self.assertEqual(code, 2, err)
        self.assertIn("未提交的受分发文件改动", err)


if __name__ == "__main__":
    unittest.main()
