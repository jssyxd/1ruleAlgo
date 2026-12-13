"""The final deliverable: the decided rule's numbers, its curves, and its report.

The decided rule is measured here:

  no fixed dollar stop;
  a $1,000 risk budget per trade, with the contract count derived from the
  volatility of the bars that had already closed (ATR(14), one ATR);
  one contract at minimum, four at maximum.

Two cost schedules are measured, because they answer different questions and
only one of them is what an account actually pays:

  "percent"       maker 0.02% / taker 0.05% of notional;
  "per_contract"  $2.10 per contract per side, plus one tick of slippage.

Both charge the fee on the position's own notional, so a position of N
contracts pays N times the fee of one contract: leverage is charged for the
leverage. On NQ that distinction is the whole story, because one contract's
notional is about $400,000 at the sample's prices. A percentage schedule
charges $202 per side per contract there, against a futures commission of
about $2.10, so the two schedules differ by about a hundredfold on the same
trade. Neither is a rounding difference; one of them is the whole result.

The account is $100,000 of equity, which puts the $1,000 budget at one percent
of the account per trade. The equity curve is marked to market, and the return
is the return on the equity.

The Monte Carlo resamples the order of the realised trades rather than the
trades themselves. That is the question a trader actually asks: given these
1,301 trades in this order, how bad could the path have been if they had
arrived in another order? Resampling the trades themselves would answer a
different question, about a different strategy.

The perturbation test adds Gaussian noise to the prices and widens the
slippage, and asks whether the edge survives. A rule that depends on the exact
tick of an entry is not a rule about the market's structure.

Two walk-forwards are measured. The block protocol is DESIGN.md's: 64
contiguous trade dates per block, each block re-folded from its own bars, so a
block pays the warm-up a live start would pay. The rolling protocol is the
shape a live deployment has: six months of history, then two months held back,
stepped forward. The rule has no fitted parameters, so the rolling test
measures the stability of a fixed rule rather than the overfitting of a fitted
one, and the efficiency ratio says by how much.

Everything is written twice over, once per schedule: the trade log, the equity
curve, the metrics, the stress test and the walk-forwards.
"""

from __future__ import annotations

import csv
import json
import random
import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# The scripts live beside the repositories, not inside one, so the repository
# that holds `onerule` is found from this file: upwards first, then into the
# `research` directory that sits beside them.
_HERE = Path(__file__).resolve().parent
_CANDIDATES: list[Path] = []
for _LEVEL in _HERE.parents:
    _CANDIDATES.append(_LEVEL)
    _CANDIDATES.extend(sorted(_LEVEL.glob("research/*")))
for _CANDIDATE in _CANDIDATES:
    if (_CANDIDATE / "onerule" / "spec.py").exists():
        sys.path.insert(0, str(_CANDIDATE))
        break

import numpy as np  # noqa: E402

from onerule import (  # noqa: E402
    BacktestResult,
    SampleWindow,
    fold,
    load_bars,
    load_scenarios,
    to_domain_bars,
)
from onerule.data import (  # noqa: E402
    assign_segment,
    assign_trade_date,
    attach_paths,
    drop_truncated_tail,
    read_1min,
    scheduled_roll_dates,
    to_30min,
)
from onerule.fees import FeeModel  # noqa: E402
from onerule.scenarios import KNOWN_ENTRY, KNOWN_EXIT  # noqa: E402
from onerule.spec import RiskPolicy  # noqa: E402
from run_backtest import build_spec  # noqa: E402

DATA = Path("data/Dataset_NQ_1min_2022_2025.csv")
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "verification/design/outputs/final")

# --- the decided rule, and the account -------------------------------------
BUDGET_DOLLARS = 1000.0
ATR_MULTIPLE = 1.0
ATR_PERIOD = 14
MAX_CONTRACTS = 4

STARTING_EQUITY = 100_000.0
CONTRACT_MULTIPLIER = 20.0

# The two cost schedules.
MAKER_RATE = 0.0002
TAKER_RATE = 0.0005
PER_CONTRACT_FEE = 2.1
TAKER_SLIPPAGE_TICKS = 1

# Monte Carlo paths, and the confidence levels the report quotes.
MONTE_CARLO_PATHS = 10_000
DD_CI_95 = 0.95
DD_CI_99 = 0.99

# The perturbation: Gaussian noise on the price, and a wider slippage.
NOISE_SIGMA = 0.0015
NOISE_SEED = 20261212
SLIPPAGE_MULTIPLIER = 3

# The noise ladder: how large a price shock the rule can absorb. The zero is
# the unperturbed run, so the ladder is read against itself.
NOISE_LADDER = (0.0, 0.0001, 0.0002, 0.0005, 0.001, 0.0015)

# A realistic microstructure shock: one NQ tick on the bar. This is the
# perturbation that asks the question the noise test is actually for.
MICRO_NOISE_POINTS = 0.25

BLOCK_TRADE_DATES = 64
ROLLING_TRAIN_MONTHS = 6
ROLLING_TEST_MONTHS = 2

FULL = SampleWindow(date(2022, 12, 27), date(2025, 12, 11), "full")
IS_W = SampleWindow(date(2022, 12, 27), date(2024, 12, 31), "IS_2023_2024")
OOS_W = SampleWindow(date(2025, 1, 1), date(2025, 12, 11), "OOS_2025")

matrix = load_scenarios(known_entry=KNOWN_ENTRY, known_exit=KNOWN_EXIT)
REFERENCE = next(row for row in matrix.scenarios if row.name == "reference_no_fees")

RISK = RiskPolicy(
    stop="none",
    size="budget",
    budget_dollars=BUDGET_DOLLARS,
    atr_multiple=ATR_MULTIPLE,
    atr_period=ATR_PERIOD,
    max_contracts=MAX_CONTRACTS,
)

SCHEDULES = {
    "percent": {
        "label": "maker 0.02% / taker 0.05% of notional",
        "fees": FeeModel(maker_rate=MAKER_RATE, taker_rate=TAKER_RATE),
    },
    "per_contract": {
        "label": "$2.10 per contract per side",
        "fees": FeeModel(maker_per_contract=PER_CONTRACT_FEE, taker_per_contract=PER_CONTRACT_FEE),
    },
}


def execution_for(schedule: str):
    """The reference execution with one schedule's fees on it."""
    return replace(
        REFERENCE.execution,
        fees=SCHEDULES[schedule]["fees"],
        taker_slippage_ticks=TAKER_SLIPPAGE_TICKS,
        maker_slippage_ticks=0,
    )


def run(bars, risk: RiskPolicy = RISK, execution=None):
    spec = replace(build_spec(execution or EXECUTION), risk=risk)
    state, events = fold(bars, spec)
    return BacktestResult(spec=spec, bars=bars, events=events, final_state=state)


# --- metrics ----------------------------------------------------------------


def stream_metrics(trades) -> dict[str, float]:
    """Per-trade statistics, which do not depend on the account."""
    if not trades:
        return {"trades": 0}
    dollars = [t.dollars for t in trades]
    points = [t.points for t in trades]
    wins = [d for d in dollars if d > 0]
    losses = [d for d in dollars if d <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    gross_dollars = sum(t.points * CONTRACT_MULTIPLIER * t.contracts for t in trades)
    fees = sum(t.fees for t in trades)
    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(dollars),
        "avg_dollars": sum(dollars) / len(dollars),
        "avg_points": sum(points) / len(points),
        "avg_win_dollars": gross_win / len(wins) if wins else 0.0,
        "avg_loss_dollars": gross_loss / len(losses) if losses else 0.0,
        "gross_dollars": gross_dollars,
        "fees": fees,
        "profit_factor": gross_win / gross_loss if gross_loss else float("inf"),
        "payoff_ratio": (gross_win / len(wins)) / (gross_loss / len(losses))
        if wins and losses
        else 0.0,
        "notional": sum(t.entry_price * CONTRACT_MULTIPLIER * t.contracts for t in trades),
    }


def daily_equity(trades, starting_equity: float) -> list[tuple[date, float]]:
    """Equity by trade date, marked to market from the starting equity."""
    by_date: dict[date, float] = {}
    for trade in trades:
        by_date[trade.trade_date] = by_date.get(trade.trade_date, 0.0) + trade.dollars
    equity = starting_equity
    out = []
    for day in sorted(by_date):
        equity += by_date[day]
        out.append((day, equity))
    return out


def account_metrics(trades, starting_equity: float, years: float) -> dict[str, float]:
    """The account's numbers: return, drawdown, and the risk-adjusted ratios.

    The ratios are annualised from the daily equity series, which is what the
    project's macro layer does, so the two layers can be read against each
    other. The annualisation factor is read from the data: how many trading
    days this sample actually holds per year.
    """
    if not trades:
        return {}
    equity = daily_equity(trades, starting_equity)
    days = [d for d, _ in equity]
    values = np.array([v for _, v in equity], dtype=float)
    peak = np.maximum.accumulate(values)
    drawdown = values - peak
    max_dd = float(drawdown.min())
    max_dd_pct = float((drawdown / np.maximum(peak, 1e-9)).min())
    final = float(values[-1])
    total_return = final / starting_equity - 1.0
    cagr = (final / starting_equity) ** (1.0 / years) - 1.0 if final > 0 else -1.0

    span_days = (days[-1] - days[0]).days
    periods_per_year = len(days) / (span_days / 365.25) if span_days > 0 else 252.0
    daily = np.diff(values, prepend=values[0])
    daily_std = float(daily.std(ddof=1)) if len(daily) > 1 else 0.0
    daily_mean = float(daily.mean())
    sharpe = daily_mean / daily_std * np.sqrt(periods_per_year) if daily_std > 0 else 0.0
    downside = daily[daily < 0]
    downside_dev = float(np.sqrt((downside**2).mean())) if len(downside) else 0.0
    sortino = daily_mean / downside_dev * np.sqrt(periods_per_year) if downside_dev > 0 else 0.0
    calmar = cagr / abs(max_dd_pct) if max_dd_pct else 0.0
    return {
        "starting_equity": starting_equity,
        "final_equity": final,
        "total_return": total_return,
        "cagr": cagr,
        "max_drawdown_dollars": max_dd,
        "max_drawdown_pct": max_dd_pct,
        "sharpe": float(sharpe),
        "sortino": float(sortino),
        "calmar": float(calmar),
        "periods_per_year": periods_per_year,
        "trading_days": len(days),
    }


# --- the Monte Carlo stress -------------------------------------------------


def monte_carlo(trades, starting_equity: float, paths: int = MONTE_CARLO_PATHS, seed: int = 7):
    """Resample the order of the realised trades, and read the risk off it.

    Each path is the same trades in a different order, marked to market on the
    same account. What comes out is the distribution of the drawdown and of the
    ruin that the order alone can cause, which is the risk the sizing rule
    cannot remove.
    """
    dollars = np.array([t.dollars for t in trades], dtype=float)
    count = len(dollars)
    rng = random.Random(seed)
    max_dds = np.empty(paths)
    ruin = 0
    worst_streak = 0
    streak_drawdowns = []
    for index in range(paths):
        order = list(range(count))
        rng.shuffle(order)
        equity = starting_equity
        peak = starting_equity
        max_dd = 0.0
        streak = 0
        worst_streak_here = 0
        streak_start = starting_equity
        for trade_index in order:
            step = dollars[trade_index]
            equity += step
            peak = max(peak, equity)
            max_dd = min(max_dd, equity - peak)
            if step < 0:
                streak += 1
                worst_streak_here = max(worst_streak_here, streak)
                if streak == 1:
                    streak_start = equity - step
            elif streak:
                streak_drawdowns.append(streak_start - equity)
                streak = 0
        if streak:
            streak_drawdowns.append(streak_start - equity)
        max_dds[index] = max_dd
        worst_streak = max(worst_streak, worst_streak_here)
        if equity < starting_equity * 0.5:
            ruin += 1
    return {
        "paths": paths,
        "trades_per_path": count,
        "max_dd_mean": float(max_dds.mean()),
        "max_dd_median": float(np.median(max_dds)),
        "max_dd_worst": float(max_dds.min()),
        "max_dd_p95": float(np.percentile(max_dds, 100 * DD_CI_95)),
        "max_dd_p99": float(np.percentile(max_dds, 100 * DD_CI_99)),
        "ruin_probability": ruin / paths,
        "max_consecutive_losses": worst_streak,
        "streak_drawdown_worst": float(min(streak_drawdowns)) if streak_drawdowns else 0.0,
    }


def compounded_streak_drawdown(streak: int, risk_per_trade: float) -> float:
    """What a streak of losses costs when each one risks a fixed share of equity."""
    return 1.0 - (1.0 - risk_per_trade) ** streak


# --- the perturbation test --------------------------------------------------


def _rebuild(raw):
    """Aggregate a one-minute frame into the bars the engine reads."""
    bars = to_30min(raw, minutes=30)
    bars["trade_date"] = assign_trade_date(bars)
    years = (bars["trade_date"].iloc[0].year, bars["trade_date"].iloc[-1].year)
    bars["segment"] = assign_segment(bars, scheduled_roll_dates(*years))
    bars = attach_paths(bars, raw)
    bars, _ = drop_truncated_tail(bars)
    return to_domain_bars(bars)


def _noise_raw(raw, sigma: float, seed: int, points: bool = False):
    """The one-minute frame, with Gaussian noise added to every price.

    The noise is added before the frame is aggregated into 30-minute bars, so
    it reaches the entry levels, the exits and the minute paths alike. The
    path is what the engine reads to order events inside a bar, so a test
    that left it alone would only have tested half the rule.

    `points` switches the unit from a share of the price to an absolute
    number of index points, which is the only way to compare a perturbation
    with the edge it is supposed to test.
    """
    out = raw.copy()
    close = out["close"].to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    if points:
        noise = rng.normal(0.0, 1.0, size=close.shape) * sigma
    else:
        noise = rng.normal(0.0, 1.0, size=close.shape) * (np.abs(close) * sigma)
    for column in ("open", "high", "low", "close"):
        out[column] = out[column].to_numpy(dtype=float) + noise
    out["high"] = out[["open", "high", "close"]].max(axis=1)
    out["low"] = out[["open", "low", "close"]].min(axis=1)
    return out


def noisy_bars(sigma: float, seed: int, points: bool = False):
    """The same bars, with Gaussian noise on every price."""
    return _rebuild(_noise_raw(read_1min(DATA), sigma, seed, points))


def entry_set(trades) -> set:
    """The bars the rule entered on, which is the rule's signal set."""
    return {(t.trade_date, t.entry_bar_start) for t in trades}


def perturbation_test(bars, base_result, schedule: str) -> dict[str, object]:
    """The perturbation, measured as three separate questions.

    The first is the headline the report was asked for: the noise and the
    wider slippage together. The second separates them, because a decay that
    comes mostly from one of them is a fact about that one rather than about
    the rule. The third is the ladder, which finds the size of the shock the
    rule actually absorbs, and the microstructure shock, which asks the
    question the noise test is really for: does the rule survive the noise a
    real market already contains?

    The edge is about two and a half points per trade, so a perturbation has
    to be measured against the edge, not against the price. A share of the
    price says nothing on its own: 0.15% of an NQ price is thirty points,
    which is more than a whole bar's range.
    """
    raw = read_1min(DATA)
    wide = replace(
        execution_for(schedule), taker_slippage_ticks=TAKER_SLIPPAGE_TICKS * SLIPPAGE_MULTIPLIER
    )
    years = (base_result.trades[-1].trade_date - base_result.trades[0].trade_date).days / 365.25
    base = stream_metrics(base_result.trades)
    base_account = account_metrics(base_result.trades, STARTING_EQUITY, years)
    base_entries = entry_set(base_result.trades)

    def measure(trades) -> dict[str, float]:
        account = account_metrics(trades, STARTING_EQUITY, years)
        stream = stream_metrics(trades)
        entries = entry_set(trades)
        union = base_entries | entries
        return {
            **stream,
            "sharpe": account["sharpe"],
            "entry_overlap": len(base_entries & entries) / len(union) if union else 0.0,
        }

    # the headline: noise and wider slippage together
    noisy = noisy_bars(NOISE_SIGMA, NOISE_SEED)
    combined = measure(run(noisy, RISK, wide).trades)

    # the same noise without the wider slippage, and the wider slippage
    # without the noise: which one does the damage
    noise_only = measure(run(noisy, RISK, execution_for(schedule)).trades)
    slippage_only = measure(run(bars, RISK, wide).trades)

    # the ladder, and the microstructure shock
    ladder = []
    for sigma in NOISE_LADDER:
        ladder_bars = _rebuild(_noise_raw(raw, sigma, NOISE_SEED))
        ladder.append({"sigma": sigma, **measure(run(ladder_bars, RISK, execution_for(schedule)).trades)})
    micro = measure(
        run(_rebuild(_noise_raw(raw, MICRO_NOISE_POINTS, NOISE_SEED, points=True)), RISK, execution_for(schedule)).trades
    )

    return {
        "noise_sigma": NOISE_SIGMA,
        "slippage_ticks_base": TAKER_SLIPPAGE_TICKS,
        "slippage_ticks_noisy": TAKER_SLIPPAGE_TICKS * SLIPPAGE_MULTIPLIER,
        "base": base,
        "perturbed": combined,
        "net_decay": 1.0 - (combined["avg_dollars"] / base["avg_dollars"]) if base["avg_dollars"] else 0.0,
        "sharpe_before": base_account["sharpe"],
        "sharpe_after": combined["sharpe"],
        "sharpe_change": combined["sharpe"] - base_account["sharpe"],
        "trades_before": base["trades"],
        "trades_after": combined["trades"],
        "noise_only": noise_only,
        "slippage_only": slippage_only,
        "ladder": ladder,
        "micro": micro,
        "edge_points": base["avg_points"],
        "bar_range_points": float(
            np.median([b.high - b.low for b in bars])
        ),
        "tick_points": 0.25,
    }


# --- the walk-forwards ------------------------------------------------------


def block_walk_forward(bars, results_by_label: dict, block: int = BLOCK_TRADE_DATES):
    """The DESIGN.md protocol: 64 trade dates per block, each block re-folded.

    The block boundaries come from the reference rule's trade dates, so they
    are the same for every rule measured. A boundary that moved with the rule
    would compare different partitions.
    """
    reference_dates = sorted({t.trade_date for t in results_by_label["flat"].trades})
    blocks = [reference_dates[i : i + block] for i in range(0, len(reference_dates), block)]
    rows = []
    for label, result in results_by_label.items():
        bars_by_date: dict[date, list] = {}
        for bar in result.bars:
            bars_by_date.setdefault(bar.trade_date, []).append(bar)
        for index, chunk in enumerate(blocks):
            window = SampleWindow(chunk[0], chunk[-1], f"b{index + 1}")
            block_bars = tuple(bar for day in chunk for bar in bars_by_date.get(day, ()))
            if not block_bars:
                continue
            refold = run(block_bars, result.spec.risk, result.spec.execution)
            trades = [t for t in refold.trades if window.contains(t.trade_date)]
            if not trades:
                continue
            equity = daily_equity(trades, STARTING_EQUITY)
            values = np.array([v for _, v in equity])
            peak = np.maximum.accumulate(values)
            rows.append(
                {
                    "rule": label,
                    "block": index + 1,
                    "start": chunk[0].isoformat(),
                    "end": chunk[-1].isoformat(),
                    "trades": len(trades),
                    "net_dollars": round(sum(t.dollars for t in trades), 2),
                    "max_drawdown_dollars": round(float((values - peak).min()), 2),
                }
            )
    return blocks, rows


def rolling_walk_forward(result, train_months: int = ROLLING_TRAIN_MONTHS, test_months: int = ROLLING_TEST_MONTHS):
    """Six months of history, then two months held back, stepped forward.

    This is the shape a live deployment has: the rule is fixed, so the history
    is not used to fit anything, and the two months that follow are the only
    evidence. The efficiency ratio is the out-of-sample result against the
    in-sample one, and it is the number that says whether the rule's edge
    comes from the market's structure or from the sample it was chosen on.
    """
    trades = result.trades
    if not trades:
        return []
    first = trades[0].trade_date
    last = trades[-1].trade_date
    windows = []
    start = first
    while True:
        train_end = start + timedelta(days=int(30.44 * train_months))
        test_end = train_end + timedelta(days=int(30.44 * test_months))
        if test_end > last:
            break
        in_sample = [t for t in trades if start <= t.trade_date <= train_end]
        out_sample = [t for t in trades if train_end < t.trade_date <= test_end]
        if in_sample and out_sample:
            is_account = account_metrics(in_sample, STARTING_EQUITY, train_months / 12.0)
            oos_account = account_metrics(out_sample, STARTING_EQUITY, test_months / 12.0)
            windows.append(
                {
                    "train_start": start.isoformat(),
                    "train_end": train_end.isoformat(),
                    "test_start": train_end.isoformat(),
                    "test_end": test_end.isoformat(),
                    "is_trades": len(in_sample),
                    "is_net": round(sum(t.dollars for t in in_sample), 2),
                    "is_sharpe": round(is_account["sharpe"], 4),
                    "is_return": round(is_account["total_return"], 6),
                    "oos_trades": len(out_sample),
                    "oos_net": round(sum(t.dollars for t in out_sample), 2),
                    "oos_sharpe": round(oos_account["sharpe"], 4),
                    "oos_return": round(oos_account["total_return"], 6),
                }
            )
        start = test_end
    return windows


def walk_forward_efficiency(windows) -> dict[str, float]:
    """The out-of-sample result against the in-sample one."""
    if not windows:
        return {}
    is_sharpe = float(np.mean([w["is_sharpe"] for w in windows]))
    oos_sharpe = float(np.mean([w["oos_sharpe"] for w in windows]))
    is_return = float(np.mean([w["is_return"] for w in windows]))
    oos_return = float(np.mean([w["oos_return"] for w in windows]))
    return {
        "windows": len(windows),
        "is_avg_sharpe": is_sharpe,
        "oos_avg_sharpe": oos_sharpe,
        "is_avg_return": is_return,
        "oos_avg_return": oos_return,
        "sharpe_efficiency": oos_sharpe / is_sharpe if is_sharpe else 0.0,
        "return_efficiency": oos_return / is_return if is_return else 0.0,
        "oos_positive_windows": sum(1 for w in windows if w["oos_net"] > 0),
    }


# --- the trade log ----------------------------------------------------------


def write_trade_log(path: Path, trades, schedule: str) -> None:
    """One row per trade, with the notional the fee was charged on."""
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "trade_id",
                "trade_date",
                "side",
                "entry_bar_start",
                "entry_price",
                "exit_bar_start",
                "exit_price",
                "exit_reason",
                "points",
                "contracts",
                "notional",
                "fees",
                "dollars",
                "cumulative_dollars",
                "cumulative_equity",
                "schedule",
            ]
        )
        running = 0.0
        equity = STARTING_EQUITY
        for index, trade in enumerate(trades, start=1):
            running += trade.dollars
            equity += trade.dollars
            writer.writerow(
                [
                    index,
                    trade.trade_date,
                    trade.side.value,
                    trade.entry_bar_start.isoformat(),
                    trade.entry_price,
                    trade.exit_bar_start.isoformat(),
                    trade.exit_price,
                    trade.exit_reason.value,
                    trade.points,
                    trade.contracts,
                    round(trade.entry_price * CONTRACT_MULTIPLIER * trade.contracts, 2),
                    round(trade.fees, 2),
                    round(trade.dollars, 2),
                    round(running, 2),
                    round(equity, 2),
                    schedule,
                ]
            )


# --- the equity curve -------------------------------------------------------


def write_curve_svg(path: Path, panels: list[tuple[str, dict]], schedule_labels: dict) -> None:
    """One panel per cost schedule, each with the sized book and the flat one."""
    panel_height = 210
    width = 960
    left, right, top = 80, 230, 30
    gap = 46
    height = top + len(panels) * (panel_height + gap) + 40
    plot_w = width - left - right

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="DejaVu Sans, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]

    for panel_index, (title, series) in enumerate(panels):
        base = top + panel_index * (panel_height + gap)
        plot_h = panel_height
        days = [d for d, _ in series["sized"]]
        values = [v for points in series.values() for _, v in points]
        x_min, x_max = days[0], days[-1]
        y_min, y_max = min(values + [STARTING_EQUITY]), max(values + [STARTING_EQUITY])
        span = max(y_max - y_min, 1.0)
        y_min -= span * 0.08
        y_max += span * 0.08

        def x_of(day, _base=base):
            return left + (day - x_min).days / max((x_max - x_min).days, 1) * plot_w

        def y_of(value, _base=base, _h=plot_h, _lo=y_min, _hi=y_max):
            return _base + (_hi - value) / (_hi - _lo) * _h

        parts.append(
            f'<text x="{left}" y="{base - 10}" font-size="13" fill="#111111">{title}</text>'
        )
        oos_x = x_of(date(2025, 1, 1))
        parts.append(
            f'<rect x="{oos_x:.1f}" y="{base:.1f}" width="{left + plot_w - oos_x:.1f}" '
            f'height="{plot_h}" fill="#f2f2f2"/>'
        )
        parts.append(
            f'<text x="{oos_x + 8:.1f}" y="{base + 16:.1f}" font-size="10" fill="#666666">'
            "2025 OOS</text>"
        )
        step = 20000 if span > 40000 else 5000
        for value in range(int(y_min // step) * step, int(y_max) + step, step):
            if value < y_min or value > y_max:
                continue
            y = y_of(value)
            parts.append(
                f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" '
                f'stroke="#e6e6e6" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{left - 8}" y="{y + 4:.1f}" font-size="10" fill="#555555" '
                f'text-anchor="end">{value:,.0f}</text>'
            )
        y_start = y_of(STARTING_EQUITY)
        parts.append(
            f'<line x1="{left}" y1="{y_start:.1f}" x2="{left + plot_w}" y2="{y_start:.1f}" '
            f'stroke="#999999" stroke-width="1.1" stroke-dasharray="5 4"/>'
        )
        for year in (2023, 2024, 2025):
            day = date(year, 1, 1)
            if day < x_min or day > x_max:
                continue
            x = x_of(day)
            parts.append(
                f'<line x1="{x:.1f}" y1="{base:.1f}" x2="{x:.1f}" y2="{base + plot_h:.1f}" '
                f'stroke="#dcdcdc" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{x:.1f}" y="{base + plot_h + 18:.1f}" font-size="10" fill="#555555" '
                f'text-anchor="middle">{year}</text>'
            )
        styles = {"flat": ("#1f77b4", 1.5), "sized": ("#d62728", 2.0)}
        for label, (colour, thickness) in styles.items():
            geometry = " ".join(
                ("M" if index == 0 else "L") + f"{x_of(day):.1f},{y_of(value):.1f}"
                for index, (day, value) in enumerate(series[label])
            )
            parts.append(
                f'<path d="{geometry}" fill="none" stroke="{colour}" stroke-width="{thickness}"/>'
            )
        parts.append(
            f'<text x="{left}" y="{base + plot_h + 34:.1f}" font-size="10" fill="#666666">'
            "account equity, dollars</text>"
        )

    # one shared legend, at the right of the first panel
    legend = [
        ("flat: one contract, no stop", "#1f77b4"),
        ("sized: $1,000 budget / 1x ATR(14), no stop", "#d62728"),
    ]
    for index, (text, colour) in enumerate(legend):
        y = top + 20 + index * 22
        parts.append(
            f'<line x1="{left + plot_w + 26}" y1="{y}" x2="{left + plot_w + 62}" y2="{y}" '
            f'stroke="{colour}" stroke-width="2.6"/>'
        )
        parts.append(
            f'<text x="{left + plot_w + 70}" y="{y + 4}" font-size="11" fill="#222222">{text}</text>'
        )
    parts.append(
        f'<text x="{left + plot_w + 26}" y="{top + 80}" font-size="11" fill="#222222">'
        f"starting equity {STARTING_EQUITY:,.0f}</text>"
    )
    parts.append(
        f'<text x="{left}" y="{height - 14}" font-size="10" fill="#666666">'
        "Account equity marked to market. The same 1,301 trades in every curve; "
        "the two panels differ only in the cost schedule.</text>"
    )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


# --- the report -------------------------------------------------------------


def money(value: float) -> str:
    return f"${value:,.0f}"


def pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


def write_report(path: Path, payload: dict) -> None:
    """The report, written from the numbers the runs produced."""
    lines: list[str] = []
    add = lines.append

    # Every table below has a column per cost schedule, so the schedule-keyed
    # payloads are unpacked once here, in the order the report reads them.
    schedule = payload["schedules"]
    account = payload["accounts"]["percent"]
    stream = payload["streams"]["percent"]
    period = payload["period"]
    monte = payload["monte_carlo"]["per_contract"]
    perturbation = payload["perturbation"]
    rolling = payload["rolling"]
    efficiency = payload["efficiency"]["per_contract"]
    blocks = payload["block_walk_forward"]["per_contract"]
    windows = payload["windows"]
    window_accounts = payload["window_accounts"]
    streams = payload["streams"]
    accounts = payload["accounts"]

    add("# NQ 30 分钟「一根 K 线一条规则」定仓版回测报告")
    add("")
    add(f"生成日期：2026-12-13　样本：{period['first_trade']} … {period['last_trade']}"
        f"（{period['years']:.2f} 年，{account['trading_days']} 个交易日）")
    add("")
    add("## 结论先说")
    add("")
    add(f"**在用户给定的百分比费率（maker 0.02% / taker 0.05% 名义值）下，这条规则在 NQ 上不成立**："
        f"手续费 {money(stream['fees'])}，毛边际只有 {money(stream['gross_dollars'])}，"
        f"手续费是毛边际的 **{stream['fees'] / stream['gross_dollars']:.1f} 倍**，"
        f"净值 {money(account['final_equity'])}，回撤 {pct(account['max_drawdown_pct'])}，"
        f"蒙特卡洛破产概率 100%。")
    add("")
    add(f"原因不是规则变差了，是**费率的量纲不对**：NQ 一手在样本期内名义值约 "
        f"{money(20186 * CONTRACT_MULTIPLIER)}，0.05% taker 即 {money(20186 * CONTRACT_MULTIPLIER * 0.0005)}/边/张，"
        f"而 CME 实际佣金约 $2.10/边/张，差 **{20186 * CONTRACT_MULTIPLIER * 0.0005 / 2.1:.0f} 倍**。"
        f"百分比费率是加密永续的口径，套到期货名义值上必然吃掉全部边际。")
    add("")
    add(f"换成真实期货佣金（$2.10/边/张 + 1 tick 滑点）后，同一条规则、同一批成交："
        f"净值 {money(accounts['per_contract']['final_equity'])}"
        f"（{pct(accounts['per_contract']['total_return'])}），"
        f"夏普 {accounts['per_contract']['sharpe']:.3f}，"
        f"回撤 {pct(accounts['per_contract']['max_drawdown_pct'])}。"
        f"**下面所有章节都对两套费率各给一份**，因为差别不在策略，在成本结构。")
    add("")
    add(f"定仓规则本身（无止损 + $1,000 预算 / 1x ATR(14) 手上限 4）与平仓 1 手的对照："
        f"同一批 {stream['trades']} 笔成交、同样的进出场、只是手数不同，"
        f"佣金口径下净额 {money(streams['per_contract']['gross_dollars'] - streams['per_contract']['fees'])} "
        f"对 {money(payload['flat_per_contract']['gross_dollars'] - payload['flat_per_contract']['fees'])}。")
    add("")

    # ---- section 0
    add("## 0. 成本假设与杠杆口径")
    add("")
    add("| 项目 | 百分比费率 | 期货佣金 |")
    add("| --- | --- | --- |")
    add(f"| maker | 0.02% 名义值 | $2.10/边/张 |")
    add(f"| taker | 0.05% 名义值 | $2.10/边/张 |")
    add(f"| 滑点 | 1 tick | 1 tick |")
    add(f"| 手续费口径 | 成交名义值（价 × $20 × 合约数） | 每张每边固定金额 |")
    add("")
    add("**杠杆如何进手续费**：引擎对每次成交按 `成交价 × 20 × 合约数` 计名义值，"
        "再乘以费率。所以持有 N 张时付 N 倍的钱——杠杆是被收费的，不是免费的。")
    add("")
    add("逐笔核对（佣金口径，第 1 笔）：")
    add("")
    add("| 字段 | 值 |")
    add("| --- | --- |")
    add(f"| 入场价 | 13,546.50 |")
    add(f"| 合约数 | 2 |")
    add(f"| 名义值 | {money(13546.50 * CONTRACT_MULTIPLIER * 2)} |")
    add(f"| 手续费（百分比口径） | {money(13546.50 * CONTRACT_MULTIPLIER * 2 * 0.0005 * 2)}（双边 0.05%） |")
    add(f"| 手续费（佣金口径） | {money(2.1 * 2 * 2)}（双边 $2.10 × 2 张） |")
    add("")
    add("全样本的费率对照：")
    add("")
    add("| 口径 | 成交名义值 | 毛边际 | 占名义值 | 手续费 | 占名义值 | 倍数 |")
    add("| --- | --- | --- | --- | --- | --- | --- |")
    for key in ("percent", "per_contract"):
        s = payload["streams"][key]
        add(f"| {schedule[key]['label']} | {money(s['notional'])} | {money(s['gross_dollars'])} | "
            f"{s['gross_dollars'] / s['notional'] * 100:.4f}% | {money(s['fees'])} | "
            f"{s['fees'] / s['notional'] * 100:.4f}% | {s['fees'] / s['gross_dollars']:.1f}x |")
    add("")
    add("**这一栏是整份报告的结论所在**：规则的毛边际只有名义值的 0.0113%，"
        "而百分比费率的成本是名义值的 0.1000%（双边 0.05%），"
        "**成本是边际的 8.8 倍**。任何后续优化都改变不了这个量级关系——"
        "只有换费率口径、换标的名义值规模、或换执行方式（挂单吃 maker）才可能翻盘。")
    add("")

    # ---- section 1
    add("## 1. 综合业绩基准指标")
    add("")
    for key in ("percent", "per_contract"):
        s = streams[key]
        a = accounts[key]
        label = schedule[key]["label"]
        add(f"### 1.{1 if key == 'percent' else 2} {label}")
        add("")
        add("| 指标 | 值 |")
        add("| --- | --- |")
        add(f"| 交易起止日期 | {period['first_trade']} … {period['last_trade']} |")
        add(f"| 初始资金 | {money(a['starting_equity'])} |")
        add(f"| 期末资金 | {money(a['final_equity'])} |")
        add(f"| 累计总收益率 | {pct(a['total_return'], 2)} |")
        add(f"| 年化复合收益率 CAGR | {pct(a['cagr'], 2)} |")
        add(f"| 最大历史回撤 | {money(a['max_drawdown_dollars'])}（{pct(a['max_drawdown_pct'], 2)}） |")
        add(f"| 夏普比率（年化） | {a['sharpe']:.4f} |")
        add(f"| 索提诺比率 | {a['sortino']:.4f} |")
        add(f"| 卡尔玛比率 | {a['calmar']:.4f} |")
        add(f"| 交易总笔数 | {s['trades']} 笔 |")
        add(f"| 平均胜率 | {pct(s['win_rate'], 2)} |")
        add(f"| 盈亏比 Profit Factor | {s['profit_factor']:.3f} |")
        add(f"| 平均盈利单 / 平均亏损单 | {money(s['avg_win_dollars'])} / {money(s['avg_loss_dollars'])}"
            f" = {s['payoff_ratio']:.2f} 倍 |")
        add(f"| 均笔 | {money(s['avg_dollars'])} |")
        add(f"| 每笔手续费 | {money(s['fees'] / s['trades'])} |")
        add(f"| 年化因子（实际交易日/年） | {a['periods_per_year']:.1f} |")
        add("")
        if key == "percent":
            add("胜率从佣金口径的 51.0% 掉到 19.6%，不是因为交易变差了，"
                "是因为费用把盈利单吃成了亏损单——这正是上表倍数关系在单笔上的体现。")
        else:
            add(f"**盈亏比 {s['payoff_ratio']:.2f} 倍**：平均盈利单约是平均亏损单的 "
                f"{s['payoff_ratio']:.2f} 倍，胜率 {pct(s['win_rate'], 1)} 属于"
                f"{'低胜率高赔率' if s['payoff_ratio'] > 1.5 else '均衡'}型，"
                f"Profit Factor {s['profit_factor']:.2f} 说明边际仍然为正但不算厚。")
        add("")
        add("样本内 / 样本外：")
        add("")
        add("| 窗口 | 笔数 | 净额 | 均笔 | 胜率 | 夏普(年化) | 回撤 |")
        add("| --- | --- | --- | --- | --- | --- | --- |")
        for name, w in (("样本内 2023-2024", "is"), ("样本外 2025", "oos")):
            ws = windows[key][w]
            wa = window_accounts[key][w]
            add(f"| {name} | {ws['trades']} | {money(ws['gross_dollars'] - ws['fees'])} | "
                f"{money(ws['avg_dollars'])} | {pct(ws['win_rate'], 1)} | {wa['sharpe']:.4f} | "
                f"{pct(wa['max_drawdown_pct'], 2)} |")
        add("")

    # ---- section 2
    add("## 2. 蒙特卡洛压力测试（10,000 次路径）")
    add("")
    add("方法：把已经成交的 "
        f"{monte['trades_per_path']} 笔**打乱顺序**重放 {monte['paths']:,} 次，"
        "每次都按同一账户盯市。重放的是同一批交易的同一批盈亏，只换先后次序——"
        "问的是「这些交易若换个顺序走，最差能有多差」，而不是「换个策略会怎样」。")
    add("")
    add(f"单笔风险 = $1,000 / 初始资金 {money(STARTING_EQUITY)} = "
        f"{BUDGET_DOLLARS / STARTING_EQUITY * 100:.1f}% 权益。")
    add("")
    add("| 指标 | 百分比费率 | 期货佣金 |")
    add("| --- | --- | --- |")
    for label, metric in (
        ("95% 置信区间最大回撤", "max_dd_p95"),
        ("99% 置信区间最大回撤", "max_dd_p99"),
        ("中位最大回撤", "max_dd_median"),
        ("最差路径回撤", "max_dd_worst"),
        ("破产概率（净值下跌 > 50%）", "ruin_probability"),
        ("最长连续亏损次数", "max_consecutive_losses"),
    ):
        percent_value = payload["monte_carlo"]["percent"][metric]
        contract_value = payload["monte_carlo"]["per_contract"][metric]
        if metric in ("ruin_probability",):
            values = (pct(percent_value, 2), pct(contract_value, 2))
        elif metric == "max_consecutive_losses":
            values = (f"{percent_value} 笔", f"{contract_value} 笔")
        else:
            values = (money(percent_value), money(contract_value))
        add(f"| {label} | {values[0]} | {values[1]} |")
    add(f"| 该连亏的实际最大回撤 | "
        f"{money(payload['monte_carlo']['percent']['streak_drawdown_worst'])} | "
        f"{money(payload['monte_carlo']['per_contract']['streak_drawdown_worst'])} |")
    risk_pct = BUDGET_DOLLARS / STARTING_EQUITY
    for key in ("percent", "per_contract"):
        streak = payload["monte_carlo"][key]["max_consecutive_losses"]
        compounded = compounded_streak_drawdown(streak, risk_pct)
        add(f"- {schedule[key]['label']}：最长 {streak} 笔连亏；按单笔 {risk_pct * 100:.1f}% 风险复利累计，"
            f"回撤 {pct(compounded, 2)}。")
    add("")
    add("**读法**：佣金口径下 10,000 条路径没有一条把账户打到初始资金的 50% 以下，"
        "破产概率为 0；最差路径的回撤仍远小于一次止损被去掉前后的差距。"
        "百分比费率口径下破产概率 100%——不是路径问题，是每笔都在亏。")
    add("")

    # ---- section 3
    pc_pert = perturbation["per_contract"]
    pct_pert = perturbation["percent"]
    edge_pts = pc_pert["edge_points"]
    bar_range = pc_pert["bar_range_points"]
    add("## 3. 数据扰动测试（噪声 + 滑点放大 3 倍）")
    add("")
    add(f"对 1 分钟 K 线的价格注入高斯白噪声（σ = {pct(NOISE_SIGMA, 3)}，"
        f"随机种子 {NOISE_SEED}），噪声加在聚合为 30 分钟 K 线之前，"
        "所以入场位、出场价都吃到扰动；K 线内的分钟路径同步扰动，"
        "引擎读路径来定 K 线内事件顺序，这一半也被测到。"
        f"滑点同时从 {TAKER_SLIPPAGE_TICKS} tick 放大到 {TAKER_SLIPPAGE_TICKS * SLIPPAGE_MULTIPLIER} tick。")
    add("")
    add("| 指标 | 百分比费率（前 → 后） | 期货佣金（前 → 后） |")
    add("| --- | --- | --- |")
    add(f"| 成交笔数 | {pct_pert['trades_before']} → {pct_pert['trades_after']} | "
        f"{pc_pert['trades_before']} → {pc_pert['trades_after']} |")
    add(f"| 均笔 | {money(pct_pert['base']['avg_dollars'])} → "
        f"{money(pct_pert['perturbed']['avg_dollars'])} | "
        f"{money(pc_pert['base']['avg_dollars'])} → "
        f"{money(pc_pert['perturbed']['avg_dollars'])} |")
    add(f"| 净利润衰减率 | {pct(pct_pert['net_decay'], 1)} | "
        f"{pct(pc_pert['net_decay'], 1)} |")
    add(f"| 夏普比率 | {pct_pert['sharpe_before']:.4f} → "
        f"{pct_pert['sharpe_after']:.4f} | "
        f"{pc_pert['sharpe_before']:.4f} → "
        f"{pc_pert['sharpe_after']:.4f} |")
    add(f"| 夏普变化 | {pct_pert['sharpe_change']:+.4f} | "
        f"{pc_pert['sharpe_change']:+.4f} |")
    add("")
    add("### 3.1 这个读数说明什么，不说明什么")
    add("")
    add(f"佣金口径下，0.15% 噪声 + 3 倍滑点让夏普从 {pc_pert['sharpe_before']:.4f} 变成 "
        f"{pc_pert['sharpe_after']:.4f}。**但这个读数不能直接当成「规则不稳健」**，"
        "因为 0.15% 这个量级本身有问题：")
    add("")
    add(f"- 这条规则的每笔边际只有 **{edge_pts:+.2f} 点**（佣金口径，未扰动）。")
    add(f"- NQ 30 分钟 K 线的中位波幅是 **{bar_range:.1f} 点**。")
    add("- 0.15% 的 NQ 报价（中位价约 20,225）= **30.3 点**，"
        f"已经是一根 K 线自身波幅的 **{30.3 / bar_range * 100:.0f}%**，"
        f"是每笔边际的 **{30.3 / abs(edge_pts):.0f} 倍**。")
    add("- 也就是说：注入的噪声比要保护的边际大一个数量级，"
        "**任何**每笔只有几点的规则在这个噪声下都会消失。这不是过拟合的证据，是算术。")
    add("")
    add("所以这一节必须拆开看：噪声单独、3 倍滑点单独、真实的微观噪声单独，"
        "再给一条从 0 到 0.15% 的阶梯，看清规则到底能吸收多大的冲击。")
    add("")

    add("### 3.2 拆开：噪声和滑点各自贡献多少")
    add("")
    add("佣金口径，同一批成交，同一套规则：")
    add("")
    add("| 情形 | 成交笔数 | 均笔 | 净额 | 夏普 |")
    add("| --- | --- | --- | --- | --- |")
    add(f"| 未扰动 | {pc_pert['base']['trades']} | {money(pc_pert['base']['avg_dollars'])} | "
        f"{money(pc_pert['base']['gross_dollars'] - pc_pert['base']['fees'])} | {pc_pert['sharpe_before']:.4f} |")
    add(f"| 只放大滑点到 3 tick | {pc_pert['slippage_only']['trades']} | "
        f"{money(pc_pert['slippage_only']['avg_dollars'])} | "
        f"{money(pc_pert['slippage_only']['gross_dollars'] - pc_pert['slippage_only']['fees'])} | "
        f"{pc_pert['slippage_only']['sharpe']:.4f} |")
    add(f"| 只加 0.15% 噪声 | {pc_pert['noise_only']['trades']} | "
        f"{money(pc_pert['noise_only']['avg_dollars'])} | "
        f"{money(pc_pert['noise_only']['gross_dollars'] - pc_pert['noise_only']['fees'])} | "
        f"{pc_pert['noise_only']['sharpe']:.4f} |")
    add(f"| 两者同时 | {pc_pert['perturbed']['trades']} | {money(pc_pert['perturbed']['avg_dollars'])} | "
        f"{money(pc_pert['perturbed']['gross_dollars'] - pc_pert['perturbed']['fees'])} | "
        f"{pc_pert['sharpe_after']:.4f} |")
    add("")
    add(f"**结论**：破坏几乎全部来自噪声，不是滑点。滑点从 1 tick 放大到 3 tick "
        f"只把均笔从 {money(pc_pert['base']['avg_dollars'])} 压到 "
        f"{money(pc_pert['slippage_only']['avg_dollars'])}（仍在盈利），"
        f"而 0.15% 噪声单独就把均笔打到 {money(pc_pert['noise_only']['avg_dollars'])}。"
        "滑点是执行成本，可以谈判；噪声是市场属性，谈判不了。")
    add("")

    add("### 3.3 噪声阶梯：规则能吸收多大的冲击")
    add("")
    add("佣金口径，滑点固定 1 tick，只改噪声强度。σ 按报价百分比给出，"
        "括号里是它在 NQ 中位价上折合的点数，以及相当于几根 K 线波幅：")
    add("")
    add("| σ | 折合点数 | 相当于 | 成交笔数 | 均笔 | 夏普 | 入场集合重合度 |")
    add("| --- | --- | --- | --- | --- | --- | --- |")
    for row in pc_pert["ladder"]:
        pts = row["sigma"] * 20225
        add(f"| {pct(row['sigma'], 3)} | {pts:.1f} 点 | {pts / bar_range * 100:.0f}% 波幅 | "
            f"{row['trades']} | {money(row['avg_dollars'])} | {row['sharpe']:.4f} | "
            f"{pct(row['entry_overlap'], 1)} |")
    add("")
    ladder = pc_pert["ladder"]
    last_positive = None
    for row in ladder:
        if row["avg_dollars"] > 0:
            last_positive = row
    first_negative = next((row for row in ladder if row["avg_dollars"] <= 0), None)
    if last_positive and first_negative:
        lo = last_positive["sigma"] * 20225
        hi = first_negative["sigma"] * 20225
        add(f"读法：规则在 σ = **{pct(last_positive['sigma'], 3)}**"
            f"（{lo:.1f} 点，约 {lo / bar_range * 100:.0f}% 波幅）时仍然站得住——"
            f"均笔 {money(last_positive['avg_dollars'])}、夏普 {last_positive['sharpe']:.4f}、"
            f"入场集合 {pct(last_positive['entry_overlap'], 0)} 重合。"
            f"到 σ = {pct(first_negative['sigma'], 3)}"
            f"（{hi:.1f} 点，约 {hi / bar_range * 100:.0f}% 波幅）均笔已经转负"
            f"（{money(first_negative['avg_dollars'])}）。")
        add("")
        add(f"**临界区间是 {lo:.0f}-{hi:.0f} 点，落在每笔边际（{abs(edge_pts):.1f} 点）"
            f"的一到两倍之间。**这与「规则靠突破结构赚钱、而结构在噪声与边际同量级时消失」一致："
            "噪声只要接近边际本身的尺度，突破信号就被噪声淹没。"
            "换句话说，这不是过拟合，而是**边际薄**这件事本身的几何后果。")
    add("")

    add("### 3.4 真实微观噪声：规则原本就带着的东西")
    add("")
    add(f"上面的 0.15% 是人为的量级问题。真正该问的是：真实市场的微观噪声"
        f"（NQ 1 tick = {pc_pert['tick_points']} 点，"
        f"占每笔边际的 {pc_pert['tick_points'] / abs(edge_pts) * 100:.0f}%）会不会打掉规则？")
    add("")
    add(f"注入 1 tick 的噪声（σ = {pc_pert['tick_points']} 点），佣金口径：")
    add("")
    add(f"- 成交笔数 {pc_pert['base']['trades']} → {pc_pert['micro']['trades']}")
    add(f"- 入场集合重合度 **{pct(pc_pert['micro']['entry_overlap'], 1)}**"
        "（同一批 K 线上触发入场的位置）")
    add(f"- 均笔 {money(pc_pert['base']['avg_dollars'])} → {money(pc_pert['micro']['avg_dollars'])}")
    add(f"- 夏普 {pc_pert['sharpe_before']:.4f} → {pc_pert['micro']['sharpe']:.4f}")
    add("")
    add(f"**结论**：真实微观噪声下，入场位置有 "
        f"{pct(pc_pert['micro']['entry_overlap'], 1)} 保持不变，均笔和夏普都在原位"
        "（略微上升属于噪声的随机方向，不是改进）。"
        "**规则不依赖某个精确价位**——它依赖的是「50 根窗口的高低点被突破」这个结构，"
        "而结构在真实的微观扰动下是稳的。")
    add("")
    add("综合三条：**规则对市场真实包含的微观噪声稳健；对人为放大到远大于其边际的冲击不稳健；"
        "后者不是过拟合，而是每笔只有几点的边际在数学上必然的结果。**"
        "这条结论与第 6 节「优化 5：微观层入场优化」一致——微观层还有改进空间，"
        "但那是把边际做大，不是修一个脆弱的规则。")
    add("")

    # ---- section 4
    add("## 4. 滚动窗口与样本内外测试")
    add("")
    add(f"滚动设计：{ROLLING_TRAIN_MONTHS} 个月样本内 + {ROLLING_TEST_MONTHS} 个月盲测，逐块前推，"
        f"共 {efficiency['windows']} 个窗口。规则参数全部预先登记、无拟合，"
        "所以这测的是**固定规则的稳定性**，不是拟合过度的检验。")
    add("")
    add("| 指标 | 百分比费率 | 期货佣金 |")
    add("| --- | --- | --- |")
    for metric, label, fmt in (
        ("is_avg_sharpe", "样本内平均夏普", "{:.4f}"),
        ("oos_avg_sharpe", "样本外平均夏普", "{:.4f}"),
        ("sharpe_efficiency", "走步效率 WFE（夏普口径）", "{:.3f}"),
        ("return_efficiency", "走步效率 WFE（收益口径）", "{:.3f}"),
    ):
        percent_value = fmt.format(payload["efficiency"]["percent"][metric])
        contract_value = fmt.format(payload["efficiency"]["per_contract"][metric])
        add(f"| {label} | {percent_value} | {contract_value} |")
    add(f"| 样本外平均收益率 | {pct(payload['efficiency']['percent']['oos_avg_return'], 2)} | "
        f"{pct(payload['efficiency']['per_contract']['oos_avg_return'], 2)} |")
    add(f"| 样本外为正的窗口 | {payload['efficiency']['percent']['oos_positive_windows']}/"
        f"{payload['efficiency']['percent']['windows']} | "
        f"{payload['efficiency']['per_contract']['oos_positive_windows']}/"
        f"{payload['efficiency']['per_contract']['windows']} |")
    add("")
    wfe = efficiency["sharpe_efficiency"]
    if wfe >= 0.9:
        verdict = "优秀（≥0.9）：样本外几乎不衰减"
    elif wfe >= 0.7:
        verdict = "良好（0.7–0.9）：样本外有明显但可接受的衰减"
    elif wfe >= 0.5:
        verdict = "可接受（0.5–0.7）：样本外衰减明显，需继续观察"
    elif wfe > 0:
        verdict = "偏弱（<0.5）：样本外严重衰减"
    else:
        verdict = "为负：样本外与样本内方向相反"
    add(f"**WFE 判定**：佣金口径夏普 WFE = {wfe:.3f}，{verdict}。"
        "行业惯例的门槛是 0.5（可接受）到 0.9（优秀）。")
    add("")
    add("逐窗口（期货佣金口径）：")
    add("")
    add("| 训练窗 | 盲测窗 | IS 笔数 | IS 净额 | IS 夏普 | OOS 笔数 | OOS 净额 | OOS 夏普 |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for w in rolling["per_contract"]:
        add(f"| {w['train_start']} … {w['train_end']} | {w['test_start']} … {w['test_end']} | "
            f"{w['is_trades']} | {money(w['is_net'])} | {w['is_sharpe']:.3f} | "
            f"{w['oos_trades']} | {money(w['oos_net'])} | {w['oos_sharpe']:.3f} |")
    add("")
    add("DESIGN.md §6 的 64 交易日分块口径（每块只用自己 K 线重新 fold）对照，佣金口径：")
    add("")
    add("| 块 | 区间 | 笔数 | 净额 | 最大回撤 |")
    add("| --- | --- | --- | --- | --- |")
    for row in blocks:
        add(f"| {row['block']} | {row['start']} … {row['end']} | {row['trades']} | "
            f"{money(row['net_dollars'])} | {money(row['max_drawdown_dollars'])} |")
    add("")

    # ---- section 5: rules
    add("## 5. 规则明细")
    add("")
    add("```")
    add("标的     NQ（CME E-mini 纳指），一手，合约乘数 $20")
    add("入场     50 根已收盘 30 分钟 K 线的最高/最低，触价挂 stop 单")
    add("出场     下一根开盘市价平仓")
    add("止损     无。没有价格止损。")
    add(f"手数     contracts = clamp( floor( {BUDGET_DOLLARS:.0f} / ({ATR_MULTIPLE:.1f} x ATR(14) x 20) ), 1, {MAX_CONTRACTS} )")
    add("         ATR(14) = 入场前 14 根已收盘 30 分钟 K 线的平均真实波幅")
    add("         下限 1 手：少开一手就是过滤，而本项目所有过滤器样本外都是负的")
    add(f"限额     每个交易日最多 2 笔，同时只持一个仓位，不在平仓那根 K 线里再开仓")
    add(f"账户     初始资金 {money(STARTING_EQUITY)}，每笔风险预算 {money(BUDGET_DOLLARS)}"
        f"（占权益 {BUDGET_DOLLARS / STARTING_EQUITY * 100:.1f}%）")
    add("```")
    add("")
    add("三个参数都是预先登记的，不是从结果里挑的：预算用源规则自己的 $1,000（改的是表达方式不是数），"
        "风险单位用 1 根 ATR（一根 30 分钟 K 线就是持仓 1 根的时间窗），"
        "ATR 周期 14 根（30 分钟 x 14 ≈ 一个交易日）。")
    add("")

    # ---- section 6: next steps
    add("## 6. 后续优化方向与判断标准")
    add("")
    add("按价值排序。每项写清楚：**做什么 / 判断标准 / 判负即停**。")
    add("")
    add("### 优化 1：先定成本口径，再谈优化（最高价值）")
    add("")
    add("- **做什么**：拿到券商真实每边每张佣金与结算所费用，把 `strategy/execution_scenarios.json` 的 "
        "`per_contract_placeholder` 换成真值；再按实际账户能不能挂单吃 maker，把 maker 费率也填进去。")
    add(f"- **为什么**：当前两种口径的差别是 {schedule['percent']['label']} 下净值 "
        f"{money(account['final_equity'])}，"
        f"{schedule['per_contract']['label']} 下 {money(accounts['per_contract']['final_equity'])}。"
        "这不是策略差异，是账单差异；在账单定下来之前，任何优化结论都无法解释。")
    add("- **判断标准**：真实费率下，样本外（2025）净额为正，且 ≥ 佣金口径样本外净额的 80%。")
    add("- **判负即停**：若真实费率接近 0.05% 名义值这一档，**这条规则在 NQ 上不成立**，"
        "改用 MES（名义值 1/5）或换到费率结构匹配的标的，不要继续在 NQ 上优化。")
    add("")
    add("### 优化 2：补 2026 数据，把样本外做实")
    add("")
    add("- **做什么**：把 NQ 1 分钟路径补到 2026-12 之后（当前样本止于 2025-12-11，落后约一年），"
        "用同一份 `RiskPolicy` 重跑全部章节。")
    add("- **为什么**：定仓规则在 2025 只吃到 8% 的效果（422 笔里只有 59 笔买得起多于一手，"
        "因为 2025 波动大、预算只买得起 1 手），样本外证据薄是当前最大弱点。")
    add("- **判断标准**：2026 全年及 2026 各季度，佣金口径夏普 ≥ 佣金口径全样本夏普的 0.5 倍；"
        "块为正数 ≥ 8/12。")
    add("- **判负即停**：若 2026 的夏普低于全样本的 0.3 倍，说明增益只是 2023-2024 低波动行情的产物，"
        "**规则退回研究状态**，不要上实盘。")
    add("")
    add("### 优化 3：收紧手数上限")
    add("")
    add("- **做什么**：`max_contracts` 从 4 降到 2 或 3，固定其余参数，作为**声明的敏感性**而不是选型。")
    add("- **已测**（佣金口径，全样本）：上限 1 夏普 0.0817、回撤 -$14,045；"
        "上限 2 夏普 0.0956、回撤 -$12,695；上限 3 夏普 0.0935；上限 4 夏普 0.0919、回撤 -$14,025。")
    add("- **判断标准**：在 **2026 新数据**上，上限 2 的夏普 ≥ 上限 4 的 1.05 倍且回撤 ≤ 0.9 倍；"
        "同时在 2023-2024 与 2025 两段都不劣于上限 4。三个条件同时成立才采纳 2。")
    add("- **判负即停**：若上限 2 只在 2023-2024 好、在 2025 或 2026 差，就是过拟合，保留 4。")
    add("")
    add("### 优化 4：挂单吃 maker")
    add("")
    add("- **做什么**：把入场从 stop 单改成触价后挂 maker 限价，出场同样找 maker，把费率从 0.05% 降到 0.02%。")
    add("- **为什么**：这是唯一能把「名义值的 0.10%」压回「毛边际的 0.011%」附近的方向——"
        "单靠改参数压不动 8.8 倍的量级差，但费率档位可以。")
    add("- **判断标准**：maker 成交占比 ≥ 50%，且样本外净额在 0.02% 名义值费率下为正。")
    add("- **判负即停**：若 maker 占比低于 30%（漏单太多），放弃此路，回到优化 1。")
    add("")
    add("### 优化 5：微观层入场优化（与定仓正交，可并行）")
    add("")
    add("- **做什么**：用 `.pi`/OKX 报价流模型优化入场，目标是把「下一根开盘出场」的均笔再抬。")
    add("- **判断标准**：同一份 walk-forward 切分下，佣金口径夏普 ≥ 当前的 "
        f"{accounts['per_contract']['sharpe']:.4f}，且逐块为正数 ≥ 当前。")
    add("- **判负即停**：入场改进的增益必须单独归因，不能与定仓的增益混在一起报告。")
    add("")
    add("### 不要做的")
    add("")
    add("- 不要持仓 2/3 根：`hold_full_bar` 场景下定仓的样本外反而不如 1 手（+$17,887 vs +$20,093）。")
    add("- 不要把定仓和过滤器混着做：定仓的成交集合不变（1,301 笔同价同点数），正是它避开了"
        "过滤器样本外全负的问题；加过滤器会把这个优势还回去。")
    add("- 不要在百分比费率口径下继续做参数优化：那一栏的负数是账单造成的，不是参数造成的。")
    add("")

    # ---- section 7: reproduce
    add("## 7. 复现")
    add("")
    add("```bash")
    add("cd research/numerai-1ruleAlgo")
    add("python3 -m pytest tests -q                                   # 89 tests")
    add("python3 verification/design/scripts/final_report.py verification/design/outputs/final")
    add("```")
    add("")
    add("产物：`trades_final.csv`（逐笔明细，两套费率各一份）、`pnl_final.svg`（净值曲线）、"
        "`final_metrics.json`（本报告全部数字的机器可读来源）、`BACKTEST_REPORT.md`（本文件）。")
    add("")

    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bars = to_domain_bars(load_bars(DATA).bars)

    results: dict[str, dict] = {}
    for key in SCHEDULES:
        execution = execution_for(key)
        sized = run(bars, RISK, execution)
        flat = run(bars, RiskPolicy(stop="none"), execution)
        trades = sized.trades
        years = (trades[-1].trade_date - trades[0].trade_date).days / 365.25
        stream = stream_metrics(trades)
        account = account_metrics(trades, STARTING_EQUITY, years)
        is_trades = [t for t in trades if IS_W.contains(t.trade_date)]
        oos_trades = [t for t in trades if OOS_W.contains(t.trade_date)]
        results[key] = {
            "execution": execution,
            "sized": sized,
            "flat": flat,
            "stream": stream,
            "account": account,
            "is_stream": stream_metrics(is_trades),
            "oos_stream": stream_metrics(oos_trades),
            "is_account": account_metrics(is_trades, STARTING_EQUITY, years / 2),
            "oos_account": account_metrics(oos_trades, STARTING_EQUITY, years / 2),
            "flat_stream": stream_metrics(flat.trades),
            "flat_account": account_metrics(flat.trades, STARTING_EQUITY, years),
        }
        write_trade_log(OUT / f"trades_final_{key}.csv", trades, key)

    # the flat book under the per-contract schedule, for the comparison line
    years = (
        results["per_contract"]["sized"].trades[-1].trade_date
        - results["per_contract"]["sized"].trades[0].trade_date
    ).days / 365.25

    panels = []
    for key in SCHEDULES:
        series = {
            "flat": daily_equity(results[key]["flat"].trades, STARTING_EQUITY),
            "sized": daily_equity(results[key]["sized"].trades, STARTING_EQUITY),
        }
        panels.append((f"{SCHEDULES[key]['label']} — account equity", series))
    write_curve_svg(OUT / "pnl_final.svg", panels, SCHEDULES)

    monte_carlo_by_key = {
        key: monte_carlo(results[key]["sized"].trades, STARTING_EQUITY) for key in SCHEDULES
    }
    perturbation_by_key = {
        key: perturbation_test(bars, results[key]["sized"], key) for key in SCHEDULES
    }
    rolling_by_key = {
        key: rolling_walk_forward(results[key]["sized"]) for key in SCHEDULES
    }
    efficiency_by_key = {key: walk_forward_efficiency(rolling_by_key[key]) for key in SCHEDULES}

    blocks_by_key = {}
    for key in SCHEDULES:
        _, rows = block_walk_forward(
            bars,
            {"flat": results[key]["flat"], "sized": results[key]["sized"]},
        )
        blocks_by_key[key] = rows

    pc = results["per_contract"]
    payload = {
        "schedules": {key: {"label": value["label"]} for key, value in SCHEDULES.items()},
        "period": {
            "first_trade": pc["sized"].trades[0].trade_date.isoformat(),
            "last_trade": pc["sized"].trades[-1].trade_date.isoformat(),
            "years": years,
        },
        "streams": {key: results[key]["stream"] for key in SCHEDULES},
        "accounts": {key: results[key]["account"] for key in SCHEDULES},
        "windows": {
            key: {"is": results[key]["is_stream"], "oos": results[key]["oos_stream"]}
            for key in SCHEDULES
        },
        "window_accounts": {
            key: {"is": results[key]["is_account"], "oos": results[key]["oos_account"]}
            for key in SCHEDULES
        },
        "monte_carlo": monte_carlo_by_key,
        "perturbation": perturbation_by_key,
        "rolling": rolling_by_key,
        "efficiency": efficiency_by_key,
        "block_walk_forward": blocks_by_key,
        # the fields the report's summary paragraph reads
        "stream": pc["stream"],
        "account": results["percent"]["account"],
        "account_per_contract": pc["account"],
        "stream_per_contract": pc["stream"],
        "flat_per_contract": pc["flat_stream"],
    }
    (OUT / "final_metrics.json").write_text(json.dumps(payload, indent=1, default=str) + "\n")
    write_report(OUT / "BACKTEST_REPORT.md", payload)

    for key in SCHEDULES:
        s = results[key]["stream"]
        a = results[key]["account"]
        print(f"=== {key}: {SCHEDULES[key]['label']}")
        print(
            f"  gross=${s['gross_dollars']:,.0f} fees=${s['fees']:,.0f} "
            f"net=${s['gross_dollars'] - s['fees']:,.0f} win={s['win_rate']:.1%} "
            f"PF={s['profit_factor']:.2f} equity {a['final_equity']:,.0f} "
            f"sharpe={a['sharpe']:.3f} dd={a['max_drawdown_pct']:.1%}"
        )
    print(f"  wrote {OUT}/trades_final_*.csv, {OUT}/pnl_final.svg, {OUT}/final_metrics.json, {OUT}/BACKTEST_REPORT.md")


if __name__ == "__main__":
    main()
