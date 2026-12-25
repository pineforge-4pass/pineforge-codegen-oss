"""Version-specific refusals retain exact messages and authored token positions."""

import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import run_emitted_tu
from tests._series_sma_oracle import per_bar_driver


COLOR_SCRIPT = """//@version=6
strategy("t", overlay = true)
plot(close, color = color.new(color.red))
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

COLOR_CONTROL = """//@version=6
strategy("t", overlay = true)
plot(close, color = color.new(color.red, 0))
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

FILL_SCRIPT = """//@version=6
strategy("t", overlay = true)
p1 = plot(high)
p2 = plot(low)
fill(p1, p2, transp = 90)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

FILL_CONTROL = """//@version=6
strategy("t", overlay = true)
p1 = plot(high)
p2 = plot(low)
fill(p1, p2, color = color.new(color.blue, 90))
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

TIME_SCRIPT = """//@version=6
strategy("t", overlay = true)
start = input.time(defval = timestamp("UTC", 2023, 1, 1, 0, 0), title = "Start")
plot(time >= start ? close : na)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

TIME_CONTROL = """//@version=6
strategy("t", overlay = true)
start = input.time(defval = timestamp("01 Jan 2023 00:00 +0000"), title = "Start")
plot(time >= start ? close : na)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

WIDTH_SCRIPT = """//@version=6
strategy("t", overlay = true)
plot(close, linewidth = 0)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

WIDTH_CONTROL = """//@version=6
strategy("t", overlay = true)
plot(close, linewidth = 1)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

NAME_SCRIPT = """//@version=6
strategy("t", overlay = true)
range = high - low
plot(range)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

NAME_CONTROL = """//@version=6
strategy("t", overlay = true)
rng = high - low
plot(rng)
if ta.crossover(ta.ema(close, 10), ta.ema(close, 30))
    strategy.entry("L", strategy.long)
if ta.crossunder(ta.ema(close, 10), ta.ema(close, 30))
    strategy.close("L")
"""

MESSAGES = {
    "PF-E2090": (
        "input.time() needs a constant default in Pine v6: "
        "timestamp() with a time zone and calendar numbers is not a constant. "
        'Use the date-string form, for example timestamp("01 Jan 2023 00:00 +0000").'
    ),
    "PF-E2091": (
        "plot() cannot have a linewidth below 1 in Pine v6: "
        "use a value of 1 or greater."
    ),
    "PF-E2092": (
        '"range" cannot be used as a variable or function name in Pine v6: '
        "use another name."
    ),
}

# A call that doesn't fit the function's own signature.
# expectation corrected: PF-E2088 and PF-E2089 -> PF-E1088 with these texts, because a call
# that only shows something is held to its arguments like every other call. An unknown name
# is located at its value now, so the columns moved from the name to the value. bgcolor()
# with transp was taken and is refused for the same reason.
NO_TRANSPARENCY = (
    'color.new is missing its argument \'transp\': No value assigned to the "transp" parameter '
    "in color.new() (TradingView: color.new(color, transp))."
)
NO_TRANSP_IN_FILL = (
    "fill has no parameter 'transp' (TradingView: "
    "fill(hline1, hline2, color, title, editable, fillgaps, display) or "
    "fill(plot1, plot2, color, title, editable, show_last, fillgaps, display) or "
    "fill(plot1, plot2, top_value, bottom_value, top_color, bottom_color, title, display, "
    "fillgaps, editable))."
)
NO_TRANSP_IN_BGCOLOR = (
    "bgcolor has no parameter 'transp': The \"bgcolor\" function does not have an argument with "
    'the name "transp" (TradingView: bgcolor(color, offset, editable, show_last, title, display, '
    "force_overlay))."
)


def _source(body):
    """Place the provided text after a fixed two-line v6 declaration."""
    return '//@version=6\nstrategy("Forms")\n' + body + "\n"


def _assert_refused(source, code, line, col):
    """Check a literal expected message and position without deriving either."""
    message = MESSAGES[code]
    expected = f"forms.pine:{line}:{col}: {message}"
    with pytest.raises(CompileError, match="^" + re.escape(expected) + "$") as caught:
        transpile(source, filename="forms.pine")
    (diagnostic,) = caught.value.diagnostics
    assert diagnostic.code == code
    assert diagnostic.message == message
    assert diagnostic.args == {}
    assert diagnostic.level is Level.ERROR
    assert diagnostic.phase is Phase.ANALYZER
    assert diagnostic.location.file == "forms.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)


def _assert_unbound(source, message, line, col):
    """The table of all built-in functions refuses the call. Its notes and
    warnings stand beside the one error."""
    with pytest.raises(CompileError) as caught:
        transpile(source, filename="forms.pine")
    (diagnostic,) = (each for each in caught.value.diagnostics if each.level is Level.ERROR)
    assert diagnostic.code == "PF-E1088"
    assert diagnostic.message == message
    assert diagnostic.location.file == "forms.pine"
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)


def _older_library(body):
    """Translate a v5 definition through a v6 caller without native inputs."""
    library = '//@version=5\nlibrary("Older forms")\nexport value(float x) =>\n' + body
    caller = _source("import local/Forms/1 as forms\nplot(forms.value(close))")
    return transpile(caller, libraries={"local/Forms/1": library})


def test_color_reported_call():
    """A color-only call inside a plot points to the color namespace token."""
    _assert_unbound(COLOR_SCRIPT, NO_TRANSPARENCY, 3, 21)


def test_color_reported_control():
    """The full strategy translates when color.new supplies zero transparency."""
    transpile(COLOR_CONTROL)


def test_color_in_background():
    """A nested background color call cannot omit transparency."""
    _assert_unbound(_source("bgcolor(color.new(color.blue))"), NO_TRANSPARENCY, 3, 9)


def test_color_in_assignment():
    """An ordinary color assignment cannot omit transparency."""
    _assert_unbound(_source("shade = color.new(color.green)"), NO_TRANSPARENCY, 3, 9)


def test_color_in_function():
    """An uncalled helper body still checks color transparency."""
    _assert_unbound(_source("shade() =>\n    color.new(color.orange)"), NO_TRANSPARENCY, 4, 5)


def test_color_in_branch():
    """A color declaration inside a conditional retains the call position."""
    _assert_unbound(
        _source("if close > open\n    tint = color.new(color.yellow)"),
        NO_TRANSPARENCY, 4, 12,
    )


def test_color_with_named_color_only():
    """Naming the sole color argument does not supply transparency."""
    _assert_unbound(
        _source("tint = color.new(color = color.blue)"), NO_TRANSPARENCY, 3, 8,
    )


def test_color_in_parameter_default():
    """A call stored in a parameter default still requires transparency."""
    _assert_unbound(
        _source("shade(color tint = color.new(color.blue)) => tint"),
        NO_TRANSPARENCY, 3, 20,
    )


def test_color_with_named_transparency():
    """An explicit named transparency remains accepted."""
    transpile(_source("tint = color.new(color.red, transp = 0)"))


def test_color_with_reordered_keywords():
    """Named transparency remains accepted before a named color."""
    transpile(_source("tint = color.new(transp = 15, color = color.orange)"))


def test_color_with_variable_transparency():
    """A variable second argument satisfies the transparency requirement."""
    transpile(_source("opacity = input.int(27)\ntint = color.new(color.lime, opacity)"))


def test_color_with_na_transparency():
    """An explicit na transparency is outside the missing-argument refusal."""
    transpile(_source("tint = color.new(color.red, na)"))


def test_color_in_older_library():
    """A v5 library retains its one-argument color.new lowering."""
    _older_library("    tint = color.new(color.blue)\n    x\n")


def test_fill_reported_call():
    """A name that fill doesn't have points to the value given with it."""
    _assert_unbound(FILL_SCRIPT, NO_TRANSP_IN_FILL, 5, 23)


def test_fill_reported_control():
    """The full strategy translates with transparency encoded in its color."""
    transpile(FILL_CONTROL)


def test_user_function_named_fill_is_not_the_builtin():
    """A script's own fill function translates, as it does without the refusals."""
    transpile(_source(
        "fill(a, b, transp) => a + b + transp\n"
        "x = fill(1, 2, transp = 3)\nplot(x)"
    ))


def test_fill_transparency_not_last():
    """The removed fill keyword is refused even before the color argument."""
    _assert_unbound(
        _source(
            "upper = plot(high)\nlower = plot(low)\n"
            "fill(upper, lower, transp = 50, color = color.green)"
        ),
        NO_TRANSP_IN_FILL, 5, 29,
    )


def test_fill_transparency_first():
    """A fill call with only named arguments still locates transp."""
    _assert_unbound(
        _source(
            "top = plot(high)\nbottom = plot(low)\n"
            "fill(transp = 20, plot1 = top, plot2 = bottom)"
        ),
        NO_TRANSP_IN_FILL, 5, 15,
    )


def test_fill_in_branch():
    """A conditional visual call still validates its transp keyword."""
    _assert_unbound(
        _source(
            "a = plot(high)\nb = plot(low)\n"
            "if close > open\n    fill(a, b, transp = 35)"
        ),
        NO_TRANSP_IN_FILL, 6, 25,
    )


def test_fill_in_function():
    """An uncalled helper still checks a removed fill argument."""
    _assert_unbound(
        _source("shade() =>\n    fill(1, 2, transp = 65)\n    0"),
        NO_TRANSP_IN_FILL, 4, 25,
    )


def test_fill_as_argument():
    """A fill call nested under another skipped visual call is inspected."""
    _assert_unbound(
        _source("plot(fill(1, 2, transp = 45))"), NO_TRANSP_IN_FILL, 3, 26,
    )


def test_fill_without_transparency():
    """A fill without transp keeps its existing translation."""
    transpile(_source("a = plot(high)\nb = plot(low)\nfill(a, b)"))


def test_other_visual_transparency():
    """TradingView's list of the arguments of bgcolor has no transp either."""
    _assert_unbound(
        _source("bgcolor(color.blue, transp = 50)"), NO_TRANSP_IN_BGCOLOR, 3, 30,
    )


def test_other_color_transparency():
    """The fill refusal does not reject color.rgb transparency."""
    transpile(_source("tint = color.rgb(12, 34, 56, transp = 50)"))


def test_fill_in_older_library():
    """A v5 library retains a fill call with named transparency."""
    _older_library("    fill(1, 2, transp = 50)\n    x\n")


def test_time_reported_call():
    """A calendar default points to the timestamp identifier."""
    _assert_refused(TIME_SCRIPT, "PF-E2090", 3, 29)


def test_time_reported_control():
    """The full strategy translates with a constant date-string timestamp."""
    transpile(TIME_CONTROL)


def test_user_function_named_timestamp_is_not_the_builtin():
    """A script's own timestamp function translates, as it does without the refusals."""
    transpile(_source(
        "timestamp(zone, a, b, c, d) => a + b\n"
        'cutoff = input.time(timestamp("UTC", 2, 3, 4, 5), "cutoff")\n'
        "plot(cutoff)"
    ))


def test_time_numeric_calendar():
    """An unzoned calendar default stays accepted: only the zoned form was measured."""
    transpile(
        _source('cutoff = input.time(defval = timestamp(2024, 2, 3, 4, 5), title = "Cutoff")'),
    )


def test_time_positional_default():
    """A positional unzoned calendar default stays accepted."""
    transpile(
        _source('cutoff = input.time(timestamp(2025, 6, 7, 8, 9), "Cutoff")'),
    )


def test_time_timezone_first():
    """An explicit timezone does not make calendar numbers constant."""
    _assert_refused(
        _source('cutoff = input.time(timestamp("Asia/Tokyo", 2024, 2, 3, 4, 5))'),
        "PF-E2090", 3, 21,
    )


def test_time_timezone_keyword():
    """A timezone keyword selects the same zoned form as a leading zone string."""
    _assert_refused(
        _source(
            'cutoff = input.time(timestamp(timezone = "UTC", year = 2024, month = 2, '
            "day = 3, hour = 4, minute = 5))"
        ),
        "PF-E2090", 3, 21,
    )


def test_time_named_calendar_fields():
    """Unzoned calendar fields passed by name stay accepted."""
    transpile(
        _source(
            "cutoff = input.time(defval = timestamp("
            "year = 2024, month = 2, day = 3, hour = 4, minute = 5))"
        ),
    )


def test_time_numeric_fixture_default():
    """The numeric metadata fixture's unzoned default stays accepted."""
    fixture = Path(__file__).parent / "fixtures" / "input_metadata_numeric.pine"
    parts_time = fixture.read_text(encoding="utf-8").splitlines()[24]
    transpile(_source(parts_time + "\nplot(close)"))


def test_time_nested_visual_argument():
    """A time input inside a skipped visual argument is still validated."""
    _assert_refused(
        _source('plot(input.time(timestamp("UTC", 2024, 2, 3, 4, 5)))'),
        "PF-E2090", 3, 17,
    )


def test_time_in_function():
    """An uncalled function body still validates its time input default."""
    _assert_refused(
        _source('cutoff() =>\n    input.time(timestamp("UTC", 2024, 2, 3, 4, 5))'),
        "PF-E2090", 4, 16,
    )


def test_time_in_branch():
    """A time input declaration inside a branch still checks its default."""
    _assert_refused(
        _source('if close > open\n    cutoff = input.time(timestamp("UTC", 2024, 2, 3, 4, 5))'),
        "PF-E2090", 4, 25,
    )


def test_time_integer_default():
    """An integer timestamp literal is a permitted time default."""
    transpile(_source("cutoff = input.time(defval = 1672531200000)"))


def test_time_positional_string_default():
    """A positional date-string timestamp remains a permitted time default."""
    transpile(_source('cutoff = input.time(timestamp("01 Jan 2023 00:00 +0000"))'))


def test_time_named_string_default():
    """A timestamp dateString keyword remains a permitted time default."""
    transpile(_source(
        'cutoff = input.time(defval = timestamp(dateString = "01 Jan 2023 00:00 +0000"))'
    ))


def test_calendar_timestamp_without_input():
    """A calendar timestamp outside input.time retains its lowering."""
    transpile(_source("cutoff = timestamp(2024, 2, 3, 4, 5)\nplot(cutoff)"))


def test_time_in_older_library():
    """A v5 library retains a calendar timestamp default for input.time."""
    _older_library('    cutoff = input.time(timestamp("UTC", 2024, 2, 3, 4, 5))\n    x\n')


def test_width_reported_call():
    """A zero plot width points to the integer literal."""
    _assert_refused(WIDTH_SCRIPT, "PF-E2091", 3, 25)


def test_width_reported_control():
    """The full strategy translates with a plot width of one."""
    transpile(WIDTH_CONTROL)


def test_user_function_named_plot_is_not_the_builtin():
    """A script's own plot function translates, as it does without the refusals."""
    transpile(_source(
        "plot(a, b, c, d) => a + b + c + d\n"
        "x = plot(1, 2, 3, 0)"
    ))


def test_width_negative_literal():
    """A negative plot width points to its minus token."""
    _assert_refused(_source("plot(open, linewidth = -1)"), "PF-E2091", 3, 24)


def test_width_fourth_positional_argument():
    """The fourth positional plot argument binds linewidth."""
    _assert_refused(
        _source('plot(high, "High", color.green, 0)'), "PF-E2091", 3, 33,
    )


def test_width_in_branch():
    """A conditional plot still checks a negative integer width."""
    _assert_refused(
        _source("if close > open\n    plot(low, linewidth = -3)"), "PF-E2091", 4, 27,
    )


def test_width_in_function():
    """An uncalled function body still checks literal plot widths."""
    _assert_refused(
        _source("draw() =>\n    plot(high, linewidth = 0)\n    0"),
        "PF-E2091", 4, 28,
    )


def test_width_as_argument():
    """A plot nested under another visual call still checks its width."""
    _assert_refused(
        _source("bgcolor(plot(close, linewidth = 0))"), "PF-E2091", 3, 33,
    )


def test_width_input():
    """A plot width read from an input stays outside the literal check."""
    transpile(_source("width = input.int(0)\nplot(close, linewidth = width)"))


def test_width_larger_literal():
    """An integer width greater than one remains accepted."""
    transpile(_source("plot(close, linewidth = 4)"))


def test_width_expression():
    """An arithmetic width expression stays outside the literal check."""
    transpile(_source("plot(close, linewidth = 0 + 0)"))


def test_other_function_linewidth():
    """The literal plot rule leaves another function's linewidth alone."""
    transpile(_source("hline(0, linewidth = 0)"))


def test_width_in_older_library():
    """A v5 library retains a zero plot width."""
    _older_library("    plot(x, linewidth = 0)\n    x\n")


# What TradingView's compiler says to a line with 6[1] (CE10167).
NO_HISTORY = ("The history-referencing operator can not be used on literals or "
              "built-in constants.")


@pytest.mark.parametrize("value", [
    "strategy.long", "strategy.short", "strategy.cash", "color.red", "math.pi", "size.small",
    "6", "1.5", '"word"', "true", "#ff0000",
])
def test_history_of_a_constant(value):
    """A literal and a built-in constant have no history."""
    with pytest.raises(CompileError) as caught:
        transpile(_source(f"before = {value}[1]"), filename="forms.pine")
    (diagnostic,) = (each for each in caught.value.diagnostics if each.level is Level.ERROR)
    assert diagnostic.message == NO_HISTORY
    assert (diagnostic.location.line, diagnostic.location.col) == (3, 10 + len(value))


def test_history_of_a_side_in_an_order():
    """An order can't take its side from the bar before by the constant itself."""
    with pytest.raises(CompileError, match=re.escape(NO_HISTORY)):
        transpile(_source('strategy.entry("Up", strategy.long[1])'))


def test_history_of_a_constant_in_older_library():
    """A v5 library may read the past of a side; the numbers and the colors run elsewhere."""
    _older_library("    side = strategy.long[1]\n    x\n")


def test_name_reported_declaration():
    """A plain declaration of range points to its identifier."""
    _assert_refused(NAME_SCRIPT, "PF-E2092", 3, 1)


def test_name_persistent_declaration():
    """A persistent range declaration points past the var keyword."""
    _assert_refused(_source("var range = 1.0"), "PF-E2092", 3, 5)


def test_name_intrabar_declaration():
    """An intrabar range declaration points past the varip keyword."""
    _assert_refused(_source("varip range = 2.0"), "PF-E2092", 3, 7)


def test_name_typed_declaration():
    """A typed range declaration points past its type keyword."""
    _assert_refused(_source("float range = 3.0"), "PF-E2092", 3, 7)


def test_name_function_declaration():
    """A function named range points to its declaration identifier."""
    _assert_refused(_source("range(x) => x + 1"), "PF-E2092", 3, 1)


def test_name_method_declaration():
    """A method named range points past the method keyword."""
    _assert_refused(_source("method range(float x) => x + 2"), "PF-E2092", 3, 8)


def _assert_tuple_value(body, expected):
    cpp = transpile(_source("pair() => [3, 5]\n" + body))
    driver = per_bar_driver(("answer",), closes=(10,))
    assert run_emitted_tu(cpp, driver, opt="-O0", label="tuple binding").strip() == str(expected)


def test_name_first_tuple_binding():
    """TradingView runs it: range gets 3 and other gets 5."""
    _assert_tuple_value("[range, other] = pair()\nanswer = range * 10 + other", 35)


def test_name_second_tuple_binding():
    """TradingView runs it: discarding the first value leaves 5 in range."""
    _assert_tuple_value("[_, range] = pair()\nanswer = range", 5)


def test_name_tuple_in_function_body():
    """TradingView runs it at top level; the same tuple rule gives 3 * 10 + 5 here."""
    _assert_tuple_value(
        "span() =>\n    [other, range] = pair()\n    other * 10 + range\nanswer = span()",
        35,
    )


def test_name_in_function_body():
    """A local range declaration inside an uncalled function is checked."""
    _assert_refused(
        _source("span() =>\n    range = high - low\n    range"),
        "PF-E2092", 4, 5,
    )


def test_name_in_branch():
    """A conditional declaration of range retains its identifier position."""
    _assert_refused(
        _source("if close > open\n    range = high - low"),
        "PF-E2092", 4, 5,
    )


def test_name_with_extra_spacing():
    """The name position follows authored spacing rather than a fixed offset."""
    _assert_refused(_source("var   float   range = 4.0"), "PF-E2092", 3, 15)


def test_name_reported_control():
    """The full strategy translates after renaming the reserved variable."""
    transpile(NAME_CONTROL)


def test_name_similar_plural():
    """A variable named ranges remains an ordinary declaration."""
    transpile(_source("ranges = high - low\nplot(ranges)"))


def test_name_similar_suffix():
    """A variable named range_1 remains an ordinary declaration."""
    transpile(_source("range_1 = high - low\nplot(range_1)"))


def test_name_similar_prefix():
    """A variable named my_range remains an ordinary declaration."""
    transpile(_source("my_range = high - low\nplot(my_range)"))


def test_name_parameter():
    """A function parameter named range remains accepted."""
    transpile(_source("increment(float range) => range + 1\nplot(increment(close))"))


def test_name_field():
    """A user type field named range remains accepted."""
    transpile(_source("type Span\n    float range = 0\nitem = Span.new()"))


def test_name_member_access():
    """Reading a range member remains accepted."""
    transpile(_source("type Span\n    float range = 0\nitem = Span.new()\nplot(item.range)"))


def test_name_in_older_library():
    """A v5 library retains a local variable named range."""
    _older_library("    range = x + 2\n    range\n")
