"""Requested argument history across eager and lazy expression edges.

These independent synthetic value checks need the built engine. TradingView
validation of newly accepted expressions is a separate landing requirement.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from tests._compile import with_unfinished_requested_bars
from tests.test_security_helper_arg_history import (
    _HOUR_MS,
    _HOURLY_OPENS,
    _assert_sampled_sites,
    _assert_values,
    _run_requested,
    _source,
)


# Completed closes cross the condition thresholds in both directions across
# hourly buckets, and intrahour closes also cross them; a global sample must
# keep advancing even when its consumer skips the completed value.
_CHILDREN = (
    (3.0, 9.0, 5.0, 7.0),
    (8.0, 4.0, 2.0, 3.0),
    (5.0, 8.0, 10.0, 9.0),
    (11.0, 5.0, 6.0, 4.0),
    (5.0, 8.0, 11.0, 10.0),
)

# H3 finishes at close 8 (open 7 -> body 1) after H2 body 4, giving b = 3 > 0
# with close > 6 so `close > 6.0 and b > 0` is 1.0 at H3 instead of 0.0
# everywhere. H1 still short-circuits (close 3 <= 6, body 0) before H2 (close 9,
# body 4 -> b = -4), and H4 tests the b == 0 boundary (close 10, body 1 -> b = 0).
_SHORT_CIRCUIT_CHILDREN = (
    (3.0, 9.0, 5.0, 7.0),
    (8.0, 4.0, 2.0, 3.0),
    (5.0, 8.0, 10.0, 9.0),
    (11.0, 5.0, 6.0, 8.0),
    (5.0, 8.0, 11.0, 10.0),
)


def _feeds(children=_CHILDREN):
    return {
        "chart15": (15, children),
        "chart30": (30, tuple((row[1], row[3]) for row in children)),
        "chart60": (60, tuple((row[-1],) for row in children)),
    }


def _previous_completed_sample(hour, children=_CHILDREN):
    return children[hour - 1][-1] - _HOURLY_OPENS[hour - 1] if hour else math.nan


def _evaluations(cpp, children=_CHILDREN):
    # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
    # requested bucket's final value (regular chart and Deep Backtesting), so
    # each completed hourly bucket is evaluated once with no provisional slots.
    _assert_sampled_sites(cpp, 1)
    evaluations = _run_requested(cpp, _feeds(children))
    for rows in evaluations.values():
        assert all(row.complete for row in rows), rows
        assert [row.timestamp for row in rows] == [
            hour * _HOUR_MS for hour in range(len(children))]
        _assert_values([row.open for row in rows], list(_HOURLY_OPENS))
        _assert_values([row.close for row in rows], [row[-1] for row in children])
        assert all(0 <= row.timestamp // _HOUR_MS < len(children) for row in rows)
    counts = [len(evaluations[tag]) for tag in ("chart15", "chart30", "chart60")]
    assert counts == [len(children)] * 3, counts
    return evaluations


def _provisional_evaluations(cpp, children=_CHILDREN):
    # With gaps on, each child bar
    # evaluates its hourly bucket in progress (complete=False for non-final
    # children, complete=True for the closing child), producing 20, 10, and 5
    # rows on chart15, chart30, and chart60.
    _assert_sampled_sites(cpp, 1)
    feeds = _feeds(children)
    evaluations = _run_requested(cpp, feeds)
    for tag, rows in evaluations.items():
        _, hourly_children = feeds[tag]
        expected_timestamps = []
        expected_complete = []
        expected_opens = []
        expected_closes = []
        for hour, bucket_children in enumerate(hourly_children):
            for child, close in enumerate(bucket_children):
                expected_timestamps.append(hour * _HOUR_MS)
                expected_complete.append(child == len(bucket_children) - 1)
                expected_opens.append(_HOURLY_OPENS[hour])
                expected_closes.append(close)
        assert [row.timestamp for row in rows] == expected_timestamps, (tag, rows)
        assert [row.complete for row in rows] == expected_complete, (tag, rows)
        _assert_values([row.open for row in rows], expected_opens)
        _assert_values([row.close for row in rows], expected_closes)
    counts = [len(evaluations[tag]) for tag in ("chart15", "chart30", "chart60")]
    assert counts == [20, 10, 5], counts
    return evaluations


@pytest.mark.parametrize("selected,scale,replacement", [
    pytest.param("b", 1, None, id="direct"),
    pytest.param("twice(b)", 2, None, id="user-positional"),
    pytest.param("twice(v=b)", 2, None, id="user-named"),
    pytest.param("nz(b, -200.0)", 1, -200.0, id="builtin"),
])
def test_global_history_advances_even_when_a_consumer_skips_its_value(selected, scale, replacement):
    cpp = transpile(_source(
        "f(x) => x[1] - x\ntwice(v) => v + v\nb = f(close - open)\n",
        f"close > 6.0 ? {selected} : -100.0",
        lookahead="on",
    ))
    for rows in _evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            if row.close <= 6.0:
                expected = -100.0
            else:
                previous = _previous_completed_sample(hour)
                expected = scale * (previous - (row.close - _HOURLY_OPENS[hour]))
                if replacement is not None and math.isnan(expected):
                    expected = replacement
            _assert_values([row.value], [expected])


@pytest.mark.parametrize("selected,scale,replacement", [
    pytest.param("b", 1, None, id="direct"),
    pytest.param("twice(b)", 2, None, id="user-positional"),
    pytest.param("twice(v=b)", 2, None, id="user-named"),
    pytest.param("nz(b, -200.0)", 1, -200.0, id="builtin"),
])
def test_global_history_advances_across_provisional_skips(selected, scale, replacement):
    # Derivation with gaps on, so each unfinished requested bar is seen, on
    # _CHILDREN: each child bar computes b = prev_completed_body - (close - open)
    # against the previous completed hour's body (na, 6, 0, 4, -3); children
    # with close <= 6.0 skip to -100.0 while children with close > 6.0 read the
    # scaled difference without losing history across skipped provisional bars.
    cpp = transpile(with_unfinished_requested_bars(_source(
        "f(x) => x[1] - x\ntwice(v) => v + v\nb = f(close - open)\n",
        f"close > 6.0 ? {selected} : -100.0",
        lookahead="on",
    )))
    for rows in _provisional_evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            if row.close <= 6.0:
                expected = -100.0
            else:
                previous = _previous_completed_sample(hour)
                expected = scale * (previous - (row.close - _HOURLY_OPENS[hour]))
                if replacement is not None and math.isnan(expected):
                    expected = replacement
            _assert_values([row.value], [expected])


@pytest.mark.parametrize("payload", [
    "close > 6.0 and b > 0",
    "not (close <= 6.0 or b <= 0)",
])
def test_short_circuit_reads_preserve_the_globals_requested_clock(payload):
    # Derivation on _HOURLY_OPENS = (1, 3, 5, 7, 9) and _SHORT_CIRCUIT_CHILDREN
    # final closes (7, 3, 9, 8, 10): bodies x = (6, 0, 4, 1, 1) give
    # b = x[1] - x = (na, 6, -4, 3, 0). At H3 close=8 > 6 and b=3 > 0 gives 1.0
    # for both payloads; at H0 b=na makes `na <= 0` false in v6 so `not (...)` is 1.0.
    expected_by_hour = (
        [1.0, 0.0, 0.0, 1.0, 0.0]
        if "not" in payload
        else [0.0, 0.0, 0.0, 1.0, 0.0]
    )
    cpp = transpile(_source(
        "f(x) => x[1] - x\nb = f(close - open)\n", payload, lookahead="on"))
    for rows in _evaluations(cpp, _SHORT_CIRCUIT_CHILDREN).values():
        _assert_values([row.value for row in rows], expected_by_hour)
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            difference = _previous_completed_sample(hour, _SHORT_CIRCUIT_CHILDREN) - (
                row.close - _HOURLY_OPENS[hour])
            if "not" in payload:
                # A comparison with numeric na is false in v6.
                expected = row.close > 6.0 and not (difference <= 0)
            else:
                expected = row.close > 6.0 and difference > 0
            assert float(expected) == expected_by_hour[hour]
            _assert_values([row.value], [float(expected)])


@pytest.mark.parametrize("payload", [
    "close > 6.0 and b > 0",
    "not (close <= 6.0 or b <= 0)",
])
def test_short_circuit_reads_preserve_provisional_and_completed_clock(payload):
    # Derivation with gaps on, so each unfinished requested bar is seen, on
    # _CHILDREN and _HOURLY_OPENS = (1, 3, 5, 7, 9): H0 finishes with body 6;
    # on chart15, H1 provisional child 0 has close 8 > 6 and body 5, giving
    # b = 6 - 5 = 1 > 0 so both payloads evaluate to 1.0 on that provisional
    # row; every later child evaluates against its previous completed body.
    cpp = transpile(with_unfinished_requested_bars(_source(
        "f(x) => x[1] - x\nb = f(close - open)\n", payload, lookahead="on")))
    evaluations = _provisional_evaluations(cpp, _CHILDREN)
    h1_provisional = [
        row.value for row in evaluations["chart15"]
        if row.timestamp == _HOUR_MS and not row.complete and row.close == 8.0
    ]
    assert h1_provisional == [1.0], h1_provisional
    for rows in evaluations.values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            difference = _previous_completed_sample(hour, _CHILDREN) - (
                row.close - _HOURLY_OPENS[hour])
            if "not" in payload:
                expected = row.close > 6.0 and not (difference <= 0)
            else:
                expected = row.close > 6.0 and difference > 0
            _assert_values([row.value], [float(expected)])


def test_alias_and_builtin_reads_share_the_global_initializers_sample():
    cpp = transpile(_source(
        "f(x) => x[1] - x\nb = f(close - open)\naliasValue = b * 2\n",
        "close > 8.0 ? aliasValue + nz(b) : -300.0",
        lookahead="on",
    ))
    for rows in _evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            if row.close <= 8.0:
                expected = -300.0
            else:
                expected = 3 * (
                    _previous_completed_sample(hour) - (row.close - _HOURLY_OPENS[hour]))
            _assert_values([row.value], [expected])


def test_alias_and_builtin_reads_share_provisional_global_sample():
    # Derivation with gaps on, so each unfinished requested bar is seen, on
    # _CHILDREN: aliasValue + nz(b) = 3 * b whenever close > 8.0 (e.g. H0
    # child 1 close=9 -> na, H2 child 2 close=10 -> 3*(0-5)=-15, H3 child 0
    # close=11 -> 3*(4-4)=0, H4 child 2 close=11 -> 3*(-3-2)=-15), and -300.0
    # whenever close <= 8.0, without advancing the sample ring on provisional bars.
    cpp = transpile(with_unfinished_requested_bars(_source(
        "f(x) => x[1] - x\nb = f(close - open)\naliasValue = b * 2\n",
        "close > 8.0 ? aliasValue + nz(b) : -300.0",
        lookahead="on",
    )))
    for rows in _provisional_evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            if row.close <= 8.0:
                expected = -300.0
            else:
                expected = 3 * (
                    _previous_completed_sample(hour) - (row.close - _HOURLY_OPENS[hour]))
            _assert_values([row.value], [expected])


def test_argument_is_evaluated_before_a_linear_helpers_branches_and_repeated_reads():
    cpp = transpile(_source(
        "f(x) => x[1] - x\n"
        "selectValue(v) =>\n"
        "    result = 0.0\n"
        "    if close > open\n"
        "        result := v + v\n"
        "    else\n"
        "        result := -v\n"
        "    result\n",
        "selectValue(v=f(close - open))",
        lookahead="on",
    ))
    for rows in _evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            previous = _previous_completed_sample(hour)
            difference = previous - (row.close - _HOURLY_OPENS[hour])
            expected = 2 * difference if row.close > row.open else -difference
            _assert_values([row.value], [expected])


def test_argument_is_evaluated_before_branches_across_provisional_bars():
    # Derivation with gaps on, so each unfinished requested bar is seen, on
    # _CHILDREN: each child evaluates v = prev_completed_body - (close - open)
    # once before selectValue branches on close > open (2 * v when close > open,
    # -v when close <= open), updating the current slot in place across
    # provisional and completed bars of the same hour.
    cpp = transpile(with_unfinished_requested_bars(_source(
        "f(x) => x[1] - x\n"
        "selectValue(v) =>\n"
        "    result = 0.0\n"
        "    if close > open\n"
        "        result := v + v\n"
        "    else\n"
        "        result := -v\n"
        "    result\n",
        "selectValue(v=f(close - open))",
        lookahead="on",
    )))
    for rows in _provisional_evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            previous = _previous_completed_sample(hour)
            difference = previous - (row.close - _HOURLY_OPENS[hour])
            expected = 2 * difference if row.close > row.open else -difference
            _assert_values([row.value], [expected])


@pytest.mark.parametrize("payload", [
    "twice(nz(f(close - open), -200.0))",
    "nz(twice(v=f(close - open)), -400.0)",
])
def test_nested_eager_user_and_builtin_arguments_sample_the_written_call_once(payload):
    cpp = transpile(_source(
        "f(x) => x[1] - x\ntwice(v) => v + v\n", payload,
        lookahead="on",
    ))
    for rows in _evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            difference = _previous_completed_sample(hour) - (
                row.close - _HOURLY_OPENS[hour])
            expected = -400.0 if math.isnan(difference) else 2 * difference
            _assert_values([row.value], [expected])


@pytest.mark.parametrize("payload", [
    "twice(nz(f(close - open), -200.0))",
    "nz(twice(v=f(close - open)), -400.0)",
])
def test_nested_eager_arguments_sample_once_across_provisional_bars(payload):
    # Derivation with gaps on, so each unfinished requested bar is seen, on
    # _CHILDREN: each child evaluates difference = prev_completed_body - (close
    # - open) once (-400.0 on H0 where prev_completed_body is na, else 2 *
    # difference) without advancing the sample ring on provisional recomputes.
    cpp = transpile(with_unfinished_requested_bars(_source(
        "f(x) => x[1] - x\ntwice(v) => v + v\n", payload,
        lookahead="on",
    )))
    for rows in _provisional_evaluations(cpp).values():
        for row in rows:
            hour = row.timestamp // _HOUR_MS
            difference = _previous_completed_sample(hour) - (
                row.close - _HOURLY_OPENS[hour])
            expected = -400.0 if math.isnan(difference) else 2 * difference
            _assert_values([row.value], [expected])
