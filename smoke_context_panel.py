"""Renders _render_market_context with a fake streamlit: with live data, with the workbook loaded, and with nothing yet."""
import ast, io, sys, contextlib, datetime as dt, glob
sys.path.insert(0, sys.argv[1])
import option_chain as oc, market_context as mc
src = open(sys.argv[1] + "/trading_app_updated.py", encoding="utf-8").read()
want = {"_render_market_context", "term_table", "term_panel", "_esc"}
class FakeSt:
    session_state = {}
    def __init__(s): s.md = []; s.warn = []
    def expander(s, *a, **k): return contextlib.nullcontext()
    def columns(s, spec): return [FakeSt() for _ in (spec if isinstance(spec, list) else range(spec))]
    def radio(s, label, opts, **k): return k.get("index") and opts[k["index"]] or opts[0]
    def toggle(s, *a, **k): return True
    def selectbox(s, label, opts, **k): return opts[0]
    def button(s, *a, **k): return False
    def file_uploader(s, *a, **k): return s.upload
    def markdown(s, t, **k): s.md.append(t)
    def warning(s, t): s.warn.append(t)
    def __getattr__(s, n): return lambda *a, **k: None
st = FakeSt(); st.upload = None
ns = {"st": st, "oc": oc, "mc": mc, "_io": io, "html": __import__("html"), "pd": __import__("pandas")}
tree = ast.parse(src)
for node in tree.body:
    if (isinstance(node, ast.FunctionDef) and node.name in want) or (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("_TERM_COLORS",)):
        exec(compile(ast.Module([node], []), "app", "exec"), ns)
NOW = dt.datetime(2026, 12, 9, 11, 0)
state = {}
ns["_render_market_context"](state, NOW)                                  # nothing yet: must not raise
opens = mc.period_opens([{"date": dt.datetime(2026, 12, 8), "open": 25900, "high": 26040, "low": 25840, "close": 25935},
                         {"date": dt.datetime(2026, 12, 9), "open": 25937, "high": 26040, "low": 25840, "close": 25960}], dt.date(2026, 12, 9), 25937.9)
opens["pivots"] = mc.fib_pivots(**opens["prev"]) if opens.get("prev") else None
heat = mc.sector_heat({"NSE:NIFTY BANK": {"last_price": 101, "ohlc": {"open": 100, "close": 99}}})
state = {"vix": {"ltp": 14.4}, "scan": {"NIFTY": {"spot": 25963.0}}, "ctx": {"opens": {"NIFTY": opens}, "sectors": heat, "err": {"BANKEX": "boom"}}}
st.md.clear(); ns["_render_market_context"](state, NOW)
txt = " ".join(st.md)
assert "VIX-implied day range" in txt and "Fibonacci pivots" in txt and "Sector heat" in txt, txt[:300]
for f in glob.glob("/mnt/user-data/attachments/*/*OPTION_ANALYSIS*.xlsx"):
    FakeSt.session_state["ctx_sheet"] = mc.parse_option_analysis(f)
    st.md.clear(); ns["_render_market_context"](state, NOW)
    t2 = " ".join(st.md); assert "Workbook triggers vs live price" in t2 and "waiting" in t2 and "26,079.35" in t2
    assert any("stop-loss" in w for w in st.warn)
print("CONTEXT PANEL SMOKE OK")
