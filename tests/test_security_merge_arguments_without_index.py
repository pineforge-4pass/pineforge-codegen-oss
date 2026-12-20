"""Fixed request merge arguments work without series timeframe expansion."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import CodeGen


HEADER = '//@version=6\nstrategy("Selected timeframe", currency = currency.NONE)\n'


@pytest.mark.parametrize("merge", [
    "",
    ", gaps = barmerge.gaps_off",
    ", lookahead = barmerge.lookahead_on",
], ids=["omitted", "gaps-off", "lookahead-on"])
def test_merge_arguments_without_timeframe_expansion(merge, monkeypatch):
    pine = (HEADER
            + f'got_v = request.security(syminfo.tickerid, "60", close{merge})\n'
            + 'if got_v > close\n    strategy.entry("Long", strategy.long)\n')
    expected = transpile(pine)
    monkeypatch.setattr(CodeGen, "_expand_security_series_timeframes", lambda self: None)
    assert transpile(pine) == expected
