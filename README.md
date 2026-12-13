# Rantv Intraday Terminal and Trading Agent

| File | Purpose |
|---|---|
| `trading_app_updated.py` | Streamlit terminal (scanner, strategies, paper trading) |
| `trading_agent.py` | Paper-trading agent that reuses the app's strategies, adds safety rules and an optional AI veto |
| `requirements.txt` | Python packages |
| `.gitignore` | Keeps secrets and trade data out of Git |

**Paper trading only.** The agent never sends a broker order. Nothing here is financial advice.

## Install

    pip install -r requirements.txt

## Check the setup (no login needed, made-up prices)

    python trading_agent.py demo

## Run the app

    streamlit run trading_app_updated.py

## Audit an exported trade history

    python trading_agent.py report --csv trade_history.csv

## Run the agent with live data

The Kite access token changes daily.

macOS / Linux:

    export KITE_API_KEY="..."
    export KITE_API_SECRET="..."
    export KITE_ACCESS_TOKEN="..."
    python trading_agent.py run

Windows PowerShell:

    $env:KITE_API_KEY="..."
    $env:KITE_API_SECRET="..."
    $env:KITE_ACCESS_TOKEN="..."
    python trading_agent.py run

For the AI veto, also set `ANTHROPIC_API_KEY` and use `python trading_agent.py run --ai` (API usage is billed separately).

## Secrets

Never put keys in a code file. On Streamlit Community Cloud use the app's Secrets settings. On your own computer use environment variables or `.streamlit/secrets.toml` (ignored by Git).

## Notes

- The agent keeps its own journal in `data/agent_journal.db`, separate from the app.
- It needs a computer that stays on during market hours and does not check exchange holidays.
- Square-off time is 15:10 IST. Recheck it when exchange or broker timings change.

## Option tab upgrades (Dec 2026)
- **All 6 indices are scanned automatically** (NIFTY, BANKNIFTY, SENSEX, FINNIFTY, MIDCPNIFTY, BANKEX); the "Show details for" box only picks which chain is drawn.
- **Two setups**: Momentum calls and the Fib 0.50 reversal (flat-day setup), tracked separately on the paper book.
- **Market context panel** (Option tab): VIX-implied Day/Week/Month/Year range, previous-day Fibonacci pivots, sector heat, and an uploader for the
  OPTION_ANALYSIS workbook (compared with live prices; information only). "Use in scanner" adds two supporting checks (daily move not exhausted, sectors agree).
- **Monthly trade history** (Trade History tab + call history) with CSV download. For persistence across restarts set the secrets
  `GITHUB_TOKEN`, `GITHUB_REPO` (private repo) and optionally `JOURNAL_BRANCH` (default `trade-journal`).
- Light theme (`.streamlit/config.toml` + pastel CSS). `openpyxl` is required for the workbook import.
- Tests: `python3 test_calls.py .`, `test_scan.py`, `test_market_context.py`, `test_journal_sync.py`, `smoke_context_panel.py` (run from this folder).
