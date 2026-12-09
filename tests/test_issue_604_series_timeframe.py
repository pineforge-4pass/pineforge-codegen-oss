"""Regression coverage for correlated series timeframes."""

from __future__ import annotations

import re

from pineforge_codegen import transpile


PRELUDE = '//@version=6\nstrategy("t")\n'


def _registered_timeframes(source: str) -> list[str]:
    cpp = transpile(source)
    return [
        match.group(1)
        for match in (
            re.search(r"register_security_eval\(\d+, \"([^\"]+)\"", line)
            for line in cpp.splitlines()
            if "register_security_eval(" in line
        )
        if match is not None
    ]


def test_two_ternary_timeframe_registers_only_reachable_periods():
    source = (
        PRELUDE
        + "c = bar_index\n"
        + 'tf_opn = str.tostring(c % 2 == 0 ? 1 : 240) + '
        + '(c % 2 == 0 ? "D" : "")\n'
        + "a = request.security(syminfo.tickerid, tf_opn, bar_index)\n"
        + "b = request.security(syminfo.tickerid, tf_opn, ta.cum(1.0))\n"
        + "plot(a + b)\n"
    )
    # The unchanged tree also registers "1" and "240D" from cross-paired arms.
    assert sorted(_registered_timeframes(source)) == ["1D", "1D", "240", "240"]


def test_one_ternary_timeframe_keeps_both_arms():
    source = (
        PRELUDE
        + "c = bar_index\n"
        + 'tf_opn = c % 2 == 0 ? "1D" : "240"\n'
        + "value = request.security(syminfo.tickerid, tf_opn, close)\n"
        + "plot(value)\n"
    )
    # The unchanged tree registers both arms of this single choice.
    assert sorted(_registered_timeframes(source)) == ["1D", "240"]


def test_plain_timeframe_keeps_one_registration():
    source = (
        PRELUDE
        + 'value = request.security(syminfo.tickerid, "240", close)\n'
        + "plot(value)\n"
    )
    # The unchanged tree registers a plain constant once.
    assert _registered_timeframes(source) == ["240"]
