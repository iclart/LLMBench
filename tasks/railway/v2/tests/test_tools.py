import argparse
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import scoring

WORLD = """RAILWORLD 2
STATIONS 4
A
B
C
D
LINES 1
L 4 0 1 2 3
TRAINS 2
T0 1 0 3 0 360 360 1 400 402 2 430 430
T1 1 0 3 1 440 440 2 480 482 3 520 520
END
"""
BINARIES = []
GENERATOR = None
NATIVE_JUDGE = None


def parse_trains(text):
    lines = text.splitlines()
    start = lines.index("TRAINS 2") + 1
    trains = []
    for line in lines[start:start + 2]:
        parts = line.split()
        idx = 1
        count_lines = int(parts[idx]); idx += 1
        idx += count_lines
        stops = int(parts[idx]); idx += 1
        train = []
        for _ in range(stops):
            train.append(tuple(int(v) for v in parts[idx:idx + 3]))
            idx += 3
        trains.append(train)
    return trains


def validate_book(line, trains):
    parts = line.split()
    nums = list(map(int, parts[3:] if parts[0] == "E" else parts[1:]))
    n = nums[0]
    if not 1 <= n <= 3 or len(nums) != 1 + 4 * n + 4:
        return False, line
    cls, pax, windows, together = nums[1 + 4 * n:5 + 4 * n]
    if not (0 <= cls < 3 and 1 <= pax <= 5 and 0 <= windows < 32 and together in (0, 1)):
        return False, line
    stations = []
    used = set()
    ready = None
    for i in range(n):
        t, day, origin, destination = nums[1 + 4 * i:5 + 4 * i]
        if t >= len(trains) or not 0 <= day < 3 or origin == destination:
            return False, line
        positions = {stop[0]: idx for idx, stop in enumerate(trains[t])}
        if origin not in positions or destination not in positions or positions[origin] >= positions[destination]:
            return False, line
        if i == 0:
            stations.append(origin)
        elif origin != stations[-1]:
            return False, line
        stations.append(destination)
        if (t, day) in used:
            return False, line
        used.add((t, day))
        depart = day * 1440 + trains[t][positions[origin]][2]
        arrive = day * 1440 + trains[t][positions[destination]][1]
        if ready is not None and depart < ready + 30:
            return False, line
        ready = arrive
    if len(stations) != len(set(stations)):
        return False, line
    return True, line


class ToolsTest(unittest.TestCase):
    def test_generator_has_distinct_scenarios_and_valid_transactions(self):
        if not GENERATOR:
            self.skipTest("generator path not supplied")
        trains = parse_trains(WORLD)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "w"; path.write_text(WORLD)
            loads = {}
            for scenario in ("daily", "spring", "refund_wave"):
                out = root / (scenario + ".load")
                result = subprocess.run([str(GENERATOR), str(path), str(out), "--scenario", scenario,
                                         "--seed", "123", "--count", "1000"], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                loads[scenario] = out.read_text()
            out = root / "spring-again.load"
            result = subprocess.run([str(GENERATOR), str(path), str(out), "--scenario", "spring",
                                     "--seed", "123", "--count", "1000"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(loads["spring"], out.read_text())
        self.assertEqual(len(set(loads.values())), 3)
        for scenario, load in loads.items():
            lines = load.splitlines()
            self.assertEqual(lines[0], "RAILV2 2")
            self.assertEqual(lines[-1], "END")
            def header(name):
                idx = next(i for i, line in enumerate(lines) if line.startswith(name + " "))
                return idx, int(lines[idx].split()[1])
            prefill_i, prefill_n = header("PREFILL")
            main_i, main_n = header("MAIN")
            quiet_i, quiet_n = header("QUIET")
            self.assertEqual(prefill_i, 1)
            self.assertEqual(prefill_i + 1 + prefill_n, main_i)
            self.assertEqual(main_i + 1 + main_n, quiet_i)
            self.assertEqual(quiet_i + 1 + quiet_n, len(lines) - 1)
            self.assertEqual(main_n, 1000)
            self.assertEqual(quiet_n, 128)
            prefill = lines[prefill_i + 1:main_i]
            main = lines[main_i + 1:quiet_i]
            quiet = lines[quiet_i + 1:-1]
            multi = 0
            for line in prefill + main + quiet:
                parts = line.split()
                self.assertIn(parts[0], ("Q", "B", "E", "R"))
                if parts[0] == "Q":
                    nums = list(map(int, parts[1:]))
                    self.assertEqual(len(nums), 6)
                    self.assertTrue(0 <= nums[0] < 4 and 0 <= nums[1] < 4 and nums[0] != nums[1])
                elif parts[0] in ("B", "E"):
                    ok, bad = validate_book(line, trains)
                    self.assertTrue(ok, bad)
                    legs = int(parts[3] if parts[0] == "E" else parts[1])
                    multi += legs > 1
                else:
                    self.assertEqual(parts[1], str((1 << 64) - 1))
                    self.assertIn(int(parts[2]), (1, 9, 73, 32767))
            self.assertGreater(multi, 10)
            if scenario == "daily":
                self.assertEqual(prefill_n, 0)
            else:
                self.assertGreater(prefill_n, 0)

    def test_four_latency_scores(self):
        self.assertEqual(sum(scoring.WEIGHTS.values()), 100)
        one={"throughput":1000,"latency":{op:{"p99_ns":100,"sample_sufficient":True} for op in scoring.OPS}}
        self.assertAlmostEqual(scoring.measurement_score(one,one,one)["score"],100)
        slow=copy.deepcopy(one);slow["latency"]["exchange"]["p99_ns"]=400
        result=scoring.measurement_score(slow,one,one)
        self.assertLess(result["score"],100)
        self.assertEqual(result["latency_by_op"]["query"],100)
        slow["latency"]["refund"]["sample_sufficient"]=False
        self.assertIsNone(scoring.measurement_score(slow,one,one)["score"])

    def test_scores_require_compatible_anchors_and_components(self):
        one={"ok":True,"throughput":1000,"latency":{op:{"p99_ns":100,"sample_sufficient":True} for op in scoring.OPS},
             "quiet":{"window_rate":1.,"together_rate":1.},"quality":{"satisfaction":1.},"engine_mb":10.}
        result={"abi_version":2,"task_version":"frozen","inputs_sha256":"same-inputs","platform":"unit-test","cpus":[0,1,2,3],
                "compile_flags":["-O2"],"correctness_passed":True,"functional":{"categories":{"a":{"passed":1,"total":1}}},
                "measurements":{f"{s}/t{t}":copy.deepcopy(one) for s in ("daily","spring","refund_wave") for t in (1,4,16)}}
        trial=scoring.score(result,result,result)
        self.assertEqual(trial["total"],100)
        self.assertEqual(trial["status"],"scored")
        incomplete=copy.deepcopy(result);incomplete["functional"]={}
        self.assertIsNone(scoring.score(incomplete,result,result)["total"])
        changed=copy.deepcopy(result);changed["platform"]="other"
        with self.assertRaises(ValueError):scoring.score(changed,result,result)
        changed=copy.deepcopy(result)
        for value in changed["measurements"].values():value["engine_mb"]=40.
        self.assertEqual(scoring.score(changed,result,result)["memory"],0)
        changed["measurements"]["daily/t1"]["quality"]["satisfaction"]=.8
        self.assertEqual(scoring.score(changed,result,result)["measurements"]["daily/t4"]["score"],-100)

    def test_actual_engines_and_mutant_logs(self):
        if not BINARIES:
            self.skipTest("engine paths not supplied")
        self.assertIsNotNone(GENERATOR)
        self.assertIsNotNone(NATIVE_JUDGE)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); world = root / "test.world"; world.write_text(WORLD)
            for engine in BINARIES:
                for threads in (1, 4, 16):
                    for seed in (7, 19):
                        load = root / "test.load"
                        result = subprocess.run([str(GENERATOR), str(world), str(load), "--scenario", "spring",
                                                 "--seed", str(seed), "--count", "96"],
                                                capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        log = root / "test.jsonl"
                        subprocess.run([str(engine), str(world), str(load), str(threads), str(log)],
                                       check=True, capture_output=True)
                        lines = [json.loads(line) for line in log.read_text().splitlines()]
                        native_out = root / "native.json"
                        judged = subprocess.run([str(NATIVE_JUDGE), str(world), str(log), "--out", str(native_out)],
                                                capture_output=True, text=True)
                        self.assertEqual(judged.returncode, 0, judged.stderr)
                        verdict = json.loads(native_out.read_text())
                        self.assertTrue(verdict["ok"], (engine, threads, seed, verdict["errors"]))
                        for field in ("exact_calls", "unresolved_calls", "complete_linearizability_proof",
                                      "latency", "quiet", "quality"):
                            self.assertIn(field, verdict)
                        # Repeated successful release must be caught even in a
                        # component too large for exhaustive linearization.
                        candidate = next((e for e in lines[1:] if e["op"] == "R" and e["status"] == 0), None)
                        if candidate:
                            mutated = copy.deepcopy(lines)
                            extra = copy.deepcopy(candidate); extra["index"] = len(mutated) - 1
                            extra["start"] = 0; extra["end"] = max(e["end"] for e in mutated[1:]) + 1
                            mutated.append(extra); mutated[0]["calls"] += 1
                            bad_log = root / "mutated.jsonl"
                            bad_log.write_text("".join(json.dumps(e) + "\n" for e in mutated))
                            bad_out = root / "mutated.json"
                            judged = subprocess.run([str(NATIVE_JUDGE), str(world), str(bad_log), "--out", str(bad_out)],
                                                    capture_output=True, text=True)
                            self.assertEqual(judged.returncode, 1, judged.stderr)
                            self.assertFalse(json.loads(bad_out.read_text())["ok"],
                                             "native judge missed duplicate release mutant")
                        # A wrong returned query itinerary must also be rejected.
                        query = next((e for e in lines[1:] if e["op"] == "Q" and e["status"] == 0
                                      and e.get("count", 0) > 0), None)
                        if query:
                            mutated = copy.deepcopy(lines)
                            wrong = next(e for e in mutated[1:] if e["index"] == query["index"])
                            wrong["result"][0]["legs"][0][5] += 1
                            bad_log = root / "bad-query.jsonl"
                            bad_log.write_text("".join(json.dumps(e) + "\n" for e in mutated))
                            bad_out = root / "bad-query.json"
                            judged = subprocess.run([str(NATIVE_JUDGE), str(world), str(bad_log), "--out", str(bad_out)],
                                                    capture_output=True, text=True)
                            self.assertEqual(judged.returncode, 1, judged.stderr)
                            self.assertFalse(json.loads(bad_out.read_text())["ok"],
                                             "native judge missed wrong query itinerary")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--engine", action="append", type=Path, default=[])
    p.add_argument("--native-judge", type=Path)
    p.add_argument("--generator", type=Path)
    a, rest = p.parse_known_args()
    BINARIES = [p.resolve() for p in a.engine]
    NATIVE_JUDGE = a.native_judge.resolve() if a.native_judge else None
    GENERATOR = a.generator.resolve() if a.generator else None
    unittest.main(argv=[sys.argv[0], *rest])
