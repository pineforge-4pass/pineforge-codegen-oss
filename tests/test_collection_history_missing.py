"""Insufficient collection/object history yields na IDs, never unchecked reads."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.collection_history import (
    HISTORICAL_CHANGE_MESSAGE, NA_ARRAY_MESSAGE, NA_MATRIX_MESSAGE,
)
from tests._compile import compile_cpp
from tests._e2e import (
    Build, assert_run_stopped_with, chart_feed_head, execute_all, ok,
    skip_unless_e2e_env, trade_count,
)


HEADER = '//@version=6\nstrategy("missing history", overlay=true)\n'
ORIGINAL = HEADER + """var a = array.new<float>()
b = a[1]
if bar_index == 0 and not na(b)
    strategy.entry("L", strategy.long)
if bar_index == 20
    strategy.close_all()
"""
DELAYED_ARRAY = """var array<float> a = na
if bar_index == 3
    a := array.new<float>(1, close)
b = a[1]
"""


def test_only_na_reads_the_previous_collection():
    result = transpile_full(HEADER + DELAYED_ARRAY + """if na(b[1])
    strategy.entry("L", strategy.long)
""")
    # Both offsets count bars. Neither asks for element 1 of the single item.
    assert "_pf_collection_hist_a.reference(1)" in result["cpp"]
    assert "_pf_collection_hist_b.is_na(1)" in result["cpp"]
    assert not {"PF-W5010", "PF-W5012"} & {d.code for d in result["diagnostics"]}


def witness(body: str) -> str:
    return HEADER + body + """
if bar_index == 3 and valid
    strategy.entry("L", strategy.long)
if bar_index == 5
    strategy.close_all()
// @pf-trace valid=valid
"""


SUCCESS = {
    "probe": (ORIGINAL, 0),
    "empty_array": (witness("""var a = array.new<float>()
b = a[1]
valid = bar_index == 0 ? na(b) : not na(b) and b.size() == 0
"""), 1),
    "array_offsets_aliases": (witness("""a = array.from(float(bar_index))
b = a[1]
c = b
far = a[bar_index + 10]
fixed = a[20]
current = a[0]
valid = na(far) and (bar_index < 20 ? na(fixed) : not na(fixed) and fixed.get(0) == bar_index - 20) and not na(current) and (bar_index == 0 ? na(b) and na(c) : not na(b) and array.get(c, 0) == bar_index - 1 and b.size() == 1)
"""), 1),
    "array_assignment": (witness("""a = array.from(float(bar_index))
b = array.new<float>()
b := a[1]
valid = bar_index == 0 ? na(b) : not na(b) and b.get(0) == bar_index - 1
"""), 1),
    "array_block": (witness("""a = array.from(float(bar_index))
bool valid = false
if bar_index >= 0
    b = a[1]
    valid := bar_index == 0 ? na(b) : not na(b) and b.get(0) == bar_index - 1
"""), 1),
    "array_var": (witness("""a = array.from(float(bar_index))
var b = a[1]
valid = na(b)
"""), 1),
    "array_alias_history": (witness("""a = array.from(float(bar_index))
b = a[1]
c = b[1]
valid = bar_index < 2 ? na(c) : not na(c) and c.get(0) == bar_index - 2
"""), 1),
    # a first exists on bar 3, b on bar 4, and b[1] on bar 5. The witness
    # enters once on bar 3 and checks the missing ID on every bar.
    "array_history_only_na": (witness(DELAYED_ARRAY +
        "valid = na(b[1]) == (bar_index < 5)\n"), 1),
    "matrix_float": (witness("""a = matrix.new<float>(1, 1, float(bar_index))
b = a[1]
far = a[bar_index + 10]
valid = na(far) and (bar_index == 0 ? na(b) : not na(b) and b.get(0, 0) == bar_index - 1)
"""), 1),
    "matrix_int": (witness("""a = matrix.new<int>(1, 1, bar_index)
b = a[1]
far = a[100]
valid = na(far) and (bar_index == 0 ? na(b) : not na(b) and matrix.get(b, 0, 0) == bar_index - 1)
"""), 1),
    "map": (witness("""a = map.new<string, int>()
a.put("bar", bar_index)
b = a[1]
far = a[bar_index + 10]
valid = na(far) and (bar_index == 0 ? na(b) : not na(b) and b.get("bar") == bar_index - 1)
"""), 1),
    "udt": (witness("""type Cell
    int value
a = Cell.new(bar_index)
b = a[1]
far = a[bar_index + 10]
valid = na(far) and (bar_index == 0 ? na(b) : not na(b) and b.value == bar_index - 1)
"""), 1),
    "drawing": (witness("""a = line.new(bar_index, close, bar_index + 1, close)
b = a[1]
far = a[100]
valid = na(far) and (bar_index == 0 ? na(b) : not na(b) and b.get_x1() == bar_index - 1)
"""), 1),
    # From bar 20 on it is an empty array, whose text is the recorded "[]"
    # (tests/test_tv_collection_text.py). Before that there is none (ERRORS).
    "text_of_an_array": (witness("""var a = array.new<float>()
s = bar_index < 20 ? "-" : str.tostring(a[20])
valid = s == (bar_index < 20 ? "-" : "[]")
"""), 1),
    # Recorded on TradingView: the first bar has no earlier array, and ``missing`` keeps
    # that answer, although the script writes ``b`` as a text, too.
    "asked_beside_its_text": (witness("""a = array.from(1, 2)
b = a[1]
var bool missing = na(b)
shown = na(b) ? "na" : str.tostring(b)
valid = missing and shown == (bar_index == 0 ? "na" : "[1, 2]")
"""), 1),
    "array_udt": (witness("""type Cell
    int value
a = array.from(Cell.new(bar_index))
b = a[1]
valid = bar_index == 0 ? na(b) : not na(b) and b.get(0).value == bar_index - 1
"""), 1),
    "array_bound_loop": (witness("""a = array.from(float(bar_index))
b = a[1]
float total = 0.0
if not na(b)
    for value in b
        total += value
valid = bar_index == 0 ? na(b) : total == bar_index - 1
"""), 1),
    "array_shadow": (witness("""a = array.from(close)
b = a[1]
f() =>
    b = 7.0
    b
g() =>
    c = array.from(9.0)
    c.get(0)
valid = f() == 7 and g() == 9 and (bar_index == 0 ? na(b) : not na(b))
"""), 1),
    "array_temporary_loop": (witness("""a = array.from(float(bar_index))
b = a[1]
float total = 0.0
if not na(b)
    for value in array.copy(b)
        total += value
valid = bar_index == 0 ? na(b) : total == bar_index - 1
"""), 1),
    "array_ternary": (witness("""a = array.from(float(bar_index))
b = a[1]
float result = 0.0
if bar_index > 0
    c = close > 0 ? b : a
    result := c.get(0)
valid = bar_index == 0 ? na(b) : result == bar_index - 1
"""), 1),
    "array_ternary_na": (witness("""a = array.from(float(bar_index))
b = a[1]
c = bar_index == 0 ? b : a
valid = bar_index == 0 ? na(c) : not na(c) and c.get(0) == bar_index
"""), 1),
    # Nothing but na() at zero reads the name, and the other arm shows that
    # it is an array: a[1] is na on the first bar, a itself never is.
    "array_if_na": (witness("""a = array.from(float(bar_index))
b = a[1]
c = if bar_index < 2
    b
else
    a
valid = bar_index == 0 ? na(c[0]) : not na(c[0])
"""), 1),
    "legacy_assignment": (witness("""a = array.from(1.0, 2.0)
a[1] := 3.0
valid = a.get(1) == 3
"""), 1),
}

for element, value, expected in (
    ("int", "bar_index", "bar_index - 1"),
    ("bool", "true", "true"),
    ("string", '"value"', '"value"'),
    ("color", "color.red", "color.red"),
):
    SUCCESS[f"array_{element}"] = (witness(
        f"a = array.new<{element}>(1, {value})\nb = a[1]\n"
        f"valid = bar_index == 0 ? na(b) : not na(b) and b.get(0) == {expected}\n"
    ), 1)


ERRORS = {
    "array_direct_method": (HEADER + "var a = array.new<float>()\nr = (a[1]).size()\n", NA_ARRAY_MESSAGE),
    "array_bound_method": (HEADER + "var a = array.new<float>()\nb = a[1]\nr = b.size()\n", NA_ARRAY_MESSAGE),
    "array_bound_namespace": (HEADER + "var a = array.new<float>()\nb = a[1]\nr = array.size(b)\n", NA_ARRAY_MESSAGE),
    "array_bound_far": (HEADER + "a = array.from(close)\nb = a[bar_index + 10]\nr = b.get(0)\n", NA_ARRAY_MESSAGE),
    "array_bound_na_branch": (HEADER + "var a = array.new<float>()\nb = a[1]\nr = na(b) ? b.size() : 0\n", NA_ARRAY_MESSAGE),
    "matrix_direct": (HEADER + "a = matrix.new<float>(1, 1, close)\nr = (a[1]).get(0, 0)\n", NA_MATRIX_MESSAGE),
    "matrix_bound": (HEADER + "a = matrix.new<int>(1, 1, bar_index)\nb = a[20]\nr = b.get(0, 0)\n", NA_MATRIX_MESSAGE),
    # Recorded on TradingView for str.tostring() of an array of numbers: a past that isn't there
    # has no text, and the run stops, as at any other call on an array that is na. The other rows
    # follow that rule. What an array that is na by itself does there isn't recorded.
    "text_of_a_past": (HEADER + "a = array.from(close)\ns = str.tostring(a[1])\n", NA_ARRAY_MESSAGE),
    "text_of_a_past_in_a_format": (
        HEADER + "a = array.from(close)\ns = str.format(\"{0}\", a[1])\n", NA_ARRAY_MESSAGE),
    "text_of_a_past_in_a_function": (
        HEADER + "show(v) => str.tostring(v)\na = array.from(close)\ns = show(a[1])\n",
        NA_ARRAY_MESSAGE),
    "text_of_a_past_or_na": (
        HEADER + "a = array.from(1, 2)\nb = bar_index < 2 ? na : a[1]\ns = str.tostring(b)\n",
        NA_ARRAY_MESSAGE),
    "text_of_a_choice": (
        HEADER + "a = array.new<float>()\nb = array.new<float>()\n"
        "s = str.tostring((close > 0 ? a : b)[bar_index + 10])\n", NA_ARRAY_MESSAGE),
    "text_of_a_past_matrix": (
        HEADER + "a = matrix.new<float>(1, 1, close)\ns = str.tostring(a[1])\n",
        "matrix operation on na ID"),
    "text_of_na": (HEADER + "array<float> a = na\ns = str.tostring(a)\n", NA_ARRAY_MESSAGE),
    "text_of_na_in_a_format": (
        HEADER + "array<float> a = na\ns = str.format(\"{0}\", a)\n", NA_ARRAY_MESSAGE),
    "text_of_na_for_strings": (
        HEADER + "array<string> a = na\ns = str.tostring(a)\n", NA_ARRAY_MESSAGE),
    "text_of_na_in_a_field": (
        HEADER + "type Holder\n    array<float> items\na = array.from(close)\n"
        "h = Holder.new(a[1])\ns = str.tostring(h.items)\n", NA_ARRAY_MESSAGE),
    "text_of_na_for_a_matrix": (
        HEADER + "matrix<float> a = na\ns = str.tostring(a)\n", "matrix operation on na ID"),
    # Not recorded on TradingView: the text is the one of any map that is na here, and
    # a change to a map's past stops the run as one to an array's does.
    "map_direct": (HEADER + "a = map.new<string, int>()\nr = (a[1]).size()\n", "map operation on na ID"),
    "map_bound": (HEADER + "a = map.new<string, int>()\nb = a[20]\nr = b.get(\"k\")\n", "map operation on na ID"),
    "map_change": (HEADER + "a = map.new<string, int>()\nif bar_index > 0\n    (a[1]).put(\"k\", 1)\n", HISTORICAL_CHANGE_MESSAGE),
    "udt_field": (HEADER + "type Cell\n    int value\na = Cell.new(bar_index)\nb = a[20]\nr = b.value\n", "UDT access on na"),
    "legacy_assignment_missing": (HEADER + "a = array.new<float>()\na[20] := 3.0\n", "Array history element index is out of bounds."),
}
# On the first bar a[1] is na. Passing that ID on is safe, but TradingView
# stops at x.size() inside the function, just as it does at the call site.
for helper_name, binding, argument in (
    ("array_helper", "b = a[1]\n", "b"),
    ("array_direct_helper", "", "a[1]"),
):
    ERRORS[helper_name] = (
        HEADER + "read(array<float> x) => x.size()\na = array.from(close)\n"
        + binding + f"r = read({argument})\n", NA_ARRAY_MESSAGE)

# The engine failure code each case stops with (read off a run against a built
# library): the run ends with the engine's own code, it does not crash.
FAILURE_CODES = {
    "array_direct_method": "pine_na_reference",
    "array_bound_method": "pine_na_reference",
    "array_bound_namespace": "pine_na_reference",
    "array_bound_far": "pine_na_reference",
    "array_bound_na_branch": "pine_na_reference",
    # The helper makes the same call on the same missing ID.
    "array_helper": "pine_na_reference",
    "array_direct_helper": "pine_na_reference",
    "matrix_direct": "pine_na_reference",
    "matrix_bound": "pine_na_reference",
    "text_of_a_past": "pine_na_reference",
    "text_of_a_past_in_a_format": "pine_na_reference",
    "text_of_a_past_in_a_function": "pine_na_reference",
    "text_of_a_past_or_na": "pine_na_reference",
    "text_of_a_choice": "pine_na_reference",
    "text_of_a_past_matrix": "pine_na_reference",
    "text_of_na": "pine_na_reference",
    "text_of_na_in_a_format": "pine_na_reference",
    "text_of_na_for_strings": "pine_na_reference",
    "text_of_na_in_a_field": "pine_na_reference",
    "text_of_na_for_a_matrix": "pine_na_reference",
    "map_direct": "pine_na_reference",
    "map_bound": "pine_na_reference",
    "map_change": "pine_array_error",
    "udt_field": "pine_na_reference",
    "legacy_assignment_missing": "pine_array_error",
}


@pytest.mark.parametrize("name", sorted(SUCCESS))
def test_success_shapes_transpile_and_compile(name):
    cpp = transpile(SUCCESS[name][0])
    if name.startswith("array") or name in ("probe", "empty_array"):
        assert "_PFArrayHistoryValue<std::vector<" in cpp
        assert "b = a[1];" not in cpp
    compile_cpp(cpp, label=name)


@pytest.mark.parametrize("name", sorted(ERRORS))
def test_runtime_error_shapes_transpile_and_compile(name):
    cpp = transpile(ERRORS[name][0])
    if name in ("array_helper", "array_direct_helper"):
        # The prior array's ID, including na, reaches the parameter.
        assert "_pf_collection_hist_a.reference(1)" in cpp
        assert "_pf_collection_hist_a.value(1)" not in cpp
    compile_cpp(cpp, label=name)


def test_success_witnesses_run_without_signals(tmp_path):
    engine = skip_unless_e2e_env()
    feed = chart_feed_head(engine, tmp_path, 24)
    builds = {name: Build(source, trace=True) for name, (source, _) in SUCCESS.items()}
    runs = execute_all(engine, feed, tmp_path, builds)
    for name, (_, count) in SUCCESS.items():
        run = ok(runs, name)
        assert trade_count(run.trades["default"]) == count, name
        if name != "probe":
            values = [record["value"] for record in run.traces["default"]
                      if record["name"] == "valid"]
            assert values == [1] * 24, name


def test_na_methods_raise_instead_of_signalling(tmp_path):
    engine = skip_unless_e2e_env()
    feed = chart_feed_head(engine, tmp_path, 4)
    builds = {name: Build(source) for name, (source, _) in ERRORS.items()}
    runs = execute_all(engine, feed, tmp_path, builds)
    for name, (_, message) in ERRORS.items():
        assert_run_stopped_with(runs, name, FAILURE_CODES[name], message)


def test_every_error_case_names_its_failure_code():
    assert set(FAILURE_CODES) == set(ERRORS)
