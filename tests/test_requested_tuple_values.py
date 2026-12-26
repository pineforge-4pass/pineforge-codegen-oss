"""Values seen by a Pine script after unpacking a tuple."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver


def _bars(body, members, closes, minutes, chart=None):
    """What ``members`` hold after each bar of ``minutes``. ``chart`` is the
    timeframe of the chart where it is longer than these bars."""
    source = ('//@version=6\nstrategy("Tuple values", default_qty_type=strategy.fixed, '
              'default_qty_value=1)\n' + body)
    driver = per_bar_driver(members, closes=closes, minutes=minutes)
    if chart is not None:
        frames = f'"{minutes}", "{minutes}"'
        assert frames in driver
        driver = driver.replace(frames, f'"{minutes}", "{chart}"')
    output = run_emitted_tu(transpile(source), driver, opt="-O2", label="tuple values")
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == len(closes), (
        f"NOT COMPARED: expected {len(closes)} chart bars, got {len(rows)}"
    )
    for bar, row in enumerate(rows):
        assert len(row) == len(members), (
            f"NOT COMPARED: bar {bar}: expected {len(members)} values, got {row!r}"
        )
    return rows


def test_requested_index_starts_missing_then_holds_the_last_hour():
    rows = _bars("""\
[stamp, idx, active] = request.security(syminfo.tickerid, "60", [time, bar_index, session.ismarket])
whenSeen = na(stamp) ? -1.0 : float(stamp)
activeSeen = active ? 1 : 0
""", ("idx", "whenSeen", "activeSeen"), (10,) * 13, 15)
    # TradingView on a 15-minute chart starting on the hour, sampled every
    # other bar. The first completed hour has index zero, unlike a missing hour.
    assert [row[0] for row in rows[::2]] == ["na", "na", "0", "0", "1", "1", "2"]
    # Before the first completed hour the flag reads as false.
    assert [row[2] for row in rows[:3]] == ["0"] * 3
    # The driver starts at midnight UTC. Each fourth close publishes the
    # opening millisecond of the hour, held until the following close.
    assert [row[1] for row in rows] == (
        ["-1"] * 3 + ["1704067200000"] * 4 + ["1704070800000"] * 4
        + ["1704074400000"] * 2
    )


@pytest.mark.parametrize("gaps", ["off", "on"])
@pytest.mark.parametrize("asked, hours", [
    ("barstate.isconfirmed", "1111"),
    ("close > open ? session.ismarket : false", "1011"),
    ("session.ismarket[1]", "0111"),
    ("crossed[1]", "0001"),
], ids=["bar-state", "choice", "flag-before", "indicator-before"])
def test_a_requested_flag_is_false_while_there_is_none(asked, hours, gaps):
    request = (f'request.security(syminfo.tickerid, "60", [close, {asked}], '
               f"gaps=barmerge.gaps_{gaps})")
    rows = _bars(f"""\
crossed = ta.crossover(close, open)
[price, flag] = {request}
inside() =>
    [localPrice, localFlag] = {request}
    localFlag ? 1 : 0
seen = flag ? 1 : 0
seenInside = inside()
""", ("seen", "seenInside"), (10,) * 4 + (8,) * 4 + (11,) * 4 + (12,) * 4, 15)
    # The hours rise, fall, rise and rise. TradingView has false for a flag of the
    # bar before the first one, before the first hour closes, and on a gap: "Boolean
    # values can no longer be na" (its migration guide to version 6).
    expected = ["0"] * 3
    for hour in hours:
        expected += [hour] + [hour if gaps == "off" else "0"] * 3
    assert rows == [[value, value] for value in expected[:16]]


def test_requested_color_is_missing_until_the_hour_closes():
    rows = _bars("""\
[price, shade, tint] = request.security("", "60", [close, color.new(color.red, 50), color.new(color.blue, 25)], gaps=barmerge.gaps_on)
missingNow = na(shade)
missingBefore = na(tint[1])
""", ("missingNow", "missingBefore"), (10,) * 8, 15)
    # Only the fourth and eighth bars close an hour. Only the fifth bar
    # has a completed hour on the preceding chart bar.
    assert [row[0] for row in rows] == ["1", "1", "1", "0"] * 2
    assert [row[1] for row in rows] == ["1"] * 4 + ["0"] + ["1"] * 3


def test_five_minute_tuple_on_three_minute_bars():
    rows = _bars("""\
[started, ended, idx] = request.security(syminfo.tickerid, "5", [time, time_close, bar_index], gaps=barmerge.gaps_on)
leftEdge = na(started) ? -1.0 : float(started)
rightEdge = na(ended) ? -1.0 : float(ended)
""", ("idx", "leftEdge", "rightEdge"), (10,) * 90, 1, chart=3)
    # TradingView: ten chart bars starting one hour into the feed. The
    # twelfth five-minute interval has already closed. A gap clears both times.
    # Each chart bar is read after its third minute.
    expected = [None, 12, None, 13, 14, None, 15, None, 16, 17]
    for row, index in zip(rows[62::3], expected, strict=True):
        if index is None:
            assert row == ["na", "-1", "-1"]
        else:
            start = 1_704_067_200_000 + index * 300_000
            assert row == [str(index), str(start), str(start + 300_000)]


def test_three_minute_index_is_missing_on_all_twenty_four_gaps():
    rows = _bars("""\
[stamp, idx] = request.security(syminfo.tickerid, "3", [time, bar_index], gaps=barmerge.gaps_on)
""", ("idx",), (10,) * 36, 1)
    # TradingView returns na on each gap. Two one-minute bars out of every
    # three have no new three-minute close, including the first two bars.
    assert rows == [[value] for i in range(12) for value in ("na", "na", str(i))]


def test_chart_history_distinguishes_a_gap_from_index_zero():
    rows = _bars("""\
[stamp, idx] = request.security(syminfo.tickerid, "3", [time, bar_index], gaps=barmerge.gaps_on)
priorValue = na(idx[1]) ? -1 : idx[1]
""", ("priorValue",), (10,) * 7, 1)
    # The chart looks back one bar: nothing before the chart or on the
    # first two gaps, then index zero, two gaps, and index one.
    assert rows == [["-1"], ["-1"], ["-1"], ["0"], ["-1"], ["-1"], ["1"]]


@pytest.mark.parametrize("gaps", ["off", "on"])
def test_requested_integers_survive_a_wrapper(gaps):
    rows = _bars(f"""\
readHour() =>
    request.security(syminfo.tickerid, "60", [hour, close > open ? 1 : -1, int(close)], gaps=barmerge.gaps_{gaps})
[clockHour, directionValue, whole] = readHour()
wholeSeen = na(whole) ? na : float(whole)
""", ("clockHour", "directionValue", "wholeSeen"), (10.5,) * 4 + (8.5,) * 4, 15)
    # Ask Pine about a missing wide integer before the driver casts to double,
    # just as for the timestamp above. A plain C++ cast loses the missing value.
    # The first hour rises from 9.5, the next falls from 10.5. TradingView
    # carries the first result to the next close only with gaps off.
    missing = ["na"] * 3
    first = ["0", "1", "10"]
    between = first if gaps == "off" else missing
    assert rows == [missing] * 3 + [first] + [between] * 3 + [["1", "-1", "8"]]


def test_requested_history_keeps_missing_times_inside_and_outside_a_function():
    rows = _bars("""\
prior() =>
    int localStamp = time == 1704070800000 ? na : time
    [localStamp[1], 1]
int chartStamp = time == 1704070800000 ? na : time
[viaCall, one] = request.security(syminfo.tickerid, "60", prior(), gaps=barmerge.gaps_on)
[direct, two] = request.security(syminfo.tickerid, "60", [chartStamp[1], 1], gaps=barmerge.gaps_on)
viaValue = na(viaCall) ? -1.0 : float(viaCall)
directValue = na(direct) ? -1.0 : float(direct)
""", ("viaValue", "directValue", "one", "two"), (10,) * 16, 15)
    # TradingView: the preceding hour is missing at the first close and
    # after 01:00, when the script stored na. The ones distinguish these
    # completed bars from the gaps between them.
    expected = []
    for previous in ("-1", "1704067200000", "-1", "1704074400000"):
        expected.extend([["-1", "-1", "na", "na"]] * 3)
        expected.append([previous, previous, "1", "1"])
    assert rows == expected


def test_requested_tuple_arms_join_after_converting_missing_integers():
    rows = _bars("""\
pick() =>
    int sample = close > open ? na : time
    if close > open
        [sample, true]
    else
        [7, false]
[picked, rose] = request.security(syminfo.tickerid, "15", pick())
""", ("picked", "rose"), (10, 8, 11), 15)
    # Each chart bar is a requested bar. Both rising bars select the
    # missing sample; the falling bar selects the integer literal.
    assert rows == [["na", "1"], ["7", "0"], ["na", "1"]]


def test_direction_orders_only_at_hourly_closes():
    rows = _bars("""\
[dir, level] = request.security(syminfo.tickerid, "60", [close > open ? 1 : -1, close], gaps=barmerge.gaps_on)
submitted = 0
if not na(dir)
    strategy.entry(dir > 0 ? "Long" : "Short", dir > 0 ? strategy.long : strategy.short)
    submitted := dir > 0 ? 1 : -1
held = strategy.position_size
""", ("submitted", "held"), (10,) * 4 + (8,) * 4 + (11,) * 5, 15)
    # TradingView submits on the fourth bar of each hour. These hours
    # rise, fall and rise. The orders fill on the following open.
    assert [(i, order) for i, (order, _) in enumerate(rows) if order != "0"] == [
        (3, "1"), (7, "-1"), (11, "1")]
    assert [held for _, held in rows] == ["0"] * 4 + ["1"] * 4 + ["-1"] * 4 + ["1"]


def test_previous_rising_hour_controls_entries():
    rows = _bars("""\
rising() =>
    int at = close > open ? time : na
    [at[1], 1]
[at, one] = request.security(syminfo.tickerid, "60", rising(), gaps=barmerge.gaps_on)
submitted = false
if not na(at)
    strategy.entry("Long", strategy.long)
    submitted := true
held = strategy.position_size
""", ("submitted", "held"), (10,) * 4 + (8,) * 4 + (11,) * 4 + (9,) * 5, 15)
    # TradingView: only the hours ending on bars 3 and 11 rose. Check
    # submissions too, since another long order need not change the position.
    assert [order for order, _ in rows] == (["0"] * 7 + ["1"]) * 2 + ["0"]
    assert [held for _, held in rows] == ["0"] * 8 + ["1"] * 9


def test_held_index_starts_missing_and_keeps_a_real_zero():
    rows = _bars("""\
var int heldIndex = na
if close > open
    heldIndex := bar_index
[currentValue, heldValue] = request.security(syminfo.tickerid, "60", [bar_index, heldIndex])
""", ("currentValue", "heldValue"), (10, 10, 8, 8, 11, 11, 9, 9), 15)
    # The first hour falls from 9 and never writes. The second rises from 8.
    assert rows[3] == ["0", "na"]
    assert rows[7] == ["1", "1"]


def test_requested_flags_and_text_on_gaps():
    rows = _bars("""\
[stamp, firstFlag, lastFlag] = request.security("", "60", [time, session.isfirstbar, session.islastbar], gaps=barmerge.gaps_on)
[hasBar, labelText] = request.security("", "60", [true, "ready"], gaps=barmerge.gaps_on)
firstMatches = str.tostring(firstFlag) == (firstFlag ? "true" : "false")
lastMatches = str.tostring(lastFlag) == (lastFlag ? "true" : "false")
labelMatches = hasBar ? labelText == "ready" : na(labelText)
""", ("firstMatches", "lastMatches", "hasBar", "labelMatches"), (10,) * 20, 15)
    # TradingView spells both flags as words, including false on gaps.
    # A fresh true and a nonempty string arrive only at each hourly close.
    assert rows == ([["1", "1", "0", "1"]] * 3 + [["1", "1", "1", "1"]]) * 5


def test_flag_from_a_helper_in_a_forwarded_request():
    rows = _bars("""\
pair(x) => [x, true]
readPair(s) => request.security(s, "15", pair(close))
[price, ok] = readPair(syminfo.tickerid)
correct = str.tostring(ok) == "true"
""", ("correct",), (10, 8), 15)
    # TradingView: forwarding the request leaves the second part true.
    assert rows == [["1"], ["1"]]


@pytest.mark.parametrize("definition", [
    "pair(x) => [1, x]\n[numberValue, flag] = pair(close > open)",
    "[numberValue, flag] = if close > open\n    [1, true]\nelse\n    [1, false]",
    "[numberValue, flag] = switch\n    close > open => [1, true]\n    => [1, false]",
], ids=["function", "if", "switch"])
def test_flag_text_follows_the_tuple_position_and_history(definition):
    rows = _bars(definition + """
nowText = str.tostring(flag)
priorText = str.tostring(flag[1])
nowCode = nowText == "true" ? 1 : nowText == "false" ? -1 : 0
priorCode = priorText == "true" ? 1 : priorText == "false" ? -1 : 0
numberMatches = str.tostring(numberValue) == "1"
""", ("nowCode", "priorCode", "numberMatches"), (10, 8, 11), 15)
    # Pine v6: up, down, up. Missing bool history is false. The number in
    # the other position still spells 1 even when the flag is true.
    assert rows == [["1", "-1", "1"], ["-1", "1", "1"], ["1", "-1", "1"]]


@pytest.mark.parametrize("asked", ["before()", "handed_on()"])
def test_a_flag_of_the_hour_before_is_false_in_the_first_hour(asked):
    rows = _bars(f"""\
before() =>
    bool up = close > open
    [up[1], close]
handed_on() => before()
[rose, last] = request.security(syminfo.tickerid, "60", {asked})
seen = rose ? 1 : 0
""", ("seen",), (10,) * 4 + (8,) * 4 + (11,) * 4, 15)
    # The hours rise, fall and rise, and no hour comes before the first.
    assert [row[0] for row in rows] == ["0"] * 7 + ["1"] * 4 + ["0"]


@pytest.mark.parametrize("line", ["", "    older = flag[1]\n"], ids=["a-name", "a-name-with-a-past"])
def test_a_requested_function_takes_such_a_flag_out_of_a_tuple(line):
    rows = _bars(f"""\
before() =>
    bool up = close > open
    [up[1], close]
taken() =>
    [flag, price] = before()
{line}    flag and price > 0 ? 1 : 0
seen = request.security(syminfo.tickerid, "60", taken())
""", ("seen",), (10,) * 4 + (8,) * 4 + (11,) * 4, 15)
    # The same hours; before the first one closes there is no number.
    assert [row[0] for row in rows] == ["na"] * 3 + ["0"] * 4 + ["1"] * 4 + ["0"]
