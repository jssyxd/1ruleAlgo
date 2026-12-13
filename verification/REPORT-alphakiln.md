# 组 2 复核报告 — alphakiln-1ruleAlgo「Nautilus 五市场回测」

复核对象：`verification/CLAIMS.md` 组 2，claims 2.1–2.13。
复核日期：2026-12-11/12。
工作目录：复核时用的是 share 树的只读副本，所有输出写本地 `/tmp/verify_alphakiln/`；该目录已于 2026-12-13 随迁移清空，日志与脚本现存在 `verification/evidence-alphakiln/` 与 `verification/claims/alphakiln/`。

## 复核方法

不采用会话叙述，也不把仓库里的 `results/` 当证据。每条数字来自我自己跑出来的产物：

1. **基线重跑**（claims 2.1–2.7）
   `python3 -m nautilus.backtest --out /tmp/verify_alphakiln/nautilus --jobs 5`（从 share 的仓库根目录运行，`ONE_BAR_LAKE_ROOT` 取默认 `parents[3]/data/datalake`）
   → `/tmp/verify_alphakiln/nautilus/{trades_*.csv,*.json,metrics.csv}`
2. **独立指标重算**：`/tmp/verify_alphakiln/recompute.py` 从逐笔 CSV 重算笔数、胜率、均笔、总净、日频权益回撤、Sharpe、Calmar、PF、每活跃日笔数、CSV 行数与 `equity_after` 末值不变量。**不 import 仓库的 `metrics()`**，避免用同一份代码证明自己。
3. **出场变体**（2.8）：`--exit-mode next_bar_close --out /tmp/verify_alphakiln/nautilus_nbc`
4. **滑点变体**（2.9）：`--slippage-ticks 1 --out /tmp/verify_alphakiln/nautilus_slip1`（`OneTickSlippageFillModel`）
5. **交叉核对**（2.10）：`python3 -m nautilus.crosscheck --results /tmp/verify_alphakiln/nautilus`（对我自己的产物），另做一次**故意篡改**的失败性测试。
6. **pandas 审计**（2.11–2.13）：`audit/one_bar_audit.py`、`audit/stop_reachability.py`、`audit/verify_sim.py`，`--cache` 指向复核时从 share 复制到 `/tmp/verify_alphakiln/cache` 的缓存副本（网络到 data.binance.vision / query1.finance.yahoo.com 在本机被封，全部命中缓存，无网络请求成功）。

原始命令与输出：`verification/evidence-alphakiln/`（逐条文件见下表「证据」列）。

## 逐条结论表

| # | 汇报的说法 | 我的实测 | 判定 | 证据 |
| --- | --- | --- | --- | --- |
| 2.1 | ES：3,540 笔，胜率 41.6%，均笔 -$1.73，总净 -$6,126，回撤 -$6,495，夏普 -1.02，卡玛 -0.12，PF 0.85 | 3,540 笔；胜率 41.5819%；均笔 -$1.7305；总净 -$6,126.10；max_dd -$6,494.80；Sharpe -1.0232；Calmar -0.1217；PF 0.8492 | **CONFIRMED** | `evidence/backtest_baseline.log`、`evidence/recompute_baseline.txt` |
| 2.2 | EMD：1,444 笔，53.3%，+$27.01，+$39,002，-2,307，夏普 2.76，卡玛 2.82，PF 1.62 | 1,444 笔；53.2548%；均笔 +$27.0097；总净 +$39,001.94；max_dd -$2,307.10；Sharpe 2.7614；Calmar 2.8191；PF 1.6241 | **CONFIRMED** | 同上 |
| 2.3 | YM：3,506 笔，49.2%，+$13.80，+$48,379，-10,074，夏普 1.02，卡玛 0.62，PF 1.18 | 3,506 笔；49.1728%；均笔 +$13.7988；总净 +$48,378.55；max_dd -$10,073.75；Sharpe 1.0208；Calmar 0.6199；PF 1.1802 | **CONFIRMED** | 同上 |
| 2.4 | QQQ：1,533 笔，53.9%，+$22.04，+$33,789，-2,261，夏普 2.65，卡玛 2.49，PF 1.60 | 1,533 笔；53.8813%；均笔 +$22.0409；总净 +$33,788.64；max_dd -$2,261.28；Sharpe 2.6518；Calmar 2.4918；PF 1.6009 | **CONFIRMED** | 同上 |
| 2.5 | SPY：1,554 笔，52.3%，+$17.02，+$26,452，-1,529，夏普 2.55，卡玛 2.89，PF 1.56 | 1,554 笔；52.3166%；均笔 +$17.0218；总净 +$26,451.83；max_dd -$1,528.85；Sharpe 2.5498；Calmar 2.8853；PF 1.5645 | **CONFIRMED** | 同上 |
| 2.6 | $1,000 止损诊断触发率只有 YM 有值 3.8%，其余四个为 0 | `stop_breach_rate`：ES 0.00000、EMD 0.00000、YM 0.03822、QQQ 0.00000、SPY 0.00000 | **CONFIRMED** | `evidence/recompute_baseline.txt` |
| 2.7 | 逐笔 CSV 行数 = 指标表笔数；equity_after 末值 = 总净 | 五个序列 `csv_rows == trades`（3540/1444/3506/1533/1554）；`equity_after` 末值与 `total_net` 逐分位相等（差 < 1e-6）：-6126.10 / +39001.94 / +48378.55 / +33788.64 / +26451.83。两个变体（nbc、slip1）同样成立 | **CONFIRMED** | `evidence/recompute_baseline.txt`、`evidence/recompute_variants.txt` |
| 2.8 | 下一根收盘出场变体总净：ES -3,891、EMD +43,112、YM +51,704、QQQ +54,984、SPY +40,172 | ES -3,891.00（3,484 笔）、EMD +43,111.95（1,349）、YM +51,703.50（3,437）、QQQ +54,984.02（1,435）、SPY +40,172.48（1,460） | **CONFIRMED** | `evidence/backtest_next_bar_close.log`、`evidence/recompute_variants.txt` |
| 2.9 | OneTickSlippageFillModel 给出偏离触发价 466 tick 的成交，均笔滑点 $23.33，全线巨亏 | ES：均笔滑点 **$23.3315**、滑点 **466.63 tick**；入场腿相对触发价的**均值**偏离 465.63 tick，最大单笔偏离 6,258 tick。全线巨亏：ES -88,719.55、EMD -101,118.44、YM -583,646.00、QQQ -104,825.89、SPY -88,095.94。**口径提示**：$23.33 / 466 tick 是 **ES 单序列**的均值；其余四个序列均笔滑点更大（EMD $97.04、YM $180.27、QQQ $90.42、SPY $73.71），"466 tick" 是均值不是某一笔的极值 | **CONFIRMED**（附口径说明） | `evidence/backtest_slip1.log`、`evidence/slippage_stats.txt`、`evidence/recompute_variants.txt` |
| 2.10 | 交叉核对五个序列全部 match，零笔不匹配 | 对我自己重跑的基线产物：ES/EMD/YM/QQQ/SPY 均 `status=match`，`mismatched_trades=0`（3540/1444/3506/1533/1554 笔，毛盈亏两侧完全相等）。**失败性测试**：把 ES 一笔 `entry_fill_price` 改错 +1.0 后重跑 → 报 `MISMATCH`、`mismatched_trades=1`，**但进程退出码仍为 0**。即该检查**不会响亮失败**，与 12-06 08:33 的更正一致（`AGENTS.md` 也把它列为已知缺口） | **CONFIRMED**（"全部 match"成立；"退出码会失败"不成立，是 12-06 的更正说法） | `evidence/crosscheck_stdout.log`、`evidence/crosscheck_mismatch_test.log` |
| 2.11 | 止损可达性：NQ 止损 50 点 vs 30m 中位振幅 73.25 点，振幅≥止损的 K 线占 76.6%；ES 0%；BTC 2.3%；YM 200/73.00/7.4%，ETH 1000/11.54/0%，SOL 1000/0.62/0% | NQ=F：stop 50 点，中位振幅 73.25 点，振幅≥止损占比 **0.765882 (76.6%)**；YM=F：200 / 73.00 / 0.073876 (7.4%)；ES=F：200 / 11.25 / 0；BTCUSDT：1000 / 195.68 / 0.022992 (2.3%)；ETHUSDT：1000 / 11.54 / 0；SOLUSDT：1000 / 0.624 / 0 | **CONFIRMED** | `evidence/stop_reachability.log` |
| 2.12 | 实测每活跃日 1.87–1.96 笔（每日上限 2 笔） | 六个加密+期货序列：BTC 1.8923、ETH 1.8826、SOL 1.9121、NQ=F 1.8696、ES=F 1.9130、YM=F 1.9583 → 区间 **1.87–1.96** ✓。每日上限 2 笔成立（`verify_sim` 对八个符号断言 `per_day.max() <= 2` 全过；Nautilus 侧 `max_entries_in_a_session=2`）。**范围提示**：Yahoo 60 天窗口的 QQQ 1.656、SPY 1.688 低于该区间，该说法只覆盖加密与期货六个序列 | **CONFIRMED**（附范围提示） | `evidence/audit_run.log`、`evidence/verify_sim.log`、`evidence/recompute_baseline.txt` |
| 2.13 | 加密样本每笔毛效应 5 至 11 个基点 | 逐笔毛收益 / 入场名义本金 ×1e4 的**均值**：BTC **5.49**、ETH **11.29**、SOL **9.32** → 区间 5.49–11.29，即 "5 至 11 个基点" | **CONFIRMED** | `evidence/crypto_bps.txt` |

## 汇总

- **CONFIRMED：13 / 13**（2.1–2.13 全部成立）。
- **MISMATCH：0**。
- **UNVERIFIABLE：0**。
- 其中 2.9、2.12 带口径/范围说明（$23.33 与 466 tick 是 ES 的均值；1.87–1.96 覆盖六个加密/期货序列，不含 Yahoo 60 天窗口的 QQQ/SPY）。

## 重要发现一：已提交的 `results/nautilus_slip1/` 权益产物是过期的（首类发现）

重跑 slip1 变体后，与 share 上已提交的 `results/nautilus_slip1/` 对比：

| 序列 | 已提交 total_net | 我的重跑 total_net | 差 | 相对差 | 逐笔 CSV |
| --- | --- | --- | --- | --- | --- |
| ES | -88,719.55 | -88,719.55 | 0 | 0 | 逐字节相同 |
| YM | -583,646.00 | -583,646.00 | 0 | 0 | 逐字节相同 |
| EMD | -101,147.03 | **-101,118.44** | +28.59 | +0.028% | 不同 |
| QQQ | -104,856.24 | **-104,825.89** | +30.35 | +0.029% | 不同 |
| SPY | -88,126.71 | **-88,095.94** | +30.77 | +0.035% | 不同 |

根因已定位：commit `801f5d1`（"regenerate the equity trade tables for the new price increment"）把权益 `price_increment` 从 `0.0001` 提到 `0.000001`，并重新生成了 `results/nautilus/` 与 `results/nautilus_next_bar_close/` 的三个权益逐笔表，**但漏掉了 `results/nautilus_slip1/`**。证据：已提交的 slip1 权益 CSV 里 `commission_ticks=200`（对应 1e-4 网格），而 `results/nautilus/`、`results/nautilus_next_bar_close/` 与我的重跑都是 `20000`（1e-6 网格）；重跑的权益成交价与已提交值系统性差 9.9e-05（恰好一个旧 tick）。

补充：该目录**内部自洽**（已提交 JSON 的 `total_net` 与其自身 CSV 求和完全相等），所以不是手改，是**用旧价格网格生成后被遗忘**的产物。

影响范围：仅权益三序列的 slip1 产物（总额 0.03% 量级）；ES/YM 未受影响。claim 2.9 引用的 466 tick / $23.33 是 ES 的数字，ES 逐字节相同，**因此 2.9 的判定不受此影响**。

同一提交对 `results/nautilus/` 与 `results/nautilus_next_bar_close/` 是正确的：我的重跑与已提交产物**逐字节相同**（5/5 序列，基线与 next_bar_close 两种模式）。

## 重要发现二：`crosscheck` 不响亮失败（与 12-06 的更正一致）

`nautilus/crosscheck.py` 只写 `status` 列，从不 `sys.exit`。实测：篡改一笔成交价后它打印 `MISMATCH`，进程**退出码仍为 0**。仓库 `AGENTS.md` 的 "Known gaps" 已列此项。因此"交叉核对能抓到不匹配"这一更早说法（见 12-06 08:33 更正表）确实不成立——它能**报告**不匹配，但不会让流水线失败。

## 两处口径差异（不是数字错，是约定不同）

1. **Calmar 的年数口径**。仓库 `metrics()` 用**准备后 K 线帧的首末时间**算年数；只从逐笔 CSV 重算时只能用首末**入场**时间，年数略短，Calmar 略大：
   - EMD：仓库口径 **2.8191**（汇报的 2.82）vs 入场时间口径 2.8271
   - QQQ：仓库口径 **2.4918**（汇报的 2.49）vs 2.4979
   - ES/YM/SPY 两种口径在两位小数上一致（-0.12 / 0.62 / 2.89）

   汇报值与仓库自身口径及已提交 `metrics.csv` 完全一致，故 2.1–2.5 判定 CONFIRMED。证据：`evidence/calmar_convention.{log,csv}`。

2. **滑点的"466 tick"是均值**。`slippage_ticks` 列均值为 466.63（ES），单笔最大偏离 6,258 tick；恰好等于 466.0 tick 的只有 1 笔（trade_id 2429）。汇报的 "$23.33 / 466 tick" 与 `slippage_ticks` 均值严格对应。

## 覆盖度与数据现实（不影响上述判定，但限定结论含义）

- 湖里**没有任何 CME 期货数据**（`manifest.json` 记为已知缺口）。ES→US500 指数 CFD、YM→US30 指数 CFD、EMD→MDY ETF，全部是**代理**。ES/YM 用 $5/点、EMD 用 100 股，美元盈亏不可与真实 ES/EMD/YM 合约直接比较。这是仓库自己写明的 caveat，会话里也如实报了。
- EMD/QQQ/SPY 只保留常规交易时段（`session_filter=rth`）。
- pandas 审计侧依赖 Yahoo 60 天窗口与 Binance 月线缓存；本机网络被封，全部命中缓存。我的重跑与已提交 `audit/results/` 完全一致（8 个逐笔 CSV 逐字节相同，96 行 metrics 最大差 2.8e-14），说明仓库审计产物可复现。
- 缓存缺 2026-11 加密月线（网络不通），已提交的 `coverage.csv` 同样止于 2026-10-31 —— 缺口一致，不是我的环境造成的偏差。

## 未做的事

- 未修改 share 上任何文件；未删除任何 session 目录。
- 未把 `results/` 里的数字当作证据（只用于事后交叉比对，并已按此报告差异）。
