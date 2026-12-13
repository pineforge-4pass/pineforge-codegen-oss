"""Call argument order and strict binding for typed Pine methods.

Typed extension methods are inventoried before semantic analysis so a call may
precede its declaration without falling through to a same-named builtin.  This
module deliberately contains no analyzer or codegen state: both phases consume
the same signature and binding result.
"""

from __future__ import annotations

from dataclasses import dataclass

from .ast_nodes import ASTNode, FuncCall, FuncDef, Identifier, MethodDef, Program, StrategyDecl
from .diagnostic_codes import render_diagnostic
from .errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from .limits import iter_ast_nodes, syntax_children
from .pine_spelling import expr_start


def method_receiver_is_used(node: MethodDef) -> bool:
    """Query body syntax with the shared walker, including nested bodies.

    Assignment targets count conservatively: the syntax walker does not
    distinguish reads from writes. Parameter defaults are outside the body.
    """
    return bool(node.params) and any(
        isinstance(child, Identifier) and child.name == node.params[0]
        for stmt in node.body
        for child, _depth in iter_ast_nodes(stmt)
    )


@dataclass(frozen=True)
class MethodSignature:
    key: str
    param_names: tuple[str, ...]
    param_defaults: tuple[ASTNode | None, ...]
    param_type_hints: tuple[str | None, ...]
    declaration: MethodDef | None = None


@dataclass(frozen=True)
class BoundMethodArgs:
    """Non-receiver arguments in parameter and evaluation order."""

    args_by_param: tuple[ASTNode, ...]
    evaluation_order: tuple[ASTNode, ...]


class MethodBindError(ValueError):
    pass


def signature_from_method_def(node: MethodDef) -> MethodSignature:
    annotations = node.annotations or {}
    defaults = list(annotations.get("param_defaults", ()))
    hints = list(annotations.get("param_type_hints", ()))
    while len(defaults) < len(node.params):
        defaults.append(None)
    while len(hints) < len(node.params):
        hints.append(None)
    return MethodSignature(
        key=f"{node.type_name}.{node.name}",
        param_names=tuple(node.params[1:]),
        param_defaults=tuple(defaults[1:len(node.params)]),
        param_type_hints=tuple(hints[1:len(node.params)]),
        declaration=node,
    )


def signature_from_callable(
    key: str,
    param_names: list[str] | tuple[str, ...],
    param_defaults: list[ASTNode | None] | tuple[ASTNode | None, ...],
    param_type_hints: list[str | None] | tuple[str | None, ...] = (),
) -> MethodSignature:
    """Build a non-receiver signature from an analyzed method FuncInfo."""

    names = tuple(param_names)
    defaults = list(param_defaults)
    hints = list(param_type_hints)
    while len(defaults) < len(names):
        defaults.append(None)
    while len(hints) < len(names):
        hints.append(None)
    return MethodSignature(
        key=key,
        param_names=names,
        param_defaults=tuple(defaults[:len(names)]),
        param_type_hints=tuple(hints[:len(names)]),
    )


def inventory_method_signatures(program: Program) -> dict[str, MethodSignature]:
    """Inventory direct method declarations without analyzing their bodies."""

    result: dict[str, MethodSignature] = {}
    for stmt in program.body:
        if isinstance(stmt, MethodDef):
            signature = signature_from_method_def(stmt)
            # Preserve the analyzer's historical first-declaration lookup. This
            # prepass does not introduce method overloading or duplicate policy.
            result.setdefault(signature.key, signature)
    return result


def _written_actuals(call: FuncCall | StrategyDecl) -> list[ASTNode]:
    """Recover written order lost by the parser's args/kwargs split."""

    fallback = [*call.args, *call.kwargs.values()]
    recorded = (call.annotations or {}).get("call_arg_order", ())
    if (
        len(recorded) == len(fallback)
        and {id(node) for node in recorded} == {id(node) for node in fallback}
    ):
        return list(recorded)
    if not fallback or any(getattr(node, "loc", None) is None for node in fallback):
        return fallback
    indexed = list(enumerate(fallback))
    indexed.sort(
        key=lambda item: (
            item[1].loc.line,
            item[1].loc.col,
            item[0],
        )
    )
    return [node for _index, node in indexed]


def validate_call_argument_order(program: Program, *, filename: str = "<input>") -> None:
    """Validate v6 source before argument rewriting or reachability pruning.

    Every call has its own positional prefix and keyword suffix, regardless
    of its callee or signature. Reuse the methods' written-actual view so
    separating args/kwargs cannot hide a late positional argument.
    """
    if program.version != 6:
        return
    violations: list[SourceLocation] = []
    stack: list[ASTNode] = [program]
    while stack:
        node = stack.pop()
        annotations = node.annotations or {}
        if annotations.get("pine_version") == 5:
            continue  # Preserve the separate imported-v5 compatibility policy.
        if isinstance(node, (FuncCall, StrategyDecl)) and node.args and node.kwargs:
            positional = {id(argument) for argument in node.args}
            saw_keyword = False
            for argument in _written_actuals(node):
                if id(argument) not in positional:
                    saw_keyword = True
                elif saw_keyword:
                    violations.append(
                        expr_start(argument).loc or argument.loc or node.loc
                        or SourceLocation(filename, 1, 1, 2)
                    )
                    break
        stack.extend(syntax_children(node))
        if isinstance(node, (FuncDef, MethodDef)):
            # Defaults are syntax stored in annotations; ordinary walkers
            # intentionally skip annotations such as ArgOrder's node aliases.
            stack.extend(default for default in annotations.get("param_defaults", ())
                         if isinstance(default, ASTNode))
    if violations:
        location = min(violations, key=lambda loc: (loc.file, loc.line, loc.col))
        raise CompileError([Diagnostic(
            level=Level.ERROR, phase=Phase.ANALYZER, location=location,
            message="Positional arguments cannot follow keyword arguments.",
        )])


def bind_function_defaults(
    param_names: list[str] | tuple[str, ...],
    param_defaults: list[ASTNode | None] | tuple[ASTNode | None, ...],
    call: FuncCall,
) -> list[ASTNode] | None:
    """Declaration-order arguments of a plain user-function call that omits
    parameters with declared defaults: ``f(x, y = 2, z = 3)`` called as
    ``f(1)`` or ``f(1, z = 5)`` binds ``[1, 2, 3]`` / ``[1, 2, 5]``.

    Return ``None`` for complete calls and for unknown keywords so callers
    keep their established binding and diagnostics. Only report a missing
    required argument once every keyword has bound to a parameter.
    """
    from .analyzer.callable_history_names import remap_callable_keywords
    remap_callable_keywords(call, param_names=param_names)
    names = list(param_names)
    bound: list[ASTNode | None] = [None] * len(names)
    for index, value in enumerate(call.args):
        if index < len(bound):
            bound[index] = value
    for name, value in call.kwargs.items():
        if name not in names:
            return None
        bound[names.index(name)] = value
    if all(value is not None for value in bound):
        return None
    defaults = list(param_defaults)
    for index, value in enumerate(bound):
        if value is None:
            default = defaults[index] if index < len(defaults) else None
            if default is None:
                message, hint = render_diagnostic("PF-E2025", {
                    "key": call.callee.name, "name": names[index],
                })
                raise CompileError([Diagnostic(
                    level=Level.ERROR, phase=Phase.ANALYZER,
                    location=expr_start(call).loc, message=message, hint=hint,
                )])
            bound[index] = default
    return bound


def bind_method_call(
    signature: MethodSignature,
    call: FuncCall,
) -> BoundMethodArgs:
    """Bind one method call strictly, excluding the receiver argument."""

    from .analyzer.callable_history_names import remap_callable_keywords
    if signature.declaration is not None:
        remap_callable_keywords(call, signature.declaration)
    else:
        remap_callable_keywords(call, param_names=signature.param_names)
    names = signature.param_names
    if len(call.args) > len(names):
        raise MethodBindError(
            f"{signature.key}: too many positional arguments "
            f"(expected {len(names)}, got {len(call.args)})"
        )

    for name in call.kwargs:
        if name not in names:
            raise MethodBindError(
                f"{signature.key}: unknown keyword argument '{name}'"
            )

    bound: list[ASTNode | None] = [None] * len(names)
    for index, value in enumerate(call.args):
        bound[index] = value
    for name, value in call.kwargs.items():
        index = names.index(name)
        if bound[index] is not None:
            raise MethodBindError(
                f"{signature.key}: argument '{name}' passed both "
                "positionally and by keyword"
            )
        bound[index] = value

    inserted_defaults: list[ASTNode] = []
    for index, name in enumerate(names):
        if bound[index] is not None:
            continue
        default = (
            signature.param_defaults[index]
            if index < len(signature.param_defaults)
            else None
        )
        if default is None:
            raise MethodBindError(
                f"{signature.key}: missing required argument '{name}'"
            )
        bound[index] = default
        inserted_defaults.append(default)

    return BoundMethodArgs(
        args_by_param=tuple(value for value in bound if value is not None),
        evaluation_order=tuple([*_written_actuals(call), *inserted_defaults]),
    )
