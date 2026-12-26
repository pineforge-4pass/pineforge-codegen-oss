"""Micro-contract for helper-local ``var`` inside ``request.security``.

The N=2 matrix crosses the two independent semantics that previously hid one
another: persistent declaration (plain/``var``) and history use (none/``[1]``).
All four cells request two-minute bars over one-minute input. Over history,
each requested bar is evaluated once. In a live run the first minute shows
an open bar and the second recomputes it, making a missing rollback visible.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests import _compile as compile_env
from tests._numeric_expected import integer_to_double


_N2_MATRIX = """//@version=6
strategy("security helper var N2")

f00(float src) =>
    float state = src
    state := state + 1.0
    state

f10(float src) =>
    var float state = src
    state += 1.0
    state

f01(float src) =>
    float state = src
    state := nz(state[1], 0.0) + 1.0
    state

f11(float src) =>
    var float state = src
    state := nz(state[1], 0.0) + 1.0
    state

out00 = request.security(syminfo.tickerid, "2", f00(close), lookahead=barmerge.lookahead_on)
out10 = request.security(syminfo.tickerid, "2", f10(close), lookahead=barmerge.lookahead_on)
out01 = request.security(syminfo.tickerid, "2", f01(close), lookahead=barmerge.lookahead_on)
out11 = request.security(syminfo.tickerid, "2", f11(close), lookahead=barmerge.lookahead_on)
"""


_CONCORDANCE_SHAPE = """//@version=6
strategy("Concordance helper-local var probe")
int almaLen = 9
int sdLen = 9
float almaFactor = 1.5

f_alma_sig(float src) =>
    float alma = ta.alma(src, almaLen, 0.85, 4.0)
    float dev = ta.stdev(src, sdLen)
    float upper = alma + almaFactor * dev
    float lower = alma - almaFactor * dev
    float prevUpper = nz(upper[1], upper)
    float prevLower = nz(lower[1], lower)
    upper := upper < prevUpper or src[1] > prevUpper ? upper : prevUpper
    lower := lower > prevLower or src[1] < prevLower ? lower : prevLower
    var int dir = 0
    dir := src > upper ? 1 : src < lower ? -1 : nz(dir[1], 0)
    [dir, alma]

[sig15, alma15] = request.security(syminfo.tickerid, "15", f_alma_sig(close[1]), lookahead=barmerge.lookahead_off)
[sig60, alma60] = request.security(syminfo.tickerid, "60", f_alma_sig(close[1]), lookahead=barmerge.lookahead_off)
[sig240, alma240] = request.security(syminfo.tickerid, "240", f_alma_sig(close[1]), lookahead=barmerge.lookahead_off)
[sigD, almaD] = request.security(syminfo.tickerid, "D", f_alma_sig(close[1]), lookahead=barmerge.lookahead_off)
plot(sig15 + sig60 + sig240 + sigD + alma15 + alma60 + alma240 + almaD)
"""


_FOUR_BOOL_TUPLE_SHAPE = """//@version=6
strategy("generic four bool tuple")
classify(float src) =>
    [src > 1.0, src < 0.0, src >= 2.0, src == 3.0]

[isPositive, isNegative, isAtLeastTwo, isThree] = request.security(syminfo.tickerid, "1", classify(close), barmerge.gaps_off, barmerge.lookahead_off)
outPositive = isPositive ? 1 : 0
outNegative = isNegative ? 1 : 0
outAtLeastTwo = isAtLeastTwo ? 1 : 0
outThree = isThree ? 1 : 0
plot(outPositive + outNegative + outAtLeastTwo + outThree)
"""


def _eval_body(cpp: str, sec_id: int, next_sec_id: int | None) -> str:
    start = cpp.index(f"void _eval_security_{sec_id}(")
    marker = (
        f"void _eval_security_{next_sec_id}("
        if next_sec_id is not None
        else "void evaluate_security("
    )
    return cpp[start:cpp.index(marker, start)]


def _series_key(body: str) -> str:
    # Where another function has a history of the same name, the key ends in the
    # number of this one.
    match = re.search(
        r'_security_helper_series_\["([^"@]+_state(?:__pfhist\d+)?)"\]\.size\(\)', body)
    assert match is not None, body
    return match.group(1)


def test_n2_matrix_emits_distinct_plain_var_history_and_rollback_cells():
    cpp = transpile(_N2_MATRIX)
    cell00 = _eval_body(cpp, 0, 1)
    cell10 = _eval_body(cpp, 1, 2)
    cell01 = _eval_body(cpp, 2, 3)
    cell11 = _eval_body(cpp, 3, None)

    # 00: an ordinary non-history temporary remains a scalar local.
    assert "_security_helper_series_" not in cell00

    # 10: var forces requested-context persistence even without an explicit
    # history read. The first bar's close is provisional until confirmed;
    # new bars carry state, and recomputations roll back before incrementing.
    key10 = _series_key(cell10)
    seed10 = f"{key10}@var_seed"
    assert f'_security_helper_series_["{seed10}"].push(bar.close);' in cell10
    assert (
        f'if (_security_helper_series_["{key10}"].size() == 1) '
        f'_security_helper_series_["{seed10}"].update(bar.close);'
    ) in cell10
    assert (
        f'_security_helper_series_["{key10}"].push('
        f'_security_helper_series_["{key10}"][0]);'
    ) in cell10
    assert (
        f'_security_helper_series_["{key10}"].size() > 1 '
        f'? _security_helper_series_["{key10}"][1] '
        f': _security_helper_series_["{seed10}"][0]'
    ) in cell10

    # 01: a plain history-bearing local keeps its established per-slot
    # declaration recomputation behavior and never gains var seed state.
    key01 = _series_key(cell01)
    assert "@var_seed" not in cell01
    assert f'_security_helper_series_["{key01}"].push(bar.close);' in cell01
    assert f'_security_helper_series_["{key01}"].update(bar.close);' in cell01
    assert f'_security_helper_series_["{key01}"][1]' in cell01

    # 11: the target shape composes persistence, rollback, and [1] recurrence.
    key11 = _series_key(cell11)
    assert f"{key11}@var_seed" in cell11
    assert f'_security_helper_series_["{key11}"][1]' in cell11


def _find_engine_library() -> Path | None:
    explicit = os.environ.get("PINEFORGE_ENGINE_LIB")
    if explicit:
        path = Path(explicit).expanduser().resolve()
        return path if path.is_file() else None
    if compile_env._ENGINE_INC is None:
        return None
    root = compile_env._ENGINE_INC.parent
    candidates: list[Path] = []
    for pattern in ("build*/lib/libpineforge.a", "build*/lib/libpineforge.dylib"):
        candidates.extend(sorted(root.glob(pattern)))
    return candidates[0].resolve() if candidates else None


def _compile_and_run(cpp_source: str) -> str:
    compile_env.skip_if_no_compile_env()
    engine_lib = _find_engine_library()
    if engine_lib is None:
        pytest.skip("built libpineforge not found; set PINEFORGE_ENGINE_LIB")

    compiler = compile_env._COMPILER
    engine_inc = compile_env._ENGINE_INC
    eigen_inc = compile_env._EIGEN_INC
    assert compiler is not None and engine_inc is not None and eigen_inc is not None

    with tempfile.TemporaryDirectory(prefix="pineforge-security-var-") as tmp:
        cpp_path = Path(tmp) / "matrix.cpp"
        exe_path = Path(tmp) / "matrix"
        cpp_path.write_text(cpp_source)
        cmd = [
            compiler,
            "-std=c++17",
            "-O0",
            *compile_env.STRATEGY_FP_FLAGS,
            "-I", str(engine_inc),
            "-I", str(eigen_inc),
        ]
        if compile_env._GENERATED_INC is not None:
            cmd += ["-I", str(compile_env._GENERATED_INC)]
        cmd += [str(cpp_path), str(engine_lib), "-pthread", "-o", str(exe_path)]
        built = subprocess.run(cmd, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError(
                "security helper-var runtime probe failed to link\n"
                + "\n".join((built.stderr or built.stdout).splitlines()[:80])
            )
        ran = subprocess.run([str(exe_path)], capture_output=True, text=True)
        if ran.returncode != 0:
            raise AssertionError(
                f"security helper-var runtime probe exited {ran.returncode}\n"
                f"stdout:\n{ran.stdout}\nstderr:\n{ran.stderr}"
            )
        return ran.stdout


def test_n2_matrix_runtime_evaluates_final_buckets_without_double_mutating_var_state():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 60000},
        Bar{3.0, 3.0, 3.0, 3.0, 1.0, 120000},
        Bar{4.0, 4.0, 4.0, 4.0, 1.0, 180000},
    };
    strategy.run(bars, 4, "1", "1");
    std::cout << strategy.out00 << " " << strategy.out10 << " "
              << strategy.out01 << " " << strategy.out11 << "\n";
    return 0;
}
"""
    values = tuple(float(value) for value in _compile_and_run(transpile(_N2_MATRIX) + driver).split())
    # On the default final-bucket path, f10's first final bucket closes at 2
    # (not the first 1m bar's close of 1); each two-minute final bucket adds
    # one: 2 -> 3 -> 4.
    assert values == (5.0, 4.0, 2.0, 2.0)


def _run_n2_matrix_observed(
    run: str = compile_env.HISTORY_RUN,
) -> tuple[dict[int, list[tuple[int, bool, float, float]]], tuple[float, ...]]:
    driver = run + r"""
#include <iomanip>
#include <iostream>
struct N2Observer : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        double value = 0.0;
        if (sec_id == 0) value = _req_sec_0;
        else if (sec_id == 1) value = _req_sec_1;
        else if (sec_id == 2) value = _req_sec_2;
        else if (sec_id == 3) value = _req_sec_3;
        else return;
        std::cout << "eval " << sec_id << ' ' << bar.timestamp << ' ' << complete
                  << ' ' << bar.close << ' ' << value << '\n';
    }
};
int main() {
    std::cout << std::setprecision(17);
    N2Observer strategy;
    Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 60000},
        Bar{3.0, 3.0, 3.0, 3.0, 1.0, 120000},
        Bar{4.0, 4.0, 4.0, 4.0, 1.0, 180000},
    };
    if (!run_bars(strategy, bars, 4, "1", "1")) {
        std::cerr << strategy.last_error();
        return 1;
    }
    std::cout << "final " << strategy.out00 << ' ' << strategy.out10 << ' '
              << strategy.out01 << ' ' << strategy.out11 << '\n';
    return 0;
}
"""
    by_sec: dict[int, list[tuple[int, bool, float, float]]] = {0: [], 1: [], 2: [], 3: []}
    final: tuple[float, ...] | None = None
    for line in _compile_and_run(transpile(_N2_MATRIX) + driver).splitlines():
        parts = line.split()
        if parts[0] == "eval":
            assert len(parts) == 6 and parts[3] in ("0", "1"), line
            by_sec[int(parts[1])].append(
                (int(parts[2]), parts[3] == "1", float(parts[4]), float(parts[5]))
            )
        elif parts[0] == "final":
            assert len(parts) == 5, line
            final = tuple(float(v) for v in parts[1:])
        else:
            raise AssertionError(f"unexpected observer line: {line!r}")
    assert final is not None
    return by_sec, final


def test_n2_matrix_runtime_recomputes_provisional_bars_with_lookahead_projection_off():
    # In a live run, four 1m bars (closes 1, 2, 3, 4) form two 2m bars (opens 0 and
    # 120000): f00 evaluates close + 1 -> (2, 3, 4, 5); f10 seeds provisionally
    # at 1 -> 2 on bar 0, rolls back to confirmed seed 2 -> 3 on bar 1, carries
    # 3 -> 4 on bar 2, and rolls back to 3 -> 4 on bar 3 without double-mutating;
    # f01 and f11 read nz(state[1], 0) + 1 -> (1, 1, 2, 2) across provisional
    # and completed recomputes.
    by_sec, final = _run_n2_matrix_observed(compile_env.LIVE_RUN)
    assert by_sec == {
        0: [
            (0, False, 1.0, 2.0),
            (0, True, 2.0, 3.0),
            (120000, False, 3.0, 4.0),
            (120000, True, 4.0, 5.0),
        ],
        1: [
            (0, False, 1.0, 2.0),
            (0, True, 2.0, 3.0),
            (120000, False, 3.0, 4.0),
            (120000, True, 4.0, 4.0),
        ],
        2: [
            (0, False, 1.0, 1.0),
            (0, True, 2.0, 1.0),
            (120000, False, 3.0, 2.0),
            (120000, True, 4.0, 2.0),
        ],
        3: [
            (0, False, 1.0, 1.0),
            (0, True, 2.0, 1.0),
            (120000, False, 3.0, 2.0),
            (120000, True, 4.0, 2.0),
        ],
    }
    assert final == (5.0, 4.0, 2.0, 2.0)


def test_n2_matrix_runtime_default_without_option_evaluates_final_buckets_only():
    # Over history the same four requests see only the two completed bars
    # (closes 2 and 4).
    by_sec, final = _run_n2_matrix_observed()
    assert by_sec == {
        0: [(0, True, 2.0, 3.0), (120000, True, 4.0, 5.0)],
        1: [(0, True, 2.0, 3.0), (120000, True, 4.0, 4.0)],
        2: [(0, True, 2.0, 1.0), (120000, True, 4.0, 2.0)],
        3: [(0, True, 2.0, 1.0), (120000, True, 4.0, 2.0)],
    }
    assert final == (5.0, 4.0, 2.0, 2.0)


def test_concordance_tuple_helper_shape_composes_offsets_and_compiles():
    cpp = transpile(_CONCORDANCE_SHAPE)
    for sec_id in range(4):
        assert re.search(
            rf"std::tuple<double, double> _req_sec_{sec_id}\s*=",
            cpp,
        )
        assert f'_sec{sec_id}_f_alma_sig_' in cpp
    # f(close[1]) plus src[1] must become close[2], represented by the HTF
    # history series at offset 1. It must never subscript the scalar read.
    assert re.search(r'_sec0_hist_close\[1\]', cpp)
    assert not re.search(r'_sec\d+_hist_close\[\d+\]\[', cpp)
    compile_env.compile_cpp(cpp, label="concordance-security-helper-var")


def test_helper_parameter_history_declares_direct_and_composed_bar_series():
    src = """//@version=6
strategy("security helper parameter history")
f(float src) =>
    src[1]
direct = request.security(syminfo.tickerid, "2", f(close))
composed = request.security(syminfo.tickerid, "2", f(close[0]))
plot(direct + composed)
"""
    cpp = transpile(src)
    assert "Series<double> _sec0_hist_close" in cpp
    assert "Series<double> _sec1_hist_close" in cpp
    assert "_req_sec_0 = _sec0_hist_close[0];" in cpp
    assert "_req_sec_1 = _sec1_hist_close[0];" in cpp
    assert "_sec0_hist_close.push(bar.close);" in cpp
    assert "_sec1_hist_close.push(bar.close);" in cpp
    compile_env.compile_cpp(cpp, label="security-helper-parameter-history")


def test_helper_parameter_history_samples_derived_bar_series():
    """Two-minute requested bars with closes 3,6,9,12,15: [1] is na,4,7,10,13."""
    import math

    src = """//@version=6
strategy("security helper expression history")
f(float src) =>
    src[1]
out = request.security(syminfo.tickerid, "2", f(close + 1.0))
"""
    driver = r"""
#include <iostream>
struct TwoMinuteObserver : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (sec_id == 0 && complete) std::cout << _req_sec_0 << '\n';
    }
};
int main() {
    TwoMinuteObserver strategy;
    Bar bars[] = {
        Bar{3.0, 3.0, 3.0, 3.0, 1.0, 0},
        Bar{6.0, 6.0, 6.0, 6.0, 1.0, 120000},
        Bar{9.0, 9.0, 9.0, 9.0, 1.0, 240000},
        Bar{12.0, 12.0, 12.0, 12.0, 1.0, 360000},
        Bar{15.0, 15.0, 15.0, 15.0, 1.0, 480000},
    };
    strategy.run(bars, 5, "2", "2");
    return 0;
}
"""
    values = [float(value) for value in _compile_and_run(transpile(src) + driver).split()]
    assert len(values) == 5
    assert math.isnan(values[0])
    assert values[1:] == [4.0, 7.0, 10.0, 13.0]


def test_helper_parameter_history_index_binding_matches_declaration_prepass():
    src = """//@version=6
strategy("security helper bound history index")
f(float src, int offset) =>
    src[offset]
current = request.security(syminfo.tickerid, "2", f(close, 0))
previous = request.security(syminfo.tickerid, "2", f(close, 1))
plot(current + previous)
"""
    cpp = transpile(src)
    assert "Series<double> _sec0_hist_close" not in cpp
    assert "_req_sec_0 = bar.close;" in cpp
    assert "Series<double> _sec1_hist_close" in cpp
    assert "_req_sec_1 = _sec1_hist_close[0];" in cpp
    compile_env.compile_cpp(cpp, label="security-helper-bound-history-index")


def test_helper_local_varip_is_admitted_on_the_historical_protocol():
    # Since the runtime request contexts lowering, a requested helper's varip
    # state is admitted: a requested bar is evaluated once, when it completes,
    # the historical protocol on which varip and var keep the same state.
    # (The refusal this row replaces came from the build that kept only var.)
    src = """//@version=6
strategy("varip admitted")
f(float src) =>
    varip float state = src
    state += 1.0
    state
out = request.security(syminfo.tickerid, "2", f(close))
"""
    cpp = transpile(src)
    assert "_security_helper_series_" in cpp
    compile_env.compile_cpp(cpp, label="security-helper-varip")


# Recorded, not computed (2026-11-05): what the released build (codegen v1.10.0 at
# 47f0e8a5 on engine v1.10.0 at 59f98ba8) returns after each of the five two-minute bars
# (closes 3, 6, 9, 12, 15) for four forms of the same running count: a top-level
# ``var float state = close`` with ``state += 1.0`` and the same with ``varip``
# (no request.security at all), the requested accumulator ``ta.cum(1.0)`` (1, 2,
# 3, 4, 5, plus the first close 3.0), and the requested helper below with ``var``
# (the release refuses a requested helper's ``varip``, PF-E3027). All four
# returned this list. Three of the forms have no helper state and the fourth is
# the release's lowering, not the one these rows test, so the list is an oracle
# the lowering under test did not produce.
RELEASE_RUNNING_COUNT = [4.0, 5.0, 6.0, 7.0, 8.0]


@pytest.mark.parametrize("kind", ["var", "varip"])
def test_helper_local_persistent_state_counts_requested_bars(kind):
    """Closes 3,6,9,12,15 on two-minute requested bars. The state starts at the
    first requested bar's close (3.0) and adds 1.0 once per requested bar, so
    the requested value is 4,5,6,7,8: a persistent variable evaluated once per
    requested bar, on historical bars for ``var`` and ``varip`` alike. The
    expected list is RELEASE_RUNNING_COUNT, recorded from the released build
    for forms that do not go through this lowering (see above)."""
    src = f"""//@version=6
strategy("persistent helper state")
f(float src) =>
    {kind} float state = src
    state += 1.0
    state
out = request.security(syminfo.tickerid, "2", f(close))
"""
    driver = r"""
#include <iostream>
struct TwoMinuteObserver : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (sec_id == 0 && complete) std::cout << _req_sec_0 << '\n';
    }
};
int main() {
    TwoMinuteObserver strategy;
    Bar bars[] = {
        Bar{3.0, 3.0, 3.0, 3.0, 1.0, 0},
        Bar{6.0, 6.0, 6.0, 6.0, 1.0, 120000},
        Bar{9.0, 9.0, 9.0, 9.0, 1.0, 240000},
        Bar{12.0, 12.0, 12.0, 12.0, 1.0, 360000},
        Bar{15.0, 15.0, 15.0, 15.0, 1.0, 480000},
    };
    strategy.run(bars, 5, "2", "2");
    return 0;
}
"""
    values = [float(value) for value in _compile_and_run(transpile(src) + driver).split()]
    assert values == RELEASE_RUNNING_COUNT


@pytest.mark.parametrize("seed,op", [
    ("bar_index", "+"), ("time", "+"), ("time", "-"), ("time", "*"),
])
def test_nullable_integer_state_and_history_are_doubles(seed, op):
    cpp = transpile(f"""//@version=6
strategy("Integer history")
previous() =>
    var int stamp = {seed}
    stamp {op}= 1
    if bar_index > 0
        stamp := na
    stamp[1]
var int saved = bar_index == 0 ? 9007199254740991 : na
if bar_index > 0
    saved := na
prior = saved[1]
requested = request.security(syminfo.tickerid, "2", previous())
plot(na(prior) ? requested : prior)
""")
    # A whole number that can be na is held as a double, on the chart and in a
    # request (quirk 9 in docs/reference/known-codegen-quirks.md). It holds this
    # one exactly.
    assert "Series<double> saved" in cpp
    assert "saved.push(na<double>());" in cpp
    assert "? (9007199254740991) : (na<double>())" in cpp
    assert "saved.update(na<double>());" in cpp
    assert "Series<int64_t> saved" not in cpp
    assert "Series<double>> _security_helper_series_;" in cpp
    assert "this->_security_helper_series_ = decltype(this->_security_helper_series_){};" in cpp
    assert "_security_helper_series_int_" not in cpp
    body = _eval_body(cpp, 0, None)
    (key,) = set(re.findall(r'_security_helper_series_\["([^"@]+_stamp)"\]', body))
    ref = f'_security_helper_series_["{key}"]'
    assert f'_security_helper_series_["{key}@var_seed"].push(' in body
    assert f"{ref}.update(({ref}[0] {op} 1));" in body
    assert f"{ref}.update(na<double>());" in body
    # The function gives a double, and so does its call.
    assert f"_req_sec_0 = {integer_to_double(integer_to_double(ref + '[1]'))};" in body


def test_string_helper_local_var_state_keeps_string_storage():
    # TradingView keeps a helper's string state per requested context
    # (tests/test_e2e_security_helper_string_state.py replays its tape).
    src = """//@version=6
strategy("string var")
f() =>
    var string state = "seed"
    state
out = request.security(syminfo.tickerid, "2", f())
plot(out == "seed" ? 1 : 0)
"""
    cpp = transpile(src)
    assert '_security_helper_series_str_["' in _eval_body(cpp, 0, None)
    assert "std::string _req_sec_0 = na<std::string>();" in cpp
    compile_env.compile_cpp(cpp, label="security-helper-string-var")


def _requested_values(source: str) -> list[float]:
    """What the script's request gives on five bars of two minutes, which close
    at 2, 1, 3, 1 and 5."""
    closes = (2.0, 1.0, 3.0, 1.0, 5.0)
    bars = ", ".join(
        f"Bar{{{close}, {close}, {close}, {close}, 1.0, {index * 60_000}LL}}"
        for index, close in enumerate(close for close in closes for _ in range(2)))
    driver = r"""
#include <iostream>
struct Observer : GeneratedStrategy {
    void evaluate_security(int sec_id, const Bar& bar, bool complete) override {
        GeneratedStrategy::evaluate_security(sec_id, bar, complete);
        if (complete) std::cout << _req_sec_0 << ' ';
    }
};
int main() {
    Observer strategy;
    Bar bars[] = {BARS};
    strategy.run(bars, 10, "1", "1");
    return strategy.last_error().empty() ? 0 : 1;
}
""".replace("BARS", bars)
    return [float(value) for value in _compile_and_run(transpile(source) + driver).split()]


# An array that a function keeps: tests/test_requested_function_writes.py.
@pytest.mark.parametrize("lines", (
    pytest.param("""    var matrix<float> state = matrix.new<float>(1, 1, 0.0)
    state.set(0, 0, state.get(0, 0) + 1.0)
    state.get(0, 0)
""", id="matrix"),
    pytest.param("""    var map<string, float> state = map.new<string, float>()
    state.put("n", nz(state.get("n")) + 1.0)
    state.get("n")
""", id="map"),
))
def test_a_helper_keeps_a_collection_from_bar_to_bar(lines):
    # It is made on the first of the five bars, and each of them adds 1.
    assert _requested_values(
        f'//@version=6\nstrategy("collection var")\nf() =>\n{lines}'
        'value = request.security(syminfo.tickerid, "2", f())\n') == [1.0, 2.0, 3.0, 4.0, 5.0]


@pytest.mark.parametrize("functions", (
    pytest.param("""stateful(float src) =>
    var float state = src
    state += 1.0
    state
outer(float src) =>
    float out = 0.0
    if src > 1.0
        out := stateful(src)
    out
""", id="in_the_function_that_is_called"),
    pytest.param("""outer(float src) =>
    float out = 0.0
    if src > 1.0
        var float state = src
        state += 1.0
        out := state
    out
""", id="in_the_arm"),
))
def test_a_call_behind_a_condition_keeps_its_var_over_the_bars_that_skip_it(functions):
    src = ('//@version=6\nstrategy("conditional nested helper var")\n' + functions
           + 'value = request.security(syminfo.tickerid, "2", outer(close))\n')
    # Recorded on TradingView: behind a condition a function's ``var`` moves
    # only on the requested bars that reach the call. The first of these five
    # bars starts it at 2, and the first, third and fifth each add 1. The same
    # ``var`` written in the arm is reached on the same bars.
    assert _requested_values(src) == [3.0, 0.0, 4.0, 0.0, 5.0]


def test_a_helpers_var_is_given_its_first_value_once():
    # ``stateful`` runs on the first bar alone, and gives 1 there.
    src = """//@version=6
strategy("persistent initializer nested helper")
stateful() =>
    var float state = 0.0
    state += 1.0
    state
outer() =>
    var float captured = stateful()
    captured
value = request.security(syminfo.tickerid, "2", outer())
"""
    assert _requested_values(src) == [1.0] * 5


def test_security_tuple_helpers_support_arbitrary_numeric_arity_and_bindings():
    src = """//@version=6
strategy("numeric tuple arity")
pair(float src) =>
    [src, 2]
quad(float src) =>
    float shifted = src + 1.0
    [src, shifted, 3, src + 3.0]
[p0, p1] = request.security(syminfo.tickerid, "2", pair(close))
[q0, q1, q2, q3] = request.security(syminfo.tickerid, "2", quad(close))
plot(p0 + p1 + q0 + q1 + q2 + q3)
"""
    cpp = transpile(src)

    # Preserve the established two-element representation while extending the
    # same double-coercing storage contract to larger numeric tuples.
    assert re.search(r"std::tuple<double, double> _req_sec_0\s*=", cpp)
    assert re.search(
        r"std::tuple<double, double, double, double> _req_sec_1\s*=",
        cpp,
    )
    # Expression-only helper parameters and multi-statement helper locals are
    # both lowered in the requested context; neither source identifier may
    # leak into the generated evaluator as an undeclared C++ name.
    body0 = _eval_body(cpp, 0, 1)
    body1 = _eval_body(cpp, 1, None)
    # expectation corrected: the close alone made a double -> each part made one, because a
    # tuple of a request is one place, and what can be missing before the first requested
    # bar is a double (docs/reference/known-codegen-quirks.md, 9). A whole number, 2 or 3
    # here, is one exactly.
    price = integer_to_double("bar.close")

    def whole(number: int) -> str:
        return integer_to_double(integer_to_double(f"(double)({number})"))

    assert f"_req_sec_0 = std::make_tuple({price}, {whole(2)});" in body0
    shifted, = re.findall(
        r"double (_sec1_quad_\d+_shifted) = \(bar\.close \+ 1\.0\);",
        body1,
    )
    assert (f"_req_sec_1 = std::make_tuple({price}, {integer_to_double(shifted)}, "
            f"{whole(3)}, {integer_to_double('(bar.close + 3.0)')});") in body1
    compile_env.compile_cpp(cpp, label="security-helper-numeric-tuple-arity")


def test_security_tuple_helper_numeric_arity_executes_natively():
    src = """//@version=6
strategy("numeric tuple runtime")
quad(float src) =>
    float shifted = src + 1.0
    [src, shifted, 3, src + 3.0]
[a, b, c, d] = request.security(syminfo.tickerid, "1", quad(close))
outA = a
outB = b
outC = c
outD = d
plot(outA + outB + outC + outD)
"""
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 60000},
        Bar{3.0, 3.0, 3.0, 3.0, 1.0, 120000},
    };
    strategy.run(bars, 3, "1", "1");
    std::cout << strategy.outA << " " << strategy.outB << " "
              << strategy.outC << " " << strategy.outD << "\n";
    return 0;
}
"""
    values = tuple(
        float(value)
        for value in _compile_and_run(transpile(src) + driver).split()
    )
    assert values == (3.0, 4.0, 3.0, 6.0)


def test_security_tuple_helper_types_mixed_elements_per_element():
    # TradingView returns any mix of scalars; each element keeps its family
    # (tests/test_e2e_security_helper_tuple_elements.py replays the tapes).
    src = """//@version=6
strategy("mixed tuple")
f(float src) =>
    string tag = "value"
    [src, tag]
[value, tag] = request.security(syminfo.tickerid, "2", f(close))
plot(tag == "value" ? value : 0.0)
"""
    cpp = transpile(src)
    assert re.search(r"std::tuple<double, std::string> _req_sec_0\s*=", cpp)
    compile_env.compile_cpp(cpp, label="security-helper-float-string-tuple")


def test_security_tuple_helper_types_mixed_numeric_bool_shape():
    src = """//@version=6
strategy("mixed tuple")
f(float src) =>
    [src, src > 1.0, src + 2.0]
[a, b, c] = request.security(syminfo.tickerid, "2", f(close))
plot(b ? a : c)
"""
    cpp = transpile(src)
    assert re.search(
        r"std::tuple<double, bool, double> _req_sec_0 = "
        r"std::tuple<double, bool, double>\{na<double>\(\), false, na<double>\(\)\};",
        cpp,
    )
    compile_env.compile_cpp(cpp, label="security-helper-float-bool-tuple")


def test_security_tuple_helper_keeps_a_color_as_a_color():
    src = """//@version=6
strategy("number and color tuple")
f(float src) =>
    [src, color.red]
[value, tone] = request.security(syminfo.tickerid, "2", f(close))
"""
    cpp = transpile(src)
    assert re.search(
        r"std::tuple<double, int64_t> _req_sec_0 = "
        r"std::tuple<double, int64_t>\{na<double>\(\), na<int64_t>\(\)\};",
        cpp,
    )
    compile_env.compile_cpp(cpp, label="security-helper-float-color-tuple")


def test_security_tuple_helper_supports_generic_four_bool_shape():
    cpp = transpile(_FOUR_BOOL_TUPLE_SHAPE)
    assert re.search(
        r"std::tuple<bool, bool, bool, bool> _req_sec_0\s*=\s*"
        r"std::tuple<bool, bool, bool, bool>\{false, false, false, false\};",
        cpp,
    )
    # expectation corrected: the tuple as the function gives it -> each part of it taken as a
    # bool, because a part goes to the type of its place, and a bool that is missing is false
    # (docs/reference/support-contracts.md).
    body = _eval_body(cpp, 0, None)
    assert "_req_sec_0 = ([&]() { auto _pf_raw = (std::make_tuple(" in body
    assert re.findall(r"auto _pf_bool_v = \(std::get<(\d)>\(_pf_raw\)\);", body) == list("0123")
    assert body.count("is_na(_pf_bool_v) ? false : (_pf_bool_v != 0)") == 4
    assert re.search(r"bool isPositive\s*=", cpp)
    assert re.search(r"bool isNegative\s*=", cpp)
    assert re.search(r"bool isAtLeastTwo\s*=", cpp)
    assert re.search(r"bool isThree\s*=", cpp)
    compile_env.compile_cpp(cpp, label="security-helper-generic-bool-tuple")


def test_security_tuple_helper_generic_bool_values_execute_natively():
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 60000},
    };
    strategy.run(bars, 2, "1", "1");
    std::cout << strategy.outPositive << " " << strategy.outNegative << " "
              << strategy.outAtLeastTwo << " " << strategy.outThree << "\n";
    return 0;
}
"""
    values = tuple(
        int(value)
        for value in _compile_and_run(
            transpile(_FOUR_BOOL_TUPLE_SHAPE) + driver
        ).split()
    )
    assert values == (1, 0, 1, 0)


def test_program_security_tuple_assign_writes_members_for_udf_reads():
    src = """//@version=6
strategy("program tuple member routing")
pair() =>
    [true, false, true, false]
[b0, b1, b2, b3] = request.security(syminfo.tickerid, "1", pair())
read() =>
    b0
out = read() ? 1 : 0
plot(out)
"""
    cpp = transpile(src)
    assert "auto [b0, b1, b2, b3] = _req_sec_0;" not in cpp
    match = re.search(r"auto (_tuple_result_\d+) = _req_sec_0;", cpp)
    assert match is not None
    temp = match.group(1)
    assert f"b0 = std::get<0>({temp});" in cpp
    assert f"b1 = std::get<1>({temp});" in cpp
    assert f"b2 = std::get<2>({temp});" in cpp
    assert f"b3 = std::get<3>({temp});" in cpp
    assert "return b0;" in cpp
    compile_env.compile_cpp(cpp, label="program-security-tuple-member-routing")


def test_program_security_tuple_assign_member_value_executes_natively():
    src = """//@version=6
strategy("program tuple member runtime")
pair() =>
    [true, false, true, false]
[b0, b1, b2, b3] = request.security(syminfo.tickerid, "1", pair())
read() =>
    b0
out = read() ? 1 : 0
plot(out)
"""
    driver = r"""
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    Bar bars[] = {
        Bar{1.0, 1.0, 1.0, 1.0, 1.0, 0},
        Bar{2.0, 2.0, 2.0, 2.0, 1.0, 60000},
    };
    strategy.run(bars, 2, "1", "1");
    std::cout << strategy.out << "\n";
    return 0;
}
"""
    value = int(
        _compile_and_run(transpile(src) + driver).strip()
    )
    assert value == 1


def test_callable_tuple_assign_keeps_lexical_structured_binding():
    src = """//@version=6
strategy("callable tuple lexical routing")
pair() =>
    [1.0, 2.0]
readPair() =>
    [left, right] = pair()
    left + right
out = readPair()
plot(out)
"""
    cpp = transpile(src)
    assert "auto [left, right] = pair();" in cpp
    assert not re.search(r"left = std::get<0>\(", cpp)
    assert not re.search(r"right = std::get<1>\(", cpp)
    compile_env.compile_cpp(cpp, label="callable-tuple-lexical-routing")
