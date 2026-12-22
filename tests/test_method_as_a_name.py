"""``method`` is a keyword only where a method is declared.

A method is declared at the start of a statement, before a name and an opening
bracket. Anywhere else the word is a name like any other.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import HEADER


# Three 15-minute bars; the last one closes at 103.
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
    # 103 + 1.
    pytest.param("f(int method) => method + 1\nobserved = f(int(close))\n", "104",
                 id="parameter"),
    # Inside a function, the local is f(103) = 104 and the result is twice it.
    pytest.param("f(int method) => method + 1\n"
                 "g(int x) =>\n    method = f(method = x)\n    method * 2\n"
                 "observed = g(int(close))\n", "208", id="local and named argument"),
    # A variable that is written again: 103 + 3.
    pytest.param("var method = 0\nmethod := int(close)\nmethod += 3\nobserved = method\n",
                 "106", id="variable"),
    # A field and a function of the same name: 10 times the field's 7.
    pytest.param("type Tool\n    int method = 7\n"
                 "method(x) => x * 10\nt = Tool.new()\nobserved = method(t.method)\n",
                 "70", id="field and function"),
    # A declared method may be named so too: 5 + 2.
    pytest.param("type Tool\n    int n\n"
                 "method method(Tool this, int method) => this.n + method\n"
                 "observed = Tool.new(5).method(method = 2)\n", "7", id="method name"),
    # Requested on the chart's own timeframe: 103 + 1.
    pytest.param("f(int method) => method + 1\n"
                 'observed = request.security(syminfo.tickerid, "15", f(int(close)))\n',
                 "104", id="request"),
])
def test_method_is_a_name_away_from_a_declaration(body, expected):
    out = run_emitted_tu(transpile(HEADER + body), DRIVER, opt="-O0", label="method as a name")
    assert out.strip() == expected
