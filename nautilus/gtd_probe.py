"""Measure whether a GTD order dies at a bar event.

Run:  python3 -m nautilus.gtd_probe

The engine fills a matching order before it applies an expiry that lands on the same timestamp,
and an expiry that falls strictly between two data timestamps does not fire at all. So a GTD
order cannot be trusted to keep an entry inside its bar; the strategy cancels at the bar event
instead. This module keeps the measurement in the repo so the claim is reproducible.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import MakerTakerFeeModel
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.enums import AccountType, BookType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Currency, Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

VENUE = Venue("OKX")
INSTRUMENT_ID = InstrumentId(Symbol("T.SIM"), VENUE)
BASE = 1_700_000_000_000_000_000
QUOTES = [("99.90", "99.91"), ("99.90", "99.91"), ("99.90", "99.91"), ("100.00", "100.01"), ("100.00", "100.01")]


@contextmanager
def silenced():
    devnull = os.open(os.devnull, os.O_WRONLY)
    saved = os.dup(1)
    os.dup2(devnull, 1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(devnull)


class Probe(Strategy):
    def __init__(self, config: StrategyConfig, expire_ns: int) -> None:
        super().__init__(config)
        self.expire_ns = expire_ns
        self.events: list[str] = []
        self.step = 0

    def on_start(self) -> None:
        self.subscribe_quote_ticks(INSTRUMENT_ID)

    def on_quote_tick(self, tick: QuoteTick) -> None:
        self.step += 1
        if self.step == 1:
            order = self.order_factory.limit(
                instrument_id=INSTRUMENT_ID,
                order_side=OrderSide.SELL,
                quantity=Quantity.from_str("1.00"),
                price=Price.from_str("100.00"),
                time_in_force=TimeInForce.GTD,
                expire_time=datetime.fromtimestamp(self.expire_ns / 1e9, tz=timezone.utc),
            )
            self.submit_order(order)

    def on_order_filled(self, event) -> None:
        self.events.append(f"FILL px={event.last_px} ts={event.ts_event}")

    def on_order_expired(self, event) -> None:
        self.events.append(f"EXPIRED ts={event.ts_event}")


def run(expire_ns: int) -> list[str]:
    engine = BacktestEngine()
    engine.add_venue(
        venue=VENUE,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(1000, USDT)],
        base_currency=USDT,
        fee_model=MakerTakerFeeModel(),
        book_type=BookType.L1_MBP,
        reject_stop_orders=False,
        support_gtd_orders=True,
        use_message_queue=True,
        bar_execution=False,
    )
    engine.add_instrument(
        CryptoPerpetual(
            instrument_id=INSTRUMENT_ID,
            raw_symbol=INSTRUMENT_ID.symbol,
            base_currency=Currency.from_str("QQQ"),
            quote_currency=USDT,
            settlement_currency=USDT,
            is_inverse=False,
            price_precision=2,
            size_precision=2,
            price_increment=Price.from_str("0.01"),
            size_increment=Quantity.from_str("0.01"),
            ts_event=0,
            ts_init=0,
            maker_fee=Decimal("0.0002"),
            taker_fee=Decimal("0.0005"),
        )
    )
    ticks = [
        QuoteTick(
            instrument_id=INSTRUMENT_ID,
            bid_price=Price.from_str(bid),
            ask_price=Price.from_str(ask),
            bid_size=Quantity.from_str("5.00"),
            ask_size=Quantity.from_str("5.00"),
            ts_event=BASE + index * 1_000_000_000,
            ts_init=BASE + index * 1_000_000_000,
        )
        for index, (bid, ask) in enumerate(QUOTES)
    ]
    bar = Bar(
        bar_type=BarType.from_str("T.SIM.OKX-30-MINUTE-LAST-EXTERNAL"),
        open=Price.from_str("99.90"),
        high=Price.from_str("99.91"),
        low=Price.from_str("99.90"),
        close=Price.from_str("99.91"),
        volume=Quantity.from_str("1.00"),
        ts_event=BASE + 2_999_999_999,
        ts_init=BASE + 2_999_999_999,
    )
    engine.add_data(ticks[:3] + [bar] + ticks[3:])
    strategy = Probe(StrategyConfig(strategy_id="gtd"), expire_ns)
    engine.add_strategy(strategy)
    with silenced():
        engine.run()
    engine.dispose()
    return strategy.events


def main() -> None:
    for label, expire_ns in (
        ("expiry at the bar event", BASE + 2_999_999_999),
        ("expiry one nanosecond before the bar event", BASE + 2_999_999_998),
        ("expiry at a quote timestamp", BASE + 2_000_000_000),
    ):
        print(f"{label}: {run(expire_ns) or ['no event']}")


if __name__ == "__main__":
    main()
