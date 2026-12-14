"""Requested-bar history of an unconditionally called helper's argument.

The hourly inputs and arithmetic below are independent of generated output.
Every helper call in these Pine scripts runs on every requested bar; sparse
calls and branches around calls are deliberately outside this contract.

Derived arguments have one push and one update per written call.
A global binding has one completed-bar push across all its reads.

Runtime probes reuse the native synthetic-bar harness, including its engine
skip guard, from test_security_helper_local_var. A skip is not a runtime
verdict: the maintainer must run these cases with the paired built engine.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import NamedTuple

import pytest

from pineforge_codegen import transpile
from tests._compile import historical_security_lookahead_projection_setup
from tests.test_security_helper_local_var import _compile_and_run, _eval_body


_REPORTER = """//@version=6
strategy('Helper history')
f(x) => x[2] - x
a = ta.sma(close, 3)
b = f(a)
c = request.security(syminfo.tickerid, '60', b)
plot(c)
"""

_HOURLY_OPENS = (1.0, 3.0, 5.0, 7.0, 9.0)
_CHART_CLOSES = (
    (1.0, 2.0, 3.0, 3.0),
    (4.0, 5.0, 6.0, 6.0),
    (7.0, 8.0, 9.0, 9.0),
    (10.0, 11.0, 12.0, 12.0),
    (13.0, 14.0, 15.0, 15.0),
)
_HOUR_MS = 60 * 60 * 1000


class _Evaluation(NamedTuple):
    timestamp: int
    complete: bool
    open: float
    close: float
    value: float | str


def _hourly_closes() -> list[float]:
    return [children[-1] for children in _CHART_CLOSES]


def _body_samples() -> list[float]:
    return [close - open_ for open_, close in zip(_HOURLY_OPENS, _hourly_closes())]


def _sma(samples: list[float], length: int) -> list[float]:
    """Cold Pine SMA: retain the warmup bars as na-valued samples."""
    return [
        math.nan if i + 1 < length else sum(samples[i + 1 - length : i + 1]) / length
        for i in range(len(samples))
    ]


def _history(samples: list[float], offset: int) -> list[float]:
    """All calls here execute once per requested slot, including na samples."""
    return [
        samples[i - offset] if i >= offset else math.nan
        for i in range(len(samples))
    ]


def _difference(samples: list[float], offset: int = 2) -> list[float]:
    return [past - current for past, current in zip(_history(samples, offset), samples)]


def _assert_values(actual: list[float], expected: list[float]) -> None:
    assert len(actual) == len(expected), (actual, expected)
    for i, (observed, wanted) in enumerate(zip(actual, expected)):
        if math.isnan(wanted):
            assert math.isnan(observed), f"slot {i}: expected na, got {observed}"
        else:
            assert not math.isnan(observed), f"slot {i}: expected {wanted}, got na"
            assert observed == pytest.approx(wanted), f"slot {i}"


def _source(definitions: str, payload: str, *, lookahead: str = "off") -> str:
    return (
        '//@version=6\nstrategy("requested helper argument history")\n'
        + definitions
        + "\nc = request.security(syminfo.tickerid, '60', "
        + payload
        + f", lookahead=barmerge.lookahead_{lookahead})\nplot(c)\n"
    )


_OBSERVER = r"""
#include <iomanip>
#include <iostream>
LOOKAHEAD_PROJECTION_DECLS

struct RequestedHistoryObserver : GeneratedStrategy {
    const char* tag = "";

    void evaluate_security(int sec_id, const Bar& bar, bool is_complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, is_complete);
        if (sec_id == OBSERVED_ID) {
            std::cout << tag << ' ' << bar.timestamp << ' ' << is_complete
                      << ' ' << bar.open << ' ' << bar.close
                      << ' ' << OBSERVED_VALUE << '\n';
        }
    }
};

int main() {
    std::cout << std::setprecision(17);
"""


def _run_requested(
    cpp: str,
    feeds: dict[str, tuple[int, tuple[tuple[float, ...], ...]]] | None = None,
    *,
    value_expression: str | None = None,
    sec_id: int = 0,
    group_minutes: int = 60,
    text_result: bool = False,
    session: str | None = None,
    historical_security_lookahead_projection: bool | None = None,
) -> dict[str, list[_Evaluation]]:
    """Observe the real requested evaluator during the normal native run.

    Each feed is (chart minutes, five groups of chart closes). The first child
    opens at its specified group open; later children open at the previous
    child close. These valid OHLC bars aggregate to the inputs of the oracle.
    No engine callbacks, slot flags or generated histories are mocked.
    Observe a selected request, or a tuple component via value_expression.
    text_result retains a single-line string result verbatim, including empty.
    session sets the regular market window in UTC without trimming the feed.
    """
    if feeds is None:
        feeds = {"chart15": (15, _CHART_CLOSES)}
    decls, setup = historical_security_lookahead_projection_setup(
        historical_security_lookahead_projection
    )
    indented_setup = f"        {setup}" if setup else ""
    if session is not None:
        indented_setup += f'        strategy.set_syminfo_session("{session}");\n'
    runs = []
    for tag, (minutes, groups) in feeds.items():
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", tag)
        assert len(groups) == len(_HOURLY_OPENS), (
            f"NOT COMPARED: {tag} has {len(groups)} groups, expected {len(_HOURLY_OPENS)}"
        )
        bars = []
        for group, (open_, children) in enumerate(zip(_HOURLY_OPENS, groups)):
            assert len(children) * minutes == group_minutes, (
                f"NOT COMPARED: {tag} group {group} spans {len(children) * minutes} minutes, "
                f"expected {group_minutes}"
            )
            for child, close in enumerate(children):
                timestamp = (group * group_minutes + child * minutes) * 60_000
                fields = (open_, max(open_, close), min(open_, close), close, 1.0)
                bars.append(
                    "        Bar{"
                    + ", ".join(repr(value) for value in fields)
                    + f", {timestamp}}}"
                )
                open_ = close
        runs.append(
            "    {\n"
            "        RequestedHistoryObserver strategy;\n"
            + indented_setup
            + f'        strategy.tag = "{tag}";\n'
            "        Bar bars[] = {\n"
            + ",\n".join(bars)
            + "\n        };\n"
            + f'        strategy.run(bars, {len(bars)}, "{minutes}", "{minutes}");\n'
            + "        if (!strategy.last_error().empty()) {\n"
            + "            std::cerr << strategy.last_error(); return 1;\n"
            + "        }\n"
            + "    }\n"
        )
    value = value_expression if value_expression is not None else f"_req_sec_{sec_id}"
    if text_result:
        value = f"static_cast<const std::string&>({value})"
    observer = (
        _OBSERVER.replace("LOOKAHEAD_PROJECTION_DECLS", decls)
        .replace("OBSERVED_ID", str(sec_id))
        .replace("OBSERVED_VALUE", value)
    )
    output = _compile_and_run(cpp + observer + "".join(runs) + "    return 0;\n}\n")
    evaluations: dict[str, list[_Evaluation]] = {tag: [] for tag in feeds}
    for line in output.splitlines():
        fields = line.split(" ", 5) if text_result else line.split()
        assert len(fields) == 6, f"NOT COMPARED: expected 6 fields, received {fields!r}"
        tag, timestamp, complete, open_, close, value = fields
        assert tag in evaluations, f"NOT COMPARED: expected a tag in {list(feeds)}, received {tag!r}"
        assert complete in {"0", "1"}, f"NOT COMPARED: expected 0 or 1, received {complete!r}"
        evaluations[tag].append(
            _Evaluation(
                int(timestamp), complete == "1", float(open_), float(close),
                value if text_result else float(value),
            )
        )
    return evaluations


def _assert_completed(rows: list[_Evaluation], expected: list[float]) -> None:
    completed = [row for row in rows if row.complete]
    times = [row.timestamp for row in completed]
    wanted = [hour * _HOUR_MS for hour in range(len(_HOURLY_OPENS))]
    assert times == wanted, f"NOT COMPARED: expected completed hours {wanted}, got {times}"
    _assert_values([row.open for row in completed], list(_HOURLY_OPENS))
    _assert_values([row.close for row in completed], _hourly_closes())
    _assert_values([row.value for row in completed], expected)


def _assert_sampled_sites(cpp: str, count: int, *, bound: int = 0) -> None:
    """Count per-call samples and completed global histories separately."""
    body = _eval_body(cpp, 0, None)
    operations = re.findall(r'(\b\w+(?:\["[^"]+"\])?)\.(push|update)\s*\(', body)
    pushes = Counter(target for target, operation in operations if operation == "push")
    updates = Counter(target for target, operation in operations if operation == "update")
    sampled = pushes.keys() & updates.keys()
    assert len(sampled) == count, body
    for target in sampled:
        assert pushes[target] == updates[target] == 1, body
    globals_ = re.findall(r"^    Series<double> (_sec0_expr_hist_\d+)\b", cpp, re.M)
    assert len(globals_) == bound, (globals_, body)
    for target in globals_:
        assert pushes[target] == 1 and updates[target] == 0, body
        assert f"{target}[" in body, body


def test_exact_reporter_transpiles():
    # Base 063c4e30 raises at security.py:1722, before any native harness.
    cpp = transpile(_REPORTER)
    assert "class GeneratedStrategy" in cpp


def test_reporter_uses_requested_sma_and_preserves_na_argument_samples():
    cpp = transpile(_REPORTER)
    _assert_sampled_sites(cpp, 0, bound=1)
    # Hourly SMA samples are na,na,6,9,12. Their two-call differences are
    # na,na,na,na,6-12. In contrast the last chart SMA is (14+15+15)/3.
    samples = _sma(_hourly_closes(), 3)
    _assert_completed(_run_requested(cpp)["chart15"], _difference(samples))


def test_reporter_lookahead_on_uses_completed_requested_bars_only():
    pine = _REPORTER.replace(
        "'60', b)", "'60', b, lookahead=barmerge.lookahead_on)"
    )
    cpp = transpile(pine)
    # The oracle and observer comparison both use completed requested bars.
    samples = _sma(_hourly_closes(), 3)
    _assert_completed(_run_requested(cpp)["chart15"], _difference(samples))


@pytest.mark.parametrize(
    "definitions,payload,bound",
    [
        pytest.param("f(x) => x[2] - x\n", "f(close - open)", 0, id="inline-arithmetic"),
        pytest.param("f(x) => x[2] - x\nd = close - open\n", "f(d)", 1, id="bound-arithmetic"),
    ],
)
def test_arithmetic_argument_history_uses_requested_values(definitions, payload, bound):
    cpp = transpile(_source(definitions, payload))
    _assert_sampled_sites(cpp, 1 - bound, bound=bound)
    # Samples 2,3,4,5,6 yield na,na,2-4,3-5,4-6.
    _assert_completed(_run_requested(cpp)["chart15"], _difference(_body_samples()))


def test_nested_helper_result_is_sampled_on_requested_bars():
    cpp = transpile(
        _source("f(x) => x[2] - x\ng(y) => y * 2\n", "f(g(close))")
    )
    _assert_sampled_sites(cpp, 1)
    # g supplies 6,12,18,24,30; two-call differences are na,na,-12,-12,-12.
    samples = [2 * close for close in _hourly_closes()]
    _assert_completed(_run_requested(cpp)["chart15"], _difference(samples))


@pytest.mark.parametrize(
    "payload,scale,derived,bound",
    [
        pytest.param("f(d) + f(2*d)", 2, 1, 1, id="different-arguments"),
        pytest.param("f(d) + f(d)", 1, 0, 1, id="shared-global"),
        pytest.param("f(1*d) + f(1*d)", 1, 2, 0, id="independent-expressions"),
    ],
)
def test_two_written_calls_use_the_argument_history_owner(payload, scale, derived, bound):
    cpp = transpile(_source("f(x) => x[2] - x\nd = close - open\n", payload))
    _assert_sampled_sites(cpp, derived, bound=bound)
    first = _difference(_body_samples())
    second = _difference([scale * sample for sample in _body_samples()])
    expected = [left + right for left, right in zip(first, second)]
    # After two na slots: (-2)+(-4)=-6, or (-2)+(-2)=-4.
    _assert_completed(_run_requested(cpp)["chart15"], expected)


def test_two_reads_of_one_bound_call_sample_its_argument_once():
    cpp = transpile(
        _source("f(x) => x[2] - x\nd = close - open\nb = f(d)\n", "b + b")
    )
    _assert_sampled_sites(cpp, 0, bound=1)
    # b has samples na,na,-2,-2,-2; reading b twice adds no executions.
    expected = [2 * value for value in _difference(_body_samples())]
    _assert_completed(_run_requested(cpp)["chart15"], expected)


@pytest.mark.parametrize("offset", [7, 0], ids=["unavailable-seven", "current-zero"])
def test_constant_offsets_keep_missing_history_and_current_sample_distinct(offset):
    cpp = transpile(_source(f"f(x) => x[{offset}] - x\n", "f(close - open)"))
    # Five calls cannot supply [7]; [0] is each call's current argument.
    # Thus the expectations are five na values or five (d-d)=0 values.
    expected = _difference(_body_samples(), offset)
    _assert_completed(_run_requested(cpp)["chart15"], expected)


def test_two_offsets_of_one_parameter_share_one_sample_per_call():
    cpp = transpile(
        _source("f(x) => x[1] + x[2] - 2*x\nd = close - open\n", "f(d)")
    )
    _assert_sampled_sites(cpp, 0, bound=1)
    samples = _body_samples()
    expected = [
        previous + older - 2 * current
        for previous, older, current in zip(
            _history(samples, 1), _history(samples, 2), samples
        )
    ]
    # First two slots lack history; then (d-1)+(d-2)-2*d=-3.
    _assert_completed(_run_requested(cpp)["chart15"], expected)


@pytest.mark.parametrize("producer", ["sma", "arithmetic"])
def test_existing_global_history_is_an_independent_oracle(producer):
    # These contain no helper and must already pass on base 063c4e30.
    if producer == "sma":
        pine = _source("a = ta.sma(close, 3)\n", "a[2] - a")
        samples = _sma(_hourly_closes(), 3)
    else:
        pine = _source("d = close - open\n", "d[2] - d")
        samples = _body_samples()
    cpp = transpile(pine)
    _assert_completed(_run_requested(cpp)["chart15"], _difference(samples))


def test_same_requested_slot_uses_completed_argument_without_extra_history():
    # All feeds have the same five final hourly O/C pairs. H4 first reaches
    # close 18 on the finer feeds, then finishes at 15.
    # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
    # requested bucket's final value (regular chart and Deep Backtesting), so
    # each completed hourly bucket is evaluated once and H4's intrahour 18
    # never enters the requested helper history.
    revised = _CHART_CLOSES[:-1] + ((13.0, 18.0, 15.0, 15.0),)
    feeds = {
        "chart15": (15, revised),
        "chart30": (30, tuple((row[1], row[3]) for row in revised)),
        "chart60": (60, tuple((row[-1],) for row in revised)),
    }
    pine = _REPORTER.replace(
        "'60', b)", "'60', b, lookahead=barmerge.lookahead_on)"
    )
    cpp = transpile(pine)
    _assert_sampled_sites(cpp, 0, bound=1)
    evaluations = _run_requested(cpp, feeds)
    expected = _difference(_sma(_hourly_closes(), 3))
    h4_counts = []
    for tag, rows in evaluations.items():
        assert all(row.complete for row in rows), (tag, rows)
        _assert_completed(rows, expected)
        h4 = [row for row in rows if row.timestamp == 4 * _HOUR_MS]
        h4_counts.append(len(h4))
        assert len(h4) == 1, (tag, h4)
        _assert_values([h4[0].close], [15.0])
        _assert_values([h4[0].value], [expected[-1]])
    expected_slots = Counter(hour * _HOUR_MS for hour in range(len(_HOURLY_OPENS)))
    assert all(
        Counter(row.timestamp for row in rows if row.complete) == expected_slots
        for rows in evaluations.values()
    ), evaluations
    assert h4_counts == [1, 1, 1], h4_counts


def test_same_requested_slot_replaces_provisional_argument_without_extra_history():
    # Derivation under explicit historical_security_lookahead_projection=0 on
    # H0..H3 completed closes (3, 6, 9, 12) (hourly SMA(3) = na, na, 6, 9) and
    # H4 intrahour closes (13, 18, 15, 15): H0..H3 return na on every child; on
    # H4, a[2] stays H2's completed SMA (6) while current SMA(3) = (9 + 12 + c)/3,
    # so b = 6 - (9 + 12 + c)/3 gives -16/3 at close 13, -7 at provisional close
    # 18, and -6 when close 15 replaces the provisional argument in place.
    revised = _CHART_CLOSES[:-1] + ((13.0, 18.0, 15.0, 15.0),)
    feeds = {
        "chart15": (15, revised),
        "chart30": (30, tuple((row[1], row[3]) for row in revised)),
        "chart60": (60, tuple((row[-1],) for row in revised)),
    }
    pine = _REPORTER.replace(
        "'60', b)", "'60', b, lookahead=barmerge.lookahead_on)"
    )
    cpp = transpile(pine)
    _assert_sampled_sites(cpp, 0, bound=1)
    evaluations = _run_requested(
        cpp, feeds, historical_security_lookahead_projection=False
    )
    expected_completed = _difference(_sma(_hourly_closes(), 3))
    expected_h4 = {
        "chart15": (
            [False, False, False, True],
            [13.0, 18.0, 15.0, 15.0],
            [-16.0 / 3.0, -7.0, -6.0, -6.0],
        ),
        "chart30": (
            [False, True],
            [18.0, 15.0],
            [-7.0, -6.0],
        ),
        "chart60": (
            [True],
            [15.0],
            [-6.0],
        ),
    }
    h4_counts = []
    for tag, rows in evaluations.items():
        _, hourly_children = feeds[tag]
        assert len(rows) == sum(len(children) for children in hourly_children), (tag, rows)
        _assert_completed(rows, expected_completed)
        early = [row for row in rows if row.timestamp < 4 * _HOUR_MS]
        assert all(math.isnan(row.value) for row in early), (tag, early)
        h4 = [row for row in rows if row.timestamp == 4 * _HOUR_MS]
        h4_counts.append(len(h4))
        want_complete, want_closes, want_values = expected_h4[tag]
        assert [row.complete for row in h4] == want_complete, (tag, h4)
        _assert_values([row.close for row in h4], want_closes)
        _assert_values([row.value for row in h4], want_values)
    assert h4_counts == [4, 2, 1], h4_counts


@pytest.mark.parametrize(
    "definitions,payload",
    [
        pytest.param("id(x) => x\n", "id(close - open)", id="value-only-derived"),
        pytest.param("f(src) => src[1]\n", "f(close)", id="direct-bar-history"),
    ],
)
def test_existing_value_and_direct_history_forms_transpile(definitions, payload):
    assert "class GeneratedStrategy" in transpile(_source(definitions, payload))


@pytest.mark.parametrize(
    "definitions,payload,offset",
    [
        pytest.param("id(x) => x\n", "id(close - open)", None, id="value-only-derived"),
        pytest.param("f(src) => src[1]\n", "f(close)", 1, id="direct-bar-history"),
    ],
)
def test_existing_value_and_direct_history_forms_compile_and_run(
    definitions, payload, offset
):
    # Compatibility fallback authorized by the brief: compare behavior
    # through the compiler/runtime, rather than inventing names for new
    # members or claiming byte identity from normalized generated text.
    cpp = transpile(_source(definitions, payload))
    expected = _body_samples() if offset is None else _history(_hourly_closes(), offset)
    # Value-only: 2,3,4,5,6. Direct [1]: na,3,6,9,12.
    _assert_completed(_run_requested(cpp)["chart15"], expected)
