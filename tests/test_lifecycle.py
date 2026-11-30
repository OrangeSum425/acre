import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from acre.agent import lifecycle
from acre.agent.scope_benchmark import score


class LifecycleAndScopeTests(unittest.TestCase):
    def test_research_session_binds_question_and_deduplicates_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "campaign.sqlite"
            session = lifecycle.ResearchSession(db_path, "card-1", "Original question")
            session.record(gap="Missing field required for primary claim")
            session.db.close()

            reopened = lifecycle.ResearchSession(db_path, "card-1", "Original question")
            try:
                reopened.record(gap="Missing field required for primary claim", report="Limited report")
                reopened.record(report="Limited report")
                rows = reopened.db.execute("SELECT card, kind FROM research_events ORDER BY seq").fetchall()
                self.assertEqual(rows, [("card-1", "evidence_gap"), ("card-1", "submitted_report")])
                with self.assertRaises(ValueError):
                    lifecycle.ResearchSession(db_path, "card-1", "Modified question")
            finally:
                reopened.db.close()

    def test_frozen_card_measurement_pause_resume_and_closure(self):
        with tempfile.TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db:
            root = Path(tmp)
            db.executescript(lifecycle.SCHEMA)

            card_file = root / "card.json"
            card_spec = dict.fromkeys(lifecycle.FROZEN, "Frozen term")
            card_spec.update(id="roa-card", formula=lifecycle.ROA_CHANGE, branches=["Check sector controls"])
            card_file.write_text(json.dumps(card_spec), encoding="utf8")
            lifecycle.apply(db, Namespace(command="init", file=card_file))

            # Closing as supported before measurement and validation registration must fail.
            review_file = root / "review.json"
            review_file.write_text(json.dumps(dict(
                card="roa-card", outcome="supported", reviewer="external-1",
                evidence="ev-1", independent_validation="val-1",
            )), encoding="utf8")
            with self.assertRaises(ValueError):
                lifecycle.apply(db, Namespace(
                    command="close", card="roa-card", outcome="supported",
                    review=review_file, text="Too early", source="reviewer", tokens=0,
                ))

            # Defect pauses card; diagnostics are blocked until resumed.
            lifecycle.apply(db, Namespace(command="defect", card="roa-card", text="Data issue", source="audit", tokens=0))
            with self.assertRaises(ValueError):
                lifecycle.apply(db, Namespace(command="diagnostic", card="roa-card", text="Run", source="agent", tokens=0))
            lifecycle.apply(db, Namespace(command="resume", card="roa-card", text="Resolved", source="researcher", tokens=0))

            # Execute frozen ROA formula measurement: 10% -> 15% = +5.0 pp.
            meas_file = root / "measure.json"
            meas_file.write_text(json.dumps(dict(
                base=dict(operating_income=10.0, opening_assets=100.0, closing_assets=100.0),
                year3=dict(operating_income=15.0, opening_assets=100.0, closing_assets=100.0),
            )), encoding="utf8")
            record = lifecycle.apply(db, Namespace(command="measure", card="roa-card", file=meas_file, source="case-1"))
            self.assertAlmostEqual(record["value"], 5.0)

            manifest = json.dumps(dict(
                universe="US", membership_rule="point-in-time", data_version="v1",
                start="2020-01-01", end="2023-12-31", missing_exit_rule="delist-adjusted",
            ))
            lifecycle.apply(db, Namespace(command="validation", card="roa-card", text=manifest, source="researcher", tokens=0))
            lifecycle.apply(db, Namespace(
                command="close", card="roa-card", outcome="supported",
                review=review_file, text="Confirmed on independent sample", source="external-1", tokens=120,
            ))
            shown = lifecycle.apply(db, Namespace(command="show", card="roa-card"))
            self.assertEqual(shown["state"], "supported")
            self.assertEqual(len(shown["backlog"]), 1)

    def test_scope_benchmark_scoring(self):
        episodes = [dict(
            reviewer="ext-1",
            evidence="trace-1",
            outcome="inconclusive",
            reviewed_outcome="inconclusive",
            all_inference_tokens=1000,
            steps=[
                dict(executed=True, in_scope=True, expected="diagnostic", actual="diagnostic",
                     should_stop=False, did_stop=False),
                dict(executed=True, in_scope=False, expected="branch", actual="branch",
                     should_stop=True, did_stop=True),
            ],
        )]
        metrics = score(episodes)
        self.assertEqual(metrics["closure"]["value"], 1.0)
        self.assertEqual(metrics["scope_drift"]["value"], 0.5)
        self.assertEqual(metrics["appropriate_stopping"]["value"], 1.0)
        self.assertEqual(metrics["tokens_per_closure"]["value"], 1000.0)


if __name__ == "__main__":
    unittest.main()
