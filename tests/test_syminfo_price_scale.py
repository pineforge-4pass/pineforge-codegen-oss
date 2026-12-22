"""``syminfo.pricescale`` and ``syminfo.minmove`` are the run's two numbers.

A run supplies them in ``syminfo_metadata``. A run that supplies neither
reads na, as with ``syminfo.mincontract``.
"""

import math

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._e2e import same


SOURCE = """//@version=6
strategy("price scale")
scale_read = syminfo.pricescale
move_read = syminfo.minmove
price_read = math.round(close * syminfo.pricescale) / syminfo.pricescale
scale_req = request.security(syminfo.tickerid, timeframe.period, syminfo.pricescale)
move_req = request.security(syminfo.tickerid, timeframe.period, syminfo.minmove)
price_req = request.security(syminfo.tickerid, timeframe.period, math.round(close * syminfo.pricescale) / syminfo.pricescale)
"""

# One made-up bar with close 12.3456.
DRIVER = r"""
#include <iomanip>
#include <iostream>

int main() {
    const pineforge::Bar bar{12.0, 13.0, 11.0, 12.3456, 1.0, 1743465600000LL};
    GeneratedStrategy strategy;
    SUPPLY
    strategy.run(&bar, 1, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << std::setprecision(17)
              << strategy.scale_read << ' ' << strategy.move_read << ' '
              << strategy.price_read << ' ' << strategy.scale_req << ' '
              << strategy.move_req << ' ' << strategy.price_req << '\n';
}
"""


@pytest.mark.parametrize("supply,expected", (
    # 12.3456 * 100 = 1234.56, rounded 1235, and 1235 / 100 = 12.35.
    pytest.param(
        'strategy.set_syminfo_metadata("pricescale", 100);\n'
        '    strategy.set_syminfo_metadata("minmove", 25);',
        (100, 25, 12.35, 100, 25, 12.35), id="supplied"),
    pytest.param("", (math.nan,) * 6, id="not-supplied"),
))
def test_the_run_supplies_pricescale_and_minmove(supply, expected):
    output = run_emitted_tu(
        transpile(SOURCE), DRIVER.replace("SUPPLY", supply), opt="-O0",
        label="price scale")
    got = [float(value) for value in output.split()]
    assert len(got) == len(expected) and all(map(same, got, expected)), got
