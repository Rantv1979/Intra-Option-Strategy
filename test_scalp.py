"""Tests for the 5-minute scalp setup (option_chain.scalp_view / scalp_research / SignalBook.maybe_issue_scalp). Run: python3 test_scalp.py ."""
import sys, datetime as dt
sys.path.insert(0, sys.argv[1])
import pandas as pd, option_chain as oc
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
def T(h, m, s=0, d=2): return dt.datetime(2026, 12, d, h, m, s, tzinfo=IST)     # Dec 2 2026 = Wednesday
OK = []
def check(name, cond):
    assert cond, name
    OK.append(name)

def build(moves, start_px=25000.0, wick=0.0002):
    """Candles from a list of per-bar % moves: 29 warm-up bars on the previous day, then today from 9:15. Returns (candles, start_times)."""
    times = [dt.datetime(2026, 12, 1, 13, 5) + dt.timedelta(minutes=5 * k) for k in range(29)]
    times += [dt.datetime(2026, 12, 2, 9, 15) + dt.timedelta(minutes=5 * k) for k in range(len(moves) - 29)]
    out, px = [], start_px
    for t, m in zip(times, moves):
        o, px = px, px * (1 + m / 100)
        out.append({"date": t, "open": o, "high": max(o, px) * (1 + wick), "low": min(o, px) * (1 - wick), "close": px})
    return out

PX0 = 81500.0
# 29 warm-up bars + 14 trend bars today (+0.05% each), 2 pullback bars, 1 trigger bar
def scene(moves, **kw):
    cs = build(moves, PX0, **kw)
    return cs, cs[-1]["date"] + dt.timedelta(minutes=5, seconds=20)            # 20 s after the last candle closed
UP = [0.05] * 43 + [-0.10, -0.10, 0.16]
DN = [-0.05] * 43 + [0.10, 0.10, -0.16]
cs, now = scene(UP)
v = oc.scalp_view(cs, now)
check("bullish pullback trigger", v["status"] == "TRIGGER" and v["signal"] == "BULLISH" and v["option_type"] == "CE" and v["trend"] == "UP")
check("trigger carries age and an index stop below the pullback low", v["age_s"] == 20.0 and v["invalid"] < min(c["low"] for c in cs[-3:]) + 1e-9 and v["invalid"] < v["last"])
cd, nd = scene(DN)
vd = oc.scalp_view(cd, nd)
check("bearish mirror", vd["status"] == "TRIGGER" and vd["signal"] == "BEARISH" and vd["option_type"] == "PE" and vd["invalid"] > vd["last"])
vf = oc.scalp_view(cs, cs[-1]["date"] + dt.timedelta(minutes=2))
check("the candle still forming is never used", vf["status"] != "TRIGGER" and vf["bars"] == len(cs) - 1)
check("no pullback, no scalp", oc.scalp_view(*(lambda c, n: (c, n))(*scene([0.05] * 46)))["status"] == "NO PULLBACK")
deep = oc.scalp_view(*scene([0.05] * 43 + [-0.25, -0.25, 0.30]))
check("a pullback that breaks EMA21 is not a scalp", deep["status"] in ("TOO DEEP", "NO TREND") and deep["signal"] is None)
check("weak pullback candle (no strong close back through EMA9) waits", oc.scalp_view(*scene([0.05] * 43 + [-0.10, -0.10, 0.02]))["status"] == "PULLBACK")
check("stretched trigger candle is too late", oc.scalp_view(*scene([0.05] * 43 + [-0.10, -0.10, 0.60]))["status"] == "STRETCHED")
check("flat market has no trend", oc.scalp_view(*scene([0.0] * 46))["status"] == "NO TREND")
check("a bigger index scale needs a bigger range", oc.scalp_view(cs, now, 5.0)["status"] == "TOO QUIET")
check("stale candles", oc.scalp_view(cs, now + dt.timedelta(minutes=30))["status"] == "STALE")
check("too few candles", oc.scalp_view(cs[-20:], now)["status"] == "NO DATA" and oc.scalp_view([], now)["reason"] == "no candles")
check("bad scale falls back to 1", oc.scalp_view(cs, now, 0)["status"] == "TRIGGER")

# ---------------------------------------------------------------- research (same fixtures as test_calls.py)
def mk_chain(pe_atm=270.0, ce_atm=250.0, spread=0.5, atm=83500, name="SENSEX", lot=20):
    rows = []
    for s_ in range(atm - 300, atm + 401, 100):
        for t in ("CE", "PE"):
            ltp = pe_atm if (t == "PE" and s_ == atm) else ce_atm if (t == "CE" and s_ == atm) else 150.0
            rows.append({"strike": float(s_), "type": t, "symbol": f"{name}26D03{s_}{t}", "lot": lot, "ltp": ltp, "oi": 1_000_000,
                         "quote_age_s": 5.0, "spread_pct": spread, "i_price_chg_pct": 3.0, "price_chg_pct": 3.0,
                         "i_oi_chg_pct": 1.0, "moneyness": "ATM" if s_ == atm else "X"})
    return pd.DataFrame(rows)
bull = {"direction": "BULLISH", "strength": "Moderate", "score": 1.0, "basis": "vs previous day", "support": 83000., "resistance": 84000., "pcr": 1.2}
bear = dict(bull, direction="BEARISH", score=-1.0, pcr=0.8)
fut_bull = {"status": "VALID", "direction": "BULLISH", "label": "Long Build-up", "basis_used": "intraday", "vs_vwap_pct": 0.05}
vix_ok = {"ltp": 14.0, "change_pct": 0.5}
spot, atm, exp = 83585., 83500., dt.date(2026, 12, 3)
ch = mk_chain()
sc = dict(v, age_s=30.0, invalid=83400.)
lab = lambda r, l: next(x for x in r["checks"] if x["label"] == l)
r = oc.scalp_research(sc, bull, ch, spot, atm, {"direction": "NONE"}, fut_bull)
check("full scalp research passes", r["passed"] and r["direction"] == "BULLISH" and r["soft_total"] == 4 and r["soft_need"] == 2)
check("old trigger is refused", not oc.scalp_research(dict(sc, age_s=200.0), bull, ch, spot, atm, None, fut_bull)["passed"]
      and "too old" in oc.scalp_research(dict(sc, age_s=200.0), bull, ch, spot, atm, None, fut_bull)["waiting"])
check("no trigger, no research", not oc.scalp_research(dict(sc, status="PULLBACK", signal=None, option_type=None), bull, ch, spot, atm, None, fut_bull)["passed"])
check("against 15-minute momentum is refused", not oc.scalp_research(sc, bull, ch, spot, atm, {"direction": "BEARISH"}, fut_bull)["passed"])
check("against a strong OI view is refused", not oc.scalp_research(sc, dict(bear, strength="Strong"), ch, spot, atm, None, fut_bull)["passed"])
r_sp = oc.scalp_research(sc, bull, mk_chain(spread=1.2), spot, atm, None, fut_bull)
check("scalp spread limit (1.0%) is tighter than the 1.5% of the other setups", not r_sp["passed"] and "spread" in r_sp["waiting"].lower()
      and oc.research(bull, mk_chain(spread=1.2), spot, atm, {"direction": "BULLISH", "roc_pct": .2, "ext_pct": .1, "min_roc": .12, "max_ext": .5, "orb_break": "above", "open_chg_pct": .3}, {"agree": 4, "total": 5}, fut_bull, vix_ok)["passed"])
check("no room to the next level is refused", not oc.scalp_research(sc, dict(bull, resistance=83600.), ch, spot, atm, None, fut_bull)["passed"])
check("only one supporting check agrees: refused", not oc.scalp_research(sc, dict(bull, direction="NEUTRAL / RANGE", strength="Weak", pcr=0.8), mk_chain(), spot, atm, None, dict(fut_bull, direction="BEARISH"))["passed"])

# ---------------------------------------------------------------- SignalBook
b = oc.SignalBook()
def issue(now, scx=sc, **kw):
    return b.maybe_issue_scalp("SENSEX", exp, scx, bull, kw.get("chain", ch), spot, atm, 100, now, kw.get("mom"), fut_bull, vix_ok)
check("no scalp before 9:35", issue(T(9, 31)) is None)
s1 = issue(T(10, 41))
check("scalp issued", s1 and s1["setup"] == oc.SCALP_SETUP and s1["type"] == "CE" and s1["id"].endswith("-S") and s1["strike"] == 83500)
check("scalp levels: entry 250, SL 15% = 212.5, T1 +1R = 287.5, T2 +1.5R = 306.25", (s1["entry"], s1["sl"], s1["t1"], s1["t2"]) == (250, 212.5, 287.5, 306.25))
check("scalp record keeps the time stop and trigger key", s1["max_hold_s"] == oc.SCALP_MAX_HOLD_S and s1["entry_ts"] and s1["scalp_key"].startswith("SENSEX-2026-12-02"))
check("a scalp does not use up the 15-minute momentum cooldown", "SENSEX" not in b._last_call_ts and "SENSEX" in b._last_scalp_ts)
check("one open call per index", issue(T(10, 46), dict(sc, candle_start="2026-12-02 10:40")) is None)
b.update("SENSEX", mk_chain(ce_atm=290), 83700., bull, T(10, 44), {"direction": "BEARISH"})
check("T1 moves the stop to cost; a 15-minute momentum flip does NOT close a scalp",
      b.signals[0]["status"].startswith("OPEN (T1") and b.signals[0]["sl_now"] == 250)
b.update("SENSEX", mk_chain(ce_atm=270), 83650., dict(bear, strength="Strong"), T(10, 50), {"direction": "BEARISH"})
check("neither does an opposite OI build-up", b.signals[0]["status"].startswith("OPEN"))
b.update("SENSEX", mk_chain(ce_atm=270), 83650., bull, T(11, 7), None)
check("time stop closes the scalp after 25 minutes", b.signals[0]["status"] == "SCALP TIME EXIT" and b.signals[0]["pnl_gross_per_lot"] == 400)
check("same trigger candle is never traded twice", issue(T(11, 8)) is None)
bc = oc.SignalBook()
ic = lambda t, cs_: bc.maybe_issue_scalp("SENSEX", exp, dict(sc, candle_start=cs_), bull, ch, spot, atm, 100, t, None, fut_bull, vix_ok)
c1 = ic(T(10, 41), "2026-12-02 10:35"); bc.update("SENSEX", mk_chain(ce_atm=200), 83500., bull, T(10, 42), None)
check("cooldown: a new trigger 3 minutes after the last scalp is refused", c1 and bc.signals[0]["status"] == "SL HIT" and ic(T(10, 44), "2026-12-02 10:40") is None)
check("...and accepted after 5 minutes", ic(T(10, 47), "2026-12-02 10:40") is not None)
s2 = issue(T(11, 14), dict(sc, candle_start="2026-12-02 11:10"))
check("after the cooldown the next trigger is traded on the next strike", s2 and s2["strike"] == 83400)
def with_ltp(strike, ltp, typ="CE"):
    c_ = mk_chain(); c_.loc[(c_.strike == strike) & (c_.type == typ), "ltp"] = ltp
    return c_
check("s2 levels come from its own entry (ITM-1 at 150): T2 = 183.75", (s2["entry"], s2["t2"]) == (150, 183.75))
b.update("SENSEX", with_ltp(83400., 190.), 83700., bull, T(11, 18), None)
check("scalp T2 target", b.signals[1]["status"] == "TARGET 2")
s3 = issue(T(11, 40), dict(sc, candle_start="2026-12-02 11:30"))
check("third scalp goes to the next strike", s3 and s3["strike"] == 83300)
b.update("SENSEX", with_ltp(83300., 100.), 83450., bull, T(11, 45), None)
check("scalp premium stop", b.signals[2]["status"] == "SL HIT")
check("scalp daily cap (3) holds", issue(T(12, 30), dict(sc, candle_start="2026-12-02 12:20")) is None and "cap" in (b._scalp_blocked("SENSEX", exp, T(12, 30)) or ""))
b2 = oc.SignalBook()
b2.signals = [dict(setup=oc.SCALP_SETUP, date="2026-12-02", index="SENSEX", status="SL HIT", pnl_per_lot=-300.0)] * 2
check("pause after two losing scalps", "paused" in (b2._scalp_blocked("SENSEX", exp, T(12, 0)) or ""))
b3 = oc.SignalBook()
check("no new scalp after 14:30", b3.maybe_issue_scalp("SENSEX", exp, sc, bull, ch, spot, atm, 100, T(14, 40), None, fut_bull, vix_ok) is None and not oc.in_scalp_window(T(14, 40)))
check("weekend is outside the window", not oc.in_scalp_window(T(10, 0, d=5)))
check("momentum calls are not blocked by scalp history", b.maybe_issue("SENSEX", exp, bear, mk_chain(), spot, atm, 100, T(13, 0),
      {"direction": "BEARISH", "roc_pct": -0.2, "ext_pct": -0.1, "min_roc": 0.12, "max_ext": 0.5, "orb_break": "below", "open_chg_pct": -0.3},
      {"agree": 4, "total": 5}, fut={"status": "VALID", "direction": "BEARISH", "label": "Short Build-up", "basis_used": "i", "vs_vwap_pct": -0.05}, vix=vix_ok) is None)   # first scan only starts the 60 s confirm timer
check("restart keeps the scalp cooldown separate", (lambda r_: "SENSEX" in r_._last_scalp_ts and "SENSEX" not in r_._last_call_ts)(
      (lambda x: (x.signals.extend(b.signals), x._restore_state(), x)[2])(oc.SignalBook())))

print(f"SCALP TESTS OK ({len(OK)} checks)")
