# Repository Guidelines

## Project Overview

Independent audit and reproducible backtests of the **One Rule, One Bar** 30-minute breakout
rule (50-bar high/low breakout, next-bar-open exit, fixed-dollar stop, max 2 entries/day).
The repo contains no code or data from the original strategy; it contains the spec, three
independent implementations, and their verification scripts.

Three implementations of the same rule, deliberately not sharing code:

| Implementation | Engine | Entry/exit model | Data |
| --- | --- | --- | --- |
| `audit/` | plain pandas/numpy | bar-level fills (`max(open, HH)`, `open[t+1]`) | Binance Vision + Yahoo, cached in `audit/cache/` |
| `nautilus/` | NautilusTrader, bar-driven | stop order fills at trigger, exit fills at entry-bar close | datalake governed parquet |
| `nautilus/okx_*.py` | NautilusTrader, quote-driven | OKX microstructure: book-walk fills, maker queue, funding, margin | datalake 30m QQQUSDT + OKX public snapshots |

`strategy/one_rule_one_bar.md` is the authoritative spec; every value the published rule leaves
undefined is recorded there, and changing any of them changes the headline numbers.

## Architecture & Data Flow

```mermaid
flowchart LR
  spec["strategy/one_rule_one_bar.md"] --> audit["audit/one_bar_audit.py"]
  spec --> strat["nautilus/one_bar_breakout.py"]
  spec --> okx["nautilus/okx_breakout.py"]
  lake[("datalake governed parquet")] --> prepare["nautilus/prepare.py"]
  lake --> path["nautilus/okx_path.py"]
  okxdata[("nautilus/okx_data/*.json")] --> okxspecs["nautilus/okx_specs.py"]
  series["nautilus/series.py"] --> prepare
  prepare --> backtest["nautilus/backtest.py"]
  series --> backtest
  path --> okxrun["nautilus/okx_backtest.py"]
  okxspecs --> okxrun
  okxdata --> fill["nautilus/okx_fill.py"]
  fill --> okxrun
  strat --> backtest
  okx --> okxrun
  audit --> auditres["audit/results/"]
  backtest --> nautres["results/nautilus/"]
  okxrun --> okxres["results/okx/"]
  operator["operator/e2e.py"] --> backtest
  operator --> vendor["vendor/alphakiln (untouched)"]
```

- `nautilus/series.py` is the single registry of which datalake proxy stands in for which
  requested market (`ES`, `EMD`, `YM`, `QQQ`, `SPY`) and what economics apply to it.
- `operator/e2e.py` is the only orchestrator: `catalog → govern → causal → backtest → report`,
  each stage recording the real argv, exit code and parsed output into `results/operator/e2e.json`.
- `vendor/alphakiln/` is an unmodified upstream snapshot (Apache-2.0); only `operator/` imports it.

## Key Directories

| Path | Purpose |
| --- | --- |
| `strategy/` | Rule spec, project decisions for undefined items, parameter and stop-conversion tables |
| `audit/` | pandas audit, sensitivity variants, self-verifier, published-number arithmetic |
| `audit/results/`, `audit/cache/` | committed outputs; gitignored download cache |
| `nautilus/` | NautilusTrader strategy, runner, semantic probe, crosscheck, series registry |
| `nautilus/okx_*.py` | OKX simulation: specs loader, quote-path builder, depth fill model, strategy, runner, verifier, data fetcher |
| `nautilus/okx_data/` | committed OKX public snapshots (instrument, fees, tiers, book, funding, 30m candles) |
| `operator/` | end-to-end driver, lake probe, DuckDB inspector, `factors/breakout_50.py` |
| `results/` | committed backtest outputs per implementation |
| `vendor/alphakiln/` | upstream snapshot; never edit, never nest a git repo inside it |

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

# OKX simulation
python3 -m nautilus.okx_fetch                     # refresh nautilus/okx_data/ from OKX public REST
python3 -m nautilus.okx_backtest --out results/okx
python3 -m nautilus.okx_verify --out results/okx  # re-derive every fill without the engine
python3 -m nautilus.okx_report --out results/okx  # write results/okx/REPORT.md

# orchestration
python3 operator/e2e.py --series ES EMD YM QQQ SPY
python3 -m operator.probe --series QQQ
```

Smoke-test a change on a slice before a full run: `python3 -m nautilus.okx_backtest --bars 400
--variants taker_stop --out /tmp/okx_smoke`, then `python3 -m nautilus.okx_verify --bars 400
--out /tmp/okx_smoke`.

## Code Conventions & Common Patterns

- `from __future__ import annotations` first line of every module; stdlib imports, then
  `numpy`/`pandas`, then `nautilus_trader`, then project modules.
- Module-level `UPPER_SNAKE` constants; `snake_case` functions; `CapWords` classes; private
  strategy state prefixed `_`; CSV/JSON keys `snake_case`.
- Config is a frozen dataclass (`SeriesSpec`, `Params`, `Market`, `Variant`, `PathSpec`) or a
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
  and `nautilus/okx_verify.py` deliberately duplicate rule logic so a match means the engine did
  what the rule asks, not that two copies of one mistake agree.
- Strategy state: `deque(maxlen=lookback)` for the window, dicts keyed by
  `str(client_order_id)` / `str(position_id)`, and a `diagnostics` counter dict surfaced into
  metrics.
- Engine facts worth remembering (measured, not assumed): the venue processes a data element
  **before** the strategy sees it, so fills arrive before the quote that caused them; a resting
  stop-market fills at its trigger price unless a `FillModel` returns a simulated book; orders
  submitted during a data step are drained at the end of that step and fill against that same
  book; `GTD` expiry is honoured when `support_gtd_orders=True`; `bar_execution=False` still
  delivers bars to the strategy without moving the market.
- Docs: repo-level prose is Chinese (`README.md`, `strategy/`, `operator/README.md`); code
  docstrings, comments and `nautilus/README.md` are English. No formatter or linter is
  configured, so match the surrounding style rather than reformatting.

## Important Files

| File | Why it matters |
| --- | --- |
| `strategy/one_rule_one_bar.md` | authoritative spec; §2 lists every project-chosen value, §8 the engine divergences |
| `audit/one_bar_audit.py` | reference implementation; `Params`, `MARKETS`, `simulate()`, 12 variants |
| `audit/verify_sim.py` | re-derives published trades from raw bars and asserts equality |
| `nautilus/one_bar_breakout.py` | bar-driven strategy; `TradeRecord`, `OneBarBreakoutConfig` |
| `nautilus/backtest.py` | venue and engine setup, `metrics()`, parallel driver, artifact writer |
| `nautilus/series.py` | `LAKE_ROOT`, `SERIES` — proxy registry and economics |
| `nautilus/prepare.py` | lake loading, price rounding, session filter, instrument and bar construction |
| `nautilus/crosscheck.py` | independent pandas model vs engine CSVs, writes `crosscheck.csv` |
| `nautilus/verify_semantics.py` | self-contained engine-semantics assertions on a synthetic series |
| `nautilus/okx_specs.py` | OKX contract, fee, margin-tier, depth and funding facts |
| `nautilus/okx_path.py` | bars → synthetic quote stream (declared intrabar assumption) |
| `nautilus/okx_fill.py` | `OkxDepthFillModel`: book-walk taker fills, maker queue gate |
| `nautilus/okx_breakout.py` | quote-driven strategy; exits only ever come from a filled entry |
| `nautilus/okx_backtest.py` | variants, metrics, per-trade CSV, invariant assertions |
| `nautilus/okx_verify.py` | engine-free re-derivation of every fill |
| `nautilus/okx_report.py` | renders `results/okx/REPORT.md` (rules, calibration, variants, trade table) |
| `nautilus/okx_fetch.py` | refreshes `nautilus/okx_data/` from OKX public REST |
| `operator/e2e.py` | stage driver and `results/operator/e2e.json` envelope |

## Runtime/Tooling Preferences

- Two interpreters are in play and neither is created by the repo:
  - `python3` (currently `/home/da/.venv`, Python 3.11) carries **NautilusTrader 1.221.0**;
    use it for `nautilus/*` and `operator/*`.
  - `HARNESS_PYTHON` (default `/tmp/ak-smoke/bin/python`, override with `ALPHAKILN_PYTHON`)
    runs the vendored AlphaKiln harness and `operator/inspect_db.py` (needs `duckdb`).
- Nothing is pinned: no `pyproject.toml`, lockfile, `Makefile`, linter config or CI at the repo
  root. Dependencies are pandas, numpy, pyarrow and NautilusTrader.
- The datalake path is `../data/datalake/03_governed_lake/v2_parquet_lake`, relative to this
  repo, with the `ONE_BAR_LAKE_ROOT` environment variable as the override. It is resolved in
  `nautilus/series.py`, `nautilus/okx_path.py` and `nautilus/calibration.py`.
- Never commit tokens (`githubToken.md`, `*.token`, `.env`), `audit/cache/`,
  `results/operator/{marketdb,harness}/`, `__pycache__/` or `.pi/`; all are gitignored and must
  stay that way. Rotate any token that appears in a transcript or plaintext file.
- `vendor/alphakiln/` must stay byte-identical to upstream; its `LICENSE`/`NOTICE` stay verbatim
  and `vendor/alphakiln/{AGENTS,CLAUDE}.md` govern upstream work, not this repo.

## Testing & QA

There is no pytest or unittest outside `vendor/`. The verification scripts are the test suite;
their exit status is the gate.

| Check | Command | Covers | Needs |
| --- | --- | --- | --- |
| engine fill semantics | `python3 -m nautilus.verify_semantics` | trigger-price entry, entry-bar-close exit, commission, daily cap | nothing (synthetic series) |
| bar-driven trades | `python3 -m nautilus.backtest` then `python3 -m nautilus.crosscheck` | every engine trade vs independent pandas model | datalake |
| pandas audit | `python3 audit/one_bar_audit.py` then `python3 audit/verify_sim.py` | saved vs fresh trades, fill/stop/exit prices, daily cap | `audit/cache/` or network |
| OKX fills | `python3 -m nautilus.okx_backtest` then `python3 -m nautilus.okx_verify` | entry/exit price and timestamp, fees, exit bar, funding | datalake + `nautilus/okx_data/` |
| end-to-end | `python3 operator/e2e.py --series ...` | catalog/govern/causal/backtest/report envelope | datalake + both interpreters |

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
  re-measure with a throwaway spike instead of assuming;
- `README.md` 重跑 commands ↔ each script's docstring `Run:` line, and the
  "五个序列全部一致" claim ↔ `results/nautilus/crosscheck.csv`.
