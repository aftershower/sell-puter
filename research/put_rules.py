"""Which rules for selling TQQQ puts lose less without earning much less? Tested on 25 years of history.

    uv run --with numba --with scipy python -m research.put_rules            # rules, picks, holdout
    uv run --with numba --with scipy python -m research.put_rules --stress   # other assumptions, luck, years
    uv run --with numba --with scipy python -m research.put_rules --check    # checks of the simulator itself

How the test stays honest:
  - Rules are chosen on 2001-2013 and then judged once on 2014-2026, which the choice never saw.
  - A rule passes when its worst drop is at least a fifth shallower than the plain strategy's and its
    yearly return is at most one point lower. Same test in both periods, fixed before looking.
  - Every result is the average over ten different start days.
What is modelled, not observed: option prices (Black-Scholes at 3 x VXN with a skew fitted to the quotes
in site/data/history), and TQQQ before 2010-02 (3 x the daily move of QQQ, less financing and fees).
"""

import json
import sys
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from numba import njit
from math import erf, exp, log, sqrt
from scipy.stats import norm

import sellputer  # noqa: F401  certificates for the local proxy

CACHE = Path("cache/put_rules_prices.pkl")
PICKS = Path("cache/put_rules_picks.json")  # written before the holdout is looked at
DISCOVERY = ("2001-02-01", "2013-12-31")
HOLDOUT = ("2014-01-01", "2026-12-03")
BASE = dict(delta=0.25, hold=10, tp=0.0, sl=0.0, long_delta=0.0, wheel=0, tranches=1, lev=1.0, allow="always", size="full")


# ---- data ----------------------------------------------------------------------------------------

def load() -> pd.DataFrame:
    if not CACHE.exists():
        px = yf.download(["TQQQ", "QQQ", "^VXN", "^IRX", "^VIX", "^VIX9D"], start="1999-03-10", auto_adjust=True, progress=False)["Close"]
        CACHE.parent.mkdir(exist_ok=True)
        px.to_pickle(CACHE)
    px = pd.read_pickle(CACHE)
    px = px[px["QQQ"].notna()].loc[:HOLDOUT[1]]
    q = px["QQQ"].pct_change()
    rate = px["^IRX"].ffill().clip(lower=0) / 100
    synth = 3 * q - 2 * rate / 252 - 0.02 / 252
    real = px["TQQQ"].pct_change()
    ret = real.where(real.notna(), synth).fillna(0)
    vxn = px["^VXN"].ffill()
    term = (px["^VIX9D"] / px["^VIX"]).ffill(limit=3).fillna(1.0)  # 9-day against 30-day volatility; from 2011
    return pd.DataFrame({"q": px["QQQ"], "s": 100 * (1 + ret).cumprod(), "v": vxn / 100, "r": rate, "qret": q, "term": term})


def signals(d: pd.DataFrame) -> tuple[dict, dict]:
    """Entry filters and position sizes, each using only data through the day before the trade."""
    q, v = d["q"], d["v"] * 100
    hv20 = d["qret"].rolling(20).std() * np.sqrt(252) * 100
    since_drop = lambda x, n: ~(d["qret"] <= x).rolling(n).max().fillna(0).astype(bool)
    allow = {
        "always": v > 0,
        "QQQ>SMA50": q > q.rolling(50).mean(), "QQQ>SMA100": q > q.rolling(100).mean(), "QQQ>SMA200": q > q.rolling(200).mean(),
        "QQQ<SMA50": q < q.rolling(50).mean(),
        "pause5 after -3% day": since_drop(-0.03, 5), "pause10 after -3% day": since_drop(-0.03, 10),
        "not down 5% in 20d": q.pct_change(20) > -0.05, "only after -3% in 5d": q.pct_change(5) < -0.03,
        "VXN<25": v < 25, "VXN<30": v < 30, "VXN<40": v < 40, "VXN>20": v > 20, "VXN>25": v > 25,
        "VXN>HV20": v > hv20, "VXN>1.2xHV20": v > 1.2 * hv20, "VXN<10d avg": v < v.rolling(10).mean(),
    }
    size = {"full": v * 0 + 1, "half": v * 0 + 0.5}
    size |= {f"{k}/VXN": (k / v).clip(upper=1) for k in (15, 20, 25)}
    return ({k: x.shift(1).fillna(False).astype(np.float64).values for k, x in allow.items()},
            {k: x.shift(1).fillna(0).astype(np.float64).values for k, x in size.items()})


# ---- simulator -----------------------------------------------------------------------------------

@njit(cache=True)
def cdf(x):
    return 0.5 * (1 + erf(x / sqrt(2)))


@njit(cache=True)
def iv_at(S, K, T, v, mult, skew):
    """IV of the TQQQ strike K. `skew` is the relative rise per standard deviation out of the money,
    measured from the 0.32-delta put, where real quotes sit closest to 3 x VXN."""
    atm = 3 * v * mult
    x = log(S / K) / (atm * sqrt(T))
    return atm * (1 + skew * (min(max(x, -2.0), 3.0) - 0.45))


@njit(cache=True)
def price(S, K, T, v, r, mult, skew, call):
    if T <= 0:
        return max(S - K, 0.0) if call else max(K - S, 0.0)
    sd = iv_at(S, K, T, v, mult, skew) * sqrt(T)
    d1 = (log(S / K) + r * T) / sd + sd / 2
    put = K * exp(-r * T) * cdf(sd - d1) - S * cdf(-d1)
    return put + S - K * exp(-r * T) if call else put


@njit(cache=True)
def strike(S, T, v, r, mult, skew, d1):
    K = S
    for _ in range(12):
        iv = iv_at(S, K, T, v, mult, skew)
        K = S * exp(-d1 * iv * sqrt(T) + (r + iv * iv / 2) * T)
    return K


@njit(cache=True)
def simulate(S, V, R, allow, size, a, b, hold, d1, d1_long, d1_call, tp, sl, wheel, tranches, lev, mult, skew, cost, fee):
    """Daily equity from session a to b, starting at 1. One put position per tranche, opened at the close."""
    n_days = b - a + 1
    eq = np.empty(n_days)
    cash, shares, kc, nc, call_exp = 1.0, 0.0, 0.0, 0.0, -1
    K, KL, n, prem = np.zeros(tranches), np.zeros(tranches), np.zeros(tranches), np.zeros(tranches)
    expi = np.full(tranches, -1)
    ready = np.array([a + j * hold // tranches for j in range(tranches)])
    trades = wins = 0
    for i in range(a, b + 1):
        s, v, r = S[i], V[i], R[i]
        if i > a:
            cash *= 1 + R[i - 1] / 252 if cash > 0 else 1 + (R[i - 1] + 0.015) / 252
        if nc > 0 and i >= call_exp:
            if s > kc:
                cash += nc * kc
                shares -= nc
            nc = 0.0
        for j in range(tranches):
            if n[j] == 0:
                continue
            T = (expi[j] - i) / 252
            val = price(s, K[j], T, v, r, mult, skew, False) - (price(s, KL[j], T, v, r, mult, skew, False) if KL[j] > 0 else 0.0)
            if i >= expi[j]:
                trades += 1
                wins += val < prem[j]
                if wheel and s < K[j]:
                    cash -= n[j] * K[j]
                    shares += n[j]
                else:
                    cash -= n[j] * val
                n[j] = 0
                ready[j] = i
            elif (tp > 0 and val <= (1 - tp) * prem[j]) or (sl > 0 and val >= sl * prem[j]):
                trades += 1
                wins += val < prem[j]
                cash -= n[j] * (val * (1 + cost) + fee * K[j])
                ready[j] = i if val < prem[j] else expi[j]  # after a stop, sit out the rest of the cycle
                n[j] = 0
        equity = cash + shares * s
        if nc > 0:
            equity -= nc * price(s, kc, (call_exp - i) / 252, v, r, mult, skew, True)
        for j in range(tranches):
            if n[j] > 0:
                T = (expi[j] - i) / 252
                equity -= n[j] * (price(s, K[j], T, v, r, mult, skew, False) - (price(s, KL[j], T, v, r, mult, skew, False) if KL[j] > 0 else 0.0))
        if equity <= 0:
            eq[i - a:] = 0.0
            return eq, trades, wins
        T = hold / 252
        if shares > 0 and nc == 0:
            kc = strike(s, T, v, r, mult, skew, d1_call)
            p = price(s, kc, T, v, r, mult, skew, True) * (1 - cost) - fee * kc
            if p > 0:
                nc, call_exp = shares, i + hold
                cash += nc * p
        if shares == 0:
            for j in range(tranches):
                if n[j] == 0 and i >= ready[j] and allow[i] > 0 and size[i] > 0:
                    k = strike(s, T, v, r, mult, skew, d1)
                    kl = strike(s, T, v, r, mult, skew, d1_long) if d1_long > 0 else 0.0
                    sell = price(s, k, T, v, r, mult, skew, False)
                    buy = price(s, kl, T, v, r, mult, skew, False) if kl > 0 else 0.0
                    got = sell * (1 - cost) - fee * k - (buy * (1 + cost) + fee * kl if kl > 0 else 0.0)
                    if got <= 0:
                        continue
                    K[j], KL[j], prem[j], expi[j] = k, kl, sell - buy, i + hold
                    n[j] = equity * size[i] * lev / tranches / k
                    cash += n[j] * got
        eq[i - a] = equity
    return eq, trades, wins


# ---- measuring -----------------------------------------------------------------------------------

def stats(eq: np.ndarray) -> dict:
    yrs = (len(eq) - 1) / 252
    year = eq[252:] / np.maximum(eq[:-252], 1e-12) - 1
    return {"cagr": max(eq[-1], 1e-12) ** (1 / yrs) - 1, "mdd": (eq / np.maximum.accumulate(eq) - 1).min(),
            "worst_year": year.min(), "losing_years": (year < 0).mean(), "doubled": (year >= 1).mean()}


class Lab:
    def __init__(self, mult=1.0, skew=0.12, cost=0.03, fee=0.00013, term=False):
        self.d = load()
        self.S, self.V, self.R = (self.d[c].values.astype(np.float64) for c in ("s", "v", "r"))
        self.allow, self.size = signals(self.d)
        self.model = (mult, skew, cost, fee)
        self.term = self.d["term"].values if term else np.ones(len(self.d))

    def span(self, period):
        i = self.d.index
        return int(i.searchsorted(pd.Timestamp(period[0]))), int(i.searchsorted(pd.Timestamp(period[1]), side="right")) - 1

    def curves(self, period, **rule):
        p = BASE | rule
        a, b = self.span(period)
        z = lambda x: float(norm.ppf(1 - x)) if x else 0.0
        near = min(max((30 - p["hold"] * 1.4) / 21, 0.0), 1.0)  # 1 for options of 9 days or less, 0 from 30 days
        V = self.V * (1 + near * (self.term - 1))
        for off in range(10):
            yield simulate(self.S, V, self.R, self.allow[p["allow"]], self.size[p["size"]], a + off, b, p["hold"], z(p["delta"]),
                           z(p["long_delta"]), float(norm.ppf(0.30)), p["tp"], p["sl"], p["wheel"], p["tranches"], p["lev"], *self.model)

    def run(self, period, **rule) -> dict:
        rows = []
        for eq, trades, wins in self.curves(period, **rule):
            rows.append(stats(eq) | {"trades_yr": trades / (len(eq) / 252), "win": wins / max(trades, 1)})
        return pd.DataFrame(rows).mean().to_dict()

    def hold(self, period, col, w=1.0) -> dict:
        a, b = self.span(period)
        r = self.d[col].pct_change().values[a + 1 : b + 1]
        return stats(np.concatenate([[1], np.cumprod(1 + w * r + (1 - w) * self.R[a:b] / 252)]))


SINGLE = {
    "Delta": [dict(delta=x) for x in (0.10, 0.15, 0.20, 0.30, 0.35)],
    "到期": [dict(hold=x) for x in (5, 15, 21, 30)],
    "止盈": [dict(tp=x) for x in (0.5, 0.75, 0.9)],
    "止损": [dict(sl=x) for x in (2.0, 3.0, 5.0)],
    "趋势": [dict(allow=x) for x in ("QQQ>SMA50", "QQQ>SMA100", "QQQ>SMA200", "QQQ<SMA50")],
    "大跌后": [dict(allow=x) for x in ("pause5 after -3% day", "pause10 after -3% day", "not down 5% in 20d", "only after -3% in 5d")],
    "波动率": [dict(allow=x) for x in ("VXN<25", "VXN<30", "VXN<40", "VXN>20", "VXN>25", "VXN>HV20", "VXN>1.2xHV20", "VXN<10d avg")],
    "仓位": [dict(size=x) for x in ("half", "15/VXN", "20/VXN", "25/VXN")],
    "结构": [dict(long_delta=0.05), dict(long_delta=0.10), dict(wheel=1), dict(tranches=2)],
}
GRID = [dict(zip(("delta", "hold", "tp", "allow", "size"), x)) for x in product(
    (0.15, 0.20, 0.25, 0.30), (5, 10, 21), (0.0, 0.5),
    ("always", "QQQ>SMA50", "QQQ>SMA200", "pause10 after -3% day", "not down 5% in 20d", "VXN<30", "VXN<10d avg", "VXN>HV20"),
    ("full", "20/VXN"))]


def name(rule: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in rule.items() if BASE[k] != v) or "base"


def passes(x: dict, base: dict) -> bool:
    return x["mdd"] >= 0.8 * base["mdd"] and x["cagr"] >= base["cagr"] - 0.01


# ---- checks of the simulator ---------------------------------------------------------------------

def check() -> None:
    lab = Lab(skew=0.0, cost=0.0, fee=0.0)
    S, V, R = lab.S, lab.V, lab.R
    # 1. a put priced and its strike found must give back the delta asked for
    i = lab.span(HOLDOUT)[0]
    k = strike(S[i], 10 / 252, V[i], R[i], 1.0, 0.0, float(norm.ppf(0.75)))
    h = S[i] * 1e-4
    delta = (price(S[i] + h, k, 10 / 252, V[i], R[i], 1.0, 0.0, False) - price(S[i] - h, k, 10 / 252, V[i], R[i], 1.0, 0.0, False)) / (2 * h)
    print(f"delta asked -0.25, got {delta:.4f}")
    # 2. hold to expiry: the day-by-day simulator must match a closed form, cycle by cycle
    a, b = lab.span(HOLDOUT)
    eq, trades, _ = next(lab.curves(HOLDOUT))
    e, i = 1.0, a
    while i + 10 <= b:
        k = strike(S[i], 10 / 252, V[i], R[i], 1.0, 0.0, float(norm.ppf(0.75)))
        p = price(S[i], k, 10 / 252, V[i], R[i], 1.0, 0.0, False)
        n = e / k
        c = e + n * p
        for j in range(i, i + 10):
            c *= 1 + R[j] / 252
        e = c - n * max(k - S[i + 10], 0)
        i += 10
    print(f"simulator {eq[i - a]:.6f} vs closed form {e:.6f} after {trades} trades")
    # 3. no look-ahead: scrambling every price after a date must not change equity before it
    cut = a + 1000
    S2 = S.copy()
    S2[cut + 1:] = S2[cut] * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.05, len(S2) - cut - 1)))
    args = (R, lab.allow["always"], lab.size["full"], a, b, 10, float(norm.ppf(0.75)), 0.0, float(norm.ppf(0.3)), 0.5, 2.0, 0, 1, 1.0, *lab.model)
    x, y = simulate(S, V, *args)[0], simulate(S2, V, *args)[0]
    print("same before the cut:", np.allclose(x[: cut - a + 1], y[: cut - a + 1]), " differs after:", not np.allclose(x, y))
    # 4. signals only use the day before
    d2 = lab.d.copy()
    t = 3000
    d2.iloc[t:, d2.columns.get_indexer(["q", "v", "qret"])] *= 1.7
    al, sz = signals(d2)
    print("signals on day t ignore day t:", all(np.array_equal(al[k][: t + 1], lab.allow[k][: t + 1]) for k in al) and all(np.allclose(sz[k][: t + 1], lab.size[k][: t + 1]) for k in sz))
    # 5. with no skew, fair prices and a path drawn from the model itself, selling puts must earn only the T-bill rate
    rng = np.random.default_rng(1)
    v0, r0, m = 0.20, 0.03, 252 * 400
    iv = 3 * v0
    path = 100 * np.exp(np.cumsum(rng.normal((r0 - iv * iv / 2) / 252, iv / sqrt(252), m)))
    one = np.ones(m)
    for tp, sl, wheel in ((0, 0, 0), (0.5, 0, 0), (0, 2.0, 0), (0, 0, 1)):
        g = simulate(path, v0 * one, r0 * one, one, 0.1 * one, 0, m - 1, 10, float(norm.ppf(0.75)), 0.0, float(norm.ppf(0.3)), float(tp), float(sl), wheel, 1, 1.0, 1.0, 0.0, 0.0, 0.0)[0]
        lr = np.diff(np.log(g))
        print(f"fair market tp={tp} sl={sl} wheel={wheel}: simple return {np.expm1(lr).mean() * 252:.2%} a year (want 3.0%, error +-{np.expm1(lr).std() * sqrt(252) / sqrt(m / 252):.2%})")


COLS = ["cagr", "mdd", "worst_year", "losing_years", "doubled", "win", "trades_yr"]


def line(label: str, x: dict, mark: str = "") -> str:
    tail = f" win {x['win']:.0%} trades/yr {x['trades_yr']:.0f}" if "win" in x else ""
    return (f"{label:<62} yearly {x['cagr']:+6.1%}  max drop {x['mdd']:6.1%}  worst yr {x['worst_year']:+6.1%}  "
            f"losing yrs {x['losing_years']:4.0%}  doubled {x['doubled']:5.1%}{tail} {mark}")


def discover(lab: Lab) -> dict:
    """Judge every rule on the discovery years only, and fix the shortlist."""
    base = lab.run(DISCOVERY)
    print(f"== discovery {DISCOVERY[0]} to {DISCOVERY[1]}")
    for label, col, w in (("hold QQQ", "q", 1), ("hold TQQQ", "s", 1)):
        print(line(label, lab.hold(DISCOVERY, col, w)))
    print(line("base: sell 0.25 delta, 10 sessions, hold to expiry", base))
    single = []
    for group, rules in SINGLE.items():
        for r in rules:
            x = lab.run(DISCOVERY, **r)
            ok = passes(x, base)
            single.append({"group": group, "rule": r, "ok": ok})
            print(line(f"  {group} {name(r)}", x, "PASS" if ok else ""))
    grid = [(r, lab.run(DISCOVERY, **r)) for r in GRID]
    good = sorted((g for g in grid if passes(g[1], base)), key=lambda g: g[1]["cagr"] / -g[1]["mdd"], reverse=True)
    print(f"== combinations: {len(good)} of {len(grid)} pass; the ten with the most return per unit of worst drop")
    for r, x in good[:10]:
        print(line("  " + name(r), x))
    return {"base": base, "single": single, "grid": grid, "top": [r for r, _ in good[:10]]}


def verify(lab: Lab, found: dict) -> dict:
    """The one look at the years the choice never saw."""
    base = lab.run(HOLDOUT)
    print(f"== holdout {HOLDOUT[0]} to {HOLDOUT[1]}")
    for label, col, w in (("hold QQQ", "q", 1), ("hold TQQQ", "s", 1), ("hold 1/3 TQQQ, 2/3 T-bills", "s", 1 / 3)):
        print(line(label, lab.hold(HOLDOUT, col, w)))
    print(line("base", base))
    for s in found["single"]:
        x = lab.run(HOLDOUT, **s["rule"])
        s["holdout_ok"] = passes(x, base)
        mark = {(1, 1): "PASSED BOTH", (1, 0): "failed here", (0, 1): "passes here only"}.get((s["ok"], s["holdout_ok"]), "")
        print(line(f"  {s['group']} {name(s['rule'])}", x, mark))
    print("== the ten combinations chosen on the discovery years")
    for r in found["top"]:
        x = lab.run(HOLDOUT, **r)
        print(line("  " + name(r), x, "PASSED BOTH" if passes(x, base) else "failed here"))
    later = [lab.run(HOLDOUT, **r) for r, _ in found["grid"]]
    ok1 = np.array([passes(x, found["base"]) for _, x in found["grid"]])
    ok2 = np.array([passes(x, base) for x in later])
    print(f"combinations passing in the holdout: {ok2[ok1].mean():.0%} of the {ok1.sum()} chosen before, {ok2[~ok1].mean():.0%} of the rest")
    for k in ("cagr", "mdd"):
        print(f"rank correlation of {k} between the two periods: {pd.Series([x[k] for _, x in found['grid']]).corr(pd.Series([x[k] for x in later]), method='spearman'):.2f}")
    return {"base": base, "grid": later}


MODELS = {"main": {}, "IV 10% lower": dict(mult=0.9), "IV 10% higher": dict(mult=1.1), "double costs": dict(cost=0.06, fee=0.00026),
          "no skew": dict(skew=0.0), "short options off VIX9D": dict(term=True)}
WATCHED = [dict(), dict(allow="pause5 after -3% day"), dict(size="half"), dict(size="20/VXN"), dict(delta=0.15), dict(hold=5), dict(hold=21),
           dict(tp=0.5), dict(sl=2.0), dict(allow="QQQ>SMA50"), dict(allow="QQQ>SMA200"), dict(wheel=1), dict(long_delta=0.1),
           dict(delta=0.15, hold=5, tp=0.5, allow="pause10 after -3% day")]


def stress() -> None:
    print("== yearly return / max drop under other pricing assumptions (discovery | holdout)")
    labs = {k: Lab(**m) for k, m in MODELS.items()}
    for r in WATCHED:
        print(f"{name(r):<58}" + "  ".join(
            f"{k}: " + " | ".join(f"{x['cagr']:+.0%}/{x['mdd']:.0%}" for x in (lab.run(DISCOVERY, **r), lab.run(HOLDOUT, **r))) for k, lab in labs.items()))
    lab = labs["main"]
    qret, base = lab.d["qret"], {p: lab.run(p) for p in (DISCOVERY, HOLDOUT)}
    print("== pause after a big QQQ drop, with other thresholds and lengths: yearly / max drop, * = passes")
    for drop in (-0.02, -0.025, -0.03, -0.035, -0.04):
        cells = []
        for days in (2, 3, 5, 7, 10):
            lab.allow["x"] = (~(qret <= drop).rolling(days).max().fillna(0).astype(bool)).shift(1).fillna(False).astype(np.float64).values
            x = {p: lab.run(p, allow="x") for p in base}
            cells.append(" | ".join(f"{v['cagr']:+.0%}/{v['mdd']:.0%}{'*' if passes(v, base[p]) else ' '}" for p, v in x.items()))
        print(f"drop {drop:.1%}  " + "   ".join(f"{d}d {c}" for d, c in zip((2, 3, 5, 7, 10), cells)))
    print("== the same pause moved to random dates (keeps its length and clustering), 500 times")
    rng, sig = np.random.default_rng(7), lab.allow["pause5 after -3% day"]
    real = {p: lab.run(p, allow="pause5 after -3% day") for p in base}
    sims = {p: [] for p in base}
    for k in rng.integers(250, len(sig) - 250, 500):
        for p in base:
            a, b = lab.span(p)
            x = sig.copy()
            x[a : b + 1] = np.roll(sig[a : b + 1], int(k) % (b - a))
            lab.allow["x"] = x
            sims[p].append(lab.run(p, allow="x"))
    both = np.mean([passes(x, base[DISCOVERY]) and passes(y, base[HOLDOUT]) for x, y in zip(sims[DISCOVERY], sims[HOLDOUT])])
    for p in base:
        m, c = np.array([x["mdd"] for x in sims[p]]), np.array([x["cagr"] for x in sims[p]])
        print(f"{p[0][:4]}-{p[1][:4]}: real {real[p]['cagr']:+.1%}/{real[p]['mdd']:.1%}; random median {np.median(c):+.1%}/{np.median(m):.1%}; "
              f"as good a drop by luck {np.mean(m >= real[p]['mdd']):.1%}, as good a return {np.mean(c >= real[p]['cagr']):.1%}, passes the test {np.mean([passes(x, base[p]) for x in sims[p]]):.1%}")
    print(f"random pauses passing in both periods: {both:.1%}")


def years(lab: Lab, rules: list[dict]) -> None:
    print("== by calendar year (average of ten start days)")
    out = {}
    for r in rules:
        rows = []
        for per in (DISCOVERY, HOLDOUT):
            b = lab.span(per)[1]
            rows.append(pd.DataFrame([pd.Series(eq, index=lab.d.index[b - len(eq) + 1 : b + 1]).resample("YE").last().pipe(
                lambda e: pd.concat([pd.Series([1.0], index=[e.index[0] - pd.DateOffset(years=1)]), e])).pct_change().dropna() for eq, _, _ in lab.curves(per, **r)]).mean())
        out[name(r)] = pd.concat(rows)
    q = lab.d["q"].resample("YE").last().pct_change()
    t = pd.DataFrame(out)
    t.insert(0, "hold QQQ", q.reindex(t.index))
    t.index = t.index.year
    print((t * 100).round(0).astype(int).to_string())


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    elif "--stress" in sys.argv:
        stress()
        years(Lab(), [dict(), dict(allow="pause5 after -3% day"), dict(size="half"), dict(hold=5), dict(tp=0.5), dict(sl=2.0)])
    else:
        lab = Lab()
        found = discover(lab)
        PICKS.write_text(json.dumps({"single": [s["rule"] for s in found["single"] if s["ok"]], "top": found["top"]}, indent=1))
        verify(lab, found)
