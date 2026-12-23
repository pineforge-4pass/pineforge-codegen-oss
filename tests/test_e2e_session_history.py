"""A session.* flag read with a history offset is the value the flag had on
that earlier bar, as TradingView's tapes prove.

Two TradingView tapes of one probe on a US-listed stock, with and without
extended hours, kept in a private repository and overlaid onto the paired
engine's ``tests/codegen-fixtures/session_ismarket/``. The probe reverses its
position at the close of every bar (``process_orders_on_close``), so each Entry
row is one chart bar, dated at its open, and its Signal carries what
TradingView evaluated there: the seven flags (``C``), the same flags ``[1]``
(``H``) and ``[2]`` (``T``), and single reads in other places of the script
(``B`` in a block run on every third bar, ``U`` in a function called on odd
bars, ``Z`` on the lazy side of an ``and``, ``K`` at an offset that changes by
bar, ``D`` at ``[0]``, ``W`` at ``[64]``; see the README). A third tape, of a
probe of functions on the extended-hours chart in the same private folder,
has one function at two call sites, reads on a lazy operand and in a block
inside a function, and a ``newSession()`` idiom at two call sites.

TradingView reads a flag's history by bars everywhere at the top level of the
script, in a block and on a lazy operand too: ``H`` is the previous bar's
``C`` on all 899 bars. Inside a function it reads the function's own calls,
each call site apart: ``U``, ``session.ispostmarket[1]`` in a function called
on odd bars, is the flag on the previous call, two bars back (7
extended-hours bars differ from the previous bar's flag), a second call site
of one function reads its own previous call, and a read on a lazy operand or
in a block inside a function called on every bar is the previous call's flag
too, not the previous time the read ran. Codegen gives each flag read at the
top level one Series pushed on every chart bar; a function or a method that
reads a flag at an offset is emitted once per call site and keeps the flag it
saw at its entry, over the bars without a call too; in a ``request.security``
expression the read runs on the requested clock, one value per requested bar.
This includes a flag bound to a global, read directly or through a helper
parameter, and a read in a function or a method that the expression calls. A
read in a method that a call can mean among several is refused at the read.

The legacy codegen (``LEGACY``) emitted ``<flag>[k]`` on a C++ bool and did not compile.
Each tape is replayed end to end -- ``transpile_json``, the built runtime,
``run_strategy.py`` with the session and timezone as runtime overrides -- on
flat bars stamped at the tape's entry times, plus the bar TradingView's chart
holds next (``next_chart_bar``): the flags are a function of the bars' times
and the symbol's session and timezone only.
"""

from __future__ import annotations

import csv
import datetime as dt
import gc
import hashlib
import json
import re
import weakref
from dataclasses import dataclass
from functools import cache
from math import nan
from pathlib import Path

import pytest

from pineforge_codegen.ast_nodes import Identifier, MemberAccess, NumberLiteral, Subscript
from tests._checked_ta_cpp import without_ordered_na_predicate
from tests._compile import compile_cpp
from tests._e2e import (
    REPO_ROOT, build_strategy_library, reference_codegen, reference_engine, run_strategy,
    skip_unless_e2e_env, transpile_json,
)
from tests._private_fixtures import private_fixture
from tests._legacy_cpp import legacy_tickerid_cpp, without_trade_history_policy
from tests.test_e2e_session_ismarket import next_chart_bar
from tests.test_security_helper_arg_history import _assert_completed, _run_requested


TAPES = ("cgs2-hist-aapl-15-reg", "cgs2-hist-aapl-15-ext")
EXTENDED = "cgs2-hist-aapl-15-ext"
FUNCTIONS = "cgs2-histfn-aapl-15-ext"
SESSION, TIMEZONE = "0930-1600", "America/New_York"
# Codegen main before these reads compiled: every session.*[k] read failed the
# C++ compile.
LEGACY = "b0231c38fc5128fae006dbda2c3770cbaa184dce"
# Accepted scaffold for whole-C++ noninterference only; historical semantic
# and compile comparisons keep their separate pre-feature references.
CPP_IDENTITY_REFERENCE = "1e6eb83354b74ede1326fe55e576e91ea81f156b"
FLAGS = ("ismarket", "ispremarket", "ispostmarket", "isfirstbar", "islastbar",
         "isfirstbar_regular", "islastbar_regular")
GROUPS = (("C", "c", 0), ("H", "h", 1), ("T", "t", 2))
BITS = ("B", "U", "Z", "K", "D", "W")
TRACE = "".join(
    f"\n// @pf-trace {prefix}_{flag}=session.{flag}" + (f"[{offset}]" if offset else "")
    for _, prefix, offset in GROUPS for flag in FLAGS
) + ("\n// @pf-trace b=blk\n// @pf-trace u=fn\n// @pf-trace z=lz"
     "\n// @pf-trace k=session.isfirstbar[k]\n// @pf-trace d=session.ismarket[0]"
     "\n// @pf-trace w=session.ismarket[64]\n")
# Flags off TradingView's on a tape, which the history reads carry: none. On
# the extended-hours chart the engine's session_isfirstbar_ /
# session_islastbar_ are the chart's day, the 04:00 and 19:45 bars, and its
# session_isfirstbar_regular_ / session_islastbar_regular_ the regular day's
# 09:30 and 15:45 bars (the session-window cases), as TradingView's.
PINNED: dict[str, dict[str, int]] = {}
QUARTER = 15 * 60_000


def tape_file(slug: str, name: str) -> Path:
    return private_fixture(f"session_ismarket/{slug}/{name}")


def _utc_ms(stamp: str, offset_hours: int) -> int:
    local = dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    return int((local - dt.timedelta(hours=offset_hours))
               .replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def parse_signal(signal: str) -> dict[str, bool]:
    """Trace name -> TradingView's value: ``c_<flag>``, ``h_<flag>`` ([1]) and
    ``t_<flag>`` ([2]) for the seven flags, then ``b u z k d w``."""
    values: dict[str, bool] = {}
    pos = 0
    for letter, prefix, _offset in GROUPS:
        assert signal[pos] == letter, signal
        for i, flag in enumerate(FLAGS):
            assert signal[pos + 1 + i] in "01", signal
            values[f"{prefix}_{flag}"] = signal[pos + 1 + i] == "1"
        pos += 1 + len(FLAGS)
    for letter in BITS:
        assert signal[pos] == letter and signal[pos + 1] in "01", signal
        values[letter.lower()] = signal[pos + 1] == "1"
        pos += 2
    assert pos == len(signal), signal
    return values


def read_tape(slug: str) -> list[tuple[int, dict[str, bool]]]:
    """(the chart bar's open in UTC ms, TradingView's values) per Entry row,
    in time order. The exports render times at UTC+8."""
    with tape_file(slug, "tv_trades.csv").open(encoding="utf-8-sig") as fh:
        rows = [row for row in csv.DictReader(fh) if row["Type"].startswith("Entry")]
    return sorted(((_utc_ms(row["Date and time"], 8), parse_signal(row["Signal"]))
                   for row in rows), key=lambda bar: bar[0])


def sources(n: int) -> dict[str, list[int | None]]:
    """Trace name -> per bar, the bar whose flag the read returns (``None``: no
    such bar, the read is false). TradingView's rules, from its tapes: by bars
    at the top level, by calls in a function."""
    out: dict[str, list[int | None]] = {}

    def at(i: int) -> int | None:
        return i if i >= 0 else None

    for _, prefix, offset in GROUPS:
        for flag in FLAGS:
            out[f"{prefix}_{flag}"] = [at(i - offset) for i in range(n)]
    block, held = [], None
    for i in range(n):
        if i % 3 == 0:  # the block runs; blk := session.ispremarket[1]
            held = at(i - 1)
        block.append(held)
    out["b"] = block
    # post1() runs on odd bars; its [1] is its previous call, two bars back.
    out["u"] = [at(i - 2) if i % 2 == 1 and i >= 3 else None for i in range(n)]
    out["z"] = [at(i - 1) if i % 2 == 0 else None for i in range(n)]
    out["k"] = [at(i - (i % 2 + 1)) for i in range(n)]
    out["d"] = list(range(n))
    out["w"] = [at(i - 64) for i in range(n)]
    return out


READS = {"b": "ispremarket", "u": "ispostmarket", "z": "islastbar", "k": "isfirstbar",
         "d": "ismarket", "w": "ismarket",
         **{f"{prefix}_{flag}": flag for _, prefix, _o in GROUPS for flag in FLAGS}}


def _write_feed(stamps: list[int], path: Path) -> Path:
    path.write_text("timestamp,open,high,low,close,volume\n"
                    + "".join(f"{ts},100,101,99,100.5,1\n" for ts in stamps))
    return path


def _replay_stamps(slug: str) -> list[int]:
    if slug == FUNCTIONS:
        last = [(ts, {"L": values["c"]["islastbar"]}) for ts, values in read_function_tape()]
    else:
        last = [(ts, {"L": values["c_islastbar"]}) for ts, values in read_tape(slug)]
    return [ts for ts, _ in last] + [next_chart_bar(last, QUARTER, TIMEZONE)]


OVERRIDES = {"input_tf": "15", "script_tf": "15",
             "runtime_overrides": {"session": SESSION, "timezone": TIMEZONE}}


@dataclass
class Replay:
    cpp: str
    diagnostics: list[dict]
    traces: list[dict]
    trades: bytes


def _replay(engine: Path, work: Path, source: str, stamps: list[int],
            codegen: Path = REPO_ROOT, reference_host: Path | None = None) -> Replay:
    """Build and run ``source`` on ``engine``; a caller replaying a historical
    generator names the ``reference_host`` that builds and runs its C++ instead."""
    work.mkdir(parents=True, exist_ok=True)
    feed = _write_feed(stamps, work / "chart.csv")
    pine = work / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    transpiled = transpile_json(pine, codegen)
    if not transpiled.get("ok"):
        raise RuntimeError("transpile_json refused it:\n"
                           + json.dumps(transpiled.get("diagnostics"), indent=1))
    build_strategy_library(transpiled["cpp"], work, reference_host=reference_host)
    trades, records, _ = run_strategy(reference_host or engine, work, feed, OVERRIDES,
                                      "replay", trace=True)
    return Replay(transpiled["cpp"], transpiled.get("diagnostics", []), records or [], trades)


PAYLOAD_PROBE = '''//@version=6
strategy("session history on the requested clock", overlay=true)
sm() => session.ismarket
sp() => session.ispremarket
sq() => session.ispostmarket
m1 = request.security(syminfo.tickerid, "60", session.ismarket[1])
p1 = request.security(syminfo.tickerid, "60", session.ispremarket[1])
q2 = request.security(syminfo.tickerid, "60", session.ispostmarket[2])
m1_ref = request.security(syminfo.tickerid, "60", sm()[1])
p1_ref = request.security(syminfo.tickerid, "60", sp()[1])
q2_ref = request.security(syminfo.tickerid, "60", sq()[2])
first = request.security(syminfo.tickerid, "60", session.ispremarket[1] == false)
if m1 or p1 or q2
    strategy.entry("L", strategy.long)
// @pf-trace m1=m1
// @pf-trace p1=p1
// @pf-trace q2=q2
// @pf-trace m1_ref=m1_ref
// @pf-trace p1_ref=p1_ref
// @pf-trace q2_ref=q2_ref
// @pf-trace first=first
'''


@pytest.fixture(scope="session")
def replays(tmp_path_factory):
    """Load and cache only the replay a test needs, so a missing private tape
    skips that test without making it depend on any other tape."""
    base = tmp_path_factory.mktemp("session_history")

    @cache
    def load(key: str) -> Replay | Exception | None:
        slug = EXTENDED if key in ("payload", "legacy") else key
        if key == "payload":
            source = PAYLOAD_PROBE
        else:
            trace = FUNCTION_TRACE if slug == FUNCTIONS else TRACE
            source = tape_file(slug, "strategy.pine").read_text(encoding="utf-8") + trace
        stamps = _replay_stamps(slug)
        engine = skip_unless_e2e_env()
        codegen = reference_codegen(LEGACY) if key == "legacy" else REPO_ROOT
        if codegen is None:
            return None
        try:
            return _replay(engine, base / key, source, stamps, codegen)
        except Exception as exc:  # judged by the test that needs it
            return exc

    return load


def _ok(replays, key: str) -> Replay:
    replay = replays(key)
    if isinstance(replay, Exception):
        pytest.fail(f"[{key}] {replay}", pytrace=False)
    return replay


def traced(replay: Replay, name: str) -> list[bool]:
    return [rec["value"] == 1.0 for rec in replay.traces if rec["name"] == name]


def test_tapes_are_the_recorded_exports() -> None:
    """Every fixture is its export byte for byte, and TradingView's reads
    follow one rule on every bar of both tapes: the top-level reads are the
    flags of earlier bars, the function's read that of its previous call."""
    for slug in TAPES:
        metrics = json.loads(tape_file(slug, "metrics.json").read_text())
        tape_bytes = tape_file(slug, "tv_trades.csv").read_bytes()
        pine_bytes = tape_file(slug, "strategy.pine").read_bytes()
        assert hashlib.sha256(tape_bytes).hexdigest() == metrics["tvTradesCsvHash"], slug
        assert hashlib.sha256(pine_bytes).hexdigest() == metrics["sourceArtifactHash"], slug
        assert metrics["wsProvenance"]["rangeProof"] == "covered", slug
        tape = read_tape(slug)
        assert len(tape) == metrics["trades"], slug
        values = [flags for _, flags in tape]
        for name, src in sources(len(tape)).items():
            want = [False if j is None else values[j][f"c_{READS[name]}"] for j in src]
            assert [v[name] for v in values] == want, (slug, name)
    ext = [flags for _, flags in read_tape(EXTENDED)]
    by_bar = [ext[i - 1]["c_ispostmarket"] if i % 2 == 1 else False for i in range(len(ext))]
    by_call = [v["u"] for v in ext]
    assert sum(a != b for a, b in zip(by_bar, by_call)) == 7
    assert sum(v["c_ispremarket"] for v in ext) == 220
    assert sum(v["c_ispostmarket"] for v in ext) == 159
    metrics = json.loads(tape_file(FUNCTIONS, "metrics.json").read_text())
    assert hashlib.sha256(tape_file(FUNCTIONS, "tv_trades.csv").read_bytes()).hexdigest() \
        == metrics["tvTradesCsvHash"]
    assert hashlib.sha256(tape_file(FUNCTIONS, "strategy.pine").read_bytes()).hexdigest() \
        == metrics["sourceArtifactHash"]
    assert metrics["wsProvenance"]["rangeProof"] == "covered"
    tape = read_function_tape()
    assert len(tape) == metrics["trades"] == 639
    values = [flags for _, flags in tape]
    for name, want in function_rule([v["c"] for v in values]).items():
        assert [v[name] for v in values] == want, name
    by_bar = function_rule([v["c"] for v in values], by_calls=False)
    assert {name: sum(a != b for a, b in zip(by_bar[name], [v[name] for v in values]))
            for name in ("b", "z", "k")} == {"b": 7, "z": 12, "k": 13}


@pytest.mark.parametrize("slug", TAPES)
def test_history_reads_are_the_earlier_values(slug: str, replays) -> None:
    """Every read returns the flag PineForge computed on the bar TradingView's
    rule names: by bars at the top level, by calls in a function."""
    replay = _ok(replays, slug)
    n = len(read_tape(slug)) + 1
    current = {flag: traced(replay, f"c_{flag}") for flag in FLAGS}
    assert all(len(values) == n for values in current.values())
    for name, src in sources(n).items():
        want = [False if j is None else current[READS[name]][j] for j in src]
        assert traced(replay, name) == want, name


@pytest.mark.parametrize("slug", TAPES)
def test_history_reads_are_tradingviews(slug: str, replays) -> None:
    """Each read equals TradingView's on every bar, except where the flag it
    reads already differs from TradingView on the bar it reads (``PINNED``)."""
    replay = _ok(replays, slug)
    tape = read_tape(slug)
    n = len(tape)
    wrong_current = {}
    for flag in FLAGS:
        got = traced(replay, f"c_{flag}")[:n]
        wrong_current[flag] = {i for i in range(n) if got[i] != tape[i][1][f"c_{flag}"]}
    assert {flag: len(bars) for flag, bars in wrong_current.items() if bars} == PINNED.get(slug, {})
    for name, src in sources(n).items():
        got = traced(replay, name)[:n]
        missed = {i for i in range(n) if got[i] != tape[i][1][name]}
        expected = {i for i in range(n) if src[i] is not None
                    and src[i] in wrong_current[READS[name]]}
        assert missed == expected, (name, sorted(missed)[:5], sorted(expected)[:5])
    reads = sum(len(src) for src in sources(n).values()) - 7 * n
    print(f"session history {slug}: {reads} reads on {n} bars == TradingView"
          + (f" but for the pinned flags {PINNED[slug]}" if slug in PINNED else ""))


def test_payload_history_runs_on_the_requested_clock(replays) -> None:
    """In a request.security payload a flag's history is the requested
    bars': ``session.ismarket[1]`` equals ``sm()[1]`` with ``sm() =>
    session.ismarket`` on every chart bar, and a read before the first
    requested bar is false."""
    replay = _ok(replays, "payload")
    for name in ("m1", "p1", "q2"):
        assert traced(replay, name) == traced(replay, f"{name}_ref"), name
        assert len(traced(replay, name)) == len(_replay_stamps(EXTENDED))
    assert any(traced(replay, "p1")) and not all(traced(replay, "p1"))
    assert re.search(r"Series<bool> _sec\d+_expr_hist_\d+", replay.cpp)
    # Before the first requested bar the read is false, as a bool history is.
    first = [rec["value"] for rec in replay.traces
             if rec["name"] == "first" and rec["value"] == rec["value"]]
    assert first[:1] == [1.0]


def test_pre_lane_build_did_not_compile(replays) -> None:
    legacy = replays("legacy")
    assert legacy is not None, f"NOT COMPARED: the legacy codegen ({LEGACY}) is unavailable"
    assert isinstance(legacy, Exception) and "compile failed" in str(legacy)


def _transpiled(tmp_path: Path, body: str) -> dict:
    pine = tmp_path / "strategy.pine"
    pine.write_text('//@version=6\nstrategy("session history", overlay=true)\n' + body,
                    encoding="utf-8")
    result = transpile_json(pine)
    assert result["ok"], result["diagnostics"]
    return result


def test_top_level_reads_share_one_series_per_flag(tmp_path: Path) -> None:
    """Needs no engine: each flag read at the top level has one Series,
    declared once and pushed once at the top of every chart bar with the
    flag's own lowering, whatever block or operand reads it; a flag read
    without an offset has none."""
    cpp = _transpiled(tmp_path, "var bool held = false\n"
                                "if bar_index % 3 == 0\n"
                                "    held := session.ispremarket[1]\n"
                                "lazy = bar_index % 2 == 0 and session.ispremarket[2]\n"
                                "k = bar_index % 2 + 1\n"
                                "if held or lazy or session.isfirstbar[k] or session.ismarket\n"
                                '    strategy.entry("L", strategy.long)\n')["cpp"]
    assert cpp.count("Series<bool> _pf_session_hist_ispremarket") == 1
    assert cpp.count("Series<bool> _pf_session_hist_isfirstbar") == 1
    assert "_pf_session_hist_ismarket" not in cpp
    pushes = [line.strip() for line in cpp.splitlines()
              if "_pf_session_hist_" in line and (".push(" in line or ".update(" in line)]
    premarket = ("(!session_ismarket_ "
                 "&& pine_session_ispremarket(syminfo_.session, syminfo_.timezone, "
                 "current_bar_.timestamp))")
    assert pushes == [
        "if (history_advances_new_bar()) _pf_session_hist_isfirstbar.push(session_isfirstbar_);",
        "else _pf_session_hist_isfirstbar.update(session_isfirstbar_);",
        f"if (history_advances_new_bar()) _pf_session_hist_ispremarket.push({premarket});",
        f"else _pf_session_hist_ispremarket.update({premarket});",
    ]
    assert "_pf_session_hist_ispremarket[1]" in cpp
    assert "_pf_session_hist_ispremarket[2]" in cpp
    body = cpp.index("void on_source_bar(")
    assert body < cpp.index("_pf_session_hist_ispremarket.push(") < cpp.index(
        "_pf_session_hist_ispremarket[1]", body)


def test_function_reads_its_call_sites_calls(tmp_path: Path) -> None:
    """Needs no engine: a function that reads a flag at an offset is emitted
    once per call site, and each body gives the flag to its own Series at
    entry, before any read of it can be skipped. The body that every bar runs
    opens the bar's slot itself. Where a bar can skip the call, every bar opens
    the slot with the flag of the call before."""
    cpp = _transpiled(tmp_path, "post1() => bar_index % 2 == 0 and session.ispostmarket[1]\n"
                                "a = post1()\n"
                                "b = bar_index % 2 == 1 ? post1() : false\n"
                                'if a or b\n    strategy.entry("L", strategy.long)\n')["cpp"]
    assert "_pf_session_hist_" not in cpp
    members = re.findall(r"Series<bool> (_session_call_\d+)", cpp)
    assert len(members) == 2
    bodies = re.findall(r"bool post1_cs(\d)\(\) \{\n(.*?)\n    \}", cpp, flags=re.S)
    assert [index for index, _ in bodies] == ["0", "1"]
    for (index, body), member in zip(bodies, members):
        lines = body.strip().splitlines()
        if index == "0":
            assert lines[0].strip().startswith(f"if (history_advances_new_bar()) {member}.push(")
            assert lines[1].strip().startswith(f"else {member}.update(")
        else:
            assert lines[0].strip().startswith(f"{member}.update(")
            assert f"if (history_advances_new_bar()) {member}.push({member}.current());" in cpp
        assert f"{member}[1]" in body


def read_function_tape() -> list[tuple[int, dict]]:
    """(the chart bar's open in UTC ms, TradingView's values) per Entry row of
    the function probe: ``c`` the seven flags by name, then ``a b z k n o``."""
    with tape_file(FUNCTIONS, "tv_trades.csv").open(encoding="utf-8-sig") as fh:
        rows = [row for row in csv.DictReader(fh) if row["Type"].startswith("Entry")]
    tape = []
    for row in rows:
        signal = row["Signal"]
        assert signal[0] == "C" and len(signal) == 20, signal
        flags = {flag: signal[1 + i] == "1" for i, flag in enumerate(FLAGS)}
        values = {"c": flags}
        for pos, letter in zip(range(8, 20, 2), "ABZKNO"):
            assert signal[pos] == letter and signal[pos + 1] in "01", signal
            values[letter.lower()] = signal[pos + 1] == "1"
        tape.append((_utc_ms(row["Date and time"], 8), values))
    return sorted(tape, key=lambda bar: bar[0])


def function_rule(flags: list[dict[str, bool]], by_calls: bool = True) -> dict[str, list[bool]]:
    """What each read of the function probe returns from the flags per bar:
    by the calls of its own call site (TradingView), or, ``by_calls=False``,
    by bars for ``b`` and by the reads that ran for ``z`` and ``k``."""
    n = len(flags)

    def flag(name: str, i: int) -> bool:
        return i >= 0 and flags[i][name]

    post, pre, market = "ispostmarket", "ispremarket", "ismarket"
    back = {"b": 2, "z": 1, "k": 1} if by_calls else {"b": 1, "z": 2, "k": 3}
    return {
        "a": [flag(post, i - 1) for i in range(n)],
        "b": [i % 2 == 1 and flag(post, i - back["b"]) and (i >= 3 or not by_calls)
              for i in range(n)],
        "z": [i % 2 == 0 and flag(post, i - back["z"]) for i in range(n)],
        "k": [i % 3 == 0 and flag(pre, i - back["k"]) for i in range(n)],
        "n": [flag(market, i) and not flag(market, i - 1) for i in range(n)],
        "o": [flag(market, i) and not flag(market, i - 1) for i in range(n)],
    }


FUNCTION_TRACE = "".join(f"\n// @pf-trace c_{flag}=session.{flag}" for flag in FLAGS) + "".join(
    f"\n// @pf-trace {name}={name}" for name in "abzkno") + "\n"


def test_function_reads_are_tradingviews(replays) -> None:
    """The function probe replayed: every read is TradingView's on every bar,
    by the calls of its own call site."""
    replay = _ok(replays, FUNCTIONS)
    tape = read_function_tape()
    n = len(tape)
    current = [{flag: v for flag, v in zip(FLAGS, bits)} for bits in zip(
        *(traced(replay, f"c_{flag}")[:n] for flag in FLAGS))]
    for flag in ("ismarket", "ispremarket", "ispostmarket"):
        assert [c[flag] for c in current] == [v["c"][flag] for _, v in tape], flag
    for name, want in function_rule(current).items():
        got = traced(replay, name)[:n]
        assert got == want, name
        assert got == [v[name] for _, v in tape], name
    print(f"session history in functions: {6 * n} reads on {n} bars == TradingView")


_MARKET = "m = session.ismarket\n"
_MARKET_HELPER = _MARKET + "f(x) => x[1]\n"
_MARKET_READ = "f() => session.ismarket[1]\n"


@pytest.mark.parametrize("definitions,payload,session,expected", [
    # TradingView reading 6dfc474e, recorded 12-14: ga2a equals the previous hour's flag. Excludes chart history.
    pytest.param(_MARKET, "m[1]", "0000-0500", [0, 1, 1, 1, 1], id="ga2a"),
    # TradingView reading 6dfc474e, recorded 12-14: ga2b equals the previous hour's flag. Excludes chart history.
    pytest.param(_MARKET_HELPER, "f(m)", "0000-0500", [0, 1, 1, 1, 1], id="ga2b"),
    # TradingView reading 6dfc474e, recorded 12-14: ga2c equals the previous hour's flag. Excludes chart history.
    pytest.param("", "session.ismarket[1]", "0000-0500", [0, 1, 1, 1, 1], id="ga2c"),
    # TradingView reading 6dfc474e, recorded 12-14: ga2d equals the current hour's flag. Excludes chart history.
    pytest.param(_MARKET, "m", "0000-0500", [1, 1, 1, 1, 1], id="ga2d"),
    # What the request calls, and the line that writes a variable it reads, are worked out
    # on its own bars: the same answers as ga2c, the read in the request itself. The
    # chart's history would be true from the first hour on.
    pytest.param(_MARKET_READ, "f()", "0000-0500", [0, 1, 1, 1, 1], id="function"),
    pytest.param(_MARKET_READ, "f() and f()", "0000-0500", [0, 1, 1, 1, 1], id="two-calls"),
    pytest.param(_MARKET_READ + "g() => nz(f() ? 1.0 : na) > 0\n", "g()", "0000-0500",
                 [0, 1, 1, 1, 1], id="function-in-nz"),
    pytest.param("method f(float self) => session.ismarket[1] and self > 0\n", "close.f()",
                 "0000-0500", [0, 1, 1, 1, 1], id="method"),
    pytest.param(_MARKET_READ + "var float g = 0.0\ng := nz(f() ? 1.0 : na)\n", "g > 0",
                 "0000-0500", [0, 1, 1, 1, 1], id="written-variable"),
    # What stands beside the read is the chart's. No hour ends on the chart's first bar.
    pytest.param("", "nz(session.ismarket[1] and not barstate.isfirst ? 1.0 : na) > 0",
                 "0000-0500", [0, 1, 1, 1, 1], id="beside-the-chart"),
    # The past counts the hours, read or not: hour 2 reads it first, and has that of hour 1.
    pytest.param("", "hour >= 2 and session.ismarket[1]", "0000-0500", [0, 0, 1, 1, 1],
                 id="behind-and"),
    # Two out-of-session cases return with the engine fix for requested-bar closes
    # (pineforge-engine issue #1616), in the same PR as the ENGINE_SHA bump that
    # carries that fix.
])
def test_requested_session_flag(tmp_path, definitions, payload, session, expected):
    """Four 15-minute children per hour, starting at midnight UTC.

    Supply extended hours in the feed itself: with a 01:00–03:00 market,
    the requested bars open outside, inside, inside, outside, outside.
    The first history read is false even if the first hour is in market.
    """
    cpp = _transpiled(
        tmp_path, definitions + f'v = request.security(syminfo.tickerid, "60", {payload})\n'
        'plot(v ? 1 : 0)\n',
    )["cpp"]
    _assert_completed(_run_requested(cpp, session=session)["chart15"], expected)


@pytest.mark.parametrize("definitions,expected", [
    # TradingView reading e2d057c3, recorded 12-14: ga71s/p reads the same through request.security for both names; g[1] is the previous requested bar's value. Excludes chart history.
    pytest.param("{name} = 7.0\n", [nan, 7, 7, 7, 7], id="ga71"),
    # TradingView reading e2d057c3, recorded 12-14: ga72s/p reads the same through request.security for both names; g[1] is the previous requested bar's value. Excludes chart history.
    pytest.param("{name} = syminfo.mintick\n", [nan, 0.01, 0.01, 0.01, 0.01], id="ga72"),
    # TradingView reading e2d057c3, recorded 12-14: ga73s/p reads the same through request.security for both names; g[1] is the previous requested bar's value. Excludes chart history.
    pytest.param("{name} = ta.sma(close, 3)\n", [nan, nan, nan, 6, 9], id="ga73"),
    # TradingView reading e2d057c3, recorded 12-14: ga74s/p reads the same through request.security for both names; g[1] is the previous requested bar's value. Excludes chart history.
    pytest.param("x = close + 1.0\n{name} = x\n", [nan, 4, 7, 10, 13], id="ga74"),
    # TradingView reading e2d057c3, recorded 12-14: ga75s/p reads the same through request.security for both names; g[1] is the previous requested bar's value. Excludes chart history.
    pytest.param("{name} = if close >= open\n    high\nelse\n    low\n",
                 [nan, 3, 6, 9, 12], id="ga75"),
    # TradingView reading e2d057c3, recorded 12-14: ga76s/p reads the same through request.security for both names; g[1] is the previous requested bar's value. Excludes chart history.
    pytest.param("x = close + 1.0\n{name} = x[2]\n", [nan, nan, nan, 4, 7], id="ga76"),
])
def test_requested_global_history_by_name(tmp_path, definitions, expected):
    """The five requested hours close at 3, 6, 9, 12, 15, each at its high.

    Translate the two scripts separately so neither declaration can affect
    the other's binding. Check both against the previous hourly values.
    """
    for name in ("volume", "gvalue"):
        cpp = _transpiled(
            tmp_path, definitions.format(name=name)
            + f'v = request.security(syminfo.tickerid, "60", {name}[1])\nplot(v)\n',
        )["cpp"]
        _assert_completed(_run_requested(cpp)["chart15"], expected)


def test_a_request_and_the_chart_keep_a_methods_history_apart(tmp_path: Path) -> None:
    """Needs no engine: a request leaves a method that reads an object's field on
    the chart, with a warning. Reached through a function that the chart calls
    too, it is a copy of its own: the chart's bars get one flag each."""
    result = _transpiled(tmp_path, "type Foo\n    float v = 1\n"
                                   "method m(Foo self) => session.ismarket[1] and self.v > 0\n"
                                   "foo = Foo.new()\n"
                                   "w() => foo.m()\n"
                                   "a = w()\n"
                                   'x = request.security(syminfo.tickerid, "60", w()) or a\n'
                                   'if x\n    strategy.entry("L", strategy.long)\n')
    assert any("calls method 'm' on the chart's bar" in d["message"]
               for d in result["diagnostics"]), result["diagnostics"]
    cpp = result["cpp"]
    start = cpp.index("void _eval_security_0(")
    [requested] = set(re.findall(r"\b_udt_Foo_m_\w+(?=\()", cpp[start:cpp.index("\n    }\n", start)]))
    [chart] = re.findall(r"bool w_cs0\(\) \{\n.*?\b(_udt_Foo_m_\w+)\(", cpp, re.S)
    assert requested != chart
    compile_cpp(cpp, label="a method's history on the chart and in a request")


def test_a_variable_the_request_does_not_read_refuses_nothing(tmp_path: Path) -> None:
    """Needs no engine: the request's own ``g`` is a parameter. The script's
    ``g``, whose line reads a flag's history in a function, stays the chart's."""
    cpp = _transpiled(tmp_path, "f() => session.ismarket[3] ? 1.0 : 0.0\n"
                                "var float g = 0.0\n"
                                "g := nz(f())\n"
                                "h(float g) => g > open\n"
                                'x = request.security(syminfo.tickerid, "60", h(close)) or g > 0\n'
                                'if x\n    strategy.entry("L", strategy.long)\n')["cpp"]
    compile_cpp(cpp, label="a variable's name taken by a parameter")


REFUSED = {
    # The definition of ``a`` has one call, for the chart and for the request.
    "a method on an object in a variable the request reads": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) => session.ismarket[1] and self.v > 0\n"
        "foo = Foo.new()\n"
        "a = foo.m()\n"
        'x = request.security(syminfo.tickerid, "60", a) or a\n', (5, 39), "request.security"),
    # TradingView refuses a function call as a record field default (compile error CE10133),
    # so the script stops at the default, before the session read in the function is reached.
    "a function a UDT field default calls": (
        "f() => session.ismarket[1]\n"
        "type Foo\n    bool v = f()\n"
        "x = Foo.new().v\n", (5, 14),
        "The default value cannot be a function, variable or calculation"),
    # A method cannot call allow_entry_in (TV CE10188); see
    # test_allow_entry_in_scope.py. Passing a method's history-derived
    # direction to a global call still raises the qualifier error.
}


@pytest.mark.parametrize("place", REFUSED)
def test_unsupported_places_are_refused_at_the_read(place: str, tmp_path: Path) -> None:
    """Needs no engine: where one call would step a flag's history for the
    chart and for a request, the read is refused, and never given a state
    that the two share."""
    body, (line, col), reason = REFUSED[place]
    pine = tmp_path / "strategy.pine"
    pine.write_text('//@version=6\nstrategy("session history", overlay=true)\n' + body
                    + 'if x\n    strategy.entry("L", strategy.long)\n', encoding="utf-8")
    result = transpile_json(pine)
    assert not result["ok"]
    errors = [d for d in result["diagnostics"] if d["severity"] == "error"]
    assert len(errors) == 1 and (errors[0]["line"], errors[0]["col"]) == (line, col), errors
    assert reason in errors[0]["message"], errors[0]["message"]


def test_a_payload_read_in_a_function_needs_no_call_history(tmp_path: Path) -> None:
    """Needs no engine: a function whose only read is written in its own
    request.security expression reads the requested clock's history; it keeps
    no per-call Series."""
    cpp = _transpiled(tmp_path, "f() => request.security(syminfo.tickerid, \"60\", session.ismarket[1])\n"
                                "a = f()\nb = bar_index % 2 == 0 ? f() : false\n"
                                'if a or b\n    strategy.entry("L", strategy.long)\n')["cpp"]
    assert "_session_call_" not in cpp
    assert re.search(r"Series<bool> _sec\d+_expr_hist_\d+", cpp)
    compile_cpp(cpp, label="payload read in a function")


def test_generated_member_names_stay_distinct(tmp_path: Path) -> None:
    """Needs no engine: a per-call session Series is numbered past a script
    name spelled like one (``_session_call_1``), which keeps its name, and so
    is the top-level Series (``_pf_session_hist_ismarket``): the TU compiles."""
    cpp = _transpiled(tmp_path, "_session_call_1 = close > open\n"
                                "_pf_session_hist_ismarket = 2.0\n"
                                "post1() => session.ispostmarket[1]\n"
                                "a = post1()\n"
                                "if a or _session_call_1 or session.ismarket[1] "
                                "or _pf_session_hist_ismarket > 1\n"
                                '    strategy.entry("L", strategy.long)\n')["cpp"]
    assert "Series<bool> _session_call_2" in cpp and "_session_call_1 = " in cpp
    assert "Series<bool> _pf_session_hist_ismarket__pf2" in cpp
    assert "_pf_session_hist_ismarket = " in cpp
    compile_cpp(cpp, label="generated member names")


STILL_COMPILE = {
    "a read in alert() of a method a request.security expression calls": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) =>\n"
        '    alert(session.ismarket[1] ? "in" : "out")\n'
        "    self.v\n"
        "foo = Foo.new()\n"
        'x = request.security(syminfo.tickerid, "60", foo.m()) > 0\n'),
    "a read in plot() at the top level": (
        "plot(session.ismarket[1] ? 1 : 0)\n"
        "x = close > open\n"),
    "a read in a strategy.entry alert_message in a function": (
        "f() =>\n"
        '    strategy.entry("L", strategy.long, alert_message = session.ismarket[1] ? "a" : "b")\n'
        "    close\n"
        "x = f() > 0\n"),
    "a read in a drawing's color in a method called on typed and untyped receivers": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) =>\n"
        "    line.new(bar_index - 1, low, bar_index, high, "
        "color = session.ismarket[1] ? color.green : color.red)\n"
        "    self.v > 0\n"
        "mk() => Foo.new()\n"
        "foo = Foo.new()\n"
        "x = mk().m() or foo.m()\n"),
    "a read in a drawing's color in a function a trace calls": (
        "f() =>\n"
        "    label.new(bar_index, high, \"x\", color = session.ismarket[1] ? color.green : color.red)\n"
        "    close > open\n"
        "x = f()\n"
        "// @pf-trace t=f()\n"),
    "a read in a drawing's color in a method": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) =>\n"
        "    line.new(bar_index - 1, low, bar_index, high, "
        "color = session.ismarket[1] ? color.green : color.red)\n"
        "    self.v > 0\n"
        "mk() => Foo.new()\n"
        "x = mk().m()\n"),
    # The codegen renders these arguments, then leaves them out of the C++.
    "a read in color.from_gradient in a method": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    self.v > 0\n"
        "foo = Foo.new()\n"
        "x = foo.m()\n"),
    "a read in color.from_gradient's colors in a method": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) =>\n"
        "    d = color.from_gradient(close, 0, 1, session.ispremarket[1] ? color.red : color.green, color.green)\n"
        "    self.v > 0\n"
        "foo = Foo.new()\n"
        "x = foo.m()\n"),
    "a read in a drawing's xloc or yloc in a method": (
        "type Foo\n    float v = 1\n"
        "var label lb = label.new(bar_index, high, \"x\")\n"
        "var line ln = line.new(bar_index, low, bar_index, high)\n"
        "var box bx = box.new(bar_index, high, bar_index, low)\n"
        "method m(Foo self) =>\n"
        "    lb.set_yloc(session.ismarket[1] ? yloc.abovebar : yloc.belowbar)\n"
        "    label.set_xloc(lb, bar_index, session.ispremarket[1] ? xloc.bar_index : xloc.bar_time)\n"
        "    ln.set_xloc(bar_index - 1, bar_index, session.ispostmarket[1] ? xloc.bar_index : xloc.bar_time)\n"
        "    box.set_xloc(bx, bar_index - 1, bar_index, session.isfirstbar[1] ? xloc.bar_index : xloc.bar_time)\n"
        "    self.v > 0\n"
        "foo = Foo.new()\n"
        "x = foo.m()\n"),
    "a read in array.covariance's biased and str.tostring's format in a method": (
        "type Foo\n    float v = 1\n"
        "method m(Foo self) =>\n"
        "    aa = array.new<float>(3, 1.0)\n"
        "    ab = array.new<float>(3, 2.0)\n"
        "    cv = aa.covariance(ab, session.ismarket[1])\n"
        "    sb = str.tostring(close > open, session.ispremarket[1] ? \"a\" : \"b\")\n"
        "    ss = str.tostring(\"abc\", session.ispostmarket[1] ? \"a\" : \"b\")\n"
        "    self.v > 0\n"
        "foo = Foo.new()\n"
        "x = foo.m()\n"),
    "a read in color.from_gradient in a function a method calls": (
        "type Foo\n    float v = 1\n"
        "g() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open\n"
        "method m(Foo self) => g() and self.v > 0\n"
        "foo = Foo.new()\n"
        "x = foo.m()\n"),
    "a read in color.from_gradient in a function a request.security expression calls": (
        "f() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open ? 1.0 : 0.0\n"
        'x = request.security(syminfo.tickerid, "60", f()) > 0\n'),
    "a read in color.from_gradient in a function a global calls, the global's name shadowed": (
        "f() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open\n"
        "a = f()\n"
        "g(float a) => a * 2\n"
        'x = a and request.security(syminfo.tickerid, "60", g(close)) > 0\n'),
    "a read in color.from_gradient in a function a UDT field default calls": (
        "f() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open\n"
        # TradingView refuses a function call as a record field default (compile error
        # CE10133), so the call is passed to the constructor instead; the row's purpose
        # (the session read inside a function a UDT value is built from) is unchanged.
        "type Foo\n    bool v = false\n"
        "foo = Foo.new(v = f())\n"
        "x = foo.v\n"),
    "a read in color.from_gradient in a request.security expression": (
        'c = request.security(syminfo.tickerid, "60", color.from_gradient('
        "session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green))\n"
        "x = close > open\n"),
    "a read in color.from_gradient in a function a trace calls": (
        "f() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open\n"
        "x = f()\n"
        "// @pf-trace t=f()\n"),
    "a read in color.from_gradient in a function a trace calls, a string spelled like its Series": (
        's = "_session_call_1[1]"\n'
        "f() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open\n"
        "x = f() and str.length(s) > 0\n"
        "// @pf-trace t=f()\n"),
    # A clone for the read would put a wrapper's int and float calls on one
    # variant; the read is left out, so no clone is made.
    "a read in color.from_gradient in a function a wrapper calls with an int and a float": (
        "shade(v) =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    v\n"
        "wrap(y) => shade(y)\n"
        "a = wrap(close)\n"
        "b = wrap(time)\n"
        "c = shade(high)\n"
        "x = a > c and b > 0\n"),
    "a read in a drawing's color in a function a wrapper calls with an int and a float": (
        "f(v) =>\n"
        "    label.new(bar_index, high, \"x\", color = session.ismarket[1] ? color.red : color.green)\n"
        "    v\n"
        "g(y) => f(y)\n"
        "a = g(1)\n"
        "b = g(1.5)\n"
        "c = f(2)\n"
        "x = a + b + c > 0\n"),
    "a read in str.tostring's format and array.covariance's biased in a function a wrapper calls": (
        "f(v) =>\n"
        "    s = str.tostring(close > open, session.ispremarket[1] ? \"a\" : \"b\")\n"
        "    aa = array.new<float>(3, 1.0)\n"
        "    cv = aa.covariance(aa, session.ismarket[1])\n"
        "    v\n"
        "g(y) => f(y)\n"
        "a = g(1)\n"
        "b = g(1.5)\n"
        "c = f(2)\n"
        "x = a + b + c > 0\n"),
    "a read in color.from_gradient in a function with a request.security a wrapper calls": (
        "h(tf, v) =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    request.security(syminfo.tickerid, tf, close) + v\n"
        "g(y) => h(\"60\", y)\n"
        "a = g(1)\n"
        "b = g(1.5)\n"
        "c = h(\"240\", 2)\n"
        "x = a + b + c > 0\n"),
    # Every function of a chain calls the next twice: a clone per call site
    # would be 2**16 variants; the reads are left out, so none is made.
    "a read in color.from_gradient in each function of a chain calling the next twice": (
        "".join(
            f"f{k}(v) =>\n"
            "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
            + ("    v * 2\n" if k == 14 else f"    f{k + 1}(v) + f{k + 1}(v + 1)\n")
            for k in range(14, -1, -1))
        + "x = f0(close) > f0(open)\n"),
    "a read in color.from_gradient in a function a default argument calls": (
        "h() =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        "    close > open\n"
        "f(float y, bool ok = h()) => ok ? y : 0.0\n"
        "a = f(close)\n"
        "b = f(open)\n"
        "x = a > 0 and b > 0\n"),
}
KEPT = {
    "a script name spelled like a generated history member": (
        "_series_arg_1 = close > open\n_hist_call_1 = 2.0\n"
        "x = _series_arg_1 and _hist_call_1 > 1\n"),
}


@pytest.mark.needs_reference_engine
@pytest.mark.parametrize("place", STILL_COMPILE)
def test_reads_the_codegen_drops_refuse_nothing(place: str, tmp_path: Path) -> None:
    """A session read the codegen never emits (in a skipped call, a dropped
    strategy parameter, a drawing's style argument or an argument it renders
    and leaves out) refuses nothing, even in a method or a function a
    request.security expression calls: the script transpiles and compiles, as
    it did with the legacy codegen, whose C++ is built against the reference
    engine (``reference_engine``), except in one default argument case.
    Its C++ may carry a Series for the read that nothing reads."""
    legacy = reference_codegen(LEGACY)
    assert legacy is not None, f"NOT COMPARED: the legacy codegen ({LEGACY}) is unavailable"
    pine = tmp_path / "strategy.pine"
    pine.write_text('//@version=6\nstrategy("session history", overlay=true)\n'
                    + STILL_COMPILE[place]
                    + 'if x\n    strategy.entry("L", strategy.long)\n', encoding="utf-8")
    now, before = transpile_json(pine), transpile_json(pine, legacy)
    assert now["ok"] and before["ok"], (now["diagnostics"], before["diagnostics"])
    work = tmp_path / "legacy"
    work.mkdir()
    engine = reference_engine()
    if place == "a read in color.from_gradient in a function a default argument calls":
        # The legacy codegen did not pass the function's default argument.
        with pytest.raises(RuntimeError, match=r"no matching function for call to .*f\(double&\)"):
            build_strategy_library(before["cpp"], work, reference_host=engine)
    else:
        build_strategy_library(before["cpp"], work, reference_host=engine)
    compile_cpp(now["cpp"], label=place)


def test_only_functions_whose_reads_the_cpp_holds_are_cloned(tmp_path: Path) -> None:
    """Needs no engine: a function whose read reaches the C++ is emitted once
    per call site; a chain of functions whose reads are all left out keeps
    one body each, however often it is called (no 2**16 variants)."""
    chain = "".join(
        f"f{k}(v) =>\n"
        "    c = color.from_gradient(session.ismarket[1] ? 1.0 : 0.0, 0, 1, color.red, color.green)\n"
        + ("    v * 2\n" if k == 14 else f"    f{k + 1}(v) + f{k + 1}(v + 1)\n")
        for k in range(14, -1, -1))
    cpp = _transpiled(tmp_path, chain + "post1() => session.ispostmarket[1]\n"
                                "a = post1()\nb = bar_index % 2 == 0 ? post1() : false\n"
                                'if a or b or f0(close) > f0(open)\n    strategy.entry("L", strategy.long)\n')["cpp"]
    assert re.search(r"\bpost1_cs0\b", cpp) and re.search(r"\bpost1_cs1\b", cpp)
    assert not re.search(r"\bf\d+_cs\d+\b", cpp)
    compile_cpp(cpp, label="only emitted reads cloned")


def test_a_read_reached_through_a_callers_clone_gets_clones_too(tmp_path: Path) -> None:
    """Needs no engine: cloning a function for its read clones its callers per
    call site, which can make a caller's own read reach the C++ (``x`` becomes
    a float in one clone, so ``str.tostring`` keeps the format that holds the
    read); that caller is then cloned for its read as well, not refused."""
    cpp = _transpiled(tmp_path, "g() => session.ismarket[1]\n"
                                "f(x) =>\n"
                                '    s = str.tostring(x, session.ispremarket[1] ? "#" : "#.#")\n'
                                '    g() and s != ""\n'
                                "a = f(true)\nb = f(1.5)\n"
                                'if a or b\n    strategy.entry("L", strategy.long)\n')["cpp"]
    assert "_refused_session_read" not in cpp
    # Each call site's clone pushes its own Series; the float one reads it.
    bodies = dict(re.findall(r"\n\s+\w+ (f_cs\d+)\([^)]*\) \{\n(.*?)\n    \}", cpp, re.S))
    pushed = {name: re.findall(r"(_session_call_\d+)\.push\(", body) for name, body in bodies.items()}
    assert sorted(bodies) == ["f_cs0", "f_cs1"], sorted(bodies)
    assert all(len(series) == 1 for series in pushed.values()), pushed
    assert pushed["f_cs0"] != pushed["f_cs1"]
    assert f"{pushed['f_cs1'][0]}[" in bodies["f_cs1"]
    compile_cpp(cpp, label="a read reached through a caller's clone")


@pytest.mark.parametrize("place", KEPT)
def test_scripts_without_a_read_keep_their_cpp(place: str, tmp_path: Path) -> None:
    """A script with no session.<flag>[k] keeps the accepted scaffold's C++, even
    with a name spelled like a generated history member, after its name escape."""
    reference = reference_codegen(CPP_IDENTITY_REFERENCE)
    if reference is None:
        pytest.fail(f"required C++ identity reference {CPP_IDENTITY_REFERENCE} unavailable; "
                    "restore git history")
    pine = tmp_path / "strategy.pine"
    # Keep the probe's explicit sizing so the comparison covers session-read
    # noninterference with fixed strategy settings.
    pine.write_text('//@version=6\nstrategy("session history", overlay=true, '
                    'initial_capital=1000000, default_qty_type=strategy.fixed, '
                    'default_qty_value=1)\n' + KEPT[place]
                    + 'if x\n    strategy.entry("L", strategy.long)\n', encoding="utf-8")
    now, before = transpile_json(pine), transpile_json(pine, reference)
    assert now["ok"] and before["ok"], (now["diagnostics"], before["diagnostics"])
    cpp = without_ordered_na_predicate(legacy_tickerid_cpp(now["cpp"]))
    generator = _codegen_for(KEPT[place])
    for name in ("_series_arg_1", "_hist_call_1"):
        cpp = cpp.replace(generator._safe_name(name), name)
    assert without_trade_history_policy(cpp) == without_trade_history_policy(
        before["cpp"]
    )
    compile_cpp(now["cpp"], label=place)


def _codegen_for(body: str):
    from pineforge_codegen import _parse_bounded
    from pineforge_codegen.analyzer import Analyzer
    from pineforge_codegen.codegen import CodeGen

    ast, pragmas, budget = _parse_bounded(
        '//@version=6\nstrategy("session history", overlay=true)\n' + body, "<input>")
    ctx = Analyzer(ast, budget=budget).analyze()
    ctx.pf_trace_pragmas = pragmas
    return CodeGen(ctx, budget=budget)


def test_a_refused_read_never_takes_a_script_name() -> None:
    """Needs no engine: a read refused where it renders stands in as a name
    no script identifier spells, from the codegen's construction on (a
    request.security timeframe renders there, before the prescans): a script
    name in the C++ is never taken for a refused read it holds."""
    gen = _codegen_for("_refused_session_read_1 = close > open\n"
                       'if _refused_session_read_1\n    strategy.entry("L", strategy.long)\n')
    read = Subscript(object=MemberAccess(object=Identifier(name="session"), member="ismarket"),
                     index=NumberLiteral(value=1))
    assert gen._refused_session_read(read, read, "refused") != "_refused_session_read_1"


def test_a_refused_read_keeps_its_node() -> None:
    """Needs no engine: the refused reads are keyed by node id, so each is
    kept alive while the codegen runs, also one reported at its index (a
    synthetic read, which has no location); a read freed during lowering
    would hand its id, and its refusal, to the next node."""
    gen = _codegen_for('if close > open\n    strategy.entry("L", strategy.long)\n')
    read = Subscript(object=MemberAccess(object=Identifier(name="session"), member="ismarket"),
                     index=NumberLiteral(value=1))
    alive = weakref.ref(read)
    gen._refused_session_read(read, read.index, "refused")
    del read
    gc.collect()
    assert alive() is not None


def test_a_trace_can_read_a_flag_at_an_offset(tmp_path: Path) -> None:
    """Needs no engine: a ``@pf-trace`` that is the only reader of a flag's
    history gets the flag's Series too."""
    cpp = _transpiled(tmp_path, 'if close > open\n    strategy.entry("L", strategy.long)\n'
                                "// @pf-trace m1=session.ismarket[1]\n")["cpp"]
    assert cpp.count("Series<bool> _pf_session_hist_ismarket") == 1
    compile_cpp(cpp, label="trace-only session history")


def test_every_flag_and_place_compiles(tmp_path: Path) -> None:
    """Every flag at every offset shape, at the top level, in a function
    called from two call sites and in a payload: the TU compiles (it did
    not)."""
    reads = "\n".join(
        f"top_{flag} = session.{flag}[1] or session.{flag}[0] or session.{flag}[bar_index % 3]\n"
        f"fn_{flag}() => session.{flag}[2]\n"
        f"call_{flag} = fn_{flag}()\n"
        f"call2_{flag} = bar_index % 2 == 0 ? fn_{flag}() : false\n"
        f'sec_{flag} = request.security(syminfo.tickerid, "60", session.{flag}[1])'
        for flag in FLAGS)
    uses = " or ".join(f"top_{f} or call_{f} or call2_{f} or sec_{f}" for f in FLAGS)
    result = _transpiled(tmp_path, reads + f"\nif {uses}\n    strategy.entry(\"L\", strategy.long)\n")
    compile_cpp(result["cpp"], label="session history everywhere")
