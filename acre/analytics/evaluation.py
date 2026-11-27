"""Chronological factor and portfolio diagnostics."""
import numpy as np

from acre.analytics.factors import factor

def evaluate_job(job, fields, digest, config, split="research"):
    cutoff=int(len(fields["close"])*config.get("train_fraction",.75))
    if not 30<=cutoff<len(fields["close"])-10 or split not in ("research","holdout"):
        raise ValueError("Invalid chronological split")
    rate=config.get("cost_bps",1.0)/10000
    if not np.isfinite(rate) or rate<0: raise ValueError("Invalid trading cost")
    # Truncate before evaluating operators on the research path.
    panel={k:(x.iloc[:cutoff] if split=="research" else x) for k,x in fields.items()}
    signals=factor(job["expression"],panel).shift(1)
    ranks=signals.rank(axis=1)
    centered=ranks.sub(ranks.mean(axis=1),axis=0)
    weights=centered.div(centered.abs().sum(axis=1).replace(0,np.nan),axis=0).fillna(0)
    intraday=panel["close"]/panel["open"]-1
    # Flat overnight: open and close both charged on gross traded notional.
    turnover=(weights.abs()*(2+intraday)).sum(axis=1)
    net=(weights*intraday).sum(axis=1)-rate*turnover
    ic=ranks.corrwith(intraday.rank(axis=1),axis=1)
    start=cutoff if split=="holdout" else 0
    net,ic,turnover=net.iloc[start:],ic.iloc[start:].dropna(),turnover.iloc[start:]
    if len(ic)<2: raise ValueError("Insufficient usable cross-sections")
    wealth=np.r_[1.,(1+net).cumprod()]
    return dict(expression=job["expression"],split=split,start=str(net.index[0].date()),end=str(net.index[-1].date()),
                days=len(net),ic_days=len(ic),assets=intraday.shape[1],rank_ic=float(ic.mean()),
                icir=float(ic.mean()/ic.std()) if ic.std()>0 else None,
                sharpe=float(np.sqrt(252)*net.mean()/net.std()) if net.std()>0 else None,
                max_drawdown=float((wealth/np.maximum.accumulate(wealth)-1).min()),
                mean_daily_turnover=float(turnover.mean()),cost_bps=rate*10000,data_sha256=digest)
