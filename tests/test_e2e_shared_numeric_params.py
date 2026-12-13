"""A shared untyped parameter keeps the fraction in either call order."""

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._compile import run_emitted_tu, skip_if_no_engine_lib


def _averaging_helpers(bottom):
    # Two calls through seven levels would need 256 copies of f0.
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


def test_shared_parameter_accepts_a_fraction(shared_script):
    cpp = transpile(shared_script)
    assert "double f7(double x)" in cpp


def _shared_leaf(calls, *, params="x, y"):
    helpers = "".join(
        f"f{k}() => f{k - 1}() + f{k - 1}()\n" for k in range(1, 7)
    )
    return transpile(
        '//@version=6\nstrategy("Shared result")\n'
        f'leaf({params}) => y\n'
        f'f0() => {calls}\n'
        + helpers
        + 'if bar_index == 2\n    strategy.entry("L", strategy.long, qty=f6())\n'
    )


@pytest.mark.parametrize("params, last_call", [
    ("x, y", "leaf(y=2.5, x=1)"),
    ("x, y=2.5", "leaf(1)"),
], ids=["named", "default"])
def test_later_conflicts_widen_each_shared_parameter_and_its_result(params, last_call):
    # The second and third calls need different slots widened. The leaf
    # returns the last slot directly, so its first int result must widen too.
    cpp = _shared_leaf(f"leaf(1, 2) + leaf(1.5, 2) + {last_call}", params=params)
    assert "double leaf(double x, double y)" in cpp


def test_a_non_numeric_conflict_keeps_the_first_type_for_that_slot():
    cpp = _shared_leaf("leaf(1, 2) + leaf(1.5, 2.5) + leaf(true, 2)")
    assert "double leaf(int x, double y)" in cpp


def test_shared_forwarding_uses_the_bound_argument_type():
    # Only c triggers sharing. The callers have no conflicts of their own;
    # they forward a float to b and an explicit integer conversion to a.
    cpp = transpile(
        '//@version=6\nstrategy("Shared slots")\n'
        'leaf(a, b, c) => b\n'
        'directValue = leaf(1, 2, 3)\n'
        + _averaging_helpers("leaf(b=x, a=int(x), c=3.5) * 1.0")
        + 'actual = f7(1.5)\n'
        'if bar_index == 2\n    strategy.entry("L", strategy.long, qty=actual + directValue)\n'
    )
    assert "double leaf(int a, double b, double c)" in cpp


def test_shared_call_preserves_the_fraction(shared_script):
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


def test_shared_leaf_preserves_forwarded_fraction():
    # A direct call types both the leaf's parameter and its result as int.
    # The float reaches it only through the shared bodies, never directly.
    result = transpile_full(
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
    assert any(d.code == "PF-W2001" for d in result["diagnostics"])
    output = run_emitted_tu(
        result["cpp"],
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
