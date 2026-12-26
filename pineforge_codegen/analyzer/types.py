"""Pine type-hint and expression -> TypeSpec / PineType inference for the analyzer.

The historic ``analyzer.py`` had a small cluster of helpers that
answered one question: "given this Pine type hint string or AST
expression, what TypeSpec / PineType should we record on the
symbol?" This mixin collects them in one place. ``Analyzer`` mixes
``TypeHelper`` in alongside the future visitor mixins.

Mixin contract -- host class must provide the following attributes:

- ``self._symbols`` (``SymbolTable``): symbol-table source for
  ``Identifier`` lookups in ``_type_spec_from_expr``.
- ``self._udt_fields`` (``dict[str, dict[str, PineType]]``): UDT
  type name -> field schema. Read by ``_type_spec_from_hint`` (to
  fall back to ``TypeSpec.udt(name)``) and by
  ``_type_spec_from_expr`` (to recognise ``TypeName.new(...)``).
- ``self._udt_field_type_specs``
  (``dict[str, dict[str, TypeSpec]]``): structured UDT field
  metadata, used to resolve ``a.field`` member access.
- ``self._enum_defs`` (``dict[str, list[str]]``): enum name ->
  member list, used by ``_extract_literal_value`` when constant-
  folding ``EnumName.MEMBER`` to its ordinal.

And the following sibling methods (expected to come from
``Analyzer.base`` in the current step; future steps may move them
into their own mixins):

- ``self._visit`` -- visitor entry; used by ``_type_spec_from_expr``
  to type-check ``array.from(...)`` arguments.

Consumed by visitor methods to convert Pine type hints / expression
nodes into ``TypeSpec`` and ``PineType`` values, and by
``_handle_*_call`` paths in the upcoming ``CallHandlers`` mixin.
The mixin avoids importing from ``base.py`` to stay free of import
cycles.
"""

from __future__ import annotations

from typing import Any

from .. import signatures as sigs
from ..array_binding import (
    ARRAY_SCALAR_CTORS, ARRAY_TYPED_RESULTS, DEFINED_ELEMENT, NOT_NUMBERS, OPEN_ELEMENT,
    array_from_element_type, array_result_spec, element_in_every_call,
)
from ..ast_nodes import (
    LOOP_VALUE_ANNOTATION,
    ASTNode, Assignment, BinOp, BoolLiteral, ColorLiteral, ExprStmt, ForInStmt, ForStmt,
    FuncCall, FuncDef,
    Identifier, IfStmt, MemberAccess, MethodDef, NaLiteral, NumberLiteral, StringLiteral, Subscript, Ternary,
    SwitchStmt, TupleAssign, TupleLiteral, UnaryOp, VarDecl, WhileStmt,
)
from ..errors import Phase
from ..limits import child_field_names, iter_ast_nodes
from ..builtin_constants import constant_value, is_builtin_enum
from ..collection_history import history_annotation
from ..input_defaults import plain_input_default, plain_input_type
from ..loop_types import (
    FLOAT_REASSIGNMENT, argument_value_spec, for_in_element_spec, listed_element_spec,
)
from ..matrix_overloads import matrix_result_spec
from ..reference_casts import na_reference_cast_kind
from ..security_contexts import request_argument, requested_whole
from ..symbols import (
    SCALAR_TYPE_NAMES,
    PineType,
    TypeSpec,
    method_receiver_type_name,
    unify_type_specs,
)
from ..unread_results import result_is_unread
from .operators import join_value_types, reference_value_type
from .value_bindings import ValueBindings

# These Pine drawing types match the keys of codegen.tables.DRAWING_TYPE_TO_CPP.
# Keep the names here because importing codegen would create an import cycle.
_DRAWING_TYPE_NAMES = frozenset({
    "line", "box", "label", "linefill", "chart.point", "polyline",
})
_DRAWING_NS = frozenset({"line", "box", "label", "linefill"})


class TypeHelper:
    """Pine type-hint / expression inference.

    Mixed into ``Analyzer``; not meant to be instantiated standalone.
    Methods that need shared state (``self._symbols``,
    ``self._udt_fields``, ``self._udt_field_type_specs``,
    ``self._enum_defs``) document the contract in the module
    docstring above.
    """

    def _builtin_sizing_constant(self, value):
        if not (isinstance(value, MemberAccess)
                and isinstance(value.object, Identifier)):
            return None
        receiver = value.object
        constant = sigs.get_sizing_constant(receiver.name, value.member)
        if constant is None:
            return None
        parameters = getattr(self, "_parameter_types", None)
        bindings = self._value_bindings.declaration_bindings
        if (id(receiver) not in bindings
                or self._value_bindings.binding_of(receiver) is not None
                or (parameters is not None and receiver.name in parameters)
                or receiver.name in self._udt_fields
                or receiver.name in self._enum_defs):
            return None
        return constant

    def _split_top_level_type_args(self, text: str) -> list[str]:
        args: list[str] = []
        cur: list[str] = []
        depth = 0
        for ch in text:
            if ch == "<":
                depth += 1
                cur.append(ch)
            elif ch == ">":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                args.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        tail = "".join(cur).strip()
        if tail:
            args.append(tail)
        return args

    def _named_element_spec(self, name: str) -> TypeSpec:
        """The TypeSpec of a type name written as a collection's generic
        argument that no primitive or UDT hint resolved: a declared enum is
        the enum (``Choice.second`` is one, and two kinds of one name never
        compare), any other name keeps the udt identity it always had."""
        if name in self._enum_defs:
            return TypeSpec("enum", name=name)
        return TypeSpec.udt(name)

    def _type_spec_from_hint(self, hint: str | None) -> TypeSpec | None:
        if not hint:
            return None
        hint = hint.strip().replace(" ", "")
        if hint in SCALAR_TYPE_NAMES:
            return TypeSpec.primitive(hint)
        if hint.startswith("array<") and hint.endswith(">"):
            inner = hint[len("array<"):-1]
            elem = self._type_spec_from_hint(inner) or self._named_element_spec(inner)
            return TypeSpec.array(elem)
        if hint.startswith("matrix<") and hint.endswith(">"):
            inner = hint[len("matrix<"):-1]
            return TypeSpec.matrix(
                self._type_spec_from_hint(inner) or self._named_element_spec(inner))
        if hint.startswith("map<") and hint.endswith(">"):
            inner = hint[len("map<"):-1]
            parts = self._split_top_level_type_args(inner)
            if len(parts) == 2:
                key = self._type_spec_from_hint(parts[0]) or self._named_element_spec(parts[0])
                val = self._type_spec_from_hint(parts[1]) or self._named_element_spec(parts[1])
                return TypeSpec.map(key, val)
        if hint in self._udt_fields:
            return TypeSpec.udt(hint)
        # Drawing-objects-as-data (P3): scalar ``line``/``box``/``label``/
        # ``linefill``/``chart.point`` carry the handle identity via a udt
        # TypeSpec. Without this the analyzer field-spec filter (base.py ~847)
        # erases a scalar drawing field, collapsing it to double. Drawing names
        # are NOT in _udt_fields.
        if self._names_drawing(hint):
            return TypeSpec.udt(hint)
        return None

    def _names_drawing(self, hint: str | None) -> bool:
        """Whether a written type is a drawing. Below ``enum line`` the script
        means its own enum by ``line``, wherever it writes a type."""
        return hint in _DRAWING_TYPE_NAMES and hint not in self._enum_defs

    def _param_type_specs_from_def(self, func_def) -> list:
        """Per-parameter ``TypeSpec`` (or ``None``) from a function's DECLARED
        parameter type hints — the authoritative source for typed params
        (``pivot hi``, ``string tf``, ``line[] arr``). An untyped builtin-enum
        default keeps its nominal base type; other untyped params remain
        ``None`` so regular-function call-site inference can fill them.
        """
        hints = (getattr(func_def, "annotations", None) or {}).get("param_type_hints", [])
        specs: list = []
        defaults = (getattr(func_def, "annotations", None) or {}).get("param_defaults", [])
        for i in range(len(func_def.params)):
            hint = hints[i] if i < len(hints) else None
            spec = self._type_spec_from_hint(hint) if hint else None
            if (spec is None and not hint and i < len(defaults)
                    and defaults[i] is not None):
                inferred = self._operator_operand_type(defaults[i])
                if is_builtin_enum(inferred):
                    spec = inferred
            specs.append(spec)
        return specs

    def _declares_type(self, name: str) -> bool:
        return name in self._udt_fields or name in self._enum_defs

    def _builtin_constant_info(self, node):
        """The constant a member read names, ``size.small`` or
        ``strategy.oca.none``. A type or an enum of the script hides those of
        its name. A whole number has the type of its group."""
        if not isinstance(node, MemberAccess):
            return None
        receiver, member = node.object, node.member
        if isinstance(receiver, MemberAccess):
            receiver, member = receiver.object, f"{receiver.member}.{member}"
        group = ValueBindings.namespace_name(receiver)
        if group is None or self._declares_type(group):
            return None
        constant = constant_value(group, member)
        return constant if constant is not None and isinstance(constant.value, str) else None

    def _template_args_from_call(self, node: FuncCall) -> list[str]:
        callee = node.callee
        ann = getattr(callee, "annotations", None) or {}
        raw = ann.get("template_args") or []
        return [str(x).replace(" ", "") for x in raw]

    def _array_from_element_spec(self, value: ASTNode | None) -> TypeSpec | None:
        """Exact scalar element type for one ``array.from`` argument.

        Keep this refinement local to array construction.  General BinOp
        TypeSpec inference changes unrelated scalar comparator lowering across
        the corpus; array declarations only need enough structure to keep the
        analyzer's captured LHS type aligned with codegen's RHS vector type.
        """
        if value is None:
            return None
        if isinstance(value, NumberLiteral):
            return TypeSpec.primitive(
                "float" if isinstance(value.value, float) else "int"
            )
        if isinstance(value, BoolLiteral):
            return TypeSpec.primitive("bool")
        if isinstance(value, StringLiteral):
            return TypeSpec.primitive("string")
        if isinstance(value, UnaryOp):
            if value.op == "not":
                return TypeSpec.primitive("bool")
            operand = self._array_from_element_spec(value.operand)
            if operand is not None and operand.kind == "primitive" and operand.name in ("int", "int64", "float"):
                return operand
            return None
        if isinstance(value, BinOp):
            left = self._array_from_element_spec(value.left)
            right = self._array_from_element_spec(value.right)
            if value.op in ("==", "!=", ">", "<", ">=", "<=", "and", "or"):
                return TypeSpec.primitive("bool")
            if (left is not None and right is not None
                    and left.kind == "primitive" and right.kind == "primitive"):
                if left.name == "string" or right.name == "string":
                    return TypeSpec.primitive("string")
                if value.op == "/" or left.name == "float" or right.name == "float":
                    return TypeSpec.primitive("float")
                if left.name == "int" and right.name == "int":
                    return TypeSpec.primitive("int")
            return None
        if self._is_color_constructor(value):
            # A packed-ARGB color, as codegen's ``_is_color_value`` reads it:
            # the declaration and the constructor agree on ``int64_t``.
            return TypeSpec.primitive("color")
        spec = self._type_spec_from_expr(value)
        if spec is not None:
            return spec
        if isinstance(value, Identifier):
            sym = self._symbols.resolve(value.name)
            if sym is not None and sym.pine_type in {
                PineType.INT, PineType.FLOAT, PineType.BOOL,
                PineType.STRING, PineType.COLOR,
            }:
                return self._pine_type_to_spec(sym.pine_type)
        return None

    def _listed_element_spec(
        self, value: ASTNode, found: TypeSpec | None,
    ) -> TypeSpec | None:
        """The type of ``value`` in a written list. The visit takes every function
        of ``math`` for a float, and so a name that holds its result."""
        # A partial analyzer that only reads types has no sources to ask.
        sources = getattr(self, "_loop_type_sources", None)
        return found if sources is None else listed_element_spec(
            value, found, sources, self._value_bindings.declaration_bindings)

    def _note_defined_element(self, call: FuncCall, element: TypeSpec) -> None:
        """Keep what the body of a function gives as the element of a list
        before a call is read; the first reading is the definition's. Where the
        type of a value isn't certain there, each call says what the list holds.
        Both stay with the call: the same tree can be analyzed once more."""
        if not isinstance(self._current_top_level_stmt, (FuncDef, MethodDef)):
            return
        notes = call.annotations or {}
        if DEFINED_ELEMENT not in notes:
            notes = call.annotations = {
                **notes, DEFINED_ELEMENT: element, OPEN_ELEMENT: any(
                    self._operator_operand_type(arg) is None for arg in call.args)}
        if notes.get(OPEN_ELEMENT):
            self._list_makers.add(self._current_top_level_stmt.name)

    @classmethod
    def _is_color_constructor(cls, value: ASTNode | None) -> bool:
        """A color literal, ``color.<name>``, a ``color.new`` / ``rgb`` /
        ``from_gradient`` call, the cast ``color(x)``, or a conditional
        selecting one."""
        if isinstance(value, ColorLiteral):
            return True
        if isinstance(value, MemberAccess):
            return ValueBindings.namespace_name(value.object) == "color"
        if isinstance(value, FuncCall):
            callee = value.callee
            if isinstance(callee, Identifier):
                return callee.name == "color"
            return (isinstance(callee, MemberAccess)
                    and ValueBindings.namespace_name(callee.object) == "color"
                    and callee.member in ("new", "rgb", "from_gradient"))
        if isinstance(value, Ternary):
            return (cls._is_color_constructor(value.true_val)
                    or cls._is_color_constructor(value.false_val))
        return False

    @staticmethod
    def _selection_terminal_expr(
        body: list[ASTNode] | None,
    ) -> ASTNode | None:
        """Return one if/switch branch's value expression, if present."""
        if not body:
            return None
        terminal = body[-1]
        return terminal.expr if isinstance(terminal, ExprStmt) else terminal

    @staticmethod
    def _selection_node_is_na(node: ASTNode | None) -> bool:
        """Whether a selection arm is explicit or implicit Pine ``na``."""
        return (
            node is None
            or isinstance(node, NaLiteral)
            or (isinstance(node, Identifier) and node.name == "na")
        )

    @classmethod
    def _selection_contains_na(cls, node: ASTNode | None) -> bool:
        """Whether a selected value has a bare or implicit ``na`` arm."""
        if cls._selection_node_is_na(node):
            return True
        if isinstance(node, Ternary):
            return (cls._selection_contains_na(node.true_val)
                    or cls._selection_contains_na(node.false_val))
        if isinstance(node, IfStmt):
            return any(cls._selection_contains_na(cls._selection_terminal_expr(body))
                       for body in (node.body, node.else_body))
        if isinstance(node, SwitchStmt):
            return (
                any(cls._selection_contains_na(cls._selection_terminal_expr(body))
                    for _, body in node.cases)
                or cls._selection_contains_na(
                    cls._selection_terminal_expr(node.default_body)
                )
            )
        return False

    def _selection_type_spec(
        self,
        branches: list[tuple[ASTNode | None, TypeSpec | None]],
        *,
        nullable: bool | None = None,
    ) -> TypeSpec | None:
        """Keep exact callable joins, and the script's joins of collections,
        drawings, objects, strings and enums."""
        if nullable is None:
            nullable = any(self._selection_contains_na(node) for node, _ in branches)
        result: TypeSpec | None = None
        for node, spec in branches:
            if self._selection_node_is_na(node):
                continue
            if (nullable and spec is None
                    and isinstance(node, (ColorLiteral, MemberAccess, FuncCall))
                    and self._is_color_constructor(node)):
                spec = TypeSpec.primitive("color")
            if spec is None:
                return None
            # Two different drawing types can share the same C++ string
            # storage. A selection still needs a single Pine type.
            if (result is not None and result != spec
                    and (is_builtin_enum(result) or is_builtin_enum(spec))
                    and self._is_source_form(node)):
                from ..diagnostic_codes import render_diagnostic
                message, _ = render_diagnostic("PF-E2063", {
                    "first_type": str(result), "certain_type": str(spec),
                })
                self._error(message, node.loc)
            # Arrays and matrices carry their element type through the same
            # exact join. A mismatched arm still fails unification below.
            if (not nullable and spec.element is None
                    and spec.kind not in {"map", "udt"}
                    and spec != TypeSpec.primitive("string")
                    and not is_builtin_enum(spec)
                    and not isinstance(
                        self._current_top_level_stmt, (FuncDef, MethodDef),
                    )):
                return None
            result = (
                spec
                if result is None
                else unify_type_specs(result, spec)
            )
            if result is None:
                return None
        return result

    def _stored_value_spec(self, stmt: VarDecl | Assignment) -> TypeSpec | None:
        """The full type of what a declaration or an assignment stores."""
        declaration = (
            (id(stmt), stmt.name) if isinstance(stmt, VarDecl)
            else ValueBindings.write_declaration(stmt.target)
            if isinstance(stmt.target, Identifier) else None
        )
        if declaration is not None and declaration[0] in self._var_decl_types_by_node:
            # The declaration's own type: its name can have left the scope.
            return self._var_decl_types_by_node[declaration[0]][1]
        if isinstance(stmt, VarDecl):
            return (self._type_spec_from_hint(stmt.type_hint) if stmt.type_hint
                    else self._type_spec_from_expr(stmt.value))
        if isinstance(stmt.target, (Identifier, MemberAccess)):
            return (self._type_spec_from_expr(stmt.target)
                    or self._type_spec_from_expr(stmt.value))
        return None

    def _left_value_spec(self, stmt: VarDecl | Assignment) -> TypeSpec | None:
        """The collection, drawing or object a body's last statement leaves.

        A body that ends in ``T x = e`` or ``x := e`` has the value of ``x``,
        and one that ends in ``obj.f := e`` the value of the field, as if the
        bare name stood below it. A scalar, a string and an enum are typed by
        the statement's own visit and are not answered here. Where no call
        reads the result only a drawing is: a copy would be for nobody.
        """
        spec = self._stored_value_spec(stmt)
        if spec is None or spec.kind not in {"array", "map", "matrix", "udt"}:
            return None
        if spec.kind == "udt" and spec.name in _DRAWING_TYPE_NAMES:
            return spec
        # A table, for one, is no value in the C++.
        if (result_is_unread(stmt)
                or (spec.kind == "udt" and spec.name not in self._udt_fields)):
            return None
        return spec

    def _ternary_type_specs(
        self, value: Ternary,
    ) -> dict[int, tuple[TypeSpec | None, bool]]:
        """Derive arm specs and nullability once in the current lexical context."""
        # Keep results within this query: a later query on the same AST can
        # have different parameter, local or callable return types.
        specs: dict[int, tuple[TypeSpec | None, bool]] = {}
        pending = [(value, False)]
        while pending:
            node, ready = pending.pop()
            if id(node) in specs:
                continue
            if isinstance(node, Ternary):
                if not ready:
                    pending.append((node, True))
                    pending.append((node.false_val, False))
                    pending.append((node.true_val, False))
                    continue
                true_spec, true_na = specs[id(node.true_val)]
                false_spec, false_na = specs[id(node.false_val)]
                nullable = true_na or false_na
                spec = self._type_spec_from_expr(
                    node, _ternary_arms=(true_spec, false_spec, nullable),
                )
            else:
                spec = self._type_spec_from_expr(node)
                nullable = self._selection_contains_na(node)
            specs[id(node)] = (spec, nullable)
        return specs

    def _matrix_operand_spec(self, node: ASTNode) -> TypeSpec | None:
        """The type of the second operand of a matrix sum or product."""
        spec = self._type_spec_from_expr(node)
        # A partial analyzer that only reads types has no sources to ask.
        sources = getattr(self, "_loop_type_sources", None)
        if spec is None and sources is not None:
            spec = argument_value_spec(
                node, sources, self._value_bindings.declaration_bindings)
        return spec

    def _type_spec_from_expr(
        self,
        value: ASTNode | None,
        *,
        _ternary_arms: tuple[TypeSpec | None, TypeSpec | None, bool] | None = None,
    ) -> TypeSpec | None:
        if value is None:
            return None
        constant = self._builtin_constant_info(value)
        if constant is not None:
            return constant.type_spec
        from ..drawing_all import drawing_all_result_spec
        drawing_spec = drawing_all_result_spec(
            value, getattr(self, "_method_signatures", ()))
        if drawing_spec is not None:
            return drawing_spec
        budget = getattr(self, "_budget", None)
        if budget is not None:
            # A method chain re-infers each receiver more than once, so this
            # recursion can outgrow the visitor checkpoints.
            self._budget_visit_count += 1
            if self._budget_visit_count % 128 == 0:
                budget.check(value.loc, Phase.ANALYZER)
        if isinstance(value, NumberLiteral):
            return TypeSpec.primitive(
                "float" if isinstance(value.value, float) else "int"
            )
        if isinstance(value, BoolLiteral):
            return TypeSpec.primitive("bool")
        if isinstance(value, StringLiteral):
            return TypeSpec.primitive("string")
        if isinstance(value, Ternary):
            if _ternary_arms is None:
                return self._ternary_type_specs(value)[id(value)][0]
            true_spec, false_spec, nullable = _ternary_arms
            selection_spec = self._selection_type_spec([
                (value.true_val, true_spec),
                (value.false_val, false_spec),
            ], nullable=nullable)
            if (selection_spec is not None
                    and selection_spec.kind == "primitive"
                    and selection_spec.name in {"int", "int64"}
                    and id(value) in getattr(self, "_ternary_int_fallbacks", ())):
                # An integer spec must not retype the analyzed missing arm.
                return None
            return selection_spec
        if isinstance(value, Subscript):
            # Pine's history operator preserves the value type: a
            # ``Series<line>`` read such as ``h[1]`` is a scalar ``line``
            # handle and ``c[1]`` of a user-defined object the reference ``c``
            # held (fixtures/udt_history_tv), not the legacy numeric fallback.
            # Primitive history inference already flows through PineType in
            # ``_visit_Subscript``.
            receiver_spec = self._type_spec_from_expr(value.object)
            if (receiver_spec is not None
                    and receiver_spec.kind == "udt"
                    and (receiver_spec.name in _DRAWING_TYPE_NAMES
                         or receiver_spec.name in self._udt_fields)):
                return receiver_spec
            if (receiver_spec is not None
                    and receiver_spec.kind in ("array", "matrix", "map")
                    and self._collection_history_is_supported(value)):
                # A collection's history is a collection of its
                # type (fixtures/array_history_tv; pineforge_codegen/
                # collection_history.py); a legacy read keeps the element
                # typing it had.
                return receiver_spec
            return None
        if isinstance(value, (IfStmt, SwitchStmt)):
            bodies = ([value.body, value.else_body] if isinstance(value, IfStmt)
                      else [*(body for _case, body in value.cases), value.default_body])
            arms = [self._selection_terminal_expr(body) for body in bodies]
            return self._selection_type_spec(
                [(arm, self._type_spec_from_expr(arm)) for arm in arms])
        if isinstance(value, (ForStmt, ForInStmt, WhileStmt)):
            return (value.annotations or {}).get(LOOP_VALUE_ANNOTATION)
        if isinstance(value, (VarDecl, Assignment)):
            return self._left_value_spec(value)
        if isinstance(value, FuncCall):
            exact = getattr(
                self, "_callable_bound_return_specs_by_node", {}
            ).get(id(value))
            if exact is not None:
                return exact
            cal = value.callee
            if isinstance(cal, Identifier) and cal.name == "input":
                kind = plain_input_type(
                    plain_input_default(value), is_bound=ValueBindings.has_value_binding)
                if kind == PineType.COLOR:
                    # Keep the semantic color distinct from its int64 storage.
                    return TypeSpec.primitive(kind.value)
            if (isinstance(cal, Identifier) and cal.name in ("line", "box")
                    and len(value.args) == 1 and not value.kwargs
                    and isinstance(value.args[0], NaLiteral)):
                return TypeSpec.udt(cal.name)
            func = cal.member if isinstance(cal, MemberAccess) else None
            ns = cal.object.name if isinstance(cal, MemberAccess) and isinstance(cal.object, Identifier) else None
            result = sigs.NAMESPACE_RESULTS.get((ns, func))
            if result is not None and not ValueBindings.has_value_binding(cal.object):
                return self._pine_type_to_spec(result)
            targs = self._template_args_from_call(value)
            if isinstance(cal, MemberAccess):
                # The call already chose a scalar overload in its lexical
                # scope. Reuse it without walking the receiver's operands.
                typed_receiver_spec = (
                    (cal.object.annotations or {}).get("scalar_method_receiver")
                    or self._type_spec_from_expr(cal.object)
                )
                if (ns == "array" and func in ARRAY_TYPED_RESULTS
                        and typed_receiver_spec is None
                        and ValueBindings.has_value_binding(cal.object)):
                    # A return type can be queried after the local scope has closed.
                    binding = self._value_bindings.declaration_bindings.get(id(cal.object))
                    if binding is not None:
                        typed_receiver_spec = self._operator_types_by_node.get(binding[0])
                typed_receiver_name = self._method_type_name(
                    cal.object, typed_receiver_spec, func)
                method_key = (
                    f"{typed_receiver_name}.{func}"
                    if typed_receiver_name is not None
                    else None
                )
                method_info = next(
                    (
                        info
                        for info in getattr(self, "_func_infos", ())
                        if info.name == method_key
                        and getattr(info, "is_udt_method", False)
                    ),
                    None,
                ) if typed_receiver_name is not None else None
                if method_info is not None:
                    return_spec = getattr(
                        method_info, "return_type_spec", None
                    )
                    if return_spec is not None:
                        return return_spec
                    udt_return = getattr(
                        method_info, "udt_return_type", None
                    )
                    if udt_return is not None:
                        return TypeSpec.udt(udt_return)
                    if method_info.return_type in {
                        PineType.INT,
                        PineType.FLOAT,
                        PineType.BOOL,
                        PineType.STRING,
                        PineType.COLOR,
                    }:
                        return self._pine_type_to_spec(
                            method_info.return_type
                        )
                    return None
                if (
                    method_key is not None
                    and method_key in getattr(self, "_method_signatures", {})
                ):
                    # A later authored method declaration owns this surface.
                    # Its body-derived return type is not available yet, but a
                    # same-named builtin must not lend it a false type.
                    return None
                if (
                    typed_receiver_spec is not None
                    and typed_receiver_spec.kind == "udt"
                    and typed_receiver_spec.name in self._udt_fields
                    and func == "copy"
                ):
                    return typed_receiver_spec
            # Drawing-objects-as-data return typing: *.new / *.copy -> handle of
            # the self-type; linefill.get_line* -> line; chart.point.* -> point.
            if cast_kind := na_reference_cast_kind(value):
                return TypeSpec.udt(cast_kind)
            if ns == "polyline" and func == "new":
                return TypeSpec.udt("polyline")
            if ns in _DRAWING_NS:
                if func in ("new", "copy"):
                    return TypeSpec.udt(ns)
                if ns == "linefill" and func in ("get_line1", "get_line2"):
                    return TypeSpec.udt("line")
                if ns == "label" and func == "get_text":
                    return TypeSpec.primitive("string")
            if (isinstance(cal, MemberAccess) and isinstance(cal.object, MemberAccess)
                    and isinstance(cal.object.object, Identifier)
                    and cal.object.object.name == "chart" and cal.object.member == "point"):
                return TypeSpec.udt("chart.point")
            if ns == "array" and func in ARRAY_SCALAR_CTORS:
                return ARRAY_SCALAR_CTORS[func]
            if ns == "array" and func in ("new", "from"):
                if targs:
                    elem = self._type_spec_from_hint(targs[0]) or self._named_element_spec(targs[0])
                    return TypeSpec.array(elem)
                if func == "from" and value.args:
                    element = array_from_element_type(
                        (arg, self._listed_element_spec(
                            arg, self._array_from_element_spec(arg)
                            or self._pine_type_to_spec(self._visit(arg))))
                        for arg in value.args
                    )
                    if element is not None:
                        self._note_defined_element(value, element)
                        return TypeSpec.array(element_in_every_call(value, element))
                    first = self._visit(value.args[0])
                    return TypeSpec.array(self._pine_type_to_spec(first))
                return TypeSpec.array(TypeSpec.primitive("float"))
            if (ns == "array" and func in ARRAY_TYPED_RESULTS
                    and (not ValueBindings.has_value_binding(cal.object)
                         or (typed_receiver_spec is not None
                             and typed_receiver_spec.kind == "primitive"))):
                if func == "copy":
                    receiver = self._direct_namespace_array_copy_source(value)
                else:
                    key = "id1" if func == "concat" else "id"
                    receiver = value.args[0] if value.args else value.kwargs.get(key)
                result = array_result_spec(func, self._type_spec_from_expr(receiver))
                if result is not None:
                    return result
            if ns == "matrix" and func == "new":
                if targs:
                    elem = self._type_spec_from_hint(targs[0]) or self._named_element_spec(targs[0])
                else:
                    elem = TypeSpec.primitive("float")
                return TypeSpec.matrix(elem)
            if ns == "matrix" and not ValueBindings.has_value_binding(cal.object):
                receiver = (value.args[0] if value.args else
                            value.kwargs.get("id1", value.kwargs.get("id")))
                result = matrix_result_spec(
                    func, value, self._type_spec_from_expr(receiver),
                    self._matrix_operand_spec, namespace=True)
                if result is not None:
                    return result
            if ns == "map" and func == "new":
                key, held = targs if len(targs) == 2 else ("string", "float")
                return self._type_spec_from_hint(f"map<{key},{held}>")
            if ns == "map":
                receiver = value.args[0] if value.args else value.kwargs.get("id")
                recv_spec = self._type_spec_from_expr(receiver)
                if recv_spec is not None and recv_spec.kind == "map":
                    result = sigs.collection_result(recv_spec, func)
                    if result is not None:
                        return result
            if ns in ("str", "ta"):
                function = sigs.get_intrinsic(ns, func)
                result = None if function is None else function.primary.result
                if result is not None and result.kind == "array":
                    return result
            if ns == "request" and func == "security":
                # A single collection or point keeps its type just as it does
                # when it occupies one position of a requested tuple.
                payload = self._type_spec_from_expr(request_argument(value, "expression"))
                if requested_whole(payload):
                    return payload
            if ns == "request" and func == "security_lower_tf":
                # ``request.security_lower_tf`` returns array<T> where T
                # is the Pine type of the expression argument. We use the
                # PineType cached on the FuncCall by the analyzer's
                # ``_handle_request_security_lower_tf`` to avoid a second
                # ``_visit`` (which would double-allocate TA call sites
                # for TA-bearing expressions).
                anns = getattr(value, "annotations", None) or {}
                if anns.get("lower_tf_tuple_element_types"):
                    # A list for each part of a tuple: they have no one type,
                    # and the tuple's shape names theirs.
                    return None
                inner = anns.get("lower_tf_element_pine_type")
                if inner is None:
                    return TypeSpec.array(TypeSpec.primitive("float"))
                return TypeSpec.array(self._pine_type_to_spec(inner))
            if ns in self._udt_fields and func in {"new", "copy"}:
                return TypeSpec.udt(ns)
            if isinstance(cal, MemberAccess):
                recv_spec = typed_receiver_spec
                if (result := array_result_spec(func, recv_spec)) is not None:
                    return result
                if recv_spec is not None and recv_spec.kind == "map":
                    result = sigs.collection_result(recv_spec, func)
                    if result is not None:
                        return result
                result = matrix_result_spec(
                    func, value, recv_spec, self._matrix_operand_spec)
                if result is not None:
                    return result
                # Drawing method-form: a.copy() -> same handle; lf.get_line*() -> line.
                if (recv_spec is not None and recv_spec.kind == "udt"
                        and recv_spec.name in _DRAWING_TYPE_NAMES):
                    if func == "copy":
                        return recv_spec
                    if recv_spec.name == "linefill" and func in ("get_line1", "get_line2"):
                        return TypeSpec.udt("line")
                    if recv_spec.name == "label" and func == "get_text":
                        return TypeSpec.primitive("string")
                # An unresolved receiver cannot borrow a free function's result.
                fname = method_key
            else:
                fname = cal.name if isinstance(cal, Identifier) else None
            if fname and fname in getattr(self, "_func_return_type_specs", {}):
                return self._func_return_type_specs[fname]
            if fname and fname in getattr(self, "_func_udt_return_types", {}):
                # A drawing or an object of the script's own type, so that a
                # function that ends in this call returns it too.
                udt_return = self._func_udt_return_types[fname]
                if udt_return in _DRAWING_TYPE_NAMES or udt_return in self._udt_fields:
                    return TypeSpec.udt(udt_return)
        if isinstance(value, Identifier) and not ValueBindings.names_namespace(value):
            sym = self._identifier_symbol(value)
            if sym is not None:
                if sym.type_spec is not None:
                    return sym.type_spec
                if sym.pine_type in {
                    PineType.INT,
                    PineType.FLOAT,
                    PineType.BOOL,
                    PineType.STRING,
                    PineType.COLOR,
                }:
                    return self._pine_type_to_spec(sym.pine_type)
        if isinstance(value, MemberAccess):
            owner = self._type_spec_from_expr(value.object)
            if (ValueBindings.namespace_name(value.object, owner_spec=owner) is None
                    and owner is not None and owner.kind == "udt" and owner.name):
                return (self._udt_field_type_specs.get(owner.name) or {}).get(value.member)
            if self._builtin_sizing_constant(value) is not None:
                return TypeSpec.primitive("string")
        return None

    @staticmethod
    def _direct_terminal_return_expr(func_def) -> ASTNode | None:
        """Return a UDF's direct terminal expression, if it has one."""
        if not func_def.body:
            return None
        last_stmt = func_def.body[-1]
        if isinstance(last_stmt, ExprStmt):
            return last_stmt.expr
        if not isinstance(last_stmt, TupleLiteral) and hasattr(last_stmt, "loc"):
            return last_stmt
        return None

    def _terminal_reads_shadowed_global(self, func_def, terminal) -> bool:
        """Whether a terminal expression reads a callee local that hides a global.

        The call-site query resolves names in the callee's definition scope,
        which holds the globals and, through the caller's parameter specs, the
        parameters, but not the locals the body declares. A local that has the
        name of a global would be read as that global, whatever its own value
        type, so the query cannot answer for it. A read the body's first visit
        bound to a global, to a parameter or to nothing (a namespace), and a
        local whose name no global has, stay answerable.
        """
        parameters = set(func_def.params)
        definition = self._operator_definition_scopes.get(
            id(func_def), self._symbols.global_scope,
        )
        for node, _depth in iter_ast_nodes(terminal):
            if not isinstance(node, Identifier) or node.name in parameters:
                continue
            scope = self._identifier_binding_scopes.get(id(node))
            if (scope is not None and scope != "global"
                    and definition.resolve(node.name) is not None):
                return True
        return False

    def _callsite_terminal_return_spec(
        self,
        func_def,
        parameter_specs: dict[str, TypeSpec | None],
    ) -> TypeSpec | None:
        """Query a terminal result with callee parameters and lexical globals.

        Arguments have already been typed in the caller. Reuse the read-only
        operator query to carry their specs through nested collection calls
        without visiting arguments or allocating TA/request state again. A
        terminal that reads a callee local hiding a global is not answered
        here: the callee's cached return type was read in its body's scope.
        """
        if self._terminal_reads_shadowed_global(
                func_def, self._direct_terminal_return_expr(func_def)):
            return None
        previous_owner = self._current_top_level_stmt
        previous_scope = self._symbols.current_scope
        self._symbols.current_scope = self._operator_definition_scopes.get(
            id(func_def), self._symbols.global_scope,
        )
        self._current_top_level_stmt = func_def
        try:
            return OperatorTypeQuery(
                self, parameter_specs,
            )._type_spec_from_expr(self._direct_terminal_return_expr(func_def))
        finally:
            self._current_top_level_stmt = previous_owner
            self._symbols.current_scope = previous_scope

    def _callable_value_return_spec(self, func_def, parameter_specs, *, members=False,
                                    query=None):
        """Read a callable's value with its lexical locals and concrete inputs.

        This query never revisits the analyzer or allocates stateful call sites.
        Each branch gets its own environment, so an expired local cannot borrow
        the type of a same-named global or another branch's declaration.
        ``members`` asks for the types in the tuple that the body ends in, and
        ``query`` is the class that reads the body.
        """
        if query is None:
            # What goes into a list can come out of another function, and the
            # own lines of that one say what this call gets from it.
            query = AnswerQuery if func_def.name in self._list_makers else OperatorTypeQuery
        previous_owner = self._current_top_level_stmt
        previous_scope = self._symbols.current_scope
        self._symbols.current_scope = self._operator_definition_scopes.get(
            id(func_def), self._symbols.global_scope,
        )
        self._current_top_level_stmt = func_def
        try:
            query = query(self, dict(parameter_specs))
            result = query.body_value_spec(func_def.body)
            if members:
                last = func_def.body[-1]
                last = last.expr if isinstance(last, ExprStmt) else last
                result = (tuple(map(query._value_spec, last.elements))
                          if isinstance(last, TupleLiteral) else query._member_specs(last))
            return result
        finally:
            self._current_top_level_stmt = previous_owner
            self._symbols.current_scope = previous_scope

    def _keep_answer(self, name: str, kind: PineType) -> None:
        """Keep what a call of a function gave as the type of the function."""
        if kind == PineType.STRING and self._func_return_types.get(name) != kind:
            self._texts_of_calls.add(name)
        self._func_return_types[name] = kind

    def _reads_a_text_of_calls(self, value) -> bool:
        """Whether a call in ``value`` is of a function whose text comes from a
        call of it, and not from its lines."""
        return bool(self._texts_of_calls) and any(
            isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
            and node.callee.name in self._texts_of_calls
            for node, _depth in iter_ast_nodes(value))

    def _own_answer(self, name: str, kinds: tuple, *, members: bool = False):
        """What a function gives for arguments of these types, by its own lines
        and those of the functions that it calls. None, or no members, where
        they don't say it.

        The type that is kept for a function can be that of its first call.
        Each mixture of types is read once, whatever number of paths leads to
        it."""
        key = name, kinds, members
        if key not in self._own_answers:
            # A function cannot call itself, so nothing asks before it is known.
            self._own_answers[key] = () if members else None
            definition = self._func_defs[name]
            self._own_answers[key] = self._callable_value_return_spec(
                definition, dict(zip(definition.params, kinds)),
                members=members, query=AnswerQuery)
        return self._own_answers[key]

    def _terminal_map_selection_return_spec(
        self,
        value: ASTNode | None,
        parameter_specs: dict[str, TypeSpec | None],
    ) -> TypeSpec | None:
        """Infer a map returned by a terminal ternary/block selection.

        Untyped UDF parameters do not have a lexical ``TypeSpec`` while their
        definition is first analyzed.  At a concrete call site, however, the
        argument specs are known.  Propagate those specs through only the two
        Pine selection shapes whose result type is determined by compatible
        branches: ``condition ? a : b`` and terminal ``if`` expressions.

        A direct ``na`` arm is context-typed by the opposite map arm.  All
        other unresolved or incompatible shapes return ``None`` so this helper
        cannot turn a scalar/non-map UDF into a map-returning function.
        """

        def branch_terminal(node: ASTNode | None) -> ASTNode | None:
            if not isinstance(node, IfStmt):
                return node
            if not node.body or not node.else_body:
                return None
            return node

        def body_terminal(body: list[ASTNode] | None) -> ASTNode | None:
            if not body:
                return None
            terminal = body[-1]
            return terminal.expr if isinstance(terminal, ExprStmt) else terminal

        def resolve(node: ASTNode | None) -> TypeSpec | None:
            if node is None or isinstance(node, NaLiteral):
                return None
            if isinstance(node, Identifier) and node.name in parameter_specs:
                spec = parameter_specs[node.name]
                return spec if spec is not None and spec.kind == "map" else None
            if isinstance(node, Ternary):
                return compatible(node.true_val, node.false_val)
            if isinstance(node, IfStmt):
                return compatible(
                    body_terminal(node.body),
                    body_terminal(node.else_body),
                )
            spec = self._type_spec_from_expr(node)
            return spec if spec is not None and spec.kind == "map" else None

        def compatible(
            left_node: ASTNode | None,
            right_node: ASTNode | None,
        ) -> TypeSpec | None:
            left_node = branch_terminal(left_node)
            right_node = branch_terminal(right_node)
            if left_node is None or right_node is None:
                return None
            left = resolve(left_node)
            right = resolve(right_node)
            if left is not None and right is not None:
                return left if left == right else None
            if left is not None and isinstance(right_node, NaLiteral):
                return left
            if right is not None and isinstance(left_node, NaLiteral):
                return right
            return None

        if isinstance(value, Ternary):
            return compatible(value.true_val, value.false_val)
        if isinstance(value, IfStmt):
            return compatible(
                body_terminal(value.body),
                body_terminal(value.else_body),
            )
        return None

    def _terminal_map_call_return(
        self,
        value: ASTNode | None,
        parameter_specs: dict[str, TypeSpec | None] | None = None,
    ) -> tuple[PineType, TypeSpec | None] | None:
        """Return metadata for a direct terminal map call in a UDF.

        This deliberately does not participate in general expression or
        declaration inference. During function-definition analysis it uses
        the active lexical scope for locals and typed parameters; for untyped
        parameters it may be called again with call-site ``parameter_specs``.
        Arbitrary-expression receivers stay out of scope because their map
        method routing is not supported yet.
        """
        if not isinstance(value, FuncCall) or not isinstance(
            value.callee, MemberAccess
        ):
            return None

        callee = value.callee
        method = callee.member
        param_names = sigs.get_param_names("map", method)
        if param_names is None:
            return None
        if ValueBindings.namespace_name(callee.object) == "map":
            receiver = value.args[0] if value.args else value.kwargs.get("id")
        elif isinstance(callee.object, Identifier):
            # Global/local/typed-parameter method forms only. Do not infer an
            # arbitrary expression receiver that codegen cannot route.
            param_names = param_names[1:]
            receiver = callee.object
        else:
            return None

        # Match the map binder's positional-prefix/named-slot rule without
        # changing the codegen diagnostics of malformed calls.
        if len(value.args) > len(param_names):
            return None
        if any(name not in param_names for name in value.kwargs):
            return None
        if any(name in value.kwargs for name in param_names[:len(value.args)]):
            return None
        provided = set(param_names[:len(value.args)]) | set(value.kwargs)
        if provided != set(param_names):
            return None
        if receiver is None:
            return None

        recv_spec = None
        if (
            isinstance(receiver, Identifier)
            and parameter_specs is not None
            and receiver.name in parameter_specs
        ):
            recv_spec = parameter_specs.get(receiver.name)
            # An unresolved parameter still shadows any same-named global.
            if recv_spec is None:
                return None
        else:
            recv_spec = self._type_spec_from_expr(receiver)
        if recv_spec is None or recv_spec.kind != "map":
            return None

        if method in ("clear", "put_all"):
            return PineType.VOID, None
        if method == "keys":
            return (
                PineType.VOID,
                TypeSpec.array(recv_spec.key or TypeSpec.primitive("string")),
            )
        if method == "values":
            return (
                PineType.VOID,
                TypeSpec.array(recv_spec.value or TypeSpec.primitive("float")),
            )
        if method == "copy":
            return PineType.VOID, recv_spec
        if (
            method in ("put", "get", "remove")
            and recv_spec.value is not None
            and recv_spec.value.kind == "primitive"
            and recv_spec.value.name == "string"
        ):
            return PineType.STRING, None
        return None

    @staticmethod
    def _direct_namespace_array_copy_source(
        value: ASTNode | None,
    ) -> ASTNode | None:
        """Return the sole receiver of an exact ``array.copy`` call shape.

        Pine v6 accepts either ``array.copy(source)`` or
        ``array.copy(id=source)``.  Keep this structural helper exact so an
        invalid duplicate receiver or an unrelated keyword stays fail closed.
        Namespace shadowing is intentionally checked by the callers whose
        lexical scope is still live.
        """
        if not isinstance(value, FuncCall) or not isinstance(
            value.callee, MemberAccess
        ):
            return None
        callee = value.callee
        if not (
            isinstance(callee.object, Identifier)
            and callee.object.name == "array"
            and callee.member == "copy"
        ):
            return None
        if len(value.args) == 1 and not value.kwargs:
            return value.args[0]
        if not value.args and set(value.kwargs) == {"id"}:
            return value.kwargs["id"]
        return None

    @staticmethod
    def _pine_type_to_spec(pine_type: PineType) -> TypeSpec:
        mapping = {
            PineType.INT: "int",
            PineType.FLOAT: "float",
            PineType.BOOL: "bool",
            PineType.STRING: "string",
            PineType.COLOR: "color",
        }
        return TypeSpec.primitive(mapping.get(pine_type, "float"))

    def _type_hint_to_pine(self, hint: str) -> PineType:
        """Convert a type hint string to PineType."""
        if "<" in hint:
            return PineType.UNKNOWN
        mapping = {
            "int": PineType.INT,
            "float": PineType.FLOAT,
            "bool": PineType.BOOL,
            "string": PineType.STRING,
            "color": PineType.COLOR,
        }
        return mapping.get(hint, PineType.UNKNOWN)

    def _extract_literal_value(self, node: ASTNode) -> Any:
        """Extract a Python literal value from an AST node."""
        if isinstance(node, NumberLiteral):
            return node.value
        if isinstance(node, StringLiteral):
            return node.value
        if isinstance(node, BoolLiteral):
            return node.value
        if isinstance(node, NaLiteral):
            return None
        if isinstance(node, Identifier):
            return node.name
        if isinstance(node, MemberAccess):
            if isinstance(node.object, Identifier):
                obj = ValueBindings.namespace_name(node.object)
                if obj in self._enum_defs:
                    members = self._enum_defs[obj]
                    return members.index(node.member) if node.member in members else None
            else:
                obj = self._extract_literal_value(node.object)
            return f"{obj}.{node.member}" if obj is not None else None
        if isinstance(node, UnaryOp) and node.op == "-":
            val = self._extract_literal_value(node.operand)
            if isinstance(val, (int, float)):
                return -val
        return None


class OperatorTypeQuery(TypeHelper):
    """Read refusal proofs without changing storage or callable return facts."""

    def __init__(self, analyzer, parameter_types):
        self._analyzer = analyzer
        self._parameter_types = parameter_types
        self._type_query_memo = None

    def __getattr__(self, name):
        return getattr(self._analyzer, name)

    def _memoized_type(self, node, kind, context, infer):
        # Share successful and unresolved results across the value/operand
        # fallback paths of one read-only query. Drop the entire memo when
        # that query returns, before any declaration, scope or callable facts
        # can change. A later query, even on this object, starts fresh.
        memo = self._type_query_memo
        root = memo is None
        if root:
            memo = self._type_query_memo = {}
        try:
            key = (kind, id(node), context)
            if key not in memo:
                if self._analyzer._budget is not None:
                    self._analyzer._budget.check(
                        getattr(node, "loc", None), Phase.ANALYZER,
                    )
                memo[key] = infer()
            return memo[key]
        finally:
            if root:
                self._type_query_memo = None

    def _operand_type(self, node):
        return self._memoized_type(
            node, "operand", None,
            lambda: self._analyzer._operator_operand_type_uncached(
                node, self._parameter_types, self,
            ),
        )

    def check_body(self, body):
        for node in body:
            self._check_node(node)

    def body_value_spec(self, body):
        """Infer declaration and terminal value types without checking operators."""
        result = None
        for node in body or ():
            if self._analyzer._budget is not None:
                self._analyzer._budget.check(node.loc, Phase.ANALYZER)
            if isinstance(node, VarDecl):
                result = self._declaration_spec(node)
                self._parameter_types[node.name] = result
            elif isinstance(node, Assignment):
                result = (
                    self._parameter_types.get(node.target.name)
                    if isinstance(node.target, Identifier)
                    else self._value_spec(node.target)
                )
                if result is None:
                    result = self._value_spec(node.value)
            elif isinstance(node, TupleAssign):
                # Tuple elements are independent value bindings.
                specs = self._member_specs(node.value)
                for index, name in enumerate(node.names):
                    self._parameter_types[name] = (
                        specs[index] if index < len(specs) else None
                    )
                result = None
            elif isinstance(node, IfStmt):
                result = self._choice_spec([node.body, node.else_body])
            elif isinstance(node, SwitchStmt):
                result = self._choice_spec(
                    [*(body for _, body in node.cases), node.default_body])
            elif isinstance(node, ExprStmt):
                result = self._value_spec(node.expr)
            else:
                result = self._value_spec(node)
        return result

    def _declaration_spec(self, node):
        return (
            self._type_spec_from_hint(node.type_hint)
            if node.type_hint else self._value_spec(node.value)
        )

    def _member_specs(self, value):
        """The types of the values that a tuple's names are given."""
        if isinstance(value, IfStmt):
            return self._chosen_member_specs([value.body, value.else_body])
        if isinstance(value, SwitchStmt):
            return self._chosen_member_specs(
                [*(body for _, body in value.cases), value.default_body])
        shape = (
            self._analyzer._called_tuple_shape(value, self._call_profile(value))
            if isinstance(value, FuncCall) else None
        )
        return shape.specs if shape is not None else ()

    def _chosen_member_specs(self, bodies):
        """The kind that all arms of an ``if`` or a ``switch`` give at each place
        of a tuple: a number, a bool, a text or a color. An arm that gives na
        there has that of the others. A function's name for a number out of a
        tuple is a float (``_visit_TupleAssign``). A list or an object has the
        type that the choice itself shows (``_chosen_tuple_shape``)."""
        na = TypeSpec.primitive("na")
        arms = []
        for body in filter(None, bodies):
            arm = type(self)(self._analyzer, dict(self._parameter_types))
            arm.body_value_spec(body)
            last = self._selection_terminal_expr(body)
            arms.append([
                na if self._selection_node_is_na(member) else arm._value_spec(member)
                for member in last.elements
            ] if isinstance(last, TupleLiteral) else arm._member_specs(last))

        def common(members):
            given = [spec for spec in members if spec != na]
            if not given or None in given:
                return None
            joined = given[0]
            for spec in given[1:]:
                joined = joined and join_value_types(joined, spec)
            if joined is None or joined.kind != "primitive":
                return None
            return joined if joined in NOT_NUMBERS else TypeSpec.primitive("float")

        return tuple(map(common, zip(*arms)))

    def _call_profile(self, call):
        """A function of the script and the types that a call hands to it."""
        if (not isinstance(call.callee, Identifier)
                or call.callee.name not in self._analyzer._func_defs):
            return None
        name = call.callee.name
        args = self._analyzer._bind_callable_args(
            call, list(self._analyzer._func_defs[name].params)
        )
        return name, tuple(
            self._value_spec(arg) if arg is not None else None for arg in args
        )

    def _choice_spec(self, bodies):
        result = None
        for index, body in enumerate(bodies):
            spec = type(self)(
                self._analyzer, dict(self._parameter_types)
            ).body_value_spec(body)
            result = unify_type_specs(
                result, spec,
                left_is_na=not any(bodies[:index]), right_is_na=not body,
            )
        return result

    def _value_spec(self, value):
        return self._memoized_type(
            value, "value", None, lambda: self._value_spec_uncached(value),
        )

    def _value_spec_uncached(self, value):
        spec = self._type_spec_from_expr(value)
        if spec is None:
            spec = self._operand_type(value)
        return spec

    def _check_node(self, node):
        if not isinstance(node, ASTNode):
            if isinstance(node, (tuple, list)):
                for child in node:
                    self._check_node(child)
            elif isinstance(node, dict):
                for child in node.values():
                    self._check_node(child)
            return
        if isinstance(node, VarDecl):
            self._check_node(node.value)
            if node.type_hint:
                spec = self._analyzer._written_type_spec(node.type_hint)
                self._analyzer._check_nominal_slot(
                    node.value, spec, f"declaration '{node.name}'", self._parameter_types,
                    place="first value", statement=node,
                )
            else:
                spec = self._analyzer._proven_operand_type(node.value, self._parameter_types)
            self._parameter_types[node.name] = spec
            return
        if isinstance(node, Assignment):
            self._check_node(node.value)
            if node.op != ":=":
                self._analyzer._check_operator_operands(
                    node, node.op[:-1], (node.target, node.value), self._parameter_types,
                )
            self._analyzer._check_stored_value(node, self._parameter_types)
            if isinstance(node.target, Identifier):
                name = node.target.name
                if self._parameter_types.get(name) is None:
                    spec = self._analyzer._proven_operand_type(node.value, self._parameter_types)
                    if spec == TypeSpec.primitive("int"):
                        # A float variable takes an int, too.
                        spec = TypeSpec.primitive("number")
                    self._parameter_types[name] = spec
            return
        if isinstance(node, TupleAssign):
            self._check_node(node.value)
            # A tuple's legacy scalar slots do not establish operand proofs.
            for name in node.names:
                self._parameter_types[name] = None
            return
        if isinstance(node, (IfStmt, SwitchStmt)):
            if isinstance(node, IfStmt):
                self._check_node(node.condition)
                bodies = [node.body, node.else_body]
            else:
                self._check_node(node.expr)
                for condition, _body in node.cases:
                    self._check_node(condition)
                    if node.expr is not None and condition is not None:
                        self._analyzer._check_operator_operands(
                            node, "==", (node.expr, condition), self._parameter_types,
                        )
                bodies = [body for _condition, body in node.cases] + [node.default_body]
            branches = []
            for body in bodies:
                local_types = dict(self._parameter_types)
                OperatorTypeQuery(self._analyzer, local_types).check_body(body)
                # A name that the arm declares is not the variable around it.
                for stmt in body:
                    for name in (stmt.names if isinstance(stmt, TupleAssign)
                                 else (stmt.name,) if isinstance(stmt, VarDecl) else ()):
                        local_types[name] = self._parameter_types.get(name)
                branches.append(local_types)
            for name in list(self._parameter_types):
                spec = branches[0].get(name)
                for branch in branches[1:]:
                    other = branch.get(name)
                    spec = join_value_types(spec, other) if spec is not None and other is not None else None
                self._parameter_types[name] = spec
            return
        # Loop bodies have their own lexical bindings. Shadow loop variables
        # before checking their operators, rather than borrowing a global.
        body = getattr(node, "body", None)
        if isinstance(body, list):
            local_types = dict(self._parameter_types)
            names = [getattr(node, "var", None), *(getattr(node, "vars", None) or ())]
            for name in names:
                if name is not None:
                    local_types[name] = None
            for field, value in vars(node).items():
                if field not in {"loc", "annotations", "body"}:
                    self._check_node(value)
            OperatorTypeQuery(self._analyzer, local_types).check_body(body)
            return
        for field, value in vars(node).items():
            if field not in {"loc", "annotations"}:
                self._check_node(value)
        if isinstance(node, FuncCall):
            self._analyzer._check_element_types(node, self._parameter_types)
            self._analyzer._check_builtin_enum_arguments(node, self._parameter_types)
        if isinstance(node, BinOp):
            op, operands = node.op, (node.left, node.right)
        elif isinstance(node, UnaryOp):
            op, operands = node.op, (node.operand,)
        elif isinstance(node, Ternary):
            op, operands = "?:", (node.condition, node.true_val, node.false_val)
        elif isinstance(node, FuncCall):
            self._analyzer._check_argument_kinds(node, self._parameter_types)
            return
        else:
            return
        self._analyzer._check_operator_operands(node, op, operands, self._parameter_types)

    def _type_spec_from_expr(self, value, *, _ternary_arms=None):
        return self._memoized_type(
            value, "spec", _ternary_arms,
            lambda: self._type_spec_from_expr_uncached(
                value, _ternary_arms=_ternary_arms,
            ),
        )

    def _type_spec_from_expr_uncached(self, value, **kwargs):
        if isinstance(value, Identifier):
            return self._operand_type(value)
        if isinstance(value, FuncCall):
            profile = self._call_profile(value)
            exact = self._analyzer._callable_return_specs_by_profile.get(profile)
            if (exact is None and profile is not None
                    and profile[0] in self._analyzer._texts_of_calls):
                # The text that is kept for the function is that of another call.
                name, kinds = profile
                exact = self._analyzer._own_answer(name, kinds)
                if exact is None and not {None, TypeSpec.primitive("string")} & set(kinds):
                    return None
            if (exact is None and profile is not None
                    and profile[0] in self._analyzer._list_makers):
                # So is the list that is kept for it, or that of the definition.
                own = self._analyzer._own_answer(*profile)
                exact = own if self._analyzer._is_exact_result(own, True) else None
            if exact is not None:
                return exact
        if isinstance(value, MemberAccess) and isinstance(value.object, Identifier):
            receiver = value.object
            bindings = self._value_bindings.declaration_bindings
            # Require the receiver's recorded lexical namespace use. A
            # missing record is not proof, and even an unresolved parameter
            # or local in the written-call environment shadows a namespace.
            if (id(receiver) in bindings and bindings[id(receiver)] is None
                    and (self._parameter_types is None
                         or receiver.name not in self._parameter_types)
                    and receiver.name not in self._udt_fields
                    and receiver.name not in self._enum_defs):
                spec = sigs.get_variable_type_spec(receiver.name, value.member)
                if spec is not None:
                    return spec
        return super()._type_spec_from_expr(value, **kwargs)

    def _visit(self, node):
        # TypeHelper's array.from fallback normally visits its arguments.
        # Here it asks for facts only, so no TA or request is registered again.
        spec = self._operand_type(node)
        if spec is not None and spec.kind == "primitive":
            return next((ptype for ptype in PineType if ptype.value == spec.name),
                        PineType.UNKNOWN)
        return PineType.UNKNOWN

    def _array_from_element_spec(self, value):
        # Array construction must not recover a coarse symbol/call result
        # after the operator query deliberately left its source unresolved.
        spec = self._operand_type(value)
        if spec is None and isinstance(value, Ternary):
            # The arms say it, also where the type of the condition is open. And
            # the operators leave a choice of two colors open.
            arms = {self._array_from_element_spec(arm) or self._type_spec_from_expr(arm)
                    for arm in (value.true_val, value.false_val)
                    if not self._selection_node_is_na(arm)}
            if len(arms) == 1 and arms <= NOT_NUMBERS:
                [spec] = arms
        return spec

    def _note_defined_element(self, call, element):
        """A question about one call is not the definition."""

    @staticmethod
    def _pine_type_to_spec(pine_type):
        if pine_type in {PineType.UNKNOWN, PineType.VOID}:
            return None
        return TypeSpec.primitive(pine_type.value)


class CallTypeQuery(OperatorTypeQuery):
    """The types in a body that is given the argument types of one call."""

    def __init__(self, analyzer, parameter_types, outer=None):
        super().__init__(analyzer, parameter_types)
        # Of each declaration, of each expression with a history mark and of
        # each written list that gives an array the definition has another type
        # for.
        self.arrays = {} if outer is None else outer.arrays
        # The declarations that give a name a text, by their id and the name.
        self.texts = {} if outer is None else outer.texts

    def _note_text(self, node, name, own):
        if own == TypeSpec.primitive("string"):
            self.texts[id(node), name] = node

    def _note_array(self, node, defined, own):
        """An array made of arguments without a type holds decimals in the
        definition, which have room for whole numbers but not for a text."""
        names = [method_receiver_type_name(spec) for spec in (defined, own)
                 if spec is not None and spec.kind == "array"]
        if (len(names) == 2 and names[0] != names[1] and names[1] is not None
                and not {"array<int>", "array<float>"}.issuperset(names)):
            self.arrays[id(node)] = own

    def follow(self, node):
        """Read a body in its order; note what each call in it hands on."""
        if isinstance(node, dict):
            node = list(node.values())
        if isinstance(node, (list, tuple)):
            for child in node:
                self.follow(child)
            return
        if not isinstance(node, ASTNode):
            return
        names = self._parameter_types
        if isinstance(node, (IfStmt, SwitchStmt)):
            if isinstance(node, IfStmt):
                self.follow(node.condition)
                bodies = [node.body, node.else_body]
            else:
                self.follow([node.expr, *(value for value, _body in node.cases)])
                bodies = [*(body for _value, body in node.cases), node.default_body]
            for body in bodies:
                type(self)(self._analyzer, dict(names), self).follow(body)
            return
        loop = isinstance(node, (ForStmt, ForInStmt, WhileStmt))
        for field in child_field_names(type(node)):
            if not (loop and field == "body"):
                self.follow(getattr(node, field))
        if loop:
            type(self)(
                self._analyzer, {**names, **self._loop_names(node)}, self,
            ).follow(node.body)
        elif isinstance(node, VarDecl):
            names[node.name] = self._declaration_spec(node)
            self._note_text(node, node.name, names[node.name])
            self._note_array(
                node, self._callable_collection_bindings.get(id(node)), names[node.name])
        elif isinstance(node, Subscript):
            past = history_annotation(node)
            if past is not None:
                self._note_array(node, past["spec"], self._value_spec(node))
        elif isinstance(node, Assignment):
            if (isinstance(node.target, Identifier)
                    and names.get(node.target.name) is None):
                names[node.target.name] = self._value_spec(node.value)
        elif isinstance(node, TupleAssign):
            specs = self._member_specs(node.value)
            for index, name in enumerate(node.names):
                names[name] = specs[index] if index < len(specs) else None
                self._note_text(node, name, names[name])
        elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and node.callee.member == "from"
                and ValueBindings.namespace_name(node.callee.object) == "array"):
            own = self._value_spec(node)
            if own is not None and own.kind == "array" and own.element in NOT_NUMBERS:
                # The past of an argument or a choice of it has no type of its
                # own where the copy is written.
                self.arrays[id(node)] = own
        else:
            self._called_spec(node)

    def reads_a_name(self, value) -> bool:
        """Whether a value reads a parameter or a local of the body."""
        return any(
            isinstance(node, Identifier) and node.name in self._parameter_types
            for node, _depth in iter_ast_nodes(value)
        )

    def _loop_names(self, node):
        if isinstance(node, ForStmt):
            return {node.var: None}
        if isinstance(node, WhileStmt):
            return {}
        iterable = self._value_spec(node.iterable)
        element = for_in_element_spec(iterable)
        if node.var:
            return {node.var: element}
        pair = (
            (iterable.key, iterable.value)
            if iterable is not None and iterable.kind == "map"
            else (TypeSpec.primitive("int"), element)
        )
        return dict(zip(node.vars or (), pair))

    def _called_spec(self, node):
        calls = self._call_types
        if isinstance(node, FuncCall) and calls.holds(node):
            return calls.value_of(node, self)
        return None

    def _operand_type(self, node):
        spec = self._called_spec(node)
        return spec if spec is not None else super()._operand_type(node)

    def _type_spec_from_expr_uncached(self, value, **kwargs):
        spec = self._called_spec(value)
        return (spec if spec is not None
                else super()._type_spec_from_expr_uncached(value, **kwargs))

    def _value_spec_uncached(self, value):
        if isinstance(value, (IfStmt, SwitchStmt)):
            return self.body_value_spec([value])
        return super()._value_spec_uncached(value)

    def _declaration_spec(self, node):
        if (node.annotations or {}).get(FLOAT_REASSIGNMENT):
            return TypeSpec.primitive("float")
        if not node.type_hint:
            return self._value_spec(node.value)
        if node.type_hint in self._enum_defs:
            return TypeSpec("enum", name=node.type_hint)
        return (self._type_spec_from_hint(node.type_hint)
                or reference_value_type(node.type_hint))

    def _member_specs(self, value):
        members = (
            self._call_types.members_of(value, self)
            if isinstance(value, FuncCall) and self._call_types.holds(value) else None
        )
        return members if members is not None else super()._member_specs(value)

    def _choice_spec(self, bodies):
        """The common type of all the arms; an arm that is missing has none."""
        result = None
        for body in bodies:
            if not body:
                continue
            spec = type(self)(
                self._analyzer, dict(self._parameter_types)
            ).body_value_spec(body)
            if spec is not None and result is not None:
                spec = join_value_types(result, spec)
            if spec is None:
                return None
            result = spec
        return result


class AnswerQuery(CallTypeQuery):
    """The same while the calls of the script are still being read. What a
    function gives to a call in the body is asked of its own lines, never of
    the type that another call has left (``_own_answer``)."""

    def _profile_of(self, node):
        return self._call_profile(node) if isinstance(node, FuncCall) else None

    def _called_spec(self, node):
        profile = self._profile_of(node)
        return self._analyzer._own_answer(*profile) if profile is not None else None

    def _type_spec_from_expr_uncached(self, value, **kwargs):
        if self._profile_of(value) is not None:
            return self._called_spec(value)
        return super()._type_spec_from_expr_uncached(value, **kwargs)

    def _member_specs(self, value):
        profile = self._profile_of(value)
        return (self._analyzer._own_answer(*profile, members=True)
                if profile is not None else OperatorTypeQuery._member_specs(self, value))

    def _choice_spec(self, bodies):
        # An arm that gives na has the type of the others.
        return super()._choice_spec([
            body for body in bodies
            if not self._selection_node_is_na(self._selection_terminal_expr(body))])


class CallTypes:
    """What the calls of a script hand to its functions, and what they give.

    A parameter without a written type has the type of its argument, call by
    call. So a body is read once for each mixture of types it is given, from
    the script's own calls inwards. ``mixtures`` holds them for each function
    in the order they are met, each with the type of the value it gives, and
    ``inside`` holds, for a function and one of its mixtures, the mixture that
    each call in the body hands on. ``live`` counts the mixtures that the
    script reaches; the others come from bodies that nothing calls. A type
    that is not known is ``None``.
    """

    def __init__(self, analyzer, infos, call_edges, bound_args):
        self._analyzer = analyzer
        self.infos = {
            name: info for name, info in infos.items() if info.node is not None
        }
        self._calls = {
            id(call): (callee, () if self.infos[callee].is_udt_method
                       else bound_args(callee, call))
            for _owner, callee, call in call_edges if callee in self.infos
        }
        self.mixtures = {name: {} for name in self.infos}
        self.inside = {(None, ()): {}}
        # For a function and one of its mixtures: ``CallTypeQuery.arrays`` and
        # ``CallTypeQuery.texts``.
        self.arrays = {}
        self.texts = {}
        self.live = {}
        self._written = {}
        self._members = {}
        self._noted = self.inside[None, ()]
        self._open = False

    def read(self, call_edges) -> None:
        """Follow the script's calls, and then the bodies that none reaches."""
        for owner, _callee, call in call_edges:
            if owner is None and self.holds(call):
                self.value_of(call)
        # Not every call of a method is known here, so a method that has one
        # is read with the types of its one body.
        for name in {key: None for _call, key in self._analyzer._method_call_bindings}:
            if name in self.infos:
                self.follow(name, self.written(name))
        self.live = {
            name: len(reached) for name, reached in self.mixtures.items() if reached
        }
        # The parameters of the others have no type. Callers come first: what
        # they hand on may be known.
        for name in reversed(self.infos):
            if not self.mixtures[name]:
                self.follow(name, tuple(
                    self._declared(name, index)
                    for index in range(len(self.infos[name].node.params))
                ))

    def holds(self, call) -> bool:
        return id(call) in self._calls

    def callee(self, call_id: int) -> str:
        return self._calls[call_id][0]

    def settled(self, spec):
        """The type that a value has in a copy; None while it is open.

        An enum is stored as a scalar, which the reading of the call knows. A
        table is no value in the C++, so it has the type of no other object.
        """
        family = self._analyzer._primitive_pine_type_from_spec(spec)
        if family != PineType.UNKNOWN:
            return TypeSpec.primitive(family.value)
        if spec == TypeSpec.primitive("int64"):
            return TypeSpec.primitive("int")
        if (spec is None or spec.kind in ("primitive", "enum")
                or spec.kind == "udt" and spec.name not in self._analyzer._udt_fields
                and spec.name not in _DRAWING_TYPE_NAMES):
            return None
        return spec

    def _declared(self, name, index):
        declared = self._analyzer._func_param_type_specs.get(name, ())
        return declared[index] if index < len(declared) else None

    def written(self, name) -> tuple:
        """The types that the one body of a function without copies has."""
        if name not in self._written:
            info = self.infos[name]
            specs, types = info.param_type_specs or (), info.param_types or ()
            self._written[name] = tuple(
                self._declared(name, index)
                or self.settled(specs[index] if index < len(specs) else None)
                or self.settled(
                    TypeSpec.primitive(types[index].value) if index < len(types) else None)
                or TypeSpec.primitive("float")
                for index in range(len(info.node.params))
            )
        return self._written[name]

    def value_of(self, call, query=None):
        """The type of what a written call gives where it stands."""
        return self.follow(self.callee(id(call)), self._handed_on(call, query))

    def members_of(self, call, query):
        """The types of the members, if the call gives a tuple."""
        self.value_of(call, query)
        return self._members.get((self.callee(id(call)), self._handed_on(call, query)))

    def _handed_on(self, call, query) -> tuple:
        types = self._noted.get(id(call))
        if types is None:
            types = self._noted[id(call)] = self._argument_types(call, query)
        return types

    def _argument_types(self, call, query) -> tuple:
        name, arguments = self._calls[id(call)]
        written = self.written(name)
        if self.infos[name].is_udt_method:
            return written
        types = self._analyzer._callable_bound_param_types_by_node.get(id(call), ())
        if query is None:
            types = self._analyzer._numbers_beside_another_kind(
                self.infos[name], arguments, types)
        specs = self._analyzer._callable_bound_param_specs_by_node.get(id(call), ())
        result = []
        for index, single in enumerate(written):
            if self._declared(name, index) is not None:
                result.append(single)
                continue
            argument = arguments[index] if index < len(arguments) else None
            read = (
                self.settled(TypeSpec.primitive(types[index].value))
                if index < len(types) else None
            )
            local = False
            if query is None:
                exact = self.settled(specs[index] if index < len(specs) else None)
                if (exact is None and read is None
                        and isinstance(argument, FuncCall) and self.holds(argument)):
                    exact = self.value_of(argument)
            else:
                # The body was read before any call gave its names a type.
                exact = (self.settled(query._value_spec(argument))
                         if argument is not None else None)
                local = argument is not None and query.reads_a_name(argument)
            if exact is not None and (local or exact.kind != "primitive"):
                result.append(exact)
            elif local and self._open:
                result.append(None)
            else:
                result.append(read or exact or single)
        return tuple(result)

    def follow(self, name, types):
        """Read the body of ``name`` for one mixture of argument types."""
        reached = self.mixtures[name]
        if types in reached:
            return reached[types]
        analyzer, node = self._analyzer, self.infos[name].node
        if analyzer._budget is not None:
            analyzer._budget.check(node.loc, Phase.ANALYZER)
            if reached:
                # Each further mixture reads the body again, and can write it again.
                analyzer._budget.expand(
                    analyzer._budget.size(node), node.loc, Phase.ANALYZER, name)
        # A function cannot call itself, so nothing asks before it is known.
        reached[types] = None
        symbols = analyzer._symbols
        before = (self._noted, self._open,
                  analyzer._current_top_level_stmt, symbols.current_scope)
        self._noted = self.inside[name, types] = {}
        self._open = None in types
        analyzer._current_top_level_stmt = node
        symbols.current_scope = analyzer._operator_definition_scopes.get(
            id(node), symbols.global_scope,
        )
        try:
            names = dict(zip(node.params, types))
            query = CallTypeQuery(analyzer, dict(names))
            self.arrays[name, types] = query.arrays
            self.texts[name, types] = query.texts
            query.follow(node.body)
            query = CallTypeQuery(analyzer, names)
            reached[types] = self.settled(query.body_value_spec(node.body))
            last = node.body[-1] if node.body else None
            last = last.expr if isinstance(last, ExprStmt) else last
            if isinstance(last, TupleLiteral):
                self._members[name, types] = tuple(
                    self.settled(query._value_spec(member)) for member in last.elements)
        finally:
            (self._noted, self._open,
             analyzer._current_top_level_stmt, symbols.current_scope) = before
        return reached[types]
