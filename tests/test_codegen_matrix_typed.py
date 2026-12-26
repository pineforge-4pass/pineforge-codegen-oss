import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.base import CodeGen
from pineforge_codegen.symbols import TypeSpec


def _make_codegen():
    cg = CodeGen.__new__(CodeGen)
    cg._udt_defs = {"Pivot": {}}
    # A call asks for a method of the script before a built-in one. Here there is none.
    cg._func_info_map = {}
    return cg


def test_hint_parses_matrix_int():
    cg = _make_codegen()
    spec = cg._type_spec_from_hint_name("matrix<int>")
    assert spec is not None
    assert spec.kind == "matrix"
    assert spec.element.kind == "primitive"
    assert spec.element.name == "int"


def test_hint_parses_matrix_udt():
    cg = _make_codegen()
    spec = cg._type_spec_from_hint_name("matrix<Pivot>")
    assert spec.kind == "matrix"
    assert spec.element.kind == "udt"
    assert spec.element.name == "Pivot"


def test_to_cpp_matrix_float_is_pinematrix():
    cg = _make_codegen()
    spec = TypeSpec.matrix(TypeSpec.primitive("float"))
    assert cg._type_spec_to_cpp(spec) == "PineMatrix"


def test_to_cpp_matrix_int():
    cg = _make_codegen()
    spec = TypeSpec.matrix(TypeSpec.primitive("int"))
    # Recorded on TradingView: a whole number has 64 bits, in a map too.
    assert cg._type_spec_to_cpp(spec) == "PineGenericMatrix<int64_t>"


def test_to_cpp_matrix_color_lowers_to_int64():
    cg = _make_codegen()
    spec = TypeSpec.matrix(TypeSpec.primitive("color"))
    assert cg._type_spec_to_cpp(spec) == "PineGenericMatrix<int64_t>"


def test_to_cpp_matrix_udt():
    cg = _make_codegen()
    spec = TypeSpec.matrix(TypeSpec.udt("Pivot"))
    assert cg._type_spec_to_cpp(spec) == "PineGenericMatrix<::pfudt::pf_safe_Pivot>"


def test_default_for_udt_spec():
    cg = _make_codegen()
    spec = TypeSpec.udt("Pivot")
    assert cg._default_for_spec(spec) == "::pfudt::pf_safe_Pivot{}"


# ---------------------------------------------------------------------------
# Task 2.7: MemberAccess matrix branch
# ---------------------------------------------------------------------------

def test_member_access_matrix_row_returns_array_of_element():
    cg = _make_codegen()
    cg._matrix_specs = {"m": TypeSpec.matrix(TypeSpec.primitive("int"))}
    cg._collection_types = {"m": TypeSpec.matrix(TypeSpec.primitive("int"))}
    from pineforge_codegen.ast_nodes import FuncCall, MemberAccess, Identifier, NumberLiteral
    node = FuncCall(
        callee=MemberAccess(object=Identifier(name="m"), member="row"),
        args=[NumberLiteral(value=0)],
        kwargs={},
    )
    spec = cg._type_spec_from_expr(node)
    assert spec is not None
    assert spec.kind == "array"
    assert spec.element.kind == "primitive"
    # A matrix holds whole numbers of 64 bits, so its rows do.
    assert spec.element.name == "int64"


def test_member_access_matrix_copy_returns_same_spec():
    cg = _make_codegen()
    elem = TypeSpec.udt("Pivot")
    cg._matrix_specs = {"m": TypeSpec.matrix(elem)}
    cg._collection_types = {"m": TypeSpec.matrix(elem)}
    from pineforge_codegen.ast_nodes import FuncCall, MemberAccess, Identifier
    node = FuncCall(
        callee=MemberAccess(object=Identifier(name="m"), member="copy"),
        args=[],
        kwargs={},
    )
    spec = cg._type_spec_from_expr(node)
    assert spec.kind == "matrix"
    assert spec.element.kind == "udt"
    assert spec.element.name == "Pivot"


# ---------------------------------------------------------------------------
# Task 2.8: matrix.new<T> dispatch
# ---------------------------------------------------------------------------

from pineforge_codegen import transpile
from tests import _compile as compile_env, _series_sma_oracle as oracle
from tests.test_variables_named_like_namespaces import rows


def _emit(src: str) -> str:
    return transpile(src)


def test_matrix_new_int_emits_pinegenericmatrix():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(3, 3, 0)
m.set(0, 0, 7)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t>::new_(3, 3, 0)" in cpp


def test_matrix_new_float_unchanged():
    src = '''//@version=6
strategy("t")
var m = matrix.new<float>(2, 2, 0.0)
'''
    cpp = _emit(src)
    assert "PineMatrix::new_(2, 2, 0.0)" in cpp
    assert "PineGenericMatrix" not in cpp


def test_matrix_new_color_lowers_to_int64():
    src = '''//@version=6
strategy("t")
var m = matrix.new<color>(2, 2)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t>::new_(2, 2," in cpp


def test_matrix_new_udt_uses_brace_init():
    src = '''//@version=6
strategy("t")
type Pt
    float x
    float y
var m = matrix.new<Pt>(1, 1)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<::pfudt::pf_safe_Pt>::new_(1, 1, ::pfudt::pf_safe_Pt{})" in cpp


def test_udt_constructor_wrapping_matrix_new_keeps_udt_member_type():
    src = '''//@version=6
strategy("t")
type Holder
    matrix<int> nested
var Holder holder = Holder.new(matrix.new<int>(1, 1, 7))
observed = holder.nested.get(0, 0)
'''
    cpp = _emit(src)

    assert "    ::pfudt::pf_safe_Holder holder;" in cpp
    assert "    PineMatrix holder;" not in cpp
    assert (
        "_pf_udt_Holder.create(_PFUdtRecord_Holder{"
        ".nested = PineGenericMatrix<int64_t>::new_(1, 1, 7)})"
    ) in cpp
    compile_env.compile_cpp(cpp, label="udt-constructor-wrapping-matrix-new")


# ---------------------------------------------------------------------------
# Task 2.9: numeric-only gate
# ---------------------------------------------------------------------------

def test_method_form_det_on_bool_rejected():
    src = '''//@version=6
strategy("t")
var m = matrix.new<bool>(2, 2, false)
x = m.det()
'''
    import pytest
    with pytest.raises(Exception, match="type matrix<bool> for matrix<float> parameter 'id'"):
        _emit(src)


def test_c_style_det_on_bool_rejected():
    src = '''//@version=6
strategy("t")
var m = matrix.new<bool>(2, 2, false)
x = matrix.det(m)
'''
    import pytest
    with pytest.raises(Exception, match="type matrix<bool> for matrix<float> parameter 'id'"):
        _emit(src)


def test_method_form_det_on_float_allowed():
    src = '''//@version=6
strategy("t")
var m = matrix.new<float>(2, 2, 0.0)
x = m.det()
'''
    cpp = _emit(src)
    assert ".det()" in cpp


def test_sort_on_float_matrix_allowed():
    src = '''//@version=6
strategy("t")
var m = matrix.new<float>(3, 3, 0.0)
m.sort(0)
'''
    cpp = _emit(src)
    assert ".sort(" in cpp


# ---------------------------------------------------------------------------
# Task 2.10: sort UDT rejection
# ---------------------------------------------------------------------------

def test_sort_on_udt_matrix_rejected():
    src = '''//@version=6
strategy("t")
type Pt
    float x
var m = matrix.new<Pt>(2, 2)
m.sort(0)
'''
    import pytest
    with pytest.raises(Exception, match="sort requires"):
        _emit(src)


def test_sort_on_int_matrix_allowed():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
m.sort(0)
'''
    cpp = _emit(src)
    assert ".sort(" in cpp


# ---------------------------------------------------------------------------
# Task 2.11: LHS spec from receiver
# ---------------------------------------------------------------------------

def test_lhs_typing_var_m2_eq_m_copy_int():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
var m2 = m.copy()
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t>" in cpp


def test_lhs_typing_var_m2_eq_m_transpose_udt():
    src = '''//@version=6
strategy("t")
type Pt
    float x
var m = matrix.new<Pt>(2, 2)
var m2 = m.transpose()
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<::pfudt::pf_safe_Pt>" in cpp


def test_lhs_typing_var_m_eq_matrix_new_int_local():
    src = '''//@version=6
strategy("t")
m = matrix.new<int>(2, 2, 0)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t>" in cpp


# ---------------------------------------------------------------------------
# Task 2.13: reassign type-mismatch
# ---------------------------------------------------------------------------

def test_reassign_matrix_type_mismatch_rejected():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
m := matrix.new<float>(2, 2, 0.0)
'''
    import pytest
    # expectation corrected: "element type mismatch on reassignment" -> the sentence for every
    # variable with a type of its own, because the analyzer refuses the matrix first now
    # (tests/test_element_types.py).
    with pytest.raises(Exception, match=(
            'Cannot assign a value of the "matrix<float>" type to the "m" variable')):
        _emit(src)


def test_reassign_matrix_same_type_allowed():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
m := matrix.new<int>(3, 3, 1)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t>" in cpp


# ---------------------------------------------------------------------------
# Task 2.14: header inclusion (both matrix.hpp + generic_matrix.hpp)
# ---------------------------------------------------------------------------

def test_emit_includes_both_matrix_headers_when_matrix_used():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
'''
    cpp = _emit(src)
    assert "#include <pineforge/matrix.hpp>" in cpp
    assert "#include <pineforge/generic_matrix.hpp>" in cpp


# ---------------------------------------------------------------------------
# Task 2.16: analyzer records matrix spec
# ---------------------------------------------------------------------------

def test_analyzer_records_matrix_spec_in_collection_types():
    from pineforge_codegen.lexer import Lexer
    from pineforge_codegen.parser import Parser
    from pineforge_codegen.analyzer import Analyzer
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
'''
    tokens = Lexer(src).tokenize()
    ast = Parser(tokens, source=src).parse()
    ctx = Analyzer(ast).analyze()
    assert "m" in ctx.collection_types
    spec = ctx.collection_types["m"]
    assert spec.kind == "matrix"
    assert spec.element.name == "int"


# ---------------------------------------------------------------------------
# Task 2.18: bool flow + empty matrix + Series<matrix> probes
# ---------------------------------------------------------------------------

def test_matrix_bool_flow():
    src = '''//@version=6
strategy("t")
var m = matrix.new<bool>(2, 2, false)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<bool>" in cpp


def test_empty_matrix_then_int():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(0, 0, 0)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t>::new_(0, 0, 0)" in cpp


def test_series_matrix_history_udt():
    src = '''//@version=6
strategy("t")
type Pt
    float x
var m = matrix.new<Pt>(2, 2)
v = (m[1]).get(0, 0)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<::pfudt::pf_safe_Pt>" in cpp


def test_chained_receiver_preserves_matrix_spec():
    src = '''//@version=6
strategy("t")
var m = matrix.new<int>(2, 2, 0)
var m2 = m.transpose().copy()
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<int64_t> m2" in cpp or "PineGenericMatrix<int64_t>\n    m2" in cpp


def test_default_for_unregistered_udt_is_not_emitted_as_a_type_name():
    # An undeclared name is not a C++ type.  Imported libraries are inlined
    # and their types declared, so nothing valid reaches this fallback.
    cg = _make_codegen()
    cg._udt_defs = {}
    spec = TypeSpec.udt("Imported")
    assert cg._default_for_spec(spec) == "0.0"


def test_matrix_bool_round_trip():
    src = '''//@version=6
strategy("t")
var m = matrix.new<bool>(2, 2, false)
m.set(0, 0, true)
v = m.get(0, 0)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<bool>" in cpp
    assert ".set(" in cpp
    assert ".get(" in cpp


def test_matrix_udt_no_default_ctor_compile_check():
    src = '''//@version=6
strategy("t")
type Pt
    float x
var m = matrix.new<Pt>(2, 2)
'''
    cpp = _emit(src)
    assert "PineGenericMatrix<::pfudt::pf_safe_Pt>::new_(2, 2, ::pfudt::pf_safe_Pt{})" in cpp


@pytest.mark.parametrize("kind, join", [
    ("float", "matrix.concat(first, second)"),
    ("float", "first.concat(second)"),
    ("int", "matrix.concat(first, second)"),
])
def test_concat_puts_the_second_matrix_below_the_first(kind, join):
    """Recorded on TradingView: two matrices of one row and two columns join to
    two rows and two columns, and the last element is the second matrix's."""
    source = f"""//@version=6
strategy("Two matrices joined")
first = matrix.new<{kind}>(1, 2, 1)
second = matrix.new<{kind}>(1, 2, 3)
{join}
int height = matrix.rows(first)
int width = matrix.columns(first)
float last = matrix.get(first, height - 1, width - 1)
"""
    assert rows(source, "height", "width", "last") == [(2, 2, 3)] * oracle.BARS


@pytest.mark.parametrize("kind, join", [
    ("float", "matrix.concat(first, second)"),
    ("int", "first.concat(second)"),
])
def test_concat_gives_the_first_matrix_back(kind, join):
    """Recorded on TradingView: the first matrix has the rows of both, and the
    result is that same matrix: a value written to the result shows in the first."""
    source = f"""//@version=6
strategy("The joined matrix is the first one")
first = matrix.new<{kind}>(1, 2, 1)
second = matrix.new<{kind}>(1, 2, 3)
joined = {join}
matrix.set(joined, 0, 0, 9)
int height = matrix.rows(first)
int joinedHeight = matrix.rows(joined)
float corner = matrix.get(first, 0, 0)
"""
    assert rows(source, "height", "joinedHeight", "corner") == [(2, 2, 9)] * oracle.BARS


def test_concat_grows_the_matrix_under_each_of_its_names():
    """Pine's manual: a variable or a parameter that is given a matrix holds that
    matrix, not a copy. Joined to itself, it has its rows twice."""
    source = """//@version=6
strategy("One matrix under three names")
grow(matrix<float> block) =>
    block.concat(matrix.new<float>(1, 2, 3.0))
    block.rows()
first = matrix.new<float>(1, 2, 1.0)
held = first
held.concat(first)
int inside = grow(first)
int height = matrix.rows(held)
"""
    assert rows(source, "inside", "height") == [(3, 3)] * oracle.BARS


@pytest.mark.parametrize("kind, binding, offset, expected", [
    pytest.param("float", "row", "0", (2, 79, 34), id="rows-in-order"),
    pytest.param("int", "[position, row]", "100 * position", (2, 79, 134),
                 id="row-index-and-value"),
])
def test_for_in_reads_the_matrix_rows(kind, binding, offset, expected):
    source = f'''//@version=6
strategy("Matrix row iteration")
m = matrix.new<{kind}>(2, 2)
m.set(0, 0, 7)
m.set(0, 1, 9)
m.set(1, 0, 3)
m.set(1, 1, 4)
seen = array.new<float>()
for {binding} in m
    seen.push({offset} + row.get(0) * 10 + row.get(1))
observedCount = seen.size()
observedFirst = seen.get(0)
observedSecond = seen.get(1)
plot(observedFirst + observedSecond + observedCount)
'''
    # The row values are not measured on TradingView: this row only builds the generated code.
    compile_env.compile_cpp(transpile(source), label="matrix row iteration")
