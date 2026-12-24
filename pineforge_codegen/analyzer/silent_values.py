"""What a script writes and the C++ leaves out or holds as zero.

Where a refusal of TradingView is recorded, the script is refused: for a value that no field of an
object takes, and for a plot that is compared with another one, given to ``na()`` or stored in a
float. Nothing of the rest keeps a script from being converted, so each place gets a warning: a
plot that is read as a number anywhere else, a type that nobody declares, a color of a version 5
library that is not written in full, and such a value of an object in a function that nothing calls.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator

from .. import signatures as sigs
from ..ast_nodes import (
    ASTNode, Assignment, BinOp, ColorLiteral, ExprStmt, ForStmt, FuncCall, FuncDef, Identifier,
    IfStmt, MemberAccess, NaLiteral, Program, Ternary, UnaryOp, VarDecl, WhileStmt,
)
from ..color_constants import color_argb_digits
from ..diagnostic_codes import render_diagnostic
from ..errors import SourceLocation
from ..intrinsic_binding import bound_parameters
from ..library_inline import is_source_form
from ..limits import iter_ast_nodes
from ..pine_spelling import expr_start
from ..symbols import UNDECLARED_TYPES, PineType
from .value_bindings import callables_left_alone


# The code of a refusal or a warning, its arguments and the place it points at.
Finding = tuple[str, dict[str, str], SourceLocation | None]
# The full name of a built-in function that is called, None for any other call.
BuiltinName = Callable[[FuncCall], str | None]

# The calls that draw a series or a line and give no number.
_PLOTS = frozenset({"plot", "hline"})
# These take a value without calculating with it, and so do the functions of a list.
_NO_READERS = frozenset({"na", "max_bars_back"})
_HOLDERS = frozenset({"array", "map", "matrix"})
_NUMBERS = frozenset({PineType.INT, PineType.FLOAT})
_COLOR_PARTS = frozenset({"color.r", "color.g", "color.b", "color.t"})


def silent_values(
    program: Program, bindings: dict, functions: dict[str, FuncDef], fields_of: dict,
    builtin_name: BuiltinName,
) -> list[Finding]:
    """The refusals and the warnings on an analyzed script, in the order of
    their places.

    ``bindings`` tells the declaration that a name reads, ``functions`` and
    ``fields_of`` are the functions and the fields of the types of the script.
    """
    nodes = [node for node, _depth in iter_ast_nodes(program)]
    left_alone = {id(node) for definition in callables_left_alone(program)
                  for node, _depth in iter_ast_nodes(definition)}
    drawn = _drawn(nodes, functions)
    found = [
        *(("PF-W2018", {"name": name}, loc)
          for name, loc in (program.annotations or {}).get(UNDECLARED_TYPES, ())),
        *_refused_plots(nodes, drawn, bindings, builtin_name, left_alone),
        *_plots_read_as_numbers(nodes, drawn, bindings, functions, builtin_name),
        *_values_without_a_field(nodes, fields_of, left_alone),
        *_unreadable_colors(nodes, builtin_name),
    ]

    def order(finding: Finding) -> tuple:
        code, args, loc = finding
        place = (loc.file, loc.line, loc.col) if loc is not None else ("", 0, 0)
        return (*place, code, *args.values())

    # A node can stand in the tree twice.
    return sorted({order(finding): finding for finding in found}.values(), key=order)


def _start(node: ASTNode) -> SourceLocation | None:
    return expr_start(node).loc or node.loc


def _chosen(value: ASTNode | None) -> list[ASTNode]:
    """The values that ``value`` can be: its arms, where it is a choice."""
    arms, pending = [], [value]
    while pending:
        node = pending.pop()
        if isinstance(node, Ternary):
            pending += (node.true_val, node.false_val)
        elif node is not None:
            arms.append(node)
    return arms


def _own_function(node: ASTNode, functions: dict[str, FuncDef]) -> FuncDef | None:
    """The script's own function that ``node`` calls."""
    if isinstance(node, FuncCall) and isinstance(node.callee, Identifier):
        return functions.get(node.callee.name)
    return None


def _given(call: FuncCall, function: FuncDef) -> Iterator[tuple[str, bool, ASTNode]]:
    """The values that a call gives the script's own ``function``: each
    parameter's name, whether it is written with a type, and its value."""
    hints = (function.annotations or {}).get("param_type_hints") or ()
    values = {**dict(zip(function.params, call.args)), **call.kwargs}
    for index, name in enumerate(function.params):
        if name in values:
            hint = hints[index] if index < len(hints) else None
            yield name, hint is not None and hint not in _PLOTS, values[name]


def _numbers_given(call: FuncCall, name: str | None) -> list[ASTNode]:
    """The arguments that the built-in function ``name`` takes as numbers."""
    if name is None or name in _NO_READERS or name.partition(".")[0] in _HOLDERS:
        return []
    record = sigs.get_value_function(name)
    if record is None:
        return []
    if record.variadic:
        return [*call.args, *call.kwargs.values()]
    return [value for form in bound_parameters(record, call) for parameter, value in form
            if parameter.pine_type in _NUMBERS]


def _drawn(nodes: list[ASTNode], functions: dict[str, FuncDef]) -> dict[int, str]:
    """The calls of ``plot()`` and ``hline()`` that are more than a line of
    their own, by identity, and which of the two each one calls."""
    alone = {id(node.expr) for node in nodes if isinstance(node, ExprStmt)}
    return {id(node): node.callee.name for node in nodes
            if isinstance(node, FuncCall) and id(node) not in alone
            and isinstance(node.callee, Identifier) and node.callee.name in _PLOTS
            and node.callee.name not in functions}


def _refused_plots(
    nodes: list[ASTNode], drawn: dict[int, str], bindings: dict, builtin_name: BuiltinName,
    left_alone: set[int],
) -> Iterator[Finding]:
    """Each plot in a place where TradingView's refusal is recorded: both sides
    of ``p == q`` and ``na(p)`` (CE10123), and the first value of a variable
    declared as a float (CE10173). A variable is a plot if its first value is
    one. Nothing is recorded for a line of ``hline()``, a parameter, any other
    place and a function that nothing calls: they are left to the warning."""
    first = {(id(node), node.name): node.value for node in nodes
             if isinstance(node, VarDecl) and node.type_hint in (None, "plot")}

    def is_plot(value: ASTNode | None) -> bool:
        while isinstance(value, Identifier):
            value = first.get(bindings.get(id(value)))
        return drawn.get(id(value)) == "plot"

    for node in nodes if drawn else ():
        if id(node) in left_alone or not is_source_form(node):
            continue
        if isinstance(node, BinOp):
            if node.op == "==" and is_plot(node.left) and is_plot(node.right):
                yield "PF-E2066", {"op": "==", "left": "plot", "right": "plot"}, _start(node.left)
        elif isinstance(node, FuncCall):
            for value in (*node.args, *node.kwargs.values()):
                if is_plot(value) and builtin_name(node) == "na":
                    yield "PF-E2095", {
                        "function_name": "na", "argument_type": "plot",
                        "parameter_type": "float", "name": "x"}, _start(value)
        elif isinstance(node, VarDecl) and node.type_hint == "float" and is_plot(node.value):
            yield "PF-E2107", {
                "actual": "plot", "name": node.name, "declared": "float", "example": "1.5",
            }, (node.annotations or {}).get("qualifier_loc", node.loc)


def _plots_read_as_numbers(
    nodes: list[ASTNode], drawn: dict[int, str], bindings: dict,
    functions: dict[str, FuncDef], builtin_name: BuiltinName,
) -> Iterator[Finding]:
    """Each plot and each line of ``hline()`` that is read as a number. A name
    without a type keeps one, a parameter's too, and ``fill()`` takes it."""
    if not drawn:
        return

    # Each name that has no type, by its declaration, and a value it is given.
    kept: list[tuple[tuple[int, str], ASTNode]] = []
    for node in nodes:
        if isinstance(node, VarDecl) and (node.type_hint is None or node.type_hint in _PLOTS):
            kept.append(((id(node), node.name), node.value))
        elif (function := _own_function(node, functions)) is not None:
            kept += [((id(function), name), value)
                     for name, typed, value in _given(node, function) if not typed]
    # Follow each plot from one name to the next.
    given_on = defaultdict(list)
    pending = []
    for name, value in kept:
        if id(value) in drawn:
            pending.append((name, drawn[id(value)]))
        elif isinstance(value, Identifier):
            given_on[bindings.get(id(value))].append(name)
    held: dict[tuple[int, str], str] = {}
    while pending:
        name, function_name = pending.pop()
        if name not in held:
            held[name] = function_name
            pending.extend((other, function_name) for other in given_on[name])

    def plotted_by(value: ASTNode) -> str | None:
        """plot or hline, None for a value that is no plot."""
        if isinstance(value, Identifier):
            return held.get(bindings.get(id(value)))
        return drawn.get(id(value))

    read: list[ASTNode | None] = []
    for _name, value in kept:
        arms = [arm for arm in _chosen(value) if not isinstance(arm, NaLiteral)]
        if isinstance(value, Ternary) and not all(map(plotted_by, arms)):
            read += arms  # The name holds a number, too.
    for node in nodes:
        if isinstance(node, VarDecl):
            if node.type_hint is not None and node.type_hint not in _PLOTS:
                read.append(node.value)
        elif isinstance(node, BinOp):
            read += (node.left, node.right)
        elif isinstance(node, UnaryOp):
            read.append(node.operand)
        elif isinstance(node, Assignment):
            read.append(node.value)
        elif isinstance(node, (Ternary, IfStmt, WhileStmt)):
            read.append(node.condition)
        elif isinstance(node, ForStmt):
            read += (node.start, node.end, node.step)
        elif isinstance(node, FuncCall) and any(
                plotted_by(arm) for value in (*node.args, *node.kwargs.values())
                for arm in _chosen(value)):
            function = _own_function(node, functions)
            read += (_numbers_given(node, builtin_name(node)) if function is None
                     else [value for _name, typed, value in _given(node, function) if typed])
    for value in read:
        for arm in _chosen(value):
            function_name = plotted_by(arm)
            if function_name is not None:
                name = arm.name if isinstance(arm, Identifier) else f"{function_name}()"
                yield "PF-W2016", {"name": name, "function": function_name}, _start(arm)


def _values_without_a_field(
    nodes: list[ASTNode], fields_of: dict, left_alone: set[int],
) -> Iterator[Finding]:
    """Each call of ``Type.new`` with an argument that no field of the object
    gets. TradingView refuses one, in the words for a function of the script.
    In a function that nothing calls, and in a version 5 library, the argument
    gets a warning."""
    for call in nodes:
        callee = call.callee if isinstance(call, FuncCall) else None
        if not (isinstance(callee, MemberAccess) and callee.member == "new"
                and isinstance(callee.object, Identifier)):
            continue
        fields = list(fields_of.get(callee.object.name) or ())
        if not fields:
            continue  # ``line.new`` makes no object of a type of the script.
        key = f"{callee.object.name}.new"
        left_out = [
            (value, "PF-E2026",
             {"key": key, "names_count": len(fields), "args_count": len(call.args)})
            for value in call.args[len(fields):]]
        for name, value in call.kwargs.items():
            if name not in fields:
                left_out.append((value, "PF-E2027", {"key": key, "name": name}))
            elif fields.index(name) < len(call.args):
                # The field gets the value that is given by name.
                left_out.append((call.args[fields.index(name)], "PF-E2024",
                                 {"key": key, "name": name}))
        for value, code, args in left_out:
            if id(call) in left_alone or not is_source_form(call):
                problem = render_diagnostic(code, args)[0].removeprefix(f"{key}: ")
                yield "PF-W2017", {"function_name": key, "problem": problem}, _start(value)
            else:
                yield code, args, _start(call)


def _unreadable_colors(nodes: list[ASTNode], builtin_name: BuiltinName) -> Iterator[Finding]:
    """The colors that the C++ holds as zero, in a script that reads the parts
    of any color. Where a color is only drawn, its value does not matter."""
    colors: list[tuple[str, ASTNode]] = []
    parts_are_read = False
    for node in nodes:
        if isinstance(node, ColorLiteral):
            if color_argb_digits(node.value) is None:
                colors.append((node.value, node))
        elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and node.callee.member in ("new", "r", "g", "b", "t")):
            name = builtin_name(node)
            if name in _COLOR_PARTS:
                parts_are_read = True
            elif (name == "color.new" and not is_source_form(node)
                    and len(node.args) + len(node.kwargs) < 2):
                colors.append(("color.new()", node))
    if parts_are_read:
        for color, node in colors:
            yield "PF-W2019", {"color": color}, _start(node)
