"""Compare plotted selection store values with the measured values."""

import math
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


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
_FIXTURE = Path(__file__).with_name("fixtures") / "security_selection_store_values.tsv"
_HEADER = "case\tbar_index\tvalue"
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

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


@pytest.fixture(scope="module")
def expected_plot_values() -> dict[str, dict[int, float]]:
    rows: dict[str, dict[int, float]] = {case: {} for case in _SOURCES}
    try:
        lines = _FIXTURE.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        pytest.fail(f"NOT COMPARED: expected a UTF-8 fixture, got {exc}")

    first = lines[0] if lines else None
    assert first is not None and first.startswith("#"), (
        f"NOT COMPARED: expected a first-line comment, got {first!r}"
    )
    records = ((n, line) for n, line in enumerate(lines, 1) if not line.startswith("#"))
    _, header = next(records, (0, None))
    assert header == _HEADER, f"NOT COMPARED: expected header {_HEADER!r}, got {header!r}"

    for n, line in records:
        where = f"NOT COMPARED: {_FIXTURE.name}:{n}"
        fields = line.split("\t")
        assert len(fields) == 3, f"{where}: expected three fields, got {line!r}"
        case, index, value = fields
        assert case in rows, f"{where}: expected a case in {tuple(rows)}, got {case!r}"
        assert index.isascii() and index.isdecimal(), (
            f"{where}: expected a nonnegative bar_index, got {index!r}"
        )
        bar_index = int(index)
        assert bar_index not in rows[case], (
            f"{where}: expected one row for {case} at bar_index {bar_index}, got 2"
        )
        if value == "na":
            expected = math.nan
        else:
            assert _DECIMAL.fullmatch(value), f"{where}: expected a decimal or na, got {value!r}"
            expected = float(value)
            assert math.isfinite(expected), f"{where}: expected a finite double, got {value!r}"
        rows[case][bar_index] = expected

    for case, values in rows.items():
        assert values, f"NOT COMPARED: {case}: expected at least one row, got 0"
    return rows


@pytest.mark.parametrize("case", tuple(_SOURCES))
def test_security_selection_store_values(case, expected_plot_values):
    expected_rows = expected_plot_values[case]
    count = max(expected_rows) + 1
    driver = (
        f"constexpr int bar_count = {count};\n"
        f"constexpr long long first_timestamp_ms = {_FIRST_TIMESTAMP_MS}LL;\n"
        f"constexpr long long hour_ms = {_HOUR_MS}LL;\n"
        + _DRIVER
    )
    output = run_emitted_tu(transpile(_SOURCES[case]), driver, opt="-O2", label=case).splitlines()
    assert len(output) == count, (
        f"NOT COMPARED: {case}: expected {count} hourly observations, got {len(output)}"
    )

    actual_values = []
    for bar_index, line in enumerate(output):
        where = f"NOT COMPARED: {case} bar_index {bar_index}"
        fields = line.split("\t")
        assert len(fields) == 2, f"{where}: expected a timestamp and value, got {line!r}"
        stamp, value = fields
        expected_stamp = _FIRST_TIMESTAMP_MS + bar_index * _HOUR_MS
        assert stamp == str(expected_stamp), (
            f"{where}: expected timestamp {expected_stamp}, got {stamp!r}"
        )
        try:
            actual_values.append(float(value))
        except ValueError:
            pytest.fail(f"{where}: expected a double, got {value!r}")

    for bar_index, expected in expected_rows.items():
        actual = actual_values[bar_index]
        expected_na = math.isnan(expected)
        assert (math.isnan(actual) if expected_na else actual == expected), (
            f"{case} bar_index {bar_index}: expected {'na' if expected_na else expected}, "
            f"actual {actual}"
        )
