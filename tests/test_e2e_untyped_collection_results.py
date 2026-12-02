"""An untyped variable bound to a call that returns an array is an array.

``r = m.row(0)`` declared ``r`` as ``std::vector<double>``, but the
namespace forms ``matrix.row(m, 0)``, ``matrix.col`` and
``matrix.eigenvalues``, and both forms of ``array.abs``,
``array.standardize`` and ``array.sort_indices``, fell through
``_type_spec_from_expr`` to the scalar default: ``double r`` then took a
vector and the TU did not compile (earlier open findings: matrix.row).
Each now yields an array spec -- a row or column of the matrix's element
type, eigenvalues and the numeric transforms as vectors of doubles, and
sort_indices as a vector of integers.

TradingView's tape of ``fixtures/open_items_tv/untyped_collections``
spells a read of each binding on every exit bar; the replay
compares every exit comment. Each shape also compiles bound to a global and
to a function local.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests._e2e import Build, execute_all, ok, skip_unless_e2e_env
from tests._tv_tapes import FIXTURES, exit_misses, tape, window_feed
from tests.test_array_retained_alias import HEADER as RETAINED_ARRAY_HEADER
from tests.test_named_array_constructors import HEADER as CONSTRUCTOR_HEADER
from tests.test_string_split_empty_separator import DRIVER


def test_the_untyped_collection_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    feed = window_feed(engine, tmp_path)
    runs = execute_all(engine, feed, tmp_path, {
        "untyped_collections": Build((FIXTURES / "untyped_collections.pine").read_text())})
    ok(runs, "untyped_collections")
    trades = tape("untyped_collections")
    assert len(trades) == 7
    misses = exit_misses(engine, tmp_path / "untyped_collections", feed, trades)
    assert not misses, misses[:3]


SETUP = ("m = matrix.new<float>(2, 2, 1.0)\n"
         "a = array.from(3.0, -1.0, 2.0, close)\n")
CALLS = {
    "matrix_row": "matrix.row(m, 1)",
    "matrix_col": "matrix.col(m, 0)",
    "matrix_eigenvalues": "matrix.eigenvalues(m)",
    "array_abs": "array.abs(a)",
    "array_abs_method": "a.abs()",
    "array_standardize": "array.standardize(a)",
    "array_standardize_method": "a.standardize()",
    "array_sort_indices": "array.sort_indices(a)",
    "array_sort_indices_method": "a.sort_indices()",
}


def _script(call: str, local: bool) -> str:
    head = '//@version=6\nstrategy("untyped collection", overlay = true)\n'
    if local:
        body = ("f() =>\n" + "".join(f"    {line}\n" for line in SETUP.splitlines())
                + f"    r = {call}\n    array.sum(r)\nv = f()\n")
    else:
        body = SETUP + f"r = {call}\nv = array.sum(r)\n"
    return head + body + "if v > 1\n    strategy.entry(\"L\", strategy.long)\n"


@pytest.mark.parametrize("local", [False, True], ids=["global", "local"])
@pytest.mark.parametrize("shape", sorted(CALLS))
def test_an_untyped_array_result_is_declared_an_array(shape, local):
    cpp = transpile(_script(CALLS[shape], local))
    element = "int" if shape in {"array_sort_indices", "array_sort_indices_method"} else "double"
    assert f"std::vector<{element}> r" in cpp
    assert "double r = 0.0;" not in cpp
    compile_env.compile_cpp(cpp, label=f"untyped {shape}")


FORMAT = '''//@version=6
strategy("Format a collection value")
fmt(value) => str.tostring(value, "#.####")
integerText = fmt(0)
'''


@pytest.mark.parametrize("body, expected", [
    pytest.param(
        "samples = array.from(2.0, 2.0, 5.0, 6.08)\n"
        "value = array.get(array.standardize(samples), 2)\n"
        "textValue = fmt(value)\n", "0.6793", id="standardized-element",
    ),
    pytest.param(
        "samples = array.from(1.25, 0.75)\n"
        "indices = array.sort_indices(samples)\n"
        "textValue = fmt(array.get(samples, array.get(indices, 0)))\n",
        "0.75", id="sample-at-sort-index",
    ),
    pytest.param(
        "samples = array.from(0.75)\nmore = array.from(1.25)\n"
        "textValue = fmt(array.get(array.concat(samples, more), 1))\n",
        "1.25", id="concatenated-element",
    ),
    pytest.param(
        "m = matrix.new<float>(1, 1, 1.25)\n"
        "textValue = fmt(array.get(matrix.row(m, 0), 0))\n",
        "1.25", id="matrix-row-element",
    ),
    pytest.param(
        "entries = map.new<int, float>()\nmap.put(entries, 1, 1.25)\n"
        "textValue = fmt(array.get(map.values(entries), 0))\n",
        "1.25", id="map-values-element",
    ),
    pytest.param(
        "entries = map.new<int, float>()\nmap.put(entries, 1, 1.25)\n"
        "textValue = fmt(map.get(entries, 1))\n", "1.25", id="map-value",
    ),
    pytest.param(
        "type Reading\n    float amount\n"
        "entry = Reading.new(1.25)\ntextValue = fmt(entry.amount)\n",
        "1.25", id="record-field",
    ),
    pytest.param(
        "type Reading\n    float amount\n"
        "textValue = fmt(Reading.new(1.25).amount)\n",
        "1.25", id="temporary-record-field",
    ),
    pytest.param(
        "read(values) => fmt(array.get(values, 0))\n"
        "samples = array.from(1.25)\ntextValue = read(samples)\n",
        "1.25", id="untyped-array-parameter",
    ),
    pytest.param(
        "samples = array.from(2.0, 2.0, 5.0, 6.08)\n"
        "string textValue = \"\"\n"
        "for [index, item] in array.standardize(samples)\n"
        "    if index == 2\n        textValue := fmt(item)\n",
        "0.6793", id="indexed-loop-element",
    ),
])
def test_untyped_formatter_keeps_the_collection_value(body, expected):
    source = FORMAT + body + "plot(str.length(integerText) + str.length(textValue))\n"
    driver = DRIVER.replace("// OBSERVE", 'std::cout << strategy.integerText << " " << strategy.textValue;')
    output = compile_env.run_emitted_tu(
        transpile(source), driver, opt="-O0", label="collection value formatting",
    )
    assert output == f"0 {expected}"


def test_untyped_formatter_keeps_the_lower_timeframe_value():
    source = FORMAT + '''prices = request.security_lower_tf(syminfo.tickerid, "1", close)
observations = array.size(prices)
string textValue = ""
if observations > 0
    textValue := fmt(array.get(prices, 0))
plot(observations + str.length(textValue))
'''
    driver = (
        DRIVER.replace("bars(3)", "bars(30)")
        .replace("100.0 + double(i)", "1.25")
        .replace('"1", "1"', '"1", "5"')
        .replace("// OBSERVE",
                 'std::cout << strategy.observations << "\\n" << strategy.textValue;')
    )
    output = compile_env.run_emitted_tu(
        transpile(source), driver, opt="-O0", label="lower timeframe value formatting",
    )
    count, _, actual = output.partition("\n")
    assert count.isdecimal() and int(count) > 0, (
        f"NOT COMPARED: lower timeframe values present {count!r}, expected at least 1"
    )
    assert actual == "1.25"


_MAP_ENTRIES = (
    ("counts", "int", "float", (("1", 1.25), ("4294967297", 2.75))),
    ("levels", "float", "int", (("1.2500001", 31), ("1.2500002", 32))),
    ("flags", "bool", "int", (("false", 41), ("true", 42))),
    ("colors", "color", "int", (("color.red", 51), ("color.blue", 52))),
)


def _map_key_script():
    lines = ['//@version=6', 'strategy("Read two keys from each map")']
    reads = []
    for name, key_type, value_type, pairs in _MAP_ENTRIES:
        lines.append(f"{name} = map.new<{key_type}, {value_type}>()")
        lines.extend(f"map.put({name}, {key}, {value})" for key, value in pairs)
        reads.extend(f"{name}Read{i} = map.get({name}, {key})"
                     for i, (key, _) in enumerate(pairs))
    sizes = " + ".join(f"map.size({name})" for name, _, _, _ in _MAP_ENTRIES)
    return "\n".join([*lines, *reads, f"totalSize = {sizes}", ""])


# measured on TradingView with owned scripts (2026-12-03).
def test_four_map_key_types_transpile():
    assert "class GeneratedStrategy" in transpile(_map_key_script())


# measured on TradingView with owned scripts (2026-12-03).
def test_four_map_key_types_retrieve_both_entries():
    fields = [f"strategy.{name}Read{i}" for name, _, _, pairs in _MAP_ENTRIES
              for i in range(len(pairs))]
    observe = 'std::cout << ' + ' << " " << '.join([*fields, "strategy.totalSize"]) + ";"
    output = compile_env.run_emitted_tu(
        transpile(_map_key_script()), DRIVER.replace("// OBSERVE", observe),
        opt="-O0", label="map keys",
    )
    values = [str(value) for _, _, _, pairs in _MAP_ENTRIES for _, value in pairs]
    count = sum(len(pairs) for _, _, _, pairs in _MAP_ENTRIES)
    assert output == " ".join([*values, str(count)])


# measured on TradingView with owned scripts (2026-12-03).
def test_float_map_zeros_replace_one_entry():
    first, second, expected_size = 17, 29, 1
    source = f'''//@version=6
strategy("Both zeros name one map key")
entries = map.new<float, int>()
map.put(entries, 0.0, {first})
map.put(entries, -0.0, {second})
entryCount = map.size(entries)
positiveRead = map.get(entries, 0.0)
negativeRead = map.get(entries, -0.0)
'''
    observe = ('std::cout << strategy.entryCount << " " << strategy.positiveRead'
               ' << " " << strategy.negativeRead;')
    output = compile_env.run_emitted_tu(
        transpile(source), DRIVER.replace("// OBSERVE", observe),
        opt="-O0", label="zero map keys",
    )
    assert output == f"{expected_size} {second} {second}"


# measured on TradingView with owned scripts (2026-12-03).
def test_float_map_na_replaces_one_entry():
    first, second, expected_size = 41, 53, 1
    source = f'''//@version=6
strategy("Repeated na names one map key")
entries = map.new<float, int>()
map.put(entries, na, {first})
map.put(entries, na, {second})
entryCount = map.size(entries)
missingRead = map.get(entries, na)
'''
    observe = 'std::cout << strategy.entryCount << " " << strategy.missingRead;'
    output = compile_env.run_emitted_tu(
        transpile(source), DRIVER.replace("// OBSERVE", observe),
        opt="-O0", label="na map keys",
    )
    assert output == f"{expected_size} {second}"


@pytest.mark.parametrize("source, expected", [
    pytest.param(
        CONSTRUCTOR_HEADER + "values = array.from(time, time + 1)\n"
        "b = array.copy(values)\nc = b.slice(0, 1)\nobserved = c.size()\n",
        "1", id="copied-array-slice",
    ),
    pytest.param(
        RETAINED_ARRAY_HEADER + '''type Book
    array<int> stamps
method portion(array<int> values) =>
    values.slice(0, 0)
var source = array.new<int>()
var b = Book.new(source)
sliced = source.portion()
observed = b.stamps.size() + sliced.size()
''',
        "0", id="parameter-array-slice",
    ),
])
def test_slice_only_result(source, expected):
    output = compile_env.run_emitted_tu(
        transpile(source), DRIVER.replace("// OBSERVE", "std::cout << strategy.observed;"),
        opt="-O0", label="array slice",
    )
    assert output == expected
