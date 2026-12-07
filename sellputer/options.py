"""Put option chain scan: Black-Scholes IV/delta from the mid price, then the sell-put filters."""

import logging
import math
import random
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

NY = ZoneInfo("America/New_York")

log = logging.getLogger(__name__)


def _num(x) -> float:
    return 0.0 if x is None or math.isnan(x) else float(x)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_put(S: float, K: float, T: float, r: float, sigma: float) -> tuple[float, float]:
    """Black-Scholes European put (price, delta); dividends ignored."""
    d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    price = K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)
    return price, _norm_cdf(d1) - 1


def implied_vol(price: float, S: float, K: float, T: float, r: float) -> float | None:
    lo, hi = 0.01, 5.0
    if not bs_put(S, K, T, r, lo)[0] < price < bs_put(S, K, T, r, hi)[0]:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_put(S, K, T, r, mid)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def risk_free_rate() -> float:
    try:
        irx = yf.Ticker("^IRX").history(period="5d")["Close"].dropna()
        return float(irx.iloc[-1]) / 100
    except Exception as e:
        log.warning("^IRX fetch failed (%s); using 4%%", e)
        return 0.04


def market_open_now() -> bool:
    now = datetime.now(NY)
    return now.weekday() < 5 and (9, 30) <= (now.hour, now.minute) < (16, 0)


def quotes_ready(tickers: list[str], min_dte: int, min_quoted: float = 0.75) -> bool:
    """Whether Yahoo's put quotes are usable. They run ~15 minutes late, so after the 9:30 open Yahoo
    serves a snapshot where most contracts have no bid. Measured 2026-11-19: across a spread of
    candidates ~5% of near-the-money puts had a bid until 9:43, 82% at 9:48, 98% at 9:52, while
    mega-caps looked ~80% quoted from 9:37 on. So probe a spread of the tickers about to be scanned."""
    sample = tickers[:: max(1, len(tickers) // 20)][:20]
    total = quoted = 0
    for t in sample:
        for attempt in range(2):
            try:
                tk = yf.Ticker(t)
                s = float(tk.fast_info["last_price"])
                exps = [e for e in tk.options if (date.fromisoformat(e) - datetime.now(NY).date()).days >= min_dte]
                puts = tk.option_chain(exps[0]).puts
                break
            except Exception as e:
                log.debug("quote probe %s attempt %d failed: %s", t, attempt, e)
                if attempt == 0:
                    time.sleep(1.5 + random.uniform(0, 1.0))
        else:
            continue
        near = puts[(puts.strike > s * 0.95) & (puts.strike < s)]
        total += len(near)
        quoted += int((near.bid > 0).sum())
        time.sleep(random.uniform(0.05, 0.15))
    log.info("quote probe: %d/%d near-the-money puts across %d tickers have a bid", quoted, total, len(sample))
    return total > 0 and quoted / total >= min_quoted


def _pick_expiries(expiries: list[str], today: date, o: dict) -> list[tuple[str, int]]:
    inside = [(e, (date.fromisoformat(e) - today).days) for e in expiries]
    inside = [(e, d) for e, d in inside if o["min_dte"] <= d <= o["max_dte"]]
    n = o["max_expiries_per_ticker"]
    if len(inside) <= n:
        return inside
    if n == 1:
        return inside[:1]
    # spread the picks evenly across the DTE window
    step = (len(inside) - 1) / (n - 1)
    return [inside[round(i * step)] for i in range(n)]


def scan_ticker(
    ticker: str, s_ref: float, ref_date: date, s_now: float, r: float, today: date, next_earnings: str | None, o: dict
) -> list[dict] | None:
    """Matching contracts, or None if Yahoo kept failing (usually rate limiting).

    Before the open, option quotes are stale: they were struck against s_ref (the close on
    ref_date). IV is solved there, then delta and premium are re-estimated at s_now (the latest
    pre-market trade) so a gap shows up before the open. Once the market is open, quotes are live
    and both prices are the live one.
    """
    for attempt in range(3):
        try:
            return _scan(ticker, s_ref, ref_date, s_now, r, today, next_earnings, o)
        except Exception as e:
            log.debug("chain %s attempt %d failed: %s", ticker, attempt, e)
            if attempt < 2:
                time.sleep(5 * 2**attempt + random.uniform(0, 2.0))
    log.warning("chain %s failed after retries", ticker)
    return None


def _scan(
    ticker: str, s_ref: float, ref_date: date, s_now: float, r: float, today: date, next_earnings: str | None, o: dict
) -> list[dict]:
    tk = yf.Ticker(ticker)
    expiries = list(tk.options)
    if not expiries:
        raise RuntimeError("no expiries (rate limited?)")
    if market_open_now():  # the job can start late; decide per ticker, at fetch time
        s_ref = s_now = float(tk.fast_info["last_price"])
        ref_date = today
    found = []
    for expiry, dte in _pick_expiries(expiries, today, o):
        T = dte / 365
        # stale quotes carry the time value as of their own close, not as of today
        T_ref = max((date.fromisoformat(expiry) - ref_date).days, 1) / 365
        puts = tk.option_chain(expiry).puts
        puts = puts[(puts.strike < s_now) & (puts.strike * 100 <= o["max_collateral"])]
        for row in puts.itertuples():
            bid, ask = _num(row.bid), _num(row.ask)
            if bid <= 0 or ask <= 0:
                continue
            mid = (bid + ask) / 2
            oi = int(_num(row.openInterest))
            spread = (ask - bid) / mid
            if mid < o["min_premium"] or oi < o["min_open_interest"] or spread > o["max_spread_pct"]:
                continue
            last_trade = pd.Timestamp(row.lastTradeDate).date() if not pd.isna(row.lastTradeDate) else None
            if last_trade is None or (ref_date - last_trade).days > o["max_quote_age_days"]:
                continue
            K = float(row.strike)
            iv = implied_vol(mid, s_ref, K, T_ref, r)
            if iv is None or iv < o["min_iv"]:
                continue
            est, delta = bs_put(s_now, K, T, r, iv)
            repriced = s_now != s_ref
            # a realistic fill for a seller is below the mid; take a quarter of the spread off
            premium = (est if repriced else mid) - 0.25 * (ask - bid)
            annualized = premium / K * 365 / dte
            if not (o["delta_min"] <= -delta <= o["delta_max"]) or annualized < o["min_annualized"]:
                continue
            found.append({
                "contract": row.contractSymbol,
                "expiry": expiry,
                "dte": dte,
                "strike": K,
                "collateral": round(K * 100),
                "bid": bid,
                "ask": ask,
                "mid": round(mid, 3),
                "premium": round(premium, 3),
                "repriced": repriced,
                "spread_pct": round(spread, 4),
                "open_interest": oi,
                "volume": int(_num(row.volume)),
                "last_trade": last_trade.isoformat(),
                "iv": round(iv, 4),
                "delta": round(delta, 4),
                "otm_pct": round(1 - K / s_now, 4),
                # strike distance in 1-sd moves to expiry: more = more cushion
                "buffer_sd": round((s_now - K) / (s_now * iv * math.sqrt(T)), 2),
                "breakeven": round(K - premium, 2),
                "annualized": round(annualized, 4),
                "crosses_earnings": bool(next_earnings and next_earnings <= expiry),
                "earnings_unknown": next_earnings is None,
            })
    # keep the best contract per (expiry, 0.05-wide delta band) so safer strikes survive the cut
    best: dict[tuple, dict] = {}
    for c in found:
        key = (c["expiry"], int(-c["delta"] / 0.05))
        if key not in best or c["annualized"] > best[key]["annualized"]:
            best[key] = c
    picked = sorted(best.values(), key=lambda c: c["annualized"], reverse=True)
    return picked[: o["contracts_per_ticker"]]


def lower_alt(contracts: list[dict], k: dict) -> dict | None:
    """The next lower strike kept for the same expiry: the safer contract to weigh the pick against."""
    lower = [o for o in contracts if o["expiry"] == k["expiry"] and o["strike"] < k["strike"]]
    return max(lower, key=lambda o: o["strike"], default=None)


def is_thin(k: dict, risk: str | None, pg: dict) -> bool:
    """Flag from the nightly review: rated high risk and the strike is under ~0.6 sd away."""
    return risk == "高" and k.get("buffer_sd") is not None and k["buffer_sd"] < pg.get("thin_buffer_sd", 0.6)


def page_for(cand: dict, pg: dict) -> dict:
    """Watchlist tickers are always shown: only the IV and yield floors are dropped for them."""
    return {**pg, "min_iv": 0, "min_annualized": 0} if cand.get("watch") else pg


def is_low_pe(cand: dict, pg: dict) -> bool:
    """Cheap on forward earnings yet with rich premiums within a month, earnings not in between."""
    lp, pe = pg["low_pe"], cand.get("forward_pe")
    return bool(pe and 0 < pe <= lp["max_forward_pe"]) and any(
        k["iv"] >= lp["min_iv"] and k["dte"] <= lp["max_dte"] and not k["crosses_earnings"] for k in cand["contracts"])


def matches_page(k: dict, pg: dict) -> bool:
    return (
        k["iv"] >= pg["min_iv"]
        and k["annualized"] >= pg["min_annualized"]
        and pg["delta_min"] <= -k["delta"] <= pg["delta_max"]
        and k["dte"] <= pg["max_dte"]
        and k["collateral"] <= pg["max_collateral"]
        and not (pg["hide_earnings"] and k["crosses_earnings"])
    )


def compute_safety_flags(cand: dict, contract: dict) -> list[str]:
    """Mechanical put-selling risk flags derived directly from stock + contract numbers."""
    flags: list[str] = []
    buf_iv = contract.get("buffer_sd")
    buf_hv = contract.get("buffer_hv_sd")
    if (buf_hv is not None and buf_hv < 0.5) or (buf_iv is not None and buf_iv < 0.6):
        flags.append("缓冲薄")
    hv20 = cand.get("hv20")
    iv = contract.get("iv")
    if hv20 and iv and hv20 > iv * 1.15:
        flags.append("HV>IV")
    ret_3d = cand.get("ret_3d")
    vs_sma50 = cand.get("vs_sma50")
    if (ret_3d is not None and ret_3d >= 0.08) or (vs_sma50 is not None and vs_sma50 >= 0.30):
        flags.append("急涨")
    fpe = cand.get("forward_pe")
    if not cand.get("not_equity") and fpe is not None and fpe > 80:
        flags.append("高PE")
    if not cand.get("not_equity") and (cand.get("earnings_conflict") or contract.get("earnings_unknown")):
        flags.append("财报存疑")
    return flags


def compute_safety_score(cand: dict, contract: dict, flags: list[str], ai_risk: str | None = None) -> int:
    """Deterministic 0-100 put-selling safety score (higher = safer) for sorting."""
    bufs = [b for b in (contract.get("buffer_sd"), contract.get("buffer_hv_sd")) if b is not None]
    eff_buf = min(bufs) if bufs else 0.5
    score = 50.0 + (eff_buf - 0.6) * 35.0
    hv20, iv = cand.get("hv20"), contract.get("iv")
    if hv20 and iv and hv20 > 0:
        ratio = iv / hv20
        score += max(-15.0, min(12.0, (ratio - 1.0) * 20.0))
    tail = contract.get("tail_loss_ratio")
    if tail is not None:
        score -= max(0.0, (tail - 1.5) * 4.0)
    penalties = {"缓冲薄": 12, "HV>IV": 10, "急涨": 10, "高PE": 8, "财报存疑": 8}
    score -= sum(penalties.get(f, 5) for f in flags)
    if contract.get("crosses_earnings"):
        score -= 12
    if ai_risk == "低":
        score += 8
    elif ai_risk == "高":
        score -= 10
    return int(round(max(0.0, min(100.0, score))))


def enrich_contract_safety(cand: dict, contract: dict, ai_risk: str | None = None) -> dict:
    """Attach HV-based buffer, -1sd HV tail-loss multiple, mechanical flags, and safety score."""
    s_now = cand.get("price_now") or cand.get("price")
    hv20 = cand.get("hv20")
    strike = contract.get("strike")
    dte = contract.get("dte") or 0
    premium = contract.get("premium") or 0
    if s_now and hv20 and hv20 > 0 and strike is not None and dte > 0:
        sqrt_t = math.sqrt(dte / 365)
        denom = s_now * hv20 * sqrt_t
        contract["buffer_hv_sd"] = round((s_now - strike) / denom, 2) if denom > 0 else None
        if premium > 0:
            price_minus_1sd = s_now * math.exp(-hv20 * sqrt_t)
            loss_per_share = max(0.0, strike - price_minus_1sd)
            contract["tail_loss_ratio"] = round(loss_per_share / premium, 1)
        else:
            contract["tail_loss_ratio"] = None
    else:
        contract["buffer_hv_sd"] = None
        contract["tail_loss_ratio"] = None
    flags = compute_safety_flags(cand, contract)
    contract["safety_flags"] = flags
    contract["safety_score"] = compute_safety_score(cand, contract, flags, ai_risk=ai_risk)
    return contract
