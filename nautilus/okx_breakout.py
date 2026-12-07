"""One Rule, One Bar on OKX QQQ-USDT-SWAP, driven by bars for signals and quotes for execution.

The published rule, restated for a perpetual swap on a 20 USDT account:

* signal   50 closed 30m bars; long trigger `HH = max(high[t-50:t])`, short trigger `LL = min(low[t-50:t])`
* entry    buy stop at `HH`, sell stop at `LL`, resting for exactly one bar (GTD at the bar close)
* exit     market close at the next bar's open
* stop     fixed fraction of entry notional, live only inside the entry bar
* cap      at most 2 entries per UTC day; with one entry left only the level nearer the
           previous close is kept
* sizing   notional = leverage x equity (or a fixed notional, `sizing="fixed_notional"`)

Bars arrive at their close, so the levels for the next bar are known before that bar's first
quote. Every entry is a stop or limit order that can expire unfilled, and an exit is only ever
submitted from a filled entry, so an unfilled entry never produces a closing order.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.enums import LiquiditySide, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import ClientOrderId, InstrumentId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from nautilus.fills import FillContract, OrderRole, UnexpectedFillRoleError
from nautilus.rule import LOOKBACK, MAX_ENTRIES_PER_DAY


@dataclass
class TradeRecord:
    trade_id: int
    side: str
    session: str
    entry_bar_ts: int
    entry_ts: int
    entry_level: float
    entry_px: float
    entry_liquidity: str
    entry_commission: float
    entry_qty: float
    stop_level: float
    exit_bar_ts: int = 0
    exit_ts: int = 0
    exit_px: float = 0.0
    exit_reason: str = ""
    exit_liquidity: str = ""
    exit_commission: float = 0.0
    exit_qty: float = 0.0


class OkxBreakoutConfig(StrategyConfig, kw_only=True):
    instrument_id: str
    bar_type: str
    lookback: int = LOOKBACK
    max_entries_per_day: int = MAX_ENTRIES_PER_DAY
    leverage: float = 3.0
    sizing: str = "leveraged"  # leveraged | fixed_notional
    fixed_notional: float = 60.0
    stop_pct: float = 0.005
    entry_mode: str = "stop_market"  # stop_market | stop_limit | limit_after_trigger
    trigger_delay_quotes: int = 1  # quotes the level must be touched before the order is sent
    queue_trades: float = 5.0  # queue ahead, in units of the previous bar's average print
    stop_limit_ticks: int = 2
    limit_offset_ticks: int = 1
    use_stop_loss: bool = True
    slippage_buffer: float = 0.005
    bar_ns: int = 1_800_000_000_000
    price_precision: int = 2
    size_precision: int = 2
    tick: float = 0.01
    lot: float = 0.01
    min_quantity: float = 0.01
    min_notional: float = 0.0
    quote_currency: str = "USDT"
    maintenance_margin_rate: float = 0.0065


class OkxBreakout(Strategy):
    def __init__(self, config: OkxBreakoutConfig) -> None:
        super().__init__(config)
        self.instrument_id = InstrumentId.from_str(config.instrument_id)
        self.bar_type = BarType.from_str(config.bar_type)
        self._highs: deque[float] = deque(maxlen=config.lookback)
        self._lows: deque[float] = deque(maxlen=config.lookback)
        self._bar_ts = 0
        self._session = ""
        self._entries_today = 0
        self._levels: dict[OrderSide, float] = {}
        self._fills = FillContract()
        self._entry_orders: dict[str, dict] = {}
        self._exit_orders: dict[str, str] = {}
        self._stop_order_id: str | None = None
        self._open: TradeRecord | None = None
        self._pending_exit = False
        self._last_bid = 0.0
        self._last_ask = 0.0
        self._previous_close = 0.0
        self._armed: dict[OrderSide, float] = {}
        self._entry_submitted = False
        self._trigger_streak: dict[OrderSide, int] = {}
        self._quotes_in_bar = 0
        self._print_volume = 0.0
        self._entry_fills: dict[str, dict] = {}
        self._trade_seq = 0

        self.fill_model = None
        self.trades: list[TradeRecord] = []
        self.submissions: list[tuple[int, str, float]] = []  # (bar_ts, side, level)
        self.diagnostics: dict[str, int] = {
            "entries_submitted": 0,
            "entry_fills": 0,
            "skipped_by_cap": 0,
            "skipped_margin": 0,
            "below_min_size": 0,
            "below_min_notional": 0,
            "stops_triggered": 0,
            "liquidations": 0,
            "forced_exits": 0,
            "bars_without_level": 0,
            # a later print of an order whose leg was already recorded; the role is known, the
            # print is not part of the recorded leg
            "entry_prints_after_record": 0,
            "exit_prints_after_record": 0,
        }

    # -- wiring -----------------------------------------------------------------------
    def attach(self, fill_model) -> None:
        self.fill_model = fill_model

    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)
        self.subscribe_quote_ticks(self.instrument_id)

    # -- helpers ----------------------------------------------------------------------
    def _bar_of(self, ts_ns: int) -> int:
        return ts_ns - ts_ns % self.config.bar_ns

    def _expire(self, bar_ts: int) -> datetime:
        return datetime.fromtimestamp((bar_ts + self.config.bar_ns - 1) / 1e9, tz=timezone.utc)

    def _price(self, value: float) -> Price:
        return Price.from_str(f"{value:.{self.config.price_precision}f}")

    def _quantity(self, value: float) -> Quantity:
        return Quantity.from_str(f"{value:.{self.config.size_precision}f}")

    def _balance(self) -> tuple[float, float]:
        from nautilus_trader.model.objects import Currency

        currency = Currency.from_str(self.config.quote_currency)
        account = self.cache.account_for_venue(self.instrument_id.venue)
        return float(account.balance_total(currency)), float(account.balance_free(currency))

    def _size_for(self, level: float) -> float | None:
        total, free = self._balance()
        notional = (
            self.config.leverage * total if self.config.sizing == "leveraged" else self.config.fixed_notional
        )
        quantity = int(notional / level / self.config.lot) * self.config.lot
        if quantity < self.config.min_quantity:
            self.diagnostics["below_min_size"] += 1
            return None
        if quantity * level < self.config.min_notional:
            self.diagnostics["below_min_notional"] += 1
            return None
        required = quantity * level * (1 + self.config.slippage_buffer) / self.config.leverage
        if required > free:
            self.diagnostics["skipped_margin"] += 1
            return None
        return quantity

    # -- signals ----------------------------------------------------------------------
    def on_bar(self, bar: Bar) -> None:
        """A closed bar: retire this bar's orders, extend the window, publish the next levels.

        The cancel is explicit because a GTD order does not reliably die at the bar event: the
        engine fills a matching order before it applies an expiry that lands on the same
        timestamp, so a stale entry could otherwise fill on the next bar's open.
        """
        self._cancel_entries()
        if self._stop_order_id is not None:
            stop_order = self.cache.order(ClientOrderId(self._stop_order_id))
            if stop_order is not None and stop_order.is_open:
                self.cancel_order(stop_order)
                self._exit_orders.pop(self._stop_order_id, None)
                if self.fill_model is not None:
                    self.fill_model.release_order(self._stop_order_id)
            self._stop_order_id = None
        self._highs.append(float(bar.high))
        self._lows.append(float(bar.low))
        # the next bar's prints are sized from this bar's average print, never from its own
        self._print_volume = float(bar.volume) / max(self._quotes_in_bar, 1)
        self._quotes_in_bar = 0
        if self.fill_model is not None:
            # the next bar's liquidity is scaled by the volume that just printed
            self.fill_model.set_bar(bar.ts_event + 1, float(bar.volume))
        self._levels = {}
        if len(self._highs) < self.config.lookback:
            self.diagnostics["bars_without_level"] += 1
            return
        self._levels = {OrderSide.BUY: max(self._highs), OrderSide.SELL: min(self._lows)}
        self._previous_close = float(bar.close)

    # -- execution --------------------------------------------------------------------
    def on_quote_tick(self, tick: QuoteTick) -> None:
        self._last_bid = float(tick.bid_price)
        self._last_ask = float(tick.ask_price)
        self._quotes_in_bar += 1
        if self.fill_model is not None:
            self.fill_model.observe_quote(tick.ts_event, self._last_bid, self._last_ask, self._print_volume)
        bar_ts = self._bar_of(tick.ts_event)
        if bar_ts != self._bar_ts:
            self._start_bar(bar_ts)
        elif self.config.entry_mode == "limit_after_trigger":
            self._check_trigger()
        self._check_liquidation()

    def _start_bar(self, bar_ts: int) -> None:
        self._bar_ts = bar_ts
        session = datetime.fromtimestamp(bar_ts / 1e9, tz=timezone.utc).strftime("%Y-%m-%d")
        if session != self._session:
            self._session = session
            self._entries_today = 0

        if self._open is not None and not self._pending_exit:
            self._submit_exit("next_open")

        capacity = self.config.max_entries_per_day - self._entries_today
        if capacity <= 0:
            self.diagnostics["skipped_by_cap"] += 1
            return
        levels = dict(self._levels)
        if capacity == 1 and len(levels) == 2:
            nearer = min(levels, key=lambda side: abs(levels[side] - self._previous_close))
            levels = {nearer: levels[nearer]}
        self._armed = levels if self.config.entry_mode == "limit_after_trigger" else {}
        self._entry_submitted = False
        self._trigger_streak = {}
        if self._open is None and not self._pending_exit and levels:
            if self.config.entry_mode == "limit_after_trigger":
                self._check_trigger()  # arm only; the order waits for the breakout
            else:
                self._submit_entries(bar_ts, levels)

    def _check_trigger(self) -> None:
        """Maker entry: once the level is touched, rest a limit at the level and wait for a fill."""
        if self._entry_submitted or self._open is not None or self._pending_exit:
            return
        if self._entries_today >= self.config.max_entries_per_day:
            return
        for side, level in self._armed.items():
            triggered = (
                (side == OrderSide.BUY and self._last_ask >= level)
                or (side == OrderSide.SELL and self._last_bid <= level)
            )
            streak = self._trigger_streak.get(side, 0) + 1 if triggered else 0
            self._trigger_streak[side] = streak
            if streak >= self.config.trigger_delay_quotes:
                self._submit_entries(self._bar_ts, {side: level})
                self._entry_submitted = True
                return

    def _submit_entries(self, bar_ts: int, levels: dict[OrderSide, float]) -> None:
        tick = self.config.tick
        for side, level in levels.items():
            quantity = self._size_for(level)
            if quantity is None:
                continue
            expire = self._expire(bar_ts)
            if self.config.entry_mode == "stop_market":
                order = self.order_factory.stop_market(
                    instrument_id=self.instrument_id,
                    order_side=side,
                    quantity=self._quantity(quantity),
                    trigger_price=self._price(level),
                    time_in_force=TimeInForce.GTD,
                    expire_time=expire,
                )
            elif self.config.entry_mode == "stop_limit":
                offset = tick * self.config.stop_limit_ticks
                limit = level + offset if side == OrderSide.BUY else level - offset
                order = self.order_factory.stop_limit(
                    instrument_id=self.instrument_id,
                    order_side=side,
                    quantity=self._quantity(quantity),
                    trigger_price=self._price(level),
                    price=self._price(limit),
                    time_in_force=TimeInForce.GTD,
                    expire_time=expire,
                )
            else:  # passive limit at the breakout level, resting after the trigger
                offset = tick * self.config.limit_offset_ticks
                limit = level + offset if side == OrderSide.BUY else level - offset
                order = self.order_factory.limit(
                    instrument_id=self.instrument_id,
                    order_side=side,
                    quantity=self._quantity(quantity),
                    price=self._price(limit),
                    time_in_force=TimeInForce.GTD,
                    expire_time=expire,
                )
            client_order_id = str(order.client_order_id)
            self._fills.declare(client_order_id, OrderRole.ENTRY, level, bar_ts)
            self._entry_orders[client_order_id] = {
                "side": side,
                "level": level,
                "bar_ts": bar_ts,
                "quantity": quantity,
            }
            if self.config.entry_mode == "limit_after_trigger" and self.fill_model is not None:
                self.fill_model.register_order(
                    client_order_id,
                    side,
                    float(order.price),
                    quantity,
                    self.config.queue_trades * self._print_volume,
                )
            self.diagnostics["entries_submitted"] += 1
            self.submissions.append((bar_ts, "BUY" if side == OrderSide.BUY else "SELL", level))
            self.submit_order(order)

    def _cancel_entries(self) -> None:
        for client_order_id in list(self._entry_orders):
            order = self.cache.order(ClientOrderId(client_order_id))
            if order is not None and order.is_open:
                self.cancel_order(order)
                self._entry_orders.pop(client_order_id, None)
                if self.fill_model is not None:
                    self.fill_model.release_order(client_order_id)

    def _submit_exit(self, reason: str) -> None:
        if self._stop_order_id is not None:
            stop_order = self.cache.order(ClientOrderId(self._stop_order_id))
            if stop_order is not None and stop_order.is_open:
                self.cancel_order(stop_order)
                self._exit_orders.pop(self._stop_order_id, None)
                if self.fill_model is not None:
                    self.fill_model.release_order(self._stop_order_id)
            self._stop_order_id = None
        for position in self.cache.positions_open(instrument_id=self.instrument_id):
            side = OrderSide.SELL if position.is_long else OrderSide.BUY
            order = self.order_factory.market(
                instrument_id=self.instrument_id,
                order_side=side,
                quantity=position.quantity,
                reduce_only=True,
            )
            client_order_id = str(order.client_order_id)
            # the quote this market order is expected to hit; the book walk moves the fill from here
            reference = self._last_bid if side == OrderSide.SELL else self._last_ask
            self._fills.declare(client_order_id, OrderRole.EXIT, reference, self._bar_ts)
            self._exit_orders[client_order_id] = reason
            self._pending_exit = True
            if reason == "liquidation":
                self.diagnostics["liquidations"] += 1
            if reason == "forced":
                self.diagnostics["forced_exits"] += 1
            self.submit_order(order)

    def _check_liquidation(self) -> None:
        if self._open is None or self._pending_exit:
            return
        mark = self._last_bid if self._open.side == "long" else self._last_ask
        sign = 1.0 if self._open.side == "long" else -1.0
        unrealized = (mark - self._open.entry_px) * self._open.entry_qty * sign
        total, _ = self._balance()
        maintenance = self._open.entry_qty * mark * self.config.maintenance_margin_rate
        if total + unrealized <= maintenance:
            self._submit_exit("liquidation")

    # -- order events -----------------------------------------------------------------
    def on_order_filled(self, event) -> None:
        client_order_id = str(event.client_order_id)
        declared = self._fills.declared(client_order_id)
        self._release(event)
        price = float(event.last_px)
        quantity = float(event.last_qty)
        commission = float(event.commission) if event.commission is not None else 0.0
        liquidity = {
            LiquiditySide.MAKER: "MAKER",
            LiquiditySide.TAKER: "TAKER",
        }.get(event.liquidity_side, "UNKNOWN")

        if declared.role is OrderRole.ENTRY:
            partial = self._entry_fills.get(client_order_id)
            if partial is not None:
                # a large order walks the book, so the record has to accumulate every print
                partial["quantity"] += quantity
                partial["notional"] += price * quantity
                partial["commission"] += commission
                self._open.entry_qty = partial["quantity"]
                self._open.entry_px = partial["notional"] / partial["quantity"]
                self._open.entry_commission = partial["commission"]
                self._finalise_entry(client_order_id)
                return

            entry = self._entry_orders.get(client_order_id)
            if entry is None:
                self.diagnostics["entry_prints_after_record"] += 1
                return
            self._cancel_entries()
            self._entries_today += 1
            self.diagnostics["entry_fills"] += 1
            self._trade_seq += 1
            side = "long" if entry["side"] == OrderSide.BUY else "short"
            stop_distance = entry["level"] * self.config.stop_pct
            raw_stop = price - stop_distance if side == "long" else price + stop_distance
            stop_level = round(raw_stop, self.config.price_precision)  # the order's real trigger
            self._open = TradeRecord(
                trade_id=self._trade_seq,
                side=side,
                session=self._session,
                entry_bar_ts=entry["bar_ts"],
                entry_ts=event.ts_event,
                entry_level=entry["level"],
                entry_px=price,
                entry_liquidity=liquidity,
                entry_commission=commission,
                entry_qty=quantity,
                stop_level=stop_level,
            )
            self._entry_fills[client_order_id] = {
                "quantity": quantity,
                "notional": price * quantity,
                "commission": commission,
                "bar_ts": entry["bar_ts"],
            }
            self._finalise_entry(client_order_id)
            return

        reason = self._exit_orders.get(client_order_id)
        if reason is None:
            self.diagnostics["exit_prints_after_record"] += 1
            return
        if self._open is None:
            raise UnexpectedFillRoleError(f"exit {client_order_id} filled with no open trade to close")
        self._exit_orders.pop(client_order_id)
        if reason == "stop_loss":
            self.diagnostics["stops_triggered"] += 1
        record = self._open
        record.exit_ts = event.ts_event
        record.exit_bar_ts = self._bar_of(event.ts_event)
        record.exit_px = price
        record.exit_reason = reason
        record.exit_liquidity = liquidity
        record.exit_commission = commission
        record.exit_qty = quantity
        self.trades.append(record)
        self._open = None
        self._pending_exit = False
        self._stop_order_id = None
        if reason in ("next_open", "forced"):
            bar_ts = self._bar_of(event.ts_event)
            capacity = self.config.max_entries_per_day - self._entries_today
            if (
                bar_ts == self._bar_ts
                and self._levels
                and capacity > 0
                and self.config.entry_mode != "limit_after_trigger"
            ):
                levels = dict(self._levels)
                if capacity == 1 and len(levels) == 2:
                    nearer = min(levels, key=lambda side: abs(levels[side] - self._previous_close))
                    levels = {nearer: levels[nearer]}
                self._submit_entries(bar_ts, levels)

    def _finalise_entry(self, client_order_id: str) -> None:
        """Place the protective stop once the entry order has finished filling."""
        order = self.cache.order(ClientOrderId(client_order_id))
        if order is not None and not order.is_closed:
            return
        state = self._entry_fills.pop(client_order_id, None)
        self._entry_orders.pop(client_order_id, None)
        if state is None or self._open is None or not self.config.use_stop_loss:
            return
        quantity = self._open.entry_qty
        side = self._open.side
        stop_order = self.order_factory.stop_market(
            instrument_id=self.instrument_id,
            order_side=OrderSide.SELL if side == "long" else OrderSide.BUY,
            quantity=self._quantity(quantity),
            trigger_price=self._price(self._open.stop_level),
            time_in_force=TimeInForce.GTD,
            expire_time=self._expire(self._bar_of(self._open.entry_ts)),
            reduce_only=True,
        )
        stop_id = str(stop_order.client_order_id)
        self._fills.declare(stop_id, OrderRole.EXIT, self._open.stop_level, self._bar_of(self._open.entry_ts))
        self._exit_orders[stop_id] = "stop_loss"
        self._stop_order_id = stop_id
        self.submit_order(stop_order)

    def _release(self, event) -> None:
        if self.fill_model is not None:
            self.fill_model.release_order(str(event.client_order_id))

    def on_order_expired(self, event) -> None:
        self._release(event)

    def on_order_canceled(self, event) -> None:
        self._release(event)

    def on_order_rejected(self, event) -> None:
        self._release(event)

    def on_stop(self) -> None:
        if self._open is not None and not self._pending_exit:
            self._submit_exit("forced")
