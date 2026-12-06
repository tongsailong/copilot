#!/usr/bin/env python3
"""run_tests_parallel.py — 按模块分片的 unittest 并行执行器（只读源码，不改测试语义）。

为什么存在：`tests/` 下 1,545 个用例里绝大多数时间不是断言，而是每个用例启动一次
`python3 -B scripts/*.py` 子进程（实测约 0.2 s/次，套件总 CPU 约 120 s）。串行执行时
这些启动开销完全串行；按**模块**分片并行可以压缩墙钟时间，而测试集合、断言与
`v6_support.run_cli` 的调用方式都不变。

边界与诚实口径：

- 这是**可选的迭代加速器**，不替代 `AGENTS.md` 规定的规范命令；收口证据默认仍以规范
  命令为准。是否把规范命令切到本工具由用户决定（需要改 AGENTS.md）。
- 只做"分片 + 汇总"，不跳过、不重排、不改写任何用例；分片以模块为最小单位，避免
  同一模块内夹具互相干扰。
- 分片并行要求模块之间相互独立（本仓库测试均使用临时目录；实测串行/并行结果一致）。
  若某模块依赖其他模块的执行顺序，属于测试缺陷，应修测试而不是让执行器串行掩盖。
- 输出只汇总计数与失败名；失败分片的完整输出原样打印，不做二次解释。

用法：

    python3 -B tools/run_tests_parallel.py                     # 全量，默认 min(CPU,16) 分片
    python3 -B tools/run_tests_parallel.py --jobs 4 --json
    python3 -B tools/run_tests_parallel.py --pattern 'test_cognition*'
    python3 -B tools/run_tests_parallel.py --save-failures /var/tmp/failed.json
    python3 -B tools/run_tests_parallel.py --only /var/tmp/failed.json   # 只复跑失败用例
    python3 -B tools/run_tests_parallel.py --dry-run           # 只打印分片命令
    python3 -B tools/run_tests_parallel.py --tests-dir tests --root .

退出码：0 = 全部通过；1 = 有失败/错误或分片异常；2 = 参数或环境错误。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import glob
import json
import os
import re
import resource
import subprocess
import sys
import time

SCHEMA = "copilot-parallel-tests/v1"
FAILURES_SCHEMA = "copilot-parallel-tests-failures/v1"

_RAN = re.compile(r"^Ran (\d+) tests? in ([\d.]+)s", re.M)
_VERDICT = re.compile(r"^(OK|FAILED)\b(.*)$", re.M)
_SKIPPED = re.compile(r"skipped=(\d+)")
_FAILURES = re.compile(r"failures=(\d+)")
_ERRORS = re.compile(r"errors=(\d+)")
_CASE = re.compile(r"def test_")
_SPAWN = re.compile(r"run_cli\(|subprocess\.(?:run|Popen|call|check_output|check_call)\(")
_FAIL_CASE = re.compile(r"^(?:FAIL|ERROR): (\S+) \((\S+)\)", re.M)


def discover_modules(tests_dir: str, pattern: str = "test_*.py") -> list[str]:
    """返回测试目录下的模块名（排序稳定；不导入、不执行）。"""
    names = []
    for path in glob.glob(os.path.join(tests_dir, pattern)):
        if not os.path.isfile(path):
            continue
        base = os.path.basename(path)
        if not base.endswith(".py"):
            continue
        names.append(base[:-3])
    return sorted(set(names))


def module_weight(path: str) -> float:
    """静态成本估计：子进程启动是本仓库测试的主要开销，按启动点加权。

    只用于**分片均衡**，不参与通过/失败判定。实测串行套件里 CLI 调用占总 CPU 的
    大头，因此按 `run_cli`/`subprocess.*` 加权比按用例数均衡得多。
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return 1.0
    spawns = len(_SPAWN.findall(text))
    cases = len(_CASE.findall(text))
    return 0.3 + 0.3 * spawns + 0.01 * max(cases, 1)


def plan_shards(tests_dir: str, modules: list[str], jobs: int) -> list[list[str]]:
    """按静态成本贪心分配到 jobs 个分片；结果确定（同输入同输出）。"""
    if jobs < 1:
        raise ValueError("jobs 必须 >= 1")
    jobs = min(jobs, len(modules)) if modules else 0
    weights = {module: module_weight(os.path.join(tests_dir, module + ".py"))
               for module in modules}
    shards: list[list[str]] = [[] for _ in range(max(jobs, 1))]
    load = [0.0] * len(shards)
    ordered = sorted(modules, key=lambda m: (-weights[m], m))
    for module in ordered:
        idx = min(range(len(shards)), key=lambda i: (load[i], i))
        shards[idx].append(module)
        load[idx] += weights[module]
    return [sorted(shard) for shard in shards if shard]


def worker_command(module_names: list[str], python: str | None = None) -> list[str]:
    """分片命令：以顶层模块名运行 unittest（依赖 PYTHONPATH 指向测试目录）。"""
    return [python or sys.executable, "-B", "-m", "unittest", *module_names]


def failed_case_ids(text: str) -> list[str]:
    """从分片输出里取失败/错误的用例 id（`module.Class.test_x`），保持出现顺序。

    unittest 的失败头在两代 Python 上格式不同：3.11+ 括号里已是完整 id
    （`module.Class.test_x`），3.10 只到类（`module.Class`）。统一补全成完整 id，
    否则 3.10 上复跑清单会退化成整类重跑（且 id 与用例名对不上）。
    """
    seen: dict[str, None] = {}
    for match in _FAIL_CASE.finditer(text):
        method, parent = match.group(1), match.group(2)
        if method.startswith("test") and not parent.endswith("." + method):
            case_id = parent + "." + method
        else:
            case_id = parent
        seen.setdefault(case_id, None)
    return list(seen)


def collect_failed_ids(results: list[dict]) -> list[str]:
    """只收集本次分片自己模块的失败 id。

    用例里可能运行一个故意失败的子命令，其 `FAIL:` 行会被同一条输出带回来；
    用分片模块集合过滤，避免把别的模块（或根本不存在的测试）写进复跑清单。
    """
    collected: dict[str, None] = {}
    for result in results:
        allowed = set(result["modules"])
        for case_id in failed_case_ids(result["stdout"] + "\n" + result["stderr"]):
            module = case_id.split(".", 1)[0]
            if module in allowed:
                collected.setdefault(case_id, None)
    return list(collected)


def load_case_ids(path: str) -> list[str]:
    """读取复跑清单：`--save-failures` 写出的 JSON，或每行一个 id 的纯文本。"""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"复跑清单不是合法 JSON：{exc}") from exc
        items = data.get("cases") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("复跑清单 JSON 缺少 cases 数组。")
        return [str(item) for item in items if str(item).strip()]
    return [line.strip() for line in stripped.splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def plan_case_shards(case_ids: list[str], jobs: int) -> list[list[str]]:
    """把用例 id 按所属模块整体分配到 jobs 个分片（同模块不拆，避免夹具串扰）。"""
    if jobs < 1:
        raise ValueError("jobs 必须 >= 1")
    by_module: dict[str, list[str]] = {}
    for case_id in case_ids:
        by_module.setdefault(case_id.split(".", 1)[0], []).append(case_id)
    if not by_module:
        return []
    jobs = min(jobs, len(by_module))
    shards: list[list[str]] = [[] for _ in range(jobs)]
    load = [0] * jobs
    for module, ids in sorted(by_module.items(), key=lambda item: (-len(item[1]), item[0])):
        idx = min(range(jobs), key=lambda i: (load[i], i))
        shards[idx].extend(ids)
        load[idx] += len(ids)
    return [shard for shard in shards if shard]


def parse_worker_output(text: str) -> dict:
    """解析一个分片的 unittest 汇总输出；无法识别时返回 ok=None。

    取**最后**一个 `Ran`/`OK|FAILED` 块：用例自身运行的子进程（例如断言"失败命令
    必须退出 1"）会把子进程的 `Ran 1 test … FAILED` 打在同一份输出里，那只是被测
    对象的行为，不是本分片结论；分片自己的汇总永远最后出现。
    """
    ran = _RAN.findall(text)
    verdict = _VERDICT.findall(text)
    failures = errors = skipped = 0
    if verdict:
        tail = verdict[-1][1]
        m = _FAILURES.search(tail)
        failures = int(m.group(1)) if m else 0
        m = _ERRORS.search(tail)
        errors = int(m.group(1)) if m else 0
        m = _SKIPPED.search(tail)
        skipped = int(m.group(1)) if m else 0
    return {
        "ran": int(ran[-1][0]) if ran else 0,
        "seconds": float(ran[-1][1]) if ran else 0.0,
        "ok": (verdict[-1][0] == "OK") if verdict else None,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
    }


def run_shard(shard: list[str], tests_dir: str, root: str, timeout: float,
              python: str | None = None) -> dict:
    env = dict(os.environ)
    extra = os.path.abspath(tests_dir)
    env["PYTHONPATH"] = extra + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    cmd = worker_command(shard, python)
    started = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True,
                              timeout=timeout)
        out, err, code = proc.stdout, proc.stderr, proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        code, timed_out = -1, True
    wall = time.perf_counter() - started
    parsed = parse_worker_output(out + "\n" + err)
    return {
        "modules": shard, "returncode": code, "timed_out": timed_out,
        "wall_s": round(wall, 2), **parsed,
        "stdout": out, "stderr": err,
    }


def aggregate(results: list[dict]) -> dict:
    total = {
        "shards": len(results),
        "tests": sum(r["ran"] for r in results),
        "failures": sum(r["failures"] for r in results),
        "errors": sum(r["errors"] for r in results),
        "skipped": sum(r["skipped"] for r in results),
        "unparsed": sum(1 for r in results if r["ok"] is None),
        "timeouts": sum(1 for r in results if r["timed_out"]),
    }
    bad = [r for r in results
           if r["returncode"] != 0 or r["ok"] is not True or r["timed_out"]]
    total["ok"] = not bad and total["unparsed"] == 0
    return total


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="按模块分片并行运行 unittest（可选迭代加速器，不替代规范命令）")
    ap.add_argument("--root", default=os.getcwd(), help="仓库根目录（子进程 cwd）")
    ap.add_argument("--tests-dir", default="", help="测试目录（默认 <root>/tests）")
    ap.add_argument("--pattern", default="test_*.py", help="模块文件模式（默认 test_*.py）")
    ap.add_argument("--jobs", type=int, default=0,
                    help="并行分片数（默认 min(CPU, 16)；0 表示自动）")
    ap.add_argument("--timeout", type=float, default=1800.0, help="单个分片超时秒数")
    ap.add_argument("--python", default="", help="子进程解释器（默认当前解释器）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 汇总")
    ap.add_argument("--dry-run", action="store_true", help="只打印分片命令，不执行")
    ap.add_argument("--verbose", action="store_true", help="打印每个分片的完整输出")
    ap.add_argument("--save-failures", default="",
                    help="把本次失败的用例 id 写成 JSON（全绿时写空清单，覆盖旧文件）")
    ap.add_argument("--only", default="",
                    help="只复跑清单里的用例（--save-failures 的 JSON 或每行一个 id）")
    args = ap.parse_args(argv)

    root = os.path.abspath(args.root)
    tests_dir = os.path.abspath(args.tests_dir) if args.tests_dir else os.path.join(root, "tests")
    if not os.path.isdir(tests_dir):
        print(f"错误：测试目录不存在：{tests_dir}", file=sys.stderr)
        return 2
    jobs = args.jobs if args.jobs > 0 else min(16, os.cpu_count() or 4)
    if args.only:
        try:
            case_ids = load_case_ids(args.only)
        except (OSError, ValueError) as exc:
            print(f"错误：无法读取复跑清单：{exc}", file=sys.stderr)
            return 2
        if not case_ids:
            print(f"复跑清单为空：{args.only}（没有待复跑用例）")
            return 0
        try:
            shards = plan_case_shards(case_ids, jobs)
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        targets = len(case_ids)
        header = f"复跑失败用例：{targets} 个用例 → {len(shards)} 个分片"
    else:
        modules = discover_modules(tests_dir, args.pattern)
        if not modules:
            print(f"错误：没有匹配 {args.pattern} 的测试模块：{tests_dir}", file=sys.stderr)
            return 2
        try:
            shards = plan_shards(tests_dir, modules, jobs)
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        targets = len(modules)
        header = f"并行测试：{len(modules)} 个模块 → {len(shards)} 个分片"

    if args.dry_run:
        for idx, shard in enumerate(shards, 1):
            print(f"[{idx}] PYTHONPATH={tests_dir} " + " ".join(worker_command(shard, args.python or None)))
        return 0

    print(f"{header}，cwd={root}，tests={tests_dir}", flush=True)
    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.perf_counter()
    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(shards)) as pool:
        futures = {
            pool.submit(run_shard, shard, tests_dir, root, args.timeout, args.python or None): shard
            for shard in shards
        }
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            state = "OK" if result["ok"] else ("TIMEOUT" if result["timed_out"] else "FAILED")
            print(f"  [{len(results)}/{len(shards)}] {state} {result['wall_s']}s "
                  f"{result['ran']} tests  {result['modules'][0]}…", flush=True)

    wall = time.perf_counter() - started
    usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (usage_after.ru_utime - usage_before.ru_utime) + \
          (usage_after.ru_stime - usage_before.ru_stime)
    total = aggregate(results)
    total["wall_s"] = round(wall, 2)
    total["cpu_s"] = round(cpu, 2)
    total["modules"] = targets

    failed_cases = collect_failed_ids(results)
    if args.save_failures:
        payload = {"schema": FAILURES_SCHEMA,
                   "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "tests": total["tests"], "ok": total["ok"],
                   "cases": failed_cases}
        with open(args.save_failures, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print(f"失败清单已写入：{args.save_failures}（{len(failed_cases)} 个用例）")

    for result in results:
        if args.verbose or result["returncode"] != 0 or result["ok"] is not True:
            print(f"\n===== {result['modules'][0]}… (rc={result['returncode']}) =====")
            print(result["stdout"].rstrip())
            if result["stderr"].strip():
                print(result["stderr"].rstrip(), file=sys.stderr)

    print(f"\nRan {total['tests']} tests in {total['wall_s']}s "
          f"(cpu {total['cpu_s']}s, {total['shards']} shards) — "
          + ("OK" if total["ok"] else
             f"FAILED (failures={total['failures']}, errors={total['errors']}, "
             f"unparsed={total['unparsed']}, timeouts={total['timeouts']})"), flush=True)
    if args.json:
        payload = {"schema": SCHEMA, **total,
                   "failed_cases": failed_cases,
                   "shard_detail": [{"modules": r["modules"], "tests": r["ran"],
                                      "wall_s": r["wall_s"], "ok": r["ok"],
                                      "returncode": r["returncode"],
                                      "failures": r["failures"], "errors": r["errors"],
                                      "skipped": r["skipped"], "timed_out": r["timed_out"]}
                                    for r in results]}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if total["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
