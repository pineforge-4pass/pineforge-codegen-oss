"""A timestamp from ``request.security`` keeps every bit.

A ``var int`` can save the requested bar's ``time``. A function can also
take a timestamp from a requested tuple as an ``int`` argument. Neither may
be a 32-bit ``int``: casting a millisecond timestamp from ``double`` to one
is undefined in C++ and can turn a valid time into ``na``. A requested time
can be missing, so both are a ``double``, which holds every time exactly
("Epoch ints" in docs/reference/support-contracts.md).

The TradingView recordings in ``fixtures/security_epoch_tv`` cover both
paths. ``w9sec_epoch_security.pine`` reports the saved time, its change
count, and the presence and age of earlier bars. ``w9sec_epoch_var_int_daily.pine``
counts hourly changes per UTC day. ``w9sec_epoch_int_param_tuple.pine``
checks that the previous hour's time is present before allowing an entry.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._e2e import Build, execute_all, ok, skip_unless_e2e_env
from tests._made_chart import BARS, bar_of, close, engine_or_skip, made_trades, write_chart
from tests._private_fixtures import fixture_path, private_fixture, private_scripts
from tests._security_tapes import (
    TAPE_TZ, engine_exits, mismatches, source, tape_exits, tape_feed,
)
from tests._tape_trades import assert_same_trades
from tests.test_host_member_names import PRIVATE_STRATEGIES

FIXTURES = Path(__file__).parent / "fixtures" / "security_epoch_tv"
REPO = Path(__file__).resolve().parent.parent


def _tape_trades(name: str) -> list[tuple[int, int | None]]:
    """(entry, exit) instants (UTC ms) of every trade on a tape; the exit is
    None where TradingView closed the trade at its range's end (no Signal)."""
    with fixture_path(FIXTURES / f"{name}_tv_trades.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))

    def ms(text: str) -> int:
        stamp = dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TAPE_TZ)
        return int(stamp.timestamp() * 1000)

    trades: dict[str, dict[str, int | None]] = {}
    for row in rows:
        entry = row["Type"].startswith("Entry")
        trades.setdefault(row["Trade number"], {})["entry" if entry else "exit"] = (
            ms(row["Date and time"]) if entry or row["Signal"] else None)
    return sorted((t["entry"], t["exit"]) for t in trades.values())


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    engine = skip_unless_e2e_env()
    names = ("w9sec_epoch_security", "w9sec_epoch_var_int_daily",
             "w9sec_epoch_int_param_tuple")
    for name in names:
        tape_exits(name, FIXTURES)  # each run is compared with one
    base = tmp_path_factory.mktemp("security_epoch")
    feed = tape_feed(engine, base)
    outcomes = execute_all(engine, feed, base,
                           {name: Build(source(name, FIXTURES)) for name in names})
    return engine, feed, base, outcomes


def test_security_epochs_read_like_the_tape(runs):
    engine, feed, base, outcomes = runs
    name = "w9sec_epoch_security"
    ok(outcomes, name)
    exits = engine_exits(engine, base / name, feed)
    tape = tape_exits(name, FIXTURES)
    assert len(tape) == 265
    missed = mismatches(tape, exits)
    assert not missed, f"{len(missed)} of {len(tape)} exits differ:\n" + "\n".join(missed[:10])
    print(f"security epochs: {len(tape)} of {len(tape)} exit Signals equal TradingView's")


@pytest.mark.parametrize("name", ["w9sec_epoch_var_int_daily", "w9sec_epoch_int_param_tuple"])
def test_witness_trades_equal_the_tape(runs, name):
    engine, feed, base, outcomes = runs
    ok(outcomes, name)
    tape = _tape_trades(name)
    ours = engine_exits(engine, base / name, feed).trades
    engine_trades = sorted((t["entry_time"], t["exit_time"]) for t in ours)
    # The run's feed ends after the tape's range: compare the tape's trades,
    # all but an exit TradingView made at its range's end.
    assert [
        (entry, exit_ if tape_exit is not None else None)
        for (entry, exit_), (_, tape_exit) in zip(engine_trades, tape)
    ] == tape
    # The comparison above stops at the tape's last trade and reads times
    # only: no trade of ours beside TradingView's, and its prices and size.
    assert_same_trades(tape_exits(name, FIXTURES).trades, ours)
    print(f"{name}: {len(tape)} of {len(tape)} trades equal TradingView's")


def test_a_requested_time_passes_the_guard_of_a_typed_parameter(tmp_path):
    """On made prices, with no tape. The script buys where the average of five closes crosses the
    one of twenty from below, if the time of the last hour but one is there. It is there from the
    second hour on. A time that loses its bits on the way is missing, and nothing is bought."""
    engine = engine_or_skip()
    name = "w9sec_epoch_int_param_tuple"
    chart = write_chart(tmp_path / "chart.csv")
    ok(execute_all(engine, chart, tmp_path, {name: Build(source(name, FIXTURES))}), name)

    def above(bar: int) -> bool:
        short, long = (sum(map(close, range(bar + 1 - length, bar + 1))) for length in (5, 20))
        return 4 * short > long

    crossings = [bar for bar in range(20, BARS - 1) if above(bar) != above(bar - 1)]
    if not above(crossings[0]):
        del crossings[0]  # there is nothing to sell yet
    assert [(bar_of(trade["entry_time"]), bar_of(trade["exit_time"]))
            for trade in made_trades(engine, tmp_path / name, chart)] == [
        (up + 1, down + 1) for up, down in zip(crossings[::2], crossings[1::2])]


def test_every_security_epoch_slot_is_int64():
    # expectation corrected: int64_t -> double for each, because a requested time can be missing,
    # and one that can be is a double ("Epoch ints" in docs/reference/support-contracts.md).
    cpp = transpile(source("w9sec_epoch_security", FIXTURES))
    for declaration in ("double last;", "bool f_ok(double t)", "double f_age(double t)"):
        assert declaration in cpp, declaration
    assert "int changes;" in cpp  # a counter no epoch reaches stays int
    cpp = transpile(source("w9sec_epoch_var_int_daily", FIXTURES))
    assert "double last_htf_t;" in cpp and "int n;" in cpp
    cpp = transpile(source("w9sec_epoch_int_param_tuple", FIXTURES))
    assert "bool f_ok(double t)" in cpp


# ---------------------------------------------------------------------------
# Census: no epoch a request.security (or the bar) supplies is narrowed to int.
# ---------------------------------------------------------------------------

# The 32-bit narrowing only: the 64-bit form opens with the same
# ``if constexpr`` and is the cast an epoch is meant to take.
_INT_NARROWING = re.compile(
    r"auto _pf_v = \((?P<op>.*?)\); "
    r"(?:if constexpr \(std::is_floating_point_v<decltype\(_pf_v\)>\) "
    r"return !std::isfinite\(_pf_v\) \? na<int>\(\)"
    r"|return is_na\(_pf_v\) \? na<int>\(\) : \(int\)_pf_v;)"
)
_EPOCH_CPP = ("bar.timestamp", "current_bar_.timestamp", "_hist_time[", "time_close()")
_BATTERY = {
    "var_int_security_time": '''//@version=6
strategy("s1")
var int last_t = 0
t_cur = request.security(syminfo.tickerid, "15", time, lookahead = barmerge.lookahead_off)
if t_cur != last_t
    last_t := t_cur
plot(last_t)
''',
    "typed_int_param_security_tuple": '''//@version=6
strategy("s4")
f_get() => [time, time[2]]
[t0, t2] = request.security(syminfo.tickerid, "60", f_get(), lookahead = barmerge.lookahead_off)
f(int t) => na(t) ? 0 : 1
plot(f(t2))
''',
    "untyped_param_nested_security_time": '''//@version=6
strategy("s5")
inner(t) => na(t) ? 0 : 1
outer(int t) => inner(t) + 1
htf = request.security(syminfo.tickerid, "240", time[1])
plot(outer(htf))
''',
    "copy_of_security_time_close": '''//@version=6
strategy("s6")
tc = request.security(syminfo.tickerid, "D", time_close)
int copy = 0
copy := tc
plot(copy)
''',
}


def _epoch_narrowings(cpp: str) -> list[str]:
    """Operands of ``int`` narrowings that carry an epoch: the bar's time, or
    a name bound to a request.security value (or tuple element) the
    evaluator fills from the requested bar's time."""
    epoch_secs: set[str] = set()
    epoch_elements: set[tuple[str, int]] = set()
    for sec, rhs in re.findall(r"\b(_req_sec_\d+) = (.+);", cpp):
        # A tuple with a number that may be missing is converted as a whole.
        rhs = rhs.removeprefix("([&]() { auto _pf_raw = (")
        if rhs.startswith("std::make_tuple("):
            depth, part, parts = 0, "", []
            for ch in rhs[len("std::make_tuple("):]:
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    depth -= 1
                if depth < 0:
                    break
                if ch == "," and depth == 0:
                    parts.append(part)
                    part = ""
                else:
                    part += ch
            parts.append(part)
            for index, element in enumerate(parts):
                if any(epoch in element for epoch in _EPOCH_CPP):
                    epoch_elements.add((sec, index))
        elif any(epoch in rhs for epoch in _EPOCH_CPP):
            epoch_secs.add(sec)
    tuples = dict(re.findall(r"auto (_tuple_result_\d+) = (_req_sec_\d+);", cpp))
    epoch_names = {name for name, sec in re.findall(r"\b(\w+) = (_req_sec_\d+);", cpp)
                   if sec in epoch_secs}
    epoch_names |= {
        name for name, index, result in
        re.findall(r"\b(\w+) = std::get<(\d+)>\((_tuple_result_\d+)\);", cpp)
        if (tuples.get(result), int(index)) in epoch_elements
    }
    return [
        op for op in (m.group("op").strip() for m in _INT_NARROWING.finditer(cpp))
        if op in epoch_names or op in _EPOCH_CPP[:2]
    ]


def test_no_security_epoch_is_narrowed_to_int():
    battery = dict(_BATTERY)
    for pine in sorted(FIXTURES.glob("*.pine")):
        battery[pine.stem] = pine.read_text(encoding="utf-8")
    flagged = {name: _epoch_narrowings(transpile(pine)) for name, pine in battery.items()}
    assert not any(flagged.values()), flagged
    # The detector sees the shapes it guards: a probe spelled with the epoch
    # narrowed on purpose is flagged.
    assert _epoch_narrowings(
        "_req_sec_1 = bar.timestamp;\nhtf = _req_sec_1;\n"
        "last = [&](){ auto _pf_v = (htf); return is_na(_pf_v) ? na<int>() : (int)_pf_v; }();"
    ) == ["htf"]


def _public_sources() -> list[tuple[str, Path]]:
    # Keep the directory name in the id to distinguish identical relative names.
    tests = REPO / "tests"
    fixtures = tests / "fixtures"
    sources = [(path.relative_to(tests).as_posix(), path)
               for path in (tests / "gate-corpus").rglob("*.pine")]
    sources.extend((path.relative_to(tests).as_posix(), path)
                   for path in fixtures.rglob("*.pine")
                   if path.relative_to(fixtures).as_posix() not in PRIVATE_STRATEGIES)
    return sorted(sources)


_PUBLIC_SOURCES = _public_sources()


def test_public_epoch_source_inventory():
    assert _PUBLIC_SOURCES
    assert _PUBLIC_SOURCES == _public_sources()


@pytest.mark.parametrize("source_case", _PUBLIC_SOURCES, ids=lambda case: case[0])
def test_no_public_source_narrows_a_security_epoch_to_int(source_case):
    _, path = source_case
    _assert_no_source_narrows_a_security_epoch([path])


def test_no_engine_corpus_source_narrows_a_security_epoch_to_int():
    engine = skip_unless_e2e_env()
    sources = sorted((engine / "corpus").rglob("strategy.pine"))
    _assert_no_source_narrows_a_security_epoch(sources)


def _assert_no_source_narrows_a_security_epoch(sources, *, allow_refused: bool = True):
    flagged = {}
    for path in sources:
        try:
            cpp = transpile(path.read_text(encoding="utf-8"))
        except Exception:  # a refused source narrows nothing
            if not allow_refused:
                raise
            continue
        hits = _epoch_narrowings(cpp)
        if hits:
            flagged[str(path.relative_to(path.anchor))] = hits
    assert not flagged, flagged


@pytest.mark.parametrize("rel", PRIVATE_STRATEGIES)
def test_no_private_source_narrows_a_security_epoch_to_int(rel: str):
    _assert_no_source_narrows_a_security_epoch([private_fixture(rel)], allow_refused=False)


def test_none_of_the_private_scripts_narrows_a_security_epoch_to_int():
    _assert_no_source_narrows_a_security_epoch(private_scripts(), allow_refused=False)


def test_a_float_or_bool_an_epoch_reaches_keeps_its_type():
    # A request.security value is a float in the analyzer (a double holds an
    # epoch exactly); ``/`` makes a float and a comparison a bool, and a
    # same-spelled local elsewhere does not widen a float global.
    cpp = transpile('''//@version=6
strategy("float and bool epochs")
f() =>
    [t, v] = request.security(syminfo.tickerid, "D", [time, volume])
    t
[a, b] = request.security(syminfo.tickerid, "D", [time / 86400000.0, close])
d = request.security(syminfo.tickerid, "D", (time - time[1]) / 3600000)
[late, px] = request.security(syminfo.tickerid, "D", [time > timestamp(2025, 4, 3), close])
t = close * 0.5
x = t[1] + a[1] + d[1] + f()
wasLate = late[1]
plot(x)
''')
    for declaration in ("Series<double> a;", "Series<double> d;", "Series<double> t;",
                        "Series<bool> late;"):
        assert declaration in cpp, declaration
    for name in ("a", "d", "t", "late"):
        assert f"Series<int64_t> {name};" not in cpp, name
