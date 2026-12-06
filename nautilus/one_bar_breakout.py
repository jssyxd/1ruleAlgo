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
from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from nautilus.fills import (
    FillContract,
    OrderRole,
    OverfillError,
    UnexpectedFillRoleError,
    require_within_ticks,
)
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
        self._fills = FillContract()
        # `instrument_for` builds the instrument with this increment, and the engine refuses an
        # instrument whose increment does not match its precision.
        self._tick = 10.0**-config.price_precision
        self._last_close = 0.0
        self._last_bar_ts = 0
        self._open: dict[str, TradeRecord] = {}
        self._pending_breach: list[TradeRecord] = []
        # client order id to the leg its prints accumulate into; a bar whose simulated book cannot
        # cover the order prints it more than once
        self._prints: dict[str, dict] = {}
        self.trades: list[TradeRecord] = []
        self.entry_fills = 0
        self.entry_repeat_prints = 0
        self.exit_repeat_prints = 0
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
        self._last_close = float(bar.close)
        self._last_bar_ts = bar.ts_event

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
            self._close_position(position, float(bar.close), bar.ts_event)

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
            # Cancelling says nothing about whether the venue will still fill the order, so it must
            # not touch what was declared for it.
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
            self._fills.declare(str(order.client_order_id), OrderRole.ENTRY, float(trigger), bar.ts_event)
            self.submit_order(order)

    def _close_position(self, position, reference_price: float, bar_ts: int) -> None:
        """Submit the closing market order with its role and reference already declared."""
        order = self.order_factory.market(
            instrument_id=self.instrument_id,
            order_side=OrderSide.SELL if position.is_long else OrderSide.BUY,
            quantity=position.quantity,
            time_in_force=TimeInForce.GTC,
            reduce_only=True,
        )
        self._fills.declare(str(order.client_order_id), OrderRole.EXIT, reference_price, bar_ts)
        self.submit_order(order, position_id=position.id)

    def _record_breach(self, record: TradeRecord, bar: Bar) -> None:
        stop_points = self.config.stop_dollars / self.config.dollars_per_point
        if record.side == "long":
            record.stop_breached = float(bar.low) <= record.entry_px - stop_points
        else:
            record.stop_breached = float(bar.high) >= record.entry_px + stop_points

    def _guard_order_quantity(self, client_order_id: str, leg: dict, accumulated: int) -> None:
        """Fail unless the prints of an order still fit inside the quantity it was submitted for."""
        if accumulated > leg["target"]:
            raise OverfillError(
                f"{leg['role'].value} {client_order_id} printed {accumulated} in total, "
                f"more than the {leg['target']:g} it was submitted for"
            )

    def _leg(self, client_order_id: str, role: OrderRole, record: TradeRecord, event, price: float) -> dict:
        """Open an accumulator for an order that may still print, and seed it with its first print."""
        quantity = int(event.last_qty)
        order = self.cache.order(ClientOrderId(client_order_id))
        leg = {
            "role": role,
            "record": record,
            "quantity": quantity,
            "notional": price * quantity,
            "commission": float(event.commission) if event.commission is not None else 0.0,
            # the first print's own price, so a leg that never prints again keeps the price the
            # engine reported rather than a division of it
            "average": price,
            "ts": event.ts_event,
            "order_type": str(event.order_type),
            "liquidity": str(event.liquidity_side),
            # the order cannot print more than it was submitted for, so the accumulator can be
            # retired once the prints add up to it
            "target": float(order.quantity),
        }
        self._guard_order_quantity(client_order_id, leg, quantity)
        return leg

    def _apply_exit(self, leg: dict) -> None:
        record: TradeRecord = leg["record"]
        record.exit_ts = leg["ts"]
        record.exit_px = leg["average"]
        record.exit_reference_px = leg["reference"]
        record.exit_order_type = leg["order_type"]
        record.exit_client_order_id = leg["client_order_id"]
        record.exit_liquidity = leg["liquidity"]
        record.exit_quantity = leg["quantity"]
        record.exit_commission = leg["commission"]
        record.points = (
            record.exit_px - record.entry_px if record.side == "long" else record.entry_px - record.exit_px
        )
        # the leg's own accumulated quantity, which is what actually traded: the configured
        # quantity is only what the order asked for
        record.dollars = record.points * self.config.dollars_per_point * record.exit_quantity
        record.commission = record.entry_commission + record.exit_commission

    def _retire(self, client_order_id: str, leg: dict) -> None:
        """Drop the accumulator of an order whose prints have reached its quantity.

        An exit leg that has printed the whole order has closed the position, so its round trip is
        the one recorded; until then the record stays open and no trade is appended.
        """
        self._prints.pop(client_order_id, None)
        if leg["role"] is OrderRole.EXIT:
            self._open.pop(leg["position_id"])
            self.trades.append(leg["record"])

    def _accumulate(self, client_order_id: str, leg: dict, price: float, quantity: int, commission: float) -> None:
        """Fold a later print of the same order into the leg its first print opened."""
        self._guard_order_quantity(client_order_id, leg, leg["quantity"] + quantity)
        leg["quantity"] += quantity
        leg["notional"] += price * quantity
        leg["commission"] += commission
        leg["average"] = leg["notional"] / leg["quantity"]
        record: TradeRecord = leg["record"]
        if leg["role"] is OrderRole.ENTRY:
            record.entry_px = leg["average"]
            record.entry_quantity = leg["quantity"]
            record.entry_commission = leg["commission"]
        else:
            self._apply_exit(leg)
        if leg["quantity"] >= leg["target"]:
            self._retire(client_order_id, leg)

    def on_order_filled(self, event) -> None:
        client_order_id = str(event.client_order_id)
        declared = self._fills.declared(client_order_id)
        price = float(event.last_px)
        require_within_ticks(
            price, declared.reference_price, self._tick, f"{declared.role.value} {client_order_id}"
        )
        commission = float(event.commission) if event.commission is not None else 0.0
        quantity = int(event.last_qty)
        position_id = str(event.position_id)

        leg = self._prints.get(client_order_id)
        if leg is not None:
            # The engine prints an order once per level its simulated book can cover, so a later
            # print belongs to the leg the first print opened and keeps that leg's declared role.
            self._accumulate(client_order_id, leg, price, quantity, commission)
            if declared.role is OrderRole.ENTRY:
                self.entry_repeat_prints += 1
            else:
                self.exit_repeat_prints += 1
            return

        if declared.role is OrderRole.EXIT:
            if position_id not in self._open:
                raise UnexpectedFillRoleError(
                    f"exit {client_order_id} filled with no open record for position {position_id}"
                )
            # The record stays open until this exit leg has printed the whole order: a partial
            # exit is not a round trip, and a later print has to be able to complete it.
            record = self._open[position_id]
            leg = self._leg(client_order_id, OrderRole.EXIT, record, event, price)
            leg["client_order_id"] = client_order_id
            leg["reference"] = declared.reference_price
            leg["position_id"] = position_id
            self._apply_exit(leg)
            self._prints[client_order_id] = leg
            if leg["quantity"] >= leg["target"]:
                self._retire(client_order_id, leg)
            return

        if position_id in self._open:
            raise UnexpectedFillRoleError(
                f"entry {client_order_id} filled into position {position_id}, which is already open"
            )
        self._entries_today += 1
        self.entry_fills += 1
        record = TradeRecord(
            side="long" if event.order_side == OrderSide.BUY else "short",
            session=self._session,
            entry_ts=event.ts_event,
            entry_px=price,
            entry_reference_px=declared.reference_price,
            entry_order_type=str(event.order_type),
            entry_client_order_id=client_order_id,
            entry_position_id=position_id,
            entry_liquidity=str(event.liquidity_side),
            entry_quantity=quantity,
            entry_commission=commission,
        )
        self._open[position_id] = record
        self._pending_breach.append(record)
        leg = self._leg(client_order_id, OrderRole.ENTRY, record, event, price)
        self._prints[client_order_id] = leg
        if leg["quantity"] >= leg["target"]:
            self._retire(client_order_id, leg)

    def on_stop(self) -> None:
        for position in self.cache.positions_open(instrument_id=self.instrument_id):
            self._close_position(position, self._last_close, self._last_bar_ts)
