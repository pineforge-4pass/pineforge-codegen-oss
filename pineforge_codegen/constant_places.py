"""Round the constants of a script where TradingView does.

TradingView works out whatever a script makes of constants alone before the
script runs, with all digits, and hands the result to the running script with
16 places: ``1.0 / 7.0`` is 0.1428571428571428 there and ``0.1 + 0.2`` is 0.3.
A number nearer to zero than 0.001 stays whole, and so does an input's default.

Only the end of such a calculation is rounded. ``(1.0 / 7.0) * 7.0`` is 1, also
through a name (``x = 1.0 / 7.0``, then ``x * 7.0``) and through a function of the
script that is given nothing but constants. What waits for the bar gets the
rounded number: a price beside it, a condition on the bar, a loop, a ``var`` that
is set again, an earlier bar's value, a field, an element of an array.

This pass changes the tree before the analysis reads it. A constant takes the
place of its calculation where the C++ would hold another number; everything
else stays as it is written. It has to read the parentheses as they are written,
so ``left_grouping`` comes after it: ``0.1 * (0.2 * x)`` is worked out as
``(0.1 * 0.2) * x``, but it has no constant ``0.1 * 0.2``.
"""

from __future__ import annotations

import math
import operator
import re
from dataclasses import dataclass
from functools import partial
from itertools import zip_longest

from . import constant_functions, signatures as sigs
from .ast_nodes import (
    Assignment, BinOp, BoolLiteral, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, NumberLiteral, StringLiteral, Subscript,
    SwitchStmt, Ternary, TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from .codegen import constant_fold
from .codegen.run_stops import TEXT_UNIT_LIMIT
from .errors import Phase
from .left_grouping import _at, _chain_at, _has_parentheses, keep_together
from .library_inline import definition_dialect, is_source_form
from .limits import iter_ast_nodes
from .operator_chains import chain_operands, keep_written, turn_into
from .security_contexts import replace_nodes
from .symbols import PineType


_PLACES = 16
_WHOLE_BELOW = 0.001

# What working out one call of the script's own functions may take.
_MOST_STEPS = 1000

# What str.trim takes off a text that stands fixed in the script, as in the C++. Python's
# own set has U+0085 and not U+FEFF.
_BLANKS = ("\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
           "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")


def _handed_over(value):
    """A constant as the running script gets it: a zero without its sign."""
    if type(value) is not float:
        return value
    return round(value, _PLACES) if abs(value) >= _WHOLE_BELOW else value + 0.0


def _units(text):
    """The length of a text: it is counted in units of 16 bits."""
    return len(text.encode("utf-16-le")) // 2


def _to_number(text):
    if re.fullmatch(r"[+-]?[0-9]+(\.[0-9]+)?", text) is None:
        raise ValueError("not a plain number")
    return float(text)


def _part(text, begin, end=None):
    size = _units(text)
    end = size if end is None else end
    if not 0 <= begin <= end <= size:
        raise ValueError("not a part of the text")
    return text.encode("utf-16-le")[2 * begin:2 * end].decode("utf-16-le")


def _as_text(value):
    """A whole number or a bool is its own text; a float needs a format. From 2 to
    the 58th on a whole number isn't written with all its digits, either."""
    if type(value) is bool:
        return "true" if value else "false"
    if abs(operator.index(value)) >= 1 << 58:
        raise ValueError("a number whose text only the C++ knows")
    return str(value)


def _replaced(text, part, other, place=0):
    """``text`` with ``other`` for one ``part`` in it: 0 is the first."""
    if place < 0:
        raise ValueError("not a place")
    *before, rest = text.split(part, place + 1)
    return part.join(before) + other + rest if len(before) > place else text


def _repeated(text, times, between=""):
    # Asked before the text takes memory: no text has more letters than units.
    if times * len(text) + (times - 1) * len(between) > TEXT_UNIT_LIMIT:
        raise ValueError("a text too long for the run")
    return between.join([text] * times) if text or between else ""


# TradingView works out these functions; math.avg, nz, na, str.format and
# str.replace_all, for example, wait for the bar.
_NUMBER_FUNCTIONS = {
    name: function
    for table in (constant_fold._FUNCTIONS, constant_fold._DECLARATION_FUNCTIONS,
                  constant_fold._ROUNDING_FUNCTIONS)
    for name, function in table.items() if name in {
        "int", "float", "bool", "math.abs", "math.max", "math.min", "math.round",
        "math.floor", "math.ceil", "math.sign", "math.sqrt", "math.pow",
    }
}
_NUMBER_FUNCTIONS["math.todegrees"] = lambda angle: angle * 180.0 / math.pi
_NUMBER_FUNCTIONS["math.toradians"] = lambda angle: angle * math.pi / 180.0
# The C++ takes these from another library, which may end in another digit.
_OLDER_FUNCTIONS = {
    f"math.{name}": getattr(constant_functions, name)
    for name in ("exp", "log", "log10", "sin", "cos", "tan", "asin", "acos", "atan")
}
_NUMBER_FUNCTIONS.update(_OLDER_FUNCTIONS)
_TEXT_FUNCTIONS = {
    "str.length": _units,
    "str.tonumber": _to_number,
    "str.tostring": _as_text,
    "str.contains": operator.contains,
    "str.startswith": str.startswith,
    "str.endswith": str.endswith,
    "str.pos": lambda text, part: _units(text[:text.index(part)]),
    "str.substring": _part,
    "str.replace": _replaced,
    "str.lower": str.lower,
    "str.upper": str.upper,
    "str.trim": lambda text: text.strip(_BLANKS),
    "str.repeat": _repeated,
}


def _in_order(function, names, arguments):
    """The arguments in the order of the parameters; the last ones came with ``names``."""
    if function.variadic:
        raise ValueError("not a function with named arguments")
    first = len(arguments) - len(names)
    named = dict(zip(names, arguments[first:]))
    return [*arguments[:first],
            *(named[name] for name in function.param_names[first:len(arguments)])]


def _call(name, names, *arguments):
    """The result of a built-in function; ``ValueError`` for any other call."""
    namespace, _, member = name.rpartition(".")
    function = sigs.get_intrinsic(namespace or None, member)
    if function is None:
        raise ValueError("not a built-in function")
    if names:
        arguments = _in_order(function, names, arguments)
    signature = sigs.resolve_overload(function, len(arguments))
    texts = [parameter.pine_type == PineType.STRING for parameter in signature.params]
    kinds = [type(argument) for argument in arguments]
    if name in _NUMBER_FUNCTIONS and set(kinds) <= {int, float}:
        result = _NUMBER_FUNCTIONS[name](*arguments)
    elif name == "string" and kinds == [str]:
        result = arguments[0]
    elif (name in _TEXT_FUNCTIONS and tuple not in kinds
          and [kind is str for kind in kinds] == texts[:len(kinds)]):
        result = _TEXT_FUNCTIONS[name](*arguments)
    else:
        raise ValueError("not a function of constants")
    return int(result) if signature.return_type == PineType.INT else result


def _sign(op, value):
    if op == "not" and type(value) is bool:
        return not value
    if op in ("+", "-") and type(value) in (int, float):
        return -value if op == "-" else value
    raise ValueError("not an operation on a constant")


def _operation(op, left, right):
    kinds = {type(left), type(right)}
    if op in ("and", "or") and kinds == {bool}:
        return (left and right) if op == "and" else (left or right)
    if op in ("==", "!=") and kinds in ({bool}, {str}):
        return (left == right) == (op == "==")
    if op == "+" and kinds == {str}:
        return left + right
    if not kinds <= {int, float}:
        raise ValueError("not an operation on constants")
    if op in constant_fold._COMPARISONS:
        if abs(left - right) <= constant_fold.PINE_FLOAT_COMPARISON_BAND:
            return op in ("==", "<=", ">=")
        return constant_fold._COMPARISONS[op](left, right)
    if op == "%" and kinds == {int}:
        return int(math.fmod(left, right))
    if op == "/" or float in kinds:
        return constant_fold._float_arithmetic(op, left, right)
    return constant_fold._FLOAT_ARITHMETIC[op](left, right)


def _choice(condition, first, second):
    kinds = {type(first), type(second)}
    if type(condition) is not bool or not (len(kinds) == 1 or kinds == {int, float}):
        raise ValueError("not a choice between constants of one kind")
    return first if condition else second


def _checked(value):
    if type(value) is int:
        value = int(float(value))  # A whole number has no more than 53 bits, either.
    if type(value) is not str:
        return constant_fold._numeric(value)
    if _units(value) > TEXT_UNIT_LIMIT:
        raise ValueError("a text too long for the run")
    return value


@dataclass(frozen=True)
class _Constant:
    """What TradingView works a piece of the script out to, with all digits,
    and what the C++ has in its place (``None``: only the C++ knows). A tuple
    is a tuple of these."""

    value: object
    held: object


def _work_out(function, *parts):
    """``function`` of constants; ``None`` if the result is no constant."""
    try:
        value = held = _checked(function(*[part.value for part in parts]))
        if any(part.held is None for part in parts):
            held = None
        elif any(part.held != part.value for part in parts):
            held = _checked(function(*[part.held for part in parts]))
        return _Constant(value, held)
    except (ValueError, TypeError, ArithmeticError, LookupError):
        return None


def _in_64_bits(value):
    """A function's whole number as the C++ has it: it ends at 2 to the 63rd."""
    return max(-(1 << 63), min(value, 1 << 63)) if type(value) is int else value


class _WaitsForTheBar(Exception):
    """A function that was tried with constants needs something else as well."""


def _literal(source, value):
    """``value`` written out at the place of ``source``."""
    if type(value) is bool:
        literal = BoolLiteral(value=value)
    elif type(value) is str:
        literal = StringLiteral(value=value)
    elif value < 0:
        literal = UnaryOp(op="-", operand=_at(source, NumberLiteral(value=-value)))
    else:
        literal = NumberLiteral(value=value)
    return _at(source, literal)


class ConstantPlaces:
    """The change of one script's tree; ``used`` once there was one to make."""

    def __init__(self):
        self.used = False

    def apply(self, program, bindings, budget):
        self.bindings = bindings.declaration_bindings
        self.set_again = bindings.written_declarations
        self.budget = budget
        # By declaration: names that are never set again, and at this point of
        # the script those that are (None where only the bar knows the value).
        self.lasting = {}
        self.known = {}
        # What the names that a block sets were before it.
        self.before = {}
        self.functions = {}
        self.results = {}
        # While a function is tried with constants, nothing is changed.
        self.trying = False
        self.steps = 0
        # The nodes to replace, by id. They stay alive here: the bindings know
        # the script's nodes by their ids, so no new node may get one of them.
        self.ends = {}
        for statement in program.body:
            # An older dialect works its constants out by other rules.
            if is_source_form(definition_dialect(program, statement)):
                self._statement(statement)
        if self.ends:
            self.used = True
            self._replace(program)

    def _replace(self, program):
        swaps = {}
        for node, value in self.ends.values():
            if isinstance(node, Assignment):
                keep_written(node)
                node.op, node.value = ":=", _literal(node.value, value)
            else:
                swaps[id(node)] = _literal(node, value)
        # The defaults of parameters and fields stand beside the tree.
        defaults = []
        for statement in program.body:
            if isinstance(statement, (FuncDef, MethodDef)):
                defaults.append((statement.annotations or {}).get("param_defaults"))
            elif isinstance(statement, TypeDecl):
                defaults.extend(vars(field) for field in statement.fields)
        replace_nodes([program, *defaults], swaps)

    # Statements. Each gives the constant that a block ending in it is worth.

    def _statements(self, body):
        constant = None
        for statement in body:
            constant = self._statement(statement)
        return constant

    def _statement(self, node):
        self.budget.check(node.loc, Phase.ANALYZER)
        match node:
            case ExprStmt():
                return self._ended(node.expr)
            case VarDecl():
                return self._declaration(node)
            case TupleAssign():
                return self._tuple(node)
            case Assignment():
                return self._assignment(node)
            case IfStmt():
                return self._if(node)
            case SwitchStmt():
                return self._switch(node)
            case ForStmt():
                return self._loop(node, node.start, node.end, node.step)
            case ForInStmt():
                return self._loop(node, node.iterable)
            case WhileStmt():
                return self._loop(node, node.condition)
            case FuncDef() | MethodDef():
                return self._function(node)
            case TypeDecl():
                for field in node.fields:
                    self._ended(field.default)
        return None

    def _declare(self, node, name, constant):
        key = id(node), name
        if key in self.set_again:
            self.known[key] = constant
        elif constant is not None:
            self.lasting[key] = constant

    def _declaration(self, node):
        constant = self._ended(node.value)
        if node.is_var or node.is_varip:
            if self.trying:
                raise _WaitsForTheBar
            if (id(node), node.name) in self.set_again:
                return None
        self._declare(node, node.name, constant)
        return constant

    def _tuple(self, node):
        constant = self._ended(node.value)
        if constant is not None and type(constant.value) is tuple:
            for name, part in zip(node.names, constant.value):
                self._declare(node, name, part)
        else:
            for name in node.names:
                self._declare(node, name, None)
        return constant

    def _assignment(self, node):
        constant = self._ended(node.value)
        key = self.bindings.get(id(node.target))
        if key not in self.known:
            if not isinstance(node.target, Identifier):
                self._value(node.target)
            if self.trying:
                raise _WaitsForTheBar
            return None
        if node.op != ":=":
            before = self.known[key]
            if before is not None and constant is not None:
                constant = _work_out(partial(_operation, node.op[:-1]), before, constant)
                constant = self._end(node, self._as_it_stands(node, constant))
            else:
                constant = None
        self._set(key, constant)
        return constant

    def _set(self, key, constant):
        if key in self.known:
            self.before.setdefault(key, self.known[key])
            self.known[key] = constant

    def _if(self, node):
        condition = self._ended(node.condition)
        if condition is not None and type(condition.value) is bool:
            return self._statements(node.body if condition.value else node.else_body)
        return self._apart(node.body, node.else_body)

    def _switch(self, node):
        subject = _Constant(True, True) if node.expr is None else self._ended(node.expr)
        labels = [self._ended(label) for label, _body in node.cases]
        if subject is not None and None not in labels:
            for label, (_label, body) in zip(labels, node.cases):
                found = _work_out(partial(_operation, "=="), subject, label)
                if found is not None and found.value:
                    return self._statements(body)
            return self._statements(node.default_body)
        return self._apart(*(body for _label, body in node.cases), node.default_body)

    def _apart(self, *arms):
        """Arms among which the bar chooses: what one sets, only the bar knows."""
        outside, self.before = self.before, {}
        for arm in arms:
            self._statements(arm)
            self.known.update(self.before)
        for key, constant in self.before.items():
            self.known[key] = None
            outside.setdefault(key, constant)
        self.before = outside

    def _loop(self, node, *header):
        if self.trying:
            raise _WaitsForTheBar
        # A round starts from what the round before it has set.
        for part, _depth in iter_ast_nodes(node):
            if isinstance(part, Assignment):
                self._set(self.bindings.get(id(part.target)), None)
        for part in header:
            self._ended(part)
        return self._apart(node.body)

    def _function(self, node):
        """A body runs whenever it is called: it knows the names that last."""
        for default in (node.annotations or {}).get("param_defaults") or ():
            self._ended(default)
        outside = self.known, self.before
        self.known, self.before = {}, {}
        self._statements(node.body)
        self.known, self.before = outside
        if isinstance(node, FuncDef):
            # Two functions of one name are left to the bar.
            self.functions[node.name] = None if node.name in self.functions else node

    # Expressions. Each gives its constant, or ends the constants in it.

    def _ended(self, node):
        return self._end(node, self._value(node))

    def _end(self, node, constant, whole=False):
        """Hand the constant ``node`` to the running script."""
        if constant is None or self.trying:
            return constant
        value = constant.value if whole else _handed_over(constant.value)
        if repr(constant.held) != repr(value):  # 0.0 and -0.0 are two numbers here.
            self.ends[id(node)] = node, value
        return _Constant(constant.value, value)

    def _as_it_stands(self, node, constant):
        """A body that is tried holds what this pass has put there. Where a sum or a
        product in it loses its parentheses afterwards, only the C++ knows the result."""
        if constant is None:
            return None
        if id(node) in self.ends:
            return _Constant(constant.value, self.ends[id(node)][1])
        if self.trying and type(constant.value) is float and _has_parentheses(node):
            return _Constant(constant.value, None)
        return constant

    def _value(self, node):
        if self.trying:
            self.steps -= 1
            if self.steps < 0:
                raise _WaitsForTheBar
        constant = self._read(node)
        if constant is None and self.trying:
            raise _WaitsForTheBar
        if constant is not None and isinstance(node, BinOp) and not self.trying:
            keep_together(node)
        return self._as_it_stands(node, constant)

    def _read(self, node):
        match node:
            case NumberLiteral() | StringLiteral() | BoolLiteral():
                return _work_out(lambda: node.value)
            case Identifier():
                key = self.bindings.get(id(node))
                return self.known.get(key) or self.lasting.get(key)
            case MemberAccess():
                return self._member(node)
            case UnaryOp():
                return self._made_of([node.operand], partial(_work_out, partial(_sign, node.op)))
            case BinOp():
                return self._operations(node)
            case Ternary():
                return self._made_of([node.condition, node.true_val, node.false_val],
                                     partial(_work_out, _choice))
            case FuncCall():
                return self._function_call(node)
            case TupleLiteral():
                parts = tuple(self._ended(element) for element in node.elements)
                return None if None in parts else _Constant(parts, parts)
            case Subscript():
                self._value(node.object)
                self._ended(node.index)
            case IfStmt() | SwitchStmt() | ForStmt() | ForInStmt() | WhileStmt():
                return self._statement(node)
        return None

    def _made_of(self, nodes, make):
        parts = [self._value(node) for node in nodes]
        constant = None if None in parts else make(*parts)
        if constant is None:
            for node, part in zip(nodes, parts):
                self._end(node, part)
        return constant

    def _operations(self, node):
        """An operation, or a long chain of them. The constants that a chain begins
        with end as one, as in the tree of a short chain."""
        links = chain_operands(node)
        parts = [self._value(operand) for _op, operand in links]
        constant, count = parts[0], 1
        for (op, _operand), part in zip(links[1:], parts[1:]):
            longer = None if None in (constant, part) else _work_out(
                partial(_operation, op), constant, part)
            if longer is None:
                break
            constant, count = longer, count + 1
        if count == len(links):
            if op == "%" and constant.value == 0:
                # The C++ takes the remainder of doubles, and its zero can have a minus sign.
                return self._end(node, _Constant(constant.value, -0.0))
            return constant
        front = _chain_at(node, links[:count])
        self._end(front, constant)
        if count > 1 and id(front) in self.ends:
            keep_written(node)
            turn_into(node, _chain_at(node, [(None, front), *links[count:]]))
        for (_op, operand), part in zip(links[count:], parts[count:]):
            self._end(operand, part)
        return None

    def _member(self, node):
        if not isinstance(node.object, Identifier):
            self._value(node.object)
        elif self._namespace(node) == "math" and node.member in sigs.MATH_CONSTANTS:
            value = sigs.MATH_CONSTANTS[node.member]
            return _Constant(value, value)
        return None

    def _namespace(self, node):
        """``math`` of ``math.pi``, unless the script has a variable of that name."""
        name = node.object
        if isinstance(name, Identifier) and self.bindings.get(id(name)) is None:
            return name.name
        return None

    def _function_call(self, node):
        callee, name = node.callee, None
        if isinstance(callee, Identifier):
            name = callee.name
        elif isinstance(callee, MemberAccess):
            self._member(callee)
            namespace = self._namespace(callee)
            name = f"{namespace}.{callee.member}" if namespace else None
        arguments = [*node.args, *node.kwargs.values()]
        if name is not None and name.partition(".")[0] == "input":
            for argument in arguments:
                self._whole(argument)
            return None
        function = self.functions.get(name)
        if function is not None:
            return self._made_of(arguments, partial(self._own_call, function, node))
        constant = self._made_of(
            arguments, partial(_work_out, partial(_call, name or "", tuple(node.kwargs))))
        if constant is None:
            return None
        if constant.value == 0 and name in constant_fold._ROUNDING_FUNCTIONS:
            # The C++ rounds to a double, and its zero can have a minus sign.
            return self._end(node, _Constant(constant.value, -0.0))
        return _Constant(
            constant.value, None if name in _OLDER_FUNCTIONS else _in_64_bits(constant.held))

    def _whole(self, node):
        """An argument of an input keeps all its digits, in a list of options too."""
        if isinstance(node, TupleLiteral):
            for element in node.elements:
                self._whole(element)
            return
        constant = self._value(node)
        # A setting is a whole number of 64 bits: one past them stays as it is written.
        if constant is not None and repr(constant.held) != repr(_in_64_bits(constant.value)):
            self._end(node, constant, whole=True)

    def _own_call(self, function, node, *constants):
        """The result of a function that needs nothing but these constants."""
        given = dict(zip(function.params, constants))
        given.update(zip(node.kwargs, constants[len(node.args):]))
        call = id(function), repr(given)
        if call not in self.results:
            self.results[call] = self._try(function, given)
        return self.results[call]

    def _try(self, function, given):
        outside = self.known, self.before, self.trying
        if not self.trying:
            self.steps = _MOST_STEPS
        self.known, self.before, self.trying = {}, {}, True
        defaults = (function.annotations or {}).get("param_defaults") or ()
        try:
            for name, default in zip_longest(function.params, defaults):
                self.lasting[id(function), name] = given.get(name) or self._value(default)
            return self._statements(function.body)
        except _WaitsForTheBar:
            return None
        finally:
            self.known, self.before, self.trying = outside
