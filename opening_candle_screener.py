"""Screener (Opening Candle Strategy): first 09:15 candle + Fib + daily-pivot open, for indices and F&O stocks.

Rules (read from the NIFTY 30s screenshot; shown for a SHORT, a green first candle mirrors it for a LONG):
  1. Daily Traditional pivots (P, R1-R4, S1-S4) from the PREVIOUS day's high / low / close (TradingView "Pivots Traditional Auto").
  2. The day must OPEN within `near_pct` % of any pivot level.
  3. The first candle (`first_minutes`, default 1 minute) sets the bias: red = SHORT (buy ATM PE), green = LONG (buy ATM CE).
  4. Fib on the first candle (red: 1 = high, 0 = low).
       ENTRY  = 0.236 retrace, first touch after the candle and before `entry_cutoff`
       STOP   = 0.618 retrace
       TARGET = indices: `target_opt` ATM option points / `delta` index points (default 20 / 0.5 = 40 index points)
                stocks : `stock_target_pct` % of the entry price (option points are not comparable across stocks)
  5. One trade per symbol per day. The target is not checked on the entry bar itself. Anything still open at `exit_time`
     (or after `max_hold_min` minutes, if set) is closed there (TIMED+ / TIMED-).
     A bar that touches both stop and target is resolved by `tie`: "stop" (default, conservative), "target", or "skip".
REVERSE mode (`reverse`=True): same trigger, opposite side. Red first candle -> BUY the retrace at the entry Fib;
     TARGET = the old stop level (stop_fib); STOP = `stop_scale` x the old target distance below the entry (1.0 = mirror).
Costs: `cost_opt` option points per index trade, `cost_pct` % per stock trade are subtracted in the net_* columns.
Daily cap (indices only): `max_index_trades` per day and `stop_after_losses` closed losses, applied in entry-time order.
Option P&L is an estimate (index points x delta): no option history is used. Paper / research only, no orders are placed.
Pure logic (pivots, evaluate_day, summarize) is separate from Kite fetching and from the Streamlit tab (render_tab).
"""
import time
import threading
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
OPEN_M, CLOSE_M = 9 * 60 + 15, 15 * 60 + 29          # session minutes of the day (first and last 1-minute bar)

DEFAULTS = dict(
    near_pct=0.15,            # |open - pivot level| must be within this % of the open
    min_range_pct=0.05,       # first-candle range must be at least this % of the open
    first_minutes=1,
    entry_fib=0.236, stop_fib=0.618,
    target_opt=20.0, delta=0.5,          # indices: option points and assumed delta
    stock_target_pct=0.5,                # stocks: target as % of the entry price
    entry_cutoff="11:00", exit_time="15:15",
    reverse=False, stop_scale=1.0, tie="stop", max_hold_min=0, skip_weekend=True,
    entry_mode="touch",       # "touch" = old rule | "confirm" = fill at the CLOSE of the touch bar, judge from the next bar
    stop_rr=0.0,              # >0: stop distance = stop_rr x target distance (1.0 = 1:1) instead of the fixed index-point stop
    min_reward_cost_x=0.0,    # >0: skip the trade if option reward < this many times the cost
    cost_opt=2.0, cost_pct=0.02, max_index_trades=0, stop_after_losses=0,
)

# One-click presets. "Reverse (suggested)" = the filters found in the one-year index log: entries only in the first 15 minutes,
# open very close to the pivot, no tiny first candles, caps on correlated index trades, costs charged. Tuned on the same data
# it is tested on, so check it with the first-half / second-half table before trusting it.
PRESETS = {
    "Original (screenshot)": dict(DEFAULTS),
    "Reverse (suggested)": {**DEFAULTS, "reverse": True, "entry_fib": 0.5, "stop_fib": 0.618, "near_pct": 0.08,
                            "min_range_pct": 0.22, "entry_cutoff": "09:30", "max_index_trades": 2, "stop_after_losses": 2},
}
PRESETS["Reverse v2 (confirmed entry)"] = {**PRESETS["Reverse (suggested)"], "entry_mode": "confirm", "stop_rr": 1.0,
                                          "min_reward_cost_x": 3.0, "tie": "stop"}
PRESET_INDICES = {"Original (screenshot)": None, "Reverse (suggested)": ["BANKNIFTY", "SENSEX", "BANKEX"],
                  "Reverse v2 (confirmed entry)": ["BANKNIFTY", "SENSEX", "BANKEX", "NIFTY"]}


def _mins(hhmm):
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def pivots(h, l, c):
    """TradingView 'Traditional' pivots."""
    p = (h + l + c) / 3.0
    return {"P": p, "R1": 2 * p - l, "S1": 2 * p - h, "R2": p + (h - l), "S2": p - (h - l),
            "R3": h + 2 * (p - l), "S3": l - 2 * (h - p), "R4": 3 * p + (h - 3 * l), "S4": 3 * p - (3 * h - l)}


def _first_true(mask):
    i = int(np.argmax(mask)) if len(mask) else 0
    return i if len(mask) and mask[i] else None


def evaluate_day(day, prev_hlc, p=None, index=False, live=False):
    """One symbol, one session. `day`: DataFrame ts/open/high/low/close from 09:15; `prev_hlc`: previous day's (high, low, close).
    `live`=True when the session is still running (no forced time exit: an open trade shows as OPEN, no entry yet as WAITING).
    Returns (result_dict, None) when the setup exists, else (None, reason)."""
    p = {**DEFAULTS, **(p or {})}
    if day is None or day.empty:
        return None, "no_data"
    ts = day["ts"].reset_index(drop=True)
    t0 = ts.iloc[0]
    if p["skip_weekend"] and t0.weekday() >= 5:
        return None, "weekend_session"
    if p["stop_fib"] <= p["entry_fib"]:
        return None, "bad_fib_settings"
    split = t0 + pd.Timedelta(minutes=int(p["first_minutes"]))
    fmask = (ts < split).to_numpy()
    first, rest = day[fmask], day[~fmask]
    o = float(first["open"].iloc[0])
    lvl, dist = min(((k, abs(o - v)) for k, v in pivots(*prev_hlc).items()), key=lambda z: z[1])
    if dist > o * p["near_pct"] / 100.0:
        return None, "not_near_pivot"
    H, L, C = float(first["high"].max()), float(first["low"].min()), float(first["close"].iloc[-1])
    rng = H - L
    if rng < o * p["min_range_pct"] / 100.0 or C == o:
        return None, "range_too_small"
    red = C < o                                    # first-candle colour; the Fib retrace triggers from this side
    fib = (lambda r: L + r * rng) if red else (lambda r: H - r * rng)       # 0 = first-candle extreme, 1 = other end
    entry, old_stop = fib(p["entry_fib"]), fib(p["stop_fib"])
    tpts = p["target_opt"] / p["delta"] if index else entry * p["stock_target_pct"] / 100.0
    if p["reverse"]:                               # opposite side: target = old stop level, stop = scaled old target distance
        t_short = not red
        tgt = old_stop
        stop = entry + tpts * p["stop_scale"] if t_short else entry - tpts * p["stop_scale"]
    else:
        t_short = red
        stop = old_stop
        tgt = entry - tpts if t_short else entry + tpts
    side = "SHORT / PE" if t_short else "LONG / CE"
    base = dict(mode="Reverse" if p["reverse"] else "Original", fc_colour="Red" if red else "Green", side=side, pivot=lvl,
                open=round(o, 2), open_to_pivot=round(dist, 2), fc_high=round(H, 2), fc_low=round(L, 2), fc_range=round(rng, 2),
                entry=round(entry, 2), stop=round(stop, 2), target=round(tgt, 2), entry_time="", exit="", exit_hm="", status="",
                pts=0.0, pnl_pct=0.0, est_option_pts=np.nan, net_opt_pts=np.nan, net_pct=np.nan)
    if rest.empty:
        return {**base, "status": "WAITING"}, None
    hi, lo, cl = rest["high"].to_numpy(float), rest["low"].to_numpy(float), rest["close"].to_numpy(float)
    mins = (rest["ts"].dt.hour * 60 + rest["ts"].dt.minute).to_numpy()
    cutoff_m, exit_m = _mins(p["entry_cutoff"]), _mins(p["exit_time"])
    ie = _first_true(((hi >= entry) if red else (lo <= entry)) & (mins <= cutoff_m))     # the retrace trigger (either mode)
    if ie is None:
        waiting = live and mins[-1] < cutoff_m
        return {**base, "status": "WAITING" if waiting else "NO_ENTRY"}, None
    t_mask_off = True
    if p["entry_mode"] == "confirm":
        # Fill at the CLOSE of the bar that touched the entry. Order inside that bar is unknown, so nothing in it is judged.
        fill = float(cl[ie])
        if (red and fill < entry) or ((not red) and fill > entry):          # touched the level but closed back through it
            return {**base, "status": "NO_ENTRY"}, None
        ie += 1
        if ie >= len(hi):
            return {**base, "status": "WAITING" if live else "NO_ENTRY"}, None
        entry = fill
        if p["reverse"]:
            tgt = old_stop
            if (t_short and tgt > entry) or ((not t_short) and tgt < entry):   # price already ran past the target: chasing
                return {**base, "status": "NO_ENTRY"}, None
            stop_d = abs(tgt - entry) * p["stop_rr"] if p["stop_rr"] > 0 else tpts * p["stop_scale"]
            stop = entry + stop_d if t_short else entry - stop_d
        if index and p["min_reward_cost_x"] > 0 and abs(tgt - entry) * p["delta"] < p["min_reward_cost_x"] * p["cost_opt"]:
            return {**base, "status": "NO_ENTRY"}, None
        base.update(entry=round(entry, 2), stop=round(stop, 2), target=round(tgt, 2))
        t_mask_off = False                                                   # the new entry bar is clean: target counts from it
    n = len(hi) - ie
    big = n + 1
    s_mask = (hi[ie:] >= stop) if t_short else (lo[ie:] <= stop)
    t_mask = (lo[ie:] <= tgt) if t_short else (hi[ie:] >= tgt)
    if t_mask_off:
        t_mask[0] = False                                                # touch mode: order inside the entry bar is unknown
    x_mask = mins[ie:] >= exit_m
    if p["max_hold_min"]:
        x_mask = x_mask | (mins[ie:] >= mins[ie] + int(p["max_hold_min"]))
    s, t, x = (_first_true(m) for m in (s_mask, t_mask, x_mask))
    s, t, x = (big if v is None else v for v in (s, t, x))
    k = None
    if s < big and s == t and s <= x:                                    # one bar touched both levels
        rule = p["tie"]
        status = {"stop": "LOSS", "target": "WIN", "skip": "AMBIG"}[rule]
        k, px = s, (tgt if rule == "target" else stop)
    elif s < big and s < t and s <= x:
        k, px, status = s, stop, "LOSS"
    elif t < big and t < s and t <= x:
        k, px, status = t, tgt, "WIN"
    elif x < big:
        k = x; px = float(cl[ie + k]); status = None
    else:
        k = n - 1; px = float(cl[-1]); status = "OPEN" if live else None
    if status == "AMBIG":
        return {**base, "status": "AMBIG", "entry_time": rest["ts"].iloc[ie].strftime("%H:%M")}, None
    pts = (entry - px) if t_short else (px - entry)
    if status is None:
        status = "TIMED+" if pts > 0 else "TIMED-"
    out = {**base, "status": status, "entry_time": rest["ts"].iloc[ie].strftime("%H:%M"),
           "exit_hm": rest["ts"].iloc[ie + k].strftime("%H:%M"), "exit": round(px, 2), "pts": round(pts, 2),
           "pnl_pct": round(pts / entry * 100.0, 3)}
    if index:
        out["est_option_pts"] = round(pts * p["delta"], 2)
        out["net_opt_pts"] = round(pts * p["delta"] - p["cost_opt"], 2)
    else:
        out["net_pct"] = round(pts / entry * 100.0 - p["cost_pct"], 3)
    return out, None


def apply_daily_cap(trades, max_trades, stop_after):
    """Indices only: per day, in entry-time order, take at most `max_trades` and stop after `stop_after` CLOSED losses
    (a loss counts only once its exit time has passed when the next trade would be taken). Returns (kept, n_removed)."""
    if trades.empty or not (max_trades or stop_after):
        return trades, 0
    keep, removed = [], 0
    for (_, typ), g in trades.groupby(["date", "type"], sort=False):
        if typ != "Index":
            keep += list(g.index)
            continue
        taken = []
        for i, r in g.sort_values("entry_time").iterrows():
            losses = sum(1 for j in taken if trades.at[j, "status"] == "LOSS" and trades.at[j, "exit_hm"] <= r["entry_time"])
            if (max_trades and len(taken) >= max_trades) or (stop_after and losses >= stop_after):
                removed += 1
                continue
            taken.append(i)
        keep += taken
    return trades.loc[sorted(keep)].reset_index(drop=True), removed


# ---------------------------------------------------------------------------------------------- history from Kite
def _norm(rows, session_only):
    df = pd.DataFrame(rows or [])
    if df.empty:
        return df
    ts = pd.to_datetime(df["date"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df = pd.DataFrame({"ts": ts, "open": df["open"].astype(float), "high": df["high"].astype(float),
                       "low": df["low"].astype(float), "close": df["close"].astype(float)})
    if session_only:
        m = df["ts"].dt.hour * 60 + df["ts"].dt.minute
        df = df[(m >= OPEN_M) & (m <= CLOSE_M)]
    return df.sort_values("ts").reset_index(drop=True)


def _hist(kite, token, start, end, interval, pace, tries=3):
    for k in range(tries):
        try:
            time.sleep(pace)                                  # Kite allows about 3 historical calls a second
            return kite.historical_data(int(token), start, end, interval) or []
        except Exception as e:
            if type(e).__name__ == "TokenException" or k == tries - 1:
                raise
            time.sleep(1.5 * (k + 1))


def fetch_minutes(kite, token, start, end, pace=0.36, stop=lambda: False):
    rows, a = [], start
    while a < end and not stop():
        b = min(a + timedelta(days=59), end)                 # minute data is capped at 60 days per request
        rows += _hist(kite, token, a, b, "minute", pace)
        a = b + timedelta(seconds=1)
    return _norm(rows, True)


def _daily_hlc(daily):
    return {r.ts.date(): (r.high, r.low, r.close) for r in daily.itertuples()}


def _split_days(minutes):
    return {d: g.reset_index(drop=True) for d, g in minutes.groupby(minutes["ts"].dt.date)}


# ---------------------------------------------------------------------------------------------------- run modes
def run_backtest(kite, items, p, days=365, progress=None, stop=lambda: False, pace=0.36):
    """items: [(name, token, is_index)]. Returns dict(trades, skips, notes)."""
    say = progress or (lambda t: None)
    end = datetime.now(IST).replace(tzinfo=None)
    start = end - timedelta(days=int(days))
    trades, skips, notes = [], [], []
    for n, (name, token, is_idx) in enumerate(items, 1):
        if stop():
            notes.append("Cancelled: partial result.")
            break
        say(f"{name} ({n}/{len(items)})")
        try:
            daily = _norm(_hist(kite, token, start - timedelta(days=10), end, "day", pace), False)
            minutes = fetch_minutes(kite, token, start, end, pace, stop)
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__}: {str(e)[:100]}")
            if type(e).__name__ == "TokenException":
                notes.append("Kite access token expired: log in again.")
                break
            continue
        if daily.empty or minutes.empty:
            notes.append(f"{name}: no history returned")
            continue
        hlc, per_day = _daily_hlc(daily), _split_days(minutes)
        dates = sorted(hlc)
        counts = {}
        for d, g in per_day.items():
            pos = dates.index(d) if d in hlc else None
            if pos is None or pos == 0:
                counts["no_prev_day"] = counts.get("no_prev_day", 0) + 1
                continue
            res, why = evaluate_day(g, hlc[dates[pos - 1]], p, is_idx, live=False)
            if res is None:
                counts[why] = counts.get(why, 0) + 1
            elif res["status"] in ("NO_ENTRY", "AMBIG"):
                key = "no_entry" if res["status"] == "NO_ENTRY" else "ambiguous_bar_skipped"
                counts[key] = counts.get(key, 0) + 1
            else:
                trades.append({"date": d, "symbol": name, "type": "Index" if is_idx else "Stock", **res})
        skips.append({"symbol": name, "days": len(per_day), **counts})
    tr = pd.DataFrame(trades)
    if not tr.empty:
        tr["date"] = tr["date"].astype(str)
        tr, cut = apply_daily_cap(tr.sort_values(["date", "entry_time"]).reset_index(drop=True),
                                  int(p["max_index_trades"]), int(p["stop_after_losses"]))
        if cut:
            notes.append(f"Daily cap removed {cut} index trades (max {p['max_index_trades'] or 'any'} per day, "
                         f"stop after {p['stop_after_losses'] or 'no'} losses).")
    return {"trades": tr, "skips": pd.DataFrame(skips).fillna(0), "notes": notes, "params": dict(p)}


def run_latest(kite, items, p, progress=None, stop=lambda: False, pace=0.36):
    """Setup check on the most recent session: waiting / triggered / finished, with entry, stop and target."""
    say = progress or (lambda t: None)
    now = datetime.now(IST).replace(tzinfo=None)
    rows, notes = [], []
    for n, (name, token, is_idx) in enumerate(items, 1):
        if stop():
            notes.append("Cancelled: partial result.")
            break
        say(f"{name} ({n}/{len(items)})")
        try:
            daily = _norm(_hist(kite, token, now - timedelta(days=20), now, "day", pace), False)
            minutes = _norm(_hist(kite, token, now - timedelta(days=6), now, "minute", pace), True)
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__}: {str(e)[:100]}")
            if type(e).__name__ == "TokenException":
                break
            continue
        if daily.empty or minutes.empty:
            continue
        per_day = _split_days(minutes)
        d = max(per_day)
        hlc = {k: v for k, v in _daily_hlc(daily).items() if k < d}
        if not hlc:
            continue
        live = d == now.date() and now.hour * 60 + now.minute < CLOSE_M + 1
        res, _ = evaluate_day(per_day[d], hlc[max(hlc)], p, is_idx, live=live)
        if res:
            rows.append({"symbol": name, "type": "Index" if is_idx else "Stock", "date": d, **res})
    return {"rows": pd.DataFrame(rows), "notes": notes, "session": rows[0]["date"] if rows else None}


# ------------------------------------------------------------------------------------------------------ summaries
def summarize(trades):
    if trades.empty:
        return {"trades": 0}
    c = trades["status"].value_counts()
    w, l, tp, tm = (int(c.get(k, 0)) for k in ("WIN", "LOSS", "TIMED+", "TIMED-"))
    n = len(trades)
    idx = trades["type"] == "Index"
    return {"trades": n, "wins": w, "losses": l, "timed_plus": tp, "timed_minus": tm,
            "win_rate_target": 100.0 * w / n, "win_rate_profitable": 100.0 * (w + tp) / n,
            "net_pct_stocks_gross": float(trades.loc[~idx, "pnl_pct"].sum()),
            "net_pct_stocks": float(trades["net_pct"].sum(skipna=True)),
            "net_opt_pts_gross": float(trades["est_option_pts"].sum(skipna=True)),
            "net_opt_pts": float(trades["net_opt_pts"].sum(skipna=True)),
            "index_trades": int(idx.sum()), "stock_trades": int((~idx).sum()),
            "avg_opt_pts": float(trades.loc[idx, "net_opt_pts"].mean()) if idx.any() else float("nan")}


def group_table(trades, col):
    if trades.empty:
        return pd.DataFrame()
    g = trades.groupby(col, observed=True)
    out = pd.DataFrame({"Trades": g.size(), "Wins": g["status"].apply(lambda s: (s == "WIN").sum()),
                        "Losses": g["status"].apply(lambda s: (s == "LOSS").sum()),
                        "Timed+": g["status"].apply(lambda s: (s == "TIMED+").sum()),
                        "Timed-": g["status"].apply(lambda s: (s == "TIMED-").sum()),
                        "Net opt pts (idx, after cost)": g["net_opt_pts"].sum().round(1),
                        "Net % (stocks, after cost)": g["net_pct"].sum().round(2)})
    out["Win % (target)"] = (100.0 * out["Wins"] / out["Trades"]).round(1)
    return out.reset_index()


def split_table(trades):
    """First half vs second half of the trading days: the quick out-of-sample check."""
    if trades.empty:
        return pd.DataFrame()
    days = sorted(trades["date"].unique())
    mid = days[len(days) // 2]
    rows = []
    for label, part in ((f"First half (to {mid})", trades[trades["date"] < mid]),
                        (f"Second half (from {mid})", trades[trades["date"] >= mid])):
        s = summarize(part)
        if s["trades"]:
            rows.append({"Period": label, "Trades": s["trades"], "Win % (target)": round(s["win_rate_target"], 1),
                         "Net opt pts (idx, after cost)": round(s["net_opt_pts"], 1), "Avg opt pts / index trade": round(s["avg_opt_pts"], 2),
                         "Net % (stocks, after cost)": round(s["net_pct_stocks"], 2)})
    return pd.DataFrame(rows)


def slot_table(trades):
    if trades.empty:
        return pd.DataFrame()
    m = trades["entry_time"].str[:2].astype(int) * 60 + trades["entry_time"].str[3:].astype(int)
    slot = pd.cut(m, [0, 9 * 60 + 20, 9 * 60 + 30, 10 * 60, 24 * 60], labels=["09:15-09:20", "09:20-09:30", "09:30-10:00", "after 10:00"], right=False)
    return group_table(trades.assign(entry_slot=slot), "entry_slot").rename(columns={"entry_slot": "Entry time"})


# --------------------------------------------------------------------------------------------------- Streamlit tab
def _worker(fn, box, kite, items, p, extra):
    try:
        box["result"] = fn(kite, items, p, progress=lambda t: box.__setitem__("progress", t),
                           stop=lambda: box.get("cancel", False), **extra)
        box["status"] = "done"
    except Exception as e:
        box["status"], box["error"] = "error", f"{type(e).__name__}: {str(e)[:200]}"


def _index_items(st, kite, index_config, picked):
    cache = st.session_state.setdefault("oc_index_tokens", {})
    items = []
    for name in picked:
        if name not in cache:
            exch, sym = index_config[name]["spot_key"].split(":", 1)
            tok = next((r["instrument_token"] for r in kite.instruments(exch) if r.get("tradingsymbol") == sym), None)
            cache[name] = tok
        if cache[name]:
            items.append((name, cache[name], True))
    return items


def render_tab(kite_mgr, index_config, stock_symbols):
    import streamlit as st
    st.subheader("Screener (Opening Candle Strategy)")
    st.caption("First 09:15 candle + Fib when the day opens near a daily pivot level. Indices and F&O stocks. "
               "Kite history only; option P&L is an index-points x delta estimate. Paper / research only: no orders are placed.")
    if not (getattr(kite_mgr, "is_authenticated", False) and getattr(kite_mgr, "kite", None) is not None):
        st.info("Log in to Kite Connect in the sidebar: this screener reads Kite's 1-minute and daily history.")
        return
    kite = kite_mgr.kite
    preset = st.radio("Strategy", list(PRESETS), horizontal=True, key="oc_preset",
                      help="Original = the screenshot rules. Reverse (suggested) = buy the retrace, with the filters, costs and daily caps "
                           "found in the one-year index log. Changing it reloads the settings below; you can still edit every value.")
    P, k = PRESETS[preset], f"_{list(PRESETS).index(preset)}"          # widget keys change with the preset so defaults reload
    all_idx = list(index_config)
    c1, c2 = st.columns([2, 1])
    picked = c1.multiselect("Indices", all_idx, default=[i for i in (PRESET_INDICES[preset] or all_idx) if i in all_idx], key="oc_indices" + k)
    use_stocks = c2.checkbox("Include F&O stocks", PRESET_INDICES[preset] is None, key="oc_stocks" + k)
    only = st.multiselect("Limit stocks (empty = all F&O stocks)", [s.replace(".NS", "") for s in stock_symbols], key="oc_only" + k) if use_stocks else []
    mode = st.radio("Mode", ["Latest session screener", "Backtest"], horizontal=True, key="oc_mode")
    days = 365
    if mode == "Backtest":
        days = st.number_input("Days of history", 30, 730, 365, key="oc_days",
                               help="1-minute history is fetched in 59-day pieces: all F&O stocks for a year takes roughly 10 minutes.")
    with st.expander("Strategy settings", expanded=False):
        p = dict(P)
        a, b, c, d = st.columns(4)
        p["near_pct"] = a.number_input("Open within pivot (%)", 0.01, 2.0, float(P["near_pct"]), 0.01, key="oc_near" + k)
        p["min_range_pct"] = b.number_input("Min 1st-candle range (%)", 0.0, 2.0, float(P["min_range_pct"]), 0.01, key="oc_minr" + k)
        p["first_minutes"] = c.selectbox("First candle (min)", [1, 3, 5, 15], key="oc_fm" + k)
        p["entry_cutoff"] = d.text_input("Entry until (HH:MM)", P["entry_cutoff"], key="oc_cut" + k)
        a, b, c, d = st.columns(4)
        p["entry_fib"] = a.number_input("Entry Fib", 0.05, 0.9, float(P["entry_fib"]), 0.01, key="oc_ef" + k)
        p["stop_fib"] = b.number_input("Stop Fib (reverse: target)", 0.1, 1.5, float(P["stop_fib"]), 0.01, key="oc_sf" + k)
        p["target_opt"] = c.number_input("Index target (option pts)", 1.0, 200.0, float(P["target_opt"]), 1.0, key="oc_to" + k)
        p["delta"] = d.number_input("ATM delta", 0.2, 0.9, float(P["delta"]), 0.05, key="oc_dl" + k)
        a, b, c, d = st.columns(4)
        p["reverse"] = a.checkbox("Reverse (buy the retrace)", bool(P["reverse"]), key="oc_rev" + k)
        p["stop_scale"] = b.number_input("Reverse stop = x old target distance", 0.2, 2.0, float(P["stop_scale"]), 0.1, key="oc_ss" + k,
                                         help="1.0 mirrors the old target (40 index points). Try 0.5-0.6 for a tighter stop.")
        p["max_hold_min"] = c.number_input("Time stop (min, 0 = off)", 0, 240, int(P["max_hold_min"]), 5, key="oc_hold" + k)
        p["tie"] = d.selectbox("Bar touches stop AND target", ["stop", "target", "skip"], key="oc_tie" + k,
                               help="stop = count a loss (conservative); target = count a win; skip = drop the trade as ambiguous.")
        a, b, c, d = st.columns(4)
        p["cost_opt"] = a.number_input("Index cost (option pts / trade)", 0.0, 10.0, float(P["cost_opt"]), 0.25, key="oc_co" + k,
                                       help="Round trip: spread + brokerage + taxes, in option points.")
        p["cost_pct"] = b.number_input("Stock cost (% / trade)", 0.0, 0.5, float(P["cost_pct"]), 0.005, key="oc_cp" + k)
        p["max_index_trades"] = c.number_input("Max index trades / day (0 = off)", 0, 6, int(P["max_index_trades"]), key="oc_mt" + k)
        p["stop_after_losses"] = d.number_input("Stop after N index losses (0 = off)", 0, 6, int(P["stop_after_losses"]), key="oc_sl" + k)
        a, b, c = st.columns(3)
        p["entry_mode"] = a.selectbox("Entry fill", ["touch", "confirm"], ["touch", "confirm"].index(P["entry_mode"]), key="oc_em" + k,
                                      help="touch = fill inside the bar that touches the level (stop in that bar counts, target does not). "
                                           "confirm = fill at that bar's close and judge only the bars after it (no guessing).")
        p["stop_rr"] = b.number_input("Stop = x target distance (0 = fixed)", 0.0, 3.0, float(P["stop_rr"]), 0.1, key="oc_rr" + k)
        p["min_reward_cost_x"] = c.number_input("Min reward / cost (x, 0 = off)", 0.0, 10.0, float(P["min_reward_cost_x"]), 0.5, key="oc_rc" + k)
        a, b, c = st.columns(3)
        p["stock_target_pct"] = a.number_input("Stock target (% of price)", 0.1, 5.0, float(P["stock_target_pct"]), 0.1, key="oc_stp" + k)
        p["exit_time"] = b.text_input("Time exit (HH:MM)", P["exit_time"], key="oc_exit" + k)
        p["skip_weekend"] = c.checkbox("Skip Sat/Sun special sessions", bool(P["skip_weekend"]), key="oc_wk" + k)
    box = st.session_state.setdefault("oc_box", {"status": "idle"})
    running = box.get("status") == "running"
    if st.button("Cancel" if running else "▶ Run", key="oc_run", type="primary"):
        if running:
            box["cancel"] = True
        else:
            try:
                items = _index_items(st, kite, index_config, picked)
                if use_stocks:
                    want = [s for s in stock_symbols if not only or s.replace(".NS", "") in only]
                    items += [(s.replace(".NS", ""), kite_mgr.get_instrument_token(s), False) for s in want]
                items = [i for i in items if i[1]]
            except Exception as e:
                st.error(f"Could not load Kite instruments: {type(e).__name__}: {str(e)[:150]}")
                items = []
            if items:
                box.clear()
                box.update(status="running", progress="starting", started=time.time(), mode=mode, n=len(items))
                fn, extra = (run_backtest, {"days": int(days)}) if mode == "Backtest" else (run_latest, {})
                threading.Thread(target=_worker, args=(fn, box, kite, items, p, extra), daemon=True).start()
                running = True
    if running:
        st.info(f"Running {box.get('mode')}: {box.get('progress')} · {time.time() - box.get('started', time.time()):.0f}s "
                f"of {box.get('n')} symbols (continues in the background; the page refreshes itself)")
        return
    if box.get("status") == "error":
        st.error(f"Failed: {box.get('error')}")
        return
    res = box.get("result")
    if not res:
        st.caption("Pick the universe and press Run.")
        return
    for n in res.get("notes", [])[:8]:
        st.caption(n)
    if box.get("mode") == "Backtest":
        _show_backtest(st, res)
    else:
        _show_latest(st, res)


def _show_latest(st, res):
    df = res["rows"]
    if df.empty:
        st.warning("No symbol opened near a pivot with a valid first candle in the latest session (or no data came back).")
        return
    st.markdown(f"**Latest session: {res['session']}**  ·  {len(df)} setups")
    order = {"OPEN": 0, "WAITING": 1, "WIN": 2, "LOSS": 3, "TIMED+": 4, "TIMED-": 4, "NO_ENTRY": 5, "AMBIG": 6}
    df = df.assign(_o=df["status"].map(order)).sort_values(["_o", "symbol"]).drop(columns="_o")
    cols = ["symbol", "type", "mode", "fc_colour", "side", "status", "pivot", "open_to_pivot", "fc_range", "entry", "stop", "target",
            "entry_time", "exit", "pts", "pnl_pct", "est_option_pts", "net_opt_pts", "net_pct"]
    st.dataframe(df[cols], hide_index=True, width="stretch")
    st.download_button("⬇️ Download (CSV)", df.to_csv(index=False).encode("utf-8"), "opening_candle_latest.csv", "text/csv", key="oc_dl_latest")
    st.caption("WAITING = valid setup, price has not yet retraced to the entry Fib level. OPEN = entered, stop and target not hit yet. "
               "NO_ENTRY = entry window closed without a touch.")


def _show_backtest(st, res):
    t = res["trades"]
    if t.empty:
        st.warning("No trades found. Widen 'Open within pivot (%)', the entry window or the history window.")
        return
    s = summarize(t)
    pr = res["params"]
    st.markdown(f"**{'Reverse' if pr.get('reverse') else 'Original'}** · costs: {pr['cost_opt']} option pts per index trade, "
                f"{pr['cost_pct']}% per stock trade · tie rule: {pr['tie']}")
    m = st.columns(6)
    m[0].metric("Trades", s["trades"]); m[1].metric("Target hit (wins)", s["wins"]); m[2].metric("Stopped (losses)", s["losses"])
    m[3].metric("Win rate (target)", f"{s['win_rate_target']:.1f}%")
    m[4].metric("Index net, after cost (option pts)", f"{s['net_opt_pts']:+.0f}")
    m[5].metric("Stocks net, after cost (%)", f"{s['net_pct_stocks']:+.1f}")
    st.caption(f"Timed exits +/-: {s['timed_plus']} / {s['timed_minus']}. Index trades: {s['index_trades']}, avg {s['avg_opt_pts']:+.2f} option pts each after cost "
               f"(before cost: {s['net_opt_pts_gross']:+.0f} total). Stock trades: {s['stock_trades']}, {s['net_pct_stocks_gross']:+.1f}% before cost. "
               "Net % is the underlying's move summed over trades, not capital.")
    sp = split_table(t)
    if not sp.empty:
        st.markdown("**First half vs second half** (a strategy tuned on one half should still work on the other)")
        st.dataframe(sp, hide_index=True, width="stretch")
    for title, tab in (("By entry time", slot_table(t)), ("By symbol", group_table(t, "symbol")), ("By pivot level", group_table(t, "pivot")),
                       ("By side", group_table(t, "side")), ("By month", group_table(t.assign(month=t["date"].str[:7]), "month"))):
        if not tab.empty:
            st.markdown(f"**{title}**")
            st.dataframe(tab, hide_index=True, width="stretch")
    with st.expander("Days skipped (why)"):
        st.dataframe(res["skips"], hide_index=True, width="stretch")
    st.markdown("**All trades**")
    st.dataframe(t, hide_index=True, width="stretch")
    st.download_button("⬇️ Download trades (CSV)", t.to_csv(index=False).encode("utf-8"), "opening_candle_backtest.csv", "text/csv", key="oc_dl_bt")
    st.caption("1-minute bars: when one bar touches both stop and target the 'tie' rule decides; the target is not checked on the entry bar. "
               "Fills are assumed exactly at the Fib level. Costs are a flat estimate: use real bid-ask spreads before trading.")
