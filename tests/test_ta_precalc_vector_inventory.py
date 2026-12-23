"""Pins for the static TA precalc vectors and the host-switchable read.

An eligible expression reads a vector filled by ``precalculate()``.
The host can switch to the live calculation:

    (_use_precalc ? _precalc_X[bar_index_] : (history_advances_new_bar() ? X.compute(...) : X.recompute(...)))

Direct declarations step the indicator on the bar, except when preparation
must still check the source. Those declarations read the prepared value too.
"""

import re

import pytest

from pineforge_codegen import transpile


HEADER = '//@version=6\nstrategy("precalc inventory")\n'
DECLARATION = re.compile(
    r"^[ \t]*std::vector<(?P<type>[A-Za-z_][A-Za-z_0-9:]*)>[ \t]+(?P<name>_precalc_\w+);[ \t]*$",
    re.MULTILINE,
)

NO_SITE = '''flag = close > open
if flag
    strategy.entry("L", strategy.long)
'''

ONE_SITE = '''flag = close > ta.sma(close, 14)
if flag
    strategy.entry("L", strategy.long)
'''

THREE_SITES = '''fast = close > ta.sma(close, 14)
mid = close > ta.sma(close, 50)
slow = close > ta.sma(close, 200)
if fast and mid and slow
    strategy.entry("L", strategy.long)
'''

MACD_SITE = '''[macdLine, signalLine, histLine] = ta.macd(close, 12, 26, 9)
if macdLine > signalLine
    strategy.entry("L", strategy.long)
'''

CROSSOVER_SITE = '''blocked = not ta.crossover(close, open)
if blocked
    strategy.entry("L", strategy.long)
'''


def inventory(body):
    """The generated C++ and the ``(element type, member)`` of every precalc vector declaration."""
    cpp = transpile(HEADER + body)
    return cpp, [(found["type"], found["name"]) for found in DECLARATION.finditer(cpp)]


def fallback_read(name):
    """The read of ``name`` with the same arguments to ``compute`` and to ``recompute``."""
    member = name[len("_precalc_"):]
    return re.compile(
        r"\(_use_precalc \? " + re.escape(name) + r"\[bar_index_\] : "
        + r"\(history_advances_new_bar\(\) \? " + re.escape(member) + r"\.compute\((?P<arguments>[^\n]*?)\) : "
        + re.escape(member) + r"\.recompute\((?P=arguments)\)\)\)"
    )


@pytest.mark.parametrize(("body", "count"), [(NO_SITE, 0), (ONE_SITE, 1), (THREE_SITES, 3)])
def test_one_double_vector_member_per_static_single_value_site(body, count):
    cpp, declared = inventory(body)
    assert [kind for kind, _name in declared] == ["double"] * count
    assert len({name for _kind, name in declared}) == count
    assert "    bool _use_precalc = false;" in cpp


def test_only_the_expression_in_a_mixed_script_has_a_vector():
    cpp, declared = inventory(
        "plain = ta.sma(close, 3)\n"
        "combined = plain + ta.sma(close, 3)\n"
        "plot(combined)\n"
    )
    # Identical calls in source order: only the second goes through the expression reader.
    assert declared == [("double", "_precalc__ta_sma_2")]
    assert "_precalc__ta_sma_1" not in cpp
    assert "_ta_sma_1.compute(current_bar_.close)" in cpp
    assert "_ta_sma_1.recompute(current_bar_.close)" in cpp
    replay = cpp.split("void precalculate(", 1)[1].split("\n    }", 1)[0]
    assert "_ta_sma_1" not in replay
    assert "_precalc__ta_sma_2[i] = _ta_sma_2.compute(bars[i].close);" in replay
    assert fallback_read(declared[0][1]).search(cpp)


@pytest.mark.parametrize(("body", "member"), [
    ("float x = ta.sma(close, 3)\nplot(x[1])\n", "_ta_sma_1"),
    ("int x = ta.highestbars(high, 3)\nplot(x)\n", "_ta_highestbars_1"),
    (MACD_SITE, "_ta_macd_1"),
    # expectation corrected: a vector for each bar -> none, because the first value of a var is
    # worked out on one bar only. It is the same value.
    ("var x = ta.sma(close, 3)\nplot(x)\n", "_ta_sma_1"),
    ("varip x = ta.sma(close, 3)\nplot(x)\n", "_ta_sma_1"),
])
def test_direct_declarations_need_no_precalculation(body, member):
    cpp, declared = inventory(body)
    assert not declared
    assert f"{member}.compute(" in cpp
    assert f"{member}.recompute(" in cpp
    assert "precalculate(" not in cpp
    assert "_use_precalc = true" not in cpp
    assert "(void)bars; (void)n; (void)allow_precalculation;" in cpp


@pytest.mark.parametrize("setting", ["calc_on_order_fills", "calc_on_every_tick"])
def test_repeated_bar_callbacks_keep_the_live_average(setting):
    cpp = transpile(
        f'//@version=6\nstrategy("repeated callbacks", {setting}=true)\n'
        "average = ta.sma(close[1], 3)\nplot(average)\n"
    )
    # A second visit on the same bar replaces the open sample.
    assert "history_advances_new_bar() ? _ta_sma_1.compute(" in cpp
    assert " : _ta_sma_1.recompute(" in cpp
    assert "_precalc__ta_sma_1" not in cpp


@pytest.mark.parametrize("statement", [
    "float x = na\nx := ta.sma(close, 3)",
    "x = ta.sma(close, 3)[1]",
    "x = ta.sma(close, 3) + 0",
])
def test_expression_readers_keep_their_vector(statement):
    cpp, declared = inventory(statement + "\nplot(x)\n")
    assert declared == [("double", "_precalc__ta_sma_1")]
    assert fallback_read(declared[0][1]).search(cpp)


@pytest.mark.parametrize("source", [
    "str.tonumber(str.substring(str.tostring(close), 0))",
    "close[close > open ? 1 : 0]",
])
def test_checked_source_keeps_its_preparation_error_without_a_second_step(source):
    # A checked source operation can stop preparation before the first callback.
    # When it succeeds, the declaration must consume that prepared result.
    cpp, declared = inventory(f"x = ta.ema({source}, 3)\nplot(x)\n")
    assert declared == [("double", "_precalc__ta_ema_1")]
    assert "_use_precalc ? _precalc__ta_ema_1[bar_index_] :" in cpp


def test_a_crossover_site_declares_a_bool_vector():
    _cpp, declared = inventory(CROSSOVER_SITE)
    assert [kind for kind, _name in declared] == ["bool"]


@pytest.mark.parametrize("body", [ONE_SITE, THREE_SITES, CROSSOVER_SITE])
def test_every_static_site_read_keeps_the_host_switchable_fallback(body):
    cpp, declared = inventory(body)
    assert declared
    for _kind, name in declared:
        assert fallback_read(name).search(cpp), f"{name} is read without the _use_precalc fallback"
