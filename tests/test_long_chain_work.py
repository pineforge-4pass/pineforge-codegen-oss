"""The work for a long chain of one operator grows with the chain's length.

Reading the whole script, or a whole function, again for each operation of a
chain makes a chain that is twice as long four times as slow. So does looking
at every write of a variable again for each read of it, or at every line of a
function for each call. These rows count the calls of Python functions, or the
values looked at, not the seconds, so a slow machine changes nothing.
"""

from __future__ import annotations

import cProfile

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.types import OperatorTypeQuery
from pineforge_codegen.codegen.types import TypeInferer
from tests.test_long_operator_chains import HEAD, NAMES, ROWS, STATEMENTS


def _calls(script: str, function=None) -> int:
    """How many calls it takes to convert ``script``, all or those of ``function``."""
    profile = cProfile.Profile(builtins=False)
    profile.runcall(transpile, script)
    return sum(entry.callcount for entry in profile.getstats()
               if function is None or entry.code is function.__code__)


@pytest.mark.parametrize("before,operand,after", [
    pytest.param("px = close * 2\nresult = ", "px", "", id="floats"),
    pytest.param("n = int(close)\nresult = ", "n", "", id="whole_numbers"),
    pytest.param("f(int k) =>\n    int m = k + 1\n    ", "m", "\nresult = f(bar_index)",
                 id="whole_numbers_in_a_function"),
    pytest.param('px = close * 2\nresult = request.security(syminfo.tickerid, "60", ', "px", ")",
                 id="floats_in_a_request"),
    pytest.param("type Total\n    float value\nmethod wrap(float x) => Total.new(x)\nheld = (",
                 "close", ").wrap()\nresult = held.value", id="method_receiver"),
])
def test_a_chain_of_twice_the_length_takes_about_twice_the_work(before, operand, after):
    short, long = (
        _calls(f"{HEAD}{before}{' + '.join([operand] * count)}{after}\n")
        for count in (1000, 2000)
    )
    assert long < 3 * short


@pytest.mark.parametrize("operand", [
    pytest.param("n", id="64_bits"), pytest.param("bar_index", id="32_bits"),
])
def test_an_operation_asks_for_the_types_below_it_only_a_few_times(operand):
    # In a chain of 1,000 operands an operation has 18 operands and operations
    # below it on average, so one question about each of them at every operation
    # takes 18 calls for each operand. There is room for six such rounds, not
    # for asking again at every operation below.
    chain = " + ".join([operand] * 1000)
    script = f"{HEAD}n = int(close)\nresult = {chain}\n"
    assert _calls(script, TypeInferer._infer_type) < 120 * 1000


@pytest.mark.parametrize("script", [
    pytest.param(lambda count: "r = 0\n" + "r += 1\n" * count + "plot(r)\n", id="a_variable"),
    pytest.param(lambda count: "type Total\n    int sum = 0\ntotal = Total.new()\n"
                 + "total.sum += 1\n" * count + "plot(total.sum)\n", id="a_field"),
    pytest.param(lambda count: "f(int k) =>\n    int m = 0\n" + "    m += k\n" * count
                 + "f(1)\n" * count, id="a_parameter"),
])
def test_twice_as_many_reads_and_writes_take_about_twice_the_work(monkeypatch, script):
    # A question about a number goes on to the values that the number is made of.
    def values_looked_at(count):
        seen, parts_of = [], TypeInferer._whole_number_parts

        def counted(self, value, owner, wanted):
            itself, parts = parts_of(self, value, owner, wanted)
            seen.append(len(parts))
            return itself, parts

        with monkeypatch.context() as patch:
            patch.setattr(TypeInferer, "_whole_number_parts", counted)
            transpile(HEAD + script(count))
        return sum(seen)

    assert 0 < values_looked_at(200) < 3 * values_looked_at(100)


def test_a_variable_written_twice_as_often_takes_about_twice_the_work():
    short, long = (_calls(HEAD + "r = 0\n" + "r += 1\n" * count + "plot(r)\n")
                   for count in (1000, 2000))
    assert long < 2.5 * short


def test_a_function_is_checked_once_for_calls_with_the_same_types():
    def lines_checked(calls):
        return _calls(HEAD + "f(int k) =>\n    int m = 0\n" + "    m += k\n" * 100
                      + "f(1)\n" * calls, OperatorTypeQuery._check_node)

    assert 0 < lines_checked(100) < 2 * lines_checked(10)


def test_a_script_of_many_long_chains_converts_within_the_time_limit():
    transpile(
        NAMES
        + "".join(f"{name}_row = {expression}\n" for name, expression, _ in ROWS)
        + "".join(statements for _, statements, _ in STATEMENTS)
    )
