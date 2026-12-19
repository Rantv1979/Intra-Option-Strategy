Rantv Intraday Terminal and Trading Agent
File	Purpose
trading_app_updated.py	Streamlit terminal (scanner, strategies, paper trading)
trading_agent.py	Paper-trading agent that reuses the app's strategies, adds safety rules and an optional AI veto
requirements.txt	Python packages
.gitignore	Keeps secrets and trade data out of Git

Paper trading only. The agent never sends a broker order. Nothing here is financial advice.

Install
pip install -r requirements.txt
Check the setup (no login needed, made-up prices)
python trading_agent.py demo
Run the app
streamlit run trading_app_updated.py
Audit an exported trade history
python trading_agent.py report --csv trade_history.csv
Run the agent with live data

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

For the AI veto, also set ANTHROPIC_API_KEY and use python trading_agent.py run --ai (API usage is billed separately).

Secrets

Never put keys in a code file. On Streamlit Community Cloud use the app's Secrets settings. On your own computer use environment variables or .streamlit/secrets.toml (ignored by Git).

Notes
The agent keeps its own journal in data/agent_journal.db, separate from the app.
It needs a computer that stays on during market hours and does not check exchange holidays.
Square-off time is 15:10 IST. Recheck it when exchange or broker timings change.
Option tab upgrades (Dec 2026)
All 6 indices are scanned automatically (NIFTY, BANKNIFTY, SENSEX, FINNIFTY, MIDCPNIFTY, BANKEX); the "Show details for" box only picks which chain is drawn.
Two setups: Momentum calls and the Fib 0.50 reversal (flat-day setup), tracked separately on the paper book.
Market context panel (Option tab): VIX-implied Day/Week/Month/Year range, previous-day Fibonacci pivots, sector heat, and an uploader for the OPTION_ANALYSIS workbook (compared with live prices; information only). "Use in scanner" adds two supporting checks (daily move not exhausted, sectors agree).
Monthly trade history (Trade History tab + call history) with CSV download. For persistence across restarts set the secrets GITHUB_TOKEN, GITHUB_REPO (private repo) and optionally JOURNAL_BRANCH (default trade-journal).
Light theme (.streamlit/config.toml + pastel CSS). openpyxl is required for the workbook import.
Tests: python3 test_calls.py ., test_scan.py, test_market_context.py, test_journal_sync.py, smoke_context_panel.py (run from this folder).
5-minute scalp (Dec 2026)

Third option setup, tagged 5m Scalp on the paper book (filter it in Trade History). Index trend on 5-minute candles (EMA9 above EMA21, EMA21 rising), a shallow pullback to EMA9 that holds EMA21, then a strong candle back through EMA9 and the previous candle's extreme. Mirror for puts.

Fast and small: premium stop 15%, T1 1R (stop moves to cost), T2 1.5R, closed after 25 minutes whatever the P&L. A 15-minute momentum flip or OI flip does not close it.
Own window 9:35-14:30, own cap (3 per index per day), own loss pause (2 in a row), 5-minute cooldown; one open call per index is shared with the other setups.
Stricter data gate: bid-ask spread at most 1.0%, at least 0.12% room to the next level, the call is issued within 2 minutes of the trigger candle closing.
NOT backtested: backtest.py replays the momentum setup only. Judge the scalp on forward paper trades (100+), after charges: its small R makes costs a big share.
Tests: python3 test_scalp.py .
Backtest: Momentum, Fib 0.50 and 5m Scalp

python3 backtest.py --days 10 (needs KITE_API_KEY and KITE_ACCESS_TOKEN), or use the backtest panel in the app. Each setup is replayed in its own book; --combined shares one book as the live scanner does. --slippage 0.5 changes the assumed fill cost. Under 30 closed trades a setup is marked "too few trades". The scalp is judged on 5-minute bars, so live results will differ.

15-min Renko Breakout screener (Dec 2026)

New tab Screener (15-min Renko Breakout) (renko_orb_screener.py, tests: python3 test_renko_orb.py .). Paper / research only.

Universe: Indices (All), Stocks (F&O) or Both. Untick any index, or limit the stocks.
Range: first 15-minute candle (09:15-09:30) gives High / Low; the Renko grid is anchored at its close.
Renko brick: indices 5 option points = 20 index points at 0.25 delta; stocks 0.2% of price (both editable). Built from 1-minute closes.
Entry: first brick that closes above the High (CE) or below the Low (PE), until 11:00. Fill = close of the 1-minute bar that completed the brick.
Stop: beyond the last CLOSED 5-minute candle (low for calls, high for puts) + 0.25 brick buffer, never tighter than 1 brick; trades whose stop would be wider than 5 bricks are skipped (WIDE_STOP). Stop placement = brick gives the plain 5-point stop.
Target: 4 bricks (20 option points), or Target = x real risk to keep a fixed ratio when the stop is wider.
One trade per symbol per day, time exit 15:15, cost 2 option points per index trade, a bar touching both stop and target counts as a loss.
Option P&L is an estimate (index points x delta). Kite has no expired-option history, so judge it on forward paper trades.
