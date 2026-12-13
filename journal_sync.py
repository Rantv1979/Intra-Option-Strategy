"""
Optional monthly mirror of the trade journal to a GitHub repo branch (no external database).

Local SQLite / JSON stays the primary store. When a token and repo are supplied, this module copies monthly files to
    <repo>@<branch>:<folder>/option_calls_YYYY-MM.json   and   <folder>/paper_trades_YYYY-MM.csv
using the GitHub contents REST API, and can read them back after a Streamlit Cloud reboot.
Use a PRIVATE repo. Nothing here raises into the caller: methods return (ok, message) and keep `last_error`.
The token is never logged or put into any message.
"""
import base64
import datetime as dt
import hashlib
import time
from urllib.parse import quote

API = "https://api.github.com"


# ------------------------------------------------------------------------------------------------ pure helpers
def month_key(d):
    """date / datetime / 'YYYY-MM-DD...' string -> 'YYYY-MM'. Raises ValueError on unusable input."""
    if isinstance(d, (dt.date, dt.datetime)):
        return f"{d.year:04d}-{d.month:02d}"
    s = str(d).strip()
    if len(s) >= 7 and s[4] == "-" and s[:4].isdigit() and s[5:7].isdigit():
        return s[:7]
    raise ValueError(f"cannot read a month from {d!r}")


def option_calls_name(month):
    return f"option_calls_{month}.json"


def paper_trades_name(month):
    return f"paper_trades_{month}.csv"


def calls_by_month(calls):
    out = {}
    for c in calls or []:
        try:
            out.setdefault(month_key(c.get("date")), []).append(c)
        except Exception:
            continue
    return out


def _is_open(c):
    return str(c.get("status") or "").upper().startswith("OPEN")


def _filled(c):
    return sum(1 for v in c.values() if v not in (None, "", [], {}))


def _better(a, b):
    """True when call `a` should replace `b` (both share an id)."""
    if _is_open(b) != _is_open(a):
        return not _is_open(a)
    ea, eb = str(a.get("exit_time") or ""), str(b.get("exit_time") or "")
    if ea != eb:
        return ea > eb
    return _filled(a) > _filled(b)


def merge_calls(existing, incoming):
    """Union by call['id']; for a shared id keep the more final record. Sorted by (date, time)."""
    merged, extra = {}, []
    for c in list(existing or []) + list(incoming or []):
        cid = c.get("id")
        if cid is None:
            extra.append(c)
        elif cid not in merged or _better(c, merged[cid]):
            merged[cid] = c
    rows = list(merged.values()) + extra
    return sorted(rows, key=lambda c: (str(c.get("date") or ""), str(c.get("time") or "")))


# ------------------------------------------------------------------------------------------------ GitHub client
class GitHubJournal:
    def __init__(self, token, repo, branch="trade-journal", folder="journal", session=None,
                 min_interval_s=120, clock=time.time):
        self._token = token or ""
        self.repo = (repo or "").strip().strip("/")
        self.branch = branch
        self.folder = (folder or "").strip("/")
        self.min_interval_s = float(min_interval_s)
        self.clock = clock
        self._session = session
        self.last_error = ""
        self.last_ok_ts = None
        self._last_push = {}      # name -> clock() of the last successful push attempt
        self._last_hash = {}      # name -> sha256 of the last pushed content

    # ---- basics
    @property
    def enabled(self):
        return bool(self._token and self.repo and "/" in self.repo)

    def _sess(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
        return self._session

    def _headers(self):
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}

    def _clean(self, text):
        t = str(text)
        return t.replace(self._token, "***") if self._token else t

    def _fail(self, msg):
        self.last_error = self._clean(msg)[:300]
        return False, self.last_error

    def _ok(self, msg="ok"):
        self.last_error = ""
        self.last_ok_ts = self.clock()
        return True, msg

    def _path(self, name):
        return f"{self.folder}/{name}" if self.folder else name

    def _url(self, suffix):
        return f"{API}/repos/{self.repo}{suffix}"

    def _contents_url(self, name):
        return self._url("/contents/" + quote(self._path(name), safe="/"))

    @staticmethod
    def _err_text(resp):
        try:
            return str(resp.json().get("message", ""))[:150]
        except Exception:
            return ""

    # ---- branch
    def ensure_branch(self):
        if not self.enabled:
            return False, "journal sync is not configured"
        try:
            s, h = self._sess(), self._headers()
            r = s.get(self._url(f"/git/ref/heads/{quote(self.branch, safe='/')}"), headers=h, timeout=10)
            if r.status_code == 200:
                return self._ok("branch exists")
            if r.status_code != 404:
                return self._fail(f"branch check failed: HTTP {r.status_code} {self._err_text(r)}")
            repo = s.get(self._url(""), headers=h, timeout=10)
            if repo.status_code != 200:
                return self._fail(f"repo lookup failed: HTTP {repo.status_code} {self._err_text(repo)}")
            default = repo.json().get("default_branch", "main")
            base = s.get(self._url(f"/git/ref/heads/{quote(default, safe='/')}"), headers=h, timeout=10)
            if base.status_code != 200:
                return self._fail(f"default branch lookup failed: HTTP {base.status_code} {self._err_text(base)}")
            sha = base.json()["object"]["sha"]
            c = s.post(self._url("/git/refs"), headers=h, timeout=10,
                       json={"ref": f"refs/heads/{self.branch}", "sha": sha})
            if c.status_code in (200, 201):
                return self._ok("branch created")
            return self._fail(f"branch create failed: HTTP {c.status_code} {self._err_text(c)}")
        except Exception as e:
            return self._fail(f"{type(e).__name__}: {e}")

    # ---- read / list
    def list_files(self):
        if not self.enabled:
            return []
        try:
            r = self._sess().get(self._url("/contents/" + quote(self.folder, safe="/")), headers=self._headers(),
                                 params={"ref": self.branch}, timeout=10)
            if r.status_code == 404:
                return []
            if r.status_code != 200:
                self._fail(f"list failed: HTTP {r.status_code} {self._err_text(r)}")
                return []
            data = r.json()
            return sorted(x["name"] for x in data if isinstance(x, dict) and x.get("type", "file") == "file")
        except Exception as e:
            self._fail(f"{type(e).__name__}: {e}")
            return []

    def _get_file(self, name):
        r = self._sess().get(self._contents_url(name), headers=self._headers(), params={"ref": self.branch}, timeout=10)
        return r

    def read(self, name):
        if not self.enabled:
            return None
        try:
            r = self._get_file(name)
            if r.status_code == 404:
                return None
            if r.status_code != 200:
                self._fail(f"read failed: HTTP {r.status_code} {self._err_text(r)}")
                return None
            body = r.json()
            return base64.b64decode(body.get("content", "").replace("\n", ""))
        except Exception as e:
            self._fail(f"{type(e).__name__}: {e}")
            return None

    # ---- write
    def write(self, name, data, force=False):
        if not self.enabled:
            return False, "journal sync is not configured"
        if isinstance(data, str):
            data = data.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        if not force:
            if self._last_hash.get(name) == digest:
                return True, "unchanged"
            last = self._last_push.get(name)
            if last is not None and self.clock() - last < self.min_interval_s:
                return True, "throttled"
        try:
            for attempt in range(2):
                g = self._get_file(name)
                sha = None
                if g.status_code == 200:
                    sha = g.json().get("sha")
                elif g.status_code != 404:
                    return self._fail(f"lookup failed: HTTP {g.status_code} {self._err_text(g)}")
                body = {"message": f"journal: {name}", "content": base64.b64encode(data).decode("ascii"),
                        "branch": self.branch}
                if sha:
                    body["sha"] = sha
                r = self._sess().put(self._contents_url(name), headers=self._headers(), json=body, timeout=10)
                if r.status_code in (200, 201):
                    self._last_hash[name] = digest
                    self._last_push[name] = self.clock()
                    return self._ok("pushed")
                if r.status_code in (409, 422) and attempt == 0:
                    continue
                return self._fail(f"write failed: HTTP {r.status_code} {self._err_text(r)}")
        except Exception as e:
            return self._fail(f"{type(e).__name__}: {e}")
        return self._fail("write failed")

    # ---- UI
    def status_text(self):
        if not self.enabled:
            return "GitHub journal backup: off (set GITHUB_TOKEN and GITHUB_REPO in secrets to turn it on)"
        if self.last_error:
            return f"GitHub journal backup: ERROR - {self.last_error}"
        if self.last_ok_ts:
            when = dt.datetime.fromtimestamp(self.last_ok_ts).strftime("%d %b %H:%M:%S")
            return f"GitHub journal backup: on ({self.repo}@{self.branch}), last OK {when}"
        return f"GitHub journal backup: on ({self.repo}@{self.branch}), nothing pushed yet"
