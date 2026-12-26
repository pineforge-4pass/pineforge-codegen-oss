"""One ``request.security`` context per symbol and timeframe reaching a helper.

A request's context -- the symbol and the timeframe it aggregates -- is fixed
before the first bar: ``register_security_eval`` runs before ``on_bar``. When
a helper receives them as parameters, the context is the value of those
parameters on each call path, and a path may pass a parameter on through
further helpers::

    g(sym, tf) => request.security(sym, tf, ta.sma(close, 3))
    h(sym, tf) => g(sym, tf)
    a = h(syminfo.tickerid, tfA)
    b = h(syminfo.tickerid, tfB)

This pass follows each call path from the top level, reading each argument
in its caller's scope. It resolves the request's symbol and timeframe to
expressions of globals, inputs and built-ins that registration can evaluate:

* one context on every path: the request is annotated with it
  (``annotations["pf_security_context"]``, read by the analyzer);
* several: each helper on the paths is copied once per distinct context it
  leads to (``h__pfctx1``, ...), each copy calling the copies of its callees
  that lead to its own contexts, and each request copy annotated with its
  context;
* a same-symbol timeframe may retain chart reads and pure user calls:
  codegen inventories its possible values and selects a registered stream
  at the authored request; local storage stays in its lexical scope;
* a timeframe that no path fixes, such as the variable of a loop, is read where
  the request's line is reached (below) if the script's declarations and calls
  prove it a text. Any other one, and an excessive call graph, of a request of
  the chart's symbol is refused, naming the request, the parameter and the
  path; an unresolved id of the chart's own symbol is not, since the read
  settles which candles it names. Any other request is opened during the run
  then (below).

Each copy has its own payload, so the evaluator for a read is known from
the payload alone. A function or method that no line of the script reaches is
marked dead: its requests never run and keep the chart timeframe.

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
with one value on every path needs no extra copy. An offset can vary by
bar. Where the evaluator cannot read a parameter, the pipeline runs once
more with ``offsets_by_value`` to try whole arguments as offsets too.
Only a value the request builder lowers on the
requested bars in the read's place is put in (``_Lowered``); any other keeps
the earlier lowering at first, never a refusal: a reassigned or ``var`` name, a loop
variable, a name the helper declares, a user call other than a global's
value or a read's whole value the builder inlines whole
(``_inlined_function``), a global declared
after the helper (read on the chart's terms there), a history object other
than a bar or price series, a ``ta.*`` call, an ``input.source``, an inline
operator expression or a global holding a numeric one or such a call, a
global under a builtin rendered on the chart's terms.

Where that earlier lowering refuses the script, reads ``na`` or the chart's
value, or gives calls that pass different values one request, the script is
translated once more (``PayloadNames``): a payload whose value can't be put in
place calls functions made for it (``_RequestFunctions``), which take the
caller's argument as any function a payload calls does, and which run on the
requested bars as lines of the script (``requested_lines``). If that
translation fails, the first answer stands.

A request whose symbol is not the chart's on every path
(``external_requests.SYMBOL_LOWERINGS``) is keyed by its symbol as well, so
this pass owns every one whose symbol or timeframe reaches it through a
helper's parameters::

    f_htfPack(sym, tf) => request.security(sym, tf, f_packConfirmed())
    f_symbolState(sym, tf) => f_htfPack(sym, tf)
    f_tfRegime(sym) => [f_symbolState(sym, mainTf), f_symbolState(sym, confirmTf)]
    [v1, v2] = f_tfRegime(vixSymbol)
    [d1, d2] = f_tfRegime(dxySymbol)

is six contexts. Registration reads a symbol and its timeframe before the
first bar. Calls through methods wait for the analyzer to bind their receivers.
Where only the run knows a value on some call path (a series, a reassigned
name, a user call: ``ScriptIndex.registration_value``), no context is registered.
The request is opened where its line is reached (``OPENED_ANNOTATION``): the
engine is asked for the symbol and timeframe that come there, and each pair
of them keeps bars and state of its own.

The ``currency``, ``gaps`` and ``lookahead`` of a request belong to its
context as well, for any symbol. Registration reads them when it can;
otherwise the request opens where the run knows their values.

A payload may read a local of the function or method that holds its
request::

    lift(_src) =>
        top = ta.highest(_src, 5)
        request.security(syminfo.tickerid, "60", top - _src)

The evaluator is a method of its own, which does not declare ``top``. So the
local's value is written in the place of the read before anything above
(``_write_local_values``), and the payload means what it would mean with that
text in it. This holds for a local that is declared once, never written again
and holds a plain value (a number, bool, string, color or enum member), and
whose history the payload doesn't read where it reads it itself. A history
read on the chart, for example in the choice of timeframe, does not change the
value the request asks for. A ``ta.*`` length or a history index waits for
the second translation: until then the codegen follows the local to its value,
one for every call of the function. Where working one of the values out changes
a list or an object that the script keeps, none of the payload's locals is
written so: their lines run once each, in their order.

Any other name that the function, or a block of the script, declares has its
value from lines above the request. In the second translation they stand in the
function made for the request, which runs them on the requested bars. The
codegen refuses the read of a name that no function can take so
(``SecurityEmitter._security_refuse_local_read``): the counter of a loop. Such a
line can make a request as well. Where a parameter or a name of the function decides
what that one asks for, the pass goes over the made function once more
(``_RequestFunctions.unsettled``).
A ``var`` and a variable with a past are declared for every method of the class;
where no function can take such a one, the request reads the chart's, with a
warning. A variable of the script or of Pine with the same name doesn't stand
for it, nor for a parameter (``SecurityEmitter._security_unread_name``).

A request sees only the lines above its call, and one in a function those above
the call of the function. So the lines of the script that lead to what a payload
reads belong to its context too: where calls of the function stand below
different ones, each of them has a copy of the function (``_placed_requests``).
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import islice

from .ast_nodes import (
    ArgOrder, ASTNode, Assignment, BinOp, BoolLiteral, BreakStmt, ColorLiteral, ContinueStmt,
    EnumDecl, ExprStmt, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt, MemberAccess,
    MethodDef, NaLiteral, NumberLiteral, Program, StrategyDecl, StringLiteral, Subscript,
    SwitchStmt, Ternary, TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from .binding_memo import BindingMemo
from .builtin_constants import constant_value
from .errors import (
    CompileError, Diagnostic, Level, Phase, SourceLocation, _reduce_exception,
)
from .limits import (
    DEFAULT_EXPANSION_LIMIT, MAX_NESTING_DEPTH, MAX_SECURITY_TIMEFRAME_WORK, TimeBudget,
    iter_ast_nodes, syntax_children,
)
from .namespace_calls import NamespaceCalls
from .parser import short_circuits
from .pine_spelling import input_binding_names, is_input_call
from .signatures import (
    BUILTIN_VARIABLES, INPUT_FUNCTIONS, REQUEST_VALUE_FUNCTIONS, SECURITY_LOWER_TF,
    STRATEGY_PARAMS_BY_NAME,
)
from .symbols import PineType, TypeSpec
from .written_types import element_type


CONTEXT_ANNOTATION = "pf_security_context"
DEAD_ANNOTATION = "pf_security_dead"
# On a payload's read of a parameter of a helper no top-level statement
# reaches: the codegen does not warn that it reads na.
UNREACHED_ANNOTATION = "pf_security_unreached"
# On a request that is opened where its line is reached (module docstring):
# only the run knows one or more of its context arguments.
OPENED_ANNOTATION = "pf_request_opened"
# On a request that is only drawn and whose symbol comes out of a name, a
# function or a field: with na in its place the script translates as well, so
# nothing in the request may refuse it (``external_requests.OpenedRequests``).
SPARE_ANNOTATION = "pf_request_spare"
# ``external_requests.LOWERING_ANNOTATION`` and its ``SYMBOL_LOWERINGS``, spelled
# here too: that module imports this one.
_LOWERING_ANNOTATION = "pf_request_lowering"
_SYMBOL_LOWERINGS = frozenset({"feed", "chart", "drawn"})
# On a payload's read of a function's parameter: the function and the request.
# Where the read finds no value, the refusal names them (codegen/visit_expr.py).
PAYLOAD_PARAMETER = "pf_request_parameter"
# On a global's read a payload parameter's value put in a helper's copy:
# the global may be declared after the helper, where the analyzer binds
# no name, and the codegen reads it as the global all the same.
GLOBAL_ANNOTATION = "pf_security_global"
# On a call that changes an array of the script: the name it is called on,
# where the call is one of the lines that a request's copy of the array follows.
ARRAY_WRITE_ANNOTATION = "pf_security_array_write"
# A local cell forwarded as a timeframe: its initializer and plain writes,
# with the enclosing call path's parameters substituted. These are inventory
# sources only; the authored cell still executes in its callable.
TIMEFRAME_SOURCES_ANNOTATION = "pf_security_timeframe_sources"
# On the tuple that a request of an object evaluates: the types of the values
# that are an object's, by their places (``request_objects``).
OBJECT_PARTS_ANNOTATION = "pf_object_parts"
# On a request whose value is worked out by lines of the script
# (``requested_lines``): its expression as the script wrote it. And on each of
# those lines, with the request (``mark_of_steps``) on one that the block holds
# above it or above the call of its function (``_RequestFunctions.steps`` and ``call``).
OWN_LINES_ANNOTATION = "pf_own_lines"
REQUESTED_LINE_ANNOTATION = "pf_requested_line"
# On the call of a function made for one call of the script, whose request runs
# lines above that call: the mark of these lines.
STEPS_ANNOTATION = "pf_steps"
# On a request that nothing but such lines can work out (``request_objects``,
# ``_RequestFunctions.call``).
NEEDS_LINES_ANNOTATION = "pf_needs_lines"
# On a line with which the chart works out what a request asks for: the
# request (``request_key``).
CHART_TURN_ANNOTATION = "pf_chart_turn"
# On a function made for a request (``_RequestFunctions``), and on the call that
# stands for the request's payload: the payload as the script wrote it.
REQUEST_FUNCTION_ANNOTATION = "pf_request_function"
WRITTEN_PAYLOAD_ANNOTATION = "pf_written_payload"
_REQUEST_FUNCS = ("security", "security_lower_tf")
# Nodes a payload parameter's value may hold: a value doubling through nested
# helpers (``h(x) => g(x + x)``) keeps the earlier lowering. A local's value too.
_MAX_PAYLOAD_NODES = 256
# The requests that read a name of their function and that a function made for another
# request takes along: with each of them what is copied can double.
_MAX_LINKED_REQUESTS = 3
# The types of a value that can be written a second time. An object, a
# collection or a drawing is one thing, which a copy would make again.
_PLAIN_TYPES = frozenset({"int", "float", "number", "bool", "string", "color", "plain"})
# The values a history index can follow in a payload.
_HISTORY_VALUES = (Identifier, FuncCall, BinOp, UnaryOp, Ternary)
_BLOCK_VALUES = (IfStmt, SwitchStmt, ForStmt, ForInStmt, WhileStmt)
_LITERALS = (StringLiteral, NumberLiteral, BoolLiteral, NaLiteral, ColorLiteral)
# Other fixed fields registration reads besides the chart identifiers.
_REGISTRATION_MEMBERS = frozenset({
    ("syminfo", "prefix"),
    ("syminfo", "currency"), ("syminfo", "basecurrency"),
    ("strategy", "account_currency"),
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
    "open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4", "ask", "bid",
    "time", "time_close", "time_tradingday", "timenow", "bar_index", "last_bar_index",
})


class _Unresolvable(Exception):
    """A context value no registration can compute."""


class _Fallback(Exception):
    """Requests to leave out of the plan, by default just their payloads."""

    __reduce__ = _reduce_exception

    def __init__(self, requests) -> None:
        super().__init__()
        self.requests = set(requests)


class _AwaitMethods(_Fallback):
    """Both context and payload need the caller's typed method bindings."""


class _Opened(Exception):
    """Requests no registration can compute on some call path (their ids)."""

    __reduce__ = _reduce_exception

    def __init__(self, requests) -> None:
        super().__init__()
        self.requests = set(requests)


class PayloadNames:
    """What becomes of the names that a payload takes from the function or the
    block around its request, where the pass can't write their values in place,
    and which payloads become lines of the script."""

    def __init__(self, *, made: bool = False, runs: frozenset = frozenset(),
                 nested: bool = False, every_bar_alone: bool = False,
                 whole_way: bool = False) -> None:
        # Such a payload calls a function made for it (``_RequestFunctions``).
        self.made = made
        # The requests whose payload becomes a line (``requested_lines``), by
        # ``request_key``; if ``nested``, also a request and the one that its
        # expression makes.
        self.runs = runs
        self.nested = nested
        # The chart works out what a request changes only where every bar makes
        # the request (``requested_lines.write_chart_turns``).
        self.every_bar_alone = every_bar_alone
        # ``ScriptIndex.whole_way``: in the translation for a script that is refused without.
        self.whole_way = whole_way
        self.clear()

    def clear(self, traces=()) -> None:
        # There was such a payload; and one that the lowering without made
        # functions works out with another call's values, without a word.
        self.left = False
        self.wrong = False
        # The expression of a request makes another one.
        self.asks_inside = False
        # Every request of the script, by ``request_key``; and those whose
        # payload takes a name that hides a variable of the script, which is
        # all that the evaluator, a method of the class, knows by it, or gives
        # an object that no evaluator can make (``request_objects``).
        self.requests: set[tuple] = set()
        self.hiding: set[tuple] = set()
        # The requests whose expression changes a list or an object outside of it,
        # with its names, where no line of the chart does the same
        # (``requested_lines.write_chart_turns``).
        self.turnless: list[tuple] = []
        # The calls whose request reads what a line changes, where a function or a loop
        # stands between the two (``requested_lines.changes_unseen``).
        self.unseen: list[tuple] = []
        # The chart works such an expression out in a line that a bar can pass by.
        self.turns_passed_by = False
        # The functions and methods that a trace names, whose definitions stay.
        self.traced = {_callee_name(node) for trace in traces for node in _walk(trace)
                       if isinstance(node, FuncCall)}


def request_key(request) -> tuple:
    """Where the script writes ``request``: the copies of its function share it."""
    loc = request.loc
    return () if loc is None else (loc.file, loc.line, loc.col)


def chart_turn_of(stmt) -> tuple | None:
    """The request whose expression the line ``stmt`` works out on the chart."""
    return (getattr(stmt, "annotations", None) or {}).get(CHART_TURN_ANNOTATION)


def step_of(stmt) -> tuple | None:
    """The mark of the request that alone runs the line ``stmt`` of the script ahead of its
    own line (``mark_of_steps``), None where any other one can run it, too."""
    asked = (getattr(stmt, "annotations", None) or {}).get(REQUESTED_LINE_ANNOTATION)
    return asked if isinstance(asked, tuple) else None


def mark_of_steps(payload, request: tuple) -> tuple:
    """What marks the lines that a request alone runs ahead of its own line, by what it asks
    for and its ``request_key``. The copies of a function share that key, and each of them
    can have such lines of its own."""
    return (getattr(payload, "annotations", None) or {}).get(STEPS_ANNOTATION) or request


def _keyed_by_symbol(request) -> bool:
    """What ``request`` reads depends on its symbol, which registration
    computes before the first bar."""
    notes = request.annotations or {}
    return notes.get(_LOWERING_ANNOTATION) in _SYMBOL_LOWERINGS and OPENED_ANNOTATION not in notes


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
            value = strategy_setting(program, stmt, "dynamic_requests", reassigned_names)
            if value is not None:
                return value is not False
            break
    return STRATEGY_PARAMS_BY_NAME["dynamic_requests"].default


def _fixed_input(member: str) -> bool:
    """An input whose default is constant can be read before the first bar."""
    intrinsic = INPUT_FUNCTIONS.get(member)
    contract = intrinsic.default_contract if intrinsic is not None else None
    return contract is not None and contract.qualifier == "const"


def _callee_name(call: FuncCall) -> str | None:
    """The function or the method that ``call`` names."""
    callee = call.callee
    return callee.member if isinstance(callee, MemberAccess) else getattr(callee, "name", None)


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


def is_ticker_modify(node):
    """A ``ticker.modify`` call that is not lowered as an id without data."""
    return (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
            and isinstance(node.callee.object, Identifier)
            and node.callee.object.name == "ticker" and node.callee.member == "modify"
            and _LOWERING_ANNOTATION not in (node.annotations or {}))


_TICKER_SETTINGS = ("session", "adjustment", "backadjustment", "settlement_as_close")


def bind_ticker_new(node):
    """Bind the required symbol parts and the settings shared by both constructors."""
    from .method_binding import bind_method_call, signature_from_callable

    required = ("tickerid",) if is_ticker_modify(node) else ("prefix", "ticker")
    names = required + _TICKER_SETTINGS
    omitted = NaLiteral()
    signature = signature_from_callable(
        f"ticker.{node.callee.member}", names,
        (None,) * len(required) + (omitted,) * len(_TICKER_SETTINGS))
    bound = bind_method_call(signature, node)
    return {key: arg for key, arg in zip(names, bound.args_by_param) if arg is not omitted}


def chart_ticker_new(index, node):
    """Whether ``ticker.new`` puts the chart's own prefix and ticker together."""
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


def chart_ticker_modify(index, node):
    """Return the equivalent ticker.new arguments for a plain chart id.

    Walk outwards from the last change. Each setting takes its nearest
    explicit value; standard drops everything inside it except the symbol.
    """
    settings = {}
    standard = False
    seen = set()
    while isinstance(node, FuncCall) and id(node) not in seen:
        seen.add(id(node))
        if not (isinstance(node.callee, MemberAccess)
                and isinstance(node.callee.object, Identifier)
                and node.callee.object.name == "ticker"
                and id(node.callee.object) not in index.refs):
            return None
        if node.callee.member == "standard":
            standard = True
            node = index.immutable_source(ticker_symbol_arg(node))
            continue
        if not (is_ticker_modify(node) or chart_ticker_new(index, node)):
            return None
        args = bind_ticker_new(node)
        if not standard:
            for name in _TICKER_SETTINGS:
                # ``na`` asks for no data of its own.
                if name in args and not isinstance(args[name], NaLiteral):
                    settings.setdefault(name, args[name])
        if is_ticker_new(node):
            break
        node = index.immutable_source(args["tickerid"])
    else:
        if not (isinstance(node, MemberAccess) and is_chart_symbol(node)
                and node.member != "ticker" and id(node.object) not in index.refs):
            return None

    def part(name):
        return MemberAccess(object=Identifier(name="syminfo", loc=node.loc),
                            member=name, loc=node.loc)

    return {"prefix": part("prefix"), "ticker": part("ticker"), **settings}


def keeps_chart_id(index, node) -> bool:
    """Whether ``ticker.modify`` gives back the chart's own id as it was: it
    takes that id and asks for no data setting."""
    from .method_binding import MethodBindError

    if not is_ticker_modify(node):
        return False
    try:
        args = chart_ticker_modify(index, node)
    except MethodBindError:
        return False
    return args is not None and args.keys() == {"prefix", "ticker"}


def ticker_symbol_arg(node: FuncCall):
    """The symbol argument of ``ticker.inherit`` / ``standard`` /
    ``heikinashi``: ``ticker.inherit(from_tickerid, symbol)`` names the
    symbol second (a one-argument spelling keeps its only one). ``standard``
    may leave it out, and then stands for the chart's id."""
    if "symbol" in node.kwargs:
        return node.kwargs["symbol"]
    if (isinstance(node.callee, MemberAccess) and node.callee.member == "inherit"
            and len(node.args) > 1):
        return node.args[1]
    if (isinstance(node.callee, MemberAccess) and node.callee.member == "standard"
            and not node.args and not node.kwargs):
        return chart_symbol(node.loc)
    return node.args[0] if node.args else node.kwargs.get("from_tickerid")


def chart_symbol(loc) -> MemberAccess:
    """``syminfo.tickerid``, as if the script had written it at ``loc``."""
    return MemberAccess(object=Identifier(name="syminfo", loc=loc), member="tickerid", loc=loc)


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
            if member == "new" or is_ticker_modify(node):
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


def selection_values(node: IfStmt | SwitchStmt) -> list:
    """What each arm of an ``if`` or a ``switch`` gives: the value of its last
    statement, None where an arm isn't written."""
    arms = ((node.body, node.else_body) if isinstance(node, IfStmt)
            else (*(body for _, body in node.cases), node.default_body))
    last = [arm[-1] if arm else None for arm in arms]
    return [end.expr if isinstance(end, ExprStmt)
            else end.value if isinstance(end, (VarDecl, Assignment)) else end for end in last]


# The candles a request's id can ask for (``ScriptIndex.candles``).
PLAIN_CANDLES = frozenset({"plain"})
HEIKINASHI_CANDLES = frozenset({"heikinashi"})


def builds_heikinashi_id(program: Program) -> bool:
    """Whether the script calls ``ticker.heikinashi`` anywhere."""
    return any(isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
               and node.callee.member == "heikinashi" for node in _walk(program))


def _request_args(node: FuncCall) -> tuple[object, object]:
    symbol = node.args[0] if node.args else node.kwargs.get("symbol")
    tf = node.args[1] if len(node.args) > 1 else node.kwargs.get("timeframe")
    return symbol, tf


def request_parameters(node: FuncCall) -> list[str]:
    """The parameters of request.security or request.security_lower_tf."""
    record = (SECURITY_LOWER_TF if node.callee.member == "security_lower_tf"
              else REQUEST_VALUE_FUNCTIONS["security"])
    return record.param_names


def request_arguments(node: FuncCall) -> tuple:
    """Those of its arguments, in the signature's order, None for one left out."""
    return tuple(node.kwargs.get(name, node.args[i] if i < len(node.args) else None)
                 for i, name in enumerate(request_parameters(node)))


def request_argument(node: FuncCall, name: str):
    """The argument the request gives to one parameter, else None."""
    return request_arguments(node)[request_parameters(node).index(name)]


def requested_whole(spec: TypeSpec | None) -> bool:
    """Whether a request hands over a value of the type ``spec`` whole: an array, a map,
    a matrix or a point of the chart. Any other is a number, a bool, a text or a color."""
    return spec is not None and (
        spec.kind in ("array", "map", "matrix") or spec == TypeSpec.udt("chart.point"))


def _request_currency(node: FuncCall):
    """The currency the request asks its prices in, None without one."""
    return request_argument(node, "currency")


def _context_arguments(node: FuncCall):
    symbol, timeframe = _request_args(node)
    stated = (("currency", _request_currency(node)),
              ("calc_bars_count", request_argument(node, "calc_bars_count")))
    return (("symbol", symbol), ("timeframe", timeframe),
            *(part for part in stated if part[1] is not None))


def _request_payload(node: FuncCall):
    """The expression a request evaluates on the requested bars."""
    return node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")


def asks_for_chart_bars(index: ScriptIndex, node: FuncCall) -> bool:
    """Whether a request asks for the chart's own symbol and timeframe,
    written on the spot, under a name or through a helper's parameter."""
    symbol, timeframe = map(index.immutable_source, _request_args(node))
    if any(isinstance(value, MemberAccess) and id(value.object) in index.refs
           for value in (symbol, timeframe)):
        return False  # A field of one of the script's own objects.
    # An empty text names the chart's own, too.
    return is_chart_symbol(symbol) and (
        timeframe.value == "" if isinstance(timeframe, StringLiteral)
        else isinstance(timeframe, MemberAccess) and timeframe.member == "period"
        and isinstance(timeframe.object, Identifier) and timeframe.object.name == "timeframe")


def asks_for_chart_symbol(index: ScriptIndex, symbol) -> bool:
    """Whether a request's symbol is the chart's own, and its bars the chart's
    kind: not Heikin-Ashi ones."""
    ticker = resolve_ticker(symbol, index.immutable_source)
    source = index.immutable_source(ticker.symbol)
    return (not ticker.heikinashi and is_chart_symbol(source)
            # Not a field of one of the script's own objects.
            and id(getattr(source, "object", None)) not in index.refs)


def can_be_ticker_alone(index: ScriptIndex, symbol) -> bool:
    """Whether a request's symbol can be ``syminfo.ticker``, written there or
    reached through a name, a function, a field, a choice or an input that
    starts as it. TradingView takes its own first choice for such a name."""
    asked, met = [symbol], set()
    while asked:
        for value in index.taken_values(asked.pop(), fields=True):
            if id(value) in met:
                continue
            met.add(id(value))
            if is_input_call(value):
                asked.append(value.args[0] if value.args else value.kwargs.get("defval"))
            elif (isinstance(value, MemberAccess) and value.member == "ticker"
                    and is_chart_symbol(value) and id(value.object) not in index.refs):
                return True
    return False


def timeframe_known_at_start(index: ScriptIndex, timeframe) -> bool:
    """Whether a request's timeframe is a text, an input or the chart's own,
    or one of them that is chosen before the first bar."""
    memo: dict[int, bool] = {}

    def known(value) -> bool:
        source = index.immutable_source(value)
        if id(source) in memo:
            return memo[id(source)]
        memo[id(source)] = False  # For a name that is read in its own value.
        if isinstance(source, Ternary):
            found = (index.registration_value(source.condition)
                     and known(source.true_val) and known(source.false_val))
        else:
            found = index.registration_value(source) or (
                isinstance(source, MemberAccess) and source.member == "period"
                and isinstance(source.object, Identifier) and source.object.name == "timeframe"
                and id(source.object) not in index.refs)
        memo[id(source)] = found
        return found

    return known(timeframe)


def resolve_barmerge_value(prog: ScriptIndex, expr, *allowed: str):
    """The barmerge constant, or selection of constants, ``expr`` fixes.

    A selection whose arms all name one constant is that constant. Return
    None when the proof of :func:`resolve_barmerge_selection` fails. The
    checker and emitter share the rule.
    """
    selection = resolve_barmerge_selection(prog, expr, *allowed)
    return None if selection is None else _one_barmerge_member(selection)


def _one_barmerge_member(selection, reduced: dict | None = None):
    """Reduce every selection whose arms name the same constant to it."""
    if not isinstance(selection, Ternary):
        return selection
    # The reads of one name share its selection: reduce that once.
    reduced = {} if reduced is None else reduced
    if id(selection) not in reduced:
        true_val = _one_barmerge_member(selection.true_val, reduced)
        false_val = _one_barmerge_member(selection.false_val, reduced)
        if (isinstance(true_val, MemberAccess) and isinstance(false_val, MemberAccess)
                and true_val.member == false_val.member):
            result = true_val
        elif true_val is selection.true_val and false_val is selection.false_val:
            result = selection
        else:
            result = replace(selection, true_val=true_val, false_val=false_val)
        reduced[id(selection)] = result
    return reduced[id(selection)]


def _is_short(node) -> bool:
    """``node`` can be gone through part by part: a name that is read twice
    stands in it twice."""
    return next(islice(iter_ast_nodes(node), DEFAULT_EXPANSION_LIMIT, None), None) is None


def resolve_barmerge_selection(prog: ScriptIndex, expr, *allowed: str):
    """Expand a selection of barmerge constants fixed before the first bar.

    The leaves must retain their enum family. Conditions may read literals,
    inputs and fixed chart facts through lexical aliases. A persistent scalar
    binding may expand to a fixed input call whose default passes this same
    proof. Other persistent initializers need their value at the request
    itself. A proven condition selects its arm; every other condition stays,
    even between identical constants, so registration still evaluates it. If, switch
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
                if source is not None and not prog._merge_qualifiers.is_fixed(node, {}):
                    raise _Unresolvable()
            else:
                decl = prog.decls.get(binding)
                if decl is not None and (decl.annotations or {}).get("qualifier") == "series":
                    raise _Unresolvable()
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
        if enum and isinstance(result, Ternary) and _is_short(result.condition):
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
        # A payload's history index takes the caller's value like any other
        # read of a parameter (the module docstring says when).
        self.offsets_by_value = False
        # Set by the pass that copies helpers and writes their arguments out.
        self.budget: TimeBudget | None = None
        # The functions written for requests, in the translation that has them.
        self.made: _RequestFunctions | None = None
        # Whether each request runs the lines above every step of the way to it, with what
        # the requests in them ask for (the docstring of ``requested_lines``).
        self.whole_way = False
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
            elif isinstance(stmt, MethodDef) and method_bindings is not None:
                # An empty result after analysis means no method was called.
                # Its body can still call a helper also used at the top level.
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
        self._registration = BindingMemo()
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
        self._plain: frozenset[str] | None = None
        self._ways = None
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
            # A block knows a name from its declaration on.
            known = scope if top else dict(binders or {})
            nested = (*scopes, known)
            for stmt in stmts:
                walk(stmt, nested, owner)
                if isinstance(stmt, (VarDecl, TupleAssign)):
                    known.update((name, scope[name]) for name in _declared_names(stmt))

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
                    # What it is given can stand in a function that is gone
                    # (``mark_globals``).
                    held = [(node.annotations or {}).get(CONTEXT_ANNOTATION)]
                    for part in held:  # grows on the way
                        for read in _walk(part):
                            notes = read.annotations or {}
                            held.extend(notes.get(TIMEFRAME_SOURCES_ANNOTATION, ()))
                            if GLOBAL_ANNOTATION in notes:
                                self.refs[id(read)] = ("global", read.name)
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

    def calls_every_run_makes(self, *, passes: tuple = ()) -> Iterator[FuncCall]:
        """The calls that no branch, loop body or short-circuited operand lets
        a run pass by, in the script or in a function that is called so. Also
        those that every pass of a loop makes whose kind is among ``passes``. A
        counted loop counts up or down, so any two numbers give it a pass. One
        with a bound of na has none, and then nobody reads what its request
        gives. A loop of another kind can be without a pass."""
        entered = set(self.overloaded)
        pending: list[ASTNode] = [self.program]
        while pending:
            node = pending.pop()
            if isinstance(node, (FuncDef, MethodDef)):
                continue
            if isinstance(node, (IfStmt, Ternary, WhileStmt)):
                reached = [node.condition]
            elif isinstance(node, SwitchStmt):
                reached = [node.expr, *(case for case, _body in node.cases[:1])]
            elif isinstance(node, ForStmt):
                reached = [node.start, node.end, node.step]
            elif isinstance(node, ForInStmt):
                reached = [node.iterable]
            elif isinstance(node, BinOp) and short_circuits(node):
                reached = [node.left]
            else:
                reached = syntax_children(node)
            pending.extend(part for part in reached if part is not None)
            for stmt in node.body if isinstance(node, passes) else ():
                pending.append(stmt)
                if any(isinstance(part, (BreakStmt, ContinueStmt)) for part in _walk(stmt)):
                    break  # A pass can end here.
            if isinstance(node, FuncCall):
                yield node
                target = self.call_target(node)
                if id(node) in self.call_ids and target not in entered:
                    entered.add(target)
                    pending.extend(reversed(self.funcs[target].body))

    def retarget_call(self, call: FuncCall, name: str) -> None:
        if isinstance(call.callee, MemberAccess):
            call.callee = replace(call.callee, member=name.rsplit(".", 1)[-1])
        else:
            call.callee = replace(call.callee, name=name)
        method = self.method_targets.get(id(call))
        if method is not None and method != name:
            # What the analysis found out about the call goes with its new name.
            self.method_bindings[id(call), name] = self.method_bindings.pop((id(call), method))
            self.method_targets[id(call)] = name

    def depends_on_scope(self, expr) -> bool:
        """``expr`` reads a parameter, a local or a bound name."""
        return bool(self.scope_names(expr))

    def scope_names(self, expr, kinds=("param", "local", "bound")) -> list[Identifier]:
        """The names in ``expr`` that are a parameter, a local or a bound name."""
        return [node for node in _walk(expr) if isinstance(node, Identifier)
                and self.refs.get(id(node), ("global",))[0] in kinds]

    def own_names(self, expr) -> list[Identifier]:
        """The names in ``expr`` that the function or the block around it
        declares in one of its lines."""
        return self.scope_names(expr, ("local", "bound"))

    def own_value(self, node: Identifier) -> tuple[bool, ASTNode | None]:
        """Whether a function or a block declares the name ``node``, and what
        the declaration gives it.

        Such a name is none of the script's variables, whatever they are
        called. It has no value here where only the run knows it: a call, a
        loop or a tuple gives it, or another line writes it."""
        binding = self.refs.get(id(node), ("global",))
        if binding[0] == "global" or GLOBAL_ANNOTATION in (node.annotations or {}):
            return False, None
        declaration = None if binding in self.unstable else self.decls.get(binding)
        return True, None if declaration is None else declaration.value

    def declared(self, node) -> set[tuple]:
        """The bindings of the names that ``node`` itself declares."""
        return {self.decl_binding.get((id(node), name), ("bound", id(node), name))
                for name in _declared_names(node)}

    @cached_property
    def named(self) -> dict[str, list[FuncDef | MethodDef]]:
        """The functions and methods of the script by the name in their calls."""
        named: dict[str, list[FuncDef | MethodDef]] = {}
        for stmt in self.program.body:
            if isinstance(stmt, (FuncDef, MethodDef)):
                named.setdefault(stmt.name, []).append(stmt)
        return named

    @cached_property
    def _types(self):
        from .function_overloads import _CallTypes

        return _CallTypes(self.program, None)

    def is_plain(self, value) -> bool:
        """Whether ``value`` is a number, a bool, a string, a color or an enum
        member: no call changes what a name of such a value holds."""
        if self._plain is None:
            self._plain = _PLAIN_TYPES | {
                node.name for node in self.program.body if isinstance(node, EnumDecl)}
        return self._types.type_of(value) in self._plain

    def type_of(self, value) -> str | None:
        """The type that the script's declarations and calls prove for ``value``."""
        return self._types.type_of(value)

    def part_type_of(self, value, index: int) -> str | None:
        """``type_of`` for one part of the tuple ``value``."""
        return self._types._item_type(value, index)

    def holds_plain(self, value) -> bool:
        """Whether ``value`` is a collection or an object of plain values alone:
        a copy of it shares nothing with it."""
        kind = self.type_of(value)
        fields = self._types._fields.get(kind)
        inside = [element_type(kind)] if fields is None else fields.values()
        return self.is_plain(value) or all(item in self._plain for item in inside)

    def is_text(self, value) -> bool:
        """Whether the script's declarations and calls prove ``value`` a text.
        The type that a local is declared with doesn't tell what it is given."""
        found = {self._types.type_of(value)}
        while (binding := self.refs.get(id(value))) is not None and binding[0] == "local":
            value = self.decls[binding].value
            found.add(self._types.type_of(value))
        return found - {"na"} == {"string"}

    def ways(self):
        """How the statements of the script lead to its functions."""
        from .requested_lines import _Ways

        if self._ways is None:
            self._ways = _Ways(self)
        return self._ways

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

        inspected = set()

        def needs_parameters(value):
            for node in _walk(value):
                if not isinstance(node, Identifier):
                    continue
                binding = self.refs.get(id(node))
                if binding is None:
                    continue
                if binding[0] == "param":
                    return True
                if binding[0] == "local" and binding not in inspected:
                    inspected.add(binding)
                    if needs_parameters(self.decls[binding].value):
                        return True
                    for write in self.writes.get(binding, ()):
                        if needs_parameters(write.value):
                            return True
                        # A parameter can select the write without appearing
                        # in the text on its right side.
                        for condition, _ in self._local_writes[1].get(id(write), ()):
                            if condition is not None and needs_parameters(condition):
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
        """Keep distinct declarations and reads separated by a write apart."""
        return context_key(expr), tuple(
            (self.refs.get(id(node)), self.input_names.get(id(node)), self._write_position(node))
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

    def with_values(self, expr):
        """``expr`` with the value of each name that a block or a function declares
        in the name's place, or as it is where one of them has no one value."""
        try:
            return self.resolve(expr, None)
        except _Unresolvable:
            return expr

    def _held_values(self, binding: tuple) -> list | None:
        """Every expression a name can take its value from, or None where this
        index can't tell."""
        writes = [write.value for write in self.writes.get(binding, ())]
        if binding[0] == "param":
            _, func, param = binding
            if func not in self.funcs or func in self.overloaded:
                return None
            return [*(self.param_arg(func, call, param) for call in self.calls[func]), *writes]
        decl = self.decls.get(binding)
        return None if decl is None else [decl.value, *writes]

    def candles(self, expr, own: frozenset[str] = PLAIN_CANDLES) -> frozenset[str]:
        """The candles the id ``expr`` can ask for: ``PLAIN_CANDLES``,
        ``HEIKINASHI_CANDLES`` or, where only the run can tell, both. ``own``
        are those of the bars it is read on: ``syminfo.tickerid`` is their id,
        and an empty one stands for it.

        Every value a name can hold counts (its declaration, each later write
        and, for a parameter, each call's argument), and so does every arm of
        a choice. A value that can't be followed can ask for either.
        """
        from .analyzer.value_bindings import ValueBindings

        found: set[str] = set()
        seen: set[tuple] = set()
        pending = [expr]
        while pending:
            node = pending.pop()
            if isinstance(node, Identifier):
                binding = self.refs.get(id(node))
                if binding is None and ("global", node.name) in self.decls:
                    binding = ("global", node.name)  # a read a pass has copied
                if binding is None:
                    found |= PLAIN_CANDLES
                elif binding not in seen:
                    seen.add(binding)
                    values = self._held_values(binding)
                    if values is None:
                        return PLAIN_CANDLES | HEIKINASHI_CANDLES
                    pending.extend(values)
            elif isinstance(node, Ternary):
                pending.extend((node.true_val, node.false_val))
            elif isinstance(node, (IfStmt, SwitchStmt)):
                # An arm that isn't there gives na, no Heikin-Ashi id.
                pending.extend(selection_values(node))
            elif isinstance(node, BinOp):
                pending.extend((node.left, node.right))
            elif isinstance(node, Subscript):
                pending.extend((node.object, None))  # na before the first bar
            elif isinstance(node, StringLiteral) and not node.value:
                found |= own
            elif is_input_call(node):
                found |= PLAIN_CANDLES | own  # The user can leave it empty.
            elif node is None or isinstance(node, _LITERALS):
                found |= PLAIN_CANDLES
            elif isinstance(node, MemberAccess):
                if ValueBindings.namespace_name(node.object) != "syminfo":
                    return PLAIN_CANDLES | HEIKINASHI_CANDLES
                found |= own if node.member == "tickerid" else PLAIN_CANDLES
            else:
                callee = node.callee if isinstance(node, FuncCall) else None
                space = (ValueBindings.namespace_name(callee.object)
                         if isinstance(callee, MemberAccess) else None)
                if space == "ticker" and callee.member == "heikinashi":
                    found |= HEIKINASHI_CANDLES
                elif space == "ticker" and callee.member == "inherit":
                    pending.append(node.args[0] if node.args
                                   else node.kwargs.get("from_tickerid"))
                elif space == "ticker":
                    found |= PLAIN_CANDLES
                elif space == "str":
                    pending.extend((*node.args, *node.kwargs.values()))
                else:
                    return PLAIN_CANDLES | HEIKINASHI_CANDLES
        return frozenset(found) or PLAIN_CANDLES

    @cached_property
    def _merge_qualifiers(self):
        from .analyzer.qualifiers import MergeQualifiers

        return MergeQualifiers(self)

    def simple_merge_members(self, expr, family: str) -> set[str]:
        """Possible results of a simple merge value, empty for an invalid one.

        The qualifier follows the controls as well as the results. Only the
        results have to belong to the enum, including every selection arm.
        """
        if not self._merge_qualifiers.is_fixed(expr, {}):
            return set()
        qualifiers = self._merge_qualifiers
        memo = {}

        def results(node, environment):
            if node is None:
                return frozenset()
            key = id(node), tuple(environment.items())
            if key in memo:
                return memo[key]
            memo[key] = frozenset()  # recursive result
            binding = qualifiers.bindings.get(id(node))
            if binding in environment:
                members = environment[binding]
            elif isinstance(node, FuncCall):
                call = qualifiers.result_call(node)
                if call is None or not call[0].body:
                    return frozenset()
                definition, arguments = call
                # Keep only each argument's result group. Identical bindings
                # share the walk even through a diamond of forwarding calls.
                local = {(id(definition), name): results(arg, environment)
                         for name, arg in zip(definition.params, arguments)}
                members = results(definition.body[-1], local)
            elif isinstance(node, MemberAccess):
                if not (isinstance(node.object, Identifier) and node.object.name == "barmerge"
                        and id(node.object) not in self.refs
                        and node.member in (f"{family}_on", f"{family}_off")):
                    return frozenset()
                members = frozenset((node.member,))
            else:
                # Unlike a symbol inventory, a missing arm is not optional.
                arms = [results(value, environment) for value in self._taken_over(node) or ()]
                if not arms or not all(arms):
                    return frozenset()
                members = frozenset().union(*arms)
            memo[key] = members
            return members

        return set(results(expr, {}))

    def taken_values(self, node, *, fields: bool = False) -> list:
        """The values of their own that ``node``, a request's symbol,
        timeframe or currency, can be, each once. With ``fields`` these are
        also the ones that a field of the script's own types can hold."""
        return [value for value, taken in self._way([node], fields) if taken is None]

    def _way(self, nodes: list, fields: bool) -> Iterator[tuple[ASTNode, list | None]]:
        """Every expression that a value of ``nodes`` comes through, each once,
        with the values one of which it is; None for a value of its own."""
        seen: set[int] = set()
        pending = nodes[::-1]
        while pending:
            node = pending.pop()
            if node is None or id(node) in seen:
                continue
            seen.add(id(node))
            values = self._taken_over(node)
            if values is None and fields and (read := self.field_read(node)) is not None:
                values = self._given_fields.get(read, [])
            yield node, values
            pending += reversed(values or ())

    def _taken_over(self, node) -> list | None:
        """The values one of which ``node`` is; None for a value of its own."""
        if isinstance(node, Identifier):
            binding = self.refs.get(id(node))
            return None if binding is None else self._held_values(binding)
        if isinstance(node, Ternary):
            return [node.true_val, node.false_val]
        if isinstance(node, (IfStmt, SwitchStmt)):
            return selection_values(node)
        if isinstance(node, (ExprStmt, VarDecl, Assignment)):
            return [node.expr if isinstance(node, ExprStmt) else node.value]
        if isinstance(node, Subscript):
            return [node.object]
        if id(node) in self.call_ids and self.call_target(node) not in self.overloaded:
            return [self.funcs[self.call_target(node)].body[-1]]
        # ``ticker.inherit`` and its kin hand their symbol on. An id of another
        # type of chart is a symbol of its own.
        symbol = resolve_ticker(node).symbol
        return None if symbol is node else [symbol]

    def field_read(self, node) -> tuple[str, str] | None:
        """The type and the field that ``node`` reads, if that is a field of an
        object of the script's own types."""
        if not isinstance(node, MemberAccess) or (
                isinstance(node.object, Identifier) and id(node.object) not in self.refs):
            return None
        owner = self.type_of(node.object)
        return (owner, node.member) if node.member in self._types._fields.get(owner, ()) else None

    @cached_property
    def _given_fields(self) -> dict[tuple[str, str], list]:
        """What the script gives each field of its own types: in every
        ``new()``, there also by its default or as na, and in every line that
        writes the field."""
        declared = {node.name: node.fields for node in self.program.body
                    if isinstance(node, TypeDecl)}
        given: dict[tuple[str, str], list] = {}
        for node in _walk(self.program):
            if isinstance(node, Assignment):
                if (written := self.field_read(node.target)) is not None:
                    given.setdefault(written, []).append(node.value)
            elif (isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                  and node.callee.member == "new" and isinstance(node.callee.object, Identifier)
                  and id(node.callee.object) not in self.refs):
                name = node.callee.object.name
                for place, item in enumerate(declared.get(name, ())):
                    value = (node.args[place] if place < len(node.args)
                             else node.kwargs.get(item.name, item.default))
                    given.setdefault((name, item.name), []).append(
                        NaLiteral(loc=node.loc) if value is None else value)
        return given

    @cached_property
    def _setup_constants(self):
        from .codegen.constant_values import ConstantResolver

        return ConstantResolver(self.program)

    @cached_property
    def _argument_type(self):
        """Numeric inference after parameters and function locals are substituted."""
        from .loop_types import LoopTypeSources, argument_value_query

        bindings = {read: (id(decl), decl.name) for read, key in self.refs.items()
                    if (decl := self.decls.get(key)) is not None}
        return argument_value_query(LoopTypeSources(self.program), bindings, {})

    @cached_property
    def _local_writes(self):
        """For each read, how many writes precede it, and what guards each write.

        A write takes effect *after* its right side is read. Keep the original
        nodes so each name still refers to its own declaration. A loop or
        switch is not a sequence of writes we can replay at registration.
        """
        counts = {}
        guards = {}
        position = {}

        def visit(node, path):
            if isinstance(node, Identifier):
                binding = self.refs.get(id(node))
                if binding in self.writes and binding[0] == "local":
                    counts[id(node)] = position.get(binding, 0)
                return
            if isinstance(node, IfStmt):
                visit(node.condition, path)
                for taken, body in ((True, node.body), (False, node.else_body)):
                    for stmt in body:
                        visit(stmt, (*path, (node.condition, taken)))
                return
            if isinstance(node, (ForStmt, ForInStmt, WhileStmt, SwitchStmt)):
                path = (*path, (None, False))
            for child in reversed(list(syntax_children(node))):
                visit(child, path)
            if isinstance(node, Assignment) and isinstance(node.target, Identifier):
                binding = self.refs.get(id(node.target))
                if binding is not None and binding[0] == "local":
                    guards[id(node)] = path
                    position[binding] = position.get(binding, 0) + 1

        for func in self.funcs.values():
            for stmt in func.body:
                visit(stmt, ())
        return counts, guards

    @cached_property
    def _local_values(self):
        # The same declaration can be reached with different arguments.
        return {}

    def _written_value(self, expr, binding, env, seen):
        """The local's value at this use, if registration can compute it."""
        counts, guards = self._local_writes
        count = counts.get(id(expr))
        decl = self.decls[binding]
        version = (binding, count)
        if (count is None or decl.is_var or decl.is_varip or version in seen
                or len(seen) >= MAX_NESTING_DEPTH):
            raise _Unresolvable()

        def fixed(node):
            value = self.resolve(node, env, seen | {version})
            if not self.registration_value(value):
                raise _Unresolvable()
            return value

        # Keep the environment alive with its key. A self-read on the right
        # of := uses the preceding entry without replaying the whole prefix.
        _, values = self._local_values.setdefault((binding, id(env)), (env, []))
        if not values:
            values.append(fixed(decl.value))
        for write in self.writes[binding][len(values) - 1:count]:
            value = values[-1]
            conditions = []
            for condition, taken in guards[id(write)]:
                if condition is None:
                    raise _Unresolvable()
                test = fixed(condition)
                choice = self._setup_constants.expression(test, contract="held")
                if choice is not None and choice.pine_type == PineType.BOOL:
                    if choice.value != taken:
                        break
                else:
                    conditions.append((test, taken))
            else:
                assigned = fixed(write.value)
                if write.op == "+=":
                    assigned = BinOp(left=value, op="+", right=assigned, loc=write.loc)
                elif write.op != ":=":
                    raise _Unresolvable()
                # The condition can be an input. Preserve the choice for
                # registration rather than folding the input's default.
                for test, taken in reversed(conditions):
                    assigned = Ternary(condition=test, true_val=assigned if taken else value,
                                       false_val=value if taken else assigned, loc=write.loc)
                value = assigned
            values.append(value)
        value = values[count]
        # An append behind a choice can put the previous value in both arms.
        # Bound the expanded syntax before handing it to the context planner.
        for steps, (_, depth) in enumerate(iter_ast_nodes(value), 1):
            if steps > MAX_SECURITY_TIMEFRAME_WORK or depth > MAX_NESTING_DEPTH:
                raise _Unresolvable()
        return value

    def _write_position(self, node):
        """Which version of a local this argument hands to the next call."""
        binding = self.refs.get(id(node))
        if binding in self.writes and binding[0] == "local":
            return self._local_writes[0].get(id(node))
        return None

    def resolve(self, expr, env: dict | None, seen: frozenset = frozenset(), *,
                per_bar_timeframe: bool = False, memo=None):
        """``expr``, read in a scope whose parameters ``env`` binds, as an
        expression of globals, inputs, literals and built-ins.

        A same-symbol per-bar timeframe also carries series reads and user
        calls to codegen's value inventory. Symbol resolution stays strict.
        """
        if isinstance(expr, _LITERALS):
            return expr
        if memo is None:
            memo = {}

        def part(value):
            return self.resolve(value, env, seen, per_bar_timeframe=per_bar_timeframe, memo=memo)

        if isinstance(expr, Identifier):
            binding = self.refs.get(id(expr))
            if (not per_bar_timeframe and binding is None
                    and expr.name in _BAR_SERIES):
                raise _Unresolvable(f"it reads '{expr.name}', a series")
            if binding is None or binding[0] == "global":
                return expr
            # All caller environments stay in the chain rooted at this
            # query. Failed expansions raise and leave no partial entry.
            key = binding, id(env), per_bar_timeframe
            if binding not in seen and key in memo:
                return memo[key]
            if binding[0] == "param":
                if env is None or binding[2] not in env:
                    raise _Unresolvable(f"parameter '{binding[2]}' has no argument")
                arg, caller_env = env[binding[2]]
                if arg is None:
                    raise _Unresolvable(f"parameter '{binding[2]}' has no argument")
                memo[key] = self.resolve(arg, caller_env, seen,
                                         per_bar_timeframe=per_bar_timeframe, memo=memo)
                return memo[key]
            if binding[0] == "local" and binding not in self.unstable and binding not in seen:
                decl = self.decls[binding]
                if decl.value is not None:
                    memo[key] = self.resolve(decl.value, env, seen | {binding},
                                             per_bar_timeframe=per_bar_timeframe, memo=memo)
                    return memo[key]
            if binding[0] == "local" and binding in self.writes and binding not in seen:
                try:
                    return self._written_value(expr, binding, env, seen)
                except _Unresolvable:
                    # Keep the per-bar inventory or the original diagnostic.
                    pass
            if (per_bar_timeframe and binding[0] == "local"
                    and binding not in seen):
                writes = self.writes.get(binding, ())
                if all(write.op == ":=" for write in writes):
                    sources = [self.decls[binding].value,
                               *(write.value for write in writes)]
                    if self.budget is not None:
                        # Every read follows all the values of the name again.
                        self.budget.expand(sum(map(self.budget.size, sources)),
                                           expr.loc, Phase.ANALYZER)
                    resolved = tuple(self.resolve(
                        source, env, seen | {binding}, per_bar_timeframe=True, memo=memo)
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
            args = [part(a) for a in expr.args]
            kwargs = {k: part(v) for k, v in expr.kwargs.items()}
            if all(a is b for a, b in zip(args, expr.args)) and all(
                    kwargs[k] is expr.kwargs[k] for k in kwargs):
                return expr
            return replace(expr, args=args, kwargs=kwargs)
        if isinstance(expr, Ternary):
            parts = [part(p) for p in (expr.condition, expr.true_val, expr.false_val)]
            if all(a is b for a, b in zip(parts, (expr.condition, expr.true_val,
                                                  expr.false_val))):
                return expr
            return replace(expr, condition=parts[0], true_val=parts[1], false_val=parts[2])
        if isinstance(expr, BinOp):
            left = part(expr.left)
            right = part(expr.right)
            if left is expr.left and right is expr.right:
                return expr
            return replace(expr, left=left, right=right)
        if isinstance(expr, UnaryOp):
            operand = part(expr.operand)
            return expr if operand is expr.operand else replace(expr, operand=operand)
        if per_bar_timeframe and isinstance(
                expr, (IfStmt, SwitchStmt, ExprStmt, VarDecl, Subscript)):
            # Preserve statement-valued selections and history as authored
            # syntax. Only parameter/local reads are substituted here; value
            # discovery and emission remain codegen's responsibility.
            def field(value):
                if isinstance(value, ASTNode):
                    return part(value)
                if isinstance(value, list):
                    return [field(item) for item in value]
                if isinstance(value, tuple):
                    return tuple(field(item) for item in value)
                return value

            fields = {key: field(value) for key, value in vars(expr).items()
                      if key not in ("loc", "annotations")}
            return replace(expr, **fields)
        raise _Unresolvable(f"a {type(expr).__name__} is not a value fixed before the first bar")

    def resolve_payload(self, expr, env: dict | None, seen: frozenset = frozenset(),
                        resolved=None):
        """A fresh copy of ``expr``, read in a scope whose parameters ``env``
        binds, with each parameter and local replaced by its value: an
        expression of globals, literals and built-ins, bar series and user
        calls included, which a payload recomputes on the requested bars."""
        if resolved is None:
            resolved = {}

        def substitute(value, scope, path):
            key = id(value), id(scope)
            if key in resolved:
                # Each written call owns its history. Share the proof but
                # keep the copies as distinct as the original substitutions.
                return copy.deepcopy(resolved[key])
            resolved[key] = self.resolve_payload(value, scope, path, resolved)
            return resolved[key]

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
                swaps[id(node)] = substitute(arg, caller_env, seen)
            elif (binding[0] == "local" and binding not in seen
                    and self.decls[binding].value is not None):
                swaps[id(node)] = substitute(
                    self.decls[binding].value, env, seen | {binding})
            else:
                raise _Unresolvable(f"'{node.name}' is not a value the requested bars recompute")
        if id(expr) in swaps:
            return swaps[id(expr)]
        memo: dict = {}
        fresh = copy.deepcopy(expr, memo)
        replace_nodes(fresh, {id(memo[key]): value for key, value in swaps.items()})
        self.mark_globals(expr, memo)
        if sum(1 for _ in _walk(fresh)) > _MAX_PAYLOAD_NODES:
            raise _Unresolvable("its value is too large")
        self.title_inputs(expr, memo)
        return fresh

    def mark_globals(self, root, memo: dict | None = None) -> None:
        """Say of each name in ``root`` that reads a variable of the script
        that it does, or of its copy (``memo[id(node)]``). The analyzer binds
        no name that stands in no statement of the script."""
        for node in _walk(root):
            if (isinstance(node, Identifier)
                    and self.refs.get(id(node), ("",))[0] == "global"):
                read = node if memo is None else memo[id(node)]
                read.annotations = {**(read.annotations or {}), GLOBAL_ANNOTATION: True}

    def title_inputs(self, expr, memo: dict) -> None:
        """An untitled input is keyed by the declaration holding it, which its
        copy leaves: the copy (``memo[id(node)]``) carries the key as its title."""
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

    def registers_timeframe(self, expr) -> bool:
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
            if binding is None:
                continue
            if binding[0] != "global" or binding in self.unstable:
                return False
            decl = self.decls.get(binding)
            if decl is not None and decl.value is not None and not self._registration.read(
                    ("timeframe", binding), lambda: self.registers_timeframe(decl.value),
                    cycle=True):
                return False
        return True

    def registration_value(self, expr) -> bool:
        """``expr`` is a value registration computes before the first bar:
        literals, builtin constants, inputs (TradingView takes constant
        arguments), the chart's own symbol strings, and operators and ternaries
        over them, read through globals never reassigned. A request of another
        symbol is registered with its symbol string and
        ``ignore_invalid_symbol`` so, and any request with its ``currency``."""
        if isinstance(expr, (StringLiteral, NumberLiteral, BoolLiteral)):
            return True
        if isinstance(expr, Identifier):
            binding = self.refs.get(id(expr))
            if binding is None or binding[0] != "global" or binding in self.unstable:
                return False
            decl = self.decls.get(binding)
            return (decl is not None and decl.value is not None
                    and self._registration.read(
                        ("value", binding), lambda: self.registration_value(decl.value),
                        cycle=False))
        if isinstance(expr, MemberAccess):
            return (isinstance(expr.object, Identifier) and id(expr.object) not in self.refs
                    and ((expr.object.name, expr.member) in _REGISTRATION_MEMBERS
                         or constant_value(expr.object.name, expr.member) is not None
                         or is_chart_symbol(expr)))
        if isinstance(expr, FuncCall):
            if is_ticker_new(expr):
                return all(self.registration_value(arg)
                           for arg in (*expr.args, *expr.kwargs.values()))
            callee = expr.callee
            if isinstance(callee, Identifier):
                return callee.name == "input" and id(callee) not in self.refs
            if not (isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier)
                    and id(callee.object) not in self.refs):
                return False
            if callee.object.name == "input":
                return _fixed_input(callee.member)
            if (callee.object.name == "str" and callee.member == "tostring"
                    and len(expr.args) + len(expr.kwargs) == 1):
                arg = expr.args[0] if expr.args else expr.kwargs.get("value")
                return (self.registration_value(arg)
                        and self._argument_type(arg) == TypeSpec.primitive("int"))
            if callee.object.name == "ticker" and callee.member in ("inherit", "standard"):
                symbol = ticker_symbol_arg(expr)
                return symbol is not None and self.registration_value(symbol)
            return False
        if isinstance(expr, BinOp):
            return self.registration_value(expr.left) and self.registration_value(expr.right)
        if isinstance(expr, UnaryOp):
            return self.registration_value(expr.operand)
        if isinstance(expr, Ternary):
            return all(self.registration_value(part)
                       for part in (expr.condition, expr.true_val, expr.false_val))
        return False


def _error(node, message: str, filename: str) -> Diagnostic:
    loc = getattr(node, "loc", None) or SourceLocation(file=filename, line=1, col=1, end_col=1)
    return Diagnostic(level=Level.ERROR, phase=Phase.ANALYZER, location=loc, message=message,
                      hint=("Pass the symbol and timeframe as literals, inputs or globals "
                            "at the helper's call sites."))


def specialize_method_security_payloads(
        program: Program, method_bindings: dict, filename: str = "<input>", *,
        offsets_by_value: bool = False, budget: TimeBudget | None = None,
        payloads: PayloadNames | None = None) -> bool:
    """Bind request contexts and payloads along typed method call paths."""
    if not method_bindings and not any(isinstance(stmt, MethodDef) for stmt in program.body):
        return False
    payloads = payloads or PayloadNames()
    prog = ScriptIndex(program, method_bindings)
    prog.whole_way = payloads.whole_way
    payloads.asks_inside = payloads.asks_inside or _makes_inner_requests(prog)
    prog.made = _RequestFunctions(prog, payloads.runs) if payloads.made else None
    # Now it is known which method a call means.
    marked = _mark_unreached(prog, _reached(prog, payloads.traced))
    placed = _placed_requests(prog)
    leads = {owner for owner, requests in prog.requests.items() if owner in prog.funcs
             and any(_parameter_reads(prog, owner, request)
                     or (prog.made is not None and prog.made.takes_lines(request))
                     or id(request) in placed
                     or any(prog.depends_on_scope(arg) for _, arg in _context_arguments(request))
                     for request in requests)}
    changed = True
    while changed:
        callers = {prog.owner[id(call)] for name in leads for call in prog.calls[name]}
        added = (callers & prog.funcs.keys()) - leads
        changed = bool(added)
        leads.update(added)
    if prog.methods.isdisjoint(leads):
        return marked
    specialize_security_contexts(program, filename, method_bindings=method_bindings,
                                 offsets_by_value=offsets_by_value, budget=budget,
                                 payloads=payloads)
    return True


def specialize_security_contexts(program: Program, filename: str = "<input>", *,
                                 method_bindings: dict | None = None,
                                 offsets_by_value: bool = False,
                                 budget: TimeBudget | None = None,
                                 payloads: PayloadNames | None = None) -> Program:
    """Resolve the context of every helper request (module docstring)."""
    payloads = payloads or PayloadNames()
    opened: set[int] = set()
    while True:
        try:
            if not _specialize(program, filename, method_bindings, offsets_by_value, budget,
                               payloads, opened):
                return program
            # A function made for a request makes another one: that is worked out there
            # as in any function of the script.
            opened = set()
        except _Opened as exc:
            # No context is rewritten before the plan holds, and a local's value
            # is right under every plan: the pass starts over with these
            # requests opened where their line is reached.
            opened |= exc.requests


def _specialize(program: Program, filename: str, method_bindings: dict | None,
                offsets_by_value: bool, budget: TimeBudget | None,
                payloads: PayloadNames, opened: set[int]) -> bool:
    """One round of ``specialize_security_contexts``. Whether it needs another one
    (``_RequestFunctions.unsettled``)."""
    def index() -> ScriptIndex:
        found = ScriptIndex(program, method_bindings)
        found.whole_way = payloads.whole_way
        return found

    prog = index()
    if _write_local_values(prog, budget, lengths=payloads.made):
        prog = index()
    written = [request for held in prog.requests.values() for request in held]
    payloads.requests.update(map(request_key, written))
    payloads.left = payloads.left or any(
        prog.own_names(_request_payload(request)) for request in written) or bool(
            written and (prog.ways().shares or prog.ways().called_below))
    payloads.asks_inside = payloads.asks_inside or _makes_inner_requests(prog)
    if payloads.made:
        prog.made = _RequestFunctions(prog, payloads.runs)
        if _write_block_functions(prog):
            prog = index()
            prog.made = _RequestFunctions(prog, payloads.runs)
    prog.offsets_by_value = offsets_by_value
    prog.budget = budget
    reached = _reached(prog, payloads.traced)
    payloads.hiding.update(
        request_key(request) for owner, held in prog.requests.items()
        if owner is None or owner in reached for request in held
        if any(read.name in prog.program_names
               for read in prog.own_names(_request_payload(request))))
    _mark_unreached(prog, reached)
    _open_requests(prog, opened)
    # Track context, payload and place separately: a request may need any of them.
    owned: dict[str, list[FuncCall]] = {}
    context_owned: set[int] = set()
    payload_reads: dict[int, list[Identifier]] = {}
    placed = _placed_requests(prog)
    for owner, requests in prog.requests.items():
        if owner not in prog.funcs:
            continue
        for request in requests:
            reads = _payload_params(prog, owner, request)
            if not _is_opened(request) and _owns_context(prog, owner, request):
                context_owned.add(id(request))
            for read in _parameter_reads(prog, owner, request):
                read.annotations = {**(read.annotations or {}),
                                    PAYLOAD_PARAMETER: (owner, _request_name(request))}
            if owner in reached and owner not in prog.overloaded:
                if reads:
                    payload_reads[id(request)] = reads
                elif _parameter_reads(prog, owner, request):
                    payloads.left = True
                    # One array serves every call of the function.
                    if _request_name(request) == "security_lower_tf":
                        payloads.wrong = True
                if prog.made is not None and prog.made.takes_lines(request):
                    payload_reads.setdefault(id(request), reads)
            if any(id(request) in part for part in (placed, context_owned, payload_reads)):
                owned.setdefault(owner, []).append(request)
    while True:
        if not owned:
            return False
        try:
            leads, instances, detail, top = _plan(
                prog, reached, owned, context_owned, payload_reads, placed, filename)
            break
        except _AwaitMethods as exc:
            # Only the typed pass can compare arguments across method calls.
            context_owned.difference_update(exc.requests)
            for request_id in exc.requests:
                payload_reads.pop(request_id, None)
        except _Fallback as exc:
            # These requests keep the earlier lowering of their payload (all
            # of them, should none of these be owned for it).
            payloads.left = True
            placed -= exc.requests - payload_reads.keys()
            dropped = exc.requests & payload_reads.keys()
            for request_id in dropped or list(payload_reads):
                # One value serves every call of the function.
                payloads.wrong = (_calls_differ(prog, payload_reads.pop(request_id))
                                  or payloads.wrong)
        kept = placed | context_owned | payload_reads.keys()
        owned = {func: still for func, requests in owned.items()
                 if (still := [r for r in requests if id(r) in kept])}
    _type_context_params(prog, owned, leads)

    # A request that no call can be followed to keeps the chart timeframe and
    # has no value, and no read of a parameter of its helper warns.
    for func, requests in owned.items():
        if func not in instances:
            for request in requests:
                request.annotations = {**(request.annotations or {}), DEAD_ANNOTATION: True}

    # Name every instance and build its definition: a helper's first
    # signature keeps its own, every other one is a copy of it. One that calls
    # a made function is always a copy (``_made_homes``).
    homes = _made_homes(prog, detail, top) if prog.made is not None else {}
    taken = taken_names(prog)
    names: dict[tuple, str] = {}
    defs: dict[tuple, tuple[FuncDef | MethodDef, dict | None]] = {}
    new_defs: dict[str, list[FuncDef | MethodDef]] = {}
    for func, sigs in instances.items():
        original = prog.funcs[func]
        stays = next((signature for signature in sigs if signature not in homes), None)
        for index, signature in enumerate(sigs):
            if signature == stays:
                names[signature] = func
                defs[signature] = (original, None)
                continue
            names[signature], clone, memo = copied_function(prog, func, taken)
            defs[signature] = (clone, memo)
            if signature not in homes:
                new_defs.setdefault(func, []).append(clone)

    for signature, (fdef, memo) in defs.items():
        info = detail[signature]
        mapped = (lambda node: node) if memo is None else (lambda node, m=memo: m[id(node)])
        for request, values, payload in info["contexts"]:
            target = mapped(request)
            if values:
                context = dict(values)
                for name in ("symbol", "currency"):
                    if name in context:
                        context[name] = _alias_value(prog, context[name])
                notes = {**(target.annotations or {}), CONTEXT_ANNOTATION: context}
                if SPARE_ANNOTATION in notes and _names_another_symbol(prog, context.get("symbol")):
                    # This call has no bars, and only a drawing reads the value.
                    notes[DEAD_ANNOTATION] = True
                target.annotations = notes
            if payload:
                values = dict(payload)
                replace_nodes(target, {
                    id(_request_payload(target)): copy.deepcopy(values[None])
                } if None in values else {
                    id(mapped(read)): copy.deepcopy(values[prog.refs[id(read)][2]])
                    for read in payload_reads[id(request)]})
        for call, child in info["kids"]:
            target = mapped(call)
            prog.retarget_call(target, names[child])
    for call, signature in top:
        prog.retarget_call(call, names[signature])

    ahead: dict[int, list] = {}
    for signature in sorted(homes, key=lambda key: (homes[key], detail[key]["ordinal"])):
        here = ahead.setdefault(homes[signature], [])
        for _request, _values, payload in detail[signature]["contexts"]:
            if (call := dict(payload).get(None)) is not None:
                here.extend(prog.made.definitions(call))
        here.append(defs[signature][0])
    unsettled = [] if prog.made is None else [
        called for name, called in prog.made.unsettled.items() if name in prog.made.written]
    idle = _idle_originals(prog, instances, homes, reached, payloads.traced,
                           set().union(*unsettled))
    body = []
    for index, stmt in enumerate(program.body):
        body.extend(ahead.get(index, ()))
        if id(stmt) in idle:
            # A copy's context can still hold a name that stands here.
            prog.mark_globals(stmt)
        else:
            body.append(stmt)
        if isinstance(stmt, (FuncDef, MethodDef)):
            body.extend(new_defs.get(prog.definition_key(stmt), ()))
    program.body = body
    if unsettled and prog.method_bindings:
        # A node of the next round can have the id of a method's call that is gone.
        here = {id(node) for node in _walk(program)}
        for key in [key for key in prog.method_bindings if key[0] not in here]:
            del prog.method_bindings[key]
    return bool(unsettled)


def _made_homes(prog: ScriptIndex, detail: dict, top: list) -> dict[tuple, int]:
    """Each signature that leads to a payload with a made function, and the
    first top-level statement that leads to the signature. Its copy stands
    ahead of that statement: the made function reads what the statement's
    calls take, and that can be declared long after the helper."""
    made: set[tuple] = set()
    for signature, info in detail.items():  # a call's signature comes before its caller's
        if (any(None in dict(payload) for _request, _values, payload in info["contexts"])
                or any(kid in made for _call, kid in info["kids"])):
            made.add(signature)
    place = {id(node): index for index, stmt in enumerate(prog.program.body)
             if not isinstance(stmt, (FuncDef, MethodDef))
             for node in _walk(stmt) if isinstance(node, FuncCall)}
    homes: dict[tuple, int] = {}
    pending = [(place[id(call)], signature) for call, signature in top]
    while pending:
        index, signature = pending.pop()
        if signature in made and index < homes.get(signature, len(prog.program.body)):
            homes[signature] = index
            pending.extend((index, kid) for _call, kid in detail[signature]["kids"])
    return homes


def _idle_originals(prog: ScriptIndex, instances: dict, homes: dict,
                    reached: set[str], traced: set[str], called: set[str]) -> set[int]:
    """The ids of the definitions every call of which now names a copy. One
    that a trace or a helper nothing reaches still names stays, and its
    requests never run. One of ``called`` stays for the next round, which gives
    the functions made in this one their own copies."""
    unused = {func for func, sigs in instances.items() if all(sig in homes for sig in sigs)}
    copied = set(instances) - unused
    unused -= called
    idle = {func for func in unused if func.rsplit(".", 1)[-1] not in traced}
    while still := {func for func in idle for call in prog.calls[func]
                    if (owner := prog.owner.get(id(call))) is not None
                    and owner not in copied and owner not in idle}:
        idle -= still
    if idle != unused:
        _mark_unreached(prog, reached - (unused - idle))
    return {id(prog.funcs[func]) for func in idle}


def _is_opened(request) -> bool:
    """``request`` is opened where its line is reached."""
    return OPENED_ANNOTATION in (request.annotations or {})


def _open_requests(prog: ScriptIndex, opened: set[int]) -> None:
    """Open requests whose context registration cannot compute. What a helper's
    parameters and locals hold is left to its call paths (``_plan``)."""
    held: dict[str, list[FuncCall]] = {}
    prog.merge_arguments: dict[int, list[tuple[str, ASTNode]]] = {}
    for owner, requests in prog.requests.items():
        # Method arguments can still resolve at setup once their calls are bound.
        scoped = owner is not None and owner not in prog.overloaded
        for request in requests:
            if not _is_opened(request) and DEAD_ANNOTATION not in (request.annotations or {}):
                symbol, tf = _request_args(request)
                context = [("currency", _request_currency(request))]
                if _keyed_by_symbol(request):
                    context += [("symbol", symbol), ("timeframe", tf)]
                # A selection registration already knows keeps its original
                # expression, even when the helper has several call sites.
                if _request_name(request) == "security":
                    for name in ("gaps", "lookahead"):
                        arg = request_argument(request, name)
                        if not _registers(prog, name, arg):
                            prog.merge_arguments.setdefault(id(request), []).append((name, arg))
                if (id(request) in opened
                        # A method's calls are known later.
                        or any(owner not in prog.funcs or not scoped
                               or not prog.depends_on_scope(arg)
                               or not prog.simple_merge_members(arg, name)
                               for name, arg in prog.merge_arguments.get(id(request), ()))
                        or _keyed_by_symbol(request) and not _registers(
                            prog, "ignore_invalid_symbol",
                            request_argument(request, "ignore_invalid_symbol"))
                        or not all(scoped and prog.depends_on_scope(arg)
                                   or _registers(prog, what, arg) for what, arg in context)):
                    request.annotations = {**(request.annotations or {}), OPENED_ANNOTATION: True}
            if scoped and owner in prog.funcs and _is_opened(request):
                held.setdefault(owner, []).append(request)
    if held:
        # The call hands its symbol, timeframe and currency over as they are.
        _type_context_params(prog, held, _leads(prog, held))


def _registers(prog: ScriptIndex, what: str, value) -> bool:
    """Registration computes ``value``, a request's ``what``, before the first
    bar."""
    if value is None:
        return True
    if what in ("gaps", "lookahead"):
        return resolve_barmerge_selection(prog, value, f"{what}_on", f"{what}_off") is not None
    return prog.registers_timeframe(value) if what == "timeframe" else prog.registration_value(value)


def _can_open(prog: ScriptIndex, request) -> bool:
    """``request`` is opened where its line is reached if the call paths of its
    helper do not fix its symbol, currency or merge settings."""
    notes = request.annotations or {}
    return OPENED_ANNOTATION not in notes and DEAD_ANNOTATION not in notes and (
        _keyed_by_symbol(request) or prog.depends_on_scope(_request_currency(request))
        or id(request) in prog.merge_arguments)


def _comes_as_text(prog: ScriptIndex, timeframe, path: tuple) -> bool:
    """The calls on ``path``, each of which gives all its arguments, bring the
    text of ``timeframe`` to the line of its request. With ``dynamic_requests =
    false`` every request is made before the first bar."""
    return (prog.dynamic_requests and prog.is_text(timeframe)
            and all(value is not None for _func, env in path for value, _env in env.values()))


def _owns_context(prog: ScriptIndex, owner: str, request: FuncCall) -> bool:
    """This pass resolves ``request``'s context along ``owner``'s call paths."""
    if id(request) in prog.merge_arguments:
        return True
    symbol, tf = _request_args(request)
    if any(value is not None and prog.depends_on_scope(value)
           for value in (_request_currency(request),
                         request_argument(request, "calc_bars_count"))):
        return True
    if not (prog.depends_on_scope(symbol) or prog.depends_on_scope(tf)):
        return False
    if _keyed_by_symbol(request):
        return True
    return prog.depends_on_scope(symbol) or not prog.local_timeframe_selection(tf)


def _leads(prog: ScriptIndex, owned: dict) -> set[str]:
    """Every helper whose calls lead to a request of ``owned``."""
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
    return leads


def _placed_requests(prog: ScriptIndex) -> set[int]:
    """The requests in functions whose calls stand below different lines of
    the script that can lead to what the payload reads."""
    placed: set[int] = set()
    for owner, requests in prog.requests.items():
        if owner not in prog.funcs or (on_the_way := prog.ways().functions_to(owner)) is None:
            continue
        ways = prog.ways()
        calls = [call for name in on_the_way for call in prog.calls[name]]
        places = {ways.places[id(call)] for call in calls if id(call) in ways.places}
        around = [*calls, *(prog.funcs[name].body for name in on_the_way)]
        if len(places) > 1 and (ways.lines_above(min(places), around)
                                != ways.lines_above(max(places), around)):
            placed.update(id(request) for request in requests
                          if OWN_LINES_ANNOTATION not in (request.annotations or {}))
    return placed


def _worked_out_from(prog: ScriptIndex, request: FuncCall, path: tuple) -> list:
    """What the payload of ``request`` takes its value from on the call path
    ``path``, the functions from the top level down with their arguments."""
    roots, values = [], [_request_payload(request)]
    if prog.made is not None and id(request) in prog.made.shares:
        values.append(prog.funcs[path[-1][0]].body)
    for func, env in reversed(path):
        if prog.own_names(values):
            values.append(prog.funcs[func].body)
        roots += values
        read = {prog.refs[id(node)][2] for node in prog.scope_names(values, ("param",))}
        values = [env[param][0] for param in prog.funcs[func].params if param in read]
    return [*roots, *values]


def _unfolded_parts(budget: TimeBudget, value) -> int:
    """The parts of a resolved ``value``, the sources of a timeframe with them.
    The reads of one name share its value here; in a key, a copy and the C++
    each of them has its own."""
    parts, pending = 0, [value]
    while pending:
        for node, _ in iter_ast_nodes(pending.pop()):
            parts += 1
            if parts > budget.expansion_limit:
                return parts
            pending.extend((node.annotations or {}).get(TIMEFRAME_SOURCES_ANNOTATION, ()))
    return parts


def _plan(prog: ScriptIndex, reached: set[str], owned: dict, context_owned: set[int],
          payload_reads: dict[int, list], placed: set[int], filename: str):
    """The helpers leading to ``owned``, their instances, each instance's
    contexts and child calls, and the top-level calls' instances. Defers paths
    through methods until their receivers are bound. Refuses the
    chart's request whose timeframe no registration can compute and no call
    brings as a text; raises ``_Opened`` for such a text, another symbol,
    currency or merge setting, and ``_Fallback`` for payloads this pass cannot
    rewrite."""
    leads = _leads(prog, owned)
    if prog.made is not None:
        prog.made.copied, prog.made.placed = leads, placed
    ways = prog.ways()
    below = set().union(*ways.called_below.values()) if prog.whole_way else ()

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
                            if (owner := prog.owner.get(id(call))) in reached
                            and owner not in prog.funcs), None)
        if problem is None:
            continue
        reach = {func} | _reachable(prog, func, leads)
        if not prog.method_bindings and func not in prog.overloaded:
            # Before analysis the only callers outside funcs are methods.
            # Keep even a fixed feed or currency for the typed pass to resolve.
            waiting = [id(r) for g in reach for r in owned.get(g, ())]
            # That pass follows no merge settings: these open at their line.
            merged = [id(r) for g in reach for r in owned.get(g, ())
                      if id(r) in prog.merge_arguments and _can_open(prog, r)]
            if merged:
                raise _Opened(merged)
            if waiting:
                raise _AwaitMethods(waiting)
        unfixed = [id(r) for g in reach for r in owned.get(g, ()) if _can_open(prog, r)]
        if unfixed:
            raise _Opened(unfixed)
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

    def instantiate(func: str, env: dict, path: tuple, place: int) -> tuple:
        if func in {name for name, _ in path}:
            raise _Unresolvable("the helpers reach it through too many call paths")
        budget, helper = prog.budget, prog.funcs[func]
        if budget is not None:
            budget.check(helper.loc, Phase.ANALYZER)
        here = path + ((func, env),)
        contexts, above = [], []
        for request in owned.get(func, []):
            values = {}
            only_placed = id(request) not in context_owned and id(request) not in payload_reads
            # Only the run knows the context of an opened request.
            arguments = () if _is_opened(request) or only_placed else (
                *_context_arguments(request), *prog.merge_arguments.get(id(request), ()))
            for what, arg in arguments:
                if what == "currency" and not prog.depends_on_scope(arg):
                    values[what] = arg  # the same on every path
                    continue
                chain = " -> ".join(f"{name}()" for name, _ in here)
                try:
                    values[what] = (prog.resolve(
                        arg, env, per_bar_timeframe=(
                            what == "timeframe" and not _keyed_by_symbol(request)
                            and prog.dynamic_requests))
                        if arg is not None else None)
                except _Unresolvable as exc:
                    if id(request) not in context_owned:
                        raise _Fallback([id(request)]) from exc
                    if what == "symbol" and not _keyed_by_symbol(request):
                        # Whatever the run computes, it is the chart's own symbol:
                        # another one reads a feed or has no data. Which candles
                        # it asks for is decided where the request is read.
                        values[what] = MemberAccess(
                            object=Identifier(name="syminfo", loc=arg.loc),
                            member="tickerid", loc=arg.loc)
                        continue
                    if _can_open(prog, request) or (
                            what == "timeframe" and _comes_as_text(prog, arg, here)):
                        raise _Opened([id(request)]) from exc
                    refuse(request, f"request.{_request_name(request)} {what} cannot be "
                                    f"resolved before the first bar on the call path "
                                    f"{chain}: {exc}")
                    values[what] = None
                    continue
                if budget is not None and values[what] is not None:
                    budget.expand(_unfolded_parts(budget, values[what]),
                                  arg.loc, Phase.ANALYZER)
                if what in ("gaps", "lookahead"):
                    # Fold a choice fixed by this call before comparing contexts.
                    # A surviving selection keeps its input getters at registration.
                    selection = resolve_barmerge_selection(
                        prog, values[what], f"{what}_on", f"{what}_off")
                    if selection is None:
                        raise _Opened([id(request)])
                    # Until a choice is known, keep the caller's input name
                    # in the signature: equal defaults need not mean equal inputs.
                    if isinstance(selection, MemberAccess):
                        values[what] = selection
                elif ((what == "currency" or _keyed_by_symbol(request))
                      and not _registers(prog, what, values[what])):
                    raise _Opened([id(request)])
            payload = ()
            if id(request) in payload_reads:
                try:
                    try:
                        payload = _payload_values(prog, func, request,
                                                  payload_reads[id(request)], env)
                    except _Unresolvable:
                        if prog.made is None:
                            raise
                        payload = ((None, prog.made.call(here, request, place)),)
                except _Unresolvable as exc:
                    raise _Fallback([id(request)]) from exc
            contexts.append((request, values, payload))
            above.append(ways.lines_above(place, _worked_out_from(prog, request, here))
                         if id(request) in placed else None)
        kids = []
        # Calls in this body share the caller's environment. Resolve each
        # distinct set of bound arguments once, retaining every call site.
        children = {}
        for call in _body_calls(prog, func, leads):
            callee = prog.call_target(call)
            callee_env = {p: (prog.param_arg(callee, call, p), env)
                          for p in prog.funcs[callee].params}
            key = callee, tuple(prog.argument_key(arg) if prog.made is None
                                else prog.made.argument_key(func, arg)
                                for arg, _ in callee_env.values())
            if id(call) in below:
                key = (*key, id(call))  # The request behind it runs the lines above this call.
            if key not in children:
                if prog.made is not None:
                    prog.made.way = [*prog.made.way[:len(here)], call]
                children[key] = instantiate(callee, callee_env, here, place)
            kids.append((call, children[key]))
        # Child ordinals avoid hashing a nested signature once per path.
        signature = (func, tuple(context_key((v, payload)) for _, v, payload in contexts),
                     tuple(above), tuple(detail[sig]["ordinal"] for _, sig in kids))
        if signature not in detail:
            if budget is not None and func in instances:
                # Every signature but the first takes a copy of the helper.
                budget.expand(budget.size(helper), helper.loc, Phase.ANALYZER, func)
            detail[signature] = {"contexts": contexts, "kids": kids, "ordinal": len(detail)}
            instances.setdefault(func, []).append(signature)
        return signature

    top: list[tuple[FuncCall, tuple]] = []
    try:
        for name in sorted(leads, key=lambda n: prog.program.body.index(prog.funcs[n])):
            for call in prog.calls[name]:
                if prog.owner.get(id(call)) is not None:
                    continue
                if prog.made is not None:
                    prog.made.top, prog.made.way = call, [call]
                env = {p: (prog.param_arg(name, call, p), None)
                       for p in prog.funcs[name].params}
                top.append((call, instantiate(name, env, (), ways.places[id(call)])))
    except _Unresolvable as exc:
        unfixed = [id(r) for requests in owned.values() for r in requests if _can_open(prog, r)]
        if unfixed:
            raise _Opened(unfixed) from exc
        if payload_reads or placed:
            raise _Fallback([*payload_reads, *placed]) from exc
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


def taken_names(prog: ScriptIndex) -> set[str]:
    """The names a copy of a function cannot have."""
    taken = {n.name for n in _walk(prog.program) if isinstance(n, Identifier)} | set(prog.funcs)
    return taken | {name for n in _walk(prog.program) for name in _declared_names(n)}


def copied_function(prog: ScriptIndex, func: str,
                    taken: set[str]) -> tuple[str, FuncDef | MethodDef, dict]:
    """A copy of ``func`` with names of its own, which ``taken`` then holds:
    ``(name, definition, copies)``, the copy of each node by the id of the
    original."""
    n = 1
    while f"{func}__pfctx{n}" in taken:
        n += 1
    name = f"{func}__pfctx{n}"
    taken.add(name)
    memo: dict = {}
    clone = copy.deepcopy(prog.funcs[func], memo)
    clone.name = name.rsplit(".", 1)[-1] if isinstance(clone, MethodDef) else name
    _rename_locals(prog, prog.funcs[func].body, memo, name[len(func):], taken)
    for node in _walk(prog.funcs[func].body):
        if (method := prog.method_targets.get(id(node))) is not None:
            # The copy of a method's call means the same method, with its own arguments.
            bound, call = prog.method_bindings[id(node), method], id(memo[id(node)])
            prog.method_targets[call] = method
            prog.method_bindings[call, method] = replace(
                bound,
                args_by_param=tuple(memo.get(id(arg), arg) for arg in bound.args_by_param),
                evaluation_order=tuple(memo.get(id(arg), arg) for arg in bound.evaluation_order))
    return name, clone, memo


def _rename_locals(prog: ScriptIndex, body: list, memo: dict, suffix: str, taken: set[str],
                   stands_for: dict[int, tuple[ASTNode, ASTNode]] | None = None) -> None:
    """Give the locals and loop variables of the copy of ``body`` names of
    their own (``v`` becomes ``v__pfctx1``): the analyzer keeps a callable
    local's history in one buffer per name, which a copy's ``v[1]`` would
    share with the original's, and refuses the script. A read keeps what it
    was found to mean: ``v`` of ``v.field`` stays a variable. A line in ``body`` can stand for
    one of the script (``_RequestFunctions.stands_for``): a loop for the one whose counter its
    lines read, and a declaration that only such a line has."""
    from .analyzer.value_bindings import ValueBindings

    stands_for = stands_for or {}
    # The new name of each, and the copy of the line that declares it.
    fresh: dict[tuple, tuple[str, int]] = {}

    def declared(node, name: str) -> tuple | None:
        made = ("bound", id(node), name) if id(node) in stands_for else None
        return prog.decl_binding.get((id(node), name), made)

    def rename(binding: tuple, name: str) -> str:
        if name == "_" or binding is None:
            return name
        if binding not in fresh:
            candidate, n = f"{name}{suffix}", 0
            while candidate in taken:
                n += 1
                candidate = f"{name}{suffix}_{n}"
            taken.add(candidate)
            fresh[binding] = candidate, id(clone)
        return fresh[binding][0]

    for node in _walk(body):
        clone = memo[id(node)]
        if isinstance(node, VarDecl) and node.name:
            clone.name = rename(declared(node, node.name), node.name)
        elif isinstance(node, TupleAssign):
            clone.names = [rename(declared(node, name), name) for name in node.names]
        elif isinstance(node, (ForStmt, ForInStmt)):
            loop = id(stands_for.get(id(node), (node, node))[1])
            if node.var:
                clone.var = rename(("bound", loop, node.var), node.var)
            else:
                clone.vars = [rename(("bound", loop, name), name) for name in node.vars or ()]
    for node in _walk(body):
        binding = prog.refs.get(id(node)) if isinstance(node, Identifier) else None
        if binding in fresh:
            clone = memo[id(node)]
            clone.name, declaration = fresh[binding]
            ValueBindings.follow_declaration(clone, declaration, clone.name)


def _parameter_reads(prog: ScriptIndex, func: str, request: FuncCall) -> list[Identifier]:
    """The reads of ``func``'s parameters in ``request``'s payload."""
    return [node for node in _walk(_request_payload(request))
            if isinstance(node, Identifier) and prog.refs.get(id(node), ())[:2] == ("param", func)]


def _payload_params(prog: ScriptIndex, func: str, request: FuncCall) -> list[Identifier]:
    """``_parameter_reads``; without made functions not those of a written
    tuple and of a lower timeframe array, which the analyzer binds."""
    payload = _request_payload(request)
    if prog.made is None and (_request_name(request) != "security" or (
            isinstance(payload, TupleLiteral)
            and OBJECT_PARTS_ANNOTATION not in (payload.annotations or {}))):
        return []
    return _parameter_reads(prog, func, request)


def _calls_differ(prog: ScriptIndex, reads: list[Identifier]) -> bool:
    """Whether two calls give one of the parameters ``reads`` names different
    values, themselves or through the functions that hand it on. A local that
    is handed on can hold a value of every parameter of its function. What a
    method hands on is followed where ``prog`` knows the calls of methods."""
    places = list(dict.fromkeys(prog.refs[id(read)][1:] for read in reads))
    for func, param in places:  # it grows on the way
        calls = prog.calls[func]
        args = [prog.param_arg(func, call, param) for call in calls]
        if len({prog.argument_key(arg) for arg in args}) > 1:
            return True
        for call, arg in zip(calls, args):
            owner = prog.owner.get(id(call))
            if owner not in prog.funcs:
                continue
            for node in _walk(arg):
                kind, *name = prog.refs.get(id(node), ("global",))
                handed = ([tuple(name)] if kind == "param"
                          else [(owner, other) for other in prog.funcs[owner].params]
                          if kind != "global" else ())
                places.extend(place for place in handed if place not in places)
    return False


def _payload_positions(prog: ScriptIndex, request: FuncCall) -> tuple[set[int], ...]:
    """The ids of the payload's history objects (``e`` in ``e[1]``), of its
    ``ta.*`` length arguments and history indices -- where every earlier
    build lowered a helper parameter without refusing it; without the indices
    when ``offsets_by_value`` -- of the history indices, and of the nodes
    under a builtin call the builder renders on the chart's terms (``nz``,
    ``str.*``, ...) with no ``ta.*`` or user call between them."""
    from .analyzer.tables import TA_PERIOD_ARG

    objects, lengths, offsets, rendered = set(), set(), set(), set()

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
            offsets.add(id(value.index))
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
    if not prog.offsets_by_value:
        lengths |= offsets
    return objects, lengths, offsets, rendered


def _plain_local(prog: ScriptIndex, read) -> tuple | None:
    """The binding of the local ``read`` names, when it is never written again."""
    binding = prog.refs.get(id(read), ("global",))
    return binding if binding[0] == "local" and binding not in prog.unstable else None


def _payload_locals(prog: ScriptIndex, request: FuncCall, *,
                    lengths: bool) -> list[tuple[Identifier, tuple]]:
    """The reads of plain locals in ``request``'s own payload, with their
    bindings. A ``ta.*`` length or a history index only with ``lengths``: the
    codegen follows those to the local's value itself."""
    followed = set() if lengths else _payload_positions(prog, request)[1]
    reads, pending = [], [_request_payload(request)]
    while pending:
        node = pending.pop()
        if node is None or id(node) in followed or _request_name(node):
            continue
        if isinstance(node, Identifier) and (binding := _plain_local(prog, node)) is not None:
            reads.append((node, binding))
        pending.extend(syntax_children(node))
    return reads


def _makes_inner_requests(prog: ScriptIndex) -> bool:
    """Whether the expression of a request makes another one."""
    from .requested_lines import _asked_by_requests

    return bool(_asked_by_requests(prog))


def _write_local_values(prog: ScriptIndex, budget: TimeBudget | None, *,
                        lengths: bool) -> bool:
    """Write the value of each plain local a callable's payload reads
    (``_payload_locals``) in the place of the read (module docstring).
    Whether there was one."""
    from .external_requests import UNPINNED_ANNOTATION
    from .function_overloads import _CallTypes
    from .requested_lines import _changes_outside

    requests = [request for owner, held in prog.requests.items() if owner is not None
                for request in held]
    if not requests:
        return False
    reads = []
    for request in requests:
        found = _payload_locals(prog, request, lengths=lengths)
        # Only a history read in this expression needs the original series.
        # The choice of timeframe runs on the chart, outside the expression.
        histories = {prog.refs.get(id(node.object)) for node in _walk(_request_payload(request))
                     if isinstance(node, Subscript)}
        kept = {binding for _, binding in _payload_locals(prog, request, lengths=False)}
        kept &= histories
        reads += [(read, binding, request, kept) for read, binding in found
                  if binding not in kept and UNPINNED_ANNOTATION not in (read.annotations or {})]
    if not reads:
        return False
    types = _CallTypes(prog.program, budget)
    plain = _PLAIN_TYPES | {node.name for node in prog.program.body if isinstance(node, EnumDecl)}
    changes: dict[tuple, bool] = {}
    in_order: set[int] = set()

    def value(binding: tuple, request: FuncCall, kept: set[tuple]) -> ASTNode:
        """A copy of what the local holds, as ``request``'s payload reads it."""
        decl = prog.decls[binding]
        source = decl.value
        if (source is None or isinstance(source, _BLOCK_VALUES)
                or types.type_of(decl) not in plain):
            raise _Unresolvable()
        if binding not in changes:
            changes[binding] = _changes_outside(prog, source)
        if changes[binding]:
            in_order.add(id(request))
            raise _Unresolvable()
        scopes = prog.request_scopes[id(request)]
        values: dict[int, ASTNode] = {}
        objects: set[int] = set()
        for node in _walk(source):
            notes = node.annotations or {}
            # A copy would lose the request whose missing data stops the run,
            # and an untitled input its key. It would read the chart's object.
            if (UNPINNED_ANNOTATION in notes or _LOWERING_ANNOTATION in notes
                    or is_input_call(node)
                    or types.type_of(node) not in (None, "na", *plain)):
                raise _Unresolvable()
            if isinstance(node, Subscript):
                objects.add(id(node.object))
            if not isinstance(node, Identifier):
                continue
            local = _plain_local(prog, node)
            if local is not None and local not in kept:
                values[id(node)] = value(local, request, kept)
                if id(node) in objects and not isinstance(values[id(node)], _HISTORY_VALUES):
                    raise _Unresolvable()
                continue
            # Any other name must mean the same thing where the request stands.
            meant = prog.refs.get(id(node))
            if meant is not None and meant[0] == "global":
                meant = None
            here = next((scope[node.name] for scope in reversed(scopes) if node.name in scope),
                        None)
            if here != meant or (meant is not None and meant[0] != "param" and local is None):
                raise _Unresolvable()
        if id(source) in values:
            return values[id(source)]
        memo: dict = {}
        fresh = copy.deepcopy(source, memo)
        replace_nodes(fresh, {id(memo[key]): item for key, item in values.items()})
        if sum(1 for _ in _walk(fresh)) > _MAX_PAYLOAD_NODES:
            raise _Unresolvable()
        return fresh

    swaps: dict[int, ASTNode] = {}
    for read, *place in reads:
        try:
            swaps[id(read)] = value(*place)
        except (_Unresolvable, RecursionError):
            pass  # The codegen refuses this read by the local's name.
    for read, _binding, request, _kept in reads:
        if id(request) in in_order:
            swaps.pop(id(read), None)
    if swaps:
        replace_nodes(prog.program, swaps)
    return bool(swaps)


# The chart's own series a payload lowers on the requested bars, as a value
# and as a history object.
_VALUE_SERIES = frozenset({
    "open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4", "ask", "bid",
})
_HISTORY_SERIES = _VALUE_SERIES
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
        # (rule, global name, globals_ok) -> verdict: a global's value is
        # judged once however many reads share it.
        self.memo: dict = {}
        self.declared: dict = {}
        # The globals declared after the helper, the functions ahead of it.
        self.later: set[str] = set()
        self.ahead: set[str] = set()
        helper = prog.program.body.index(prog.funcs[func])
        for index, stmt in enumerate(prog.program.body):
            if isinstance(stmt, FuncDef) and index < helper:
                self.ahead.add(stmt.name)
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
                if (node.name in seen or value is None
                        or ("global", node.name) in self.prog.unstable):
                    return False
                key = ("numeric", node.name)
                if key not in self.memo:
                    if not self._numeric(value, seen | {node.name}):
                        return False  # an ancestor can have stopped the proof
                    self.memo[key] = True
                return True
            return node.name in _VALUE_SERIES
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
                # A request of Heikin-Ashi bars inside the payload: the codegen
                # makes it there (``_security_request_inside``).
                return "stop"
            return None
        if (isinstance(callee, Identifier) and callee.name == "input"
                and callee.name not in self.declared and callee.name not in self.prog.funcs
                and node.args and isinstance(node.args[0], Identifier)
                and node.args[0].name in _VALUE_SERIES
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

    def _inlined_numeric(self, name: str, node=None) -> bool:
        """The result of ``_inlined_function`` ``name`` (or ``node`` in its
        body) is a number or a bool: numeric literals, bar series, ``ta.*``,
        ``math.*``, ``int`` / ``float``, comparisons and logic, arithmetic
        and ternaries over them, its numeric locals and such calls. A
        parameter or a string is not."""
        if node is None:
            last = self.prog.funcs[name].body[-1]
            node = (last.value if isinstance(last, VarDecl)
                    else last.expr if isinstance(last, ExprStmt) else last)
        # This proof follows only functions already proved nonrecursive by
        # _inlined_function. Each local has its own declaration in the index.
        key = ("inlined number", name, id(node))
        if key not in self.memo:
            self.memo[key] = False
            self.memo[key] = self._numeric_result(name, node)
        return self.memo[key]

    def _numeric_result(self, name, node):
        if isinstance(node, (NumberLiteral, BoolLiteral, NaLiteral)):
            return True
        if isinstance(node, Identifier):
            ref = self.prog.refs.get(id(node))
            if ref is None:
                return node.name in _VALUE_SERIES
            decl = self.prog.decls.get(ref) if ref[0] == "local" else None
            return decl is not None and self._inlined_numeric(name, decl.value)
        if isinstance(node, BinOp):
            if node.op in ("==", "!=", "<", ">", "<=", ">=", "and", "or"):
                return True
            return (self._inlined_numeric(name, node.left)
                    and self._inlined_numeric(name, node.right))
        if isinstance(node, UnaryOp):
            return node.op == "not" or self._inlined_numeric(name, node.operand)
        if isinstance(node, Ternary):
            return (self._inlined_numeric(name, node.true_val)
                    and self._inlined_numeric(name, node.false_val))
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, MemberAccess):
                return True  # ``_inlined_expr`` admits ``ta.*`` and ``math.*`` only
            if callee.name in ("int", "float"):
                return True
            if callee.name == "nz":
                return bool(node.args) and self._inlined_numeric(name, node.args[0])
            return self._inlined_numeric(callee.name)
        return False

    def _inlined_expr(self, func: str, node, seen: frozenset) -> bool:
        if isinstance(node, _LITERALS):
            return True
        if isinstance(node, Identifier):
            ref = self.prog.refs.get(id(node))
            if ref is None:
                return node.name in _VALUE_SERIES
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
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
            from .codegen.tables import STREAM_MEMBERS

            return (node.object.name not in self.declared
                    and id(node.object) not in self.prog.refs
                    and (node.object.name, node.member) in STREAM_MEMBERS)
        if isinstance(node, Identifier):
            if node.name in self.prog.program_names:
                return globals_ok and self._judged(
                    "value", node, seen, globals_ok,
                    lambda declared, inner: self.value(declared, inner, globals_ok)
                    or self._user_call(declared, inner, globals_ok))
            return node.name in _VALUE_SERIES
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

    def argument(self, node, globals_ok: bool = True) -> bool:
        """``node``, the whole value of a read that is no history object, can
        stand in the payload where the script could write it itself: a call
        the builder inlines whole, of a function declared ahead of the
        helper, or a bar or price series at an offset that differs from bar
        to bar."""
        if isinstance(node, Subscript):
            return (isinstance(node.object, Identifier)
                    and node.object.name in _HISTORY_SERIES
                    and node.object.name not in self.prog.program_names
                    and self.value(node.index, globals_ok=globals_ok))
        return (self._user_call(node, frozenset(), globals_ok)
                and node.callee.name in self.ahead)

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


class _RequestFunctions:
    """The functions written for requests. A payload that takes a parameter
    of the function around it becomes a call::

        g(len) => request.security(syminfo.tickerid, "60", ta.highest(high, len))
        x = g(bar_index % 5 + 1)

    gives::

        g__pfreq1(len) => ta.highest(high, len)
        g__pfreq2() => g__pfreq1(bar_index % 5 + 1)
        g__pfctx1(len) => request.security(syminfo.tickerid, "60", g__pfreq2())
        x = g__pfctx1(bar_index % 5 + 1)

    The first one holds the payload as it is written. Every function on the
    way to the request, and the top level, has one more, which hands on the
    arguments as they are written there. So each argument is worked out once
    on the requested bar, whatever it looks like, as the argument of any
    function that a payload calls.

    A payload can also read a name that the function, or a block of the
    script, declares::

        g() =>
            top = high
            top := math.max(top, close)
            request.security(syminfo.tickerid, "60", top * 2)

    The lines above the request that the name has its value from then stand
    in the made function, ahead of the value, under names of their own::

        g__pfreq1() =>
            top__pfreq1 = high
            top__pfreq1 := math.max(top__pfreq1, close)
            top__pfreq1 * 2

    So do the lines above a call whose arguments read such a name. One of these
    lines can make a request, too, which then runs on the bars of the outer one.
    Where a parameter or a name of the function decides what that one asks for, it is
    worked out in the made function, in a round of its own (``unsettled``).

    And so do the lines around the request that change a list or an object which it
    names, where its bars run them (``requested_lines._Ways.shares``). They are lines of
    its function or its block, and the turns that the chart has for the requests around
    it. Those of the requests right of it in its own line stand behind the value. Where a
    line of the block writes a variable of the script, no function can hold the lines, and
    the script does (``steps``). So it does for the lines above a call in a block that change
    what the request in the called function reads (``_Ways.called_below``), for each such
    call its own.

    With ``ScriptIndex.whole_way`` that holds for each call on the way to the request, in a
    function too. A line above that leads to a request itself is taken without it, if nobody
    reads what the line gives: the function that it calls has a copy with the lines alone that
    change something, the chart's lines for its requests among them (``_without_requests``)::

        asks() =>
            pf_turn1 = add(box)
            request.security(syminfo.tickerid, "60", add(box))
        if reached
            a := asks()
            b := asks()

    gives, for the second call::

        asks__pfreq2() =>
            pf_turn1__pfreq2 = add(box)
            0
        asks__pfreq3() =>
            pf_own1__pfreq3 = asks__pfreq2()
            asks__pfreq1()"""

    def __init__(self, prog: ScriptIndex, runs: frozenset = frozenset()) -> None:
        self.prog = prog
        # The requests that take their own lines along (``request_key``); all
        # of them where there is none.
        self.runs = runs
        # An evaluator would run such lines on the chart's own list or object.
        self.shares = prog.ways().shares if runs else {}
        self.taken = taken_names(prog)
        self.names: dict[tuple, str] = {}
        # name -> those parameters of the function around it that it takes,
        # the lines ahead of its value, its value, the lines behind that.
        self.parts: dict[str, tuple[list[str], tuple, ASTNode, tuple]] = {}
        # name -> its definition: of copies, since the request can take another
        # call's value in the parameter's place.
        self.made: dict[str, FuncDef] = {}
        self.written: set[str] = set()
        # The names of those that make a request which isn't the same in them
        # (``_asks_the_same``), each with the functions that it leads to.
        self.unsettled: dict[str, set[str]] = {}
        # The call of the script from which ``_plan`` follows the way, and name -> the lines
        # above it that the script holds for the request there.
        self.top: FuncCall | None = None
        self.ahead: dict[str, list] = {}
        # The ids of the names that a value reads -> the lines around it.
        self.around: dict[tuple, tuple[tuple, tuple]] = {}
        # What ``_plan`` writes copies of: functions by their names, and by
        # their ids the requests that have one for each place of a call.
        self.copied: set[str] = set()
        self.placed: set[int] = set()
        # For ``ScriptIndex.whole_way``: the calls from ``top`` down that ``_plan`` follows;
        # function -> its copy without requests, and that -> its lines; the lines made for a
        # statement, by its id; and each of these with what it stands for, by the id of the line.
        self.way: list[FuncCall] = []
        self.bare: dict[str, str] = {}
        self.bare_lines: dict[str, list] = {}
        self.bared: dict[int, list] = {}
        self.stands_for: dict[int, tuple[ASTNode, ASTNode]] = {}

    @cached_property
    def _turned(self) -> set[tuple | None]:
        """The requests that the chart has a line for (``CHART_TURN_ANNOTATION``)."""
        return {chart_turn_of(node) for node in _walk(self.prog.program)}

    def takes_lines(self, request: FuncCall) -> bool:
        """Whether the payload of ``request`` reads a name that the function
        or the block around it declares, or its bars run other lines around it or above a
        call of its function, and this translation is to run it."""
        return bool((not self.runs or request_key(request) in self.runs) and (
            id(request) in self.shares or self.prog.own_names(_request_payload(request))
            or self.runs and id(request) in self.prog.ways().called_below))

    def call(self, path: tuple, request: FuncCall, place: int) -> FuncCall:
        """What ``request`` evaluates on the call path ``path``, the
        functions from the statement ``place`` of the script down with their
        arguments. It is empty for a request in a block of the script."""
        payload = _request_payload(request)
        func = path[-1][0] if path else None
        stem = func.rsplit(".", 1)[-1] if path else "request"
        name = self._make(stem, func, payload, (id(request),), request)
        made, lines = [name], self._lines_above_call(path, request)
        # The calls in functions on the way that stand below a line which the request runs.
        steps = (self.prog.ways().called_below.get(id(request), ()) if self.prog.whole_way else ())
        for index in reversed(range(len(path))):
            value = self._called(name, [], request)
            params, env = self.parts[name][0], path[index][1]
            if not params and not any(id(step) in steps for step in self.way[1:index + 1]):
                break
            args = []
            for param in params:
                arg, _caller_env = env.get(param, (None, None))
                if arg is None:
                    raise _Unresolvable(f"parameter '{param}' has no argument")
                args.append(arg)
            value = self._called(name, args, request)
            if lines and not index:
                break  # What this call reads of its block stands ahead of it.
            caller = path[index - 1][0] if index else None
            key = (name, *(self.argument_key(caller, arg) for arg in args))
            if index and id(self.way[index]) in steps:
                name = self._make(
                    stem, caller, value, (*key, id(self.way[index])), step=self.way[index],
                    roots=_worked_out_from(self.prog, request, path[index:]))
            else:
                name = self._make(stem, caller, value, key)
            made.append(name)
        shares = id(request) in self.shares
        if lines or shares or any(self.parts[name][1] for name in made):
            read = [self.parts[name][1:] for name in made]
            self._refuse_changed(request, [*read, value] if lines else read, place, lines)
        if lines:
            name = self._behind(lines, value, stem, request)
        call = self._called(name, [], request)
        call.annotations = {WRITTEN_PAYLOAD_ANNOTATION: copy.deepcopy(payload)}
        if lines:
            call.annotations[STEPS_ANNOTATION] = (*request_key(request), name)
        if lines or shares or id(request) in self.prog.ways().called_below and self.prog.whole_way:
            request.annotations = {**(request.annotations or {}), NEEDS_LINES_ANNOTATION: True}
        if (parts := (payload.annotations or {}).get(OBJECT_PARTS_ANNOTATION)) is not None:
            call.annotations[OBJECT_PARTS_ANNOTATION] = parts
        return call

    @staticmethod
    def _called(name: str, args: list, request: FuncCall) -> FuncCall:
        return FuncCall(callee=Identifier(name=name, loc=request.loc), args=args, loc=request.loc)

    def _lines_above_call(self, path: tuple, request: FuncCall) -> tuple:
        """The lines above ``top`` in its block of the script that ``request`` runs at the end
        of ``path``: those that what it reads there has its value from. None where none of
        them changes a variable, a list or an object of the script: the function that gives
        the value of ``top`` finds such lines itself (``_lines_around``)."""
        from .requested_lines import _index_of, _lines_to

        ways = self.prog.ways()
        if (not self.runs or not path
                or id(self.top) not in ways.called_below.get(id(request), ())):
            return ()
        home = ways.home(self.top)
        above = [stmt for block, line in _lines_to(home, self.top)[1:]
                 for stmt in block[:_index_of(block, line)]]
        roots = _worked_out_from(self.prog, request, path)
        if self.prog.whole_way:
            roots = self._with_the_scripts_lines(roots, ways.places[id(self.top)])
        lines, wanted = self._leading(above, roots, own_lines=True, turns=False, step=self.top)
        written = [self.stands_for.get(id(line), (line, line))[1] for line in lines]
        if not any(map(ways.changed_by, written)) and not (
                self.prog.whole_way and any(map(ways.asked_by, written))):
            return ()
        self._refuse_passes(home, self.top, wanted, lambda: ways._asked)
        return lines

    def _lines_above_step(self, owner: str, roots: list, step: FuncCall) -> tuple:
        """The lines above the call ``step`` in the function ``owner`` that ``roots``, what
        the request behind it reads, have their values from (``ScriptIndex.whole_way``)."""
        from .requested_lines import _index_of, _lines_to

        body, ways = self.prog.funcs[owner].body, self.prog.ways()
        above = [stmt for block, line in _lines_to(body, step)
                 for stmt in block[:_index_of(block, line)]]
        lines, wanted = self._leading(
            above, roots, own_lines=id(step) in ways._on_every_bar, turns=False)
        self._refuse_passes(body, step, wanted, lambda: ways._asked)
        return lines

    def _with_the_scripts_lines(self, roots: list, place: int) -> list:
        """``roots`` with the lines of the script ahead of ``place`` that they have their values
        from. One of these can read what a line of the block has given on the bar before."""
        body = self.prog.program.body
        return [*roots, *(body[index] for index in sorted(
            self.prog.ways().lines_above(place, roots)))]

    def _behind(self, lines: tuple, value: FuncCall, stem: str, request: FuncCall) -> str:
        """The function that gives ``value`` behind copies of ``lines``. It holds them
        itself, but where one of them writes a variable of the script: the script holds these
        for this call of it alone (``step_of``)."""
        from .requested_lines import written_by

        if not self._asks_the_same(lines) or any(id(node) in self.shares for node in _walk(lines)):
            raise _Unresolvable("it holds a request")
        name = self._fresh(stem)
        self.parts[name] = ([], lines, value, ())
        if any(written_by(self.prog, line) for line in lines):
            *steps, last = self._copied(self._body(lines, value, ()), name)
            self._mark(steps, (*request_key(request), name))
            self.ahead[name] = steps
            self.parts[name] = ([], (), last.expr, ())
        self.made[name] = self._definition(name, None)
        return name

    @staticmethod
    def _mark(steps: list, mark: tuple) -> None:
        """Mark ``steps`` as lines that the request with this ``mark`` alone runs."""
        for step in steps:
            step.annotations = {
                key: note for key, note in (step.annotations or {}).items()
                if key != CHART_TURN_ANNOTATION} | {REQUESTED_LINE_ANNOTATION: mark}

    def steps(self, request: FuncCall, place: int) -> tuple[list, ASTNode] | None:
        """The lines above ``request`` in a block of the statement ``place`` that its bars
        run, and its expression behind them, for the script to hold: no other request runs
        such a line, nor does the chart (``step_of``). None where a function can hold them
        (``call``), since none of them writes a variable of the script."""
        from .requested_lines import written_by

        payload = _request_payload(request)
        lines, behind = self._lines_around(None, payload, request)
        if not self.runs or not any(written_by(self.prog, line) for line in lines):
            return None
        if (not self._asks_the_same([*lines, payload, *behind])
                or any(id(node) in self.shares for node in _walk(lines))):
            raise _Unresolvable("it holds a request")
        self._refuse_changed(request, [lines, payload, behind], place)
        name = self._fresh("request")
        *steps, value = self._copied(self._body(lines, payload, behind), name)
        self._mark(steps, request_key(request))
        asked = value.expr
        asked.annotations = {
            **(asked.annotations or {}), WRITTEN_PAYLOAD_ANNOTATION: copy.deepcopy(payload)}
        request.annotations = {**(request.annotations or {}), NEEDS_LINES_ANNOTATION: True}
        return steps, asked

    def _refuse_changed(self, request: FuncCall, read: list, place: int, steps=()) -> None:
        """Refuse what is made for ``request`` where the way to it from the statement
        ``place`` changes a variable of the script that ``read`` names, all that is made:
        on the requested bar it runs ahead of that way. ``steps`` are the lines of the way
        that the script holds for this request. With ``ScriptIndex.whole_way`` the finished
        script tells it alone (``requested_lines._Ways._misses_a_change``)."""
        if self.prog.whole_way:
            return
        ways = self.prog.ways()
        on_the_way = ways.functions_to(self.prog.owner.get(id(request)))
        if on_the_way is None or ways.changes_first(
                request, read, on_the_way, place, self.top if on_the_way else None, steps):
            raise _Unresolvable("the script changes what it reads on the way to it")

    def argument_key(self, owner: str | None, arg) -> tuple:
        """What tells the value of ``arg``, written in ``owner``, from another
        one: a name can hold something else at each call."""
        try:
            lines = tuple(map(id, self._lines_around(owner, arg)[0]))
        except _Unresolvable:
            lines = None
        return self.prog.argument_key(arg), lines

    def _lines_around(self, owner: str | None, value,
                      request: FuncCall | None = None) -> tuple[tuple, tuple]:
        """The statements of ``owner`` (None: of the block of the script)
        above ``value`` that the names in it have their values from: they
        declare or write a variable, or change what a variable or a parameter
        holds. ``value`` is what ``request`` asks for, if there is one. Where its bars
        run other lines (``shares``), these are among them: the turns that the chart has
        for the requests around it, and each line of the function or the block that changes
        what it reads. The turns of the requests right of it in its own line come apart:
        they stand behind the value. A variable that a loop around ``value`` writes below
        it alone has its value from ahead of the loop (``requested_lines._written_below``)."""
        from .requested_lines import _index_of, _lines_to, _written_out, ahead_of_turns

        prog, ways = self.prog, self.prog.ways()
        reads, shares = prog.scope_names(value), id(request) in self.shares
        # A bar that passes the function by runs none of its own lines.
        own_lines = shares and (owner is None or id(request) in ways._on_every_bar)
        key = (id(request), *map(id, reads))
        if not (reads or shares) or key in self.around:
            return self.around.get(key, ((), ()))
        place = reads[0] if request is None else request

        def holds(part) -> bool:
            return any(node is place for node in _walk(part))

        body = prog.program.body if owner is None else prog.funcs[owner].body
        if owner is None:
            at = next(index for index, stmt in enumerate(body) if holds(stmt))
            body = body[ahead_of_turns(body, at):at + 1]
        way = _lines_to(body, place)
        above = [stmt for block, line in way for stmt in block[:_index_of(block, line)]]
        beyond: list = []
        if request is not None:
            own = request_key(request)
            right = {key for key in map(request_key, _written_out(way[-1][1])) if key > own}
            beyond = [stmt for stmt in above if shares and chart_turn_of(stmt) in right]
            above = [stmt for stmt in above if chart_turn_of(stmt) not in (own, *right)]
        roots = [value, *beyond]
        if prog.whole_way and owner is None:
            roots = self._with_the_scripts_lines(roots, at)
        ahead, wanted = self._leading(
            above, roots, own_lines, turns=shares, step=request if owner is None else None)
        self._refuse_passes(body, place, wanted, lambda: (
            ways._asked if prog.whole_way else () if request is None else ways.itself(
                request, set(map(chart_turn_of, ahead)))))
        self.around[key] = ahead, tuple(beyond)
        return self.around[key]

    def _leading(self, above: list, roots: list, own_lines: bool, turns: bool,
                 step: FuncCall | None = None) -> tuple[tuple, set[tuple]]:
        """Those of the lines ``above`` that the names in ``roots`` have their values from,
        and every name that these and the lines read. With ``own_lines`` the script's
        variables, lists and objects are among them, also behind a call, and with ``turns``
        all lines with which the chart works out what a request asks for are taken. Where they
        stand in a block of the script around ``step``, a request or a call, those are among
        them that change what a line ahead of the block reads on the next bar
        (``requested_lines._Ways.behind_lines_above``)."""
        from .requested_lines import (
            _changed, _changed_names, nodes_asked_for, with_other_names,
        )

        prog, ways = self.prog, self.prog.ways()

        def names_in(parts) -> set[tuple]:
            names = {prog.refs[id(read)] for read in prog.scope_names(parts)}
            # What a request in one of the lines asks to change can be the script's.
            if own_lines or prog.whole_way:
                names |= ways._names_behind(parts)[1]
            return names if step is None else names | ways.behind_lines_above(step, names)

        gives = {}
        for stmt in above:
            # What its requests change, their turns do, in a translation that has them.
            asked = nodes_asked_for(stmt) if self.runs else ()
            given = prog.declared(stmt) | _changed(
                prog, [node for node in _walk(stmt) if id(node) not in asked])
            if filled := _changed_names(prog, stmt, asked):
                given |= with_other_names(filled, ways.other_names)
            gives[id(stmt)] = {name for name in given if name[0] != "global"} | (
                ways.changed_by(stmt) if own_lines else set())
        wanted = names_in(roots)
        if prog.whole_way:
            for stmt in above:
                gives[id(stmt)] |= ways.asked_by(stmt)
            return self._leading_without_requests(above, gives, wanted, names_in, turns)
        taken: set[int] = set()
        while more := [stmt for stmt in above if id(stmt) not in taken and (
                turns and chart_turn_of(stmt) is not None
                or not wanted.isdisjoint(gives[id(stmt)]))]:
            taken.update(map(id, more))
            wanted |= names_in(more)
        return tuple(stmt for stmt in above if id(stmt) in taken), wanted

    def _leading_without_requests(self, above: list, gives: dict[int, set], wanted: set[tuple],
                                  names_in, turns: bool) -> tuple[tuple, set[tuple]]:
        """``_leading``, but for each line that leads to a request itself what
        ``_without_requests`` gives, unless one of the others reads what the line gives."""
        from .requested_lines import given_names

        taken: dict[int, list] = {}
        entire: set[int] = set()
        grown = True
        while grown:
            grown = False
            for stmt in above:
                key = id(stmt)
                if key in entire or not (turns and chart_turn_of(stmt) is not None
                                         or not wanted.isdisjoint(gives[key])):
                    continue
                if not self._asks(stmt) or not wanted.isdisjoint(given_names(self.prog, stmt)):
                    entire.add(key)
                    taken[key] = [stmt]
                elif key in taken:
                    continue
                else:
                    if key not in self.bared:
                        self.bared[key] = self._without_requests(stmt)
                    taken[key] = self.bared[key]
                wanted |= names_in([*taken[key], *self._lines_of_copies(taken[key])])
                grown = True
        return tuple(line for stmt in above for line in taken.get(id(stmt), ())), wanted

    def _asks(self, root) -> bool:
        """Whether ``root`` makes a request, itself or in a function that it calls."""
        from .requested_lines import _calls_in

        return any(map(_request_name, _calls_in(self.prog, [root])))

    def _without_requests(self, stmt: ASTNode) -> list:
        """The lines that change the lists and objects that ``stmt`` changes, with no request
        behind them: for one that leads to a request, where nobody reads what ``stmt`` gives.
        What its requests ask to change, the chart's lines for them do, which are among these."""
        from .requested_lines import _calls_in, _changed_names, _tuple_size, names_after

        prog = self.prog
        if not self._asks(stmt):
            return [stmt]
        for request in _calls_in(prog, [stmt]):
            if (_request_name(request) and request_key(request) not in self._turned
                    and _changed_names(prog, _request_payload(request))):
                raise _Unresolvable("it holds a request")  # Whose change has no line on the chart.
        if (isinstance(stmt, VarDecl) and (stmt.is_var or stmt.is_varip)
                or isinstance(stmt, Assignment) and not isinstance(stmt.target, Identifier)):
            # It runs on one bar alone, or what it changes takes what a request gives.
            raise _Unresolvable("it holds a request")
        fresh = names_after("pf_own", self.taken)
        value = stmt.expr if isinstance(stmt, ExprStmt) else getattr(stmt, "value", None)
        block = value if isinstance(value, _BLOCK_VALUES) else stmt
        lines: list = []
        if isinstance(block, _BLOCK_VALUES):
            loop = isinstance(block, (ForStmt, ForInStmt, WhileStmt))
            heads = _heads_of(block)
            if any(map(self._asks, heads)) or loop and any(
                    isinstance(node, (BreakStmt, ContinueStmt)) for node in _walk(block.body)):
                raise _Unresolvable("it holds a request")
            # The next pass reads what the head of a loop does.
            read = {prog.refs[id(node)] for node in _walk(heads)
                    if id(node) in prog.refs} if loop else set()

            def arm(body: list) -> list:
                return self._changing_lines(body, read) or [VarDecl(
                    name=fresh(), value=NumberLiteral(value=0, loc=stmt.loc), loc=stmt.loc)]

            if isinstance(block, SwitchStmt):
                bodies = {"cases": [(case, arm(body)) for case, body in block.cases],
                          "default_body": self._changing_lines(block.default_body, read)}
            elif isinstance(block, IfStmt):
                bodies = {"body": arm(block.body),
                          "else_body": self._changing_lines(block.else_body, read)}
            else:
                bodies = {"body": arm(block.body)}
            lines = [replace(block, loc=stmt.loc, **bodies)]
            self.stands_for[id(lines[0])] = lines[0], block
            return lines
        for call in self._changing_calls(value):
            made = self._copy_without_requests(call)
            size = _tuple_size(prog, call) if made is call else 0
            lines.append(
                TupleAssign(names=[fresh() for _part in range(size)], value=made, loc=stmt.loc)
                if size else VarDecl(name=fresh(), value=made, loc=stmt.loc))
            self.stands_for[id(lines[-1])] = lines[-1], stmt
        return lines

    def _changing_lines(self, body: list, read=frozenset()) -> list:
        """``_without_requests`` of those lines of ``body`` that change a list or an object, and
        the lines that these, or the names ``read``, have a value from."""
        from .requested_lines import _changed_names, given_names

        prog, asked, read = self.prog, self.prog.ways()._payloads, set(read)
        taken: dict[int, list] = {}
        grown = True
        while grown:
            grown = False
            for stmt in body:
                needed = not read.isdisjoint(given_names(prog, stmt))
                if needed and self._asks(stmt):
                    raise _Unresolvable("it holds a request")  # And a change takes what it gives.
                if id(stmt) in taken or not needed and not _changed_names(prog, stmt, asked):
                    continue
                taken[id(stmt)] = lines = self._without_requests(stmt)
                read |= {prog.refs[id(node)] for node in _walk(lines) if id(node) in prog.refs}
                grown = True
        return [line for stmt in body for line in taken.get(id(stmt), ())]

    def _changing_calls(self, value) -> list[FuncCall]:
        """The calls in ``value`` that change a list or an object, in their order. What a
        request there asks for has a line of its own on the chart."""
        from .requested_lines import _changed_names, _definitions, _written_into

        prog, asked = self.prog, self.prog.ways()._payloads

        def changes_itself(call: FuncCall) -> bool:
            """Whether ``call`` does, and not only what it is given."""
            given = {id(part) for part in _walk([call.args, call.kwargs])}
            return bool(_definitions(prog, call) or _written_into(prog, call) is not None) and bool(
                _changed_names(prog, call, asked | given))

        found, pending = [], [value]
        while pending:
            node = pending.pop()
            if isinstance(node, (dict, list, tuple)):
                parts = node.values() if isinstance(node, dict) else node
            elif (not isinstance(node, ASTNode) or _request_name(node)
                    or not _changed_names(prog, node, asked)):
                continue
            elif isinstance(node, FuncCall) and changes_itself(node):
                found.append(node)
                continue
            else:
                skipped = (node.true_val, node.false_val) if isinstance(node, Ternary) else (
                    node.right,) if isinstance(node, BinOp) and short_circuits(node) else ()
                if isinstance(node, _BLOCK_VALUES) or _changed_names(prog, skipped, asked):
                    raise _Unresolvable("it holds a request")  # A bar can pass the change by.
                parts = _children(node)
            pending.extend(reversed(list(parts)))
        return found

    def _copy_without_requests(self, call: FuncCall) -> FuncCall:
        """``call``, or the same call of a copy of its function that only has the lines which
        change something (``_changing_lines``), where that leads to a request."""
        prog = self.prog
        if not self._asks(call):
            return call
        name = prog.call_target(call) if id(call) in prog.call_ids else None
        function = prog.funcs.get(name)
        if (not isinstance(function, FuncDef) or name in prog.overloaded
                or any(map(self._asks, (*call.args, *call.kwargs.values())))):
            raise _Unresolvable("it holds a request")
        if name not in self.bare:
            made, lines = self._fresh(name), self._changing_lines(function.body)
            nothing = ExprStmt(
                expr=NumberLiteral(value=0, loc=function.loc), loc=function.loc)
            self.made[made] = FuncDef(
                name=made, params=list(function.params), body=self._copied([*lines, nothing], made),
                loc=function.loc, annotations={
                    **copy.deepcopy(function.annotations or {}), REQUEST_FUNCTION_ANNOTATION: True})
            self.bare[name], self.bare_lines[made] = made, lines
        return replace(call, callee=replace(call.callee, name=self.bare[name]))

    def _copies_in(self, parts) -> list[str]:
        """The copies without requests that ``parts`` call, those that one of them calls ahead
        of it."""
        found: list[str] = []
        for node in _walk(parts):
            name = node.callee.name if isinstance(node, FuncCall) and isinstance(
                node.callee, Identifier) else None
            if name in self.bare_lines:
                found += [other for other in (*self._copies_in(self.bare_lines[name]), name)
                          if other not in found]
        return found

    def _lines_of_copies(self, parts) -> list:
        """The lines of ``_copies_in``."""
        return [line for name in self._copies_in(parts) for line in self.bare_lines[name]]

    def copies_for(self, parts) -> list[FuncDef]:
        """The definitions of ``_copies_in`` that nothing has written yet."""
        fresh = [name for name in self._copies_in(parts) if name not in self.written]
        self.written.update(fresh)
        return [self.made[name] for name in fresh]

    def _refuse_passes(self, body: list, place: ASTNode, wanted: set[tuple], asked) -> None:
        """Refuse a value that takes one of the names ``wanted`` from the pass before of a loop
        around ``place`` in ``body``: not what each pass declares, nor what the requests ask
        for, which have the one value of the requested bar in all of them. ``asked()`` gives
        the ids of the nodes of that."""
        from .requested_lines import _changed, _written_below

        prog = self.prog
        for loop in _walk(body):
            if not isinstance(loop, (ForStmt, ForInStmt, WhileStmt)) or not any(
                    node is place for node in _walk(loop)):
                continue
            left_out = {*asked(), *_written_below(loop, {id(place)})}
            changed = (prog.ways()._given_in([loop], left_out) if prog.whole_way else _changed(
                prog, [node for node in _walk(loop) if id(node) not in left_out]))
            handed_on = (prog.declared(loop) | changed) - {
                name for node in _walk(loop.body)
                if not (isinstance(node, VarDecl) and (node.is_var or node.is_varip))
                for name in prog.declared(node)}
            if not wanted.isdisjoint(handed_on):
                raise _Unresolvable("its value differs from pass to pass of a loop")

    def _asks_the_same(self, root) -> bool:
        """Whether each request that ``root`` makes, itself or in a function it
        calls, is the same one in a function made for another request: neither
        a parameter nor a name of a function decides what it asks for, and
        ``_plan`` writes no copy of it or of a function on the way to it."""
        prog, seen, pending = self.prog, set(), [root]
        while pending:
            for node in _walk(pending.pop()):
                if _request_name(node) and (
                        id(node) in self.placed
                        or prog.depends_on_scope([*node.args, *node.kwargs.values()])):
                    return False
                if id(node) in prog.call_ids and (name := prog.call_target(node)) not in seen:
                    if name in self.copied:
                        return False
                    seen.add(name)
                    pending.append(prog.funcs[name].body)
        return True

    def _make(self, stem: str, owner: str | None, value: ASTNode, key: tuple,
              request: FuncCall | None = None, *, step: FuncCall | None = None, roots=()) -> str:
        """The function that gives ``value``, written in ``owner``: what
        ``request`` asks for, or a call on the way to it. For the call ``step`` it runs the
        lines above that which lead to ``roots``, too (``_lines_above_step``)."""
        if key in self.names:
            return self.names[key]
        lines, behind = (self._lines_around(owner, value, request) if step is None
                         else (self._lines_above_step(owner, [value, *roots], step), ()))
        taken = [*lines, value, *behind]
        settled = self._asks_the_same(taken)
        if not settled and not self._can_wait(taken):
            raise _Unresolvable("it holds a request")
        reads = set()
        for node in _walk(taken):
            binding = self.prog.refs.get(id(node)) if isinstance(node, Identifier) else None
            if binding is None or binding[0] != "param":
                continue
            if binding[1] != owner or binding in self.prog.unstable:
                raise _Unresolvable(f"'{node.name}' is a variable of the function")
            reads.add(binding[2])
        params = [p for p in self.prog.funcs[owner].params if p in reads] if owner else []
        name = self._fresh(stem)
        self.names[key] = name
        self.parts[name] = (params, lines, value, behind)
        self.made[name] = self._definition(name, owner)
        if not settled:
            self.unsettled[name] = self._led_to(taken)
        return name

    def _can_wait(self, taken: list) -> bool:
        """Whether the next round can work out the requests that ``taken`` makes, in the
        function that is made of it. It doesn't know which method a call in a copy of these
        lines means. And each request in them that reads a name of the function takes the
        lines above it along once more (``_MAX_LINKED_REQUESTS``). With
        ``ScriptIndex.whole_way`` none of them may change anything."""
        from .requested_lines import _calls_in, _changed_names

        prog, nodes = self.prog, list(_walk(taken))
        linked = [node for node in nodes
                  if _request_name(node) and prog.own_names(_request_payload(node))]
        return len(linked) <= _MAX_LINKED_REQUESTS and not any(
            id(node) in prog.method_targets for node in nodes) and not (prog.whole_way and any(
                _request_name(call) and _changed_names(prog, _request_payload(call))
                for call in _calls_in(prog, [taken])))

    def _led_to(self, root) -> set[str]:
        """The functions that ``root`` leads to."""
        from .requested_lines import _nodes_behind

        prog = self.prog
        return {prog.call_target(node) for node in _nodes_behind(prog, [root])
                if id(node) in prog.call_ids}

    def _fresh(self, stem: str) -> str:
        """A name that nothing has yet."""
        number = 1
        while (name := f"{stem}__pfreq{number}") in self.taken:
            number += 1
        self.taken.add(name)
        return name

    def definitions(self, call: FuncCall) -> list[FuncDef]:
        """The functions ``call`` needs that no earlier call did, callees first, behind the
        lines that the script holds for its request."""
        needed, ahead, copies = [], [], []
        while (isinstance(call, FuncCall) and isinstance(call.callee, Identifier)
               and (name := call.callee.name) in self.parts and name not in self.written):
            self.written.add(name)
            needed.append(self.made[name])
            ahead += self.ahead.get(name, ())
            copies += self.copies_for([self.parts[name][1], self.ahead.get(name, ())])
            call = self.parts[name][2]
        return copies + ahead + needed[::-1]

    def _body(self, lines: tuple, value: ASTNode, behind: tuple) -> list:
        """The lines that give ``value`` and run ``behind`` after it, ``value`` last."""
        from .requested_lines import _lines_for, names_after

        held, given = [], value
        if behind:
            held, given = _lines_for(
                self.prog, value, names_after("pf_own", self.taken), value.loc, None)
        return [*lines, *held, *behind, ExprStmt(expr=given, loc=value.loc)]

    def _copied(self, body: list, name: str) -> list:
        """A copy of ``body`` whose own names end as ``name`` does."""
        memo: dict = {}
        copied = copy.deepcopy(body, memo)
        _rename_locals(self.prog, body, memo, name[name.rindex("__pfreq"):], self.taken,
                       self.stands_for)
        self.prog.title_inputs(body, memo)
        return copied

    def _definition(self, name: str, owner: str | None) -> FuncDef:
        params, lines, value, behind = self.parts[name]
        body = self._copied(self._body(lines, value, behind), name)
        notes = {REQUEST_FUNCTION_ANNOTATION: True,
                 "param_type_hints": [], "param_defaults": [None] * len(params)}
        if owner is not None:
            source = self.prog.funcs[owner]
            written = source.annotations or {}
            notes.update((key, written[key]) for key in ("lowered_from", "source_dialect")
                         if key in written)
            notes["copied_history_parameters"] = tuple(
                param for param in written.get("copied_history_parameters", ()) if param in params)
            kinds = written.get("param_qualifiers") or written.get("method_param_qualifiers")
            for param in params:
                index = source.params.index(param)
                hints = written.get("param_type_hints") or []
                notes["param_type_hints"].append(hints[index] if index < len(hints) else None)
                if kinds:
                    notes.setdefault("param_qualifiers", []).append(kinds[index])
        return FuncDef(name=name, params=list(params), body=body,
                       is_single_expr=len(body) == 1, loc=value.loc, annotations=notes)


def _heads_of(block) -> list:
    """What the statement ``block`` works out outside of its blocks."""
    if isinstance(block, SwitchStmt):
        heads = [block.expr, *(case for case, _body in block.cases)]
    elif isinstance(block, ForStmt):
        heads = [block.start, block.end, block.step]
    else:
        heads = [block.iterable if isinstance(block, ForInStmt) else block.condition]
    return [head for head in heads if head is not None]


def _write_block_functions(prog: ScriptIndex) -> bool:
    """Put the call of a function made for it in the place of each payload
    that reads a name of a block of the script, or whose bars run other lines around
    the request. Where one of these writes a variable of the script, they stand ahead of
    the block's statement instead (``_RequestFunctions.steps``). Whether there was one."""
    from .requested_lines import ahead_of_turns

    body = prog.program.body
    ahead: dict[int, list] = {}
    for request in prog.requests.get(None, ()):
        if not prog.made.takes_lines(request):
            continue
        place = prog.ways().places[id(request)]
        try:
            if (steps := prog.made.steps(request, place)) is None:
                asked = prog.made.call((), request, place)
                lines = prog.made.definitions(asked)
            else:
                lines, asked = steps
                lines = [*prog.made.copies_for(lines), *lines]
        except _Unresolvable:
            continue  # The codegen refuses this read by the name.
        ahead.setdefault(ahead_of_turns(body, place), []).extend(lines)
        replace_nodes(request, {id(_request_payload(request)): asked})
    prog.program.body = [part for index, stmt in enumerate(body)
                         for part in (*ahead.get(index, ()), stmt)]
    return bool(ahead)


def _payload_values(prog: ScriptIndex, func: str, request: FuncCall, reads: list[Identifier],
                    env: dict) -> tuple:
    """Each parameter ``reads`` reads, with its value on this call path, when
    the builder lowers that value on the requested bars in the place of every
    read of it (``_Lowered``): a history object, a ``ta.*`` length or history
    index, a value -- naming no global under a builtin rendered on the
    chart's terms (``nz(g)`` would read the chart's ``g``)."""
    if prog.made is not None and prog.made.takes_lines(request):
        raise _Unresolvable("it reads a variable of the function")
    objects, lengths, offsets, rendered = _payload_positions(prog, request)
    lowered = _Lowered(prog, func)
    # Only bindings visible at this request could capture a substituted read.
    shadowing = set().union(*prog.request_scopes[id(request)])
    values = []
    for param in sorted({prog.refs[id(read)][2] for read in reads}):
        arg, caller_env = env.get(param, (None, None))
        if arg is None:
            raise _Unresolvable(f"parameter '{param}' has no argument")
        value = prog.resolve_payload(arg, caller_env)
        uses = [r for r in reads if prog.refs[id(r)][2] == param]
        if all(id(read) in lengths for read in uses):
            # Equal fixed lengths give one request signature. Follow only
            # stable aliases: inputs with equal defaults can still differ.
            length = _alias_value(prog, value)
            if isinstance(length, NumberLiteral) and isinstance(length.value, int):
                value = length
        for read in uses:
            if id(read) in objects:
                ok = lowered.history(value, globals_ok=id(read) not in rendered)
            elif id(read) in lengths:
                # Only a length must be fixed. Put a varying offset in the
                # request so both history discovery and evaluation see it.
                ok = lowered.length(value) or (
                    id(read) in offsets and lowered.value(value, globals_ok=id(read) not in rendered))
            else:
                ok = (lowered.value(value, globals_ok=id(read) not in rendered)
                      or lowered.argument(value, globals_ok=id(read) not in rendered)
                      or id(read) in offsets and lowered.length(value))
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


def _names_another_symbol(prog: ScriptIndex, symbol) -> bool:
    """Whether ``symbol`` is a text of the script, or an input that starts with
    one. The chart's is written as an empty text or by its name."""
    if is_input_call(symbol):
        symbol = prog.immutable_source(
            symbol.args[0] if symbol.args else symbol.kwargs.get("defval"))
    return isinstance(symbol, StringLiteral) and not is_chart_symbol(symbol)


def _reached(prog: ScriptIndex, traced=frozenset()) -> set[str]:
    """The functions and methods that a line of the script calls, itself or
    through another one, by the names ``ScriptIndex.owner`` has for them.
    Where nothing tells which method a call means, every method of that name
    counts, and so does one that a trace names (``traced``)."""
    methods: dict[str, set[str]] = {}
    for stmt in prog.program.body:
        if isinstance(stmt, MethodDef):
            key = prog.definition_key(stmt)
            methods.setdefault(stmt.name, set()).add(
                key if key in prog.funcs else f"method {stmt.name}")
    bound: dict[int, set[str]] = {}
    for call_id, key in prog.method_bindings:
        bound.setdefault(call_id, set()).add(key)
    called = {None: {key for name in traced for key in methods.get(name, ())}}
    for call in _walk(prog.program.body):
        if isinstance(call, FuncCall):
            inside = called.setdefault(prog.owner.get(id(call)), set())
            inside |= bound.get(id(call)) or methods.get(_callee_name(call), set())
            if id(call) in prog.call_ids:
                inside.add(prog.call_target(call))
    out: set[str] = set()
    pending = [None]
    while pending:
        new = called.get(pending.pop(), set()) - out
        out |= new
        pending.extend(new)
    return out


def _mark_unreached(prog: ScriptIndex, reached: set[str]) -> bool:
    """Mark the requests that no line reaches, and their parameter reads.
    Whether there was one without the mark.

    Their evaluators never run and must not lower a payload whose arguments
    have no call-site bindings.
    """
    marked = False
    for owner, requests in prog.requests.items():
        if owner is not None and owner not in reached:
            for request in requests:
                marked = marked or DEAD_ANNOTATION not in (request.annotations or {})
                request.annotations = {**(request.annotations or {}),
                                       DEAD_ANNOTATION: True}
                for read in _payload_params(prog, owner, request):
                    read.annotations = {**(read.annotations or {}),
                                        UNREACHED_ANNOTATION: True}
    return marked


def _type_context_params(prog: ScriptIndex, owned: dict, leads: set[str]) -> None:
    """Declare ``string`` every untyped helper parameter that carries a
    request's symbol, timeframe or currency as it is -- the request's own
    argument, or passed on whole to such a parameter of another helper. TradingView
    requires a string there; a helper reached only through another helper's
    parameter otherwise defaults the parameter to ``double`` while its
    caller passes a string, which does not compile."""
    carriers: dict[str, set[str]] = {}

    def carried_params(arg, func: str, seen=None) -> set[str]:
        # Each query forms a union over all reachable declarations.
        if seen is None:
            seen = set()
        if isinstance(arg, ExprStmt):
            return carried_params(arg.expr, func, seen)
        binding = prog.refs.get(id(arg)) if isinstance(arg, Identifier) else None
        if binding is not None and binding[0] == "param" and binding[1] == func:
            return {binding[2]}
        if binding is not None and binding[0] == "local" and binding not in seen:
            seen.add(binding)
            sources = [prog.decls[binding].value]
            sources.extend(write.value for write in prog.writes.get(binding, ())
                           if write.op == ":=")
            return set().union(*(carried_params(source, func, seen)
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


@dataclass(frozen=True)
class SecurityRebindPlan:
    """Shared replay plan for one top-level statement in ``request.security``.

    Both analysis (``_complete_security_replays``) and codegen
    (``_emit_security_rebind_stmt``) consume this plan so they agree on
    which statements, control flow and block locals are emitted, which
    expressions they evaluate, and which control statement blocks replay.
    """

    active_stmt_ids: frozenset[int]
    evaluated_exprs: tuple[ASTNode, ...]
    can_replay: bool
    blocker: ASTNode | None
    local_ident_ids: frozenset[int] = frozenset()


def written_array(node) -> str | None:
    """The script's array that the call ``node`` changes, where the analyzer
    keeps the call among the lines that write it."""
    if not isinstance(node, FuncCall):
        return None
    receiver = (node.annotations or {}).get(ARRAY_WRITE_ANNOTATION)
    return receiver.name if receiver is not None else None


def names_written_below(names, bindings, lines_above) -> dict[int, set[str]]:
    """By statement, those of ``names`` that it writes only below the request
    (``SecurityCallInfo.lines_above``).

    The statement that holds the request can stand above it for one variable
    and below it for another."""
    below: dict[int, set[str]] = {}
    for name in names:
        info = bindings.get(name)
        if info is not None and name in lines_above:
            for stmt in info.source_stmts[lines_above[name]:]:
                below.setdefault(id(stmt), set()).add(name)
    return below


def plan_security_rebind_stmt(
    root: ASTNode,
    target_names: set[str] | frozenset[str],
    identifier_binding_scopes: dict[int, str | None],
    series_decl_nodes: set[int] | frozenset[int] = frozenset(),
    stateful_loops: set[int] | frozenset[int] = frozenset(),
) -> SecurityRebindPlan:
    """Compute which statements under ``root`` replay writes to ``target_names``.

    Top-level declarations, assignments, calls that change an array (see
    ``written_array``), ``if``, ``switch``, ``for`` and
    ``while`` statements can be replayed together with plain block locals and
    loop ``break``/``continue`` jumps that feed them. ``for...in`` loops,
    tuple declarations, persistent or history-read block locals, and TA calls
    inside loops (or reading block locals) cannot be replayed. Nor can a loop
    of ``stateful_loops`` that writes a target: its passes step what a bar has
    one slot for.
    """
    from .analyzer.value_bindings import ValueBindings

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
        if written_array(node) in targets:
            return True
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
                if id(stmt) in stateful_loops and has_unemitted_write(stmt, env, set()):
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
                if id(stmt) in stateful_loops and has_unemitted_write(stmt, env, set()):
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

            if isinstance(stmt, ExprStmt) and written_array(stmt.expr) in target_names:
                if any(has_unemitted_write(child, env, needed_locals)
                       for child in syntax_children(stmt.expr)):
                    record_unreplayable(ctrl)
                active_ids.add(id(stmt))
                visit_expr_active(stmt.expr, env, in_loop, ctrl)
                return True, False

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
