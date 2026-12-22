"""One request context per symbol, timeframe and expression reaching a helper.

A request's context -- the symbol and the timeframe it aggregates -- is fixed
before the first bar: ``register_security_eval`` runs before ``on_bar``. When
a helper receives them as parameters, the context is the value of those
parameters on each call path, and a path may pass a parameter on through
further helpers::

    g(sym, tf) => request.security(sym, tf, ta.sma(close, 3))
    h(sym, tf) => g(sym, tf)
    a = h(syminfo.tickerid, tfA)
    b = h(syminfo.tickerid, tfB)

The analyzer resolves a helper's timeframe from the arguments of the helper's
own call sites only (``Analyzer._check_mixed_callsite_security_tf``), so the
codegen registered every such request on the chart's timeframe
(``input_tf_``) with no diagnostic, and ``h(ticker.heikinashi(...), tf)``
read plain candles. This pass resolves the symbol and timeframe of every
request whose context depends on a helper's parameters or locals along every
call path from the top level, with each parameter's value read in its
caller's scope, down to expressions of globals, inputs and built-ins, which
registration can evaluate:

* one context on every path: the request is annotated with it
  (``annotations["pf_security_context"]``, read by the analyzer);
* several: each helper on the paths is copied once per distinct context it
  leads to (``h__pfctx1``, ...), each copy calling the copies of its callees
  that lead to its own contexts, and each request copy annotated with its
  context;
* a same-symbol timeframe may retain chart reads and pure user calls:
  codegen inventories its possible values and selects a registered stream
  at the authored request; local storage stays in its lexical scope;
* an unresolved symbol, local argument or excessive call graph is refused,
  naming the request, the parameter and the path.

A request whose timeframe and symbol are bare parameters, bound at every call
site of its helper to a setup expression, stays with the analyzer's call-site
clones (``callsite_idx``), which emit it as every earlier build did. A helper
no top-level statement reaches is marked dead: its requests never run and
keep the chart timeframe.

The helper's parameters a request's payload reads are part of its context
too: the payload is evaluated on the requested bars, where the argument a
parameter is bound to is recomputed::

    nr(_s, _tf, _e) => request.security(_s, _tf, _e[1], lookahead = barmerge.lookahead_on)
    reso(_x, _r) => nr(syminfo.tickerid, _r, _x)
    a = reso(fastMa, "60")
    b = reso(slowMa, "60")

The evaluator never bound such a parameter: ``_e[1]`` read a member nothing
pushed (``na`` on every bar), a bare ``_e`` was refused as an unknown
variable, and ``f(10) + f(20)`` with ``ta.sma(close, len)`` shared one
evaluator built from the first call's length. Each such parameter is
resolved like the symbol and the timeframe, bar series and user calls
allowed, the requests are copied once per distinct value, and each copy's
payload reads the value in the parameter's place (``fastMa[1]``; an untitled
input carries its declaration's key as its title). A length or history index
every top-level call passes one value keeps the analyzer's single evaluator;
its call-site clones for differing timeframes built every clone from the
first call's length. Only a value the request builder lowers on the
requested bars in the read's place is put in (``_Lowered``); any other keeps
the earlier lowering, never a refusal: a reassigned or ``var`` name, a loop
variable, a name the helper declares, a user call other than a global's
value the builder inlines whole (``_inlined_function``), a global declared
after the helper (read on the chart's terms there), a history object other
than a bar or price series, a ``ta.*`` call, an ``input.source``, an inline
operator expression or a global holding a numeric one or such a call, a
global under a builtin rendered on the chart's terms.

If the evaluator cannot bind a parameter read, its request's source
position identifies the helper in the next pass. Only then do we need to
distinguish equal-type overloads by qualifier, specialize lower-timeframe
arrays or put the requested bar counter in an argument. A successful
evaluator keeps its existing bindings.

A request of another symbol that reads that symbol's pinned feed
(``external_requests``: the support checker's ``feed`` lowering) is keyed by
its symbol as well, so this pass owns every one whose symbol or timeframe
reaches it through a helper's parameters, the analyzer's call-site clones
included (they tell call sites apart by their timeframe only)::

    f_htfPack(sym, tf) => request.security(sym, tf, f_packConfirmed())
    f_symbolState(sym, tf) => f_htfPack(sym, tf)
    f_tfRegime(sym) => [f_symbolState(sym, mainTf), f_symbolState(sym, confirmTf)]
    [v1, v2] = f_tfRegime(vixSymbol)
    [d1, d2] = f_tfRegime(dxySymbol)

is six contexts. Registration reads a symbol before the first bar, so one
that is not a value registration computes there on some call path (a
series, a reassigned name, a user call: ``ScriptIndex.registration_value``)
does not refuse the script: that request keeps the lowering it had before
it read a feed, a deferred refusal whose first read stops the run
(``external_requests.unpin_requests``), with a warning naming the path.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace

from .ast_nodes import (
    ArgOrder, ASTNode, Assignment, BinOp, BoolLiteral, BreakStmt, ColorLiteral, ContinueStmt,
    ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt, MemberAccess, MethodDef,
    NaLiteral, NumberLiteral, Program, StrategyDecl, StringLiteral, Subscript,
    SwitchStmt, Ternary, TupleAssign, TupleLiteral, UnaryOp, VarDecl, WhileStmt,
)
from .errors import (
    CompileError, Diagnostic, Level, Phase, SourceLocation, _reduce_exception,
)
from .diagnostic_codes import render_diagnostic
from .limits import iter_ast_nodes, syntax_children
from .namespace_calls import NamespaceCalls
from .pine_spelling import input_binding_names
from .signatures import BUILTIN_VARIABLES, INPUT_FUNCTIONS
from .symbols import PineType


CONTEXT_ANNOTATION = "pf_security_context"
DEAD_ANNOTATION = "pf_security_dead"
# On the program: requests that would prevent an uncalled helper from running.
OMITTED_REQUESTS = "pf_omitted_requests"
# On the program: the helpers the written script never calls. A later pass can
# take away the only call of another one.
UNCALLED_HELPERS = "pf_uncalled_helpers"
# On a payload's read of a parameter of a helper no top-level statement
# reaches: the codegen does not warn that it reads na.
UNREACHED_ANNOTATION = "pf_security_unreached"
# A parameter read keeps its request and helper for a located diagnostic.
# On a fresh tree the helper carries its authored name through overload
# selection and copying, even if the request now proves unreachable.
PAYLOAD_PARAMETER = "pf_request_parameter"
PAYLOAD_HELPER = "pf_request_parameter_helper"
# On the Program: the warnings of the passes that run between the support
# checker and the analyzer, which the analyzer reports as its own.
PASS_WARNINGS_ANNOTATION = "pf_pass_warnings"
# ``external_requests.LOWERING_ANNOTATION`` and its ``feed`` lowering, spelled
# here too: that module imports this one.
_LOWERING_ANNOTATION = "pf_request_lowering"
_FEED_LOWERING = "feed"
_FEED_WARNING_ANNOTATION = "pf_request_feed_warning"
# On a global's read a payload parameter's value put in a helper's copy:
# the global may be declared after the helper, where the analyzer binds
# no name, and the codegen reads it as the global all the same.
GLOBAL_ANNOTATION = "pf_security_global"
# A local cell forwarded as a timeframe: its initializer and plain writes,
# with the enclosing call path's parameters substituted. These are inventory
# sources only; the authored cell still executes in its callable.
TIMEFRAME_SOURCES_ANNOTATION = "pf_security_timeframe_sources"
_REQUEST_FUNCS = ("security", "security_lower_tf")
# Nodes a payload parameter's value may hold: a value doubling through nested
# helpers (``h(x) => g(x + x)``) keeps the earlier lowering.
_MAX_PAYLOAD_NODES = 256
_LITERALS = (StringLiteral, NumberLiteral, BoolLiteral, NaLiteral, ColorLiteral)
# Other fixed fields registration reads besides the chart identifiers.
_REGISTRATION_MEMBERS = frozenset({
    ("syminfo", "prefix"),
    ("syminfo", "currency"), ("syminfo", "basecurrency"),
})
# Primitive named inputs whose value is fixed for a run. Shared by the
# barmerge proof and pre-bar input substitution; source/enum/color retain
# their separate value domains and are not admitted by this policy.
_FIXED_INPUT_KINDS = frozenset({
    "symbol", "string", "bool", "int", "float", "timeframe",
    "time", "price", "session", "text_area",
})
# Built-in series a context cannot be computed from before the first bar.
_BAR_SERIES = frozenset({
    "open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4",
    "time", "time_close", "time_tradingday", "timenow", "bar_index", "last_bar_index",
})


class _Unresolvable(Exception):
    """A context value no registration can compute."""


class _Fallback(Exception):
    """Requests whose payload parameters keep the earlier lowering."""

    __reduce__ = _reduce_exception

    def __init__(self, requests) -> None:
        super().__init__()
        self.requests = set(requests)


class _FeedFallback(Exception):
    """Requests of another symbol that read no feed: request id -> why."""

    __reduce__ = _reduce_exception

    def __init__(self, reasons: dict[int, str]) -> None:
        super().__init__()
        self.reasons = dict(reasons)


def _is_feed(request) -> bool:
    """``request`` reads another symbol's pinned feed."""
    return (request.annotations or {}).get(_LOWERING_ANNOTATION) == _FEED_LOWERING


def dynamic_requests_enabled(program: Program, reassigned_names=frozenset()) -> bool:
    """Whether a request's timeframe may be a series string.

    Pine v6, the only version PineForge translates (a version 5 script is
    refused at its first line), has dynamic requests on; a constant
    ``dynamic_requests = false`` in the ``strategy()`` declaration turns them
    off. Without them the timeframe is registered before the first bar and a
    series timeframe is refused."""
    for stmt in program.body:
        if isinstance(stmt, StrategyDecl):
            from .codegen.strategy_declaration import strategy_setting
            return strategy_setting(program, stmt, "dynamic_requests", reassigned_names) is not False
    return True


def _fixed_input(member: str) -> bool:
    """An input whose default is constant can be read before the first bar."""
    intrinsic = INPUT_FUNCTIONS.get(member)
    contract = intrinsic.default_contract if intrinsic is not None else None
    return contract is not None and contract.qualifier == "const"


def reads_bar_series(expr) -> str | None:
    """The built-in bar series ``expr`` reads, if any: a context computed
    from it has no value before the first bar."""
    for node in _walk(expr):
        if isinstance(node, Identifier) and node.name in _BAR_SERIES:
            return node.name
    return None


def _request_name(node) -> str | None:
    if (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
            and isinstance(node.callee.object, Identifier)
            and node.callee.object.name == "request"
            and node.callee.member in _REQUEST_FUNCS):
        return node.callee.member
    return None


def is_chart_symbol(node) -> bool:
    """The host supplies the chart's identity before any feed is selected.
    An empty symbol string is the chart's own too."""
    from .analyzer.value_bindings import ValueBindings
    from .codegen.helpers_syminfo import ChartSymbol
    from .codegen.tables import SYMINFO_MEMBER_MAP

    if isinstance(node, StringLiteral):
        return node.value == ""
    return (isinstance(node, MemberAccess)
            and ValueBindings.namespace_name(node.object) == "syminfo"
            and isinstance(SYMINFO_MEMBER_MAP.get(node.member), ChartSymbol))


def is_ticker_new(node):
    return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
            and isinstance(node.callee.object, Identifier)
            and node.callee.object.name == "ticker" and node.callee.member == "new")


def bind_ticker_new(node):
    """Keep unspecified modifiers distinct from every explicit value."""
    from .method_binding import bind_method_call, signature_from_callable

    names = ("prefix", "ticker", "session", "adjustment", "backadjustment",
             "settlement_as_close")
    omitted = NaLiteral()
    signature = signature_from_callable("ticker.new", names, (None, None) + (omitted,) * 4)
    bound = bind_method_call(signature, node)
    return {key: arg for key, arg in zip(names, bound.args_by_param) if arg is not omitted}


def chart_ticker_new(index, node):
    """A chart-derived pair keeps the chart's close publication timing."""
    if not is_ticker_new(node):
        return False
    for i, name in enumerate(("prefix", "ticker")):
        arg = node.args[i] if i < len(node.args) else node.kwargs.get(name)
        value = index.immutable_source(arg)
        if not (isinstance(value, MemberAccess) and value.member == name
                and isinstance(value.object, Identifier) and value.object.name == "syminfo"
                and id(value.object) not in index.refs):
            return False
    return True


def ticker_symbol_arg(node: FuncCall):
    """The symbol argument of ``ticker.inherit`` / ``standard`` /
    ``heikinashi``: ``ticker.inherit(from_tickerid, symbol)`` names the
    symbol second (a one-argument spelling keeps its only one)."""
    if "symbol" in node.kwargs:
        return node.kwargs["symbol"]
    if (isinstance(node.callee, MemberAccess) and node.callee.member == "inherit"
            and len(node.args) > 1):
        return node.args[1]
    return node.args[0] if node.args else node.kwargs.get("from_tickerid")


@dataclass(frozen=True)
class ResolvedTicker:
    """The string a ticker renders and the modifiers its request inherits."""

    symbol: ASTNode | None
    modifiers: frozenset[str] = frozenset()

    @property
    def heikinashi(self) -> bool:
        return "heikinashi" in self.modifiers


def resolve_ticker(expr, binding=None) -> ResolvedTicker:
    """Bind a ticker's symbol and modifiers independently, through lexical aliases.

    Keep ordinary symbol expressions intact: registration and request discovery
    need their original input bindings. A shared donor/target is resolved once.
    """
    from .analyzer.value_bindings import ValueBindings

    memo: dict[int, ResolvedTicker | None] = {}

    def resolve(node):
        key = id(node)
        if key in memo:
            return memo[key]
        value = memo[key] = None  # no constructor, or a cycle
        if isinstance(node, Identifier) and binding is not None:
            source = binding(node)
            if source is not None:
                value = resolve(source)
        elif isinstance(node, Ternary):
            # Registration precedes the first bar: only a modifier carried
            # by both possible values is known independently of the selector.
            left, right = resolve(node.true_val), resolve(node.false_val)
            if left is not None and right is not None:
                value = ResolvedTicker(node, left.modifiers & right.modifiers)
        elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
              and ValueBindings.namespace_name(node.callee.object) == "ticker"):
            member = node.callee.member
            if member == "new":
                value = ResolvedTicker(node)
            elif member in ("inherit", "standard", "heikinashi"):
                target = ticker_symbol_arg(node)
                inner = resolve(target)
                if inner is not None:
                    target = inner.symbol
                if member == "inherit":
                    donor = node.args[0] if node.args else node.kwargs.get("from_tickerid")
                    value = replace(resolve(donor) or ResolvedTicker(donor), symbol=target)
                elif member == "standard":
                    value = ResolvedTicker(target)
                else:
                    value = ResolvedTicker(target, frozenset({member}))
        memo[key] = value
        return value

    return resolve(expr) or ResolvedTicker(expr)


def _request_args(node: FuncCall) -> tuple[object, object]:
    symbol = node.args[0] if node.args else node.kwargs.get("symbol")
    tf = node.args[1] if len(node.args) > 1 else node.kwargs.get("timeframe")
    return symbol, tf


def security_arguments(node: FuncCall) -> tuple:
    """The seven request.security slots, with None for omitted arguments."""
    # The support checker imports this module. Reuse its Pine parameter
    # order here without making the checked admission policy part of binding.
    from .support_checker import SECURITY_PARAM_ORDER
    return tuple(node.kwargs.get(name, node.args[i] if i < len(node.args) else None)
                 for i, name in enumerate(SECURITY_PARAM_ORDER))


def _request_currency(node: FuncCall):
    if (len(node.args) > 6 or "currency" in node.kwargs) and _request_name(node) == "security":
        return security_arguments(node)[6]
    return None


def request_count(node: FuncCall):
    """The calc_bars_count a request states: request.security takes it by its
    name only, request.security_lower_tf as its seventh argument, too."""
    seventh = _request_name(node) == "security_lower_tf" and len(node.args) > 6
    return node.kwargs.get("calc_bars_count", node.args[6] if seventh else None)


def _context_arguments(node: FuncCall):
    symbol, timeframe = _request_args(node)
    stated = (("currency", _request_currency(node)), ("calc_bars_count", request_count(node)))
    return (("symbol", symbol), ("timeframe", timeframe),
            *(part for part in stated if part[1] is not None))


def _request_payload(node: FuncCall):
    """The expression a request evaluates on the requested bars."""
    return node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")


def resolve_barmerge_value(prog: ScriptIndex, expr, *allowed: str):
    """The barmerge constant, or selection of constants, ``expr`` fixes.

    A selection whose arms all name one constant is that constant. Return
    None when the proof of :func:`resolve_barmerge_selection` fails. The
    checker and emitter share the rule.
    """
    selection = resolve_barmerge_selection(prog, expr, *allowed)
    return None if selection is None else _one_barmerge_member(selection)


def _one_barmerge_member(selection):
    """Reduce every selection whose arms name the same constant to it."""
    if not isinstance(selection, Ternary):
        return selection
    true_val = _one_barmerge_member(selection.true_val)
    false_val = _one_barmerge_member(selection.false_val)
    if (isinstance(true_val, MemberAccess) and isinstance(false_val, MemberAccess)
            and true_val.member == false_val.member):
        return true_val
    if true_val is selection.true_val and false_val is selection.false_val:
        return selection
    return replace(selection, true_val=true_val, false_val=false_val)


def resolve_barmerge_selection(prog: ScriptIndex, expr, *allowed: str):
    """Expand a selection of barmerge constants fixed before the first bar.

    The leaves must retain their enum family. Conditions may read literals,
    inputs and fixed chart facts through lexical aliases. A persistent scalar
    binding may expand to a fixed input call whose default passes this same
    proof. Writes and persistent enum results retain their refusal; other
    persistent initializers have no admission here. A proven condition
    selects its arm; every other condition stays, also between arms that
    name the same constant, so registration still evaluates it. If, switch
    and ternary selections all expand to ternaries. Return None when the
    proof fails.
    """
    from .codegen.constant_fold import fold_constant_expression

    # Successes are independent of seen; failed or seen-blocked walks are not cached.
    memo: dict[tuple[int, bool], ASTNode] = {}

    def fixed_input_call(node):
        if not isinstance(node, FuncCall):
            return False
        callee = node.callee
        return (
            (isinstance(callee, Identifier) and callee.name == "input"
             and id(callee) not in prog.refs)
            or (isinstance(callee, MemberAccess)
                and isinstance(callee.object, Identifier)
                and callee.object.name == "input" and id(callee.object) not in prog.refs
                and callee.member in _FIXED_INPUT_KINDS)
        )

    def arm(body, enum, seen):
        if len(body) != 1:
            raise _Unresolvable()
        node = body[0]
        return walk(node.expr if isinstance(node, ExprStmt) else node, enum, seen)

    def walk(node, enum, seen):
        key = (id(node), enum)
        if key in memo:
            return memo[key]
        if isinstance(node, Identifier):
            binding = prog.refs.get(id(node))
            if binding is None or binding in seen or binding in prog.reassigned:
                raise _Unresolvable()
            if binding[0] == "param":
                source = prog.immutable_source(node)
            else:
                decl = prog.decls.get(binding)
                source = decl.value if decl is not None else None
            if source is None:
                raise _Unresolvable()
            result = walk(source, enum, seen | {binding})
            # Only a scalar input initialization path may cross persistent
            # storage. The recursive proof has checked the scoped aliases,
            # all writes and the input default before this admission.
            if binding in prog.unstable and (enum or not fixed_input_call(result)):
                raise _Unresolvable()
        elif isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            if id(node.object) in prog.refs:
                raise _Unresolvable()
            member = (node.object.name, node.member)
            if member[0] == "barmerge" and member[1] in allowed:
                result = node
            elif not enum and (member in _REGISTRATION_MEMBERS or is_chart_symbol(node)):
                result = node
            else:
                raise _Unresolvable()
        elif isinstance(node, Ternary):
            result = replace(node, condition=walk(node.condition, False, seen),
                             true_val=walk(node.true_val, enum, seen),
                             false_val=walk(node.false_val, enum, seen))
        elif isinstance(node, IfStmt):
            result = Ternary(
                condition=walk(node.condition, False, seen),
                true_val=arm(node.body, enum, seen),
                false_val=arm(node.else_body, enum, seen),
                loc=node.loc, annotations=node.annotations)
        elif isinstance(node, SwitchStmt):
            result = arm(node.default_body, enum, seen)
            selector = walk(node.expr, False, seen) if node.expr is not None else None
            for case, body in reversed(node.cases):
                condition = walk(case, False, seen)
                if selector is not None:
                    condition = BinOp(left=selector, op="==", right=condition, loc=case.loc)
                result = Ternary(condition=condition, true_val=arm(body, enum, seen),
                                 false_val=result, loc=node.loc, annotations=node.annotations)
        elif not enum and isinstance(node, (StringLiteral, NumberLiteral, BoolLiteral)):
            result = node
        elif not enum and isinstance(node, BinOp):
            result = replace(node, left=walk(node.left, False, seen),
                             right=walk(node.right, False, seen))
        elif not enum and isinstance(node, UnaryOp):
            result = replace(node, operand=walk(node.operand, False, seen))
        elif not enum and isinstance(node, FuncCall):
            callee = node.callee
            if (isinstance(callee, Identifier) and callee.name == "timestamp"
                    and id(callee) not in prog.refs and callee.name not in prog.funcs):
                # The usual input.time default is a timestamp call. Its
                # existing emitter works before bars only when every argument
                # does too; a series argument or shadowed callee stays out.
                result = replace(
                    node, args=[walk(arg, False, seen) for arg in node.args],
                    kwargs={name: walk(arg, False, seen) for name, arg in node.kwargs.items()})
            else:
                if not fixed_input_call(node):
                    raise _Unresolvable()
                # Keep the purity check even for named scalar inputs. In
                # particular bare input(close) is the live-source overload.
                default = node.args[0] if node.args else node.kwargs.get("defval")
                walk(default, False, seen)
                result = node
        else:
            raise _Unresolvable()
        if enum and isinstance(result, Ternary):
            choice, proven = fold_constant_expression(result.condition, {}, {})
            if proven and isinstance(choice, bool):
                result = result.true_val if choice else result.false_val
        memo[key] = result
        return result

    try:
        return walk(expr, True, frozenset())
    except (_Unresolvable, RecursionError):
        return None


def _children(node):
    for key, value in vars(node).items():
        if key in ("loc", "annotations"):
            continue
        yield value


def _walk(value):
    """Every AST node below ``value``, depth first, in source order."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, ASTNode):
            yield item
            stack.extend(reversed(list(_children(item))))
        elif isinstance(item, (list, tuple)):
            stack.extend(reversed(item))
        elif isinstance(item, dict):
            stack.extend(reversed(list(item.values())))


def replace_nodes(root, swaps: dict[int, ASTNode]) -> None:
    """Put ``swaps[id(node)]`` in the place of each such node (a call's
    argument order too)."""
    def fix(value):
        if isinstance(value, ASTNode):
            if id(value) in swaps:
                return swaps[id(value)]
            for key, item in list(vars(value).items()):
                if key == "loc":
                    continue
                if key == "annotations":
                    order = (item or {}).get("call_arg_order")
                    if isinstance(order, ArgOrder) and any(id(n) in swaps for n in order):
                        item["call_arg_order"] = ArgOrder(swaps.get(id(n), n) for n in order)
                    continue
                new = fix(item)
                if new is not item:
                    setattr(value, key, new)
            return value
        if isinstance(value, list):
            for i, item in enumerate(value):
                new = fix(item)
                if new is not item:
                    value[i] = new
            return value
        if isinstance(value, tuple):
            items = tuple(fix(item) for item in value)
            return items if any(a is not b for a, b in zip(items, value)) else value
        if isinstance(value, dict):
            for key, item in list(value.items()):
                new = fix(item)
                if new is not item:
                    value[key] = new
            return value
        return value

    fix(root)


def context_key(value):
    """A hashable spelling of an AST value, blind to locations."""
    if isinstance(value, ASTNode):
        fields = tuple(
            (key, context_key(item)) for key, item in sorted(vars(value).items())
            if key not in ("loc", "annotations"))
        sources = (value.annotations or {}).get(TIMEFRAME_SOURCES_ANNOTATION)
        if sources is not None:
            fields += ((TIMEFRAME_SOURCES_ANNOTATION, context_key(sources)),)
        return (type(value).__name__,) + fields
    if isinstance(value, (list, tuple)):
        return tuple(context_key(item) for item in value)
    if isinstance(value, dict):
        return tuple(sorted((key, context_key(item)) for key, item in value.items()))
    return value


def _spell(node) -> str:
    """A short Pine spelling of a resolved context value, for messages."""
    if isinstance(node, StringLiteral):
        return f'"{node.value}"'
    if isinstance(node, Identifier):
        return node.name
    if isinstance(node, MemberAccess):
        return f"{_spell(node.object)}.{node.member}"
    if isinstance(node, FuncCall):
        args = [_spell(a) for a in node.args]
        args += [f"{k}={_spell(v)}" for k, v in node.kwargs.items()]
        return f"{_spell(node.callee)}({', '.join(args)})"
    if isinstance(node, NumberLiteral):
        return str(node.value)
    if isinstance(node, BoolLiteral):
        return "true" if node.value else "false"
    if isinstance(node, NaLiteral):
        return "na"
    if isinstance(node, BinOp):
        return f"{_spell(node.left)} {node.op} {_spell(node.right)}"
    if isinstance(node, UnaryOp):
        return f"{node.op} {_spell(node.operand)}" if node.op == "not" else (
            f"{node.op}{_spell(node.operand)}")
    if isinstance(node, Ternary):
        return (f"{_spell(node.condition)} ? {_spell(node.true_val)} : "
                f"{_spell(node.false_val)}")
    if isinstance(node, Subscript):
        return f"{_spell(node.object)}[{_spell(node.index)}]"
    return type(node).__name__


class ScriptIndex:
    """The lexical bindings, helpers and calls of a program."""

    def __init__(self, program: Program, method_bindings: dict | None = None) -> None:
        self.program = program
        self.method_bindings = method_bindings or {}
        targets: dict[int, set[str]] = {}
        for node_id, key in self.method_bindings:
            targets.setdefault(node_id, set()).add(key)
        self.method_targets = {node_id: next(iter(keys)) for node_id, keys in targets.items()
                               if len(keys) == 1}
        self.methods: set[str] = set()
        self.funcs: dict[str, FuncDef | MethodDef] = {}
        # Names defined more than once: Pine overloads a function by its
        # parameters, which this pass does not tell apart.
        self.overloaded: set[str] = set()
        for stmt in program.body:
            if isinstance(stmt, FuncDef):
                if stmt.name in self.funcs:
                    self.overloaded.add(stmt.name)
                self.funcs[stmt.name] = stmt
            elif isinstance(stmt, MethodDef) and self.method_bindings:
                key = self.definition_key(stmt)
                self.methods.add(key)
                if key in self.funcs:
                    self.overloaded.add(key)
                self.funcs.setdefault(key, stmt)
        # Identifier id -> its binding: ("global", name) for an unnested
        # top-level declaration, ("param", func, name), ("local", decl id)
        # for a declaration in a callable or a top-level block, ("bound",
        # node id, name) for a loop variable or a tuple element. Built-ins
        # and callables have none.
        self.refs: dict[int, tuple] = {}
        self.decls: dict[tuple, VarDecl] = {}
        # Declaration (VarDecl, or TupleAssign and name) id -> the binding
        # its name's reads resolve to in its block.
        self.decl_binding: dict[tuple, tuple] = {}
        self.unstable: set[tuple] = set()  # reassigned, var or varip
        self.reassigned: set[tuple] = set()
        self.writes: dict[tuple, list[Assignment]] = {}
        # FuncCall id -> the callable whose body holds it (None: top level).
        self.owner: dict[int, str | None] = {}
        self.calls: dict[str, list[FuncCall]] = {name: [] for name in self.funcs}
        self.call_ids: set[int] = set()  # the calls in ``calls``
        self.requests: dict[str | None, list[FuncCall]] = {}
        self.request_scopes: dict[int, tuple] = {}
        self._index()
        self.dynamic_requests = dynamic_requests_enabled(
            program, {key[1] for key in self.reassigned if key[0] == "global"})
        # Global input call id -> the declaration naming it (its key when
        # untitled).
        self.input_names = input_binding_names(program.body)
        # Every name a top-level statement declares.
        self.program_names = {stmt.name for stmt in program.body
                              if isinstance(stmt, VarDecl) and stmt.name}
        self.program_names.update(name for stmt in program.body
                                  if isinstance(stmt, TupleAssign) for name in stmt.names)

    def _index(self) -> None:
        calls = NamespaceCalls(self.program)
        namespaces: set[int] = set()  # ``input`` of ``input.price(...)``

        def resolve(name: str, scopes) -> tuple | None:
            for scope in reversed(scopes):
                if name in scope:
                    return scope[name]
            return None

        def block(stmts, scopes, owner, binders=None, top=False) -> None:
            scope = dict(binders or {})
            for stmt in stmts:
                if isinstance(stmt, VarDecl) and stmt.name:
                    key = ("global", stmt.name) if top else ("local", id(stmt))
                    scope.setdefault(stmt.name, key)
                    self.decls.setdefault(key, stmt)
                    self.decl_binding[(id(stmt), stmt.name)] = scope[stmt.name]
                    if stmt.is_var or stmt.is_varip:
                        self.unstable.add(key)
                elif isinstance(stmt, TupleAssign):
                    for name in stmt.names:
                        scope.setdefault(
                            name, ("global", name) if top else ("bound", id(stmt), name))
                        self.decl_binding[(id(stmt), name)] = scope[name]
            nested = (*scopes, scope)
            for stmt in stmts:
                walk(stmt, nested, owner)

        def walk(value, scopes, owner) -> None:
            if isinstance(value, (list, tuple)):
                for item in value:
                    walk(item, scopes, owner)
                return
            if isinstance(value, dict):
                for item in value.values():
                    walk(item, scopes, owner)
                return
            if not isinstance(value, ASTNode):
                return
            node = value
            if isinstance(node, Identifier):
                binding = resolve(node.name, scopes)
                if binding is not None and id(node) not in namespaces:
                    self.refs[id(node)] = binding
                return
            if isinstance(node, FuncCall):
                if calls.names_function(node):
                    namespaces.add(id(node.callee.object))
                self.owner[id(node)] = owner
                target = self.call_target(node)
                if (target in self.funcs and (id(node) in self.method_targets
                                             or resolve(target, scopes) is None)):
                    self.calls[target].append(node)
                    self.call_ids.add(id(node))
                if _request_name(node):
                    self.requests.setdefault(owner, []).append(node)
                    self.request_scopes[id(node)] = scopes[1:]
            if isinstance(node, Assignment):
                if isinstance(node.target, Identifier):
                    binding = resolve(node.target.name, scopes)
                    if binding is not None:
                        self.unstable.add(binding)
                        self.reassigned.add(binding)
                        self.writes.setdefault(binding, []).append(node)
            if isinstance(node, (FuncDef, MethodDef)):
                name = self.definition_key(node)
                params = {p: ("param", name if name in self.funcs else node.name, p)
                          for p in node.params}
                block(node.body, scopes, name if name in self.funcs else f"method {node.name}",
                      params)
                return
            if isinstance(node, IfStmt):
                walk(node.condition, scopes, owner)
                block(node.body, scopes, owner)
                block(node.else_body, scopes, owner)
                return
            if isinstance(node, ForStmt):
                walk([node.start, node.end, node.step], scopes, owner)
                block(node.body, scopes, owner, {node.var: ("bound", id(node), node.var)})
                return
            if isinstance(node, ForInStmt):
                walk(node.iterable, scopes, owner)
                names = [node.var] if node.var else list(node.vars or ())
                block(node.body, scopes, owner,
                      {n: ("bound", id(node), n) for n in names})
                return
            if isinstance(node, WhileStmt):
                walk(node.condition, scopes, owner)
                block(node.body, scopes, owner)
                return
            if isinstance(node, SwitchStmt):
                walk(node.expr, scopes, owner)
                for case_expr, body in node.cases:
                    walk(case_expr, scopes, owner)
                    block(body, scopes, owner)
                block(node.default_body, scopes, owner)
                return
            for child in _children(node):
                walk(child, scopes, owner)

        block(self.program.body, (), None, top=True)

    # -- scopes --------------------------------------------------------------

    @staticmethod
    def definition_key(node) -> str:
        return f"{node.type_name}.{node.name}" if isinstance(node, MethodDef) else node.name

    def call_target(self, call: FuncCall) -> str | None:
        if id(call) in self.method_targets:
            return self.method_targets[id(call)]
        return call.callee.name if isinstance(call.callee, Identifier) else None

    def retarget_call(self, call: FuncCall, name: str) -> None:
        if isinstance(call.callee, MemberAccess):
            call.callee = replace(call.callee, member=name.rsplit(".", 1)[-1])
        else:
            call.callee = replace(call.callee, name=name)

    def depends_on_scope(self, expr) -> bool:
        """``expr`` reads a parameter, a local or a bound name."""
        return any(isinstance(n, Identifier) and self.refs.get(id(n), ("global",))[0]
                   in ("param", "local", "bound") for n in _walk(expr))

    def forwards_parameter(self, expr) -> bool:
        """Only nonpersistent locals with no writes forward a parameter unchanged."""
        seen = set()
        while isinstance(expr, Identifier):
            binding = self.refs.get(id(expr))
            if binding is None or binding in self.unstable or binding in seen:
                break
            if binding[0] == "param":
                return True
            if binding[0] != "local":
                break
            seen.add(binding)
            expr = self.decls[binding].value
        return False

    def local_timeframe_selection(self, expr) -> bool:
        """A local value codegen can inventory after lexical analysis.

        Keep the authored argument in its callable's scope. Parameter-derived
        contexts still need this pass's call-path substitution.
        """
        authored = expr
        seen = set()
        while isinstance(expr, Identifier):
            binding = self.refs.get(id(expr))
            if (binding is None or binding[0] != "local" or binding in seen):
                return False
            seen.add(binding)
            expr = self.decls[binding].value
        if not seen:
            return False

        def needs_parameters(value, active=frozenset()):
            for node in _walk(value):
                if not isinstance(node, Identifier):
                    continue
                binding = self.refs.get(id(node))
                if binding is None:
                    continue
                if binding[0] == "param":
                    return True
                if binding[0] == "local" and binding not in active:
                    if needs_parameters(self.decls[binding].value, active | {binding}):
                        return True
                    for write in self.writes.get(binding, ()):
                        if needs_parameters(write.value, active | {binding}):
                            return True
            return False

        if needs_parameters(authored):
            return False
        try:
            self.resolve(authored, None)
        except _Unresolvable:
            return True
        # Preserve the original context substitution for setup-safe aliases.
        return False

    def param_arg(self, func: str, call: FuncCall, param: str):
        """The argument ``call`` binds to ``param`` of ``func`` (its default
        when omitted), or None."""
        fdef = self.funcs[func]
        if func in self.methods:
            index = fdef.params.index(param)
            if index == 0:
                return call.callee.object
            bound = self.method_bindings[(id(call), func)]
            return bound.args_by_param[index - 1]
        if param in call.kwargs:
            return call.kwargs[param]
        index = fdef.params.index(param)
        if index < len(call.args):
            return call.args[index]
        defaults = (fdef.annotations or {}).get("param_defaults") or []
        return defaults[index] if index < len(defaults) else None

    # -- values --------------------------------------------------------------

    def argument_key(self, expr) -> tuple:
        """Keep references to distinct declarations apart, including block locals."""
        return context_key(expr), tuple(
            (self.refs.get(id(node)), self.input_names.get(id(node)))
            for node in _walk(expr) if isinstance(node, (Identifier, FuncCall)))

    def immutable_source(self, expr):
        """Follow aliases and parameters only when every caller supplies one value.

        Callers agree when their actuals agree after each proven condition has
        selected its arm.
        """
        from .codegen.constant_fold import fold_constant_expression

        memo = {}

        def selected(value, active):
            while isinstance(value, Ternary):
                choice, proven = fold_constant_expression(value.condition, {}, {})
                if not proven or not isinstance(choice, bool):
                    break
                value = source(value.true_val if choice else value.false_val, active)
            return value

        def source(value, active):
            if not isinstance(value, Identifier):
                return value
            binding = self.refs.get(id(value))
            if binding is None:
                return value
            if binding in self.unstable or binding in active:
                return None
            if binding in memo:
                return memo[binding]
            active = active | {binding}
            if binding[0] == "param":
                _, func, param = binding
                if func in self.overloaded:
                    return None
                result = None
                for call in self.calls.get(func, ()):
                    arg = selected(source(self.param_arg(func, call, param), active), active)
                    if arg is None or (result is not None
                                       and self.argument_key(result) != self.argument_key(arg)):
                        return None
                    result = arg
            else:
                decl = self.decls.get(binding)
                result = source(decl.value, active) if decl is not None else None
            memo[binding] = result
            return result

        return source(expr, frozenset())

    def resolve(self, expr, env: dict | None, seen: frozenset = frozenset(), *,
                per_bar_timeframe: bool = False):
        """``expr``, read in a scope whose parameters ``env`` binds, as an
        expression of globals, inputs, literals and built-ins.

        A same-symbol per-bar timeframe also carries series reads and user
        calls to codegen's value inventory. Symbol resolution stays strict.
        """
        if isinstance(expr, _LITERALS):
            return expr
        if isinstance(expr, Identifier):
            binding = self.refs.get(id(expr))
            if (not per_bar_timeframe and binding is None
                    and expr.name in _BAR_SERIES):
                raise _Unresolvable(f"it reads '{expr.name}', a series")
            if binding is None or binding[0] == "global":
                return expr
            if binding[0] == "param":
                if env is None or binding[2] not in env:
                    raise _Unresolvable(f"parameter '{binding[2]}' has no argument")
                arg, caller_env = env[binding[2]]
                if arg is None:
                    raise _Unresolvable(f"parameter '{binding[2]}' has no argument")
                return self.resolve(arg, caller_env, seen,
                                    per_bar_timeframe=per_bar_timeframe)
            if binding[0] == "local" and binding not in self.unstable and binding not in seen:
                decl = self.decls[binding]
                if decl.value is not None:
                    return self.resolve(decl.value, env, seen | {binding},
                                        per_bar_timeframe=per_bar_timeframe)
            if (per_bar_timeframe and binding[0] == "local"
                    and binding not in seen):
                writes = self.writes.get(binding, ())
                if all(write.op == ":=" for write in writes):
                    sources = [self.decls[binding].value,
                               *(write.value for write in writes)]
                    resolved = tuple(self.resolve(
                        source, env, seen | {binding}, per_bar_timeframe=True)
                        for source in sources)
                    return replace(expr, annotations={
                        **(expr.annotations or {}),
                        TIMEFRAME_SOURCES_ANNOTATION: resolved})
            raise _Unresolvable(f"'{expr.name}' is not a value fixed before the first bar")
        if isinstance(expr, MemberAccess):
            if (isinstance(expr.object, Identifier)
                    and self.refs.get(id(expr.object), ("global",))[0] == "global"):
                return expr
            raise _Unresolvable(f"'{_spell(expr)}' is not a value fixed before the first bar")
        if isinstance(expr, FuncCall):
            if (not per_bar_timeframe and isinstance(expr.callee, Identifier)
                    and expr.callee.name in self.funcs):
                raise _Unresolvable(f"the user function call {expr.callee.name}(...)")
            if not (isinstance(expr.callee, Identifier) or (
                    isinstance(expr.callee, MemberAccess)
                    and isinstance(expr.callee.object, Identifier)
                    and id(expr.callee.object) not in self.refs)):
                raise _Unresolvable(f"the method call {_spell(expr)}")
            args = [self.resolve(a, env, seen, per_bar_timeframe=per_bar_timeframe)
                    for a in expr.args]
            kwargs = {k: self.resolve(v, env, seen, per_bar_timeframe=per_bar_timeframe)
                      for k, v in expr.kwargs.items()}
            if all(a is b for a, b in zip(args, expr.args)) and all(
                    kwargs[k] is expr.kwargs[k] for k in kwargs):
                return expr
            return replace(expr, args=args, kwargs=kwargs)
        if isinstance(expr, Ternary):
            parts = [self.resolve(p, env, seen, per_bar_timeframe=per_bar_timeframe)
                     for p in (expr.condition, expr.true_val, expr.false_val)]
            if all(a is b for a, b in zip(parts, (expr.condition, expr.true_val,
                                                  expr.false_val))):
                return expr
            return replace(expr, condition=parts[0], true_val=parts[1], false_val=parts[2])
        if isinstance(expr, BinOp):
            left = self.resolve(expr.left, env, seen, per_bar_timeframe=per_bar_timeframe)
            right = self.resolve(expr.right, env, seen, per_bar_timeframe=per_bar_timeframe)
            if left is expr.left and right is expr.right:
                return expr
            return replace(expr, left=left, right=right)
        if isinstance(expr, UnaryOp):
            operand = self.resolve(expr.operand, env, seen,
                                   per_bar_timeframe=per_bar_timeframe)
            return expr if operand is expr.operand else replace(expr, operand=operand)
        if per_bar_timeframe and isinstance(
                expr, (IfStmt, SwitchStmt, ExprStmt, VarDecl, Subscript)):
            # Preserve statement-valued selections and history as authored
            # syntax. Only parameter/local reads are substituted here; value
            # discovery and emission remain codegen's responsibility.
            def part(value):
                if isinstance(value, ASTNode):
                    return self.resolve(value, env, seen, per_bar_timeframe=True)
                if isinstance(value, list):
                    return [part(item) for item in value]
                if isinstance(value, tuple):
                    return tuple(part(item) for item in value)
                return value

            fields = {key: part(value) for key, value in vars(expr).items()
                      if key not in ("loc", "annotations")}
            return replace(expr, **fields)
        raise _Unresolvable(f"a {type(expr).__name__} is not a value fixed before the first bar")

    def resolve_payload(self, expr, env: dict | None, seen: frozenset = frozenset()):
        """A fresh copy of ``expr``, read in a scope whose parameters ``env``
        binds, with each parameter and local replaced by its value: an
        expression of globals, literals and built-ins, bar series and user
        calls included, which a payload recomputes on the requested bars."""
        swaps = {}
        for node in _walk(expr):
            if isinstance(node, FuncCall) and _request_name(node):
                raise _Unresolvable(f"it holds a request.{_request_name(node)} call")
            if not isinstance(node, Identifier):
                continue
            binding = self.refs.get(id(node))
            if binding is None:
                continue
            if binding in self.unstable:
                raise _Unresolvable(f"'{node.name}' is reassigned or declared var")
            if binding[0] == "global":
                continue
            if binding[0] == "param":
                arg, caller_env = (env or {}).get(binding[2], (None, None))
                if arg is None:
                    raise _Unresolvable(f"parameter '{binding[2]}' has no argument")
                swaps[id(node)] = self.resolve_payload(arg, caller_env, seen)
            elif (binding[0] == "local" and binding not in seen
                    and self.decls[binding].value is not None):
                swaps[id(node)] = self.resolve_payload(
                    self.decls[binding].value, env, seen | {binding})
            else:
                raise _Unresolvable(f"'{node.name}' is not a value the requested bars recompute")
        if id(expr) in swaps:
            return swaps[id(expr)]
        memo: dict = {}
        fresh = copy.deepcopy(expr, memo)
        replace_nodes(fresh, {id(memo[key]): value for key, value in swaps.items()})
        for node in _walk(expr):
            if (isinstance(node, Identifier)
                    and self.refs.get(id(node), ("",))[0] == "global"):
                read = memo[id(node)]
                read.annotations = {**(read.annotations or {}), GLOBAL_ANNOTATION: True}
        if sum(1 for _ in _walk(fresh)) > _MAX_PAYLOAD_NODES:
            raise _Unresolvable("its value is too large")
        # An untitled input is keyed by the declaration holding it, which its
        # copy leaves: the copy carries the key as its title.
        for node in _walk(expr):
            name = self.input_names.get(id(node))
            if name is None or "title" in node.kwargs or len(node.args) > 1:
                continue
            call = memo[id(node)]
            title = StringLiteral(value=name)
            call.kwargs = {**call.kwargs, "title": title}
            order = (call.annotations or {}).get("call_arg_order")
            if isinstance(order, ArgOrder):
                call.annotations = {**call.annotations,
                                    "call_arg_order": ArgOrder([*order, title])}
        return fresh

    def registers_timeframe(self, expr, seen: frozenset = frozenset()) -> bool:
        """``expr``, a request's timeframe, has the run's value where
        registration reads it, before the first bar: it reads no bar series,
        and no name the script reassigns or declares ``var`` (there it holds
        its type's default), through globals too."""
        for node in _walk(expr):
            if not isinstance(node, Identifier):
                continue
            binding = self.refs.get(id(node))
            if binding is None and BUILTIN_VARIABLES.get(node.name, PineType.NA) != PineType.NA:
                return False
            if binding is None or binding in seen:
                continue
            if binding[0] != "global" or binding in self.unstable:
                return False
            decl = self.decls.get(binding)
            if decl is not None and decl.value is not None and not self.registers_timeframe(
                    decl.value, seen | {binding}):
                return False
        return True

    def registration_value(self, expr, seen: frozenset = frozenset()) -> bool:
        """``expr`` is a value registration computes before the first bar:
        literals, inputs (TradingView takes constant arguments), the chart's
        own symbol strings, and operators and ternaries over them, read
        through globals never reassigned. A request of another symbol is
        registered with its symbol string and ``ignore_invalid_symbol`` so."""
        if isinstance(expr, (StringLiteral, NumberLiteral, BoolLiteral)):
            return True
        if isinstance(expr, Identifier):
            binding = self.refs.get(id(expr))
            if (binding is None or binding[0] != "global" or binding in self.unstable
                    or binding in seen):
                return False
            decl = self.decls.get(binding)
            return (decl is not None and decl.value is not None
                    and self.registration_value(decl.value, seen | {binding}))
        if isinstance(expr, MemberAccess):
            from .builtin_constants import STRING_CONSTANT_VALUES
            from .codegen.tables import ON_OFF_INHERIT_MAP
            return (isinstance(expr.object, Identifier) and id(expr.object) not in self.refs
                    and ((expr.object.name, expr.member) in _REGISTRATION_MEMBERS
                         or (expr.object.name == "session" and expr.member in ("regular", "extended"))
                         or (expr.object.name == "adjustment"
                             and expr.member in STRING_CONSTANT_VALUES["adjustment"])
                         or (expr.object.name in ("backadjustment", "settlement_as_close")
                             and expr.member in ON_OFF_INHERIT_MAP)
                         or is_chart_symbol(expr)))
        if isinstance(expr, FuncCall):
            if is_ticker_new(expr):
                return all(self.registration_value(arg, seen)
                           for arg in (*expr.args, *expr.kwargs.values()))
            callee = expr.callee
            if isinstance(callee, Identifier):
                return callee.name == "input" and id(callee) not in self.refs
            if not (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                    and id(callee.object) not in self.refs):
                return False
            if callee.object.name == "input":
                return _fixed_input(callee.member)
            if callee.object.name == "ticker" and callee.member in ("inherit", "standard"):
                symbol = ticker_symbol_arg(expr)
                return symbol is not None and self.registration_value(symbol, seen)
            return False
        if isinstance(expr, BinOp):
            return (self.registration_value(expr.left, seen)
                    and self.registration_value(expr.right, seen))
        if isinstance(expr, UnaryOp):
            return self.registration_value(expr.operand, seen)
        if isinstance(expr, Ternary):
            return all(self.registration_value(part, seen)
                       for part in (expr.condition, expr.true_val, expr.false_val))
        return False


def _error(node, message: str, filename: str) -> Diagnostic:
    loc = getattr(node, "loc", None) or SourceLocation(file=filename, line=1, col=1, end_col=1)
    return Diagnostic(level=Level.ERROR, phase=Phase.ANALYZER, location=loc, message=message,
                      hint=("Pass the symbol and timeframe as literals, inputs or globals "
                            "at the helper's call sites."))


def specialize_method_security_payloads(
        program: Program, method_bindings: dict, filename: str = "<input>") -> bool:
    """Bind payload and timeframe parameters along typed method call paths."""
    if not method_bindings:
        return False
    prog = ScriptIndex(program, method_bindings)
    leads = {owner for owner, requests in prog.requests.items() if owner in prog.funcs
             and any(_payload_params(prog, owner, request)
                     or (owner in prog.methods and prog.forwards_parameter(_request_args(request)[1]))
                     for request in requests)}
    changed = True
    while changed:
        callers = {prog.owner[id(call)] for name in leads for call in prog.calls[name]}
        added = (callers & prog.funcs.keys()) - leads
        changed = bool(added)
        leads.update(added)
    if not any(name in leads and prog.calls[name] for name in prog.methods):
        return False
    specialize_security_contexts(program, filename, method_bindings=method_bindings)
    return True


def specialize_security_contexts(program: Program, filename: str = "<input>", *,
                                 method_bindings: dict | None = None) -> Program:
    """Resolve the context of every helper request (module docstring)."""
    while True:
        try:
            return _specialize(program, filename, method_bindings)
        except _FeedFallback as exc:
            # Nothing is rewritten before the plan holds: these requests keep
            # their deferred refusal, and the pass starts over without them.
            from .external_requests import unpin_requests
            unpin_requests(program, exc.reasons)


def _specialize(program: Program, filename: str, method_bindings: dict | None = None) -> Program:
    prog = ScriptIndex(program, method_bindings)
    _mark_unreached(prog, _reached(prog))
    # The requests whose context this pass owns, by helper; those owned for
    # their symbol or timeframe; the payload parameter reads of those owned
    # for their payload.
    owned: dict[str, list[FuncCall]] = {}
    context_owned: set[int] = set()
    payload_reads: dict[int, list[Identifier]] = {}
    # Another symbol's request whose symbol or timeframe reads a name this
    # pass does not resolve (a method's parameter, a block's local) reads no
    # feed: the support checker keeps those, this is its backstop.
    stray = {id(request): "its symbol or timeframe reads a name of a method or a block"
             for owner, requests in prog.requests.items() if owner not in prog.funcs
             for request in requests if _is_feed(request)
             and any(prog.depends_on_scope(arg) for arg in _request_args(request))}
    if stray:
        raise _FeedFallback(stray)
    for owner, requests in prog.requests.items():
        if owner not in prog.funcs:
            continue
        for request in requests:
            symbol, tf = _request_args(request)
            reads = _payload_params(prog, owner, request)
            if owner not in prog.methods and any(
                    value is not None and prog.depends_on_scope(value)
                    for value in (_request_currency(request), request_count(request))):
                context_owned.add(id(request))
            local_selection = (
                not _is_feed(request) and not prog.depends_on_scope(symbol)
                and prog.local_timeframe_selection(tf))
            if (owner not in prog.methods or reads or prog.forwards_parameter(tf)) and (
                    prog.depends_on_scope(symbol) or prog.depends_on_scope(tf)) and (
                    _is_feed(request) or not (local_selection or (
                        _request_name(request) == "security"
                        and _analyzer_resolves(prog, owner, symbol, tf)))):
                context_owned.add(id(request))
            if reads and not _analyzer_binds_payload(prog, owner, request, reads):
                payload_reads[id(request)] = reads
            if id(request) in context_owned or id(request) in payload_reads:
                owned.setdefault(owner, []).append(request)
    while True:
        if not owned:
            return program
        try:
            leads, instances, detail, top = _plan(
                prog, owned, context_owned, payload_reads, filename)
            break
        except _Fallback as exc:
            # These requests keep the earlier lowering of their payload (all
            # of them, should none of these be owned for it).
            dropped = exc.requests & payload_reads.keys()
            for request_id in dropped or list(payload_reads):
                payload_reads.pop(request_id)
            owned = {func: kept for func, requests in owned.items()
                     if (kept := [r for r in requests if id(r) in context_owned
                                  or id(r) in payload_reads])}
    _type_context_params(prog, owned, leads)

    # Every call path keys each request of another symbol this pass owns: the
    # support checker's warning that it reads a feed now holds.
    warnings = []
    for requests in owned.values():
        for request in requests:
            notes = request.annotations or {}
            if _FEED_WARNING_ANNOTATION in notes:
                warnings.append(notes[_FEED_WARNING_ANNOTATION])
                request.annotations = {k: v for k, v in notes.items()
                                       if k != _FEED_WARNING_ANNOTATION}
    if warnings:
        pass_notes = program.annotations = dict(program.annotations or {})
        pass_notes[PASS_WARNINGS_ANNOTATION] = [
            *pass_notes.get(PASS_WARNINGS_ANNOTATION, ()), *warnings]

    # A request no top-level statement reaches never runs: one owned for its
    # context keeps the chart timeframe, and no read of a parameter of its
    # helper warns.
    for func, requests in owned.items():
        if func not in instances:
            for request in requests:
                if id(request) in context_owned:
                    request.annotations = {**(request.annotations or {}),
                                           DEAD_ANNOTATION: True}

    # Name every instance and build its definition: a helper's first
    # signature keeps its own, every other one is a copy of it.
    taken = {n.name for n in _walk(program) if isinstance(n, Identifier)} | set(prog.funcs)
    taken |= {name for n in _walk(program) for name in _declared_names(n)}
    names: dict[tuple, str] = {}
    defs: dict[tuple, tuple[FuncDef | MethodDef, dict | None]] = {}
    new_defs: dict[str, list[FuncDef | MethodDef]] = {}
    for func, sigs in instances.items():
        original = prog.funcs[func]
        for index, signature in enumerate(sigs):
            if index == 0:
                names[signature] = func
                defs[signature] = (original, None)
                continue
            n = index
            while f"{func}__pfctx{n}" in taken:
                n += 1
            names[signature] = f"{func}__pfctx{n}"
            taken.add(names[signature])
            memo: dict = {}
            clone = copy.deepcopy(original, memo)
            clone.name = (names[signature].rsplit(".", 1)[-1]
                          if isinstance(clone, MethodDef) else names[signature])
            _rename_locals(prog, original, memo, names[signature][len(func):], taken)
            defs[signature] = (clone, memo)
            new_defs.setdefault(func, []).append(clone)

    for signature, (fdef, memo) in defs.items():
        info = detail[signature]
        mapped = (lambda node: node) if memo is None else (lambda node, m=memo: m[id(node)])
        for request, values, payload in info["contexts"]:
            target = mapped(request)
            context = {what: _alias_value(prog, value) if what in ("symbol", "currency") else value
                       for (what, _), value in zip(_context_arguments(request), values)}
            target.annotations = {
                **(target.annotations or {}), CONTEXT_ANNOTATION: context}
            if payload:
                values = dict(payload)
                replace_nodes(target, {
                    id(mapped(read)): copy.deepcopy(values[prog.refs[id(read)][2]])
                    for read in payload_reads[id(request)]})
        for call, child in info["kids"]:
            target = mapped(call)
            prog.retarget_call(target, names[child])
    for call, signature in top:
        prog.retarget_call(call, names[signature])

    body = []
    for stmt in program.body:
        body.append(stmt)
        if isinstance(stmt, (FuncDef, MethodDef)):
            body.extend(new_defs.get(prog.definition_key(stmt), ()))
    program.body = body
    return program


def _plan(prog: ScriptIndex, owned: dict, context_owned: set[int],
          payload_reads: dict[int, list], filename: str):
    """The helpers leading to ``owned``, their instances, each instance's
    contexts and child calls, and the top-level calls' instances. Refuses a
    symbol or timeframe no registration can compute; raises ``_Fallback``
    for payloads this pass cannot rewrite."""
    # Every helper whose calls lead to an owned request.
    leads = set(owned)
    changed = True
    while changed:
        changed = False
        for name in prog.funcs:
            if name in leads:
                continue
            if any(prog.owner.get(id(c)) == name for g in leads for c in prog.calls[g]):
                leads.add(name)
                changed = True

    errors: dict[int, Diagnostic] = {}

    def refuse(request: FuncCall, message: str) -> None:
        errors.setdefault(id(request), _error(request, message, filename))

    def payload_only(funcs) -> list[int]:
        return [id(r) for g in funcs for r in owned.get(g, ()) if id(r) not in context_owned]

    context_first = {func: first for func, requests in owned.items()
                     if (first := next((r for r in requests if id(r) in context_owned), None))}
    for func in sorted(leads):
        if func in prog.overloaded:
            problem = "is overloaded, and its overloads' call paths are not told apart"
        else:
            problem = next((f"is called from {owner}, whose calls this pass does not follow"
                            for call in prog.calls[func]
                            if (owner := prog.owner.get(id(call))) is not None
                            and owner not in prog.funcs), None)
        if problem is None:
            continue
        reach = {func} | _reachable(prog, func, leads)
        feeds = {id(r): f"helper '{func}' {problem}"
                 for g in reach for r in owned.get(g, ()) if _is_feed(r)}
        if feeds:
            raise _FeedFallback(feeds)
        # The request a helper leads to, for the message.
        target = context_first.get(func) or next(
            (context_first[g] for g in sorted(context_first) if g in reach), None)
        if target is None:
            dropped = payload_only(reach) or list(payload_reads)
            if dropped:
                raise _Fallback(dropped)
            # ``_reachable`` walks an overloaded helper's last definition.
            target = next(r for requests in owned.values() for r in requests)
        refuse(target, f"request.{_request_name(target)} context: helper '{func}' {problem}")
    if errors:
        raise CompileError(list(errors.values()))

    instances: dict[str, list] = {}   # helper -> distinct signatures, first seen first
    detail: dict[tuple, dict] = {}    # signature -> contexts and child calls

    def instantiate(func: str, env: dict, path: tuple) -> tuple:
        if func in {name for name, _ in path}:
            raise _Unresolvable("the helpers reach it through too many call paths")
        here = path + ((func, env),)
        contexts = []
        for request in owned.get(func, []):
            values = []
            for what, arg in _context_arguments(request):
                chain = " -> ".join(f"{name}()" for name, _ in here)
                try:
                    values.append(prog.resolve(
                        arg, env, per_bar_timeframe=(
                            what == "timeframe" and not _is_feed(request)
                            and prog.dynamic_requests))
                        if arg is not None else None)
                except _Unresolvable as exc:
                    if what == "currency":
                        # Retain an unevaluated target as syntax. Recording it
                        # does not require a new rule about what Pine accepts.
                        values.append(arg)
                        continue
                    if id(request) not in context_owned:
                        raise _Fallback([id(request)]) from exc
                    if _is_feed(request):
                        raise _FeedFallback({id(request): (
                            f"its {what} cannot be resolved before the first bar on the "
                            f"call path {chain}: {exc}")}) from exc
                    refuse(request, f"request.{_request_name(request)} {what} cannot be "
                                    f"resolved before the first bar on the call path "
                                    f"{chain}: {exc}")
                    values.append(None)
                    continue
                if (what == "symbol" and _is_feed(request) and values[-1] is not None
                        and not prog.registration_value(values[-1])):
                    raise _FeedFallback({id(request): (
                        f"its symbol {_spell(values[-1])} on the call path {chain} is not "
                        "a value registration computes before the first bar")})
                if (what == "timeframe" and _is_feed(request) and values[-1] is not None
                        and not prog.registers_timeframe(values[-1])):
                    raise _FeedFallback({id(request): (
                        f"its timeframe {_spell(values[-1])} on the call path {chain} is "
                        "not a value registration computes before the first bar")})
            payload = ()
            if id(request) in payload_reads:
                try:
                    payload = _payload_values(prog, func, request, payload_reads[id(request)],
                                              env)
                except _Unresolvable as exc:
                    raise _Fallback([id(request)]) from exc
            contexts.append((request, tuple(values), payload))
        kids = []
        # Calls in this body share the caller's environment. Resolve each
        # distinct set of bound arguments once, retaining every call site.
        children = {}
        for call in _body_calls(prog, func, leads):
            callee = prog.call_target(call)
            callee_env = {p: (prog.param_arg(callee, call, p), env)
                          for p in prog.funcs[callee].params}
            key = callee, tuple(prog.argument_key(arg) for arg, _ in callee_env.values())
            if key not in children:
                children[key] = instantiate(callee, callee_env, here)
            kids.append((call, children[key]))
        # Child ordinals avoid hashing a nested signature once per path.
        signature = (func, tuple(context_key((v, payload)) for _, v, payload in contexts),
                     tuple(detail[sig]["ordinal"] for _, sig in kids))
        if signature not in detail:
            detail[signature] = {"contexts": contexts, "kids": kids, "ordinal": len(detail)}
            instances.setdefault(func, []).append(signature)
        return signature

    top: list[tuple[FuncCall, tuple]] = []
    try:
        for name in sorted(leads, key=lambda n: prog.program.body.index(prog.funcs[n])):
            for call in prog.calls[name]:
                if prog.owner.get(id(call)) is not None:
                    continue
                env = {p: (prog.param_arg(name, call, p), None)
                       for p in prog.funcs[name].params}
                top.append((call, instantiate(name, env, ())))
    except _Unresolvable as exc:
        feeds = {id(r): str(exc) for requests in owned.values() for r in requests
                 if _is_feed(r)}
        if feeds:
            raise _FeedFallback(feeds) from exc
        if payload_reads:
            raise _Fallback(list(payload_reads)) from exc
        request = next(iter(owned.values()))[0]
        refuse(request, f"request.{_request_name(request)} context: {exc}")
    if errors:
        raise CompileError(list(errors.values()))
    return leads, instances, detail, top


def _declared_names(node) -> list[str]:
    """The names a declaration or a loop binds."""
    if isinstance(node, VarDecl):
        return [node.name] if node.name else []
    if isinstance(node, TupleAssign):
        return list(node.names)
    if isinstance(node, ForStmt):
        return [node.var]
    if isinstance(node, ForInStmt):
        return [node.var] if node.var else list(node.vars or ())
    return []


def _rename_locals(prog: ScriptIndex, original: FuncDef, memo: dict, suffix: str,
                   taken: set[str]) -> None:
    """Give a helper copy's locals and loop variables names of their own
    (``v`` becomes ``v__pfctx1``): the analyzer keeps a callable local's
    history in one buffer per name, which a copy's ``v[1]`` would share with
    the original's, and refuses the script."""
    fresh: dict[tuple, str] = {}

    def rename(binding: tuple, name: str) -> str:
        if name == "_" or binding is None:
            return name
        if binding not in fresh:
            candidate, n = f"{name}{suffix}", 0
            while candidate in taken:
                n += 1
                candidate = f"{name}{suffix}_{n}"
            taken.add(candidate)
            fresh[binding] = candidate
        return fresh[binding]

    for node in _walk(original.body):
        clone = memo[id(node)]
        if isinstance(node, VarDecl) and node.name:
            clone.name = rename(prog.decl_binding.get((id(node), node.name)), node.name)
        elif isinstance(node, TupleAssign):
            clone.names = [rename(prog.decl_binding.get((id(node), name)), name)
                           for name in node.names]
        elif isinstance(node, ForStmt):
            clone.var = rename(("bound", id(node), node.var), node.var)
        elif isinstance(node, ForInStmt):
            if node.var:
                clone.var = rename(("bound", id(node), node.var), node.var)
            else:
                clone.vars = [rename(("bound", id(node), name), name)
                              for name in node.vars or ()]
    for node in _walk(original.body):
        if isinstance(node, Identifier) and prog.refs.get(id(node)) in fresh:
            memo[id(node)].name = fresh[prog.refs[id(node)]]


def _request_origin(request: FuncCall) -> tuple[str, int, int] | None:
    loc = request.loc
    return (loc.file, loc.line, loc.col) if loc is not None else None


def mark_payload_helpers(program: Program, origins: set[tuple[str, int, int]]) -> None:
    """Find the original definitions before any pass renames or copies them."""
    for stmt in program.body:
        if isinstance(stmt, (FuncDef, MethodDef)) and any(
                _request_name(node) and _request_origin(node) in origins
                for node in _walk(stmt.body)):
            stmt.annotations = {**(stmt.annotations or {}), PAYLOAD_HELPER: stmt.name}


def _payload_params(prog: ScriptIndex, func: str, request: FuncCall) -> list[Identifier]:
    """The parameter reads to specialize, with their lexical origin intact."""
    payload = _request_payload(request)
    reads = [node for node in _walk(payload)
             if isinstance(node, Identifier) and prog.refs.get(id(node), ())[:2] == ("param", func)]
    helper = (prog.funcs[func].annotations or {}).get(PAYLOAD_HELPER)
    kind = _request_name(request)
    for read in reads:
        read.annotations = {**(read.annotations or {}),
                            PAYLOAD_PARAMETER: (helper or func, kind, _request_origin(request))}
    # Tuple reads need the same diagnostic, but copying a tuple out of
    # its helper would change the return shape. For lower timeframes keep
    # the existing evaluator whenever it already supplies the read.
    if isinstance(payload, TupleLiteral) or (kind == "security_lower_tf" and not helper):
        return []
    return reads


def _analyzer_binds_payload(prog: ScriptIndex, func: str, request: FuncCall,
                            reads: list[Identifier]) -> bool:
    """The analyzer's lowering binds these payload reads exactly: each is a
    ``ta.*`` length or a history index, every call of ``func`` is at the top
    level and passes each parameter one value, the same spelling, which holds
    no input call (each untitled one has its own key). The analyzer's
    call-site clones for differing symbols or timeframes give every clone the
    first call's length. A helper nothing calls never runs; an overloaded
    one's calls are not told apart, and keep the analyzer's lowering."""
    calls = prog.calls[func]
    if not calls or func in prog.overloaded:
        return True
    if func in prog.methods:
        return False
    if any(prog.owner.get(id(call)) is not None for call in calls):
        return False
    objects, lengths, _ = _payload_positions(prog, request)
    if any(id(read) not in lengths for read in reads):
        return False
    for param in {prog.refs[id(read)][2] for read in reads}:
        args = [prog.param_arg(func, call, param) for call in calls]
        if len({prog.argument_key(arg) for arg in args}) > 1 or any(
                id(node) in prog.input_names for arg in args for node in _walk(arg)):
            return False
    return True


def _payload_positions(prog: ScriptIndex, request: FuncCall) -> tuple[set[int], set[int], set[int]]:
    """The ids of the payload's history objects (``e`` in ``e[1]``), of its
    ``ta.*`` length arguments and history indices -- where every earlier
    build lowered a helper parameter without refusing it -- and of the nodes
    under a builtin call the builder renders on the chart's terms (``nz``,
    ``str.*``, ...) with no ``ta.*`` or user call between them."""
    from .analyzer.tables import TA_PERIOD_ARG

    objects, lengths, rendered = set(), set(), set()

    def visit(value, under: bool) -> None:
        if isinstance(value, (list, tuple)):
            for item in value:
                visit(item, under)
            return
        if isinstance(value, dict):
            for item in value.values():
                visit(item, under)
            return
        if not isinstance(value, ASTNode):
            return
        if under:
            rendered.add(id(value))
        if isinstance(value, Subscript):
            objects.add(id(value.object))
            lengths.add(id(value.index))
        elif isinstance(value, FuncCall):
            callee = value.callee
            space = (callee.object.name if isinstance(callee, MemberAccess)
                     and isinstance(callee.object, Identifier)
                     and id(callee.object) not in prog.refs else None)
            if space == "ta":
                index = TA_PERIOD_ARG.get(callee.member)
                if index is not None and index < len(value.args):
                    lengths.add(id(value.args[index]))
                if "length" in value.kwargs:
                    lengths.add(id(value.kwargs["length"]))
                under = False
            elif isinstance(callee, Identifier) and callee.name in prog.funcs:
                under = False
            elif space != "math":
                under = True
        for child in _children(value):
            visit(child, under)

    visit(_request_payload(request), False)
    return objects, lengths, rendered


# Price and volume series can also stand for an input source. The requested
# bar counter is a value in its own right, not a selectable source.
_SOURCE_SERIES = frozenset({
    "open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4",
})
_VALUE_SERIES = _SOURCE_SERIES | {"bar_index"}
_HISTORY_SERIES = _SOURCE_SERIES
_VALUE_CALLS = frozenset({"nz", "int", "float"})
_CONSTANT_INPUTS = frozenset({"int", "float", "bool", "string"})


class _Lowered:
    """Whether the request builder lowers a payload parameter's value on the
    requested bars in the read's place, never on the chart's terms or into
    C++ that does not compile. It reads a global only when the global is not
    reassigned or ``var`` and its value is itself lowered. A call's argument
    names globals declared before the call, which may follow the helper: the
    copy's read carries ``GLOBAL_ANNOTATION`` (``resolve_payload``), which
    the builder takes for the binding the analyzer cannot give it there. The
    analyzer types such a name a float, so a global declared after the
    helper is put in only when its value is a number or a bool (``_numeric``):
    a later string input typed the request a double, which did not compile."""

    def __init__(self, prog: ScriptIndex, func: str) -> None:
        from .analyzer.tables import TA_TUPLE_RETURNS

        self.prog = prog
        self.tuple_ta = TA_TUPLE_RETURNS
        needs_argument = PAYLOAD_HELPER in (prog.funcs[func].annotations or {})
        self.value_series = _VALUE_SERIES if needs_argument else _SOURCE_SERIES
        # (rule, global name, globals_ok) -> verdict: a global's value is
        # judged once however many reads share it.
        self.memo: dict = {}
        self.declared: dict = {}
        # The globals declared after the helper.
        self.later: set[str] = set()
        helper = prog.program.body.index(prog.funcs[func])
        for index, stmt in enumerate(prog.program.body):
            names = ([stmt.name] if isinstance(stmt, VarDecl) and stmt.name
                     else list(stmt.names) if isinstance(stmt, TupleAssign) else [])
            for name in names:
                if name in self.declared:
                    continue
                self.declared[name] = stmt.value if isinstance(stmt, VarDecl) else None
                if index > helper:
                    self.later.add(name)

    def _global(self, node, seen):
        """A stable global's declared value, else None."""
        if (node.name in seen or self.declared.get(node.name) is None
                or ("global", node.name) in self.prog.unstable):
            return None
        if node.name in self.later and not self._numeric(self.declared[node.name], seen):
            return None
        return self.declared[node.name]

    def _numeric(self, node, seen: frozenset) -> bool:
        """``node`` is a number or a bool: literals, bar series, ``ta.*`` and
        ``math.*`` calls, numeric inputs and ``input.source``, and operators
        and ternaries over them, through stable globals."""
        if isinstance(node, (NumberLiteral, BoolLiteral, NaLiteral)):
            return True
        if isinstance(node, Identifier):
            if node.name in self.prog.program_names:
                value = self.declared.get(node.name)
                return (node.name not in seen and value is not None
                        and ("global", node.name) not in self.prog.unstable
                        and self._numeric(value, seen | {node.name}))
            return node.name in self.value_series
        if isinstance(node, FuncCall):
            kind = self._call(node)
            if kind == "input":
                return node.callee.member in ("int", "float", "bool")
            if kind == "value":
                return bool(node.args) and all(self._numeric(a, seen) for a in node.args)
            if (kind is None and isinstance(node.callee, Identifier)
                    and id(node.callee) not in self.prog.refs
                    and self._inlined_function(node.callee.name)):
                return self._inlined_numeric(node.callee.name)
            return kind in ("ta", "math", "source", "stop")
        if isinstance(node, BinOp):
            return self._numeric(node.left, seen) and self._numeric(node.right, seen)
        if isinstance(node, UnaryOp):
            return self._numeric(node.operand, seen)
        if isinstance(node, Ternary):
            return self._numeric(node.true_val, seen) and self._numeric(node.false_val, seen)
        if isinstance(node, Subscript):
            return self._numeric(node.object, seen)
        return False

    def _call(self, node) -> str | None:
        """``ta``, ``math``, ``input``, ``source`` or ``value`` for a call the
        builder lowers, else None."""
        callee = node.callee
        if (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                and callee.object.name not in self.declared
                and id(callee.object) not in self.prog.refs):
            space, member = callee.object.name, callee.member
            if space == "ta" and member not in self.tuple_ta:
                return "ta"
            if space == "math":
                return "math"
            if space == "input" and member in _CONSTANT_INPUTS:
                return "input"
            if space == "input" and member == "source":
                # The series it selects, read on the requested bars.
                return "source"
            if space == "request" and member == "security" and self._heikinashi_request(node):
                # A request of Heikin-Ashi bars inside the payload: evaluating
                # it stops the run (the codegen's
                # ``_security_nested_heikinashi_request``), so a selection
                # that never takes it reads the requested bars.
                return "stop"
            return None
        if (isinstance(callee, Identifier) and callee.name == "input"
                and callee.name not in self.declared and callee.name not in self.prog.funcs
                and node.args and isinstance(node.args[0], Identifier)
                and node.args[0].name in _SOURCE_SERIES
                and id(node.args[0]) not in self.prog.refs):
            # ``input(close)``, the source overload.
            return "source"
        if (isinstance(callee, Identifier) and callee.name in _VALUE_CALLS
                and callee.name not in self.declared and callee.name not in self.prog.funcs):
            return "value"
        return None

    def _judged(self, rule: str, node, seen, globals_ok, judge) -> bool:
        key = (rule, node.name, globals_ok)
        if key not in self.memo:
            declared = self._global(node, seen)
            self.memo[key] = declared is not None and judge(declared, seen | {node.name})
        return self.memo[key]

    def _heikinashi_request(self, node) -> bool:
        """Use the same transform as request registration for nested reads."""
        symbol, _ = _request_args(node)
        return resolve_ticker(symbol, lambda ref: _alias_value(self.prog, ref)).heikinashi

    def _user_call(self, node, seen: frozenset, globals_ok: bool) -> bool:
        """``node``, a global's value, is a call of a user function the
        builder inlines whole on the requested bar (``_inlined_function``)
        on lowered arguments. The codegen lowers such a global once per
        evaluator, and keeps its history on the requested clock
        (``_security_global_history_value``)."""
        return (isinstance(node, FuncCall) and isinstance(node.callee, Identifier)
                and id(node.callee) not in self.prog.refs
                and self._inlined_function(node.callee.name)
                and all(self.value(a, seen, globals_ok)
                        for a in (*node.args, *node.kwargs.values())))

    def _inlined_function(self, name: str, seen: frozenset = frozenset()) -> bool:
        """``name`` is a user function the builder inlines whole on the
        requested bar: one definition whose body declares plain locals and
        ends in an expression, reading its parameters, its locals, bar series
        and literals through operators, ternaries, single-valued ``ta.*``,
        ``math.*``, ``int`` / ``float`` / ``nz`` and calls of such functions.
        No ``var``, reassignment, branch or loop statement, history read,
        global, request or order."""
        if name in seen or name in self.prog.overloaded or name not in self.prog.funcs:
            return False
        key = ("function", name)
        if key not in self.memo:
            self.memo[key] = False  # a recursive helper is not one
            body = self.prog.funcs[name].body
            ok = bool(body)
            for index, stmt in enumerate(body):
                last = index == len(body) - 1
                if isinstance(stmt, VarDecl) and stmt.name:
                    ok = (not (stmt.is_var or stmt.is_varip)
                          and ("local", id(stmt)) not in self.prog.unstable)
                    expr = stmt.value
                elif last:
                    expr = stmt.expr if isinstance(stmt, ExprStmt) else stmt
                else:
                    ok = False
                if not ok or not self._inlined_expr(name, expr, seen | {name}):
                    ok = False
                    break
            self.memo[key] = ok
        return self.memo[key]

    def _inlined_numeric(self, name: str, node=None, seen: frozenset = frozenset()) -> bool:
        """The result of ``_inlined_function`` ``name`` (or ``node`` in its
        body) is a number or a bool: numeric literals, bar series, ``ta.*``,
        ``math.*``, ``int`` / ``float``, comparisons and logic, arithmetic
        and ternaries over them, its numeric locals and such calls. A
        parameter or a string is not."""
        if node is None:
            if name in seen:
                return False
            last = self.prog.funcs[name].body[-1]
            node = (last.value if isinstance(last, VarDecl)
                    else last.expr if isinstance(last, ExprStmt) else last)
            seen = seen | {name}
        if isinstance(node, (NumberLiteral, BoolLiteral, NaLiteral)):
            return True
        if isinstance(node, Identifier):
            ref = self.prog.refs.get(id(node))
            if ref is None:
                return node.name in self.value_series
            decl = self.prog.decls.get(ref) if ref[0] == "local" else None
            return decl is not None and self._inlined_numeric(name, decl.value, seen)
        if isinstance(node, BinOp):
            if node.op in ("==", "!=", "<", ">", "<=", ">=", "and", "or"):
                return True
            return (self._inlined_numeric(name, node.left, seen)
                    and self._inlined_numeric(name, node.right, seen))
        if isinstance(node, UnaryOp):
            return node.op == "not" or self._inlined_numeric(name, node.operand, seen)
        if isinstance(node, Ternary):
            return (self._inlined_numeric(name, node.true_val, seen)
                    and self._inlined_numeric(name, node.false_val, seen))
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, MemberAccess):
                return True  # ``_inlined_expr`` admits ``ta.*`` and ``math.*`` only
            if callee.name in ("int", "float"):
                return True
            if callee.name == "nz":
                return bool(node.args) and self._inlined_numeric(name, node.args[0], seen)
            return self._inlined_numeric(callee.name, None, seen)
        return False

    def _inlined_expr(self, func: str, node, seen: frozenset) -> bool:
        if isinstance(node, _LITERALS):
            return True
        if isinstance(node, Identifier):
            ref = self.prog.refs.get(id(node))
            if ref is None:
                return node.name in self.value_series
            if ref[0] == "param":
                return ref[1] == func
            return ref[0] == "local" and ref not in self.prog.unstable
        if isinstance(node, BinOp):
            return (self._inlined_expr(func, node.left, seen)
                    and self._inlined_expr(func, node.right, seen))
        if isinstance(node, UnaryOp):
            return self._inlined_expr(func, node.operand, seen)
        if isinstance(node, Ternary):
            return all(self._inlined_expr(func, part, seen)
                       for part in (node.condition, node.true_val, node.false_val))
        if isinstance(node, FuncCall):
            args = (*node.args, *node.kwargs.values())
            callee = node.callee
            if isinstance(callee, Identifier) and id(callee) not in self.prog.refs:
                known = (callee.name in _VALUE_CALLS and callee.name not in self.prog.funcs
                         or self._inlined_function(callee.name, seen))
            elif (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                  and id(callee.object) not in self.prog.refs):
                known = (callee.object.name == "math"
                         or callee.object.name == "ta" and callee.member not in self.tuple_ta)
            else:
                known = False
            return known and all(self._inlined_expr(func, a, seen) for a in args)
        return False

    def value(self, node, seen: frozenset = frozenset(), globals_ok: bool = True) -> bool:
        if isinstance(node, _LITERALS):
            return True
        if isinstance(node, Identifier):
            if node.name in self.prog.program_names:
                return globals_ok and self._judged(
                    "value", node, seen, globals_ok,
                    lambda declared, inner: self.value(declared, inner, globals_ok)
                    or self._user_call(declared, inner, globals_ok))
            return node.name in self.value_series
        if isinstance(node, FuncCall):
            # An input's arguments are constants (TradingView takes const
            # ones): its value is the same on every bar.
            kind = self._call(node)
            return kind in ("input", "source", "stop") or (kind is not None and all(
                self.value(a, seen, globals_ok) for a in (*node.args, *node.kwargs.values())))
        if isinstance(node, BinOp):
            return self.value(node.left, seen, globals_ok) and self.value(
                node.right, seen, globals_ok)
        if isinstance(node, UnaryOp):
            return self.value(node.operand, seen, globals_ok)
        if isinstance(node, Ternary):
            return all(self.value(part, seen, globals_ok)
                       for part in (node.condition, node.true_val, node.false_val))
        if isinstance(node, Subscript):
            return (self.history(node.object, seen, globals_ok)
                    and self.length(node.index, seen))
        return False

    def history(self, node, seen: frozenset = frozenset(), globals_ok: bool = True) -> bool:
        """``node`` is a history object: a series with requested-bar history,
        a ``ta.*`` call (inline, or a global's value), an ``input.source``
        (the series it selects), an inline operator expression. Not a
        literal, ``na``, another history read, or a global holding an
        operator expression."""
        if isinstance(node, Identifier):
            if node.name in self.prog.program_names:
                # A global holding a user call or an operator expression
                # keeps its history on the requested clock
                # (``_security_global_history_value``).
                return globals_ok and self._judged(
                    "history", node, seen, globals_ok,
                    lambda declared, inner: (
                        isinstance(declared, (Identifier, FuncCall))
                        and self.history(declared, inner, globals_ok))
                    or self._user_call(declared, inner, globals_ok)
                    or (isinstance(declared, (BinOp, UnaryOp, Ternary))
                        and self._numeric(declared, inner)
                        and self.value(declared, inner, globals_ok)))
            return node.name in _HISTORY_SERIES
        if isinstance(node, FuncCall):
            kind = self._call(node)
            return kind == "source" or (kind == "ta" and self.value(node, seen, globals_ok))
        if isinstance(node, (BinOp, UnaryOp, Ternary)):
            return self.value(node, seen, globals_ok)
        return False

    def length(self, node, seen: frozenset = frozenset()) -> bool:
        """``node`` is the same on every bar: literals, constant inputs,
        ``math.*`` and operators over them, globals holding them."""
        if isinstance(node, _LITERALS):
            return True
        if isinstance(node, Identifier):
            return node.name in self.prog.program_names and self._judged(
                "length", node, seen, True, self.length)
        if isinstance(node, FuncCall):
            kind = self._call(node)
            return kind == "input" or (kind in ("math", "value") and all(
                self.length(a, seen) for a in (*node.args, *node.kwargs.values())))
        if isinstance(node, BinOp):
            return self.length(node.left, seen) and self.length(node.right, seen)
        if isinstance(node, UnaryOp):
            return self.length(node.operand, seen)
        if isinstance(node, Ternary):
            return all(self.length(part, seen)
                       for part in (node.condition, node.true_val, node.false_val))
        return False


def _payload_values(prog: ScriptIndex, func: str, request: FuncCall, reads: list[Identifier],
                    env: dict) -> tuple:
    """Each parameter ``reads`` reads, with its value on this call path, when
    the builder lowers that value on the requested bars in the place of every
    read of it (``_Lowered``): a history object, a ``ta.*`` length or history
    index, a value -- naming no global under a builtin rendered on the
    chart's terms (``nz(g)`` would read the chart's ``g``)."""
    objects, lengths, rendered = _payload_positions(prog, request)
    lowered = _Lowered(prog, func)
    # Only bindings visible at this request could capture a substituted read.
    shadowing = set().union(*prog.request_scopes[id(request)])
    values = []
    for param in sorted({prog.refs[id(read)][2] for read in reads}):
        arg, caller_env = env.get(param, (None, None))
        if arg is None:
            raise _Unresolvable(f"parameter '{param}' has no argument")
        value = prog.resolve_payload(arg, caller_env)
        for read in (r for r in reads if prog.refs[id(r)][2] == param):
            if id(read) in objects:
                ok = lowered.history(value, globals_ok=id(read) not in rendered)
            elif id(read) in lengths:
                ok = lowered.length(value)
            else:
                ok = lowered.value(value, globals_ok=id(read) not in rendered)
            if not ok:
                raise _Unresolvable(f"the value of '{param}' is not lowered on the requested bars")
        names = {node.name for node in _walk(value) if isinstance(node, Identifier)}
        if names & shadowing:
            raise _Unresolvable(f"'{func}' declares '{sorted(names & shadowing)[0]}'")
        values.append((param, value))
    return tuple(values)


def _alias_value(prog: ScriptIndex, value):
    """``value`` with each global alias replaced by its declared value, so a
    Heikin-Ashi symbol declared after the helper reads as one."""
    seen: set[str] = set()
    while (isinstance(value, Identifier) and value.name not in seen
           and prog.refs.get(id(value), ("global",))[0] == "global"):
        decl = prog.decls.get(("global", value.name))
        if decl is None or decl.value is None or ("global", value.name) in prog.unstable:
            break
        seen.add(value.name)
        value = decl.value
    return value


def _reached(prog: ScriptIndex) -> set[str]:
    """The helpers a top-level statement, or a method, calls, transitively."""
    out: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, calls in prog.calls.items():
            if name not in out and any(
                    (owner := prog.owner.get(id(call))) is None or owner in out
                    or owner not in prog.funcs for call in calls):
                out.add(name)
                changed = True
    return out


def note_uncalled_request(program: Program, owner: str, node: FuncCall, reason: str) -> Diagnostic:
    """Keep checking the whole function for Pine errors before leaving it out."""
    message, _ = render_diagnostic("PF-W1556", {"function": owner, "reason": reason})
    warning = Diagnostic(Level.WARNING, Phase.ANALYZER, node.loc, message)
    notes = program.annotations = dict(program.annotations or {})
    notes.setdefault(OMITTED_REQUESTS, []).append((owner, warning))
    return warning


def omit_request_helpers(program: Program, owners: set[str]) -> None:
    """Drop only the uncalled helpers with a refusal and their callers.

    Follow the reverse edges once. A callee shared with another part of the
    script stays, as does an ordinary uncalled request.security helper.
    """
    index = ScriptIndex(program)
    omitted = set(owners)
    pending = list(owners)
    while pending:
        for call in index.calls[pending.pop()]:
            caller = index.owner[id(call)]
            if caller not in omitted:
                omitted.add(caller)
                pending.append(caller)
    program.body = [stmt for stmt in program.body
                    if not (isinstance(stmt, FuncDef) and stmt.name in omitted)]


def _mark_unreached(prog: ScriptIndex, reached: set[str]) -> None:
    """Mark requests in helpers nothing reaches, and their parameter reads.

    Their evaluators never run and must not lower a payload whose arguments
    have no call-site bindings.
    """
    for owner, requests in prog.requests.items():
        if owner in prog.funcs and owner not in reached:
            for request in requests:
                request.annotations = {**(request.annotations or {}),
                                       DEAD_ANNOTATION: True}
                for read in _payload_params(prog, owner, request):
                    read.annotations = {**(read.annotations or {}),
                                        UNREACHED_ANNOTATION: True}


def _type_context_params(prog: ScriptIndex, owned: dict, leads: set[str]) -> None:
    """Declare ``string`` every untyped helper parameter that carries a
    request's symbol or timeframe as it is -- the request's own argument, or
    passed on whole to such a parameter of another helper. TradingView
    requires a string there; a helper reached only through another helper's
    parameter otherwise defaults the parameter to ``double`` while its
    caller passes a string, which does not compile."""
    carriers: dict[str, set[str]] = {}

    def carried_params(arg, func: str, seen=frozenset()) -> set[str]:
        if isinstance(arg, ExprStmt):
            return carried_params(arg.expr, func, seen)
        binding = prog.refs.get(id(arg)) if isinstance(arg, Identifier) else None
        if binding is not None and binding[0] == "param" and binding[1] == func:
            return {binding[2]}
        if binding is not None and binding[0] == "local" and binding not in seen:
            sources = [prog.decls[binding].value]
            sources.extend(write.value for write in prog.writes.get(binding, ())
                           if write.op == ":=")
            return set().union(*(carried_params(source, func, seen | {binding})
                                 for source in sources))
        if isinstance(arg, Ternary):
            return (carried_params(arg.true_val, func, seen)
                    | carried_params(arg.false_val, func, seen))
        if isinstance(arg, (IfStmt, SwitchStmt)):
            bodies = ((arg.body, arg.else_body) if isinstance(arg, IfStmt)
                      else [body for _, body in arg.cases] + [arg.default_body])
            return set().union(*(carried_params(body[-1], func, seen)
                                 for body in bodies if body))
        # A conversion's operands have their own types. Only values carried
        # unchanged into a string slot inherit its string requirement.
        return set()

    for func, requests in owned.items():
        for request in requests:
            for what, arg in _context_arguments(request):
                if what != "calc_bars_count":  # a number
                    carriers.setdefault(func, set()).update(carried_params(arg, func))
    changed = True
    while changed:
        changed = False
        for func in leads:
            for call in _body_calls(prog, func, leads):
                callee = prog.call_target(call)
                for param in carriers.get(callee, ()):
                    passed = carried_params(prog.param_arg(callee, call, param), func)
                    if passed - carriers.get(func, set()):
                        carriers.setdefault(func, set()).update(passed)
                        changed = True
    for func, params in carriers.items():
        fdef = prog.funcs[func]
        notes = fdef.annotations = dict(fdef.annotations or {})
        hints = list(notes.get("param_type_hints") or [])
        hints += [None] * (len(fdef.params) - len(hints))
        for index, param in enumerate(fdef.params):
            if param in params and not hints[index]:
                hints[index] = "string"
        notes["param_type_hints"] = hints


def _reachable(prog: ScriptIndex, func: str, leads: set[str]) -> set[str]:
    """The helpers ``func``'s body calls, transitively."""
    seen: set[str] = set()
    stack = [func]
    while stack:
        name = stack.pop()
        for call in _body_calls(prog, name, leads):
            callee = prog.call_target(call)
            if callee not in seen:
                seen.add(callee)
                stack.append(callee)
    return seen


def _body_calls(prog: ScriptIndex, func: str, leads: set[str]) -> list[FuncCall]:
    """The calls in ``func``'s body to helpers leading to owned requests, in
    source order."""
    return [node for node in _walk(prog.funcs[func].body)
            if isinstance(node, FuncCall) and prog.call_target(node) in leads
            and prog.owner.get(id(node)) == func
            and id(node) in prog.call_ids]


def _analyzer_resolves(prog: ScriptIndex, func: str, symbol, tf) -> bool:
    """The analyzer's call-site clones serve this request: its symbol and
    timeframe are each a global expression or a bare parameter of ``func``,
    and every call of ``func`` passes a global expression for them."""
    if func in prog.methods:
        return False
    params = []
    for arg in (symbol, tf):
        if arg is None or not prog.depends_on_scope(arg):
            continue
        binding = prog.refs.get(id(arg)) if isinstance(arg, Identifier) else None
        if binding is None or binding[0] != "param" or binding[1] != func:
            return False
        params.append(binding[2])
    fdef = prog.funcs[func]
    for call in prog.calls[func]:
        for param in params:
            index = fdef.params.index(param)
            if param in call.kwargs or index >= len(call.args):
                return False
            if prog.depends_on_scope(call.args[index]):
                return False
            if param == (tf.name if isinstance(tf, Identifier) else None):
                if not prog.registers_timeframe(call.args[index]):
                    return False
    return True


@dataclass(frozen=True)
class SecurityRebindPlan:
    """Shared replay plan for one top-level statement in ``request.security``.

    Both analysis (``_replay_later_store_reads``) and codegen
    (``_emit_security_rebind_stmt``) consume this plan so they agree on
    which statements, control flow and block locals are emitted, which
    expressions they evaluate, and which control statement blocks replay.
    """

    active_stmt_ids: frozenset[int]
    evaluated_exprs: tuple[ASTNode, ...]
    can_replay: bool
    blocker: ASTNode | None
    local_ident_ids: frozenset[int] = frozenset()


def plan_security_rebind_stmt(
    root: ASTNode,
    target_names: set[str] | frozenset[str],
    identifier_binding_scopes: dict[int, str | None],
    series_decl_nodes: set[int] | frozenset[int] = frozenset(),
    allow_control_flow_names: set[str] | frozenset[str] | None = None,
) -> SecurityRebindPlan:
    """Compute which statements under ``root`` replay writes to ``target_names``.

    Top-level declarations, assignments, ``if``, ``switch``, ``for`` and
    ``while`` statements can be replayed together with plain block locals and
    loop ``break``/``continue`` jumps that feed them. ``for...in`` loops,
    tuple declarations, persistent or history-read block locals, and TA calls
    inside loops (or reading block locals) cannot be replayed. When
    ``allow_control_flow_names`` is provided, only targets in that set may
    replay top-level ``switch``, ``for`` and ``while`` statements; writes to
    other targets inside those statements keep their refusal.
    """
    from .analyzer.value_bindings import ValueBindings

    disallowed_cf_targets: frozenset[str] = (
        frozenset()
        if allow_control_flow_names is None
        else frozenset(target_names) - frozenset(allow_control_flow_names)
    )

    def is_global_ident(node: Identifier, env: dict[str, ASTNode]) -> bool:
        if node.name in env:
            return False
        scope = identifier_binding_scopes.get(id(node))
        if scope is not None:
            return scope == "global"
        if (node.annotations or {}).get(GLOBAL_ANNOTATION):
            return True
        return True

    def collect_block_reads(
        stmts,
        env: dict[str, ASTNode],
        out: set[int],
        local_ids: set[int] | None = None,
    ) -> None:
        for stmt in stmts or ():
            if isinstance(stmt, VarDecl):
                collect_local_reads(stmt.value, env, out, local_ids)
                env.pop(stmt.name, None)
            elif isinstance(stmt, TupleAssign):
                collect_local_reads(stmt.value, env, out, local_ids)
                for name in stmt.names:
                    env.pop(name, None)
            elif isinstance(stmt, Assignment):
                collect_local_reads(stmt.value, env, out, local_ids)
                if isinstance(stmt.target, Identifier):
                    if not is_global_ident(stmt.target, env) and stmt.target.name in env:
                        if local_ids is not None:
                            local_ids.add(id(stmt.target))
                        decl = env[stmt.target.name]
                        if isinstance(decl, (VarDecl, TupleAssign)):
                            out.add(id(decl))
                else:
                    collect_local_reads(stmt.target, env, out, local_ids)
            else:
                collect_local_reads(stmt, env, out, local_ids)

    def collect_local_reads(
        expr,
        env: dict[str, ASTNode],
        out: set[int],
        local_ids: set[int] | None = None,
    ) -> None:
        if expr is None or not env:
            return
        if isinstance(expr, Identifier):
            if not is_global_ident(expr, env) and expr.name in env:
                if local_ids is not None:
                    local_ids.add(id(expr))
                decl = env[expr.name]
                if isinstance(decl, (VarDecl, TupleAssign)):
                    out.add(id(decl))
            return
        if isinstance(expr, MemberAccess):
            collect_local_reads(expr.object, env, out, local_ids)
            return
        if isinstance(expr, FuncCall):
            if isinstance(expr.callee, MemberAccess):
                collect_local_reads(expr.callee.object, env, out, local_ids)
            for arg in expr.args:
                collect_local_reads(arg, env, out, local_ids)
            for value in expr.kwargs.values():
                collect_local_reads(value, env, out, local_ids)
            return
        if isinstance(expr, IfStmt):
            collect_local_reads(expr.condition, env, out, local_ids)
            collect_block_reads(expr.body, dict(env), out, local_ids)
            collect_block_reads(expr.else_body, dict(env), out, local_ids)
            return
        if isinstance(expr, SwitchStmt):
            collect_local_reads(expr.expr, env, out, local_ids)
            for case_expr, case_body in expr.cases:
                collect_local_reads(case_expr, env, out, local_ids)
                collect_block_reads(case_body, dict(env), out, local_ids)
            collect_block_reads(expr.default_body, dict(env), out, local_ids)
            return
        if isinstance(expr, ForStmt):
            collect_local_reads(expr.start, env, out, local_ids)
            inner = dict(env)
            if expr.var:
                inner.pop(expr.var, None)
            collect_local_reads(expr.end, inner, out, local_ids)
            collect_local_reads(expr.step, inner, out, local_ids)
            collect_block_reads(expr.body, inner, out, local_ids)
            return
        if isinstance(expr, ForInStmt):
            collect_local_reads(expr.iterable, env, out, local_ids)
            inner = dict(env)
            for name in (expr.vars or ([expr.var] if expr.var else ())):
                inner.pop(name, None)
            collect_block_reads(expr.body, inner, out, local_ids)
            return
        if isinstance(expr, WhileStmt):
            collect_local_reads(expr.condition, env, out, local_ids)
            collect_block_reads(expr.body, dict(env), out, local_ids)
            return
        if isinstance(expr, ASTNode):
            for child in syntax_children(expr):
                collect_local_reads(child, env, out, local_ids)

    def has_unemitted_block_write(
        stmts,
        env: dict[str, ASTNode],
        needed_locals: set[int],
        targets: set[str] | frozenset[str] = target_names,
    ) -> bool:
        for stmt in stmts or ():
            if isinstance(stmt, VarDecl):
                if has_unemitted_write(stmt.value, env, needed_locals, targets):
                    return True
                env[stmt.name] = stmt
            elif isinstance(stmt, TupleAssign):
                if has_unemitted_write(stmt.value, env, needed_locals, targets):
                    return True
                for name in stmt.names:
                    if name != "_":
                        env[name] = stmt
            elif has_unemitted_write(stmt, env, needed_locals, targets):
                return True
        return False

    def has_unemitted_write(
        node,
        env: dict[str, ASTNode],
        needed_locals: set[int],
        targets: set[str] | frozenset[str] = target_names,
    ) -> bool:
        if node is None:
            return False
        if isinstance(node, VarDecl):
            if node is root and node.name in targets:
                return True
            return has_unemitted_write(node.value, env, needed_locals, targets)
        if isinstance(node, TupleAssign):
            if node is root and any(name in targets for name in node.names):
                return True
            return has_unemitted_write(node.value, env, needed_locals, targets)
        if isinstance(node, Assignment):
            target = node.target
            while isinstance(target, (MemberAccess, Subscript)):
                target = target.object
            if isinstance(target, Identifier):
                if is_global_ident(target, env):
                    if target.name in targets:
                        return True
                elif target.name in env and id(env[target.name]) in needed_locals:
                    return True
            return (has_unemitted_write(node.target, env, needed_locals, targets)
                    or has_unemitted_write(node.value, env, needed_locals, targets))
        if isinstance(node, IfStmt):
            return (has_unemitted_write(node.condition, env, needed_locals, targets)
                    or has_unemitted_block_write(node.body, dict(env), needed_locals, targets)
                    or has_unemitted_block_write(node.else_body, dict(env), needed_locals, targets))
        if isinstance(node, SwitchStmt):
            if has_unemitted_write(node.expr, env, needed_locals, targets):
                return True
            for case_expr, case_body in node.cases:
                if (has_unemitted_write(case_expr, env, needed_locals, targets)
                        or has_unemitted_block_write(case_body, dict(env), needed_locals, targets)):
                    return True
            return has_unemitted_block_write(node.default_body, dict(env), needed_locals, targets)
        if isinstance(node, ForStmt):
            if has_unemitted_write(node.start, env, needed_locals, targets):
                return True
            inner = dict(env)
            if node.var:
                inner[node.var] = node
            return (has_unemitted_write(node.end, inner, needed_locals, targets)
                    or has_unemitted_write(node.step, inner, needed_locals, targets)
                    or has_unemitted_block_write(node.body, inner, needed_locals, targets))
        if isinstance(node, ForInStmt):
            if has_unemitted_write(node.iterable, env, needed_locals, targets):
                return True
            inner = dict(env)
            for name in (node.vars or ([node.var] if node.var else ())):
                inner[name] = node
            return has_unemitted_block_write(node.body, inner, needed_locals, targets)
        if isinstance(node, WhileStmt):
            return (has_unemitted_write(node.condition, env, needed_locals, targets)
                    or has_unemitted_block_write(node.body, dict(env), needed_locals, targets))
        if isinstance(node, ASTNode):
            return any(
                has_unemitted_write(child, env, needed_locals, targets)
                for child in syntax_children(node)
            )
        return False

    def is_ta_node(node: ASTNode) -> bool:
        if isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess):
            return isinstance(node.callee.object, Identifier) and node.callee.object.name == "ta"
        if isinstance(node, MemberAccess):
            return isinstance(node.object, Identifier) and node.object.name == "ta"
        return False

    def has_unsupported_ta(expr, env: dict[str, ASTNode], in_loop: bool) -> bool:
        if expr is None:
            return False
        for child, _depth in iter_ast_nodes(expr):
            if is_ta_node(child):
                if in_loop:
                    return True
                if env:
                    reads: set[int] = set()
                    collect_local_reads(child, env, reads)
                    if reads:
                        return True
        return False

    pure_loop_value_namespaces = frozenset(
        {"math", "str", "color", "timeframe", "syminfo"}
    )
    pure_loop_value_builtins = frozenset(
        {"int", "float", "bool", "string", "nz", "na", "fixnan"}
    )

    def expr_has_call(expr, *, pure_ok: bool = False) -> bool:
        if expr is None:
            return False
        for child, _depth in iter_ast_nodes(expr):
            if isinstance(child, FuncCall):
                if not pure_ok:
                    return True
                callee = child.callee
                if isinstance(callee, Identifier) and callee.name in pure_loop_value_builtins:
                    continue
                if isinstance(callee, MemberAccess):
                    namespace = ValueBindings.call_namespace(
                        child, identifier_binding_scopes.get(id(callee.object)),
                    )
                    if namespace in pure_loop_value_namespaces or (namespace, callee.member) in {
                        ("array", "get"), ("array", "size"),
                        ("map", "get"), ("map", "size"), ("map", "contains"),
                    }:
                        continue
                return True
        return False

    def has_unemitted_loop_side_effect(
        stmts, env: dict[str, ASTNode], emitted_ids: set[int],
    ) -> bool:
        for child in stmts or ():
            if isinstance(child, VarDecl):
                # A plan for one writer can omit a pure local initializer
                # that a different writer in the same loop needs.
                if id(child) not in emitted_ids and expr_has_call(child.value, pure_ok=True):
                    return True
                env[child.name] = child
                continue
            if isinstance(child, TupleAssign):
                if id(child) not in emitted_ids and expr_has_call(child.value):
                    return True
                for name in child.names:
                    if name != "_":
                        env[name] = child
                continue
            if isinstance(child, Assignment):
                if id(child) in emitted_ids:
                    continue
                if not isinstance(child.target, Identifier):
                    return True
                if is_global_ident(child.target, env):
                    if expr_has_call(child.value, pure_ok=True):
                        return True
                elif expr_has_call(child.value):
                    return True
                continue
            if isinstance(child, (BreakStmt, ContinueStmt)):
                continue
            if isinstance(child, IfStmt):
                if id(child) not in emitted_ids and expr_has_call(child.condition):
                    return True
                if (has_unemitted_loop_side_effect(child.body, dict(env), emitted_ids)
                        or has_unemitted_loop_side_effect(
                            child.else_body, dict(env), emitted_ids,
                        )):
                    return True
                continue
            if isinstance(child, SwitchStmt):
                if id(child) not in emitted_ids:
                    if (expr_has_call(child.expr)
                            or any(expr_has_call(c) for c, _ in child.cases)):
                        return True
                for _case_expr, case_body in child.cases:
                    if has_unemitted_loop_side_effect(case_body, dict(env), emitted_ids):
                        return True
                if has_unemitted_loop_side_effect(
                    child.default_body, dict(env), emitted_ids,
                ):
                    return True
                continue
            if isinstance(child, ForStmt):
                inner = dict(env)
                if child.var:
                    inner[child.var] = child
                if id(child) not in emitted_ids:
                    if (expr_has_call(child.start)
                            or expr_has_call(child.end)
                            or expr_has_call(child.step)):
                        return True
                if has_unemitted_loop_side_effect(child.body, inner, emitted_ids):
                    return True
                continue
            if isinstance(child, WhileStmt):
                if id(child) not in emitted_ids and expr_has_call(child.condition):
                    return True
                if has_unemitted_loop_side_effect(child.body, dict(env), emitted_ids):
                    return True
                continue
            if isinstance(child, ForInStmt):
                return True
            if id(child) not in emitted_ids:
                return True
        return False

    needed_locals: set[int] = set()
    while True:
        active_ids: set[int] = set()
        eval_exprs: list[ASTNode] = []
        local_ident_ids: set[int] = set()
        active_loops: list[tuple[ASTNode, dict[str, ASTNode]]] = []
        new_needed_locals: set[int] = set(needed_locals)
        can_replay = True
        blocker: ASTNode | None = None

        def record_unreplayable(ctrl: ASTNode | None) -> None:
            nonlocal can_replay, blocker
            can_replay = False
            if blocker is None and ctrl is not None:
                blocker = ctrl

        def visit_expr_active(
            expr, env: dict[str, ASTNode], in_loop: bool, ctrl: ASTNode | None,
        ) -> None:
            if expr is None:
                return
            if has_unsupported_ta(expr, env, in_loop):
                record_unreplayable(ctrl)
                return
            eval_exprs.append(expr)
            collect_local_reads(expr, env, new_needed_locals, local_ident_ids)

        def visit_block(
            stmts,
            env: dict[str, ASTNode],
            in_loop: bool,
            ctrl: ASTNode | None,
            jump_ids: set[int] | None,
            jump_exprs: list[tuple[ASTNode, dict[str, ASTNode]]] | None,
        ) -> tuple[bool, bool]:
            has_w = False
            has_j = False
            for child in stmts or ():
                cw, cj = visit_stmt(child, env, in_loop, ctrl, jump_ids, jump_exprs)
                has_w = has_w or cw
                has_j = has_j or cj
            return has_w, has_j

        def visit_stmt(
            stmt: ASTNode,
            env: dict[str, ASTNode],
            in_loop: bool,
            ctrl: ASTNode | None,
            jump_ids: set[int] | None,
            jump_exprs: list[tuple[ASTNode, dict[str, ASTNode]]] | None,
        ) -> tuple[bool, bool]:
            is_top = stmt is root
            if isinstance(stmt, VarDecl):
                if is_top:
                    if stmt.name in target_names:
                        active_ids.add(id(stmt))
                        visit_expr_active(stmt.value, env, in_loop, ctrl)
                        return True, False
                    if has_unemitted_write(stmt.value, env, needed_locals):
                        record_unreplayable(ctrl)
                    return False, False
                if id(stmt) in needed_locals:
                    if stmt.is_var or stmt.is_varip or id(stmt) in series_decl_nodes:
                        record_unreplayable(ctrl)
                        env[stmt.name] = stmt
                        return False, False
                    active_ids.add(id(stmt))
                    visit_expr_active(stmt.value, env, in_loop, ctrl)
                    env[stmt.name] = stmt
                    return True, False
                if has_unemitted_write(stmt.value, env, needed_locals):
                    record_unreplayable(ctrl)
                env[stmt.name] = stmt
                return False, False

            if isinstance(stmt, TupleAssign):
                if is_top:
                    if (any(name in target_names for name in stmt.names)
                            or has_unemitted_write(stmt.value, env, needed_locals)):
                        record_unreplayable(None)
                    return False, False
                if (id(stmt) in needed_locals
                        or has_unemitted_write(stmt.value, env, needed_locals)):
                    record_unreplayable(ctrl)
                for name in stmt.names:
                    if name != "_":
                        env[name] = stmt
                return False, False

            if isinstance(stmt, Assignment):
                if isinstance(stmt.target, Identifier):
                    if is_top or is_global_ident(stmt.target, env):
                        if stmt.target.name in target_names:
                            active_ids.add(id(stmt))
                            visit_expr_active(stmt.value, env, in_loop, ctrl)
                            return True, False
                        if has_unemitted_write(stmt.value, env, needed_locals):
                            record_unreplayable(ctrl)
                        return False, False
                    decl = env.get(stmt.target.name)
                    if decl is not None and id(decl) in needed_locals:
                        active_ids.add(id(stmt))
                        local_ident_ids.add(id(stmt.target))
                        visit_expr_active(stmt.value, env, in_loop, ctrl)
                        return True, False
                    if has_unemitted_write(stmt.value, env, needed_locals):
                        record_unreplayable(ctrl)
                    return False, False
                if has_unemitted_write(stmt, env, needed_locals):
                    record_unreplayable(ctrl)
                return False, False

            if isinstance(stmt, (BreakStmt, ContinueStmt)):
                if in_loop and jump_ids is not None:
                    jump_ids.add(id(stmt))
                    return False, True
                return False, False

            if isinstance(stmt, IfStmt):
                body_w, body_j = visit_block(
                    stmt.body, dict(env), in_loop, ctrl, jump_ids, jump_exprs,
                )
                else_w, else_j = visit_block(
                    stmt.else_body, dict(env), in_loop, ctrl, jump_ids, jump_exprs,
                )
                if body_w or else_w:
                    active_ids.add(id(stmt))
                    visit_expr_active(stmt.condition, env, in_loop, ctrl)
                    return True, body_j or else_j
                if (body_j or else_j) and in_loop and jump_ids is not None and jump_exprs is not None:
                    jump_ids.add(id(stmt))
                    if stmt.condition is not None:
                        jump_exprs.append((stmt.condition, dict(env)))
                    return False, True
                if has_unemitted_write(stmt.condition, env, needed_locals):
                    record_unreplayable(ctrl)
                return False, False

            if isinstance(stmt, SwitchStmt):
                if disallowed_cf_targets and has_unemitted_write(
                    stmt, env, set(), targets=disallowed_cf_targets,
                ):
                    record_unreplayable(stmt)
                    return False, False
                sw_w = False
                sw_j = False
                for _case_expr, case_body in stmt.cases:
                    cw, cj = visit_block(
                        case_body, dict(env), in_loop, stmt, jump_ids, jump_exprs,
                    )
                    sw_w = sw_w or cw
                    sw_j = sw_j or cj
                dw, dj = visit_block(
                    stmt.default_body, dict(env), in_loop, stmt, jump_ids, jump_exprs,
                )
                sw_w = sw_w or dw
                sw_j = sw_j or dj
                if sw_w:
                    active_ids.add(id(stmt))
                    visit_expr_active(stmt.expr, env, in_loop, stmt)
                    for case_expr, _case_body in stmt.cases:
                        visit_expr_active(case_expr, env, in_loop, stmt)
                    return True, sw_j
                if sw_j and in_loop and jump_ids is not None and jump_exprs is not None:
                    jump_ids.add(id(stmt))
                    if stmt.expr is not None:
                        jump_exprs.append((stmt.expr, dict(env)))
                    for case_expr, _case_body in stmt.cases:
                        if case_expr is not None:
                            jump_exprs.append((case_expr, dict(env)))
                    return False, True
                if (has_unemitted_write(stmt.expr, env, needed_locals)
                        or any(has_unemitted_write(c, env, needed_locals)
                               for c, _ in stmt.cases)):
                    record_unreplayable(stmt)
                return False, False

            if isinstance(stmt, ForStmt):
                if disallowed_cf_targets and has_unemitted_write(
                    stmt, env, set(), targets=disallowed_cf_targets,
                ):
                    record_unreplayable(stmt)
                    return False, False
                body_env = dict(env)
                if stmt.var:
                    body_env[stmt.var] = stmt
                loop_entry_env = dict(body_env)
                loop_jump_ids: set[int] = set()
                loop_jump_exprs: list[tuple[ASTNode, dict[str, ASTNode]]] = []
                body_w, _body_j = visit_block(
                    stmt.body, body_env, True, stmt, loop_jump_ids, loop_jump_exprs,
                )
                if body_w:
                    active_ids.add(id(stmt))
                    active_ids.update(loop_jump_ids)
                    active_loops.append((stmt, loop_entry_env))
                    visit_expr_active(stmt.start, env, in_loop, stmt)
                    visit_expr_active(stmt.end, body_env, True, stmt)
                    visit_expr_active(stmt.step, body_env, in_loop, stmt)
                    for jexpr, jenv in loop_jump_exprs:
                        visit_expr_active(jexpr, jenv, True, stmt)
                    return True, False
                if (has_unemitted_write(stmt.start, env, needed_locals)
                        or has_unemitted_write(stmt.end, body_env, needed_locals)
                        or has_unemitted_write(stmt.step, body_env, needed_locals)):
                    record_unreplayable(stmt)
                return False, False

            if isinstance(stmt, WhileStmt):
                if disallowed_cf_targets and has_unemitted_write(
                    stmt, env, set(), targets=disallowed_cf_targets,
                ):
                    record_unreplayable(stmt)
                    return False, False
                loop_jump_ids = set()
                loop_jump_exprs = []
                body_w, _body_j = visit_block(
                    stmt.body, dict(env), True, stmt, loop_jump_ids, loop_jump_exprs,
                )
                if body_w:
                    active_ids.add(id(stmt))
                    active_ids.update(loop_jump_ids)
                    active_loops.append((stmt, dict(env)))
                    visit_expr_active(stmt.condition, env, True, stmt)
                    for jexpr, jenv in loop_jump_exprs:
                        visit_expr_active(jexpr, jenv, True, stmt)
                    return True, False
                if has_unemitted_write(stmt.condition, env, needed_locals):
                    record_unreplayable(stmt)
                return False, False

            if isinstance(stmt, ForInStmt):
                if has_unemitted_write(stmt, env, needed_locals):
                    record_unreplayable(stmt)
                return False, False

            if has_unemitted_write(stmt, env, needed_locals):
                record_unreplayable(ctrl)
            return False, False

        visit_stmt(root, {}, False, None, None, None)
        if new_needed_locals == needed_locals:
            if can_replay:
                for loop_stmt, loop_env in active_loops:
                    if has_unemitted_loop_side_effect(
                        loop_stmt.body, dict(loop_env), active_ids,
                    ):
                        record_unreplayable(loop_stmt)
                        active_ids.discard(id(loop_stmt))
                        break
            return SecurityRebindPlan(
                active_stmt_ids=frozenset(active_ids),
                evaluated_exprs=tuple(eval_exprs),
                can_replay=can_replay,
                blocker=blocker,
                local_ident_ids=frozenset(local_ident_ids),
            )
        needed_locals = new_needed_locals
