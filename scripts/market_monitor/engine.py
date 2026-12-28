#!/usr/bin/env python3
"""
Market Monitor engine (Kelileo-style breadth + sector momentum).

Data (from 21/12/26, once the Massive bar cache is filled)
  - Stock list + daily bars: Massive (massive_data.py; free plan, 5 calls/min)
  - Industry: industry_map.csv (last industries NASDAQ's screener gave, 16/12/26)
Fallback (Massive key missing or cache not yet filled): the old path
  - Stock list + industry: NASDAQ stock screener API (api.nasdaq.com; down since 18/12/26)
  - ETF / test-issue flags: NASDAQ Trader symbol directory
  - Daily bars: Yahoo Finance via yfinance
Outputs (data/monitor/)
  - breadth_history.csv : one row per session (kept across runs)
  - latest.json         : today's cards, sector tables, run info
"""
import io
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

OUT_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data", "monitor")
HIST_CSV = os.path.join(OUT_DIR, "breadth_history.csv")
LATEST_JSON = os.path.join(OUT_DIR, "latest.json")
INDUSTRY_MAP_CSV = os.path.join(OUT_DIR, "industry_map.csv")  # per-stock industry backup (21/12/26)

# ---- rules (match Kelileo where known) ----
MIN_PRICE = 5.0
MIN_VOL = 300_000            # breadth universe: shares traded that day
MIN_DOLLAR_VOL = 5_000_000   # momentum universe: close x volume that day
MOM_LOOKBACK = 63            # trading days (~1 quarter)
MOM_THRESHOLD = 0.20         # +20% over the lookback
DELTA_DAYS = 21              # Δlift / pace comparison window
MIN_BASE = 20                # industries with fewer stocks are not ranked
Z_CUT = 1.96
PREFILTER_PRICE = 2.0        # skip names below $2 today to cut download size

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*"}

EXCLUDE_NAME = re.compile(
    r"\b(warrants?|rights?|units?|preferred|pfd|notes due|debentures?|subordinated|"
    r"fixed[- ]to[- ]floating|perpetual|cumulative|convertible|fund|municipal|"
    r"closed[- ]end|etn|exchange[- ]traded|"
    r"(?<!american )(?<!global )deposit[ao]ry shares?)\b", re.I)   # 28/12/26: bank preferreds (FRMEP) typed CS; ADRs/GDRs kept

# Closed-end funds that Massive types as common stock (28/12/26, M L approved). Each one's
# Massive description says "closed-end management investment company". BDCs stay in.
# Fixed list: a new CEF listing has to be added here by hand.
EXCLUDE_TICKERS = {"CPZ", "FSCO", "FUND", "TBLD", "OXLC", "PDCC", "BANX"}

log_lines = []


def log(msg):
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}Z] {msg}"
    print(line, flush=True)
    log_lines.append(line)


def yahoo_symbol(sym):
    return str(sym).strip().upper().replace("/", "-").replace(".", "-").replace("^", "-P")


# --------------------------------------------------------------------------
# Universe
# --------------------------------------------------------------------------
def fetch_nasdaq_screener():
    url = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&offset=0&download=true"
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    rows = r.json()["data"]["rows"]
    df = pd.DataFrame(rows)
    df["symbol"] = df["symbol"].astype(str).str.strip()
    return df


def fetch_symdir():
    frames = []
    for url, symcol in [
        ("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", "Symbol"),
        ("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt", "ACT Symbol"),
    ]:
        r = requests.get(url, headers=UA, timeout=60)
        r.raise_for_status()
        txt = "\n".join(l for l in r.text.splitlines() if not l.startswith("File Creation Time"))
        d = pd.read_csv(io.StringIO(txt), sep="|", dtype=str, keep_default_na=False)
        d = d.rename(columns={symcol: "symbol"})
        frames.append(d[["symbol", "Security Name", "ETF", "Test Issue"]])
    return pd.concat(frames, ignore_index=True)


def apply_industry_map(uni, info, screener_ok):
    """Per-stock industry backup (21/12/26).

    The NASDAQ screener is the only source of each stock's industry. From 18/12/26
    it timed out on every GitHub run, so every stock became "Unclassified" and
    Section 6 had nothing to group. industry_map.csv keeps the last industry the
    screener gave for each ticker:
      - screener OK   -> refresh the map with today's industries (old tickers kept)
      - screener down -> fill industries from the map; names not in it stay "Unclassified"
    """
    try:
        m = pd.read_csv(INDUSTRY_MAP_CSV, dtype=str, keep_default_na=False)
    except FileNotFoundError:
        m = pd.DataFrame(columns=["ticker", "industry", "as_of"])
    if screener_ok:
        new = uni.loc[uni["industry"] != "Unclassified", ["ysym", "industry"]].rename(columns={"ysym": "ticker"})
        new["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        m = pd.concat([m[~m["ticker"].isin(new["ticker"])], new], ignore_index=True).sort_values("ticker")
        m.to_csv(INDUSTRY_MAP_CSV, index=False)
        info["industry_source"] = "screener"
        log(f"Industry map refreshed: {len(new)} from screener, {len(m)} tickers in map")
    else:
        hit = uni["ysym"].map(m.set_index("ticker")["industry"]) if len(m) else pd.Series(index=uni.index, dtype=object)
        uni["industry"] = hit.fillna("Unclassified")
        as_of = m["as_of"].max() if len(m) else None
        info["industry_source"] = "backup"
        info["industry_map_as_of"] = as_of
        log(f"Industry from backup map (latest {as_of}): {int(hit.notna().sum())}/{len(uni)} candidates")
    return uni


def build_universe():
    info = {"screener_ok": False, "symdir_ok": False}
    scr = sd = None
    try:
        scr = fetch_nasdaq_screener()
        info["screener_ok"] = True
        log(f"NASDAQ screener rows: {len(scr)}")
    except Exception as e:  # noqa: BLE001
        log(f"NASDAQ screener FAILED: {e!r}")
    try:
        sd = fetch_symdir()
        info["symdir_ok"] = True
        log(f"NASDAQ Trader symbol directory rows: {len(sd)}")
    except Exception as e:  # noqa: BLE001
        log(f"NASDAQ Trader symbol directory FAILED: {e!r}")
    if scr is None and sd is None:
        raise SystemExit("No stock list source reachable — stopping.")

    if sd is not None:
        sd = sd[(sd["ETF"] == "N") & (sd["Test Issue"] == "N")].copy()
        # Name filter uses the screener's names (26/11/26). NASDAQ Trader labels
        # NASDAQ-listed BDCs "- Closed End Fund", which wrongly dropped them while
        # NYSE-listed BDCs stayed. Symbol-directory names are only used as a fallback.
        sd_name_hit = sd["Security Name"].fillna("").str.contains(EXCLUDE_NAME)
        if scr is None:
            sd = sd[~sd_name_hit]
        else:
            sd_dropped_before = set(sd.loc[sd_name_hit, "symbol"])
        sd["ysym"] = sd["symbol"].map(yahoo_symbol)

    if scr is not None:
        scr = scr[~scr["name"].fillna("").str.contains(EXCLUDE_NAME)].copy()
        scr["ysym"] = scr["symbol"].map(yahoo_symbol)
        scr["lastsale_num"] = pd.to_numeric(
            scr["lastsale"].astype(str).str.replace(r"[$,]", "", regex=True), errors="coerce")
        if sd is not None:
            scr = scr[scr["ysym"].isin(set(sd["ysym"]))]
        scr = scr[scr["lastsale_num"].fillna(0) >= PREFILTER_PRICE]
        if sd is not None:
            back = scr[scr["symbol"].isin(sd_dropped_before)]
            log(f"Kept by screener name but flagged by symbol-directory name: {len(back)} "
                + "; ".join(f"{r.symbol}={r['name']}" for _, r in back.head(40).iterrows()))
        uni = scr[["ysym", "name", "sector", "industry"]].copy()
    else:
        uni = sd[["ysym", "Security Name"]].rename(columns={"Security Name": "name"})
        uni["sector"] = ""
        uni["industry"] = ""

    # simple symbols only (drop odd share classes / test tickers Yahoo can't price)
    uni = uni[uni["ysym"].str.fullmatch(r"[A-Z]{1,5}(-[A-Z])?") & ~uni["ysym"].isin(EXCLUDE_TICKERS)]
    uni = uni.drop_duplicates("ysym").reset_index(drop=True)
    uni["industry"] = uni["industry"].fillna("").replace("", "Unclassified")
    uni["sector"] = uni["sector"].fillna("")
    uni = apply_industry_map(uni, info, screener_ok=scr is not None)
    info["candidates"] = int(len(uni))
    log(f"Candidate tickers after filters: {len(uni)}")
    return uni, info


# --------------------------------------------------------------------------
# Massive path (21/12/26)
# --------------------------------------------------------------------------
MASSIVE_MIN_SESSIONS = 470   # 4A needs 200-day SMA + 260 sessions of history
MASSIVE_LOAD_SESSIONS = 520  # about what the Yahoo path downloaded (760 calendar days)


def massive_ready():
    """Top up the bar cache, then say whether it is deep enough to use.

    Returns (use_massive, why, top_up_after). top_up_after is the cache's newest
    session when Yahoo already has a newer one (28/12/26): the run then keeps
    Massive for every cached session and takes only the newer session(s) from Yahoo.
    """
    import massive_data as M
    if not M.key():
        return False, "MASSIVE_API_KEY missing", None
    log("MASSIVE_API_KEY: present")
    try:
        M.update_cache(OUT_DIR, log=log, max_calls=8)
    except Exception as e:  # noqa: BLE001
        log(f"Massive cache update failed: {e!r}")
    have = M.cached_sessions(OUT_DIR)
    n = len(have)
    if n < MASSIVE_MIN_SESSIONS:
        return False, f"Massive cache has {n} sessions, need {MASSIVE_MIN_SESSIONS} (run the backfill workflow)", None
    # Free plan only serves a session after "end of day". If Yahoo already has a newer
    # session than the cache, use the Yahoo path this run so the page is not a day behind.
    try:
        import yfinance as yf
        spy = yf.download("SPY", period="10d", auto_adjust=False, progress=False)
        y_idx = list(spy.index)
        now_et = pd.Timestamp.now(tz="America/New_York")
        if y_idx and pd.Timestamp(y_idx[-1]).date() == now_et.date() and (now_et.hour, now_et.minute) < (16, 45):
            y_idx = y_idx[:-1]   # today's bar is still in progress (same rule as index_atr_distance)
        y_last = str(pd.Timestamp(y_idx[-1]).date()) if y_idx else None
    except Exception as e:  # noqa: BLE001
        y_last = None
        log(f"Yahoo SPY check failed: {e!r}")
    if y_last and y_last > have[-1]:
        return False, f"Massive newest session {have[-1]}, Yahoo already has {y_last}", have[-1]
    return True, f"Massive cache {n} sessions, newest {have[-1]}", None


def yahoo_top_up(close, vol, after):
    """Add Yahoo bars only for sessions after `after` (the Massive cache's newest).

    24/12/26: the full Yahoo path got 22/12 bars for 19 of 5,568 tickers, and SPY had
    no 22/12 row either, so 22/12 vanished and Up4/Dn4 became a two-day change.
    Older sessions now always come from the Massive cache.
    """
    after = pd.Timestamp(after)
    start = (after - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    yc, yv, failed = download_bars(list(close.columns), start)
    if yc.empty:
        log("Yahoo top-up: no data; page stays on the Massive session")
        return close, vol, failed
    yc.index, yv.index = pd.to_datetime(yc.index), pd.to_datetime(yv.index)
    new = [d for d in yc.index if d > after]
    prev_n = int(close.iloc[-1].notna().sum())
    for d in new:
        n = int(yc.loc[d].notna().sum())
        log(f"Yahoo top-up {d.date()}: {n} tickers priced (Massive {after.date()}: {prev_n})")
    if not new:
        return close, vol, failed
    close = pd.concat([close, yc.loc[new].reindex(columns=close.columns)])
    vol = pd.concat([vol, yv.loc[new].reindex(columns=vol.columns)])
    return close.sort_index(), vol.sort_index(), failed


def load_massive():
    import massive_data as M
    info = {"source": "massive", "screener_ok": False, "symdir_ok": False}
    lst = M.stock_list(log)
    lst = lst[~lst["name"].fillna("").str.contains(EXCLUDE_NAME)].copy()
    lst["ysym"] = lst["ticker"].map(yahoo_symbol)
    lst = lst[lst["ysym"].str.fullmatch(r"[A-Z]{1,5}(-[A-Z])?")].drop_duplicates("ysym")
    lst = lst[~lst["ysym"].isin(EXCLUDE_TICKERS)]
    sessions = M.cached_sessions(OUT_DIR)[-MASSIVE_LOAD_SESSIONS:]
    splits = M.splits_since(OUT_DIR, sessions[0], log)
    close, vol = M.load_cache(OUT_DIR, tickers=set(lst["ticker"]), sessions=MASSIVE_LOAD_SESSIONS, splits=splits)
    ren = dict(zip(lst["ticker"], lst["ysym"]))
    close, vol = close.rename(columns=ren), vol.rename(columns=ren)
    lastc = close.ffill().iloc[-1]
    keep = set(lastc.index[lastc >= PREFILTER_PRICE])
    uni = lst[lst["ysym"].isin(keep)][["ysym", "name"]].copy().reset_index(drop=True)
    uni["sector"] = ""
    uni["industry"] = "Unclassified"
    uni = apply_industry_map(uni, info, screener_ok=False)
    info["candidates"] = int(len(uni))
    cols = list(uni["ysym"])
    close, vol = close[cols], vol.reindex(columns=cols)
    log(f"Massive: {len(lst)} listed common/ADR names, {len(uni)} candidates (last close >= ${PREFILTER_PRICE:.0f}); "
        f"bars {close.shape[0]} sessions {close.index[0].date()} -> {close.index[-1].date()}")
    return uni, info, close, vol, []


# --------------------------------------------------------------------------
# Prices
# --------------------------------------------------------------------------
def download_bars(tickers, start, batch=200, pause=2.0):
    import yfinance as yf
    closes, vols, failed = [], [], []
    for i in range(0, len(tickers), batch):
        chunk = tickers[i:i + batch]
        for attempt in range(3):
            try:
                df = yf.download(chunk, start=start, auto_adjust=False, group_by="column",
                                 threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                log(f"batch {i // batch} attempt {attempt + 1} failed: {e!r}")
                time.sleep(10 * (attempt + 1))
                df = None
        if df is None or df.empty:
            failed += chunk
            continue
        c = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": chunk[0]})
        v = df["Volume"] if isinstance(df.columns, pd.MultiIndex) else df[["Volume"]].rename(columns={"Volume": chunk[0]})
        closes.append(c)
        vols.append(v)
        got = set(c.columns[c.notna().any()])
        failed += [t for t in chunk if t not in got]
        if (i // batch) % 5 == 0:
            log(f"downloaded {min(i + batch, len(tickers))}/{len(tickers)}")
        time.sleep(pause)
    close = pd.concat(closes, axis=1) if closes else pd.DataFrame()
    vol = pd.concat(vols, axis=1) if vols else pd.DataFrame()
    close = close.loc[:, ~close.columns.duplicated()]
    vol = vol.loc[:, ~vol.columns.duplicated()]
    return close, vol, failed


def wilder_atr(h, l, c, n=14):
    pc = c.shift(1)
    tr = pd.concat([(h - l), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def index_atr_distance(start):
    import yfinance as yf
    out = {}
    for sym in ["SPY", "QQQ", "^GSPC"]:
        df = yf.download(sym, start=start, auto_adjust=False, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        out[sym] = df
    res = pd.DataFrame(index=out["SPY"].index)
    for sym in ["SPY", "QQQ"]:
        d = out[sym]
        ema50 = d["Close"].ewm(span=50, adjust=False, min_periods=50).mean()
        pc = d["Close"].shift(1)
        tr = pd.concat([d["High"] - d["Low"], (d["High"] - pc).abs(), (d["Low"] - pc).abs()], axis=1).max(axis=1)
        atr_sma = tr.rolling(14, min_periods=14).mean()
        atr_w = wilder_atr(d["High"], d["Low"], d["Close"], 14)
        res[f"{sym.lower()}_atr"] = (d["Close"] - ema50) / atr_sma
        res[f"{sym.lower()}_atr_w"] = (d["Close"] - ema50) / atr_w
    res["sp500"] = out["^GSPC"]["Close"].reindex(res.index)
    now_et = pd.Timestamp.now(tz="America/New_York")
    if len(res) and res.index[-1].date() == now_et.date() and (now_et.hour, now_et.minute) < (16, 45):
        log(f"Dropping {res.index[-1].date()}: US session not closed yet (ET {now_et:%H:%M})")
        res = res.iloc[:-1]
    return res


# --------------------------------------------------------------------------
# Breadth (pure functions — unit-testable)
# --------------------------------------------------------------------------
def compute_breadth(close, vol):
    close = close.sort_index()
    vol = vol.reindex_like(close)
    prev = close.shift(1)
    ret1 = close / prev - 1
    ema20 = close.ewm(span=20, adjust=False, min_periods=20).mean()
    sma50 = close.rolling(50, min_periods=50).mean()
    ret_mom = close / close.shift(MOM_LOOKBACK) - 1

    valid = close.notna() & prev.notna()
    b_uni = valid & (close >= MIN_PRICE) & (vol >= MIN_VOL)
    m_uni = valid & (close >= MIN_PRICE) & (vol >= MIN_VOL) & (close * vol >= MIN_DOLLAR_VOL) & ret_mom.notna()

    up4 = (b_uni & (ret1 >= 0.04)).sum(axis=1)
    dn4 = (b_uni & (ret1 <= -0.04)).sum(axis=1)
    e20 = b_uni & ema20.notna()
    e50 = b_uni & sma50.notna()
    pct20 = 100 * (e20 & (close > ema20)).sum(axis=1) / e20.sum(axis=1).replace(0, np.nan)
    pct50 = 100 * (e50 & (close > sma50)).sum(axis=1) / e50.sum(axis=1).replace(0, np.nan)
    mom_n = (m_uni & (ret_mom >= MOM_THRESHOLD)).sum(axis=1)
    mom_u = m_uni.sum(axis=1)

    h = pd.DataFrame({
        "universe": b_uni.sum(axis=1),
        "up4": up4, "dn4": dn4,
        "pct20": pct20, "pct50": pct50,
        "mom_n": mom_n, "mom_univ": mom_u,
    })
    h["ratio10"] = h["up4"].rolling(10).sum() / h["dn4"].rolling(10).sum().replace(0, np.nan)
    h["mom_pct"] = 100 * h["mom_n"] / h["mom_univ"].replace(0, np.nan)
    # drop sessions with too few stocks priced (warm-up, or a partial bar)
    good = h["universe"] >= 0.5 * h["universe"].rolling(20, min_periods=1).median()
    h = h[good & (h["mom_univ"] > 0)]
    return h


def compute_sectors(close, vol, uni, asof, keyfn=None):
    """Kelileo-style industry table for session `asof`."""
    close = close.sort_index()
    i = close.index.get_loc(asof)
    if i < MOM_LOOKBACK + DELTA_DAYS:
        return None
    c0 = close.iloc[i]
    v0 = vol.reindex_like(close).iloc[i]
    r63 = c0 / close.iloc[i - MOM_LOOKBACK] - 1
    r21 = c0 / close.iloc[i - DELTA_DAYS] - 1
    prev = close.iloc[i - 1]
    in_u = c0.notna() & prev.notna() & (c0 >= MIN_PRICE) & (v0 >= MIN_VOL) & (c0 * v0 >= MIN_DOLLAR_VOL) & r63.notna()
    U = in_u[in_u].index
    raw_ind = uni.set_index("ysym")["industry"].reindex(U).fillna("Unclassified")
    ind = raw_ind
    unmapped = []
    if keyfn is not None:
        ind = raw_ind.map(lambda x: keyfn(x) or "Unclassified")
        unmapped = sorted({str(x).strip() for x, g in zip(raw_ind, ind)
                           if g == "Unclassified" and str(x).strip() not in ("", "Unclassified", "nan")})

    mom = (r63[U] >= MOM_THRESHOLD)
    N, K = len(U), int(mom.sum())
    p = K / N if N else float("nan")

    # 21 sessions ago, same fixed set of stocks (Kelileo: "固定同一批股票")
    r63_then = close.iloc[i - DELTA_DAYS] / close.iloc[i - DELTA_DAYS - MOM_LOOKBACK] - 1
    has_then = r63_then[U].notna()
    mom_then = (r63_then[U] >= MOM_THRESHOLD) & has_then
    p_then = mom_then.sum() / has_then.sum() if has_then.sum() else float("nan")

    rows = []
    for g, idx in ind.groupby(ind).groups.items():
        n = len(idx)
        k = int(mom[idx].sum())
        share = k / n
        lift = share / p if p else float("nan")
        z = (k - n * p) / math.sqrt(n * p * (1 - p)) if 0 < p < 1 else float("nan")
        med63 = float(np.nanmedian(r63[idx])) * 100
        med21 = float(np.nanmedian(r21[idx])) * 100
        n_then = int(has_then[idx].sum())
        lift_then = ((mom_then[idx].sum() / n_then) / p_then) if n_then and p_then else float("nan")
        mom_idx = [t for t in idx if mom[t]]
        mom_list = sorted(mom_idx, key=lambda t: -float(r63[t]))
        rows.append({
            "industry": g, "base": n, "mom": k, "share": 100 * share, "lift": lift, "z": z,
            "median63": med63, "median21": med21, "pace": med21 - med63 / 3,
            "lift_then": lift_then, "dlift": lift - lift_then,
            "mom_list": [[t, 100 * float(r63[t])] for t in mom_list],
            "members": ([[str(k).strip(), int(v)] for k, v in raw_ind[idx].value_counts().items()]
                        if keyfn is not None else None),
        })
    t = pd.DataFrame(rows)
    corr = float(t.loc[t["base"] >= MIN_BASE, ["dlift", "pace"]].corr().iloc[0, 1]) if len(t) > 2 else float("nan")
    return {
        "asof": str(pd.Timestamp(asof).date()),
        "N": N, "K": K, "p": 100 * p, "p_then": 100 * p_then,
        "n_groups": int((t["industry"] != "Unclassified").sum()),
        "n_ranked": int(((t["base"] >= MIN_BASE) & (t["industry"] != "Unclassified")).sum()),
        "n_small": int(((t["base"] < MIN_BASE) & (t["industry"] != "Unclassified")).sum()),
        "unclassified": t[t["industry"] == "Unclassified"].to_dict("records"),
        "dlift_pace_corr": corr,
        "unmapped": unmapped,
        "rows": t[t["industry"] != "Unclassified"].to_dict("records"),
    }


def check_health(h, close, idx, coverage, info):
    """Plain checks the page and the 06:37 scheduled task read (28/12/26).

    A problem means the numbers may be wrong: a recent session is missing, a recent
    session has far fewer stocks priced than usual, or the latest session is not
    the newest one SPY has closed.
    """
    problems = []
    hi = pd.to_datetime(h.index)
    last = hi[-1]
    # sessions known from any source (stock bars, SPY, Massive cache), last 10, up to `last`
    known = set(pd.to_datetime(close.index)) | set(pd.to_datetime(idx.index))
    try:
        import massive_data as M
        known |= {pd.Timestamp(d) for d in M.cached_sessions(OUT_DIR)}
    except Exception:  # noqa: BLE001
        pass
    recent = sorted(d for d in known if d <= last)[-10:]
    missing = [str(d.date()) for d in recent if d not in set(hi)]
    if missing:
        problems.append(f"sessions missing from breadth: {missing}")
    spy_last = pd.to_datetime(idx.index)[-1]
    if last < spy_last:
        problems.append(f"latest session {last.date()} is older than SPY's {spy_last.date()}")
    priced = close.notna().sum(axis=1)
    base = priced.iloc[-25:-5].median() if len(priced) > 25 else priced.median()
    thin = {str(d.date()): int(n) for d, n in priced.iloc[-5:].items() if base and n < 0.8 * base}
    if thin:
        problems.append(f"sessions with few stocks priced (usual ~{int(base)}): {thin}")
    if coverage and coverage.get("liquid_total"):
        lt, lp = coverage["liquid_total"], coverage["liquid_priced"]
        if lt < 0.5 * float(h["universe"].iloc[-20:].median()):
            problems.append(f"coverage base too small: {lp}/{lt} liquid names")
        elif lp < 0.95 * lt:
            problems.append(f"coverage low: {lp}/{lt} liquid names")
    return {"ok": not problems, "problems": problems, "source": info.get("source"),
            "priced_last5": {str(d.date()): int(n) for d, n in priced.iloc[-5:].items()}}


def clean(o):
    """Make an object JSON-safe: NaN/inf -> None, numpy scalars -> Python."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        f = float(o)
        return None if (math.isnan(f) or math.isinf(f)) else round(f, 4)
    return o


# --------------------------------------------------------------------------
def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    started = datetime.now(timezone.utc)
    start = (started - timedelta(days=760)).strftime("%Y-%m-%d")

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    use_massive, why, top_up_after = massive_ready()
    src = "Massive" if use_massive else ("Massive + Yahoo (newest session only)" if top_up_after else "Yahoo")
    log(f"Price source: {src} ({why})")
    if use_massive:
        uni, info, close, vol, failed = load_massive()
    elif top_up_after:
        uni, info, close, vol, failed = load_massive()
        info["source"] = "massive+yahoo"
        close, vol, failed = yahoo_top_up(close, vol, top_up_after)
    else:
        uni, info = build_universe()
        info["source"] = "yahoo"
        close, vol, failed = download_bars(uni["ysym"].tolist(), start)
    log(f"Bars: {close.shape[1]} tickers x {close.shape[0]} days; no data for {len(failed)}")
    if close.empty:
        raise SystemExit("No price data — stopping.")

    # retry tickers that have history but no bar on the latest session (Yahoo only)
    last = close.index[-1]
    miss = [] if use_massive else [t for t in close.columns if pd.isna(close.at[last, t]) and close[t].notna().any()]
    log(f"Missing latest bar ({pd.Timestamp(last).date()}): {len(miss)} tickers, e.g. {miss[:15]}")
    if miss:
        rstart = (pd.Timestamp(last) - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
        rc, rv, _ = download_bars(miss, rstart, batch=50)
        if not rc.empty:
            rc.index = pd.to_datetime(rc.index)
            close.index = pd.to_datetime(close.index)
            vol.index = pd.to_datetime(vol.index)
            for t in rc.columns:
                ok = rc[t].dropna()
                ok = ok[ok.index.isin(close.index)]
                close.loc[ok.index, t] = ok
                vol.loc[ok.index, t] = rv[t].reindex(ok.index)
        still = [t for t in miss if pd.isna(close.at[last, t])]
        log(f"Retry recovered {len(miss) - len(still)}; still missing {len(still)}, e.g. {still[:15]}")
    # Coverage note (02/12/26): never drop a session. Record how many liquid names
    # (prior session close >= $5 and volume >= 300k) have a bar on the latest session;
    # the page shows it. Thin SPAC/blank-check names often have no bar, which is normal.
    coverage = None
    if len(close.index) >= 2:
        pc, pv = close.iloc[-2], vol.reindex_like(close).iloc[-2]
        liquid = pc.index[(pc >= MIN_PRICE) & (pv >= MIN_VOL)]
        n_have = int(close.iloc[-1][liquid].notna().sum()) if len(liquid) else 0
        coverage = {"session": str(pd.Timestamp(close.index[-1]).date()), "liquid_priced": n_have,
                    "liquid_total": int(len(liquid)),
                    "missing_liquid": sorted(t for t in liquid if pd.isna(close.iloc[-1][t]))[:30]}
        log(f"Coverage: {coverage['session']} liquid names priced {n_have}/{len(liquid)}")
    # 4A: index constituents above 20/50/200-day SMA (history for line chart)
    ib_mem = {}
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import index_breadth
        _ib = index_breadth.run(close, download_bars, start, OUT_DIR, log)
        ib_mem = _ib[1] if isinstance(_ib, tuple) else {}
    except Exception as e:  # noqa: BLE001
        log(f"4A failed: {e!r}")
    # diagnostics: how many tickers are priced on the last few sessions
    for d in close.index[-3:]:
        log(f"Stocks priced on {pd.Timestamp(d).date()}: {int(close.loc[d].notna().sum())}")
    idx = index_atr_distance(start)
    log(f"SPY/QQQ/^GSPC last session: {pd.Timestamp(idx.index[-1]).date()}")
    # 28/12/26: keep every stock session up to SPY's last closed session. Before, the
    # stock data was reindexed to SPY's dates, so a day missing from Yahoo's SPY
    # (22/12 on 24/12/26) was deleted from breadth too.
    idx.index = pd.to_datetime(idx.index)
    close.index, vol.index = pd.to_datetime(close.index), pd.to_datetime(vol.index)
    keep = close.index[close.index <= idx.index[-1]]
    no_spy = [str(d.date()) for d in keep[-10:] if d not in idx.index]
    if no_spy:
        log(f"Sessions with stock bars but no SPY/^GSPC row (kept; ATR blank): {no_spy}")
    close = close.loc[keep]
    vol = vol.reindex(keep)

    h = compute_breadth(close, vol).join(idx, how="left")
    # Sections 1-3 and 4B context (macro, sentiment, indices, Stockbee)
    try:
        import context
        context.run(h.index[-1], close, ib_mem, OUT_DIR, log)
    except Exception as e:  # noqa: BLE001
        log(f"Context failed: {e!r}")
    # export the latest session's universe, one row per candidate ticker
    try:
        d = h.index[-1]
        di = close.index.get_indexer([pd.Timestamp(d)])[0]
        c0, v0 = close.iloc[di], vol.iloc[di]
        pc = close.iloc[di - 1]
        old = close.iloc[di - MOM_LOOKBACK] if di >= MOM_LOOKBACK else pd.Series(np.nan, index=close.columns)
        ind = uni.set_index("ysym")["industry"]
        ex = pd.DataFrame({"close": c0, "volume": v0, "dollar_vol": c0 * v0,
                           "close_63d_ago": old, "ret_63d_pct": 100 * (c0 / old - 1)})
        ex["has_bar"] = c0.notna() & pc.notna()
        ex["breadth_universe"] = ex.has_bar & (c0 >= MIN_PRICE) & (v0 >= MIN_VOL)
        ex["momentum_universe"] = ex.breadth_universe & (c0 * v0 >= MIN_DOLLAR_VOL) & old.notna()
        ex["momentum_stock"] = ex.momentum_universe & (c0 / old - 1 >= MOM_THRESHOLD)
        ex["industry"] = ind.reindex(ex.index)
        ex.index.name = "ticker"
        ex.sort_index().round(4).to_csv(os.path.join(OUT_DIR, "universe_latest.csv"))
        log(f"Universe export {d}: breadth {int(ex.breadth_universe.sum())}, momentum universe "
            f"{int(ex.momentum_universe.sum())}, momentum {int(ex.momentum_stock.sum())}")
    except Exception as e:  # noqa: BLE001
        log(f"Universe export failed: {e!r}")
    # diagnostics: volume near the 300k line on the latest session
    try:
        d = close.index[-1]
        c0, v0 = close.loc[d], vol.loc[d]
        for t in ["CWT", "NTGR", "INDB"]:
            if t in close.columns:
                log(f"Diag {pd.Timestamp(d).date()} {t}: close {c0[t]:.2f} volume {v0[t]:,.0f}")
        near = ((c0 >= MIN_PRICE) & (c0 * v0 >= MIN_DOLLAR_VOL) & (v0 < MIN_VOL)).sum()
        log(f"Diag: pass $5 and $5M but volume < 300k: {int(near)}")
    except Exception as e:  # noqa: BLE001
        log(f"Diag failed: {e!r}")
    dropped = [str(pd.Timestamp(d).date()) for d in close.index[-5:] if d not in h.index]
    if dropped:
        log(f"Sessions dropped by breadth filter (too few stocks priced): {dropped}")
    health = check_health(h, close, idx, coverage, info)
    log(f"Health: {'OK' if health['ok'] else 'PROBLEM'} {health['problems']}")
    h.index = pd.to_datetime(h.index).date
    h.index.name = "date"

    # keep older rows from previous runs, overwrite overlapping dates
    if os.path.exists(HIST_CSV):
        old = pd.read_csv(HIST_CSV, index_col="date")
        old.index = pd.to_datetime(old.index).date
        old = old[old.index < min(h.index)]
        h = pd.concat([old, h]).sort_index()
    h.index.name = "date"
    h.round(4).to_csv(HIST_CSV)

    asof = close.index[close.index.get_indexer([pd.Timestamp(h.index[-1])])[0]]
    sectors = compute_sectors(close, vol, uni, asof)
    groups = None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from groups import group_of
        groups = compute_sectors(close, vol, uni, asof, keyfn=group_of)
        log(f"Groups: {groups['n_ranked']} ranked; unmapped industries {groups['unmapped']}")
    except Exception as e:  # noqa: BLE001
        log(f"Groups failed: {e!r}")

    themes = None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import themes as th_mod
        from groups import GROUP_ETF
        gex = sorted({e for e in GROUP_ETF.values() if e} | {"XLK", "XLF", "XLV", "XLE", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE", "XLC", "RSP", "IWM"})
        tc, etf_g, stk_g = th_mod.run(start, extra=gex)
        themes = th_mod.compute_themes(tc, asof, etf_g, stk_g, extra=gex)
        log(f"Themes: {themes['n_etf']} ETFs, {themes['n_theme']} stock themes; missing {themes['missing']}")
    except Exception as e:  # noqa: BLE001
        log(f"Themes failed: {e!r}")

    latest = {
        "run_utc": started.strftime("%Y-%m-%d %H:%M"),
        "session": str(h.index[-1]),
        "rules": {
            "breadth_universe": f"US common stocks + ADRs (no ETFs/funds/preferreds/warrants/units), close >= ${MIN_PRICE:.0f}, volume >= {MIN_VOL:,} shares that day",
            "momentum_universe": f"close >= ${MIN_PRICE:.0f}, volume >= {MIN_VOL:,} shares, dollar volume >= ${MIN_DOLLAR_VOL/1e6:.0f}M that day; momentum stock = up >= {int(MOM_THRESHOLD*100)}% over {MOM_LOOKBACK} trading days",
            "ma": "% above 20-day EMA and 50-day SMA",
            "atr": "SPY/QQQ: (close - 50-day EMA) / 14-day ATR (simple average of true range)",
            "prefilter": f"tickers priced below ${PREFILTER_PRICE:.0f} today are skipped",
        },
        "universe_info": info,
        "no_data_tickers": len(failed),
        "sectors": sectors,
        "groups": groups,
        "coverage": coverage,
        "health": health,
        "themes": themes,
        "log": log_lines,
    }
    with open(LATEST_JSON, "w", encoding="utf-8") as f:
        json.dump(clean(latest), f, ensure_ascii=False, indent=1, allow_nan=False)
    log(f"Done. Session {latest['session']}; history rows {len(h)}")


if __name__ == "__main__":
    sys.exit(main())
