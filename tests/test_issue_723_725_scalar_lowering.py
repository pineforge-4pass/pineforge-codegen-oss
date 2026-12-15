"""Scalar lowering at lazy reads, branch boundaries and function returns."""

import re
from textwrap import indent

from pineforge_codegen import transpile


HEADER = """//@version=6
strategy("Scalar lowering", overlay = true, initial_capital = 10000, default_qty_type = strategy.fixed, default_qty_value = 0.1)
"""
ORDERS = """if buy
    strategy.entry("Long", strategy.long)
if sell
    strategy.close("Long")
"""


def test_compound_history_advances_before_lazy_operands():
    """#723: the same values as the named series must be written before use."""
    def samples(cpp):
        values = []
        for signal in ("buy", "sell"):
            assignment = re.search(rf"^ +{signal} = (.+);$", cpp, re.M)
            assert assignment, signal
            read = re.search(r"\b(\w+)\[(?:1|\(int\)\(1\))\]", assignment[1])
            assert read, assignment[1]
            member = read[1]
            before = cpp[:assignment.start()]
            write = re.search(
                rf"if \(history_advances_new_bar\(\)\) {member}\.push\((.+)\);",
                before,
            )
            assert write, assignment[1]
            assert f"else {member}.update({write[1]});" in before
            assert cpp.count(f"{member}.push(") == 1
            values.append(write[1])
        return values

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
        expected = samples(transpile(control + ORDERS))
        assert samples(transpile(prefix + inline + ORDERS)) == expected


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
