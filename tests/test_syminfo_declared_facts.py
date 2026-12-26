"""A fact of the symbol is what the run declares for it, by its Pine name.

Five of these facts are texts. The expiration date is a time in milliseconds:
it needs 64 bits wherever it goes. The analysts are counted in numbers. A run
that declares none reads na, as with ``syminfo.pricescale``.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


SOURCE = """//@version=6
strategy("facts of the symbol")
named(string words) => words
moved(int moment) => moment
root_read = syminfo.root
contract_read = syminfo.current_contract
isin_read = syminfo.isin
sector_read = syminfo.sector
industry_moved = named(syminfo.industry)
sector_requested = request.security(syminfo.tickerid, timeframe.period, syminfo.sector)
date_read = syminfo.expiration_date
date_moved = moved(syminfo.expiration_date)
date_cast = int(syminfo.expiration_date)
dates = array.from(syminfo.expiration_date)
date_kept = dates.get(0)
date_requested = request.security(syminfo.tickerid, timeframe.period, syminfo.expiration_date)
days_left = (syminfo.expiration_date - time) / 86400000
strong_buys = syminfo.recommendations_buy_strong
strong_sells = syminfo.recommendations_sell_strong
estimates = syminfo.target_price_estimates
"""
READS = (
    "root_read", "contract_read", "isin_read", "sector_read", "industry_moved",
    "sector_requested", "date_read", "date_moved", "date_cast", "date_kept",
    "date_requested", "days_left", "strong_buys", "strong_sells", "estimates",
)

DRIVER = r"""
#include <iomanip>
#include <iostream>

template <class T> static void show(const T& value) {
    if (pineforge::is_na(value)) std::cout << "na\n";
    else std::cout << std::setprecision(17) << value << '\n';
}

int main() {
    const pineforge::Bar bar{12.0, 13.0, 11.0, 12.0, 1.0, 1743465600000LL};
    GeneratedStrategy strategy;
    SUPPLY
    strategy.run(&bar, 1, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    SHOW
}
"""

SUPPLIED = """
    strategy.set_syminfo_string("root", "AB");
    strategy.set_syminfo_string("current_contract", "AB2025");
    strategy.set_syminfo_string("isin", "XX0000000001");
    strategy.set_syminfo_string("sector", "Paper goods");
    strategy.set_syminfo_string("industry", "Lanterns");
    strategy.set_syminfo_metadata("expiration_date", 1743984000000.0);
    strategy.set_syminfo_metadata("recommendations_buy_strong", 7.0);
    strategy.set_syminfo_metadata("recommendations_sell_strong", 2.0);
    strategy.set_syminfo_metadata("target_price_estimates", 9.0);
"""


@pytest.mark.parametrize("supply,expected", [
    # 1743984000000 - 1743465600000 = 518400000 = 6 * 86400000.
    pytest.param(
        SUPPLIED,
        ["AB", "AB2025", "XX0000000001", "Paper goods", "Lanterns", "Paper goods",
         "1743984000000", "1743984000000", "1743984000000", "1743984000000",
         "1743984000000", "6", "7", "2", "9"],
        id="supplied"),
    pytest.param("", ["na"] * len(READS), id="not-supplied"),
])
def test_the_run_supplies_the_facts_of_its_symbol(supply, expected):
    show = "\n    ".join(f"show(strategy.{name});" for name in READS)
    output = run_emitted_tu(
        transpile(SOURCE), DRIVER.replace("SUPPLY", supply).replace("SHOW", show),
        opt="-O0", label="facts of the symbol")
    assert output.splitlines() == expected
