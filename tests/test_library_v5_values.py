"""What the code of a version 5 library gives in a version 6 script.

The library keeps the rules of its own version (``library_v5``). The recorded
script ``fixtures/xsym_lib_tv/xc_v5_lib`` holds most of them
(``tests/test_e2e_library_v5.py``); the rows here are the forms it leaves out.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests.test_function_overload_resolution import HEADER, _driver


IMPORT = "import examples/Old/1 as old\n"


def _observe(definitions: str, body: str, fields: tuple[str, ...], *,
             counts=(1, 2), timeframe="") -> str:
    """The values of ``fields`` after one bar and after two."""
    libraries = {"examples/Old/1": '//@version=5\nlibrary("Old")\n' + definitions}
    return run_emitted_tu(
        transpile(HEADER + IMPORT + body, libraries=libraries),
        _driver(fields, counts=counts, timeframe=timeframe),
        opt="-O0", label="a version 5 library",
    )


@pytest.mark.parametrize("definitions, body, fields, expected", [
    # The const 5 is divided as a whole number, 2. The bar's index is no const: 0/2, 1/2.
    pytest.param(
        "half(x) => x / 2\nexport a() => half(5)\nexport b() => half(bar_index)\n",
        "first = old.a()\nsecond = old.b()\n", ("first", "second"),
        "2 0\n2 0.5\n", id="const-in-one-call"),
    # 7/2 is 3 for the const. A parameter with a type is no const: 3.5.
    pytest.param(
        "half(x) => x / 2\npass(y) => half(y)\n"
        "export a() => pass(7)\nexport b(int n) => pass(n)\n",
        "first = old.a()\nsecond = old.b(7)\n", ("first", "second"),
        "3 3.5\n3 3.5\n", id="const-through-a-second-function"),
    # Half of the const 5 is an int, half of 5.0 a float: 1*10+2.
    pytest.param(
        "half(x) => x / 2\nkind(int v) => 1\nkind(float v) => 2\n"
        "export a() => kind(half(5)) * 10 + kind(half(5.0))\n",
        "first = old.a()\n", ("first",), "12\n12\n", id="the-type-of-the-quotient"),
    # 9/2 is 4 and 4/2 is 2, each a division of consts; 9.0/2/2 is 2.25.
    pytest.param(
        "quarter(x) => x / 2 / 2\n"
        "export a() => quarter(9)\nexport b() => quarter(9.0)\n",
        "first = old.a()\nsecond = old.b()\n", ("first", "second"),
        "2 2.25\n2 2.25\n", id="a-division-in-a-division"),
])
def test_a_call_decides_whether_a_parameter_is_a_const(
    definitions, body, fields, expected,
) -> None:
    assert _observe(definitions, body, fields) == expected


@pytest.mark.parametrize("definitions, body, expected", [
    # Nothing lies before the first bar; one bar later the constant does.
    pytest.param("export f() => nz(6[1], -1)\n", "seen = old.f()\n", "-1\n6\n", id="number"),
    # The red of color.red is 255.
    pytest.param(
        "export f() => na(color.red[1]) ? -1 : color.r(color.red[1])\n",
        "seen = old.f()\n", "-1\n255\n", id="color"),
    # The field held the first bar's close, 12.5.
    pytest.param(
        "export type Point\n    float level\nexport f(Point p) => nz(p.level[1], -1)\n",
        "seen = old.f(old.Point.new(close))\n", "-1\n12.5\n", id="field"),
])
def test_a_constant_and_a_field_have_a_history(definitions, body, expected) -> None:
    assert _observe(definitions, body, ("seen",)) == expected


# A comparison with a missing number is a missing bool: close[1] is missing on
# the first bar and 12.5 on the second, close is 12.5 and then 24. TradingView's
# tapes of version 5: na(b) is true for a missing b, b == false is missing as
# well (a tape outside this repository), and what is missing reads as false
# where a bool is asked for and in the script (fixtures/xsym_lib_tv, xc_v5_lib).
LAGGED, NOW = "seen = old.f(close[1])\n", "seen = old.f(close)\n"
MARK = "export type Mark\n    bool on\n"


@pytest.mark.parametrize("definitions, body, expected", [
    # Missing; 12.5 > 11.
    pytest.param(
        "export f(float v) =>\n    bool b = v > 11\n    na(b) ? 2 : b ? 1 : 0\n",
        LAGGED, "2\n1\n", id="na"),
    # Missing, so true stands for it; 12.5 > 20 is false.
    pytest.param(
        "export f(float v) =>\n    b = v > 20\n    nz(b, true) ? 1 : 0\n",
        LAGGED, "1\n0\n", id="nz"),
    # 12.5 > 11, which the second bar keeps.
    pytest.param(
        "export f(float v) =>\n    bool b = bar_index == 0 ? v > 11 : na\n"
        "    fixnan(b) ? 1 : 0\n", NOW, "1\n1\n", id="fixnan"),
    # Missing is not false; 12.5 > 20 is.
    pytest.param(
        "export f(float v) =>\n    b = v > 20\n    b == false ? 1 : 0\n",
        LAGGED, "0\n1\n", id="equal"),
    pytest.param(
        "export f(float v) =>\n    b = v > 20\n    b != true ? 1 : 0\n",
        LAGGED, "0\n1\n", id="unequal"),
    # The first bar is the first one, the second is not.
    pytest.param("export f(float v) => barstate.isfirst == true ? 1 : 0\n",
                 NOW, "1\n0\n", id="a-built-in-flag"),
    # "false" has five letters, "true" four.
    pytest.param(
        "export f(float v) =>\n    b = v > 20\n    str.length(str.tostring(b))\n",
        NOW, "5\n4\n", id="tostring"),
    pytest.param(
        'export f(float v) =>\n    b = v > 20\n    str.length(str.format("{0}", b))\n',
        NOW, "5\n4\n", id="format"),
    # No arm runs for 12.5; true for 24.
    pytest.param(
        "export f(float v) =>\n    bool b = if v > 20\n        true\n    na(b) ? 1 : 0\n",
        NOW, "1\n0\n", id="an-if-without-else"),
    # Nothing lies before the first bar; 12.5 > 11 lies before the second.
    pytest.param(
        "export f(float v) =>\n    b = v > 11\n    na(b[1]) ? 1 : 0\n",
        NOW, "1\n0\n", id="history"),
    # Nothing is assigned for a missing number; 12.5 > 11.
    pytest.param(
        "export f(float v) =>\n    bool b = na\n    if v > 11\n        b := true\n"
        "    na(b) ? 1 : 0\n", LAGGED, "1\n0\n", id="an-assignment"),
    # The bool goes out of one function and into another.
    pytest.param(
        "above(float x) => x > 11\nmiss(bool b) => na(b)\n"
        "export f(float v) => miss(above(v)) ? 1 : 0\n",
        LAGGED, "1\n0\n", id="through-functions"),
    pytest.param(
        "method miss(bool this) => na(this) ? 1 : 0\n"
        "export f(float v) =>\n    b = v > 11\n    b.miss()\n",
        LAGGED, "1\n0\n", id="through-a-method"),
    # The default of the parameter is missing on both bars.
    pytest.param("export f(bool b = na) => na(b) ? 1 : 0\n",
                 "seen = old.f()\n", "1\n1\n", id="a-default"),
    pytest.param(
        "bool b = close[1] > 11\nint state = na(b) ? 2 : b ? 1 : 0\nexport f() => state\n",
        "seen = old.f()\n", "2\n1\n", id="outside-the-functions"),
    # A bool has five or four letters, 7 has one: 5*100 + 1, 4*100 + 1.
    pytest.param(
        "show(x) => str.length(str.tostring(x))\n"
        "export f(float v) => show(v > 20) * 100 + show(7)\n",
        NOW, "501\n401\n", id="a-bool-in-one-call"),
    # The script's own comparison is false for a missing number, never missing.
    pytest.param("export f(bool b) => na(b) ? 1 : 0\n",
                 "seen = old.f(close[1] > 11)\n", "0\n0\n", id="the-scripts-bool"),
    # The script reads a missing result as false: 0, then 12.5 > 11.
    pytest.param(
        "export f(float v) =>\n    bool b = na\n    was = na(b)\n    b := v > 11\n",
        "bool hit = old.f(close[1])\nseen = hit ? 1 : 0\n", "0\n1\n", id="the-scripts-read"),
    # The first bar has nothing to compare with; 12.5 > 20 is false, 24 > 20 true.
    pytest.param(
        "export f(float v) =>\n    b = v > 20\n    bool c = ta.change(b)\n"
        "    na(c) ? 2 : c ? 1 : 0\n", NOW, "2\n1\n", id="a-change"),
    # Missing; 12.5 > 11.
    pytest.param(
        MARK + "export f(float v) =>\n    Mark m = Mark.new(v > 11)\n"
        "    na(m.on) ? 2 : m.on ? 1 : 0\n", LAGGED, "2\n1\n", id="a-field"),
    # A new object's field is missing, which is not false; 24 > 20 makes it true.
    pytest.param(
        MARK + "export f(float v) =>\n    Mark m = Mark.new()\n    if v > 20\n"
        "        m.on := true\n    m.on == false ? 2 : na(m.on) ? 1 : 0\n",
        NOW, "1\n0\n", id="a-field-without-a-value"),
    # A default is not missing, a value given by name can be: 1 + 10, then 1 + 0.
    pytest.param(
        "export type Mark\n    bool on = true\n    bool off\n"
        "export f(float v) =>\n    Mark m = Mark.new(off = v > 11)\n"
        "    (m.on == true ? 1 : 0) + (na(m.off) ? 10 : 0)\n",
        LAGGED, "11\n1\n", id="a-fields-default-and-a-field-by-name"),
    # An object read out of an array and in a loop: 10 + 2, then 0 + 1.
    pytest.param(
        MARK + "export f(float v) =>\n    marks = array.from(Mark.new(v > 11))\n"
        "    int total = na(array.get(marks, 0).on) ? 10 : 0\n    for m in marks\n"
        "        total += na(m.on) ? 2 : m.on ? 1 : 0\n    total\n",
        LAGGED, "12\n1\n", id="a-field-of-an-element"),
    # Pine has an `all` and a `first` of its own. Both fields are missing: 10 + 1.
    pytest.param(
        "export type Mark\n    bool all\n    bool first\n"
        "export f(float v) =>\n    Mark m = Mark.new(v > 11, v > 11)\n"
        "    (na(m.all) ? 10 : 0) + (na(m.first) ? 1 : 0)\n",
        "strategy.risk.allow_entry_in(strategy.direction.all)\nzeros = array.from(0)\n"
        "seen = old.f(close[1]) + zeros.first()\n",
        "11\n0\n", id="fields-named-like-pines-members"),
    # The function gives what its last line writes: false for a missing bool.
    # The field holds the missing one: 0 + 10, then 1 + 0 for 12.5 > 11.
    pytest.param(
        MARK + "mark(Mark m, float v) =>\n    m.on := v > 11\n"
        "export f(float v) =>\n    Mark m = Mark.new()\n    bool hit = mark(m, v)\n"
        "    (hit ? 1 : 0) + (na(m.on) ? 10 : 0)\n",
        LAGGED, "10\n1\n", id="a-field-in-the-last-line"),
    # The script reads a missing field as false: 0 + 10, then 1 + 0.
    pytest.param(
        MARK + "export mark(float v) => Mark.new(v > 11)\nexport miss(Mark m) => na(m.on)\n",
        "m = old.mark(close[1])\nseen = (m.on ? 1 : 0) + (old.miss(m) ? 10 : 0)\n",
        "10\n1\n", id="the-scripts-read-of-a-field"),
    # A last line that declares a tuple gives it. The script reads the missing
    # item as false, the look finds it: 0 + 10, then 1 + 0 for 12.5 > 11.
    pytest.param(
        "pair(float x) => [x > 11, x]\nexport last(float x) =>\n    [up, level] = pair(x)\n"
        "export miss(float x) =>\n    [up, level] = last(x)\n    na(up)\n",
        "[above, level] = old.last(close[1])\n"
        "seen = (above ? 1 : 0) + (old.miss(close[1]) ? 10 : 0)\n",
        "10\n1\n", id="a-tuple-in-the-last-line"),
])
def test_a_missing_bool_is_told_from_false(definitions, body, expected) -> None:
    assert _observe(definitions, body, ("seen",)) == expected


def test_an_item_of_a_tuple_can_be_a_missing_bool() -> None:
    # The library looks at the first item, the script reads it: missing is 0
    # for the script and 1 for the look, 12.5 > 11 is 1 and 0.
    assert _observe(
        "export pair(float x) => [x > 11, x]\n"
        "export f(float v) =>\n    [up, level] = pair(v)\n    na(up) ? 1 : 0\n",
        "[above, level] = old.pair(close[1])\nseen = above ? 1 : 0\n"
        "look = old.f(close[1])\n", ("seen", "look"),
    ) == "0 1\n1 0\n"


def test_a_length_that_is_written_again_keeps_its_first_value() -> None:
    # An average over one bar is the close itself, 24; over two it is 18.25.
    assert _observe(
        "export f(float v) =>\n    length = 1\n    length := 2\n    ta.sma(v, length)\n",
        "seen = old.f(close)\n", ("seen",), counts=(2,),
    ) == "24\n"


def test_a_function_requests_data() -> None:
    # The chart's own timeframe gives the bar's close.
    assert _observe(
        "export f() => request.security(syminfo.tickerid, timeframe.period, close)\n",
        "seen = old.f()\n", ("seen",), counts=(2,), timeframe="1",
    ) == "24\n"


def test_the_first_of_two_arguments_of_one_name_counts() -> None:
    # 2.5 is rounded to 3, 3.5 would be 4.
    assert _observe(
        "export f() => math.round(number = 2.5, number = 3.5)\n",
        "seen = old.f()\n", ("seen",), counts=(1,),
    ) == "3\n"


def test_a_line_outside_the_functions_works_out_both_sides() -> None:
    # The right side of the `and` calls the function, which makes the list one longer.
    assert _observe(
        "var list = array.new_int(0)\n"
        "add(array<int> into) =>\n    array.push(into, 1)\n    true\n"
        "bool both = false and add(list)\n"
        "export f() => array.size(list) + (both ? 10 : 0)\n",
        "seen = old.f()\n", ("seen",),
    ) == "1\n2\n"


def test_a_fields_default_compares_two_numbers() -> None:
    # 1 == 1 holds, so the new object's field is true.
    assert _observe(
        "export type Mark\n    bool same = 1 == 1\nexport f() => Mark.new().same ? 1 : 0\n",
        "seen = old.f()\n", ("seen",), counts=(1,),
    ) == "1\n"


def test_a_negative_index_outside_the_functions_stops_the_run() -> None:
    # TradingView: "Index -1 is out of bounds, array size is ..." (RE10045,
    # fixtures/xsym_lib_tv, xc_v5_negindex).
    with pytest.raises(AssertionError, match="Index -1 is out of bounds"):
        _observe(
            "int last = array.get(array.from(1, 2), -1)\nexport f() => last\n",
            "seen = old.f()\n", ("seen",), counts=(1,),
        )
