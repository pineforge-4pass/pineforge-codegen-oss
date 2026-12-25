"""Requested copies retain missing values and their original replay boundary."""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.errors import Level
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from tests._compile import run_emitted_tu, skip_if_no_engine_lib
from tests._e2e import reference_codegen, transpile_json
from tests._numeric_expected import integer_to_double
from tests.test_security_helper_local_var import _eval_body
from tests.test_security_var_alias_history import HOUR_MS, REPORTER, chart_bars


MISSING_INTEGER_COPY = """//@version=6
strategy("requested scalar value copies")
var int cnt = na
float x = cnt
if close > open
    cnt := bar_index
htf = request.security(syminfo.tickerid, "240", x)
"""

LATE_LOOP_UPDATE = """//@version=6
strategy("requested scalar value copies")
var float acc = 0.0
accAlias = acc
acc += close - open
float level = close
getLevel() => level
htf = request.security(syminfo.tickerid, "240", accAlias + getLevel())
for i = 0 to 1
    level += 1
plot(htf)
"""

LATE_SOURCE_INPUT_UPDATE = """//@version=6
strategy("t")
var float acc = 0.0
float level = close
accAlias = acc
acc += level
htf = request.security(syminfo.tickerid, "240", accAlias)
for i = 0 to 1
    level += 1
plot(htf)
"""


LATE_COPIED_SOURCE_UPDATE = """//@version=6
strategy("t")
float acc = close
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
for i = 0 to 1
    acc += 1
plot(htf)
"""

LATE_COPIED_PLAIN_SOURCE_UPDATE = LATE_COPIED_SOURCE_UPDATE.replace(
    "for i = 0 to 1\n    acc += 1\n",
    "acc += 1\n",
)

LATE_DIRECT_SOURCE_UPDATE = LATE_COPIED_SOURCE_UPDATE.replace(
    "accAlias = acc\n", "",
).replace("accAlias)", "acc)")

LATE_DIRECT_PLAIN_SOURCE_UPDATE = LATE_DIRECT_SOURCE_UPDATE.replace(
    "for i = 0 to 1\n    acc += 1\n",
    "acc += 1\n",
)

EARLY_COPIED_SOURCE_UPDATE = """//@version=6
strategy("t")
float acc = close
acc += 2
accAlias = acc
htf = request.security(syminfo.tickerid, "240", accAlias)
plot(htf)
"""


def test_copy_capture_adds_only_its_sources_to_requests_that_read_it():
    """#530: direct read through a helper with a writer in a loop after the call.

    Not measured: this shape (a var accumulator, a helper read, a combined
    request expression and a second request) was not read on TradingView. The
    expected boundary is hand-derived from Pine semantics: level is a non-var
    global, re-declared on each bar, so a write after the call cannot reach the
    call point at offset 0, and only level's pre-call declaration replays.
    Nearest measured shape: direct read, loop writer after the call.
    """
    source = LATE_LOOP_UPDATE.replace(
        "for i = 0 to 1",
        'other = request.security(syminfo.tickerid, "60", getLevel())\n'
        "for i = 0 to 1",
    )
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    context = Analyzer(program).analyze()
    assert len(context.security_calls) == 2
    # Issue #530: level is first reassigned after the requests, so both replay
    # only its pre-call declaration without pulling acc/accAlias into other.
    combined, other = context.security_calls
    assert combined.mutable_globals == ("acc", "accAlias", "level")
    assert (combined.lines_above["acc"], combined.lines_above["level"]) == (2, 1)
    assert other.mutable_globals == ("level",)
    assert other.lines_above["level"] == 1


def test_copy_retention_follows_a_global_missing_from_the_expression_map():
    # A loop's variable keeps its written name, so the read of its history
    # occupies the series spelling before the global is declared. The global
    # still depends on the pre-store copy.
    source = """//@version=6
strategy("Copy dependencies")
float seen = 0.0
for derived in array.from(close, open)
    seen += nz(derived[1])
var float total = 0.0
saved = total
total += close
derived = saved + open
first = request.security(syminfo.tickerid, "60", derived)
secondValue = request.security(syminfo.tickerid, "30", total)
"""
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    context = Analyzer(program).analyze()
    assert "derived" not in context.global_expr_map
    first, second = context.security_calls
    assert first.mutable_globals == ("saved", "total")
    assert second.mutable_globals == ("total",)


def test_copy_capture_preserves_the_call_time_boundary_of_source_updates():
    """#530: copy read in the request whose source reads a global with a writer in a loop after the call.

    Not measured: a var accumulator that adds a global written after the call
    was not read on TradingView. The expected boundary is hand-derived from
    Pine semantics: level is a non-var global, re-declared on each bar, so a
    write after the call cannot reach the call point at offset 0, and only
    level's pre-call declaration replays. Nearest measured shape: copy read,
    loop writer after the call.
    """
    program = Parser(
        Lexer(LATE_SOURCE_INPUT_UPDATE).tokenize(), source=LATE_SOURCE_INPUT_UPDATE,
    ).parse()
    context = Analyzer(program).analyze()
    assert len(context.security_calls) == 1
    # Issue #530: level replays only its pre-call declaration; post-call loop
    # writes remain outside the request.
    call = context.security_calls[0]
    assert call.mutable_globals == ("acc", "accAlias", "level")
    assert (call.lines_above["acc"], call.lines_above["level"]) == (2, 1)


@pytest.mark.parametrize("chain", [False, True], ids=["copy", "chain"])
def test_copy_capture_replays_only_pre_call_declaration_of_later_reassigned_source(chain):
    """#530: copy read in the request, writer in a loop after the call.

    copy: TradingView (BINANCE:ETHUSDT.P, 60-minute chart, requests on 240,
    2026-04-25, 24 sampled bars): the requested read equals the requested
    close on all 24 bars; a writer after the call never reaches the requested
    read. chain: not measured (a copy of a copy was not read on TradingView);
    hand-derived from Pine semantics: acc is a non-var global, re-declared on
    each bar, so a write after the call cannot reach the call point at offset
    0. Nearest measured shape: the copy case.
    """
    source = LATE_COPIED_SOURCE_UPDATE
    if chain:
        source = source.replace("accAlias = acc\n", "accAlias = acc\nnextAlias = accAlias\n")
        source = source.replace('"240", accAlias)', '"240", nextAlias)')
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    context = Analyzer(program, budget=None).analyze()
    # Replay only acc's pre-call declaration, never its post-call loop writes.
    assert context.security_calls[0].mutable_globals == ("acc", "accAlias")
    assert context.security_calls[0].lines_above["acc"] == 1
    body = _eval_body(transpile(source), 0, None)
    assert "_sec0_acc = bar.close;" in body
    assert "_sec0_accAlias = _sec0_acc;" in body
    assert "_sec0_acc +=" not in body


@pytest.mark.parametrize("assignment", ["bar_index", "int(close)"])
def test_requested_float_copy_emits_defined_integer_na_and_float_conversion(assignment):
    source = MISSING_INTEGER_COPY.replace("cnt := bar_index", f"cnt := {assignment}")
    cpp = transpile(source)
    body = _eval_body(cpp, 0, None)
    # expectation corrected: na<int>() and na<int64_t>() -> na<double>(), because a whole
    # number that can be missing is a double (docs/reference/known-codegen-quirks.md, 9).
    assert "_sec0_cnt = na<double>();" in body
    assert f"_sec0_x = {integer_to_double('_sec0_cnt')};" in body


def test_requested_state_updates_discover_the_requested_bar_index():
    cpp = transpile(MISSING_INTEGER_COPY)
    body = _eval_body(cpp, 0, None)
    assert "int _sec0_bar_index_ = -1;" in cpp
    assert "if (security_series_slot_is_new(0)) ++_sec0_bar_index_;" in body
    # expectation corrected: the index as it is -> made a double, for the same reason.
    assert f"_sec0_cnt = {integer_to_double('_sec0_bar_index_')};" in body
    assert "pine_bar_index()" not in body


def test_requested_counter_discovery_keeps_later_chart_only_updates_outside():
    """#530: copy read in the request, writer in a loop after the call.

    Not measured: the measured loop writer is acc += 1; this bar_index writer
    was not read on TradingView. Hand-derived from Pine semantics: acc is a
    non-var global, re-declared on each bar, so a write after the call cannot
    reach the call point at offset 0; only acc's pre-call declaration
    (requested close) replays, and post-call bar_index writes inside the
    loop stay outside the request. Nearest measured shape: copy read, loop
    writer after the call.
    """
    source = LATE_COPIED_SOURCE_UPDATE.replace("acc += 1", "acc += bar_index")
    cpp = transpile(source)
    assert "_sec0_bar_index_" not in cpp
    body = _eval_body(cpp, 0, None)
    assert "_sec0_acc = bar.close;" in body
    assert "_sec0_accAlias = _sec0_acc;" in body


def test_requested_alias_history_emits_its_series_replay_and_read():
    cpp = transpile(REPORTER)
    assert "Series<double> _sec0_accAlias;" in cpp
    body = _eval_body(cpp, 0, None)
    replay = (
        "        if (security_series_slot_is_new(0)) {\n"
        "            _sec0_accAlias.push(_sec0_acc);\n"
        "        } else {\n"
        "            _sec0_accAlias.update(_sec0_acc);\n"
        "        }\n"
    )
    assert body.count(replay) == 1
    assert body.count("_req_sec_0 = (_sec0_accAlias[0] - _sec0_accAlias[1]);") == 1


def observe_requested(source, *, cpp=None, bars=None, opt="-O0"):
    bars = list(chart_bars()) if bars is None else bars
    literals = ",\n".join(
        "        Bar{" + ", ".join(repr(value) for value in bar) + "}"
        for bar in bars
    )
    driver = r"""
#include <iomanip>
#include <iostream>
struct ValueCopyObserver : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (sec_id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' '
                      << _req_sec_0 << '\n';
    }
};
int main() {
    std::cout << std::setprecision(17);
    ValueCopyObserver strategy;
    Bar bars[] = {
BARS
    };
    strategy.run(bars, COUNT, "60", "60");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error() << '\n';
        return 1;
    }
    return 0;
}
""".replace("BARS", literals).replace("COUNT", str(len(bars)))
    output = run_emitted_tu(
        transpile(source) if cpp is None else cpp,
        driver, opt=opt, label="requested scalar value copy",
    )
    print(output, end="")
    rows = []
    for line in output.splitlines():
        parts = line.split()
        assert len(parts) == 3 and parts[1] in {"0", "1"}, line
        rows.append((int(parts[0]), parts[1] == "1", float(parts[2])))
    completed = [(timestamp, value) for timestamp, complete, value in rows if complete]
    assert [timestamp for timestamp, _ in completed] == [
        bar[-1] for bar in bars[::4]
    ]
    return bars, completed


def missing_integer_bars():
    # Begin with an unassigned requested candle, then alternate assignments
    # and held values so missingness and finite copy chronology are distinct.
    bars = []
    open_ = 100.0
    closes = (99.0, 98.0, 97.0, 96.0, 97.0, 98.0, 99.0, 100.0,
              99.0, 98.0, 97.0, 96.0, 97.0, 98.0, 99.0, 100.0)
    for index, close in enumerate(closes):
        bars.append((open_, max(open_, close), min(open_, close), close,
                     float(index + 1), index * HOUR_MS))
        open_ = close
    return bars


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_requested_float_copy_preserves_integer_na_before_later_assignment(opt):
    skip_if_no_engine_lib()
    bars = missing_integer_bars()
    _, completed = observe_requested(MISSING_INTEGER_COPY, bars=bars, opt=opt)
    previous = math.nan
    for index, (timestamp, observed) in enumerate(completed):
        # The copy precedes this candle's possible store to the integer.
        if math.isnan(previous):
            assert math.isnan(observed), (timestamp, observed)
        else:
            assert observed == previous, (timestamp, observed, previous)
        group = bars[index * 4:(index + 1) * 4]
        if group[-1][3] > group[0][0]:
            previous = float(index)


@pytest.mark.parametrize("source, source_reads_level", [
    pytest.param(LATE_LOOP_UPDATE, False, id="helper-reads-chart"),
    pytest.param(LATE_SOURCE_INPUT_UPDATE, True, id="source-update-reads-chart"),
])
@pytest.mark.parametrize("opt", ["-O0", "-O2"])
def test_later_loop_write_replays_pre_call_declaration_and_reads_requested_value(
    tmp_path, source, source_reads_level, opt,
):
    """#530: direct helper read or copy-source read with a writer in a loop after the call.

    Not measured: neither script (helper-reads-chart, source-update-reads-chart)
    was read on TradingView. The expected values are hand-derived from Pine
    semantics: level is a non-var global, re-declared on each bar, so a write
    after the call cannot reach the call point at offset 0, and the requested
    read takes the requested value rather than the chart value. Nearest
    measured shapes: direct read and copy read, loop writer after the call.
    The reference base (ecbbfe39) still read the chart value.
    """
    skip_if_no_engine_lib()
    base = reference_codegen("ecbbfe392f993e8ce6d4cf12067f44b1b95dcf51")
    assert base is not None, "reference commit is not in this checkout's history"
    pine = tmp_path / "value-copy.pine"
    pine.write_text(source)
    result = transpile_json(pine, root=base)
    assert result["ok"], result.get("diagnostics")
    _, base_completed = observe_requested(
        source, cpp=result["cpp"], opt=opt,
    )
    bars, completed = observe_requested(source, opt=opt)
    accumulator = 0.0
    base_accumulator = 0.0
    assert [timestamp for timestamp, _ in base_completed] == [
        timestamp for timestamp, _ in completed
    ]
    for index, ((timestamp, observed), (_, base_value)) in enumerate(
        zip(completed, base_completed)
    ):
        # Issue #530 (hand-derived from Pine semantics, not measured): level is
        # first reassigned in a loop after the request, so only its pre-call
        # declaration (requested close) replays while the post-call loop stays
        # outside; reference base still read chart level.
        group = bars[index * 4:(index + 1) * 4]
        requested_close = group[-1][3]
        preceding_chart = bars[index * 4 + 2]
        chart_value = preceding_chart[3] + 2.0
        delta = requested_close if source_reads_level else requested_close - group[0][0]
        level_operand = 0.0 if source_reads_level else requested_close
        expected = accumulator + level_operand
        assert timestamp == index * 4 * HOUR_MS
        assert observed == expected, (timestamp, observed, expected)
        accumulator += delta
        base_delta = chart_value if source_reads_level else requested_close - group[0][0]
        base_chart_operand = 0.0 if source_reads_level else chart_value
        assert base_value == base_accumulator + base_delta + base_chart_operand
        base_accumulator += base_delta


def assert_requested_values(rows, expected):
    assert len(rows) == len(expected)
    for (timestamp, actual), wanted in zip(rows, expected):
        if math.isnan(wanted):
            assert math.isnan(actual), (timestamp, actual, wanted)
        else:
            assert actual == pytest.approx(wanted), (timestamp, actual, wanted)


@pytest.mark.parametrize("source, statement", [
    pytest.param(LATE_COPIED_SOURCE_UPDATE, "for loop", id="copy-loop-after"),
    pytest.param(LATE_COPIED_PLAIN_SOURCE_UPDATE, "assignment", id="copy-assignment-after"),
    pytest.param(LATE_DIRECT_SOURCE_UPDATE, "for loop", id="direct-loop-after"),
    pytest.param(LATE_DIRECT_PLAIN_SOURCE_UPDATE, "assignment", id="direct-assignment-after"),
])
def test_late_global_write_stays_outside_requested_read(source, statement):
    skip_if_no_engine_lib()
    out = transpile_full(source)
    bars, observed = observe_requested(source, cpp=out["cpp"])
    expected = [bars[start + 3][3] for start in range(0, len(bars), 4)]
    # Measured on TradingView with owned scripts (2026-12-02).
    assert_requested_values(observed, expected)

    request_line = next(
        i for i, line in enumerate(source.splitlines(), 1) if line.startswith("htf =")
    )
    warnings = [d for d in out["diagnostics"] if d.level == Level.WARNING]
    assert [(d.code, d.args) for d in warnings] == [
        ("PF-W2014", {"line": request_line, "name": "acc", "statement": statement}),
    ]
    writer = warnings[0].location
    assert (writer.line, writer.col) == (request_line + 1, 1)


def test_early_global_write_is_replayed_in_requested_read():
    skip_if_no_engine_lib()
    bars, observed = observe_requested(EARLY_COPIED_SOURCE_UPDATE)
    expected = [bars[start + 3][3] + 2.0 for start in range(0, len(bars), 4)]
    # A write before the call is part of the requested evaluation.
    assert_requested_values(observed, expected)


@pytest.mark.parametrize("opt", ["-O0", "-O2"])
@pytest.mark.parametrize("chain", [False, True], ids=["copy", "chain"])
def test_late_copied_source_loop_reads_requested_value_not_chart_value(tmp_path, chain, opt):
    """#530: copy read or direct read in the request, writer in a loop after the call.

    copy, and its direct read: TradingView (BINANCE:ETHUSDT.P, 60-minute chart,
    requests on 240, 2026-04-25, 24 sampled bars for copy read with a loop
    writer after the call and 24 sampled bars for direct read with a loop
    writer after the call): both return the requested close and never the
    chart value. chain: not measured (a copy of a copy was not read on
    TradingView); hand-derived from Pine semantics: acc is a non-var global,
    re-declared on each bar, so a write after the call cannot reach the call
    point at offset 0. Nearest measured shape: the copy case. Reference base
    (ecbbfe39) read the chart value.
    """
    skip_if_no_engine_lib()
    source = LATE_COPIED_SOURCE_UPDATE
    if chain:
        source = source.replace("accAlias = acc\n", "accAlias = acc\nnextAlias = accAlias\n")
        source = source.replace('"240", accAlias)', '"240", nextAlias)')
    base = reference_codegen("ecbbfe392f993e8ce6d4cf12067f44b1b95dcf51")
    assert base is not None, "reference commit is not in this checkout's history"
    pine = tmp_path / "late-source-copy.pine"
    pine.write_text(source)
    result = transpile_json(pine, root=base)
    assert result["ok"], result.get("diagnostics")
    bars, observed = observe_requested(source, opt=opt)
    _, previous = observe_requested(source, cpp=result["cpp"], bars=bars, opt=opt)
    control = source.replace('"240", nextAlias)', '"240", acc)').replace(
        '"240", accAlias)', '"240", acc)',
    )
    _, direct = observe_requested(control, bars=bars, opt=opt)
    # Issue #530 (TradingView, BINANCE:ETHUSDT.P, 60-minute chart, requests on
    # 240, 2026-04-25, 24 sampled bars per shape): copy read and direct read
    # with a loop writer after the call both return the requested close; a
    # writer after the call never reaches the requested read (the chain case is
    # hand-derived, not measured). Reference base read the chart value.
    chart_expected = [bars[start + 2][3] + 2.0 for start in range(0, len(bars), 4)]
    requested_expected = [bars[start + 3][3] for start in range(0, len(bars), 4)]
    assert_requested_values(observed, requested_expected)
    assert_requested_values(previous, chart_expected)
    assert_requested_values(direct, requested_expected)
