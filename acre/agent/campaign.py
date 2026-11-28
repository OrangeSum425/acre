"""Run and resume finite development-only research campaigns."""
import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import os
from pathlib import Path
from time import perf_counter

from acre.market.data import market, snapshot
from acre.analytics.evaluation import evaluate_job
from acre.market.universes import MARKETS
from .policy import next_action
from .lifecycle import current
from .path_study import advance
from acre.knowledge.memory import ledger


FACTORS = ["neg(ret(close,5))", "ret(close,20)", "neg(std(ret(close,1),10))",
           "div(volume,mean(volume,20))"]


def campaign(root, region, model, limit, offline, memory=None, reuse=False):
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root/"campaign.sqlite")) as scope_db, scope_db:
        scope_db.execute("BEGIN IMMEDIATE")
        opened = current(scope_db)
        if opened:
            return advance(scope_db, opened, root, limit)
        managed = scope_db.execute("SELECT 1 FROM sqlite_master WHERE name='research_cards'").fetchone()
        if managed and scope_db.execute("SELECT 1 FROM research_cards LIMIT 1").fetchone():
            return dict(state="idle", message="Awaiting a new research card")
    if reuse and not memory:
        raise ValueError("Evidence reuse requires a private memory path")
    config, _ = snapshot(root / region, offline, region)
    fields, digest = market(config)
    design = dict(region=region, model=model, data=digest, factors=FACTORS, version=1,
                  train_fraction=config["train_fraction"], cost_bps=config["cost_bps"])
    if reuse:
        design["reuse"] = True
        design["memory_path"] = str(memory.resolve())
    key = hashlib.sha256(json.dumps(design, sort_keys=True).encode()).hexdigest()
    with closing(sqlite3.connect(root/"campaign.sqlite", timeout=5)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS steps(run TEXT, step INTEGER, body TEXT, PRIMARY KEY(run,step))")
        skipped = set()
        if reuse:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS initial_memory(run TEXT PRIMARY KEY, body TEXT)")
                frozen = db.execute("SELECT body FROM initial_memory WHERE run=?", (key,)).fetchone()
                if frozen:
                    prior = json.loads(frozen[0])
                else:
                    prior = {}
                    for item in ledger(memory) if memory.exists() else []:
                        event = item["event"]
                        measurements = event.get("measurements", [])
                        for m in measurements if isinstance(measurements,list) else [measurements]:
                            if (isinstance(m,dict) and event.get("subject")==region and m.get("split")=="research"
                                and m.get("data_sha256")==digest and m.get("cost_bps")==config["cost_bps"]
                                and m.get("end")==str(fields["close"].index[int(len(fields["close"])*config["train_fraction"])-1].date())
                                and m.get("expression") in FACTORS):
                                prior[m["expression"]] = event["id"]
                    db.execute("INSERT INTO initial_memory VALUES(?,?)",(key,json.dumps(prior)))
                skipped = set(prior)
        while True:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if current(db):
                    raise ValueError("A research card was activated. Restart under its scope.")
                history = [json.loads(row[0]) for row in db.execute(
                    "SELECT body FROM steps WHERE run=? ORDER BY step",(key,))]
                if history and history[-1]["state"] != "done":
                    break
                remaining = [action for action in FACTORS if action not in skipped and not any(r.get("action")==action for r in history)]
                if not remaining or len(history)>=limit:
                    break
                step = len(history)
                # Persist the reservation before the network call. A lost response is never retried implicitly.
                db.execute("INSERT INTO steps VALUES(?,?,?)",(key,step,json.dumps({"state":"reserved"})))
            started = perf_counter()
            receipt = {"state":"unresolved","model":model,"model_calls":int(bool(model))}
            try:
                observations = [dict(action=r["action"], rank_ic=r["metrics"]["rank_ic"],
                                     sharpe=r["metrics"]["sharpe"]) for r in history]
                answer, reason, usage = next_action(remaining, observations, model)
                receipt.update(raw_answer=answer, usage=usage, response_id=reason if model else None)
                if model:
                    proposal = json.loads(answer)
                    action, reason = proposal["action"], proposal["reason"]
                else:
                    action = answer
                if action not in [*remaining, "stop"] or not isinstance(reason,str):
                    raise ValueError("Invalid research decision")
                receipt.update(action=action, reason=reason)
                if action != "stop":
                    receipt["metrics"] = evaluate_job({"expression":action},fields,digest,config,"research")
                receipt["state"] = "stop" if action=="stop" else "done"
            finally:
                receipt["seconds"] = perf_counter()-started
                with db:
                    db.execute("UPDATE steps SET body=? WHERE run=? AND step=?",
                               (json.dumps(receipt,allow_nan=False),key,step))
        if memory:
            memory.parent.mkdir(parents=True, exist_ok=True)
            topic = "acre:factor-comparison"
            events = [dict(kind="register", id=topic, hypothesis=topic, proposer="ACRE policy",
                           mechanism="Compare recent price, risk and volume as rival predictors",
                           target="Next-session intraday return", falsifier="No consistent association on independent data")]
            for record in history:
                if record["state"] != "done":
                    continue
                events.append(dict(id=f"{topic}:{key}:{record['action']}", hypothesis=topic, kind="evidence",
                                   source="acre:campaign:"+key, scope="implementation", subject=region,
                                   finding=record["reason"], measurements=record["metrics"], model=model,
                                   usage=record["usage"]))
            ledger(memory, events)
        return dict(design=design,steps=history,reused=sorted(skipped))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=Path("runs/market"))
    p.add_argument("--market", choices=MARKETS, default="CN")
    p.add_argument("--memory", type=Path, default=os.getenv("ACRE_RESEARCH_MEMORY"))
    p.add_argument("--reuse-evidence", action="store_true", help="skip completed matching development experiments")
    p.add_argument("--model", help="Responses-compatible model; omit for fixed-grid baseline")
    p.add_argument("--budget", type=int, default=4, choices=range(1,5))
    p.add_argument("--offline", action="store_true", help="require local market data")
    a = p.parse_args()
    print(json.dumps(campaign(a.out,a.market,a.model,a.budget,a.offline,a.memory,a.reuse_evidence),indent=2))
