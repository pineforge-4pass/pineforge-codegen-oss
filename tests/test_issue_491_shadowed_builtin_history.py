"""A script variable named like a bar builtin has one history slot per bar (#491).

``hour = bar_index`` declares a script variable. From that line on ``hour`` is
the variable, so ``hour[1]`` is the value the variable held on the previous
bar and is missing on the first bar. The clock's hour is hidden by the
declaration and is not part of the variable's history.

Every row runs the emitted translation unit in the engine over a five-bar feed
and reads the generated members after each prefix of the feed. The expected
columns are derived here, from bar positions and the feed's timestamps, never
from the engine's output.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import NamedTuple

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu, skip_if_no_engine_lib


BARS = 5


class Feed(NamedTuple):
    """Consecutive chart bars: the first bar's open (Unix ms), the length of a
    bar and the chart timeframe that spells that length."""

    start_ms: int
    step_ms: int
    timeframe: str

    def timestamps(self) -> list[int]:
        return [self.start_ms + bar * self.step_ms for bar in range(BARS)]

    def clock(self, field: str) -> list[int]:
        """The exchange clock's ``field`` on each bar. The engine's default
        exchange timezone is UTC."""
        return [
            getattr(datetime.fromtimestamp(ms / 1000, tz=timezone.utc), field)
            for ms in self.timestamps()
        ]


# 2025-04-01 13:00 UTC, hourly bars: the clock's hour is 13, 14, 15, 16, 17.
AFTERNOON = Feed(1743512400000, 3_600_000, "60")
# 2025-04-01 22:00 UTC, hourly bars: the clock's hour is 22, 23, 0, 1, 2.
OVERNIGHT = Feed(1743544800000, 3_600_000, "60")
# 2025-04-01 13:57 UTC, one-minute bars: minutes 57, 58, 59, 0, 1 of the hours
# 13, 13, 13, 14, 14.
ACROSS_THE_HOUR = Feed(1743515820000, 60_000, "1")

# ``bar_index`` and ``bar_index * 3 + 40`` on each bar of any feed.
INDEX = list(range(BARS))
SCALED = [3 * bar + 40 for bar in INDEX]


def _back(values: list, bars: int) -> list:
    """What ``series[bars]`` reads on each bar: the value ``bars`` bars
    earlier, missing (None) until the feed is that old."""
    return [None] * bars + values[:len(values) - bars]


def _reads(receiver: str, values: list) -> dict[str, list]:
    """The previous, the older and the current read of one series, and what
    each sees on every bar when the series holds ``values``."""
    return {
        f"{receiver}[1]": _back(values, 1),
        f"{receiver}[2]": _back(values, 2),
        receiver: list(values),
    }


def _driver(feed: Feed, members: list[str]) -> str:
    """Run every prefix of the feed in a fresh strategy and print the members
    as they stand after the prefix's last bar, one line per prefix."""
    bars = "\n".join(
        f"        {{{100.0 + bar}, {103.0 + bar}, {97.0 + bar}, {101.0 + bar}, 1.0, {ms}LL}},"
        for bar, ms in enumerate(feed.timestamps())
    )
    reads = "\n".join(f"        print(strategy.{member});" for member in members)
    return (
        "#include <iostream>\n"
        "\n"
        "int main() {\n"
        "    const Bar bars[] = {\n"
        + bars + "\n"
        "    };\n"
        "    auto print = [](auto value) {\n"
        '        if (is_na(value)) std::cout << " na";\n'
        "        else std::cout << ' ' << value;\n"
        "    };\n"
        f"    for (int count = 1; count <= {BARS}; ++count) {{\n"
        "        GeneratedStrategy strategy;\n"
        f'        strategy.run(bars, count, "{feed.timeframe}", "{feed.timeframe}");\n'
        "        if (!strategy.last_error().empty()) {\n"
        "            std::cerr << strategy.last_error() << '\\n';\n"
        "            return 1;\n"
        "        }\n"
        + reads + "\n"
        "        std::cout << '\\n';\n"
        "    }\n"
        "}\n"
    )


ROWS = [
    # The variable holds the bar's position, 0..4. On no bar of either feed
    # does the clock's hour equal that position or the previous one, and the
    # second feed moves the clock without moving any expected value.
    pytest.param(
        "hour = bar_index", AFTERNOON, _reads("hour", INDEX), "hour",
        id="hour-afternoon",
    ),
    pytest.param(
        "hour = bar_index", OVERNIGHT, _reads("hour", INDEX), "hour",
        id="hour-overnight",
    ),
    # Another builtin name holding another value (40, 43, 46, 49, 52), with
    # the clock's own history read beside it: the hour one bar back is
    # missing, 13, 13, 13, 14.
    pytest.param(
        "minute = bar_index * 3 + 40", ACROSS_THE_HOUR,
        {**_reads("minute", SCALED),
         "hour[1]": _back(ACROSS_THE_HOUR.clock("hour"), 1)},
        "minute",
        id="minute-beside-builtin-hour",
    ),
    # No declaration: ``hour`` is the builtin, and its history is the clock's
    # (13..17, then 22, 23, 0, 1, 2), one slot per bar.
    pytest.param(
        "", AFTERNOON, _reads("hour", AFTERNOON.clock("hour")), None,
        id="builtin-hour-afternoon",
    ),
    pytest.param(
        "", OVERNIGHT, _reads("hour", OVERNIGHT.clock("hour")), None,
        id="builtin-hour-overnight",
    ),
    # The same value under a name no builtin has.
    pytest.param(
        "mine = bar_index", AFTERNOON, _reads("mine", INDEX), None,
        id="other-name-afternoon",
    ),
    # A trace of the variable's history leaves the body's values as they are
    # without it.
    pytest.param(
        "hour = bar_index\n// @pf-trace traced=hour[1]", AFTERNOON,
        _reads("hour", INDEX), "hour",
        id="traced-hour-afternoon",
    ),
]


@pytest.mark.parametrize("declaration, feed, columns, hidden", ROWS)
def test_history_of_a_name_reads_what_its_binding_held(declaration, feed, columns, hidden):
    if hidden is not None:
        # The feed tells the three candidate readings apart on every bar: the
        # hidden clock value, the variable's value and its previous value.
        clock = feed.clock(hidden)
        for bar in range(BARS):
            candidates = {clock[bar], columns[hidden][bar], columns[f"{hidden}[1]"][bar]}
            assert len(candidates) == 3, (bar, candidates)
    skip_if_no_engine_lib()
    pine = ['//@version=6', 'strategy("history of a name")']
    if declaration:
        pine.append(declaration)
    members = []
    for position, expression in enumerate(columns):
        # Native plots are omitted; read the generated member instead.
        member = f"observed{position}"
        pine.extend([f"{member} = {expression}", f"plot({member})"])
        members.append(member)
    output = run_emitted_tu(
        transpile("\n".join(pine) + "\n"), _driver(feed, members),
        opt="-O0", label="issue-491",
    )
    expected = [
        tuple("na" if value is None else str(value) for value in row)
        for row in zip(*columns.values(), strict=True)
    ]
    assert [tuple(line.split()) for line in output.splitlines()] == expected
