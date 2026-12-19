"""Screener (15-min Renko Breakout): first 15-minute range + Renko-brick breakout, 0.25-delta OTM index options, F&O stocks optional.

Rules (CALL side shown; PUT is the exact mirror below the Low):
  1. First 15-minute candle (09:15-09:30) gives a High (H) and a Low (L). The Renko grid is anchored at that candle's close.
  2. From 09:30 price is watched on Renko bricks, built from 1-minute closes.
       indices : brick = `brick_opt` option points / `delta`  (5 / 0.25 = 20 index points)
       stocks  : brick = `brick_pct` % of the anchor price
  3. ENTRY = the first brick that CLOSES above H (buy CE) or below L (buy PE). Only until `entry_cutoff` (11:00).
     The fill is the close of the 1-minute bar that completed that brick, so nothing inside the entry bar is guessed.
  4. STOP (`sl_mode`):
       "prev5"  : beyond the extreme of the last CLOSED 5-minute candle before the entry, plus a small buffer
                  (`sl_buffer_bricks` x brick). It is never tighter than `stop_bricks` bricks. This keeps the stop out of normal noise.
       "brick"  : exactly `stop_bricks` bricks against the entry (the original 5 option points).
     If the stop would be wider than `max_stop_bricks` bricks the trade is skipped (status WIDE_STOP): the risk is too big for the target.
  5. TARGET = `target_bricks` bricks in favour (4 x 5 = 20 option points), or `target_rr` x the real risk if `target_rr` > 0.
  6. One trade per symbol per day. Anything open at `exit_time` (or after `max_hold_min`) closes at that bar's close (TIMED+ / TIMED-).
     A 1-minute bar that touches both stop and target is resolved by `tie` ("stop" = conservative default, "target", "skip").
Costs: `cost_opt` option points per index trade, `cost_pct` % per stock trade, subtracted in the net_* columns.
Option P&L is an estimate (index points x delta): no option history is used. Paper / research only, no orders are placed.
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

DEFAULTS = dict(
    range_minutes=15,
    brick_opt=5.0, delta=0.25,           # indices: one brick = brick_opt option points = brick_opt / delta index points
    brick_pct=0.2,                       # stocks: one brick = this % of the anchor price
    target_bricks=4.0, stop_bricks=1.0,  # 4 bricks = 20 option points, 1 brick = 5 option points on indices
    target_rr=0.0,                       # > 0: target = target_rr x the real risk (overrides target_bricks)
    sl_mode="prev5", sl_buffer_bricks=0.25, max_stop_bricks=5.0,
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


def evaluate_day(day, p=None, index=False, live=False):
    """One symbol, one session. `day`: DataFrame ts/open/high/low/close, 1-minute bars from 09:15.
    `live`=True while the session is running (no forced time exit: an open trade shows as OPEN, no entry yet as WAITING).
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
    brick = p["brick_opt"] / p["delta"] if index else anchor * p["brick_pct"] / 100.0
    if brick <= 0 or p["delta"] <= 0:
        return None, "bad_settings"
    lvl_up, lvl_dn = renko_levels(anchor, brick, H, L)
    base = dict(mode="Renko ORB", range_high=round(H, 2), range_low=round(L, 2), anchor=round(anchor, 2), brick=round(brick, 2),
                trigger_up=round(lvl_up, 2), trigger_dn=round(lvl_dn, 2), side="", entry=np.nan, stop=np.nan, target=np.nan,
                prev5_high=np.nan, prev5_low=np.nan, risk_opt=np.nan, reward_opt=np.nan, rr=np.nan,
                entry_time="", exit=np.nan, exit_hm="", status="", pts=0.0, pnl_pct=0.0,
                est_option_pts=np.nan, net_opt_pts=np.nan, net_pct=np.nan)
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
    if long:
        stop = fill - p["stop_bricks"] * brick
        if p["sl_mode"] == "prev5":
            stop = min(stop, p5_lo - buf)
        risk = fill - stop
    else:
        stop = fill + p["stop_bricks"] * brick
        if p["sl_mode"] == "prev5":
            stop = max(stop, p5_hi + buf)
        risk = stop - fill
    reward = p["target_rr"] * risk if p["target_rr"] > 0 else p["target_bricks"] * brick
    tgt = fill + reward if long else fill - reward
    d = p["delta"] if index else float("nan")
    base.update(side="LONG / CE" if long else "SHORT / PE", entry=round(fill, 2), stop=round(stop, 2), target=round(tgt, 2),
                prev5_high=round(p5_hi, 2), prev5_low=round(p5_lo, 2),
                risk_opt=round(risk * d, 2) if index else np.nan, reward_opt=round(reward * d, 2) if index else np.nan,
                rr=round(reward / risk, 2), entry_time=(rest["ts"].iloc[it] + pd.Timedelta(minutes=1)).strftime("%H:%M"))
    if p["max_stop_bricks"] and risk > p["max_stop_bricks"] * brick + 1e-9:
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
        per_day, counts = ocs._split_days(minutes), {}
        for d, g in per_day.items():
            res, why = evaluate_day(g, p, is_idx, live=False)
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
        res, _ = evaluate_day(per_day[d], p, is_idx, live=live)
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
    st.caption("First 15-minute range, then the first Renko brick that closes beyond it. 0.25-delta OTM options on indices; F&O stocks optional. "
               "Kite 1-minute history only: option P&L is an index-points x delta estimate. Paper / research only: no orders are placed.")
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
        p["brick_opt"] = a.number_input("Index brick (option pts)", 1.0, 50.0, float(D["brick_opt"]), 0.5, key="rk_bo")
        p["delta"] = b.number_input("Option delta (OTM)", 0.05, 0.9, float(D["delta"]), 0.05, key="rk_dl")
        p["brick_pct"] = c.number_input("Stock brick (% of price)", 0.02, 2.0, float(D["brick_pct"]), 0.02, key="rk_bp")
        p["range_minutes"] = d.selectbox("Opening range (min)", [5, 15, 30], 1, key="rk_rm")
        a, b, c, d = st.columns(4)
        p["target_bricks"] = a.number_input("Target (bricks)", 0.5, 20.0, float(D["target_bricks"]), 0.5, key="rk_tb")
        p["stop_bricks"] = b.number_input("Minimum stop (bricks)", 0.25, 10.0, float(D["stop_bricks"]), 0.25, key="rk_sb")
        p["target_rr"] = c.number_input("Target = x real risk (0 = use bricks)", 0.0, 10.0, float(D["target_rr"]), 0.5, key="rk_rr",
                                        help="Set 4 to keep a 4:1 reward-to-risk even when the stop is widened by the 5-minute candle.")
        p["tie"] = d.selectbox("Bar touches stop AND target", ["stop", "target", "skip"], key="rk_tie",
                               help="stop = count a loss (conservative); target = count a win; skip = drop the trade as ambiguous.")
        a, b, c, d = st.columns(4)
        p["sl_mode"] = a.selectbox("Stop placement", ["prev5", "brick"], key="rk_slm",
                                   help="prev5 = beyond the last closed 5-minute candle + buffer (never tighter than the minimum stop). "
                                        "brick = exactly the minimum stop in bricks.")
        p["sl_buffer_bricks"] = b.number_input("5-min stop buffer (bricks)", 0.0, 2.0, float(D["sl_buffer_bricks"]), 0.05, key="rk_buf")
        p["max_stop_bricks"] = c.number_input("Skip if stop wider than (bricks, 0 = off)", 0.0, 20.0, float(D["max_stop_bricks"]), 0.5, key="rk_ms")
        p["entry_cutoff"] = d.text_input("Entry until (HH:MM)", D["entry_cutoff"], key="rk_cut")
        a, b, c, d = st.columns(4)
        p["cost_opt"] = a.number_input("Index cost (option pts / trade)", 0.0, 10.0, float(D["cost_opt"]), 0.25, key="rk_co",
                                       help="Round trip: spread + brokerage + taxes, in option points.")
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
    cols = ["symbol", "type", "status", "side", "range_high", "range_low", "brick", "trigger_up", "trigger_dn", "entry", "stop", "target",
            "risk_opt", "reward_opt", "rr", "prev5_high", "prev5_low", "entry_time", "exit", "exit_hm", "pts", "est_option_pts", "net_opt_pts", "net_pct"]
    st.dataframe(df[cols], hide_index=True, width="stretch")
    st.download_button("⬇️ Download (CSV)", df.to_csv(index=False).encode("utf-8"), "renko_orb_latest.csv", "text/csv", key="rk_dl_latest")
    st.caption("WAITING = range set, no brick has closed beyond it yet (trigger_up / trigger_dn are the prices to watch). OPEN = entered, stop and target not hit. "
               "WIDE_STOP = breakout found but the 5-minute-candle stop is wider than allowed, so skipped. NO_ENTRY = entry window closed without a breakout.")


def _show_backtest(st, res):
    t = res["trades"]
    pr = res["params"]
    if t.empty:
        st.warning("No trades found. Widen the entry window, raise 'Skip if stop wider than', or lengthen the history.")
        return
    s = summarize(t)
    st.markdown(f"**Renko ORB** · stop: {pr['sl_mode']} (buffer {pr['sl_buffer_bricks']} brick, max {pr['max_stop_bricks'] or 'any'} bricks) · "
                f"costs: {pr['cost_opt']} option pts per index trade, {pr['cost_pct']}% per stock trade · tie rule: {pr['tie']}")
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
