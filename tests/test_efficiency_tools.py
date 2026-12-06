#!/usr/bin/env python3
"""tools/ 下效率工具的回归测试：分片计划/汇总、任务级归因口径。"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

_CACHE: dict[str, object] = {}


def load_tool(name: str):
    if name not in _CACHE:
        path = os.path.join(ROOT, "tools", name + ".py")
        spec = importlib.util.spec_from_file_location("tool_" + name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _CACHE[name] = module
    return _CACHE[name]


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class ShardPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="parallel-plan-")
        self.tests_dir = os.path.join(self.tmp, "tests")
        _write(os.path.join(self.tests_dir, "test_light.py"),
               "class T:\n    def test_a(self):\n        pass\n")
        _write(os.path.join(self.tests_dir, "test_heavy.py"),
               "import subprocess\n\ndef helper():\n"
               + "".join(f"    subprocess.run(['true'])\n" for _ in range(20))
               + "\nclass T:\n    def test_a(self):\n        pass\n")
        _write(os.path.join(self.tests_dir, "test_mid.py"),
               "".join("class T:\n    def test_x%d(self):\n        pass\n\n" % i
                       for i in range(30)))
        for name in ("helper.py", "t4_acceptance.py"):
            _write(os.path.join(self.tests_dir, name), "X = 1\n")

    def test_discovery_ignores_helpers(self):
        runner = load_tool("run_tests_parallel")
        modules = runner.discover_modules(self.tests_dir)
        self.assertEqual(modules, ["test_heavy", "test_light", "test_mid"])

    def test_plan_covers_every_module_once(self):
        runner = load_tool("run_tests_parallel")
        modules = runner.discover_modules(self.tests_dir)
        shards = runner.plan_shards(self.tests_dir, modules, 2)
        flat = [m for shard in shards for m in shard]
        self.assertEqual(sorted(flat), sorted(modules))
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(runner.plan_shards(self.tests_dir, modules, 2), shards)

    def test_spawn_heavy_module_weighted_higher(self):
        runner = load_tool("run_tests_parallel")
        heavy = runner.module_weight(os.path.join(self.tests_dir, "test_heavy.py"))
        light = runner.module_weight(os.path.join(self.tests_dir, "test_light.py"))
        self.assertGreater(heavy, light * 3)

    def test_jobs_larger_than_modules_is_clamped(self):
        runner = load_tool("run_tests_parallel")
        shards = runner.plan_shards(self.tests_dir, ["test_light"], 8)
        self.assertEqual(shards, [["test_light"]])


class WorkerOutputTests(unittest.TestCase):
    def test_ok_output(self):
        runner = load_tool("run_tests_parallel")
        parsed = runner.parse_worker_output(
            "\nRan 12 tests in 3.5s\n\nOK (skipped=2)\n")
        self.assertEqual(parsed["ran"], 12)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["skipped"], 2)
        self.assertEqual(parsed["failures"], 0)

    def test_failed_output(self):
        runner = load_tool("run_tests_parallel")
        parsed = runner.parse_worker_output(
            "\nRan 7 tests in 1.0s\n\nFAILED (failures=2, errors=1)\n")
        self.assertFalse(parsed["ok"])
        self.assertEqual((parsed["failures"], parsed["errors"]), (2, 1))

    def test_inner_subprocess_output_does_not_override_shard_verdict(self):
        """用例里断言"失败命令退 1"会产生前置 FAILED；分片结论取最后一个汇总块。"""
        runner = load_tool("run_tests_parallel")
        parsed = runner.parse_worker_output(
            "\nFAIL: test_bad\nRan 1 test in 0.001s\n\nFAILED (failures=1)\n"
            "\n--\nRan 98 tests in 9.6s\n\nOK\n")
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["ran"], 98)
        self.assertEqual(parsed["failures"], 0)

    def test_unparseable_output_is_flagged(self):
        runner = load_tool("run_tests_parallel")
        parsed = runner.parse_worker_output("ImportError: boom\n")
        self.assertIsNone(parsed["ok"])
        aggregate = runner.aggregate([{"ran": 0, "failures": 0, "errors": 0,
                                       "skipped": 0, "ok": None, "returncode": 1,
                                       "timed_out": False}])
        self.assertFalse(aggregate["ok"])
        self.assertEqual(aggregate["unparsed"], 1)

    def test_aggregate_sums_and_timeouts(self):
        runner = load_tool("run_tests_parallel")
        good = {"ran": 5, "failures": 0, "errors": 0, "skipped": 1, "ok": True,
                "returncode": 0, "timed_out": False}
        slow = {"ran": 0, "failures": 0, "errors": 0, "skipped": 0, "ok": None,
                "returncode": -1, "timed_out": True}
        aggregate = runner.aggregate([good, slow])
        self.assertFalse(aggregate["ok"])
        self.assertEqual(aggregate["tests"], 5)
        self.assertEqual(aggregate["timeouts"], 1)


class RunnerEndToEndTests(unittest.TestCase):
    def test_runs_fake_modules_and_reports_json(self):
        runner = load_tool("run_tests_parallel")
        tmp = tempfile.mkdtemp(prefix="parallel-e2e-")
        tests_dir = os.path.join(tmp, "tests")
        _write(os.path.join(tests_dir, "test_one.py"),
               "import unittest\n\nclass T(unittest.TestCase):\n"
               "    def test_ok(self):\n        self.assertTrue(True)\n")
        _write(os.path.join(tests_dir, "test_two.py"),
               "import unittest\n\nclass T(unittest.TestCase):\n"
               "    def test_skip(self):\n        self.skipTest('x')\n")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = runner.main(["--root", tmp, "--tests-dir", tests_dir,
                                "--jobs", "2", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["schema"], "copilot-parallel-tests/v1")
        self.assertEqual(payload["tests"], 2)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["skipped"], 1)

    def test_failing_module_exits_one(self):
        runner = load_tool("run_tests_parallel")
        tmp = tempfile.mkdtemp(prefix="parallel-fail-")
        tests_dir = os.path.join(tmp, "tests")
        _write(os.path.join(tests_dir, "test_bad.py"),
               "import unittest\n\nclass T(unittest.TestCase):\n"
               "    def test_bad(self):\n        self.fail('intentional')\n")
        buffer = io.StringIO()
        errors = io.StringIO()
        with redirect_stdout(buffer), redirect_stderr(errors):
            code = runner.main(["--root", tmp, "--tests-dir", tests_dir, "--jobs", "1"])
        self.assertEqual(code, 1)
        self.assertIn("FAILED", buffer.getvalue())


class FailureRerunTests(unittest.TestCase):
    """失败复跑：只跑上次失败的用例，而不是整包重来。"""

    def make_workspace(self, *, fail: bool) -> tuple[str, str]:
        tmp = tempfile.mkdtemp(prefix="parallel-rerun-")
        tests_dir = os.path.join(tmp, "tests")
        body = "        self.fail('intentional')" if fail else "        self.assertTrue(True)"
        _write(os.path.join(tests_dir, "test_alpha.py"),
               "import unittest\n\nclass T(unittest.TestCase):\n"
               f"    def test_a(self):\n{body}\n"
               "    def test_b(self):\n        self.assertTrue(True)\n")
        _write(os.path.join(tests_dir, "test_beta.py"),
               "import unittest\n\nclass T(unittest.TestCase):\n"
               "    def test_c(self):\n        self.assertTrue(True)\n")
        return tmp, tests_dir

    def test_saved_failure_ids_cover_only_failing_cases(self):
        runner = load_tool("run_tests_parallel")
        tmp, tests_dir = self.make_workspace(fail=True)
        out = os.path.join(tmp, "failed.json")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = runner.main(["--root", tmp, "--tests-dir", tests_dir,
                                "--jobs", "1", "--save-failures", out])
        self.assertEqual(code, 1)
        with open(out, encoding="utf-8") as fh:
            payload = json.load(fh)
        self.assertEqual(payload["schema"], "copilot-parallel-tests-failures/v1")
        self.assertEqual(payload["cases"], ["test_alpha.T.test_a"])

    def test_only_reruns_listed_cases_and_clears_stale_manifest(self):
        runner = load_tool("run_tests_parallel")
        tmp, tests_dir = self.make_workspace(fail=False)
        manifest = os.path.join(tmp, "failed.json")
        _write(manifest, json.dumps({"schema": "x", "cases": ["test_alpha.T.test_a"]}))
        out = os.path.join(tmp, "after.json")
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = runner.main(["--root", tmp, "--tests-dir", tests_dir,
                                "--only", manifest, "--jobs", "2",
                                "--json", "--save-failures", out])
        self.assertEqual(code, 0, buffer.getvalue())
        payload = json.loads(buffer.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["tests"], 1)  # 只跑被点名的用例
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["failed_cases"], [])
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["cases"], [])

    def test_plain_text_manifest_is_accepted(self):
        runner = load_tool("run_tests_parallel")
        tmp = tempfile.mkdtemp(prefix="parallel-rerun-txt-")
        manifest = os.path.join(tmp, "ids.txt")
        _write(manifest, "# 注释\n test_a.T.test_x \n\n")
        self.assertEqual(runner.load_case_ids(manifest), ["test_a.T.test_x"])

    def test_foreign_fail_lines_are_not_collected(self):
        """用例内部运行的失败子命令会带 FAIL 行；不能写进复跑清单。"""
        runner = load_tool("run_tests_parallel")
        results = [{"modules": ["test_real"], "stdout":
                    "FAIL: test_other (test_other.T.test_other)\n"
                    "FAIL: test_bad (test_real.T.test_bad)\n", "stderr": ""}]
        self.assertEqual(runner.collect_failed_ids(results), ["test_real.T.test_bad"])

    def test_fail_header_formats_across_python_versions(self):
        """3.11+ 括号内是完整 id，3.10 只到类：两种都要还原成完整用例 id。

        真实回归：CI 的 Python 3.10 作业把 `FAIL: test_a (test_alpha.T)` 解析成
        `test_alpha.T`，与期望的 `test_alpha.T.test_a` 不一致。
        """
        runner = load_tool("run_tests_parallel")
        modern = "FAIL: test_a (test_alpha.T.test_a)\n"
        legacy = "FAIL: test_a (test_alpha.T)\n"
        errors = ("ERROR: test_b (test_alpha.T.test_b)\n"
                  "ERROR: test_b (test_alpha.T)\n")
        self.assertEqual(runner.failed_case_ids(modern + legacy), ["test_alpha.T.test_a"])
        self.assertEqual(runner.failed_case_ids(errors), ["test_alpha.T.test_b"])
        # 类级错误（如 setUpClass）保留类 id，不拼出不可运行的方法名。
        self.assertEqual(runner.failed_case_ids("ERROR: setUpClass (test_alpha.T)\n"),
                         ["test_alpha.T"])
        self.assertEqual(
            runner.failed_case_ids("ERROR: setUpClass (test_alpha.T.setUpClass)\n"),
            ["test_alpha.T.setUpClass"])

    def test_case_shards_keep_modules_together(self):
        runner = load_tool("run_tests_parallel")
        ids = ["test_a.T.test_1", "test_a.T.test_2", "test_b.T.test_3"]
        shards = runner.plan_case_shards(ids, 2)
        self.assertEqual(sorted(sum(shards, [])), sorted(ids))
        self.assertTrue(any({"test_a.T.test_1", "test_a.T.test_2"} <= set(s) for s in shards))

    def test_empty_manifest_exits_zero(self):
        runner = load_tool("run_tests_parallel")
        tmp, tests_dir = self.make_workspace(fail=False)
        manifest = os.path.join(tmp, "empty.json")
        _write(manifest, json.dumps({"cases": []}))
        with redirect_stdout(io.StringIO()):
            code = runner.main(["--root", tmp, "--tests-dir", tests_dir, "--only", manifest])
        self.assertEqual(code, 0)


def _time_iso(ms: int) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


class TaskMetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="task-metrics-")
        self.workspace = os.path.join(self.tmp, "ws")
        self.db = os.path.join(self.tmp, "host.sqlite")
        self.now_ms = int(time.time() * 1000)
        self.created_ms = self.now_ms - 3600 * 1000
        self.closed_ms = self.now_ms - 600 * 1000
        task_dir = os.path.join(self.workspace, ".copilot-tasks", "t-one")
        _write(os.path.join(task_dir, "state.json"), json.dumps({
            "task_id": "t-one", "task_kind": "feature", "risk": "medium",
            "created": _time_iso(self.created_ms),
            "closure": {"closed": True, "closed_at": _time_iso(self.closed_ms)},
            "criteria": [{"criterion_id": "C1", "description": "x"}],
            "work_items": [{"id": "W1"}, {"id": "W2"}],
            "history": [{"event": "a"}], "evidence": [{"id": "E1"}],
            "cognition_calls": [{"call_id": "SC1"}],
        }))
        _write(os.path.join(task_dir, "session.json"), json.dumps({
            "sessions": [{"session_id": "sess_test"}]}))
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            create table model_usage (session_id text, started_at integer, duration_ms integer,
                input_tokens integer, cache_read_input_tokens integer, output_tokens integer,
                tool_call_count integer, query_source text);
            create table tool_usage (session_id text, tool_call_id text, started_at integer,
                duration_ms integer, status text, tool_name text, output_bytes integer);
            create table part (session_id text, time_created integer, data text);
        """)
        conn.execute("insert into model_usage values ('sess_test',?,60000,1000,900,200,3,'')",
                     (self.created_ms + 1000,))
        conn.execute("insert into tool_usage values ('sess_test','c1',?,2000,'completed','Bash',500)",
                     (self.created_ms + 2000,))
        conn.execute("insert into tool_usage values ('sess_test','c2',?,1000,'failed','Edit',10)",
                     (self.created_ms + 3000,))
        command = ("cd /x && python3 -B -m unittest discover -s tests -p 'test_*.py' "
                   "&& python3 -B scripts-sync/sync_runtime.py --check")
        conn.execute("insert into part values ('sess_test',?,?)",
                     (self.created_ms + 4000,
                      json.dumps({"type": "tool", "tool": "Bash",
                                  "state": {"input": {"command": command}}})))
        conn.commit()
        conn.close()

    def test_attribution_totals(self):
        metrics = load_tool("task_metrics")
        report = metrics.build_report(self.workspace, self.db, 30, False, None, 8)
        self.assertEqual(report["coverage"]["in_window"], 1)
        totals = report["totals"]
        self.assertEqual(totals["requests"], 1)
        self.assertEqual(totals["model_h"], 0.02)
        self.assertEqual(totals["tool_calls"], 2)
        self.assertEqual(totals["tool_failed"], 1)
        self.assertEqual(totals["tools_per_req"], 2.0)
        row = report["tasks"][0]
        self.assertEqual(row["criteria"], 1)
        self.assertEqual(row["work_items"], 2)
        self.assertEqual(row["cache_pct"], 90.0)
        self.assertEqual(report["projection"]["status"], "unavailable")

    def test_scan_counts_command_facts_and_projection(self):
        metrics = load_tool("task_metrics")
        report = metrics.build_report(self.workspace, self.db, 30, True, 60.0, 4, 12.0)
        row = report["tasks"][0]
        self.assertEqual(row["scan"]["full_suite_runs"], 1)
        self.assertEqual(row["scan"]["full_suite_calls"], 1)
        self.assertEqual(row["scan"]["full_suite_mentions"], 0)
        self.assertEqual(row["scan"]["duplicate_extra"], 0)
        self.assertEqual(report["totals"]["full_suite_runs"], 1)
        projection = report["projection"]
        self.assertEqual(projection["estimated_test_wall_h"], 0.02)
        self.assertEqual(projection["parallel_seconds"], 12.0)
        self.assertEqual(projection["speedup"], 5.0)
        self.assertEqual(projection["upper_bound_saved_h"], 0.01)
        self.assertEqual(projection["replaceable_runs"], 1)

    def test_projection_requires_measured_parallel_seconds(self):
        """回归：曾用 suite/jobs 线性推算并行耗时（16 分片当成 16 倍加速），系统性高估节省。"""
        metrics = load_tool("task_metrics")
        report = metrics.build_report(self.workspace, self.db, 30, True, 60.0, 16)
        projection = report["projection"]
        self.assertEqual(projection["status"], "unavailable")
        self.assertEqual(projection["reason"], "parallel_seconds_required")
        self.assertNotIn("upper_bound_saved_h", projection)

    def test_suite_executions_separates_mentions_loops_and_capture(self):
        """回归：子串口径把"写下/引用这条命令"也算成一次运行。"""
        metrics = load_tool("task_metrics")
        runs = metrics._suite_executions
        suite = "-m unittest discover -s tests -p 'test_*.py'"
        # 真执行
        self.assertEqual(runs("cd x && python3 -B " + suite)["suite"], 1)
        self.assertEqual(runs("timeout 900 /usr/bin/time -f \"%e\" python3 -B " + suite)["suite"], 1)
        # 只提及：写进 heredoc 文档
        self.assertEqual(runs("cat > intent.md <<'EOF'\n" + suite + "\nEOF")["suite"], 0)
        # 只提及：evidence --add 的 note 里引用
        note = "python3 -B scripts/copilot_dispatch.py evidence --add --note \"先跑 " + suite + "\""
        self.assertEqual(runs(note)["suite"], 0)
        # 循环要按迭代次数展开
        loop = "for i in 1 2 3; do python3 -B " + suite + "; done"
        self.assertEqual(runs(loop)["suite"], 3)
        # capture-cmd 由 dispatch 真跑，单独记 capture（收口证据不可并行替代）
        capture = ("python3 -B scripts/copilot_dispatch.py evidence --capture-cmd "
                   "\"python3 -B " + suite + "\"")
        self.assertEqual(runs(capture), {"suite": 0, "capture": 1, "legacy": 0})
        # legacy 是另一套件
        legacy = "python3 -B -m unittest discover -s legacy/tests -p 'test_*.py'"
        self.assertEqual(runs(legacy)["legacy"], 1)

    def test_capture_runs_are_excluded_from_replaceable_runs(self):
        """收口证据必须用规范串行命令采集，投影只对可替代的运行计节省。"""
        metrics = load_tool("task_metrics")
        command = ("python3 -B scripts/copilot_dispatch.py evidence --capture-cmd "
                   "\"python3 -B -m unittest discover -s tests -p 'test_*.py'\"")
        conn = sqlite3.connect(self.db)
        conn.execute("insert into part values ('sess_test',?,?)",
                     (self.created_ms + 5000,
                      json.dumps({"type": "tool", "tool": "Bash",
                                  "state": {"input": {"command": command}}})))
        conn.commit()
        conn.close()
        report = metrics.build_report(self.workspace, self.db, 30, True, 60.0, 16, 12.0)
        projection = report["projection"]
        self.assertEqual(projection["full_suite_runs"], 2)
        self.assertEqual(projection["capture_runs"], 1)
        self.assertEqual(projection["replaceable_runs"], 1)
        self.assertEqual(projection["upper_bound_saved_h"], 0.01)
        self.assertEqual(projection["adopted_saved_h"], 0.0)

    def test_missing_db_degrades_without_crashing(self):
        metrics = load_tool("task_metrics")
        report = metrics.build_report(self.workspace, os.path.join(self.tmp, "nope.sqlite"),
                                      30, False, None, 8)
        self.assertEqual(report["totals"]["requests"], 0)
        self.assertEqual(report["totals"]["tasks"], 1)
        self.assertIsNone(report["tasks"][0]["requests"])

    def test_window_excludes_old_tasks(self):
        metrics = load_tool("task_metrics")
        report = metrics.build_report(self.workspace, self.db, 0, False, None, 8)
        self.assertEqual(report["coverage"]["in_window"], 0)


if __name__ == "__main__":
    unittest.main()
