#!/usr/bin/env python3
"""Smoke test for the ABI 2 detailed HTML report.

Builds a tiny synthetic ABI 2 season, anchors, run, evaluation and score,
runs report/report.py, and checks that both pages exist, embed valid data,
use ABI 2 fields without leaking secrets or external resources.
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

TASK = Path(__file__).resolve().parents[1]
SECRET = "sk-v2-test-0123456789abcdefghij"
ENV_SECRET = "plain-v2-secret-value-42"
WEB_SECRET = "web-v2-password-xyz"
TASK_VERSION = "v2test1234567890"
PLATFORM = "TestLinux-x86_64"
START = 1792000000.0


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2))


def measurement(throughput, p99s, window=0.9, together=1.0, satisfaction=1.0, engine_mb=20.0, raw=None):
    return {
        "ok": True,
        "throughput": throughput,
        "latency": {op: {"count": 1000, "p99_ns": p99s[op], "sample_sufficient": True}
                    for op in ("query", "book", "exchange", "refund")},
        "quiet": {"window_wanted": 100, "window_got": int(100 * window), "window_rate": window,
                  "together_wanted": 10, "together_got": int(10 * together), "together_rate": together},
        "quality": {"eligible_trades": 1000, "accepted_trades": int(1000 * satisfaction),
                    "satisfaction": satisfaction},
        "maxrss_mb": engine_mb + 5.0,
        "engine_mb": engine_mb,
        "raw": raw or [],
    }


def anchor_result(task_version, inputs_sha256, scale):
    measurements = {}
    for sc in ("daily", "spring", "refund_wave"):
        for t in (1, 4, 16):
            key = f"{sc}/t{t}"
            p99s = {"query": 100000 * scale, "book": 50000 * scale,
                    "exchange": 50000 * scale, "refund": 20000 * scale}
            m = measurement(1000.0 * scale * t, p99s, window=0.95, together=1.0,
                            engine_mb=20.0 * scale)
            m["raw"] = [{"ok": True, "throughput": m["throughput"],
                         "process": {"exit": 0, "timed_out": False, "wall_s": 1.0,
                                     "maxrss_mb": m["maxrss_mb"]}} for _ in range(2)]
            measurements[key] = m
    return {
        "schema_version": 2, "abi_version": 2, "task_version": task_version,
        "inputs_sha256": inputs_sha256, "platform": PLATFORM, "cpus": [0, 1, 2, 3],
        "compile_flags": ["-O2", "-DNDEBUG", "-std=c++20", "-pthread"],
        "compiler": "g++ test", "measurements": measurements,
    }


def evaluation_result(task_version, inputs_sha256):
    measurements = {}
    for idx, (sc, t) in enumerate((sc, t) for sc in ("daily", "spring", "refund_wave") for t in (1, 4, 16)):
        key = f"{sc}/t{t}"
        p99s = {"query": 40000 + idx * 1000, "book": 20000 + idx * 500,
                "exchange": 20000 + idx * 500, "refund": 8000 + idx * 200}
        raw = []
        for rep in range(3):
            throughput = 5000.0 * t + rep * 50
            raw.append({
                "schema_version": 2, "ok": True, "errors": [],
                "exact_calls": 100 if t == 1 else 10,
                "unresolved_calls": 0 if t == 1 else 90,
                "complete_linearizability_proof": t == 1,
                "large_inventory_audit_complete": True, "inventory_audits": [],
                "throughput": throughput,
                "latency": {op: {"count": 1000, "p99_ns": p99s[op], "sample_sufficient": True}
                            for op in p99s},
                "quiet": {"window_rate": 0.9, "together_rate": 1.0},
                "quality": {"eligible_trades": 1000, "accepted_trades": 1000, "satisfaction": 1.0},
                "process": {"exit": 0, "timed_out": False, "wall_s": 1.1,
                            "maxrss_mb": 35.0, "stderr": ""},
            })
        m = measurement(5000.0 * t, p99s, window=0.9, together=1.0, engine_mb=25.0, raw=raw)
        m["maxrss_mb"] = 35.0
        measurements[key] = m
    categories = {name: {"passed": 1, "total": 1,
                         "process": {"exit": 0, "timed_out": False, "wall_s": 0.05, "maxrss_mb": 10.0}}
                  for name in ("realtime_query", "partial_and_exchange", "reuse_and_rollback",
                               "multileg_rollback", "cross_day_and_fragments", "concurrency")}
    return {
        "schema_version": 2, "abi_version": 2, "task_version": task_version,
        "inputs_sha256": inputs_sha256, "platform": PLATFORM, "cpus": [0, 1, 2, 3],
        "compile_flags": ["-O2", "-DNDEBUG", "-std=c++20", "-pthread"],
        "compiler": "g++ test", "measurements": measurements,
        "functional": {"categories": categories, "crashes": 0},
        "correctness_passed": True, "sample_sufficient": True,
    }


def evaluation_score(result):
    per = {}
    for key, m in result["measurements"].items():
        per[key] = {"status": "ok", "score": 55.0, "throughput_score": 50.0, "latency_score": 66.666,
                    "latency_by_op": {"query": 60.0, "book": 70.0, "exchange": 70.0, "refund": 66.666}}
    return {
        "schema_version": 2, "abi_version": 2, "status": "scored", "total": 65.0,
        "performance": 55.0, "functional": 100.0, "preference": 95.0, "memory": 50.0,
        "measurements": per,
        "quality_gates": {"daily": True, "spring": True, "refund_wave": True},
        "missing_components": [],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    work = Path(a.work)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    season = work / "season"
    season.mkdir()
    meta = {
        "abi_version": 2, "schema_version": 2, "task_version": TASK_VERSION,
        "seed": 20261021, "visibility": "hidden", "count": 1000, "platform": PLATFORM,
        "files": {},
    }
    meta_path = season / "season.json"
    meta_path.write_text(json.dumps(meta, indent=2))
    inputs_sha256 = hashlib.sha256(meta_path.read_bytes()).hexdigest()
    (season / "world.world").write_text(
        "RAILWORLD 2\nSTATIONS 4\nA\nB\nC\nD\nLINES 1\nL 4 0 1 2 3\nTRAINS 1\n"
        "T0 1 0 3 0 360 360 1 400 402 2 430 430\nEND\n")
    for sc, prefill in (("daily", 0), ("spring", 1), ("refund_wave", 0)):
        lines = ["RAILV2 2", f"PREFILL {prefill}"]
        if prefill:
            lines.append("Q 0 1 360 1 0 0")
        lines += ["MAIN 1000", "Q 0 1 360 1 0 0", "QUIET 1", "Q 0 0 1 360 1 0 0", "END"]
        (season / f"{sc}.load").write_text("\n".join(lines) + "\n")

    anchors = work / "anchors"
    baseline = anchor_result(TASK_VERSION, inputs_sha256, 0.1)
    strong = anchor_result(TASK_VERSION, inputs_sha256, 10.0)
    write_json(anchors / "baseline" / "result.json", baseline)
    write_json(anchors / "strong" / "result.json", strong)

    run = work / "runs" / "run-1"
    (run / "logs").mkdir(parents=True)
    for snap, content in (("030", "int x;\n" * 4),
                          ("042_final", "#include <mutex>\nstd::mutex lock;\n// " + ENV_SECRET + "\nint x;\n" * 4)):
        (run / "snapshots" / snap / "src").mkdir(parents=True)
        (run / "snapshots" / snap / "src" / "solution.cpp").write_text(content)
    write_json(run / "run.json", {
        "tool": "opencode", "tool_version": "2.6.4", "api": "v2", "abi_version": 2,
        "platform": PLATFORM, "cpus": [0, 1, 2, 3], "mode": "trial", "minutes": 75.0,
        "recommended": 60.0, "start": "2026-12-20 10:00:00", "start_epoch": START,
        "elapsed_min": 42.5, "end_reason": "submitted", "submitted": True, "resumes": 0,
        "task_version": TASK_VERSION, "public_seed": 7, "snapshots": ["030", "042_final"],
        "model": "fake/model-v2", "variant": "max",
        "usage": {"cost": 0.0, "input": 1000, "output": 500, "reasoning": 100,
                  "cache_read": 2000, "cache_write": 0, "messages": 2, "tool_calls": 1},
        "events": [{"t_min": 30.0, "kind": "snapshot", "name": "030"},
                   {"t_min": 30.0, "kind": "notice", "left_min": 45},
                   {"t_min": 42.5, "kind": "submitted"}],
        "machine": {"os": PLATFORM, "logical_cpus": 4, "cpu": "Test CPU",
                    "distro": "TestOS", "compiler": "g++ test"},
    })
    t0_ms = int(START * 1000)
    check_output = (
        "python bin/workspace.py check\n"
        + json.dumps({"categories": {name: {"passed": 1, "total": 1}
                                     for name in ("realtime_query", "partial_and_exchange",
                                                  "reuse_and_rollback", "multileg_rollback",
                                                  "cross_day_and_fragments", "concurrency")},
                      "crashes": 0})
        + "\nreal\t1m25s\n")
    write_json(run / "logs" / "transcript.json", {
        "format": "llmbench-transcript/1", "source": "opencode",
        "usage": {"input": 1000, "output": 500, "reasoning": 100, "cache_read": 2000,
                  "cache_write": 0, "cost": 0.0, "steps": 2, "tool_calls": 1},
        "events": [
            {"kind": "user", "t": t0_ms, "text": "（提示词）"},
            {"kind": "assistant", "t": t0_ms + 1000, "end": t0_ms + 61000,
             "tokens": {"input": 1000, "output": 300, "reasoning": 100, "cache_read": 2000, "cache_write": 0},
             "cost": 0.0, "text": f"我看到了密钥 {SECRET}，开始实现。", "reasoning": "先读规格。"},
            {"kind": "tool", "t": t0_ms + 62000, "end": t0_ms + 63000,
             "name": "shell", "category": "shell", "input": {"command": "make check"},
             "output": check_output, "error": None, "exit": 0},
        ],
    })
    (run / "web.txt").write_text(f"user: opencode\npassword: {WEB_SECRET}\n")

    result = evaluation_result(TASK_VERSION, inputs_sha256)
    score = evaluation_score(result)
    ev = work / "evaluation"
    write_json(ev / "result.json", result)
    write_json(work / "score.json", score)

    env = work / "keys.env"
    env.write_text(f"FAKE_API_KEY={ENV_SECRET}\n")

    report = work / "report"
    p = subprocess.run([
        sys.executable, str(TASK / "report/report.py"),
        "--season", str(season), "--runs", str(work / "runs"), "--out", str(report),
        "--baseline", str(anchors / "baseline" / "result.json"),
        "--strong", str(anchors / "strong" / "result.json"),
        "--evaluation", f"run-1={ev}",
        "--score", f"run-1={work / 'score.json'}",
        "--env-file", str(env),
    ], capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"report.py failed ({p.returncode}):\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}")
    print(p.stderr.strip())

    pages = [report / "index.html", report / "runs" / "run-1.html"]
    for page in pages:
        if not page.is_file():
            sys.exit(f"missing page: {page}")
        text = page.read_text()
        for bad in (SECRET, ENV_SECRET, WEB_SECRET):
            if bad in text:
                sys.exit(f"{page.name}: secret {bad!r} not redacted")
        if re.search(r"<(script|link|img|iframe)[^>]+(src|href)=", text):
            sys.exit(f"{page.name}: loads an external resource")
        if not re.search(r'<script type="application/json" id="data">(.*?)</script>', text, re.S):
            sys.exit(f"{page.name}: no embedded data")
    index = json.loads(re.search(r'id="data">(.*?)</script>', pages[0].read_text(), re.S).group(1))
    if index.get("abi_version") != 2 or index.get("ref_total") != 100:
        sys.exit(f"index is not ABI 2: {index.get('abi_version')} {index.get('ref_total')}")
    if len(index["groups"]) != 1 or index["others"]:
        sys.exit(f"expected one ranked group and no others: {len(index['groups'])} {index['others']}")
    group = index["groups"][0]
    if group["label"] != "fake/model-v2 (max) · OpenCode" or abs(group["mean"] - 65.0) > 1e-6:
        sys.exit(f"unexpected group: {group}")
    if index["season"]["intents"] != {"daily": 1000, "spring": 1000, "refund_wave": 1000}:
        sys.exit(f"wrong MAIN counts: {index['season']['intents']}")
    if not index["season"]["anchors"] or "baseline_engine_mb" not in index["season"]["anchors"][0]:
        sys.exit("missing ABI 2 anchor fields")
    run_page = json.loads(re.search(r'id="data">(.*?)</script>', pages[1].read_text(), re.S).group(1))
    if run_page.get("abi_version") != 2:
        sys.exit("run page is not ABI 2")
    if len(run_page["measurements"]) != 9:
        sys.exit("expected 9 measurements")
    first = run_page["measurements"][0]
    if not first["judge"]["complete"] or first["judge"]["ok_runs"] != 3:
        sys.exit(f"unexpected judge audit: {first['judge']}")
    if first["exchange_p99_us"] is None or first["refund_p99_us"] is None:
        sys.exit("missing ABI 2 latency fields")
    if len(run_page["quality"]["rows"]) != 3 or run_page["quality"]["threads"] != 1:
        sys.exit("bad ABI 2 quality data")
    checks = run_page["activity"]["checks"]
    if len(checks) != 1 or not checks[0]["passed"] or checks[0]["crashes"] != 0:
        sys.exit(f"ABI 2 make check not parsed: {checks}")
    if len(run_page["code"]["snapshots"]) != 2 or len(run_page["code"]["diffs"]) != 1:
        sys.exit("code evolution incomplete")
    if run_page["run"]["category"] != "ranked" or abs(run_page["run"]["final"]["total"] - 65.0) > 1e-6:
        sys.exit(f"run not ranked correctly: {run_page['run']['category']} {run_page['run']['final']}")
    if shutil.which("node"):
        p = subprocess.run(["node", "-e", "new Function(require('fs').readFileSync(process.argv[1], 'utf8'))",
                            str(TASK / "report/report.js")], capture_output=True, text=True)
        if p.returncode:
            sys.exit("report.js syntax check failed: " + p.stderr)
    print(f"ABI 2 report smoke test passed: {report / 'index.html'}")


if __name__ == "__main__":
    main()
