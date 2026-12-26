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
lines ask that request where they run, on the bars of theirs (``_asked_inside``),
and a recorded series by the close of their bar (``_recorded_value_expr``).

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
    Assignment, ForInStmt, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef, Subscript,
    TupleAssign, TupleLiteral, TypeDecl, VarDecl,
)
from ..diagnostic_codes import render_diagnostic
from ..errors import CompileError, Diagnostic, Phase
from ..external_requests import request_place
from ..limits import iter_ast_nodes
from ..pine_spelling import _matching_paren, expr_start, member_path, name_span
from ..request_objects import LISTS_OBJECTS_ANNOTATION, ListsCanBeNa, field_left
from ..requested_lines import authored_payload, request_places, requests_for_lines
from ..security_contexts import (
    OBJECT_PARTS_ANNOTATION, REQUESTED_LINE_ANNOTATION, _request_name, _request_payload, _walk,
    mark_of_steps, request_key, step_of,
)
from ..written_types import element_type
from .drawing import DRAWING_COLLECTED
from .graph_journal import (
    MAP_DELTA, MAP_FULL, MAP_READ, MATRIX_DELTA, MATRIX_EAGER, MATRIX_FULL, MATRIX_MIXED,
    MATRIX_READ,
)
from .helpers import cpp_code_only
from .host_members import HOST_MEMBER_NAMES
from .marked_calls import _led_to
from .memory_sites import _REQUEST_CONTEXTS
from .object_memory import _OBJECT, _member_types, object_lines, requested_collector
from .run_stops import list_room
from .saved_state import saved_line
from .tables import (
    ARRAY_JOURNAL_DELTA_METHODS, ARRAY_JOURNAL_FULL_METHODS, ARRAY_JOURNAL_READ_METHODS,
    DRAWING_ARENA, SECURITY_BAR_FIELD_EXPRS, TIMEZONE_LAMBDA_BODIES,
)
from .value_types import requested_value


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
    r"|_pf_sec_(?:missing|missed|rated?|currency)_")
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
# A calculation that is taken back finds its way in them by marks, not by a copy.
_PUT_BACK_BY_MARKS = re.compile(_SHARED.pattern + r"|\b_PFPoints\b")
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
        # What the requests change without the chart, and what they read without the
        # lines above it (``PayloadNames.turnless``, ``PayloadNames.unseen``).
        self.turnless: list[tuple] = []
        self.unseen: list[tuple] = []
        # By place and name: the requests that read a variable as the chart has it, where
        # TradingView gives another value (``_security_check_chart_variables``).
        self.left_on_chart: dict[tuple, tuple[dict, str]] = {}
        # By request and name: what the evaluator holds in the place of a name
        # that it can't read, the refusal, the request, and whether the name is
        # a parameter (``_security_unread_name``). By place and name: the same
        # for a call that was copied without its state (``_copy_without_state``).
        self._unread_names: dict[tuple[int | tuple, str], tuple[str, Diagnostic, dict, bool]] = {}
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
            names = (stmt.names if isinstance(stmt, TupleAssign)
                     else [stmt.name] if isinstance(stmt, VarDecl) else [])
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
        ask a request (``_runtime_request_N``) are written after them. A function
        ends where its braces close: the lines of a closure in it, such as one that
        gives the value of an ``if``, can begin like its last line."""
        functions: dict[str, list[_Function]] = {}
        opened = next(index for index, text in enumerate(lines)
                      if text.startswith("class GeneratedStrategy"))
        name, first, code, depth = None, 0, [], 0
        for index in range(opened, len(lines)):
            for line in lines[index].split("\n"):
                if name is None:
                    name, first, code, depth = _function_name(line), index, [], 0
                    if name is None:
                        continue
                code.append(cpp_code_only(line))
                depth += code[-1].count("{") - code[-1].count("}")
                if depth <= 0:
                    functions.setdefault(name, []).append(
                        _Function(first, index, *_read("\n".join(code))))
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
    def _requested_sharers(self) -> frozenset:
        """What lets an object and its copy hold one list until the bar of the copy
        ends (``retained_alias``). Each bar begins with nothing in them."""
        return frozenset(self._retained_alias_plan.copies.values())

    @cached_property
    def _requested_kinds(self) -> dict[str, set[str]]:
        """The kinds of collections that several names can hold, for each member
        that holds one, or an object, which can lead to one in a field."""
        fields = getattr(self, "_udt_record_fields", {})
        # The list of an object that the script copies can have other names, too.
        copied = f"{self._retained_alias_plan.cpp_name}<"
        inside = set(_SHARED.findall(" ".join(
            cpp.replace(copied, "_PFArrayField<")
            for name in self._udt_defs for _field, cpp in fields.get(name, ()))))
        apart = self._requested_stores | self._requested_sharers
        types = {name: cpp for name, cpp in self._requested_members.items() if name not in apart}
        kinds = {name: set(_SHARED.findall(cpp)) | (inside if _OBJECT in cpp else set())
                 for name, cpp in types.items()}
        if "_PFArrayField" in inside.union(*kinds.values()):
            # Such a field can be a list that a variable holds.
            for name, held in kinds.items():
                if "std::vector<" in types[name]:
                    held.add("_PFArrayField")
        return {name: held for name, held in kinds.items() if held}

    @cached_property
    def _requested_ties(self) -> dict[str, set[str]]:
        """For each of ``_requested_kinds`` the members that can hold the same
        collection, or an object that leads to it: a statement names both,
        itself or in a function that it calls, or each of them together with a
        third one. A statement that only reads a collection of plain values
        gives it to no other name, and what a request gives the chart is a
        copy. An object is always reached through a member that holds one, so
        the stores of the objects tie nothing."""
        kinds, members = self._requested_kinds, self._requested_members
        ties: dict[str, set[str]] = {}
        for piece in self._chart_pieces if kinds else ():
            if self._budget is not None:
                self._budget.check(getattr(piece.stmt, "loc", None), Phase.CODEGEN)
            names = piece.names
            if piece.stmt is not None:
                names -= {name for name in self._requested_uses(piece.stmt)[0]
                          if _OBJECT not in members.get(name, "")}
            together = {name for name in names | self._requested_calls(piece.names)[1]
                        if name in kinds}
            together = together.union(*(ties.get(name, ()) for name in together))
            ties.update(dict.fromkeys(together, together))
        return ties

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
        if piece.stmt is not None or piece.block is not None:
            # No copy depends on another one: only the end of the bar parts their lists.
            changed -= self._requested_sharers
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

    def _requested_choice(
            self, lines: list[_Piece], request: tuple) -> tuple[list[_Piece], set, set]:
        """The pieces that lead to ``lines``, every name in the text of them
        all and of the functions they call, and those functions. A statement
        below the lines isn't among the pieces, nor is a line of another
        request than ``request``."""
        first = lines[0].place
        writers = self._requested_writers
        kinds, ties = self._requested_kinds, self._requested_ties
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
                fresh += [other for other in ties.get(name, ())
                          if not kinds[name].isdisjoint(kinds[other])]
                for writer in writers.get(name, ()):
                    if writer.place in taken or writer.stmt is not None and (
                            writer.place > first
                            or writer.requested and step_of(writer.stmt) != request):
                        continue
                    taken[writer.place] = writer
                    pending.append(writer)
        return [taken[place] for place in sorted(taken)], named, functions

    # ------------------------------------------------------------------
    # The value of another request
    # ------------------------------------------------------------------

    def _requests_of(self, item: dict) -> list[dict]:
        """The requests that lead to the value of ``item``, and those that its own
        lines make besides (``_object_lines``)."""
        payload = item["expr_node"]
        if item.get("own_lines") is None:
            return self._requests_in((payload,))
        found = self._requests_behind.get(id(payload))
        if found is None:
            if self._budget is not None:
                self._budget.check(item["own_lines"].loc, Phase.CODEGEN)
            roots = self._own_roots(item)
            found = self._requests_behind[id(payload)] = self._requests_in(
                [*roots, *self._object_lines(item, roots)])
        return found

    @staticmethod
    def _own_mark(item: dict) -> tuple:
        """The mark of the lines that ``item`` alone runs ahead of its own (``step_of``)."""
        return mark_of_steps(item.get("own_lines"), item.get("request"))

    def _own_roots(self, item: dict) -> list:
        """What leads to the value of ``item``, which has lines of its own. They
        are whole statements: the condition around a write is a part of them, and
        so is what a call puts into a list."""
        payload = item["expr_node"]
        roots, place = [payload], self._request_places.get(id(payload))
        if place is not None:
            above = self._security_tf_inventory().index.ways().lines_above(
                place, roots, self._own_mark(item))
            roots += [self.ctx.ast.body[index] for index in sorted(above)]
        return roots

    def _object_lines(self, item: dict, roots: list) -> list:
        """The statements above the lines of ``item`` that can change an object, with
        what leads to them, if ``roots`` name an object. The stores of the script's
        objects tell none of them from another one, so the lines of ``item`` run each
        such statement (``_requested_choice``) and ask the requests in it."""
        place, body = self._request_places.get(id(item["expr_node"])), self.ctx.ast.body
        writers = [] if place is None else [
            body[index] for index in self._object_writers if index < place]
        if not writers or not any(
                self._has_an_object(root) or self._calls_with_objects(root) for root in roots):
            return []
        above = self._security_tf_inventory().index.ways().lines_above(
            place, writers, self._own_mark(item))
        return [*writers, *(body[index] for index in sorted(above))]

    @cached_property
    def _object_types(self) -> frozenset[str]:
        """The names of the script's own types."""
        return frozenset(
            stmt.name for stmt in self.ctx.ast.body if isinstance(stmt, TypeDecl))

    @cached_property
    def _object_writers(self) -> list[int]:
        """The places of the statements that can change an object of the script. A
        line of a request is none of them: no other request runs it."""
        return [
            index for index, stmt in enumerate(self.ctx.ast.body if self._object_types else ())
            if not isinstance(stmt, (FuncDef, MethodDef, TypeDecl))
            and REQUESTED_LINE_ANNOTATION not in (stmt.annotations or {})
            and (self._calls_with_objects(stmt) or self._has_an_object(stmt) and any(
                isinstance(node, Assignment) and not isinstance(node.target, Identifier)
                or isinstance(node, FuncCall) and isinstance(node.callee, MemberAccess)
                and node.callee.member in _CHANGING_METHODS for node in _walk(stmt)))]

    @cached_property
    def _object_functions(self) -> frozenset[str]:
        """The functions of the script that read, change or make an object, or call
        one that does."""
        index = self._security_tf_inventory().index
        found = {name for name, function in index.funcs.items()
                 if self._has_an_object(function.body)}
        pending = list(found)
        while pending:
            callers = {index.owner.get(id(call)) for call in index.calls[pending.pop()]}
            fresh = (callers & index.funcs.keys()) - found
            found |= fresh
            pending += fresh
        return frozenset(found)

    def _calls_with_objects(self, root) -> bool:
        """Whether ``root`` calls one of ``_object_functions``."""
        index = self._security_tf_inventory().index
        return any(id(node) in index.call_ids
                   and index.call_target(node) in self._object_functions for node in _walk(root))

    def _has_an_object(self, root) -> bool:
        """Whether ``root`` itself names a field of an object, or makes an object."""
        index, nodes = self._security_tf_inventory().index, list(_walk(root))
        methods = {id(node.callee) for node in nodes if isinstance(node, FuncCall)}
        return any(
            isinstance(node, MemberAccess) and id(node) not in methods
            and ValueBindings.namespace_name(node.object) is None
            or isinstance(node, FuncCall) and index.type_of(node) in self._object_types
            for node in nodes)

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
        copies: dict[tuple[int, bool], list[int]] = {}
        for outer in self._asked_by_lines.get(item["sec_id"], ()):
            inside = self._security_inner_request(outer, node)
            self._result_fits[outer, item["sec_id"]] = (
                inside is not None or self._chart_result_fits(self._security_calls[outer]))
            if inside is not None:
                candles = bool(self._security_calls[outer].get("heikinashi"))
                copies.setdefault((inside["sec_id"], candles), []).append(outer)
        for (sec_id, _candles), outers in copies.items():
            inside = self._security_calls[sec_id]
            asked = self._security_asked_inside(
                node, inside, self._security_calls[outers[0]], self._visit_expr,
                lambda name, part: self._request_text(inside, name, part))
            if inside is not item and item.get("is_lower_tf_array"):
                asked = self._own_arrays(asked)
            if asked != value:
                places = " || ".join(f"_pf_in_request_({outer})" for outer in outers)
                value = f"({places} ? {asked} : {value})"
            self._lines_ask = True
        return value

    def _chart_result_fits(self, outer: dict) -> bool:
        """Whether what a request gives the chart is what it gives on the bars
        of ``outer``, where it can't be asked: they are the chart's own."""
        return (self._security_asks_chart_timeframe(outer)
                and not (outer.get("runtime_context") or outer.get("foreign")
                         or outer.get("heikinashi")))

    def _results_fit(self, item: dict, named) -> bool:
        """Whether each value of another request that a text with ``named`` reads
        is right for the lines of ``item`` (``_asked_inside``)."""
        for name in named:
            result = _RESULTS.match(name)
            if result is not None and result[1] is not None:
                payload = self._security_calls[int(result[1])]["expr_node"]
                request = self._security_by_payload[id(payload)]
                if not self._result_fits.get((item["sec_id"], request["sec_id"])):
                    return False
        return True

    def _reads_refused_past(self, item: dict, named) -> bool:
        """Whether the lines of ``item``, a text with ``named``, read an earlier
        value of a recorded request or of a currency's rate, or of what one has
        a part in, where a payload can't read it either
        (``_security_told_at_close``)."""
        if "request_currency_rate" not in named and not any(
                name.startswith("_pf_rec_missing_") for name in named):
            return False
        index, sec_id = self._security_tf_inventory().index, item["sec_id"]
        return any(
            self._security_untold_part(sec_id, node.object) is not None
            or any(self._security_told_at_close(sec_id, value, lines=True) is False
                   for value in index.taken_values(node.object))
            for node in self._nodes_behind(self._own_roots(item)) if isinstance(node, Subscript))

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
        return [self._request_part_cpp_types.get((sec_id, 0))
                or requested_value(item["result_type"]).cpp]

    @staticmethod
    def _spread_places(item: dict) -> set[int]:
        """The parts of a request of finer bars that are an array on each of these bars, with
        the values of a collection in an object (``request_objects``). The chart gets the
        values of all of them in one list."""
        if not item.get("is_lower_tf_array"):
            return set()
        own = (item["expr_node"].annotations or {}).get(OBJECT_PARTS_ANNOTATION, {})
        return {place for place, kind in own.items() if element_type(kind) is not None}

    def _requested_run(self, item: dict) -> _Run | None:
        """How the lines of ``item`` run on the requested bars. None where
        they can't: they read a request that can't be asked there
        (``_results_fit``, ``_reads_refused_past``), or what they give can't be
        held (``_lists_a_missing_array``), or holds an object, which the chart
        can't look into: it stands in the request's own store."""
        payload = item["expr_node"]
        parts = payload.elements if isinstance(payload, TupleLiteral) else [payload]
        types = self._requested_types(item)
        members = self._requested_members
        lines: dict[int, _Piece] = {}
        values = []
        fields = (payload.annotations or {}).get(OBJECT_PARTS_ANNOTATION, ())
        spread = self._spread_places(item)
        if len(parts) != len(types):
            return None
        for place, (part, cpp_type) in enumerate(zip(parts, types)):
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
                if place in spread and held.startswith("std::vector<"):
                    types[place] = cpp_type = held
                if held != cpp_type and not (held in _NUMBERS and cpp_type in _NUMBERS):
                    if place in fields and held.startswith("_PFArrayHistoryValue<"):
                        self._ask_for_na_lists()
                    return None
            values.append(f"_pf_requested_value_<{cpp_type}>({value})")
        if not lines or self._lists_a_missing_array(item):
            return None
        own = [lines[place] for place in sorted(lines)]
        pieces, named, functions = self._requested_choice(own, self._own_mark(item))
        if (not self._results_fit(item, named) or self._reads_refused_past(item, named)
                or not named.isdisjoint(getattr(self, "_array_journal_members", {}))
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
            return [f"        _req_sec_{sec_id} = "
                    f"{self._request_part_given(sec_id, 0, values[0])};"]
        target = f"_req_sec_lower_tf_{sec_id}"
        targets = ([f"std::get<{index}>({target})" for index in range(size)]
                   if item.get("tuple_element_types") else [target])
        # Only the bars that belong to this interval of the chart are kept.
        lines = [f"        if (security_lower_tf_sub_bar_index({sec_id}) == 0) "
                 f"{{ {self._lower_tf_clear_cpp(item)} }}"]
        spread = self._spread_places(item)
        types = self._requested_types(item) if spread else []
        for index, (target, value) in enumerate(zip(targets, values)):
            if index in spread:
                # No array of the script holds all of them, so none can be too large here.
                lines.append(f"        for (const auto& _pf_v : {value}) "
                             f"{target}.push_back(_pf_requested_value_<{types[index]}>(_pf_v));")
                continue
            lines.append(f"        {target}.push_back({list_room(f'{target}.size()')}{value});")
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

    def _copy_without_state(self, node: FuncCall, sec_id: int | None = None) -> str:
        """What stands for ``node``, a call of an indicator or of ``math.sum``
        in a copy of an expression that was made after the analysis. The
        values of earlier bars belong to the call as the script wrote it, and
        the copy has none. Nothing declares the name that stands here: if the
        finished C++ still holds it, the request around it gets lines of its
        own or the script is refused (``_settle_unread_names``). The comment
        lets a length that is only tried be given up
        (``_simple_ta_arg_cpp_node``)."""
        frame = self._security_fallback_frame
        if sec_id is None and frame is not None:
            sec_id = frame["args"][0]
        name = member_path(node.callee)
        key = request_place(node.loc), name
        if key not in self._unread_names:
            self._unread_names[key] = (
                self._allocate_generated_cpp_name(
                    f"_pf_unread_{len(self._unread_names)}", self._session_names_used),
                self._codegen_error_diagnostic(
                    name_span(node), *render_diagnostic("PF-E5114", {"name": name})),
                {} if sec_id is None else self._security_calls[sec_id], False)
        return f"{self._unread_names[key][0]} /* a copy without state */"

    def _settle_unread_names(self, cpp: str) -> None:
        """Refuse the names that a request can't read, and the calls without
        their state, where ``cpp`` holds what stands for them
        (``_security_unread_name``, ``_copy_without_state``): what an evaluator
        tried and gave up is not in it. The refusal says which requests need
        lines of their own, so that no other one gets any."""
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
        the chart keeps, and one of the two would miss a change (``turnless``).
        Where each bar makes it anew, a request with lines of its own does so,
        too, and the script runs with a warning. Any other one would change the
        chart's, as the bar before left it. One that only reads what another beside
        it changes misses nothing with lines of its own. Nor does the script run where
        a request has the chart's value and TradingView's has another one
        (``left_on_chart``). Only the translation that stands is asked: one before it can
        still leave out a line that the next one writes. It also warns of the lines that
        a request may miss because a function or a loop stands between them (``unseen``).
        Where TradingView's value is known, only a request without lines of its own does."""
        refusals = []
        evaluated = {item["request"] for item in self._security_calls
                     if item.get("own_lines") is None and not item.get("dead")}
        for request, name, each_bar, place in self.turnless:
            at, values = expr_start(place), {"request_name": _request_name(request), "name": name}
            has_lines = request_key(request) not in evaluated
            if has_lines and each_bar:
                self._codegen_warning(at, *render_diagnostic("PF-W3018", values))
            elif not has_lines or each_bar is not None:
                refusals.append(self._codegen_error_diagnostic(
                    at, *render_diagnostic("PF-E3126", values)))
        for item, name in self.left_on_chart.values():
            refusals.append(self._codegen_error_diagnostic(
                expr_start(authored_payload(item)), *render_diagnostic("PF-E3134", {"name": name})))
        if refusals:
            error = CompileError(refusals)
            # Nor would a translation without the request do.
            error.limit = True
            raise error
        for code, call, name, requests in self.unseen:
            if not requests.isdisjoint({None, *evaluated}):
                self._codegen_warning(expr_start(call), *render_diagnostic(code, {"name": name}))

    def settle_requested_objects(self, *, for_good: bool = False) -> None:
        """Refuse the script where a request still gives an object of one of its
        types (``request_objects``) and the C++ holds a number for it, which
        doesn't compile. A part of a tuple can be held as the object that it is.
        Only the translation that stands is asked, as in ``settle_chart_turns``:
        one before it can still wait for lines. ``for_good`` asks any other one
        for the objects that no translation hands over. A script with an object
        whose array can be ``na`` on the requested bars is translated once more
        (``_ask_for_na_lists``)."""
        refusals: dict[tuple, Diagnostic] = {}
        for item in self._security_calls:
            if item.get("dead"):
                continue
            payload = item["expr_node"]
            if not for_good and isinstance(payload, TupleLiteral) and any(
                    id(payload.elements[place]) in self._array_ids.expressions
                    for place in (payload.annotations or {}).get(OBJECT_PARTS_ANNOTATION, ())):
                self._ask_for_na_lists()
            for index, spec in enumerate(item.get("given", ())):
                kind = None if spec is None or spec.kind != "udt" else spec.name
                if (kind not in self._udt_defs
                        or self._request_part_cpp_types.get((item["sec_id"], index))
                        == self._udt_handle_cpp_type(kind)):
                    continue
                reason = self._object_kept_back(item, kind)
                if reason is None and for_good:
                    continue
                listed = item.get("is_lower_tf_array")
                refusals.setdefault(request_place(item.get("loc")), self._codegen_error_diagnostic(
                    expr_start(authored_payload(item)), *render_diagnostic("PF-E3131", {
                        "request_name": "security_lower_tf" if listed else "security",
                        "type_name": kind,
                        "reason": reason or "it can't be worked out on the requested bars",
                    })))
        if refusals:
            error = CompileError(list(refusals.values()))
            error.request_place = next(iter(refusals))
            raise error

    def _object_kept_back(self, item: dict, kind: str) -> str | None:
        """Why no translation hands over an object of the type ``kind`` that the
        request ``item`` gives. None where one could."""
        finer = bool(item.get("is_lower_tf_array"))
        left = field_left(
            self._udt_defs, self._enum_defs, kind,
            lambda owner, field: (owner, field.name) in self._array_ids.fields - self._na_lists,
            finer=finer)
        if left is None:
            return None
        path, field, can_be_na = left
        if can_be_na:
            self._ask_for_na_lists()
        return f"its field '{path}' has the type {field.type_name}"

    def _ask_for_na_lists(self) -> None:
        """Ask for the translation that knows the fields with an array that can be ``na``, if
        this one doesn't yet. There one part more of the request tells whether it is there."""
        if fields := frozenset(self._array_ids.fields) - self._na_lists:
            raise ListsCanBeNa(fields)

    def _lists_a_missing_array(self, item: dict) -> bool:
        """Whether an array of objects that ``item`` gives by itself can be ``na`` on its bars.
        The functions that list the fields of its objects (``request_objects``) would give the
        chart an empty one. For an array in a field another translation tells the two apart."""
        listers = {
            info.name: info.node for info in self.ctx.func_infos if info.node is not None
            and LISTS_OBJECTS_ANNOTATION in (info.node.annotations or {})}
        if not listers:
            return False
        index = self._security_tf_inventory().index
        called = listers.keys() & {
            index.call_target(node) for node in self._nodes_behind([item["own_lines"]])
            if id(node) in index.call_ids}
        in_a_field = {name: listers[name].annotations[LISTS_OBJECTS_ANNOTATION]
                      for name in called}
        missing = {name for name in called if in_a_field[name] is not None
                   and (name, 0) in self._array_ids.parameters}
        # An object in the array can have ``na`` in place of its own array, too.
        if any(in_a_field[name] for name in missing) or any(
                isinstance(node, ForInStmt) and id(node.iterable) in self._array_ids.expressions
                for name in called for node in _walk(listers[name])):
            self._ask_for_na_lists()
        return bool(missing)

    def _needs_requested_lines(self, item: dict, text: list[str]) -> bool:
        """Whether the evaluator of ``item`` works something out from the
        chart's bar, reads what the chart changes from bar to bar or what
        another request gave it, repeats a statement that stands below the call,
        leaves one out, misses bars in a past, or calls ``fixnan``; or whether
        none can work out what ``item`` asks for."""
        if id(item["expr_node"]) in self._payloads_for_lines:
            return True
        code = cpp_code_only("\n".join(text))
        names, _writes = _read(code)
        _functions, behind, writes = self._requested_calls(names)
        if (not _BAR_NAMES.isdisjoint(names) or not _BAR_NAMES.isdisjoint(behind)
                or not behind.isdisjoint(("pine_bar_index", "get_input_source"))
                or not self._fixnan_members.isdisjoint(names)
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

    @cached_property
    def _fixnan_members(self) -> frozenset:
        """The last value that each ``fixnan`` keeps. An evaluator has the chart's:
        one for all its timeframes, and for every state of an open bar."""
        return frozenset((
            *(site.member_name for site in self.ctx.fixnan_sites),
            *(name for remap in self._func_cs_fixnan_remap.values() for name in remap.values()),
            *(name for _site, name in self._fresh_fixnan_members)))

    def _reads_a_result(self, item: dict, names) -> bool:
        """Whether a text with ``names`` takes from the chart what another
        request gave it, where ``item`` can ask that one on its own bars."""
        if not item.get("own_inner_requests"):
            return False
        return any(
            self._security_calls[int(result[1])]["expr_node"] is not item["expr_node"]
            for name in names if (result := _RESULTS.match(name)) and result[1] is not None)

    def _misses_bars_in_a_past(self, item: dict) -> bool:
        """Whether a requested bar can leave out an expression or a call with
        a history mark. The evaluator keeps such a value only where it reads
        it, but the value belongs to the block its statement stands in
        (``marked_calls.py``). A variable's own line runs on every bar, but a
        variable that holds one constant is an expression too, and a function
        reads the past of any variable as its call before saw it."""
        if any(
                request == item["sec_id"] and kept.get("may_skip") and not kept.get("bar_word")
                and not isinstance(kept["object"], Identifier)
                for (request, _node), kept in self._security_expr_hist_by_node.items()):
            return True
        constants, functions = self._constants_read_in_blocks, self._functions_with_a_past
        info = self._security_eval_info[item["sec_id"]]
        return bool(constants or functions) and any(
            id(node) in constants or id(node) in self._security_skippable_calls
            and self._security_user_call_key(node) in functions
            for node in self._security_nodes_behind(
                item["expr_node"], info.get("mutable_globals"), info.get("lines_above") or {}))

    @cached_property
    def _functions_with_a_past(self) -> frozenset:
        """The functions that read the past of a variable of the script, or of
        a built-in one, themselves or in one that they call."""
        edges = [(None, owner)
                 for owner, _name, _read in self.ctx.func_global_history_nodes.values()]
        edges += [(called, info.name) for info in self.ctx.func_infos if info.node is not None
                  for part, _depth in iter_ast_nodes(info.node)
                  if (called := self._security_user_call_key(part)) is not None]
        return _led_to(edges) - {None}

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
    def _payloads_for_lines(self) -> frozenset[int]:
        """The ids of the expressions of ``requests_for_lines``."""
        return frozenset(id(_request_payload(request)) for request
                         in requests_for_lines(self._security_tf_inventory().index))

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
            *saved_line(state, (f"_pf_value_{index}" for index, _name in members), pad=" " * 8),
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
            *(saved_line(kept, (), *(f"// not saved: _pf_value_{index}, a run with one is refused"
                                     for index, _name in members), pad=" " * 8)
              if self._requested_kept_by_marks(sec_id) else
              saved_line(kept, (f"_pf_value_{index}" for index, _name in members), pad=" " * 8)),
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

    def _requested_kept_by_marks(self, sec_id: int) -> bool:
        """Whether a request goes back to marks in its maps, matrices, sliced
        lists, points or objects, which only their own run knows, and not to
        plain copies, which are saved like any value."""
        run = self._requested_runs[sec_id]
        types = [self._requested_members[name] for name in run.members]
        return bool(
            run.objects or any(map(_PUT_BACK_BY_MARKS.search, types))
            or self._uses_array_slice_views and any("std::vector<" in cpp for cpp in types))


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
        *saved_line(
            "_PFRequestedBar", ("_pf_index", "_pf_timeframe", *(("_pf_sources",) if sources else ())),
            *(f"// not saved: {member}, set ahead of the lines that read it" for member in (
                ("_pf_request", "_pf_outside", "_pf_outside_index") if asks else ())),
            pad=" " * 8),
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
    "            _pf_script._pf_requested_bar_ = nullptr;",
    "        }",
    "        ~_PFOutside() {",
    "            if (_pf_at == nullptr) return;",
    "            _pf_script._pf_requested_bar_ = _pf_at;",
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
