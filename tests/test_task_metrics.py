#!/usr/bin/env python3
"""`tools/task_metrics.py` 的口径回归：任务级归因必须可复现、可解释。

覆盖的不变量：

1. 台账字段（类型、风险、条件、返工、质量）来自 state 的直接计数，不是估算。
2. 宿主聚合只统计“任务窗口内且绑定到该任务会话”的行；窗口外与其他会话的行不串算。
3. 真实模型与 Provider、ZCode 版本从宿主记录读取，不是自报。
4. Bash 实际耗时单独成列，工具类型单独分布；等待时间明确是 proxy。
5. 缺失宿主库或损坏 state 时降级为 None/跳过，不伪造、不崩溃。
6. 命令识别区分“真的执行套件”与“只是提到命令”。

所有用例只写临时目录与临时 sqlite 文件。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))

import task_metrics as TM  # noqa: E402

SUITE = "python3 -B -m unittest discover -s tests -p 'test_*.py'"


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_ms(ms: int) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def make_state(*, task_id: str, created: int, closed: int | None,
               kind: str = "standard", risk: str = "medium",
               actions: list | None = None, plans: int = 1,
               rerun: int = 0, test_required: bool = True,
               verdict: str = "pass") -> dict:
    return {
        "task_id": task_id,
        "task_kind": kind,
        "risk": risk,
        "created": iso_ms(created),
        "actions": actions or [],
        "plans": [{"summary": "计划"}] * plans,
        "reports": [{"summary": "报告"}],
        "contract": {
            "test_policy": {"required": test_required},
            "criteria": [
                {"criterion_id": "C1", "status": "met"},
                {"criterion_id": "C2", "status": "pending"},
            ],
        },
        "closure": {"closed": closed is not None, "verdict": verdict,
                    "closed_at": iso_ms(closed) if closed else None},
        "history": [],
        "evidence": [],
        "cognition_calls": [],
        "blocks": [],
        "actions_rerun_marker": rerun,
    }


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, ".copilot-tasks"), exist_ok=True)
        self.db_path = os.path.join(self.dir, "host.sqlite")

    def add_task(self, state: dict, sessions: list[str]) -> None:
        task_dir = os.path.join(self.dir, ".copilot-tasks",
                                state["task_id"].replace("/", "_"))
        os.makedirs(task_dir, exist_ok=True)
        with open(os.path.join(task_dir, "state.json"), "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False)
        if sessions:
            with open(os.path.join(task_dir, "session.json"), "w",
                      encoding="utf-8") as fh:
                json.dump({"sessions": [{"session_id": sid} for sid in sessions]}, fh)

    def make_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            create table session (id text primary key, version text);
            create table model_usage (
                session_id text, started_at integer, duration_ms integer,
                input_tokens integer, cache_read_input_tokens integer,
                output_tokens integer, tool_call_count integer,
                query_source text, model_id text, provider_id text);
            create table tool_usage (
                session_id text, started_at integer, duration_ms integer,
                status text, tool_name text, output_bytes integer);
            create table turn_usage (
                session_id text, started_at integer, duration_ms integer,
                model_request_count integer, tool_call_count integer);
            """)
        return conn

    def insert_session(self, conn, sid: str, version: str = "0.18.3") -> None:
        conn.execute("insert into session values (?, ?)", (sid, version))

    def insert_model(self, conn, sid: str, at: int, *, ms: int = 1000,
                     inp: int = 1000, cache: int = 900, out: int = 100,
                     tools: int = 2, source: str = "prompt",
                     model: str = "m-1", provider: str = "p-1") -> None:
        conn.execute(
            "insert into model_usage values (?,?,?,?,?,?,?,?,?,?)",
            (sid, at, ms, inp, cache, out, tools, source, model, provider))

    def insert_tool(self, conn, sid: str, at: int, *, name: str = "Bash",
                    ms: int = 1000, status: str = "completed") -> None:
        conn.execute("insert into tool_usage values (?,?,?,?,?,?)",
                     (sid, at, ms, status, name, 10))

    def report(self, **kwargs):
        params = dict(workspace=self.dir, host_db=self.db_path, days=30,
                      scan=False, suite_seconds=None, jobs=1,
                      parallel_seconds=None)
        params.update(kwargs)
        return TM.build_report(**params)

    def row(self, report: dict, task_id: str) -> dict:
        return [item for item in report["tasks"]
                if item["task_id"] == task_id][0]


class LedgerTests(Fixture):
    def test_ledger_fields_are_direct_counts(self):
        created = now_ms() - 3_600_000
        closed = now_ms() - 600_000
        actions = [
            {"id": "A1", "status": "done", "rerun_history": [{"at": "x"}] * 2},
            {"id": "AUTO-REPLAN", "status": "done"},
            {"id": "A2", "status": "failed"},
        ]
        self.add_task(make_state(task_id="t1", created=created, closed=closed,
                                 actions=actions, plans=2),
                      sessions=[])
        report = self.report()
        row = self.row(report, "t1")
        self.assertEqual(row["replans"], 1)
        self.assertEqual(row["reruns"], 2)
        self.assertEqual(row["failed_items"], 1)
        self.assertEqual(row["plans"], 2)
        self.assertEqual(row["quality"]["criteria_met"], 1)
        self.assertEqual(row["quality"]["criteria_total"], 2)
        self.assertTrue(row["quality"]["test_policy_required"])
        self.assertEqual(row["quality"]["verdict"], "pass")

    def test_broken_state_is_skipped_and_counted(self):
        self.add_task(make_state(task_id="ok", created=now_ms() - 60_000,
                                 closed=None), sessions=[])
        broken_dir = os.path.join(self.dir, ".copilot-tasks", "broken")
        os.makedirs(broken_dir)
        with open(os.path.join(broken_dir, "state.json"), "w") as fh:
            fh.write("{not json")
        report = self.report()
        self.assertEqual(report["coverage"]["broken"], 1)
        self.assertTrue(any(item["task_id"] == "ok" for item in report["tasks"]))


class HostAttributionTests(Fixture):
    def test_window_and_session_binding(self):
        created = now_ms() - 3_600_000
        closed = now_ms() - 600_000
        self.add_task(make_state(task_id="t1", created=created, closed=closed),
                      sessions=["s1"])
        conn = self.make_db()
        self.insert_session(conn, "s1", "0.18.3")
        self.insert_session(conn, "s2", "0.18.3")
        inside = created + 600_000
        outside = created - 600_000
        # 窗口内、绑定会话：计入
        self.insert_model(conn, "s1", inside, ms=2000, inp=1000, cache=800, out=100)
        self.insert_tool(conn, "s1", inside, name="Bash", ms=3000)
        self.insert_tool(conn, "s1", inside, name="Edit", ms=500)
        self.insert_tool(conn, "s1", inside, name="Bash", ms=1000,
                         status="failed")
        conn.execute("insert into turn_usage values (?,?,?,?,?)",
                     ("s1", inside, 5000, 3, 4))
        # 窗口外：不计入
        self.insert_model(conn, "s1", outside, ms=9000, inp=9000, out=900)
        self.insert_tool(conn, "s1", outside, name="Bash", ms=9000)
        # 其他会话：不计入
        self.insert_model(conn, "s2", inside, ms=9000, inp=9000, out=900)
        self.insert_tool(conn, "s2", inside, name="Bash", ms=9000)
        conn.commit()
        conn.close()
        row = self.row(self.report(), "t1")
        self.assertEqual(row["requests"], 1)
        self.assertEqual(row["input_m"], 0.0)  # 1000 tokens = 0.001M，一位小数
        self.assertEqual(row["tools"], 3)
        self.assertEqual(row["tool_failed"], 1)
        self.assertEqual(row["bash"], 2)
        self.assertAlmostEqual(row["bash_h"], round(4.0 / 3600, 2))
        self.assertEqual(row["models"][0]["model"], "m-1")
        self.assertEqual(row["providers"], ["p-1"])
        self.assertEqual(row["tool_types"][0]["tool"], "Bash")
        self.assertEqual(row["tool_types"][0]["n"], 2)
        self.assertEqual(row["turns"], 1)
        self.assertEqual(row["zcode_versions"], ["0.18.3"])

    def test_missing_host_db_degrades_to_none(self):
        self.add_task(make_state(task_id="t1", created=now_ms() - 60_000,
                                 closed=None), sessions=[])
        report = self.report(host_db=os.path.join(self.dir, "missing.sqlite"))
        row = self.row(report, "t1")
        self.assertIsNone(row["requests"])
        self.assertIsNone(row["tools"])
        self.assertEqual(row["zcode_versions"], [])
        self.assertEqual(report["environment"]["zcode_versions"], [])

    def test_old_schema_without_model_columns_still_counts(self):
        """旧宿主库缺 model_id/provider_id 时只跳过模型分组，不把整行归因清零。"""
        created = now_ms() - 600_000
        self.add_task(make_state(task_id="t1", created=created, closed=None),
                      sessions=["s1"])
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            create table model_usage (
                session_id text, started_at integer, duration_ms integer,
                input_tokens integer, cache_read_input_tokens integer,
                output_tokens integer, tool_call_count integer, query_source text);
            """)
        conn.execute("insert into model_usage values (?,?,?,?,?,?,?,?)",
                     ("s1", created + 1000, 2000, 1000, 800, 100, 1, ""))
        conn.commit()
        conn.close()
        row = self.row(self.report(), "t1")
        self.assertEqual(row["requests"], 1)
        self.assertEqual(row["models"], [])
        self.assertEqual(row["zcode_versions"], [])

    def test_environment_version_comes_from_session_table(self):
        created = now_ms() - 600_000
        self.add_task(make_state(task_id="t1", created=created, closed=None),
                      sessions=["s1"])
        conn = self.make_db()
        self.insert_session(conn, "s1", "0.18.3")
        conn.commit()
        conn.close()
        report = self.report()
        self.assertEqual(report["environment"]["zcode_versions"],
                         [{"version": "0.18.3", "sessions": 1}])
        self.assertTrue(report["environment"]["python"])


class CommandRecognitionTests(unittest.TestCase):
    def test_executed_vs_mentioned(self):
        self.assertEqual(TM._suite_executions(SUITE)["suite"], 1)
        self.assertEqual(TM._suite_executions("echo " + SUITE)["suite"], 0)
        self.assertEqual(
            TM._suite_executions("python3 -c \"print('" + SUITE + "')\"")["suite"], 0)

    def test_loop_and_capture_are_counted_separately(self):
        loop = "for i in 1 2 3; do " + SUITE + "; done"
        self.assertEqual(TM._suite_executions(loop)["suite"], 3)
        capture = ("python3 -B scripts/copilot_dispatch.py evidence --state s "
                   "--capture-cmd \"" + SUITE + "\"")
        self.assertEqual(TM._suite_executions(capture)["capture"], 1)

    def test_legacy_suite_is_not_merged(self):
        legacy = "python3 -B -m unittest discover -s legacy/tests -p 'test_*.py'"
        self.assertEqual(TM._suite_executions(legacy)["legacy"], 1)
        self.assertEqual(TM._suite_executions(legacy)["suite"], 0)


if __name__ == "__main__":
    unittest.main()
