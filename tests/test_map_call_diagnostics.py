"""Fail-closed diagnostics for duplicate kwargs and malformed map calls.

Frozen hashes compare legacy_cpp-normalised lowering, not the additive settings
scaffold or exception wrappers; test_checked_settings tests actual emissions.
"""

from __future__ import annotations

import csv
from hashlib import sha256

import pytest

from tests._e2e import Build, chart_feed_head, execute_all, ok, skip_unless_e2e_env
from tests._legacy_cpp import (
    legacy_cpp, with_country_derivation, without_loop_watchdog, without_restore_script_state,
    without_source_rename,
)
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests.test_map_param_methods import _compile_and_run
from tests._numeric_expected import (
    integer_arithmetic, integer_to_double, prior_held_widths, require_numeric_hunk,
)


def test_duplicate_keyword_argument_is_a_parser_compile_error():
    source = '''//@version=6
strategy("duplicate", overlay=true, overlay=false)
'''

    with pytest.raises(CompileError) as caught:
        transpile(source, filename="duplicate-keyword.pine")

    assert str(caught.value) == (
        "duplicate-keyword.pine:2:37: duplicate keyword argument 'overlay'"
    )
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.phase is Phase.PARSER
    assert diagnostic.location.line == 2
    assert diagnostic.location.col == 37
    assert diagnostic.hint == (
        "Remove one 'overlay=' binding; "
        "a keyword argument may be specified only once."
    )


_VALID_EXISTING_FORMS = '''//@version=6
strategy("valid map calls")
var map<string, int> global_values = map.new<string, int>()
var map<string, int> global_source = map.new<string, int>()

typed_keywords(map<string, int> target, map<string, int> source) =>
    target.put(key="a", value=1)
    first = target.get(key="a")
    present = target.contains(key="a")
    removed = target.remove(key="a")
    target.put_all(id2=source)
    target.clear()
    first + removed + (present ? 1 : 0)

map.put(global_source, "source", 2)
map.put(global_values, "global", 3)
global_read = map.get(global_values, "global")
global_has = map.contains(global_values, "global")
global_size = map.size(global_values)
global_keys = map.keys(global_values)
global_vals = map.values(global_values)
global_copy = map.copy(global_values)
map.put_all(global_values, global_source)
local_read = global_values.get("global")
observed = typed_keywords(global_values, global_source)
'''


def test_valid_existing_positional_and_typed_keyword_forms_do_not_drift():
    cpp = prior_held_widths(
        transpile(_VALID_EXISTING_FORMS),
        "global_read", "local_read", "first", "removed", arrays=("global_vals",))
    # The integer sum now preserves missingness before its float return.
    total = integer_arithmetic(
        integer_arithmetic("first", "+", "removed"), "+", "((present) ? (1) : (0))",
    )
    cpp = require_numeric_hunk(
        cpp, "return ((first + removed) + ((present) ? (1) : (0)));",
        f"return {integer_to_double(total)};",
    )
    projected = with_country_derivation(without_source_rename(legacy_cpp(cpp)))
    assert sha256(projected.encode()).hexdigest() == (
        "c4fb682ba73c036243b7c5143bc92465473e9087054d5974fda1b569937b560a"
    )


def _integer_map_get_return_hunk(receiver: int, argument: int) -> tuple[str, str]:
    value = (
        f"[&](auto&& __pf_map_receiver_{receiver})->decltype(auto){{ "
        f"return [&](auto&& __pf_map_param_arg_{argument})->decltype(auto){{ "
        f"return __pf_map_receiver_{receiver}.get(__pf_map_param_arg_{argument}); "
        '}((std::string("key"))); }((map))'
    )
    return f"return {value};", f"return {integer_to_double(value)};"


@pytest.mark.parametrize(
    ("source", "expected_hash", "hunks", "wide"),
    [
        (
            '''//@version=6
strategy("map parameter shadow")
probe(map<string, int> map) =>
    map.get("key")
observed = probe(map.new<string, int>())
''',
            "980b72d3c8345a3e40a7362b87fec14329241dce3bed7be616f599f267e5517f",
            # a579dae1 types the helper's result from the map its parameter
            # binds (int), and with it the variable that reads it: main emits
            # them as double behind no adapter. The three declarations are
            # the whole difference from main's C++ (measured: a diff of the two
            # emissions, 3 hunks), so the digest stays main's.
            (
                ("    double observed = 0.0;\n", "    int observed = 0;\n"),
                ("        this->observed = 0.0;\n", "        this->observed = 0;\n"),
                ("    double probe(PineMap<std::string, int> map) {",
                 "    int probe(PineMap<std::string, int> map) {"),
            ),
            ("observed", "probe"),
        ),
        (
            '''//@version=6
strategy("local map shadow")
probe() =>
    map = map.new<string, int>()
    map.put("key", 1)
    map.get("key")
observed = probe()
''',
            "457ea8d34bd8f3d44876b8852340f2387ee43ff1715f7199f5cdb18dd0a08438",
            (_integer_map_get_return_hunk(1, 2),),
            (),
        ),
        (
            '''//@version=6
strategy("global map shadow")
map<string, int> map = map.new<string, int>()
map.put("key", 1)
observed = map.get("key")
''',
            "7a84e8d8bae17bfb4b79404b3066967abaf052604f8be6cceed039d8ff84974c",
            (),
            ("observed",),
        ),
    ],
)
def test_lexical_identifier_named_map_remains_a_receiver(
    source: str,
    expected_hash: str,
    hunks: tuple,
    wide: tuple,
):
    cpp = prior_held_widths(transpile(source), *wide)
    # The helper that reads a map of another scope keeps its existing double
    # signature: a missing integer getter needs conversion at that return; the
    # global getter stays integer. The helper that takes the map as a parameter
    # is int (its hunks above require that signature).
    if hunks and "    int probe(" not in cpp:
        assert "    double probe(" in cpp
    for previous, expected in hunks:
        cpp = require_numeric_hunk(cpp, previous, expected)
    assert sha256(with_country_derivation(legacy_cpp(cpp)).encode()).hexdigest() == expected_hash


_LATER_GLOBAL_MAP_SOURCE = '''//@version=6
strategy("source order map")
target = map.new<string, int>()
map.put(target, "before", 3)
before = map.get(target, "before")
map<string, int> map = map.new<string, int>()
map.put("after", 4)
after = map.get("after")
observed = before * 10 + after
'''


_SECURITY_TF_CLONED_MAP_CALL_SOURCE = '''//@version=6
strategy("synthetic map source order")
lookup = map.new<string, string>()
map.put(lookup, "D", "D")
tfInput = input.string("D", "TF")
tf = map.get(lookup, tfInput)
foreign = request.security(syminfo.tickerid, tf, close)
map<string, string> map = map.new<string, string>()
observed = foreign
'''


def test_security_timeframe_clone_keeps_preceding_map_namespace_source_order():
    cpp = transpile(
        _SECURITY_TF_CLONED_MAP_CALL_SOURCE,
        filename="synthetic-map-source-order.pine",
    )

    # Hashed with the rollback hook body removed (it is covered by its own
    # tests): everything else in the emission is exactly what it was.
    projected = with_country_derivation(legacy_cpp(without_restore_script_state(cpp)))
    assert sha256(projected.encode()).hexdigest() == (
        "75a5ceff2025ef91d4a537c7ee30a2e60cb026308d7d6beeeca4c0da2feec112"
    )


def test_security_timeframe_clone_keeps_visible_map_receiver_source_order():
    source = '''//@version=6
strategy("synthetic lexical map source order")
map<string, string> map = map.new<string, string>()
map.put("D", "D")
tfInput = input.string("D", "TF")
tf = map.get(tfInput)
foreign = request.security(syminfo.tickerid, tf, close)
observed = foreign
'''

    cpp = transpile(source, filename="synthetic-lexical-map-source-order.pine")

    projected = with_country_derivation(legacy_cpp(without_restore_script_state(cpp)))
    assert sha256(projected.encode()).hexdigest() == (
        "fc79fefc3aa4fdbb4f0c712cb27c19f5189f8d18245c1bc7dede1ca294ca7d22"
    )


_NESTED_LEXICAL_MAP_ROOT_SOURCE = '''//@version=6
strategy("nested map root")
type Holder
    map<string, int> values
Holder map = Holder.new(map.new<string, int>())
map.values.put("key", 7)
observed = map.values.get("key")
'''


def test_namespace_name_is_refused_for_a_user_defined_map_holder():
    with pytest.raises(CompileError) as caught:
        transpile(_NESTED_LEXICAL_MAP_ROOT_SOURCE, filename="map-holder.pine")
    assert len(caught.value.diagnostics) == 1
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    # A Holder object named map collides with the namespace used by its field.
    assert diagnostic.code == "PF-E2065"
    assert diagnostic.message == (
        "Invalid object name: map. Namespaces of built-ins cannot be used."
    )
    assert diagnostic.args == {"name": "map"}
    assert diagnostic.hint is None
    assert diagnostic.location.file == "map-holder.pine"
    # The typed declaration starts at column 1 after two header and two type lines.
    assert (diagnostic.location.line, diagnostic.location.col) == (5, 1)


def test_map_field_on_a_user_defined_object_runtime():
    source = '''//@version=6
strategy("nested map root")
type Holder
    map<string, int> values
Holder holder = Holder.new(map.new<string, int>())
holder.values.put("key", 7)
observed = holder.values.get("key")
'''
    # The same field map receives 7 at "key" before get reads it on the first bar.
    assert _run_observed(transpile(source)) == 7.0


_BLOCK_LOCAL_VALUES_ISOLATION_SOURCE = '''//@version=6
strategy("block map isolation")
target = map.new<string, int>()
observed = 0
if bar_index >= 0
    localValues = map.new<string, int>()
    localValues.put("local", 9)
    observed := localValues.get("local")
if bar_index >= 0
    map.put(target, "sibling", 2)
    observed := observed * 10 + map.get(target, "sibling")
map.put(target, "outside", 3)
observed := observed * 10 + map.get(target, "outside")
'''


def test_map_namespace_call_after_an_expired_block_local():
    """TradingView accepts namespace map calls after the local's scope ends."""
    source = '''//@version=6
strategy("pq2c", currency=currency.NONE, initial_capital=1000000)
target = map.new<string, int>()
if bar_index >= 0
    map = map.new<string, int>()
map.put(target, "outside", 3)
observed = map.get(target, "outside")
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = 1)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
'''
    cpp = transpile(source)
    assert "class GeneratedStrategy" in cpp


_EXPIRED_MAP_LOCAL_VALUE_SOURCE = '''//@version=6
strategy("Map value after an expired block local named map", currency=currency.NONE, initial_capital=1000000)
target = map.new<string, int>()
if bar_index >= 0
    map = map.new<string, int>()
map.put(target, "first", 3)
map.put(target, "second", 4)
tradeQty = (map.get(target, "first") + 10 * map.get(target, "second") + 100 * map.size(target)) / 100.0
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = tradeQty)
if bar_index > 6 and bar_index % 7 == 5
    strategy.close("L")
'''


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(_EXPIRED_MAP_LOCAL_VALUE_SOURCE, id="map"),
        pytest.param(
            _EXPIRED_MAP_LOCAL_VALUE_SOURCE.replace("    map = ", "    scratch = "),
            id="scratch",
        ),
    ],
)
def test_map_namespace_calls_after_expired_local_match_tradingview_quantity(
    source, tmp_path,
):
    """TradingView measured entry quantity 2.43; the neutral-name twin agrees.

    Tape sha256: 927f04c9d4efc9ba9801f3c67d55516549e682408dfa1e404ea8e00b80eeadee.
    """
    engine = skip_unless_e2e_env()
    feed = chart_feed_head(engine, tmp_path, 64)
    runs = execute_all(engine, feed, tmp_path, {"map_value": Build(source)})
    outcome = ok(runs, "map_value")
    rows = csv.DictReader(outcome.trades["default"].decode("utf-8-sig").splitlines())
    quantities = [float(row["Qty"]) for row in rows if row["Type"].startswith("Entry")]
    assert quantities, "Expected entries from the TradingView-measured source"
    assert all(quantity == 2.43 for quantity in quantities), quantities


def test_map_namespace_calls_after_a_differently_named_block_local_runtime():
    cpp = transpile(_BLOCK_LOCAL_VALUES_ISOLATION_SOURCE)
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.observed << "\n";
}
'''
    # The local contributes 9, then namespace reads give 9*10+2=92 and 92*10+3=923.
    assert float(_compile_and_run(cpp + driver)) == 923.0


_FOR_BLOCK_LOCAL_MAP_SOURCE = '''//@version=6
strategy("for block map")
observed = 0
for i = 0 to 0
    map = map.new<string, int>()
    map.put("key", 8)
    observed := map.get("key")
'''


@pytest.mark.parametrize(
    ("source", "expected_hash", "expected_value", "hunks", "wide"),
    [
        (
            _LATER_GLOBAL_MAP_SOURCE,
            "f41415c49f64ccd1f75f7da8188c19d1691bfaa9b8cf3312067c7db462601cce",
            34.0,  # The namespace read returns 3 and the later receiver read returns 4: 3*10+4.
            (("observed = ((before * 10) + after);",
              "observed = " + integer_to_double(integer_arithmetic(
                  integer_arithmetic("before", "*", "10"), "+", "after",
              )) + ";"),),
            ("before", "after"),
        ),
        (
            _FOR_BLOCK_LOCAL_MAP_SOURCE,
            "0c298804748ceb8395a7fe9aa628bab66ff09ffefe3a3061ba0f6c92f72964d1",
            8.0,  # The sole iteration puts 8 at "key" and reads it before leaving the block.
            (),
            ("observed",),
        ),
    ],
)
def test_map_namespace_resolution_respects_source_order_and_lexical_roots(
    source: str,
    expected_hash: str,
    expected_value: float,
    hunks: tuple,
    wide: tuple,
):
    cpp = transpile(source)
    pinned = without_loop_watchdog(cpp) if source == _FOR_BLOCK_LOCAL_MAP_SOURCE else cpp
    pinned = prior_held_widths(pinned, *wide)
    for previous, expected in hunks:
        pinned = require_numeric_hunk(pinned, previous, expected)
    assert sha256(with_country_derivation(legacy_cpp(pinned)).encode()).hexdigest() == expected_hash
    assert _run_observed(cpp) == expected_value


def _run_observed(cpp: str) -> float:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << "\n";
        return 2;
    }
    std::cout << strategy.observed << "\n";
}
'''
    return float(_compile_and_run(cpp + driver))


def _typed_method_source(expression: str) -> str:
    return f'''//@version=6
strategy("invalid typed map call")
probe(map<string, int> target, map<string, int> source) =>
    {expression}
observed = probe(map.new<string, int>(), map.new<string, int>())
'''


def _functional_source(expression: str) -> str:
    return f'''//@version=6
strategy("invalid functional map call")
target = map.new<string, int>()
source = map.new<string, int>()
observed = {expression}
'''


def _local_method_source(expression: str) -> str:
    return f'''//@version=6
strategy("invalid local map call")
probe() =>
    target = map.new<string, int>()
    {expression}
observed = probe()
'''


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            _typed_method_source("target.put_all(from=source)"),
            "map.put_all: unknown keyword argument 'from'",
        ),
        (
            _functional_source("map.put_all(id=target, from=source)"),
            "map.put_all: unknown keyword argument 'from'",
        ),
        (
            _typed_method_source('target.get(foo="x")'),
            "map.get: unknown keyword argument 'foo'",
        ),
        (
            _typed_method_source("target.get()"),
            "map.get: missing required argument 'key'",
        ),
        (
            _functional_source("target.get()"),
            "map.get: missing required argument 'key'",
        ),
        (
            _local_method_source('target.get("x", "y")'),
            "map.get: too many positional arguments (expected 1, got 2)",
        ),
        (
            _typed_method_source('target.get("x", key="y")'),
            "map.get: argument 'key' passed both positionally and by keyword",
        ),
        (
            _typed_method_source('target.get("x", "y")'),
            "map.get: too many positional arguments (expected 1, got 2)",
        ),
    ],
)
def test_invalid_map_bindings_raise_stable_compile_errors(source: str, message: str):
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="invalid-map-call.pine")

    assert caught.value.diagnostics[0].phase is Phase.CODEGEN
    assert caught.value.diagnostics[0].message == message
    assert str(caught.value).startswith("invalid-map-call.pine:")


@pytest.mark.parametrize(
    ("expression", "positional"),
    [
        ('map.get(id=target, key="x")', 'map.get(target, "x")'),
        ('map.get(target, key="x")', 'map.get(target, "x")'),
        ('target.get(key="x")', 'target.get("x")'),
    ],
)
def test_valid_map_keyword_bindings_transpile(expression: str, positional: str):
    assert transpile(
        _functional_source(expression), filename="valid-map-call.pine"
    ) == transpile(
        _functional_source(positional), filename="valid-map-call.pine"
    )
