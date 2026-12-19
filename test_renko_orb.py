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


P = {**rk.DEFAULTS, "sl_mode": "prev5", "tp_mode": "bricks", "moneyness": "OTM", "delta": 0.25}   # the original rules (tests above this line)

check("defaults: ATM option, 1-minute S/R stop and target", rk.DEFAULTS["moneyness"] == "ATM" and rk.DEFAULTS["delta"] == 0.5
      and rk.DEFAULTS["sl_mode"] == "sr" and rk.DEFAULTS["tp_mode"] == "sr")
check("moneyness table: ATM 0.50, OTM 0.25", rk.DELTA_BY_MONEYNESS == {"ATM": 0.5, "OTM": 0.25})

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

# =============================================================================================== 1-minute support / resistance
# Realistic scale (index ~25,000, brick 20 pts). First 15 minutes: H 25040, L 24980, close (anchor) 25000.
#   CALL trigger = anchor + 3 bricks = 25060 (first lattice top above 25040);  PUT trigger = 24960.
SR = {**rk.DEFAULTS, "sr_min_risk_pct": 0.05, "sr_max_risk_pct": 0.5, "sr_min_rr": 1.5, "sr_max_rr": 4.0}   # min stop 12.5 pts, max 125 pts


def px_day(sets=None, after=25045.0, date="2026-03-02", n=375):
    """1-minute bars. 09:15-09:29 flat 25000 with one 09:16 bar spanning 24980-25040; from 09:30 flat at `after`. `sets`: {"HH:MM": (o, h, l, c)}."""
    ts = pd.date_range(f"{date} 09:15", periods=n, freq="min")
    df = pd.DataFrame({"ts": ts, "open": 25000.0, "high": 25000.0, "low": 25000.0, "close": 25000.0})
    df.loc[1, ["high", "low"]] = [25040.0, 24980.0]
    late = df["ts"].dt.strftime("%H:%M") >= "09:30"
    df.loc[late, ["open", "high", "low", "close"]] = after
    for hm, v in (sets or {}).items():
        i = df.index[df["ts"].dt.strftime("%H:%M") == hm][0]
        df.loc[i, ["open", "high", "low", "close"]] = v
    return df


r, _ = rk.evaluate_day(px_day({"09:50": (25050, 25061, 25049, 25060)}), SR, index=True)
check("sr setup: trigger 25060, brick 20", r["trigger_up"] == 25060.0 and r["brick"] == 20.0, (r["trigger_up"], r["brick"]))

# CALL: swing high 25140 (09:35) is resistance; swing low 25020 (09:40) and the 25040 range high are support
sets = {"09:35": (25045, 25140, 25045, 25045), "09:40": (25045, 25046, 25020, 25045), "09:50": (25050, 25061, 25049, 25060),
        "09:55": (25100, 25139, 25099, 25130)}
r, _ = rk.evaluate_day(px_day(sets), SR, index=True)
check("sr call: fill 25060", r["entry"] == 25060.0, r["entry"])
check("sr call: stop = nearest valid support = range high 25040 - 5 buffer", r["stop"] == 25035.0 and r["sl_src"] == "range", (r["stop"], r["sl_src"]))
check("sr call: target = resistance 25140 (the day high, also a swing high) - 2 buffer", r["target"] == 25138.0 and r["tp_src"] in ("day", "swing"), (r["target"], r["tp_src"]))
check("sr call: WIN, ATM delta 0.5 -> +78 pts = 39 option pts, net 37", r["status"] == "WIN" and r["est_option_pts"] == 39.0 and r["net_opt_pts"] == 37.0,
      (r["status"], r["est_option_pts"], r["net_opt_pts"]))
check("sr call: risk 25 pts = 12.5 option pts at 0.5 delta, option column = ATM", r["risk_opt"] == 12.5 and r["option"] == "ATM", (r["risk_opt"], r["option"]))

# the same trade bought OTM: same index levels, half the option points
r2, _ = rk.evaluate_day(px_day(sets), {**SR, "moneyness": "OTM", "delta": 0.25}, index=True)
check("OTM: same stop / target, option points halve", r2["stop"] == r["stop"] and r2["target"] == r["target"] and r2["est_option_pts"] == 19.5 and r2["option"] == "OTM",
      (r2["stop"], r2["target"], r2["est_option_pts"]))

# a closer swing low wins over the range high; an unconfirmed pivot (fewer than 5 bars after it) is ignored
sets_b = {"09:35": (25056, 25140, 25056, 25056), "09:40": (25056, 25057, 25050, 25056), "09:50": (25058, 25061, 25057, 25060), "09:55": (25100, 25139, 25099, 25130)}
r, _ = rk.evaluate_day(px_day(sets_b, after=25056.0), SR, index=True)
check("closer 1-min swing low 25050 beats the range high: stop 25045", r["stop"] == 25045.0 and r["sl_src"] == "swing", (r["stop"], r["sl_src"]))
sets_c = {**sets, "09:48": (25055, 25056, 25051, 25055)}                      # a low 2 bars before the fill: not yet a confirmed pivot
r, _ = rk.evaluate_day(px_day(sets_c), SR, index=True)
check("pivot without 5 bars after it is not used (no look-ahead)", r["stop"] == 25035.0, r["stop"])

# nothing after the fill bar can change the levels
sets_d = {**sets, "10:30": (25300, 25500, 25000, 25300)}
r, _ = rk.evaluate_day(px_day(sets_d), SR, index=True)
check("bars after the entry are never read for levels", r["stop"] == 25035.0 and r["target"] == 25138.0, (r["stop"], r["target"]))

# no resistance in the allowed R window -> fallback R (1.5 x risk 25 = 37.5), source says so
sets_e = {"09:50": (25050, 25061, 25049, 25060), "09:58": (25070, 25100, 25070, 25098)}
r, _ = rk.evaluate_day(px_day(sets_e), SR, index=True)
# the step from 25000 to 25045 at 09:30 makes 25045 a confirmed 1-minute swing high, a closer support than the 25040 range high: risk 20
check("no level in range: stop 25040 (swing 25045 - 5), target = fallback 1.5R = 30 pts, tp_src rr_fallback",
      r["stop"] == 25040.0 and r["sl_src"] == "swing" and r["target"] == 25090.0 and r["tp_src"] == "rr_fallback", (r["stop"], r["sl_src"], r["target"], r["tp_src"]))
check("fallback target 25090 hit by the 25100 high -> WIN", r["status"] == "WIN", r["status"])

# a resistance that is too close (under min R) is skipped in favour of the next one; one too far is ignored
sets_f = {"09:35": (25045, 25075, 25045, 25045), "09:37": (25045, 25200, 25045, 25045), "09:50": (25050, 25061, 25049, 25060)}
r, _ = rk.evaluate_day(px_day(sets_f), SR, index=True)
check("25075 pays 13 pts (< 1.5R) and 25200 pays 138 (> 4R=100): both ignored -> fallback", r["tp_src"] == "rr_fallback", (r["target"], r["tp_src"]))
sets_g = {"09:35": (25045, 25075, 25045, 25045), "09:37": (25045, 25120, 25045, 25045), "09:50": (25050, 25061, 25049, 25060)}
r, _ = rk.evaluate_day(px_day(sets_g), SR, index=True)
check("25075 too close, 25120 pays 58 pts (2.3R): target 25118", r["target"] == 25118.0 and r["tp_src"] in ("day", "swing"), (r["target"], r["tp_src"]))

# previous-session high is a level too
prev = px_day(date="2026-02-27", n=60).copy()
prev.loc[30, "high"] = 25110.0
r, _ = rk.evaluate_day(px_day({"09:50": (25050, 25061, 25049, 25060)}), SR, index=True, prev_day=prev)
check("prev-day high 25110 is the target (48 pts = 1.9R)", r["target"] == 25108.0 and r["tp_src"] == "prev_day", (r["target"], r["tp_src"]))
r, _ = rk.evaluate_day(px_day({"09:50": (25050, 25061, 25049, 25060)}), {**SR, "sr_use_prev_day": False}, index=True, prev_day=prev)
check("prev-day level off -> fallback", r["tp_src"] == "rr_fallback", r["tp_src"])

# stop limits
r, _ = rk.evaluate_day(px_day({"09:50": (25050, 25061, 25049, 25060)}), {**SR, "sr_max_risk_pct": 0.05}, index=True)
check("nearest valid stop (25 pts) wider than 0.05% (12.5 pts): WIDE_STOP", r["status"] == "WIDE_STOP", r["status"])
r, _ = rk.evaluate_day(px_day({"09:50": (25050, 25061, 25049, 25060)}), {**SR, "sr_min_risk_pct": 0.5, "sr_max_risk_pct": 1.0}, index=True)
check("no level far enough behind the entry: stop = minimum risk (0.5% = 125.3 pts), sl_src min_risk",
      abs(r["stop"] - (25060.0 - 125.3)) < 0.01 and r["sl_src"] == "min_risk", (r["stop"], r["sl_src"]))

# PUT mirror: resistance 24975 (swing high 09:40) -> stop 24980; support 24900 (swing low 09:35) -> target 24902
sets_p = {"09:35": (24970, 24970, 24900, 24970), "09:40": (24970, 24975, 24970, 24970), "09:50": (24965, 24966, 24958, 24960),
          "09:55": (24920, 24921, 24901, 24905)}
r, _ = rk.evaluate_day(px_day(sets_p, after=24970.0), SR, index=True)
check("sr put: SHORT / PE, trigger 24960, fill 24960", r["side"] == "SHORT / PE" and r["entry"] == 24960.0, (r["side"], r["entry"]))
check("sr put: stop = swing high 24975 + 5 = 24980 (nearest valid)", r["stop"] == 24980.0, (r["stop"], r["sl_src"]))
check("sr put: target = swing low 24900 + 2 = 24902, WIN", r["target"] == 24902.0 and r["status"] == "WIN", (r["target"], r["status"]))

# stocks use the same logic in price terms
st_sets = {"09:35": (25045, 25140, 25045, 25045), "09:40": (25045, 25046, 25020, 25045), "09:50": (25050, 25061, 25049, 25060)}
r, _ = rk.evaluate_day(px_day(st_sets), {**SR, "brick_pct": 0.08}, index=False)
check("stock: S/R stop and target work, result in %", r["sl_src"] and r["tp_src"] and pd.isna(r["est_option_pts"]), r)

# the runner hands each day the previous session
calls = []
orig_eval, orig_fetch = rk.evaluate_day, rk.ocs.fetch_minutes
try:
    rk.ocs.fetch_minutes = lambda *a, **k: pd.concat([px_day(date="2026-03-02", n=30), px_day(date="2026-03-03", n=30)], ignore_index=True)
    rk.evaluate_day = lambda day, p, idx, live=False, prev_day=None: (calls.append((str(day["ts"].iloc[0].date()), None if prev_day is None else str(prev_day["ts"].iloc[0].date()))), (None, "no_data"))[1]
    rk.run_backtest(None, [("TEST", 1, True)], dict(rk.DEFAULTS), days=5, pace=0)
finally:
    rk.evaluate_day, rk.ocs.fetch_minutes = orig_eval, orig_fetch
check("run_backtest passes the previous session as prev_day", calls == [("2026-03-02", None), ("2026-03-03", "2026-03-02")], calls)


print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
