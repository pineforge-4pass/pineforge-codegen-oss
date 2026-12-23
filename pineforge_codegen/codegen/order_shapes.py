"""Immutable facts about emitted order parameters and execution context."""

from collections import ChainMap, Counter
from dataclasses import dataclass
import json
import math
import re

from ..ast_nodes import (
    BinOp, BoolLiteral, ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, IfStmt,
    MemberAccess, MethodDef, NaLiteral, NumberLiteral, StringLiteral, SwitchStmt,
    TupleAssign, UnaryOp, VarDecl, WhileStmt,
)
from ..builtin_constants import CONSTANT_GROUPS
from ..limits import MAX_NESTING_DEPTH, iter_ast_nodes, syntax_children
from ..signatures import STRATEGY_PARAMS_BY_NAME, STRATEGY_SIZING_CONSTANTS
from .capabilities import READ_ONLY_STRATEGY_CALLS, _expression
from .constant_values import ConstantResolver
from .helpers import SECURITY_SERIES_MARK
from .host_members import HOST_MEMBER_NAMES


NUMERIC_PARAMETERS = frozenset((
    "limit", "stop", "qty", "qty_percent", "trail_points", "trail_offset",
    "trail_price", "profit_ticks", "loss_ticks",
))
FINITE_BAR_VALUES = frozenset(("open", "high", "low", "close", "hl2", "hlc3", "ohlc4", "hlcc4"))
ENUM_VALUES = {
    "strategy.oca.none": 0, "strategy.oca.cancel": 1, "strategy.oca.reduce": 2,
    **{name: item.host_value for name, item in STRATEGY_SIZING_CONSTANTS.items()},
}
_ORDER_SETTINGS = (
    "initial_capital", "default_qty_type", "default_qty_value", "pyramiding",
    "commission_type", "commission_value", "slippage", "margin_long", "margin_short",
    "close_entries_rule",
)
SETTING_ENUMS = {
    **{f"QtyType::{item.host_name}": name.rpartition(".")[2]
       for name, item in STRATEGY_SIZING_CONSTANTS.items()},
    **{f"CommissionType::{name.upper()}": name for name in CONSTANT_GROUPS["strategy.commission"]},
}
CPP_TOKENS = re.compile(
    r'R"(?P<delimiter>[^ ()\\\t\r\n]{0,16})\(.*?\)(?P=delimiter)"'
    r'|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
    r'|//[^\n]*|/\*.*?(?:\*/|\Z)|[A-Za-z_][A-Za-z_0-9]*',
    re.DOTALL,
)


def _is_member_of_other_object(text: str, start: int) -> bool:
    """True when the token at ``start`` follows a dot: ``cfg.initial_capital``.

    A host member is read by its bare name or through the strategy pointer
    (``this->name``, ``strat->name``); a name after a dot belongs to another
    object (a config, a journal, a version clock) and is not a host read.
    """
    index = start - 1
    while index >= 0 and text[index] in " \t\r\n":
        index -= 1
    return index >= 0 and text[index] == "."


_NOT_A_TYPE_WORD = frozenset({
    "return", "else", "case", "throw", "new", "delete", "do", "goto", "sizeof",
    "typeof", "if", "while", "for", "switch", "co_return", "co_yield", "co_await",
    "not", "and", "or",
})


def _declares_a_member_of_its_own(text: str, start: int, end: int) -> bool:
    """True for ``void replace(H& handle) {``: a definition, in a helper class,
    of a name that merely matches a host member.

    Only a definition that says ``override`` refers to a host member. A name
    followed by a parameter list and preceded by a type word, with no
    ``override`` after the parameters, declares a member of its own.
    """
    after = end
    while after < len(text) and text[after] in " \t\r\n":
        after += 1
    if after >= len(text) or text[after] != "(":
        return False
    before = start - 1
    while before >= 0 and text[before] in " \t\r\n":
        before -= 1
    stop = before
    while before >= 0 and (text[before].isalnum() or text[before] == "_"):
        before -= 1
    word = text[before + 1:stop + 1]
    if not word or word[0].isdigit() or word in _NOT_A_TYPE_WORD:
        return False
    depth = 0
    index = after
    while index < len(text):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                break
        index += 1
    else:
        return False
    tail_end = len(text)
    for stopper in ("{", ";"):
        found = text.find(stopper, index)
        if found != -1:
            tail_end = min(tail_end, found)
    return re.search(r"\boverride\b", text[index:tail_end]) is None


def _is_host_read(text: str, match: re.Match[str], qualified_only=()) -> bool:
    return (match.group() in HOST_MEMBER_NAMES
            and (match.group() not in qualified_only
                 or text.endswith("PineStrategyHost::", 0, match.start()))
            and not _is_member_of_other_object(text, match.start())
            and not _declares_a_member_of_its_own(text, match.start(), match.end()))


def scan_host_reads(cpp: str) -> set[str]:
    """Cross-check host tokens, excluding C++ strings and comments."""
    # A Pine field or method can have the optional engine call's name.
    # In that case only a qualified call can refer to the engine.
    qualified_only = ()
    if SECURITY_SERIES_MARK in cpp:
        opening = re.compile(r"\s*\(")
        if any(m.group() == SECURITY_SERIES_MARK
               and (not opening.match(cpp, m.end())
                    or _declares_a_member_of_its_own(cpp, m.start(), m.end()))
               for m in CPP_TOKENS.finditer(cpp)):
            qualified_only = (SECURITY_SERIES_MARK,)
    return {match.group() for match in CPP_TOKENS.finditer(cpp)
            if _is_host_read(cpp, match, qualified_only)}


class HostReadLines(list):
    """Record scaffold references when each fragment enters the emission buffer."""

    def __init__(self, reads: set[str], qualified_only=()):
        super().__init__()
        self.reads = reads
        self.qualified_only = qualified_only
        self.in_comment = False
        # A rewrite goes over every fragment again; each text is read once.
        self._scans: dict[str, tuple[set[str], bool]] = {}

    def _scan(self, fragment: str) -> tuple[set[str], bool]:
        """The host reads of a text that starts outside a comment, and whether
        a comment is open at its end."""
        reads: set[str] = set()
        in_comment = False
        for match in CPP_TOKENS.finditer(fragment):
            token = match.group()
            if _is_host_read(fragment, match, self.qualified_only):
                reads.add(token)
            if token.startswith("/*") and not token.endswith("*/"):
                in_comment = True
        return reads, in_comment

    def _record(self, fragment: str) -> None:
        if self.in_comment:
            end = fragment.find("*/")
            if end < 0:
                return
            fragment = fragment[end + 2:]
        scan = self._scans.get(fragment)
        if scan is None:
            scan = self._scans[fragment] = self._scan(fragment)
        reads, self.in_comment = scan
        self.reads.update(reads)

    def append(self, fragment: str) -> None:
        self._record(fragment)
        super().append(fragment)

    def extend(self, fragments) -> None:
        if fragments is self:
            fragments = list(fragments)
        for fragment in fragments:
            self.append(fragment)

    def _record_rewrite(self) -> None:
        self.in_comment = False
        for fragment in self:
            self._record(fragment)

    def insert(self, index: int, fragment: str) -> None:
        super().insert(index, fragment)
        self._record_rewrite()

    def __setitem__(self, index, fragments) -> None:
        super().__setitem__(index, fragments)
        self._record_rewrite()

    def __iadd__(self, fragments):
        self.extend(fragments)
        return self

    def __imul__(self, count):
        super().__imul__(count)
        self._record_rewrite()
        return self

    def __delitem__(self, index) -> None:
        super().__delitem__(index)
        self._record_rewrite()

    def clear(self) -> None:
        super().clear()
        self._record_rewrite()

    def pop(self, index=-1):
        fragment = super().pop(index)
        self._record_rewrite()
        return fragment

    def remove(self, fragment) -> None:
        super().remove(fragment)
        self._record_rewrite()

    def reverse(self) -> None:
        super().reverse()
        self._record_rewrite()

    def sort(self, *, key=None, reverse=False) -> None:
        try:
            super().sort(key=key, reverse=reverse)
        finally:
            self._record_rewrite()


@dataclass(frozen=True)
class LoweredParameter:
    text: str
    node: object
    default: str | None = None


@dataclass
class LoweredCall:
    node: FuncCall
    call: str
    parameters: dict[str, LoweredParameter]
    context: str
    form: str | None = None


def record_order_call(emitter, node, call, parameters, form=None) -> None:
    """Called only by a branch that lowers the corresponding order command."""
    key = (id(node), getattr(emitter, "_current_instance_name", None))
    emitter._order_shape_calls.setdefault(key, LoweredCall(
        node, call, {name: LoweredParameter(*value) for name, value in parameters.items()},
        "repeatable" if getattr(emitter, "_current_func_body", None) is not None else "straight", form,
    ))


def _literal(node, bindings):
    if isinstance(node, (NumberLiteral, StringLiteral, BoolLiteral)):
        return node.value
    if isinstance(node, Identifier):
        return bindings.get(node.name)
    if isinstance(node, UnaryOp) and node.op in ("+", "-"):
        value = _literal(node.operand, bindings)
        if type(value) in (int, float):
            return value if node.op == "+" else -value
    return None


def _lowers_to_empty_string(parameter) -> bool:
    """A missing or na id or from_entry lowers to the host's empty-string sentinel.

    The lowering (`_strategy_string_arg`) passes `""` for an absent argument and for a
    literal na, so the lowered call is the same call; the receipt describes the lowered call.
    """
    return parameter.text == '""' and (parameter.node is None or isinstance(parameter.node, NaLiteral))


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


class _PriceFacts:
    """Prove presence at the initializer's lexical site, once per expression."""

    def __init__(self, emitter):
        self.emitter = emitter
        self.known = {}

    def never_na(self, node, depth=0) -> bool:
        if depth > MAX_NESTING_DEPTH:
            return False
        values = ConstantResolver.for_program(self.emitter, self.emitter.ctx.ast)
        node = values.immutable_source(node)
        key = id(node)
        if key not in self.known:
            self.known[key] = False
            self.known[key] = self._present(node, values, depth)
        return self.known[key]

    def _present(self, node, values, depth):
        if isinstance(node, NumberLiteral):
            return _finite(node.value)
        if isinstance(node, Identifier):
            return node.name in FINITE_BAR_VALUES and id(node) not in values.index.refs
        if isinstance(node, UnaryOp) and node.op in ("+", "-"):
            return self.never_na(node.operand, depth + 1)
        if isinstance(node, BinOp):
            if node.op in ("+", "-"):
                return self.never_na(node.left, depth + 1) and self.never_na(node.right, depth + 1)
            if node.op == "*":
                for factor, price in ((node.left, node.right), (node.right, node.left)):
                    proof = values.expression(values.immutable_source(factor))
                    if proof is not None and _finite(proof.value) and self.never_na(price, depth + 1):
                        return True
        return False


def parameter_class(name, parameter, bindings, prices=None):
    if parameter.text == parameter.default:
        return "absent"
    value = _literal(parameter.node, bindings)
    if name in ("id", "from_entry"):
        if _lowers_to_empty_string(parameter):
            value = ""
        if isinstance(value, str):
            return ("global" if not value else "named") if name == "from_entry" else (
                "literal" if value else "empty")
        return "dynamic"
    if name == "direction":
        if parameter.text == "true":
            return "long"
        if parameter.text == "false":
            return "short"
        return "dynamic"
    if name in NUMERIC_PARAMETERS:
        if _finite(value):
            return "literal"
        return "never_na" if prices is not None and prices.never_na(parameter.node) else "maybe_na"
    if name in ("comment", "oca_name"):
        if value == "":
            return "absent"
        return "literal" if isinstance(value, str) else "dynamic"
    if name in ("oca_type", "qty_type"):
        if isinstance(parameter.node, MemberAccess):
            value = ENUM_VALUES.get(_expression(parameter.node))
        if _finite(value) and str(int(value)) == parameter.default and value == int(value):
            return "absent"
        return f"literal:{int(value)}" if _finite(value) and value == int(value) else "dynamic"
    if name == "immediately":
        return "literal:true" if value is True else "dynamic"
    raise ValueError(f"unclassified lowered order parameter: {name}")


def _site_facts(ast, mutable_globals, recorded_nodes):
    """Source ordering, lexical shadows, and repeatability for authored call sites."""
    bindings = {}
    for node in ast.body:
        if isinstance(node, VarDecl):
            value = _literal(node.value, bindings)
            bindings[node.name] = (value if not node.is_var and not node.is_varip
                                   and node.name not in mutable_globals else None)
    facts = {}

    def block(statements, repeatable, visible, names=()):
        local = {name: None for name in names}
        scope = ChainMap(local, visible)
        for statement in statements:
            walk(statement, repeatable, scope)
            if isinstance(statement, VarDecl):
                local[statement.name] = None
            elif isinstance(statement, TupleAssign):
                local.update({name: None for name in statement.names})

    def walk(node, repeatable, visible):
        if id(node) in recorded_nodes:
            facts[id(node)] = (len(facts), "repeatable" if repeatable else "straight", dict(visible))
        if isinstance(node, (FuncDef, MethodDef)):
            block(node.body, True, visible,
                  (name if isinstance(name, str) else name[0] for name in node.params))
        elif isinstance(node, (ForStmt, ForInStmt, WhileStmt)):
            for field in ("start", "end", "step", "iterable", "condition"):
                expression = getattr(node, field, None)
                if expression is not None:
                    walk(expression, True, visible)
            names = ([node.var] if node.var else node.vars or []) if isinstance(node, (ForStmt, ForInStmt)) else ()
            block(node.body, True, visible, names)
        elif isinstance(node, IfStmt):
            walk(node.condition, repeatable, visible)
            block(node.body, repeatable, visible)
            block(node.else_body, repeatable, visible)
        elif isinstance(node, SwitchStmt):
            if node.expr is not None:
                walk(node.expr, repeatable, visible)
            for condition, statements in node.cases:
                if condition is not None:
                    walk(condition, repeatable, visible)
                block(statements, repeatable, visible)
            block(node.default_body, repeatable, visible)
        else:
            for child in reversed(list(syntax_children(node))):
                walk(child, repeatable, visible)

    for statement in ast.body:
        walk(statement, False, bindings)
    return facts


def settings_echo(constructor):
    settings = {}
    for name in _ORDER_SETTINGS:
        default = STRATEGY_PARAMS_BY_NAME[name].default
        # The receipt uses the last word of a Pine constant, e.g. strategy.cash → cash.
        settings[name] = default.rpartition(".")[2] if isinstance(default, str) else default
    pooc = STRATEGY_PARAMS_BY_NAME["process_orders_on_close"].default
    for statement in constructor:
        match = re.fullmatch(r"        cfg\.(\w+) = (.*);", statement)
        if match is None:
            continue
        name, text = match.groups()
        if name == "process_orders_on_close":
            pooc = text == "true"
        elif name == "close_entries_rule_any":
            settings["close_entries_rule"] = "ANY" if text == "true" else "FIFO"
        elif name in settings:
            if text.startswith("static_cast<int>("):
                settings[name] = SETTING_ENUMS[text[len("static_cast<int>("):-1]]
            else:
                value = float(text)
                settings[name] = (int(value) if name in ("pyramiding", "slippage") else value) if math.isfinite(value) else None
    return settings, pooc


def order_shapes_document(emitter) -> str:
    recorded_nodes = {id(record.node) for record in emitter._order_shape_calls.values()}
    facts = _site_facts(emitter.ctx.ast, emitter.ctx.global_mutable_infos, recorded_nodes)
    prices = _PriceFacts(emitter)
    records = sorted(emitter._order_shape_calls.values(), key=lambda record: (
        record.node.loc.line if record.node.loc else 0,
        record.node.loc.col if record.node.loc else 0,
        facts.get(id(record.node), (len(facts),))[0],
    ))
    calls = []
    ids = []
    for site, record in enumerate(records):
        _order, context, bindings = facts.get(id(record.node), (site, record.context, {}))
        descriptor = {"site": site, "call": record.call, "context": context}
        if record.form is not None:
            descriptor["form"] = record.form
        descriptor.update({name: parameter_class(name, parameter, bindings, prices)
                           for name, parameter in record.parameters.items()})
        calls.append(descriptor)
        ids.append({name: "" if parameter.node is None or _lowers_to_empty_string(parameter)
                    else _literal(parameter.node, bindings)
                    for name, parameter in record.parameters.items() if name in ("id", "from_entry")})
    entries = [(site, ids[site].get("id"), call.get("direction"))
               for site, call in enumerate(calls) if call["call"] in ("entry", "order")
               and call["id"] in ("literal", "empty")]
    long_ids = {name for _site, name, direction in entries if direction == "long"}
    short_ids = {name for _site, name, direction in entries if direction == "short"}
    for site, call in enumerate(calls):
        if call["call"] not in ("exit", "close", "cancel"):
            continue
        target = ids[site].get("from_entry" if call["call"] == "exit" else "id")
        global_target = target == "" and call["call"] in ("exit", "close")
        matching = [(entry_site, direction) for entry_site, name, direction in entries
                    if global_target or target is not None and target == name]
        directions = {direction for _entry_site, direction in matching}
        call["target"] = ("both" if "dynamic" in directions or directions >= {"long", "short"}
                          else "long" if "long" in directions else "short" if "short" in directions
                          else "dangling")
        if call["call"] == "exit":
            before = any(entry_site > site for entry_site, _direction in matching)
            after = any(entry_site < site for entry_site, _direction in matching)
            call["order"] = "mixed" if before and after or not matching else "before" if before else "after"
    counts = Counter(name for _site, name, _direction in entries)
    settings, pooc = settings_echo(emitter._order_shape_constructor)
    unmodeled = {_expression(node.callee) for node, _depth in iter_ast_nodes(emitter.ctx.ast)
                 if isinstance(node, FuncCall) and (_expression(node.callee) or "").startswith("strategy.")
                 and _expression(node.callee) not in READ_ONLY_STRATEGY_CALLS
                 and id(node) not in recorded_nodes}
    return json.dumps({
        "version": 1, "process_orders_on_close": pooc, "calls": calls,
        "entry_ids": {"long": len(long_ids), "short": len(short_ids),
                      "shared": len(long_ids & short_ids), "multi_site": sum(count > 1 for count in counts.values())},
        "host_reads": sorted(emitter._order_shape_host_reads), "settings": settings,
        "unmodeled": sorted(unmodeled),
    }, sort_keys=True, separators=(",", ":"), allow_nan=False)
