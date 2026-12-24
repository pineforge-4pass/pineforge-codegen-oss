"""Codegen contract for strategy ``calc_on_every_history_tick`` (#598).

A strategy that declares the setting true asks the engine, from its
constructor, to run the script on each history tick of a bar. Between a bar's
executions the engine restores the generated checkpoint, which holds ``var``
state and leaves ``varip`` out. Every constructor states that storage.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp, skip_if_no_compile_env
from tests.test_calc_on_every_history_tick_warning import (
    DECLARED_FALSE_OR_ABSENT, DECLARED_TRUE, ENTRY_BODY,
)


HISTORY_TICKS = "cfg.calc_on_every_history_tick = true;"
VARIP_OUTSIDE_STORE = "cfg.varip_storage = decltype(cfg.varip_storage)::OutsideStore;"
APPLY_CONFIG = "this->configure_pine_strategy(cfg);"

# Each bar opens two pyramided rungs, on the bar's first and second execution,
# and closes them four bars later. A per-bar ``var`` execution count picks the
# rung; a ``varip`` tally counts every execution.
LADDER = '''//@version=6
strategy("Tick ladder", overlay = true, pyramiding = 4, default_qty_type = strategy.fixed, default_qty_value = 1, calc_on_every_history_tick = true)
var int seenBar = -1
var int passCount = 0
varip int tickTally = 0
tickTally += 1
if bar_index != seenBar
    seenBar := bar_index
    passCount := 1
else
    passCount += 1
if bar_index % 10 == 0
    if passCount == 1
        strategy.entry("Rung1", strategy.long, qty = 1)
    if passCount == 2
        strategy.entry("Rung2", strategy.long, qty = 1)
if bar_index % 10 == 4
    strategy.close_all()
'''


def _constructor(cpp: str) -> str:
    # The override setter follows the constructor in every strategy.
    return cpp.split("explicit GeneratedStrategy()", 1)[1].split(
        "void set_strategy_override", 1
    )[0]


@pytest.mark.parametrize("source", DECLARED_TRUE)
def test_declared_true_requests_history_ticks_before_configuring(source):
    ctor = _constructor(transpile(source))
    assert ctor.count(HISTORY_TICKS) == 1
    assert ctor.count(VARIP_OUTSIDE_STORE) == 1
    assert ctor.index(HISTORY_TICKS) < ctor.index(APPLY_CONFIG)
    assert ctor.index(VARIP_OUTSIDE_STORE) < ctor.index(APPLY_CONFIG)


@pytest.mark.parametrize("source", DECLARED_FALSE_OR_ABSENT + [
    pytest.param(
        '//@version=6\nstrategy("Fills", calc_on_order_fills = true)\n' + ENTRY_BODY,
        id="calc-on-order-fills-only",
    ),
    pytest.param(
        '//@version=6\nstrategy("Ticks", calc_on_every_tick = true)\n' + ENTRY_BODY,
        id="calc-on-every-tick-only",
    ),
])
def test_other_declarations_request_no_history_ticks(source):
    ctor = _constructor(transpile(source))
    assert "cfg.calc_on_every_history_tick" not in ctor
    # _varip_state_member_names keeps varip outside every checkpoint.
    assert ctor.count(VARIP_OUTSIDE_STORE) == 1
    assert ctor.index(VARIP_OUTSIDE_STORE) < ctor.index(APPLY_CONFIG)
    # _pf_settings_declared_config() copies the constructor's setting.
    assert transpile(source).count(VARIP_OUTSIDE_STORE) == 2


def test_history_tick_ladder_requests_ticks_and_checkpoints_var_state():
    cpp = transpile(LADDER)
    ctor = _constructor(cpp)
    assert HISTORY_TICKS in ctor
    assert VARIP_OUTSIDE_STORE in ctor
    assert "cfg.pyramiding = 4;" in ctor
    # Restored between a bar's executions: the per-bar count starts again.
    state = cpp.split("struct _PFScriptState {", 1)[1].split("};", 1)[0]
    for member in ("seenBar", "passCount"):
        assert f"GeneratedStrategy::{member})" in state, member
    # Never restored: the tally keeps every execution.
    assert "GeneratedStrategy::tickTally)" not in state


def test_history_tick_ladder_compiles():
    skip_if_no_compile_env()
    compile_cpp(transpile(LADDER), label="calc_on_every_history_tick ladder")
