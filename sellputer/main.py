"""Daily pipeline: universe -> quality gate -> put chain scan -> AI risk notes -> site/data/*.json"""

import json
import logging
import os
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import ai, due, market, options, quality, universe

DATA = Path("site/data")
log = logging.getLogger("sellputer")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    cfg = tomllib.loads(Path("config.toml").read_text())
    q, o, pg, a, workers = cfg["quality"], cfg["options"], cfg["page"], cfg["ai"], cfg["run"]["workers"]
    now = datetime.now(ZoneInfo("America/New_York"))
    # automatic triggers (GitHub cron, external cron) can land any time and several times a day
    if os.environ.get("SELLPUTER_AUTO") == "true" and (reason := due.scan_skip_reason(now)):
        log.info("%s; skipping", reason)
        return

    u = cfg["universe"]
    trending = universe.reddit_trending(u["reddit_top_n"], u["reddit_ignore"]) if u["reddit_top_n"] else []
    reddit = {r["ticker"]: r for r in trending}
    screens = universe.yahoo_screens(u["yahoo_screens"], u["yahoo_count"])
    try:  # whole-market names that are cheap on forward earnings with rich premiums; the scan goes on without them
        low_pe = market.low_pe_high_iv(pg["low_pe"], workers)
    except Exception:
        log.exception("whole-market low PE screen failed")
        low_pe = {}
    for t in low_pe:
        screens.setdefault(t, []).append("low_pe")
    core = universe.load_universe(u["extra_tickers"], u["exclude_tickers"])  # S&P 500 + the user's list
    watch = [t.upper() for t in u.get("watchlist", [])]  # always scanned and noted, ETFs allowed
    risk_dates = u.get("risk_dates", {})
    tickers = sorted((set(core) | set(reddit) | set(screens) | set(watch)) - set(u["exclude_tickers"]))
    core = set(core)
    if limit := os.environ.get("SELLPUTER_LIMIT"):  # quick local test runs
        tickers = tickers[: int(limit)]
    log.info("universe: %d tickers", len(tickers))

    prices = quality.price_stats(tickers, frozenset(watch))
    if len(prices) < 0.7 * len(tickers):
        raise SystemExit(f"only {len(prices)}/{len(tickers)} price histories came back; not writing a report")
    fundamentals = quality.fetch_fundamentals(list(prices), q["fundamentals_cache_days"], workers)
    if len(fundamentals) < 0.7 * len(prices):
        raise SystemExit(f"only {len(fundamentals)}/{len(prices)} fundamentals came back; not writing a report")
    # Reuse fresh forward_pe / market_cap from the whole-market screener when cached fundamentals lack it
    for t, lp_row in low_pe.items():
        if t in fundamentals:
            if fundamentals[t].get("forward_pe") is None and lp_row.get("forward_pe") is not None:
                fundamentals[t]["forward_pe"] = lp_row["forward_pe"]
            if fundamentals[t].get("market_cap") is None and lp_row.get("market_cap") is not None:
                fundamentals[t]["market_cap"] = lp_row["market_cap"]
    rejected = Counter()
    passed = []
    status = {}  # per-ticker outcome, reported for the Reddit list
    for t, f in fundamentals.items():
        q_t = {**q, "min_market_cap": pg["low_pe"]["min_market_cap"]} if t in low_pe else q  # still has to be profitable
        reason = None if t in watch else quality.quality_check(f, prices[t], q_t, core=t in core)
        status[t] = reason or "passed"
        if reason:
            rejected[reason] += 1
        else:
            passed.append(t)
    log.info("quality: %d passed, rejected %s", len(passed), dict(rejected))

    # Yahoo's option quotes run ~15 minutes late: just after the open it still serves the pre-open
    # snapshot, with no bids on most contracts (until ~9:50). Wait for live quotes rather than publish a bare page.
    for _ in range(60):
        if options.quotes_ready(passed, o["min_dte"]):
            break
        log.info("option quotes not usable yet; waiting a minute")
        time.sleep(60)
    else:
        msg = "option quotes never became usable; keeping the previous page"
        if os.environ.get("SELLPUTER_AUTO") == "true":
            print(f"::warning::{msg}")
            log.warning("%s (scheduled run; will retry on next trigger)", msg)
            return
        raise SystemExit(msg)

    # Options only trade 9:30-16:00 ET. Outside that, chain quotes are from the last close while
    # the stock may already be moving pre-market, so reprice off the latest pre/post-market trade.
    market_open = options.market_open_now()
    latest = {} if market_open else quality.latest_prices(passed, now.date())
    for t in passed:
        p = prices[t]
        p["price_now"] = latest.get(t, p["price"])
        p["gap"] = p["price_now"] / p["price"] - 1
    gaps = sorted(((prices[t]["gap"], t) for t in passed if abs(prices[t]["gap"]) >= o["gap_warn"]))
    log.info("market open: %s; big pre/post-market moves: %s", market_open, [(t, f"{g:+.1%}") for g, t in gaps])

    r = options.risk_free_rate()
    o_watch = {**o, "min_iv": 0, "min_annualized": 0}  # show the watchlist whatever its IV
    scan = lambda t: options.scan_ticker(
        t, prices[t]["price"], date.fromisoformat(prices[t]["price_date"]), prices[t]["price_now"],
        r, now.date(), quality.next_event(fundamentals[t].get("next_earnings"), risk_dates.get(t), now.date()), o_watch if t in watch else o,
    )
    usual = _usual_count(now.date())
    while True:
        with ThreadPoolExecutor(workers) as pool:
            chains = dict(zip(passed, pool.map(scan, passed)))
        failed = [t for t, c in chains.items() if c is None]
        if failed and len(failed) <= 0.3 * len(passed):
            # a capped slow pass; each retry can take ~20s and the job has a time limit
            log.info("retrying %d failed chains one at a time", min(len(failed), 40))
            time.sleep(30)
            for t in failed[:40]:
                chains[t] = scan(t)
        failed = [t for t, c in chains.items() if c is None]
        if len(failed) > 0.3 * len(passed):
            # Yahoo is throttling us; keep yesterday's page rather than publish a gutted list
            raise SystemExit(f"{len(failed)}/{len(passed)} option chains failed; not writing a report")
        found = sum(1 for c in chains.values() if c)
        log.info("candidates with matching puts: %d (recent reports: ~%s)", found, usual)
        # Mega-caps get live quotes minutes before the rest after the open, so the probe can pass while
        # most chains still have no bids. A count far below recent days means exactly that: wait, rescan.
        t_now = datetime.now(ZoneInfo("America/New_York"))
        if not (market_open and usual and found < 0.4 * usual and (t_now.hour, t_now.minute) < (10, 45)):
            break
        log.warning("far fewer candidates than usual; quotes look stale, rescanning in 5 minutes")
        time.sleep(300)
    candidates = [
        {
            "ticker": t, **fundamentals[t], **prices[t],
            "core": t in core, "watch": t in watch, "reddit": reddit.get(t), "screens": screens.get(t, []), "contracts": c,
        }
        for t, c in chains.items()
        if c
    ]
    for c in candidates:
        if c.get("not_equity"):  # funds have no earnings, so "unknown" would be misleading
            for k in c["contracts"]:
                k["earnings_unknown"] = False
        for k in c["contracts"]:
            options.enrich_contract_safety(c, k)
    for t, c in chains.items():
        status[t] = "candidate" if c else "no_contract" if c is not None else "chain_failed"
    candidates.sort(key=lambda c: c["contracts"][0]["annualized"], reverse=True)

    ai_status = {"enabled": False, "model": a["model"], "top_n": a["top_n"], "error": None, "spend": None}
    if a["enabled"] and os.environ.get("ANTHROPIC_API_KEY") and candidates:
        ai_status["enabled"] = True
        try:
            # page defaults first, so what the user sees on open has notes
            ranked = sorted(candidates, key=lambda c: (
                not c["watch"], not options.is_low_pe(c, pg), not any(options.matches_page(k, options.page_for(c, pg)) for k in c["contracts"])))
            notes, ai_status["spend"] = ai.notes(ranked[: a["top_n"]], a, pg)
            for c in candidates:
                c["ai"] = notes.get(c["ticker"])
                ai_risk = c["ai"].get("risk_level") if c.get("ai") else None
                for k in c["contracts"]:
                    options.enrich_contract_safety(c, k, ai_risk=ai_risk)
        except Exception as e:
            log.exception("AI step failed")
            ai_status["error"] = str(e)

    for c in candidates:
        c.pop("fetched", None)
    report = {
        "generated_at": datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="minutes"),  # after any waiting
        "date": now.date().isoformat(),
        "risk_free_rate": round(r, 4),
        "market_open": market_open,
        "stats": {
            "universe": len(tickers),
            "quality_passed": len(passed),
            "candidates": len(candidates),
            "rejected": dict(rejected),
            "chain_failed": failed,
            "reddit_trending": len(trending),
            "yahoo_screened": len(screens),
            "added_outside_core": len(set(tickers) - core),
        },
        "reddit": [{**r, "status": status.get(r["ticker"], "data_failed")} for r in trending],
        "params": {"quality": q, "options": o, "page": pg, "watchlist": watch},
        "ai": ai_status,
        "candidates": candidates,
    }
    write_report(report)


def _usual_count(today: date) -> int | None:
    """Median candidate count of the last five reports before today."""
    counts = [
        json.loads(f.read_text())["stats"]["candidates"]
        for f in sorted((DATA / "history").glob("????-??-??.json"))
        if f.stem < today.isoformat()
    ][-5:]
    return sorted(counts)[len(counts) // 2] if len(counts) >= 2 else None


def write_report(report: dict) -> None:
    hist = DATA / "history"
    hist.mkdir(parents=True, exist_ok=True)
    body = json.dumps(report, ensure_ascii=False, indent=1, default=str)
    (DATA / "latest.json").write_text(body)
    (hist / f"{report['date']}.json").write_text(body)
    dates = sorted((p.stem for p in hist.glob("????-??-??.json")), reverse=True)
    (hist / "index.json").write_text(json.dumps(dates))
    due.write_calendar(date.fromisoformat(report["date"]))
    log.info("wrote %s (%d candidates)", DATA / "latest.json", len(report["candidates"]))


if __name__ == "__main__":
    main()
