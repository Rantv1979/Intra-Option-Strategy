"""NSE pre-open market ("SECURITIES IN F&O") helpers: fetch, parse, pick the stocks whose indicative/final pre-open price is 1.25-1.5% away
from yesterday's close, keep a snapshot per day. Pure functions + one network call (fetch_preopen); nothing here touches Kite or places orders.

NSE session: 9:00-9:08 order collection, the equilibrium (final) price is fixed at 9:08, 9:08-9:15 buffer, normal trading from 9:15.
Source: https://www.nseindia.com/api/market-data-pre-open?key=FO  (the same data as the "Market Watch - Pre-Open Market" page).
NSE blocks many cloud / data-centre IPs: from a home or office connection it normally works; otherwise upload the CSV from the page's
"Download CSV" button (parse_preopen_csv)."""
import io, json, os, re, time
import pandas as pd

URL = "https://www.nseindia.com/api/market-data-pre-open?key={key}"
HOME = "https://www.nseindia.com/market-data/pre-open-market-cm-and-emerge-market"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9", "Referer": HOME,
}
COLS = ["symbol", "prev_close", "price", "change", "pchange", "qty", "turnover"]
BAND_LO, BAND_HI = 1.25, 1.5


def _num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return None if x != x else float(x)
    t = re.sub(r"[,\s₹%]", "", str(x))
    if t in ("", "-", "--", "NA", "nan", "None"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _first(d, *names):
    for n in names:
        v = _num(d.get(n))
        if v is not None:
            return v
    return None


def _finish(rows):
    df = pd.DataFrame(rows, columns=COLS)
    df = df[df["symbol"].astype(str).str.len() > 0].drop_duplicates("symbol")
    # %change is the figure NSE shows; when it is missing, derive it from the two prices
    need = df["pchange"].isna() & df["price"].notna() & df["prev_close"].gt(0)
    df.loc[need, "pchange"] = (df["price"] / df["prev_close"] - 1) * 100
    df.loc[df["change"].isna() & df["price"].notna() & df["prev_close"].notna(), "change"] = df["price"] - df["prev_close"]
    df["pchange"] = df["pchange"].round(2)                   # NSE shows 2 decimals, so 1.25 means 1.25 (no 1.2499999 float surprises at the band edge)
    return df.dropna(subset=["pchange"]).reset_index(drop=True)


def parse_preopen_json(js):
    """NSE JSON -> (DataFrame[COLS], meta). meta: advances, declines, unchanged, timestamp."""
    rows = []
    for item in (js or {}).get("data") or []:
        m = item.get("metadata") or {}
        det = (item.get("detail") or {}).get("preOpenMarket") or {}
        sym = str(m.get("symbol") or "").strip()
        rows.append({
            "symbol": sym,
            "prev_close": _first(m, "previousClose", "prevClose") ,
            "price": _first(det, "finalPrice") or _first(m, "lastPrice", "iep") or _first(det, "IEP"),
            "change": _first(m, "change"), "pchange": _first(m, "pChange", "perChange"),
            "qty": _first(m, "finalQuantity") or _first(det, "finalQuantity"),
            "turnover": _first(m, "totalTurnover"),
        })
    meta = {k: (js or {}).get(k) for k in ("advances", "declines", "unchanged", "timestamp")}
    return _finish(rows), meta


def parse_preopen_csv(file_like):
    """The CSV from the NSE page's 'Download CSV' button (header names vary a little, so columns are found by name)."""
    raw = file_like.read() if hasattr(file_like, "read") else open(file_like, "rb").read()
    text = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else raw
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if "SYMBOL" in l.upper()), None)
    if start is None:
        raise ValueError("no SYMBOL column found: is this the pre-open CSV from nseindia.com?")
    df = pd.read_csv(io.StringIO("\n".join(lines[start:])), dtype=str)
    key = {re.sub(r"[^A-Z%]", "", str(c).upper()): c for c in df.columns}
    def col(*names):
        for n in names:
            for k, c in key.items():
                if k == n or k.startswith(n):
                    return c
        return None
    c_sym, c_prev = col("SYMBOL"), col("PREVCLOSE")
    c_pct, c_chg = col("%CHANGE", "CHANGE%", "PCHANGE"), col("CHANGE")
    c_px = col("FINALPRICE") or col("IEP")
    c_iep = col("IEP")
    c_qty, c_val = col("FINALQUANTITY"), col("VALUE", "TURNOVER")
    if not (c_sym and c_pct):
        raise ValueError("the CSV has no %CHANGE column")
    rows = []
    for _, r in df.iterrows():
        px = _num(r.get(c_px)) if c_px else None
        if px is None and c_iep:
            px = _num(r.get(c_iep))
        rows.append({"symbol": str(r[c_sym]).strip(), "prev_close": _num(r.get(c_prev)) if c_prev else None, "price": px,
                     "change": _num(r.get(c_chg)) if c_chg and c_chg != c_pct else None, "pchange": _num(r[c_pct]),
                     "qty": _num(r.get(c_qty)) if c_qty else None, "turnover": _num(r.get(c_val)) if c_val else None})
    rows = [r for r in rows if r["symbol"] and r["symbol"].upper() not in ("TOTAL", "NAN")]
    return _finish(rows), {"timestamp": None}


def fetch_preopen(key="FO", session=None, timeout=15, tries=2):
    """Live fetch. Raises RuntimeError with a plain-language reason when NSE refuses."""
    import requests
    s = session or requests.Session()
    s.headers.update(HEADERS)
    last = None
    for i in range(tries):
        try:
            s.get(HOME, timeout=timeout)                      # NSE hands out the session cookies on the normal page
            r = s.get(URL.format(key=key), timeout=timeout)
            if r.status_code == 200:
                js = r.json()
                df, meta = parse_preopen_json(js)
                if df.empty:
                    raise RuntimeError("NSE answered but the pre-open list is empty (pre-open data appears from 9:00 IST)")
                return df, meta
            last = f"HTTP {r.status_code}" + (" (NSE is blocking this network: use the CSV upload)" if r.status_code in (401, 403) else "")
        except RuntimeError:
            raise
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:100]}"
        time.sleep(1.5)
    raise RuntimeError(f"Could not read NSE pre-open data: {last}")


def select_band(df, lo=BAND_LO, hi=BAND_HI, min_turnover=None):
    """(up, down): stocks whose pre-open %change is between lo and hi (inclusive), biggest first. Down is by absolute size."""
    d = df.copy()
    if min_turnover:
        d = d[d["turnover"].fillna(0) >= min_turnover]
    up = d[(d["pchange"] >= lo) & (d["pchange"] <= hi)].sort_values("pchange", ascending=False)
    down = d[(d["pchange"] <= -lo) & (d["pchange"] >= -hi)].sort_values("pchange")
    return up.reset_index(drop=True), down.reset_index(drop=True)


def outside_band(df, hi=BAND_HI):
    d = df[df["pchange"].abs() > hi].copy()
    return d.reindex(d["pchange"].abs().sort_values(ascending=False).index).reset_index(drop=True)


def save_snapshot(df, meta, folder, day):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, f"premarket_{day}.csv")
    df.to_csv(p, index=False)
    with open(os.path.join(folder, f"premarket_{day}.json"), "w") as f:
        json.dump({k: v for k, v in (meta or {}).items() if v is not None}, f)
    return p


def load_snapshot(folder, day):
    p = os.path.join(folder, f"premarket_{day}.csv")
    if not os.path.exists(p):
        return None, {}
    mp = os.path.join(folder, f"premarket_{day}.json")
    return pd.read_csv(p), (json.load(open(mp)) if os.path.exists(mp) else {})


def saved_days(folder):
    if not os.path.isdir(folder):
        return []
    return sorted((m.group(1) for f in os.listdir(folder) if (m := re.fullmatch(r"premarket_(\d{4}-\d{2}-\d{2})\.csv", f))), reverse=True)
