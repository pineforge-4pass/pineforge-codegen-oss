"""array.new: the omitted fill of a color array, and a missing size.

A color array's omitted initial_value is na, like a float or int array's:
TradingView's tape of ``array.new<color>(size=2)`` reads na from its first
element, where the earlier codegen filled 0 (a valid packed color). A missing size
(``int n = na`` passed as ``size``) builds an empty array and the script goes
on: TradingView's tape of that probe is an empty array on every bar, where the
generated code stopped the run with the coded size_invalid error. An infinite
size counts as missing, as in version 1.16.0 (not recorded). A size that is
present but invalid (negative, beyond size_t, beyond max_size) keeps its coded
stop; a present fill of any family keeps its emitted text.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp, run_emitted_tu
from tests._series_sma_oracle import per_bar_driver, per_bar_rows

HEADER = '//@version=6\nstrategy("array.new color and size", initial_capital = 100000)\n'


def _emitted_line(cpp: str, needle: str) -> str:
    lines = [line for line in cpp.splitlines() if needle in line]
    assert len(lines) == 1, (needle, lines)
    return lines[0]


def test_named_color_constructor_matches_the_generic_color_array():
    body = """blank = array.new_color(bar_index)
paint = array.new_color(initial_value = color.blue, size = bar_index)
paint.push(color.red)
observed = paint.last()
"""
    cpp = transpile(HEADER + body)
    assert cpp == transpile(HEADER + body.replace("array.new_color", "array.new<color>"))
    assert "std::vector<int64_t> paint;" in cpp
    assert "na<int64_t>()" in _emitted_line(cpp, "blank = [&](auto _pf_array_new_size")
    compile_cpp(cpp, label="named color array")


@pytest.mark.parametrize(
    "statement",
    [
        pytest.param("c = array.new<color>(size=2)", id="generic-named"),
        pytest.param("c = array.new<color>(2)", id="generic-positional"),
    ],
)
def test_the_omitted_fill_of_a_color_array_is_na(statement):
    cpp = transpile(HEADER + statement + "\nplot(c.size())\n")
    line = _emitted_line(cpp, "c = [&](auto _pf_array_new_size")
    assert line.endswith("}((2), (na<int64_t>()));")


@pytest.mark.parametrize(
    "statement, name",
    [
        pytest.param("c = array.new<color>(2, color.red)", "c", id="explicit-color-fill"),
        pytest.param("b = array.new_bool(2)", "b", id="omitted-bool-fill"),
        pytest.param("s = array.new_string(2)", "s", id="omitted-string-fill"),
        pytest.param("f = array.new_float(2)", "f", id="omitted-float-fill"),
    ],
)
def test_other_fills_keep_their_spelling(statement, name):
    cpp = transpile(HEADER + statement + f"\nplot({name}.size())\n")
    line = _emitted_line(cpp, f"{name} = [&](auto _pf_array_new_size")
    if name == "f":
        assert line.endswith("}((2), (na<double>()));")
    else:
        assert "na<int64_t>()" not in line


def test_a_missing_size_builds_an_empty_array():
    cpp = transpile(
        HEADER
        + "int n = na\n"
        "a = array.new<float>(size=n, initial_value=7.0)\n"
        "plot(a.size())\n"
    )
    line = _emitted_line(cpp, "a = [&](auto _pf_array_new_size")
    assert "if(is_na(_pf_array_new_size)) return std::vector<double>(); " in line
    # The na test comes before the finiteness test, so a missing size never
    # reaches the stop.
    assert line.index("if(is_na(_pf_array_new_size))") < line.index("std::isfinite")


def test_an_invalid_size_keeps_its_coded_stop():
    cpp = transpile(
        HEADER + "a = array.new<float>(size=3, initial_value=1.0)\nplot(a.size())\n")
    line = _emitted_line(cpp, "a = [&](auto _pf_array_new_size")
    # Two stops remain: a size that is negative or beyond size_t, and a
    # std::length_error from the allocation itself.
    assert line.count('_PF_ARRAY_STOP("size_invalid"') == 2, line
    assert "_pf_array_new_size<0" in line
    assert "std::numeric_limits<size_t>::max()" in line


def test_an_infinite_size_builds_an_empty_array():
    # 100 / (10 - 10) is infinite on the first bar and 100 / (60 - 10) = 2 on the
    # second, where the size of the second array is -2 + 4 = 2.
    cpp = transpile(HEADER + """x = 100 / (close - 10)
held = int(x)
prices = array.new<float>(held)
counts = array.new_int(int(-x) + 4, 7)
words = array.new<string>(initial_value="text", size=math.floor(x))
sizeA = prices.size()
sizeB = counts.size()
sizeC = words.size()
""")
    members = ("sizeA", "sizeB", "sizeC")
    output = run_emitted_tu(
        cpp, per_bar_driver(members, closes=(10, 60)), opt="-O2", label="infinite sizes")
    assert per_bar_rows(output, width=len(members), bars=2) == [(0, 0, 0), (2, 2, 2)]


def test_a_missing_size_with_a_color_fill_is_empty_and_typed():
    cpp = transpile(
        HEADER
        + "int n = na\n"
        "c = array.new<color>(size=n)\n"
        "plot(c.size())\n"
    )
    line = _emitted_line(cpp, "c = [&](auto _pf_array_new_size")
    assert "if(is_na(_pf_array_new_size)) return std::vector<int64_t>(); " in line
    assert line.endswith("}((n), (na<int64_t>()));")
