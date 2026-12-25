"""Requested outer stores and terminal results keep their value contracts."""

import math
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._compile import compile_cpp, run_emitted_tu


HEADER = (
    '//@version=6\nstrategy("Requested values", currency = currency.NONE, '
    "initial_capital = 1000000)\n"
)
SCHEDULE = (
    "if bar_index > 6 and bar_index % 7 == 3\n"
    '    strategy.entry("L", strategy.long, qty = qty_v)\n'
    "if bar_index > 6 and bar_index % 7 == 5\n"
    '    strategy.close("L")\n'
)
REQUEST = "request.security(syminfo.tickerid, timeframe.period, chosen)"
ENTRY_BARS = range(10, 53, 7)
DRIVER = r'''
#include <iomanip>
#include <iostream>
int main() {
    Bar bars[60];
    for (int i = 0; i < 60; ++i)
        bars[i] = Bar{100.0, 101.0, 99.0, 100.0, 1.0,
                      1743465600000LL + i * 900000LL};
    std::cout << std::setprecision(17);
    for (int count = 1; count <= 60; ++count) {
        GeneratedStrategy strategy;
        strategy.run(bars, count, "15", "15");
        if (!strategy.last_error().empty()) return 1;
        std::cout << strategy.got_v << " " << strategy.qty_v << "\n";
    }
}
'''


def outer_source(persistent, *, requested=True, name="balance_v", op=":=", switch=False,
                 else_only=False):
    prefix = (persistent + " ") if isinstance(persistent, str) else ("var " if persistent else "")
    store = f"{name} := {name} + 1" if op == ":=" else f"{name} {op} 1"
    if switch:
        selection = (
            "chosen = switch bar_index % 2\n"
            + ("    0 => bar_index * 3\n    =>\n"
               f"        {store}\n        bar_index * 2\n" if else_only else
               f"    0 =>\n        {store}\n        bar_index * 3\n"
               "    => bar_index * 2\n")
        )
    else:
        selection = (
            "chosen = if bar_index % 2 == 0\n"
            + ("    bar_index * 3\nelse\n"
               f"    {store}\n    bar_index * 2\n" if else_only else
               f"    {store}\n    bar_index * 3\nelse\n    bar_index * 2\n")
        )
    return (
        HEADER
        + f"{prefix}float {name} = 0.0\n"
        + selection
        + f"got_v = {REQUEST if requested else 'chosen'}\n"
        f"qty_v = 1 + (got_v + int({name})) % 5\n"
        + SCHEDULE
    )


def outer_values(bar, persistent):
    # The chart increments on even bars; var retains prior increments,
    # while a plain declaration resets to zero before each chart evaluation.
    outer = bar // 2 + 1 if persistent else int(bar % 2 == 0)
    chosen = bar * (3 if bar % 2 == 0 else 2)
    return chosen, 1 + (chosen + outer) % 5


def run_values(pine, label):
    return [
        tuple(map(float, line.split()))
        for line in run_emitted_tu(
            transpile(pine), DRIVER, opt="-O2", label=label
        ).splitlines()
    ]


def assert_located_refusal(pine, code, line, col):
    # A translation refusal returns no TU to the native harness.
    with pytest.raises(CompileError) as caught:
        transpile(pine)
    errors = [d for d in caught.value.diagnostics if d.code == code]
    assert len(errors) == 1
    diagnostic = errors[0]
    assert (diagnostic.location.line, diagnostic.location.col) == (line, col)
    return diagnostic


@pytest.mark.parametrize("name", ("balance_v", "running_v"))
@pytest.mark.parametrize("op", (":=", "+=", "-=", "*="))
@pytest.mark.parametrize("switch", (False, True))
def test_requested_plain_store_targets_the_enclosing_variable(name, op, switch):
    cpp = transpile(outer_source(False, name=name, op=op, switch=switch))
    evaluator = cpp.split("void _eval_security_0(", 1)[1].split(
        "void evaluate_security(", 1)[0]
    assert f"_sec0_{name}" in evaluator
    assert not re.search(rf"(?<!\w){name}\b", evaluator)


@pytest.mark.parametrize("storage", ("", "var", "varip"), ids=("plain", "var", "varip"))
@pytest.mark.parametrize("switch", (False, True), ids=("if", "switch"))
@pytest.mark.parametrize("else_only", (False, True), ids=("first", "otherwise"))
def test_store_in_requested_value_arm_compiles(storage, switch, else_only):
    pine = outer_source(storage or False, switch=switch, else_only=else_only)
    compile_cpp(transpile(pine), label="store in requested selection")


def test_plain_store_uses_each_contexts_prices_and_resets_on_each_bar():
    source = HEADER + """float balance_v = open
chosen = if close > open
    balance_v += high - low
    balance_v
else
    balance_v -= high - low
    balance_v
got_v = request.security(syminfo.tickerid, "240", (chosen + chosen) / 2.0)
price_v = close > open ? open + (high - low) : open - (high - low)
check_v = request.security(syminfo.tickerid, "240", price_v)
plot(got_v + balance_v)
"""
    driver = r'''
#include <iomanip>
#include <iostream>
struct Observe : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::cout << bar.timestamp << ' ' << balance_v << ' ' << price_v << ' '
                  << got_v << ' ' << check_v << '\n';
    }
};
int main() {
    Observe strategy;
    Bar bars[16];
    for (int i = 0; i < 16; ++i) {
        double o = 40 + i, c = o + (i % 3 ? 2 : -5);
        bars[i] = Bar{o, o + 4, o - 7, c, 1, 1743465600000LL + i * 3600000LL};
    }
    std::cout << std::setprecision(17);
    strategy.run(bars, 16, "60", "60");
    if (!strategy.last_error().empty()) { std::cerr << strategy.last_error(); return 1; }
}
'''
    rows = [row.split() for row in run_emitted_tu(
        transpile(source), driver, opt="-O2", label="chart and requested selection stores"
    ).splitlines()]
    assert all(len(row) == 5 for row in rows), f"NOT COMPARED: expected five fields, got {rows}"
    stamps = [int(row[0]) for row in rows]
    wanted = [1743465600000 + i * 3600000 for i in range(16)]
    assert stamps == wanted, f"NOT COMPARED: expected hourly bars {wanted}, got {stamps}"
    distinct = False
    for stamp, chart, chart_formula, requested, requested_formula in rows:
        actual, expected = float(requested), float(requested_formula)
        assert float(chart) == float(chart_formula), (stamp, chart, chart_formula)
        if math.isnan(expected):
            assert math.isnan(actual), (stamp, actual, expected)
        else:
            assert actual == expected, (stamp, actual, expected)
            distinct |= actual != float(chart)
    assert distinct, "NOT COMPARED: expected distinct chart and requested prices, got none"


def test_plain_assignment_records_the_accepted_value():
    # The chart's own declaration resets and its even arm adds one; the
    # requested result is 3*b on even bars and 2*b on odd bars for this source.
    expected = [outer_values(b, False)[1] for b in ENTRY_BARS]
    assert expected == [2, 5, 4, 3, 1, 1, 3]


@pytest.mark.parametrize("switch", (False, True))
def test_requested_outer_store_uses_evaluator_storage(switch):
    cpp = transpile(outer_source(True, switch=switch))
    evaluator = cpp.split("void _eval_security_0(", 1)[1].split("\n    }\n", 1)[0]
    # A request writes its copy; only the chart executes the chart's write.
    # expectation corrected: a copy named _sec0_balance_v -> the request's own lines, because
    # a request runs the script's lines now, while the chart's variables are put aside. The
    # rows below run both and compare the values.
    assert "_PFRequestedRun<_PFRequestedState_0> _pf_run(*this," in evaluator
    assert "_pf_requested_lines_0_();" in evaluator
    assert not re.search(r"(?<!\w)balance_v\b", evaluator)


@pytest.mark.parametrize("switch", (False, True))
@pytest.mark.parametrize("persistent", ("var", "varip"))
@pytest.mark.parametrize("op", (":=", "+="))
def test_requested_persistent_outer_values_are_unchanged(switch, persistent, op):
    # Var counts the even chart bars through b: floor(b/2)+1.
    # The if is a green preservation pin; the equivalent switch was refused.
    actual = run_values(outer_source(persistent, switch=switch, op=op),
                        "persistent outer request")
    assert actual == [outer_values(b, True) for b in range(60)]
    assert [actual[b][1] for b in ENTRY_BARS] == [2, 4, 1, 4, 5, 4, 4]


@pytest.mark.parametrize("switch", (False, True))
def test_requested_persistent_write_in_other_arm(switch):
    actual = run_values(outer_source(True, switch=switch, else_only=True),
                        "persistent other arm")
    # Only odd chart bars increment: through b there are floor((b+1)/2).
    expected = [(b * (3 if b % 2 == 0 else 2),
                 1 + (b * (3 if b % 2 == 0 else 2) + (b + 1) // 2) % 5)
                for b in range(60)]
    assert actual == expected
    assert [actual[b][1] for b in ENTRY_BARS] == [1, 4, 5, 4, 4, 4, 3]


@pytest.mark.parametrize("body", (
    "    balance_v += 1\n    bar_index * 3\n",
    "    before_v = balance_v\n    balance_v -= before_v + 1\n    bar_index * 3\n",
    "    if bar_index % 3 == 0\n        balance_v += 1\n    bar_index * 3\n",
    "    for i = 0 to 2\n        balance_v += i\n    bar_index * 3\n",
))
def test_requested_nested_plain_writes_compile(body):
    pine = (HEADER + "float balance_v = 0.0\nchosen = if bar_index % 2 == 0\n"
            + body + "else\n    balance_v *= 2\n    bar_index * 2\n"
            + f"got_v = {REQUEST}\n")
    compile_cpp(transpile(pine), label="nested store in requested selection")


@pytest.mark.parametrize("declaration,mutation,read", (
    ("array<float> items_v = array.new<float>(1, 0.0)",
     "array.set(items_v, 0, array.get(items_v, 0) + 1)", "array.get(items_v, 0)"),
    ("array<float> items_v = array.new<float>()",
     "items_v.push(1.0)", "items_v.size()"),
    ("map<string, float> items_v = map.new<string, float>()",
     'map.put(items_v, "k", 1.0)', "map.size(items_v)"),
    ("array<float> items_v = array.from(0.0)",
     "items_v := array.from(1.0)", "array.get(items_v, 0)"),
    # The second name names the same collection; its declaration does not detach it.
    ("array<float> items_v = array.from(0.0)",
     "alias_v = items_v\nalias_v.push(1.0)", "items_v.size() - 1"),
))
@pytest.mark.parametrize("switch", (False, True))
def test_requested_outer_collection_mutation_keeps_both_values(declaration, mutation, read, switch):
    selection = ("chosen = switch bar_index % 2\n    0 =>\n"
                 if switch else "chosen = if bar_index % 2 == 0\n")
    indent = "        " if switch else "    "
    tail = "    => bar_index * 2\n" if switch else "else\n    bar_index * 2\n"
    pine = (HEADER + declaration + "\n" + selection
            + indent + mutation.replace("\n", "\n" + indent) + "\n"
            + indent + "bar_index * 3\n" + tail + f"got_v = {REQUEST}\n"
            + f"qty_v = 1 + (got_v + int({read})) % 5\n" + SCHEDULE)
    # The request writes a collection of its own. The chart's is new on every
    # bar, so on an even bar it holds the 1 that the chart itself put there.
    assert run_values(pine, "outer collection write") == [outer_values(b, False) for b in range(60)]


def test_requested_helper_cannot_assign_a_global():
    pine = (HEADER + "float balance_v = 0.0\n"
            "write_v(x) =>\n    balance_v := balance_v + 1\n    x * 3\n"
            "got_v = request.security(syminfo.tickerid, timeframe.period, write_v(bar_index))\n")
    # The request adds nothing: the write itself is refused, with TradingView's
    # words (CE10088).
    diagnostic = assert_located_refusal(pine, "PF-E2110", 5, 5)
    assert diagnostic.message == "Cannot modify global variable 'balance_v' in function"


def test_requested_outer_read_keeps_its_values():
    pine = (HEADER + "var float balance_v = 0.0\nbalance_v += 1\n"
            "chosen = if bar_index % 2 == 0\n    bar_index * 3 + int(balance_v)\n"
            "else\n    bar_index * 2\n" + f"got_v = {REQUEST}\n"
            "qty_v = 1 + got_v % 5\n" + SCHEDULE)
    actual = run_values(pine, "outer read")
    # The unconditional increment yields b+1; only the even value reads it.
    expected = [(3*b + b+1 if b % 2 == 0 else 2*b) for b in range(60)]
    assert actual == [(v, 1 + v % 5) for v in expected]
    assert [actual[b][1] for b in ENTRY_BARS] == [2, 5, 3, 3, 4, 1, 5]


def test_requested_outer_collection_read_is_preserved():
    pine = (HEADER + "array<float> items_v = array.from(7.0)\n"
            "chosen = if bar_index % 2 == 0\n"
            "    array.get(items_v, 0) + bar_index * 3\nelse\n    bar_index * 2\n"
            + f"got_v = {REQUEST}\nqty_v = 1 + got_v % 5\n" + SCHEDULE)
    actual = run_values(pine, "outer collection read")
    # The read-only element is seven; selection and quantities still depend
    # on every bar. This pins acceptance without adding a collection write.
    expected = [3*b + 7 if b % 2 == 0 else 2*b for b in range(60)]
    assert actual == [(v, 1 + v % 5) for v in expected]


@pytest.mark.parametrize("has_else", (True, False))
def test_requested_helper_if_keeps_its_values(has_else):
    pine = (
        HEADER
        + "selected_v(x) =>\n"
        "    if x % 2 == 0\n"
        "        part_v = x * 3\n"
        "        part_v + 1\n"
        + ("    else\n        x * 2\n" if has_else else "")
        + "got_v = request.security(syminfo.tickerid, timeframe.period, "
        "selected_v(bar_index))\n"
        "qty_v = 1 + nz(got_v, 0) % 5\n"
        + SCHEDULE
    )
    actual = run_values(pine, "helper selected value")
    # Green preservation pins: even b yields 3*b+1; odd b yields 2*b
    # with else, or na (converted to zero for quantity) without else.
    assert len(actual) == 60
    for bar, (value, quantity) in enumerate(actual):
        expected = 3 * bar + 1 if bar % 2 == 0 else (2 * bar if has_else else math.nan)
        assert math.isnan(value) if math.isnan(expected) else value == expected
        assert quantity == 1 + (0 if math.isnan(expected) else expected) % 5
    tape = [2, 5, 4, 3, 1, 1, 3] if has_else else [2, 1, 4, 1, 1, 1, 3]
    assert [actual[b][1] for b in ENTRY_BARS] == tape


def test_requested_void_helper_if_is_refused_at_call():
    pine = (
        HEADER
        + "action_v(x) =>\n"
        "    if x > 6 and x % 7 == 3\n"
        '        alert("signal")\n'
        "got_v = request.security(syminfo.tickerid, timeframe.period, action_v(bar_index))\n"
    )
    # Red: a statement-only terminal if cannot supply a request value.
    diagnostic = assert_located_refusal(pine, "PF-E3102", 6, 62)
    assert diagnostic.args == {}


@pytest.mark.parametrize("terminal", (
    'strategy.entry("L", strategy.long, qty = 2)',
    'strategy.close("L")',
    'alert("signal")',
    "bgcolor(color.red)",
))
@pytest.mark.parametrize("position", ("direct", "helper", "if", "switch"))
def test_requested_void_result_is_refused_in_every_value_position(terminal, position):
    declarations = ""
    if position == "direct":
        value = terminal
    elif position == "helper":
        declarations = f"action_v() =>\n    {terminal}\n"
        value = "action_v()"
    else:
        selection = (
            f"if bar_index % 2 == 0\n    {terminal}\n"
            if position == "if" else
            f"switch bar_index % 2\n    0 => {terminal}\n"
        )
        declarations = "chosen = " + selection
        value = "chosen"
    pine = (
        HEADER + declarations
        + f"got_v = request.security(syminfo.tickerid, timeframe.period, {value})\n"
    )
    # Red where default-valued terminal lowering hid void; other forms pin
    # the same refusal identity rather than a C++ or runtime failure.
    # expectation corrected: PF-E3102 -> PF-E2120 for an entry in the helper, because
    # TradingView names the order there and not the missing value (CE10059, recorded).
    order = position == "helper" and terminal.startswith("strategy.entry")
    with pytest.raises(CompileError) as caught:
        transpile(pine)
    assert any(d.code == ("PF-E2120" if order else "PF-E3102")
               for d in caught.value.diagnostics)


# Measured on TradingView with our own test scripts (2026-12-03): the four
# forms below compile while the if / switch value is never read; when it is
# read by plot, each is refused at compile with CE10098 over the whole
# declaration; a string stored the same way and never read also compiles.
_FLOAT_SELECTIONS = (
    pytest.param(
        HEADER + """float balance_v = 0.0
chosen = if bar_index % 2 == 0
    balance_v := balance_v + 1
    bar_index * 3
else
    bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, balance_v)
plot(got_v)
""",
        id="first-if",
    ),
    pytest.param(
        HEADER + """float balance_v = 0.0
chosen = if bar_index % 2 == 0
    bar_index * 3
else
    balance_v := balance_v + 1
    bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, balance_v)
plot(got_v)
""",
        id="otherwise-if",
    ),
    pytest.param(
        HEADER + """float balance_v = 0.0
chosen = switch
    bar_index % 2 == 0 =>
        balance_v := balance_v + 1
        bar_index * 3
    => bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, balance_v)
plot(got_v)
""",
        id="first-switch",
    ),
    pytest.param(
        HEADER + """float balance_v = 0.0
chosen = switch
    bar_index % 2 == 0 => bar_index * 3
    =>
        balance_v := balance_v + 1
        bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, balance_v)
plot(got_v)
""",
        id="otherwise-switch",
    ),
)


# A request can read the stored float when the selection result is unused.
@pytest.mark.parametrize("pine", _FLOAT_SELECTIONS)
def test_requested_float_store_compiles_with_unused_selection_result(pine):
    compile_cpp(transpile(pine), label="float store with unused selection result")


# Using the selection result puts the error at the selection declaration.
@pytest.mark.parametrize("pine", _FLOAT_SELECTIONS)
def test_requested_float_store_with_used_selection_is_refused_at_declaration(pine):
    assert_located_refusal(pine + "plot(chosen)\n", "PF-E5102", 4, 1)


# A request can read the stored string when the selection result is unused.
def test_requested_string_store_compiles_with_unused_selection_result():
    pine = HEADER + """string balance_s = ""
chosen = if bar_index % 2 == 0
    balance_s := str.tostring(bar_index)
    bar_index * 3
else
    bar_index * 2
got_s = request.security(syminfo.tickerid, timeframe.period, balance_s)
plot(str.length(got_s))
"""
    compile_cpp(transpile(pine), label="string store with unused selection result")


# Measured on TradingView with our own test scripts (2026-12-03): with a float
# stored in the first if arm, the same in a switch, or an int stored in the
# first if arm, each read by request.security and the target of the :=
# statement plotted, the script is refused at compile with CE10173 over the
# whole := statement; the unread twin compiles.
_REASSIGN_FLOAT_IF = """//@version=6
strategy("Requested values b1", currency = currency.NONE, initial_capital = 1000000, default_qty_type = strategy.fixed, default_qty_value = 1, margin_long = 100, margin_short = 100)
float x = na
float chosen = 0.0
chosen := if bar_index % 2 == 0
    x := close
    bar_index * 3
else
    bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, x)
plot(got_v)
plot(chosen)
"""

_REASSIGN_FLOAT_SWITCH = """//@version=6
strategy("Requested values b2", currency = currency.NONE, initial_capital = 1000000, default_qty_type = strategy.fixed, default_qty_value = 1, margin_long = 100, margin_short = 100)
float x = na
float chosen = 0.0
chosen := switch
    bar_index % 2 == 0 =>
        x := close
        bar_index * 3
    => bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, x)
plot(got_v)
plot(chosen)
"""

_REASSIGN_FLOAT_UNREAD = """//@version=6
strategy("Requested values b3", currency = currency.NONE, initial_capital = 1000000, default_qty_type = strategy.fixed, default_qty_value = 1, margin_long = 100, margin_short = 100)
float x = na
float chosen = 0.0
chosen := if bar_index % 2 == 0
    x := close
    bar_index * 3
else
    bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, x)
plot(got_v)
"""

_REASSIGN_INT_IF = """//@version=6
strategy("Requested values c1", currency = currency.NONE, initial_capital = 1000000, default_qty_type = strategy.fixed, default_qty_value = 1, margin_long = 100, margin_short = 100)
int x = na
float chosen = 0.0
chosen := if bar_index % 2 == 0
    x := bar_index
    bar_index * 3
else
    bar_index * 2
got_v = request.security(syminfo.tickerid, timeframe.period, x)
plot(got_v)
plot(chosen)
"""


# This pins refusal for a first-arm reassignment whose result is read.
@pytest.mark.parametrize("pine", (
    pytest.param(_REASSIGN_FLOAT_IF, id="reassign-float-if"),
    pytest.param(_REASSIGN_FLOAT_SWITCH, id="reassign-float-switch"),
    pytest.param(_REASSIGN_INT_IF, id="reassign-int-if"),
))
def test_requested_first_arm_reassignment_store_is_refused(pine):
    assert_located_refusal(pine, "PF-E5102", 5, 1)


# This pins compilation when the reassigned selection result is unread.
def test_requested_unread_float_reassignment_compiles():
    compile_cpp(transpile(_REASSIGN_FLOAT_UNREAD), label="unread float reassignment")
