"""``timeframe.period`` and ``timeframe.main_period`` of a single day, week or month.

TradingView, recorded on the chart and in requests: version 6 writes the number,
"1D", "1W" or "1M", also where "D", "W" or "M" was given. Version 5, which only a
library still has, writes the letter alone (``timeframe-period-multiplier`` in
``library_v5``). Every other period reads as it was given. A host can give the
chart's period in either spelling, so every row runs with both.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


RULES = "example/Rules/1"
DAY = 86_400_000
MONDAY = 1_704_067_200_000  # 1 January 2024, 00:00 UTC: it opens a day, a week and a month.

# A time that can be missing is held in a double (docs/reference/known-codegen-quirks.md, 9),
# so the driver prints with the digits that show each millisecond.
DRIVER = r'''
#include <iostream>
#include <vector>
struct Chart : GeneratedStrategy {
    Chart() {
        syminfo_.tickerid = "PF:CHART";
        syminfo_.ticker = "CHART";
        syminfo_.session = "@HOURS@";
    }
};
int main() {
    std::cout.precision(17);
    for (const std::string given : {@GIVEN@}) {
        std::vector<pineforge::Bar> bars;
        for (int day = 0; day < @DAYS@; ++day)
            bars.push_back({100.0 + day, 104.0 + day, 97.0 + day, 101.0 + day, 10.0,
                            1704067200000LL + day * 86400000LL});
        Chart strategy;
        strategy.run(bars.data(), static_cast<int>(bars.size()), given, given);
        if (!strategy.last_error().empty()) {
            std::cerr << given << ": " << strategy.last_error() << '\n';
            return 1;
        }
        std::cout << given@SHOWN@ << '\n';
    }
}
'''


def _run(body: str, shown: tuple[str, ...], given: tuple[str, ...] = ("D", "1D"), *,
         days: int = 1, hours: str = "24x7", rules: str = "") -> list[str]:
    """The ``shown`` names after the last bar, a line for each ``given`` chart period.

    ``rules`` is the body of a version 5 library, ``R`` in the script."""
    source = '//@version=6\nstrategy("Period text")\n'
    libraries = {}
    if rules:
        source += f"import {RULES} as R\n"
        libraries[RULES] = f'//@version=5\nlibrary("Rules")\n{rules}'
    driver = DRIVER
    for slot, value in {
        "@HOURS@": hours,
        "@GIVEN@": ", ".join(f'"{period}"' for period in given),
        "@DAYS@": str(days),
        "@SHOWN@": "".join(f" << ' ' << strategy.{name}" for name in shown),
    }.items():
        driver = driver.replace(slot, value)
    return run_emitted_tu(transpile(source + body, libraries=libraries), driver,
                          opt="-O0", label="period text").splitlines()


CHARTS = ("D", "1D", "W", "1W", "M", "1M", "3D", "15", "30S")


def test_version_6_writes_the_number_of_a_single_unit():
    assert _run(
        'periodText = timeframe.period\n'
        'mainText = timeframe.main_period\n'
        'periodSigns = str.length(timeframe.period)\n'
        'isLetter = timeframe.period == "D"\n'
        'isNumbered = timeframe.period == "1D"\n',
        ("periodText", "mainText", "periodSigns", "isLetter", "isNumbered"), CHARTS,
    ) == [
        "D 1D 1D 2 0 1", "1D 1D 1D 2 0 1",
        "W 1W 1W 2 0 0", "1W 1W 1W 2 0 0",
        "M 1M 1M 2 0 0", "1M 1M 1M 2 0 0",
        "3D 3D 3D 2 0 0", "15 15 15 2 0 0", "30S 30S 30S 3 0 0",
    ]


def test_version_5_writes_the_letter_alone():
    assert _run(
        'periodText = R.word()\n'
        'periodSigns = R.signs()\n'
        'isLetter = R.isDay()\n'
        'isNumbered = R.isOneDay()\n',
        ("periodText", "periodSigns", "isLetter", "isNumbered"), CHARTS,
        rules='export word() => timeframe.period\n'
              'export signs() => str.length(timeframe.period)\n'
              'export isDay() => timeframe.period == "D"\n'
              'export isOneDay() => timeframe.period == "1D"\n',
    ) == [
        "D D 1 1 0", "1D D 1 1 0",
        "W W 1 0 0", "1W W 1 0 0",
        "M M 1 0 0", "1M M 1 0 0",
        "3D 3D 2 0 0", "15 15 2 0 0", "30S 30S 3 0 0",
    ]


def test_a_request_reads_the_number_of_its_period_and_of_the_charts():
    # Ten days from a Monday: the first week is complete, so its request has a value.
    assert _run(
        'inDays = request.security(syminfo.tickerid, "D", timeframe.period == "1D" ? 1 : 0)\n'
        'inWeeks = request.security(syminfo.tickerid, "W",'
        ' timeframe.period == "1W" and timeframe.main_period == "1D" ? 1 : 0)\n'
        'if inDays + inWeeks > 0\n    strategy.entry("L", strategy.long)\n',
        ("inDays", "inWeeks"), days=10,
    ) == ["D 1 1", "1D 1 1"]


def test_a_request_for_the_charts_period_reads_the_chart():
    # Each request asks for the chart's own days, and the third one closes at 103.
    assert _run(
        'held = timeframe.period\n'
        'ruleHeld = R.word()\n'
        'direct = request.security(syminfo.tickerid, timeframe.period, close)\n'
        'named = request.security(syminfo.tickerid, held, close)\n'
        'picked = request.security(syminfo.tickerid, close > 0 ? timeframe.period : "1W", close)\n'
        'ruled = request.security(syminfo.tickerid, ruleHeld, close)\n'
        'if direct + named + picked + ruled > 0\n    strategy.entry("L", strategy.long)\n',
        ("direct", "named", "picked", "ruled"), days=3,
        rules='export word() => timeframe.period\n',
    ) == ["D 103 103 103 103", "1D 103 103 103 103"]


TIMES = {
    "body": 'opened = time(timeframe.period)\n'
            'before = time(timeframe.period, 0, 1)\n'
            'ruleOpened = R.opened()\n'
            'ruleBefore = R.before()\n',
    "rules": 'export opened() => time(timeframe.period)\n'
             'export before() => time(timeframe.period, 1)\n',
    "days": 3,
}


def test_time_of_the_charts_period_is_the_bars_own_time():
    last, before = MONDAY + 2 * DAY, MONDAY + DAY
    assert _run(shown=("opened", "before", "ruleOpened", "ruleBefore"), **TIMES) == [
        f"D {last} {before} {last} {before}", f"1D {last} {before} {last} {before}",
    ]


def test_an_offset_in_the_charts_period_steps_its_bars():
    # The hours open at 09:30 and the bars carry midnight: a bar back is that bar's own time.
    before = MONDAY + DAY
    assert _run(shown=("before", "ruleBefore"), hours="0930-1600", **TIMES) == [
        f"D {before} {before}", f"1D {before} {before}",
    ]


def test_a_length_compares_the_text_of_its_version():
    # Closes 101, 102 and 103: the mean of the last two is 102.5, that of all three 102.
    assert _run(
        'word = input.string("D", "Word")\n'
        'average = ta.sma(close, timeframe.period == word ? 2 : 3)\n'
        'ruleAverage = R.average(word)\n',
        ("average", "ruleAverage"), days=3,
        rules='export average(string wanted) =>'
              ' ta.sma(close, timeframe.period == wanted ? 2 : 3)\n',
    ) == ["D 102 102.5", "1D 102 102.5"]
