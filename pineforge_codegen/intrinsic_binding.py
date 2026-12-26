"""Keyword validation and positional binding from intrinsic records."""

from __future__ import annotations

import re
from typing import NamedTuple

from .ast_nodes import ASTNode, BoolLiteral, FuncCall, NumberLiteral, StringLiteral
from .diagnostic_codes import render_diagnostic
from .errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from .library_inline import keyword_migrations
from .pine_spelling import expr_start
from .signatures import FuncSig, IntrinsicFunc, Param
from .source_dialect import SourceDialect


def intrinsic_keyword_diagnostics(
    intrinsic: IntrinsicFunc | None,
    kwargs: dict[str, ASTNode],
    *,
    filename: str | None = None,
    dialect: SourceDialect | None = None,
    pine_version: int | None = None,
) -> list[Diagnostic]:
    """Check record-driven keyword prohibitions and verified keyword names.

    Other records retain their existing binding, including ignored names.
    This checks names, leaving argument order and other binding policies to
    their existing validators. A caller's filename fills the parser's default
    source label without replacing a location from an explicitly named source.
    Standalone callers may supply a directive in place of a module dialect.
    """
    if intrinsic is None or not kwargs:
        return []
    is_math = intrinsic.name.startswith("math.")
    if intrinsic.variadic:
        value = next(iter(kwargs.values()))
        location = ((value.annotations or {}).get("keyword_location")
                    or expr_start(value).loc or value.loc
                    or SourceLocation("<input>", 1, 1, 2))
        if filename is not None and location.file == "<input>":
            location = SourceLocation(
                filename, location.line, location.col, location.end_col,
            )
        if is_math:
            message, hint = render_diagnostic(
                "PF-E5089", {"function": intrinsic.name},
            )
        else:
            message, hint = render_diagnostic(
                "PF-E1088", {
                    "name": intrinsic.name,
                    "message": "cannot accept keyword arguments because it accepts "
                               "a variable number of arguments",
                    "spelled": "CE10119: Functions that accept a variable number "
                               "of arguments cannot accept keyword arguments",
                },
            )
        return [Diagnostic(
            level=Level.ERROR, phase=Phase.ANALYZER, location=location,
            message=message, hint=hint,
        )]
    if not intrinsic.keyword_names_verified:
        return []
    migrations = keyword_migrations(
        intrinsic, kwargs, dialect=dialect or SourceDialect.bind(pine_version),
    )
    names = tuple(dict.fromkeys(
        param.name for signature in intrinsic.signatures
        for param in signature.params
    ))
    diagnostics = []
    for name, value in kwargs.items():
        if name in names:
            continue
        location = ((value.annotations or {}).get("keyword_location")
                    or expr_start(value).loc or value.loc
                    or SourceLocation("<input>", 1, 1, 2))
        if filename is not None and location.file == "<input>":
            location = SourceLocation(
                filename, location.line, location.col, location.end_col,
            )
        if is_math:
            message, hint = render_diagnostic(
                "PF-E5090", {"function": intrinsic.name, "name": name,
                             "accepted": ", ".join(names)},
            )
        else:
            message, hint = render_diagnostic(
                migrations.get(name, "PF-E2027"), {"key": intrinsic.name, "name": name},
            )
        diagnostics.append(Diagnostic(
            level=Level.ERROR, phase=Phase.ANALYZER, location=location,
            message=message, hint=hint,
        ))
    return diagnostics


def validate_intrinsic_keywords(
    intrinsic: IntrinsicFunc | None,
    kwargs: dict[str, ASTNode],
    *,
    filename: str | None = None,
    dialect: SourceDialect | None = None,
    pine_version: int | None = None,
) -> None:
    """Validate the record's keyword policy for direct codegen clients."""
    diagnostics = intrinsic_keyword_diagnostics(
        intrinsic, kwargs, filename=filename, dialect=dialect, pine_version=pine_version,
    )
    if diagnostics:
        raise CompileError(diagnostics)


class SignatureProblem(NamedTuple):
    """Why a call binds to none of a function's signatures."""

    message: str         # what is wrong, to stand behind the function's name
    theirs: str          # TradingView's own sentence, "" where none is known
    spelled: str         # the signatures
    at: ASTNode | None   # the argument to point at, None for the call itself


# What str.format() and a log call can name: the text and the two values that TradingView's
# lists spell out.
_LOGGED_NAMES = ("formatString", "arg0", "arg1")


def logged_in_order(node: FuncCall) -> list[ASTNode] | None:
    """The text and the values of a ``str.format`` or a log call that names some
    of them, as a call without names has them. None where a name isn't one of
    ``_LOGGED_NAMES``, or one in front of it is missing."""
    first = len(node.args)
    names = _LOGGED_NAMES[first:first + len(node.kwargs)]
    if set(names) != set(node.kwargs):
        return None
    return [*node.args, *(node.kwargs[name] for name in names)]


def numbered_names(intrinsic: IntrinsicFunc, node: FuncCall) -> set[str]:
    """The names ``arg0``, ``arg1``, ``arg2`` and so on that ``str.format`` or a
    log call gives its values. No other function takes any number of them."""
    if not intrinsic.open_ended:
        return set()
    return {name for name in node.kwargs if re.fullmatch("arg[0-9]+", name)}


def _binding_problem(intrinsic: IntrinsicFunc, sig: FuncSig, node: FuncCall):
    """Why ``node``'s arguments do not bind to ``sig``, as ``(rank, message,
    TradingView's sentence, node to point at)``, or None when they bind. A
    lower rank is the more useful report when no overload binds."""
    name = intrinsic.name
    names = [p.name for p in sig.params]
    bound = set(names[:len(node.args)]) | set(node.kwargs)
    # TradingView's lists of str.format() and of a log call end in dots. Whether it takes a name
    # from arg2 on, or arg1 without arg0, isn't recorded: such a call runs, with a warning
    # (PF-W1558).
    numbered = numbered_names(intrinsic, node) if "formatString" in names else set()
    if numbered:
        bound.add("arg0")
    missing = [p.name for p in sig.params if p.default is None and p.name not in bound]
    if len(node.args) > len(names) and not intrinsic.open_ended:
        return ((2, 0), f"takes at most {len(names)} arguments, got {len(node.args)}",
                f'Too many arguments passed into the "{name}()" function call',
                node.args[len(names)])
    for key, value in node.kwargs.items():
        if key not in names:
            if key in numbered:
                continue
            return ((3, len(missing)), f"has no parameter '{key}'",
                    f'The "{name}" function does not have an argument with the name "{key}"',
                    value)
        if names.index(key) < len(node.args):
            return (1, 0), f"got '{key}' twice, by position and by keyword", "", value
    if missing:
        listed = ", ".join(f"'{m}'" for m in missing)
        noun = "arguments" if len(missing) > 1 else "argument"
        return ((0, len(missing)), f"is missing its {noun} {listed}",
                render_diagnostic("PF-E5107", {"name": missing[0], "key": name})[0], None)
    return None


def signature_problem(intrinsic: IntrinsicFunc, node: FuncCall) -> SignatureProblem | None:
    """Why ``node`` binds to none of the function's signatures, else None.

    Of several signatures the one that the call comes nearest to is reported.
    A variadic function takes any number of arguments from its shortest
    signature's on; its keywords have a refusal of their own.
    """
    if intrinsic.variadic:
        least, given = min(len(sig.params) for sig in intrinsic.signatures), len(node.args)
        if given >= least or node.kwargs:
            return None
        return SignatureProblem(f"takes at least {least} arguments, got {given}",
                                f"Wrong number of args: {given}", f"{intrinsic.name}(...)", None)
    problems = []
    for sig in intrinsic.signatures:
        problem = _binding_problem(intrinsic, sig, node)
        if problem is None:
            return None
        rank, message, theirs, at = problem
        problems.append(((rank, -len(sig.params)), message, theirs, at))
    _, message, theirs, at = min(problems, key=lambda problem: problem[0])
    # Two signatures can differ in a type alone: they are one form.
    forms = list(dict.fromkeys(
        f"{intrinsic.name}({', '.join(p.name for p in sig.params)})"
        for sig in intrinsic.signatures))
    return SignatureProblem(
        message, theirs if len(forms) == 1 else "", " or ".join(forms), at)


def bound_forms(intrinsic: IntrinsicFunc, node: FuncCall) -> list[FuncSig]:
    """The signatures that ``node`` binds to, whatever its arguments' types."""
    return [sig for sig in intrinsic.signatures
            if _binding_problem(intrinsic, sig, node) is None]


def bound_parameters(
    intrinsic: IntrinsicFunc, node: FuncCall,
) -> list[list[tuple[Param, ASTNode]]]:
    """For each signature that ``node`` binds to, its parameters with the
    values that the call gives them. One left out isn't among them."""
    forms = []
    for sig in bound_forms(intrinsic, node):
        values = {**dict(zip((p.name for p in sig.params), node.args)), **node.kwargs}
        forms.append([(p, values[p.name]) for p in sig.params if p.name in values])
    return forms


def deciding_arguments(
    intrinsic: IntrinsicFunc, form: FuncSig, node: FuncCall,
) -> list[tuple[Param, ASTNode | None]]:
    """The arguments whose own type the result has in ``form``, with their
    parameters. One that the call doesn't give is None, and of a function that
    takes any number of arguments each one counts."""
    if form.type_of and intrinsic.variadic:
        return [(form.params[0], value) for value in (*node.args, *node.kwargs.values())]
    values = dict(zip((p.name for p in form.params), node.args))
    return [(p, values.get(p.name, node.kwargs.get(p.name)))
            for p in form.params if p.name in form.type_of]


def signature_refusal(problem: SignatureProblem) -> str:
    """What is wrong with the call: our words, then TradingView's where known."""
    return f"{problem.message}: {problem.theirs}" if problem.theirs else problem.message


def number_range_refusal(
    function: str, parameter: Param, value: float,
) -> tuple[str, str | None] | None:
    """The refusal of a number outside the parameter's range, as message and
    hint, or None for a number TradingView takes."""
    allowed = parameter.number_range
    if allowed is None or value != value:
        return None
    if value >= allowed.minimum and (allowed.maximum is None or value <= allowed.maximum):
        return None
    if allowed.code is not None:
        return render_diagnostic(allowed.code, {"name": parameter.name})
    shown = int(value) if isinstance(value, float) and value.is_integer() else value
    if allowed.maximum is None:
        theirs = (f'CE10039: The "{function}()" function cannot have a negative '
                  f'"{parameter.name}" value')
    else:
        theirs = (f'CE10041: Invalid value "{shown}" for "{parameter.name}" parameter of the '
                  f'"{function}()" function. It must be between {allowed.minimum} and '
                  f'{allowed.maximum}')
    return render_diagnostic("PF-E1088", {
        "name": function, "message": f"cannot take {shown} as its '{parameter.name}'",
        "spelled": theirs,
    })


def _default_literal(param: Param, anchor: ASTNode) -> ASTNode | None:
    """The literal a parameter's declared default stands for, else None.

    A parameter that declares no default (``None``) or a default that is not a
    plain number, string or bool has none to stand for."""
    default = param.default
    location = expr_start(anchor).loc or anchor.loc
    if isinstance(default, bool):
        return BoolLiteral(value=default, loc=location)
    if isinstance(default, (int, float)):
        return NumberLiteral(value=default, loc=location)
    if isinstance(default, str):
        return StringLiteral(value=default, loc=location)
    return None


def bind_intrinsic_arguments(
    node: FuncCall, intrinsic: IntrinsicFunc, *, filename: str | None = None,
) -> None:
    """Move supplied keyword expressions to their canonical argument slots.

    Keep the original AST nodes, including their locations and annotations.
    A keyword that skips parameters takes its place after them, and each
    skipped parameter becomes the literal of its declared default
    (``matrix.new<float>(columns = 4)`` is ``matrix.new<float>(0, 4)``,
    ``math.random(seed = 3)`` is ``math.random(0.0, 1.0, 3)``). A skipped
    parameter with no declared default leaves the call as written.
    Argument-count, duplicate-slot and required-slot diagnostics remain with
    the existing signature validators.
    """
    validate_intrinsic_keywords(intrinsic, node.kwargs, filename=filename)
    if not node.kwargs:
        return
    widest = max(intrinsic.signatures, key=lambda signature: len(signature.params))
    remaining = widest.params[len(node.args):]
    names = [param.name for param in remaining]
    if not set(node.kwargs) <= set(names):
        return
    last = max(names.index(name) for name in node.kwargs)
    anchor = next(iter(node.kwargs.values()))
    bound = list(node.args)
    for param in remaining[:last + 1]:
        if param.name in node.kwargs:
            bound.append(node.kwargs[param.name])
            continue
        literal = _default_literal(param, anchor)
        if literal is None:
            return
        bound.append(literal)
    node.args = bound
    node.kwargs = {}
