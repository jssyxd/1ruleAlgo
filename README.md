# 1ruleAlgo

One Rule, One Bar 突破策略的规格、独立审计与可复跑的回测工具。

规则来自 Breakout Trading Academy 的公开文章与 @onlybreakouts 的 X 帖子。本仓库不包含原策略的代码或数据，只包含对它的独立检验。

## 内容

| 路径 | 说明 |
| --- | --- |
| `strategy/one_rule_one_bar.md` | 策略规格。原文规则、本项目对未定义项的取值、参数表、各市场止损换算、数据要求、已知风险 |
| `audit/one_bar_audit.py` | 回测主程序。规则实现加敏感性变体 |
| `audit/verify_sim.py` | 从原始 K 线重新推导每笔成交并断言一致 |
| `audit/published_numbers.py` | 公开数字的算术检验 |
| `audit/side_breakdown.py` | 多空拆分与市场漂移对照 |
| `audit/stop_reachability.py` | 止损距离与 K 线振幅的关系 |
| `audit/results/` | 指标、覆盖度、逐笔成交、假设清单 |
| `nautilus/` | NautilusTrader 版的策略文件、回测运行器、语义校验与独立交叉核对 |
| `nautilus/okx_*.py` | OKX QQQ-USDT-SWAP 仿真：报价流、深度成交模型、策略、运行器、独立校验、报告 |
| `nautilus/okx_data/` | OKX 公开接口快照：合约规格、费率、保证金档、盘口深度、资金费、30m K 线 |
| `operator/` | AlphaKiln 端到端操作员，驱动数据治理、因果门、回测与报告 |
| `results/nautilus/` | 五个市场的回测指标与逐笔成交 |
| `results/okx/` | OKX 仿真的变体指标、逐笔成交与 `REPORT.md` |
| `results/operator/e2e.json` | 操作员一次完整运行的信封 |
| `对话.html` | 本项目全部会话的汇总记录 |
| `vendor/alphakiln/` | 上游 AlphaKiln v0.3.1 的源码快照，见"上游快照"一节 |

## 重跑

需要 Python 3.11 或 3.12，以及 pandas 和 numpy。

```shell
python3 audit/one_bar_audit.py --out audit/results --cache audit/cache
python3 audit/verify_sim.py
python3 audit/published_numbers.py
python3 audit/side_breakdown.py
python3 audit/stop_reachability.py
```

数据从 Binance Vision 与 Yahoo Finance 免费下载到 `audit/cache/`，该目录不入库。Binance 月线在当月结束后才有，脚本会跳过缺失月份并打印。

NautilusTrader 回测用系统 `python3`，它装有 NautilusTrader 1.221.0。

```shell
python3 -m nautilus.verify_semantics
python3 -m nautilus.backtest --out results/nautilus --jobs 5
python3 -m nautilus.crosscheck --series ES EMD YM QQQ SPY
python3 operator/e2e.py --series ES EMD YM QQQ SPY
```

OKX 仿真用 datalake 的 30m QQQUSDT 作价格路径，用 OKX 公开数据校准合约、费率、保证金、盘口与资金费。

```shell
python3 -m nautilus.okx_fetch                     # 可选：刷新 nautilus/okx_data/
python3 -m nautilus.okx_backtest --out results/okx
python3 -m nautilus.okx_verify --out results/okx
python3 -m nautilus.okx_report --out results/okx
```

回测数据来自本仓库同级的 `../data/datalake/03_governed_lake/v2_parquet_lake`，路径写在 `nautilus/series.py`，也可用环境变量 `ONE_BAR_LAKE_ROOT` 覆盖。交叉核对用独立的 pandas 模型逐笔比对引擎成交，五个序列全部一致。注意 `nautilus/crosscheck.py` 只写 `status` 列，不做非零退出：它能报告不匹配，但不会让流水线失败，篡改一笔成交价后它打印 `MISMATCH` 而退出码仍是 0。这是 `AGENTS.md` 里已登记的已知缺口。

已提交的 `results/nautilus_slip1/` 权益产物是过期的：提交 `801f5d1` 把权益 `price_increment` 从 `0.0001` 提到 `0.000001` 时，重新生成了 `results/nautilus/` 与 `results/nautilus_next_bar_close/`，漏掉了 `results/nautilus_slip1/`。该目录的权益 CSV 里 `commission_ticks=200`（旧网格），其余目录都是 `20000`。重跑 slip1 变体后，EMD +$28.59、QQQ +$30.35、SPY +$30.77（约 0.03%），ES 与 YM 逐字节相同。

## 结论摘要

- 规则在加密样本里有真实但很小的毛效应，每笔 5 至 11 个基点，低于现货往返成本。
- NQ 的结果被一个未写明的 K 线内止损规则主导，同一批成交在两种假设下符号相反。
- 公开证据没有期间、笔数与成本口径，标题数字来自样本内优化。
- 同一条 X 线程里有 2026 年单合约亏损约 $15,000、回撤接近 $40,000 的独立报告。

完整论证见 `对话.html` 与 `strategy/one_rule_one_bar.md`。

## 上游快照

`vendor/alphakiln/` 是 AlphaKiln 的源码快照，取自 `github.com/GSX-Eis/alphakiln`，提交 `224a3f17dcb191e19414d1d6f7803284646f4252`，版本 0.3.1，共 850 个文件。

- 版权归其作者所有，按 Apache License 2.0 授权。`vendor/alphakiln/LICENSE` 与 `vendor/alphakiln/NOTICE` 原样保留。
- 快照不带 git 历史。要跟上游更新，删除该目录后重新克隆，或在该目录里执行 `git init` 并添加上游远端。
- 本项目自己的改动都在 `strategy/`、`audit/` 与根目录文件里，没有改动快照内容。

## 依赖与归属

- 回测工具只用 pandas 与 numpy。
- 规则文本的版权归 Breakout Trading Academy 所有，这里只引用其公开描述用于审计。
- 保证金数字来自 futuresspecs.com 对 CME 数据的引用，属二手来源。

## 安全

`githubToken.md` 与任何令牌文件都不入库，见 `.gitignore`。令牌一旦出现在聊天记录或明文文件里，用完应当轮换。
