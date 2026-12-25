"""Pine ``input.*`` call helpers for the codegen.

Mixin holding the family of ``_is_input_*`` / ``_get_input_*`` /
``_input_type_to_getter`` methods. They share a small piece of state
(``self._enum_defs``) and a common dependency on the analyzer's signature
registry.

Mixin contract — host class must provide:

- ``self._enum_defs`` (``dict[str, list[str]]``).
- ``self._resolve_callee`` (``NamingHelper``).
- ``self._visit_expr`` (visitor mixin, currently on ``base.py``;
  used to render the title-arg fallback expression).
- ``self._cpp_string_escape`` (``NamingHelper``).
- ``self._refuse_unknown_function`` (``CallVisitor``).
"""

from __future__ import annotations

from functools import cached_property

from ..ast_nodes import (
    ASTNode,
    BinOp,
    BoolLiteral,
    FuncCall,
    FuncDef,
    Identifier,
    MemberAccess,
    MethodDef,
    NumberLiteral,
    StringLiteral,
    Ternary,
    UnaryOp,
    VarDecl,
)
from .. import signatures as sigs
from ..analyzer.value_bindings import ValueBindings
from ..binding_memo import BindingMemo
from ..builtin_constants import CONSTANTS
from ..diagnostic_codes import render_diagnostic
from ..input_defaults import input_param_names, plain_input_type, resolved_plain_input_default
from ..limits import joined_text
from ..pine_spelling import (
    expr_start, global_input_calls, input_binding_names, member_path, name_span,
)
from ..symbols import PineType
from .color_constants import literal_color_value
from .constant_values import ConstantResolver, input_default_contract


class InputHelper:
    """``input.*`` call analysis helpers — defaults, titles, getter dispatch."""

    # Maps the input function short-name -> the form-facing type tag emitted in
    # the input manifest (consumed by the host UI's override form). ``price``
    # is a float slider, ``time`` an int timestamp; everything string-like
    # collapses to "string". A color has its own tag and a packed integer.
    _FORM_TYPE = {
        "int": "int", "float": "float", "bool": "bool", "string": "string",
        "source": "source", "enum": "enum", "price": "float", "time": "int",
        "color": "color", "timeframe": "string", "session": "string",
        "symbol": "string", "text_area": "string",
    }

    def _is_input_call(self, node: FuncCall) -> bool:
        """True if ``node`` is an ``input(...)`` or ``input.<type>(...)`` call."""
        func_name, namespace = self._resolve_callee(node.callee)
        return self._is_input_call_by_name(func_name, namespace)

    @staticmethod
    def _is_input_call_by_name(func_name: str | None, namespace: str | None) -> bool:
        """Stateless variant: classify a ``(func_name, namespace)`` pair as input call.

        Used during prescan when only the resolved callee tuple is
        available (no FuncCall node)."""
        if func_name == "input" and namespace is None:
            return True
        if namespace == "input":
            return True
        return False

    def _get_input_default(self, node: FuncCall):
        """Pull the default-value AST node out of an ``input(...)`` / ``input.<t>(...)`` call.

        Honors keyword arguments by merging them in declaration order via
        the signatures registry; falls back to the first positional
        argument or the ``defval=`` kwarg when the registry has no entry."""
        func_name, namespace = self._resolve_callee(node.callee)
        param_names = None
        if namespace == "input" and func_name in sigs.INPUT_FUNCTIONS:
            param_names = sigs.get_param_names("input", func_name)
        elif func_name == "input" and namespace is None:
            return resolved_plain_input_default(node)
        if param_names:
            merged = list(node.args)
            for i, pname in enumerate(param_names):
                if pname in node.kwargs:
                    while len(merged) <= i:
                        merged.append(None)
                    if i >= len(merged) or merged[i] is None:
                        merged[i] = node.kwargs[pname]
            while merged and merged[-1] is None:
                merged.pop()
            if merged and merged[0] is not None:
                return self._fold_enum_input_default(node, merged[0])
            return None
        if node.args:
            return self._fold_enum_input_default(node, node.args[0])
        if "defval" in node.kwargs:
            return self._fold_enum_input_default(node, node.kwargs["defval"])
        return None

    def _fold_enum_input_default(self, node: FuncCall, default):
        """Resolve an enum defval's immutable, source-ordered initializer."""
        func_name, namespace = self._resolve_callee(node.callee)
        if namespace != "input" or func_name != "enum" or not isinstance(default, Identifier):
            return default
        return self._fold_enum_input_member(node, default)

    def _fold_enum_input_member(self, node: FuncCall, member):
        """Resolve a default or option through immutable declarations before the call."""
        if not isinstance(member, Identifier):
            return member
        declarations = {}
        for statement in self.ctx.ast.body:
            if any(candidate is node for candidate in self._walk_ast(statement)):
                break
            if isinstance(statement, VarDecl):
                declarations.setdefault(statement.name, []).append(statement)
        candidate = member
        visited = set()
        while isinstance(candidate, Identifier) and candidate.name not in visited:
            visited.add(candidate.name)
            bindings = declarations.get(candidate.name, [])
            if len(bindings) != 1:
                return member
            declaration = bindings[0]
            if (declaration.is_var or declaration.is_varip
                    or (id(declaration), declaration.name) in self._writes_by_decl):
                return member
            candidate = declaration.value
        if isinstance(candidate, MemberAccess) and isinstance(candidate.object, Identifier):
            members = self._enum_defs.get(candidate.object.name, [])
            if candidate.member in members:
                return candidate
        return member

    def _input_default_value(self, node: FuncCall) -> tuple[bool, object]:
        """``(True, value)`` when the defval is the constant a ``v = input...``
        binding records as ``v``'s known value -- a number, bool or string
        literal, a proven constant expression, or a declared enum member (its
        index) -- else ``(False, None)``. Only such an input is a stable scalar
        the TA reset can re-read."""
        default = self._get_input_default(node)
        if isinstance(default, (NumberLiteral, BoolLiteral, StringLiteral)):
            return True, default.value
        if isinstance(default, MemberAccess) and isinstance(default.object, Identifier):
            members = self._enum_defs.get(default.object.name)
            if members is not None and default.member in members:
                return True, members.index(default.member)
        resolver = getattr(self, "_constant_default_resolver", None)
        if resolver is None:
            resolver = self._constant_default_resolver = ConstantResolver(
                self.ctx.ast, getattr(self, "_budget", None))
        proof = resolver.expression(default)
        if proof is not None and proof.pine_type in (
                PineType.INT, PineType.FLOAT, PineType.BOOL, PineType.STRING):
            return True, proof.value
        return False, None

    def _input_title_node(self, node: FuncCall):
        """The title argument of an ``input(...)`` call -- positional arg #2 or
        the ``title=`` kwarg, via the signatures registry -- or None."""
        func_name, namespace = self._resolve_callee(node.callee)
        param_names = None
        if namespace == "input" and func_name in sigs.INPUT_FUNCTIONS:
            param_names = sigs.get_param_names("input", func_name)
        elif func_name == "input" and namespace is None:
            param_names = sigs.get_param_names(None, "input")
        if param_names:
            merged = list(node.args)
            for i, pname in enumerate(param_names):
                if pname in node.kwargs:
                    while len(merged) <= i:
                        merged.append(None)
                    if i >= len(merged) or merged[i] is None:
                        merged[i] = node.kwargs[pname]
            if len(merged) > 1 and merged[1] is not None:
                return merged[1]
        return None

    def _input_binding_names(self) -> dict[int, str]:
        """``id(call) -> name`` for the global-scope input calls a declaration
        names (``pine_spelling.input_binding_names``)."""
        names = getattr(self, "_input_binding_names_cache", None)
        if names is None:
            names = input_binding_names(self.ctx.ast.body)
            self._input_binding_names_cache = names
        return names

    def _get_input_title(self, node: FuncCall, var_name: str | None = None) -> str:
        """The key an ``input(...)`` call is read and listed by: its normalized
        title (``input_keys.assign_input_keys``), else its declaration name, else
        ``var_name``, else "".

        The binding name comes from the call node itself, so every getter of
        one input -- the member, the TA reset, a request.security timeframe,
        an alias's read (``b = a``) -- keys it like the manifest does, whatever
        name the caller passes. A title that is not a compile-time string
        constant is refused (``_input_title_value``)."""
        title_node = self._input_title_node(node)
        if title_node is not None:
            title = self._input_title_value(title_node)
            if title is None:
                self._refuse_input_title(title_node)
            return title
        bound = self._input_binding_names().get(id(node))
        if bound is not None:
            return bound
        from ..analyzer.callable_history_names import authored_callable_text
        return authored_callable_text(self.ctx.ast, var_name) if var_name else ""

    def _input_title_value(self, node, memo=None) -> str | None:
        """A title expression's compile-time string value, or None. TradingView
        takes ``title (const string)``: a string literal, a ``+`` of constant
        strings, or a name bound once at global scope, never reassigned and not
        ``var``, to one (``ctx.global_expr_map``)."""
        if isinstance(node, StringLiteral):
            return node.value
        if memo is None:
            memo = BindingMemo()
        if isinstance(node, BinOp) and node.op == "+":
            left = self._input_title_value(node.left, memo)
            right = self._input_title_value(node.right, memo)
            return None if left is None or right is None else joined_text(left, right)
        if isinstance(node, Identifier) and not self._known_var_is_lexically_shadowed(node.name):
            value = (getattr(self.ctx, "global_expr_map", None) or {}).get(node.name)
            if value is not None:
                return memo.read(node.name, lambda: self._input_title_value(value, memo))
        return None

    def _refuse_input_title(self, title_node) -> None:
        spelled = f"'{title_node.name}' " if isinstance(title_node, Identifier) else ""
        self._codegen_error(
            expr_start(title_node),
            f"input title {spelled}is not a constant string: TradingView declares "
            "title (const string), and PineForge keys an input override by its title.",
            hint='Use a string literal, or a name bound once at global scope to one '
                 '(T = "Length").',
        )

    def _check_input_default(self, node: FuncCall) -> None:
        """Refuse the default of an input that can change from bar to bar. The
        input is read once: every bar would have the value of the first one. A
        constant is taken, and so is what holds for the whole run. The calls of
        a function say what its parameter is, so that is taken, too.

        A variable in ``input.string()`` and its kin is judged where it is read
        (``_string_input_argument``), a color by the support check. A source
        follows the bars."""
        default = self._get_input_default(node)
        if default is None or isinstance(default, (BoolLiteral, NumberLiteral, StringLiteral)):
            return
        func_name, namespace = self._resolve_callee(node.callee)
        if namespace is None:
            if self._is_source_input(node) or self._is_color_value(default):
                return
        elif func_name not in ("int", "float", "bool", "price", "time") and (
                isinstance(default, Identifier)
                or self._input_type_to_getter(func_name, namespace) != "get_input_string"):
            return
        constants = ConstantResolver.for_program(self, self.ctx.ast)
        if (isinstance(default, MemberAccess) and member_path(default) in CONSTANTS
                or self._ta_value_is_fixed(default) or self._fixed_values.is_fixed(default, {})
                or constants.expression(default, contract="held") is not None):
            return
        for read in self._walk_ast(default):
            binding = self.ctx.written_decl_bindings.get(id(read))
            if binding is not None and isinstance(
                    self._fixed_values.nodes.get(binding[0]), (FuncDef, MethodDef)):
                return
        reads = list(self._walk_ast(default))
        called = {id(read.callee) for read in reads if isinstance(read, FuncCall)}
        for read in reads:
            if (isinstance(read, MemberAccess) and id(read) not in called
                    and ValueBindings.namespace_name(read.object) is not None):
                # A name that neither the group nor the script has doesn't change: it gets
                # the sentence that it has everywhere else.
                self._visit_expr(read)
        self._codegen_error(expr_start(default), *render_diagnostic("PF-E5117", {}))

    def _check_input_titles(self) -> None:
        """Refuse the first input call anywhere in the script whose title is not
        a compile-time string constant, before any getter keys it: its C++ text
        used to become the key (``std::string("Len")``). The same goes for a
        default that follows the bars."""
        stack: list = [self.ctx.ast]
        while stack:
            node = stack.pop()
            if isinstance(node, (list, tuple)):
                stack.extend(reversed(node))
                continue
            if isinstance(node, dict):
                stack.extend(reversed(list(node.values())))
                continue
            if not isinstance(node, ASTNode):
                continue
            if isinstance(node, FuncCall) and self._is_input_call(node):
                title_node = self._input_title_node(node)
                if title_node is not None and self._input_title_value(title_node) is None:
                    self._refuse_input_title(title_node)
                self._check_input_default(node)
            stack.extend(reversed([v for k, v in vars(node).items()
                                   if k not in ("loc", "annotations")]))

    def _check_input_keys(self) -> None:
        """Warn about inputs of the script that share an override key.

        Explicit duplicate titles already have declaration keys. Remaining
        collisions include two untitled calls in one declaration (``n =
        input.int(9) + input.int(3)``), two outside any declaration (keyed ""),
        an untitled call and a title matching its binding name, or an assigned
        suffix matching an authored title. These keep their existing defaults
        and override behavior; one warning per shared key names all its calls.
        """
        calls_by_key: dict[str, list[FuncCall]] = {}
        for node, name in self._global_input_calls_with_names():
            calls_by_key.setdefault(self._get_input_title(node, var_name=name), []).append(node)
        for key, calls in calls_by_key.items():
            if len(calls) < 2:
                continue
            spots = [f"{loc.line}:{loc.col}" for loc in (expr_start(c).loc for c in calls)]
            listed = f"{', '.join(spots[:-1])} and {spots[-1]}"
            self._codegen_warning(
                expr_start(calls[1]),
                f"input key '{key}' is shared by the inputs at {listed}: PineForge "
                "sets an input override by its title, else by the name of the "
                "declaration holding it, so one override sets all of them.",
                hint="Give each input its own title to override them apart.",
            )

    def _input_spelling_title(self, node: FuncCall) -> str | None:
        """The key an untitled call's re-spelling must carry as ``title=``:
        its binding name. A spelled call is re-parsed into a new node, which
        no declaration names."""
        if self._input_title_node(node) is not None:
            return None
        return self._input_binding_names().get(id(node))

    # Native price series accepted as an input.source defval. The analyzer
    # hard-rejects anything else (see support_checker), so a defval reaching
    # codegen is one of these or a user-series identifier.
    _NATIVE_SOURCE_SERIES = frozenset(
        {"open", "high", "low", "close", "volume",
         "hl2", "hlc3", "ohlc4", "hlcc4"}
    )

    @staticmethod
    def _input_type_to_getter(func_name: str | None, namespace: str | None) -> str:
        """Map an ``input.<type>`` call to its C++ runtime getter name.

        ``input.float`` / ``input.price`` collapse to ``get_input_double``;
        ``input.int`` / ``input.enum`` map to ``get_input_int`` (C++ int32;
        ``_input_getter_for_call`` reads a larger setting in 64 bits);
        ``input.color`` maps to ``get_input_int64`` (a packed ARGB color
        ``0xAARRGGBB`` overflows signed int32); ``input.time`` maps to
        ``get_input_int64`` because Pine v6 ``input.time`` returns a series
        int Unix timestamp in MILLISECONDS, which overflows int32 for any
        modern date. ``input.source`` is rendered separately by
        ``_render_input_value`` (it returns a Series<double>&, not a scalar)
        and never routes through this table; it also refuses a name that
        ``input`` doesn't have. A bare ``input(...)`` without a proven type
        defaults to double."""
        if func_name in ("int",):
            return "get_input_int"
        if func_name in ("float", "source", "price"):
            return "get_input_double"
        if func_name in ("bool",):
            return "get_input_bool"
        if func_name in ("string", "timeframe", "session", "symbol", "text_area"):
            return "get_input_string"
        if func_name == "color":
            return "get_input_int64"
        if func_name == "time":
            return "get_input_int64"
        if func_name == "enum":
            return "get_input_int"
        return "get_input_double"

    def _is_source_input(self, node: FuncCall) -> bool:
        """True if an ``input.*`` call yields a *live per-bar source series*.

        Covers both ``input.source(<native series>)`` and a bare
        ``input(<native series>)`` — in Pine v6 ``input(close)`` is the
        source-input overload and behaves like ``input.source(close)``,
        returning a series that tracks ``close`` every bar (not a constant
        frozen at the first bar). The defval is restricted to the native
        OHLCV series the engine can resolve at runtime (the same set
        ``input.source`` is restricted to); a bare ``input(14)`` /
        ``input(\"x\")`` / ``input(true)`` stays a frozen scalar."""
        func_name, namespace = self._resolve_callee(node.callee)
        if namespace == "input" and func_name == "source":
            return True
        if func_name == "input" and namespace is None:
            default = self._get_input_default(node)
            if (isinstance(default, Identifier)
                    and default.name in self._NATIVE_SOURCE_SERIES):
                return True
        return False

    def _source_base_series(self, node: FuncCall) -> str:
        """The engine's base series (``_src_close_`` …) of the source input
        ``node``. A default that is no price of the chart has none: it is
        refused here as in the support check."""
        default = self._get_input_default(node)
        name = default.name if isinstance(default, Identifier) else None
        if name not in self._NATIVE_SOURCE_SERIES:
            self._codegen_error(name_span(node), *render_diagnostic("PF-E1008", {}))
        return f"_src_{name}_"

    def _render_input_value(self, node: FuncCall, func_name: str | None,
                            namespace: str | None, title: str) -> str:
        """Render the C++ value expression for an ``input.*`` call site.

        ``input.source`` resolves to ``get_input_source("title", _src_<field>_)[0]``
        — the engine returns the (optionally operator-overridden) native
        series and we read its current value; a subscripted source var is
        already tracked as a series var by the analyzer so ``src[1]`` lowers
        to a Series subscript. Every other input type routes through the
        scalar getter table. A bare ``input(<native series>)`` is the Pine
        source-input overload and is rendered identically to
        ``input.source``."""
        if (func_name not in sigs.INPUT_FUNCTIONS
                and ValueBindings.call_namespace(node) == "input"):
            self._refuse_unknown_function(node)
        if self._is_source_input(node):
            base = self._source_base_series(node)
            return f'get_input_source({self._input_key_literal(title)}, {base})[0]'
        default_cpp, _ = self._input_default_expression(node)
        getter = self._input_getter_for_call(node, func_name, namespace)
        default_cpp = self._coerce_string_input_default(
            getter, self._get_input_default(node), default_cpp)
        return f'{getter}({self._input_key_literal(title)}, {default_cpp})'

    @cached_property
    def _global_values(self) -> dict[int, VarDecl]:
        """The script's own declarations by the ids of their values."""
        return {id(stmt.value): stmt for stmt in self.ctx.ast.body if isinstance(stmt, VarDecl)}

    def _is_read_ahead(self, stmt) -> bool:
        """Whether ``stmt`` declares an input that is read once, ahead of the
        script's lines (``_inputs_initialized_``)."""
        return (isinstance(stmt, VarDecl) and isinstance(stmt.value, FuncCall)
                and self._is_input_call(stmt.value)
                and stmt.name in self._global_member_vars
                and not self._decl_binding_is_series(id(stmt), stmt.name)
                and not self._is_source_input(stmt.value)
                and stmt.name not in self._array_vars
                and stmt.name not in getattr(self, "_matrix_specs", {})
                and stmt.name not in getattr(self, "_map_vars", {})
                and not stmt.is_var
                and not stmt.is_varip
                and stmt.name not in self._global_mutable_infos)

    def _value_ahead(self, value) -> str:
        """The C++ of ``value``, the default of an input that is read ahead of
        the script's lines. A variable has no value there yet, unless it is such
        an input too. What its line gives it stands for it: the same on every
        bar, or the default is refused (``_check_input_default``)."""
        constants = ConstantResolver.for_program(self, self.ctx.ast)
        given: dict[str, str] = {}
        for read in self._walk_ast(value):
            if not isinstance(read, Identifier) or read.name in given:
                continue
            binding = constants.index.refs.get(id(read))
            declaration = constants.index.decls.get(binding)
            if (not isinstance(declaration, VarDecl) or self._is_read_ahead(declaration)
                    or self._inline_scalar_value(read) is not None):
                continue
            line = constants.given(read)
            source = line.value if line is not None else self._final_values.get(
                (id(declaration), declaration.name))
            if source is not None:
                given[read.name] = f"({self._value_ahead(source)})"
        saved = self._pending_decl_outer_alias
        self._pending_decl_outer_alias = {**saved, **given}
        try:
            return self._visit_expr(value)
        finally:
            self._pending_decl_outer_alias = saved

    def _input_default_expression(self, node: FuncCall) -> tuple[str, int | None]:
        """The getter's C++ default and its proven packed color value.

        Both getter emission and the settings descriptor use this path; the
        manifest reads the descriptor's value rather than evaluating a second
        copy of the default. Unfoldable colors retain their previous metadata.
        """
        default = self._get_input_default(node)
        func_name, namespace = self._resolve_callee(node.callee)
        family = self._input_scalar_family(node, func_name, namespace)
        getter = self._input_getter_for_call(node, func_name, namespace)
        string_input = namespace == "input" and getter == "get_input_string"
        if string_input:
            default = self._string_input_argument(default)
        contract = input_default_contract(node)
        if (contract is not None and contract.pine_type == PineType.COLOR
                and isinstance(default, (Identifier, FuncCall, Ternary))):
            resolver = getattr(self, "_constant_default_resolver", None)
            if resolver is None:
                resolver = self._constant_default_resolver = ConstantResolver(
                    self.ctx.ast, getattr(self, "_budget", None))
            proof = resolver.input_default(node)
            if proof is not None:
                return f"0x{proof.value:08X}LL", proof.value
        if default is None:
            cpp = "0"
        elif self._is_read_ahead(self._global_values.get(id(node))):
            cpp = self._value_ahead(default)
        else:
            cpp = self._visit_expr(default)
        target = self._GETTER_CPP_TYPE.get(getter)
        if target in ("int", "int64_t") and self._emitted_value_is_double(default):
            cpp = self._coerce_int_slot(cpp, default, target, value_is_double=True)
        if getter == "get_input_string":
            # An input's default stays a C string, cut at its first NUL as the
            # settings receipt documents; the manifest equals both.
            cpp = self._unsized_std_string(cpp)
        color = None
        if family == "color":
            binding_check = ValueBindings.has_value_binding if namespace is None else None
            color = literal_color_value(default, is_bound=binding_check)
        return cpp, color

    def _string_input_argument(self, expr, *, refuse_unproven: bool = True):
        """The constant text of an input, worked out however it is written.
        A variable without one is refused here, every other default that can
        change from bar to bar by ``_check_input_default``."""
        if expr is None or isinstance(expr, (StringLiteral, MemberAccess)):
            return expr
        variable = isinstance(expr, Identifier)
        if variable and self._visit_expr(expr).strip().startswith(("std::string(", '"')):
            return expr
        resolver = getattr(self, "_constant_default_resolver", None)
        if resolver is None:
            resolver = self._constant_default_resolver = ConstantResolver(
                self.ctx.ast, getattr(self, "_budget", None))
        text = resolver.held_text(expr)
        if text is not None:
            return StringLiteral(value=text, loc=expr.loc)
        if not (variable and refuse_unproven):
            return expr
        self._codegen_error(
            expr,
            "The default of a string input is a variable that PineForge "
            "cannot resolve to one constant string when it reads the input.",
            hint="Declare the variable once with a string literal and never assign to it, "
                 "or write the literal in the call.",
        )

    def _input_scalar_family(self, node: FuncCall, func_name: str | None,
                             namespace: str | None) -> str | None:
        """Typed input spelling or the proven static overload of bare input."""
        if namespace == "input":
            return func_name
        if namespace is None and func_name == "input":
            kind = plain_input_type(
                self._get_input_default(node), is_bound=ValueBindings.has_value_binding)
            return kind.value if kind is not None else None
        return None

    _GETTER_CPP_TYPE = {
        "get_input_bool": "bool", "get_input_int": "int", "get_input_int64": "int64_t",
        "get_input_string": "std::string", "get_input_double": "double",
    }

    def _input_getter_for_call(self, node: FuncCall, func_name: str | None,
                               namespace: str | None) -> str:
        """Use the same getter for explicit and proven generic scalar types.
        A whole number that 32 bits may not hold is read in 64."""
        family = self._input_scalar_family(node, func_name, namespace)
        if family == "int" and not self._fits_int32(
                self._int_range_of_input(node, func_name, namespace)):
            return "get_input_int64"
        return self._input_type_to_getter(family, namespace)

    def _generic_input_cpp_type(self, node: FuncCall) -> str:
        """The C++ storage of a generic ``input(...)`` value: its getter's
        type (``_input_getter_for_call``), a source input's double."""
        if self._is_source_input(node):
            return "double"
        return self._GETTER_CPP_TYPE[self._input_getter_for_call(node, "input", None)]

    def _input_key_literal(self, title: str) -> str:
        """An assigned key (or option value) as a C++ string literal.

        Key assignment happens once before lowering, never during escaping.
        A key is arbitrary Pine string text; pasted verbatim, a quote in it
        ends the literal early and a backslash escapes the next character, so
        the TU no longer compiles."""
        return f'"{self._cpp_string_escape(title)}"'

    def _coerce_string_input_default(self, getter: str, default, default_cpp: str) -> str:
        """String getters take a ``std::string`` default. A missing one, or one
        of another type, would pass a null char* and crash ``strlen`` inside the
        getter, so it becomes the empty text."""
        if getter == "get_input_string" and (
                default is None or self._infer_type(default) != "std::string"):
            return 'std::string("")'
        return default_cpp

    # ------------------------------------------------------------------
    # Input manifest extraction (host UI override-form source of truth)
    # ------------------------------------------------------------------

    def _literal_or_none(self, node, *, signed: bool = False):
        """Return a JSON scalar for a *const* literal AST node, else None.

        ``None`` signals non-const (an identifier, computed expression, …) so
        callers can omit a bound/option that references a runtime value.
        Enum member refs (``Dir.Up``) collapse to the ``"Dir.Up"`` string tag.
        """
        if isinstance(node, StringLiteral):
            return node.value
        # BoolLiteral must be checked before NumberLiteral: a Pine ``true`` is a
        # BoolLiteral (not a NumberLiteral), but guarding the order keeps intent
        # explicit and future-proof against bool/int node overlap.
        if isinstance(node, BoolLiteral):
            return node.value
        if isinstance(node, NumberLiteral):
            return node.value
        if signed and isinstance(node, UnaryOp) and node.op in ("+", "-"):
            value = self._literal_or_none(node.operand, signed=True)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return value if node.op == "+" else -value
        # enum member ref like ``Dir.Up`` -> "Dir.Up" (string tag)
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            return f"{node.object.name}.{node.member}"
        return None

    def _merged_args(self, node: FuncCall, func_name, namespace):
        """Merge positional args + kwargs into signature-positional order.

        Returns ``(param_names | None, merged_list)``. Mirrors the merge logic
        in :meth:`_get_input_title` / :meth:`_get_input_default` so manifest
        extraction reads bounds/options off the same positions codegen does.
        """
        if namespace == "input" and func_name in sigs.INPUT_FUNCTIONS:
            names = input_param_names(node, func_name)
        elif func_name == "input" and namespace is None:
            names = input_param_names(node, None)
        else:
            names = None
        merged = list(node.args)
        if names:
            for i, pname in enumerate(names):
                if pname in node.kwargs:
                    while len(merged) <= i:
                        merged.append(None)
                    if merged[i] is None:
                        merged[i] = node.kwargs[pname]
        return names, merged

    def extract_input_manifest(self) -> list[dict]:
        """Walk the script's global-scope ``input.*()`` calls into an InputDef
        list, one entry per call site in source order: a top-level
        ``var = input.*(...)`` declaration and an inline call inside an
        expression (``ta.ema(close, input.int(9, "Fast"))``) alike.

        Each entry: ``{title, type, default, supported[, min, max, step,
        options]}``. ``supported``, a string input's default and options, a
        source input's default and choices, an enum's choices and a typed
        numeric input's literal default, bounds and options are the values
        of the checked-settings receipt (the descriptor ``generate()``
        builds with it). A color has ``type: "color"`` and publishes the
        getter's literal-foldable unsigned ARGB default. The optional keys are
        emitted only when the corresponding signature argument is a const
        literal; a bound/option referencing a non-literal is omitted (never
        crashes). ``title`` is
        the key the emitted C++ reads the input by: the assigned title key, else
        the name of the declaration holding the call
        (``pine_spelling.input_binding_names``), else "".
        """
        return [self._input_manifest_entry(node, name)
                for node, name in self._global_input_calls_with_names()]

    def _global_input_calls_with_names(self) -> list[tuple[FuncCall, str | None]]:
        """Every global-scope input call in source order, with the name of the
        declaration holding it (None outside a declaration)."""
        out = []
        for stmt in self.ctx.ast.body:
            for node in global_input_calls(stmt):
                out.append((node, stmt.name if isinstance(stmt, VarDecl) else None))
        return out

    def _input_manifest_entry(self, node: FuncCall, var_name: str | None) -> dict:
        func_name, namespace = self._resolve_callee(node.callee)
        names, merged = self._merged_args(node, func_name, namespace)
        title = self._get_input_title(node, var_name=var_name)
        default_node = self._get_input_default(node)
        default_val = (
            self._literal_or_none(default_node, signed=True)
            if default_node is not None
            else None
        )
        family = self._input_scalar_family(node, func_name, namespace)
        if family is not None:
            form_type = self._FORM_TYPE.get(family, "string")
        else:
            # Keep historical manifest values for defaults without a proven
            # scalar overload (including signed numbers and native sources).
            form_type = {bool: "bool", int: "int", float: "float"}.get(
                type(default_val), "string")
        if family == "color" and namespace is None:
            # The checked-settings descriptor supplies the packed value.
            default_val = None
        entry: dict = {
            "title": title,
            "type": form_type,
            "default": default_val,
        }
        if namespace == "input" and func_name == "symbol":
            # A symbol string, which the type does not tell from a string's:
            # the requests of another symbol key their feeds on its value.
            entry["kind"] = "symbol"
        # Pull min/max/step/options by signature param name; emit only
        # const literals so the override form never references a runtime
        # value it can't reproduce.
        if names:
            idx = {n: i for i, n in enumerate(names)}
            for key, pname in (("min", "minval"), ("max", "maxval"), ("step", "step")):
                i = idx.get(pname)
                if i is not None and i < len(merged) and merged[i] is not None:
                    v = self._literal_or_none(merged[i])
                    # bool is an int subclass — exclude it from numeric bounds
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        entry[key] = v
            # Numeric options come only from the descriptor. A member can
            # spell an enum tag here, but e.g. math.pi is not a string option.
            numeric = namespace == "input" and func_name in ("int", "float")
            oi = None if numeric else idx.get("options")
            if oi is not None and oi < len(merged) and merged[oi] is not None:
                opts_node = merged[oi]
                elems = getattr(opts_node, "elements", None)
                if elems is not None:
                    if namespace == "input" and func_name == "enum":
                        elems = [self._fold_enum_input_member(node, e) for e in elems]
                    vals = [self._literal_or_none(e) for e in elems]
                    # any non-const element -> omit the whole options list
                    if vals and all(isinstance(v, str) for v in vals):
                        entry["options"] = vals
        descriptors = getattr(self, "_input_settings_metadata", None)
        if descriptors is None:
            raise RuntimeError("the input manifest reads the settings descriptors "
                               "generate() builds: call generate() first")
        entry.update(descriptors[id(node)])
        return entry
