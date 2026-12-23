"""Immutable execution metadata; it does not alter generated computation."""

import json
import math
import re

from ..ast_nodes import Assignment, BoolLiteral, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef, NaLiteral, NumberLiteral, StrategyDecl, StringLiteral, Subscript, TupleAssign, TypeDecl, UnaryOp, VarDecl
from ..external_requests import CAPABILITY_UNPINNED_ANNOTATION
from ..limits import iter_ast_nodes
from ..pine_spelling import AUTHORED_SCRIPT_NAMES
from ..requested_lines import authored_payload
from ..security_contexts import WRITTEN_PAYLOAD_ANNOTATION
from ..signatures import CURRENCY_NONE, STRATEGY_PARAMETERS, STRATEGY_PARAMS_BY_NAME
from .strategy_declaration import DECLARATION_VALUES, strategy_arguments

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


_CAPABILITY_PARAMETERS = (
    "calc_on_every_tick", "calc_on_order_fills", "process_orders_on_close",
    "use_bar_magnifier", "fill_orders_on_standard_ohlc", "backtest_fill_limits_assumption",
    "currency", "dynamic_requests", "calc_on_every_history_tick",
)

READ_ONLY_STRATEGY_CALLS = frozenset(
    f"strategy.{namespace}.{accessor}"
    for namespace in ("opentrades", "closedtrades")
    for accessor in ("entry_id", "entry_price", "entry_time", "entry_bar_index", "size",
                     "profit", "profit_percent", "commission", "max_runup", "max_runup_percent",
                     "max_drawdown", "max_drawdown_percent", "exit_id", "exit_price",
                     "exit_time", "exit_bar_index", "entry_comment", "exit_comment")
) | frozenset(("strategy.convert_to_account", "strategy.convert_to_symbol"))


def _authored(emitter, text):
    """``text`` with the private spelling of a declaration as the script wrote
    it, of one in the script (``pine_spelling.AUTHORED_SCRIPT_NAMES``) and of
    one in a function; any other value as it is."""
    if not isinstance(text, str):
        return text
    from ..analyzer.callable_history_names import authored_callable_text

    names = (emitter.ctx.ast.annotations or {}).get(AUTHORED_SCRIPT_NAMES) or {}
    return authored_callable_text(
        emitter.ctx.ast, _IDENTIFIER.sub(lambda match: names.get(match[0], match[0]), text))


def _expression(node):
    if isinstance(node, (StringLiteral, NumberLiteral, BoolLiteral)):
        return node.value
    if isinstance(node, Identifier):
        return node.name
    if isinstance(node, MemberAccess):
        return f"{_expression(node.object)}.{node.member}"
    if isinstance(node, FuncCall):
        return f"{_expression(node.callee)}({','.join(str(_expression(arg)) for arg in node.args)})"
    if isinstance(node, Subscript):
        return f"{_expression(node.object)}[{_expression(node.index)}]"
    return None


def _literal(node):
    if isinstance(node, (StringLiteral, NumberLiteral, BoolLiteral)):
        return node.value, True
    if isinstance(node, UnaryOp) and node.op in ("+", "-"):
        value, valid = _literal(node.operand)
        if valid and type(value) in (int, float):
            return value if node.op == "+" else -value, True
    if isinstance(node, MemberAccess):
        value = _expression(node)
        if value and value.split(".")[0] in ("currency", "format", "scale", "strategy"):
            return value, True
    return _expression(node), False


def _requested_period(site, lowering):
    """A request's period as the script names it, and whether only a run knows it."""
    timeframe = lowering.get("tf")
    if timeframe is not None:
        return timeframe, False
    timeframe = "timeframe.period" if lowering.get("tf_expr") == "script_tf_" else _expression(site.get("tf_node"))
    written = isinstance(site.get("tf_node"), StringLiteral)
    return timeframe, not written and timeframe != "timeframe.period"


def _leaves_periods_to_run(emitter) -> bool:
    lowering_sites = {site["sec_id"]: site for site in emitter._security_eval_info}
    return any(_requested_period(site, lowering_sites[site["sec_id"]])[1]
               for site in emitter._security_calls if not site.get("dead"))


def requested_periods_member(emitter) -> list[str]:
    """The registered period of each request, in the order of the confirmed-bar receipt.

    A request whose period is worked out bar by bar isn't registered and has none.
    """
    if not _leaves_periods_to_run(emitter):
        return []
    requests = ", ".join(
        str(site["sec_id"]) for site in emitter._security_calls if not site.get("dead"))
    return [
        "    std::string _pf_requested_periods() const {",
        "        std::string _pf_periods;",
        f"        for (const int _pf_request : {{{requests}}}) {{",
        '            std::string _pf_period = "null";',
        "            for (const auto& _pf_state : security_eval_states_)",
        "                if (_pf_state.sec_id == _pf_request)",
        "                    _pf_period = ::pineforge::checked_settings::quote(_pf_state.tf);",
        '            _pf_periods += (_pf_periods.empty() ? "" : ",") + _pf_period;',
        "        }",
        '        return "{\\"periods\\":[" + _pf_periods + "],\\"version\\":1}";',
        "    }",
    ]


def _requested_periods_export(emitter) -> list[str]:
    if not _leaves_periods_to_run(emitter):
        return []
    return [
        "    uint32_t strategy_requested_periods_api_version(void) { return 1u; }",
        "    int strategy_requested_periods_receipt(void* s, char* json, size_t capacity, size_t* required, char* error, size_t error_capacity) {",
        "        if (required) *required = 0;",
        "        return ::pineforge::checked_settings::boundary(error, error_capacity, [&] {",
        '            ::pineforge::checked_settings::require(s != nullptr, "null strategy");',
        "            ::pineforge::checked_settings::receipt(static_cast<GeneratedStrategy*>(s)->_pf_requested_periods(), json, capacity, required);",
        "        });", "    }",
    ]


# The flags that a new bar of a live run answers otherwise than a bar of history.
_LIVE_FLAGS = frozenset((
    "barstate.ishistory", "barstate.islast", "barstate.islastconfirmedhistory",
    "barstate.isrealtime"))
# Namespaces that hold plain values only. Anything else that a request reads (an array, an object,
# a drawing, the strategy's own state) can change without a store to its name, so it isn't followed.
_PLAIN_NAMESPACES = frozenset((
    "barmerge", "barstate", "color", "currency", "dayofweek", "format", "input", "math",
    "request", "session", "str", "syminfo", "ta", "ticker", "timeframe"))
_ARRAY_RESULTS = frozenset(("request.security_lower_tf", "str.split", "ta.pivot_point_levels"))


def _script_nodes(root):
    """Every node below ``root``, the default values of parameters included."""
    for node, _depth in iter_ast_nodes(root):
        yield node
        for default in (node.annotations or {}).get("param_defaults", ()):
            if default is not None:
                yield from _script_nodes(default)


def _live_flags_behind_requests(emitter, flags: set[str]) -> set[str]:
    """Those of ``flags``, the live flags of the script, that the value of a request may come from.

    Goes back by name from each request's expression: to every whole statement that declares or
    stores the name, its conditions included, and to every call that fills the parameter. Two
    variables of one name count as one: a flag can be named without need, but none is missed.
    """
    sources, parameters, calls = {}, {}, []
    for statement in emitter.ctx.ast.body:
        for node in _script_nodes(statement):
            names = ()
            if isinstance(node, (VarDecl, FuncDef, MethodDef)):
                names = (node.name,)
            elif isinstance(node, TupleAssign):
                names = node.names
            elif isinstance(node, Assignment):
                names = (emitter._get_target_name(node.target),)
            elif isinstance(node, ForStmt):
                names = (node.var,)
            elif isinstance(node, ForInStmt):
                names = (node.var, *(node.vars or ()))
            elif isinstance(node, FuncCall):
                calls.append(node)
            for name in names:
                sources.setdefault(name, []).append(statement)
            if isinstance(node, (FuncDef, MethodDef)):
                parameters.setdefault(node.name, set()).update(node.params)
    for call in calls:
        callee = call.callee
        name = callee.member if isinstance(callee, MemberAccess) else getattr(callee, "name", None)
        for parameter in parameters.get(name, ()):
            sources.setdefault(parameter, []).append(call)
    pending = [site["expr_node"] for site in emitter._security_calls
               if not site.get("dead") and site.get("expr_node") is not None]
    followed, found = set(), set()
    while pending:
        root = pending.pop()
        if id(root) in followed:
            continue
        followed.add(id(root))
        for node in _script_nodes(root):
            if isinstance(node, Identifier):
                pending.extend(sources.get(node.name, ()))
            elif isinstance(node, MemberAccess):
                name = _expression(node)
                if name in flags:
                    found.add(name)
                elif name in _ARRAY_RESULTS or name.split(".")[0] not in _PLAIN_NAMESPACES:
                    return flags
    return found


def capabilities_documents(emitter) -> tuple[str, str]:
    declarations = {name: STRATEGY_PARAMS_BY_NAME[name].default for name in _CAPABILITY_PARAMETERS}
    # The receipt includes chart timeframe fields that strategy() does not accept.
    declarations.update(timeframe="", timeframe_gaps=True)
    unresolved = []
    requests = []
    lower_symbols = {}
    intrabar = False
    recorded = False
    rates = bool(emitter._requests_in_currency())
    live_flags = set()
    for node in _script_nodes(emitter.ctx.ast):
        if isinstance(node, StrategyDecl):
            resolved = (node.annotations or {}).get(DECLARATION_VALUES, {})
            for name, argument in strategy_arguments(node).items():
                value, valid = _literal(argument)
                if name in resolved and not isinstance(argument, NaLiteral):
                    value, valid = resolved[name], True
                if name in _CAPABILITY_PARAMETERS:
                    valid &= type(value) is type(STRATEGY_PARAMS_BY_NAME[name].default)
                    if name == "backtest_fill_limits_assumption":
                        valid = (type(value) is int and value >= 0) or (
                            type(value) is float and math.isfinite(value) and value >= 0 and value == int(value))
                        if valid:
                            value = int(value)
                    declarations[name] = value
                if not valid or name not in STRATEGY_PARAMETERS:
                    unresolved.append(name)
        elif isinstance(node, VarDecl):
            intrabar |= node.is_varip
        elif isinstance(node, TypeDecl):
            intrabar |= any(field.is_varip for field in node.fields)
        elif isinstance(node, FuncCall):
            name, namespace = emitter._resolve_callee(node.callee)
            if namespace == "request" and name == "security_lower_tf":
                expression = node.args[2] if len(node.args) > 2 else node.kwargs.get("expression")
                lower_symbols[id(expression)] = node.args[0] if node.args else node.kwargs.get("symbol")
            rates |= (namespace, name) == ("request", "currency_rate")
            parts = (node.annotations or {}).get("pf_recorded_key")
            if parts is not None:
                recorded = True
                requests.append({
                    "function": f"{namespace}.{name}",
                    "symbol": _expression(node.args[0]) if node.args else None,
                    "timeframe": "",
                    "lookahead": f"barmerge.lookahead_{parts.get('lookahead', 'off')}",
                    "gaps": f"barmerge.gaps_{parts.get('gaps', 'off')}",
                    "heikinashi": False,
                    "feed": "recorded",
                })
        if isinstance(node, Identifier) and node.name == "timenow":
            unresolved.append("timenow (bar timestamp approximation)")
        if isinstance(node, Identifier) and node.name in ("last_bar_index", "last_bar_time"):
            unresolved.append(f"{node.name} (stream endpoint is not batch-equivalent)")
        if isinstance(node, MemberAccess) and _expression(node) in _LIVE_FLAGS:
            live_flags.add(_expression(node))
    if live_flags:
        behind_requests = _live_flags_behind_requests(emitter, live_flags)
        for flag in live_flags:
            where = "inside a request" if flag in behind_requests else "on the chart only"
            unresolved.append(f"{flag} (read {where})")

    auxiliary = False
    confirmed_requests = []
    lowering_sites = {site["sec_id"]: site for site in emitter._security_eval_info}
    for site in emitter._security_calls:
        if site.get("dead"):
            # An unreached request keeps its inert registration, but nothing ever evaluates it:
            # it is not an execution requirement, and its formal sym/tf/expr are not unresolved facts.
            continue
        lowering = lowering_sites[site["sec_id"]]
        symbol_node = site.get("symbol_node")
        if site.get("is_lower_tf_array"):
            symbol_node = lower_symbols.get(id(site.get("expr_node")), symbol_node)
        symbol = _expression(symbol_node) if symbol_node is not None else "syminfo.tickerid"
        timeframe, left_to_run = _requested_period(site, lowering)
        lookahead = _expression(site.get("lookahead_node")) or "barmerge.lookahead_off"
        gaps = (_expression(lowering.get("gaps_value"))
                or _expression(site.get("gaps_node")) or "barmerge.gaps_off")
        if lowering["lookahead_on"] is None or lowering["gaps_on"] is None:
            from ..request_discovery import _spell

            if lowering["lookahead_on"] is None:
                lookahead = _authored(emitter, _spell(site["lookahead_node"]))
            if lowering["gaps_on"] is None:
                gaps = _authored(emitter, _spell(site["gaps_node"]))
        if isinstance(symbol_node, Identifier) and symbol_node.name not in emitter._global_mutable_infos:
            symbol_node = (getattr(emitter.ctx, "global_expr_map", {}) or {}).get(
                symbol_node.name, symbol_node)
            symbol = _expression(symbol_node)
        feed = ("auxiliary" if lowering.get("foreign") and not lowering.get("chart_only")
                else "chart")
        auxiliary |= feed == "auxiliary"
        if (site.get("opened") and lowering.get("foreign")
                and not isinstance(symbol_node, StringLiteral)):
            unresolved.append(f"request.security[{site['sec_id']}].symbol")
        if left_to_run:
            unresolved.append(f"request.security[{site['sec_id']}].timeframe")
        if lookahead not in ("barmerge.lookahead_off", "barmerge.lookahead_on"):
            unresolved.append(f"request.security[{site['sec_id']}].lookahead")
        if lowering["gaps_on"] is None:
            unresolved.append(f"request.security[{site['sec_id']}].gaps")
        requests.append({
            "function": "request.security_lower_tf" if site.get("is_lower_tf_array") else "request.security",
            "symbol": symbol,
            "timeframe": timeframe,
            "lookahead": lookahead,
            "gaps": gaps,
            "heikinashi": bool(lowering.get("heikinashi")),
            "feed": feed,
        })
        payload = authored_payload(site)
        notes = getattr(payload, "annotations", None) or {}
        expression = _authored(emitter, _expression(notes.get(WRITTEN_PAYLOAD_ANNOTATION, payload)))
        confirmed_requests.append({**requests[-1], "expression": expression})
    for index, site in enumerate((emitter.ctx.ast.annotations or {}).get(CAPABILITY_UNPINNED_ANNOTATION, ())):
        requests.append({
            "function": site["function"],
            "symbol": _expression(site["symbol_node"]),
            "timeframe": _expression(site["tf_node"]) if site["function"] in (
                "request.security", "request.security_lower_tf") else "",
            "lookahead": _expression(site["lookahead_node"]) or "barmerge.lookahead_off",
            "gaps": _expression(site["gaps_node"]) or "barmerge.gaps_off",
            "heikinashi": False,
            "feed": "unpinned",
        })
        unresolved.append(f"{site['function']}[unpinned:{index}]")
    requirements = {
        "auxiliary_security_feeds": auxiliary,
        "native_security_feeds": False,
        "fx_curve": rates or declarations["currency"] != CURRENCY_NONE,
        "recorded_series": recorded,
        "historical_probe_overrides": False,
        "intrabar_persistence": intrabar,
    }
    confirmed = {"version": 1, "requests": confirmed_requests,
                 "intrabar_persistence": intrabar}
    encode = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return (encode({"version": 1, "declarations": declarations, "requests": requests,
                    "requirements": requirements, "unresolved": sorted(set(unresolved))}), encode(confirmed))


def capabilities_document(emitter) -> str:
    return capabilities_documents(emitter)[0]


def emit_capabilities_exports(emitter, lines: list[str]) -> None:
    legacy, confirmed = capabilities_documents(emitter)
    literal = json.dumps(legacy)
    lines.extend([
        "    uint32_t strategy_capabilities_api_version(void) { return PF_CAPABILITIES_API_VERSION; }",
        "    int strategy_capabilities_receipt(void* s, char* json, size_t capacity, size_t* required, char* error, size_t error_capacity) {",
        "        if (required) *required = 0;",
        "        return ::pineforge::checked_settings::boundary(error, error_capacity, [&] {",
        '            ::pineforge::checked_settings::require(s != nullptr, "null strategy");',
        f"            ::pineforge::checked_settings::receipt({literal}, json, capacity, required);",
        "        });", "    }",
        "    uint32_t strategy_confirmed_bar_api_version(void) { return 1u; }",
        "    int strategy_confirmed_bar_receipt(void* s, char* json, size_t capacity, size_t* required, char* error, size_t error_capacity) {",
        "        if (required) *required = 0;",
        "        return ::pineforge::checked_settings::boundary(error, error_capacity, [&] {",
        '            ::pineforge::checked_settings::require(s != nullptr, "null strategy");',
        f"            ::pineforge::checked_settings::receipt({json.dumps(confirmed)}, json, capacity, required);",
        "        });", "    }",
    ])
    from .id_sites import id_sites_document
    from .memory_sites import memory_sites_export
    from .order_shapes import order_shapes_document
    lines += [
        "    uint32_t strategy_order_shapes_api_version(void) { return 1u; }",
        "    int strategy_order_shapes_receipt(void* s, char* json, size_t capacity, size_t* required, char* error, size_t error_capacity) {",
        "        if (required) *required = 0;",
        "        return ::pineforge::checked_settings::boundary(error, error_capacity, [&] {",
        '            ::pineforge::checked_settings::require(s != nullptr, "null strategy");',
        f"            ::pineforge::checked_settings::receipt({json.dumps(order_shapes_document(emitter))}, json, capacity, required);",
        "        });", "    }",
        "    uint32_t strategy_id_sites_api_version(void) { return 1u; }",
        "    int strategy_id_sites_receipt(void* s, char* json, size_t capacity, size_t* required, char* error, size_t error_capacity) {",
        "        if (required) *required = 0;",
        "        return ::pineforge::checked_settings::boundary(error, error_capacity, [&] {",
        '            ::pineforge::checked_settings::require(s != nullptr, "null strategy");',
        f"            ::pineforge::checked_settings::receipt({json.dumps(id_sites_document(emitter))}, json, capacity, required);",
        "        });", "    }",
        *memory_sites_export(emitter),
        *_requested_periods_export(emitter),
    ]
