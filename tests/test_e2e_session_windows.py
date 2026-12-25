"""Session flags on a session with more than one window.

TradingView's every-flag tapes on charts
whose session has two windows: TSE:7203, HKEX:700 and US futures. A test finds
them through ``tests/_private_fixtures.py``. They cover 15 minutes
(``cgs2-flags-*``) and 60 and 240 (``ksw-flags-*``, engine lane
K-SESSION-WINDOWS). TradingView flags all their bars in market and
none pre- or post-market: these symbols have no extended session, and a bar
that opens in a break (TSE:7203's 60-minute 12:00 bar, CBOT:ZC1!'s 08:00 one)
holds the reopen and is in market.

Replayed under those sessions, on each tape's own bars and, for TSE:7203 and
CBOT:ZC1!, on the 15-minute tape's bars the engine aggregates to 60 and 240
minutes, every flag must match TradingView's except for the pinned TSE:7203
15-minute close. TradingView keeps the 15:30 bar in session; the published
15:30 end leaves it out of market and post-market. The regular day and the
chart's day both end on the 15:30 bar. A session ending at 15:45 gives
TradingView's flags on every bar.

The pre- and post-market windows are the engine's (``session_in_premarket``
and ``session_in_postmarket`` in src/session_time.cpp, which the emitted
``pine_session_ispremarket`` / ``pine_session_ispostmarket`` call; engine lane
K-SESSION-WINDOWS): 04:00 to the session day's first open and its last close
to 20:00, over every window in either order; a bar between two windows is
neither, and a session with an overnight window has neither. Codegen gates
them with the chart's in-market answer. No TradingView chart above holds an
off-market bar, so the synthetic day below pins the rule as the tapes show it
where a chart holds such a bar: a US-listed stock's extended hours
for one window. That test names these hours (``extended_hours``), because an
engine newer than 2.0.2 takes none by itself. Another one holds the first and
the last bar of a day on a made session of two windows.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests._e2e import build_strategy_library, run_strategy, skip_unless_e2e_env, transpile_json
from tests._made_chart import START_MS, engine_or_skip
from tests._private_fixtures import private_fixture
from tests.test_e2e_session_ismarket import FLAGS, TRACE, next_chart_bar, read_tape, tape_file


TAPES = {"cgs2-flags-tse7203-15": ("Asia/Tokyo", 230),
         "cgs2-flags-hkex700-15": ("Asia/Hong_Kong", 220),
         "cgs2-flags-zc1-15": ("America/Chicago", 710),
         "ksw-flags-tse7203-60": ("Asia/Tokyo", 70),
         "ksw-flags-tse7203-240": ("Asia/Tokyo", 20),
         "ksw-flags-hkex700-60": ("Asia/Hong_Kong", 60),
         "ksw-flags-hkex700-240": ("Asia/Hong_Kong", 20),
         "ksw-flags-zc1-60": ("America/Chicago", 190),
         "ksw-flags-zc1-240": ("America/Chicago", 50)}
PRIVATE_TAPES = (
    "cgs2-flags-zc1-15",
    "ksw-flags-zc1-60",
    "ksw-flags-zc1-240",
)
STOCK_TAPES = tuple(slug for slug in TAPES if slug not in PRIVATE_TAPES)
MINUTE = 60_000
QUARTER = 15 * MINUTE
# U joins two windows into one session; a comma would start a new one. A0900
# puts HKEX's 60- and 240-minute bars on their 09:00 grid.
TSE = ("0900-1130U1230-1530", "0900-1130U1230-1545")
HKEX = "0930-1200U1300-1600"
HKEX_GRID = "0930-1200A0900U1300-1600"
ZC = "1900-1320"


@dataclass(frozen=True)
class Case:
    slug: str
    session: str
    # flag letter -> {bar open, local time: bars at that time} where PineForge's
    # flag is not TradingView's
    pinned: dict[str, dict[str, int]] = field(default_factory=dict, hash=False)
    # the 15-minute tape whose bars the engine aggregates to the chart's, or
    # None: the tape's own bars
    feed: str | None = None

    @property
    def key(self) -> str:
        return f"{self.slug}@{self.session}" + (f"<-{self.feed}" if self.feed else "")


CASES = (
    # The 15:30 bar TradingView keeps in the session.
    # expectation corrected: "l" at 15:15 and 15:30, ten times each -> {},
    # because the recording has the last flag of the regular day on 15:30.
    Case("cgs2-flags-tse7203-15", TSE[0], {"M": {"15:30": 10}, "Q": {"15:30": 10}}),
    Case("cgs2-flags-tse7203-15", TSE[1]),
    Case("cgs2-flags-hkex700-15", HKEX),
    Case("cgs2-flags-zc1-15", ZC),
    *(Case(f"ksw-flags-tse7203-{tf}", session, feed=feed) for tf in ("60", "240")
      for session in TSE for feed in (None, "cgs2-flags-tse7203-15")),
    # HKEX's opening cell is clipped: the next cell is also first. When that
    # next cell closes the day, the opening cell is also last. Old misses of
    # both flags, ten times each -> {} (plain and regular flags alike).
    Case("ksw-flags-hkex700-60", HKEX_GRID),
    Case("ksw-flags-hkex700-240", HKEX_GRID),
    *(Case(f"ksw-flags-zc1-{tf}", ZC, feed=feed) for tf in ("60", "240")
      for feed in (None, "cgs2-flags-zc1-15")),
)


def _interval(slug: str) -> str:
    return json.loads(tape_file(slug, "metrics.json").read_text())["interval"]


def _write_feed(stamps: list[int], path: Path) -> Path:
    path.write_text("timestamp,open,high,low,close,volume\n"
                    + "".join(f"{ts},100,101,99,100.5,1\n" for ts in stamps))
    return path


def _run(engine: Path, work: Path, stamps: list[int], session: str, timezone: str,
         input_tf: str = "15", script_tf: str = "15",
         extended: str = "") -> dict[str, list[tuple[int, bool]]]:
    """Flag name -> (script bar open, value) per script bar of the every-flag
    probe fed the bars ``stamps`` at ``input_tf``, under ``session`` and
    ``timezone``, and under the ``extended`` hours where they are given."""
    work.mkdir(parents=True, exist_ok=True)
    feed = _write_feed(stamps, work / "chart.csv")
    pine = work / "strategy.pine"
    if not pine.exists():
        pine.write_text(tape_file("cgs2-flags-hkex700-15", "strategy.pine")
                        .read_text(encoding="utf-8") + TRACE, encoding="utf-8")
        transpiled = transpile_json(pine)
        assert transpiled["ok"], transpiled["diagnostics"]
        build_strategy_library(transpiled["cpp"], work)
    overrides = {"input_tf": input_tf, "script_tf": script_tf,
                 "runtime_overrides": {"session": session, "timezone": timezone}}
    if extended:
        overrides["runtime_overrides"]["extended_hours"] = extended
    tag = hashlib.sha256(f"{session}@{timezone}@{input_tf}>{script_tf}@{extended}".encode()).hexdigest()[:10]
    _, records, _ = run_strategy(engine, work, feed, overrides, tag, trace=True)
    return {name: [(rec["timestamp"], rec["value"] == 1.0) for rec in records
                   if rec["name"] == name] for name in FLAGS.values()}


@pytest.fixture(scope="module")
def engine() -> Path:
    return skip_unless_e2e_env()


def _first_last() -> dict[str, tuple[set[str], set[str]]]:
    """Tape -> the opens, in local time, of the bars that TradingView flags as
    the first and as the last one of a day."""
    noted = json.loads(private_fixture("session_ismarket/window_first_last.json").read_text())
    return {slug: (set(opens["first"]), set(opens["last"])) for slug, opens in noted.items()}


def _recorded_window_tape(slug: str) -> tuple[set[str], set[str]]:
    timezone, bars = TAPES[slug]
    metrics = json.loads(tape_file(slug, "metrics.json").read_text())
    assert hashlib.sha256(tape_file(slug, "tv_trades.csv").read_bytes()).hexdigest() \
        == metrics["tvTradesCsvHash"], slug
    assert hashlib.sha256(tape_file(slug, "strategy.pine").read_bytes()).hexdigest() \
        == metrics["sourceArtifactHash"], slug
    assert metrics["wsProvenance"]["rangeProof"] == "covered", slug
    tape = read_tape(slug)
    assert len(tape) == bars == metrics["trades"], slug
    assert all(flags["M"] and not flags["P"] and not flags["Q"] for _, flags in tape), slug
    assert all(flags["F"] == flags["f"] and flags["L"] == flags["l"] for _, flags in tape), slug
    zone = ZoneInfo(timezone)
    opens = {letter: {dt.datetime.fromtimestamp(ts / 1000, zone).strftime("%H:%M")
                      for ts, flags in tape if flags[letter]} for letter in "FL"}
    return opens["F"], opens["L"]


def _assert_break_reopen(slug: str, timezone: str, hhmm: str) -> None:
    zone = ZoneInfo(timezone)
    inside = [flags for ts, flags in read_tape(slug)
              if dt.datetime.fromtimestamp(ts / 1000, zone).strftime("%H:%M") == hhmm]
    assert len(inside) == 10 and all(flags["M"] for flags in inside), slug


def test_tapes_are_the_recorded_exports() -> None:
    """Each export of a stock keeps its recorded flags and first/last bar opens."""
    for slug in STOCK_TAPES:
        assert _recorded_window_tape(slug) == _first_last()[slug], slug
    _assert_break_reopen("ksw-flags-tse7203-60", "Asia/Tokyo", "12:00")


@pytest.mark.parametrize("slug", PRIVATE_TAPES)
def test_private_tapes_are_the_recorded_exports(slug: str) -> None:
    """Each private export is checked independently of the others."""
    assert _recorded_window_tape(slug) == _first_last()[slug], slug
    if slug == "ksw-flags-zc1-60":
        _assert_break_reopen(slug, "America/Chicago", "08:00")


def test_private_all_tapes_have_the_recorded_first_last_opens() -> None:
    """The original complete first/last map requires every recorded export."""
    assert {slug: _recorded_window_tape(slug) for slug in TAPES} == _first_last()
    # A bar that opens in a break holds the reopen and is in market.
    for slug, timezone, hhmm in (("ksw-flags-tse7203-60", "Asia/Tokyo", "12:00"),
                                 ("ksw-flags-zc1-60", "America/Chicago", "08:00")):
        zone = ZoneInfo(timezone)
        inside = [flags for ts, flags in read_tape(slug)
                  if dt.datetime.fromtimestamp(ts / 1000, zone).strftime("%H:%M") == hhmm]
        assert len(inside) == 10 and all(flags["M"] for flags in inside), slug


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.key)
def test_multi_window_charts_are_tradingviews(case: Case, tmp_path: Path) -> None:
    timezone, _ = TAPES[case.slug]
    tape = read_tape(case.slug)
    tf = _interval(case.slug)
    source = read_tape(case.feed) if case.feed else tape
    feed_tf = _interval(case.feed) if case.feed else tf
    engine = skip_unless_e2e_env()
    stamps = [ts for ts, _ in source]
    stamps.append(next_chart_bar(source, int(feed_tf) * MINUTE, timezone))
    traces = _run(engine, tmp_path / "run", stamps, case.session, timezone, feed_tf, tf)
    zone = ZoneInfo(timezone)
    misses: dict[str, dict[str, int]] = {}
    for letter, name in FLAGS.items():
        got = traces[name][:len(tape)]
        assert [ts for ts, _ in got] == [ts for ts, _ in tape], (case.key, name)
        for (ts, g), (_, flags) in zip(got, tape):
            if g != flags[letter]:
                hhmm = dt.datetime.fromtimestamp(ts / 1000, zone).strftime("%H:%M")
                misses.setdefault(letter, {}).setdefault(hhmm, 0)
                misses[letter][hhmm] += 1
    assert misses == case.pinned, case.key
    print(f"session windows {case.key}: every flag == TradingView on {len(tape)} bars"
          + (f" but {case.pinned}" if case.pinned else ""))


def test_a_day_of_two_windows_has_one_first_and_one_last_bar(tmp_path: Path) -> None:
    """Three made days of a made session, from 10:00 to 11:30 and from 12:30 to 15:00, no tape. The
    two windows are one day: it begins with the first bar of the first window and ends with the last
    bar of the last one. Every bar is in market. So is the hour that opens in the break, because it
    holds the reopen."""
    engine = engine_or_skip()
    opens = {"15": [minute for minute in range(0, 24 * 60, 15)
                    if 600 <= minute < 690 or 750 <= minute < 900],
             "60": [600, 660, 720, 780, 840]}
    for tf, minutes in opens.items():
        stamps = [START_MS + (day * 24 * 60 + minute) * MINUTE for day in range(3) for minute in minutes]
        first, last = [[minute == end for _ in range(3) for minute in minutes]
                       for end in (minutes[0], minutes[-1])]
        always, never = [True for _ in stamps], [False for _ in stamps]
        traces = _run(engine, tmp_path / "run", stamps, "1000-1130U1230-1500", "UTC", tf, tf)
        assert {letter: [value for _, value in traces[name]] for letter, name in FLAGS.items()} == {
            "M": always, "P": never, "Q": never,
            "F": first, "L": last, "f": first, "l": last}, tf


def _day(timezone: str) -> list[int]:
    """Every 15-minute open of Tuesday 2025-03-04 .. Thursday 03-06 in
    ``timezone``: off-market bars between and after the windows included."""
    zone = ZoneInfo(timezone)
    return [int((dt.datetime.combine(dt.date(2025, 3, 4) + dt.timedelta(days=d), dt.time(0, 0),
                                     zone) + dt.timedelta(minutes=15 * q)).timestamp() * 1000)
            for d in range(3) for q in range(96)]


def _wednesday(timezone: str, stamps: list[int], traces: dict) -> dict[str, list[str]]:
    """``M``/``P``/``Q``/``PQ``/``-`` -> the Wednesday bar opens with those flags."""
    zone = ZoneInfo(timezone)
    rows: dict[str, list[str]] = {}
    for i, ts in enumerate(stamps):
        local = dt.datetime.fromtimestamp(ts / 1000, zone)
        if local.date() != dt.date(2025, 3, 5):
            continue
        key = "".join(letter for letter, name in (("M", "ismarket"), ("P", "ispremarket"),
                                                  ("Q", "ispostmarket")) if traces[name][i][1])
        rows.setdefault(key or "-", []).append(local.strftime("%H:%M"))
    return rows


def _span(opens: list[str]) -> tuple[int, str, str]:
    return len(opens), opens[0], opens[-1]


def test_pre_and_post_market_read_every_window(engine: Path, tmp_path: Path) -> None:
    """With extended hours from 04:00 to 20:00 the pre-market goes from 04:00 to the
    session day's first open and the post-market from its last close to 20:00,
    whichever window the session names first; a bar in
    the break between two windows is neither, and so is every bar of a
    session with an overnight window (the session-window handling, which
    the tapes above hold no off-market bar to test: every one of their bars is
    in market and neither pre- nor post-market)."""
    work = tmp_path / "run"
    hk = _day("Asia/Hong_Kong")
    in_order = _wednesday("Asia/Hong_Kong", hk, _run(engine, work, hk, "0930-1200,1300-1600",
                                                     "Asia/Hong_Kong", extended="0400-2000"))
    reversed_ = _wednesday("Asia/Hong_Kong", hk, _run(engine, work, hk, "1300-1600,0930-1200",
                                                      "Asia/Hong_Kong", extended="0400-2000"))
    assert in_order == reversed_
    assert _span(in_order["M"]) == (22, "09:30", "15:45")
    assert _span(in_order["P"]) == (22, "04:00", "09:15")
    assert _span(in_order["Q"]) == (16, "16:00", "19:45")
    lunch = ["12:00", "12:15", "12:30", "12:45"]
    assert set(lunch) <= set(in_order["-"]) and "PQ" not in in_order
    corn = _day("America/Chicago")
    overnight = _wednesday("America/Chicago", corn, _run(engine, work, corn, "1900-0745,0830-1320",
                                                         "America/Chicago", extended="0400-2000"))
    day_first = _wednesday("America/Chicago", corn, _run(engine, work, corn, "0830-1320,1900-0745",
                                                         "America/Chicago", extended="0400-2000"))
    assert overnight == day_first
    assert len(overnight["M"]) == 71 and set(overnight) == {"M", "-"}
    assert _span(overnight["-"]) == (25, "07:45", "18:45")
    print("session windows: pre-/post-market read every window: HKEX lunch "
          f"{lunch[0]}-{lunch[-1]} neither, either order; CBOT:ZC1! "
          f"{len(overnight['-'])} off-market bars neither")
