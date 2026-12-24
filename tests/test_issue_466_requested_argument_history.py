"""#466: a requested helper parameter has the clock of its written call."""

import re

import pytest

from pineforge_codegen import transpile
from tests._checked_ta_cpp import without_ordered_na_predicate
from tests._compile import HISTORY_RUN, LIVE_RUN, run_emitted_tu
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_request_clears, legacy_tickerid_cpp


_BASE = "9b17c40e074a1bcab7ec581b5e71f13b171deb42"
_START = 1_743_465_600_000
_BAR_MS = 15 * 60_000
_TAKEN = (0, 2, 7, 8, 12, 15)

_PINE = """//@version=6
strategy("Requested argument clock")
lag(int x) => x[3]
sample() =>
    sparse = close > open ? lag(time) : -2
    dense = lag(time)
    [nz(sparse, -1), nz(dense, -1)]
[s, d] = request.security(syminfo.tickerid, "15", sample(), lookahead=barmerge.lookahead_on)
plot(s)
plot(d)
"""

_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' ' << bar.close << ' '
                      << std::get<0>(_req_sec_0) << ' ' << std::get<1>(_req_sec_0) << '\n';
    }
};
int main() {
    Observer strategy;
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    if (!run_bars(strategy, bars.data(), bars.size(), "5", "5")) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


@pytest.mark.parametrize(("helpers", "lag", "field_lag", "depth"), [
    # [1] after a gap is the last call's argument: the read that decides
    # whether a signal fires on the first call after skipped bars.
    pytest.param("lag(int x) => x[1]", "lag(time)", 0, 1, id="direct-time-depth-1"),
    pytest.param("lag(int x) => x[2]", "lag(time)", 0, 2, id="direct-time-depth-2"),
    pytest.param("lag(int x) => x[3]", "lag(time)", 0, 3, id="direct-time"),
    # The two outer calls share one written inner call. Its history must
    # belong to each invocation path, and [1] is taken *before* sampling.
    pytest.param("lag(int x) => x[3]\nwrapped() => lag(time[1])",
                 "wrapped()", 1, 3, id="wrapped-shifted-time"),
])
def test_sparse_and_dense_requested_timestamps(helpers, lag, field_lag, depth):
    # TradingView chart measurements show that a
    # written call keeps one entry per bar, committed only on a bar whose
    # closing evaluation ran the call, and [k] reads the last entry committed
    # as of k bars back. At bar 8, [3] is bar 5's entry at both sites: bar 5
    # itself at the dense site, and at the sparse site bar 2, the last call
    # up to bar 5 (the calls at bars 7 and 8 are later than the offset).
    # The first child closes on the opposite side of open from the completed
    # bar; on historical lookahead_on requests each completed bucket evaluates
    # once with its final close and never opens an extra slot.
    times = [_START + i * _BAR_MS for i in range(16)]
    bars = [
        f"Bar{{10, 11, 9, {11 if take else 9}, 1, {timestamp + child * 300_000}LL}}"
        for i, timestamp in enumerate(times)
        for child, take in enumerate((i not in _TAKEN, i in _TAKEN, i in _TAKEN))
    ]
    source = _PINE.replace("lag(time)", lag).replace("lag(int x) => x[3]", helpers)
    output = run_emitted_tu(
        transpile(source),
        HISTORY_RUN + _DRIVER.replace("BARS", ",\n".join(bars)),
        opt="-O2", label="sparse and dense requested helper argument history",
    )
    rows = [line.split() for line in output.splitlines()]
    assert all(len(row) == 5 and row[1] in ("0", "1") for row in rows), (
        f"NOT COMPARED: expected five columns with a completion flag; received {rows}"
    )
    completed = [int(t) for t, complete, *_ in rows if complete == "1"]
    assert completed == times, f"NOT COMPARED: completed opens {completed}, expected {times}"
    index = {t: i for i, t in enumerate(times)}
    observed = {int(t) for t, *_ in rows}
    assert observed == index.keys(), (
        f"NOT COMPARED: evaluator opens {sorted(observed)}, expected {times}"
    )
    completed_takes = [index[int(t)] for t, flag, close, *_ in rows
                       if flag == "1" and float(close) > 10]
    assert completed_takes == list(_TAKEN), (
        f"NOT COMPARED: completed calls {completed_takes}, expected {_TAKEN}"
    )
    # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
    # requested bucket's final value (regular chart and Deep Backtesting), so
    # each completed bucket is evaluated once with no provisional rows.
    assert all(flag == "1" for _, flag, *_ in rows), (
        f"NOT COMPARED: expected one completed evaluation per bucket, observed {rows}"
    )
    for timestamp, complete, close, sparse, dense in rows:
        i = index[int(timestamp)]
        # The entry of bar i - depth: the last completed call up to that bar.
        committed = [j for j in _TAKEN if j <= i - depth]
        sparse_index = committed[-1] - field_lag if committed else -1
        dense_index = i - depth - field_lag
        expected_sparse = times[sparse_index] if sparse_index >= 0 else -1
        expected = (expected_sparse if float(close) > 10 else -2,
                    times[dense_index] if dense_index >= 0 else -1)
        assert (float(sparse), float(dense)) == expected, (i, complete, sparse, dense, expected)


@pytest.mark.parametrize(("helpers", "lag", "field_lag", "depth"), [
    pytest.param("lag(int x) => x[1]", "lag(time)", 0, 1, id="direct-time-depth-1"),
    pytest.param("lag(int x) => x[2]", "lag(time)", 0, 2, id="direct-time-depth-2"),
    pytest.param("lag(int x) => x[3]", "lag(time)", 0, 3, id="direct-time"),
    pytest.param("lag(int x) => x[3]\nwrapped() => lag(time[1])",
                 "wrapped()", 1, 3, id="wrapped-shifted-time"),
])
def test_sparse_and_dense_requested_timestamps_with_provisional_evaluations(
    helpers, lag, field_lag, depth
):
    # In a live run with three 5m children, each 15m bucket evaluates twice provisionally
    # (complete=0) and once on close (complete=1), with one provisional taken
    # call per bucket (child 0 on untaken buckets, child 1 on taken buckets).
    # Provisional calls never open an extra slot and untaken provisional calls
    # never commit, so at every provisional and completed row of bucket i,
    # sparse[depth] reads the last completed call j in _TAKEN with j <= i - depth
    # (shifted by field_lag) and dense[depth] reads bar (i - depth - field_lag).
    times = [_START + i * _BAR_MS for i in range(16)]
    bars = [
        f"Bar{{10, 11, 9, {11 if take else 9}, 1, {timestamp + child * 300_000}LL}}"
        for i, timestamp in enumerate(times)
        for child, take in enumerate((i not in _TAKEN, i in _TAKEN, i in _TAKEN))
    ]
    source = _PINE.replace("lag(time)", lag).replace("lag(int x) => x[3]", helpers)
    output = run_emitted_tu(
        transpile(source),
        LIVE_RUN + _DRIVER.replace("BARS", ",\n".join(bars)),
        opt="-O2", label="sparse and dense requested helper argument history with provisional runs",
    )
    rows = [line.split() for line in output.splitlines()]
    assert all(len(row) == 5 and row[1] in ("0", "1") for row in rows), (
        f"NOT COMPARED: expected five columns with a completion flag; received {rows}"
    )
    completed = [int(t) for t, complete, *_ in rows if complete == "1"]
    assert completed == times, f"NOT COMPARED: completed opens {completed}, expected {times}"
    provisional = [int(t) for t, complete, *_ in rows if complete == "0"]
    expected_provisional = [t for t in times for _ in range(2)]
    assert provisional == expected_provisional, (
        f"NOT COMPARED: provisional opens {provisional}, expected {expected_provisional}"
    )
    index = {t: i for i, t in enumerate(times)}
    completed_takes = [index[int(t)] for t, flag, close, *_ in rows
                       if flag == "1" and float(close) > 10]
    assert completed_takes == list(_TAKEN), (
        f"NOT COMPARED: completed calls {completed_takes}, expected {_TAKEN}"
    )
    provisional_takes = [index[int(t)] for t, flag, close, *_ in rows
                         if flag == "0" and float(close) > 10]
    assert provisional_takes == list(range(len(times))), (
        f"NOT COMPARED: provisional calls {provisional_takes}, expected one per bucket"
    )
    for timestamp, complete, close, sparse, dense in rows:
        i = index[int(timestamp)]
        committed = [j for j in _TAKEN if j <= i - depth]
        sparse_index = committed[-1] - field_lag if committed else -1
        dense_index = i - depth - field_lag
        expected_sparse = times[sparse_index] if sparse_index >= 0 else -1
        expected = (expected_sparse if float(close) > 10 else -2,
                    times[dense_index] if dense_index >= 0 else -1)
        assert (float(sparse), float(dense)) == expected, (i, complete, sparse, dense, expected)


@pytest.mark.parametrize("field", ["time", "time_close"])
def test_a_ring_is_filled_with_a_cast_that_keeps_a_missing_number_missing(field):
    # The field's past is a double, na where it is missing. What C++ makes of
    # it in a whole number without this cast depends on the machine, and can be
    # right by chance: the line is held here, the values are held above.
    cpp = transpile(_PINE.replace("lag(time)", f"lag({field}[1])"))
    lines = re.findall(r"const \w+ _pf_arg_\d+ = .*;", cpp)
    assert lines, cpp
    for line in lines:
        assert line.startswith("const double ") or "? na<int64_t>() : " in line, line


def test_dense_helper_and_conditional_field_read_keep_base_cpp(tmp_path):
    # Neither helper declares a var; the conditional field read alone must
    # not change this control's C++ or move its reference commit.
    source = """//@version=6
strategy("Dense argument clock")
lag(float x) => x[2]
sample() =>
    dense = lag(high[1])
    close > open ? dense : low[2]
plot(request.security(syminfo.tickerid, "15", sample()))
"""
    reference = reference_codegen(_BASE)
    assert reference is not None, f"NOT COMPARED: base {_BASE} unavailable; head has source"
    path = tmp_path / "control.pine"
    path.write_text(source, encoding="utf-8")
    before = transpile_json(path, root=reference)
    assert before["ok"] and before["cpp"], f"NOT COMPARED: base produced no C++: {before}"
    cpp = legacy_request_clears(legacy_tickerid_cpp(transpile(source)), before["cpp"])
    assert without_ordered_na_predicate(cpp).encode() == before["cpp"].encode()
