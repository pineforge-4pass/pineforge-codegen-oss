"""A request works out the lines above it, and no line below it.

What stands in the expression of ``request.security`` is worked out on the
requested bars. So are the lines above the request that write what it reads,
whatever stands around them: an ``if``, a loop or a ``switch``. A line below
the request never reaches it.

Recorded on TradingView: a ``var`` that only a line below the request writes
keeps its first value inside it (57 of 57 values), a number that is made on
every bar has its declared value there (120 of 120 bars, five shapes), and
``a = c + 1`` above the request is worked out on the requested bar.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile, transpile_full
from tests.test_requested_loop_state import _request_run, HOUR_MS, NA

HEAD = '//@version=6\nstrategy("Lines around a request")\n'

# For each row the lines above the request, its expression, the lines below it,
# and the value on the hours 0 to 4. They open at 3, 8, 5, 11 and 5 and close at
# 7, 3, 9, 4 and 10.
BELOW = {
    "a_var_number": (
        "var float held = 1.5\n", "held", "held := close\n", (1.5,) * 5),
    "a_var_number_in_a_loop": (
        "var float held = 1.5\n", "held",
        "for i = 0 to 1\n    held += close\n", (1.5,) * 5),
    # Two letters.
    "a_var_text": (
        'var string held = "ab"\n', "str.length(held)",
        "held := str.tostring(close * 1000.0)\n", (2,) * 5),
    "a_var_text_in_a_loop": (
        'var string held = "ab"\n', "str.length(held)",
        'while str.length(held) < 9\n    held += "c"\n', (2,) * 5),
    "a_var_array": (
        "var array<float> samples = array.from(2.5)\n", "samples.last()",
        "samples.push(close)\n", (2.5,) * 5),
    "a_var_array_in_a_loop": (
        "var array<float> samples = array.from(2.5)\n", "samples.last()",
        "for i = 0 to 1\n    samples.push(close)\n", (2.5,) * 5),
    # The close, which the declaration puts in on every hour.
    "an_array_made_on_every_bar": (
        "samples = array.from(close)\n", "samples.last()",
        "samples.push(open + 100.0)\n", (7, 3, 9, 4, 10)),
    "an_array_made_on_every_bar_in_a_loop": (
        "samples = array.from(close)\n", "samples.last()",
        "for i = 0 to 1\n    samples.push(open + 100.0)\n", (7, 3, 9, 4, 10)),
    # A second name of the array, and a function that puts something in.
    "a_second_name": (
        "var array<float> samples = array.from(2.5)\n", "samples.last()",
        "other = samples\nother.push(close)\n", (2.5,) * 5),
    "an_array_given_to_a_function": (
        "grow(array<float> values) =>\n    values.push(close)\n    0\n"
        "var array<float> samples = array.from(2.5)\n", "samples.last()",
        "n = grow(samples)\n", (2.5,) * 5),
    # 1.5 + 1 on every hour.
    "a_sum_with_a_name_written_below": (
        "var float c = 1.5\na = c + 1.0\n", "a", "c := close\n", (2.5,) * 5),
    # 7, 7 + 3, 10 + 9, 19 + 4 and 23 + 10, without the hundreds.
    "one_name_above_and_below": (
        "var float held = 0.0\nheld += close\n", "held", "held += 100.0\n",
        (7, 10, 19, 23, 33)),
}

TWICE = "float twice = 0.0\ntwice := close * 2.0\n"

# For each row the lines above the request, its expression and its values.
ABOVE = {
    # The close and twice the close.
    "a_number_in_a_for": (
        "float held = 0.0\nfor i = 1 to 2\n    held += close * i\n",
        "held", (21, 9, 27, 12, 30)),
    # The same, added up: 21, 21 + 9, 30 + 27, 57 + 12 and 69 + 30.
    "a_var_number_in_a_for": (
        "var float held = 0.0\nfor i = 1 to 2\n    held += close * i\n",
        "held", (21, 30, 57, 69, 99)),
    "a_number_in_a_while": (
        "float held = 0.0\nint i = 0\nwhile i < 2\n    i += 1\n    held += close * i\n",
        "held", (21, 9, 27, 12, 30)),
    # The close of an hour that closes above 5, else its open.
    "a_number_in_a_switch": (
        "float held = 0.0\nswitch\n    close > 5.0 => held := close\n    => held := open\n",
        "held", (7, 8, 9, 11, 10)),
    # Twice the close: the loop goes round until the array holds two.
    "a_number_whose_loop_fills_an_array": (
        "float held = 0.0\ntaken = array.new<float>()\n"
        "while taken.size() < 2\n    held += close\n    taken.push(close)\n",
        "held", (14, 6, 18, 8, 20)),
    # The close, and then twice the close.
    "an_array_whose_loop_adds_up_a_number": (
        "float total = 0.0\nsamples = array.new<float>()\n"
        "for i = 0 to 1\n    total += close\n    samples.push(total)\n",
        "samples.last()", (14, 6, 18, 8, 20)),
    # The hour before had 49, 9, 81 and 16. Hour 0 has none before it. The text
    # is called like a price and is not the open.
    "the_past_of_a_text_whose_loop_fills_an_array": (
        'var string open = ""\ntaken = array.new<float>()\n'
        "while taken.size() < 1\n    taken.push(close)\n"
        "    open := str.tostring(close * close)\n",
        "str.length(open[1])", (0, 2, 1, 2, 2)),
    # A ``var`` takes both passes: 14, 14 + 6, 20 + 18, 38 + 8 and 46 + 20.
    "a_loop_over_a_functions_var": (
        "adds(float v) =>\n    var float total = 0.0\n    total += v\n    total\n"
        "float held = 0.0\nfor i = 0 to 1\n    held := adds(close)\n",
        "held", (14, 20, 38, 46, 66)),
    # The past of a local has one place for each bar.
    "a_loop_over_a_functions_past": (
        "before(float v) =>\n    float x = v\n    x[1]\n"
        "float held = 0.0\nfor i = 0 to 1\n    held := before(close)\n",
        "held", (NA, 7, 3, 9, 4)),
    # An average has one sample for each bar, that of the last pass: 8, 4, 10, 5, 11.
    "a_loop_over_an_average": (
        "mean(float v) =>\n    ta.sma(v, 2)\n"
        "float held = 0.0\nfor i = 0 to 1\n    held := mean(close + i)\n",
        "held", (NA, 6, 7, 7.5, 8)),
    # This one counts every call, so the last hour above 5 counts twice.
    "a_loop_over_an_indicator_that_counts_calls": (
        "last_on(bool c) =>\n    ta.valuewhen(c, close, 1)\n"
        "float held = 0.0\nfor i = 0 to 1\n    held := last_on(close > 5.0)\n",
        "held", (7, 7, 9, 9, 10)),
    # A line with an indicator over another number that is written again. Each
    # hour adds three times its close, once: 21, 21 + 9, 30 + 27, 57 + 12 and
    # 69 + 30.
    "an_indicator_over_another_number": (
        TWICE + "float held = 0.0\nheld := ta.cum(close + twice)\n",
        "held", (21, 30, 57, 69, 99)),
    "an_indicator_in_a_variable_of_its_own": (
        TWICE + "total = ta.cum(close + twice)\nfloat held = 0.0\nheld := total\n",
        "held", (21, 30, 57, 69, 99)),
    "an_indicator_over_a_function_that_reads_it": (
        TWICE + "more(float v) =>\n    float next = v + twice\n    next\n"
        "float held = 0.0\nheld := ta.cum(more(close))\n",
        "held", (21, 30, 57, 69, 99)),
}


def _script(above: str, expression: str, below: str = "") -> str:
    return (HEAD + above
            + f'row = request.security(syminfo.tickerid, "60", {expression}, '
              "lookahead = barmerge.lookahead_on)\n"
            + below + "plot(row)\n")


def _hours(source: str, label: str) -> list[float]:
    """The value of the script's request on each hour, once it has closed."""
    rows = [line.split() for line in _request_run(source, "closed", label).splitlines()]
    closed = [(int(timestamp) // HOUR_MS, float(value))
              for _run, timestamp, complete, _close, value in rows if complete == "1"]
    assert [hour for hour, _ in closed] == list(range(5))
    return [value for _, value in closed]


@pytest.mark.parametrize("name", list(BELOW))
def test_a_line_below_the_request_never_reaches_it(name):
    above, expression, below, values = BELOW[name]
    assert _hours(_script(above, expression, below), name) == pytest.approx(list(values))


@pytest.mark.parametrize("name", list(ABOVE))
def test_a_line_above_the_request_is_repeated_whatever_stands_around_it(name):
    above, expression, values = ABOVE[name]
    assert _hours(_script(above, expression), name) == pytest.approx(list(values), nan_ok=True)


def test_a_block_is_above_for_one_name_and_below_for_another():
    # The close, and 100 times the 2.5 that ``other`` is declared with.
    source = (
        HEAD + "var float held = 1.5\nvar float other = 2.5\nfloat row = 0.0\n"
        "if close > 0.0\n    held := close\n"
        '    row := request.security(syminfo.tickerid, "60", held + 100.0 * other, '
        "lookahead = barmerge.lookahead_on)\n    other := close\nplot(row)\n")
    assert _hours(source, "a request in a block") == pytest.approx([257, 253, 259, 254, 260])


@pytest.mark.parametrize("name, writes, statement", [
    ("a_var_number", "held", "assignment"),
    ("a_var_number_in_a_loop", "held", "for loop"),
    ("a_var_text_in_a_loop", "held", "while loop"),
    ("a_var_array", "samples", "statement"),
    ("an_array_made_on_every_bar", "samples", "statement"),
])
def test_the_first_line_below_that_writes_a_name_is_told(name, writes, statement):
    above, expression, below, _values = BELOW[name]
    source = _script(above, expression, below)
    warning, = [d for d in transpile_full(source)["diagnostics"] if d.code == "PF-W2014"]
    line = source[:source.index(below)].count("\n") + 1
    assert warning.args == {"line": line - 1, "name": writes, "statement": statement}
    assert warning.location.line == line


@pytest.mark.parametrize("kind", ["", "var "], ids=["on every bar", "var"])
def test_a_changing_timeframe_needs_no_state_of_a_line_below(kind):
    cpp = transpile(
        HEAD + f"var int steps = 0\n{kind}float held = 1.5\n"
        'span = close > open ? "45" : "2D"\n'
        "row = request.security(syminfo.tickerid, span, held)\n"
        "steps += 1\nheld := steps\nplot(row)\n")
    for request in (0, 1):
        assert f"_sec{request}_held" in cpp
        assert f"_sec{request}_steps" not in cpp


def test_a_copy_that_only_a_line_below_reads_stays_out():
    result = transpile_full(_script(
        "var float step = 0.0\nvar float held = 1.5\n", "held",
        "kept = step\nstep := close\nheld := kept\n"))
    assert "_sec0_held" in result["cpp"]
    assert "_sec0_kept" not in result["cpp"] and "_sec0_step" not in result["cpp"]
    # Of the variables, the request reads this one alone.
    assert [d.args.get("name") for d in result["diagnostics"]
            if d.code in ("PF-W2011", "PF-W2014")] == ["held"]
