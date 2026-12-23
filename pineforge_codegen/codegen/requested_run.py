"""The script's own lines, run on the bars of a request.

``requested_lines.py`` makes what a request asks for a line of the script, and
the chart's writer writes that line as it writes any other. Here the line leaves
the chart's calculation, and the request gets a calculation of its own: the line
and the statements above it that lead to its value, as the chart's writer wrote
them. What stands below the call is not part of it: on TradingView a request
sees only the lines above its call.

The same text runs for the chart and for a request. What differs is what it
finds: while the lines run, the request's own copies of the variables, the
indicators and the histories they name change places with the members of the
strategy, and the requested bar stands for the chart's (``_PFRequestedRun``).
So do the stores of the script's objects, if the lines use any.
A function that both of them call needs no second text either. The copies are
made as a run starts, ahead of the first bar.

Where the text reads the value of another request, the chart has it at hand. The
lines ask that request where they run, on the bars of theirs (``_asked_inside``).

A requested bar can be worked out several times until it is complete. Each time
starts from what the bar before it left (``_PFRequestedKept_N``).

An order in a statement that a request needs is the chart's alone to place.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import cached_property
import re

from ..analyzer.value_bindings import ValueBindings
from ..ast_nodes import (
    Assignment, ForInStmt, FuncCall, Identifier, MemberAccess, Subscript, TupleAssign,
    TupleLiteral, VarDecl,
)
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Phase
from ..external_requests import request_place
from ..limits import iter_ast_nodes
from ..pine_spelling import _matching_paren, expr_start
from ..requested_lines import request_places, requests_with_a_turn
from ..security_contexts import REQUESTED_LINE_ANNOTATION, _request_name, _request_payload
from .drawing import DRAWING_COLLECTED
from .graph_journal import (
    MAP_DELTA, MAP_FULL, MAP_READ, MATRIX_DELTA, MATRIX_EAGER, MATRIX_FULL, MATRIX_MIXED,
    MATRIX_READ,
)
from .helpers import cpp_code_only
from .host_members import HOST_MEMBER_NAMES
from .memory_sites import _REQUEST_CONTEXTS
from .object_memory import _member_types, object_lines, requested_collector
from .run_stops import list_room
from .tables import (
    ARRAY_JOURNAL_DELTA_METHODS, ARRAY_JOURNAL_FULL_METHODS, ARRAY_JOURNAL_READ_METHODS,
    DRAWING_ARENA, SECURITY_BAR_FIELD_EXPRS, TIMEZONE_LAMBDA_BODIES,
)


class NoRequestedRun(Exception):
    """The lines of these requests can't run on the requested bars."""

    def __init__(self, requests: set[tuple]) -> None:
        super().__init__("the lines of a request can't run on its bars")
        self.requests = requests


# The blocks of the chart's calculation that run once, by the line that opens them.
_INPUTS_ONCE = "        if (!_inputs_initialized_) {"
_VALUES_ONCE = "        if (!_var_initialized) {"
_INDICATORS_ONCE = "        if (!_ta_initialized_) {"
_ONCE = (_INPUTS_ONCE, _VALUES_ONCE, _INDICATORS_ONCE)
# The line that opens the trace, which a run records beside the script: once for
# each calculation of the chart, and never for a request.
_TRACE = "        if (trace_enabled_) {"

# Where a name of the program begins: ``b`` in ``a.b`` and ``a->b`` is a member
# of something else, in ``this->b`` it is the program's own.
_OWN = r"(?<![\w.])(?:(?<!->)|(?<=this->))"
_NAMES = re.compile(_OWN + r"[A-Za-z_]\w*")
_WRITES = re.compile(
    _OWN + r"([A-Za-z_]\w*)(?:\[[^\[\]]*\])?\s*(?:(?:[-+*/%&|^]|<<|>>)?=(?!=)|\+\+|--)"
    r"|(?:\+\+|--|&\s*\w+\s*=)\s*(?:this->)?([A-Za-z_]\w*)")
_CALLS_ON = re.compile(_OWN + r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)\s*(?:<[^<>;()]*>\s*)?\(")
_CALLS_THAT_READ = frozenset({"current", "size", "is_na", "empty"})
_LOCALS = re.compile(
    r"^( +)(?!(?:return|else|case|throw|goto|delete)\b)(?:const )?[A-Za-z_][\w:]*(?:<[^;=()]*>)?"
    r"(?: const)?[&*]* +[&*]*([A-Za-z_]\w*) *(?:=(?!=)|;|\{|\()", re.MULTILINE)
_LOCAL_PARTS = re.compile(r"^( +)(?:const )?auto&?&? *\[([^\]]*)\]", re.MULTILINE)
# A name with a bracket, and what stands before it in the first line of a function.
_NAMED_BRACKET = re.compile(r"([^(){}=;]*?)\b([A-Za-z_]\w*)\(")
# Where a loop says which bar it stops the run on: no value of the script.
_LOOP_PLACE = re.compile(r"\{bar_index_, \d+\}|\bstd::to_string\(bar_index_\)")
# The fixed text of a calendar call. It has locals of its own and calls the C library: a name
# in it is never the script's, also where a variable of the script is spelled the same.
_CALENDAR_TEXTS = tuple(map(cpp_code_only, TIMEZONE_LAMBDA_BODIES))

# What stands for one bar of the chart in the text of a calculation.
_BAR_NAMES = frozenset({
    "current_bar_", "bar_index_", "history_advances_new_bar", "prev_bar_timestamp_"})
# What a request gave the chart, with its id, and what tells that it has no value.
_RESULTS = re.compile(
    r"_req_sec_(?:lower_tf_)?(\d+)|_runtime_request_"
    r"|_pf_(?:sec|rec)_(?:missing|missed|rate|currency)_")
# What only the chart does: an order, a risk rule, a line in the log.
_ORDERS = re.compile(r"strategy_(?!convert_)\w+|set_pine_risk_\w+")
_LOGS = re.compile(r"pine_log_info|pine_log_warning|pine_log_error")
# What the script draws matters to a request that reads it from a drawing.
_DRAWING_STORES = frozenset({*DRAWING_ARENA.values(), "_pf_filled_line_"})
_DRAWING_READS = re.compile(r"pf_(?:line|box|label|linefill)_(?:get|copy)\w*")

_NUMBERS = frozenset({"double", "int", "int64_t", "bool"})
# A member of such a type changes only where the text writes its name. Any other
# type (a list, an indicator) can change wherever it is named.
_PLAIN = re.compile(
    r"double|bool|int|u?int\d+_t|std::string|Line|Box|Label|Linefill|_PFPolyline|::pfudt::\w+"
    r"|Series<.*>")
# Two members of such a kind can hold the same collection.
_SHARED = re.compile(r"\b(PineMap|PineMatrix|PineGenericMatrix|_PFArrayField)\b")
_READ_METHODS = {
    "array": ARRAY_JOURNAL_READ_METHODS - {"slice"}, "map": MAP_READ, "matrix": MATRIX_READ}
_ANY_READ_METHOD = frozenset().union(*_READ_METHODS.values())
_CHANGING_METHODS = frozenset().union(
    ARRAY_JOURNAL_DELTA_METHODS, ARRAY_JOURNAL_FULL_METHODS, MAP_DELTA, MAP_FULL,
    MATRIX_DELTA, MATRIX_EAGER, MATRIX_FULL, MATRIX_MIXED)


def _read(code: str) -> tuple[frozenset, frozenset]:
    """The names in ``code``, and those that it writes itself."""
    for fixed in _CALENDAR_TEXTS:
        code = code.replace(fixed, " ")
    code = _LOOP_PLACE.sub(" ", code)
    writes = {match[1] or match[2] for match in _WRITES.finditer(code)}
    writes.update(name for name, method in _CALLS_ON.findall(code)
                  if method not in _CALLS_THAT_READ)
    return frozenset(_NAMES.findall(code)), frozenset(writes)


def _declared(code: str, indent: int | None = None) -> set[str]:
    """The locals that ``code`` declares, at ``indent`` or at any depth."""
    names: set[str] = set()
    for match in _LOCALS.finditer(code):
        if indent in (None, len(match[1])):
            names.add(match[2])
    for match in _LOCAL_PARTS.finditer(code):
        if indent in (None, len(match[1])):
            names.update(name.strip() for name in match[2].split(","))
    return names


def _function_name(line: str) -> str | None:
    """The name of the function that ``line`` of the class opens, if it opens
    one: the first name with a bracket that is no part of the type. A type has
    brackets of its own in ``decltype(...)`` and between ``<`` and ``>``."""
    at = 4 if re.match(r" {4}[A-Za-z_]", line) else None
    outside = ""
    while at is not None and (found := _NAMED_BRACKET.match(line, at)):
        outside += found[1]
        if found[2] != "decltype" and outside.count("<") == outside.count(">"):
            return found[2] if "{" in line[found.end():] else None
        at = _matching_paren(line, found.end() - 1)
    return None


class _Piece:
    """Some lines of the chart's calculation: a statement of the script
    (``stmt``), or a step of what the chart does around them. A step of a block
    that runs once is a piece by itself: ``block`` is the line that opens the
    block, and ``other`` is set in its ``else``."""

    __slots__ = ("block", "lines", "locals", "names", "other", "place", "stmt", "writes")

    def __init__(self, lines, stmt=None, block=None, other=False) -> None:
        self.lines, self.stmt, self.block, self.other = lines, stmt, block, other

    @property
    def requested(self) -> bool:
        """Whether it is a line that a request asks for."""
        return REQUESTED_LINE_ANNOTATION in (getattr(self.stmt, "annotations", None) or {})

    def settle(self, place: int) -> None:
        self.place = place
        code = cpp_code_only("\n".join(
            self.lines if self.block is None else [self.block, *self.lines]))
        self.names, self.writes = _read(code)
        self.locals = frozenset(_declared(code, 8 if self.block is None else 12))


@dataclass
class _Function:
    """A function of the class: where it stands in the lines of the program,
    the names in it, those it writes, and the functions it calls."""

    first: int
    last: int
    names: frozenset
    writes: frozenset
    calls: tuple = ()


@dataclass
class _Run:
    """The calculation of one request."""

    before: list      # the pieces that lead to the lines
    lines: list       # the lines the request asks for
    after: list       # what the end of a bar does for the pieces
    members: list     # what the request has for itself
    objects: bool     # whether the stores of the script's objects are among them
    types: list       # the C++ types of the parts of its value
    values: list      # the C++ that gives them
    silent: list      # the functions its text names that only the chart runs


def _steps(elements: list[str]) -> list[_Piece]:
    """What the chart does ahead of its statements or after them."""
    pieces: list[_Piece] = []
    block, other, new = None, False, True
    for text in elements:
        if block is None and text in _ONCE:
            block, other, new = text, False, True
        elif block is not None and text == "        }":
            block, other, new = None, False, True
        elif block is not None and text == "        } else {":
            other, new = True, True
        else:
            indent = 8 if block is None else 12
            if (new or text[:indent].isspace() and text[indent:indent + 1] not in (" ", "}", ")", "")
                    and not text.startswith("else", indent)):
                pieces.append(_Piece([], block=block, other=other))
                new = False
            pieces[-1].lines.append(text)
    return pieces


def _text_of(pieces: list[_Piece]) -> list[str]:
    """The lines of ``pieces``, each step of a block in that block again."""
    lines: list[str] = []
    block, other = None, False
    for piece in pieces:
        if piece.block != block:
            if block is not None:
                lines.append("        }")
            if piece.block is not None:
                lines.append(piece.block)
            block, other = piece.block, False
        if piece.other != other:
            lines.append("        } else {")
            other = piece.other
        lines += piece.lines
    if block is not None:
        lines.append("        }")
    return lines


class RequestedRunEmitter:
    """CodeGen mixin: the calculations of the requests that have lines of their
    own (``requested_lines.py``), and the choice of the requests that need them."""

    def _init_requested_runs(self) -> None:
        # The requests whose values the evaluators can only take from the
        # chart: the translation that follows gives them lines of their own.
        self.requests_to_run: set[tuple] = set()
        # What the requests change without the chart (``PayloadNames.turnless``).
        self.turnless: list[tuple] = []
        # By request and name: what the evaluator holds in the place of a name
        # that it can't read, the refusal, the request, and whether the name is
        # a parameter (``_security_unread_name``).
        self._unread_names: dict[tuple[int, str], tuple[str, Diagnostic, dict, bool]] = {}
        # How many copies of each member the requests keep (memory_sites.py).
        self._requested_copies: Counter = Counter()
        self._requested_runs: dict[int, _Run] = {}
        self._requests_without_run: set[tuple] = set()
        self._chart_pieces: list[_Piece] = []
        self._requested_line_of: dict[str, _Piece] = {}
        self._requested_functions: dict[str, list[_Function]] = {}
        self._requested_reach: dict[str, tuple] = {}
        # The functions that ask for the timeframe of the bar they run on.
        self._requested_retimed: set[str] = set()
        # The requests behind what each one asks for (``_requests_of``).
        self._requests_behind: dict[int, list[dict]] = {}
        # Whether the lines of a request read what they should where they read
        # another one, by the ids of both; and whether any of them ask one.
        self._result_fits: dict[tuple[int, int], bool] = {}
        self._lines_ask: bool = False

    # ------------------------------------------------------------------
    # What the chart's calculation is made of
    # ------------------------------------------------------------------

    def _take_requested_lines(self, lines: list[str], start: int, marks: list[tuple]) -> None:
        """Take the lines that only requests ask for out of the chart's
        calculation, which ``lines`` holds from ``start`` on. ``marks`` tells
        where each statement begins, and where the last one ends."""
        first, last = marks[0][0], marks[-1][0]
        kept = lines[start:first]
        pieces = _steps(kept)
        for (at, stmt), (end, _next) in zip(marks, marks[1:]):
            if at == end:
                continue
            piece = _Piece(lines[at:end], stmt)
            pieces.append(piece)
            if not piece.requested:
                kept += piece.lines
                continue
            names = stmt.names if isinstance(stmt, TupleAssign) else [stmt.name]
            self._requested_line_of.update(dict.fromkeys(names, piece))
        closing = lines[last:]
        pieces += [piece for piece in _steps(closing) if piece.lines[0] != _TRACE]
        for place, piece in enumerate(pieces):
            piece.settle(place)
        self._chart_pieces = pieces
        if self._requested_line_of:
            lines[start:] = kept + closing

    def _read_requested_functions(self, lines: list[str]) -> None:
        """Read the functions of the class that stand in ``lines``. Those that
        ask a request (``_runtime_request_N``) are written after them."""
        functions: dict[str, list[_Function]] = {}
        opened = next(index for index, text in enumerate(lines)
                      if text.startswith("class GeneratedStrategy"))
        name, first, body = None, 0, []
        for index in range(opened, len(lines)):
            for line in lines[index].split("\n"):
                if name is None:
                    name, first, body = _function_name(line), index, [line]
                    if name is None:
                        continue
                    closed = line.count("{") <= line.count("}")
                else:
                    body.append(line)
                    closed = line.startswith("    }")
                if closed:
                    functions.setdefault(name, []).append(
                        _Function(first, index, *_read(cpp_code_only("\n".join(body)))))
                    name = None
        for name in DRAWING_COLLECTED.values():
            for function in functions.get(name, ()):
                # The variables it looks at only keep their drawings.
                function.names &= _DRAWING_STORES
        for group in functions.values():
            for function in group:
                function.calls = tuple(called for called in function.names if called in functions)
        self._requested_functions = functions
        self._requested_reach = {}

    def _requested_behind(self, name: str) -> tuple:
        """What stands behind a call of the function ``name`` of the class:
        the functions it leads to, the names in them and those they write."""
        known = self._requested_reach.get(name)
        if known is None:
            found, pending = {name}, [name]
            while pending:
                for function in self._requested_functions[pending.pop()]:
                    fresh = [called for called in function.calls if called not in found]
                    found.update(fresh)
                    pending += fresh
            group = [function for called in found for function in self._requested_functions[called]]
            known = self._requested_reach[name] = (
                found, frozenset().union(*(function.names for function in group)),
                frozenset().union(*(function.writes for function in group)))
        return known

    def _requested_calls(self, names) -> tuple[set, set, set]:
        """The same of all the functions that a text with ``names`` calls."""
        reached: tuple[set, set, set] = (set(), set(), set())
        for name in names:
            if name in self._requested_functions:
                for parts, more in zip(reached, self._requested_behind(name)):
                    parts |= more
        return reached

    # ------------------------------------------------------------------
    # Which piece can change what
    # ------------------------------------------------------------------

    @cached_property
    def _requested_members(self) -> dict[str, str]:
        """The members a request can have for itself, in the order of their
        declarations, each with its C++ type. What another request gave the
        chart is none of them."""
        journal = getattr(self, "_array_journal_member_name", None)
        members = {
            name: cpp for name, cpp in _member_types(
                self, self._runtime_security_declarations).items()
            if name != journal and not self._history_version_clock_member(name)
            and _RESULTS.match(name) is None}
        members.update((member, "std::pair") for member, _node in self._period_members.values())
        if self._requested_streams is not None:
            members[self._requested_streams] = "std::array"
        return members

    @property
    def _requested_streams(self) -> str | None:
        """The member with the random numbers of the chart's lines, if any draws one."""
        return self._random_streams_member(None) if self._random_streams.get(None) else None

    @cached_property
    def _requested_stores(self) -> frozenset:
        """The stores of the script's objects, and what undoes a change of one."""
        if not self._udt_defs:
            return frozenset()
        return frozenset((self._udt_undo_coordinator_member_name,
                          *map(self._udt_arena_member_name, self._udt_defs)))

    @cached_property
    def _requested_kinds(self) -> tuple[dict, dict]:
        """The kinds of collections that several names can hold: the kinds of
        each member, and the members of each kind."""
        fields = getattr(self, "_udt_record_fields", {})
        types = dict(self._requested_members)
        for name in self._udt_defs:
            types[self._udt_arena_member_name(name)] = " ".join(
                cpp for _field, cpp in fields.get(name, ()))
        kinds = {name: set(_SHARED.findall(cpp)) for name, cpp in types.items()}
        if any("_PFArrayField" in held for held in kinds.values()):
            # Such a field can be a list that a variable holds.
            for name, held in kinds.items():
                if "std::vector<" in types[name]:
                    held.add("_PFArrayField")
        members: dict[str, list[str]] = {}
        for name, held in kinds.items():
            for kind in held:
                members.setdefault(kind, []).append(name)
        return kinds, members

    @cached_property
    def _requested_method_names(self) -> frozenset:
        """The methods that the script defines."""
        return frozenset(info.name.rpartition(".")[2] for info in self.ctx.func_infos
                         if getattr(info, "is_udt_method", False))

    def _requested_uses(self, stmt) -> tuple[set, bool]:
        """The C++ names of the collections that ``stmt`` only reads, and
        whether it can change what an object holds."""
        reading: set[int] = set()
        only_read: set[str] = set()
        used: set[str] = set()
        objects = False
        for node, _depth in iter_ast_nodes(stmt):
            receiver, reads = None, True
            if isinstance(node, Subscript):
                receiver = node.object
            elif isinstance(node, ForInStmt):
                receiver = node.iterable
            elif isinstance(node, Identifier):
                (only_read if id(node) in reading else used).add(node.name)
            elif isinstance(node, VarDecl):
                used.add(node.name)
            elif isinstance(node, TupleAssign):
                used.update(node.names)
            elif isinstance(node, Assignment):
                objects = objects or not isinstance(node.target, Identifier)
            elif isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess):
                method = node.callee.member
                space = ValueBindings.namespace_name(node.callee.object)
                if space in _READ_METHODS:
                    receiver = node.args[0] if node.args else node.kwargs.get("id")
                    reads = method in _READ_METHODS[space]
                    if method.startswith("new") or method == "from":
                        continue
                elif space is None and method not in self._requested_method_names:
                    receiver = node.callee.object
                    reads = method in _ANY_READ_METHOD
            if receiver is None:
                continue
            if isinstance(receiver, Identifier):
                if reads:
                    reading.add(id(receiver))
            elif not reads:
                objects = True
        return {self._safe_name(name) for name in only_read - used}, objects

    def _requested_changes(self, piece: _Piece) -> set[str]:
        """The names that ``piece`` can change, itself or through a function."""
        members, stores = self._requested_members, self._requested_stores
        listed = {name for name in piece.names
                  if name in members and _PLAIN.fullmatch(members[name]) is None}
        _functions, names, writes = self._requested_calls(piece.names)
        changed = {name for name in piece.writes if name in members and name not in stores}
        if piece.stmt is not None:
            only_read, objects = self._requested_uses(piece.stmt)
            changed -= listed
            changed |= {name for name in listed - only_read if objects or name not in stores}
        elif piece.block == _VALUES_ONCE:
            # The first value of a ``var`` can be a list that has a name already.
            for name in piece.writes & self._requested_declarations.keys():
                only_read, _objects = self._requested_uses(self._requested_declarations[name])
                changed |= listed - only_read - stores
        changed |= {name for name in writes if name in members}
        changed |= {name for name in names
                    if name in members and _PLAIN.fullmatch(members[name]) is None}
        # Each place that draws a number has a sequence of its own.
        changed.discard(self._requested_streams)
        return changed | piece.locals

    @cached_property
    def _requested_writers(self) -> dict[str, list[_Piece]]:
        """The pieces of the chart's calculation that can change each name."""
        writers: dict[str, list[_Piece]] = {}
        for piece in self._chart_pieces:
            if self._budget is not None:
                self._budget.check(getattr(piece.stmt, "loc", None), Phase.CODEGEN)
            for name in self._requested_changes(piece):
                writers.setdefault(name, []).append(piece)
        return writers

    def _requested_choice(self, lines: list[_Piece]) -> tuple[list[_Piece], set, set]:
        """The pieces that lead to ``lines``, every name in the text of them
        all and of the functions they call, and those functions. A statement
        below the lines isn't among the pieces, nor is a line of another
        request."""
        first = lines[0].place
        writers = self._requested_writers
        kinds, of_kind = self._requested_kinds
        taken: dict[int, _Piece] = {}
        named: set[str] = set()
        functions: set[str] = set()
        reads_drawings = False
        pending = list(lines)
        while pending:
            piece = pending.pop()
            called, behind, _writes = self._requested_calls(piece.names)
            functions |= called
            fresh = [*piece.names, *behind]
            while fresh:
                name = fresh.pop()
                if name in named:
                    continue
                named.add(name)
                if not reads_drawings and _DRAWING_READS.fullmatch(name):
                    reads_drawings = True
                    fresh += named & _DRAWING_STORES
                    named -= _DRAWING_STORES
                if name in _DRAWING_STORES and not reads_drawings:
                    continue
                for kind in kinds.get(name, ()):
                    fresh += of_kind[kind]
                for writer in writers.get(name, ()):
                    if writer.place in taken or writer.stmt is not None and (
                            writer.place > first or writer.requested):
                        continue
                    taken[writer.place] = writer
                    pending.append(writer)
        return [taken[place] for place in sorted(taken)], named, functions

    # ------------------------------------------------------------------
    # The value of another request
    # ------------------------------------------------------------------

    def _requests_of(self, item: dict) -> list[dict]:
        """The requests that lead to the value of ``item``. Lines of its own are
        whole statements: the condition around a write is a part of them, and so
        is what a call puts into a list."""
        payload = item["expr_node"]
        if item.get("own_lines") is None:
            return self._requests_in((payload,))
        found = self._requests_behind.get(id(payload))
        if found is None:
            if self._budget is not None:
                self._budget.check(item["own_lines"].loc, Phase.CODEGEN)
            roots, place = [payload], self._request_places.get(id(payload))
            if place is not None:
                above = self._security_tf_inventory().index.ways().lines_above(place, roots)
                roots += [self.ctx.ast.body[index] for index in sorted(above)]
            found = self._requests_behind[id(payload)] = self._requests_in(roots)
        return found

    @cached_property
    def _asked_by_lines(self) -> dict[int, list[int]]:
        """For each request, those whose own lines read its value, by their ids."""
        asked: dict[int, list[int]] = {}
        for outer in self._security_calls:
            if outer.get("own_lines") is not None:
                for request in self._requests_of(outer):
                    asked.setdefault(request["sec_id"], []).append(outer["sec_id"])
        return asked

    def _asked_inside(self, node: FuncCall, item: dict, value: str) -> str:
        """``value``, which reads the request ``node`` from the chart, in a text
        that the lines of other requests run as well. They ask it where they
        run: what it gives there belongs to the requested bar."""
        copies: dict[int, list[str]] = {}
        for outer in self._asked_by_lines.get(item["sec_id"], ()):
            inside = self._security_inner_request(outer, node)
            self._result_fits[outer, item["sec_id"]] = (
                inside is not None or self._chart_result_fits(self._security_calls[outer], node))
            if inside is not None:
                copies.setdefault(inside["sec_id"], []).append(f"_pf_in_request_({outer})")
        for sec_id, places in copies.items():
            inside = self._security_calls[sec_id]
            asked = self._security_by_candles(node, inside, self._runtime_security_call(
                inside, node, self._visit_expr,
                lambda name, part: self._request_text(inside, name, part), nested=True),
                self._visit_expr)
            if inside is not item and item.get("is_lower_tf_array"):
                asked = self._own_arrays(asked)
            if asked != value:
                value = f"({' || '.join(places)} ? {asked} : {value})"
            self._lines_ask = True
        return value

    def _chart_result_fits(self, outer: dict, node: FuncCall) -> bool:
        """Whether what the request ``node`` gives the chart is what it gives on
        the bars of ``outer``, where it can't be asked: they are the chart's
        own, or a feed of another symbol gives the same to both."""
        item = self._security_call_for_request(node)
        if outer.get("runtime_context") or item.get("heikinashi"):
            return False
        if self._runtime_security_call_for_request(node) is None:
            return not self._security_asks_chart_timeframe(item)
        return (self._security_asks_chart_timeframe(outer)
                and not (outer.get("foreign") or outer.get("heikinashi")))

    def _results_fit(self, item: dict, named) -> bool:
        """Whether each value of another request that a text with ``named`` reads
        is right for the lines of ``item`` (``_asked_inside``). A series that
        the run was given counts the chart's bars."""
        for name in named:
            result = _RESULTS.match(name)
            if result is None:
                continue
            if name.startswith("_pf_rec_"):
                return False
            if result[1] is not None:
                payload = self._security_calls[int(result[1])]["expr_node"]
                request = self._security_by_payload[id(payload)]
                if not self._result_fits.get((item["sec_id"], request["sec_id"])):
                    return False
        return True

    # ------------------------------------------------------------------
    # The calculation of one request
    # ------------------------------------------------------------------

    def _requested_types(self, item: dict) -> list[str]:
        """The C++ types that the parts of a request's value are held as."""
        sec_id, payload = item["sec_id"], item["expr_node"]
        if item.get("is_lower_tf_array"):
            if item.get("tuple_element_types"):
                return self._lower_tf_tuple_cpp_types(item["tuple_element_types"])
            return [self._lower_tf_storage_cpp_type(payload, item["result_type"])]
        if isinstance(payload, TupleLiteral):
            return [self._request_part_cpp_types[sec_id, index]
                    for index in range(len(payload.elements))]
        return ["std::string" if item.get("string_result") else "double"]

    def _requested_run(self, item: dict) -> _Run | None:
        """How the lines of ``item`` run on the requested bars. None where
        they can't: they read a value that only the chart's bars have
        (``_results_fit``), or what they give can't be held, or holds an
        object, which the chart can't look into: it stands in the request's own
        store."""
        payload = item["expr_node"]
        parts = payload.elements if isinstance(payload, TupleLiteral) else [payload]
        types = self._requested_types(item)
        members = self._requested_members
        lines: dict[int, _Piece] = {}
        values = []
        if len(parts) != len(types):
            return None
        for part, cpp_type in zip(parts, types):
            if not isinstance(part, Identifier):
                value = self._visit_expr(part)
            else:
                line = self._requested_line_of.get(part.name)
                value = self._safe_name(part.name)
                held = members.get(value)
                if line is None or held is None:
                    return None
                lines[line.place] = line
                if held.startswith("Series<"):
                    value, held = f"{value}[0]", held[len("Series<"):-1]
                if held != cpp_type and not (held in _NUMBERS and cpp_type in _NUMBERS):
                    return None
            values.append(f"_pf_requested_value_<{cpp_type}>({value})")
        if not lines:
            return None
        own = [lines[place] for place in sorted(lines)]
        pieces, named, functions = self._requested_choice(own)
        plan = self._retained_alias_plan
        if (not self._results_fit(item, named)
                or not named.isdisjoint(getattr(self, "_array_journal_members", {}))
                or not named.isdisjoint((*plan.sources.values(), *plan.copies.values()))
                or any("::pfudt::" in cpp_type for cpp_type in types)):
            return None
        objects = not named.isdisjoint(self._requested_stores)
        if objects:
            # An object can lead to one of any other type.
            named |= self._requested_stores
        self._requested_retimed |= functions
        return _Run(
            before=[piece for piece in pieces if piece.place < own[0].place], lines=own,
            after=[piece for piece in pieces if piece.place > own[0].place],
            members=[name for name in members if name in named], objects=objects,
            types=types, values=values,
            silent=[name for name in named if _LOGS.fullmatch(name)
                    or _ORDERS.fullmatch(name) and name in HOST_MEMBER_NAMES])

    def _in_requested_timeframe(self, text: str) -> str:
        return self._runtime_security_cpp(text, {"script_tf_": "_pf_timeframe_()"})

    def _emit_requested_run(self, item: dict, lines: list[str]) -> None:
        """``_eval_security_N`` of a request that has lines of its own, and the
        function that holds them."""
        sec_id = item["sec_id"]
        self._security_require_value(item["own_lines"])
        self._security_eval_info[sec_id]["chart_fallback"] = False
        if self._budget is not None:
            self._budget.check(item["own_lines"].loc, Phase.CODEGEN)
        lines.extend(self._security_evaluator_opening(sec_id))
        run = self._requested_run(item)
        if run is None:
            # Another translation follows, in which the request keeps its payload.
            self._requests_without_run.add(item["request"])
            lines.extend(("    }", ""))
            return
        self._requested_runs[sec_id] = run
        contexts = 1 + _REQUEST_CONTEXTS * bool(item.get("runtime_context"))
        self._requested_copies.update(dict.fromkeys(run.members, 2 * contexts))
        now, kept, at, result = (
            f"_pf_requested_{part}_{sec_id}_" for part in ("now", "kept", "at", "result"))
        count = f"++{at}._pf_index;"
        if self._security_foreign(sec_id):
            lines.append("        _PFForeignEmaSeeding _pf_ema_seeding;")
            count = (f"{at}._pf_index = foreign_context_ != nullptr "
                     f"? pineforge::source::PineStrategyHost::pine_bar_index() : {at}._pf_index + 1;")
        lines.extend((
            f"        const bool _pf_finished = {self._security_history_complete(sec_id)};",
            f"        const bool _pf_new = security_series_slot_is_new({sec_id}) || !{result};",
            "        if (_pf_new) {",
            f"            {count}",
            f"            {at}._pf_timeframe = {self._security_timeframe_expr(sec_id)};",
            "        }",
        ))
        if self._lines_ask:
            lines.extend((
                f"        {at}._pf_request = {sec_id};",
                f"        {at}._pf_outside = current_bar_;",
                f"        {at}._pf_outside_index = bar_index_;",
            ))
        if self._script_has_input_source():
            fields = ", ".join(
                f"static_cast<double>({SECURITY_BAR_FIELD_EXPRS[name]})" for name in _SOURCE_FIELDS)
            lines.extend((
                f"        const double _pf_fields[] = {{{fields}}};",
                f"        for (std::size_t _pf_i = 0; _pf_i < {at}._pf_sources.size(); ++_pf_i) {{",
                f"            if (_pf_new) {at}._pf_sources[_pf_i].push(_pf_fields[_pf_i]);",
                f"            else {at}._pf_sources[_pf_i].update(_pf_fields[_pf_i]);",
                "        }",
            ))
        # What puts an object back goes to the store it was taken from, so both
        # happen while the request's own stand in the place of the chart's.
        lines.extend((
            f"        if (_pf_new || {kept}) {{",
            f"            _PFRequestedRun<_PFRequestedState_{sec_id}> _pf_run(*this, *{now}, {at}, bar);",
            "            if (_pf_new) {",
            *(object_lines(f"                {requested_collector(sec_id)}();")
              if run.objects else ()),
            f"                if (!_pf_finished) {kept}.emplace(*this);",
            "            } else {",
            f"                {kept}->_pf_put_back(*this);",
            "            }",
            f"            {result} = _pf_requested_lines_{sec_id}_();",
            "        }",
            f"        if (_pf_finished) {kept}.reset();",
            *self._requested_publication(item, len(run.types), result),
            "    }",
            "",
        ))
        parts = f"std::tuple<{', '.join(run.types)}>"
        lines.append(f"    {parts} _pf_requested_lines_{sec_id}_() {{")
        if self._arrays_have_names:
            # Names that share an array here part when the requested bar ends.
            lines.append(f"        {self._array_bar_cpp} _pf_array_bar;")
        lines.extend(map(self._in_requested_timeframe, _text_of(run.before)))
        lines.extend(map(self._in_requested_timeframe, _text_of(run.lines)))
        lines.append(f"        {parts} _pf_requested_values{{{', '.join(run.values)}}};")
        lines.extend(map(self._in_requested_timeframe, _text_of(run.after)))
        lines.extend(("        return _pf_requested_values;", "    }", ""))

    def _requested_publication(self, item: dict, size: int, result: str) -> list[str]:
        """The lines that hand the value of the requested bar to the chart."""
        sec_id, payload = item["sec_id"], item["expr_node"]
        values = [f"std::get<{index}>(*{result})" for index in range(size)]
        if not item.get("is_lower_tf_array"):
            if isinstance(payload, TupleLiteral):
                return [f"        _req_sec_{sec_id}_{index} = "
                        f"{self._request_part_given(sec_id, index, value)};"
                        for index, value in enumerate(values)]
            return [f"        _req_sec_{sec_id} = {values[0]};"]
        target = f"_req_sec_lower_tf_{sec_id}"
        targets = ([f"std::get<{index}>({target})" for index in range(size)]
                   if item.get("tuple_element_types") else [target])
        # Only the bars that belong to this interval of the chart are kept.
        lines = [f"        if (security_lower_tf_sub_bar_index({sec_id}) == 0) "
                 f"{{ {self._lower_tf_clear_cpp(item)} }}"]
        lines += [f"        {target}.push_back({list_room(f'{target}.size()')}{value});"
                  for target, value in zip(targets, values)]
        if self._security_foreign(sec_id):
            return ["        if (is_complete) {", *("    " + line for line in lines), "        }"]
        return lines

    # ------------------------------------------------------------------
    # Which requests need lines of their own
    # ------------------------------------------------------------------

    def _settle_requested_runs(self, lines: list[str], written: list[tuple]) -> None:
        """Once every evaluator is written: say which requests can't have the
        lines they were given, and which still need some. ``written`` holds
        each request that a call reaches, with the text of its evaluator, and
        whether writing it left a warning."""
        if self._requests_without_run:
            raise NoRequestedRun(self._requests_without_run)
        self.requests_to_run = {
            item["request"] for item, text, warned in written
            if item.get("request") and item.get("own_lines") is None
            and (warned or self._needs_requested_lines(item, text))}
        for name in sorted(self._requested_retimed):
            for function in self._requested_functions[name]:
                if "script_tf_" in function.names:
                    span = slice(function.first, function.last + 1)
                    lines[span] = [self._in_requested_timeframe(text) for text in lines[span]]

    def _settle_unread_names(self, cpp: str) -> None:
        """Refuse the names that a request can't read, where ``cpp`` holds what
        stands for them (``_security_unread_name``): what an evaluator tried
        and gave up is not in it. The refusal says which requests need lines
        of their own, so that no other one gets any."""
        if not self._unread_names:
            return
        held = set(_NAMES.findall(cpp_code_only(cpp)))
        unread = [entry for entry in self._unread_names.values() if entry[0] in held]
        if not unread:
            return
        # The copies of a function read one name in one place.
        refusals: dict[tuple[int, int], Diagnostic] = {}
        for _name, refusal, _request, _parameter in unread:
            refusals.setdefault((refusal.location.line, refusal.location.col), refusal)
        error = CompileError([refusals[place] for place in sorted(refusals)])
        error.requests_to_run = self.requests_to_run.union(
            request["request"] for _name, _refusal, request, _parameter in unread
            if request.get("request"))
        error.unread_in_payload = any(parameter for *_rest, parameter in unread)
        error.request_place = request_place(unread[0][2].get("loc"))
        raise error

    def settle_chart_turns(self) -> None:
        """Refuse the script where a request changes a list or an object that
        the chart keeps, and no line of the chart does the same (``turnless``).
        Where each bar makes it anew, the script runs as it always did, with a
        warning. Only the translation that stands is asked: one before it can
        still leave out a line that the next one writes."""
        refusals = []
        for request, name, each_bar in self.turnless:
            at, values = expr_start(request), {"request_name": _request_name(request), "name": name}
            if each_bar:
                self._codegen_warning(at, *render_diagnostic("PF-W3018", values))
            else:
                refusals.append(self._codegen_error_diagnostic(
                    at, *render_diagnostic("PF-E3126", values)))
        if refusals:
            error = CompileError(refusals)
            # Nor would a translation without the request do.
            error.limit = True
            raise error

    def _needs_requested_lines(self, item: dict, text: list[str]) -> bool:
        """Whether the evaluator of ``item`` works something out from the
        chart's bar, reads what the chart changes from bar to bar or what
        another request gave it, repeats a statement that stands below the call,
        leaves one out, or misses bars in a past; or whether the chart works
        out what ``item`` asks for as well."""
        if id(item["expr_node"]) in self._payloads_with_a_turn:
            return True
        code = cpp_code_only("\n".join(text))
        names, _writes = _read(code)
        _functions, behind, writes = self._requested_calls(names)
        if (not _BAR_NAMES.isdisjoint(names) or not _BAR_NAMES.isdisjoint(behind)
                or not behind.isdisjoint(("pine_bar_index", "get_input_source"))
                or self._reads_a_result(item, names | behind)):
            return True
        # An object that an evaluator makes changes none of the chart's, and what
        # a request gives is its own.
        own = self._requested_members.keys() - self._requested_stores
        if not writes.isdisjoint(own):
            return True
        for name in ((names - _declared(code)) | behind) & own:
            if any(self._requested_varies(piece, name)
                   for piece in self._requested_writers.get(name, ())):
                return True
        return (self._security_eval_info[item["sec_id"]].get("misses_a_line", False)
                or self._repeats_a_later_line(item) or self._misses_bars_in_a_past(item))

    def _reads_a_result(self, item: dict, names) -> bool:
        """Whether a text with ``names`` takes from the chart what another
        request gave it, where ``item`` can ask that one on its own bars."""
        if not item.get("own_inner_requests"):
            return False
        read = [self._security_calls[int(result[1])] for name in names
                if (result := _RESULTS.match(name)) and result[1] is not None]
        return any(
            request["expr_node"] is not item["expr_node"]
            and not (request.get("foreign") or request.get("heikinashi")
                     or request.get("kept_on_chart")) for request in read)

    def _misses_bars_in_a_past(self, item: dict) -> bool:
        """Whether a requested bar can leave out an expression or a call with
        a history mark. The evaluator keeps such a value only where it reads
        it, but the value belongs to the block its statement stands in
        (``marked_calls.py``). A variable's own line runs on every bar, but a
        variable that holds one constant is an expression too."""
        if any(
                request == item["sec_id"] and kept.get("may_skip") and not kept.get("bar_word")
                and not isinstance(kept["object"], Identifier)
                for (request, _node), kept in self._security_expr_hist_by_node.items()):
            return True
        constants = self._constants_read_in_blocks
        info = self._security_eval_info[item["sec_id"]]
        return bool(constants) and any(
            id(node) in constants for node in self._security_nodes_behind(
                item["expr_node"], info.get("mutable_globals"), info.get("lines_above") or {}))

    def _requested_varies(self, piece: _Piece, name: str) -> bool:
        """Whether ``piece`` can give ``name`` another value than the first
        bar of any timeframe would."""
        if piece.block in (_INPUTS_ONCE, _INDICATORS_ONCE):
            return False
        declared = self._requested_declarations.get(name)
        if declared is None or piece.stmt is not None and piece.stmt is not declared:
            return True
        return not self._requested_is_fixed(declared.value)

    @cached_property
    def _requested_declarations(self) -> dict[str, VarDecl]:
        """The script's own variables by their C++ names."""
        return {self._safe_name(stmt.name): stmt for stmt in self.ctx.ast.body
                if isinstance(stmt, VarDecl) and stmt.name}

    def _requested_is_fixed(self, value) -> bool:
        """Whether ``value`` stands before the first bar. So does a new
        collection of such values."""
        if (isinstance(value, FuncCall) and isinstance(value.callee, MemberAccess)
                and ValueBindings.namespace_name(value.callee.object) in _READ_METHODS
                and (value.callee.member.startswith("new") or value.callee.member == "from")):
            return all(map(self._requested_is_fixed, (*value.args, *value.kwargs.values())))
        return self._fixed_values.is_fixed(value, {})

    @cached_property
    def _payloads_with_a_turn(self) -> frozenset[int]:
        """The ids of the expressions that the chart works out for a request."""
        return frozenset(id(_request_payload(request)) for _function, _stmt, request
                         in requests_with_a_turn(self._security_tf_inventory().index))

    @cached_property
    def _request_places(self) -> dict[int, int | None]:
        return request_places(self.ctx.ast, self.ctx.method_call_bindings)

    def _repeats_a_later_line(self, item: dict) -> bool:
        """Whether the evaluator repeats a write that stands below the call of
        ``item``: a request sees only the lines above its call."""
        info = self._security_eval_info[item["sec_id"]]
        names = info.get("mutable_globals") or ()
        call = self._request_places.get(id(item["expr_node"])) if names else None
        if call is None:
            return False
        places = {id(stmt): index for index, stmt in enumerate(self.ctx.ast.body)}
        above = info.get("lines_above") or {}
        return any(places.get(id(stmt), call) > call for name in names
                   for stmt in self._security_mutable_source_stmts(name, above))

    # ------------------------------------------------------------------
    # The members of the class that the calculations need
    # ------------------------------------------------------------------

    def _emit_requested_run_members(self, lines: list[str], declarations: list[str],
                                    prepare_at: int) -> None:
        """Add the members to ``declarations``, and their first values to the
        end of the function that prepares a run, which begins ahead of
        ``prepare_at`` in ``lines``."""
        if not self._requested_runs:
            return
        sources = self._script_has_input_source()
        declarations.extend(_bar_struct(sources, self._lines_ask))
        declarations.extend(_WHILE_A_REQUEST_RUNS)
        if sources:
            declarations.extend(_SOURCES)
        if self._lines_ask:
            declarations.extend(_WHERE_LINES_ASK)
        for name in sorted({name for run in self._requested_runs.values() for name in run.silent}):
            owner = "pineforge" if _LOGS.fullmatch(name) else "pineforge::source::PineStrategyHost"
            declarations.extend((
                "    template <typename... _PFArguments>",
                f"    void {name}(_PFArguments&&... _pf_arguments) {{",
                "        if (_pf_requested_bar_ == nullptr)",
                f"            {owner}::{name}(std::forward<_PFArguments>(_pf_arguments)...);",
                "    }",
            ))
        first = ["        _pf_requested_bar_ = nullptr;"]
        for sec_id, run in self._requested_runs.items():
            self._emit_requested_copies(sec_id, run, declarations)
            first += [
                f"        _pf_requested_now_{sec_id}_.emplace(*this);",
                f"        _pf_requested_kept_{sec_id}_.reset();",
                f"        _pf_requested_at_{sec_id}_ = _PFRequestedBar();",
                f"        _pf_requested_result_{sec_id}_.reset();",
            ]
        # Ahead of the values that the chart works out for all its bars at once.
        end = next(index for index in range(prepare_at, len(lines)) if lines[index].startswith(
            ("        if (allow_precalculation)", "        (void)bars;")))
        lines[end:end] = first

    def _emit_requested_copies(self, sec_id: int, run: _Run, lines: list[str]) -> None:
        """The types and the members that hold a request's copies: as its last
        bar left them, and as the bar before an open one did."""
        members = list(enumerate(run.members))
        state, kept = f"_PFRequestedState_{sec_id}", f"_PFRequestedKept_{sec_id}"
        observed = "".join(f", _pf_value_{index}" for index, _name in members)
        values = {index: f"_pf_script.{name}" for index, name in members}
        copies = {index: f"_pf_other._pf_value_{index}" for index in values}
        if run.objects:
            # A request begins without objects: its stores are new ones.
            undo = run.members.index(self._udt_undo_coordinator_member_name)
            for index, name in members:
                if name in self._requested_stores:
                    values[index] = copies[index] = f"&_pf_value_{undo}"
            del values[undo], copies[undo]

        def first(values: dict[int, str]) -> str:
            return ", ".join(f"_pf_value_{index}({value})" for index, value in values.items())

        lines.append(f"    struct {state} {{")
        lines.extend(f"        decltype(GeneratedStrategy::{name}) _pf_value_{index};"
                     for index, name in members)
        lines.append(
            f"        explicit {state}(const GeneratedStrategy& _pf_script)"
            + (f" : {first(values)} {{}}" if values else " { (void)_pf_script; }"))
        if run.objects:
            lines.append(f"        {state}(const {state}& _pf_other) : {first(copies)} {{}}")
        lines.extend((
            "        void _pf_exchange(GeneratedStrategy& _pf_script) {",
            "            using std::swap;",
            *(f"            swap(_pf_value_{index}, _pf_script.{name});" for index, name in members),
            "            (void)_pf_script;",
            "        }",
            "        void observe_owned_storage(pineforge::OwnedStorage& _pf_out) const noexcept {",
            f"            pineforge::observe_owned_members(_pf_out{observed});",
            "        }",
            "    };",
        ))
        # A second calculation of a bar goes on with the next random number, and
        # with what the first one left in a ``varip``.
        going_on = {self._requested_streams, *self._varip_state_member_names()}
        members = [(index, name) for index, name in members if name not in going_on]
        observed = "".join(f", _pf_value_{index}" for index, _name in members)
        traits = None
        if (self._array_ids or self._uses_map or self._uses_matrix or self._udt_defs
                or self._uses_array_slice_views or self._retained_alias_plan
                or self._points_have_names):
            traits = self._checkpoint_traits_cpp_type()

        def of(name: str) -> str:
            return f"{traits}<decltype(GeneratedStrategy::{name})>"

        lines.append(f"    struct {kept} {{")
        lines.extend(
            f"        {f'typename {of(name)}::snapshot_type' if traits else f'decltype(GeneratedStrategy::{name})'}"
            f" _pf_value_{index};" for index, name in members)
        values = {index: f"{of(name)}::take(_pf_script.{name})" if traits else f"_pf_script.{name}"
                  for index, name in members}
        lines.extend((
            f"        explicit {kept}(GeneratedStrategy& _pf_script)"
            + (f" : {first(values)} {{}}" if values else " { (void)_pf_script; }"),
            "        void _pf_put_back(GeneratedStrategy& _pf_script) const {",
            *(f"            {of(name)}::restore(_pf_script.{name}, _pf_value_{index});"
              if traits else f"            _pf_script.{name} = _pf_value_{index};"
              for index, name in members),
            "            (void)_pf_script;",
            "        }",
            "        void observe_owned_storage(pineforge::OwnedStorage& _pf_out) const noexcept {",
            f"            pineforge::observe_owned_members(_pf_out{observed});",
            "        }",
            "    };",
            f"    std::optional<{state}> _pf_requested_now_{sec_id}_;",
            f"    std::optional<{kept}> _pf_requested_kept_{sec_id}_;",
            f"    _PFRequestedBar _pf_requested_at_{sec_id}_;",
            f"    std::optional<std::tuple<{', '.join(run.types)}>> _pf_requested_result_{sec_id}_;",
        ))
        if run.objects:
            lines.extend(object_lines(f"    void {requested_collector(sec_id)}();"))

    def _requested_run_member_names(self, sec_id: int) -> list[str]:
        """The members of a request's calculation, of which each context of a
        request whose timeframe only the run knows has its own."""
        if sec_id not in self._requested_runs:
            return []
        return [f"_pf_requested_{part}_{sec_id}_" for part in ("now", "kept", "at", "result")]


# What ``input.source`` can choose, in the order of ``_SOURCES`` below.
_SOURCE_FIELDS = ("open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4")


def _bar_struct(sources: bool, asks: bool) -> tuple[str, ...]:
    """What the class knows of a requested bar. ``sources``: the script lets the
    user choose a price; ``asks``: lines of a request read another request."""
    return (
        "    // The requested bar whose lines run now, null while the chart's do.",
        "    struct _PFRequestedBar {",
        "        int _pf_index;",
        "        std::string _pf_timeframe;",
        *(("        std::vector<Series<double>> _pf_sources;",) if sources else ()),
        *(("        int _pf_request = -1;",
           "        Bar _pf_outside{};  // the engine's own as the lines begin",
           "        int _pf_outside_index = 0;") if asks else ()),
        f"        _PFRequestedBar() : _pf_index(-1){', _pf_sources(9)' * sources} {{}}",
        "        void observe_owned_storage(pineforge::OwnedStorage& _pf_out) const noexcept {",
        f"            pineforge::observe_owned_members(_pf_out, _pf_timeframe{', _pf_sources' * sources});",
        "        }",
        "    };",
        "    const _PFRequestedBar* _pf_requested_bar_ = nullptr;",
    )


# Whether the lines of a request run, and what a request that they ask begins
# with: the engine takes from its own bar how far that one may read.
_WHERE_LINES_ASK = (
    "    bool _pf_in_request_(int _pf_request) const {",
    "        return _pf_requested_bar_ && _pf_requested_bar_->_pf_request == _pf_request;",
    "    }",
    "    struct _PFOutside {",
    "        GeneratedStrategy& _pf_script;",
    "        const _PFRequestedBar* const _pf_at;",
    "        const Bar _pf_bar;",
    "        const int _pf_index;",
    "        explicit _PFOutside(GeneratedStrategy& _pf_owner)",
    "            : _pf_script(_pf_owner), _pf_at(_pf_owner._pf_requested_bar_),",
    "              _pf_bar(_pf_owner.current_bar_), _pf_index(_pf_owner.bar_index_) {",
    "            if (_pf_at == nullptr) return;",
    "            _pf_script.current_bar_ = _pf_at->_pf_outside;",
    "            _pf_script.bar_index_ = _pf_at->_pf_outside_index;",
    "        }",
    "        ~_PFOutside() {",
    "            if (_pf_at == nullptr) return;",
    "            _pf_script.current_bar_ = _pf_bar;",
    "            _pf_script.bar_index_ = _pf_index;",
    "        }",
    "        _PFOutside(const _PFOutside&) = delete;",
    "        _PFOutside& operator=(const _PFOutside&) = delete;",
    "    };",
)

# What the text of the chart asks about its bar, answered for the requested one.
_WHILE_A_REQUEST_RUNS = (
    "    int pine_bar_index() const {",
    "        return _pf_requested_bar_ ? _pf_requested_bar_->_pf_index",
    "                                  : pineforge::source::PineStrategyHost::pine_bar_index();",
    "    }",
    "    bool history_advances_new_bar() const noexcept {",
    "        return _pf_requested_bar_",
    "            || pineforge::source::PineStrategyHost::history_advances_new_bar();",
    "    }",
    "    const std::string& _pf_timeframe_() const {",
    "        return _pf_requested_bar_ ? _pf_requested_bar_->_pf_timeframe : script_tf_;",
    "    }",
    "    // A number that is na stays na in the type a request's value is held as.",
    "    template <typename _PFTo, typename _PFFrom>",
    "    static _PFTo _pf_requested_value_(const _PFFrom& _pf_v) {",
    "        if constexpr (std::is_arithmetic_v<_PFFrom> && !std::is_same_v<_PFFrom, bool>",
    "                      && !std::is_same_v<_PFFrom, _PFTo>)",
    "            return is_na(_pf_v) ? na<_PFTo>() : static_cast<_PFTo>(_pf_v);",
    "        else",
    "            return static_cast<_PFTo>(_pf_v);",
    "    }",
    "    // While it lives, a request's copies and its bar stand for the chart's.",
    "    template <typename _PFState>",
    "    struct _PFRequestedRun {",
    "        GeneratedStrategy& _pf_script;",
    "        _PFState& _pf_state;",
    "        const _PFRequestedBar* const _pf_outer;",
    "        const Bar _pf_chart_bar;",
    "        const int _pf_chart_index;",
    "        _PFRequestedRun(GeneratedStrategy& _pf_owner, _PFState& _pf_now,",
    "                        const _PFRequestedBar& _pf_at, const Bar& _pf_bar)",
    "            : _pf_script(_pf_owner), _pf_state(_pf_now),",
    "              _pf_outer(_pf_owner._pf_requested_bar_),",
    "              _pf_chart_bar(_pf_owner.current_bar_), _pf_chart_index(_pf_owner.bar_index_) {",
    "            _pf_state._pf_exchange(_pf_script);",
    "            _pf_script.current_bar_ = _pf_bar;",
    "            _pf_script.bar_index_ = _pf_at._pf_index;",
    "            _pf_script._pf_requested_bar_ = &_pf_at;",
    "        }",
    "        ~_PFRequestedRun() {",
    "            _pf_script._pf_requested_bar_ = _pf_outer;",
    "            _pf_script.bar_index_ = _pf_chart_index;",
    "            _pf_script.current_bar_ = _pf_chart_bar;",
    "            _pf_state._pf_exchange(_pf_script);",
    "        }",
    "        _PFRequestedRun(const _PFRequestedRun&) = delete;",
    "        _PFRequestedRun& operator=(const _PFRequestedRun&) = delete;",
    "    };",
)

# A source that the script lets the user choose has the requested bars' history.
_SOURCES = (
    "    const Series<double>& get_input_source(const std::string& _pf_key,",
    "                                           const Series<double>& _pf_default) const {",
    "        const Series<double>& _pf_chosen =",
    "            pineforge::source::PineStrategyHost::get_input_source(_pf_key, _pf_default);",
    "        const Series<double>* const _pf_fields[] = {",
    "            &_src_open_, &_src_high_, &_src_low_, &_src_close_, &_src_volume_,",
    "            &_src_hl2_, &_src_hlc3_, &_src_ohlc4_, &_src_hlcc4_};",
    "        for (std::size_t _pf_i = 0; _pf_requested_bar_ && _pf_i < 9; ++_pf_i)",
    "            if (_pf_fields[_pf_i] == &_pf_chosen) return _pf_requested_bar_->_pf_sources[_pf_i];",
    "        return _pf_chosen;",
    "    }",
)
