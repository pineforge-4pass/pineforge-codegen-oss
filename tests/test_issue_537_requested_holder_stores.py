# Expected values are derived from Pine semantics, not captured on TradingView.
# See tests/fixtures/request_replay_tv/README.md (R-F) for TradingView's value rule.

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_PINE = """//@version=6
strategy("Requested selection stores")
var string txt = ""
var int k = 0
k := if close > open
    txt := str.tostring(close)
    1
else
    0
x = if close < open
    txt := "down"
    1
else
    0
h() => str.length(txt[2])
v = request.security(syminfo.tickerid, "240", h())
plot(v)
"""

_FALLING_STORE = """x = if close < open
    txt := "down"
    1
else
    0
"""

_PINE_CURRENT_WITH_OTHER_HISTORY = """//@version=6
strategy("Requested current selection store with separate string history")
var string txt = ""
string other = str.tostring(close)
""" + _FALLING_STORE + """\
h() => str.length(txt) + str.length(other[1])
v = request.security(syminfo.tickerid, "240", h())
plot(v)
"""

_START = 1_743_465_600_000
_CHART_MS = 15 * 60_000
_REQUEST_MS = 16 * _CHART_MS
# Requested open, close of the first twelve children, and the final four closes.
# Children 12 through 14 fall, rise, fall, and rise in successive pairs
# of periods, independently of the direction of the requested bars.
_PERIODS = (
    (5, 9000, (8999, 8998, 8997, 7)),
    (50, 9001, (9000, 8999, 8998, 42)),
    (300, 90000, (90001, 90002, 90003, 316)),
    (400, 90000, (90001, 90002, 90003, 400)),
    (50, 800, (799, 798, 797, 73)),
    (80, 801, (800, 799, 798, 61)),
    (10000, 100, (101, 102, 103, 23456)),
    (40, 100, (101, 102, 103, 40)),
)

_DRIVER = r"""
#include <iostream>
#include <vector>

struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (id == 0 && complete)
            std::cout << bar.timestamp << ' ' << bar.open << ' ' << bar.close
                      << ' ' << _req_sec_0 << '\n';
    }
};

int main() {
    Observer strategy;
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


def _chart_bars():
    bars = []
    for period, (open_, plateau, tail) in enumerate(_PERIODS):
        for child, close in enumerate((plateau,) * 12 + tail):
            timestamp = _START + period * _REQUEST_MS + child * _CHART_MS
            high, low = max(open_, close), min(open_, close)
            bars.append(f"Bar{{{open_}, {high}, {low}, {close}, 1, {timestamp}LL}}")
            open_ = close
    # Include the first chart bar after the last completed requested bar.
    bars.append(f"Bar{{40, 40, 40, 40, 1, {_START + len(_PERIODS) * _REQUEST_MS}LL}}")
    return ",\n".join(bars)


@pytest.mark.parametrize(("source", "expected"), (
    pytest.param(_PINE, (0, 0, 1, 4, 3, 3, 2, 4), id="both-stores-history"),
    pytest.param(_PINE.replace("txt[2]", "txt"), (1, 4, 3, 3, 2, 4, 5, 5),
                 id="both-stores-current"),
    pytest.param(_PINE.replace(_FALLING_STORE, ""), (0, 0, 1, 1, 3, 3, 2, 2),
                 id="rising-store-history"),
    # A current selection store still replays when the request reads another string's history.
    pytest.param(_PINE_CURRENT_WITH_OTHER_HISTORY, (0, 5, 6, 7, 7, 6, 6, 9),
                 id="current-store-with-other-history"),
))
def test_requested_selection_stores(source, expected):
    output = run_emitted_tu(
        transpile(source), _DRIVER.replace("BARS", _chart_bars()),
        opt="-O2", label="requested selection stores",
    )
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == len(expected) and all(len(row) == 4 for row in rows), (
        f"NOT COMPARED: expected {len(expected)} completed rows with four fields; got {rows}"
    )
    observed_bars = [(int(t), float(o), float(c)) for t, o, c, _ in rows]
    wanted_bars = [
        (_START + i * _REQUEST_MS, open_, tail[-1])
        for i, (open_, _, tail) in enumerate(_PERIODS)
    ]
    assert observed_bars == wanted_bars, (
        f"NOT COMPARED: completed bars {observed_bars}, expected {wanted_bars}"
    )
    # With lookahead off the result at the next period's first chart bar is
    # the result of this completed bar. The first period has no closed bar.
    actual = tuple(float(value) for _, _, _, value in rows)
    assert actual == expected, (
        f"first chart bars of periods 1–{len(expected)}: {actual}, expected {expected}"
    )
