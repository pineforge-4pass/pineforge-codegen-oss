"""TradingView boundaries for literal and series timeframe.from_seconds calls."""

import pytest

from pineforge_codegen import transpile


_HEADER = '//@version=6\nstrategy("Seconds rule")\n'


def _recorded_cases():
    # Recorded on TradingView 2026-12-14
    yield 15, "15S"
    for seconds in (31, 32, 42, 44, 45, 46):
        yield seconds, "1"
    for weeks in range(2, 53):
        yield weeks * 604_800 - 1, f"{7 * weeks}D"
    yield 18_144_000, "30W"
    yield 22_982_400, "38W"
    yield 30_844_800, "51W"
    yield 2_592_000, "30D"
    days = ("92D", "122D", "153D", "183D", "213D", "244D", "274D", "305D", "335D")
    for months, expected_days in enumerate(days, start=3):
        exact = months * 2_628_003
        yield exact, f"{months}M"
        for offset in (-2, -1, 1, 2):
            yield exact + offset, expected_days
        yield months * 2_628_000, expected_days


_CASES = tuple(_recorded_cases())


@pytest.mark.parametrize("seconds,expected", _CASES)
def test_from_seconds_literal_rule(seconds, expected):
    cpp = transpile(_HEADER + f"folded = timeframe.from_seconds({seconds})\n")
    assert f'folded = std::string("{expected}");' in cpp


def test_from_seconds_series_rule():
    from tests._compile import run_emitted_tu

    cpp = transpile(_HEADER + "converted = timeframe.from_seconds(bar_index)\n")
    assert "converted = ::_pf_timeframe_from_seconds(" in cpp
    inputs = ", ".join(str(seconds) for seconds, _ in _CASES)
    driver = f"""
#include <iostream>
int main() {{
    for (int seconds : {{{inputs}}})
        std::cout << seconds << '=' << ::_pf_timeframe_from_seconds(seconds) << '\\n';
}}
"""
    output = run_emitted_tu(cpp, driver, opt="-O2", label="timeframe.from_seconds rule")
    actual = output.splitlines()
    assert len(actual) == len(_CASES), (
        f"NOT COMPARED: expected {len(_CASES)} output rows, received {len(actual)}"
    )
    assert actual == [f"{seconds}={expected}" for seconds, expected in _CASES]
