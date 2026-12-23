"""Runtime pins for generated source-host risk setter behaviour.

The text tests in :mod:`tests.test_source_host_config_codegen` establish the
Pine-to-host argument encoding. These probes compile and run generated C++
against the engine so the host's interpretation of those arguments remains
observable at the strategy boundary.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests.test_runtime_var_initialization import _compile_and_run


_SHORT_ONLY_SOURCE = '''//@version=6
strategy("short-only risk direction", initial_capital=1000,
    default_qty_type=strategy.fixed, default_qty_value=1)
strategy.risk.allow_entry_in(strategy.direction.short)
if bar_index == 0
    strategy.entry("long", strategy.long)
'''


def test_generated_short_only_direction_drops_a_long_entry() -> None:
    cpp = transpile(_SHORT_ONLY_SOURCE)
    driver = r'''
#include <iostream>

int main() {
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 180000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.live_position_size() != 0.0) return 3;
    if (strategy.trade_count() != 0) return 4;
    std::cout << "short-direction-ok\n";
}
'''
    assert _compile_and_run(cpp + driver) == "short-direction-ok\n"


_FIRST_BAR_CAP_SOURCE = '''//@version=6
strategy("first bar position cap", initial_capital=100000,
    default_qty_type=strategy.fixed, default_qty_value=1)
{declaration}if bar_index == 0
    strategy.entry("big", strategy.long, qty=20)
strategy.risk.max_position_size({value})
'''


@pytest.mark.parametrize("declaration,value", [
    ("", "10"),
    ("", "input.float(10)"),
    ("cap = input.float(10)\n", "cap"),
    # (4 + 1) * 2 = 10, through a script variable the function reads.
    ("base = input.float(4)\nunit = base + 1\ncap(k) => unit * k\n", "cap(2)"),
    # The input names the first case: 5 * 2 = 10.
    ('unit = input.float(5)\ncap = switch input.string("low")\n    "low" => unit * 2\n'
     "    => 30.0\n", "cap"),
    # The second of 2 and 2 * 5 = 10.
    ("caps(k) => [k, k * 5]\n[small, large] = caps(2)\n", "large"),
    # "1" and "0" put together read 10.
    ('cap(digits) => str.tonumber(digits + "0")\n', 'cap("1")'),
    ("", "session.regular == session.extended ? 30 : 10"),
], ids=("literal", "input", "input-variable", "function", "switch", "tuple", "text",
        "session-name"))
def test_a_position_cap_below_a_first_bar_entry_holds_for_it(declaration, value) -> None:
    cpp = transpile(_FIRST_BAR_CAP_SOURCE.format(declaration=declaration, value=value))
    driver = r'''
#include <iostream>

int main() {
    // TradingView opens 10 here: the entry asks for 20 on the first bar, and
    // the cap of 10 written below it holds from that bar. It fills at bar 1.
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 180000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.live_position_size() != 10.0) return 3;
    std::cout << "first-bar-cap-ok\n";
}
'''
    assert _compile_and_run(cpp + driver) == "first-bar-cap-ok\n"


_FIRST_BAR_FILL_CAP_SOURCE = '''//@version=6
strategy("first bar fill cap", process_orders_on_close=true, pyramiding=2,
    default_qty_type=strategy.fixed, default_qty_value=1)
if bar_index == 0
    strategy.entry("A", strategy.long)
    strategy.entry("B", strategy.long)
strategy.risk.max_intraday_filled_orders(1)
'''


def test_a_fill_cap_below_first_bar_entries_closes_them() -> None:
    cpp = transpile(_FIRST_BAR_FILL_CAP_SOURCE)
    driver = r'''
#include <iostream>

int main() {
    // Derived from the rule, not recorded. Both entries fill at bar 0's close.
    // The cap of 1 is in force there: 2 filled orders reach it, so it closes
    // the position, 1 + 1 - 2 = 0 units, one closed trade for each entry.
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 180000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 3);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.live_position_size() != 0.0) return 3;
    if (strategy.trade_count() != 2) return 4;
    std::cout << "first-bar-fill-cap-ok\n";
}
'''
    assert _compile_and_run(cpp + driver) == "first-bar-fill-cap-ok\n"


_DRAWDOWN_LIMITS_SOURCE = '''//@version=6
strategy("two drawdown limits", initial_capital=10000,
    default_qty_type=strategy.fixed, default_qty_value=10)
strategy.risk.max_drawdown(10, strategy.percent_of_equity)
strategy.risk.max_drawdown(500, strategy.cash)
if bar_index == 0
    strategy.entry("loss", strategy.long)
if bar_index == 1
    strategy.close("loss")
if bar_index == 3
    strategy.entry("after", strategy.long)
'''


def test_generated_tighter_cash_drawdown_limit_blocks_reentry() -> None:
    cpp = transpile(_DRAWDOWN_LIMITS_SOURCE)
    driver = r'''
#include <iostream>

int main() {
    // Both limits apply. At peak equity of 10,000, 10% is 1,000, so the
    // 500 cash limit is tighter. The entry fills at 100 on bar 1 and the
    // close at 40 on bar 2 loses 10 * (100 - 40) = 600. That stops trading
    // on bar 2, leaving one closed trade and no fill for bar 3's entry.
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{40.0, 40.0, 40.0, 40.0, 1.0, 180000},
        Bar{40.0, 40.0, 40.0, 40.0, 1.0, 240000},
        Bar{40.0, 40.0, 40.0, 40.0, 1.0, 300000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 5);
    if (!strategy.last_error().empty()) return 2;
    if (strategy.trade_count() != 1) return 3;
    if (strategy.live_position_size() != 0.0) return 4;
    std::cout << "drawdown-halt-ok\n";
}
'''
    assert _compile_and_run(cpp + driver) == "drawdown-halt-ok\n"


def test_a_drawdown_limit_with_another_word_for_its_type_has_no_effect() -> None:
    limits = '''strategy.risk.max_drawdown(10, strategy.percent_of_equity)
strategy.risk.max_drawdown(500, strategy.cash)
'''
    assert limits in _DRAWDOWN_LIMITS_SOURCE
    cpp = transpile(_DRAWDOWN_LIMITS_SOURCE.replace(
        limits, 'strategy.risk.max_drawdown(500, input.string("abc"))\n'))
    driver = r'''
#include <iostream>

int main() {
    // TradingView trades on as without the rule. The entry fills at 100 on
    // bar 1 and the close at 40 on bar 2 loses 10 * (100 - 40) = 600, which is
    // more than the 500. Bar 3's entry still fills on bar 4: 10 units are held.
    Bar bars[] = {
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000},
        Bar{100.0, 100.0, 100.0, 100.0, 1.0, 120000},
        Bar{40.0, 40.0, 40.0, 40.0, 1.0, 180000},
        Bar{40.0, 40.0, 40.0, 40.0, 1.0, 240000},
        Bar{40.0, 40.0, 40.0, 40.0, 1.0, 300000},
    };
    GeneratedStrategy strategy;
    strategy.run(bars, 5);
    std::cout << strategy.last_error() << strategy.trade_count() << ' '
              << strategy.live_position_size();
}
'''
    assert _compile_and_run(cpp + driver) == "1 10"


def test_another_word_for_the_direction_stops_the_run() -> None:
    cpp = transpile('''//@version=6
strategy("direction from an input")
strategy.risk.allow_entry_in(input.string("Long"))
''')
    driver = r'''
#include <iostream>

int main() {
    Bar bar{100.0, 100.0, 100.0, 100.0, 1.0, 60000};
    GeneratedStrategy strategy;
    strategy.run(&bar, 1);
    std::cout << strategy.last_error();
}
'''
    # TradingView's own sentence: the script calculates no bar.
    assert _compile_and_run(cpp + driver) == (
        "Invalid value of the 'value' argument ('Long') in the "
        "'strategy.risk.allow_entry_in' function."
    )
