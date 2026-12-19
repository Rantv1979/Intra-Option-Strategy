"""Screener (15-min Renko Breakout): first 15-minute range + Renko-brick breakout, ATM or OTM index options, F&O stocks optional.

Rules (CALL side shown; PUT is the exact mirror below the Low):
  1. First 15-minute candle (09:15-09:30) gives a High (H) and a Low (L). The Renko grid is anchored at that candle's close.
  2. From 09:30 price is watched on Renko bricks, built from 1-minute closes.
       indices : brick = `brick_idx` index points (20 = the old 5 option points at 0.25 delta; kept in INDEX points so the entry
                 signal is identical whether you buy the ATM or the OTM option)
       stocks  : brick = `brick_pct` % of the anchor price
  3. ENTRY = the first brick that CLOSES above H (buy CE) or below L (buy PE). Only until `entry_cutoff` (11:00).
     The fill is the close of the 1-minute bar that completed that brick, so nothing inside the entry bar is guessed.
  4. OPTION: `moneyness` "ATM" (delta 0.50) or "OTM" (delta 0.25). Option P&L = index points x delta (estimate, see below).
  5. SUPPORT / RESISTANCE on the 1-MINUTE chart (used when `sl_mode` / `tp_mode` = "sr", the default). Levels known at the entry bar's close:
       - 1-minute swing highs / lows (a bar whose high / low beats `sr_pivot_n` bars on each side; it only counts once those bars have closed),
       - the first-15-minute High / Low, today's high / low so far, the previous session's high / low (`sr_use_prev_day`).
     Any level can be support or resistance depending on which side of the entry it sits (a broken level flips role).
       STOP   = the NEAREST level behind the entry that gives at least `sr_min_risk_pct` % of price in risk, minus a buffer
                (`sl_buffer_bricks` x brick). Nearest valid level wider than `sr_max_risk_pct` % -> trade skipped (WIDE_STOP).
       TARGET = the NEAREST level ahead of the entry (minus `tp_buffer_bricks` x brick) that pays between `sr_min_rr` and `sr_max_rr` x
                the risk. No such level (price at the day's extreme) -> `sr_fallback_rr` x risk. The `sl_src` / `tp_src` columns say which
                kind of level was used ("range", "day", "prev_day", "swing", "min_risk", "rr_fallback").
     Legacy modes stay available: sl_mode "prev5" (last closed 5-minute candle) or "brick"; tp_mode "bricks" (`target_bricks`, or `target_rr`).
  6. One trade per symbol per day. Anything open at `exit_time` (or after `max_hold_min`) closes at that bar's close (TIMED+ / TIMED-).
     A 1-minute bar that touches both stop and target is resolved by `tie` ("stop" = conservative default, "target", "skip").
Costs: `cost_opt` option points per index trade, `cost_pct` % per stock trade, subtracted in the net_* columns.
Option P&L is an estimate (index points x a flat delta): no option history, theta, gamma or IV is used. Paper / research only, no orders are placed.
Pure logic (evaluate_day, summaries) is separate from Kite fetching and the Streamlit tab (render_tab).
"""
import math
import time
import threading
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import opening_candle_screener as ocs
from opening_candle_screener import IST, OPEN_M, CLOSE_M, _mins, _first_true

DELTA_BY_MONEYNESS = {"ATM": 0.50, "OTM": 0.25}      # assumed delta of the option bought; an estimate, not a market quote
DEFAULTS = dict(
    range_minutes=15,
    moneyness="ATM", delta=0.50,         # ATM 0.50 / OTM 0.25: option P&L = index points x delta
    brick_idx=20.0,                      # indices: one brick = this many INDEX points (20 = the old 5 option pts at 0.25 delta)
    brick_pct=0.2,                       # stocks: one brick = this % of the anchor price
    sl_mode="sr", tp_mode="sr",          # "sr" = 1-minute support / resistance; legacy: sl "prev5" / "brick", tp "bricks"
    sl_buffer_bricks=0.25,               # stop sits this far beyond the level (prev5 mode: beyond the 5-minute candle extreme)
    tp_buffer_bricks=0.10,               # target sits this far before the resistance / support, so a touch is enough to fill
    sr_pivot_n=5,                        # a 1-minute swing high / low must beat this many bars on each side
    sr_use_prev_day=True,                # add the previous session's high / low as levels
    sr_min_risk_pct=0.10, sr_max_risk_pct=0.35,   # stop distance limits, % of price (skip if the nearest valid support is wider)
    sr_min_rr=1.5, sr_max_rr=3.0, sr_fallback_rr=1.5,   # target must pay min..max x risk; fallback target = fallback x risk
    target_bricks=4.0, stop_bricks=1.0,  # legacy ("bricks" / "brick" modes): 4 bricks target, 1 brick minimum stop
    target_rr=0.0,                       # legacy: > 0 makes the "bricks" target = target_rr x the real risk
    max_stop_bricks=5.0,                 # legacy ("prev5"): skip if the stop is wider than this many bricks
    entry_cutoff="11:00", exit_time="15:15", max_hold_min=0,
    tie="stop", cost_opt=2.0, cost_pct=0.02, skip_weekend=True,
)
SKIP_STATUSES = ("NO_ENTRY", "WIDE_STOP", "AMBIG")


def renko_levels(anchor, brick, high, low):
    """Prices a Renko brick must CLOSE at to count as a breakout: first lattice level above `high` and below `low`.
    The lattice is anchor +/- k x brick, which is where Renko bricks always start and end."""
    up = anchor + (math.floor((high - anchor) / brick) + 1) * brick
    dn = anchor - (math.floor((anchor - low) / brick) + 1) * brick
    return up, dn


def _pivots(a, n, high=True):
    """Prices of swing highs (or lows) in `a`: a bar that beats `n` bars on the left (strictly) and `n` on the right.
    Every pivot returned already has its `n` right-hand bars inside `a`, so nothing is confirmed by future data."""
    a = np.asarray(a, float)
    if n < 1 or len(a) < 2 * n + 1:
        return []
    w = np.lib.stride_tricks.sliding_window_view(a, 2 * n + 1)
    c = w[:, n]
    ok = (c > w[:, :n].max(axis=1)) & (c >= w[:, n + 1:].max(axis=1)) if high else (c < w[:, :n].min(axis=1)) & (c <= w[:, n + 1:].min(axis=1))
    return [float(x) for x in c[ok]]


def sr_levels(day, upto, p, H, L, prev_day=None):
    """Support / resistance candidates [(price, source)] known at the close of bar `upto` (position in `day`; later bars are never read).
    Sources: range (first-15-minute H / L), day (high / low so far), prev_day (previous session high / low), swing (1-minute pivots)."""
    hi, lo = day["high"].to_numpy(float)[:upto + 1], day["low"].to_numpy(float)[:upto + 1]
    out = [(float(H), "range"), (float(L), "range"), (float(hi.max()), "day"), (float(lo.min()), "day")]
    seq_h, seq_l = hi, lo
    if p.get("sr_use_prev_day") and prev_day is not None and len(prev_day):
        ph, pl = prev_day["high"].to_numpy(float), prev_day["low"].to_numpy(float)
        out += [(float(ph.max()), "prev_day"), (float(pl.min()), "prev_day")]
        seq_h, seq_l = np.concatenate([ph, hi]), np.concatenate([pl, lo])
    n = int(p["sr_pivot_n"])
    out += [(x, "swing") for x in _pivots(seq_h, n, True)] + [(x, "swing") for x in _pivots(seq_l, n, False)]
    return out


def sr_stop(long, fill, levels, brick, p):
    """Nearest level behind the entry that leaves at least `sr_min_risk_pct` of risk after the buffer. Returns (stop, source)."""
    buf, min_r = p["sl_buffer_bricks"] * brick, fill * p["sr_min_risk_pct"] / 100.0
    cand = [((fill - (lv - buf)) if long else ((lv + buf) - fill), lv, src) for lv, src in levels if (lv < fill if long else lv > fill)]
    cand = [c for c in cand if c[0] >= min_r - 1e-9]
    if not cand:
        return (fill - min_r if long else fill + min_r), "min_risk"
    risk, lv, src = min(cand, key=lambda c: c[0])
    return (lv - buf if long else lv + buf), src


def sr_target(long, fill, risk, levels, brick, p):
    """Nearest level ahead of the entry (less a small buffer) that pays between `sr_min_rr` and `sr_max_rr` x risk, else the fallback R. Returns (reward, source)."""
    tbuf = p["tp_buffer_bricks"] * brick
    cand = [(((lv - tbuf) - fill) if long else (fill - (lv + tbuf)), src) for lv, src in levels if (lv > fill if long else lv < fill)]
    cand = [c for c in cand if p["sr_min_rr"] * risk - 1e-9 <= c[0] <= p["sr_max_rr"] * risk + 1e-9]
    return min(cand, key=lambda c: c[0]) if cand else (p["sr_fallback_rr"] * risk, "rr_fallback")


def evaluate_day(day, p=None, index=False, live=False, prev_day=None):
    """One symbol, one session. `day`: DataFrame ts/open/high/low/close, 1-minute bars from 09:15.
    `live`=True while the session is running (no forced time exit: an open trade shows as OPEN, no entry yet as WAITING).
    `prev_day`: the previous session's 1-minute bars (optional), only used for its high / low and its swing levels.
    Returns (result_dict, None) when the day has a valid range, else (None, reason)."""
    p = {**DEFAULTS, **(p or {})}
    if day is None or day.empty:
        return None, "no_data"
    day = day.reset_index(drop=True)
    t0 = day["ts"].iloc[0]
    if p["skip_weekend"] and t0.weekday() >= 5:
        return None, "weekend_session"
    m_all = (day["ts"].dt.hour * 60 + day["ts"].dt.minute).to_numpy()
    if m_all[0] > OPEN_M + 1:
        return None, "late_start"
    split_m = OPEN_M + int(p["range_minutes"])
    first, rest = day[m_all < split_m], day[m_all >= split_m]
    if len(first) < max(1, int(p["range_minutes"]) - 2):
        return None, "range_incomplete"
    H, L = float(first["high"].max()), float(first["low"].min())
    anchor = float(first["close"].iloc[-1])
    brick = p["brick_idx"] if index else anchor * p["brick_pct"] / 100.0
    if brick <= 0 or p["delta"] <= 0:
        return None, "bad_settings"
    lvl_up, lvl_dn = renko_levels(anchor, brick, H, L)
    base = dict(mode="Renko ORB", range_high=round(H, 2), range_low=round(L, 2), anchor=round(anchor, 2), brick=round(brick, 2),
                trigger_up=round(lvl_up, 2), trigger_dn=round(lvl_dn, 2), side="", entry=np.nan, stop=np.nan, target=np.nan,
                prev5_high=np.nan, prev5_low=np.nan, risk_opt=np.nan, reward_opt=np.nan, rr=np.nan,
                entry_time="", exit=np.nan, exit_hm="", status="", pts=0.0, pnl_pct=0.0,
                est_option_pts=np.nan, net_opt_pts=np.nan, net_pct=np.nan,
                option=(p["moneyness"] if index else ""), delta=(p["delta"] if index else np.nan), sl_src="", tp_src="")
    if rest.empty:
        return {**base, "status": "WAITING"}, None
    hi, lo, cl = rest["high"].to_numpy(float), rest["low"].to_numpy(float), rest["close"].to_numpy(float)
    mins = (rest["ts"].dt.hour * 60 + rest["ts"].dt.minute).to_numpy()
    cutoff_m, exit_m = _mins(p["entry_cutoff"]), _mins(p["exit_time"])
    ok = mins <= cutoff_m
    iu, idn = _first_true((cl >= lvl_up) & ok), _first_true((cl <= lvl_dn) & ok)
    if iu is None and idn is None:
        waiting = live and mins[-1] < cutoff_m
        return {**base, "status": "WAITING" if waiting else "NO_ENTRY"}, None
    long = idn is None or (iu is not None and iu < idn)
    it = iu if long else idn
    fill = float(cl[it])
    fill_end_m = int(mins[it]) + 1                                  # the brick completes when this 1-minute bar closes
    e = OPEN_M + ((fill_end_m - OPEN_M) // 5) * 5                   # end of the last CLOSED 5-minute candle (09:15 grid)
    p5 = day[(m_all >= e - 5) & (m_all < e)]
    if p5.empty:
        return None, "no_prev5_candle"
    p5_hi, p5_lo = float(p5["high"].max()), float(p5["low"].min())
    buf = p["sl_buffer_bricks"] * brick
    levels = sr_levels(day, int(rest.index[it]), p, H, L, prev_day) if "sr" in (p["sl_mode"], p["tp_mode"]) else []
    sl_src = tp_src = ""
    if p["sl_mode"] == "sr":
        stop, sl_src = sr_stop(long, fill, levels, brick, p)
    elif long:
        stop = fill - p["stop_bricks"] * brick
        if p["sl_mode"] == "prev5":
            stop = min(stop, p5_lo - buf)
    else:
        stop = fill + p["stop_bricks"] * brick
        if p["sl_mode"] == "prev5":
            stop = max(stop, p5_hi + buf)
    risk = (fill - stop) if long else (stop - fill)
    if p["tp_mode"] == "sr":
        reward, tp_src = sr_target(long, fill, risk, levels, brick, p)
    else:
        reward = p["target_rr"] * risk if p["target_rr"] > 0 else p["target_bricks"] * brick
        tp_src = "bricks"
    tgt = fill + reward if long else fill - reward
    d = p["delta"] if index else float("nan")
    base.update(side="LONG / CE" if long else "SHORT / PE", entry=round(fill, 2), stop=round(stop, 2), target=round(tgt, 2),
                prev5_high=round(p5_hi, 2), prev5_low=round(p5_lo, 2),
                risk_opt=round(risk * d, 2) if index else np.nan, reward_opt=round(reward * d, 2) if index else np.nan,
                rr=round(reward / risk, 2), sl_src=sl_src, tp_src=tp_src, entry_time=(rest["ts"].iloc[it] + pd.Timedelta(minutes=1)).strftime("%H:%M"))
    if p["sl_mode"] == "sr":
        too_wide = bool(p["sr_max_risk_pct"]) and risk > fill * p["sr_max_risk_pct"] / 100.0 + 1e-9
    else:
        too_wide = bool(p["max_stop_bricks"]) and risk > p["max_stop_bricks"] * brick + 1e-9
    if too_wide:
        return {**base, "status": "WIDE_STOP"}, None
    j0 = it + 1
    if j0 >= len(hi):
        return {**base, "status": "OPEN" if live else "NO_ENTRY"}, None
    h_, l_, c_, m_ = hi[j0:], lo[j0:], cl[j0:], mins[j0:]
    n = len(h_)
    big = n + 1
    s_mask = (l_ <= stop) if long else (h_ >= stop)
    t_mask = (h_ >= tgt) if long else (l_ <= tgt)
    x_mask = m_ >= exit_m
    if p["max_hold_min"]:
        x_mask = x_mask | (m_ >= fill_end_m + int(p["max_hold_min"]))
    s, t, x = (big if v is None else v for v in (_first_true(s_mask), _first_true(t_mask), _first_true(x_mask)))
    if s < big and s == t and s <= x:                                # one bar touched both levels
        rule = p["tie"]
        status = {"stop": "LOSS", "target": "WIN", "skip": "AMBIG"}[rule]
        k, px = s, (tgt if rule == "target" else stop)
    elif s < big and s < t and s <= x:
        k, px, status = s, stop, "LOSS"
    elif t < big and t < s and t <= x:
        k, px, status = t, tgt, "WIN"
    elif x < big:
        k, px, status = x, float(c_[x]), None
    else:
        k, px, status = n - 1, float(c_[-1]), ("OPEN" if live else None)
    if status == "AMBIG":
        return {**base, "status": "AMBIG"}, None
    pts = (px - fill) if long else (fill - px)
    if status is None:
        status = "TIMED+" if pts > 0 else "TIMED-"
    out = {**base, "status": status, "exit": round(px, 2), "exit_hm": rest["ts"].iloc[j0 + k].strftime("%H:%M"),
           "pts": round(pts, 2), "pnl_pct": round(pts / fill * 100.0, 3)}
    if index:
        out["est_option_pts"] = round(pts * p["delta"], 2)
        out["net_opt_pts"] = round(pts * p["delta"] - p["cost_opt"], 2)
    else:
        out["net_pct"] = round(pts / fill * 100.0 - p["cost_pct"], 3)
    return out, None


# ---------------------------------------------------------------------------------------------------- run modes
def run_backtest(kite, items, p, days=365, progress=None, stop=lambda: False, pace=0.36):
    """items: [(name, token, is_index)]. Returns dict(trades, skips, notes, params). Needs only 1-minute history."""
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
            minutes = ocs.fetch_minutes(kite, token, start, end, pace, stop)
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__}: {str(e)[:100]}")
            if type(e).__name__ == "TokenException":
                notes.append("Kite access token expired: log in again.")
                break
            continue
        if minutes.empty:
            notes.append(f"{name}: no history returned")
            continue
        per_day, counts, prev = ocs._split_days(minutes), {}, None
        for d, g in per_day.items():
            res, why = evaluate_day(g, p, is_idx, live=False, prev_day=prev)
            prev = g
            if res is None:
                counts[why] = counts.get(why, 0) + 1
            elif res["status"] in SKIP_STATUSES:
                key = {"NO_ENTRY": "no_breakout", "WIDE_STOP": "stop_too_wide", "AMBIG": "ambiguous_bar_skipped"}[res["status"]]
                counts[key] = counts.get(key, 0) + 1
            elif res["status"] != "WAITING":
                trades.append({"date": d, "symbol": name, "type": "Index" if is_idx else "Stock", **res})
        skips.append({"symbol": name, "days": len(per_day), **counts})
    tr = pd.DataFrame(trades)
    if not tr.empty:
        tr["date"] = tr["date"].astype(str)
        tr = tr.sort_values(["date", "entry_time", "symbol"]).reset_index(drop=True)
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
            minutes = ocs._norm(ocs._hist(kite, token, now - timedelta(days=6), now, "minute", pace), True)
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__}: {str(e)[:100]}")
            if type(e).__name__ == "TokenException":
                break
            continue
        if minutes.empty:
            continue
        per_day = ocs._split_days(minutes)
        d = max(per_day)
        live = d == now.date() and now.hour * 60 + now.minute < CLOSE_M + 1
        before = [k for k in per_day if k < d]
        res, _ = evaluate_day(per_day[d], p, is_idx, live=live, prev_day=per_day[max(before)] if before else None)
        if res:
            rows.append({"symbol": name, "type": "Index" if is_idx else "Stock", "date": d, **res})
    return {"rows": pd.DataFrame(rows), "notes": notes, "session": rows[0]["date"] if rows else None}


# ------------------------------------------------------------------------------------------------------ summaries
summarize = ocs.summarize
group_table = ocs.group_table
split_table = ocs.split_table


def slot_table(trades):
    if trades.empty:
        return pd.DataFrame()
    m = trades["entry_time"].str[:2].astype(int) * 60 + trades["entry_time"].str[3:].astype(int)
    slot = pd.cut(m, [0, 9 * 60 + 45, 10 * 60 + 15, 24 * 60], labels=["09:30-09:45", "09:45-10:15", "10:15-11:00"], right=False)
    return group_table(trades.assign(entry_slot=slot), "entry_slot").rename(columns={"entry_slot": "Entry time"})


def risk_stats(trades, p):
    """Real risk / reward on index trades and the win rate needed to break even after cost."""
    idx = trades[trades["type"] == "Index"]
    if idx.empty:
        return {}
    risk, reward = float(idx["risk_opt"].mean()), float(idx["reward_opt"].mean())
    cost = float(p["cost_opt"])
    return {"avg_risk_opt": risk, "avg_reward_opt": reward, "avg_rr": reward / risk if risk else float("nan"),
            "breakeven_win_pct": 100.0 * (risk + cost) / (risk + reward) if (risk + reward) else float("nan")}


def streaks(trades):
    """Max drawdown (option points, index trades, after cost) and longest losing run, in time order."""
    if trades.empty:
        return {}
    t = trades.sort_values(["date", "entry_time"])
    cum = t["net_opt_pts"].fillna(0).cumsum()
    dd = float((cum - cum.cummax().clip(lower=0)).min())
    run = best = 0
    for st_ in t["status"]:
        run = run + 1 if st_ in ("LOSS", "TIMED-") else 0
        best = max(best, run)
    return {"max_drawdown_opt": dd, "longest_losing_run": best}


# --------------------------------------------------------------------------------------------------- Streamlit tab
def render_tab(kite_mgr, index_config, stock_symbols):
    import streamlit as st
    st.subheader("Screener (15-min Renko Breakout)")
    st.caption("First 15-minute range, then the first Renko brick that closes beyond it. Stop and target sit on 1-minute support / resistance. "
               "ATM or OTM index options; F&O stocks optional. Kite 1-minute history only: option P&L is an index-points x delta estimate. "
               "Paper / research only: no orders are placed.")
    if not (getattr(kite_mgr, "is_authenticated", False) and getattr(kite_mgr, "kite", None) is not None):
        st.info("Log in to Kite Connect in the sidebar: this screener reads Kite's 1-minute history.")
        return
    kite = kite_mgr.kite
    all_idx = list(index_config)
    universe = st.radio("Universe", ["Indices (All)", "Stocks (F&O)", "Both"], horizontal=True, key="rk_universe",
                        help="Indices (All) = every index in the app (untick any below). Stocks = F&O stocks (limit them below or leave empty for all).")
    picked, only = [], []
    if universe in ("Indices (All)", "Both"):
        picked = st.multiselect("Indices", all_idx, default=all_idx, key="rk_indices")
    if universe in ("Stocks (F&O)", "Both"):
        only = st.multiselect("Limit stocks (empty = all F&O stocks)", [s.replace(".NS", "") for s in stock_symbols], key="rk_only")
    mode = st.radio("Mode", ["Latest session screener", "Backtest"], horizontal=True, key="rk_mode")
    days = 365
    if mode == "Backtest":
        days = st.number_input("Days of history", 30, 730, 365, key="rk_days",
                               help="1-minute history is fetched in 59-day pieces: all F&O stocks for a year takes roughly 10 minutes.")
    D = DEFAULTS
    with st.expander("Strategy settings", expanded=False):
        p = dict(D)
        a, b, c, d = st.columns(4)
        p["moneyness"] = a.selectbox("Option bought", list(DELTA_BY_MONEYNESS), 0, key="rk_mny",
                                     help="ATM (delta 0.50) moves about twice as many option points per index point as OTM (0.25), so the fixed cost per trade is a smaller share of the move.")
        p["delta"] = b.number_input("Assumed delta", 0.05, 0.95, float(DELTA_BY_MONEYNESS[p["moneyness"]]), 0.05, key="rk_dl_" + p["moneyness"],
                                    help="Option P&L = index points x this delta. It is an assumption, not a market quote.")
        p["brick_idx"] = c.number_input("Index brick (index pts)", 2.0, 200.0, float(D["brick_idx"]), 2.0, key="rk_bi",
                                        help="Entry grid only. 20 index points = the old 5 option points at 0.25 delta.")
        p["brick_pct"] = d.number_input("Stock brick (% of price)", 0.02, 2.0, float(D["brick_pct"]), 0.02, key="rk_bp")
        a, b, c, d = st.columns(4)
        p["range_minutes"] = a.selectbox("Opening range (min)", [5, 15, 30], 1, key="rk_rm")
        p["sl_mode"] = b.selectbox("Stop placement", ["sr", "prev5", "brick"], 0, key="rk_slm",
                                   help="sr = nearest 1-minute support / resistance behind the entry. prev5 = last closed 5-minute candle. brick = fixed minimum stop.")
        p["tp_mode"] = c.selectbox("Target placement", ["sr", "bricks"], 0, key="rk_tpm",
                                   help="sr = nearest 1-minute level ahead that pays at least the minimum R. bricks = fixed number of bricks (or x risk).")
        p["sl_buffer_bricks"] = d.number_input("Stop buffer (bricks)", 0.0, 2.0, float(D["sl_buffer_bricks"]), 0.05, key="rk_buf")
        if "sr" in (p["sl_mode"], p["tp_mode"]):
            a, b, c, d = st.columns(4)
            p["sr_pivot_n"] = a.number_input("Swing strength (1-min bars each side)", 2, 20, int(D["sr_pivot_n"]), 1, key="rk_pn")
            p["sr_min_risk_pct"] = b.number_input("Min stop (% of price)", 0.01, 2.0, float(D["sr_min_risk_pct"]), 0.01, key="rk_mnr")
            p["sr_max_risk_pct"] = c.number_input("Skip if stop wider than (% of price, 0 = off)", 0.0, 5.0, float(D["sr_max_risk_pct"]), 0.05, key="rk_mxr")
            p["tp_buffer_bricks"] = d.number_input("Target buffer (bricks)", 0.0, 2.0, float(D["tp_buffer_bricks"]), 0.05, key="rk_tbuf")
            a, b, c, d = st.columns(4)
            p["sr_min_rr"] = a.number_input("Min reward : risk", 0.5, 10.0, float(D["sr_min_rr"]), 0.25, key="rk_mnrr")
            p["sr_max_rr"] = b.number_input("Max reward : risk", 0.5, 20.0, float(D["sr_max_rr"]), 0.25, key="rk_mxrr")
            p["sr_fallback_rr"] = c.number_input("Fallback R (no level in range)", 0.5, 10.0, float(D["sr_fallback_rr"]), 0.25, key="rk_fbrr")
            p["sr_use_prev_day"] = d.checkbox("Include previous-day high / low", bool(D["sr_use_prev_day"]), key="rk_pd")
        if p["sl_mode"] != "sr" or p["tp_mode"] != "sr":
            a, b, c, d = st.columns(4)
            p["stop_bricks"] = a.number_input("Legacy: minimum stop (bricks)", 0.25, 10.0, float(D["stop_bricks"]), 0.25, key="rk_sb")
            p["target_bricks"] = b.number_input("Legacy: target (bricks)", 0.5, 20.0, float(D["target_bricks"]), 0.5, key="rk_tb")
            p["target_rr"] = c.number_input("Legacy: target = x real risk (0 = bricks)", 0.0, 10.0, float(D["target_rr"]), 0.5, key="rk_rr")
            p["max_stop_bricks"] = d.number_input("Legacy: skip if stop wider than (bricks, 0 = off)", 0.0, 20.0, float(D["max_stop_bricks"]), 0.5, key="rk_ms")
        a, b, c, d = st.columns(4)
        p["cost_opt"] = a.number_input("Index cost (option pts / trade)", 0.0, 10.0, float(D["cost_opt"]), 0.25, key="rk_co",
                                       help="Brokerage, taxes and slippage per round trip, in option points. It is a guess: check it against your own contract notes.")
        p["cost_pct"] = b.number_input("Stock cost (% / trade)", 0.0, 0.5, float(D["cost_pct"]), 0.005, key="rk_cp")
        p["exit_time"] = c.text_input("Time exit (HH:MM)", D["exit_time"], key="rk_exit")
        p["max_hold_min"] = d.number_input("Time stop (min, 0 = off)", 0, 240, int(D["max_hold_min"]), 5, key="rk_hold")
        p["skip_weekend"] = st.checkbox("Skip Sat/Sun special sessions", bool(D["skip_weekend"]), key="rk_wk")
    box = st.session_state.setdefault("rk_box", {"status": "idle"})
    running = box.get("status") == "running"
    if st.button("Cancel" if running else "▶ Run", key="rk_run", type="primary"):
        if running:
            box["cancel"] = True
        else:
            try:
                items = ocs._index_items(st, kite, index_config, picked) if picked else []
                if universe in ("Stocks (F&O)", "Both"):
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
                threading.Thread(target=ocs._worker, args=(fn, box, kite, items, p, extra), daemon=True).start()
                running = True
            else:
                st.warning("Nothing selected: pick at least one index or stock.")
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
        st.warning("No symbol had a complete first 15-minute range in the latest session (or no data came back).")
        return
    st.markdown(f"**Latest session: {res['session']}**  ·  {len(df)} symbols")
    order = {"OPEN": 0, "WAITING": 1, "WIN": 2, "LOSS": 3, "TIMED+": 4, "TIMED-": 4, "WIDE_STOP": 5, "NO_ENTRY": 6, "AMBIG": 7}
    df = df.assign(_o=df["status"].map(order)).sort_values(["_o", "symbol"]).drop(columns="_o")
    cols = ["symbol", "type", "status", "side", "option", "range_high", "range_low", "brick", "trigger_up", "trigger_dn", "entry", "stop", "target",
            "sl_src", "tp_src", "risk_opt", "reward_opt", "rr", "entry_time", "exit", "exit_hm", "pts", "est_option_pts", "net_opt_pts", "net_pct"]
    st.dataframe(df[cols], hide_index=True, width="stretch")
    st.download_button("⬇️ Download (CSV)", df.to_csv(index=False).encode("utf-8"), "renko_orb_latest.csv", "text/csv", key="rk_dl_latest")
    st.caption("WAITING = range set, no brick has closed beyond it yet (trigger_up / trigger_dn are the prices to watch). OPEN = entered, stop and target not hit. "
               "WIDE_STOP = breakout found but the nearest valid support / resistance stop is wider than allowed, so skipped. NO_ENTRY = entry window closed without a breakout. "
               "sl_src / tp_src = the kind of level the stop / target sits on.")


def _show_backtest(st, res):
    t = res["trades"]
    pr = res["params"]
    if t.empty:
        st.warning("No trades found. Widen the entry window, raise 'Skip if stop wider than', or lengthen the history.")
        return
    s = summarize(t)
    cap = (f"max {pr['sr_max_risk_pct'] or 'any'}% of price" if pr["sl_mode"] == "sr" else f"max {pr['max_stop_bricks'] or 'any'} bricks")
    st.markdown(f"**Renko ORB** · option: {pr['moneyness']} (delta {pr['delta']}) · stop: {pr['sl_mode']} (buffer {pr['sl_buffer_bricks']} brick, {cap}) · "
                f"target: {pr['tp_mode']} · costs: {pr['cost_opt']} option pts per index trade, {pr['cost_pct']}% per stock trade · tie rule: {pr['tie']}")
    if "tp_src" in t and (t["tp_src"] == "rr_fallback").any():
        st.caption(f"{100.0 * (t['tp_src'] == 'rr_fallback').mean():.0f}% of targets had no support / resistance level in range and used the fallback R "
                   f"(see the tp_src column).")
    m = st.columns(6)
    m[0].metric("Trades", s["trades"]); m[1].metric("Target hit (wins)", s["wins"]); m[2].metric("Stopped (losses)", s["losses"])
    m[3].metric("Win rate (target)", f"{s['win_rate_target']:.1f}%")
    m[4].metric("Index net, after cost (option pts)", f"{s['net_opt_pts']:+.0f}")
    m[5].metric("Stocks net, after cost (%)", f"{s['net_pct_stocks']:+.1f}")
    rs, sk = risk_stats(t, pr), streaks(t)
    if rs:
        st.caption(f"Index trades: average risk {rs['avg_risk_opt']:.1f} / reward {rs['avg_reward_opt']:.1f} option pts (1 : {rs['avg_rr']:.1f}). "
                   f"Win rate needed to break even after cost: {rs['breakeven_win_pct']:.0f}%. Compare it with the win rate above.")
    if sk:
        st.caption(f"Worst drawdown {sk['max_drawdown_opt']:+.0f} option pts (index trades), longest losing run {sk['longest_losing_run']}. "
                   f"Timed exits +/-: {s['timed_plus']} / {s['timed_minus']}. Before cost: {s['net_opt_pts_gross']:+.0f} option pts, {s['net_pct_stocks_gross']:+.1f}% on stocks. "
                   "Net % is the underlying's move summed over trades, not capital.")
    sp = split_table(t)
    if not sp.empty:
        st.markdown("**First half vs second half** (a strategy tuned on one half should still work on the other)")
        st.dataframe(sp, hide_index=True, width="stretch")
    for title, tab in (("By entry time", slot_table(t)), ("By symbol", group_table(t, "symbol")),
                       ("By side", group_table(t, "side")), ("By month", group_table(t.assign(month=t["date"].str[:7]), "month"))):
        if not tab.empty:
            st.markdown(f"**{title}**")
            st.dataframe(tab, hide_index=True, width="stretch")
    with st.expander("Days skipped (why)"):
        st.dataframe(res["skips"], hide_index=True, width="stretch")
    st.markdown("**All trades**")
    st.dataframe(t, hide_index=True, width="stretch")
    st.download_button("⬇️ Download trades (CSV)", t.to_csv(index=False).encode("utf-8"), "renko_orb_backtest.csv", "text/csv", key="rk_dl_bt")
