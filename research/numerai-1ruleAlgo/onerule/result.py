"""Projections of the event log. Every reported number comes from here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Mapping

from .domain import (
    Bar,
    EntryCapped,
    EntryExpired,
    EntryFilled,
    EntrySuppressed,
    Event,
    ExitReason,
    FilterRejected,
    PositionExited,
    RunHalted,
    Side,
    SuppressionReason,
    Trade,
)
from .engine import State
from .execute import EntryPolicy, ExecutionSpec, ExitPolicy
from .fees import Liquidity
from .spec import RunSpec, SampleWindow


def project_trades(events: tuple[Event, ...], spec: RunSpec) -> tuple[Trade, ...]:
    """Pair each EntryFilled with the PositionExited that follows it."""
    trades: list[Trade] = []
    entry: EntryFilled | None = None
    for event in events:
        if isinstance(event, EntryFilled):
            entry = event
        elif isinstance(event, PositionExited) and entry is not None:
            points = event.price - entry.price if entry.side is Side.LONG else entry.price - event.price
            fees = entry.fee_dollars + event.fee_dollars
            contracts = entry.contracts
            trades.append(
                Trade(
                    trade_id=len(trades) + 1,
                    trade_date=entry.trade_date,
                    segment=entry.levels.segment,
                    side=entry.side,
                    entry_bar_start=entry.bar_start,
                    entry_price=entry.price,
                    stop_price=entry.stop_price,
                    exit_bar_start=event.price_bar_start,
                    exit_price=event.price,
                    exit_reason=event.reason,
                    points=points,
                    fees=fees,
                    dollars=points * spec.contract.multiplier * contracts - fees,
                    contracts=contracts,
                )
            )
            entry = None
    return tuple(trades)


def unclosed_entries(events: tuple[Event, ...]) -> tuple[EntryFilled, ...]:
    """Entries that never got an exit, which only a halt or a truncated feed can produce."""
    entry: EntryFilled | None = None
    for event in events:
        if isinstance(event, EntryFilled):
            entry = event
        elif isinstance(event, PositionExited):
            entry = None
    return () if entry is None else (entry,)


def holding_bars(trade: Trade, bar_seconds: int) -> float:
    """Bars between the entry bar and the bar that supplied the exit price."""
    return (trade.exit_bar_start - trade.entry_bar_start).total_seconds() / bar_seconds


def equity_curve(trades: tuple[Trade, ...]) -> list[tuple[date, float]]:
    """Cumulative dollars by trade date, in trade order."""
    running = 0.0
    out: list[tuple[date, float]] = []
    for trade in trades:
        running += trade.dollars
        out.append((trade.trade_date, running))
    return out


@dataclass(frozen=True, slots=True)
class Summary:
    label: str
    symbol: str
    sample_start: date
    sample_end: date
    bars: int
    partial_bars: int
    trades: int
    longs: int
    shorts: int
    gross_points: float
    net_dollars: float
    win_rate: float | None
    avg_dollars: float | None
    profit_factor: float | None
    max_drawdown_dollars: float
    worst_trade_dollars: float
    trades_over_risk_dollars: int
    exits: Mapping[ExitReason, int]
    suppressions: Mapping[SuppressionReason, int]
    unclosed_positions: int
    halted: bool
    halted_at: datetime | None
    risk_dollars: float
    scenario: str
    execution: ExecutionSpec
    expired_entries: int
    entry_limit_attempts: int
    entry_limit_fills: int
    entry_limit_expired: int
    ladder_rung_fills: Mapping[int, int]
    ladder_degraded: int
    maker_fills: int
    taker_fills: int
    filter_rejections: Mapping[str, int]
    entry_ladder_rung_fills: Mapping[int, int]
    entry_ladder_expired: int
    entry_ladder_no_rung: int
    capped_touches: int

    def as_row(self) -> dict[str, object]:
        execution = self.execution
        return {
            "label": self.label,
            "symbol": self.symbol,
            "sample": f"{self.sample_start}..{self.sample_end}",
            "bars": self.bars,
            "partial_bars": self.partial_bars,
            "trades": self.trades,
            "longs": self.longs,
            "shorts": self.shorts,
            "gross_points": round(self.gross_points, 2),
            "net_dollars": round(self.net_dollars, 2),
            "avg_dollars": None if self.avg_dollars is None else round(self.avg_dollars, 2),
            "win_rate": None if self.win_rate is None else round(self.win_rate, 4),
            "profit_factor": None if self.profit_factor is None else round(self.profit_factor, 3),
            "max_drawdown_dollars": round(self.max_drawdown_dollars, 2),
            "worst_trade_dollars": round(self.worst_trade_dollars, 2),
            "trades_over_risk_dollars": self.trades_over_risk_dollars,
            "unclosed_positions": self.unclosed_positions,
            "halted": self.halted,
            "halted_at": None if self.halted_at is None else self.halted_at.isoformat(),
            "risk_dollars": self.risk_dollars,
            "scenario": self.scenario,
            "entry_policy": execution.entry.value,
            "exit_policy": execution.exit.value,
            "exit_reference": None if execution.exit_reference is None else execution.exit_reference.value,
            "maker_slippage_ticks": execution.maker_slippage_ticks,
            "taker_slippage_ticks": execution.taker_slippage_ticks,
            "maker_rate": execution.fees.maker_rate,
            "taker_rate": execution.fees.taker_rate,
            "maker_per_contract": execution.fees.maker_per_contract,
            "taker_per_contract": execution.fees.taker_per_contract,
            "expired_entries": self.expired_entries,
            "entry_limit_attempts": self.entry_limit_attempts,
            "entry_limit_fills": self.entry_limit_fills,
            "entry_limit_expired": self.entry_limit_expired,
            "ladder_rung_fills": {str(rung): count for rung, count in sorted(self.ladder_rung_fills.items())},
            "ladder_degraded": self.ladder_degraded,
            "maker_fills": self.maker_fills,
            "taker_fills": self.taker_fills,
            "filter_rejections": dict(sorted(self.filter_rejections.items())),
            "entry_ladder_rung_fills": {
                str(rung): count for rung, count in sorted(self.entry_ladder_rung_fills.items())
            },
            "entry_ladder_expired": self.entry_ladder_expired,
            "entry_ladder_no_rung": self.entry_ladder_no_rung,
            "capped_touches": self.capped_touches,
        }


@dataclass(frozen=True, slots=True)
class BacktestResult:
    spec: RunSpec
    bars: tuple[Bar, ...]
    events: tuple[Event, ...]
    final_state: State

    @property
    def trades(self) -> tuple[Trade, ...]:
        return project_trades(self.events, self.spec)

    def summary(self, sample: SampleWindow) -> Summary:
        halt = next((event for event in self.events if isinstance(event, RunHalted)), None)
        limit = halt.bar_start if halt is not None else None
        window_bars = [bar for bar in self.bars if sample.contains(bar.trade_date)]
        if not window_bars:
            raise ValueError(f"sample {sample.label} contains no bars")
        bars = [bar for bar in window_bars if limit is None or bar.start <= limit]
        halted = halt is not None and halt.bar_start <= window_bars[-1].start
        trades = tuple(trade for trade in self.trades if sample.contains(trade.trade_date))

        dollars = [trade.dollars for trade in trades]
        wins = [value for value in dollars if value > 0]
        losses = [value for value in dollars if value < 0]
        equity = 0.0
        peak = 0.0
        drawdown = 0.0
        for value in dollars:
            equity += value
            peak = max(peak, equity)
            drawdown = min(drawdown, equity - peak)

        execution = self.spec.execution
        bar_dates = {bar.start: bar.trade_date for bar in self.bars}
        exits: dict[ExitReason, int] = {reason: 0 for reason in ExitReason}
        suppressions: dict[SuppressionReason, int] = {reason: 0 for reason in SuppressionReason}
        ladder_rung_fills: dict[int, int] = {}
        entry_ladder_rung_fills: dict[int, int] = {}
        filter_rejections: dict[str, int] = {}
        expired = entry_limit_fills = entry_limit_expired = entry_ladder_expired = 0
        entry_ladder_no_rung = 0
        capped_touches = ladder_degraded = maker_fills = taker_fills = 0
        for event in self.events:
            if isinstance(event, EntryFilled):
                trade_date = bar_dates.get(event.bar_start)
                if trade_date is None or not sample.contains(trade_date):
                    continue
                if event.liquidity is Liquidity.MAKER:
                    maker_fills += 1
                else:
                    taker_fills += 1
                if execution.entry is EntryPolicy.LIMIT_AFTER_TOUCH:
                    entry_limit_fills += 1
                if execution.entry is EntryPolicy.ENTRY_LADDER and event.rung is not None:
                    entry_ladder_rung_fills[event.rung] = (
                        entry_ladder_rung_fills.get(event.rung, 0) + 1
                    )
            elif isinstance(event, EntryExpired):
                trade_date = bar_dates.get(event.bar_start)
                if trade_date is None or not sample.contains(trade_date):
                    continue
                expired += 1
                if execution.entry is EntryPolicy.LIMIT_AFTER_TOUCH:
                    entry_limit_expired += 1
                if execution.entry is EntryPolicy.ENTRY_LADDER:
                    entry_ladder_expired += 1
                    if not event.rungs:
                        entry_ladder_no_rung += 1
            elif isinstance(event, EntryCapped):
                trade_date = bar_dates.get(event.bar_start)
                if trade_date is not None and sample.contains(trade_date):
                    capped_touches += 1
            elif isinstance(event, FilterRejected):
                trade_date = bar_dates.get(event.bar_start)
                if trade_date is not None and sample.contains(trade_date):
                    filter_rejections[event.name] = filter_rejections.get(event.name, 0) + 1
            elif isinstance(event, PositionExited):
                trade_date = bar_dates.get(event.price_bar_start)
                if trade_date is None or not sample.contains(trade_date):
                    continue
                exits[event.reason] += 1
                if event.liquidity is Liquidity.MAKER:
                    maker_fills += 1
                else:
                    taker_fills += 1
                if event.reason is ExitReason.LADDER_RUNG and event.rung is not None:
                    ladder_rung_fills[event.rung] = ladder_rung_fills.get(event.rung, 0) + 1
                if (
                    event.reason is ExitReason.NEXT_BAR_CLOSE
                    and execution.exit is ExitPolicy.LIMIT_LADDER
                ):
                    ladder_degraded += 1
            elif isinstance(event, EntrySuppressed):
                trade_date = bar_dates.get(event.bar_start)
                if trade_date is not None and sample.contains(trade_date):
                    suppressions[event.reason] += 1

        return Summary(
            label=sample.label,
            symbol=self.spec.contract.symbol,
            sample_start=sample.start,
            sample_end=sample.end,
            bars=len(bars),
            partial_bars=sum(1 for bar in bars if bar.minutes < self.spec.bar_seconds // 60),
            trades=len(trades),
            longs=sum(1 for trade in trades if trade.side is Side.LONG),
            shorts=sum(1 for trade in trades if trade.side is Side.SHORT),
            gross_points=sum(trade.points for trade in trades),
            net_dollars=sum(dollars),
            win_rate=None if not trades else len(wins) / len(trades),
            avg_dollars=None if not trades else sum(dollars) / len(trades),
            profit_factor=None if not losses else sum(wins) / abs(sum(losses)),
            max_drawdown_dollars=drawdown,
            worst_trade_dollars=min(dollars) if dollars else 0.0,
            trades_over_risk_dollars=sum(1 for value in dollars if value < -self.spec.config.risk_dollars),
            exits=exits,
            suppressions=suppressions,
            unclosed_positions=sum(
                1 for entry in unclosed_entries(self.events) if sample.contains(entry.trade_date)
            ),
            halted=halted,
            halted_at=halt.bar_start if halted else None,
            risk_dollars=self.spec.config.risk_dollars,
            scenario=self.spec.scenario,
            execution=execution,
            expired_entries=expired,
            entry_limit_attempts=entry_limit_fills + entry_limit_expired,
            entry_limit_fills=entry_limit_fills,
            entry_limit_expired=entry_limit_expired,
            ladder_rung_fills=ladder_rung_fills,
            ladder_degraded=ladder_degraded,
            maker_fills=maker_fills,
            taker_fills=taker_fills,
            filter_rejections=filter_rejections,
            entry_ladder_rung_fills=entry_ladder_rung_fills,
            entry_ladder_expired=entry_ladder_expired,
            entry_ladder_no_rung=entry_ladder_no_rung,
            capped_touches=capped_touches,
        )
