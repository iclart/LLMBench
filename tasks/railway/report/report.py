#!/usr/bin/env python3
"""Builds the HTML report of one season.

  report.py --season DIR --runs PATH [PATH...] --out DIR
            [--names FILE] [--env-file FILE]... [--full-transcript]
            [ABI 2: --baseline RESULT.json --strong RESULT.json
             --evaluation RUN=EVAL_DIR_OR_RESULT_JSON ...
             [--score RUN=SCORE.json ...]]

--runs takes run directories (with run.json) or directories holding them,
up to two levels deep. The report is a directory: index.html (the season's
leaderboard) and runs/<run>.html (one page per run). Every page is
self-contained: no network access, no external scripts or styles.

ABI 1 seasons carry anchors.json in the season directory. ABI 2 seasons use
separate anchor and evaluation outputs: pass --baseline and --strong (the
anchor result.json files) and map each run directory name to its evaluation
output directory (or result.json; score.json is read from the same directory
unless --score gives its path).

Only standard runs are ranked: the standard time limit, scored against this
season, with the task version and prompt the season was prepared with.
Other runs get pages and appear in their own sections.

--names maps model IDs to display names ({"anthropic/claude-x": "Claude X"}).
--env-file: every value of 6 or more characters in these KEY=VALUE files is
replaced by *** wherever it appears in a page, as are the runs' web UI
passwords and strings shaped like common API keys. Transcripts keep the first and last lines of each tool
output unless --full-transcript.
"""
import argparse
import difflib
import hashlib
import html
import json
import math
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
sys.path.insert(0, str(TASK))
sys.path.insert(0, str(TASK / "agent"))
sys.path.insert(0, str(TASK / "eval"))
import scoring  # noqa: E402
import taskinfo  # noqa: E402
import transcript as transcript_format  # noqa: E402

SCENARIOS = ["daily", "spring", "refund_wave"]
THREADS = [1, 4, 16]
OPS_V2 = ("query", "book", "exchange", "refund")
KEYS = [f"{sc}/t{t}" for sc in SCENARIOS for t in THREADS]
# Total of a submission matching the strong reference exactly (transport at par).
REF_TOTAL = (scoring.PERF_WEIGHT * 100 + scoring.FUNCTIONAL_WEIGHT * 100
             + scoring.TRANSPORT_WEIGHT * scoring.TRANSPORT_PAR[1] + scoring.PREF_WEIGHT * 100
             + scoring.MEMORY_WEIGHT * 100)
REF_TOTAL_V2 = 100.0
STANDARD_MINUTES = taskinfo.MINUTES
CURVE_STEP_MIN = 5
SOURCE_SUFFIXES = {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".inc"}
OUTPUT_HEAD = OUTPUT_TAIL = 20
MAX_LINE = 400
MAX_DIFF_LINES = 4000
MAX_SOURCE_LINES = 30000

KEY_PATTERNS = [
    r"sk-[A-Za-z0-9_\-]{16,}",
    r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}",
    r"AKIA[0-9A-Z]{16}",
    r"gh[pousr]_[A-Za-z0-9]{30,}",
    r"xox[baprs]-[A-Za-z0-9\-]{10,}",
    r"AIza[0-9A-Za-z_\-]{30,}",
]

# Concurrency fingerprint (heuristic): what the code synchronizes with.
SYNC_PATTERNS = {
    "mutex": r"\bstd::(?:recursive_|timed_)?mutex\b",
    "shared_mutex": r"\bstd::shared_(?:timed_)?mutex\b",
    "atomic": r"\bstd::atomic\b|\batomic<",
    "atomic_flag": r"\batomic_flag\b",
    "cas": r"\bcompare_exchange_(?:weak|strong)\b",
    "lock_guard": r"\b(?:lock_guard|unique_lock|scoped_lock)\b",
    "shared_lock": r"\bshared_lock\b",
    "thread_local": r"\bthread_local\b",
    "condition_variable": r"\bcondition_variable\b",
    "memory_order": r"\bmemory_order_\w+",
}
LOCK_ARRAY = re.compile(r"(?:std::)?(?:shared_)?mutex\s+\w+\s*\[|(?:vector|array|deque|unique_ptr)\s*<\s*(?:std::)?(?:shared_)?mutex")
TYPE_HEAD = re.compile(r"\b(?:struct|class)\s+(?:alignas\s*\([^)]*\)\s*)?(\w+)[^{;()]*\{")


def lock_holding_types(code):
    """Names of structs/classes with a mutex member (brace-matched, roughly)."""
    names = []
    for m in TYPE_HEAD.finditer(code):
        depth, i = 1, m.end()
        while i < len(code) and depth:
            depth += {"{": 1, "}": -1}.get(code[i], 0)
            i += 1
        body = code[m.end():i]
        if re.search(r"\bstd::(?:shared_)?(?:timed_)?mutex\s+\w+\s*;", body):
            names.append(m.group(1))
    return names


def sharded_locks(code):
    """A mutex per element: arrays of mutexes, or containers of lock-holding structs."""
    if LOCK_ARRAY.search(code):
        return True
    for name in lock_holding_types(code):
        if re.search(rf"(?:vector|array|deque|unique_ptr|span)\s*<\s*{name}\b|\b{name}\s+\w+\s*\[", code):
            return True
    return False


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


# ------------------------------------------------------------------ season

def world_stats(path):
    stats = {}
    try:
        with open(path) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[0] in ("STATIONS", "LINES", "TRAINS"):
                    stats[parts[0].lower()] = int(parts[1])
    except OSError:
        pass
    return stats


def load_intents(path):
    try:
        with open(path) as f:
            for _, line in zip(range(5), f):
                if line.startswith("INTENTS "):
                    return int(line.split()[1])
    except OSError:
        pass
    return None


def load_v2_main_count(path):
    """ABI 2 loads freeze PREFILL/MAIN/QUIET sections; show the MAIN call count."""
    try:
        with open(path) as f:
            if not f.readline().startswith("RAILV2"):
                return None
            for _ in range(2):
                header = f.readline().split()
                if len(header) != 2:
                    return None
                name, count = header[0], int(header[1])
                if name == "MAIN":
                    return count
                for _ in range(count):
                    if not f.readline():
                        return None
    except (OSError, ValueError):
        pass
    return None


def v2_anchor_entry(m):
    """Flatten an ABI 2 measurement for the shared report/JavaScript shape."""
    out = dict(m)
    lat = m.get("latency") or {}
    for op in OPS_V2:
        out[f"{op}_p99_ns"] = (lat.get(op) or {}).get("p99_ns")
    walls = [((r.get("process") or {}).get("wall_s")) for r in (m.get("raw") or [])]
    walls = [w for w in walls if isinstance(w, (int, float))]
    out["wall_s"] = statistics.median(walls) if walls else None
    return out


def load_v2_anchor(path, label):
    data = load_json(path)
    if not data or data.get("abi_version") != 2:
        sys.exit(f"{path} is not an ABI 2 {label} anchor result")
    return data


def load_season(d, baseline=None, strong=None):
    d = Path(d).resolve()
    meta = load_json(d / "season.json")
    if not meta:
        sys.exit(f"{d} is not a prepared season (season.json is needed)")
    abi = meta.get("abi_version", 1)
    if abi == 2:
        if not baseline or not strong:
            sys.exit("ABI 2 report requires --baseline and --strong anchor result.json files")
        base_raw = load_v2_anchor(baseline, "baseline")
        strong_raw = load_v2_anchor(strong, "strong")
        season_bytes = (d / "season.json").read_bytes()
        inputs_sha256 = hashlib.sha256(season_bytes).hexdigest()
        for label, data in (("baseline", base_raw), ("strong", strong_raw)):
            if data.get("task_version") != meta.get("task_version"):
                sys.exit(f"{label} anchor task_version does not match the season")
            if data.get("inputs_sha256") != inputs_sha256:
                sys.exit(f"{label} anchor inputs_sha256 does not match season.json")
        anchors = {label: {k: v2_anchor_entry(m) for k, m in data.get("measurements", {}).items()}
                   for label, data in (("baseline", base_raw), ("strong", strong_raw))}
        meta = dict(meta)
        meta["name"] = meta.get("name") or d.name
        meta["created"] = None
        meta["cpus"] = strong_raw.get("cpus")
        meta["machine"] = {
            "os": strong_raw.get("platform"),
            "logical_cpus": len(strong_raw.get("cpus") or []),
            "compiler": strong_raw.get("compiler"),
            "platform": strong_raw.get("platform"),
        }
        return {
            "dir": d, "meta": meta, "anchors": anchors,
            "anchor_results": {"baseline": base_raw, "strong": strong_raw},
            "abi_version": 2, "inputs_sha256": inputs_sha256,
            "fingerprint": inputs_sha256[:16],
            "name": meta.get("name") or d.name,
            "world": world_stats(d / "world.world"),
            "intents": {sc: load_v2_main_count(d / f"{sc}.load") for sc in SCENARIOS},
        }
    anchors = load_json(d / "anchors.json")
    if not anchors:
        sys.exit(f"{d} is not a prepared season (season.json and anchors.json are needed)")
    fingerprint = meta.get("fingerprint") or hashlib.sha256((d / "anchors.json").read_bytes()).hexdigest()[:16]
    return {
        "dir": d, "meta": meta, "anchors": anchors, "fingerprint": fingerprint,
        "abi_version": 1, "inputs_sha256": None,
        "name": meta.get("name") or d.name,
        "world": world_stats(d / "world.world"),
        "intents": {sc: load_intents(d / f"{sc}.load") for sc in SCENARIOS},
    }


def load_v2_evaluation(path, score_path=None):
    """Read an ABI 2 evaluate output directory (result.json + score.json)."""
    p = Path(path)
    if p.is_dir():
        result = load_json(p / "result.json")
        default_score = p / "score.json"
    else:
        result = load_json(p)
        default_score = p.with_name("score.json")
    score = load_json(score_path) if score_path else load_json(default_score)
    if not result or result.get("abi_version") != 2:
        sys.exit(f"{path} is not an ABI 2 evaluation result")
    result = dict(result)
    result["scores"] = score
    result["season"] = {"fingerprint": str(result.get("inputs_sha256") or "")[:16],
                        "name": None}
    result["mode"] = "full"
    if p.is_dir():
        for filename, key in (("compile.txt", "compile_log"), ("compile-checks.txt", "compile_checks_log")):
            source = p / filename
            if source.is_file():
                text = source.read_text(errors="replace")
                if text.strip():
                    result[key] = text[-6000:]
    return result


# ------------------------------------------------------------------ runs

def discover(paths):
    found, seen = [], set()
    for p in map(Path, paths):
        cands = [p] if (p / "run.json").exists() else sorted({*p.glob("*/run.json"), *p.glob("*/*/run.json")})
        for c in cands:
            d = (c if c.is_dir() else c.parent).resolve()
            if d not in seen:
                seen.add(d)
                found.append(d)
    return found


def snapshot_minutes(name, run):
    m = re.match(r"(\d+(?:\.\d+)?)(_final)?$", name)
    if not m:
        return None
    if m.group(2) and run.get("elapsed_min") is not None:
        return float(run["elapsed_min"])
    return float(m.group(1))


def classify_failure(text):
    if not text:
        return None
    if text.startswith("crash"):
        return "crash"
    if text.startswith("memory"):
        return "memory"
    return "wrong"


def measurement_status(res, key):
    if res.get("abi_version") == 2:
        m = res.get("measurements", {}).get(key)
        if not m:
            return "missing"
        score = ((res.get("scores") or {}).get("measurements", {}) or {}).get(key) or {}
        status = score.get("status")
        if status == "quality_gate":
            return "gate"
        if status == "insufficient_samples":
            return "missing"
        if not m.get("ok"):
            raw = m.get("raw") or []
            if any((r.get("process") or {}).get("timed_out") for r in raw):
                return "timeout"
            return "wrong"
        if status and status != "ok":
            return "wrong"
        return "ok"
    if res.get("fatal"):
        return "fatal"
    sc = key.split("/")[0]
    fail = classify_failure((res.get("scenarios", {}).get(sc) or {}).get("failure"))
    if fail:
        return fail
    m = res.get("measurements", {}).get(key)
    if not m:
        return "missing"
    gate = ((res.get("scores") or {}).get("gates") or {}).get(sc)
    if m.get("status") == "ok" and gate and not gate["passed"]:
        return "gate"
    return m.get("status", "missing")


def group_key(run):
    return (run.get("model") or "?", run.get("variant") or "", run.get("tool") or "?", bool(run.get("manual")))


def group_label(key, names):
    model, variant, tool, manual = key
    label = names.get(model, model) + (f" ({variant})" if variant else "")
    return f"{label} · {taskinfo.tool_name(tool)}"


def load_run(d, season, names, v2_eval=None):
    run = load_json(d / "run.json", {})
    snaps = sorted(p.name for p in (d / "snapshots").iterdir() if p.is_dir()) if (d / "snapshots").is_dir() else []
    if season["abi_version"] == 2:
        results = {}
        final_name = snaps[-1] if snaps else None
        if v2_eval is not None and final_name:
            results[final_name] = v2_eval
        final = results.get(final_name) if final_name else None
        r = {"dir": d, "run": run, "snaps": snaps, "results": results, "final_name": final_name, "final": final}
        reasons = []
        if not final:
            category = "unscored"
        else:
            if run.get("minutes") != STANDARD_MINUTES:
                reasons.append(f"时限 {run.get('minutes')} 分钟（标准 {STANDARD_MINUTES}）")
            if run.get("abi_version") != 2:
                reasons.append("运行记录不是 ABI 2")
            tv, sv = run.get("task_version"), season["meta"].get("task_version")
            if not tv:
                reasons.append("运行记录没有任务版本")
            elif sv and tv != sv:
                reasons.append(f"任务包版本 {tv} 与赛季 {sv} 不同")
            if final.get("task_version") != sv:
                reasons.append(f"评分结果任务指纹 {final.get('task_version')} 与赛季 {sv} 不同")
            if final.get("inputs_sha256") != season.get("inputs_sha256"):
                reasons.append("评分结果属于另一个赛季输入")
            scores = final.get("scores") or {}
            if not scores:
                reasons.append("没有正式评分结果")
            elif scores.get("status") != "scored" or not isinstance(scores.get("total"), (int, float)):
                reasons.append("评分分项不完整，无正式总分")
            category = "nonstandard" if reasons else "ranked"
        r["category"], r["reasons"] = category, reasons
        r["key"] = group_key(run)
        r["label"] = group_label(r["key"], names)
        r["abi_version"] = 2
        return r
    results = {s: load_json(d / "results" / f"{s}.json") for s in snaps}
    final_name = snaps[-1] if snaps else None
    final = results.get(final_name) if final_name else None
    r = {"dir": d, "run": run, "snaps": snaps, "results": results, "final_name": final_name, "final": final,
         "abi_version": 1}

    reasons = []
    if run.get("tool") == "reference":
        category = "reference"
    elif not final:
        category = "unscored"
    else:
        if run.get("minutes") != STANDARD_MINUTES:
            reasons.append(f"时限 {run.get('minutes')} 分钟（标准 {STANDARD_MINUTES}）")
        fp = (final.get("season") or {}).get("fingerprint")
        if not fp:
            reasons.append("评分结果没有赛季指纹（旧版评测，请重新评分）")
        elif fp != season["fingerprint"]:
            reasons.append(f"用另一个赛季评分（{(final.get('season') or {}).get('name')}）")
        if final.get("mode") != "full":
            reasons.append("最后一张快照不是完整评测")
        tv, sv = run.get("task_version"), season["meta"].get("task_version")
        if not tv:
            reasons.append("运行记录没有任务版本")
        elif sv and tv != sv:
            reasons.append(f"任务包版本 {tv} 与赛季 {sv} 不同")
        ps, sps = run.get("prompt_sha"), season["meta"].get("prompt_sha")
        if ps and sps and ps != sps:
            reasons.append("提示词与赛季不同")
        category = "nonstandard" if reasons else "ranked"
    r["category"], r["reasons"] = category, reasons
    r["key"] = group_key(run)
    r["label"] = group_label(r["key"], names) if category != "reference" else f"参考实现 · {run.get('engine')}"
    return r


def final_summary(r):
    f = r["final"]
    if not f:
        return None
    s = f.get("scores") or {}
    statuses = {k: measurement_status(f, k) for k in KEYS}
    if r.get("abi_version") == 2:
        return {
            "total": s.get("total"), "performance": s.get("performance"), "transport": None,
            "preference": s.get("preference"), "functional": s.get("functional"), "memory": s.get("memory"),
            "fatal": None, "needs_review": None,
            "scores": {k: ((s.get("measurements") or {}).get(k) or {}).get("score", 0.0) for k in KEYS},
            "statuses": statuses,
            "gated": sum(1 for k in KEYS if statuses[k] not in ("ok", "timeout")),
            "failed": any(st in ("wrong", "crash", "memory", "fatal") for st in statuses.values()),
        }
    return {
        "total": s["total"], "performance": s["performance"], "transport": s.get("transport"),
        "preference": s["preference"], "functional": s.get("functional"), "memory": s.get("memory"),
        "fatal": f.get("fatal"), "needs_review": f.get("needs_review"),
        "scores": {k: (s["measurements"].get(k) or {}).get("score", 0.0) for k in KEYS},
        "statuses": statuses,
        "gated": sum(1 for k in KEYS if statuses[k] not in ("ok", "timeout")),
        "failed": bool(f.get("fatal")) or any(st in ("wrong", "crash", "memory", "fatal") for st in statuses.values()),
    }


def score_curve(r):
    if r.get("abi_version") == 2:
        f = r["final"]
        if f and isinstance((f.get("scores") or {}).get("total"), (int, float)):
            return [{"name": r["final_name"], "t": r["run"].get("elapsed_min") or snapshot_minutes(r["final_name"], r["run"]),
                     "total": f["scores"]["total"], "mode": "full", "fatal": None}]
        return []
    pts = []
    for name in r["snaps"]:
        res = r["results"].get(name)
        t = snapshot_minutes(name, r["run"])
        if res is None or t is None:
            continue
        pts.append({"name": name, "t": t, "total": res["scores"]["total"], "mode": res.get("mode"),
                    "fatal": res.get("fatal")})
    return pts


def step_value(points, t):
    """Score at time t: the latest snapshot at or before t (0 before the first)."""
    v = 0.0
    for p in points:
        if p["t"] <= t + 1e-9:
            v = p["total"]
    return v


# ------------------------------------------------------------------ transcript

def load_transcript(d):
    t = load_json(d / "logs/transcript.json")
    if t and t.get("format") == transcript_format.FORMAT:
        return t
    msgs = load_json(d / "logs/messages.json")
    if isinstance(msgs, list):
        return transcript_format.from_opencode(msgs)
    return None


def union_ms(intervals):
    total, cur_s, cur_e = 0, None, None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s
    return total


def clip_output(text, full):
    lines = (text or "").splitlines()
    lines = [ln if len(ln) <= MAX_LINE else ln[:MAX_LINE] + " …" for ln in lines]
    if full or len(lines) <= OUTPUT_HEAD + OUTPUT_TAIL:
        return "\n".join(lines)
    return "\n".join(lines[:OUTPUT_HEAD] + [f"… 省略 {len(lines) - OUTPUT_HEAD - OUTPUT_TAIL} 行 …"] + lines[-OUTPUT_TAIL:])


MAKE_CHECK = re.compile(r"\b(?:make\b[^;&|\n]*\bcheck\b|workspace\.py\s+check\b)")
SCENARIO_LINE = re.compile(r"^== (\w+): (\d+) threads, judged")
JUDGE_LINE = re.compile(r"railjudge: (ok|FAILED), (\d+) calls/s, p99 ([\d.]+) us")
COMPILE_ERROR = re.compile(r"^\S+?:\d+(?::\d+)?: (?:fatal )?error: (.*)$", re.M)


def edit_lines(inp, name):
    """Old/new text of an edit-like tool call as diff lines [(sign, text)]."""
    g = lambda *ks: next((inp[k] for k in ks if isinstance(inp.get(k), str)), None)  # noqa: E731
    path = g("filePath", "file_path", "path") or ""
    old, new = g("oldString", "old_string"), g("newString", "new_string")
    out = []
    if old is not None or new is not None:
        out += [("-", ln) for ln in (old or "").splitlines()] + [("+", ln) for ln in (new or "").splitlines()]
    elif g("content") is not None:
        out += [("+", ln) for ln in g("content").splitlines()]
    elif g("patchText", "patch", "diff") is not None:
        for ln in g("patchText", "patch", "diff").splitlines():
            out.append((ln[:1] if ln[:1] in "+-@" else " ", ln[1:] if ln[:1] in "+- " else ln))
    elif isinstance(inp.get("edits"), list):
        for e in inp["edits"]:
            if isinstance(e, dict):
                out += edit_lines(e, name)[1]
    return path, out


def analyze_transcript(t, run, full):
    events = t["events"]
    if not events:
        return None
    t0 = (run.get("start_epoch") or 0) * 1000 or events[0]["t"]
    mins = lambda ms: round((ms - t0) / 60000, 4) if ms is not None else None  # noqa: E731
    swim, checks, ctx, cum = [], [], [], []
    gen_iv, tool_iv = [], []
    tool_counts, error_msgs = Counter(), Counter()
    compile_fail_calls = 0
    cum_cost = cum_out = 0.0
    any_cost = False
    entries = []
    for e in events:
        if e["kind"] == "assistant":
            end = e.get("end") or e["t"]
            gen_iv.append((e["t"], max(end, e["t"])))
            swim.append({"lane": "model", "s": mins(e["t"]), "e": mins(end)})
            tok = e["tokens"]
            ctx.append([mins(e["t"]), tok["input"] + tok["cache_read"] + tok["cache_write"]])
            cum_out += tok["output"]
            if e.get("cost") is not None:
                any_cost = True
                cum_cost += e["cost"]
            cum.append([mins(end), round(cum_cost, 6), cum_out])
            if e.get("text") or e.get("reasoning"):
                entries.append({"k": "assistant", "t": mins(e["t"]), "text": e.get("text") or "",
                                "reasoning": e.get("reasoning") or ""})
        elif e["kind"] == "user":
            entries.append({"k": "user", "t": mins(e["t"]), "text": e.get("text") or ""})
        elif e["kind"] == "tool":
            end = e.get("end") or e["t"]
            tool_iv.append((e["t"], max(end, e["t"])))
            inp = e.get("input") or {}
            cmd = inp.get("command") if isinstance(inp.get("command"), str) else None
            lane = e["category"]
            out = e.get("output") or ""
            if lane == "shell" and cmd and MAKE_CHECK.search(cmd):
                lane = "check"
                scen, cur = {}, None
                v2_cases, v2_crashes = None, None
                for line in out.splitlines():
                    m = SCENARIO_LINE.match(line)
                    if m:
                        cur = m.group(1)
                    m = JUDGE_LINE.search(line)
                    if m and cur:
                        scen[cur] = {"ok": m.group(1) == "ok", "throughput": int(m.group(2)),
                                     "p99_us": float(m.group(3))}
                    stripped = line.strip()
                    if stripped.startswith("{") and '"categories"' in stripped:
                        try:
                            value = json.loads(stripped)
                            if isinstance(value.get("categories"), dict) and "crashes" in value:
                                v2_cases, v2_crashes = value["categories"], value["crashes"]
                        except ValueError:
                            pass
                if v2_cases is not None:
                    passed = (not e.get("error") and v2_crashes == 0 and bool(v2_cases)
                              and all(c.get("passed") == c.get("total") for c in v2_cases.values()))
                    checks.append({"t": mins(e["t"]), "passed": passed, "scenarios": scen,
                                   "cases": v2_cases, "crashes": v2_crashes})
                else:
                    passed = "make check: all scenarios passed" in out and not e.get("error")
                    checks.append({"t": mins(e["t"]), "passed": passed, "scenarios": scen})
            if lane in ("shell", "check"):
                errs = COMPILE_ERROR.findall(out)
                if errs:
                    compile_fail_calls += 1
                    error_msgs.update(m.strip()[:140] for m in errs)
            tool_counts[e.get("name") or "?"] += 1
            ok = not e.get("error")
            swim.append({"lane": lane, "s": mins(e["t"]), "e": mins(end), "ok": ok,
                         "label": (cmd or e.get("name") or "")[:120]})
            entry = {"k": "tool", "t": mins(e["t"]), "dur_s": round((end - e["t"]) / 1000, 2) if end else None,
                     "name": e.get("name"), "cat": e["category"], "ok": ok, "exit": e.get("exit")}
            if cmd:
                entry["cmd"] = cmd
                if isinstance(inp.get("description"), str):
                    entry["desc"] = inp["description"]
            if e["category"] == "edit":
                path, lines = edit_lines(inp, e.get("name"))
                entry["path"] = path
                if not full and len(lines) > 80:
                    lines = lines[:60] + [(" ", f"… 省略 {len(lines) - 70} 行 …")] + lines[-10:]
                entry["diff"] = lines
            elif not cmd:
                entry["args"] = json.dumps(inp, ensure_ascii=False)[:600]
            entry["out"] = clip_output(out, full) if e["category"] != "edit" else clip_output(out, False)[:2000]
            entries.append(entry)
    elapsed_ms = (run.get("elapsed_min") or 0) * 60000 or (events[-1].get("end") or events[-1]["t"]) - t0
    tool_ms = union_ms(tool_iv)
    gen_ms = max(0, union_ms(gen_iv + tool_iv) - tool_ms)
    first_pass = next((c["t"] for c in checks if c["passed"]), None)
    u = t["usage"]
    cache_den = u["input"] + u["cache_read"] + u["cache_write"]
    return {
        "source": t.get("source"),
        "swim": swim, "checks": checks, "context": ctx, "cumulative": cum, "has_cost": any_cost,
        "entries": entries,
        "stats": {
            "first_pass_min": first_pass,
            "checks": len(checks), "checks_passed": sum(1 for c in checks if c["passed"]),
            "gen_pct": 100 * gen_ms / elapsed_ms if elapsed_ms else None,
            "tool_pct": 100 * tool_ms / elapsed_ms if elapsed_ms else None,
            "max_context": max((c[1] for c in ctx), default=0),
            "cache_hit_pct": 100 * u["cache_read"] / cache_den if cache_den else None,
            "compile_fail_calls": compile_fail_calls,
            "top_errors": error_msgs.most_common(5),
            "tool_counts": tool_counts.most_common(12),
            "steps": u["steps"], "tool_calls": u["tool_calls"],
        },
    }


# ------------------------------------------------------------------ code

def read_sources(src):
    files = {}
    if src.is_dir():
        for f in sorted(src.rglob("*")):
            if f.is_file() and f.suffix in SOURCE_SUFFIXES:
                files[f.relative_to(src).as_posix()] = f.read_text(errors="replace")
    return files


def strip_comments(code):
    code = re.sub(r"/\*.*?\*/", " ", code, flags=re.S)
    return re.sub(r"//[^\n]*", "", code)


def fingerprint(files):
    code = strip_comments("\n".join(files.values()))
    counts = {k: len(re.findall(p, code)) for k, p in SYNC_PATTERNS.items()}
    labels = []
    sharded = sharded_locks(code)
    if counts["shared_mutex"] or counts["shared_lock"]:
        labels.append("读写锁")
    if sharded:
        labels.append("分片锁")
    elif counts["mutex"]:
        labels.append("互斥锁")
    if counts["cas"] or counts["atomic_flag"]:
        labels.append("CAS / 自旋")
    elif counts["atomic"]:
        labels.append("原子变量")
    if counts["thread_local"]:
        labels.append("线程局部")
    if not any(counts[k] for k in ("mutex", "shared_mutex", "atomic", "atomic_flag", "cas")):
        labels.append("无同步")
    return {"counts": counts, "labels": labels}


def code_evolution(r):
    snaps = []
    prev = None
    diffs = []
    for name in r["snaps"]:
        files = read_sources(r["dir"] / "snapshots" / name / "src")
        lines = sum(len(v.splitlines()) for v in files.values())
        snaps.append({"name": name, "t": snapshot_minutes(name, r["run"]), "files": len(files), "lines": lines,
                      "fp": fingerprint(files)})
        if prev is not None:
            out = []
            for path in sorted(set(prev) | set(files)):
                a, b = prev.get(path, ""), files.get(path, "")
                if a != b:
                    out += list(difflib.unified_diff(a.splitlines(), b.splitlines(), f"a/{path}", f"b/{path}",
                                                     lineterm="", n=2))
            added = sum(1 for ln in out if ln.startswith("+") and not ln.startswith("+++"))
            removed = sum(1 for ln in out if ln.startswith("-") and not ln.startswith("---"))
            note = None
            if len(out) > MAX_DIFF_LINES:
                note = f"差异共 {len(out)} 行，只显示前 {MAX_DIFF_LINES} 行"
                out = out[:MAX_DIFF_LINES]
            diffs.append({"from": snaps[-2]["name"], "to": name, "added": added, "removed": removed,
                          "lines": out, "note": note})
        prev = files
    final_files = read_sources(r["dir"] / "snapshots" / r["final_name"] / "src") if r["final_name"] else {}
    source, budget = [], MAX_SOURCE_LINES
    for path, text in final_files.items():
        lines = text.splitlines()
        source.append({"path": path, "text": "\n".join(lines[:budget]),
                       "note": None if len(lines) <= budget else f"只显示前 {budget} 行"})
        budget = max(0, budget - len(lines))
    return {"snapshots": snaps, "diffs": diffs, "source": source}


# ------------------------------------------------------------------ distributions

def cdf_points(hist, per_octave):
    total = sum(hist or [])
    if not total:
        return None
    pts, cum = [], 0
    for i, c in enumerate(hist):
        if not c:
            continue
        lo = 2 ** (i // per_octave) * (1 + (i % per_octave) / per_octave)
        if not pts:
            pts.append([lo / 1000, 0.0])
        cum += c
        nxt = i + 1
        hi = 2 ** (nxt // per_octave) * (1 + (nxt % per_octave) / per_octave)
        pts.append([hi / 1000, cum / total])
    return pts


def dist_series(m):
    """Latency CDFs (microseconds) and the throughput timeline of one measurement."""
    d = (m or {}).get("dist")
    if not d:
        return None
    hist = d.get("histogram") or {}
    per = hist.get("buckets_per_octave", 4)
    tl = (d.get("timeline") or {}).get("completed") or []
    reps = sorted(x["throughput"] for x in m.get("repeats") or []) or [m.get("throughput")]
    thr = reps[(len(reps) - 1) // 2] or 0
    total = sum(tl)
    bins = len(tl)
    timeline = [[round(100 * (i + 0.5) / bins, 2), c * bins / total * thr] for i, c in enumerate(tl)] if total else None
    return {"query": cdf_points(hist.get("query"), per), "book": cdf_points(hist.get("book"), per),
            "timeline": timeline}


def _v2_p99_us(m, op):
    lat = (m or {}).get("latency")
    ns = (lat.get(op) or {}).get("p99_ns") if isinstance(lat, dict) else (m or {}).get(f"{op}_p99_ns")
    return (ns or 0) / 1000 if ns else None


def _v2_anchor_view(m):
    return {"throughput": (m or {}).get("throughput"),
            **{f"{op}_p99_us": _v2_p99_us(m, op) for op in OPS_V2}}


def measurement_rows(r, season):
    f = r["final"]
    anchors = season["anchors"]
    rows = []
    for k in KEYS:
        m = f.get("measurements", {}).get(k) or {}
        sc = ((f.get("scores") or {}).get("measurements") or {}).get(k) or {}
        b, s = anchors["baseline"].get(k) or {}, anchors["strong"].get(k) or {}
        if r.get("abi_version") == 2:
            lat = m.get("latency") or {}
            raw = m.get("raw") or []
            exact = [x.get("exact_calls") for x in raw if isinstance(x.get("exact_calls"), int)]
            unresolved = [x.get("unresolved_calls") for x in raw if isinstance(x.get("unresolved_calls"), int)]
            errors = []
            for x in raw:
                for err in x.get("errors") or []:
                    if isinstance(err, dict):
                        text = str(err.get("kind") or "")
                        if err.get("detail"):
                            text += ": " + str(err["detail"])
                    else:
                        text = str(err)
                    if text:
                        errors.append(text)
            repeats = [{"throughput": x.get("throughput")} for x in raw
                       if isinstance(x.get("throughput"), (int, float))]
            rows.append({
                "key": k, "status": measurement_status(f, k),
                "score": sc.get("score", 0.0), "thr_score": sc.get("throughput_score"),
                "lat_score": sc.get("latency_score"), "latency_by_op": sc.get("latency_by_op"),
                "throughput": m.get("throughput"),
                "query_p99_us": _v2_p99_us(m, "query"), "book_p99_us": _v2_p99_us(m, "book"),
                "exchange_p99_us": _v2_p99_us(m, "exchange"), "refund_p99_us": _v2_p99_us(m, "refund"),
                "init_s": None, "maxrss_mb": m.get("engine_mb"), "peak_mb": m.get("maxrss_mb"),
                "engine_mb": m.get("engine_mb"), "mem_limit_mb": None,
                "runs": len(raw), "repeats": repeats, "timeout_s": None,
                "base": _v2_anchor_view(b), "strong": _v2_anchor_view(s),
                "dist": {"sub": None, "base": None, "strong": None},
                "judge": {
                    "ok_runs": sum(1 for x in raw if x.get("ok")),
                    "runs": len(raw),
                    "exact": [min(exact), max(exact)] if exact else None,
                    "unresolved": [min(unresolved), max(unresolved)] if unresolved else None,
                    "complete": bool(raw) and all(x.get("complete_linearizability_proof") for x in raw),
                    "inventory_complete": bool(raw) and all(x.get("large_inventory_audit_complete", True) for x in raw),
                    "errors": errors[:6],
                },
            })
            continue
        rows.append({
            "key": k, "status": measurement_status(f, k), "score": sc.get("score", 0.0),
            "thr_score": sc.get("throughput_score", 0.0), "lat_score": sc.get("latency_score", 0.0),
            "throughput": m.get("throughput"), "query_p99_us": (m.get("query_p99_ns") or 0) / 1000 or None,
            "book_p99_us": (m.get("book_p99_ns") or 0) / 1000 or None, "init_s": m.get("init_s"),
            "maxrss_mb": m.get("maxrss_mb"), "mem_limit_mb": m.get("mem_limit_mb"), "runs": m.get("runs"),
            "repeats": m.get("repeats"), "timeout_s": m.get("timeout_s"),
            "base": {"throughput": b.get("throughput"), "query_p99_us": (b.get("query_p99_ns") or 0) / 1000,
                     "book_p99_us": (b.get("book_p99_ns") or 0) / 1000},
            "strong": {"throughput": s.get("throughput"), "query_p99_us": (s.get("query_p99_ns") or 0) / 1000,
                       "book_p99_us": (s.get("book_p99_ns") or 0) / 1000},
            "dist": {"sub": dist_series(m), "base": dist_series(b), "strong": dist_series(s)},
        })
    return rows


def correctness(f):
    if f.get("abi_version") == 2:
        out, logs = [], {}
        for sc in SCENARIOS:
            errors, counts, failure = [], Counter(), None
            for key in KEYS:
                if not key.startswith(sc + "/"):
                    continue
                m = f.get("measurements", {}).get(key) or {}
                if not m:
                    failure = failure or "无测量数据"
                    continue
                st = measurement_status(f, key)
                if st in ("wrong", "crash", "memory", "fatal", "timeout"):
                    failure = failure or "执行或裁判失败"
                for x in m.get("raw") or []:
                    if not x.get("ok"):
                        for err in x.get("errors") or []:
                            if isinstance(err, dict):
                                text = str(err.get("kind") or "")
                                if err.get("detail"):
                                    text += ": " + str(err["detail"])
                            else:
                                text = str(err)
                            if text:
                                errors.append(f"{key}: {text}")
                                counts[text[:140]] += 1
            out.append({"scenario": sc, "failure": failure, "error_counts": dict(counts) or None,
                        "errors": errors[:20]})
        for key in ("compile_log", "compile_checks_log"):
            if f.get(key):
                logs[key] = f[key][-6000:]
        return {"scenarios": out, "logs": logs, "flags": []}
    out = []
    for sc in SCENARIOS:
        info = f.get("scenarios", {}).get(sc) or {}
        out.append({"scenario": sc, "failure": info.get("failure"), "error_counts": info.get("error_counts"),
                    "errors": (info.get("errors") or [])[:20]})
    logs = {}
    for k in ("compile_log",):
        if f.get(k):
            logs[k] = f[k][-6000:]
    for k, v in (f.get("stderr") or {}).items():
        logs[f"stderr {k}"] = v[-3000:]
    return {"scenarios": out, "logs": logs, "flags": f.get("flags") or []}


def quality_threads(f):
    if f.get("abi_version") == 2:
        return 1
    s = f.get("scores") or {}
    return s.get("quality_threads", s.get("preference_threads", 1))


def booking_quality(f, season):
    """Satisfaction (the gate), passenger-minutes (transport) and utilization per scenario."""
    qt = quality_threads(f)
    s = f.get("scores") or {}
    if f.get("abi_version") == 2:
        rows = []
        gates = s.get("quality_gates") or {}
        for sc in SCENARIOS:
            k = f"{sc}/t{qt}"
            q = (f.get("measurements", {}).get(k) or {}).get("quality")
            sq = (season["anchors"]["strong"].get(k) or {}).get("quality")
            ratio = (q or {}).get("satisfaction", 0) / sq.get("satisfaction") if q and sq and sq.get("satisfaction") else None
            gate = {"passed": bool(gates.get(sc)), "ratio": ratio} if gates.get(sc) is not None else None
            own = [(f.get("measurements", {}).get(f"{sc}/t{t}") or {}).get("engine_mb") for t in THREADS]
            ref = [(season["anchors"]["strong"].get(f"{sc}/t{t}") or {}).get("engine_mb") for t in THREADS]
            own_max = max(own) if all(isinstance(v, (int, float)) and v > 0 for v in own) else None
            ref_max = max(ref) if all(isinstance(v, (int, float)) and v > 0 for v in ref) else None
            if own_max and ref_max:
                ratio_mem = own_max / ref_max
                mem_score = 100.0 if ratio_mem <= 1 else max(0.0, 100.0 * (1 - math.log2(ratio_mem) / math.log2(4)))
            else:
                mem_score = None
            rows.append({"scenario": sc, "q": q, "strong": sq, "gate": gate,
                         "memory": mem_score, "memory_mb": {"engine": own_max, "strong": ref_max}})
        return {"threads": qt, "rows": rows, "gate": 0.85, "floor": None, "ceil": None,
                "memory_zero": 4}
    rows = []
    for sc in SCENARIOS:
        k = f"{sc}/t{qt}"
        q = (f.get("measurements", {}).get(k) or {}).get("quality")
        sq = (season["anchors"]["strong"].get(k) or {}).get("quality")
        gate = (s.get("gates") or {}).get(sc)
        rows.append({"scenario": sc, "q": q, "strong": sq, "gate": gate,
                     "transport": (s.get("transport_by_scenario") or {}).get(sc),
                     "transport_ratio": (s.get("transport_ratio") or {}).get(sc),
                     "memory": (s.get("memory_by_scenario") or {}).get(sc),
                     "memory_mb": (s.get("memory_mb") or {}).get(sc)})
    return {"threads": qt, "rows": rows, "gate": scoring.SATISFACTION_GATE,
            "floor": scoring.TRANSPORT_FLOOR[0], "ceil": scoring.TRANSPORT_CEIL[0]}


def preference(f, season):
    pt = quality_threads(f)
    rows = []
    for sc in SCENARIOS:
        k = f"{sc}/t{pt}"
        q = (f.get("measurements", {}).get(k) or {}).get("quiet")
        sq = (season["anchors"]["strong"].get(k) or {}).get("quiet")
        rows.append({"scenario": sc, "window": q and q.get("window_rate"), "together": q and q.get("together_rate"),
                     "strong_window": sq and sq.get("window_rate"), "strong_together": sq and sq.get("together_rate")})
    return {"threads": pt, "rows": rows}


# ------------------------------------------------------------------ pages

def run_id(r, used):
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", r["dir"].name).strip("-") or "run"
    rid, n = base, 2
    while rid in used:
        rid, n = f"{base}-{n}", n + 1
    used.add(rid)
    return rid


def run_meta(r):
    run = r["run"]
    usage = run.get("usage") or {}
    return {
        "id": r["id"], "label": r["label"], "category": r["category"], "reasons": r["reasons"],
        "dir": r["dir"].name, "model": run.get("model"), "variant": run.get("variant"),
        "tool": run.get("tool"), "tool_name": taskinfo.tool_name(run.get("tool")), "tool_version": run.get("tool_version"),
        "manual": bool(run.get("manual")), "mode": run.get("mode"), "minutes": run.get("minutes"),
        "start": run.get("start"), "elapsed_min": run.get("elapsed_min"), "end_reason": run.get("end_reason"),
        "resumes": run.get("resumes"), "usage": usage, "cost": usage.get("cost"),
        "tokens": (usage.get("input") or 0) + (usage.get("output") or 0) + (usage.get("cache_read") or 0)
        if usage else None,
        "slot": r.get("slot"), "page": f"runs/{r['id']}.html",
        "final": final_summary(r), "curve": score_curve(r),
    }


def build_index(season, runs):
    ranked = [r for r in runs if r["category"] == "ranked"]
    groups = {}
    for r in ranked:
        groups.setdefault(r["key"], []).append(r)
    rows = []
    for key, rs in groups.items():
        finals = [final_summary(r) for r in rs]
        totals = [f["total"] for f in finals]
        costs = [r["run"].get("usage", {}).get("cost") if r["run"].get("usage") else None for r in rs]
        costs = [c for c in costs if c]
        tokens = [run_meta(r)["tokens"] for r in rs]
        versions = sorted({str(r["run"].get("tool_version")) for r in rs if r["run"].get("tool_version")})
        ends = Counter(r["run"].get("end_reason") for r in rs)
        curves = [score_curve(r) for r in rs]
        grid = [i * CURVE_STEP_MIN for i in range(STANDARD_MINUTES // CURVE_STEP_MIN + 1)]
        if season.get("abi_version") == 2:
            elapsed = mean(r["run"].get("elapsed_min") for r in rs)
            curve = [[elapsed, mean(totals)]] if elapsed is not None and mean(totals) is not None else []
        else:
            curve = [[t, mean(step_value(c, t) for c in curves)] for t in grid]
        rows.append({
            "key": list(key), "label": group_label(key, NAMES), "manual": key[3], "n": len(rs),
            "mean": mean(totals), "min": min(totals), "max": max(totals),
            "perf": mean(f["performance"] for f in finals), "pref": mean(f["preference"] for f in finals),
            **{k: (mean(f[k] for f in finals) if all(f[k] is not None for f in finals) else None)
               for k in ("transport", "functional", "memory")},
            "pass_rate": mean(1 - f["gated"] / len(KEYS) for f in finals),
            "elapsed": mean(r["run"].get("elapsed_min") for r in rs),
            "ends": dict(ends), "cost": mean(costs) if costs else None,
            "tokens": mean(t for t in tokens if t), "versions": versions,
            "per_usd": (mean(totals) / mean(costs)) if costs and mean(costs) else None,
            "heat": {k: mean(f["scores"][k] for f in finals) for k in KEYS},
            "heat_failed": {k: sum(1 for f in finals if f["statuses"][k] not in ("ok", "timeout")) for k in KEYS},
            "curve": curve,
            "runs": [{"id": r["id"], "page": f"runs/{r['id']}.html", "total": f["total"], "failed": f["failed"],
                      "start": r["run"].get("start")} for r, f in zip(rs, finals)],
        })
    rows.sort(key=lambda g: -g["mean"])
    for i, g in enumerate(rows):
        g["slot"] = i + 1 if i < 8 else 0
        for rr in groups[tuple(g["key"])]:
            rr["slot"] = g["slot"]
    a = season["anchors"]
    if season.get("abi_version") == 2:
        anchor_rows = []
        for k in KEYS:
            row = {"key": k}
            for e in ("baseline", "strong"):
                entry = a[e].get(k) or {}
                for m in ("throughput", "query_p99_ns", "book_p99_ns", "exchange_p99_ns",
                          "refund_p99_ns", "engine_mb", "wall_s"):
                    row[f"{e}_{m}"] = entry.get(m)
            anchor_rows.append(row)
    else:
        anchor_rows = [{"key": k, **{f"{e}_{m}": (a[e].get(k) or {}).get(m) for e in ("baseline", "strong")
                                     for m in ("throughput", "query_p99_ns", "book_p99_ns", "wall_s")}} for k in KEYS]
    meta = season["meta"]
    abi = season.get("abi_version", 1)
    return {
        "page": "index", "abi_version": abi,
        "season": {"name": season["name"], "fingerprint": season["fingerprint"], "created": meta.get("created"),
                   "task_version": meta.get("task_version"), "machine": meta.get("machine"),
                   "cpus": meta.get("cpus"), "world": season["world"],
                   "intents": season["intents"], "anchors": anchor_rows,
                   "harness_mb": a.get("harness_mb"), "visibility": meta.get("visibility")},
        "groups": rows,
        "others": [run_meta(r) for r in runs if r["category"] != "ranked"],
        "keys": KEYS, "ref_total": REF_TOTAL_V2 if abi == 2 else REF_TOTAL,
        "standard_minutes": STANDARD_MINUTES,
    }


def build_run_page(r, season, full):
    abi = season.get("abi_version", 1)
    page = {"page": "run", "abi_version": abi, "season": {"name": season["name"]},
            "keys": KEYS, "ref_total": REF_TOTAL_V2 if abi == 2 else REF_TOTAL,
            "standard_minutes": STANDARD_MINUTES, "run": run_meta(r),
            "events": r["run"].get("events") or [], "machine": r["run"].get("machine")}
    if r["final"]:
        page["measurements"] = measurement_rows(r, season)
        page["correctness"] = correctness(r["final"])
        page["preference"] = preference(r["final"], season)
        page["quality"] = booking_quality(r["final"], season)
        page["functional"] = r["final"].get("functional")
        page["memory_zero"] = 4 if abi == 2 else scoring.MEMORY_ZERO_RATIO
        page["build"] = r["final"].get("build")
        if abi == 2:
            res = r["final"]
            page["eval_machine"] = {"os": res.get("platform"), "logical_cpus": len(res.get("cpus") or []),
                                    "compiler": res.get("compiler"), "platform": res.get("platform")}
        else:
            page["eval_machine"] = r["final"].get("machine")
    t = load_transcript(r["dir"])
    page["activity"] = analyze_transcript(t, r["run"], full) if t else None
    page["code"] = code_evolution(r)
    return page


# ------------------------------------------------------------------ output

class Redactor:
    def __init__(self, env_files, runs):
        secrets = set()
        for f in env_files:
            for line in Path(f).read_text().splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    v = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if len(v) >= 6:
                        secrets.add(v)
        for r in runs:
            web = r["dir"] / "web.txt"
            try:
                for line in web.read_text().splitlines():
                    if line.startswith("password:"):
                        v = line.split(":", 1)[1].strip()
                        if len(v) >= 6:
                            secrets.add(v)
            except OSError:
                pass
        self.secrets = sorted(secrets, key=len, reverse=True)
        self.patterns = [re.compile(p) for p in KEY_PATTERNS]
        self.count = 0

    def __call__(self, text):
        for s in self.secrets:
            for form in {s, json.dumps(s)[1:-1]}:
                if form in text:
                    self.count += text.count(form)
                    text = text.replace(form, "***")
        for p in self.patterns:
            text, n = p.subn("***", text)
            self.count += n
        return text


def render(page_data, title, assets, redact):
    data = redact(json.dumps(page_data, ensure_ascii=False, separators=(",", ":"), default=str))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="LLMBench report.py">
<title>{html.escape(title)}</title>
<script>try{{var t=localStorage.getItem("llmbench-theme");if(t)document.documentElement.dataset.theme=t;}}catch(e){{}}</script>
<style>{assets['css']}</style>
</head>
<body>
<div class="wrap" id="app"><noscript>这份报告需要启用 JavaScript 才能显示。</noscript></div>
<script type="application/json" id="data">{data}</script>
<script>{assets['js']}</script>
</body>
</html>
"""


NAMES = {}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--season", required=True)
    ap.add_argument("--runs", required=True, nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--names", help="JSON file mapping model IDs to display names")
    ap.add_argument("--env-file", action="append", default=[], help="redact every value in this KEY=VALUE file")
    ap.add_argument("--full-transcript", action="store_true", help="keep tool outputs whole")
    ap.add_argument("--baseline", help="ABI 2: baseline anchor result.json")
    ap.add_argument("--strong", help="ABI 2: strong reference anchor result.json")
    ap.add_argument("--evaluation", action="append", default=[], metavar="RUN=DIR",
                    help="ABI 2: map a run directory name to its evaluate output directory (or result.json)")
    ap.add_argument("--score", action="append", default=[], metavar="RUN=SCORE.json",
                    help="ABI 2: score.json for a run when it is not next to result.json")
    a = ap.parse_args()

    NAMES.update(load_json(a.names, {}) if a.names else {})
    season = load_season(a.season, a.baseline, a.strong)
    dirs = discover(a.runs)
    if not dirs:
        sys.exit("no run directories (with run.json) found")

    def parse_mapping(specs, flag):
        mapping = {}
        for spec in specs:
            if "=" not in spec:
                if len(dirs) != 1:
                    sys.exit(f"{flag} without RUN=... requires exactly one run directory")
                key, path = dirs[0].name, spec
            else:
                key, path = spec.split("=", 1)
            mapping[key] = path
        return mapping

    eval_specs = parse_mapping(a.evaluation, "--evaluation")
    score_specs = parse_mapping(a.score, "--score")
    eval_cache = {}
    runs, used = [], set()
    for d in dirs:
        v2_eval = None
        if season["abi_version"] == 2:
            spec = eval_specs.get(d.name, eval_specs.get(str(d)))
            if spec:
                resolved = Path(spec).resolve()
                score_spec = score_specs.get(d.name, score_specs.get(str(d)))
                resolved_score = Path(score_spec).resolve() if score_spec else None
                cache_key = (resolved, resolved_score)
                if cache_key not in eval_cache:
                    eval_cache[cache_key] = load_v2_evaluation(resolved, resolved_score)
                v2_eval = eval_cache[cache_key]
        r = load_run(d, season, NAMES, v2_eval)
        r["id"] = run_id(r, used)
        runs.append(r)
    index = build_index(season, runs)
    assets = {"css": (HERE / "report.css").read_text(), "js": (HERE / "report.js").read_text()}
    redact = Redactor(a.env_file, runs)

    out = Path(a.out)
    (out / "runs").mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(render(index, f"LLMBench · {season['name']}", assets, redact))
    for r in runs:
        page = build_run_page(r, season, a.full_transcript)
        page["index"] = "../index.html"
        (out / "runs" / f"{r['id']}.html").write_text(
            render(page, f"{r['label']} · {r['dir'].name}", assets, redact))
    cats = Counter(r["category"] for r in runs)
    print(f"report: {out / 'index.html'}  ({len(runs)} runs: {cats.get('ranked', 0)} ranked, "
          f"{cats.get('nonstandard', 0)} non-standard, {cats.get('reference', 0)} reference, "
          f"{cats.get('unscored', 0)} unscored; {redact.count} secret(s) redacted)", file=sys.stderr)
    for r in runs:
        if r["category"] == "unscored":
            if season.get("abi_version") == 2:
                print(f"  not scored yet: {r['dir']}\n    python3 {TASK / 'v2/evaluate.py'} evaluate --season "
                      f"{season['dir']} --build <build> --src <final snapshot src> --calibration <calibration.json> "
                      f"--out <eval dir> ... then pass --evaluation {r['dir'].name}=<eval dir>", file=sys.stderr)
            else:
                print(f"  not scored yet: {r['dir']}\n    python3 {TASK / 'eval/railway_eval.py'} snapshots --season "
                      f"{season['dir']} --snapshots {r['dir'] / 'snapshots'} --out {r['dir'] / 'results'}",
                      file=sys.stderr)


if __name__ == "__main__":
    main()
