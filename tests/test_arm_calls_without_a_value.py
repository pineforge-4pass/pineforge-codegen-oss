"""A call in a ``switch`` arm that has no value to give.

The support check only warns about what it cannot run in a non-default arm. A
function Pine does not have is an error there all the same.
"""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import run_emitted_tu
from tests.test_table_receiver_types import DRIVER, HEADER


def _ending(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), DRIVER, opt="-O0", label="arm calls without a value",
    ).strip()


def _refusal(body: str):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + body)
    diagnostic, = [found for found in caught.value.diagnostics if found.level is Level.ERROR]
    assert diagnostic.phase is Phase.ANALYZER
    return diagnostic


@pytest.mark.parametrize("call, code, args", [
    ("ta.smaa(close, 9)", "PF-E1048", {"name": "smaa"}),
    ("ta.sum(close, 9)", "PF-E1041", {}),
    ("ta.obv()", "PF-E1042", {"name": "obv"}),
    ("math.rond(close)", "PF-E1049", {"name": "rond"}),
    ('str.trimm("a")', "PF-E1050", {"name": "trimm"}),
    ("input.number(9)", "PF-E1051", {"name": "number"}),
    ('runtime.eror("stop")', "PF-E1054", {"name": "eror"}),
    ('log.warn("high")', "PF-E1055", {"name": "warn"}),
    ("line.get_y3(na)", "PF-E1064", {"ns": "line", "name": "get_y3"}),
    ("chart.point.from_bar(1, close)", "PF-E1065", {"name": "from_bar"}),
    ("syminfo.tick()", "PF-E1081", {"member": "tick"}),
])
def test_a_function_pine_does_not_have_is_an_error_in_an_arm(call, code, args):
    arm = f"    close > open => {call}"
    diagnostic = _refusal(f"x = switch\n{arm}\n    => 1.0\n")
    assert diagnostic.code == code
    assert (diagnostic.message, diagnostic.hint) == render_diagnostic(code, args)
    # A refused call is reported at its parenthesis, a refused member at its name.
    at = "tick(" if call.startswith("syminfo.") else "("
    assert (diagnostic.location.line, diagnostic.location.col) == (4, arm.index(at) + 1)


def test_an_unknown_function_in_an_arm_of_a_requested_helper_is_an_error():
    diagnostic = _refusal('''pick(k) =>
    switch k
        0 => math.rond(close)
        => close
x = request.security(syminfo.tickerid, "60", pick(0))
''')
    assert (diagnostic.code, diagnostic.location.line) == ("PF-E1049", 5)


def test_a_scripts_own_value_named_like_a_namespace_keeps_its_method_in_an_arm():
    # The last bar: 2 * 103.
    assert _ending('''method twice(float this) => this * 2
float math = close
float observed = switch
    close > open => math.twice()
    => 1.0
''') == "206"


# ``request.seed`` has its test in ``test_tail_f_rules.py``.
@pytest.mark.parametrize("call, other, code", [
    ('request.economic("US", "GDP")', "close", "PF-W1047"),
    ('request.quandl("CFTC/1")', "close", "PF-W1026"),
    ('ticker.renko(syminfo.tickerid, "ATR", 10)', '"chart"', "PF-W1033"),
    ("ticker.kagi(syminfo.tickerid, 3)", '"chart"', "PF-W1028"),
    ("ticker.linebreak(syminfo.tickerid, 3)", '"chart"', "PF-W1029"),
    ('ticker.pointfigure(syminfo.tickerid, "hl", "ATR", 14, 3)', '"chart"', "PF-W1032"),
    ("ticker.modify(syminfo.tickerid)", '"chart"', "PF-W1030"),
])
def test_a_function_of_pine_without_data_is_a_warning_in_an_arm(call, other, code):
    converted = transpile_full(
        HEADER + f"x = switch\n    close > open => {call}\n    => {other}\n")
    assert [(found.level, found.location.line) for found in converted["diagnostics"]
            if found.code == code] == [(Level.WARNING, 4)]
