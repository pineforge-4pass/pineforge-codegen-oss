"""Every placeholder value the expression and call emitters return is listed.

An emitter catch-all used to return a placeholder (``"0"``, ``"false"`` or
``"na<double>()"``) for a construct it had no lowering for, so a script
reached C++ with a made-up value. ``codegen/visit_expr.py`` and
``codegen/visit_call.py`` may return one of these strings only as the value
of a known Pine constant (``KNOWN_CONSTANTS``) or at an open gap whose
lowering is still missing (``OPEN_GAPS``). Each entry is named by the Pine
member it stands for, not by a line number: a return is matched by its file,
its function and the condition of the innermost ``if`` around it (``not
(...)`` in an ``else`` branch). A new placeholder return fails this test,
and so does an entry whose return no longer exists.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

CODEGEN = Path(__file__).resolve().parents[1] / "pineforge_codegen" / "codegen"
FILES = ("visit_expr.py", "visit_call.py")
PLACEHOLDERS = frozenset({"false", "0", "na<double>()"})

# Pine values the returned constant is: na, a direction, a chart property
# that a batch run on standard bars defines, a default argument.
KNOWN_CONSTANTS = {
    "na": ("visit_expr.py", "_visit_expr", "isinstance(node, NaLiteral)"),
    "na, read as a name": ("visit_expr.py", "_visit_ident", "name == 'na'"),
    "strategy.short": (
        "visit_expr.py", "_visit_member_access", "node.member == 'short'"),
    "chart.is_heikinashi, chart.is_kagi, chart.is_linebreak, chart.is_pnf, "
    "chart.is_range, chart.is_renko": (
        "visit_expr.py", "_visit_member_access",
        "node.member in ('is_heikinashi', 'is_kagi', 'is_linebreak', "
        "'is_pnf', 'is_range', 'is_renko')"),
    "chart.fg_color, chart.bg_color, chart.left_visible_bar_time, "
    "chart.right_visible_bar_time": (
        "visit_expr.py", "_visit_member_access",
        "node.member in ('fg_color', 'bg_color', 'left_visible_bar_time', "
        "'right_visible_bar_time')"),
    "timeframe.isticks": (
        "visit_expr.py", "_visit_member_access", "node.member == 'isticks'"),
    "barstate.isrealtime": (
        "visit_expr.py", "_visit_member_access", "node.member == 'isrealtime'"),
    "strategy.oca.none": (
        "visit_expr.py", "_visit_member_access", "node.member == 'none'"),
    "strategy.commission.percent": (
        "visit_expr.py", "_visit_member_access", "node.member == 'percent'"),
    "strategy.closedtrades.first_index": (
        "visit_expr.py", "_visit_member_access",
        "sub == 'closedtrades' and node.member == 'first_index'"),
    "time() and time_close() without bars_back": (
        "visit_call.py", "offset", "arg is None"),
    "max_bars_back()": (
        "visit_call.py", "_visit_func_call",
        "func_name == 'max_bars_back' and namespace is None"),
}

# Constructs TradingView accepts that still have no value lowering; each is
# reported as an open gap until it gets one.
OPEN_GAPS = {
    "table.all": (
        "visit_expr.py", "_visit_member_access",
        "ns == 'table' and node.member == 'all'"),
    "array.<function>(...) whose arguments bind no array": (
        "visit_call.py", "_visit_func_call", "not all_nodes"),
    "array.new_color, array.new_table": (
        "visit_call.py", "_visit_func_call",
        "func_name in _UNLOWERED_ARRAY_FUNCTIONS"),
    "table.*, polyline.*, chart.*, display.*, size.*, position.* calls "
    "inside an expression": (
        "visit_call.py", "_visit_func_call",
        "namespace in SKIP_NAMESPACES or namespace in SKIP_VAR_TYPES"),
    "plot, plotshape, plotchar, plotcandle, plotbar, plotarrow, fill, hline, "
    "barcolor, bgcolor, alert, alertcondition inside an expression": (
        "visit_call.py", "_visit_func_call",
        "func_name in SKIP_FUNC_NAMES and namespace is None"),
    "request.security without a registered call": (
        "visit_call.py", "_visit_func_call", "func_name == 'security'"),
    "request.* without a lowering": (
        "visit_call.py", "_visit_func_call", "namespace == 'request'"),
    "color.from_gradient": (
        "visit_call.py", "_visit_color_call", "not effects"),
    "color.new(color) of an older library": (
        "visit_call.py", "_visit_color_call", "func_name == 'new'"),
}


def _placeholder_returns() -> Counter:
    """The placeholder returns of both files, by (file, function, condition)."""
    found: Counter = Counter()
    for name in FILES:
        tree = ast.parse((CODEGEN / name).read_text(encoding="utf-8"))
        stack = [(tree, "", "")]
        while stack:
            node, function, condition = stack.pop()
            if (isinstance(node, ast.Return)
                    and isinstance(node.value, ast.Constant)
                    and node.value.value in PLACEHOLDERS):
                found[(name, function, condition)] += 1
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack.extend((child, node.name, "") for child in node.body)
            elif isinstance(node, ast.If):
                test = ast.unparse(node.test)
                stack.extend((child, function, test) for child in node.body)
                stack.extend((child, function, f"not ({test})")
                             for child in node.orelse)
            else:
                stack.extend((child, function, condition)
                             for child in ast.iter_child_nodes(node))
    return found


def _label(key: tuple[str, str, str]) -> str:
    file, function, condition = key
    return f"{file} {function}(): if {condition}" if condition else f"{file} {function}()"


def test_placeholder_returns_are_known_constants_or_open_gaps() -> None:
    found = _placeholder_returns()
    listed = Counter(KNOWN_CONSTANTS.values()) + Counter(OPEN_GAPS.values())
    unlisted = sorted(_label(key) for key in found - listed)
    assert not unlisted, (
        "placeholder returns that are neither a known constant nor an open "
        "gap: " + "; ".join(unlisted))
    stale = sorted(name for name, key in {**KNOWN_CONSTANTS, **OPEN_GAPS}.items()
                   if not found[key])
    assert not stale, "listed placeholder returns not found: " + "; ".join(stale)
