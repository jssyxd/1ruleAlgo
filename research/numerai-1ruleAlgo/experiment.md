# One rule, one bar on NQ 30-minute bars

Date: 2026-12-04. Author: this session. Engine: `onerule/`, runner `run_backtest.py`.

## Abstract

The Breakout Trading Academy "one rule, one bar" strategy was implemented as a causal backtest and run on 34,959 thirty-minute NQ bars from 2022-12-27 to 2025-12-11. Before costs it makes $24,350 on one contract over 1,305 trades, an average of $18.66 per trade, with a 49.5% win rate and a $20,215 maximum drawdown. One tick of slippage per side cuts the average to $6.10, and two ticks turn it negative. The result is dominated by one unobservable assumption: the order of events inside a 30-minute bar. Resolving that order from the 1-minute bars inside each 30-minute bar gives +$24,350. Resolving it from 30-minute open, high and low with the adverse-first rule gives -$265,615. The source specifies no intrabar rule, so its headline numbers cannot be reproduced or refuted without one.

The strategy is now frozen in `strategy/one_rule_one_bar.json` and the execution assumptions in `strategy/execution_scenarios.json`, both fingerprinted into every result. A 16-scenario execution matrix was run on top of the same data. Under the requested fee schedule, maker 0.02% and taker 0.05% of notional, every scenario loses between $391,632 and $536,581, because 0.05% of NQ notional is about $200 per side and the strategy's gross average trade is $18.66. Under a futures-shaped commission of $2.10 per side, the best scenario makes $3,670 and the worst loses $17,620, which is noise around zero. Limit orders fill often, 83.9% for the entry and 96.2% for the first exit rung, but most of those fills happen at a better open and therefore pay taker, so the maker share is only 38% to 51%.

A 20-venue matrix was then run against the published fee and latency rules of the main centralised and decentralised venues, read from each venue's own pages on 2026-12-05 and frozen in `strategy/venues.json`. Only the zero-fee venues keep the strategy's own gross edge: Lighter's Standard account ends at +$2,495 with the all-limit shape and +$7,970 with a market exit, which is the $24,350 gross result minus one tick of slippage per taker fill. Every venue that charges anything turns it negative, and the spot schedules, at 0.1% to 0.9% of a $400,000 notional per side, lose between $1.0m and $9.4m. The published 140 to 300 ms delays change nothing on this sample: the same row with its delays zeroed produces the same trades and the same dollars.

Five more approaches were run as data, not as code branches: one long and one short per trade date, an entry limit one tick better than the level, the regular session only, a 50-bar range above the median of the last 200, and the four-rung entry ladder the request specifies. None of them raises the average trade. The filters cut 281 to 534 trades and the average gets worse; the entry ladder fills 69% of its entries at the level as a resting limit, but 60% of those fill at the next minute's open, where the limit was marketable and paid taker.

## Hypothesis

The source claims a positive average trade on E-mini NASDAQ, about $41 historically and about $100 in the last two years, from a single rule: buy a stop at the highest high of the last 50 bars, sell a stop at the lowest low, exit at the next bar's open, $1,000 stop, at most 2 entries per day. The hypothesis under test is that this rule reproduces a positive average trade on independent data with no parameter changes.

## Method

**Data.** `tgtanalytics/nq-futures-1min-bar-2022-2025` from Kaggle, licence CC0-1.0. It holds 1,048,575 one-minute bars from 2022-12-26 18:01 ET to 2025-12-11 20:52 ET. Timestamps are bar ends in US Eastern time, which the data confirms: the last bar before the maintenance break is labelled 17:00 ET and the first bar of a session is labelled 18:01 ET. Bars were aggregated into 30-minute bars labelled at their end, giving 34,959 bars over 766 CME trade dates.

**Data integrity.** Four findings, all measured in this session.

- The series is a difference-adjusted continuous contract, not a traded price. Against Yahoo `NQ=F` daily closes the offset is +2,658 points in December 2022 and +242 points in November 2025, and the steps land on expiry Fridays. Point distances are preserved, so the 50-point stop needs no rescaling, but absolute levels are not tradeable prices.
- The file carries no contract identifier, so a roll ledger cannot be evidenced. `results/roll_ledger.json` reports `insufficient-evidence`. The engine uses the 12 scheduled CME roll dates as segment boundaries and restarts the 50-bar warm-up at each one, which removed 600 bars of entries.
- 148 bars hold fewer than 30 one-minute bars, the smallest 3 minutes. They are kept and counted.
- One hole of 660 minutes sits inside the 2025-11-28 trade date. The intraday auditor cannot see it because it groups by session label, so `intra_trade_date_gaps` checks at trade-date level. The final trade date, 2025-12-12, is truncated by the file ending and is dropped.

**Calendar.** A bar belongs to the trade date of its start in exchange time, where 17:00 CT rolls to the next date. The engine's session close is the regular 16:00 CT clock value, never a number read from the file, so "no entry in the last bar of a session" cannot depend on a bar that has not happened yet. A session that closes early, on a holiday, is not modelled: an entry in its last bar is allowed and exits at that bar's close when the next bar belongs to a later trade date, which is the source's session-close safety net. The 32 sessions that closed before 16:00 CT are listed in `results/summary.json` so each can be checked against the exchange calendar.

**Engine.** `step(state, bar)` takes one bar and no series. Levels come from the 50 completed bars of the current segment and are read before the bar is pushed into the window. Entry is a stop order, filled at the level or at the bar's open when the open is already beyond it. Exit is at the open of the bar after the fill bar. The stop is $1,000 converted to 50 NQ points at the fill. At most 2 entries per trade date, one position at a time, no entry in the final bar of a session, and no entry in a bar that closed a position. The intrabar order comes from the 1-minute path of each bar; inside a single minute the adverse event is assumed first.

**Pre-registration.** Windows are the full sample and the three calendar years, fixed before the first run. No parameter sweep was run, so no parameter was chosen after seeing a result. Costs are reported gross, then at 1 and 2 ticks of slippage per side with zero commission.

**Verification.** 74 tests pass. Truncating the bar stream does not change any earlier event, including across a session boundary, and rewriting every later bar to absurd values changes nothing before the rewrite point. The event log re-derives the hard rules and reports no violation in any of the 21 scenarios, the 5 assumption variants or the 40 venue rows. The auditor keeps its own copy of every filter predicate and of the entry ladder's rung prices, so a filter the engine applied wrongly would still show up. The intraday auditor reports `pass` on the 30-minute frame, and the runner refuses a report whose row count does not match the frame it wrote, because both auditor scripts fall back to their demo rows on bad input.

**Independent cross-checks.** The fill probabilities were estimated from the data before the execution layer existed, by walking the 1-minute paths directly. Those estimates were 82.8% for the entry limit, 65.6% for the ladder's first rung at the entry price, 96.2% at the fill bar's close and 100% at the successor's open. The implementation reports 83.9%, 65.2%, 96.2% and 100%. The degenerate ladder at the successor's open reproduces the market-at-open baseline to the cent. The entry ladder's rung mix was recomputed the same way, from the baseline touches and the raw 1-minute paths with no engine code: 883 fills at the level, 381 one tick worse, 8 two ticks worse, 33 expiries. The engine reports 899, 394, 8 and 34, which is the same shape on a slightly different trade set.

**Independent review.** An adversarial review of the engine, run after the first results, proved three defects, all fixed before this report was finalised.

- The log audit crashed on the session-close exit it exists to check, because it read a close from a type that carries only open, high and low. The fill event now carries its bar's close, and a test covers the exit with the audit.
- A halted run reported the full sample. The summary now carries `halted` and `halted_at`, and counts only the bars the fold processed.
- Exit counts ignored the sample window, so a one-year summary showed the full-run counts. They are filtered now.

A second review of the execution design proved four more, also fixed.

- The log audit imported the engine's own price rule, so the rule audited itself clean. The audit now carries its own arithmetic.
- The exit walk tested the stop for only three minutes, which broke the full-bar hold. Every policy now walks every minute it holds a position.
- The exit resolution had no policy branch, so a market-at-open exit could fall through to the ladder. Each policy now resolves on its own.
- A ladder rung that filled at its minute's open was still preempted by the stop, although the fill at the open precedes the minute's range. A marketable rung now precedes the stop, and a rung the price has to travel to still loses to it.

A third review, of the finished code, proved eight more. All are fixed.

- The runner never read the frozen strategy file, so no strategy fingerprint reached a result. It now loads `strategy/one_rule_one_bar.json` and writes its fingerprint beside the scenario fingerprint.
- With the entry-in-exit-bar flag on, an entry could fill before the exit it shared a bar with, which is two positions at once. The entry now starts from the minute after the exit, and the audit checks the minutes, not just the bar.
- The unclosed count, the halt flag and the halt timestamp came from the whole log instead of the sample, and a sample that lay entirely after a halt raised instead of reporting. All three are sample-scoped now.
- The audit never re-derived a next-close exit price, and it read the logged liquidity instead of the expected one for every exit except a ladder rung. Both are re-derived now.
- The ladder audit was skipped when the ladder ended in a stop, so a marketable rung wrongly beaten by the stop was invisible. It runs for successor-bar stops now.
- The degraded ladder never tested its last minute for a fillable rung, and the logged rung prices were never compared with the re-derived ones. Both are checked now.
- A bar that touched both levels with its open outside the level band always entered long. It now enters the side the open gapped through.
- The dropped tail trade date was reported as a session that closed early, and the session-open gap check did not exist. The tail is filtered and the check is in.

A fourth review, of the filter rows, the entry ladder and the venue delays, proved eleven more. All are fixed.

- The entry-ladder audit required the walk to start at the event's touch minute, which is false for every entry the competing opposite stop took, so it rejected them all and skipped its own price and liquidity checks. The audit now anchors on the walk's first minute and checks the stop entry on its own terms.
- The gap-through rule was applied at the rung minute for a ladder entry, although the side is decided at the touch minute. It is applied at the touch minute now, and not at all when the competing stop took the bar.
- The exit ladder's market rung was audited at its minute's open, ignoring the taker place delay that moves it to the adverse extreme.
- The exit ladder never checked that the rung it says filled was reachable in that minute, so a fill at a price the minute never traded passed. It is checked now.
- The exit-ladder audit hardcoded three rungs, so any other rung count produced false violations. It is parameterised by `exit_rungs`.
- The marketable-at-open checks ignored the maker place delay, so a rung that was not live at its open was still expected to beat the stop.
- The cancel-delay carry on the entry ladder was priced with a place delay the outgoing rung does not have.
- A capped touch logged a walk that ended at the capped minute, so a permitted touch later in the bar was invisible. The walk now covers the whole bar.
- A degraded ladder reported a fill minute instead of -1, which broke the `Walk` contract.
- `ContractSpec` was annotated in the audit without being imported.
- The filter fold could return `allowed` with an empty permitted-side set, which would have turned a refusal into a capped touch. It refuses now.

A fifth pass interrogated the one decision the two candidate designs disagreed on, the minute an entry ladder's first rung rests in. It confirmed the choice with measurements, quoted above, and found three more gaps, all fixed.

- The audit enforced the "never in the touch minute" rule on the ladder path and not on the resting-limit path, so a limit entry that filled in its touch minute was invisible. Both paths check it now.
- The exit-ladder audit ignored the maker place delay, so a venue that publishes one would have filled the results with false violations. The delay rule is applied on both ladders.
- An expired entry ladder did not distinguish "no rung existed" from "the rung was out of reach". `Summary` carries `entry_ladder_no_rung` now, which is 26 of the 34.

A sixth pass, on the competing stop and the filter interaction, found two more, both unreachable from the frozen inputs today and both fixed.

- A limit rung that lost its minute's open to a place delay and then filled at its own limit was still charged taker. It rests for the minute, so it pays maker now, and the audit mirrors the rule.
- A barred touch disappeared from the log when the permitted side's ladder expired in the same bar, so `capped_touches` undercounted and the audit could not see the barred touch. The capped event is emitted next to the expiry now, and the audit checks that no fill shares a bar that logged one.

That pass also re-implemented the ladder rule from scratch and diffed it against the engine on 120,000 random paths across rung counts, offsets, delay combinations and permitted-side sets: zero mismatches. It found no way for an entry to pass through a barred side and no way for an expired or capped entry to produce an exit, across roughly 380,000 folds.

## Results

One contract, no commission, no slippage.

| Window | Sample | Bars | Trades | Long | Short | Net $ | Avg $ per trade | Win rate | Max drawdown $ | Worst trade $ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| full | 2022-12-27..2025-12-11 | 34,959 | 1,305 | 776 | 529 | 24,350 | 18.66 | 0.495 | -20,215 | -1,000 |
| 2023 | 2022-12-27..2023-12-31 | 11,958 | 450 | 260 | 190 | -925 | -2.06 | 0.502 | -8,575 | -1,000 |
| 2024 | 2024-01-01..2024-12-31 | 11,837 | 430 | 258 | 172 | 18,870 | 43.88 | 0.530 | -10,705 | -1,000 |
| 2025 | 2025-01-01..2025-12-11 | 11,164 | 425 | 258 | 167 | 6,405 | 15.07 | 0.452 | -20,215 | -1,000 |

Exit reasons for the full sample: 1,168 at the next bar's open, 137 at the protective stop, 0 at session close. Entry suppressions, counted once per rule so a bar blocked by two rules appears under both: 12,752 from the daily cap, 1,168 from the bar that closed a position, 735 from the final bar of a session, 600 from warm-up, 1 from a bar that touched both levels. Four trade dates also start later than the 17:00 CT session open, one by 120 minutes and three by 60, which the trade-date-scoped gap check cannot see.

![cumulative dollars](results/equity.png)

![average trade by year](results/avg_trade_by_year.png)

## Execution matrix

The strategy parameters come from `strategy/one_rule_one_bar.json` and the execution assumptions from `strategy/execution_scenarios.json`. Both files are hashed, and the fingerprints travel into `results/matrix.json`. The 16 scenarios were fixed before the run.

**The fee arithmetic first.** Mean NQ notional in this sample is $401,572. The requested schedule therefore costs about $80 per side as maker and $200 per side as taker. A taker round trip is $401.57, which is 21.5 times the strategy's gross average trade of $18.66. Over the baseline's 1,305 trades the fees alone are $523,995 all-taker or $209,598 all-maker. A futures-shaped commission of $2.10 per side is $5,481 over the same trades. That schedule is a crypto-perpetual fee schedule applied to a $400,000-notional futures contract, and the matrix shows what it does.

| Scenario | Fees | Entry | Exit | Slippage | Trades | Net $ | Avg $ | Maker | Taker |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| reference_no_fees | none | stop | market at open | 0 | 1,305 | 24,350.00 | 18.66 | 0 | 2,610 |
| taker_1tick_pct | 0.02/0.05% | stop | market at open | 1 | 1,306 | -516,451.46 | -395.45 | 0 | 2,612 |
| taker_2tick_pct | 0.02/0.05% | stop | market at open | 2 | 1,306 | -529,016.52 | -405.07 | 0 | 2,612 |
| taker_1tick_per_contract | $2.10 | stop | market at open | 1 | 1,306 | 2,484.80 | 1.90 | 0 | 2,612 |
| taker_2tick_per_contract | $2.10 | stop | market at open | 2 | 1,306 | -10,080.20 | -7.72 | 0 | 2,612 |
| maker_entry_limit_pct | 0.02/0.05% | limit | market at open | 1 | 1,279 | -445,699.28 | -348.47 | 658 | 1,900 |
| maker_entry_limit_per_contract | $2.10 | limit | market at open | 1 | 1,279 | -17,371.80 | -13.58 | 658 | 1,900 |
| ladder_entry_price_pct | 0.02/0.05% | stop | ladder at entry price | 1 | 1,306 | -501,844.07 | -384.26 | 178 | 2,434 |
| ladder_bar_close_pct | 0.02/0.05% | stop | ladder at fill-bar close | 1 | 1,306 | -463,017.89 | -354.53 | 428 | 2,184 |
| ladder_next_open_pct | 0.02/0.05% | stop | ladder at successor open | 1 | 1,306 | -516,451.46 | -395.45 | 0 | 2,612 |
| ladder_bar_close_per_contract | $2.10 | stop | ladder at fill-bar close | 1 | 1,306 | 3,669.80 | 2.81 | 428 | 2,184 |
| ladder_entry_price_per_contract | $2.10 | stop | ladder at entry price | 1 | 1,306 | -4,450.20 | -3.41 | 178 | 2,434 |
| hold_full_bar_pct | 0.02/0.05% | stop | market at close | 1 | 1,306 | -536,581.30 | -410.86 | 0 | 2,612 |
| hold_full_bar_per_contract | $2.10 | stop | market at close | 1 | 1,306 | -17,620.20 | -13.49 | 0 | 2,612 |
| all_limit_pct | 0.02/0.05% | limit | ladder at fill-bar close | 1 | 1,279 | -391,632.51 | -306.20 | 1,097 | 1,461 |
| all_limit_per_contract | $2.10 | limit | ladder at fill-bar close | 1 | 1,279 | -16,586.80 | -12.97 | 1,097 | 1,461 |

![net dollars by scenario](results/matrix_net.png)

![average trade by scenario](results/matrix_avg.png)

### Fill probability, which is what the limit orders were for

- **Entry limit.** 1,524 touches rested a limit at the level from the next minute. 1,279 filled and 245 were cancelled at the bar's end, a fill probability of 83.9%. Only 658 of those fills, 51.4%, happened at the limit price and paid maker. The rest filled at a better open, which is an immediately marketable order and pays taker.
- **Exit ladder at the fill bar's close.** Of 1,166 exits, rung 0 filled 1,122 times, 96.2%, rung 1 filled 44 times and rung 2 never. Only 428 rung-0 fills, 38.1%, paid maker.
- **Exit ladder at the entry price.** Rung 0 filled 754 times, 65.2%, rung 1 393 times and rung 2 10 times.
- **Exit ladder at the successor's open.** Rung 0 filled all 1,168 times. A limit resting at the current market price is marketable, so the scenario is identical to the market-at-open baseline, and the matrix shows the same net to the cent.
- **No ladder degraded.** The one bar in the sample with a three-minute path never hosted a ladder exit.

### What the matrix says

1. **The fee schedule decides everything.** Under the requested percentages the best scenario still loses $391,632. Under a per-contract commission the same fills land between -$17,620 and +$3,670.
2. **Limit orders do not buy the maker fee.** The fill probability is high, but most fills happen at a better open and pay taker. The maker share is 38% to 51%, so the fee saving is a fraction of what the fill rate suggests.
3. **The ladder at the fill bar's close is the best execution variant.** It beats the plain market exit by $1,185 at a per-contract commission, which is inside the noise for 1,306 trades.
4. **Holding the full bar is the worst variant.** The stop is live for the whole successor bar and fires in 11.2% of the baseline's next-bar-open exits, which costs $20,105 against the market-at-open row at a per-contract commission.
5. **Two ticks of slippage per side is fatal at any fee model.** It turns the per-contract row negative by $10,080.

## Venue rules

Every rate below was read from the venue's own page on 2026-12-05, at the lowest tier a new account would pay. All of these schedules are tiered by volume or account type, so a large account pays less. They are frozen in `strategy/venues.json` with the source URL and the read date for each row.

| Venue | Market | Maker | Taker | Published latency rule |
| --- | --- | --- | --- | --- |
| Binance | spot | 0.100% | 0.100% | none published |
| Binance | USDⓈ-M perps | 0.0200% | 0.0500% | none published |
| OKX | spot | 0.0800% | 0.1000% | none published |
| OKX | perps | 0.0200% | 0.0500% | none published |
| Bybit | spot | 0.1000% | 0.1000% | none published |
| Bybit | perps | 0.0200% | 0.0550% | none published |
| Coinbase Advanced | spot | 0.5000% | 0.9000% | none published |
| Coinbase Advanced | futures | 0.0950% | 0.1000% plus $0.15 per contract | none published |
| Kraken Pro | spot | 0.40% | 0.80% | none published |
| Kraken Pro | futures | 0.0200% | 0.0500% | none published |
| Hyperliquid | perps | 0.0150% | 0.0450% | no forced delay, but cancels and post-only orders sent at t almost always execute before IOC and GTC orders sent at t |
| Lighter, Standard | perps | 0% | 0% | maker 0 ms, taker 300 ms, cancel and modify 300 ms |
| Lighter, Plus | perps | 0.0050% | 0.0050% | same as Standard |
| Lighter, Premium | perps | 0.0040% | 0.0280% | maker 0 ms, taker 140 ms, cancel 0 ms |
| Lighter on Robinhood Chain, Standard | perps | 0% | 0% | maker 0 ms, taker 300 ms, cancel 300 ms |
| Lighter on Robinhood Chain, Plus | perps | 0.0150% | 0.0150% | same as Standard |
| Lighter on Robinhood Chain, Premium | perps | 0.0120% | 0.0350% | maker 0 ms, taker 140 ms, cancel 0 ms |
| dYdX, tier 1 | perps | 0.0100% | 0.0500% | none published |
| MEXC | futures | 0% | 0.0200% | none published |
| GMX | perps | 0.0400% | 0.0400% | keeper execution, typically a few seconds |

Two claims in the request do not survive the venue's own pages.

- **Lighter's zero placement delay is post-only only.** The venue's account-type page states maker 0 ms and cancel or modify 300 ms for a Standard account, and its core-concepts page states that only post-only orders, post-only modifies and cancels skip the speed bump. IOC, market and GTC placements wait 300 ms, and a cancel queued behind a slower transaction on the same API key waits too.
- **The 200 ms figure for Lighter on Robinhood has no primary source.** Both Lighter pages give that chain's Standard account maker 0 ms, taker 300 ms and cancel 300 ms. The 200 ms figure appears only in third-party integration notes. The Robinhood-hosted API docs redirect to the shared documentation, so no separate Robinhood-published table could be read.

The delays are 140 to 300 ms and the bars are one-minute, so the data cannot resolve them. The engine models them as two stated approximations: a rung cancelled at a minute boundary stays fillable against the next minute's open, and a taker rung placed at a minute boundary cannot fill at that minute's open. Both are approximations of a sub-minute window, and the report states the measured effect.

**These rates are crypto rates applied to NQ data.** The matrix shows what each schedule would cost on this instrument. To judge the strategy on any of these venues, the bars have to be that venue's own 30-minute bars.

### The venue matrix

Every venue runs twice: a stop entry with a market exit at the next open, and the all-limit shape, which is the entry ladder with the exit ladder at the fill bar's close. Both carry that venue's own fee schedule and its three published delays, with one tick of taker slippage. The runner writes all 40 rows to `results/matrix.json` under `venue_rows`, and the audit is clean on every one.

| Venue | Stop entry, market exit | Trades | All limit | Trades |
| --- | --- | --- | --- | --- |
| Lighter, Standard | 7,970 | 1,306 | 2,495 | 1,301 |
| Lighter on Robinhood Chain, Standard | 7,970 | 1,306 | 2,495 | 1,301 |
| Lighter, Plus | -44,472 | 1,306 | -49,743 | 1,301 |
| MEXC futures | -201,799 | 1,306 | -135,165 | 1,301 |
| Lighter on Robinhood Chain, Plus | -149,356 | 1,306 | -154,220 | 1,301 |
| Lighter, Premium | -285,706 | 1,306 | -204,488 | 1,301 |
| Lighter on Robinhood Chain, Premium | -359,125 | 1,306 | -281,186 | 1,301 |
| GMX | -411,567 | 1,306 | -415,412 | 1,301 |
| Hyperliquid | -464,009 | 1,306 | -360,710 | 1,301 |
| dYdX tier 1 | -516,451 | 1,306 | -377,302 | 1,301 |
| Binance perps | -516,451 | 1,306 | -412,949 | 1,301 |
| OKX perps | -516,451 | 1,306 | -412,949 | 1,301 |
| Kraken futures | -516,451 | 1,306 | -412,949 | 1,301 |
| Bybit perps | -568,894 | 1,306 | -447,364 | 1,301 |
| Binance spot | -1,040,873 | 1,306 | -1,042,273 | 1,301 |
| Bybit spot | -1,040,873 | 1,306 | -1,042,273 | 1,301 |
| OKX spot | -1,040,873 | 1,306 | -970,980 | 1,301 |
| Coinbase Advanced futures | -1,041,265 | 1,306 | -1,024,840 | 1,301 |
| Kraken Pro spot | -8,382,773 | 1,306 | -6,929,781 | 1,301 |
| Coinbase Advanced spot | -9,431,616 | 1,306 | -7,974,550 | 1,301 |

Three things in that table.

1. **Only the zero-fee venues keep the strategy's own gross edge.** Lighter Standard charges nothing on either side, so the all-limit shape keeps $2,495 and the market shape keeps $7,970. That is the same $24,350 gross edge the no-cost run reports, minus one tick of slippage per taker fill. Every venue that charges anything turns it negative.
2. **The all-limit shape wins on every venue that charges a maker fee below the taker fee**, by $103,000 to $139,000. It loses on the venues where the two rates are equal, because the ladder then pays the same rate for fewer fills and gives up the entry price.
3. **Spot schedules are catastrophic here.** A spot taker rate of 0.1% to 0.9% on $400,000 of NQ notional is $400 to $3,600 per side, against a $18.66 average gross trade. No execution shape survives it.

**The delays change nothing on this sample.** The Lighter Standard row with its published 300 ms taker and cancel delays and the same row with all three delays zeroed produce the same 1,301 trades, the same 876 maker fills and the same $2,495. The carry-over rule fired twice, and in both cases the rung that replaced the outgoing one would have filled at the same open, so no dollars moved. The taker place delay never bound, because the market rung never fired. That is a measured null, not a proof that latency does not matter: the bars are one minute long and the delays are 140 to 300 ms.

## The four approaches and the entry ladder

Each row below keeps the requested fee schedule and one tick of taker slippage, so the comparison row is `taker_1tick_pct` at 1,306 trades and -$516,451.

| Row | Trades | Net $ | Avg $ per trade | Maker fills |
| --- | --- | --- | --- | --- |
| `taker_1tick_pct`, the comparison row | 1,306 | -516,451 | -395.45 | 0 |
| one long and one short per trade date | 881 | -368,954 | -418.79 | 0 |
| entry limit one tick better than the level | 1,279 | -449,135 | -351.16 | 668 |
| regular session only | 1,025 | -391,405 | -381.86 | 0 |
| 50-bar range above the median of the last 200 | 772 | -300,467 | -389.21 | 0 |
| entry ladder, four rungs | 1,301 | -412,949 | -317.41 | 876 |

**The entry ladder's fill probability is what the limit orders were for.** Rung 0 rests at the level from the minute after the touch, and it filled 899 times. Rung 1, one tick worse, filled 394 times. Rung 2 filled 8 times. The market rung at `touch_minute + 4` never fired, and 34 ladders ran out of minutes and expired with no position and no exit. Of those 34, 26 were touches in the bar's last minute, so no rung existed at all, and 8 had a rung that was out of reach. Recomputing the same ladder from the baseline touches and the raw 1-minute paths, with no engine code, gives 883, 381, 8 and 33, which is the same shape.

The ladder's entry fills are only 34.6% maker. Rung 0 filled 899 times and 60.3% of those filled at the next minute's open, where the resting limit was immediately marketable and paid taker. A limit order does not reliably earn the maker fee. For comparison, the plain resting entry limit of `maker_entry_limit_pct` earns maker on 51.4% of its entries.

**The rungs after the first are marketable by construction.** "One tick worse" for a buy is a limit above the last close, so it crosses, and a crossing limit fills at the minute's open rather than at its own price. On this sample 306 of the 394 rung-1 fills, 78%, happened at the open, and the average rung-1 fill was $10.09 per contract better than its own limit. The ladder is therefore a timing ladder: its one-tick cap removes fills, 8 of 402 attempts, and almost never worsens a price. Charging every rung its own limit instead of the open moves the entry ladder from -$412,949 to -$488,537; charging the entry rungs only moves it to -$479,253, and charging the rungs from the first worse one onward moves it to -$415,628. The engine keeps the market rule, because a limit that crosses fills at the market price, and reports the sensitivity here rather than hiding it. These counterfactuals were measured under the liquidity rule the engine used on 2026-12-05; a later change to how a rung's liquidity is classified moves the numbers, so the code as it stands has no switch that reproduces -$488,537.

**Why the ladder rests from the minute after the touch.** The alternative design rests rung 0 in the touch minute itself. Measured on the same data, that variant trades 1,305 times instead of 1,301 and loses $313,195 instead of $412,949, and a naive version that fills the touch minute at its open trades 1,302 times and loses $167,042. The sign does not change in any calendar year. The reason the shipped rule is the honest one is price, not fill rate: a limit resting at the breakout level during the touch minute fills at that minute's open, which is below the level, a price the market never offered for that order. The shipped rule is the only one of the two that does not hand the entry that gift.

**The filters cut trades without cutting the loss per trade.** The one-long-one-short cap removes 425 trades and the average trade gets worse, because it removes the second entry of a direction that was already working. The regular-session filter removes 281 trades and the range filter removes 534, and neither improves the average. Nothing in this sample supports a filter as a way to raise the per-trade edge; they only reduce exposure.

## Variants

Each variant changes one modelling assumption, not a strategy parameter. They carry no fees, so they isolate the assumption. The runner writes them to `results/matrix.json` under `assumption_variants`, and every row reproduces the number it had before the execution layer existed.

| Variant | Trades | Net $ | Avg $ per trade | Worst trade $ | Trades over the $1,000 budget |
| --- | --- | --- | --- | --- | --- |
| base, 1-minute path | 1,305 | 24,350 | 18.66 | -1,000 | 0 |
| no path, 30-minute adverse-first | 1,316 | -265,615 | -201.84 | -1,000 | 0 |
| both levels touched, take the worse side | 1,306 | 23,350 | 17.88 | -1,000 | 0 |
| entry allowed in the bar that closed a position | 1,330 | 28,360 | 21.32 | -1,000 | 0 |
| 1 tick slippage per side | 1,306 | 7,970 | 6.10 | -1,005 | 138 |
| 2 ticks slippage per side | 1,306 | -4,595 | -3.52 | -1,010 | 140 |

## Findings

1. **The intrabar assumption decides the result.** Walking the 1-minute bars inside each 30-minute bar gives +$24,350. Assuming the adverse event comes first inside a 30-minute bar gives -$265,615. The difference is $290,000 on one contract, and it comes from one sentence the source never writes.
2. **The edge does not survive realistic costs.** At 1 tick per side the average trade is $6.10. At 2 ticks it is negative. The source's own caution, that a $41 average trade leaves little room for costs, applies to the measured $18.66 with more force.
3. **The $1,000 stop is a distance, not a bound.** With zero costs every stop-out loses exactly $1,000. With 1 tick per side every one of the 137 stop-outs loses $1,005, so 138 trades exceed the budget.
4. **The result is not stable across years.** 2024 averages $43.88 per trade, which is close to the source's historical $41. 2023 averages -$2.06 and 2025 averages $15.07. The source's "last two years" figure of about $100 is not reproduced in either 2024 or 2025.
5. **The safety exit never fired.** Zero of 1,305 trades exited at session close. On the 33 sessions that closed before 16:00 CT an entry in the last bar is allowed and would exit at that bar's close, and none occurred.
6. **The two-sided ambiguity is negligible at 1-minute resolution.** One bar in 34,959 touched both levels with the open strictly between them.
7. **The entry ladder fills at the level, not at the market.** Of 1,301 ladder entries, 899 filled on the first rung, the limit resting at the level from the minute after the touch, 394 filled one tick worse, 8 filled two ticks worse and none reached the market rung. 34 ladders ran out of minutes and expired, leaving no position and no exit.
8. **A resting limit does not reliably earn the maker fee.** 60.3% of the ladder's first-rung fills happened at the next minute's open, where the limit was already marketable, so the entry maker share is 34.6%. The plain resting entry limit does better at 51.4%, and still pays taker half the time.
9. **Only the zero-fee venues keep the edge.** Lighter's Standard account ends at +$2,495 with the all-limit shape and +$7,970 with a market exit. The next best venue loses $44,472, and the spot schedules lose between $1.0m and $9.4m on one contract.
10. **The published latency rules change nothing here.** Zeroing the 300 ms taker and cancel delays leaves the same 1,301 trades, the same 876 maker fills and the same $2,495. The carry-over rule fired twice and moved no dollars, because the rung that replaced the outgoing one would have filled at the same open. The bars are one minute long and the delays are 140 to 300 ms, so this is a measured null on this sample, not a general result.
11. **The filters cut exposure, not the loss per trade.** One long and one short per date removes 425 trades and the average trade gets worse. The regular session removes 281 and the range filter removes 534, and neither improves the average. Nothing in this sample supports a filter as a way to raise the per-trade edge.

## Decisions made

- **Finer frame over assumption.** The source data is 1-minute, so the intrabar order is observed rather than assumed. The adverse-first rule remains the fallback when a bar carries no path.
- **No entry in the bar that closed a position.** The source never says how the second of "two of the same direction" is placed. Allowing it adds 25 trades and $4,010, which is inside the noise for a rule the source does not state. When it is allowed, the entry may only fill from the minute after the exit, so two positions are never open at once.
- **Scheduled roll dates as segment boundaries.** Without contract identifiers this is the earliest plausible switch, and an early reset removes entries rather than inventing them.
- **Clock-only session close.** An earlier version took each session's close from the last one-minute print of that trade date, which made the "no entry in the final bar" decision depend on a later bar. The calendar is now the regular 16:00 CT clock value and the observed closes are a reported fact. The change did not move any number in this report.
- **One contract, no position sizing.** The source's own results are quoted per contract.
- **Execution as a pure module.** Two designs were explored in parallel, policy objects inside the fold and a separate `execute_bar` call per bar. The review preferred the policy objects because their single walk keeps the stop live for every policy. The implementation uses the separate module with the review's corrections applied, so the stop is live for every minute a position is held and no policy can fall through to another. The engine never sees a fill price, and the auditor never imports a price rule.
- **A marketable rung precedes the stop.** A limit that fills at its minute's open filled before that minute's range, so the stop cannot preempt it. A limit the price has to travel to still loses to the stop, which is the adverse-first rule. A rung whose place delay is still running is not live at that minute's open, so it does not precede the stop either.
- **The $2.10 commission is a placeholder.** It is not a verified broker quote. Every row that uses it must be re-run with the operator's real cost.

## Limitations

- The data is a back-adjusted continuous series from a third party with no contract identifier, so the roll ledger is declared, not audited.
- 148 partial bars and one 660-minute hole remain in the sample.
- The engine models the regular 16:00 CT close and does not model holiday early closes. The 33 early sessions are reported for verification, and an entry in the last bar of such a session exits at that bar's close.
- Commission is zero in every run. A real all-in cost per side has to come from the operator's broker.
- 1-minute bars still assume the adverse event first inside a minute.

## Next experiments

1. Re-run on per-contract bars with a contract column, so the roll ledger can be audited and the adjusted series replaced with traded prices.
2. Run the same rules on ES, YM and EMD. The source's cross-market claim is the main evidence for a real edge, and it is untested here. EMD's contract multiplier is still unverified.
3. Replace the $2.10 placeholder with the operator's real commission per side and re-run the matrix.
4. Re-run the venue matrix on each venue's own 30-minute bars. The rates are published and frozen, but applying crypto schedules to NQ data only shows what those schedules would cost on this instrument.
5. Repeat with tick data to replace the within-minute assumption, which is also the only way to resolve the 140 to 300 ms venue delays the one-minute bars cannot.
6. Do not sweep the lookback, the stop or the cap. The source's parameters were used as published.

## Repro commands

```bash
python3 -m pytest tests -q
python3 run_backtest.py
python3 plot_matrix.py
```

`run_backtest.py` writes `results/summary.json`, `results/matrix.json`, `results/qa_bars.json` and `results/roll_ledger.json`. `plot_matrix.py` writes `results/matrix_net.png`, `results/matrix_avg.png` and `results/matrix_venue.png`. Both read `data/Dataset_NQ_1min_2022_2025.csv`, which is gitignored. The frozen inputs are `strategy/one_rule_one_bar.json`, `strategy/execution_scenarios.json` and `strategy/venues.json`.
