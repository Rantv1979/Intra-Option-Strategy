"""Background live-price feed. One daemon thread polls ONE Kite quote call (<= 400 instruments) every POLL_S seconds and keeps
the latest prices in memory, so any tab can read a price that is at most a few seconds old without making its own API call.

Why a thread: the Streamlit script is busy for several seconds at a time (scans), and a page can only redraw between runs. The
thread keeps the numbers fresh regardless; the page just reads them. READ-ONLY: it only calls kite.quote(), never an order API.
The thread stops by itself if nobody has asked for prices for IDLE_STOP_S seconds (browser closed), so it never polls for nothing."""
import collections, threading, time

POLL_S = 2.0            # Kite allows ~1 quote call per second; staying at 2 s leaves room for the scanner's own calls
IDLE_STOP_S = 90.0
MAX_KEYS = 400
HISTORY_LEN = 4000      # last ~2 hours of 2-second polls per instrument: enough to build 30-second bars for the first minutes after 9:15


class LiveFeed:
    def __init__(self, kite, poll_s=POLL_S, clock=time.time, sleep=time.sleep):
        self.kite, self.poll_s, self._clock, self._sleep = kite, poll_s, clock, sleep
        self._lock = threading.Lock()
        self._wants, self._data = {}, {}
        self._hist = {}
        self._touched = clock()
        self.last_ok = 0.0
        self.last_error = ""
        self.calls = 0
        self.errors = 0
        self._thread = None
        self._stop = False

    # --- called from the page -------------------------------------------------------------------------------
    def want(self, keys, owner="default"):
        """Declare which instruments a part of the page needs ('NSE:NIFTY 50', 'NSE:RELIANCE', ...). Each owner (tab) has its own list and the
        feed polls the union, so two tabs never overwrite each other. Starts the thread if needed."""
        with self._lock:
            self._wants[owner] = set(keys)
            self._touched = self._clock()
        self.start()

    @property
    def _keys(self):
        return set(list(sorted(set().union(*self._wants.values())))[:MAX_KEYS]) if self._wants else set()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="live-feed", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True

    def snapshot(self):
        with self._lock:
            return {k: dict(v) for k, v in self._data.items()}

    def points(self, key, since=0.0):
        """[(epoch_seconds, ltp)] polled since `since` (oldest first); empty if the instrument was never polled."""
        with self._lock:
            return [(t, p) for t, p in self._hist.get(key, ()) if t >= since]

    def get(self, key):
        with self._lock:
            v = self._data.get(key)
            return dict(v) if v else None

    def age(self):
        return (self._clock() - self.last_ok) if self.last_ok else None

    def alive(self):
        return self._thread is not None and self._thread.is_alive()

    # --- thread ---------------------------------------------------------------------------------------------
    def poll_once(self):
        with self._lock:
            keys = sorted(self._keys)
        if not keys:
            return 0
        q = self.kite.quote(keys)
        now = self._clock()
        n = 0
        with self._lock:
            for k, v in (q or {}).items():
                lp = v.get("last_price")
                if lp:
                    ohlc = v.get("ohlc") or {}
                    self._data[k] = {"ltp": float(lp), "prev_close": ohlc.get("close"), "open": ohlc.get("open"), "high": ohlc.get("high"),
                                     "low": ohlc.get("low"), "volume": v.get("volume"), "tick_time": v.get("last_trade_time"), "ts": now}
                    h = self._hist.get(k)
                    if h is None:
                        h = self._hist[k] = collections.deque(maxlen=HISTORY_LEN)
                    h.append((now, float(lp)))
                    n += 1
        self.last_ok, self.last_error = now, ""
        return n

    def _run(self):
        backoff = 0.0
        while not self._stop:
            if self._clock() - self._touched > IDLE_STOP_S:
                break
            t0 = self._clock()
            try:
                self.calls += 1
                self.poll_once()
                backoff = 0.0
            except Exception as e:               # token expired, rate limit, network: keep the last prices, say why, slow down
                self.errors += 1
                self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
                backoff = min(30.0, max(4.0, backoff * 2))
            self._sleep(max(0.01, self.poll_s - (self._clock() - t0)) + backoff)
