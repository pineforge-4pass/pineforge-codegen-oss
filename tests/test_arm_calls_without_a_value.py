"""A call that has no value to give.

A function that Pine does not have is refused, in an arm of a ``switch``, an
``if`` or a ``?:`` as anywhere else. A function of Pine that has no data here is
never refused. "Where that isn't possible, the script gets an error or stops
where the value is read": the run stops once a trade reads the value, and a
value that is only shown is na.
"""

import pytest

from pineforge_codegen import transpile, transpile_full
from pineforge_codegen.diagnostic_codes import render_diagnostic
from pineforge_codegen.errors import CompileError, Level, Phase
from tests._compile import run_emitted_tu
from tests.test_empty_symbol_request import DRIVER
from tests.test_external_requests import PINNED
from tests.test_table_receiver_types import HEADER


# Three 15-minute bars that close at 101, 102 and 103. A run that stops prints
# the script's value on the bar before and the error.
REPORT = DRIVER.replace("SETUP", "").replace('"stopped: " <<', "strategy.observed << ' ' <<")
GDP = 'request.economic("US", "GDP")'
RENKO = 'ticker.renko(syminfo.tickerid, "ATR", 10)'
RENKO_STOP = 'ticker.renko(syminfo.tickerid, "ATR", ...)'
# No data is recorded for a request that converts to a currency.
EARNINGS = 'request.earnings(syminfo.tickerid, currency = "USD")'
EARNINGS_STOP = "request.earnings(syminfo.tickerid, ...)"
# Each of them takes the arm of the call on the last bar.
ARMS = {
    "switch": "value = switch\n    close > 102 => {call}\n    => {other}\n",
    "default of a switch": "value = switch\n    close < 103 => {other}\n    => {call}\n",
    "if": "value = if close > 102\n    {call}\nelse\n    {other}\n",
    "else": "value = if close < 103\n    {other}\nelse\n    {call}\n",
    "conditional": "value = close > 102 ? {call} : {other}\n",
}
# A switch tries its conditions one after the other.
CONDITION = "value = switch\n    close < 103 => {other}\n    {call} > 0 => open\n    => high\n"


def _ending(body: str) -> str:
    return run_emitted_tu(
        transpile(HEADER + body), REPORT, opt="-O0", label="arm calls without a value",
    ).strip()


def _trade(value: str) -> str:
    return (f"observed = {value}\nif observed > 0\n"
            '    strategy.entry("Long", strategy.long)\n')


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


@pytest.mark.parametrize("value", [
    pytest.param("switch\n    close > open => math.twice()\n    => 1.0", id="in-an-arm"),
    # Derived: the value hides the namespace wherever the call stands.
    pytest.param("math.twice()", id="outside"),
])
def test_a_scripts_own_value_named_like_a_namespace_keeps_its_method(value):
    # The last bar: 2 * 103.
    assert _ending('''method twice(float this) => this * 2
float math = close
''' + f"float observed = {value}\n") == "206"


# Nothing reads the value here. A request says that it gives na, an id that
# PineForge has no such chart.
@pytest.mark.parametrize("place, line", [
    pytest.param("x = {call}\n", 3, id="line of its own"),
    pytest.param("x = switch\n    close > open => {call}\n    => {other}\n", 4, id="arm"),
])
@pytest.mark.parametrize("call, other, code, level", [
    (GDP, "close", "PF-W1532", Level.NOTE),
    ('request.quandl("CFTC/1")', "close", "PF-W1532", Level.NOTE),
    ('request.seed("seed_x", "y", close)', "close", "PF-W1532", Level.NOTE),
    (RENKO, '"chart"', "PF-W1033", Level.WARNING),
    ("ticker.kagi(syminfo.tickerid, 3)", '"chart"', "PF-W1028", Level.WARNING),
    ("ticker.linebreak(syminfo.tickerid, 3)", '"chart"', "PF-W1029", Level.WARNING),
    ('ticker.pointfigure(syminfo.tickerid, "hl", "ATR", 14, 3)', '"chart"', "PF-W1032",
     Level.WARNING),
    # The chart's own id with no data setting is the chart: another symbol.
    ('ticker.modify("Y:DEF")', '"chart"', "PF-W1030", Level.WARNING),
])
def test_a_function_of_pine_without_data_is_never_refused(place, line, call, other, code, level):
    converted = transpile_full(HEADER + place.format(call=call, other=other))
    assert [(found.level, found.location.line) for found in converted["diagnostics"]
            if found.code == code] == [(level, line)]


@pytest.mark.parametrize("body, printed", [
    pytest.param(f"x = {GDP}\nid = {RENKO}\nobserved = close\n", "103", id="nothing reads it"),
    pytest.param(f'observed = close\nif {GDP} > 0\n    strategy.entry("Long", strategy.long)\n',
                 f"101 {GDP} at line 4: {PINNED}", id="condition of an if"),
    pytest.param(f'observed = close\nif request.security({RENKO}, "15", close) > 0\n'
                 '    strategy.entry("Long", strategy.long)\n',
                 f"101 {RENKO_STOP} at line 4: {PINNED}", id="symbol of a request"),
])
def test_a_function_without_data_stops_the_run_only_where_a_trade_reads_it(body, printed):
    assert _ending(body) == printed


def test_a_function_without_data_stops_the_run_from_inside_a_request():
    ending = _ending(f"more() => close + {GDP}\n"
                     + _trade('request.security(syminfo.tickerid, "15", more())'))
    assert ending.endswith(f"{GDP} at line 3: {PINNED}")


@pytest.mark.parametrize("script, call, spelled, other, value, before", [
    *(pytest.param(script, GDP, GDP, "close", "value", "102", id=f"request, {arm}")
      for arm, script in {**ARMS, "condition of a switch": CONDITION}.items()),
    *(pytest.param(ARMS[arm], RENKO, RENKO_STOP, '"chart"', "str.length(value)", "5",
                   id=f"ticker, {arm}") for arm in ("switch", "conditional")),
    *(pytest.param(ARMS[arm], EARNINGS, EARNINGS_STOP, "bar_index", "value", "1",
                   id=f"beside a whole number, {arm}") for arm in ("switch", "if", "conditional")),
    # Its expression is a text, so its value is one.
    pytest.param(ARMS["conditional"], 'request.seed("seed_x", "y", str.tostring(close))',
                 'request.seed("seed_x", "y", ...)', '"chart"', "str.length(value)", "5",
                 id="text of a request, conditional"),
])
def test_a_function_without_data_stops_the_run_once_its_arm_is_taken(
        script, call, spelled, other, value, before):
    body = script.format(call=call, other=other)
    line = 3 + body[:body.index(call)].count("\n")
    assert _ending(body + _trade(value)) == f"{before} {spelled} at line {line}: {PINNED}"


def test_a_function_without_data_stops_the_run_that_puts_its_value_into_an_array():
    assert _ending(f'''parts = array.from(close)
if close > 102
    parts.push({EARNINGS})
''' + _trade("parts.last()")) == f"102 {EARNINGS_STOP} at line 5: {PINNED}"


# The request reads the chart's bars as long as its symbol is the chart's.
@pytest.mark.parametrize("body", [
    pytest.param(f"id = close > 102 ? {RENKO} : syminfo.tickerid\n"
                 'value = request.security(id, "15", close)\n', id="held by a name"),
    pytest.param(f"value = request.security(close > 102 ? {RENKO} : syminfo.tickerid, "
                 '"15", close)\n', id="written in the request"),
])
def test_a_request_stops_the_run_once_its_symbol_takes_an_id_without_data(body):
    assert _ending(body + _trade("value")) == f"102 {RENKO_STOP} at line 3: {PINNED}"


def test_a_run_that_never_takes_such_an_arm_ends():
    assert _ending(f'''id = close < 0 ? {RENKO} : syminfo.tickerid
value = if close < 0
    {GDP}
else
    request.security(id, "15", close)
''' + _trade("value")) == "103"


@pytest.mark.parametrize("shown", [
    pytest.param(ARMS["switch"].format(call=GDP, other="close") + "plot(value)\n",
                 id="request, switch"),
    pytest.param(ARMS["switch"].format(call=RENKO, other='"chart"') + "alert(value)\n",
                 id="ticker, switch"),
    pytest.param(f"plot({GDP})\n", id="request"),
    pytest.param(f"plot({GDP} == 5 ? 1 : 0)\n", id="request compared with a number"),
    pytest.param('plot(request.quandl("CFTC/1"))\n', id="request.quandl"),
    pytest.param('plot(request.seed("seed_x", "y", close))\n', id="request.seed"),
    pytest.param(f"alert({RENKO})\n", id="ticker"),
])
def test_a_value_without_data_that_is_only_shown_does_not_stop_the_run(shown):
    assert _ending(shown + "observed = close\n") == "103"


# The last bar takes the id. The chart's own bars would give 103.
@pytest.mark.parametrize("symbol", [
    pytest.param(RENKO, id="always"),
    pytest.param(f"close > 102 ? {RENKO} : syminfo.tickerid", id="on the last bar"),
])
def test_a_request_that_is_only_drawn_gives_na_for_an_id_without_data(symbol):
    assert _ending(f'observed = request.security({symbol}, "15", close)\nplot(observed)\n') == "nan"
