"""Where a ``var`` array is built.

A ``var`` array declared inside a block was built nowhere (the first-bar
preamble skipped it and no declaration-site statement existed), so it stayed
an empty array. A ``var`` array whose initializer reads an input the script
later reassigns was built in the preamble, before that input was read, so it
held 0 where Pine holds the input's value. Both are now built by a one-shot
statement at the declaration; a top-level ``var`` aggregate that reads only
constants, bar fields or inputs the script keeps stays in the preamble.
"""

import re
from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_literal_get, legacy_settings_freeze

HEADER = '//@version=6\nstrategy("var aggregate init", initial_capital = 100000)\n'


def _preamble(cpp: str) -> str:
    start = cpp.index("if (!_var_initialized) {")
    return cpp[start:cpp.index("_var_initialized = true;", start)]


def test_var_array_in_a_block_is_built_where_the_block_first_reaches_it():
    cpp = transpile(
        HEADER
        + "float seen = -1000\n"
        "if bar_index >= 8\n"
        "    var arr = array.new<float>(size=2, initial_value=float(bar_index + 2))\n"
        "    seen := arr.get(0)\n"
        "plot(seen)\n"
    )
    assert re.search(
        r"if \(!_pf_var_init_arr\) \{\n[^\n]*\barr\b[^\n]*_pf_array_new_size", cpp
    ), cpp
    assert "_pf_array_new_size" not in _preamble(cpp)


def test_var_array_reading_a_reassigned_input_is_built_after_the_input_is_read():
    cpp = transpile(
        HEADER
        + 'x = input.float(2.0, "Seed", minval=1.0, maxval=4.0)\n'
        "var float[] values = array.new_float(2, x)\n"
        "x := x * 2.0\n"
        "plot(array.get(values, 0))\n"
    )
    read = cpp.index('x = get_input_double("Seed", 2.0);')
    build = cpp.index("_pf_array_new_size")
    assert read < build
    assert re.search(
        r"if \(!_pf_var_init_values\) \{\n[^\n]*\bvalues\b[^\n]*_pf_array_new_size", cpp
    ), cpp


def test_top_level_var_array_without_a_statement_read_stays_in_the_preamble():
    cpp = transpile(
        HEADER
        + "var a = array.new<float>(size=2, initial_value=float(bar_index + 2))\n"
        "plot(a.get(0))\n"
    )
    # ad7bb8c stages keyword arguments once, in parameter order.
    assert (
        "a = ([&](){ auto _pf_array_new_size_arg = (2); "
        "auto _pf_array_new_initial_value_arg = ((double)((pine_bar_index() + 2))); "
        "return [&](auto _pf_array_new_size, auto _pf_array_new_value){"
    ) in _preamble(cpp)
    assert "_pf_var_init_a" not in cpp


def test_var_array_reading_an_input_the_script_keeps_stays_in_the_preamble():
    cpp = transpile(
        HEADER
        + 'n = input.int(3, "N", minval=1, maxval=5)\n'
        "var arr = array.new_float(n, 0.0)\n"
        "plot(arr.size())\n"
    )
    assert "_pf_var_init_arr" not in cpp
    assert "arr = [&](auto _pf_array_new_size" in _preamble(cpp)


def test_local_write_does_not_delay_an_array_reading_the_global_input():
    cpp = transpile(HEADER + '''n = input.int(3, "Length")
if close > open
    int n = 4
    n += 1
var samples = array.new_float(n, 0.0)
plot(samples.size())
''')
    assert "samples = " in _preamble(cpp)
    assert "_pf_var_init_samples" not in cpp


def _guarded_assignment(cpp, name, owner=""):
    flag = f"{owner}_pf_var_init_{name}"
    guard = f"if (!{flag}) {{"
    assert cpp.count(guard) == 1
    assert cpp.index("strategy_entry(") < cpp.index(guard)
    assignment, latch, end = cpp.split(guard)[1].strip().splitlines()[:3]
    assert assignment.startswith(f"{owner}{name} = ")
    assert latch.strip() == f"{flag} = true;"
    assert end.strip() == "}"
    return assignment


@pytest.mark.parametrize("scope", ["var", "varip", "function", "block"])
def test_first_pop_follows_the_order_and_runs_once(scope):
    body = """var a = array.from(7.0)
if array.size(a) == 1
    strategy.entry("L", strategy.long)
var b = array.from(array.pop(a))
"""
    if scope == "function":
        source = "take() =>\n" + indent(body + "array.size(b)\n", "    ") + "plot(take())\n"
    elif scope == "block":
        source = "if bar_index >= 2\n" + indent(body + "counted = array.size(b)\n", "    ")
    else:
        source = body.replace("var b", f"{scope} b") + "plot(array.size(b))\n"

    cpp = transpile(HEADER + source)
    owner = "this->" if scope == "function" else ""
    pop = "__pf_array.pop_back();"
    assert cpp.count(pop) == 1
    assert pop in _guarded_assignment(cpp, "b", owner)


_ARRAY = "var a = array.from(7.0)\n"


@pytest.mark.parametrize("setup, condition, rhs", [
    pytest.param(_ARRAY, "a.size() == 1", "array.from(array.shift(a))", id="shift"),
    pytest.param(_ARRAY, "a.size() == 1", "array.from(a.pop())", id="method"),
    pytest.param(_ARRAY + "take() =>\n    array.clear(a)\n    1.0\n",
                 "a.size() == 1", "array.from(take())", id="clear"),
    pytest.param(_ARRAY + "take() =>\n    array.set(a, 0, 2.0)\n    1.0\n",
                 "a.get(0) == 7.0", "array.from(take())", id="set"),
    pytest.param(_ARRAY + "take() =>\n    array.push(a, 2.0)\n    1.0\n",
                 "a.size() == 1", "array.from(take())", id="push"),
    pytest.param('var m = map.new<string, int>()\n'
                 'store() =>\n    m.put("key", 1)\n    m\n',
                 "m.size() == 0", "store()", id="map"),
    pytest.param("var m = matrix.new<float>(1, 1, 7.0)\n"
                 "store() =>\n    m.set(0, 0, 2.0)\n    m\n",
                 "m.get(0, 0) == 7.0", "store()", id="matrix"),
    pytest.param(_ARRAY + "take() => a.pop()\nrelay() => take()\n",
                 "a.size() == 1", "array.from(relay())", id="global"),
    pytest.param("type Cell\n    float value\nvar c = Cell.new(7.0)\n"
                 "change() =>\n    c.value := 2.0\n    1.0\n",
                 "c.value == 7.0", "Cell.new(value=change())", id="field"),
    pytest.param("", "barstate.isfirst", "array.from(line.new(0, 1, 1, 2))", id="drawing"),
    pytest.param('send() =>\n    strategy.entry("second", strategy.long)\n    1.0\n',
                 "barstate.isfirst", "array.from(send())", id="order"),
    pytest.param('stopNow() =>\n    runtime.error("stop")\n    1.0\n',
                 "barstate.isfirst", "array.from(stopNow())", id="error"),
])
def test_effect_in_aggregate_follows_earlier_statement(setup, condition, rhs):
    source = (
        setup + f"if {condition}\n"
        '    strategy.entry("first", strategy.long)\n'
        f"var held = {rhs}\n"
    )
    cpp = transpile(HEADER + source)
    body = cpp[cpp.index("    void on_source_bar("):]
    assert len(re.findall(r"\bheld = ", body)) == 1
    _guarded_assignment(body, "held")


def test_copy_through_another_name_stays_after_the_write():
    cpp = transpile(HEADER + """identity(map<string, int> item) => item
store(map<string, int> target) =>
    target.put("key", 1)
    target
var original = map.new<string, int>()
var alias = identity(original)
var other = map.new<string, int>()
seen = original.size()
var held = store(alias)
var copied = original.copy()
var independent = other.copy()
plot(seen + copied.size() + independent.size())
""")
    body = cpp[cpp.index("    void on_source_bar("):]
    assert body.index("seen = ") < body.index("held = ") < body.index("copied = ")
    assert "independent = " in _preamble(cpp)


def test_alias_of_moved_array_binds_after_its_source():
    cpp = transpile(HEADER + _ARRAY + """var array<float> moved = array.from(a.pop())
var array<float> kept = moved
plot(kept.size())
""")
    body = cpp[cpp.index("    void on_source_bar("):]
    assert body.index("__pf_array.pop_back();") < body.index("if (!_pf_var_init_kept)")
    assert body.index("if (!_pf_var_init_kept)") < body.index(".pending(moved);")


def test_independent_initializers_keep_the_complete_program(tmp_path):
    revision = "28ee81b611076cdc380f31b5e894ff107f551f93"
    base = reference_codegen(revision)
    assert base is not None, f"NOT COMPARED: missing {revision}; candidate is the checkout"
    pine = tmp_path / "independent.pine"
    pine.write_text(HEADER + _ARRAY + """if array.size(a) == 1
    strategy.entry("L", strategy.long)
var b = array.from(a.get(0))
varip draws = array.from(math.random(0.0, 1.0, 42))
plot(b.size() + draws.size())
""", encoding="utf-8")
    before = transpile_json(pine, root=base)
    after = transpile_json(pine)
    assert before["ok"] and after["ok"] and before["cpp"] and after["cpp"], (
        "NOT COMPARED: expected two complete programs",
        (before["ok"], len(before.get("cpp") or ""), before.get("diagnostics")),
        (after["ok"], len(after.get("cpp") or ""), after.get("diagnostics")),
    )
    projected = legacy_literal_get(legacy_settings_freeze(after["cpp"]))
    assert projected.encode() == before["cpp"].encode()
