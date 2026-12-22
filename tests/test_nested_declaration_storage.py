"""A declaration keeps its own value when another block uses its name."""

from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows


_HEADER = '//@version=6\nstrategy("Separate variables")\n'
_OUTPUTS = """var int firstSeen = 0
var int secondSeen = 0
"""
_PLAIN = """if true
    {first} = 10
    firstSeen := {first}
"""
_KEPT = """if true
    var int {second} = 20
    {second} += 1
    secondSeen := {second}
"""
_BOTH = _PLAIN + _KEPT


def _inside(header, body):
    return header + "\n" + indent(body, "    ")


def _compare(body, expected):
    driver = per_bar_driver(("firstSeen", "secondSeen"), closes=(1,) * len(expected))
    for first, second in (("only", "saved"), ("same", "same")):
        source = _HEADER + body.format(first=first, second=second) + "plot(secondSeen)\n"
        output = run_emitted_tu(transpile(source), driver, opt="-O0", label=source)
        assert per_bar_rows(output, 2, len(expected)) == expected, source


@pytest.mark.parametrize("body", [
    pytest.param(_inside("if active", _BOTH), id="if"),
    pytest.param(_inside("if active", _KEPT + _PLAIN), id="kept-first"),
    pytest.param(_inside("if active", _BOTH.replace("var int", "varip int")), id="varip"),
    pytest.param(_inside("for i = 0 to 0", _BOTH), id="for"),
    pytest.param("int left = 1\n" + _inside("while left > 0", _BOTH + "left -= 1\n"),
                 id="while"),
    pytest.param(_inside("if active", _inside("if true", _BOTH)), id="three-levels"),
    pytest.param(_inside("if active", _PLAIN) + _KEPT, id="inner-and-outer"),
    pytest.param("""if active
    if true
        {first} = 10
        firstSeen := {first}
    var int {second} = 20
    {second} += 1
    secondSeen := {second}
""", id="plain-before-enclosing-declaration"),
    pytest.param(_inside("switch", _inside("active =>", _BOTH)), id="switch-body"),
])
def test_nested_siblings_keep_independent_values(body):
    # On each of three visits the plain variable starts at 10. Only the
    # second declaration carries its increment forward from 20.
    _compare(_OUTPUTS + "active = close > 0\n" + body, [(10, 21), (10, 22), (10, 23)])


def test_leaving_and_returning_to_the_outer_block():
    # On the skipped bar the outputs hold. The next visit starts the plain
    # count from 9 again and continues the saved count from 21.
    plain = _PLAIN.replace("= 10", "= 9\n    {first} += 1")
    _compare(_OUTPUTS + _inside("if bar_index != 1", plain + _KEPT),
             [(10, 21), (10, 21), (10, 22), (10, 23)])


def test_both_nested_siblings_can_keep_a_value():
    # Both declarations count all three visits, starting ten apart.
    other = _KEPT.replace("{second}", "{first}").replace("secondSeen", "firstSeen")
    _compare(_OUTPUTS + _inside("if true", other.replace("= 20", "= 10") + _KEPT),
             [(11, 21), (12, 22), (13, 23)])


def test_two_switch_arms_under_one_if():
    # The even arm sets the first output to 10. Only odd bars advance the
    # second variable; the first even bar still sees the initial output 0.
    _compare(_OUTPUTS + """if true
    switch
        bar_index % 2 == 0 =>
            {first} = 10
            firstSeen := {first}
        =>
            var int {second} = 20
            {second} += 1
            secondSeen := {second}
""", [(10, 0), (10, 21), (10, 21), (10, 22), (10, 22), (10, 23)])


def test_arms_of_one_else_if_chain():
    # Each later arm stands in the else body of the arms before it. The first
    # arm never runs here: even bars take the second arm, odd bars the third.
    _compare(_OUTPUTS + """if close < 0
    firstSeen := -1
else if bar_index % 2 == 0
    {first} = 10
    firstSeen := {first}
else if close > 0
    var int {second} = 20
    {second} += 1
    secondSeen := {second}
""", [(10, 0), (10, 21), (10, 21), (10, 22), (10, 22), (10, 23)])


def test_nested_siblings_in_a_function():
    # One call on each bar visits both declarations, just as at script scope.
    body = "int firstSeen = 0\nint secondSeen = 0\n" + _inside("if true", _BOTH)
    function = _inside("counts() =>", body + "[firstSeen, secondSeen]\n")
    _compare(function + "[firstSeen, secondSeen] = counts()\n",
             [(10, 21), (10, 22), (10, 23)])
