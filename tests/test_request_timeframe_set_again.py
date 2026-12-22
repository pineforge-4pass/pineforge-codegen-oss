"""A request reads the timeframe that the script set last before it.

Requests are registered before the first bar, so the value of a name that the
script sets again has to be computed there. That missed four ways to set it, and
the request kept the timeframe of the declaration: the value of a function of
the script, a ``switch``, the test of a colour, and a line behind an earlier
request that does not read the name. TradingView's recordings give the timeframe
set last for all four.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile, transpile_full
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


@pytest.mark.parametrize("script, reason", (
    ("""twice(int x) =>
    int total = 0
    for i = 1 to 2
        total += x
    total
int minutes = 15
minutes := twice(minutes)
got = request.security(syminfo.tickerid, str.tostring(minutes), close)
""", "is assigned a value it cannot compute there"),
    ("""string wanted = "30"
first = request.security(syminfo.tickerid, wanted, close)
wanted := "60"
second = request.security(syminfo.tickerid, wanted, close)
""", "is assigned after the first request that reads it"),
))
def test_what_registration_cannot_compute_keeps_the_declaration_and_warns(script, reason):
    result = transpile_full(HEADER + script)
    assert "The first bar's values of the reassigned globals" not in result["cpp"]
    messages = [d.message for d in result["diagnostics"] if "reassigns" in d.message]
    assert len(messages) == 1 and reason in messages[0], messages
