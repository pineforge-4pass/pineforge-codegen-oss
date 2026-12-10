"""#466 follow-ups: a conditional helper call has one clock and one state.

The review of the #466 change left notes on what a conditional
``request.security`` helper call still got wrong. Each test here has one of
them as its target:

* a ``ta.*`` site the evaluator computed where it opens advanced with the
  requested bar, while ``x[1]`` beside it held the last completed argument
  (N1);
* a ``var`` kept the seed of the first run that reached it, even when that
  run was a provisional one the completed evaluation replaced (N3);
* a call a helper reads in two arms was lowered once per arm, each lowering
  with its own state behind the call's single flag (N5).

As in the #466 rows, the expectations are the issue's call-site rule on a
synthetic feed: there is no stored fixture. The local-copy control is the one
expectation measured on TradingView with owned scripts (2026-12-05).
"""

from __future__ import annotations

import math
import warnings

import pytest

from pineforge_codegen import transpile
from tests._compile import (
    historical_security_lookahead_projection_setup,
    run_emitted_tu,
)


_START = 1_743_465_600_000
_BAR_MS = 15 * 60_000
_TIMES = [_START + i * _BAR_MS for i in range(16)]
_TAKEN = (0, 2, 7, 8, 12, 15)


def _report_cell(text):
    print(text)
    warnings.warn(text, UserWarning, stacklevel=2)


_DRIVER = r"""
#include <iomanip>
#include <iostream>
#include <vector>
LOOKAHEAD_PROJECTION_DECLS
struct Observer : GeneratedStrategy {
    void evaluate_security(int id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(id, bar, complete);
        if (id == 0)
            std::cout << bar.timestamp << ' ' << complete << ' ' << bar.close << ' '
                      << bar.high << ' ' << _req_sec_0 << '\n';
    }
};
int main() {
    Observer strategy;
    LOOKAHEAD_PROJECTION_SETUP
    std::cout << std::setprecision(17);
    std::vector<Bar> bars = {BARS};
    strategy.run(bars.data(), bars.size(), "5", "5");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 1;
    }
    return 0;
}
"""


def _rows(source, highs, label, *, historical_security_lookahead_projection=None, taken=_TAKEN):
    """Evaluator rows ``(requested bar, complete, close, high, value)``.

    The #466 feed: three five-minute children per requested bar, with the
    first child closing on the opposite side of open from the completed bar.
    On historical ``lookahead_on`` requests each completed bucket is evaluated
    once with its final values unless ``historical_security_lookahead_projection``
    is explicitly set to ``False``, in which case each in-progress child is
    evaluated provisionally before the closing child confirms the bucket.
    ``highs(i)`` gives the highs of the three children of requested bar ``i``.
    """
    bars = [
        f"Bar{{10, {highs(i)[child]}, 9, {11 if take else 9}, 1, {timestamp + child * 300_000}LL}}"
        for i, timestamp in enumerate(_TIMES)
        for child, take in enumerate((i not in taken, i in taken, i in taken))
    ]
    decls, setup = historical_security_lookahead_projection_setup(
        historical_security_lookahead_projection
    )
    driver = (
        _DRIVER.replace("LOOKAHEAD_PROJECTION_DECLS", decls)
        .replace("LOOKAHEAD_PROJECTION_SETUP", setup)
        .replace("BARS", ",\n".join(bars))
    )
    output = run_emitted_tu(transpile(source), driver, opt="-O2", label=label)
    raw = [line.split() for line in output.splitlines()]
    assert all(len(row) == 5 and row[1] in ("0", "1") for row in raw), (
        f"NOT COMPARED: expected five columns with a completion flag; received {raw}"
    )
    index = {t: i for i, t in enumerate(_TIMES)}
    observed = {int(row[0]) for row in raw}
    assert observed == index.keys(), (
        f"NOT COMPARED: evaluator opens {sorted(observed)}, expected {_TIMES}"
    )
    rows = [(index[int(t)], flag == "1", float(close), float(high), float(value))
            for t, flag, close, high, value in raw]
    completed = [i for i, complete, *_ in rows if complete]
    assert completed == list(range(len(_TIMES))), (
        f"NOT COMPARED: completed bars {completed}, expected one each of {len(_TIMES)}"
    )
    completed_takes = [i for i, complete, close, *_ in rows if complete and close > 10]
    assert completed_takes == list(taken), (
        f"NOT COMPARED: completed calls {completed_takes}, expected {taken}"
    )
    if historical_security_lookahead_projection is False:
        provisional = [i for i, complete, *_ in rows if not complete]
        expected_provisional = [i for i in range(len(_TIMES)) for _ in range(2)]
        assert provisional == expected_provisional, (
            f"NOT COMPARED: provisional bars {provisional}, expected {expected_provisional}"
        )
        provisional_takes = [i for i, complete, close, *_ in rows
                             if not complete and close > 10]
        assert provisional_takes == list(range(len(_TIMES))), (
            f"NOT COMPARED: provisional calls {provisional_takes}, "
            f"expected one per bucket of {len(_TIMES)}"
        )
    else:
        # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
        # requested bucket's final value (regular chart and Deep Backtesting), so
        # each completed bucket is evaluated once with no provisional rows.
        assert all(complete for _, complete, *_ in rows), (
            f"NOT COMPARED: expected one completed evaluation per bucket, observed {rows}"
        )
    return rows


_LATE_CALLS = (2, 5, 6, 10, 14, 15)


def _last_call_value(values, calls, bar, depth):
    """The last argument at or before the chosen context bar, or na."""
    return next((values[j] for j in reversed(calls) if j <= bar - depth), math.nan)


@pytest.mark.parametrize("depth", (1, 2), ids=("previous-bar", "two-bars-back"))
def test_parameter_keeps_one_entry_per_requested_bar_from_its_first_call(depth):
    source = f"""//@version=6
strategy("First call on the third bar")
lag(float x) => x[{depth}]
out = request.security(syminfo.tickerid, "15", close > open ? lag(high) : -2, lookahead=barmerge.lookahead_on)
plot(out)
"""
    rows = _rows(source, lambda i: (20 + i,) * 3, "argument after gaps", taken=_LATE_CALLS)
    # TradingView chart measurements give one entry per bar for the parameter.
    for i, _, close, _, value in rows:
        prior = [j for j in _LATE_CALLS if j <= i - depth]
        if close > 10 and not prior:
            assert math.isnan(value), (i, depth, value)
        else:
            expected = 20 + prior[-1] if close > 10 else -2
            assert value == expected, (i, depth, value, expected)


def test_local_and_parameter_share_history_two_requested_bars_back():
    """Its expectation is measured on TradingView with owned scripts (2026-12-05)."""
    source = """//@version=6
strategy("Two histories in a conditional call")
lag(float x) =>
    y = x
    y[2] - x[2]
out = request.security(syminfo.tickerid, "15", close > open ? lag(high) : -2, lookahead=barmerge.lookahead_on)
plot(out)
"""
    highs = [20 + i for i in range(len(_TIMES))]
    rows = _rows(source, lambda i: (highs[i],) * 3, "local minus parameter", taken=_LATE_CALLS)
    for i, _, close, _, value in rows:
        if close <= 10:
            assert value == -2, (i, value)
        else:
            prior = _last_call_value(highs, _LATE_CALLS, i, 2)
            if math.isnan(prior):
                assert math.isnan(value), (i, value)
            else:
                assert value == 0, (i, value, prior)


# --- N1 ---------------------------------------------------------------------

_TA_HELPER = """//@version=6
strategy("Call clock ta")
f(float x) => ta.sma(x[1], 2) * 1000 + x[1]
"""

# name -> (script, how many times the payload adds the call's value). Both
# keep the ta.sma site out of the lazy inline form: the evaluator computed
# it where it opens, on every requested bar.
_CALL_CLOCK_TA = {
    # A multi-statement helper anywhere in the payload keeps every ta.* site
    # in the opening block.
    "beside-a-multi-statement-helper": (
        _TA_HELPER + """g() =>
    a = high - low
    a
out = request.security(syminfo.tickerid, "15", (close > open ? nz(f(high), -1) : -2) + g() * 0, lookahead=barmerge.lookahead_on)
plot(out)
""",
        1,
    ),
    # ``v + v`` reaches the site twice: one value, one advance per run.
    "reached-twice": (
        _TA_HELPER + """twice(float v) => v + v
out = request.security(syminfo.tickerid, "15", close > open ? nz(twice(f(high)), -1) : -2, lookahead=barmerge.lookahead_on)
plot(out)
""",
        2,
    ),
}


@pytest.mark.parametrize("name", sorted(_CALL_CLOCK_TA))
def test_hoisted_ta_follows_the_call_clock(name):
    # Requested bar i has high 20 + i. At a run of the call, x[1] is the high
    # of the last completed call and ta.sma(x[1], 2) the mean of that and of
    # the completed call before it. Skipped bars retain the argument. The value
    # keeps them apart, 1000 * mean + x[1].
    source, reaches = _CALL_CLOCK_TA[name]
    rows = _rows(source, lambda i: (20 + i,) * 3, f"ta.* on a conditional call's clock ({name})")
    for i, complete, close, _high, value in rows:
        prior = [j for j in _TAKEN if j < i]
        if close <= 10:
            expected = -2
        elif len(prior) < 2:
            expected = -1
        else:
            lagged = 20 + prior[-1]
            expected = reaches * ((lagged + 20 + prior[-2]) / 2 * 1000 + lagged)
        part = value / reaches
        assert value == expected, (
            f"bar {i} complete={complete}: value {value}, expected {expected}; "
            f"as 1000 * mean + x[1] it reads mean {(part - part % 500) / 1000}, "
            f"x[1] {part % 500}; completed calls before this bar {prior}"
        )


@pytest.mark.parametrize("name", sorted(_CALL_CLOCK_TA))
def test_hoisted_ta_follows_the_call_clock_with_provisional_evaluations(name):
    # Derivation under explicit historical_security_lookahead_projection=0 on
    # three 5m children per 15m bucket (high 20 + i): provisional runs on
    # untaken buckets' first child and taken buckets' second child read x[1]
    # and ta.sma(x[1], 2) from completed prior calls in _TAKEN only, never
    # advancing the call-clock SMA on an unconfirmed child.
    source, reaches = _CALL_CLOCK_TA[name]
    rows = _rows(
        source,
        lambda i: (20 + i,) * 3,
        f"ta.* on a conditional call's clock with provisional runs ({name})",
        historical_security_lookahead_projection=False,
    )
    for i, complete, close, _high, value in rows:
        prior = [j for j in _TAKEN if j < i]
        if close <= 10:
            expected = -2
        elif len(prior) < 2:
            expected = -1
        else:
            lagged = 20 + prior[-1]
            expected = reaches * ((lagged + 20 + prior[-2]) / 2 * 1000 + lagged)
        part = value / reaches
        assert value == expected, (
            f"bar {i} complete={complete}: value {value}, expected {expected}; "
            f"as 1000 * mean + x[1] it reads mean {(part - part % 500) / 1000}, "
            f"x[1] {part % 500}; completed calls before this bar {prior}"
        )


# --- N3 ---------------------------------------------------------------------

# The ``var`` reaches the conditional call through a global's initializer:
# under a helper's own ternary it is refused, before #466 and now
# (tests/test_issue_466_sparse_call_review.py).
_VAR_SEED = """//@version=6
strategy("Call clock var seed")
first(int x) =>
    var float seed = high
    x[1] > 0 ? seed : seed
kept = close > open ? first(time) : -2
out = request.security(syminfo.tickerid, "15", kept, lookahead=barmerge.lookahead_on)
plot(out)
"""


def test_var_seed_comes_from_the_confirmed_run():
    # A requested bar's high rises with each child (20, 21, 22 on bucket 0).
    # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
    # requested bucket's final value (regular chart and Deep Backtesting), so
    # the first call sees the completed bucket's high (22) and keeps it.
    rows = _rows(
        _VAR_SEED, lambda i: (20 + 10 * i, 21 + 10 * i, 22 + 10 * i),
        "var seed on a conditional call")
    first = _TAKEN[0]
    confirmed = [high for i, complete, close, high, _ in rows
                 if i == first and close > 10 and complete]
    assert confirmed == [22.0], (
        f"NOT COMPARED: expected confirmed first-call high [22.0], observed {confirmed}"
    )
    for i, complete, close, high, value in rows:
        expected = confirmed[0] if close > 10 else -2
        assert value == expected, (
            f"bar {i} complete={complete} high={high}: seed {value}, expected {expected}; "
            f"confirmed high {confirmed[0]}"
        )


def test_var_seed_replaces_provisional_first_run_on_confirmed_bar():
    # Derivation under explicit historical_security_lookahead_projection=0 on
    # highs (20 + 10*i, 21 + 10*i, 22 + 10*i): on bucket 0 (the first taken
    # bucket), child 0 has close 9 (untaken -> -2), provisional child 1 has
    # close 11 and aggregated high 21 (initializes var seed provisionally to
    # 21), and confirmed child 2 has close 11 and aggregated high 22 (replaces
    # the unconfirmed seed with 22 and commits it). Every later call (both
    # provisional and completed) reads the confirmed seed 22, never 21.
    rows = _rows(
        _VAR_SEED,
        lambda i: (20 + 10 * i, 21 + 10 * i, 22 + 10 * i),
        "var seed on a conditional call with provisional runs",
        historical_security_lookahead_projection=False,
    )
    first = _TAKEN[0]
    provisional_first = [
        (high, value)
        for i, complete, close, high, value in rows
        if i == first and not complete and close > 10
    ]
    assert provisional_first == [(21.0, 21.0)], (
        f"NOT COMPARED: expected provisional first-call (high, seed) [(21.0, 21.0)], "
        f"observed {provisional_first}"
    )
    confirmed = [
        high for i, complete, close, high, _ in rows
        if i == first and close > 10 and complete
    ]
    assert confirmed == [22.0], (
        f"NOT COMPARED: expected confirmed first-call high [22.0], observed {confirmed}"
    )
    for i, complete, close, high, value in rows:
        if close <= 10:
            expected = -2.0
        elif i == first:
            expected = high
        else:
            expected = confirmed[0]
        assert value == expected, (
            f"bar {i} complete={complete} high={high}: seed {value}, expected {expected}; "
            f"confirmed high {confirmed[0]}"
        )


# --- N5 ---------------------------------------------------------------------

# ``pick`` reads its argument in two arms, so the one written call
# ``calls(time)`` is reached at two places of the lowered expression.
_ONE_CALL_TWO_ARMS = """//@version=6
strategy("Call clock reads")
calls(int x) =>
    float c = 0.0
    c := nz(c[1], 0.0) + 1.0
    x[1] > 0 ? c : c
pick(float v) => high > 30 ? v : v + 1000
out = request.security(syminfo.tickerid, "15", close > open ? pick(calls(time)) : -2, lookahead=barmerge.lookahead_on)
plot(out)
"""


def test_a_call_read_in_two_arms_keeps_one_state():
    # The first child of a requested bar has high 20 and the later ones 40, so
    # each completed bucket has high 40 (> 30).
    # As on TradingView (pineforge-engine#1142): on historical bars a lookahead_on request reads the
    # requested bucket's final value (regular chart and Deep Backtesting), so
    # each completed bucket evaluates once through the high > 30 arm.
    rows = _rows(_ONE_CALL_TWO_ARMS, lambda i: (20, 40, 40), "one call read in two arms")
    arms = {(complete, high > 30) for _, complete, close, high, _ in rows if close > 10}
    assert arms == {(True, True)}, (
        "NOT COMPARED: expected completed runs through the high > 30 arm; "
        f"observed (complete, high > 30) {sorted(arms)}"
    )
    for i, complete, close, high, value in rows:
        count = sum(j < i for j in _TAKEN) + 1
        if close <= 10:
            expected = -2
        else:
            expected = count if high > 30 else count + 1000
        assert value == expected, (
            f"bar {i} complete={complete} high={high}: value {value}, expected {expected} "
            f"(completed calls before this bar {count - 1})"
        )


def test_a_call_read_in_two_arms_keeps_one_state_across_alternating_final_highs():
    # Derivation on _TAKEN = (0, 2, 7, 8, 12, 15) with final highs 40 on even
    # buckets (high > 30 -> v) and 24 on odd buckets (high <= 30 -> v + 1000):
    # one shared counter across both arms gives 1, 2, 1003, 4, 5, 1006 on the
    # six taken buckets and -2 on the ten untaken buckets.
    rows = _rows(
        _ONE_CALL_TWO_ARMS,
        lambda i: (20, 40, 40) if i % 2 == 0 else (20, 24, 24),
        "one call read in two arms with alternating final highs",
    )
    arms = {(complete, high > 30) for _, complete, close, high, _ in rows if close > 10}
    assert arms == {(True, True), (True, False)}, (
        "NOT COMPARED: expected completed runs through both high > 30 arms; "
        f"observed (complete, high > 30) {sorted(arms)}"
    )
    expected_taken = {0: 1.0, 2: 2.0, 7: 1003.0, 8: 4.0, 12: 5.0, 15: 1006.0}
    for i, complete, close, high, value in rows:
        expected = expected_taken[i] if close > 10 else -2.0
        assert value == expected, (
            f"bar {i} complete={complete} high={high}: value {value}, expected {expected}"
        )


def test_a_call_read_in_two_arms_keeps_one_state_across_provisional_and_confirmed_arms():
    # Derivation under explicit historical_security_lookahead_projection=0 on
    # highs (20, 40, 40): untaken buckets' provisional child 0 has close 11 and
    # high 20 <= 30, entering the v + 1000 arm with shared counter (prior + 1)
    # without committing (e.g. bucket 1 child 0 yields 1002); taken buckets'
    # provisional child 1 and completed child 2 both have close 11 and high 40
    # > 30, entering the v arm with (prior + 1) without double-counting.
    rows = _rows(
        _ONE_CALL_TWO_ARMS,
        lambda i: (20, 40, 40),
        "one call read in two arms with provisional runs",
        historical_security_lookahead_projection=False,
    )
    arms = {(complete, high > 30) for _, complete, close, high, _ in rows if close > 10}
    assert arms == {(False, False), (False, True), (True, True)}, (
        "NOT COMPARED: expected provisional low/high and completed high runs; "
        f"observed (complete, high > 30) {sorted(arms)}"
    )
    for i, complete, close, high, value in rows:
        count = sum(j < i for j in _TAKEN) + 1
        if close <= 10:
            expected = -2.0
        else:
            expected = float(count if high > 30 else count + 1000)
        assert value == expected, (
            f"bar {i} complete={complete} high={high}: value {value}, expected {expected} "
            f"(completed calls before this bar {count - 1})"
        )
