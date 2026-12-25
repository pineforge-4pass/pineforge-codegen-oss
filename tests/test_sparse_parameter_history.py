"""A parameter and its local copy read the last call at or before bar i - N."""

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_i372_form_1 import FORWARDED_SESSION_SCRIPT


HELPER = """//@version=6
strategy("Sparse parameter history")
history(float x) =>
    y = x
    [x[1], x[2], y[1], y[2]]
"""

# Both contexts evaluate the same declaration, with no intervening helper.
# The default distinguishes a skipped call from the missing first history.
BODY = """take = bar_index >= 2 and (bar_index % 5 == 0 or bar_index % 5 == 1 or bar_index % 5 == 3)
[first, secondLag, copyFirst, copySecond] = switch
    take => history(bar_index)
    => [-2.0, -2.0, -2.0, -2.0]
"""

DRIVER = r"""
#include <iostream>
struct Observer : GeneratedStrategy {
    void row(const Bar& bar, double a, double b, double c, double d) {
        std::cout << bar.timestamp;
        for (double v : {a, b, c, d}) {
            if (is_na(v)) std::cout << " na";
            else std::cout << ' ' << v;
        }
        std::cout << '\n';
    }
    OBSERVE
};
int main() {
    std::vector<Bar> bars(64);
    for (int i = 0; i < 64; ++i)
        bars[i] = Bar{100, 101, 99, 100, 1, 1704067200000LL + 900000LL * i};
    Observer strategy;
    strategy.run(bars.data(), bars.size(), "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
}
"""


@pytest.mark.parametrize("context", [
    # measured on TradingView with owned scripts (2026-12-05)
    pytest.param("chart", id="chart"),
    # measured on TradingView with owned scripts (2026-12-05)
    pytest.param("requested", id="requested-hour"),
])
def test_history_counts_bars_across_skipped_calls(context):
    if context == "chart":
        source = HELPER + BODY + "plot(first)\n"
        observe = """void on_source_bar(const Bar& bar) override {
            GeneratedStrategy::on_source_bar(bar);
            row(bar, first, secondLag, copyFirst, copySecond);
        }"""
        minutes, count = 15, 64
    else:
        source = (HELPER + BODY
                  + '[p, q, r, s] = request.security(syminfo.tickerid, "60", '
                    '[first, secondLag, copyFirst, copySecond], '
                    'lookahead = barmerge.lookahead_off)\nplot(p)\n')
        observe = """void evaluate_security(int id, const Bar& bar, bool complete) override {
            GeneratedStrategy::evaluate_security(id, bar, complete);
            if (id == 0 && complete)
                row(bar, _req_sec_0_0, _req_sec_0_1, _req_sec_0_2, _req_sec_0_3);
        }"""
        minutes, count = 60, 16

    output = run_emitted_tu(transpile(source), DRIVER.replace("OBSERVE", observe),
                            opt="-O0", label=f"{context} parameter and local history")
    rows = [line.split() for line in output.splitlines()]
    assert [int(ts) for ts, *_ in rows] == [
        1_704_067_200_000 + i * minutes * 60_000 for i in range(count)]
    calls = [i for i in range(count) if i >= 2 and i % 5 in (0, 1, 3)]
    for i, (_, *values) in enumerate(rows):
        if i not in calls:
            assert values == ["-2"] * 4, (context, i, values)
            continue
        # At bar 8 the call on bar 6 was two bars back; the second previous
        # call was on bar 5. At bar 3 both lags have no prior argument.
        lags = [str(max((j for j in calls if j <= i - offset), default="na"))
                for offset in (1, 2)]
        assert values == lags + lags, (context, i, values, lags)


def _histories(parameter: str, body: str) -> int:
    """How many histories the C++ keeps for a function with this body."""
    cpp = transpile('//@version=6\nstrategy("Past of a copy")\n'
                    f"past({parameter}) =>\n{body}v = past(close * 2.0)\nplot(v)\n")
    return len(re.findall(r"^\s*Series<\w+> \w+", cpp, re.MULTILINE))


def test_a_plain_copy_of_a_number_parameter_keeps_no_history_of_its_own():
    of_the_parameter = _histories("float x", "    x[1] + x[2]\n")
    assert of_the_parameter > 0
    # The copy reads what the parameter keeps, alone and beside it.
    assert _histories("float x", "    y = x\n    y[1] + y[2]\n") == of_the_parameter
    assert _histories("float x", "    y = x\n    x[1] + y[2]\n") == of_the_parameter
    # What a line works out has a past of its own. So has the copy of a parameter
    # without a written type.
    assert _histories("float x", "    y = x + 1.0\n    x[1] + y[2]\n") == of_the_parameter + 1
    assert _histories("x", "    y = x\n    x[1] + y[2]\n") == of_the_parameter + 1


@pytest.mark.needs_reference_engine
def test_forwarded_session_calls_preserve_the_fraction():
    """Read the three results after the strategy processes a synthetic bar."""
    driver = r"""
#include <iomanip>
#include <iostream>
int main() {
    Bar bar{100, 101, 99, 100, 1, 1704067200000LL};
    GeneratedStrategy strategy;
    strategy.run(&bar, 1, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << std::setprecision(17)
              << strategy.a << ' ' << strategy.b << ' ' << strategy.c << '\n';
}
"""
    output = run_emitted_tu(transpile(FORWARDED_SESSION_SCRIPT), driver,
                            opt="-O0", label="forwarded session arguments")
    assert output.split() == ["1", "1.5", "2"]


FORWARDED_HISTORY_SCRIPT = """//@version=6
strategy("Untyped parameter", overlay=true)
var float base = 0.0
base := 1.0
size(x) => x + base[1]
wrap(y) => size(y)
a = wrap(1)
b = wrap(1.5)
d = size(close)
if bar_index > 1 and close > open
    strategy.entry("L", strategy.long, qty=b)
"""


def _run_forwarded_history(source, first="a", second="b"):
    driver = rf"""
#include <iomanip>
#include <iostream>
int main() {{
    std::vector<Bar> bars(2);
    for (int i = 0; i < 2; ++i)
        bars[i] = Bar{{100, 101, 99, 100, 1, 1704067200000LL + 900000LL * i}};
    GeneratedStrategy strategy;
    strategy.run(bars.data(), bars.size(), "15", "15");
    if (!strategy.last_error().empty()) {{
        std::cerr << strategy.last_error();
        return 1;
    }}
    std::cout << std::setprecision(17)
              << strategy.{first} << ' ' << strategy.{second} << '\n';
}}
"""
    output = run_emitted_tu(transpile(source), driver,
                            opt="-O0", label="forwarded arguments with global history")
    return output.split()


# Derived, not measured: on the second bar base[1] is 1.0, so size adds
# 1.0 to both forwarded arguments, regardless of call order or context.
def test_forwarded_global_history_integer_first():
    assert _run_forwarded_history(FORWARDED_HISTORY_SCRIPT) == ["2", "2.5"]


def test_forwarded_global_history_float_first():
    source = FORWARDED_HISTORY_SCRIPT.replace(
        "a = wrap(1)\nb = wrap(1.5)", "b = wrap(1.5)\na = wrap(1)",
    )
    assert _run_forwarded_history(source) == ["2", "2.5"]


def test_forwarded_global_history_in_request_security():
    source = FORWARDED_HISTORY_SCRIPT.replace(
        "a = wrap(1)\nb = wrap(1.5)",
        "[ra, rb] = request.security(syminfo.tickerid, timeframe.period, [wrap(1), wrap(1.5)])",
    ).replace("qty=b", "qty=rb")
    assert _run_forwarded_history(source, "ra", "rb") == ["2", "2.5"]
