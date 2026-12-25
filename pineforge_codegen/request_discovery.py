"""The other symbols' data a script requests, listed before it runs.

``transpile_full(...)["requests"]`` names every request site that reads
another symbol's feed, so a host can fetch the bars a run needs before it
starts it. A run supplies another symbol's bars as one feed per (symbol
string, timeframe) and the engine looks a site's feed up byte for byte
(``codegen/emit_top.py``, ``_emit_foreign_security_registration``), so each
entry states both the way registration computes them:

    {"line": 7, "fn": "request.security",
     "symbol":    {"kind": "input", "title": "Other symbol", "default": "BINANCE:ETHUSDT"},
     "timeframe": {"kind": "chart"},
     "lookahead": false, "gaps": false, "ignore_invalid_symbol": false}

The sites are the registrations the C++ makes: ``request.security`` of
another symbol that the support checker lowered onto its feed
(``external_requests.FEED_LOWERING``), one entry per context a helper's call
paths give it (``security_contexts``), with the feed column a footprint reads
(``column``). A site whose value reaches display and alert sinks only is
lowered to ``na`` and reads nothing, a helper nothing reaches never runs, and a
text that is no timeframe registers nothing: none of them is listed. A request
that is opened where its line is reached
(``security_contexts.OPENED_ANNOTATION``) is listed once for each symbol,
timeframe and currency the script names for it. A request inside others is
listed once for each of them, with that one's symbol and timeframe where it
names none. A deferred refusal -- another symbol's
request whose value can reach a trade but that no feed can serve -- is listed
with an ``unresolvable`` symbol: its first read stops the run.
Every other request reads no feed: the chart's symbol, ``request.*`` of
fundamentals (recorded series, not bars) and ``request.security_lower_tf`` of
another symbol (it stops the run where it is evaluated).

Names are expanded as registration expands them
(``_substitute_tf_input_reads``: the expression the C++ renders and the run
evaluates before the first bar), and a ``value`` is computed only over
``ScriptIndex.registration_value``'s grammar -- literals, inputs at their
defaults, ``+ == != and or not``, float ordering, ternaries and ``ticker.inherit`` /
``standard`` -- so discovery states a value where the run computes the same
one from the same expression.

A site with a currency target also describes the target and the key of the
converted request, including when the underlying symbol is the chart's. The
instrument feed itself is still looked up by symbol and timeframe.
"""

from __future__ import annotations

from .ast_nodes import (
    BinOp, BoolLiteral, ExprStmt, FuncCall, Identifier, MemberAccess, NaLiteral,
    NumberLiteral, StringLiteral, Subscript, SwitchStmt, Ternary, UnaryOp,
)
from .builtin_constants import CONSTANT_GROUPS
from .codegen.constant_fold import fold_constant_expression, takes_arm
from .errors import CompileError, Phase
from .external_requests import FEED_LOWERING, LOWERING_ANNOTATION, _nodes, security_request_key
from .limits import syntax_children
from .pine_spelling import is_input_call, pine_string_literal
from .requested_lines import authored_payload
from .security_contexts import (
    ScriptIndex, _fixed_input, _reached, context_key, is_chart_symbol, is_ticker_new,
    request_arguments, ticker_symbol_arg,
)
from .signatures import INPUT_FUNCTIONS
from .symbols import PineType
from .support_checker import PINE_TF_SUFFIXES

# A deferred refusal's lowering (``support_checker._lower_no_data_request``).
_UNPINNED_LOWERING = "unpinned"
# The chart's own timeframe where a fold meets ``timeframe.period``.
_CHART = object()
_UNKNOWN = object()
# A folded value longer than any symbol or timeframe is no key.
_MAX_VALUE_CHARS = 1024
# Names a fold follows, one through another, and nodes it visits, before it
# gives up (the value is then unknown).
_MAX_FOLD_DEPTH = 256
_MAX_FOLD_STEPS = 100_000


class _Fold:
    """One value's fold: each name expanded and folded once."""

    def __init__(self, gen) -> None:
        self.gen = gen
        self.names: dict[str, object] = {}
        self.steps = 0
_PRECEDENCE = {"or": 1, "and": 2, "==": 3, "!=": 3, "<": 4, "<=": 4, ">": 4, ">=": 4,
               "+": 5, "-": 5, "*": 6, "/": 6, "%": 6}


def request_sites(program, traced=frozenset()) -> list[FuncCall]:
    """The scalar and array requests the support checker lowered onto
    another symbol's feed or to a deferred refusal, outside the helpers
    nothing reaches (``security_contexts._reached``): taken before the pass
    that replaces a refusal by its ``na`` (``lower_no_data_requests``)."""
    sites = [node for node in _nodes(program)
             if isinstance(node, FuncCall) and _call_name(node) in (
                 ("request", "security"), ("request", "security_lower_tf"))
             and (node.annotations or {}).get(LOWERING_ANNOTATION)
             in (FEED_LOWERING, _UNPINNED_LOWERING)]
    if not sites:
        return sites
    index = ScriptIndex(program)
    reached = _reached(index, traced)
    return [site for site in sites
            if (owner := index.owner.get(id(site))) is None or owner in reached]


def discover_requests(gen, ctx, sites: list[FuncCall]) -> list[dict]:
    """The requests of another symbol's data (module docstring), by line,
    each distinct entry once."""
    entries: list[tuple[tuple, dict]] = []
    mutable_reads = set(gen._security_tf_mutable_reads)

    def add(loc, function: str, entry: dict) -> None:
        entry = {"line": loc.line if loc is not None else None, "fn": f"request.{function}",
                 **entry}
        where = (loc.line or 0, loc.col or 0) if loc is not None else (0, 0)
        entries.append(((*where, len(entries)), entry))

    budget = getattr(gen, "_budget", None)
    requested = [info for info in gen._security_eval_info
                 if (info.get("foreign") and not info.get("chart_only")
                     or info.get("currency_node") is not None)
                 and info.get("series_tf_invalid") is None
                 and not info.get("beside_plain")]
    index = (ScriptIndex(ctx.ast) if any(item.get("opened") for item in gen._security_calls)
             else None)
    run_on: dict[int, list[tuple[dict, dict]]] = {}

    def bars(sec_id: int, expand: bool) -> list[tuple[dict, dict]]:
        """The symbol and the timeframe of each kind of bars a request runs on."""
        if sec_id not in run_on:
            item = gen._security_calls[sec_id]
            asked_by = item.get("asked_by", ()) if gen._security_inherits(item) else ()
            callers = [pair for outer in asked_by for pair in bars(outer, expand)]
            if not callers or item.get("read_by_chart"):
                callers.append(None)
            run_on[sec_id] = [
                pair for caller in callers
                for pair in _bars(gen, index if item.get("opened") else None,
                                  gen._security_eval_info[sec_id], caller, expand)]
        return run_on[sec_id]

    try:
        for info in requested:
            # Past the time budget the rest are listed as written, unexpanded:
            # discovery never fails a script that transpiled.
            expand = _within(budget)
            item = gen._security_calls[info["sec_id"]]
            entry = {
                "symbol": None, "timeframe": None,
                "lookahead": (_guarded(
                    _flag, gen, info.get("lookahead_value"), expand=expand)
                    if info.get("lookahead_expr") else info["lookahead_on"]),
                "gaps": (_guarded(
                    _flag, gen, info.get("gaps_value"), expand=expand)
                    if info.get("gaps_expr") else info["gaps_on"]),
                "ignore_invalid_symbol": _guarded(
                    _flag, gen, info.get("ignore_invalid_node"), expand=expand),
            }
            contexts = [{**entry, "symbol": symbol, "timeframe": timeframe}
                        for symbol, timeframe in bars(info["sec_id"], expand)]
            if (currency := info.get("currency_node")) is not None:
                values = [StringLiteral(value="") if isinstance(value, NaLiteral) else value
                          for value in index.taken_values(currency)] if item.get("opened") else []
                contexts = [
                    {**context, "currency": _guarded(_currency, gen, value, expand=expand)}
                    for context in contexts for value in values or [currency]]
            function = "security_lower_tf" if info.get("is_lower_tf_array") else "security"
            column = gen._security_footprint_column(info["sec_id"])
            for context in contexts:
                if currency is not None:
                    context["key"] = security_request_key(
                        function, context, authored_payload(item), info["gaps_value"],
                        item["lookahead_node"], info["ignore_invalid_node"],
                        identifier_binding_nodes=ctx.identifier_binding_nodes)
                if column:
                    context["column"] = column
                add(item.get("loc"), function, context)
        for site in sites:
            if (site.annotations or {}).get(LOWERING_ANNOTATION) != _UNPINNED_LOWERING:
                continue
            # The C++ never registered it, so nothing expands its names here:
            # its arguments are listed as written.
            function = site.callee.member
            if function == "security_lower_tf":
                symbol, timeframe, expression, ignore, currency = request_arguments(site)[:5]
                gaps = lookahead = None
            else:
                (symbol, timeframe, expression, gaps, lookahead,
                 ignore, currency, _) = request_arguments(site)
            entry = {
                "symbol": {"kind": "unresolvable", "expr": _spell(symbol)},
                "timeframe": _guarded(_timeframe, gen, timeframe, expand=False),
                "lookahead": _barmerge(lookahead, "lookahead_on"),
                "gaps": _barmerge(gaps, "gaps_on"),
                "ignore_invalid_symbol": (
                    False if ignore is None else
                    ignore.value if isinstance(ignore, BoolLiteral) else None),
            }
            if currency is not None:
                entry["currency"] = _guarded(_currency, gen, currency, expand=False)
                entry["key"] = security_request_key(
                    function, entry, expression, gaps, lookahead, ignore,
                    identifier_binding_nodes=ctx.identifier_binding_nodes)
            add(site.loc, function, entry)
    finally:
        # Expanding a name registers a reassigned global's read with the
        # first-bar replay; generation is over, so leave its record as it was.
        gen._security_tf_mutable_reads = mutable_reads
    out: list[dict] = []
    for _, entry in sorted(entries, key=lambda item: item[0]):
        if entry not in out:
            out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Symbol and timeframe
# ---------------------------------------------------------------------------

def _within(budget) -> bool:
    """Whether the transpile's time budget still holds."""
    if budget is None:
        return True
    try:
        budget.check(phase=Phase.CODEGEN)
    except CompileError:
        return False
    return True


def _bars(gen, index: ScriptIndex | None, info: dict, caller, expand: bool):
    """The symbol and the timeframe of each kind of bars a request runs on, as
    registration computes them. With ``index`` it is opened where its line is
    reached, and has each symbol and timeframe the script names for it. The
    chart's own symbol needs no feed, and is listed for a currency alone;
    ``na`` names it as an empty text does. ``caller`` is such a pair as well,
    of a request that makes this one: it has that symbol and that timeframe
    where it names none. None: the chart makes it."""
    def named(node, classify, written: dict, own) -> list[dict]:
        found: list[dict] = []
        for value in [node] if index is None else index.taken_values(node):
            if isinstance(value, NaLiteral):
                value = StringLiteral(value="")
            if own is not None and _is_callers(gen, value, classify, expand):
                listed = own
            elif index is None:
                listed = written
            elif (classify is _symbol and is_chart_symbol(value)
                    and info.get("currency_node") is None):
                continue
            else:
                listed = _guarded(classify, gen, value, expand=expand)
            if listed not in found:
                found.append(listed)
        return found or [written]

    symbol, timeframe = caller or (None, None)
    return [(one, other) for one in named(
                info["symbol_node"], _symbol,
                _guarded(_symbol, gen, info["symbol_node"], expand=expand), symbol)
            for other in named(
                info["tf_node"], _timeframe,
                _guarded(_registered_timeframe, gen, info, expand=expand), timeframe)]


def _is_callers(gen, node, classify, expand: bool) -> bool:
    """Whether a request with this symbol or timeframe has that of the bars it
    is asked on. The ``main_`` ones are the chart's."""
    try:
        if expand and node is not None:
            node = _expand(gen, node)
    except Exception:  # noqa: BLE001 -- listed as computed (``_guarded``)
        return False
    if classify is _symbol:
        node = _passthrough(node)
    if isinstance(node, StringLiteral):
        return not node.value
    if isinstance(node, MemberAccess) and node.member.startswith("main_"):
        return False
    return is_chart_symbol(node) if classify is _symbol else (
        node is None or _is_timeframe_period(node))


def _guarded(classify, gen, node, **options):
    """``classify(gen, node)``; a shape it does not know is listed as
    computed, with no value: discovery never fails a script that
    transpiled."""
    try:
        return classify(gen, node, **options)
    except Exception:  # noqa: BLE001
        if isinstance(node, dict):
            node = node.get("tf_node")
        return None if classify is _flag else {"kind": "computed", "expr": _spell(node)}


def _symbol(gen, node, expand: bool = True) -> dict:
    """``literal`` / ``input`` / ``computed`` as registration computes the
    symbol string the run keys its feed on."""
    resolved = _passthrough(_expand(gen, node) if expand else node)
    if isinstance(resolved, StringLiteral):
        return {"kind": "literal", "value": resolved.value}
    if _is_registered_input(resolved):
        return _input(gen, resolved)
    if not expand:
        return {"kind": "computed", "expr": _spell(node)}
    from .security_contexts import bind_ticker_new
    result = _computed(gen, node, resolved, timeframe=False)
    if is_ticker_new(resolved):
        # Feed lookup uses the plain pair, never the serialized modifiers.
        args = bind_ticker_new(resolved)
        state = _Fold(gen)
        prefix, ticker = (_fold(state, args[key]) for key in ("prefix", "ticker"))
        if (isinstance(prefix, str) and isinstance(ticker, str)
                and len(prefix) + len(ticker) + 1 <= _MAX_VALUE_CHARS):
            # As the engine's make_ticker_id writes it.
            result["value"] = f"{prefix}:{ticker}" if prefix else ticker
    return result


def _currency(gen, node, expand: bool = True) -> dict:
    """Describe the target string; an unevaluated expression is not a currency code."""
    target = _expand(gen, node) if expand else node
    if (isinstance(target, MemberAccess) and isinstance(target.object, Identifier)
            and target.object.name == "currency"
            and gen.ctx.identifier_binding_nodes.get(id(target.object)) is None):
        return {"kind": "literal", "value": target.member}
    if isinstance(target, StringLiteral):
        return {"kind": "literal", "value": target.value}
    if _is_registered_input(target):
        return _input(gen, target)
    return {"kind": "computed", "expr": _spell(target), "binding": context_key(target)}


def _registered_timeframe(gen, info: dict, expand: bool = True) -> dict:
    """The timeframe a feed site registers with (``_resolve_security_tf``'s
    ``tf`` / ``tf_expr``, ``configure_security_evaluators``). ``input_tf_``
    is the chart's: a run reading another symbol's feed takes the chart's
    bars unaggregated (the engine refuses it otherwise)."""
    tf, tf_expr = info.get("tf"), info.get("tf_expr")
    if tf:
        return {"kind": "literal", "value": canonical_timeframe(tf)}
    if tf == "" or tf_expr in ("input_tf_", "script_tf_"):
        return {"kind": "chart"}
    return _timeframe(gen, info.get("tf_node"), expand=expand)


def _timeframe(gen, node, expand: bool = True) -> dict:
    """A timeframe registration expands (``expand``), or as written."""
    if node is None:
        return {"kind": "chart"}
    resolved = _expand(gen, node) if expand else node
    if isinstance(resolved, StringLiteral):
        if resolved.value == "":
            return {"kind": "chart"}
        return {"kind": "literal", "value": canonical_timeframe(resolved.value)}
    if _is_timeframe_period(resolved):
        return {"kind": "chart"}
    if _is_registered_input(resolved):
        return _input(gen, resolved)
    if not expand:
        return {"kind": "computed", "expr": _spell(node)}
    return _computed(gen, node, resolved, timeframe=True)


def canonical_timeframe(tf: str) -> str:
    """Expand a bare Pine unit to its feed key; keep every other string."""
    return "1" + tf if tf in PINE_TF_SUFFIXES else tf


def _input(gen, call: FuncCall) -> dict:
    default = _input_default(gen, call)
    return {"kind": "input", "title": gen._get_input_title(call),
            "default": None if default is _UNKNOWN else default}


def _computed(gen, node, resolved, *, timeframe: bool) -> dict:
    out = {"kind": "computed", "expr": _spell(node)}
    value = _fold(_Fold(gen), resolved)
    if value is _CHART and timeframe:
        out["value"] = ""
    elif isinstance(value, str):
        out["value"] = canonical_timeframe(value) if timeframe and value else value
    titles: list[str] = []
    for call in _input_calls(gen, resolved):
        title = gen._get_input_title(call)
        if title not in titles:
            titles.append(title)
    if titles:
        out["inputs"] = titles
    return out


def _flag(gen, node, expand: bool = True) -> bool | None:
    """A registration flag at the inputs' defaults (None when unknown)."""
    if node is None:
        return False
    if not expand:
        return node.value if isinstance(node, BoolLiteral) else None
    value = _fold(_Fold(gen), _expand(gen, node))
    return value if isinstance(value, bool) else None


def _expand(gen, node):
    """``node`` with its names expanded as registration expands them."""
    budget = getattr(gen, "_budget", None)
    if budget is None:
        return gen._substitute_tf_input_reads(node, set())
    # Registration counted these copies: the list does not count them again.
    counted, budget.expanded = budget.expanded, 0
    try:
        return gen._substitute_tf_input_reads(node, set())
    finally:
        budget.expanded = counted


def _passthrough(node):
    """A request registers the symbol that ``ticker.inherit`` /
    ``ticker.standard`` is given unchanged (``_security_registered_symbol``)."""
    while (isinstance(node, FuncCall) and _call_name(node) in (
            ("ticker", "inherit"), ("ticker", "standard"))):
        symbol = ticker_symbol_arg(node)
        if symbol is None:
            break
        node = symbol
    return node


def _is_registered_input(node) -> bool:
    """A fixed string input that names a symbol or timeframe."""
    if not is_input_call(node):
        return False
    ns, name = _call_name(node)
    if ns is None:
        default = node.args[0] if node.args else node.kwargs.get("defval")
        return isinstance(default, StringLiteral)
    return _fixed_input(name) and INPUT_FUNCTIONS[name].primary.return_type == PineType.STRING


def _input_default(gen, call: FuncCall):
    default = gen._get_input_default(call)
    if isinstance(default, (StringLiteral, BoolLiteral, NumberLiteral)):
        return default.value
    return _UNKNOWN


def _input_calls(gen, node) -> list[FuncCall]:
    """The input calls ``node`` reads, through the names registration
    expands (a ``switch``'s too), in source order."""
    found: dict[int, FuncCall] = {}
    seen: set[str] = set()
    visited = {}
    pending = [node]
    while pending:
        item = pending.pop()
        if item is None or id(item) in visited:
            continue
        # Expansions can share a whole declaration. Keep the nodes alive
        # across additional expansions of names in switch arms.
        visited[id(item)] = item
        if is_input_call(item):
            found.setdefault(id(item), item)
        elif isinstance(item, Identifier) and item.name not in seen:
            seen.add(item.name)
            expanded = _expand(gen, item)
            if expanded is not item:
                pending.append(expanded)
        pending.extend(syntax_children(item))
    return sorted(found.values(), key=lambda call: (call.loc.line, call.loc.col)
                  if call.loc is not None else (0, 0))


def _fold(state: _Fold, node, depth: int = 0):
    """The value at the inputs' defaults of an expression in
    ``ScriptIndex.registration_value``'s grammar (and, for a timeframe, a
    ``switch`` of single-expression arms, as registration renders it), else
    ``_UNKNOWN``. The chart's own symbol strings are the chart's (unknown
    here); ``timeframe.period`` is ``_CHART``."""
    state.steps += 1
    if depth > _MAX_FOLD_DEPTH or state.steps > _MAX_FOLD_STEPS:
        return _UNKNOWN
    depth += 1
    if isinstance(node, (StringLiteral, BoolLiteral)):
        return node.value
    if isinstance(node, NumberLiteral):
        return node.value
    if _is_timeframe_period(node):
        return _CHART
    if (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
            and node.object.name == "barmerge"
            and node.member in CONSTANT_GROUPS["barmerge"]):
        return bool(CONSTANT_GROUPS["barmerge"][node.member])
    if isinstance(node, Identifier):
        # A name registration expands (a switch's subject: the expansion
        # leaves a switch as written); one it keeps has no value here.
        if node.name not in state.names:
            state.names[node.name] = _UNKNOWN  # a name read inside its own value
            expanded = _expand(state.gen, node)
            state.names[node.name] = (_UNKNOWN if expanded is node
                                      else _fold(state, expanded, depth))
        return state.names[node.name]
    if isinstance(node, SwitchStmt):
        return _fold_switch(state, node, depth)
    if isinstance(node, FuncCall):
        if is_input_call(node):
            ns, name = _call_name(node)
            if ns is None or _fixed_input(name):
                return _input_default(state.gen, node)
            return _UNKNOWN
        passed = _passthrough(node)
        return _UNKNOWN if passed is node else _fold(state, passed, depth)
    if isinstance(node, Ternary):
        condition = _fold(state, node.condition, depth)
        if not isinstance(condition, bool):
            return _UNKNOWN
        return _fold(state, node.true_val if condition else node.false_val, depth)
    if isinstance(node, UnaryOp):
        operand = _fold(state, node.operand, depth)
        return (not operand) if node.op == "not" and isinstance(operand, bool) else _UNKNOWN
    if isinstance(node, BinOp) and node.op in (
            "+", "==", "!=", "<", "<=", ">", ">=", "and", "or"):
        left = _fold(state, node.left, depth)
        if left is _UNKNOWN or left is _CHART:
            return _UNKNOWN
        right = _fold(state, node.right, depth)
        if right is _UNKNOWN or right is _CHART:
            return _UNKNOWN
        if node.op == "+":
            if not (isinstance(left, str) and isinstance(right, str)
                    and len(left) + len(right) <= _MAX_VALUE_CHARS):
                return _UNKNOWN
            return left + right
        if node.op in ("and", "or"):
            if not (isinstance(left, bool) and isinstance(right, bool)):
                return _UNKNOWN
            return (left and right) if node.op == "and" else (left or right)
        if type(left) is not type(right):
            return _UNKNOWN
        if isinstance(left, float):
            # Registration treats floats at most 1e-10 apart as equal. Fold
            # the resolved values so input defaults use the same rule.
            value, proven = fold_constant_expression(
                BinOp(left=NumberLiteral(value=left), op=node.op,
                      right=NumberLiteral(value=right)), {}, {})
            return value if proven else _UNKNOWN
        if node.op not in ("==", "!="):
            return _UNKNOWN
        return (left == right) if node.op == "==" else (left != right)
    return _UNKNOWN


def _fold_switch(state: _Fold, node: SwitchStmt, depth: int):
    """A timeframe ``switch`` as registration renders it
    (``_security_tf_switch_runtime_expr``): the first arm whose value equals
    the subject (or whose condition holds), else the default arm, else the
    chart's timeframe; every arm one expression."""
    subject = None
    if node.expr is not None:
        subject = _fold(state, node.expr, depth)
        if subject is _UNKNOWN or subject is _CHART:
            return _UNKNOWN

    def arm(body):
        if len(body) != 1 or not isinstance(body[0], ExprStmt) or isinstance(
                body[0].expr, NaLiteral):
            return _UNKNOWN
        return _fold(state, body[0].expr, depth)

    default = node.default_body or None
    for condition, body in node.cases:
        if condition is None:
            default = default or body
            continue
        value = _fold(state, condition, depth)
        if value is _UNKNOWN or value is _CHART:
            return _UNKNOWN
        if value is True if node.expr is None else takes_arm(subject, value):
            return arm(body)
    return arm(default) if default else _CHART


# ---------------------------------------------------------------------------
# Call shapes and spelling
# ---------------------------------------------------------------------------

def _call_name(node: FuncCall) -> tuple[str | None, str | None]:
    callee = node.callee
    if isinstance(callee, Identifier):
        return None, callee.name
    if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
        return callee.object.name, callee.member
    return None, None


def _is_timeframe_period(node) -> bool:
    """``timeframe.period`` or ``timeframe.main_period``: the chart's."""
    return (isinstance(node, MemberAccess) and node.member in ("period", "main_period")
            and isinstance(node.object, Identifier) and node.object.name == "timeframe")


def _request_args(node: FuncCall):
    symbol = node.args[0] if node.args else node.kwargs.get("symbol")
    timeframe = node.args[1] if len(node.args) > 1 else node.kwargs.get("timeframe")
    return symbol, timeframe


def _barmerge(node, on: str) -> bool | None:
    """A ``barmerge.*`` constant's flag; left out is off; None when computed."""
    if node is None:
        return False
    if (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
            and node.object.name == "barmerge"):
        return node.member == on
    return None


def _spell(node, parent: int = 0, right: bool = False) -> str:
    """``node`` spelled as Pine source (display only)."""
    if node is None:
        return ""
    if isinstance(node, StringLiteral):
        return pine_string_literal(node.value)
    if isinstance(node, BoolLiteral):
        return "true" if node.value else "false"
    if isinstance(node, NumberLiteral):
        return str(node.value)
    if isinstance(node, NaLiteral):
        return "na"
    if isinstance(node, Identifier):
        return node.name
    if isinstance(node, MemberAccess):
        return f"{_spell(node.object, 9)}.{node.member}"
    if isinstance(node, FuncCall):
        args = [_spell(a) for a in node.args]
        args += [f"{key} = {_spell(value)}" for key, value in node.kwargs.items()]
        return f"{_spell(node.callee, 9)}({', '.join(args)})"
    if isinstance(node, Subscript):
        return f"{_spell(node.object, 9)}[{_spell(node.index)}]"
    if isinstance(node, UnaryOp):
        text = f"not {_spell(node.operand, 7)}" if node.op == "not" else (
            f"{node.op}{_spell(node.operand, 7)}")
        return f"({text})" if parent > 7 else text
    if isinstance(node, BinOp):
        level = _PRECEDENCE.get(node.op, 5)
        text = (f"{_spell(node.left, level)} {node.op} "
                f"{_spell(node.right, level, right=True)}")
        return f"({text})" if level < parent or (right and level == parent) else text
    if isinstance(node, Ternary):
        text = (f"{_spell(node.condition, 1)} ? {_spell(node.true_val)} : "
                f"{_spell(node.false_val)}")
        return f"({text})" if parent else text
    return "..."
