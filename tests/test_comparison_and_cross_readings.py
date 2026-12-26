"""Finite comparisons and the two samples supplied to a crossing."""

import re

import pytest

from pineforge_codegen import transpile, transpile_full
from tests._checked_ta_cpp import with_long_comparisons
from tests.test_na_relational_lowering import _float_cmp


_HEADER = '//@version=6\nstrategy("Distances")\n'
_OPS = ("==", "!=", "<", ">", "<=", ">=")
_SETTINGS = ("overlay", "calc_on_order_fills", "calc_on_every_tick",
             "process_orders_on_close", "use_bar_magnifier", "fill_orders_on_standard_ohlc")


@pytest.mark.parametrize("base", ["0.1", "1.0", "100.0", "3000.0"])
@pytest.mark.parametrize("offset, expected", [
    # Compare base + offset with base. Only the absolute distance matters.
    ("-1.1e-10", (False, True, True, False, True, False)),   # -11 < -10 units of 1e-11
    ("-9e-11",   (True, False, False, False, True, True)),   # |-9| <= 10
    ("+9e-11",   (True, False, False, False, True, True)),   # |+9| <= 10
    ("+1.1e-10", (False, True, False, True, False, True)),   # +11 > +10
])
def test_folded_strategy_settings_use_an_absolute_distance(base, offset, expected):
    # Six boolean settings expose all six folded results in one translation.
    settings = ", ".join(
        f"{key}=({base} {offset}) {op} {base}"
        for key, op in zip(_SETTINGS, _OPS, strict=True)
    )
    source = f'//@version=6\nstrategy("Distances", {settings})\nplot(close)\n'
    params = transpile_full(source)["strategyParams"]
    actual = tuple(params.get(key) for key in _SETTINGS)
    assert actual == expected, (
        f"{base} {offset} versus {base}, {_OPS}: expected {expected}, actual {actual}"
    )


@pytest.mark.parametrize("left, right, expected", [
    # Symbols selected by ==, !=, <, >, <= and >=, in that order.
    ("100.00000000009", "100.0", "A B B B A A"),  # +9e-11 is within 1e-10.
    ("100.00000000011", "100.0", "B A B A B A"),  # +11e-11 is above it.
    ("100.0", "100.00000000011", "B A A B A B"),  # -11e-11 is below it.
])
def test_discovered_feeds_follow_the_emitted_registration_conditions(left, right, expected):
    body = f'level = input.float({left}, "Level")\n'
    body += "".join(
        f'price{i} = request.security(level {op} {right} ? "SYNTH:A" : "SYNTH:B", "60", close)\n'
        for i, op in enumerate(_OPS)
    )
    total = " + ".join(f"price{i}" for i in range(len(_OPS)))
    trade = f'if not na({total})\n    strategy.entry("L", strategy.long)\n'
    result = transpile_full(_HEADER + body + trade)
    expected_symbols = [f"SYNTH:{letter}" for letter in expected.split()]
    actual = [entry["symbol"].get("value") for entry in result["requests"]]
    assert actual == expected_symbols, f"{_OPS}: expected {expected_symbols}, actual {actual}"
    registrations = [line.strip() for line in with_long_comparisons(result["cpp"]).splitlines()
                     if "const std::string _pf_symbol =" in line]
    assert len(registrations) == len(_OPS), f"expected {_OPS}, actual {registrations}"
    for op, line in zip(_OPS, registrations, strict=True):
        assert _float_cmp(line, op), f"expected {op} with distance <= 1e-10, actual {line}"


@pytest.mark.parametrize("body, op", [
    ("float n = 0.0\nif close > open\n    n := 1.0\n", ">"),
    ("float n = 0.0\nwhile close < open\n    n := 1.0\n    break\n", "<"),
    ("n = switch\n    close >= open => 1.0\n    => 0.0\n", ">="),
    ('n = request.security(syminfo.tickerid, "60", close <= open ? 1.0 : 0.0)\n', "<="),
    ("points = array.from(close, open)\n"
     "n = array.get(points, 0) != array.get(points, 1) ? 1.0 : 0.0\n", "!="),
    ("cells = matrix.new<float>(1, 1, close)\n"
     "n = matrix.get(cells, 0, 0) == open ? 1.0 : 0.0\n", "=="),
], ids=["if", "while", "switch-guard", "request", "array-elements", "matrix-element"])
def test_guards_and_element_reads_use_the_float_operator(body, op):
    cpp = with_long_comparisons(transpile(_HEADER + body + "plot(n)\n"))
    actual = [line.strip() for line in cpp.splitlines()
              if any(part in line for part in ("current_bar_.close", "bar.close", "points", "cells"))]
    assert _float_cmp(cpp, op), f"expected {op} with |left - right| <= 1e-10, actual {actual}"


@pytest.mark.parametrize("name, kind", [
    ("crossover", "Crossover"), ("crossunder", "Crossunder"), ("cross", "Cross"),
])
@pytest.mark.parametrize("operands, values", [
    ("close, open", "{bar}.close, {bar}.open"),
    # At close = open = 1, multiplying by 1 + 2**-52 moves one double step.
    ("close * 1.0000000000000002, open", "({bar}.close * 1.0000000000000002), {bar}.open"),
    ("close, open * 1.0000000000000002", "{bar}.close, ({bar}.open * 1.0000000000000002)"),
])
def test_cross_receives_both_unrounded_samples_on_one_member(name, kind, operands, values):
    cpp = transpile(_HEADER + f"hit = not ta.{name}({operands})\nplot(hit ? 0 : 1)\n")
    # Equal bars must reach the same member that saw the last unequal pair.
    members = re.findall(rf"ta::{kind} (_ta_{name}_\w+);", cpp)
    assert len(members) == 1, f"expected one ta::{kind} member, actual {members}"
    member, = members
    live = values.format(bar="current_bar_")
    replay = values.format(bar="bars[i]")
    expected = (f"history_advances_new_bar() ? {member}.compute({live})"
                f" : {member}.recompute({live})")
    actual = [line.strip() for line in cpp.splitlines() if f"{member}.compute(" in line]
    assert any(expected in line for line in actual), f"expected {expected}, actual {actual}"
    cached = f"_precalc_{member}[i] = {member}.compute({replay});"
    assert cached in actual, f"expected {cached}, actual {actual}"
