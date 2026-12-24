"""Argument history in every call the shared store cannot serve.

A call that every requested bar runs can hand its argument to one store for the
request. The forms below cannot: the offset, the function, the argument's type
or a reassigned source stands against it. Each written call then has a series of
its own. A method that makes the call reads the same values. Native rows reuse the
neighbouring harness and its paired-engine guard.
"""

from __future__ import annotations

import math
import re
from typing import NamedTuple

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.errors import CompileError, Phase
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import LIVE_RUN
from tests._legacy_cpp import without_id_sites_receipt, without_restore_script_state
from tests.test_security_helper_arg_history import (
    _CHART_CLOSES, _HOURLY_OPENS, _HOUR_MS, _assert_completed, _assert_sampled_sites,
    _assert_values, _body_samples, _difference, _run_requested, _sma,
    _source as _requested_source,
)
from tests.test_security_helper_local_var import _compile_and_run, _eval_body


class _Case(NamedTuple):
    definitions: str
    payload: str
    # The payload's value on the five requested bars.
    expected: tuple[float, ...] = ()


_NA = math.nan
_TOO_FAR = _Case("f(x) => x[2147483647] - x\n", "f(close - open)")
# Each written call has one slot for each bar, the value it was given there
# (tests/fixtures/function_global_history/README.md). The hourly closes are 3, 6,
# 9, 12 and 15 and the bodies, close - open, are 2, 3, 4, 5 and 6.
_ROWS = [
    # 0, 1, 2, 0 and 1 bars back: 2 - 2, 2 - 3, 2 - 4, 5 - 5 and 5 - 6.
    pytest.param(_Case(
        "f(x) => x[bar_index % 3] - x\n", "f(close - open)", (0, -1, -2, 0, -1),
    ), id="dynamic-offset"),
    # 2 - 4, 3 - 5 and 4 - 6.
    pytest.param(_Case(
        "n = input.int(2)\nf(x) => x[n] - x\n", "f(close - open)", (_NA, _NA, -2, -2, -2),
    ), id="input-offset"),
    # Every hour's body is above 0, so every bar takes the branch.
    pytest.param(_Case(
        "f(x) => x[2] - x\n"
        "h(d) =>\n    r = 0.0\n    if d > 0\n        r := f(d)\n    r\n",
        "h(close - open)", (_NA, _NA, -2, -2, -2),
    ), id="branch-in-root-helper"),
    # Only the first bar runs the call, without a past: 0 - 2.
    pytest.param(_Case(
        "f(x) => nz(x[2]) - x\nh(d) =>\n    var float r = f(d)\n    r\n",
        "h(close - open)", (-2, -2, -2, -2, -2),
    ), id="once-initializer-in-root-helper"),
    # The means of three bodies are 3, 4 and 5: 2 - 3, 3 - 4 and 4 - 5.
    pytest.param(_Case(
        "f(x) => x[2] - ta.sma(x, 3)\n", "f(close - open)", (_NA, _NA, -1, -1, -1),
    ), id="ta-consumes-sampled-parameter"),
    pytest.param(_Case(
        "g(y) => y[1]\nf(x) => g(x)\n", "f(close - open)", (_NA, 2, 3, 4, 5),
    ), id="forwarded-history-call"),
    # The result of the bar before: na, na, 2 - 4 and 3 - 5.
    pytest.param(_Case(
        "f(x) => x[2] - x\n", "f(close - open)[1]", (_NA, _NA, _NA, -2, -2),
    ), id="helper-result-history"),
    # v is 3, 5, 7, 9 and 11.
    pytest.param(_Case(
        "var float v = 1.0\nv += 2.0\nf(x) => x[2] - x\n", "f(v)", (_NA, _NA, -4, -4, -4),
    ), id="recurrent-global-compound-write"),
    # v is 2, 4, 6, 8 and 10.
    pytest.param(_Case(
        "var float v = 1.0\nv := nz(v[1]) + 2.0\nf(x) => x[2] - x\n",
        "f(v)", (_NA, _NA, -4, -4, -4),
    ), id="recurrent-global-history"),
    pytest.param(_Case(
        "f(x) => x[1]\n", "str.tonumber(f(str.tostring(close)))", (_NA, 3, 6, 9, 12),
    ), id="string-argument"),
    # Every hour closes above its open, and before the first bar a bool is false.
    pytest.param(_Case(
        "f(x) => x[1]\n", "(f(close > open) ? 1 : 0)", (0, 1, 1, 1, 1),
    ), id="bool-argument"),
    # The times are 0 to 4 hours. Recorded on TradingView: 9007199254740993 is
    # equal to 9007199254740992.
    pytest.param(_Case(
        "f(x) => x[1]\n", "(f(time + 9007199254740993) - 9007199254740992) * 1.0",
        (_NA, 0, 3600000, 7200000, 10800000),
    ), id="integer-beyond-a-double"),
]


def _source(row: _Case, envelope: str = "root") -> str:
    definitions, payload = row.definitions, row.payload
    if envelope == "builtin":
        payload = f"nz({payload})"
    elif envelope == "method":
        definitions += (
            "method wrap(float receiver, float d) => receiver * 0 + "
            + payload.replace("close - open", "d") + "\n"
        )
        payload = "close.wrap(close - open)"
    return (
        "//@version=6\nstrategy('probe')\n" + definitions
        + 'out = request.security(syminfo.tickerid, "60", ' + payload + ")\nplot(out)\n"
    )


def _assert_too_far(call) -> None:
    with pytest.raises(CompileError) as failure:
        call()
    diagnostic, = failure.value.diagnostics
    assert diagnostic.code == "PF-E3095"
    assert diagnostic.phase == Phase.CODEGEN
    assert (diagnostic.location.line, diagnostic.location.col) == (3, 10)
    assert diagnostic.message == (
        "derived helper-parameter history capacity is not representable by the "
        "requested argument-history store")
    assert diagnostic.hint is None


@pytest.mark.parametrize("requested", [True, False], ids=["requested", "legacy"])
@pytest.mark.parametrize("entry", ["declarations", "expression"])
def test_an_offset_that_no_series_has_is_refused_by_both_composer_callers_and_modes(
    requested, entry,
):
    source = _source(_TOO_FAR)
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    generator = CodeGen(Analyzer(program).analyze())
    item = generator._security_calls[0]
    generator._security_arg_inventory = {0: generator._security_argument_inventory(item)}
    generator._security_arg_histories = {}
    generator._security_arg_history_sec = 0
    generator._security_arg_history_discovering = True
    generator._security_requested_calls = requested
    if entry == "declarations":
        operation = lambda: generator._collect_security_ohlc_hist_fields(item["expr_node"])
    else:
        operation = lambda: generator._build_security_expr(
            0, item["expr_node"], None, {}, emitted_lines=[],
        )
    _assert_too_far(operation)


@pytest.mark.parametrize("envelope", ["root", "method"])
def test_an_offset_that_no_series_has_stops_the_run(envelope):
    # The composer has no store for it. The request then runs as a line of the
    # script on the requested bars.
    # expectation corrected: na on every bar -> the run stops, because a script that reads
    # more than 10,000 bars back by a constant stops, as on TradingView
    # (tests/test_history_offset_upper_bound_native.py).
    cpp = transpile(_source(_TOO_FAR, envelope))
    with pytest.raises(AssertionError, match=r"too far from the current bar \(2147483647 bars back\)"):
        _run_requested(cpp)


@pytest.mark.parametrize("write,expected", [
    # Every hour closes above its open, so src is the open: 1, 3, 5, 7 and 9.
    pytest.param("if close > open\n    src := open\n", (_NA, 1, 3, 5, 7), id="conditional"),
    # It counts the hours: 1, 2, 3, 4 and 5.
    pytest.param("src := nz(src[1]) + 1\n", (_NA, 1, 2, 3, 4), id="recurrent"),
])
def test_argument_history_of_a_source_that_is_written_again(write, expected):
    cpp = transpile(_source(_Case(
        'var float src = input.source(close, "S")\n' + write + 'f(_s) => _s[1]\n', "f(src)")))
    _assert_completed(_run_requested(cpp)["chart15"], list(expected))


def test_argument_history_of_a_source_that_is_written_after_the_request():
    # A request sees only the lines above its call (recorded on TradingView, see
    # tests/test_requested_statements.py): src keeps the close of the first hour.
    # The call was given what the request itself reads, one bar earlier.
    def values(payload):
        rows = _run_requested(transpile(
            '//@version=6\nstrategy("probe")\n'
            'var float src = input.source(close, "S")\n'
            'f(_s) => _s[1]\n'
            f'x = request.security(syminfo.tickerid, "60", {payload})\n'
            'src := open\nplot(x)\n'))["chart15"]
        return [row.value for row in rows if row.complete]

    given = values("src")
    _assert_values(given, [3, 3, 3, 3, 3])
    _assert_values(values("f(src)"), [_NA, *given[:-1]])


def test_mutable_source_history_uses_last_full_overwrite_before_request():
    feeds = {"chart15": (15, _CHART_CLOSES)}
    overwritten = _run_requested(transpile(_requested_source(
        'var float src = input.source(close, "S")\n'
        'src := close\nsrc := open\n'
        'f(_s) => _s[1]\n',
        "f(src)",
    )), feeds)["chart15"]
    direct = _run_requested(transpile(_requested_source(
        "f(_s) => _s[1]\n", "f(open)",
    )), feeds)["chart15"]
    expected = [math.nan, *_HOURLY_OPENS[:-1]]
    _assert_completed(direct, expected)
    _assert_completed(overwritten, expected)
    assert [(row.timestamp, row.complete) for row in overwritten] == [
        (row.timestamp, row.complete) for row in direct
    ]
    for observed, control in zip(overwritten, direct):
        if math.isnan(control.value):
            assert math.isnan(observed.value), (observed, control)
        else:
            assert observed.value == control.value, (observed, control)


def test_argument_history_in_a_helper_loop_keeps_one_slot_for_each_bar():
    # The last call of a bar is its one slot
    # (tests/fixtures/function_global_history/README.md), so both passes read
    # the body of two requested bars before: na, na, 2 - 4, 3 - 5 and 4 - 6.
    cpp = transpile(_source(_Case(
        "f(x) => x[2] - x\n"
        "h(d) =>\n    r = 0.0\n    for i = 0 to 1\n        r := f(d)\n    r\n",
        "h(close - open)",
    )))
    _assert_completed(_run_requested(cpp)["chart15"], _difference(_body_samples()))


@pytest.mark.parametrize("row", _ROWS)
def test_argument_history_in_a_series_of_the_call(row):
    _assert_completed(_run_requested(transpile(_source(row)))["chart15"], list(row.expected))
    under_nz = [0.0 if math.isnan(value) else value for value in row.expected]
    _assert_completed(
        _run_requested(transpile(_source(row, "builtin")))["chart15"], under_nz)
    # A method's body reads the requested bar too.
    _assert_completed(
        _run_requested(transpile(_source(row, "method")))["chart15"], list(row.expected))


def test_reporter_inventory_composes_values_and_a_methods_body():
    row = _Case("f(x) => x[2] - x\na = ta.sma(close, 3)\nb = f(a)\n", "b")
    # Every value read shares the same requested sample, including across
    # builtin and selection edges. A method's body reads the requested bar too.
    cpp = transpile(_source(row))
    _assert_sampled_sites(cpp, 0, bound=1)
    samples = [children[-1] for children in _CHART_CLOSES]
    values = _difference(_sma(samples, 3))
    _assert_completed(_run_requested(transpile(_source(row, "method")))["chart15"], values)
    for payload, expected in (
        ("nz(b)", [0.0 if math.isnan(value) else value for value in values]),
        ("b + nz(b)", [2 * value for value in values]),
        ("close > open ? b : na", values),
    ):
        boundary = row._replace(payload=payload)
        composed = transpile(_source(boundary))
        _assert_sampled_sites(composed, 0, bound=1)
        _assert_completed(_run_requested(composed)["chart15"], expected)


def _sample_member(cpp: str) -> tuple[str, int]:
    cells = re.findall(r"Series<double>\s+(_sec0_arg_hist_\d+)\{(\d+)\};", cpp)
    assert len(cells) == 1, cells
    name, capacity = cells[0]
    return name, int(capacity)


def test_argument_ring_survives_restore_script_state():
    cpp = transpile(_source(_Case("f(x) => x[2] - x\n", "f(close - open)")))
    member, capacity = _sample_member(cpp)
    assert capacity == 3
    # Exercise the generated hooks as COOF does. Both the current sample and
    # retained slots change, and the live ring grows from two to three slots.
    # No generated C++ is replaced or normalized for this runtime check.
    driver = """
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    auto& ring = strategy.SAMPLE;
    ring.push(2.0);
    ring.push(3.0);
    strategy.snapshot_script_state();
    ring.update(30.0);
    ring.push(40.0);
    ring.push(50.0);
    if (ring.size() != 3 || ring[0] != 50.0 || ring[1] != 40.0 || ring[2] != 30.0)
        return 1;
    // No evaluation is replayed: the ring is exactly what the last evaluator left.
    strategy.restore_script_state();
    if (ring.size() != 3 || ring[0] != 50.0 || ring[1] != 40.0 || ring[2] != 30.0)
        return 2;
    strategy.prepare_script_run(nullptr, 0, false);
    if (ring.size() != 0 || !is_na(ring[0])) return 3;
    for (int i = 0; i < 8; ++i) ring.push(i);
    if (ring.size() != 3 || ring[0] != 7.0 || ring[2] != 5.0) return 4;
    std::cout << "preserved\\n";
    return 0;
}
""".replace("SAMPLE", member)
    assert _compile_and_run(cpp + driver).strip() == "preserved"


def test_offset_600_retains_601_samples_across_restore_and_new_runs():
    cpp = transpile(_source(_Case("f(x) => x[600] - x\n", "f(close - open)")))
    member, capacity = _sample_member(cpp)
    assert capacity == 601
    driver = """
#include <iostream>
#include <stdexcept>
#include <vector>
struct CapacityObserver : GeneratedStrategy {
    int pass = 0;
    int seen = 0;
    int fail_after = 0;
    bool interrupted = false;
    bool capacity_exceeded = false;
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (SAMPLE.size() > 601) capacity_exceeded = true;
        if (sec_id != 0 || !complete) return;
        ++seen;
        if (fail_after && seen == fail_after) {
            interrupted = true;
            throw std::runtime_error("deliberate interrupted requested run");
        }
        if (!fail_after)
            std::cout << pass << ' ' << seen << ' ' << _req_sec_0 << ' '
                      << SAMPLE.size() << '\\n';
    }
};
int main() {
    CapacityObserver strategy;
    // Restore preserves requested progression; lifecycle resets retain the
    // explicit capacity 601, including after the ring has wrapped.
    for (int i = 1; i <= 601; ++i) strategy.SAMPLE.push(i);
    strategy.snapshot_script_state();
    strategy.SAMPLE.update(9999.0);
    strategy.SAMPLE.push(10000.0);
    strategy.restore_script_state();
    // update replaces 601; push appends 10000 and evicts 1.
    if (strategy.SAMPLE.size() != 601 || strategy.SAMPLE[0] != 10000.0
        || strategy.SAMPLE[1] != 9999.0 || strategy.SAMPLE[600] != 2.0) return 1;
    std::vector<Bar> bars;
    for (int i = 0; i < 601; ++i) {
        const double close = i + 1;
        bars.push_back(Bar{0.0, close, 0.0, close, 1.0, 3600000LL * i});
    }
    for (int pass = 0; pass < 2; ++pass) {
        strategy.seen = 0;
        strategy.pass = pass;
        strategy.run(bars.data(), 601, "60", "60");
    }
    // An interrupted engine run cannot start another run on that object.
    // Check its ring separately, then use a fresh instance for pass 2.
    CapacityObserver interrupted;
    interrupted.fail_after = 4;
    try { interrupted.run(bars.data(), 601, "60", "60"); }
    catch (const std::exception&) {}
    if (!interrupted.interrupted || interrupted.capacity_exceeded
        || interrupted.SAMPLE.size() > 601) return 2;
    for (int i = 1; i <= 601; ++i) {
        interrupted.SAMPLE.push(i);
        if (interrupted.SAMPLE.size() > 601) return 3;
    }
    if (interrupted.SAMPLE.size() != 601 || interrupted.SAMPLE[600] != 1.0
        || interrupted.SAMPLE[0] != 601.0) return 4;
    CapacityObserver fresh;
    fresh.pass = 2;
    fresh.run(bars.data(), 601, "60", "60");
    return 0;
}
""".replace("SAMPLE", member)
    output = _compile_and_run(cpp + driver)
    rows = [line.split() for line in output.splitlines()]
    assert len(rows) == 3 * 601
    for pass_ in range(3):
        run = rows[pass_ * 601 : (pass_ + 1) * 601]
        assert [int(row[0]) for row in run] == [pass_] * 601
        assert [int(row[1]) for row in run] == list(range(1, 602))
        assert [int(row[3]) for row in run] == list(range(1, 602))
        values = [float(row[2]) for row in run]
        assert all(math.isnan(value) for value in values[:600])
        assert values[-1] == -600.0


@pytest.mark.parametrize("producer", ["local-var", "overwritten-global", "bound-call-twice"])
def test_argument_producer_runs_once_before_sampling_on_final_buckets(producer):
    definitions = "f(x) => x[2] - x\n"
    if producer == "overwritten-global":
        definitions += "var float v = na\nv := close - open\n"
        payload = "f(v)"
        completed_samples = [2.0, 3.0, 4.0, 5.0, 6.0]
    else:
        definitions += "g() =>\n    var float v = 1.0\n    v += 2.0\n    v\n"
        payload = "f(g())"
        completed_samples = [3.0, 5.0, 7.0, 9.0, 11.0]
        if producer == "bound-call-twice":
            definitions += "b = f(g())\n"
            payload = "b + b"
    cpp = transpile(_requested_source(definitions, payload, lookahead="on"))
    member, capacity = _sample_member(cpp)
    assert capacity == 3
    body = _eval_body(cpp, 0, None)
    assert body.count(member + ".push(") == body.count(member + ".update(") == 1

    bars = []
    for hour, (open_, children) in enumerate(zip(_HOURLY_OPENS, _CHART_CLOSES)):
        for child, close in enumerate(children):
            timestamp = hour * _HOUR_MS + child * 15 * 60 * 1000
            fields = (open_, max(open_, close), min(open_, close), close, 1.0)
            bars.append("Bar{" + ", ".join(map(repr, fields)) + f", {timestamp}}}")
            open_ = close
    driver = """
#include <iomanip>
#include <iostream>
struct ProducerObserver : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (sec_id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' '
                      << bar.open << ' ' << bar.close << ' ' << _req_sec_0 << ' '
                      << SAMPLE[0] << ' ' << SAMPLE.size() << '\\n';
    }
};
int main() {
    std::cout << std::setprecision(17);
    ProducerObserver strategy;
    Bar bars[] = {BARS};
    strategy.run(bars, 20, "15", "15");
    return 0;
}
""".replace("SAMPLE", member).replace("BARS", ",\n".join(bars))
    rows = [line.split() for line in _compile_and_run(cpp + driver).splitlines()]
    assert rows and all(len(row) == 7 for row in rows)
    completed = [row for row in rows if row[1] == "1"]
    assert [int(row[0]) for row in completed] == [hour * _HOUR_MS for hour in range(5)]
    _assert_values([float(row[5]) for row in completed], completed_samples)
    expected = _difference(completed_samples)
    if producer == "bound-call-twice":
        expected = [2 * value for value in expected]
    _assert_values([float(row[4]) for row in completed], expected)
    for row in rows:
        hour = int(row[0]) // _HOUR_MS
        assert int(row[6]) == min(hour + 1, 3), row
        sample = float(row[5])
        if producer == "overwritten-global":
            assert sample == float(row[3]) - float(row[2]), row
        else:
            # Each final-bucket evaluation of this requested slot must see
            # the single local-var result for that hour, never another increment.
            assert sample == completed_samples[hour], row


@pytest.mark.parametrize("producer", ["local-var", "overwritten-global", "bound-call-twice"])
def test_argument_producer_rolls_back_across_provisional_recomputations(producer):
    # A live run of 20 fifteen-minute bars gives 15 provisional and 5 completed
    # evaluations. Ring size stays min(hour + 1, 3) across all 4 children of
    # each hour; overwritten-global updates SAMPLE[0] to (child_close -
    # hourly_open) and yields x[2] - x = completed_samples[hour - 2] - sample
    # for hour >= 2 (na for hour < 2); local-var and bound-call-twice roll back
    # g()'s var counter on every provisional recomputation so SAMPLE[0] stays
    # (3, 5, 7, 9, 11) per hour and x[2] - x stays -4 (or -8 when bound twice)
    # on all four children of hours 2..4.
    definitions = "f(x) => x[2] - x\n"
    if producer == "overwritten-global":
        definitions += "var float v = na\nv := close - open\n"
        payload = "f(v)"
        # Completed hourly bodies (_CHART_CLOSES[hour][-1] - _HOURLY_OPENS[hour]) for hours 0..4.
        completed_samples = [2.0, 3.0, 4.0, 5.0, 6.0]
    else:
        definitions += "g() =>\n    var float v = 1.0\n    v += 2.0\n    v\n"
        payload = "f(g())"
        # Persistent g() counter (1.0 + 2.0 * (hour + 1)) for completed hours 0..4.
        completed_samples = [3.0, 5.0, 7.0, 9.0, 11.0]
        if producer == "bound-call-twice":
            definitions += "b = f(g())\n"
            payload = "b + b"
    cpp = transpile(_requested_source(definitions, payload, lookahead="on"))
    member, capacity = _sample_member(cpp)
    assert capacity == 3
    body = _eval_body(cpp, 0, None)
    assert body.count(member + ".push(") == body.count(member + ".update(") == 1

    bars = []
    # Synthetic in-progress 60m bars derived from _HOURLY_OPENS and _CHART_CLOSES:
    # (bucket_timestamp, is_complete, bucket_open, in_progress_close).
    expected_bars = []
    for hour, (hourly_open, children) in enumerate(zip(_HOURLY_OPENS, _CHART_CLOSES)):
        open_ = hourly_open
        for child, close in enumerate(children):
            timestamp = hour * _HOUR_MS + child * 15 * 60 * 1000
            fields = (open_, max(open_, close), min(open_, close), close, 1.0)
            bars.append("Bar{" + ", ".join(map(repr, fields)) + f", {timestamp}}}")
            expected_bars.append(
                (hour * _HOUR_MS, child == len(children) - 1, hourly_open, close)
            )
            open_ = close
    driver = LIVE_RUN + (
        """
#include <iomanip>
#include <iostream>
struct ProducerObserver : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (sec_id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' '
                      << bar.open << ' ' << bar.close << ' ' << _req_sec_0 << ' '
                      << SAMPLE[0] << ' ' << SAMPLE.size() << '\\n';
    }
};
int main() {
    std::cout << std::setprecision(17);
    ProducerObserver strategy;
    Bar bars[] = {BARS};
    if (!run_bars(strategy, bars, 20, "15", "15")) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
""".replace("SAMPLE", member)
        .replace("BARS", ",\n".join(bars))
    )
    rows = [line.split() for line in _compile_and_run(cpp + driver).splitlines()]
    assert len(rows) == len(expected_bars) == 20 and all(len(row) == 7 for row in rows), rows
    provisional = [row for row in rows if row[1] == "0"]
    completed = [row for row in rows if row[1] == "1"]
    assert [int(row[0]) for row in provisional] == [
        hour * _HOUR_MS for hour in range(5) for _ in range(3)
    ]
    assert [int(row[0]) for row in completed] == [hour * _HOUR_MS for hour in range(5)]
    _assert_values([float(row[5]) for row in completed], completed_samples)
    # Completed hourly outputs: x[2] - x across completed_samples (scaled by 2 for b + b).
    expected_completed = _difference(completed_samples)
    if producer == "bound-call-twice":
        expected_completed = [2 * value for value in expected_completed]
    _assert_values([float(row[4]) for row in completed], expected_completed)
    scale = 2.0 if producer == "bound-call-twice" else 1.0
    for row, (expected_ts, expected_complete, expected_open, expected_close) in zip(
        rows, expected_bars
    ):
        # Bucket timestamp: floor to hourly boundary (hour * _HOUR_MS).
        assert int(row[0]) == expected_ts, row
        # Completion flag: False ("0") on provisional children 0..2, True ("1") on child 3.
        assert (row[1] == "1") == expected_complete, row
        # In-progress hourly bar open: first 15m child's open (_HOURLY_OPENS[hour]).
        _assert_values([float(row[2])], [expected_open])
        # In-progress hourly bar close: current 15m child's close (_CHART_CLOSES[hour][child]).
        _assert_values([float(row[3])], [expected_close])
        hour = expected_ts // _HOUR_MS
        # Ring size: min(hour + 1, 3), advancing once per hourly bucket (capacity = offset 2 + 1).
        assert int(row[6]) == min(hour + 1, 3), row
        sample = float(row[5])
        if producer == "overwritten-global":
            # In-progress sample for v := close - open: synthetic child close minus hourly open.
            expected_sample = expected_close - expected_open
        else:
            # In-progress sample for g(): rolled-back var counter (1.0 + 2.0 * (hour + 1)).
            expected_sample = completed_samples[hour]
        assert sample == expected_sample, row
        # Requested output f(x) => x[2] - x (x2 for b + b): na for hour < 2,
        # else scale * (completed_samples[hour - 2] - expected_sample).
        expected_value = (
            math.nan
            if hour < 2
            else scale * (completed_samples[hour - 2] - expected_sample)
        )
        _assert_values([float(row[4])], [expected_value])


def test_ta_argument_variants_keep_original_lexical_bindings_before_each_sample():
    cpp = transpile(_requested_source(
        "f(float x, int n) => x[n] - x\ng(y) => ta.sma(y, 3)\n",
        "f(g(close), 2) + f(g(open), 2)",
    ))
    _assert_sampled_sites(cpp, 2)
    closes = [row[-1] for row in _CHART_CLOSES]
    close_diffs = _difference(_sma(closes, 3))
    open_diffs = _difference(_sma(list(_HOURLY_OPENS), 3))
    expected = [left + right for left, right in zip(close_diffs, open_diffs)]
    # Each call has its own g-parameter TA variant. Five hourly samples give
    # four na outputs and then (-6) + (-4) = -10.
    _assert_completed(_run_requested(cpp)["chart15"], expected)
