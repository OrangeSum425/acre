"""Publish scoped empirical results to an opt-in local knowledge ledger."""
from hashlib import sha256
import json

from acre.knowledge.memory import ledger


def record_experiment(path, region, results):
    topic = "acre:five-session-reversal"
    registration = dict(id=topic, hypothesis=topic, kind="register", proposer="ACRE example",
                        mechanism="Recent losers may rebound", target="Next-session intraday return",
                        falsifier="A persistent positive ranking is absent in a new sample")
    signature = sha256(json.dumps(results, sort_keys=True).encode()).hexdigest()
    key = f"{topic}:{region}:{signature}"
    evidence = dict(kind="evidence", id=key, hypothesis=topic, scope="implementation", subject=region,
                    source="acre:daily-bars", finding="Chronological reversal factor evaluation",
                    measurements=results)
    assessment = dict(kind="assessment", id=key+":assessment", hypothesis=topic,
                      scope="implementation", subject=region, evidence=key, state="inconclusive",
                      reason="A fixed convenience universe cannot establish a general market mechanism.")
    finding = dict(kind="finding", id=key+":finding", hypothesis=topic, assessment=assessment["id"],
                   prior="Untested on this snapshot", updated="Observed split metrics recorded",
                   unchanged="Market-wide validity remains open",
                   next_decision="Check a time-appropriate independent universe before drawing a conclusion.")
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger(path, [registration, evidence, assessment, finding])
