"""Samples, window sizes and timeframes passed to the runtime."""

import re

import pytest

from pineforge_codegen import transpile


_HEADER = '//@version=6\nstrategy("Samples")\n'
_TRADE = 'if not na(sample)\n    strategy.entry("L", strategy.long)\n'


@pytest.mark.parametrize("name, kind, settings, fields", [
    # Three samples occupy bars 0, 1 and 2. The channel's first field is its mean.
    ("ema", "pineforge::source::PineEma", "3", ("close",)),
    ("rma", "pineforge::source::PineFixedRma", "3", ("close",)),
    ("kc", "_PFKC", "3, 1.5, true", ("close", "high", "low", "close")),
    # One initial price + three changes + (2 - 1) further changes = five bars.
    ("tsi", "pineforge::source::PineTsi", "2, 3", ("close",)),
])
@pytest.mark.parametrize("symbol, foreign_feeds", [
    (None, 0),
    ('"SYNTH:ONE"', 1),
    ("close > open ? syminfo.tickerid : syminfo.ticker", 0),
], ids=["chart", "fixed-symbol", "series-chart-symbol"])
def test_average_receives_its_window_and_each_bar(name, kind, settings, fields, symbol, foreign_feeds):
    call = f"ta.{name}(close, {settings})"
    target = "[sample, _, _]" if name == "kc" else "sample"
    if symbol is not None:
        call = f'request.security({symbol}, "60", {call})'
    cpp = transpile(_HEADER + f"{target} = {call}\n" + _TRADE)
    actual = [line.strip() for line in cpp.splitlines()
              if f"_ta_{name}_" in line or "register_security_eval(" in line
              or "no data is pinned" in line or "sample =" in line]
    prefix = r"_sec\d+_" if symbol is not None else ""
    members = re.findall(rf"{kind} ({prefix}_ta_{name}_\w+);", cpp)
    assert len(members) == 1, (
        f"expected one {kind} history for {symbol or 'chart'}, actual {members}: {actual}"
    )
    bar = "bar" if symbol is not None else "current_bar_"
    args = ", ".join(f"{bar}.{field}" for field in fields)
    for member in members:
        clock = "history_advances_new_bar()"
        if symbol is not None:
            slot = member.removeprefix("_sec").split("_", 1)[0]
            clock = f"security_series_slot_is_new({slot})"
        expected = f"{member}({settings})"
        assert expected in cpp, f"expected {expected}, actual {actual}"
        update = f"{clock} ? {member}.compute({args}) : {member}.recompute({args})"
        assert update in cpp, f"expected {update}, actual {actual}"
        if foreign_feeds:
            # The requested mean starts with the first complete window.
            scope = "_PFForeignEmaSeeding _pf_ema_seeding;"
            evaluator = cpp.partition(f"void _eval_security_{slot}(")[2].partition("\n    }")[0]
            before, found, _ = evaluator.partition(update)
            assert found and scope in before, (
                f"expected {scope} before {update}, actual {evaluator}"
            )
    if name == "kc":
        assert re.search(r"\bsample = \w+\.middle;", cpp), f"expected middle, actual {actual}"


@pytest.mark.parametrize("minutes", [
    "1440",  # 24 * 60 minutes.
    "1500",  # 25 * 60 minutes; the runtime needs the original invalid value.
])
def test_security_registers_the_authored_minutes_and_chart_timeframe(minutes):
    cpp = transpile(_HEADER +
                    f'sample = request.security(syminfo.tickerid, "{minutes}", close)\n'
                    + _TRADE)
    expected = f'register_security_eval(0, "{minutes}", input_tf_, false, false);'
    actual = [line.strip() for line in cpp.splitlines() if line.strip().startswith("register_security")]
    assert actual == [expected], f"expected {expected}, actual {actual}"
