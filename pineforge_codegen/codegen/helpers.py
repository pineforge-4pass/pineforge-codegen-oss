"""Pure-utility codegen helpers.

Mixin holding stateless / near-stateless name-mangling and AST-walk
helpers used everywhere in the codegen. Lives here so the heavier
visitor / emitter mixins can depend on it without owning its
implementation. Keep this module free of imports from any other
``codegen/*`` submodule (the generated data module ``host_members``
aside) so it stays at the bottom of the dependency graph.

Mixin contract: ``NamingHelper`` reads at most one piece of host state,
``self._all_member_names`` (used by ``_func_safe_name``). The class
mixing this in (``CodeGen``) sets that attribute in its constructor.
"""

from __future__ import annotations

import re

from ..ast_nodes import (
    BinOp, Identifier, MemberAccess, TypeDecl, EnumDecl, FuncCall, FuncDef, MethodDef,
    VarDecl, Assignment, TupleAssign, ForStmt, ForInStmt,
)
from ..limits import iter_ast_nodes
from ..pine_spelling import AUTHORED_SCRIPT_NAMES
from ..signatures import SESSION_FLAG_MEMBERS
from .host_members import HOST_MEMBER_NAMES


# Integer C++ types an na-capable ``double`` expression may be narrowed into.
# ``bool`` has its own Pine truthiness lowering below: unlike a C++ cast, it
# treats both the floating NaN and the integer ``na`` sentinel as false.
NA_PRESERVING_INT_TYPES = ("int", "int64_t")
_INT_LITERAL_TEXT = re.compile(
    r"^\s*\(?(?:[-+]?\d+)(?:LL|ULL|L|U)?\)?\s*$"
)


# Both the numeric constructor grammar and the chart use this member type.
NUMERIC_OPERATOR_CPP_TYPE = "double"
# Pine takes two floats at most this far apart for equal.
PINE_FLOAT_COMPARISON_BAND = 1e-10


def whole_operation(op: str, left: int, right: int) -> int:
    """``left op right`` for ``+``, ``-`` and ``*`` of whole numbers as
    TradingView works it out: in a double, so each step is rounded to 53 bits
    and 9007199254740992 + 1 stays 9007199254740992."""
    left, right = float(left), float(right)
    return int(left + right if op == "+" else left - right if op == "-" else left * right)


def number_cpp(value: int | float) -> str:
    """A number the script states, in C++. A whole number from 2 to the 53rd
    on is a double there, as every number that can grow so far."""
    return str(float(value) if type(value) is int and abs(value) >= 1 << 53 else value)


def operator_cpp_type(node, infer_type) -> str:
    """The type used for an operator when inferring a destination."""
    if isinstance(node, BinOp):
        if node.op in ("==", "!=", ">", "<", ">=", "<=", "and", "or"):
            return "bool"
        if "std::string" in (infer_type(node.left), infer_type(node.right)):
            return "std::string"
    elif node.op == "not":
        return "bool"
    return NUMERIC_OPERATOR_CPP_TYPE


def ternary_cpp_type(tt: str, ft: str) -> str:
    """The common C++ destination for two typed value arms."""
    if tt.startswith("std::vector") or ft.startswith("std::vector"):
        return tt if tt.startswith("std::vector") else ft
    if tt == "std::string" or ft == "std::string":
        return "std::string"
    if tt == "double" or ft == "double":
        return "double"
    if tt == "int64_t" or ft == "int64_t":
        return "int64_t"
    if tt == "bool" and ft == "bool":
        return "bool"
    return tt


def requested_string_global(ctx, node) -> bool:
    """Does this identifier read the script declaration whose history is requested?"""
    if not isinstance(node, Identifier):
        return False
    decl = getattr(ctx, "requested_string_history_globals", {}).get(node.name)
    return decl is not None and ctx.identifier_binding_nodes.get(id(node)) is decl


def _int_cast_body(v: str, target: str) -> str:
    """Return a captured value in the destination width."""
    # Keep missing values missing. No whole number of C++ holds an infinity, so
    # it is missing here, too. Stop a finite overflow at the nearest non-missing
    # integer so a bad index cannot become a missing or valid array index.
    # The upper bound is exclusive: the largest int64 rounds up as a double.
    limit = 1 << (63 if target == "int64_t" else 31)
    maximum = f"std::numeric_limits<{target}>::max()"
    narrow = ""
    if target == "int":
        narrow = (
            f"else if constexpr (sizeof({v}) > sizeof(int)) "
            f"return is_na({v}) ? na<int>() : "
            f"(int)std::clamp<int64_t>({v}, -{maximum}, {maximum}); "
        )
    return (
        f"if constexpr (std::is_floating_point_v<decltype({v})>) "
        f"return !std::isfinite({v}) ? na<{target}>() : {v} < -{limit}.0 ? -{maximum} "
        f": {v} >= {limit}.0 ? {maximum} : ({target}){v}; "
        f"{narrow}else return is_na({v}) ? na<{target}>() : ({target}){v}; "
    )


def na_preserving_int_cast(value_cpp: str, int_cpp_type: str = "int") -> str:
    """Evaluate once and check missingness in the original width before narrowing."""
    # Integer literals are proven non-``na``. Keep the historical explicit
    # cast for these tiny paths so a helper does not churn every matrix/color
    # call that passes a literal index or channel.
    if _INT_LITERAL_TEXT.fullmatch(value_cpp):
        return f"({int_cpp_type})({value_cpp})"
    if int_cpp_type in NA_PRESERVING_INT_TYPES:
        return (f"[&](){{ auto _pf_v = ({value_cpp}); "
                f"{_int_cast_body('_pf_v', int_cpp_type)}}}()")
    return (f"[&](){{ auto _pf_v = ({value_cpp}); "
            f"return is_na(_pf_v) ? na<{int_cpp_type}>() : "
            f"({int_cpp_type})_pf_v; }}()")


def number_array(array_cpp: str, cpp_type: str) -> str:
    """A copy of an array of numbers with numbers of a C++ type in it. A missing
    number stays missing."""
    element = ("is_na(_pf_item) ? na<double>() : (double)_pf_item" if cpp_type == "double"
               else na_preserving_int_cast("_pf_item", cpp_type))
    return (
        f"[](const auto& _pf_values) {{ std::vector<{cpp_type}> _pf_result; "
        "_pf_result.reserve(_pf_values.size()); "
        "for (auto _pf_item : _pf_values) "
        f"_pf_result.push_back({element}); "
        f"return _pf_result; }}({array_cpp})"
    )


def int64_array(array_cpp: str) -> str:
    """A copy of an array of numbers with 64-bit whole numbers in it."""
    return number_array(array_cpp, "int64_t")


def checked_int_length(value_cpp: str) -> str:
    """An invalid length must not become a usable window or repeat count."""
    if _INT_LITERAL_TEXT.fullmatch(value_cpp):
        return na_preserving_int_cast(value_cpp)
    return (
        f"[&](){{ auto _pf_v = ({value_cpp}); "
        "if (_pf_v < -2147483648.0 || _pf_v >= 2147483648.0) return na<int>(); "
        f"{_int_cast_body('_pf_v', 'int')}}}()"
    )


def limit_int_cast(value_cpp: str) -> str:
    """The double of a count that limits something, as an ``int``. An infinite limit
    is never reached: the largest whole number stands for it, and the smallest for
    minus infinity. A missing count stays missing."""
    return (
        f"[&](){{ auto _pf_v = ({value_cpp}); "
        "if (std::isinf(_pf_v)) return _pf_v > 0 ? 2147483647 : -2147483647; "
        f"{_int_cast_body('_pf_v', 'int')}}}()"
    )


# C++ whose evaluation cannot be observed, so reading it twice -- or once per
# loop iteration -- is harmless: a literal, a name or member chain (a history
# read of it at a literal offset included), an na.
_PLAIN_READ_CPP = re.compile(
    r"[A-Za-z_]\w*(?:(?:\.|->)[A-Za-z_]\w*)*(?:\[\d+\])?"
    r"|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
    r'|std::string\("(?:[^"\\]|\\.)*"\)'
    r"|na<[\w:]+>\(\)"
)


# A text that is written out in the C++ (``NamingHelper._cpp_std_string``).
_WRITTEN_TEXT = re.compile(r'std::string(\("(?:[^"\\\r\n]|\\.)*"(?:, \d+)?\))')


def compared_text(value_cpp: str) -> str:
    """The C++ of a text that is only compared or looked for.

    Nobody keeps it, so one that is written out needs no string of its own:
    the program reads it where it stands. Any other C++ is left as it is.
    """
    written = _WRITTEN_TEXT.fullmatch(value_cpp)
    return f"std::string_view{written.group(1)}" if written else value_cpp


def _strip_outer_parens(text: str) -> str:
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        for i, ch in enumerate(text):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(text) - 1:
                return text  # the first "(" closes before the end: "(a) + (b)"
        text = text[1:-1].strip()
    return text


def cpp_is_plain_read(value_cpp: str) -> bool:
    """True when evaluating ``value_cpp`` more than once cannot be observed."""
    return _PLAIN_READ_CPP.fullmatch(_strip_outer_parens(value_cpp)) is not None


_NUMBER_CPP = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def cpp_is_number(value_cpp: str) -> bool:
    """Whether ``value_cpp`` is a number written out: never missing, never infinite."""
    return _NUMBER_CPP.fullmatch(_strip_outer_parens(value_cpp)) is not None


def evaluate_args_once(args: list[str], indices, render, token: str) -> str:
    """``render(args)`` with every argument evaluated once, left to right.

    Pine evaluates each call argument exactly once. A lowering template that
    reads an argument twice, or once per loop iteration, re-runs that
    argument's C++, so a stateful call in it (a ``ta.*`` compute(), a user
    function with state) runs more than once per execution. Every argument
    in ``indices`` that is not a plain read is bound once to a lambda local,
    together with every earlier argument that is not, so the left-to-right
    order holds; the template then reads the bindings. A call whose
    ``indices`` arguments are all plain reads renders exactly as before.
    """
    need = [i for i in indices if i < len(args) and not cpp_is_plain_read(args[i])]
    if not need:
        return render(list(args))
    bound = list(args)
    decls = []
    for i in range(max(need) + 1):
        if cpp_is_plain_read(args[i]):
            continue
        decls.append(f"auto&& {token}{i} = ({args[i]});")
        bound[i] = f"{token}{i}"
    return f"([&]() {{ {' '.join(decls)} return {render(bound)}; }}())"


def pine_index_int_cast(value_cpp: str) -> str:
    """Narrow a numeric index after checking its *original* na sentinel.

    Table-driven matrix methods receive C++ text without the source AST.
    Converting an integer sentinel to ``double`` first loses it (INT64_MIN is
    finite as a double), so this helper retains the source C++ type until the
    `is_na` check. Bool has no separate na state in Pine v6.
    """
    if _INT_LITERAL_TEXT.fullmatch(value_cpp):
        return f"(int)({value_cpp})"
    return (
        f"([&](){{ auto _pf_idx_v = ({value_cpp}); "
        f"using _pf_idx_t = std::decay_t<decltype(_pf_idx_v)>; "
        f"if constexpr (std::is_same_v<_pf_idx_t, bool>) "
        f"return (int)_pf_idx_v; "
        f"else {_int_cast_body('_pf_idx_v', 'int')}}}())"
    )


def pine_truth_cast(value_cpp: str) -> str:
    """Convert one scalar expression using Pine's boolean truthiness.

    Pine's boolean context is false for ``na``.  C++ differs for both numeric
    sentinels: ``bool(NaN)`` is true and ``bool(INT_MIN)`` is true.  Keep the
    expression single-evaluation and use ``if constexpr`` so the generated
    lambda is valid for either a real ``bool`` or a numeric scalar.  The final
    branch is intentionally a normal C++ conversion for a type that cannot
    carry Pine ``na`` (for example an engine handle); callers only use this
    helper at scalar boolean boundaries.
    """
    return (
        f"[&](){{ auto _pf_bool_v = ({value_cpp}); "
        f"using _pf_bool_t = std::decay_t<decltype(_pf_bool_v)>; "
        f"if constexpr (std::is_same_v<_pf_bool_t, bool>) {{ "
        f"return _pf_bool_v; }} "
        f"else if constexpr (std::is_floating_point_v<_pf_bool_t> || "
        f"std::is_integral_v<_pf_bool_t>) {{ "
        f"return is_na(_pf_bool_v) ? false : (_pf_bool_v != 0); }} "
        f"else {{ return static_cast<bool>(_pf_bool_v); }} }}()"
    )


def unary_sign_cpp(op: str, operand_cpp: str) -> str:
    """``(-x)`` / ``(+x)``, the operand parenthesized when its text starts
    with a sign: a negative constant inlined as its literal (``NEG = -5``)
    under ``-`` was ``(--5)``, a decrement of a literal, which does not
    compile. Every other operand keeps its spelling."""
    if operand_cpp[:1] in ("-", "+"):
        return f"({op}({operand_cpp}))"
    return f"({op}{operand_cpp})"


def color_alpha_cast(value_cpp: str, whole: bool = False) -> str:
    """Convert Pine transparency without feeding ``na<int>()`` to color.hpp.

    color.hpp's ``new_color`` takes the transparency as a double and stores
    the alpha byte nearest 255 * (100 - t) / 100, as TradingView does, so a
    finite value passes through unrounded: ``color.new(c, 10.5)`` reads back
    11 (tests/test_e2e_color_tapes.py). TradingView's
    ``color.new``/``color.rgb`` treat a missing transparency as 100 (fully
    transparent); the integer ``na`` sentinel would read as a transparency
    far below 0. ``whole`` marks a proven integer from 0 to 100, which keeps
    the historic ``(int)`` conversion: it leaves the value as it is.
    """
    value = "(int)_pf_color_v" if whole else "(double)_pf_color_v"
    return (
        f"[&](){{ auto _pf_color_v = ({value_cpp}); "
        f"using _pf_color_t = std::decay_t<decltype(_pf_color_v)>; "
        f"if constexpr (std::is_same_v<_pf_color_t, bool>) "
        f"return _pf_color_v ? 1 : 0; "
        f"else return is_na(_pf_color_v) ? 100 : {value}; }}()"
    )


# A comment or a string or character literal of the generated C++, which
# spells no raw string literal and no digit separator.
_CPP_COMMENT_OR_LITERAL = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.S
)


def cpp_code_only(cpp: str) -> str:
    """``cpp`` with every comment and string or character literal replaced by
    a space: what is left is code, which a script's string cannot spell."""
    return _CPP_COMMENT_OR_LITERAL.sub(" ", cpp)


# Preserve the historic spelling for names already escaped in released TUs.
LEGACY_CPP_RESERVED = frozenset({
    "exp", "log", "abs", "max", "min", "and", "or", "not",
    "int", "float", "bool", "string", "short", "long", "new", "delete",
    "class", "struct", "return", "void", "auto", "const", "static",
    "prepare_script_run",
})

# Every C++17 keyword and alternative operator token, plus the C++20
# additions.  Pine reserves some of these itself, but the others are legal
# Pine identifiers and must not reach a C++ declaration unchanged.
CPP_KEYWORDS = frozenset("""
    alignas alignof and and_eq asm auto bitand bitor bool break case catch
    char char8_t char16_t char32_t class co_await co_return co_yield compl
    concept const consteval constexpr constinit const_cast continue decltype
    default delete do double dynamic_cast else enum explicit export extern
    false float for friend goto if inline int long mutable namespace new
    noexcept not not_eq nullptr operator or or_eq private protected public
    register reinterpret_cast requires return short signed sizeof static
    static_assert static_cast struct switch template this thread_local throw
    true try typedef typeid typename union unsigned using virtual void
    volatile wchar_t while xor xor_eq
""".split())

# C++20 contextual spellings can be identifiers in some contexts, but can
# become special after future emitter changes or on newer compilers.
CPP_CONTEXTUAL = frozenset({"final", "override", "import", "module"})

# Non-keyword native type names emitted without a namespace qualifier.
# A Pine value, parameter or callable with one of these spellings can
# hide a declaration type, cast, template argument or lambda return type
# throughout the generated class, including its nested request scopes.
# Engine type names and the namespace roots are in CPP_EMITTER_NAMES below.
CPP_NATIVE_TYPE_NAMES = frozenset({
    "int32_t", "int64_t", "uint32_t", "uint64_t", "size_t", "time_t", "tm",
})

# Macros visible through the standard and engine headers included by every
# generated TU.  Their expansion in a member declaration is invalid C++.
CPP_STANDARD_MACROS = frozenset("""
    __LINE__ __FILE__ __DATE__ __TIME__ __TIMESTAMP__ __cplusplus
    __STDC__ __STDC_HOSTED__ __STDC_VERSION__ __STDC_MB_MIGHT_NEQ_WC__
    __STDC_UTF_16__ __STDC_UTF_32__
    NULL EOF NAN INFINITY HUGE HUGE_VAL HUGE_VALF HUGE_VALL
    stdin stdout stderr assert offsetof va_start va_end va_arg va_copy
    EXIT_SUCCESS EXIT_FAILURE RAND_MAX MB_CUR_MAX EDOM ERANGE EILSEQ
    CHAR_BIT CHAR_MIN CHAR_MAX SCHAR_MIN SCHAR_MAX UCHAR_MAX
    SHRT_MIN SHRT_MAX USHRT_MAX INT_MIN INT_MAX UINT_MAX
    LONG_MIN LONG_MAX ULONG_MAX LLONG_MIN LLONG_MAX ULLONG_MAX
    INT8_MIN INT8_MAX UINT8_MAX INT16_MIN INT16_MAX UINT16_MAX
    INT32_MIN INT32_MAX UINT32_MAX INT64_MIN INT64_MAX UINT64_MAX
    INTPTR_MIN INTPTR_MAX UINTPTR_MAX PTRDIFF_MIN PTRDIFF_MAX
    SIZE_MAX SIG_ATOMIC_MIN SIG_ATOMIC_MAX WCHAR_MIN WCHAR_MAX
    WINT_MIN WINT_MAX INTMAX_MIN INTMAX_MAX UINTMAX_MAX
    M_E M_PI M_LOG2E M_LOG10E M_LN2 M_LN10 M_PI_2 M_PI_4
    M_1_PI M_2_PI M_2_SQRTPI M_SQRT2 M_SQRT1_2
    PINEFORGE_HAS_NATIVE_LOWERING_V1 PINEFORGE_HAS_NATIVE_LIVE_V1
    PINEFORGE_HAS_AUX_SECURITY_FEED_V1 PINEFORGE_HAS_SCRIPT_RUN_PREPARE_V1
    PINEFORGE_HAS_RUN_FAILURE_CODES_V1 PINEFORGE_HAS_TIMEZONE_STOP_V1
    PINEFORGE_HAS_TRADE_HISTORY_POLICY_V1
    PINEFORGE_HAS_MAX_UNFILLED_ORDERS_V1 PINEFORGE_HAS_LIST_LIMITS_V1
    PINEFORGE_HAS_BAR_MAGNIFIER_NOT_GIVEN_V1
    PINEFORGE_HAS_SYMBOL_SECURITY_EVAL_V1
    PINEFORGE_HAS_SYMBOL_KEY_RESOLVE_V1
    PINEFORGE_HAS_SYMBOL_PRO_NAME_V1
    PINEFORGE_HAS_RUNTIME_CONTEXT_SERVICE_V1
    PINEFORGE_HAS_SECURITY_CHART_PUBLICATION_V1
    PINEFORGE_HAS_TIME_TRADINGDAY_CALENDAR_V1 PINEFORGE_HAS_SESSION_KIND_V1
    PINEFORGE_HAS_EXIT_ALERT_TEXTS_V1
    PINEFORGE_HAS_STANDING_DRAWINGS_V1 PINEFORGE_HAS_LINEFILLS_FOLLOW_V1
    _PF_NO_DATA_STOP _PF_OTHER_SYMBOL_STOP _PF_ARRAY_STOP _PF_COLLECTION_STOP
    _PF_NA_STOP _PF_LIMIT_STOP _PF_UNSUPPORTED_STOP _PF_STRING_STOP _PF_TIMEZONE_STOP
    _PF_ENGINE_INVARIANT _PF_INVARIANT_AT _PF_SETTING_FAILURE _PF_LIST_ROOM _PF_LIST_MOST
    PINEFORGE_HAS_EXPLICIT_PINE_EXECUTION_ADAPTER_V1
    PINEFORGE_NO_STRATEGY_DECLS PF_PINE_TIME_HAS_SESSION_DAY
    PF_PINE_TIME_SESSION_DAY_ARGS PF_VWAP_HAS_SESSION_ANCHOR
    PF_VWAP_SESSION_ANCHOR_ARGS PF_ALMA_HAS_FLOOR
    PF_KC_HAS_USE_TRUE_RANGE PF_VWAP_HAS_ANCHOR_INPUT
    PF_PIVOT_LEVELS_HAS_ANCHOR
    PF_ABI_VERSION PF_NATIVE_API_VERSION
    PF_CAPABILITIES_API_VERSION PF_SETTINGS_API_VERSION
    MB_LEN_MAX CHAR_WIDTH SCHAR_WIDTH UCHAR_WIDTH SHRT_WIDTH USHRT_WIDTH
    INT_WIDTH UINT_WIDTH LONG_WIDTH ULONG_WIDTH LLONG_WIDTH ULLONG_WIDTH
    BOOL_MAX BOOL_WIDTH
    SNAN SNANF SNANL SNANF16 SNANF32 SNANF64 SNANF128
    SNANF32X SNANF64X SNANF128X
    HUGE_VAL_F16 HUGE_VAL_F32 HUGE_VAL_F64 HUGE_VAL_F128
    HUGE_VAL_F32X HUGE_VAL_F64X HUGE_VAL_F128X
    FP_ILOGB0 FP_ILOGBNAN FP_LLOGB0 FP_LLOGBNAN
    FP_INT_UPWARD FP_INT_DOWNWARD FP_INT_TOWARDZERO
    FP_INT_TONEARESTFROMZERO FP_INT_TONEAREST
    FP_NAN FP_INFINITE FP_ZERO FP_SUBNORMAL FP_NORMAL
    fpclassify signbit isfinite isnormal isnan isinf
    MATH_ERRNO MATH_ERREXCEPT math_errhandling MAXFLOAT
    issignaling issubnormal iszero isgreater isgreaterequal isless
    islessequal islessgreater isunordered iseqsig
    _MATH_H __GLIBC_INTERNAL_STARTING_HEADER_IMPLEMENTATION __FP_LONG_MAX
    __SIMD_DECL __MATHCALL_VEC __MATHDECL_VEC __MATHCALL __MATHDECL
    __MATHCALLX __MATHDECLX __MATHDECL_1_IMPL __MATHDECL_1 __MATHDECL_ALIAS
    __MATHREDIR _Mdouble_ __MATH_PRECNAME __MATH_DECLARING_DOUBLE
    __MATH_DECLARING_FLOATN __dremieee128 __gammaieee128
    __REDIRTO __REDIRTO_ALT __MATH_DECLARE_LDOUBLE
    __MATHCALL_NARROW_ARGS_1 __MATHCALL_NARROW_ARGS_2 __MATHCALL_NARROW_ARGS_3
    __MATHCALL_NARROW_NORMAL __MATHCALL_NARROW_REDIR __MATHCALL_NARROW
    _Mret_ _Marg_ __MATHCALL_NAME __MATHCALL_REDIR_NAME __MATHCALL_REDIR_NAME2
    __MATH_TG __MATH_TG_F32 __MATH_TG_F64X __MATH_EVAL_FMT2
    _LIBC_LIMITS_H_ _LIMITS_H _GLIBCXX_INCLUDE_NEXT_C_HEADERS
    _GLIBCXX_CMATH _GLIBCXX_CLIMITS __cpp_lib_hypot __cpp_lib_interpolate
    PINEFORGE_EXECUTION_OBSERVER_H PINEFORGE_REPORT_SINK_H
    PINEFORGE_SELECTED_WINDOW_PLAN_H PINEFORGE_NATIVE_C_API_H PINEFORGE_H
    PINEFORGE_HAS_NATIVE_C_API_V1 PINEFORGE_HAS_NATIVE_STRATEGY_HOST_V23
    PINEFORGE_EXPORT_NATIVE_STRATEGY PINEFORGE_HAS_EQUITY_METRICS_FOLD_V1
    PINEFORGE_HAS_NATIVE_DAY_PARTITION_V1
    PF_PENDING_ORDER_STRUCT_VERSION PF_PENDING_ORDER_FIELD_COUNT
    PF_PENDING_ORDER_STR_CAP PINEFORGE_ARRAY_HPP PINEFORGE_DETAIL_O1_STORE_HPP
    PINEFORGE_SELECTED_WINDOW_H PINEFORGE_REPORT_MODE_H PF_REPORT_ENVELOPE_VERSION
    PINEFORGE_HAS_OPTIONAL_REPORT_SEQUENCES_V1 PINEFORGE_HAS_TA_SERIES_LENGTH
    PINEFORGE_HAS_PINE_POSITIONAL_LAG
    PINEFORGE_PLACEMENT_AUDIT PINEFORGE_HAS_TRADE_SCRATCH_V1
    PINEFORGE_HAS_PINE_FIXED_SUPERTREND PINEFORGE_HAS_PINE_FIXED_LENGTH
    PINEFORGE_HAS_PINE_FLAT_RANGE
    PINEFORGE_HAS_PINE_SAR PINEFORGE_HAS_PINE_DMI_REFERENCE
    PINEFORGE_HAS_PINE_MFI PINEFORGE_HAS_PINE_RCI PINEFORGE_HAS_PINE_CCI
    PINEFORGE_HAS_PINE_SERIES_WMA PINEFORGE_HAS_PINE_SERIES_VWMA
    PINEFORGE_HAS_PINE_SERIES_ALMA PINEFORGE_HAS_PINE_SERIES_LINREG
    PINEFORGE_HAS_PINE_SERIES_BB PINEFORGE_HAS_PINE_SERIES_BBW
    PINEFORGE_HAS_PINE_SERIES_VWAPBANDS PINEFORGE_HAS_PINE_SERIES_VWAP_BANDS
    PINEFORGE_HAS_PINE_SERIES_STDEV PINEFORGE_HAS_PINE_SERIES_VARIANCE
    PINEFORGE_HAS_PINE_SERIES_DEV PINEFORGE_HAS_PINE_SERIES_RANGE
    PINEFORGE_HAS_PINE_SERIES_MEDIAN PINEFORGE_HAS_PINE_SERIES_MODE
    PINEFORGE_HAS_PINE_SERIES_PERCENTRANK
    PINEFORGE_HAS_PINE_SERIES_PERCENTILELINEAR
    PINEFORGE_HAS_PINE_SERIES_PERCENTILE_LINEAR
    PINEFORGE_HAS_PINE_SERIES_CORRELATION
    PINEFORGE_HAS_PINE_SERIES_MATHSUM PINEFORGE_HAS_PINE_SERIES_MATH_SUM
    PINEFORGE_HAS_PINE_SERIES_STOCH PINEFORGE_HAS_PINE_SERIES_CCI
    PINEFORGE_HAS_PINE_SERIES_MFI PINEFORGE_HAS_PINE_SERIES_MOM
    PINEFORGE_HAS_PINE_SERIES_ROC PINEFORGE_HAS_PINE_SERIES_CMO
    PINEFORGE_HAS_PINE_SERIES_WPR PINEFORGE_HAS_PINE_SERIES_COG
    PINEFORGE_HAS_PINE_SERIES_RISING PINEFORGE_HAS_PINE_SERIES_FALLING
    PINEFORGE_HAS_PINE_SERIES_PIVOT PINEFORGE_HAS_PINE_SERIES_CHANGE
    PF_PINE_TIME_HAS_SYMINFO_TZ PF_LEG_PRICE_SETTER
    PINEFORGE_VERSION_H PINEFORGE_VERSION_MAJOR PINEFORGE_VERSION_MINOR
    PINEFORGE_VERSION_PATCH PINEFORGE_VERSION_STRING PINEFORGE_VERSION_FULL
    PINEFORGE_GIT_SHA PF_STATIC_ASSERT PF_STATIC_ASSERT_JOIN_ PF_STATIC_ASSERT_JOIN
    PF_API PINEFORGE_HAS_NATIVE_SECURITY_FEED_V1 PINEFORGE_HAS_NATIVE_FX_CURVE_V1
    PINEFORGE_HAS_SCRATCH_TABLES_V1 PINEFORGE_HAS_CACHE_POLICY_V1
    PF_CACHE_KIND_LEDGER_CACHE PF_CACHE_KIND_TRADE_PAGES PF_CACHE_KIND_DEPENDENCY_PAGES
    PF_CACHE_KIND_EXIT_PAGES PF_CACHE_KIND_BOOK_PAGES PF_CACHE_KIND_RETAINED_SEQUENCE_PAGES
    PF_CACHE_KIND_COHORT_ID_PAGES PF_CACHE_KIND_EXIT_RANK_PAGES PF_CACHE_KIND_ERASED_MINIMA_PAGES
    PF_CACHE_KIND_CONSUMED_CYCLE_PAGES PF_CACHE_KIND_POSITION_TAIL_PAGES
    PF_CACHE_KIND_SUCCESSOR_ROOT_PAGES PF_CACHE_KIND_RECEIPT_TAIL_PAGES
    PF_CACHE_KIND_CHAIN_SEGMENT_PAGES PF_CACHE_KIND_EQUITY_CURVE_PAGES
    PF_CACHE_KIND_TA_HISTORY_PAGES PF_CACHE_KIND_FEED_CALENDAR_PAGES
    PF_CACHE_KIND_RECORDED_SERIES_PAGES PF_CACHE_KIND_PROJECTION_EXIT_PAGES
    PF_STATE_QUERY_ALLOWED_V1 PF_STATE_QUERY_SELECTED_WINDOW_AFTER_SEAL_V1
    PF_STATE_QUERY_INVALID_HANDLE_V1 PINEFORGE_HAS_SYMBOL_FEED_V1
    PINEFORGE_HAS_SYMBOL_FEED_COLUMN_V1 PINEFORGE_HAS_SYMBOL_FACTS_V1
    PINEFORGE_HAS_RECORDED_SERIES_V1 PINEFORGE_HAS_OUTPUTS_V1 PF_OUTPUTS_API_VERSION
    PINEFORGE_HAS_SYMBOL_FEED_BORROWED_V1 PF_STREAM_ENGINE_LAYOUT_VERSION
    PINEFORGE_HAS_REPORT_SINK_V1
    PF_NATIVE_OK PF_NATIVE_E_HANDLE PF_NATIVE_E_STRUCT PF_NATIVE_E_TAG
    PF_NATIVE_E_ARGUMENT PF_NATIVE_E_STATE PF_NATIVE_E_REJECTED PF_NATIVE_E_UNSUPPORTED
    PF_NATIVE_E_EXCEPTION PF_NATIVE_E_NOT_WORKING PF_NATIVE_E_INVALID_TARGET
    PF_NATIVE_E_RUN_FAILED PF_NATIVE_E_REFUSED PF_NATIVE_ABSENT PF_NATIVE_FAILURE_CALLBACK
    PF_NATIVE_DECISION_V1_BASE_SIZE PF_NATIVE_WORKING_V1_BASE_SIZE PF_NATIVE_WORKING_V1_ARM_SIZE
    PF_NATIVE_LOT_EXCURSION_V1_BASE_SIZE PF_NATIVE_REQUEST_V1_BASE_SIZE
    PF_NATIVE_REQUEST_V1_ANCHOR_SIZE PF_NATIVE_REQUEST_V1_SIZING_SIZE PF_NATIVE_REQUEST_V1_SEED_SIZE
    PF_NATIVE_RUN_SPEC_EXT_V1_BASE_SIZE PF_NATIVE_RUN_SPEC_EXT_V1_RISK_SIZE
    PF_NATIVE_RUN_SPEC_EXT_V1_POLICY_SIZE PF_NATIVE_RUN_SPEC_EXT_V1_AUXILIARY_SIZE
    PF_NATIVE_RUN_SPEC_EXT_V1_RETENTION_SIZE PF_NATIVE_CALLBACKS_V1_BASE_SIZE
    PF_NATIVE_CALLBACKS_V1_HOOKS_SIZE PF_NATIVE_CALLBACKS_V1_POLICY_SIZE
    PF_SAVED PF_SAVED_INSIDE PF_SAVED_BY_HAND PF_SAVED_NOT PF_SAVED_NONE PF_SAVED_BASE
    PF_NEVER_SAVED PF_SAVED_EACH PF_SAVED_COUNTED
""".split())
# save/line.hpp counts the members of a line up to 128.
CPP_STANDARD_MACROS |= frozenset(f"PF_SAVED_{count}" for count in range(1, 129))
# math.h spells this complete constant family for these exact formats.
CPP_STANDARD_MACROS |= frozenset(
    base + suffix
    for base in (
        "M_E", "M_LOG2E", "M_LOG10E", "M_LN2", "M_LN10", "M_PI",
        "M_PI_2", "M_PI_4", "M_1_PI", "M_2_PI", "M_2_SQRTPI",
        "M_SQRT2", "M_SQRT1_2",
    )
    for suffix in ("f", "l", "f16", "f32", "f64", "f128", "f32x", "f64x")
)

# Identifiers used by the emitter as class/type names, namespaces, and
# generated state members or inherited methods. A user member with one of
# these names can duplicate state, hide a type/callee, or (GeneratedStrategy)
# conflict with the constructor.
# Engine namespaces, types and callees are imported by ``using namespace
# pineforge``. Class members still need these escapes; user type handles use
# their own qualified names.
CPP_EMITTER_NAMES = frozenset("""
    GeneratedStrategy BacktestEngine Bar Series PineArray PineMap PineMatrix map_reference_value
    PineGenericMatrix PineStrategyConfig PineStrategyHost StrategyOverrides
    SymInfo ReportC MagnifierDistribution ChartPoint Line Box Label Linefill StandingDrawings
    std pineforge ta math report report_sink report_sequence
    source native_calendar RunFailureCode
    pine_color QtyType CommissionType XLoc YLoc RunFailureInfo
    normalize_timezone_for_posix
    on_bar on_source_bar prepare_script_run configure_pine_strategy
    configure_security_evaluators snapshot_script_state restore_script_state
    commit_script_state save_script_state load_script_state load_runtime_request
    set_strategy_override set_input
    set_magnifier_volume_weighted strategy_declares_bar_magnifier fill_report run
    strategy_capabilities_api_version strategy_capabilities_receipt
    strategy_confirmed_bar_api_version strategy_confirmed_bar_receipt
    strategy_order_shapes_api_version strategy_order_shapes_receipt
    strategy_id_sites_api_version strategy_id_sites_receipt
    strategy_memory_sites_api_version strategy_memory_sites_receipt
    strategy_requested_periods_api_version strategy_requested_periods_receipt
    strategy_settings_api_version strategy_get_effective_settings
    strategy_create strategy_create_checked strategy_free report_free
    run_backtest run_backtest_full run_backtest_full_checked
    strategy_set_input strategy_set_input_checked
    strategy_set_override strategy_set_override_checked
    strategy_set_magnifier_volume_weighted
    strategy_reads_trade_history
    precalculate bar
    strategy_entry strategy_close strategy_close_all strategy_exit
    strategy_exit_cancel_bracket strategy_cancel strategy_cancel_all strategy_order
    pine_bar_index pine_last_bar_index is_first_tick is_last_tick
    history_advances_new_bar security_series_slot_is_new last_bar_dual_entry_path
    live_position_size pending_order_count market_admission_journal
    pine_time pine_time_close pine_time_tradingday pine_time_tradingday_calendar
    pine_time_offset pine_hour pine_minute pine_second pine_dayofmonth
    pine_dayofweek pine_month pine_year pine_weekofyear
    pine_log_info pine_log_warning pine_log_error
    pine_asin pine_acos pine_atan pine_log10
    pine_str_match pine_str_split pine_str_format_time
    pine_str_format_tv pine_str_tostring pine_str_tostring_tv
    pine_runtime_error pine_enum_str_at pine_session_ismarket
    pine_no_data_stop pine_other_symbol_stop pine_array_stop pine_collection_stop
    pine_na_stop pine_limit_stop pine_unsupported_stop pine_string_stop
    pine_timezone_stop pine_engine_invariant note_run_failure note_run_failure_unknown
    pine_session_ispostmarket pine_session_ispremarket
    _pf_time_tradingday_ _pf_syminfo_session_ _pf_period_from _pf_period script_tf_
    tf_change tf_is_daily tf_is_intraday tf_is_monthly tf_is_seconds
    tf_is_weekly tf_multiplier tf_to_seconds time_close timestamp main_period
    round_to_mintick calc_qty
    pf_noop
    pf_line_new pf_line_new_pts pf_line_copy pf_line_delete
    pf_line_get_price pf_line_get_x1 pf_line_get_x2 pf_line_get_y1 pf_line_get_y2
    pf_line_set_first_point pf_line_set_second_point pf_line_set_x1 pf_line_set_x2
    pf_line_set_xloc pf_line_set_xy1 pf_line_set_xy2 pf_line_set_y1 pf_line_set_y2
    pf_label_new pf_label_new_pt pf_label_copy pf_label_delete
    pf_label_get_text pf_label_get_x pf_label_get_y pf_label_set_point
    pf_label_set_text pf_label_set_x pf_label_set_xloc pf_label_set_xy
    pf_label_set_y pf_label_set_yloc
    pf_box_new pf_box_new_pts pf_box_copy pf_box_delete
    pf_box_get_bottom pf_box_get_left pf_box_get_right pf_box_get_top
    pf_box_set_bottom pf_box_set_bottom_right_point pf_box_set_left
    pf_box_set_lefttop pf_box_set_right pf_box_set_rightbottom pf_box_set_top
    pf_box_set_top_left_point pf_box_set_xloc
    pf_linefill_new pf_linefill_delete pf_linefill_get_line1 pf_linefill_get_line2
    pf_linefills_follow
    _PF_DRAWING_UNBOUNDED _PF_DRAWING_STANDING
    _PFDrawingArg _pf_drawing_get _pf_drawing_set
    _pf_drawing_na _pf_collect_drawings _pf_collect_lines_ _pf_collect_boxes_
    _pf_collect_labels_ _pf_new _pf_held
    _pf_collect_linefills_ _pf_one_linefill _pf_filled_line_ _pf_delete_line
    get_input_int get_input_float get_input_bool get_input_string
    _pf_record_failure _pf_refuse_failed_setting _pf_settings_declared_config
    _pf_record_setting_failure _pf_require_settings_ok _pf_apply_override
    _pf_setting_failed_ _pf_setting_failure_ _pf_setting_failure_info_
    _pf_setting_error_base _pf_latched_setting_error _pf_invariant_at
    _pf_settings_inputs _pf_settings_overrides _pf_set_input_checked
    _pf_set_override_checked _pf_settings_receipt _pf_requested_periods
    _pf_close_entries_rule_word _pf_default_qty_type_word _pf_commission_type_word
    _pf_recorded _pf_recorded_by_close
    _pf_symbol_is_chart _pf_symbol_data_installed _pf_symbol_column
    _pf_symbol_invalid _pf_symbol_feed_named _pf_symbol_feed_names
    _pf_bar_in_currency
    _pf_run_backtest_full_impl _pf_array_id
    _pf_insert_concat_range
    _pf_derive_prefix _pf_derive_ticker
    _pf_heikinashi_head _pf_heikinashi_tail _pf_is_heikinashi _pf_plain_id _pf_heikinashi_id
    _pf_inherit_id _pf_standard_id
    _pf_heikinashi_bar
    _pf_tv_trim _pf_tv_increment_digits _pf_tv_digits _pf_tv_round_digits _pf_tv_pattern
    _PFTvPattern _pf_tv_pattern_fault
    _pf_tv_number_style _pf_tv_keyword _pf_tv_time_style _pf_tv_spelling _pf_tv_plain
    _pf_tv_limit _pf_tv_choices _pf_tv_item _pf_tv_row _pf_tv_array _pf_tv_matrix
    _pf_u16_length _pf_u16_pos _pf_u16_decode _pf_u16_encode _pf_u16_substr
    _pf_u16_substr_position _pf_u16_substr_checked
    _pf_u16_affix _pf_u16_contains _pf_u16_half_at _pf_u16_has_half _pf_u16_rejoin
    _pf_case_range_contains _pf_case_full_map _pf_case_simple_map
    _pf_case_decode _pf_case_encode _pf_case_before_cased _pf_case_after_cased
    _pf_case_map _pf_case_upper _pf_case_lower _pf_case_char
    _pf_whole_steps _pf_on_step _pf_round_digits _pf_round_to_mintick_
    _pf_u8_decode_points _pf_u8_match _pf_u8_trim
    _security_helper_series_ _security_helper_series_str_ _security_helper_series_int_
    _use_precalc _var_initialized _varip_initialized _varip_bar _ta_initialized_ _inputs_initialized_
    _pf_lines_ _pf_boxes_ _pf_labels_ _pf_linefills_
    _PFPolyline _PFPolylineRec _pf_polylines_ _pf_collect_polylines_
    _PFPoint _PFPoints _pf_points_
    _PFTables _pf_tables_
    _pf_script_state_checkpoint_ _PFScriptState _PFForeignEmaSeeding
    _PFKC _PFKCW _PFAnchoredVWAP _PFAnchoredVWAPBands _PFSeriesSma
    _PFPivotPointLevels _PFArrayField _PFTvFormatValue
    _PFCollectionTraits _PFArrayHistoryValue _PFCollectionHistory _PFLocalArrayHistory
    _PFListRoom _PFHolds
    _PFText _pf_text_end _pf_text_units _pf_text_check _pf_text_room
    _pf_text_repeat_room _pf_text_replace_room _pf_text_replace_all_room _pf_text_put
    _pf_collection_history_changed kLoopTimeLimitMs kTvFloatStepEnd
    _PFRequestedBar _PFRequestedRun _pf_requested_bar_ _pf_requested_value_ _pf_timeframe_
    _pf_values_given_
    _PFOutside _pf_in_request_
    checked_settings trace is_na na nz fixnan
""".split())

# Generated history kinds (codegen/base.py::_prepare_inline_history_members).
# Only session_call advances its counter past authored names; the older
# families retain their numbering and are reserved by the pattern below.
INLINE_HISTORY_KINDS = (
    "hist_call", "series_arg", "udf_series_arg", "session_call", "fn_global_hist",
)


# Names reserved defensively against generated-C++ allowlist refusals and
# callee shadowing. They are legal Pine identifiers (``free`` as in free
# margin, ``system``/``socket`` as ordinary words). The allowlist
# (``cpp_allowlist.py``) refuses many bare; ``fclose`` is refused only when
# its address is taken. Reserving them makes ``_safe_name`` emit
# ``pf_safe_<name>`` instead.
LIBC_RESERVED_NAMES = frozenset("""
    __asm __asm__ _Pragma
    system popen pclose fork vfork posix_spawn posix_spawnp syscall
    mmap mprotect ptrace
    unshare setns clone clone3 mount umount umount2 pivot_root chroot prctl seccomp
    pthread_create thrd_create __clone thread jthread async
    exec execl execle execlp execv execve execvp execvpe execveat
    dlopen dlsym dlclose
    fopen freopen fdopen fclose open openat
    socket connect bind listen accept getaddrinfo
    getenv setenv unsetenv tzset mktime timegm putenv secure_getenv __secure_getenv
    filesystem fstream ifstream ofstream
    malloc calloc realloc free memcpy memmove memset
""".split())

# HOST_MEMBER_NAMES (codegen/host_members.py, derived by
# scripts/gen_host_members.py from the emitter and the host header): the host
# members the generated class reads or writes unqualified. A script identifier
# with one of these names would hide the member (``session_isfirstbar_ =
# close > open`` became the value of ``session.isfirstbar``).
CPP_RESERVED = set(
    LEGACY_CPP_RESERVED | CPP_KEYWORDS | CPP_CONTEXTUAL |
    CPP_NATIVE_TYPE_NAMES | CPP_STANDARD_MACROS | CPP_EMITTER_NAMES |
    HOST_MEMBER_NAMES | LIBC_RESERVED_NAMES
)

# Qualify this optional engine call if Pine declares its name. A script
# that never calls the engine member then keeps its original C++ spelling.
SECURITY_SERIES_MARK = "mark_security_series_selected"
_ROUNDING_NAMES = frozenset({
    "_pf_whole_steps", "_pf_on_step", "_pf_round_digits", "_pf_round_to_mintick_",
    "price_tick_at",
})

# Temporaries the emitter declares in the C++ it generates around a user's
# expression: nz's ``[&]{ auto _nz_v = (x); ... }()``, a comparison's
# ``_pna_l`` / ``_pna_r``, a history read's ``_hv``, a switch's
# ``__switch_val_N``, timestamp()'s calendar fields, the str.* / array.*
# templates' locals (``__pf_s``, ``__pf_it``, ...). An authored identifier
# spelled like one was captured: the generated local shadowed it where the
# user's expression read it (``nz(x, _nz_v)`` read the lambda's own
# ``_nz_v``) or initialized itself from itself (``_pna_l > close`` did not
# compile). ``_safe_name`` escapes an authored spelling of any of them. A
# temporary whose name the emitter allocates against the authored spellings
# itself (``__pf_map_iter_N``, ``_pf_udt_Item__pf2``) is not listed. An
# array's or a matrix's history member (``_pf_collection_hist_<name>``,
# ``_pf_collection_hist_<n>_<name>``) is reserved the same way: a script
# variable of that spelling was a second member of one name.
CPP_TEMPORARY_NAMES = frozenset("""
    _nz_v _nz_y _fixnan_v _pna_l _pna_r _hv _hidx _sv
    _out _func_ret _pf_v _pf_idx_v _pf_idx_t _pf_bool_v _pf_bool_t _pf_round_v
    _pf_color_v _pf_color_t _pf_color_base _pf_color_alpha _pf_sign_v
    _pf_gradient_v _pf_gradient_lo _pf_gradient_hi _pf_gradient_a _pf_gradient_b
    _pf_fraction _pf_packed _pf_shift _pf_from _pf_to
    _pf_series_raw _pf_raw _pf_val_t _pf_out _pf_prior
    _pf_hist_offset_raw _pf_hist_offset_numeric _pf_hist_offset _pf_hist_bar
    _pf_calendar_ts _pf_calendar_tz
    _pf_timeframe_arg _pf_word _pf_unit
    _pf_fx_from _pf_fx_to _pf_fx_ignore _pf_fx_account _pf_fx_error _pf_requested
    _tz _yr _mo _dy _hr _min _sc _res _old _old_tz _had_old _secs
    _last_tz _last_yr _last_mo _last_dy _last_hr _last_min _last_sc
    _last_res
    __pf_s __pf_r __pf_p __pf_i __pf_j __pf_t __pf_it __pf_m __pf_c __pf_n
    __pf_k __pf_b __pf_ma __pf_mb __pf_f __pf_d __pf_best __pf_bc __pf_rank
    __pf_idx __pf_occ
    _pf_number_text
    _pf_substring_text _pf_substring_begin _pf_substring_end _pf_substring_error
    _pf_array_new_size _pf_array_new_value _pf_array_new_size_type _pf_array_new_error
    _pf_read _pf_v5_l _pf_v5_r _pf_wide_l _pf_wide_r _pf_w
    _pf_symbol _pf_keys _pf_colon _pf_color _pf_bar_back _pf_ema_seeding
    _pf_history_array _pf_history_offset _pf_matrix_target _pf_matrix_index _pf_removed
    _pf_array_bar
    _pf_i _pf_n _pf_sum _pf_value _pf_peer _pf_low _pf_high _pf_ranked
    _pf_missing _pf_needle _pf_size _pf_pos _pf_item _pf_first _pf_chain
    _pf_sort_descending _pf_sort_element _pf_sort_indices _pf_sort_i _pf_sort_j
    _pf_sort_left _pf_sort_right _pf_last _pf_less _pf_place _pf_check _pf_line
    _pf_requested_values
""".split())
# These numbered members and locals keep their source-order spelling rather
# than allocating against authored names. Double coercions append underscores
# to _pf_w to distinguish nested temporaries. Reserve their complete spellings,
# just as for fixed temporaries, without reserving ordinary underscore names.
_CPP_TEMPORARY_PATTERN = re.compile(
    r"_v\d+|_secval_\d+(?:_v\d+)?|_tuple_result_\d+(?:_elem_\d+)?|_tuple_unused_\d+|__switch_val_\d+"
    r"|__selection_value_\d+"
    r"|_for_(?:start|end|end_eval|step|down|passes|next)_\d+"
    r"|_pf_(?:str|array|round)_a\d+|_pf_slot_open_\d+|_pf_period_\d+"
    r"|_pf_shared_\d+_\d+|_pf_len_\d+_*|__pf_array\w*|__pf_raw_\w+"
    r"|_pf_collection_hist_\w+"
    r"|_pf_substring_arg\d+|_pf_case_arg\d+|_pf_held_arg\d+"
    r"|_pf_w_+"
    r"|_req_sec_(?:lower_tf_)?\d+(?:_\d+)?|_precalc_\w+|(?:_pf_closed)?_sec\d+_\w+"
    r"|_pf_(?:sec|rec)_missing_\d+|_pf_sec_(?:missed|larger|currency|rated?)_\d+|_eval_security_\d+"
    r"|_RuntimeSec\d+|_runtime_(?:feed|request)_\d+"
    r"|_PFRequested(?:State|Kept)_\d+|_pf_requested_(?:now|kept|at|result|lines|collect)_\d+_"
    r"|_ta_\w+_\d+(?:(?:_cs|__ni|_u)\d+)*"
    r"|_prev_fixnan_\d+(?:(?:_cs|__ni|_u)\d+)*|_result__ta_\w+"
    r"|_(?:hist_call|series_arg|udf_series_arg|fn_global_hist)_\d+"
    r"|_s_(?:open|high|low|close|volume|hl2|hlc3|ohlc4|hlcc4|ask|bid)"
    r"|_strat_\w+|_pf_selection__pf_var_init_\w+"
)


def is_emitter_temporary(name: str) -> bool:
    """Whether ``name`` is spelled like a temporary of the emitter's."""
    return (name in CPP_TEMPORARY_NAMES
            or _CPP_TEMPORARY_PATTERN.fullmatch(name) is not None)


# Bare C++ identifiers that ``strategy.*`` (and a few other) read-only
# accessors lower to as zero-arg free-function calls — e.g.
# ``strategy.grossprofit`` -> ``gross_profit()`` (see codegen/visit_expr.py
# and codegen/emit_top.py). A user variable emitted with one of these names
# becomes a class member that shadows the engine accessor, so the codegen
# would emit ``gross_profit = gross_profit();`` and clang rejects the call
# ("called object type 'double' is not a function"). Escaping such user
# identifiers in ``_safe_name`` keeps the two namespaces disjoint; the
# accessor call strings are emitted verbatim and never routed through
# ``_safe_name``, so they are unaffected. Keep in sync with the accessor
# lowerings if new bare-call accessors are added.
BUILTIN_ACCESSOR_NAMES = {
    "signed_position_size", "position_entry_name", "position_entry_name_text",
    "count_wintrades", "count_losstrades", "eventrades",
    "net_profit", "gross_profit", "gross_loss",
    "grossprofit_percent", "grossloss_percent",
    "max_contracts_held_all", "max_contracts_held_long",
    "max_contracts_held_short", "max_drawdown_percent", "max_runup_percent",
    "avg_trade", "avg_trade_percent", "avg_winning_trade", "avg_losing_trade",
    "avg_winning_trade_percent", "avg_losing_trade_percent",
    "margin_liquidation_price", "open_profit", "current_equity",
    "open_trades_capital_held",
    # The host's own ``time_close()``: a ``time_close[k]`` history Series
    # member of that name would shadow the call its value is pushed from.
    "time_close",
}


class NamingHelper:
    """Identifier escaping, callee resolution, and a generic AST walker.

    Mixed into ``CodeGen``; not meant to be instantiated standalone.
    Methods that need shared state (``_all_member_names``) document the
    contract explicitly so substitution is safe."""

    # Set by CodeGen.__init__; declared here only as documentation of the
    # mixin contract. Stays a plain set; the host class owns the value.
    _all_member_names: set[str]

    @staticmethod
    def _cpp_string_escape(s: str) -> str:
        """Escape a Python string for embedding inside a C++ string literal."""
        return (
            s.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
            .replace("\0", "\\000")
        )

    @staticmethod
    def _cpp_std_string(s: str) -> str:
        """A ``std::string`` expression for the Pine string ``s``.

        A literal without a NUL is spelled as it always was. ``std::string("...")``
        is built from a C string, which ends at the first NUL, so a literal that
        holds one is built with its own length: the number of bytes the string
        stands for, UTF-8 bytes included (the ASCII pass spells each non-ASCII
        character as the octal escapes of those bytes), and the string keeps
        everything after the NUL. The length is written as a number, not as a
        ``sizeof`` of the literal, so the literal still appears once: the
        readers of the emitted text (checked settings, the inertness tests) see
        one literal per authored string."""
        escaped = NamingHelper._cpp_string_escape(s)
        if "\0" in s:
            return f'std::string("{escaped}", {len(s.encode("utf-8"))})'
        return f'std::string("{escaped}")'

    # ``_cpp_std_string``'s spelling of a literal that holds a NUL; group 1 is
    # the quoted literal.
    _SIZED_STD_STRING = re.compile(r'std::string\(("(?:[^"\\\r\n]|\\.)*"), \d+\)')

    @staticmethod
    def _unsized_std_string(cpp: str) -> str:
        """``cpp`` with the byte count of a lowered NUL literal left out.

        The default and the options of an input stay C strings: the settings
        receipt and the getter's default stop at the first NUL, as they are
        documented to, and the manifest must equal both. A text that is not a
        counted literal is returned as it is."""
        sized = NamingHelper._SIZED_STD_STRING.fullmatch(cpp.strip())
        return f"std::string({sized.group(1)})" if sized else cpp

    @staticmethod
    def _cpp_comment_escape(s: str) -> str:
        """Keep text (a script's string rendered into it) inside the C++
        ``/* ... */`` comment it is written in."""
        return s.replace("/*", "/ *").replace("*/", "* /")

    def _initialise_safe_names(self, ast) -> None:
        """Reserve all authored spellings before assigning escaped ones.

        A fixed ``_name_`` escape can itself collide with an authored
        ``_name_``.  Pre-allocating against the entire AST makes the mapping
        stable and one-to-one regardless of emission order.
        """
        authored: set[str] = set()
        bound: set[str] = set()
        local_bindings: set[str] = set()
        direct_declarations = {id(node) for node in ast.body}
        function_names = {
            node.name for node in ast.body if isinstance(node, FuncDef)
        }
        for node, _depth in iter_ast_nodes(ast):
            for attr in ("name", "var", "member"):
                value = getattr(node, attr, None)
                if isinstance(value, str) and value:
                    authored.add(value)
            for attr in ("names", "vars", "params", "members"):
                values = getattr(node, attr, None)
                if isinstance(values, list):
                    authored.update(value for value in values
                                    if isinstance(value, str) and value)
            if isinstance(node, TypeDecl):
                authored.update(field.name for field in node.fields)
                bound.update(field.name for field in node.fields)
            elif isinstance(node, EnumDecl):
                bound.add(node.name)
                bound.update(node.members)
            elif isinstance(node, VarDecl):
                bound.add(node.name)
                if (id(node) not in direct_declarations
                        and not node.is_var and not node.is_varip):
                    local_bindings.add(node.name)
            elif isinstance(node, TupleAssign):
                bound.update(node.names)
            elif isinstance(node, (FuncDef, MethodDef)):
                bound.add(node.name)
                bound.update(node.params)
            elif isinstance(node, (ForStmt, ForInStmt)):
                if node.var:
                    bound.add(node.var)
                if isinstance(getattr(node, "vars", None), list):
                    bound.update(node.vars)
        # A history-read builtin becomes a Series member of its own name.
        ctx = getattr(self, "ctx", None)
        if "time_close" in getattr(ctx, "series_vars", ()):
            bound.add("time_close")
        # Sibling-block and owner-qualified persistent identities need not
        # occur in the syntax. Reserve them before escaping any name, and let
        # their declarations and consumers use the same safe-name mapping.
        storage_names = {
            name for name, _, _ in getattr(ctx, "var_members", ())
        }
        bound.update(storage_names)
        authored.update(storage_names)
        self._safe_name_map: dict[str, str] = {}
        self._safe_name_occupied = authored
        self._safe_name_bound = bound
        self._qualified_engine_calls = bound & {SECURITY_SERIES_MARK}
        # Only a script that needs the rounding helpers can hide them.
        # Keep existing spellings for unrelated scripts, including functions.
        unused_rounding_names = bound & _ROUNDING_NAMES
        if unused_rounding_names:
            traces = getattr(ctx, "pf_trace_pragmas", None) or ()
            if any(
                namespace == "math" and (func == "round_to_mintick" or
                    (func == "round" and len(node.args) + len(node.kwargs) == 2))
                for root in (ast, *(p.expr_node for p in traces))
                for node, _ in iter_ast_nodes(root) if isinstance(node, FuncCall)
                for func, namespace in [self._resolve_callee(node.callee)]
            ):
                unused_rounding_names.clear()
        for name in sorted(bound):
            if name in self._qualified_engine_calls or name in unused_rounding_names:
                self._safe_name_map[name] = name
            elif (name in CPP_RESERVED or name in BUILTIN_ACCESSOR_NAMES
                    or is_emitter_temporary(name)):
                self._allocate_safe_name(name)
        # A script-scope declaration the analyzer named apart from a built-in
        # variable (``pine_spelling.AUTHORED_SCRIPT_NAMES``) is private in the
        # analysis only. Its C++ member keeps the spelling the script wrote,
        # the one it had before it was named apart and the one a host reads
        # it by (``strategy.low``), unless the generated class needs that
        # spelling for something else: another binding the script spells so
        # (a function, a field, an earlier declaration named apart), or the
        # built-in's own history Series, which a read bound to the built-in
        # indexes (``ctx.series_vars``). A spelling that is itself escaped
        # keeps the private one. Declarations are taken in source order.
        series_names = set(getattr(ctx, "series_vars", ()))
        script_names = (getattr(ast, "annotations", None) or {}).get(
            AUTHORED_SCRIPT_NAMES, {})
        for storage, written in script_names.items():
            if (storage in self._safe_name_map or written in bound
                    or written in series_names
                    or written in self._safe_name_map.values()
                    or written in CPP_RESERVED
                    or written in BUILTIN_ACCESSOR_NAMES
                    or is_emitter_temporary(written)):
                continue
            self._safe_name_map[storage] = written
            self._safe_name_occupied.add(written)
        # Buffered locals already keep their function apart through the
        # member-collision path. Ordinary locals need separate value and
        # callable spellings so an on_bar local cannot hide a class method.
        function_names.intersection_update(
            info.name for info in getattr(ctx, "func_infos", ())
        )
        # A call-site suffix already separates these functions from locals.
        variant_owners = (
            set(getattr(ctx, "func_ta_ranges", ()))
            | set(getattr(ctx, "func_series_vars", ()))
            | set(getattr(ctx, "func_var_members", ()))
            | set(getattr(ctx, "func_security_clone_only", ()))
        )
        function_names.difference_update(
            name for name in variant_owners
            if getattr(ctx, "func_call_site_counts", {}).get(name, 0) > 0
        )
        member_names = set(getattr(ctx, "series_vars", ()))
        member_names.update(
            name for name, _, _ in getattr(ctx, "var_members", ())
        )
        self._local_function_names: dict[str, str] = {}
        for name in sorted((local_bindings & function_names) - member_names):
            self._local_function_names[name] = self._safe_name(name)
            self._allocate_safe_name(name)

        # Analyzer-qualified storage (including sibling-block members) and
        # TA/fixnan sites can have names absent from the authored AST. Clones
        # and generated methods share their C++ class namespace. Reserve exact
        # identities, rather than treating every authored _csN suffix as private.
        self._safe_name_occupied.update(
            self._safe_name(name) for name in member_names
        )
        self._safe_name_occupied.update(
            self._safe_name(name)
            for name, _ptype in getattr(ctx, "global_var_decls", ())
        )
        for sites in (
            getattr(ctx, "ta_call_sites", ()),
            getattr(ctx, "fixnan_sites", ()),
        ):
            self._safe_name_occupied.update(site.member_name for site in sites)
        self._generated_class_names: dict[tuple, str] = {}
        self._func_variant_callsite: dict[tuple[str, str], int] = {}

    def _generated_class_name(self, key: tuple, preferred: str) -> str:
        """Allocate a composed Pine identity outside fixed helper namespaces."""
        if (preferred in CPP_RESERVED or preferred in BUILTIN_ACCESSOR_NAMES
                or is_emitter_temporary(preferred)):
            # Suffixing a reserved family such as _secN_* never escapes it.
            # Change the leading token before checking exact occupied names.
            preferred = f"pf_safe_{preferred}"
        return self._generated_helper_name(key, preferred)

    def _generated_helper_name(self, key: tuple, preferred: str) -> str:
        """Allocate one stable identity, including a helper's own namespace."""
        allocated = self._generated_class_names
        if key not in allocated:
            allocated[key] = self._allocate_generated_cpp_name(
                preferred, self._safe_name_occupied
            )
        return allocated[key]

    def _allocate_safe_name(self, name: str) -> str:
        if name in LEGACY_CPP_RESERVED or name in BUILTIN_ACCESSOR_NAMES:
            base = f"_{name}_"
        else:
            base = f"pf_safe_{name}"
        occupied = getattr(self, "_safe_name_occupied", set())
        candidate = base
        suffix = 2
        while (candidate in occupied or candidate in CPP_RESERVED
               or candidate in BUILTIN_ACCESSOR_NAMES
               or is_emitter_temporary(candidate)):
            candidate = f"{base}_{suffix}"
            suffix += 1
        self._safe_name_map[name] = candidate
        occupied.add(candidate)
        return candidate

    def _safe_name(self, name: str) -> str:
        """Rename Pine identifiers that collide with emitted C++ names."""
        mapping = getattr(self, "_safe_name_map", None)
        if mapping is not None and name in mapping:
            return mapping[name]
        if mapping is not None and name not in self._safe_name_bound:
            return name
        if (name in CPP_RESERVED or name in BUILTIN_ACCESSOR_NAMES
                or is_emitter_temporary(name)):
            if mapping is None:
                return (f"_{name}_" if name in LEGACY_CPP_RESERVED
                        or name in BUILTIN_ACCESSOR_NAMES
                        else f"pf_safe_{name}")
            return self._allocate_safe_name(name)
        return name

    def _func_safe_name(self, name: str) -> str:
        """Allocate function names that collide with class data members."""
        safe = getattr(self, "_local_function_names", {}).get(
            name, self._safe_name(name),
        )
        if safe in self._all_member_names:
            return self._generated_class_name(
                ("function", name), f"_fn_{safe}"
            )
        return safe

    def _resolve_callee(self, callee) -> tuple[str | None, str | None]:
        """Extract ``(func_name, namespace)`` from a callee expression.

        - ``foo()``                        -> ``("foo", None)``
        - ``ns.foo()``                     -> ``("foo", "ns")``
        - ``strategy.risk.max_orders(...)`` -> ``("max_orders", "strategy")``
          (only the outermost root namespace is reported; nested chains
           collapse to the leftmost identifier — historical behavior).
        - anything else                    -> ``(None, None)``"""
        if isinstance(callee, Identifier):
            return callee.name, None
        if isinstance(callee, MemberAccess) and isinstance(callee.object, Identifier):
            return callee.member, callee.object.name
        if isinstance(callee, MemberAccess) and isinstance(callee.object, MemberAccess):
            if isinstance(callee.object.object, Identifier):
                return callee.member, callee.object.object.name
        return None, None

    def _get_target_name(self, target) -> str | None:
        """Return the bare name of an assignment target, or ``None`` for non-trivial LHS."""
        if isinstance(target, Identifier):
            return target.name
        return None

    def _walk_ast(self, node):
        """Yield every node in the subtree rooted at ``node`` (including ``node``).

        Every node that ``iter_ast_nodes`` finds is among them. Order is
        depth-first; the visit order itself is not part of the public
        contract — only the set of yielded nodes."""
        # Resume only the immediate parent. Recursive yield from passes a
        # deep arm through every ancestor for each value it yields.
        stack = [iter((node,))]
        while stack:
            for child in stack[-1]:
                if child is not None:
                    yield child
                    stack.append(self._walk_children(child))
                    break
            else:
                stack.pop()

    @staticmethod
    def _walk_children(node):
        """The direct children in the emitter's historical order, those of a
        loop's header ahead of its body."""
        for attr in ("iterable", "start", "end", "step"):
            child = getattr(node, attr, None)
            if child is not None:
                yield child
        for attr in ("body", "else_body", "elements"):
            children = getattr(node, attr, None)
            if isinstance(children, list):
                yield from children
        if hasattr(node, "cases") and isinstance(node.cases, list):
            for expr, stmts in node.cases:
                if expr is not None:
                    yield expr
                yield from stmts
        if hasattr(node, "default_body") and isinstance(node.default_body, list):
            yield from node.default_body
        for attr in ("value", "target", "condition", "true_val", "false_val",
                     "left", "right", "object", "operand", "callee", "index",
                     "expr"):
            child = getattr(node, attr, None)
            if child is not None:
                yield child
        args = getattr(node, "args", None)
        if isinstance(args, list):
            yield from args
        for attr in ("kwargs", "member_values"):
            children = getattr(node, attr, None)
            if isinstance(children, dict):
                yield from children.values()
        fields = getattr(node, "fields", None)
        if isinstance(fields, list):
            for f in fields:
                if hasattr(f, "default") and f.default is not None:
                    yield f.default

    def _collect_binding_names(self, stmts) -> set[str]:
        """Return every name bound by a statement in ``stmts`` (recursively):
        ``var``/plain declarations, assignment targets, tuple-assign names, and
        ``for`` loop variables. Used to keep generated names clear of
        authored names, including locals emitted inline."""
        names: set[str] = set()
        for stmt in stmts or []:
            for n in self._walk_ast(stmt):
                if isinstance(n, VarDecl) and n.name:
                    names.add(n.name)
                elif isinstance(n, TupleAssign):
                    names.update(x for x in n.names if x)
                elif isinstance(n, Assignment) and isinstance(n.target, Identifier):
                    names.add(n.target.name)
                elif isinstance(n, ForStmt) and n.var:
                    names.add(n.var)
                elif isinstance(n, ForInStmt):
                    if n.var:
                        names.add(n.var)
                    if n.vars:
                        names.update(x for x in n.vars if x)
        return names
