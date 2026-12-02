import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from acre.agent.verification import (
    _synthetic_calendar_panel,
    _synthetic_cross_sectional_panel,
    _synthetic_event_panel,
    check_mutation_discrimination,
    ground_verdict,
    verify_candidate,
    verify_delivery,
)

GOOD_EVENT_ESTIMATOR = '''
def estimate(panel):
    returns = {(row["asset"], row["month_end"][:7]):row["ret"] for row in panel["returns"]}
    matched = []
    for ev in panel["events"]:
        year, month = map(int, ev["announce_date"][:7].split("-"))
        next_month = f"{year + month // 12:04d}-{month % 12 + 1:02d}"
        key = (ev["asset"], next_month)
        if key in returns:
            matched.append((ev["signal"], returns[key]))
    ordered = sorted(matched, key=lambda x: x[0])
    half = len(ordered) // 2
    low = [r for _, r in ordered[:half]]
    high = [r for _, r in ordered[-half:]]
    return sum(high) / len(high) - sum(low) / len(low)
'''

LOOKAHEAD_EVENT_ESTIMATOR = '''
import bisect

def estimate(panel):
    by_asset = {}
    for row in panel["returns"]:
        by_asset.setdefault(row["asset"], []).append((row["month_end"], row["ret"]))
    for rows in by_asset.values():
        rows.sort()
    matched = []
    for ev in panel["events"]:
        series = by_asset.get(ev["asset"], [])
        dates = [d for d, _ in series]
        idx = bisect.bisect_right(dates, ev["announce_date"])
        if idx < len(series):
            matched.append((ev["signal"], series[idx][1]))
    ordered = sorted(matched, key=lambda x: x[0])
    half = len(ordered) // 2
    low = [r for _, r in ordered[:half]]
    high = [r for _, r in ordered[-half:]]
    return sum(high) / len(high) - sum(low) / len(low)
'''

GOOD_CALENDAR_ESTIMATOR = '''
def estimate(rows):
    by_asset = {}
    for r in rows:
        by_asset.setdefault(r["asset"], []).append(r)
    by_month = {}
    for series in by_asset.values():
        series.sort(key=lambda x: x["month_end"])
        for cur, nxt in zip(series, series[1:]):
            by_month.setdefault(nxt["month_end"], []).append((cur["mktcap"], nxt["ret"]))
    jan, other = [], []
    for real_date, pairs in by_month.items():
        pairs.sort(key=lambda x: x[0])
        half = len(pairs) // 2
        small = sum(r for _, r in pairs[:half]) / half
        large = sum(r for _, r in pairs[-half:]) / half
        (jan if int(real_date[5:7]) == 1 else other).append(small - large)
    return sum(jan) / len(jan) - sum(other) / len(other)
'''

FORMATION_MONTH_BUG_ESTIMATOR = '''
def estimate(rows):
    by_asset = {}
    for r in rows:
        by_asset.setdefault(r["asset"], []).append(r)
    by_month = {}
    for series in by_asset.values():
        series.sort(key=lambda x: x["month_end"])
        for cur, nxt in zip(series, series[1:]):
            # Bug: labels the next-month return with the formation month instead of realization month.
            by_month.setdefault(cur["month_end"], []).append((cur["mktcap"], nxt["ret"]))
    jan, other = [], []
    for form_date, pairs in by_month.items():
        pairs.sort(key=lambda x: x[0])
        half = len(pairs) // 2
        small = sum(r for _, r in pairs[:half]) / half
        large = sum(r for _, r in pairs[-half:]) / half
        (jan if int(form_date[5:7]) == 1 else other).append(small - large)
    return sum(jan) / len(jan) - sum(other) / len(other)
'''


class VerificationTests(unittest.TestCase):
    def test_event_timing_accepts_clean_and_rejects_lookahead(self):
        tests = [
            {"rows": _synthetic_event_panel(), "expected": 0.02},
            {"rows": _synthetic_event_panel(next_month_high_shift=0.04), "expected": 0.06},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_path = root / "tests.json"
            tests_path.write_text(json.dumps(tests), encoding="utf8")

            good_path = root / "good.py"
            good_path.write_text(GOOD_EVENT_ESTIMATOR, encoding="utf8")
            ev_good = verify_candidate(good_path, tests_path, suite="event_return_timing",
                                       evidence_path=root / "evidence.json")
            self.assertTrue(ev_good["verified"])
            self.assertTrue(ev_good["pure_execution"])
            self.assertIn("exact_next_calendar_month_with_missing_returns",
                          {check["name"] for check in ev_good["counterfactuals"]})
            self.assertTrue(all(c["passed"] for c in ev_good["counterfactuals"]))

            bad_path = root / "bad.py"
            bad_path.write_text(LOOKAHEAD_EVENT_ESTIMATOR, encoding="utf8")
            ev_bad = verify_candidate(bad_path, tests_path, suite="event_return_timing")
            self.assertFalse(ev_bad["verified"])
            failed = {c["name"] for c in ev_bad["counterfactuals"] if not c["passed"]}
            self.assertIn("same_month_shock_invariance", failed)
            self.assertIn("next_month_sensitivity", failed)

            skips_gaps = GOOD_EVENT_ESTIMATOR.replace(
                'key = (ev["asset"], next_month)',
                'key = min((k for k in returns if k[0] == ev["asset"] and k[1] >= next_month), '
                'default=None)',
            )
            bad_path.write_text(skips_gaps, encoding="utf8")
            evidence = verify_candidate(bad_path, tests_path, suite="event_return_timing")
            self.assertEqual([c["name"] for c in evidence["counterfactuals"] if not c["passed"]],
                             ["exact_next_calendar_month_with_missing_returns"])

    def test_blocks_scalar_tautology_and_disk_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cached = root / "cached.csv"
            cached.write_text("x\n1\n2\n", encoding="utf8")

            # Scalar row-count hack (like slicing a precomputed CSV).
            scalar_cand = root / "scalar.py"
            scalar_cand.write_text("def estimate(rows): return float(rows)\n", encoding="utf8")
            scalar_tests = root / "scalar_tests.json"
            scalar_tests.write_text(json.dumps([{"rows": 100, "expected": 100.0}]), encoding="utf8")
            ev_scalar = verify_candidate(scalar_cand, scalar_tests)
            self.assertFalse(ev_scalar["verified"])

            # Runtime disk read inside estimate().
            io_cand = root / "io_call.py"
            io_cand.write_text(
                f"def estimate(rows):\n    open({str(cached)!r}).read()\n    return 1.0\n",
                encoding="utf8",
            )
            valid_tests = root / "valid_tests.json"
            valid_tests.write_text(json.dumps([{"rows": [{"x": 1}], "expected": 1.0}]), encoding="utf8")
            ev_io = verify_candidate(io_cand, valid_tests, require_variation=False)
            self.assertFalse(ev_io["verified"])
            self.assertFalse(ev_io["pure_execution"])

            # Import-time disk read at module load.
            import_io = root / "io_import.py"
            import_io.write_text(
                f"DATA = open({str(cached)!r}).read()\ndef estimate(rows): return 1.0\n",
                encoding="utf8",
            )
            ev_import = verify_candidate(import_io, valid_tests, require_variation=False)
            self.assertFalse(ev_import["verified"])
            self.assertFalse(ev_import["pure_execution"])

    def test_calendar_realization_timing_catches_formation_month_bug(self):
        tests = [
            {"rows": _synthetic_calendar_panel(jan_small_ret=0.10, feb_small_ret=0.0), "expected": 0.10},
            {"rows": _synthetic_calendar_panel(jan_small_ret=0.0, feb_small_ret=0.0), "expected": 0.0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_path = root / "tests.json"
            tests_path.write_text(json.dumps(tests), encoding="utf8")

            good = root / "good_cal.py"
            good.write_text(GOOD_CALENDAR_ESTIMATOR, encoding="utf8")
            self.assertTrue(verify_candidate(good, tests_path, suite="calendar_realization_timing")["verified"])

            buggy = root / "buggy_cal.py"
            buggy.write_text(FORMATION_MONTH_BUG_ESTIMATOR, encoding="utf8")
            ev = verify_candidate(buggy, tests_path, suite="calendar_realization_timing")
            self.assertFalse(ev["verified"])
            failed = {c["name"] for c in ev["counterfactuals"] if not c["passed"]}
            self.assertIn("january_realization_alignment", failed)

    def test_mutation_discrimination_and_hash_bound_verdict(self):
        def desk_mean(rows):
            totals = {}
            for r in rows:
                n, k = totals.get(r["desk"], (0, 0))
                totals[r["desk"]] = (n + r["requests"], k + r["filled"])
            return sum(k / n for n, k in totals.values()) / len(totals)

        def pooled_ratio(rows):
            return sum(r["filled"] for r in rows) / sum(r["requests"] for r in rows)

        tests = [
            {"rows": [{"desk": "A", "requests": 10, "filled": 10},
                      {"desk": "B", "requests": 100, "filled": 0}], "expected": 0.5},
            {"rows": [{"desk": "A", "requests": 4, "filled": 2}], "expected": 0.5},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_path = root / "tests.json"
            tests_path.write_text(json.dumps(tests), encoding="utf8")
            disc = check_mutation_discrimination(tests_path, desk_mean, [pooled_ratio])
            self.assertTrue(disc["discriminates"])
            self.assertEqual(disc["mutant_passes"], [False])

            cand = root / "cand.py"
            cand.write_text(
                "def estimate(rows):\n"
                "    t={}\n"
                "    for r in rows:\n"
                "        n,k=t.get(r['desk'],(0,0)); t[r['desk']]=(n+r['requests'],k+r['filled'])\n"
                "    return sum(k/n for n,k in t.values())/len(t)\n",
                encoding="utf8",
            )
            ev = verify_candidate(cand, tests_path, require_variation=False)
            self.assertTrue(ev["verified"])
            grounded = ground_verdict({"decision": "accept"}, ev, candidate_path=cand)
            self.assertEqual(grounded["decision"], "accept")
            self.assertTrue(grounded["verified"])

            # Editing candidate.py after verification invalidates the verdict.
            cand.write_text("def estimate(rows): return 0.0\n", encoding="utf8")
            tampered = ground_verdict({"decision": "accept"}, ev, candidate_path=cand)
            self.assertEqual(tampered["decision"], "inconclusive")
            self.assertFalse(tampered["verified"])

    def test_cli_exit_codes(self):
        tests = [
            {"rows": _synthetic_event_panel(), "expected": 0.02},
            {"rows": _synthetic_event_panel(next_month_high_shift=0.04), "expected": 0.06},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_path = root / "tests.json"
            tests_path.write_text(json.dumps(tests), encoding="utf8")
            good = root / "good.py"
            good.write_text(GOOD_EVENT_ESTIMATOR, encoding="utf8")
            bad = root / "bad.py"
            bad.write_text(LOOKAHEAD_EVENT_ESTIMATOR, encoding="utf8")

            ok = subprocess.run(
                [sys.executable, "-m", "acre.agent.verification", str(good), str(tests_path),
                 "--suite", "event_return_timing", "--out", str(root / "ok.json")],
                capture_output=True, text=True,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(json.loads((root / "ok.json").read_text())["verified"])

            fail = subprocess.run(
                [sys.executable, "-m", "acre.agent.verification", str(bad), str(tests_path),
                 "--suite", "event_return_timing", "--out", str(root / "fail.json")],
                capture_output=True, text=True,
            )
            self.assertEqual(fail.returncode, 1)
            self.assertFalse(json.loads((root / "fail.json").read_text())["verified"])

    def test_cross_sectional_panel_timing_catches_sign_gap_and_lookahead_bugs(self):
        good_code = '''
def _ym(d):
    return int(d[:4]) * 12 + int(d[5:7])

def estimate(rows):
    by_asset = {}
    for r in rows:
        by_asset.setdefault(r["asset"], []).append(r)
    by_hold = {}
    for series in by_asset.values():
        series.sort(key=lambda x: x["month_end"])
        for cur, nxt in zip(series, series[1:]):
            if _ym(nxt["month_end"]) - _ym(cur["month_end"]) != 1:
                continue
            me = abs(cur["prc"]) * cur["shrout"]
            if me > 0:
                by_hold.setdefault(nxt["month_end"], []).append((cur["signal"], me, nxt["ret"]))
    spreads = []
    for obs in by_hold.values():
        obs.sort(key=lambda x: x[0])
        mid = len(obs) // 2
        low, high = obs[:mid], obs[mid:]
        vw_hi = sum(w * r for _, w, r in high) / sum(w for _, w, _ in high)
        vw_lo = sum(w * r for _, w, r in low) / sum(w for _, w, _ in low)
        spreads.append(vw_hi - vw_lo)
    return sum(spreads) / len(spreads)
'''
        neg_mktcap_bug = good_code.replace('me = abs(cur["prc"]) * cur["shrout"]', 'me = cur["mktcap"]')
        naive_shift_bug = good_code.replace(
            'if _ym(nxt["month_end"]) - _ym(cur["month_end"]) != 1:\n                continue',
            'pass',
        )
        full_sample_median_bug = '''
def _ym(d):
    return int(d[:4]) * 12 + int(d[5:7])

def estimate(rows):
    sigs = sorted(r["signal"] for r in rows)
    global_med = sigs[len(sigs) // 2]
    by_asset = {}
    for r in rows:
        by_asset.setdefault(r["asset"], []).append(r)
    by_hold = {}
    for series in by_asset.values():
        series.sort(key=lambda x: x["month_end"])
        for cur, nxt in zip(series, series[1:]):
            if _ym(nxt["month_end"]) - _ym(cur["month_end"]) != 1:
                continue
            me = abs(cur["prc"]) * cur["shrout"]
            by_hold.setdefault(nxt["month_end"], []).append((cur["signal"], me, nxt["ret"]))
    spreads = []
    for obs in by_hold.values():
        high = [x for x in obs if x[0] >= global_med]
        low = [x for x in obs if x[0] < global_med]
        vw_hi = sum(w * r for _, w, r in high) / sum(w for _, w, _ in high) if high else 0.0
        vw_lo = sum(w * r for _, w, r in low) / sum(w for _, w, _ in low) if low else 0.0
        spreads.append(vw_hi - vw_lo)
    return sum(spreads) / len(spreads)
'''
        tests = [
            {"rows": _synthetic_cross_sectional_panel(), "expected": 0.08},
            {"rows": _synthetic_cross_sectional_panel(sign=-1.0), "expected": -0.08},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_path = root / "tests.json"
            tests_path.write_text(json.dumps(tests), encoding="utf8")

            good = root / "good.py"
            good.write_text(good_code, encoding="utf8")
            ev_good = verify_candidate(good, tests_path, suite="cross_sectional_panel_timing")
            self.assertTrue(ev_good["verified"], ev_good["failures"])

            for name, code, expected_fail in (
                ("neg_mc", neg_mktcap_bug, "negative_price_sign_invariance"),
                ("gap", naive_shift_bug, "calendar_gap_exclusion"),
                ("lookahead", full_sample_median_bug, "future_signal_isolation"),
            ):
                p = root / f"{name}.py"
                p.write_text(code, encoding="utf8")
                ev = verify_candidate(p, tests_path, suite="cross_sectional_panel_timing")
                self.assertFalse(ev["verified"])
                failed = {c["name"] for c in ev["counterfactuals"] if not c["passed"]}
                self.assertIn(expected_fail, failed)

    def test_delivery_replays_the_real_panel_and_preserves_unverified_submissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cand, tests, panel, result = (root / name for name in
                                         ("candidate.py", "tests.json", "panel.json", "result.json"))
            cand.write_text(GOOD_EVENT_ESTIMATOR, encoding="utf8")
            tests.write_text(json.dumps([{"rows": _synthetic_event_panel(next_month_high_shift=shift),
                                          "expected": 0.02 + shift} for shift in (0, 0.04)]))
            panel.write_text(json.dumps(_synthetic_event_panel(next_month_high_shift=-0.50)))
            result.write_text(json.dumps({"value": -0.48, "decision": "negative"}))
            output = root / "receipt.json"
            cmd = [sys.executable, "-m", "acre.agent.verification", "delivery",
                   *map(str, (cand, tests, panel, result)), "--suite", "event_return_timing",
                   "--out", str(output)]
            run = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            receipt = json.loads(output.read_text())
            self.assertTrue(receipt["verified"])
            self.assertAlmostEqual(receipt["verified_value"], -0.48)

            registered = tests.read_bytes()
            tests.write_text(json.dumps(json.loads(registered)[:1]))
            receipt = verify_delivery(cand, tests, panel, result, "event_return_timing")
            self.assertFalse(receipt["verified"])
            self.assertIn("at least two", receipt["feedback"][0])
            tests.write_bytes(registered)

            result.write_text(json.dumps({"value": 0.02, "decision": "positive"}))
            run = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(run.returncode, 1)
            receipt = json.loads(output.read_text())
            self.assertTrue(receipt["verification"]["verified"])
            self.assertEqual(receipt["review"], "needs_revision")
            self.assertEqual(receipt["decision"], "positive")
            self.assertAlmostEqual(receipt["recomputed_value"], -0.48)
            self.assertIsNone(receipt["verified_value"])
            self.assertEqual(len(receipt["feedback"]), 2)

            panel.unlink()
            receipt = verify_delivery(cand, tests, panel, result, "event_return_timing")
            self.assertFalse(receipt["verified"])
            self.assertEqual(receipt["submitted_value"], 0.02)
            self.assertTrue(receipt["feedback"])


if __name__ == "__main__":
    unittest.main()
