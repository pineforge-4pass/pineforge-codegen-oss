"""Atomic PineMap codegen, handle identity, and rollback regressions.

Frozen hashes compare legacy_cpp-normalised lowering, not the additive settings
scaffold or exception wrappers; test_checked_settings tests actual emissions.
"""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile

import pytest

from tests._legacy_cpp import legacy_cpp, with_country_derivation
from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests import _compile as compile_env
from tests.test_callable_compound_type_flow import signatures


_HANDLE_SOURCE = '''//@version=6
strategy("PineMap handles")
import examples/MapHandles/1 as handles
identity(map<string, int> value) => value
mutate_then_rebind(map<string, int> value) =>
    handles.rebind(value)
local_alias_then_rebind(map<string, int> value) =>
    handles.alias_rebind(value)
var map<string, int> original = map.new<string, int>()
var map<string, int> alias = identity(original)
var map<string, int> rebound = mutate_then_rebind(alias)
var map<string, int> copied = original.copy()
var map<string, int> temporary = identity(map.new<string, int>())
local_seen = local_alias_then_rebind(original)
original.put("after_copy", 30)
var map<string, int> ordered = map.new<string, int>()
var map<string, int> merge_source = map.new<string, int>()
ordered.put("b", 2)
ordered.put("a", 1)
ordered.put("c", 3)
ordered.put("a", 10)
ordered.remove("b")
ordered.put("b", 20)
merge_source.put("a", 100)
merge_source.put("d", 4)
ordered.put_all(merge_source)
'''


_HANDLE_LIBRARIES = {
    "examples/MapHandles/1": '''//@version=5
library("MapHandles")
export rebind(map<string, int> item) =>
    item.put("caller", 10)
    item := map.new<string, int>()
    item.put("private", 20)
    item
export alias_rebind(map<string, int> item) =>
    alias = item
    alias.put("local", 11)
    alias := map.new<string, int>()
    alias.put("local_private", 12)
    item.get("local")
''',
}


_ORDER_SOURCE = '''//@version=6
strategy("PineMap evaluation order")
var order = array.new<int>()
var target = map.new<string, int>()
receiver() =>
    order.push(1)
    target
next_key() =>
    order.push(2)
    "k"
next_value() =>
    order.push(3)
    7
choose() =>
    order.push(1)
    true
p1 = receiver().put(next_key(), next_value())
p2 = map.put(receiver(), next_key(), next_value())
p3 = (choose() ? target : target).put(next_key(), next_value())
'''


_COOF_SOURCE = '''//@version=6
strategy("PineMap COOF", calc_on_order_fills=true)
type Holder
    map<string, int> data
    bool active
type Nested
    Holder inner
var map<string, int> root = map.new<string, int>()
var map<string, int> alias = root
var map<string, int> independent = root.copy()
var map<string, int> nullable = na
var Holder holder = Holder.new(root, true)
var Nested nested = Nested.new(Holder.new(root, true))
var array<Holder> holders = array.from(Holder.new(root, true))
var array<bool> flags = array.from(true, false)
if barstate.isfirst
    root.put("seed", 1)
'''


_NULL_SOURCE = '''//@version=6
strategy("PineMap null IDs")
local_null_roundtrip() =>
    var map<string, int> local = na
    started_null = na(local)
    local := map.new<string, int>()
    local.put("temporary", 1)
    local := na
    started_null and na(local)
var map<string, int> global_null = map.new<string, int>()
global_null.put("temporary", 1)
global_null := na
global_null_ok = na(global_null)
local_null_ok = local_null_roundtrip()
'''


_MAP_LOOP_SOURCE = '''//@version=6
strategy("PineMap pair loop")
var pairs = map.new<string, int>()
pairs.put("b", 2)
pairs.put("a", 1)
var string observed_keys = ""
var int observed_values = 0
for [key, value] in pairs
    observed_keys += key
    observed_values := observed_values * 10 + value
'''


_CONTEXTUAL_NA_SOURCE = '''//@version=6
strategy("PineMap contextual na")
type H
    map<string, int> defaulted = na
    map<string, int> ternary_field
    map<string, int> if_field
bool cond = true
map<string, int> global_bare = na
map<string, int> global_left = cond ? na : map.new<string, int>()
map<string, int> global_right = cond ? map.new<string, int>() : na
map<string, int> global_if_left = if cond
    na
else
    map.new<string, int>()
map<string, int> global_if_right = if cond
    map.new<string, int>()
else
    na
var map<string, int> persistent_na = na
var H holder = H.new()
var H explicit_na = H.new(na, map.new<string, int>(), map.new<string, int>())
local_contexts(bool choose_na) =>
    map<string, int> local_bare = na
    map<string, int> local_left = choose_na ? na : map.new<string, int>()
    map<string, int> local_right = choose_na ? map.new<string, int>() : na
    map<string, int> local_if_left = if choose_na
        na
    else
        map.new<string, int>()
    map<string, int> local_if_right = if choose_na
        map.new<string, int>()
    else
        na
    local_left := choose_na ? map.new<string, int>() : na
    local_right := choose_na ? na : map.new<string, int>()
    local_if_left := if choose_na
        map.new<string, int>()
    else
        na
    local_if_right := if choose_na
        na
    else
        map.new<string, int>()
    na(local_bare) and not na(local_left) and na(local_right) and not na(local_if_left) and na(local_if_right)
local_ok = local_contexts(cond)
holder.ternary_field := cond ? na : map.new<string, int>()
holder.if_field := if cond
    map.new<string, int>()
else
    na
holder.defaulted := na
'''


_MAP_RETURN_PROPAGATION_SOURCE = '''//@version=6
strategy("PineMap return propagation")
type H
    map<string, int> m
method get(H h) => h.m
direct(H h) => h.m
identity(map<string, int> m) => m
make() => map.new<string, int>()
choose(bool cond, map<string, int> a, map<string, int> b) => cond ? a : b
choose_if(bool cond, map<string, int> a, map<string, int> b) =>
    if cond
        a
    else
        b
var map<string, int> base = map.new<string, int>()
base.put("seed", 7)
var H holder = H.new(base)
var method_lhs = holder.get()
var direct_lhs = direct(holder)
var identity_lhs = identity(base)
var made_copy = make().copy()
var selected_ternary = choose(true, base, make())
var selected_if = choose_if(false, make(), base)
method_previous = holder.get().put("method", 1)
ternary_previous = choose(true, base, make()).put("ternary", 2)
if_previous = choose_if(false, make(), base).put("if", 3)
direct_previous = direct(holder).put("direct", 4)
identity_previous = identity(base).put("identity", 5)
copy_previous = made_copy.put("copy", 6)
'''


_UNTYPED_MAP_SELECTION_SOURCE = '''//@version=6
strategy("PineMap untyped selection returns")
choose(cond, a, b) => cond ? a : b
branch(cond, a, b) =>
    if cond
        a
    else
        b
choose_na(cond, a) => cond ? na : a
branch_na(cond, a) =>
    if cond
        a
    else
        na
var left = map.new<string, int>()
var right = map.new<string, int>()
left.put("seed-left", 1)
right.put("seed-right", 2)
local_ternary(cond) =>
    local = cond ? na : left
    local
local_if(cond) =>
    local = if cond
        na
    else
        right
    local
selected = choose(true, left, right)
branched = branch(false, left, right)
nullable_selected = choose_na(false, left)
nullable_branched = branch_na(true, right)
nullable_absent = choose_na(true, left)
branch_absent = branch_na(false, right)
local_selected = local_ternary(false)
local_branched = local_if(false)
selected_previous = choose(true, left, right).put("selected", 10)
branched_previous = branch(false, left, right).put("branched", 20)
deep_previous = choose(false, left, right).copy().put("deep-copy", 30)
nullable_previous = choose_na(false, left).put("nullable", 40)
local_previous = local_if(false).put("local-if", 50)
'''


# Two functions of a script cannot call each other, but a version 5 library can
# hold two that do.
_CHAIN_LIBRARIES = {
    "examples/MapCycles/1": '''//@version=5
library("MapCycles")
cycle_passthrough(value) =>
    if false
        cycle_next(value)
    value
export cycle_next(value) => cycle_passthrough(value)
''',
}


# Only a parameter with a type takes na, as on TradingView (recorded on
# 23 December 2026), so the one of choose_nullable that is given na has one.
_UNTYPED_MAP_CHAIN_SOURCE = '''//@version=6
strategy("PineMap untyped wrapper chains")
import examples/MapCycles/1 as cycles
choose(cond, a, b) => cond ? a : b
select_layer(cond, a, b) => choose(cond, a, b)
choose_nullable(cond, a, map<string, int> b) => cond ? a : b
nullable_layer(cond, value) => choose_nullable(cond, value, na)
identity(value) => value
identity_layer(value) => identity(value)
deep_select(cond, a, b) => identity_layer(select_layer(cond, a, b))
effect_leaf(value) => value.put("effect", "propagated")
effect_middle(value) => effect_leaf(value)
effect_outer(value) => effect_middle(value)
var left = map.new<string, int>()
var right = map.new<string, int>()
var words = map.new<string, string>()
left.put("seed-left", 1)
right.put("seed-right", 2)
words.put("seed-text", "present")
selected = deep_select(true, left, right)
copied = deep_select(false, left, right).copy()
cycled = cycles.cycle_next(left)
nullable_selected = nullable_layer(true, left)
nullable_absent = nullable_layer(false, left)
selected_previous = deep_select(true, left, right).put("selected", 10)
effect_previous = effect_outer(words)
copy_previous = copied.put("copy-only", 20)
'''


def _find_engine_library() -> Path | None:
    explicit = os.environ.get("PINEFORGE_ENGINE_LIB")
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        return candidate if candidate.is_file() else None
    if compile_env._ENGINE_INC is None:
        return None
    candidates: list[Path] = []
    for pattern in ("build*/lib/libpineforge.a", "build*/lib/libpineforge.dylib"):
        candidates.extend(sorted(compile_env._ENGINE_INC.parent.glob(pattern)))
    return candidates[0].resolve() if candidates else None


def _compile_and_run(cpp_source: str, *, label: str) -> str:
    compile_env.skip_if_no_compile_env()
    engine_library = _find_engine_library()
    if engine_library is None:
        pytest.skip("built libpineforge not found; set PINEFORGE_ENGINE_LIB")
    assert compile_env._COMPILER is not None
    assert compile_env._ENGINE_INC is not None
    assert compile_env._EIGEN_INC is not None

    with tempfile.TemporaryDirectory(prefix=f"pineforge-{label}-") as tmp:
        source_path = Path(tmp) / "probe.cpp"
        executable = Path(tmp) / "probe"
        source_path.write_text(cpp_source)
        command = [
            compile_env._COMPILER,
            "-std=c++17",
            "-O0",
            *compile_env.STRATEGY_FP_FLAGS,
            "-I",
            str(compile_env._ENGINE_INC),
            "-I",
            str(compile_env._EIGEN_INC),
        ]
        if compile_env._GENERATED_INC is not None:
            command += ["-I", str(compile_env._GENERATED_INC)]
        command += [str(source_path), str(engine_library), "-pthread", "-o", str(executable)]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError(
                f"{label} failed to link\n"
                + "\n".join((built.stderr or built.stdout).splitlines()[:120])
            )
        ran = subprocess.run(
            [str(executable)], capture_output=True, text=True
        )
        if ran.returncode != 0:
            raise AssertionError(
                f"{label} exited {ran.returncode}\n"
                f"stdout:\n{ran.stdout}\nstderr:\n{ran.stderr}"
            )
        return ran.stdout


@pytest.mark.parametrize(
    ("source", "label"),
    [
        (_HANDLE_SOURCE, "pinemap_handles"),
        (_ORDER_SOURCE, "pinemap_order"),
        (_COOF_SOURCE, "pinemap_coof"),
        (_NULL_SOURCE, "pinemap_null"),
        (_MAP_LOOP_SOURCE, "pinemap_pair_loop"),
    ],
)
def test_pinemap_generated_sources_compile(source: str, label: str) -> None:
    compile_env.compile_cpp(
        transpile(source, libraries=_HANDLE_LIBRARIES), label=label
    )


def test_pinemap_emission_uses_handle_identity_and_recursive_checkpoints() -> None:
    handles = transpile(_HANDLE_SOURCE, libraries=_HANDLE_LIBRARIES)
    assert '#include <pineforge/map.hpp>' in handles
    # Recorded on TradingView: a whole number has 64 bits, in a map too.
    assert "PineMap<std::string, int64_t> identity(PineMap<std::string, int64_t> value)" in handles
    assert "PineMap<std::string, int64_t>& value" not in handles
    assert "PineMap<std::string, int64_t>::new_()" in handles
    assert ".copy()" in handles
    assert "std::unordered_map<std::string, int64_t>" not in handles

    checkpoint = transpile(_COOF_SOURCE)
    assert "::pfudt::pf_safe_Holder holder;" in checkpoint
    assert "PineMap<std::string, int64_t> data" in checkpoint
    assert "_PFCheckpointTraits<PineMap<_PFKey, _PFValue>>" in checkpoint
    assert "std::optional<typename map_type::Snapshot>" in checkpoint
    assert "struct _PFCheckpointTraits<_PFUdtRecord_Holder>" in checkpoint
    assert "decltype(_PFUdtRecord_Holder::data)" in checkpoint
    assert "struct _PFCheckpointTraits<_PFUdtRecord_Nested>" in checkpoint
    assert (
        "struct _PFCheckpointTraits<"
        "_PFUdtArena<::pfudt::pf_safe_Holder, _PFUdtRecord_Holder>>" in checkpoint
    )
    assert "_PFCheckpointTraits<std::vector<_PFElement, _PFAllocator>>" in checkpoint


def test_non_map_cpp_remains_exact_baseline_bytes() -> None:
    source = '''//@version=6
strategy("No map checkpoint", calc_on_order_fills=true)
var float scalar = 1.0
scalar += close
observed = scalar
'''
    cpp = transpile(source)
    # Whole-output pin includes the generated source-host constructor and
    # lifecycle reset. The ordinary non-map lowering remains unchanged.
    assert sha256(with_country_derivation(legacy_cpp(cpp)).encode()).hexdigest() == (
        "f66b57352c3c22e1b18379c92e437f3d61e7f3ca24e54efa3611ca9945c44b8e"
    )
    assert '#include <pineforge/map.hpp>' not in cpp
    assert "_PFCheckpointTraits" not in cpp


def test_null_record_can_be_stored_distinct_from_an_absent_key():
    """Not measured on TradingView."""
    cpp = transpile('''//@version=6
strategy("Nullable map value")
type Holder
    int value
var map<string, Holder> values = map.new<string, Holder>()
values.put("slot", na)
present = values.contains("slot")
emptyHandle = na(values.get("slot"))
missing = na(values.get("missing"))
''')
    assert compile_env.run_emitted_tu(cpp, r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{13, 15, 11, 14, 1, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 1;
    std::cout << strategy.present << ' ' << strategy.emptyHandle << ' ' << strategy.missing;
}
''', opt="-O0", label="nullable map value") == "1 1 1"


def test_scalar_parameter_lexically_shadows_same_named_global_map() -> None:
    source = '''//@version=6
strategy("map history lexical shadow")
var map<string, int> values = map.new<string, int>()
previous(float values) => values[1]
observed = previous(close)
'''
    cpp = transpile(source)
    assert "double previous_cs0(const Series<double>& values)" in cpp
    compile_env.compile_cpp(cpp, label="pinemap-history-scalar-shadow")


def _over_a_map(body: str) -> str:
    return f'''//@version=6
strategy("map history scalar binding shadow")
var slot = map.new<string, int>()
{body}observed = probe()
'''


@pytest.mark.parametrize(
    "body",
    [
        '''probe() =>
    float slot = close
    slot[1]
''',
        '''probe() =>
    float previous = na
    if close > 0
        float slot = close
        previous := slot[1]
    previous
''',
    ],
    ids=["local", "block-local"],
)
def test_scalar_history_shadowing_a_map_has_storage_of_its_own(body: str) -> None:
    # Every declaration whose history is read keeps a buffer of its own
    # (docs/PUBLIC_CONTRACT.md).
    cpp = transpile(_over_a_map(body))
    assert "Series<double> slot__pfhist1;" in cpp
    # The close of one bar back, 14.
    assert compile_env.run_emitted_tu(cpp, r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {Bar{13, 15, 11, 14, 1, 0}, Bar{14, 17, 12, 16, 1, 60000}};
    strategy.run(bars, 2);
    if (!strategy.last_error().empty()) return 1;
    std::cout << strategy.observed;
}
''', opt="-O0", label="scalar history over a map") == "14"


@pytest.mark.parametrize("loop", [
    "= 0 to 1",
    # expectation corrected: the current value with a warning -> refused, because
    # TradingView refuses this loop's variable, too.
    "in array.from(0, 1)",
])
def test_loop_binders_shadowing_a_map_follow_the_rules_of_loops(loop: str) -> None:
    # TradingView refuses it with this sentence (CE10070).
    with pytest.raises(CompileError) as caught:
        transpile(_over_a_map(
            f"probe() =>\n    for slot {loop}\n        previous = slot[1]\n    0.0\n"))
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E5111"
    assert diagnostic.message == "Variable slot doesn't have history values"


def test_handle_alias_copy_rebind_and_order_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.original.get("caller") != 10) return 3;
    if (strategy.original.get("local") != 11) return 4;
    if (strategy.original.get("after_copy") != 30) return 5;
    if (strategy.alias.get("after_copy") != 30) return 6;
    if (strategy.rebound.get("private") != 20) return 7;
    if (strategy.rebound.contains("caller")) return 8;
    if (strategy.copied.get("caller") != 10) return 9;
    if (strategy.copied.contains("after_copy")) return 10;
    if (strategy.temporary.size() != 0) return 11;
    if (strategy.local_seen != 11) return 12;
    const std::vector<std::string> expected_keys{"a", "c", "b", "d"};
    const std::vector<int64_t> expected_values{100, 3, 20, 4};
    if (strategy.ordered.keys() != expected_keys) return 13;
    if (strategy.ordered.values() != expected_values) return 14;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_HANDLE_SOURCE, libraries=_HANDLE_LIBRARIES) + driver,
        label="pinemap-handle-runtime",
    ) == "ok\n"


def test_pine_level_null_declaration_and_rebind_runtime() -> None:
    cpp = transpile(_NULL_SOURCE)
    assert "PineMap<std::string, int64_t>{}" in cpp
    assert "na<double>()" not in next(
        line for line in cpp.splitlines() if "global_null =" in line
    )
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (!strategy.global_null_ok || !strategy.local_null_ok) return 3;
    if (!strategy.global_null.is_na()) return 4;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        cpp + driver, label="pinemap-null-runtime"
    ) == "ok\n"


def test_receiver_key_value_evaluation_order_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    const std::vector<int> expected{1, 2, 3, 1, 2, 3, 1, 2, 3};
    if (strategy.order != expected) return 3;
    if (!is_na(strategy.p1)) return 4;
    if (strategy.p2 != 7 || strategy.p3 != 7) return 5;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_ORDER_SOURCE) + driver, label="pinemap-order-runtime"
    ) == "ok\n"


def test_map_pair_loop_uses_insertion_order_and_public_api_runtime() -> None:
    cpp = transpile(_MAP_LOOP_SOURCE)
    assert "auto __pf_map_iter_" in cpp
    assert ".keys())" in cpp
    assert ".get(key)" in cpp
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.observed_keys != "ba") return 3;
    if (strategy.observed_values != 21) return 4;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        cpp + driver, label="pinemap-pair-loop-runtime"
    ) == "ok\n"


def test_map_pair_loop_temporary_avoids_user_binding_collision() -> None:
    source = '''//@version=6
strategy("PineMap pair loop collision")
var int __pf_map_iter_0 = 99
var pairs = map.new<string, int>()
pairs.put("a", 1)
for [key, value] in pairs
    observed = value
'''
    cpp = transpile(source)
    assert "auto __pf_map_iter_1 = pairs;" in cpp
    assert "auto __pf_map_iter_0 = pairs;" not in cpp
    compile_env.compile_cpp(cpp, label="pinemap-pair-loop-collision")


@pytest.mark.parametrize(
    ("as_method", "parameter", "key_name"),
    [
        (False, "__pf_map_iter_0", "key"),
        (False, "__pf_map_key_0", "_"),
        (True, "__pf_map_iter_0", "key"),
        (True, "__pf_map_key_0", "_"),
    ],
    ids=["udf-iter", "udf-key", "method-iter", "method-key"],
)
def test_map_pair_loop_temporary_avoids_parameter_collisions(
    as_method: bool, parameter: str, key_name: str
) -> None:
    if as_method:
        prelude = '''type Accumulator
    int seed
'''
        declaration = (
            "method probe(Accumulator self, int "
            f"{parameter}, map<string, int> pairs) =>"
        )
        setup = '''var Accumulator accumulator = Accumulator.new(0)
observed = accumulator.probe(10, pairs)
'''
    else:
        prelude = ""
        declaration = (
            f"probe(int {parameter}, map<string, int> pairs) =>"
        )
        setup = "observed = probe(10, pairs)\n"
    receiver_read = "    self\n" if as_method else ""
    source = f'''//@version=6
strategy("PineMap pair loop parameter collision")
{prelude}{declaration}
{receiver_read}    total = {parameter}
    for [{key_name}, value] in pairs
        total += value
    total + {parameter}
var pairs = map.new<string, int>()
pairs.put("a", 1)
pairs.put("b", 2)
{setup}'''
    cpp = transpile(source)
    if parameter == "__pf_map_iter_0":
        assert "auto __pf_map_iter_0 = pairs;" not in cpp
    else:
        assert "for (auto __pf_map_key_0 :" not in cpp
    # The scalar return retains the parameter's identity.
    # Nothing bounds the total, so it is a double, and so is what the function
    # gives. Recorded on TradingView: a whole number has 53 bits, and a sum has
    # no end.
    assert f"return (total + {parameter});" in cpp
    compile_env.compile_cpp(
        cpp,
        label=(
            "pinemap-pair-loop-method-param-collision"
            if as_method
            else "pinemap-pair-loop-udf-param-collision"
        ),
    )

    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.observed != 23) return 3;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        cpp + driver,
        label=(
            "pinemap-pair-loop-method-param-runtime"
            if as_method
            else "pinemap-pair-loop-udf-param-runtime"
        ),
    ) == "ok\n"


def test_coof_recursive_snapshot_restore_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.root.get("seed") != 1) return 3;
    if (!strategy.nullable.is_na()) return 4;
    strategy.snapshot_script_state();

    strategy.root.put("after", 2);
    strategy.alias = PineMap<std::string, int64_t>::new_();
    strategy.alias.put("wrong", 9);
    strategy._pf_udt_Holder.get(strategy.holder).data =
        PineMap<std::string, int64_t>::new_();
    ::pfudt::pf_safe_Nested nested_record = strategy.nested;
    ::pfudt::pf_safe_Holder nested_inner = strategy._pf_udt_Nested.get(nested_record).inner;
    strategy._pf_udt_Holder.get(nested_inner).data =
        PineMap<std::string, int64_t>::new_();
    strategy._pf_udt_Holder.get(strategy.holders[0]).data =
        PineMap<std::string, int64_t>::new_();
    _PFUdtRecord_Holder extra_holder{};
    extra_holder.data = PineMap<std::string, int64_t>::new_();
    extra_holder.active = false;
    strategy.holders.push_back(strategy._pf_udt_Holder.create(extra_holder));
    strategy.flags[0] = false;
    strategy.flags.push_back(true);
    strategy._pf_udt_Holder.get(strategy.holder).active = false;
    strategy.holder = ::pfudt::pf_safe_Holder{};
    strategy.nested = ::pfudt::pf_safe_Nested{};
    strategy.independent.put("copy_after", 3);
    strategy.nullable = PineMap<std::string, int64_t>::new_();
    strategy.nullable.put("not_null", 4);

    strategy.restore_script_state();
    if (strategy.root.contains("after")) return 5;
    if (strategy.root.get("seed") != 1) return 6;
    if (strategy.alias.get("seed") != 1) return 7;
    if (strategy._pf_udt_Holder.get(strategy.holder).data.get("seed") != 1) return 8;
    ::pfudt::pf_safe_Holder restored_inner = strategy._pf_udt_Nested.get(strategy.nested).inner;
    if (strategy._pf_udt_Holder.get(restored_inner).data.get("seed") != 1) return 9;
    if (strategy.holders.size() != 1) return 10;
    if (strategy._pf_udt_Holder.get(strategy.holders[0]).data.get("seed") != 1) return 11;
    if (!strategy._pf_udt_Holder.get(strategy.holder).active || is_na(strategy.holder)) return 12;
    if (is_na(strategy.nested) || is_na(restored_inner)) return 13;
    if (strategy.independent.contains("copy_after")) return 14;
    if (!strategy.nullable.is_na()) return 15;
    if (strategy.flags.size() != 2 || !strategy.flags[0] || strategy.flags[1]) return 23;

    strategy._pf_udt_Holder.get(strategy.holder).data.put("shared", 5);
    if (strategy.root.get("shared") != 5) return 16;
    if (strategy.alias.get("shared") != 5) return 17;
    if (strategy._pf_udt_Holder.get(restored_inner).data.get("shared") != 5) return 18;
    if (strategy._pf_udt_Holder.get(strategy.holders[0]).data.get("shared") != 5) return 19;

    strategy.restore_script_state();
    if (strategy.root.contains("shared")) return 20;
    if (strategy.root.get("seed") != 1) return 21;
    if (!strategy.nullable.is_na()) return 22;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_COOF_SOURCE) + driver, label="pinemap-coof-runtime"
    ) == "ok\n"


def test_contextual_map_na_forms_emit_typed_handles_and_compile() -> None:
    cpp = transpile(_CONTEXTUAL_NA_SOURCE)
    assert "PineMap<std::string, int64_t> defaulted = PineMap<std::string, int64_t>();" in cpp
    assert "global_bare = PineMap<std::string, int64_t>{};" in cpp
    assert "_pf_udt_H.get(holder).defaulted = PineMap<std::string, int64_t>{};" in cpp
    assert not [
        line
        for line in cpp.splitlines()
        if "PineMap<std::string, int64_t>" in line and "na<double>()" in line
    ]
    compile_env.compile_cpp(cpp, label="pinemap-contextual-na")


def test_contextual_map_na_forms_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (!strategy.global_bare.is_na() || !strategy.global_left.is_na()) return 3;
    if (strategy.global_right.is_na() || !strategy.global_if_left.is_na()) return 4;
    if (strategy.global_if_right.is_na() || !strategy.persistent_na.is_na()) return 5;
    if (!strategy.local_ok) return 6;
    const auto& holder = strategy._pf_udt_H.get(strategy.holder);
    const auto& explicit_na = strategy._pf_udt_H.get(strategy.explicit_na);
    if (!holder.defaulted.is_na()
            || !holder.ternary_field.is_na()) return 7;
    if (holder.if_field.is_na()) return 8;
    if (!explicit_na.defaulted.is_na()) return 9;
    if (explicit_na.ternary_field.is_na()
            || explicit_na.if_field.is_na()) return 10;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_CONTEXTUAL_NA_SOURCE) + driver,
        label="pinemap-contextual-na-runtime",
    ) == "ok\n"


def test_map_return_specs_reach_lhs_and_arbitrary_receivers_compile() -> None:
    cpp = transpile(_MAP_RETURN_PROPAGATION_SOURCE)
    map_type = "PineMap<std::string, int64_t>"
    assert f"{map_type} _udt_H_get(::pfudt::pf_safe_H h)" in cpp
    assert f"{map_type} choose(bool cond" in cpp
    assert f"{map_type} choose_if(bool cond" in cpp
    for name in (
        "method_lhs",
        "direct_lhs",
        "identity_lhs",
        "made_copy",
        "selected_ternary",
        "selected_if",
    ):
        assert f"{map_type} {name};" in cpp
    assert "None(" not in cpp
    compile_env.compile_cpp(cpp, label="pinemap-return-propagation")


def test_map_return_specs_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    const std::vector<std::string> shared_keys{
        "seed", "method", "ternary", "if", "direct", "identity"
    };
    for (const auto& key : shared_keys) {
        if (!strategy.base.contains(key)) return 3;
        if (!strategy.method_lhs.contains(key)) return 4;
        if (!strategy.direct_lhs.contains(key)) return 5;
        if (!strategy.identity_lhs.contains(key)) return 6;
        if (!strategy.selected_ternary.contains(key)) return 7;
        if (!strategy.selected_if.contains(key)) return 8;
    }
    if (!strategy.made_copy.contains("copy")
            || strategy.base.contains("copy")) return 9;
    if (!is_na(strategy.method_previous)
            || !is_na(strategy.ternary_previous)) return 10;
    if (!is_na(strategy.if_previous)
            || !is_na(strategy.direct_previous)) return 11;
    if (!is_na(strategy.identity_previous)
            || !is_na(strategy.copy_previous)) return 12;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_MAP_RETURN_PROPAGATION_SOURCE) + driver,
        label="pinemap-return-propagation-runtime",
    ) == "ok\n"


def test_untyped_map_selection_returns_reach_lhs_and_chained_receivers() -> None:
    cpp = transpile(_UNTYPED_MAP_SELECTION_SOURCE)
    map_type = "PineMap<std::string, int64_t>"
    for function in (
        "choose",
        "branch",
        "choose_na",
        "branch_na",
        "local_ternary",
        "local_if",
    ):
        assert f"{map_type} {function}(" in cpp
    for name in (
        "selected",
        "branched",
        "nullable_selected",
        "nullable_branched",
        "nullable_absent",
        "branch_absent",
        "local_selected",
        "local_branched",
    ):
        assert f"{map_type} {name};" in cpp
    assert (
        f"{map_type} local = ((cond) ? ({map_type}{{}}) : (left));"
        in cpp
    )
    assert f"{map_type} local = {map_type}();" in cpp
    assert "None(" not in cpp
    assert not [
        line
        for line in cpp.splitlines()
        if map_type in line and "na<double>()" in line
    ]
    compile_env.compile_cpp(cpp, label="pinemap-untyped-selection-return")


def test_untyped_map_selection_returns_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (!strategy.selected.contains("seed-left")
            || !strategy.selected.contains("selected")) return 3;
    if (!strategy.branched.contains("seed-right")
            || !strategy.branched.contains("branched")) return 4;
    if (!strategy.nullable_selected.contains("nullable")) return 5;
    if (!strategy.nullable_branched.contains("local-if")) return 6;
    if (!strategy.local_selected.contains("selected")) return 7;
    if (!strategy.local_branched.contains("local-if")) return 8;
    if (!strategy.nullable_absent.is_na()
            || !strategy.branch_absent.is_na()) return 9;
    if (strategy.right.contains("deep-copy")) return 10;
    if (!is_na(strategy.selected_previous)
            || !is_na(strategy.branched_previous)) return 11;
    if (!is_na(strategy.deep_previous)
            || !is_na(strategy.nullable_previous)
            || !is_na(strategy.local_previous)) return 12;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_UNTYPED_MAP_SELECTION_SOURCE) + driver,
        label="pinemap-untyped-selection-return-runtime",
    ) == "ok\n"


def test_untyped_map_specs_propagate_through_deep_wrapper_chains() -> None:
    cpp = transpile(_UNTYPED_MAP_CHAIN_SOURCE, libraries=_CHAIN_LIBRARIES)
    map_type = "PineMap<std::string, int64_t>"
    for function in (
        "choose",
        "select_layer",
        "choose_nullable",
        "nullable_layer",
        "identity",
        "identity_layer",
        "deep_select",
        # An inlined function's name begins with its library's name and version.
        "MapCycles_v1__cycle_passthrough",
    ):
        assert f"{map_type} {function}(" in cpp
    text_map_type = "PineMap<std::string, std::string>"
    for function in ("effect_leaf", "effect_middle", "effect_outer"):
        assert f"std::string {function}({text_map_type} value)" in cpp
    for name in (
        "selected", "copied", "cycled",
        "nullable_selected", "nullable_absent",
    ):
        assert f"{map_type} {name};" in cpp
    assert 'std::string effect_previous = std::string("");' in cpp
    assert "None(" not in cpp
    compile_env.compile_cpp(cpp, label="pinemap-untyped-wrapper-chain")


def test_untyped_map_wrapper_chains_runtime() -> None:
    driver = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    strategy.run(&bar, 1);
    if (!strategy.last_error().empty()) return 2;
    if (!strategy.selected.contains("seed-left")
            || !strategy.selected.contains("selected")) return 3;
    if (!strategy.cycled.contains("selected")) return 4;
    if (strategy.words.get("effect") != "propagated") return 5;
    if (!strategy.copied.contains("seed-right")
            || !strategy.copied.contains("copy-only")) return 6;
    if (strategy.right.contains("copy-only")) return 7;
    if (!strategy.nullable_selected.contains("selected")
            || !strategy.nullable_absent.is_na()) return 10;
    if (!is_na(strategy.selected_previous)
            || !is_na(strategy.copy_previous)) return 8;
    if (!strategy.effect_previous.empty()) return 9;
    std::cout << "ok\n";
}
'''
    assert _compile_and_run(
        transpile(_UNTYPED_MAP_CHAIN_SOURCE, libraries=_CHAIN_LIBRARIES) + driver,
        label="pinemap-untyped-wrapper-chain-runtime",
    ) == "ok\n"


def test_untyped_function_has_a_body_for_each_kind_of_map() -> None:
    source = '''//@version=6
strategy("PineMap untyped function with two kinds")
identity(value) => value
var ints = map.new<string, int>()
var strings = map.new<string, string>()
first = identity(ints)
second = identity(strings)
'''
    cpp = transpile(source)
    # expectation corrected: int -> int64_t, because a map holds its whole numbers
    # in 64 bits now. Recorded on TradingView: 5000000000 in a map is exact.
    assert signatures(cpp, "identity") == [
        ("PineMap<std::string, int64_t>", "PineMap<std::string, int64_t> value"),
        ("PineMap<std::string, std::string>", "PineMap<std::string, std::string> value"),
    ]
    compile_env.compile_cpp(cpp, label="pinemap-untyped-two-kinds")


@pytest.mark.parametrize("body", [
    # The second map ends in a parameter that is declared a map of whole numbers.
    '''counted(map<string, int> value) => value.size()
through(value) => counted(value)
first = through(map.new<string, int>())
second = through(map.new<string, string>())
''',
])
def test_a_map_is_not_mixed_with_another_type(body: str) -> None:
    with pytest.raises(CompileError, match=(
            "Cannot call 'counted' with an argument of type map<string,string> "
            "for map<string,int> parameter 'value'")):
        transpile('//@version=6\nstrategy("PineMap beside another type")\n' + body)


def test_a_map_of_the_declared_type_goes_through_another_function() -> None:
    source = '''//@version=6
strategy("PineMap of the declared type")
counted(map<string, int> value) => value.size()
through(value) => counted(value)
var names = map.new<string, int>()
names.put(str.tostring(bar_index), 1)
first = through(names)
'''
    driver = r'''
#include <iostream>
int main() {
    const Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 900000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 2);
    if (!strategy.last_error().empty()) return 2;
    std::cout << strategy.first << '\n';
}
'''
    assert _compile_and_run(
        transpile(source) + driver, label="pinemap-of-the-declared-type",
    ) == "2\n"


def test_one_function_reads_the_past_of_a_map_and_of_a_number() -> None:
    # expectation corrected: refused -> read, because each kind of argument has a
    # definition of its own now. Only the first bar has no bar before it.
    source = '''//@version=6
strategy("PineMap beside a number")
before(value) => na(value[1])
first = before(map.new<string, int>())
second = before(close)
'''
    driver = r'''
#include <iostream>
int main() {
    const Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 900000},
        Bar{3.0, 3.0, 3.0, 3.0, 1.0, 1800000},
    };
    for (int count : {1, 2, 3}) {
        GeneratedStrategy strategy;
        strategy.run(bars, count);
        if (!strategy.last_error().empty()) return 2;
        std::cout << strategy.first << ' ' << strategy.second << '\n';
    }
}
'''
    assert _compile_and_run(
        transpile(source) + driver, label="pinemap-past-beside-a-number",
    ) == "1 1\n0 0\n0 0\n"
