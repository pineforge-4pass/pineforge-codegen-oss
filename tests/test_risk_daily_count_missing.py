"""A daily risk count or a risk limit that is missing stays missing.

``strategy.risk.max_intraday_filled_orders`` and ``max_cons_loss_days`` take a
whole number. A missing ``double`` cast straight to ``int`` is undefined in
C++: it gives 0 on arm64, and the run stops on a count of 0. The other limits
take a ``double``. A missing ``int`` cast straight to it is a large negative
number.
"""

from __future__ import annotations

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import na_preserving_int_cast
from tests._compile import run_emitted_tu


# syminfo.employees is a double, and na on a symbol that has none.
_EMPLOYEES = 'get_syminfo_metadata("employees")'


@pytest.mark.parametrize("risk", ["max_intraday_filled_orders", "max_cons_loss_days"])
@pytest.mark.parametrize("argument, written", [
    ("syminfo.employees", na_preserving_int_cast(_EMPLOYEES)),
    ("na", "na<int>()"),
])
def test_a_missing_count_is_passed_on_as_missing(risk, argument, written):
    cpp = transpile(f'//@version=6\nstrategy("count")\nstrategy.risk.{risk}({argument})\n')
    assert f"set_pine_risk_{risk}({written});" in cpp


# Flat bars at 100 on one day. The script holds one unit and gives it back on
# the next bar, for as long as the day's limit lets it trade.
_SCRIPT = '''//@version=6
strategy("daily count", default_qty_type=strategy.fixed, default_qty_value=1)
if strategy.position_size == 0
    strategy.entry("L", strategy.long)
else
    strategy.close("L")
strategy.risk.{risk}({count})
'''

# Prints "entry bar:exit bar" for each closed trade; a stopped run exits 1.
_DRIVER = r'''
#include <iostream>

int main() {
    Bar bars[] = {
        {100, 100, 100, 100, 1, 60000LL},  {100, 100, 100, 100, 1, 120000LL},
        {100, 100, 100, 100, 1, 180000LL}, {100, 100, 100, 100, 1, 240000LL},
        {100, 100, 100, 100, 1, 300000LL}, {100, 100, 100, 100, 1, 360000LL},
    };
    void* strategy = strategy_create(nullptr);
    ReportC report{};
    run_backtest(strategy, bars, 6, &report);
    const char* error = strategy_get_last_error(strategy);
    if (error && *error) {
        std::cout << error;
        return 1;
    }
    for (int i = 0; i < report.trades_len; ++i)
        std::cout << report.trades[i].entry_bar_index << ':'
                  << report.trades[i].exit_bar_index << '\n';
    report_free(&report);
    strategy_free(strategy);
}
'''


def _trades(count: str, risk: str = "max_intraday_filled_orders") -> list[str]:
    cpp = transpile(_SCRIPT.format(risk=risk, count=count))
    return run_emitted_tu(cpp, _DRIVER, opt="-O2", label=f"{risk}({count})").split()


def test_a_missing_daily_order_count_is_one_order_a_day():
    one = _trades("1")
    # One order a day: the entry uses it up, so there is one trade. Three
    # orders a day are entry, exit, entry: two trades.
    assert (len(one), len(_trades("3"))) == (1, 2)
    assert _trades("syminfo.employees") == one


def test_a_daily_order_count_with_a_fraction_drops_it():
    # 2.5 is 2 orders a day: entry and exit. TradingView takes a quotient
    # of two whole numbers for a whole number.
    two = _trades("5 / 2")
    assert len(two) == 1
    assert two == _trades("2")


def test_a_missing_losing_day_count_does_not_stop_the_run():
    # _trades fails on a run that ends with an error.
    _trades("syminfo.employees", "max_cons_loss_days")


# The limits that take a double, each with the rest of its arguments.
_LIMITS = {
    "max_position_size": "",
    "max_drawdown": ", strategy.cash",
    "max_intraday_loss": ", strategy.cash",
}


def test_a_missing_whole_number_limit_is_passed_on_like_na():
    # A var int is stored as a whole number, also while it holds na.
    cpp = transpile('//@version=6\nstrategy("limits")\nvar int none = na\n' + "".join(
        f"strategy.risk.{limit}({value}{rest})\n"
        for value in ("na", "int(na)", "none") for limit, rest in _LIMITS.items()))
    # The calls at their own lines. The run's setup makes the same ones before
    # the first bar, with another name for the variable.
    passed = re.findall(r"set_pine_risk_max_\w+\((.*?)(?:, false)?\);$",
                        cpp[cpp.index("    void on_source_bar("):], re.MULTILINE)
    # Work out what each call passes on, where the script's variable is known.
    checks = "\n".join(f"        std::cout << is_na({value});" for value in passed)
    driver = f'''
#include <iostream>

struct Probe : GeneratedStrategy {{
    void print() {{
{checks}
    }}
}};

int main() {{ Probe().print(); }}
'''
    # Three limits with each of na, int(na) and the variable: nine missing values.
    assert run_emitted_tu(cpp, driver, opt="-O0", label="missing limits") == "1" * 9
