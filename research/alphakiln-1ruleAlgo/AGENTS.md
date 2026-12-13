# Repository Guidelines

## Project Overview

Independent audit and reproducible backtests of the **One Rule, One Bar** 30-minute breakout
rule (50-bar high/low breakout, next-bar-open exit, fixed-dollar stop, max 2 entries/day).
The repo contains no code or data from the original strategy; it contains the spec, two
independent implementations, and their verification scripts.

Two implementations of the same rule, deliberately not sharing code:

| Implementation | Engine | Entry/exit model | Data |
| --- | --- | --- | --- |
| `audit/` | plain pandas/numpy | bar-level fills (`max(open, HH)`, `open[t+1]`) | Binance Vision + Yahoo, cached in `audit/cache/` |
| `nautilus/` | NautilusTrader, bar-driven | stop order fills at trigger, exit fills at entry-bar close | datalake governed parquet |

`macro/` is a third implementation: a vectorised re-implementation of the rule used to prove
that the pandas reference and the event engine agree trade by trade.

`strategy/one_rule_one_bar.md` is the authoritative spec; every value the published rule leaves
undefined is recorded there, and changing any of them changes the headline numbers.

## Architecture & Data Flow

```mermaid
flowchart LR
  spec["strategy/one_rule_one_bar.md"] --> audit["audit/one_bar_audit.py"]
  spec --> strat["nautilus/one_bar_breakout.py"]
  spec --> macro["macro/rule.py"]
  lake[("datalake governed parquet")] --> prepare["nautilus/prepare.py"]
  series["nautilus/series.py"] --> prepare
  prepare --> backtest["nautilus/backtest.py"]
  series --> backtest
  strat --> backtest
  macro --> macroeq["macro/verify_equivalence.py"]
  audit --> macroeq
  audit --> auditres["audit/results/"]
  backtest --> nautres["results/nautilus/"]
```

- `nautilus/series.py` is the single registry of which datalake proxy stands in for which
  requested market (`ES`, `EMD`, `YM`, `QQQ`, `SPY`) and what economics apply to it.
- `macro/verify_equivalence.py` is the independent re-derivation of the same trades, so a
  match means two separate implementations agree, not that one mistake was copied twice.
- `tools/check_imports.py` resolves every `from <module> import <name>` against the target
  module's real top-level bindings, so a rename cannot leave a stale import behind.

## Key Directories

| Path | Purpose |
| --- | --- |
| `strategy/` | Rule spec, project decisions for undefined items, parameter and stop-conversion tables |
| `audit/` | pandas audit, sensitivity variants, self-verifier, published-number arithmetic, hand-sized-risk cross-check |
| `audit/results/`, `audit/cache/` | committed outputs; gitignored download cache |
| `nautilus/` | NautilusTrader strategy, runner, semantic probe, crosscheck, series registry, fill-contract guard |
| `macro/` | vectorised rule implementation plus the trade-by-trade equivalence proof against `audit/` |
| `results/` | committed backtest outputs per implementation |
| `tools/` | static checks: import resolution and single-owner rule parameters |

## Development Commands

Run everything from the repo root; relative paths and sibling imports require it.

```shell
# pandas audit (needs network on first run, then audit/cache/)
python3 audit/one_bar_audit.py --out audit/results --cache audit/cache
python3 audit/verify_sim.py
python3 audit/published_numbers.py
python3 audit/side_breakdown.py
python3 audit/stop_reachability.py

# NautilusTrader bar-driven backtest
python3 -m nautilus.verify_semantics
python3 -m nautilus.backtest --out results/nautilus --jobs 5
python3 -m nautilus.crosscheck --series ES EMD YM QQQ SPY

# vectorised rule vs the pandas reference, trade by trade
python3 -m macro.verify_equivalence --series ES EMD YM QQQ SPY

# static checks
python3 tools/check_imports.py
python3 -m tools.check_rule_params
```

Smoke-test a change on a slice before a full run: `python3 -m nautilus.backtest --bars 400
--out /tmp/nautilus_smoke`, then `python3 -m nautilus.crosscheck --results /tmp/nautilus_smoke`.

## Code Conventions & Common Patterns

- `from __future__ import annotations` first line of every module; stdlib imports, then
  `numpy`/`pandas`, then `nautilus_trader`, then project modules.
- Module-level `UPPER_SNAKE` constants; `snake_case` functions; `CapWords` classes; private
  strategy state prefixed `_`; CSV/JSON keys `snake_case`.
- Config is a frozen dataclass (`SeriesSpec`, `Params`, `Market`, `Variant`) or a
  `StrategyConfig` subclass declared `kw_only=True`; trade records are plain mutable dataclasses
  serialized with `asdict()` / `pd.DataFrame(rows)`.
- Every module docstring states its exact `Run:` command. Inline comments explain non-obvious
  engine interactions, not the code.
- No logging module: progress goes to `print()`. Nautilus INFO noise is suppressed with
  `logging.getLogger("nautilus_trader").setLevel(logging.WARNING)` plus the fd-1
  `engine_logs_silenced()` context manager around `engine.run()`.
- Error handling is deliberately thin: `RuntimeError` for failed downloads, `float("nan")`
  instead of dividing by zero, early `return` when a record is missing. Do not add defensive
  branches for states the engine cannot produce.
- Verification is `assert` with an f-string naming the invariant, executed under plain `python3`
  (never `-O`). Independent re-derivation is preferred over shared code: `nautilus/crosscheck.py`
  and `macro/verify_equivalence.py` deliberately duplicate rule logic so a match means the
  implementations did what the rule asks, not that two copies of one mistake agree.
- Strategy state: `deque(maxlen=lookback)` for the window, dicts keyed by
  `str(client_order_id)` / `str(position_id)`, and a `diagnostics` counter dict surfaced into
  metrics.
- Engine facts worth remembering (measured, not assumed): the venue processes a data element
  **before** the strategy sees it, so fills arrive before the quote that caused them; a resting
  stop-market fills at its trigger price unless a `FillModel` returns a simulated book; orders
  submitted during a data step are drained at the end of that step and fill against that same
  book; `GTD` expiry is honoured when `support_gtd_orders=True`; `bar_execution=False` still
  delivers bars to the strategy without moving the market.
- Docs: repo-level prose is Chinese (`README.md`, `strategy/`); code docstrings, comments and
  `nautilus/README.md` are English. No formatter or linter is configured, so match the
  surrounding style rather than reformatting.

## Important Files

| File | Why it matters |
| --- | --- |
| `strategy/one_rule_one_bar.md` | authoritative spec; §2 lists every project-chosen value, §8 the engine divergences |
| `audit/one_bar_audit.py` | reference implementation; `Params`, `MARKETS`, `simulate()`, 12 variants |
| `audit/verify_sim.py` | re-derives published trades from raw bars and asserts equality |
| `audit/sizing_crosscheck.py` | independent cross-check of the hand-sized risk rule |
| `nautilus/one_bar_breakout.py` | bar-driven strategy; `TradeRecord`, `OneBarBreakoutConfig` |
| `nautilus/backtest.py` | venue and engine setup, `metrics()`, parallel driver, artifact writer |
| `nautilus/series.py` | `LAKE_ROOT`, `SERIES` — proxy registry and economics |
| `nautilus/prepare.py` | lake loading, price rounding, session filter, instrument and bar construction |
| `nautilus/crosscheck.py` | independent pandas model vs engine CSVs, writes `crosscheck.csv` |
| `nautilus/verify_semantics.py` | self-contained engine-semantics assertions on a synthetic series |
| `nautilus/fills.py` | fill contract: declared role, reference price, duplicate-print guard |
| `nautilus/fills_check.py` | the fill contract asserted against the defect it exists to prevent |
| `macro/rule.py` | vectorised rule implementation |
| `macro/verify_equivalence.py` | trade-by-trade equivalence proof against `audit/` |

## Runtime/Tooling Preferences

- `python3` (currently `/home/da/.venv`, Python 3.11) carries **NautilusTrader 1.221.0**; use it
  for `nautilus/*` and `macro/*`.
- Nothing is pinned: no `pyproject.toml`, lockfile, `Makefile`, linter config or CI at the repo
  root. Dependencies are pandas, numpy, pyarrow and NautilusTrader.
- The datalake path is `../data/datalake/03_governed_lake/v2_parquet_lake`, relative to this
  repo, with the `ONE_BAR_LAKE_ROOT` environment variable as the override. It is resolved in
  `nautilus/series.py`.
- Never commit tokens (`githubToken.md`, `*.token`, `.env`), `audit/cache/`, `__pycache__/` or
  `.pi/`; all are gitignored and must stay that way. Rotate any token that appears in a
  transcript or plaintext file.

## Testing & QA

There is no pytest or unittest in this repo. The verification scripts are the test suite;
their exit status is the gate.

| Check | Command | Covers | Needs |
| --- | --- | --- | --- |
| engine fill semantics | `python3 -m nautilus.verify_semantics` | trigger-price entry, entry-bar-close exit, commission, daily cap | nothing (synthetic series) |
| fill contract | `python3 -m nautilus.fills_check` | undeclared fill, redeclared id, off-reference fill, duplicate print | nothing (synthetic series) |
| bar-driven trades | `python3 -m nautilus.backtest` then `python3 -m nautilus.crosscheck` | every engine trade vs independent pandas model | datalake |
| pandas audit | `python3 audit/one_bar_audit.py` then `python3 audit/verify_sim.py` | saved vs fresh trades, fill/stop/exit prices, daily cap | `audit/cache/` or network |
| vectorised equivalence | `python3 -m macro.verify_equivalence` | vectorised rule vs the pandas reference, trade by trade | datalake |
| import resolution | `python3 tools/check_imports.py` | every from-import resolves to a real name | nothing |

Known gaps: `crosscheck.py` reports a `status` column and never fails the process;
`verify_sim.py` fully re-derives only the first 200 trades per symbol; `verify_sim.py` hardcodes
the crypto window while `one_bar_audit.py` exposes `--crypto-start/--crypto-end`; deleting
`audit/cache/` shifts the Yahoo 60-day futures/ETF window and breaks the saved-vs-fresh
comparison.

Keep in sync when editing rule semantics:

- parameter table in `strategy/one_rule_one_bar.md` §3 ↔ `Params` defaults ↔
  `OneBarBreakoutConfig` defaults ↔ `nautilus/rule.py` (`RuleParams`) ↔
  `MARKETS[...].day_boundary_utc_hour` (the audit uses a UTC hour, the Nautilus side uses
  `day_boundary_tz` + `day_boundary_hour`);
- `ASSUMPTIONS` in `audit/one_bar_audit.py` ↔ `audit/results/assumptions.json` ↔ spec §2;
- the divergence table in spec §8 ↔ `nautilus/README.md` ↔ `one_bar_breakout.py` docstring —
