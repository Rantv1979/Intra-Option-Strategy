"""Market context for the option scanner (no Kite or Streamlit imports; pure functions, unit-tested).

What it adds, and where it comes from (all of it reproduces what the OPTION_ANALYSIS workbook's `summary` and `indices` sheets show):
  * VIX-implied expected move  : range = open x VIX% / sqrt(periods per year); Upper = open + range, Lower = open - range.
                                 Day = 250 periods, Week = 50, Month = 250/12, Year = 1 (the workbook's constants).
  * Fibonacci pivots           : pivot = (H+L+C)/3 of the previous day; R/S = pivot +/- 0.382, 0.618, 1.0 x (H-L).
  * Sector heat                : an index is Bullish when its price is above its open, Bearish when below (the workbook's rule).
  * parse_option_analysis()    : reads the user's uploaded workbook (a SNAPSHOT: Google Sheets exported its formulas as fixed numbers).
These only add supporting checks and extra levels. They never place or change an order."""
import datetime as dt
import math

PERIODS_PER_YEAR = {"Day": 250.0, "Week": 50.0, "Month": 250.0 / 12.0, "Year": 1.0}
FIB_RATIOS = (0.382, 0.618, 1.0)

# Kite index symbols for the sector panel (a key Kite does not know is simply left out of the answer).
SECTOR_KEYS = {"Bank": "NSE:NIFTY BANK", "PSU Bank": "NSE:NIFTY PSU BANK", "Private Bank": "NSE:NIFTY PVT BANK",
               "Financial Services": "NSE:NIFTY FIN SERVICE", "IT": "NSE:NIFTY IT", "Auto": "NSE:NIFTY AUTO",
               "FMCG": "NSE:NIFTY FMCG", "Metal": "NSE:NIFTY METAL", "Pharma": "NSE:NIFTY PHARMA", "Realty": "NSE:NIFTY REALTY",
               "Energy": "NSE:NIFTY ENERGY", "Infra": "NSE:NIFTY INFRA", "Media": "NSE:NIFTY MEDIA"}
# Which sectors drive which index; indices not listed here use every sector.
INDEX_SECTORS = {"BANKNIFTY": ("PSU Bank", "Private Bank"), "BANKEX": ("PSU Bank", "Private Bank"),
                 "FINNIFTY": ("Financial Services", "Private Bank", "PSU Bank")}


def _num(x):
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def expected_range(open_px, vix, period):
    """VIX-implied 1-sigma move over `period` (Day / Week / Month / Year), in index points."""
    if not (_num(open_px) and _num(vix) and float(open_px) > 0 and float(vix) > 0 and period in PERIODS_PER_YEAR):
        return None
    return float(open_px) * float(vix) / 100.0 / math.sqrt(PERIODS_PER_YEAR[period])


def range_table(spot, opens, vix):
    """One row per period: open, expected move, Upper / Lower, how much of the move is used and the move left each way.
    `opens` = {'Day': open, 'Week': open, ...}; `vix` = one number, or {'Day': vix, ...} to use the VIX of each period's start."""
    rows = []
    for period in PERIODS_PER_YEAR:
        o = opens.get(period)
        v = vix.get(period) if isinstance(vix, dict) else vix
        r = expected_range(o, v, period)
        if r is None or not _num(spot):
            continue
        up, lo = float(o) + r, float(o) - r
        rows.append({"Period": period, "Open": float(o), "VIX": float(v), "Expected move": r, "Upper": up, "Lower": lo,
                     "Used %": abs(float(spot) - float(o)) / r * 100.0, "Direction": "up" if spot >= o else "down",
                     "Left to upper": up - float(spot), "Left to lower": float(spot) - lo})
    return rows


def fib_pivots(high, low, close):
    """Fibonacci pivots from the previous day: {'R3','R2','R1','P','S1','S2','S3'}."""
    if not all(_num(x) for x in (high, low, close)) or float(high) < float(low):
        return None
    h, l, c = float(high), float(low), float(close)
    p, rng = (h + l + c) / 3.0, h - l
    return {"R3": p + FIB_RATIOS[2] * rng, "R2": p + FIB_RATIOS[1] * rng, "R1": p + FIB_RATIOS[0] * rng, "P": p,
            "S1": p - FIB_RATIOS[0] * rng, "S2": p - FIB_RATIOS[1] * rng, "S3": p - FIB_RATIOS[2] * rng}


def period_opens(daily, today, day_open=None):
    """From daily candles ([{'date','open','high','low','close'}], oldest first) get the open of this week / month / year, and the
    previous day's high, low, close. `day_open` (today's first price) overrides today's candle open when given."""
    rows = []
    for c in daily or []:
        try:
            d = c["date"].date() if hasattr(c["date"], "date") else dt.date.fromisoformat(str(c["date"])[:10])
        except (KeyError, ValueError):
            continue
        if _num(c.get("open")):
            rows.append((d, c))
    rows.sort(key=lambda t: t[0])
    monday = today - dt.timedelta(days=today.weekday())

    def first_open(since):
        for d, c in rows:
            if since <= d <= today:
                return float(c["open"])
        return None
    todays = next((c for d, c in rows if d == today), None)
    prev = next((c for d, c in reversed(rows) if d < today and _num(c.get("high")) and _num(c.get("low")) and _num(c.get("close"))), None)
    out = {"Day": float(day_open) if _num(day_open) else (float(todays["open"]) if todays else None),
           "Week": first_open(monday), "Month": first_open(today.replace(day=1)), "Year": first_open(today.replace(month=1, day=1)),
           "prev": None}
    if prev:
        out["prev"] = {"high": float(prev["high"]), "low": float(prev["low"]), "close": float(prev["close"])}
    return out


def sector_heat(quotes, keys=None):
    """Rows for the sector panel from a Kite quote response: price, change vs previous close, vs open, Bullish / Bearish."""
    rows = []
    for name, key in (keys or SECTOR_KEYS).items():
        q = (quotes or {}).get(key) or {}
        ltp, o, pc = q.get("last_price"), (q.get("ohlc") or {}).get("open"), (q.get("ohlc") or {}).get("close")
        if not _num(ltp) or float(ltp) <= 0:
            continue
        rows.append({"Sector": name, "LTP": float(ltp),
                     "Change %": (float(ltp) / float(pc) - 1) * 100 if _num(pc) and float(pc) > 0 else None,
                     "Vs open %": (float(ltp) / float(o) - 1) * 100 if _num(o) and float(o) > 0 else None,
                     "Status": ("Bullish" if float(ltp) > float(o) else "Bearish") if _num(o) and float(o) > 0 else "n/a"})
    return rows


def sector_view(heat, index):
    """{'up','dn','n','names'} for the sectors that matter to `index` (all sectors for indices not in INDEX_SECTORS)."""
    want = INDEX_SECTORS.get(index)
    rel = [r for r in heat or [] if (want is None or r["Sector"] in want) and r.get("Status") in ("Bullish", "Bearish")]
    return {"up": sum(1 for r in rel if r["Status"] == "Bullish"), "dn": sum(1 for r in rel if r["Status"] == "Bearish"),
            "n": len(rel), "names": [r["Sector"] for r in rel]}


def index_context(spot, opens, vix, heat, index):
    """What research() reads: today's open and VIX-implied range, plus the sector counts for the index."""
    sv = sector_view(heat, index)
    day_range = expected_range(opens.get("Day"), vix, "Day")
    return {"day_open": opens.get("Day"), "day_range": day_range, "sector_up": sv["up"], "sector_dn": sv["dn"], "sector_n": sv["n"],
            "pivots": fib_pivots(**opens["prev"]) if opens.get("prev") else None}


# ----------------------------------------------------------------------------------------------- the user's workbook
def _cell(ws, r, c):
    return ws.cell(r, c).value


def _levels_block(ws, r0, c0):
    """Read a BUY ABOVE / SELL BELOW block whose label is at (r0, c0): trigger in the next cell, targets T1.. and SL below it."""
    out = {"trigger": _cell(ws, r0, c0 + 1), "targets": {}, "sl": None}
    for r in range(r0 + 1, r0 + 12):
        lab = str(_cell(ws, r, c0) or "").strip().upper()
        val = _cell(ws, r, c0 + 1)
        if lab.startswith("T") and lab[1:].isdigit():
            out["targets"][lab] = val
        elif lab == "SL":
            out["sl"] = val
            break
        elif not lab:
            break
    return out


def parse_option_analysis(file_like):
    """Parse an uploaded OPTION_ANALYSIS workbook into {'date','time','vix','indices','sectors','notes'}.
    indices = {'NIFTY' / 'BANKNIFTY': {'opens','prev_close','ltp','pivots','buy','sell','ranges'}}. Sheet values that fail a sanity check
    (for example a stop-loss 25% away from its trigger) are dropped and listed in `notes`. Raises ValueError if it is not that workbook."""
    import openpyxl
    wb = openpyxl.load_workbook(file_like, data_only=True)
    if "summary" not in wb.sheetnames:
        raise ValueError("this does not look like the OPTION_ANALYSIS workbook (no 'summary' sheet)")
    ws, notes = wb["summary"], []
    date = _cell(ws, 2, 3)
    when = {"date": date.date() if hasattr(date, "date") else None, "time": str(_cell(ws, 2, 6) or "")[:19]}
    grid = {(r, c): ws.cell(r, c).value for r in range(1, 90) for c in range(1, 20)}
    find = lambda text, col=None: next(((r, c) for (r, c), v in sorted(grid.items()) if isinstance(v, str) and v.strip().upper() == text
                                       and (col is None or c == col)), None)
    # VIX per period start and the index opens (rows: INDIA VIX, NIFTY_50, NIFTY_BANK; columns C, D, F, H = year, month, week, prev close)
    vix, indices = {}, {"NIFTY": {}, "BANKNIFTY": {}}
    pos = find("INDIA VIX", 2)
    if pos:
        r = pos[0]
        vix = {"Year": _cell(ws, r, 3), "Month": _cell(ws, r, 4), "Week": _cell(ws, r, 6), "Day": _cell(ws, r, 8), "ltp": _cell(ws, r, 9)}
        for name, label in (("NIFTY", "NIFTY_50"), ("BANKNIFTY", "NIFTY_BANK")):
            rr = next((x for x in range(r + 1, r + 5) if str(_cell(ws, x, 2) or "").strip().upper() == label), None)
            if rr:
                indices[name].update(opens={"Year": _cell(ws, rr, 3), "Month": _cell(ws, rr, 4), "Week": _cell(ws, rr, 6)},
                                     prev_close=_cell(ws, rr, 8), ltp=_cell(ws, rr, 9), open=_cell(ws, rr, 10),
                                     low=_cell(ws, rr, 11), high=_cell(ws, rr, 12))
                indices[name]["opens"]["Day"] = _cell(ws, rr, 10)
    # Fibonacci pivots: the PIVOT row, three resistances above it and three supports below it (by position: the BANK NIFTY S labels
    # in the sheet are shifted by one row, so labels are not trusted)
    for name, col in (("NIFTY", 3), ("BANKNIFTY", 13)):
        hit = next(((r, c) for (r, c), v in sorted(grid.items()) if c == col - 1 and isinstance(v, str) and v.strip().upper() == "PIVOT"), None)
        if hit:
            r = hit[0]
            vals = [_cell(ws, r + k, col) for k in range(-3, 4)]
            if all(_num(v) for v in vals):
                indices[name]["pivots"] = dict(zip(("R3", "R2", "R1", "P", "S1", "S2", "S3"), map(float, vals)))
            else:
                notes.append(f"{name}: pivot block is incomplete in the sheet and was skipped")
    # BUY ABOVE / SELL BELOW blocks
    for (r, c), v in sorted(grid.items()):
        if not isinstance(v, str):
            continue
        t = v.strip().upper().replace(" ", "")
        if t in ("BUYABOVE", "SELLBELOW"):
            name = "NIFTY" if c < 8 else "BANKNIFTY"
            blk = _levels_block(ws, r, c)
            trig = blk["trigger"]
            if not _num(trig):
                continue
            if _num(blk["sl"]) and abs(float(blk["sl"]) / float(trig) - 1) > 0.02:
                notes.append(f"{name} {v.strip()}: the sheet's stop-loss {float(blk['sl']):,.2f} is {abs(float(blk['sl']) / float(trig) - 1):.0%} "
                             f"from the trigger {float(trig):,.2f}, so it was ignored (check the formula in your sheet)")
                blk["sl"] = None
            indices[name]["buy" if t == "BUYABOVE" else "sell"] = blk
    # sector status from the `indices` sheet (rows whose column N says Bullish / Bearish)
    sectors = []
    if "indices" in wb.sheetnames:
        w2 = wb["indices"]
        for r in range(1, 80):
            status = _cell(w2, r, 14)
            if status in ("Bullish", "Bearish") and _num(_cell(w2, r, 7)):
                chg = _cell(w2, r, 5)
                sectors.append({"Sector": str(_cell(w2, r, 2) or _cell(w2, r, 4)).title(), "LTP": float(_cell(w2, r, 7)),
                                "Change %": float(chg) * 100 if _num(chg) else None, "Status": status})
    if all(not v for v in indices.values()):
        raise ValueError("could not find the NIFTY / BANK NIFTY blocks in the 'summary' sheet")
    return {"date": when["date"], "time": when["time"], "vix": vix, "indices": indices, "sectors": sectors, "notes": notes}
