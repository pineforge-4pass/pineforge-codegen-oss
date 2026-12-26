"""Every update of an open requested bar starts from the last closed bar."""

import pytest

from pineforge_codegen import transpile
from tests._compile import HISTORY_RUN, LIVE_RUN, run_emitted_tu
from tests.test_requested_loop_state import HOURS, HOUR_MS, _REQUEST_DRIVER, _bars


# Hour 0 shows 3, 9, 5, 7. Each replaces the previous close in 0 + close.
# Hour 1 shows 8, 4, 2, 3. Each adds to 7, giving 15, 11, 9, 10.
# Working out each whole hour just once therefore gives 7 and 7 + 3 = 10.
TOTAL = (3, 9, 5, 7, 15, 11, 9, 10)
SUM = "var float total = 0\ntotal += close\n"
ROWS = {
    "add": (SUM, "total", TOTAL),
    "assign": ("var float total = 0\ntotal := total + close\n", "total", TOTAL),
    # Only closes above 5 count. The 8 in hour 1 is gone by the next update.
    "conditional": ("var float total = 0\nif close > 5\n    total += close\n",
                    "total", (0, 9, 0, 7, 15, 7, 7, 7)),
    # One increment per hour, regardless of the number of updates.
    "counter": ("var int total = 0\ntotal += 1\n", "total", (1, 1, 1, 1, 2, 2, 2, 2)),
    # A history read adds the previous completed sum (0 when missing, then 7).
    "history": (SUM, "total + nz(total[1])", (3, 9, 5, 7, 22, 18, 16, 17)),
    # The initial close becomes 7 when the first hour ends.
    "seed": ("var float total = close\n", "total", (3, 9, 5, 7, 7, 7, 7, 7)),
    # The global's name can match the function, call number and local name.
    # The two independent counts add one each on every completed hour.
    "independent": (
        "var int count_2_ticks = 0\ncount_2_ticks += 1\n"
        "count() =>\n    var ticks = array.new<int>()\n    ticks.push(1)\n    ticks.size()\n",
        "count_2_ticks + count()", (2, 2, 2, 2, 4, 4, 4, 4)),
    # The flag toggles, the text grows and the color changes once per hour.
    # The first hour gives 100 + 10 + 1; the second gives 0 + 20 + 0.
    "other_values": (
        'var bool flag = false\nflag := not flag\n'
        'var string letters = ""\nletters += "x"\n'
        'var color shade = color.red\nshade := shade == color.red ? color.green : color.red\n',
        '(flag ? 100 : 0) + 10 * str.length(letters) + (shade == color.green ? 1 : 0)',
        (111, 111, 111, 111, 20, 20, 20, 20)),
}


def _script(lines, expression):
    return ('//@version=6\nstrategy("A sum in a request")\n' + lines
            + f'hour = request.security(syminfo.tickerid, "60", {expression})\n'
            + f'early = request.security(syminfo.tickerid, "60", {expression}, '
              'lookahead = barmerge.lookahead_on)\nplot(hour)\nplot(early)\n')


def _updates(source, run):
    closes = [close for hour in HOURS[:2] for close in hour]
    driver = (_REQUEST_DRIVER.replace("@BARS@", _bars(closes, 15))
              .replace("@RUN@", "requested")
              .replace("_req_sec_0", "sec_id << ' ' << (sec_id == 0 ? _req_sec_0 : _req_sec_1)"))
    output = run_emitted_tu(transpile(source), run + driver, opt="-O0", label="requested sum")
    rows = {0: [], 1: []}
    for line in output.splitlines():
        _, timestamp, complete, close, site, value = line.split()
        rows[int(site)].append((int(timestamp), int(complete), float(close), float(value)))
    return rows


@pytest.mark.parametrize("name", ROWS)
def test_updates_replace_the_open_hours_contribution(name):
    lines, expression, expected = ROWS[name]
    source = _script(lines, expression)
    live = _updates(source, LIVE_RUN)
    # The live lookahead request sees each update. Either way of merging
    # must finish with the same two sums as a run over completed hours.
    timeline = [(i * HOUR_MS, int(j == 3), close) for i, hour in enumerate(HOURS[:2])
                for j, close in enumerate(hour)]
    observed = [row[:3] for row in live[1]]
    assert observed == timeline, f"NOT COMPARED: expected {timeline}, got {observed}"
    assert tuple(row[3] for row in live[1]) == expected
    for runs in (live, _updates(source, HISTORY_RUN)):
        for site, rows in runs.items():
            closed = [row for row in rows if row[1]]
            observed = [row[:3] for row in closed]
            assert observed == timeline[3::4], (
                f"NOT COMPARED: site {site} expected {timeline[3::4]}, got {observed}")
            assert tuple(row[3] for row in closed) == expected[3::4], site


@pytest.mark.parametrize("lines, expression", [
    ("varip int ticks = 0\nticks += 1\n", "ticks"),
    ("count() =>\n    varip int ticks = 0\n    ticks += 1\n    ticks\n", "count()"),
    ("count() =>\n    int result = 0\n    if high > 0\n        varip int ticks = 0\n"
     "        ticks += 1\n        result := ticks\n    result\n", "count()"),
    ("current = if high > 0\n    varip int ticks = 0\n    ticks += 1\n    ticks\n"
     "else\n    0\n", "current"),
    ("count() =>\n    varip ticks = array.new<int>()\n    ticks.push(1)\n"
     "    ticks.size()\n", "count()"),
])
def test_varip_keeps_each_update(lines, expression):
    rows = _updates(_script(lines, expression), LIVE_RUN)[1]
    # One increment per update, four updates in each of the two hours.
    assert len(rows) == 8, f"NOT COMPARED: expected 8 updates, got {len(rows)}"
    assert [row[3] for row in rows] == list(range(1, 9))


# The closes of twelve bars of five minutes, three on each bar of the chart. Each
# of the requests below reads something that every bar goes on with. Recorded on
# TradingView: on a chart of days a counter in a request of "60" with lookahead
# shows 21 on the second bar, the 20 hours of the first day and one more.
FIVES = (6, 7, 8, 9, 4, 6, 3, 7, 7, 8, 9, 2)
COUNT = "count() =>\n    var int n = 0\n    n += 1\n    n\n"
FINER = {
    # 6, 6 + 7, 13 + 8 and so on.
    "a_sum": (SUM, "total", (6, 13, 21, 30, 34, 40, 43, 50, 57, 65, 74, 76)),
    # The closes 4, 3 and 2 don't count.
    "behind_an_if": ("var int above = 0\nif close > 5\n    above += 1\n",
                     "above", (1, 2, 3, 4, 4, 5, 5, 6, 7, 8, 9, 9)),
    # 1 and 2 on the first bar, 3 and 4 on the second one, 23 and 24 on the last.
    "two_that_read_each_other": (
        "var int one = 0\nvar int two = 0\none := two + 1\ntwo := one + 1\n", "one * 100 + two",
        (102, 304, 506, 708, 910, 1112, 1314, 1516, 1718, 1920, 2122, 2324)),
    "a_list": ("var array<float> seen = array.new<float>()\nseen.push(close)\n",
               "seen.size()", tuple(range(1, 13))),
    "a_function": (COUNT, "count()", tuple(range(1, 13))),
    # The closes 4, 3 and 2 don't reach the call.
    "a_function_behind_a_condition": (
        COUNT, "close > 5 ? count() : -1", (1, 2, 3, 4, -1, 5, -1, 6, 7, 8, 9, -1)),
    # The means of 6 and 7, 7 and 8, 8 and 9, 9 and 6, 6 and 7, twice 7, 7 and
    # 8, 8 and 9. The first bar has none.
    "an_indicator_in_such_a_function": (
        "mean() =>\n    float average = ta.sma(close, 2)\n    average\n",
        "close > 5 ? nz(mean()) : -1.0",
        (0, 6.5, 7.5, 8.5, -1, 7.5, -1, 6.5, 7, 7.5, 8.5, -1)),
    # An average takes one sample for each bar, that of the last pass: close + 1.
    "an_indicator_in_a_functions_loop": (
        "mean() =>\n    float average = na\n    for i = 0 to 1\n"
        "        average := ta.sma(close + i, 2)\n    average\n",
        "nz(mean())", (0, 7.5, 8.5, 9.5, 7.5, 6, 5.5, 6, 8, 8.5, 9.5, 6.5)),
    "a_list_in_a_function": (
        "filled() =>\n    var list = array.new<float>()\n    list.push(close)\n    list.size()\n",
        "filled()", tuple(range(1, 13))),
}


@pytest.mark.parametrize("name, lookahead", [
    *((name, "on") for name in FINER), ("a_sum", "off")])
def test_each_bar_finer_than_the_chart_goes_on_from_the_one_before(name, lookahead):
    lines, expression, expected = FINER[name]
    source = ('//@version=6\nstrategy("Bars finer than the chart")\n' + lines
              + f'row = request.security(syminfo.tickerid, "5", {expression}, '
                f"lookahead = barmerge.lookahead_{lookahead})\nplot(row)\n")
    driver = (_REQUEST_DRIVER.replace("@BARS@", _bars(FIVES, 5)).replace("@RUN@", "row")
              .replace('"15", "15"', '"5", "15"'))
    output = run_emitted_tu(transpile(source), HISTORY_RUN + driver, opt="-O0", label=name)
    last = {int(timestamp): float(value)
            for _, timestamp, _complete, _close, value in map(str.split, output.splitlines())}
    assert list(last) == [index * 300_000 for index in range(len(FIVES))], (
        f"NOT COMPARED: bars {list(last)}")
    assert tuple(last.values()) == expected
