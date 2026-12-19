import sys, datetime as dt, tempfile, os
sys.path.insert(0, sys.argv[1])
import pandas as pd, option_chain as oc
oc.PAUSE_AFTER_LOSSES = 99   # the flow tests exercise exits; the loss-pause control is tested at the end
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
def T(h, m, s=0, d=2): return dt.datetime(2026, 12, d, h, m, s, tzinfo=IST)   # Dec 2 2026 = Wednesday
OK = []
def check(name, cond):
    assert cond, name
    OK.append(name)

# ---------------------------------------------------------------- indices and step
check("four indices are scanned for calls (FINNIFTY and MIDCPNIFTY dropped)", set(oc.CALL_INDICES) == {"NIFTY", "BANKNIFTY", "SENSEX", "BANKEX"})
check("dropped indices are gone from the config and the momentum scale", not ({"FINNIFTY", "MIDCPNIFTY"} & (set(oc.INDEX_CONFIG) | set(oc.MOM_SCALE))))
check("every scanned index has a momentum scale", all(i in oc.MOM_SCALE for i in oc.CALL_INDICES))
rows = [{"strike": float(k), "expiry": dt.date(2026, 12, 8), "instrument_type": "CE"} for k in list(range(24000, 25000, 100)) + list(range(25000, 26001, 25)) + list(range(26100, 27000, 100))]
check("strike step is read from the middle strikes, not the wide far strikes", oc.infer_step(pd.DataFrame(rows)) == 25)
check("too few strikes -> no step", oc.infer_step(pd.DataFrame(rows[:2])) is None)

# ---------------------------------------------------------------- momentum scale
def candles(step_pct, n=40):
    out, px = [], 25000.0
    t0 = dt.datetime(2026, 12, 2, 9, 15)
    for i in range(n):
        o = px; px = px * (1 + step_pct / 100); 
        out.append({"date": t0 + dt.timedelta(minutes=5 * i), "open": o, "high": max(o, px) * 1.0002, "low": min(o, px) * 0.9998, "close": px})
    return out
now_m = dt.datetime(2026, 12, 2, 12, 40)
cs = candles(0.05)                                     # 0.15% per 15 minutes
nifty = oc.momentum_view(cs, now_m, oc.MOM_SCALE["NIFTY"])
bnf = oc.momentum_view(cs, now_m, oc.MOM_SCALE["BANKNIFTY"])
check("NIFTY: 0.15% in 15 min is momentum", nifty["direction"] == "BULLISH" and abs(nifty["min_roc"] - 0.12) < 1e-9)
check("BANKNIFTY needs a bigger move (0.156%)", bnf["direction"] == "NONE" and abs(bnf["min_roc"] - 0.156) < 1e-9)
check("open change and ATR are reported", nifty["open_chg_pct"] > 0 and nifty["atr_pct"] > 0)
check("bad scale falls back to 1", oc.momentum_view(cs, now_m, 0)["min_roc"] == oc.MOM_MIN_ROC_PCT)

# ---------------------------------------------------------------- fixtures
def mk_chain(pe_atm=270.0, ce_atm=250.0, spread=0.5, atm=83500, name="SENSEX", lot=20):
    rows = []
    for s in range(atm - 300, atm + 401, 100):
        for t in ("CE", "PE"):
            ltp = pe_atm if (t == "PE" and s == atm) else ce_atm if (t == "CE" and s == atm) else 150.0
            rows.append({"strike": float(s), "type": t, "symbol": f"{name}26D03{s}{t}", "lot": lot, "ltp": ltp, "oi": 1_000_000,
                         "quote_age_s": 5.0, "spread_pct": spread, "i_price_chg_pct": 3.0, "price_chg_pct": 3.0,
                         "i_oi_chg_pct": 1.0, "moneyness": "ATM" if s == atm else "X"})
    return pd.DataFrame(rows)
bear = {"direction": "BEARISH", "strength": "Moderate", "score": -1.0, "basis": "vs previous day", "support": 83000., "resistance": 84000., "pcr": 0.8}
bull = dict(bear, direction="BULLISH", score=1.0, pcr=1.2)
neutral = dict(bear, direction="NEUTRAL / RANGE", strength="n/a")
mom_bear = {"direction": "BEARISH", "roc_pct": -0.20, "ext_pct": -0.10, "min_roc": 0.12, "max_ext": 0.5, "orb_break": "below", "open_chg_pct": -0.3}
mom_bull = dict(mom_bear, direction="BULLISH", roc_pct=0.20, ext_pct=0.10, orb_break="above", open_chg_pct=0.3)
fut_bear = {"status": "VALID", "direction": "BEARISH", "label": "Short Build-up", "basis_used": "intraday", "vs_vwap_pct": -0.05}
fut_bull = dict(fut_bear, direction="BULLISH", label="Long Build-up", vs_vwap_pct=0.05)
vix_ok = {"ltp": 14.0, "change_pct": 0.5}
peer_ok = {"agree": 4, "total": 5}
spot, atm = 83585., 83500.
ch = mk_chain()

# ---------------------------------------------------------------- research
r = oc.research(bear, ch, spot, atm, mom_bear, peer_ok, fut_bear, vix_ok)
check("full bearish research passes", r["passed"] and r["direction"] == "BEARISH" and r["soft_total"] == 7 and r["soft_need"] == 4)
check("backtest style (no futures / VIX) is judged on 5 supporting checks, 3 needed",
      (lambda x: x["soft_total"] == 5 and x["soft_need"] == 3)(oc.research(bear, ch, spot, atm, mom_bear, peer_ok)))
check("flat market stops at momentum", not oc.research(bear, ch, spot, atm, {"direction": "NONE", "reason": "flat"}, peer_ok)["passed"])
check("weak OI view blocks", not oc.research(dict(bear, strength="Weak"), ch, spot, atm, mom_bear, peer_ok, fut_bear, vix_ok)["passed"])
check("wide spread blocks", "spread" in oc.research(bear, mk_chain(spread=3.0), spot, atm, mom_bear, peer_ok, fut_bear, vix_ok)["waiting"])
cheap = oc.research(bear, mk_chain(pe_atm=9.0), spot, atm, mom_bear, peer_ok, fut_bear, vix_ok)
check("premium under Rs 15 blocks", not cheap["passed"] and any(c["label"] == "Liquid premium" and not c["ok"] for c in cheap["checks"]))
check("stretched index blocks (chasing)", not oc.research(bear, ch, spot, atm, dict(mom_bear, ext_pct=-0.7), peer_ok, fut_bear, vix_ok)["passed"])
weak_support = oc.research(bear, ch, spot, atm, dict(mom_bear, orb_break=None, open_chg_pct=0.2), {"agree": 0, "total": 5}, dict(fut_bear, direction="BULLISH", vs_vwap_pct=0.1), {"ltp": 14, "change_pct": 6.0})
check("momentum alone is not enough: too few supporting checks", not weak_support["passed"] and "supporting" in weak_support["waiting"])
check("futures check follows direction", next(c for c in oc.research(bull, ch, spot, atm, mom_bull, peer_ok, fut_bull, vix_ok)["checks"] if c["label"] == "Futures build-up agrees")["ok"])
check("VIX spike fails its supporting check", not next(c for c in oc.research(bear, ch, spot, atm, mom_bear, peer_ok, fut_bear, {"ltp": 16, "change_pct": 5.0})["checks"] if c["label"] == "VIX not spiking")["ok"])
check("peer_summary counts only indices with a reading", oc.peer_summary({"A": "BULLISH", "B": "BULLISH", "C": "NONE", "D": None}, "A", "BULLISH") == {"agree": 1, "total": 2})
check("old-style single peer direction still works", oc.research(bear, ch, spot, atm, mom_bear, "BEARISH")["passed"] is True)

# ---------------------------------------------------------------- SignalBook flow (momentum)
path = os.path.join(tempfile.mkdtemp(), "h.json")
b = oc.SignalBook(path); exp = dt.date(2026, 12, 3)
saved = []; b.on_save = lambda book: saved.append(len(book.signals))
def issue(view, mom, now, chain=None, sp=spot, fut=None):
    return b.maybe_issue("SENSEX", exp, view, chain if chain is not None else ch, sp, 83500., 100, now, mom, peer_ok, fut=fut, vix=vix_ok)
check("nothing before 9:30", issue(bear, mom_bear, T(9, 20), fut=fut_bear) is None and issue(bear, mom_bear, T(9, 25), fut=fut_bear) is None)
s1 = issue(bear, mom_bear, T(9, 31), fut=fut_bear)
check("call issued after confirmation", s1 and s1["type"] == "PE" and s1["strike"] == 83500 and s1["setup"] == "Momentum")
check("levels: entry 270, SL 202.5, T1 337.5, T2 405, index SL 84000", (s1["entry"], s1["sl"], s1["t1"], s1["t2"], s1["spot_invalid"]) == (270, 202.5, 337.5, 405, 84000))
check("grade and check counts recorded", s1["grade"] in ("A", "B") and s1["checks_total"] > 8 and saved)
check("one open call per index", issue(bear, mom_bear, T(9, 40), fut=fut_bear) is None)
b.update("SENSEX", mk_chain(pe_atm=340), 83400., bear, T(9, 50), mom_bear); check("T1 moves the stop to cost", b.signals[0]["status"].startswith("OPEN (T1") and b.signals[0]["sl_now"] == 270)
b.update("SENSEX", mk_chain(pe_atm=268), 83450., bear, T(10, 0), mom_bear); check("trail exit near cost", b.signals[0]["status"] == "TRAIL EXIT (cost)")
s2 = issue(bear, mom_bear, T(10, 5), fut=fut_bear); check("same strike is never called twice: ITM-1", s2 and s2["strike"] == 83600)
ch3 = mk_chain(); ch3.loc[(ch3.strike == 83600) & (ch3.type == "PE"), "ltp"] = 100.
b.update("SENSEX", ch3, 83500., bear, T(10, 15), mom_bear)
check("SL hit: gross -1000 per lot, net worse (charges + slippage)", b.signals[1]["status"] == "SL HIT" and b.signals[1]["pnl_gross_per_lot"] == -1000 and b.signals[1]["pnl_per_lot"] < -1000)
check("direction flip restarts the confirm timer", issue(bull, mom_bull, T(10, 40), fut=fut_bull) is None)
s3 = issue(bull, mom_bull, T(10, 43), fut=fut_bull); check("bullish call: CE, ITM-1 because 83500 used", s3 and s3["type"] == "CE" and s3["strike"] == 83400)
b.update("SENSEX", mk_chain(), 83500., bear, T(11, 0), mom_bear); check("momentum reversal closes the call", b.signals[2]["status"] == "MOMENTUM REVERSAL")
check("after 3:00 PM no new call", issue(bull, mom_bull, T(15, 5), fut=fut_bull) is None)
check("saved to disk and reloaded", len(oc.SignalBook(path).signals) == len(b.signals))
check("monthly + setup queries", b.months() == ["2026-12"] and len(b.history(month="2026-12")) == len(b.signals) and len(b.history(month="2026-11")) == 0)
sb = b.setup_breakdown(month="2026-12"); check("setup breakdown has Momentum", list(sb["Setup"]) == ["Momentum"] and sb["Closed"].iloc[0] == 3)
ds = b.daily_summary("2026-12"); check("daily summary one row with running total", len(ds) == 1 and ds["Calls"].iloc[0] == 3)
check("stats by month", b.stats(month="2026-12")["closed"] == 3)

# ---------------------------------------------------------------- Fibonacci setup
fib = {"status": "REVERSAL", "signal": "BULLISH", "option_type": "CE", "trend": "UP", "reason": "UP leg, pullback held 0.50", "reversal_time": "10:05",
       "fib_50": 83450., "fib_max": 83300., "confluence": [{"name": "OI support", "price": 83440., "near": "0.50 level", "gap_pct": 0.01}]}
fb = oc.SignalBook(); neutral_view = dict(bull, direction="NEUTRAL / RANGE", strength="Weak")
mom_flat = {"direction": "NONE"}
def fissue(now, f=fib, view=neutral_view, mom=mom_flat, chain=None):
    return fb.maybe_issue_fib("SENSEX", exp, f, view, chain if chain is not None else ch, spot, 83500., 100, now, mom, fut_bull, vix_ok)
check("fib needs the confirm delay", fissue(T(10, 8)) is None)
f1 = fissue(T(10, 10)); check("fib call issued on a flat day", f1 and f1["setup"] == oc.FIB_CALL_SETUP and f1["type"] == "CE" and f1["id"].endswith("-F"))
check("fib index stop sits at/below the 0.618 level and at least the minimum gap from spot", f1["spot_invalid"] <= 83300. and f1["spot_invalid"] < spot * (1 - oc.MIN_INDEX_SL_PCT / 100) + 1e-6)
check("same reversal is not called twice", fissue(T(10, 40)) is None and len(fb.signals) == 1)
fb2 = oc.SignalBook()
fib_nc = dict(fib, confluence=[])
fb2.maybe_issue_fib("SENSEX", exp, fib_nc, neutral_view, ch, spot, 83500., 100, T(10, 10), mom_flat, fut_bull, vix_ok)
check("fib without confluence is refused", not fb2.signals and "confluence" in fb2.last_fib["SENSEX"]["waiting"].lower())
fb2.maybe_issue_fib("SENSEX", exp, fib, neutral_view, ch, spot, 83500., 100, T(10, 10), mom_bear, fut_bull, vix_ok)
check("fib against 15-minute momentum is refused", not fb2.signals and "Momentum" in fb2.last_fib["SENSEX"]["waiting"])
fb2.maybe_issue_fib("SENSEX", exp, fib, dict(bear, strength="Strong"), ch, spot, 83500., 100, T(10, 10), mom_flat, fut_bull, vix_ok)
check("fib against a strong OI view is refused", not fb2.signals)
fb2.maybe_issue_fib("SENSEX", exp, dict(fib, status="APPROACHING", signal=None, option_type=None), neutral_view, ch, spot, 83500., 100, T(10, 10), mom_flat, fut_bull, vix_ok)
check("no reversal, no call", not fb2.signals and not fb2.last_fib["SENSEX"]["passed"])
fb.update("SENSEX", mk_chain(ce_atm=250 * 1.3), 83700., neutral_view, T(10, 50), mom_flat)
check("fib call uses the same exit rules (T1 -> cost)", fb.signals[0]["status"].startswith("OPEN (T1"))

# ---------------------------------------------------------------- merge / restore
b5 = oc.SignalBook(); added = b5.merge([dict(x) for x in b.signals] + [dict(fb.signals[0])])
check("merge adds every restored call once", added == len(b.signals) + 1 and b5.merge([dict(x) for x in b.signals]) == 0)
open_copy = dict(b.signals[0]); open_copy.update(status="OPEN", exit_price=None, pnl_per_lot=None)
b6 = oc.SignalBook(); b6.merge([open_copy]); b6.merge([dict(b.signals[0])])
check("a closed call replaces its open copy", b6.signals[0]["status"] == "TRAIL EXIT (cost)")

# ---------------------------------------------------------------- risk controls
oc.PAUSE_AFTER_LOSSES = 2
r_ = oc.SignalBook(); i2 = lambda t, e=exp: r_.maybe_issue("SENSEX", e, bear, mk_chain(), spot, 83500., 100, t, mom_bear, peer_ok, fut=fut_bear, vix=vix_ok)
i2(T(9, 31)); check("call 1", i2(T(9, 34)))
r_.update("SENSEX", mk_chain(pe_atm=100), 83500., bear, T(9, 40), mom_bear); check("SL hit", r_.signals[0]["status"] == "SL HIT")
check("call 2 allowed after cooldown", i2(T(9, 50)))
bad2 = mk_chain(); bad2.loc[(bad2.strike == 83600) & (bad2.type == "PE"), "ltp"] = 50.
r_.update("SENSEX", bad2, 83500., bear, T(10, 0), mom_bear)
check("paused after 2 losses in a row", i2(T(10, 30)) is None and "paused" in r_._blocked("SENSEX", exp, T(10, 30)))
oc.PAUSE_AFTER_LOSSES = 99; oc.MAX_CALLS_PER_INDEX_DAY = 2
check("daily cap", i2(T(10, 30)) is None and "cap" in r_._blocked("SENSEX", exp, T(10, 30)))
oc.MAX_CALLS_PER_INDEX_DAY = 4
q = oc.SignalBook(); expd = dt.date(2026, 12, 2)
qi = lambda t: q.maybe_issue("SENSEX", expd, bear, mk_chain(), spot, 83500., 100, t, mom_bear, peer_ok, fut=fut_bear, vix=vix_ok)
qi(T(13, 40)); check("expiry day: no new call after 13:30", qi(T(13, 44)) is None and "expiry day" in q._blocked("SENSEX", expd, T(13, 44)))
check("weekend is outside the window", oc.in_call_window(T(10, 0, d=5)) is False and oc.in_call_window(T(10, 0)) is True)
# market context (VIX-implied range + sectors): two more supporting checks, only when ctx is supplied
lab = lambda r, l: next(x for x in r["checks"] if x["label"] == l)
ctx_ok = {"day_open": spot * 1.001, "day_range": spot * 0.01, "sector_up": 0, "sector_dn": 4, "sector_n": 4}      # bearish, little used, sectors down
r_ok = oc.research(bear, ch, spot, atm, mom_bear, peer_ok, fut_bear, vix_ok, ctx=ctx_ok)
check("ctx adds two supporting checks", r_ok["soft_total"] == oc.research(bear, ch, spot, atm, mom_bear, peer_ok, fut_bear, vix_ok)["soft_total"] + 2)
check("range not exhausted passes", lab(r_ok, "Daily move not exhausted")["ok"] and lab(r_ok, "Sectors agree")["ok"])
ctx_bad = dict(ctx_ok, day_open=spot * 1.02, sector_up=4, sector_dn=0)                                             # move already 2x the range, sectors up
r_bad = oc.research(bear, ch, spot, atm, mom_bear, peer_ok, fut_bear, vix_ok, ctx=ctx_bad)
check("exhausted range and opposing sectors fail", not lab(r_bad, "Daily move not exhausted")["ok"] and not lab(r_bad, "Sectors agree")["ok"])
check("ctx without range or sectors adds nothing", oc.research(bear, ch, spot, atm, mom_bear, peer_ok, ctx={"day_range": None, "sector_n": 0})["soft_total"]
      == oc.research(bear, ch, spot, atm, mom_bear, peer_ok)["soft_total"])

print(f"CALL TESTS OK ({len(OK)} checks)")
