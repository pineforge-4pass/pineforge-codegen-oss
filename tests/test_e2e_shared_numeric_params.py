"""An untyped parameter keeps the fraction in either call order."""

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu, skip_if_no_engine_lib


def _averaging_helpers(bottom):
    # Each call reaches f0 on 128 paths through these seven levels.
    # Averaging two equal values at every level keeps the input observable.
    return f"f0(x) => {bottom}\n" + "".join(
        f"f{k}(x) => (f{k - 1}(x) + f{k - 1}(x)) / 2.0\n"
        for k in range(1, 8)
    )


@pytest.fixture(params=["int-first", "float-first"])
def shared_script(request):
    helpers = _averaging_helpers("x * 1.0")
    calls = ["whole = f7(1)\n", "actual = f7(1.5)\n"]
    if request.param == "float-first":
        calls.reverse()
    return (
        '//@version=6\nstrategy("Shared numbers")\n'
        + helpers + "".join(calls)
        + 'plot(actual)\nif bar_index == 2\n    strategy.entry("L", strategy.long, qty=whole)\n'
    )


def test_a_whole_number_and_a_fraction_have_a_body_each(shared_script):
    cpp = transpile(shared_script)
    # One call gives ``x`` a fraction, so a double holds it in both bodies (quirk 9 in
    # docs/reference/known-codegen-quirks.md).
    assert re.findall(r"double f7_cs\d\((\w+) x\) \{", cpp) == ["double", "double"]


def _bodies_of_leaf(calls, *, params="x, y"):
    helpers = "".join(
        f"f{k}() => f{k - 1}() + f{k - 1}()\n" for k in range(1, 7)
    )
    cpp = transpile(
        '//@version=6\nstrategy("Shared result")\n'
        f'leaf({params}) => y\n'
        f'f0() => {calls}\n'
        + helpers
        + 'if bar_index == 2\n    strategy.entry("L", strategy.long, qty=f6())\n'
    )
    return re.findall(r"^    (\w+) leaf_cs\d\((\w+) x, (\w+) y\) \{$", cpp, re.M)


@pytest.mark.parametrize("params, last_call", [
    ("x, y", "leaf(y=2.5, x=1)"),
    ("x, y=2.5", "leaf(1)"),
], ids=["named", "default"])
def test_each_mixture_of_whole_numbers_and_fractions_has_its_body(params, last_call):
    # The leaf returns the last slot directly, so the third body gives a fraction.
    # Each slot gets one from some call, and a double holds it in every body (quirk 9
    # in docs/reference/known-codegen-quirks.md).
    bodies = _bodies_of_leaf(f"leaf(1, 2) + leaf(1.5, 2) + {last_call}", params=params)
    assert bodies == [("double", "double", "double")] * 3


def test_a_condition_beside_numbers_has_its_own_body():
    # A condition is no number, so ``x`` has the type of each call. ``y`` gets a fraction.
    bodies = _bodies_of_leaf("leaf(1, 2) + leaf(1.5, 2.5) + leaf(true, 2)")
    assert bodies == [
        ("double", "int64_t", "double"), ("double", "double", "double"),
        ("double", "bool", "double")]


def test_a_forwarded_call_has_the_types_of_its_bound_arguments():
    # The callers have one mixture of their own; they forward a float to b
    # and an explicit integer conversion to a. The int
    # of a float has 64 bits (recorded on TradingView: test_int_cast_wide.py).
    cpp = transpile(
        '//@version=6\nstrategy("Shared slots")\n'
        'leaf(a, b, c) => b\n'
        'directValue = leaf(1, 2, 3)\n'
        + _averaging_helpers("leaf(b=x, a=int(x), c=3.5) * 1.0")
        + 'actual = f7(1.5)\n'
        'if bar_index == 2\n    strategy.entry("L", strategy.long, qty=actual + directValue)\n'
    )
    assert "double leaf_cs1(int64_t a, double b, double c)" in cpp


def test_a_call_on_many_paths_preserves_the_fraction(shared_script):
    skip_if_no_engine_lib()
    output = run_emitted_tu(
        transpile(shared_script),
        r"""
#include <iostream>

int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bar{10.0, 11.0, 9.0, 10.0, 1.0, 60000LL};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.actual << '\n';
}
""",
        opt="-O0", label="shared numeric parameter",
    )
    # Derived, not measured: averaging 1.5 with itself gives 1.5.
    assert output.strip() == "1.5"


def test_a_leaf_preserves_a_forwarded_fraction():
    # The direct call hands the leaf a whole number.
    # The float reaches it only through its callers, never directly.
    cpp = transpile(
        '//@version=6\nstrategy("Shared forwarding")\n'
        'leaf(value) => value\n'
        'directValue = leaf(1)\n'
        + _averaging_helpers("leaf(x) * 1.0")
        + 'wholeValue = f7(1)\n'
        'chartValue = f7(1.5)\n'
        'requestedValue = request.security(syminfo.tickerid, timeframe.period, f7(1.5))\n'
        'if bar_index == 2\n'
        '    strategy.entry("L", strategy.long, qty=chartValue + requestedValue + wholeValue + directValue)\n'
    )
    output = run_emitted_tu(
        cpp,
        r"""
#include <iostream>

int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bar{10.0, 11.0, 9.0, 10.0, 1.0, 1743465600000LL};
    strategy.run(&bar, 1, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.directValue << ' ' << strategy.wholeValue << ' '
              << strategy.chartValue << ' ' << strategy.requestedValue << '\n';
}
""",
        opt="-O0", label="shared numeric forwarding",
    )
    direct, whole, chart, requested = map(float, output.split())
    assert (direct, whole) == (1, 1)
    assert chart == 1.5
    assert requested == 1.5
