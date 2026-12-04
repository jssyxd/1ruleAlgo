"""Arithmetic checks on the numbers BTA and @onlybreakouts published, plus the reply from Adam Grimes.

Run:  /tmp/ak-smoke/bin/python audit/published_numbers.py
"""

from __future__ import annotations

import pandas as pd

AVG_TRADE_LONG_RUN = 41.0
AVG_TRADE_RECENT = 100.0
TRADES_PER_YEAR = 400.0
PROFIT_2024 = 2500.0
STOP_DOLLARS = 1000.0
NQ_MULTIPLIER = 20.0
POST_DATE = pd.Timestamp("2024-04-24")
GRIMES_2026_LOSS = -15000.0
GRIMES_2026_DD = -40000.0
COMMENT_TRADES = 3194
COMMENT_PROFIT = 55205.0
COMMENT_MAX_DD = -7082.0
COMMENT_PF = 1.21
COMMENT_WIN_RATE = 0.48


def main() -> None:
    print("1. Annual gross at the long-run average:", AVG_TRADE_LONG_RUN * TRADES_PER_YEAR)
    print("2. Annual gross at the recent average:", AVG_TRADE_RECENT * TRADES_PER_YEAR)
    print("3. NQ stop in points:", STOP_DOLLARS / NQ_MULTIPLIER)
    print("4. Trades needed to reach 400/yr at a 2-per-day cap, over 252 sessions:")
    print("   min days at the cap:", TRADES_PER_YEAR - 252, "share:", (TRADES_PER_YEAR - 252) / 252)

    print("5. 2024 profit implies which average trade, at 1.6 trades per session?")
    for label, end in [
        ("post date 2024-04-24", POST_DATE),
        ("2024-03-31", pd.Timestamp("2024-03-31")),
        ("2024-02-29", pd.Timestamp("2024-02-29")),
        ("2024-01-31", pd.Timestamp("2024-01-31")),
    ]:
        sessions = len(pd.bdate_range("2024-01-01", end))
        trades = sessions * TRADES_PER_YEAR / 252
        print(f"   {label}: sessions={sessions} trades={trades:.0f} implied avg trade=${PROFIT_2024 / trades:.2f}")

    print("6. Grimes 2026 reply against the published claims:")
    print("   2026 loss / long-run annual gross:", GRIMES_2026_LOSS / (AVG_TRADE_LONG_RUN * TRADES_PER_YEAR))
    print("   2026 drawdown / long-run annual gross:", GRIMES_2026_DD / (AVG_TRADE_LONG_RUN * TRADES_PER_YEAR))
    print("   2026 drawdown / 2024 profit:", GRIMES_2026_DD / PROFIT_2024)
    print("   trades at the long-run average to recover the 2026 drawdown:", abs(GRIMES_2026_DD) / AVG_TRADE_LONG_RUN)

    print("7. The 3194-trade comment against the published average:")
    avg = COMMENT_PROFIT / COMMENT_TRADES
    print("   average trade:", avg)
    print("   ratio to the published $41:", avg / AVG_TRADE_LONG_RUN)
    print("   implied avg win / avg loss at PF 1.21 and 48% wins:",
          COMMENT_PF * (1 - COMMENT_WIN_RATE) / COMMENT_WIN_RATE)
    print("   max drawdown / total profit:", COMMENT_MAX_DD / COMMENT_PROFIT)
    print("   Grimes drawdown / comment drawdown:", GRIMES_2026_DD / COMMENT_MAX_DD)


if __name__ == "__main__":
    main()
