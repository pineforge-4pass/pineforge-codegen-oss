"""A function and a method read the history that their own calls saw.

``x[n]`` is what ``x`` held at the end of the chart's bar ``n`` bars ago. A
function or a method keeps a copy of its own, for each place it is called from,
of every variable of the script that it reads with ``[n]``. A call sets the copy
and a bar without a call keeps it (docs/PUBLIC_CONTRACT.md). It is one sentence
for every kind of value.

TradingView showed it on 23 December 2026 with bodies that run where
``bar_index % 7`` is 0 or 3. On 77 bars of 77, ``[1]`` to ``[5]`` were 4, 4, 4, 4
and 7 bars old where it is 0, and 3, 3, 3, 7 and 7 where it is 3: for a variable
of the script and ``bar_index`` in a function, and for a method's own variable.
The bodies below run on the same bars. By the chart's bars the ages would be 1 to
5, and by calls 3 or 4, 7, 10 or 11, 14, and 17 or 18.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = '//@version=6\nstrategy("Histories in every body")\n'
BARS = 25
# Five of the bars whose number divided by 7 leaves 0 or 3. The bodies ran last on
# bars 3, 10, 14, 17 and 21 before them.
READ = (7, 14, 17, 21, 24)

# Every variable holds the bar's number. A read packs [1] + 100 * [2] + 10000 * [5].
# A method has to use its receiver: it adds the 0 that the receiver holds.
EVERY_KIND = HEADER + """\
type Cell
    float v
type Site
    int n
number = float(bar_index)
words = str.tostring(bar_index)
tint = color.rgb(bar_index, 0, 0)
drawn = line.new(bar_index, bar_index, bar_index + 1, 0.0)
cell = Cell.new(bar_index)
grid = matrix.new<float>(1, 1, bar_index)
made = map.new<string, float>()
made.put("bar", bar_index)
site = Site.new(0)
of_line(line x) => na(x) ? na : line.get_y1(x)
of_cell(Cell x) => na(x) ? na : x.v
of_grid(matrix<float> x) => na(x) ? na : x.get(0, 0)
of_map(map<string, float> x) => na(x) ? na : x.get("bar")
pack(float one, float two, float five) => one + 100.0 * two + 10000.0 * five
{head}read_number({receiver}) => {zero}pack(number[1], number[2], number[5])
{head}read_bar({receiver}) => {zero}pack(bar_index[1], bar_index[2], bar_index[5])
{head}read_words({receiver}) => {zero}pack(str.tonumber(words[1]), str.tonumber(words[2]), str.tonumber(words[5]))
{head}read_tint({receiver}) => {zero}pack(color.r(tint[1]), color.r(tint[2]), color.r(tint[5]))
{head}read_line({receiver}) => {zero}pack(of_line(drawn[1]), of_line(drawn[2]), of_line(drawn[5]))
{head}read_cell({receiver}) => {zero}pack(of_cell(cell[1]), of_cell(cell[2]), of_cell(cell[5]))
{head}read_grid({receiver}) => {zero}pack(of_grid(grid[1]), of_grid(grid[2]), of_grid(grid[5]))
{head}read_map({receiver}) => {zero}pack(of_map(made[1]), of_map(made[2]), of_map(made[5]))
{head}read_flag({receiver}) => {zero}pack(session.ismarket[1] ? 1 : 0, session.ismarket[2] ? 1 : 0, session.ismarket[5] ? 1 : 0)
float got_number = na
float got_bar = na
float got_words = na
float got_tint = na
float got_line = na
float got_cell = na
float got_grid = na
float got_map = na
float got_flag = na
if bar_index % 7 == 0 or bar_index % 7 == 3
    got_number := {site}read_number()
    got_bar := {site}read_bar()
    got_words := {site}read_words()
    got_tint := {site}read_tint()
    got_line := {site}read_line()
    got_cell := {site}read_cell()
    got_grid := {site}read_grid()
    got_map := {site}read_map()
    got_flag := {site}read_flag()
got_often = {site}read_number()
"""

# Bar 7 reads the calls of bars 3, 3 and 0; bar 14 those of bars 10, 10 and 7; bar 17
# those of bars 14, 14 and 10; bar 21 those of bars 17, 17 and 14; bar 24 those of
# bars 21, 21 and 17.
SEEN = (303, 71010, 101414, 141717, 172121)
# The same read on the chart: bar 7 reads the bars 6, 5 and 2.
EVERY_BAR = (20506, 91213, 121516, 161920, 192223)
ANSWERS = {
    "got_number": SEEN,
    "got_bar": SEEN,
    "got_words": SEEN,
    "got_tint": SEEN,
    "got_line": SEEN,
    "got_cell": SEEN,
    "got_grid": SEEN,
    "got_map": SEEN,
    # The bars have no session of their own, so the market is open on each of them:
    # true from bar 0's call on.
    "got_flag": (10101,) * 5,
    # The same body at a place that runs on every bar has a history of its own.
    "got_often": EVERY_BAR,
}

# A text's history through a parameter, a receiver, a call and a choice, all two back:
# what the last run before gave.
TEXTS = HEADER + """\
words = str.tostring(bar_index)
typed(string said) => said[2]
untyped(said) => said[2]
method older(string self) => self[2]
spoken() => str.tostring(bar_index + 100)
float got_typed = na
float got_untyped = na
float got_receiver = na
float got_call = na
float got_choice = na
if bar_index % 7 == 0 or bar_index % 7 == 3
    got_typed := str.tonumber(typed(words))
    got_untyped := str.tonumber(untyped(words))
    got_receiver := str.tonumber(words.older())
    got_call := str.tonumber(spoken()[2])
    got_choice := str.tonumber((bar_index > 15 ? words : "-1")[2])
"""
TEXT_ANSWERS = {
    "got_typed": (3, 10, 14, 17, 21),
    "got_untyped": (3, 10, 14, 17, 21),
    "got_receiver": (3, 10, 14, 17, 21),
    "got_call": (103, 110, 114, 117, 121),
    # It chose "-1" up to bar 14.
    "got_choice": (-1, -1, -1, 17, 21),
}

# A name out of a tuple is a variable like any other: the drawings that a function gave as
# a pair (TradingView, 23 December 2026: on the chart those of the bar before, 191 bars of
# 191, and in an ``if`` on some of the bars those of its last run, 63 of 63).
PAIR = HEADER + """\
pair() => [line.new(bar_index, bar_index, bar_index + 1, 0.0), label.new(bar_index, bar_index)]
of_line(line x) => na(x) ? na : line.get_y1(x)
of_label(label x) => na(x) ? na : label.get_y(x)
pack(float one, float two, float five) => one + 100.0 * two + 10000.0 * five
[drawn, written] = pair()
always_line = pack(of_line(drawn[1]), of_line(drawn[2]), of_line(drawn[5]))
always_label = pack(of_label(written[1]), of_label(written[2]), of_label(written[5]))
float got_line = na
float got_label = na
if bar_index % 7 == 0 or bar_index % 7 == 3
    [upper, lower] = pair()
    got_line := pack(of_line(upper[1]), of_line(upper[2]), of_line(upper[5]))
    got_label := pack(of_label(lower[1]), of_label(lower[2]), of_label(lower[5]))
"""
PAIR_ANSWERS = {
    "always_line": EVERY_BAR,
    "always_label": EVERY_BAR,
    "got_line": SEEN,
    "got_label": SEEN,
}


@pytest.mark.parametrize("script, answers", [
    pytest.param(EVERY_KIND.format(head="", receiver="", zero="", site=""), ANSWERS,
                 id="function"),
    pytest.param(EVERY_KIND.format(head="method ", receiver="Site self", zero="self.n + ",
                                   site="site."), ANSWERS, id="method"),
    pytest.param(TEXTS, TEXT_ANSWERS, id="texts"),
    pytest.param(PAIR, PAIR_ANSWERS, id="names_of_a_tuple"),
])
def test_a_body_reads_the_history_its_calls_saw(script, answers):
    output = run_emitted_tu(
        transpile(script),
        oracle.per_bar_driver(tuple(answers), closes=tuple(range(10, 10 + BARS))),
        opt="-O0", label="histories in every body")
    rows = oracle.per_bar_rows(output, len(answers), bars=BARS)
    for index, (name, expected) in enumerate(answers.items()):
        actual = oracle.column(rows, index)
        assert [actual[bar] for bar in READ] == list(expected), name


# A function reads the past of a built-in name as it reads that of a variable of the
# script: what the name held at the function's own calls. The prices, the volume and the
# two times of the bar alone keep the chart's history there. In an ``if`` every name does
# (TradingView, 23 December 2026, 39 names).
CHART_HISTORY = ("open", "high", "low", "close", "volume", "time", "time_close",
                 "hl2", "hlc3", "ohlc4", "hlcc4")
# A bar opens at the close before it and closes its own number higher. From bar 1 on that
# is ``ta.tr``, and ``ta.obv`` too, as each bar's volume is 1. The unit bought at 10, the
# open of bar 1, has earned bar * (bar + 1) / 2.
CLOSES = tuple(10 + bar * (bar + 1) // 2 for bar in range(BARS))
# What the function reads, and what the ``if`` and the script's own scope read.
OWN_HISTORY = {
    "minute[{}]": (SEEN, EVERY_BAR),
    "ta.tr[{}]": (SEEN, EVERY_BAR),
    "ta.obv[{}]": (SEEN, EVERY_BAR),
    "strategy.openprofit[{}]": (
        (606, 285555, 560605, 1065453, 1553331), (31521, 457891, 792136, 1379210, 1925576)),
    # A text, the same on every bar.
    "str.tonumber(timeframe.period[{}])": ((10101,) * 5, (10101,) * 5),
    # The time of the run's last bar, the same on every bar.
    "last_bar_time[{}] == last_bar_time ? 1 : 0": ((10101,) * 5, (10101,) * 5),
}
# Values that stay the same: the run's first bar, the tick, the price of the unit held,
# and a day that no script is given.
ON_THE_CHART = {
    "barstate.isfirst[bar_index] ? 1 : 0": 1,
    "syminfo.mintick[1] == syminfo.mintick ? 1 : 0": 1,
    "strategy.opentrades.capital_held[1]": 10,
    "na(day) and na(syminfo.expiration_date[1]) ? 1 : 0": 1,
}


def test_a_built_in_name_has_a_past_in_every_body():
    reads = [*OWN_HISTORY, *(f"{name}[{{}}]" for name in CHART_HISTORY)]
    script = HEADER + """\
if bar_index == 0
    strategy.entry("Up", strategy.long, qty = 1)
day = syminfo.expiration_date
pack(float one, float two, float five) => nz(one) + 100.0 * nz(two) + 10000.0 * nz(five)
"""
    for number, read in enumerate(reads):
        past = ", ".join(read.format(bars) for bars in (1, 2, 5))
        script += f"""\
read_{number}() => pack({past})
float called_{number} = na
float reached_{number} = na
if bar_index % 7 == 0 or bar_index % 7 == 3
    called_{number} := read_{number}()
    reached_{number} := pack({past})
always_{number} = pack({past})
"""
    for number, read in enumerate(ON_THE_CHART):
        script += f"chart_{number} = {read}\n"
    members = [f"{place}_{number}" for place in ("called", "reached", "always")
               for number in range(len(reads))]
    members += [f"chart_{number}" for number in range(len(ON_THE_CHART))]
    output = run_emitted_tu(
        transpile(script), oracle.per_bar_driver(members, closes=CLOSES),
        opt="-O0", label="built-in names in every body")
    rows = oracle.per_bar_rows(output, len(members), bars=BARS)
    seen = {member: tuple(rows[bar][index] for bar in READ)
            for index, member in enumerate(members)}
    for number, read in enumerate(reads):
        always = seen[f"always_{number}"]
        in_a_function, on_the_chart = OWN_HISTORY.get(read, (always, always))
        assert seen[f"called_{number}"] == in_a_function, read
        assert seen[f"reached_{number}"] == on_the_chart, read
        assert always == on_the_chart, read
    for number, (read, value) in enumerate(ON_THE_CHART.items()):
        assert seen[f"chart_{number}"] == (value,) * len(READ), read
