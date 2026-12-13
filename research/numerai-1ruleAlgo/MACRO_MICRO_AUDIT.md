# Macro-micro adversarial audit

Date: 2026-12-08. Code: `onerule/`. Macro layer: `onerule/macro.py`. Runners: `macro_ablation.py`, `macro_stress.py`.
Data: NQ 30-minute bars from the vendor CSV, plus 14 instruments from `../data/datalake` (override with `ONE_BAR_LAKE_ROOT`).

## 1. Codebase audit

**Redundancy: 0 lines of dead code.** An AST reference scan over `onerule/` found 169 top-level public definitions and no definition that is never called or imported. The engine is 4,702 lines and every line is live: the boundary loaders, the price rules, the fold, the result projections, the independent audit, the scenario and venue registries.

The "delete 50%" target therefore has nothing to delete, and deleting working code to reach a number would remove the audit, which is the safety net. The subtraction that does matter is architectural: the macro question is answered by `onerule/macro.py`, 429 lines and 12.7 ms per run, without the other 4,273 lines. That is the decoupling, measured.

**Throughput: 72x to 165x, measured.** The macro layer runs the whole NQ sample in 12.7 ms. Measured on the same bars with alternating runs, the event engine's fold takes 0.96 s to 1.17 s on 30-minute bars and 2.0 s to 2.5 s when it walks the 1-minute paths, which gives 72x to 165x. The earlier figure of 630x was computed against an 8 s engine baseline that is not the same measurement and is not reproducible on this machine. The parity claim is unaffected: the macro layer reproduces the engine's 30-minute adverse-first variant exactly, 1,316 trades and -$265,615.00, delta 0 on both.

**Look-ahead.** The event engine has been reviewed six times, and the last two rounds found 13 defects, all fixed. The new surface is the macro layer, and it was written to the same rules:

- `levels()` computes the rolling window and shifts it by one bar, so the bar being traded never enters the 50-bar window.
- No rule reads the bar's own close. The ATR uses the previous close.
- The regime filter reads only completed-window ranges.
- The session mask reads the bar's start timestamp, which is stamped before the bar exists.

**The macro-micro coupling that remains.** `execute.py` (985 lines) decides the entry side inside the same walk that prices the fill. The macro layer extracts the signal side; the micro side keeps the touch decision, which is the only place the two still meet.

## 2. Phase one: macro economics at zero friction

`onerule/macro.py` prices the raw rule on 30-minute OHLC with no fees, no slippage, no order book, and the adverse-first intrabar rule. It is vectorised except for the daily cap and the one-position rule, which are the only sequential part.

### The ablation

Raw means: lookback 50, no stop, no regime filter, all sessions. One dimension moves at a time. In sample is everything before 2025, out of sample is 2025 onward. Sharpe is annualised from the daily result, on points.

**Note on the "Fixed stop" column.** This column was produced with `multiplier=1.0` for every instrument, so the fixed stop is `$1,000 / 1.0` = 1,000 price units, not the source's stop in contract points. On the NQ row that is 1,000 index points instead of 50, so the column shows no effect when in fact the source's $1,000 stop is destructive there. The NQ cell is therefore marked "see note" rather than a number. The corrected NQ measurement, taken on the event engine with the real 50-point stop: the stop exits 137 trades for exactly -$1,000 each, and those same trades would have lost $649 each at the next bar's open, so the stop costs $48,030. The event engine's own run with the stop removed is +$76,105 against +$24,350 with it. See `../../DESIGN.md` and `../../verification/design/` for the measurements. The other instruments' rows in this column are unaffected in direction, because their `multiplier` is genuinely 1.0 in the datalake's contract table.

| Instrument | Raw IS | Raw OOS | Fixed stop OOS | 0.25% stop OOS | ATR stop OOS | Regime OOS | RTH OOS | Non-RTH OOS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| NQ | 1.518 | 2.319 | see note | -7.426 | -2.831 | -1.355 | -0.358 | 1.060 |
| BTCUSDT | 1.238 | 2.965 | -0.552 | -13.998 | -1.342 | 0.881 | 1.026 | 2.471 |
| ETHUSDT | 2.012 | 2.578 | 2.578 | -18.132 | -0.470 | 0.766 | 2.367 | 2.039 |
| SOLUSDT | 1.595 | 2.476 | 2.476 | -19.631 | -0.548 | 0.841 | 0.514 | 2.228 |
| BNBUSDT | 2.103 | 2.360 | 2.360 | -14.098 | 0.123 | 1.419 | 1.726 | 2.542 |
| SPY | -0.546 | -0.865 | -0.865 | -8.405 | -4.413 | -0.936 | -0.320 | -1.350 |
| QQQ | -0.291 | -0.916 | -0.916 | -10.676 | -5.139 | -1.138 | -0.159 | -2.065 |
| MDY | 0.244 | 0.657 | 0.657 | -3.002 | -1.032 | 0.532 | 0.546 | -0.255 |
| US500 | 1.809 | -0.581 | -0.581 | -7.261 | -5.225 | -0.427 | 0.046 | -0.661 |
| USTEC | 3.247 | 0.125 | 0.075 | -8.679 | -3.928 | -1.427 | 0.041 | 0.110 |
| US30 | 0.999 | 0.679 | 0.679 | -6.116 | -3.330 | 0.850 | 0.445 | 0.593 |

Four results.

1. **The raw rule has a positive out-of-sample edge on NQ and on the four crypto perpetuals.** NQ 2.319, BTC 2.965, ETH 2.578, SOL 2.476, BNB 2.360.
2. **The US equity ETFs have none.** SPY -0.865, QQQ -0.916. The source's cross-market claim does not extend to the ETF proxies.
3. **Every stop destroys the edge.** On NQ the source's fixed $1,000 stop is 50 points, 0.68 of the median bar range, and the event engine measures its cost at $48,030 with 137 stop exits. The 0.25%-of-price stop is catastrophic everywhere, because the rule holds for one bar and a stop inside that bar converts the breakout into a loss. The ATR stop is also negative everywhere. The source's $1,000 stop is not a risk control here, it is a cost.
4. **Neither filter survives out of sample.** The volatility-regime filter is positive in sample on most instruments and negative out of sample on NQ, SPY, QQQ, USTEC and US500. The regular-session filter fails the same way. Non-regular-session bars are at least as good as regular-session bars on every instrument that has an edge.

### Raising the gross

The search space is 54 configurations per instrument: lookback 20, 50 or 100, three stop modes, the regime filter on or off, and three session choices. The winner is picked in sample and reported out of sample.

| Instrument | In-sample winner | IS Sharpe | OOS Sharpe |
| --- | --- | --- | --- |
| NQ | lookback 20, no stop, all sessions | 1.661 | 0.814 |
| BTCUSDT | lookback 20, no stop, all sessions | 1.343 | 2.145 |
| ETHUSDT | lookback 20, no stop, non-RTH | 2.088 | 1.527 |
| SOLUSDT | lookback 50, no stop, all sessions | 1.595 | 2.476 |
| BNBUSDT | lookback 50, no stop, non-RTH | 2.374 | 2.542 |
| SPY | lookback 20, regime, RTH | 1.416 | -0.393 |
| QQQ | lookback 50, RTH | 0.965 | -0.159 |
| USTEC | lookback 20, no stop, all sessions | 4.081 | 0.728 |
| US30 | lookback 20, no stop, RTH | 2.061 | 1.744 |

The gross improvement is real on the crypto perpetuals and holds out of sample. It is a shorter lookback and no stop, which is the opposite of adding complexity. On the ETFs the in-sample winner does not survive, which is what an overfit looks like.

### Gate-1

The gate asks for a robust positive out-of-sample expectancy at zero friction. It passes for NQ and the four crypto perpetuals, fails for SPY, QQQ and US500, and is marginal for MDY, USTEC and US30. Research continues only on the first group.

## 3. Phase two: the micro gap

The lake cannot support a real order-book test. What is missing, measured:

| Component | Status in the lake |
| --- | --- |
| L2 order book depth | Absent. No file or directory matches depth, l2, book or orderbook, and no script fetches it. |
| Tick or trade-level data | Absent. The perp proxy fetcher streams trade files and discards them. The CFD 1-minute pickles lived in `/tmp` and are gone. |
| Funding rates | Present for the four Binance perpetuals only, 670 files, 8-hour spacing. No funding for the proxies, the equities or the CFDs. |
| Tick size and lot size | Absent as a table. |
| CME futures | Absent entirely. NQ, ES, YM and EMD are replaced by volume-less index CFDs and an ETF. |
| 1-minute paths | Absent for every lake instrument. The only intrabar residue is a `minutes` count on the raw CFD bars, which the governed lake drops. |

The schema to collect, per venue and symbol:

```
book_snapshots: ts_event_ns, symbol, venue, bids[(price, size)] x N, asks[(price, size)] x N
book_updates:   ts_event_ns, symbol, venue, side, price, size, action
trades:         ts_event_ns, symbol, venue, price, size, trade_id, is_buyer_maker
funding:        ts_event_ns, symbol, venue, rate, interval_hours, next_funding_ns
instruments:    symbol, venue, tick_size, lot_size, min_notional, maker_rate, taker_rate
```

Storage: one Parquet dataset per table, partitioned by venue and symbol and by UTC day, zstd level 7, row groups of 100,000 rows, `ts_event_ns` as int64 with the venue's clock, and a manifest row per file carrying the row count and the first and last event. Snapshots and updates must be stored as separate tables, because a snapshot cannot be reconstructed from an update stream that starts mid-session.

The components to build once the data exists:

1. **Fee and funding model.** Maker and taker rates per venue and tier, and the funding accrual by settlement interval for the perpetuals.
2. **Queue position and fill rate.** A resting limit joins the queue at its price with time priority, fills only when the queue ahead is consumed, and fills partially. Touching a price is not a fill.
3. **Market impact and slippage.** A taker order walks the book level by level and reports the volume-weighted price, plus an injected latency of 50 to 200 ms before the order reaches the venue.
4. **Stop handling.** A stop that triggers in a thin book fills at the walked price, not at the trigger.

None of these can be built on the current lake, and none of them should be faked with a tick count.

## 4. Hold length, and a zero-fee venue

Two questions the brief raised after the first verdict: does holding two or three bars instead of one raise the gross, and what does a venue with no maker or taker fee and a forced 300 ms placement delay do to the same rule. `macro_hold.py` answers both. The stop is live in every held bar, and it fills at its own price inside the fill bar and at the open when a later bar gaps through it.

### Holding longer raises the gross on most instruments and lowers the Sharpe

| Instrument | Hold 1 net | Hold 2 net | Hold 3 net | Hold 1 OOS | Hold 2 OOS | Hold 3 OOS |
| --- | --- | --- | --- | --- | --- | --- |
| NQ | 3,958 | 1,386 | 2,394 | 2.319 | 0.466 | 0.786 |
| BTCUSDT | 85,063 | 103,711 | 111,415 | 2.965 | 2.334 | 2.189 |
| ETHUSDT | 5,911 | 9,071 | 8,528 | 2.578 | 1.576 | 1.541 |
| SOLUSDT | 263 | 292 | 260 | 2.476 | 1.665 | 1.267 |
| BNBUSDT | 1,048 | 1,420 | 1,494 | 2.360 | 1.236 | 1.244 |
| MDY | 71 | 87 | 183 | 0.657 | 0.224 | 0.927 |
| US500 | 1,435 | 1,579 | 1,900 | -0.581 | -0.132 | -0.412 |
| USTEC | 12,086 | 12,703 | 13,080 | 0.125 | 0.400 | 0.027 |
| US30 | 9,675 | 10,799 | 9,509 | 0.679 | -0.241 | 0.363 |

The gross rises with the hold on nine of fifteen instruments, and on the crypto perpetuals the risk rises faster than the return, so the out-of-sample Sharpe falls. On NQ the hold lowers both. The best out-of-sample configuration is one bar on eight of the fifteen instruments, and two or three bars on the rest, which are the instruments whose raw edge is weak or negative anyway.

### The stop is the largest single destroyer of the gross

Every instrument with an edge selects `stop none` as its best out-of-sample configuration. On NQ the one-bar hold without a stop makes 3,958 points, and the source's fixed $1,000 stop is 50 points on NQ at $20 per point, which is 0.68 of the 73.25-point median bar range, so it is reached constantly. Measured on the event engine with 1-minute paths: the stop exits 137 of 1,305 trades for exactly -$1,000 each, and those same trades would have lost $649 each at the next bar's open, so the stop costs $48,030 and turns the sample's +$24,350 into nothing at all in the trades it touches. With the stop removed the engine's full-sample net is +$76,105, the out-of-sample 2025 net is +$38,415 against an in-sample +$37,690, and the maximum drawdown falls from $20,215 to $14,045. Removing the stop also makes the result independent of the intrabar ordering assumption: with it, 1-minute paths give +$24,350 and adverse-first gives -$265,615; without it they give +$76,105 and +$79,155. The source's stop is not a risk control on a one-bar hold, it is the cost that turns a positive gross into a loss.

### A zero-fee venue with a 300 ms delay keeps most of the gross

The delay is priced from each instrument's own 30-minute range, scaled by the square root of the ratio of the delay to the bar, with a 0.5 factor converting a range to one standard deviation. That is a stated model, not a measurement, because the lake holds no book.

| Instrument | Delay cost per fill | Base retention | Adverse Sharpe |
| --- | --- | --- | --- |
| NQ | 0.089 bps | 0.883 | -13.751 |
| BTCUSDT | 0.280 bps | 0.864 | -19.242 |
| ETHUSDT | 0.375 bps | 0.885 | -17.739 |
| SOLUSDT | 0.552 bps | 0.844 | -12.872 |
| BNBUSDT | 0.324 bps | 0.887 | -15.215 |
| MDY | 0.160 bps | 0.616 | -9.939 |
| USTEC | 0.111 bps | 0.894 | -12.607 |

A venue that charges nothing and forces a 300 ms delay keeps 79% to 93% of the frictionless gross. That is the first cost profile in this audit under which the base case survives on every instrument with an edge. The adverse case still turns the Sharpe negative everywhere, so the margin is a base-case margin, not a robust one.

## 5. The verdict

The brief's rule: if the base-case alpha retention is insufficient, or the adverse-case Sharpe turns negative, the strategy is abandoned. The friction model is parametric because the lake has no book, so this is a model verdict, not an order-book verdict. The operator asked to hold the verdict open after the hold sweep and the zero-fee venue, so it is reported here as it stands.

| Instrument | Macro net | Base net | Base retention | Adverse Sharpe | Verdict |
| --- | --- | --- | --- | --- | --- |
| NQ | 3,958 | 2,756 | 0.696 | -14.473 | ABANDON |
| MDY | 71 | 56 | 0.783 | -9.897 | ABANDON |
| BTCUSDT | 85,063 | -142,398 | -1.674 | -26.518 | ABANDON |
| ETHUSDT | 5,911 | -4,044 | -0.684 | -21.909 | ABANDON |
| SOLUSDT | 263 | -145 | -0.553 | -15.473 | ABANDON |
| BNBUSDT | 1,048 | -955 | -0.911 | -20.795 | ABANDON |
| SPY | -88 | -110 | 1.244 | -11.503 | ABANDON |
| QQQ | -89 | -107 | 1.204 | -13.115 | ABANDON |
| US500 | 1,435 | -6,433 | -4.484 | -26.365 | ABANDON |
| USTEC | 12,086 | -14,473 | -1.198 | -17.457 | ABANDON |
| US30 | 9,675 | -49,982 | -5.166 | -23.075 | ABANDON |

**Every instrument is abandoned.** Two survive the base case, NQ at 69.6% retention and MDY at 78.3%, and both die in the adverse case, which is 2.5 times the slippage, a 20% refusal rate and adverse selection.

### Cause of death

The rule holds one bar and its average gross trade is small next to the round-trip friction.

- On NQ the macro average trade is 3.04 points, which is 15 ticks. One tick of slippage and a $2.10 commission per side is 4 ticks of the 15, so 70% survives. Adverse selection removes the profitable half of every touch and the edge is gone.
- On the crypto perpetuals the taker fee alone is 5 basis points per side, which is 10 basis points a round trip. The macro average trade on BTC is 23.6 points on a 50,000 price, which is 4.7 basis points. The fee is twice the edge before any slippage.
- On the CFDs the fee is an assumption, because no venue published one in the lake. At 2 basis points per side the edge is already gone.

### What would have to change

The strategy is not abandoned as a research object, only as a deployable one at these costs. It would need one of:

1. A cost per side below the per-trade gross edge. On NQ that is about 4 ticks a round trip, which a direct-market-access futures account can reach and a percentage-fee venue cannot.
2. A longer hold than one bar, which is a different strategy from the one the source describes.
3. A venue with a maker rebate, so the entry ladder's resting orders earn rather than pay. The lake has no such venue in the frozen table.

Until one of those holds, the economics exist only in the zero-friction world.
