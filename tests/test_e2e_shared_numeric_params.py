"""A shared untyped parameter keeps the fraction in either call order."""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu, skip_if_no_engine_lib


@pytest.fixture(params=["int-first", "float-first"])
def shared_script(request):
    # Two calls through seven levels would need 256 copies of the leaf.
    # Averaging two equal values at every level keeps the input observable.
    helpers = "f0(x) => x * 1.0\n" + "".join(
        f"f{k}(x) => (f{k - 1}(x) + f{k - 1}(x)) / 2.0\n"
        for k in range(1, 8)
    )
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


def _shared_leaf(calls):
    helpers = "".join(
        f"f{k}() => f{k - 1}() + f{k - 1}()\n" for k in range(1, 7)
    )
    return transpile(
        '//@version=6\nstrategy("Shared result")\n'
        'leaf(x, y) => y\n'
        f'f0() => {calls}\n'
        + helpers
        + 'if bar_index == 2\n    strategy.entry("L", strategy.long, qty=f6())\n'
    )


def test_later_conflicts_widen_each_shared_parameter_and_its_result():
    # The second and third calls need different slots widened. The leaf
    # returns the last slot directly, so its first int result must widen too.
    cpp = _shared_leaf("leaf(1, 2) + leaf(1.5, 2) + leaf(y=2.5, x=1)")
    assert "double leaf(double x, double y)" in cpp


def test_a_non_numeric_conflict_keeps_the_first_type_for_that_slot():
    cpp = _shared_leaf("leaf(1, 2) + leaf(1.5, 2.5) + leaf(true, 2)")
    assert "double leaf(int x, double y)" in cpp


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
