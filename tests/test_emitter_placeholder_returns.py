"""Every placeholder value the expression and call emitters return is listed.

An emitter catch-all used to return a placeholder (``"0"``, ``"false"`` or
``"na<double>()"``) for a construct it had no lowering for, so a script
reached C++ with a made-up value. The expression and call visitors and
the color literal helper may return one of these strings only as the value
of a known Pine constant (``KNOWN_CONSTANTS``) or at an open gap whose
lowering is still missing (``OPEN_GAPS``). Each entry is named by the Pine
member it stands for, not by a line number: a return is matched by its file,
its function and the condition of the innermost ``if`` around it (``not
(...)`` in an ``else`` branch). Both arms of a conditional expression
count, as does a literal default in a returned mapping lookup. A C++
comment on a returned value does not change what it computes. A new
placeholder fails this test, and so does an entry whose return no longer exists.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

from pineforge_codegen.codegen.helpers import cpp_code_only

CODEGEN = Path(__file__).resolve().parents[1] / "pineforge_codegen" / "codegen"
FILES = ("visit_expr.py", "visit_call.py", "color_constants.py")
PLACEHOLDERS = frozenset({"false", "0", "na<double>()"})

# Pine values the returned constant is: na, a direction, a chart property
# that a batch run on standard bars defines, a default argument.
KNOWN_CONSTANTS = {
    "false literal": ("visit_expr.py", "_visit_expr", "not (node.value)"),
    "constant false read": ("visit_expr.py", "_visit_ident", "not (val)"),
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

# Unresolved lowerings, including namespace misses whose status in Pine is
# not established by the emitter's handwritten member lists.
OPEN_GAPS = {
    "read of an omitted table field in a record": (
        "visit_expr.py", "_visit_member_access",
        "ns is None and self._is_omitted_udt_field(node)"),
    "malformed color literal": (
        "color_constants.py", "color_literal_to_int64", "not (digits is not None)"),
    "unlisted barmerge member shares the off value": (
        "visit_expr.py", "_visit_member_access",
        "not (node.member in ('gaps_on', 'lookahead_on'))"),
    "trade accessor with no trade number": (
        "visit_call.py", "_trade_index_cpp", "not (node.args)"),
    "ta call with no lowering": (
        "visit_call.py", "_visit_func_call", "namespace == 'ta'"),
    "syminfo call with no lowering": (
        "visit_call.py", "_visit_func_call", "namespace == 'syminfo'"),
    "unlisted barstate member": (
        "visit_expr.py", "_visit_member_access", "ns == 'barstate'"),
    "unlisted backadjustment or settlement_as_close member": (
        "visit_expr.py", "_visit_member_access",
        "ns in ('backadjustment', 'settlement_as_close')"),
    "unlisted adjustment member": (
        "visit_expr.py", "_visit_member_access", "ns == 'adjustment'"),
    "unlisted dayofweek member": (
        "visit_expr.py", "_visit_member_access", "ns == 'dayofweek'"),
    "unlisted session member": (
        "visit_expr.py", "_visit_member_access", "ns == 'session'"),
    "unlisted display member": (
        "visit_expr.py", "_visit_member_access", "ns == 'display'"),
    "unlisted color member": (
        "visit_expr.py", "_visit_member_access", "ns == 'color'"),
    "unlisted drawing style": (
        "visit_expr.py", "_visit_member_access", "ns in DRAWING_STYLE_NS"),
    "unlisted visual member, including table.all": (
        "visit_expr.py", "_visit_member_access", "ns in SKIP_NAMESPACES"),
    "unlisted order member (sort direction)": (
        "visit_expr.py", "_visit_member_access", "ns == 'order'"),
    "unlisted strategy.oca member": (
        "visit_expr.py", "_visit_member_access", "sub == 'oca'"),
    "unlisted strategy.direction member": (
        "visit_expr.py", "_visit_member_access", "sub == 'direction'"),
    "unlisted strategy.commission member": (
        "visit_expr.py", "_visit_member_access", "sub == 'commission'"),
    "unlisted nested strategy member, including open and closed trades": (
        "visit_expr.py", "_visit_member_access",
        "outer_ns == 'strategy'"),
    "array call with no positional receiver and no matching keyword binding": (
        "visit_call.py", "_visit_func_call", "not all_nodes"),
    "array.new_table": (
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


def _return_conditions(value, condition):
    """Yield the condition for each literal result or mapping default."""
    if isinstance(value, ast.IfExp):
        test = ast.unparse(value.test)
        yield from _return_conditions(value.body, test)
        yield from _return_conditions(value.orelse, f"not ({test})")
    elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
          and value.func.attr == "get" and len(value.args) == 2
          and isinstance(value.args[1], ast.Constant)):
        yield condition
    else:
        if isinstance(value, ast.JoinedStr):
            # Keep substitutions as identifiers when reading the C++ text.
            # They may be inside a comment or part of the expression itself.
            result = "".join(part.value if isinstance(part, ast.Constant) else "expr"
                             for part in value.values)
        elif isinstance(value, ast.Constant) and isinstance(value.value, str):
            result = value.value
        else:
            return
        if cpp_code_only(result).strip() in PLACEHOLDERS:
            yield condition


def _placeholder_returns() -> Counter:
    """The placeholder returns by (file, function, condition)."""
    found: Counter = Counter()
    for name in FILES:
        tree = ast.parse((CODEGEN / name).read_text(encoding="utf-8"))
        stack = [(tree, "", "")]
        while stack:
            node, function, condition = stack.pop()
            if isinstance(node, ast.Return):
                found.update((name, function, arm)
                             for arm in _return_conditions(node.value, condition))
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
    stale = sorted(_label(key) for key in listed - found)
    assert not stale, "listed placeholder returns not found: " + "; ".join(stale)
