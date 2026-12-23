"""Issue #431: admit seconds-to-timeframe conversion and emit a string."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import timeframe_from_seconds as conversion
from pineforge_codegen.errors import CompileError


_HEADER = '//@version=6\nstrategy("Timeframe conversion")\n'

# TradingView, measured 2026-11-28, in the order measured; the trailing
# comments number the rows from zero. Pairs are (from_seconds input, decoded
# string) or (in_seconds input, decoded integer). Keep the repeated controls.
_MEASURED = (
    (30, "30S"), (900, "15"), (3600, "60"), (86_400, "1D"),          # 0–3
    (604_800, "1W"), (1, "1S"), (2, "5S"), (5, "5S"),               # 4–7
    (6, "10S"), (45, "1"), (46, "1"), (59, "1"),                    # 8–11
    (60, "1"), (61, "2"), (86_340, "1439"), (86_341, "1440"),        # 12–15
    (86_399, "1440"), (86_401, "2D"), (518_400, "6D"), (518_401, "7D"),
    (604_799, "7D"), (604_801, "8D"), (1_209_600, "2W"), (2_592_000, "30D"),
    (2_592_001, "31D"), (2_600_000, "31D"), (2_627_999, "31D"), (2_628_000, "31D"),
    (2_628_001, "31D"), (2_628_002, "31D"), (2_628_003, "1M"), (2_628_004, "31D"),
    (2_678_400, "31D"), (5_256_000, "61D"), (5_256_001, "61D"), (5_256_006, "2M"),
    (31_449_600, "52W"), (31_449_601, "365D"), (31_500_000, "365D"), (31_535_999, "365D"),
    (31_536_000, "12M"), (31_536_001, "12M"), (31_536_036, "12M"), (31_536_037, "12M"),
    (31_622_399, "12M"), (31_622_400, "12M"), (31_622_401, "12M"), (63_072_000, "12M"),
    ("1D", 86_400), ("1W", 604_800), ("1M", 2_628_003), ("2M", 5_256_006),  # 48–51
    ("12M", 31_536_036), ("365D", 31_536_000), ("52W", 31_449_600),           # 52–54
    # 55–59: substitute the TV integer in the outer call; the pinned engine
    # cannot supply the inner month duration. Offsets are +1 and -1 in 58–59.
    (2_628_003, "1M"), (5_256_006, "2M"), (31_536_036, "12M"),
    (2_628_004, "31D"), (2_628_002, "31D"),
    (900, "15"), (604_800, "1W"), ("60", 3600), (30, "30S"),         # 60–63
)


# TradingView, recorded 2026-12-23. A number with decimals written in the call
# is refused there; a quotient of whole numbers is taken and keeps its fraction.
_QUOTIENTS = (
    (1, 10, "1S"), (9, 10, "1S"), (3, 2, "5S"), (61, 2, "1"), (454, 10, "1"),
    (599, 10, "1"), (121, 2, "2"), (181, 2, "2"), (1199, 10, "2"),
    (35_999, 10, "60"), (36_004, 10, "61"), (36_007, 10, "61"),
    (172_799, 2, "1440"), (172_801, 2, "2D"), (1_209_601, 2, "8D"),
    (5_256_007, 2, "31D"), (900, 2, "8"), (900, 7, "3"), (900, 11, "2"),
)


def _from_seconds_cases():
    for row, (argument, decoded) in enumerate(_MEASURED):
        if isinstance(argument, int):
            yield f"measured-row-{row}-input-{argument}", argument, decoded
        elif argument.endswith("M"):
            # 50–52 measured the other direction. Use TV's seconds as input;
            # this does not assert that the engine can produce those seconds.
            yield f"measured-row-{row}-seconds-of-{argument}", decoded, argument
    # TradingView, measured 2026-11-28: zero and minus one both give "1S".
    yield "measured-zero", 0, "1S"
    yield "measured-minus-one", -1, "1S"
    yield "untaped-15", 15, "15S"  # Recorded on TradingView 2026-12-14
    yield "untaped-31", 31, "1"  # Recorded on TradingView 2026-12-14
    yield "untaped-44", 44, "1"  # Recorded on TradingView 2026-12-14
    yield "unmeasured-1209599", 1_209_599, "14D"  # Recorded on TradingView 2026-12-14
    # Recorded on TradingView: 5255999 seconds reads 61D in both literal and series calls.
    yield "unmeasured-5255999", 5_255_999, "61D"
    yield "unmeasured-7884000", 7_884_000, "92D"  # Recorded on TradingView 2026-12-14
    yield "unmeasured-7884009", 7_884_009, "3M"  # Recorded on TradingView 2026-12-14
    yield "unmeasured-31449599", 31_449_599, "364D"  # Recorded on TradingView 2026-12-14


_FROM_SECONDS = tuple(_from_seconds_cases())


@pytest.mark.parametrize("seconds,expected", [
    pytest.param(seconds, expected, id=slot)
    for slot, seconds, expected in _FROM_SECONDS if seconds >= 0
])
def test_literal_seconds_emit_a_timeframe_string(seconds, expected):
    cpp = transpile(_HEADER + f"tf = timeframe.from_seconds(seconds = {seconds})\n")
    assert f'tf = std::string("{expected}");' in cpp


def test_exact_month_rule_follows_month_duration(monkeypatch):
    month = 2_630_000
    monkeypatch.setattr(conversion, "_MONTH", month)
    convert = conversion.timeframe_from_seconds
    assert (convert(month), convert(2 * month)) == ("1M", "2M")
    cpp = transpile(_HEADER + "tf = timeframe.from_seconds(bar_index + 1)\n")
    assert f"std::fmod(_pf_seconds, {month}) == 0" in cpp
    assert f'_pf_period({month}, "M")' in cpp


def test_series_seconds_are_lowered_to_a_string():
    cpp = transpile(
        _HEADER + "tf = timeframe.from_seconds(seconds = bar_index + 1)\n"
        'withUnit = tf + "!"\n'
    )
    assert "std::string tf" in cpp
    _, call = cpp.split("tf = ::_pf_timeframe_from_seconds(", 1)
    assert "pine_bar_index()" in call.split(";\n", 1)[0]


def test_computed_request_registers_both_converted_timeframes():
    cpp = transpile(
        _HEADER
        + "tf = timeframe.from_seconds(close > open ? 604799 : 604800)\n"
        + "requested = request.security(syminfo.tickerid, tf, close)\n"
    )
    assert 'register_security_eval(0, "7D",' in cpp
    assert 'register_security_eval(1, "1W",' in cpp


@pytest.mark.parametrize("seconds,parts,expected", _QUOTIENTS)
def test_a_quotient_as_a_requests_timeframe_keeps_its_fraction(seconds, parts, expected):
    cpp = transpile(
        _HEADER + f"tf = timeframe.from_seconds({seconds} / {parts})\n"
        "requested = request.security(syminfo.tickerid, tf, close)\n")
    # expectation corrected: the period as a fixed text -> the call that gives it, because
    # the program works a quotient out before its first bar. The rule gives the recorded
    # period, and the next test runs this call for each quotient.
    assert conversion.timeframe_from_seconds(seconds / parts) == expected
    quotient = f"((double)({seconds}) / (double)({parts}))"
    assert f"register_security_eval(0, ::_pf_timeframe_from_seconds({quotient})," in cpp


@pytest.mark.parametrize("optimization", ["-O0", "-O2"])
def test_timeframe_from_seconds_helper_compiles_and_runs(optimization):
    from tests._compile import run_emitted_tu

    # bar_index is zero on our one bar. The literal test above folds; these
    # calls reach the emitted helper for every row, regardless of the literal.
    rows = [
        (slot, f"timeframe.from_seconds(bar_index + ({seconds}))", expected)
        for slot, seconds, expected in _FROM_SECONDS
    ]
    rows.extend([
        # TradingView, measured 2026-11-28: a literal minus one, and int(na).
        ("measured-minus-one-literal", "timeframe.from_seconds(-1)", "1S"),
        ("measured-int-na", "timeframe.from_seconds(int(na))", "0D"),
        # Same supported missing argument without the cast; only int(na) was taped.
        ("bare-na", "timeframe.from_seconds(na)", "0D"),
        # An int to TradingView's type check (receipt tacarriers-2302 in
        # for_counter_headers/tradingview_quantities.json); 60 seconds are a minute.
        ("median-of-ints", "timeframe.from_seconds(ta.median(60, 1))", "1"),
        ("measured-zero-of-two", "timeframe.from_seconds(bar_index / 2)", "1S"),
    ])
    for seconds, parts, expected in _QUOTIENTS:
        rows += [
            (f"measured-{seconds}-by-{parts}",
             f"timeframe.from_seconds((bar_index + {seconds}) / {parts})", expected),
            (f"measured-{seconds}-by-{parts}-written",
             f"timeframe.from_seconds({seconds} / {parts})", expected),
        ]
    # Exercise the direct in_seconds controls that do not need the engine's month fix.
    for row, (argument, decoded) in enumerate(_MEASURED):
        if isinstance(argument, str) and not argument.endswith("M"):
            rows.append((
                f"measured-row-{row}-in-seconds-{argument}",
                f'timeframe.in_seconds("{argument}")',
                decoded,
            ))
    source = _HEADER + "".join(f"row{i} = {expr}\n" for i, (_, expr, _) in enumerate(rows))
    prints = [f'    std::cout << "{slot}=" << strategy.row{i} << "\\n";'
              for i, (slot, _, _) in enumerate(rows)]
    driver = r'''
#include <iomanip>
#include <iostream>
#include <limits>
#include <vector>
int main() {
    std::vector<pineforge::Bar> bars(1);
    bars[0].open = bars[0].high = bars[0].low = bars[0].close = 100.0;
    bars[0].volume = 1.0;
    bars[0].timestamp = 1704067200000LL;
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 1;
    }
    std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
''' + "\n".join(prints) + "\n}\n"
    output = run_emitted_tu(
        transpile(source),
        driver,
        opt=optimization,
        label="timeframe.from_seconds",
    )
    actual = output.splitlines()
    assert len(actual) == len(rows), (
        f"NOT COMPARED: expected {len(rows)} output rows, received {len(actual)}"
    )
    assert actual == [f"{slot}={expected}" for slot, _, expected in rows]


def test_half_a_second_reaches_the_rounding():
    """A whole number divided by a whole number is an int for TradingView and
    keeps its half. It took these calls and returned a text of 2, 1 and 1
    characters for 3 / 2, 61 / 2 and 121 / 2, and texts of 6 characters
    together for a counter of 2, 3 and 4 divided by 2."""
    from tests._compile import run_emitted_tu

    source = _HEADER + (
        "together = 0\n"
        "step = 2\n"
        "while step <= 4\n"
        "    together += str.length(timeframe.from_seconds(step / 2))\n"
        "    step += 1\n"
        "half(seconds) => str.length(timeframe.from_seconds(seconds / 2))\n"
        "row0 = str.length(timeframe.from_seconds(3 / 2))\n"
        "row1 = str.length(timeframe.from_seconds(61 / 2))\n"
        "row2 = str.length(timeframe.from_seconds(121 / 2))\n"
        "row3 = together\n"
        "row4 = half(61)\n"
    )
    driver = r'''
#include <iostream>
#include <vector>
int main() {
    std::vector<pineforge::Bar> bars(1);
    bars[0].open = bars[0].high = bars[0].low = bars[0].close = 100.0;
    bars[0].volume = 1.0;
    bars[0].timestamp = 1704067200000LL;
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "60", "60");
    std::cout << strategy.last_error() << strategy.row0 << " " << strategy.row1 << " "
              << strategy.row2 << " " << strategy.row3 << " " << strategy.row4 << "\n";
}
'''
    assert run_emitted_tu(transpile(source), driver, opt="-O0").split() == [
        "2", "1", "1", "6", "1"]


@pytest.mark.parametrize(("arguments", "message"), [
    ("", "is missing its argument 'seconds'"),
    ("900, 1800", "takes at most 1 arguments"),
    ("timeframe = 900", "unknown keyword argument 'timeframe'"),
    ('"900"', "with an argument of type string for int parameter 'seconds'"),
    ("900.5", "with an argument of type float for int parameter 'seconds'"),
    # A mean is a float, whatever it is made from.
    ("math.avg(60, 120)", "with an argument of type float for int parameter 'seconds'"),
])
def test_invalid_seconds_call_names_the_signature_problem(arguments, message):
    with pytest.raises(CompileError) as caught:
        transpile(_HEADER + f"tf = timeframe.from_seconds({arguments})\n")
    error, = caught.value.diagnostics
    assert error.code.startswith("PF-E")
    assert error.location.line == 3
    assert "timeframe.from_seconds" in error.message
    assert message in error.message


def test_only_a_script_with_from_seconds_gets_its_function():
    without = transpile(
        _HEADER
        + 'secondsCount = timeframe.in_seconds(timeframe = "15")\n'
        + 'if timeframe.change("1D") and secondsCount > 0\n'
        + '    strategy.entry("L", strategy.long)\n'
    )
    assert "_pf_timeframe_from_seconds" not in without and "_pf_seconds" not in without
    with_it = transpile(_HEADER + "tf = timeframe.from_seconds(bar_index + 1)\n")
    assert with_it.count("static inline std::string _pf_timeframe_from_seconds(") == 1
