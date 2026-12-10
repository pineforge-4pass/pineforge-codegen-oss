"""Each ternary arm keeps the history of its own argument."""

import re

import pytest

from pineforge_codegen import transpile


@pytest.mark.parametrize("lookahead", ("lookahead_on", "lookahead_off"))
def test_derived_argument_history_in_requested_ternary_arms(lookahead):
    # Before the fix the derived argument reaches the unconditional-call refusal.
    cpp = transpile(f"""//@version=6
strategy("Test")
lag(int x) => x[2]
sample() =>
    close > open ? nz(bar_index - lag(bar_index + 1), 999) : -nz(lag(bar_index + 2), 999)
value = request.security(syminfo.tickerid, "15", sample(), lookahead=barmerge.{lookahead})
plot(value)
""")
    rings = re.findall(r"^    Series<int64_t> (_sec0_call_hist_\d+)\b", cpp, re.MULTILINE)
    assert len(rings) == 2
    body = cpp.split("void _eval_security_0(", 1)[1].split("\n    }\n", 1)[0]
    for ring in rings:
        assert f"{ring}_set = true;" in body
        assert f"{ring}[1]" in body
        assert f"{ring}.push({ring}_set ? {ring}_next : ({ring}[0]));" in body
