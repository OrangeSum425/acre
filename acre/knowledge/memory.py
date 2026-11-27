"""Append-only research history. Sequence numbers identify reproducible knowledge snapshots."""
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone


def required(record, *keys):
    for key in keys:
        if not isinstance(record.get(key), str) or not record[key].strip():
            raise ValueError(f"Missing text field: {key}")


def apply(history, event):
    required(event, "id", "hypothesis", "kind")
    if "known_at" in event:
        known = datetime.fromisoformat(event["known_at"])
        if known.tzinfo is None or known > datetime.now(timezone.utc):
            raise ValueError("known_at requires a non-future timestamp with timezone")
    topic = event["hypothesis"]
    related = [item for item in history if item["hypothesis"] == topic]
    kind = event["kind"]
    if kind == "register":
        required(event, "proposer", "mechanism", "target", "falsifier")
        if related:
            raise ValueError("Hypothesis already registered")
        return
    if not related:
        raise ValueError("Register hypothesis first")
    if kind == "exposure":
        required(event, "source", "domain", "start", "end", "purpose")
        start, end = (date.fromisoformat(event[k]) for k in ("start", "end"))
        if event["start"] != start.isoformat() or event["end"] != end.isoformat() or end < start:
            raise ValueError("Invalid exposure interval")
        if event["purpose"] not in ("development", "confirmation"):
            raise ValueError("Unknown exposure purpose")
        for prior in history:
            if prior["kind"] == "exposure":
                if prior["start"] <= end.isoformat() and prior["end"] >= start.isoformat() and event["purpose"] == "confirmation":
                    raise ValueError("Previously viewed outcomes overlap proposed confirmation")
    elif kind == "evidence":
        required(event, "source", "finding", "scope", "subject")
        if event["scope"] not in ("hypothesis", "implementation"):
            raise ValueError("Unknown evidence scope")
        if event["scope"] == "hypothesis" and event["subject"] != topic:
            raise ValueError("Hypothesis evidence subject mismatch")
    elif kind == "assessment":
        required(event, "state", "scope", "subject", "reason")
        if event["state"] not in ("blocked", "testing", "supported", "inconclusive", "contradicted"):
            raise ValueError("Unknown state")
        if not any(p["kind"] == "evidence" and p["id"] == event.get("evidence")
                   and (p["scope"], p["subject"]) == (event["scope"], event["subject"]) for p in related):
            raise ValueError("Assessment needs matching evidence from the same subject")
    elif kind == "finding":
        required(event, "prior", "updated", "unchanged", "next_decision", "assessment")
        if not any(p["kind"] == "assessment" and p["id"] == event["assessment"] for p in related):
            raise ValueError("A finding needs a recorded assessment for this hypothesis")
    elif kind == "decision":
        required(event, "action", "reason", "route")
        policy = {"inspect": "autonomous", "bounded_experiment": "autonomous",
                  "change_target": "researcher", "expand_budget": "researcher",
                  "abandon_direction": "researcher", "accept_conclusion": "researcher"}
        if event["action"] not in policy or policy[event["action"]] != event["route"]:
            raise ValueError("Decision is outside its autonomy level")
    else:
        raise ValueError("Unknown research event")


def ledger(path, events=(), as_of=None):
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE" if events else "BEGIN")
        db.execute(MEMORY_SCHEMA)
        history = []
        by_id = {}
        for seq, timestamp, body in db.execute("SELECT seq,recorded_at,body FROM research_memory ORDER BY seq"):
            if as_of is not None and seq > as_of:
                break
            event = json.loads(body)
            by_id[event["id"]] = event
            history.append(event)
        if as_of is not None and events:
            raise ValueError("Historical snapshots are read only")
        for event in events:
            if not isinstance(event, dict):
                raise ValueError("Expected event object")
            required(event, "id")
            if event["id"] in by_id:
                if by_id[event["id"]] != event:
                    raise ValueError("Event ID conflict")
                continue
            apply(history, event)
            db.execute("INSERT INTO research_memory(id,recorded_at,body) VALUES(?,?,?)",
                       (event["id"], datetime.now(timezone.utc).isoformat(), json.dumps(event, ensure_ascii=False)))
            history.append(event)
            by_id[event["id"]] = event
        rows = db.execute("SELECT seq,recorded_at,body FROM research_memory WHERE seq<=? ORDER BY seq",
                          (len(history),))
        return [dict(seq=seq, recorded_at=at, event=json.loads(body)) for seq, at, body in rows]


MEMORY_SCHEMA = "CREATE TABLE IF NOT EXISTS research_memory(seq INTEGER PRIMARY KEY, id TEXT UNIQUE, recorded_at TEXT, body TEXT)"
