# Nautilus implementation of One Rule, One Bar

`one_bar_breakout.py` is the strategy file in NautilusTrader form. `backtest.py` runs it on the
datalake, `verify_semantics.py` checks the fill behaviour on a hand-computed series, and
`crosscheck.py` re-derives every trade with an independent pandas model.

Run from the project root with system `python3` (NautilusTrader 1.221.0, Python 3.11):

```shell
python3 -m nautilus.verify_semantics
python3 -m nautilus.backtest --out results/nautilus --jobs 5
python3 -m nautilus.crosscheck --series ES EMD YM QQQ SPY
python3 -m nautilus.prepare --series ES EMD YM QQQ SPY
```

## What the strategy does

- On every closed 30-minute bar, take the highest high and the lowest low of the last 50 completed bars.
- Submit a buy stop at the high and a sell stop at the low, so the market has to come to the level.
- Close the position with a market order on the next bar event, which fills at that bar's close.
- Allow at most two entries per trading day. When only one entry remains, submit the level nearer the signal bar's close.
- Report whether the published $1,000 stop would have been reached inside the entry bar.

## Three differences from the published rule

A bar-only Nautilus backtest cannot express the published rule exactly. Each difference below was
measured with a throwaway spike against the installed engine, not assumed.

| Published rule | What the engine does | Why |
| --- | --- | --- |
| Entry fills at the level, or at the bar open when the open gapped past it | A stop-market order always fills at its trigger price | `MatchingCore.match_stop_market_order` prices the fill at `order.trigger_price` |
| Exit at the next bar's market open | Exit fills at the close of the entry bar | Orders submitted while the entry bar is processed are drained at the end of that bar and fill against the post-bar book |
| $1,000 stop inside the entry bar | Not enforced, reported as a diagnostic | Bracket entries must be market or limit, and a contingent stop cannot be attached to a stop-market entry |

The first difference only matters on bars that gap past the level. The second is a real change of
holding period, so these results are not comparable with the earlier pandas audit, which exited at
the next open.

## Instruments and proxies

`series.py` is the registry. The datalake has no CME futures, so ES, EMD and YM run on proxies and
each carries a caveat string that is copied into the results. Equity series trade 100 shares,
futures proxies trade one contract at $5 per point.

`prepare.py` owns everything between the lake and the engine: it loads the series, puts the prices
on the declared grid, applies the session filter, and builds the instrument and the bars. It
refuses to round a bar onto a grid that cannot hold it, refuses an instrument whose increment
disagrees with its precision, and re-derives the session window on the frame it is about to turn
into bars, so a filter that never ran would be caught there. The equity series declare six decimals
because the lake holds a few six-decimal prices.

## Costs

Each series carries a round-turn commission in `series.py`. Slippage is not modelled, so read the
net numbers as commission-only.

## Why `--slippage-ticks 1` cannot be run on this data

`OneTickSlippageFillModel` is the engine's only built-in slippage model, and it cannot price a
stop entry on this data. It answers `get_orderbook_for_fill_simulation` with a book that has no
volume at the best quote and unlimited volume one tick beyond it, and the engine prices a market
fill from that synthetic book instead of from its own `determine_market_price_and_volume`, which
is the only path that prices a triggered stop at its trigger price. A buy stop at 100.00 that
triggers inside a bar whose high is 101.00 therefore fills at 101.01, not at 100.00. Measured on
the synthetic check series that is 1,000,001 ticks at the EMD spec's `0.000001` increment, and
101 ticks at a `0.01` increment; on EMD's committed slippage table the worst row is 640,100 ticks
at the current `0.000001` increment, which was 6401 at the `0.0001` increment the table was
generated with.

That is not a rounding problem the one-tick tolerance in `fills.py` can absorb, so `backtest.py`
refuses the option before it loads any data rather than after a full backtest. The committed
`results/nautilus_slip1` tables were produced before the fill contract existed and record those
same off-trigger entry fills. On ES, 3426 of 3540 rows are more than one tick from the trigger and
114 are exactly one tick, so the table is mostly but not entirely outside the tolerance. They are
kept as the evidence for this section and are not reproducible from the current code.
