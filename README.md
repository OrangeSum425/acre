# ACRE

**Autonomous Cross-market Research Engine**

ACRE is a platform-independent quantitative research engine and agent-verification harness. It studies a core failure mode of autonomous financial research agents: LLM agents can produce plausible reports and even pass unconstrained self-checks while silently leaking look-ahead returns, mislabeling formation vs. realization calendars, or testing against cached files.

ACRE addresses this across three layers:

1. **Auditable cross-market factor backend** — reproducible CN/US daily-bar ingestion, SHA-256 raw/clean fingerprints, restricted factor operators, chronological research/holdout evaluation, and an append-only SQLite research ledger.
2. **Frozen research lifecycle & scope discipline** — single active research card, immutable five-part research contract, defect pause/resume gates, external-review closure, and objective scope-drift scoring.
3. **Stateless executable verification** — pure-function execution under Python audit-hook IO isolation, structured synthetic inputs, causal-timing counterfactual suites, and SHA-256-bound verdict grounding.

---

## Quick start

From the repository root with Python 3.10 or later:

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
```

Run the independent cross-market factor example (no research-platform account or LLM API key required):

```sh
python -m acre                  # Fetch CN daily bars and evaluate 5-day reversal
python -m acre --offline        # Rebuild deterministically from cached raw responses
python -m acre --market US      # Run the US equity daily-bar example
```

Artifacts are written locally under `runs/market/` (or `--out DIRECTORY`).

---

## Architecture

```mermaid
flowchart LR
  A[Market snapshots] --> B[Clean daily bars + SHA-256]
  B --> C[Factor & chronological evaluation]
  L[Frozen research card] -->|Scope & budget| P[Research policy]
  P -->|Candidate estimator| V[Stateless executable verifier]
  V -->|Purity + counterfactual evidence.json| G[Hash-bound verdict gate]
  C --> K[Append-only research memory]
  G --> K
```

### 1. Cross-market factor backend

- [Market data](acre/market/data.py): reads forward-adjusted daily bars, deduplicates identical rows, rejects conflicting dates, non-positive prices/volumes, invalid OHLC bounds, and incomplete cross-sections. Raw responses and cleaned panels carry independent SHA-256 fingerprints.
- [Factor construction](acre/analytics/factors.py): evaluates signals through a restricted expression grammar (e.g. `neg(ret(close,5))`).
- [Chronological evaluation](acre/analytics/evaluation.py) & [horizon diagnostics](acre/analytics/horizons.py): pairs lagged close signals with subsequent open-to-close returns, measuring daily cross-sectional Spearman RankIC, turnover, cost-adjusted Sharpe, drawdown, and horizon decay strictly inside each split.

The bundled 10-asset CN and US universes are demonstration samples illustrating pipeline integrity and cost sensitivity; they do not simulate exchange settlement rules, short-borrow constraints, or limit-move execution.

### 2. Research campaigns, lifecycle & shared memory

- [Budgeted campaigns](acre/agent/campaign.py) & [decision policy](acre/agent/policy.py): compare a zero-model-call fixed-order baseline against a Responses-compatible model (`OPENAI_API_KEY`, optional `ACRE_API_BASE`). Each step reserves a checkpoint in SQLite before making a network call so interrupted runs never silently double-dispatch.

```sh
python -m acre.agent.campaign --market US --offline --budget 3
python -m acre.agent.campaign --market US --offline --budget 3 --model MODEL_ID
```

- [Research lifecycle](acre/agent/lifecycle.py) & [scope benchmark](acre/agent/scope_benchmark.py): enforce one open research card at a time with an immutable contract (`question`, `estimand`, `criteria`, `validation`, `limits`), host-bound `ResearchSession` evidence logging, executable frozen measurements (`measure`), defect pause/resume transitions, and external-review closure.
- [Append-only memory](acre/knowledge/memory.py) & [findings](acre/knowledge/findings.py): persist scoped `register`, `exposure`, `evidence`, `assessment`, `finding`, and `decision` events to a local SQLite ledger (`ACRE_RESEARCH_MEMORY`). Use `--reuse-evidence` to skip matching development experiments on the same dataset digest and cost settings, or `python -m acre --recall acre:five-session-reversal` to inspect an evidence trail.

### 3. Stateless executable verification (`acre.agent.verification`)

Empirically, LLM pre-execution review alone ([measurement_review.py](acre/agent/measurement_review.py)) and unconstrained self-tests fail on two recurring quantitative pitfalls:

- **Silent temporal misalignment**: labeling a next-month return by its formation month instead of its realization month, or joining a mid-month earnings announcement to the contemporaneous month-end return (absorbing the announcement-day jump).
- **Tautological self-checks**: writing an estimator that reads a precomputed CSV from disk and asserts equality against its own cached outputs.

[verification.py](acre/agent/verification.py) closes both loopholes without exposing real-data answers:

```sh
python -m acre.agent.verification path/to/candidate.py path/to/tests.json \
    --suite event_return_timing \
    --out path/to/evidence.json
```

To check a submitted directional result, run the delivery command in an isolated
research container. Supply the frozen report panel and a `result.json` with a
numeric `value` and a `decision` of `positive`, `negative`, or `flat`.

```sh
python -m acre.agent.verification delivery candidate.py tests.json panel.json result.json \
    --suite event_return_timing --out receipt.json
```

Delivery requires at least two synthetic tests with distinct outputs. The verifier
replays the same estimator on the supplied panel and checks the submitted value
and direction. The receipt preserves the submission and records a separate review
status. A successful review exits with code 0 and includes the verified value.

| Verification gate | What it enforces | Failure mode blocked |
|---|---|---|
| **Structured payload schema** | `rows` must be a non-empty list of synthetic record dicts or dict of synthetic tables | Scalar row-count / file-path slicing hacks |
| **Pure-execution audit hook** | Blocks external filesystem reads/writes, subprocesses, and network calls at both module load and call time | Reading cached `/work` or `/case` datasets inside `candidate.py` |
| **Non-degenerate predictions** | Registered test cases must match analytical predictions and vary across discriminative inputs | Constant-return stubs |
| **`event_return_timing` suite** | Contemporaneous-month shock invariance (mid-month and month-end boundaries), strictly-subsequent-month sensitivity, sign-flip antisymmetry | Announcement-month look-ahead bias |
| **`calendar_realization_timing` suite** | Positive January realization control (December formation) + February placebo separation | Formation-month vs. realization-month mislabeling |
| **`cross_sectional_panel_timing` suite** | Negative bid-ask midpoint `prc`/`mktcap` sign invariance, missing-month calendar-gap exclusion, terminal-month signal isolation, and sign-flip antisymmetry | Signed `mktcap` corruption, naive `.shift(-1)` across gaps, and full-sample look-ahead breakpoints |
| **Hash-bound verdict grounding** | `ground_verdict()` binds `evidence.json` to `candidate.py` via SHA-256 and downgrades unverified or post-edit acceptances to `inconclusive` | Post-verification tampering or ungrounded claims |

---

## Research results through 30 November 2026

**US earnings surprise.** On the same matched events and with the same decile assignments, the mean gross monthly return spread between the highest and lowest earnings-surprise deciles fell from **3.10% to 1.10%** when returns were taken strictly from the calendar month after the announcement. The archived matching rule could include the announcement month's return. The two-percentage-point gap measures sensitivity to timing on this historical sample. Trading costs and out-of-sample performance are outside this comparison.

![Annual averages of the monthly gross high-minus-low return spread under the archived and next-calendar-month matching rules](results/earnings_timing.png)

Each point averages the available formation months in that calendar year, from February 2012 through August 2023. The legend averages all available monthly spreads with equal weight.

**Blind estimator review.** The raw model, the model with a verification prompt, and ACRE each gave the correct verdict on both candidates for a desk-level fill-rate calculation. When the submitted tests were replayed against both implementations, they distinguished the correct desk-weighted estimator from the pooled estimator in 1 of 2 raw sessions, 2 of 2 prompt sessions and 2 of 2 ACRE sessions.

**Host-verified delivery pilot.** Two synthetic event-return tasks tested the complete submission path. Each submission was scored against a frozen numeric answer and direction. Host approval also required executable evidence.

| Task | Raw model | Verification prompt | ACRE submission | ACRE host review |
|---|---|---|---|---|
| Late summer | Session log unavailable | Correct | No result submitted | Revision required |
| Year end | Correct | Correct | Correct | Revision required |

The year-end submission had the correct value and direction, but its registered tests lacked distinct outputs. Neither ACRE submission received approval. The missing raw session leaves the paired comparison incomplete.

## Repository layout

- `acre/market/` — public bar ingestion, validation, and universe definitions
- `acre/analytics/` — restricted factor expressions, chronological split evaluation, horizon decay
- `acre/agent/` — budgeted campaigns, frozen lifecycle state machine, scope scoring, pre-execution review, and stateless executable verification
- `acre/knowledge/` — append-only SQLite research ledger and scoped findings
- `tests/` — self-contained offline unit tests covering market integrity, memory idempotence, lifecycle contracts, scope scoring, and executable verification
