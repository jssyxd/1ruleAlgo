# AlphaKiln 端到端操作员

`e2e.py` 是整条流水线的入口。它按顺序跑五个阶段，把每一步真实执行的命令、真实拿到的退出码和真实解析出的输出写进一个 AlphaKiln 形状的严格 JSON 信封。

```shell
python3 operator/e2e.py --series ES EMD YM QQQ SPY
```

产物是 `results/operator/e2e.json`。`marketdb/` 与 `harness/` 是可重建的派生产物，不入库。

## 阶段

| 阶段 | 做什么 | 失败时 |
| --- | --- | --- |
| `catalog` | 确认每个序列在湖里能解析成真实的 30 分钟 K 线，报行数、首尾时间与代理说明 | 记录真实错误后继续 |
| `govern` | 用真实的 harness 命令 `market-db init`、`import-bars`、`audit-bars` 把 K 线注册进 AlphaKiln MarketDB | 记为 `skipped` 并保留错误原文 |
| `causal` | 对 50 根突破因子跑 `verify-factor-causality`，拿因果门结论 | 没有可用 MarketDB 时 `skipped` |
| `backtest` | 调用 `python3 -m nautilus.backtest`，把每个序列的指标并入信封 | 记为失败并保留 stderr |
| `report` | 写 `results/operator/e2e.json` | 退出码非零 |

退出码沿用 harness 约定。0 成功，2 前置条件失败，3 执行失败，4 质量门失败。

## 当前实测结果

| 阶段 | ES | EMD | YM | QQQ | SPY |
| --- | --- | --- | --- | --- | --- |
| catalog | 成功 | 成功 | 成功 | 成功 | 成功 |
| govern | 跳过 | 成功 | 跳过 | 成功 | 成功 |
| causal | 跳过 | 成功 | 跳过 | 成功 | 成功 |
| backtest | 成功 | 成功 | 成功 | 成功 | 成功 |

ES 与 YM 被跳过，因为它们的代理是指数 CFD，湖里没有成交量，AlphaKiln 的 K 线契约要求成交量有限且非负。这两个市场的回测仍然由 Nautilus 完成，只是没有 AlphaKiln 的治理与因果门。

## 因子

`factors/breakout_50.py` 把突破信号表达成每根 K 线一个数，即收盘价在 50 根通道里的位置，通道上沿为 1，下沿为 0。它只读当前与更早 K 线的 `high`、`low`、`close`，因果性由 AlphaKiln 的因果门验证，而不是靠自述。

## 依赖

- 回测阶段用系统 `python3`，它装有 NautilusTrader。
- 治理与因果阶段用 `/tmp/ak-smoke/bin/python`，它装有 AlphaKiln 的依赖。可以用环境变量 `ALPHAKILN_PYTHON` 覆盖。
