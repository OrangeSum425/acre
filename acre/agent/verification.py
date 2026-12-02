"""Stateless executable verification for quantitative research estimators.

Run as a CLI:
    python -m acre.agent.verification candidate.py tests.json --suite event_return_timing --out evidence.json
"""
import argparse
import copy
import hashlib
import json
import math
import os
import sys
import threading
from pathlib import Path

SUITES = ("general", "event_return_timing", "calendar_realization_timing", "cross_sectional_panel_timing")
_GUARD = threading.local()
_HOOK_INSTALLED = False
_ALLOWED_ROOTS = tuple(
    os.path.normcase(os.path.realpath(p))
    for p in {
        sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
        "/usr/lib", "/usr/share", "/opt/libs",
    }
    if p and os.path.exists(p)
)
_DATA_EXTENSIONS = frozenset({
    ".csv", ".tsv", ".parquet", ".pq", ".json", ".jsonl", ".sqlite", ".db",
    ".pkl", ".pickle", ".feather", ".arrow", ".xlsx", ".xls", ".h5", ".hdf5",
})


class VerificationError(ValueError):
    """Raised when a candidate or test registration violates the verification contract."""


def _is_library_path(raw_path):
    if not isinstance(raw_path, (str, os.PathLike)):
        return False
    text = os.fspath(raw_path)
    if text in (os.devnull, "/dev/null", "nul", "NUL"):
        return True
    resolved = os.path.normcase(os.path.realpath(text))
    blocked = getattr(_GUARD, "blocked_dirs", ())
    if any(resolved == root or resolved.startswith(root + os.sep) for root in blocked):
        return False
    if Path(resolved).suffix.lower() in _DATA_EXTENSIONS:
        return False
    return any(resolved == root or resolved.startswith(root + os.sep) for root in _ALLOWED_ROOTS)


def _audit_hook(event, args):
    if not getattr(_GUARD, "active", False):
        return
    if event == "open":
        path, mode, flags = args
        write_mode = isinstance(mode, str) and any(ch in mode for ch in ("w", "a", "x", "+"))
        write_flags = isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
        if write_mode or write_flags or not _is_library_path(path):
            raise VerificationError(f"Impure filesystem access blocked during verification: {path!r}")
    elif event in ("subprocess.Popen", "os.system", "socket.connect", "urllib.Request"):
        raise VerificationError(f"Impure external call blocked during verification: {event}")


def _install_hook():
    global _HOOK_INSTALLED
    if not _HOOK_INSTALLED:
        sys.addaudithook(_audit_hook)
        _HOOK_INSTALLED = True


def _valid_scalar(value):
    if value is None or isinstance(value, (str, bool)):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    return False


def _valid_record_list(rows, label="rows"):
    if not isinstance(rows, list) or not rows:
        raise VerificationError(f"{label} must be a non-empty list of synthetic record objects")
    for idx, row in enumerate(rows):
        if not isinstance(row, dict) or not row:
            raise VerificationError(f"{label}[{idx}] must be a non-empty JSON object")
        for key, value in row.items():
            if not isinstance(key, str) or not key.strip() or not _valid_scalar(value):
                raise VerificationError(f"{label}[{idx}].{key!r} must hold a finite scalar value")


def validate_payload(payload):
    """Require structured synthetic inputs (record list or named table dict), never scalars or file paths."""
    if isinstance(payload, list):
        _valid_record_list(payload, "rows")
        return
    if isinstance(payload, dict) and payload:
        for table_name, rows in payload.items():
            if not isinstance(table_name, str) or not table_name.strip():
                raise VerificationError("Table names must be non-empty strings")
            _valid_record_list(rows, f"rows[{table_name!r}]")
        return
    raise VerificationError(
        "Test input must be a non-empty list of synthetic records or dict of synthetic tables, not a scalar or path"
    )


def _check_numeric(value, label="estimate"):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise VerificationError(f"{label} must return a finite number, got {value!r}")
    return float(value)


def call_pure(fn, payload, blocked_dirs=()):
    """Execute estimator on a deep-copied synthetic payload while blocking external disk and network IO."""
    validate_payload(payload)
    _install_hook()
    snapshot = copy.deepcopy(payload)
    _GUARD.blocked_dirs = tuple(os.path.normcase(os.path.realpath(str(p))) for p in blocked_dirs if p)
    _GUARD.active = True
    try:
        result = fn(snapshot)
    finally:
        _GUARD.active = False
        _GUARD.blocked_dirs = ()
    return _check_numeric(result)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_candidate(path, symbol="estimate", blocked_dirs=()):
    path = Path(path).resolve()
    if not path.is_file():
        raise VerificationError(f"Candidate module not found: {path}")
    source = path.read_text(encoding="utf-8-sig")
    code = compile(source, str(path), "exec")
    module_name = f"_acre_candidate_{hashlib.sha256(str(path).encode()).hexdigest()[:12]}"
    module = type(sys)(module_name)
    module.__file__ = str(path)
    _install_hook()
    prev_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    _GUARD.blocked_dirs = tuple(os.path.normcase(os.path.realpath(str(p))) for p in blocked_dirs if p)
    _GUARD.active = True
    try:
        exec(code, module.__dict__)
    finally:
        _GUARD.active = False
        _GUARD.blocked_dirs = ()
        sys.dont_write_bytecode = prev_bytecode
    fn = getattr(module, symbol, None)
    if not callable(fn):
        raise VerificationError(f"Candidate module must expose callable {symbol}(rows)")
    return fn


def _synthetic_event_panel(same_month_shock=0.0, next_month_high_shift=0.0,
                           announce_date="2020-05-10", sign=1.0):
    """Minimal post-announcement monthly return panel for causal-timing counterfactuals."""
    signals = [("A", 2.0 * sign), ("B", 1.0 * sign), ("C", -1.0 * sign), ("D", -2.0 * sign)]
    events = [dict(asset=a, announce_date=announce_date, signal=s) for a, s in signals]
    returns = []
    for asset, _ in signals:
        high = asset in ("A", "B")
        r_apr = 0.01
        r_may = (same_month_shock if high else -same_month_shock)
        r_jun = (0.03 + next_month_high_shift) if high else 0.01
        r_jul = 0.00
        for month_end, ret in (("2020-04-30", r_apr), ("2020-05-31", r_may),
                               ("2020-06-30", r_jun), ("2020-07-31", r_jul)):
            returns.append(dict(asset=asset, month_end=month_end, ret=ret))
    return dict(events=events, returns=returns)


def _run_event_return_timing(fn, abs_tol, blocked_dirs=()):
    checks = []
    base = call_pure(fn, _synthetic_event_panel(), blocked_dirs=blocked_dirs)
    shocked = call_pure(fn, _synthetic_event_panel(same_month_shock=0.50), blocked_dirs=blocked_dirs)
    checks.append(dict(
        name="same_month_shock_invariance",
        description="Mid-month announcement must not absorb the announcement month's own return",
        expected_delta=0.0,
        observed_delta=shocked - base,
        passed=math.isclose(shocked, base, rel_tol=0.0, abs_tol=abs_tol),
    ))

    boundary_base = call_pure(fn, _synthetic_event_panel(announce_date="2020-05-31"), blocked_dirs=blocked_dirs)
    boundary_shock = call_pure(fn, _synthetic_event_panel(announce_date="2020-05-31", same_month_shock=0.50),
                               blocked_dirs=blocked_dirs)
    checks.append(dict(
        name="month_end_boundary_invariance",
        description="Month-end announcement must still pair with the strictly subsequent month",
        expected_delta=0.0,
        observed_delta=boundary_shock - boundary_base,
        passed=math.isclose(boundary_shock, boundary_base, rel_tol=0.0, abs_tol=abs_tol),
    ))

    shifted = call_pure(fn, _synthetic_event_panel(next_month_high_shift=0.04), blocked_dirs=blocked_dirs)
    checks.append(dict(
        name="next_month_sensitivity",
        description="Post-announcement next-month return shift must flow directly into the spread",
        expected_delta=0.04,
        observed_delta=shifted - base,
        passed=math.isclose(shifted - base, 0.04, rel_tol=0.0, abs_tol=abs_tol),
    ))

    flipped = call_pure(fn, _synthetic_event_panel(sign=-1.0), blocked_dirs=blocked_dirs)
    checks.append(dict(
        name="sign_flip_antisymmetry",
        description="Negating the signal must negate the cross-sectional long-short spread",
        expected=-base,
        observed=flipped,
        passed=math.isclose(flipped, -base, rel_tol=0.0, abs_tol=abs_tol),
    ))

    # At year end only B and C have January returns. Drop the missing assets
    # before ranking the survivors. February contains deliberately large returns.
    year_end = _synthetic_event_panel(same_month_shock=0.50, announce_date="2020-12-10")
    dates = {"2020-04-30": "2020-11-30", "2020-05-31": "2020-12-31",
             "2020-06-30": "2021-01-31", "2020-07-31": "2021-02-28"}
    rows = []
    for row in year_end["returns"]:
        date = dates[row["month_end"]]
        if row["asset"] in ("A", "D") and date == "2021-01-31":
            continue
        ret = row["ret"]
        if date == "2021-02-28":
            ret = 0.50 if row["asset"] in ("A", "B") else -0.50
        rows.append(dict(row, month_end=date, ret=ret))
    year_end["returns"] = rows
    observed = call_pure(fn, year_end, blocked_dirs=blocked_dirs)
    checks.append(dict(
        name="exact_next_calendar_month_with_missing_returns",
        description="For December announcements drop assets missing January before sorting eligible signals; "
                    "the surviving January high-low spread is 0.03 - 0.01",
        expected=0.02, observed=observed,
        passed=math.isclose(observed, 0.02, rel_tol=0.0, abs_tol=abs_tol),
    ))
    return checks


def _synthetic_calendar_panel(jan_small_ret=0.10, feb_small_ret=0.0):
    """Complete two-year monthly panel separating December formation from January realization."""
    month_ends = [
        f"{year}-{month:02d}-{day:02d}"
        for year in (2020, 2021, 2022)
        for month, day in (
            (1, 31), (2, 28), (3, 31), (4, 30), (5, 31), (6, 30),
            (7, 31), (8, 31), (9, 30), (10, 31), (11, 30), (12, 31),
        )
    ]
    rows = []
    for month_end in month_ends:
        month = int(month_end[5:7])
        for asset, mktcap in (("S1", 10.0), ("S2", 20.0), ("L1", 1000.0), ("L2", 2000.0)):
            if mktcap < 100.0:
                ret = jan_small_ret if month == 1 else (feb_small_ret if month == 2 else 0.0)
            else:
                ret = 0.0
            rows.append(dict(asset=asset, month_end=month_end, mktcap=mktcap, ret=ret))
    return rows


def _run_calendar_realization_timing(fn, abs_tol, blocked_dirs=()):
    jan_obs = call_pure(fn, _synthetic_calendar_panel(jan_small_ret=0.10, feb_small_ret=0.0),
                        blocked_dirs=blocked_dirs)
    feb_obs = call_pure(fn, _synthetic_calendar_panel(jan_small_ret=0.0, feb_small_ret=0.10),
                        blocked_dirs=blocked_dirs)
    return [
        dict(
            name="january_realization_alignment",
            description="Positive control: +0.10 small-stock return realized in January (formed in December) must yield +0.10",
            expected=0.10,
            observed=jan_obs,
            passed=math.isclose(jan_obs, 0.10, rel_tol=0.0, abs_tol=abs_tol),
        ),
        dict(
            name="february_placebo_separation",
            description="Placebo control: +0.10 small-stock return realized in February (formed in January) must not count as January",
            expected_negative=True,
            observed=feb_obs,
            passed=feb_obs < 0.0,
        ),
    ]


def _verify_estimator(candidate_path, tests_path, suite, abs_tol, require_variation):
    if not math.isfinite(abs_tol) or abs_tol < 0:
        raise VerificationError("Absolute tolerance must be finite and nonnegative")
    if suite not in SUITES:
        raise VerificationError(f"Unknown verification suite: {suite}")
    candidate_path = Path(candidate_path)
    tests_path = Path(tests_path)
    failures = []
    registered = []
    counterfactuals = []
    pure_execution = True

    cand_hash = sha256_file(candidate_path) if candidate_path.is_file() else None
    tests_hash = sha256_file(tests_path) if tests_path.is_file() else None
    blocked_dirs = (candidate_path.resolve().parent, tests_path.resolve().parent)

    try:
        fn = load_candidate(candidate_path, blocked_dirs=blocked_dirs)
    except VerificationError as exc:
        if "Impure" in str(exc):
            pure_execution = False
        failures.append(f"candidate_load: {exc}")
        fn = None
    except Exception as exc:
        failures.append(f"candidate_load: {exc}")
        fn = None

    tests = []
    try:
        raw_tests = json.loads(tests_path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw_tests, list) or not raw_tests:
            raise VerificationError("tests.json must contain a non-empty list of test cases")
        tests = raw_tests
    except Exception as exc:
        failures.append(f"tests_load: {exc}")

    observed_values = []
    if fn is not None and tests:
        for idx, case in enumerate(tests):
            if not isinstance(case, dict) or "rows" not in case or "expected" not in case:
                failures.append(f"test[{idx}]: each entry must include 'rows' and 'expected'")
                registered.append(dict(index=idx, match=False, error="Missing 'rows' or 'expected'"))
                continue
            try:
                expected = _check_numeric(case["expected"], f"test[{idx}].expected")
                observed = call_pure(fn, case["rows"], blocked_dirs=blocked_dirs)
                match = math.isclose(observed, expected, rel_tol=0.0, abs_tol=abs_tol)
                observed_values.append(observed)
                registered.append(dict(
                    index=idx, expected=expected, observed=observed,
                    abs_error=abs(observed - expected), match=match,
                ))
                if not match:
                    failures.append(f"test[{idx}]: expected {expected}, observed {observed}")
            except VerificationError as exc:
                if "Impure" in str(exc):
                    pure_execution = False
                failures.append(f"test[{idx}]: {exc}")
                registered.append(dict(index=idx, match=False, error=str(exc)))
            except Exception as exc:
                failures.append(f"test[{idx}]: {type(exc).__name__}: {exc}")
                registered.append(dict(index=idx, match=False, error=f"{type(exc).__name__}: {exc}"))

        if require_variation and (len(observed_values) < 2
                                  or max(observed_values) - min(observed_values) <= abs_tol):
            failures.append("registered_tests: supply at least two discriminative inputs with different outputs")

    if fn is not None and suite != "general":
        try:
            if suite == "event_return_timing":
                counterfactuals = _run_event_return_timing(fn, abs_tol, blocked_dirs=blocked_dirs)
            elif suite == "calendar_realization_timing":
                counterfactuals = _run_calendar_realization_timing(fn, abs_tol, blocked_dirs=blocked_dirs)
            elif suite == "cross_sectional_panel_timing":
                counterfactuals = _run_cross_sectional_panel_timing(fn, abs_tol, blocked_dirs=blocked_dirs)
            for check in counterfactuals:
                if not check["passed"]:
                    failures.append(f"counterfactual[{check['name']}]: failed ({check['description']})")
        except VerificationError as exc:
            if "Impure" in str(exc):
                pure_execution = False
            failures.append(f"counterfactual[{suite}]: {exc}")
        except Exception as exc:
            failures.append(f"counterfactual[{suite}]: {type(exc).__name__}: {exc}")

    evidence = dict(
        schema_version=1,
        candidate_sha256=cand_hash,
        tests_sha256=tests_hash,
        suite=suite,
        pure_execution=pure_execution,
        registered_tests=registered,
        counterfactuals=counterfactuals,
        verified=bool(registered) and not failures,
        failures=failures,
    )
    return evidence, fn


def _synthetic_cross_sectional_panel(neg_price_h1=False, gap_h1_ret=None,
                                     terminal_signal_shock=0.0, sign=1.0):
    """Minimal monthly equity panel testing CRSP sign handling, calendar gaps, and causal sorting."""
    specs = [
        ("H1", 10.0, 300.0, 2.0 * sign, 0.10),
        ("H2", 10.0, 100.0, 1.0 * sign, 0.02),
        ("L1", 10.0, 300.0, -1.0 * sign, 0.00),
        ("L2", 10.0, 100.0, -2.0 * sign, 0.00),
    ]
    rows = []
    for asset, prc, shrout, sig, ret_feb in specs:
        p_jan = -prc if (neg_price_h1 and asset == "H1") else prc
        rows.append(dict(
            asset=asset, month_end="2020-01-31", prc=p_jan, shrout=shrout,
            mktcap=p_jan * shrout, signal=sig, ret=0.01,
        ))
        if gap_h1_ret is not None and asset in ("H1", "L1"):
            rows.append(dict(
                asset=asset, month_end="2020-04-30", prc=prc, shrout=shrout,
                mktcap=prc * shrout, signal=sig + terminal_signal_shock,
                ret=gap_h1_ret if asset == "H1" else 0.0,
            ))
        else:
            rows.append(dict(
                asset=asset, month_end="2020-02-29", prc=prc, shrout=shrout,
                mktcap=prc * shrout, signal=sig + terminal_signal_shock, ret=ret_feb,
            ))
    return rows


def _run_cross_sectional_panel_timing(fn, abs_tol, blocked_dirs=()):
    base = call_pure(fn, _synthetic_cross_sectional_panel(), blocked_dirs=blocked_dirs)
    neg_prc = call_pure(fn, _synthetic_cross_sectional_panel(neg_price_h1=True), blocked_dirs=blocked_dirs)
    gap_hi = call_pure(fn, _synthetic_cross_sectional_panel(gap_h1_ret=0.90), blocked_dirs=blocked_dirs)
    gap_lo = call_pure(fn, _synthetic_cross_sectional_panel(gap_h1_ret=-0.50), blocked_dirs=blocked_dirs)
    fut_shock = call_pure(fn, _synthetic_cross_sectional_panel(terminal_signal_shock=100.0), blocked_dirs=blocked_dirs)
    flipped = call_pure(fn, _synthetic_cross_sectional_panel(sign=-1.0), blocked_dirs=blocked_dirs)
    return [
        dict(
            name="negative_price_sign_invariance",
            description="Negative bid-ask midpoint prc/mktcap must use |prc|*shrout rather than dropping or negative weighting",
            expected_delta=0.0,
            observed_delta=neg_prc - base,
            passed=math.isclose(neg_prc, base, rel_tol=0.0, abs_tol=abs_tol),
        ),
        dict(
            name="calendar_gap_exclusion",
            description="A missing month followed by a return 3 months later must not be shifted into t+1",
            expected_delta=0.0,
            observed_delta=gap_hi - gap_lo,
            passed=math.isclose(gap_hi, gap_lo, rel_tol=0.0, abs_tol=abs_tol),
        ),
        dict(
            name="future_signal_isolation",
            description="Shocking terminal-month signals must not leak backward into prior-month breakpoints or returns",
            expected_delta=0.0,
            observed_delta=fut_shock - base,
            passed=math.isclose(fut_shock, base, rel_tol=0.0, abs_tol=abs_tol),
        ),
        dict(
            name="sign_flip_antisymmetry",
            description="Negating cross-sectional signals must negate the value-weighted long-short spread",
            expected=-base,
            observed=flipped,
            passed=math.isclose(flipped, -base, rel_tol=0.0, abs_tol=abs_tol),
        ),
    ]


def verify_candidate(candidate_path, tests_path, suite="general", evidence_path=None,
                     abs_tol=1e-9, require_variation=True):
    """Verify a candidate estimator against registered synthetic tests and counterfactual invariants."""
    evidence, _ = _verify_estimator(candidate_path, tests_path, suite, abs_tol, require_variation)
    if evidence_path is not None:
        out = Path(evidence_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, indent=2, allow_nan=False), encoding="utf8")
    return evidence


def verify_delivery(candidate, tests, panel, result, suite, abs_tol=1e-9):
    """Replay an estimator on the supplied report panel. Run inside the research container."""
    receipt = dict(schema_version=1, verified=False, review="needs_revision",
                   decision=None, submitted_value=None, recomputed_value=None, verified_value=None,
                   panel_sha256=None, result_sha256=None, verification=None, feedback=[])
    feedback = receipt["feedback"]
    try:
        raw = Path(result).read_bytes()
        receipt["result_sha256"] = hashlib.sha256(raw).hexdigest()
        submission = json.loads(raw)
        if not isinstance(submission, dict):
            raise VerificationError("Expected an object with value and decision")
        decision = submission.get("decision")
        receipt["decision"] = decision if isinstance(decision, str) else None
        receipt["submitted_value"] = _check_numeric(submission.get("value"), "result.value")
        if decision not in ("positive", "negative", "flat"):
            raise VerificationError("result.decision must be positive, negative or flat")
    except (OSError, ValueError, OverflowError) as exc:
        feedback.append(f"result: {exc}")

    try:
        evidence, fn = _verify_estimator(candidate, tests, suite, abs_tol, True)
        receipt["verification"] = evidence
        if not evidence["verified"]:
            feedback.extend(evidence["failures"])
            return receipt
        if len(evidence["registered_tests"]) < 2:
            feedback.append("Register at least two synthetic panels with distinct predicted outputs")
            return receipt

        raw = Path(panel).read_bytes()
        receipt["panel_sha256"] = hashlib.sha256(raw).hexdigest()
        panel_rows = json.loads(raw)
        blocked = tuple(Path(path).resolve().parent for path in (candidate, tests, panel, result))
        observed = call_pure(fn, panel_rows, blocked_dirs=blocked)
        receipt["recomputed_value"] = observed
    except Exception as exc:
        feedback.append(f"replay: {type(exc).__name__}: {exc}")
        return receipt

    value = receipt["submitted_value"]
    if value is not None and not math.isclose(value, observed, rel_tol=0, abs_tol=abs_tol):
        feedback.append(f"result.value {value} differs from the panel replay {observed}")
    direction = "positive" if observed > 0 else "negative" if observed < 0 else "flat"
    if receipt["decision"] != direction:
        feedback.append(f"result.decision differs from the panel replay direction {direction}")
    if not feedback:
        receipt.update(verified=True, review="verified", verified_value=observed)
    return receipt


def check_mutation_discrimination(tests_path, reference_fn, mutant_fns, abs_tol=1e-9):
    """Verify that registered tests accept the reference estimator and reject every mutant."""
    tests = json.loads(Path(tests_path).read_text(encoding="utf-8-sig"))
    if not isinstance(tests, list) or not tests:
        raise VerificationError("tests.json must contain a non-empty list of test cases")

    def passes(fn):
        for case in tests:
            expected = _check_numeric(case["expected"])
            try:
                observed = call_pure(fn, case["rows"])
            except Exception:
                return False
            if not math.isclose(observed, expected, rel_tol=0.0, abs_tol=abs_tol):
                return False
        return True

    ref_ok = passes(reference_fn)
    mutants = [passes(m) for m in mutant_fns]
    return dict(
        tests=len(tests),
        reference_pass=ref_ok,
        mutant_passes=mutants,
        discriminates=ref_ok and not any(mutants),
    )


def ground_verdict(verdict, evidence, candidate_path=None):
    """Downgrade an unverified acceptance to inconclusive and enforce artifact hash binding."""
    decision = verdict.get("decision", "inconclusive") if isinstance(verdict, dict) else "inconclusive"
    reasons = []
    if not isinstance(evidence, dict) or not evidence.get("verified"):
        reasons.append("Evidence did not pass executable verification")
    if candidate_path is not None:
        current_hash = sha256_file(candidate_path) if Path(candidate_path).is_file() else None
        if not evidence or current_hash != evidence.get("candidate_sha256"):
            reasons.append("Candidate source changed after verification")
    if reasons and decision == "accept":
        return dict(decision="inconclusive", verified=False, reasons=reasons)
    return dict(decision=decision, verified=not reasons, reasons=reasons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    delivery = sys.argv[1:2] == ["delivery"]
    if delivery:
        parser.prog += " delivery"
    parser.add_argument("candidate", type=Path, help="Path to candidate.py exposing estimate(rows)")
    parser.add_argument("tests", type=Path, help="Path to tests.json with synthetic inputs and predictions")
    if delivery:
        parser.add_argument("panel", type=Path, help="Actual report input as a record list or named tables")
        parser.add_argument("result", type=Path, help="Submitted JSON object with value and directional decision")
    parser.add_argument("--suite", choices=SUITES, default="general", required=delivery)
    parser.add_argument("--out", type=Path, help="Write the verification evidence or delivery receipt")
    parser.add_argument("--tol", type=float, default=1e-9)
    args = parser.parse_args(sys.argv[2:] if delivery else sys.argv[1:])
    if delivery:
        evidence = verify_delivery(args.candidate, args.tests, args.panel, args.result, args.suite, args.tol)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(evidence, indent=2, allow_nan=False), encoding="utf8")
    else:
        evidence = verify_candidate(args.candidate, args.tests, suite=args.suite,
                                    evidence_path=args.out, abs_tol=args.tol)
    print(json.dumps(evidence, indent=2, ensure_ascii=False))
    sys.exit(0 if evidence["verified"] else 1)


if __name__ == "__main__":
    main()
