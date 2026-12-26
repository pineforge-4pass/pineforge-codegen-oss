"""Type evidence retained by the analyzer after a callable's scope closes."""

from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.analyzer.value_bindings import ValueBindings
from pineforge_codegen.ast_nodes import FuncDef
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import PineType, TypeSpec


def _program(body):
    source = '//@version=6\nstrategy("Types")\n' + body
    return Parser(Lexer(source).tokenize(), source=source).parse()


def test_terminal_array_read_keeps_numeric_promotion_after_refresh():
    analyzer = Analyzer(_program(
        "readValue() => array.from(1, 2.5).get(1)\n"
        "plot(readValue())\n"
    ))
    analyzer.analyze()
    assert analyzer._func_return_types["readValue"] == PineType.FLOAT
    assert analyzer._func_return_type_specs["readValue"] == TypeSpec.primitive("float")


def _bound_terminals(body):
    program = _program(body)
    analyzer = Analyzer(program)
    analyzer._value_bindings = ValueBindings(program, "<input>")
    analyzer._value_bindings.resolve()
    functions = [node for node in program.body if isinstance(node, FuncDef)]
    return analyzer, [analyzer._direct_terminal_return_expr(f) for f in functions]


def test_color_method_does_not_supply_constructor_evidence():
    # Recorded on TradingView: beside a parameter named like a namespace the
    # function of the namespace is still meant.
    analyzer, (builtin, beside, method) = _bound_terminals(
        "paint() => color.rgb(1, 2, 3)\n"
        "readValue(Palette color) => color.rgb(1, 2, 3)\n"
        "readOther(Palette mixer) => mixer.rgb(1, 2, 3)\n"
    )
    assert analyzer._is_color_constructor(builtin)
    assert analyzer._is_color_constructor(beside)
    assert not analyzer._is_color_constructor(method)


def test_unresolved_method_does_not_borrow_a_function_return():
    analyzer, (direct, method) = _bound_terminals(
        "readText() => caption()\n"
        "readField(owner) => owner.caption()\n"
    )
    text = TypeSpec.primitive("string")
    analyzer._func_return_type_specs["caption"] = text
    assert analyzer._type_spec_from_expr(direct) == text
    assert analyzer._type_spec_from_expr(method) is None


def test_map_parameter_supplies_the_implicit_receiver():
    analyzer, (direct, method) = _bound_terminals(
        "lookup(values) => map.get(values, 1)\n"
        "lookupField(map) => map.get(1)\n"
    )
    mapping = TypeSpec.map(TypeSpec.primitive("int"), TypeSpec.primitive("string"))
    assert analyzer._terminal_map_call_return(direct, {"values": mapping}) == (
        PineType.STRING, None,
    )
    assert analyzer._terminal_map_call_return(method, {"map": mapping}) == (
        PineType.STRING, None,
    )


def test_map_loop_keeps_the_integer_key_type_and_width():
    program = _program(
        "lastKey(map<int, float> pairs) =>\n"
        "    int result = na\n"
        "    for [key, value] in pairs\n"
        "        result := key\n"
        "    result\n"
        "plot(lastKey(map.new<int, float>()))\n"
    )
    context = Analyzer(program).analyze()
    function = next(node for node in program.body if isinstance(node, FuncDef))
    key = function.body[1].body[0].value
    # The first map parameter is the key. Pine integers use all 64 bits here.
    assert context.callable_name_types[id(key)] == (PineType.INT, TypeSpec.primitive("int64"))


def test_enum_ordinal_requires_an_unshadowed_enum():
    analyzer, (constant, field) = _bound_terminals(
        "enum Mode\n"
        "    slow\n"
        "    fast\n"
        "defaultMode() => Mode.fast\n"
        "readMode(Settings Mode) => Mode.fast\n"
    )
    analyzer._enum_defs["Mode"] = ["slow", "fast"]
    assert analyzer._extract_literal_value(constant) == 1
    assert analyzer._extract_literal_value(field) is None


def test_member_of_a_call_has_no_literal_default():
    analyzer, (constant, field) = _bound_terminals(
        "commission() => strategy.commission.percent\n"
        "readRate() => settings().percent\n"
    )
    assert analyzer._extract_literal_value(constant) == "strategy.commission.percent"
    assert analyzer._extract_literal_value(field) is None
