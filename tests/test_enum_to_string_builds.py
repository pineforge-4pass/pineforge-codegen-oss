"""Enum variables use the engine's declared string-table lookup."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.cpp_allowlist import check_generated_cpp
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, narrowing_diagnostics, run_emitted_tu
from tests._numeric_expected import integer_store


_ENUM_SOURCE = """//@version=6
strategy("Enum text")
enum Mode
    fast = "Fast mode"
    slow
"""


@pytest.mark.parametrize(
    "declaration, ordinal",
    (
        # input.enum preserves Mode's identity and fast's ordinal zero.
        # expectation corrected: e -> e as a whole number, because the variable is a
        # double and the lookup takes an int (pine_policy_support.hpp).
        ('e = input.enum(Mode.fast, "Mode")', integer_store("e")),
        # A direct member initializer has the same enum identity and ordinal.
        # expectation corrected: e -> e as a whole number, because every variable is
        # converted for the lookup, which takes an int (pine_policy_support.hpp). This
        # one is an int already, and the conversion leaves it as it is.
        ("e = Mode.fast", integer_store("e")),
    ),
    ids=("enum-input", "enum-member-variable"),
)
def test_enum_variable_to_string_transpiles_and_compiles(
        declaration: str, ordinal: str) -> None:
    cpp = transpile(
        _ENUM_SOURCE + declaration + "\ntext = str.tostring(e)\n"
        'if text == "Fast mode"\n    strategy.entry("L", strategy.long)\n'
    )
    # Two members supply two table entries; e is the lookup's ordinal argument. It is
    # looked at first, because a missing one has an empty text.
    assert f"const int _pf_place = {ordinal};" in cpp
    assert "::pineforge::source::pine_enum_str_at(Mode_str_values, 2, _pf_place)" in cpp
    # Explicit titles win; a member without a title uses its name.
    assert (
        'static const std::string Mode_str_values[] = '
        '{std::string("Fast mode"), std::string("slow")};'
    ) in cpp
    # The helper's self-contained header must precede every call site.
    assert cpp.startswith("#include <pineforge/source/pine_policy_support.hpp>\n")
    # The fixed include and qualified helper introduce no allowlist findings.
    assert check_generated_cpp(cpp) == []
    compile_cpp(cpp, label=declaration)


@pytest.mark.parametrize("opt", ("-O0", "-O2"))
def test_a_missing_enum_has_no_text_on_any_machine(opt: str) -> None:
    # A plain conversion to an int gives the first member's place on arm64.
    shown = _tape(
        "shown(Mode m) => str.tostring(m)\n"
        "method spelled(Mode m) => str.tostring(m)\n"
        "Mode e = Mode.slow\ne := na\nother = e\n"
        "mode = close > 0 ? Mode.slow : Mode.fast\n"
        'daily = request.security(syminfo.tickerid, "1D", mode)\n'
        "inside = request.security(syminfo.tickerid, timeframe.period, str.tostring(e))\n"
        'var string tape = ""\n'
        "if bar_index == 0\n"
        "    tape += str.tostring(na(e))\n"
        "    for item in array.from(str.tostring(e), str.tostring(other), shown(e), "
        "e.spelled(), str.tostring(mode[1]), str.tostring(daily), inside)\n"
        '        tape += "[" + item + "]"\n',
        "missing_enum", opt)
    # expectation corrected: "Error on bar 0: Cannot convert a missing value of the enum
    # Mode to a string." -> an empty text, because TradingView gives an empty text.
    assert shown == "true" + "[]" * 7


# The names behind the forms below. ``side`` is a variable of another enum, and two
# functions have a parameter of its name.
_FORM_NAMES = """enum Side
    up = "Up side"
    down = "Down side"
type Settings
    Mode kept
shown(Mode m) => str.tostring(m)
untyped(m) => str.tostring(m)
method spelled(Mode m) => str.tostring(m)
inside() =>
    local = Mode.slow
    str.tostring(local)
hidden(Mode side) => str.tostring(side)
number(side) => str.tostring(side)
picked(bool fast) => fast ? Mode.fast : Mode.slow
both() => [Mode.fast, Mode.slow]
even = bar_index % 2 == 0
chosen = input.enum(Mode.slow, "Mode")
other = chosen
side = Side.down
mode = even ? Mode.fast : Mode.slow
Mode later = na
later := Mode.slow
settings = Settings.new(Mode.slow)
modes = array.from(Mode.fast, Mode.slow)
named = map.new<string, Mode>()
named.put("a", Mode.slow)
[head, tail] = both()
looped = ""
for item in modes
    looped += str.tostring(item) + " "
if even
    block = Mode.slow
    looped += str.tostring(block)
var string tape = ""
"""

# How a script can hand a member to str.tostring(), and the texts of two bars.
_FORMS = (
    ("str.tostring(Mode.slow)", "slow", "slow"),
    ("str.tostring(mode)", "Fast mode", "slow"),
    ('(bar_index > 0 ? str.tostring(mode[1]) : "")', "", "Fast mode"),
    ("str.tostring(even ? Mode.fast : Mode.slow)", "Fast mode", "slow"),
    ("str.tostring(chosen)", "slow", "slow"),
    ("str.tostring(other)", "slow", "slow"),
    ("str.tostring(later)", "slow", "slow"),
    ("str.tostring(side)", "Down side", "Down side"),
    ("shown(Mode.slow)", "slow", "slow"),
    ("shown(chosen)", "slow", "slow"),
    ("untyped(mode)", "Fast mode", "slow"),
    ("chosen.spelled()", "slow", "slow"),
    ("inside()", "slow", "slow"),
    ("hidden(Mode.slow)", "slow", "slow"),
    ("number(5)", "5", "5"),
    ("str.tostring(picked(even))", "Fast mode", "slow"),
    ("str.tostring(tail)", "slow", "slow"),
    ("str.tostring(settings.kept)", "slow", "slow"),
    ("str.tostring(modes.get(1))", "slow", "slow"),
    ('str.tostring(named.get("a"))', "slow", "slow"),
    ('str.format("{0}", str.tostring(mode))', "Fast mode", "slow"),
    ("looped", "Fast mode slow slow", "Fast mode slow "),
)

_TAPE_DRIVER = r"""
#include <iostream>

int main() {
    pineforge::Bar bars[2] = {
        {10.0, 12.0, 9.0, 11.0, 1.0, 1704067200000LL},
        {11.0, 12.0, 9.0, 10.0, 1.0, 1704067260000LL},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 2, "1", "1");
    std::cout << strategy.last_error() << strategy.tape;
    return 0;
}
"""


def test_a_member_gives_its_title_in_every_form() -> None:
    # TradingView shows the title of a member, never its place in the enum
    # (test_na_member_keeps_its_enum_title), and a member has the same title
    # wherever the script got it.
    tape = _tape(_FORM_NAMES + "".join(
        f'tape += {form} + "|"\n' for form, *_texts in _FORMS), "enum_forms")
    forms = [form for _bar in range(2) for form, *_texts in _FORMS]
    texts = [texts[bar] for bar in range(2) for _form, *texts in _FORMS]
    assert list(zip(forms, tape.split("|"))) == list(zip(forms, texts))


def _tape(script: str, label: str, opt: str = "-O0") -> str:
    """What the script gathers in ``tape`` over two bars."""
    cpp = transpile(_ENUM_SOURCE + script)
    assert narrowing_diagnostics(cpp, label=label) == []
    return run_emitted_tu(cpp, _TAPE_DRIVER, opt=opt, label=label)


def test_a_function_without_types_shows_what_each_call_hands_over() -> None:
    # Pine works a function without types out for the types of each call. So the
    # member of one call gives no title to the number of another one.
    shown = _tape(
        'enum Side\n    up = "Up side"\n    down = "Down side"\n'
        "show(x) => str.tostring(x)\n"
        'twice(x) => show(x) + " " + show(x)\n'
        'var string tape = ""\n'
        "if bar_index == 1\n"
        '    tape += show(Mode.fast) + "|" + show(Side.down) + "|" + show(5) + "|"\n'
        '    tape += show(2.5) + "|" + twice(Side.up) + "|" + twice(7)\n',
        "one_function_two_enums")
    assert shown == "Fast mode|Down side|5|2.5|Up side Up side|7 7"


@pytest.mark.parametrize("request_, read", [
    ("asked = request.security(syminfo.tickerid, timeframe.period, mode)", "asked"),
    ("[asked, price] = request.security("
     "syminfo.tickerid, timeframe.period, [mode, close])", "asked"),
    ('lower = request.security_lower_tf(syminfo.tickerid, "1", mode)', "lower.last()"),
    ('[lower, prices] = request.security_lower_tf(syminfo.tickerid, "1", [mode, close])',
     "lower.last()"),
], ids=["alone", "in a tuple", "of lower bars", "of lower bars in a tuple"])
def test_a_requested_member_gives_its_title(request_: str, read: str) -> None:
    shown = _tape(
        "mode = close > 0 ? Mode.slow : Mode.fast\n" + request_
        + '\nvar string tape = ""\nif bar_index == 1\n'
        + f"    tape += str.tostring({read})\n",
        "requested_enum")
    assert shown == "slow"


@pytest.mark.parametrize("script, value", [
    ('text = str.format("{0}", Mode.fast)\n', "Mode.fast)"),
    ('text = str.format(formatString = "{0}", arg0 = Mode.fast)\n', "Mode.fast)"),
    ('Mode e = Mode.slow\ne := na\ntext = str.format("{0} {1}", close, e)\n', "e)"),
    ('shown(m) => str.format("{0}", m)\ntext = shown(Mode.fast)\n', "m)"),
], ids=["a member", "by name", "a missing one", "in a function"])
def test_str_format_takes_no_member(script: str, value: str) -> None:
    # TradingView refuses it (CE10122): 'An argument of "const Mode" type was used but
    # one from "simple int/float/bool/string" is expected'.
    source = _ENUM_SOURCE + script
    with pytest.raises(CompileError) as refused:
        transpile(source)
    diagnostic = refused.value.diagnostics[0]
    assert diagnostic.message == (
        "Cannot call 'str.format' with an argument of type Mode "
        "for int, float, bool or string parameter 'value'.")
    place = diagnostic.location
    assert source.splitlines()[place.line - 1][place.col - 1:] == value


def test_enum_without_string_conversion_needs_no_lookup_header() -> None:
    cpp = transpile(
        _ENUM_SOURCE + 'e = input.enum(Mode.fast, "Mode")\n'
        'if e == Mode.fast\n    strategy.entry("L", strategy.long)\n'
    )
    # Comparing enum ordinals needs neither the lookup header nor its function.
    assert "#include <pineforge/source/pine_policy_support.hpp>" not in cpp
    assert "pine_enum_str_at(" not in cpp
