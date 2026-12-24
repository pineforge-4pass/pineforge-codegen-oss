"""A request reads the declaration visible at each use of a bar field's name."""

from textwrap import indent

import pytest

from pineforge_codegen import transpile
from tests.test_requested_loop_state import HOUR_MS, _request_run
from tests.test_security_helper_local_var import _eval_body


HEAD = '//@version=6\nstrategy("Names on requested bars")\n'


def _script(lines, expression):
    return (HEAD + lines + f'row = request.security(syminfo.tickerid, "60", {expression}, '
            'lookahead = barmerge.lookahead_on)\nplot(row)\n')


def test_a_missing_time_is_not_the_timestamp():
    body = _eval_body(transpile(_script("var float time = na\n", "time")), 0, None)
    # No bar field is read: the request gets the variable's missing value.
    assert "bar.timestamp" not in body


def test_a_later_declaration_does_not_hide_the_requested_counter():
    # A function reads the counter. TradingView refuses the declaration below a read among
    # the script's own lines (tests/test_builtin_name_shadow.py).
    body = _eval_body(transpile(_script(
        "before() => bar_index\nbar_index = high\n", "before() + bar_index")), 0, None)
    # Only the first read counts requested bars. The second reads their high.
    assert "_sec0_bar_index_" in body and "bar.high" in body
    assert "pine_bar_index()" not in body


def test_a_global_under_a_builtin_keeps_its_own_expression():
    body = _eval_body(transpile(_script("time = high + low\n", "nz(time)")), 0, None)
    # The sum is calculated from the requested hour, also inside nz.
    assert "bar.high" in body and "bar.low" in body


@pytest.mark.parametrize("persistent", [False, True], ids=["plain", "var"])
@pytest.mark.parametrize("past", [False, True], ids=["now", "past"])
def test_renaming_a_variable_does_not_change_a_request(persistent, past):
    # Keep the two scripts separate: a history read can give a declaration
    # private storage even where the same name alone would keep its spelling.
    def values(word):
        read = word + ("[1]" if past else "")

        def declaration(extra):
            if persistent:
                return f"var float {word} = na\n{word} := high + {extra}.0\n"
            return f"float {word} = high + {extra}.0\n"

        lines = (
            declaration(20)
            + f"global_value() => {read}\n"
            + "local_value() =>\n" + indent(declaration(30), "    ")
            + f"    {read}\n"
            + f"given(float {word}) => {read} + 25.0\n"
        )
        source = _script(lines, f"{read} + global_value() + local_value() + given(high)")
        output = _request_run(source, "closed", f"requested value of {word}")
        rows = [row for row in map(str.split, output.splitlines()) if row[2] == "1"]
        times = [int(row[1]) for row in rows]
        wanted = [i * HOUR_MS for i in range(5)]
        assert times == wanted, f"NOT COMPARED: {word} expected {wanted}, got {times}"
        return [float(row[-1]) for row in rows]

    # Four highs plus 20 + 20 + 30 + 25, from the global twice, the local
    # and the argument. The highs are 9, 8, 10, 11 and 11. Hour 0 has no past.
    expected = [131, 127, 135, 139, 139]
    if past:
        expected = [float("nan"), *expected[:-1]]
    twin = values("level")
    assert twin == pytest.approx(expected, nan_ok=True)
    for name in ("time", "close", "bar_index"):
        assert values(name) == pytest.approx(twin, nan_ok=True), name
