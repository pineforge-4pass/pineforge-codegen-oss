"""Whole and decimal steps in chart and requested expressions."""

import math

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_HEADER = '//@version=6\nstrategy("Half ticks")\n'
_LONG = "math.round_to_mintick(close + 2 * (close - low))"
_SHORT = "math.round_to_mintick(close - 2 * (high - close))"
_SOURCE = _HEADER + f"""pf_long = {_LONG}
pf_short = {_SHORT}
[pf_req_long, pf_req_short] = request.security(syminfo.tickerid, "1", [{_LONG}, {_SHORT}])
snap(float value) => math.round_to_mintick(value)
pf_below = snap(10.0749)
pf_above = snap(10.0751)
pf_exact = snap(10.07)
pf_missing = snap(float(na))
plot(pf_long + pf_short + pf_req_long + pf_req_short)
"""

# Close, low, high. The first five bars reach the halves from below,
# the next five from above. In each case the open equals the close.
_BARS = (
    (10.065, 10.060, 10.065),
    (10.245, 10.225, 10.245),
    (11.665, 11.660, 11.665),
    (13.665, 13.650, 13.665),
    (10.325, 10.315, 10.325),
    (10.125, 10.125, 10.150),
    (10.295, 10.295, 10.300),
    (11.705, 11.705, 11.720),
    (13.705, 13.705, 13.710),
    (10.375, 10.375, 10.390),
)
_WANTED = (10.08, 10.29, 11.68, 13.70, 10.35)


def _native_values(source, prices, members, tick=0.01):
    bars = "\n".join(
        f"        Bar{{{close}, {high}, {low}, {close}, 1.0, {i * 60_000}}},"
        for i, (close, low, high) in enumerate(prices)
    )
    values = " << ' ' << ".join(members)
    driver = r"""
#include <iomanip>
#include <iostream>
struct Observe : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << bar.timestamp << ' ' << """ + values + r""" << '\n';
    }
};
int main() {
    Observe strategy;
    strategy.set_syminfo_mintick(""" + str(tick) + r""");
    std::cout << std::setprecision(17);
    Bar bars[] = {
""" + bars + r"""
    };
    strategy.run(bars, sizeof(bars) / sizeof(bars[0]), "1", "1");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: expected a completed run, got "
                  << strategy.last_error() << '\n';
        return 1;
    }
}
"""
    output = run_emitted_tu(transpile(source), driver, opt="-O0", label="half steps")
    rows = [line.split() for line in output.splitlines()]
    actual = [(row[0] if row else "", len(row)) for row in rows]
    expected = [(str(i * 60_000), 1 + len(members)) for i in range(len(prices))]
    assert actual == expected, f"NOT COMPARED: expected times and widths {expected}, got {actual}"
    return [tuple(map(float, row[1:])) for row in rows]


@pytest.fixture(scope="module")
def observations():
    return _native_values(_SOURCE, _BARS, (
        "pf_long", "pf_short", "pf_req_long", "pf_req_short",
        "pf_below", "pf_above", "pf_exact", "pf_missing",
    ))


@pytest.mark.parametrize("long_col, short_col", [(0, 1), (2, 3)], ids=["chart", "requested"])
def test_decimal_half_ticks_round_away_from_zero(observations, long_col, short_col):
    split = len(_WANTED)
    actual = [row[long_col] for row in observations[:split]]
    actual.extend(row[short_col] for row in observations[split:])
    assert actual == pytest.approx(_WANTED * 2, abs=1e-9)


def test_nearest_tick_and_na_in_script_function(observations):
    for row in observations:
        assert row[4:7] == pytest.approx((10.07, 10.08, 10.07), abs=1e-9)
        assert math.isnan(row[7])


# Half, next step away from zero, next step toward zero.
_HALVES = (
    (10.075, 10.08, 10.07),
    (10.285, 10.29, 10.28),
    (11.675, 11.68, 11.67),
    (1.005, 1.01, 1.00),
    (2.675, 2.68, 2.67),
)
_SAMPLES = (
    [(half, upper) for half, upper, lower in _HALVES]
    + [(half - 5e-13, upper) for half, upper, lower in _HALVES]
    + [(half - 1e-11, lower) for half, upper, lower in _HALVES]
    + [(10485.765, 10485.77)]
)


@pytest.fixture(scope="module")
def hundredths():
    source = _HEADER + """places = input.int(2)
pf_digits = math.round(close, 2)
pf_input = math.round(close, places)
pf_requested = request.security(syminfo.tickerid, "1", math.round(close, 2))
pf_tick = math.round_to_mintick(close)
pf_neg_digits = math.round(-close, 2)
pf_neg_tick = math.round_to_mintick(-close)
pf_no_value = math.round(float(na), 2)
pf_no_places = math.round(close, int(na))
plot(pf_digits + pf_input + pf_requested + pf_tick + pf_neg_digits + pf_neg_tick)
"""
    return _native_values(source, [(x, x, x) for x, _ in _SAMPLES], (
        "pf_digits", "pf_input", "pf_requested", "pf_tick",
        "pf_neg_digits", "pf_neg_tick", "pf_no_value", "pf_no_places",
    ))


@pytest.mark.parametrize("column, sign", [
    (0, 1), (1, 1), (2, 1), (3, 1), (4, -1), (5, -1),
], ids=["digits", "input", "requested", "tick", "negative-digits", "negative-tick"])
def test_half_step_distance(hundredths, column, sign):
    expected = [sign * wanted for _, wanted in _SAMPLES]
    assert [row[column] for row in hundredths] == pytest.approx(expected, abs=1e-9)


def test_missing_value_or_precision(hundredths):
    for row in hundredths:
        assert math.isnan(row[6])
        assert math.isnan(row[7])


def test_large_steps_and_zero_precision():
    source = _HEADER + """places = input.int(0)
pf_hundreds = math.round(close, -2)
pf_tick = math.round_to_mintick(close)
pf_neg_tick = math.round_to_mintick(-close)
pf_plain = math.round(close)
pf_zero = math.round(close, 0)
pf_input = math.round(close, places)
pf_neg_plain = math.round(-close)
pf_neg_zero = math.round(-close, 0)
pf_neg_input = math.round(-close, places)
plot(pf_hundreds + pf_tick + pf_plain + pf_zero + pf_input)
"""
    # Recorded on TradingView 2026-12-13
    unit_steps = (
        (0.5, 1),
        (0.49999999999999994, 0),
        (1876.4999999999998, 1876),
        (1876.5, 1877),
    )
    prices = (1250.0, 1249.0, 12.4, 12.5, *(x for x, _ in unit_steps))
    rows = _native_values(source, [(x, x, x) for x in prices], (
        "pf_hundreds", "pf_tick", "pf_neg_tick", "pf_plain", "pf_zero",
        "pf_input", "pf_neg_plain", "pf_neg_zero", "pf_neg_input",
    ), tick=5.0)
    assert [rows[0][0], rows[1][0]] == [1300, 1200]
    assert [rows[2][1], rows[3][1]] == [10, 15]
    for row, (price, wanted) in zip(rows[4:], unit_steps, strict=True):
        assert row[3:] == (wanted,) * 3 + (-wanted,) * 3, price
    assert rows[5][2] == 0 and math.copysign(1, rows[5][2]) == 1


# Recorded on TradingView 2026-12-13
@pytest.mark.parametrize("tick, samples", [
    (1.0, (
        (1876.5, 1877),
        (1876.4999999999998, 1876),
    )),
    (5.0, (
        (12.5, 15),
        (12.499999999999998, 10),
    )),
    (0.25, (
        (250.125, 250.25),
        (250.125 - 100 * math.ulp(250.125), 250.25),
        (250.125 - 1000 * math.ulp(250.125), 250),
        (6724.124999999999, 6724.25),
    )),
    (0.01, (
        (3809.2949999999996, 3809.3),
    )),
])
def test_recorded_half_ticks(tick, samples):
    source = _HEADER + """pf_tick = math.round_to_mintick(close)
pf_neg_tick = math.round_to_mintick(-close)
plot(pf_tick + pf_neg_tick)
"""
    rows = _native_values(source, [(x, x, x) for x, _ in samples],
                          ("pf_tick", "pf_neg_tick"), tick=tick)
    for row, (price, wanted) in zip(rows, samples, strict=True):
        assert row == pytest.approx((wanted, -wanted), abs=1e-9), price


# Derived, not measured
def test_decimal_tick_above_one_and_negative_precision():
    source = _HEADER + """pf_tick = math.round_to_mintick(close)
pf_neg_tick = math.round_to_mintick(-close)
pf_hundreds = math.round(close, -2)
pf_neg_hundreds = math.round(-close, -2)
plot(pf_tick + pf_neg_tick + pf_hundreds + pf_neg_hundreds)
"""
    prices = (3.75, 3.7499999999999996, 1250.0, 1249.9999999999998)
    rows = _native_values(source, [(x, x, x) for x in prices], (
        "pf_tick", "pf_neg_tick", "pf_hundreds", "pf_neg_hundreds",
    ), tick=2.5)
    assert rows[0][:2] == (5, -5)
    assert rows[1][:2] == (5, -5)
    assert rows[2][2:] == (1300, -1300)
    assert rows[3][2:] == (1200, -1200)


@pytest.mark.parametrize("expression, uses_tick", [
    ("math.round_to_mintick(close)", True),
    ("math.round(close, 2)", False),
    ("math.round_to_mintick(math.round(close, 2))", True),
])
def test_helper_block_emitted_once(expression, uses_tick):
    cpp = transpile(_HEADER + f"value = {expression}\nplot(value)\n")
    assert cpp.count("double _pf_whole_steps(") == 1
    assert cpp.count("double _pf_round_digits(") == 1
    assert cpp.count("double _pf_round_to_mintick_(") == int(uses_tick)


def test_no_helpers_for_plain_round():
    cpp = transpile(_HEADER + "value = math.round(close)\nplot(value)\n")
    assert "_pf_whole_steps" not in cpp
    assert "_pf_round_digits" not in cpp
    assert "_pf_round_to_mintick_" not in cpp


def test_unrelated_script_keeps_its_names_without_adding_helpers():
    cpp = transpile(_HEADER + """_pf_round_digits(float x) => x
_pf_round_to_mintick_(float x) => x
_pf_whole_steps = close
price_tick_at = _pf_round_digits(_pf_round_to_mintick_(_pf_whole_steps))
plot(price_tick_at)
""")
    assert "_pf_whole_steps = current_bar_.close;" in cpp
    assert "price_tick_at = _pf_round_digits(_pf_round_to_mintick_(_pf_whole_steps));" in cpp
    assert "inline double _pf_whole_steps(" not in cpp
    assert "price_tick_at(price)" not in cpp
