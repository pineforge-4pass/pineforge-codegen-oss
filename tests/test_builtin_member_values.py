"""Read built-in members from the generated strategy on three historical bars, and on two live ones after them."""

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


_DRIVER = r"""
#include <iostream>

struct Readings : GeneratedStrategy {
    void on_source_bar(const pineforge::Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << @MEMBERS@ << '\n';
    }
};

int main() {
    pineforge::Bar bars[5];
    for (int i = 0; i < 5; ++i)
        bars[i] = {10, 11, 9, 10, 1, 1704067200000LL + i * 60000LL};
    Readings strategy;
    @RUN@
    if (strategy.last_run_status() != 0 || !strategy.last_error().empty()) {
        std::cerr << "NOT COMPARED: expected status=0 and no error, got status="
                  << strategy.last_run_status() << " error=" << strategy.last_error() << '\n';
        return 1;
    }
}
"""


_HISTORY = 'strategy.run(bars, 3, "1", "1");'
_LIVE = """strategy.stream_begin(bars, 3, "1", "1");
    strategy.stream_push_bar(bars[3]);
    strategy.stream_push_bar(bars[4]);
    strategy.stream_end();"""


def _rows(expressions, *, plots="", live=False):
    source = '//@version=6\nstrategy("Member values")\n'
    names = []
    for i, expr in enumerate(expressions):
        name = f"observed{i}"
        names.append(name)
        source += f"{name} = {expr}\n"
    driver = _DRIVER.replace("@MEMBERS@", " << '|' << ".join(names)).replace("@RUN@", _LIVE if live else _HISTORY)
    output = run_emitted_tu(transpile(source + plots), driver, opt="-O0", label=expressions[0])
    rows = [tuple(line.split("|")) for line in output.splitlines()]
    widths = [len(row) for row in rows]
    expected = [len(expressions)] * (5 if live else 3)
    assert widths == expected, f"NOT COMPARED: expected fields per bar {expected}, got {widths}"
    return rows


def test_session_names():
    rows = _rows(("session.regular", "session.extended"))
    assert rows == [("regular", "extended")] * 3


def test_historical_bar_states():
    rows = _rows((
        "barstate.ishistory", "barstate.isnew", "barstate.isconfirmed",
        "barstate.isrealtime", "barstate.isfirst", "barstate.islastconfirmedhistory",
    ))
    first, middle, last = [tuple(map(int, row)) for row in rows]
    assert first == (1, 1, 1, 0, 1, 0)
    assert middle == (1, 1, 1, 0, 0, 0)
    assert last[:5] == (1, 1, 1, 0, 0)


def test_bar_states_of_a_live_run():
    rows = _rows((
        "barstate.ishistory", "barstate.isrealtime", "barstate.islast", "barstate.islastconfirmedhistory",
        "barstate.isfirst", "barstate.isnew", "barstate.isconfirmed",
    ), live=True)
    # By the Pine reference. The warmup is history, and its last bar is the one before the first
    # realtime bar. Each new bar is realtime and the chart's last one. On closed bars the script runs
    # once on a bar, so that run is the first and the last.
    assert [tuple(map(int, row)) for row in rows] == [
        (1, 0, 0, 0, 1, 1, 1),
        (1, 0, 0, 0, 0, 1, 1),
        (1, 0, 0, 1, 0, 1, 1),
        (0, 1, 1, 0, 0, 1, 1),
        (0, 1, 1, 0, 0, 1, 1),
    ]


def test_weekday_numbers():
    rows = _rows((
        "dayofweek.sunday", "dayofweek.monday", "dayofweek.tuesday", "dayofweek.wednesday",
        "dayofweek.thursday", "dayofweek.friday", "dayofweek.saturday",
    ))
    assert [tuple(map(int, row)) for row in rows] == [(1, 2, 3, 4, 5, 6, 7)] * 3


def test_adjustment_strings():
    rows = _rows(("adjustment.none", "adjustment.splits", "adjustment.dividends"))
    assert rows == [("none", "splits", "dividends")] * 3


def test_plot_display_sets():
    choices = (
        "display.all", "display.none", "display.pane", "display.data_window",
        "display.price_scale", "display.status_line", "display.pine_screener",
        "display.all - display.status_line",
    )
    plots = "".join(f"plot(close, display = {choice})\n" for choice in choices)
    for row in _rows(choices, plots=plots):
        full, empty, pane, data, scale, status, screener, rest = map(int, row)
        # Derived, not measured: the bit positions are internal to the adapter.
        assert (empty, pane, data, scale, status, screener) == (0, 2, 1, 8, 4, 16)
        assert full == pane | data | scale | status | screener
        assert rest == pane | data | scale | screener
