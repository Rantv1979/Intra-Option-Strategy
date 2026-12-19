#!/usr/bin/env python3
"""
NIFTY first-candle + Fib + Pivot backtest (rules read from the TradingView screenshot).

RULES (mirror for longs)
  1. Daily Traditional pivots (P, R1-R4, S1-S4) from the PREVIOUS day's H/L/C (TradingView "Pivots Traditional Auto").
  2. Day must OPEN within --near points of any pivot level.
  3. First candle (09:15, length --first-secs; if data is 1-min the first bar is used) sets the bias:
       red first candle   -> SHORT (buy ATM PE)
       green first candle -> LONG  (buy ATM CE)
  4. Fib drawn on the first candle (red: 1 = high, 0 = low).
       ENTRY  = 0.236 retrace of the first candle (red: low + 0.236*range)   [first touch after the candle, before --entry-cutoff]
       STOP   = 0.618 retrace of the first candle
       TARGET = entry -/+ (--target-opt / --delta) index points  (default 20 option pts / 0.5 delta = 40 index pts)
  5. One trade per day. If a bar touches both stop and target, the STOP is assumed first (conservative).
     Unfilled targets are closed at --exit-time and counted separately as TIMED.

Option P&L is APPROXIMATED as index points * delta (no option history is used).

USAGE
  python nifty_first_candle_backtest.py --csv nifty_1m.csv
  python nifty_first_candle_backtest.py --kite-fetch nifty_1m.csv      # needs KITE_API_KEY / KITE_ACCESS_TOKEN, then run above
CSV columns: time, open, high, low, close  (TradingView export or any OHLC file; epoch seconds or ISO time).
"""
import argparse, os, sys
import pandas as pd

IST = "Asia/Kolkata"


def load(path):
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    tcol = next(c for c in ("time", "datetime", "date", "timestamp") if c in df.columns)
    t = df[tcol]
    if pd.api.types.is_numeric_dtype(t):
        t = pd.to_datetime(t, unit="s", utc=True)
    else:
        t = pd.to_datetime(t, utc=False)
    t = t.dt.tz_convert(IST) if t.dt.tz is not None else t.dt.tz_localize(IST)
    df = df.assign(ts=t)[["ts", "open", "high", "low", "close"]].sort_values("ts").reset_index(drop=True)
    df["day"] = df.ts.dt.date
    return df


def kite_fetch(out):
    from kiteconnect import KiteConnect  # pip install kiteconnect
    import datetime as dt
    k = KiteConnect(api_key=os.environ["KITE_API_KEY"])
    k.set_access_token(os.environ["KITE_ACCESS_TOKEN"])
    end, rows = dt.datetime.now(), []
    start = end - dt.timedelta(days=370)
    while start < end:                       # minute data is capped at 60 days per request
        chunk_end = min(start + dt.timedelta(days=59), end)
        rows += k.historical_data(256265, start, chunk_end, "minute")   # 256265 = NIFTY 50
        start = chunk_end + dt.timedelta(days=1)
    d = pd.DataFrame(rows).rename(columns={"date": "time"})
    d.to_csv(out, index=False)
    print("saved", len(d), "bars to", out)


def pivots(h, l, c):
    p = (h + l + c) / 3
    return {"P": p, "R1": 2*p - l, "S1": 2*p - h,
            "R2": p + (h - l), "S2": p - (h - l),
            "R3": h + 2*(p - l), "S3": l - 2*(h - p),
            "R4": 3*p + (h - 3*l), "S4": 3*p - (3*h - l)}


def run(df, a):
    last = df.ts.max()
    df = df[df.ts > last - pd.Timedelta(days=365)]
    days = sorted(df.day.unique())
    daily = df.groupby("day").agg(h=("high", "max"), l=("low", "min"), c=("close", "last"))
    bar = df.ts.diff().dropna().median().total_seconds()
    first_len = pd.Timedelta(seconds=max(a.first_secs, bar))
    trades, skipped = [], {"no_prev_day": 0, "not_near_pivot": 0, "range_too_small": 0, "no_entry": 0}
    for i, d in enumerate(days):
        if i == 0:
            skipped["no_prev_day"] += 1; continue
        x = df[df.day == d]
        x = x[x.ts.dt.time >= pd.Timestamp("09:15").time()]
        if x.empty: continue
        t0 = x.ts.iloc[0]
        fc = x[x.ts < t0 + first_len]
        rest = x[x.ts >= t0 + first_len]
        pv = pivots(*daily.loc[days[i-1], ["h", "l", "c"]])
        o = fc.open.iloc[0]
        lvl, dist = min(((k, abs(o - v)) for k, v in pv.items()), key=lambda z: z[1])
        if dist > a.near: skipped["not_near_pivot"] += 1; continue
        H, L, C = fc.high.max(), fc.low.min(), fc.close.iloc[-1]
        rng = H - L
        if rng < a.min_range or C == o: skipped["range_too_small"] += 1; continue
        short = C < o
        f = lambda r: (L + r*rng) if short else (H - r*rng)       # fib level, 0 = first-candle extreme
        entry, stop = f(a.entry_fib), f(a.stop_fib)
        tgt_pts = a.target_opt / a.delta
        tgt = entry - tgt_pts if short else entry + tgt_pts
        cutoff = pd.Timestamp(a.entry_cutoff).time(); exit_t = pd.Timestamp(a.exit_time).time()
        pos, res = None, None
        for r in rest.itertuples():
            tm = r.ts.time()
            if pos is None:
                if tm > cutoff: break
                if (short and r.high >= entry) or (not short and r.low <= entry):
                    pos = r.ts
                    # same-bar check after fill (conservative: stop first)
                else:
                    continue
            hit_stop = (r.high >= stop) if short else (r.low <= stop)
            hit_tgt = (r.low <= tgt) if short else (r.high >= tgt)
            if hit_stop: res = ("LOSS", stop); break
            if hit_tgt: res = ("WIN", tgt); break
            if tm >= exit_t:
                px = r.close; pnl = (entry - px) if short else (px - entry)
                res = ("TIMED+" if pnl > 0 else "TIMED-", px); break
        if pos is None: skipped["no_entry"] += 1; continue
        if res is None:                      # ran out of bars
            px = rest.close.iloc[-1]; pnl = (entry - px) if short else (px - entry)
            res = ("TIMED+" if pnl > 0 else "TIMED-", px)
        idx_pts = (entry - res[1]) if short else (res[1] - entry)
        trades.append(dict(date=d, side="SHORT/PE" if short else "LONG/CE", pivot=lvl, open_to_pivot=round(dist, 1),
                           fc_range=round(rng, 1), entry_time=pos.time(), entry=round(entry, 2), stop=round(stop, 2),
                           target=round(tgt, 2), exit=round(res[1], 2), result=res[0],
                           index_pts=round(idx_pts, 1), est_option_pts=round(idx_pts * a.delta, 1)))
    return pd.DataFrame(trades), skipped, len(days) - 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv"); ap.add_argument("--kite-fetch")
    ap.add_argument("--near", type=float, default=40, help="max |open - pivot level| in index points")
    ap.add_argument("--first-secs", type=int, default=30)
    ap.add_argument("--min-range", type=float, default=15, help="min first-candle range (index pts)")
    ap.add_argument("--entry-fib", type=float, default=0.236)
    ap.add_argument("--stop-fib", type=float, default=0.618)
    ap.add_argument("--target-opt", type=float, default=20, help="target in ATM option points")
    ap.add_argument("--delta", type=float, default=0.5)
    ap.add_argument("--entry-cutoff", default="11:00"); ap.add_argument("--exit-time", default="15:15")
    ap.add_argument("--out", default="trade_log.csv")
    a = ap.parse_args()
    if a.kite_fetch: return kite_fetch(a.kite_fetch)
    if not a.csv: sys.exit("give --csv")
    t, sk, n = run(load(a.csv), a)
    print(f"Trading days tested: {n}   skipped: {sk}")
    if t.empty: print("No trades."); return
    t.to_csv(a.out, index=False)
    w, l = (t.result == "WIN").sum(), (t.result == "LOSS").sum()
    tp, tm = (t.result == "TIMED+").sum(), (t.result == "TIMED-").sum()
    print(f"Trades {len(t)} | WIN {w} | LOSS {l} | TIMED+ {tp} | TIMED- {tm}")
    print(f"Win rate (target hit / all)       : {w/len(t):.1%}")
    print(f"Win rate (all profitable / all)   : {(w+tp)/len(t):.1%}")
    print(f"Est. net option points            : {t.est_option_pts.sum():.1f}   avg/trade {t.est_option_pts.mean():.2f}")
    print("\nBy pivot level:\n", t.groupby("pivot").result.value_counts().unstack(fill_value=0))
    print("\nBy side:\n", t.groupby("side").result.value_counts().unstack(fill_value=0))
    print("\nLog saved to", a.out)


if __name__ == "__main__":
    main()
