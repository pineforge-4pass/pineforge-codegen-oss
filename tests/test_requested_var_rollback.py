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
