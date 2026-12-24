"""Requests PineForge has no data for, and the reads of requests lowered
onto data a run is given.

``request.security`` on another symbol and ``request.financial`` /
``earnings`` / ``dividends`` / ``splits`` / ``footprint`` read data the
engine does not load itself: a probe's requests manifest pins it
(``PINEFORGE_REQUESTS_ROOT``). A request of another symbol the support checker
lowers onto that symbol's pinned feed (``FEED_LOWERING``), and a fundamentals
request lowered onto the series recorded under its key (``RECORDED_LOWERING``,
``recorded_key``), stay; their reads are marked like a deferred refusal's
below, and stop the run only when the run began with no data for them. Where a
symbol can be the chart's or another one and no other symbol's bars can serve
the request, it stays for the chart's alone (``CHART_LOWERING``,
``DRAWN_LOWERING``). A request of the chart's own symbol in a currency needs
the run's rates the same way (``CURRENCY_LOWERING``).
``TradeSlice`` follows such a request's value forward
through the script: when it reaches display and alert sinks only -- the
backward slice of every trade sink holds no part of it -- the request is
lowered to ``na`` with a warning (``lower_no_data_requests``). Every other one
is a deferred refusal: it lowers to a value whose first READ stops the run
with an error naming the request, since no data is pinned for it. Binding it
is no read: ``e = request.earnings(...)`` stops the run only where ``e`` is
read, so a script reading it only in a branch it never takes runs. The
requests that ask for a symbol of their own (``ABSENT_REQUEST_FUNCS``) and the
ids of another type of chart (``ticker.renko``) are lowered the same way.

The slice is conservative. Trade sinks are the order calls (``strategy.*``
that places, closes or cancels, ``strategy.risk.*``) and ``runtime.error``. A
value the request taints, and every statement under a condition it taints,
may reach operators, built-in results, user functions, drawings and alerts.
A write to a named collection carries the value to its readers. Like a
``var`` binding this includes reads on later bars. An index or length can
stop the run even when the result is only drawn. Those uses, writes we
cannot follow, and changes to loop control keep the refusal. So do a table's
creation, deletion and movement where the script sees them: through its
handle or the list of tables they can reach an order.
"""

from __future__ import annotations

import copy
import json
from functools import cached_property

from .analyzer.tables import TA_TUPLE_ELEMENT_COUNTS
from .analyzer.types import OperatorTypeQuery
from .analyzer.value_bindings import ValueBindings
from .ast_nodes import (
    ASTNode, Assignment, BinOp, BoolLiteral, BreakStmt, ContinueStmt,
    ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt,
    MemberAccess, MethodDef, NaLiteral, NumberLiteral, Program, StringLiteral, Subscript,
    SwitchStmt, Ternary, TupleAssign, TupleLiteral, TypeDecl, VarDecl, WhileStmt,
)
from .builtin_constants import constant_value
from .drawing_all import TABLE_CHANGES, observed_table_types
from .errors import CompileError, Phase
from .parser import short_circuits
from .security_contexts import (
    OPENED_ANNOTATION, SPARE_ANNOTATION, ScriptIndex, context_key, copied_function,
    replace_nodes, taken_names,
)
from .signatures import UNSERVED_REQUESTS, get_intrinsic, resolve_overload
from .symbols import TypeSpec
from .written_types import WrittenTypes, compact_type


LOWERING_ANNOTATION = "pf_request_lowering"
# The lowering of a request whose symbol is not the chart's on every path. It
# reads the feed a requests manifest pins for the symbol the run gives it
# (``request.security``; the engine's instrument feeds), or the chart's bars
# for the chart's own symbol.
FEED_LOWERING = "feed"
# The lowerings of a request whose symbol can be the chart's or another one,
# and that no other symbol's bars can serve. The chart's symbol reads the
# chart. Another one stops the run where the value is read (``CHART_LOWERING``),
# or gives na where the value is only drawn (``DRAWN_LOWERING``).
CHART_LOWERING = "chart"
DRAWN_LOWERING = "drawn"
# What a request with one of these reads depends on the symbol the run gives.
SYMBOL_LOWERINGS = frozenset({FEED_LOWERING, CHART_LOWERING, DRAWN_LOWERING})
# The lowering of ``request.earnings`` / ``dividends`` / ``splits`` /
# ``financial``: the series TradingView returned per chart bar, recorded under
# its key (``recorded_key``) by the requests manifest.
RECORDED_LOWERING = "recorded"
# The lowering of a request of the chart's own symbol in a currency whose value
# can reach a trade: a bar has no price in it where the run has no rate.
CURRENCY_LOWERING = "currency"
# Lowerings whose data is looked up at run time: the request stays, and its
# reads stop the run only where the data is missing.
DATA_LOWERINGS = frozenset({FEED_LOWERING, CHART_LOWERING, RECORDED_LOWERING, CURRENCY_LOWERING})
# On a recorded request once lowered: its key's parts but the symbol, which
# stays the call's only argument (``lower_no_data_requests``).
RECORDED_KEY_ANNOTATION = "pf_recorded_key"
# The field each recorded function reads where the script names none; the
# financial periods. The keys of the requests manifest are spelled with them
# (``recorded_key``).
RECORDED_DEFAULT_FIELDS = {
    "earnings": "actual", "dividends": "gross", "splits": "denominator",
}
FINANCIAL_PERIODS = ("FQ", "FY", "FH", "TTM")
# Each recorded function's parameters, in order.
_RECORDED_PARAMS = {
    "earnings": ("ticker", "field", "gaps", "lookahead", "ignore_invalid_symbol", "currency"),
    "dividends": ("ticker", "field", "gaps", "lookahead", "ignore_invalid_symbol", "currency"),
    "splits": ("ticker", "field", "gaps", "lookahead", "ignore_invalid_symbol", "currency"),
    "financial": ("symbol", "financial_id", "period", "gaps", "ignore_invalid_symbol",
                  "currency"),
}
# On a node whose evaluation stops the run: the message it stops with, or,
# for a request lowered onto pinned data, ``{"message": ..., "ref":
# RequestRef}``: the run stops there only when no data is installed for the
# request that carries the same ref (``REQUEST_REF_ANNOTATION``), or when a
# requested bar has no price in the currency the request asks for.
UNPINNED_ANNOTATION = "pf_request_unpinned"
CAPABILITY_UNPINNED_ANNOTATION = "pf_capability_unpinned_requests"


def _record_unpinned_capability(program, request):
    notes = program.annotations = dict(program.annotations or {})
    sites = notes.setdefault(CAPABILITY_UNPINNED_ANNOTATION, [])
    sites.append({
        "function": f"request.{request.callee.member}",
        "symbol_node": request.args[0] if request.args else request.kwargs.get("symbol"),
        "tf_node": request.args[1] if len(request.args) > 1 else request.kwargs.get("timeframe"),
        "lookahead_node": request.kwargs.get("lookahead"),
        "gaps_node": request.kwargs.get("gaps"),
    })
REQUEST_REF_ANNOTATION = "pf_request_ref"
# On a request that reads a feed and whose symbol can also be the chart's.
CHART_FALLBACK_ANNOTATION = "pf_request_chart_fallback"
# On a ``request.footprint`` that is the whole expression of a request of
# another symbol reading its feed: the feed column its delta is read from.
FOOTPRINT_COLUMN_ANNOTATION = "pf_footprint_column"


class RequestRef:
    """Names a request lowered onto pinned data from the reads marked for
    it. A plain object, not a node, so no AST walk follows it. A helper copy
    (``security_contexts``) copies it once for the request and its reads. A
    read that is copied without its request has a ref that no request carries:
    ``behind`` leads to it, first through what was copied along with the read,
    then through the read that was copied."""

    def __init__(self) -> None:
        self.behind: list[RequestRef] = []

    def __deepcopy__(self, memo: dict) -> RequestRef:
        copied = memo[id(self)] = RequestRef()
        copied.behind = [*copy.deepcopy(self.behind, memo), self]
        return copied


# request.* calls whose data PineForge never has.
NO_DATA_REQUEST_FUNCS = frozenset({"financial", "earnings", "dividends", "splits", "footprint"})
# Pine's other request.* calls. Each asks for a symbol of its own, and a
# requests manifest records none of them.
ABSENT_REQUEST_FUNCS = frozenset({"economic", "quandl", "seed"})
# The calls that take a ticker id their lowering never reads (``unread_id``).
_ID_READERS = frozenset({
    ("request", "security"), ("request", "security_lower_tf"), ("ticker", "inherit"),
})


def _call_name(node: FuncCall) -> tuple[str | None, str | None]:
    """Written call path for request keys and messages."""
    callee = node.callee
    if isinstance(callee, Identifier):
        return None, callee.name
    if isinstance(callee, MemberAccess):
        parts = []
        obj = callee.object
        while isinstance(obj, MemberAccess):
            parts.append(obj.member)
            obj = obj.object
        if isinstance(obj, Identifier):
            parts.append(obj.name)
            return ".".join(reversed(parts)), callee.member
    return None, None


def _resolved_call(call: FuncCall, refs=()):
    """Namespace, function and value receiver, before typed method dispatch.

    Support checking has ScriptIndex references; later lowerings also have
    the authored ValueBindings. A method is neither a namespace function nor
    a bare function of the same name.
    """
    from .analyzer.base import _BUILTIN_NAMESPACE_NAMES

    callee = call.callee
    if isinstance(callee, MemberAccess):
        root = callee.object
        while isinstance(root, MemberAccess):
            root = root.object
        if id(root) in refs or ValueBindings.namespace_name(root) not in _BUILTIN_NAMESPACE_NAMES:
            return None, None, callee.object
    ns, name = _call_name(call)
    return ns, name, None


def recorded_key(request: FuncCall) -> tuple[dict | None, str | None]:
    """``(parts, None)`` of a recorded request's key but its symbol --
    ``{"fn", "symbol", "field", "period", "gaps", "lookahead"}``, the symbol
    the argument node -- or ``(None, why)`` for a spelling no key names: a
    field constant of another namespace or none, a financial id or period
    that is not a literal of the grammar, a ``gaps``/``lookahead`` that is
    not a ``barmerge`` constant, a ``currency`` (the tape records no
    conversion)."""
    ns, fn = _call_name(request)
    if ns != "request" or fn not in _RECORDED_PARAMS:
        return None, "it is no recorded request"
    params = _RECORDED_PARAMS[fn]
    if len(request.args) > len(params):
        return None, "it has more arguments than the request takes"
    args = dict(zip(params, request.args))
    for name, value in request.kwargs.items():
        if name not in params or name in args:
            return None, f"its argument {name} is not one the key names"
        args[name] = value
    if "currency" in args:
        return None, "it converts to a currency, which no recorded key names"
    symbol = args.get(params[0])
    if symbol is None:
        return None, "it names no symbol"

    def flag(name: str, kind: str) -> str | None:
        value = args.get(name)
        if value is None:
            return "off"
        if (isinstance(value, MemberAccess) and isinstance(value.object, Identifier)
                and value.object.name == "barmerge"
                and value.member in (f"{kind}_on", f"{kind}_off")):
            return value.member.rsplit("_", 1)[1]
        return None

    gaps = flag("gaps", "gaps")
    lookahead = flag("lookahead", "lookahead") if fn != "financial" else "off"
    if gaps is None or lookahead is None:
        return None, "its gaps and lookahead are barmerge constants"
    if fn == "financial":
        fid, period = args.get("financial_id"), args.get("period")
        if not (isinstance(fid, StringLiteral) and fid.value[:1].isalpha()
                and fid.value.replace("_", "").isalnum() and fid.value == fid.value.upper()):
            return None, "its financial_id is a literal TradingView financial id"
        if not (isinstance(period, StringLiteral) and period.value in FINANCIAL_PERIODS):
            return None, f"its period is one of the literals {', '.join(FINANCIAL_PERIODS)}"
        field_text, period_text = fid.value, period.value
    else:
        value = args.get("field")
        if value is None:
            field_text = RECORDED_DEFAULT_FIELDS[fn]
        elif (isinstance(value, MemberAccess) and isinstance(value.object, Identifier)
                and value.object.name == fn
                and constant_value(fn, value.member) is not None):
            field_text = value.member
        else:
            return None, f"its field is one of the {fn}.* constants"
        period_text = "-"
    return {"fn": fn, "symbol": symbol, "field": field_text, "period": period_text,
            "gaps": gaps, "lookahead": lookahead}, None


def security_request_key(function: str, entry: dict, expression, gaps, lookahead, ignore_invalid,
                         *, identifier_binding_nodes: dict[int, ASTNode | None]) -> str:
    """Identity of a currency request, separate from the raw instrument feed key."""
    parts = {"fn": f"request.{function}", "symbol": entry["symbol"],
             "timeframe": entry["timeframe"], "expression": context_key(expression),
             "currency": entry["currency"]}
    for name, node in (("gaps", gaps), ("lookahead", lookahead),
                       ("ignore_invalid_symbol", ignore_invalid)):
        # Omission and an explicit default bind alike. An input remains its
        # own expression, even if another input has the same default value.
        # Namespace members can bypass the receiver's type visit; lexical
        # binding still distinguishes a parameter from the builtin there.
        if node is None or isinstance(node, BoolLiteral) or (
                isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
                and node.object.name == "barmerge"
                and node.member in (f"{name}_on", f"{name}_off")
                and identifier_binding_nodes.get(id(node.object)) is None
                and not ValueBindings.has_value_binding(node.object)):
            parts[name] = entry[name]
        else:
            parts[name] = context_key(node)
    return json.dumps(parts, sort_keys=True, separators=(",", ":"))


def footprint_column(request) -> str | None:
    """``fp_delta_<ticks>_<va>``: the feed column a ``request.footprint``
    call with literal ticks per row and value-area percent reads its delta
    from (the requests manifest's column names), else None."""
    if not (isinstance(request, FuncCall) and _call_name(request) == ("request", "footprint")):
        return None
    ticks = request.args[0] if request.args else request.kwargs.get("ticks_per_row")
    va = (request.args[1] if len(request.args) > 1 else request.kwargs.get("va_percent",
                                                                            NumberLiteral(value=70)))
    values = []
    for arg in (ticks, va):
        if not (isinstance(arg, NumberLiteral) and float(arg.value).is_integer()
                and int(arg.value) > 0):
            return None
        values.append(int(arg.value))
    return f"fp_delta_{values[0]}_{values[1]}"


def _footprint_payload(request) -> FuncCall | None:
    """The ``request.footprint`` call that is ``request``'s whole
    expression (``request.security(sym, tf, request.footprint(100, 70))``)."""
    if isinstance(request, FuncCall) and _call_name(request) == ("request", "security"):
        payload = request.args[2] if len(request.args) > 2 else request.kwargs.get("expression")
        if isinstance(payload, FuncCall) and _call_name(payload) == ("request", "footprint"):
            return payload
    return None


class FootprintValues:
    """The script's footprint values, as ``ScriptIndex`` bindings:
    declarations and parameters of helpers and methods typed ``footprint``,
    declarations holding a ``request.footprint`` (inside a
    ``request.security`` or not) or a helper's call returning one, and the
    parameters a helper's or a method's calls pass one to. PineForge reads a
    footprint's ``delta()`` only, so a footprint value is its delta."""

    def __init__(self, index: ScriptIndex) -> None:
        self.index = index
        # Beside a ``delta`` method of the script's own, ``x.delta()`` in a
        # method can be that method: no method's parameters are followed then.
        self.methods = [stmt for stmt in index.program.body if isinstance(stmt, MethodDef)]
        if any(method.name == "delta" for method in self.methods):
            self.methods = []
        # ``fp.f()`` of a method written for footprints is no footprint member.
        self.own_members = {method.name for method in self.methods
                            if method.type_name.strip() == "footprint"}
        callables = [*index.funcs.items(), *((method.name, method) for method in self.methods)]
        self.bindings: set[tuple] = {
            ("param", name, param) for name, fdef in callables
            for param, hint in zip(fdef.params, _param_type_hints(fdef))
            if str(hint or "").strip() == "footprint"}
        passed = list(self._method_arguments())
        self.returns: set[str] = set()  # helpers returning a footprint
        decls = [(binding, decl) for binding, decl in index.decls.items()
                 if isinstance(decl, VarDecl)]
        changed = True
        while changed:
            changed = False
            for binding, decl in decls:
                if binding not in self.bindings and (
                        str(decl.type_hint or "").strip() == "footprint"
                        or self.holds(decl.value)):
                    self.bindings.add(binding)
                    changed = True
            for name, fdef in index.funcs.items():
                last = fdef.body[-1] if fdef.body else None
                if (name not in self.returns and isinstance(last, ExprStmt)
                        and self.holds(last.expr)):
                    self.returns.add(name)
                    changed = True
                for param in fdef.params:
                    if ("param", name, param) not in self.bindings and any(
                            self.holds(index.param_arg(name, call, param))
                            for call in index.calls.get(name, ())):
                        self.bindings.add(("param", name, param))
                        changed = True
            for binding, arg in passed:
                if binding not in self.bindings and self.holds(arg):
                    self.bindings.add(binding)
                    changed = True

    def _method_arguments(self):
        """``(parameter, argument)`` of every call that can be of a method:
        the index lists functions only, so a method's calls go by its name."""
        methods: dict[str, list[MethodDef]] = {}
        for method in self.methods:
            methods.setdefault(method.name, []).append(method)
        if not methods:
            return
        for call in _nodes(self.index.program):
            if not isinstance(call, FuncCall):
                continue
            callee = call.callee
            # ``x.f(a)`` hands ``x`` to the first parameter, ``f(x, a)`` too.
            receiver = [callee.object] if isinstance(callee, MemberAccess) else []
            name = getattr(callee, "member", getattr(callee, "name", None))
            for method in methods.get(name, ()):
                given = [*zip(method.params, [*receiver, *call.args]), *call.kwargs.items()]
                for param, arg in given:
                    if param in method.params:
                        yield ("param", name, param), arg

    @staticmethod
    def is_request(expr) -> bool:
        return (isinstance(expr, FuncCall) and _call_name(expr) == ("request", "footprint")
                or _footprint_payload(expr) is not None)

    def holds(self, expr) -> bool:
        """``expr`` is a footprint value."""
        if isinstance(expr, Identifier):
            return self.index.refs.get(id(expr)) in self.bindings
        if (isinstance(expr, FuncCall) and id(expr) in self.index.call_ids
                and expr.callee.name in self.returns):
            return True
        return self.is_request(expr)

    def member(self, call: FuncCall) -> tuple[str, ASTNode | None, bool] | None:
        """``(member, footprint, only argument)`` of ``fp.member(...)`` or
        ``footprint.member(fp, ...)``, else None; the flag says the footprint
        is the call's only argument."""
        callee = call.callee
        if not isinstance(callee, MemberAccess):
            return None
        arity = len(call.args) + len(call.kwargs)
        if (isinstance(callee.object, Identifier) and callee.object.name == "footprint"
                and id(callee.object) not in self.index.refs):
            first = call.args[0] if call.args else call.kwargs.get("id")
            if first is None or not self.holds(first):
                return None
            return callee.member, first, arity == 1
        if self.holds(callee.object) and callee.member not in self.own_members:
            return callee.member, callee.object, arity == 0
        return None


def _param_type_hints(fdef: FuncDef) -> list:
    return list((fdef.annotations or {}).get("param_type_hints") or ())


def _separate_objects(program: Program, bindings: ValueBindings | None) -> FootprintValues:
    """The footprint values, once no parameter takes a footprint from one
    call and an object with a ``delta`` of the script's own from another. A
    parameter has the type each call passes: the calls with such objects get
    a copy of the function, where ``delta()`` stays the object's method."""
    owners = {compact_type(stmt.type_name) for stmt in program.body
              if isinstance(stmt, MethodDef) and stmt.name == "delta"}
    copies: dict[tuple, str] = {}
    while True:
        index = ScriptIndex(program)
        values = FootprintValues(index)
        if bindings is None or not owners:
            return values
        types = WrittenTypes(program, bindings.ctor_binding)
        for name, calls in index.calls.items():
            if bindings.budget is not None:
                bindings.budget.check(phase=Phase.ANALYZER)
            shared = [param for param in index.funcs[name].params
                      if ("param", name, param) in values.bindings]
            # The calls by the shared parameters they pass an object to.
            passed: dict[tuple, list[FuncCall]] = {}
            for call in calls:
                args = {param: index.param_arg(name, call, param) for param in shared}
                passed.setdefault(tuple(
                    param for param, arg in args.items()
                    if not values.holds(arg) and types.type_of(arg) in owners), []).append(call)
            if len(passed) > 1 and name not in index.overloaded:
                break
        else:
            return values
        objects = next(filter(None, passed))
        if (name, objects) not in copies:
            original = index.funcs[name]
            copies[name, objects], clone, memo = copied_function(index, name, taken_names(index))
            place = next(i for i, stmt in enumerate(program.body) if stmt is original)
            program.body.insert(place + 1, clone)
            for node in _nodes(original.body):
                if isinstance(node, Identifier):
                    read, key = memo[id(node)], bindings.declaration_bindings.get(id(node))
                    declared = memo.get(key[0]) if key is not None else None
                    bindings.declaration_bindings[id(read)] = (
                        key if declared is None else (id(declared), read.name))
        for call in passed[objects]:
            index.retarget_call(call, copies[name, objects])


def read_footprint_deltas(program: Program, bindings: ValueBindings | None = None) -> None:
    """``fp.delta()`` and ``footprint.delta(fp)`` read the footprint's
    delta, which is the value a footprint lowers to: each becomes ``fp``, and
    a declaration typed ``footprint`` a float. The support checker refuses
    every other footprint member."""
    if not any((isinstance(n, Identifier) and n.name == "footprint")
               or (isinstance(n, MemberAccess) and n.member == "footprint")
               or (isinstance(n, VarDecl) and str(n.type_hint or "").strip() == "footprint")
               for n in _nodes(program)):
        return  # most scripts name no footprint: index none for them
    values = _separate_objects(program, bindings)
    swaps: dict[int, ASTNode] = {}
    for node in _nodes(program):
        if isinstance(node, FuncCall):
            read = values.member(node)
            if read is not None and read[0] == "delta" and read[2]:
                swaps[id(node)] = read[1]
        elif isinstance(node, VarDecl) and str(node.type_hint or "").strip() == "footprint":
            node.type_hint = "float"
        elif isinstance(node, (FuncDef, MethodDef) if values.methods else FuncDef) and any(
                str(hint or "").strip() == "footprint" for hint in _param_type_hints(node)):
            node.annotations = {**node.annotations, "param_type_hints": [
                "float" if str(hint or "").strip() == "footprint" else hint
                for hint in _param_type_hints(node)]}
            if isinstance(node, MethodDef) and node.type_name.strip() == "footprint":
                node.type_name = "float"
    if swaps:
        replace_nodes(program, swaps)


def no_data_request(node) -> str | None:
    """``financial`` ... ``footprint`` for a request PineForge has no data
    for by its function alone, else None."""
    if isinstance(node, FuncCall):
        ns, name = _call_name(node)
        if ns == "request" and name in NO_DATA_REQUEST_FUNCS:
            return name
    return None


def spell_call_spelling(node: FuncCall) -> str:
    """The call as a message names it: callee and its first arguments."""
    ns, name = _call_name(node)
    head = f"{ns}.{name}" if ns else str(name)

    def arg(value) -> str:
        if isinstance(value, StringLiteral):
            return f'"{value.value}"'
        if isinstance(value, Identifier):
            return value.name
        if isinstance(value, MemberAccess):
            inner = arg(value.object)
            return f"{inner}.{value.member}" if inner != "..." else "..."
        if isinstance(value, FuncCall):
            return spell_call(value)
        return "..."

    shown = [arg(a) for a in node.args[:2]]
    if len(node.args) > 2 or node.kwargs:
        shown.append("...")
    return f"{head}({', '.join(shown)})"


def spell_call(node: FuncCall) -> str:
    """The message's call spelling and its top-level source-line suffix."""
    line = f" at line {node.loc.line}" if node.loc is not None else ""
    return f"{spell_call_spelling(node)}{line}"


class TradeSlice:
    """Whether a request's value can reach a trade (module docstring)."""

    def __init__(self, program: Program) -> None:
        self.index = ScriptIndex(program)
        self.program = program
        self.methods: dict[str, list[MethodDef]] = {}
        for stmt in program.body:
            if isinstance(stmt, MethodDef):
                self.methods.setdefault(stmt.name, []).append(stmt)

    @cached_property
    def observes_tables(self) -> bool:
        """Use the same handle observations as codegen, before value binding."""
        declarations = {binding: key for key, binding in self.index.decl_binding.items()}
        # The request index keys parameters by function name. Use the actual
        # definition for each read, also in overloaded functions and methods.
        parameters = {}
        for function in self.program.body:
            if isinstance(function, (FuncDef, MethodDef)):
                for read in _nodes(function.body):
                    if (isinstance(read, Identifier)
                            and self.index.refs.get(id(read), (None,))[0] == "param"):
                        parameters[id(read)] = (id(function), read.name)

        def declaration_of(read):
            binding = self.index.refs.get(id(read))
            if binding and binding[0] == "bound":
                return binding[1], binding[2]
            return parameters.get(id(read)) or declarations.get(binding)

        return observed_table_types(self.program, _nodes(self.program), declaration_of) is not None

    def reason(self, request: FuncCall) -> str | None:
        """None when ``request``'s value reaches no trade sink, else the use
        that may."""
        return _Taint(self, request).run()

    @cached_property
    def written_types(self) -> WrittenTypes:
        """Resolve methods when support checking runs before value binding."""
        declarations = {binding: key for key, binding in self.index.decl_binding.items()}
        for name, definition in self.index.funcs.items():
            for param in definition.params:
                declarations["param", name, param] = (id(definition), param)
        return WrittenTypes(self.program, lambda read: declarations.get(self.index.refs.get(id(read))))

    def lowered_symbols(self) -> frozenset[int]:
        """The nodes of each symbol whose request the support checker lowered
        without data: that request stops the run itself. Any other request
        reads the chart's bars, or those of the symbol the run gives it."""
        return frozenset(
            id(node) for requests in self.index.requests.values() for request in requests
            if (request.annotations or {}).get(LOWERING_ANNOTATION, FEED_LOWERING)
            not in SYMBOL_LOWERINGS | DATA_LOWERINGS
            for node in _nodes(unread_id(request)))


class _Unsafe(Exception):
    pass


class _Taint:
    def __init__(self, slice_: TradeSlice, request: FuncCall) -> None:
        self.s = slice_
        self.idx = slice_.index
        self.request = request
        self.tainted: set[tuple] = set()
        self.written: set[tuple] = set()  # collection writes already followed to their owners
        self.returns: set[str] = set()      # user functions / methods returning taint
        self.guarded: set[str] = set()      # functions called under tainted control
        # A ticker id only names what a request reads.
        self.is_id = _call_name(request)[0] == "ticker"
        self.unread = slice_.lowered_symbols() if self.is_id else frozenset()
        self.changed = True

    def run(self) -> str | None:
        try:
            self._payload_is_pure()
            while self.changed:
                self.changed = False
                self._block(self.s.program.body, False)
                for name, fdef in self.idx.funcs.items():
                    self._callable(name, fdef, name in self.guarded)
                for name, methods in self.s.methods.items():
                    for mdef in methods:
                        self._callable(name, mdef, False)
        except _Unsafe as exc:
            return str(exc)
        return None

    # -- the value ------------------------------------------------------------

    def _add(self, binding) -> None:
        if binding is not None and binding not in self.tainted:
            self.tainted.add(binding)
            self.changed = True

    def _reads_taint(self, expr) -> bool:
        for node in _nodes(expr):
            if id(node) in self.unread:
                continue
            if node is self.request:
                return True
            if isinstance(node, Identifier) and self.idx.refs.get(id(node)) in self.tainted:
                return True
            if isinstance(node, FuncCall):
                ns, name, receiver = _resolved_call(node, self.idx.refs)
                if ns is None and name in self.returns and name in self.idx.funcs:
                    return True
                if (receiver is not None and node.callee.member in self.returns
                        and node.callee.member in self.s.methods):
                    return True
        return False

    def _payload_is_pure(self) -> None:
        """A dropped request runs nothing: its arguments, the payload's too,
        may only compute."""
        from .codegen.tables import CallEffect

        seen: set[str] = set()
        stack = [list(self.request.args) + list(self.request.kwargs.values())]
        while stack:
            for node in _nodes(stack.pop()):
                if not isinstance(node, FuncCall):
                    continue
                ns, name, receiver = _resolved_call(node, self.idx.refs)
                if ns is None and name in self.idx.funcs:
                    if name not in seen:
                        seen.add(name)
                        stack.append(self.idx.funcs[name].body)
                    continue
                _, _, effect = self._effect(node, ns, name, receiver)
                if effect is CallEffect.STOP:
                    raise _Unsafe(f"its expression calls {ns}.{name}")
                if effect not in (CallEffect.RESULT, CallEffect.DISPLAY):
                    raise _Unsafe(f"its expression calls {_label(*_call_name(node))}")

    # -- statements -------------------------------------------------------------

    def _callable(self, name: str, fdef, guarded: bool) -> None:
        self._block(fdef.body, guarded)
        if fdef.body and name not in self.returns:
            last = fdef.body[-1]
            value = last.expr if isinstance(last, ExprStmt) else last
            if self._reads_taint(value):
                self.returns.add(name)
                self.changed = True

    def _block(self, stmts, guarded: bool) -> None:
        for stmt in stmts:
            self._stmt(stmt, guarded)

    def _stmt(self, stmt, guarded: bool) -> None:
        if isinstance(stmt, (FuncDef, MethodDef)):
            return
        if isinstance(stmt, VarDecl):
            self._expr(stmt.value, guarded)
            if guarded or self._reads_taint(stmt.value):
                self._add(self.idx.decl_binding.get((id(stmt), stmt.name)))
            return
        if isinstance(stmt, TupleAssign):
            self._expr(stmt.value, guarded)
            if guarded or self._reads_taint(stmt.value):
                for name in stmt.names:
                    self._add(self.idx.decl_binding.get((id(stmt), name)))
            return
        if isinstance(stmt, Assignment):
            self._expr(stmt.value, guarded)
            tainted = guarded or self._reads_taint(stmt.value)
            if isinstance(stmt.target, Identifier):
                if tainted:
                    self._add(self.idx.refs.get(id(stmt.target)))
            elif tainted or self._reads_taint(stmt.target):
                raise _Unsafe("it is written to a field or element")
            else:
                self._expr(stmt.target, guarded)
            return
        if isinstance(stmt, IfStmt):
            self._expr(stmt.condition, guarded)
            inner = guarded or self._reads_taint(stmt.condition)
            self._block(stmt.body, inner)
            self._block(stmt.else_body, inner)
            return
        if isinstance(stmt, SwitchStmt):
            self._expr(stmt.expr, guarded)
            inner = guarded or self._reads_taint(stmt.expr)
            # Each test controls its arm and whether the next test runs.
            for case, body in stmt.cases:
                self._expr(case, inner)
                inner = inner or self._reads_taint(case)
                self._block(body, inner)
            self._block(stmt.default_body, inner)
            return
        if isinstance(stmt, (ForStmt, ForInStmt, WhileStmt)):
            heads = ([stmt.start, stmt.end, stmt.step] if isinstance(stmt, ForStmt)
                     else [stmt.iterable] if isinstance(stmt, ForInStmt) else [stmt.condition])
            for head in heads:
                self._expr(head, guarded)
            inner = guarded or any(self._reads_taint(h) for h in heads)
            if inner:
                names = ([stmt.var] if isinstance(stmt, ForStmt)
                         else [stmt.var] if isinstance(stmt, ForInStmt) and stmt.var
                         else list(getattr(stmt, "vars", None) or ()))
                for name in names:
                    self._add(("bound", id(stmt), name))
            self._block(stmt.body, inner)
            return
        if isinstance(stmt, (BreakStmt, ContinueStmt)):
            if guarded:
                raise _Unsafe("it decides a loop's break or continue")
            return
        if isinstance(stmt, ExprStmt):
            self._expr(stmt.expr, guarded)
            return
        self._expr(stmt, guarded)

    # -- expressions ------------------------------------------------------------

    def _expr(self, expr, guarded: bool) -> None:
        """Check every call ``expr`` makes, under ``guarded`` control and the
        lazy operands' own conditions."""
        if expr is None or expr is self.request:
            return
        if isinstance(expr, (list, tuple, dict)):
            items = expr.values() if isinstance(expr, dict) else expr
            for item in items:
                self._expr(item, guarded)
            return
        if isinstance(expr, (IfStmt, SwitchStmt)):
            self._stmt(expr, guarded)
            return
        if not isinstance(expr, ASTNode):
            return
        if isinstance(expr, Ternary):
            self._expr(expr.condition, guarded)
            inner = guarded or self._reads_taint(expr.condition)
            self._expr(expr.true_val, inner)
            self._expr(expr.false_val, inner)
            return
        if isinstance(expr, BinOp) and short_circuits(expr):
            self._expr(expr.left, guarded)
            self._expr(expr.right, guarded or self._reads_taint(expr.left))
            return
        if isinstance(expr, FuncCall):
            self._call(expr, guarded)
        if isinstance(expr, Subscript) and self._reads_taint(expr.index):
            # A history offset of na can stop the script where TradingView's
            # value would not.
            raise _Unsafe("it is a history offset")
        for key, value in vars(expr).items():
            if key not in ("loc", "annotations", "callee"):
                self._expr(value, guarded)

    def _call(self, call: FuncCall, guarded: bool) -> None:
        from .codegen.tables import CallEffect, effect_arguments

        ns, name, receiver = _resolved_call(call, self.idx.refs)
        args = list(call.args) + list(call.kwargs.values())
        if receiver is not None:
            # A method call's receiver is an argument (``arr.push(x)``).
            args.append(receiver)
            self._expr(receiver, guarded)
        if ns is None and name in self.idx.funcs:
            fdef = self.idx.funcs[name]
            for param in fdef.params:
                arg = self.idx.param_arg(name, call, param)
                if arg is not None and self._reads_taint(arg):
                    self._add(("param", name, param))
            if guarded and name not in self.guarded:
                self.guarded.add(name)
                self.changed = True
            return
        tainted = {id(arg) for arg in args if self._reads_taint(arg)}
        if not (guarded or tainted):
            return
        if self.is_id and ns in ("ticker", "request"):
            return  # what the call makes of the id is followed
        ns, name, effect = self._effect(call, ns, name, receiver)
        if effect is CallEffect.DISPLAY:
            return
        if effect in (CallEffect.RESULT, CallEffect.WRITE):
            target, places = effect_arguments(ns, name, call, receiver)
            if not any(id(value) in tainted for value in places):
                if effect is CallEffect.WRITE:
                    self._write_collection(target, call)
                return
        raise _Unsafe(f"it reaches {_label(*_call_name(call))}")

    def _write_collection(self, target, call) -> None:
        """A write through an alias or parameter also changes the original."""
        from .codegen.tables import effect_arguments, shares_collection

        pending = [target]
        while pending:
            value = pending.pop()
            binding = self.idx.refs.get(id(value)) if isinstance(value, Identifier) else None
            if binding is None:
                raise _Unsafe(f"it reaches {_label(*_call_name(call))}")
            if binding in self.written:
                continue
            self.written.add(binding)
            self._add(binding)
            if binding[0] == "param":
                _, function, param = binding
                pending.extend(self.idx.param_arg(function, site, param)
                               for site in self.idx.calls.get(function, ()))
            decl = self.idx.decls.get(binding)
            sources = [decl.value] if decl else []
            sources.extend(write.value for write in self.idx.writes.get(binding, ()))
            for source in sources:
                if isinstance(source, FuncCall):
                    ns, name, receiver = _resolved_call(source, self.idx.refs)
                    if ns is None and name in self.idx.funcs:
                        raise _Unsafe(f"it reaches {_label(*_call_name(call))}")
                    ns, name, effect = self._effect(source, ns, name, receiver)
                    if effect is None:
                        raise _Unsafe(f"it reaches {_label(*_call_name(call))}")
                    if shares_collection(ns, name):
                        owner, _ = effect_arguments(ns, name, source, receiver)
                        pending.append(owner)
                elif source is not None and not isinstance(source, NaLiteral):
                    pending.append(source)  # An alias, or a value with no name to follow.

    def _effect(self, call, ns, name, receiver):
        """Look up a method by its receiver's type, never its variable name."""
        from .codegen.tables import BUILTIN_EFFECTS

        if receiver is not None:
            ns, name = self._receiver_kind(receiver), call.callee.member
            if ns is None or any((compact_type(method.type_name) or "").partition("<")[0] == ns
                                 for method in self.s.methods.get(name, ())):
                return None, None, None  # Not known to be a built-in.
        full = f"{ns}.{name}" if ns else name
        if ns == "table" and name in TABLE_CHANGES and self.s.observes_tables:
            # It can reach an order through the handle or the list of tables.
            return ns, name, None
        return ns, name, BUILTIN_EFFECTS.get(full)

    def _receiver_kind(self, receiver):
        hint = ValueBindings.receiver_type(receiver) or self.s.written_types.type_of(receiver)
        if hint:
            return hint.partition("<")[0]
        # A constructor can tell us the collection even when we don't yet
        # know its element type, as in array.from(price).
        seen = set()
        while isinstance(receiver, Identifier):
            binding = self.idx.refs.get(id(receiver))
            decl = self.idx.decls.get(binding)
            if decl is None or binding in seen:
                return None
            seen.add(binding)
            receiver = decl.value
        if isinstance(receiver, FuncCall):
            ns, name, _ = _resolved_call(receiver, self.idx.refs)
            intrinsic = get_intrinsic(ns, name)
            if intrinsic and intrinsic.primary.result:
                return intrinsic.primary.result.kind
            return ns
        return None

    @staticmethod
    def _is_pure(ns, name) -> bool:
        """A built-in that changes nothing but its own result."""
        from .codegen.tables import BUILTIN_EFFECTS, CallEffect

        return BUILTIN_EFFECTS.get(f"{ns}.{name}" if ns else name) is CallEffect.RESULT


def _label(ns, name) -> str:
    return f"{ns}.{name}(...)" if ns else f"{name}(...)"


def _nodes(value):
    """Every AST node below ``value`` (annotations and locations aside)."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, ASTNode):
            yield item
            stack.extend(v for k, v in vars(item).items() if k not in ("loc", "annotations"))
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())


# ---------------------------------------------------------------------------
# Lowering
# ---------------------------------------------------------------------------

class _RequestTypes(OperatorTypeQuery):
    """Read the type of a discarded expression without registering its calls."""

    @classmethod
    def for_program(cls, program, bindings=None):
        from .analyzer import Analyzer

        analyzer = Analyzer(program, budget=bindings.budget if bindings else None)
        if bindings is None:
            bindings = ValueBindings(program, "<input>")
            bindings.declaration_bindings = {
                id(read): ValueBindings.declaration_of(read)
                for read in _nodes(program) if isinstance(read, Identifier)
            }
        analyzer._value_bindings = bindings
        declarations = {id(node): node for node in _nodes(program) if isinstance(node, VarDecl)}
        analyzer._identifier_binding_nodes = {
            read: declarations[key[0]] for read, key in bindings.declaration_bindings.items()
            if key is not None and key[0] in declarations
        }
        for stmt in program.body:
            if isinstance(stmt, TypeDecl):
                analyzer._register_field_types(stmt)
            elif isinstance(stmt, FuncDef):
                analyzer._func_defs[stmt.name] = stmt
        return cls(analyzer, {})

    def _value_spec_uncached(self, expr):
        if isinstance(expr, TupleLiteral):
            return tuple(self._value_spec(element) for element in expr.elements)
        if isinstance(expr, FuncCall):
            # An indicator that gives several values gives that many numbers.
            ns, name, _ = _resolved_call(expr)
            if name == "vwap" and (len(expr.args) > 2 or "stdev_mult" in expr.kwargs):
                name = "vwap_bands"
            count = TA_TUPLE_ELEMENT_COUNTS.get(name, 0) if ns == "ta" else 0
            if count:
                return (TypeSpec.primitive("float"),) * count
        return super()._value_spec_uncached(expr)

    def _operand_type(self, value):
        if isinstance(value, Identifier) and value.name not in self._parameter_types:
            decl = self._identifier_binding_nodes.get(id(value))
            if decl is not None:
                cache = self._operator_types_by_node
                if id(decl) not in cache:
                    cache[id(decl)] = None
                    cache[id(decl)] = _RequestTypes(self._analyzer, {}).body_value_spec([decl])
                return cache[id(decl)]
        if isinstance(value, FuncCall):
            spec = self._type_spec_from_expr(value)
            if spec is not None:
                return spec
        spec = super()._operand_type(value)
        if spec is None and isinstance(value, FuncCall):
            ns, name, _ = _resolved_call(value)
            if name is not None:
                intrinsic = get_intrinsic(ns, name)
                if intrinsic is None and ns is not None:
                    intrinsic = get_intrinsic(None, f"{ns}.{name}")
                if intrinsic is not None:
                    arity = len(value.args) + len(value.kwargs)
                    return self._pine_type_to_spec(resolve_overload(intrinsic, arity).return_type)
        if spec is None and not isinstance(value, Identifier):
            return self._pine_type_to_spec(self._certain_scalar_type(value))
        return spec

    def _type_spec_from_expr_uncached(self, value, **kwargs):
        if isinstance(value, FuncCall) and isinstance(value.callee, Identifier):
            definition = self._func_defs.get(value.callee.name)
            if definition is not None:
                # Type the arguments here, then read the result in the function's own scope.
                args = self._bind_callable_args(value, definition.params)
                defaults = (definition.annotations or {}).get("param_defaults", ())
                hints = self._param_type_specs_from_def(definition)
                for i, arg in enumerate(args):
                    if arg is None and i < len(defaults):
                        arg = defaults[i]
                    if hints[i] is None and arg is not None:
                        hints[i] = self._value_spec(arg)
                key = (definition.name, tuple(hints))
                cache = self._callable_return_specs_by_profile
                if key not in cache:
                    cache[key] = None
                    local = dict(zip(definition.params, hints))
                    cache[key] = _RequestTypes(self._analyzer, local).body_value_spec(definition.body)
                return cache[key]
        return super()._type_spec_from_expr_uncached(value, **kwargs)


def _missing(loc) -> NaLiteral:
    """The missing value of a request without data, not a written ``na``."""
    return NaLiteral(loc=loc, annotations={"lowered_from": "request"})


def _na_like(spec: TypeSpec | tuple | None, loc):
    """Use the missing value of each result slot, including array elements' type."""
    if isinstance(spec, tuple):
        # Each name that takes an element gets its type, a list's included.
        return TupleLiteral(elements=[_na_like(item, loc) for item in spec], loc=loc,
                            annotations={"tuple_element_specs": spec})
    if spec is not None and spec.kind == "array" and spec.element is not None:
        ctor = MemberAccess(object=Identifier(name="array", loc=loc), member="new", loc=loc,
                            annotations={"template_args": [str(spec.element)]})
        return FuncCall(callee=ctor, loc=loc)
    kind = spec.name if spec is not None and spec.kind == "primitive" else None
    if kind in ("int", "color"):
        return FuncCall(callee=Identifier(name=kind, loc=loc), args=[NaLiteral(loc=loc)], loc=loc)
    literal = {"bool": BoolLiteral, "string": StringLiteral}.get(kind)
    return literal(loc=loc) if literal else _missing(loc)


def unpinned_message(node: FuncCall) -> str:
    """What the run stops with when it reads a request with no data."""
    return f"{spell_call(node)}: no data is pinned for this request, and its value was read"


def request_stop_marker(node: FuncCall) -> dict:
    """Keep stop provenance before lowering replaces a request's arguments."""
    namespace, function = _call_name(node)
    other_symbol = function in ("security", "security_lower_tf")
    symbol = node.args[0] if node.args else node.kwargs.get("symbol")
    return {
        "message": unpinned_message(node),
        "kind": "other_symbol" if other_symbol else "no_data",
        "function": f"{namespace}.{function}",
        "call": spell_call_spelling(node),
        "line": node.loc.line if node.loc else 1,
        "symbol_literal": symbol.value if isinstance(symbol, StringLiteral) else None,
    }


def _na_of(request: FuncCall, types: _RequestTypes) -> ASTNode:
    """The ``na`` a request lowers to when no data is read for it."""
    payload = None if no_data_request(request) else (
        request.args[2] if len(request.args) > 2 else request.kwargs.get("expression"))
    namespace, function = _call_name(request)
    if namespace == "ticker":
        # The call stays: codegen writes a text there that names no bars.
        return request
    if function in ABSENT_REQUEST_FUNCS or function in NO_DATA_REQUEST_FUNCS - {"footprint"}:
        # A number. Only ``request.seed`` can have another type, the one of
        # its expression.
        spec = (types._value_spec(payload) if function == "seed" and payload is not None
                else None)
        if spec in (None, TypeSpec.primitive("float")):
            return FuncCall(callee=Identifier(name="float", loc=request.loc),
                            args=[NaLiteral(loc=request.loc)], loc=request.loc)
        return _na_like(spec, request.loc)
    if _call_name(request) == ("request", "security_lower_tf"):
        # Keep the payload for its element types, including helper and TA
        # tuples. There is no symbol or timeframe to register or specialize.
        # A deferred read is marked on this replacement or on its consumers.
        from .security_contexts import DEAD_ANNOTATION
        lowering = (request.annotations or {}).get(LOWERING_ANNOTATION)
        return FuncCall(callee=request.callee, kwargs={"expression": payload}, loc=request.loc,
                        annotations={DEAD_ANNOTATION: True,
                                     LOWERING_ANNOTATION: "inert" if lowering == "inert" else "unpinned"})
    if payload is None:
        return _missing(request.loc)
    return _na_like(types._value_spec(payload), payload.loc)


def _mark_reads(program: Program, index: ScriptIndex, declarations: dict,
                request: FuncCall, evaluated: ASTNode, marker) -> None:
    """Mark where ``request``'s value is read with ``marker``: the reads of
    the names of a declaration holding the whole request, those names never
    reassigned (binding it is no read); else ``evaluated``, the node the
    request is evaluated as."""
    stmt = declarations.get(id(request))
    names = ([stmt.name] if isinstance(stmt, VarDecl) else
             list(stmt.names) if isinstance(stmt, TupleAssign) else [])
    bindings = {index.decl_binding.get((id(stmt), name)) for name in names} - {None}
    if stmt is None or not bindings or bindings & index.reassigned:
        notes = evaluated.annotations or {}
        # The node may read its id first (``_read_id_first``).
        evaluated.annotations = {**notes, UNPINNED_ANNOTATION: {
            **notes.get(UNPINNED_ANNOTATION, {}), **marker}}
        return
    for node in _nodes(program):
        if isinstance(node, Subscript) and isinstance(node.object, Identifier):
            reads = node.object
        elif isinstance(node, Identifier):
            reads = node
        else:
            continue
        if index.refs.get(id(reads)) in bindings:
            node.annotations = {**(node.annotations or {}), UNPINNED_ANNOTATION: marker}


def unread_id(call: FuncCall) -> ASTNode | None:
    """The ticker id that the lowering of ``call`` never reads: the symbol of a
    request of the chart's bars, or the donor of ``ticker.inherit``."""
    if call.args:
        return call.args[0]
    return call.kwargs.get("from_tickerid", call.kwargs.get("symbol"))


def _read_id_first(call: FuncCall) -> None:
    """Where the id that ``call`` leaves unread can stop the run, mark ``call``:
    it reads the id first, which stops the run when the id takes such an arm."""
    for node in _nodes(unread_id(call)):
        marker = (node.annotations or {}).get(UNPINNED_ANNOTATION)
        if isinstance(marker, dict) and marker["function"].startswith("ticker."):
            call.annotations = {**(call.annotations or {}),
                                UNPINNED_ANNOTATION: {**marker, "in_id": True}}
            return


def lower_no_data_requests(program: Program, bindings: ValueBindings | None = None) -> Program:
    """Replace each request the support checker lowered
    (``annotations[LOWERING_ANNOTATION]``) by its ``na``: an inert one's
    plainly, and an unpinned one's so that its first read stops the run.
    When the request is the whole value of a declaration whose names are
    never reassigned, those names' reads stop it; otherwise evaluating the
    request does. A request lowered onto pinned data (``DATA_LOWERINGS``)
    stays, and the same reads stop the run only where its data is missing.
    One that is only drawn (``DRAWN_LOWERING``) stays too, and nothing reads
    it. A call ``_na_of`` returns as it is stays too."""
    read_footprint_deltas(program, bindings)
    types = None
    swaps: dict[int, ASTNode] = {}
    unpinned: list[FuncCall] = []
    backed: list[FuncCall] = []
    for node in _nodes(program):
        lowering = (node.annotations or {}).get(LOWERING_ANNOTATION)
        if lowering is None or not isinstance(node, FuncCall):
            continue
        if lowering in DATA_LOWERINGS:
            backed.append(node)
            continue
        if lowering == DRAWN_LOWERING:
            continue
        if types is None:
            types = _RequestTypes.for_program(program, bindings)
        if record := UNSERVED_REQUESTS.get(_call_name(node)[1]):
            # The analyzer doesn't see this call any more. Only the types of
            # the built-in names are known here, not those of the script's own.
            own = {read.name: None for read in _nodes(node)
                   if isinstance(read, Identifier) and ValueBindings.has_value_binding(read)}
            types._refuse_other_kinds(record.name, record, node, own)
        value = _na_of(node, types)
        if value is not node:
            swaps[id(node)] = value
        if lowering == "unpinned":
            if _call_name(node)[0] == "request":
                _record_unpinned_capability(program, node)
            unpinned.append(node)
    if unpinned or backed:
        index = ScriptIndex(program)
        declarations = {id(stmt.value): stmt for stmt in _nodes(program)
                        if isinstance(stmt, (VarDecl, TupleAssign))}
        for request in unpinned:
            _mark_reads(program, index, declarations, request,
                        swaps.get(id(request), request), request_stop_marker(request))
        for node in _nodes(program):
            if (isinstance(node, FuncCall) and _call_name(node) in _ID_READERS
                    and (node.annotations or {}).get(LOWERING_ANNOTATION)
                    in (None, CURRENCY_LOWERING)):
                _read_id_first(node)
        for request in backed:
            ref = RequestRef()
            request.annotations = {**(request.annotations or {}), REQUEST_REF_ANNOTATION: ref}
            _mark_reads(program, index, declarations, request, request,
                        {**request_stop_marker(request), "ref": ref})
            if request.annotations.get(LOWERING_ANNOTATION) == RECORDED_LOWERING:
                # The key's other parts are constants: the call keeps its
                # symbol, the one part the run computes.
                parts, _ = recorded_key(request)
                symbol = parts.pop("symbol")
                request.args, request.kwargs = [symbol], {}
                notes = {k: v for k, v in request.annotations.items() if k != "call_arg_order"}
                request.annotations = {**notes, RECORDED_KEY_ANNOTATION: parts}
    if swaps:
        replace_nodes(program, swaps)
    return program


def request_place(loc) -> tuple:
    """Where the script writes a request. Its copies share the place, and so
    does every pass over the same text."""
    return (loc.file, loc.line, loc.col) if loc is not None else ()


class OpenedRequests:
    """The requests a script opens while it runs (``OPENED_ANNOTATION``), those
    it can do without (``SPARE_ANNOTATION``), and the ones ``given_up``: their
    expression cannot run on bars that are chosen then, or not at all. The
    support checker lowers these like a request without data, so the pipeline
    starts over whenever one is added. A request is named by its
    ``request_place``."""

    def __init__(self) -> None:
        self.given_up: set[tuple] = set()
        self._opened: list[tuple[tuple, dict]] = []

    def read(self, program: Program) -> None:
        """Take over the requests ``program`` opens or can do without, each
        copy of one."""
        self._opened = [(request_place(node.loc), node.annotations) for node in _nodes(program)
                        if OPENED_ANNOTATION in (node.annotations or {})
                        or SPARE_ANNOTATION in (node.annotations or {})]

    def refused(self, error: CompileError) -> bool:
        """Give up the request a pass refused with ``error``, or each one where
        the refusal names none of them. True where there is one. What the
        analysis refuses in the expression of a request that can also read the
        chart is refused for the chart's bars too, unless the script can do
        without the request. Such a one is given up for a limit, too."""
        if getattr(error, "limit", False):
            return self._give_up(
                place for place, notes in self._opened if SPARE_ANNOTATION in notes)
        refused = getattr(error, "request_place", None)
        if any(place == refused for place, _ in self._opened):
            return self._give_up([refused])
        analysis = any(d.phase == Phase.ANALYZER for d in error.diagnostics)
        return self._give_up(
            place for place, notes in self._opened
            if not analysis or SPARE_ANNOTATION in notes
            or notes.get(LOWERING_ANNOTATION) == FEED_LOWERING
            and CHART_FALLBACK_ANNOTATION not in notes)

    def _give_up(self, places) -> bool:
        added = set(places) - self.given_up
        self.given_up |= added
        return bool(added)
