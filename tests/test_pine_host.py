"""Compile the native Pine host examples and run each standalone test."""

import os
from pathlib import Path
import subprocess

import pytest

from tests import _compile


SOURCES = Path(__file__).with_name("pine_host")


@pytest.fixture(scope="module")
def compiler():
    _compile.skip_if_no_compile_env()
    assert _compile._ENGINE_INC is not None and _compile._COMPILER is not None
    # The fixture config shim and expectation tables live in engine tests.
    return [
        _compile._COMPILER, "-std=c++17", "-O0", "-UNDEBUG", *_compile.STRATEGY_FP_FLAGS,
        "-I", _compile._host_include(),
        "-iquote", _compile._ENGINE_INC.parent / "tests",
        *_compile._include_flags(isolate_headers=True),
    ]


@pytest.fixture(scope="module")
def libraries():
    _compile.skip_if_no_engine_lib()
    assert _compile._ENGINE_INC is not None and _compile._ENGINE_LIB is not None
    return (*_compile._pine_libraries(), _compile._ENGINE_LIB)


def test_native_route_guard(compiler):
    subprocess.run([
        *compiler, "-x", "c++-header", "-fsyntax-only", SOURCES / "l4a_native_route_guard.hpp",
    ], check=True)


def test_strategy_example(compiler, tmp_path):
    subprocess.run([
        *compiler, "-fPIC", "-c", SOURCES / "examples/strategy.cpp", "-o", tmp_path / "strategy.o",
    ], check=True)


# Name every executable explicitly so a missing source fails its own row.
# The three formerly fixture-labelled programs contain their own input bars.
@pytest.mark.parametrize("name", [
    "test_fx_magnified_fill_books_bar_open_factor",
    "test_fx_magnified_fill_after_several_steps",
    "test_fx_magnified_rate_margin_call_at_bar_open",
    "test_fx_magnified_roll_open_fill_new_factor",
    "test_fx_excursion_per_bar_factor",
    "test_fx_magnified_unserved_rate_factor_one",
    "test_fx_close_instant_fill_exit_bar_factor",
    "test_fx_excursion_percent_two_factors",
    "test_pine_trade_samples",
    "test_adapter_drawdown_fill_halt",
    "test_adapter_range_end_relower",
    "test_adapter_risk_relower",
    "test_cabi_pending_call_marks",
    pytest.param("test_carried_pooc_short_margin_state_l4a", marks=pytest.mark.private_fixtures),
    "test_engine_risk_l4a",
    "test_entry_fee_reserve",
    "test_exit_trail_product",
    "test_exit_without_target",
    "test_flat_market_pair_admission",
    "test_high_value_fractional_money_margin_l4a",
    "test_integer_short_margin_state_l4a",
    "test_intraday_cap_auto_close_l4a",
    "test_intraday_loss_after_cover",
    "test_intraday_loss_synth_fill_point",
    "test_intraday_order_session_day_l4a",
    "test_intraday_rollover_chart_tz_l4a",
    "test_intraday_session_quota_machine_l4a",
    "test_issue_1265_inside_bar_own_price",
    "test_l10ak_same_bar_reversal_close",
    "test_l10aq_margin_reissue_liveness",
    "test_l10n_exit_reissue_after_close_all",
    pytest.param("test_l9a_carried_pooc_competing_checkpoint", marks=pytest.mark.private_fixtures),
    "test_l9b_open_marketable_order",
    "test_l9b_open_marketable_shapes",
    "test_l9e_zero_price_presence",
    "test_margin_admission_gate_l4a",
    pytest.param("test_margin_call_1x_long_entry_fill_l4a", marks=pytest.mark.private_fixtures),
    "test_margin_call_gap_open_l4a",
    "test_margin_call_intrabar_chronology_l4a",
    "test_margin_call_l4a",
    "test_margin_call_recorded_ties",
    "test_margin_call_trail_exit_chronology_l4a",
    "test_margin_stop_admission_l4a",
    "test_order_link_host",
    "test_order_link_loop",
    "test_order_link_loss_arrival_off_tick",
    "test_order_link_loss_departure",
    "test_order_link_loss_per_fill",
    "test_pine_cap_boundary_l4a",
    "test_resting_limit_on_tick_fill",
    "test_short_margin_script_state_l4a",
    "test_stop_open_margin_script_state_l4a",
    "test_unbounded_margin_admission_l4a",
])
def test_pine_host(name, compiler, libraries, tmp_path):
    executable = tmp_path / name
    subprocess.run([
        *compiler, SOURCES / f"{name}.cpp", *libraries, "-o", executable,
    ], check=True)
    # The relowering programs use PF_DUMP to print new expectations instead
    # of comparing against their recorded ones.
    env = os.environ.copy()
    env.pop("PF_DUMP", None)
    subprocess.run([executable], cwd=tmp_path, env=env, check=True)


def test_host_registrations(libraries, tmp_path):
    """Run the adapter registrations against the same paired libraries."""
    *pine, engine = libraries
    env = os.environ.copy()
    env.update(CMAKE_PREFIX_PATH=str(engine.parent.parent),
               PINEFORGE_ENGINE_INCLUDE=str(_compile._ENGINE_INC),
               PINEFORGE_HOST_INCLUDE=str(_compile._host_include()),
               PINEFORGE_GENERATED_INCLUDE=str(_compile._GENERATED_INC or _compile._ENGINE_INC),
               PINEFORGE_EIGEN_INCLUDE=str(_compile._EIGEN_INC),
               PINEFORGE_ENGINE_LIB=str(engine), CXX=str(_compile._COMPILER))
    if pine:
        env["CMAKE_LIBRARY_PATH"] = str(pine[0].parent)
    subprocess.run(["cmake", "-S", SOURCES, "-B", tmp_path], check=True, env=env)
    subprocess.run(["cmake", "--build", tmp_path, "--parallel", str(min(8, os.cpu_count() or 1))],
                   check=True, env=env)
    subprocess.run(["ctest", "--output-on-failure", "--no-tests=error"], cwd=tmp_path,
                   check=True, env=env)
