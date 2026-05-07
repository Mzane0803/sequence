# Sequence Engine v2

Local paper-trading infrastructure for prediction-market and sportsbook strategy workflows.

## What Works Now

- Fetches live Polymarket markets from the public Gamma API.
- Attempts Kalshi market reads when the public endpoint allows it.
- Runs quant signal generation for intra-market arb, cross-venue arb, and basic price models.
- Analyzes markets through the backend. If `ANTHROPIC_API_KEY` is absent, analysis safely falls back to market-implied probability.
- Exposes a local HTTP API for the React demo.
- Supports paper execution with in-memory orders and bankroll tracking.

## What Is Intentionally Disabled

Live-money execution is disabled. The live Polymarket and Kalshi connector paths need audited auth, signing, order lifecycle tracking, partial-fill handling, cancel/retry policy, position reconciliation, and unwind logic before they should touch capital.

## Run

Install dependencies:

```bash
python3 -m pip install -r requirements.txt
```

Start the backend:

```bash
python3 api.py
```

The API will run at:

```text
http://127.0.0.1:8765
```

Useful endpoints:

```text
GET  /health
GET  /markets?limit=30
GET  /signals?limit=15
POST /analyze
POST /execute-paper
GET  /orders
```

## Frontend

Use the cleaned component at:

```text
../sequence-live-demo.jsx
```

It no longer calls model APIs from the browser. It talks to the local backend above.

## Product Direction

The correct production architecture is:

```text
UI / API
  -> user strategy accounts
  -> normalized market and odds feed
  -> strategy runner
  -> risk checks
  -> paper/live execution adapter
  -> monitoring, audit log, billing
```

Sportsbook support should be added as venue adapters that normalize odds, limits, event identifiers, bet types, and execution status into the same internal models used for prediction markets.
