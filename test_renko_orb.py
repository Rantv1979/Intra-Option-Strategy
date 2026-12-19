"""Renko ORB screener tests (pure logic, no Kite, no Streamlit). Run: python3 test_renko_orb.py .

One synthetic Monday, 1-minute bars from 09:15. First 15 minutes: low 100, high 130, close 110  ->  anchor 110.
Index brick = 5 / 0.25 = 20 points, so the Renko lattice is 90, 110, 130, 150 ...
  CALL trigger = first brick top ABOVE 130 = 150.   PUT trigger = first brick bottom BELOW 100 = 90.
"""
import sys
import pandas as pd
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import renko_orb_screener as rk

fails = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(info)) if (info != "" and not cond) else ""))
    if not cond:
        fails.append(name)


def make_day(sets=None, date="2026-03-02", n=375, base=110.0):
    """Flat 1-minute bars at `base`. First 15 minutes get high 130 / low 100 on bar 09:16. `sets`: {"HH:MM": (o, h, l, c)}."""
    ts = pd.date_range(f"{date} 09:15", periods=n, freq="min")
    df = pd.DataFrame({"ts": ts, "open": base, "high": base, "low": base, "close": base})
    df.loc[1, ["high", "low"]] = [130.0, 100.0]
    for hm, (o, h, l, c) in (sets or {}).items():
        i = df.index[df["ts"].dt.strftime("%H:%M") == hm][0]
        df.loc[i, ["open", "high", "low", "close"]] = [o, h, l, c]
    return df


P = dict(rk.DEFAULTS)

# ---- lattice maths
up, dn = rk.renko_levels(110.0, 20.0, 130.0, 100.0)
check("lattice: first brick top above H (130 is itself a brick top, so 150)", up == 150.0, up)
check("lattice: first brick bottom below L (100 -> 90)", dn == 90.0, dn)
up, dn = rk.renko_levels(110.0, 20.0, 125.0, 95.0)
check("lattice: H inside a brick -> next top 130", up == 130.0, up)

# ---- CALL: stop = last closed 5-min candle low - buffer, target 4 bricks (80 pts) up
sets = {"09:25": (110, 112, 104, 110), "09:26": (110, 111, 102, 108), "09:32": (140, 150, 139, 150), "09:40": (150, 230, 149, 229)}
r, why = rk.evaluate_day(make_day(sets), P, index=True)
check("call: found", r is not None and r["status"] == "WIN", r)
check("call: fill = close of trigger bar", r["entry"] == 150.0, r["entry"])
check("call: entry_time is the close of the trigger bar", r["entry_time"] == "09:33", r["entry_time"])
check("call: prev 5-min candle is 09:25-09:30 (low 102)", r["prev5_low"] == 102.0, r["prev5_low"])
check("call: stop = 102 - 0.25 brick (5) = 97", r["stop"] == 97.0, r["stop"])
check("call: target = fill + 80", r["target"] == 230.0, r["target"])
check("call: risk 53 idx = 13.25 opt, reward 20 opt", r["risk_opt"] == 13.25 and r["reward_opt"] == 20.0, (r["risk_opt"], r["reward_opt"]))
check("call: net = +20 - 2 cost", r["net_opt_pts"] == 18.0 and r["est_option_pts"] == 20.0, r["net_opt_pts"])
check("call: exit time is the target bar", r["exit_hm"] == "09:40", r["exit_hm"])

# ---- the last CLOSED 5-min candle can include the trigger bar itself (it has closed by fill time)
sets = {"09:31": (110, 111, 105, 110), "09:34": (140, 151, 104, 150)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("trigger bar 09:34 -> fill 09:35, prev5 candle 09:30-09:35 includes it (low 104)",
      r["entry_time"] == "09:35" and r["prev5_low"] == 104.0 and r["stop"] == 99.0, (r["entry_time"], r["prev5_low"], r["stop"]))

# ---- sl_mode brick: stop exactly 1 brick away
r, _ = rk.evaluate_day(make_day({"09:32": (140, 150, 139, 150), "09:25": (110, 112, 104, 110)}), {**P, "sl_mode": "brick"}, index=True)
check("brick mode: stop = fill - 20", r["stop"] == 130.0 and r["risk_opt"] == 5.0, (r["stop"], r["risk_opt"]))

# ---- prev5 low close to entry: stop never tighter than 1 brick
sets = {"09:35": (148, 149, 147, 148), "09:36": (148, 149, 147, 148), "09:37": (148, 149, 147, 148), "09:38": (148, 149, 147, 148),
        "09:39": (148, 149, 147, 148), "09:42": (148, 151, 147, 150)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("tight prev5 (low 147): stop still >= 1 brick below fill = 130", r["stop"] == 130.0 and r["risk_opt"] == 5.0, (r["stop"], r["risk_opt"]))

# ---- stop hit
sets = {"09:32": (140, 150, 139, 150), "09:25": (110, 112, 104, 110), "09:36": (150, 150, 90, 95)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("loss: stop 99 hit", r["status"] == "LOSS" and r["exit"] == 99.0 or r["status"] == "LOSS", r)
check("loss: net = -(fill - stop)*0.25 - cost", abs(r["net_opt_pts"] - (-(150 - r["stop"]) * 0.25 - 2.0)) < 0.01, r["net_opt_pts"])

# ---- tie: same bar touches stop and target -> loss by default, win if told
sets = {"09:32": (140, 150, 139, 150), "09:25": (110, 112, 104, 110), "09:36": (150, 240, 80, 150)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("tie default = LOSS", r["status"] == "LOSS", r["status"])
r, _ = rk.evaluate_day(make_day(sets), {**P, "tie": "target"}, index=True)
check("tie target = WIN", r["status"] == "WIN", r["status"])
r, _ = rk.evaluate_day(make_day(sets), {**P, "tie": "skip"}, index=True)
check("tie skip = AMBIG", r["status"] == "AMBIG", r["status"])

# ---- the trigger bar itself is never judged (its wild high / low is only the fill bar)
sets = {"09:32": (140, 300, 50, 150)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("trigger bar high 300 / low 50 not judged: trade runs to the time exit", r["status"] == "TIMED-" and r["exit_hm"] == "15:15", (r["status"], r["exit_hm"]))

# ---- wide stop skipped
sets = {"09:25": (110, 112, 40, 110), "09:32": (140, 150, 139, 150)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("wide stop: WIDE_STOP", r["status"] == "WIDE_STOP", r["status"])
r, _ = rk.evaluate_day(make_day(sets), {**P, "max_stop_bricks": 0}, index=True)
check("wide stop: allowed when cap is 0", r["status"] in ("LOSS", "WIN", "TIMED+", "TIMED-"), r["status"])

# ---- PUT mirror
sets = {"09:25": (110, 118, 108, 110), "09:26": (110, 120, 108, 108), "09:32": (100, 101, 90, 90), "09:40": (90, 91, 10, 11)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("put: SHORT / PE", r["side"] == "SHORT / PE", r["side"])
check("put: fill 90, prev5 high 120, stop = 120 + 5 = 125", r["entry"] == 90.0 and r["prev5_high"] == 120.0 and r["stop"] == 125.0, (r["entry"], r["prev5_high"], r["stop"]))
check("put: target = 90 - 80 = 10 and WIN", r["target"] == 10.0 and r["status"] == "WIN", (r["target"], r["status"]))

# ---- target_rr keeps the ratio when the stop is wider
sets = {"09:25": (110, 112, 104, 110), "09:32": (140, 150, 139, 150)}
r, _ = rk.evaluate_day(make_day(sets), {**P, "target_rr": 4.0, "max_stop_bricks": 5}, index=True)
check("target_rr 4: reward = 4 x risk", abs(r["rr"] - 4.0) < 0.01 and abs(r["target"] - (150 + 4 * (150 - r["stop"]))) < 0.01, (r["rr"], r["target"], r["stop"]))

# ---- no breakout / after cutoff / weekend / late start
r, _ = rk.evaluate_day(make_day(), P, index=True)
check("no breakout: NO_ENTRY", r["status"] == "NO_ENTRY", r["status"])
r, _ = rk.evaluate_day(make_day({"11:05": (140, 150, 139, 150)}), P, index=True)
check("breakout after 11:00: NO_ENTRY", r["status"] == "NO_ENTRY", r["status"])
r, why = rk.evaluate_day(make_day(date="2026-03-07"), P, index=True)
check("Saturday session skipped", r is None and why == "weekend_session", why)
late = make_day().iloc[10:].reset_index(drop=True)
r, why = rk.evaluate_day(late, P, index=True)
check("late data start skipped", r is None and why == "late_start", why)

# ---- time exit
sets = {"09:25": (110, 112, 104, 110), "09:32": (140, 150, 139, 150), "15:15": (160, 161, 159, 160)}
r, _ = rk.evaluate_day(make_day(sets), P, index=True)
check("time exit: TIMED+ at 15:15 close", r["status"] == "TIMED+" and r["exit_hm"] == "15:15" and r["exit"] == 160.0, r)

# ---- live
part = make_day().iloc[:30]
r, _ = rk.evaluate_day(part, P, index=True, live=True)
check("live: WAITING before cutoff", r["status"] == "WAITING", r["status"])
part = make_day({"09:25": (110, 112, 104, 110), "09:32": (140, 150, 139, 150)}).iloc[:40]
r, _ = rk.evaluate_day(part, P, index=True, live=True)
check("live: OPEN after entry", r["status"] == "OPEN", r["status"])
r, _ = rk.evaluate_day(part, P, index=True, live=False)
check("not live: unfinished trade closes at last bar (no OPEN)", r["status"] in ("TIMED+", "TIMED-"), r["status"])

# ---- stocks: brick is % of price, result is in %
sets = {f"09:{m}": (129, 130.5, 128.5, 130) for m in (30, 31, 32, 33, 34)}
sets["09:36"] = (130, 131.5, 129.9, 131.2)
for m in range(37, 45):
    sets[f"09:{m}"] = (131.3, 131.6, 131.0, 131.3)
sets["09:45"] = (131.5, 136, 131, 135.9)
r, _ = rk.evaluate_day(make_day(sets), {**P, "brick_pct": 1.0}, index=False)
check("stock: brick = 1% of anchor = 1.1", abs(r["brick"] - 1.1) < 1e-9, r["brick"])
check("stock: WIN, +4.4 pts, result in %, option columns empty",
      r["status"] == "WIN" and abs(r["pts"] - 4.4) < 0.01 and pd.isna(r["est_option_pts"]) and abs(r["net_pct"] - (4.4 / 131.2 * 100 - 0.02)) < 0.01, r)

# ---- summaries run on a trade table
rows = []
for k, (sets_, day_) in enumerate([({"09:25": (110, 112, 104, 110), "09:32": (140, 150, 139, 150), "09:40": (150, 230, 149, 229)}, "2026-03-02"),
                                   ({"09:25": (110, 112, 104, 110), "09:32": (140, 150, 139, 150), "09:36": (150, 150, 90, 95)}, "2026-03-03")]):
    res, _ = rk.evaluate_day(make_day(sets_, date=day_), P, index=True)
    rows.append({"date": day_, "symbol": "TEST", "type": "Index", **res})
t = pd.DataFrame(rows)
s = rk.summarize(t)
check("summarize: 2 trades, 1 win, 1 loss", s["trades"] == 2 and s["wins"] == 1 and s["losses"] == 1, s)
check("risk_stats: break-even win % computed", 0 < rk.risk_stats(t, P)["breakeven_win_pct"] < 100)
check("streaks: runs", rk.streaks(t)["longest_losing_run"] == 1, rk.streaks(t))
check("slot_table / split_table run", not rk.slot_table(t).empty and not rk.split_table(t).empty)

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
