"""The kind of an order group is a text, and becomes the host's number at the order.

A constant is its own text: strategy.oca.cancel is "cancel". The numbers are the
ones the emitter has always given to strategy.oca.none, strategy.oca.cancel and
strategy.oca.reduce: 0, 1 and 2.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("Order groups")\n'
OPTIONS = "options = [strategy.oca.none, strategy.oca.cancel, strategy.oca.reduce]"


def _conversion(text: str, name: str = "_pf_oca_type") -> str:
    return (
        f"([&]() -> int {{ const std::string {name} = ({text}); "
        f"if ({name}.empty()) return 0; "
        f'if ({name} == std::string("none")) return 0; '
        f'if ({name} == std::string("cancel")) return 1; '
        f'if ({name} == std::string("reduce")) return 2; '
        'throw std::invalid_argument("Unknown order group kind"); }())'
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
    ("", '"reduce"', 'std::string("reduce")'),
], ids=["input", "function", "written"])
def test_a_text_kind_is_converted_at_the_order(call, declared, kind, text):
    assert _kind_argument(declared, kind, call) == _conversion(text)


@pytest.mark.parametrize("kind, number", [
    ("strategy.oca.cancel", "1"),
    ("useGroup ? strategy.oca.reduce : strategy.oca.none", "((useGroup) ? (2) : (0))"),
    ("useGroup ? strategy.oca.cancel : na", "((useGroup) ? (1) : (na<double>()))"),
])
def test_a_constant_written_in_the_call_is_the_hosts_number(kind, number):
    assert _kind_argument("useGroup = input.bool(true)\n", kind) == number


@pytest.mark.parametrize("declared, stored", [
    ("kind = strategy.oca.cancel", 'kind = std::string("cancel");'),
    ("string kind = strategy.oca.cancel", 'kind = std::string("cancel");'),
    ("kind = useGroup ? strategy.oca.cancel : na",
     'kind = ((useGroup) ? (std::string("cancel")) : (na<std::string>()));'),
    ("kind = if useGroup\n    na\nelse\n    strategy.oca.cancel", 'kind = std::string("cancel");'),
    ("kind = array.from(strategy.oca.none, strategy.oca.cancel).get(1)",
     'std::vector<std::string>{std::string("none"), std::string("cancel")}'),
    (f'kind = input.string(strategy.oca.cancel, "Kind", {OPTIONS})',
     'kind = get_input_string("Kind", std::string("cancel"));'),
    ('kind = input(strategy.oca.cancel, "Kind")',
     'kind = get_input_string("Kind", std::string("cancel"));'),
    ('DEF = strategy.oca.cancel\nkind = input.string(DEF, "Kind")',
     'kind = get_input_string("Kind", std::string("cancel"));'),
], ids=["variable", "typed variable", "choice", "block", "array", "input with options",
        "plain input", "input from a variable"])
def test_a_constant_kept_in_a_variable_is_its_text(declared, stored):
    cpp = _cpp(f"useGroup = input.bool(true)\n{declared}\n", "kind")
    assert re.search(r"\bstd::string kind\b", cpp)
    assert stored in cpp
    # The order reads the text and turns it into the number.
    assert f'std::string("G"), {_conversion("kind")});' in cpp


def test_a_function_takes_a_constant_as_its_text():
    cpp = transpile(
        f"{HEADER}"
        "placeOrder(group) =>\n"
        '    strategy.order("L", strategy.long, qty = 1, stop = 105, oca_name = "G", oca_type = group)\n'
        "placeOrder(strategy.oca.cancel)\n"
    )
    assert re.search(r"\bplaceOrder\w*\(std::string group\)", cpp)
    assert re.search(r'\bplaceOrder\w*\(std::string\("cancel"\)\)', cpp)
    assert f'std::string("G"), {_conversion("group")});' in cpp


def test_a_text_is_compared_with_the_text_of_a_constant():
    cpp = transpile(
        f"{HEADER}"
        'kind = input.string("cancel", "Kind")\n'
        "cancels = kind == strategy.oca.cancel\n"
        "if cancels\n"
        '    strategy.entry("L", strategy.long)\n'
    )
    assert 'cancels = (kind == std::string("cancel"));' in cpp


def test_a_choice_converts_only_the_arm_that_is_a_text():
    argument = _kind_argument(
        'useGroup = input.bool(true)\nchosen = input.string("none", "Kind")\n',
        "useGroup ? strategy.oca.cancel : chosen",
    )
    # strategy.oca.cancel is the host's 1 where it is written.
    assert argument.endswith(f" ? (1) : ({_conversion('chosen')}))")


def test_a_variable_spelled_like_the_temporary_is_still_read():
    argument = _kind_argument('_pf_oca_type = input.string("cancel", "Kind")\n', "_pf_oca_type")
    assert argument == _conversion("_pf_oca_type", name="_pf_oca_type__pf2")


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


@pytest.mark.parametrize("declared, kind", [
    ('chosen = input.string("cancel", "Kind")\n', "chosen"),
    # The constants are texts on every way to the order, and na means no group.
    (f'chosen = input.string(strategy.oca.cancel, "Kind", {OPTIONS})\n'
     "held = strategy.oca.reduce\n"
     "handed(group) => group\n"
     "kind = chosen == strategy.oca.none ? na : chosen == strategy.oca.reduce ? held : handed(chosen)\n",
     "kind"),
], ids=["text", "constants"])
def test_a_text_input_chooses_what_the_group_does(declared, kind):
    cpp = transpile(
        '//@version=6\nstrategy("Order groups", initial_capital = 1000000, pyramiding = 2)\n'
        f"{declared}"
        "if bar_index == 0\n"
        f'    strategy.order("Near", strategy.long, qty = 1, limit = 90, oca_name = "G", oca_type = {kind})\n'
        f'    strategy.order("Far", strategy.long, qty = 3, limit = 80, oca_name = "G", oca_type = {kind})\n'
        "if bar_index == 2\n"
        "    strategy.close_all()\n"
    )
    none, cancel, reduce, unknown = run_emitted_tu(
        cpp, _DRIVER, opt="-O0", label="order group kinds").splitlines()
    # Bar 1 reaches only 90 and fills Near. Bar 2 reaches 80, where Far stands
    # with 3 units, is gone, or keeps 3 - 1 = 2. All units leave at the open of bar 3, 110.
    assert none.strip() == "1 from 90 to 110; 3 from 80 to 110;"
    assert cancel.strip() == "1 from 90 to 110;"
    assert reduce.strip() == "1 from 90 to 110; 2 from 80 to 110;"
    # The words are Pine's own, small letters included. Any other word stops the run.
    assert unknown.endswith("Unknown order group kind")
