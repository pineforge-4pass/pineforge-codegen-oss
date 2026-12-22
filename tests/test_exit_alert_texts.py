"""An exit hands its alert texts to the engine.

PineForge sends no alert, but an exit's order is made with its alert text as it
is with its comment: called again with another text, it is a new order. The
texts stand in a macro, so that an engine that does not take them compiles the
call without them.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import Level
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_order_shapes import receipt
from tests.test_table_receiver_types import DRIVER


NAMES = ("alert_message", "alert_profit", "alert_loss", "alert_trailing")
GUARD = "#ifdef PINEFORGE_HAS_EXIT_ALERT_TEXTS_V1\n"

HEAD = '//@version=6\nstrategy("exit texts")\n'
ENTRY = 'strategy.entry("Buy", strategy.long, alert_message = "in")\n'
EXIT = 'strategy.exit("Cut", "Buy", limit = 112, stop = 88'
# What the C++ of EXIT gives the engine up to the comments of the legs.
TERMS = ('std::string("Cut"), std::string("Buy"), 112, 88, na<double>(), na<double>(), '
         'na<double>(), 100.0, "", na<double>(), "", na<double>(), na<double>()')
NO_COMMENTS = "std::nullopt, std::nullopt, std::nullopt"

DECLARED = '''word = close > open ? "up" : "down"
asked = input.text_area("out", "Exit text")
type Plan
    string note
plan = Plan.new("stand")
names = array.from("first", "second")
loud(string s) => s + "!"
'''
KINDS = {
    "input": "asked",
    "variable": "word",
    "earlier": "word[1]",
    "joined": 'word + " at " + str.tostring(close)',
    "formatted": 'str.format("{0}, {1}", close, word)',
    "missing at times": "close > open ? word : na",
    "function": 'loud("gone")',
    "field": "plan.note",
    "element": "names.get(1)",
    "built-in": "syminfo.ticker",
    "session": 'session.ismarket[1] ? "open" : "shut"',
}

# An array that three bars leave with one of its four values, if every bar runs
# the text once.
ALONE = '''var queue = array.from(5.0, 6.0, 7.0, 8.0)
strategy.exit("Cut", "Buy", limit = 112, alert_loss = str.tostring(queue.shift()))
observed = queue.size()
'''
# Every bar writes down the letters in the order in which the arguments run.
IN_ORDER = '''var said = array.new_string()
say(string s) =>
    said.push(s)
    s
strategy.exit("Cut", "Buy", limit = 112, alert_trailing = say("d"), comment = say("a"), alert_loss = say("c"), alert_message = say("b"))
observed = array.join(said, "")
'''


@pytest.mark.parametrize("text, cpp_text", [
    ('"gone"', 'std::string("gone")'), ("word", "word"),
], ids=["constant", "variable"])
@pytest.mark.parametrize("name", NAMES)
def test_an_exit_hands_over_its_alert_text(name, text, cpp_text):
    texts = ", ".join(cpp_text if name == other else '""' for other in NAMES)
    assert (f"strategy_exit_with_leg_comments({TERMS}, {NO_COMMENTS} "
            f"PF_EXIT_ALERT_TEXT_ARGS({texts}));") in transpile(
                f"{HEAD}{DECLARED}{EXIT}, {name} = {text})\n")


def test_the_alert_texts_stand_behind_the_comments_of_the_legs():
    cpp = transpile(f'{HEAD}{EXIT}, alert_trailing = "d", comment_loss = "cut", '
                    'alert_profit = "b", alert_message = "a", alert_loss = "c")\n')
    assert (f'strategy_exit_with_leg_comments({TERMS}, std::nullopt, std::string("cut"), '
            'std::nullopt PF_EXIT_ALERT_TEXT_ARGS(std::string("a"), std::string("b"), '
            'std::string("c"), std::string("d")));') in cpp


@pytest.mark.parametrize("text", KINDS.values(), ids=KINDS)
def test_every_kind_of_text_is_handed_over(text):
    cpp = transpile(f"{HEAD}{DECLARED}{EXIT}, alert_message = {text})\n")
    assert (f"strategy_exit_with_leg_comments({TERMS}, {NO_COMMENTS} "
            "PF_EXIT_ALERT_TEXT_ARGS(") in cpp


@pytest.mark.parametrize("arguments", [
    "", ", alert_profit = na", ", alert_message = na, alert_trailing = na, disable_alert = true",
], ids=["none", "na", "no text"])
def test_an_exit_without_an_alert_text_keeps_its_cpp(arguments):
    # The text of an entry has no use, so it brings no macro either.
    cpp = transpile(f"{HEAD}{ENTRY}{EXIT}{arguments})\n")
    assert f"strategy_exit({TERMS});" in cpp
    assert "EXIT_ALERT_TEXT" not in cpp


def test_a_value_that_is_no_text_stays_out_of_the_call():
    # TradingView refuses it. The C++ of such a script compiles, and has to.
    assert f"strategy_exit({TERMS});" in transpile(f"{HEAD}{EXIT}, alert_message = close)\n")


@pytest.mark.parametrize("text", [
    '"E " + str.tostring(eps)', "told()", 'str.tostring(request.currency_rate("EUR", "USD"))',
    "str.tostring((spot[1]).price)",
], ids=["needs data", "needs data in a function", "needs a currency rate", "has no C++"])
def test_a_text_that_would_stop_the_script_stays_out_of_the_call(text):
    # Without the text the script converts and runs, and it sends no alert anyway. The
    # history of a chart.point whose field changes is refused everywhere else.
    cpp = transpile(f'{HEAD}eps = request.earnings(syminfo.tickerid)\n'
                    f'told() => "E " + str.tostring(eps)\n'
                    "var spot = chart.point.from_index(0, 0)\nspot.price := close\n"
                    f"{EXIT}, alert_message = {text})\n")
    assert f"strategy_exit({TERMS});" in cpp


def test_the_header_of_the_engine_decides_whether_the_texts_go_along():
    cpp = transpile(f'{HEAD}{EXIT}, alert_message = "gone")\n')
    block = (f"{GUARD}#define PF_EXIT_ALERT_TEXT_ARGS(...) , __VA_ARGS__\n#else\n"
             "#define PF_EXIT_ALERT_TEXT_ARGS(...)\n#endif\n")
    assert cpp.count(block) == 1
    assert cpp.index("#include <pineforge/source/pine_strategy_host.hpp>") < cpp.index(block)


@pytest.mark.parametrize("takes_texts", [True, False], ids=["takes texts", "takes none"])
def test_every_kind_of_text_compiles_on_either_engine(takes_texts):
    cpp = transpile(HEAD + DECLARED + "".join(
        f'strategy.exit("Cut {place}", "Buy", limit = 112, alert_loss = {text})\n'
        for place, text in enumerate(KINDS.values())
    ) + 'leave() =>\n    strategy.exit("Cut", "Buy", limit = 112, '
        f'alert_message = {KINDS["session"]})\n    close\nleft = leave()\n')
    compile_cpp(cpp if takes_texts else cpp.replace(GUARD, "#if 0\n"),
                label="alert texts of an exit")


def test_a_text_with_an_effect_is_worked_out_once_ahead_of_the_call():
    assert re.search(
        r'(?s)auto (_pf_held_arg\d+) = \(.*?\); return strategy_exit_with_leg_comments\([^;]*'
        r' PF_EXIT_ALERT_TEXT_ARGS\("", "", \1, ""\)\);', transpile(HEAD + ALONE))


@pytest.mark.parametrize("body, takes_texts, observed", [
    pytest.param(ALONE, False, "1", id="alone, takes none"),
    pytest.param(IN_ORDER, True, "abcd" * 3, id="in order, takes texts"),
    pytest.param(IN_ORDER, False, "abcd" * 3, id="in order, takes none"),
])
def test_a_text_with_an_effect_runs_once_at_its_place(body, takes_texts, observed):
    cpp = transpile(HEAD + body)
    assert run_emitted_tu(
        cpp if takes_texts else cpp.replace(GUARD, "#if 0\n"), DRIVER, opt="-O0",
        label="alert texts of an exit").strip() == observed


def test_the_receipt_names_the_call_that_takes_the_texts():
    plain = receipt('strategy.exit("Cut", limit=close)')
    told = receipt('strategy.exit("Cut", limit=close, alert_message="gone")')
    assert set(plain.pop("host_reads")) ^ set(told.pop("host_reads")) == {
        "strategy_exit", "strategy_exit_with_leg_comments"}
    assert told == plain


def _alert_notes(calls: str) -> list:
    return [(d.code, d.level, d.message)
            for d in transpile_full(HEAD + calls)["diagnostics"] if "alert" in d.message]


@pytest.mark.parametrize("name", NAMES)
def test_the_note_on_an_exits_alert_text_says_what_the_text_does(name):
    assert _alert_notes(f'{EXIT}, {name} = "gone")\n') == [(
        "PF-W1555", Level.WARNING,
        f"strategy.exit parameter '{name}' sends no alert in PineForge, but its text is part "
        "of the order, as the comment is.")]


def test_an_alert_argument_without_a_use_keeps_its_note():
    assert _alert_notes(f"{ENTRY}{EXIT}, alert_loss = na, disable_alert = true)\n") == [
        ("PF-W1504", Level.WARNING,
         f"strategy.{call} parameter '{name}' is not supported by PineForge and is ignored.")
        for call, name in (("entry", "alert_message"), ("exit", "disable_alert"))]
