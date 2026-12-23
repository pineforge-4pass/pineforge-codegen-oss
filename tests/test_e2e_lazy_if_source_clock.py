"""``ta.change`` / ``ta.mom`` / ``ta.roc`` in an if block read their held
source history.

A call reads ``source[length]`` by the chart's bars, and a bar it skipped shows
the source of its last execution (``tests/test_lazy_source_clock_runtime.py``).
In an if block it runs only on the bars its block runs, and TradingView reads it
the same way: a ``ta.roc(close, 3)`` reached every 16 bars reads the close of
the previous reach, the one the held history holds three bars back. A ring of
the call's own executions would read na until the fourth of them and then the
close three executions back. The calls of an else-if and of a nested if read the
same: a call has the same class at every place.

TradingView's tape of ``te_lazy_if_source`` (``fixtures/tail_e_tv``) spells
the last value of each call on every bar.
"""

from __future__ import annotations

from tests._e2e import skip_unless_e2e_env
from tests._tail_e_tapes import (
    BAR_MS, DAY_MS, START_MS, build, engine_rows, feed, mismatches, source, tape_rows,
)

NAME = "te_lazy_if_source"


def test_the_lazy_if_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    tape = tape_rows(f"{NAME}_eth15")
    assert len(tape) == 384
    chart = feed(engine, tmp_path, START_MS + 4 * DAY_MS + BAR_MS)
    rows, _ = engine_rows(engine, build(tmp_path, NAME, source(NAME)), chart)
    missed = mismatches(tape, rows)
    assert not missed, f"{len(missed)} of {len(tape)} rows differ:\n" + "\n".join(missed[:5])
