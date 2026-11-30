"""Persistent scope for a research campaign. Run with python -m acre.agent.lifecycle."""
import argparse
import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path

OUTCOMES = ("supported", "contradicted", "inconclusive", "invalid_design")
FROZEN = ("question", "estimand", "criteria", "validation", "limits")
ROA_CHANGE = "operating_roa_change_3y_pp_v1"


def operating_roa_change(inputs):
    rates = []
    for year in ("base", "year3"):
        period = inputs[year]
        profit, opening, ending = (period[k] for k in ("operating_income", "opening_assets", "closing_assets"))
        if any(type(x) not in (int, float) or not math.isfinite(x) for x in (profit, opening, ending)):
            raise ValueError("Finite numeric inputs required")
        if min(opening, ending) <= 0:
            raise ValueError("Assets must be positive")
        rates.append(profit / (opening / 2 + ending / 2))
    result = 100 * (rates[1] - rates[0])
    if not math.isfinite(result):
        raise ValueError("Nonfinite measurement")
    return result
SCHEMA = """
CREATE TABLE IF NOT EXISTS research_cards (
    id TEXT PRIMARY KEY, contract TEXT NOT NULL, state TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_card ON research_cards ((1))
WHERE state IN ('active','paused');
CREATE TABLE IF NOT EXISTS research_events (
    seq INTEGER PRIMARY KEY, card TEXT NOT NULL, kind TEXT NOT NULL,
    text TEXT NOT NULL, source TEXT NOT NULL, tokens INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS unique_branch ON research_events(card,text)
WHERE kind='branch';
"""


def current(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='research_cards'").fetchone():
        return None
    return db.execute("SELECT id,contract,state FROM research_cards WHERE state IN ('active','paused')").fetchone()


def event(db, card, kind, text, source, tokens=0):
    if not text.strip() or not source.strip() or tokens < 0:
        raise ValueError("A reason, source and nonnegative token count are required")
    db.execute("INSERT INTO research_events(card,kind,text,source,tokens) VALUES(?,?,?,?,?)",
               (card, kind, text, source, tokens))


class ResearchSession:
    """Bind host-side evidence and report submissions to one isolated session."""

    def __init__(self, path, card, question):
        self.db = sqlite3.connect(path)
        self.card = card
        try:
            self.db.executescript(SCHEMA)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                existing = self.db.execute("SELECT contract FROM research_cards WHERE id=?", (card,)).fetchone()
                if existing:
                    if json.loads(existing[0])["question"] != question:
                        raise ValueError("Session question differs from frozen card")
                else:
                    contract = dict(question=question, estimand=question,
                                    criteria="Submit reproducible evidence and its limits",
                                    validation="Independent review pending",
                                    limits="Scope specified by the research question")
                    self.db.execute("INSERT INTO research_cards VALUES(?,?,'active')",
                                    (card, json.dumps(contract, ensure_ascii=False)))
        except Exception:
            self.db.close()
            raise

    def record(self, gap=None, report=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for kind, value in (("evidence_gap", gap), ("submitted_report", report)):
                if value is None:
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("Evidence and report text must be nonempty")
                previous = self.db.execute(
                    "SELECT 1 FROM research_events WHERE card=? AND kind=? AND text=?",
                    (self.card, kind, value.strip())).fetchone()
                if not previous:
                    event(self.db, self.card, kind, value.strip(), "agent")


def apply(db, args):
    opened = current(db)
    if args.command == "init":
        spec = json.loads(args.file.read_text(encoding="utf-8-sig"))
        contract = {k: spec[k] for k in FROZEN}
        if not all(isinstance(v,str) and v.strip() for v in contract.values()):
            raise ValueError("Incomplete research contract")
        if "formula" in spec:
            if spec["formula"] != ROA_CHANGE:
                raise ValueError("Unknown frozen formula")
            contract["formula"] = spec["formula"]
        body = json.dumps(contract,ensure_ascii=False)
        previous = db.execute("SELECT contract FROM research_cards WHERE id=?", (spec["id"],)).fetchone()
        if previous:
            if previous[0] != body:
                raise ValueError("Frozen card already exists with different terms")
            return spec["id"]
        if opened:
            raise ValueError("Close the current card before opening another")
        db.execute("INSERT INTO research_cards VALUES(?,?,'active')", (spec["id"],body))
        for idea in spec.get("branches", []):
            event(db,spec["id"],"branch",idea,"researcher")
        return spec["id"]
    if args.command == "show":
        row = db.execute("SELECT id,contract,state FROM research_cards WHERE id=?", (args.card,)).fetchone() if args.card else opened
        if not row:
            raise ValueError("No matching card")
        records = [dict(zip(("seq","kind","text","source","tokens"),r)) for r in db.execute(
            "SELECT seq,kind,text,source,tokens FROM research_events WHERE card=? ORDER BY seq",(row[0],))]
        return dict(id=row[0],state=row[2],contract=json.loads(row[1]),
                    active_memory=[r for r in records if r["kind"]!="branch"],
                    backlog=[r for r in records if r["kind"]=="branch"])
    if not opened or args.card != opened[0]:
        raise ValueError("This is not the current research card")
    card, _, state = opened
    kind = args.command
    formula = json.loads(opened[1]).get("formula")
    if kind == "measure":
        if state != "active" or formula != ROA_CHANGE:
            raise ValueError("Active card with frozen executable formula required")
        inputs = json.loads(args.file.read_text(encoding="utf-8-sig"))
        record = dict(formula=formula, inputs=inputs, value=operating_roa_change(inputs), unit="pp")
        event(db, card, "measurement", json.dumps(record, allow_nan=False), args.source)
        return record
    if kind == "branch" and db.execute("SELECT 1 FROM research_events WHERE card=? AND kind='branch' AND text=?",
                                        (card,args.text)).fetchone():
        return card
    if kind == "validation":
        if state != "active" or db.execute("SELECT 1 FROM research_events WHERE card=? AND kind='validation'",(card,)).fetchone():
            raise ValueError("Validation registration is allowed once on an active card")
        manifest = json.loads(args.text)
        required = ("universe","membership_rule","data_version","start","end","missing_exit_rule")
        if not all(manifest.get(key) for key in required) or manifest["start"] > manifest["end"]:
            raise ValueError("Incomplete independent validation manifest")
    if kind == "diagnostic" and state != "active":
        raise ValueError("Paused pending design review")
    if kind == "defect":
        db.execute("UPDATE research_cards SET state='paused' WHERE id=?", (card,))
    if kind == "resume":
        if state != "paused":
            raise ValueError("Only paused research can resume")
        db.execute("UPDATE research_cards SET state='active' WHERE id=?", (card,))
    if kind == "close":
        if formula and args.outcome in ("supported", "contradicted") and not db.execute(
                "SELECT 1 FROM research_events WHERE card=? AND kind='measurement'", (card,)).fetchone():
            raise ValueError("Frozen formula measurement required")
        if not args.review.is_file() or not args.review.stat().st_size:
            raise ValueError("External evidence review file required")
        review = json.loads(args.review.read_text(encoding="utf-8-sig"))
        if (review.get("card") != card or review.get("outcome") != args.outcome
                or not review.get("evidence") or not review.get("reviewer")):
            raise ValueError("Review must specify matching card, outcome, reviewer and evidence")
        if args.outcome in ("supported","contradicted") and not review.get("independent_validation"):
            raise ValueError("Independent validation evidence required")
        if args.outcome in ("supported","contradicted") and not db.execute(
                "SELECT 1 FROM research_events WHERE card=? AND kind='validation'",(card,)).fetchone():
            raise ValueError("No registered independent sample")
        args.text = json.dumps(dict(reason=args.text,review=review),ensure_ascii=False)
        if state=="paused" and args.outcome!="invalid_design":
            raise ValueError("Resolve the design defect before drawing a conclusion")
        db.execute("UPDATE research_cards SET state=? WHERE id=?", (args.outcome,card))
        kind = args.outcome
    event(db,card,kind,args.text,args.source,args.tokens)
    return card


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=Path("runs/market"))
    sub = parser.add_subparsers(dest="command",required=True)
    sub.add_parser("init").add_argument("file",type=Path)
    sub.add_parser("show").add_argument("card",nargs="?")
    measurement = sub.add_parser("measure")
    measurement.add_argument("card")
    measurement.add_argument("file", type=Path)
    measurement.add_argument("--source", required=True)
    for name in ("branch","diagnostic","validation","defect","resume","close"):
        cmd = sub.add_parser(name)
        cmd.add_argument("card")
        if name=="close":
            cmd.add_argument("outcome",choices=OUTCOMES)
            cmd.add_argument("--review",type=Path,required=True)
        cmd.add_argument("text",help="Evidence reference, design defect, or future idea")
        cmd.add_argument("--source",required=True,help="Proposer or independent review reference")
        cmd.add_argument("--tokens",type=int,default=0)
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(args.out/"campaign.sqlite")) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        print(json.dumps(apply(db,args),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
