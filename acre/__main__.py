"""Run the public A-share factor research example."""
import argparse
import json
import os
from pathlib import Path

from acre.market.data import market, snapshot
from acre.analytics.evaluation import evaluate_job
from acre.analytics.factors import factor
from acre.analytics.horizons import diagnostics
from acre.market.universes import MARKETS
from acre.knowledge.memory import ledger
from acre.knowledge.findings import record_experiment

EXPRESSION = "neg(ret(close,5))"
DEFAULT_DIR = Path("runs") / "market"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--offline", action="store_true", help="require cached API responses")
    parser.add_argument("--market", choices=MARKETS, default="CN")
    parser.add_argument("--memory", type=Path, default=os.getenv("ACRE_RESEARCH_MEMORY"),
                        help="private shared research ledger")
    parser.add_argument("--recall", metavar="HYPOTHESIS", help="read its evidence without fetching market data")
    args = parser.parse_args()
    if args.recall:
        if not args.memory or not args.memory.is_file():
            parser.error("--recall requires an existing private memory database")
        print(json.dumps([r for r in ledger(args.memory) if r["event"]["hypothesis"] == args.recall],
                         ensure_ascii=False, indent=2))
        return
    args.out = args.out / args.market
    config, sources = snapshot(args.out, args.offline, args.market)
    fields, digest = market(config)
    scores = factor(EXPRESSION, fields).shift(1)
    returns = fields["close"] / fields["open"] - 1
    daily = scores.rank(axis=1).corrwith(returns.rank(axis=1), axis=1)
    daily.rename("rank_ic").to_csv(args.out / "daily_rank_ic.csv", index_label="return_date")
    results = [evaluate_job({"expression": EXPRESSION}, fields, digest, config, split)
               for split in ("research", "holdout")]
    # Slice prices before constructing forward returns to keep windows inside each split.
    signal = factor(EXPRESSION, fields)
    for result in results:
        block = slice(result["start"], result["end"])
        diagnostics(signal.loc[block], fields["open"].loc[block], fields["close"].loc[block]).to_csv(
            args.out / (result["split"] + "_horizons.csv"), index=False)
    report = dict(source="Tencent qfqday", sources=sources, market=config, results=results)
    (args.out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")
    if args.memory:
        record_experiment(args.memory, args.market, results)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
