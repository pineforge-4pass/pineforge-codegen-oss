"""``ta.lowest`` / ``ta.highest`` / ``ta.highestbars`` in an ``if`` block stop
on their first call when the length is zero or less.

A direct ``x := ta.lowest(source, length)`` in the then-body of a top-level
``if`` is declared with the engine's checked fixed-length type, like the same
call as a top-level declaration (tests/test_ta_fixed_length_checks.py, whose
rows are not changed here): the type goes by the function and its length, not
by the place.

TradingView stops the run on the bar where the call first executes: "Invalid
value of the 'length' argument (0) in the 'lowest' function. It must be > 0.",
with the value the script passed and the function it called. It refuses no such
call at compile time, a constant length included. The engine's
``pineforge/source/pine_ta_length.hpp`` states it for ta.highest, ta.lowest,
ta.highestbars and ta.lowestbars alike: "TradingView compiles each of these
calls with a constant or an input length of 0 and stops the run on the bar
where the call first executes; no call computes".

The rows are the four cases of the measured table in this place (a constant 0,
a constant -1, an input whose default is 0, and ``ta.highest`` with a constant
0) and ``ta.highestbars`` with a constant 0 behind a ``simple`` name. The tests
run the emitted translation unit on eight invented bars, with the call first
reached on the third one, so that a stop on the first call is told apart from
a stop on the first bar. No row is a value recorded on TradingView: a stop is
compared with the engine's text for the call.
"""

import json
import re
from typing import NamedTuple

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


BARS = 8
# The bar_index of the first call: the third bar.
FIRST_CALL = 2


class Case(NamedTuple):
    name: str      # the row's name
    function: str  # the Pine function, without its namespace
    source: str    # the bar value the call reads
    length: str    # the length as the call spells it
    declared: str  # the script lines that declare the length, or ""
    fixed: str     # the type the site is declared with
    shown: str     # the value the stop's text shows


_LENGTH_INPUT = 'lengthInput = input.int(0, "Length")\n'
_CASES = (
    Case("lowest-constant-zero", "lowest", "low", "0", "",
         "pineforge::source::PineFixedLowest", "0"),
    Case("lowest-constant-negative", "lowest", "low", "-1", "",
         "pineforge::source::PineFixedLowest", "-1"),
    Case("lowest-input-zero", "lowest", "low", "lengthInput", _LENGTH_INPUT,
         "pineforge::source::PineFixedLowest", "0"),
    Case("highest-constant-zero", "highest", "high", "0", "",
         "pineforge::source::PineFixedHighest", "0"),
    # The engine's header, quoted above, names this function too.
    Case("highestbars-simple-zero", "highestbars", "high", "lengthSimple",
         "simple int lengthSimple = 0\n",
         "pineforge::source::PineFixedHighestBars", "0"),
)
_CASE_ROWS = tuple(pytest.param(case, id=case.name) for case in _CASES)


def _script(case):
    """The call in an ``if`` block, first reached on the third bar, between
    two counters; ``present`` counts the bars on which it answered."""
    return (
        '//@version=6\nstrategy("execution-window length checks")\n'
        + case.declared
        + "var int visited = 0\nvar int completed = 0\nvar int present = 0\n"
        + "visited += 1\n"
        + "float winValue = na\n"
        + f"if bar_index >= {FIRST_CALL}\n"
        + f"    winValue := ta.{case.function}({case.source}, {case.length})\n"
        + "if not na(winValue)\n"
        + "    present += 1\n"
        + "completed += 1\n"
        + "plot(winValue + visited + completed + present)\n"
    )


def _assert_declared_type(cpp, case):
    """The one object of the call has the function's checked fixed-length
    type: the precondition of every row."""
    kinds = re.findall(rf"^\s*(\S.*?)\s+_ta_{case.function}_\w+;$", cpp, re.M)
    assert kinds == [case.fixed], (
        f"NOT COMPARED: ta.{case.function} members;"
        f" expected={[case.fixed]}, actual={kinds}"
    )


# The host owns the lifecycle: run() admits the bars, prepares the script
# once and dispatches every bar to on_source_bar. Both of its overloads are
# run: the bare one, which offers a precalculated route (this script has none:
# a call that a bar can skip is never precalculated), and the one with a
# timeframe. The host records a stop the script raises instead of rethrowing
# it, so the driver prints the failure record of every run; one handle runs
# once.
_DRIVER = r"""
#include <cstddef>
#include <iostream>
#include <pineforge/run_failure.hpp>

// Eight invented one-minute bars: open, high, low, close, volume.
static const double window_len_bars[][5] = {
    {9, 12, 8, 10, 100}, {10, 13, 9, 12, 140}, {12, 15, 11, 14, 90},
    {14, 14, 10, 11, 210}, {11, 12, 7, 8, 160}, {8, 9, 5, 6, 120},
    {6, 11, 6, 10, 180}, {10, 16, 9, 15, 75},
};
constexpr int window_len_count = 8;

// Counts the host's own per-bar calls that return. A bar the script stops on
// is not counted: the stop leaves the generated callback first.
struct RecordingStrategy : GeneratedStrategy {
    int recorded = 0;
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        ++recorded;
    }
};

struct WindowLenCase {
    const char* name;
    const char* length;  // the "Length" input; null keeps the script's own
};

int main() {
    static const WindowLenCase cases[] = {
CASE_ROWS
    };
    Bar bars[window_len_count];
    for (int i = 0; i < window_len_count; ++i)
        bars[i] = {window_len_bars[i][0], window_len_bars[i][1], window_len_bars[i][2],
                   window_len_bars[i][3], window_len_bars[i][4],
                   1743465600000LL + i * 60000LL};
    for (const WindowLenCase& item : cases) {
        for (bool bare : {true, false}) {
            RecordingStrategy strategy;
            if (item.length) strategy.set_input("Length", item.length);
            if (bare) strategy.run(bars, window_len_count);
            else strategy.run(bars, window_len_count, "1", "1");
            const auto state = strategy.native_state();
            std::cout << "CASE " << item.name << (bare ? " bare" : " timeframe") << "\n"
                      << "STATUS " << strategy.last_run_status() << "\n"
                      << "NAME " << pineforge::run_failure_code_of(strategy) << "\n"
                      << "ARGS " << pineforge::run_failure_args_of(strategy) << "\n"
                      << "CALLBACK "
                      << (state.kind == pineforge::NativeLifecycleKind::Failed &&
                          state.failure.code == pineforge::NativeFailureCode::CallbackException)
                      << "\n"
                      << "VISITED " << strategy.visited << "\n"
                      << "COMPLETED " << strategy.completed << "\n"
                      << "RECORDED " << strategy.recorded << "\n"
                      << "PRESENT " << strategy.present << "\n"
                      << "TEXT " << strategy.last_error() << "\n";
        }
    }
    return 0;
}
"""
_KEYS = (
    "CASE", "STATUS", "NAME", "ARGS", "CALLBACK", "VISITED", "COMPLETED",
    "RECORDED", "PRESENT", "TEXT",
)
_ROUTES = ("bare", "timeframe")


def _cpp_text(value):
    return "nullptr" if value is None else f'"{value}"'


def _hosted_rows(cpp, runs, *, label):
    """Run every run on both overloads; one row per run, keyed by
    ``"<run> bare"`` / ``"<run> timeframe"``. A run is
    ``(name, "Length" input)``."""
    rows_cpp = "".join(
        f'        {{"{name}", {_cpp_text(length)}}},\n' for name, length in runs
    )
    driver = _DRIVER.replace("CASE_ROWS\n", rows_cpp)
    output = run_emitted_tu(cpp, driver, opt="-O0", label=label)
    print(output, end="")
    lines = output.splitlines()
    assert len(lines) == len(_KEYS) * len(_ROUTES) * len(runs), output
    rows = {}
    for start in range(0, len(lines), len(_KEYS)):
        row = {}
        for expected, line in zip(_KEYS, lines[start:start + len(_KEYS)]):
            key, _separator, value = line.partition(" ")
            assert key == expected, output
            row[key] = value
        assert row["CASE"] not in rows, output
        rows[row["CASE"]] = row
    assert set(rows) == {
        f"{name} {route}" for name, _length in runs for route in _ROUTES
    }, output
    return rows


def _assert_stopped(row, case):
    """The run stopped inside the script callback of the bar that first
    reaches the call, at the call: the bars before it completed, the statement
    before the call ran on that bar, the ones after it did not, and the call
    never answered. The text is the engine's for the call, with the value the
    script passed."""
    expected = {
        "STATUS": "1",
        "NAME": "pine_invalid_argument",
        "CALLBACK": "1",
        "VISITED": str(FIRST_CALL + 1),
        "COMPLETED": str(FIRST_CALL),
        "RECORDED": str(FIRST_CALL),
        "PRESENT": "0",
        "TEXT": (
            f"Error on bar {FIRST_CALL}: Invalid value of the 'length' argument"
            f" ({case.shown}) in the '{case.function}' function. It must be > 0."
        ),
    }
    assert {key: row[key] for key in expected} == expected, row
    coded = json.loads(row["ARGS"])
    assert (coded.get("function"), coded.get("argument")) == (
        case.function, "length",
    ), row


@pytest.mark.parametrize("case", _CASE_ROWS)
def test_a_length_of_zero_or_less_stops_on_the_first_call(case):
    cpp = transpile(_script(case))
    _assert_declared_type(cpp, case)
    runs = [("script", None)]
    has_input = case.declared == _LENGTH_INPUT
    if has_input:
        # The control: the same script with the input set to a valid length
        # runs every bar, and the call answers on bars that reach it.
        runs.append(("valid", "2"))
    rows = _hosted_rows(
        cpp, runs, label=f"window_length_{case.name.replace('-', '_')}",
    )
    for route in _ROUTES:
        _assert_stopped(rows[f"script {route}"], case)
    if has_input:
        for route in _ROUTES:
            row = rows[f"valid {route}"]
            expected = {
                "STATUS": "0", "NAME": "", "CALLBACK": "0",
                "VISITED": str(BARS), "COMPLETED": str(BARS),
                "RECORDED": str(BARS), "TEXT": "",
            }
            assert {key: row[key] for key in expected} == expected, row
            assert int(row["PRESENT"]) >= 1, row
