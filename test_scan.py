"""Scan-loop test: every index is scanned, one failing index does not block the rest, failed ones are retried later,
indices with an open call go first, and each fresh scan reaches book.update / maybe_issue / maybe_issue_fib (context passed on)."""
import ast, sys, types, datetime as dt
sys.path.insert(0, sys.argv[1])
import option_chain as oc, market_context as mc
src = open(sys.argv[1] + "/trading_app_updated.py", encoding="utf-8").read()
want = {"_oc_run_calls"}
code = "\n".join(ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name in want)
clock = {"t": 1000.0}
fake_time = types.SimpleNamespace(time=lambda: clock["t"])
scanned, fail = [], {"SENSEX"}
def scan(kite, index, state, now):
    scanned.append(index); clock["t"] += 1
    if index in fail: raise RuntimeError("boom")
    r = {"spot": 100.0, "atm": 100.0, "expiry": dt.date(2026, 12, 10), "chain": None, "view": {}, "mom": {"direction": "BULLISH"}, "fut": None}
    state.setdefault("scan", {})[index] = r; state.setdefault("scan_ts", {})[index] = clock["t"]
    return r
ctx = {"sectors": [], "opens": {"NIFTY": {"Day": 100.0}}}
class Book:
    def __init__(s): s.calls = []; s.opened = set()
    def open_calls(s, i): return [1] if i in s.opened else []
    def update(s, *a): s.calls.append(("update", a[0]))
    def maybe_issue(s, index, *a, **k): s.calls.append(("issue", index, k.get("ctx")))
    def maybe_issue_fib(s, index, *a, **k): s.calls.append(("fib", index))
class St:
    session_state = {}
g = {"oc": oc, "mc": mc, "time": fake_time, "market_open": lambda: True, "_oc_scan_index": scan, "_oc_context": lambda *a: ctx,
     "_oc_fib_refresh": lambda *a, **k: {i: {"status": "REVERSAL"} for i in oc.CALL_INDICES}, "SCAN_BUDGET_S": 12.0, "SCAN_RETRY_S": 90, "st": St}
exec(code, g)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
NOW = dt.datetime(2026, 12, 9, 10, 30, tzinfo=IST)           # Wednesday
class KM: is_authenticated = True; kite = object()
state, book = {"vix": {"ltp": 14.0}}, Book()

g["_oc_run_calls"](KM, state, book, NOW)
assert set(scanned) == set(oc.CALL_INDICES), scanned                            # every index, no selection needed
assert "SENSEX" in state["scan_err"] and "boom" in state["scan_err"]["SENSEX"]
ok = [i for i in oc.CALL_INDICES if i not in fail]
assert {c[1] for c in book.calls if c[0] == "issue"} == set(ok) and {c[1] for c in book.calls if c[0] == "fib"} == set(ok)
ic = {c[1]: c[2] for c in book.calls if c[0] == "issue"}
assert ic["NIFTY"]["day_open"] == 100.0 and ic["NIFTY"]["day_range"] and ic["BANKNIFTY"]["day_range"] is None   # context built per index
n = len(scanned); clock["t"] += 10
g["_oc_run_calls"](KM, state, book, NOW)
assert "SENSEX" not in scanned[n:]                                               # failed index waits SCAN_RETRY_S
clock["t"] += 100; fail.clear(); n = len(scanned); book.opened = {"BANKNIFTY"}
state["scan_ts"]["BANKNIFTY"] = clock["t"]                                       # most recently scanned, but has an open call
g["_oc_run_calls"](KM, state, book, NOW)
assert scanned[n] == "BANKNIFTY" and "SENSEX" in scanned[n:] and "SENSEX" not in state["scan_err"]
St.session_state["ctx_use"] = False; book.calls.clear(); clock["t"] += 100
g["_oc_run_calls"](KM, state, book, NOW)
assert all(c[2] is None for c in book.calls if c[0] == "issue")                  # switch off = no context
print("SCAN LOOP TESTS OK")
