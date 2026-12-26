"""Colors read back as TradingView reads them, replayed end to end.

TradingView stores a color's transparency ``t`` as the alpha byte nearest
``255 * (100 - t) / 100`` and reads ``color.t`` back as
``100 - a * 100 / 255`` rounded, so a whole transparency reads back as itself
and a fractional one goes through the byte: ``color.new(c, 10.5)`` reads 11
and ``color.new(c, 20.5)`` 20. The engine's ``color.hpp`` computes both from
a double transparency since the time/color handling changed, and the transpiler hands
it the transparency unrounded (``helpers.color_alpha_cast``); it used to
truncate one to an int, so ``color.new(c, 10.5)`` read 10.

The ``color-v6-eth15`` fixture (``fixtures/color_tv``) spells what a
synthetic probe read in every exit comment on
BINANCE:ETHUSDT.P 15: the r,g,b,t of the seventeen named constants and
``color.t`` of ``color.new`` / ``color.rgb`` over whole and half
transparencies. The probe keys its readings on ``bar_index`` alone, so it
replays on flat bars stamped at the chart's bars. Every comment follows from
the constants of TradingView's manual and from the rule above, and one test
works it out. Where the tape is at hand, every trade also carries the tape's
entry id and exit comment at the tape's times.

PineForge transpiles Pine v6 scripts only: the ``//@version=5`` twin
``color-v5-eth15`` is refused, so v5's color reads reach the transpiler
only as a v5 library's code, whose ``color.red``, ``color.teal`` and
``color.yellow`` are v5's (#FF5252, #00897B, #FFEB3B: ``library_v5``) and
every other constant the engine's, which v5 and v6 share. The twin's global
code calls the synthetic v5 library for its color reads
(``fixtures/library_scripts/color_v5_import.pine``) and replays the v5
fixture the same way.
"""

from __future__ import annotations

import collections
import concurrent.futures
import csv
import datetime as dt
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

import pytest

from tests._e2e import build_strategy_library, closed_trades, transpile_json
from tests._made_chart import BAR_MS, START_MS, bar_of, engine_or_skip
from tests._pine_libraries import Layout
from tests._private_fixtures import fixture_path
from tests._tape_trades import tape_trades
from tests.test_e2e_made_chart import from_its_byte
from tests.test_input_color_manifest import V6_REFERENCE


FIXTURES = Path(__file__).parent / "fixtures" / "color_tv"
# tape -> (the script replayed for it, the library it imports)
SOURCES = {
    "color-v6-eth15": (FIXTURES / "color-v6-eth15" / "strategy.pine", None),
    "color-v5-eth15": (Path(__file__).parent / "fixtures" / "library_scripts"
                       / "color_v5_import.pine", "pftest/ColorV5/1"),
}
TAPES = tuple(SOURCES)
# Three days of 15-minute bars, and one more that fills the last orders.
CHART_BARS = 3 * 96 + 1
# The three constants that Pine v5 had otherwise (TradingView's v5 manual).
V5_CONSTANTS = {"red": 0xFFFF5252, "teal": 0xFF00897B, "yellow": 0xFFFFEB3B}


def _utc_ms(stamp: str) -> int:
    """A fixture timestamp recorded in UTC+8, converted to UTC ms."""
    local = dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    return int((local - dt.timedelta(hours=8)).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def _tape_file(slug: str, name: str = "tv_trades.csv") -> Path:
    return fixture_path(FIXTURES / slug / name)


def read_tape(slug: str) -> list[tuple[int, int, str, str]]:
    """(entry time, exit time, entry id, exit comment) of every closed trade,
    in trade order; times in UTC ms."""
    trades: dict[int, dict[str, dict]] = {}
    with _tape_file(slug).open(encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            trades.setdefault(int(row["Trade number"]), {})[row["Type"].split()[0]] = row
    return [(_utc_ms(t["Entry"]["Date and time"]), _utc_ms(t["Exit"]["Date and time"]),
             t["Entry"]["Signal"], t["Exit"]["Signal"]) for _, t in sorted(trades.items())]


def _by_bar(closes: Iterable[tuple[int, str, str]]) -> dict[int, dict[str, str]]:
    """The four comments of each bar that places closes, by the entry's id. A
    close is ``(fill time, entry id, comment)``; the next bar fills it."""
    said: dict[int, dict[str, str]] = {}
    for filled, entry_id, comment in closes:
        said.setdefault(bar_of(filled) - 1, {})[entry_id] = comment
    return said


def _rule(slug: str) -> dict[int, dict[str, str]]:
    """What every odd bar says: the transparencies ``k`` and ``k + 0.5`` out of
    their byte, and the seventeen constants as the manual has them."""
    constants = dict(V6_REFERENCE) | (V5_CONSTANTS if slug == "color-v5-eth15" else {})

    def spelled(names: str) -> str:
        return "|".join(
            ",".join(str((constants[name] >> shift) & 0xFF) for shift in (16, 8, 0)) + ",0"
            for name in names.split())

    said = {}
    for bar in range(1, CHART_BARS - 1, 2):
        k = bar // 2 % 101
        whole, half = from_its_byte(k), from_its_byte(k + 0.5)
        said[bar] = {
            "A": f"t{k}:{whole},{half},{whole},{whole},{whole}",
            "B": "n0 " + spelled("aqua black blue fuchsia gray green"),
            "C": "n1 " + spelled("lime maroon navy olive orange purple"),
            "D": "n2 " + spelled("red silver teal white yellow"),
        }
    return said


def _replay(engine: Path, work: Path, slug: str) -> list[dict]:
    source, library = SOURCES[slug]
    work.mkdir(parents=True)
    pine = work / "strategy.pine"
    pine.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    env = (None if library is None else
           Layout(work / "env").pin_all(slug, pine.read_text(encoding="utf-8"), library))
    transpiled = transpile_json(pine, extra_env=env)
    assert transpiled["ok"], transpiled["diagnostics"]
    build_strategy_library(transpiled["cpp"], work)
    feed = work / "chart.csv"
    feed.write_text("timestamp,open,high,low,close,volume\n" + "".join(
        f"{START_MS + bar * BAR_MS},100,101,99,100.5,1\n" for bar in range(CHART_BARS)))
    return closed_trades(engine, work, feed)


@pytest.fixture(scope="module")
def replays(tmp_path_factory) -> dict[str, list[dict]]:
    """Each tape's script, transpiled by this checkout and run on its chart's bars."""
    engine = engine_or_skip()  # the bars are made, so no price file is needed
    base = tmp_path_factory.mktemp("color_tapes")
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(TAPES)) as pool:
        futures = {slug: pool.submit(_replay, engine, base / slug, slug) for slug in TAPES}
        return {slug: future.result() for slug, future in futures.items()}


def test_tapes_are_the_recorded_exports() -> None:
    """Every fixture is its export byte for byte, and TradingView read what the
    rule gives: a half transparency through the alpha byte, and the same in v5
    and v6 but for color.red, color.teal and color.yellow."""
    for slug in TAPES:
        metrics = json.loads(_tape_file(slug, "metrics.json").read_text())
        tape_bytes = _tape_file(slug).read_bytes()
        pine_bytes = (FIXTURES / slug / "strategy.pine").read_bytes()
        assert hashlib.sha256(tape_bytes).hexdigest() == metrics["tvTradesCsvHash"], slug
        assert hashlib.sha256(pine_bytes).hexdigest() == metrics["sourceArtifactHash"], slug
        assert metrics["wsProvenance"]["rangeProof"] == "covered", slug
        tape = read_tape(slug)
        assert len(tape) == metrics["trades"], slug
        assert _by_bar(close[1:] for close in tape) == _rule(slug), slug


@pytest.mark.parametrize("slug", TAPES)
def test_every_exit_says_what_the_rule_gives(slug: str, replays) -> None:
    assert _by_bar((t["exit_time"], t["entry_id"], t["exit_comment"])
                   for t in replays[slug] if not t.get("open_at_end")) == _rule(slug)


@pytest.mark.parametrize("slug", TAPES)
def test_every_exit_reads_like_the_tape(slug: str, replays) -> None:
    tape = read_tape(slug)
    engine = [(t["entry_time"], t["exit_time"], t["entry_id"], t["exit_comment"])
              for t in replays[slug]]
    missing = collections.Counter(tape) - collections.Counter(engine)
    extra = collections.Counter(engine) - collections.Counter(tape)
    assert not missing and not extra, (
        f"[{slug}] {sum(missing.values())} of {len(tape)} tape trades differ; "
        f"tape {sorted(missing)[:3]}, engine {sorted(extra)[:3]}")
    # The replay's bars are made up, so its prices are not TradingView's and
    # are not compared; the sizes are.
    assert ({t["qty"] for t in replays[slug]}
            == {t["qty"] for t in tape_trades(_tape_file(slug))})
    print(f"colors {slug}: {len(tape)} exit comments == TradingView's")


def test_the_v5_twin_itself_is_refused() -> None:
    """Needs no engine: a //@version=5 strategy is refused before any
    lowering, so no v5 script's colors reach the C++."""
    result = transpile_json(FIXTURES / "color-v5-eth15" / "strategy.pine")
    assert not result["ok"]
    (message,) = [d["message"] for d in result["diagnostics"]]
    # TradingView's "To Pine Script version 6", Introduction: the v5 menu command.
    assert message == (
        "PineForge supports Pine Script v6 only (found //@version=5). — "
        "Open the script in TradingView's Pine Editor. "
        'In the "Manage script" menu (three dots), choose "Convert code to v6".'
    )


def test_a_fractional_transparency_reaches_color_hpp_unrounded(tmp_path: Path) -> None:
    """Needs no engine: a transparency that is not an integer literal from 0
    to 100 reaches ``new_color`` as a double, an na one as 100; such a literal
    keeps its historic ``(int)`` spelling, which leaves it as it is."""
    pine = tmp_path / "strategy.pine"
    pine.write_text('//@version=6\nstrategy("alpha")\n'
                    "t = input.float(10.5)\n"
                    "a = color.t(color.new(color.red, t)) + color.t(color.new(color.red, 50))\n"
                    "b = color.t(color.rgb(1, 2, 3, t * 2)) + color.t(color.new(color.red, na))\n"
                    "c = color.t(color.new(color.red, 150))\n"
                    'if a + b + c > 0\n    strategy.entry("L", strategy.long)\n', encoding="utf-8")
    result = transpile_json(pine)
    assert result["ok"], result["diagnostics"]
    cpp = result["cpp"]
    assert cpp.count("is_na(_pf_color_v) ? 100 : (double)_pf_color_v") == 4
    assert cpp.count("is_na(_pf_color_v) ? 100 : (int)_pf_color_v") == 1
