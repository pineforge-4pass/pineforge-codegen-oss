"""A request reads the timeframe that the script set last before it.

Registration can replay a function, a ``switch``, a colour test and a write
after an unrelated request. When it cannot reproduce the value at the call,
the request reads it there instead, also with dynamic requests switched off.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile, transpile_full, transpile_with_request_inventory
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

HEADER = '//@version=6\nstrategy("A timeframe set again")\n'

SET_AGAIN = HEADER + """mode = input.string("an hour", "Mode")
hourly = input.bool(true, "Hourly")

hour_frame() => "60"
string by_function = "15"
by_function := hour_frame()

named(string name, string other = "30") =>
    string found = "15"
    if name == "an hour"
        found := "60"
    else if name != ""
        found := other
    found
string by_local = "15"
by_local := named(mode)
string by_default = "15"
by_default := named("anything")

picked(string name) =>
    switch name
        "an hour" => "60"
        => "30"
string by_picked = picked("half an hour")
by_picked := picked(mode)

string by_switch = "15"
switch hourly
    true => by_switch := "60"
    => by_switch := "30"
string by_text = "15"
switch mode
    "half an hour" => by_text := "30"
    "an hour" => by_text := "60"
string by_rest = "15"
switch
    not hourly => by_rest := "60"
    => by_rest := "30"

color tint = color.red
tint := color.green
string by_color = "15"
by_color := tint == color.green ? "60" : "30"

int minutes = 30
minutes_frame() => str.tostring(minutes)
string first_minutes = "15"
first_minutes := minutes_frame()
minutes := 60
string last_minutes = "15"
last_minutes := minutes_frame()

string later = "15"
early = request.security(syminfo.tickerid, "30", close)
later := "60"

got_function = request.security(syminfo.tickerid, by_function, close)
got_local = request.security(syminfo.tickerid, by_local, close)
got_default = request.security(syminfo.tickerid, by_default, close)
got_picked = request.security(syminfo.tickerid, by_picked, close)
got_switch = request.security(syminfo.tickerid, by_switch, close)
got_text = request.security(syminfo.tickerid, by_text, close)
got_rest = request.security(syminfo.tickerid, by_rest, close)
got_color = request.security(syminfo.tickerid, by_color, close)
got_first_minutes = request.security(syminfo.tickerid, first_minutes, close)
got_last_minutes = request.security(syminfo.tickerid, last_minutes, close)
got_later = request.security(syminfo.tickerid, later, close)
"""

# Three hours of 15-minute bars that close at 10, 20, 30 and so on to 120: each
# request reads the close of the last bar of its timeframe that is finished.
CLOSES = tuple(range(10, 130, 10))
NA = math.nan
HALF = (NA, 20, 20, 40, 40, 60, 60, 80, 80, 100, 100, 120)
HOUR = (NA, NA, NA, 40, 40, 40, 40, 80, 80, 80, 80, 120)

# name: with the inputs' defaults, with the other ones
EXPECTED = {
    "got_function": (HOUR, HOUR),
    "got_local": (HOUR, HALF),
    "got_default": (HALF, HALF),
    "got_picked": (HOUR, HALF),
    "got_switch": (HOUR, HALF),
    "got_text": (HOUR, HALF),
    "got_rest": (HALF, HOUR),
    "got_color": (HOUR, HOUR),
    "got_first_minutes": (HALF, HALF),
    "got_last_minutes": (HOUR, HOUR),
    "got_later": (HOUR, HOUR),
}


def _shown(column) -> list:
    return [value if value == value else None for value in column]


@pytest.mark.parametrize("run, inputs", (
    (0, ()),
    (1, (("Mode", "half an hour"), ("Hourly", "false"))),
))
def test_a_request_reads_the_timeframe_set_last(run, inputs):
    names = tuple(EXPECTED)
    rows = oracle.per_bar_rows(
        run_emitted_tu(
            transpile(SET_AGAIN),
            oracle.per_bar_driver(names, inputs, CLOSES, minutes=15),
            opt="-O0", label=f"timeframe set again {run}"),
        len(names), len(CLOSES))
    got = {name: _shown(oracle.column(rows, index)) for index, name in enumerate(names)}
    assert got == {name: _shown(columns[run]) for name, columns in EXPECTED.items()}


def test_a_timeframe_set_again_brings_no_warning():
    messages = [d.message for d in transpile_full(SET_AGAIN)["diagnostics"]]
    assert not [message for message in messages if "reassigns" in message]


def test_discovery_lists_the_timeframes_a_loop_can_give_one_request():
    result = transpile_with_request_inventory(HEADER + """string wanted = "15"
string fixedPeriod = "15"
fixedPeriod := "30"
for i = 1 to 2
    wanted := "60"
value = request.security(syminfo.tickerid, wanted, close, currency = currency.EUR)
fixedClose = request.security(syminfo.tickerid, fixedPeriod, close)
if value > fixedClose
    strategy.entry("L", strategy.long)
""")
    # Currency discovery lists the declaration and the loop store. The feed
    # inventory counts sites; neither argument is a literal or an input.
    assert [entry["timeframe"] for entry in result["requests"]] == [
        {"kind": "literal", "value": period} for period in ("15", "60")]
    assert result["request_feed_inventory"]["entries"] == [{"kind": "unknown"}] * 2
    # Only the second request can replay its write before the first bar.
    assert "decltype(this->fixedPeriod) fixedPeriod{};" in result["cpp"]
    assert "decltype(this->wanted)" not in result["cpp"]
    assert not [d.message for d in result["diagnostics"] if "reassigns" in d.message]


def test_registration_can_run_a_function_with_a_fixed_loop():
    # fixed_value_parts follows the loop bounds and the local writes. The
    # function needs no bar to add 15 twice, so both modes can register 30.
    # expectation corrected: a timeframe read on each bar, and with dynamic requests off
    # 15 minutes and a warning -> 30 minutes in both, because a function with a fixed loop
    # is worked out before the first bar.
    script = """twice(int x) =>
    int total = 0
    for i = 1 to 2
        total += x
    total
int minutes = 15
minutes := twice(minutes)
got = request.security(syminfo.tickerid, str.tostring(minutes), close)
"""
    for header in (HEADER, HEADER.replace('")', '", dynamic_requests = false)')):
        result = transpile_full(header + script)
        assert not [d.message for d in result["diagnostics"] if "reassigns" in d.message]
        setup = result["cpp"].split("void configure_security_evaluators()", 1)[1]
        before, registration = setup.split("register_security_eval(0, ", 1)
        assert "twice" in before and "minutes" in registration.splitlines()[0]


AT_ITS_OWN_LINE = """string between = "30"
between_first = request.security(syminfo.tickerid, between, close)
between := "60"
between_second = request.security(syminfo.tickerid, between, close)

string below = "30"
below_only = request.security(syminfo.tickerid, below, close)
below := "60"

string above = "30"
above := "60"
above_only = request.security(syminfo.tickerid, above, close)

longer = input.bool(true)
string in_a_block = "30"
block_first = request.security(syminfo.tickerid, in_a_block, close)
if longer
    in_a_block := "60"
block_second = request.security(syminfo.tickerid, in_a_block, close)

asked(string period) => request.security(syminfo.tickerid, period, close)
string handed = "30"
handed_first = asked(handed)
handed := "60"
handed_second = asked(handed)

string outside = "30"
read_outside() => request.security(syminfo.tickerid, outside, close)
outside_first = read_outside()
outside := "60"
outside_second = read_outside()

int minutes = 30
minutes_first = request.security(syminfo.tickerid, str.tostring(minutes), close)
minutes := 60
minutes_second = request.security(syminfo.tickerid, str.tostring(minutes), close)

string id = syminfo.tickerid
id_first = request.security(id, "60", close)
id := ticker.heikinashi(syminfo.tickerid)
id_second = request.security(id, "60", close)
"""

# A Heikin-Ashi candle closes at (open + high + low + close) / 4. The hours open at
# 9, 40 and 80 and close at 40, 80 and 120, which are their lows and highs, too:
# (9 + 40) / 2, (40 + 80) / 2 and (80 + 120) / 2.
CANDLE = (NA, NA, NA, 24.5, 24.5, 24.5, 24.5, 60, 60, 60, 60, 100)

# expectation corrected: with dynamic requests off the first value for every request,
# and a warning -> each request its own, because TradingView gives the first request the
# 30 minutes and the second one the 60 there, too (recorded, 4,500 of 4,500 values).
TWO_VALUES = {
    "between_first": HALF, "between_second": HOUR,
    "below_only": HALF, "above_only": HOUR,
    "block_first": HALF, "block_second": HOUR,
    "handed_first": HALF, "handed_second": HOUR,
    "outside_first": HALF, "outside_second": HOUR,
    "minutes_first": HALF, "minutes_second": HOUR,
    "id_first": HOUR, "id_second": CANDLE,
}


@pytest.mark.parametrize("setting", ("", ", dynamic_requests = false"), ids=("dynamic", "static"))
def test_each_request_reads_the_name_at_its_own_line(setting):
    result = transpile_full(HEADER.replace('")', f'"{setting})') + AT_ITS_OWN_LINE)
    assert not [d.message for d in result["diagnostics"] if "reassigns" in d.message]
    names = tuple(TWO_VALUES)
    rows = oracle.per_bar_rows(
        run_emitted_tu(result["cpp"], oracle.per_bar_driver(names, (), CLOSES, minutes=15),
                       opt="-O0", label="a name at its own line"),
        len(names), len(CLOSES))
    got = {name: _shown(oracle.column(rows, index)) for index, name in enumerate(names)}
    assert got == {name: _shown(column) for name, column in TWO_VALUES.items()}
