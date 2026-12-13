# Repository Guidelines

## Project overview

This repository is the backtest engine for the "one rule, one bar" breakout strategy published by Breakout Trading Academy. The engine in `onerule/` implements the strategy; the last section is the contract it implements, and it is the part not to reinterpret.

The engine is one of two implementations of the same rule. The other, independent one lives in `research/alphakiln-1ruleAlgo/` and is checked against this one trade by trade.

## Architecture and data flow

`onerule/` is a single package with no third-party dependency beyond numpy and pandas. Data enters through `onerule/data.py` and leaves through `onerule/result.py`; nothing in between touches the filesystem.

| Module | Role |
| --- | --- |
| `data.py` | the boundary: reads the vendor CSV and the frozen JSON inputs |
| `calendar.py` | exchange calendars, CME trade dates and the daily break |
| `domain.py` | bars, fills, trades, positions, `Bar.path` for intrabar order |
| `spec.py` | the typed rule: lookback, entry cap, stop, exit mode, risk policy |
| `execute.py` | the price rules: breakout levels, ladder placement, next-bar exit |
| `engine.py` | the fold: how a window of bars becomes a result |
| `result.py` | result objects and the metrics computed from them |
| `qa.py` | invariants the engine asserts on every run |
| `fees.py` | commission and fee models, per contract and per notional |
| `filters.py` | the filter registry: an entry filter is a row of data, not a branch |
| `scenarios.py` | the execution scenarios: entry, exit and stop combinations |
| `strategy.py` | the source rule expressed on the engine's types |
| `venues.py` | contract specs, multipliers and point values |
| `macro.py` | a vectorised implementation of the same rule, used for speed and for cross-checks |

`onerule/macro.py` is not a second strategy: it is the same rule computed without the event
loop, so a disagreement between the two is a finding rather than a preference.

## Key directories

| Path | Contents |
| --- | --- |
| `onerule/` | the backtest engine, listed module by module above |
| `strategy/` | the frozen inputs: `one_rule_one_bar.json`, `execution_scenarios.json` and `venues.json`, all fingerprinted into every result |
| `tests/` | engine and boundary tests, run with `python3 -m pytest tests -q` |
| `run_backtest.py` | the reproducible run: reads the vendor CSV and the frozen files, writes `results/` |
| `plot_matrix.py` | the matrix plots, read from `results/matrix.json` |
| `macro_ablation.py` | the component ablation and the entry/exit search, with an in-sample and out-of-sample split |
| `macro_hold.py` | how the out-of-sample Sharpe changes with the number of bars held |
| `macro_stress.py` | the macro layer against the engine, bar by bar, under hostile assumptions |
| `optimize_orders.py` | the order-placement grid: 50 pre-registered combinations of entry and exit |
| `verification/design/scripts/final_report.py` | the report generator: metrics, per-trade CSVs, the PnL curve and the written report |
| `verification/design/outputs/final/` | the generated report artefacts |
| `data/` | the downloaded NQ dataset and the derived frames; gitignored, regenerated on demand |

## Development commands

Run from the repository root.

```bash
python3 -m pytest tests -q
python3 run_backtest.py
python3 plot_matrix.py
python3 verification/design/scripts/final_report.py
```

The report generator writes to `verification/design/outputs/final/` by default; pass a path to
write elsewhere. The sizing and design scripts that produced the published tables live one
level up, in the workspace's `verification/design/scripts/`, and find this repository by
walking up from their own location.

## Code conventions and common patterns

- `from __future__ import annotations` first line of every module; stdlib imports, then
  `numpy`/`pandas`, then project modules.
- Types are explicit. A rule parameter is a dataclass field with a default, never a literal
  written at the call site: `nautilus/rule.py` in the sibling repository and `spec.py` here
  are the single owners, and `tools/check_rule_params.py` fails the build when a literal
  copy appears anywhere else.
- A filter, a scenario or a fee model is a row of data bound through a registry, not a
  branch. `RunSpec` demands exactly one `daily_entry_cap` row with at most 2 entries, so the
  source rule's hard limit lives in the type.
- Verification is `assert` with an f-string naming the invariant, executed under plain
  `python3` (never `-O`).
- Error handling is deliberately thin: `RuntimeError` for a failed read, `float("nan")`
  instead of dividing by zero, early `return` when a record is missing. Do not add defensive
  branches for states the engine cannot produce.
- Every module docstring states its exact `Run:` command. Inline comments explain non-obvious
  engine interactions, not the code.
- No formatter or linter is configured, so match the surrounding style rather than
  reformatting.

## Important files

- `strategy/one_rule_one_bar.json` is the frozen rule; every run fingerprints it into the
  result, so a result can be tied back to the inputs that produced it.
- `onerule/spec.py` holds the typed rule. Changing a default here changes every published
  number, so it is the place to look when a number moves.
- `onerule/execute.py` holds the price rules. A rule that fills at a level it did not touch
  is a bug in this file, not in the data.

## Runtime and tooling preferences

- Python 3.11 or newer. numpy and pandas only; there is no lockfile and no pinned CI matrix
  for this repository.
- `data/` is gitignored. The NQ dataset is a vendor CSV downloaded once; the derived frames
  are rebuilt from it. Nothing else in the repository depends on the network.
- `results/` is written by `run_backtest.py` and read by `plot_matrix.py`. It is a run
  artefact, not an input.

## Testing and QA

`python3 -m pytest tests -q` is the gate. The suite covers the data boundary, the calendar
and trade dates, the price rules, fees and scenarios, the filters and the ladder, the
strategy as published, the venue specs, and the hand-sized risk rule.

## Known hazards

- The engine enforces the source rule in types and transitions. Changing `spec.py` or
  `execute.py` changes published numbers silently, because nothing checks them against the
  frozen inputs except the fingerprint.
- `results/matrix.json` is the input `plot_matrix.py` reads. If it is missing, run
  `run_backtest.py` first.
- The 30-minute bars carry no intrabar path. Without `Bar.path`, the engine falls back to
  the adverse-first rule, which is an assumption and not data.

## Secrets

`env-numerai.md` and `env-hft.md` hold plaintext API keys. Never commit them, never paste
them into code, logs or a prompt, and keep them in `.gitignore`.

## Strategy contract

Source: https://breakouttradingacademy.com/one-rule-one-bar-algo-strategy/ by Tomas Nesnidal, published 2024-04-24. The embedded video is not text-accessible, so do not guess what it adds.

The implementation is `onerule/`, the frozen inputs are `strategy/one_rule_one_bar.json` and `strategy/execution_scenarios.json`. The engine enforces the decisions below in types and transitions, not in comments.

### Rules the source states

- Timeframe is 30-minute bars over the full 24-hour session.
- Long entry is a buy stop at the highest high of the last 50 bars.
- Short entry is a sell stop at the lowest low of the last 50 bars.
- Exit is at the next bar's market open.
- Stop loss is $1,000 per trade, adjustable per market.
- At most 2 entries per day, either one long and one short or two of the same direction.
- A safety exit closes the position at session close if the next-bar exit does not fire.
- The author optimized on E-mini NASDAQ (NQ) and claims positive unoptimized results on ES, EMD and YM.

### Hard limits

| Limit | Value | Where it comes from |
| --- | --- | --- |
| Entries per day | 2 | source |
| Bars in the market per trade | 1 | source |
| Loss per trade | $1,000 | source |
| Lookback | 50 completed bars | source |
| Bar size | 30 minutes | source |
| Positions open at once | 1 | inference, see the decisions below |

### Decisions the source leaves open

Adopt these unless the operator overrides them. Each one is causal, meaning it uses only information stamped at or before the moment it is applied.

1. The 50-bar window excludes the bar being traded. Compute `HH_t = max(High[t-50..t-1])` and `LL_t = min(Low[t-50..t-1])` at the open of bar `t` and freeze them for that bar.
2. A bar that opens beyond the level fills at its open plus modelled slippage, never at the level.
3. Inside one bar, resolve order with tick data when you have it. With OHLC only, assume the adverse event comes first, so a reachable stop is taken in the fill bar and a losing side fills before a winning side. Never order events inside bar `t` using `Close[t]`. When a finer frame is available, such as the 1-minute bars inside a 30-minute bar, walk it in time order instead. The engine does this through `Bar.path`; without a path it falls back to the adverse-first rule.
4. "Next bar" means the bar that follows the fill bar. The baseline exits at that bar's open. An execution variant may exit later inside the same bar, for example a limit ladder in its first two minutes or a fill at that bar's close, but never later than that bar's close. A fill at 10:07 exits at the 10:30 open in the baseline.
5. Count fills already executed in the current trade date and reject a fill that would be the third. Never reset the counter on later information.
6. The day is the CME trade date. A session that opens at 17:00 CT belongs to the next calendar date, and the daily break runs from 16:00 to 17:00 CT.
7. A fill cancels the working order on the other side. "Two of the same direction" then requires re-placing an order after the position is flat, and the source never describes that step.
8. Do not place an entry order in a bar that ends at or after the regular 16:00 CT session close, so a position never needs the safety exit on a normal session. A holiday session that closes early is not modelled: an entry in its last bar is allowed and exits at that bar's close when the next bar belongs to a later trade date, which is the source's session-close safety net.
9. The stop is a resting stop order at $1,000 converted to points at the fill with the contract multiplier.
10. An entry may be worked as a ladder instead of a stop. Rung `r` rests in bar minute `touch_minute + 1 + r`, so the touch minute itself is never eligible: inside one minute the order of events is unknowable, and not filling is the adverse assumption for a limit entry. Rung 0 rests at the level, each later rung one tick worse than the previous minute's close, and the last rung is a market order. The opposite side's breakout level competes in every rung minute when the filters permit that side, and a rung the price has to travel to loses to it.
11. An approach that filters entries is a row of data, not a branch: `FilterRow(name, params)` bound through the registry in `filters.py`. `RunSpec` demands exactly one `daily_entry_cap` row with at most 2 entries, so the source's hard limit lives in the type. A row reads only what is stamped at or before the bar's open.
12. The venue delays are 140 to 300 ms and the bars are one minute, so the data cannot resolve them. The engine models them as two stated approximations: a rung cancelled at a minute boundary stays fillable against the next minute's open, and a taker rung placed at a minute boundary cannot fill at that minute's open.

### Look-ahead rules

- Levels use completed bars only. The in-progress bar never enters the 50-bar window.
- Drop the first 50 bars as warm-up before the first order.
- Choose no parameter, roll date, day boundary or evaluation window from the full sample.

### Date rules

- Build bars and the day boundary in exchange time. CME publishes its hours in US Central Time, so a UTC-based boundary shifts when US daylight time changes.
- Read the day boundary from the exchange calendar. Holidays shorten or merge trade dates, so a calendar date is not a trade date.
- The source's "24-hour session" is in practice the 23-hour Globex session, because CME closes equity index futures for one hour each weekday.
- Handle contract rolls explicitly. ES is listed quarterly in March, June, September and December. Trading ends at 9:30 a.m. ET on the third Friday, and CME's roll date is the Monday before it. An unadjusted continuous series jumps at the roll and fires a synthetic breakout, so use per-contract series with a roll rule fixed in advance, or an adjusted series. A difference adjustment shifts levels but preserves point distances, so the $1,000 stop needs no rescaling. A ratio adjustment does not, so it must be undone before the stop is converted.
- Fix in-sample and out-of-sample dates before running anything. The source reports "historical", "last 2 years" and "2024" figures without saying which window produced the parameters.

### Point values for the $1,000 stop

| Contract | Multiplier | $1,000 in points | Source |
| --- | --- | --- | --- |
| NQ | $20 per index point | 50 | CME product page, read 2026-12-04 |
| ES | $50 per index point | 20 | CME contract specs |
| YM | $5 per index point | 200 | CME product page, read 2026-12-04 |
| EMD | not verified | not verified | CME page returned HTTP 403 |

### What the source does not prove

- No commission, slippage, spread, trade count, sample dates, equity curve or drawdown appears anywhere on the page.
- The ES, EMD and YM rows say only "Positive".
- The page contradicts itself. It sets a "Full 24-hour session" and also promises you are "never stuck holding a position overnight by accident".
- The author's framework page reports that removing pre-market trades raised the average trade by about 8%, which argues against the 24-hour session.
- The strategy holds for one 30-minute bar, which does not match a Numerai weekly tournament target. It is not a Numerai submission as written.
