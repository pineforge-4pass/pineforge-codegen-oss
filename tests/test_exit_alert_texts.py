"""An exit hands its alert texts to the engine.

PineForge sends no alert, but a different text can make a new order. The
engine asks for the texts during the exit call. An argument that can change
something or stop the run still runs at its place in the parameter list.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.cpp_allowlist import check_generated_cpp
from pineforge_codegen.errors import Level
from tests._compile import compile_cpp, run_emitted_tu
from tests.test_order_shapes import receipt
from tests.test_strategy_declaration_arguments import _run as run_trades
from tests.test_table_receiver_types import DRIVER


NAMES = ("alert_message", "alert_profit", "alert_loss", "alert_trailing")

HEAD = '//@version=6\nstrategy("exit texts")\n'
ENTRY = 'strategy.entry("Buy", strategy.long, alert_message = "in")\n'
EXIT = 'strategy.exit("Cut", "Buy", limit = 112, stop = 88'
# What the C++ of EXIT gives the engine up to the comments of the legs.
# Engine docs/pages/quantity-intent.md: EXIT names neither units nor a percentage.
TERMS = ('std::string("Cut"), std::string("Buy"), 112, 88, na<double>(), na<double>(), '
         'na<double>(), na<double>(), "", na<double>(), "", na<double>(), na<double>()')
NO_COMMENTS = "std::nullopt, std::nullopt, std::nullopt"
# ExitAlertTexts takes the four strings in Pine parameter order.
BUILDER = "[&]() -> pineforge::source::ExitAlertTexts { return {"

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
    "built-in": "syminfo.ticker",
    "session": 'session.ismarket[1] ? "open" : "shut"',
}
# These reads can stop the run on a missing object or an invalid index.
EAGER = {"field": "plan.note", "element": "names.get(1)"}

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


def _builder_parts(cpp):
    assert cpp.count(BUILDER) == 1
    return cpp.split(BUILDER)


@pytest.mark.parametrize("text, cpp_text", [
    ('"gone"', 'std::string("gone")'), ("word", "word"),
], ids=["constant", "variable"])
@pytest.mark.parametrize("name", NAMES)
def test_an_exit_hands_over_its_alert_text(name, text, cpp_text):
    texts = ", ".join(cpp_text if name == other else '""' for other in NAMES)
    assert (f"strategy_exit_with_leg_comments({TERMS}, {NO_COMMENTS}, "
            f"{BUILDER}{texts}}}; }});") in transpile(
                f"{HEAD}{DECLARED}{EXIT}, {name} = {text})\n")


def test_the_alert_texts_stand_behind_the_comments_of_the_legs():
    cpp = transpile(f'{HEAD}{EXIT}, alert_trailing = "d", comment_loss = "cut", '
                    'alert_profit = "b", alert_message = "a", alert_loss = "c")\n')
    assert (f'strategy_exit_with_leg_comments({TERMS}, std::nullopt, std::string("cut"), '
            f'std::nullopt, {BUILDER}std::string("a"), std::string("b"), '
            'std::string("c"), std::string("d")}; });') in cpp


@pytest.mark.parametrize("text", KINDS.values(), ids=KINDS)
def test_every_kind_of_text_is_handed_over(text):
    cpp = transpile(f"{HEAD}{DECLARED}{EXIT}, alert_message = {text})\n")
    before, start, tail = cpp.partition(
        f"strategy_exit_with_leg_comments({TERMS}, {NO_COMMENTS}, {BUILDER}")
    assert start
    message, end, _ = tail.partition(', "", "", ""}; });')
    assert end and message and message != '""'
    assert "_pf_held_arg" not in before + message
    # A read can occur elsewhere, but the expression making the text runs
    # only inside the callback.
    if "(" in message:
        assert message not in before


@pytest.mark.parametrize("arguments", [
    "", ", alert_profit = na", ", alert_message = na, alert_trailing = na, disable_alert = true",
], ids=["none", "na", "no text"])
def test_an_exit_without_an_alert_text_keeps_its_cpp(arguments):
    # The release check is present even in a program without an exit.
    cpp = transpile(f"{HEAD}{ENTRY}{EXIT}{arguments})\n")
    assert f"strategy_exit({TERMS});" in cpp
    assert "ExitAlertTexts" not in cpp


@pytest.mark.parametrize("text", [
    '"E " + str.tostring(eps)', "told()", 'str.tostring(request.currency_rate("EUR", "USD"))',
    "str.tostring((plan.goal)[1])",
], ids=["needs data", "needs data in a function", "needs a currency rate", "has no C++"])
def test_a_text_that_would_stop_the_script_stays_out_of_the_call(text):
    # Without the text the script converts and runs, and it sends no alert anyway. The
    # history of an object's number is refused everywhere else, as on TradingView.
    cpp = transpile(f'{HEAD}eps = request.earnings(syminfo.tickerid)\n'
                    f'told() => "E " + str.tostring(eps)\n'
                    "type Plan\n    float goal\nplan = Plan.new(close)\n"
                    f"{EXIT}, alert_message = {text})\n")
    assert f"strategy_exit({TERMS});" in cpp


def test_the_builder_is_an_ordinary_argument_accepted_by_the_cpp_checker():
    cpp = transpile(f'{HEAD}{EXIT}, alert_message = "at " + str.tostring(close))\n')
    assert cpp.count(BUILDER) == 1
    assert not re.search(r"^#define .*EXIT_ALERT", cpp, re.M)
    assert check_generated_cpp(cpp) == []


def test_every_kind_of_text_compiles():
    cpp = transpile(HEAD + DECLARED + "".join(
        f'strategy.exit("Cut {place}", "Buy", limit = 112, alert_loss = {text})\n'
        for place, text in enumerate((*KINDS.values(), *EAGER.values()))
    ) + 'leave() =>\n    strategy.exit("Cut", "Buy", limit = 112, '
        f'alert_message = {KINDS["session"]})\n    close\nleft = leave()\n')
    compile_cpp(cpp, label="alert texts of an exit")


def test_a_text_with_an_effect_is_worked_out_once_ahead_of_the_call():
    cpp = transpile(HEAD + ALONE)
    before, callback = _builder_parts(cpp)
    held, = re.findall(r"auto (_pf_held_arg\d+) = \(pine_str_tostring_tv\(", before)
    assert before[before.index(held):].count("pine_str_tostring_tv(") == 1
    assert before.index(held) < before.index("strategy_exit_with_leg_comments(")
    assert callback.startswith(f'"", "", {held}, ""}}; }})')


def test_only_the_text_that_changes_the_array_runs_before_the_exit():
    cpp = transpile(HEAD + DECLARED +
                    f'{EXIT}, alert_loss = names.shift(), alert_message = loud("first"))\n')
    before, callback = _builder_parts(cpp)
    held, = re.findall(r"auto (_pf_held_arg\d+) = ", before)
    # message comes before loss in Pine, though it is written last.
    assert 'loud(std::string("first"))' not in before
    assert callback.startswith(f'loud(std::string("first")), "", {held}, ""}}; }})')


def test_a_failing_read_keeps_its_place_between_two_mutations():
    cpp = transpile(HEAD + DECLARED +
                    f'{EXIT}, alert_loss = names.shift(), comment = names.shift(), '
                    'alert_message = str.substring(word, 0, 9))\n')
    before, callback = _builder_parts(cpp)
    # In parameter order, the comment takes one name, then the bad substring
    # stops the call before the loss text can take the second name.
    comment, message, loss = re.findall(r"auto (_pf_held_arg\d+) = ", before)
    assert f", {comment}, " in before
    assert "_pf_u16_substr_checked(" in before[before.index(message):before.index(loss)]
    assert callback.startswith(f'{message}, "", {loss}, ""}}; }})')


@pytest.mark.parametrize("text", [
    *EAGER.values(), "str.tostring(ta.sma(close, 2))", "str.tostring(ta.obv)", "counted()",
    "word[bar_index]", 'str.format(asked, close)', 'str.format("{bad}", close)',
    'str.substring(word, 0, 9)', 'full + "!"', 'str.format("{0}!", full)',
], ids=[*EAGER, "indicator", "indicator property", "counter", "offset", "input pattern", "bad pattern",
        "substring", "long join", "long format"])
def test_a_text_that_keeps_state_or_can_stop_is_held(text):
    # The text limit is 40960 units; appending one more stops the run.
    cpp = transpile(HEAD + DECLARED + f'''full = str.repeat("x", 40960)
counted() =>
    var n = 0
    n += 1
    str.tostring(n)
{EXIT}, alert_message = {text})
''')
    before, callback = _builder_parts(cpp)
    held, = re.findall(r"auto (_pf_held_arg\d+) = ", before)
    assert callback.startswith(f'{held}, "", "", ""}}; }})')


def test_the_past_of_a_constant_in_a_block_is_held():
    # The block notes on which bars it ran (test_marked_calls.py).
    cpp = transpile(f'{HEAD}reason = "gone"\nif close > open\n'
                    f'    {EXIT}, alert_message = reason[1])\n')
    before, callback = _builder_parts(cpp)
    held, = re.findall(r"auto (_pf_held_arg\d+) = ", before)
    assert callback.startswith(f'{held}, "", "", ""}}; }})')


def test_an_out_of_bounds_text_stops_on_the_second_bar_even_without_an_entry():
    cpp = transpile(HEAD + 'names = array.from("first")\n'
                    f'{EXIT}, alert_message = names.get(bar_index))\n')
    before, callback = _builder_parts(cpp)
    held, = re.findall(r"auto (_pf_held_arg\d+) = ", before)
    assert callback.startswith(f'{held}, "", "", ""}}; }})')
    driver = r'''
#include <iostream>
int main() {
    Bar bars[] = {{100, 100, 100, 100, 1, 60000LL}, {100, 100, 100, 100, 1, 120000LL}};
    for (int n : {1, 2}) {
        GeneratedStrategy strategy;
        strategy.run(bars, n);
        std::cout << strategy.last_error() << '\n';
    }
}
'''
    # Only index 0 exists. Use the same bounds message as array.get elsewhere.
    # TradingView's words, the private fixture krunerr_tv/array_negative_index_verdicts.json.
    assert run_emitted_tu(cpp, driver, opt="-O0", label="exit text bounds").splitlines() == [
        "", "In 'array.get()' function. Index 1 is out of bounds, array size is 1."]


def test_an_exit_in_a_loop_in_a_function_reads_the_current_locals():
    cpp = transpile(HEAD + '''leave(string prefix) =>
    for k = 0 to 1
        word = if close > open
            prefix
        else
            "flat"
        strategy.exit("Cut", "Buy", limit = 112, alert_message = word, alert_profit = str.tostring(k))
        word := "later"
    close
left = leave("up")
''')
    before, callback = _builder_parts(cpp)
    assert re.match(r"\w+, pine_str_tostring_tv\(", callback)
    assert "_pf_held_arg" not in before
    compile_cpp(cpp, label="exit inside a loop")


def test_a_pure_text_helper_keeps_the_same_trades_as_an_exit_without_text():
    body = HEAD + '''describe(float value) => "at " + str.tostring(value)
if bar_index == 0
    strategy.entry("Buy", strategy.long)
strategy.exit("Cut", "Buy", limit = 110'''
    end = ")\nobserved_lots = strategy.opentrades\n"
    plain = transpile(body + end)
    told = transpile(body + ", alert_message = describe(close)" + end)
    assert BUILDER + "describe(" in told
    # The driver's first high of 110 comes after the entry. Compare the
    # quantity, both fill prices and both fill bars of every closed trade.
    _, expected = run_trades(plain, distinct_prices=True)
    assert expected
    _, actual = run_trades(told, distinct_prices=True)
    assert actual == expected


@pytest.mark.parametrize("body, observed", [
    pytest.param(ALONE, "1", id="alone"),
    pytest.param(IN_ORDER, "abcd" * 3, id="in order"),
])
def test_a_text_with_an_effect_runs_once_at_its_place(body, observed):
    cpp = transpile(HEAD + body)
    assert run_emitted_tu(
        cpp, DRIVER, opt="-O0", label="alert texts of an exit").strip() == observed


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
