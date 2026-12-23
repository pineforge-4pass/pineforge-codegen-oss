"""Bind strategy declaration settings and prove their constant values once."""

import json
import math
from dataclasses import replace

from ..ast_nodes import (
    EnumDecl, FuncDef, NumberLiteral, StrategyDecl, TypeDecl, UnaryOp, VarDecl,
)
from ..builtin_constants import CONSTANTS
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from ..intrinsic_binding import number_range_refusal, signature_problem, signature_refusal
from ..loop_types import LoopTypeSources, has_float_type
from ..pine_spelling import expr_start
from ..signatures import (
    MATH_CONSTANTS, STRATEGY_DECLARATION, STRATEGY_PARAMETERS,
    STRATEGY_PARAMS_BY_NAME, STRATEGY_SIZING_CONSTANTS,
)
from ..symbols import PineType, TypeSpec
from .constant_fold import (
    NON_CONSTANT, NamedConstant, fold_constant_binding, fold_constant_expression, nominal_type,
)
from .types import known_scalar_pine_type


DECLARATION_VALUES = "pf_strategy_declaration_values"
DECLARATION_CONSTANTS = "pf_strategy_declaration_constants"
# A constant can also be an operand, e.g. two styles can be compared to
# choose a setting even though no setting takes a plot style.
_NAMED_CONSTANTS = {
    **{name: NamedConstant(name, name.rpartition(".")[2])
       for name in ("strategy.long", "strategy.short")},
    **{name: NamedConstant(name, item.value)
       for name, item in STRATEGY_SIZING_CONSTANTS.items()},
    **{name: (NamedConstant(name, constant.value)
              if isinstance(constant.value, str) else constant.value)
       for name, constant in CONSTANTS.items()},
    **{f"math.{name}": value for name, value in MATH_CONSTANTS.items()},
}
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


def _error(node, message, hint=None, *, filename, location=None):
    raise CompileError([Diagnostic(
        level=Level.ERROR,
        phase=Phase.ANALYZER,
        location=location or node.loc or SourceLocation(file=filename, line=1, col=1, end_col=1),
        message=message,
        hint=hint,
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
    # What is left: a name TradingView doesn't have, or no title.
    problem = signature_problem(STRATEGY_DECLARATION, node)
    if problem is not None:
        _error(problem.at or node, *render_diagnostic("PF-E1088", {
            "name": STRATEGY_DECLARATION.name, "message": signature_refusal(problem),
            "spelled": problem.spelled,
        }), filename=filename)
    return arguments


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
    last_declaration = max(
        (index for index, node in enumerate(program.body) if isinstance(node, StrategyDecl)),
        default=-1,
    )
    type_sources = None

    def whole_number(argument, name, value):
        """The number of a setting that wants a whole one. TradingView goes by
        the type: it refuses ``2.0`` and takes ``6 / 2``."""
        nonlocal type_sources
        written = isinstance(argument, NumberLiteral)
        if not written and type_sources is None:
            type_sources = LoopTypeSources(program)
        if (isinstance(argument.value, float) if written
                else has_float_type(argument, type_sources, bindings)):
            kind = "literal float" if written else "const float"
            _error(argument, *render_diagnostic("PF-E1088", {
                "name": "strategy", "message": f"needs a whole number for '{name}'",
                "spelled": f'CE10123: An argument of "{kind}" type was used but a "const int" '
                           "is expected",
            }), filename=filename, location=_range_location(argument))
        return int(value) if math.isfinite(value) else value

    for index, statement in enumerate(program.body):
        if index > last_declaration:
            break
        if budget is not None and index % 128 == 0:
            budget.check(statement.loc, Phase.ANALYZER)
        if isinstance(statement, VarDecl):
            binding = _binding_value(
                statement, known_values, reassigned_names,
                storage_type=reads.member_type(statement), reads=reads,
            )
            known_values[statement.name] = binding
            if binding is NON_CONSTANT:
                continue
            reads._collect_known_var(statement)
        elif isinstance(statement, (FuncDef, EnumDecl, TypeDecl)):
            known_values[statement.name] = NON_CONSTANT
        elif isinstance(statement, StrategyDecl):
            values = {}
            constants = {}
            for name, argument in strategy_arguments(statement, filename).items():
                value, proven = fold_constant_expression(
                    argument, known_values, _NAMED_CONSTANTS, reads=reads)
                if not proven or value is None:
                    _error(
                        argument,
                        f"strategy(): setting '{name}' must be a compile-time constant",
                        filename=filename, location=_range_location(argument),
                    )
                parameter = STRATEGY_PARAMS_BY_NAME[name]
                scalar = value.value if isinstance(value, NamedConstant) else value
                actual = nominal_type(value) or TypeSpec.primitive(known_scalar_pine_type(scalar).value)
                expected = parameter.type_spec or TypeSpec.primitive(parameter.pine_type.value)
                if (type(value) in (int, float)
                        and parameter.pine_type in (PineType.INT, PineType.FLOAT)):
                    if parameter.pine_type is PineType.INT:
                        value = whole_number(argument, name, value)
                    refusal = number_range_refusal("strategy", parameter, value)
                    if refusal is not None:
                        _error(argument, *refusal, filename=filename,
                               location=_range_location(argument))
                elif actual != expected:
                    _error(argument, *render_diagnostic("PF-E2095", {
                        "function_name": "strategy", "name": name,
                        "argument_type": str(actual), "parameter_type": str(expected),
                    }), filename=filename, location=_range_location(argument))
                elif parameter.pine_type is PineType.STRING:
                    # Only text settings use the word to look up a host spelling.
                    word = scalar
                    if name in POSSIBLE_VALUES and word not in POSSIBLE_VALUES[name]:
                        possible = json.dumps(POSSIBLE_VALUES[name])
                        _error(
                            argument,
                            f'Invalid value "{word}" for "{name}" parameter of the "strategy()" '
                            f"function. Possible values: {possible}",
                            filename=filename, location=_range_location(argument),
                        )
                    value = _SETTING_WORDS.get(name, {}).get(word, word)
                constants[name] = value
                values[name] = value.spelling if isinstance(value, NamedConstant) else value
            statement.annotations = {
                **(statement.annotations or {}),
                DECLARATION_VALUES: values,
                DECLARATION_CONSTANTS: constants,
            }
            parameters.update(values)
    return parameters
