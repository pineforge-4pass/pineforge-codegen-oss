"""The lists a program can hold at one time, stated for a host that sizes its memory.

A list the class keeps is read from the line that declares it. Every other list
is noted where its C++ is written: with the type it has there, and with the
place of the script it belongs to. So a function written several times is noted
once, and its lists count once for each place that calls it.
"""

from collections import Counter
from dataclasses import dataclass
import json
import re

from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import ASTNode, FuncCall, IfStmt, MemberAccess, SwitchStmt, Ternary, VarDecl
from ..limits import iter_ast_nodes
from .run_stops import LIST_MEMORY_BEGIN, LIST_MEMORY_END


# Bytes of one entry. A drawing is a handle; array.mode counts in a hash table,
# whose entry carries its pointers and its share of the buckets.
_ENTRY_BYTES = {
    "double": 8, "int64_t": 8, "int": 4, "bool": 1, "std::string": 32,
    "Line": 4, "Box": 4, "Label": 4, "Linefill": 4, "_PFPolyline": 4, "ChartPoint": 24,
    "mode": 56,
}
_LARGEST_ENTRY = 32
# The largest length that a reader of the document can hold in 64 bits.
_LONGEST = 2**63 - 1
_LIST_TYPE = re.compile(r"std::vector<([^<>]+)>")
_HISTORY_OF = re.compile(r"decltype\((\w+)\)")
# The bars a history keeps when its declaration names no number.
_HISTORY_DEFAULT = 500
# The requests a script may make, each with its own copy of a request whose
# symbol or timeframe is only known at run time.
_REQUEST_CONTEXTS = 64

_GROWING = frozenset({"push", "unshift", "insert", "concat"})
# Array methods that return a list of their own; None: a list like the receiver.
_METHOD_RESULTS = {
    "copy": None, "slice": None, "abs": "std::vector<double>",
    "standardize": "std::vector<double>", "sort_indices": "std::vector<int>",
}
# Array methods that work on a copy. ``min`` and ``max`` do so only for a rank.
_COPYING = frozenset({
    "concat", "median", "percentile_linear_interpolation", "percentile_nearest_rank",
})
# Other calls that return a list, and its length: None when the run decides it.
_CALL_RESULTS = {
    "split": None, "keys": None, "values": None, "row": None, "col": None,
    "eigenvalues": None, "mult": None, "security_lower_tf": None, "pivot_point_levels": 11,
}
_LABELS = frozenset({
    "id", "from_entry", "oca_name",
    "comment", "comment_profit", "comment_loss", "comment_trailing",
    "alert_message", "alert_profit", "alert_loss", "alert_trailing",
})


def _entry_bytes(element: str) -> int:
    if element.startswith("::pfudt::"):
        return 4  # an object is a handle too
    return _ENTRY_BYTES.get(element, _LARGEST_ENTRY)


def _row(element: str, persistent: bool, history: int) -> dict:
    return {"bytes": _entry_bytes(element), "text": element == "std::string",
            "var": persistent, "history": history}


# ---------------------------------------------------------------------------
# Notes, taken where the emitter writes a list
# ---------------------------------------------------------------------------

@dataclass
class ListNote:
    node: ASTNode  # held, so that no other node can take its id
    use: object
    element: str
    count: int
    size: object


def note_list(emitter, node, cpp_type: str | None, size, use="value", count: int = 1) -> None:
    """Note the lists in ``cpp_type`` that the program makes for one place of the script.

    ``size`` is the length they are made with: a number, the argument that
    names it, 0 for a copy of a list that counts already, None when it is not
    known. ``use`` tells apart the lists that one place makes.
    """
    notes = getattr(emitter, "_list_notes", None)
    if notes is None or node is None:
        return
    for index, element in enumerate(_LIST_TYPE.findall(cpp_type or "")):
        held = notes.setdefault(
            (id(node), use, index), ListNote(node, use, element, count, size))
        held.element = max(held.element, element, key=_entry_bytes)
        held.count = max(held.count, count)


def note_list_method(emitter, node, method: str, args: list, cpp_type: str) -> None:
    """Note what an array method makes: a longer list, a new one, a copy it works on."""
    if method in _GROWING:
        emitter._lists_grow = True
    if method in _METHOD_RESULTS:
        note_list(emitter, node, _METHOD_RESULTS[method] or cpp_type, 0)
    elif method in _COPYING or (method in ("min", "max") and args):
        note_list(emitter, node, cpp_type, 0, "work")
    elif method == "mode":
        note_list(emitter, node, "std::vector<mode>", 0, "work")


def _list_functions(emitter) -> set[str]:
    names = getattr(emitter, "_list_function_names", None)
    if names is None:
        names = emitter._list_function_names = {
            info.name.rpartition(".")[2] for info in emitter.ctx.func_infos
            if getattr(info.return_type_spec, "kind", None) == "array"}
    return names


def note_list_call(emitter, node: FuncCall, cpp: str) -> str:
    """Note a call that returns a list of its own; its C++ passes through unchanged."""
    # A bare name reads a member of the class, which has its own row.
    if getattr(emitter, "_list_notes", None) is None or cpp.isidentifier():
        return cpp
    name = getattr(node.callee, "member", None) or getattr(node.callee, "name", None)
    if name == "pivot_point_levels":
        note_list(emitter, node, "std::vector<double>", _CALL_RESULTS[name])
    elif name in _CALL_RESULTS or name in _list_functions(emitter):
        spec = emitter._type_spec_from_expr(node)
        if spec is not None and spec.kind == "array":
            note_list(emitter, node, emitter._type_spec_to_cpp(spec), _CALL_RESULTS.get(name, 0))
    return cpp


def note_list_variable(emitter, node: VarDecl, written: list[str], pad: str) -> None:
    """Note the list a declaration keeps in a local, from the line that declares it."""
    for line in written:
        declared, equals, _ = line.partition(" = ")
        if not equals or "&" in declared:  # a second name of a list that counts already
            continue
        if declared.startswith(f"{pad}std::vector<"):
            note_list(emitter, node, declared, 0, "variable")
        elif declared.startswith(f"{pad}_PFArrayHistoryValue<"):
            # Made by copying its first value, which so counts beside it.
            note_list(emitter, node, declared, 0, "copied variable")


def note_tuple_lists(emitter, node, types: list[str], written: list[str], pad: str) -> None:
    """Note the lists a tuple hands over, and their copies when they get names of their own."""
    for index, (name, cpp_type) in enumerate(zip(node.names, types)):
        named = f"{pad}auto {emitter._safe_name(name)} = "
        copied = any(line.startswith(named) for line in written)
        note_list(emitter, node, cpp_type, 0, ("tuple", index), 1 + copied)


# ---------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------

def _member_rows(emitter) -> list[dict]:
    """The lists the class keeps, each with the past copies kept of it."""
    alias = emitter._retained_alias_plan.cpp_name
    run_time = {
        name for item in emitter._security_calls if item.get("runtime_context")
        for name in emitter._runtime_security_member_names(item["sec_id"])}
    lists = []
    past = Counter()
    for line in emitter._list_declarations:
        kind, _, name = line.strip().rstrip(";").split(" = ", 1)[0].rpartition(" ")
        name, _, depth = name.partition("{")
        outer, _, inner = kind.partition("<")
        elements = _LIST_TYPE.findall(kind)
        source = _HISTORY_OF.search(inner)
        if outer == alias:
            lists.append((name, inner[:-1], 0))
        elif outer in ("std::vector", "std::tuple", "std::optional", "_PFArrayHistoryValue"):
            lists += [(name, element, 0) for element in elements]
        elif elements or source:
            kept = int(depth.rstrip("}")) if depth else _HISTORY_DEFAULT
            lists += [(name, element, kept) for element in elements]
            if source:
                past[source[1]] += kept
    return [
        _row(element, True, kept + past[name])
        for name, element, kept in lists
        for _ in range(1 + _REQUEST_CONTEXTS * (name in run_time)
                       + emitter._requested_copies[name])]


class _Script:
    """Which places call a function, and where a value of the script is written."""

    def __init__(self, emitter):
        # The constants use the type rules, which take notes themselves.
        from .constant_values import ConstantResolver

        self.emitter = emitter
        self.constants = ConstantResolver.for_program(emitter, emitter.ctx.ast)
        self.owner = {}        # part of a function's body -> the function
        self.places = Counter()  # function -> the calls of it
        self.arguments = {}    # (function, parameter) -> what each call hands over
        self.alerts = []
        self.patterns = []
        # First values that become their variable without a list of their own.
        self.moved = set()
        methods = {}
        for info in emitter.ctx.func_infos:
            if info.node is None:
                continue
            self.owner.update((id(part), info.name) for part, _ in iter_ast_nodes(info.node))
            if info.is_udt_method:
                methods.setdefault(info.name.rpartition(".")[2], []).append((info, ()))
        for node, _ in iter_ast_nodes(emitter.ctx.ast):
            if isinstance(node, FuncCall):
                self._add_call(node, methods)
            elif isinstance(node, VarDecl) and (
                    node.is_var or node.is_varip
                    or (id(node), "variable", 0) in emitter._list_notes):
                self.moved.add(id(node.value))

    def _add_call(self, call: FuncCall, methods: dict) -> None:
        name, namespace = self.emitter._resolve_callee(call.callee)
        if (name, namespace) == ("alert", None):
            self.alerts.append(call.args[0] if call.args else call.kwargs.get("message"))
        elif (name, namespace) == ("match", "str"):
            self.patterns.append(call.args[1] if len(call.args) > 1 else call.kwargs.get("regex"))
        # A method call that is not bound can reach every method of its name.
        for info, bound in (self.emitter._wide_callable_args(call)
                            or methods.get(getattr(call.callee, "member", None), ())):
            self.places[info.name] += 1
            supplied = dict(bound)
            function = info.name.rpartition(".")[2]
            for index, parameter in enumerate(info.node.params):
                self.arguments.setdefault((function, parameter), []).append(supplied.get(index))

    def sources(self, node) -> list:
        """The expressions a value comes from, through names, choices and parameters."""
        terminal = self.emitter._selection_terminal_expr
        index = self.constants.index
        found = []
        seen = set()
        pending = [node]
        while pending:
            node = self.constants.stable_source(pending.pop())
            if node is None or id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, Ternary):
                pending += (node.true_val, node.false_val)
                continue
            if isinstance(node, IfStmt):
                pending += (terminal(node.body), terminal(node.else_body))
                continue
            if isinstance(node, SwitchStmt):
                pending += [terminal(body) for _, body in node.cases]
                pending.append(terminal(node.default_body))
                continue
            binding = index.refs.get(id(node))
            handed = (self.arguments.get(binding[1:], (None,))
                      if binding is not None and binding[0] == "param"
                      and binding not in index.unstable else (None,))
            if None in handed:
                found.append(node)
            else:
                pending += handed
        return found

    def longest_text(self, arguments) -> int | None:
        """Bytes of the longest text; None when the run makes one of them."""
        longest = 0
        for argument in arguments:
            for source in self.sources(argument):
                if self.emitter._is_na_expr(source):
                    continue
                text = self.constants.plain_string_default(source)
                if text is None:
                    return None
                longest = max(longest, len(text.encode("utf-8", "surrogatepass")))
        return longest

    def makes_session_texts(self) -> bool:
        """Whether a session argument is neither a constant, an input nor the symbol's own."""
        emitter = self.emitter
        return any(
            not (emitter._is_na_expr(source)
                 or (isinstance(source, FuncCall) and emitter._is_input_call(source))
                 or (isinstance(source, MemberAccess) and source.member == "session"
                     and ValueBindings.namespace_name(source.object) == "syminfo")
                 or self.constants.plain_string_default(source) is not None)
            for argument in emitter._session_texts.values()
            for source in self.sources(argument))

    def longest_list(self) -> int | None:
        """The longest a call makes a list; None when one can grow or a size is not constant."""
        emitter = self.emitter
        if emitter._lists_grow or any(
                item.get("is_lower_tf_array") for item in emitter._security_calls):
            return None
        longest = 0
        for note in emitter._list_notes.values():
            for size in (self.sources(note.size) if isinstance(note.size, ASTNode)
                         else (note.size,)):
                if isinstance(size, ASTNode):
                    size = self.constants.numeric_value(size, contract="number")
                if size is None:
                    return None
                # Not larger: a missing size, whose list is empty, and a
                # negative one, which ends the run. Where a list ends is a
                # setting of the run, so the length stands here as it is.
                if size > longest:
                    longest = int(min(size, _LONGEST))
        return longest

    def noted_rows(self) -> list[dict]:
        """The lists outside the class, once for each place that can hold them."""
        emitter = self.emitter
        rows = []
        for note in sorted(emitter._list_notes.values(), key=lambda note: (
                (note.node.loc.line, note.node.loc.col) if note.node.loc else (0, 0))):
            if note.use == "value" and id(note.node) in self.moved:
                continue
            owner = self.owner.get(id(note.node))
            places = 1 if owner is None else self.places[owner]
            names = getattr(note.node, "names", None)
            name = names[note.use[1]] if names else getattr(note.node, "name", None)
            history = emitter._local_array_histories.get((id(note.node), name))
            held = 0
            if history is not None and history.capacity != 1:
                # A copy of the function that keeps the history has its row in the class.
                held = len(emitter._inline_history_contexts_for_owner(history.owner))
            rows += [_row(note.element, False, 0)] * max(places * note.count - held, 0)
        return rows


def memory_sites_document(emitter) -> str:
    script = _Script(emitter)
    labels = [
        argument for record in emitter._order_shape_calls.values()
        for name, argument in emitter._resolve_func_args(
            record.node, f"strategy.{record.call}").items()
        if name in _LABELS]
    return json.dumps({
        "version": 1,
        "recalculates": emitter.ctx.strategy_params.get("calc_on_order_fills") is True,
        # The run decides how many objects there are.
        "lists_in_objects": bool(emitter._udt_field_type_specs),
        "longest_list": script.longest_list(),
        "longest_label": script.longest_text(labels + script.alerts),
        "longest_pattern": script.longest_text(script.patterns),
        "session_texts_made": script.makes_session_texts(),
        "lists": _member_rows(emitter) + script.noted_rows(),
    }, separators=(",", ":"))


def memory_sites_export(emitter) -> list[str]:
    return [
        LIST_MEMORY_BEGIN,
        "    uint32_t strategy_memory_sites_api_version(void) { return 1u; }",
        "    int strategy_memory_sites_receipt(void* s, char* json, size_t capacity, size_t* required, char* error, size_t error_capacity) {",
        "        if (required) *required = 0;",
        "        return ::pineforge::checked_settings::boundary(error, error_capacity, [&] {",
        '            ::pineforge::checked_settings::require(s != nullptr, "null strategy");',
        f"            ::pineforge::checked_settings::receipt({json.dumps(memory_sites_document(emitter))}, json, capacity, required);",
        "        });", "    }",
        LIST_MEMORY_END,
    ]
