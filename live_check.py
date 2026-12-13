"""Live health check for the option scanner. READ-ONLY: it only reads quotes / candles / contract lists, it never places an order.
Run on YOUR computer (the key and token never leave it):

    pip install kiteconnect pandas openpyxl requests
    python live_check.py                       # asks for the API key and today's access token (typed token is hidden)
    python live_check.py --sheet "https://docs.google.com/spreadsheets/d/.../edit"
    python live_check.py --github              # also checks GITHUB_TOKEN / GITHUB_REPO (read-only)

Copy the printed report back to Claude. It contains no keys or tokens."""
import argparse, datetime as dt, getpass, io, os, re, sys, time, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import option_chain as oc, market_context as mc

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
rows = []
def rec(name, ok, detail=""):
    rows.append((name, ok, detail)); print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}", flush=True)
def step(name, fn):
    t = time.time()
    try:
        detail = fn()
        rec(name, True, f"{detail or ''} ({time.time() - t:.1f}s)")
        return True
    except Exception as e:
        rec(name, False, f"{type(e).__name__}: {str(e)[:160]}")
        return False

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--sheet"); ap.add_argument("--github", action="store_true"); a = ap.parse_args()
    from kiteconnect import KiteConnect
    key = os.environ.get("KITE_API_KEY") or input("Kite API key: ").strip()
    tok = os.environ.get("KITE_ACCESS_TOKEN") or getpass.getpass("Today's access token (hidden): ").strip()
    kite = KiteConnect(api_key=key); kite.set_access_token(tok)
    now = dt.datetime.now(IST)
    print(f"\nLive check {now:%Y-%m-%d %H:%M:%S} IST (market {'OPEN' if now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 30) else 'CLOSED'})\n")
    if not step("Kite login (profile)", lambda: kite.profile().get("user_id", "ok")[:2] + "***"):
        print("\nToken rejected: get a fresh access token (they expire daily) and run again."); return
    state = {}
    for index, cfg in oc.INDEX_CONFIG.items():
        def one(index=index, cfg=cfg):
            contracts = oc.load_contracts(kite, index)
            exp = oc.list_expiries(contracts, now.date(), 1)
            if not exp: raise RuntimeError("no live expiry in contract list")
            sp = oc.fetch_spot(kite, index)
            if not sp.get("ltp"): raise RuntimeError("no spot price")
            wdf, atm = oc.select_window(contracts, exp[0], sp["ltp"], 6)
            q = oc.fetch_quotes(kite, cfg["exchange"], wdf["tradingsymbol"].tolist(), [cfg["spot_key"], oc.VIX_KEY])
            n_ltp = sum(1 for k, v in q.items() if k.split(":")[-1] in set(wdf["tradingsymbol"]) and v.get("last_price"))
            state[index] = sp
            candles = oc.fetch_index_candles(kite, sp["token"], now)
            return f"spot {sp['ltp']:,.2f} expiry {exp[0]} step {cfg['step']} option quotes {n_ltp}/{len(wdf)} 5m-candles {len(candles)}"
        step(f"Option scan: {index}", one)
        time.sleep(0.4)
    def vix():
        v = oc.parse_vix(oc.fetch_quotes(kite, "NSE", [], [oc.VIX_KEY])); return f"India VIX {v.get('ltp')}"
    step("India VIX", vix)
    def sectors():
        h = mc.sector_heat(oc.fetch_quotes(kite, "NSE", [], list(mc.SECTOR_KEYS.values())))
        miss = set(mc.SECTOR_KEYS) - {r["Sector"] for r in h}
        return f"{len(h)}/{len(mc.SECTOR_KEYS)} sectors" + (f"; Kite gave no price for: {', '.join(sorted(miss))}" if miss else "")
    step("Sector quotes", sectors)
    def daily():
        out = []
        if not state: raise RuntimeError("skipped: no index scan succeeded, so there is no instrument token to use")
        for index, sp in state.items():
            time.sleep(0.4)
            d = kite.historical_data(int(sp["token"]), dt.datetime.combine(now.date() - dt.timedelta(days=400), dt.time()), dt.datetime.combine(now.date(), dt.time()), "day")
            o = mc.period_opens(d, now.date(), None)
            piv = mc.fib_pivots(**o["prev"]) if o.get("prev") else None
            out.append(f"{index}: week/month/year opens {'ok' if all(o.get(k) for k in ('Week', 'Month', 'Year')) else 'MISSING'}, pivots {'ok' if piv else 'MISSING'}")
        return "; ".join(out)
    step("Daily candles -> opens + pivots", daily)
    if a.sheet:
        def sheet():
            import requests
            m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", a.sheet)
            r = requests.get(f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=xlsx", timeout=25)
            if r.status_code != 200 or r.content[:2] != b"PK": raise RuntimeError(f"HTTP {r.status_code}: sheet is not shared as 'Anyone with the link: Viewer'")
            s = mc.parse_option_analysis(io.BytesIO(r.content)); n = s["indices"].get("NIFTY", {})
            return f"sheet date {s['date']} time {s['time']}; NIFTY sheet price {n.get('ltp')} (live {state.get('NIFTY', {}).get('ltp')})"
        step("Google Sheet download + parse", sheet)
    if a.github:
        def gh():
            import requests
            t, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPO")
            if not (t and repo): raise RuntimeError("set GITHUB_TOKEN and GITHUB_REPO (owner/name) first")
            r = requests.get(f"https://api.github.com/repos/{repo}", headers={"Authorization": f"Bearer {t}"}, timeout=20)
            if r.status_code != 200: raise RuntimeError(f"HTTP {r.status_code} (token cannot see the repo)")
            j = r.json(); return f"repo reachable, private={j.get('private')}, push permission={j.get('permissions', {}).get('push')}"
        step("GitHub journal repo", gh)
    bad = [r for r in rows if not r[1]]
    print(f"\nSUMMARY: {len(rows) - len(bad)} passed, {len(bad)} failed" + ("" if not bad else " -> " + "; ".join(r[0] for r in bad)))

if __name__ == "__main__":
    try: main()
    except Exception: traceback.print_exc()
