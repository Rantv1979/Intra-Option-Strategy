"""Pivot-reversal pattern for stocks that gap 1.25-1.5% at the open (NSE equity open = the 9:08 pre-open equilibrium price).

The pattern, for a stock that gapped UP (mirror image for DOWN):
  1. the day's open is NEAR one of yesterday's pivot levels (P = (H+L+C)/3, R1-R3, S1-S3)
  2. within the first seconds, price BREAKS the pivot against the gap (a bar closes below P)
  3. it REVERSES from the open: the first 15-minute candle (9:15-9:30) is red and closes below P  -> SHORT bias
     gap DOWN: open near P, a bar closes above P, first 15-minute candle green and closes above P -> LONG bias

Kite has no 30-second history (the smallest candle is 1 minute). So: live, 30-second bars are built from the app's 2-second price polls
(bars_from_ticks); in the back-study, 1-minute bars are used. Nothing here places an order.
Everything is pure functions except StudyJob, which fetches candles from Kite in a background thread (read-only)."""
import datetime as dt
import json, os, threading, time

DEFAULTS = {"lo": 1.25, "hi": 1.5, "near_pct": 0.25, "break_secs": 30, "break_on": "close"}
OPEN_T, C15_END = dt.time(9, 15), dt.time(9, 30)


def _nts(x):
    """Naive datetime (IST wall clock) from a Kite datetime / pandas Timestamp."""
    if hasattr(x, "to_pydatetime"):
        x = x.to_pydatetime()
    return x.replace(tzinfo=None) if getattr(x, "tzinfo", None) else x


def classic_pivots(h, l, c):
    p = (h + l + c) / 3.0
    return {"P": p, "R1": 2 * p - l, "S1": 2 * p - h, "R2": p + (h - l), "S2": p - (h - l),
            "R3": h + 2 * (p - l), "S3": l - 2 * (h - p)}


LEVELS = ("S3", "S2", "S1", "P", "R1", "R2", "R3")


def pick_level(pivots, open_px, side, near_pct):
    """The pivot LEVEL (P, R1-R3, S1-S3) the day opened nearest to, within near_pct. Returns (name, value, open_beyond) or (None, None, False).
    A level on the gap's own side of the open (gap-up: at/below the open; gap-down: at/above) can still be broken against the gap, so those win;
    otherwise the nearest level that is already past the open is returned with open_beyond=True."""
    near = [(abs(open_px - pivots[k]) / pivots[k] * 100, k) for k in LEVELS if k in pivots and pivots[k] > 0
            and abs(open_px - pivots[k]) / pivots[k] * 100 <= near_pct]
    if not near:
        return None, None, False
    ok = [(d, k) for d, k in near if (pivots[k] <= open_px if side == "UP" else pivots[k] >= open_px)]
    d, k = min(ok or near)
    return k, pivots[k], not ok


def gap_side(gap_pct, lo, hi):
    """'UP' / 'DOWN' when 1.25 <= |gap| <= 1.5 (rounded to 2 decimals like NSE shows), else None."""
    g = round(gap_pct, 2)
    if lo <= g <= hi:
        return "UP"
    if -hi <= g <= -lo:
        return "DOWN"
    return None


def bars_from_ticks(points, seconds=30):
    """points: [(epoch_seconds, ltp)] -> OHLC bars [{date(naive IST), open, high, low, close, n}] on fixed `seconds` boundaries."""
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    out, cur, key = [], None, None
    for ts, px in sorted(points):
        t = dt.datetime.fromtimestamp(ts, ist).replace(tzinfo=None)
        k = t.replace(microsecond=0, second=(t.second // seconds) * seconds)
        if k != key:
            if cur:
                out.append(cur)
            cur, key = {"date": k, "open": px, "high": px, "low": px, "close": px, "n": 1}, k
        else:
            cur["high"], cur["low"], cur["close"], cur["n"] = max(cur["high"], px), min(cur["low"], px), px, cur["n"] + 1
    if cur:
        out.append(cur)
    return out


def first15(bars):
    """Aggregate the bars that fall in 9:15-9:30 -> candle dict, or None."""
    w = [b for b in bars if OPEN_T <= _nts(b["date"]).time() < C15_END]
    if not w:
        return None
    return {"open": w[0]["open"], "high": max(b["high"] for b in w), "low": min(b["low"] for b in w), "close": w[-1]["close"],
            "last_bar": _nts(w[-1]["date"]).time(), "n": len(w)}


def analyse_event(side, pivots, day_open, bars, p=None, break_bars=None, bar_secs=60, c15_complete=None):
    """Judge one stock-day against the pattern. `bars` = 1-minute candles from 9:15 (for the 15-minute candle); `break_bars` = optional
    finer bars (30 s from live ticks) used only for the pivot break. Returns a dict with per-step results and a `verdict`."""
    p = {**DEFAULTS, **(p or {})}
    up = side == "UP"
    name, P, beyond = pick_level(pivots, day_open, side, p["near_pct"])
    out = {"side": side, "level": name, "open": day_open, "bias": "SHORT" if up else "LONG"}
    out["near"] = name is not None
    if P is None:                                   # nothing near: report distance to the closest level for the table
        k = min(LEVELS, key=lambda x: abs(day_open - pivots[x]))
        P = pivots[k]
        out["nearest"] = k
    out["pivot"] = P
    out["open_vs_p_pct"] = (day_open / P - 1) * 100
    # the open must still be on the gap's side of the level, otherwise there is no level left to break
    out["open_beyond"] = beyond
    src = break_bars if break_bars else bars
    secs = 30 if break_bars else bar_secs
    n_first = max(1, int(p["break_secs"] // secs))
    first = [b for b in src if _nts(b["date"]).time() >= OPEN_T][:n_first]
    out["break_src"] = f"{secs}s bars" if break_bars else f"{secs}s candles"
    brk = None
    for b in first:
        crossed = (b["close"] < P) if up else (b["close"] > P)
        if p["break_on"] == "touch":
            crossed = (b["low"] < P) if up else (b["high"] > P)
        if crossed and not out["open_beyond"]:
            brk = _nts(b["date"])
            break
    out["break_time"] = brk
    out["break"] = brk is not None
    c = first15(bars)
    out["c15"] = c
    out["c15_opposite"] = out["c15_beyond_p"] = False        # defaults: no 9:15-9:30 candle (late opening / halted stock)
    if c:
        out["c15_pct"] = (c["close"] / c["open"] - 1) * 100
        out["c15_opposite"] = (c["close"] < c["open"]) if up else (c["close"] > c["open"])
        out["c15_beyond_p"] = (c["close"] < P) if up else (c["close"] > P)
    complete = c15_complete if c15_complete is not None else bool(c and c["last_bar"] >= dt.time(9, 29))
    out["c15_complete"] = complete
    if not bars and not break_bars:
        out["verdict"] = "waiting for 9:15"
    elif not out["near"]:
        out["verdict"] = "open not near a pivot level"
    elif out["open_beyond"]:
        out["verdict"] = "open already past the level"
    elif not out["break"]:
        out["verdict"] = "no pivot break in the first %ds" % p["break_secs"]
    elif not c:
        out["verdict"] = "no 9:15-9:30 candles"
    elif not complete:
        out["verdict"] = "pivot broken, 15-min candle forming"
    elif out["c15_opposite"] and out["c15_beyond_p"]:
        out["verdict"] = "REVERSAL confirmed"
    else:
        out["verdict"] = "broke pivot but 15-min candle did not confirm"
    out["confirmed"] = out["verdict"] == "REVERSAL confirmed"
    return out


def simulate_trade(side, level, day_open, bars, p=None):
    """The trader's own rule, tested on 1-minute candles.
    Gap UP -> SHORT, gap DOWN -> LONG. Enter as soon as a candle inside the break window CLOSES through the pivot level against the gap.
    Stop-loss = the day's high so far (SHORT) / low so far (LONG) at that moment. Exit at the close of the 9:15-9:30 candle, or at the stop.
    Returns None when there is no trade, else a dict (entry, sl, exit, reason, ret % (positive = profit), risk %, r multiple)."""
    p = {**DEFAULTS, **(p or {})}
    up = side == "UP"
    if level is None or ((day_open < level) if up else (day_open > level)):
        return None
    bs = sorted([b for b in bars if _nts(b["date"]).time() >= OPEN_T], key=lambda b: _nts(b["date"]))
    n_first = max(1, int(p["break_secs"] // 60))
    k = None
    for i, b in enumerate(bs[:n_first]):
        if _nts(b["date"]).time() >= C15_END:
            break
        if (b["close"] < level) if up else (b["close"] > level):
            k = i
            break
    if k is None:
        return None
    entry = bs[k]["close"]
    sl = max([day_open] + [b["high"] for b in bs[:k + 1]]) if up else min([day_open] + [b["low"] for b in bs[:k + 1]])
    risk = abs(sl - entry) / entry * 100
    if risk <= 0:
        return {"entry": entry, "sl": sl, "exit": entry, "reason": "no risk (entry at the extreme)", "ret": None, "risk_pct": 0.0, "r": None}
    ext, reason = None, "15-min close"
    last = bs[k]
    for b in bs[k + 1:]:
        if _nts(b["date"]).time() >= C15_END:
            break
        last = b
        if (b["high"] >= sl) if up else (b["low"] <= sl):
            ext, reason = sl, "stop-loss"
            break
    if ext is None:
        ext = last["close"]
    ret = ((entry - ext) if up else (ext - entry)) / entry * 100
    return {"entry": entry, "sl": sl, "exit": ext, "reason": reason, "ret": ret, "risk_pct": risk, "r": ret / risk}


def daily_events(daily, p=None, skip_date=None):
    """From daily candles [{date, open, high, low, close}] find the band days. Needs the previous day for the gap and the pivot.
    Returns [{date, side, gap_pct, prev_close, open, close, pivots, near, ret_open_close}] (ret in the bias direction)."""
    p = {**DEFAULTS, **(p or {})}
    rows = sorted(daily, key=lambda r: _nts(r["date"]))
    ev = []
    for i in range(1, len(rows)):
        d, pv = rows[i], rows[i - 1]
        if skip_date is not None and _nts(d["date"]).date() == skip_date:
            continue
        gap = (d["open"] / pv["close"] - 1) * 100
        side = gap_side(gap, p["lo"], p["hi"])
        if not side:
            continue
        piv = classic_pivots(pv["high"], pv["low"], pv["close"])
        direction = -1 if side == "UP" else 1
        ev.append({"date": _nts(d["date"]).date(), "side": side, "gap_pct": round(gap, 2), "prev_close": pv["close"], "open": d["open"],
                   "close": d["close"], "pivots": piv, "near": pick_level(piv, d["open"], side, p["near_pct"])[0] is not None,
                   "level": pick_level(piv, d["open"], side, p["near_pct"])[0],
                   "ret_open_close": direction * (d["close"] / d["open"] - 1) * 100})
    return ev


def day_outcome(event, res):
    """Add the result of the day to an analysed event: return from the 15-min close to the day's close, in the bias direction."""
    c = res.get("c15")
    if not c:
        return None
    direction = -1 if event["side"] == "UP" else 1
    return direction * (event["close"] / c["close"] - 1) * 100


def summarise(rows):
    """Funnel over study rows. Each row: stage flags near / brk / conf and ret_open_close, ret_after15 (bias direction, %)."""
    def stat(sel, key):
        v = [r[key] for r in sel if r.get(key) is not None]
        return {"n": len(sel), "n_ret": len(v), "win_pct": (100.0 * sum(1 for x in v if x > 0) / len(v)) if v else None,
                "avg_ret": (sum(v) / len(v)) if v else None}
    band = list(rows)
    near = [r for r in band if r.get("near")]
    brk = [r for r in near if r.get("brk")]
    conf = [r for r in brk if r.get("conf")]
    return {"Gap band days": stat(band, "ret_open_close"), "...opened near pivot": stat(near, "ret_open_close"),
            "...broke pivot early": stat(brk, "ret_after15"), "...15-min candle confirmed": stat(conf, "ret_after15"),
            "YOUR RULE: enter at break, stop = day high/low, exit 15-min close": stat([r for r in rows if r.get("tr_ret") is not None], "tr_ret")}


class StudyJob:
    """Background study: daily candles for every F&O stock, then 1-minute candles only for band days that opened near the pivot.
    Rate-limited to ~3 Kite history calls a second. Progress is readable from the page while it runs."""

    def __init__(self, kite, symbols, token_of, today, params=None, folder="data", sleep=time.sleep, clock=time.time, days_back=48):
        self.kite, self.symbols, self.token_of, self.today = kite, list(symbols), token_of, today
        self.p = {**DEFAULTS, **(params or {})}
        self.folder, self._sleep, self._clock, self.days_back = folder, sleep, clock, days_back
        self.done = self.total = self.errors = 0
        self.stage = "idle"
        self.rows, self.last_error, self.finished, self.cancelled = [], "", False, False
        self.summary = {}
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name="premarket-study")
        self.stage = "starting"
        self._thread.start()

    def cancel(self):
        self.cancelled = True

    def alive(self):
        return self._thread is not None and self._thread.is_alive()

    def _call(self, fn, *a):
        for attempt in (0, 1):
            try:
                self._sleep(0.36)
                return fn(*a)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {str(e)[:100]}"
                self._sleep(1.0 + attempt)
        self.errors += 1
        return None

    def _run(self):
        try:
            frm = dt.datetime.combine(self.today - dt.timedelta(days=self.days_back), dt.time())
            to = dt.datetime.combine(self.today, dt.time(23, 59))
            self.total = len(self.symbols)
            self.stage = "daily candles"
            todo = []
            consecutive = 0
            for sym in self.symbols:
                if self.cancelled or consecutive >= 12:
                    break
                tok = self.token_of(sym)
                data = self._call(self.kite.historical_data, tok, frm, to, "day") if tok else None
                self.done += 1
                if not data:
                    consecutive += 1
                    continue
                consecutive = 0
                ev = daily_events(data, self.p, skip_date=self.today)
                for e in ev:
                    row = {"symbol": sym, "date": str(e["date"]), "side": e["side"], "gap_pct": e["gap_pct"], "open": e["open"], "close": e["close"],
                           "level": e["level"], "pivot": round(e["pivots"][e["level"] or "P"], 2), "near": e["near"], "ret_open_close": round(e["ret_open_close"], 3),
                           "brk": None, "conf": None, "ret_after15": None,
                           "tr_entry": None, "tr_sl": None, "tr_exit": None, "tr_reason": None, "tr_ret": None, "tr_r": None, "_ev": e, "_tok": tok}
                    self.rows.append(row)
                    if e["near"]:
                        todo.append(row)
            self.stage = "minute candles (near-pivot days)"
            self.done, self.total = 0, len(todo)
            for row in todo:
                if self.cancelled:
                    break
                e = row["_ev"]
                d0 = dt.datetime.combine(e["date"], OPEN_T)
                bars = self._call(self.kite.historical_data, row["_tok"], d0, d0.replace(hour=15, minute=30), "minute")
                self.done += 1
                if not bars:
                    continue
                try:
                    res = analyse_event(e["side"], e["pivots"], e["open"], bars, self.p, bar_secs=60, c15_complete=True)
                    row["brk"], row["conf"] = res["break"], res["confirmed"]
                    row["ret_after15"] = None if day_outcome(e, res) is None else round(day_outcome(e, res), 3)
                    tr = simulate_trade(e["side"], e["pivots"].get(e["level"]), e["open"], bars, self.p)
                    if tr:
                        row.update(tr_entry=round(tr["entry"], 2), tr_sl=round(tr["sl"], 2), tr_exit=round(tr["exit"], 2), tr_reason=tr["reason"],
                                   tr_ret=None if tr["ret"] is None else round(tr["ret"], 3), tr_r=None if tr["r"] is None else round(tr["r"], 2))
                except Exception as ex:                      # one odd stock-day must not kill the whole study
                    self.errors += 1
                    self.last_error = f"{row['symbol']} {row['date']}: {type(ex).__name__}: {ex}"
            self.rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in self.rows]
            self.summary = summarise(self.rows)
            self._save()
            self.stage = "cancelled" if self.cancelled else "done"
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            self.stage = "failed"
        finally:
            self.finished = True

    def _save(self):
        try:
            os.makedirs(self.folder, exist_ok=True)
            with open(os.path.join(self.folder, f"premarket_study_{self.today}.json"), "w") as f:
                json.dump({"params": self.p, "rows": self.rows, "summary": self.summary, "errors": self.errors}, f)
        except Exception:
            pass


def load_study(folder, day):
    p = os.path.join(folder, f"premarket_study_{day}.json")
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p))
    except Exception:
        return None
