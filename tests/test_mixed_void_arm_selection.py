"""Consumed selections must not substitute a default for a void arm."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp
from tests.test_argument_order import _run


PLAIN_SOURCE = '''//@version=6
strategy("One value arm and one void arm, plain position", currency = currency.NONE, initial_capital = 1000000)
chosen = if bar_index % 2 == 0
    bar_index * 3
else
    strategy.close("L")
qty_v = 1 + int(nz(chosen)) % 5
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = qty_v)
'''

REQUEST_SOURCE = '''//@version=6
strategy("One value arm and one void arm, requested", currency = currency.NONE, initial_capital = 1000000)
chosen = if bar_index % 2 == 0
    bar_index * 3
else
    strategy.close("L")
got_v = request.security(syminfo.tickerid, timeframe.period, chosen)
qty_v = 1 + int(nz(got_v)) % 5
if bar_index > 6 and bar_index % 7 == 3
    strategy.entry("L", strategy.long, qty = qty_v)
'''

HEADER = '//@version=6\nstrategy("Selection branch types")\n'


def assert_located_refusal(source, code, line, col):
    with pytest.raises(CompileError) as caught:
        transpile(source)
    if code == "PF-E3102":
        assert all(d.code != "PF-E5088" for d in caught.value.diagnostics)
    errors = [d for d in caught.value.diagnostics if d.code == code]
    assert len(errors) == 1
    diagnostic = errors[0]
    assert diagnostic.location is not None
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)
    return diagnostic


def test_consumed_if_rejects_value_and_void_arms():
    diagnostic = assert_located_refusal(PLAIN_SOURCE, "PF-E5088", 3, 10)
    assert diagnostic.args == {"kind": "if"}
    assert "branches of this if" in diagnostic.message
    assert "one returns a value and another returns nothing" in diagnostic.message
    assert "separate statement" in diagnostic.hint


def test_consumed_switch_rejects_value_and_void_cases():
    source = HEADER + '''selected = switch bar_index % 2
    0 => bar_index * 3
    1 => strategy.cancel("L")
qty = nz(selected)
'''
    diagnostic = assert_located_refusal(source, "PF-E5088", 3, 12)
    assert diagnostic.args == {"kind": "switch"}
    assert "branches of this switch" in diagnostic.message


def test_reassignment_consumes_the_selection_value():
    source = HEADER + '''float selected = 0
selected := if close > open
    strategy.cancel("L")
else
    7
'''
    diagnostic = assert_located_refusal(source, "PF-E5088", 4, 13)
    assert diagnostic.args == {"kind": "if"}


@pytest.mark.parametrize("terminal", (
    'strategy.entry("L", strategy.long)',
    'strategy.cancel("L")',
    "act()",
))
def test_void_calls_include_user_function_returns(terminal):
    source = HEADER + '''act() =>
    strategy.close("L")
selected = if close > open
    7
else
    ''' + terminal + "\nqty = nz(selected)\n"
    diagnostic = assert_located_refusal(source, "PF-E5088", 5, 12)
    assert diagnostic.args == {"kind": "if"}


@pytest.mark.parametrize("use", ("selected = select_value()", "plot(select_value())"))
def test_consumed_helper_return_checks_its_selection(use):
    source = HEADER + '''select_value() =>
    if close > open
        7
    else
        strategy.close("L")
''' + use + "\n"
    diagnostic = assert_located_refusal(source, "PF-E5088", 4, 5)
    assert diagnostic.args == {"kind": "if"}


@pytest.mark.parametrize("body", (
    '''if close > open
    7
else
    strategy.close("L")
''',
    '''switch
    close > open => 7
    => strategy.close("L")
''',
    '''selected = if close > open
    7
qty = nz(selected)
''',
    '''selected = if close > open
    7
else
    2.5
qty = selected
''',
    '''selected = switch
    close > open => 7
    => 2.5
qty = selected
''',
    '''selected = switch
    close > open => 7
qty = nz(selected)
''',
    '''selected = if close > open
    7
else
    na
qty = nz(selected)
''',
    '''select_value() =>
    if close > open
        7
    else
        2.5
selected = select_value()
''',
    '''select_value() =>
    if close > open
        7
    else
        strategy.close("L")
select_value()
''',
    '''select_value() =>
    if close > open
        7
    else
        strategy.close("L")
    2.5
selected = select_value()
''',
))
def test_compatible_or_unconsumed_selections_translate(body):
    assert transpile(HEADER + body)


@pytest.mark.parametrize("body, kind, line, col", (
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 for log.info arms, tests/fixtures/request_replay_tv/README.md R-C; this arm: derived from Pine semantics)
    pytest.param('''selected = if close > open
    strategy.close("L")
else
    strategy.cancel("L")
''', "if", 3, 12, id="strategy-if"),
    # expectation corrected (TradingView refuses: CE10098, measured 12-01 for log.info arms, tests/fixtures/request_replay_tv/README.md R-C; this arm: derived from Pine semantics)
    pytest.param('''selected = switch
    close > open => strategy.close("L")
    => strategy.cancel("L")
''', "switch", 3, 12, id="strategy-switch"),
    pytest.param('''x = if close > open
    log.info("up")
else
    log.info("down")
plot(1)
''', "if", 3, 5, id="log-if"),
    pytest.param('''x = switch
    close > open => log.info("up")
    => log.info("down")
plot(1)
''', "switch", 3, 5, id="log-switch"),
    pytest.param('''f() =>
    x = if close > open
        log.info("up")
    else
        log.info("down")
    x
f()
plot(1)
''', "if", 4, 9, id="local-log-if"),
))
def test_all_void_selection_cannot_initialize_a_variable(body, kind, line, col):
    diagnostic = assert_located_refusal(HEADER + body, "PF-E5100", line, col)
    assert diagnostic.args == {"kind": kind}


@pytest.mark.parametrize("before, then", (
    pytest.param('var string t = ""\n', "    t := str.tostring(close)\n    1\n",
                 id="reassignment-then-value"),
    pytest.param("", '    log.info("up")\n    1\n', id="log-then-value"),
    pytest.param("", "    1\n", id="value"),
    pytest.param("", "    float u = close - open\n    1\n", id="declaration-then-value"),
))
def test_selection_arm_may_end_in_a_value_after_statements(before, then):
    source = HEADER + before + f"x = if close > open\n{then}else\n    0\nplot(x)\n"
    assert transpile(source)


def test_mixed_log_and_value_arms_keep_the_mixed_diagnostic():
    source = HEADER + '''x = if close > open
    log.info("up")
else
    0
plot(1)
'''
    diagnostic = assert_located_refusal(source, "PF-E5088", 3, 5)
    assert diagnostic.args == {"kind": "if"}


@pytest.mark.parametrize("body, kind", (
    # expectation corrected (TradingView refuses it: CE10173, measured 12-01)
    pytest.param('''x := if close > open
    log.info("up")
else
    log.info("down")
''', "if", id="if"),
    pytest.param('''x := switch
    close > open => log.info("up")
    => log.info("down")
''', "switch", id="switch"),
))
def test_all_void_selection_cannot_reassign_a_variable(body, kind):
    source = HEADER + "var int x = 0\n" + body + "plot(x)\n"
    diagnostic = assert_located_refusal(source, "PF-E5101", 4, 6)
    assert diagnostic.args == {"kind": kind}


def test_reassignment_with_value_arms_translates():
    source = HEADER + '''var int x = 0
x := if close > open
    1
else
    0
plot(x)
'''
    assert transpile(source)


def test_requested_selection_keeps_its_existing_refusal():
    diagnostic = assert_located_refusal(REQUEST_SOURCE, "PF-E3102", 7, 62)
    assert diagnostic.args == {}


TABLE_HEADER = HEADER + 'shown = input.bool(true, "Show")\n'


@pytest.mark.parametrize("body", (
    pytest.param('''var table board = if shown
    table.new(position.top_right, 1, 1)
else
    table.new(position.top_left, 1, 1)
''', id="if-two-tables"),
    pytest.param('''table board = switch bar_index
    0 => table.new(position.top_right, 1, 1)
    => na
''', id="switch-value-na"),
    pytest.param('''board = switch
    shown => table.new(position.top_right, 1, 1)
    => table(na)
''', id="switch-condition-cast"),
    pytest.param('''board = if shown
    table.new(position.top_right, 1, 1)
''', id="if-without-else"),
    pytest.param('''var table board = na
board := switch
    shown => table.new(position.top_right, 1, 1)
''', id="reassign-without-default"),
    pytest.param('''type Panel
    table grid
    int rows
var panel = Panel.new(rows = 1)
panel.grid := if shown
    table.new(position.top_right, 1, 1)
else
    na
''', id="reassign-field"),
    pytest.param('''type Panel
    table grid
    int rows
method place(Panel this, table board, bool show) =>
    this.grid := if show
        board
    else
        na
    this.rows
var panel = Panel.new(rows = 1)
rows = panel.place(table.new(position.top_right, 1, 1), shown)
''', id="reassign-field-from-parameter"),
    pytest.param('''choose(bool show) =>
    if show
        table.new(position.top_right, 1, 1)
    else
        table(na)
board = choose(shown)
''', id="function-result"),
    pytest.param('''make() => table.new(position.top_right, 1, 1)
var table other = table.new(position.top_left, 1, 1)
board = if shown
    make()
else
    other
''', id="function-and-binding"),
))
def test_table_selection_compiles_without_a_presence_check(body):
    # Recorded on TradingView: an arm that makes a table gives that table, and
    # a missing arm gives na.
    cpp = transpile(TABLE_HEADER + body)
    assert "/* unknown */" not in cpp
    compile_cpp(cpp, label="table selection")


def test_table_initializer_runs_only_the_selected_order_once():
    cpp = transpile(TABLE_HEADER + '''var table board = if shown
    strategy.order("shown", strategy.long, qty = 1)
    table.new(position.top_right, 1, 1)
else
    strategy.order("hidden", strategy.long, qty = 2)
    table.new(position.top_left, 1, 1)
units = strategy.position_size
string filled = ""
if strategy.opentrades > 0
    filled := strategy.opentrades.entry_id(0)
''')
    # Show defaults to true. The var initializer places one order on the
    # first bar, it fills on the second, and the third sees no repeat.
    assert _run(cpp, ("units", "filled"), label="table order", bars=3) == "1|shown\n"


def test_table_initializer_keeps_a_counter_update_without_an_order():
    cpp = transpile(TABLE_HEADER + '''var int visits = 0
var table board = if shown
    visits += 1
    table.new(position.top_right, 1, 1)
else
    visits += 10
    na
''')
    # Only the first arm runs, once for the lifetime of the var.
    assert _run(cpp, ("visits",), label="table counter", bars=3) == "1\n"


def test_table_cell_and_constructor_are_mixed_arms():
    source = TABLE_HEADER + '''var table other = table.new(position.top_left, 1, 1)
board = if shown
    table.cell(other, 0, 0, "Ready")
else
    table.new(position.top_right, 1, 1)
'''
    # table.cell writes to a table but returns nothing, unlike table.new.
    diagnostic = assert_located_refusal(source, "PF-E5088", 5, 9)
    assert diagnostic.args == {"kind": "if"}
    assert "one returns a value and another returns nothing" in diagnostic.message


def test_requested_table_keeps_its_existing_refusal():
    call = ("board = request.security(syminfo.tickerid, timeframe.period, "
            "table.new(position.top_right, 1, 1))")
    # A table cannot be the result of a request. The callee is located at new.
    assert_located_refusal(HEADER + call + "\n", "PF-E3102", 3, call.index("new") + 1)
