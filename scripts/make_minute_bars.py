"""Write one-minute bars that are nobody's market, in the form of the engine's corpus feed.

    python3 -I scripts/make_minute_bars.py <file>

The native check (.github/workflows/native-checks.yml) replays strategies on the corpus feed of
ETH-USDT. Its tests compare two runs or follow a missing number; none of them holds a price of that
market. So the check makes its bars up here: the feed's columns, its days from 2020-01-01 to
2026-05-04 and a bar for every minute, drawn from a fixed seed. All of it is counted in whole
numbers, so the file is the same to the byte on every machine. The workflow holds its SHA-256.

A test that holds trades to TradingView's needs the real feed beside its private recording. It
skips in the native check, as it did before.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path


HEADER = "timestamp,open,high,low,close,volume\n"
MINUTE_MS = 60_000
FIRST_MS = 1_577_836_800_000  # 2020-01-01 00:00 UTC
LAST_MS = 1_777_907_640_000  # 2026-05-04 15:14 UTC
SEED = 20_200_101
MIDDLE = 300_000  # the price walks around 3,000.00


def bars(last_ms: int = LAST_MS) -> Iterator[tuple[int, int, int, int, int, int]]:
    """Time, open, high, low and close in hundredths, volume in thousandths, minute by minute."""
    state, open_ = SEED, MIDDLE
    for time_ms in range(FIRST_MS, last_ms + 1, MINUTE_MS):
        state = (state * 6_364_136_223_846_793_005 + 1_442_695_040_888_963_407) % 2**64
        draw = state >> 16  # the lowest bits of such a sequence repeat early
        close = open_ + draw % 601 - 300 + (MIDDLE - open_) // 20_000
        high = max(open_, close) + (draw >> 12) % 120
        low = min(open_, close) - (draw >> 20) % 120
        yield time_ms, open_, high, low, close, 1 + (draw >> 28) % 900_000
        open_ = close


def write(path: Path, last_ms: int = LAST_MS) -> None:
    with path.open("w", encoding="ascii", newline="\n") as out:
        out.write(HEADER)
        out.writelines(
            f"{time_ms},{o // 100}.{o % 100:02d},{h // 100}.{h % 100:02d},"
            f"{low // 100}.{low % 100:02d},{c // 100}.{c % 100:02d},{v // 1000}.{v % 1000:03d}\n"
            for time_ms, o, h, low, c, v in bars(last_ms))


if __name__ == "__main__":
    write(Path(sys.argv[1]))
