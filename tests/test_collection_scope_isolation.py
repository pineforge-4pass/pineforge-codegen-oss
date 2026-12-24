"""Lexical isolation for callable-local array/map/matrix TypeSpecs.

Frozen hashes compare legacy_cpp-normalised lowering, not the additive settings
scaffold or exception wrappers; test_checked_settings tests actual emissions.
"""

from __future__ import annotations

from hashlib import sha256
import re

import pytest

from tests._legacy_cpp import legacy_cpp, legacy_tickerid_cpp
from tests._list_memory import without_list_memory
from tests._numeric_expected import require_numeric_hunk
from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import TypeSpec
from tests._compile import compile_cpp


def _ordered_source(
    title: str,
    left: str,
    right: str,
    calls: str,
    reverse: bool,
) -> str:
    definitions = (right, left) if reverse else (left, right)
    return (
        f'//@version=6\nstrategy("{title}")\n'
        + "\n".join(definitions)
        + "\n"
        + calls
    )


def _body(cpp: str, signature: str) -> str:
    start = cpp.index(signature)
    end = cpp.index("\n    }", start) + len("\n    }")
    return without_list_memory(cpp[start:end])


def _asks_the_outer_map(body: str) -> bool:
    """Whether ``slot.contains("k")`` asks the script's map, not the new local."""
    # expectation corrected: slot.contains( -> .contains( behind the receiver (slot), because
    # each method of a map takes the map and then its key once, as put and remove do.
    return re.search(
        r'\.contains\(\w+\); \}\(\(std::string\("k"\)\)\); \}\(\(slot\)\)', body) is not None


def _pair_source(family: str, reverse: bool) -> str:
    if family == "map-elements":
        return _ordered_source(
            "scope map elements",
            '''map_text() =>
    slot = map.new<string, string>()
    slot.put("k", "text")
    slot.remove("k")
''',
            '''map_float() =>
    slot = map.new<string, float>()
    slot.put("k", 2.5)
    slot.remove("k")
''',
            "text_result = map_text()\nfloat_result = map_float()\n",
            reverse,
        )
    if family == "array-elements":
        return _ordered_source(
            "scope array elements",
            '''array_text() =>
    slot = array.from("text")
    copied = slot.copy()
    copied.size()
''',
            '''array_int() =>
    slot = array.from(7)
    copied = slot.copy()
    copied.size()
''',
            "text_result = array_text()\nint_result = array_int()\n",
            reverse,
        )
    if family == "map-array":
        return _ordered_source(
            "scope map array",
            '''kind_map() =>
    slot = map.new<string, string>()
    slot.put("k", "v")
    slot.remove("k")
''',
            '''kind_array() =>
    slot = array.from(7)
    copied = slot.copy()
    copied.size()
''',
            "map_result = kind_map()\narray_result = kind_array()\n",
            reverse,
        )
    if family == "map-matrix":
        return _ordered_source(
            "scope map matrix",
            '''kind_map() =>
    slot = map.new<string, float>()
    slot.put("k", 2.5)
    slot.get("k")
''',
            '''kind_matrix() =>
    slot = matrix.new<int>(1, 1, 7)
    slot.get(0, 0)
''',
            "map_result = kind_map()\nmatrix_result = kind_matrix()\n",
            reverse,
        )
    if family == "matrix-elements":
        return _ordered_source(
            "scope matrix elements",
            '''matrix_int() =>
    slot = matrix.new<int>(1, 1, 7)
    slot.get(0, 0)
''',
            '''matrix_bool() =>
    slot = matrix.new<bool>(1, 1, true)
    slot.get(0, 0)
''',
            "int_result = matrix_int()\nbool_result = matrix_bool()\n",
            reverse,
        )
    raise AssertionError(f"unknown family: {family}")


_FAMILIES = (
    "map-elements",
    "array-elements",
    "map-array",
    "map-matrix",
    "matrix-elements",
)


@pytest.mark.parametrize("reverse", [False, True], ids=["left-first", "right-first"])
@pytest.mark.parametrize("family", _FAMILIES)
def test_callable_local_collection_specs_are_lexically_isolated(
    family: str, reverse: bool
) -> None:
    cpp = transpile(_pair_source(family, reverse))

    if family == "map-elements":
        text = _body(cpp, "std::string map_text(")
        numeric = _body(cpp, "double map_float(")
        assert "PineMap<std::string, std::string> slot" in text
        assert ".remove(" in text
        assert "PineMap<std::string, double> slot" in numeric
        assert ".remove(" in numeric
    elif family == "array-elements":
        text = _body(cpp, "double array_text(")
        numeric = _body(cpp, "double array_int(")
        assert "std::vector<std::string> copied = std::vector<std::string>(slot);" in text
        assert "std::vector<int> copied = std::vector<int>(slot);" in numeric
    elif family == "map-array":
        mapped = _body(cpp, "std::string kind_map(")
        arrayed = _body(cpp, "double kind_array(")
        assert ".remove(" in mapped
        assert "std::vector<int> copied = std::vector<int>(slot);" in arrayed
        assert ".count(" not in arrayed
    elif family == "map-matrix":
        mapped = _body(cpp, "double kind_map(")
        # Recorded on TradingView: a whole number has 64 bits, in a map too.
        # A map and a matrix always hold it so, here and below.
        matrixed = _body(cpp, "int64_t kind_matrix(")
        assert ".get(" in mapped
        assert "PineGenericMatrix<int64_t> slot" in matrixed
        assert "slot.get((int)(0), (int)(0))" in matrixed
        assert "slot.count(" not in matrixed
    else:
        ints = _body(cpp, "int64_t matrix_int(")
        bools = _body(cpp, "bool matrix_bool(")
        assert "PineGenericMatrix<int64_t> slot" in ints
        assert "PineGenericMatrix<bool> slot" in bools
        assert "#include <pineforge/generic_matrix.hpp>" in cpp


@pytest.mark.parametrize("reverse", [False, True], ids=["left-first", "right-first"])
@pytest.mark.parametrize("family", _FAMILIES)
def test_callable_local_collection_collision_pairs_compile(
    family: str, reverse: bool
) -> None:
    compile_cpp(
        transpile(_pair_source(family, reverse)),
        label=f"collection_scope_{family}_{int(reverse)}",
    )


def _global_local_source(reverse: bool) -> str:
    left = '''global_read() =>
    slot.put("k", "global")
    slot.remove("k")
'''
    right = '''local_copy() =>
    slot = array.from(7)
    copied = slot.copy()
    copied.size()
'''
    definitions = (right, left) if reverse else (left, right)
    return (
        '//@version=6\nstrategy("scope global local")\n'
        "var slot = map.new<string, string>()\n"
        + "\n".join(definitions)
        + "\nglobal_result = global_read()\nlocal_result = local_copy()\n"
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_callable_local_collection_shadows_same_named_global(reverse: bool) -> None:
    cpp = transpile(_global_local_source(reverse))
    assert "PineMap<std::string, std::string> slot;" in cpp
    global_body = _body(cpp, "std::string global_read(")
    local_body = _body(cpp, "double local_copy(")
    assert ".remove(" in global_body
    assert "std::vector<int> slot" in local_body
    assert "std::vector<int> copied = std::vector<int>(slot);" in local_body
    assert ".count(" not in local_body
    compile_cpp(cpp, label=f"collection_scope_global_local_{int(reverse)}")


def _udf_method_source(reverse: bool) -> str:
    udf = '''plain_matrix() =>
    slot = matrix.new<int>(1, 1, 7)
    slot.get(0, 0)
'''
    method = '''method read_float(Holder self) =>
    self
    slot = map.new<string, float>()
    slot.put("k", 2.5)
    slot.get("k")
'''
    definitions = (method, udf) if reverse else (udf, method)
    return (
        '//@version=6\nstrategy("scope udf method")\n'
        "type Holder\n    int seed\n"
        + "\n".join(definitions)
        + "\nvar Holder h = Holder.new(1)\n"
        "plain_result = plain_matrix()\nmethod_result = h.read_float()\n"
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_udf_and_udt_method_collection_locals_are_isolated(reverse: bool) -> None:
    cpp = transpile(_udf_method_source(reverse))
    matrixed = _body(cpp, "int64_t plain_matrix(")
    mapped = _body(cpp, "double _udt_Holder_read_float(")
    assert "PineGenericMatrix<int64_t> slot" in matrixed
    assert "slot.get((int)(0), (int)(0))" in matrixed
    assert "slot.count(" not in matrixed
    assert "PineMap<std::string, double> slot" in mapped
    assert ".get(" in mapped
    compile_cpp(cpp, label=f"collection_scope_udf_method_{int(reverse)}")


_PERSISTENT_SOURCE = '''//@version=6
strategy("scope persistent collections")
array_state() =>
    var ints = array.from(1)
    ints.size()
map_state() =>
    var weights = map.new<string, int>()
    weights.put("k", 1)
    weights.size()
matrix_state() =>
    var grid = matrix.new<int>(1, 1, 7)
    grid.get(0, 0)
array_a = array_state()
array_b = array_state()
map_a = map_state()
map_b = map_state()
matrix_a = matrix_state()
matrix_b = matrix_state()
'''


def test_function_var_collection_members_and_clones_keep_exact_types() -> None:
    cpp = transpile(_PERSISTENT_SOURCE)
    for name in ("ints", "ints_cs1"):
        assert f"std::vector<int> {name};" in cpp
    for name in ("weights", "weights_cs1"):
        assert f"PineMap<std::string, int64_t> {name};" in cpp
    for name in ("grid", "grid_cs1"):
        assert f"PineGenericMatrix<int64_t> {name};" in cpp
    compile_cpp(cpp, label="collection_scope_persistent_clones")


_SCALAR_SHADOW_SOURCE = '''//@version=6
strategy("scope scalar shadow")
var slot = map.new<string, string>()
local_scalar() =>
    slot = "local"
    slot
global_read() =>
    slot.put("k", "global")
    slot.remove("k")
local_result = local_scalar()
global_result = global_read()
'''


def test_scalar_local_does_not_erase_same_named_global_collection() -> None:
    cpp = transpile(_SCALAR_SHADOW_SOURCE)
    assert "PineMap<std::string, std::string> slot;" in cpp
    assert "std::string local_scalar(" in cpp
    assert "std::string slot = std::string(\"local\")" in _body(
        cpp, "std::string local_scalar("
    )
    assert ".remove(" in _body(cpp, "std::string global_read(")
    compile_cpp(cpp, label="collection_scope_scalar_shadow")


_TOP_LEVEL_ALIAS_SOURCE = '''//@version=6
strategy("scope top-level alias")
var seed = array.from(1)
alias = seed
alias.push(2)
observed = alias.size()
'''


def test_top_level_collection_alias_keeps_live_registry_inference() -> None:
    cpp = transpile(_TOP_LEVEL_ALIAS_SOURCE)
    # Both names stand for one array, so the push reaches ``seed`` too: the
    # tape cgs2_udt_array_fields in tests/fixtures/silent2_tv.
    assert "_PFSliceArray<int> seed;" in cpp
    assert "_PFSliceArray<int> alias;" in cpp
    assert "alias = seed;" in cpp
    # expectation corrected: alias.push_back(2); -> the push on the receiver (alias), because
    # an array that two names share is taken once, before the method's arguments.
    assert ("auto&& __pf_array_receiver_0 = (alias); return __pf_array_receiver_0.push_back(2);"
            in without_list_memory(cpp))
    compile_cpp(cpp, label="collection_scope_top_level_alias")


def _sibling_branch_source(reverse: bool, matrix: bool = False) -> str:
    if matrix:
        left = '''        slot = matrix.new<int>(1, 1, 7)
        slot.set(0, 0, 8)
'''
    else:
        left = '''        slot = array.from(1)
        slot.push(2)
'''
    right = '''        slot = map.new<string, int>()
        slot.put("k", 1)
'''
    first, second = (right, left) if reverse else (left, right)
    return f'''//@version=6
strategy("scope sibling branches")
mixed_branch(cond) =>
    if cond
{first}    else
{second}    0
result = mixed_branch(close > open)
'''


@pytest.mark.parametrize("reverse", [False, True], ids=["left-first", "right-first"])
@pytest.mark.parametrize("matrix", [False, True], ids=["array-map", "matrix-map"])
def test_sibling_blocks_keep_exact_collection_bindings(
    reverse: bool, matrix: bool
) -> None:
    cpp = transpile(_sibling_branch_source(reverse, matrix))
    body = _body(cpp, "int mixed_branch(")
    assert "PineMap<std::string, int64_t> slot" in body
    assert ".put(" in body
    if matrix:
        assert "PineGenericMatrix<int64_t> slot" in body
        assert "slot.set((int)(0), (int)(0), 8)" in body
        assert "#include <pineforge/generic_matrix.hpp>" in cpp
    else:
        assert "std::vector<int> slot" in body
        assert "slot.push_back(2)" in body
    compile_cpp(
        cpp,
        label=f"collection_scope_sibling_{int(matrix)}_{int(reverse)}",
    )


_TEMPORAL_SOURCE = '''//@version=6
strategy("scope temporal activation")
var slot = map.new<string, string>()
temporal_array() =>
    slot.put("before", "global")
    slot.remove("before")
    slot = array.from(1)
    slot.push(2)
    slot.size()
temporal_matrix() =>
    slot.put("k", "v")
    slot = matrix.new<int>(slot.contains("k"), 1, 0)
    slot.get(0, 0)
array_result = temporal_array()
matrix_result = temporal_matrix()
'''


def test_callable_binding_activates_after_declaration_rhs() -> None:
    cpp = transpile(_TEMPORAL_SOURCE)
    arrayed = _body(cpp, "double temporal_array(")
    matrixed = _body(cpp, "int64_t temporal_matrix(")
    assert ".put(" in arrayed
    assert ".remove(" in arrayed
    assert "std::vector<int> slot" in arrayed
    assert "slot.push_back(2)" in arrayed
    assert ".put(" in matrixed
    # A local whose own value reads its namesake has a name of its own.
    assert _asks_the_outer_map(matrixed)
    assert "PineGenericMatrix<int64_t> slot__pfhist1 = " in matrixed
    compile_cpp(cpp, label="collection_scope_temporal_activation")


_GLOBAL_CHANGE_SOURCE = '''//@version=6
strategy("scope global change")
var slot = map.new<string, string>()
method_change() =>
    slot.put("method", "ok")
    slot.remove("method")
functional_change() =>
    map.put(slot, "functional", "ok")
    map.remove(slot, "functional")
method_result = method_change()
functional_result = functional_change()
'''


def test_a_function_changes_a_global_collection_but_cannot_replace_it() -> None:
    cpp = transpile(_GLOBAL_CHANGE_SOURCE)
    method = _body(cpp, "std::string method_change(")
    functional = _body(cpp, "std::string functional_change(")
    assert ".put(" in method
    assert ".remove(" in method
    assert ".put(" in functional
    assert ".remove(" in functional
    compile_cpp(cpp, label="collection_scope_global_change")
    # TradingView: "Cannot modify global variable '...' in function" (CE10088).
    replaced = _GLOBAL_CHANGE_SOURCE.replace(
        "method_change() =>\n",
        "method_change() =>\n    slot := map.new<string, string>()\n", 1)
    with pytest.raises(CompileError, match="Cannot modify global variable 'slot' in function"):
        transpile(replaced)


_NESTED_SHADOW_SOURCE = '''//@version=6
strategy("scope nested restore")
var shared = map.new<string, string>()
restore_local(cond) =>
    slot = array.from(1)
    if cond
        slot = map.new<string, int>()
        slot.put("k", 1)
    else
        slot = "scalar"
        copied = slot
    slot.push(2)
    slot.size()
restore_global(cond) =>
    if cond
        shared = "scalar"
        copied = shared
    else
        marker = 0
    shared.put("after", "global")
    shared.remove("after")
local_result = restore_local(close > open)
global_result = restore_global(close > open)
'''


def test_nested_scalar_and_collection_shadows_restore_outer_binding() -> None:
    cpp = transpile(_NESTED_SHADOW_SOURCE)
    local = _body(cpp, "double restore_local(")
    globally = _body(cpp, "std::string restore_global(")
    # Each local of the two blocks below the function's has a name of its own.
    assert "PineMap<std::string, int64_t> slot__pfhist1 = " in local
    assert 'std::string slot__pfhist2 = std::string("scalar")' in local
    assert "std::string copied = slot__pfhist2" in local
    assert "slot.push_back(2)" in local
    assert 'std::string shared = std::string("scalar")' in globally
    assert "std::string copied = shared" in globally
    assert ".put(" in globally
    assert ".remove(" in globally
    compile_cpp(cpp, label="collection_scope_nested_restore")


_BLOCK_PERSISTENT_SOURCE = '''//@version=6
strategy("scope block persistent")
array_state(cond) =>
    if cond
        var ints = array.from(1)
        ints.push(2)
    0
map_state(cond) =>
    if cond
        var weights = map.new<string, int>()
        weights.put("k", 1)
    0
matrix_state(cond) =>
    if cond
        var grid = matrix.new<int>(1, 1, 7)
        grid.set(0, 0, 8)
    0
array_a = array_state(true)
array_b = array_state(false)
map_a = map_state(true)
map_b = map_state(false)
matrix_a = matrix_state(true)
matrix_b = matrix_state(false)
'''


def test_block_scoped_persistent_collections_keep_exact_clone_types() -> None:
    cpp = transpile(_BLOCK_PERSISTENT_SOURCE)
    for name in ("ints", "ints_cs1"):
        assert f"std::vector<int> {name};" in cpp
    for name in ("weights", "weights_cs1"):
        assert f"PineMap<std::string, int64_t> {name};" in cpp
    for name in ("grid", "grid_cs1"):
        assert f"PineGenericMatrix<int64_t> {name};" in cpp
    assert "#include <pineforge/generic_matrix.hpp>" in cpp
    compile_cpp(cpp, label="collection_scope_block_persistent")


_PERSISTENT_ALIAS_SOURCE = '''//@version=6
strategy("scope persistent alias initializer")
copy_state() =>
    var seed = array.from(1)
    var copied = seed.copy()
    copied.size()
first = copy_state()
second = copy_state()
'''


def test_persistent_collection_initializer_sees_prior_binding() -> None:
    cpp = transpile(_PERSISTENT_ALIAS_SOURCE)
    for name in ("seed", "copied", "seed_cs1", "copied_cs1"):
        assert f"std::vector<int> {name};" in cpp
    assert "copied = std::vector<int>(seed);" in cpp
    compile_cpp(cpp, label="collection_scope_persistent_alias_initializer")


_CALLABLE_DRAWING_COLLECTION_SOURCE = '''//@version=6
strategy("scope callable drawing collection")
direct_lines() =>
    xs = array.new<line>()
    xs.size()
block_lines(cond) =>
    if cond
        xs = array.new<line>()
        xs.size()
    0
direct_result = direct_lines()
block_result = block_lines(true)
'''


def test_callable_drawing_collection_specs_enable_runtime_header() -> None:
    cpp = transpile(_CALLABLE_DRAWING_COLLECTION_SOURCE)
    assert "#include <pineforge/drawing.hpp>" in cpp
    assert "std::vector<Line> xs" in _body(cpp, "double direct_lines(")
    assert "std::vector<Line> xs" in _body(cpp, "int block_lines(")
    compile_cpp(cpp, label="collection_scope_callable_drawing_header")


_PARAM_NAME_COLLISION_SOURCE = '''//@version=6
strategy("scope param name collision")
var slot = map.new<string, string>()
param_name(slot__pfhist1) =>
    slot = matrix.new<int>(slot.contains("k"), 1, slot__pfhist1)
    slot.get(0, 0)
result = param_name(7)
'''


def test_the_name_of_a_local_avoids_a_parameter_name() -> None:
    cpp = transpile(_PARAM_NAME_COLLISION_SOURCE)
    body = _body(cpp, "int64_t param_name(")
    assert "int slot__pfhist1" in body
    assert "PineGenericMatrix<int64_t> slot__pfhist2 = " in body
    assert _asks_the_outer_map(body)
    compile_cpp(cpp, label="collection_scope_param_name_collision")


_NESTED_EXACT_ARRAY_SOURCE = '''//@version=6
strategy("scope nested exact array")
nested_exact(cond) =>
    slot = array.from(1)
    if cond
        slot = array.from(slot.get(0) + 1)
        slot.push(2)
    slot.size()
result = nested_exact(true)
'''


def test_nested_same_name_array_keeps_analyzer_element_spec() -> None:
    cpp = transpile(_NESTED_EXACT_ARRAY_SOURCE)
    body = _body(cpp, "double nested_exact(")
    assert "std::vector<int> slot = std::vector<int>" in body
    # The sum may not fit in 32 bits. Recorded on TradingView: a whole number
    # isn't cut there, and not in an array.
    assert "std::vector<int64_t> slot__pfhist1 = std::vector<int64_t>" in body
    assert "std::vector<double> slot" not in body
    assert "slot__pfhist1.push_back(2)" in body
    compile_cpp(cpp, label="collection_scope_nested_exact_array")


_PARAM_BLOCK_SHADOW_SOURCE = '''//@version=6
strategy("scope parameter block shadow")
param_block(array<int> slot, bool cond) =>
    if cond
        slot = map.new<string, int>()
        slot.put("k", 1)
        slot.get("k")
    0
var param_arg = array.from(1)
result = param_block(param_arg, true)
'''


def test_block_local_collection_shadows_collection_parameter() -> None:
    cpp = transpile(_PARAM_BLOCK_SHADOW_SOURCE)
    body = _body(cpp, "int param_block(")
    assert "PineMap<std::string, int64_t> slot" in body
    assert ".put(" in body
    assert ".get(" in body
    compile_cpp(cpp, label="collection_scope_parameter_block_shadow")


_SECURITY_LINEAR_COLLECTION_SOURCE = '''//@version=6
strategy("scope security linear collection")
helper() =>
    xs = array.from(7)
    xs.get(0)
result = request.security(syminfo.tickerid, "D", helper())
'''


def test_security_linear_helper_activates_local_collection_binding() -> None:
    cpp = transpile(_SECURITY_LINEAR_COLLECTION_SOURCE)
    assert "std::vector<int> _sec0_helper_" in cpp
    assert "((_sec0_helper_" in cpp
    compile_cpp(cpp, label="collection_scope_security_linear_helper")


_TUPLE_COLLECTION_SOURCE = '''//@version=6
strategy("scope tuple collection")
tuple_collection() =>
    slot = array.from(1)
    copied = slot.copy()
    [copied, 1]
[arr, n] = tuple_collection()
'''


def test_tuple_return_prepass_uses_callable_collection_specs() -> None:
    cpp = transpile(_TUPLE_COLLECTION_SOURCE)
    assert "std::tuple<std::vector<int>, int> tuple_collection(" in cpp
    assert "std::tuple<double, int> tuple_collection(" not in cpp
    compile_cpp(cpp, label="collection_scope_tuple_return")


_METHOD_PERSISTENT_COLLECTION_SOURCE = '''//@version=6
strategy("scope method persistent collection")
type Holder
    int seed
method use(Holder self) =>
    self
    var slot = array.from("x")
    slot.push("y")
    slot.size()
var Holder h = Holder.new(1)
result = h.use()
'''


def test_method_persistent_collection_member_uses_scoped_spec() -> None:
    cpp = transpile(_METHOD_PERSISTENT_COLLECTION_SOURCE)
    assert "std::vector<std::string> slot;" in cpp
    assert 'slot.push_back(std::string("y"))' in without_list_memory(cpp)
    compile_cpp(cpp, label="collection_scope_method_persistent")


_LOOP_PERSISTENT_COLLECTION_SOURCE = '''//@version=6
strategy("scope loop persistent collection")
loop_persistent() =>
    for i = 0 to 0
        var slot = array.from("x")
        slot.push("y")
        slot.size()
    0
result = loop_persistent()
'''


def test_loop_persistent_collection_member_uses_block_owner_spec() -> None:
    cpp = transpile(_LOOP_PERSISTENT_COLLECTION_SOURCE)
    assert "std::vector<std::string> slot;" in cpp
    assert 'slot.push_back(std::string("y"))' in without_list_memory(cpp)
    compile_cpp(cpp, label="collection_scope_loop_persistent")


_GLOBAL_SCALAR_LOCAL_COLLECTION_SOURCE = '''//@version=6
strategy("scope scalar persistent vs local")
var slot = close
helper() =>
    slot = array.from("x")
    slot.size()
result = helper()
'''


def test_nonpersistent_local_collection_cannot_retype_global_scalar_member() -> None:
    cpp = transpile(_GLOBAL_SCALAR_LOCAL_COLLECTION_SOURCE)
    assert "double slot = na<double>();" in cpp
    assert "std::vector<std::string> slot;" not in cpp
    assert 'std::vector<std::string> slot = std::vector<std::string>' in cpp
    assert "slot = current_bar_.close;" in cpp
    compile_cpp(cpp, label="collection_scope_global_scalar_local_collection")


@pytest.mark.parametrize("function, call", [
    pytest.param("""last() =>
    lines = array.from(line.new(bar_index, close, bar_index, close))
    {local} = lines.get(0)
    {local}.get_y1()""", "last()", id="line"),
    pytest.param("""type Sample
    float value
last() =>
    samples = array.from(Sample.new(close))
    {local} = samples.get(0)
    {local}.value""", "last()", id="user-type"),
    pytest.param("""last() =>
    labels = map.new<string, label>()
    labels.put("a", label.new(bar_index, close))
    if labels.contains("a")
        {local} = labels.get("a")
        {local}.get_y()
    else
        close""", "last()", id="map-in-block"),
    pytest.param("""last() =>
    lines = array.from(line.new(bar_index, close, bar_index, close))
    result = 0.0
    for {local} in lines
        result := {local}.get_y1()
    result""", "last()", id="loop"),
    pytest.param("last(line {local}) => {local}.get_y1()",
                 "last(line.new(bar_index, close, bar_index, close))", id="parameter"),
])
@pytest.mark.parametrize("reverse", [False, True], ids=["var-first", "function-first"])
def test_script_var_keeps_its_initializer_beside_a_local_object(
    function: str, call: str, reverse: bool,
) -> None:
    def emit(local: str) -> str:
        return transpile(_ordered_source(
            "Two names x", "var x = close", function.format(local=local),
            f'if x > 0\n    strategy.entry("L", strategy.long, comment = str.tostring({call}))\n',
            reverse,
        ))

    # Pine evaluates `var x = close` once at first reach. Renaming a local
    # cannot change the script's assignment or the condition that reads it.
    twin = emit("item")
    expected = _body(twin, "void on_source_bar(")
    assert expected.count("x = current_bar_.close;") == 1
    assert (expected.index("if (!_pf_var_init_x) {") < expected.index("x = current_bar_.close;")
            < expected.index("_pf_var_init_x = true;"))
    actual = emit("x")
    assert _body(actual, "void on_source_bar(") == expected
    for cpp in (twin, actual):
        assert "double x = na<double>();" in cpp


def _analyze(source: str):
    return Analyzer(Parser(Lexer(source).tokenize(), source=source).parse()).analyze()


@pytest.mark.parametrize("collection", ["array<float>", "map<string,float>", "matrix<float>"])
def test_local_object_leaves_the_script_collection_type_intact(collection: str) -> None:
    context = _analyze(f'''//@version=6
strategy("Two types")
var {collection} x = na
read() =>
    lines = array.from(line.new(bar_index, close, bar_index, close))
    x = lines.get(0)
    x.get_y1()
value = read()
''')
    # The script declares the collection explicitly. Only the local takes
    # the element type of `lines`, even after the function scope closes.
    assert str(context.collection_types["x"]) == collection
    local = context.func_infos[0].node.body[1]
    assert context.callable_name_types[id(local)][1] == TypeSpec.udt("line")


def test_a_map_in_a_separate_function_does_not_rename_a_local_history() -> None:
    context = _analyze('''//@version=6
strategy("Two locals")
type Bag
    map<string, float> values
count_items() =>
    x = Bag.new(map.new<string, float>())
    x.values.size()
previous() =>
    x = close
    x[1]
items = count_items()
prior = previous()
''')
    # Only `previous` keeps a history. There is no script map whose
    # storage would require a private name for this local.
    assert "x" not in context.collection_types
    assert "x" in context.func_series_vars["previous"]


@pytest.mark.parametrize("owner", ["script", "function"])
def test_persistent_map_keeps_its_type_beside_a_local_object(owner: str) -> None:
    declaration = "var x = map.new<string, string>()"
    start = (f"{declaration}\nread_map() =>" if owner == "script"
             else f"read_map() =>\n    {declaration}")
    cpp = transpile(f'''//@version=6
strategy("Map beside a line")
{start}
    x.put("a", "text")
    x.remove("a")
height() =>
    lines = array.from(line.new(bar_index, close, bar_index, close))
    x = lines.get(0)
    x.get_y1()
message = read_map()
level = height()
''')
    # Both declarations of the persistent map take string keys and values.
    # The other function's line has no persistent storage.
    assert "PineMap<std::string, std::string> x;" in cpp
    assert ".remove(" in _body(cpp, "std::string read_map")
    compile_cpp(cpp, label=f"map_beside_line_{owner}")


def test_inferred_array_keeps_its_nullable_id_beside_a_local_object() -> None:
    cpp = transpile('''//@version=6
strategy("Array beside a line")
items = array.from(close)
x = bar_index == 0 ? items : na
height() =>
    lines = array.from(line.new(bar_index, close, bar_index, close))
    x = lines.get(0)
    x.get_y1()
value = na(x) ? height() : x.get(0)
''')
    # The selection can give `x` a missing array ID as well as a live one.
    assert any(line.startswith("    _PFArrayHistoryValue<") and line.endswith("> x;")
               for line in cpp.splitlines())


_LOOP_SHADOW_SOURCE = '''//@version=6
strategy("scope loop shadow")
var slot = map.new<string, string>()
loop_shadow() =>
    slot.put("before", "global")
    for slot = 0 to 1
        local_copy = slot
    slot.put("after", "global")
    slot.remove("after")
result = loop_shadow()
'''


def test_loop_binder_shadows_collection_only_inside_loop() -> None:
    cpp = transpile(_LOOP_SHADOW_SOURCE)
    body = _body(cpp, "std::string loop_shadow(")
    assert "for (int slot = " in body
    # Keep general scalar lowering byte-compatible; exact loop TypeSpecs are
    # consumed only by collection inference/dispatch in this patch.
    assert "double local_copy = slot" in body
    assert body.count(".put(") == 2
    assert ".remove(" in body
    compile_cpp(cpp, label="collection_scope_loop_shadow")


_LOOP_BINDER_EXACT_SOURCES = {
    "range-int": '''//@version=6
strategy("scope range binder exact")
var slot = array.from(4)
loop_binding() =>
    for i = 0 to 0
        slot = array.from(slot.get(0) + i)
        slot.size()
    0
result = loop_binding()
''',
    "for-in-int-direct": '''//@version=6
strategy("scope for-in int direct")
var values = array.from(1)
loop_binding() =>
    for value in values
        slot = array.from(value)
        slot.size()
    0
result = loop_binding()
''',
    "for-in-int-outer": '''//@version=6
strategy("scope for-in int outer")
var values = array.from(1)
var slot = array.from(4)
loop_binding() =>
    for value in values
        slot = array.from(slot.get(0) + value)
        slot.size()
    0
result = loop_binding()
''',
    "for-in-string": '''//@version=6
strategy("scope for-in string")
var values = array.from("x")
loop_binding() =>
    for value in values
        slot = array.from(value)
        slot.push("y")
    0
result = loop_binding()
''',
    "map-pair": '''//@version=6
strategy("scope map pair binder")
var pairs = map.new<string, int>()
var slot = array.from(4)
loop_binding() =>
    for [key, value] in pairs
        slot = array.from(slot.get(0) + value)
        slot.size()
    0
result = loop_binding()
''',
}


@pytest.mark.parametrize(
    "case", _LOOP_BINDER_EXACT_SOURCES, ids=_LOOP_BINDER_EXACT_SOURCES
)
def test_loop_binder_specs_match_array_from_declaration(case: str) -> None:
    cpp = transpile(_LOOP_BINDER_EXACT_SOURCES[case])
    if case == "for-in-string":
        assert (
            "std::vector<std::string> slot = "
            "std::vector<std::string>{value};"
        ) in cpp
        assert 'slot.push_back(std::string("y"))' in without_list_memory(cpp)
    else:
        # A local whose own value reads its namesake has a name of its own.
        name = "slot" if case == "for-in-int-direct" else "slot__pfhist1"
        # So has an array that holds the sum of two elements.
        # expectation corrected: double -> int64_t in the loop over an array, because both
        # numbers stand in arrays of 32 bits, and 64 hold their sum exactly. A map keeps 64
        # bits: nothing bounds that sum, and TradingView works it out with 53, like a double.
        width = {"for-in-int-outer": "int64_t", "map-pair": "double"}.get(case, "int")
        assert f"std::vector<{width}> {name} = std::vector<{width}>" in cpp
    if case == "map-pair":
        assert "auto __pf_map_iter_0 = pairs;" in cpp
        assert "for (auto key : __pf_map_iter_0.keys())" in cpp
        assert "auto value = __pf_map_iter_0.get(key);" in cpp
    compile_cpp(cpp, label=f"collection_scope_loop_binder_{case}")


_OUTER_NAME_COLLISION_SOURCE = '''//@version=6
strategy("scope outer name collision")
var slot = array.from(4.0)
outer_subscript() =>
    slot__pfhist1 = 99
    slot = array.from(slot.get(0))
    slot.size()
result = outer_subscript()
'''


def test_the_name_of_a_local_avoids_a_written_name_and_its_value_reads_the_outer() -> None:
    cpp = transpile(_OUTER_NAME_COLLISION_SOURCE)
    body = _body(cpp, "double outer_subscript(")
    assert "int slot__pfhist1 = 99" in body
    assert "std::vector<double> slot__pfhist2 = " in body
    assert "(slot)" in body
    compile_cpp(cpp, label="collection_scope_outer_name_collision")


def test_an_array_history_as_an_element_of_array_from_is_refused() -> None:
    # ``slot[0]`` is the array itself, which TradingView refuses as an
    # element of array.from (CE10122, checked 2026-10-01).
    from pineforge_codegen.errors import CompileError

    with pytest.raises(CompileError) as exc:
        transpile(_OUTER_NAME_COLLISION_SOURCE.replace("slot.get(0)", "slot[0]"))
    assert any("CE10122" in d.message for d in exc.value.diagnostics)


_IDENTITY_SOURCE = '''//@version=6
strategy("Collection scope identity")
map_probe() =>
    unique_map = map.new<string, float>()
    unique_map.put("k", 2.5)
    unique_map.size()
array_probe() =>
    unique_array = array.from(1, 2)
    unique_array.size()
matrix_probe() =>
    unique_matrix = matrix.new<float>(1, 1, 7.0)
    unique_matrix.get(0, 0)
map_result = map_probe()
array_result = array_probe()
matrix_result = matrix_probe()
'''


def test_unique_local_collection_output_hash_is_stable() -> None:
    # Re-pinned once by an earlier fixture update (was 14200 bytes, 95d691b8...): the
    # probe's strategy() declares no capital or quantity, so its constructor
    # now carries TradingView's three Pine v6 defaults and nothing else moved.
    cpp = legacy_cpp(legacy_tickerid_cpp(transpile(_IDENTITY_SOURCE)))
    # expectation corrected: double -> int for the size of a map, because TradingView's
    # reference gives map.size() as an int. The rest is the text that was pinned.
    for older, today in (
        ("    double map_result = 0.0;", "    int map_result = 0;"),
        ("        this->map_result = 0.0;", "        this->map_result = 0;"),
        ("    double map_probe() {", "    int map_probe() {"),
    ):
        cpp = require_numeric_hunk(cpp, older, today)
    assert len(cpp) == 14356
    assert sha256(cpp.encode()).hexdigest() == (
        "db0f5383d1d03c10a06ff8bb164777e9a98e48dc0777a2dac02839d4f70ac488"
    )
