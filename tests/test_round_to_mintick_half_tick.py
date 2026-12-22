"""Whole and decimal steps in chart and requested expressions."""

import math

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.constant_fold import _bar_round, _whole_steps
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


# The half of a very small step goes away from zero as well, and what lies below it
# doesn't. The rule is recorded on TradingView 2026-12-22, the numbers are our own.
@pytest.mark.parametrize("tick, digits, samples", [
    (0.00000001, 8, (
        (0.364214525, 0.36421453),
        (0.557582075, 0.55758208),
        (0.364214524, 0.36421452),
    )),
    (0.0000001, 7, (
        (0.43124575, 0.4312458),
        (0.73124545, 0.7312455),
        (0.73124544, 0.7312454),
    )),
])
def test_half_of_a_very_small_step(tick, digits, samples):
    source = _HEADER + f"""pf_tick = math.round_to_mintick(close)
pf_neg_tick = math.round_to_mintick(-close)
pf_digits = math.round(close, {digits})
plot(pf_tick + pf_neg_tick + pf_digits)
"""
    rows = _native_values(source, [(x, x, x) for x, _ in samples],
                          ("pf_tick", "pf_neg_tick", "pf_digits"), tick=tick)
    for row, (price, wanted) in zip(rows, samples, strict=True):
        assert row == pytest.approx((wanted, -wanted, wanted), abs=tick / 10), price
        assert _whole_steps(price, tick) == round(wanted / tick), price


# What lies over a whole count goes down up to the half less 1e-10, that edge included,
# and the edge is the same on every count. The rule is recorded on TradingView, the
# numbers are our own. These steps are powers of two, so each count is exact. The double
# nearest to 267.4999999999 lies above the edge.
@pytest.mark.parametrize("tick, samples", [
    (0.5, ((0.4999999999, 0), (0.49999999991, 1), (1.4999999999, 1))),
    (0.125, ((2.4999999999, 2), (3.4999999999, 3), (7.4999999999, 7))),
    (0.0625, ((10.4999999999, 10), (10.49999999991, 11))),
    (0.0009765625, ((267.4999999999, 268), (267.49999999989, 267))),
])
def test_edge_below_the_half(tick, samples):
    source = _HEADER + """pf_tick = math.round_to_mintick(close)
pf_neg_tick = math.round_to_mintick(-close)
plot(pf_tick + pf_neg_tick)
"""
    rows = _native_values(source, [(count * tick,) * 3 for count, _ in samples],
                          ("pf_tick", "pf_neg_tick"), tick=tick)
    for row, (count, steps) in zip(rows, samples, strict=True):
        assert row == pytest.approx((steps * tick, -steps * tick), abs=tick / 10), count
        assert _whole_steps(count * tick, tick) == steps, count


# The rule is recorded on TradingView 2026-12-22: the whole part of the number, plus
# the fraction's count of ticks over 1.0 / tick. The numbers are our own: three tenths
# of a tick beside a multiple. Many results aren't the double nearest to the multiple.
@pytest.mark.parametrize("tick, samples", [
    (0.00001, (
        (101127.3, 1.0112700000000001),
        (102076.3, 1.0207600000000001),
        (103103.3, 1.0310300000000001),
        (12344.7, 0.12345000000000002),
    )),
    (0.00000001, (
        (160493801.3, 1.6049380100000001),
        (123456788.7, 1.2345678900000001),
    )),
    (0.000000001, (
        (1925925612.3, 1.9259256120000001),
        (2086419413.3, 2.0864194130000002),
        (123456788.7, 0.12345678900000001),
    )),
    (0.0001, (
        (10413.3, 1.0413000000000001),
        (10595.3, 1.0594999999999999),
        (12344.7, 1.2345),
    )),
    (0.0025, (
        (481.3, 1.2025000000000001),
        (494.3, 1.2349999999999999),
        (12344.7, 30.8625),
    )),
    (0.01, (
        (182.3, 1.8199999999999998),
        (481.3, 4.8100000000000005),
        (12344.7, 123.45),
    )),
    (5.0, (
        (481.3, 2405.0),
        (12344.7, 61725.0),
    )),
])
def test_the_last_bit_of_a_rounded_number(tick, samples):
    source = _HEADER + """pf_tick = math.round_to_mintick(close)
pf_requested = request.security(syminfo.tickerid, "1", math.round_to_mintick(close))
plot(pf_tick + pf_requested)
"""
    prices = [ticks * tick for ticks, _ in samples]
    rows = _native_values(source, [(x, x, x) for x in prices], ("pf_tick", "pf_requested"), tick=tick)
    for row, (_, wanted) in zip(rows, samples, strict=True):
        assert row == (wanted, wanted)


# The same rule with 1 / 10^digits in the tick's place, recorded on TradingView
# 2026-12-22. The numbers are our own. The count of all steps over 10^digits would
# give another last bit for the first two of each row.
@pytest.mark.parametrize("digits, samples", [
    (2, ((3.7778, 3.7800000000000002), (5.941, 5.9399999999999995), (2.345, 2.35))),
    (3, ((1.8861, 1.8860000000000001), (13.68097, 13.681000000000001), (0.4449, 0.445))),
    (4, ((4.97204, 4.9719999999999995), (13.15134, 13.151299999999999), (0.56784, 0.5678))),
])
def test_the_last_bit_of_a_number_rounded_to_digits(digits, samples):
    source = _HEADER + f"""pf_digits = math.round(close, {digits})
pf_negative = math.round(-close, {digits})
pf_requested = request.security(syminfo.tickerid, "1", math.round(close, {digits}))
plot(pf_digits + pf_negative + pf_requested)
"""
    rows = _native_values(source, [(x, x, x) for x, _ in samples],
                          ("pf_digits", "pf_negative", "pf_requested"))
    for row, (value, wanted) in zip(rows, samples, strict=True):
        assert row == (wanted, -wanted, wanted), value
        assert _bar_round(value, digits) == wanted


def test_an_order_at_a_rounded_price_stays_on_its_tick():
    """With seven digits and a tick this small, a wrong last bit moves the order
    one tick. The high of the second bar is the stop's own price."""
    source = _HEADER + """if bar_index == 0
    strategy.entry("buy", strategy.long, 1, stop = math.round_to_mintick(0.01000015))
pf_held = strategy.position_size
plot(pf_held)
"""
    assert 1_000_015 * 1e-8 > 0.01000015, "NOT COMPARED: the same last bit either way"
    rows = _native_values(source, (
        (0.01, 0.01, 0.01),
        (0.01000005, 0.01, 0.01000015),
        (0.01, 0.01, 0.01),
    ), ("pf_held",), tick=1e-8)
    assert [row[0] for row in rows] == [0, 1, 1]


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
