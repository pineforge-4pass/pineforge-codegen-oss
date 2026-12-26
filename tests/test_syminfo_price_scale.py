"""``syminfo.pricescale`` and ``syminfo.minmove`` are the run's two numbers.

A run supplies them in ``syminfo_metadata``. A run that supplies neither
reads na, as with ``syminfo.mincontract``. A price that ``format.mintick``
writes has as many places as the scale.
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


# The second pattern is known only while the script runs.
PRICE_TEXT = """//@version=6
strategy("price text")
string pattern = close > 0 ? format.mintick : "#"
named = str.tostring(1.5, format.mintick)
chosen = str.tostring(1.5, pattern)
"""

PRICE_TEXT_DRIVER = r"""
#include <iostream>

int main() {
    const pineforge::Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 1743465600000LL};
    GeneratedStrategy strategy;
    strategy.set_syminfo_mintick(0.1);
    SUPPLY
    strategy.run(&bar, 1, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << strategy.named << ' ' << strategy.chosen;
}
"""


@pytest.mark.parametrize("supply,expected", (
    # A tick of 0.1 is ten units of a scale of 100, which has two places.
    pytest.param(
        'strategy.set_syminfo_metadata("pricescale", 100);', "1.50 1.50", id="supplied"),
    # The tick alone has one.
    pytest.param("", "1.5 1.5", id="not-supplied"),
))
def test_a_price_text_has_the_places_of_the_scale(supply, expected):
    assert run_emitted_tu(
        transpile(PRICE_TEXT), PRICE_TEXT_DRIVER.replace("SUPPLY", supply), opt="-O0",
        label="price text") == expected
