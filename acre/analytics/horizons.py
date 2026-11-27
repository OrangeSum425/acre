"""Cross-sectional association at several forward horizons within one date block."""
import numpy as np
import pandas as pd


def diagnostics(signal, opening, close):
    following_open = opening.shift(-1)
    outcomes = {"overnight": following_open / close - 1,
                "intraday": close.shift(-1) / following_open - 1}
    for days in (1, 2, 5, 10, 20):
        outcomes[f"close_{days}d"] = close.shift(-days) / close - 1
    rows = []
    for name, outcome in outcomes.items():
        pearson = signal.corrwith(outcome, axis=1)
        rank = signal.rank(axis=1).corrwith(outcome.rank(axis=1), axis=1).dropna()
        if len(rank) < 2:
            continue
        # Bartlett HAC variance of the mean. Bandwidth covers overlap and short serial dependence.
        horizon = int(name[6:-1]) if name.startswith("close_") else 1
        lag = min(len(rank)-1, max(horizon-1, int(4*(len(rank)/100)**(2/9))))
        x = (rank-rank.mean()).to_numpy()
        variance = np.dot(x,x)
        for k in range(1,lag+1):
            variance += 2*(1-k/(lag+1))*np.dot(x[k:],x[:-k])
        se = np.sqrt(max(variance,0))/len(x)
        rows.append(dict(window=name, days=len(rank), mean_ic=pearson.mean(), mean_rank_ic=rank.mean(),
                         rank_ic_std=rank.std(), positive_fraction=(rank>0).mean(), hac_lags=lag,
                         lower_95=rank.mean()-1.96*se, upper_95=rank.mean()+1.96*se))
    return pd.DataFrame(rows)
