"""Lossless parsing and dispatch for typed Pine v6 method receivers.

Primitive and generic receiver hints must survive parsing.  In particular, a
user method whose name collides with a collection builtin must win dispatch;
otherwise the authored declaration can disappear while valid but wrong C++ is
emitted for the builtin body.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import _generate, transpile
from pineforge_codegen.ast_nodes import MethodDef
from pineforge_codegen.errors import CompileError, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import PineType
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu
from tests._list_memory import without_list_memory


@pytest.mark.parametrize(
    ("receiver_hint", "expected_hint"),
    [
        ("int", "int"),
        ("float", "float"),
        ("bool", "bool"),
        ("string", "string"),
        ("array<int>", "array<int>"),
        ("map<string, int>", "map<string,int>"),
        ("matrix<float>", "matrix<float>"),
        ("int[]", "array<int>"),
    ],
)
def test_method_receiver_type_hint_parses_without_recovery(
    receiver_hint: str,
    expected_hint: str,
) -> None:
    source = f'''//@version=6
strategy("typed method receiver")
method inspect({receiver_hint} self) => 1
result = 0
'''

    program = Parser(Lexer(source).tokenize(), source=source).parse()
    assert (program.annotations or {}).get("parse_recovery_count", 0) == 0
    methods = [node for node in program.body if isinstance(node, MethodDef)]
    assert len(methods) == 1
    assert methods[0].type_name == expected_hint
    assert methods[0].params == ["self"]
    assert methods[0].annotations["param_type_hints"] == [expected_hint]


@pytest.mark.parametrize("qualifier", ["series", "simple", "const"])
@pytest.mark.parametrize("hint", ["float", "array<float>", "Sample"])
def test_qualified_receiver_keeps_its_type_and_parameter_position(qualifier, hint):
    source = f"""//@version=6
strategy("Receiver types")
type Sample
    float value
method read({qualifier} {hint} item, simple int offset = 0) => item
"""
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    method, = (node for node in program.body if isinstance(node, MethodDef))
    assert method.type_name == hint
    assert method.params == ["item", "offset"]
    assert method.annotations["param_type_hints"] == [hint, "int"]
    assert method.annotations["method_param_qualifiers"] == [qualifier, "simple"]


@pytest.mark.parametrize("word", ["series", "simple"])
def test_receiver_type_can_itself_be_a_qualifier_word(word):
    source = f"""//@version=6
strategy("A type named like a qualifier")
type {word}
    float value
method read({word} this) => this.value
"""
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    method, = (node for node in program.body if isinstance(node, MethodDef))
    assert method.type_name == word
    assert method.params == ["this"]
    assert not method.annotations.get("method_param_qualifiers")


def test_qualifier_alone_is_not_a_receiver_type():
    with pytest.raises(CompileError) as caught:
        transpile('//@version=6\nstrategy("Missing type")\nmethod read(series x) => x\n')
    diagnostic, = caught.value.diagnostics
    assert diagnostic.phase is Phase.PARSER
    assert diagnostic.location.line == 3


@pytest.mark.parametrize("qualifier,accepted,rejected,rank", [
    ("simple", "input.bool(true)", "close > open", "series"),
    ("const", "true", "input.bool(true)", "input"),
])
def test_receiver_qualifier_checks_the_value_before_the_dot(qualifier, accepted, rejected, rank):
    source = f"""//@version=6
strategy("Receiver qualifier")
method fetch({qualifier} bool flag) => flag
bool pick = {accepted}
result = pick.fetch()
"""
    # An input is fixed for a run but is not a constant. A bar comparison
    # can change on every bar. Neither qualifier changes the generated type.
    assert transpile(source) == transpile(source.replace(f"{qualifier} bool", "bool"))
    with pytest.raises(CompileError) as caught:
        transpile(source.replace(accepted, rejected))
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.args == {
        "function_name": "bool.fetch", "name": "flag",
        "argument_qualifier": rank, "parameter_qualifier": qualifier,
    }
    assert (diagnostic.location.line, diagnostic.location.col) == (5, 10)


def test_simple_receiver_checks_a_comparison_without_a_variable():
    source = """//@version=6
strategy("Expression receiver")
method fetch(simple bool flag) => flag
result = (close > open).fetch()
"""
    # The comparison depends on the bar even without a named intermediate.
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.args["argument_qualifier"] == "series"
    assert diagnostic.args["name"] == "flag"


@pytest.mark.parametrize("local", ["stored", "subject"])
def test_qualified_receiver_and_inner_variable_keep_separate_values(local):
    source = f"""//@version=6
strategy("Receiver and local history")
method displace(series float subject) =>
    float carried = subject
    if bar_index % 3 == 0
        var float {local} = carried
        {local} := nz({local}[1], carried) + 2.75
        carried += {local}
    carried + subject
float value = 10.0 + float(bar_index % 11) / 4.0
float observed = value.displace()
"""
    cpp = transpile(source)
    assert cpp == transpile(source.replace("series float subject", "float subject"))
    output = run_emitted_tu(cpp, oracle.per_bar_driver(("observed",)),
                            opt="-O0", label=f"receiver-history-{local}")
    values = oracle.column(oracle.per_bar_rows(output, 1))
    # TradingView order quantities for both spellings. The local starts at
    # 10 and gains 2.75 every third bar. Bar 16 uses just twice the receiver.
    expected = {0: 32.75, 3: 37, 6: 41.25, 9: 45.5, 12: 44.25, 16: 22.5}
    assert {bar: values[bar] for bar in expected} == expected


def test_primitive_receiver_method_emits_authored_body() -> None:
    source = '''//@version=6
strategy("primitive receiver method")
method add(int self, int delta) => self + delta + 100
result = 1.add(4)
'''

    cpp = transpile(source)
    assert re.search(r"int _udt_int_add\(int self, int delta\)", cpp)
    assert "_udt_int_add(1, 4)" in cpp
    assert "None()" not in cpp
    compile_cpp(cpp, label="primitive-method-receiver")


@pytest.mark.parametrize("result", ["object", "array"])
@pytest.mark.parametrize("receiver,kind,number,expected", [
    # On the second bar open is 10 and close is 12.
    pytest.param("(close + open)", "float", "item", 22, id="sum"),  # 12 + 10
    pytest.param("(-close)", "float", "item", -12, id="negative"),  # -12
    pytest.param("(close > open ? 1 : 2)", "int", "item", 1, id="choice"),  # 12 > 10
    pytest.param("(close > open)", "bool", "item ? 1 : 0", 1, id="comparison"),  # true
    # expectation corrected: close[1].wrap() -> (close[1]).wrap(), because TradingView refuses
    # a method call straight after the brackets of the past (CE10010).
    pytest.param("(close[1])", "float", "item", 10, id="history"),  # first close
    pytest.param('("a" + "b")', "string", "str.length(item)", 2, id="text"),  # "ab"
    pytest.param("math.abs(open - close)", "float", "item", 2, id="call"),  # abs(-2)
])
def test_expression_receiver_keeps_the_method_result(result, receiver, kind, number, expected):
    if result == "object":
        body, read = f"Sample.new({number})", "payload.value"
    else:
        # Both copies of the receiver count, whatever their value.
        body, read, expected = "array.from(item, item)", "payload.size()", 2
    source = f"""//@version=6
strategy("Method result")
type Sample
    float value
method wrap({kind} item) => {body}
payload = {receiver}.wrap()
observed = {read}
"""
    _, ctx, cpp, _, _ = _generate(source, check_support=True, filename="<input>")
    # The declaration has no type hint. Only the method body gives it a type.
    assert ctx.symbols.resolve("payload").type_spec.kind == (
        "udt" if result == "object" else "array"
    )
    output = run_emitted_tu(
        cpp, oracle.per_bar_driver(("observed",), closes=(10, 12)),
        opt="-O0", label=f"method-{kind}-{result}",
    )
    assert oracle.per_bar_rows(output, 1, bars=2)[1] == (expected,)


def test_numeric_method_result_matches_the_overload_of_the_sum():
    source = """//@version=6
strategy("Numeric methods")
method adjust(int item) => item + 1
method adjust(float item) => item + 0.5
a = 2
b = 3
c = 3.25
whole = (a + b).adjust()
fraction = (a + c).adjust()
"""
    _, ctx, cpp, _, _ = _generate(source, check_support=True, filename="<input>")
    # Adding two ints gives an int; adding 3.25 gives a float.
    assert ctx.symbols.resolve("whole").pine_type is PineType.INT
    assert ctx.symbols.resolve("fraction").pine_type is PineType.FLOAT
    assert re.search(r"\bwhole = [^;]*\b_udt_int_adjust(?:_cs\d+)?\(", cpp)
    assert re.search(r"\bfraction = [^;]*\b_udt_float_adjust(?:_cs\d+)?\(", cpp)
    output = run_emitted_tu(
        cpp, oracle.per_bar_driver(("whole", "fraction"), closes=(10,)),
        opt="-O0", label="numeric-method-results",
    )
    # The int method adds 1 to 2 + 3. The float method adds 0.5 to 2 + 3.25.
    assert oracle.per_bar_rows(output, 2, bars=1) == [(6, 5.75)]


@pytest.mark.parametrize("receiver,owner", [("First.off", "First"), ("aliasValue", "Second")])
def test_enum_value_selects_its_own_method(receiver, owner):
    source = f"""//@version=6
strategy("Enum receiver")
enum First
    off
    on
enum Second
    off
    on
method score(First item) => item == First.on ? 1.0 : 0.0
method score(Second item) => item == Second.on ? 2.0 : 0.0
picked = close > open ? Second.on : Second.off
aliasValue = picked
observed = {receiver}.score()
"""
    # The two enums have identical ordinals. The member or the two arms
    # behind the alias identify which enum supplies the method.
    cpp = transpile(source)
    assert re.search(rf"\bobserved = [^;]*\b_udt_{owner}_score(?:_cs\d+)?\(", cpp)
    compile_cpp(cpp, label="enum-receiver-alias")


def test_primitive_history_receiver_uses_series_boundary() -> None:
    source = '''//@version=6
strategy("primitive history receiver")
method previous(int self) => self[1]
current = bar_index
result = current.previous()
'''

    cpp = transpile(source)
    # expectation corrected: a result of int64_t -> of double, because an earlier value can
    # be missing (docs/reference/known-codegen-quirks.md, 9). The history itself is whole.
    assert re.search(
        r"double _udt_int_previous(?:_cs0)?\(const Series<int64_t>& self\)",
        cpp,
    )
    assert "current.previous()" not in cpp
    assert re.search(r"_udt_int_previous(?:_cs0)?\(\(\[&\]\(\)", cpp)
    compile_cpp(cpp, label="primitive-history-method-receiver")


def test_array_user_method_precedes_same_named_builtin() -> None:
    source = '''//@version=6
strategy("array builtin collision")
method push(array<int> self, int value) => array.unshift(self, value + 100)
var array<int> values = array.new<int>()
values.push(7)
result = values.get(0)
'''

    cpp = transpile(source)
    assert re.search(r"_udt_array_int_+push\(values, 7\)", cpp)
    assert "values.push_back(7);" not in without_list_memory(cpp)
    # ea9ad9d proves the parameter present from the literal actual, 7.
    assert "self.insert(self.begin(), (value + 100));" in without_list_memory(cpp)
    compile_cpp(cpp, label="array-method-builtin-collision")


def test_map_receiver_keeps_shared_id_value_handle() -> None:
    source = '''//@version=6
strategy("map builtin collision")
method put(map<string, int> self, string key, int value) => map.put(self, key, value + 100)
var map<string, int> values = map.new<string, int>()
values.put("answer", 7)
result = values.get("answer")
'''

    cpp = transpile(source)
    # Recorded on TradingView: a whole number has 64 bits, in a map too.
    assert re.search(
        r"_udt_map_string_int_put\(PineMap<std::string, int64_t> self, "
        r"std::string key, int value\)",
        cpp,
    )
    assert '_udt_map_string_int_put(values, std::string("answer"), 7)' in cpp
    assert 'values.put(std::string("answer"), 7);' not in cpp
    compile_cpp(cpp, label="map-method-builtin-collision")


def test_matrix_receiver_emits_by_reference_before_builtin() -> None:
    source = '''//@version=6
strategy("matrix builtin collision")
method set(matrix<int> self, int row, int col, int value) =>
    matrix.set(self, row, col, value + 100)
    matrix.get(self, row, col)
var matrix<int> values = matrix.new<int>(1, 1, 0)
values.set(0, 0, 7)
result = values.get(0, 0)
'''

    cpp = transpile(source)
    # Recorded on TradingView: a whole number has 64 bits.
    assert re.search(
        r"_udt_matrix_int_set\(PineGenericMatrix<int64_t>& self, int row, "
        r"int col, int value\)",
        cpp,
    )
    assert "_udt_matrix_int_set(values, 0, 0, 7)" in cpp
    assert "values.set(0, 0, 7);" not in cpp
    compile_cpp(cpp, label="matrix-method-builtin-collision")
