# sell-puter

每个交易日早上 9 点（美东）自动扫描 S&P 500 + 额外名单 + 自选（默认 TQQQ），按规则筛出适合卖现金担保看跌期权（cash-secured put）的合约，用 Claude 写质地点评和风险笔记，发布到 GitHub Pages。

> 这是按你自己定的规则筛出来的数据，加上 AI 生成的摘要，不构成投资建议。卖 put 在股价大跌时可能被行权并产生较大亏损。

## 流程

**每个交易日早上 9 点（美东）**，`daily.yml` → `sellputer.main`：

1. **股票池**：S&P 500 + `extra_tickers` + Reddit 过去 24 小时热门（ApeWisdom）+ Yahoo 成交最活跃 / 跌幅榜
   再加上"全市场低 PE 高 IV"：用 Yahoo 的筛选器从全部美股里找前瞻 PE ≤ 20、一个月左右到期的平值 IV ≥ 80% 的股票（参数在 `[page] low_pe`），页面上标来源"低PE高IV"
2. **质地**：S&P 500 和额外名单直接通过；自选（`watchlist`，可以放 TQQQ 这类 ETF）不设门槛、不受 IV / 年化下限限制，固定显示在页面最上面；低PE高IV 的市值门槛是 $20 亿，其他来源是 $100 亿，都要求盈利；所有股票股价 ≥ $20
3. **期权扫描**：后端抓 7–42 天到期、|Delta| 0.15–0.35、IV ≥ 40%、年化 ≥ 15%、一手担保 ≤ $40,000 的合约；页面上再按 IV、年化、Delta、DTE、担保金自由筛选（默认 IV ≥ 60%、年化 ≥ 30%、Delta 0.20–0.30）
4. **盘前处理**：9 点时期权还没开盘，报价是昨收。用昨收价反推 IV，再用盘前价重新估算 Delta 和权利金；盘前涨跌超过 3% 会标红
5. **保守估价**：权利金按"中间价 − ¼ 价差"估成交价，年化也按它算；每只股票按（到期日 × Delta 档位）各留最好的一张，安全些的行权价不会被挤掉；页面显示"缓冲 σ"（行权价离现价几个标准差）。公司还没公布下次财报日时，按上次财报日 + 75 天估算（标 ≈）
6. **AI 笔记**（`claude-sonnet-5-5`，预算 $1.8）：先给前 40 只每 8 只一批写简要笔记，保证都有；再用剩下的预算给前 10 只做单独深度分析（至少联网搜索一次、读原文、期权视角、接盘视角、催化剂；来源链接只保留搜索真实返回的）；预算用完自动停
7. **发布**：结果 commit 到 `site/data/`，`site/` 部署到 GitHub Pages

**每个交易日晚上 8 点（美东）**，`dream.yml` → `sellputer.dream`（预算 $0.7）：

1. **打分**：把过往每天页面默认显示的合约，和之后的真实收盘价对比：到期作废 / 被行权 / 进行中、是否触及行权价、盈亏；按 AI 风险评级、质地、来源、IV、DTE、Delta、财报、盘前跳空分组统计 → `site/data/review.json`
2. **复盘（dreaming）**：AI 对照"当天怎么说"和"后来发生了什么"，更新自己的经验库 `memory/lessons.json`（新增、修正、合并、推翻，每条带依据和状态）
   反思没写完，或者经验突然少了一半以上，就作废，经验库保持不变
3. **注入**：经验渲染成 `memory/MEMORY.md`，第二天早上的 AI 分析会读到
4. **建议**：筛选规则、AI 分析、页面的改进建议显示在复盘页，不会自动生效，由你决定

两个 workflow 都会跳过美股休市日。每个交易日 AI 总花费约 $2.5 以内。

## 一次性设置

1. 仓库 Settings → Secrets and variables → Actions → 新建 `ANTHROPIC_API_KEY`
2. 仓库 Settings → Pages → Source 选 **GitHub Actions**
3. Actions → daily-scan → Run workflow，手动跑一次

## 定时触发（重要）

GitHub 自带的定时任务对这个仓库很不可靠：实测延迟 6–10 小时，或者干脆不触发。所以：

- 每个自动触发都由 `sellputer/due.py` 判断要不要干活：交易日、纽约时间 8:30 以后、当天还没扫过就扫描；早上没触发的话，傍晚的触发会用当天收盘价补扫，页面不会停在旧数据上。复盘则是"最近一个收盘的交易日还没复盘过"就跑。
- 两个 workflow 的 GitHub 定时任务都排得很密，而且任何一个被 GitHub 真正触发时，都会顺手检查另一个是否该跑、该跑就启动它。
- 每次运行（包括什么都没做的）最后都会对比线上网站和仓库里 `site/` 的版本（`site/version.txt`），不一致就重新发布。所以某次 Pages 发布失败、或者只推了代码改动，下一次运行会自动补上。
- 页面顶部会提醒漏跑：交易日 11:00 以后当天还没扫描显示黄色提示，漏了整整一个交易日以上显示红色；复盘到第二天早上 9:00 还没跑也会提示。提示里有"手动运行"链接，打开后点右侧 **Run workflow** 就行。交易日历由每次运行写到 `site/data/calendar.json`。
- 最可靠的还是外部定时服务调用 GitHub API（早上 9:05 准时扫描、晚上准时复盘）：

1. 打开 [这个链接](https://github.com/settings/personal-access-tokens/new?name=sell-puter-cron&description=cron-job.org+triggers+daily+scan+and+nightly+review&target_name=aftershower&expires_in=366&actions=write)（已预填名称、一年有效期和 **Actions: Read and write** 权限），Repository access 手动选 **Only select repositories → `aftershower/sell-puter`**，然后 Generate token，复制下来。到期要换（cron-job.org 会开始报 401）。
2. 在 [cron-job.org](https://cron-job.org)（免费）建两个任务（Create cronjob；请求方法、Headers、Body、时区在 Advanced 里），时区选 `America/New_York`，周一到周五：
   - 早上扫描 09:05：`POST https://api.github.com/repos/aftershower/sell-puter/actions/workflows/daily.yml/dispatches`
   - 晚上复盘 20:05：`POST https://api.github.com/repos/aftershower/sell-puter/actions/workflows/dream.yml/dispatches`
   - Headers：`Authorization: Bearer <你的 token>`、`Accept: application/vnd.github+json`、`X-GitHub-Api-Version: 2022-11-28`
   - Body：`{"ref":"main","inputs":{"auto":"true"}}`（`auto` 表示按定时规则判断要不要跑）
3. 建好后点 Test run：成功时 GitHub 返回 204，Actions 页面会出现一次 `workflow_dispatch` 运行。当天已经跑过的话它会直接跳过，不花钱，所以随时可以测。

改了 AI 提示词想先看效果，可以在 Actions 里手动跑 `deep-dive-test`：用最近一次扫描的数据给一只股票重做深度分析（约 $0.1–0.2），勾上 save 会替换页面上那只股票的笔记。

## 快速分析（不用 AI，几分钟）

[快速分析页](https://aftershower.github.io/sell-puter/quick.html) 有两张表：自己的列表，和全市场低 PE 高 IV 的股票。数据由 `quick.yml` 在 GitHub 云端生成：盘中有定时任务（GitHub 不一定准时），想马上更新就点页面上的"马上更新"，再点 **Run workflow**。它不花 AI 费用，也不影响每日扫描；取到的数据太少时保留上一次的结果。

也可以在本机跑，结果直接打印出来：

```bash
uv run python -m sellputer.mylist                 # config.toml 里的 watchlist
uv run python -m sellputer.mylist TQQQ NBIS HOOD  # 或者临时指定
uv run python -m sellputer.mylist --low-pe        # 全市场：前瞻 PE ≤ 20、一个月左右 IV ≥ 80% 的股票
uv run python -m sellputer.mylist --publish       # 两张表一起写到 site/data/quick.json（云端跑的就是这个）
```

每个到期日对比"标准"（Delta 0.20–0.30）和"稳"（0.10–0.20）两档行权价，用这只股票过去两年的走势检验（按当前波动放大），再算整个列表在 QQQ 跌 5% / 10% 时的盈亏。历史检验不知道今天的新闻，也不保证将来。

增减股票改 `watchlist`；不想持有跨过去的日期（财报日没确认、解禁日）写在 `risk_dates`。

## 改规则

所有参数都在 [config.toml](config.toml)，改完 push 即可。

## 本地运行

```bash
uv run python -m sellputer.main                   # 全量扫描，写 site/data/
uv run python -m sellputer.dream                  # 复盘 + 更新经验库
SELLPUTER_LIMIT=50 uv run python -m sellputer.main   # 只扫前 50 只，快速测试
python3 -m http.server 8765 --directory site         # 本地看页面
```

没有 `ANTHROPIC_API_KEY` 时会跳过 AI 步骤。

## 注意

- 数据来自 Yahoo Finance（非官方接口），偶尔会限流。超过 30% 的期权链拉取失败时，这次运行会报错退出，不覆盖前一天的结果。
- 自动触发不管什么时候到都是安全的：扫描只在交易日纽约时间 8:30 以后运行，当天已有结果就跳过；复盘总是复盘"最近一个已收盘的交易日"，复盘过就跳过。所以多触发几次也不会重复花钱。
- Yahoo 的期权报价有约 15 分钟延迟，刚开盘那十几分钟给的还是盘前快照，大部分合约没有 bid。实测 9:45 之前全市场只有约 5% 的近价 put 有 bid，9:50 左右才恢复（大盘股会早几分钟看起来正常）。所以扫描前会从扫描池里均匀抽 20 只股票探测报价，至少 75% 有 bid 才开始，不然每分钟重试，最多等约一小时；等不到就不发布，页面保留上一次的结果。保险起见，开盘后如果扫出的候选数不到最近几天的 40%，还会每 5 分钟重扫一次，最晚到 10:45。
- 仓库是 public，所以页面和数据都是公开的。
