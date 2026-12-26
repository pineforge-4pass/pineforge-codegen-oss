"""EMA warmup no longer needs a note, but older diagnostics still have a code."""

import pytest

from pineforge_codegen import diagnostics_catalog, transpile_full


@pytest.mark.parametrize("body", [
    pytest.param("x = ta.ema(close, 3)", id="chart"),
    pytest.param("[m, s, h] = ta.macd(close, 12, 26, 9)\nx = ta.tsi(close, 13, 25)",
                 id="macd-and-tsi"),
    pytest.param("smooth(src) => ta.ema(src, 3)\nx = smooth(close)", id="function"),
    pytest.param('x = request.security(syminfo.tickerid, "60", ta.ema(close, 3))',
                 id="request"),
    pytest.param("x = ta.rsi(close, 14)", id="rsi"),
])
def test_no_ema_warmup_note(body: str) -> None:
    source = f'//@version=6\nstrategy("Warmup")\n{body}\n'
    diagnostics = transpile_full(source)["diagnostics"]
    assert "PF-W1505" not in [d.code for d in diagnostics]


def test_catalog_keeps_the_ema_note_for_older_diagnostics() -> None:
    # The code became a note in 1.5.0 and keeps that severity after retirement.
    assert diagnostics_catalog()["codes"]["PF-W1505"]["severity"] == "note"
