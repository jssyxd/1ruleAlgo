"""One Rule, One Bar as a NautilusTrader strategy.

The published rule and this implementation differ in two places, both forced by what a
bar-only Nautilus backtest can fill. The differences are measured, not assumed.

1. Entry fills at the stop trigger price, never at the bar open. A stop-market order fills
   at its trigger even when the bar gaps past it.
2. The exit fills at the close of the entry bar, not at the next bar's open. Any order
   submitted while the entry bar is being processed is drained at the end of that bar and
   fills against the post-bar book, which is the close.

The published $1,000 stop is not enforced. Nautilus cannot attach a contingent stop to a
stop-market entry (bracket entries must be market or limit), so the stop is reported as a
diagnostic: whether the entry bar's adverse extreme crossed the level after the fill.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from nautilus.rule import (
    DAY_BOUNDARY_TZ,
    DEFAULT_EXIT_MODE,
    EQUITY_DAY_BOUNDARY_HOUR,
    LOOKBACK,
    MAX_ENTRIES_PER_DAY,
    STOP_DOLLARS,
    RuleParams,
)


@dataclass
class TradeRecord:
    side: str
    session: str
    entry_ts: int
    entry_px: float
    entry_reference_px: float
    entry_order_type: str
    entry_client_order_id: str
    entry_position_id: str
    entry_liquidity: str
    entry_quantity: int
    entry_commission: float
    exit_ts: int = 0
    exit_px: float = 0.0
    exit_reference_px: float = 0.0
    exit_order_type: str = ""
    exit_client_order_id: str = ""
    exit_liquidity: str = ""
    exit_quantity: int = 0
    exit_commission: float = 0.0
    points: float = 0.0
    dollars: float = 0.0
    commission: float = 0.0
    stop_breached: bool = False


class OneBarBreakoutConfig(StrategyConfig, kw_only=True):
    instrument_id: str
    bar_type: str
    lookback: int = LOOKBACK
    max_entries_per_day: int = MAX_ENTRIES_PER_DAY
    trade_quantity: int = 1
    dollars_per_point: float = 1.0
    price_precision: int = 2
    stop_dollars: float = STOP_DOLLARS
    day_boundary_tz: str = DAY_BOUNDARY_TZ
    day_boundary_hour: int = EQUITY_DAY_BOUNDARY_HOUR
    exit_mode: str = DEFAULT_EXIT_MODE  # entry_bar_close | next_bar_close

    @classmethod
    def from_params(cls, params: RuleParams, **overrides) -> "OneBarBreakoutConfig":
        return cls(
            lookback=params.lookback,
            max_entries_per_day=params.max_entries_per_day,
            stop_dollars=params.stop_dollars,
            day_boundary_tz=params.day_boundary_tz,
            day_boundary_hour=params.day_boundary_hour,
            exit_mode=params.exit_mode,
            **overrides,
        )


class OneBarBreakout(Strategy):
    def __init__(self, config: OneBarBreakoutConfig) -> None:
        super().__init__(config)
        self.instrument_id = InstrumentId.from_str(config.instrument_id)
        self.bar_type = BarType.from_str(config.bar_type)
        self._highs: deque[float] = deque(maxlen=config.lookback)
        self._lows: deque[float] = deque(maxlen=config.lookback)
        self._tz = ZoneInfo(config.day_boundary_tz)
        self._session = ""
        self._entries_today = 0
        self._entry_order_ids: set[str] = set()
        self._open: dict[str, TradeRecord] = {}
        self._entry_triggers: dict[str, float] = {}
        self._exit_references: dict[str, float] = {}
        self._pending_breach: list[TradeRecord] = []
        self.trades: list[TradeRecord] = []
        self.entry_fills = 0
        self.skipped_by_cap = 0

    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)

    def _session_key(self, ts_ns: int) -> str:
        from datetime import datetime, timedelta

        local = datetime.fromtimestamp(ts_ns / 1e9, tz=self._tz) - timedelta(hours=self.config.day_boundary_hour)
        return local.strftime("%Y-%m-%d")

    def on_bar(self, bar: Bar) -> None:
        session = self._session_key(bar.ts_event)
        if session != self._session:
            self._session = session
            self._entries_today = 0

        for record in list(self._pending_breach):
            self._record_breach(record, bar)
        self._pending_breach.clear()

        for position in self.cache.positions_open(instrument_id=self.instrument_id):
            record = self._open.get(str(position.id))
            if (
                self.config.exit_mode == "next_bar_close"
                and record is not None
                and record.entry_ts == bar.ts_event
            ):
                continue
            self._exit_references[str(position.id)] = float(bar.close)
            self.close_position(position)

        self._highs.append(float(bar.high))
        self._lows.append(float(bar.low))

        desired: dict[OrderSide, Price] = {}
        capacity = self.config.max_entries_per_day - self._entries_today
        window_ready = len(self._highs) >= self.config.lookback
        if window_ready and capacity > 0 and not self.cache.positions_open(instrument_id=self.instrument_id):
            high_level = Price.from_str(f"{max(self._highs):.{self.config.price_precision}f}")
            low_level = Price.from_str(f"{min(self._lows):.{self.config.price_precision}f}")
            desired = {OrderSide.BUY: high_level, OrderSide.SELL: low_level}
            if capacity == 1:
                # Only one entry may remain today, so keep the level nearer the signal bar's close.
                nearer = min(desired, key=lambda side: abs(float(desired[side]) - float(bar.close)))
                desired = {nearer: desired[nearer]}
            # A stop that the market has already reached would fill inside this bar's drain and
            # can round-trip in the same instant, so only levels still ahead of the market are sent.
            desired = {
                side: trigger
                for side, trigger in desired.items()
                if (side == OrderSide.BUY and float(trigger) > float(bar.close))
                or (side == OrderSide.SELL and float(trigger) < float(bar.close))
            }
        elif window_ready and capacity <= 0:
            self.skipped_by_cap += 1

        resting = {
            order.side: order
            for order in self.cache.orders_open(instrument_id=self.instrument_id, strategy_id=self.id)
        }
        kept: set[OrderSide] = set()
        for side, order in resting.items():
            if side in desired and order.trigger_price == desired[side]:
                kept.add(side)
                continue
            self._entry_order_ids.discard(str(order.client_order_id))
            self.cancel_order(order)
        quantity = Quantity.from_int(self.config.trade_quantity)
        for side, trigger in desired.items():
            if side in kept:
                continue
            order = self.order_factory.stop_market(
                instrument_id=self.instrument_id,
                order_side=side,
                quantity=quantity,
                trigger_price=trigger,
                time_in_force=TimeInForce.GTC,
            )
            self._entry_order_ids.add(str(order.client_order_id))
            self._entry_triggers[str(order.client_order_id)] = float(trigger)
            self.submit_order(order)

    def _record_breach(self, record: TradeRecord, bar: Bar) -> None:
        stop_points = self.config.stop_dollars / self.config.dollars_per_point
        if record.side == "long":
            record.stop_breached = float(bar.low) <= record.entry_px - stop_points
        else:
            record.stop_breached = float(bar.high) >= record.entry_px + stop_points

    def on_order_filled(self, event) -> None:
        client_order_id = str(event.client_order_id)
        price = float(event.last_px)
        commission = float(event.commission) if event.commission is not None else 0.0
        position_id = str(event.position_id)
        if client_order_id in self._entry_order_ids:
            self._entry_order_ids.discard(client_order_id)
            self._entries_today += 1
            self.entry_fills += 1
            record = TradeRecord(
                side="long" if event.order_side == OrderSide.BUY else "short",
                session=self._session,
                entry_ts=event.ts_event,
                entry_px=price,
                entry_reference_px=self._entry_triggers.pop(client_order_id, price),
                entry_order_type=str(event.order_type),
                entry_client_order_id=client_order_id,
                entry_position_id=position_id,
                entry_liquidity=str(event.liquidity_side),
                entry_quantity=int(event.last_qty),
                entry_commission=commission,
            )
            self._open[position_id] = record
            self._pending_breach.append(record)
            return

        record = self._open.pop(position_id, None)
        if record is None:
            return
        record.exit_ts = event.ts_event
        record.exit_px = price
        record.exit_reference_px = self._exit_references.pop(position_id, price)
        record.exit_order_type = str(event.order_type)
        record.exit_client_order_id = client_order_id
        record.exit_liquidity = str(event.liquidity_side)
        record.exit_quantity = int(event.last_qty)
        record.exit_commission = commission
        record.points = (
            record.exit_px - record.entry_px if record.side == "long" else record.entry_px - record.exit_px
        )
        record.dollars = record.points * self.config.dollars_per_point * self.config.trade_quantity
        record.commission = record.entry_commission + record.exit_commission
        self.trades.append(record)

    def on_stop(self) -> None:
        for position in self.cache.positions_open(instrument_id=self.instrument_id):
            self._exit_references[str(position.id)] = float(position.avg_px_open)
            self.close_position(position)
