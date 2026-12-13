"""Plot the execution matrix. Reads results/matrix.json, writes two PNGs."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

RESULTS = Path("results")


def main() -> None:
    payload = json.loads((RESULTS / "matrix.json").read_text())
    scenarios = payload["scenarios"]
    names = list(scenarios)
    net = [scenarios[name]["full"]["net_dollars"] for name in names]
    average = [scenarios[name]["full"]["avg_dollars"] for name in names]

    for values, title, xlabel, filename in (
        (net, "Net dollars by execution scenario, one contract", "net dollars", "matrix_net.png"),
        (average, "Average dollars per trade by execution scenario", "dollars per trade", "matrix_avg.png"),
    ):
        order = sorted(range(len(names)), key=lambda index: values[index])
        fig, ax = plt.subplots(figsize=(10, 8))
        ax.barh([names[index] for index in order], [values[index] for index in order])
        ax.axvline(0.0, color="grey", linewidth=0.8)
        ax.set_title(title)
        ax.set_xlabel(xlabel)
        ax.grid(alpha=0.3, axis="x")
        fig.tight_layout()
        fig.savefig(RESULTS / filename, dpi=140)
        plt.close(fig)

    venue_rows = payload.get("venue_rows")
    if not venue_rows:
        return
    venues = sorted(
        {name.removesuffix("_market").removesuffix("_all_limit") for name in venue_rows}
    )
    market = [venue_rows[f"{venue}_market"]["full"]["net_dollars"] for venue in venues]
    all_limit = [venue_rows[f"{venue}_all_limit"]["full"]["net_dollars"] for venue in venues]
    height = 0.4
    positions = range(len(venues))
    fig, ax = plt.subplots(figsize=(10, 10))
    ax.barh(
        [position + height / 2 for position in positions],
        market,
        height=height,
        label="stop entry, market exit",
    )
    ax.barh(
        [position - height / 2 for position in positions],
        all_limit,
        height=height,
        label="entry ladder, exit ladder",
    )
    ax.set_yticks(list(positions))
    ax.set_yticklabels([venue.removeprefix("venue_") for venue in venues])
    ax.axvline(0.0, color="grey", linewidth=0.8)
    ax.set_title("Net dollars by venue fee schedule and latency rule, one contract")
    ax.set_xlabel("net dollars")
    ax.legend()
    ax.grid(alpha=0.3, axis="x")
    fig.tight_layout()
    fig.savefig(RESULTS / "matrix_venue.png", dpi=140)
    plt.close(fig)


if __name__ == "__main__":
    main()
