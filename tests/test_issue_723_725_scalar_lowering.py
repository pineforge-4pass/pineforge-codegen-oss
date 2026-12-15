"""Scalar lowering at lazy reads, branch boundaries and function returns."""

import re
from textwrap import indent

import pytest

from pineforge_codegen import transpile


HEADER = """//@version=6
strategy("Scalar lowering", overlay = true, initial_capital = 10000, default_qty_type = strategy.fixed, default_qty_value = 0.1)
"""
ORDERS = """if buy
    strategy.entry("Long", strategy.long)
if sell
    strategy.close("Long")
"""


def _samples_before(cpp, signal):
    """Return the values written before the signal, in history read order."""
    assignment = re.search(rf"^ +{signal} = (.+);$", cpp, re.M)
    assert assignment, signal
    members = re.findall(r"\b(\w+)\[(?:1|\(int\)\(1\))\]", assignment[1])
    assert members, assignment[1]
    before = cpp[:assignment.start()]
    values = []
    for member in members:
        write = re.search(
            rf"if \(history_advances_new_bar\(\)\) {member}\.push\((.+)\);",
            before,
        )
        assert write, assignment[1]
        assert f"else {member}.update({write[1]});" in before
        assert len(re.findall(rf"\b{member}\.push\(", cpp)) == 1
        values.append(write[1])
    return values


def test_compound_history_advances_before_lazy_operands():
    """#723: the same values as the named series must be written before use."""
    prefix = HEADER + "ma = ta.sma(close, 20)\n"
    for below, buy, sell in (
        ("close < ma", "close > ma and below[1]", "close < ma and above[1]"),
        ("close - ma", "close > ma and below[1] < 0", "close < ma and above[1]"),
        ("close < ma", "close > ma ? below[1] : false", "close >= ma ? false : above[1]"),
        ("close < ma", "close > ma or above[1]", "close < ma or below[1]"),
        ("-close", "close > ma and below[1] < 0", "close < ma and above[1]"),
        ("close > ma ? close : ma", "close > ma and below[1] < close", "close < ma and above[1]"),
    ):
        signals = f"buy = {buy}\nsell = {sell}\n"
        control = prefix + f"below = {below}\nabove = close > ma\n" + signals
        inline = signals.replace("below[1]", f"({below})[1]").replace(
            "above[1]", "(close > ma)[1]"
        )
        expected = transpile(control + ORDERS)
        actual = transpile(prefix + inline + ORDERS)
        for signal in ("buy", "sell"):
            assert _samples_before(actual, signal) == _samples_before(expected, signal)


@pytest.mark.parametrize(("expression", "producer"), [
    ("(f(close) > 0)[1]", r"\bf(?:_cs\d+)?\(current_bar_\.close\)"),
    ("(close > ma[2])[1]", r"\bma\[2\]"),
], ids=["local-state", "nested-history"])
def test_nonpure_compound_history_stays_in_lazy_operand(expression, producer):
    """#723: the comparison and its history write still run only on demand."""
    cpp = transpile(HEADER + """f(float x) =>
    var float total = 0.0
    total += x
    total
ma = ta.sma(close, 20)
take = close > open
""" + f"buy = take and {expression}\nsell = not buy\n" + ORDERS)
    body = cpp.split("void on_source_bar(", 1)[1]
    before, result = body.split("buy = ", 1)
    assert not re.search(r"_hist_call_\d+\.(?:push|update)\(", before)
    assert not re.search(producer, before)
    rhs = result.splitlines()[0].split(" && ", 1)[1]
    assert re.search(producer, rhs)
    assert re.search(
        r"(_hist_call_\d+)\.push\(_hv\); else \1\.update\(_hv\); "
        r".*return \1\[\(int\)\(1\)\];", rhs,
    )


def test_both_ternary_histories_advance_before_selection():
    """#723: the two different comparisons must each be saved before buy."""
    prefix = HEADER + "ma = ta.sma(close, 20)\n"
    orders = "sell = not buy\n" + ORDERS
    control = transpile(prefix + """below = close < ma
obelow = open < ma
buy = close > ma ? below[1] : obelow[1]
""" + orders)
    inline = transpile(prefix + "buy = close > ma ? (close < ma)[1] : (open < ma)[1]\n" + orders)
    expected = _samples_before(control, "buy")
    assert len(expected) == 2 and expected[0] != expected[1], (
        f"NOT COMPARED: expected two distinct comparisons, found {expected}"
    )
    assert _samples_before(inline, "buy") == expected


def test_shadowing_branch_declaration_sets_outer_scalar():
    """#724: both branches must deliver the same price as a bare expression."""
    averages = "fast = ta.sma(close, 10)\nslow = ta.sma(close, 30)\n"
    orders = """if close > level
    strategy.entry("Long", strategy.long)
if close < level
    strategy.close("Long")
"""

    def strategy(selection, in_function):
        if in_function:
            body = selection.replace("fast", "f").replace("slow", "s")
            return (HEADER + "pick(f, s) =>\n" + indent(body, "    ")
                    + "    level\n" + averages + "level = pick(fast, slow)\n" + orders)
        return HEADER + averages + selection + orders

    for selection in (
        "level = if fast > slow\n    slow * 0.99\nelse\n    slow * 1.01\n",
        "level = switch\n    fast > slow => slow * 0.99\n    => slow * 1.01\n",
    ):
        for in_function in (False, True):
            control = transpile(strategy(selection, in_function))
            prices = re.findall(r"^ +level = (.+ \* .+);$", control, re.M)
            assert len(prices) == 2, f"NOT COMPARED: expected two branch prices, found {prices}"
            shadow = selection.replace("slow *", "level = slow *")
            cpp = transpile(strategy(shadow, in_function))
            assert "level = level;" not in cpp
            for price in prices:
                assert cpp.count(price) == 1, price


def test_block_int_preserves_timestamp_returns_and_wide_literals():
    """#725: keep the millisecond width from the producer to the comparison."""
    loop = """for i = 0 to 0
    int t0 = {value}
    if time == t0
        strategy.entry("Long", strategy.long)
    if time == t0 + 3600000
        strategy.close("Long")
"""
    calendar = ('timestamp("UTC", year(time, "UTC"), month(time, "UTC"), '
                'dayofmonth(time, "UTC"), hh, 0)')
    iso = 'timestamp("2024-02-01T00:00:00Z")'
    for value in (calendar.replace("hh", "8"), iso, "time"):
        control = transpile(HEADER + loop.format(value=value))
        assert "int64_t t0 = " in control

    for signature, value, call in (
        ("day_open(int hh)", calendar, "day_open(8)"),
        ("start_ts()", iso, "start_ts()"),
    ):
        cpp = transpile(HEADER + f"{signature} =>\n    {value}\n" + loop.format(value=call))
        assert f"int64_t {signature}" in cpp
        assert f"int64_t t0 = {call};" in cpp

    for block in (loop, loop.replace("for i = 0 to 0", "if close > open")):
        cpp = transpile(HEADER + block.format(value="1700000000000"))
        assert "int64_t t0 = " in cpp
        assert "t0 = 1700000000000;" in cpp


def test_sibling_block_int_width_follows_its_own_declaration():
    """#725: the later epoch must not widen the earlier block's counter."""
    cpp = transpile(HEADER + """if close > open
    int slot = 7
    if bar_index == slot
        strategy.entry("Long", strategy.long)
if close < open
    int slot = 1700000000000
    if time >= slot
        strategy.close("Long")
""")
    # Follow each store back to its declaration without assuming which
    # binding keeps the authored name or how the other one is renamed.
    for value, width in (("7", "int"), ("1700000000000", "int64_t")):
        store = re.search(rf"^ +(\w+) = {value};$", cpp, re.M)
        assert store, value
        assert re.search(rf"^ +{width} {store[1]} = 0;$", cpp, re.M), (value, width, store[1])


def test_block_timestamp_does_not_widen_outer_simple_argument():
    """#725: the call outside the block uses the outer integer, not the epoch."""
    body = """keep(simple int value) => value
int amount = 7
if close > open
    int amount = time
result = keep(amount)
"""
    cpp = transpile(HEADER + body)
    assert "int amount = 0;" in cpp
    assert re.search(r"^ +amount = 7;$", cpp, re.M)
    store = re.search(r"^ +(\w+) = current_bar_\.timestamp;$", cpp, re.M)
    assert store and store[1] != "amount"
    assert re.search(rf"^ +int64_t {store[1]} = 0;$", cpp, re.M)
    assert re.search(r"\bkeep\((?:amount|7)\)", cpp)

    # The original literal can be inlined. A later write of the same value
    # prevents folding so we can check which member the call actually reads.
    unfolded = transpile(HEADER + body + "amount := 7\n")
    assert "int amount = 0;" in unfolded
    assert "keep(amount)" in unfolded


def _member_for_store(cpp, value):
    """Follow a literal store in the bar body to the member it writes."""
    members, body = cpp.split("void on_source_bar(", 1)
    store = re.search(rf"^ +(\w+) = {re.escape(value)};$", body, re.M)
    assert store, value
    declaration = re.search(rf"^    (int64_t|int|double|bool) {store[1]} = ", members, re.M)
    assert declaration, (value, store[1])
    return store[1], declaration[1]


@pytest.mark.parametrize(("body", "first_value", "first_type"), [
    pytest.param("""if bar_index == 0
    int {first} = 1
    if {first} > 0
        strategy.close("A")
bool take = if bar_index == 1
    int {second} = 3000000000
    {second} > 0
else
    false
if take
    strategy.entry("A", strategy.long)
""", "1", "int", id="selection-initializer"),
    pytest.param("""if bar_index == 0
    {first} = #336699
if bar_index == 1
    int {second} = 3000000000
    if {second} > 0
        strategy.entry("A", strategy.long)
""", "0xff336699LL", "int64_t", id="packed-color"),
])
def test_block_member_width_matches_distinct_bindings(body, first_value, first_type):
    """#725: a later wide store must survive even when the first binding is unrelated."""
    def widths(first, second):
        cpp = transpile(HEADER + body.format(first=first, second=second))
        return tuple(_member_for_store(cpp, value)[1] for value in (first_value, "3000000000"))

    control = widths("earlier", "later")
    assert control == (first_type, "int64_t")
    assert widths("n", "n") == control


@pytest.mark.parametrize(("first", "second", "stores", "types", "shared"), [
    ("int n = 3000000000", "int n = 1", ("3000000000", "1"), ("int64_t", "int"), False),
    ("n = #336699", "float n = 1.5", ("0xff336699LL", "1.5"), ("double", "double"), True),
    ("n = #336699", "bool n = true", ("0xff336699LL", "true"), ("int64_t", "bool"), False),
])
def test_block_members_share_only_when_both_values_fit(first, second, stores, types, shared):
    cpp = transpile(HEADER + f"if close > open\n    {first}\nif close < open\n    {second}\n")
    left, right = (_member_for_store(cpp, value) for value in stores)
    assert (left[1], right[1]) == types
    assert (left[0] == right[0]) == shared


def test_wide_store_in_selection_survives_another_selection():
    """Neither declaration is reached by the statement-block renamer."""
    cpp = transpile(HEADER + """bool take = if close > open
    int n = 3000000000
    n > 0
else
    false
bool exitNow = if close < open
    int n = 1
    n > 0
else
    false
if take
    strategy.entry("A", strategy.long)
if exitNow
    strategy.close("A")
""")
    assert _member_for_store(cpp, "3000000000")[1] == "int64_t"
