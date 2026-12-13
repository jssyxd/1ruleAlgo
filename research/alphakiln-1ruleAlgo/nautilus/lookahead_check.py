"""Lookahead harness for the execution stack.

Run:  python3 -m nautilus.lookahead_check --variants maker_after_trigger --bars 800

Two probes, both falsifiable.

* `prefix` truncates the bar series at a bar boundary and requires every decision taken before
  that boundary to be identical to the full run. It catches reads of future bars.
* `volume` perturbs one bar's volume and trade count and requires every decision taken before
  that bar's close to be identical. Volume is not part of the synthetic market path, so a
  decision that changes must have read an aggregate the market could not have known yet. It
  catches intra-bar lookahead, which bar truncation cannot see.

The decision log holds fills plus the per-bar execution parameters the stack chose: depth
scale, quote sizes and the maker queue gate. A difference in any of them before the probe time
is a violation.
"""

from __future__ import annotations

import argparse
import json
import logging
from dataclasses import dataclass
from decimal import Decimal

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import MakerTakerFeeModel, StandardMarginModel
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType, BookType, OmsType
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.objects import Currency, Money

from nautilus.okx_backtest import (
    STARTING_BALANCE,
    VARIANTS,
    Variant,
    levels_for,
    make_instrument,
)
from nautilus.okx_breakout import OkxBreakout, OkxBreakoutConfig
from nautilus.okx_fill import OkxDepthFillModel
from nautilus.okx_path import PathSpec, bar_quotes, build_bars, build_paths, build_quotes
from nautilus.okx_specs import BAR_NS, VENUE_NAME, load_specs
from nautilus.rule import LOOKBACK, MAX_ENTRIES_PER_DAY

logging.getLogger("nautilus_trader").setLevel(logging.WARNING)
logging.getLogger().setLevel(logging.WARNING)


class RecordingFillModel(OkxDepthFillModel):
    """Records the depth scale and the queue size the stack picked for each bar."""

    def __init__(self, specs, trigger_slip_ticks: int, queue_trades: float) -> None:
        super().__init__(specs, trigger_slip_ticks=trigger_slip_ticks, queue_trades=queue_trades)
        self.scales: dict[int, float] = {}
        self.registrations: list[tuple[int, str, float]] = []

    def set_bar(self, bar_ts: int, previous_volume: float) -> None:
        super().set_bar(bar_ts, previous_volume)
        self.scales[bar_ts] = self.volume_scale

    def register_order(self, client_order_id, side, limit, quantity, queue_ahead) -> None:
        super().register_order(client_order_id, side, limit, quantity, queue_ahead)
        self.registrations.append((self.bar_ts, client_order_id, queue_ahead))


@dataclass(frozen=True)
class Probe:
    kind: str  # prefix | volume
    bar_ts: int
    verdict: str  # VERIFIED | NOT VERIFIED
    detail: str


def run_log(frame, specs, variant: Variant) -> dict:
    """Build the whole execution stack from `frame`, run it, and return the decision log."""
    venue = Venue(VENUE_NAME)
    instrument_id = InstrumentId(Symbol(specs.symbol), venue)
    path_spec = PathSpec(path_order=variant.path_order, spread_ticks=variant.spread_ticks)
    paths = build_paths(frame, path_spec, specs.tick, specs.price_precision)
    quotes_by_bar = bar_quotes(paths, specs, path_spec)
    quotes = build_quotes(paths, instrument_id, specs, path_spec)
    bar_type = BarType.from_str(f"{instrument_id}-30-MINUTE-LAST-EXTERNAL")
    levels = levels_for(frame, LOOKBACK)

    fill_model = RecordingFillModel(specs, variant.trigger_slip_ticks, variant.queue_trades)

    engine = BacktestEngine()
    engine.add_venue(
        venue=venue,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(STARTING_BALANCE, USDT)],
        base_currency=USDT,
        default_leverage=Decimal(3),
        margin_model=StandardMarginModel(),
        fill_model=fill_model,
        fee_model=MakerTakerFeeModel(),
        book_type=BookType.L1_MBP,
        reject_stop_orders=False,
        support_gtd_orders=True,
        use_message_queue=True,
        bar_execution=False,
    )
    engine.add_instrument(make_instrument(specs, instrument_id, Currency.from_str("USDT")))
    engine.add_data(quotes + build_bars(frame, bar_type, specs))

    strategy = OkxBreakout(
        OkxBreakoutConfig(
            instrument_id=str(instrument_id),
            bar_type=str(bar_type),
            lookback=LOOKBACK,
            max_entries_per_day=MAX_ENTRIES_PER_DAY,
            leverage=3.0,
            sizing=variant.sizing,
            fixed_notional=60.0,
            stop_pct=variant.stop_pct,
            entry_mode=variant.entry_mode,
            trigger_delay_quotes=variant.trigger_delay_quotes,
            stop_limit_ticks=variant.stop_limit_ticks,
            limit_offset_ticks=variant.limit_offset_ticks,
            use_stop_loss=variant.use_stop_loss,
            bar_ns=BAR_NS,
            price_precision=specs.price_precision,
            size_precision=specs.size_precision,
            tick=specs.tick,
            lot=specs.lot,
            min_quantity=specs.min_quantity,
            maintenance_margin_rate=specs.maintenance_margin_rate,
        )
    )
    strategy.attach(fill_model)
    engine.add_strategy(strategy)
    import os
    from contextlib import contextmanager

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

    with silenced():
        engine.run()
    engine.dispose()

    fills = []
    for record in strategy.trades:
        fills.append((record.entry_ts, "entry", record.side, record.entry_px, record.entry_qty))
        fills.append((record.exit_ts, "exit", record.side, record.exit_px, record.exit_qty))
    if strategy._open is not None:  # an entry that never got its exit still counts as a decision
        record = strategy._open
        fills.append((record.entry_ts, "entry", record.side, record.entry_px, record.entry_qty))
    fills.sort()

    sizes_by_ts = {q.ts_event: (float(q.bid_size), float(q.ask_size)) for q in quotes}
    bars = {}
    for bar in paths:
        first = quotes_by_bar[bar.ts_open][0]
        sizes = sizes_by_ts[bar.ts[0]]
        bars[bar.ts_open] = {
            "depth_scale": fill_model.scales.get(bar.ts_open, float("nan")),
            "bid_size": sizes[0],
            "ask_size": sizes[1],
            "first_quote": first,
        }
    return {
        "fills": fills,
        "bars": bars,
        "registrations": sorted(fill_model.registrations),
        "submissions": list(strategy.submissions),
        "entries_submitted": strategy.diagnostics["entries_submitted"],
    }


def _same(left, right) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        if left != left and right != right:
            return True
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[key], right[key]) for key in left)
    return left == right


def compare(base: dict, other: dict, limit_ts: int, limit_bar_ts: int) -> str | None:
    """Every difference before the probe time, or None when the runs agree."""
    differences: list[str] = []
    early_base = [fill for fill in base["fills"] if fill[0] < limit_ts]
    early_other = [fill for fill in other["fills"] if fill[0] < limit_ts]
    if early_base != early_other:
        for left, right in zip(early_base, early_other):
            if left != right:
                differences.append(f"fill {left} vs {right}")
        if len(early_base) != len(early_other):
            differences.append(f"fill count {len(early_base)} vs {len(early_other)}")
    for bar_ts, left in base["bars"].items():
        if bar_ts > limit_bar_ts:
            continue
        right = other["bars"].get(bar_ts)
        if right is None:
            differences.append(f"bar {bar_ts} missing in the probe run")
            continue
        for key in ("depth_scale", "bid_size", "ask_size"):
            if not _same(left[key], right[key]):
                differences.append(f"bar {bar_ts} {key} {left[key]} vs {right[key]}")
    early_reg_base = [row for row in base["registrations"] if row[0] <= limit_bar_ts]
    early_reg_other = [row for row in other["registrations"] if row[0] <= limit_bar_ts]
    if early_reg_base != early_reg_other:
        differences.append(f"queue registration differs: {early_reg_base[:2]} vs {early_reg_other[:2]}")
    if not differences:
        return None
    return "; ".join(differences[:4]) + (f" (+{len(differences) - 4} more)" if len(differences) > 4 else "")


def probe_inputs(frame, specs, variant: Variant, stride: int = 25) -> Probe:
    """Derived market inputs for bar b may only depend on bars before b.

    One bar at a time is perturbed, so a change in that bar's own quote sizes proves it read
    its own aggregate. Bars after it may legitimately change, and the control count shows the
    probe is sensitive enough to see that. Sampling every `stride`-th bar keeps the run short.
    """
    path_spec = PathSpec(path_order=variant.path_order, spread_ticks=variant.spread_ticks)

    def sizes_for(source):
        paths = build_paths(source, path_spec, specs.tick, specs.price_precision)
        quotes = build_quotes(paths, _instrument_id(specs), specs, path_spec)
        sizes: dict[int, tuple[float, float]] = {}
        for quote in quotes:
            bar_ts = quote.ts_event - quote.ts_event % BAR_NS
            sizes.setdefault(bar_ts, (float(quote.bid_size), float(quote.ask_size)))
        return sizes

    base = sizes_for(frame)
    stamps = list(base)
    sampled = stamps[::stride]
    violations: list[int] = []
    control = 0
    for bar_ts in sampled:
        perturbed = frame.copy()
        mask = perturbed["ts_event"] == bar_ts
        perturbed.loc[mask, "volume"] = perturbed.loc[mask, "volume"] * 3.0 + 1.0
        perturbed.loc[mask, "trades"] = perturbed.loc[mask, "trades"] * 3 + 1
        other = sizes_for(perturbed)
        if other[bar_ts] != base[bar_ts]:
            violations.append(bar_ts)
        control += sum(1 for ts, value in other.items() if value != base[ts])
    if not violations:
        return Probe(
            "inputs",
            0,
            "VERIFIED",
            f"0/{len(sampled)} sampled bars read their own volume; {control} later bars moved as expected",
        )
    return Probe(
        "inputs",
        0,
        "NOT VERIFIED",
        f"{len(violations)}/{len(sampled)} sampled bars size their quotes from their own volume",
    )


def _instrument_id(specs):
    return InstrumentId(Symbol(specs.symbol), Venue(VENUE_NAME))


def probe_levels(frame, specs, base: dict) -> Probe:
    """Every submitted level must equal the window of completed bars, never the traded bar.

    This is the signal-side causality check the perturbation probes cannot see: they perturb
    volume, and a level built from the traded bar's own high or low would pass all of them.
    """
    levels = levels_for(frame, LOOKBACK)
    stamps = set(int(ts) for ts in frame["ts_event"])
    bad: list[str] = []
    checked = 0
    for bar_ts, side, level in base["submissions"]:
        if bar_ts not in levels:
            bad.append(f"bar {bar_ts} submitted {side} {level} before the window was ready")
            continue
        high, low = levels[bar_ts]
        expected = high if side == "BUY" else low
        checked += 1
        if abs(level - expected) > 1e-9:
            bad.append(f"bar {bar_ts} {side} level {level} != completed-bar window {expected}")
    if not bad:
        return Probe("levels", 0, "VERIFIED", f"{checked} submissions match the completed-bar window")
    return Probe("levels", 0, "NOT VERIFIED", "; ".join(bad[:3]))


def probe_prefix(frame, specs, variant: Variant, base: dict, cutoff_bar: int) -> Probe:
    truncated = frame[frame["ts_event"] < cutoff_bar].reset_index(drop=True)
    other = run_log(truncated, specs, variant)
    detail = compare(base, other, cutoff_bar, cutoff_bar - 1)
    return Probe("prefix", cutoff_bar, "VERIFIED" if detail is None else "NOT VERIFIED", detail or "identical")


def probe_volume(frame, specs, variant: Variant, base: dict, bar_ts: int) -> Probe:
    perturbed = frame.copy()
    mask = perturbed["ts_event"] == bar_ts
    perturbed.loc[mask, "volume"] = perturbed.loc[mask, "volume"] * 3.0 + 1.0
    perturbed.loc[mask, "trades"] = perturbed.loc[mask, "trades"] * 3 + 1
    other = run_log(perturbed, specs, variant)
    detail = compare(base, other, bar_ts + BAR_NS, bar_ts)
    return Probe("volume", bar_ts, "VERIFIED" if detail is None else "NOT VERIFIED", detail or "identical")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variants", nargs="+", default=["maker_after_trigger"])
    parser.add_argument("--bars", type=int, default=800)
    parser.add_argument("--probes", type=int, default=3)
    parser.add_argument("--out", default="", help="write the probe verdicts as JSON")
    args = parser.parse_args()

    specs = load_specs()
    rows: list[dict] = []
    from nautilus.okx_path import load_bars

    frame = load_bars().tail(args.bars).reset_index(drop=True)
    for name in args.variants:
        variant = VARIANTS[name]
        base = run_log(frame, specs, variant)
        traded = sorted({ts - ts % BAR_NS for ts, *_ in base["fills"]})
        probe_bars = traded[-args.probes :] if traded else list(base["bars"])[-args.probes :]
        print(f"\n{name}: {len(base['fills'])} fills, {base['entries_submitted']} entries submitted")
        inputs = probe_inputs(frame, specs, variant)
        probes = [inputs, probe_levels(frame, specs, base)]
        for bar_ts in probe_bars:
            probes.append(probe_prefix(frame, specs, variant, base, bar_ts))
            probes.append(probe_volume(frame, specs, variant, base, bar_ts))
        for probe in probes:
            print(f"  {probe.kind:7s} bar={probe.bar_ts} {probe.verdict:13s} {probe.detail}")
        rows.extend(
            {
                "variant": name,
                "kind": probe.kind,
                "bar_ts": probe.bar_ts,
                "verdict": probe.verdict,
                "detail": probe.detail,
            }
            for probe in probes
        )
    if args.out:
        from pathlib import Path

        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, indent=2))
        print(f"\nwrote {path}")


if __name__ == "__main__":
    main()
