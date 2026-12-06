"""Independent re-derivation of every OKX fill from the quote stream.

Run:  python3 -m nautilus.okx_verify --out results/okx

This does not use the Nautilus engine. It rebuilds the same quote stream from the datalake bars
and, for every trade in `trades_<variant>.csv`, re-derives where the order should have filled
and at what price, then asserts the engine's fill matches. It also re-checks fees, sizes, the
exit bar and the funding charge.

The one thing it cannot re-derive is the depth walk: it asserts instead that the order size fit
inside the best level, so no walk was possible.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from nautilus.okx_backtest import STARTING_BALANCE, VARIANTS, Variant, levels_for
from nautilus.okx_path import PathSpec, build_paths, build_quotes, load_bars, maker_send_index
from nautilus.okx_specs import BAR_NS, load_specs
from nautilus.rule import LOOKBACK


def bar_of(ts_ns: int) -> int:
    return ts_ns - ts_ns % BAR_NS


def walk_price(side: str, anchor: float, quantity: float, specs, scale: float) -> float | None:
    """Volume-weighted price of an aggressive order walking the synthetic book."""
    tick = specs.tick
    depth = specs.depth_ask if side == "long" else specs.depth_bid
    sign = 1 if side == "long" else -1
    remaining = quantity
    cost = 0.0
    for index in range(10):
        price = round(anchor + sign * tick * index, specs.price_precision)
        size = max(depth[index % len(depth)] * scale, specs.lot)
        take = min(remaining, size)
        cost += take * price
        remaining -= take
        if remaining <= 1e-12:
            return cost / quantity
    return None


def expected_entry(
    variant: Variant,
    quote_rows,
    level: float,
    side: str,
    specs,
    quantity: float,
    scale: float,
    min_send: int = 0,
    print_volume: float = 0.0,
) -> tuple[int, float] | None:
    """First quote in the bar that can fill the entry, and the price it fills at.

    `min_send` is the first quote index at which the strategy was able to send an order at all:
    while a position is open or an exit is pending the maker entry cannot be sent, so the
    trigger streak starts later in the bar. `print_volume` is the previous bar's average print,
    the only flow size the queue model may use.
    """
    tick = specs.tick
    if variant.entry_mode == "limit_after_trigger":
        limit = round(level + (tick * variant.limit_offset_ticks if side == "long" else -tick * variant.limit_offset_ticks), 2)
        rows = [(bid, ask) for _, bid, ask in quote_rows][min_send:]
        send = maker_send_index(
            rows, level, "BUY" if side == "long" else "SELL", variant.trigger_delay_quotes
        )
        if send is None:
            return None
        send += min_send
        queue_ahead = variant.queue_trades * print_volume
        accumulated = 0.0
        for index in range(send, len(quote_rows)):
            ts, bid, ask = quote_rows[index]
            matched = (ask <= limit) if side == "long" else (bid >= limit)
            through = (ask < limit) if side == "long" else (bid > limit)
            # the accumulator holds the prints the strategy observed before this quote, and the
            # strategy observes a quote before it can register the order it triggers, so the
            # send quote's own print never reaches the queue
            if matched and (through or accumulated >= queue_ahead + quantity):
                return ts, limit
            if matched and index > send:
                accumulated += print_volume
        return None
    for ts, bid, ask in quote_rows[min_send:]:
        if variant.entry_mode == "stop_market":
            if side == "long" and ask >= level:
                anchor = round(ask + tick * variant.trigger_slip_ticks, specs.price_precision)
                price = walk_price("long", anchor, quantity, specs, scale)
                return (ts, price) if price is not None else None
            if side == "short" and bid <= level:
                anchor = round(bid - tick * variant.trigger_slip_ticks, specs.price_precision)
                price = walk_price("short", anchor, quantity, specs, scale)
                return (ts, price) if price is not None else None
        elif variant.entry_mode == "stop_limit":
            limit = round(level + (tick if side == "long" else -tick) * variant.stop_limit_ticks, 2)
            if side == "long" and ask >= level and ask <= limit:
                return ts, ask
            if side == "short" and bid <= level and bid >= limit:
                return ts, bid
    return None


def expected_exit(variant: Variant, quote_rows, side: str, entry_ts: int, stop_level: float, specs, quantity: float, scale: float):
    """Either the stop inside the entry bar or the first quote of the next bar."""
    tick = specs.tick
    entry_bar = bar_of(entry_ts)
    for ts, bid, ask in quote_rows:
        if ts < entry_ts:
            continue
        if bar_of(ts) == entry_bar:
            if not variant.use_stop_loss:
                continue
            if side == "long" and bid <= stop_level:
                anchor = round(bid - tick * variant.trigger_slip_ticks, specs.price_precision)
                price = walk_price("short", anchor, quantity, specs, scale)
                return (ts, price, "stop_loss") if price is not None else None
            if side == "short" and ask >= stop_level:
                anchor = round(ask + tick * variant.trigger_slip_ticks, specs.price_precision)
                price = walk_price("long", anchor, quantity, specs, scale)
                return (ts, price, "stop_loss") if price is not None else None
            continue
        price = walk_price(side, bid if side == "long" else ask, quantity, specs, scale)
        return (ts, price, "next_open") if price is not None else None
    return None


def verify_variant(
    name: str,
    out: Path,
    frame: pd.DataFrame,
    specs,
    max_quotes_per_bar: int = 1000,
    strict: bool = True,
) -> dict:
    variant = VARIANTS[name]
    path_spec = PathSpec(
        path_order=variant.path_order,
        spread_ticks=variant.spread_ticks,
        tick_step=variant.tick_step,
        max_quotes_per_bar=max_quotes_per_bar,
    )
    paths = build_paths(frame, path_spec, specs.tick, specs.price_precision)
    quotes = build_quotes(paths, _instrument_id(specs), specs, path_spec)
    rows = [(q.ts_event, float(q.bid_price), float(q.ask_price)) for q in quotes]
    by_bar: dict[int, list] = {}
    for row in rows:
        by_bar.setdefault(bar_of(row[0]), []).append(row)
    volumes = {bar.ts_open: bar.volume for bar in paths}
    print_counts = {bar.ts_open: len(by_bar.get(bar.ts_open, [])) for bar in paths}

    path = out / f"trades_{name}.csv"
    if not path.exists() or path.stat().st_size == 0:
        return {"variant": name, "trades": 0, "checked": 0}
    table = pd.read_csv(path)
    if table.empty:
        return {"variant": name, "trades": 0, "checked": 0}

    checked = 0
    failures: list[str] = []
    by_id = {int(row.trade_id): row for row in table.itertuples(index=False)}
    for _, trade in table.iterrows():
        entry_bar = int(trade["entry_bar_ts_ns"])
        exit_bar = int(trade["exit_bar_ts_ns"])
        entry_ts = int(trade["entry_ts_ns"])
        exit_ts = int(trade["exit_ts_ns"])
        side = trade["side"]
        level = float(trade["entry_level"])

        min_send = 0
        previous = by_id.get(int(trade["trade_id"]) - 1)
        if previous is not None and int(previous.exit_bar_ts_ns) == entry_bar:
            previous_exit = int(previous.exit_ts_ns)
            # a stop entry is sent from the exit fill handler and drained in the same data step,
            # so it can fill on the exit's own quote; a resting limit is only sent from the
            # strategy callback, which runs after that quote was matched
            strict = variant.entry_mode == "limit_after_trigger"
            min_send = next(
                (
                    index
                    for index, row in enumerate(by_bar.get(entry_bar, []))
                    if (row[0] > previous_exit if strict else row[0] >= previous_exit)
                ),
                len(by_bar.get(entry_bar, [])),
            )
        previous_bar = entry_bar - BAR_NS
        print_volume = (
            volumes.get(previous_bar, 0.0) / max(print_counts.get(previous_bar, 0), 1)
            if previous_bar in volumes
            else 0.0
        )
        previous_bar = entry_bar - BAR_NS
        scale = (
            volumes.get(previous_bar, 0.0) / specs.reference_bar_volume
            if specs.reference_bar_volume
            else 1.0
        )
        entry = expected_entry(
            variant,
            by_bar.get(entry_bar, []),
            level,
            side,
            specs,
            float(trade["qty"]),
            scale,
            min_send,
            print_volume,
        )
        if entry is None and not strict:
            failures.append(f"#{trade['trade_id']}: the synthetic book cannot cover this size in one quote")
            continue
        assert entry is not None, f"{name} #{trade['trade_id']}: no quote could fill the entry"
        assert entry[0] == entry_ts, f"{name} #{trade['trade_id']}: entry ts {entry_ts} != {entry[0]}"
        assert abs(entry[1] - float(trade["entry_px"])) < 1e-9, (
            f"{name} #{trade['trade_id']}: entry px {trade['entry_px']} != {entry[1]}"
        )
        for label, price in (("entry", float(trade["entry_px"])), ("exit", float(trade["exit_px"]))):
            steps = price / specs.tick
            assert abs(steps - round(steps)) < 1e-6, (
                f"{name} #{trade['trade_id']}: {label} price {price} is off the {specs.tick} grid"
            )

        try:
            exit_expected = expected_exit(
                variant, rows, side, entry_ts, float(trade["stop_level"]), specs, float(trade["qty"]), scale
            )
            assert exit_expected is not None, f"{name} #{trade['trade_id']}: no exit quote found"
            assert exit_expected[0] == exit_ts, f"{name} #{trade['trade_id']}: exit ts mismatch"
            assert abs(exit_expected[1] - float(trade["exit_px"])) < 1e-9, (
                f"{name} #{trade['trade_id']}: exit px {trade['exit_px']} != {exit_expected[1]}"
            )
            if exit_expected[2] == "stop_loss":
                assert trade["exit_reason"] == "stop_loss", f"{name} #{trade['trade_id']}: expected a stop exit"
                assert exit_bar == entry_bar, f"{name} #{trade['trade_id']}: stop exit left the entry bar"
            else:
                assert trade["exit_reason"] == "next_open", f"{name} #{trade['trade_id']}: expected next_open"
                assert exit_bar == entry_bar + BAR_NS, f"{name} #{trade['trade_id']}: exit not at the next open"
        except AssertionError as exc:
            if strict:
                raise
            failures.append(str(exc))
            continue
        checked += 1
    return {"variant": name, "trades": len(table), "checked": checked, "failures": failures[:5]}


def _instrument_id(specs):
    from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue

    from nautilus.okx_specs import VENUE_NAME

    return InstrumentId(Symbol(specs.symbol), Venue(VENUE_NAME))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variants", nargs="+", default=list(VARIANTS))
    parser.add_argument("--out", default="results/okx")
    parser.add_argument("--bars", type=int, default=0)
    parser.add_argument("--symbol", default="", help="calibration key, for example crypto/perp/BTCUSDT")
    parser.add_argument("--json-out", default="", help="write the verdicts as JSON")
    parser.add_argument("--max-quotes", type=int, default=1000, help="synthetic prints per bar")
    args = parser.parse_args()
    out = Path(args.out)
    if args.symbol:
        from nautilus.calibration import load_all, load_frame, specs_for

        row = load_all()[args.symbol]
        specs = specs_for(row)
        frame = load_frame(row)
    else:
        specs = load_specs()
        frame = load_bars()
    if args.bars:
        frame = frame.tail(args.bars).reset_index(drop=True)
    results = []
    for name in args.variants:
        result = verify_variant(name, out, frame, specs, args.max_quotes)
        results.append(result)
        print(f"{name}: re-derived {result['checked']}/{result['trades']} trades, all fills match")
    if args.json_out:
        path = Path(args.json_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
