# ACRE

**Autonomous Cross-market Research Engine**

ACRE explores how a research agent can test a financial hypothesis against market data. This repository showcases its independent factor-research backend. The runnable example covers Chinese A-share and US equity daily bars, from the original market response to a chronological evaluation of a five-day reversal signal.

## Run the example

From the repository root with Python 3.10 or later:

```sh
python -m pip install -e .
python -m acre
python -m acre --offline
python -m acre --market US
```

The first run fetches public daily bars from Tencent. The offline command rebuilds the analysis from the cached responses. Both write local artifacts under `runs/market/`; use `--out DIRECTORY` to choose another location.

## Follow one decision through the code

1. [Market data](acre/market/data.py) reads forward-adjusted daily bars, removes identical duplicates, checks prices and volume, and aligns assets across provider dates. Conflicting records or incomplete cross-sections stop the run. Raw responses and the cleaned panel have separate SHA-256 fingerprints.
2. [Factor construction](acre/analytics/factors.py) evaluates expressions through a restricted set of operators. The example scores stocks by the negative of their trailing five-session return at the close.
3. [Evaluation](acre/analytics/evaluation.py) pairs that score with the following session’s open-to-close return. It measures daily cross-sectional Spearman RankIC and reports chronological research and holdout diagnostics, including turnover, cost-adjusted Sharpe and drawdown.

The fixed universe is a demonstration sample. The intraday long-short portfolio illustrates cost sensitivity and does not simulate A-share settlement, borrow availability or price-limit execution. The public example runs independently of a research-platform account or an LLM service.

## Research decisions and memory

```mermaid
flowchart LR
  A[Market snapshots] --> B[Clean daily bars]
  B --> C[Factor and portfolio evaluation]
  P[Research policy] -->|Choose experiment| C
  C -->|Development evidence| P
  C --> K[Private research memory]
  K --> R[Researcher review and recall]
```

The researcher sets the market, candidate experiments and budget. The policy chooses which candidate to run next using completed development results and may stop early. The campaign checkpoint records each decision before starting another. A fixed-order policy provides a zero-model-call baseline.

```sh
python -m acre.agent.campaign --market US --offline --budget 3
python -m acre.agent.campaign --market US --offline --budget 3 --model MODEL_ID
```

Model mode uses a Responses-compatible endpoint and reads its credential from `OPENAI_API_KEY`. Set `ACRE_API_BASE` to select the endpoint. Here `--offline` applies to **market data**; model mode sends the candidate list and current campaign's development metrics to the configured endpoint. The fixed-order policy runs fully offline with cached bars.

Set `ACRE_RESEARCH_MEMORY` to a private SQLite path to retain scoped evidence across runs. Other tools may use the same event contract independently of the market and model adapters. Use `python -m acre --recall acre:five-session-reversal` to inspect the signal's evidence trail. Memory contents, model responses, financial results and evaluation records stay in local storage.

With `--reuse-evidence`, a campaign freezes a local list of previously evaluated candidates for the same market, dataset digest, development endpoint and cost settings. It removes those candidates before selecting another experiment. The model receives only the remaining choices and this campaign's development observations. Leave reuse disabled to run a fresh comparison against the fixed-order baseline.
