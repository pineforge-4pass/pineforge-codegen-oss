"""Function-call dispatch visitors for the codegen.

``CallVisitor`` mixin holds the function-call dispatcher and the
per-namespace dispatch helpers (``strategy.*``, ``color.*``, ``str.*``,
``math.*``, ``fixnan``).

``_visit_func_call`` is the central entry point for any
:class:`FuncCall` AST node. It first handles UDT-method calls and
``obj.method(args)`` style receivers, then resolves the callee to a
``(func_name, namespace)`` pair and dispatches by namespace:

* ``strategy.*``  -> ``_visit_strategy_call`` (entry / exit / close /
  cancel / order / closedtrades.* / opentrades.* / convert_to_*).
* ``ta.*``        -> ``ta.tr`` is inlined; other sites resolve to the
  ``member.compute(...)`` / ``member.recompute(...)`` form via the
  ``TaSiteHelper``; ``ta.pivot_point_levels`` is a free function.
* ``input`` / ``input.*`` -> runtime ``get_input_*()`` getters via
  ``InputHelper``.
* ``str.*``       -> ``_visit_str_call`` (tostring / substring / format
  / format_time / replace + the ``STR_FUNC_MAP`` shortcuts).
* ``math.*``      -> ``_visit_math_call`` (round-to-mintick, todegrees /
  toradians, random, n-ary avg / max / min, ``MATH_FUNC_MAP``).
* ``color.*``     -> ``_visit_color_call`` (new / r / g / b / t / rgb /
  from_gradient).
* ``array.*`` / ``map.*`` / ``matrix.*`` -> functional and method-syntax
  forms, delegating to ``TypeInferer``'s ``_array_method_expr`` /
  ``_map_method_expr`` and the ``MATRIX_METHODS`` table.
* ``request.security``, ``ticker.*``, ``runtime.*``, ``log.*``,
  ``timeframe.*``, ``time`` / ``time_close`` / ``timestamp``, type
  casts ``int`` / ``float`` / ``bool`` / ``string``.
* UDT constructors (``TypeName.new(...)``) and copies.

Anything left over is treated as a generic user-defined or unknown
function call: the visitor merges kwargs by parameter name (using
``FuncInfo`` for user functions or the ``signatures`` registry for
intrinsics), passes ``Series<T>`` references for series-typed params,
and emits ``namespace::func(args)`` (or the per-call-site variant
``func_csN`` for functions cloned by the analyzer's call-site
splitter).

``_visit_fixnan`` allocates a fresh persistent state member each time
it is called (``_prev_fixnan_<n>``).

``_resolve_func_args`` is a small helper that merges positional args
and kwargs into a ``{param_name: arg_node}`` dict using the parameter
ordering from the ``signatures`` registry; used by
``_visit_strategy_call`` to resolve ``strategy.entry`` /
``strategy.exit`` / ... by keyword.

These visitors were extracted from ``base.py``'s ``CodeGen`` class as
step 10 of the codegen package refactor; behaviour is preserved
verbatim. The mixin owns no state of its own — it reads/writes only
attributes already established on the host class (``CodeGen``).

Mixin contract — host class must provide the following attributes
(all set by ``CodeGen.__init__`` or other mixins):

- ``self.ctx`` (``AnalyzerContext``): symbol table source. The
  visitors read ``ctx.series_vars`` (series-arg lowering),
  ``ctx.func_series_vars`` (per-function series-param indices),
  ``ctx.func_call_cs_map`` and ``ctx.func_call_site_counts``
  (per-call-site variant naming).
- ``self._var_names`` (``set[str]``): names declared at module scope;
  consulted by the ``obj.method`` receiver-detection branch.
- ``self._global_member_vars`` (``set[str]``): non-``var`` global
  declarations emitted as class members (same branch).
- ``self._current_func_param_types`` (``dict[str, ...]``): parameters
  of the function currently being emitted (treated as locals for the
  receiver guard).
- ``self._current_loop_vars`` (``set[str]``): for-in iterator names
  (also receivers of ``.method()`` calls).
- ``self._current_input_var_name`` (``str | None``): contextual var
  name used as the title-fallback for ``input(...)`` calls.
- ``self._array_vars`` / ``self._map_vars`` (``set[str]``) and
  ``self._matrix_specs`` (``dict[str, TypeSpec]``): collection-typed
  variables; gate the receiver-method branches in ``_visit_func_call``.
- ``self._udt_defs`` (``dict[str, list]``), ``self._udt_var_types``
  (``dict[str, str]``), ``self._udt_param_udt`` (``dict[str, str]``),
  ``self._udt_field_type_specs`` (``dict[str, dict[str, TypeSpec]]``):
  UDT type info for ``TypeName.new(...)`` constructors,
  ``TypeName.copy(...)``, and the ``obj.method()`` UDT-method dispatch.
- ``self._enum_member_strings`` (``dict[str, list[str]]``): enum -->
  display-string table; used by ``_visit_str_call`` to render
  ``str.tostring(member)`` as the field title rather than the int
  index.
- ``self._func_info_map`` (``dict[str, FuncInfo]``): user-defined
  function lookup; drives kwarg merging, UDT method dispatch, and the
  series-arg classification.
- ``self._func_names`` (``set[str]``): user-defined function names;
  controls when ``_func_safe_name`` is applied and when the
  per-call-site variant naming kicks in.
- ``self._security_calls`` (``list[dict]``): normalized
  ``request.security`` records; matched by ``expr_node`` identity to
  bind ``_req_sec_<id>`` result names.
- ``self._active_call_site_idx`` (``int | None``): set during
  per-call-site function emission; controls ``_csN`` variant naming
  for sub-function calls.
- ``self._active_var_remap`` (``dict[str, str]``): per-call-site
  rename map for cloned function-local var/series names; consulted by
  the series-arg lowering helper.
- ``self._fixnan_counter`` (``int``): monotonically incremented by
  ``_visit_fixnan`` to mint fresh ``_prev_fixnan_<n>`` member names.
- ``self._random_streams`` (``dict``): the places that draw with
  ``math.random``, on the chart (``None``) and in each request, filled
  by ``_random_draw``; ``base.py`` declares one stream for each.
- ``self._func_instances`` (``dict[str, dict]``): the copies of the
  script's functions, each with the calls that run it.

Sibling-mixin methods consumed via ``self``:

- ``NamingHelper`` (``codegen/helpers.py``): ``_safe_name``,
  ``_resolve_callee``, ``_func_safe_name``.
- ``TypeInferer`` (``codegen/types.py``): ``_type_spec_to_cpp``,
  ``_type_spec_from_expr``, ``_type_spec_from_hint_name``,
  ``_default_for_spec``, ``_array_method_expr``,
  ``_map_method_expr``, ``_array_spec_for_name``,
  ``_map_spec_for_name``.
- ``TaSiteHelper`` (``codegen/ta.py``): ``_get_ta_site``,
  ``_ta_member_name``, ``_ta_compute_args_for_site``.
- ``InputHelper`` (``codegen/input.py``): ``_is_input_call_by_name``,
  ``_get_input_default``, ``_get_input_title``,
  ``_input_type_to_getter``.
- ``TopLevelEmitter`` (``codegen/emit_top.py``):
  ``_emit_udt_method_cpp_name``.
- ``ExprVisitor`` (``codegen/visit_expr.py``): ``_visit_expr``.
- ``CodeGen.base``: ``_codegen_error``.

The mixin avoids importing from ``base.py`` to stay free of cycles;
all tables it needs come from ``codegen/tables.py``, AST classes from
``..ast_nodes``, and PineScript signatures from ``.. import signatures``.
"""

from __future__ import annotations

from functools import cached_property, partial

from . import graph_journal
from .map_keys import KEY_ARGUMENT

from ..ast_nodes import (
    ASTNode,
    Assignment,
    BinOp,
    BoolLiteral,
    ColorLiteral,
    ExprStmt,
    ForInStmt,
    ForStmt,
    FuncCall,
    FuncDef,
    Identifier,
    IfStmt,
    MemberAccess,
    MethodDef,
    NaLiteral,
    NumberLiteral,
    Subscript,
    Ternary,
    StringLiteral,
    VarDecl,
    WhileStmt,
)
from ..collection_history import history_annotation, literal_offset
from ..array_binding import array_arguments, bind_array_constructor_arguments
from ..binding_memo import BindingMemo
from ..block_locals import decl_key
from ..builtin_constants import CONSTANT_GROUPS
from ..diagnostic_codes import render_diagnostic
from ..drawing_all import drawing_all_kind
from ..errors import CompileError
from ..pine_spelling import expr_start, member_path, name_span
from ..external_requests import (
    ABSENT_REQUEST_FUNCS, NO_DATA_REQUEST_FUNCS, RECORDED_KEY_ANNOTATION, UNPINNED_ANNOTATION,
    request_stop_marker, unread_id,
)
from ..intrinsic_binding import (
    bind_intrinsic_arguments, signature_problem, signature_refusal, validate_intrinsic_keywords,
)
from ..library_inline import is_source_form
from ..limits import iter_ast_nodes, syntax_children
from ..loop_types import has_int_type
from ..reference_casts import na_reference_cast_kind
from ..request_objects import NOT_GIVEN_ANNOTATION
from ..requested_lines import written_payload
from ..security_contexts import (
    _request_name, _request_payload, bind_ticker_new, keeps_chart_id, resolve_ticker,
    ticker_symbol_arg,
)
from ..session_reads import exit_alert_texts, ignored_order_arguments
from ..symbols import (
    SCALAR_TYPE_NAMES,
    PineType,
    TypeSpec,
    method_receiver_type_name,
    public_cpp_type_name,
    public_type_name,
)
from ..analyzer.qualifiers import FixedValues
from ..analyzer.value_bindings import ValueBindings
from ..method_binding import (
    MethodBindError,
    _written_actuals,
    bind_function_defaults,
    bind_method_call,
    signature_from_callable,
)
from .. import signatures as sigs
from .color_constants import COLOR_PARAMETERS, color_arguments, literal_color_value
from .constant_values import ConstantResolver, constant_number
from .date_text import DATE_TEXT_NAME, settled_date_ms
from .drawing import (
    ALL_DRAWING_METHODS, DRAWING_METHODS_BY_TYPE, _DRAWING_METHOD_PARAMS,
)
from .helpers import (
    color_alpha_cast, compared_text, cpp_is_plain_read, evaluate_args_once,
    na_preserving_int_cast, pine_truth_cast,
)
from .id_sites import BUILTIN_NAMESPACES
from .memory_sites import _Script, note_list
from .run_stops import TEXT_UNIT_LIMIT, list_room, request_stop
from .settled_texts import date_texts, trims_a_fixed_text
from .timeframe_from_seconds import (
    TIMEFRAME_FROM_SECONDS_NAME, TIMEFRAME_SECONDS_NAME, timeframe_from_seconds,
)
from .tv_string_trim import TV_STRING_TRIM_NAME
from .value_types import VALUE_TYPES
from .tables import (
    _integer_get_index,
    ARRAY_NEW_CTORS,
    ARRAY_METHODS,
    ARRAY_OPTIONAL_PARAMS,
    BAR_BUILTINS,
    BAR_FIELDS,
    BAR_SERIES_PUSH,
    CHART_CURRENCY_CPP,
    CHECKED_ARRAY_METHOD_KWARGS,
    DoubleIndex,
    DRAWING_NS,
    DRAWING_TYPE_TO_CPP,
    ELEMENT_WRITES,
    MAP_METHODS,
    MAP_METHOD_KWARGS,
    MATH_FUNC_MAP,
    MATRIX_METHODS,
    MATRIX_METHOD_KWARGS,
    MATRIX_NUMERIC_ONLY,
    MATRIX_OPTIONAL_PARAMS,
    MATRIX_RECEIVER_KEYWORD,
    PINE_TYPE_TO_CPP,
    SKIP_FUNC_NAMES,
    SKIP_NAMESPACES,
    SKIP_VAR_TYPES,
    STR_ARGS_READ_REPEATEDLY,
    STR_FUNC_MAP,
    SYMINFO_MEMBER_MAP,
    TABLE_PARAMS,
    TIME_FIELD_EXPRS,
    index_with_infinity,
    infinite_line_stop,
    is_place,
    NAN_ONLY_IS_NA_CPP,
    OLD_DATE_BODY,
    TIMESTAMP_CALENDAR_BODY,
    _math_arguments,
    _math_minmax_na_expr,
    _math_round_digits_expr,
    _minus_zero_in_front,
    _plain_first_zeros,
    _signed_zeros_can_meet,
    _matrix_functional_receiver,
    _bind_kwargs_aligned,
    _merge_kwargs,
)


def _constructor_size_check(missing: str, limit_type: str, prefix: str = "") -> str:
    """Check one constructor size in its original type before narrowing it."""
    return (
        "using _pf_array_new_size_type=decltype(_pf_array_new_size); "
        "if constexpr(!std::is_same_v<_pf_array_new_size_type,bool>) { "
        f"if(is_na(_pf_array_new_size)) return {missing}; "
        "} if(!std::isfinite((double)_pf_array_new_size)||"
        "_pf_array_new_size<0||"
        f"(long double)_pf_array_new_size>(long double)std::numeric_limits<{limit_type}>::max()) "
        f'_PF_ARRAY_STOP("size_invalid", "new", "{prefix}cannot create std::vector larger than max_size()"); '
    )


def _matrix_dimension(node: ASTNode, value: str, is_double: bool) -> str:
    """A missing count is zero, as for an omitted dimension or array.new(na). An
    infinite one is no missing count here but an invalid one."""
    if isinstance(node, NumberLiteral) and isinstance(node.value, int) and 0 <= node.value < 2**31:
        return value
    check = _constructor_size_check("0", "int", "matrix.new: ")
    return (
        f"([](auto _pf_array_new_size) -> int {{ {NAN_ONLY_IS_NA_CPP if is_double else ''}"
        f"{check}return static_cast<int>(_pf_array_new_size); }}({value}))"
    )


def _spec_for_cpp_param(cpp: str | None):
    """A TypeSpec for an untyped parameter's emitted C++ type, if known.

    Only ``std::string`` is resolved: it carries C++ members of its own, so a
    Pine method name that collides (``copy``, ``size``, ``clear``) must not
    pass through.  A numeric parameter has no such members; a collection
    parameter is resolved by its own spec before this fallback.
    """
    if cpp == "std::string":
        return TypeSpec.primitive("string")
    return None


def _member_name_has_lowering(recv_spec, name: str) -> bool:
    """Whether ``name`` is a Pine method of a receiver of ``recv_spec``.

    A receiver admits only its own namespace's table: a string has no Pine
    methods, so a name like ``size`` or ``copy`` must not reach
    ``std::string``.  One of no known type admits none.
    """
    if recv_spec is None:
        return False
    if recv_spec.kind == "array":
        return name in ARRAY_METHODS
    if recv_spec.kind == "map":
        return name in MAP_METHODS
    if recv_spec.kind == "matrix":
        return name in MATRIX_METHODS
    if recv_spec.kind == "udt" and recv_spec.name in DRAWING_TYPE_TO_CPP:
        return name in ALL_DRAWING_METHODS
    return False


def _parse_pine_datestring_ms(text: str) -> int | None:
    """Unix milliseconds of a ``timestamp(dateString)`` text that is known
    before the first bar, None when it names no date.

    ``settled_date_ms`` reads what TradingView reads. The forms read below it
    ("2024-02-01T12:00 GMT+2", "2024-02-01T12") are no dates on TradingView; a
    script that holds one converts with the value it always had. A dateString
    without a time zone is GMT+0 per the Pine reference. A UTC/GMT zone word of
    any size (``UTC+25``) is subtracted from the fields as plain arithmetic.
    """
    moment = settled_date_ms(text)
    if moment is not None:
        return moment

    import re
    from datetime import datetime, timezone, timedelta

    txt = text.strip()
    # Pine dateStrings may carry a trailing timezone WORD ("2024-01-01 00:00 UTC",
    # "1 Jan 2020 09:30 GMT+2") that neither fromisoformat nor the strptime forms
    # below can read. Peel it off and fold it into an explicit offset (UTC/GMT
    # with an optional ±H[:MM] suffix; the bare word is +00:00).
    tzoff = None
    word = r"\s+(?:UTC|GMT)(?:([+-])(\d{1,2})(?::?(\d{2}))?|\d{1,2})?$"
    numeric = r"\s+[+-]\d{2}:?\d{2}$"
    m = re.search(word, txt, re.I)
    if m:
        txt = txt[: m.start()].strip()
        # A numeric offset written before the word is overridden by it: the
        # last zone token decides.
        n = re.search(numeric, txt)
        if n:
            txt = txt[: n.start()].strip()
        sign, hours, minutes = m.groups()
        if sign:
            # A signed offset keeps its sign even with a zero hour
            # (GMT-00:30); minutes of 60 or more are dropped and the hours
            # kept (UTC+01:60). A number without a sign after the word is
            # ignored (UTC30), as is no number at all.
            mm = int(minutes or 0)
            tzoff = timedelta(hours=int(hours), minutes=(mm if mm < 60 else 0))
            if sign == "-":
                tzoff = -tzoff
        else:
            tzoff = timedelta(0)
    else:
        # A zone word written before a trailing numeric offset ("UTC+2
        # +0000") is overridden by it: the last zone token decides.
        n = re.search(numeric, txt)
        w = re.search(word, txt[: n.start()], re.I) if n else None
        if w:
            txt = txt[: w.start()] + txt[n.start():]
    dt = None
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        for fmt in (
            "%d %b %Y %H:%M:%S %z", "%d %b %Y %H:%M %z",
            "%d %b %Y %H:%M:%S", "%d %b %Y %H:%M", "%d %b %Y",
            "%b %d %Y %H:%M:%S %z", "%b %d %Y %H:%M %z",
            "%b %d %Y %H:%M:%S", "%b %d %Y %H:%M", "%b %d %Y",
            "%d %B %Y %H:%M:%S %z", "%d %B %Y %H:%M %z",
            "%d %B %Y %H:%M:%S", "%d %B %Y %H:%M", "%d %B %Y",
            "%B %d %Y %H:%M:%S %z", "%B %d %Y %H:%M %z",
            "%B %d %Y %H:%M:%S", "%B %d %Y %H:%M", "%B %d %Y",
            "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        ):
            try:
                dt = datetime.strptime(txt, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    shift_ms = 0
    if dt.tzinfo is None:
        # A zone word is plain arithmetic on the wall-clock fields, whatever its
        # size (TradingView shifts by the exact hours at 24 h and 25 h too): the
        # fields are read as UTC and the offset is subtracted. A datetime.timezone
        # would refuse an offset of 24 hours or more.
        dt = dt.replace(tzinfo=timezone.utc)
        if tzoff is not None:
            shift_ms = tzoff // timedelta(milliseconds=1)
    return int(dt.timestamp() * 1000) - shift_ms


# The parts of a date in the C++ of ``timestamp()``, in the order of its arguments.
_DATE_PARTS = ("_yr", "_mo", "_dy", "_hr", "_min", "_sc")


def _timestamp_calendar_lambda(tz: str, yr: str, mo: str, dy: str,
                               hr: str, mn: str, sc: str, lacking=(), old=False) -> str:
    """Inline C++ lambda turning calendar fields in timezone ``tz`` into Unix ms.
    One of the parts ``lacking``, those that can be missing, counts as 0 then.
    ``old``: the year can lie before 1583 (``OLD_DATE_BODY``).

    Shared by both ``timestamp(...)`` overloads: the tz-first form passes the
    explicit tz expression, the numeric form passes ``syminfo_.timezone``
    (Pine v6: "If the timezone argument is not specified, the function uses
    the exchange time zone (syminfo.timezone)"). UTC / "" / "Etc/UTC" stays on
    the ``timegm`` fast path. Rejected zones stop the run at first evaluation
    by default; accepted non-UTC zones take the mutex-guarded setenv+``mktime``
    block with ``tm_isdst = -1`` so DST is resolved by the tz database.
    A per-call-site thread_local memo
    keeps the setenv churn to one flip per distinct (tz, fields) tuple.
    """
    return (
        f"[&]() -> int64_t {{ "
        f"std::string _tz = pineforge::normalize_timezone_for_posix(({tz})); "
        f"int _yr = ({yr}); int _mo = ({mo}); int _dy = ({dy}); "
        f"int _hr = ({hr}); int _min = ({mn}); int _sc = ({sc}); "
        + "".join(f"if (is_na({part})) {part} = 0; " for part in lacking)
        + (OLD_DATE_BODY if old else "")
        + TIMESTAMP_CALENDAR_BODY
    )


class CallVisitor:
    """Function-call dispatch visitor methods shared across the codegen.

    Mixed into ``CodeGen``; not intended to be instantiated standalone.
    See the module docstring for the full host-class state contract."""

    # Whether a C++ copy of an array is one more name of it while a bar runs
    # (array_names.py).
    _arrays_have_names = False

    def _own_arrays(self, cpp: str) -> str:
        """The C++ value ``cpp`` with arrays that nothing else holds."""
        return f"{self._own_arrays_cpp}({cpp})" if self._arrays_have_names else cpp

    # ------------------------------------------------------------------
    # Function-call dispatch
    # ------------------------------------------------------------------

    def _reject_unknown_element_type(self, node, element_spec) -> None:
        """Refuse an element type that is not a type this unit can name.

        The support checker refuses it; without that check the emitter does,
        and never defaults an undeclared name.
        """
        if (element_spec is not None and element_spec.kind == "udt"
                and element_spec.name
                and element_spec.name not in self._udt_defs
                and element_spec.name not in self._enum_defs
                and element_spec.name not in VALUE_TYPES):
            full = element_spec.name
            self._codegen_error(
                node,
                f"{full}(...) is not implemented in PineForge runtime.",
            )

    def _udt_method_call_emit_name(self, fi, node: FuncCall) -> str:
        """Resolve a UDT method call through the ordinary UDF clone graph."""
        base = self._emit_udt_method_cpp_name(fi)
        dispatch = self._security_called_copy(node) or self._instance_dispatch.get(
            (self._current_instance_name, id(node))
        )
        if dispatch is not None:
            return dispatch

        cs_info = self.ctx.func_call_cs_map.get(id(node))
        if self._active_call_site_idx is not None and cs_info is not None:
            return self._func_variant_name(fi.name, self._active_call_site_idx)
        if cs_info is not None and cs_info[0] == fi.name:
            return self._func_variant_name(fi.name, cs_info[1])
        if (self._active_call_site_idx is not None
                and self.ctx.func_call_site_counts.get(fi.name, 0) > 1):
            return self._func_variant_name(fi.name, self._active_call_site_idx)
        return base

    def _typed_user_method_info(self, receiver, member: str):
        """Resolve an exact typed user method before any builtin method."""
        if ValueBindings.names_namespace(receiver):
            return None, None
        # An analyzed scalar call can have a more precise Pine type than
        # its slot (a packed color or a particular enum's ordinal).
        notes = getattr(receiver, "annotations", None) or {}
        receiver_spec = notes.get("scalar_method_receiver") or self._type_spec_from_expr(receiver)
        if receiver_spec is None and not any(
            f"{kind}.{member}" in self._func_info_map for kind in SCALAR_TYPE_NAMES
        ):
            # Only scalar methods can use the C++ fallback. Don't walk the
            # receiver again when none of them has this name.
            return None, None
        if receiver_spec is None and isinstance(receiver, Identifier):
            receiver_spec = self._scalar_receiver_spec(receiver, member)
        if receiver_spec is None:
            # Only pure namespace prefixes lack a receiver value. Bare
            # built-in values and declared bindings retain type inference.
            if (
                isinstance(receiver, Identifier)
                and receiver.name in BUILTIN_NAMESPACES
                and receiver.name not in BAR_BUILTINS
                and receiver.name not in self._var_names
                and receiver.name not in self._global_member_vars
                and receiver.name not in self._current_func_param_types
                and receiver.name not in self._current_func_locals
                and receiver.name not in self._current_loop_vars
            ):
                return None, None
            inferred_cpp = self._infer_type(receiver)
            if inferred_cpp == "int64_t" and self._is_color_value(receiver):
                inferred_pine = "color"
            else:
                inferred_pine = {
                    "double": "float",
                    "int": "int",
                    "bool": "bool",
                    "std::string": "string",
                    "int64_t": "int",
                }.get(inferred_cpp)
            if inferred_pine is not None:
                receiver_spec = TypeSpec.primitive(inferred_pine)
        receiver_name = self._method_type_name(receiver, receiver_spec, member)
        if receiver_name is None:
            return receiver_spec, None
        method_info = self._func_info_map.get(f"{receiver_name}.{member}")
        if (
            method_info is None
            or not getattr(method_info, "is_udt_method", False)
        ):
            return receiver_spec, None
        return receiver_spec, method_info

    def _method_type_name(self, receiver, spec, member: str) -> str | None:
        """The type whose method ``member`` a receiver of type ``spec`` takes:
        a whole number that keeps a fraction is still an int by its type, and
        without an int method of that name it takes the float one."""
        name = method_receiver_type_name(spec)
        if (name == "float" and f"int.{member}" in self._func_info_map
                and has_int_type(receiver, self._numeric_sources(),
                                 self.ctx.identifier_decl_bindings, None)):
            return "int"
        if (name == "int" and f"int.{member}" not in self._func_info_map
                and f"float.{member}" in self._func_info_map):
            return "float"
        return name

    _SCALAR_RECEIVER_TYPES = {
        "double": ("float",), "int": ("int",), "bool": ("bool",),
        "std::string": ("string",), "int64_t": ("int", "color"),
    }

    def _scalar_receiver_spec(self, receiver: Identifier, member: str):
        """The primitive spec of a scalar a typed method is called on, where
        ``_type_spec_from_expr`` has only its tombstone: a global scalar is
        recorded as bound to no user type, which hid its own primitive type
        (``s5 = ta.ema(close, 5)``; ``s5.m()`` was emitted raw, as a member
        call on a double). A local or parameter reads its C++ type, a global
        its symbol; an ``int64_t`` is whichever of ``int`` and ``color`` has
        the method."""
        name = receiver.name
        cpp = (self._index_int_width(receiver)
               or getattr(self, "_current_func_local_types", {}).get(name)
               or getattr(self, "_current_func_param_types", {}).get(name))
        if cpp is not None:
            candidates = self._SCALAR_RECEIVER_TYPES.get(cpp, ())
        else:
            if getattr(self, "_global_udt_types", {}).get(name, "absent") is not None:
                return None
            sym = self._variable_symbol(name)
            candidates = (sym.pine_type.value,) if sym is not None else ()
        found = [kind for kind in candidates
                 if kind in ("float", "int", "bool", "string", "color")
                 and f"{kind}.{member}" in self._func_info_map]
        return TypeSpec.primitive(found[0]) if len(found) == 1 else None

    def _bind_time_call(self, node: FuncCall) -> dict:
        """``time()`` / ``time_close()`` bound to one of its overloads
        (``signatures.TIME_OVERLOADS``). An offset sits where the longer form
        has a string, so a numeric second or third argument names the shorter
        form (``time("", "", -1)`` is the next bar's open, ``time("60", -1)``
        the hour of the next bar)."""
        def numeric(index) -> bool:
            if index >= len(node.args):
                return False
            arg = node.args[index]
            # In a requested function the caller supplies the type of a
            # parameter. Plain chart inference can see only its name here.
            if self._security_names and self._security_value_is_string(
                    arg, self._security_names, ()):
                return False
            return self._infer_type(arg) in ("int", "int64_t", "double")

        with_timezone, with_session, alone = (
            [param.name for param in overload.params] for overload in sigs.TIME_OVERLOADS)
        order = alone if numeric(1) else with_session if numeric(2) else with_timezone
        bound = dict.fromkeys(with_timezone)
        bound.update(zip(order, node.args))
        bound.update((name, arg) for name, arg in node.kwargs.items() if name in bound)
        return bound

    def _time_offset_call(self, func_name: str, node: FuncCall) -> str | None:
        """Lower ``time()`` / ``time_close()`` reading another bar.

        A ``bars_back`` / ``timeframe_bars_back`` not proven zero can read
        another bar's time: the host's ``pine_time_offset`` steps the chart's
        bars, a request's own in a request, and the named timeframe's (a
        future bar included, as TradingView reads it: tapes te_time_bb_chart /
        te_time_bb_tf, tests/fixtures/tail_e_tv). None when the call reads the
        current bar -- no offset, or constant zero offsets -- for the plain
        lowering."""
        bound = self._bind_time_call(node)
        offsets = [bound[name] for name in ("bars_back", "timeframe_bars_back")
                   if bound[name] is not None]
        if all(constant_number(self, self.ctx.ast, offset) == 0 for offset in offsets):
            return None

        def text(name: str, default: str) -> str:
            arg = bound[name]
            return self._visit_expr(arg) if arg is not None else default

        def offset(name: str) -> str:
            arg = bound[name]
            if arg is None:
                return "0"
            return self._coerce_raw_slot(f"({self._visit_expr(arg)})", arg, "int")

        close = "true" if func_name == "time_close" else "false"
        empty = 'std::string("")'
        self._order_shape_host_reads.add("pine_time_offset")
        return (
            f"pine_time_offset(current_bar_.timestamp, {offset('bars_back')}, "
            f"{text('timeframe', 'script_tf_')}, "
            f"{self._time_session_cpp(bound['session'], empty)}, "
            f"{text('timezone', empty)}, {offset('timeframe_bars_back')}, {close})"
        )

    def _time_session_cpp(self, arg, default: str) -> str:
        """The session argument of ``time()`` / ``time_close()``: hours, or one
        of the words ``"regular"`` and ``"extended"``, for which the engine
        puts in the symbol's hours."""
        if arg is None:
            return default
        self._session_texts[id(arg)] = arg
        return self._visit_expr(arg)

    def _check_time_bars_back(self, func_name: str, node: FuncCall) -> FuncCall:
        """``time()`` / ``time_close()`` reading the current bar, spelled for
        the plain lowering: its timeframe, session and timezone in order,
        constant zero offsets dropped (``time_close("", 0)`` read the 0 as its
        session)."""
        bound = self._bind_time_call(node)
        if all(bound[name] is None for name in ("bars_back", "timeframe_bars_back")):
            return node
        positional = []
        kwargs = {}
        for name in ("timeframe", "session", "timezone"):
            if bound[name] is None:
                continue
            if len(positional) == ("timeframe", "session", "timezone").index(name):
                positional.append(bound[name])
            else:
                kwargs[name] = bound[name]
        return FuncCall(callee=node.callee, args=positional, kwargs=kwargs,
                        loc=node.loc, annotations=node.annotations)

    def _user_call_args_with_defaults(self, func_name: str, node: FuncCall):
        """A plain user-function call's arguments with omitted parameters
        filled from their declared defaults (``bind_function_defaults``);
        ``None`` when the established binding applies."""
        fi = self._func_info_map.get(func_name)
        if (fi is None or fi.node is None or not fi.node.params
                or getattr(fi, "is_udt_method", False)):
            return None
        return bind_function_defaults(
            fi.node.params,
            (fi.node.annotations or {}).get("param_defaults", ()),
            node,
        )

    def _bind_typed_method_args(self, method_info, node: FuncCall):
        """Bind typed method arguments through the analyzer-shared rules."""

        param_names = (
            list(method_info.node.params[1:])
            if method_info.node is not None
            else []
        )
        param_defaults = list(
            getattr(method_info, "param_defaults", ()) or ()
        )[1:]
        hints = list(
            (getattr(method_info.node, "annotations", None) or {}).get(
                "param_type_hints", ()
            )
            if method_info.node is not None
            else ()
        )[1:]
        signature = signature_from_callable(
            method_info.name,
            param_names,
            param_defaults,
            hints,
        )
        try:
            return bind_method_call(signature, node)
        except MethodBindError as exc:
            self._codegen_error(node, str(exc))
            raise AssertionError("unreachable") from exc

    def _emit_udt_new_expr(
        self,
        type_name: str,
        field_initializers: list[str],
        make: str = "create",
    ) -> str:
        """Allocate one authored UDT record and return its numeric object ID."""
        record_type = self._udt_record_cpp_type(type_name)
        arena = self._udt_arena_member_name(type_name)
        return f"{arena}.{make}({record_type}{{{', '.join(field_initializers)}}})"

    def _emit_udt_constructor(self, type_name: str, node: FuncCall) -> str:
        """``TypeName.new(...)``. The record has no member for a table field,
        so the argument of one is evaluated for its effect only. The object of
        a request that has given none yet is ``na`` (``request_objects``)."""
        make = "create_na" if NOT_GIVEN_ANNOTATION in (node.annotations or {}) else "create"
        fields = self._udt_defs[type_name]
        field_names = [f.name for f in fields]
        init_nodes = {}
        for i, a in enumerate(node.args):
            if i < len(field_names):
                init_nodes[field_names[i]] = a
        for k, v in node.kwargs.items():
            init_nodes[k] = v
        omitted = self._udt_omitted_fields.get(type_name, ())
        return self._call_keeping_effects(
            node, field_names,
            [arg for name, arg in init_nodes.items() if name in omitted],
            lambda: self._emit_udt_new_expr(type_name, self._udt_field_initializers(
                type_name, [f for f in fields if f.name not in omitted], init_nodes), make))

    def _udt_field_initializers(self, type_name: str, fields: list, init_nodes: dict) -> list[str]:
        """``.field = value`` for every field with an argument or a default."""
        field_inits = []
        field_specs = self._udt_field_type_specs.get(type_name, {})
        for f in fields:
            value_node = None
            if f.name in init_nodes:
                value_node = init_nodes[f.name]
            elif f.default:
                value_node = f.default
            if value_node is not None:
                # Fix narrowing: brace-init (``T{.field = v}``) disallows
                # narrowing. Pine ``int`` UDT fields are emitted as
                # ``int64_t`` (see base.py) but are initialised from
                # ``na<double>()`` / doubles in places, so cast to the
                # field's type while retaining the missing sentinel.
                field_spec = (field_specs.get(f.name)
                              or self._type_spec_from_hint_name(f.type_name))
                field_spec = self._array_widths.widen(
                    field_spec, {("field", type_name, f.name)})
                self._refuse_stored(field_spec, value_node)
                f_cpp_type = self._type_spec_to_cpp(field_spec)
                array_field = self._udt_array_field_cpp(field_spec, type_name, f.name)
                if (type_name, f.name) in self._array_ids.fields:
                    f_cpp_type = array_field
                if f_cpp_type == "int":
                    f_cpp_type = "int64_t"
                f_cpp_type = self._index_int_type(f_cpp_type, (type_name, f.name))
                previous_expected = getattr(self, "_array_ctor_expected", None)
                if (field_spec is not None and field_spec.kind == "array"
                        and field_spec.element == TypeSpec.primitive("int64")):
                    # Request lowering can copy the constructor AST. Its
                    # resolved field target remains authoritative even
                    # when the copied call has no entry in the width plan.
                    # Only this actual constructor receives the context.
                    self._array_ctor_expected = (value_node, field_spec)
                try:
                    val = self._visit_rhs_value(
                        value_node,
                        target_cpp_type=f_cpp_type,
                    )
                finally:
                    self._array_ctor_expected = previous_expected
                if f_cpp_type == "int64_t":
                    val = self._coerce_int_slot(
                        val, value_node, "int64_t",
                        value_is_double=(self._nz_default_is_double(value_node)
                                         or self._stands_in_a_double(value_node)) or None)
                    if val == "na<double>()":
                        val = "na<int64_t>()"
                elif f_cpp_type == "bool":
                    val = self._coerce_bool_expr(val, value_node)
                elif f_cpp_type == "double":
                    val = self._coerce_double_slot(val, value_node)
                elif (self._is_nullable_collection_cpp_type(f_cpp_type)
                      and val == "na<double>()"):
                    val = f"{f_cpp_type}{{}}"
                if array_field is not None:
                    val = (f"{array_field}()" if val == "na<double>()"
                           else self._udt_array_field_value(
                               array_field, value_node, val))
                field_inits.append(f".{self._safe_name(f.name)} = {val}")
        return field_inits

    def _emit_udt_copy_expr(self, type_name: str, source_cpp: str) -> str:
        """Allocate a detached outer record while shallow-copying nested IDs.

        A record with array fields shares them until the bar ends: a bar-local
        field holds a shared handle, a retained one is shared by its manager.
        The copy of ``na`` is ``na``.
        """
        arena = self._udt_arena_member_name(type_name)
        fields = self._udt_array_fields(type_name)
        if not fields:
            return f"{arena}.copy({source_cpp})"
        handle = self._udt_handle_cpp_type(type_name)
        if source_cpp == "na<double>()":
            source_cpp = f"{handle}{{}}"
        retained = getattr(self, "_retained_alias_plan", None)
        shares = "".join(
            f"{retained.copies[field_cpp]}.share(_pf_out.{self._safe_name(name)}); "
            for name, field_cpp in fields if retained and field_cpp in retained.copies)
        return (f"([&]({handle} _pf_value) {{ "
                "if (is_na(_pf_value)) return _pf_value; "
                f"auto _pf_out = {arena}.read(_pf_value); {shares}"
                f"return {arena}.create(std::move(_pf_out)); }}({source_cpp}))")

    def _emit_typed_user_method_call(
        self,
        node: FuncCall,
        receiver_spec: TypeSpec,
        method_info,
    ) -> str:
        """Lower a typed extension method with ordinary callable semantics."""
        callee = node.callee
        assert isinstance(callee, MemberAccess)
        receiver_node = callee.object
        fn_cpp = self._udt_method_call_emit_name(method_info, node)

        binding = self._bind_typed_method_args(method_info, node)
        rest_nodes = list(binding.args_by_param)
        receiver_cpp = self._visit_typed_method_param(
            method_info,
            node,
            receiver_node,
            0,
        )
        rest_cpp = [
            self._visit_typed_method_param(
                method_info,
                node,
                arg,
                index + 1,
            )
            for index, arg in enumerate(rest_nodes)
        ]
        method_cs = self._callable_target_callsite_idx(method_info, node)
        for index, arg in enumerate(rest_nodes, start=1):
            if self._func_param_is_bool(method_info, index, method_cs):
                rest_cpp[index - 1] = self._coerce_bool_expr(
                    rest_cpp[index - 1], arg
                )

        receiver_root = receiver_node
        while isinstance(receiver_root, MemberAccess):
            receiver_root = receiver_root.object
        receiver_passes_by_reference = (
            receiver_spec.kind in {"array", "matrix"}
            or (
                receiver_spec.kind == "udt"
                and receiver_spec.name not in self._udt_defs
            )
        )
        # A temporary receiver is evaluated before the arguments in Pine. C++
        # leaves the order of call arguments unspecified (GCC evaluates them
        # right to left), so stage the call whenever an argument could observe
        # the receiver's evaluation.
        receiver_is_temporary = not isinstance(receiver_root, Identifier)
        return self._ordered_user_call_expr(
            fn_cpp,
            [receiver_node, *rest_nodes],
            [receiver_cpp, *rest_cpp],
            func_info=method_info,
            call=node,
            force_stage=(receiver_is_temporary and (
                receiver_passes_by_reference
                or any(
                    not isinstance(arg, (
                        NumberLiteral, StringLiteral, BoolLiteral, NaLiteral,
                        ColorLiteral,
                    ))
                    for arg in rest_nodes
                )
            )) or self._binds_fresh_array_to_reference(
                method_info, [receiver_node, *rest_nodes], node)
            or self._binds_temporary_drawing_to_reference(
                method_info, [receiver_node, *rest_nodes]),
        )

    def _callable_target_callsite_idx(self, fi, node: FuncCall) -> int | None:
        """Return the primitive profile selected by this emitted call path."""
        dispatch = self._instance_dispatch.get((self._current_instance_name, id(node)))
        if dispatch is not None:
            return self._func_variant_callsite[fi.name, dispatch]
        cs_info = self.ctx.func_call_cs_map.get(id(node))
        count = self.ctx.func_call_site_counts.get(fi.name, 0)
        if self._active_call_site_idx is not None and (
            cs_info is not None or count > 1
        ):
            return self._active_call_site_idx
        if cs_info is not None and cs_info[0] == fi.name:
            return self._security_callsite_idx(fi, node, cs_info[1])
        return None

    @staticmethod
    def _series_bridge_value_expr(expr_cpp: str, cpp_type: str) -> str:
        """Convert one scalar to a Series element without erasing Pine na.

        Numeric C++ casts do not translate sentinels: INT64_MIN converted to
        double is finite, while NaN converted to an integer is undefined.  A
        history bridge must re-materialize ``na<T>`` in the destination family
        before pushing the value. A double keeps an infinity, which the
        engine's ``is_na`` counts as missing. A text or a point goes in as it
        is: there is one family of each, and a missing one is a value of it.
        """
        if cpp_type in ("std::string", "ChartPoint"):
            return expr_cpp
        return (
            "([&]() { auto _pf_series_raw = ("
            + expr_cpp
            + "); "
            + (NAN_ONLY_IS_NA_CPP if cpp_type == "double" else "")
            + "return is_na(_pf_series_raw) ? na<"
            + cpp_type
            + ">() : static_cast<"
            + cpp_type
            + ">(_pf_series_raw); }())"
        )

    def _matrix_new_sizes(self, node: FuncCall) -> list[str]:
        """The rows and the columns that a ``matrix.new()`` asks for, each checked."""
        sizes = [_matrix_dimension(arg, self._array_constructor_arg_expr(arg),
                                   self._emitted_value_is_double(arg))
                 for arg in node.args[:2]]
        return sizes + ["0"] * (2 - len(sizes))

    def _array_constructor_arg_expr(self, node: ASTNode) -> str:
        """Keep requested helper bindings while rendering constructor slots."""
        frame = self._security_fallback_frame
        if frame is None or id(node) in frame["parts"]:
            return self._visit_expr(node)
        args = frame["args"]
        saved_memo = frame["memo"]
        helper_exprs = {}
        # A constructor is outside the fallback's pure-call inventory, so
        # that frame can mark its whole subtree as chart-rendered. Resolve
        # helper-bound names through its lexical stack even below operators
        # or builtin calls, while retaining the visitor for everything else.
        for child, _depth in iter_ast_nodes(node):
            if (isinstance(child, Identifier) and id(child) not in saved_memo
                    and id(child) not in helper_exprs
                    and not self._security_identifier_is_global_binding(child)
                    and self._security_lookup_helper_binding_context(
                        child.name, args[5],
                    ) is not None):
                helper_exprs[id(child)] = self._build_security_expr(args[0], child, *args[1:])
        if not helper_exprs:
            return self._visit_expr(node)
        frame["memo"] = {**saved_memo, **helper_exprs}
        try:
            return self._visit_expr(node)
        finally:
            frame["memo"] = saved_memo

    def _collection_element_expr(self, elem_spec: TypeSpec | None, value_node,
                                 store: bool = True, render=None, braced: bool = False) -> str:
        """Write an element or search value. Only a bare na borrows its type
        from the destination, just as it does in a declaration."""
        if self._is_na_expr(value_node):
            return self._visit_rhs_value(
                value_node, target_cpp_type=self._element_cpp_type(elem_spec))
        rendered = (
            render(value_node)
            if render is not None
            else self._visit_expr(value_node)
        )
        if store and self._element_is_double(elem_spec):
            return self._coerce_double_slot(rendered, None)
        if store:
            requested = self._security_array_element(value_node, rendered, elem_spec)
            if requested is not None:
                return requested
        if store and self._is_enum_spec(elem_spec):
            # A written member is a constant; any other value can be na.
            written = (isinstance(value_node, MemberAccess)
                       and ValueBindings.namespace_name(value_node.object) in self._enum_defs)
            return rendered if written else self._coerce_double_slot(rendered, value_node)
        if (elem_spec is not None and elem_spec.kind == "primitive"
                and elem_spec.name == "float"):
            if ((isinstance(value_node, Ternary)
                 and self._selection_contains_na(value_node))
                    or self._infer_type(value_node) == "int64_t"):
                rendered = self._coerce_double_slot(rendered, value_node)
            else:
                rendered = self._coerce_int_slot(rendered, value_node, "double")
        if (elem_spec is not None and elem_spec.kind == "primitive"
                and elem_spec.name == "bool"):
            return self._coerce_bool_expr(rendered, value_node)
        if (braced and elem_spec is not None and elem_spec.kind == "primitive"
                and elem_spec.name in ("int", "int64")
                and self._nz_default_is_double(value_node)):
            return na_preserving_int_cast(rendered, self._type_spec_to_cpp(elem_spec))
        if (store and elem_spec is not None and elem_spec.kind == "primitive"
                and elem_spec.name == "int"):
            # A narrow element must preserve missing values even when the
            # expression uses a floating-point representation.
            return self._narrow_int_store(rendered, value_node)
        if (store and elem_spec is not None and elem_spec.kind == "primitive"
                and elem_spec.name in ("int", "int64")):
            rendered = self._index_int_in_slot(value_node, rendered)
        if (store and elem_spec is not None and elem_spec.kind == "primitive"
                and elem_spec.name == "int64"):
            # int(na) carries the narrow integer sentinel; a timestamp array
            # must translate it, as well as double NaN, at the element store.
            return self._coerce_raw_slot(rendered, value_node, "int64_t")
        if store and elem_spec == TypeSpec.primitive("color"):
            # A choice between na and a parameter without a type is a double,
            # also where a call hands the function a color.
            return self._coerce_raw_slot(rendered, value_node, "int64_t")
        return rendered

    def _omitted_value_expr(self, elem_spec: TypeSpec) -> str:
        """What ``array.new`` and ``matrix.new`` store without an ``initial_value``."""
        # Pine's omitted numeric fill is typed na, like an explicit na:
        # float and int elements alike (the elements of array.new<int>(size)
        # and array.new_int(size) are na, not 0), and a color's.
        if (elem_spec.kind == "primitive"
                and elem_spec.name in ("float", "int", "int64", "color")):
            return self._collection_element_expr(elem_spec, NaLiteral())
        return self._default_for_spec(elem_spec)

    def _index_expr(self, node: ASTNode, keep) -> str:
        """An index, a row or a column of a call. ``keep`` takes one that can
        be infinite or missing (``_plan_index_int_reads``) to the check that
        stops the script."""
        value = self._visit_expr(node)
        return keep(value) if id(node) in self._checked_indexes else value

    def _matrix_method_args(
        self, method: str, arg_nodes: list, spec: TypeSpec | None,
    ) -> list[str | None]:
        """Write the bound value as a cell and check row and column indices separately."""
        parameters = MATRIX_METHOD_KWARGS.get(method, ())
        args = []
        for index, node in enumerate(arg_nodes):
            parameter = parameters[index] if index < len(parameters) else None
            if node is None:
                args.append(None)
            elif (parameter == "value" and spec is not None
                  and spec.kind == "matrix" and spec.element is not None):
                self._warn_narrow_int_element(node, spec, node)
                args.append(self._collection_element_expr(self._held_type_spec(spec), node))
            elif parameter is not None and is_place("matrix", method, parameter):
                args.append(self._index_expr(node, partial(
                    _integer_get_index, stop=infinite_line_stop(method))))
            else:
                args.append(self._visit_expr(node))
        return args

    def _array_method_args(
        self, method: str, arg_nodes: list, spec: TypeSpec | None,
    ) -> list[str]:
        if method == "get" and len(arg_nodes) == 1:
            return [self._index_expr(
                arg_nodes[0], partial(DoubleIndex, keep=_integer_get_index))]
        elem_spec = (
            spec.element
            if spec is not None and spec.kind == "array" and spec.element is not None
            else TypeSpec.primitive("float")
        )
        parameters = sigs.ARRAY_METHOD_PARAMETERS.get(method, ())[1:]
        stores = method in ELEMENT_WRITES
        args = []
        for index, arg in enumerate(arg_nodes):
            parameter = parameters[index] if index < len(parameters) else None
            if parameter == "val":
                self._refuse_as_sought(method, spec, arg)
            if parameter == "id2":
                args.append(self._second_array_expr(method, spec, arg))
            elif parameter in ("value", "val"):
                if stores:
                    self._warn_narrow_int_element(arg, spec, arg)
                args.append(self._collection_element_expr(elem_spec, arg, store=stores))
            elif parameter is not None and is_place("array", method, parameter):
                args.append(self._index_expr(
                    arg, partial(DoubleIndex, keep=index_with_infinity)
                    if method == "set" else index_with_infinity))
            else:
                args.append(self._visit_expr(arg))
        return args

    def _array_receiver_expr(self, receiver: ASTNode, name: str) -> str:
        """The array, matrix or map called ``name`` a method call reads or
        writes: in a request the one that the evaluator makes, if it makes
        it, and for a parameter the one that it was given. A read that can
        stop the run for the data of a request does so here too."""
        frame = self._security_fallback_frame
        if UNPINNED_ANNOTATION in (receiver.annotations or {}) or frame is not None and (
                id(receiver) in frame["parts"]
                or self._security_given(receiver, frame["args"][5]) is not None
                or self._security_unread_here(receiver) is not None):
            return self._visit_expr(receiver)
        return self._collection_receiver_expr(name)

    def _array_method_arg_nodes(self, method: str, node: FuncCall) -> list:
        """Bind method keywords with the receiver in its namespace slot."""
        if node.kwargs:
            bound = array_arguments(method, [node.callee.object, *node.args], node.kwargs)
            if bound is not None:
                return bound[1:]
        return self._collection_arg_nodes("array", method, node, False)

    def _collection_arg_nodes(self, namespace, method, node, functional):
        """The arguments of a matrix or checked-array method call in Pine's
        parameter order (the receiver first in the namespace form).

        A keyword argument binds to its parameter's own slot, never shifted
        left over a gap, and the gap before a later argument takes the
        omitted optional parameter's default (a ``None`` default is the
        receiver's own extent, which the method's template reads). A keyword
        the lowering does not consume -- an unknown name, a parameter given
        twice -- is refused, as is a gap before a required parameter. A call
        without keywords, and an array method outside the checked-index
        table, keep their arguments as written."""
        if not node.kwargs:
            return list(node.args)
        if namespace == "matrix":
            slots = list(MATRIX_METHOD_KWARGS.get(method, []))
            optional = MATRIX_OPTIONAL_PARAMS.get(method, {})
            receiver = MATRIX_RECEIVER_KEYWORD.get(method, "id")
        elif namespace == "array" and method in ARRAY_NEW_CTORS | {"new"}:
            slots = ["size", "initial_value"]
            optional = {"size": 0, "initial_value": None}
            receiver = "id"
        elif (method in CHECKED_ARRAY_METHOD_KWARGS
              or (functional and method == "push")):
            slots = (["value"] if method == "push"
                     else list(CHECKED_ARRAY_METHOD_KWARGS[method]))
            optional = ARRAY_OPTIONAL_PARAMS.get(method, {})
            receiver = "id1" if method == "concat" else "id"
        else:
            return list(node.args)
        if functional:
            slots.insert(0, receiver)
        arguments = list(node.args)
        for name, value in node.kwargs.items():
            if name not in slots:
                self._collection_argument_error(node, namespace, method, "unknown", name)
            index = slots.index(name)
            if index < len(arguments) and arguments[index] is not None:
                self._collection_argument_error(node, namespace, method, "twice", name)
            arguments.extend([None] * (index + 1 - len(arguments)))
            arguments[index] = value
        for index, argument in enumerate(arguments):
            if argument is not None:
                continue
            if slots[index] not in optional:
                self._collection_argument_error(node, namespace, method, "missing", slots[index])
            default = optional[slots[index]]
            arguments[index] = None if default is None else NumberLiteral(value=default)
        return arguments

    def _collection_argument_error(self, node, namespace, method, problem, name):
        """Refuse a collection call's keyword binding with the diagnostic its
        namespace already reports for a call that does not bind."""
        if namespace == "matrix":
            self._codegen_error(
                node, f"matrix.{method}: wrong number of arguments",
                hint="Check Pine v6 matrix method signature (positional vs keyword).")
        key = ".".join((namespace, method))
        if problem == "unknown":
            self._codegen_error(node, f"{key}: unknown keyword argument '{name}'")
        if problem == "twice":
            self._codegen_error(
                node, f"{key}: argument '{name}' passed both positionally and by keyword")
        self._codegen_error(node, f"{key}: missing required argument '{name}'")

    def _matrix_method_arg_nodes(self, method, node, functional=False):
        arguments = self._collection_arg_nodes("matrix", method, node, functional)
        return arguments[1:] if functional else arguments

    def _array_function_arg_nodes(self, method: str, node: FuncCall) -> list:
        """Merge ``array.method(id=..., ...)`` arguments in signature order."""
        bound = array_arguments(method, node.args, node.kwargs)
        if bound is not None:
            return bound
        if method == "copy":
            self._codegen_error(
                node,
                "array.copy: expected exactly one receiver 'id'",
                hint="Use array.copy(source) or array.copy(id=source).",
            )
        return self._collection_arg_nodes("array", method, node, True)

    def _map_identifier_is_visible_binding(self, node: FuncCall) -> bool:
        """Whether ``map`` is a lexical value at this exact source position.

        Global collection registries are intentionally pre-populated before
        code emission, so raw membership in ``_var_names`` / collection maps
        cannot answer this question: a later ``map`` declaration must not
        capture an earlier built-in ``map.*`` call.  Callable/block overlays,
        by contrast, are activated in source order and therefore take first
        refusal.  For a direct top-level binding, compare the containing
        top-level statement indexes; the binding becomes visible only after
        its declaration statement, never inside its own RHS.
        """
        name = "map"
        if (
            name in getattr(self, "_current_func_param_types", {})
            or name in getattr(self, "_current_func_collection_specs", {})
            or name in getattr(self, "_current_func_collection_shadows", set())
            or name in getattr(self, "_current_func_local_types", {})
            or name in getattr(self, "_current_loop_vars", set())
            or getattr(self, "_block_map_binding_visible", False)
        ):
            return True

        top_index_by_node = getattr(self, "_top_level_index_by_ast_node", None)
        top_index_by_span = getattr(self, "_top_level_index_by_source_span", None)
        map_decl_index = getattr(self, "_top_level_map_decl_index", None)
        if top_index_by_node is None or top_index_by_span is None:
            top_index_by_node = {}
            top_index_by_span = {}
            ambiguous_spans = set()
            map_decl_index = None
            for index, statement in enumerate(self.ctx.ast.body):
                for candidate in self._walk_ast(statement):
                    top_index_by_node[id(candidate)] = index
                    loc = getattr(candidate, "loc", None)
                    if loc is not None:
                        span = (
                            type(candidate), loc.file, loc.line, loc.col, loc.end_col,
                        )
                        previous = top_index_by_span.get(span)
                        if previous is None:
                            top_index_by_span[span] = index
                        elif previous != index:
                            ambiguous_spans.add(span)
                if (
                    map_decl_index is None
                    and isinstance(statement, VarDecl)
                    and statement.name == name
                ):
                    map_decl_index = index
            for span in ambiguous_spans:
                top_index_by_span.pop(span, None)
            self._top_level_index_by_ast_node = top_index_by_node
            self._top_level_index_by_source_span = top_index_by_span
            self._top_level_map_decl_index = map_decl_index

        if map_decl_index is None:
            return False
        call_index = top_index_by_node.get(id(node))
        if call_index is None:
            # Setup-time rewrites (notably request.security timeframe input
            # substitution) may clone an expression.  Those clones retain the
            # original source span, so recover their containing top-level
            # statement from the unmodified AST instead of treating every
            # synthetic node as if all globals were already visible.
            loc = getattr(node, "loc", None)
            if loc is not None:
                call_index = top_index_by_span.get(
                    (type(node), loc.file, loc.line, loc.col, loc.end_col)
                )
        if call_index is None:
            # With no identity or source ancestry there is no evidence that a
            # later global binding was visible.  Fail closed to the built-in
            # namespace; synthetic lexical receivers must preserve provenance.
            return False
        return map_decl_index < call_index

    def _map_call_arg_nodes(
        self,
        method: str,
        node: FuncCall,
        *,
        functional: bool,
    ) -> list:
        """Validate and bind map arguments in declared parameter order.

        A positional prefix fills the leading slots; keywords fill their own
        named slots in both namespace and receiver forms. Map lowerings index
        directly into the returned list, so reject unknown, duplicate, missing
        and excess arguments before emission.
        """
        if method == "new":
            param_names: list[str] = []
        else:
            method_params = MAP_METHOD_KWARGS.get(method)
            if method_params is None:
                return list(node.args)
            param_names = (["id", *method_params] if functional
                           else list(method_params))

        signature = f"map.{method}({', '.join(param_names)})"
        unknown = sorted(set(node.kwargs) - set(param_names))
        if unknown:
            name = unknown[0]
            hint = f"Expected {signature}."
            if method == "put_all" and name == "from":
                hint = f"Use 'id2=' for the source map. Expected {signature}."
            self._codegen_error(
                node,
                f"map.{method}: unknown keyword argument '{name}'",
                hint=hint,
            )

        if len(node.args) > len(param_names):
            self._codegen_error(
                node,
                (
                    f"map.{method}: too many positional arguments "
                    f"(expected {len(param_names)}, got {len(node.args)})"
                ),
                hint=f"Expected {signature}.",
            )

        for name in param_names[:len(node.args)]:
            if name in node.kwargs:
                self._codegen_error(
                    node,
                    (
                        f"map.{method}: argument '{name}' passed both "
                        "positionally and by keyword"
                    ),
                    hint=f"Expected {signature}; bind each argument once.",
                )

        bound: list = [None] * len(param_names)
        for index, arg in enumerate(node.args):
            bound[index] = arg
        for name, value in node.kwargs.items():
            bound[param_names.index(name)] = value

        missing = [
            name for name, value in zip(param_names, bound) if value is None
        ]
        if missing:
            self._codegen_error(
                node,
                f"map.{method}: missing required argument '{missing[0]}'",
                hint=f"Expected {signature}.",
            )
        return bound

    def _warn_narrow_int_element(self, node, spec, value_node) -> None:
        """An array store must agree with its planned element width. The plan
        doesn't know every type that is known here: of a copy that a function
        makes of a parameter without one, say. So the pipeline runs again with
        64 bits for this store (``wide_stores``)."""
        if (spec is None or value_node is None
                or spec != TypeSpec.array(TypeSpec.primitive("int"))
                or self._element_is_double(spec.element)):
            return
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        if self._widen_int_slot("int", value_node, owner) != "int":
            try:
                self._codegen_error(node, "An array<int> store would truncate a 64-bit integer.")
            except CompileError as error:
                error.wide_stores = frozenset({decl_key(value_node)} - {None})
                raise

    def _map_param_method_expr(
        self, map_expr: str, method: str, arg_nodes: list, spec: TypeSpec | None,
        node=None,
    ) -> str:
        """Lower one map operation with receiver-first, ordered single use.

        C++17 sequences a member-call receiver before its arguments but does
        not order sibling arguments. Pine requires receiver, key, then value.
        Nested immediately-invoked lambdas bind the receiver first and every
        argument in source/signature order, while retaining lvalue aliases and
        extending temporary receiver lifetime through the operation.
        """
        if method not in MAP_METHOD_KWARGS:
            # Every call asks the table before it comes here. One that doesn't
            # is refused at its place.
            self._codegen_error(expr_start(node), *render_diagnostic(
                "PF-E1057", {"name": method}))
        value = self._held_type_spec(spec) if spec is not None else None
        render = None
        if value is not None and value.kind == "udt":
            handle_type = self._type_spec_to_cpp(value)
            if handle_type != "double":
                # Keep the target type for a selection of object handles.
                render = partial(self._visit_rhs_value, target_cpp_type=handle_type)
        args = []
        for param, arg in zip(MAP_METHOD_KWARGS[method], arg_nodes, strict=True):
            if param == "id2":
                self._refuse_as_second_map(spec, arg)
            if param == "value" and value is not None:
                args.append(self._collection_element_expr(value, arg, render=render))
            elif param == "key" and spec is not None and spec.key == TypeSpec.primitive("string"):
                args.append(self._collection_element_expr(spec.key, arg, store=False))
            else:
                args.append(self._visit_expr(arg))
        key_type = self._map_key_type(spec)
        if key_type and method in KEY_ARGUMENT:
            if self._element_is_double(spec.key):
                args[0] = self._coerce_double_slot(args[0], None)
            else:
                if key_type != "double":
                    args[0] = self._index_int_in_slot(arg_nodes[0], args[0])
                args[0] = self._coerce_raw_slot(args[0], arg_nodes[0], key_type)
        map_expr = graph_journal.receiver(self, map_expr, "map", method, node)
        occupied = "\n".join((map_expr, *args))
        counter = getattr(self, "_map_param_arg_counter", 0)
        bindings: list[tuple[str, str]] = []
        for arg in args:
            while True:
                token = f"__pf_map_param_arg_{counter}"
                counter += 1
                if token not in occupied:
                    break
            bindings.append((token, arg))
        self._map_param_arg_counter = counter

        receiver_counter = getattr(self, "_map_receiver_counter", 0)
        while True:
            receiver_token = f"__pf_map_receiver_{receiver_counter}"
            receiver_counter += 1
            if receiver_token not in occupied:
                break
        self._map_receiver_counter = receiver_counter

        lowered = self._map_method_expr(
            receiver_token, method, [token for token, _arg in bindings], spec, node
        )
        needs_order = self._parts_need_order(arg_nodes)
        for (token, arg), arg_node in zip(reversed(bindings), reversed(arg_nodes)):
            # A value read before the next argument changes its element is a copy.
            held = self._ordered_part_decl(arg_node) if needs_order else "auto&&"
            lowered = (
                f"[&]({held} {token})->decltype(auto){{ "
                f"return {lowered}; }}(({arg}))"
            )
        return (
            f"[&](auto&& {receiver_token})->decltype(auto){{ "
            f"return {lowered}; }}(({map_expr}))"
        )

    def _expr_contains_map_operation(
        self,
        node,
        lexical_specs: dict[str, TypeSpec | None] | None = None,
        memo=None,
    ) -> bool:
        """Whether an expression directly or transitively operates on a map.

        C++17 does not order sibling function arguments.  We keep ordinary
        calls byte-identical and only stage calls whose argument tree can
        observe map identity/state (including a user helper whose body performs
        such an operation).
        """
        if not isinstance(node, ASTNode):
            return False
        if memo is None:
            memo = BindingMemo()
        lexical_specs = lexical_specs or {}
        if isinstance(node, FuncCall):
            callee = node.callee
            if isinstance(callee, MemberAccess):
                if (
                    isinstance(callee.object, Identifier)
                    and callee.object.name == "map"
                    and callee.member in (set(MAP_METHODS) | {"new"})
                ):
                    return True
                receiver_spec = self._map_effect_type_spec(
                    callee.object, lexical_specs
                )
                if (
                    receiver_spec is not None
                    and receiver_spec.kind == "map"
                    and callee.member in MAP_METHODS
                ):
                    return True

            info_key, func_info = self._map_effect_callable_info(
                node, lexical_specs
            )
            if func_info is not None and getattr(func_info, "node", None) is not None:
                child_specs = self._map_effect_callable_specs(func_info, node, lexical_specs)
                key = info_key, tuple(child_specs.items())

                def body_uses_map():
                    return any(self._expr_contains_map_operation(child, child_specs, memo)
                               for child in func_info.node.body)

                if memo.read(key, body_uses_map, binding=info_key, cycle=False):
                    return True

        for value in vars(node).values():
            if isinstance(value, ASTNode):
                if self._expr_contains_map_operation(
                    value, lexical_specs, memo
                ):
                    return True
            elif isinstance(value, list):
                if any(
                    self._expr_contains_map_operation(
                        item, lexical_specs, memo
                    )
                    for item in value
                    if isinstance(item, ASTNode)
                ):
                    return True
            elif isinstance(value, dict):
                if any(
                    self._expr_contains_map_operation(
                        item, lexical_specs, memo
                    )
                    for item in value.values()
                    if isinstance(item, ASTNode)
                ):
                    return True
        return False

    def _map_effect_type_spec(
        self,
        node,
        lexical_specs: dict[str, TypeSpec | None],
    ) -> TypeSpec | None:
        """Resolve an expression type in the callable being inspected.

        The ordinary codegen resolver describes the function currently being
        emitted, not a transitive helper whose AST is being audited for effects.
        Respect that helper's parameter/local bindings first, then fall back to
        the established expression inference for globals and constructors.
        """
        if isinstance(node, Identifier) and node.name in lexical_specs:
            return lexical_specs[node.name]
        if isinstance(node, MemberAccess):
            owner = self._map_effect_type_spec(node.object, lexical_specs)
            if owner is not None and owner.kind == "udt" and owner.name:
                return (self._udt_field_type_specs.get(owner.name) or {}).get(
                    node.member
                )
        if isinstance(node, FuncCall):
            _key, info = self._map_effect_callable_info(node, lexical_specs)
            return_spec = getattr(info, "return_type_spec", None)
            if return_spec is not None:
                return return_spec
        return self._type_spec_from_expr(node)

    def _map_effect_callable_info(
        self,
        node: FuncCall,
        lexical_specs: dict[str, TypeSpec | None],
    ):
        """Resolve a plain UDF or UDT method for transitive effect analysis."""
        callee = node.callee
        if isinstance(callee, Identifier):
            key = callee.name
            return key, self._func_info_map.get(key)
        if isinstance(callee, MemberAccess):
            receiver_spec = self._map_effect_type_spec(
                callee.object, lexical_specs
            )
            receiver_name = self._method_type_name(
                callee.object, receiver_spec, callee.member)
            if receiver_name is not None:
                key = f"{receiver_name}.{callee.member}"
                return key, self._func_info_map.get(key)
        return "", None

    def _map_effect_callable_specs(
        self,
        func_info,
        call: FuncCall,
        caller_specs: dict[str, TypeSpec | None],
    ) -> dict[str, TypeSpec | None]:
        """Build the inspected callee's lexical TypeSpec environment.

        Declared and already-inferred parameter specs are authoritative.  Any
        unresolved slot is filled from this exact call's argument in the
        caller's lexical environment, which also lets an untyped map flow
        through multiple helper layers before analyzer call-site inference has
        materialized every nested parameter.
        """
        func_node = func_info.node
        params = list(func_node.params) if func_node is not None else []
        declared_specs = list(getattr(func_info, "param_type_specs", ()) or ())
        result: dict[str, TypeSpec | None] = {
            param: declared_specs[index] if index < len(declared_specs) else None
            for index, param in enumerate(params)
        }

        is_method = bool(getattr(func_info, "is_udt_method", False))
        if is_method and isinstance(call.callee, MemberAccess):
            binding = self._bind_typed_method_args(func_info, call)
            positional = [call.callee.object, *binding.args_by_param]
        else:
            positional = list(call.args)
        for index, actual in enumerate(positional):
            if index >= len(params) or result[params[index]] is not None:
                continue
            result[params[index]] = self._map_effect_type_spec(
                actual, caller_specs
            )

        if not is_method:
            for name, actual in call.kwargs.items():
                if name not in params:
                    continue
                if result[name] is None:
                    result[name] = self._map_effect_type_spec(
                        actual, caller_specs
                    )

        # Direct callable locals already carry analyzer-owned lexical
        # provenance.  They override same-named parameters/globals exactly as
        # they do during real function emission.
        result.update(self._func_collection_types.get(func_info.name, {}))
        return result

    def _array_arg_kind(self, node, depth: int = 0) -> str:
        """What the array ``node`` is: ``"fresh"`` for one no variable holds (a
        new array of a built-in or of a user function), or
        a lifetime-owning slice window that can safely be staged by value,
        ``"alias"`` for a user function's array that a variable may hold (it
        returns its argument or a global) or a selection of a held and a
        fresh array, ``"value"`` for one that a request or ``concat`` gives by
        value, and ``"keep"`` for every other argument, which keeps the
        lowering it had: a variable, a field, ``na``, the array ``concat`` was
        given, one a request holds."""
        annotation = history_annotation(node)
        if annotation is not None:
            # A copy of an array's history for the callee (collection_history.py);
            # at a zero offset, the variable itself.
            return ("keep" if literal_offset(node) == 0 or annotation["use"] != "copy"
                    else "fresh")
        if drawing_all_kind(node) is not None:
            return "fresh"  # A snapshot of the live drawings.
        if isinstance(node, Ternary):
            kinds = {self._array_arg_kind(node.true_val, depth),
                     self._array_arg_kind(node.false_val, depth)}
            if "alias" in kinds or len(kinds) > 1:
                # A C++ conditional of a held and a fresh array copies the
                # held one; TradingView passes that array itself.
                return "alias"
            return kinds.pop()
        if not isinstance(node, FuncCall) or depth > 8:
            return "keep"
        if id(node) in self._array_widths.converted_requests:
            return "fresh"
        callee = node.callee
        info = None
        if isinstance(callee, Identifier):
            info = self._func_info_map.get(callee.name)
        elif isinstance(callee, MemberAccess):
            spec, info = self._typed_user_method_info(callee.object, callee.member)
            if info is not None:
                return self._returned_array_kind(info, depth + 1)
            namespace = ValueBindings.namespace_name(callee.object)
            if namespace == "request" and callee.member in ("security", "security_lower_tf"):
                return "keep" if self._request_holds_array(node) else "value"
            if (callee.member == "slice"
                    and (namespace == "array" or (spec is not None and spec.kind == "array"))
                    and getattr(self, "_uses_array_slice_views", False)):
                # A returned view owns its backing lifetime while retaining sharing.
                return "fresh"
            built_in = (namespace in BUILTIN_NAMESPACES - {"request"}
                        or (spec is not None and spec.kind in ("array", "map", "matrix")))
            if built_in and callee.member not in ("concat", "slice"):
                # Every other built-in that gives an array makes it.
                return "fresh"
            if callee.member == "concat" and (
                    namespace == "array" or (spec is not None and spec.kind == "array")):
                # It gives the array that it was given first.
                first = (callee.object if namespace is None
                         else node.args[0] if node.args else node.kwargs.get("id1"))
                return "keep" if self._array_arg_kind(first, depth + 1) == "keep" else "value"
        if info is None:
            return "keep"
        return self._returned_array_kind(info, depth + 1)

    def _request_holds_array(self, node: FuncCall) -> bool:
        """Whether the chart reads the array of the request ``node`` in the member
        that holds it, which a ``T&`` takes. Any other read gives the array by
        value: one that stops the run where data is missing, one of a request that
        finds its timeframe during the run or whose array can be ``na``, and one
        that the lines of another request run too (``_asked_inside``)."""
        if UNPINNED_ANNOTATION in (node.annotations or {}):
            return False
        item = self._security_by_payload.get(id(_request_payload(node)))
        return item is None or not (
            item.get("series_tf_sites") or item.get("runtime_context")
            or item.get("ignore_timeframe_node") is not None
            or item["sec_id"] in self._asked_by_lines)

    def _returned_array_kind(self, func_info, depth: int) -> str:
        """``"fresh"`` when a user function returns an array it creates: its
        value is a fresh array, or a local declared as one and never
        reassigned; ``"alias"`` otherwise (a user function's array reaches
        its caller as a C++ temporary, which no ``T&`` took)."""
        fdef = getattr(func_info, "node", None)
        body = list(getattr(fdef, "body", None) or ())
        if not body:
            return "alias"
        last = body[-1]
        value = (last.expr if isinstance(last, ExprStmt)
                 else last.value if isinstance(last, VarDecl) else None)
        if isinstance(value, Identifier):
            declaration = ValueBindings.declaration_of(value)
            decls = [s for s in body if isinstance(s, VarDecl)
                     and (id(s), s.name) == declaration]
            reassigned = any(
                isinstance(n, Assignment) and isinstance(n.target, Identifier)
                and ValueBindings.write_declaration(n.target) == declaration
                for stmt in body for n, _depth in iter_ast_nodes(stmt))
            if len(decls) != 1 or reassigned:
                return "alias"
            value = decls[0].value
        if not isinstance(value, (FuncCall, Ternary)):
            return "alias"
        return "fresh" if self._array_arg_kind(value, depth) == "fresh" else "alias"

    def _binds_fresh_array_to_reference(self, func_info, arg_nodes: list, call: FuncCall,
                                        first_param: int = 0) -> bool:
        """Whether a call passes a temporary array to a parameter its callee
        takes as ``std::vector<T>&``. Pine arrays are references: a callee's
        changes to a variable's array reach the caller, so the parameter stays
        a reference. A new array, and one that a call or a selection gives,
        is a C++ temporary, which binds to no ``T&``; staging the call
        (``_ordered_user_call_expr``) binds it to a named forwarding
        reference. Where the callee changes an array that a variable holds
        too, the temporary is one more name of it (``_named_array``)."""
        if func_info is None:
            return False
        for offset, arg in enumerate(arg_nodes):
            index = first_param + offset
            if arg is None or not self._hands_on_array(func_info, index, arg, call):
                continue
            if (self._is_na_expr(arg) or self._array_arg_kind(arg) != "keep"
                    or self._selection_contains_na(arg)
                    or self._arrays_have_names and not isinstance(arg, Identifier)):
                return True
        return False

    def _hands_on_array(self, func_info, index: int, arg, call: FuncCall) -> bool:
        """Whether ``call`` hands ``arg`` to a ``std::vector<T>&``, parameter
        ``index`` of ``func_info``. A parameter without a type takes an array
        in one call and may take a number in the next."""
        params = list(getattr(getattr(func_info, "node", None), "params", None) or ())
        if (func_info.name, index) in self._array_ids.parameters:
            return False
        if (index < len(params)
                and params[index] in self.ctx.func_series_vars.get(func_info.name, ())):
            return False
        spec = self._call_param_spec(
            func_info, index, self._callable_target_callsite_idx(func_info, call),
            self._called_param_specs(call))
        if spec is None or spec.kind != "array":
            declared = self.ctx.func_declared_param_type_specs.get(func_info.name, ())
            if (isinstance(arg, Identifier)
                    or index < len(declared) and declared[index] is not None):
                return False
            spec = self._type_spec_from_expr(arg)
        return spec is not None and spec.kind == "array"

    def _named_array(self, func_info, index: int, arg, cpp: str, call: FuncCall) -> str:
        """The C++ ``cpp`` of the array ``arg`` as an argument. What is no
        variable is one more name of its array: a field that the callee gives
        another array does not take the parameter with it."""
        cpp = self._script_array(arg, cpp)
        if (not self._arrays_have_names or isinstance(arg, Identifier)
                or not self._hands_on_array(func_info, index, arg, call)):
            return cpp
        return f"{self._name_array_cpp}({cpp})"

    # The drawing types a callable takes as ``T&`` (emit_top: a parameter of
    # a type outside the user types is a reference).
    _REFERENCE_DRAWING_PARAMS = frozenset({"line", "box", "label", "linefill", "chart.point"})

    def _drawing_arg_is_temporary(self, arg) -> bool:
        """Whether the C++ of the drawing argument ``arg`` is a prvalue no
        ``T&`` takes: a history read or the current slot of a history-read
        variable (``b[1]``, ``b[0]``: ``Series::operator[]`` returns a copy),
        a new or copied drawing or chart point, a user call's result, or a
        selection with such an arm. A variable, a field and a collection
        element are lvalues, which compiled before and keep their C++."""
        if isinstance(arg, Subscript):
            return True
        if isinstance(arg, Identifier):
            return self._identifier_reads_series(arg)
        if isinstance(arg, Ternary):
            return (self._drawing_arg_is_temporary(arg.true_val)
                    or self._drawing_arg_is_temporary(arg.false_val))
        if not isinstance(arg, FuncCall):
            return False
        func_name, namespace = self._resolve_callee(arg.callee)
        if namespace in DRAWING_NS and func_name in ("new", "copy"):
            return True
        if self._is_chart_point_callee(arg.callee):
            return True
        if namespace is None and func_name in self._func_info_map:
            return True
        return (isinstance(arg.callee, MemberAccess)
                and self._typed_user_method_info(
                    arg.callee.object, arg.callee.member)[1] is not None)

    def _binds_temporary_drawing_to_reference(self, func_info, arg_nodes: list,
                                              first_param: int = 0) -> bool:
        """Whether a call passes a temporary drawing (``_drawing_arg_is_temporary``)
        to a drawing parameter its callee takes as ``T&``: staging the call
        (``_ordered_user_call_expr``) binds it to a named forwarding
        reference. The handle is an arena id and Pine forbids reassigning a
        parameter, so the callee reads the drawing the argument names
        (udth_drawparam). A history-read parameter takes a Series bridge
        instead."""
        if func_info is None:
            return False
        specs = list(getattr(func_info, "param_type_specs", ()) or ())
        params = (list(func_info.node.params)
                  if getattr(func_info, "node", None) is not None else [])
        series = self.ctx.func_series_vars.get(func_info.name, set())
        for offset, arg in enumerate(arg_nodes):
            index = first_param + offset
            spec = specs[index] if index < len(specs) else None
            if (arg is None or spec is None or spec.kind != "udt"
                    or spec.name not in self._REFERENCE_DRAWING_PARAMS
                    or (index < len(params) and params[index] in series)):
                continue
            if self._drawing_arg_is_temporary(arg):
                return True
        return False

    def _expr_contains_user_call(self, node) -> bool:
        """Whether an expression calls a user function or method, which may
        have effects: C++ leaves the order of sibling call arguments
        unspecified (g++ evaluates the right one first), where Pine evaluates
        them as written."""
        if node is None:
            return False
        return any(
            isinstance(part, FuncCall)
            and self._map_effect_callable_info(part, {})[1] is not None
            for part in self._walk_ast(node)
        )

    def _call_arg_tokens(self, count: int, *texts: str) -> list[str]:
        """``count`` new names for arguments bound ahead of their call. None of
        them stands in ``texts`` or is a name of the script."""
        occupied = "\n".join(texts)
        authored = getattr(self, "_safe_name_occupied", ())
        counter = getattr(self, "_ordered_call_arg_counter", 0)
        tokens: list[str] = []
        while len(tokens) < count:
            token = f"__pf_call_arg_{counter}"
            counter += 1
            if token not in occupied and token not in authored:
                tokens.append(token)
        self._ordered_call_arg_counter = counter
        return tokens

    # The built-in functions whose C++ puts the arguments into a call, an
    # operator or a template, which leaves their order open.
    _OPEN_ORDER_NAMESPACES = frozenset({
        "array", "matrix", "math", "str", "color", "ta", "log", "strategy",
        *DRAWING_NS,
    })
    # Of these, the ones that copy one argument after the other already.
    _CALLS_IN_ORDER = frozenset({
        ("array", "new"), ("array", "from"), ("math", "min"), ("math", "max"),
        ("str", "pos"), ("str", "split"), ("color", "new"), ("color", "from_gradient"),
        *(("array", name) for name in ARRAY_NEW_CTORS),
        # ``concat`` gives its first array back and ``get`` an element of its
        # array, as a value when the call has just made that array: a name
        # would hide that.
        ("array", "concat"), ("array", "get"),
    })

    def _call_parts(self, node: FuncCall) -> list:
        """The receiver and the arguments of a built-in call in the order of
        the function's parameter list, which is the order Pine works them out
        in, also when they are named in another order. Empty when there is
        nothing to order here: no part sees another one's effect, the lowering
        takes them one after the other already, or the call is one of a script
        function or of a map (``_ordered_user_call_expr``,
        ``_map_param_method_expr``)."""
        callee = node.callee
        method = (isinstance(callee, MemberAccess)
                  and not self._names_a_namespace(callee.object))
        parts = [*([callee.object] if method else ()), *node.args]
        if not self._parts_need_order([*parts, *node.kwargs.values()]):
            return []
        name = getattr(callee, "member" if isinstance(callee, MemberAccess) else "name", None)
        if method:
            spec = self._type_spec_from_expr(callee.object)
            if spec is None or id(node) in self._wide_method_call_bindings():
                return []
            namespace = spec.name if spec.kind == "udt" else spec.kind
        else:
            namespace = (member_path(callee.object)
                         if isinstance(callee, MemberAccess) else None)
        if namespace in DRAWING_NS and name in DRAWING_METHODS_BY_TYPE[namespace][1]:
            return []
        if (namespace, name) == ("strategy", "exit") and exit_alert_texts(node):
            # One pass in _call_keeping_effects orders the whole call. Staging
            # just the mutations here could move one ahead of a failing read.
            return []
        if ((namespace, name) in self._CALLS_IN_ORDER
                or not (namespace in self._OPEN_ORDER_NAMESPACES
                        or (namespace, name) == ("chart.point", "new")
                        or (namespace is None and name in ("time", "time_close")
                            and name not in self._func_names))):
            return []
        places = {parameter: place for place, parameter in enumerate(
            self._builtin_parameters(namespace, name, node))}
        parts.extend(value for _, value in sorted(
            node.kwargs.items(), key=lambda item: places.get(item[0], len(places))))
        return parts

    def _builtin_parameters(self, namespace: str | None, name: str, node: FuncCall):
        """The parameter list of a built-in function, as Pine documents it."""
        if namespace == "array":
            return sigs.ARRAY_METHOD_PARAMETERS.get(name, ())
        if namespace == "matrix":
            return (MATRIX_RECEIVER_KEYWORD.get(name, "id"),
                    *MATRIX_METHOD_KWARGS.get(name, ()))
        if namespace == "color":
            return COLOR_PARAMETERS.get(name, ())
        if namespace == "chart.point":
            return ("time", "index", "price")
        if namespace in DRAWING_NS:
            return (self._drawing_ctor_parameters(namespace, node) if name == "new"
                    else ("id", *_DRAWING_METHOD_PARAMS.get((namespace, name), ())))
        return sigs.get_param_names(namespace, name) or ()

    def _reference_parameters(self, func_info) -> set[int]:
        """The parameters that take their argument's own storage: one whose
        past the body reads, an array, a map or a matrix."""
        params = list(getattr(func_info.node, "params", None) or ())
        series = self.ctx.func_series_vars.get(func_info.name, set())
        specs = list(getattr(func_info, "param_type_specs", ()) or ())
        return {
            index for index, name in enumerate(params)
            if name in series
            or (index < len(specs) and specs[index] is not None
                and specs[index].kind in ("array", "map", "matrix"))
        }

    def _unread_parameters(self, func_info) -> set[int]:
        """The parameters the text of the body never mentions. Pine does not
        work their arguments out. A method's receiver is not one of them. What
        a request asks for belongs to the text, as the script wrote it."""
        cache = self.__dict__.setdefault("_unread_parameters_cache", {})
        unread = cache.get(func_info.name)
        if unread is None:
            mentioned, pending = set(), list(func_info.node.body)
            while pending:
                for part, _depth in iter_ast_nodes(pending.pop()):
                    if isinstance(part, Identifier):
                        mentioned.add(part.name)
                    elif (_request_name(part)
                          and (written := written_payload(part)) is not _request_payload(part)):
                        pending.append(written)
            first = 1 if getattr(func_info, "is_udt_method", False) else 0
            unread = cache[func_info.name] = {
                index for index, name in enumerate(func_info.node.params)
                if index >= first and name not in mentioned
            }
        return unread

    def _missing_argument_expr(self, func_info, index: int, call: FuncCall) -> str | None:
        """The missing value of parameter ``index``'s type, or ``None`` for a
        type that has none here."""
        specs = getattr(func_info, "param_type_specs", ()) or ()
        spec = specs[index] if index < len(specs) else None
        types = getattr(func_info, "param_types", ()) or ()
        declared = self.ctx.func_declared_param_type_specs.get(func_info.name, ())
        site = self._callable_target_callsite_idx(func_info, call)
        if site is not None and (index >= len(declared) or declared[index] is None):
            # An untyped parameter has the type this call gives it.
            own = self.ctx.func_callsite_param_types.get((func_info.name, site), ())
            given = self.ctx.func_callsite_param_specs.get((func_info.name, site), ())
            if index < len(own) and own[index] in (
                    PineType.INT, PineType.FLOAT, PineType.BOOL,
                    PineType.STRING, PineType.COLOR):
                spec, types = None, own
            elif index < len(given) and given[index] is not None:
                spec = given[index]
        if spec is None:
            cpp_type = PINE_TYPE_TO_CPP.get(types[index]) if index < len(types) else "double"
        elif (spec.kind == "udt" and spec.name not in self._udt_defs
                and spec.name not in DRAWING_TYPE_TO_CPP):
            return None
        else:
            cpp_type = self._type_spec_to_cpp(self._array_param_spec(func_info, index, spec))
        return (self._visit_rhs_value(NaLiteral(), target_cpp_type=cpp_type)
                if cpp_type is not None else None)

    def _ordered_user_call_expr(
        self,
        call_head: str,
        arg_nodes: list,
        arg_exprs: list[str],
        *,
        func_info=None,
        call: FuncCall | None = None,
        force_stage: bool = False,
    ) -> str:
        """Emit a user call with deterministic argument evaluation when needed.

        ``arg_nodes``/``arg_exprs`` are in the order of the parameter list of
        ``func_info``. That is the order Pine works them out in, before the
        body and once each, also when ``call`` names them in another order.
        An argument with an effect is left out when the body never mentions
        its parameter: the missing value of its type stands in its place.
        ``force_stage`` binds every argument, for a callee that takes a
        reference to one no variable holds.
        """
        if call is not None and getattr(func_info, "node", None) is not None:
            for index in sorted(self._unread_parameters(func_info)):
                if (index >= len(arg_nodes)
                        or not self._expr_has_ordered_effect(arg_nodes[index])):
                    continue
                missing = self._missing_argument_expr(func_info, index, call)
                if missing is None:
                    continue
                arg_nodes = [*arg_nodes[:index], NaLiteral(), *arg_nodes[index + 1:]]
                arg_exprs = [*arg_exprs[:index], missing, *arg_exprs[index + 1:]]
                # An array parameter takes a reference, also to an empty one.
                force_stage = force_stage or missing.startswith("std::vector<")
        needs_order = self._parts_need_order(arg_nodes)
        bind_all = force_stage or (
            len(arg_exprs) > 1
            and any(self._expr_contains_map_operation(node) for node in arg_nodes))
        if not (bind_all or needs_order):
            return f"{call_head}({', '.join(arg_exprs)})"

        bound = [index for index, node in enumerate(arg_nodes)
                 if bind_all or not self._part_is_order_free(node)]
        tokens = self._call_arg_tokens(len(bound), call_head, *arg_exprs)
        references = (self._reference_parameters(func_info)
                      if needs_order and func_info is not None else ())
        passed = list(arg_exprs)
        for index, token in zip(bound, tokens):
            passed[index] = token
        lowered = f"{call_head}({', '.join(passed)})"
        for index, token in reversed(list(zip(bound, tokens))):
            held = ("auto&&" if not needs_order or index in references
                    else self._ordered_part_decl(arg_nodes[index]))
            lowered = (
                f"[&]({held} {token})->decltype(auto){{ "
                f"return {lowered}; }}(({arg_exprs[index]}))"
            )
        return lowered

    def _refuse_other_argument(self, func_info, param_index: int, arg_node) -> None:
        """An array, a matrix or a map has its own type alone: a parameter
        written as another one does not take it, and neither does the C++. Two
        that are one type there stay, and so do the two widths of a whole
        number."""
        declared = self.ctx.func_declared_param_type_specs.get(func_info.name, ())
        written = declared[param_index] if param_index < len(declared) else None
        found = self._other_collection(
            self._array_param_spec(func_info, param_index, written), arg_node)
        if found is None or public_type_name(found[1]) == public_type_name(written):
            return
        argument, given = found
        self._codegen_error(expr_start(argument), *render_diagnostic("PF-E2095", {
            "function_name": func_info.node.name,
            "argument_type": public_type_name(given),
            "parameter_type": public_type_name(written),
            "name": func_info.node.params[param_index],
        }))

    def _visit_param_arg(self, func_info, param_index: int, arg_node,
                         call_node: FuncCall) -> str:
        """The C++ of one argument of a script function or method, for a
        parameter that is not passed as a ``Series``.

        A number takes the width of its parameter, and a missing one stays
        missing: a NaN or a 64-bit na put into an ``int`` as it is would lose
        that. A whole number written in the script keeps its text. Pine
        ``color`` parameters are integers in the emitted signature too."""
        self._refuse_other_argument(func_info, param_index, arg_node)
        site = self._callable_target_callsite_idx(func_info, call_node)
        param_spec = self._array_param_spec(
            func_info, param_index,
            self._call_param_spec(
                func_info, param_index, site, self._called_param_specs(call_node)))
        nullable = self._array_ids.parameters.get((func_info.name, param_index))
        if nullable is not None and (param_spec is None or param_spec.kind == "array"):
            vector = self._type_spec_to_cpp(param_spec or nullable)
            cpp = self._visit_rhs_value(
                arg_node, target_cpp_type=f"_PFArrayHistoryValue<{vector}>")
            # A ``?:`` is written in the parameter's own type.
            return cpp if isinstance(arg_node, Ternary) else self._script_array(arg_node, cpp)
        number_cpp = self._func_param_int_cpp_type(func_info, param_index, site)
        params = getattr(func_info.node, "params", None) or ()
        key = (id(func_info.node), params[param_index]) if param_index < len(params) else None
        # The parameter has the type of this call while its argument is
        # written, which can hold another call of the same function.
        previous = self._index_int_widths.get(key)
        number_cpp = self._index_int_type(number_cpp, key)
        try:
            if (param_spec is not None
                    and (param_spec.kind in {"map", "matrix"}
                         or self._selection_contains_na(arg_node))):
                # A map, a matrix and a value that can be a bare ``na`` are
                # written in the parameter's own type, declared or learned from
                # the calls: a bare ``na`` would be ``na<double>()``.
                cpp = self._visit_rhs_value(
                    arg_node,
                    target_cpp_type=number_cpp or self._type_spec_to_cpp(param_spec))
            else:
                cpp = self._visit_expr(arg_node)
            if number_cpp is None:
                if param_spec != TypeSpec.primitive("float"):
                    return self._named_array(func_info, param_index, arg_node, cpp, call_node)
                # A float receiver has no width of its own there.
                number_cpp = "double"
            if number_cpp != "double":
                cpp = self._index_int_in_slot(arg_node, cpp)
            return self._coerce_raw_slot(cpp, arg_node, number_cpp)
        finally:
            if key in self._index_int_widths:
                self._index_int_widths[key] = previous

    def _visit_typed_method_param(
        self,
        func_info,
        call_node: FuncCall,
        arg_node,
        param_index: int,
    ) -> str:
        """Lower one typed-method parameter with history-Series awareness."""
        param_name = (
            func_info.node.params[param_index]
            if func_info.node is not None
            and param_index < len(func_info.node.params)
            else None
        )
        param_specs = list(
            getattr(func_info, "param_type_specs", ()) or ()
        )
        param_spec = (
            param_specs[param_index]
            if param_index < len(param_specs)
            else None
        )
        method_series = self.ctx.func_series_vars.get(func_info.name, set())
        if (param_name not in method_series
                or (param_spec is not None
                    and param_spec.kind in {"map", "matrix"})):
            return self._visit_param_arg(
                func_info, param_index, arg_node, call_node)
        return self._visit_series_argument(
            func_info, call_node, arg_node, param_index)

    def _visit_series_argument(
        self,
        func_info,
        call_node: FuncCall,
        arg_node,
        param_index: int,
    ) -> str:
        """Lower one argument whose parameter the called body reads with
        history, as a reference to the Series that keeps the history."""
        expected_cpp_type = self._series_param_element_cpp_type(
            func_info,
            param_index,
            self._callable_target_callsite_idx(func_info, call_node),
            self._called_param_specs(call_node),
        )
        kind = self._series_argument_kind(
            func_info, call_node, getattr(self, "_active_func_name", None),
            self._current_instance_name)
        if (getattr(func_info, "is_udt_method", False)
                and (kind, id(call_node), param_index, self._current_instance_name)
                not in self._inline_history_member_by_key):
            # A method whose receiver has a type only here, or a call that a
            # request writes out in place, was given no buffer of its own.
            kind = "series_arg"
        if kind == "series_arg" and isinstance(arg_node, Identifier):
            # request.security/request.security_lower_tf own a separate
            # evaluator clock and inline their UDF expressions in
            # security.py.  Preserve the pre-factor direct-Series
            # lowering in the otherwise-emitted helper bodies.
            arg_name = arg_node.name
            if (
                (arg_name in BAR_FIELDS or arg_name in BAR_SERIES_PUSH)
                and expected_cpp_type == "double"
            ):
                return f"_s_{arg_name}"
            safe = self._safe_name(arg_name)
            is_current_series_param = (
                arg_name in self._current_func_series_params
            )
            if (
                is_current_series_param
                and self._current_func_series_param_types.get(arg_name)
                    == expected_cpp_type
            ):
                return safe
            safe = self._call_site_var_name(arg_node, safe)
            if (
                not is_current_series_param
                and self._binding_is_series(arg_name, safe)
                and self._series_type_for(self._storage_name(arg_node)) == expected_cpp_type
            ):
                return safe
        expr_cpp = (
            self._visit_rhs_value(arg_node, target_cpp_type=expected_cpp_type)
            if self._selection_contains_na(arg_node)
            else self._visit_expr(arg_node)
        )
        cpp_type = expected_cpp_type
        bridge_cpp = self._series_bridge_value_expr(expr_cpp, cpp_type)
        member = self._inline_history_member(
            kind, call_node, arg_idx=param_index
        )
        # On the chart the history belongs to this written call, not to the
        # caller's Series object.  The on_bar preamble has already advanced
        # the buffer by one chart slot, so execution replaces that slot
        # rather than pushing a second one.
        write = (
            f"{member}.update(_sv); " if kind == "udf_series_arg"
            else f"if (history_advances_new_bar()) {member}.push(_sv); "
                 f"else {member}.update(_sv); "
        )
        return (
            f"([&]() -> const Series<{cpp_type}>& {{ "
            f"{cpp_type} _sv = {bridge_cpp}; "
            f"{write}"
            f"return {member}; }}())"
        )

    def _visit_udt_method_series_arg(
        self,
        func_info,
        call_node: FuncCall,
        arg_node,
        rest_index: int,
    ) -> str:
        """Backward-compatible wrapper for non-receiver method arguments."""
        return self._visit_typed_method_param(
            func_info,
            call_node,
            arg_node,
            rest_index + 1,
        )

    def _ticker_new(self, node, *, request=False):
        """Render an id, or for a ``request`` the symbol whose bars it reads. No
        feed holds the bars that a data setting asks for: such an id names no
        symbol there, as the id of another type of chart names none."""
        from ..security_contexts import bind_ticker_new

        try:
            args = bind_ticker_new(node)
        except MethodBindError as exc:
            self._codegen_error(node, str(exc))
        render = self._security_tf_runtime_expr if request else self._visit_expr
        body = ["([&]() -> std::string {"]
        for name, arg in args.items():
            if request and not self._security_tf_inventory().index.registration_value(arg):
                slot = "symbol" if name in ("prefix", "ticker") else name
                self._codegen_error(arg, *render_diagnostic("PF-E3079", {
                    "request_name": "security",
                    "expr": f"ticker.new.{slot}",
                }))
            kind = self._infer_type(arg)
            flag = name in ("backadjustment", "settlement_as_close")
            allowed = {"int", "int64_t"} if flag else {"std::string"}
            if kind not in allowed:
                expected = name if flag else "string"
                self._codegen_error(arg, *render_diagnostic("PF-E2095", {
                    "function_name": "ticker.new", "argument_type": kind,
                    "parameter_type": expected, "name": name,
                }))
            cpp_type = "std::string" if kind == "std::string" else "auto"
            body.append(f"const {cpp_type} _pf_{name} = {render(arg)};")
            if flag:
                valid = " || ".join(f"_pf_{name} == {v}" for v in CONSTANT_GROUPS[name].values())
                body.append(f"if (!({valid})) "
                            f'pine_runtime_error(std::string("ticker.new: invalid {name}"));')
        body.append("const auto _pf_symbol = "
                    "::pineforge::source::make_ticker_id(_pf_prefix, _pf_ticker);")
        if not request:
            body.append("std::string _pf_keys;")

        def key(condition, name, value=None):
            # An explicit choice can require data even when the id omits its key.
            if request:
                action = f'return {self._cpp_std_string("ticker.new")};'
            elif value is None:
                return
            else:
                field = self._cpp_string_escape(f',"{name}":{value}')
                action = f'_pf_keys += "{field}";'
            body.append(f"if ({condition}) {action}")

        # TradingView writes the keys of an id's object in alphabetical order.
        if "adjustment" in args:
            matches = []
            for name, value in CONSTANT_GROUPS["adjustment"].items():
                match = f'_pf_adjustment == "{value}"'
                matches.append(match)
                if not request or name != "inherit":
                    key(match, "adjustment", f'"{name}"')
            body.append(f"if (!({' || '.join(matches)})) "
                        'pine_runtime_error(std::string("ticker.new: invalid adjustment"));')
        on, off = (CONSTANT_GROUPS["backadjustment"][member] for member in ("on", "off"))
        if "backadjustment" in args:
            key(f"_pf_backadjustment == {off}", "backadjustment")
            key(f"_pf_backadjustment == {on}", "backadjustment", '"default"')
        if "session" in args:
            key('_pf_session == "regular"', "session")
            key('_pf_session == "extended"', "session", '"extended"')
            body.append('else if (_pf_session != "regular") '
                        'pine_runtime_error(std::string("ticker.new: invalid session"));')
        if "settlement_as_close" in args:
            key(f"_pf_settlement_as_close == {on}", "settlement-as-close", "true")
            key(f"_pf_settlement_as_close == {off}", "settlement-as-close", "false")
        if request:
            body.append("return _pf_symbol;")
        else:
            body.extend(r'''
                if (_pf_keys.empty()) return _pf_symbol;
                std::string _pf_id = "={" + _pf_keys.substr(1) + ",\"symbol\":\"";
                for (unsigned char _pf_c : _pf_symbol) {
                    if (_pf_c < 32) {
                        _pf_id += "\\u00";
                        _pf_id += "0123456789abcdef"[_pf_c >> 4];
                        _pf_id += "0123456789abcdef"[_pf_c & 15];
                    } else {
                        if (_pf_c == '"' || _pf_c == '\\') _pf_id += '\\';
                        _pf_id += _pf_c;
                    }
                }
                return _pf_id + "\"}";
            '''.splitlines())
        return " ".join([*body, "}())"])

    def _visit_func_call(self, node: FuncCall) -> str:
        staged = self._staged_parts_expr(
            node, self._call_parts(node), lambda: self._visit_func_call(node))
        if staged is not None:
            return staged
        live_read = self._emit_drawing_all_read(node)
        if live_read is not None:
            return live_read
        if self._is_table_call(node):
            if self._changes_tables(node):
                return self._emit_table_change(node)
            effects = self._visual_effect_args(node)
            if effects:
                return self._evaluated_and_dropped(effects)
        callee = node.callee
        # Type and storage inventories include later declarations. A namespace
        # at this position cannot borrow a receiver from one of them.
        qualifier = ValueBindings.unbound_qualifier(callee)
        # Nor does a script type that a value of the same name hides.
        has_receiver = (isinstance(callee, MemberAccess)
                        and qualifier not in BUILTIN_NAMESPACES
                        and not ValueBindings.names_namespace(callee.object))
        if has_receiver:
            recv_spec, method_info = self._typed_user_method_info(
                callee.object,
                callee.member,
            )
            if method_info is not None and recv_spec is not None:
                # Pine extension methods are exact type-directed overloads.
                # They must win before collection/drawing builtins; otherwise
                # a user ``array<int>.push`` silently executes push_back.
                return self._emit_typed_user_method_call(
                    node,
                    recv_spec,
                    method_info,
                )
            recv_spec = self._type_spec_from_expr(callee.object)
            if (
                recv_spec is not None
                and recv_spec.kind == "udt"
                and recv_spec.name in self._udt_defs
                and callee.member == "copy"
            ):
                if node.args or node.kwargs:
                    self._codegen_error(
                        node,
                        f"{recv_spec.name}.copy() expects no arguments",
                        hint="Call copy() on the UDT object without arguments.",
                    )
                self._reject_unsupported_udt_copy(recv_spec.name, node)
                return self._emit_udt_copy_expr(
                    recv_spec.name,
                    self._visit_expr(callee.object),
                )
            if (
                recv_spec is not None
                and recv_spec.kind == "map"
                and not isinstance(callee.object, (Identifier, MemberAccess))
                and callee.member in MAP_METHODS
            ):
                # Returned, constructed and selected map IDs are ordinary
                # receivers too. Parenthesize the expression so ternaries and
                # other compound producers remain one C++ receiver expression.
                arg_nodes = self._map_call_arg_nodes(
                    callee.member,
                    node,
                    functional=False,
                )
                receiver = f"({self._visit_expr(callee.object)})"
                return self._map_param_method_expr(
                    receiver,
                    callee.member,
                    arg_nodes,
                    recv_spec,
                    node,
                )
            if recv_spec is not None and recv_spec.kind == "udt" and recv_spec.name:
                mk = f"{recv_spec.name}.{callee.member}"
                fi_u = self._func_info_map.get(mk)
                if fi_u is not None and getattr(fi_u, "is_udt_method", False):
                    fn_cpp = self._udt_method_call_emit_name(fi_u, node)
                    recv_e = self._visit_expr(callee.object)
                    receiver_root = callee.object
                    while isinstance(receiver_root, MemberAccess):
                        receiver_root = receiver_root.object
                    stage_receiver = not isinstance(receiver_root, Identifier)
                    binding = self._bind_typed_method_args(fi_u, node)
                    rest_nodes = list(binding.args_by_param)
                    rest = [
                        self._visit_udt_method_series_arg(
                            fi_u, node, arg, index
                        )
                        for index, arg in enumerate(rest_nodes)
                    ]
                    return self._ordered_user_call_expr(
                        fn_cpp,
                        [callee.object, *rest_nodes],
                        [recv_e, *rest],
                        func_info=fi_u,
                        call=node,
                        # Generated UDT methods accept ``T&``. A constructor or
                        # function-return receiver is a C++ rvalue; bind it to a
                        # named forwarding-reference lambda parameter first so
                        # the method sees a valid lvalue for the full call.
                        force_stage=stage_receiver
                        or self._binds_fresh_array_to_reference(
                            fi_u, rest_nodes, node, first_param=1),
                    )

        # User methods such as ln.slope() take precedence above. For a known
        # drawing method, check the receiver's type before rewriting names
        # such as delete. The handle can come from a variable, a field or
        # another call, as in d.upln.get(0).delete().
        if has_receiver and callee.member in ALL_DRAWING_METHODS:
            recv_spec = self._type_spec_from_expr(callee.object)
            if (recv_spec is not None and recv_spec.kind == "udt"
                    and recv_spec.name in DRAWING_TYPE_TO_CPP):
                return self._emit_drawing_method(
                    recv_spec.name, callee.member, node, receiver=callee.object,
                )

        # Array method on an arbitrary expression receiver, e.g.
        # ``make_array().get(-1)``, ``m.row(0).last()``, or
        # ``(cond ? a : b).get(-1)``. Identifier and member receivers have
        # dedicated paths below; other receiver shapes used to fall through to
        # ``None(...)`` despite carrying a known array spec.
        if (isinstance(callee, MemberAccess)
                and not isinstance(callee.object, (Identifier, MemberAccess))
                and callee.member in ARRAY_METHODS):
            recv_spec = self._type_spec_from_expr(callee.object)
            if recv_spec is not None and recv_spec.kind == "array":
                recv = self._array_for_method(callee.object, callee.member)
                arg_nodes = self._array_method_arg_nodes(callee.member, node)
                args = self._array_method_args(callee.member, arg_nodes, recv_spec)
                return self._array_method_expr(recv, callee.member, args, recv_spec, node)

        # A matrix method on a matrix's history (``(m[1]).get(0, 0)``:
        # collection_history.py), which no other receiver path reaches.
        if (isinstance(callee, MemberAccess)
                and isinstance(callee.object, Subscript)
                and history_annotation(callee.object) is not None
                and callee.member in MATRIX_METHODS):
            recv_spec = self._type_spec_from_expr(callee.object)
            if recv_spec is not None and recv_spec.kind == "matrix":
                return self._matrix_history_method_expr(
                    callee.object, callee.member, recv_spec, node)

        if (isinstance(callee, MemberAccess)
                and isinstance(callee.object, (FuncCall, Ternary))
                and callee.member in MATRIX_METHODS):
            receiver_spec = self._type_spec_from_expr(callee.object)
            if receiver_spec is not None and receiver_spec.kind == "matrix":
                self._check_matrix_method_allowed(callee.member, receiver_spec, node)
                raw_args = self._matrix_method_arg_nodes(callee.member, node)
                arguments = self._matrix_method_args(callee.member, raw_args, receiver_spec)
                matrix_expr = self._visit_expr(callee.object)
                meth_raw = callee.member
                try:
                    return self._matrix_method_expr(
                        matrix_expr, meth_raw, arguments, raw_args, node)
                except IndexError:
                    self._codegen_error(
                        node,
                        f"matrix.{meth_raw}: wrong number of arguments",
                        hint="Check Pine v6 matrix method signature (positional vs keyword).",
                    )

        # chart.point.now/new/from_index/from_time/copy — REAL data (a ChartPoint
        # aggregate). Routed here BEFORE the obj.field.method receiver logic,
        # which would otherwise mis-treat ``chart.point`` as a receiver object
        # and raise on the ``chart.point`` member read (chart ∈ SKIP_NAMESPACES).
        if self._is_chart_point_callee(callee):
            cp_func, _cp_ns = self._resolve_callee(callee)
            return self._emit_chart_point(cp_func, node)

        # obj.field.method(args) — must not lower to namespace::method (loses receiver chain).
        if has_receiver:
            obj = callee.object
            if isinstance(obj, MemberAccess):
                root = obj.object
                root_is_builtin_namespace = (
                    isinstance(root, Identifier)
                    and root.name in (
                    "strategy", "ta", "math", "input", "str", "timeframe", "syminfo",
                    "barstate", "color", "request", "runtime", "array", "matrix", "map",
                    )
                )
                if (
                    root_is_builtin_namespace
                    and root.name == "map"
                    and self._map_identifier_is_visible_binding(node)
                ):
                    root_is_builtin_namespace = False
                if not root_is_builtin_namespace:
                    recv_spec = self._type_spec_from_expr(obj)
                    if (recv_spec is not None and recv_spec.kind == "matrix"
                            and callee.member in MATRIX_METHODS):
                        # A record's matrix takes its places as a variable's does.
                        return self._matrix_history_method_expr(obj, callee.member, recv_spec, node)
                    recv = self._visit_expr(obj)
                    meth = callee.member
                    if (
                        recv_spec is not None
                        and recv_spec.kind == "map"
                        and meth in MAP_METHODS
                    ):
                        arg_nodes = self._map_call_arg_nodes(
                            meth,
                            node,
                            functional=False,
                        )
                        return self._map_param_method_expr(
                            recv,
                            meth,
                            arg_nodes,
                            recv_spec,
                            node,
                        )
                    raw_args = [self._visit_expr(a) for a in node.args]
                    if recv_spec is not None and recv_spec.kind == "array" and meth in ARRAY_METHODS:
                        arg_nodes = self._array_method_arg_nodes(meth, node)
                        return self._array_method_expr(
                            recv,
                            meth,
                            self._array_method_args(meth, arg_nodes, recv_spec),
                            recv_spec, node,
                        )
                    if recv_spec is None:
                        # A builtin namespace's constant lowers to a string
                        # temporary; its emitted type is what the member
                        # would be called on.
                        recv_spec = _spec_for_cpp_param(self._infer_type(obj))
                    if not _member_name_has_lowering(recv_spec, meth):
                        self._refuse_unknown_method(node)
                    args = ", ".join(raw_args)
                    if meth == "delete":
                        meth = "_delete_"
                    return f"{recv}.{meth}({args})"
            # obj.method() where obj is a user var/param — not namespace::method
            if isinstance(obj, Identifier):
                oname = obj.name
                receiver_is_visible = (
                    oname != "map"
                    or self._map_identifier_is_visible_binding(node)
                )
                if receiver_is_visible and (
                    oname in self._var_names
                    or oname in self._current_func_param_types
                    or oname in self._current_loop_vars
                    or oname in self._global_member_vars
                ):
                    meth_raw = callee.member
                    # Function parameters have lexical precedence over the
                    # global collection registries.  Route a declared/inferred
                    # ``array<T>`` parameter before consulting same-named
                    # global map/array/matrix entries, and retain its element
                    # TypeSpec for checked reads and mutations.
                    param_spec = getattr(
                        self, "_current_func_param_specs", {}
                    ).get(oname)
                    active_local_shadow = (
                        oname in getattr(
                            self, "_current_func_collection_specs", {}
                        )
                        or oname in getattr(
                            self, "_current_func_collection_shadows", set()
                        )
                    )
                    if (
                        param_spec is not None
                        and param_spec.kind == "array"
                        and not active_local_shadow
                        and meth_raw in ARRAY_METHODS
                    ):
                        arr = self._collection_receiver_expr(oname)
                        arg_nodes = self._array_method_arg_nodes(meth_raw, node)
                        margs = self._array_method_args(
                            meth_raw, arg_nodes, param_spec
                        )
                        return self._array_method_expr(
                            arr, meth_raw, margs, param_spec, node
                        )
                    if (
                        param_spec is not None
                        and param_spec.kind == "map"
                        and not active_local_shadow
                        and meth_raw in MAP_METHODS
                    ):
                        m = self._collection_receiver_expr(oname)
                        arg_nodes = self._map_call_arg_nodes(
                            meth_raw,
                            node,
                            functional=False,
                        )
                        return self._map_param_method_expr(
                            m, meth_raw, arg_nodes, param_spec, node
                        )
                    recv_spec = self._collection_spec_of(obj)
                    # Resolve the lexical TypeSpec once and route by its exact
                    # kind.  Raw membership sets can contain a same-named
                    # binding from another scope; overlapping methods such as
                    # ``get`` must never use those as a tie-breaker.
                    if (
                        recv_spec is not None
                        and recv_spec.kind == "map"
                        and meth_raw in MAP_METHODS
                    ):
                        m = self._array_receiver_expr(obj, oname)
                        arg_nodes = self._map_call_arg_nodes(
                            meth_raw,
                            node,
                            functional=False,
                        )
                        return self._map_param_method_expr(
                            m, meth_raw, arg_nodes, recv_spec, node
                        )
                    if (
                        recv_spec is not None
                        and recv_spec.kind == "array"
                        and meth_raw in ARRAY_METHODS
                    ):
                        arr = self._array_receiver_expr(obj, oname)
                        arg_nodes = self._array_method_arg_nodes(meth_raw, node)
                        margs = self._array_method_args(
                            meth_raw, arg_nodes, recv_spec
                        )
                        return self._array_method_expr(arr, meth_raw, margs, recv_spec, node)
                    if (
                        recv_spec is not None
                        and recv_spec.kind == "matrix"
                        and meth_raw in MATRIX_METHODS
                    ):
                        arr = self._array_receiver_expr(obj, oname)
                        self._check_matrix_method_allowed(meth_raw, recv_spec, node)
                        raw_args = self._matrix_method_arg_nodes(meth_raw, node)
                        margs = self._matrix_method_args(meth_raw, raw_args, recv_spec)
                        try:
                            return self._matrix_method_expr(arr, meth_raw, margs, raw_args, node)
                        except IndexError:
                            self._codegen_error(
                                node,
                                f"matrix.{meth_raw}: wrong number of arguments",
                                hint="Check Pine v6 matrix method signature (positional vs keyword).",
                            )
                    recv_spec = self._type_spec_from_expr(obj)
                    udt_t = (
                        recv_spec.name
                        if recv_spec is not None and recv_spec.kind == "udt"
                        else None
                    )
                    if udt_t is not None:
                        mk = f"{udt_t}.{meth_raw}"
                        fi_u = self._func_info_map.get(mk)
                        if fi_u is not None and getattr(fi_u, "is_udt_method", False):
                            fn_cpp = self._udt_method_call_emit_name(fi_u, node)
                            recv_e = self._visit_expr(obj)
                            binding = self._bind_typed_method_args(fi_u, node)
                            rest_nodes = list(binding.args_by_param)
                            rest = [
                                self._visit_udt_method_series_arg(
                                    fi_u, node, arg, index
                                )
                                for index, arg in enumerate(rest_nodes)
                            ]
                            return self._ordered_user_call_expr(
                                fn_cpp,
                                [obj, *rest_nodes],
                                [recv_e, *rest],
                                func_info=fi_u,
                                call=node,
                                force_stage=self._binds_fresh_array_to_reference(
                                    fi_u, rest_nodes, node, first_param=1),
                            )
                    if recv_spec is None:
                        recv_spec = _spec_for_cpp_param(
                            self._current_func_param_types.get(obj.name)
                        ) or _spec_for_cpp_param(self._infer_type(obj))
                    if recv_spec is None and self._is_uncalled_parameter(obj):
                        # Nothing gives it a type, and nothing runs this.
                        return "na<double>()"
                    if not _member_name_has_lowering(recv_spec, meth_raw):
                        self._refuse_unknown_method(node)
                    args = ", ".join(self._visit_expr(a) for a in node.args)
                    recv = self._visit_expr(obj)
                    meth = meth_raw
                    if meth == "delete":
                        meth = "_delete_"
                    return f"{recv}.{meth}({args})"

        func_name, namespace = self._resolve_callee(callee)
        # The resolver leaves out the name in the middle, but
        # ``strategy.oca.entry`` is no ``strategy.entry``. Only ``strategy`` has
        # functions one group deeper, under names of their own.
        if (isinstance(callee, MemberAccess) and isinstance(callee.object, MemberAccess)
                and ValueBindings.namespace_name(callee.object.object) in BUILTIN_NAMESPACES
                and (namespace != "strategy" or func_name in sigs.STRATEGY_FUNCTIONS)):
            self._refuse_unknown_function(node)

        if func_name in ("na", "nz", "fixnan") and namespace is None and node.args:
            self._check_bool_observer(node, f"{func_name}()", node.args[:1])

        # A float is missing when it is not finite; a drawing asks its arena.
        if func_name == "na" and namespace is None:
            sources = _merge_kwargs(
                node.args, node.kwargs, sigs.get_param_names(None, func_name),
                lambda arg: arg, intrinsic=sigs.get_intrinsic(None, func_name),
            )
            if len(sources) == 1:
                arg, = sources
                cpp_type = self._infer_type(arg)
                if cpp_type == "std::string":
                    # A string na is stored as the empty string (the engine's
                    # ``na<std::string>()``), which has no ``is_na`` overload.
                    # na("") is true, the same as na of a string set to na
                    # (measured on TradingView with owned scripts (2026-12-05)),
                    # so reading the empty string as na is the rule, not a
                    # difference: PF-W5006 is no longer emitted (its catalog
                    # entry stays, as codes are never removed).
                    return f"({self._visit_expr(arg)}).empty()"
                if self._udt_array_field_target(arg) is not None:
                    # Observe the field's ID without dereferencing its array.
                    field = self._visit_mutable_expr(arg)
                    return f"({field}).is_na()"
                drawing = self._drawing_na_expr(arg)
                if drawing is not None:
                    return drawing
                history = self._collection_history_na(arg)
                if history is not None:
                    return history
                if cpp_type == "double":
                    # Inference also returns double for unresolved reads. An
                    # actual integer or reference keeps its own na predicate.
                    return ("([](const auto& _pf_v) { "
                            "if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) "
                            "return !std::isfinite(_pf_v); else return is_na(_pf_v); "
                            f"}})({self._visit_expr(arg)})")
            args = ", ".join(self._visit_expr(a) for a in sources)
            return f"is_na({args})"

        # nz(x) / nz(x, y)
        #
        # x's emitted C++ source is substituted into the surrounding
        # expression, so it must be evaluated EXACTLY ONCE: when x is a
        # stateful call (e.g. a ta.* site lowered to `.compute()`/
        # `.recompute()`), naively embedding {x} twice — once for the
        # is_na() check, once for the non-na branch — invokes that call
        # twice per bar, silently corrupting the indicator's internal state
        # (e.g. nz(ta.sma(v, 50), v) becomes an effective 25-bar SMA: every
        # bar is pushed into the ring buffer twice). An immediately-invoked
        # lambda hoists x into a local `auto` so it is computed once and
        # both branches read the same value; `[&]` is safe here since the
        # lambda is called synchronously and dropped, never escaping.
        # Pine evaluates the replacement y on every call too, na source or
        # not, so a y that is more than a plain read is bound as well: in the
        # ternary it ran only on the bars whose x was na, and a stateful call
        # in it skipped every other bar.
        if func_name == "nz" and namespace is None:
            x = self._visit_expr(node.args[0])
            y = self._visit_expr(node.args[1]) if len(node.args) > 1 else "0.0"
            if cpp_is_plain_read(y):
                return f"([&]{{ auto _nz_v = ({x}); return is_na(_nz_v) ? ({y}) : _nz_v; }}())"
            return (f"([&]{{ auto _nz_v = ({x}); auto _nz_y = ({y}); "
                    f"return is_na(_nz_v) ? _nz_y : _nz_v; }}())")

        # fixnan(x) -> persistent state
        if func_name == "fixnan" and namespace is None:
            return self._visit_fixnan(node)

        # strategy.* calls
        if namespace == "strategy":
            return self._call_keeping_effects(
                node, sigs.get_param_names(namespace, func_name) or (),
                ignored_order_arguments(node),
                lambda: self._visit_strategy_call(func_name, node),
                exit_alert_texts(node).values() if func_name == "exit" else ())

        # ta.tr(handle_na) is dispatched through the standard TA-class path
        # below: the analyzer assigns it a ``ta::TR`` call site (with
        # ``handle_na`` threaded into the constructor); the property form
        # ``ta.tr`` (no parens) stays inline in ``visit_expr`` so its
        # legacy ``handle_na = true`` semantics remain bit-identical.

        # ta.* calls -> member.compute(...)
        site = self._get_ta_site(node)
        if site is not None:
            compute_args = self._ta_compute_args_for_site(site)
            ta_mem = self._ta_member_name(site)
            uses_precalc = self._ta_site_uses_precalc(site)
            if getattr(self, "_precalc_loop_active", False) and uses_precalc:
                return f"_precalc_{ta_mem}[i]"
            step = self._ta_step_cpp(ta_mem, compute_args)
            if uses_precalc:
                return f"(_use_precalc ? _precalc_{ta_mem}[bar_index_] : {step})"
            return step

        # The constructor and the copy of a type of the script are built below.
        own_type = self._builds_own_type(func_name, namespace)

        # math.* calls; a value of the script with that name is no namespace.
        if (namespace == "math" and not own_type
                and ValueBindings.namespace_name(callee.object) is not None):
            return self._visit_math_call(func_name, node)

        # input() / input.* calls -> runtime get_input_*()
        if self._is_input_call_by_name(func_name, namespace):
            title = self._get_input_title(node, var_name=self._current_input_var_name)
            return self._render_input_value(node, func_name, namespace, title)

        # str.* calls, by the same question
        if (namespace == "str" and not own_type
                and ValueBindings.namespace_name(callee.object) is not None):
            return self._visit_str_call(func_name, node)

        # Map method syntax: m.put(key, val) where namespace is the map variable name
        namespace_spec = (
            self._collection_spec_of(callee.object)
            if has_receiver and isinstance(callee.object, Identifier)
            else None
        )
        if (
            namespace == "map"
            and not self._map_identifier_is_visible_binding(node)
        ):
            # A later global named ``map`` is already present in the flat
            # collection registry, but is not yet a lexical receiver here.
            namespace_spec = None
        if (
            namespace_spec is not None
            and namespace_spec.kind == "map"
            and func_name in MAP_METHODS
        ):
            m = self._array_receiver_expr(callee.object, namespace)
            arg_nodes = self._map_call_arg_nodes(
                func_name,
                node,
                functional=False,
            )
            return self._map_param_method_expr(
                m, func_name, arg_nodes, namespace_spec, node
            )

        # map.method(m, args...) — functional form
        if namespace == "map":
            if func_name == "new" or func_name in MAP_METHODS:
                # This dispatch point comes after lexical receiver routing, so
                # a parameter/local/global named ``map`` retains precedence
                # over the built-in namespace.
                arg_nodes = self._map_call_arg_nodes(
                    func_name,
                    node,
                    functional=True,
                )
            if func_name == "new":
                spec = self._type_spec_from_expr(node) or TypeSpec.map(TypeSpec.primitive("string"), TypeSpec.primitive("float"))
                return f"{self._type_spec_to_cpp(spec)}::new_()"
            if func_name in MAP_METHODS:
                m = self._visit_expr(arg_nodes[0])
                spec = self._type_spec_from_expr(arg_nodes[0])
                return self._map_param_method_expr(
                    m, func_name, arg_nodes[1:], spec, node
                )
            # map.new and every map function TradingView declares are
            # handled above. The support checker refuses another name; without
            # that check it is refused here the same way.
            self._codegen_error(expr_start(node), *render_diagnostic(
                "PF-E1057", {"name": func_name}))

        if (
            namespace_spec is not None
            and namespace_spec.kind == "matrix"
            and func_name in MATRIX_METHODS
        ):
            arr = self._array_receiver_expr(callee.object, namespace)
            self._check_matrix_method_allowed(func_name, namespace_spec, node)
            raw_args = self._matrix_method_arg_nodes(func_name, node)
            args = self._matrix_method_args(func_name, raw_args, namespace_spec)
            try:
                return self._matrix_method_expr(arr, func_name, args, raw_args, node)
            except IndexError:
                self._codegen_error(
                    node,
                    f"matrix.{func_name}: wrong number of arguments",
                    hint="Check Pine v6 matrix method signature (positional vs keyword).",
                )

        # Array method syntax: arr.push(val) where namespace is the array variable name
        if (
            namespace_spec is not None
            and namespace_spec.kind == "array"
            and func_name in ARRAY_METHODS
        ):
            arr = self._array_receiver_expr(callee.object, namespace)
            spec = namespace_spec
            arg_nodes = self._array_method_arg_nodes(func_name, node)
            args = self._array_method_args(func_name, arg_nodes, spec)
            return self._array_method_expr(arr, func_name, args, spec, node)

        # Array operations — emit proper C++ vector operations
        if namespace == "array":
            if func_name == "new" or func_name in ARRAY_NEW_CTORS:
                spec = self._type_spec_from_expr(node) or TypeSpec.array(TypeSpec.primitive("float"))
                # The constructor of a wide int array (``_wide_int_array_names``)
                # must spell the declared ``std::vector<int64_t>``: the
                # declaration site names its target here.
                target = getattr(self, "_array_ctor_target_name", None)
                if target is not None:
                    spec = self._widen_array_spec_for_name(target, spec)
                expected = getattr(self, "_array_ctor_expected", None)
                if expected is not None and expected[0] is node:
                    spec = expected[1]
                cpp_type = self._type_spec_to_cpp(spec)
                elem_spec = spec.element if spec.element is not None else TypeSpec.primitive("float")
                self._reject_unknown_element_type(node, elem_spec)
                size_node, value_node = bind_array_constructor_arguments(node, func_name)
                note_list(self, node, cpp_type, 0 if size_node is None else size_node)
                if size_node is not None or value_node is not None:
                    size_arg = (
                        self._array_constructor_arg_expr(size_node)
                        if size_node is not None else "0"
                    )
                    if value_node is not None:
                        self._warn_narrow_int_element(value_node, spec, value_node)
                        init_val = self._collection_element_expr(
                            elem_spec, value_node,
                            render=self._array_constructor_arg_expr,
                        )
                    else:
                        init_val = self._omitted_value_expr(elem_spec)
                    bindings = ""
                    if any(
                        not cpp_is_plain_read(value) for value in (size_arg, init_val)
                    ) and (
                        node.kwargs
                        or self._expr_contains_user_call(size_node)
                        or self._expr_contains_user_call(value_node)
                        or self._parts_need_order((size_node, value_node))
                    ):
                        # C++ function operands have no left-to-right guarantee
                        # (g++ runs the right one first), and Pine evaluates the
                        # arguments of a call in its parameter order even when the
                        # keywords are written reversed. A keyword call, one that
                        # calls a user function, or one whose parts see each
                        # other's effects stages the supplied slots once, in
                        # registered formal order, so a call that may have
                        # effects runs when Pine runs it.
                        # Allocate against authored names without renaming them.
                        occupied = set(getattr(self, "_safe_name_occupied", ()))
                        values = [size_arg, init_val]
                        for index, (name, arg) in enumerate(zip(
                            sigs.ARRAY_NEW_PARAMETERS, (size_node, value_node),
                        )):
                            if arg is None:
                                continue
                            base = f"_pf_array_new_{name}_arg"
                            temporary = base
                            suffix = 2
                            while temporary in occupied:
                                temporary = f"{base}_{suffix}"
                                suffix += 1
                            occupied.add(temporary)
                            bindings += f"auto {temporary} = ({values[index]}); "
                            values[index] = temporary
                        size_arg, init_val = values
                    # A missing size builds an empty array and the run goes on
                    # (TradingView's tape of ``array.new<float>(size=n, ...)``
                    # with ``int n = na`` is an empty array on every bar). An
                    # infinite one counts as missing, as in version 1.16.0. A
                    # size that is present but invalid (negative, beyond size_t,
                    # beyond max_size) keeps its coded stop.
                    construct = _constructor_size_check(f"{cpp_type}()", "size_t") + (
                        f"try {{ return {cpp_type}({list_room('0', '(size_t)(_pf_array_new_size)')}"
                        "(size_t)(_pf_array_new_size), _pf_array_new_value); "
                        "} catch (const std::length_error& _pf_array_new_error) { "
                        '_PF_ARRAY_STOP("size_invalid", "new", _pf_array_new_error.what()); '
                        f"return {cpp_type}(); }} "
                    )
                    constructor = (
                        "[&](auto _pf_array_new_size, auto _pf_array_new_value){ "
                        + construct
                        + f"}}(({size_arg}), ({init_val}))"
                    )
                    if bindings:
                        return f"([&](){{ {bindings}return {constructor}; }}())"
                    return constructor
                return f"{cpp_type}()"
            if func_name == "from":
                spec = self._type_spec_from_expr(node) or TypeSpec.array(TypeSpec.primitive("float"))
                target = getattr(self, "_array_ctor_target_name", None)
                if target is not None:
                    # The declaration's own element type wins over the
                    # argument inference, which cannot see every scalar's
                    # family (a ``color`` variable reads as float there):
                    # ``color[] cs = array.from(c1, c2)`` declares
                    # ``std::vector<int64_t>`` and must construct one.
                    declared = self._collection_spec_for_name(target)
                    if declared is None and getattr(self, "_active_func_name", None) is not None:
                        declared = self._callable_var_collection_spec(
                            target, self._active_func_name
                        )
                    if (declared is not None and declared.kind == "array"
                            and declared.element is not None
                            and declared.element.kind == "primitive"
                            and spec.kind == "array"
                            and declared.element != spec.element):
                        spec = declared
                    spec = self._widen_array_spec_for_name(target, spec)
                expected = getattr(self, "_array_ctor_expected", None)
                if expected is not None and expected[0] is node:
                    spec = expected[1]
                elem_spec = spec.element
                self._reject_unknown_element_type(node, elem_spec)
                for a in node.args:
                    self._warn_narrow_int_element(a, spec, a)
                elems = ", ".join(
                    self._collection_element_expr(elem_spec, a, braced=True)
                    for a in node.args
                )
                cpp_type = self._type_spec_to_cpp(spec)
                note_list(self, node, cpp_type, len(node.args))
                made = f"{cpp_type}{{{elems}}}"
                owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
                # A whole number has a minus zero only where its sign counts.
                signed = elem_spec == TypeSpec.primitive("float") or (
                    self._element_is_double(elem_spec)
                    and any(self._can_be(self._MINUS_ZERO, a, owner) for a in node.args))
                if signed and _minus_zero_in_front(node.args, self._is_fixed_number):
                    return _plain_first_zeros(made)
                return made
            # Method calls: array.method(arr, args...)
            if func_name in ARRAY_METHODS and (
                node.args or node.kwargs or func_name == "copy"
            ):
                all_nodes = self._array_function_arg_nodes(func_name, node)
                if not all_nodes:
                    # A keyword-only call can leave a required slot empty.
                    # Report the first such slot, even when id1 was supplied.
                    names = sigs.ARRAY_METHOD_PARAMETERS[func_name]
                    for keyword in node.kwargs:
                        if keyword not in names:
                            self._collection_argument_error(
                                name_span(node), "array", func_name, "unknown", keyword)
                    all_nodes = [node.kwargs.get(name) for name in names]
                    self._require_arguments(f"array.{func_name}", node, names, all_nodes)
                arr = self._array_for_method(all_nodes[0], func_name)
                spec = self._type_spec_from_expr(all_nodes[0])
                rest = self._array_method_args(func_name, all_nodes[1:], spec)
                return self._array_method_expr(arr, func_name, rest, spec, node)
            if func_name in ARRAY_METHODS:
                # A call without arguments: every array function takes its
                # array first, which TradingView requires.
                receiver = "id1" if func_name in ("concat", "covariance") else "id"
                self._codegen_error(expr_start(node), *render_diagnostic(
                    "PF-E2025", {"key": f"array.{func_name}", "name": receiver}))
            # No registered constructor or method lowering, even if the
            # caller bypassed the support pass.
            self._codegen_error(expr_start(node), *render_diagnostic(
                "PF-E1056", {"name": func_name}))

        # color.* calls
        if namespace == "color":
            return self._visit_color_call(func_name, node)

        # A bare color(...) cast keeps the packed value and the color na.
        # Reuse the integer-slot conversion so missing values survive both
        # floating-point narrowing and integer-width changes.
        if namespace is None and func_name == "color" and func_name not in self._func_names:
            arg = node.args[0] if node.args else node.kwargs.get("x")
            if arg is not None:
                return self._coerce_int_slot_with_cast(
                    self._visit_expr(arg), arg, "int64_t",
                )
            # TradingView's cast is color(x): x has no default.
            self._codegen_error(expr_start(node), *render_diagnostic(
                "PF-E2025", {"key": "color", "name": "x"}))

        # Calls such as line.new(...) and line.get_y2(ln) name the drawing
        # namespace directly. For chart.point.* the namespace is just chart,
        # so check the full callee to distinguish points from other chart calls.
        if namespace in DRAWING_NS:
            return self._emit_drawing_namespace_call(namespace, func_name, node)
        if self._is_chart_point_callee(callee):
            return self._emit_chart_point(func_name, node)
        if namespace == "polyline" and func_name in {"new", "delete"}:
            return self._emit_polyline_call(func_name, node)

        # A bound variant must reach its selected signature even when a
        # builtin has the same spelling.
        if (namespace is None and "bound_user_function" in (node.annotations or {})
                and (id(node) in self.ctx.func_call_cs_map
                     or id(node) in self.ctx.func_inherited_call_names)):
            return self._emit_function_call(node, func_name, namespace)

        # The functions beside constants (``line.new``) were handled above.
        if (namespace in CONSTANT_GROUPS and namespace not in self._udt_defs
                and ValueBindings.call_namespace(node) == namespace):
            self._refuse_unknown_function(node)
        if namespace in SKIP_NAMESPACES or namespace in SKIP_VAR_TYPES:
            # Chart point and polyline calls were handled above. Only tables
            # still have visual methods without a lowering. A receiver can
            # also be a script value or type with the same spelling.
            if (not self._is_table_call(node) and namespace not in self._udt_defs
                    and ValueBindings.call_namespace(node) == namespace):
                self._refuse_unknown_function(node)
            return "0"
        if func_name in SKIP_FUNC_NAMES and namespace is None:
            if "bound_user_function" in (node.annotations or {}):
                return self._emit_function_call(node, func_name, namespace)
            effects = self._visual_effect_args(node)
            if effects:
                return self._evaluated_and_dropped(effects)
            return "0"
        # max_bars_back(var, num): a history-depth DIRECTIVE, not a value.
        # Its effect is captured in CodeGen._compute_max_bars_back_cap (which
        # sizes every Series<T> ring buffer), so the call itself emits nothing.
        if func_name == "max_bars_back" and namespace is None:
            return "0"

        # request.* calls
        if namespace == "request":
            if func_name == "currency_rate":
                marker = request_stop_marker(node)
                marker["message"] = (
                    "request.currency_rate needs currency conversion data "
                    "that PineForge does not have."
                )
                ordered = _merge_kwargs(
                    node.args, node.kwargs, sigs.get_param_names("request", func_name),
                    lambda arg: arg, intrinsic=sigs.get_intrinsic("request", func_name),
                )
                args = [self._visit_expr(arg) for arg in ordered]
                refusal = f"{request_stop(marker)}, na<double>()"
                # Operands that are no text name no currency: evaluating them
                # stops the run.
                if (len(args) not in (2, 3)
                        or any(self._infer_type(arg) != "std::string" for arg in ordered[:2])
                        or (len(args) == 3 and self._infer_type(ordered[2]) not in
                            ("bool", "int", "int64_t", "double"))):
                    effects = [f"(void)({arg})" for arg in args]
                    return f"({', '.join([*effects, refusal])})"
                # Snapshot each operand before evaluating the next. The run
                # stops for a pair without a rate, so only where this is reached.
                ignore = self._coerce_bool_expr(args[2], ordered[2]) if len(args) == 3 else "false"
                account = self._strategy_account_currency_expr()
                if account == CHART_CURRENCY_CPP:
                    # Only a direct account read names the missing currency here.
                    # A saved value holds the chart currency, and two direct
                    # reads still name the same currency.
                    direct = [
                        i for i, arg in enumerate(ordered[:2])
                        if (isinstance(arg, MemberAccess) and arg.member == "account_currency"
                            and ValueBindings.namespace_name(arg.object) == "strategy")
                    ]
                    if len(direct) == 1:
                        args[direct[0]] = '"NONE"'
                return (
                    f"([&]() {{ const std::string _pf_fx_from = {args[0]}; "
                    f"const std::string _pf_fx_to = {args[1]}; "
                    f"const bool _pf_fx_ignore = {ignore}; "
                    f"const auto& _pf_fx_account = {account}; "
                    "return request_currency_rate("
                    "_pf_fx_from, _pf_fx_to, _pf_fx_account, current_bar_.timestamp, _pf_fx_ignore); }())"
                )
            if func_name in ("security", "security_lower_tf"):
                chosen = self._security_call_for_request(node)
                value = (self._security_series_tf_value(chosen, node)
                         if chosen.get("series_tf_sites")
                         else self._request_value_cpp(chosen))
                value = self._security_by_candles(node, chosen, value)
                return self._request_as_read(
                    node, chosen, self._asked_inside(node, chosen, value))
            # request.earnings / dividends / splits / financial reading the
            # series recorded under their key (external_requests).
            if RECORDED_KEY_ANNOTATION in (node.annotations or {}):
                return self._recorded_value_expr(node)
            # Only a declared feed can have a missing data value. A trade's read
            # of one stops the run (external_requests).
            if func_name in NO_DATA_REQUEST_FUNCS or func_name in ABSENT_REQUEST_FUNCS:
                return "na<double>()"
            self._refuse_unknown_function(node)

        # ticker.* calls
        if namespace == "ticker":
            if func_name == "new":
                return self._ticker_new(node)
            # The chart's own id with no data setting is the id as it was.
            if func_name == "modify" and keeps_chart_id(self._security_tf_inventory().index, node):
                return self._visit_expr(bind_ticker_new(node)["tickerid"])
            target = ticker_symbol_arg(node)
            if func_name in self._ticker_id_calls and target is not None:
                ids = [target]
                if func_name == "inherit":
                    ids.insert(0, unread_id(node))
                    self._ids_worked_out.add(id(node))
                ids = [self._visit_rhs_value(part, target_cpp_type="std::string") for part in ids]
                return f"{self._ticker_id_calls[func_name]}({', '.join(ids)})"
            # Only the target is a string. The analyzer carries its modifiers
            # separately to the engine's request registration.
            symbol = resolve_ticker(node).symbol
            if symbol is not None and symbol is not node:
                return self._visit_expr(symbol)
            if symbol is None:
                # Only ticker.standard may leave its symbol out.
                first = "from_tickerid" if func_name == "inherit" else "symbol"
                self._require_arguments(f"ticker.{func_name}", node, (first,), ())
            from ..support_checker import NO_DATA_TICKER_FUNC
            full = f"ticker.{func_name}"
            if full not in NO_DATA_TICKER_FUNC:
                self._refuse_unknown_function(node)
            # The id of another type of chart. A trade's read of it stops the
            # run (external_requests). A request that is only drawn finds no
            # bars under this name; an empty id would be the chart's own.
            return self._cpp_std_string(full)

        # runtime.error() and other runtime.* calls
        if namespace == "runtime":
            if func_name == "error":
                bound = self._bound_arguments(node, sigs.BUILTIN_FUNCTIONS["runtime.error"])
                return f'pine_runtime_error({self._visit_expr(bound["message"])})'
            if not own_type:
                self._refuse_unknown_function(node)

        # year(time) / month(time) / dayofmonth(time) / dayofweek(time) /
        # hour(time[, tz]) / minute(time[, tz]) / second(time[, tz]) /
        # weekofyear(time[, tz]).
        #
        # Pine v6 exposes these names as BOTH variables (current bar) AND
        # functions (arbitrary timestamp). Both forms read the engine's
        # cached ``pine_<field>()`` (session_time.hpp), the variable form
        # through ``BAR_BUILTINS`` in codegen/tables.py, so the numbers
        # agree across both forms.
        #
        # Timezone handling (per Pine v6 reference docs):
        # - Bare form ``hour(time)`` defaults its tz argument to
        #   ``syminfo.timezone`` — the SYMBOL/EXCHANGE timezone, NOT the
        #   chart's display timezone, which the engine keeps in a
        #   ``chart_timezone_`` slot of its own.
        # - Two-arg form ``hour(time, tz)`` always overrides syminfo with
        #   the explicit tz argument.
        # Only the fixed calendar keys can select a pine_* callee.
        if namespace is None and func_name in TIME_FIELD_EXPRS:
            bound = self._bound_arguments(node, sigs.BUILTIN_FUNCTIONS[func_name])
            ts_node = bound.get("time")
            ts_arg = ("current_bar_.timestamp" if ts_node is None else
                      self._coerce_raw_slot(self._visit_expr(ts_node), ts_node, "int64_t"))
            tz_node = bound.get("timezone")
            tz_arg = self._visit_expr(tz_node) if tz_node is not None else None
            if tz_arg is None:
                # 1-arg form — fall back to ``syminfo.timezone`` per TV
                # docs (the EXCHANGE TZ, default "UTC" for the corpus'
                # crypto data; NOT the chart display TZ — that lives in
                # ``chart_timezone_`` on the engine and is intentionally
                # ignored here).
                tz_arg = "syminfo_.timezone"
            # Route through the engine's cached pine_<field>() (session_time.hpp),
            # same as the bare variable forms (BAR_BUILTINS) — free of the
            # per-call setenv+tzset churn (KI-35).
            if func_name == "weekofyear":
                # A covered TradingView tape reports week 1 for an na
                # timestamp in both UTC and America/New_York; the engine's
                # epoch-zero week helper returns 0 / 52 respectively.
                return (
                    f"([&](){{ int64_t _pf_calendar_ts = ({ts_arg}); "
                    f"auto _pf_calendar_tz = ({tz_arg}); "
                    f"if (is_na(_pf_calendar_ts)) return 1; "
                    f"return pine_weekofyear(_pf_calendar_ts, "
                    f"_pf_calendar_tz); }}())"
                )
            return (
                f"([&](){{ int64_t _pf_calendar_ts = ({ts_arg}); "
                f"return pine_{func_name}(is_na(_pf_calendar_ts) ? "
                f"int64_t(0) : _pf_calendar_ts, {tz_arg}); }}())"
            )

        # time(timeframe) or time(timeframe, session[, tz])
        #
        # Timezone of the SESSION argument (Pine v6 reference): "Timezone of
        # the session argument. Can only be used when a session is
        # specified. Optional. The default is syminfo.timezone." So a tz-less
        # ``time(tf, "0930-1600")`` reads the window in the EXCHANGE timezone
        # (America/New_York for NASDAQ/OANDA symbols), not UTC. We keep the
        # tz slot empty (the engine's tf-open/close path is unchanged and an
        # explicit tz still wins) and hand the engine ``syminfo_.timezone`` as
        # the trailing session-default — the same field the tz-less
        # hour()/minute()/dayofweek() forms above resolve against, which the
        # harness populates from runtime_overrides.timezone. For the corpus'
        # crypto data it is "UTC", which keeps that lane byte-identical.
        #
        # Composition: the engine's 7-arg pine_time /
        # pine_time_close take (..., script_tf_, syminfo_.timezone,
        # syminfo_.session). syminfo_.timezone is the tz-less session default
        # above; the pair also lets a D/W/M `tf` WITHOUT a valid session
        # resolve to the SYMBOL's session-day bar open (17:00 ET on OANDA
        # forex, 09:30 ET RTH on equities, 00:00 UTC on 24x7) instead of a
        # UTC calendar floor. A valid session keeps the explicit-tz-else-UTC
        # floor. The pair is wrapped in PF_PINE_TIME_SESSION_DAY_ARGS (prelude,
        # emit_top.py): it expands to ``, syminfo_.timezone, syminfo_.session``.
        #
        if (func_name in ("time", "time_close") and namespace is None
                and (node.args or node.kwargs)):
            lowered = self._time_offset_call(func_name, node)
            if lowered is not None:
                return lowered
            node = self._check_time_bars_back(func_name, node)
        if func_name == "time" and namespace is None and (node.args or node.kwargs):
            tf_e, sess, tz_e = self._time_call_arguments(node, "time")
            return (
                f"pine_time(current_bar_.timestamp, {tf_e}, {sess}, {tz_e}, script_tf_"
                " PF_PINE_TIME_SESSION_DAY_ARGS(syminfo_.timezone, syminfo_.session))"
            )
        # time_close(timeframe) or time_close(tf, session, tz) — same
        # session-tz default as time() above.
        if func_name == "time_close" and namespace is None and (node.args or node.kwargs):
            tf_e, sess, tz_e = self._time_call_arguments(node, "time_close")
            return (
                f"pine_time_close(current_bar_.timestamp, {tf_e}, {sess}, {tz_e}, script_tf_"
                " PF_PINE_TIME_SESSION_DAY_ARGS(syminfo_.timezone, syminfo_.session))"
            )

        # timestamp(year, month, day, hour, minute) → Unix ms
        if func_name == "timestamp" and namespace is None:
            # Each argument binds at the slot of its parameter, whichever way
            # it is written: the numeric overload is (year, month, day, hour,
            # minute, second) and the timezone-first one puts ``timezone`` in
            # front. A keyword used to be read from the compressed list (a
            # skipped ``hour`` moved ``minute`` into its slot) or, for
            # ``timezone`` on the numeric overload, dropped with no
            # diagnostic. A call that binds to no overload is refused first.
            timestamp_record = sigs.BUILTIN_FUNCTIONS["timestamp"]
            self._bound_arguments(node, timestamp_record)
            numeric_params = ("year", "month", "day", "hour", "minute", "second")
            zoned_params = ("timezone", *numeric_params)
            is_tz_first = "timezone" in node.kwargs
            date_string_node = node.kwargs.get("dateString")
            if node.args:
                first_arg_spec = self._type_spec_from_expr(node.args[0])
                if first_arg_spec is not None and first_arg_spec.kind == "primitive" and first_arg_spec.name == "string":
                    is_tz_first = True
                elif isinstance(node.args[0], StringLiteral):
                    is_tz_first = True
                elif self._infer_type(node.args[0]) == "std::string":
                    is_tz_first = True
                # A single string argument is the timestamp(dateString)
                # overload, NOT the timezone-first form.
                if len(node.args) == 1 and not node.kwargs and (
                        is_tz_first or self._is_uncalled_parameter(node.args[0])):
                    date_string_node = node.args[0]

            if date_string_node is not None:
                return self._visit_date_text(node, date_string_node)
            if is_tz_first:
                bound = _bind_kwargs_aligned(
                    node.args, node.kwargs, zoned_params, intrinsic=timestamp_record,
                )
                # timezone-first form requires year, month, and day.
                if len(bound) < 4 or any(a is None for a in bound[:4]):
                    self._codegen_error(
                        node,
                        "timestamp(timezone, ...) requires year, month, and "
                        "day arguments.",
                        hint="Pine v6 signature: timestamp(timezone, year, "
                             "month, day[, hour, minute, second]).",
                    )
                args = [self._visit_expr(a) if a is not None else None for a in bound]
                # Every calendar field lands in an ``int`` inside the lambda.
                fields = [
                    self._coerce_raw_slot(a, bound[i], "int") if a is not None else None
                    for i, a in enumerate(args)
                ]
                tz = args[0]
                yr = fields[1]
                mo = fields[2]
                dy = fields[3]
                hr = fields[4] if len(fields) > 4 and fields[4] is not None else "0"
                mn = fields[5] if len(fields) > 5 and fields[5] is not None else "0"
                sc = fields[6] if len(fields) > 6 and fields[6] is not None else "0"
                return _timestamp_calendar_lambda(
                    tz, yr, mo, dy, hr, mn, sc, self._date_parts_that_can_lack(bound[1:]),
                    self._year_can_be_old(bound[1]))
            else:
                # Numeric form requires year, month, and day (hour/minute/
                # second default to 0). Anything shorter used to emit "0".
                merged = _bind_kwargs_aligned(
                    node.args, node.kwargs, numeric_params, intrinsic=timestamp_record,
                )
                if len(merged) < 3 or any(a is None for a in merged[:3]):
                    self._codegen_error(
                        node,
                        f"timestamp(...) with {len(merged)} argument(s) is "
                        f"not supported — year, month, and day are required.",
                        hint="Pine v6 signature: timestamp(year, month, day"
                             "[, hour, minute, second]); the dateString "
                             "overload is not supported in PineForge.",
                    )
                args = [
                    self._coerce_raw_slot(self._visit_expr(a), a, "int")
                    if a is not None else None
                    for a in merged
                ]
                yr = args[0]
                mo = args[1]
                dy = args[2]
                hr = args[3] if len(args) > 3 and args[3] is not None else "0"
                mn = args[4] if len(args) > 4 and args[4] is not None else "0"
                sc = args[5] if len(args) > 5 and args[5] is not None else "0"
                # No timezone argument: Pine resolves the calendar fields in
                # syminfo.timezone (the EXCHANGE tz), not UTC. This used to be
                # a bare timegm(), which put e.g. timestamp(y, m, d, 8, 0, 0)
                # on a NASDAQ/OANDA symbol 4-5 h early. Same field the tz-less
                # hour()/minute() forms and the tz-first overload above use;
                # "UTC" keeps the timegm fast path so crypto stays identical.
                # (timestamp(dateString) is different: Pine reads a tz-less
                # dateString as GMT+0, which _parse_pine_datestring_ms does.)
                return _timestamp_calendar_lambda(
                    "syminfo_.timezone", yr, mo, dy, hr, mn, sc,
                    self._date_parts_that_can_lack(merged), self._year_can_be_old(merged[0]))

        # A bare barssince(...): the support checker refuses it with this
        # code and its ta.barssince(...) hint, but only warns in a switch
        # arm, so the emitter refuses it too.
        if func_name == "barssince" and namespace is None:
            self._codegen_error(expr_start(node), *render_diagnostic("PF-E1040", {}))

        # A missing drawing uses its default handle; a table uses numeric na.
        if cast_kind := na_reference_cast_kind(node):
            return self._na_value_for_type(self._type_spec_to_cpp(TypeSpec.udt(cast_kind)))
        if na_reference_cast_kind(node, ("table",)):
            return "na<double>()"  # A table has no handle: it is a number.

        # Type cast functions: int(x), float(x), bool(x), string(x)
        if func_name == "int" and namespace is None and node.args:
            # Pine int(na) → na (int form). Evaluate once, propagate na via
            # the engine's int sentinel instead of collapsing NaN to 0. Pine
            # int is 64-bit: int(time) keeps the epoch and int(1.7e12) is
            # 1700000000000, so the cast of a value 32 bits need not hold is
            # an int64_t (``_int_cast_cpp_type``).
            x = self._visit_expr(node.args[0])
            owner = self._func_info_map.get(
                getattr(self, "_active_func_name", "") or "")
            if self._expr_returns_wide_int(
                    node.args[0], owner, set(),
                    getattr(self, "_active_call_site_idx", None)):
                return na_preserving_int_cast(x, "int64_t")
            return na_preserving_int_cast(x, self._int_cast_cpp_type(node))
        if func_name == "float" and namespace is None and node.args:
            value = self._visit_expr(node.args[0])
            value = self._coerce_int_slot(value, node.args[0], "double")
            return f"(double)({value})"
        if func_name == "bool" and namespace is None and node.args:
            # Pine v6 bools are two-state. Explicit bool(int/float) treats na
            # like false, while a raw C++ cast would make NaN truthy.
            x = self._visit_expr(node.args[0])
            return pine_truth_cast(x)
        if func_name == "string" and namespace is None and node.args:
            # Pine string(x) cast — same emission as str.tostring(x), with
            # string passthrough and TV-style "true"/"false" for bools
            # (std::to_string would reject strings / render bools as 0/1).
            arg = node.args[0]
            if self._is_na_expr(arg):
                # ``string(na)`` types an ``na`` as a string (``[string(na),
                # string(na)]`` arms of a tuple): the string na, not
                # ``str.tostring(na)`` ("NaN"), whose formatter a script
                # without str.tostring does not declare.
                return self._visit_rhs_value(arg, target_cpp_type="std::string")
            inferred = self._text_type(arg)
            if inferred == "std::string":
                return self._visit_expr(arg)
            if inferred == "bool":
                self._check_bool_observer(node, "string()", [arg])
                visited = self._bool_text_condition(arg, self._visit_expr(arg))
                return f'(({visited}) ? std::string("true") : std::string("false"))'
            return self._visit_str_call("tostring", node)

        # ta.pivot_point_levels — free function, not a stateful indicator
        if namespace == "ta" and func_name == "pivot_point_levels":
            routed_site = self._get_ta_site(node)
            if routed_site is not None:
                compute_args = self._ta_compute_args_for_site(routed_site)
                return self._ta_step_cpp(self._ta_member_name(routed_site), compute_args)
            if node.kwargs:
                args = _merge_kwargs(
                    node.args,
                    node.kwargs,
                    sigs.get_param_names("ta", "pivot_point_levels"),
                    self._visit_expr,
                    intrinsic=sigs.get_intrinsic("ta", "pivot_point_levels"),
                )
            else:
                args = [self._visit_expr(a) for a in node.args]
            if len(args) >= 4:
                return f'ta::pivot_point_levels({", ".join(args[:4])})'
            if 1 <= len(args) <= 3:
                # Pine overload (type, anchor, developing). Per Pine v6
                # semantics, `developing=false` (the default) means the pivot
                # is computed from the LAST CLOSED period's HLC. With
                # `anchor=true` constant, the "period" is one bar, so we
                # consume the PRIOR bar's HLC via `_s_high[1]`, etc. The
                # analyzer registers high/low/close in `series_bar_fields` so
                # those `Series<double>` members are guaranteed to exist.
                # Previously we passed `current_bar_.high/low/close` which
                # produced TV-shifted-by-one-bar values for every level.
                return (
                    f"ta::pivot_point_levels({args[0]}, _s_high[1], "
                    f"_s_low[1], _s_close[1])"
                )
            return f'ta::pivot_point_levels({", ".join(args)})'

        if namespace == "ta" and not own_type:
            if not sigs.is_intrinsic_function("ta", func_name):
                self._refuse_unknown_function(node)
            return self._copy_without_state(node)

        if namespace == "syminfo":
            if func_name in {"prefix", "ticker"}:
                symbol = self._bound_arguments(node, sigs.SYMINFO_FUNCTIONS[func_name])["symbol"]
                text = self._visit_expr(symbol)
                if self._infer_type(symbol) == "std::string":
                    text = self._ticker_id_symbol(text)
                return f"_pf_derive_{func_name}({text})"
            if not own_type:
                self._refuse_unknown_function(node)

        # str.* fallback now handled by _visit_str_call above

        # matrix.* calls
        if namespace == "matrix":
            if func_name == "new":
                targs = self._template_args_from_call(node)
                elem_spec = (self._type_spec_from_hint_name(f"matrix<{targs[0]}>").element
                             if targs else TypeSpec.primitive("float"))
                self._reject_unknown_element_type(node, elem_spec)
                rows, cols = self._matrix_new_sizes(node)
                matrix_cpp = self._type_spec_to_cpp(TypeSpec.matrix(elem_spec))
                elem_spec = self._held_type_spec(TypeSpec.matrix(elem_spec))
                init = (
                    self._collection_element_expr(elem_spec, node.args[2], render=self._array_constructor_arg_expr)
                    if len(node.args) > 2 else self._omitted_value_expr(elem_spec)
                )
                return f"{matrix_cpp}::new_({rows}, {cols}, {init})"
            matrix_receiver = _matrix_functional_receiver(func_name, node)
            if func_name in MATRIX_METHODS and matrix_receiver is None:
                self._codegen_error(
                    node, f"matrix.{func_name}: wrong number of arguments",
                    hint="Check Pine v6 matrix method signature (positional vs keyword).")
            if func_name in MATRIX_METHODS:
                # A call's result lasts to the end of the expression, so the
                # function reads it there and the call runs once.
                recv_spec = self._type_spec_from_expr(matrix_receiver)
                if ((func_name in MATRIX_NUMERIC_ONLY or func_name == "median")
                        and (recv_spec is None or recv_spec.kind != "matrix")):
                    if isinstance(matrix_receiver, Identifier):
                        recv_name = matrix_receiver.name
                        self._codegen_error(node, f"matrix.{func_name}: receiver '{recv_name}' is not a known matrix variable")
                    self._codegen_error(node, *render_diagnostic("PF-E2095", {
                        "function_name": f"matrix.{func_name}",
                        "argument_type": (public_type_name(recv_spec)
                                          or public_cpp_type_name(self._infer_type(matrix_receiver))),
                        "parameter_type": "matrix<float>",
                        "name": MATRIX_RECEIVER_KEYWORD.get(func_name, "id"),
                    }))
                return self._matrix_history_method_expr(
                    matrix_receiver, func_name, recv_spec, node)
            self._codegen_error(expr_start(node), *render_diagnostic(
                "PF-E1063", {"name": func_name}))

        # log.* calls (log.error, log.warning, log.info). TradingView: "The
        # second overloads of all log.*() functions have the same parameter
        # signature and formatting behaviors as str.format()": log.info(fmt,
        # arg0, ...) logs str.format(fmt, arg0, ...). The one-argument
        # log.info(message) logs its message as is.
        if namespace == "log":
            log_funcs = {"info": "pine_log_info", "warning": "pine_log_warning", "error": "pine_log_error"}
            if func_name in log_funcs:
                message = (node.args[0] if node.args
                           else node.kwargs.get("message", node.kwargs.get("formatString")))
                self._require_arguments(f"log.{func_name}", node, ("message",), (message,))
                if len(node.args) > 1:
                    text = self._str_format_expr(message, node.args[1:], f"log.{func_name}")
                    return f'{log_funcs[func_name]}({text})'
                return f'{log_funcs[func_name]}({self._visit_expr(message)})'
            if not own_type:
                self._refuse_unknown_function(node)

        # An empty timeframe argument denotes the chart period, whether it
        # comes from a literal, an input or a user call. Bind by parameter
        # name and resolve the evaluated string, not the argument's AST form.
        if namespace == "timeframe":
            if (func_name == "from_seconds" and isinstance(callee.object, Identifier)
                    and not ValueBindings.has_value_binding(callee.object)):
                return self._visit_timeframe_from_seconds(node)
            if func_name in ("change", "in_seconds"):
                argument = self._resolve_func_args(
                    node, f"timeframe.{func_name}",
                ).get("timeframe")

                def timeframe_call(tf_arg: str) -> str:
                    if func_name == "change":
                        # Keep the symbol-clock overload for calendar and
                        # session-anchored intraday boundaries. The engine
                        # declares it as PineStrategyHost::tf_change in
                        # <pineforge/source/pine_strategy_host.hpp>; it calls
                        # pineforge::tf_change from <pineforge/timeframe.hpp>.
                        return (
                            f'tf_change({self._timeframe_change_from(node)}, '
                            f'current_bar_.timestamp, {tf_arg}, '
                            'syminfo_.timezone, syminfo_.session)'
                        )
                    return f'tf_to_seconds({tf_arg})'

                if argument is None:
                    return timeframe_call("script_tf_")
                actual = self._type_spec_from_expr(argument)
                if (actual is None and isinstance(argument, MemberAccess)
                        and isinstance(argument.object, Identifier)
                        and self.ctx.identifier_decl_bindings.get(id(argument.object)) is None
                        and ValueBindings.declaration_of(argument.object) is None):
                    variable_spec = sigs.get_variable_type_spec(
                        argument.object.name, argument.member,
                    )
                    if variable_spec is not None:
                        actual = variable_spec
                actual_cpp_type = self._text_type(argument)
                argument_is_string = (
                    actual == TypeSpec.primitive("string")
                    or (actual is None and actual_cpp_type == "std::string")
                )
                if (not isinstance(argument, NaLiteral)
                        and (not argument_is_string or actual_cpp_type == "bool")):
                    # A call-site variant may resolve an untyped helper after
                    # analysis. Check before bool-to-text compatibility can
                    # turn a non-string value into a C++ string.
                    argument_type = (
                        public_type_name(actual)
                        if actual is not None
                        else public_cpp_type_name(actual_cpp_type)
                    )
                    intrinsic = sigs.BUILTIN_FUNCTIONS[f"{namespace}.{func_name}"]
                    parameter = intrinsic.primary.params[0]
                    function_name = intrinsic.name
                    parameter_type = parameter.pine_type.value
                    name = parameter.name

                    self._codegen_error(
                        expr_start(argument),
                        f"Cannot call '{function_name}' with an argument of type {argument_type} "
                        f"for {parameter_type} parameter '{name}'.",
                    )
                argument_cpp = self._visit_rhs_value(
                    argument, target_cpp_type="std::string",
                )
                from ..support_checker import names_timeframe

                if func_name == "in_seconds" and not (
                        isinstance(argument, StringLiteral) and names_timeframe(argument.value)):
                    return self._timeframe_seconds(argument_cpp)
                if cpp_is_plain_read(argument_cpp):
                    # Keep resolved locals and parameters as direct engine
                    # arguments when nonempty. Stable reads can be checked
                    # without introducing another binding.
                    return (
                        f'(({argument_cpp}).empty() ? {timeframe_call("script_tf_")} : '
                        f'{timeframe_call(argument_cpp)})'
                    )
                # A function-return argument can carry state. Evaluate it
                # once before testing emptiness and passing the chosen value.
                call = timeframe_call(
                    "(_pf_timeframe_arg.empty() ? script_tf_ : _pf_timeframe_arg)"
                )
                return (
                    '([&]() { const std::string _pf_timeframe_arg = '
                    f'({argument_cpp}); return {call}; }}())'
                )
            self._refuse_unknown_function(node)

        # UDT constructor: TypeName.new(field=val, ...)
        if namespace in self._udt_defs and func_name == "new":
            return self._emit_udt_constructor(namespace, node)

        # UDT copy: TypeName.copy(obj)
        if namespace in self._udt_defs and func_name == "copy":
            if len(node.args) != 1 or node.kwargs:
                self._codegen_error(
                    node,
                    f"{namespace}.copy(...) expects exactly one object argument",
                    hint="Prefer the canonical object.copy() form.",
                )
            self._reject_unsupported_udt_copy(namespace, node)
            return self._emit_udt_copy_expr(
                namespace,
                self._visit_expr(node.args[0]),
            )

        # Safety net before the generic emitter. Every builtin namespace and
        # bare builtin that codegen knows how to emit has been dispatched (and
        # returned) above; SKIP_NAMESPACES / SKIP_FUNC_NAMES returned "0";
        # user-defined functions live in ``self._func_names`` and UDT
        # constructors/copies were handled via ``self._udt_defs``. Anything
        # still here would be written out verbatim — ``made_up(...)`` or
        # ``qux::frobnicate(...)`` — i.e. an *undeclared C++ symbol*. That is a
        # silent miscompile: the support checker did not reject it, so the user
        # would otherwise only see a cryptic g++ error pointing at generated
        # C++ instead of their Pine line. Reject loudly with the offending
        # node's location. (Note: any script that reached this branch already
        # failed to compile, so the all-green corpus never exercises it — this
        # only converts garbage output into a clean diagnostic.)
        # ``func_name is None`` means the callee is a complex expression the
        # resolver does not reduce to a simple ``name`` / ``ns.name`` — e.g. a
        # chained method call ``m.transpose().copy()`` whose receiver is itself
        # a FuncCall. A type that has the method was dispatched above.
        if (namespace in BUILTIN_NAMESPACES
                and ValueBindings.call_namespace(node) == namespace):
            self._refuse_unknown_function(node)
        if namespace is None and func_name is not None:
            if func_name not in self._func_names:
                self._codegen_error(
                    node,
                    f"Unknown function '{func_name}(...)' — not a PineForge "
                    f"builtin or a user-defined function.",
                    hint="Check the spelling; the function may not be supported "
                         "by PineForge, or needs its namespace (e.g. math./str.).",
                )
        elif namespace is not None and namespace not in self._udt_defs:
            self._codegen_error(
                node,
                f"Unknown call '{namespace}.{func_name}(...)' — '{namespace}' is "
                f"not a PineForge-supported namespace or a user-defined type.",
                hint="Check the spelling; this namespace may not be supported "
                     "by PineForge.",
            )
        elif namespace is not None:
            # A UDT name is a value type, not a namespace: its constructor,
            # copy and typed methods return above.  Anything left is a call
            # the codegen cannot lower; emitting it raw would write the
            # user's type name as a C++ namespace qualifier.
            self._codegen_error(node, *render_diagnostic(
                "PF-E1064", {"ns": namespace, "name": func_name}))
        elif isinstance(callee, MemberAccess):
            self._refuse_unknown_method(node)
        else:
            self._refuse_unknown_function(node)

        return self._emit_function_call(node, func_name, namespace)

    def _emit_function_call(self, node: FuncCall, func_name, namespace) -> str:
        """Emit a function call after resolving its callee."""
        if namespace is None:
            literal = self._constant_round_literal(node) or self._constant_color_literal(node)
            if literal is not None:
                return literal
        # Determine which params are series (need Series<double> arg, not scalar)
        _func_series_param_indices: set[int] = set()
        fi_lookup = self._func_info_map.get(func_name)
        if fi_lookup and fi_lookup.node:
            func_sv = self.ctx.func_series_vars.get(fi_lookup.name, set())
            for p_idx, p_name in enumerate(fi_lookup.node.params):
                if p_name in func_sv:
                    _func_series_param_indices.add(p_idx)

        def _visit_arg_for_series(arg_node, arg_idx):
            """Visit a function argument, returning Series ref for series params."""
            if arg_idx in _func_series_param_indices:
                return self._visit_series_argument(
                    fi_lookup, node, arg_node, arg_idx)
            if fi_lookup is not None:
                return self._visit_param_arg(fi_lookup, arg_idx, arg_node, node)
            return self._visit_expr(arg_node)

        ordered_arg_nodes: list = []
        defaulted_arg_nodes = (
            self._user_call_args_with_defaults(func_name, node)
            if namespace is None and func_name in self._func_names
            else None
        )
        if defaulted_arg_nodes is not None:
            # Omitted parameters take their declared defaults, and keywords
            # land on their own parameters past any omitted one.
            ordered_arg_nodes = list(defaulted_arg_nodes)
            all_args = [
                _visit_arg_for_series(a, i)
                for i, a in enumerate(defaulted_arg_nodes)
            ]
        elif node.kwargs:
            # Try to resolve kwargs using FuncInfo params for user-defined functions
            fi = self._func_info_map.get(func_name)
            if fi and fi.node and fi.node.params:
                param_names = list(fi.node.params)  # params is list[str]
                # Merge kwargs then visit with series awareness
                merged = _merge_kwargs(node.args, node.kwargs, param_names, lambda a: a)
                ordered_arg_nodes = list(merged)
                all_args = [_visit_arg_for_series(a, i) for i, a in enumerate(merged)]
            elif sigs.is_intrinsic_function(namespace, func_name):
                # Known intrinsic — use signature registry for kwargs resolution
                param_names = sigs.get_param_names(namespace, func_name)
                merged = _merge_kwargs(
                    node.args, node.kwargs, param_names, lambda a: a,
                    intrinsic=sigs.get_intrinsic(namespace, func_name),
                )
                ordered_arg_nodes = list(merged)
                all_args = [self._visit_expr(a) for a in merged]
            else:
                # Unknown function: positional args + kwargs values as fallback
                ordered_arg_nodes = [*node.args, *node.kwargs.values()]
                all_args = [
                    _visit_arg_for_series(a, i)
                    for i, a in enumerate(node.args)
                ]
                all_args.extend(
                    self._visit_expr(v) for v in node.kwargs.values()
                )
        else:
            ordered_arg_nodes = list(node.args)
            all_args = [_visit_arg_for_series(a, i) for i, a in enumerate(node.args)]
        if namespace is None and func_name in self._func_names:
            fi = self._func_info_map[func_name]
            call_site_idx = self._callable_target_callsite_idx(fi, node)
            self._coerce_bool_param_args(
                func_name, ordered_arg_nodes, all_args, call_site_idx,
            )
            declared = self.ctx.func_declared_param_type_specs.get(func_name, ())
            variant_param_types = self.ctx.func_callsite_param_types.get(
                (fi.name, call_site_idx), (),
            ) if call_site_idx is not None else ()
            param_specs = getattr(fi, "param_type_specs", ()) or ()
            param_names = fi.node.params if fi.node is not None else ()
            series_params = self.ctx.func_series_vars.get(fi.name, set())
            for index, arg in enumerate(ordered_arg_nodes):
                if (index >= len(all_args) or index >= len(param_names)
                        or (index < len(declared) and declared[index] is not None)
                        or param_names[index] in series_params):
                    continue
                # Match the emitted scalar parameter: a clone's primitive
                # profile takes precedence over the base FuncInfo inference.
                if index < len(variant_param_types) and variant_param_types[index] in {
                    PineType.INT, PineType.FLOAT, PineType.BOOL,
                    PineType.STRING, PineType.COLOR,
                }:
                    is_string_param = variant_param_types[index] == PineType.STRING
                elif index < len(param_specs) and param_specs[index] is not None:
                    is_string_param = self._type_spec_to_cpp(param_specs[index]) == "std::string"
                else:
                    is_string_param = (index < len(fi.param_types)
                                       and fi.param_types[index] == PineType.STRING)
                if is_string_param:
                    all_args[index] = self._legacy_bool_string_value(arg, all_args[index])
        # Every non-null namespace is refused above (unknown namespace, or a
        # member call on a user type), so the emitted head is never qualified.
        # Use safe name for user-defined functions to avoid member name collision
        emit_name = self._func_safe_name(func_name) if func_name in self._func_names else func_name
        # Per-call-site variant: if this function has TA/series calls, call the correct variant
        cs_info = self.ctx.func_call_cs_map.get(id(node))
        dispatch_key = (self._current_instance_name, id(node))
        requested_copy = self._security_called_copy(node)
        if requested_copy is not None:
            emit_name = requested_copy
        elif dispatch_key in self._instance_dispatch:
            # Context-sensitive (call-path) dispatch: the instance pre-pass
            # resolved this nested stateful-helper call to the clone bound to
            # THIS enclosing path's members (see _build_func_instances). This
            # is authoritative — it supersedes the textual-cs threading below,
            # which conflates a callee's own call sites with the enclosing
            # function's call sites for helpers reached through >1 path.
            emit_name = self._instance_dispatch[dispatch_key]
        elif self._active_call_site_idx is not None and cs_info is not None:
            # Inside a per-call-site variant: override the cs_map index with
            # the parent's active call-site index. This ensures sub-functions
            # called from ma_cs6() use their _cs6 variant, not _cs0.
            fname, _ = cs_info
            emit_name = self._func_variant_name(fname, self._active_call_site_idx)
        elif cs_info is not None:
            fname, cs_idx = cs_info
            emit_name = self._func_variant_name(fname, cs_idx)
        elif (self._active_call_site_idx is not None
              and func_name in self._func_names
              and self.ctx.func_call_site_counts.get(func_name, 0) > 1):
            # Inside a per-call-site variant: propagate call-site index to
            # sub-functions that also have variants (for state isolation)
            emit_name = self._func_variant_name(func_name, self._active_call_site_idx)
        call_head = emit_name
        if namespace is None and func_name in self._func_names:
            if self._local_hides_function(func_name, call_head):
                call_head = f"this->{call_head}"
            return self._ordered_user_call_expr(
                call_head,
                ordered_arg_nodes,
                all_args,
                func_info=self._func_info_map.get(func_name),
                call=node,
                force_stage=self._binds_fresh_array_to_reference(
                    self._func_info_map.get(func_name), ordered_arg_nodes, node)
                or self._binds_temporary_drawing_to_reference(
                    self._func_info_map.get(func_name), ordered_arg_nodes),
            )
        return f"{call_head}({', '.join(all_args)})"

    def _local_hides_function(self, name: str, cpp_name: str) -> bool:
        """Whether a parameter, a tuple's name or a counter ``name`` hides the
        function a call writes as ``cpp_name``: a call names the function, a
        bare name the variable. A plain local and a member have another C++
        name, and so has every variable in a request's evaluator."""
        local = self._safe_name(name)
        return (self._known_var_is_lexically_shadowed(name)
                and cpp_name == self._active_var_remap.get(local, local)
                and self._security_arg_history_sec is None)

    def _coerce_bool_param_args(self, func_name, arg_nodes, all_args,
                                call_site_idx) -> None:
        """Apply Pine's false-for-``na`` rule at bool UDF parameters."""
        fi = self._func_info_map.get(func_name)
        if not fi or not getattr(fi, "node", None) or not fi.node.params:
            return
        for i, arg in enumerate(arg_nodes):
            if i >= len(all_args) or arg is None:
                continue
            if self._func_param_is_bool(fi, i, call_site_idx):
                all_args[i] = self._coerce_bool_expr(all_args[i], arg)

    def _visit_fixnan(self, node: FuncCall) -> str:
        """Emit fixnan with persistent state member."""
        # Variant-aware lookup keyed off the analyzer-tracked site:
        #   * function-owned site -> dispatch through the active per-call-site
        #     remap so each emitted variant (cs0/cs1/__ni{N}) references its
        #     OWN previous-value member.
        #   * top-level site (owner_func is None) -> use ``site.member_name``
        #     directly. The declarations come from ``ctx.fixnan_sites`` keyed
        #     by these member names, so referencing anything else (e.g. the
        #     legacy monotonic counter) would either dangle a declaration or
        #     silently alias another site's state. In particular, when a
        #     function-owned fixnan is analyzed BEFORE a top-level one, the
        #     counter would restart at 1 and collide with the function's
        #     ``_prev_fixnan_1`` -- corrupting both. Using the site's own
        #     member name keeps declaration and reference in lockstep.
        #   * unmapped site (node not in the site map, e.g. a fixnan reached
        #     only through a path the analyzer didn't register) -> fall back
        #     to the legacy monotonic counter so emission still produces a
        #     referenceable member.
        site = self._fixnan_site_map.get(id(node))
        if site is not None:
            if site.member_name in self._func_fixnan_members:
                member = self._active_fixnan_remap.get(
                    site.member_name, site.member_name
                )
            else:
                member = site.member_name
        else:
            self._fixnan_counter += 1
            member = f"_prev_fixnan_{self._fixnan_counter}"
        # x is evaluated exactly once, as in ``nz``: a stateful call in it
        # (``fixnan(100 * ta.rma(plusDM, len) / tr)``, TradingView's DMI) used
        # to run twice per bar, once for the is_na() test and once for the
        # store, double-stepping the RMA.
        x = self._visit_expr(node.args[0])
        return (
            f"([&]{{ auto _fixnan_v = ({x}); "
            f"return is_na(_fixnan_v) ? {member} : ({member} = _fixnan_v); }}())"
        )

    @staticmethod
    def _strategy_call_position(node: FuncCall) -> tuple[int, int, str] | None:
        loc = node.loc
        if loc is None or loc.line <= 0 or loc.col <= 0:
            return None
        return loc.line, loc.col, loc.file

    @cached_property
    def _strategy_close_sites(self) -> dict[tuple[int, int, str] | None, str]:
        """Number written closes once, including skipped sites and merging copies."""
        positions = {
            self._strategy_call_position(call) for call in self._strategy_calls(("close",))
        }
        positions.discard(None)
        ordered = sorted(positions)
        # Closes without a position share the last site so the others keep their numbers.
        ordered.append(None)
        return {position: f", {k}ULL" for k, position in enumerate(ordered, start=1)}

    def _strategy_close_site_suffix(self, node: FuncCall) -> str:
        return self._strategy_close_sites[self._strategy_call_position(node)]

    def _strategy_string_arg(self, node) -> str:
        """A missing Pine string uses the host's empty-string sentinel."""
        return '""' if node is None or isinstance(node, NaLiteral) else self._visit_expr(node)

    def _alert_text_arg(self, node) -> str:
        """The C++ of an exit's alert text. It is ``""``, as without a text,
        for a value that is no text, and for a text that needs data a run can
        lack or that the emitter refuses: no script fails for an alert."""
        try:
            if (node is not None and self._infer_type(node) == "std::string"
                    and not self._needs_outside_data(node)):
                return self._visit_expr(node)
        except CompileError:
            pass
        return '""'

    def _exit_arg_can_wait(self, node) -> bool:
        """Can this argument wait without changing the run?"""
        try:
            return (not self._expr_has_ordered_effect(node, tables=False)
                    and self._exit_arg_is_stateless(node))
        except CompileError:
            # Let the normal lowering decide what can be emitted. In
            # particular, _alert_text_arg may leave out an unavailable text.
            return False

    def _exit_arg_is_stateless(self, node) -> bool:
        """Check for state and stops that the operand order test need not see.

        An effect private to a call site still matters here. Follow the
        arguments and bodies of script calls, including defaults, once per
        body. Unknown operations, including collection reads, run eagerly.
        """
        pending = [(node, None)]
        followed = set()
        while pending:
            part, owner = pending.pop()
            if UNPINNED_ANNOTATION in (part.annotations or {}):
                return False
            if isinstance(part, (Identifier, StringLiteral, NumberLiteral,
                                 BoolLiteral, NaLiteral, ColorLiteral)):
                continue
            if isinstance(part, MemberAccess):
                # Some properties, such as ta.obv, advance an indicator.
                if not self._names_a_namespace(part.object) or self._get_ta_site(part) is not None:
                    return False
                continue
            if isinstance(part, Subscript):
                # A direct read uses a slot already written by this scope.
                # Calling a helper to read its past can itself write a slot,
                # and so does a marked read, such as that of a constant.
                if (owner is not None or literal_offset(part) is None
                        or id(part) in self._marked_call_owners
                        or not isinstance(part.object, (Identifier, MemberAccess))
                        or history_annotation(part) is not None):
                    return False
            elif isinstance(part, BinOp):
                if part.op not in ("+", "==", "!=", "<", "<=", ">", ">="):
                    return False
                if part.op == "+" and self._exit_text_size(part, owner) > TEXT_UNIT_LIMIT:
                    return False
            elif isinstance(part, VarDecl):
                if part.is_var or part.is_varip:
                    return False
            elif isinstance(part, FuncCall):
                callees = self._wide_callable_args(part)
                if callees:
                    for info, bound in callees:
                        pending.extend((arg, owner) for _, arg in bound if arg is not None)
                        if info.name not in followed:
                            followed.add(info.name)
                            pending.extend((stmt, info) for stmt in info.node.body)
                    continue
                name, namespace = self._effect_builtin_callee(part)
                if (namespace, name) == ("str", "tostring"):
                    value = part.args[0] if part.args else part.kwargs.get("value")
                    if not self._exit_number(value, owner):
                        return False
                elif (namespace, name) == ("str", "format"):
                    if self._exit_text_size(part, owner) > TEXT_UNIT_LIMIT:
                        return False
                elif not self._is_input_call_by_name(name, namespace):
                    return False
                pending.extend((arg, owner) for arg in _written_actuals(part))
                continue
            elif not isinstance(part, (ExprStmt, Ternary, IfStmt)):
                return False
            pending.extend((child, owner) for child in syntax_children(part))
        return True

    def _exit_number(self, value, owner) -> bool:
        """A numeric argument, including a parameter of a helper we followed."""
        if value is None:
            return False
        if owner is not None and isinstance(value, Identifier) and value.name in owner.node.params:
            index = owner.node.params.index(value.name)
            return (index < len(owner.param_types)
                    and owner.param_types[index] in (PineType.INT, PineType.FLOAT))
        return self._infer_type(value) in ("int", "int64_t", "double")

    @cached_property
    def _exit_text_sources(self):
        # Share the memory estimate's walk through aliases, choices and
        # parameter bindings. The estimate itself needs the finished program.
        return _Script(self)

    def _exit_text_size(self, node, owner) -> int:
        """An upper bound for a join or format, in UTF-16 units. A larger
        bound than the text limit means we must keep the run-time check."""
        sizes = getattr(self, "_exit_text_sizes", None)
        if sizes is None:
            sizes = self._exit_text_sizes = {}
        if id(node) in sizes:
            return sizes[id(node)]
        unknown = TEXT_UNIT_LIMIT + 1
        if isinstance(node, BinOp) and node.op == "+":
            size = self._exit_text_size(node.left, owner) + self._exit_text_size(node.right, owner)
        elif isinstance(node, StringLiteral):
            size = len(node.value.encode("utf-8", "surrogatepass"))
        elif isinstance(node, FuncCall) and self._effect_builtin_callee(node) == ("format", "str"):
            size = self._exit_format_size(node, owner)
        elif isinstance(node, FuncCall) and self._effect_builtin_callee(node) == ("tostring", "str"):
            mode = node.args[1] if len(node.args) > 1 else node.kwargs.get("format")
            pattern = "" if mode is None else self._visual_constants().held_text(mode)
            size = unknown if pattern is None else 512 + len(pattern)
        elif self._exit_number(node, owner):
            # A double has at most 309 integer digits. Grouping, a sign,
            # a decimal point and the default fractional places fit in 512.
            size = 512
        else:
            # UTF-8 has at least as many bytes as UTF-16 has units.
            length = self._exit_text_sources.longest_text([node])
            size = unknown if length is None else length
        sizes[id(node)] = size
        return size

    def _exit_format_size(self, call, owner) -> int:
        """Prove simple constant placeholders safe for pine_str_format_tv.

        Even a literal can stop the run: braces must match, indices must be
        below 10000 and a number style cannot take text. Leave more complex
        patterns, including quoting, to the ordinary eager formatter.
        """
        import re

        pattern = call.args[0] if call.args else call.kwargs.get("formatString")
        unknown = TEXT_UNIT_LIMIT + 1
        text = self._visual_constants().held_text(pattern) if pattern is not None else None
        if text is None or "'" in text:
            return unknown
        size = len(text.encode("utf-8", "surrogatepass"))
        for token in re.finditer(r"\{([0-9]{1,4})(,[ \t]*number(?:,[^{}]*)?)?\}|[{}]", text):
            if not token[1]:
                return unknown
            index = int(token[1]) + 1
            if index < len(call.args):
                arg = call.args[index]
                if token[2] and not self._exit_number(arg, owner):
                    return unknown
                size += self._exit_text_size(arg, owner)
        return size

    def _needs_outside_data(self, node) -> bool:
        """Whether ``node``, or a script function it calls, reads a request
        that stops the run where its data is missing."""
        pending = [node]
        followed = set()
        while pending:
            for part, _depth in iter_ast_nodes(pending.pop()):
                if UNPINNED_ANNOTATION in (part.annotations or {}):
                    return True
                if not isinstance(part, FuncCall):
                    continue
                if self._resolve_callee(part.callee) == ("currency_rate", "request"):
                    return True
                for info, _bound in self._wide_callable_args(part):
                    if info.name not in followed:
                        followed.add(info.name)
                        pending.append(info.node)
        return False

    def _pine_word_number(self, node, numbers: dict[str, int], parameter: str,
                          function: str, other: str) -> str:
        """The host's number for one of Pine's own words, the keys of ``numbers``.

        ``other`` is the statement for any text that is none of them. It reads
        the text as ``_pf_word``. A missing value is the empty text."""
        render = partial(self._pine_word_number, numbers=numbers, parameter=parameter,
                         function=function, other=other)
        if self._holds_part(node):
            return self._held_part(node, render)
        if isinstance(node, Ternary):
            condition = self._coerce_bool_expr(self._visit_expr(node.condition), node.condition)
            return f"(({condition}) ? ({render(node.true_val)}) : ({render(node.false_val)}))"
        if isinstance(node, NaLiteral):
            node = StringLiteral(value="", loc=node.loc)
        value = self._visit_expr(node)
        cpp_type = self._infer_type(node)
        if cpp_type != "std::string":
            self._codegen_error(expr_start(node), *render_diagnostic("PF-E2095", {
                "function_name": function, "argument_type": public_cpp_type_name(cpp_type),
                "parameter_type": "string", "name": parameter}))
        words = {self._cpp_std_string(word): number for word, number in numbers.items()}
        if value in words:
            return str(words[value])
        cases = " ".join(f"if (_pf_word == {word}) return {number};"
                         for word, number in words.items())
        return f"([&]() -> int {{ const std::string _pf_word = ({value}); {cases} {other} }}())"

    @staticmethod
    def _wrong_word_stop(parameter: str, function: str, place: str = "") -> str:
        """End the run with TradingView's sentence for a text that is no word of Pine's."""
        return (
            f"pine_runtime_error({place}std::string(\"Invalid value of the '{parameter}' argument ('\") "
            f"+ _pf_word + \"') in the '{function}' function.\");"
        )

    def _strategy_oca_type_arg(self, node, function: str) -> str:
        """The host's number for the kind of an order group.

        Every other text stops the run at the order, as on TradingView: another
        word, an empty text and ``na``."""
        from .order_shapes import ENUM_VALUES
        prefix = "strategy.oca."
        members = {name.removeprefix(prefix): number for name, number in ENUM_VALUES.items()
                   if name.startswith(prefix)}
        # TradingView's words, and the members' own names, which are taken too.
        numbers = {CONSTANT_GROUPS["strategy.oca"][member]: number
                   for member, number in members.items()} | members
        function_name = f"strategy.{function}"
        other = self._wrong_word_stop(
            "oca_type", function_name,
            'std::string("Error on bar ") + std::to_string(bar_index_) + ": " + ')
        return self._pine_word_number(node, numbers, "oca_type", function_name, other)

    def _strategy_calls(self, members: tuple[str, ...]):
        """Walk the written calls, independent of reachability and C++ emission order."""
        for candidate, _depth in iter_ast_nodes(self.ctx.ast):
            callee = getattr(candidate, "callee", None)
            if (isinstance(candidate, FuncCall)
                    and isinstance(callee, MemberAccess)
                    and isinstance(callee.object, Identifier)
                    and callee.object.name == "strategy"
                    and callee.member in members):
                yield candidate

    @staticmethod
    def _currency_conversion_identity(call: FuncCall):
        """A conversion call by its source position, not its node object: the
        translator rebuilds calls after the source walk (security timeframe-input
        substitution, replayed globals) and a rebuilt copy keeps its call site."""
        loc = call.loc
        return (loc.file, loc.line, loc.col) if loc is not None else id(call)

    def _currency_conversion_site(self, node: FuncCall) -> int:
        """0-based source-order ordinal shared by both conversion builtins."""
        sites = getattr(self, "_currency_conversion_sites", None)
        if sites is None:
            calls = []
            conversions = self._strategy_calls(("convert_to_account", "convert_to_symbol"))
            for walk_index, candidate in enumerate(conversions):
                loc = candidate.loc
                key = (loc.line, loc.col) if loc is not None else (1 << 62, walk_index)
                calls.append((key, walk_index, candidate))
            calls.sort(key=lambda item: (item[0], item[1]))
            sites = {}
            for _k, _w, call in calls:
                sites.setdefault(self._currency_conversion_identity(call), len(sites))
            self._currency_conversion_sites = sites
        identity = self._currency_conversion_identity(node)
        if identity not in sites:
            raise AssertionError("strategy currency conversion call missing from the source walk")
        return sites[identity]

    def _visit_strategy_call(self, func_name: str, node: FuncCall) -> str:
        from .order_shapes import record_order_call
        record = sigs.STRATEGY_FUNCTIONS.get(func_name)
        p = self._bound_arguments(node, record) if record is not None else {}
        if func_name in ("convert_to_account", "convert_to_symbol"):
            v = self._visit_float_arg(p["value"])
            direction = "to_account" if func_name == "convert_to_account" else "to_symbol"
            account = self._strategy_account_currency_expr()
            # The host converts wherever it has a rate for the two currencies. Without
            # one the amount comes back as it is, and the run's warnings say so.
            return (
                f"strategy_convert_identity_or_warn(({v}), "
                "pineforge::source::PineStrategyHost::CurrencyConversionDirection::"
                f"{direction}, /*call_site=*/{self._currency_conversion_site(node)}, "
                f"{account}, current_bar_.timestamp)"
            )
        if func_name == "default_entry_qty":
            # The host's query of the default order size at a price.
            return f"default_entry_qty({self._visit_expr(p['fill_price'])})"

        if func_name == "entry":
            entry_id = self._strategy_string_arg(p["id"])
            direction_node = p["direction"]
            direction = self._coerce_bool_expr(self._visit_expr(direction_node), direction_node)
            stop = p.get("stop")
            limit = p.get("limit")
            qty = p.get("qty")
            comment = p.get("comment")
            oca_name = p.get("oca_name")
            oca_type = p.get("oca_type")
            comment_val = self._strategy_string_arg(comment)
            oca_name_val = self._strategy_string_arg(oca_name)
            oca_type_val = self._strategy_oca_type_arg(oca_type, "entry") if oca_type else "0"
            qty_val = self._visit_float_arg(qty)
            if stop is not None or limit is not None or qty is not None or oca_name is not None or oca_type is not None:
                limit_val = self._visit_float_arg(limit)
                stop_val = self._visit_float_arg(stop)
                record_order_call(self, node, "entry", {
                    "id": (entry_id, p.get("id")), "direction": (direction, direction_node),
                    "limit": (limit_val, limit, "na<double>()"),
                    "stop": (stop_val, stop, "na<double>()"),
                    "qty": (qty_val, qty, "na<double>()"),
                    "comment": (comment_val, comment, '""'),
                    "oca_name": (oca_name_val, oca_name, '""'),
                    "oca_type": (oca_type_val, oca_type, "0"),
                    # Pine's entry has no sizing kind of its own.
                    "qty_type": ("-1", None, "-1"),
                })
                # pineforge-engine v0.2 dropped the vestigial `market_price`
                # third positional from `BacktestEngine::strategy_entry`
                # (the runtime never read it; fill price always came from
                # current_bar_.close inside the function body). Codegen now
                # matches the new signature: (id, direction, limit, stop,
                # qty, comment, oca_name, oca_type, qty_type).
                return f"strategy_entry({entry_id}, {direction}, {limit_val}, {stop_val}, {qty_val}, {comment_val}, {oca_name_val}, {oca_type_val}, -1)"
            record_order_call(self, node, "entry", {
                "id": (entry_id, p.get("id")), "direction": (direction, direction_node),
                "limit": ("na<double>()", None, "na<double>()"),
                "stop": ("na<double>()", None, "na<double>()"),
                "qty": ("na<double>()", None, "na<double>()"),
                "comment": (comment_val, comment, '""'),
                "oca_name": ('""', None, '""'), "oca_type": ("0", None, "0"),
                "qty_type": ("-1", None, "-1"),
            })
            return f"strategy_entry({entry_id}, {direction}, na<double>(), na<double>(), na<double>(), {comment_val})"

        if func_name == "close":
            close_id = self._strategy_string_arg(p["id"])
            comment = self._strategy_string_arg(p.get("comment"))
            qty = self._visit_float_arg(p.get("qty"))
            qty_pct = self._visit_float_arg(p.get("qty_percent"))
            immediately_node = p.get("immediately")
            immediately = (
                self._coerce_bool_expr(
                    self._visit_expr(immediately_node), immediately_node
                )
                if immediately_node is not None else "false"
            )
            site_suffix = self._strategy_close_site_suffix(node)
            record_order_call(self, node, "close", {
                "id": (close_id, p.get("id")), "comment": (comment, p.get("comment"), '""'),
                "qty": (qty, p.get("qty"), "na<double>()"),
                "qty_percent": (qty_pct, p.get("qty_percent"), "na<double>()"),
                "immediately": (immediately, immediately_node, "false"),
            })
            return f"strategy_close({close_id}, {comment}, {qty}, {qty_pct}, {immediately}{site_suffix})"

        if func_name == "close_all":
            comment = self._strategy_string_arg(p.get("comment"))
            immediately_node = p.get("immediately")
            immediately = (
                self._coerce_bool_expr(
                    self._visit_expr(immediately_node), immediately_node
                )
                if immediately_node is not None else "false"
            )
            record_order_call(self, node, "close_all", {
                "comment": (comment, p.get("comment"), '""'),
                "qty": ("na<double>()", None, "na<double>()"),
                "qty_percent": ("na<double>()", None, "na<double>()"),
                "immediately": (immediately, immediately_node, "false"),
            })
            return f"strategy_close_all({comment}, {immediately})"

        if func_name == "exit":
            exit_id = self._strategy_string_arg(p["id"])
            from_id = self._strategy_string_arg(p.get("from_entry"))

            limit_n = p.get("limit")
            stop_n = p.get("stop")
            profit_n = p.get("profit")
            loss_n = p.get("loss")
            trail_pts_n = p.get("trail_points")
            trail_off_n = p.get("trail_offset")
            trail_pr_n = p.get("trail_price")
            qty_pct_n = p.get("qty_percent")
            qty_n = p.get("qty")
            comment_n = p.get("comment")
            oca_name_n = p.get("oca_name")

            limit_val = self._visit_float_arg(limit_n)
            stop_val = self._visit_float_arg(stop_n)
            trail_pts = self._visit_float_arg(trail_pts_n)
            trail_off = self._visit_float_arg(trail_off_n)
            trail_pr = self._visit_float_arg(trail_pr_n)
            qty_pct = self._visit_float_arg(qty_pct_n)
            qty_val = self._visit_float_arg(qty_n)
            comment = self._strategy_string_arg(comment_n)
            oca_val = self._strategy_string_arg(oca_name_n)
            profit_ticks = self._visit_float_arg(profit_n)
            loss_ticks = self._visit_float_arg(loss_n)

            record_order_call(self, node, "exit", {
                "id": (exit_id, p.get("id")), "from_entry": (from_id, p.get("from_entry")),
                "limit": (limit_val, limit_n, "na<double>()"),
                "stop": (stop_val, stop_n, "na<double>()"),
                "trail_points": (trail_pts, trail_pts_n, "na<double>()"),
                "trail_offset": (trail_off, trail_off_n, "na<double>()"),
                "trail_price": (trail_pr, trail_pr_n, "na<double>()"),
                "qty_percent": (qty_pct, qty_pct_n, "na<double>()"),
                "comment": (comment, comment_n, '""'),
                "qty": (qty_val, qty_n, "na<double>()"),
                "oca_name": (oca_val, oca_name_n, '""'),
                "profit_ticks": (profit_ticks, profit_n, "na<double>()"),
                "loss_ticks": (loss_ticks, loss_n, "na<double>()"),
            }, form="levels")
            exit_args = (
                f"{exit_id}, {from_id}, {limit_val}, {stop_val}, "
                f"{trail_pts}, {trail_off}, {trail_pr}, {qty_pct}, {comment}, "
                f"{qty_val}, {oca_val}, {profit_ticks}, {loss_ticks}"
            )
            leg_comments = tuple(
                None if isinstance(arg, NaLiteral) else arg
                for arg in (
                    p.get("comment_profit"),
                    p.get("comment_loss"),
                    p.get("comment_trailing"),
                )
            )
            alert_texts = [self._alert_text_arg(p.get(name))
                           for name in sigs.STRATEGY_EXIT_ALERT_TEXTS]
            has_alert_text = any(text != '""' for text in alert_texts)
            if has_alert_text or any(arg is not None for arg in leg_comments):
                leg_args = ", ".join(
                    "std::nullopt" if arg is None else self._strategy_string_arg(arg)
                    for arg in leg_comments
                )
                if has_alert_text:
                    # The host asks for the four texts inside this call, while
                    # the current bar, loop locals and held arguments are live.
                    leg_args += (", [&]() -> pineforge::source::ExitAlertTexts { return {"
                                 + ", ".join(alert_texts) + "}; }")
                return f"strategy_exit_with_leg_comments({exit_args}, {leg_args})"
            return f"strategy_exit({exit_args})"

        if func_name == "cancel":
            cancel_id = self._strategy_string_arg(p["id"])
            record_order_call(self, node, "cancel", {"id": (cancel_id, p["id"])})
            return f"strategy_cancel({cancel_id})"

        if func_name == "cancel_all":
            record_order_call(self, node, "cancel_all", {})
            return "strategy_cancel_all()"

        if func_name == "order":
            order_id = self._strategy_string_arg(p["id"])
            direction_node = p["direction"]
            direction = self._coerce_bool_expr(self._visit_expr(direction_node), direction_node)
            qty = self._visit_float_arg(p.get("qty"))
            limit_arg = self._visit_float_arg(p.get("limit"))
            stop_arg = self._visit_float_arg(p.get("stop"))
            oca_name = self._strategy_string_arg(p.get("oca_name"))
            oca_type = self._strategy_oca_type_arg(p["oca_type"], "order") if "oca_type" in p else "0"
            comment = p.get("comment")
            comment_val = self._strategy_string_arg(comment)
            record_order_call(self, node, "order", {
                "id": (order_id, p.get("id")), "direction": (direction, direction_node),
                "qty": (qty, p.get("qty"), "na<double>()"),
                "limit": (limit_arg, p.get("limit"), "na<double>()"),
                "stop": (stop_arg, p.get("stop"), "na<double>()"),
                "oca_name": (oca_name, p.get("oca_name"), '""'),
                "oca_type": (oca_type, p.get("oca_type"), "0"),
                **({"comment": (comment_val, comment, '""')} if comment is not None else {}),
            })
            if comment is not None:
                return f"strategy_order({order_id}, {direction}, {qty}, {limit_arg}, {stop_arg}, {oca_name}, {oca_type}, {comment_val})"
            return f"strategy_order({order_id}, {direction}, {qty}, {limit_arg}, {stop_arg}, {oca_name}, {oca_type})"

        # strategy.closedtrades.*(idx) / strategy.opentrades.*(idx)
        # These come through as func_name="profit" etc. with nested callee
        if isinstance(node.callee, MemberAccess):
            inner = node.callee.object
            if isinstance(inner, MemberAccess) and inner.member in ("closedtrades", "opentrades"):
                is_open = inner.member == "opentrades"
                if not is_open:
                    # Closed-trade accessors require the resident trade rows;
                    # counts and history reads are lowered by visit_expr and
                    # never enter this branch.
                    self._reads_trade_history = True
                # Open trades have no exit metadata in Pine v6: TradingView
                # declares these accessors on strategy.closedtrades only and
                # refuses them here. The support checker refuses them with
                # this diagnostic; without that check the emitter does.
                if is_open and func_name in (
                    "exit_price", "exit_time", "exit_comment", "exit_id", "exit_bar_index",
                ):
                    self._codegen_error(expr_start(node), *render_diagnostic("PF-E1044", {
                        "full": f"strategy.opentrades.{func_name}",
                        "hint": (f"strategy.opentrades has no '{func_name}' accessor in "
                                 "Pine v6 (it only exists on strategy.closedtrades)."),
                    }))

                prefix = "open_trade_" if is_open else "closed_trade_"
                # The texts come lent, but for a request (codegen/lent_texts.py).
                suffix_map = {
                    "profit": "profit",
                    "profit_percent": "profit_percent",
                    "commission": "commission",
                    "entry_bar_index": "entry_bar_index",
                    "exit_bar_index": "exit_bar_index",
                    "entry_comment": "entry_comment_text",
                    "exit_comment": "exit_comment_text",
                    "entry_id": "entry_id_text",
                    "exit_id": "exit_id_text",
                    "entry_price": "entry_price",
                    "exit_price": "exit_price",
                    "entry_time": "entry_time",
                    "exit_time": "exit_time",
                    "size": "size",
                    "max_runup": "max_runup",
                    "max_runup_percent": "max_runup_percent",
                    "max_drawdown": "max_drawdown",
                    "max_drawdown_percent": "max_drawdown_percent",
                }
                fn = suffix_map.get(func_name)
                if fn is None:
                    # Not a trade accessor: the support checker refuses it,
                    # and without that check the emitter does.
                    self._codegen_error(expr_start(node), *render_diagnostic(
                        "PF-E1045", {"name": f"{inner.member}.{func_name}"}))
                if self._security_payload_depth:
                    fn = fn.removesuffix("_text")
                idx = self._trade_index_cpp(node)
                return f"{prefix}{fn}({idx})"

        # The support checker refuses an unknown strategy.* function (name
        # not in sigs.STRATEGY_FUNCTIONS) with this code; without that check
        # the emitter does. A nested callee keeps its sub-namespace in the
        # name.
        name = func_name
        callee = node.callee
        if isinstance(callee, MemberAccess) and isinstance(callee.object, MemberAccess):
            name = f"{callee.object.member}.{func_name}"
        self._codegen_error(expr_start(node), *render_diagnostic("PF-E1045", {"name": name}))

    def _trade_index_cpp(self, node: FuncCall) -> str:
        """The index of a trade getter, as the engine takes it."""
        key = member_path(node.callee)
        index = node.args[0] if node.args else node.kwargs.get("trade_num")
        self._require_arguments(key, node, ("trade_num",), (index,))
        # The engine's accessors take an int; preserve na when narrowing a
        # double-valued Pine expression, and evaluate the expression once.
        return self._coerce_raw_slot(self._visit_expr(index), index, "int")

    def _visual_constants(self) -> ConstantResolver:
        resolver = getattr(self, "_constant_default_resolver", None)
        if resolver is None:
            resolver = self._constant_default_resolver = ConstantResolver(
                self.ctx.ast, getattr(self, "_budget", None))
        return resolver

    def _color_transparency(self, node, cpp: str, *, cut: bool = False) -> tuple[str, bool]:
        """Only a proven whole percentage can take the exact integer path.

        With ``cut`` a constant loses its fraction first, as in ``color.new``
        on TradingView. ``color.rgb`` keeps it there."""
        resolver = self._visual_constants()
        source = resolver.stable_source(node)
        proof = resolver.expression(source)
        if (proof is not None and proof.pine_type in (PineType.INT, PineType.FLOAT)
                and 0 <= proof.value <= 100 and (cut or int(proof.value) == proof.value)
                and not self._may_have_effects(source)):
            return str(int(proof.value)), True
        return cpp, False

    def _visual_effect_args(self, node: FuncCall) -> list:
        """A renderer consumes no slots, but its observable arguments still run.
        So does the receiver of a table's method."""
        if self._is_table_call(node):
            arguments = self._arguments_by_parameter(node, TABLE_PARAMS)
            return [arg for arg in (node.callee.object, *arguments)
                    if self._expr_has_ordered_effect(arg, tables=False)]
        return [arg for arg in _written_actuals(node) if self._expr_has_ordered_effect(arg)]

    @staticmethod
    def _arguments_by_parameter(node: FuncCall, params) -> list:
        """The arguments of ``node`` in the order of ``params``, the parameters
        of the function it calls. TradingView evaluates them in that order, in
        whatever order the script gives the named ones."""
        named = [name for name in params if name in node.kwargs]
        named += [name for name in node.kwargs if name not in named]
        return [*node.args, *(node.kwargs[name] for name in named)]

    def _evaluated_and_dropped(self, args: list) -> str:
        """Sequence the evaluations even when the inert handle is assigned or
        passed to another visual call."""
        evaluations = [f"static_cast<void>({self._visit_expr(arg)})" for arg in args]
        return f"({', '.join(evaluations)}, 0)"

    def _call_keeping_effects(self, node: FuncCall, params, unread: list, render,
                              exit_texts=()) -> str:
        """``render()``, the C++ of the call ``node``, which has no slot for
        the arguments ``unread`` and may leave out those in ``exit_texts``. One
        of them that has an effect still runs, in the order of ``params``, the
        parameters of the called function.

        An argument that comes before such an effect is evaluated before it:
        the call reads it through a local, unless no effect can change it."""
        effects = {id(arg) for arg in (*unread, *exit_texts)
                   if self._expr_has_ordered_effect(arg, tables=False)}
        if not effects and not exit_texts:
            return render()
        arguments = self._arguments_by_parameter(node, params)
        if exit_texts:
            # An indicator update or a bounds check matters even if no other
            # argument can see it. A pure text can wait even before a mutation.
            can_wait = self._exit_arg_can_wait
        else:
            while id(arguments[-1]) not in effects:
                arguments.pop()
            can_wait = self._no_effect_changes
        dropped = {id(arg) for arg in unread}
        held = {
            id(arg): [f"_pf_held_arg{index}", None]
            for index, arg in enumerate(arguments)
            if id(arg) not in dropped and not can_wait(arg)
        }
        if not held and not effects:
            return render()
        outer, self._held_arguments = self._held_arguments, held
        try:
            call = render()
        finally:
            self._held_arguments = outer
        statements = []
        for arg in arguments:
            local, value = held.get(id(arg), (None, None))
            if value is not None:
                # An array stays the thing itself (``_ordered_part_decl``).
                held_as = "auto&&" if self._is_collection(arg) else "auto"
                statements.append(f"{held_as} {local} = ({value});")
            elif id(arg) in effects:
                statements.append(f"static_cast<void>({self._visit_expr(arg)});")
        if not statements:
            return call
        return f"([&]() {{ {' '.join(statements)} return {call}; }}())"

    def _no_effect_changes(self, node) -> bool:
        """Whether ``node`` has the same value before and after any effect: an
        order-free operand, a name of a builtin (``strategy.long``), or an
        array that a name or a field holds, which a call takes by reference. An
        array that ``node`` makes or picks has its own turn."""
        if (self._binop_operand_is_order_free(node)
                or (isinstance(node, MemberAccess)
                    and ValueBindings.namespace_name(node.object) is not None)):
            return True
        spec = self._type_spec_from_expr(node)
        if spec is None or spec.kind != "array":
            return False
        holder = node
        while isinstance(holder, MemberAccess):
            holder = holder.object
        return isinstance(holder, Identifier) or self._part_is_order_free(node)

    @cached_property
    def _unread_local_initializers(self) -> set[int]:
        """A nonterminal helper local with no references cannot supply a result.

        Keeping a pure history read alive here would clone otherwise stateless
        helpers at every call site. Exclude final statements (implicit returns).
        """
        index = self._visual_constants().index
        unused = set(index.decls).difference(index.refs.values(), index.unstable)
        return {
            id(stmt.value)
            for info in self.ctx.func_infos if info.node is not None
            for stmt in info.node.body[:-1] if isinstance(stmt, VarDecl)
            if index.decl_binding.get((id(stmt), stmt.name)) in unused
        }

    def _color_arg_nodes(self, func_name: str, node) -> list:
        """The argument nodes of a ``color.*`` call in parameter order: the
        positional ones, then each keyword in its parameter's slot, up to the
        last one given (``color.new(transp = 40, color = c)`` is
        ``color.new(c, 40)``). A slot nothing fills is None."""
        return color_arguments(func_name, node)

    # Builtins whose call has no state and no side effect.
    _PURE_CALL_NAMESPACES = frozenset({"color", "math", "str"})
    _PURE_CALLS = frozenset({"na", "nz", "int", "float", "bool", "string"})

    def _effect_builtin_callee(self, call: FuncCall) -> tuple[str | None, str | None]:
        """Like _resolve_callee, but only builtins may inherit effect checks.

        A value method has no bare-function fallback. Keep its receiver
        visible to the caller's ordinary dependency walk.
        """
        callee = call.callee
        if isinstance(callee, Identifier) and callee.name not in self._func_names:
            return callee.name, None
        if isinstance(callee, MemberAccess):
            if id(call) in self._wide_method_call_bindings():
                return None, None
            binding = self.ctx.identifier_decl_bindings.get(id(callee.object))
            namespace = ValueBindings.call_namespace(call, binding)
            if namespace is not None:
                return callee.member, namespace
        return None, None

    def _may_have_effects(self, node) -> bool:
        """Whether evaluating ``node`` can change anything or keep state: it
        calls a user function, a ``ta.*`` / ``request.*`` builtin, an
        array or map method, ... -- anything but a pure builtin."""
        for sub in self._walk_ast(node):
            if isinstance(sub, FuncCall):
                func_name, namespace = self._effect_builtin_callee(sub)
                if namespace in self._PURE_CALL_NAMESPACES:
                    continue
                if namespace is None and func_name in self._PURE_CALLS:
                    continue
                return True
        return False

    def _refuse_unknown_function(self, node: FuncCall) -> None:
        self._codegen_error(name_span(node), *render_diagnostic(
            "PF-E5108", {"name": member_path(node.callee)}))

    def _refuse_unknown_method(self, node: FuncCall) -> None:
        """The value before the dot is of no type that has the method. An object
        that a request can't hand over is one of those."""
        self.settle_requested_objects(for_good=True)
        self._codegen_error(name_span(node), *render_diagnostic(
            "PF-E5115", {"name": node.callee.member}))

    def _builds_own_type(self, func_name: str | None, namespace: str | None) -> bool:
        """The constructor or the copy of a type of the script, which can have
        the name of a namespace (``type log``)."""
        return func_name in ("new", "copy") and namespace in self._udt_defs

    def _refuse_called_variable(self, node: FuncCall, namespace: str, variables) -> None:
        """A built-in variable or constant is no function (``math.pi()``). A
        method of the script's own value of the namespace's name may be."""
        if ValueBindings.call_namespace(node) == namespace and node.callee.member in variables:
            self._refuse_unknown_function(node)

    def _require_arguments(self, key: str, node: FuncCall, parameters, arguments,
                           *, code: str = "PF-E5107") -> None:
        """Report the first required parameter left empty after binding."""
        for index, parameter in enumerate(parameters):
            if index >= len(arguments) or arguments[index] is None:
                self._codegen_error(name_span(node), *render_diagnostic(
                    code, {"key": key, "name": parameter}))

    def _require_math_arguments(self, func_name: str, node: FuncCall) -> None:
        """``_require_arguments`` for a ``math`` function that takes a fixed
        number of arguments, by the shortest of its signatures."""
        intrinsic = sigs.get_intrinsic("math", func_name)
        if intrinsic is not None and not intrinsic.variadic:
            shortest = min((form.params for form in intrinsic.signatures), key=len)
            self._require_arguments(
                f"math.{func_name}", node,
                [param.name for param in shortest if param.default is None],
                _bind_kwargs_aligned(
                    node.args, node.kwargs, sigs.get_param_names("math", func_name)))

    def _gradient_color(self, nodes, args) -> str:
        """Interpolate the four packed ARGB bytes, sampling each input once."""
        resolver = self._visual_constants()
        bottom, top = (resolver.expression(resolver.stable_source(arg)) for arg in nodes[3:5])
        # A constant ramp doesn't need its position. Only elide evaluations
        # when the endpoints agree by packed value and all inputs are pure.
        if (bottom is not None and bottom.pine_type == PineType.COLOR and bottom == top
                and not any(self._may_have_effects(arg) for arg in nodes)):
            return args[3]

        value, lo, hi, first, last = (
            self._coerce_int_slot(cpp, arg, target)
            for cpp, arg, target in zip(args, nodes, ("double", "double", "double", "int64_t", "int64_t"))
        )
        # Clamp at the endpoints. A missing endpoint fades the other colour
        # to transparent, without introducing a black tint in the interior.
        return (
            f"([&]() -> int64_t {{ const double _pf_gradient_v = ({value}); "
            f"const double _pf_gradient_lo = ({lo}); const double _pf_gradient_hi = ({hi}); "
            f"int64_t _pf_gradient_a = ({first}); int64_t _pf_gradient_b = ({last}); "
            "if (_pf_gradient_a == _pf_gradient_b) return _pf_gradient_a; "
            "if (is_na(_pf_gradient_v) || is_na(_pf_gradient_lo) || is_na(_pf_gradient_hi)) "
            "return na<int64_t>(); "
            "if (_pf_gradient_v <= _pf_gradient_lo) return _pf_gradient_a; "
            "if (_pf_gradient_v >= _pf_gradient_hi) return _pf_gradient_b; "
            "if (is_na(_pf_gradient_a)) _pf_gradient_a = _pf_gradient_b & 0xFFFFFF; "
            "if (is_na(_pf_gradient_b)) _pf_gradient_b = _pf_gradient_a & 0xFFFFFF; "
            "const double _pf_fraction = (_pf_gradient_v - _pf_gradient_lo) / "
            "(_pf_gradient_hi - _pf_gradient_lo); "
            "if (!std::isfinite(_pf_fraction)) return na<int64_t>(); "
            "int64_t _pf_packed = 0; "
            "for (int _pf_shift = 0; _pf_shift < 32; _pf_shift += 8) { "
            "const double _pf_from = (_pf_gradient_a >> _pf_shift) & 255; "
            "const double _pf_to = (_pf_gradient_b >> _pf_shift) & 255; "
            "_pf_packed |= static_cast<int64_t>(_pf_from + (_pf_to - _pf_from) * "
            "_pf_fraction + 0.5) << _pf_shift; } return _pf_packed; }())"
        )

    def _visit_color_call(self, func_name: str, node) -> str:
        """Emit color.* calls as integer representations."""
        if func_name not in COLOR_PARAMETERS:
            # The support checker refuses another color.* function; without
            # that check it is refused here the same way.
            self._codegen_error(expr_start(node), *render_diagnostic(
                "PF-E1053", {"name": func_name}))
        # Keyword arguments take their parameter's slot; TradingView evaluates
        # the arguments in parameter order, as the lowerings below do.
        arg_nodes = self._color_arg_nodes(func_name, node)
        required = COLOR_PARAMETERS[func_name]
        if func_name == "rgb":
            # The transparency of color.rgb has a default.
            required = required[:3]
        elif func_name == "new" and not is_source_form(node):
            # An older library may leave the transparency out, and that
            # one-argument form keeps the lowering it had (an open gap).
            required = required[:1]
        self._require_arguments(f"color.{func_name}", node, required, arg_nodes, code="PF-E2025")
        args = [self._visit_expr(a) for a in arg_nodes]
        if func_name == "from_gradient":
            # Do not materialize an unused helper-local colour's history.
            # Calls with state or observable effects still run in slot order.
            if id(node) in self._unread_local_initializers:
                effects = [cpp for arg, cpp in zip(arg_nodes, args)
                           if self._may_have_effects(arg) and not cpp_is_plain_read(cpp)]
                if not effects:
                    return "0"
                return ("([&]() -> int64_t { "
                        + " ".join(f"(void)({cpp});" for cpp in effects)
                        + " return 0; }())")
            return self._gradient_color(arg_nodes, args)
        if func_name == "new":
            if len(args) >= 2:
                transparency, whole = self._color_transparency(arg_nodes[1], args[1], cut=True)
                source = self._visual_constants().stable_source(arg_nodes[0])
                # A proven packed value cannot be na. Only inline a closed
                # colour expression, never a read from another lexical scope.
                if literal_color_value(source, is_bound=ValueBindings.has_value_binding) is not None:
                    base = args[0] if source is arg_nodes[0] else self._visit_expr(source)
                    return f"pine_color::new_color({base}, {color_alpha_cast(transparency, whole)})"
                base = self._coerce_int_slot(args[0], arg_nodes[0], "int64_t")
                # A color variable or ``na`` may carry the integer sentinel.
                # Evaluate both authored arguments once, then preserve that
                # sentinel instead of letting new_color mask it into a value.
                return (
                    f"[&]() -> int64_t {{ auto _pf_color_base = ({base}); "
                    f"auto _pf_color_alpha = ({transparency}); "
                    f"if (is_na(_pf_color_base)) return na<int64_t>(); "
                    f"return pine_color::new_color(_pf_color_base, "
                    f"{color_alpha_cast('_pf_color_alpha', whole)}); }}()"
                )
            # Only the one-argument call of an older library is left here.
            return "0"
        # These four fixed channel names are the only interpolated callees.
        if func_name in ("r", "g", "b", "t"):
            packed = args[0]
            if self._stands_in_a_double(arg_nodes[0]):
                # A color that can be missing is held as one.
                packed = self._coerce_raw_slot(packed, arg_nodes[0], "int64_t")
            return f'pine_color::{func_name}({packed})'
        # color.rgb: its three channels are bound (checked above).
        channels = [
            self._coerce_int_slot(args[i], arg_nodes[i], "int64_t")
            for i in range(3)
        ]
        alpha = (color_alpha_cast(*self._color_transparency(arg_nodes[3], args[3]))
                 if len(args) >= 4 else "0")
        parts = [constant_number(self, self.ctx.ast, argument, "color") for argument in arg_nodes]
        if None not in parts:
            # TradingView works out a color of constants ahead of the run, where a part outside
            # 0 to 255 is the nearer end.
            channels = ["0" if part < 0 else "255" if part > 255 else cpp
                        for part, cpp in zip(parts, channels)]
        elif not all(part is not None and -1 < part < 256 for part in parts[:3]):
            return self._color_on_the_bars(channels, alpha)
        return (
            "pine_color::new_color(static_cast<int64_t>("
            f"(static_cast<uint64_t>({channels[0]}) & 0xFFULL) << 16 | "
            f"(static_cast<uint64_t>({channels[1]}) & 0xFFULL) << 8 | "
            f"(static_cast<uint64_t>({channels[2]}) & 0xFFULL)), {alpha})"
        )

    @staticmethod
    def _color_on_the_bars(channels: list[str], alpha: str) -> str:
        """A color whose parts can lie outside 0 to 255, as TradingView makes it on the bars.

        It lays red, green, blue and the opacity one behind the other, eight bits for each, and
        cuts none of them. So what a part has beyond its own eight bits is set in the parts behind
        it as well: with a red of -1 green, blue and the opacity are 255.
        """
        red, green, blue = channels
        return (
            "[&]() -> int64_t { "
            f"auto _pf_parts = static_cast<uint64_t>({red}); "
            f"_pf_parts |= static_cast<uint64_t>({green}) << 8; "
            f"_pf_parts |= static_cast<uint64_t>({blue}) << 16; "
            "return pine_color::new_color(static_cast<int64_t>((_pf_parts & 0xFFULL) << 16 | "
            f"(_pf_parts & 0xFF00ULL) | (_pf_parts >> 16 & 0xFFULL)), {alpha}) | "
            "static_cast<int64_t>(_pf_parts & 0xFF000000ULL); }()"
        )

    def _pine_collection_spec(self, value, spec: TypeSpec) -> TypeSpec:
        """The type of a collection as Pine has it, before integer storage was
        widened."""
        widths = getattr(self, "_array_widths", None)
        if (spec.kind == "array" and widths is not None
                and widths.element_type(widths.nodes.get(id(value), ())) == "float"):
            return widths.specs.get(id(value), spec)
        return spec

    def _joined_list(self, node):
        """The list that ``array.join(l, ",")`` or ``l.join(",")`` reads."""
        return self._collection_read_receiver(node) if isinstance(node, FuncCall) else None

    def _joins_whole_numbers(self, node, spec: TypeSpec) -> bool:
        """Whether ``array.join`` reads whole numbers, also where they are held
        as doubles."""
        element = self._pine_collection_spec(self._joined_list(node), spec).element
        return (element is not None and element.kind == "primitive"
                and element.name in ("int", "int64"))

    def _collection_text_element(self, value, spec: TypeSpec, function: str) -> str:
        """Select the Pine element of a collection that is written as text."""
        spec = self._pine_collection_spec(value, spec)
        element = spec.element
        if ((spec.kind == "array" or (spec.kind == "matrix" and function == "str.tostring"))
                and element is not None and element.kind == "primitive"
                and element.name in {"int", "int64", "float", "string", "bool"}):
            return self._type_spec_to_cpp(element)
        expected = "array of int, float, bool or string"
        if function == "str.tostring":
            expected = "array or matrix of int, float, bool or string"
        self._codegen_error(expr_start(value), *render_diagnostic("PF-E2095", {
            "function_name": function, "argument_type": public_type_name(spec),
            "parameter_type": expected, "name": "value",
        }))

    def _text_array(self, array: str) -> str:
        """The C++ ``array`` for a text. An array that is na has none: the run stops, as at
        every other call on one."""
        return f"_pf_array_id({array})" if self._uses_nullable_array_ids() else array

    def _str_format_expr(self, fmt_node, arg_nodes, function="str.format") -> str:
        """Shared TradingView MessageFormat lowering for str.format and log.*."""
        self._check_bool_observer(fmt_node, "str.format()", arg_nodes)
        fmt_arg = self._visit_expr(fmt_node)
        rest = []
        for arg in arg_nodes:
            enum = ValueBindings.format_enum(arg)
            if enum is not None:
                # TradingView takes no member of an enum here, na or not (CE10122).
                self._codegen_error(expr_start(arg), *render_diagnostic("PF-E2095", {
                    "function_name": function, "argument_type": enum,
                    "parameter_type": "int, float, bool or string", "name": "value",
                }))
            spec = self._type_spec_from_expr(arg)
            text = self._visit_expr(arg)
            if spec is not None and spec.kind in ("array", "matrix", "map"):
                element = self._collection_text_element(arg, spec, function)
                if element == "double" and self._shows_whole_numbers(arg):
                    element = "const int"
                text = f"::_pf_tv_array<{element}>({self._text_array(text)})"
            rest.append(f"_PFTvFormatValue({text})")
        vec = "{" + ", ".join(rest) + "}"
        return f'pine_str_format_tv({fmt_arg}, {vec})'

    def _time_call_arguments(self, node, func_name: str) -> tuple[str, str, str]:
        """The timeframe, session and timezone of ``time(...)`` / ``time_close(...)``.

        Each argument is read at the slot of its parameter and visited once, in
        parameter order. A skipped ``session`` (``time("60", timezone = "UTC")``)
        used to move the timezone into the session slot, because the compressed
        argument list leaves a skipped parameter no slot; it now takes the
        empty default an omitted argument has."""
        bound = _bind_kwargs_aligned(
            node.args, node.kwargs, sigs.get_param_names(None, func_name),
            intrinsic=sigs.get_intrinsic(None, func_name),
        )

        def lowered(index: int, default: str) -> str:
            if index < len(bound) and bound[index] is not None:
                return self._visit_expr(bound[index])
            return default

        timeframe = lowered(0, 'script_tf_')
        session = self._time_session_cpp(bound[1] if len(bound) > 1 else None,
                                         'std::string("")')
        timezone = lowered(2, 'std::string("")')
        return timeframe, session, timezone

    def _date_parts_that_can_lack(self, parts) -> list[str]:
        """Which of ``parts``, the arguments of ``timestamp()`` from the year
        on, can be missing, by their names in its C++."""
        owner = self._func_info_map.get(getattr(self, "_active_func_name", "") or "")
        return [name for name, part in zip(_DATE_PARTS, parts)
                if self._can_be(self._MISSING | self._INFINITE, part, owner)]

    def _year_can_be_old(self, part) -> bool:
        """Whether ``part``, the year of a ``timestamp()``, can lie before 1583. A
        number written out tells, and the year of the bar never does."""
        number = constant_number(self, self.ctx.ast, part)
        if number is not None:
            return number < 1583
        return not (isinstance(part, Identifier) and part.name == "year"
                    and ValueBindings.declaration_of(part) is None
                    and self.ctx.identifier_decl_bindings.get(id(part)) is None)

    def _visit_format_time_call(self, node) -> str:
        """``str.format_time(time, format, timezone)``, each argument at its own slot.

        ``format`` and ``timezone`` are optional, so a keyword can skip one:
        ``str.format_time(time, timezone = "Asia/Tokyo")``. The compressed
        argument list moved that timezone into the format slot (the call
        formatted the time with the pattern "Asia/Tokyo" and ignored the
        zone). A skipped slot now takes the omitted-argument default below,
        the same one ``str.format_time(time)`` has."""
        bound = _bind_kwargs_aligned(
            node.args, node.kwargs, sigs.get_param_names("str", "format_time"),
            intrinsic=sigs.get_intrinsic("str", "format_time"),
        )
        if ValueBindings.call_namespace(node) == "str":
            self._require_arguments("str.format_time", node, ("time",), bound)

        def slot(index: int):
            return bound[index] if index < len(bound) else None

        # Visit in parameter order, once each.
        ts_node, fmt_node, tz_node = slot(0), slot(1), slot(2)
        ts = self._visit_expr(ts_node) if ts_node is not None else "0"
        fmt = self._visit_expr(fmt_node) if fmt_node is not None else "\"yyyy-MM-dd'T'HH:mm:ssZ\""
        tz = self._visit_expr(tz_node) if tz_node is not None else "syminfo_.timezone"
        if ts_node is not None:
            # A time that was worked out as a double keeps its na (quirk 9).
            ts = self._coerce_raw_slot(ts, ts_node, "int64_t")
        return f'pine_str_format_time({ts}, {fmt}, {tz})'

    def _tostring_format_args(self, pattern) -> list[str]:
        """What ``str.tostring`` passes behind the pattern node ``pattern``."""
        # An empty pattern isn't the same as none, and format.mintick needs the price
        # scale. Only a text written here and a format constant are known now.
        text = None
        if isinstance(pattern, StringLiteral):
            text = pattern.value
        elif (isinstance(pattern, MemberAccess)
                and ValueBindings.namespace_name(pattern.object) == "format"):
            text = pattern.member
        more = ["syminfo_mintick_"]
        if text in (None, "", "mintick"):
            more.append("true")
        if text in (None, "mintick"):
            more.append(SYMINFO_MEMBER_MAP["pricescale"])
        return more

    def _visit_str_call(self, func_name: str, node) -> str:
        if func_name == "format_time":
            return self._visit_format_time_call(node)
        param_names = sigs.get_param_names("str", func_name)
        intrinsic = sigs.get_intrinsic("str", func_name)
        # TradingView refuses a call that leaves a parameter without a default
        # empty. A longer overload only adds parameters to the shortest one.
        if intrinsic is not None:
            shortest = min(intrinsic.signatures, key=lambda sig: len(sig.params))
            required = [param.name for param in shortest.params if param.default is None]
            self._require_arguments(
                intrinsic.name, node, required,
                _bind_kwargs_aligned(node.args, node.kwargs, param_names, intrinsic=intrinsic))
        # A bare ``na`` str.split separator is the string na (the empty text,
        # an empty separator), not the numeric one: ``na<double>()`` has no
        # conversion to std::string (issue #382). The same for the texts of
        # str.repeat.
        string_na = set()
        if func_name in ("split", "repeat") and intrinsic is not None:
            aligned = _bind_kwargs_aligned(
                node.args, node.kwargs, param_names, intrinsic=intrinsic)
            for position, arg in enumerate(aligned):
                if arg is None or not self._is_na_expr(arg):
                    continue
                types = {
                    sig.params[position].pine_type
                    for sig in intrinsic.signatures if position < len(sig.params)
                }
                if types == {PineType.STRING}:
                    string_na.add(id(arg))
        args = _merge_kwargs(
            node.args, node.kwargs, param_names,
            lambda a: "na<std::string>()" if id(a) in string_na else self._visit_expr(a),
            intrinsic=intrinsic)
        arg_nodes = _merge_kwargs(
            node.args, node.kwargs,
            sigs.get_param_names("str", func_name), lambda a: a,
            intrinsic=sigs.get_intrinsic("str", func_name),
        )


        if func_name == "tostring":
            val_arg = arg_nodes[0] if arg_nodes else None
            spec = self._type_spec_from_expr(val_arg)
            if spec is not None and spec.kind in ("array", "matrix", "map"):
                element = self._collection_text_element(val_arg, spec, "str.tostring")
                pattern = args[1] if len(args) >= 2 else "std::string()"
                more = (self._tostring_format_args(arg_nodes[1]) if len(args) >= 2
                        else ["syminfo_mintick_"])
                value = self._text_array(args[0]) if spec.kind == "array" else args[0]
                return evaluate_args_once(
                    [value, pattern], (1,),
                    lambda a: (f"::_pf_tv_{spec.kind}<{element}>("
                               f"{a[0]}, {a[1]}, {', '.join(more)})"), "_pf_text_arg")
            # A member of an enum gives its title (an IANA name for example), not its place.
            enum = ValueBindings.text_enum(node)
            titles = self._enum_member_strings.get(enum)
            if titles:
                self._uses_enum_string_lookup = True
                lookup = (f"::pineforge::source::pine_enum_str_at("
                          f"{self._safe_name(enum)}_str_values, {len(titles)}, ")
                if (isinstance(val_arg, MemberAccess)
                        and ValueBindings.namespace_name(val_arg.object) == enum):
                    return f"{lookup}{args[0]})"
                place = args[0]
                if self._infer_type(val_arg) != "int" or self._stands_in_a_double(val_arg):
                    # A missing one stays missing.
                    place = na_preserving_int_cast(place)
                # TradingView gives an empty text for a missing one.
                return (f"[&]() -> std::string {{ const int _pf_place = {place}; "
                        "if (is_na(_pf_place)) return std::string(); "
                        f"return {lookup}_pf_place); }}()")
            inferred = self._text_type(val_arg) if val_arg is not None else ""
            if inferred == "std::string":
                return args[0] if args else 'std::string("")'
            if inferred == "bool":
                self._check_bool_observer(node, "str.tostring()", [val_arg])
                condition = self._bool_text_condition(val_arg, args[0])
                return (f'({condition} ? std::string("true") : '
                        'std::string("false"))')
            if len(args) >= 2:
                more = self._tostring_format_args(arg_nodes[1])
                return f"pine_str_tostring_tv({args[0]}, {args[1]}, {', '.join(more)})"
            if len(args) >= 1:
                return f"pine_str_tostring_tv({args[0]}, std::string(), syminfo_mintick_)"
            return 'std::string("")'

        if func_name == "substring":
            if len(args) in (2, 3):
                end_parameter = ", auto _pf_substring_end" if len(args) == 3 else ""
                end_arg = ", _pf_substring_end" if len(args) == 3 else ""

                def checked_substring(bound):
                    return (
                        f"[&](const std::string& _pf_substring_text, auto _pf_substring_begin{end_parameter}){{ "
                        "try { return _pf_u16_substr_checked(_pf_substring_text, _pf_substring_begin"
                        f"{end_arg}); }} catch (const std::out_of_range& _pf_substring_error) {{ "
                        '_PF_STRING_STOP("substring_out_of_range", _pf_substring_error.what()); '
                        "return std::string(); } "
                        "}(" + ", ".join(f"({arg})" for arg in bound) + ")"
                    )

                self._uses_tv_string_units = True
                return evaluate_args_once(
                    args, range(len(args)), checked_substring, "_pf_substring_arg")
            return 'std::string("")'

        if func_name == "format":
            format_node = (node.args[0] if node.args
                           else node.kwargs.get("formatString"))
            if format_node is not None:
                return self._str_format_expr(format_node, node.args[1:])
            return 'std::string("")'

        if func_name in ("lower", "upper"):
            self._uses_case_mapping = True
            helper = "_pf_case_lower" if func_name == "lower" else "_pf_case_upper"
            return evaluate_args_once(
                args, range(len(args)),
                lambda bound: f"{helper}({bound[0]})" if bound else 'std::string("")',
                "_pf_case_arg")

        if func_name == "replace":
            if len(args) >= 4:
                # 4-arg form: replace the Nth occurrence (0-based, per Pine
                # spec). Out-of-range / negative occurrence → original string.
                # An empty target has no occurrence out of range: the last one
                # is behind the text.
                return (
                    f'[&](){{ std::string __pf_s={args[0]}; std::string __pf_t={args[1]}; '
                    f'std::string __pf_r={args[2]}; int __pf_occ={self._coerce_raw_slot(args[3], arg_nodes[3], "int")}; '
                    f'if(is_na(__pf_occ)) __pf_occ=0; '
                    f'if(__pf_occ<0) return __pf_s; '
                    f'if(__pf_t.empty()){{ ::_pf_text_replace_room(__pf_s,__pf_t,__pf_r); '
                    f'return ::_pf_text_put(__pf_s,__pf_r,__pf_occ,__pf_occ); }} '
                    f'size_t __pf_p=0; int __pf_i=0; '
                    f'while((__pf_p=__pf_s.find(__pf_t,__pf_p))!=std::string::npos){{ '
                    f'if(__pf_i==__pf_occ){{ ::_pf_text_replace_room(__pf_s,__pf_t,__pf_r); '
                    f'__pf_s.replace(__pf_p,__pf_t.length(),__pf_r); break; }} '
                    f'__pf_p+=__pf_t.length(); __pf_i++; }} return __pf_s; }}()'
                )
            if len(args) >= 3:
                # target is read more than once: evaluate it once.
                return evaluate_args_once(
                    args, (1,),
                    lambda a: (
                        f'[&](){{ std::string __pf_s={a[0]}; auto __pf_p=__pf_s.find({a[1]}); '
                        f'if(__pf_p!=std::string::npos){{ const std::string& __pf_r={a[2]}; '
                        f'::_pf_text_replace_room(__pf_s,{a[1]},__pf_r); '
                        f'__pf_s.replace(__pf_p,{a[1]}.length(),__pf_r); }} return __pf_s; }}()'),
                    "_pf_str_a")
            return 'std::string("")'

        if (func_name in {"contains", "startswith", "endswith"}
                and getattr(self, "_may_split_utf16", False) and len(args) == 2):
            self._uses_tv_string_units = True

            def test_units(bound):
                text, part = map(compared_text, bound)
                if func_name == "contains":
                    return f"::_pf_u16_contains({text}, {part})"
                at_end = "true" if func_name == "endswith" else "false"
                return f"::_pf_u16_affix({text}, {part}, {at_end})"

            return evaluate_args_once(args, range(2), test_units, "_pf_str_a")

        if func_name == "split" and getattr(self, "_uses_array_slice_views", False):
            return STR_FUNC_MAP[func_name](args, result_type="std::vector<std::string>")

        if func_name in STR_FUNC_MAP and STR_FUNC_MAP[func_name] is not None:
            if func_name in ("length", "pos", "match"):
                # These count or match in UTF-16 units / characters through
                # tv_string_units.
                self._uses_tv_string_units = True
            if func_name == "trim":
                if not self._uses_tv_string_trim:
                    # Requested evaluators rewrite authored identifier
                    # tokens, including inside a qualified expression.
                    self._tv_string_trim_name = self._allocate_generated_cpp_name(
                        TV_STRING_TRIM_NAME, self._safe_name_occupied.copy())
                self._uses_tv_string_trim = True
                return STR_FUNC_MAP[func_name](
                    args, self._tv_string_trim_name, trims_a_fixed_text(node))
            return evaluate_args_once(
                args, STR_ARGS_READ_REPEATEDLY.get(func_name, ()),
                STR_FUNC_MAP[func_name], "_pf_str_a")

        self._refuse_unknown_function(node)

    def _constant_round_literal(self, node: FuncCall) -> str | None:
        """The literal of a call that rounds a constant to digits, itself or in a script function.

        Digits of a constant round another way than those of a run value, so
        the function's own C++ can't give the constant's result.
        """
        resolver = ConstantResolver.for_program(self, self.ctx.ast)
        literal = resolver.call_literal(node) if resolver.rounds_to_digits(node) else None
        return None if literal is None else self._ordinary_expr(literal)

    def _constant_color_literal(self, node: FuncCall) -> str | None:
        """The literal of a script function's color of constants with a part outside 0 to 255.

        TradingView works such a call out ahead of the run. The function's own C++ makes the
        color as on the bars, where that part comes out another way.
        """
        literal = ConstantResolver.for_program(self, self.ctx.ast).cut_color(node)
        return None if literal is None else self._ordinary_expr(literal)

    def _constant_call_number(self, node: FuncCall) -> str | None:
        """The number a script function gives for constants, as Pine text, or None."""
        value = ConstantResolver.for_program(self, self.ctx.ast).numeric_value(
            node, contract="round")
        return None if value is None else self._arith_expr_to_str(NumberLiteral(value=value))

    def _visit_math_call(self, func_name: str, node: FuncCall) -> str:
        self._refuse_called_variable(node, "math", sigs.MATH_CONSTANTS)
        intrinsic = sigs.get_intrinsic("math", func_name)
        if intrinsic is not None and (intrinsic.keyword_names_verified or intrinsic.variadic):
            bind_intrinsic_arguments(node, intrinsic, filename=self.ctx.filename)
        arg_nodes = _merge_kwargs(
            node.args, node.kwargs, sigs.get_param_names("math", func_name),
            lambda arg: arg,
            intrinsic=intrinsic,
        )
        self._require_math_arguments(func_name, node)
        if func_name == "round" and len(arg_nodes) == 2:
            literal = self._constant_round_literal(node)
            if literal is not None:
                return literal
        args = _math_arguments(func_name, arg_nodes, self._visit_expr, self._visit_float_arg)
        # Functions whose C++ isn't a plain call
        if func_name == "round" and len(args) == 2:
            # Preserve a missing integer precision in the helper's double slot.
            args[1] = self._coerce_int_slot(args[1], arg_nodes[1], "double")
            return _math_round_digits_expr(args)
        if func_name == "round_to_mintick":
            return f"this->_pf_round_to_mintick_({args[0]})"
        if func_name == "todegrees":
            return f"({args[0]} * 180.0 / M_PI)"
        if func_name == "toradians":
            return f"({args[0]} * M_PI / 180.0)"
        if func_name == "random":
            frame = self._security_fallback_frame
            return self._random_draw(
                node, arg_nodes, args, () if frame is None else frame["args"][5])
        if func_name == "avg" and self._mean_adds_doubles(arg_nodes):
            sum_expr = " + ".join(f"(double)({a})" for a in args)
            return f"(({sum_expr}) / {len(args)}.0)"
        if func_name in ("min", "max"):
            return _math_minmax_na_expr(func_name, args, _signed_zeros_can_meet(arg_nodes))
        if func_name in MATH_FUNC_MAP:
            mapped = MATH_FUNC_MAP[func_name]
            if "{0}" in mapped:
                return mapped.format(*args)
            return f"{mapped}({', '.join(args)})"
        if func_name != "sum":
            self._refuse_unknown_function(node)
        return self._copy_without_state(node)

    @cached_property
    def _calls_in_loops(self) -> frozenset[int]:
        """The written calls that a loop can run more than once. A request in a
        loop works its payload out apart from the loop."""
        repeated = set()
        pending = [(self.ctx.ast, False)]
        while pending:
            node, in_loop = pending.pop()
            in_loop = in_loop or isinstance(node, (ForStmt, ForInStmt, WhileStmt))
            if isinstance(node, FuncCall):
                if in_loop:
                    repeated.add(id(node))
                in_loop = in_loop and ValueBindings.call_namespace(node) != "request"
            pending.extend((child, in_loop) for child in syntax_children(node))
        return frozenset(repeated)

    def _random_streams_member(self, sec_id: int | None) -> str:
        """The member that holds the streams of the chart, or of a request."""
        if sec_id is None:
            return self._generated_helper_name(("random-streams",), "_pf_random_streams")
        return f"_sec{sec_id}_random_streams"

    @cached_property
    def _fixed_values(self) -> FixedValues:
        return FixedValues(
            self.ctx.ast, self.ctx.written_decl_bindings, self.ctx.filename, self._budget)

    def _copy_parameters(self, copy: dict | None) -> dict:
        """The qualifiers of the parameters of a function's copy, the widest of
        all the calls that run it."""
        ranks: dict = {}
        for caller, call in (copy or {}).get("reached_by", {}).values():
            given = self._fixed_values.parameters(
                copy["fname"], call, self._copy_parameters(caller))
            ranks = {key: max(rank, ranks.get(key, rank)) for key, rank in given.items()}
        return ranks

    def _seed_is_fixed(self, seed: ASTNode, bindings) -> bool:
        """Whether the seed of a draw stands before the first bar. A parameter
        is what the calls hand over that lead to the draw."""
        if self._security_arg_history_sec is None:
            copy = self._func_instances.get(self._current_instance_name)
            return self._fixed_values.is_fixed(seed, self._copy_parameters(copy))
        return self._fixed_values.is_fixed(seed, self._security_parameters(bindings))

    def _random_draw(self, node: FuncCall, arg_nodes: list, args: list[str], bindings=()) -> str:
        """The next number of this place's stream for the seed of the call.

        A place is a written call. Every copy of a function has places of its
        own, as it has its own ``ta.*`` state, and so has every request. The
        streams are not part of what a repeated calculation of a bar puts back
        (``_script_state_members``), so it goes on with the next number.

        A request reads the text of a variable or an argument wherever the
        payload names it. Such a call runs once on a requested bar, so the
        evaluator holds its number for the later reads. A call that a loop can
        repeat draws on every pass.

        A seed of 0 is no seed if it is fixed before the first bar. If a bar
        works it out, the place goes on where it stands. The engine has a call
        for each, and the one for a fixed seed takes the number of the place.
        """
        sec_id = self._security_arg_history_sec
        if sec_id is None:
            key = (self._current_instance_name, getattr(self, "_active_func_name", None), id(node))
            held = False
        else:
            key = (*self._security_argument_call_path(bindings), id(node))
            held = self._calls_in_loops.isdisjoint(key)
        places = self._random_streams.setdefault(sec_id, {})
        if key not in places:
            # Without a seed the number of the place is where its stream begins.
            place = sum(map(len, self._random_streams.values()))
            places[key] = (len(places), place, held, node)
        index, place, held, _node = places[key]
        arguments = [*args, *("0.0", "1.0", "0")[len(args):]]
        if len(args) > 2:
            arguments[2] = na_preserving_int_cast(args[2], "int64_t")
        if len(args) < 3 or self._seed_is_fixed(arg_nodes[2], bindings):
            arguments.append(f"{place}u")
        draw = f"this->{self._random_streams_member(sec_id)}[{index}].draw({', '.join(arguments)})"
        if not held:
            return draw
        number = f"_sec{sec_id}_drawn_{index}"
        return f"({number} ? *{number} : {number}.emplace({draw}))"

    # ------------------------------------------------------------------
    # Arg/kwarg resolution (PineScript parameter signatures)
    # ------------------------------------------------------------------

    def _timeframe_change_from(self, node: FuncCall) -> str:
        """The bar a ``timeframe.change`` compares this one with: the bar that
        the same place saw last. Every copy of a function is its own place."""
        owner, path = self._current_instance_name, (id(node),)
        frame = self._security_fallback_frame
        if frame is not None:
            owner, bindings = frame["args"][0], frame["args"][5]
            path = (*self._security_argument_call_path(bindings or ()), id(node))
            if self._security_skippable_calls.isdisjoint(path):
                # It runs on every requested bar, so it saw the one before.
                return "prev_bar_timestamp_"
        # The node stays with its member, so that its id names no other one.
        member, _node = self._period_members.setdefault(
            (owner, path), (f"_pf_period_{len(self._period_members) + 1}", node))
        return f"_pf_period_from({member}, current_bar_.timestamp)"

    def _visit_timeframe_from_seconds(self, node: FuncCall) -> str:
        intrinsic = sigs.BUILTIN_FUNCTIONS["timeframe.from_seconds"]
        parameter, = intrinsic.primary.params
        argument = self._resolve_func_args(node, intrinsic.name).get(parameter.name)
        if argument is None or len(node.args) + len(node.kwargs) != 1:
            message, hint = render_diagnostic("PF-E1088", {
                "name": intrinsic.name,
                "message": f"requires exactly one '{parameter.name}' argument",
                "spelled": f"{intrinsic.name}({parameter.name})",
            })
            self._codegen_error(node, message, hint)
        if isinstance(argument, NumberLiteral) and type(argument.value) is int:
            return self._cpp_std_string(timeframe_from_seconds(argument.value))

        if not self._may_be_number(argument):
            from ..pine_spelling import expr_start

            argument_type = (public_type_name(self._type_spec_from_expr(argument))
                             or public_cpp_type_name(self._text_type(argument)))
            message, hint = render_diagnostic("PF-E2095", {
                "function_name": intrinsic.name,
                "argument_type": argument_type,
                "parameter_type": parameter.pine_type.value,
                "name": parameter.name,
            })
            self._codegen_error(expr_start(argument), message, hint)
        if self._timeframe_from_seconds_name is None:
            self._timeframe_from_seconds_name = self._allocate_generated_cpp_name(
                TIMEFRAME_FROM_SECONDS_NAME, self._safe_name_occupied.copy(),
            )
        return f"::{self._timeframe_from_seconds_name}({self._visit_float_arg(argument)})"

    def _timeframe_seconds(self, timeframe: str) -> str:
        """The seconds of ``timeframe``, the C++ of a text that only the run knows."""
        if self._timeframe_seconds_name is None:
            self._timeframe_seconds_name = self._allocate_generated_cpp_name(
                TIMEFRAME_SECONDS_NAME, self._safe_name_occupied.copy())
        return f"::{self._timeframe_seconds_name}({timeframe}, script_tf_)"

    def _visit_date_text(self, node: FuncCall, argument) -> str:
        """``timestamp(text)``: a text the script alone decides is read here,
        any other one on the bar (``settled_texts``, ``date_text``)."""
        if self._is_uncalled_parameter(argument):
            # Nothing gives it a type, and nothing runs this.
            return "na<int64_t>()"
        written_type = public_type_name(self._type_spec_from_expr(argument))
        cpp_type = self._text_type(argument)
        if written_type != "string" and cpp_type != "std::string":
            from ..pine_spelling import expr_start

            self._codegen_error(expr_start(argument), *render_diagnostic("PF-E2095", {
                "function_name": "timestamp",
                "argument_type": written_type or public_cpp_type_name(cpp_type),
                "parameter_type": "string",
                "name": "dateString",
            }))
        texts, can_change = date_texts(node)
        moments = {text: _parse_pine_datestring_ms(text) for text in texts}
        for text, moment in moments.items():
            if moment is None:
                # Whatever way it comes, also in an arm that is never taken:
                # TradingView refuses the script (CE10275).
                self._codegen_error(node, *render_diagnostic("PF-E5027", {"args": text}))
        if (not can_change and len(set(moments.values())) == 1
                and not self._expr_contains_user_call(argument)):
            return f"{moments[texts[0]]}LL"
        if self._date_text_name is None:
            self._date_text_name = self._allocate_generated_cpp_name(
                DATE_TEXT_NAME, self._safe_name_occupied.copy())
        arguments = [self._visit_expr(argument)]
        if moments:
            pairs = ", ".join(f'{{"{self._cpp_string_escape(text)}", {moment}LL}}'
                              for text, moment in moments.items())
            arguments.append(f"{{{pairs}}}")
        return f"::{self._date_text_name}({', '.join(arguments)})"

    @cached_property
    def _uncalled_functions(self) -> dict:
        """The functions and methods that no line of the script calls, also not
        through another one, by the scope of their names. A call counts for
        every definition of the name it spells."""
        named: dict[str, list] = {}
        for info in self.ctx.func_infos:
            if info.node is not None:
                named.setdefault(info.node.name, []).append(info)
        pending: list = [statement for statement in self.ctx.ast.body
                         if not isinstance(statement, (FuncDef, MethodDef))]
        while pending:
            for call in self._iter_func_calls(pending.pop()):
                name = getattr(call.callee, "name", getattr(call.callee, "member", None))
                pending += [info.node for info in named.pop(name, ())]
        return {
            f"method_{info.udt_type_name}_{name}" if info.is_udt_method
            else f"func_{info.name}": info
            for name, infos in named.items() for info in infos
        }

    def _is_uncalled_parameter(self, node) -> bool:
        """Whether ``node`` reads a parameter without a type of a function that
        no line of the script calls."""
        scope = self.ctx.identifier_binding_scopes.get(id(node))
        info = self._uncalled_functions.get(scope) if isinstance(scope, str) else None
        if info is None or node.name not in info.node.params:
            return False
        hints = (info.node.annotations or {}).get("param_type_hints", [])
        index = info.node.params.index(node.name)
        return index >= len(hints) or not hints[index]

    def _may_be_number(self, node) -> bool:
        """Whether nothing that is known of the type of ``node`` speaks against
        a number."""
        actual = self._type_spec_from_expr(node)
        return self._text_type(node) in ("int", "int64_t", "double") and (
            actual is None or (
                actual.kind == "primitive"
                and actual.name in ("int", "int64", "float", "number", "na")))

    def _visit_float_arg(self, node) -> str:
        """Render an actual double argument through the numeric destination rule."""
        if node is not None and ValueBindings.is_omitted_argument(node) and (
                ValueBindings.is_table(node) or self._is_color_value(node)
                or not self._may_be_number(node)):
            # A variable named na that holds no number leaves an order its default.
            node = None
        if node is None:
            return "na<double>()"
        return self._coerce_int_slot(self._visit_expr(node), node, "double")

    def _bound_arguments(self, node: FuncCall, record: sigs.IntrinsicFunc) -> dict:
        """The arguments of a call by the parameter names of its record in the
        table; one left out has no entry. A call that doesn't bind has nothing
        to lower: the support checker refuses it, and so does this."""
        validate_intrinsic_keywords(record, node.kwargs, dialect=self.ctx.ast.dialect)
        problem = signature_problem(record, node)
        if problem is not None:
            self._codegen_error(
                expr_start(problem.at if problem.at is not None else node),
                *render_diagnostic("PF-E1088", {
                    "name": record.name, "message": signature_refusal(problem),
                    "spelled": problem.spelled,
                }))
        return {**dict(zip(record.param_names, node.args)), **node.kwargs}

    def _resolve_func_args(self, node: FuncCall, sig_key: str) -> dict:
        """Merge positional args and kwargs into a dict keyed by parameter name.

        Uses the PineScript parameter ordering from signatures registry.
        """
        # Namespace records use their short name; dotted builtin records use
        # the complete key in BUILTIN_FUNCTIONS (e.g. timeframe.change).
        parts = sig_key.split(".", 1)
        intrinsic = (
            sigs.get_intrinsic(parts[0], parts[1]) if len(parts) == 2 else None
        )
        if intrinsic is None:
            intrinsic = sigs.get_intrinsic(None, sig_key)
        validate_intrinsic_keywords(
            intrinsic,
            node.kwargs,
            dialect=self.ctx.ast.dialect,
        )
        param_names = intrinsic.param_names if intrinsic is not None else []
        result: dict = {}
        # Map positional args by parameter name
        for i, arg in enumerate(node.args):
            if i < len(param_names):
                result[param_names[i]] = arg
        # kwargs override positional
        result.update(node.kwargs)
        return result
