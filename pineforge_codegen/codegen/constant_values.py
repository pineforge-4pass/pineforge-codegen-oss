"""Typed, lexical constant proofs for arguments with a constant contract."""

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, replace

from ..ast_nodes import (
    ASTNode, Assignment, BinOp, BoolLiteral, ColorLiteral, EnumDecl, ExprStmt, FuncCall,
    FuncDef, Identifier, IfStmt, MemberAccess, MethodDef, NumberLiteral, StringLiteral,
    SwitchStmt, Ternary, TypeDecl, UnaryOp, VarDecl,
)
from ..limits import MAX_NESTING_DEPTH, TimeBudget, iter_ast_nodes
from ..method_binding import bind_function_defaults
from ..security_contexts import ScriptIndex
from ..signatures import INPUT_FUNCTIONS, MATH_CONSTANTS, STRATEGY_SIZING_CONSTANTS
from ..symbols import PineType
from ..builtin_constants import CONSTANTS
from .color_constants import COLOR_PARAMETERS, color_arguments, literal_color_value
from .constant_fold import (
    MISSING_INT64, FoldedBinding, fold_constant_binding, fold_constant_expression,
)
from .types import known_scalar_pine_type
from .tables import PINE_TYPE_TO_CPP, _bind_kwargs_aligned


# Every constant that is a text or a number, as a script spells it. One of a
# type of its own is neither.
SCALAR_CONSTANTS = {
    **{f"math.{name}": value for name, value in MATH_CONSTANTS.items()},
    **{name: constant.value for name, constant in STRATEGY_SIZING_CONSTANTS.items()},
    **{name: constant.value for name, constant in CONSTANTS.items()
       if constant.type_spec.kind == "primitive"},
}


@dataclass(frozen=True)
class ConstantValue:
    pine_type: PineType
    value: object
    cut: bool = False  # a color of which a part lay outside 0 to 255


def _color_literal(value, loc=None):
    return ColorLiteral(value=f"#{value & 0xFFFFFF:06x}{value >> 24:02x}", loc=loc)


_LITERALS = {
    PineType.INT: NumberLiteral, PineType.FLOAT: NumberLiteral,
    PineType.BOOL: BoolLiteral, PineType.STRING: StringLiteral,
    PineType.COLOR: _color_literal,
}
# The questions that also follow the result of a script function.
_THROUGH_FUNCTIONS = ("round", "color")
_OPERANDS = {
    UnaryOp: ("operand",), BinOp: ("left", "right"),
    Ternary: ("condition", "true_val", "false_val"),
}


def input_default_contract(call):
    callee = call.callee
    if (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
            and callee.object.name == "input"):
        intrinsic = INPUT_FUNCTIONS.get(callee.member)
        return intrinsic.default_contract if intrinsic is not None else None
    return None


def constant_number(owner, program, expr, contract="number") -> int | float | None:
    """A proven numeric value at this lexical read, never an input default."""
    if expr is None:
        return None
    resolver = getattr(owner, "_constant_default_resolver", None)
    if resolver is None:
        resolver = owner._constant_default_resolver = ConstantResolver(
            program, getattr(owner, "_budget", None))
    return resolver.numeric_value(expr, contract=contract)


class ConstantResolver:
    """Resolve the constants a script writes, by name or by expression.

    Binding identity, rather than a variable's spelling, owns the cache.
    General expression proofs require explicit const declarations. An argument
    that has to be constant is worked out however it is written: a name has the
    value that it holds where the call stands ("held"). Bare
    inputs can additionally follow inferred constant expression bindings.
    Numeric checks can follow immutable locals too: they need a Pine value,
    not a default that can be substituted in the native input preamble.
    """

    def __init__(self, program, budget=None):
        self.index = ScriptIndex(program)
        self.budget = budget or TimeBudget("<input>")
        # A type or an enum of the script hides the constants of its name.
        own = {node.name for node in program.body if isinstance(node, (EnumDecl, TypeDecl))}
        self.constants = {name: value for name, value in SCALAR_CONSTANTS.items()
                          if name.partition(".")[0] not in own}
        self.order = {}
        # A declaration's or a write's id -> the statements of its block.
        self.blocks = {}
        declarations = Counter()
        pending = [program]
        while pending:
            node = pending.pop()
            if isinstance(node, ASTNode):
                self.order[id(node)] = len(self.order)
                if isinstance(node, VarDecl):
                    declarations[self.index.decl_binding.get((id(node), node.name))] += 1
                pending.extend(reversed([value for key, value in vars(node).items()
                                         if key not in ("annotations", "loc")]))
            elif isinstance(node, (list, tuple)):
                self.blocks.update((id(statement), node) for statement in node
                                   if isinstance(statement, (VarDecl, Assignment)))
                pending.extend(reversed(node))
            elif isinstance(node, dict):
                pending.extend(reversed(list(node.values())))
        self.cache = {}
        self.active = set()
        self.ambiguous = {binding for binding, count in declarations.items() if count > 1}
        self.declaration_counts = Counter(self.index.decl_binding.values())
        # A binding -> whether each write to it stands beside its declaration.
        self.written_in_line = {}
        self._immutable_sources = {}
        self._results = {}
        self._calling = set()
        self._found = {}

    @classmethod
    def for_program(cls, owner, program):
        """Share the pass's lexical index with argument and strategy proofs."""
        resolver = getattr(owner, "_constant_default_resolver", None)
        if resolver is None or resolver.index.program is not program:
            resolver = owner._constant_default_resolver = cls(program, owner._budget)
        return resolver

    def immutable_source(self, expr):
        """Follow only earlier, unambiguous, nonpersistent single assignments."""
        path = []
        while isinstance(expr, Identifier):
            self.budget.check(expr.loc)
            binding = self.index.refs.get(id(expr))
            declaration = self.index.decls.get(binding)
            if (declaration is None or binding in self.index.unstable
                    or self.declaration_counts[binding] != 1
                    or self.order.get(id(declaration.value), len(self.order))
                    >= self.order.get(id(expr), -1)):
                break
            if binding in self._immutable_sources:
                expr = self._immutable_sources[binding]
                break
            path.append(binding)
            expr = declaration.value
        for binding in path:
            self._immutable_sources[binding] = expr
        return expr

    def stable_source(self, expr):
        """Follow immutable aliases for a value proof, never for re-execution."""
        seen = set()
        while isinstance(expr, Identifier):
            self.budget.check(expr.loc)
            binding = self.index.refs.get(id(expr))
            declaration = self.index.decls.get(binding)
            if (declaration is None or binding in seen or binding in self.index.unstable
                    or binding in self.ambiguous or declaration.value is None
                    or self.order[id(declaration)] >= self.order[id(expr)]):
                break
            seen.add(binding)
            expr = declaration.value
        return expr

    def held_text(self, expr) -> str | None:
        """The constant text that ``expr`` is where it stands."""
        proof = self.expression(expr, contract="held")
        return proof.value if proof is not None and proof.pine_type == PineType.STRING else None

    def given(self, read: Identifier):
        """The statement that gave ``read``, a variable of the script, the value
        it holds there (``_given``)."""
        binding = self.index.refs[id(read)]
        return self._given(binding, self.index.decls[binding], read)

    def _given(self, binding, declaration, read):
        """The statement that gave a name the value it holds at ``read``.

        None where only the run can tell: a write in a branch, a loop or a
        function may not have run, a function reads the name at its calls, and
        a ``var`` keeps what a later statement gave it on the bar before."""
        writes = self.index.writes.get(binding)
        if not writes:
            return declaration

        def place(statement):
            return self.order[id(statement)]

        block = self.blocks.get(id(declaration), ())
        if binding not in self.written_in_line:
            self.written_in_line[binding] = all(
                write.op == ":=" and self.blocks.get(id(write)) is block for write in writes)
        if not self.written_in_line[binding]:
            return None
        reader = block[bisect_right(block, place(read), key=place) - 1]
        earlier = bisect_left(writes, place(reader), key=place)
        if (isinstance(reader, (FuncDef, MethodDef))
                or (earlier < len(writes) and (declaration.is_var or declaration.is_varip))):
            return None
        return writes[earlier - 1] if earlier else declaration

    def plain_string_default(self, expr) -> str | None:
        """Prove a bare input's string without using a runtime default."""
        proof = self._scalar(expr, 0, contract="input")
        # The getter and settings descriptor apply the same C-string boundary
        # to a proven value as to a written literal.
        if proof is not None and proof.pine_type == PineType.STRING:
            return proof.value
        return None

    def input_default(self, call):
        contract = input_default_contract(call)
        default = call.args[0] if call.args else call.kwargs.get("defval")
        if contract is None or contract.qualifier != "const" or default is None:
            return None
        # A constant or a builder written in the call retains its existing
        # emission. A builder reading a binding needs the same lexical proof as
        # a bare carrier: its member has not been assigned when static inputs
        # initialize.
        if not isinstance(default, Ternary) and not any(
                isinstance(node, Identifier) and id(node) in self.index.refs
                for node, _ in iter_ast_nodes(default)):
            return None
        proof = self.expression(default, contract="held")
        return proof if proof is not None and proof.pine_type == contract.pine_type else None

    def numeric_value(self, expr, *, contract):
        proof = self._scalar(expr, 0, contract=contract)
        if proof is not None and proof.pine_type in (PineType.INT, PineType.FLOAT):
            return proof.value
        return None

    def call_literal(self, call):
        """A call's constant result as a literal, or None."""
        value = self._scalar(call, 0, contract="round")
        return None if value is None else self._literal(value, call.loc)

    def cut_color(self, call):
        """The color that a script function makes of constants, as a literal, or None.

        Only one with a part outside 0 to 255: the function's own C++ gives any other.
        """
        if not self._is_script_call(call) or call.callee.name not in self._holders(self._is_rgb):
            return None
        value = self._scalar(call, 0, contract="color")
        return self._literal(value, call.loc) if value is not None and value.cut else None

    def rounds_to_digits(self, call):
        """Whether a call rounds to digits, itself or in a script function it goes through."""
        if not self._is_script_call(call):
            return self._is_digit_round(call)
        return call.callee.name in self._holders(self._is_digit_round)

    def _holders(self, wanted):
        """The script functions with a ``wanted`` call in their body or in a function they call."""
        if wanted.__name__ not in self._found:
            pending = [
                name for name, definition in self.index.funcs.items()
                if any(wanted(node) for statement in definition.body
                       for node, _ in iter_ast_nodes(statement))]
            found = self._found[wanted.__name__] = set(pending)
            while pending:
                for inner in self.index.calls.get(pending.pop(), ()):
                    self.budget.check(inner.loc)
                    caller = self.index.owner[id(inner)]
                    if caller is not None and caller not in found:
                        found.add(caller)
                        pending.append(caller)
        return self._found[wanted.__name__]

    def _is_builtin_call(self, node, namespace, member):
        return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and node.callee.member == member and isinstance(node.callee.object, Identifier)
                and node.callee.object.name == namespace
                and id(node.callee.object) not in self.index.refs)

    def _is_digit_round(self, node):
        return (self._is_builtin_call(node, "math", "round")
                and len(node.args) + len(node.kwargs) == 2)

    def _is_rgb(self, node):
        return self._is_builtin_call(node, "color", "rgb")

    def _is_script_call(self, node):
        return (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
                and node.callee.name in self.index.funcs)

    @staticmethod
    def _literal(value, loc):
        return _LITERALS[value.pine_type](value=value.value, loc=loc)

    @staticmethod
    def _in_slot(value, type_hint):
        """A constant as the declared type holds it, or None where the types differ."""
        if value is None or type_hint is None:
            return value
        if type_hint == "float" and value.pine_type == PineType.INT:
            value = ConstantValue(PineType.FLOAT, float(value.value))
        return value if value.pine_type.value == type_hint else None

    def _call(self, call, depth, frame, contract):
        """A script function's result, where every argument and all that its body reads is constant.

        The number of lines doesn't matter, and a call for an effect is no constant.
        """
        name = call.callee.name
        definition = self.index.funcs[name]
        if (depth > MAX_NESTING_DEPTH or not isinstance(definition, FuncDef)
                or name in self.index.overloaded or name in self._calling
                or id(call) not in self.index.call_ids):
            return None
        details = definition.annotations or {}
        arguments = (bind_function_defaults(definition.params, details.get("param_defaults", ()), call)
                     or _bind_kwargs_aligned(call.args, call.kwargs, definition.params))
        if len(arguments) != len(definition.params):
            return None
        hints = dict(zip(definition.params, details.get("param_type_hints", ())))
        body_frame = {}
        for parameter, argument in zip(definition.params, arguments):
            value = self._in_slot(
                self._scalar(argument, depth + 1, contract=contract, frame=frame), hints.get(parameter))
            if value is None:
                return None
            body_frame["param", name, parameter] = value
        key = (contract, name,
               *((value.pine_type, repr(value.value)) for value in body_frame.values()))
        if key not in self._results:
            self._calling.add(name)
            try:
                self._results[key] = self._body(definition.body, depth + 1, body_frame, contract)
            finally:
                self._calling.remove(name)
        return self._results[key]

    def _body(self, statements, depth, frame, contract):
        """The value of a block of plain declarations and values, or None."""
        value = None
        for statement in statements:
            self.budget.check(statement.loc)
            if isinstance(statement, VarDecl):
                binding = self.index.decl_binding.get((id(statement), statement.name))
                if binding is None or binding in self.index.unstable:
                    return None
                value = self._in_slot(
                    self._statement(statement.value, depth, frame, contract), statement.type_hint)
                frame[binding] = value
            else:
                value = self._statement(
                    statement.expr if isinstance(statement, ExprStmt) else statement,
                    depth, frame, contract)
            if value is None:
                return None
        return value

    def _statement(self, node, depth, frame, contract):
        if not isinstance(node, (IfStmt, SwitchStmt)):
            worked_out = self.expression if contract == "color" else self._scalar
            return worked_out(node, depth, contract=contract, frame=frame)
        if isinstance(node, IfStmt):
            arms = [(node.condition, node.body), (None, node.else_body)]
        else:
            arms = [*node.cases, (None, node.default_body)]
            if node.expr is not None:
                arms = [(case and BinOp(left=node.expr, op="==", right=case, loc=case.loc), body)
                        for case, body in arms]
        chosen, values = None, []
        for condition, body in arms:
            taken = condition is None or self._scalar(
                condition, depth + 1, contract=contract, frame=frame)
            value = self._body(body, depth + 1, frame, contract)
            if (value is None or taken is None
                    or (taken is not True and taken.pine_type != PineType.BOOL)):
                return None
            values.append(value)
            if chosen is None and (taken is True or taken.value):
                chosen = value
        if any(value.pine_type == PineType.FLOAT for value in values):
            return self._in_slot(chosen, "float")
        return chosen

    def _with_results(self, node, depth, frame, contract):
        """``node`` with the constant result of each script call in the call's place, or None."""
        if depth > MAX_NESTING_DEPTH:
            return None
        if self._is_script_call(node):
            value = self._call(node, depth + 1, frame, contract)
            return None if value is None else self._literal(value, node.loc)
        if isinstance(node, FuncCall):
            args = [self._with_results(arg, depth + 1, frame, contract) for arg in node.args]
            kwargs = {key: self._with_results(arg, depth + 1, frame, contract)
                      for key, arg in node.kwargs.items()}
            if None in args or None in kwargs.values():
                return None
            return replace(node, args=args, kwargs=kwargs)
        operands = {name: self._with_results(getattr(node, name), depth + 1, frame, contract)
                    for name in _OPERANDS.get(type(node), ())}
        if None in operands.values():
            return None
        return replace(node, **operands) if operands else node

    def _binding(self, read, depth, *, contract="const", frame=None):
        binding = self.index.refs.get(id(read))
        if frame and binding in frame:
            return frame[binding]
        declaration = self.index.decls.get(binding)
        if (declaration is None or binding in self.ambiguous
                or self.order[id(declaration)] >= self.order[id(read)]):
            return None
        qualifier = (declaration.annotations or {}).get("qualifier")
        given = declaration
        if contract == "held":
            if self.declaration_counts[binding] == 1 and qualifier in (None, "const"):
                given = self._given(binding, declaration, read)
            else:
                given = None
        # Only rounding can follow a var whose initializer is constant and
        # whose value is never assigned again. A varip is always a runtime read.
        elif binding in self.index.unstable and not (
                contract == "round" and declaration.is_var and not declaration.is_varip
                and binding not in self.index.reassigned):
            return None
        explicit = qualifier == "const" and declaration.type_hint is not None
        inferred = (self.declaration_counts[binding] == 1 and (
            (contract == "input" and not qualifier and binding[0] == "global")
            or (contract in ("number", "round", "color", "held") and qualifier in (None, "const"))
        ))
        if given is None or id(given) in self.active or not (explicit or inferred):
            return None
        # The proof's remaining depth affects the result of a dependency
        # walk. A looser numeric proof must never supply an input default.
        key = (contract, id(given), depth if contract != "const" else 0)
        if key not in self.cache:
            self.active.add(id(given))
            try:
                value = (self.expression(given.value, depth + 1, contract=contract,
                                         declaration=declaration)
                         if contract in ("const", "held") else self._scalar(
                             given.value, depth + 1, contract=contract, declaration=declaration))
                if (contract == "input" and value is not None
                        and value.pine_type in (PineType.INT, PineType.FLOAT)
                        and (binding[0] != "global"
                             or not self._input_numeric_binding(declaration, value))):
                    value = None
                self.cache[key] = self._in_slot(value, declaration.type_hint)
            finally:
                self.active.remove(id(given))
        return self.cache[key]

    @staticmethod
    def _input_numeric_binding(declaration, proof):
        # The emitter inlines literal and alias initializers as written, so
        # an annotation alone does not prove promotion at their use sites.
        if declaration.type_hint == "float" and proof.pine_type == PineType.INT:
            return False
        initializer = declaration.value
        if isinstance(initializer, (NumberLiteral, Identifier)):
            return True
        if isinstance(initializer, Ternary):
            # Some integer-valued arms (such as math.round) emit double
            # and are narrowed only at storage. Without literal arms we
            # cannot use the C++ conditional's carrier as the slot's type.
            if not all(isinstance(arm, NumberLiteral)
                       for arm in (initializer.true_val, initializer.false_val)):
                return False
            return (proof.pine_type == PineType.FLOAT
                    or (proof.value is not MISSING_INT64
                        and -(1 << 31) < proof.value < (1 << 31)))
        # A proved float-to-int cast uses the wide storage of that cast.
        # Numeric precomputation can otherwise replace a call or arithmetic
        # initializer with a literal of a different precision or type.
        return (isinstance(initializer, FuncCall)
                and isinstance(initializer.callee, Identifier)
                and initializer.callee.name == "int")

    def _scalar(self, expr, depth, *, contract="const", declaration=None, frame=None):
        if expr is None or depth > MAX_NESTING_DEPTH:
            return None
        if contract in _THROUGH_FUNCTIONS:
            if self._is_script_call(expr):
                return self._call(expr, depth + 1, frame, contract)
            if any(self._is_script_call(node) for node, _ in iter_ast_nodes(expr)):
                expr = self._with_results(expr, depth, frame, contract)
                if expr is None:
                    return None
        known = {}
        for node, _ in iter_ast_nodes(expr):
            if contract != "const":
                self.budget.check(node.loc)
                if self._is_script_call(node):
                    return None
            if isinstance(node, Identifier) and id(node) in self.index.refs:
                # A flat alias is one step, just as in expression(). Only
                # a read inside a larger expression adds an extra step.
                binding_depth = depth if contract != "const" and node is expr else depth + 1
                value = self._binding(node, binding_depth, contract=contract, frame=frame)
                if value is None or value.pine_type == PineType.COLOR:
                    return None
                known[node.name] = FoldedBinding(value.value, PINE_TYPE_TO_CPP[value.pine_type])
        for_input = contract == "input"
        folded = fold_constant_binding(
            expr, known, self.constants, for_input_default=for_input, declaration=declaration)
        if folded is None:
            return None
        value = folded.value
        if for_input and value is MISSING_INT64:
            return ConstantValue(PineType.INT, value)
        kind = known_scalar_pine_type(value)
        return ConstantValue(kind, value) if kind is not None else None

    def expression(self, expr, depth=0, *, contract="const", declaration=None, frame=None):
        if depth > MAX_NESTING_DEPTH or expr is None:
            return None
        self.budget.check(expr.loc)
        if isinstance(expr, Identifier):
            return self._binding(expr, depth, contract=contract, frame=frame)
        if isinstance(expr, ColorLiteral):
            return ConstantValue(PineType.COLOR, literal_color_value(expr))
        if (isinstance(expr, MemberAccess) and isinstance(expr.object, Identifier)
                and id(expr.object) not in self.index.refs):
            value = literal_color_value(expr)
            if value is not None:
                return ConstantValue(PineType.COLOR, value)
        if isinstance(expr, Ternary):
            condition = self._scalar(expr.condition, depth + 1, contract=contract, frame=frame)
            left = self.expression(expr.true_val, depth + 1, contract=contract, frame=frame)
            right = self.expression(expr.false_val, depth + 1, contract=contract, frame=frame)
            if (condition is not None and condition.pine_type == PineType.BOOL
                    and left is not None and right is not None
                    and left.pine_type == right.pine_type == PineType.COLOR):
                value, proven = fold_constant_expression(replace(
                    expr, condition=BoolLiteral(value=condition.value),
                    true_val=NumberLiteral(value=left.value),
                    false_val=NumberLiteral(value=right.value)), {}, {})
                if not proven:
                    return None
                return left if value == left.value else right
        if self._is_rgb(expr) or self._is_builtin_call(expr, "color", "new"):
            name = expr.callee.member
            parameters = COLOR_PARAMETERS[name]
            if (len(expr.args) > len(parameters)
                    or any(parameter not in parameters
                           or parameters.index(parameter) < len(expr.args)
                           for parameter in expr.kwargs)):
                return None
            arguments = color_arguments(name, expr)
            if not ((name == "new" and len(arguments) == 2)
                    or (name == "rgb" and len(arguments) in (3, 4))):
                return None
            folded, cut = [], False
            for index, argument in enumerate(arguments):
                proof = self.expression(argument, depth + 1, contract=contract, frame=frame)
                if proof is None:
                    return None
                if name == "new" and index == 0:
                    if proof.pine_type != PineType.COLOR:
                        return None
                    folded.append(_color_literal(proof.value))
                    cut = proof.cut
                else:
                    if proof.pine_type not in (PineType.INT, PineType.FLOAT):
                        return None
                    folded.append(NumberLiteral(value=proof.value))
                    cut = cut or (name == "rgb" and index < 3 and not -1 < proof.value < 256)
            value = literal_color_value(replace(expr, args=folded, kwargs={}))
            return ConstantValue(PineType.COLOR, value, cut) if value is not None else None
        return self._scalar(
            expr, depth, contract=contract, declaration=declaration, frame=frame)
