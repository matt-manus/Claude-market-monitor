"""
4A: % of index constituents above their 20/50/200-day simple moving averages,
as a daily history (for a line chart). Uses *today's* member lists for the
whole history (no point-in-time membership), so older values are approximate.

Members: S&P 500, Nasdaq-100 and Dow 30 from Wikipedia; Russell 2000 from the
(Russell 2000 dropped 27/11: no reachable member list).
"""
import io
import os

import pandas as pd
import requests

UA = {"User-Agent": "Mozilla/5.0 (market-monitor; github actions)"}
WIKI = {
    "S&P 500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", ["Symbol"], (450, 600)),
    "Nasdaq-100": ("https://en.wikipedia.org/wiki/Nasdaq-100", ["Ticker", "Symbol"], (90, 110)),
    "Dow 30": ("https://en.wikipedia.org/wiki/Dow_Jones_Industrial_Average", ["Symbol", "Ticker"], (28, 32)),
}
IWM_URL = ("https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/1467271812596.ajax"
           "?fileType=csv&fileName=IWM_holdings&dataType=fund")
HIST_DAYS = 260  # sessions kept in the output


def _ysym(s):
    return str(s).strip().replace(".", "-").replace("/", "-")


def wiki_members(url, cols, expect=(20, 600), log=print):
    html = requests.get(url, headers=UA, timeout=30).text
    tables = pd.read_html(io.StringIO(html))
    best = None
    for t in tables:
        if isinstance(t.columns, pd.MultiIndex):
            t.columns = [" ".join(str(x) for x in c if "Unnamed" not in str(x)).strip() for c in t.columns]
        hit = [c for c in t.columns if any(k.lower() in str(c).lower() for k in cols)]
        if hit and expect[0] <= len(t) <= expect[1]:
            if best is None or len(t) > len(best[0]):
                best = (t, hit[0])
    if best is None:
        log(f"4A no matching table at {url}; tables: {[ (len(t), list(map(str, t.columns))[:5]) for t in tables[:6]]}")
        return []
    t, c = best
    vals = [str(x).split(":")[-1].strip() for x in t[c].dropna()]
    return sorted({_ysym(x) for x in vals if x and x.lower() != "nan"})


def iwm_members():
    r = requests.get(IWM_URL, headers=UA, timeout=30)
    lines = r.text.splitlines()
    k = next((i for i, l in enumerate(lines) if l.startswith("Ticker,")), None)
    if k is None:
        raise ValueError(f"no holdings table (HTTP {r.status_code}, {len(r.text)} bytes, starts {r.text[:80]!r})")
    df = pd.read_csv(io.StringIO("\n".join(lines[k:])))
    df = df[df.get("Asset Class", "Equity") == "Equity"]
    return sorted({_ysym(x) for x in df["Ticker"].dropna() if str(x).strip() not in ("-", "")})


NASDAQ_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
             "Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com",
             "Referer": "https://www.nasdaq.com/"}
FALLBACK_WIKI = {
    "Dow 30": [("https://en.wikipedia.org/wiki/Historical_components_of_the_Dow_Jones_Industrial_Average",
                ["Symbol", "Ticker"], (28, 32))],
    "Nasdaq-100": [("https://en.wikipedia.org/wiki/List_of_Nasdaq-100_companies", ["Ticker", "Symbol"], (90, 110))],
}


def ssga_dia():
    url = ("https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/"
           "holdings-daily-us-en-dia.xlsx")
    r = requests.get(url, headers=UA, timeout=30)
    df = pd.read_excel(io.BytesIO(r.content), skiprows=4)
    return sorted({_ysym(t) for t in df["Ticker"] if isinstance(t, str) and t.strip() and t.strip() != "-"})


def nasdaq100_api():
    r = requests.get("https://api.nasdaq.com/api/quote/list-type/nasdaq100", headers=NASDAQ_UA, timeout=30)
    rows = (((r.json() or {}).get("data") or {}).get("data") or {}).get("rows") or []
    return sorted({_ysym(x["symbol"]) for x in rows if x.get("symbol")})


MEMBERS_CACHE = "index_members_cache.json"  # last good member list per index (21/12/26)


def members(log, out_dir=None):
    import json
    cache_p = os.path.join(out_dir, MEMBERS_CACHE) if out_dir else None
    try:
        cache = json.load(open(cache_p)) if cache_p and os.path.exists(cache_p) else {}
    except Exception:  # noqa: BLE001
        cache = {}
    out = {}
    for name, (url, cols, expect) in WIKI.items():
        try:
            out[name] = wiki_members(url, cols, expect, log)
        except Exception as e:  # noqa: BLE001
            log(f"4A members {name} failed: {e!r}")
            out[name] = []
        if not out[name] and name == "Dow 30":
            try:
                out[name] = ssga_dia()
                log(f"4A Dow 30 from SSGA DIA holdings: {len(out[name])}")
            except Exception as e:  # noqa: BLE001
                log(f"4A Dow 30 SSGA failed: {e!r}")
        for furl, fcols, fexp in FALLBACK_WIKI.get(name, []):
            if out[name]:
                break
            try:
                out[name] = wiki_members(furl, fcols, fexp, log)
            except Exception as e:  # noqa: BLE001
                log(f"4A fallback {furl} failed: {e!r}")
        if not out[name] and cache.get(name, {}).get("members"):
            c = cache[name]
            out[name] = c["members"]
            log(f"4A {name}: all sources failed; using cached list from {c.get('as_of')} ({len(out[name])})")
        elif out[name]:
            cache[name] = {"as_of": str(pd.Timestamp.now(tz="UTC").date()), "members": out[name]}
        if not out[name]:
            del out[name]
        else:
            log(f"4A members {name}: {len(out[name])}")
    if cache_p:
        with open(cache_p, "w") as f:
            json.dump(cache, f, indent=0)
    return out


def compute(close, mem, download, start, log):
    """close: date x ticker closes already downloaded. download(tickers, start)
    -> (close, vol, failed) for any members not in close."""
    need = sorted({t for v in mem.values() for t in v} - set(close.columns))
    if need:
        extra, _, _ = download(need, start)
        extra.index = pd.to_datetime(extra.index)
        close = close.join(extra.reindex(close.index), how="left")
        log(f"4A downloaded {len(need)} extra members")
    rows = []
    for name, tick in mem.items():
        cols = [t for t in tick if t in close.columns]
        if not cols:
            continue
        c = close[cols]
        for n in (20, 50, 200):
            sma = c.rolling(n, min_periods=n).mean()
            ok = c.notna() & sma.notna()
            pct = 100 * ((c > sma) & ok).sum(axis=1) / ok.sum(axis=1).where(ok.sum(axis=1) > 0)
            rows.append(pct.rename(f"{name}|{n}"))
        log(f"4A {name}: {len(cols)}/{len(tick)} members priced")
    if not rows:
        return None
    out = pd.concat(rows, axis=1).iloc[-HIST_DAYS:]
    out.index.name = "date"
    return out.round(2)


def run(close, download, start, out_dir, log):
    mem = members(log, out_dir)
    df = compute(close, mem, download, start, log)
    if df is not None:
        df.to_csv(os.path.join(out_dir, "index_breadth.csv"))
        counts = {k: len(v) for k, v in mem.items()}
        pd.Series(counts).to_json(os.path.join(out_dir, "index_members.json"))
    return df, mem
