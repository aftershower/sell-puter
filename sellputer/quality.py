"""Fundamentals (cached) and price history stats, plus the "good quality" gate."""

import json
import logging
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

CACHE = Path("cache/fundamentals.json")
INFO_FIELDS = {
    "name": "shortName",
    "sector": "sector",
    "industry": "industry",
    "market_cap": "marketCap",
    "roe": "returnOnEquity",
    "profit_margin": "profitMargins",
    "fcf": "freeCashflow",
    "debt_to_equity": "debtToEquity",
    "forward_pe": "forwardPE",
}
# shortest usual gap between two quarterly reports; estimates err early so crossing checks stay cautious
EARNINGS_GAP_DAYS = 75

log = logging.getLogger(__name__)


def _to_date(val) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.date()
    if isinstance(val, (int, float)) and not math.isnan(val):
        return datetime.fromtimestamp(val, timezone.utc).date()
    if isinstance(val, str):
        try:
            return date.fromisoformat(val[:10])
        except ValueError:
            return None
    return None


def _calendar_earnings_dates(calendar) -> list[date]:
    if calendar is None:
        return []
    raw = None
    if isinstance(calendar, dict):
        raw = calendar.get("Earnings Date")
    elif isinstance(calendar, pd.DataFrame) and "Earnings Date" in calendar.index:
        raw = list(calendar.loc["Earnings Date"])
    if raw is None:
        return []
    items = raw if isinstance(raw, (list, tuple, set)) else [raw]
    return [d for d in (_to_date(x) for x in items) if d is not None]


def _merge_earnings_dates(
    info: dict, calendar, now: datetime | None = None
) -> tuple[str | None, bool, bool]:
    """Return (next_earnings_iso, is_estimated, has_conflict).

    Cross-checks Yahoo `info` timestamps against `ticker.calendar`. If both provide
    future dates that disagree by more than 2 days, conservatively pick the earlier
    date and flag `has_conflict=True`.
    """
    now = now or datetime.now(timezone.utc)
    today = now.date()
    ts_now = now.timestamp()
    stamps = [ts for k in ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd") if (ts := info.get(k))]
    info_future = sorted(datetime.fromtimestamp(ts, timezone.utc).date() for ts in stamps if ts > ts_now)
    cal_future = sorted(d for d in _calendar_earnings_dates(calendar) if d >= today)

    if info_future and cal_future:
        d_info, d_cal = info_future[0], cal_future[0]
        conflict = abs((d_info - d_cal).days) > 2
        return min(d_info, d_cal).isoformat(), False, conflict
    if info_future:
        return info_future[0].isoformat(), False, False
    if cal_future:
        return cal_future[0].isoformat(), False, False
    if stamps:
        last = datetime.fromtimestamp(max(stamps), timezone.utc).date()
        if (today - last).days <= 100:
            return (last + timedelta(days=EARNINGS_GAP_DAYS)).isoformat(), True, False
    return None, False, False


def _next_earnings(info: dict) -> tuple[str | None, bool]:
    nxt, est, _ = _merge_earnings_dates(info, None)
    return nxt, est


def next_event(next_earnings: str | None, risk_date: str | None, today: date) -> str | None:
    """Earliest date a contract should not be held through: the next report, or an event from config
    `risk_dates` (a report date the sources disagree on, a lock-up expiry). Past dates are ignored."""
    return min((d for d in (next_earnings, risk_date) if d and d >= today.isoformat()), default=None)


def _fetch_one(ticker: str) -> dict | None:
    for attempt in range(3):
        try:
            tk = yf.Ticker(ticker)
            info = tk.info
            kind = (info or {}).get("quoteType")
            if kind is None:
                # throttled responses come back partial; never cache those
                raise RuntimeError("incomplete info")
            if kind == "EQUITY":
                rec = {k: info.get(src) for k, src in INFO_FIELDS.items()}
                try:
                    merged = _merge_earnings_dates(info, tk.calendar)
                except Exception as e:  # an odd calendar must not drop the stock
                    log.debug("calendar %s unusable: %s", ticker, e)
                    merged = _merge_earnings_dates(info, None)
                rec["next_earnings"], rec["earnings_estimated"], rec["earnings_conflict"] = merged
            else:  # ETFs etc.: no company fundamentals; kept for the watchlist, rejected elsewhere
                rec = {"not_equity": True, "name": info.get("longName") or info.get("shortName"), "sector": kind}
                rec["next_earnings"], rec["earnings_estimated"], rec["earnings_conflict"] = None, False, False
            rec["fetched"] = datetime.now(timezone.utc).isoformat()
            return rec
        except Exception as e:
            log.debug("info %s attempt %d failed: %s", ticker, attempt, e)
            if attempt < 2:
                time.sleep(2 * (attempt + 1) + random.uniform(0, 1.0))
    log.warning("info %s failed after retries", ticker)
    return None


def _stale(rec: dict, max_age_days: int, today: str) -> bool:
    age = datetime.now(timezone.utc) - datetime.fromisoformat(rec["fetched"])
    # earnings date already passed -> refetch to get the next one
    passed = rec.get("next_earnings") is not None and rec["next_earnings"] < today
    # older versions cached throttled, all-empty records
    empty = not rec.get("not_equity") and rec.get("name") is None and rec.get("market_cap") is None
    no_estimate = not rec.get("not_equity") and "earnings_estimated" not in rec
    unnamed_fund = rec.get("not_equity") and "name" not in rec
    return age > timedelta(days=max_age_days) or passed or empty or no_estimate or unnamed_fund


def fetch_fundamentals(tickers: list[str], max_age_days: int, workers: int) -> dict[str, dict]:
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    today = datetime.now(timezone.utc).date().isoformat()
    todo = [t for t in tickers if t not in cache or _stale(cache[t], max_age_days, today)]
    log.info("fundamentals: %d cached, %d to fetch", len(tickers) - len(todo), len(todo))
    with ThreadPoolExecutor(workers) as pool:
        for ticker, rec in zip(todo, pool.map(_fetch_one, todo)):
            if rec:
                cache[ticker] = rec
    # Yahoo's rate limit drops a run of names; without another try they silently leave the report
    if missing := [t for t in todo if t not in cache]:
        log.info("fundamentals: %d missing, trying them again", len(missing))
        time.sleep(30)
        with ThreadPoolExecutor(2) as pool:
            cache |= {t: rec for t, rec in zip(missing, pool.map(_fetch_one, missing)) if rec}
        if missing := [t for t in missing if t not in cache]:
            log.warning("fundamentals still missing, left out of this report: %s", " ".join(missing))
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps(cache, indent=0))
    return {t: cache[t] for t in tickers if t in cache}


def download_closes(
    tickers: list[str],
    *,
    period: str,
    interval: str = "1d",
    prepost: bool = False,
    auto_adjust: bool = True,
    chunk_size: int = 100,
) -> pd.DataFrame:
    """Download Close prices in chunks with retry/backoff so a single Yahoo hiccup doesn't drop all tickers."""
    unique = list(dict.fromkeys(tickers))
    if not unique:
        return pd.DataFrame()
    frames: list[pd.DataFrame] = []
    for i in range(0, len(unique), chunk_size):
        chunk = unique[i : i + chunk_size]
        raw = None
        for attempt in range(3):
            try:
                raw = yf.download(
                    chunk,
                    period=period,
                    interval=interval,
                    prepost=prepost,
                    auto_adjust=auto_adjust,
                    progress=False,
                    threads=True,
                )
                break
            except Exception as e:
                log.warning("download chunk %d..%d attempt %d failed: %s", i, i + len(chunk), attempt + 1, e)
                if attempt < 2:
                    time.sleep(3 * 2**attempt + random.uniform(0, 1.5))
        if raw is None or raw.empty:
            continue
        closes = raw["Close"] if "Close" in raw else pd.DataFrame()
        if isinstance(closes, pd.Series):
            closes = closes.to_frame(chunk[0])
        elif isinstance(closes, pd.DataFrame) and len(chunk) == 1 and list(closes.columns) == ["Close"]:
            closes = closes.rename(columns={"Close": chunk[0]})
        if not closes.empty:
            frames.append(closes)
        if i + chunk_size < len(unique):
            time.sleep(random.uniform(0.3, 0.8))
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, axis=1)
    return out.loc[:, ~out.columns.duplicated()]


def price_stats(tickers: list[str], short_ok: frozenset[str] = frozenset()) -> dict[str, dict]:
    """`short_ok` tickers (the watchlist) are kept even when newly listed."""
    closes = download_closes(tickers, period="1y", auto_adjust=True)
    stats = {}
    for t in tickers:
        if t not in closes:
            continue
        s = closes[t].dropna()
        if len(s) < (6 if t in short_ok else 60):
            continue
        rets = np.log(s).diff().dropna()
        price = float(s.iloc[-1])
        sma50 = float(s.tail(50).mean()) if len(s) >= 50 else None
        sma200 = float(s.tail(200).mean()) if len(s) >= 200 else None
        ret_3d = float(price / float(s.iloc[-4]) - 1) if len(s) >= 4 else None
        vs_sma50 = float(price / sma50 - 1) if sma50 else None
        stats[t] = {
            "price": price,
            "price_date": s.index[-1].date().isoformat(),
            "hv20": float(rets.tail(20).std() * math.sqrt(252)),
            "hv252": float(rets.std() * math.sqrt(252)),
            "drawdown_52w": float(1 - price / s.max()),
            "above_sma200": bool(sma200 is not None and price > sma200),
            "sma50": sma50,
            "sma200": sma200,
            "ret_3d": round(ret_3d, 4) if ret_3d is not None else None,
            "vs_sma50": round(vs_sma50, 4) if vs_sma50 is not None else None,
            "low_52w": float(s.min()),
            "high_52w": float(s.max()),
        }
    return stats


def latest_prices(tickers: list[str], today: date) -> dict[str, float]:
    """Most recent extended-hours trade today (pre-market, or after-hours for an evening scan), from
    5-minute bars. Older prints (e.g. Friday's after-hours on a weekend) are thin and are ignored."""
    closes = download_closes(tickers, period="1d", interval="5m", prepost=True, auto_adjust=True)
    out = {}
    for t in tickers:
        if t in closes:
            s = closes[t].dropna()
            s = s[[ts.tz_convert("America/New_York").date() == today for ts in s.index]] if len(s) else s
            if len(s):
                out[t] = float(s.iloc[-1])
    return out


def quality_check(f: dict, p: dict, q: dict, core: bool) -> str | None:
    """Return the reason a ticker fails the quality gate, or None if it passes.

    `core` tickers (S&P 500 + the user's own list) skip the fundamentals checks; every
    threshold is optional so config can switch it off by leaving it out.
    """
    def below(value, floor):
        return value is not None and not pd.isna(value) and value < floor

    if f.get("not_equity"):
        return "not_equity"
    if not core:
        if below(f.get("market_cap"), q.get("min_market_cap", 0)):
            return "market_cap"
        if "min_roe" in q and below(f.get("roe"), q["min_roe"]):
            return "roe"
        margin = f.get("profit_margin")
        if q.get("require_profitable") and margin is not None and not pd.isna(margin) and margin <= 0:
            return "unprofitable"
        if "min_profit_margin" in q and below(margin, q["min_profit_margin"]):
            return "profit_margin"
        if q.get("require_positive_fcf") and below(f.get("fcf"), 0):
            return "fcf"
        dte = f.get("debt_to_equity")
        if "max_debt_to_equity" in q and dte is not None and not pd.isna(dte) and dte > q["max_debt_to_equity"]:
            return "debt"
        if "max_drawdown_52w" in q and p["drawdown_52w"] > q["max_drawdown_52w"]:
            return "drawdown"
    if p["price"] < q.get("min_price", 0):
        return "price"
    if q.get("require_above_sma200") and not p["above_sma200"]:
        return "sma200"
    return None
