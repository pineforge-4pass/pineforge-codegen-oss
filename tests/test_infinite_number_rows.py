"""Native counter and array index results for missing and infinite numbers."""

from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_array_checked_access import _compile_and_run


INF = "math.exp(1000.0 + 0.0 * close)"
STEP_ERROR = "'step' in loop must be greater than zero"
INDEX_ERROR = "Division by zero encountered in the 'index' parameter of the 'array.get' function."


LOOP_DRIVER = r"""
#include <iostream>
int main() {
    Bar bars[8];
    for (int i = 0; i < 8; ++i)
        bars[i] = Bar{1.0, 1.0, 1.0, 1.0, 1.0, i * 3600000LL};
    GeneratedStrategy strategy;
    strategy.run(bars, 8, "60", "60");
    std::cout << strategy.last_error() << '\n' << strategy.finished
              << '\n' << strategy.observed;
}
"""


# Recorded on TradingView (2026-12-13): a continuing loop reached its break on pass seven.
@pytest.mark.parametrize("header, timeframe, expected", [
    pytest.param(f"0.0 to 3.0 by {INF}", None, 1, id="up-infinite-step"),
    pytest.param(f"3.0 to 0.0 by {INF}", None, 1, id="down-infinite-step"),
    pytest.param(f"0.0 to 0.0 by {INF}", None, 1, id="equal-infinite-step"),
    pytest.param(f"0.0 to {INF} by {INF}", None, 1, id="infinite-end-and-step"),
    pytest.param(f"3.0 to 0.0 by -{INF}", None, STEP_ERROR, id="negative-infinite-step"),
    pytest.param(f"0.0 to {INF} by 1", None, 7, id="infinite-end"),
    pytest.param(f"0.0 to {INF}", None, 7, id="infinite-end-default-step"),
    pytest.param(f"0.0 to -{INF} by 1", None, 7, id="negative-infinite-end"),
    pytest.param(f"0.0 to -{INF}", None, 7, id="negative-infinite-end-default-step"),
    pytest.param(f"{INF} to 3.0 by 1", None, 7, id="infinite-start"),
    pytest.param(f"-{INF} to 3.0 by 1", None, 7, id="negative-infinite-start"),
    pytest.param(f"{INF} to {INF} by 1", None, 0, id="equal-infinities"),
    pytest.param("0.0 to 3.0 by float(na)", None, 1, id="missing-step"),
    pytest.param("0.0 to float(na) by 1", None, 0, id="missing-end"),
    pytest.param("float(na) to 3.0 by 1", None, 0, id="missing-start"),
    pytest.param("0.0 to 3.0 by 1", None, 4, id="up-control"),
    pytest.param("3.0 to 0.0 by 1", None, 4, id="down-control"),
    pytest.param(f"0.0 to 3.0 by {INF}", "timeframe.period", 1, id="requested-same-up"),
    pytest.param(f"0.0 to 3.0 by {INF}", '"240"', 1, id="requested-higher-up"),
    pytest.param(f"3.0 to 0.0 by {INF}", '"240"', 1, id="requested-higher-down"),
    pytest.param(f"0.0 to {INF} by 1", '"240"', 7, id="requested-higher-infinite-end"),
    pytest.param("0.0 to 3.0 by 1", '"240"', 4, id="requested-higher-control"),
])
def test_float_loop_passes(header, timeframe, expected):
    pine = '//@version=6\nstrategy("Counter distance")\n'
    loop = f"""float acc = 0.0
for walkIndex = {header}
    acc += 1.0
    if acc == 7.0
        break
"""
    if timeframe is None:
        pine += loop + "float observed = acc\n"
    else:
        pine += "total() =>\n" + indent(loop, "    ") + "    acc\n"
        pine += f"float observed = request.security(syminfo.tickerid, {timeframe}, total())\n"
    pine += "finished = true\nplot(observed)\n"
    error, finished, count = run_emitted_tu(
        transpile(pine), LOOP_DRIVER, opt="-O2", label=header,
    ).splitlines()
    if expected == STEP_ERROR:
        assert error == STEP_ERROR
        assert finished == "0"
    else:
        assert error == ""
        assert finished == "1"
        assert float(count) == expected


ARRAY_DRIVER = r"""
#include <cmath>
#include <iostream>
#include <type_traits>
template <typename T> bool missing_value(T value) {
    if constexpr (std::is_floating_point_v<T>) return std::isnan(value);
    else return is_na(value);
}
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    std::cout << strategy.last_error() << '\n' << strategy.finished
              << '\n' << missing_value(strategy.observed);
}
"""


# Recorded on TradingView (2026-12-13): floor and ceil keep infinity, and a missing index reads na.
@pytest.mark.parametrize("element, declaration, access, expected", [
    pytest.param("float", "", f"array.get(values, math.floor({INF}))", INDEX_ERROR, id="floor"),
    pytest.param("float", "", f"array.get(values, math.ceil({INF}))", INDEX_ERROR, id="ceil"),
    # Recorded on TradingView (2026-12-13): int passes infinity to get and round gives na.
    pytest.param("float", "", f"array.get(values, int({INF}))", INDEX_ERROR, id="int-cast"),
    pytest.param("float", "", f"array.get(values, math.round({INF}))", None, id="round"),
    pytest.param("float", "", "array.get(values, na)", None, id="missing"),
    pytest.param("int", "int idx = int(na)", "values.get(idx)", None, id="int-int"),
    pytest.param("float", "int idx = int(na)", "values.get(idx)", None, id="float-int"),
    # Derived, not measured: a declared float NaN has the same representation as a missing double.
    pytest.param("int", "float idx = na", "values.get(idx)", None, id="int-float"),
    pytest.param("float", "float idx = na", "values.get(idx)", None, id="float-float"),
    # Derived, not measured: an infinite float index stops like the recorded infinite get index.
    pytest.param(
        "int", f"float idx = {INF}", "values.get(idx)", INDEX_ERROR, id="int-float-infinite",
    ),
    pytest.param(
        "float", f"float idx = {INF}", "values.get(idx)", INDEX_ERROR, id="float-float-infinite",
    ),
])
def test_array_get_index(element, declaration, access, expected):
    pine = f"""//@version=6
strategy("Checked read")
values = array.new<{element}>(3, 1)
{declaration}
{element} observed = {access}
finished = true
plot(observed)
"""
    error, finished, missing = _compile_and_run(transpile(pine) + ARRAY_DRIVER).splitlines()
    if expected is None:
        assert error == ""
        assert finished == "1"
        assert missing == "1"
    else:
        assert error == expected
        assert finished == "0"


# Derived, not measured: finite indices still truncate or round before the read.
@pytest.mark.parametrize("index", ["int(2.7)", "math.round(1.6)"])
def test_array_get_finite_index(index):
    pine = f"""//@version=6
strategy("Finite index")
values = array.from(10.0, 20.0, 30.0)
float observed = array.get(values, {index})
finished = true
plot(observed)
"""
    error, finished, value = run_emitted_tu(
        transpile(pine), LOOP_DRIVER, opt="-O2", label=index,
    ).splitlines()
    assert error == ""
    assert finished == "1"
    assert float(value) == 30.0
