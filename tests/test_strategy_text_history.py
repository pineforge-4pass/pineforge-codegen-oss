"""The history of a text that the strategy reports is itself a text.

The engine lends the name of the position's last entry (``position_entry_name_text()``),
the empty text while no position is open. The history keeps a text of its own:
``[1]`` is the value of one bar earlier.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


@pytest.mark.parametrize("member, value", [
    ("position_entry_name", "position_entry_name_text()"),
    ("account_currency", 'std::string("USD")'),
])
def test_the_store_keeps_the_text_itself(member, value):
    cpp = transpile(
        '//@version=6\nstrategy("Text history", currency = currency.USD)\n'
        f'if strategy.{member}[1] == "USD"\n    strategy.close_all()\n'
    )
    store = f"_strat_{member}"
    assert f"    Series<std::string> {store};" in cpp
    assert f"if (history_advances_new_bar()) {store}.push({value});" in cpp
    assert f"else {store}.update({value});" in cpp


_DRIVER = r"""
#include <iostream>

int main() {
    Bar bars[] = {
        {100, 100, 100, 100, 1, 60000LL},
        {100, 100, 100, 100, 1, 120000LL},
        {100, 100, 100, 100, 1, 180000LL},
        {100, 100, 100, 100, 1, 240000LL},
        {100, 100, 100, 100, 1, 300000LL},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 5);
    std::cout << strategy.seen << strategy.last_error() << '\n';
}
"""


@pytest.mark.parametrize("reading", [
    "string before = strategy.position_entry_name[1]",
    'before = strategy.position_entry_name[1] == "Up" ? "Up" : '
    'strategy.position_entry_name[1] == "Down" ? "Down" : ""',
    "before = strategy.position_entry_name[1]",
    'before = "" + strategy.position_entry_name[1]',
], ids=["declared text", "comparison", "undeclared type", "joined text"])
def test_a_script_reads_the_entry_name_of_the_bar_before(reading):
    cpp = transpile(
        '//@version=6\nstrategy("Text history", initial_capital = 1000000)\n'
        "if bar_index == 0\n"
        '    strategy.entry("Up", strategy.long, qty = 1)\n'
        "if bar_index == 2\n"
        '    strategy.entry("Down", strategy.short, qty = 1)\n'
        f"{reading}\n"
        'var string seen = ""\n'
        'seen := seen + before + "/"\n'
    )
    # Up opens on bar 1 and Down takes its place on bar 3, so the names of the
    # five bars are "", Up, Up, Down, Down. One bar earlier than bar 0 is nothing.
    assert run_emitted_tu(
        cpp, _DRIVER, opt="-O0", label="strategy text history") == "//Up/Up/Down/\n"
