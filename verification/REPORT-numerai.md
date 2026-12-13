# 组 1 复核报告：numerai-1ruleAlgo「产品回测」claims 1.1–1.22

复核日期 2026-12-12。复核方式：从 share 上的仓库代码与数据湖**独立重跑**，不引用会话里的过程叙述作为证据。

## 复核环境与方法

| 项 | 值 |
| --- | --- |
| 仓库副本 | `/home/da/verify_numerai/repo`（rsync 自 share，read-only 源，未改动 share） |
| 数据 | `research/numerai-1ruleAlgo/data/Dataset_NQ_1min_2022_2025.csv`（34,959 根 30m K 线）；数据湖 `data/datalake`（经 `ONE_BAR_LAKE_ROOT` 指向 share） |
| Python | 3.11.14，pandas / numpy / pyarrow / matplotlib 可用 |
| 机器 | 5 核，负载 6–9（运行期间有其它会话占用，计时类结论已标注） |
| 证据目录 | `verification/evidence-numerai/`（21 个日志），脚本 `verification/claims/numerai/` |

**关键前提：committed results 与重跑结果逐字节一致。** 重跑 `run_backtest.py`、`optimize_orders.py`、`macro_ablation.py`、`macro_hold.py`、`macro_stress.py` 后，新写的 8 个 JSON 与 share 上 committed 的 8 个 JSON 的 md5 全部相同（`evidence/21_consolidated.log` 末节）。所以本报告中从 `results/*.json` 读出的数字，同时也是「代码重跑得出的数字」，不是照抄 committed 文件。

命令与原始输出清单：

| 命令 | 日志 |
| --- | --- |
| `python3 run_backtest.py` | `evidence/01_run_backtest.log` |
| `python3 optimize_orders.py` | `evidence/02_optimize_orders.log` |
| `ONE_BAR_LAKE_ROOT=... python3 macro_ablation.py` | `evidence/03_macro_ablation.log` |
| `ONE_BAR_LAKE_ROOT=... python3 macro_hold.py` | `evidence/04_macro_hold.log` |
| `ONE_BAR_LAKE_ROOT=... python3 macro_stress.py` | `evidence/05_macro_stress.log` |
| `python3 verify_1_13_parity.py` | `evidence/06_1_13_parity.log`、`evidence/19_1_13_parity_rerun.log` |
| `python3 verify_1_13_timing.py` | `evidence/07_1_13_timing.log` |
| `python3 verify_1_13_engine_time.py` | `evidence/08_1_13_engine_time.log` |
| `python3 verify_ladder_and_fees.py` | `evidence/09_ladder_and_fees.log` |
| `python3 verify_1_6_limit_counterfactual.py` | `evidence/10_1_6_limit_counterfactual.log` |
| `python3 verify_1_6_price_only.py` | `evidence/11_1_6_price_only.log` |
| `python3 verify_1_6_walk_variant.py` | `evidence/12_1_6_walk_variant.log` |
| `python3 verify_1_6_liquidity_rule.py` | `evidence/13_1_6_liquidity_rule.log` |
| `python3 verify_1_17_stop.py` | `evidence/14_1_17_stop.log` |
| `python3 verify_1_5_fill_quality.py` | `evidence/15_1_5_fill_quality.log` |
| `python3 verify_1_6_session_patch.py` | `evidence/16_1_6_session_patch.log` |
| `python3 verify_1_6_period_exact.py` | `evidence/17_1_6_period_exact.log` |
| `python3 verify_1_13_load_time.py` | `evidence/18_1_13_load_time.log` |
| `python3 verify_1_13_profile.py` | `evidence/20_1_13_profile.log` |
| `python3 verify_consolidated.py` | `evidence/21_consolidated.log` |

## 逐条复核表

| # | 汇报的说法 | 复核实测 | 判定 | 证据 |
| --- | --- | --- | --- | --- |
| 1.1 | 基线：NQ 34,959 根 30m K 线，1,305 笔，毛利 **+$24,350**，均笔 **$18.66**，胜率 **49.5%**，最大回撤 **$20,215** | bars 34,959；trades 1,305（多 776 / 空 529）；net **+$24,350.00**；avg **$18.66**；win_rate **0.495**；max_dd **-$20,215**；worst -$1,000；bar audit `pass`；log violations 0 | **CONFIRMED** | 21_consolidated.log §1.1；01_run_backtest.log |
| 1.2 | 1 tick 滑点/边后均笔降到 **$6.10**；2 ticks 转负 | `slippage_1_tick` 1,306 笔 / net +$7,970 / avg **$6.10**；`slippage_2_tick` 1,306 笔 / net -$4,595 / avg **-$3.52**（负） | **CONFIRMED** | 21_consolidated.log §1.2/1.3；01_run_backtest.log |
| 1.3 | 30m adverse-first 变体：**1,316 笔 / -$265,615** | `no_path_adverse_first` 1,316 笔 / **-$265,615.00** / avg -$201.84 / win 0.3875，violations 0 | **CONFIRMED** | 21_consolidated.log §1.2/1.3 |
| 1.4 | Lighter Standard：市价出场 **+$7,970**、全限价 **+$2,495** | `venue_lighter_standard_market` 1,306 笔 / **+$7,970.00**；`venue_lighter_standard_all_limit` 1,301 笔 / **+$2,495.00** | **CONFIRMED** | 21_consolidated.log §1.4；01_run_backtest.log 尾表 |
| 1.5 | 入场阶梯：**1,301 笔 / -$412,949**；maker 876；第 1 档 394 次成交里 **306 次（78%）**按开盘价成交 | `entry_ladder_4_rungs` 1,301 笔 / **-$412,948.88**；maker **876** / taker 1,726；rung 填充 {0:899, 1:394, 2:8}。独立脚本从事件日志重算：第 1 档 394 次填充里 **306 次落在自己分钟的 open（77.7%）**，第 0 档 899 次里 542 次（60.3%） | **CONFIRMED** | 21_consolidated.log §1.5；15_1_5_fill_quality.log |
| 1.6 | 若第 1 档按自身限价计费，阶梯从 -$412,949 变 **-$488,537** | 见下方「1.6 专项」：按 12-05 当天引擎的规则复算得 **-$488,537.43**，与汇报一致。但同一改动在**今天**的代码上跑出 -$334,903（今日引擎把「未在 open 成交」的档位改判 maker，费率随之改变） | **CONFIRMED（口径为 12-05 当天引擎规则）**，另附口径警告 | 17_1_6_period_exact.log；13_1_6_liquidity_rule.log；12_1_6_walk_variant.log；11_1_6_price_only.log |
| 1.7 | 50 种挂单组合全亏，最好 **-$391,633**（1,279 笔，maker 1,097），最差 **-$548,776**（1,306 笔） | 50 行，**全部** net < 0；最好 `limit__ladder_bar_close__slip1` **-$391,632.51** / 1,279 笔 / maker **1,097**；最差 `stop__next_close__slip2` **-$548,776.49** / 1,306 笔 | **CONFIRMED** | 21_consolidated.log §1.7；02_optimize_orders.log |
| 1.8 | 零滑点零费率时毛结果已是 **-$4,160**（每笔 -$3.25）；加 1 tick 变 **-$11,215** | 独立重跑赢家的三种无费变体：0 tick **-$4,160.00** / avg **-$3.25**；1 tick **-$11,215.00** / avg -$8.77；2 tick -$18,630.00 / avg -$14.57 | **CONFIRMED** | 09_ladder_and_fees.log §4 |
| 1.9 | 手续费吃掉 **$380,418**，占亏损 **97%**；胜率从 **47.4%** 掉到 **21.3%** | 费差 = -$391,632.51 − (-$11,215.00) = **-$380,417.51**，占最终亏损 **97.1%**；胜率 1 tick 无费 **0.4652** → 有费 **0.2134**。**注意口径**：47.4% 是「零滑点零费」那一档的胜率（我测得 0.4738），不是 1-tick 无费档（0.4652）；汇报把 47.4% 与 21.3% 并列时省略了这一点 | **CONFIRMED（数值）**，附口径说明 | 09_ladder_and_fees.log §4 |
| 1.10 | 盈亏平衡全成本上限 **$9.33/边/张**，名义本金 **0.0023%**；赢家盈亏平衡 taker 费率 **-0.0171%** | 全新基线均笔 $18.66 → 半边 **$9.33**；实测平均名义 **$401,528.45** → **0.002323%**；赢家 break-even taker rate **-0.00017123 = -0.0171%** | **CONFIRMED** | 09_ladder_and_fees.log §4 |
| 1.11 | 费率模型会翻转排名：百分比费率下赢家 -$391,633、每张 $2.10 下 **+$3,670** | 百分比费率：`all_limit_pct` **-$391,632.51**（赢家）；每张 $2.10：`ladder_bar_close_per_contract` **+$3,669.80**，而 `all_limit_per_contract` -$16,586.80。排名确实翻转 | **CONFIRMED** | 21_consolidated.log §1.11 |
| 1.12 | 逐年每笔：2023 **-$2.06**、2024 **$43.88**、2025 **$15.07** | 2023 450 笔 avg **-$2.06**；2024 430 笔 avg **$43.88**；2025 425 笔 avg **$15.07** | **CONFIRMED** | 21_consolidated.log §1.12 |
| 1.13 | 宏观层与引擎逐笔一致：**1,316 笔 / -$265,615，差值 0**，12.7ms，比引擎快约 **630 倍** | 一致性：引擎 no-path adverse-first **1,316 笔 / -$265,615.00**；宏观层同 bars、同 $1,000 止损、同 multiplier 20 → **1,316 笔 / -$265,615.00**；**delta trades 0、delta net 0.00**。耗时：宏观层 median **12.9–14.1 ms**（3–5 次交替），与 12.7ms 一致。但 **630 倍无法复现**：引擎同批 bars 的 fold 实测 median **0.96–1.17 s**（30m bars）/ **2.0–2.5 s**（含 1 分钟 path），比值 **72–165×**。8 s 这个引擎基准在本机不成立；把 CSV 载入（18.4 s）计入引擎侧则得 1,288×，但宏观侧同样要载入这批 bars，比值不成立。**630× 依赖一个本机无法复现的引擎耗时** | **部分 CONFIRMED**：逐笔一致与 12.7ms CONFIRMED；**630× 为 MISMATCH**（实测 72–165×，取决于引擎侧口径；630× 只有在引擎耗时 8 s 时成立，而本机引擎 fold 是 1–2.5 s） | 06/19_1_13_parity*.log；07_1_13_timing.log；08_1_13_engine_time.log；18_1_13_load_time.log；20_1_13_profile.log |
| 1.14 | 零摩擦宏观 OOS Sharpe：NQ **2.319**、BTC **2.965**、ETH **2.578**、SOL **2.476**、BNB **2.360**、SPY **-0.865**、QQQ **-0.916** | raw 变体 OOS Sharpe：NQ **2.319**、BTCUSDT **2.965**、ETHUSDT **2.578**、SOLUSDT **2.476**、BNBUSDT **2.360**、SPY **-0.865**、QQQ **-0.916**（全部一致） | **CONFIRMED** | 21_consolidated.log §1.14 |
| 1.15 | 所有止损都毁掉边际：NQ 0.25% 止损 OOS **-7.426** | NQ `stop_fraction` OOS Sharpe **-7.426**（raw OOS +2.319） | **CONFIRMED** | 21_consolidated.log §1.14 |
| 1.16 | 持仓 1/2/3 根毛收益：NQ **3,958 / 1,386 / 2,394**；BTC **85,063 / 103,711 / 111,415** | NQ hold1 **3957.75** / hold2 **1385.50** / hold3 **2394.00**；BTCUSDT **85063.28 / 103710.76 / 111415.39** | **CONFIRMED** | 21_consolidated.log §1.16 |
| 1.17 | NQ 一根持仓不设止损赚 3,958 点，加 $1,000 止损亏 **265,615 点** | 不设止损（macro，multiplier 1）：**+3957.75 点**。加 $1,000 止损：宏观层用 multiplier 20（NQ 合约）时 **-$265,615.00**，即 **-13,280.75 点**（50 点止损 × 20）。**口径提示**：-265,615 是**美元**，不是点；等值点数是 -13,280.75。同一个 -265,615 也就是 1.3/1.13 那个数（引擎 no-path adverse-first 变体） | **CONFIRMED（数值）**，但「点」这个单位错：实测 -265,615 美元 = -13,280.75 点 | 14_1_17_stop.log |
| 1.18 | 恶劣对抗下夏普全负：NQ **-14.473**、MDY **-9.897**；基准留存率 NQ **0.696**、MDY **0.783** | venue 档：NQ base retention **0.696**、adverse Sharpe **-14.473**；MDY base retention **0.783**、adverse Sharpe **-9.897** | **CONFIRMED** | 21_consolidated.log §1.18 |
| 1.19 | 15 个标的全部 ABANDON | `macro_stress.json` 15 个标的 × 2 档（venue / lighter）= 30 个 verdict，**全部 ABANDON** | **CONFIRMED** | 21_consolidated.log §1.18 |
| 1.20 | 零费率+300ms 延迟：NQ 每笔延迟成本 **0.089 bps**、基准留存 **0.883**、恶劣对抗夏普 **-13.751** | `macro_hold.json` lighter 档 NQ：delay **0.0889 bps**（≈0.089）、retention **0.883**；`macro_stress.json` lighter 档 NQ adverse Sharpe **-13.751** | **CONFIRMED** | 21_consolidated.log §1.18；04_macro_hold.log |
| 1.21 | 挂单延迟变体：第 0 档在触价分钟挂单 → **1,305 笔 / -$313,195**；天真版开盘价成交 → **-$167,042** | 独立 monkeypatch 复算：变体 A（rung 0 在触价分钟、允许按开盘价成交）**1,302 笔 / -$167,042.31**；变体 B（rung 0 在触价分钟、只在档位价成交）**1,305 笔 / -$313,195.30** | **CONFIRMED** | 09_ladder_and_fees.log §3 |
| 1.22 | 阶梯第 0 档从下一分钟挂单 → 1,301 笔 / -$412,949 | shipped 阶梯（rung r 在 touch+1+r）1,301 笔 / **-$412,948.88** | **CONFIRMED** | 21_consolidated.log §1.5；09_ladder_and_fees.log §1 |

## 汇总

- **CONFIRMED：20 条**（1.1–1.12、1.14–1.16、1.18–1.22，其中 1.6、1.9、1.17 附口径说明）
- **MISMATCH：1 条**（1.13 的 **~630 倍**部分；同条的一致性与 12.7ms 部分 CONFIRMED）
- **UNVERIFIABLE：0 条**
- **无任何一条不可复核**。全部 22 条都能从 share 上的代码与数据湖独立重跑得出。

## 实质性发现（按重要性）

### 1. 1.13 的 ~630 倍加速不可复现（MISMATCH）

引擎与宏观层的**结果一致性是精确的**：1,316 笔、-$265,615.00、delta 0，两边都对。

**倍数不可复现。** 汇报用「宏观 12.7 ms vs 引擎 ~8 s」得出 630×。本机实测（同一批 bars、同一次运行交替计时）：

| 引擎侧口径 | 引擎耗时 | 宏观层 | 比值 |
| --- | --- | --- | --- |
| fold，30m bars（与宏观层同输入） | 0.96–1.17 s | 12.9–14.1 ms | **72–84×** |
| fold，含 1 分钟 path | 2.0–2.5 s | 12.9–14.1 ms | **156–165×** |
| fold + 载入 1 分钟 CSV | 19.5 s | 12.9 ms + 同样要载入 | 不构成比值 |

8 s 这个引擎基准在本机从未出现（cProfile 显示引擎的 34,959 次 `step()` 占 2.36 s，其余是 filter 与 calendar 判定）。宏观层 12.7 ms 本身复现良好（12.9–14.1 ms）。**630× 是把「引擎 8 s」当成了常数，而这个常数没有实测支撑**；按本机实测，比值落在 72–165× 区间。这不影响「宏观层逐笔复现引擎」这个结论，也不影响 100× 的门槛（两种口径都过），但 630× 作为对外数字不成立。

### 2. 1.6 的 -$488,537 只在 12-05 当天的引擎口径下成立

这是我做的唯一一处需要重建历史代码口径的复核。链条如下：

1. 汇报的 -$488,537 来自 12-05 00:53 那次测量（会话 `InterrogateAnchoring.jsonl` 第 97–99 行）：patch `X.limit_fill_raw` 使限价单总按自身限价成交。
2. 12-05 01:08 的那次编辑把流动性判定从 `_limit_liquidity(order_side, limit, open_)`（按是否在 open 处可成交判 taker）改成了 `Liquidity.TAKER if at_open else MAKER`。
3. 于是**同一个 patch 在两天不同的引擎上结果不同**：按 12-05 口径复算得 **-$488,537.43**（与汇报一致）；按今天代码跑得 **-$334,903.36**（`evidence/10`、`evidence/16`）。
4. 把口径拆细（`evidence/12`、`evidence/13`、`evidence/17`）：
   - 只改价、不改流动性判定、全部档位：**-$484,846.97**
   - 只改价、只改入场档：**-$479,252.61**
   - 只改价、只改入场第 1 档及以上：**-$415,628.30**
   - 12-05 全套口径（改价 + 当时的流动性规则）：**-$488,537.43**

**结论：数字本身没错，但它是「12-05 的引擎 + 一个会改费率分类的 patch」的联合产物，不是今天代码里某个可复现的开关。** 汇报里「若第 1 档按自身限价计费」这个描述也不精确：真正产生 -$488,537 的是**所有档位**按自身限价计费，而不是只有第 1 档。

### 3. committed results 与重跑结果逐字节一致（无过期或手改产物）

重跑 5 个 runner 后，新写出的 8 个 JSON 与 share 上 committed 的 8 个 JSON 的 md5 **全部相同**。这是本次复核里最干净的一条：**没有 stale 或手改的产物**，committed 的每一个数字都可由代码重生成。

### 4. 两处单位/口径措辞需修正

- **1.17**：「-265,615 点」应为「-265,615 美元 = -13,280.75 点」。这是因为 NQ multiplier 20，$1,000 止损 = 50 点 × 20 = $1,000。汇报把美元说成点。数值本身对。
- **1.9**：「胜率从 47.4% 掉到 21.3%」里的 47.4% 是**零滑点零费**那一档（实测 0.4738）；1-tick 无费档的胜率是 46.52%。汇报把两档并排写，容易被读成同一档的税前税后。

### 5. 1.21 的两个变体数字都复现，但变体顺序与汇报叙述相反

汇报叙述是「触价分钟挂单 → -$313,195；天真版开盘价成交 → -$167,042」。复算确认：**-$313,195** 对应「rung 0 在触价分钟、只在档位价成交」（1,305 笔），**-$167,042** 对应「rung 0 在触价分钟、允许按开盘价成交」（1,302 笔）。数字对，但两个变体的命名与汇报里的描述顺序在会话记录里是交叉的，复核时按语义而非按汇报顺序对应才不会错配。

## 未能独立复核的项

无。22 条全部可从 share 上的代码与数据湖重跑得出。
