"""Whole US market, not just our lists: cheap on forward earnings, yet options about a month out price in
big moves. Yahoo's public screener gives forward PE for ~2,000 stocks in a few seconds; the implied
volatility comes from each cheap stock's own option chain.

    uv run python -m sellputer.market      # a few minutes; prints the matches, saves cache/market.json
"""

import json
import logging
import math
import random
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import yfinance as yf

from . import options, quality

OUT = Path("cache/market.json")
EXCHANGES = ["NMS", "NYQ", "NGM", "NCM", "ASE"]
log = logging.getLogger(__name__)


def cheap_stocks(lp: dict) -> dict[str, dict]:
    """Every US common stock over the size and volume floors with a positive forward PE under the limit."""
    Q = yf.EquityQuery
    q = Q("and", [Q("eq", ["region", "us"]), Q("is-in", ["exchange", *EXCHANGES]),
                  Q("gte", ["intradaymarketcap", lp["min_market_cap"]]), Q("gte", ["intradayprice", lp["min_price"]]),
                  Q("gte", ["avgdailyvol3m", lp["min_volume"]])])
    quotes, total = [], 1
    while len(quotes) < total:
        page = yf.screen(q, offset=len(quotes), size=250, sortField="intradaymarketcap", sortAsc=False)
        total = page.get("total", 0)
        if not page.get("quotes"):
            break
        quotes += page["quotes"]
    log.info("market: %d US stocks listed by Yahoo", len(quotes))
    return {x["symbol"]: x for x in quotes if 0 < (x.get("forwardPE") or 0) <= lp["max_forward_pe"]}


def month_iv(t: str, today: date, r: float) -> dict | None:
    """At-the-money put IV of the listed expiry closest to a month out (7-35 days)."""
    for attempt in range(2):
        try:
            tk = yf.Ticker(t)
            exps = [(e, (date.fromisoformat(e) - today).days) for e in tk.options]
            exps = [x for x in exps if 7 <= x[1] <= 35]
            if not exps:
                return None
            expiry, dte = min(exps, key=lambda x: abs(x[1] - 30))
            chain = tk.option_chain(expiry)
            s = float(chain.underlying["regularMarketPrice"])
            puts = chain.puts[(chain.puts.bid > 0) & (chain.puts.ask > 0)]
            near = puts.iloc[(puts.strike - s).abs().argsort()[:2]]
            near = near[(near.strike / s - 1).abs() < 0.08]
            ivs = [options.implied_vol((k.bid + k.ask) / 2, s, float(k.strike), dte / 365, r) for k in near.itertuples()]
            ivs = [v for v in ivs if v]
            if not ivs:
                return None
            spread = float(((near.ask - near.bid) / ((near.ask + near.bid) / 2)).mean())
            return {"iv": float(np.mean(ivs)), "expiry": expiry, "dte": dte, "price": s, "atm_spread": spread,
                    "put_oi": int(puts.openInterest.fillna(0).sum())}
        except Exception as e:
            log.debug("month iv %s failed: %s", t, e)
            time.sleep(3 + random.uniform(0, 1.5))
    return {"failed": True}


def low_pe_high_iv(lp: dict, workers: int) -> dict[str, dict]:
    """{ticker: {forward_pe, iv, expiry, ...}} for stocks meeting both limits."""
    cheap = cheap_stocks(lp)
    closes = quality.download_closes(sorted(cheap), period="3mo", auto_adjust=True)
    hv = np.log(closes).diff().tail(20).std() * math.sqrt(252) if not closes.empty else {}
    # an option chain per stock is the slow part; a stock this calm does not carry an 80% IV
    moving = [t for t in cheap if hv.get(t, 0) >= lp["min_hv20"]]
    log.info("market: %d with forward PE under %s, %d of them moving enough to check", len(cheap), lp["max_forward_pe"], len(moving))
    r, today = options.risk_free_rate(), datetime.now(options.NY).date()
    with ThreadPoolExecutor(workers) as pool:
        got = dict(zip(moving, pool.map(lambda t: month_iv(t, today, r), moving)))
    if failed := [t for t, v in got.items() if v and v.get("failed")]:
        # usually Yahoo's rate limit, which hits a run of names at once; left alone, they vanish from the list
        log.warning("market: %d of %d chains failed, trying them again", len(failed), len(moving))
        time.sleep(30)
        with ThreadPoolExecutor(2) as pool:
            got |= zip(failed, pool.map(lambda t: month_iv(t, today, r), failed))
        failed = [t for t in failed if got[t] and got[t].get("failed")]
        log.warning("market: %d still missing: %s", len(failed), " ".join(failed))
    out = {}
    for t, v in got.items():
        # with a wide market the mid, and so the IV, is a guess
        if not v or v.get("failed") or v["iv"] < lp["min_iv"] or v["put_oi"] < lp["min_put_oi"] or v["atm_spread"] > lp["max_atm_spread"]:
            continue
        x = cheap[t]
        ts = x.get("earningsTimestampStart")
        nxt = datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts and ts > time.time() else None
        out[t] = {"name": x.get("shortName"), "market_cap": x.get("marketCap"), "forward_pe": x["forwardPE"],
                  "trailing_pe": x.get("trailingPE"), "hv20": float(hv[t]), "from_high": x.get("fiftyTwoWeekHighChangePercent"),
                  "next_earnings": nxt, **v}
    log.info("market: %d match, %d chains failed", len(out), len(failed))
    return out


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    cfg = tomllib.loads(Path("config.toml").read_text())
    found = low_pe_high_iv(cfg["page"]["low_pe"], cfg["run"]["workers"])
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(found, ensure_ascii=False, indent=1))
    for t, v in sorted(found.items(), key=lambda x: -x[1]["iv"]):
        print(f"{t:<6}{(v['name'] or '')[:30]:<31} PE {v['forward_pe']:5.1f} IV {v['iv']:4.0%} ({v['dte']}d) hv20 {v['hv20']:4.0%} ${v['price']:<8.2f}"
              f"cap {v['market_cap'] / 1e9:6.1f}B from high {v['from_high']:+.0%} spread {v['atm_spread']:.0%} putOI {v['put_oi']} earnings {v['next_earnings']}")


if __name__ == "__main__":
    main()
