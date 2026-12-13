import sys, io, math, datetime as dt
sys.path.insert(0, sys.argv[1])
import market_context as mc, option_chain as oc
n = 0
def ok(c, m=""):
    global n; n += 1; assert c, m
# expected range
ok(abs(mc.expected_range(25000, 15, "Day") - 25000 * .15 / math.sqrt(250)) < 1e-9)
ok(abs(mc.expected_range(25000, 15, "Year") - 3750) < 1e-9 and mc.expected_range(25000, 0, "Day") is None and mc.expected_range(None, 15, "Day") is None)
rt = mc.range_table(25100, {"Day": 25000, "Week": 24900}, 15)
ok([r["Period"] for r in rt] == ["Day", "Week"] and rt[0]["Direction"] == "up" and rt[0]["Upper"] > 25000 > rt[0]["Lower"])
ok(abs(rt[0]["Used %"] - 100 / rt[0]["Expected move"] * 100) < 1e-6)
# pivots
p = mc.fib_pivots(110, 90, 100)
ok(abs(p["P"] - 100) < 1e-9 and abs(p["R1"] - 107.64) < 1e-9 and abs(p["S2"] - 87.64) < 1e-9 and abs(p["R3"] - 120) < 1e-9)
ok(mc.fib_pivots(90, 110, 100) is None)
# sectors
q = {"NSE:NIFTY PSU BANK": {"last_price": 101, "ohlc": {"open": 100, "close": 99}}, "NSE:NIFTY PVT BANK": {"last_price": 99, "ohlc": {"open": 100, "close": 100}},
     "NSE:NIFTY IT": {"last_price": 100, "ohlc": {"open": 100, "close": 100}}}
h = mc.sector_heat(q)
ok({r["Sector"]: r["Status"] for r in h} == {"PSU Bank": "Bullish", "Private Bank": "Bearish", "IT": "Bearish"})   # equal to open is not bullish
sv = mc.sector_view(h, "BANKNIFTY"); ok(sv["n"] == 2 and sv["up"] == 1 and sv["dn"] == 1)
ok(mc.sector_view(h, "NIFTY")["n"] == 3 and mc.sector_view([], "NIFTY")["n"] == 0)
# index_context
c = mc.index_context(25100, {"Day": 25000, "prev": {"high": 110, "low": 90, "close": 100}}, 15, h, "NIFTY")
ok(c["day_open"] == 25000 and c["day_range"] > 0 and c["pivots"]["P"] == 100)
ok(mc.index_context(1, {}, None, [], "NIFTY")["day_range"] is None)
# research() reads ctx: checks added, and they decide
# the real workbook, when it is next to the tests
import glob, os
for f in glob.glob("/mnt/user-data/attachments/*/*OPTION_ANALYSIS*.xlsx"):
    r = mc.parse_option_analysis(f)
    ok(r["date"] == dt.date(2026, 12, 9) and r["vix"]["Day"] == 14.43 and r["indices"]["NIFTY"]["buy"]["trigger"] == 26079.35)
    ok(r["indices"]["BANKNIFTY"]["buy"]["sl"] is None and r["notes"])
    ok(abs(r["indices"]["NIFTY"]["pivots"]["P"] - 25939.1333) < 1e-3)
try:
    import openpyxl
    wb = openpyxl.Workbook(); wb.active.title = "other"; b = io.BytesIO(); wb.save(b); b.seek(0)
    try: mc.parse_option_analysis(b); ok(False)
    except ValueError: ok(True)
except ImportError:
    pass
print(f"MARKET CONTEXT TESTS OK ({n} checks)")
