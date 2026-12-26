"""Exact primitive UDF return typing for direct terminal array ``get`` calls."""

from __future__ import annotations

from itertools import product

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import compile_cpp
from tests.test_table_receiver_types import _observe


_GET_SHAPES_SOURCE = r'''//@version=6
strategy("Terminal array get shapes")

method_positional() =>
    array<string> values = array.from("method-positional")
    values.get(0)

method_keyword(array<string> values) =>
    values.get(index=0)

functional_positional() =>
    array<string> values = array.from("functional-positional")
    array.get(values, 0)

functional_mixed(array<string> values) =>
    array.get(values, index=0)

functional_keyword() =>
    array<string> values = array.from("functional-keyword")
    array.get(id=values, index=0)

shadowed_namespace() =>
    array<string> array = array.from("shadowed")
    array.get(0)

parameter_values = array.from("parameter")
a = method_positional()
b = method_keyword(parameter_values)
c = functional_positional()
d = functional_mixed(parameter_values)
e = functional_keyword()
f = shadowed_namespace()
if bar_index == 0 and a == "method-positional" and b == "parameter" and c == "functional-positional" and d == "parameter" and e == "functional-keyword" and f == "shadowed"
    strategy.entry("L", strategy.long)
'''


_PRIMITIVE_TYPES_SOURCE = r'''//@version=6
strategy("Terminal array get primitive types")

get_int() =>
    array<int> values = array.from(1)
    values.get(0)

get_float() =>
    array<float> values = array.from(1.5)
    array.get(values, 0)

get_bool() =>
    array<bool> values = array.from(true)
    values.get(index=0)

get_string() =>
    array<string> values = array.from("x")
    array.get(id=values, index=0)

get_color() =>
    array<color> values = array.new<color>()
    values.push(color.red)
    values.get(0)

i = get_int()
f = get_float()
b = get_bool()
s = get_string()
c = get_color()
if bar_index == 0 and i == 1 and f == 1.5 and b and s == "x" and c == color.red
    strategy.entry("L", strategy.long)
'''


def _masking_matrix_source(
    *,
    functional: bool,
    parameter: bool,
    reuse_receiver_name: bool,
    string_first: bool,
) -> str:
    """Build one frozen representation/order cell around the same defect."""

    def function(kind: str) -> list[str]:
        is_string = kind == "string"
        func_name = f"read_{kind}"
        type_name = "string" if is_string else "int"
        literal = '"ok"' if is_string else "7"
        receiver = "values" if reuse_receiver_name else f"{kind}_values"
        if parameter:
            lines = [f"{func_name}(array<{type_name}> {receiver}) =>"]
        else:
            lines = [
                f"{func_name}() =>",
                f"    array<{type_name}> {receiver} = array.from({literal})",
            ]
        terminal = (
            f"array.get({receiver}, 0)"
            if functional
            else f"{receiver}.get(0)"
        )
        lines.append(f"    {terminal}")
        return lines

    ordered = ["string", "int"] if string_first else ["int", "string"]
    lines = [
        "//@version=6",
        'strategy("Terminal array get masking matrix")',
    ]
    for kind in ordered:
        lines.extend(function(kind))
    if parameter:
        lines.extend(
            [
                'string_inputs = array.from("ok")',
                "int_inputs = array.from(7)",
                "observed_string = read_string(string_inputs)",
                "observed_int = read_int(int_inputs)",
            ]
        )
    else:
        lines.extend(
            [
                "observed_string = read_string()",
                "observed_int = read_int()",
            ]
        )
    lines.extend(
        [
            'if bar_index == 0 and observed_string == "ok" and observed_int == 7',
            '    strategy.entry("L", strategy.long)',
        ]
    )
    return "\n".join(lines) + "\n"


def test_all_established_get_shapes_infer_string_and_compile():
    cpp = transpile(_GET_SHAPES_SOURCE)
    for name in (
        "method_positional",
        "method_keyword",
        "functional_positional",
        "functional_mixed",
        "functional_keyword",
        "shadowed_namespace",
    ):
        assert f"std::string {name}(" in cpp
    compile_cpp(cpp)


def test_all_primitive_element_types_emit_exact_udf_returns_and_compile():
    cpp = transpile(_PRIMITIVE_TYPES_SOURCE)
    for signature in (
        "int get_int(",
        "double get_float(",
        "bool get_bool(",
        "std::string get_string(",
        "int64_t get_color(",
    ):
        assert signature in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(("body", "expected"), [
    pytest.param("mask() =>\n    marks = array.new_string(3, \"0\")\n    marks.set(1, \"1\")\n"
                 "    array.join(marks, \"\")\nobserved = mask()\n", "010", id="join"),
    pytest.param("newest() =>\n    names = array.from(\"a\", \"b\")\n    names.last()\n"
                 "observed = newest()\n", "b", id="last"),
    pytest.param("type Card\n    array<string> names\n"
                 "method title(Card this) => this.names.join(\"-\")\n"
                 "card = Card.new(array.from(\"a\", \"b\"))\nobserved = card.title()\n", "a-b",
                 id="method"),
])
def test_a_text_from_a_functions_own_array_is_its_result(body: str, expected: str):
    assert _observe(body) == expected


def test_exact_return_spec_prevents_stateful_call_revisit_in_array_from():
    source = r'''//@version=6
strategy("Stateful terminal array get")
read_value() =>
    unused = ta.sma(close, 2)
    values = array.from("x")
    values.get(0)
wrapped = array.from(read_value())
if bar_index == 0 and wrapped.get(0) == "x"
    strategy.entry("L", strategy.long)
'''
    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "read_value_cs1" not in cpp
    assert "_ta_sma_1_cs" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("functional", "parameter", "reuse_receiver_name", "string_first"),
    product((False, True), repeat=4),
)
def test_terminal_get_representation_and_order_matrix(
    functional: bool,
    parameter: bool,
    reuse_receiver_name: bool,
    string_first: bool,
):
    """Complete 2^4 input matrix; base/candidate is the fifth publish factor."""
    source = _masking_matrix_source(
        functional=functional,
        parameter=parameter,
        reuse_receiver_name=reuse_receiver_name,
        string_first=string_first,
    )
    cpp = transpile(source)
    assert "std::string read_string(" in cpp
    assert "int read_int(" in cpp
    compile_cpp(cpp)


def test_udt_array_element_return_preserves_handle_type():
    source = r'''//@version=6
strategy("Terminal UDT array get remains identity-gated")
type Item
    int value
pick() =>
    array<Item> values = array.from(Item.new(1))
    values.get(0)
observed = pick()
'''
    cpp = transpile(source)
    assert "::pfudt::pf_safe_Item pick(" in cpp
    assert "double pick(" not in cpp
    compile_cpp(cpp)


# Recorded on TradingView: beside a variable named array the function of the
# namespace is still meant.
@pytest.mark.parametrize("read", [
    pytest.param("    array.get(global_values, 0)\n", id="kept-list"),
    pytest.param(
        "    local_value = array.get(array.from(produce()), 0)\n    local_value\n",
        id="list-built-in-place"),
])
def test_scalar_local_named_array_does_not_change_the_namespace_call_type(read):
    # Pine looks up produce in the definitions above the call in blocked.
    source = f'''//@version=6
strategy("Array namespace call beside a scalar local")
global_values = array.from("x")
produce() =>
    "x"
blocked() =>
    int array = 1
{read}observed = blocked()
'''
    cpp = transpile(source)
    # The call is the array namespace's get over an array<string>: a string
    # function (a579dae1 types a terminal call from its callee's bound specs).
    # It used to keep the unrefined double, which a string body does not
    # compile with; the engine reads its value in
    # test_e2e_array_terminal_temporaries.py.
    assert "std::string blocked(" in cpp
    assert "double blocked(" not in cpp


def test_temporary_array_from_receiver_reuses_captured_type_without_new_clones():
    source = r'''//@version=6
strategy("Temporary receiver stays outside terminal get refinement")
producer() =>
    unused = ta.sma(close, 2)
    "x"
outer() =>
    array.get(array.from(producer()), 0)
observed = outer()
'''
    cpp = transpile(source)
    assert "std::string outer_cs0(" in cpp
    assert "double outer_cs0(" not in cpp
    assert "std::vector<std::string>{producer_cs0()}" in cpp
    # Reuse the terminal TypeSpec captured while ``outer``'s lexical scope is
    # active, and treat every analyzer revisit of this exact FuncCall node as
    # the same Pine textual call site. Real caller variants are cloned later
    # by call-path propagation; this one-call source needs exactly cs0.
    assert "producer_cs1" not in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("functional", "keyword"),
    product((False, True), repeat=2),
)
def test_stateful_temporary_receiver_shape_matrix(
    functional: bool,
    keyword: bool,
):
    """All 2^2 call-shape cells retain exact string typing."""
    producer = '''produce() =>
    unused = ta.sma(close, 2)
    "x"
'''
    if functional:
        terminal = (
            "array.get(id=array.from(produce()), index=0)"
            if keyword
            else "array.get(array.from(produce()), 0)"
        )
    else:
        terminal = (
            "array.from(produce()).get(index=0)"
            if keyword
            else "array.from(produce()).get(0)"
        )
    reader = f"read_value() =>\n    {terminal}\n"
    source = (
        "//@version=6\n"
        'strategy("Temporary receiver shape matrix")\n'
        f"{producer}{reader}"
        "observed = read_value()\n"
    )

    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    assert "std::vector<std::string>{produce_cs" in cpp
    expected_clones = 1
    definitions = [
        index
        for index in range(8)
        if f"std::string produce_cs{index}(" in cpp
    ]
    assert definitions == list(range(expected_clones))
    assert f"std::vector<std::string>{{produce_cs{expected_clones - 1}()}}" in cpp
    assert sum(
        f"pineforge::source::PineFixedSma _ta_sma_1{'' if index == 0 else f'_cs{index}'};" in cpp
        for index in range(8)
    ) == expected_clones
    compile_cpp(cpp)


def test_nested_stateful_temporary_readers_isolate_two_call_paths():
    source = r'''//@version=6
strategy("Nested temporary reader isolation")
produce() =>
    unused = ta.sma(close, 2)
    "x"
middle() =>
    array.get(array.from(produce()), 0)
outer() =>
    array.get(array.from(middle()), 0)
first = outer()
second = outer()
'''
    cpp = transpile(source)
    for index in (0, 1):
        assert f"std::string produce_cs{index}(" in cpp
        assert f"std::string middle_cs{index}(" in cpp
        assert f"std::string outer_cs{index}(" in cpp
        assert f"std::vector<std::string>{{produce_cs{index}()}}" in cpp
        assert f"std::vector<std::string>{{middle_cs{index}()}}" in cpp
    assert "produce_cs2" not in cpp
    assert "middle_cs2" not in cpp
    assert "outer_cs2" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1") == 2
    compile_cpp(cpp)


@pytest.mark.parametrize(
    "terminal",
    (
        "array.get(make_values(), 0)",
        "array.copy(make_values()).get(0)",
        "array.copy(id=make_values()).get(0)",
        "make_values().copy().get(0)",
        "array.get(array.slice(values, 0, 1), 0)",
    ),
)
def test_arbitrary_temporary_array_receivers_type_the_terminal_result(terminal: str):
    source = f'''//@version=6
strategy("Temporary receiver scope boundary")
values = array.from("x")
make_values() =>
    array.copy(values)
blocked() =>
    {terminal}
observed = blocked()
'''
    cpp = transpile(source)
    # a579dae1 types a helper's terminal call from the callee's bound parameter
    # specs and its lexical globals, so the element of an array<string> is a
    # string whatever the receiver is spelled as. The helper used to keep the
    # unrefined double, which a string-returning body does not compile with; the
    # value is read on the engine in test_e2e_array_terminal_temporaries.py.
    assert "std::string blocked(" in cpp
    assert "double blocked(" not in cpp


def test_nested_method_copy_udt_element_preserves_handle_type():
    source = r'''//@version=6
strategy("Nested method copy reference boundary")
type Item
    int value
blocked() =>
    array.from(Item.new(1)).copy().get(0)
observed = blocked()
'''
    cpp = transpile(source)
    assert "::pfudt::pf_safe_Item blocked(" in cpp
    assert "double blocked(" not in cpp
    compile_cpp(cpp)


def test_local_map_named_array_is_not_a_builtin_array_producer():
    source = r'''//@version=6
strategy("Array producer namespace shadow")
blocked() =>
    map<string, string> array = map.new<string, string>()
    map.put(array, "k", "x")
    array.copy().get("k")
observed = blocked()
'''
    cpp = transpile(source)
    # The local map hides the array namespace, so copy and get follow the map's
    # declared value type. The helper used to keep the unrefined double.
    assert "std::string blocked(" in cpp
    assert "double blocked(" not in cpp


@pytest.mark.parametrize(
    "terminal",
    (
        "source.copy().get(0)",
        "array.copy(source).get(0)",
        "array.get(id=source.copy(), index=0)",
        "array.get(id=array.copy(source), index=0)",
    ),
)
def test_identifier_backed_copy_representations_return_exact_type(terminal: str):
    source = f'''//@version=6
strategy("Direct copy producer representations")
read_value() =>
    array<string> source = array.from("x")
    {terminal}
observed = read_value()
'''
    cpp = transpile(source)
    assert "std::string read_value(" in cpp
    assert "double read_value(" not in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("type_name", "literal", "expected_cpp"),
    (
        ("string", '"x"', "std::string"),
        ("int", "7", "int"),
    ),
)
@pytest.mark.parametrize(
    "terminal",
    (
        "array.copy(id=source).get(0)",
        "array.copy(id=source).get(index=0)",
        "array.get(array.copy(id=source), 0)",
        "array.get(array.copy(id=source), index=0)",
        "array.get(id=array.copy(id=source), index=0)",
    ),
)
def test_keyword_namespace_copy_representations_return_exact_type(
    type_name: str,
    literal: str,
    expected_cpp: str,
    terminal: str,
):
    source = f'''//@version=6
strategy("Direct keyword copy producer representations")
read_value() =>
    array<{type_name}> source = array.from({literal})
    {terminal}
observed = read_value()
'''
    cpp = transpile(source)
    assert f"{expected_cpp} read_value(" in cpp
    if type_name == "string":
        assert "double read_value(" not in cpp
    # expectation corrected: source -> pf_safe_source, because the C++ is checked as it is
    # written: a name of the script that the engine uses itself gets this prefix.
    assert f"std::vector<{expected_cpp}>(pf_safe_source)" in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    "copy_call",
    (
        "array.copy()",
        "array.copy(source, id=other)",
        "array.copy(source=source)",
    ),
)
def test_invalid_namespace_copy_receiver_shapes_fail_closed(copy_call: str):
    source = f'''//@version=6
strategy("Invalid direct keyword copy shape")
blocked() =>
    array<string> source = array.from("x")
    array<string> other = array.from("y")
    {copy_call}
observed = blocked()
'''
    with pytest.raises(
        CompileError,
        match="array.copy: expected exactly one receiver 'id'",
    ):
        transpile(source)


def test_stateful_keyword_copy_direct_producer_is_exact():
    source = '''//@version=6
strategy("Stateful direct keyword copy producer")
produce() =>
    unused = ta.sma(close, 2)
    "x"
read_value() =>
    array.get(id=array.copy(id=array.from(produce())), index=0)
observed = read_value()
'''

    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    assert "std::vector<std::string>(std::vector<std::string>{produce_cs0()})" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


def test_keyword_copy_of_nested_method_copy_is_exact():
    """Exercise the analyzer, keyword emitter, and nested-copy typer together."""
    source = '''//@version=6
strategy("Keyword copy of nested method copy")
produce() =>
    unused = ta.sma(close, 2)
    "x"
read_value() =>
    array.get(id=array.copy(id=array.from(produce()).copy()), index=0)
observed = read_value()
'''

    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    assert cpp.count("std::vector<std::string>{produce_cs0()}") == 1
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


@pytest.mark.parametrize(
    "terminal",
    (
        'array.from("x").copy().get(0)',
        'array.from("x").copy().get(index=0)',
        'array.get(array.from("x").copy(), 0)',
        'array.get(id=array.from("x").copy(), index=0)',
    ),
)
def test_nested_method_copy_direct_temporary_returns_exact_string(
    terminal: str,
):
    source = f'''//@version=6
strategy("Nested method copy direct temporary")
read_value() =>
    {terminal}
observed = read_value()
'''
    cpp = transpile(source)
    assert "std::string read_value(" in cpp
    assert "double read_value(" not in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    "expression",
    (
        'array.from("x").copy().get(0)',
        'array.copy(id=array.from("x")).get(0)',
        'array.get(id=array.copy(id=array.from("x").copy()), index=0)',
    ),
)
def test_copy_temporary_element_type_is_exact_outside_terminal_return(
    expression: str,
):
    source = f'''//@version=6
strategy("Copy temporary nonterminal typing")
global_value = {expression}
read_local() =>
    local_value = {expression}
    local_value == "x"
observed = read_local()
'''
    cpp = transpile(source)
    assert "std::string global_value =" in cpp
    assert "bool read_local(" in cpp
    # A text that is only compared is a view (codegen/helpers.py, compared_text).
    assert 'local_value == std::string_view("x")' in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("functional", "keyword"),
    product((False, True), repeat=2),
)
def test_nested_method_copy_temporary_stateful_matrix(
    functional: bool,
    keyword: bool,
):
    """All 2^2 get-shape cells keep one stateful element call site."""
    producer = '''produce() =>
    unused = ta.sma(close, 2)
    "x"
'''
    receiver = 'array.from(produce()).copy()'
    if functional:
        terminal = (
            f"array.get(id={receiver}, index=0)"
            if keyword
            else f"array.get({receiver}, 0)"
        )
    else:
        terminal = (
            f"{receiver}.get(index=0)"
            if keyword
            else f"{receiver}.get(0)"
        )
    reader = f"read_value() =>\n    {terminal}\n"
    source = (
        "//@version=6\n"
        'strategy("Nested method copy temporary matrix")\n'
        f"{producer}{reader}"
        "observed = read_value()\n"
    )

    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    assert "std::vector<std::string>(" in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("functional", "string", "copy_factory", "udf_element"),
    product((False, True), repeat=4),
)
def test_temporary_builtin_array_producer_matrix(
    functional: bool,
    string: bool,
    copy_factory: bool,
    udf_element: bool,
):
    """Complete 2^4 surface matrix around the two masked type gaps."""
    type_name = "string" if string else "int"
    literal = '"ok"' if string else "7"
    expected_cpp = "std::string" if string else "int"
    lines = [
        "//@version=6",
        'strategy("Temporary builtin array producer matrix")',
    ]
    if udf_element:
        lines.extend(
            [
                "produce() =>",
                "    unused = ta.sma(close, 2)",
                f"    {literal}",
            ]
        )
        element = "produce()"
    else:
        element = literal
    lines.append("read_value() =>")
    if copy_factory:
        lines.append(
            f"    array<{type_name}> source = array.from({element})"
        )
        receiver = "array.copy(source)"
    else:
        receiver = f"array.from({element})"
    terminal = (
        f"array.get({receiver}, 0)"
        if functional
        else f"{receiver}.get(0)"
    )
    lines.extend(
        [
            f"    {terminal}",
            "observed = read_value()",
        ]
    )
    source = "\n".join(lines) + "\n"

    cpp = transpile(source)
    suffix = "_cs0" if udf_element else ""
    assert f"{expected_cpp} read_value{suffix}(" in cpp
    if string:
        assert f"double read_value{suffix}(" not in cpp
    vector_type = "std::vector<std::string>" if string else "std::vector<int>"
    assert vector_type in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("literal", "expected_cpp"),
    (
        ("7", "int"),
        ("1.5", "double"),
        ("true", "bool"),
        ('"x"', "std::string"),
        ("color.red", "int64_t"),
    ),
)
def test_local_identity_return_preserves_every_primitive_signature(
    literal: str,
    expected_cpp: str,
):
    source = f'''//@version=6
strategy("Local identity primitive")
produce() =>
    {literal}
read_value() =>
    local_value = array.from(produce()).copy().get(0)
    local_value
observed = read_value()
'''

    cpp = transpile(source)
    assert f"{expected_cpp} read_value(" in cpp
    assert f"{expected_cpp} local_value =" in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("functional", "keyword", "copy_layer"),
    product((False, True), repeat=3),
)
def test_local_identity_stateful_representation_matrix(
    functional: bool,
    keyword: bool,
    copy_layer: bool,
):
    """All 2^3 get/copy cells preserve one stateful call site."""
    producer = '''produce() =>
    unused = ta.sma(close, 2)
    "x"
'''
    receiver = "array.from(produce())"
    if copy_layer:
        receiver = (
            f"array.copy(id={receiver})"
            if functional
            else f"{receiver}.copy()"
        )
    if functional:
        initializer = (
            f"array.get(id={receiver}, index=0)"
            if keyword
            else f"array.get({receiver}, 0)"
        )
    else:
        initializer = (
            f"{receiver}.get(index=0)"
            if keyword
            else f"{receiver}.get(0)"
        )
    reader = (
        "read_value() =>\n"
        f"    local_value = {initializer}\n"
        "    local_value\n"
    )
    source = (
        "//@version=6\n"
        'strategy("Local identity representation matrix")\n'
        f"{producer}{reader}"
        "observed = read_value()\n"
    )

    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    assert "std::string local_value =" in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


@pytest.mark.parametrize("body", (
    pytest.param("    local_value = array.from(produce()).get(0)\n    local_value\n",
                 id="temporary-array"),
    pytest.param("    values = array.from(produce())\n    local_value = values.get(0)\n"
                 "    local_value\n", id="named-array"),
    pytest.param("    first_value = array.from(produce()).get(0)\n"
                 "    local_value = first_value\n    local_value\n", id="second-local"),
    pytest.param("    local_value = array.from(produce()).get(0)\n"
                 "    extras = array.from(local_value)\n    local_value\n",
                 id="statement-between"),
))
def test_local_read_from_an_int_array_returns_an_int_in_every_form(body: str):
    """``array.from`` of an int makes an int array and ``get`` gives its
    element, however the function names the value before its last line."""
    source = (
        "//@version=6\n"
        'strategy("Int read from an array")\n'
        "produce() =>\n    unused = ta.sma(close, 2)\n    7\n"
        f"read_value() =>\n{body}"
        "observed = read_value()\n"
    )
    cpp = transpile(source)
    assert "int read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("type_hint", "literal", "expected_cpp", "compiles"),
    (
        ("float", "7", "double", True),
        ("string", "7", "std::string", False),
    ),
)
def test_local_identity_explicit_type_hint_remains_authoritative(
    type_hint: str,
    literal: str,
    expected_cpp: str,
    compiles: bool,
):
    source = f'''//@version=6
strategy("Typed local boundary")
produce() =>
    {literal}
read_value() =>
    {type_hint} local_value = array.from(produce()).copy().get(0)
    local_value
observed = read_value()
'''

    if not compiles:
        # expectation corrected: C++ that keeps the hint and does not compile -> refused where
        # the declaration stands, because Pine rejects a number for a text, also one that
        # comes out of an array.
        with pytest.raises(CompileError) as caught:
            transpile(source)
        diagnostic, = caught.value.diagnostics
        assert diagnostic.code == "PF-E2107"
        assert diagnostic.args == {
            "actual": "int", "name": "local_value", "declared": type_hint,
            "example": "str.tostring(x)",
        }
        assert (diagnostic.location.line, diagnostic.location.col) == (6, 5)
        return
    cpp = transpile(source)
    assert f"{expected_cpp} read_value(" in cpp
    assert f"{expected_cpp} local_value =" in cpp
    assert "int read_value(" not in cpp
    compile_cpp(cpp)


def _direct_terminal_element_shadow_source(
    *,
    shadow_kind: str | None,
    namespace_spelling: bool,
) -> str:
    """Build one direct-terminal lexical-shadow matrix cell."""
    producer = '''produce() =>
    unused = ta.sma(close, 2)
    "x"
'''
    terminal = (
        "array.get(array.copy(array.from(produce())), 0)"
        if namespace_spelling
        else "array.from(produce()).copy().get(0)"
    )
    if shadow_kind == "local":
        reader = f'''read_value() =>
    produce = 1
    {terminal}
'''
        invocation = "read_value()"
    elif shadow_kind == "parameter":
        reader = f'''read_value(float produce) =>
    {terminal}
'''
        invocation = "read_value(1.0)"
    else:
        reader = f'''read_value() =>
    {terminal}
'''
        invocation = "read_value()"
    return (
        "//@version=6\n"
        'strategy("Direct terminal element shadow")\n'
        f"{producer}{reader}"
        f"observed = {invocation}\n"
    )


def _assert_element_call_names_the_function(source: str, reader: str) -> None:
    """The reader returns the string of ``produce()``, also beside a local or
    a parameter ``produce``: a call names the function, a bare name the
    variable. TradingView runs ``array.from(item(), item).get(0)`` in a
    function with a parameter ``item`` and gives the function's value."""
    cpp = transpile(source)
    assert f"std::string {reader}_cs0(" in cpp
    assert f"double {reader}_cs0(" not in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


@pytest.mark.parametrize(
    ("shadow_kind", "namespace_spelling"),
    product(("local", "parameter"), (False, True)),
)
def test_direct_terminal_element_call_beside_a_namesake_names_the_function(
    shadow_kind: str,
    namespace_spelling: bool,
):
    """All 2^2 namesake/spelling cells read the function."""
    source = _direct_terminal_element_shadow_source(
        shadow_kind=shadow_kind,
        namespace_spelling=namespace_spelling,
    )
    _assert_element_call_names_the_function(source, "read_value")


# ``item()`` gives 2 and each variable ``item`` holds what the row says. The
# first value is TradingView's; the others are worked out by the same rule.
@pytest.mark.parametrize(("body", "expected"), [
    pytest.param("fetch(float item) => array.from(item(), item).get(0)\n"
                 "observed = fetch(5.0)\n", "2", id="call"),
    pytest.param("fetch(float item) => array.from(item(), item).get(1)\n"
                 "observed = fetch(5.0)\n", "5", id="bare-name"),
    pytest.param("method fetch(float self, float item) => array.from(item(), self).get(0)\n"
                 "seven = 7.0\nobserved = seven.fetch(5.0)\n", "2", id="method"),
    # 2 * 10 + 5.
    pytest.param("fetch(float item) => item() * 10 + item\n"
                 "observed = fetch(5.0)\n", "25", id="outside-an-array"),
    # 2 * 10 + 5.
    pytest.param("fetch() =>\n    item = 5.0\n    item() * 10 + item\n"
                 "observed = fetch()\n", "25", id="local"),
    # 2 * 10 + 6 + 1.
    pytest.param("pair() => [6.0, 1.0]\n"
                 "fetch() =>\n    [item, other] = pair()\n    item() * 10 + item + other\n"
                 "observed = fetch()\n", "27", id="tuple"),
    # 2 * 3, and the counter's 0 + 1 + 2.
    pytest.param("total = 0.0\nfor item = 0 to 2\n    total += item() + item\n"
                 "observed = total\n", "9", id="counter"),
])
def test_a_call_names_the_function_and_a_bare_name_the_variable(body: str, expected: str):
    assert _observe("item() => 2.0\n" + body) == expected


@pytest.mark.parametrize("namespace_spelling", (False, True))
def test_direct_terminal_element_callee_no_shadow_controls(
    namespace_spelling: bool,
):
    source = _direct_terminal_element_shadow_source(
        shadow_kind=None,
        namespace_spelling=namespace_spelling,
    )

    cpp = transpile(source)
    assert "std::string read_value_cs0(" in cpp
    assert "double read_value_cs0(" not in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


def test_direct_terminal_expired_block_local_does_not_shadow_element_callee():
    source = r'''//@version=6
strategy("Expired block shadow")
produce() =>
    unused = ta.sma(close, 2)
    "x"
reader() =>
    if close > open
        produce = 1
    array.from(produce()).copy().get(0)
observed = reader()
'''

    cpp = transpile(source)
    assert "std::string reader_cs0(" in cpp
    assert "double reader_cs0(" not in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


def test_direct_terminal_element_call_beside_a_tuple_name_names_the_function():
    source = r'''//@version=6
strategy("Direct terminal tuple shadow")
pair() => [1, 2]
produce() =>
    unused = ta.sma(close, 2)
    "x"
reader() =>
    [produce, other] = pair()
    array.from(produce()).copy().get(0)
observed = reader()
'''
    _assert_element_call_names_the_function(source, "reader")


@pytest.mark.parametrize(
    ("signature", "shadow_declaration", "call"),
    (
        ("blocked()", "    produce = 1\n", "blocked()"),
        ("blocked(float produce)", "", "blocked(1.0)"),
    ),
)
def test_local_identity_element_call_beside_a_namesake_names_the_function(
    signature: str,
    shadow_declaration: str,
    call: str,
):
    producer = '''produce() =>
    unused = ta.sma(close, 2)
    "x"
'''
    reader = f'''{signature} =>
{shadow_declaration}    local_value = array.from(produce()).copy().get(0)
    local_value
'''
    source = (
        "//@version=6\n"
        'strategy("Element callee shadow boundary")\n'
        f"{producer}{reader}"
        f"observed = {call}\n"
    )

    _assert_element_call_names_the_function(source, "blocked")


def test_local_identity_expired_block_local_does_not_shadow_element_callee():
    source = r'''//@version=6
strategy("Expired block alias shadow")
produce() =>
    unused = ta.sma(close, 2)
    "x"
reader() =>
    if close > open
        produce = 1
    local_value = array.from(produce()).copy().get(0)
    local_value
observed = reader()
'''

    cpp = transpile(source)
    assert "std::string reader_cs0(" in cpp
    assert "double reader_cs0(" not in cpp
    assert "std::string local_value =" in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


def test_local_identity_self_named_alias_rhs_uses_global_udf():
    source = '''//@version=6
strategy("Self-named alias RHS")
produce() =>
    unused = ta.sma(close, 2)
    "x"
reader() =>
    produce = array.from(produce()).copy().get(0)
    produce
observed = reader()
'''

    cpp = transpile(source)
    assert "std::string reader_cs0(" in cpp
    assert "double reader_cs0(" not in cpp
    assert "std::string produce =" in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


@pytest.mark.parametrize("namespace_spelling", (False, True))
def test_local_identity_element_call_beside_a_tuple_name_names_the_function(
    namespace_spelling: bool,
):
    producer = '''produce() =>
    unused = ta.sma(close, 2)
    "x"
'''
    initializer = (
        "array.get(array.copy(array.from(produce())), 0)"
        if namespace_spelling
        else "array.from(produce()).copy().get(0)"
    )
    reader = f'''reader() =>
    [produce, other] = pair()
    local_value = {initializer}
    local_value
'''
    source = (
        "//@version=6\n"
        'strategy("Adjacent alias tuple shadow")\n'
        "pair() => [1, 2]\n"
        f"{producer}{reader}"
        "observed = reader()\n"
    )
    _assert_element_call_names_the_function(source, "reader")


@pytest.mark.parametrize("alias_carrier", (False, True))
def test_expired_block_tuple_binding_does_not_shadow_element_callee(
    alias_carrier: bool,
):
    terminal = "array.from(produce()).copy().get(0)"
    return_lines = (
        f"    local_value = {terminal}\n    local_value\n"
        if alias_carrier
        else f"    {terminal}\n"
    )
    source = (
        "//@version=6\n"
        'strategy("Expired block tuple shadow")\n'
        "produce() =>\n"
        "    unused = ta.sma(close, 2)\n"
        '    "x"\n'
        "pair() =>\n"
        "    [1, 2]\n"
        "reader() =>\n"
        "    if close > open\n"
        "        [produce, other] = pair()\n"
        f"{return_lines}"
        "observed = reader()\n"
    )

    cpp = transpile(source)
    assert "std::string reader_cs0(" in cpp
    assert "double reader_cs0(" not in cpp
    assert "produce_cs0()" in cpp
    assert "produce_cs1" not in cpp
    assert cpp.count("pineforge::source::PineFixedSma _ta_sma_1;") == 1
    compile_cpp(cpp)


def test_expired_block_local_is_no_return_value():
    source = r'''//@version=6
strategy("Expired local boundary")
produce() =>
    "x"
blocked() =>
    if close > open
        local_value = array.from(produce()).copy().get(0)
    local_value
observed = blocked()
'''

    # TradingView refuses the expired read after resolving the producer.
    with pytest.raises(CompileError) as caught:
        transpile(source)
    diagnostic, = caught.value.diagnostics
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.code == "PF-E2054"
    assert diagnostic.args == {"name": "local_value"}
    assert diagnostic.message == (
        "Block-local variable 'local_value' is read outside its block."
    )
    assert (
        diagnostic.location.line,
        diagnostic.location.col,
        diagnostic.location.end_col,
    ) == (8, 5, 16)


@pytest.mark.parametrize(
    "preamble_and_initializer",
    (
        '''type Item
    int value
blocked() =>
    local_value = array.from(Item.new(1)).copy().get(0)
''',
        '''blocked() =>
    local_value = array.from(array.from("x")).copy().get(0)
''',
    ),
)
def test_local_identity_reference_boundaries_stay_closed(
    preamble_and_initializer: str,
):
    source = (
        "//@version=6\n"
        'strategy("Reference boundary")\n'
        f"{preamble_and_initializer}"
        "    local_value\n"
        "observed = blocked()\n"
    )

    cpp = transpile(source)
    assert "std::string blocked(" not in cpp
