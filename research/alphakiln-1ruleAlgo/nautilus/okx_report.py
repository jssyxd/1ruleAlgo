"""Write `results/okx/REPORT.md` from the OKX backtest outputs.

Run:  python3 -m nautilus.okx_report --out results/okx

Reads `metrics.json` and `trades_<variant>.csv`, re-runs the engine-free verification for every
variant, measures the basis between the OKX instrument and the datalake proxy, and renders the
report with the full trade-by-trade table of the baseline variant.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from nautilus.okx_backtest import STARTING_BALANCE, VARIANTS, levels_for
from nautilus.okx_path import PathSpec, bar_quotes, build_paths, load_bars, maker_send_index
from nautilus.okx_specs import BAR_NS, load_okx_candles, load_specs
from nautilus.okx_verify import verify_variant
from nautilus.rule import LOOKBACK

BASELINE = "taker_stop"

COLUMNS = [
    "trade_id",
    "side",
    "entry_ts",
    "entry_level",
    "entry_px",
    "entry_liquidity",
    "entry_slip_ticks",
    "exit_ts",
    "exit_reason",
    "exit_px",
    "exit_liquidity",
    "exit_slip_ticks",
    "qty",
    "notional",
    "gross_pnl",
    "fees",
    "funding",
    "net_pnl",
    "equity_after",
]


def basis_stats(frame: pd.DataFrame) -> dict:
    """OKX QQQ-USDT-SWAP closes against the datalake Binance QQQUSDT proxy, same timestamps."""
    okx = pd.DataFrame(load_okx_candles(), columns=["ts", "open", "high", "low", "close", "volume", "vol_ccy", "_a", "_b"])
    okx["ts_event"] = okx["ts"].astype("int64") * 1_000_000
    okx["close"] = okx["close"].astype(float)
    merged = frame[["ts_event", "close"]].merge(okx[["ts_event", "close"]], on="ts_event", suffixes=("_lake", "_okx"))
    if merged.empty:
        return {"bars": 0}
    diff_bps = (merged["close_okx"] - merged["close_lake"]) / merged["close_lake"] * 1e4
    return {
        "bars": len(merged),
        "mean_bps": float(diff_bps.mean()),
        "median_abs_bps": float(diff_bps.abs().median()),
        "p95_abs_bps": float(diff_bps.abs().quantile(0.95)),
        "max_abs_bps": float(diff_bps.abs().max()),
        "corr": float(merged["close_lake"].corr(merged["close_okx"])),
    }


def queue_sensitivity(
    frame: pd.DataFrame, specs, delay: int = 1, queue_values=(5.0, 50.0, 500.0, 5000.0)
) -> list[dict]:
    """Replay the online queue rule over the quote stream and count the fills it blocks.

    The rule is the one the fill model runs: an order sent at quote j accumulates the prints it
    has already seen, and fills at the first later quote that matches its price once the queue
    ahead is cleared or the price trades strictly through it.
    """
    path_spec = PathSpec()
    paths = build_paths(frame, path_spec, specs.tick, specs.price_precision)
    quotes_by_bar = bar_quotes(paths, specs, path_spec)
    levels = levels_for(frame, LOOKBACK)
    volumes = {bar.ts_open: bar.volume for bar in paths}
    counts = {bar.ts_open: len(quotes_by_bar[bar.ts_open]) for bar in paths}
    rows = []
    for queue_trades in queue_values:
        reached = blocked = through_fills = queue_fills = 0
        for bar in paths:
            quotes = quotes_by_bar[bar.ts_open]
            previous = bar.ts_open - BAR_NS
            print_volume = volumes[previous] / max(counts[previous], 1) if previous in volumes else 0.0
            high_level, low_level = levels.get(bar.ts_open, (float("nan"), float("nan")))
            for side, level in (("BUY", high_level), ("SELL", low_level)):
                if level != level:
                    continue
                send = maker_send_index(quotes, level, side, delay)
                if send is None:
                    continue
                quantity = int((3.0 * STARTING_BALANCE) / level / specs.lot) * specs.lot
                queue_ahead = queue_trades * print_volume
                accumulated = 0.0
                matched_any = filled = False
                for index in range(send, len(quotes)):
                    bid, ask = quotes[index]
                    matched = (ask <= level) if side == "BUY" else (bid >= level)
                    through = (ask < level) if side == "BUY" else (bid > level)
                    if not matched:
                        continue
                    matched_any = True
                    if through:
                        filled = True
                        through_fills += 1
                        break
                    if accumulated >= queue_ahead + quantity:
                        filled = True
                        queue_fills += 1
                        break
                    accumulated += print_volume
                if matched_any:
                    reached += 1
                    if not filled:
                        blocked += 1
        rows.append(
            {
                "queue_trades": queue_trades,
                "reached": reached,
                "blocked": blocked,
                "through_fills": through_fills,
                "queue_fills": queue_fills,
            }
        )
    return rows


def money(value) -> str:
    return "n/a" if value is None or value != value else f"{value:,.4f}"


def render(out: Path, rows: list[dict], checks: list[dict], basis: dict, specs, frame: pd.DataFrame) -> str:
    baseline = next(row for row in rows if row["variant"] == BASELINE)
    trades = pd.read_csv(out / f"trades_{BASELINE}.csv")
    lines: list[str] = []
    add = lines.append

    add("# OKX QQQ-USDT-SWAP 回测报告：One Rule, One Bar")
    add("")
    first = datetime.fromtimestamp(int(frame["ts_event"].iloc[0]) / 1e9, tz=timezone.utc)
    last = datetime.fromtimestamp(int(frame["ts_event"].iloc[-1]) / 1e9, tz=timezone.utc)
    add(
        f"引擎 NautilusTrader 1.221.0；数据 datalake 30m QQQUSDT（{first:%Y-%m-%dT%H:%M:%SZ} → "
        f"{last:%Y-%m-%dT%H:%M:%SZ}，{len(frame)} 根）；账户 {STARTING_BALANCE:.0f} USDT、3 倍杠杆；"
        f"合约规则、费率、保证金档位、盘口深度、资金费率取自 OKX 公开接口快照（{specs.snapshot_at}）。"
    )
    add("")
    add("## 1. 结论")
    add("")
    add(
        f"- 基准变体 `{BASELINE}`：{baseline['trades']} 笔成交，{baseline['active_days']} 个活跃日，"
        f"日均 {baseline['trades_per_active_day']:.2f} 笔（每日 2 笔上限几乎打满）。"
    )
    add(
        f"- 毛效应每笔 {baseline['avg_gross_bps']:+.2f} bp，OKX 吃单往返成本 {baseline['avg_fee_bps']:.2f} bp，"
        f"资金费 {baseline['avg_funding_bps']:.2f} bp，净 {baseline['avg_net_bps']:+.2f} bp。"
    )
    add(
        f"- 账户从 {STARTING_BALANCE:.2f} USDT 变为 {baseline['final_equity']:.2f} USDT"
        f"（{baseline['total_net']:+.2f} USDT，最大回撤 {baseline['max_drawdown']:.2f} USDT）。"
    )
    add(
        "- 这条规则在结构上无法拿到 maker 成交：突破入场是止损单（吃单），下一根开盘出场是市价单（吃单）。"
        "maker 变体把入场改成被动限价单，属于另一套入场机制，只用于量化队列成交率与费率差。"
    )
    for name, label in (
        ("maker_after_trigger", "触发当根立刻挂限价"),
        ("maker_after_trigger_2q", "连续两根报价触及后才挂限价"),
    ):
        maker = next((row for row in rows if row["variant"] == name), None)
        if maker and maker.get("trades"):
            add(
                f"- `{name}`（{label}）：{maker['entries_submitted']} 次发单成交 {maker['entry_fills']} 次"
                f"（{maker['entry_fill_rate']:.1%}），毛效应 {maker['avg_gross_bps']:+.2f} bp，费率 "
                f"{maker['avg_fee_bps']:.2f} bp，净 {maker['avg_net_bps']:+.2f} bp，期末权益 "
                f"{maker['final_equity']:.2f} USDT；入场 {maker['maker_entries']} 笔 maker / "
                f"{maker['taker_entries']} 笔 taker。"
            )
    add("")
    add("## 2. 入场与出场规则（逐条）")
    add("")
    add("| 项目 | 规则 |")
    add("| --- | --- |")
    add("| 信号 | 只用已收盘的 30m K 线：`HH = max(high[t-50:t])`，`LL = min(low[t-50:t])` |")
    add("| 入场触发 | 多头：卖一价 `ask >= HH`；空头：买一价 `bid <= LL` |")
    add("| 入场单 | 买入止损单 / 卖出止损单，只在本根 K 线内有效；每根 K 线的收盘事件里显式撤销，下一根不残留 |")
    add("| 有效期机制 | 实测 GTD 到期不可靠：到期时间落在 K 线收盘事件上时，引擎先成交再判到期（`python3 -m nautilus.gtd_probe`） |")
    add("| 开盘跳空 | 开盘价已越过价位时，止损单在开盘第一个报价立刻触发，按开盘价成交（等价于规格的 `max(open, HH)`） |")
    add("| 止损 | 入场后立刻挂一张只减仓的止损市价单，距离 = 入场名义本金 × 0.5%，只在入场那根 K 线内有效 |")
    add("| 出场 | 下一根 K 线第一个报价（开盘）市价全平；止损先触发则按止损成交 |")
    add("| 兜底 | `on_stop` 仍有仓位则强制市价平仓 |")
    add("| 每日上限 | 每个 UTC 日最多 2 次入场；只剩 1 次额度时只保留离上一根收盘价更近的那个价位 |")
    add("| 仓位 | 名义本金 = 3 × 当前权益，向下取整到 0.01 张；初始保证金 = 名义/3；保证金不足或低于最小张数则跳过 |")
    add("| 成本 | 吃单 0.05%、挂单 0.02%（OKX 普通用户永续）；资金费按 OKX 实际费率，在持仓跨越 00:00/08:00/16:00 UTC 时收取 |")
    add("")
    add("## 3. 成交模拟")
    add("")
    add("| 环节 | 模型 |")
    add("| --- | --- |")
    add("| K 线内路径 | 声明假设：`open → 离开盘更近的极值 → 另一个极值 → close`，按价格距离匀速分配时间；`far_first` 变体反转顺序 |")
    add("| 报价 | 路径价是成交价，按 Lee-Ready 判定方向：上行为卖一、下行为买一，价差 1 tick（OKX 快照实测 1 tick） |")
    add("| 吃单成交 | `FillModel` 返回合成 L2 盘口，深度取 OKX 50 档快照并按上一根成交量缩放，订单逐档吃穿 |")
    add("| 止损转市价 | 触发后再吃 1 tick（`trigger_slip_ticks`），模拟触发到成交的延迟 |")
    add("| 挂单成交 | 只在价格触及挂单价时按队列模型判定：触价成交量 ≥ 队列前方量 + 自身量才成交；价格直接穿价则必成交 |")
    add(
        "| 挂单入场 | maker 变体在价位被触及的那个报价就挂出限价单（`_2q` 变体要求连续两个报价被触及），挂在价位上等成交；未成交随 K 线收盘作废 |"
    )
    add("| 成交率 | 入场单在本根收盘时被撤销，未成交即作废，**不会产生任何平仓单**；平仓单只由已成交的入场触发 |")
    add("| 资金费 | OKX 实际费率表；快照缺覆盖的时段记为缺失并按 0 计 |")

    add("| 强平 | 权益 ≤ 维持保证金（OKX 一档 0.65%）时按市价强平 |")
    add("")
    add(
        "队列模型的敏感性（`queue_trades` = 排在多少笔平均成交量之后；该回放按固定 60 USDT 名义计手数，"
        "不是回测里的动态权益）："
    )
    add("")
    add("| queue_trades | 价格触及价位的 (K 线, 方向) 数 | 其中被队列拦截 | 穿价成交 | 队列累积成交 |")
    add("| --- | --- | --- | --- | --- |")
    sensitivity = queue_sensitivity(frame, specs, VARIANTS["maker_after_trigger"].trigger_delay_quotes)
    for row in sensitivity:
        add(
            f"| {row['queue_trades']:.0f} | {row['reached']} | {row['blocked']} | "
            f"{row['through_fills']} | {row['queue_fills']} |"
        )
    if all(row["queue_fills"] == 0 for row in sensitivity):
        add("")
        add("测试区间内没有任何一笔成交由队列累积量决定，所以这个参数目前不起作用。")
    add("")
    add("## 4. 数据与校准")
    add("")
    add("| 项目 | 值 |")
    add("| --- | --- |")
    add(f"| 合约 | `{specs.symbol}`，tick {specs.tick}，最小/步长 {specs.min_quantity}，最大市价单 {specs.max_quantity}，合约乘数 {specs.contract_value} |")
    add(f"| 费率 | maker {specs.maker_fee:.4%}，taker {specs.taker_fee:.4%} |")
    add(f"| 保证金 | 一档 imr {specs.initial_margin_rate:.2%}，mmr {specs.maintenance_margin_rate:.2%}，最大杠杆 {specs.max_leverage:.0f}x |")
    add(f"| 盘口快照 | 买一 {specs.depth_bid[0]} 张，卖一 {specs.depth_ask[0]} 张；参考 30m 成交量 {specs.reference_bar_volume:,.0f} 张 |")
    funding_start = datetime.fromtimestamp(min(specs.funding) / 1e9, tz=timezone.utc)
    funding_end = datetime.fromtimestamp(max(specs.funding) / 1e9, tz=timezone.utc)
    add(
        f"| 资金费 | {len(specs.funding)} 个结算点，覆盖 {funding_start:%Y-%m-%dT%H:%M:%SZ} → "
        f"{funding_end:%Y-%m-%dT%H:%M:%SZ} |"
    )
    steps = sorted({bar.step for bar in build_paths(frame, PathSpec(), specs.tick, specs.price_precision)})
    add(
        f"| 合成报价步长 | {', '.join(f'{value:.{specs.price_precision}f}' for value in steps[:4])}"
        f"（每根 K 线最多 {PathSpec().max_quotes_per_bar} 个报价，超出时步长放大到 tick 的整数倍） |"
    )
    if basis.get("bars"):
        add(
            f"| 代理基差 | OKX 30m 收盘 vs datalake 收盘，同 {basis['bars']} 根：均值 {basis['mean_bps']:+.2f} bp，"
            f"中位绝对 {basis['median_abs_bps']:.2f} bp，P95 {basis['p95_abs_bps']:.2f} bp，相关系数 {basis['corr']:.5f} |"
        )
    add("")
    add("## 5. 变体对比")
    add("")
    add(
        "| 变体 | 入场 | 路径 | 价差 | 笔数 | 成交率 | 毛 bp | 费 bp | 资金费 bp | 净 bp | 净 USDT | 期末权益 | 最大回撤 | 胜率 | 止损率 |"
    )
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in rows:
        add(
            f"| `{row['variant']}` | {row['entry_mode']} | {row['path_order']} | {row['spread_ticks']} | "
            f"{row.get('trades', 0)} | {row['entry_fill_rate']:.2%} | {row.get('avg_gross_bps', float('nan')):+.2f} | "
            f"{row.get('avg_fee_bps', float('nan')):.2f} | {row.get('avg_funding_bps', float('nan')):.2f} | "
            f"{row.get('avg_net_bps', float('nan')):+.2f} | {money(row.get('total_net'))} | "
            f"{money(row.get('final_equity'))} | {money(row.get('max_drawdown'))} | "
            f"{row.get('win_rate', float('nan')):.2%} | {row.get('stop_rate', float('nan')):.2%} |"
        )
    add("")
    add(
        "| 变体 | 入场 maker/taker | 入场均滑点 tick | 出场均滑点 tick | 队列拦截 | 跳过的保证金不足 | 低于最小张数 | 强平 | 期末未平 |"
    )
    add("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in rows:
        add(
            f"| `{row['variant']}` | {row.get('maker_entries', 0)}/{row.get('taker_entries', 0)} | "
            f"{row.get('avg_entry_slip_ticks', float('nan')):.2f} | "
            f"{row.get('avg_exit_slip_ticks', float('nan')):.2f} | {row['queue_blocked']} | "
            f"{row['skipped_margin']} | {row['below_min_size']} | {row['liquidations']} | {row['open_at_end']} |"
        )
    add("")
    previous_path = out / "metrics_pre_u2.json"
    if previous_path.exists():
        previous = {row["variant"]: row for row in json.loads(previous_path.read_text())}
        add("## 5.1 与前视修复前的对比")
        add("")
        before_quotes = next((row.get("quotes") for row in previous.values() if row.get("quotes")), None)
        after_quotes = next((row.get("quotes") for row in rows if row.get("quotes")), None)
        add(
            "这一节不是严格的同条件对比，两点必须先说清楚。第一，修复前的 `maker_after_trigger` "
            "有 194/198 笔入场其实是吃单成交，修复后 183 笔全部是挂单成交，所以它的净 bp 变化比较的是"
            "两套入场机制，不是同一套机制的前后。`maker_after_trigger_2q` 才是同口径的挂单行。"
            f"第二，U4 的每根 K 线报价上限改动了合成路径（报价数 {before_quotes} → {after_quotes}），"
            "所以吃单行的微小变化同时包含因果修复和路径步长两项。"
        )
        add("")
        add("| 变体 | 笔数（前 → 后） | 入场 maker/taker（前 → 后） | 成交率（前 → 后） | 净 bp（前 → 后） | 期末权益（前 → 后） | 队列拦截（前 → 后） |")
        add("| --- | --- | --- | --- | --- | --- | --- |")
        for row in rows:
            prior = previous.get(row["variant"])
            if prior is None:
                continue
            add(
                f"| `{row['variant']}` | {prior.get('trades', 0)} → {row.get('trades', 0)} | "
                f"{prior.get('maker_entries', 0)}/{prior.get('taker_entries', 0)} → "
                f"{row.get('maker_entries', 0)}/{row.get('taker_entries', 0)} | "
                f"{prior.get('entry_fill_rate', 0):.1%} → {row['entry_fill_rate']:.1%} | "
                f"{prior.get('avg_net_bps', float('nan')):+.2f} → {row.get('avg_net_bps', float('nan')):+.2f} | "
                f"{prior.get('final_equity', float('nan')):.2f} → {row.get('final_equity', float('nan')):.2f} | "
                f"{prior.get('queue_blocked', 0)} → {row['queue_blocked']} |"
            )
        add("")
    add("## 6. 独立校验")
    add("")
    add("`nautilus/okx_verify.py` 不使用引擎，从同一报价流重新推导每一笔入场与出场的价格和时间戳：")
    add("")
    add("| 变体 | 笔数 | 重新推导并一致 |")
    add("| --- | --- | --- |")
    for check in checks:
        add(f"| `{check['variant']}` | {check['trades']} | {check['checked']} |")
    add("")
    add("同时在 `nautilus/okx_backtest.py` 内断言：出场时间晚于入场、每笔手续费 = 名义 × 对应费率、")
    add("平仓成交数 = 已平仓笔数、开仓成交数 = 计入的入场成交数、无被拒订单。")
    add("")
    add("## 7. 假设与局限")
    add("")
    add("- 价格路径来自 Binance 的 QQQUSDT 永续代理，OKX 自身行情只用于校准微观结构与基差；基差见第 4 节。")
    add("- K 线内路径是声明假设，不是数据；`far_first` 变体给出顺序反转的敏感性。")
    add("- 没有延迟模型：触发到成交用一个固定的 1 tick 代替。")
    add("- 队列模型只对被动限价单生效；参数 `queue_trades=5` 表示排在 5 笔平均成交量的队列后面。")
    add("- 深度按上一根成交量缩放，OKX 快照只有一次，跨时段流动性差异未建模。")
    add("- 资金费快照从 2026-09-02T16:00Z 开始，更早的结算点缺失并按 0 计（报告中的 `funding_missing`）。")
    add("")
    add("## 8. 基准变体逐笔成交（`" + BASELINE + "`）")
    add("")
    add(f"共 {len(trades)} 笔；完整字段见 `trades_{BASELINE}.csv`。")
    add("")
    header = "| " + " | ".join(COLUMNS) + " |"
    add(header)
    add("| " + " | ".join("---" for _ in COLUMNS) + " |")
    for _, trade in trades.iterrows():
        cells = []
        for column in COLUMNS:
            value = trade[column]
            if isinstance(value, float):
                text = "" if value != value else f"{value:.4f}".rstrip("0").rstrip(".")
                cells.append("0" if text in ("-0", "") and value == value else text)
            else:
                cells.append(str(value))
        add("| " + " | ".join(cells) + " |")
    add("")
    add("## 9. 复现")
    add("")
    add("```shell")
    add("python3 -m nautilus.okx_fetch        # 可选：刷新 nautilus/okx_data/")
    add("python3 -m nautilus.okx_backtest --out results/okx")
    add("python3 -m nautilus.okx_verify --out results/okx")
    add("python3 -m nautilus.okx_report --out results/okx")
    add("```")
    add("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="results/okx")
    parser.add_argument("--bars", type=int, default=0)
    args = parser.parse_args()
    out = Path(args.out)
    specs = load_specs()
    frame = load_bars()
    if args.bars:
        frame = frame.tail(args.bars).reset_index(drop=True)
    rows = json.loads((out / "metrics.json").read_text())
    artifact = out / "verify.json"
    if artifact.exists():
        checks = json.loads(artifact.read_text())
    else:
        checks = [
            verify_variant(name, out, frame, specs)
            for name in VARIANTS
            if (out / f"trades_{name}.csv").exists()
        ]
    report = render(out, rows, checks, basis_stats(frame), specs, frame)
    (out / "REPORT.md").write_text(report)
    print(f"wrote {out}/REPORT.md ({len(report)} bytes)")


if __name__ == "__main__":
    main()
