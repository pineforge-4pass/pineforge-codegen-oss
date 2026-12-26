"""One table says what a built-in call takes.

``signatures.py`` holds the arguments of each built-in in their order, which of
them are needed, how fixed a value must be and the range of a number. The first
test compares that table with TradingView's names and places
(``fixtures/pine_v6_places.txt``).
The others are made from the table by loops: each function once for each kind of
mistake. The sentences they look for are the ones TradingView shows for such a
call.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import signatures as sigs, transpile, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen.tables import TIME_FIELD_EXPRS
from pineforge_codegen.errors import CompileError, Level, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.symbols import PineType


# -- The table and TradingView's names and places ----------------------------

# Where the table is not TradingView's, and why.
_DIFFERENT = {
    "ta.tr": "ta.tr() is read like the variable ta.tr",
    "request.quandl": "not recorded: its places are those of the reference",
}


def _recorded_lines():
    """Each line of the list: the function and its arguments as they are written."""
    text = (Path(__file__).parent / "fixtures" / "pine_v6_places.txt").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.startswith("#"):
            name, _, arguments = line.rstrip(")").partition("(")
            yield name, [argument for argument in arguments.split(", ") if argument]


def _recorded_forms() -> dict[str, list]:
    """Each function's forms: its arguments in order as (name, may be left out)."""
    forms: dict[str, list] = {}
    for name, arguments in _recorded_lines():
        forms.setdefault(name, []).append([
            (argument.rpartition(" ")[2].rstrip("?"), argument.endswith("?"))
            for argument in arguments
        ])
    return forms


def test_every_builtin_has_an_effect():
    from pineforge_codegen.codegen.tables import BUILTIN_EFFECTS, CallEffect

    # Each form names a built-in in Pine's reference, including the casts.
    for name, _ in _recorded_lines():
        assert isinstance(BUILTIN_EFFECTS.get(name), CallEffect), name


def test_only_orders_risk_rules_and_runtime_error_can_stop_a_missing_read():
    from pineforge_codegen.codegen.tables import BUILTIN_EFFECTS, CallEffect

    # Pine's order commands, all its risk rules and its explicit error command.
    # Trade accessors, currency conversions and sizing calculations return values.
    assert {name for name, effect in BUILTIN_EFFECTS.items() if effect is CallEffect.STOP} == {
        "strategy.entry", "strategy.order", "strategy.exit", "strategy.close",
        "strategy.close_all", "strategy.cancel", "strategy.cancel_all",
        "runtime.error",
        *(name for name, _ in _recorded_lines() if name.startswith("strategy.risk.")),
    }


def _table_records() -> dict[str, sigs.IntrinsicFunc]:
    registries = (*sigs.FUNCTION_REGISTRIES, sigs.TRADE_ACCESSOR_FUNCTIONS)
    records = [record for registry in registries for record in registry.values()]
    records += [sigs.STRATEGY_DECLARATION, sigs.SECURITY_LOWER_TF, sigs.MATRIX_NEW,
                *sigs.UNSERVED_REQUESTS.values(), *sigs.DISPLAY_FUNCTIONS.values()]
    return {record.name: record for record in records}


def _written_by_place(forms) -> set[tuple[str, ...]]:
    """What stands at the places of each call that names nothing: the first
    arguments of a form, at least up to its last needed one."""
    calls = set()
    for form in forms:
        needed = max((place for place, (_, left_out) in enumerate(form, start=1)
                      if not left_out), default=0)
        names = tuple(name for name, _ in form)
        calls |= {names[:count] for count in range(needed, len(names) + 1)}
    return calls


def test_the_table_has_tradingviews_places():
    recorded = _recorded_forms()
    records = _table_records()
    different = set()
    for name, record in records.items():
        if record.variadic or record.open_ended:
            # No name stands for the further values, so the names are our own.
            assert any(form[-1][0] == "..." for form in recorded[name]), name
            continue
        ours = [[(parameter.name, parameter.default is not None)
                 for parameter in signature.params] for signature in record.signatures]
        if _written_by_place(ours) != _written_by_place(recorded.get(name, [])):
            different.add(name)
    # The methods of an array have their names in a list of their own.
    for method, names in sigs.ARRAY_METHOD_PARAMETERS.items():
        form, = recorded[f"array.{method}"]
        if names != tuple(name for name, _ in form):
            different.add(f"array.{method}")
    # expectation corrected: the two above alone -> the eight parts of a time, too, because
    # hour(timezone = "UTC") reads the bar's own time again, as up to 1.16.0 (signatures.py).
    assert different == {*_DIFFERENT, *TIME_FIELD_EXPRS}
    # No function of these namespaces is missing from the table, and no bare one
    # but the casts to a kind of drawing.
    # expectation corrected: [] -> these casts, because the functions that only show
    # something and those without a namespace are asked about, too.
    namespaces = ("box", "chart", "color", "input", "label", "line", "linefill", "log", "map",
                  "math", "polyline", "runtime", "str", "strategy", "syminfo", "ta", "table",
                  "timeframe")
    assert [name for name in recorded if name not in records
            and ("." not in name or name.partition(".")[0] in namespaces)
            ] == ["box", "color", "label", "line", "linefill", "table"]


def test_the_table_says_how_fixed_tradingview_wants_a_value():
    """TradingView: 'An argument of "series int" type was used but a "simple
    int" is expected.'"""
    recorded: dict[str, dict[str, str]] = {}
    for name, arguments in _recorded_lines():
        for argument in arguments:
            word, _, parameter = argument.rpartition(" ")
            recorded.setdefault(name, {})[parameter.rstrip("?")] = word or "series"
    for record in (*sigs.TA_FUNCTIONS.values(), *sigs.MATH_FUNCTIONS.values()):
        if not record.variadic:  # No name stands for the further values.
            assert {parameter.name: parameter.qualifier
                    for signature in record.signatures
                    for parameter in signature.params} == recorded[record.name], record.name


# -- Every function once for each kind of mistake ----------------------------

_RECORDS = {
    record.name: record for record in (
        *sigs.STRATEGY_FUNCTIONS.values(), *sigs.STRATEGY_RISK_FUNCTIONS.values(),
        *sigs.TRADE_ACCESSOR_FUNCTIONS.values(),
        *sigs.MATH_FUNCTIONS.values(), *sigs.STR_FUNCTIONS.values(),
        *sigs.INPUT_FUNCTIONS.values(), *sigs.SYMINFO_FUNCTIONS.values(),
        *sigs.BUILTIN_FUNCTIONS.values(),
        sigs.REQUEST_VALUE_FUNCTIONS["security"], sigs.SECURITY_LOWER_TF,
    ) if record.name not in _DIFFERENT and not record.variadic
}
# The functions that only show something, too. The table has no kinds for their
# values, so they are asked for the three mistakes alone.
_ASKED = {**_RECORDS, **sigs.DISPLAY_FUNCTIONS}
# The calls that the generator binds itself, for a caller that skips the
# support check.
_BOUND_TWICE = {
    *(record.name for record in (
        *sigs.STRATEGY_FUNCTIONS.values(), *sigs.STRATEGY_RISK_FUNCTIONS.values())),
    "timestamp", "runtime.error", *TIME_FIELD_EXPRS,
}
# A value for each argument, by its name or by its kind.
_VALUES = {
    "direction": "strategy.long", "value": "1.0", "type": "strategy.cash", "contracts": "5",
    "symbol": "syminfo.tickerid", "timeframe": '"60"', "dateString": '"2020-01-02 08:30"',
}
_KINDS = {PineType.FLOAT: "close", PineType.INT: "3", PineType.BOOL: "true",
          PineType.STRING: '"a"', PineType.UNKNOWN: "1"}
_DEFAULTS = {"input.float": "1.5", "input.price": "1.5", "input.color": "color.red",
             "input.timeframe": '"60"', "input.session": '"0930-1600"',
             "input.enum": "Side.up"}


def _needed_parameters(record) -> list[sigs.Param]:
    """What a call can't do without: the needed arguments of the shortest form."""
    return min(([parameter for parameter in signature.params if parameter.default is None]
                for signature in record.signatures), key=len)


def _value(parameter) -> str:
    """A value for the argument, one for the whole run where it wants that."""
    fixed = parameter.qualifier not in (None, "series")
    number = "1.5" if fixed and parameter.pine_type is PineType.FLOAT else None
    return _VALUES.get(parameter.name) or number or _KINDS[parameter.pine_type]


def _needed(record) -> dict[str, str]:
    arguments = {parameter.name: _value(parameter) for parameter in _needed_parameters(record)}
    if record.name in _DEFAULTS:
        arguments["defval"] = _DEFAULTS[record.name]
    if record.name == "strategy.risk.allow_entry_in":
        arguments["value"] = "strategy.direction.long"
    if record.name == "strategy.exit":
        arguments["profit"] = "10"  # An exit needs one of its prices.
    if record.name in TIME_FIELD_EXPRS:
        arguments["time"] = "3"  # Left out, it is the bar's own.
    return arguments


def _by_name(arguments: dict[str, str]) -> str:
    # ``var`` is a word of the language and can't stand before an equals sign.
    return ", ".join(value if name == "var" else f"{name} = {value}"
                     for name, value in arguments.items())


def _line(record, arguments: str, name: str = "x") -> str:
    """The call as a statement, or in a declaration where it gives a value."""
    call = f"{record.name}({arguments})"
    if record.primary.returns_tuple:
        name = "[" + ", ".join(f"{name}{i}" for i in range(record.primary.tuple_count)) + "]"
    return call if record.primary.return_type is PineType.VOID else f"{name} = {call}"


_CALL_LINE = 7


def _script(line: str, settings: str = "") -> str:
    """A script with this line as its line 7."""
    return (f'//@version=6\nstrategy("One table"{settings})\n'
            f"enum Side\n    up\n    down\n    flat\n{line}\n")


def _refusal(source: str, line: int, check_support: bool = True):
    with pytest.raises(CompileError) as refused:
        transpile(source, check_support=check_support)
    diagnostic, = (each for each in refused.value.diagnostics if each.level is Level.ERROR)
    assert diagnostic.location.line == line
    return diagnostic


def _refusals(record, arguments: str):
    """The refusal of one call, by the support check and by the generator."""
    source = _script(_line(record, arguments))
    yield _refusal(source, _CALL_LINE)
    if record.name in _BOUND_TWICE:
        yield _refusal(source, _CALL_LINE, check_support=False)


def _one_form(record) -> bool:
    """TradingView's sentence stands in ours where the function has one form."""
    return len({tuple(p.name for p in signature.params) for signature in record.signatures}) == 1


def test_a_call_with_the_arguments_it_needs_converts():
    transpile(_script("\n".join(
        _line(record, _by_name(_needed(record)), f"v{number}")
        for number, record in enumerate(_RECORDS.values()))))


@pytest.mark.parametrize("name", [
    name for name, record in _RECORDS.items()
    if _needed(record) and name != "strategy.exit"  # Its price stands at the fifth place.
])
def test_an_argument_means_the_same_by_place_and_by_name(name):
    record = _RECORDS[name]
    arguments = _needed(record)
    by_place = ", ".join(arguments.values())
    assert (transpile(_script(_line(record, _by_name(arguments))))
            == transpile(_script(_line(record, by_place))))


@pytest.mark.parametrize("name, choices", [
    ("input.timeframe", '["60", "240"]'),
    ("input.session", '["0930-1600", "1600-2000"]'),
    ("input.enum", "[Side.up, Side.down]"),
])
def test_the_third_place_of_an_input_holds_its_choices(name, choices):
    by_place, by_name = (
        transpile_full(_script(f'x = {name}({_DEFAULTS[name]}, "Choice", {written})'))["inputs"]
        for written in (choices, f"options = {choices}"))
    assert by_place == by_name
    assert len(by_place[0]["options"]) == 2


@pytest.mark.parametrize("call", [
    'input.int(1, options = "a")',
    'input.float(1.0, "Size", options = 2.0)',
    'input.string("a", "Side", options = "a")',
])
def test_the_choices_of_an_input_are_a_list(call):
    diagnostic = _refusal(_script(f"x = {call}"), _CALL_LINE)
    assert diagnostic.code == "PF-E2095" and "'options'" in diagnostic.message


@pytest.mark.parametrize("name", ["input.int", "input.float"])
@pytest.mark.parametrize("limit", ["minval", "maxval", "step"])
def test_an_input_has_a_range_or_choices_and_not_both(name, limit):
    """TradingView: 'The "input.int" function does not have an argument with the
    name "options"', where the call gives a range too."""
    diagnostic = _refusal(_script(f"x = {name}(5, {limit} = 1, options = [1, 5])"), _CALL_LINE)
    assert diagnostic.code == "PF-E1088"
    assert f"{name} has no parameter 'options'" in diagnostic.message


@pytest.mark.parametrize("name, missing", [
    pytest.param(name, parameter.name, id=f"{name}-{parameter.name}")
    for name, record in _ASKED.items() for parameter in _needed_parameters(record)
])
def test_a_needed_argument_is_missing(name, missing):
    record = _ASKED[name]
    arguments = {key: value for key, value in _needed(record).items() if key != missing}
    for diagnostic in _refusals(record, _by_name(arguments)):
        assert diagnostic.code == "PF-E1088"
        assert f"{name} is missing its argument '{missing}'" in diagnostic.message
        if _one_form(record):
            assert (f'No value assigned to the "{missing}" parameter in {name}()'
                    in diagnostic.message)


@pytest.mark.parametrize("name", ["math.avg", "math.max", "math.min"])
def test_one_number_is_too_few_for_a_function_of_many(name):
    diagnostic = _refusal(_script(f"x = {name}(1)"), _CALL_LINE)
    assert diagnostic.code == "PF-E1088"
    assert "Wrong number of args: 1" in diagnostic.message


@pytest.mark.parametrize("name", [
    name for name, record in _ASKED.items() if not record.open_ended])
def test_an_argument_too_many(name):
    record = _ASKED[name]
    places = len(record.param_names)
    for diagnostic in _refusals(record, ", ".join(["1"] * (places + 1))):
        assert diagnostic.code == "PF-E1088"
        assert f"{name} takes at most {places} arguments, got {places + 1}" in diagnostic.message
        if _one_form(record):
            assert (f'Too many arguments passed into the "{name}()" function call'
                    in diagnostic.message)


@pytest.mark.parametrize("name", _ASKED)
def test_a_name_that_the_function_does_not_have(name):
    """TradingView: 'The "..." function does not have an argument with the name "nonsense"'."""
    record = _ASKED[name]
    for diagnostic in _refusals(record, _by_name({**_needed(record), "nonsense": "1"})):
        assert diagnostic.code in ("PF-E1088", "PF-E2027", "PF-E5090")
        assert name in diagnostic.message and "'nonsense'" in diagnostic.message


def test_the_functions_that_only_show_something_take_all_their_arguments():
    """Every form of a plot, a fill, an alert and a message, each value at its place."""
    transpile(_script('''upper = plot(high, "High", color.red, 2, plot.style_line, false, 0.0, 0, false, true, 100, display.all, format.price, 2, false, plot.linestyle_solid)
lower = plot(low)
fill(upper, lower)
fill(upper, lower, color.new(color.red, 80), "Between", true, 100, false, display.all)
fill(upper, lower, 2.0, 1.0, color.red, color.blue, "Shade", display.all, true, true)
top = hline(70, "Top", color.gray, hline.style_dashed, 1, true, display.all)
bottom = hline(30)
fill(top, bottom, color.new(color.gray, 90), "Band", true, false, display.all)
fill(hline1 = top, hline2 = bottom, color = color.red, fillgaps = true)
barcolor(color.red, 0, true, 100, "Bars", display.all)
bgcolor(color.new(color.red, 90), 0, true, 100, "Back", display.all, false)
plotshape(close > open, "Up", shape.triangleup, location.belowbar, color.green, 0, "up", color.white, true, size.small, 100, display.all, format.price, 2, false)
plotchar(close > open, "Char", "a", location.top, color.green, 0, "up", color.white, true, size.small, 100, display.all, format.price, 2, false)
plotarrow(close - open, "Arrow", color.green, color.red, 0, 5, 100, true, 100, display.all, format.price, 2, false)
plotbar(open, high, low, close, "Bar", color.green, true, 100, display.all, format.price, 2, false)
plotcandle(open, high, low, close, "Candle", color.green, color.gray, true, 100, color.black, display.all, format.price, 2, false)
alert("message", alert.freq_once_per_bar)
alertcondition(close > open, "Title", "message")
log.info("plain")
log.warning("{0} and {1}", close, open)
log.error(message = "plain")'''))


# -- How fixed the value of an argument must be ------------------------------

_FIXED = [
    pytest.param(record, parameter, id=f"{record.name}-{parameter.name}")
    for record in (*_RECORDS.values(), *sigs.TA_FUNCTIONS.values())
    for parameter in record.primary.params
    if parameter.qualifier not in (None, "series")
]
# For each kind, a value that changes from bar to bar and one that an input gives.
_CHANGING = {PineType.FLOAT: "close", PineType.INT: "bar_index",
             PineType.BOOL: "close > open", PineType.STRING: 'close > open ? "a" : "b"'}
_GIVEN = {PineType.FLOAT: "input.float(5.0)", PineType.INT: "input.int(5)",
          PineType.BOOL: "input.bool(true)", PineType.STRING: 'input.string("a")'}


def _with_argument(record, parameter, value: str) -> str:
    return _script(_line(record, _by_name({**_needed(record), parameter.name: value})))


@pytest.mark.parametrize("record, parameter", _FIXED)
def test_a_value_of_each_bar_is_refused_where_a_fixed_one_is_wanted(record, parameter):
    """TradingView: 'An argument of "series float" type was used but a "simple
    float" is expected.'"""
    changing = _CHANGING[parameter.pine_type]
    source = _with_argument(record, parameter, changing)
    diagnostic = _refusal(source, _CALL_LINE)
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.hint is None
    assert diagnostic.message == (
        f"Cannot call '{record.name}' with a series argument for {parameter.qualifier} "
        f"parameter '{parameter.name}'.")
    line = source.splitlines()[_CALL_LINE - 1]
    prefix = f"{parameter.name} = "
    assert diagnostic.location.col == line.index(prefix + changing) + len(prefix) + 1


@pytest.mark.parametrize("record, parameter", _FIXED)
def test_an_input_is_taken_where_a_fixed_value_is_wanted(record, parameter):
    transpile(_with_argument(record, parameter, _GIVEN[parameter.pine_type]))


@pytest.mark.parametrize("function", [
    "ta.percentile_nearest_rank", "ta.percentile_linear_interpolation",
])
def test_a_bar_cannot_choose_between_two_fixed_percentages(function):
    # TradingView takes a changing window, but the percentage must be simple.
    prefix = f"x = {function}(close, 20, "
    diagnostic = _refusal(_script(prefix + "close > open ? 25 : 75)"), _CALL_LINE)
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.message == (
        f"Cannot call '{function}' with a series argument for simple parameter 'percentage'.")
    assert diagnostic.location.col == len(prefix) + 1


def test_a_field_with_a_literal_default_is_still_a_series_multiplier():
    # TradingView treats a field as series even when its default never changes.
    prefix = "[middle, upper, lower] = ta.bb(close, 20, "
    source = _script("type Settings\n    float mult = 1.5\nsettings = Settings.new()\n"
                     + prefix + "settings.mult)")
    diagnostic = _refusal(source, _CALL_LINE + 3)
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.message == (
        "Cannot call 'ta.bb' with a series argument for simple parameter 'mult'.")
    assert diagnostic.location.col == len(prefix) + 1


def test_a_requested_tuple_gives_its_length_the_series_qualifier():
    # TradingView gives both parts of the requested tuple the same qualifier.
    source = _script('[length, price] = request.security(syminfo.tickerid, "D", [5, close])\n'
                     "x = ta.ema(price, length)")
    diagnostic = _refusal(source, _CALL_LINE + 1)
    assert diagnostic.code == "PF-E2080"
    assert diagnostic.location.col == len("x = ta.ema(price, ") + 1


# Each of these stands as the length of ta.ema below.
_LENGTHS = '''//@version=6
strategy("One table")
type Settings
    int length = 5
int given = input.int(5)
bool yes = input.bool(true)
float part = input.float(5.4)
five() => 5
hand(n) => n
count() =>
    var int bars = 0
    bars += 1
    bars
lengthOf(Settings x) => x.length
fresh = Settings.new()
var kept = Settings.new(5)
filled = Settings.new(given)
lengths = array.from(5, 6)
grid = matrix.new<int>(2, 2, 5)
named = map.new<string, int>()
plain = 5
again = 5
again := 6
var once = 5
var twice = 5
twice := 6
int underInput = 5
if yes
    underInput := 6
int underBar = 5
if close > open
    underBar := 6
byInput = if yes
    5
else
    6
byBar = if close > open
    5
else
    6
'''


def _with_length(length: str) -> str:
    return f"{_LENGTHS}x = ta.ema(close, {length})\n"


@pytest.mark.parametrize("length", [
    "fresh.length", "kept.length", "filled.length", "lengthOf(fresh)",
    "lengths.get(0)", "array.get(lengths, 0)", "lengths.first()", "lengths.size()",
    "lengths.max()", 'named.get("a")', "grid.get(0, 0)", "grid.rows()",
    'request.security(syminfo.tickerid, "D", given)',
    'request.security(syminfo.tickerid, "D", timeframe.multiplier)',
    "underBar", "byBar", "hand(bar_index)", "close > open ? 5 : 5", "true ? 5 : bar_index",
    "barstate.isfirst ? 5 : 5", "plain[1]", "given[1]", "bar_index", "last_bar_index",
    "math.round(close)", "nz(bar_index)",
])
def test_a_length_that_tradingview_calls_changing_is_refused(length):
    source = _with_length(length)
    diagnostic = _refusal(source, source.count("\n"))
    assert diagnostic.code == "PF-E2080"
    assert "'ta.ema' with a series argument for simple parameter 'length'" in diagnostic.message
    assert diagnostic.location.col == len("x = ta.ema(close, ") + 1


@pytest.mark.parametrize("length", [
    "plain", "again", "once", "twice", "underInput", "byInput", "five()", "hand(5)",
    "hand(given)", "hand(timeframe.multiplier)", "count()", "given", "yes ? 5 : 6",
    "timeframe.isdaily ? 5 : 6", 'syminfo.type == "stock" ? 5 : 6', "timeframe.multiplier",
    "timeframe.in_seconds() / 60", "math.max(timeframe.multiplier, 5)",
    "nz(timeframe.multiplier)", "syminfo.minmove", "str.length(syminfo.ticker)",
    'int(str.tonumber("5"))', "nz(5)", "int(5.4)", "math.round(5.4)", "int(math.sqrt(16))",
    "int(part)", "math.round(part * 2)", "4 / 2", "5 / 2",
    # Scripts that TradingView runs have lengths like these.
    "given / 2", "given * 2 - 1", "math.max(5, given)", "nz(given)",
])
def test_a_length_that_tradingview_takes_is_not_called_changing(length):
    """The analysis alone. Whether the generator can write such a length is
    another question."""
    source = _with_length(length)
    Analyzer(Parser(Lexer(source).tokenize(), source=source).parse()).analyze()


@pytest.mark.parametrize("timeframe", ['"D"', "timeframe.period"])
def test_a_request_for_a_written_number_is_a_fixed_length(timeframe):
    transpile(_with_length(f"request.security(syminfo.tickerid, {timeframe}, 5)"))


# -- The kind of a value ------------------------------------------------------

# A known qualifier alone doesn't tell us which kinds TradingView refuses.
_KNOWN_KINDS = [
    pytest.param(record, parameter, id=f"{record.name}-{parameter.name}")
    for record in _RECORDS.values() for parameter in record.primary.params
    if parameter.kind_known
]
# For each kind, a value of another one and what that value is.
_OTHER_KIND = {PineType.FLOAT: ('"a"', "string"), PineType.INT: ("1.5", "float"),
               PineType.BOOL: ('"a"', "string"), PineType.STRING: ("1", "int")}


@pytest.mark.parametrize("record, parameter", _KNOWN_KINDS)
def test_a_value_of_another_kind_is_refused(record, parameter):
    """TradingView: 'An argument of "literal float" type was used but a "const
    int" is expected.'"""
    value, given = _OTHER_KIND[parameter.pine_type]
    source = _with_argument(record, parameter, value)
    diagnostic = _refusal(source, _CALL_LINE)
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.args == {
        "function_name": record.name, "name": parameter.name, "argument_type": given,
        "parameter_type": str(parameter.type_spec or parameter.pine_type.value)}
    line = source.splitlines()[_CALL_LINE - 1]
    prefix = f"{parameter.name} = "
    assert diagnostic.location.col == line.index(prefix + value) + len(prefix) + 1


@pytest.mark.parametrize("side", [
    "strategy.short", "side", "input.bool(true) ? strategy.long : strategy.short"])
def test_the_direction_of_an_order_is_no_text(side):
    """TradingView: 'An argument of "const strategy_direction" type was used but
    a "simple string" is expected.'"""
    diagnostic = _refusal(
        _script(f"side = strategy.short\nstrategy.risk.allow_entry_in({side})"), _CALL_LINE + 1)
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.args["argument_type"] == "const strategy_direction"


@pytest.mark.parametrize("call", [
    "strategy.risk.allow_entry_in(one())", "strategy.risk.max_drawdown(10, one())",
    'strategy.entry("L", strategy.long, oca_type = one())',
])
def test_a_number_out_of_a_function_is_no_text(call):
    diagnostic = _refusal(_script(f"one() => 1\n{call}"), _CALL_LINE + 1)
    assert diagnostic.code == "PF-E2095"
    assert (diagnostic.args["argument_type"], diagnostic.args["parameter_type"]) == ("int", "string")
    assert diagnostic.location.col == call.index("one()") + 1


@pytest.mark.parametrize("number", [
    "close > open ? 0 : na",      # na has no kind of its own
    "7 / 2", "half", "held.first / 2", "bar_index / math.max(1, held.first)",
    "strategy.closedtrades - 1", "int(close)", "math.round(close)", "nz(half)",
])
def test_what_the_compiler_takes_for_a_whole_number_is_taken(number):
    """TradingView takes 6 / 2 where it wants a whole number."""
    transpile(_script("type Held\n    int first = 1\nheld = Held.new()\nhalf = bar_index / 2\n"
                      f"x = strategy.closedtrades.profit({number})"))


def test_from_seconds_uses_the_declared_kind_of_a_field_in_a_quotient():
    # TradingView takes half an int field as an int, but a float field makes a float.
    fields = "type Held\n    int seconds = 61\n    float duration = 61.0\nheld = Held.new()\n"
    transpile(_script(fields + "x = timeframe.from_seconds(held.seconds / 2)"))
    diagnostic = _refusal(
        _script(fields + "x = timeframe.from_seconds(held.duration / 2)"), _CALL_LINE + 4)
    assert diagnostic.code == "PF-E2095"
    assert diagnostic.args["argument_type"] == "float"


# -- The numbers a setting or an argument takes ------------------------------

_RANGES = [
    pytest.param(record, parameter, id=f"{record.name}-{parameter.name}")
    for record in (sigs.STRATEGY_DECLARATION, *_RECORDS.values())
    for parameter in record.primary.params if parameter.number_range is not None
]


def _with_number(record, parameter, value) -> tuple[str, int]:
    """A script that gives the parameter this number, and the line it stands on."""
    if record is sigs.STRATEGY_DECLARATION:
        return _script("plot(close)", f", {parameter.name} = {value}"), 2
    arguments = {**_needed(record), parameter.name: str(value)}
    return _script(_line(record, _by_name(arguments))), _CALL_LINE


@pytest.mark.parametrize("record, parameter", _RANGES)
def test_a_number_outside_its_range_is_refused(record, parameter):
    allowed = parameter.number_range
    outside = [allowed.minimum - 1] + ([] if allowed.maximum is None else [allowed.maximum + 1])
    theirs = (f'cannot have a negative "{parameter.name}" value' if allowed.maximum is None
              else f"It must be between {allowed.minimum} and {allowed.maximum}")
    for value in outside:
        source, line = _with_number(record, parameter, value)
        diagnostic = _refusal(source, line)
        assert diagnostic.code == (allowed.code or "PF-E1088"), value
        if allowed.code is None:
            assert theirs in diagnostic.message, value


@pytest.mark.parametrize("record, parameter", _RANGES)
def test_the_ends_of_a_range_are_taken(record, parameter):
    allowed = parameter.number_range
    for value in (allowed.minimum, allowed.maximum):
        if value is not None:
            transpile(_with_number(record, parameter, value)[0])


@pytest.mark.parametrize("setting", [
    parameter.name for parameter in sigs.STRATEGY_DECLARATION.primary.params
    if parameter.pine_type is PineType.INT
])
def test_a_whole_number_goes_by_its_type(setting):
    """TradingView refuses 2.0 where it wants a whole number, and takes 6 / 2."""
    diagnostic = _refusal(_script("plot(close)", f", {setting} = 2.0"), 2)
    assert ('An argument of "literal float" type was used but a "const int" is expected'
            in diagnostic.message)
    transpile(_script("plot(close)", f", {setting} = 6 / 2"))


# -- A request takes all of TradingView's arguments --------------------------

@pytest.mark.parametrize("by_place, by_name", [
    pytest.param(
        'request.security(syminfo.tickerid, "60", close, barmerge.gaps_off, '
        "barmerge.lookahead_off, true, calc_bars_count = 100)",
        'request.security(syminfo.tickerid, "60", close, gaps = barmerge.gaps_off, '
        "lookahead = barmerge.lookahead_off, ignore_invalid_symbol = true, "
        "calc_bars_count = 100)", id="security"),
    pytest.param(
        'request.security_lower_tf(syminfo.tickerid, "1", close, true, calc_bars_count = 100)',
        'request.security_lower_tf(syminfo.tickerid, "1", close, '
        "ignore_invalid_symbol = true, calc_bars_count = 100)", id="security_lower_tf"),
])
def test_a_request_takes_every_argument_by_place_and_by_name(by_place, by_name):
    """Both request functions limit the bars they read when given calc_bars_count."""
    cpp = transpile(_script(f"x = {by_place}"))
    assert cpp == transpile(_script(f"x = {by_name}"))
    # expectation corrected: a count changes nothing in a request of a lower timeframe ->
    # it limits the bars there as well, because the request reads only as many of its last
    # bars as the count says.
    # Both spellings ask for 100 bars on the script's only request.
    assert "limit_security_bars(0, 100);" in cpp
