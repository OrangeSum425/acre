"""Public daily-bar ingestion, validation and local snapshot storage."""
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

import numpy as np
import pandas as pd

from acre.market.universes import MARKETS, START, END


def clean(payload, symbol):
    if payload["code"] != 0:
        raise ValueError(f"{symbol}: {payload.get('msg')}")
    bars = payload["data"][symbol]["qfqday"]
    columns = ["date", "open", "close", "high", "low", "volume"]
    frame = pd.DataFrame([row[:6] for row in bars], columns=columns)
    frame["date"] = pd.to_datetime(frame["date"], format="%Y-%m-%d", errors="raise")
    frame = frame.loc[frame.date.between(START, END)].copy()
    before = len(frame)
    frame = frame.drop_duplicates().sort_values("date")
    if frame.empty or frame.date.duplicated().any() or frame.date.isna().any():
        raise ValueError(f"{symbol}: missing bars or conflicting dates")
    values = frame[columns[1:]].apply(pd.to_numeric, errors="raise")
    if (not np.isfinite(values).all().all() or (values <= 0).any().any()
            or (values.low > values[["open", "close"]].min(axis=1)).any()
            or (values.high < values[["open", "close"]].max(axis=1)).any()):
        raise ValueError(f"{symbol}: invalid OHLCV or inactive bar")
    frame[columns[1:]] = values
    frame["asset"] = symbol
    return frame, before - len(frame)


def snapshot(root, offline=False, region="CN"):
    endpoint, symbols = MARKETS[region]
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    frames, sources = [], {}
    for symbol in symbols:
        path = raw / f"{symbol}.json"
        url = f"https://web.ifzq.gtimg.cn/appstock/app/{endpoint}/get?param={symbol},day,{START},{END},640,qfq"
        if path.exists() or offline:
            data = path.read_bytes()
        else:
            with urlopen(url, timeout=30) as response:
                data = response.read()
        frame, duplicates = clean(json.loads(data), symbol)
        if not path.exists():
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        sources[symbol] = dict(url=url, sha256=hashlib.sha256(data).hexdigest(),
                               bars=len(frame), duplicates_removed=duplicates)
        frames.append(frame)
    panel = pd.concat(frames).sort_values(["date", "asset"])
    count = panel.groupby("date").size()
    if (count != len(symbols)).any():
        raise ValueError(f"Incomplete trading sessions: {count[count != len(symbols)].to_dict()}")
    csv = root / "bars.csv"
    panel.to_csv(csv, index=False)
    config = dict(csv=str(csv.resolve()), sha256=hashlib.sha256(csv.read_bytes()).hexdigest(),
                  train_fraction=0.75, cost_bps=1.0)
    return config, sources


def market(config):
    path = Path(config["csv"])
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != config["sha256"]:
        raise ValueError("Market file checksum mismatch")
    frame = pd.read_csv(path, parse_dates=["date"])
    fields = {k:frame.pivot(index="date",columns="asset",values=k).sort_index()
              for k in ("open","close","volume")}
    for k,x in fields.items():
        if x.index.hasnans or not np.isfinite(x).all().all() or (x < 0 if k=="volume" else x <= 0).any().any():
            raise ValueError("CSV requires a complete finite panel with positive adjusted prices")
    return fields,digest
