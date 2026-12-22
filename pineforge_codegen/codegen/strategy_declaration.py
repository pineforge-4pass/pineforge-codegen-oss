"""Bind strategy declaration settings and prove their constant values once."""

import json
from collections import Counter
from dataclasses import replace

from ..ast_nodes import (
    EnumDecl, FuncDef, Identifier, NumberLiteral, StrategyDecl, TypeDecl, UnaryOp, VarDecl,
)
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..limits import iter_ast_nodes
from ..pine_spelling import expr_start
from ..signatures import MATH_CONSTANTS, STRATEGY_PARAMETERS, STRATEGY_SIZING_CONSTANTS
from .constant_fold import (
    NON_CONSTANT, NamedConstant, fold_constant_binding, fold_constant_expression,
)
from .tables import DAYOFWEEK_MAP, NAME_ECHO_STRING_MEMBERS


DECLARATION_VALUES = "pf_strategy_declaration_values"
DECLARATION_CONSTANTS = "pf_strategy_declaration_constants"
DECLARATION_ONLY_CONSTANT = "pf_strategy_declaration_only_constant"
_NAMED_CONSTANTS = {
    f"strategy.{name}": NamedConstant(f"strategy.{name}", name.rsplit(".", 1)[-1])
    for name in (
        "commission.percent",
        "commission.cash_per_order", "commission.cash_per_contract",
        "long", "short", "oca.none", "oca.cancel", "oca.reduce",
        "direction.all", "direction.long", "direction.short",
    )
}
_NAMED_CONSTANTS.update({
    name: NamedConstant(name, item.value)
    for name, item in STRATEGY_SIZING_CONSTANTS.items()
})
_NAMED_CONSTANTS.update({
    f"{namespace}.{member}": NamedConstant(f"{namespace}.{member}", member)
    for namespace in ("currency", "format")
    for member in NAME_ECHO_STRING_MEMBERS[namespace]
})
_NAMED_CONSTANTS.update({
    f"scale.{member}": NamedConstant(f"scale.{member}", member)
    for member in ("left", "right", "none")
})
_NAMED_CONSTANTS.update({f"math.{name}": value for name, value in MATH_CONSTANTS.items()})
_NAMED_CONSTANTS.update({f"dayofweek.{name}": int(value) for name, value in DAYOFWEEK_MAP.items()})
# Settings that take a word, and for each word the constant that holds it as its
# own text. The text need not be the constant's name: strategy.cash is
# "cash_per_order". The scale constants have a type of their own, so no text
# stands for them.
_SETTING_WORDS = {
    setting: {constant.value: constant for name, constant in _NAMED_CONSTANTS.items()
              if name.rpartition(".")[0] == namespace}
    for setting, namespace in (
        ("default_qty_type", "strategy"), ("commission_type", "strategy.commission"),
        ("currency", "currency"), ("format", "format"),
    )
}
# The values of a setting as TradingView lists them when it refuses another text
# (CE10036). A setting without a row here ignores a text it does not know.
POSSIBLE_VALUES = {
    "default_qty_type": ("fixed", "cash_per_order", "percent_of_equity"),
    "commission_type": ("percent", "cash_per_contract", "cash_per_order"),
    "close_entries_rule": ("FIFO", "ANY"),
    "format": ("inherit", "price", "volume", "percent"),
}


def _error(node, message, *, filename, location=None):
    raise CompileError([Diagnostic(
        level=Level.ERROR,
        phase=Phase.ANALYZER,
        location=location or node.loc or SourceLocation(file=filename, line=1, col=1, end_col=1),
        message=message,
    )])


def _range_location(argument):
    """Point to the argument's first token, including the number after a sign."""
    loc = expr_start(argument).loc
    if (isinstance(argument, UnaryOp) and isinstance(argument.operand, NumberLiteral)
            and loc and argument.operand.loc and loc.line == argument.operand.loc.line):
        return replace(loc, end_col=argument.operand.loc.end_col)
    return loc


def strategy_arguments(node, filename="<input>"):
    """Bind positionals before keywords; a parameter can be supplied once."""
    expected_count, actual_count = len(STRATEGY_PARAMETERS), len(node.args)
    if actual_count > expected_count:
        _error(
            node.args[expected_count],
            f"strategy(): too many positional arguments (expected {expected_count}, got {actual_count})",
            filename=filename,
        )
    arguments = dict(zip(STRATEGY_PARAMETERS, node.args))
    for name, argument in node.kwargs.items():
        if name in arguments:
            _error(
                argument,
                f"strategy(): argument '{name}' passed both positionally and by keyword",
                filename=filename,
            )
        arguments[name] = argument
    return arguments


def declaration_only_constants(program):
    """Find constant carriers whose reads all end in declaration arguments.

    Walk syntax once and propagate escapes back through initializer dependencies.
    Runtime reads, including reads from a callable, retain the ordinary checks.
    """
    declarations = [node for node in program.body if isinstance(node, VarDecl)]
    counts = Counter(node.name for node in declarations)
    seeds = {node.name for statement in program.body if isinstance(statement, StrategyDecl)
             for node, _depth in iter_ast_nodes(statement)
             if isinstance(node, Identifier) and node.name in counts}
    if not seeds:
        return set()
    known_values, candidates = {}, {}
    for statement in program.body:
        if isinstance(statement, VarDecl):
            binding = fold_constant_binding(
                statement.value, known_values, _NAMED_CONSTANTS, declaration=statement)
            if (binding is not None and counts[statement.name] == 1
                    and not statement.is_var and not statement.is_varip
                    and (statement.annotations or {}).get("qualifier") not in ("series", "simple")):
                candidates[statement.name] = statement
                known_values[statement.name] = binding
            else:
                known_values[statement.name] = NON_CONSTANT
        elif isinstance(statement, (FuncDef, EnumDecl, TypeDecl)):
            known_values[statement.name] = NON_CONSTANT
    dependencies, escapes = {}, set()
    for statement in program.body:
        reads = {node.name for node, _depth in iter_ast_nodes(statement)
                 if isinstance(node, Identifier) and node.name in candidates}
        if isinstance(statement, VarDecl) and candidates.get(statement.name) is statement:
            dependencies[statement.name] = reads
        elif not isinstance(statement, StrategyDecl):
            escapes.update(reads)
    allowed = set()
    pending = list(seeds.intersection(candidates))
    while pending:
        name = pending.pop()
        if name in allowed:
            continue
        allowed.add(name)
        pending.extend(dependencies.get(name, ()))
    for name, reads in dependencies.items():
        if name not in allowed:
            escapes.update(reads)
    pending = list(escapes)
    while pending:
        for name in dependencies.get(pending.pop(), ()):
            if name not in escapes:
                escapes.add(name)
                pending.append(name)
    return {id(candidates[name]) for name in allowed - escapes}


def _binding_value(statement, known_values, reassigned_names, **fold_context):
    """Keep the typed binding for both specialization and declaration analysis."""
    if (not isinstance(statement, VarDecl) or statement.is_var or statement.is_varip
            or statement.name in reassigned_names
            or (statement.annotations or {}).get("qualifier") in ("series", "simple")):
        return NON_CONSTANT
    binding = fold_constant_binding(statement.value, known_values, _NAMED_CONSTANTS, **fold_context)
    return binding if binding is not None else NON_CONSTANT


def strategy_setting(program, statement, name, reassigned_names):
    """Read one setting during request specialization, before analysis."""
    values = (statement.annotations or {}).get(DECLARATION_VALUES)
    if values is not None:
        return values.get(name)
    try:
        argument = strategy_arguments(statement).get(name)
    except CompileError:
        # Analysis owns the located declaration diagnostic.
        return None
    if argument is None:
        return None
    known_values = {}
    for prior in program.body:
        if prior is statement:
            break
        if isinstance(prior, (VarDecl, FuncDef, EnumDecl, TypeDecl)):
            known_values[prior.name] = _binding_value(
                prior, known_values, reassigned_names, declaration=prior)
    value, proven = fold_constant_expression(argument, known_values, _NAMED_CONSTANTS)
    return value if proven else None


def resolve_strategy_declarations(ctx, bindings, reassigned_names, filename, budget=None):
    """Resolve only preceding, nonpersistent, never-reassigned declarations.

    Analysis supplies lexical reassignment information after visiting the
    program. Folding still proceeds in source order so a later declaration
    cannot supply a value to an earlier strategy setting.
    """
    from .base import DeclarationReads

    program = ctx.ast
    reads = DeclarationReads(ctx, bindings, budget)
    known_values = {}
    parameters = {}
    declaration_only = declaration_only_constants(program)
    last_declaration = max(
        (index for index, node in enumerate(program.body) if isinstance(node, StrategyDecl)),
        default=-1,
    )
    # A setting can order the original number without changing chart storage.
    # Its other uses cannot narrow a double the chart already keeps.
    ordered = reads._ordered_int_reads(
        program.body, (node for node in program.body if isinstance(node, StrategyDecl)),
    )
    for index, statement in enumerate(program.body):
        if index > last_declaration:
            break
        if budget is not None and index % 128 == 0:
            budget.check(statement.loc, Phase.ANALYZER)
        if isinstance(statement, VarDecl):
            binding = _binding_value(
                statement, known_values, reassigned_names,
                storage_type=reads.member_type(statement, ordered), reads=reads,
            )
            known_values[statement.name] = binding
            if binding is NON_CONSTANT:
                continue
            value = binding.value
            if (id(statement) in declaration_only and isinstance(value, NamedConstant)
                    and value.spelling.startswith("scale.")):
                statement.annotations = {
                    **(statement.annotations or {}), DECLARATION_ONLY_CONSTANT: True,
                }
            reads._collect_known_var(statement)
        elif isinstance(statement, (FuncDef, EnumDecl, TypeDecl)):
            known_values[statement.name] = NON_CONSTANT
        elif isinstance(statement, StrategyDecl):
            values = {}
            constants = {}
            for name, argument in strategy_arguments(statement, filename).items():
                value, proven = fold_constant_expression(
                    argument, known_values, _NAMED_CONSTANTS, reads=reads)
                if not proven:
                    _error(
                        argument,
                        f"strategy(): setting '{name}' must be a compile-time constant",
                        filename=filename,
                    )
                if (name == "slippage" and type(value) in (int, float)
                        and (value < 0 or value > 1_000_000)):
                    _error(
                        argument,
                        'strategy() requires "slippage" between 0 and 1000000 inclusive '
                        '(TradingView CE10041).',
                        filename=filename, location=_range_location(argument),
                    )
                if (name in ("margin_long", "margin_short")
                        and type(value) in (int, float) and value < 0):
                    _error(
                        argument,
                        f'strategy() requires a nonnegative "{name}" value (TradingView CE10039).',
                        filename=filename, location=_range_location(argument),
                    )
                # A constant is its text: the value counts, not the spelling.
                word = value.value if isinstance(value, NamedConstant) else value
                if isinstance(word, str):
                    if name in POSSIBLE_VALUES and word not in POSSIBLE_VALUES[name]:
                        possible = json.dumps(POSSIBLE_VALUES[name])
                        _error(
                            argument,
                            f'Invalid value "{word}" for "{name}" parameter of the "strategy()" '
                            f"function. Possible values: {possible}",
                            filename=filename, location=_range_location(argument),
                        )
                    value = _SETTING_WORDS.get(name, {}).get(word, value)
                constants[name] = value
                values[name] = value.spelling if isinstance(value, NamedConstant) else value
            statement.annotations = {
                **(statement.annotations or {}),
                DECLARATION_VALUES: values,
                DECLARATION_CONSTANTS: constants,
            }
            parameters.update(values)
    return parameters
