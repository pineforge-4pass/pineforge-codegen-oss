"""The session.* flags are TradingView's, as its tapes prove.

TradingView's own session flags on every bar of intraday and daily charts, of
BINANCE:ETHUSDT.P, US-listed stocks, US futures, forex and spot metals. A test
finds a tape through ``tests/_private_fixtures.py``. The engine's
session.ismarket tapes ``hm-g236-*`` and this lane's every-flag tapes
``cgim-flags-*`` cover the same windows. OANDA:XAUUSD's daily bars are
stamped at the 17:00 ET break and flagged in market: a D/W/M bar holds whole
session days. Each probe reverses its position
at the close of every bar (``process_orders_on_close``), so each Entry row is
one chart bar, dated at its open, and its Signal carries the flags TradingView
evaluated there: ``M1`` in market, ``M0`` not, and so on (the probe's own
first lines name every letter).

TradingView flags a bar by its own open time, asked of the session day the
instant belongs to: the extended-hours 09:00 bar, which holds the 09:30 open,
is pre-market and the 16:00 bar post-market, while a ``:23456`` day mask names
trading dates, so an overnight session's Sunday-evening open is Monday's.
Codegen reads the kernel's in-session fact, which reads a bar at its
interval's first eligible instant (its open, or the reopen for a bar that
opens in a session break); a bar in market is in neither extended
session, and off it the engine's windows decide: pre-market from 04:00 to the
session day's first open, post-market from its last close to 20:00, and
neither for an overnight or 24-hour session (the session-window handling;
before it the windows also held an overnight session's in-market bars from
04:00 to its open and from its close to 20:00). The pre-lane lowering,
time-of-day predicates such as
``pine_session_ismarket(syminfo_.session, syminfo_.timezone, time)``, tests
the instant alone. Until the time/color handling
``pine_session_ismarket`` also tested a day mask on the instant's own weekday
and skipped a ``2400`` clock, and read every Sunday-evening open of a
``:23456`` session and every bar of ``0000-2400`` as out of market; the engine
now reads its mask by each window's session day and ``2400`` as the day's end
(its ``session_clock`` tapes), and the pre-lane build reads those bars as
TradingView does.
session.isfirstbar / islastbar read the kernel's session-day facts, which the
engine widens to the chart's day on an extended-hours chart, and their
``_regular`` twins the regular day's facts (see ``EXTENDED``).

Each tape is replayed end to end -- ``transpile_json``, the built runtime,
``run_strategy.py`` with the session and timezone as runtime overrides -- on
flat bars stamped at the tape's entry times, plus the bar TradingView's chart
holds next (``next_chart_bar``): the flags are a function of the bars' times,
the chart's timeframe and the symbol's session and timezone only, and a
batch's final bar closes its session day, which the tape's last bar does only
where TradingView's does. The
tape's own probe runs with a ``@pf-trace`` of every flag, under each session
spelling H-MEASURE measured: the campaign's lane facts, the same sessions with
TradingView's weekday mask, and a 24-hour day spelled ``0000-2400`` and
``0000-0000``. The pre-lane build (``LEGACY``) is replayed beside it and
misses exactly the pinned bars.

A ``request.security`` payload reads the same facts, which the host gives
there for the requested bar.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests._compile import compile_cpp
from tests._e2e import (
    REPO_ROOT, build_strategy_library, reference_codegen, reference_engine, run_strategy,
    skip_unless_e2e_env, transpile_json,
)
from tests._made_chart import START_MS, engine_or_skip
from tests._private_fixtures import fixture_path


FIXTURES = Path(__file__).parent / "fixtures" / "session_ismarket"
# codegen main before this lane: the session.is* flags were time-of-day predicates.
LEGACY = "b0ed4967b3b5ab7aea80fea3edc783b16b04b16e"
CHARTS = ("es1-60-dst-mar", "es1-60-dst-nov", "es1-60-thanksgiving",
          "eurusd-60-dst-mar", "xauusd-60-dst-mar", "eth-60-24x7")
NEVER_CLOSED_TAPES = ("hm-g236-eth-60-24x7", "cgim-flags-eth-60-24x7")
PRIVATE_MARKET_TAPES = (
    "hm-g236-es1-60-dst-mar",
    "hm-g236-es1-60-dst-nov",
    "hm-g236-es1-60-thanksgiving",
    "cgim-flags-es1-60-dst-mar",
    "cgim-flags-es1-60-dst-nov",
    "cgim-flags-es1-60-thanksgiving",
    "hm-g236-eurusd-60-dst-mar",
    "cgim-flags-eurusd-60-dst-mar",
    "hm-g236-xauusd-60-dst-mar",
    "cgim-flags-xauusd-60-dst-mar",
)
FLAGS = {"M": "ismarket", "P": "ispremarket", "Q": "ispostmarket",
         "F": "isfirstbar", "L": "islastbar",
         "f": "isfirstbar_regular", "l": "islastbar_regular"}
TRACE = "".join(f"\n// @pf-trace {name}=session.{name}" for name in FLAGS.values()) + "\n"
HOUR = 3_600_000
INTERVAL_MS = {"60": HOUR, "1D": 24 * HOUR}


def tape_file(slug: str, name: str) -> Path:
    return fixture_path(FIXTURES / slug / name)


@dataclass(frozen=True)
class Case:
    slug: str
    session: str
    timezone: str
    # flag letter -> bars where the pre-lane build was not TradingView's flag
    legacy: dict[str, int] = field(hash=False)
    # flag letter -> bars where this build is not TradingView's (see EXTENDED)
    pinned: dict[str, int] = field(default_factory=dict, hash=False)

    @property
    def key(self) -> str:
        return f"{self.slug}@{self.session}"


def _cases(chart: str, session: str, timezone: str, legacy: dict[str, int]) -> list[Case]:
    return [Case(f"hm-g236-{chart}", session, timezone, legacy),
            Case(f"cgim-flags-{chart}", session, timezone, legacy)]


CASES = tuple(case for cases in (
    # The campaign's lane facts (config/symbol-lanes-v1.json of the maintainers' campaign verifier).
    _cases("es1-60-dst-mar", "1700-1600", "America/Chicago", {}),
    _cases("es1-60-dst-nov", "1700-1600", "America/Chicago", {}),
    _cases("es1-60-thanksgiving", "1700-1600", "America/Chicago", {}),
    _cases("eurusd-60-dst-mar", "1700-1700", "America/New_York", {}),
    _cases("xauusd-60-dst-mar", "1800-1700", "America/New_York", {}),
    _cases("eth-60-24x7", "24x7", "UTC", {}),
    # The same sessions with TradingView's weekday mask, which admits each
    # window on its session day: the Sunday-evening open is Monday's. The
    # time-of-day predicate tested the instant's own weekday and missed every
    # Sunday evening open before the engine applied the mask to the
    # session day.
    _cases("es1-60-dst-mar", "1700-1600:23456", "America/Chicago", {}),
    _cases("es1-60-dst-nov", "1700-1600:23456", "America/Chicago", {}),
    _cases("es1-60-thanksgiving", "1700-1600:23456", "America/Chicago", {}),
    _cases("eurusd-60-dst-mar", "1700-1700:23456", "America/New_York", {}),
    _cases("xauusd-60-dst-mar", "1800-1700:23456", "America/New_York", {}),
    # A 24-hour day: "0000-2400", whose "2400" is the day's end, and
    # TradingView's spelling "0000-0000": always in market. The predicate
    # skipped the "2400" window and missed every bar before the engine
    # recognized "2400" as the end of the day.
    _cases("eth-60-24x7", "0000-2400", "UTC", {}),
    _cases("eth-60-24x7", "0000-0000", "UTC", {}),
) for case in cases) + (
    # NASDAQ:AAPL's regular session, whose extended hours TradingView reads as
    # the 04:00-09:30 pre-market and 16:00-20:00 post-market windows.
    Case("cgim-flags-aapl-60-reg", "0930-1600", "America/New_York", {}),
    Case("cgim-flags-aapl-60-ext", "0930-1600", "America/New_York", {"f": 20, "l": 20}),
    # A daily bar stamped at the 17:00 ET break, with and without the mask.
    Case("cgim-flags-xauusd-1d", "1800-1700", "America/New_York", {}),
    Case("cgim-flags-xauusd-1d", "1800-1700:23456", "America/New_York", {}),
)
# On the extended-hours chart TradingView's isfirstbar / islastbar are the
# extended day's 04:00 and 19:00 bars and the _regular twins the regular
# day's 10:00 and 15:00 bars. The engine's session_isfirstbar_ /
# session_islastbar_ are the chart's day and its session_isfirstbar_regular_ /
# session_islastbar_regular_ the regular day (the session-window handling), which
# codegen reads for the _regular spellings; the pre-lane build read the
# chart's pair for them, so its isfirstbar_regular and islastbar_regular land
# on 04:00 and 19:00.
EXTENDED = "cgim-flags-aapl-60-ext"
SECURITY_CASE = next(case for case in CASES if case.key == "cgim-flags-es1-60-dst-mar@1700-1600:23456")
SECURITY_TRACE = "".join(
    f'\nsecurity_{name} = request.security(syminfo.tickerid, "60", session.{name})'
    f"\n// @pf-trace security_{name}=security_{name}"
    for name in ("ismarket", "ispremarket", "ispostmarket")) + "\n"


def _utc_ms(stamp: str, offset_hours: int) -> int:
    local = dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    return int((local - dt.timedelta(hours=offset_hours))
               .replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def read_tape(slug: str) -> list[tuple[int, dict[str, bool]]]:
    """(the chart bar's open in UTC ms, TradingView's flags by letter) per
    Entry row, in time order. Fixture times are recorded in UTC+8; a Signal is a
    letter and a digit per flag (``M1``, ``M1P0Q0F1L0f1l0``)."""
    with tape_file(slug, "tv_trades.csv").open(encoding="utf-8-sig") as fh:
        rows = [row for row in csv.DictReader(fh) if row["Type"].startswith("Entry")]
    tape = []
    for row in rows:
        signal = row["Signal"]
        flags = {signal[i]: signal[i + 1] == "1" for i in range(0, len(signal), 2)}
        assert set(flags) <= set(FLAGS) and len(signal) == 2 * len(flags), (slug, signal)
        assert all(signal[i + 1] in "01" for i in range(0, len(signal), 2)), (slug, signal)
        tape.append((_utc_ms(row["Date and time"], 8), flags))
    return sorted(tape, key=lambda bar: bar[0])


def next_chart_bar(tape: list[tuple[int, dict[str, bool]]], interval_ms: int,
                   timezone: str) -> int:
    """The bar TradingView's chart holds after the tape's last one. A batch's
    final bar closes its session day, so a replay ends on this bar, past the
    tape: each tape bar's islastbar then turns on the bar after it, as on
    TradingView's chart. It is one interval on while the last bar's day goes
    on (``L0``, or a tape without the flag, whose every-flag twin ends
    ``L0``), else the next session day's first bar -- the bar that followed
    the same weekday and time one week before, one week on, in ``timezone``'s
    wall-clock time (a DST switch keeps the hour). One interval on can be a
    post-market bar the chart does not hold, which widens the day the
    engine's plain islastbar closes."""
    last, flags = tape[-1]
    if not flags.get("L", False):
        return last + interval_ms
    zone = ZoneInfo(timezone)

    def shift(ts: int, days: int) -> int:
        local = dt.datetime.fromtimestamp(ts / 1000, zone).replace(tzinfo=None)
        return int((local + dt.timedelta(days=days)).replace(tzinfo=zone).timestamp() * 1000)

    stamps = [ts for ts, _ in tape]
    week_before = shift(last, -7)
    assert week_before in stamps, f"no bar one week before the tape's last ({last})"
    i = stamps.index(week_before)
    # That bar ended its day too, and the one after it opened the next.
    assert tape[i][1]["L"] and tape[i + 1][1].get("F", True), (
        f"the bar one week before the tape's last ({last}) does not end its session day")
    return shift(stamps[i + 1], 7)


def engine_entry_times(trades_csv: bytes) -> list[int]:
    rows = csv.DictReader(trades_csv.decode().splitlines())
    return sorted(_utc_ms(row["Date and time"], 0) for row in rows
                  if row["Type"].startswith("Entry"))


def traced(records: list[dict], name: str) -> list[tuple[int, bool]]:
    return [(rec["timestamp"], rec["value"] == 1.0) for rec in records if rec["name"] == name]


def _write_feed(stamps: list[int], path: Path) -> Path:
    path.write_text("timestamp,open,high,low,close,volume\n"
                    + "".join(f"{ts},100,101,99,100.5,1\n" for ts in stamps))
    return path


def _interval(slug: str) -> str:
    return json.loads(tape_file(slug, "metrics.json").read_text())["interval"]


def _replay_stamps(slug: str) -> list[int]:
    tape = read_tape(slug)
    timezone = next(case.timezone for case in CASES if case.slug == slug)
    return [ts for ts, _ in tape] + [next_chart_bar(tape, INTERVAL_MS[_interval(slug)], timezone)]


def _overrides(case: Case) -> dict:
    tf = _interval(case.slug)
    return {"input_tf": tf, "script_tf": tf,
            "runtime_overrides": {"session": case.session, "timezone": case.timezone}}


@dataclass
class Replay:
    cpp: str
    diagnostics: list[dict]
    trades: dict[str, bytes]
    traces: dict[str, list[dict]]


def _session_build(build: str) -> tuple[Path, Path | None]:
    if build == "current":
        return REPO_ROOT, None
    assert build == "legacy"
    codegen = reference_codegen(LEGACY)
    if codegen is None:
        pytest.fail(f"NEEDS historical codegen {LEGACY}")
    return codegen, reference_engine()


def _replay(engine: Path, work: Path, source: str, codegen: Path,
            cases: list[Case], reference_host: Path | None = None) -> Replay:
    work.mkdir(parents=True, exist_ok=True)
    feed = _write_feed(_replay_stamps(cases[0].slug), work / "chart.csv")
    pine = work / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    transpiled = transpile_json(pine, codegen)
    if not transpiled.get("ok"):
        raise RuntimeError("transpile_json refused it:\n"
                           + json.dumps(transpiled.get("diagnostics"), indent=1))
    build_strategy_library(transpiled["cpp"], work, reference_host=reference_host)
    replay = Replay(cpp=transpiled["cpp"], diagnostics=transpiled.get("diagnostics", []),
                    trades={}, traces={})
    for i, case in enumerate(cases):
        trades, records, _ = run_strategy(reference_host or engine, work, feed, _overrides(case),
                                          f"case{i}", trace=True)
        replay.trades[case.key] = trades
        assert records, f"[{case.key}] missing session trace"
        replay.traces[case.key] = records
    return replay


@pytest.fixture(scope="session")
def replays(tmp_path_factory):
    """Cache one build at a time. A current-only assertion never starts a legacy run."""
    base = tmp_path_factory.mktemp("session_ismarket")

    @cache
    def load(slug: str, build: str, security: bool = False) -> Replay:
        tape_file(slug, "tv_trades.csv")  # the run is compared with it
        probe = tape_file(slug, "strategy.pine").read_text(encoding="utf-8")
        engine = skip_unless_e2e_env()
        codegen, reference_host = _session_build(build)
        cases = [SECURITY_CASE] if security else [case for case in CASES if case.slug == slug]
        probe += SECURITY_TRACE + TRACE if security else TRACE
        prefix = "security-" if security else ""
        return _replay(engine, base / f"{prefix}{build}" / slug, probe, codegen, cases,
                       reference_host)

    return load


def _misses(case: Case, replay: Replay, prefix: str = "") -> dict[str, list[int]]:
    """The tape's bars where the replay's flag is not TradingView's, per flag
    the tape carries."""
    tape = read_tape(case.slug)
    records = replay.traces[case.key]
    misses = {}
    for letter in tape[0][1]:
        flags = traced(records, prefix + FLAGS[letter])
        assert [ts for ts, _ in flags] == _replay_stamps(case.slug), (
            f"[{case.key}] {FLAGS[letter]} traced {len(flags)} bars, "
            f"the replay holds {len(tape) + 1}")
        misses[letter] = [ts for (ts, tv), (_, got) in zip(tape, flags) if got != tv[letter]]
    return misses


def _recorded_tape(slug: str) -> list[tuple[int, dict[str, bool]]]:
    metrics = json.loads(tape_file(slug, "metrics.json").read_text())
    tape_bytes = tape_file(slug, "tv_trades.csv").read_bytes()
    pine_bytes = tape_file(slug, "strategy.pine").read_bytes()
    assert hashlib.sha256(tape_bytes).hexdigest() == metrics["tvTradesCsvHash"], slug
    assert hashlib.sha256(pine_bytes).hexdigest() == metrics["sourceArtifactHash"], slug
    assert metrics["wsProvenance"]["rangeProof"] == "covered", slug
    tape = read_tape(slug)
    assert len(tape) == metrics["trades"], slug
    return tape


def _recorded_market_tape(slug: str) -> list[tuple[int, dict[str, bool]]]:
    tape = _recorded_tape(slug)
    if slug.startswith("hm-g236-"):
        twin = read_tape(slug.replace("hm-g236-", "cgim-flags-", 1))
        assert [ts for ts, _ in tape] == [ts for ts, _ in twin], slug
        assert not twin[-1][1]["L"], slug
    assert all(flags["M"] and not flags.get("P") and not flags.get("Q")
               for _, flags in tape), slug
    return tape


def test_tapes_are_the_recorded_exports() -> None:
    """Each tape of a market that never closes is its export byte for byte and
    flags every bar in market, with no pre- or post-market bars. The
    session.ismarket tape holds its every-flag twin's bars, whose last session
    day goes on."""
    for slug in NEVER_CLOSED_TAPES:
        _recorded_market_tape(slug)


@pytest.mark.parametrize("slug", PRIVATE_MARKET_TAPES)
def test_private_market_tapes_are_the_recorded_exports(slug: str) -> None:
    """Check each private tape independently, including its every-flag twin."""
    _recorded_market_tape(slug)


def test_private_six_chart_sets_have_the_recorded_bar_totals() -> None:
    """The original set-wide total requires every tape in both sets."""
    bars = {"hm-g236": 0, "cgim-flags": 0}
    for slug in tuple(f"{kind}-{chart}" for kind in ("hm-g236", "cgim-flags") for chart in CHARTS):
        tape = _recorded_market_tape(slug)
        bars["hm-g236" if slug.startswith("hm-g236-") else "cgim-flags"] += len(tape)
    assert bars == {"hm-g236": 1138, "cgim-flags": 1138}


def test_private_daily_tape_flags_whole_session_days() -> None:
    """The private daily export's bars hold whole session days."""
    zone = ZoneInfo("America/New_York")
    daily = _recorded_tape("cgim-flags-xauusd-1d")
    assert {dt.datetime.fromtimestamp(ts / 1000, zone).strftime("%H:%M") for ts, _ in daily} == {"17:00"}
    assert all(all(flags[k] for k in "MFLfl") and not flags["P"] and not flags["Q"]
               for _, flags in daily)


def test_private_tapes_are_the_recorded_exports() -> None:
    """The private exports are byte for byte, and the extended-hours chart's
    flags follow each bar's own open time."""
    for slug in ("cgim-flags-aapl-60-ext", "cgim-flags-aapl-60-reg"):
        _recorded_tape(slug)
    zone = ZoneInfo("America/New_York")
    opens = [(dt.datetime.fromtimestamp(ts / 1000, zone), flags)
             for ts, flags in read_tape(EXTENDED)]
    # The hours of NASDAQ:AAPL's case in CASES: before 09:30, which the 09:00
    # bar holds, it is pre-market, from 16:00 on post-market. The regular day
    # begins with the first bar that opens in the session and ends with the last.
    for hour, letters in ((9, "P"), (10, "Mf"), (15, "Ml"), (16, "Q")):
        bars = [flags for opening, flags in opens if (opening.hour, opening.minute) == (hour, 0)]
        assert bars, hour
        assert all(flags == {letter: letter in letters for letter in FLAGS} for flags in bars), hour


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.key)
def test_session_flags_are_tradingviews(case: Case, replays) -> None:
    replay = replays(case.slug, "current")
    misses = _misses(case, replay)
    wrong = {FLAGS[letter]: len(bars) for letter, bars in misses.items()
             if len(bars) != case.pinned.get(letter, 0)}
    assert not wrong, f"[{case.key}] bars where a flag is not TradingView's: {wrong}"
    # The probe entered on every bar TradingView held, at the same time.
    assert engine_entry_times(replay.trades[case.key]) == _replay_stamps(case.slug), case.key
    # The replay's bars are made up, so its prices are not TradingView's and
    # are not compared; the sizes are.
    with tape_file(case.slug, "tv_trades.csv").open(encoding="utf-8-sig") as fh:
        sizes = {float(row["Size (qty)"]) for row in csv.DictReader(fh)}
    ours = csv.DictReader(replay.trades[case.key].decode().splitlines())
    assert {float(row["Qty"]) for row in ours} == sizes, case.key
    assert "session_ismarket_" in replay.cpp
    assert ("session_isfirstbar_regular_" in replay.cpp
            and "session_islastbar_regular_" in replay.cpp), case.key
    exact = "".join(letter for letter in misses if letter not in case.pinned)
    pinned = {FLAGS[k]: v for k, v in case.pinned.items()}
    print(f"session flags {case.key}: {exact} == TradingView on {len(read_tape(case.slug))} bars"
          + (f"; off as pinned: {pinned}" if pinned else ""))


@pytest.mark.needs_reference_engine
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.key)
def test_legacy_predicates_missed_the_pinned_bars(case: Case, replays) -> None:
    """The pre-lane build reads session.ismarket, ispremarket and
    ispostmarket through the time-of-day predicates, and misses exactly the
    pinned bars: on these tapes
    only the extended-hours chart's _regular pair, which it read from the
    chart's day (see EXTENDED)."""
    replay = replays(case.slug, "legacy")
    assert "session_ismarket_" not in replay.cpp
    misses = _misses(case, replay)
    assert {letter: len(bars) for letter, bars in misses.items() if bars} == case.legacy, case.key
    missed = {FLAGS[k]: v for k, v in case.legacy.items()}
    print(f"session flags {case.key}: pre-lane build missed {missed or 'none'} of "
          f"{len(read_tape(case.slug))} bars")


def test_security_payload_reads_the_requested_bars_flags(replays) -> None:
    """A request.security payload reads the requested bar's flags. This one
    asks for the chart's own symbol and timeframe, so each requested bar is the
    chart's bar, whose flags are TradingView's, the first bar's too."""
    case = SECURITY_CASE
    current = replays(case.slug, "current", security=True)
    assert not any(_misses(case, current).values())
    for name in ("ismarket", "ispremarket", "ispostmarket"):
        payload = traced(current.traces[case.key], f"security_{name}")
        assert payload and payload == traced(current.traces[case.key], name), name
    print(f"request.security session flags {case.key}: "
          f"{len(read_tape(case.slug)) + 1} bars == the chart's")


ONE_BAR_PROBE = ('//@version=6\nstrategy("session.ismarket one bar", overlay=true, '
                 "process_orders_on_close=true)\n"
                 'if session.ismarket\n    strategy.entry("L", strategy.long)\n' + TRACE)
SUNDAY_OPEN = 1740956400000  # 2025-03-02 17:00 America/Chicago: Monday's session day opens


@pytest.fixture(scope="session")
def one_bar(tmp_path_factory):
    """The probe on a single bar given no timeframe, per build: the engine
    detects none for such a run."""
    tape_file("hm-g236-es1-60-dst-mar", "tv_trades.csv")
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("session_ismarket_one_bar")

    def load(build: str) -> tuple[bytes, list[dict], str]:
        codegen, reference_host = _session_build(build)
        work = base / build
        work.mkdir()
        feed = _write_feed([SUNDAY_OPEN], work / "chart.csv")
        pine = work / "strategy.pine"
        pine.write_text(ONE_BAR_PROBE, encoding="utf-8")
        transpiled = transpile_json(pine, codegen)
        assert transpiled.get("ok"), transpiled.get("diagnostics")
        build_strategy_library(transpiled["cpp"], work, reference_host=reference_host)
        overrides = {"runtime_overrides": {"session": "1700-1600:23456",
                                           "timezone": "America/Chicago"}}
        trades, records, _ = run_strategy(reference_host or engine, work, feed, overrides,
                                          "one", trace=True)
        assert records, f"[{build}] missing one-bar session trace"
        return trades, records, transpiled["cpp"]

    return load


@pytest.mark.needs_reference_engine
def test_one_bar_without_timeframe_reads_the_calendar(one_bar) -> None:
    """The calendar needs no timeframe: the Sunday-evening open of a ":23456"
    session is in market and its day's first bar on a one-bar run too (the
    ES1! tapes' first bar). The pre-lane build's predicate reads the bar in
    market too: it tested the Sunday instant's own weekday against the mask,
    and read it out of market, until the time/color handling."""
    assert read_tape("hm-g236-es1-60-dst-mar")[0] == (SUNDAY_OPEN, {"M": True})
    opening, flags = read_tape("cgim-flags-es1-60-dst-mar")[0]
    assert opening == SUNDAY_OPEN and flags["M"] and flags["F"]
    trades, records, cpp = one_bar("current")
    assert "session_ismarket_" in cpp
    assert traced(records, "ismarket") == [(SUNDAY_OPEN, True)]
    # expectation corrected: False -> True, the flag of the recording's first bar.
    assert traced(records, "isfirstbar") == [(SUNDAY_OPEN, True)]
    assert engine_entry_times(trades) == [SUNDAY_OPEN]
    legacy_trades, legacy_records, legacy_cpp = one_bar("legacy")
    assert "session_ismarket_" not in legacy_cpp
    assert traced(legacy_records, "ismarket") == [(SUNDAY_OPEN, True)]
    assert engine_entry_times(legacy_trades) == [SUNDAY_OPEN]
    print("session.ismarket on one Sunday-open bar without a timeframe: in market, "
          "as TradingView's tape (pre-lane build: in market)")


def test_a_market_that_never_closes_has_every_bar_in_session(tmp_path: Path) -> None:
    """Three made days of hourly bars, no tape. Every bar is in market and none is before or behind
    it. A day begins at 00:00 UTC, so the bar of 23:00 is its last one. All of it holds for each way
    to write the hours."""
    engine = engine_or_skip()
    hours = range(3 * 24)
    feed = _write_feed([START_MS + hour * HOUR for hour in hours], tmp_path / "chart.csv")
    pine = tmp_path / "strategy.pine"
    pine.write_text(tape_file("cgim-flags-eth-60-24x7", "strategy.pine").read_text(encoding="utf-8")
                    + TRACE, encoding="utf-8")
    transpiled = transpile_json(pine)
    assert transpiled["ok"], transpiled["diagnostics"]
    build_strategy_library(transpiled["cpp"], tmp_path)
    first, last = [hour % 24 == 0 for hour in hours], [hour % 24 == 23 for hour in hours]
    always, never = [True for _ in hours], [False for _ in hours]
    for run, session in enumerate(("24x7", "0000-2400", "0000-0000")):
        overrides = {"input_tf": "60", "script_tf": "60",
                     "runtime_overrides": {"session": session, "timezone": "UTC"}}
        _, records, _ = run_strategy(engine, tmp_path, feed, overrides, f"run{run}", trace=True)
        assert {letter: [value for _, value in traced(records, name)]
                for letter, name in FLAGS.items()} == {
            "M": always, "P": never, "Q": never,
            "F": first, "L": last, "f": first, "l": last}, session


def test_pine_names_of_the_emitted_helpers_stay_distinct(tmp_path: Path) -> None:
    """A script may name its own variables after the host members the generated
    code reads: they are renamed, so the TU still compiles and the input keeps
    its Pine name as its key."""
    pine = tmp_path / "strategy.pine"
    pine.write_text('//@version=6\nstrategy("emitted names", overlay=true)\n'
                    "session_ismarket_ = high > low\n"
                    "script_tf_ = input.int(2)\n"
                    "if session.ismarket and session_ismarket_ and script_tf_ > 0\n"
                    '    strategy.entry("L", strategy.long)\n', encoding="utf-8")
    result = transpile_json(pine)
    assert result["ok"], result["diagnostics"]
    assert [entry["title"] for entry in result["inputs"]] == ["script_tf_"]
    assert "pf_safe_session_ismarket_" in result["cpp"]
    compile_cpp(result["cpp"], label="emitted names")


def _transpiled(tmp_path: Path, body: str) -> dict:
    pine = tmp_path / "strategy.pine"
    pine.write_text('//@version=6\nstrategy("session emission", overlay=true)\n' + body,
                    encoding="utf-8")
    result = transpile_json(pine)
    assert result["ok"], result["diagnostics"]
    return result


def test_market_flags_are_the_hosts_for_the_bar_that_is_read(tmp_path: Path) -> None:
    """Needs no engine: the chart and a request read the same member of the
    host, in the script's lines and in a function, and off the market the
    engine's windows at the open of the bar that is read. A request's read is
    the requested bar's, so nothing is left to warn about."""
    result = _transpiled(tmp_path,
                         "f() => session.ismarket\n"
                         "a = session.ispremarket\n"
                         'b = request.security(syminfo.tickerid, "240", f())\n'
                         'c = request.security(syminfo.tickerid, "D", f())\n'
                         'd = request.security(syminfo.tickerid, "60", session.ispostmarket)\n'
                         "if a and b and c and d\n"
                         '    strategy.entry("L", strategy.long)\n')
    cpp = result["cpp"]
    assert ("(!session_ismarket_ && pine_session_ispremarket(syminfo_.session, "
            "syminfo_.timezone, current_bar_.timestamp))") in cpp
    payloads = cpp[cpp.index("void _eval_security_0("):cpp.index("void evaluate_security(")]
    assert ("(!session_ismarket_ && pine_session_ispostmarket(syminfo_.session, "
            "syminfo_.timezone, bar.timestamp))") in payloads
    assert len(re.findall(r"(?<![\w.])session_ismarket_(?!\w)", payloads)) == 3
    assert "pine_session_ismarket(" not in cpp
    assert not [d["message"] for d in result["diagnostics"] if "session.is" in d["message"]]


def test_regular_flags_read_the_regular_day(tmp_path: Path) -> None:
    """Needs no engine: session.isfirstbar_regular / islastbar_regular read
    the host's regular-day facts and session.isfirstbar / islastbar the
    chart day's, on the bar and at an offset (the flag's Series takes the
    same member)."""
    cpp = _transpiled(tmp_path, "a = session.isfirstbar_regular and not session.islastbar_regular[1]\n"
                                "b = session.isfirstbar or session.islastbar\n"
                                "if a or b\n"
                                '    strategy.entry("L", strategy.long)\n')["cpp"]
    class_body = cpp[:cpp.index('extern "C"')]

    def reads(member: str) -> int:
        return len(re.findall(rf"(?<![\w.]){member}(?!\w)", class_body))

    assert reads("session_isfirstbar_regular_") == 1
    assert reads("session_isfirstbar_") == 1 and reads("session_islastbar_") == 1
    assert "_pf_session_hist_islastbar_regular.update(session_islastbar_regular_)" in cpp
