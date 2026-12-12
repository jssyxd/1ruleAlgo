# Refactor plan: making this repo hard for an agent to break

Status: **proposal for review. No production code has been changed.** Every number below was
measured on this machine on 2026-12-06; the scripts live in `/tmp/arch/` and §8 lists the
commands to re-run them.

Scope: `nautilus/`, `operator/`, `audit/`, `strategy/`, `results/`, and the repo-level tooling
that does not exist yet. `vendor/alphakiln/` is out of scope and stays byte-identical.

---

## 0. Read this first: there is uncommitted work in the tree

Another agent's work is in the working tree and is **not** mine to touch:

```
 M .gitignore  M README.md  M strategy/one_rule_one_bar.md
?? .audit/  ?? AGENTS.md  ?? .claude/
?? nautilus/{calibration,dod_check,gtd_probe,lookahead_check,okx_*,symbol_sweep,venue_specs}.py
?? nautilus/okx_data/  ?? operator/calibrated_e2e.py  ?? operator/factors/breakout_50_levels.py
?? results/{calibration,lookahead,okx,operator/calibrated,symbols}/
```

Two consequences for this plan:

1. **Every work unit below is additive or confined to the bar-driven stack**
   (`nautilus/{series,backtest,one_bar_breakout,crosscheck,verify_semantics}.py`,
   `operator/e2e.py`, `audit/`). Nothing in §4 edits an `okx_*`, `calibration`, `venue_specs`,
   `symbol_sweep`, `lookahead_check`, `dod_check`, `gtd_probe`, `AGENTS.md`, `README.md`,
   `.gitignore` or `strategy/` file.
2. **The OKX stack cannot run in a git worktree yet**, because `nautilus/okx_data/` (its committed
   snapshots) is untracked. All other paths are absolute (`LAKE_ROOT`) or derived from
   `__file__` (`operator/e2e.py:31`), so a worktree would work for everything else. Decide
   first: land the in-flight work, or run this plan in a worktree against the bar-driven stack
   only.

---

## 1. Where the evidence came from

| Source | Reachable? | What it gave |
| --- | --- | --- |
| `git log -p`, `git reflog` | yes | 7 commits, 3 of them code; the `git add -A` incident is visible in the reflog |
| This repo's session transcripts (`archive`/`history://`) | yes | 2 sessions, ~1,300 turns; every seed item below is quoted from them with a timestamp |
| `.audit/okx-redevelopment.tsv` (in-flight work's decision trail) | yes | 41 decision rows for the OKX stack, including 3 superseded rows and 4 open items |
| `vendor/alphakiln/` | source only | no git history here; used only to understand the harness contract |
| The `recall` skill | not run | `archive` reads the same transcripts directly, so `recall` would have been redundant |

The transcripts are the richest source: the repo's 7 commits are all *post-fix*, so `git log -p`
shows the code after every bug was already repaired. The mistakes themselves are only in the
transcripts and in the reflog.

---

## 2. Pitfall classes

Counts are **recurrences**, not "times someone noticed". A class is listed once it has happened
twice, except where a single occurrence has a cheap structural fix and an obvious repeat path.

| # | Class | Recurrences | Where it lives today |
| --- | --- | --- | --- |
| C1 | A check that reports but cannot fail the process | 3 of 6 verification surfaces | `crosscheck.py`, `dod_check.py`, `lookahead_check.py` |
| C2 | Cancel and replace split across two loops, no invariant | 1 (bar strategy) | `one_bar_breakout.py:146-170` |
| C3 | Silent fallback where a fact is missing | 3 sites | `one_bar_breakout.py:193,210`; `okx_breakout.py:421` |
| C4 | Fill role decided by a mutable id set | 1 proven, 83 trades affected | `one_bar_breakout.py:82,155,184` |
| C5 | Engine semantics assumed, then measured | 9 measured surprises | prose in `nautilus/README.md`, `AGENTS.md`, spec §8 |
| C6 | One fact copied into many places | 7 code sites + 2 doc sites + 2 `LAKE_ROOT` | see §2.6 |
| C7 | Data → instrument boundary spread over three functions | 2 bugs (precision, session) | `series.py:138`, `backtest.py:40,79` |
| C8 | A module API change breaks a caller with nothing to catch it | 3 | `operator/e2e.py`, `okx_report.py`, `okx_path.py` |
| C9 | `git add -A` sweeps another agent's work into a commit | 1 incident, 5 uses of the pattern | process |
| C10 | A subagent lands work and ends without a report | 1 of 8 spawns | process |
| C11 | Live secrets in the working tree | 2 files | `1ruleAlgoDeploy.md`, `githubToken.md` |
| C12 | Artifacts do not record what produced them | 2 | `results/nautilus_slip1/`, `crosscheck.csv` |

### 2.1 C1 — a check that reports but cannot fail

Evidence, measured:

```
$ python3 -m nautilus.crosscheck --series QQQ --results /tmp/arch/res   # one entry_fill_price corrupted by +0.01
   QQQ  1533  1533  1  36854.64  36854.64  MISMATCH
$ echo $?
0
```

`nautilus/dod_check.py` and `nautilus/lookahead_check.py` have **zero** `assert` statements and
**zero** `sys.exit` calls (`main()` only prints). `AGENTS.md` already names the crosscheck gap
under "Known gaps" — a rule with nothing enforcing it, which is a repeat by the `correct` skill's
definition. The three bugs in §2.2, §2.7 and §2.4 were all found by a human reading a CSV, not by
a failing process.

Fix level: **architecture, then test.** Architecture: the runner refuses to publish a results
directory unless the crosscheck and the guards have passed, so "run the backtest" and "have a
verified result" are one operation. Test: the three scripts exit non-zero. Types and lint cannot
express "this script's exit code is its contract".

### 2.2 C2 — cancel and replace split across two loops

The historical bug (transcript 2026-12-05T00:40:31Z, `nautilus/one_bar_breakout.py`) was:

```python
for side, order in resting.items():
    if side in desired and order.trigger_price == desired[side]:
        continue
    self._entry_order_ids.discard(str(order.client_order_id))
    self.cancel_order(order)          # cancels
for side, trigger in desired.items():
    if side in resting:               # <-- `resting` still holds the cancelled order
        continue                      # <-- so the replacement is never submitted
```

Reproduced on a 1,200-bar QQQ regular-hours slice (`/tmp/arch/e2_replace.py`):

| reconcile variant | engine trades | model trades | gross | cancels | submits | invariant violations |
| --- | --- | --- | --- | --- | --- | --- |
| current (`kept` set) | 87 | 87 | 1604.68 | 186 | 273 | 0 |
| historical (`side in resting`) | 85 | 87 | 1606.68 | 136 | 221 | **83** |
| naive churn (cancel+submit every bar) | 87 | 87 | 1604.68 | 1621 | 1708 | 0 |

The independent crosscheck sees only a 2-trade delta; the invariant "every side cancelled this
bar is resubmitted this bar" fires 83 times. **`nautilus/verify_semantics.py` passes with the
buggy reconcile** (measured: `PASS (trades=2 violations=0)`), because its synthetic series has a
flat 50-bar window, so the level never changes and the replace path never runs.

Fix level: **architecture + runtime invariant.** One function owns "make the resting entry orders
equal `desired`", so cancel and submit cannot be half-done; the invariant is asserted inside it.
A lint cannot see this statically (it depends on runtime order state); types cannot express it.

### 2.3 C3 — silent fallback where a fact is missing

```python
entry_reference_px=self._entry_triggers.pop(client_order_id, price)   # :193
exit_reference_px=self._exit_references.pop(position_id, price)       # :210
```

Measured consequence: on the full EMD frame with extended hours, **83 exit fills arrive with no
declared exit reference** (`_exit_references` is empty at fill time), and all 83 are recorded with
`exit_reference_px == exit_px`. The derived `slippage_ticks` column is therefore `0` for every
one of the 1,610 trades, including the 83 that are wrong by up to 3.3 points. The column that
exists to detect this defect cannot detect it.

`nautilus/okx_breakout.py:421` has the same shape in a different guise: an unrecognised fill does
`reason = self._exit_orders.pop(client_order_id, None)` and then `return` — the fill is dropped
silently, with no diagnostic.

Fix level: **types/contract.** Make the reference a required lookup (`[...]`, not `.pop(..., price)`)
so a missing reference raises, and make an unrecognised fill raise or increment a diagnostic
counter that the guards read. Architecture cannot remove the need; a test alone would only cover
the cases someone thought of.

### 2.4 C4 — fill role decided by a mutable id set

**Corrected after U4's verification.** The mechanism below was first diagnosed as a cancelled order
filling late. Two verification lanes measured it and found the real cause: an entry order that
**partially fills prints more than once**, and the old code discarded the order id on the first
fill, so the second print of the same order was classified as an **exit**. At base, 166 client
order ids printed more than once, and every one of the 83 misclassified trades has
`exit_client_order_id == entry_client_order_id`. The cancel path is real in the code but the engine
never fills a cancelled stop, so a check built on cancel cannot fail on this defect.

Measured on the full EMD frame with extended hours — all 83 mismatching trades have:

* `exit_order_type == entry_order_type == STOP_MARKET` (the "exit" is an entry stop),
* `exit_ts == entry_ts`,
* `exit_px == entry_px ± 1 tick`,
* no declared exit reference,
* 65 of 83 on flat bars (`open == high == low == close`), median bar volume **200** against a
  regular-hours median of **43,627**.

The independent model says the exit is the bar's close; the engine says entry ± 1 tick. Gross
differs by 36% (29,164.40 vs 45,736.45). This is not in the seed list — it surfaced from the
measurement in §5.

`nautilus/okx_breakout.py` already uses the right shape (role recorded at submission in
`_entry_orders` / `_exit_orders` dicts), which is the proof that the fix is viable.

Fix level: **architecture.** Role and reference are recorded at submission in an immutable map;
`on_order_filled` looks the order up and raises on an unknown id. Types cannot express "this set
must not be mutated by cancel"; a lint cannot see it.

### 2.5 C5 — engine semantics assumed, then measured

Nine measured surprises, none of them visible from the docs:

| # | Surprise | Evidence |
| --- | --- | --- |
| 1 | a stop-market fills at its trigger, never at the bar open | `verify_semantics.py:114` |
| 2 | an order submitted during a bar fills at that bar's close | `verify_semantics.py:115` |
| 3 | a contingent stop cannot hang off a stop-market entry | `nautilus/README.md` divergence table |
| 4-8 | five guessed `nautilus_trader` symbols do not exist: `BacktestVenueConfig`, `MakerTakerFeeModelConfig`, `FundingRate`, `BookOrder`, `OrderFactory` | 5 `ImportError`s between 07:12 and 07:22 on 2026-12-05 |
| 9 | `OneTickSlippageFillModel` re-prices stop entries | measured, §5.7 |

Surprise 9, measured on a 1,200-bar QQQ slice: **81.6% of entries fill at the entry bar's extreme
± 1 tick and only 2.3% fill at the trigger**; exits are exactly 1 tick. The model does not add one
tick of slippage to a stop entry, it replaces the trigger price with the bar's extreme. On the
committed `results/nautilus_slip1/` artifacts the entry deviation is a median of **274 to 5,501
ticks** and a maximum of **212,401 ticks**, with 96.7-99.0% of entries more than 2 ticks from the
trigger. Nothing flagged it: `results/nautilus_slip1/` has no `crosscheck.csv`, and
`verify_semantics` is not parameterised by `--slippage-ticks`.

Fix level: **test**, plus docs as the record. A table-driven semantics check over
`(exit_mode × slippage)` with a case that exercises the replace path; a `spikes/` convention for
"measure, do not assume". Architecture cannot change the engine; docs alone fail silently when
skipped, which is exactly how surprises 4-8 happened.

### 2.6 C6 — one fact copied into many places

`lookback = 50` and `max_entries_per_day = 2` exist in **seven** code sites and two documents:

```
nautilus/one_bar_breakout.py:61-62   config defaults
nautilus/backtest.py:245-246         literals passed into the config
nautilus/crosscheck.py:22-23         LOOKBACK / MAX_ENTRIES
nautilus/verify_semantics.py:91      literal
nautilus/okx_backtest.py:40,212      LOOKBACK + literal
nautilus/okx_breakout.py:57-58       config defaults
nautilus/lookahead_check.py:115      literal
strategy/one_rule_one_bar.md §3      parameter table
AGENTS.md                            "Keep in sync when editing rule semantics"
```

Two more copies of the same machine-local path: `nautilus/series.py:16` and
`nautilus/okx_path.py:30` both resolve
`../data/datalake/03_governed_lake/v2_parquet_lake`, overridable by `ONE_BAR_LAKE_ROOT`.

And `verify_semantics.py:57` builds a spec with `SERIES["ES"].__class__(...)`, a positional
construction that breaks the moment `SeriesSpec` gains a field.

`AGENTS.md` already lists the sync obligations; nothing enforces them, so they are repeats.

Fix level: **architecture** (one frozen `RuleParams` that every consumer takes) **+ a lint** that
fails when a new literal `50`/`2` appears in a strategy, runner, model or verifier. Types alone
cannot stop a literal; the lint's error names the object to use.

### 2.7 C7 — the data → instrument boundary is spread over three functions

`load_series` rounds the frame (`:144`), `nautilus_bars` rounds every bar again
(`backtest.py:89-92`), and `instrument_for` builds the instrument from two more fields
(`:41,48`). Both historical data bugs live here:

* **Precision.** An instrument built with 2 decimals silently rounded 4-decimal lake prices. The
  exact historical shape is now partly blocked by the engine
  (`ValueError: 'price_precision' of 2 was not equal to 'price_increment.precision' of 4`), but
  the realistic mistake — setting *both* to `2` / `"0.01"` — builds fine and rounds silently.
  Measured on a 1,200-bar QQQ slice: **623 of 1,200 bars (51.9%) change**, and only **57 of 87
  trade keys survive** (symmetric difference 60).
* **Session.** The regular-hours restriction is a `session_filter` string applied inside
  `load_series`, with no artifact recording what it dropped. Measured on the full frames: QQQ
  drops 28,053 of 47,631 bars (58.9%), SPY 28,134 of 47,712 (59.0%), EMD 4,735 of 24,273 (19.5%);
  the dropped bars' median volume is 38.7x, 60.2x and 25.6x lower than regular hours.

The blast radius of sub-penny prices, measured on the full frames (share of bars with at least
one sub-penny OHLC value): QQQ **30.1%**, SPY **29.6%**, EMD **24.1%**, ES and YM **0%**. The
original session reported 7.0-9.3% per column; any-column is the number that matters for a
rounding guard.

Fix level: **architecture.** One `prepare(spec) -> PreparedSeries` that loads, filters, rounds
once, builds the instrument, and asserts the three facts that were assumed. A lint cannot check a
data property; a test alone would only cover the series someone remembered.

### 2.8 C8 — a module API change breaks a caller with nothing to catch it

Three occurrences:

| When | Break | Consequence |
| --- | --- | --- |
| 2026-12-05T00:56:55Z | `from nautilus.backtest import load_bars` after the loader moved to `series.py` | operator `govern` stage, exit 3, `govern_failed` |
| 2026-12-05T07:55:52Z | `from nautilus.okx_path import build_bars` after a `sed` deleted it | OKX runner unusable |
| 2026-12-05T19:08Z | `okx_report.py` still imported `maker_gate`, deleted in U2 | `REPORT.md` could not be regenerated |

An import smoke test cannot cover the first one: `operator` is a **stdlib module**, so
`import operator.e2e` fails with `ModuleNotFoundError: __path__ attribute not found on 'operator'`.
The operator can only be run as a script (`python3 operator/e2e.py`, which works, rc 0). Only a
static check reaches it.

Fix level: **lint** (static cross-module name resolution, because `operator/` is unimportable)
**+ a smoke test** for `nautilus/`. Measured cost and effect in §5.2. Architecture would be
"delete the name collision", i.e. rename `operator/` — that is a real option and is listed as
work unit U8b, but it breaks every documented command and the in-flight `calibrated_e2e.py`.

### 2.9 C9 — `git add -A` sweeps another agent's work into a commit

Visible in the reflog:

```
93223a9 HEAD@{2026-12-06 16:14:14}: commit: Add per-trade execution detail CSVs, ...
b95b948 HEAD@{2026-12-06 16:13:54}: reset: moving to HEAD~1
e04c37a HEAD@{2026-12-06 16:13:00}: commit: Add per-trade execution detail CSVs, ...
```

`git diff --stat e04c37a 93223a9` is **105 files / 50,375 lines of deletions**: the swept commit
contained `AGENTS.md`, `.audit/okx-redevelopment.tsv`, every `okx_*.py`, `calibration.py`,
`venue_specs.py`, `symbol_sweep.py`, `results/{okx,calibration,lookahead,operator/calibrated,symbols}`
and the other agent's `.gitignore`, `README.md` and `strategy/` edits. It was undone with
`git reset --soft HEAD~1` plus selective `git restore --staged`, and re-committed as `93223a9`
(37 files, the committer's own).

`git add -A` appears in **5** bash calls in this project's transcripts. One caused the incident.

Fix level: **tooling/lint.** A pre-commit tree check that fails when staged paths fall outside an
allowlist, plus the harness's selective commit. No architecture or type fix exists for "a human
typed the wrong command".

### 2.10 C10 — a subagent lands work and ends without a report

One of the eight `task` spawns in this project (the AlphaKiln operator, 2026-12-04T17:13Z) ended
with no final message. Its 933-line `operator/e2e.py` and 99 KB `results/operator/e2e.json` were
on disk and unverifiable until the parent read the code and re-ran it. The re-run is how C8's
first occurrence surfaced — the parent had moved the loader after the subagent wrote against it.

Fix level: **docs/process**, and it is the weakest fix in this plan. Nothing in the repo can make
a subagent report. What the repo *can* do is make the deliverable self-verifying, which is what
U5 and U6 do: a run that cannot prove itself is not a run.

### 2.11 C11 — live secrets in the working tree

`1ruleAlgoDeploy.md` (640 bytes) holds a live OKX API key and an SSH root password. It was
untracked **and unignored**, so `git add -A` would have committed it. The other agent added it to
`.gitignore` — that line is still **uncommitted**, so the only thing protecting it is a working
tree edit. `githubToken.md` is ignored and safe. Both credentials still need rotation; gitignoring
a file stops a commit, not an exposure.

Fix level: **lint** (a secret-pattern scan plus a check that every untracked file matching a
credential pattern is covered by `.gitignore`).

### 2.12 C12 — artifacts do not record what produced them

* `results/nautilus_slip1/` contains `metrics.csv` and five `trades_*.csv` and **no**
  `crosscheck.csv` — the one variant whose numbers are unusable is the one variant nobody checked.
* `results/nautilus/metrics.csv` records `exit_mode` and `slippage_ticks` but not the git SHA, the
  lake fingerprint, the rule parameters, or any guard verdict.
* `crosscheck.csv`'s `series` column once held a trade key, because `compare()`'s loop variable
  shadowed its `key` parameter. Fixed before the first commit, but it is the same shape: a
  derived artifact with no assertion on its own shape.

Fix level: **architecture.** The runner writes `run.json` (parameters, git SHA, lake fingerprint,
guard verdicts) next to every results directory, and a results directory without one is not
accepted by the report stage.

---

## 3. Target architecture

### 3.1 Candidate A — guardrails on the current layout

Keep `series.py` / `backtest.py` / `one_bar_breakout.py` / `crosscheck.py` /
`verify_semantics.py` exactly where they are. Add:

* `tools/` — import lint, rule-constant lint, secret scan, pre-commit tree check;
* `checks/` — thin wrappers that make the three report-only scripts exit non-zero;
* `nautilus/guards.py` — a module the runner calls before writing artifacts.

No module moves, no new boundary objects, no signature changes.

**What A would cost.** The seven copies of the rule constants stay, and the data → instrument
boundary stays split across `load_series` / `nautilus_bars` / `instrument_for`. Every guard then
has to re-derive the same facts in a second place, so a guard and its owner can drift — which is
the exact failure mode that produced C6 and C7. Adding a series means touching four places to be
safe. Concretely: the historical fix for both the precision bug and the session bug was *adding a
field to `SeriesSpec`*, not adding a boundary. Under A the next agent adds the next field and the
next bug. A also leaves `verify_semantics` pinned to one configuration, so the variant surface
(`exit_mode`, `slippage_ticks`, and whatever the OKX stack adds) grows without checks.

### 3.2 Candidate B — contract-first: three owners

1. **`nautilus/rule.py` owns the rule.** One frozen `RuleParams` (lookback, max entries, session
   boundary, exit mode, stop, day boundary). Every strategy, runner, model and verifier takes it.
   No literals anywhere else; a lint fails on a new one.
2. **`nautilus/prepare.py` owns the data → engine boundary.** `prepare(spec, params) ->
   PreparedSeries` (frame + instrument + bar type + grid) and asserts the three facts that were
   assumed: rounding changed no bar, the price grid matches the instrument, the session filter
   dropped exactly what it claims.
3. **`nautilus/fills.py` owns the fill contract.** An order's role and its declared reference
   price are recorded at submission in an immutable map. An unknown fill and a missing reference
   are errors, not defaults.

Verification becomes a `checks/` package whose `require()` exits non-zero, and every results
directory carries `run.json` plus `guards.csv`.

**What B would cost.** It rewrites or moves four modules and touches every caller. The in-flight
OKX stack duplicates all three owners — `okx_backtest.LOOKBACK`, `okx_breakout`'s own config
defaults, `okx_path`'s own `LAKE_ROOT`, `okx_verify`'s own model — so it must either be migrated
or explicitly excluded with a dated lint exception. It is a larger diff to review, and it cannot
be exercised in a worktree until `nautilus/okx_data/` is committed.

### 3.3 Choice

**B, sequenced so that units U1-U4 are purely additive.** The three owners are exactly the three
places where the measured bugs live: constants (C6), boundary (C7), fills (C2/C3/C4). Each owner
carries its own assertion, so the guard cannot drift from the thing it guards. A's guards would be
re-derivations of facts that already have an owner.

If the operator wants a smaller first step, **stop after U6**: U1-U6 are additive, they make every
existing check able to fail, and they add the fill and boundary guards. What that leaves is C6's
duplication (7 sites) and C5's variant coverage — real, but bounded and visible, because the lints
in U2 and U7 will keep reporting them.

---

## 4. Sequenced work units

Each unit ends in a check that **fails on the real past mistake**, and the failure is quoted from a
measurement in §5. Units U1-U4 add files only.

### U0 — Freeze the boundary (no code)

Decide: land the in-flight work, or run this plan in a worktree against the bar-driven stack only.
Check: `git status --porcelain` lists no path that any later unit edits.

### U1 — Static cross-module import lint

Add `tools/check_imports.py`: for every `from <repo module> import <name>`, resolve the target
module and require the name to exist at its top level (submodule imports allowed). Wire it as the
first gate.

*Fails on:* the reconstructed `okx_report.py:19 from nautilus.okx_path import maker_gate` and
`operator/e2e.py:37 from nautilus.backtest import load_bars` — **both reported**, exit 1. The
second one is the one an import smoke test cannot see. Cost: **0.23 s** for 26 files, **0 findings**
on the current tree.

### U2 — One owner for the rule parameters

Add `nautilus/rule.py` with a frozen `RuleParams`; make `OneBarBreakoutConfig`, `run_series`,
`crosscheck.simulate` and `verify_semantics` take it. Add `tools/check_rule_params.py` that fails
on a literal `50` or `2` in a strategy, runner, model or verifier, with an error naming
`nautilus.rule.RuleParams`.

*Fails on:* the current tree — **7 sites** (§2.6).

### U3 — One owner for the data → engine boundary

Add `nautilus/prepare.py::prepare(spec, params) -> PreparedSeries`. It loads, filters, rounds once,
builds the instrument, and asserts:

* rounding to `price_precision` changed no bar (`assert not changed, "…use the data's precision"`),
* `Price.from_str(price_increment).precision == price_precision`,
* the session filter dropped exactly the bars outside the declared window, and records the counts.

*Fails on:* the 2-decimal instrument (623 of 1,200 QQQ bars change; 60 of 87 trade keys differ) and
on a dropped RTH filter (EMD: 83 model/engine price mismatches, gross 29,164.40 vs 45,736.45).
Guard cost: **184 µs** per 1,200 bars.

### U4 — One owner for the fill contract

Add `nautilus/fills.py`: `OrderRole` recorded at submission in an immutable map
(`client_order_id -> (role, reference_price, bar_ts)`); `on_order_filled` looks the id up and
raises on an unknown id; the reference lookup is required, not defaulted. Convert
`one_bar_breakout.py` and `okx_breakout.py:421`'s silent `return`.

*Fails on:* the 83 EMD extended-hours exits (all `STOP_MARKET` exits with no declared reference)
and the reconstructed replace bug.

### U5 — Checks that can fail

Add `checks/` with `require(condition, message)` that raises, and a `python3 -m checks` entry point
that runs every surface and exits non-zero. Convert `crosscheck.py`, `dod_check.py`,
`lookahead_check.py`. Additionally make `run_and_write` refuse to publish a results directory whose
crosscheck has not passed.

*Fails on:* `python3 -m nautilus.crosscheck` on a one-row-corrupted CSV — today it prints
`MISMATCH` and **exits 0**; after U5 it must exit non-zero.

### U6 — Artifact contract and the fill guard

Every results directory gets `run.json` (rule parameters, git SHA, lake fingerprint, guard
verdicts) and `guards.csv`. The guard: **every fill must be within 1 tick of its declared
reference price**, per leg, and every exit must have a declared reference.

*Fails on:* all five `results/nautilus_slip1/` CSVs (**11,365** entry violations, median 274-5,501
ticks, max 212,401) and on the EMD all-hours run (83 undeclared exit references). Clean on all ten
committed default and `next_bar_close` CSVs (0 violations), so it is not a noisy guard.

### U7 — Table-driven semantics check

Rewrite `verify_semantics.py` as a table over `(exit_mode × slippage_ticks)` plus a case whose
window changes so the replace path runs. Keep the hand-computed expectations.

*Fails on:* the buggy reconcile (today: `PASS`), on `next_bar_close` (today: 1 trade instead of 2,
so the check is silently pinned to the default), and on `slippage_ticks=1` (today: entry fills at
101.01 against a 100.00 trigger, 101 ticks).

### U8 — One lake root, one instrument builder

Move `LAKE_ROOT` to one module, overridable by `ALPHAKILN_LAKE_ROOT`, and have `okx_path.py` import
it. Add a lint that fails on a second hardcoded datalake path.

*Fails on:* the current tree — **2 copies**. Optionally (U8b) rename `operator/` so it stops
colliding with the stdlib module; this breaks every documented command and the in-flight
`calibrated_e2e.py`, so it is a separate decision.

### U9 — Commit and report protocol

Add `tools/check_tree.py`: before a commit, fail if any staged path is outside an allowlist or if
any untracked file matching a credential pattern is not gitignored. Add a report template that a
subagent must fill (what changed, what was run, what failed) so "no final message" leaves an
artifact.

*Fails on:* the reconstructed `e04c37a` state (105 foreign files staged) and on `1ruleAlgoDeploy.md`
if the uncommitted `.gitignore` line is reverted.

### U10 — Secret scan

`tools/check_secrets.py`: pattern scan over the working tree plus a gitignore-coverage check.

*Fails on:* `1ruleAlgoDeploy.md` and `githubToken.md` today (the first is only protected by an
uncommitted `.gitignore` line). Rotation of both credentials is an operator action, not a code
change.

---

## 5. Open questions, answered by experiment

Every question below was settled by a throwaway script in `/tmp/arch/`. No question is deferred.

### 5.1 Does the crosscheck fail the process on a real mismatch?

**No.** One `entry_fill_price` corrupted by `+0.01` in a copy of `results/nautilus/trades_QQQ.csv`:
`mismatched_trades=1`, `status=MISMATCH`, **exit code 0**, run time 1.44 s.

### 5.2 Would a static import lint have caught the historical breaks, and what does it cost?

**Yes, both of them.** On a `/tmp` copy with `maker_gate` deleted from `okx_path.py` and
`load_bars` imported from `nautilus.backtest` in `operator/e2e.py`:

```
nautilus/okx_report.py:19  `from nautilus.okx_path import maker_gate` -> name not defined
operator/e2e.py:37         `from nautilus.backtest import load_bars`  -> name not defined
```

exit 1. On the real tree: 26 files, **0 findings, 0.23 s**. An import smoke test over the 19
`nautilus` modules takes **1.04 s** and also catches the first break, but it **cannot reach
`operator/`** at all (`import operator.e2e` → `ModuleNotFoundError: __path__ attribute not found on
'operator'`). Both are cheap enough to be a pre-commit gate.

### 5.3 Does `verify_semantics` catch the replace bug?

**No.** With the historical reconcile substituted into the strategy, the script's own ten assertions
all pass (`PASS (trades=2 violations=0)`). Its synthetic series is 50 identical flat bars, so the
50-bar high never changes and the cancel/replace path never executes. The check has **zero**
coverage of the code path where the bug lives.

### 5.4 Does `verify_semantics` cover the variants?

**No, and it would fail if it were parameterised.** With `exit_mode="next_bar_close"` the
assertions fail (`expected two round trips, got 1`); with `slippage_ticks=1` they fail (`entry must
fill at the trigger, got 101.01`, i.e. **101 ticks**). It is pinned to the default configuration,
so `next_bar_close` is covered only by the crosscheck and `slip1` by nothing.

### 5.5 How visible is the replace bug, and how sensitive is the proposed invariant?

On a 1,200-bar QQQ regular-hours slice: **83 of 1,200 bars** violate "every side cancelled this bar
is resubmitted this bar"; the trade-count crosscheck sees a delta of **2** (85 vs 87) and a gross
difference of $2.00. The invariant is ~40x more sensitive than the artifact-level check, and it is
free.

### 5.6 What does the order-churn optimisation actually buy?

| slice | reconcile | µs/bar | cancels | submits |
| --- | --- | --- | --- | --- |
| 1,200 bars | keep resting | 483-802 | 186 | 273 |
| 1,200 bars | naive churn | 1,244-2,435 | 1,621 | 1,708 |
| 6,000 bars | keep resting | 559 | 984 | 1,474 |
| 6,000 bars | naive churn | 1,554 | 7,898 | 8,388 |

**2.6-2.8x**, roughly linear; under 5-way parallel load on this 5-CPU box, 4.1-7.2 s vs 21.2-24.4 s
per process (**3.4x**). Extrapolated to 47,631 bars: 38 s vs 116 s. **The historical 13x
(12 min → 54 s) did not reproduce** — see §6.

### 5.7 Why does `OneTickSlippageFillModel` produce hundreds of ticks?

Measured on a 1,200-bar QQQ slice: **81.6%** of entries fill at the entry bar's extreme ± 1 tick,
**2.3%** fill at the trigger, exits are exactly 1 tick. On the committed artifacts the entry
deviation is a median of 274-5,501 ticks and a maximum of 212,401, with 96.7-99.0% of entries more
than 2 ticks out. The model does not add a tick to a stop entry; it replaces the trigger price with
the bar's extreme. The default run has 0 deviation on every leg, so the `slippage_ticks` column is
usable only when the fill model is off.

### 5.8 Is the 2-decimal instrument mistake still reproducible?

**Partly.** Nautilus 1.221.0 raises `ValueError: 'price_precision' of 2 was not equal to
'price_increment.precision' of 4`, so the exact historical shape is blocked. Setting both to
`2` / `"0.01"` builds and rounds silently: **623 of 1,200 bars change (51.9%)** and only **57 of 87
trade keys survive**. The data-side guard ("rounding changed no bar") costs **184 µs** per 1,200
bars and reports 0 violations at the correct precision.

### 5.9 How much of the data is sub-penny, and how much does the session filter drop?

| series | rows | any sub-penny OHLC | outside RTH | median volume outside RTH | median volume inside RTH |
| --- | --- | --- | --- | --- | --- |
| QQQ | 47,631 | 30.1% | 28,053 (58.9%) | 71,528 | 2,756,585 |
| SPY | 47,712 | 29.6% | 28,134 (59.0%) | 61,876 | 3,726,361 |
| EMD | 24,273 | 24.1% | 4,735 (19.5%) | 1,704 | 43,627 |
| ES | 90,448 | 0% | — (filter `all`) | — | — |
| YM | 90,530 | 0% | — (filter `all`) | — | — |

Per-column sub-penny shares measured in the original session were 7.0% (QQQ open) to 9.3% (QQQ
high); any-column is the number a rounding guard needs.

### 5.10 Is the regular-hours restriction still load-bearing?

**Yes for EMD, no for QQQ.** Full-length runs against the independent model:

| series | filter | bars | flat bars | trades | price mismatches | gross engine | gross model |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EMD | all | 24,273 | 1,628 | 1,610 | **83** | 29,164.40 | 45,736.45 |
| EMD | rth | 19,538 | 2 | 1,444 | 0 | 41,889.94 | 41,889.94 |
| QQQ | all | 47,631 | 3 | 2,449 | 0 | 2,863.43 | 2,863.43 |
| QQQ | rth | 19,578 | 0 | 1,533 | 0 | 36,854.64 | 36,854.64 |

The 83 EMD mismatches reproduce exactly (5.2% of trades, 36% of gross). The `session_filter`
caveat strings in `series.py` are therefore accurate for EMD and **stale for QQQ** — QQQ's
extended-hours bars agree with the model perfectly. That is a documentation defect the plan should
fix: the filter is a declared data policy, not a correctness crutch, and the caveat should say
which series actually need it.

### 5.11 What exactly are the 83 EMD mismatches?

All 83: `exit_order_type == entry_order_type == STOP_MARKET`, `exit_ts == entry_ts`,
`exit_px == entry_px ± 1 tick`, **no declared exit reference** (`_exit_references` empty at fill
time), 65 of 83 on flat bars, median bar volume 200. Instrumented directly: **1,527 exit fills had
a declared reference, 83 did not**, and all 1,610 trades record `exit_reference_px == exit_px`.
The mechanism is C4: a resting entry stop whose id was already discarded from `_entry_order_ids`
filled anyway and was classified as an exit.

### 5.12 Does the "fill within 1 tick of the declared reference" guard work on real artifacts?

**Yes, and it is quiet.** Across the ten committed default and `next_bar_close` CSVs: **0
violations** on both legs. Across the five `results/nautilus_slip1/` CSVs: **11,365 entry
violations**, 0 exit violations.

**Corrected after U4 landed.** The EMD all-hours run no longer produces 83 mismatches. With U4 in
place it completes with 1610 trades, 0 records whose exit leg is the entry order, and 0 legs whose
recorded role differs from the declaration. The earlier prediction that the guard would fire 83
times through a missing reference was wrong on both counts: the run does not abort, and the
mechanism was never a missing reference.

### 5.13 How many verification surfaces can actually fail?

Three of six. `verify_semantics.py` (10 asserts), `okx_verify.py` (11) and `okx_backtest.py` (8)
can fail. `crosscheck.py`, `dod_check.py` and `lookahead_check.py` have **0 asserts and 0
`sys.exit` calls**.

### 5.14 Can the operator be imported or run?

`python3 -m operator.e2e` fails (`ModuleNotFoundError: __path__ attribute not found on 'operator'`
— `operator` is a stdlib module). `python3 operator/e2e.py --help` works (rc 0) because the script
inserts `PROJECT_ROOT` into `sys.path` at `operator/e2e.py:31-33`. So the operator is reachable
only as a script, which is why only the static lint (U1) can guard its imports.

---

## 6. What I could not verify

* **The 13x speedup.** The historical claim is 12 minutes → 54 s on 47,631 QQQ bars. I measured
  2.6-3.4x. The pre-optimisation code is not in git (the first `nautilus/` commit already contains
  the optimisation), so I could not reproduce the slow path exactly. The direction is confirmed;
  the magnitude is not. `[INFERENCE]` the historical run also used `--jobs 5` while a subagent was
  running, which would inflate wall time — untested.
* **Whether the 83 EMD exits are an engine defect or a strategy defect.** The misclassification is
  proven (C4). Why a cancelled order still filled is inside Nautilus's matching core and I did not
  trace it.
* **The in-flight OKX stack was read, not executed.** Its constant duplication
  (`okx_backtest.LOOKBACK`, `okx_breakout` defaults, `okx_path.LAKE_ROOT`) is counted from source.
  I did not run `okx_backtest`, `okx_verify`, `lookahead_check`, `dod_check` or `calibrated_e2e`.
* **The operator end to end.** `operator/e2e.py` needs the AlphaKiln harness interpreter
  (`/tmp/ak-smoke/bin/python`); I did not run the `govern` or `causal` stages, so
  `results/operator/e2e.json` is unverified against the current tree.
* **A git worktree.** All paths are absolute or derived from `__file__`, so a worktree should work
  for the bar-driven stack, but `nautilus/okx_data/` is untracked, so the OKX stack would not run
  there. I did not create a worktree (it mutates `.git`).
* **The full 5-series backtest and the audit.** I ran slices (1,200 / 3,000 / 6,000 bars) and two
  full-length single-series runs (EMD, QQQ). The committed `results/nautilus/metrics.csv` was read,
  not regenerated.
* **The `recall` skill** was not run; `archive` reads the same transcripts.
* **Whether `results/nautilus/crosscheck.csv` still matches a fresh run.** It says `match` for all
  five series; I reproduced the QQQ row only.

---

## 7. Rule table (to be appended to `AGENTS.md` when the units land)

`AGENTS.md` is the other agent's uncommitted file, so this table is proposed, not applied.

| Rule | Enforced by |
| --- | --- |
| Never import a name from a repo module without checking it exists | U1 `tools/check_imports.py` |
| Never write a rule parameter as a literal | U2 `tools/check_rule_params.py` |
| Never build an instrument or round a frame outside `prepare()` | U3 assertions in `nautilus/prepare.py` |
| Never let a fill arrive without a declared role and reference | U4 `nautilus/fills.py` |
| A verification script that cannot exit non-zero is not a check | U5 `checks/require` |
| A results directory without `run.json` and a passing `guards.csv` is not a result | U6 |
| Engine behaviour is measured, not assumed; every measurement becomes a case in `verify_semantics` | U7 |
| One lake root, one instrument builder | U8 |
| Never `git add -A`; stage an explicit allowlist | U9 `tools/check_tree.py` |
| No credential file in the tree without a gitignore entry and a rotation ticket | U10 `tools/check_secrets.py` |

---

## 8. Reproducing the measurements

```shell
# data properties: sub-penny share, session-filter drop, volume medians
python3 /tmp/arch/e1_data.py

# replace bug vs current vs naive churn; invariant violations; µs/bar
python3 /tmp/arch/e2_replace.py 1200

# does verify_semantics catch the replace bug or the variants?
python3 /tmp/arch/e3_semantics.py

# OneTickSlippageFillModel mechanism; precision 2 vs 4 on a slice
python3 /tmp/arch/e4_slip_prec.py
python3 /tmp/arch/e5_prec.py

# churn cost at 1,200 and 6,000 bars, and under 5-way load
python3 /tmp/arch/e6_perf.py
python3 /tmp/arch/e7_par.py fixed        # and naive_churn

# extended hours vs regular hours, full length, against the independent model
python3 /tmp/arch/e9_rth_full.py

# the 83 EMD mismatches, characterised
python3 /tmp/arch/e10_flat.py

# static import lint: clean on the repo, fails on the reconstructed breaks
python3 /tmp/arch/import_lint.py .
python3 /tmp/arch/import_lint.py /tmp/arch/repo

# crosscheck exit code on a real mismatch
python3 -m nautilus.crosscheck --series QQQ --results /tmp/arch/res; echo $?
```

All scripts are read-only on the repo. `/tmp/arch/repo` is a copy of `nautilus/` and `operator/`
with the two historical import breaks reintroduced.
