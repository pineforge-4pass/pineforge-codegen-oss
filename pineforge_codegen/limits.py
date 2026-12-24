"""Portable limits for untrusted Pine source.

These checks run in both CPython and Pyodide.  A limit exists only to turn a
crash or a hang into a located ``CompileError``; where TradingView documents a
limit, ours is at least as large.  The structural limits are deterministic;
the CPU time limit is a cooperative last resort for work that remains
expensive below them.
"""

from __future__ import annotations

from dataclasses import fields
from functools import cache
import re
import sys
import time

from .ast_nodes import ASTNode, TypeField
from .errors import CompileError, Diagnostic, Level, Phase, SourceLocation
from .operator_chains import MAX_LEFT_DEEP_OPERANDS, nesting_cost


# TradingView: "The size of the compilation request for a script cannot exceed
# 5MB" (Pine Script v6 User Manual, Limitations).  A source of 5 MiB characters
# is no larger than that request under either reading of "MB".  TradingView
# measures script size in compiled tokens, not source lines or statements, so
# there is no separate statement or per-statement budget: statements and
# argument lists are processed iteratively and are bounded by this one.
MAX_SOURCE_CHARS = 5 * 1024 * 1024

# Nesting of every kind: brackets, blocks, prefix operators, ``?:`` and
# ``else if`` chains, and the syntax tree that the recursive passes walk.
# A binary chain at one precedence level counts once, however long it is.
# TradingView documents no nesting limit.  The public corpus and the gate
# fixtures nest at most 10 levels.  Before this budget, Python's default
# recursion limit stopped the transpiler at about 500 levels of ``?:``,
# ``else if`` or operator chains (and 90 of brackets); Pyodide on Node's
# default stack dies with a fatal RangeError at about 2,000 levels of nested
# calls, blocks or ``else if`` branches, and on freeing a tree about 4,000
# levels deep.
MAX_NESTING_DEPTH = 512

# Leave room for the longest chain stored in its original shape. Repeatedly
# nesting such chains must still leave a tree the recursive passes can walk.
MAX_TREE_DEPTH = MAX_NESTING_DEPTH + MAX_LEFT_DEEP_OPERANDS

# A closed per-bar timeframe set allocates one requested stream per value.
# Refuse larger inventories rather than silently dropping possible values.
MAX_SECURITY_TIMEFRAME_VALUES = 128
# Deterministic interpreter work, including Cartesian products of operands.
MAX_SECURITY_TIMEFRAME_WORK = 16384

# The C++ of the copies of functions. A function that keeps a value between its
# calls has one copy for each path of calls that leads to it, so helpers that
# each call the next one twice double them at every step: 16 steps are 262,142
# copies and 42 MB of C++. TradingView documents no limit of its own for this.
MAX_FUNCTION_COPIES_CHARS = 64 * 1024 * 1024
# The shortest of those copies; their number is known before they are written.
MIN_FUNCTION_COPY_CHARS = 160

# How far a script may grow while it is unfolded: the parts (nodes) of its
# syntax tree that the passes copy or write again, beyond the ones the user
# wrote.  They are counted before they are made, so a chain of functions that
# each call the one before twice, which doubles with every line, stops before
# it fills the memory.  ``expansion_limit`` replaces this default.
# Of the 1,199 scripts counted on 24 December 2026 with scripts/count_growth.py
# the largest one grows by 1,303 parts, so the default is far from any of them.
# The copies take time as well: in a request the generator writes some 20,000 parts
# a second, and a script that doubles with every line is refused after a few.
DEFAULT_EXPANSION_LIMIT = 100_000

# A constant text that a script joins from others can be longer than any source.
# But texts that are each joined from the one before twice double with every line.
MAX_CONSTANT_TEXT_CHARS = 4 * MAX_SOURCE_CHARS

# What the passes add to the name of a function: to an overload of it, to its
# copy for a request, and to a function made for one.
_COPY_MARKS = re.compile(
    r"pf_overload_(.+?)_[0-9]+(?:__pf(?:ctx|req)[0-9]+)*$|(?:__pf(?:ctx|req)[0-9]+)+$")

# The parser's recursive descent spends up to 12 Python frames per nesting
# level (a nested call), the later passes a few per tree level; this is more
# than three times the most either needs.
RECURSION_HEADROOM = 40 * MAX_NESTING_DEPTH

# TradingView: "A two-minute limit is imposed on compilation time".
# Count the converting thread's CPU time so waiting for a turn doesn't cost it.
MAX_TRANSPILE_SECONDS = 120


def _select_clock(clocks):
    """Some platforms expose a CPU clock but cannot read it."""
    for name in ("thread_time", "process_time"):
        try:
            clock = getattr(clocks, name)
            clock()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            continue
        return clock
    return clocks.monotonic


_clock = _select_clock(time)


def ensure_recursion_headroom() -> None:
    """Raise Python's recursion limit to cover the nesting budget.

    The limit is only ever raised, never lowered, so concurrent callers cannot
    undercut one another.  CPython 3.11+ and Pyodide keep Python-to-Python
    calls off the C stack.
    """
    if sys.getrecursionlimit() < RECURSION_HEADROOM:
        sys.setrecursionlimit(RECURSION_HEADROOM)


def limit_error(message: str, location: SourceLocation, phase: Phase,
                hint: str | None = None) -> CompileError:
    error = CompileError([Diagnostic(
        level=Level.ERROR, phase=phase, location=location, message=message, hint=hint,
    )])
    # A limit is no refusal a caller may recover from by lowering the
    # script another way (codegen/security.py re-raises it).
    error.limit = True
    return error


def check_function_copies(name: str, copies: int, chars: int,
                          location: SourceLocation) -> None:
    """Refuse the call that needs one copy of a function more than fits."""
    if max(chars, copies * MIN_FUNCTION_COPY_CHARS) > MAX_FUNCTION_COPIES_CHARS:
        raise limit_error(
            f"Too many copies of functions: this call of '{name}' needs number {copies}, "
            f"and their C++ exceeds {MAX_FUNCTION_COPIES_CHARS} characters.",
            location, Phase.CODEGEN,
        )


def check_source_size(source: str, filename: str) -> None:
    """Reject before pragma extraction or lexing can scan an oversized input."""
    if len(source) <= MAX_SOURCE_CHARS:
        return
    prefix = source[:MAX_SOURCE_CHARS]
    line = prefix.count("\n") + 1
    col = MAX_SOURCE_CHARS - prefix.rfind("\n")
    raise limit_error(
        f"Source size exceeds {MAX_SOURCE_CHARS} characters.",
        SourceLocation(filename, line, col, col + 1), Phase.LEXER,
    )


def joined_text(left: str, right: str) -> str | None:
    """Two constant texts in one; None for one past ``MAX_CONSTANT_TEXT_CHARS``."""
    return left + right if len(left) + len(right) <= MAX_CONSTANT_TEXT_CHARS else None


# The values of most fields: neither a node nor something that holds nodes.
_PLAIN_VALUES = frozenset({str, int, float, bool, type(None)})


@cache
def child_field_names(node_class: type) -> tuple[str, ...]:
    """The fields of a node class that can hold syntax children."""
    return tuple(item.name for item in fields(node_class)
                 if item.name not in {"loc", "annotations"})


def syntax_children(node: ASTNode):
    """Yield the AST nodes directly under ``node``, without recursion.

    Lists, tuples, dicts and TypeField defaults are flattened.  Annotations
    are analysis metadata, not syntax children; excluding them also avoids
    re-walking call_arg_order aliases and any future back edges.
    """
    stack = [value for name in child_field_names(type(node))
             if type(value := getattr(node, name)) not in _PLAIN_VALUES]
    while stack:
        value = stack.pop()
        if isinstance(value, ASTNode):
            yield value
        elif isinstance(value, TypeField):
            stack.append(value.default)
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, (list, tuple)):
            stack.extend(value)


def iter_ast_nodes(root: ASTNode):
    """Walk syntax children without using Python's call stack."""
    stack: list[tuple[ASTNode, int]] = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        yield node, depth
        depth += 1
        for child in syntax_children(node):
            stack.append((child, depth))


def check_ast_depth(root: ASTNode, filename: str) -> None:
    """Count source levels separately from links used to store a chain."""
    stack = [(root, 0, 1)]
    while stack:
        node, depth, height = stack.pop()
        depth += nesting_cost(node)
        if depth > MAX_NESTING_DEPTH or height > MAX_TREE_DEPTH:
            raise limit_error(
                f"AST nesting depth exceeds {MAX_NESTING_DEPTH} nodes.",
                node.loc or SourceLocation(filename, 1, 1, 2), Phase.PARSER,
            )
        for child in syntax_children(node):
            stack.append((child, depth, height + 1))


class TimeBudget:
    """One CPU budget across passes, falling back to elapsed time if necessary,
    and one count of how far they unfold the script."""

    def __init__(self, filename: str, expansion_limit: int | None = None) -> None:
        self.filename = filename
        self.deadline = _clock() + MAX_TRANSPILE_SECONDS
        self.last_location = SourceLocation(filename, 1, 1, 2)
        self.expansion_limit = (DEFAULT_EXPANSION_LIMIT if expansion_limit is None
                                else expansion_limit)
        # The parts copied or written again so far, over all passes.
        self.expanded = 0
        # Each size with its node, which keeps the id its own.
        self._sizes: dict[int, tuple[ASTNode, int]] = {}

    def size(self, node: ASTNode, *, keep: bool = True) -> int:
        """The parts of ``node``: the nodes of its tree, one that stands at two
        places twice. ``keep`` counts a tree once that is asked for again."""
        kept = self._sizes.get(id(node))
        if kept is not None:
            return kept[1]
        parts = 0
        for _ in iter_ast_nodes(node):
            parts += 1
            if parts > self.expansion_limit:
                # A value whose parts are shared can be far larger still.
                break
        if keep:
            self._sizes[id(node)] = (node, parts)
        return parts

    def forget_sizes(self) -> None:
        """Let go of the trees of a pass that is over."""
        self._sizes.clear()

    def expand(self, parts: int, location: SourceLocation | None, phase: Phase,
               name: str | None = None) -> None:
        """Count ``parts`` a pass is about to copy or write again, before it
        does: those of the function ``name``, or of a value read at
        ``location``."""
        self.expanded += parts
        if self.expanded <= self.expansion_limit:
            return
        # The product of a long chain has more digits than a message can hold.
        self.expanded = min(self.expanded, max(10 ** 15, self.expansion_limit + 1))
        location = location or self.last_location
        if name is None:
            error = limit_error(
                f"The value read here makes the script grow to {self.expanded} copied parts; "
                f"the limit is {self.expansion_limit}.",
                location, phase,
                hint="Let each step of the value read the step before it only once, "
                     "or raise expansion_limit.",
            )
        else:
            name = _COPY_MARKS.sub(r"\1", name)
            error = limit_error(
                f"Function '{name}' makes the script grow to {self.expanded} copied parts; "
                f"the limit is {self.expansion_limit}.",
                location, phase,
                hint="Call it once and keep the result in a variable, or raise expansion_limit.",
            )
        # However the script is lowered, it grows: no other try may answer for it.
        error.grown = True
        raise error

    def check(self, location: SourceLocation | None = None,
              phase: Phase = Phase.PARSER) -> None:
        if location is not None:
            self.last_location = location
        if _clock() >= self.deadline:
            raise limit_error(
                f"Transpilation time exceeds {MAX_TRANSPILE_SECONDS} seconds.",
                self.last_location, phase,
            )
