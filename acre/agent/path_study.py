"""Development diagnostics for the first frozen US research contract."""
import json

import numpy as np
import pandas as pd

from .lifecycle import event


def advance(db, opened, root, limit):
    card, contract, state = opened
    if state != "active" or card != "us-decline-path-001":
        return dict(card=card,state=state,message="Awaiting a compatible research action")
    prior = {r[0] for r in db.execute("SELECT text FROM research_events WHERE card=? AND kind='diagnostic'",(card,))}
    # Only inspect the existing development partition. No forward labels are needed here.
    source = root/"US"
    report = json.loads((source/"report.json").read_text(encoding="utf8"))
    research = next(row for row in report["results"] if row["split"]=="research")
    bars = pd.read_csv(source/"bars.csv",usecols=["date","asset","close"])
    prices = bars.pivot(index="date",columns="asset",values="close").sort_index().loc[research["start"]:research["end"]]
    daily = prices.pct_change(fill_method=None)
    falling = prices.pct_change(5,fill_method=None)<0
    slope = daily.rolling(5).apply(lambda r: np.dot(r,[-2,-1,0,1,2])/10,raw=True)
    count = falling.sum(axis=1)
    steps = {
        "cross_section_capacity": dict(assets=len(prices.columns),max_decliners=int(count.max()),
                                       days_with_at_least_30_decliners=int((count>=30).sum())),
        "path_measurement": dict(eligible=int((falling & slope.notna()).sum().sum()),
                                 final_day_rebounds=int((falling & (daily>0)).sum().sum()))
    }
    completed = []
    for name, result in steps.items():
        text = json.dumps(dict(method=name,development_end=research["end"],result=result),sort_keys=True)
        if text not in prior and len(completed)<limit:
            event(db,card,"diagnostic",text,"ACRE development runner")
            completed.append(name)
    return dict(card=card,state=state,completed=completed,model_calls=0,
                next_requirement="Register independent data and validation inputs before confirmation")
