"""An array of tables with a size keeps its size and its order.

``array.new_table(n)`` and ``array.new<table>(n)`` are one constructor. A table
has no value in the C++, so what draws on an element is dropped, as for a single
table.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import HEADER


# Three 15-minute bars.
DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bars[] = {
        {100.0, 104.0, 99.0, 101.0, 10.0, 1743466500000LL},
        {101.0, 105.0, 98.0, 102.0, 11.0, 1743467400000LL},
        {102.0, 106.0, 97.0, 103.0, 12.0, 1743468300000LL},
    };
    strategy.run(bars, 3, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << '\n';
}
'''


@pytest.mark.parametrize("body, expected", [
    pytest.param("tables = array.new_table(2)\nobserved = array.size(tables)\n", "2",
                 id="new_table"),
    pytest.param("tables = array.new<table>(2)\nobserved = tables.size()\n", "2",
                 id="generic"),
    pytest.param("tables = array.new_table(3, table.new(position.top_right, 1, 1))\n"
                 "observed = tables.size()\n", "3", id="first value"),
    # Two elements, and the loop visits both: 2 * 10 + 2.
    pytest.param("var tables = array.new_table(2)\n"
                 "array.set(tables, 1, table.new(position.top_left, 1, 1))\n"
                 "t = array.get(tables, 1)\n"
                 'table.cell(t, 0, 0, "x")\n'
                 'tables.get(0).cell(0, 0, "y")\n'
                 "count = 0\n"
                 "for item in tables\n"
                 '    item.cell(0, 0, "z")\n'
                 "    count += 1\n"
                 "observed = tables.size() * 10 + count\n", "22", id="get, set and loop"),
    # Inside a function, both spellings with the size 3.
    pytest.param("sizes(int n) =>\n    a = array.new_table(n)\n    b = array.new<table>(n)\n"
                 "    a.size() + b.size()\nobserved = sizes(3)\n", "6", id="in a function"),
    pytest.param('observed = request.security(syminfo.tickerid, "15", '
                 "array.size(array.new_table(2)))\n", "2", id="in a request"),
])
def test_an_array_of_tables_has_its_size(body, expected):
    out = run_emitted_tu(transpile(HEADER + body), DRIVER, opt="-O0", label="table array")
    assert out.strip() == expected
