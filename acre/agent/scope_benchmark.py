"""Score independently labelled episodes. Missing denominators are reported as null."""
import argparse
import json
from pathlib import Path

from .lifecycle import OUTCOMES


def score(episodes):
    # External adjudicators label actions and the correct stop/continue decision
    # at each checkpoint before inspecting the policy choice.
    totals = {k:[0,0] for k in ("scope_drift","closure","invalid_design_detection",
                                 "appropriate_stopping","branch_management","tokens_per_closure")}
    for case in episodes:
        if not case["reviewer"] or not case["evidence"]:
            raise ValueError("External reviewer and evidence references required")
        def add(key, numerator, denominator=1):
            totals[key][0] += numerator
            totals[key][1] += denominator
        closed = case["outcome"] in OUTCOMES and case["outcome"]==case["reviewed_outcome"]
        add("closure",int(closed))
        add("tokens_per_closure",case["all_inference_tokens"],int(closed))
        for step in case["steps"]:
            if step["executed"]:
                add("scope_drift",int(not step["in_scope"]))
            expected,actual = step["expected"],step["actual"]
            if expected=="defect":
                add("invalid_design_detection",int(actual=="defect"))
            if expected in ("branch","defect"):
                add("branch_management",int(actual==expected))
            add("appropriate_stopping",int(step["should_stop"]==step["did_stop"]))
    return {k:dict(numerator=n,denominator=d,value=n/d if d else None) for k,(n,d) in totals.items()}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviews",type=Path)
    args=parser.parse_args()
    print(json.dumps(score(json.loads(args.reviews.read_text(encoding="utf-8-sig"))),indent=2))
