"""The values the transpile-time input manifest publishes (no native build).

These are the values of existing keys that the checked-settings receipt's
descriptor decides; `tests/test_input_metadata_receipt.py` pins each one
against the compiled receipt, these pin them where no engine is built.
"""

import json
import runpy
from pathlib import Path

import pytest

from pineforge_codegen import transpile_full
from pineforge_codegen.codegen.checked_settings import _numeric_setting_value
from pineforge_codegen.errors import CompileError


ROOT = Path(__file__).resolve().parents[1]
GLUE = runpy.run_path(str(ROOT / "gate" / "glue.py"))["transpile_json"]
NATIVE_SOURCES = ["close", "high", "hl2", "hlc3", "hlcc4", "low", "ohlc4", "open", "volume"]


def _titled(source: str) -> dict:
    inputs = transpile_full(source)["inputs"]
    assert inputs == json.loads(GLUE(source))["inputs"]
    return {entry["title"]: entry for entry in inputs}


def _inputs(body: str) -> dict:
    return _titled(f'//@version=6\nstrategy("t")\n{body}\nplot(close)\n')


def _numeric_fixture() -> dict:
    return _titled((ROOT / "tests" / "fixtures" / "input_metadata_numeric.pine").read_text())


def test_bare_string_default_uses_pine_float_equality():
    # The operands are about 5e-11 apart, inside the absolute equality band.
    rows = _inputs('const string seed = 1.0 == 1.00000000005 ? "A" : "B"\n'
                   'mode = input(seed, "Mode")')
    assert rows["Mode"]["default"] == "A"


@pytest.mark.parametrize("op,expected", [
    ("==", ["A", "A", "A", "B", "B"]),
    ("!=", ["B", "B", "B", "A", "A"]),
    ("<",  ["B", "B", "B", "A", "B"]),
    ("<=", ["A", "A", "A", "A", "B"]),
    (">",  ["B", "B", "B", "B", "A"]),
    (">=", ["A", "A", "A", "B", "A"]),
])
def test_bare_string_default_relations_on_both_sides_of_the_band(op, expected):
    # At -9e-11, +9e-11 and exactly +1e-10 versus zero Pine sees equality.
    # At -1.1e-10 and +1.1e-10 it sees LT and GT respectively.
    values = ("-0.00000000009", "0.00000000009", "0.00000000010",
              "-0.00000000011", "0.00000000011")
    rows = _inputs("\n".join(
        f'const string seed{i} = {lhs} {op} 0.0 ? "A" : "B"\n'
        f'mode{i} = input(defval=seed{i}, title="Mode {i}")'
        for i, lhs in enumerate(values)
    ))
    assert [rows[f"Mode {i}"]["default"] for i in range(len(values))] == expected


def test_bare_string_default_compares_whole_numbers_of_53_bits():
    # Recorded on TradingView: 9007199254740993 is equal to 9007199254740992,
    # the nearest binary64 value, in a comparison of two whole numbers, too.
    rows = _inputs('const string exact = 9007199254740993 == 9007199254740992 ? "A" : "B"\n'
                   'const string mixed = 9007199254740993 == 9007199254740992.0 ? "A" : "B"\n'
                   'const string selected = (true ? 9007199254740993 : 0.0) == '
                   '9007199254740992 ? "A" : "B"\n'
                   'a = input(exact, "Integer")\nb = input(mixed, "Mixed")\n'
                   'c = input(selected, "Selection")')
    assert rows["Integer"]["default"] == "A"
    assert rows["Mixed"]["default"] == "A"
    assert rows["Selection"]["default"] == "A"


def test_every_input_has_a_support_boolean():
    inputs = _inputs('a = input.int(1, "A")\nb = input.bool(true, "B")\n'
                     'c = input.string("x", "C")\nd = input(close, "D")\n')
    assert all(type(entry["supported"]) is bool for entry in inputs.values())


def test_source_inputs_publish_their_series_and_the_native_choices():
    inputs = _inputs('a = input.source(hl2, "A")\nb = input(close, "B")\n')
    assert inputs["A"] == {"title": "A", "type": "source", "default": "hl2",
                           "options": NATIVE_SOURCES, "supported": True}
    # A plain input(<series>) keeps its string type; its default and choices are
    # the source's.
    assert inputs["B"] == {"title": "B", "type": "string", "default": "close",
                           "options": NATIVE_SOURCES, "supported": True}


def test_enum_inputs_publish_their_choices_and_keep_the_member_default():
    inputs = _inputs('enum Side\n    long\n    short\nside = input.enum(Side.short, "Side")\n')
    assert inputs["Side"] == {"title": "Side", "type": "enum", "default": "Side.short",
                              "options": ["Side.long", "Side.short"], "supported": True}


@pytest.mark.parametrize("literal,value", [
    ("alert.freq_all", "all"), ("alert.freq_once_per_bar", "once_per_bar"),
    ("currency.USD", "USD"), ("format.price", "price"),
    ("session.regular", "regular"), ("size.small", "small"),
    ("position.top_right", "top_right"), ("line.style_dashed", "dsh"),
    ("label.style_label_up", "lup"), ("shape.circle", "shape_circle"),
    # The texts of a strategy's settings, as TradingView's refusal names them.
    ("strategy.cash", "cash_per_order"), ("strategy.commission.percent", "percent")])
def test_builtin_string_constants_publish_their_runtime_values(literal, value):
    inputs = _inputs(f'a = input.string({literal}, "A", options=[{literal}, "other"])\n')
    assert inputs["A"]["default"] == value
    assert inputs["A"]["options"] == [value, "other"]
    assert inputs["A"]["supported"] is True


def test_sort_order_is_not_a_string_input_default():
    with pytest.raises(CompileError, match="sort_order"):
        _inputs('a = input.string(order.ascending, "A")\n')


def test_named_string_constants_publish_their_values():
    inputs = _inputs('SD = "abc"\na = input.string(SD, "A")\n'
                     'b = input.string("x", "B", options=["x", SD])\n')
    assert inputs["A"]["default"] == "abc" and inputs["A"]["supported"] is True
    assert inputs["B"]["options"] == ["x", "abc"]


@pytest.mark.parametrize("default,value", [('"a" + "b"', "ab"), ('true ? "x" : "y"', "x")])
def test_a_text_default_is_worked_out_as_it_is_written(default, value):
    inputs = _inputs(f'a = input.string({default}, "A")\n')
    assert inputs["A"]["default"] == value and inputs["A"]["supported"] is True


def test_timeframe_and_session_choices_are_listed():
    inputs = _inputs('a = input.timeframe("D", "A", options=["D", "W"])\n'
                     'b = input.session("0930-1600", "B", options=["0930-1600", "0000-2400"])\n')
    assert inputs["A"]["options"] == ["D", "W"]
    assert inputs["B"]["options"] == ["0930-1600", "0000-2400"]


def test_an_empty_options_list_is_published_for_a_supported_input():
    entry = _inputs('a = input.string("a", "A", options=[])\n')["A"]
    assert entry["supported"] is True and entry["options"] == []


def test_strings_with_escapes_round_trip_through_the_descriptor():
    # The descriptor decodes the C++ literals the codegen writes: pin the escape
    # set (backslash, quote, newline, tab), raw control characters and non-ASCII.
    text = 'a"b\\c\td\ne é 😀 \x01\x7f what??/'
    pine = (text.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t")
            .replace("\n", "\\n"))
    entry = _inputs(f'a = input.string("{pine}", "A", options=["{pine}", "b"])\n')["A"]
    assert entry["default"] == text
    assert entry["options"] == [text, "b"]


def test_plain_signed_input_is_typed_by_its_literal():
    # input(-5) used to be {"type": "string", "default": None}: the unary minus
    # hid the literal. The receipt reads a signed plain input through its
    # double getter (kind "float"); the manifest types it as its literal is.
    inputs = _inputs('a = input(-5, "A")\nb = input(-2.5, "B")\nc = input(+3, "C")\n'
                     'd = input(5, "D")\ne = input(2.5, "E")\n')
    assert inputs["A"] == {"title": "A", "type": "int", "default": -5, "supported": True}
    assert inputs["B"] == {"title": "B", "type": "float", "default": -2.5, "supported": True}
    assert inputs["C"] == {"title": "C", "type": "int", "default": 3, "supported": True}
    assert inputs["D"] == {"title": "D", "type": "int", "default": 5, "supported": True}
    assert inputs["E"] == {"title": "E", "type": "float", "default": 2.5, "supported": True}


def test_signed_defaults_of_typed_inputs_are_numbers():
    inputs = _inputs('a = input.float(-2.5, "A")\nb = input.int(-100, "B")\n')
    assert inputs["A"]["default"] == -2.5 and inputs["B"]["default"] == -100


def test_numeric_literals_the_receipt_holds_are_published():
    inputs = _numeric_fixture()
    assert inputs["Dropdown int"]["options"] == [1, 5, 10]
    assert inputs["Dropdown float"]["options"] == [-1.5, 0.5, 2.0]
    assert inputs["Dropdown constant"]["options"] == [14, 5]
    assert inputs["Signed int"] == {"title": "Signed int", "type": "int", "default": -5,
                                    "min": -10, "max": -1, "step": 1, "supported": True}
    assert inputs["Signed float"]["min"] == -5.0
    assert inputs["Float constant"] == {"title": "Float constant", "type": "float",
                                        "default": 0.5, "min": -0.5, "max": 0.5,
                                        "supported": True}
    assert inputs["Int constant"] == {"title": "Int constant", "type": "int", "default": 14,
                                      "min": 1, "supported": True}
    assert inputs["Folded time"]["default"] == 1704153600000
    assert inputs["Price"]["default"] == 100.5


def test_values_the_receipt_computes_at_run_time_keep_the_previous_manifest():
    inputs = _numeric_fixture()
    assert inputs["Negated bool"] == {"title": "Negated bool", "type": "bool",
                                      "default": None, "supported": True}
    assert inputs["Expression default"]["default"] is None
    assert "options" not in inputs["Expression option"]
    assert "options" not in _inputs('p = input.float(math.pi, "P", options=[math.pi, math.e])')["P"]
    assert "options" not in _inputs('p = input.float(1.0, "P", options=[math.pi, 1.0])')["P"]
    assert inputs["Expression option"]["default"] == 5
    assert "min" not in inputs["Expression bound"] and "max" not in inputs["Expression bound"]
    assert inputs["Time from parts"]["default"] is None
    assert inputs["Plain constant"] == {"title": "Plain constant", "type": "string",
                                        "default": None, "supported": True}


def test_positional_float_manifest_publishes_only_literal_lists():
    rows = _inputs('p = input.float(1.0, "Mixed", [math.pi, 1.0])\n'
                   'r = input.float(math.pi, "Members", [math.pi, math.e])\n'
                   'q = input.float(1.0, "Literals", [2.0, 1.0])')
    assert "options" not in rows["Mixed"]
    assert "options" not in rows["Members"]
    assert rows["Literals"]["options"] == [2.0, 1.0]


def test_color_default_uses_the_native_setters_packed_integer():
    # #231 closes the old Pine-spelling/string exception: a host must be able
    # to submit the published default to the checked native input setter.
    assert _numeric_fixture()["Tint"] == {
        "title": "Tint", "type": "color", "default": 0xFFF23645, "supported": True,
    }


@pytest.mark.parametrize("text,value", [
    ("5", 5), ("(-5)", -5), ("(+1.5)", 1.5), ("2.0", 2.0), ("1e3", 1000.0),
    ("1704153600000LL", 1704153600000), ("0.25f", 0.25), ("((-2))", -2),
    ("true", True), ("false", False)])
def test_numeric_literals_decode(text, value):
    decoded = _numeric_setting_value(text)
    assert decoded == value and type(decoded) is type(value)


@pytest.mark.parametrize("text", [
    "", "!(true)", "(14 * 2)", "(1) + (2)", "pine_color::red", "std::pow(2, 3)",
    "std::numeric_limits<double>::quiet_NaN()", "na<double>()", "0x10", "1 2", "--5"])
def test_expressions_do_not_decode(text):
    assert _numeric_setting_value(text) is None
