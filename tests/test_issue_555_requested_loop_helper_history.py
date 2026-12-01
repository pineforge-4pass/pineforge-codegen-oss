# Expected values follow TradingView's measured rule for this shape, with synthetic arguments.
# See tests/fixtures/request_replay_tv/README.md (R-A).

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import run_emitted_tu


_HELPERS = """//@version=6
strategy("Loop helper argument history")
f(x) => x[1]
g(int k) =>
    float r = na
    float out = na
    for i = 0 to 2
        if bar_index % 2 == 0
            r := f(time / 900000.0 * 10.0 + i)
            if i == k
                out := r
    out
"""

_REQUESTED = _HELPERS + """p0 = request.security(syminfo.tickerid, timeframe.period, g(0))
p1 = request.security(syminfo.tickerid, timeframe.period, g(1))
p2 = request.security(syminfo.tickerid, timeframe.period, g(2))
plot(p2)
"""

_CHART = _HELPERS + """p0 = g(0)
p1 = g(1)
p2 = g(2)
plot(p2)
"""

# Each row gives the bar's opening time and the value common to p0, p1 and p2.
# Bar 0 calls but has no prior entry. Bars 2, 4 and 6 read the final
# argument (i = 2) from bars 0, 2 and 4, respectively.
_EXPECTED = (
    (1_704_067_200_000, None),
    (1_704_068_100_000, None),
    (1_704_069_000_000, 18_934_082),
    (1_704_069_900_000, None),
    (1_704_070_800_000, 18_934_102),
    (1_704_071_700_000, None),
    (1_704_072_600_000, 18_934_122),
    (1_704_073_500_000, None),
)

_DRIVER = r"""
#include <cmath>
#include <iomanip>
#include <iostream>
#include <type_traits>
#include <vector>

template <class T> static void pf_test_print_value(const T& value) {
    double current;
    if constexpr (std::is_arithmetic_v<T>) current = static_cast<double>(value);
    else current = static_cast<double>(value[0]);
    if (std::isnan(current)) std::cout << " na";
    else std::cout << ' ' << current;
}

int main() {
    const std::vector<pineforge::Bar> bars = {@BARS@};
    std::cout << std::setprecision(17);
    for (std::size_t count = 1; count <= bars.size(); ++count) {
        GeneratedStrategy strategy;
        strategy.run(bars.data(), count, "15", "15");
        if (!strategy.last_error().empty()) {
            std::cerr << strategy.last_error() << '\n';
            return 1;
        }
        std::cout << bars[count - 1].timestamp;
        pf_test_print_value(strategy.p0);
        pf_test_print_value(strategy.p1);
        pf_test_print_value(strategy.p2);
        std::cout << '\n';
    }
    return 0;
}
"""


@pytest.mark.parametrize("source", [
    pytest.param(_REQUESTED, id="requested-payload"),
    pytest.param(_CHART, id="chart-twin"),
])
def test_loop_helper_argument_history(source):
    times = [timestamp for timestamp, _ in _EXPECTED]
    bars = ",\n".join(f"pineforge::Bar{{10, 11, 9, 10, 1, {t}LL}}" for t in times)
    output = run_emitted_tu(
        transpile(source), _DRIVER.replace("@BARS@", bars),
        opt="-O2", label="loop helper argument history",
    )
    rows = [line.split() for line in output.splitlines()]
    widths = [len(row) for row in rows]
    assert widths == [4] * len(times), (
        f"NOT COMPARED: expected {len(times)} rows of width 4, received widths {widths}"
    )
    received_times = [row[0] for row in rows]
    assert received_times == [str(t) for t in times], (
        f"NOT COMPARED: expected opening times {times}, received {received_times}"
    )
    for (_, *cells), (timestamp, expected) in zip(rows, _EXPECTED):
        actual = tuple(None if cell == "na" else float(cell) for cell in cells)
        assert actual == (expected,) * 3, (timestamp, actual, expected)


def test_unconditional_loop_call_keeps_the_refusal():
    source = """//@version=6
strategy("Loop helper argument history")
f(x) => x[1]
g(int k) =>
    float r = na
    float out = na
    for i = 0 to 2
        r := f(time / 900000.0 * 10.0 + i)
        if i == k
            out := r
    out
p0 = request.security(syminfo.tickerid, timeframe.period, g(0))
plot(p0)
"""
    with pytest.raises(
        CompileError,
        match=r"request\.security helper-parameter history currently requires "
        r"a direct OHLC/time bar-series binding",
    ):
        transpile(source)
