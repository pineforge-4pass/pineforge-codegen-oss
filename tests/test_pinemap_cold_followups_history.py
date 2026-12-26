"""Cold-review regressions for deferred history and generated-name safety."""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _compile as compile_env


@pytest.mark.parametrize(
    "source",
    [
        '''//@version=6
strategy("nested array map-bearing matrix declaration")
type Outer
    array<map<string, int>> items
var matrix<Outer> values = na
''',
        '''//@version=6
strategy("nested array map-bearing matrix constructor")
type Outer
    array<map<string, int>> items
var matrix<Outer> values = matrix.new<Outer>()
''',
        '''//@version=6
strategy("transitive nested array map-bearing matrix")
type Inner
    array<map<string, int>> items
type Outer
    array<Inner> nested
unused(matrix<Outer> values) => 0
observed = 0
''',
    ],
)
def test_a_matrix_holds_a_type_with_maps_in_its_arrays(source: str) -> None:
    """Not measured on TradingView."""
    compile_env.compile_cpp(transpile(source), label="matrix-of-types-with-maps")


@pytest.mark.parametrize("persistent_first", [True, False])
def test_cross_callable_persistent_map_keeps_scalar_history_apart(
    persistent_first: bool,
) -> None:
    owner = '''owner() =>
    var slot = map.new<string, int>()
    slot.put("x", 1)
    slot.size()
'''
    previous = '''previous() =>
    float slot = close
    slot[1]
'''
    body = owner + previous if persistent_first else previous + owner
    source = (
        '//@version=6\nstrategy("cross callable history collision")\n'
        + body
        + 'owner_value = owner()\nprevious_value = previous()\n'
    )
    # Every declaration whose history is read keeps a buffer of its own
    # (docs/PUBLIC_CONTRACT.md).
    cpp = transpile(source)
    assert "Series<double> slot__pfhist1;" in cpp
    # The map holds one entry, and the close of one bar back is 14.
    assert compile_env.run_emitted_tu(cpp, r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {Bar{13, 15, 11, 14, 1, 0}, Bar{14, 17, 12, 16, 1, 60000}};
    strategy.run(bars, 2);
    if (!strategy.last_error().empty()) return 1;
    std::cout << strategy.owner_value << ' ' << strategy.previous_value;
}
''', opt="-O0", label="persistent map beside a scalar history") == "1 14"


def test_cross_callable_nonpersistent_map_keeps_scalar_history_valid() -> None:
    source = '''//@version=6
strategy("cross callable nonpersistent map")
owner() =>
    slot = map.new<string, int>()
    slot.put("x", 1)
    slot.size()
previous() =>
    float slot = close
    slot[1]
owner_value = owner()
previous_value = previous()
'''
    compile_env.compile_cpp(
        transpile(source), label="cross-callable-nonpersistent-map"
    )


@pytest.mark.parametrize(
    ("source", "expected_token"),
    [
        (
            '''//@version=6
strategy("pair loop UDF collision")
__pf_map_iter_0() => 7
var pairs = map.new<string, int>()
pairs.put("x", 1)
observed = 0
for [key, value] in pairs
    observed := __pf_map_iter_0() + value
''',
            "auto __pf_map_iter_1 = pairs;",
        ),
        (
            '''//@version=6
strategy("pair loop UDT collision")
type __pf_map_iter_0
    int value
var pairs = map.new<string, int>()
pairs.put("x", 1)
var __pf_map_iter_0 observed = na
for [key, value] in pairs
    observed := __pf_map_iter_0.new(value)
''',
            "auto __pf_map_iter_1 = pairs;",
        ),
    ],
)
def test_pair_loop_temporaries_reserve_callable_and_udt_names(
    source: str, expected_token: str
) -> None:
    cpp = transpile(source)
    assert expected_token in cpp
    assert "auto __pf_map_iter_0 = pairs;" not in cpp
    compile_env.compile_cpp(cpp, label="pair-loop-authored-name-collision")
