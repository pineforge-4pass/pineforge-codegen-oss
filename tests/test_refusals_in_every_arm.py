"""A form is judged the same wherever it stands.

What TradingView refuses in a line of its own is refused in every arm of a
``switch`` and of an ``if``, with the same words. What is taken there is taken in
every arm.
"""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.errors import CompileError, Level


HEADER = '//@version=6\nstrategy("arms")\n'

# {0} is the form that is judged, {1} another value of its type.
PLACES = {
    "line": "x = {0}\n",
    "arm": "x = switch\n    close > open => {0}\n    => {1}\n",
    "arm-of-a-selector": "x = switch bar_index % 2\n    0 => {0}\n    => {1}\n",
    "block-of-an-arm": "x = switch\n    close > open =>\n        {0}\n    => {1}\n",
    "arm-of-an-inner-switch": (
        "x = switch\n    close > open =>\n        switch\n            close > high[1] => {0}\n"
        "            => {1}\n    => {1}\n"),
    "arm-in-a-function": "f() =>\n    switch\n        close > open => {0}\n        => {1}\nx = f()\n",
    "default-arm": "x = switch\n    close > open => {1}\n    => {0}\n",
    "if": "x = if close > open\n    {0}\nelse\n    {1}\n",
    "else": "x = if close > open\n    {1}\nelse\n    {0}\n",
}


def _refusal(place: str, form: str, other: str):
    with pytest.raises(CompileError) as caught:
        transpile(HEADER + PLACES[place].format(form, other))
    diagnostic, = [d for d in caught.value.diagnostics if d.level is Level.ERROR]
    return diagnostic.code, diagnostic.message, diagnostic.hint


# TradingView refuses both. A function of Pine that has no data here is another
# matter: tests/test_arm_calls_without_a_value.py.
@pytest.mark.parametrize("form, other, code", [
    pytest.param("timeframe.nonexistent()", "close", "PF-E1052", id="no-such-function"),
    pytest.param("fixnan(close, 2)", "close", "PF-E1088", id="argument-too-many"),
])
@pytest.mark.parametrize("place", PLACES)
def test_a_refused_form_is_refused_in_every_place(place, form, other, code):
    found = _refusal(place, form, other)
    assert found[0] == code
    assert found == _refusal("line", form, other)


# Pine has all three: a named constant is a value, and a request takes these arguments.
@pytest.mark.parametrize("form, other", [
    pytest.param("text.align_left", "text.align_right", id="text-constant"),
    pytest.param('request.security(syminfo.tickerid, "D", close, barmerge.gaps_off, '
                 "barmerge.lookahead_off, true)", "close", id="sixth-argument"),
    pytest.param('request.security(syminfo.tickerid, "D", close, calc_bars_count = 500)',
                 "close", id="bars-counted"),
])
@pytest.mark.parametrize("place", PLACES)
def test_a_form_of_pine_is_taken_in_every_place(place, form, other):
    result = transpile_full(HEADER + PLACES[place].format(form, other))
    assert not [d for d in result["diagnostics"] if form.split("(")[0] in d.message]
