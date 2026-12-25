"""TA (technical analysis) call-site helpers for the codegen.

Holds the eval-free TA helpers: call-site lookup, ``.compute()`` arg
construction, and a small ``_is_compile_time_value`` predicate. The runtime-reset chain that
depends on Python's compile-time expression evaluator
(``_resolve_known`` / ``_runtime_ctor_arg_for_reset`` /
``_collect_ta_runtime_resets`` / ``_emit_ta_runtime_reset``) stays
on ``CodeGen`` in ``base.py`` for now — they sit at the bottom of
this file's docstring as a known follow-up.

Mixin contract — host class must provide:

- ``self._ta_site_map`` (``dict[int, TACallSite]``).
- ``self._active_ta_remap`` (``dict[str, str] | None``).
Sibling-mixin methods consumed via ``self``:

- ``self._visit_expr`` / ``self._visit_stmt`` (visitor mixins, currently
  on ``base.py``; will move to ``visit_expr`` / ``visit_stmt`` mixins).
- ``self._build_security_expr`` (security mixin, currently on ``base.py``).
- ``self._get_target_name`` (``NamingHelper``).
"""

from __future__ import annotations

import copy
import re
from functools import cached_property
from typing import TYPE_CHECKING

from .. import signatures as sigs
from ..ast_nodes import (
    ASTNode, Assignment, BinOp, BoolLiteral, ColorLiteral, ExprStmt,
    FuncCall, ForInStmt, ForStmt, FuncDef, Identifier, IfStmt, MemberAccess,
    MethodDef, NaLiteral, NumberLiteral, StringLiteral, Subscript, SwitchStmt,
    Ternary, TupleAssign, TupleLiteral, TypeDecl, UnaryOp, VarDecl, WhileStmt,
)
from ..analyzer.qualifiers import fixed_value_parts, parameter_qualifier
from ..analyzer.value_bindings import ValueBindings
from ..binding_memo import BindingMemo
from ..errors import CompileError, Phase
from ..limits import iter_ast_nodes, syntax_children
from ..security_contexts import GLOBAL_ANNOTATION
from ..symbols import PineType
from .helpers import checked_int_length, cpp_code_only
from .setup_values import setup_cpp
from .tables import (
    TA_IMPLICIT_APPEND,
    TA_IMPLICIT_COMPUTE_FULL,
    _bind_kwargs_aligned,
)

if TYPE_CHECKING:
    from ..analyzer import TACallSite


class TaSiteHelper:
    """TA call-site lookups and ``.compute()`` argument construction."""

    # TA functions where an explicit source argument REPLACES the implicit
    # bar-data default (vs. ATR / supertrend / DMI where bar OHLC must
    # always be appended). Class-level so subclasses can override.
    _TA_IMPLICIT_REPLACE = {"pivothigh", "pivotlow"}

    # ------------------------------------------------------------------
    # Site / member lookup
    # ------------------------------------------------------------------

    def _get_ta_site(self, node) -> "TACallSite | None":
        """Look up the TA call-site bound to ``node`` (by ``id(node)``)."""
        if node is None:
            return None
        return self._ta_site_map.get(id(node))

    def _ta_member_name(self, site: "TACallSite") -> str:
        """Resolve the C++ member name for a TA site, applying any active per-site remap.

        Per-call-site function variants temporarily install a remap from
        the canonical ``_ta_<name>_<n>`` member to a variant member; this
        helper hides the lookup so call-sites stay readable."""
        name = site.member_name
        if self._active_ta_remap:
            return self._active_ta_remap.get(name, name)
        return name

    @staticmethod
    def _ta_name_from_site(site: "TACallSite") -> str:
        """Extract the TA function name (e.g. ``"rsi"`` or ``"vwap_bands"``) from a TACallSite.

        Member names follow the ``_ta_<name>_<n>`` convention where <name>
        may itself contain underscores (e.g. ``_ta_vwap_bands_1``). A copy for
        another call of the function that holds the site adds ``_cs<i>``, and
        ``_u<j>`` where that name is taken. We drop what a copy adds, split
        on ``_``, drop the leading empty string and ``"ta"`` prefix (parts 0
        and 1 after split), then drop the trailing numeric counter (last part)
        and rejoin the remaining components with ``_``."""
        parts = re.sub(r"(?:_(?:cs|u)\d+)+$", "", site.member_name).split("_")
        # parts = ['', 'ta', ...name_parts..., '<n>']
        if len(parts) >= 4:
            return "_".join(parts[2:-1])
        if len(parts) >= 3:
            return parts[2]
        # Defensive: TA member names are internally generated as `_ta_<name>_<n>`
        # (>= 3 parts after splitting on '_'). A shorter name is an internal
        # codegen invariant violation, not reachable from Pine source. Returning
        # "" here would flow an empty TA name into emission and produce invalid
        # C++; raise loudly instead.
        raise ValueError(
            f"codegen: malformed TA member name {site.member_name!r} — expected "
            f"'_ta_<name>_<n>' convention. Internal codegen bug."
        )

    # ------------------------------------------------------------------
    # .compute() arg-string construction
    # ------------------------------------------------------------------

    _TA_BOOL_COMPUTE_ARGS = {
        "barssince": frozenset({0}),
        "valuewhen": frozenset({0}),
        "pivot_point_levels": frozenset({1, 2}),
        "vwap_anchored": frozenset({1}),
        "vwap_anchored_bands": frozenset({1}),
    }
    _TA_INT_COMPUTE_ARGS = {
        "change": frozenset({1}),
        "valuewhen": frozenset({2}),
    }
    # The strengths of a pivot count from zero: its class takes a zero, and
    # answers na for a missing number and for one below zero. Every other
    # whole number that only the constructor gets is a length: a missing one,
    # and one of zero or less, stops the run.
    _TA_NUMBERS_FROM_ZERO = frozenset({"leftbars", "rightbars"})

    def _ta_compute_arg_cpp(self, ta_name: str, position: int, node,
                            render=None) -> str:
        """Render a TA value in its numeric or boolean destination family."""
        rendered = (render or self._visit_expr)(node)
        if position in self._TA_BOOL_COMPUTE_ARGS.get(ta_name, ()):
            return self._coerce_bool_expr(rendered, node)
        if position in self._TA_INT_COMPUTE_ARGS.get(ta_name, ()):
            # C++ has no conversion of a missing double or a missing 64-bit
            # number to an int.
            return (checked_int_length(rendered)
                    if self._emitted_value_is_double(node)
                    else self._coerce_int_slot(rendered, node, "int"))
        return self._coerce_int_slot(rendered, node, "double")

    def _ta_compute_args_for_site(self, site: "TACallSite") -> str:
        """``_ta_compute_args_for_site_base`` plus, for a site whose length the
        constructor cannot take, the per-call arguments of its lowering
        (``_ta_dynamic_compute_args``)."""
        args = self._ta_compute_args_for_site_base(site)
        # In a user-function body emitted for one call site, the member is
        # that call site's clone: its own constructor arguments decide.
        site = self._ta_active_site(site)
        plan = self._ta_dynamic_plan(site)
        if plan is not None:
            args = self._ta_dynamic_compute_args(site, plan, args, self._visit_expr)
        return args

    def _ta_active_site(self, site: "TACallSite") -> "TACallSite":
        """The site whose member ``_ta_member_name`` resolves ``site`` to."""
        remap = self._active_ta_remap
        if not remap:
            return site
        name = remap.get(site.member_name)
        if not name or name == site.member_name:
            return site
        return self._ta_site_by_member().get(name, site)

    def _ta_site_by_member(self) -> dict:
        by_member = self.__dict__.get("_ta_site_by_member_cache")
        if by_member is None:
            by_member = {s.member_name: s for s in self.ctx.ta_call_sites}
            self.__dict__["_ta_site_by_member_cache"] = by_member
        return by_member

    def _ta_compute_args_for_site_base(self, site: "TACallSite") -> str:
        """Build the C++ argument string for ``<member>.compute(...)`` of a TA site.

        Three layered cases:

        - TA in ``TA_IMPLICIT_COMPUTE_FULL`` (atr / supertrend / dmi /
          sar / pivothigh / pivotlow / wpr / volume indicators) gets
          bar OHLC threaded in implicitly; explicit args either prefix
          (most TA) or replace (pivothigh / pivotlow).
        - TA with explicit ``compute_args`` from the analyzer renders
          them and appends any implicit-suffix tokens (``vwma`` /
          ``kc`` / ``mfi`` / ``kcw`` / ``vwap``).
        - TA with no explicit args still gets implicit suffix tokens
          when applicable (e.g. ``vwma()`` -> ``volume`` only)."""
        ta_name = self._ta_name_from_site(site)

        # TA1's new stateful wrappers need the Pine anchor after the chart
        # clock arguments. The compatibility shims take the timestamp and the
        # symbol clock and ignore them.
        if site.class_name in ("_PFAnchoredVWAP", "_PFAnchoredVWAPBands"):
            explicit = [
                self._ta_compute_arg_cpp(ta_name, i, a)
                for i, a in enumerate(site.compute_args)
            ]
            if len(explicit) < 2:
                raise AssertionError("anchored VWAP site is missing source/anchor")
            return (
                f"{explicit[0]}, current_bar_.volume, current_bar_.timestamp, "
                f"syminfo_.timezone, syminfo_.session, {explicit[1]}"
            )

        if site.class_name == "_PFPivotPointLevels":
            explicit = [
                self._ta_compute_arg_cpp(ta_name, i, a)
                for i, a in enumerate(site.compute_args)
            ]
            if len(explicit) < 3:
                raise AssertionError("pivot TA1 site is missing anchor arguments")
            return (
                f"{explicit[0]}, {explicit[1]}, {explicit[2]}, "
                "current_bar_.open, current_bar_.high, current_bar_.low, "
                "current_bar_.close"
            )

        if ta_name in TA_IMPLICIT_COMPUTE_FULL:
            implicit = TA_IMPLICIT_COMPUTE_FULL[ta_name]
            if site.compute_args:
                explicit = ", ".join(
                    self._ta_compute_arg_cpp(ta_name, i, a)
                    for i, a in enumerate(site.compute_args)
                )
                if ta_name in self._TA_IMPLICIT_REPLACE:
                    return explicit
                return f"{explicit}, {implicit}" if explicit else implicit
            return implicit

        if site.compute_args:
            explicit = ", ".join(
                self._ta_compute_arg_cpp(ta_name, i, a)
                for i, a in enumerate(site.compute_args)
            )
            if ta_name in TA_IMPLICIT_APPEND:
                return f"{explicit}, {TA_IMPLICIT_APPEND[ta_name]}"
            return explicit

        if ta_name in TA_IMPLICIT_APPEND:
            return TA_IMPLICIT_APPEND[ta_name]

        return ""

    # ------------------------------------------------------------------
    # Precalculation safety
    # ------------------------------------------------------------------

    _PRECALC_BAR_IDENTIFIERS = {
        "open", "high", "low", "close", "volume",
        "hl2", "hlc3", "ohlc4", "hlcc4",
        "time", "time_close", "bar_index",
    }

    def _precalc_bar_aliases(self) -> dict[int, Identifier]:
        """Resolve plain, never-written copies in declaration order to a bar read."""
        cached = self.__dict__.get("_precalc_bar_alias_cache")
        if cached is not None:
            return cached
        aliases = {}
        for decl in self._simple_ta_top_level_decls().values():
            read = decl.value
            if not isinstance(read, Identifier) or decl.name not in self._global_member_vars:
                continue
            source = self._ta_read_declaration(read)
            if source is None and read.name in self._PRECALC_BAR_IDENTIFIERS:
                aliases[id(decl)] = read
            elif id(source) in aliases:
                aliases[id(decl)] = aliases[id(source)]
        self._precalc_bar_alias_cache = aliases
        return aliases

    def _ta_precalc_alias_reads(self, site: "TACallSite") -> set[int]:
        """Bar copies whose storage this site's compute arguments read."""
        aliases = self._precalc_bar_aliases()
        if not aliases:
            return set()
        return {
            key for arg in site.compute_args if arg is not None
            for read, _ in iter_ast_nodes(arg) if isinstance(read, Identifier)
            if (key := id(self._ta_read_declaration(read))) in aliases
        }

    def _expr_safe_for_ta_precalc(self, expr) -> bool:
        if expr is None:
            return True
        if isinstance(expr, (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral, ColorLiteral)):
            return True
        if isinstance(expr, Identifier):
            decl = self._ta_read_declaration(expr)
            if decl is None:
                return expr.name in self._PRECALC_BAR_IDENTIFIERS
            # The sweep replays a source input as its declaration reads it on each bar. A var
            # keeps what it read on its first one, and a later line can give the name another
            # value.
            return (id(decl) in self._precalc_bar_aliases()
                    or (id(decl) in self._ordinary_global_var_decl_nodes
                        and (id(decl), decl.name) not in self._writes_by_decl
                        and isinstance(decl.value, FuncCall)
                        and self._is_source_input(decl.value)))
        if isinstance(expr, MemberAccess):
            if ValueBindings.namespace_name(expr.object) in self._enum_defs:
                return True
            return self._expr_safe_for_ta_precalc(expr.object)
        if isinstance(expr, BinOp):
            return self._expr_safe_for_ta_precalc(expr.left) and self._expr_safe_for_ta_precalc(expr.right)
        if isinstance(expr, UnaryOp):
            return self._expr_safe_for_ta_precalc(expr.operand)
        if isinstance(expr, Ternary):
            return (
                self._expr_safe_for_ta_precalc(expr.condition)
                and self._expr_safe_for_ta_precalc(expr.true_val)
                and self._expr_safe_for_ta_precalc(expr.false_val)
            )
        if isinstance(expr, Subscript):
            if ("hist_call", id(expr), None) in self._inline_history_member_by_key:
                # The history of an expression is written as the bars run.
                return False
            return self._expr_safe_for_ta_precalc(expr.object) and self._expr_safe_for_ta_precalc(expr.index)
        if isinstance(expr, TupleLiteral):
            return all(self._expr_safe_for_ta_precalc(elem) for elem in expr.elements)
        if isinstance(expr, FuncCall) and isinstance(expr.callee, MemberAccess):
            namespace = ValueBindings.namespace_name(expr.callee.object)
            if (namespace, expr.callee.member) == ("math", "random"):
                return False  # a draw is taken when the script runs
            if namespace in self._PURE_CALL_NAMESPACES and self._get_ta_site(expr) is None:
                # Safety depends on every supplied value, irrespective of slot order.
                return all(self._expr_safe_for_ta_precalc(arg)
                           for arg in (*expr.args, *expr.kwargs.values()))
        return False

    # ------------------------------------------------------------------
    # On which bars an indicator moves
    # ------------------------------------------------------------------
    #
    # A call moves when it is reached, wherever it is written: behind ``and``,
    # ``or`` or ``?:``, in a block, in a function, in a loop
    # (tests/fixtures/call_memory). Its sums, averages, counters and windows
    # take one value for each bar that reaches it. The history of its source,
    # ``source[i]``, goes by the chart's bars, and a bar that skipped the call
    # shows the value given last. Which of the two a function works with is
    # the business of its class in the engine, and that class is the same at
    # every place (``_ta_plan_cpp_type``). The place of a call decides one
    # thing here, and no value: whether the sweep before the run can work it
    # out.
    #
    # A variable such as ``ta.obv`` is no call: it moves on every bar,
    # wherever the script reads it (``_emit_ta_variables``). Only ``ta.accdist``
    # and ``ta.vwap`` go on with the calls of a function that reads them.

    @cached_property
    def _live_ta_initializers(self) -> set[int]:
        """Whole initializers that need no work before the first bar.

        Match the expression itself, not its children. A nested call, a
        persistent initializer and a reassignment use the expression visitor,
        which can read a precalculated value.
        """
        live = set()
        for stmt in self.ctx.ast.body:
            if (id(stmt) not in self._ordinary_global_var_decl_nodes
                    and id(stmt) not in self._direct_program_tuple_decl_nodes):
                continue
            site = self._get_ta_site(stmt.value)
            if site is None or not site.is_static:
                continue
            # Replay defers a bad indicator length to the live call, but
            # errors in string operations and checked history reads escape
            # preparation itself. Keep that ordering and consume the result
            # if preparation succeeds.
            if any(
                (isinstance(part, Subscript) and not isinstance(part.index, NumberLiteral))
                or (isinstance(part, FuncCall) and isinstance(part.callee, MemberAccess)
                    and ValueBindings.namespace_name(part.callee.object) == "str")
                for arg in site.compute_args if arg is not None
                for part, _ in iter_ast_nodes(arg)
            ):
                continue
            live.add(id(stmt.value))
        return live

    def _ta_initializer_cpp(self, site: "TACallSite") -> str:
        """Step a direct declaration, using a required replay only when available."""
        if self._ta_site_uses_precalc(site):
            return self._visit_expr(site.node)
        member = self._ta_member_name(site)
        return self._staged_call_expr(
            site.node, lambda: self._ta_step_cpp(member, self._ta_compute_args_for_site(site))
        )

    def _ta_site_uses_precalc(self, site: "TACallSite") -> bool:
        """Whether the site's values are worked out before the run and read
        from ``_precalc_*``.

        The question is whether every bar reaches the call once
        (codegen/marked_calls.py): then it takes the same samples in the sweep
        as on the bars, and only the time differs. A call that a bar can skip
        moves when it is reached. Arguments have to be known in the sweep: it
        replays the source inputs and the immutable copies of bar data, and
        every other series is empty there."""
        if (not getattr(site, "is_static", False)
                or id(site.node) not in self._statement_walk.reached):
            return False
        node = getattr(site, "node", None)
        if id(node) in self._live_ta_initializers:
            return False
        if self._ta_dynamic_plan(site) is not None:
            # The length is read on the bar (its first execution, or every
            # call); precalculate() has no such value.
            return False
        if not all(self._expr_safe_for_ta_precalc(arg) for arg in site.compute_args):
            return False
        # Only fixed-constructor sites need the extra alias replay: a
        # run-sized site reads the alias after its live constructor reset.
        if self._ta_precalc_alias_reads(site):
            _, runtime_reset = self._ta_run_ctor_args(site)
            return not runtime_reset
        return True

    def _security_ta_compute_args_for_site(
        self,
        sec_id: int,
        site: "TACallSite",
        ta_results: dict[int, str],
        security_mutable_names: set[str] | None = None,
        helper_binding_stack: tuple[dict, ...] | None = None,
        emitted_lines: list[str] | None = None,
    ) -> str:
        """``_security_ta_compute_args_for_site_base`` plus the per-call
        arguments of a copy whose length the constructor cannot take
        (``_ta_security_plan``), a series argument rendered in the requested
        context."""
        args = self._security_ta_compute_args_for_site_base(
            sec_id, site, ta_results, security_mutable_names,
            helper_binding_stack, emitted_lines,
        )
        plan = self._ta_security_plan(sec_id, site, helper_binding_stack)
        if plan is None:
            return args
        return self._ta_dynamic_compute_args(
            site,
            plan,
            args,
            lambda node: self._build_security_expr(
                sec_id, node, None, ta_results,
                security_mutable_names=security_mutable_names,
                helper_binding_stack=helper_binding_stack,
                emitted_lines=emitted_lines,
            ),
        )

    def _security_ta_compute_args_for_site_base(
        self,
        sec_id: int,
        site: "TACallSite",
        ta_results: dict[int, str],
        security_mutable_names: set[str] | None = None,
        helper_binding_stack: tuple[dict, ...] | None = None,
        emitted_lines: list[str] | None = None,
    ) -> str:
        """Same as ``_ta_compute_args_for_site`` but inside an ``evaluate_security`` body.

        ``current_bar_.<field>`` references are rewritten to ``bar.<field>``
        (the security context's local) and explicit args are funneled
        through ``_build_security_expr`` so identifiers referencing
        mutable globals get rebound to the security-context shadows."""
        ta_name = self._ta_name_from_site(site)

        def visit_compute(arg, position):
            rendered = self._build_security_expr(
                sec_id, arg, None, ta_results,
                security_mutable_names=security_mutable_names,
                helper_binding_stack=helper_binding_stack,
                emitted_lines=emitted_lines,
            )
            if position in self._TA_BOOL_COMPUTE_ARGS.get(ta_name, ()):
                return self._coerce_bool_expr(rendered, arg)
            if position in self._TA_INT_COMPUTE_ARGS.get(ta_name, ()):
                return (checked_int_length(rendered)
                        if self._security_emits_double(arg, helper_binding_stack)
                        else rendered)
            return self._security_float_cpp(rendered, arg, helper_binding_stack)

        if site.class_name in ("_PFAnchoredVWAP", "_PFAnchoredVWAPBands"):
            explicit = [
                visit_compute(a, i)
                for i, a in enumerate(site.compute_args)
            ]
            if len(explicit) < 2:
                raise AssertionError("anchored VWAP security site is missing source/anchor")
            return (
                f"{explicit[0]}, bar.volume, bar.timestamp, syminfo_.timezone, "
                f"syminfo_.session, {explicit[1]}"
            )

        if site.class_name == "_PFPivotPointLevels":
            explicit = [
                visit_compute(a, i)
                for i, a in enumerate(site.compute_args)
            ]
            if len(explicit) < 3:
                raise AssertionError("pivot security site is missing anchor arguments")
            return (
                f"{explicit[0]}, {explicit[1]}, {explicit[2]}, bar.open, bar.high, "
                "bar.low, bar.close"
            )

        if ta_name in TA_IMPLICIT_COMPUTE_FULL:
            implicit = TA_IMPLICIT_COMPUTE_FULL[ta_name].replace("current_bar_.", "bar.")
            if site.compute_args:
                explicit = ", ".join(
                    visit_compute(a, i)
                    for i, a in enumerate(site.compute_args)
                )
                if ta_name in self._TA_IMPLICIT_REPLACE:
                    return explicit
                return f"{explicit}, {implicit}" if explicit else implicit
            return implicit

        if site.compute_args:
            explicit = ", ".join(
                visit_compute(a, i)
                for i, a in enumerate(site.compute_args)
            )
            if ta_name in TA_IMPLICIT_APPEND:
                implicit = TA_IMPLICIT_APPEND[ta_name].replace("current_bar_.", "bar.")
                return f"{explicit}, {implicit}" if explicit else implicit
            return explicit

        if ta_name in TA_IMPLICIT_APPEND:
            return TA_IMPLICIT_APPEND[ta_name].replace("current_bar_.", "bar.")

        return ""

    # ------------------------------------------------------------------
    # Lengths the constructor cannot take (dynamic TA lengths)
    # ------------------------------------------------------------------
    #
    # A ``ta.*`` constructor argument that is neither a compile-time value nor
    # a runtime-resettable input/timeframe expression used to be refused. Its
    # Pine qualifier decides TradingView's answer (TradingView evidence dated
    # 2026-09-26; the engine header pineforge/source/pine_ta_length.hpp states
    # every rule with its tape):
    #
    # * simple (fixed for the run -- a syminfo preset, str.* over one, a
    #   script-level ``var`` that nothing writes again, and what a function,
    #   an ``if`` or a tuple makes of such values: ``fixed_value_parts``):
    #   TradingView answers exactly the constant-length call. The value is
    #   worked out once, when the run is set up (``_emit_run_setup``,
    #   codegen/emit_top.py; for a request.security copy
    #   ``_security_fixed_ctor_arg``), and the site keeps the class of a
    #   constant length with its constructor, reset and precalculation. The
    #   class decides about a length it cannot use. Where the class takes any
    #   length, the call decides: its first execution checks the one that was
    #   worked out and builds the class from it, as below
    #   (``_ta_call_checks_length``).
    # * made of a name that a line below writes again -- the name itself, one
    #   declared from it, or either handed over by a function's caller: the
    #   call takes the value of its own line (``_ta_ctor_arg_at_line``). A
    #   literal known there goes to the constructor. A value that is the same
    #   on every bar is read once, by
    #   ``pineforge::source::FirstCallBound<class>``, built from the call's
    #   first execution; a length goes through ``simple_ta_length`` (0, a
    #   negative length or na stops the run, as TradingView does). One that
    #   changes is a series, as below.
    # * series, for the window functions TradingView compiles with a per-bar
    #   length (``_TA_SERIES_LENGTH_CLASSES``: ta.highest, ta.lowest,
    #   ta.highestbars, ta.lowestbars, ta.sma, ta.wma, ta.vwma, ta.alma,
    #   ta.linreg, ta.bb, ta.bbw, ta.stdev, ta.variance, ta.dev, ta.range,
    #   ta.median, ta.mode, ta.percentrank, ta.percentile_nearest_rank,
    #   ta.percentile_linear_interpolation, ta.correlation, math.sum,
    #   ta.stoch, ta.cci, ta.mfi, ta.mom, ta.change, ta.roc, ta.cmo, ta.wpr,
    #   ta.cog, ta.rising, ta.falling, both strengths of ta.pivothigh and
    #   ta.pivotlow, and the stdev multiplier of ta.vwap's bands): each call
    #   passes its inputs and the length its call site binds to the
    #   function's ``pineforge::source::Series*`` class (ta.sma through
    #   ``_PFSeriesSma``), wherever the call stands: on the chart, in a
    #   request.security copy, in a loop, with a length a callable receives
    #   from its call sites or one read from a written script-level ``var``.
    # * ta.supertrend: the factor (series or simple) of the first execution is
    #   the run's -- ``pineforge::source::PineSupertrend``.
    #
    # Which arguments TradingView takes simple, and so refuses a series for at
    # compile time, is ``analyzer/qualifiers.py::parameter_qualifier``'s to
    # say: the length of ta.ema, the ``mult`` of ta.bb, the ``offset`` of
    # ta.linreg, the ``atrPeriod`` of ta.supertrend. A constructor takes no
    # series anyway; an argument that every call hands over is asked by
    # ``_ta_changing_simple_argument``. One that isn't known to be a series
    # for TradingView is refused where it varies by bar.
    # Constant- and input-length sites never reach this plan: they retain
    # their constructor/reset/precalculation cadence. EMA-family objects use
    # the checked source adapters for every qualifier.
    # The reset builds the indicators of the chart and of every request at
    # once, in the context whose bar comes first. So it works out no argument
    # that reads the symbol (``_ta_reads_the_symbol``): the set-up of the run
    # does it for the chart, and the first call of a requested copy, in its
    # own context, for that copy.

    def _ta_tradingview_series_length_name(self, site: "TACallSite",
                                           refusal: dict | None) -> str | None:
        """``ta.<name>`` of a refused ta.* call that TradingView compiles: a
        function of ``_TA_SERIES_LENGTH_CLASSES`` whose length is the one
        argument that changes by bar. The refusal then names the Pine function
        and says that TradingView accepts the call. None for every other site,
        whose refusal makes no claim about TradingView."""
        node = getattr(site, "node", None)
        if refusal is None or not isinstance(node, FuncCall):
            return None
        func_name, namespace = self._resolve_callee(node.callee)
        if namespace != "ta" or not func_name:
            return None
        refused = refusal["refused"]
        simple = refusal.get("simple") or dict.fromkeys(refused)
        bound = getattr(site, "_bound_ctor_nodes", site.ctor_nodes) or ()
        if (not self._ta_series_length_admits(site, refused, simple, bound)
                or self._TA_SERIES_LENGTH_CLASSES[site.class_name][4] != ("length",)):
            return None
        return f"ta.{func_name}"

    # Pure str.* functions of simple arguments (a simple result).
    _SIMPLE_STR_FUNCS = frozenset({
        "upper", "lower", "contains", "startswith", "endswith", "length",
        "pos", "substring", "replace", "replace_all", "trim", "repeat",
        "tonumber", "tostring",
    })

    def _ta_site_function(self, site: "TACallSite") -> str:
        """The Pine ``ta.<name>`` of a site (a clone keeps its template's node)."""
        node = getattr(site, "node", None)
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace == "ta" and func_name:
                return func_name
        return self._ta_name_from_site(site)

    def _ta_dynamic_plan(self, site: "TACallSite") -> dict | None:
        """The lowering of a site with a constructor argument the constructor
        cannot take, or None (the ordinary constructor / runtime-reset path).
        ``kind`` is ``first_call`` / ``series_length`` / ``supertrend``. A
        series that TradingView refuses in an argument every call hands over
        is reported here (``_ta_changing_simple_argument``), so the
        constructor guard cannot blame another argument."""
        plan = self._ta_cached_plan(site)
        if plan is not None and plan["kind"] == "refused":
            if "series_period" in plan:
                self._refuse_ta_period(site, plan["series_period"])
            return None
        return plan

    def _ta_cached_plan(self, site: "TACallSite") -> dict | None:
        cache = self.__dict__.setdefault("_ta_dynamic_plan_cache", {})
        if id(site) not in cache:
            cache[id(site)] = self._build_ta_dynamic_plan(site)
        return cache[id(site)]

    def _ta_dynamic_refusal(self, site: "TACallSite") -> dict | None:
        """Inspect a refusal without raising: unused callable variants can be pruned."""
        plan = self._ta_cached_plan(site)
        if plan is not None and plan["kind"] == "refused":
            return plan
        return None

    @staticmethod
    def _ta_reads_the_symbol(cpp: str) -> bool:
        """Whether ``cpp`` reads the record of a symbol, as ``syminfo.*`` and
        ``math.round_to_mintick`` do. While a request of another symbol runs,
        it is that symbol's."""
        code = cpp_code_only(cpp)
        return "syminfo_" in code or "_pf_round_to_mintick_(" in code

    def _ta_reset_args(self, site: "TACallSite", args: list[str],
                       stable: list[bool] | None) -> dict[int, str]:
        """The constructor arguments of a requested copy that hold for the
        run, with the C++ that its reset would take for each.
        ``_security_ta_ctor_args_for_variant`` gives ``args`` and ``stable``."""
        texts = {}
        for pos, arg in enumerate(args):
            param = self._ta_ctor_param(site, pos)
            text = self._runtime_ctor_arg_for_reset(
                arg, param.pine_type if param is not None else PineType.INT)
            if text is None and stable is not None and stable[pos]:
                text = arg
            if text is not None:
                texts[pos] = text
        return texts

    def _ta_parameter_qualifier(self, site: "TACallSite", name: str) -> str | None:
        """The qualifier TradingView declares for the argument ``name`` of the
        function that ``site`` calls (``parameter_qualifier``)."""
        function, namespace = self._resolve_callee(site.node.callee)
        return parameter_qualifier(f"{namespace}.{function}", name)

    def _ta_changing_simple_argument(self, site: "TACallSite", arguments) -> dict | None:
        """The refusal of the first of ``arguments`` (its Pine name, its node
        and how to show a node without a spelling) that TradingView takes
        simple and that the script shows to change by bar, or None. TradingView
        refuses such a call at compile time. Asked of the arguments that every
        call hands over: no constructor stops those. Only positive evidence
        counts (``_ta_period_is_series``): one that is not shown to change
        keeps compiling."""
        for name, node, shown in arguments:
            if (self._ta_parameter_qualifier(site, name) == "simple"
                    and self._ta_period_is_series(node)):
                return {"kind": "refused", "refused": [],
                        "series_period": self._quote(node) or shown}
        return None

    def _ta_arguments_of_the_call(self, site: "TACallSite") -> list[tuple]:
        """The arguments of ``site``'s call that no constructor takes, for
        ``_ta_changing_simple_argument``."""
        if not isinstance(getattr(site, "node", None), FuncCall):
            return []
        family = self._ta_site_function(site)
        built = {getattr(self._ta_ctor_param(site, position), "name", None)
                 for position in range(len(site.ctor_args))}
        return [
            (name, node, name)
            for name, node in zip(sigs.get_param_names("ta", family) or (),
                                  self._merge_ta_call_args(family, site.node))
            if node is not None and name not in built
        ]

    def _ta_written_reads(self, node):
        """Each read of a written top-level name that the constructor
        argument ``node`` is made of, with the name's binding, and whether
        the read stands in the declaration of another name. Such a
        declaration is followed: a name that no line writes again holds for
        the rest of the bar what its own line read. A script function's body
        is not."""
        pending, followed = [(node, False)], set()
        while pending:
            value, inside = pending.pop()
            if value is None:
                continue
            if self._budget is not None:
                self._budget.check(value.loc, Phase.CODEGEN)
            for read, _ in iter_ast_nodes(value):
                if not isinstance(read, Identifier):
                    continue
                decl = self._ta_read_declaration(read)
                if (id(decl) not in self._direct_program_var_decl_nodes
                        and id(decl) not in self._direct_program_tuple_decl_nodes):
                    continue
                binding = (id(decl), read.name)
                if binding in self._writes_by_decl:
                    yield read, binding, inside
                elif id(decl) not in followed:
                    followed.add(id(decl))
                    pending.append((decl.value, True))

    def _ta_handed_ctor_args(self, site: "TACallSite") -> list:
        """The constructor arguments of ``site`` as its call reads them, one
        for each of ``ctor_args`` (None: unknown). For a call in a function
        these are what the function's callers hand over, each read on its
        caller's line. A call written in a request keeps its own: the
        request's evaluator binds them (``_security_ta_ctor_literals``)."""
        requested = self.__dict__.get("_ta_requested_calls_cache")
        if requested is None:
            requested = self.__dict__["_ta_requested_calls_cache"] = frozenset(
                id(call) for item in self._security_calls if item["expr_node"] is not None
                for call, _ in iter_ast_nodes(item["expr_node"]) if isinstance(call, FuncCall))
        nodes = getattr(site, "ctor_nodes", None) or ()
        if not nodes or id(site.node) not in requested:
            nodes = getattr(site, "_bound_ctor_nodes", nodes)
        return list(nodes) + [None] * (len(site.ctor_args) - len(nodes))

    def _ta_takes_a_changing_length(self, site: "TACallSite") -> bool:
        """Whether the function of ``site`` has a class that takes the length,
        or the factor of ``ta.supertrend``, on every call."""
        return (site.class_name in self._TA_SERIES_LENGTH_CLASSES
                or self._ta_site_function(site) == "supertrend")

    def _ta_read_by_the_call(self, node) -> str | None:
        """How a call takes the argument ``node``, which only its own line
        knows (``_ta_ctor_arg_at_line``): ``""`` once, on its first
        execution, for a value that is the same on every bar; None on every
        call, which a function that has no class for a length that changes
        refuses."""
        return "" if self._ta_value_is_fixed(node, every_value=True) else None

    def _build_ta_dynamic_plan(self, site: "TACallSite", final=()) -> dict | None:
        """The plan of ``site``. ``final`` holds the arguments of a requested
        copy that take the final value of a name that the script writes
        again, on whatever line they are read."""
        changing = self._ta_changing_simple_argument(site, self._ta_arguments_of_the_call(site))
        if changing is not None:
            # The refusal names this argument, whatever the length is.
            return changing
        if not site.ctor_args:
            return None
        nodes = list(getattr(site, "ctor_nodes", None) or [])
        bound = getattr(site, "_bound_ctor_nodes", nodes)
        # Resolve constructor leaves where they were written. For a borrowed
        # site these include actual arguments from other callable scopes.
        shadowed = {
            pos for pos, node in enumerate(bound)
            if any(isinstance(read, Identifier)
                   and (read.name in self._known_vars or read.name in self._derived_input_expr)
                   and not self._ta_identifier_reads_top_level(read)
                   for read in self._walk_ast(node))
        }
        # An argument takes the value it has at the call's line: a literal
        # known there is the constructor's, and what isn't known there the
        # call reads itself (``_ta_ctor_arg_at_line``).
        at_line = [None if pos in final else self._ta_ctor_arg_at_line(node)
                   for pos, node in enumerate(self._ta_handed_ctor_args(site))]
        read = {pos for pos, value in enumerate(at_line) if value == ""}
        refused = [
            pos for pos, arg in enumerate(site.ctor_args)
            if pos in shadowed or pos in read
            or (not at_line[pos]
                and not self._is_compile_time_value(self._resolve_ta_ctor_arg(arg))
                and ((text := self._runtime_ctor_arg_for_reset(arg)) is None
                     or (pos not in final and self._ta_reads_the_symbol(text))))
        ]
        checked = set()
        if len(bound) == len(site.ctor_args):
            # What holds from before the first bar is worked out once, when
            # the run is set up, and the constructor takes it from there. A
            # length that only the call checks waits there for the call.
            set_up = [pos for pos in refused
                      if pos not in read and self._ta_value_is_fixed(bound[pos])
                      and not (pos < len(nodes) and self._ta_is_float_var(site, pos, nodes[pos]))]
            if not final:
                self.__dict__.setdefault("_ta_set_up_arguments", {})[id(site)] = {
                    pos: self._ta_run_argument(site, pos) for pos in set_up}
                checked = {pos for pos in set_up if self._ta_call_checks_length(site, pos)}
            refused = [pos for pos in refused if pos not in set_up or pos in checked]
        return self._ta_plan_of_refused(site, refused, bound, read, checked)

    def _ta_plan_of_refused(self, site: "TACallSite", refused: list,
                            bound: list, read: set, checked: set) -> dict | None:
        """The plan of ``site`` whose ``refused`` constructor arguments the
        constructor cannot take; the call itself reads those in ``read``, and
        checks those in ``checked``, which are worked out by then."""
        if not refused and site.class_name != "ta::Supertrend":
            return None
        # The omitted-anchor VWAP multiplier has only a bound node. Its
        # call-site binding is complete in a helper just as on the chart.
        if len(bound) != len(site.ctor_args):
            return {"kind": "refused", "refused": refused} if refused else None
        simple = {
            pos: ("" if pos in checked
                  else self._ta_read_by_the_call(bound[pos]) if pos in read
                  else self._simple_ta_arg_cpp_node(bound[pos]))
            for pos in refused
        }
        return self._ta_plan_for(site, refused, simple, bound)

    def _ta_length_is_forwarded(self, site: "TACallSite") -> bool:
        """Whether a callable's site takes its constructor arguments from the
        callable's call sites: an authored argument reads a parameter of the
        callable, itself or through the declaration of a local it reads. Each
        identifier answers from the declaration the analyzer bound it to, so a
        name the body declares again (a loop counter, a block local, a tuple)
        is that declaration's, not the parameter's. True as well for a
        callable whose parameters are unknown here."""
        owner = getattr(site, "owner_func", None)
        if owner is None:
            return False
        if getattr(self._func_info_map.get(owner), "node", None) is None:
            return True
        pending = list(getattr(site, "ctor_nodes", None) or ())
        seen: set[int] = set()
        while pending:
            for read in self._walk_ast(pending.pop()):
                if not isinstance(read, Identifier):
                    continue
                if ValueBindings.is_ctor_parameter(read):
                    return True
                local = self._ta_read_declaration(read)
                if isinstance(local, VarDecl) and id(local) not in seen:
                    seen.add(id(local))
                    pending.append(local.value)
        return False

    # What ``_ta_read_declaration`` answers for a read the lexical binder
    # bound to a declaration that is not a statement of this program.
    _TA_UNPLACED_DECLARATION = object()

    def _ta_declarations(self) -> dict:
        """Each declaration statement of the program (a ``VarDecl``, or a
        tuple declaration under each of its names), keyed as the lexical
        binder names it: ``(id(statement), name)``."""
        cached = self.__dict__.get("_ta_declarations_cache")
        if cached is None:
            cached = {}
            for node in self._walk_ast(self.ctx.ast):
                if isinstance(node, VarDecl):
                    cached[(id(node), node.name)] = node
                elif isinstance(node, TupleAssign):
                    for name in node.names:
                        cached[(id(node), name)] = node
            self.__dict__["_ta_declarations_cache"] = cached
        return cached

    def _ta_read_declaration(self, read: Identifier):
        """The declaration the read ``read`` is bound to, or None for a read
        of nothing a statement declares (a built-in, a parameter, a loop
        counter, a namespace prefix).

        The analyzer's record of the read's first visit
        (``identifier_binding_nodes``) is authoritative, None included, for
        reads written in that scope. A global copied into a request payload
        retains its caller's declaration even if the helper precedes it.
        The type visit records nothing for a read it leaves to a namespace
        handler (a variable spelled like a built-in namespace:
        ``Analyzer._visit_Identifier``) or does not reach (a keyword value a
        dispatcher does not visit). Such a read answers from the lexical
        binder, which resolved every authored identifier by scope and
        position before the type visit (``ValueBindings.declaration_of``, as
        ``bool_text`` and ``types`` read it). The binder names a declaration
        by identity and name: one that is not a statement of this program (a
        lowering replaced it after the binder ran) answers
        ``_TA_UNPLACED_DECLARATION``, which a caller must not take for an
        absent binding."""
        declarations = getattr(self.ctx, "identifier_binding_nodes", {}) or {}
        if (read.annotations or {}).get(GLOBAL_ANNOTATION):
            bound = ValueBindings.declaration_of(read)
            if bound is not None:
                return self._ta_declarations().get(bound, self._TA_UNPLACED_DECLARATION)
            # A tree without authored-use metadata still has a binding if
            # the type visit actually saw the program declaration.
            decl = declarations.get(id(read))
            if (id(decl) in self._direct_program_var_decl_nodes
                    or id(decl) in self._direct_program_tuple_decl_nodes):
                return decl
            return self._TA_UNPLACED_DECLARATION
        if id(read) in declarations:
            return declarations[id(read)]
        bound = ValueBindings.declaration_of(read)
        if bound is None:
            return None
        return self._ta_declarations().get(bound, self._TA_UNPLACED_DECLARATION)

    def _ta_script_var_decls(self) -> frozenset:
        """``id`` of each script-level persistent declaration (``var`` /
        ``varip``): the declarations whose TA sizing the stable-var path
        decides (``_collect_stable_var_scalars`` and its literal admission,
        ``_stable_var_literal_candidates``)."""
        cached = self.__dict__.get("_ta_script_var_decls_cache")
        if cached is None:
            cached = frozenset(
                id(stmt) for stmt in self.ctx.ast.body or []
                if isinstance(stmt, VarDecl) and (stmt.is_var or stmt.is_varip)
            )
            self.__dict__["_ta_script_var_decls_cache"] = cached
        return cached

    def _ta_write_sources(self) -> dict:
        """The RHS and controlling expressions of each bound scalar write."""
        cached = self.__dict__.get("_ta_write_sources_cache")
        if cached is not None:
            return cached
        sources = {}
        # A linked chain shares the guards of earlier switch cases without
        # copying their entire prefix into every arm.
        pending = [(self.ctx.ast, None)]
        while pending:
            node, controls = pending.pop()
            if self._budget is not None:
                self._budget.check(node.loc, Phase.CODEGEN)
            if (isinstance(node, Assignment) and isinstance(node.target, Identifier)
                    and ValueBindings.write_declaration(node.target) is not None):
                sources[id(node)] = (node, controls)
            if isinstance(node, SwitchStmt):
                if node.expr is not None:
                    pending.append((node.expr, controls))
                    controls = (node.expr, controls)
                for case, body in node.cases:
                    pending.append((case, controls))
                    controls = (case, controls)
                    pending.extend((stmt, controls) for stmt in body)
                pending.extend((stmt, controls) for stmt in node.default_body)
            elif isinstance(node, (IfStmt, WhileStmt, ForStmt, ForInStmt)):
                if isinstance(node, ForStmt):
                    guards = (node.start, node.end, node.step)
                elif isinstance(node, ForInStmt):
                    guards = (node.iterable,)
                else:
                    guards = (node.condition,)
                for guard in guards:
                    if guard is not None:
                        pending.append((guard, controls))
                        controls = (guard, controls)
                body = node.body + node.else_body if isinstance(node, IfStmt) else node.body
                pending.extend((stmt, controls) for stmt in body)
            else:
                # Includes selections used as the value of a declaration or store.
                pending.extend((child, controls) for child in syntax_children(node))
        self.__dict__["_ta_write_sources_cache"] = sources
        return sources

    def _ta_period_is_series(self, period) -> bool:
        """Positive evidence about the bound value; an unrenderable simple
        expression or a binding merely having storage is not such evidence."""
        pending = [period]
        declarations = self.ctx.identifier_decl_bindings
        seen = set()
        bindings = set()
        seen_controls = set()
        while pending:
            node = pending.pop()
            if node is None or id(node) in seen:
                continue
            seen.add(id(node))
            if self._budget is not None:
                self._budget.check(node.loc, Phase.CODEGEN)
            if isinstance(node, Identifier):
                decl = self._ta_read_declaration(node)
                if isinstance(decl, (VarDecl, TupleAssign)):
                    binding = (id(decl), node.name)
                    if binding in bindings:
                        continue
                    bindings.add(binding)
                    if (decl.annotations or {}).get("qualifier") == "series":
                        return True
                    pending.append(decl.value)
                    for write_id in self._writes_by_decl.get(binding, ()):
                        write, controls = self._ta_write_sources()[write_id]
                        if isinstance(decl, VarDecl) and (decl.is_var or decl.is_varip):
                            if write.op != ":=" or any(
                                isinstance(read, Identifier)
                                and self._ta_read_declaration(read) is decl
                                for read, _ in iter_ast_nodes(write.value)
                            ):
                                return True
                        pending.append(write.value)
                        while controls is not None and id(controls) not in seen_controls:
                            seen_controls.add(id(controls))
                            guard, controls = controls
                            pending.append(guard)
                elif (decl is None and declarations.get(id(node)) is None
                      and node.name != "na" and node.name in sigs.BUILTIN_VARIABLES
                      and not ValueBindings.is_ctor_parameter(node)):
                    return True
            elif isinstance(node, Subscript):
                return True
            elif isinstance(node, MemberAccess) and isinstance(node.object, Identifier):
                ns = node.object.name
                if not ValueBindings.has_value_binding(node.object) and (
                    ns == "barstate" or ns == "ta"
                    or ns == "session" and node.member in sigs.SESSION_FLAG_MEMBERS
                ):
                    return True
            elif isinstance(node, FuncCall):
                name, ns = self._resolve_callee(node.callee)
                if (isinstance(node.callee, MemberAccess)
                        and isinstance(node.callee.object, Identifier)
                        and ValueBindings.has_value_binding(node.callee.object)):
                    continue
                if (self._is_source_input(node) or ns == "ta"
                        or (ns == "math" and name in ("sum", "random"))
                        or (ns == "timeframe" and name == "change")):
                    return True
                if (ns in ("str", "math", "timeframe")
                        or ns is None and name in ("int", "float", "bool", "string", "na", "nz")):
                    pending.extend(node.args)
                    pending.extend(node.kwargs.values())
            elif isinstance(node, IfStmt):
                pending.append(node.condition)
                pending.extend(arm[-1] for arm in (node.body, node.else_body) if arm)
            elif isinstance(node, SwitchStmt):
                pending.append(node.expr)
                for case, arm in node.cases:
                    pending.append(case)
                    if arm:
                        pending.append(arm[-1])
                if node.default_body:
                    pending.append(node.default_body[-1])
            elif isinstance(node, (VarDecl, Assignment, TupleAssign)):
                pending.append(node.value)
            elif isinstance(node, (ExprStmt, BinOp, UnaryOp, Ternary, TupleLiteral)):
                pending.extend(syntax_children(node))
        return False

    def _ta_fixed_value_parts(self, node: ASTNode | None, every_value: bool = False):
        """What the bound constructor argument ``node`` is made of when it
        holds one value from before the first bar, however it is made
        (``fixed_value_parts``), else None. A local or a parameter that
        ``node`` itself reads is not followed. A written name counts with its
        final value, where the read runs after every write; with
        ``every_value`` it counts wherever it is read, if each value that it
        can get is fixed."""
        if node is None:
            return None
        if self._budget is not None:
            self._budget.check(node.loc, Phase.CODEGEN)
        for read in self._walk_ast(node):
            if not isinstance(read, Identifier):
                continue
            binding = self.ctx.identifier_decl_bindings.get(id(read))
            if ValueBindings.is_ctor_parameter(read) or (
                    binding is not None
                    and binding[0] not in self._direct_program_var_decl_nodes
                    and binding[0] not in self._direct_program_tuple_decl_nodes):
                return None
        questions = self.__dict__.setdefault("_ta_fixed_value_parts_of", {})
        if every_value not in questions:
            questions[every_value] = fixed_value_parts(
                self.ctx.ast.body or [], self.ctx.identifier_decl_bindings,
                self._writes_by_decl, self._is_stable_inline_input,
                self._every_value if every_value else self._final_value_read)
        return questions[every_value]([node])

    def _ta_value_is_fixed(self, node: ASTNode | None, every_value: bool = False) -> bool:
        """Whether the bound constructor argument ``node`` holds one value
        from before the first bar (``_ta_fixed_value_parts``)."""
        return self._ta_fixed_value_parts(node, every_value) is not None

    def _ta_is_float_var(self, site: "TACallSite", position: int, node: ASTNode) -> bool:
        """Whether ``node`` gives an int argument the name of a script-level
        ``var`` that holds a float literal, which is no length."""
        decl = self._ta_read_declaration(node) if isinstance(node, Identifier) else None
        return (id(decl) in self._ta_script_var_decls() and isinstance(decl.value, NumberLiteral)
                and (decl.type_hint == "float" or isinstance(decl.value.value, float))
                and self._ta_ctor_slot_type(site, position) == "int")

    def _final_value_read(self, read: Identifier, binding):
        """The expression that a read of a written top-level name holds on
        every bar, or None: its final value (``_final_values``), where the
        read runs after every write."""
        placed = self._writes_around(read, binding)
        if placed is None:
            after = (isinstance(self._enclosing_statement(read), (FuncDef, MethodDef))
                     and self._ta_ctor_arg_at_calls(read, binding) is None)
        else:
            after = not placed[2]
        return self._final_values.get(binding) if after else None

    def _every_value(self, read: Identifier, binding):
        """Every value that a written top-level name can get, and what
        decides between them, as one tuple; None where a loop or a compound
        write makes a value of the one before (``_final_values``)."""
        if binding not in self._final_values:
            return None
        cache = self.__dict__.setdefault("_ta_every_value_cache", {})
        if binding not in cache:
            values, guards = [self._written_declaration(binding).value], set()
            for write_id in self._writes_by_decl[binding]:
                write, controls = self._ta_write_sources()[write_id]
                values.append(write.value)
                while controls is not None and id(controls) not in guards:
                    guards.add(id(controls))
                    guard, controls = controls
                    values.append(guard)
            cache[binding] = TupleLiteral(elements=values, loc=read.loc)
        return cache[binding]

    def _ta_ctor_slot_type(self, site: "TACallSite", position: int) -> str:
        """The C++ type a constructor argument is handed over in."""
        if self._ta_ctor_arg_is_bool(site, position):
            return "bool"
        param = self._ta_ctor_param(site, position)
        return "double" if param is not None and param.pine_type == PineType.FLOAT else "int"

    def _ta_ctor_takes_an_int(self, site: "TACallSite", position: int) -> bool:
        """Whether the class of ``site`` takes this argument as a C++ ``int``.
        One that checks it takes any number (``_ta_fixed_type_is_checked``)."""
        return (self._ta_ctor_slot_type(site, position) == "int"
                and not self._ta_fixed_type_is_checked(site))

    def _security_int_ctor_cpp(self, sec_id: int, site: "TACallSite", position: int,
                               cpp: str, stack) -> str:
        """``cpp``, which the evaluator wrote for an argument of a requested
        copy, as its constructor slot takes it: C++ has no conversion of a
        missing double to an ``int``."""
        if (not self._ta_ctor_takes_an_int(site, position)
                or position in self._security_fixed_ctor_args(sec_id, site, stack)
                or not self._security_emits_double(
                    self._security_ta_ctor_arg_nodes(site)[position], stack)):
            return cpp
        return checked_int_length(cpp)

    def _ta_run_argument(self, site: "TACallSite", position: int) -> tuple[str, str]:
        """The class member that keeps a constructor argument for the run, and its type."""
        used = self.__dict__.setdefault(
            "_ta_run_argument_used", set(getattr(self, "_safe_name_occupied", ())))
        return self._allocate_generated_cpp_name(
            f"_pf_ta_arg{position}{site.member_name}", used), self._ta_ctor_slot_type(site, position)

    def _ta_run_argument_cpp(self, value: str, node, cpp_type: str) -> str:
        """``value``, the C++ of the argument ``node``, as its constructor slot
        takes it. The class decides about a length it can't use."""
        if cpp_type == "bool":
            return self._ta_ctor_bool_cpp(value)
        if cpp_type == "double":
            return self._coerce_double_slot(value, node)
        return checked_int_length(value)

    def _in_run_order(self, statements: list) -> list:
        """Declarations in the order in which their names get the value they
        hold on every bar: a written name at its last write."""
        order = {id(stmt): index for index, stmt in enumerate(self.ctx.ast.body or [])}

        def place(stmt):
            binding = (id(stmt), getattr(stmt, "name", None))
            if binding not in self._final_values:
                return order[id(stmt)], 0, 0
            sources = self._ta_write_sources()
            last = max((sources[write_id][0] for write_id in self._writes_by_decl[binding]),
                       key=lambda write: (write.loc.line, write.loc.col))
            return order[id(self._enclosing_statement(last))], last.loc.line, last.loc.col

        return sorted(statements, key=place)

    def _ta_set_up_args(self, site: "TACallSite") -> dict[int, tuple[str, str]]:
        """The constructor arguments of a chart site that the run's set-up
        works out before the first bar, each with its member and type."""
        self._ta_cached_plan(site)
        return self.__dict__.get("_ta_set_up_arguments", {}).get(id(site), {})

    def _ta_run_arguments(self) -> list[tuple[str, str, ASTNode]]:
        """The member, the type and the expression of every such argument
        that a live chart site is built from."""
        dead = getattr(self, "_dead_ta_indices", set())
        return [
            (member, cpp_type, getattr(site, "_bound_ctor_nodes", site.ctor_nodes)[position])
            for index, site in enumerate(self.ctx.ta_call_sites) if index not in dead
            for position, (member, cpp_type) in self._ta_set_up_args(site).items()
        ]

    def _refuse_ta_period(self, site: "TACallSite", shown: str) -> None:
        from ..diagnostic_codes import render_diagnostic

        message, hint = render_diagnostic(
            "PF-E5009", {"a": shown, "class_name": site.class_name},
        )
        self._codegen_error(site.node, message, hint=hint)

    def _ta_plan_for(self, site: "TACallSite", refused: list, simple: dict,
                     bound: list) -> dict | None:
        """The plan of a site whose ``refused`` constructor arguments have the
        context-free C++ ``simple``. ``""``: the call reads the argument
        itself, once. None: the argument changes, or can.

        What holds one value for the whole run, however it is made, is not
        among them: the set-up of the run works it out, and for a requested
        copy its own reset (``_ta_set_up_args``, ``_security_fixed_ctor_args``).
        A length that only the call's own line knows is read on the first
        execution, if it is the same on every bar. Any other is handed to the
        function's class on every call (``_TA_SERIES_LENGTH_CLASSES``),
        wherever the call stands. A function without such a class is
        refused."""
        family = self._ta_site_function(site)
        if family == "supertrend":
            kind = "supertrend"
        elif all(simple[pos] is not None for pos in refused):
            kind = "first_call"
        elif site.class_name in self._TA_SERIES_LENGTH_CLASSES:
            kind = "series_length"
        else:
            return {"kind": "refused", "refused": refused, "simple": simple}
        if kind != "first_call":
            # Every call hands the constructor's arguments over as well. The
            # bound ones hold what a helper's caller passes.
            changing = self._ta_changing_simple_argument(site, [
                (getattr(self._ta_ctor_param(site, pos), "name", None), node, shown)
                for pos, (node, shown) in enumerate(
                    zip(bound, site.shown_ctor_args or site.ctor_args))])
            if changing is not None:
                return changing
        if kind == "series_length" and not self._ta_series_length_admits(
                site, refused, simple, bound):
            return {"kind": "refused", "refused": refused, "simple": simple}
        if not refused:
            return None
        return {"kind": kind, "refused": refused, "simple": simple, "family": family}

    def _ta_series_length_admits(self, site: "TACallSite", refused: list,
                                 simple: dict, bound) -> bool:
        """Whether the series class of ``site``'s function
        (``_TA_SERIES_LENGTH_CLASSES``) takes its constructor arguments: the
        call spells as many of them as the class has an overload for, and
        TradingView is known to take a series for each one that the script
        shows to vary by bar (``parameter_qualifier``)."""
        row = self._TA_SERIES_LENGTH_CLASSES.get(site.class_name)
        if row is None:
            return False
        required, optional, per_call = row[2], row[3], len(row[4])
        if not required <= len(site.ctor_args) - per_call <= required + optional:
            return False
        return all(
            simple[pos] is not None or pos >= len(bound)
            or not self._ta_period_is_series(bound[pos])
            or self._ta_parameter_qualifier(
                site, getattr(self._ta_ctor_param(site, pos), "name", None)) == "series"
            for pos in refused)

    def _ta_loop_members(self, instances=None, targets=None) -> set[str]:
        """TA storage a loop can step repeatedly, including in its header: the
        end of a ``for`` and the condition of a ``while`` are read on every
        pass, the start, the step and the list of a ``for`` once, on entry.

        Follow the same resolved variants as ``_build_func_instances``. Two
        variants can share a call node but step different members. Visit each
        variant at most once per loop context, even in a diamond of helpers.
        Without stateful callables only the chart can own TA state.
        """
        members: set[str] = set()
        if not self.ctx.ta_call_sites:
            return members
        entered = set()

        def visit_defaults(call, names, defaults, instance, in_loop):
            bound = _bind_kwargs_aligned(call.args, call.kwargs, names)
            owner = instance["name"] if instance else None
            for index, default in enumerate(defaults):
                if default is None or (index < len(bound) and bound[index] is not None):
                    continue
                key = (id(default), owner, in_loop)
                if key not in entered:
                    entered.add(key)
                    pending.append((default, instance, in_loop))

        pending = [(self.ctx.ast, None, False)]
        while pending:
            node, parent, in_loop = pending.pop()
            if self._budget is not None:
                self._budget.check(node.loc, Phase.CODEGEN)
            if isinstance(node, (FuncDef, MethodDef, TypeDecl)):
                continue
            once = ((node.start, node.step) if isinstance(node, ForStmt)
                    else (node.iterable,) if isinstance(node, ForInStmt) else ())
            repeats = in_loop or isinstance(node, (ForStmt, ForInStmt, WhileStmt))
            pending.extend(
                (child, parent, in_loop if any(child is part for part in once) else repeats)
                for child in syntax_children(node))
            # A call, or a variable such as ``ta.obv``.
            site = self._get_ta_site(node)
            if site is not None:
                if in_loop:
                    remap = parent["ta_remap"] if parent is not None else {}
                    members.add(remap.get(site.member_name, site.member_name))
                continue
            if not isinstance(node, FuncCall):
                continue

            # Defaults live on declarations, outside the call's syntax children.
            function, namespace = self._resolve_callee(node.callee)
            if function == "new" and namespace in self._udt_defs:
                fields = self._udt_defs[namespace]
                visit_defaults(node, [f.name for f in fields], (f.default for f in fields),
                               parent, in_loop)
                continue
            if targets is None:
                continue
            for target in targets(node, parent):
                instance = instances.get(target)
                if instance is None:
                    continue
                info = self._func_info_map[instance["fname"]]
                body = info.node
                if body is None:
                    continue
                defaults = (body.annotations or {}).get("param_defaults", ())
                if defaults:
                    start = 1 if info.is_udt_method else 0
                    visit_defaults(node, body.params[start:], defaults[start:], instance, in_loop)
                if (target, in_loop) not in entered:
                    entered.add((target, in_loop))
                    pending.extend((stmt, instance, in_loop) for stmt in body.body)
        return members

    # TradingView brings an indicator forward once a bar, by the last call
    # that ran: each pass of a loop starts again from what the bar before
    # left. These functions are the exceptions. Each is RECORDED on
    # TradingView, on a chart and in a request: every call moves its count or
    # its window on, as a ``var`` does. ta.valuewhen notes one occurrence for
    # each call, ta.rising and ta.falling count the calls in a row, and the
    # two percentiles take each call's value into their window. ``fixnan`` is
    # one more, without a class of its own (``_visit_fixnan``).
    _TA_COUNTS_EVERY_CALL_CLASSES = frozenset({
        "ta::ValueWhen", "ta::Rising", "ta::Falling",
        "ta::PercentileLinearInterpolation", "ta::PercentileNearestRank",
    })

    # Every other call and variable keeps one sample per bar per call site. A
    # loop can run it several times on a bar (``_ta_loop_members``), and the
    # execution's new-bar flag stays true on every pass. TradingView's window
    # holds one sample for each bar the call ran on, the input of that bar's
    # LAST call: a loop of one, two or three calls of ``ta.sma(close + i, 3)``
    # per bar answers the mean of the last three bars' last inputs, never
    # that of the last three calls. Such a site owns a bar marker beside its
    # member (``_ta_bar_marker``): the first call on a bar opens the bar's
    # sample with compute(), and every later call on that bar replaces it
    # with recompute(), as a recalculation of the bar already does. The
    # constant-length form, the first-call form and the per-bar-length form
    # of a call take the same arguments in both methods, so one rule serves
    # the three. A call no loop reaches runs once on a bar and keeps its
    # lowering, byte for byte. A variable that the start of the bar moves
    # (``_emit_ta_variables``) has the marker too: its reads come second.
    def _ta_keeps_one_sample_per_bar(self, site: "TACallSite") -> bool:
        """Whether a bar can run ``site``'s chart call or variable more than
        once (``_ta_loop_members``, ``_ta_variables``) and its function does
        not count every call (``_TA_COUNTS_EVERY_CALL_CLASSES``)."""
        return ((site.member_name in self._loop_ta_members
                 or site.member_name in self._ta_variables)
                and site.class_name not in self._TA_COUNTS_EVERY_CALL_CLASSES)

    def _ta_bar_marker(self, member: str) -> str:
        """The class member that holds the bar of ``member``'s open sample
        (-1 before the first call of a run), allocated once against the
        authored spellings."""
        markers = self.__dict__.setdefault("_ta_bar_marker_names", {})
        marker = markers.get(member)
        if marker is None:
            used = self.__dict__.setdefault(
                "_ta_bar_marker_used", set(getattr(self, "_safe_name_occupied", ())))
            marker = markers[member] = self._allocate_generated_cpp_name(
                f"_pf_ta_bar{member}", used)
        return marker

    def _ta_step_cpp(self, member: str, compute_args: str) -> str:
        """The one step of an indicator on the chart, a call's or a
        variable's. ``member`` is the member it steps (``_ta_member_name``),
        so a call site's copy has its own marker when it keeps one sample per
        bar (``_ta_keeps_one_sample_per_bar``), the one its declaration was
        given."""
        opens = "history_advances_new_bar()"
        compute = f"{member}.compute({compute_args})"
        owner = self._ta_site_by_member().get(member)
        if owner is not None and self._ta_keeps_one_sample_per_bar(owner):
            marker = self._ta_bar_marker(member)
            opens = f"{opens} && {marker} != bar_index_"
            compute = f"({marker} = bar_index_, {compute})"
        return f"({opens} ? {compute} : {member}.recompute({compute_args}))"

    def _ta_variable_cpp(self, name: str, site: "TACallSite") -> str:
        """One step of ``site``, a read of the variable ``ta.<name>``. Its
        inputs are the prices of the bar."""
        if name == "vwap":
            # The same tail as TA_IMPLICIT_APPEND["vwap"]: the symbol clock
            # keys the Daily anchor reset. The variable is the VWAP of hlc3
            # (Pine v6 reference; on a recorded daily stock chart
            # TradingView's read equals hlc3), never of the close.
            hlc3 = "((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0)"
            args = (
                f"{hlc3}, current_bar_.volume, current_bar_.timestamp"
                " PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session)"
            )
        else:
            args = TA_IMPLICIT_COMPUTE_FULL[name]
        return self._ta_step_cpp(self._ta_member_name(site), args)

    def _emit_ta_variables(self, lines: list[str]) -> None:
        """Move, at the start of the bar, each variable such as ``ta.obv``
        whose read a bar can leave out. TradingView works these variables out
        on every bar, wherever the script reads them
        (tests/fixtures/call_memory)."""
        for site in self._ta_variables.values():
            lines.append(f"        {self._ta_variable_cpp(site.node.member, site)};")

    def _ta_series_length_rows(self) -> list[tuple]:
        """The rows of ``_TA_SERIES_LENGTH_CLASSES`` a live chart site or a
        request.security copy is lowered to, in the table's order: their
        headers are included
        (``_ta_pine_layer_include_lines``, codegen/emit_top.py). The plans
        are read without reporting a refusal, which stays with the first
        caller that needs the plan (``_ta_dynamic_plan``,
        ``_ta_security_plan``)."""
        dead = getattr(self, "_dead_ta_indices", set())
        lowered = set()
        for index, site in enumerate(self.ctx.ta_call_sites):
            if index in dead:
                continue
            plan = self._ta_cached_plan(site)
            if plan is not None and plan["kind"] == "series_length":
                lowered.add(site.class_name)
        for info in self._security_eval_info:
            for index, variants in (info.get("ta_variants") or {}).items():
                site = self.ctx.ta_call_sites[index]
                for variant in variants:
                    try:
                        plan = self._ta_security_plan(
                            info["sec_id"], site, variant.get("binding_stack", ()))
                    except CompileError:
                        # Reported where the copy is declared.
                        continue
                    if plan is not None and plan["kind"] == "series_length":
                        lowered.add(site.class_name)
        return [
            row for class_name, row in self._TA_SERIES_LENGTH_CLASSES.items()
            if class_name in lowered
        ]

    def _ta_security_plan(self, sec_id: int, site: "TACallSite",
                          helper_binding_stack=None) -> dict | None:
        """The lowering of the request.security copy of ``site`` that
        ``sec_id`` evaluates through ``helper_binding_stack`` (the variant
        key), or None (the constructor / runtime-reset path, whose guards
        report a length they cannot take). A copy reached through a helper
        call is planned from the arguments that call binds. A direct read
        uses the TA site of the specialized request itself."""
        # A copy's own stack brings the key that its call has there.
        stack = helper_binding_stack or ()
        key = (sec_id, id(site), self._security_binding_stack_signature(stack))
        cache = self.__dict__.setdefault("_ta_security_plan_cache", {})
        if key not in cache:
            try:
                plan = self._build_ta_security_plan(sec_id, site, stack)
            except CompileError as error:
                # A method that asks for this length stays on the chart: its
                # copy is declared and never computed.
                if (getattr(error, "limit", False)
                        or not self._security_refuse_method(sec_id, stack, error)):
                    raise
                plan = None
            if plan is not None and key in self._security_ta_literals:
                # Another slot needs per-call evaluation. Keep the literals
                # of this copy even when the chart has a different plan.
                plan["ctor_literals"] = self._security_ta_literals[key]
            cache[key] = plan
        return cache[key]

    def _build_ta_security_plan(self, sec_id: int, site: "TACallSite",
                                stack: tuple) -> dict | None:
        key = (sec_id, id(site), self._security_binding_stack_signature(stack))
        if not stack:
            plan = self._ta_dynamic_plan(site)
            self._refuse_shared_security_ta_lengths(sec_id, site)
            later = self._security_later_lengths.get(key)
            if later:
                # The evaluator can't read these where the request runs.
                plan = self._build_ta_dynamic_plan(site, final=later)
                if plan is not None and plan["kind"] == "refused":
                    self._refuse_requested_length(site, *next(iter(later.items())))
            if plan is None and (later or self._ta_dynamic_refusal(site) is None):
                reset = self._ta_reset_args(
                    site, *self._security_ta_ctor_args_for_variant(sec_id, site, ()))
                own = {pos: text for pos, text in reset.items()
                       if self._ta_reads_the_symbol(text)}
                if own:
                    plan = self._ta_plan_for(site, list(own), own, getattr(
                        site, "_bound_ctor_nodes", site.ctor_nodes))
            if plan is None:
                return None
            return {**plan, "site": site, "sec_id": sec_id,
                    "fixed": self._security_fixed_ctor_args(sec_id, site, ())}
        if not site.ctor_args:
            return None
        nodes = self._security_ta_ctor_arg_nodes(site)
        ctor_args, stability = self._security_ta_ctor_args_for_variant(
            sec_id, site, stack, per_call=True)
        if stability is None or len(nodes) != len(ctor_args):
            if self._ta_dynamic_plan(site) is not None:
                self._codegen_error(
                    site.node,
                    f"Unsupported requested-context TA constructor for "
                    f"{site.class_name}: PineForge cannot bind the helper "
                    "call's arguments to its constructor arguments.",
                    hint="Call the ta.* function directly inside request.security().",
                )
            return None
        bound = [self._security_helper_bound_ast(node, stack) for node in nodes]
        fixed = self._security_fixed_ctor_args(sec_id, site, stack)
        read = {pos for pos, literal in self._security_ta_literals.get(key, {}).items()
                if not literal}
        reset = self._ta_reset_args(site, ctor_args, stability)
        own = {pos for pos, text in reset.items()
               if self._ta_reads_the_symbol(text)
               or (pos in fixed and not self._expr_is_stable(bound[pos])
                   and self._ta_call_checks_length(site, pos))}
        # The positions that the call reads itself, those that read the
        # symbol, the worked-out lengths that only the call checks (as on the
        # chart, not those made of inputs and ``timeframe.*``), and those
        # the runtime-reset path would refuse
        # (``_collect_ta_runtime_resets``); none -> that path, unchanged.
        refused = [
            pos for pos, arg in enumerate(ctor_args)
            if pos in read or pos in own or (
                pos not in reset
                and not self._is_compile_time_value(self._resolve_ta_ctor_arg(arg)))
        ]
        if not refused and site.class_name != "ta::Supertrend":
            return None
        bound_simple = {
            pos: (self._ta_read_by_the_call(node) if pos in read
                  else reset[pos] if pos in own
                  else self._simple_ta_arg_cpp_node(node) or reset.get(pos))
            for pos, node in enumerate(bound) if refused
        }
        plan = self._ta_plan_for(
            site, refused, {pos: bound_simple.get(pos) for pos in refused}, bound)
        if plan is None:
            return None
        if plan["kind"] == "refused":
            if "series_period" in plan:
                self._refuse_ta_period(site, plan["series_period"])
            forced = [pos for pos in plan["refused"] if pos in reset and pos not in own]
            if forced:
                # The reset would take the final value of a name that the
                # call has to read on its own line.
                pos = forced[0]
                self._refuse_security_ta_ctor_arg(site, pos, ctor_args[pos], nodes[pos], stack)
            return None
        if plan["kind"] == "first_call":
            # The constructor takes these as they are, and checks none of them.
            bound_simple.update({
                pos: self._security_int_ctor_cpp(sec_id, site, pos, cpp, stack)
                for pos, cpp in bound_simple.items() if cpp and pos not in refused})
        return {**plan, "site": site, "sec_id": sec_id, "bound_simple": bound_simple,
                "fixed": fixed}

    def _refuse_security_ta_ctor_arg(self, site: "TACallSite", pos: int, cpp: str,
                                     node, stack) -> None:
        """Refuse a requested-context TA constructor argument the evaluator
        cannot size the object from, naming it. One that reads a helper's
        ``var``, array, matrix or map (or a local an if arm or a history read
        makes a value of each requested bar) is named in Pine, with the local."""
        shown, reason = cpp, ""
        state = self._security_helper_state_reads(node, stack) if node is not None else []
        if state:
            shown = self._quote(node) or cpp
            reason = (
                f": it reads {', '.join(repr(name) for name in state)}, a helper "
                "local holding a value of each requested bar, and this argument "
                "takes one value for the whole run"
            )
        self._codegen_error(
            site.node,
            f"Unsupported requested-context TA constructor "
            f"{'flag' if self._ta_ctor_arg_is_bool(site, pos) else 'length'} "
            f"'{shown}' for {site.class_name}: the "
            f"helper-bound expression is not a stable per-run scalar{reason}.",
            hint=("Use a literal, an input.*() value, timeframe.* metadata, "
                  "or arithmetic over those for TA lengths."),
        )

    def _security_call_item(self, sec_id: int) -> dict:
        for item in self._security_calls:
            if item["sec_id"] == sec_id:
                return item
        return {}

    def _refuse_shared_security_ta_lengths(self, sec_id: int, site: "TACallSite") -> None:
        """Calls sharing an evaluator must agree on its length. A refusal
        retries translation with ``security_contexts.PayloadNames``."""
        item = self._security_call_item(sec_id)
        containing = item.get("containing_func") or ""
        if not containing:
            return
        dead = getattr(self, "_dead_ta_indices", set())
        # A length is the same one under any name: compare the texts that
        # the objects are built from.
        spellings = sorted({
            tuple(self._runtime_ctor_arg_for_reset(arg) or self._resolve_ta_ctor_arg(arg)
                  for arg in other.ctor_args): ", ".join(other.ctor_args)
            for index, other in enumerate(self.ctx.ta_call_sites)
            if other.node is site.node and index not in dead
        }.values())
        if len(spellings) > 1:
            self._codegen_error(
                site.node,
                f"Unsupported TA constructor length for {site.class_name} "
                f"inside request.security in '{containing}': its call sites "
                f"pass different lengths ({' / '.join(spellings)}), and one "
                "requested-context evaluator serves them all.",
                hint=("Call request.security() at each call site, or pass "
                      "the same length from every call."),
            )

    _TF_EXPR_ATOM = re.compile(r'"[^"\\]*"|\w+')

    def _ta_payload_timeframe(self, sec_id: int) -> str:
        """The timeframe of a request, spelled so that it can stand for ``script_tf_``."""
        tf = self._security_timeframe_expr(sec_id)
        return tf if self._TF_EXPR_ATOM.fullmatch(tf) else f"({tf})"

    def _ta_payload_cpp(self, cpp: str, sec_id: int) -> str:
        """``cpp`` (a length rendered for the chart) evaluated in the
        request.security context ``sec_id``: ``timeframe.*`` reads that
        context's timeframe, as ``_build_security_timeframe_member`` lowers
        it for the rest of the payload."""
        if "script_tf_" not in cpp:
            return cpp
        tf = self._ta_payload_timeframe(sec_id)
        # String literals are left alone.
        parts = re.split(r'("(?:\\.|[^"\\])*")', cpp)
        return "".join(
            part if index % 2 else re.sub(r"\bscript_tf_\b", lambda _m: tf, part)
            for index, part in enumerate(parts)
        )

    # Analyzer class identities also select signature/result/implicit-OHLC
    # rules. Keep those identities and map the concrete execution type only
    # at emission. Two tables do it, with the same header column: this one,
    # a row for every class identity whose fixed object is
    # built from the engine's Pine source layer (every other family keeps the
    # kernel class its identity names), and ``_TA_SERIES_LENGTH_CLASSES``
    # below it, the type of a site whose length the script computes per bar.
    #
    #     class identity: (emitted type, header, checked)
    #
    # * emitted type: what every declaration, reset and factory of a site
    #   spells (``_ta_fixed_cpp_type``). It takes the constructor arguments
    #   and has the ``compute``, ``recompute`` and ``observe_owned_storage``
    #   of the kernel class, so a site changes its type and nothing else.
    # * header: the engine header that declares the type, named by its key in
    #   ``_TA_PINE_LAYER_INCLUDES`` (codegen/emit_top.py, which owns the
    #   include lines the generated-C++ allowlist's table lists).
    # * checked: the type checks an argument on the call's first execution
    #   and can stop the run there, so a replay that reaches it keeps the
    #   invalid-argument handler (``_ta_fixed_type_is_checked``).
    _TA_LENGTH_HEADER = "pine_ta_length"
    _TA_FLAT_RANGE_HEADER = "pine_ta_flat_range"
    _TA_CCI_HEADER = "pine_ta_cci"
    _TA_PINE_LAYER_CLASSES = {
        # The EMA family checks its lengths. The Keltner shims retain their
        # existing seeding scope and wrap PineKc/PineKcw.
        "ta::EMA": ("pineforge::source::PineEma", _TA_LENGTH_HEADER, True),
        "ta::TSI": ("pineforge::source::PineTsi", _TA_LENGTH_HEADER, True),
        # ta.supertrend with a constant or input factor and ATR period keeps
        # its constructor, reset and precalculation cadence on
        # PineFixedSupertrend, which makes on the call's first execution the
        # argument check PineSupertrend makes for a factor that is not a
        # constant (a factor of zero or less, or an ATR period of zero or
        # less or na, stops the run there) and otherwise delegates to
        # ta::Supertrend.
        "ta::Supertrend": (
            "pineforge::source::PineFixedSupertrend", _TA_LENGTH_HEADER, True,
        ),
        "ta::MACD": ("pineforge::source::PineMacd", _TA_LENGTH_HEADER, True),
        "_PFKC": ("_PFKC", _TA_LENGTH_HEADER, True),
        "_PFKCW": ("_PFKCW", _TA_LENGTH_HEADER, True),
        # TradingView's ta.mom and ta.roc read ``source[length]`` by bar
        # position: a bar whose source is na keeps its place, and the call is
        # na when either end is na. ta::Mom and ta::ROC count present samples
        # instead, so the Pine call is built from the engine's Pine-layer
        # objects, which keep one slot per call. They take the same
        # constructor argument and never stop a run, so they are not checked:
        # precalculation needs no handler.
        "ta::Mom": (
            "pineforge::source::PineMom", _TA_LENGTH_HEADER, False,
        ),
        "ta::ROC": (
            "pineforge::source::PineRoc", _TA_LENGTH_HEADER, False,
        ),
        # TradingView's ta.vwma is ``ta.sma(source * volume, length) /
        # ta.sma(volume, length)``, and each of the two averages skips an na
        # input on its own: a bar whose source is na still enters the volume
        # average, and the call answers the held product average over it.
        # ta::VWMA keeps complete (source, volume) pairs instead and answers
        # na on such a bar, so the Pine call is built from the engine's
        # Pine-layer object PineVwma, through its checked fixed-length form
        # (the fixed-length rows at the end of this table).
        "ta::VWMA": (
            "pineforge::source::PineFixedVwma", _TA_LENGTH_HEADER, True,
        ),
        # TradingView's ta.iii and ta.wvad divide by the bar's range and are
        # na on a bar whose high equals its low, where ta::III and ta::WVAD
        # answer 0. The Pine variables are built from the engine's flat-range
        # objects, which have a header of their own. They take no constructor
        # argument and never stop a run either.
        "ta::III": (
            "pineforge::source::PineIii", _TA_FLAT_RANGE_HEADER, False,
        ),
        "ta::WVAD": (
            "pineforge::source::PineWvad", _TA_FLAT_RANGE_HEADER, False,
        ),
        # Built-ins whose Pine rule differs from the kernel class's own on a
        # few bars. Each Pine-layer type wraps its kernel class: ta.sar
        # compares prices as a Pine relational does, so two values within
        # 1e-10 read as equal; ta.dmi keeps both directional indices on a bar
        # whose averaged true range is zero, and ADX takes its step there;
        # ta.mfi has its first value on bar ``length - 1``; ta.rci is na
        # through bar ``length - 1``; ta.cci answers 0 on a window whose mean
        # deviation is zero within 1e-10 (PineCci has a header of its own).
        # PineSar, PineRci and PineCci check no argument and never stop a
        # run. ta.dmi and ta.mfi are built from PineDmiReference and PineMfi
        # through their checked fixed-length forms (the rows at the end of
        # this table).
        "ta::SAR": (
            "pineforge::source::PineSar", _TA_LENGTH_HEADER, False,
        ),
        "ta::DMI": (
            "pineforge::source::PineFixedDmi", _TA_LENGTH_HEADER, True,
        ),
        "ta::MFI": (
            "pineforge::source::PineFixedMfi", _TA_LENGTH_HEADER, True,
        ),
        "ta::RCI": (
            "pineforge::source::PineRci", _TA_LENGTH_HEADER, False,
        ),
        "ta::CCI": (
            "pineforge::source::PineCci", _TA_CCI_HEADER, False,
        ),
        # Checked fixed-length types. TradingView compiles each of these
        # calls with a constant or an input length of zero or less and stops
        # the run on the bar where the call first executes ("Invalid value of
        # the 'length' argument (0) in the 'sma' function. It must be > 0.").
        # The classes a fixed call was built with hold no such rule: for a
        # length of zero most answer na on every bar, PineMfi answers 100,
        # and ta::SMA and the two windows of PineVwma read a window they do
        # not have. Each type below stores the length (its constructor never
        # stops a run, so a call the script never reaches stops nothing),
        # makes on the call's first execution the check a simple length gets
        # (``simple_ta_length``, which words the text as TradingView does for
        # the call), and then builds the type it wraps, whose values a valid
        # length keeps: the kernel class of the identity for the rows
        # here, and the Pine-layer type of the call for ta.vwma (PineVwma),
        # ta.dmi (PineDmiReference, both lengths, diLength first) and ta.mfi
        # (PineMfi) in the rows above. A site whose length is read at the
        # call's own line is a FirstCallBound of the same type.
        "ta::RMA": (
            "pineforge::source::PineFixedRma", _TA_LENGTH_HEADER, True,
        ),
        "ta::SMA": (
            "pineforge::source::PineFixedSma", _TA_LENGTH_HEADER, True,
        ),
        "ta::RSI": (
            "pineforge::source::PineFixedRsi", _TA_LENGTH_HEADER, True,
        ),
        "ta::ATR": (
            "pineforge::source::PineFixedAtr", _TA_LENGTH_HEADER, True,
        ),
        "ta::HMA": (
            "pineforge::source::PineFixedHma", _TA_LENGTH_HEADER, True,
        ),
        "ta::Highest": (
            "pineforge::source::PineFixedHighest", _TA_LENGTH_HEADER, True,
        ),
        "ta::Lowest": (
            "pineforge::source::PineFixedLowest", _TA_LENGTH_HEADER, True,
        ),
        "ta::HighestBars": (
            "pineforge::source::PineFixedHighestBars", _TA_LENGTH_HEADER, True,
        ),
        "ta::LowestBars": (
            "pineforge::source::PineFixedLowestBars", _TA_LENGTH_HEADER, True,
        ),
        "ta::Range": (
            "pineforge::source::PineFixedRange", _TA_LENGTH_HEADER, True,
        ),
        "ta::Stoch": (
            "pineforge::source::PineFixedStoch", _TA_LENGTH_HEADER, True,
        ),
        "ta::WPR": (
            "pineforge::source::PineFixedWpr", _TA_LENGTH_HEADER, True,
        ),
        "ta::Linreg": (
            "pineforge::source::PineFixedLinreg", _TA_LENGTH_HEADER, True,
        ),
        "ta::PercentRank": (
            "pineforge::source::PineFixedPercentrank", _TA_LENGTH_HEADER, True,
        ),
        "math::Sum": (
            "pineforge::source::PineFixedMathSum", _TA_LENGTH_HEADER, True,
        ),
        # These three keep their other constructor arguments beside the length.
        "ta::ALMA": (
            "pineforge::source::PineFixedAlma", _TA_LENGTH_HEADER, True,
        ),
        "ta::StdDev": (
            "pineforge::source::PineFixedStdev", _TA_LENGTH_HEADER, True,
        ),
        "ta::Variance": (
            "pineforge::source::PineFixedVariance", _TA_LENGTH_HEADER, True,
        ),
        # The two percentiles also check the percentage, on every call: outside
        # 0 to 100 it stops the run.
        "ta::PercentileNearestRank": (
            "pineforge::source::PineFixedPercentileNearest",
            _TA_LENGTH_HEADER, True,
        ),
        "ta::PercentileLinearInterpolation": (
            "pineforge::source::PineFixedPercentileLinear",
            _TA_LENGTH_HEADER, True,
        ),
    }

    # The window functions TradingView compiles with a per-bar length, by the
    # analyzer's class identity of the site.
    #
    #     class identity: (series type, header, required, optional, per call)
    #
    # * series type: what the member of a site with a per-bar length is
    #   declared with (``_ta_plan_cpp_type``, plan kind ``series_length``).
    #   Every engine class has the shape of ``pineforge::source::SeriesSma``:
    #   it is default-constructed, and ``compute`` / ``recompute`` take the
    #   arguments the fixed class's ``compute`` takes, then the fixed class's
    #   other constructor arguments in constructor (Pine) order, then the
    #   per-call values LAST -- the length, both strengths of a pivot, or the
    #   stdev multiplier of ta.vwap's bands.
    # * header: as in the table above.
    # * required, optional: how many of the fixed class's other constructor
    #   arguments a call must spell and may spell. The engine class has an
    #   overload without each optional one (the ``floor`` of ta.alma, the
    #   ``biased`` of ta.stdev and ta.variance) and applies its default.
    # * per call: the Pine names of the constructor arguments that are the
    #   per-call values, the fixed class's first ones in constructor order.
    #   One that the fixed class's ``compute`` takes already, the length of
    #   ta.change, goes over once.
    #
    # Where the fixed object of a function is a Pine-layer type of the table
    # above, its series class answers by the same Pine rule (the engine
    # headers state each): SeriesVwma is PineVwma's two separate averages,
    # SeriesMom and SeriesRoc count ``source[length]`` by position as PineMom
    # and PineRoc do, SeriesMfi has PineMfi's first value and SeriesCci is 0
    # on a flat window as PineCci is.
    _TA_SERIES_MA_HEADER = "pine_ta_series_ma"
    _TA_SERIES_STATS_HEADER = "pine_ta_series_stats"
    _TA_SERIES_OSC_HEADER = "pine_ta_series_osc"
    _TA_SERIES_LENGTH_CLASSES = {
        "ta::Highest": (
            "pineforge::source::SeriesHighest", _TA_LENGTH_HEADER,
            0, 0, ("length",),
        ),
        "ta::Lowest": (
            "pineforge::source::SeriesLowest", _TA_LENGTH_HEADER,
            0, 0, ("length",),
        ),
        "ta::HighestBars": (
            "pineforge::source::SeriesHighestBars", _TA_LENGTH_HEADER,
            0, 0, ("length",),
        ),
        "ta::LowestBars": (
            "pineforge::source::SeriesLowestBars", _TA_LENGTH_HEADER,
            0, 0, ("length",),
        ),
        "ta::SMA": ("_PFSeriesSma", _TA_LENGTH_HEADER, 0, 0, ("length",)),
        "ta::WMA": (
            "pineforge::source::SeriesWma", _TA_SERIES_MA_HEADER,
            0, 0, ("length",),
        ),
        "ta::VWMA": (
            "pineforge::source::SeriesVwma", _TA_SERIES_MA_HEADER,
            0, 0, ("length",),
        ),
        # offset and sigma, then floor.
        "ta::ALMA": (
            "pineforge::source::SeriesAlma", _TA_SERIES_MA_HEADER,
            2, 1, ("length",),
        ),
        "ta::Linreg": (
            "pineforge::source::SeriesLinreg", _TA_SERIES_MA_HEADER,
            0, 0, ("length",),
        ),
        # mult.
        "ta::BB": (
            "pineforge::source::SeriesBb", _TA_SERIES_MA_HEADER,
            1, 0, ("length",),
        ),
        "ta::BBW": (
            "pineforge::source::SeriesBbw", _TA_SERIES_MA_HEADER,
            1, 0, ("length",),
        ),
        # The per-call value is the stdev multiplier: the omitted-anchor
        # form, then the form with an anchor argument. One engine class takes
        # both, the multiplier last after either form's compute() arguments.
        "ta::VWAPBands": (
            "pineforge::source::SeriesVwapBands", _TA_SERIES_MA_HEADER,
            0, 0, ("stdev_mult",),
        ),
        "_PFAnchoredVWAPBands": (
            "pineforge::source::SeriesVwapBands", _TA_SERIES_MA_HEADER,
            0, 0, ("stdev_mult",),
        ),
        # biased.
        "ta::StdDev": (
            "pineforge::source::SeriesStdev", _TA_SERIES_STATS_HEADER,
            0, 1, ("length",),
        ),
        "ta::Variance": (
            "pineforge::source::SeriesVariance", _TA_SERIES_STATS_HEADER,
            0, 1, ("length",),
        ),
        "ta::Dev": (
            "pineforge::source::SeriesDev", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::Range": (
            "pineforge::source::SeriesRange", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::Median": (
            "pineforge::source::SeriesMedian", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::Mode": (
            "pineforge::source::SeriesMode", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::PercentRank": (
            "pineforge::source::SeriesPercentrank", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::PercentileNearestRank": (
            "pineforge::source::SeriesPercentileNearest", _TA_LENGTH_HEADER,
            0, 0, ("length",),
        ),
        "ta::PercentileLinearInterpolation": (
            "pineforge::source::SeriesPercentileLinear", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::Correlation": (
            "pineforge::source::SeriesCorrelation", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "math::Sum": (
            "pineforge::source::SeriesMathSum", _TA_SERIES_STATS_HEADER,
            0, 0, ("length",),
        ),
        "ta::Stoch": (
            "pineforge::source::SeriesStoch", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::CCI": (
            "pineforge::source::SeriesCci", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::MFI": (
            "pineforge::source::SeriesMfi", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::Mom": (
            "pineforge::source::SeriesMom", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::Change": (
            "pineforge::source::SeriesChange", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::ROC": (
            "pineforge::source::SeriesRoc", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::CMO": (
            "pineforge::source::SeriesCmo", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::WPR": (
            "pineforge::source::SeriesWpr", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::COG": (
            "pineforge::source::SeriesCog", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::Rising": (
            "pineforge::source::SeriesRising", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::Falling": (
            "pineforge::source::SeriesFalling", _TA_SERIES_OSC_HEADER,
            0, 0, ("length",),
        ),
        "ta::PivotHigh": (
            "pineforge::source::SeriesPivotHigh", _TA_LENGTH_HEADER,
            0, 0, ("leftbars", "rightbars"),
        ),
        "ta::PivotLow": (
            "pineforge::source::SeriesPivotLow", _TA_LENGTH_HEADER,
            0, 0, ("leftbars", "rightbars"),
        ),
    }

    def _ta_fixed_cpp_type(self, site: "TACallSite") -> str:
        """The concrete fixed object used by declarations and every factory."""
        row = self._TA_PINE_LAYER_CLASSES.get(site.class_name)
        return site.class_name if row is None else row[0]

    def _ta_fixed_type_is_checked(self, site: "TACallSite") -> bool:
        """Whether the site's fixed object checks an argument on its first
        execution and can stop the run there (the ``checked`` column of
        ``_TA_PINE_LAYER_CLASSES``)."""
        row = self._TA_PINE_LAYER_CLASSES.get(site.class_name)
        return row is not None and row[2]

    def _ta_argument_is_a_length(self, site: "TACallSite", position: int) -> bool:
        """Whether a constructor argument is a length: a whole number that only
        the constructor gets and that doesn't count from zero
        (``_TA_NUMBERS_FROM_ZERO``)."""
        param = self._ta_ctor_param(site, position)
        given = self._ta_call_param_names(self._ta_site_function(site))
        return (param is not None and param.pine_type == PineType.INT
                and param.name not in (self._TA_NUMBERS_FROM_ZERO | given))

    def _ta_call_checks_length(self, site: "TACallSite", position: int) -> bool:
        """Whether a constructor argument is a length that the site's class
        takes as it is (``_ta_fixed_type_is_checked``). The call's first
        execution checks one that the script works out for the run
        (``simple_ta_length``)."""
        return (self._ta_argument_is_a_length(site, position)
                and not self._ta_fixed_type_is_checked(site))

    def _ta_plan_cpp_type(self, site: "TACallSite", plan: dict | None) -> str:
        """The type of a site's member. It depends on the function and on its
        lengths, never on the place the call is written in: on which bars the
        call moves is decided by the bars that reach it."""
        if plan is None:
            return self._ta_fixed_cpp_type(site)
        if plan["kind"] == "series_length":
            return self._TA_SERIES_LENGTH_CLASSES[plan.get("site", site).class_name][0]
        if plan["kind"] == "supertrend":
            return "pineforge::source::PineSupertrend"
        return f"pineforge::source::FirstCallBound<{self._ta_fixed_cpp_type(site)}>"

    def _ta_member_cpp_type(self, site: "TACallSite") -> str:
        """The C++ type a site's member is declared with."""
        return self._ta_plan_cpp_type(site, self._ta_dynamic_plan(site))

    def _ta_security_member_cpp_type(self, sec_id: int, site: "TACallSite",
                                     variant: dict) -> str:
        """The C++ type of one request.security copy of a site."""
        return self._ta_plan_cpp_type(
            site, self._ta_security_plan(sec_id, site, variant.get("binding_stack", ())))

    def _ta_uses_dynamic_lengths(self) -> bool:
        """Whether any live site or request.security copy takes the lowering
        above (the TU then includes its engine header)."""
        dead = getattr(self, "_dead_ta_indices", set())
        if any(
            self._ta_dynamic_plan(site) is not None
            for index, site in enumerate(self.ctx.ta_call_sites)
            if index not in dead
        ):
            return True
        return any(
            self._ta_security_plan(
                info["sec_id"], self.ctx.ta_call_sites[idx],
                variant.get("binding_stack", ())) is not None
            for info in self._security_eval_info
            for idx, variants in (info.get("ta_variants") or {}).items()
            for variant in variants
        )

    def _ta_ctor_param(self, site: "TACallSite", position: int):
        """The signature parameter a constructor argument binds (Param or None)."""
        from ..analyzer.tables import TA_MULTI_CTOR, TA_PERIOD_ARG
        from ..signatures import MATH_FUNCTIONS, TA_FUNCTIONS
        family = self._ta_site_function(site)
        if site.class_name in ("ta::VWAPBands", "_PFAnchoredVWAPBands"):
            # Both analyzer dispatches construct bands from stdev_mult only.
            indices = list(TA_MULTI_CTOR["vwap_anchored_bands"])
        elif family in TA_MULTI_CTOR:
            indices = list(TA_MULTI_CTOR[family])
            if family in ("pivothigh", "pivotlow") and len(site.ctor_args) == 2:
                indices = [1, 2]
        elif family in TA_PERIOD_ARG:
            indices = [TA_PERIOD_ARG[family]]
        else:
            return None
        # math.sum keeps its samples as a call of ta.* does.
        func = TA_FUNCTIONS.get(family) or MATH_FUNCTIONS.get(family)
        if func is None or position >= len(indices):
            return None
        widest = max(func.signatures, key=lambda sig: len(sig.params))
        index = indices[position]
        if index >= len(widest.params):
            return None
        return widest.params[index]

    @staticmethod
    def _ta_call_param_names(family: str) -> frozenset[str]:
        """The Pine names of the arguments that every call of ``ta.<family>``
        gives its class (``analyzer/tables.py::TA_COMPUTE_ARGS``). Where the
        constructor gets one of them too, the length of ta.change or the
        occurrence of ta.valuewhen, it only bounds what the class keeps: the
        class answers for the number itself, a zero and a missing one too."""
        from ..analyzer.tables import TA_COMPUTE_ARGS

        names = sigs.get_param_names("ta", family) or ()
        return frozenset(names[index] for index in TA_COMPUTE_ARGS.get(family, ())
                         if index < len(names))

    def _ta_dynamic_ctor_arg(self, site: "TACallSite", plan: dict, position: int,
                             render_node) -> str:
        """One constructor argument of a lowered site: a compile-time value, a
        runtime-reset expression, a value fixed before the first bar, a
        context-free simple expression, or the call site's own rendering, for
        an argument that the call reads itself (``""``) and for a series. A
        request.security
        copy reached through a helper call takes the argument that call
        binds (``ctor_args`` holds the first call site's); any request.security
        copy reads ``timeframe.*`` in its requested context."""
        if plan.get("sec_id") is None:
            set_up = self._ta_set_up_args(site)
            if position in set_up:
                return set_up[position][0]
        if position in plan.get("fixed", {}):
            value = plan["fixed"][position]
        elif position in plan.get("ctor_literals", {}):
            value = plan["ctor_literals"][position]
        elif "bound_simple" in plan:
            value = plan["bound_simple"].get(position)
        elif position in plan.get("refused", ()):
            # A refused position takes its context-free spelling, else (a
            # series one) the call site's rendering: never the reset path's
            # reading, which is that of the bar's end.
            value = plan["simple"].get(position)
        else:
            arg = site.ctor_args[position]
            # The live input first: a compile-time resolution of an input-backed
            # argument is only its default (the constructor's placeholder).
            # A chart call's written declaration takes the value it holds at
            # the call's line (``_ta_ctor_arg_at_line``).
            param = self._ta_ctor_param(site, position)
            pine_type = param.pine_type if param is not None else PineType.INT
            value = (self._ta_ctor_arg_at_line(self._ta_handed_ctor_args(site)[position])
                     if plan.get("sec_id") is None else None)
            if not value:
                # The other kinds hand every number to their call as it is.
                value = self._runtime_ctor_arg_for_reset(
                    arg, pine_type, plan["kind"] == "first_call"
                    and self._ta_ctor_takes_an_int(site, position))
            if value is None:
                resolved = self._resolve_ta_ctor_arg(arg)
                if self._is_compile_time_value(resolved):
                    value = resolved
            if value is None:
                value = plan["simple"].get(position)
        if not value:
            if site.ctor_nodes:
                node = site.ctor_nodes[position]
            else:
                # A bound-only multiplier can name a caller local. Recover
                # its parameter's expression in the executing scope instead.
                family = plan["family"]
                param = self._ta_ctor_param(site, position)
                names = sigs.get_param_names("ta", family)
                args = self._merge_ta_call_args(family, site.node)
                node = args[names.index(param.name)]
            text = render_node(node)
            value = text if value is None else f"({text})"
        elif plan.get("sec_id") is not None:
            value = self._ta_payload_cpp(value, plan["sec_id"])
        if self._ta_ctor_arg_is_bool(site, position):
            value = self._ta_ctor_bool_cpp(value)
        return value

    def _ta_dynamic_compute_args(self, site: "TACallSite", plan: dict, base_args: str,
                                 render_node) -> str:
        """The ``compute()`` / ``recompute()`` arguments of a lowered site."""
        kind = plan["kind"]
        site = plan.get("site", site)
        family = plan["family"]
        given = self._ta_call_param_names(family)
        if kind == "series_length":
            # The inputs are the call's own (``base_args``: what the fixed
            # class's compute() takes); then the fixed class's other
            # constructor arguments the call spells; then the per-call
            # values that are not among the inputs, the call site's bindings
            # read on every call (``_TA_SERIES_LENGTH_CLASSES``).
            if not base_args:
                raise AssertionError("series-length TA site must have compute arguments")
            values = [base_args]
            per_call = self._TA_SERIES_LENGTH_CLASSES[site.class_name][4]
            for position in range(len(per_call), len(site.ctor_args)):
                value = self._ta_dynamic_ctor_arg(site, plan, position, render_node)
                if (position in plan["refused"] and not plan["simple"].get(position)
                        and not self._ta_ctor_arg_is_bool(site, position)):
                    # A missing whole number stays missing where the class
                    # takes a number with decimals.
                    value = f"pineforge::source::ta_number({value})"
                values.append(value)
            for position, name in enumerate(per_call):
                if name not in given:
                    value = self._ta_dynamic_ctor_arg(site, plan, position, render_node)
                    values.append(f"pineforge::source::ta_number({value})")
            return ", ".join(values)
        if kind == "supertrend":
            factor = self._ta_dynamic_ctor_arg(site, plan, 0, render_node)
            period = self._ta_dynamic_ctor_arg(site, plan, 1, render_node)
            dynamic = (f"pineforge::source::ta_number({factor}), "
                       f"pineforge::source::ta_number({period})")
            return f"{dynamic}, {base_args}" if base_args else dynamic
        ctor = []
        for position in range(len(site.ctor_args)):
            value = self._ta_dynamic_ctor_arg(site, plan, position, render_node)
            param = self._ta_ctor_param(site, position)
            if (position in plan["refused"] and param is not None
                    and not self._ta_ctor_arg_is_bool(site, position)):
                if self._ta_argument_is_a_length(site, position):
                    value = (f'pineforge::source::simple_ta_length({value}, '
                             f'"{family}", "{param.name}")')
                elif param.pine_type == PineType.INT:
                    value = checked_int_length(value)
                elif not plan["simple"].get(position):
                    # Read where the call runs: a whole number that is
                    # missing there stays missing in a setting with decimals.
                    value = f"pineforge::source::ta_number({value})"
            ctor.append(value)
        make = f"[&]() {{ return {self._ta_fixed_cpp_type(site)}({', '.join(ctor)}); }}"
        return f"{make}, {base_args}" if base_args else make

    def _simple_ta_top_level_decls(self) -> dict:
        """Top-level plain declarations read as simple values: declared once,
        never reassigned, not ``var``/``varip``, not declared ``series``."""
        cached = self.__dict__.get("_simple_ta_decls_cache")
        if cached is not None:
            return cached
        counts: dict[str, int] = {}
        decls: dict[str, VarDecl] = {}
        for stmt in self.ctx.ast.body or []:
            if isinstance(stmt, VarDecl):
                counts[stmt.name] = counts.get(stmt.name, 0) + 1
                decls[stmt.name] = stmt
            elif isinstance(stmt, TupleAssign):
                for name in getattr(stmt, "names", []) or []:
                    counts[name] = counts.get(name, 0) + 2
        result = {
            name: decl for name, decl in decls.items()
            if counts.get(name) == 1 and (id(decl), name) not in self._writes_by_decl
            and not decl.is_var and not decl.is_varip and decl.value is not None
            and (decl.annotations or {}).get("qualifier") != "series"
        }
        self.__dict__["_simple_ta_decls_cache"] = result
        return result

    def _ta_identifier_reads_top_level(self, node: Identifier) -> bool:
        """Whether the length reads a script declaration, including keyword
        arguments and namespace spellings not visited by the type analyzer."""
        decl = self._ta_read_declaration(node)
        return (id(decl) in self._direct_program_var_decl_nodes
                or id(decl) in self._direct_program_tuple_decl_nodes)

    def _simple_ta_arg_ast(self, node, memo=None, depth: int = 0):
        """A context-free copy of ``node`` whose leaves are literals, inputs,
        ``syminfo.*`` / ``timeframe.*`` metadata and ``math`` constants
        combined by operators, ternaries, casts and pure ``math.*`` /
        ``str.*`` calls, top-level simple declarations expanded in place --
        a Pine simple value. None when any part may vary by bar, or when an
        identifier may be bound by a block, loop or callable rather than the
        top-level declaration (``_ta_identifier_reads_top_level``)."""
        if node is None or depth > 64:
            return None
        if memo is None:
            memo = BindingMemo()

        def part(child):
            return self._simple_ta_arg_ast(child, memo, depth + 1)

        if isinstance(node, (NumberLiteral, StringLiteral, BoolLiteral, NaLiteral)):
            return copy.deepcopy(node)
        if isinstance(node, Identifier):
            name = node.name
            if self._known_var_is_lexically_shadowed(name):
                return None
            if not self._ta_identifier_reads_top_level(node):
                return None
            # An input's name is its getter's text and a constant's its value.
            # Any other is written out from its declaration: its member has
            # no value before the chart's first bar, where a request can run.
            if name in self._input_var_to_call or (
                    name in self._known_vars and name not in self._input_backed_vars):
                return copy.deepcopy(node)
            decl = self._simple_ta_top_level_decls().get(name)
            if decl is None:
                return None
            # A deeper read has less room left for expansion. A cycle
            # gives no simple argument at any remaining depth.
            return memo.read((id(decl), depth), lambda: part(decl.value), binding=id(decl))
        if isinstance(node, MemberAccess):
            if not isinstance(node.object, Identifier):
                return None
            namespace = node.object.name
            if (namespace == "syminfo"
                    or (namespace == "timeframe" and node.member in self._TF_STABLE_MEMBERS)
                    or (namespace == "math" and node.member in self._MATH_STABLE_MEMBERS)):
                return copy.deepcopy(node)
            return None
        if isinstance(node, BinOp):
            left = part(node.left)
            right = part(node.right)
            if left is None or right is None:
                return None
            out = copy.copy(node)
            out.left, out.right = left, right
            return out
        if isinstance(node, UnaryOp):
            operand = part(node.operand)
            if operand is None:
                return None
            out = copy.copy(node)
            out.operand = operand
            return out
        if isinstance(node, Ternary):
            parts = [part(child) for child in (node.condition, node.true_val, node.false_val)]
            if any(part is None for part in parts):
                return None
            out = copy.copy(node)
            out.condition, out.true_val, out.false_val = parts
            return out
        if isinstance(node, FuncCall):
            func_name, namespace = self._resolve_callee(node.callee)
            if namespace == "input" or (namespace is None and func_name == "input"):
                return copy.deepcopy(node) if self._is_stable_inline_input(node) else None
            pure = (
                (namespace == "str" and func_name in self._SIMPLE_STR_FUNCS)
                or (namespace == "math" and func_name in self._MATH_STABLE_MEMBERS)
                or (namespace == "timeframe" and func_name in self._TF_STABLE_MEMBERS)
                or (namespace is None and func_name in ("int", "float", "bool", "string"))
            )
            if not pure:
                return None
            args = [part(arg) for arg in node.args]
            kwargs = {key: part(value) for key, value in (node.kwargs or {}).items()}
            if any(arg is None for arg in args) or any(v is None for v in kwargs.values()):
                return None
            out = copy.copy(node)
            out.callee = copy.deepcopy(node.callee)
            out.args = args
            out.kwargs = kwargs
            return out
        return None

    def _simple_ta_arg_cpp_node(self, node) -> str | None:
        """Context-free C++ for a bound argument, or None for a series."""
        expanded = self._simple_ta_arg_ast(node)
        if expanded is None:
            return None
        previous = self._reset_input_getter_mode
        self._reset_input_getter_mode = True
        try:
            rendered = setup_cpp(self, expanded)
        except Exception:
            rendered = None
        finally:
            self._reset_input_getter_mode = previous
        if rendered and "/* " not in rendered:
            return f"({rendered})"
        return None

    # ------------------------------------------------------------------
    # Compile-time-value predicate (paired with the runtime-reset chain
    # that still lives on CodeGen because it uses Python's expression
    # evaluator at codegen time).
    # ------------------------------------------------------------------

    @staticmethod
    def _is_compile_time_value(val: str) -> bool:
        """True if ``val`` is a literal that can be safely embedded in a TA ctor arg."""
        try:
            float(val)
            return True
        except ValueError:
            pass
        return val in (
            "true", "false", "0", "0.0",
            "na<double>()", "na<int>()", "na<int64_t>()", "na<bool>()",
        )
