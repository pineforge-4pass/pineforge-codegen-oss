"""Requested argument history across eager and lazy expression edges.

These independent synthetic value checks need the built engine. TradingView
validation of newly accepted expressions is a separate landing requirement.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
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
    # TradingView reading: on historical bars a lookahead_on request reads the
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
