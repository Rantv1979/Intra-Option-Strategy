import sys, base64, datetime as dt
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import journal_sync as js

TOKEN = "ghp_SECRETTOKEN123"


class Resp:
    def __init__(self, code, body=None):
        self.status_code, self._b = code, body if body is not None else {}

    def json(self):
        return self._b


class FakeSession:
    """In-memory GitHub: refs/heads/*, contents per branch with sha."""
    def __init__(self):
        self.refs = {"main": "base-sha"}
        self.files = {"main": {}}          # branch -> {path: (sha, bytes)}
        self.n = 0
        self.force = None                  # queue of forced status codes for PUT
        self.fail_all = None               # status code for every call
        self.puts = 0
        self.seen_auth = []

    def _auth(self, headers):
        self.seen_auth.append(headers.get("Authorization"))

    def get(self, url, headers=None, params=None, timeout=None):
        self._auth(headers or {})
        if self.fail_all:
            return Resp(self.fail_all, {"message": f"boom {TOKEN}"})
        path = url.split("/repos/o/r", 1)[1]
        if path == "":
            return Resp(200, {"default_branch": "main"})
        if path.startswith("/git/ref/heads/"):
            b = path[len("/git/ref/heads/"):]
            return Resp(200, {"object": {"sha": self.refs[b]}}) if b in self.refs else Resp(404, {"message": "Not Found"})
        if path.startswith("/contents/"):
            p = path[len("/contents/"):]
            br = (params or {}).get("ref", "main")
            fs = self.files.get(br, {})
            if p in fs:
                sha, data = fs[p]
                return Resp(200, {"sha": sha, "content": base64.b64encode(data).decode()})
            kids = [{"name": k.split("/", 1)[1], "type": "file"} for k in fs if k.startswith(p + "/")]
            return Resp(200, kids) if kids else Resp(404, {"message": "Not Found"})
        return Resp(404)

    def post(self, url, headers=None, json=None, timeout=None):
        self._auth(headers or {})
        if self.fail_all:
            return Resp(self.fail_all, {"message": f"boom {TOKEN}"})
        assert url.endswith("/git/refs")
        b = json["ref"].split("refs/heads/")[1]
        self.refs[b] = json["sha"]
        self.files[b] = dict(self.files["main"])
        return Resp(201, {})

    def put(self, url, headers=None, json=None, timeout=None):
        self._auth(headers or {})
        self.puts += 1
        if self.fail_all:
            return Resp(self.fail_all, {"message": f"boom {TOKEN}"})
        if self.force:
            code = self.force.pop(0)
            if code:
                return Resp(code, {"message": "conflict"})
        p = url.split("/contents/", 1)[1]
        br = json["branch"]
        fs = self.files.setdefault(br, {})
        if p in fs and json.get("sha") != fs[p][0]:
            return Resp(409, {"message": "sha mismatch"})
        self.n += 1
        fs[p] = (f"sha{self.n}", base64.b64decode(json["content"]))
        return Resp(200 if json.get("sha") else 201, {})


def mk(sess=None, clock=None, **kw):
    return js.GitHubJournal(TOKEN, "o/r", session=sess or FakeSession(), clock=clock or (lambda: 1000.0), **kw)


# --- disabled
for args in ((None, "o/r"), ("t", ""), ("t", "norepo"), ("", "o/r")):
    j = js.GitHubJournal(*args)
    assert not j.enabled
    assert j.write("a", b"x") == (False, "journal sync is not configured")
    assert j.read("a") is None and j.list_files() == [] and j.ensure_branch()[0] is False
    assert "off" in j.status_text()

# --- ensure_branch
s = FakeSession(); j = mk(s)
assert j.enabled and "trade-journal" not in s.refs
ok, msg = j.ensure_branch(); assert ok and "created" in msg and s.refs["trade-journal"] == "base-sha"
ok, msg = j.ensure_branch(); assert ok and "exists" in msg
assert s.seen_auth and all(a == f"Bearer {TOKEN}" for a in s.seen_auth)

# --- write new, update with sha, identical skipped
t = {"now": 1000.0}
s = FakeSession(); j = mk(s, clock=lambda: t["now"]); j.ensure_branch()
assert j.write("option_calls_2026-12.json", b"[1]") == (True, "pushed") and s.puts == 1
assert s.files["trade-journal"]["journal/option_calls_2026-12.json"][1] == b"[1]"
assert j.write("option_calls_2026-12.json", b"[1]") == (True, "unchanged") and s.puts == 1
# throttle: different content inside min interval is deferred, force bypasses
t["now"] += 10
assert j.write("option_calls_2026-12.json", b"[1,2]") == (True, "throttled") and s.puts == 1
assert j.write("option_calls_2026-12.json", b"[1,2]", force=True) == (True, "pushed") and s.puts == 2
assert s.files["trade-journal"]["journal/option_calls_2026-12.json"][1] == b"[1,2]"
t["now"] += 200
assert j.write("option_calls_2026-12.json", "[1,2,3]") == (True, "pushed")      # str accepted, after the interval
assert s.files["trade-journal"]["journal/option_calls_2026-12.json"][1] == b"[1,2,3]"

# --- 409 conflict retried once
s.force = [409]; puts = s.puts
assert j.write("a.csv", b"x", force=True)[0] and s.puts == puts + 2
s.force = [409, 409]
ok, msg = j.write("b.csv", b"y", force=True); assert not ok and "409" in msg and TOKEN not in msg

# --- read round trip, list_files
assert j.read("option_calls_2026-12.json") == b"[1,2,3]" and j.read("missing.json") is None
assert j.list_files() == ["a.csv", "option_calls_2026-12.json"], j.list_files()
assert mk(FakeSession()).list_files() == []

# --- HTTP errors never raise and never leak the token
for code in (401, 404, 500):
    s = FakeSession(); s.fail_all = code; j = mk(s)
    for res in (j.write("a", b"x"), j.ensure_branch()):
        assert res[0] is False and TOKEN not in res[1], res
    assert j.read("a") is None and j.list_files() == []
    assert TOKEN not in j.last_error and TOKEN not in j.status_text() and "ERROR" in j.status_text() or code == 404


class Boom:
    def get(self, *a, **k): raise ConnectionError(f"net down {TOKEN}")
    put = post = get
j = mk(Boom()); r = j.write("a", b"x"); assert r[0] is False and TOKEN not in r[1] and TOKEN not in j.status_text()
assert j.ensure_branch()[0] is False and j.read("a") is None and j.list_files() == []
j = mk(FakeSession()); j.ensure_branch(); assert "last OK" in j.status_text()

# --- merge_calls / calls_by_month / month_key / names
a = {"id": "N-1", "date": "2026-12-02", "time": "09:31:00", "status": "OPEN", "exit_time": None}
a_closed = {"id": "N-1", "date": "2026-12-02", "time": "09:31:00", "status": "SL HIT", "exit_time": "10:00:00", "pnl_per_lot": -5}
b = {"id": "N-2", "date": "2026-12-01", "time": "10:00:00", "status": "TARGET 2", "exit_time": "11:00:00"}
c = {"id": "N-3", "date": "2026-11-30", "time": "09:45:00", "status": "OPEN"}
m = js.merge_calls([a, b], [a_closed, c]); assert [x["id"] for x in m] == ["N-3", "N-2", "N-1"] and m[2]["status"] == "SL HIT"
m = js.merge_calls([a_closed], [a]); assert m == [a_closed]                                  # open never beats closed
later = dict(a_closed, exit_time="10:30:00"); assert js.merge_calls([a_closed], [later])[0]["exit_time"] == "10:30:00"
rich = dict(a, extra=1); assert js.merge_calls([a], [rich])[0].get("extra") == 1             # more fields wins on a tie
assert len(js.merge_calls([{"x": 1}], [{"x": 2}])) == 2 and js.merge_calls(None, None) == []
g = js.calls_by_month([a, b, c, {"id": "bad"}]); assert set(g) == {"2026-12", "2026-11"} and len(g["2026-12"]) == 2
assert js.month_key(dt.date(2026, 12, 8)) == js.month_key(dt.datetime(2026, 12, 8, 9, 0)) == js.month_key("2026-12-08 09:31") == "2026-12"
try:
    js.month_key("junk"); assert False
except ValueError:
    pass
assert js.option_calls_name("2026-12") == "option_calls_2026-12.json" and js.paper_trades_name("2026-12") == "paper_trades_2026-12.csv"
print("JOURNAL SYNC TESTS OK")
