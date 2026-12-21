"""
Massive (ex-Polygon) data layer (21/12/26).

Why: api.nasdaq.com stopped answering GitHub runners on 18/12/26 (stock list +
industry), and yfinance is also unofficial. Massive's free "Basic" plan gives the
whole US market's daily bars in one call per session.

Plan limits (M L's account, 21/12/26): 5 calls/minute, ~2 years of history, end of day.

Bar cache: data/monitor/bars/YYYY-MM-DD.csv.gz, one file per session, RAW
(unadjusted) close + volume for every ticker Massive returns. Splits are applied
when the cache is loaded, so a split never leaves old files wrong.
  - closed.txt  : weekdays Massive returned no bars for (holidays), so we don't re-ask
  - splits.csv  : split events since the first cached session (refreshed each run)

The API key comes from the MASSIVE_API_KEY environment variable (GitHub secret).
It is never logged.
"""
import gzip
import io
import os
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests

BASE = "https://api.massive.com"
MIN_GAP = 12.5           # seconds between calls -> under 5 calls/minute
STOCK_TYPES = ["CS", "ADRC", "OS", "NYRS"]   # common stock, ADR common, ordinary shares, NY registry
HIST_DAYS = 725          # calendar days the plan allows (2024-12-18 refused, 2024-12-23 OK on 21/12/26)
CLOSED_AFTER_DAYS = 3    # only call a weekday "closed" once it is this many days old
MIN_FULL_DAY = 8000      # a full session has ~11-12k tickers (18/12/26: 12,654); fewer = partial

_last_call = [0.0]


def key():
    return os.environ.get("MASSIVE_API_KEY", "").strip()


class NotEntitled(Exception):
    pass


def _get(url, params=None, log=print, tries=5):
    params = dict(params or {})
    params["apiKey"] = key()
    for attempt in range(tries):
        wait = MIN_GAP - (time.time() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()
        try:
            r = requests.get(url, params=params, timeout=60)
        except requests.RequestException as e:
            log(f"Massive network error ({type(e).__name__}), attempt {attempt + 1}")
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code == 429:
            log(f"Massive 429 rate limit, attempt {attempt + 1}; waiting 65s")
            time.sleep(65)
            continue
        if r.status_code in (401, 403):
            body = r.text[:200]
            if "NOT_AUTHORIZED" in body or "entitle" in body.lower() or "plan" in body.lower():
                raise NotEntitled(f"HTTP {r.status_code}: {body}")
            raise RuntimeError(f"Massive HTTP {r.status_code}: {body}")
        if r.status_code >= 500:
            log(f"Massive HTTP {r.status_code}, attempt {attempt + 1}")
            time.sleep(20 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"Massive: gave up after {tries} attempts: {url.split('?')[0]}")


def _paged(path, params, log=print, max_pages=30):
    out, url, p = [], BASE + path, params
    for _ in range(max_pages):
        j = _get(url, p, log)
        out += j.get("results") or []
        nxt = j.get("next_url")
        if not nxt:
            break
        url, p = nxt, {}          # next_url already carries the cursor; _get adds the key
    return out


# --------------------------------------------------------------------------
# Reference
# --------------------------------------------------------------------------
def stock_list(log=print):
    rows = []
    for t in STOCK_TYPES:
        r = _paged("/v3/reference/tickers", {"type": t, "market": "stocks", "active": "true",
                                             "limit": 1000}, log)
        log(f"Massive tickers type {t}: {len(r)}")
        rows += r
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError("Massive stock list empty")
    return df[["ticker", "name", "type", "primary_exchange"]].drop_duplicates("ticker")


def fetch_splits(since, log=print):
    r = _paged("/stocks/v1/splits", {"execution_date.gte": since, "limit": 5000,
                                     "sort": "execution_date.asc"}, log)
    df = pd.DataFrame(r)
    if df.empty:
        return pd.DataFrame(columns=["ticker", "execution_date", "split_from", "split_to", "adjustment_type"])
    return df[["ticker", "execution_date", "split_from", "split_to", "adjustment_type"]]


# --------------------------------------------------------------------------
# Bar cache
# --------------------------------------------------------------------------
def _bars_dir(out_dir):
    d = os.path.join(out_dir, "bars")
    os.makedirs(d, exist_ok=True)
    return d


def _closed(out_dir):
    p = os.path.join(_bars_dir(out_dir), "closed.txt")
    return set(open(p).read().split()) if os.path.exists(p) else set()


def cached_sessions(out_dir):
    d = _bars_dir(out_dir)
    return sorted(f[:10] for f in os.listdir(d) if f.endswith(".csv.gz"))


def today_et():
    return pd.Timestamp.now(tz="America/New_York").date()


def wanted_days(start=None, end=None):
    end = end or today_et()
    start = start or (end - timedelta(days=HIST_DAYS))
    return [d for d in pd.bdate_range(start, end).date]


def _typical_count(out_dir):
    """Median ticker count of the last 5 cached sessions (None if fewer than 5)."""
    days = cached_sessions(out_dir)[-5:]
    if len(days) < 5:
        return None
    d = _bars_dir(out_dir)
    n = []
    for ds in days:
        with gzip.open(os.path.join(d, f"{ds}.csv.gz"), "rt") as f:
            n.append(sum(1 for _ in f) - 1)
    return int(pd.Series(n).median())


def fetch_day(day, out_dir, log=print):
    """Fetch one session's raw bars. Returns 'ok', 'closed', 'empty' (not ready / partial) or 'refused'."""
    ds = str(day)
    try:
        j = _get(f"{BASE}/v2/aggs/grouped/locale/us/market/stocks/{ds}", {"adjusted": "false"}, log)
    except NotEntitled as e:
        if "end of day" in str(e).lower():      # free plan: today's bars only after the day ends
            log(f"Massive {ds}: not available yet (before end of day)")
            return "empty"
        log(f"Massive refused {ds} (outside plan): {e}")
        return "refused"
    res = j.get("results") or []
    if not res:
        if (today_et() - day).days >= CLOSED_AFTER_DAYS:
            with open(os.path.join(_bars_dir(out_dir), "closed.txt"), "a") as f:
                f.write(ds + "\n")
            return "closed"
        return "empty"
    typical = _typical_count(out_dir)
    floor = max(MIN_FULL_DAY, 0.8 * typical) if typical else MIN_FULL_DAY
    if len(res) < floor:
        log(f"Massive {ds}: only {len(res)} tickers (need >= {int(floor)}); not saved (partial?)")
        return "empty"
    df = pd.DataFrame(res)[["T", "c", "v"]]
    df["c"] = df["c"].round(4)
    df["v"] = df["v"].round(0).astype("int64")
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        gz.write(df.to_csv(index=False).encode())
    with open(os.path.join(_bars_dir(out_dir), f"{ds}.csv.gz"), "wb") as f:
        f.write(buf.getvalue())
    return "ok"


def update_cache(out_dir, log=print, max_calls=None, start=None):
    """Fetch missing sessions, newest first. Returns counts by outcome."""
    have, closed = set(cached_sessions(out_dir)), _closed(out_dir)
    todo = [d for d in wanted_days(start) if str(d) not in have and str(d) not in closed]
    todo = sorted(todo, reverse=True)
    if max_calls is not None:
        todo = todo[:max_calls]
    n = {"ok": 0, "closed": 0, "empty": 0, "refused": 0}
    for i, d in enumerate(todo):
        res = fetch_day(d, out_dir, log)
        n[res] += 1
        if res == "refused":      # older days will be refused too
            break
        if (i + 1) % 20 == 0:
            log(f"Massive backfill: {i + 1}/{len(todo)} days asked; {n}")
    log(f"Massive cache update: asked {sum(n.values())} days -> {n}; cached sessions now {len(cached_sessions(out_dir))}")
    return n


def load_cache(out_dir, tickers=None, sessions=None, splits=None):
    """Return (close, vol) DataFrames, dates x ticker (Massive symbols), split-adjusted."""
    d = _bars_dir(out_dir)
    days = cached_sessions(out_dir)
    if sessions:
        days = days[-sessions:]
    frames = []
    for ds in days:
        df = pd.read_csv(os.path.join(d, f"{ds}.csv.gz"), keep_default_na=False, na_values=[""])
        if tickers is not None:
            df = df[df["T"].isin(tickers)]
        df["date"] = pd.Timestamp(ds)
        frames.append(df)
    if not frames:
        return pd.DataFrame(), pd.DataFrame()
    long = pd.concat(frames, ignore_index=True)
    close = long.pivot_table(index="date", columns="T", values="c", aggfunc="last").astype(float)
    vol = long.pivot_table(index="date", columns="T", values="v", aggfunc="last").astype(float)
    if splits is not None and len(splits):
        close, vol = apply_splits(close, vol, splits)
    return close, vol


def apply_splits(close, vol, splits):
    """Raw -> split-adjusted to today's share basis. Prices before execution_date x from/to."""
    close, vol = close.copy(), vol.copy()
    for s in splits.itertuples(index=False):
        if s.ticker not in close.columns or not s.split_from or not s.split_to:
            continue
        f = float(s.split_from) / float(s.split_to)
        before = close.index < pd.Timestamp(s.execution_date)
        close.loc[before, s.ticker] *= f
        vol.loc[before, s.ticker] /= f
    return close, vol


def splits_since(out_dir, since, log=print):
    p = os.path.join(_bars_dir(out_dir), "splits.csv")
    try:
        s = fetch_splits(since, log)
        s.to_csv(p, index=False)
        log(f"Massive splits since {since}: {len(s)}")
        return s
    except Exception as e:  # noqa: BLE001
        log(f"Massive splits fetch failed: {e!r}; using saved splits.csv")
        return pd.read_csv(p) if os.path.exists(p) else None
