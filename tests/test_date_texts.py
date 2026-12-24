"""``timestamp(text)``: how a date is read before the first bar and on a bar.

Every value and every refusal here was recorded on TradingView, unless a line
says otherwise. Moments are counted in seconds from 1 February 2024, 00:00 UTC.
"""

from __future__ import annotations

import math
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu


HEADER = '//@version=6\nstrategy("Dates as text")\n'
FEBRUARY = 1_706_745_600_000
DAY = 86_400
# Only the reader of a settled text takes this one: April has 30 days.
LATE = "31 April 2024 00:00"
FIRST_OF_MAY = 1_714_521_600_000


@pytest.mark.parametrize("text, seconds", [
    ("2024/02/01", 0),
    ("02/01/2024", 0),
    ("2024-2-1", 0),
    ("2024-02", 0),
    ("2024 Feb 1", 0),
    ("1-Feb-2024", 0),
    ("Feb 1, 2024", 0),
    ("1 Feb 24", 0),
    ("Thu, 01 Feb 2024 00:00:00 GMT", 0),
    ("31 February 2024 00:00", 30 * DAY),
    ("2024-02-01T24:00", DAY),
    ("01 Feb 2024 3:04 PM", 54_240),
    ("01 Feb 2024 12:00 AM", 0),
    ("01 Feb 2024 12:00:30.5", 43_230.5),
    ("01 Feb 2024 00:00 EDT", 14_400),
    ("01 Feb 2024 00:00 EST", 18_000),
    ("01 Feb 2024 00:00 PST", 28_800),
    ("01 Feb 2024 00:00 UTC +2", -7_200),
    ("01 Feb 2024 00:00 -5", 18_000),
    ("01 Feb 2024 00:00 (note)", 0),
    # A zone glued to the clock counts only in a date made of numbers.
    ("01 Feb 2024 00:00+02:00", 0),
    ("01 Feb 2024 00:00-5", 0),
    ("2024-02-01 12:00+05:30", 23_400),
])
def test_a_known_text_is_read_in_nearly_every_way_to_write_a_date(text, seconds):
    cpp = transpile(HEADER + f'moment = timestamp("{text}")\nplot(moment)\n')
    written = re.search(r"\bmoment\s*=\s*(-?\d+)LL\s*;", cpp)
    assert written is not None
    assert int(written.group(1)) == FEBRUARY + seconds * 1000


@pytest.mark.parametrize("lines", [
    pytest.param('moment = timestamp("31 April " + "2024 00:00")\n', id="joined"),
    pytest.param(f'const string WORDS = "{LATE}"\nmoment = timestamp(WORDS)\n', id="constant"),
    pytest.param(f'words = "{LATE}"\nmoment = timestamp(dateString = words)\n', id="variable"),
    pytest.param(f'var string words = "{LATE}"\nmoment = timestamp(words)\n', id="var"),
    pytest.param(f'series string words = "{LATE}"\nmoment = timestamp(words)\n', id="series"),
    pytest.param(
        f'PICK = "late"\nmoment = timestamp(PICK == "late" ? "{LATE}" : "2024")\n', id="choice"),
    pytest.param(
        f'words = switch 2\n    1 => "2024"\n    2 => "{LATE}"\n    => "2023"\n'
        "moment = timestamp(words)\n", id="switch"),
    pytest.param(
        f'words = if true\n    "{LATE}"\nelse\n    "2024"\nmoment = timestamp(words)\n', id="if"),
    pytest.param(
        'moment = timestamp(str.replace("31 X 2024 00:00", "X", "April"))\n', id="replaced"),
    pytest.param('moment = timestamp(str.tostring(31) + " April 2024 00:00")\n', id="number"),
    pytest.param(
        f'both() => [1, "{LATE}"]\n[count, words] = both()\nmoment = timestamp(words)\n',
        id="part-of-a-tuple"),
    pytest.param(
        "stamp(string words) => timestamp(words)\nsecond(string words) => stamp(words)\n"
        f'moment = second("{LATE}")\n', id="parameters"),
    pytest.param(f'words() => "{LATE}"\nmoment = timestamp(words())\n', id="result"),
    pytest.param(
        f'stamp() =>\n    words = "{LATE}"\n    timestamp(words)\nmoment = stamp()\n',
        id="inside-a-function"),
])
def test_a_text_the_script_alone_decides_is_known_before_the_first_bar(lines):
    assert f"{FIRST_OF_MAY}LL" in transpile(HEADER + lines + "plot(moment)\n")


def test_a_named_date_is_the_default_of_a_time_input():
    cpp = transpile(
        HEADER + f'START = "{LATE}"\n'
        'start = input.time(timestamp(START), "Start")\nplot(start)\n')
    assert f'get_input_int64("Start", {FIRST_OF_MAY}LL)' in cpp


@pytest.mark.parametrize("lines", [
    pytest.param('start = ""\nmoment = timestamp(start)\n', id="variable"),
    pytest.param(
        'const string start = ""\nmoment = start == "" ? 0 : timestamp(start)\n',
        id="arm-that-is-never-taken"),
    pytest.param(
        'stamp(string words) => timestamp(words)\nmoment = stamp("")\n', id="parameter"),
    pytest.param(
        'stamp(string words) => timestamp(words)\n'
        'moment = stamp("2024-02-01") + stamp("not a date")\n', id="one-call-of-two"),
])
def test_a_known_text_that_is_no_date_is_refused_whatever_way_it_comes(lines):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + lines + "plot(moment)\n")
    refusal, = [found for found in caught.value.diagnostics if found.code == "PF-E5027"]
    written = (HEADER + lines).splitlines()[refusal.location.line - 1]
    # The place of a call is its opening bracket.
    assert written[:refusal.location.col].endswith("timestamp(")


# TradingView runs a script as if a definition that no line calls were absent
# (``test_uncalled_requests.py``): nothing gives its parameter a type.
@pytest.mark.parametrize("definitions", [
    "unused(x) => timestamp(x)\n",
    "unused(x) => timestamp(dateString = x)\n",
    # The second one calls the first, and no line calls the second.
    "unused(x) => timestamp(x)\nrelay(y) => unused(y)\n",
])
def test_a_function_that_no_line_calls_hands_its_parameter_to_timestamp(definitions):
    cpp = transpile(HEADER + definitions + "plot(close)\n")
    compile_cpp(cpp, label="date-text-in-an-uncalled-function")


@pytest.mark.parametrize("definitions, call", [
    ("read(x) => timestamp(x)\n", "read(close)"),
    ("read(x) => timestamp(x)\nrelay(y) => read(y)\n", "relay(close)"),
])
def test_a_function_that_a_line_calls_hands_no_number_to_timestamp(definitions, call):
    # The date was missing on every bar, and nothing said so.
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + definitions + f"moment = {call}\nplot(moment)\n")
    assert [found.code for found in caught.value.diagnostics] == ["PF-E5030"]


# Derived, not recorded: Pine has no way from a number to a dateString.
def test_a_date_that_is_no_text_is_refused_with_its_type():
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + "moment = timestamp(dateString = bar_index)\nplot(moment)\n")
    refusal, = [found for found in caught.value.diagnostics if found.code == "PF-E2095"]
    assert "'dateString'" in refusal.message and "type int" in refusal.message


def test_a_text_can_be_known_in_one_call_and_come_from_the_run_in_another():
    # One function reads two known texts and the text of an input. 24:00 is an
    # hour only in a text that is known before the first bar.
    cpp = transpile(
        HEADER + "stamp(string words) => timestamp(words)\n"
        f'late() => "{LATE}"\n'
        "since(int moment) => (moment - 1706745600000) / 1000\n"
        f'known = since(stamp("{LATE}"))\n'
        'other = since(stamp("2024/02/01"))\n'
        'chosen = since(stamp(input.string("30 April 2024 24:00", "Start")))\n'
        "called = since(timestamp(late()))\n"
        "plot(known + other + chosen + called)\n")
    driver = oracle.per_bar_driver(("known", "other", "chosen", "called"))
    rows = oracle.per_bar_rows(run_emitted_tu(cpp, driver, opt="-O1"), 4)
    may = (FIRST_OF_MAY - FEBRUARY) // 1000
    for known, other, chosen, called in rows:
        assert (known, other, called) == (may, 0, may)
        assert math.isnan(chosen)


# Texts out of a list, so that every one of them is read on its bar.
RUNNING = {
    # The year first.
    "2024": -31 * DAY,
    "2024-02": 0,
    "2024-2-1": 0,
    "2024-02-01T": 0,
    "2024-02-01T12": 43_200,
    "2024-02-01T12.5": 45_000,
    "2024-02-01T1:2:3": 3_723,
    "2024-02-01t12:00z": 43_200,
    "2024-02-01T12:00:30.250Z": 43_230.25,
    "2024-02-01T12:00:30,250": 43_230.25,
    "2024-02-01T12:00+05": 25_200,
    "2024-02-01T12:00+0530": 23_400,
    "2024-02-01T12:00+05:30": 23_400,
    "2024-032": 0,
    "2024-W05-4": 0,
    "20240201": 638_655_177_484_800,
    "12024-02-01": 315_569_520_000,
    "24-02-01": -63_113_904_000,
    "+2024-02-01": 0,
    "-2024-02-01": -127_742_572_800,
    "T12:00": -1_706_702_400,
    "2024-2-30": None,
    "2023-02-29": None,
    "2024-02-01T24:00": None,
    "2024-02-01 12:00": None,
    "2024-02-01 12:00 +0530": None,
    "2024/02/01": None,
    # The day first, or the short name of the month.
    "1 Feb 2024": 0,
    "1 Feb 24": -63_113_904_000,
    "1 Feb 2024 0:1": 60,
    "01 February 2024 12:30": 45_000,
    "Feb 1 2024 12:30": 45_000,
    "May 1 2024 12:30": 7_821_000,
    "1 May 2024 12:30": 7_821_000,
    "FEB 1 2024": 0,
    "feb 1 2024 00:00:00 +0000": 0,
    "Feb 01 2024 00:00:05": 5,
    "01 Feb 2024 00:00 +0530": -19_800,
    "01 Feb 2024 00:00 +05": -18_000,
    "01 Feb 2024 00:00 z": 0,
    "01 Feb 2024 00:00 GMT-3": 10_800,
    "01 Feb 2024 00:00 UTC+5:30": -19_800,
    "01 February 2024 00:00 UTC+2": -7_200,
    "": None,
    "not a date": None,
    "Feb 2024": None,
    "1 Feb": None,
    "1 fEB 2024": None,
    "1 Februaryish 2024": None,
    "February 1 2024 12:30": None,
    "Feb 1, 2024": None,
    "2024 Feb 1": None,
    "1-Feb-2024": None,
    "001 Feb 2024": None,
    "01  Feb  2024": None,
    "01 Feb 2024 ": None,
    "31 Feb 2024 00:00": None,
    "32 December 2024": None,
    "00 January 2024": None,
    "01 Feb 2024 00": None,
    "1 Feb 2024 00:000": None,
    "01 Feb 2024 24:00": None,
    "01 Feb 2024 12:60": None,
    "01 Feb 2024 12:00:30.5": None,
    "01 Feb 2024 3:04 PM": None,
    "01 Feb 2024 00:00 UTC": None,
    "01 Feb 2024 00:00 EST": None,
    "01 Feb 2024 00:00 America/New_York": None,
    "01 Feb 2024 00:00 +0000 UTC+2": None,
    "01 Feb 2024 00:00+02:00": None,
    "01 Feb 2024 00:00 -5": None,
    "01 Feb 2024 00:00 junk": None,
}


def test_a_text_that_can_change_is_read_on_its_bar_by_strict_forms():
    words = ", ".join(f'"{text}"' for text in RUNNING)
    cpp = transpile(
        HEADER + f"var words = array.from({words})\n"
        "seconds = (timestamp(array.get(words, bar_index)) - 1706745600000) / 1000\n"
        "plot(seconds)\n")
    bars = len(RUNNING)
    driver = oracle.per_bar_driver(("seconds",), closes=tuple(range(10, 10 + bars)))
    rows = oracle.per_bar_rows(run_emitted_tu(cpp, driver, opt="-O1"), 1, bars)
    read = {text: None if math.isnan(value) else value
            for text, (value,) in zip(RUNNING, rows)}
    assert read == RUNNING


@pytest.mark.parametrize("lines", [
    pytest.param(f'words = input.string("{LATE}")\n', id="input"),
    pytest.param('words = str.format("31 April {0} 00:00", 2024)\n', id="str-format"),
    pytest.param(f'words = "{LATE}"\nif bar_index == 5\n    words := "2024"\n', id="written-again"),
    pytest.param(f'words = bar_index >= 0 ? "{LATE}" : ""\n', id="chosen-on-the-bar"),
    pytest.param(
        f'type Span\n    string start\nspan = Span.new("{LATE}")\nwords = span.start\n',
        id="field"),
    pytest.param(f'words = array.get(array.from("{LATE}"), 0)\n', id="list"),
])
def test_a_text_that_hangs_on_the_run_is_not_read_before_it(lines):
    cpp = transpile(HEADER + lines + "moment = timestamp(words)\nplot(moment)\n")
    assert "::_pf_date_text(" in cpp
    assert f"{FIRST_OF_MAY}LL" not in cpp


def test_a_wrong_zone_behind_a_running_text_stops_the_run():
    cpp = transpile(
        HEADER + 'moment = timestamp(input.string("2024", "Start"))\nplot(moment)\n')
    zones = ("UTC+2", "UTC+24", "UTC+01:60", "UTC30")
    texts = ", ".join(f'"01 Feb 2024 00:00 {zone}"' for zone in zones)
    driver = r'''
#include <iostream>

int main() {
    for (const char* text : {@TEXTS@}) {
        pineforge::Bar bars[] = {
            pineforge::Bar{100.0, 100.0, 100.0, 100.0, 1.0, 1704067200000LL}};
        GeneratedStrategy strategy;
        strategy_set_input(&strategy, "Start", text);
        strategy.run(bars, 1, "1", "1");
        std::cout << strategy.last_error() << "\n";
    }
}
'''.replace("@TEXTS@", texts)
    good, *stopped = run_emitted_tu(cpp, driver, opt="-O1").splitlines()
    assert good == ""
    for zone, message in zip(zones[1:], stopped, strict=True):
        assert f'Incorrect `timezone` value for the timestamp() function: "{zone}"' in message
