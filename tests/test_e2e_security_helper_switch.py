"""A ``switch``-valued local in a ``request.security`` helper.

``ma = switch maType`` in a helper the payload calls rendered as
``/* unknown */`` in the evaluator, which did not compile
(michaellitton16-money-mike-macd-rsi-watchlist-mtf-strategy, the one
population script with the shape). It now lowers to the ternary chain of its
arms: the requested bar computes the arm the selector takes, and no other.
TradingView's tape of ``xa_switch_helper`` (``fixtures/xsym_tv``) spells the
60-minute RSI and its SMA on every close; under the override ``MA = EMA`` the
probe trades like its literal twin, also where the arm has a line of its own
for the average.
"""

from __future__ import annotations

from pathlib import Path

from pineforge_codegen import transpile
from tests._e2e import Build, skip_unless_e2e_env
from tests._security_tapes import engine_exits, mismatches, replay, source, tape_exits


XSYM_TV = Path(__file__).parent / "fixtures" / "xsym_tv"
EMA_TWIN = source("xa_switch_helper", XSYM_TV).replace(
    '''    ma = switch maType
        "SMA" => ta.sma(r, 5)
        "EMA" => ta.ema(r, 5)
        => ta.wma(r, 5)
''', '''    ma = ta.ema(r, 5)
''')


def test_switch_local_in_helper_replays_tradingview_tape(tmp_path_factory):
    probe = source("xa_switch_helper", XSYM_TV)
    assert "/* unknown */" not in transpile(probe)
    two_lines = probe.replace(
        '"EMA" => ta.ema(r, 5)', '"EMA" =>\n            e = ta.ema(r, 5)\n            e')
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("security_switch_replay")
    exits = replay(engine, base, {
        "probe": Build(probe), "two_lines": Build(two_lines), "ema": Build(EMA_TWIN)})
    tape = tape_exits("xa_switch_helper", XSYM_TV)
    assert len(tape) == 265
    for name in ("probe", "two_lines"):
        missed = mismatches(tape, exits[name])
        assert not missed, "\n".join([name, *missed[:10]])
        overridden = engine_exits(engine, base / name, base / "tape_chart.csv", {"MA": "EMA"})
        assert overridden == exits["ema"], name
