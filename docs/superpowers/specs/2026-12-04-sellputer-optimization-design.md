# sell-puter 综合优化设计方案

**日期**：2026-12-04  
**状态**：待确认  
**选定方案**：方案 A — 原地系统升级（不引入新付费数据源或前端构建工具）

---

## 1. 背景与目标

`sell-puter` 每个交易日自动扫描美股 Cash-Secured Put 候选合约，结合 Claude 生成质地/风险笔记，并在盘后复盘更新经验库。当前有四个主要痛点：

1. **Forward PE 展示不直观**：`site/index.html` 将前瞻 PE 藏在第一列公司名下方的灰色小字中，既不醒目也无法排序。
2. **卖 Put 风控/安全度信息不足**：首页仅有 IV 口径缓冲 σ 和 AI 三档风险评级（历史统计中 84% 被评为“高”，区分度不足）；复盘日志（`site/data/dream.json`）已验证需要引入 HV 口径缓冲、尾部亏损倍数、急涨/均线偏离、财报日期校验等机械风控指标。
3. **首页信息组织拥挤**：表格塞了 13 列（1200px 宽度下横向拥挤），标的维度与合约维度混杂；筛选栏平铺 12+ 控件。
4. **信息抓取与定时任务频繁失败**：全链路重度依赖 Yahoo Finance 且存在重复抓取/无节流；GitHub Actions 中 `quick.yml` 与 `daily.yml`/`dream.yml` 并发组分离导致 `git push` 与 Pages 部署撞车，`daily.yml` 每小时两次触发且每次新建 cache key，`dream.py` 偶发反思输出截断。

### 目标（Goals）
- 首页独立展示可排序的 **前瞻 PE**，重构表格与筛选栏结构，提升可读性与移动端体验。
- 后端直接计算并输出 **卖 Put 机械风控指标与安全度标签**，同时喂给 AI 笔记（消除手算误差），首页支持按安全度排序与一键“稳健筛选”。
- 优化 Yahoo Finance 抓取链路：共享缓存、分批下载、请求节流与财报日期交叉核对。
- 根治定时任务高频失败：统一并发组、提前跳过非必要运行、修复缓存键、增强容错与反思降档重试。

### 非目标（Non-goals）
- 不接入需要额外注册 API Key 或付费的第三方行情数据源。
- 不引入前端打包构建工具（保持纯 HTML/CSS/JS 静态部署）。
- 不更改核心 Black-Scholes 定价模型与现有 AI 模型选择。

### 反目标（Anti-goals）
- **不破坏历史数据兼容**：历史 `site/data/history/*.json` 没有新增字段时，前端必须正常渲染并自动降级计算。
- **不降低数据质量保护**：Yahoo 真正大规模限流导致数据不全时，仍保留前一天数据不覆盖。

---

## 2. 备选方案对比

| 方案 | 概要 | 取舍 |
|------|------|------|
| **方案 A（已选）** | 原地升级现有 Python 后端、静态前端与 GitHub Actions | 零新依赖、改完即生效；极端 Yahoo 故障时仍依赖退避与跳过兜底 |
| 方案 B | 方案 A + 接入第三方 API（Finnhub/Tradier 等） | 数据源更稳，但需注册 Key、配 Secret，且免费额度对 500+ 股票扫描仍有限速 |
| 方案 C | 仅加 PE/安全度列 + 修 Actions 撞车 | 改动最小，但首页会更挤，重复抓取触发限流的根因未解决 |

---

## 3. 详细设计

### 3.1 卖 Put 风控与安全度指标（后端计算 + 前端兼容）

1. **标的价格动量指标**（`sellputer/quality.py` → `price_stats`）：
   - 新增 `ret_3d`：近 3 个交易日涨跌幅（识别短期急涨回吐风险）。
   - 新增 `vs_sma50`：现价相对 50 日均线的偏离度 `price / sma50 - 1`。
2. **财报日期交叉校验**（`sellputer/quality.py` → `_fetch_one`）：
   - 除 `info["earningsTimestamp*"]` 外，尝试读取 `tk.calendar` 中的财报日期（容错不阻塞）。
   - 若两个来源给出不同未来日期且相差 > 2 天，取**较早日期**作为 `next_earnings`，并标记 `earnings_conflict = True`。
3. **合约级风控指标**（`sellputer/options.py` → `_scan` & `sellputer/main.py`）：
   - `buffer_hv_sd`：HV 口径缓冲 σ = `(s_now - K) / (s_now * hv20 * sqrt(T))`（`hv20 > 0` 时计算）。
   - `tail_loss_ratio`：到期跌至 -1σ（HV 口径）时的尾部亏损倍数 = `max(0, K - s_now * exp(-hv20 * sqrt(T))) / premium`（保留 1 位小数）。
   - `safety_flags`：机械风控标签列表（每条可追溯具体数字）：
     - `缓冲薄`：`buffer_hv_sd < 0.5` 或 `buffer_sd < 0.6`
     - `HV>IV`：`hv20 > iv * 1.15`（期权定价低于近期实际波动）
     - `急涨`：`ret_3d >= 0.08` 或 `vs_sma50 >= 0.30`
     - `高PE`：`forward_pe > 80`
     - `财报存疑`：`earnings_conflict` 为真，或非 ETF 且 `earnings_unknown` 为真
   - `safety_score`（0–100 整数，用于排序）：综合 `min(buffer_sd, buffer_hv_sd)`、`iv / hv20`、`tail_loss_ratio`、风控标签扣分以及 AI 风险等级，分数越高越稳健。
4. **AI 笔记对齐**（`sellputer/ai.py` → `_brief`）：
   - 将 `buffer_hv_sd`、`tail_loss_ratio`、`ret_3d`、`vs_sma50`、`earnings_conflict`、`safety_flags` 直接写入传给 Claude 的 JSON，并提示直接引用系统计算值，减少手算错误。

### 3.2 首页 Forward PE 与信息组织（`site/index.html`, `site/style.css`）

1. **精简并重组表格列（从 13 列优化为 11 列，含独立可排序的前瞻 PE 列）**：

   | # | 列名 | 展示内容 | 排序口径 |
   |---|------|----------|----------|
   | 1 | 股票 | Ticker + 行业 + 自选/来源标签 / 公司名 | 代码 |
   | 2 | **前瞻PE** | **大号显示 Forward PE**（>80 淡红提示，ETF 标 `ETF`）/ 市值小字 | **前瞻PE（升序，低估值在前）** |
   | 3 | 现价 / 盘前 | 现价 + 盘前/盘后涨跌（超 3% 标色）+ 急涨小标 | 盘前涨跌 |
   | 4 | 到期 / 行权价 | `12-19 · 15天` / `$120 (OTM 8.5%)` | 到期天数 |
   | 5 | Delta / 担保 | `-0.24` / `$12,000` | Delta |
   | 6 | **缓冲 σ (IV/HV)** | `0.72 / 0.58σ` + `-1σ亏 2.1×` 小字 | **较严口径缓冲 σ** |
   | 7 | 估成交价 | `$2.45` / `2.40–2.60` | 权利金 |
   | 8 | 年化 / 平衡 | **年化 %**（突出显示）/ 盈亏平衡价 `$117.55` | 年化 |
   | 9 | IV / HV20 | `68% / 55%`（`HV>IV` 时标提醒色） | IV/HV 比值 |
   | 10 | 下次财报 | 日期 / `跨期` / `存疑` / `未知` | 财报日 |
   | 11 | **安全 / AI** | AI 质地+风险标签 + 机械风控标签 pills | **安全度分（稳健在前）** |

2. **筛选栏分层组织**：
   - 第一行（核心参数）：日期、隐藏跨财报、IV ≥、年化 ≥、|Delta|、DTE ≤、一手担保 ≤、前瞻PE ≤。
   - 第二行（分类与快捷预设）：行业、来源、AI 风险、`仅看无风控提醒` 勾选框，以及三个快捷按钮：`稳健筛选`（HV 缓冲 ≥ 0.6σ、隐藏跨财报、仅看无风控提醒、按安全度排序）、`低PE高IV`、`恢复默认`。
3. **展开详情区增强**：
   - 在基本面与合约对比区直接展示 `HV 口径缓冲`、`-1σ 尾部亏损倍数`、`近3日涨跌`、`相对SMA50` 及触发的风控项明细。
4. **历史 JSON 兼容**：
   - 旧历史报告若缺少 `buffer_hv_sd` / `tail_loss_ratio` / `safety_flags` / `safety_score`，前端 JS 在渲染时按同样公式实时兜底计算。

### 3.3 信息抓取优化（`quality.py`, `options.py`, `market.py`, `mylist.py`, `main.py`）

1. **分批下载价格历史**：新增分批封装（每批 100 只，带重试与退避），替换 `quality.price_stats`、`quality.latest_prices`、`market.low_pe_high_iv` 中的单次全量 `yf.download`，防止单次请求超时/限流导致整批失败。
2. **共享基本面缓存**：`mylist.py` 改用 `quality.fetch_fundamentals`（复用 `cache/fundamentals.json`），不再每次对每只股票无缓存调用 `_fetch_one`。
3. **复用全市场筛选数据**：`main.py` 将 `market.low_pe_high_iv` 已取得的 `forward_pe` 等字段补齐到缺失缓存的记录中，减少冗余请求。
4. **请求节流与探针容错**：在 `options.quotes_ready` 和多线程拉取中加入轻量抖动（jitter）与单股重试，避免瞬时并发打满触发 Yahoo 429。

### 3.4 定时任务稳定性优化（`.github/workflows/*`, `sellputer/due.py`, `sellputer/dream.py`）

1. **统一并发组**：将 `quick.yml` 的 `concurrency.group` 改为 `sellputer`（与 `daily.yml`、`dream.yml` 共用，`cancel-in-progress: false`），彻底消除三个 workflow 并发 `git push` 或并发部署 GitHub Pages 导致的失败。
2. **提前门控（Early Exit）**：
   - `daily.yml` 和 `dream.yml` 在 `SELLPUTER_AUTO == true` 时，先执行极轻量的 `due` 检查；若当天不需运行，直接跳过 cache 恢复与主脚本执行（仅在需要时检查线上版本同步）。
   - `quick.yml` 在 `schedule` 触发时增加交易日检查（休市日自动跳过，避免休市拉不到有效 bid 报错退出）。
3. **修复缓存键膨胀**：
   - `daily.yml` 将 cache key 从 `sellputer-cache-${{ github.run_id }}` 改为按美东日期生成（如 `sellputer-cache-v1-<YYYY-MM-DD>`），避免每小时定时任务产生几十份重复缓存挤爆配额。
   - `quick.yml` 挂载只读/复用 `sellputer-cache-v1-` 缓存，共享基本面数据。
4. **反思与提交容错**：
   - `dream.py` 在 `_bad_reflection` 判定反思输出不完整时，自动降一档 `effort`（`high` → `medium`）重试一次，减少偶发截断。
   - `dream.yml` 的 `git commit` 日期读取增加回退，避免 `dream.json` 异常时脚本报错。
   - `daily.yml` / `quick.yml` 在明确遇到外部接口暂时不可用（如盘前探针超时）时，输出清晰的 GitHub Actions `::warning::` 摘要说明，便于区分“行情暂不可用”与“代码 bug”。

---

## 4. 留给实现的细节

- 具体的 `safety_score` 权重系数与配色微调（暗色/亮色主题下标签对比度需保持清晰）。
- 单元测试覆盖：`safety_flags` / `buffer_hv_sd` / `tail_loss_ratio` 计算、`due` 门控逻辑、历史 JSON 降级渲染验证。
- `config.toml` 中保留合理默认值，不破坏现有用户配置。
