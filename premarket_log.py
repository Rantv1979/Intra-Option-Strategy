"""Forward paper log for the pre-market gap rules. Nothing here places an order.

Each trading day (after 15:35 IST) the app reads that day's gap cases (1.25-1.5% gap, from Kite daily candles = the 9:08 equilibrium open),
works out which rules would have fired and what they returned (open -> close, in the rule's own direction), and appends them to
data/premarket_paper_log.csv. The rules are FIXED here, so every day after FORWARD_FROM is genuine out-of-sample evidence.
"""
import os
import pandas as pd

FORWARD_FROM = "2026-12-14"          # rules frozen on 2026-12-12 (a Saturday): the first trading day after is the first forward day
LOG_NAME = "premarket_paper_log.csv"
COLS = ["date", "symbol", "side", "gap_pct", "open", "close", "level", "pivot", "near", "brk", "conf", "ret_open_close", "ret_after15", "tr_entry", "tr_sl", "tr_exit", "tr_reason", "tr_ret", "tr_r", "logged_on"]

# name -> (description, test on a log row)
RULES = {
    "A  Gap-down near S1-S3 -> LONG": ("candidate from the 6-month study: opens near a support level after a gap-down; buy at open, sell at close",
                                       lambda r: r["side"] == "DOWN" and str(r["level"]).startswith("S") and bool(r["near"])),
    "B  Gap-up near R1-R3 -> SHORT": ("mirror image; the 6-month study showed it losing, tracked to confirm",
                                      lambda r: r["side"] == "UP" and str(r["level"]).startswith("R") and bool(r["near"])),
    "C  Pivot-reversal confirmed": ("near a level, broke it early, first 15-min candle confirmed; return measured from the 15-min close to the day close",
                                    lambda r: bool(r["conf"])),
    "E  YOUR RULE: enter at the break, stop = day high/low, exit at the 15-min close": (
        "enter as soon as a 1-minute candle in the first minute closes through the nearest pivot level against the gap (gap-up SHORT, gap-down LONG); "
        "stop-loss = the day's high (short) / low (long) at that moment; exit at the close of the 9:15-9:30 candle or at the stop",
        lambda r: not pd.isna(r.get("tr_ret"))),
    "D  Every gap case (fade)": ("baseline: fade every 1.25-1.5% gap, open to close", lambda r: True),
}


def log_path(folder):
    return os.path.join(folder, LOG_NAME)


def load(folder):
    p = log_path(folder)
    if not os.path.exists(p):
        return pd.DataFrame(columns=COLS)
    try:
        return pd.read_csv(p).reindex(columns=COLS)
    except Exception:
        return pd.DataFrame(columns=COLS)


def logged_dates(folder):
    d = load(folder)
    return set(d["date"].astype(str)) if len(d) else set()


def append_rows(folder, rows, logged_on):
    """rows = StudyJob rows. Adds the ones not already in the log (key: symbol + date). Returns how many were added."""
    if not rows:
        return 0
    new = pd.DataFrame(rows)
    for c in COLS:
        if c not in new:
            new[c] = None
    new["logged_on"] = str(logged_on)
    new = new[COLS]
    old = load(folder)
    if len(old):
        have = set(zip(old["symbol"], old["date"].astype(str)))
        new = new[[(s, str(d)) not in have for s, d in zip(new["symbol"], new["date"])]]
    if new.empty:
        return 0
    os.makedirs(folder, exist_ok=True)
    out = pd.concat([old, new], ignore_index=True) if len(old) else new
    out = out.reindex(columns=COLS)
    out.to_csv(log_path(folder), index=False)
    return len(new)


def rule_return(name, row):
    """The paper result of a rule for one row, in % (positive = rule made money), or None when the row has no result."""
    v = row["ret_after15"] if name.startswith("C") else row.get("tr_ret") if name.startswith("E") else row["ret_open_close"]
    return None if pd.isna(v) else float(v)


def scoreboard(df, cost_pct=0.1):
    """Per rule: days, trades, win %, average %, average after cost, and the same split into in-sample (before FORWARD_FROM) and forward."""
    out = []
    if df is None or df.empty:
        return out
    df = df.copy()
    df["date"] = df["date"].astype(str)
    for name, (desc, test) in RULES.items():
        sel = df[[bool(test(r)) for _, r in df.iterrows()]]
        for label, part in (("forward", sel[sel["date"] >= FORWARD_FROM]), ("before rules were frozen", sel[sel["date"] < FORWARD_FROM])):
            vals = [rule_return(name, r) for _, r in part.iterrows()]
            vals = [x for x in vals if x is not None]
            out.append({"rule": name, "period": label, "days": int(part["date"].nunique()), "trades": len(vals),
                        "win": (100.0 * sum(1 for x in vals if x > 0) / len(vals)) if vals else None,
                        "avg": (sum(vals) / len(vals)) if vals else None,
                        "avg_net": (sum(vals) / len(vals) - cost_pct) if vals else None})
    return out
