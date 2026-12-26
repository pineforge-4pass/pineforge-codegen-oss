"""``syminfo.timezone`` spells a UTC exchange zone "Etc/UTC".

In ``fixtures/tail_e_tv/te_syminfo_timezone.pine``, TradingView evaluates
``syminfo.timezone == "Etc/UTC"`` as true and ``syminfo.timezone == "UTC"``
as false. Only the string exposed to Pine needs this spelling. The engine
uses its own zone name for time calculations. Other zones keep their names.
"""

from __future__ import annotations

from pineforge_codegen import transpile
from tests._e2e import skip_unless_e2e_env
from tests._made_chart import LOT
from tests._tail_e_tapes import (
    BAR_MS, DAY_MS, START_MS, build, engine_rows, feed, mismatches, source, tape_rows,
)

NAME = "te_syminfo_timezone"
ETH = {"tickerid": "BINANCE:ETHUSDT.P", "ticker": "ETHUSDT.P"}


def test_the_pine_read_spells_utc_as_etc_utc():
    spelled = ('(syminfo_.timezone.empty() || syminfo_.timezone == "UTC"'
               ' ? std::string("Etc/UTC") : syminfo_.timezone)')
    assert spelled in transpile(source(NAME))
    # A tz-less calendar read keeps handing the engine its own zone name.
    tzless = transpile('//@version=6\nstrategy("z")\nh = hour(time)\n'
                       'if h == 3\n    strategy.entry("L", strategy.long)\n')
    assert spelled not in tzless and "syminfo_.timezone" in tzless


def test_the_timezone_tape_replays(tmp_path):
    engine = skip_unless_e2e_env()
    tape = tape_rows(f"{NAME}_eth15")
    assert len(tape) == 82
    # Entries carry their id ("L"); closes spell the facts.
    tape = tape.only(lambda key, signal: key[0] == "X")
    chart = feed(engine, tmp_path, START_MS + DAY_MS + BAR_MS)
    workdir = build(tmp_path, NAME, source(NAME))
    for zone in (None, "UTC", "Etc/UTC"):
        kwargs = {"syminfo_strings": ETH}
        if zone is not None:
            kwargs["syminfo_timezone"] = zone
        rows, _ = engine_rows(engine, workdir, chart, **kwargs)
        missed = mismatches(tape, rows)
        assert not missed, f"zone {zone!r}: {len(missed)} of {len(tape)} rows differ:\n" \
            + "\n".join(missed[:5])


def test_another_zone_reads_as_it_is(tmp_path):
    engine = skip_unless_e2e_env()
    chart = feed(engine, tmp_path, START_MS + DAY_MS + BAR_MS)
    workdir = build(tmp_path, NAME, source(NAME))
    rows, _ = engine_rows(engine, workdir, chart, syminfo_strings=ETH,
                          syminfo_timezone="America/New_York", syminfo_metadata={"qty_step": LOT})
    zones = {value.split("|")[0] for value in rows.values() if value and "|" in value}
    assert zones == {"America/New_York"}
    assert all(value.split("|")[6:8] == ["-", "-"] for value in rows.values()
               if value and "|" in value)
