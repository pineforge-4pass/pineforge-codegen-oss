"""History under a bar builtin's name follows the binding of each read (#491).

A script may declare a variable named like a bar builtin. Every history read
of that name then belongs to one of two series, chosen by the binding of the
read and never by its spelling:

* a read the declaration binds reads the variable's own history, also when the
  declaration sits in a top-level block (an ``if`` body, plain or as a tuple
  element): ``hour[1]`` there is the value the block's variable held one bar
  back, and the clock's hour is no part of it;
* a read written before the declaration, or after the declaring block has
  ended, reads the builtin's history, also for ``dayofweek``, whose name is a
  namespace as well (``dayofweek.monday``).

Basis of the expected values. A variable's column is derived in this file from
bar positions and is asserted cell by cell.

A read written before a declaration of its name is a ``BuiltinRead`` column,
checked for what holds whatever the builtin's values are: it is missing
exactly while the feed is younger than its offset, and no cell of it is a
value the script assigns, which the row's feed keeps apart from the clock.

The clock's values are asserted where no declaration can bind the read: in the
rows named ``control``, which declare nothing under a builtin's name, and
where the name is read after the declaring block has ended (by the script body
and by a ``// @pf-trace`` expression, which is evaluated after the body). The
clock is derived from the feed's timestamps; the engine's default exchange
timezone is UTC.

The rows vary the feed, the offset of the read and the values the script
assigns, and each has its own id.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import NamedTuple

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu, skip_if_no_engine_lib
from tests._numeric_expected import integer_to_double
from tests.test_issue_491_shadowed_builtin_history import (
    ACROSS_THE_HOUR, AFTERNOON, BARS, OVERNIGHT, Feed, _back, _driver,
)


HEADER = '//@version=6\nstrategy("history follows the binding")\n'

# A tuple whose second element is half above its first.
PAIR = "pair(float value) => [value, value + 0.5]\n"

# The calendar builtins. Each lowers to the engine's ``pine_<name>`` of the
# bar's timestamp in the exchange timezone.
CALENDAR_NAMES = (
    "hour", "minute", "second", "dayofmonth", "dayofweek", "month", "year",
    "weekofyear",
)


class BuiltinRead(NamedTuple):
    """A column that reads the builtin's history ``bars`` bars back in a
    script that declares the builtin's name later."""

    bars: int


def _clock_cpp(name: str) -> str:
    """The C++ a calendar builtin's current value lowers to."""
    return f"pine_{name}(current_bar_.timestamp, syminfo_.timezone)"


def _scaled(step: int, base: int) -> list[int]:
    """``bar_index * step + base`` on each bar of any feed."""
    return [bar * step + base for bar in range(BARS)]


def _day_of_week(feed: Feed) -> list[int]:
    """The exchange clock's ``dayofweek`` on each bar: 1 is Sunday and 7 is
    Saturday. The engine's default exchange timezone is UTC."""
    return [
        datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoweekday() % 7 + 1
        for ms in feed.timestamps()
    ]


def _cell(value) -> str:
    """One member as the driver prints it: ``na`` when missing, else the
    number as a C++ stream writes it (the double 40.0 as ``40``)."""
    return "na" if value is None else format(value, "g")


def _check(body: str, feed: Feed, clock: list | None, values: list,
           columns: list, label: str) -> None:
    """Run ``body`` over every prefix of ``feed`` and compare the members
    ``observed0``, ``observed1``, ... after each prefix with ``columns``."""
    if clock is not None:
        # No value the script assigns is a value of the clock on this feed:
        # a column cannot come out right by reading the other series.
        assert set(clock).isdisjoint(values), (clock, values)
    skip_if_no_engine_lib()
    members = [f"observed{position}" for position in range(len(columns))]
    output = run_emitted_tu(
        transpile(HEADER + body), _driver(feed, members),
        opt="-O0", label=label,
    )
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == BARS and all(len(row) == len(columns) for row in rows), output
    assigned = {_cell(value) for value in values}
    for position, column in enumerate(columns):
        cells = [row[position] for row in rows]
        if isinstance(column, BuiltinRead):
            assert cells[:column.bars] == ["na"] * column.bars, (position, cells)
            assert "na" not in cells[column.bars:], (position, cells)
            assert assigned.isdisjoint(cells), (position, cells)
        else:
            assert cells == [_cell(value) for value in column], (position, cells)


# ---------------------------------------------------------------------------
# A read written before a later declaration of its name
# ---------------------------------------------------------------------------

# 2025-04-01 is a Tuesday: 3 on every afternoon bar; the overnight feed
# passes midnight between its second and third bars: 3, 3, 4, 4, 4.
#
# The later declaration stands in a block. Among the script's own lines
# TradingView refuses it below a read of the builtin
# (tests/test_builtin_name_shadow.py).
DAY_AFTERNOON = _day_of_week(AFTERNOON)
DAY_OVERNIGHT = _day_of_week(OVERNIGHT)
HOUR_AFTERNOON = AFTERNOON.clock("hour")
HOUR_OVERNIGHT = OVERNIGHT.clock("hour")

BEFORE_ROWS = [
    # ``dayofweek[0]`` before the declaration is the builtin's; after it,
    # ``dayofweek[1]`` is the variable's previous value: missing, 40, 43, 46,
    # 49.
    pytest.param(
        "observed0 = dayofweek[0]\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        "    dayofweek = bar_index * 3 + 40\n"
        "    observed1 := dayofweek[1]\n",
        AFTERNOON, DAY_AFTERNOON, _scaled(3, 40),
        [BuiltinRead(0), _back(_scaled(3, 40), 1)],
        id="dayofweek-afternoon",
    ),
    # The same script where the clock's day changes under it.
    pytest.param(
        "observed0 = dayofweek[0]\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        "    dayofweek = bar_index * 3 + 40\n"
        "    observed1 := dayofweek[1]\n",
        OVERNIGHT, DAY_OVERNIGHT, _scaled(3, 40),
        [BuiltinRead(0), _back(_scaled(3, 40), 1)],
        id="dayofweek-overnight",
    ),
    # The builtin one bar back beside other values (70, 75, 80, 85, 90),
    # which the variable's history reads one and two bars back.
    pytest.param(
        "observed0 = dayofweek[1]\n"
        "observed1 = 0\n"
        "observed2 = 0\n"
        "if bar_index >= 0\n"
        "    dayofweek = bar_index * 5 + 70\n"
        "    observed1 := dayofweek[1]\n"
        "    observed2 := dayofweek[2]\n",
        OVERNIGHT, DAY_OVERNIGHT, _scaled(5, 70),
        [BuiltinRead(1), _back(_scaled(5, 70), 1), _back(_scaled(5, 70), 2)],
        id="dayofweek-one-back-overnight",
    ),
    # Two reads before the declaration: the builtin two bars back and on this
    # bar.
    pytest.param(
        "observed0 = dayofweek[2]\n"
        "observed1 = dayofweek[0]\n"
        "observed2 = 0\n"
        "if bar_index >= 0\n"
        "    dayofweek = bar_index * 5 + 70\n"
        "    observed2 := dayofweek[1]\n",
        OVERNIGHT, DAY_OVERNIGHT, _scaled(5, 70),
        [BuiltinRead(2), BuiltinRead(0), _back(_scaled(5, 70), 1)],
        id="dayofweek-two-back-overnight",
    ),
    # Both one bar back: the read above the block is the builtin's, the read in
    # the block the variable's.
    pytest.param(
        "observed0 = dayofweek[1]\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        "    dayofweek = bar_index * 3 + 40\n"
        "    observed1 := dayofweek[1]\n",
        OVERNIGHT, DAY_OVERNIGHT, _scaled(3, 40),
        [BuiltinRead(1), _back(_scaled(3, 40), 1)],
        id="dayofweek-declared-in-a-block-overnight",
    ),
    # The same form under a name that is no namespace.
    pytest.param(
        "observed0 = hour[1]\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 5 + 70\n"
        "    observed1 := hour[1]\n",
        OVERNIGHT, HOUR_OVERNIGHT, _scaled(5, 70),
        [BuiltinRead(1), _back(_scaled(5, 70), 1)],
        id="hour-one-back-overnight",
    ),
    # An explicit zero offset before the declaration, then the variable (40,
    # 43, 46, 49, 52) and its previous value.
    pytest.param(
        "observed0 = hour[0]\n"
        "observed1 = 0\n"
        "observed2 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 3 + 40\n"
        "    observed1 := hour\n"
        "    observed2 := hour[1]\n",
        AFTERNOON, HOUR_AFTERNOON, _scaled(3, 40),
        [BuiltinRead(0), _scaled(3, 40), _back(_scaled(3, 40), 1)],
        id="hour-zero-offset-afternoon",
    ),
    pytest.param(
        "observed0 = hour[0]\n"
        "observed1 = 0\n"
        "observed2 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 3 + 40\n"
        "    observed1 := hour\n"
        "    observed2 := hour[1]\n",
        OVERNIGHT, HOUR_OVERNIGHT, _scaled(3, 40),
        [BuiltinRead(0), _scaled(3, 40), _back(_scaled(3, 40), 1)],
        id="hour-zero-offset-overnight",
    ),
    # No declaration: the builtin's history is the clock's (missing, 3, 3, 4,
    # 4 one bar back).
    pytest.param(
        "observed0 = dayofweek[1]\n"
        "observed1 = dayofweek[0]\n",
        OVERNIGHT, None, [],
        [_back(DAY_OVERNIGHT, 1), DAY_OVERNIGHT],
        id="control-builtin-dayofweek-overnight",
    ),
]


@pytest.mark.parametrize("body, feed, clock, values, columns", BEFORE_ROWS)
def test_history_before_a_later_declaration_is_not_the_variables(
        body, feed, clock, values, columns):
    _check(body, feed, clock, values, columns, "issue-491-before-declaration")


@pytest.mark.parametrize("name", CALENDAR_NAMES)
def test_calendar_read_before_a_later_declaration_indexes_the_clocks_series(name):
    """The emitted ownership, for every calendar builtin: one Series takes
    the clock and nothing else, and only the read written before the
    declaration indexes it."""
    cpp = transpile(
        HEADER
        + f"observed0 = {name}[0]\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        f"    {name} = bar_index * 3 + 40\n"
        f"    observed1 := {name}[1]\n"
    )
    pushed = re.findall(
        r"(\w+)\.push\(" + re.escape(_clock_cpp(name)) + r"\);", cpp)
    assert len(pushed) == 1, pushed
    member = pushed[0]
    # The declaration's value opens no slot in the clock's Series.
    assert len(re.findall(
        r"(?<!\w)" + re.escape(member) + r"\.push\(", cpp)) == 1
    assert f"{member}[0]" in cpp
    # The read after the declaration is the variable's.
    assert f"{member}[1]" not in cpp


# ---------------------------------------------------------------------------
# A declaration in a top-level block
# ---------------------------------------------------------------------------

BLOCK_ROWS = [
    # The block's variable holds 40, 43, 46, 49, 52; one bar back it is
    # missing, 40, 43, 46, 49. The clock's hour is 13..17.
    pytest.param(
        "observed0 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 3 + 40\n"
        "    observed0 := hour[1]\n",
        AFTERNOON, HOUR_AFTERNOON, _scaled(3, 40),
        [_back(_scaled(3, 40), 1)],
        id="if-plain-afternoon",
    ),
    # Other values (70, 75, 80, 85, 90) two bars back and on this bar, on a
    # feed whose clock runs 22, 23, 0, 1, 2.
    pytest.param(
        "observed0 = 0\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 5 + 70\n"
        "    observed0 := hour[2]\n"
        "    observed1 := hour\n",
        OVERNIGHT, HOUR_OVERNIGHT, _scaled(5, 70),
        [_back(_scaled(5, 70), 2), _scaled(5, 70)],
        id="if-plain-two-back-overnight",
    ),
    # Another builtin's name on one-minute bars: minutes 57, 58, 59, 0, 1.
    pytest.param(
        "observed0 = 0\n"
        "if bar_index >= 0\n"
        "    minute = bar_index * 3 + 40\n"
        "    observed0 := minute[1]\n",
        ACROSS_THE_HOUR, ACROSS_THE_HOUR.clock("minute"), _scaled(3, 40),
        [_back(_scaled(3, 40), 1)],
        id="if-plain-minute-across-the-hour",
    ),
    # The name as an element of a tuple the block declares: 39.5 + 0.5 = 40,
    # then 43, 46, 49, 52.
    pytest.param(
        PAIR
        + "observed0 = 0.0\n"
        "if bar_index >= 0\n"
        "    [lower, hour] = pair(bar_index * 3.0 + 39.5)\n"
        "    observed0 := hour[1]\n",
        AFTERNOON, HOUR_AFTERNOON, _scaled(3, 40),
        [_back(_scaled(3, 40), 1)],
        id="if-tuple-afternoon",
    ),
    pytest.param(
        PAIR
        + "observed0 = 0.0\n"
        "if bar_index >= 0\n"
        "    [lower, hour] = pair(bar_index * 5.0 + 69.5)\n"
        "    observed0 := hour[2]\n",
        OVERNIGHT, HOUR_OVERNIGHT, _scaled(5, 70),
        [_back(_scaled(5, 70), 2)],
        id="if-tuple-two-back-overnight",
    ),
    # The builtin's history read above the block, before the declaration,
    # beside the variable's history read in the block.
    pytest.param(
        "observed0 = hour[1]\n"
        "observed1 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 3 + 40\n"
        "    observed1 := hour[1]\n",
        AFTERNOON, HOUR_AFTERNOON, _scaled(3, 40),
        [BuiltinRead(1), _back(_scaled(3, 40), 1)],
        id="if-plain-below-the-clock-afternoon",
    ),
    # After the block has ended its declaration cannot be read, so the name
    # is the builtin again: the hour one bar back is missing, 22, 23, 0, 1.
    pytest.param(
        "observed0 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 5 + 70\n"
        "    observed0 := hour[1]\n"
        "observed1 = hour[1]\n",
        OVERNIGHT, HOUR_OVERNIGHT, _scaled(5, 70),
        [_back(_scaled(5, 70), 1), _back(HOUR_OVERNIGHT, 1)],
        id="if-plain-above-the-clock-overnight",
    ),
    # The same block forms under a name no builtin has.
    pytest.param(
        "observed0 = 0\n"
        "if bar_index >= 0\n"
        "    mine = bar_index * 3 + 40\n"
        "    observed0 := mine[1]\n",
        AFTERNOON, None, [],
        [_back(_scaled(3, 40), 1)],
        id="control-if-plain-other-name",
    ),
    pytest.param(
        PAIR
        + "observed0 = 0.0\n"
        "if bar_index >= 0\n"
        "    [lower, mine] = pair(bar_index * 3.0 + 39.5)\n"
        "    observed0 := mine[1]\n",
        AFTERNOON, None, [],
        [_back(_scaled(3, 40), 1)],
        id="control-if-tuple-other-name",
    ),
]


@pytest.mark.parametrize("body, feed, clock, values, columns", BLOCK_ROWS)
def test_block_declaration_keeps_its_own_history(
        body, feed, clock, values, columns):
    _check(body, feed, clock, values, columns, "issue-491-block-declaration")


BLOCK_BODIES = [
    pytest.param(
        "observed0 = 0\n"
        "if bar_index >= 0\n"
        "    hour = bar_index * 3 + 40\n"
        "    observed0 := hour[1]\n",
        id="if-plain",
    ),
    pytest.param(
        PAIR
        + "observed0 = 0.0\n"
        "if bar_index >= 0\n"
        "    [lower, hour] = pair(bar_index * 3.0 + 39.5)\n"
        "    observed0 := hour[1]\n",
        id="if-tuple",
    ),
]


@pytest.mark.parametrize("body", BLOCK_BODIES)
def test_block_declaration_takes_no_clock_push(body):
    """The emitted ownership: a Series is written by a push and read one bar
    back, the block's, and nothing computes the clock, which the script never
    reads."""
    cpp = transpile(HEADER + body)
    written = set(re.findall(r"(\w+)\.push\(", cpp))
    read_one_back = set(re.findall(r"(\w+)\[1\]", cpp))
    assert written & read_one_back, (written, read_one_back)
    assert _clock_cpp("hour") not in cpp


# ---------------------------------------------------------------------------
# A history only a trace reads, below a block that declares the name
# ---------------------------------------------------------------------------

# A ``// @pf-trace`` expression is evaluated at the top level, after the
# script body. A block's declaration cannot be read there, so ``hour[1]`` in
# a trace is the builtin's history, as ``observed1 = hour[1]`` after the block
# is in the row ``if-plain-above-the-clock-overnight``. Here the script body
# reads no history of the name at all: the trace is its only reader. The
# block's variable, 70, 75, 80, 85, 90, is then no part of the series the
# trace indexes.
TRACED_BELOW_A_BLOCK = (
    "observed0 = 0\n"
    "if bar_index >= 0\n"
    "    {name} = bar_index * 5 + 70\n"
    "    observed0 := {name}\n"
    "// @pf-trace traced=hour[1]\n"
)
# What the trace is emitted as: it indexes the member named ``hour``. One bar
# back of the first bar that hour is missing, and it is traced as a missing
# number (``uctor_float`` in fixtures/array_history_tv/README.md: a whole number
# that is na stays na where a decimal stands).
# expectation corrected: one pair of parentheses more, because every read of an earlier
# value makes the double now, not the trace (docs/reference/known-codegen-quirks.md, 9).
TRACE_OF_THE_HOUR = (
    f'trace(std::string("traced"), (double)(({integer_to_double("hour[1]")})));'
)
TRACE_NAMES = [
    pytest.param("hour", id="block-declares-hour"),
    # The same script with the block's variable under a name no builtin has.
    pytest.param("mine", id="control-block-declares-another-name"),
]


@pytest.mark.parametrize("name", TRACE_NAMES)
def test_trace_below_a_block_declaration_reads_the_clock(name):
    """The member the trace indexes holds the clock's hour, one slot per bar:
    one bar back it is missing, 22, 23, 0, 1. The driver reads that member as
    the trace does, after each prefix's last bar."""
    assert set(HOUR_OVERNIGHT).isdisjoint(_scaled(5, 70))
    skip_if_no_engine_lib()
    cpp = transpile(HEADER + TRACED_BELOW_A_BLOCK.format(name=name))
    assert TRACE_OF_THE_HOUR in cpp
    output = run_emitted_tu(
        cpp, _driver(OVERNIGHT, ["hour[1]", "observed0"]),
        opt="-O0", label="issue-491-trace-below-a-block",
    )
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == BARS and all(len(row) == 2 for row in rows), output
    assert [row[0] for row in rows] == [
        _cell(value) for value in _back(HOUR_OVERNIGHT, 1)], output
    assert [row[1] for row in rows] == [
        _cell(value) for value in _scaled(5, 70)], output


@pytest.mark.parametrize("name", TRACE_NAMES)
def test_trace_below_a_block_declaration_takes_only_the_clock_push(name):
    """The emitted ownership, which needs no engine: every write to the
    member the trace indexes stores the clock's hour."""
    cpp = transpile(HEADER + TRACED_BELOW_A_BLOCK.format(name=name))
    assert TRACE_OF_THE_HOUR in cpp
    writes = re.findall(r"\bhour\.(?:push|update)\(([^;]*)\);", cpp)
    assert writes and set(writes) == {_clock_cpp("hour")}, writes
