"""Depth-aware fill model for the OKX simulation.

Nautilus fills a stop-market order at its trigger price and a market order at the current
quote. Neither is what OKX does: a triggered stop becomes a market order and walks the book.
This model returns a synthetic L2 book for every fill attempt, so:

* taker orders (market, stop-market, triggered stop-limit) walk a book anchored at the live
  quote, paying the spread and the depth of the levels they consume;
* passive limit orders fill only at their own price, and only when the queue ahead of them was
  cleared by flow the model actually observed.

Every input is causal. Depth is scaled by the previous closed bar's volume. The queue state is
accumulated online from the quotes the strategy has already seen, so nothing in this file reads
an aggregate from the bar being traded. The venue matches a quote before the strategy's
callback runs, so the accumulator is one print behind the book; that under-fills rather than
over-fills.
"""

from __future__ import annotations

from nautilus_trader.backtest.models import FillModel
from nautilus_trader.model import BookOrder
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.enums import BookType, OrderSide, OrderType
from nautilus_trader.model.objects import Price, Quantity

from nautilus.okx_specs import OkxSpecs


class OkxDepthFillModel(FillModel):
    def __init__(
        self,
        specs: OkxSpecs,
        levels: int = 10,
        trigger_slip_ticks: int = 1,
        queue_trades: float = 5.0,
    ) -> None:
        super().__init__(prob_fill_on_limit=1.0, prob_fill_on_stop=1.0, prob_slippage=0.0)
        self.specs = specs
        self.levels = levels
        self.trigger_slip_ticks = trigger_slip_ticks
        self.queue_trades = queue_trades
        self.volume_scale = 1.0
        self.bar_ts = 0
        self.queues: dict[str, dict] = {}
        self.blocked_by_queue = 0
        self.fill_attempts = 0

    # -- state pushed by the strategy -------------------------------------------------
    def set_bar(self, bar_ts: int, previous_volume: float) -> None:
        """Depth for `bar_ts` comes from the bar that just closed."""
        self.bar_ts = bar_ts
        reference = self.specs.reference_bar_volume
        self.volume_scale = previous_volume / reference if reference > 0 else 1.0

    def register_order(
        self,
        client_order_id: str,
        side: OrderSide,
        limit: float,
        quantity: float,
        queue_ahead: float,
    ) -> None:
        self.queues[client_order_id] = {
            "side": side,
            "limit": limit,
            "quantity": quantity,
            "queue_ahead": queue_ahead,
            "accumulated": 0.0,
        }

    def release_order(self, client_order_id: str) -> None:
        self.queues.pop(client_order_id, None)

    def observe_quote(self, ts: int, bid: float, ask: float, print_volume: float) -> None:
        """Add the flow this print would have sent against each resting order."""
        for state in self.queues.values():
            if state["side"] == OrderSide.BUY and ask <= state["limit"]:
                state["accumulated"] += print_volume
            elif state["side"] == OrderSide.SELL and bid >= state["limit"]:
                state["accumulated"] += print_volume

    # -- FillModel hooks --------------------------------------------------------------
    def is_slipped(self) -> bool:
        return False  # slippage is the book walk, not a one-tick coin flip

    def is_limit_filled(self) -> bool:
        return True  # the queue accumulator decides, see get_orderbook_for_fill_simulation

    def is_stop_filled(self) -> bool:
        return True

    def get_orderbook_for_fill_simulation(self, instrument, order, best_bid, best_ask):
        if best_bid is None or best_ask is None:
            return None
        self.fill_attempts += 1
        tick = self.specs.tick
        precision = self.specs.price_precision
        size_precision = self.specs.size_precision
        passive = order.order_type == OrderType.LIMIT
        if passive:
            limit = float(order.price)
            allowed = True
            state = self.queues.get(str(order.client_order_id))
            if state is not None:
                if order.side == OrderSide.BUY:
                    through = float(best_ask) < limit
                else:
                    through = float(best_bid) > limit
                allowed = through or state["accumulated"] >= state["queue_ahead"] + state["quantity"]
                if not allowed:
                    self.blocked_by_queue += 1
            if order.side == OrderSide.BUY:
                anchor_ask = round(limit if allowed else limit + tick, precision)
                anchor_bid = round(anchor_ask - tick, precision)
            else:
                anchor_bid = round(limit if allowed else limit - tick, precision)
                anchor_ask = round(anchor_bid + tick, precision)
        else:
            anchor_bid = float(best_bid)
            anchor_ask = float(best_ask)
            if order.order_type == OrderType.STOP_MARKET and self.trigger_slip_ticks:
                # a triggered stop becomes a market order; the conversion costs the book a tick
                shift = tick * self.trigger_slip_ticks
                if order.side == OrderSide.BUY:
                    anchor_ask = round(anchor_ask + shift, precision)
                else:
                    anchor_bid = round(anchor_bid - shift, precision)

        book = OrderBook(instrument_id=instrument.id, book_type=BookType.L2_MBP)
        order_id = 1
        for index in range(self.levels):
            bid_size = self.specs.depth_bid[index % len(self.specs.depth_bid)] * self.volume_scale
            ask_size = self.specs.depth_ask[index % len(self.specs.depth_ask)] * self.volume_scale
            bid_size = max(bid_size, self.specs.lot)
            ask_size = max(ask_size, self.specs.lot)
            book.add(
                BookOrder(
                    side=OrderSide.BUY,
                    price=Price.from_str(f"{round(anchor_bid - tick * index, precision):.{precision}f}"),
                    size=Quantity.from_str(f"{bid_size:.{size_precision}f}"),
                    order_id=order_id,
                ),
                0,
                0,
            )
            order_id += 1
            book.add(
                BookOrder(
                    side=OrderSide.SELL,
                    price=Price.from_str(f"{round(anchor_ask + tick * index, precision):.{precision}f}"),
                    size=Quantity.from_str(f"{ask_size:.{size_precision}f}"),
                    order_id=order_id,
                ),
                0,
                0,
            )
            order_id += 1
        return book
