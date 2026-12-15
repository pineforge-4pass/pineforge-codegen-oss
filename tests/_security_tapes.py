"""Replays of the ``request.security`` helper TradingView tapes (``fixtures/security2_tv``).

Each probe closes its position with a comment spelling the values it read on
that bar, so a tape's exit Signals are TradingView's values. A replay runs
the probe end to end (``tests/_e2e.py``: the glue's ``transpile_json``, the
built runtime, the engine's runner) on the corpus BINANCE:ETHUSDT.P 15m feed
cut to the tapes' range, starting on the tapes' first chart bar, and pairs
every tape exit with the engine trade exiting at the same instant.
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from tests._e2e import Build, closed_trades, derive_chart_feed, execute_all, ok
from tests._private_fixtures import private_fixture


FIXTURES = Path(__file__).parent / "fixtures" / "security2_tv"
# Some probes share a directory with public tapes. Select by probe, not
# by file existence, so a missing public export still fails the test.
_PRIVATE_PROBES = {
    "alias_len_tv": {"cgt_alias_len", "cgt_alias_len_b6"},
    "cgint6_tv": {"cgint6_compositions", "cgint6_var_source"},
    "security2_tv": {
        "sec2_hist_index", "sec2_mixed_tuple", "sec2_payload_udf", "sec2_ta_len_choice",
        "sec2_tuple_assign", "sec2_tuple_string", "sec2_var_ctx",
    },
    "security_ltf_tv": {"w9sec_ltf_computed_tf"},
    "security_sources_tv": {"w9sec_derived_hist", "w9sec_hlcc4_hist", "w9sec_src_payload"},
    "silent2_tv": {
        "cgs2_array_index_loop", "cgs2_nested_helper_payload", "cgs2_scalar_method_global",
        "cgs2_ta_tuple_helper", "cgs2_tostring_tuple_payload", "cgs2_untyped_params",
    },
    "silent_tv": {
        "cgs_block_var_init", "cgs_sec_var_len", "cgs_series_var_init", "cgs_series_var_init_len5",
    },
    "tail_a_tv": {"taila_nested_bucket", "taila_nested_bucket_hull_lag"},
    "xsym_a2_tv": {
        "xa2_price_later", "xa2_prologue_order", "xa2_single_context", "xa2_source_param",
        "xa2_source_param_low", "xa2_source_payload", "xa2_source_payload_high", "xa2_var_selection",
    },
    "xsym_lib_tv": {"xc_decl_return"},
    "xsym_tv": {
        "xa_import_ta", "xa_nested_tf", "xa_nested_tf_only", "xa_payload_bare",
        "xa_payload_param", "xa_switch_helper",
    },
}
TAPE_TZ = ZoneInfo("Asia/Taipei")  # the exporting account's chart timezone
# The tapes' first chart bar (TradingView's requested and returned range
# starts at 2025-04-01 00:00 UTC) and an end past their last exit.
START_MS = 1743465600000
END_MS = 1744092000000


def source(name: str, fixtures: Path = FIXTURES) -> str:
    return (fixtures / f"{name}.pine").read_text(encoding="utf-8")


def tape_exits(name: str, fixtures: Path = FIXTURES,
               tape: str | None = None) -> dict[int, str]:
    """Exit instant (UTC ms) -> Signal of every trade on a probe's tape:
    ``<name>_tv_trades.csv``, or the file ``tape`` of a probe that was
    recorded again on another week."""
    filename = tape or f"{name}_tv_trades.csv"
    path = fixtures / filename
    if name in _PRIVATE_PROBES.get(fixtures.name, ()):
        path = private_fixture(f"{fixtures.name}/{filename}")
    with path.open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    return {
        int(dt.datetime.strptime(row["Date and time"], "%Y-%m-%d %H:%M")
            .replace(tzinfo=TAPE_TZ).timestamp() * 1000): row["Signal"]
        for row in rows if row["Type"].startswith("Exit")
    }


def tape_feed(engine: Path, base: Path, start_ms: int = START_MS,
              end_ms: int = END_MS) -> Path:
    """The corpus 15m chart feed over ``[start_ms, end_ms)``: the tapes' range,
    unless a probe names its own."""
    full = derive_chart_feed(engine, base / "full_chart.csv")
    feed = base / "tape_chart.csv"
    with full.open() as inp, feed.open("w") as out:
        out.write(next(inp))
        for line in inp:
            if start_ms <= int(line.split(",", 1)[0]) < end_ms:
                out.write(line)
    return feed


def replay(engine: Path, base: Path, builds: dict[str, Build],
           params: dict[str, dict] | None = None,
           feed: Path | None = None) -> dict[str, dict[int, str]]:
    """Run each build on the tape feed, or on ``feed`` when a probe cut its
    own: its exit comments by exit instant, under ``params[key]`` (input
    overrides by title) when given."""
    if feed is None:
        feed = tape_feed(engine, base)
    runs = execute_all(engine, feed, base, builds)
    exits: dict[str, dict[int, str]] = {}
    for key in builds:
        ok(runs, key)
        trades = closed_trades(engine, base / key, feed, (params or {}).get(key))
        exits[key] = {t["exit_time"]: t["exit_comment"] for t in trades}
    return exits


def mismatches(tape: dict[int, str], engine: dict[int, str]) -> list[str]:
    """Tape exits whose Signal the engine does not reproduce at that instant."""
    return [
        f"{dt.datetime.fromtimestamp(ms / 1000, TAPE_TZ):%m-%d %H:%M} "
        f"tv {signal!r} engine {engine.get(ms)!r}"
        for ms, signal in sorted(tape.items()) if engine.get(ms) != signal
    ]
