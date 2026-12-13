# Repository Guidelines

## Project overview

This workspace is a research bench for the "one rule, one bar" breakout strategy published by Breakout Trading Academy, plus three upstream Numerai clones kept as tooling. The workspace root is not a git repository, so run git commands with `git -C <dir>` or from inside the clone you mean.

The backtest engine in `onerule/` implements the strategy. The last section is the contract it implements, and it is the part not to reinterpret.

## Architecture and data flow

The three clones are independent. There is no workspace-level build, and each one installs and tests on its own.

`numerai-tools` is a pandas-only library. `numerai_tools/scoring.py` composes rank, gaussianize, neutralize and correlate into the tournament metrics. `numerai_tools/submissions.py` validates submission files per tournament. `numerai_tools/signals.py` computes churn and turnover. It has no CLI.

`numerai-cli` is a click CLI that deploys Numerai prediction nodes. `numerai/cli/__init__.py` builds the command groups. The `node` group resolves the model through `numerapi`, then `node config` runs Terraform, merges the provider output into `nodes.json` and registers the webhook. `node deploy` builds and pushes the Docker image, and `node test` triggers the webhook and polls cluster logs. API keys live in `$HOME/.numerai/.keys` with mode `0600`.

`example-scripts` holds the tutorial notebooks and an agent training framework. `python -m agents.code.modeling` calls `utils/cli.py:main`, which calls `utils/pipeline.py:run_training`. Config is a `CONFIG` dict executed with `runpy`. Its own `AGENTS.md` is authoritative for that directory, so read it instead of restating it here.

Across the three, `example-scripts` trains and produces predictions, `numerai-tools` scores and validates them, and `numerai-cli` deploys them.

## Key directories

| Path | Contents |
| --- | --- |
| `onerule/` | the backtest engine: `data.py` boundary, `calendar.py`, `domain.py`, `spec.py`, `execute.py` price rules, `engine.py` fold, `result.py`, `qa.py`, `fees.py`, `filters.py`, `scenarios.py`, `strategy.py`, `venues.py` |
| `strategy/` | the frozen inputs: `one_rule_one_bar.json`, `execution_scenarios.json` and `venues.json`, all fingerprinted into every result |
| `tests/` | engine and boundary tests, run with `python3 -m pytest tests -q` |
| `run_backtest.py` | the reproducible run: reads the vendor CSV and the frozen files, writes `results/` |
| `plot_matrix.py` | the matrix plots, read from `results/matrix.json` |
| `experiment.md` | the measured results, the data findings and the open questions |
| `numerai-tools/numerai_tools/` | scoring, submissions and signals modules, plus `py.typed` |
| `numerai-tools/tests/` | unittest classes run by pytest |
| `numerai-cli/numerai/cli/` | click commands, with `node/` for per-model subcommands and `util/` for docker, terraform, keys and files helpers |
| `numerai-cli/numerai/terraform/` | provider plans for `aws`, `azure` and `gcp` |
| `numerai-cli/numerai/examples/` | copyable node templates such as `tournament-python3` and `signals-python3` |
| `numerai-cli/tests/`, `numerai-cli/scripts/`, `numerai-cli/docs/` | unit tests, OS bootstrap scripts, per-provider guides |
| `example-scripts/numerai/agents/code/` | `modeling`, `data`, `metrics` and `analysis` packages |
| `example-scripts/numerai/agents/` | baseline and experiment configs, five `SKILL.md` workflows, unittest suite |
| `example-scripts/numerai/v6.0/` | downloaded datasets, gitignored, 4.4 GB locally |
| `example-scripts/cached-pickles/` | CI-committed example pickles |

## Development commands

The backtest engine, run from the workspace root

```bash
python3 -m pytest tests -q
python3 run_backtest.py
python3 plot_matrix.py
```

numerai-tools

```bash
poetry install --with dev
poetry run pytest
poetry run ruff check .
poetry run mypy .
```

numerai-cli

```bash
pip install .
pip install -r numerai/examples/signals-python3/requirements.txt
python -m unittest discover -s tests -v
```

example-scripts, run from `example-scripts/numerai/` or with `PYTHONPATH=numerai`

```bash
python -m agents.code.modeling --config <config_path>
python -m agents.code.analysis.show_experiment
python -m agents.code.data.build_full_datasets
.venv/bin/python -m unittest
```

## Code conventions and common patterns

- `numerai-tools` validates with a bare `assert` and a message, not an exception. Inputs must be sorted and NaN-free, and `rank_series` asserts the index is sorted. Typing uses `typing.List`, `Tuple` and `Optional` with `TypeVar` and `cast` to keep pandas return types.
- `numerai-cli` has no type hints. Modules import constants with `from numerai.cli.constants import *`. Failures print with `click.secho(..., fg="red")` and call `exit(1)`. Subprocess output is read through a threaded queue in `numerai/cli/util/docker.py`.
- `example-scripts` uses `from __future__ import annotations` and PEP 604 hints. Config is a plain dict. Invalid input raises `ValueError`. Heavy optional imports sit inside the branch that needs them.

## Important files

- `numerai-tools/pyproject.toml` holds the version, which is `0.7.2`, and the only dependency pins.
- `numerai-tools/.pre-commit-config.yaml` runs lint, type-check and test as `language: system` hooks.
- `numerai-cli/setup.py` declares version `1.1.8` and the `numerai=numerai:main` entry point.
- `numerai-cli/numerai/cli/constants.py` holds paths, `SIZE_PRESETS` and `DEFAULT_SETTINGS`.
- `example-scripts/AGENTS.md`, `example-scripts/numerai/AGENTS.md` and `example-scripts/numerai/agents/AGENTS.md` hold the tournament workflow.
- `env-numerai.md` at the workspace root holds plaintext Numerai API keys. See "Secrets".

## Runtime and tooling preferences

- `numerai-tools` needs Python 3.11 or newer and uses Poetry with a committed `poetry.lock`. CI tests Python 3.11 to 3.14 against three pandas ranges.
- `numerai-cli` installs with pip and has no root lockfile. CI runs Python 3.10 to 3.13, and the unit tests run only on 3.13. Terraform is pinned to `hashicorp/terraform:1.5.6`.
- `example-scripts` has no `pyproject.toml` or lockfile. CI pins Python 3.13. Local `__pycache__` files are `cpython-311`, so the local interpreter is 3.11.

## Testing and QA

- `numerai-tools` runs `poetry run pytest`, and CI adds `-W error::FutureWarning`. Fixtures seed `np.random.default_rng(0)`. No coverage threshold is configured.
- `numerai-cli` loads each example `predict.py` by path and patches pandas, lightgbm, joblib and numerapi. No coverage threshold is configured.
- `example-scripts` has two unittest files. The integration test trains the small baseline and asserts corr and BMC ranges. No coverage threshold is configured.

## Known hazards

- All three clones are shallow, so history before the clone point is unavailable.
- `numerai-cli` commands mutate `$HOME/.numerai` and create real cloud resources. `numerai node test` posts to the live webhook.
- `example-scripts` baseline configs set `"device_type": "gpu"` and `"n_jobs": 30`, so they fail without a GPU and 30 cores.
- `numerai_tools/submissions.py` mutates the DataFrame it receives, so pass a copy.

## Secrets

`env-numerai.md` holds two Numerai API key pairs in plaintext. Never commit it, never paste it into code, logs or a prompt, and add it to a `.gitignore` before running `git init` at the workspace root. `numerai-cli` keeps its own keys in `$HOME/.numerai/.keys`.

## Strategy contract

Source: https://breakouttradingacademy.com/one-rule-one-bar-algo-strategy/ by Tomas Nesnidal, published 2024-04-24. The embedded video is not text-accessible, so do not guess what it adds.

The implementation is `onerule/`, the frozen inputs are `strategy/one_rule_one_bar.json` and `strategy/execution_scenarios.json`, and `experiment.md` holds the measured results. The engine enforces the decisions below in types and transitions, not in comments.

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
