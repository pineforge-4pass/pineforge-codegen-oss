"""The kind of an order group is a text, and becomes the host's number at the order.

A constant is TradingView's word (recorded on 23 December 2026):
strategy.oca.cancel is "ONE_CANCEL_OTHERS". The member's own name is taken too.
The numbers are the ones the emitter has always given to strategy.oca.none,
strategy.oca.cancel and strategy.oca.reduce: 0, 1 and 2.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("Order groups")\n'
OPTIONS = "options = [strategy.oca.none, strategy.oca.cancel, strategy.oca.reduce]"


def _conversion(text: str, call: str = "order") -> str:
    # The last sentence is TradingView's for a text that is none of the words.
    return (
        f"([&]() -> int {{ const std::string _pf_word = ({text}); "
        'if (_pf_word == std::string("NONE")) return 0; '
        'if (_pf_word == std::string("ONE_CANCEL_OTHERS")) return 1; '
        'if (_pf_word == std::string("REDUCE_SIZE")) return 2; '
        'if (_pf_word == std::string("none")) return 0; '
        'if (_pf_word == std::string("cancel")) return 1; '
        'if (_pf_word == std::string("reduce")) return 2; '
        'pine_runtime_error(std::string("Error on bar ") + std::to_string(bar_index_) + ": " + '
        "std::string(\"Invalid value of the 'oca_type' argument ('\") + _pf_word + "
        f"\"') in the 'strategy.{call}' function.\"); }}())"
    )


def _cpp(declared: str, kind: str, call: str = "order") -> str:
    return transpile(
        f"{HEADER}{declared}"
        f'strategy.{call}("L", strategy.long, qty = 1, stop = 105, oca_name = "G", oca_type = {kind})\n'
    )


def _kind_argument(declared: str, kind: str, call: str = "order") -> str:
    """The C++ that the one order of the script passes as its group's kind."""
    statement, = (line.strip() for line in _cpp(declared, kind, call).splitlines()
                  if line.lstrip().startswith(f"strategy_{call}("))
    argument = statement.split('std::string("G"), ', 1)[1]
    # An entry passes its own sizing kind last; -1 means that it has none.
    return argument.removesuffix(", -1);" if call == "entry" else ");")


@pytest.mark.parametrize("call", ["entry", "order"])
@pytest.mark.parametrize("declared, kind, text", [
    ('chosen = input.string("cancel", "Kind")\n', "chosen", "chosen"),
    ('useGroup = input.bool(true)\nchosen() => useGroup ? "cancel" : "none"\n', "chosen()", "chosen()"),
    # TradingView converts a script with a wrong word, and stops its run.
    ("", '"Cancel"', 'std::string("Cancel")'),
], ids=["input", "function", "wrong-word"])
def test_a_text_kind_is_converted_at_the_order(call, declared, kind, text):
    assert _kind_argument(declared, kind, call) == _conversion(text, call)


@pytest.mark.parametrize("kind, number", [
    ("strategy.oca.cancel", "1"),
    ('"reduce"', "2"),
    ("useGroup ? strategy.oca.reduce : strategy.oca.none", "((useGroup) ? (2) : (0))"),
    # A missing kind is none of Pine's words, as an empty text is.
    ("useGroup ? strategy.oca.cancel : na",
     "((useGroup) ? (1) : (" + _conversion('std::string("")') + "))"),
])
def test_a_constant_written_in_the_call_is_the_hosts_number(kind, number):
    assert _kind_argument("useGroup = input.bool(true)\n", kind) == number


@pytest.mark.parametrize("declared, stored", [
    ("kind = strategy.oca.cancel", 'kind = std::string("ONE_CANCEL_OTHERS");'),
    ("string kind = strategy.oca.cancel", 'kind = std::string("ONE_CANCEL_OTHERS");'),
    ("kind = useGroup ? strategy.oca.cancel : na",
     'kind = ((useGroup) ? (std::string("ONE_CANCEL_OTHERS")) : (na<std::string>()));'),
    ("kind = if useGroup\n    na\nelse\n    strategy.oca.cancel",
     'kind = std::string("ONE_CANCEL_OTHERS");'),
    (f'kind = input.string(strategy.oca.cancel, "Kind", {OPTIONS})',
     'kind = get_input_string("Kind", std::string("ONE_CANCEL_OTHERS"));'),
    ('kind = input(strategy.oca.cancel, "Kind")',
     'kind = get_input_string("Kind", std::string("ONE_CANCEL_OTHERS"));'),
    ('DEF = strategy.oca.cancel\nkind = input.string(DEF, "Kind")',
     'kind = get_input_string("Kind", std::string("ONE_CANCEL_OTHERS"));'),
], ids=["variable", "typed variable", "choice", "block", "input with options",
        "plain input", "input from a variable"])
def test_a_constant_kept_in_a_variable_is_its_text(declared, stored):
    cpp = _cpp(f"useGroup = input.bool(true)\n{declared}\n", "kind")
    assert re.search(r"\bstd::string kind\b", cpp)
    assert stored in cpp
    # The order reads the text and turns it into the number.
    assert f'std::string("G"), {_conversion("kind")});' in cpp


@pytest.mark.parametrize("word", ["percent", "cash_per_order", "cash_per_contract"])
@pytest.mark.parametrize("value, stored", [
    ("strategy.commission.{}", 'kind = std::string("{}");'),
    ('input.string(strategy.commission.{}, "Kind")',
     'kind = get_input_string("Kind", std::string("{}"));'),
], ids=["variable", "input"])
def test_a_commission_kind_is_its_text_too(value, stored, word):
    # These are the three words that TradingView lists for commission_type
    # when it refuses another text (CE10036).
    cpp = transpile(
        f"{HEADER}kind = {value.format(word)}\n"
        f'if kind == "{word}"\n    strategy.entry("L", strategy.long)\n'
    )
    assert re.search(r"\bstd::string kind\b", cpp)
    assert stored.format(word) in cpp


def test_a_function_takes_a_constant_as_its_text():
    cpp = transpile(
        f"{HEADER}"
        "placeOrder(group) =>\n"
        '    strategy.order("L", strategy.long, qty = 1, stop = 105, oca_name = "G", oca_type = group)\n'
        "placeOrder(strategy.oca.cancel)\n"
    )
    assert re.search(r"\bplaceOrder\w*\(std::string group\)", cpp)
    assert re.search(r'\bplaceOrder\w*\(std::string\("ONE_CANCEL_OTHERS"\)\)', cpp)
    assert f'std::string("G"), {_conversion("group")});' in cpp


@pytest.mark.parametrize("kind, stored", [
    ('input.string("cancel", "Kind")', 'get_input_string("Kind", std::string("cancel"))'),
    # An element of an array changes from bar to bar for TradingView, so it is
    # no kind for an order. Its text is the constant's all the same.
    ("array.from(strategy.oca.none, strategy.oca.cancel).get(1)",
     'std::vector<std::string>{std::string("NONE"), std::string("ONE_CANCEL_OTHERS")}'),
], ids=["input", "array"])
def test_a_text_is_compared_with_the_text_of_a_constant(kind, stored):
    cpp = transpile(
        f"{HEADER}"
        f"kind = {kind}\n"
        "cancels = kind == strategy.oca.cancel\n"
        "if cancels\n"
        '    strategy.entry("L", strategy.long)\n'
    )
    assert stored in cpp
    # The spelling moved, no value did: a text that is only compared is a view.
    assert 'cancels = (kind == std::string_view("ONE_CANCEL_OTHERS"));' in cpp


def test_a_choice_converts_only_the_arm_that_is_a_text():
    argument = _kind_argument(
        'useGroup = input.bool(true)\nchosen = input.string("none", "Kind")\n',
        "useGroup ? strategy.oca.cancel : chosen",
    )
    # strategy.oca.cancel is the host's 1 where it is written.
    assert argument.endswith(f" ? (1) : ({_conversion('chosen')}))")


def test_a_variable_spelled_like_the_temporary_is_still_read():
    argument = _kind_argument('_pf_word = input.string("cancel", "Kind")\n', "_pf_word")
    assert argument == _conversion("pf_safe__pf_word")


_DRIVER = r"""
#include <iostream>

int main() {
    Bar bars[] = {
        {100, 100, 100, 100, 1, 60000LL},
        {100, 100, 85, 100, 1, 120000LL},
        {100, 100, 75, 100, 1, 180000LL},
        {110, 110, 110, 110, 1, 240000LL},
    };
    for (const char* word : {"none", "cancel", "reduce", "Cancel"}) {
        void* strategy = strategy_create(nullptr);
        strategy_set_input(strategy, "Kind", word);
        ReportC report{};
        run_backtest_full(strategy, bars, 4, "1", "1", 0, 4, 1, &report);
        for (int i = 0; i < report.trades_len; ++i) {
            const auto& trade = report.trades[i];
            std::cout << trade.qty << " from " << trade.entry_price
                      << " to " << trade.exit_price << "; ";
        }
        const char* error = strategy_get_last_error(strategy);
        std::cout << (error ? error : "") << '\n';
        report_free(&report);
        strategy_free(strategy);
    }
}
"""


@pytest.mark.parametrize("declared, kind, words", [
    ('chosen = input.string("cancel", "Kind")\n', "chosen", ("none", "cancel", "reduce")),
    # The constants are texts on every way to the order.
    (f'chosen = input.string(strategy.oca.cancel, "Kind", {OPTIONS})\n'
     "held = strategy.oca.reduce\n"
     "handed(group) => group\n"
     "kind = chosen == strategy.oca.reduce ? held : handed(chosen)\n",
     "kind", ("NONE", "ONE_CANCEL_OTHERS", "REDUCE_SIZE")),
], ids=["text", "constants"])
def test_a_text_input_chooses_what_the_group_does(declared, kind, words):
    cpp = transpile(
        '//@version=6\nstrategy("Order groups", initial_capital = 1000000, pyramiding = 2)\n'
        f"{declared}"
        "if bar_index == 0\n"
        f'    strategy.order("Near", strategy.long, qty = 1, limit = 90, oca_name = "G", oca_type = {kind})\n'
        f'    strategy.order("Far", strategy.long, qty = 3, limit = 80, oca_name = "G", oca_type = {kind})\n'
        "if bar_index == 2\n"
        "    strategy.close_all()\n"
    )
    driver = _DRIVER.replace('"none", "cancel", "reduce"',
                             ", ".join(f'"{word}"' for word in words))
    none, cancel, reduce, unknown = run_emitted_tu(
        cpp, driver, opt="-O0", label="order group kinds").splitlines()
    # Bar 1 reaches only 90 and fills Near. Bar 2 reaches 80, where Far stands
    # with 3 units, is gone, or keeps 3 - 1 = 2. All units leave at the open of bar 3, 110.
    assert none.strip() == "1 from 90 to 110; 3 from 80 to 110;"
    assert cancel.strip() == "1 from 90 to 110;"
    assert reduce.strip() == "1 from 90 to 110; 2 from 80 to 110;"
    # The words count with their letters' case. TradingView stops at the first
    # bar that gives another one to an order, with this sentence.
    assert unknown.endswith(
        "Error on bar 0: Invalid value of the 'oca_type' argument ('Cancel') "
        "in the 'strategy.order' function.")


def test_a_missing_kind_stops_the_run_like_an_unknown_word():
    """Recorded on TradingView, for strategy.entry and strategy.order alike:
    oca_type = na ends the run at the call, with the error of an unknown word. An
    empty text is none of the three words either. A kind that is not written stays
    strategy.oca.none, the default."""
    kinds = {
        "entry": ("entry", ", oca_type = na"),
        "order": ("order", ", oca_type = na"),
        "arm": ("order", ', oca_type = chosen == "arm" ? na : strategy.oca.cancel'),
        "variable": ("order", ", oca_type = missing"),
        "empty": ("order", ', oca_type = ""'),
        "unknown": ("order", ", oca_type = chosen"),
        "not written": ("order", ""),
    }
    orders = "".join(
        f'    if chosen == "{word}"\n'
        f'        strategy.{call}("L", strategy.long, qty = 1, limit = 90, oca_name = "G"{kind})\n'
        for word, (call, kind) in kinds.items()
    )
    cpp = transpile(
        '//@version=6\nstrategy("Order groups", initial_capital = 1000000)\n'
        'chosen = input.string("order", "Kind")\n'
        "string missing = na\n"
        "if bar_index == 0\n"
        f"{orders}"
        "if bar_index == 2\n"
        "    strategy.close_all()\n"
    )
    words = ", ".join(f'"{word}"' for word in kinds)
    driver = _DRIVER.replace('"none", "cancel", "reduce", "Cancel"', words)
    lines = run_emitted_tu(cpp, driver, opt="-O0", label="missing group kind").splitlines()
    outcomes = dict(zip(kinds, lines, strict=True))
    # Bar 1 reaches 90 and fills an order that stands. Its unit leaves at the open of bar 3, 110.
    assert outcomes.pop("not written").strip() == "1 from 90 to 110;"
    for word, outcome in outcomes.items():
        shown = word if word == "unknown" else ""
        assert outcome.endswith(
            f"Error on bar 0: Invalid value of the 'oca_type' argument ('{shown}') "
            f"in the 'strategy.{kinds[word][0]}' function.")
        assert "from 90" not in outcome
