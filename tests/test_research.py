import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from acre.analytics.evaluation import evaluate_job
from acre.analytics.horizons import diagnostics
from acre.knowledge.memory import ledger
from acre.market.data import clean


class ResearchTests(unittest.TestCase):
    def test_duplicate_and_invalid_bar(self):
        row = ["2023-02-01", "4", "5", "6", "3", "123"]
        payload = {"code":0, "data":{"sample":{"qfqday":[row, row]}}}
        frame, duplicates = clean(payload, "sample")
        self.assertEqual((len(frame), duplicates), (1, 1))
        payload["data"]["sample"]["qfqday"][1] = row[:2]+["7"]+row[3:]
        with self.assertRaises(ValueError):
            clean(payload, "sample")

    def test_known_rank_and_future_isolation(self):
        idx = pd.bdate_range("2020-01-01", periods=100)
        grid = pd.DataFrame(np.tile([1,2,3,4], (100,1)),index=idx)
        prices = (1 + grid/100).cumprod()
        fields = dict(close=prices, open=prices/(1+grid/200), volume=grid)
        result = evaluate_job({"expression":"rank(volume)"},fields,"test",{})
        self.assertAlmostEqual(result["rank_ic"],1)
        h = diagnostics(grid,fields["open"],prices).set_index("window")
        self.assertEqual(h.loc["close_20d","days"],80)
        fields["close"] = prices.copy()
        fields["close"].iloc[75:] *= 2
        self.assertEqual(result, evaluate_job({"expression":"rank(volume)"},fields,"test",{}))

    def test_memory_retry_and_conflict(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root)/"memory.db"
            record = dict(kind="register", id="h", hypothesis="h", proposer="fixture",
                          mechanism="test",target="return",falsifier="zero")
            ledger(db,[record])
            self.assertEqual(len(ledger(db,[record])),1)
            with self.assertRaises(ValueError):
                ledger(db,[dict(record,target="changed")])
