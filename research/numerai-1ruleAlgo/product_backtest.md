# Product backtest: one rule, one bar on NQ

Date: 2026-12-06. Data: 34,959 thirty-minute NQ bars from 2022-12-27 to 2025-12-11, one contract, 1-minute paths inside each bar.
Costs: maker 0.02% and taker 0.05% of notional, 1 or 2 ticks of slippage per taker fill, none for a maker fill.
Engine: `onerule/`. Search: `optimize_orders.py`. Full research record: `experiment.md`.

## Decision

**Do not ship at these fees.** All 50 pre-registered order placements lose money. The best one loses $391,633 on one contract over three years, and its own gross result is already negative before a single cent of fee or slippage.

The fee schedule, not the order placement, is the binding constraint. 0.05% of NQ notional is about $200 per side. The strategy's gross average trade is $18.66. The fee is 21 times the edge.

## The recommendation

If the cost per side can be brought under about $9 per contract, ship the **stop entry with the exit ladder at the fill bar's close**. That placement has the best gross result of everything tested.

At the requested percentage fees, the placement that loses least is the **resting entry limit at the level with the exit ladder at the fill bar's close**. It wins because it trades the least notional, not because it has an edge.

## What was searched

Five entry shapes times five exit shapes times two slippage levels, 50 combinations, all fixed before the run. The winner is chosen on 2023 and 2024 and checked on 2025, so no placement is judged on the window it was picked from.

| Entry shape | Exit shape |
| --- | --- |
| stop at the level | market at the next open |
| resting limit at the level | market at the next close |
| resting limit one tick better | limit ladder at the entry price |
| four-rung entry ladder | limit ladder at the fill bar's close |
| four-rung entry ladder, one tick better | limit ladder at the successor's open |

## Results under the requested fees

| Placement | 2023+2024 net $ | 2025 holdout net $ | Full net $ | Trades | Win rate | Maker fills | Taker fills |
| --- | --- | --- | --- | --- | --- | --- | --- |
| limit entry, exit ladder at the bar close, 1 tick | -250,234 | -141,399 | -391,633 | 1,279 | 21.3% | 1,097 | 1,461 |
| limit entry one tick better, same exit, 1 tick | -250,496 | -144,660 | -395,156 | 1,279 | 21.1% | 1,105 | 1,453 |
| limit entry, same exit, 2 ticks | -255,149 | -143,899 | -399,047 | 1,279 | 20.9% | 1,097 | 1,461 |
| four-rung entry ladder, same exit, 1 tick | -268,978 | -143,971 | -412,949 | 1,301 | 19.8% | 876 | 1,726 |
| limit entry, exit ladder at the entry price, 1 tick | -269,758 | -153,429 | -423,186 | 1,279 | 18.6% | 855 | 1,703 |
| stop entry, market exit at the next open, 1 tick | -322,349 | -194,102 | -516,451 | 1,306 | 17.6% | 0 | 2,612 |
| stop entry, market exit at the next close, 2 ticks | -338,025 | -210,751 | -548,776 | 1,306 | 23.1% | 0 | 2,612 |

The winner is also the best placement on the 2025 holdout, so the ranking is not an artifact of the choice window. The spread between the best and the worst placement is $157,144, which is the whole value of getting the order placement right. It does not change the sign.

## Why the winner still loses

Decomposing the winning placement, one contract, full sample:

| Stage | Net $ | Average per trade | Win rate |
| --- | --- | --- | --- |
| no slippage, no fees | -4,160 | -3.25 | 47.4% |
| 1 tick of taker slippage, no fees | -11,215 | -8.77 | 46.5% |
| 2 ticks of taker slippage, no fees | -18,630 | -14.57 | 45.8% |
| 1 tick, maker 0.02% and taker 0.05% | -391,633 | -306.20 | 21.3% |

The gross is negative before any cost. The fees then take $380,418, which is 97% of the loss. The win rate is 47.4% at zero cost, 46.5% after one tick of slippage, and 21.3% once the fees are in, so the fees are what move it and the slippage barely touches it: a $300 round-trip fee exceeds most winning trades, while one tick does not.

For comparison, the published baseline shape, a stop entry with a market exit, has a positive gross of $24,350 at zero slippage and $7,970 at one tick. It loses more than the winner only because it pays taker on every fill.

## The break-even

The strategy's own gross edge is $18.66 per trade on the baseline shape. A round trip is two fills, so the all-in cost that eats the whole edge is **$9.33 per side per contract**, which on a $400,000 notional is 0.0023%. The requested taker rate of 0.05% is 21 times that.

For the winning placement the break-even taker rate is negative, -0.0171% of notional, so no taker fee makes it profitable while the maker fee stays at 0.02%.

## The ranking flips with the fee model

| Placement | Percentage fees | $2.10 per side |
| --- | --- | --- |
| limit entry, exit ladder at the bar close | **-391,633** | -16,587 |
| stop entry, exit ladder at the bar close | -463,018 | **+3,670** |
| stop entry, market exit at the next open | -516,451 | +2,485 |

The $2.10 per side is an unverified placeholder for a futures commission, not a broker quote. Under a percentage fee the placement that trades the least notional wins. Under a per-contract fee the placement with the best gross wins. Any decision about order placement is meaningless until the real cost per side is known.

## Risks and gates

1. **The cost per side is unverified.** Every number here is conditional on it. Get a written all-in cost from the broker, including exchange and clearing fees, before acting on any row.
2. **The data is a back-adjusted continuous series with no contract identifier.** The roll ledger is declared, not audited, and the levels are not tradeable prices. Per-contract bars with a contract column would fix both.
3. **The within-minute assumption is still an assumption.** Fills are resolved from 1-minute bars with the adverse event first inside a minute. Tick data would replace it.
4. **The sample is one instrument over three years.** The source's cross-market claim is the main evidence for a real edge and it is untested here.
5. **The result is not stable across years.** 2023 averages -$2.06 per trade on the baseline, 2024 averages $43.88, 2025 averages $15.07. A single good year is not an edge.

## Artifacts

```bash
python3 optimize_orders.py     # the 50-combination search, writes results/optimization.json
python3 run_backtest.py        # the full matrix and the venue rows
python3 -m pytest tests -q     # 74 tests
```

`results/optimization.json` holds every combination with its per-window result, its maker and taker fill counts and its break-even taker rate. `results/matrix.json` holds the 21 execution scenarios, the 5 assumption variants and the 40 venue rows. `results/matrix_venue.png` plots the venue matrix.
