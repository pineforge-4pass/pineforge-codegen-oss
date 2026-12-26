"""The type a script's own declarations show for a value.

A method call is told apart by the type of its receiver. A table has no value
in the generated C++ and so no type in the analyzer, and the support checker
runs before anything is typed: both ask here whether a receiver is a table.
The answer follows the declaration a read is bound to, not its name, so
another value that shares a table's name keeps its own methods.

A type is its written text without spaces (``table``, ``array<line>``, the
name of a user type). None says that the declarations show no type, and
``NEVER_PASSED`` that a parameter gets no value from any call that runs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from .ast_nodes import (
    Assignment, ASTNode, EnumDecl, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, Program, Subscript, SwitchStmt,
    Ternary, TupleAssign, TupleLiteral, TypeDecl, VarDecl, WhileStmt,
)
from .limits import iter_ast_nodes
from .pine_spelling import member_path
from .signatures import ELEMENT, SAME, method_result
from .symbols import TypeSpec


# Types whose values the function ``<type>.new`` draws.
DRAWN_TYPES = frozenset({"table", "line", "box", "label", "linefill", "polyline"})
NEVER_PASSED = ""
_COLLECTIONS = frozenset({"array", "map", "matrix"})


def compact_type(text: str | None) -> str | None:
    """A written type without its spaces, with ``T[]`` as ``array<T>``."""
    text = "".join(str(text or "").split())
    if text.endswith("[]"):
        return f"array<{compact_type(text[:-2])}>"
    return text or None


def element_type(text: str | None) -> str | None:
    """The type of a collection's elements; of a map, the type of its values."""
    kind, _, inner = (text or "").partition("<")
    if kind not in _COLLECTIONS or not inner.endswith(">"):
        return None
    inner = inner[:-1]
    # A map's key is a primitive or an enum, whose text holds no comma.
    return inner.partition(",")[2] if kind == "map" else inner


def text_argument(call: FuncCall) -> ASTNode | None:
    """What ``str.tostring(x)`` or ``string(x)`` makes a text of, None for any
    other call."""
    if member_path(call.callee) not in ("str.tostring", "string"):
        return None
    return call.args[0] if call.args else call.kwargs.get("value")


def format_arguments(call: FuncCall) -> list[ASTNode]:
    """The values that ``str.format(text, x, y)`` is given for its text, by
    place or by name, none for any other call."""
    if member_path(call.callee) != "str.format":
        return []
    return [*call.args[1:],
            *(value for name, value in call.kwargs.items() if name != "formatString")]


def _results(value) -> Iterable[ASTNode]:
    """The expressions whose value ``value`` can take: a selection's arms, the
    last line of a block."""
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending += node[-1:]
        elif isinstance(node, ExprStmt):
            pending.append(node.expr)
        elif isinstance(node, Assignment):
            pending.append(node.target)
        elif isinstance(node, Ternary):
            pending += (node.true_val, node.false_val)
        elif isinstance(node, IfStmt):
            pending += (node.body, node.else_body)
        elif isinstance(node, SwitchStmt):
            pending += (*(body for _, body in node.cases), node.default_body)
        elif isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            pending.append(node.body)
        elif node is not None:
            yield node


def _agreed(types: Iterable[str | None]) -> str | None:
    """The one type the known types agree on."""
    known = {text for text in types if text}
    return known.pop() if len(known) == 1 else None


class WrittenTypes:
    """Types read from declarations and from the values they are given.

    ``declaration_of(identifier)`` is the ``(id(declaring node), name)`` a read
    is bound to, or None for a name the script does not declare as a value.
    """

    def __init__(self, program: Program,
                 declaration_of: Callable[[Identifier], tuple[int, str] | None]) -> None:
        self._declaration_of = declaration_of
        self._declarations: dict[int, ASTNode] = {}
        self._functions: dict[str, list[FuncDef]] = {}
        self._methods: dict[tuple[str | None, str], list[MethodDef]] = {}
        self._fields: dict[str, dict[str, str | None]] = {}
        self._enum_members: dict[str, set[str]] = {}
        # Calls by the name they spell: ``f(x)`` and ``x.f()``.
        self._calls: dict[str, list[FuncCall]] = {}
        # The names declared as a table or a drawing, with their type.
        self.drawn_names: dict[str, str] = {}
        # The types found, by expression and by declared value.
        self._known: dict[object, str | None] = {}
        for node, _ in iter_ast_nodes(program):
            if isinstance(node, (VarDecl, TupleAssign, ForInStmt)):
                self._declarations[id(node)] = node
            elif isinstance(node, FuncDef):
                self._declarations[id(node)] = node
                self._functions.setdefault(node.name, []).append(node)
            elif isinstance(node, MethodDef):
                self._declarations[id(node)] = node
                self._methods.setdefault(
                    (compact_type(node.type_name), node.name), []).append(node)
            elif isinstance(node, TypeDecl):
                self._fields[node.name] = {
                    item.name: compact_type(item.type_name) for item in node.fields
                }
            elif isinstance(node, EnumDecl):
                self._enum_members[node.name] = set(node.members)
            elif isinstance(node, FuncCall):
                if isinstance(node.callee, Identifier):
                    self._calls.setdefault(node.callee.name, []).append(node)
                elif isinstance(node.callee, MemberAccess):
                    self._calls.setdefault(node.callee.member, []).append(node)
        for node in self._declarations.values():
            for name, kind in self._drawn_declarations(node):
                self.drawn_names.setdefault(name, kind)

    def type_of(self, node: ASTNode | None) -> str | None:
        """The type of an expression's value."""
        if node is None:
            return None
        key = id(node)
        if key not in self._known:
            self._known[key] = None  # A cycle shows no type.
            self._known[key] = self._expression_type(node)
        return self._known[key]

    def enum_of(self, node: ASTNode | None) -> str | None:
        """The script's enum that an expression's value is a member of."""
        found = self.type_of(node)
        return found if found in self._enum_members else None

    def _declared(self, declaration: int, value: str | int | None) -> str | None:
        """The type of a value ``declaration`` names. A function's result has
        no name: None is the result, a number one item of a tuple result."""
        key = declaration, value
        if key not in self._known:
            self._known[key] = None
            self._known[key] = self._declaration_type(
                self._declarations.get(declaration), value)
        return self._known[key]

    def _declaration_type(self, node: ASTNode | None, value: str | int | None) -> str | None:
        if isinstance(node, VarDecl):
            return compact_type(node.type_hint) or self.type_of(node.value)
        if isinstance(node, TupleAssign):
            return self._item_type(node.value, node.names.index(value))
        if isinstance(node, ForInStmt):
            if value != (node.vars or [node.var])[-1]:
                return None  # The position or the key.
            iterable = self.type_of(node.iterable)
            element = element_type(iterable)
            # A loop over a matrix reads its rows.
            return (f"array<{element}>"
                    if element is not None and iterable.startswith("matrix<") else element)
        if isinstance(node, (FuncDef, MethodDef)):
            if value is None:
                return _agreed(map(self.type_of, _results(node.body)))
            if isinstance(value, int):
                return self._item_type(node.body, value)
            return self._parameter_type(node, node.params.index(value))
        return None

    def _parameter_type(self, node: FuncDef | MethodDef, index: int) -> str | None:
        hints = (node.annotations or {}).get("param_type_hints") or ()
        hint = compact_type(hints[index]) if index < len(hints) else None
        if hint is not None:
            return hint
        owner = compact_type(node.type_name) if isinstance(node, MethodDef) else None
        if owner is not None and index == 0:
            return owner
        # A parameter without a type takes the type its calls pass.
        passed = []
        for call in self._calls.get(node.name, ()):
            position = index
            if isinstance(call.callee, MemberAccess):
                if owner is None:
                    continue  # ``x.f()`` calls a method, never a function.
                receiver = self.type_of(call.callee.object)
                if receiver is None:
                    passed.append(None)  # Perhaps this method.
                if receiver != owner:
                    continue
                position -= 1
            passed.append(call.args[position] if position < len(call.args)
                          else call.kwargs.get(node.params[index]))
        types = [self.type_of(value) for value in passed]
        if all(text == NEVER_PASSED for text in types):
            # Nothing runs the body, so no value depends on this type. A
            # table's or a drawing's name keeps such a body accepted.
            return self.drawn_names.get(node.params[index], NEVER_PASSED)
        return _agreed(types)

    def _drawn_declarations(self, node: ASTNode) -> Iterable[tuple[str, str]]:
        """``("t", "table")`` for ``table t = ...``, for ``t = table.new(...)``
        and for a parameter ``table t``; the drawings likewise."""
        if isinstance(node, VarDecl):
            kind = compact_type(node.type_hint)
            made = node.value.callee if isinstance(node.value, FuncCall) else None
            if kind is None and isinstance(made, MemberAccess) and made.member == "new":
                kind = self._namespace(made.object)
            declared = [(node.name, kind)]
        elif isinstance(node, (FuncDef, MethodDef)):
            hints = (node.annotations or {}).get("param_type_hints") or ()
            declared = zip(node.params, map(compact_type, hints))
        else:
            declared = ()
        return [(name, kind) for name, kind in declared if kind in DRAWN_TYPES]

    def _item_type(self, value, index: int) -> str | None:
        """The type of one item of a tuple value."""
        types = []
        for node in _results(value):
            if isinstance(node, TupleLiteral):
                types += map(self.type_of, node.elements[index:index + 1])
            elif isinstance(node, FuncCall):
                types += (self._declared(id(item), index) for item in self._definitions(node))
                for function, kind in (("security", "{}"), ("security_lower_tf", "array<{}>")):
                    asked = self._item_type(self._payload(node, function), index)
                    if asked in self._enum_members:
                        types.append(kind.format(asked))
        return _agreed(types)

    def _expression_type(self, node: ASTNode) -> str | None:
        if isinstance(node, Identifier):
            binding = self._declaration_of(node)
            return None if binding is None else self._declared(*binding)
        if isinstance(node, VarDecl):
            return self._declared(id(node), node.name)
        if isinstance(node, Subscript):
            return self.type_of(node.object)  # An earlier value has the same type.
        if isinstance(node, MemberAccess):
            namespace = self._namespace(node.object)
            if node.member in self._enum_members.get(namespace, ()):
                return namespace
            if namespace in DRAWN_TYPES and node.member == "all":
                return f"array<{namespace}>"
            return self._fields.get(self.type_of(node.object), {}).get(node.member)
        if isinstance(node, FuncCall):
            return self._call_type(node)
        return _agreed(self.type_of(part) for part in _results(node) if part is not node)

    def _namespace(self, node) -> str | None:
        """The name of a qualifier that is no value of the script."""
        if isinstance(node, Identifier) and self._declaration_of(node) is None:
            return node.name
        return None

    def _payload(self, call: FuncCall, function: str = "security") -> ASTNode | None:
        """The expression that this function of ``request`` evaluates."""
        callee = call.callee
        if (isinstance(callee, MemberAccess) and callee.member == function
                and self._namespace(callee.object) == "request"):
            return call.kwargs.get("expression", *call.args[2:3])
        return None

    def _definitions(self, call: FuncCall) -> list:
        """The script's functions or methods a call can name."""
        callee = call.callee
        if isinstance(callee, Identifier):
            if callee.name in self._functions:
                return self._functions[callee.name]
            # A method can be called as a function of its receiver.
            receiver, name = call.args[0] if call.args else None, callee.name
        elif isinstance(callee, MemberAccess):
            receiver, name = callee.object, callee.member
        else:
            return []
        owner = self.type_of(receiver)
        return self._methods.get((owner, name), []) if owner is not None else []

    def _call_type(self, call: FuncCall) -> str | None:
        definitions = self._definitions(call)
        if definitions:
            return _agreed([self._declared(id(item), None) for item in definitions])
        callee = call.callee
        if isinstance(callee, Identifier):
            # ``table(na)`` casts to the type it spells.
            return callee.name if callee.name in DRAWN_TYPES else None
        if not isinstance(callee, MemberAccess):
            return None
        namespace, member = self._namespace(callee.object), callee.member
        if namespace == "input" and member == "enum":
            # The user picks a member of the enum that the default is one of.
            return self.type_of(call.args[0] if call.args else call.kwargs.get("defval"))
        # Of the values a request gives only an enum's type counts here.
        if (payload := self._payload(call)) is not None:
            return self.enum_of(payload)
        if (payload := self._payload(call, "security_lower_tf")) is not None:
            asked = self.enum_of(payload)
            return f"array<{asked}>" if asked is not None else None
        if namespace in _COLLECTIONS:
            if member in ("from", "new") or member.startswith("new_"):
                return self._collection_type(namespace, call)
            receiver = call.args[0] if call.args else call.kwargs.get("id")
        elif namespace in DRAWN_TYPES or namespace in self._fields:
            return namespace if member in ("new", "copy") else None
        else:
            receiver = callee.object
        owner = self.type_of(receiver)
        if owner in DRAWN_TYPES or owner in self._fields:
            return owner if member == "copy" else None
        element = element_type(owner)
        if element is None:
            return None
        return {
            ELEMENT: element, TypeSpec.array(ELEMENT): f"array<{element}>", SAME: owner,
        }.get(method_result(owner.partition("<")[0], member))

    def _collection_type(self, kind: str, call: FuncCall) -> str | None:
        """``array.new<T>()``, ``array.new_T()``, ``array.from(...)`` and the
        constructors of maps and matrices."""
        member = call.callee.member
        if member.startswith("new_"):
            return f"{kind}<{member[4:]}>"
        written = (call.callee.annotations or {}).get("template_args") or ()
        if written:
            return f"{kind}<{','.join(filter(None, map(compact_type, written)))}>"
        element = _agreed(map(self.type_of, call.args)) if member == "from" else None
        return f"{kind}<{element}>" if element is not None else None
