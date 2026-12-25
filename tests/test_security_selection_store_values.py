"""A request for a selection whose arm also writes a plain float.

TradingView gives the request the value of the arm that is chosen, and the write happens on the
chart. The float is no ``var``, so it begins at zero on every bar: a bar plots the value of its arm,
and one more where that arm writes.
"""

from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu
from tests._private_fixtures import fixture_path


_IF_FIRST = """\
//@version=6
strategy("store inside the requested selection")
float balance_v = 0.0
chosen = if bar_index % 2 == 0
    balance_v := balance_v + 1
    bar_index * 3
else
    bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, chosen)
plot(got_v + balance_v)
"""

_SWITCH_FIRST = """\
//@version=6
strategy("store inside the requested selection")
float balance_v = 0.0
chosen = switch bar_index % 2
    0 =>
        balance_v := balance_v + 1
        bar_index * 3
    => bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, chosen)
plot(got_v + balance_v)
"""

_SWITCH_ELSE = """\
//@version=6
strategy("store inside the requested selection")
float balance_v = 0.0
chosen = switch bar_index % 2
    0 => bar_index * 3
    =>
        balance_v := balance_v + 1
        bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, chosen)
plot(got_v + balance_v)
"""

_SOURCES = {
    "if_first": _IF_FIRST,
    "switch_first": _SWITCH_FIRST,
    "switch_else": _SWITCH_ELSE,
}
_TAPE = Path(__file__).parent / "fixtures" / "security_selection_store_values.tsv"
_BARS = 96

_FIRST_TIMESTAMP_MS = 1_743_465_600_000
_HOUR_MS = 3_600_000
_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <limits>
#include <vector>

struct Observe : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        const double value = got_v + balance_v;
        std::cout << bar.timestamp << '\t' << value << '\n';
    }
};

int main() {
    std::vector<Bar> bars(bar_count);
    for (int i = 0; i < bar_count; ++i) {
        bars[i] = Bar{100.0, 100.0, 100.0, 100.0, 1.0,
                      first_timestamp_ms + i * hour_ms};
    }
    Observe strategy;
    std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
    strategy.run(bars.data(), bar_count, "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: expected a completed run, got "
                  << strategy.last_error() << '\n';
        return 1;
    }
}
"""


def _plotted(case: str, bar: int) -> int:
    """Three times the number of an even bar, twice that of an odd one. ``switch_else`` writes on
    the odd bars, the two others on the even ones."""
    even = bar % 2 == 0
    writes = even != (case == "switch_else")
    return bar * (3 if even else 2) + writes


@pytest.mark.parametrize("case", tuple(_SOURCES))
def test_the_recorded_plot_follows_the_rule(case):
    lines = fixture_path(_TAPE).read_text(encoding="utf-8").splitlines()
    header, *rows = (line.split("\t") for line in lines if not line.startswith("#"))
    assert header == ["case", "bar_index", "value"]
    recorded = {int(bar): float(value) for name, bar, value in rows if name == case}
    assert len(recorded) == 24  # the hours of a day
    assert recorded == {bar: _plotted(case, bar) for bar in recorded}


@pytest.mark.parametrize("case", tuple(_SOURCES))
def test_security_selection_store_values(case):
    driver = (
        f"constexpr int bar_count = {_BARS};\n"
        f"constexpr long long first_timestamp_ms = {_FIRST_TIMESTAMP_MS}LL;\n"
        f"constexpr long long hour_ms = {_HOUR_MS}LL;\n"
        + _DRIVER
    )
    output = run_emitted_tu(transpile(_SOURCES[case]), driver, opt="-O2", label=case).splitlines()
    observed = [(int(stamp), float(value))
                for stamp, value in (line.split("\t") for line in output)]
    assert observed == [(_FIRST_TIMESTAMP_MS + bar * _HOUR_MS, _plotted(case, bar))
                        for bar in range(_BARS)]
