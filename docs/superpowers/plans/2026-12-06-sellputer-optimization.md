# sell-puter Optimization Implementation Plan

> **For agentic workers:** Implementing natively task-by-task with TDD (`python -m unittest`) and verification before completion.

**Goal:** Upgrade `sell-puter` with prominent sortable Forward PE and reorganized homepage UI, backend + frontend cash-secured put safety metrics, resilient Yahoo Finance fetching, and reliable GitHub Actions scheduled workflows.

**Architecture:** Keep the existing pure-Python + static HTML/CSS/JS + GitHub Actions architecture. Compute put-selling safety metrics (`buffer_hv_sd`, `tail_loss_ratio`, `safety_flags`, `safety_score`) in Python and pass them to both `site/data/latest.json` and Claude (`sellputer/ai.py`), with identical JS fallbacks for historical JSON files. Harden Yahoo Finance calls via chunked downloads, shared fundamentals cache, and earnings date cross-checking, and unify GitHub Actions concurrency, early `due` gating, daily cache keys, and reflection retry.

**Tech Stack:** Python 3.12 (`yfinance`, `pandas`, `numpy`, `anthropic`), Vanilla HTML/CSS/JS, GitHub Actions, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-04-sellputer-optimization-design.md`

## Global Constraints
- No new paid/API-key market data services or frontend build tools.
- Historical `site/data/history/*.json` without new fields must render cleanly via JS fallback calculations.
- Preserve data quality guardrails (do not overwrite `latest.json` when Yahoo is broadly failing).
- `uvx ruff check --select F,E9 sellputer` and module imports must pass cleanly (matching `.github/workflows/check.yml`).

## Review Focus
1. **Zero or missing `hv20` / `premium` / `forward_pe` / `sma50`**: safety metric calculation must never divide by zero or crash on `None`/`NaN` (including ETFs with no PE or newly listed watchlist tickers with <50 sessions).
2. **Historical JSON files without new fields**: `site/index.html` must render old `history/*.json` files cleanly by computing fallback `buffer_hv_sd`, `tail_loss_ratio`, `safety_flags`, and `safety_score` in JS.
3. **Chunked `yf.download` single-ticker / partial failure edge cases**: `yf.download` returns a 1D `Series` or single-column `DataFrame` when a chunk has 1 ticker; chunk helper must normalize column shapes and merge partial chunks cleanly.
4. **Earnings cross-check conflicts & non-equity tickers**: `tk.calendar` can be a dict, DataFrame, or raise; non-equities (ETFs) must never get `earnings_conflict` or `财报存疑`.
5. **Scheduled workflow early gate**: `SELLPUTER_AUTO=true` must exit 0 before cache restore or heavy work when `due` says skip, while manual `workflow_dispatch` (`auto=false`) still runs unconditionally.

---

### Task 1: Put-Selling Safety Metrics & AI Context (`sellputer/options.py`, `sellputer/quality.py`, `sellputer/main.py`, `sellputer/ai.py`)

**Files:**
- Modify: `sellputer/options.py`
- Modify: `sellputer/quality.py`
- Modify: `sellputer/main.py`
- Modify: `sellputer/ai.py`
- Test: `tests/test_safety.py`

**Interfaces:**
- Produces in `sellputer/options.py`:
  - `enrich_contract_safety(cand: dict, contract: dict, ai_risk: str | None = None) -> dict` (mutates/returns contract with `buffer_hv_sd`, `tail_loss_ratio`, `safety_flags`, `safety_score`)
  - `compute_safety_flags(cand: dict, contract: dict) -> list[str]`
  - `compute_safety_score(cand: dict, contract: dict, flags: list[str], ai_risk: str | None = None) -> int`
- Produces in `sellputer/quality.py`:
  - `price_stats` adds `ret_3d` and `vs_sma50`
  - `_merge_earnings_dates(info: dict, calendar) -> tuple[str | None, bool, bool]` returning `(next_earnings, estimated, conflict)`

- [ ] **Step 1**: Write unit tests in `tests/test_safety.py` covering `buffer_hv_sd`, `tail_loss_ratio`, `safety_flags` (all 5 flags + ETF + zero/None edge cases), `safety_score` ordering, and `_merge_earnings_dates` conflict handling.
- [ ] **Step 2**: Run `uv run python -m unittest tests/test_safety.py -v` and confirm failure.
- [ ] **Step 3**: Implement safety functions in `sellputer/options.py`, `ret_3d`/`vs_sma50` and earnings cross-check in `sellputer/quality.py`, wire into `sellputer/main.py` and `sellputer/ai.py` (`_brief` + prompt update).
- [ ] **Step 4**: Run tests and verify pass.

---

### Task 2: Resilient Yahoo Finance Fetching (`sellputer/quality.py`, `sellputer/options.py`, `sellputer/market.py`, `sellputer/mylist.py`, `sellputer/main.py`)

**Files:**
- Modify: `sellputer/quality.py`
- Modify: `sellputer/options.py`
- Modify: `sellputer/market.py`
- Modify: `sellputer/mylist.py`
- Modify: `sellputer/main.py`
- Test: `tests/test_fetching.py`

**Interfaces:**
- Produces in `sellputer/quality.py`:
  - `download_closes(tickers: list[str], *, period: str, interval: str = "1d", prepost: bool = False, auto_adjust: bool = True, chunk_size: int = 100) -> pd.DataFrame`

- [ ] **Step 1**: Write unit tests in `tests/test_fetching.py` for `download_closes` (multi-chunk merge, single-ticker chunk normalization, retry on transient error) and `mylist.py` cache reuse.
- [ ] **Step 2**: Run `uv run python -m unittest tests/test_fetching.py -v` and confirm failure.
- [ ] **Step 3**: Implement `download_closes`, use it in `quality.price_stats`, `quality.latest_prices`, and `market.low_pe_high_iv`; switch `mylist.py` to use `quality.fetch_fundamentals`; seed missing `forward_pe` from `low_pe` in `main.py`; add jitter/retry to `options.quotes_ready`.
- [ ] **Step 4**: Run tests and verify pass.

---

### Task 3: Homepage Forward PE, Information Organization & Safety UI (`site/index.html`, `site/style.css`)

**Files:**
- Modify: `site/index.html`
- Modify: `site/style.css`

**Interfaces:**
- Consumes `site/data/latest.json` and `site/data/history/*.json` (with fallback calculation when new fields are absent).

- [ ] **Step 1**: Reorganize `site/index.html` filter controls into two logical rows (Core Filters + Category/Presets including `仅看无风控提醒` and `稳健筛选`).
- [ ] **Step 2**: Restructure table from 13 columns to 11 clean columns with standalone sortable `前瞻PE` column, combined `到期 / 行权价`, `Delta / 担保`, `缓冲 σ (IV/HV)` with `-1σ` tail-loss subtext, `年化 / 平衡`, and `安全 / AI` column.
- [ ] **Step 3**: Add JS fallback calculators for historical JSON files, update detail drawer with safety metrics, and update `site/style.css` for clean alignment, dark/light contrast, and responsive mobile cards.
- [ ] **Step 4**: Verify rendered page logic against real `site/data/latest.json` and older `site/data/history/*.json` files.

---

### Task 4: Scheduled Workflows & Dream Reliability (`.github/workflows/daily.yml`, `dream.yml`, `quick.yml`, `sellputer/due.py`, `sellputer/dream.py`)

**Files:**
- Modify: `sellputer/due.py`
- Modify: `sellputer/dream.py`
- Modify: `.github/workflows/daily.yml`
- Modify: `.github/workflows/dream.yml`
- Modify: `.github/workflows/quick.yml`
- Test: `tests/test_due_and_dream.py`

**Interfaces:**
- Produces in `sellputer/due.py`:
  - `quick_skip_reason(now: datetime) -> str | None` and CLI subcommand `python -m sellputer.due quick`
- Produces in `sellputer/dream.py`:
  - Automatic one-time fallback retry (`effort="medium"`) when `_bad_reflection` rejects a truncated reflection.

- [ ] **Step 1**: Write tests in `tests/test_due_and_dream.py` for `quick_skip_reason` (holiday vs trading day) and `dream` reflection retry on bad output.
- [ ] **Step 2**: Run tests and confirm failure.
- [ ] **Step 3**: Implement `quick_skip_reason` in `due.py`, reflection retry in `dream.py`, and update `daily.yml`, `dream.yml`, `quick.yml` (unified `concurrency: group: sellputer`, early `due` gate before cache, daily cache key `sellputer-cache-v1-<YYYY-MM-DD>`, safe commit message in `dream.yml`).
- [ ] **Step 4**: Run all tests, ruff lint, import checks, and YAML syntax checks.
