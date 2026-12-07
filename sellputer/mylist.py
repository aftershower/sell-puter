"""Analyze just the user's own list in about a minute, with no AI spend. Runs on the user's machine, or on
GitHub (quick.yml) with --publish, which writes the data behind site/quick.html.

    uv run python -m sellputer.mylist                 # the watchlist in config.toml
    uv run python -m sellputer.mylist TQQQ NBIS       # or any tickers
    uv run python -m sellputer.mylist --low-pe        # whole US market: low forward PE, high one-month IV
    uv run python -m sellputer.mylist --publish       # both, to site/data/quick.json

For each ticker it compares two strikes per expiry (the page's usual 0.20-0.30 delta, and a further
0.10-0.20 one) and checks each against the stock's own last two years: how often a drop that size
happened over the same number of sessions, and what selling that contract every day would have made.
Today's premium is rich because the stock is moving a lot now, so the second figure ("now") removes the
average gain and scales past moves to current volatility; trust that one over the raw history.
Then it stresses the whole list at once, because these names fall together.
"""

import json
import logging
import os
import sys
import tomllib
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from . import market, options, quality, tradingdays

OUT = Path("cache/mylist.json")
SITE = Path("site/data/quick.json")
BANDS = {"标准": (0.20, 0.30), "稳": (0.10, 0.20)}
MIN_HISTORY = 120  # sessions; below this the historical check says nothing
log = logging.getLogger("sellputer.mylist")


def history_check(closes: pd.Series, sessions: int, strike_ratio: float, premium_ratio: float, vol_now: float) -> dict | None:
    """Sell this contract (strike and premium as fractions of spot) on every past day and hold to expiry."""
    if len(closes) < MIN_HISTORY or sessions < 1:
        return None
    logs = np.log(closes.to_numpy())
    ends = logs[sessions:] - logs[:-sessions]
    steps = np.diff(logs)
    scale = max(vol_now / (steps.std() * 252**0.5), 1.0)  # never assume it gets calmer than its own average
    now = (ends - steps.mean() * sessions) * scale

    def pnl(moves):  # as a fraction of the cash set aside
        return (premium_ratio - np.maximum(strike_ratio - np.exp(moves), 0)) / strike_ratio

    raw, adj = pnl(ends), pnl(now)
    worst = np.sort(adj)[: max(1, len(adj) // 20)]
    return {
        "assigned": float((np.exp(ends) < strike_ratio).mean()),
        "assigned_now": float((np.exp(now) < strike_ratio).mean()),
        "avg": float(raw.mean()),
        "avg_now": float(adj.mean()),
        "worst_5pct": float(worst.mean()),
        "independent_windows": len(ends) // sessions,
    }


def analyze(
    t: str,
    closes: pd.Series,
    qqq: pd.Series,
    r: float,
    today: date,
    o: dict,
    risk_date: str | None,
    fundamental: dict | None = None,
) -> dict:
    tk = yf.Ticker(t)
    f = fundamental if fundamental is not None else (quality._fetch_one(t) or {})
    event = quality.next_event(f.get("next_earnings"), risk_date, today)
    spot = float(tk.fast_info["last_price"])
    prev = float(closes.iloc[-1])  # official close; fast_info's previous_close includes after-hours trades
    rets = np.log(closes).diff().dropna()
    both = pd.concat([rets, np.log(qqq).diff()], axis=1, join="inner").dropna().tail(250)
    res = {
        "ticker": t, "name": f.get("name"), "price": round(spot, 2), "day": spot / prev - 1, "history_days": len(closes),
        "next_earnings": f.get("next_earnings"), "earnings_estimated": bool(f.get("earnings_estimated")), "event": event,
        "is_fund": f.get("not_equity", False), "forward_pe": f.get("forward_pe"),
        "industry": f.get("industry"), "profit_margin": f.get("profit_margin"), "fcf": f.get("fcf"), "market_cap": f.get("market_cap"),
        "hv20": float(rets.tail(20).std() * 252**0.5), "hv1y": float(rets.tail(250).std() * 252**0.5),
        "from_high": spot / float(closes.tail(252).max()) - 1,
        "vs_sma50": spot / float(closes.tail(50).mean()) - 1 if len(closes) >= 50 else None,
        "vs_sma200": spot / float(closes.tail(200).mean()) - 1 if len(closes) >= 200 else None,
        "ret_5d": spot / float(closes.iloc[-5]) - 1 if len(closes) >= 5 else None,
        # forecast for the next weeks: halfway (in variance) between the last month and the last year
        "vol_now": float(((rets.tail(20).var() + rets.tail(250).var()) / 2 * 252) ** 0.5),
        "beta_qqq": float(both.iloc[:, 0].cov(both.iloc[:, 1]) / both.iloc[:, 1].var()) if len(both) >= 60 else None,
        "contracts": [],
    }
    # everything in the DTE window with loose floors; the bands below pick from it
    wide = {**o, "delta_min": 0.08, "delta_max": 0.32, "min_iv": 0, "min_annualized": 0, "min_premium": 0.10,
            "max_spread_pct": 0.35, "min_open_interest": 20, "contracts_per_ticker": 99, "max_expiries_per_ticker": 8}
    found = options.scan_ticker(t, spot, today, spot, r, today, event, wide) or []
    for expiry in sorted({k["expiry"] for k in found}):
        n = sum(1 for d in tradingdays.sessions_from(today) if d.isoformat() <= expiry) - 1
        for band, (lo, hi) in BANDS.items():
            ks = [k for k in found if k["expiry"] == expiry and lo <= -k["delta"] < hi]
            if not ks:
                continue
            k = max(ks, key=lambda k: (k["spread_pct"] <= 0.12 and k["open_interest"] >= 100, k["annualized"]))
            k = {**k, "band": band, "sessions": n, "return": k["premium"] / k["strike"],
                 "history": history_check(closes, n, k["strike"] / spot, k["premium"] / spot, res["vol_now"])}
            k["flags"] = flags(k, res)
            res["contracts"].append(k)
    return res


def flags(k: dict, s: dict) -> list[str]:
    """Mechanical reasons for caution, each checkable from the numbers shown."""
    out = []
    if k["crosses_earnings"]:
        out.append(f"跨财报/事件({s['event'][5:]})")
    if k["earnings_unknown"] and not s["is_fund"]:
        out.append("财报日未知")
    if k["iv"] < s["vol_now"]:
        out.append("IV低于实际波动")
    h = k["history"]
    if h is None:
        out.append("历史太短")
    elif h["avg_now"] <= 0:
        out.append("按当前波动算不赚")
    if k["spread_pct"] > 0.12:
        out.append(f"价差{k['spread_pct']:.0%}")
    if k["open_interest"] < 100:
        out.append(f"OI仅{k['open_interest']}")
    return out


def stress(stocks: list[dict], band: str, closes: pd.DataFrame) -> dict:
    """One contract per ticker, all held when QQQ falls: each stock drops beta times as much, at expiry.
    Also replays the worst 10 sessions the whole basket went through in the last year."""
    picks = []
    for s in stocks:
        ks = [k for k in s["contracts"] if k["band"] == band and not k["crosses_earnings"]]
        if ks and s["beta_qqq"] is not None:
            picks.append((s, min(ks, key=lambda k: abs(k["dte"] - 15))))
    out = {"band": band, "contracts": {s["ticker"]: f"{k['expiry']} ${k['strike']:g}P" for s, k in picks},
           "cash": sum(k["collateral"] for _, k in picks), "premium": round(sum(k["premium"] for _, k in picks) * 100)}
    for drop in (0.0, -0.05, -0.10):
        rows = {s["ticker"]: round(100 * (k["premium"] - max(k["strike"] - s["price"] * max(1 + s["beta_qqq"] * drop, 0), 0)))
                for s, k in picks}
        out[f"QQQ {drop:+.0%}"] = {
            "total": sum(rows.values()), "by_ticker": rows,
            "assigned": sum(v < round(100 * k["premium"]) for v, (_, k) in zip(rows.values(), picks)),
        }
    if picks:
        moves = (closes[[s["ticker"] for s, _ in picks]] / closes[[s["ticker"] for s, _ in picks]].shift(10)).tail(250).dropna()
        total = sum(100 * (k["premium"] - (k["strike"] - s["price"] * moves[s["ticker"]]).clip(lower=0)) for s, k in picks)
        out["worst_10_sessions"] = {"ended": total.idxmin().date().isoformat(), "total": round(float(total.min())),
                                    "windows_losing": float((total < 0).mean())}
    return out


def build(tickers: list[str], cfg: dict) -> dict:
    u, o = cfg["universe"], cfg["options"]
    now = datetime.now(options.NY)
    closes = quality.download_closes(sorted({*tickers, "QQQ"}), period="2y", auto_adjust=True)
    closes = closes[[d.date() < now.date() for d in closes.index]]  # finished sessions only
    # a day at most, so a newly announced earnings date reaches the page; the scan keeps a week
    fundamentals = quality.fetch_fundamentals(
        tickers,
        min(1, cfg["quality"]["fundamentals_cache_days"]),
        cfg["run"]["workers"],
    )
    r = options.risk_free_rate()
    stocks, failed = [], {}
    for t in tickers:  # one bad ticker must not lose the rest
        try:
            stocks.append(
                analyze(
                    t,
                    closes[t].dropna(),
                    closes["QQQ"].dropna(),
                    r,
                    now.date(),
                    o,
                    u.get("risk_dates", {}).get(t),
                    fundamentals.get(t),
                )
            )
        except Exception as e:
            failed[t] = f"{type(e).__name__}: {e}"
    rets = np.log(closes[[s["ticker"] for s in stocks if s["history_days"] >= MIN_HISTORY]]).diff().tail(250)
    return {
        "generated_at": now.isoformat(timespec="minutes"), "market_open": options.market_open_now(), "stocks": stocks, "failed": failed,
        "avg_correlation": float(rets.corr().where(~np.eye(rets.shape[1], dtype=bool)).stack().mean()) if rets.shape[1] > 1 else None,
        "stress": [stress(stocks, b, closes) for b in BANDS],
    }


def _finite(x):
    """NaN and infinity are not JSON; the browser would refuse the whole file."""
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_finite(v) for v in x]
    return None if isinstance(x, float) and not np.isfinite(x) else x


def publish(cfg: dict) -> None:
    """Both lists for site/quick.html. Keeps the previous file when Yahoo gave too little to be worth showing."""
    mine = build([t.upper() for t in cfg["universe"]["watchlist"]], cfg)
    usable = sum(1 for s in mine["stocks"] if s["contracts"])
    if usable < 0.5 * len(cfg["universe"]["watchlist"]):
        msg = f"only {usable} of the watchlist have quoted puts; keeping the previous page"
        if os.environ.get("SELLPUTER_AUTO") == "true":
            print(f"::warning::{msg}")
            log.warning("%s (scheduled run; exiting cleanly)", msg)
            return
        raise SystemExit(msg)
    lp = cfg["page"]["low_pe"]
    found = market.low_pe_high_iv(lp, cfg["run"]["workers"])
    low_pe = build(sorted(found, key=lambda t: -found[t]["iv"]), cfg) if found else None
    for s in low_pe["stocks"] if low_pe else []:
        s["month_iv"] = found[s["ticker"]]["iv"]
    SITE.write_text(json.dumps(_finite({"generated_at": mine["generated_at"], "mine": mine, "low_pe": low_pe, "low_pe_params": lp}),
                               ensure_ascii=False, separators=(",", ":"), default=str))
    log.warning("wrote %s: %d in the list, %d low PE high IV", SITE, len(mine["stocks"]), len(found))


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    cfg = tomllib.loads(Path("config.toml").read_text())
    if sys.argv[1:] == ["--publish"]:
        publish(cfg)
        return
    if sys.argv[1:] == ["--low-pe"]:
        found = market.low_pe_high_iv(cfg["page"]["low_pe"], cfg["run"]["workers"])
        tickers = sorted(found, key=lambda t: -found[t]["iv"])
        print(f"whole market, low forward PE and high IV: {' '.join(f'{t}({found[t]["iv"]:.0%})' for t in tickers) or 'none'}")
        if not tickers:
            return
    else:
        tickers = [t.upper() for t in sys.argv[1:]] or cfg["universe"]["watchlist"]
    report = build(tickers, cfg)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    show(report)


def show(rep: dict) -> None:
    p = lambda x, d=0: "–" if x is None else f"{x:+.{d}%}"
    print(f"{rep['generated_at']} market_open={rep['market_open']} avg correlation={rep['avg_correlation'] or 0:.2f}")
    for s in rep["stocks"]:
        print(f"\n== {s['ticker']} {s['name']} [{'ETF' if s['is_fund'] else s['industry']}] ${s['price']} day {p(s['day'], 1)} 5d {p(s['ret_5d'])} | from high {p(s['from_high'])} "
              f"sma50 {p(s['vs_sma50'])} sma200 {p(s['vs_sma200'])} | hv20 {s['hv20']:.0%} hv1y {s['hv1y']:.0%} "
              f"now {s['vol_now']:.0%} fwdPE {s['forward_pe'] or float('nan'):.1f} beta {s['beta_qqq'] or float('nan'):.1f} | earnings {s['next_earnings']}{'?' if s['earnings_estimated'] else ''} event {s['event']} | {s['history_days']}d")
        for k in s["contracts"]:
            h = k["history"]
            hist = (f"hist assigned {h['assigned']:.0%} now {h['assigned_now']:.0%} avg {h['avg']:+.2%} now {h['avg_now']:+.2%} "
                    f"worst5% {h['worst_5pct']:+.0%} n={h['independent_windows']}") if h else "hist –"
            print(f"  {k['band']:<2} {k['expiry'][5:]} {k['dte']:>2}d ${k['strike']:<6g} {k['bid']:.2f}/{k['ask']:.2f} est {k['premium']:.2f} "
                  f"ret {k['return']:.2%} ann {k['annualized']:.0%} d {k['delta']:.2f} iv {k['iv']:.0%} otm {k['otm_pct']:.1%} "
                  f"buf {k['buffer_sd']:.2f} be {k['breakeven']:.2f} OI {k['open_interest']} | {hist} | {' '.join(k['flags'])}")
    for x in rep["stress"]:
        print("\nstress", json.dumps(x, ensure_ascii=False))
    if rep["failed"]:
        print("\nFAILED", rep["failed"])


if __name__ == "__main__":
    main()
