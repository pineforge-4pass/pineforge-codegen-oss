"""Bounded lowering for finite-choice ``ta.highest``/``ta.lowest`` lengths.

Pine permits a ``series int`` length for its rolling extrema.  PineForge's
runtime extrema objects intentionally keep one fixed constructor length, so a
series-selected length cannot be represented by mutating or rebuilding one
object: after a shorter window has discarded history, a later longer window
cannot recover it.

The small, exact subset handled here needs no runtime ABI change.  When a
top-level extrema declaration chooses between two bar-invariant lengths, emit
one fixed extrema history for each choice, advance both on every bar, and
select the value for the current condition.  For example::

    n = regime ? fastInput : slowInput
    lo = ta.lowest(low, n)

is lowered in the AST to the semantic equivalent::

    pf_ta_choice_1_selected = n
    pf_ta_choice_1_true = ta.lowest(low, fastInput)
    pf_ta_choice_1_false = ta.lowest(low, slowInput)
    lo = pf_ta_choice_1_selected == fastInput ?
        pf_ta_choice_1_true : pf_ta_choice_1_false

The transform is deliberately narrow:

* only direct top-level variable declarations;
* only ``ta.highest`` and ``ta.lowest`` with a bound length;
* exactly one ternary (inline or through a top-level length alias), with a
  direct comparison operator as its condition;
* each branch must be a positive integer literal or a direct immutable
  ``input.int`` alias whose declared domain is provably positive; and
* the source must resolve to the native default series, directly, by an
  ordinary immutable alias, or by omission.

The authored length is snapshotted exactly once at the original call site.
Aliases and every transitive selector/arm alias must be ordinary immutable
declarations: ``var``/``varip`` dependencies and any name reassigned anywhere
in the program stay unsupported.  Direct inline ``input.int`` arms are also
left unsupported so lowering cannot duplicate their declarations.

Everything else retains the existing loud unsupported-length diagnostic.  In
particular, this is not a claim of arbitrary series-length support for EMA,
SMA, pivots, UDF-local sites, request.security evaluators, or unbounded
run-time lengths.
"""

from __future__ import annotations

import copy
from dataclasses import replace

from . import signatures as sigs
from .analyzer.operators import fixed_builtin_result, join_value_types, resolve_operator
from .analyzer.tables import BUILTIN_VARS, TA_LENGTH_ONLY_DEFAULT_SOURCE
from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ASTNode,
    Assignment,
    BinOp,
    FuncCall,
    FuncDef,
    Identifier,
    MemberAccess,
    MethodDef,
    NumberLiteral,
    Program,
    Subscript,
    Ternary,
    TupleAssign,
    TupleLiteral,
    UnaryOp,
    VarDecl,
)
from .input_defaults import input_param_names, plain_input_type
from .limits import iter_ast_nodes, syntax_children
from .symbols import PineType, TypeSpec


_EXTREMA_NAMES = frozenset({"highest", "lowest"})
_COMPARISON_OPS = frozenset({"==", "!=", "<", "<=", ">", ">="})
_ARITHMETIC_OPS = frozenset({"+", "-", "*", "/", "%"})
_BAR_IDENTIFIERS = frozenset({
    "open", "high", "low", "close", "volume",
    "hl2", "hlc3", "ohlc4", "hlcc4",
    "time", "time_close", "bar_index", "last_bar_index", "timenow",
})


def _call_name(node: FuncCall) -> tuple[str | None, str | None]:
    callee = node.callee
    if not isinstance(callee, MemberAccess):
        return None, None
    if not isinstance(callee.object, Identifier):
        return None, None
    return callee.object.name, callee.member


def _bound_ta_arguments(node: FuncCall, name: str) -> dict[str, ASTNode]:
    """Bind a complete ATR or extrema overload without changing the source AST."""
    arity = len(node.args) + len(node.kwargs)
    signature = sigs.resolve_overload(sigs.TA_FUNCTIONS[name], arity)
    values = sigs.merge_kwargs_to_positional(signature, node.args, node.kwargs)
    if len(values) != arity or arity != len(signature.params) or any(v is None for v in values):
        return {}
    return {p.name: v for p, v in zip(signature.params, values, strict=True)}


def _is_input_int_call(node) -> bool:
    return (
        isinstance(node, FuncCall)
        and _call_name(node) == ("input", "int")
    )


def _is_positive_int_literal(node) -> bool:
    return (
        isinstance(node, NumberLiteral)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
        and node.value > 0
    )


def _is_positive_bounded_input_int(node) -> bool:
    """Whether an input owns a provably positive run-time domain."""

    if not _is_input_int_call(node):
        return False
    names = input_param_names(node, "int") or ()
    arguments = node.kwargs | dict(zip(names, node.args))
    if not _is_positive_int_literal(arguments.get("defval")):
        return False

    minval = arguments.get("minval")
    if _is_positive_int_literal(minval):
        return True

    options = arguments.get("options")
    return (
        isinstance(options, TupleLiteral)
        and bool(options.elements)
        and all(_is_positive_int_literal(item) for item in options.elements)
    )


def _is_fixed_int_length(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    ambiguous_names: frozenset[str] = frozenset(),
) -> bool:
    """Whether ``node`` is one bar-invariant integer length choice.

    The only admitted leaves are a positive literal or one direct, unique,
    top-level ``input.int`` alias whose entire selectable domain is positive.
    This deliberately excludes alias chains and unconstrained inputs.
    """

    if _is_positive_int_literal(node):
        return True
    # A direct inline input call would be copied into both fixed histories.
    if _is_input_int_call(node):
        return False
    if (
        not isinstance(node, Identifier)
        or node.name in ambiguous_names
    ):
        return False
    found = definitions.get(node.name)
    if found is None:
        return False
    def_index, declaration = found
    if def_index >= before_index or declaration.value is None:
        return False
    if declaration.type_hint not in (None, "int"):
        return False
    return _is_positive_bounded_input_int(declaration.value)


def _numeric_assignment_type(
    declaration: VarDecl, initializer: TypeSpec | None,
) -> TypeSpec | None:
    """An annotation can widen int to float, never narrow float to int."""
    if initializer is None or declaration.type_hint is None:
        return initializer
    target = TypeSpec.primitive(declaration.type_hint)
    return target if join_value_types(initializer, target) == target else None


def _numeric_type(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    assigned_names: set[str],
    ambiguous_names: frozenset[str],
    authored_names: frozenset[str],
    seen: frozenset[str] = frozenset(),
) -> TypeSpec | None:
    """Infer a numeric selector operand, including the type after assignment."""

    def infer(child):
        return _numeric_type(
            child, definitions, before_index=before_index,
            assigned_names=assigned_names, ambiguous_names=ambiguous_names,
            authored_names=authored_names, seen=seen,
        )

    if isinstance(node, NumberLiteral):
        kind = plain_input_type(node, is_bound=ValueBindings.has_value_binding)
        return TypeSpec.primitive(kind.value) if kind in (PineType.INT, PineType.FLOAT) else None
    if isinstance(node, Identifier):
        if node.name in _BAR_IDENTIFIERS:
            if node.name in authored_names:
                return None
            return TypeSpec.primitive(BUILTIN_VARS[node.name].value)
        if node.name in seen or node.name in ambiguous_names:
            return None
        found = definitions.get(node.name)
        if found is None:
            return None
        def_index, declaration = found
        if (
            def_index >= before_index
            or declaration.value is None
            or declaration.is_var
            or declaration.is_varip
            or declaration.name in assigned_names
        ):
            return None
        initializer = _numeric_type(
            declaration.value,
            definitions,
            before_index=def_index,
            assigned_names=assigned_names,
            ambiguous_names=ambiguous_names,
            authored_names=authored_names,
            seen=seen | {node.name},
        )
        return _numeric_assignment_type(declaration, initializer)
    if isinstance(node, UnaryOp):
        if node.op not in {"+", "-"}:
            return None
        return resolve_operator(node.op, (infer(node.operand),))[0]
    if isinstance(node, BinOp):
        if node.op not in _ARITHMETIC_OPS:
            return None
        return resolve_operator(node.op, (infer(node.left), infer(node.right)))[0]
    if isinstance(node, Ternary):
        if not _is_numeric_comparison(
            node.condition,
            definitions,
            before_index=before_index,
            assigned_names=assigned_names,
            ambiguous_names=ambiguous_names,
            authored_names=authored_names,
            seen=seen,
        ):
            return None
        return resolve_operator("?:", (
            TypeSpec.primitive("bool"), infer(node.true_val), infer(node.false_val),
        ))[0]
    if isinstance(node, FuncCall):
        namespace, name = _call_name(node)
        if namespace == "input" and name in {"int", "float"}:
            return fixed_builtin_result(namespace, name, len(node.args) + len(node.kwargs))
        # Keep the TA proof intentionally evidence-bound to Wellman's ATRs.
        if namespace != "ta" or name != "atr":
            return None
        arguments = _bound_ta_arguments(node, name)
        length = arguments.get("length")
        if not _is_fixed_int_length(
            length,
            definitions,
            before_index=before_index,
            ambiguous_names=ambiguous_names,
        ):
            return None
        if isinstance(length, Identifier):
            _def_index, declaration = definitions[length.name]
            if (
                declaration.is_var
                or declaration.is_varip
                or length.name in assigned_names
            ):
                return None
        return fixed_builtin_result(namespace, name, len(arguments))
    return None


def _is_numeric_comparison(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    assigned_names: set[str],
    ambiguous_names: frozenset[str],
    authored_names: frozenset[str],
    seen: frozenset[str] = frozenset(),
) -> bool:
    """Whether ``node`` is a comparator over two proven numeric operands."""

    return (
        isinstance(node, BinOp)
        and node.op in _COMPARISON_OPS
        and all(
            _numeric_type(
                operand, definitions, before_index=before_index,
                assigned_names=assigned_names, ambiguous_names=ambiguous_names,
                authored_names=authored_names, seen=seen,
            ) is not None
            for operand in (node.left, node.right)
        )
    )


def _resolve_choice(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    seen: frozenset[str] = frozenset(),
    ambiguous_names: frozenset[str] = frozenset(),
    aliases: tuple[VarDecl, ...] = (),
) -> tuple[Ternary, int, tuple[VarDecl, ...]] | None:
    """Resolve one inline or top-level-aliased ternary length expression."""

    if isinstance(node, Ternary):
        return node, before_index, aliases
    if (
        not isinstance(node, Identifier)
        or node.name in seen
        or node.name in ambiguous_names
    ):
        return None
    found = definitions.get(node.name)
    if found is None:
        return None
    def_index, declaration = found
    if def_index >= before_index or declaration.value is None:
        return None
    return _resolve_choice(
        declaration.value,
        definitions,
        before_index=def_index,
        seen=seen | {node.name},
        ambiguous_names=ambiguous_names,
        aliases=aliases + (declaration,),
    )


def _depends_on_series(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    seen: frozenset[str] = frozenset(),
    ambiguous_names: frozenset[str] = frozenset(),
) -> bool:
    """Conservatively identify a condition that is definitely bar-varying.

    A stable input/timeframe selector was already supported by the ordinary
    one-object runtime-reset route.  Expanding it would be semantically valid
    but would churn generated output and state for no benefit, so this pass is
    enabled only when a series dependency is visible through simple top-level
    aliases.
    """

    if isinstance(node, Identifier):
        if node.name in _BAR_IDENTIFIERS:
            return True
        if node.name in seen or node.name in ambiguous_names:
            return False
        found = definitions.get(node.name)
        if found is None:
            return False
        def_index, declaration = found
        if def_index >= before_index or declaration.value is None:
            return False
        return _depends_on_series(
            declaration.value,
            definitions,
            before_index=def_index,
            seen=seen | {node.name},
            ambiguous_names=ambiguous_names,
        )
    if isinstance(node, Subscript):
        return True
    if isinstance(node, (BinOp,)):
        return _depends_on_series(
            node.left, definitions, before_index=before_index, seen=seen,
            ambiguous_names=ambiguous_names,
        ) or _depends_on_series(
            node.right, definitions, before_index=before_index, seen=seen,
            ambiguous_names=ambiguous_names,
        )
    if isinstance(node, UnaryOp):
        return _depends_on_series(
            node.operand, definitions, before_index=before_index, seen=seen,
            ambiguous_names=ambiguous_names,
        )
    if isinstance(node, Ternary):
        return any(
            _depends_on_series(
                child, definitions, before_index=before_index, seen=seen,
                ambiguous_names=ambiguous_names,
            )
            for child in (node.condition, node.true_val, node.false_val)
        )
    if isinstance(node, MemberAccess):
        if isinstance(node.object, Identifier):
            if node.object.name in {"barstate", "strategy"}:
                return True
            if node.object.name in {"input", "timeframe", "syminfo", "math"}:
                return False
        return _depends_on_series(
            node.object, definitions, before_index=before_index, seen=seen,
            ambiguous_names=ambiguous_names,
        )
    if isinstance(node, FuncCall):
        namespace, _name = _call_name(node)
        if namespace in {"ta", "strategy", "request"}:
            return True
        if namespace == "input":
            return False
        if namespace in {"math", "timeframe"}:
            return any(
                _depends_on_series(
                    arg, definitions, before_index=before_index, seen=seen,
                    ambiguous_names=ambiguous_names,
                )
                for arg in node.args
            )
        # Bare time/session functions and other calls are not admitted merely
        # because their result might be dynamic.  The bounded route requires a
        # dependency it can prove, keeping unknown UDF semantics unchanged.
        return False
    return False


def _plain_extrema_call(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    assigned_names: set[str],
    ambiguous_names: frozenset[str],
) -> tuple[Identifier, ASTNode] | None:
    """Return the effective native source and length of a bounded call."""

    if not isinstance(node, FuncCall):
        return None
    namespace, name = _call_name(node)
    if namespace != "ta" or name not in _EXTREMA_NAMES:
        return None
    arguments = _bound_ta_arguments(node, name)
    if not arguments:
        return None
    native = TA_LENGTH_ONLY_DEFAULT_SOURCE[name]
    native_type = TypeSpec.primitive(BUILTIN_VARS[native].value)
    source = arguments.get("source") or Identifier(name=native, loc=node.loc)
    # Native shadows were excluded by the program inventory. Follow only
    # unique, earlier declarations that preserve the source on every bar.
    while isinstance(source, Identifier):
        if source.name == native:
            return source, arguments["length"]
        found = definitions.get(source.name)
        if found is None or source.name in ambiguous_names or source.name in assigned_names:
            return None
        index, declaration = found
        if (index >= before_index or declaration.is_var or declaration.is_varip
                or _numeric_assignment_type(declaration, native_type) != native_type):
            return None
        source = declaration.value
        before_index = index
    return None


def _all_bound_names(program: Program) -> set[str]:
    """Collect authored binders so generated top-level names cannot collide."""

    names: set[str] = set()
    for node, _depth in iter_ast_nodes(program):
        if isinstance(node, VarDecl):
            names.add(node.name)
        if isinstance(node, (FuncDef, MethodDef)):
            names.add(node.name)
        params = getattr(node, "params", None)
        if isinstance(params, list):
            names.update(name for name in params if isinstance(name, str))
        var = getattr(node, "var", None)
        if isinstance(var, str):
            names.add(var)
        vars_ = getattr(node, "vars", None)
        if isinstance(vars_, list):
            names.update(name for name in vars_ if isinstance(name, str))
        tuple_names = getattr(node, "names", None)
        if isinstance(tuple_names, list):
            names.update(name for name in tuple_names if isinstance(name, str))
    return names


def _assigned_names(program: Program) -> set[str]:
    """Return top-level-scope names explicitly written anywhere in a bar.

    Assignments nested in control flow still mutate the surrounding Pine
    variable.  Callable bodies are included conservatively as well: even an
    authored-invalid attempt to mutate a global dependency must not become
    executable merely because this lowering ran first.
    """

    names: set[str] = set()
    for node, _depth in iter_ast_nodes(program):
        if isinstance(node, Assignment) and isinstance(node.target, Identifier):
            names.add(node.target.name)
        if isinstance(node, TupleAssign):
            names.update(node.names)
    return names


def _dependency_declarations(
    node,
    definitions: dict[str, tuple[int, VarDecl]],
    *,
    before_index: int,
    ambiguous_names: frozenset[str] = frozenset(),
    authored_names: frozenset[str] = frozenset(),
) -> tuple[dict[str, VarDecl], bool]:
    """Resolve all visible top-level aliases transitively used by ``node``."""

    dependencies: dict[str, VarDecl] = {}
    valid = True

    def walk(current, limit: int) -> None:
        nonlocal valid
        if not isinstance(current, ASTNode):
            return
        if isinstance(current, Identifier):
            if current.name in ambiguous_names:
                valid = False
                return
            found = definitions.get(current.name)
            if found is None:
                if current.name in authored_names:
                    # A tuple/loop/callable/other authored binder is not a
                    # visible unique top-level VarDecl in this bounded model.
                    # It must not be mistaken for an external Pine builtin.
                    valid = False
                return
            def_index, declaration = found
            if def_index >= limit:
                # A known global exists, but not yet at this authored lexical
                # point.  Treat it as an invalid forward reference rather than
                # silently compiling against a first-bar default.
                valid = False
                return
            if current.name in dependencies:
                return
            dependencies[current.name] = declaration
            walk(declaration.value, def_index)
            return
        if isinstance(current, (FuncDef, MethodDef)):
            return
        for child in syntax_children(current):
            walk(child, limit)

    walk(node, before_index)
    return dependencies, valid


def expand_finite_choice_extrema_lengths(program: Program) -> Program:
    """Return ``program`` with the bounded finite-choice extrema lowering.

    The parser's original tree is left untouched.  This matters because the
    support checker runs on the authored program and because callers may reuse
    a parsed AST in tests or diagnostics.
    """

    if not isinstance(program, Program):
        return program

    definition_occurrences: dict[str, list[tuple[int, VarDecl]]] = {}
    for index, statement in enumerate(program.body):
        if isinstance(statement, VarDecl):
            definition_occurrences.setdefault(statement.name, []).append(
                (index, statement)
            )
    definitions = {
        name: occurrences[-1]
        for name, occurrences in definition_occurrences.items()
    }
    ambiguous_names = frozenset(
        name
        for name, occurrences in definition_occurrences.items()
        if len(occurrences) != 1
    )
    top_level_tuple_names = frozenset(
        name
        for statement in program.body
        if isinstance(statement, TupleAssign)
        for name in statement.names
    )
    used_names = _all_bound_names(program)
    # A script-scope declaration named apart from a built-in variable still
    # shadows the spelling the script wrote for it.
    from .pine_spelling import AUTHORED_SCRIPT_NAMES
    private_names = (program.annotations or {}).get(AUTHORED_SCRIPT_NAMES, {})
    authored_names = frozenset(used_names) | frozenset(private_names.values())
    if authored_names.intersection({"ta", "input"} | _BAR_IDENTIFIERS):
        # Namespace or bar-series spellings shadowed by any authored binder
        # cannot be proven to denote Pine's native values in this pre-analysis
        # pass.  Fail closed for the whole bounded transform.
        return program
    assigned_names = _assigned_names(program)
    counter = 0

    def fresh_choice_names() -> tuple[str, str, str]:
        nonlocal counter
        while True:
            counter += 1
            candidates = tuple(
                f"pf_ta_length_choice_{counter}_{suffix}"
                for suffix in ("selected", "true", "false")
            )
            if not any(candidate in used_names for candidate in candidates):
                used_names.update(candidates)
                return candidates

    body: list = []
    for index, statement in enumerate(program.body):
        if not isinstance(statement, VarDecl):
            body.append(statement)
            continue
        if (
            statement.name in ambiguous_names
            or statement.name in top_level_tuple_names
            or statement.is_var
            or statement.is_varip
            or statement.type_hint not in (None, "float")
        ):
            # Rolling extrema return float; lowering must not erase an authored
            # duplicate/persistent result binder or incompatible result
            # annotation via the synthetic per-bar selection.
            body.append(statement)
            continue

        call = statement.value
        matched = _plain_extrema_call(
            call, definitions, before_index=index,
            assigned_names=assigned_names, ambiguous_names=ambiguous_names,
        )
        if matched is None:
            body.append(statement)
            continue
        source, length_node = matched
        resolved_choice = _resolve_choice(
            length_node,
            definitions,
            before_index=index,
            ambiguous_names=ambiguous_names,
        )
        if resolved_choice is None:
            body.append(statement)
            continue
        choice, choice_index, choice_aliases = resolved_choice
        if any(
            declaration.type_hint not in (None, "int")
            for declaration in choice_aliases
        ):
            body.append(statement)
            continue
        if not _is_numeric_comparison(
            choice.condition,
            definitions,
            before_index=choice_index,
            assigned_names=assigned_names,
            ambiguous_names=ambiguous_names,
            authored_names=authored_names,
        ):
            body.append(statement)
            continue
        if not _depends_on_series(
            choice.condition,
            definitions,
            before_index=choice_index,
            ambiguous_names=ambiguous_names,
        ):
            body.append(statement)
            continue
        if not _is_fixed_int_length(
            choice.true_val,
            definitions,
            before_index=choice_index,
            ambiguous_names=ambiguous_names,
        ) or not _is_fixed_int_length(
            choice.false_val,
            definitions,
            before_index=choice_index,
            ambiguous_names=ambiguous_names,
        ):
            body.append(statement)
            continue

        dependencies, dependencies_valid = _dependency_declarations(
            length_node,
            definitions,
            before_index=index,
            ambiguous_names=ambiguous_names,
            authored_names=authored_names,
        )
        if not dependencies_valid or any(
            declaration.is_var
            or declaration.is_varip
            or name in assigned_names
            for name, declaration in dependencies.items()
        ):
            body.append(statement)
            continue

        selected_name, true_name, false_name = fresh_choice_names()

        true_call = replace(call, args=copy.deepcopy([source, choice.true_val]), kwargs={})
        false_call = replace(call, args=copy.deepcopy([source, choice.false_val]), kwargs={})
        true_decl = VarDecl(
            name=true_name,
            value=true_call,
            loc=call.loc,
        )
        false_decl = VarDecl(
            name=false_name,
            value=false_call,
            loc=call.loc,
        )
        selected_length_decl = VarDecl(
            name=selected_name,
            value=copy.deepcopy(length_node),
            loc=call.loc,
        )
        selected = Ternary(
            condition=BinOp(
                left=Identifier(name=selected_name, loc=call.loc),
                op="==",
                right=copy.deepcopy(choice.true_val),
                loc=call.loc,
            ),
            true_val=Identifier(name=true_name, loc=call.loc),
            false_val=Identifier(name=false_name, loc=call.loc),
            loc=call.loc,
        )

        body.extend((
            selected_length_decl,
            true_decl,
            false_decl,
            replace(statement, value=selected),
        ))

    return replace(program, body=body)
