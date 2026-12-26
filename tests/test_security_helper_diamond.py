"""A diamond of pure helpers in a request.security payload is spelled once.

``f1(x) => f0(x) + f0(x)``, ``f2(x) => f1(x) + f1(x)``, ...: the evaluator
inlines each helper call on the requested bar, and every prepass walked, and
the builder spelled, the leaf once per call path -- 2**22 copies for 22
levels, so the ``diamond.pine`` case ran for minutes (the
analyzer's map-history validation and the known-value spelling of a global
walked the same paths). A call of a pure helper (one expression over its
parameters, the requested bar's fields and literals, through operators and
such calls) on arguments of that kind holds nothing a prepass collects, so
the walks stop at it, and one the evaluator reaches again with the same
arguments reads the value its first reach computed, once its inlined text is
long, where the evaluator opens (``_security_share_pure_call``).

The values do not change: each level doubles the one below it, exactly, so
the 22-level payload is 2**22 times its leaf, bar for bar, which the replay
compares with the spelled-out product on the requested bar.
"""

from __future__ import annotations

import math
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pineforge_codegen.codegen.security as security_module
from pineforge_codegen import transpile
from pineforge_codegen.codegen.helpers import is_emitter_temporary
from pineforge_codegen.codegen.types import TypeInferer
from tests._e2e import (
    Build, build_strategy_library, chart_feed_head, per_bar_mismatches, run_strategy,
    skip_unless_e2e_env,
)
from tests._made_chart import LOT
from tests._security_tapes import replay
from tests.test_long_chain_work import _calls

REPO_ROOT = Path(__file__).resolve().parent.parent


def _diamond(prefix: str, depth: int, leaf: str) -> list[str]:
    lines = [f"{prefix}0(x) => {leaf}"]
    lines += [f"{prefix}{i}(x) => {prefix}{i - 1}(x) + {prefix}{i - 1}(x)"
              for i in range(1, depth + 1)]
    return lines


def _script(payload: str, depth: int = 22, leaf: str = "x + 1") -> str:
    return "\n".join([
        "//@version=6",
        'strategy("diamond")',
        *_diamond("f", depth, leaf),
        f"method m(float x) => f{depth}(x)",
        f'v = request.security(syminfo.tickerid, "60", {payload})',
        "if v > close",
        '    strategy.entry("L", strategy.long)',
        "",
    ])


def _evaluator(cpp: str) -> str:
    body = cpp[cpp.index("void _eval_security_0"):]
    return body[:body.index("\n    }\n")]


def test_a_22_level_diamond_transpiles_in_seconds():
    # Run the probe in a process of its own and allow it to finish even when
    # a build takes longer.
    probe = (
        "import sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        f"sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        "from test_security_helper_diamond import _script\n"
        "from pineforge_codegen import transpile\n"
        "for payload in ('f22(close)', 'nz(close.m())'):\n"
        "    print(len(transpile(_script(payload))))\n"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                          text=True)
    assert proc.returncode == 0, proc.stderr
    sizes = [int(line) for line in proc.stdout.split()]
    assert len(sizes) == 2 and max(sizes) < 60_000, sizes


def test_a_diamond_of_whole_numbers_asks_about_each_level_once():
    # Every read asks whether its number can be missing. A time is never
    # missing, which only the leaf says: the question goes down to it.
    short, long = (
        _calls(_script(f"f{depth}(time)", depth=depth), TypeInferer._whole_number_parts)
        for depth in (6, 12)
    )
    assert 0 < long < 8 * short


def test_each_level_adds_a_share_of_a_value_not_a_copy():
    small = transpile(_script("f10(close)", depth=10))
    large = transpile(_script("f20(close)", depth=20))
    # The leaf's copies doubled per level; a value of a few hundred
    # characters every few levels instead.
    assert len(large) - len(small) < 4_000
    body = _evaluator(large)
    assert body.count("const auto _pf_shared_0_") >= 4
    assert body.count("(bar.close + 1)") == 16


def test_a_pure_call_reached_once_keeps_its_inline_text():
    # Other arguments, a short text, or an argument the prepasses must see
    # (a TA call): the payload inlines each call as every earlier build did.
    for payload in ("g(close) + g(open)", "g(close) + g(close)",
                    "g(ta.sma(close, 3)) + g(ta.sma(close, 3))"):
        cpp = transpile("\n".join([
            "//@version=6", 'strategy("once")', "g(x) => x * 2 - open",
            f'v = request.security(syminfo.tickerid, "60", {payload})',
            "if v > close", '    strategy.entry("L", strategy.long)', "",
        ]))
        assert "_pf_shared_" not in cpp, payload


def test_a_call_reading_more_than_its_arguments_is_not_shared():
    # A global (on the chart's terms or the requested bar's), history or a
    # TA call inside the helper: its prepasses and inlining are unchanged.
    for leaf in ("x + g", "x + close[1]", "x + ta.sma(close, 3)"):
        cpp = transpile("\n".join([
            "//@version=6", 'strategy("impure")', "g = close * 2",
            *_diamond("f", 8, leaf),
            'v = request.security(syminfo.tickerid, "60", f8(close))',
            "if v > close", '    strategy.entry("L", strategy.long)', "",
        ]))
        assert "_pf_shared_" not in cpp, leaf


def test_a_script_name_spelled_like_a_lambda_is_escaped():
    assert is_emitter_temporary("_pf_shared_0_0")
    cpp = transpile(_script("f12(close) + _pf_shared_0_0", depth=12).replace(
        "method m", "_pf_shared_0_0 = high\nmethod m"))
    assert "_pf_shared_0_0 = high" not in cpp
    assert "const auto _pf_shared_0_0 = " in _evaluator(cpp)


# The sizing is declared so that the run books the entry every half hour
# that the counts below expect: at TradingView's Pine v6 defaults for an
# omitted initial_capital / default_qty_type / default_qty_value (100% of
# equity, test_e2e_strategy_defaults) v6's 100% margin
# refuses the entries whose fill price rose above the price they were sized
# at, and the payloads are compared on fewer exits.
PROBE = "\n".join([
    "//@version=6",
    'strategy("PF diamond payload", overlay = true, initial_capital = 1000000, '
    'default_qty_type = strategy.fixed, default_qty_value = 1)',
    *_diamond("f", 22, "x * 2 - open"),
    *_diamond("g", 16, "x > open ? x - open : open - x"),
    "method m(float x) => f22(x)",
    'a = request.security(syminfo.tickerid, "60", f22(close))',
    'b = request.security(syminfo.tickerid, "60", nz(close.m(), -1))',
    'r = request.security(syminfo.tickerid, "60", 4194304 * (close * 2 - open))',
    'c = request.security(syminfo.tickerid, "240", g16(close) + 1)',
    'cr = request.security(syminfo.tickerid, "240", 65536 * math.abs(close - open) + 1)',
    "s(x) => na(x) ? \"na\" : str.tostring(x)",
    'm = minute(time, "UTC")',
    "if m == 0 or m == 30",
    '    strategy.entry("L", strategy.long)',
    "if m == 15 or m == 45",
    '    strategy.close("L", comment = s(a) + "|" + s(b) + "|" + s(r) + "|" + s(c) + "|" + s(cr))',
    "",
])


def test_the_diamond_payloads_are_their_spelled_out_products(tmp_path):
    engine = skip_unless_e2e_env()
    exits = replay(engine, tmp_path, {"diamond": Build(PROBE)},
                   syminfo_metadata={"qty_step": LOT})["diamond"]
    # Every exit the probe spells (the run's last close, at the end of the
    # feed, has no comment).
    comments = [comment for comment in exits.values() if comment]
    assert len(comments) > 300
    finite = 0
    for comment in comments:
        a, b, r, c, cr = comment.split("|")
        assert a == r and b == r and c == cr, comment
        finite += r != "na" and cr != "na"
    assert finite > 300


# The kinds of value a shared call can hold: a price (sums of a product, so
# rounding matters), one that is missing when the requested bar falls, a whole
# number that stays inside 32 bits, a time and a condition. They are read by
# the arms of a condition, by the request itself, by a built-in function and
# by an indicator.
SHARED_CALLS = "\n".join([
    "//@version=6",
    'strategy("Shared calls")',
    "rises(x) => x > open",
    *_diamond("f", 6, "(x - open) * 0.1"),
    *_diamond("g", 6, "x > open ? x - open : na"),
    *_diamond("n", 6, "x > open ? 1 : -1"),
    *_diamond("t", 6, "x - 1"),
    'arm = request.security(syminfo.tickerid, "60", rises(close) ? f6(high) : f6(low))',
    'bare = request.security(syminfo.tickerid, "60", g6(close))',
    'filled = request.security(syminfo.tickerid, "240", nz(g6(close), -1))',
    'whole = request.security(syminfo.tickerid, "60", n6(close))',
    'stamp = request.security(syminfo.tickerid, "60", t6(time))',
    'average = request.security(syminfo.tickerid, "60", ta.ema(f6(close), 5))',
    "plot(arm)",
    *(f"// @pf-trace {name}={name}"
      for name in ("arm", "bare", "filled", "whole", "stamp", "average")),
    "",
])


def test_sharing_a_call_changes_no_value(tmp_path, monkeypatch):
    # The same script with every call shared, with the long ones shared, as
    # always, and with none shared.
    code = {}
    for name, limit in (("every", 0),
                        ("long", security_module._SECURITY_SHARED_CALL_MIN_CHARS),
                        ("none", 1 << 30)):
        monkeypatch.setattr(security_module, "_SECURITY_SHARED_CALL_MIN_CHARS", limit)
        code[name] = transpile(SHARED_CALLS)
    shared = {name: cpp.count("const auto _pf_shared_") for name, cpp in code.items()}
    assert shared["every"] > shared["long"] > shared["none"] == 0, shared

    engine = skip_unless_e2e_env()
    feed = chart_feed_head(engine, tmp_path, 2000)
    traces = {}
    for name, cpp in code.items():
        workdir = tmp_path / name
        workdir.mkdir()
        build_strategy_library(cpp, workdir)
        _, traces[name], _ = run_strategy(engine, workdir, feed, None, name, trace=True)
    for name in ("every", "long"):
        _, mismatched, first = per_bar_mismatches(
            traces[name], traces["none"], (name, "none"))
        assert mismatched == 0, first
    # All six have values to compare, and one of them is missing on some bars.
    finite = Counter(record["name"] for record in traces["none"]
                     if math.isfinite(record["value"]))
    assert len(finite) == 6 and min(finite.values()) > 500, finite
    assert finite["bare"] < finite["filled"], finite
