"""Project known lowering changes when comparing generated and historical C++."""

from __future__ import annotations

import re


_DIFFERENCE = "static_cast<double>(_pna_l) - static_cast<double>(_pna_r)"
_TIE = " || (std::is_same_v<decltype(_pna_l), decltype(_pna_r)> && _pna_l == _pna_r)"
# What today's comparison of two floats asks of their difference, and that of two whole numbers.
_FLOAT_TESTS = {
    f"{_DIFFERENCE} < -1e-10": "<",
    f"{_DIFFERENCE} > 1e-10": ">",
    f"({_DIFFERENCE} <= 1e-10)": "<=",
    f"({_DIFFERENCE} <= 1e-10{_TIE})": "<=",
    f"({_DIFFERENCE} >= -1e-10)": ">=",
    f"({_DIFFERENCE} >= -1e-10{_TIE})": ">=",
    f"std::fabs({_DIFFERENCE}) <= 1e-10": "==",
    f"std::fabs({_DIFFERENCE}) > 1e-10 && (std::isfinite({_DIFFERENCE}) || "
    "(std::isfinite(static_cast<double>(_pna_l)) && "
    "std::isfinite(static_cast<double>(_pna_r))))": "!=",
}
_WHOLE_TESTS = [f"(_pna_l {op} _pna_r)" for op in ("==", "!=", "<", ">", "<=", ">=")]
_COMPARISON = re.compile(
    r"return (?P<asked>(?:!(?:is_na\(_pna_[lr]\)|\(std::is_integral_v<decltype\((?P<side>_pna_[lr])\)>"
    r" && is_na\((?P=side)\)\)) && ){0,2})"
    rf"(?P<test>{'|'.join(map(re.escape, (*_FLOAT_TESTS, *_WHOLE_TESTS)))}); \}}\(\)\)")
_NAN_ONLY = (
    "const auto is_na = [](const auto& _pf_v) { "
    "if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) "
    "return std::isnan(_pf_v); else return pineforge::is_na(_pf_v); }; "
)


def with_long_comparisons(cpp: str) -> str:
    """Put back the comparison that asked each question by itself.

    Today a comparison of two floats looks at their difference, and a number
    that is written out isn't asked whether it is missing. No value changed:
    ``test_float_comparison_forms.py`` holds the two forms against each other. An
    earlier text stays as it is.
    """
    def longer(comparison: re.Match) -> str:
        asked, test = comparison["asked"], comparison["test"]
        there = "return !is_na(_pna_l) && !is_na(_pna_r) && "
        op = _FLOAT_TESTS.get(test)
        if op is None:
            return f"{_NAN_ONLY if 'is_integral_v' in asked else ''}{there}{test}; }}())"
        sides = ("double _pfc_l = static_cast<double>(_pna_l); "
                 "double _pfc_r = static_cast<double>(_pna_r); ")
        finite = "std::isfinite(_pfc_l) && std::isfinite(_pfc_r)"
        band = "std::fabs(_pfc_l - _pfc_r) <= 1e-10"
        if op in ("==", "!="):
            equal = f"if (!({finite})) return false; bool _pfc_eq = {band}; "
            result = "_pfc_eq" if op == "==" else "!_pfc_eq"
        else:
            equal = (f"bool _pfc_eq = (_pfc_l == _pfc_r) || ({finite} && {band}); "
                     f"{'' if '!is_na' in asked else _NAN_ONLY}")
            result = (f"(_pfc_l {op[0]} _pfc_r) || _pfc_eq" if op[1:]
                      else f"(_pfc_l {op} _pfc_r) && !_pfc_eq")
        return f"{sides}{equal}{there}({result}); }}())"

    return _COMPARISON.sub(longer, cpp)


# The index of ``array.get`` or ``array.set`` that is taken before the check, and the check.
_TAKEN_AT_ONCE = re.compile(
    r"int64_t __pf_array_index; bool __pf_array_holds_index; "
    r"if constexpr\(std::is_floating_point_v<std::decay_t<decltype\(__pf_raw_index_value\)>>\) "
    r"__pf_array_holds_index=__pf_raw_index_value>=0"
    r"&&__pf_raw_index_value<\(double\)\(int64_t\)__pf_array\.size\(\); "
    r"else __pf_array_holds_index="
    r"\(uint64_t\)\(int64_t\)__pf_raw_index_value<\(uint64_t\)__pf_array\.size\(\); "
    r"if\(__pf_array_holds_index\) __pf_array_index=\(int64_t\)__pf_raw_index_value; else \{ "
    r"(.*?)(__pf_array_index=.*?std::to_string\(__pf_array_size\)\+\"\.\"\); )\} ")


def with_every_index_checked(cpp: str) -> str:
    """Put back the check that each index of an array went through.

    Today ``array.get`` and ``array.set`` take an index that lies in the array
    before it. The place is the same (``test_array_checked_access.py``). An index
    that can be missing or infinite stays as it is: it had another form before.
    Both calls are put in line today, which an earlier text doesn't ask for.
    """
    return _TAKEN_AT_ONCE.sub(
        r"\1int64_t \2", cpp.replace(" __attribute__((always_inline)) ", ""))


def with_long_forms(cpp: str) -> str:
    """Today's C++ with the comparisons and the checks of an index as they were before their short
    forms."""
    return with_every_index_checked(with_long_comparisons(cpp))


def without_nonfinite_float_forms(cpp: str) -> str:
    """Project #607's float ==/!= and float na() back to their historical C++."""
    cpp = with_long_forms(cpp)
    finite = "std::isfinite(_pfc_l) && std::isfinite(_pfc_r)"
    band = "std::fabs(_pfc_l - _pfc_r) <= 1e-10"
    old = f"bool _pfc_eq = (_pfc_l == _pfc_r) || ({finite} && {band}); "
    new = f"if (!({finite})) return false; bool _pfc_eq = {band}; "
    for result in ("(_pfc_eq)", "(!_pfc_eq)"):
        tail = f"return !is_na(_pna_l) && !is_na(_pna_r) && {result}; }}())"
        cpp = cpp.replace(new + tail, old + tail)
    return cpp.replace(
        "([](const auto& _pf_v) { "
        "if constexpr (std::is_floating_point_v<std::decay_t<decltype(_pf_v)>>) "
        "return !std::isfinite(_pf_v); else return is_na(_pf_v); })(",
        "is_na(",
    )


def without_ordered_na_predicate(cpp: str) -> str:
    """Remove the ordered NaN predicate when comparing with older C++."""
    return with_long_forms(cpp).replace(_NAN_ONLY, "")


_CHECKED_HEADER = "#include <pineforge/source/pine_ta_length.hpp>\n"
_FAILURE_HEADERS = "#include <pineforge/run_failure.hpp>\n#include <exception>\n"
_MATH_HEADER = "#include <pineforge/math.hpp>\n"
_EMA_TYPE = re.compile(r"\bta::EMA\b")
# The class alone: ``ta::SupertrendResult`` keeps its name.
_SUPERTREND_TYPE = re.compile(r"\bta::Supertrend\b")
_SUPERTREND_GUARD = (
    "#ifndef PINEFORGE_HAS_PINE_FIXED_SUPERTREND\n"
    '#error "ta.supertrend requires the paired pineforge-engine fixed-argument'
    ' adapter (PINEFORGE_HAS_PINE_FIXED_SUPERTREND)"\n'
    "#endif\n"
)

_OLD_KC_FORWARD = (
    " { bool _pf_prior = ta::ema_na_warmup_flag(); ta::ema_na_warmup_flag() = true;"
    " auto _pf_out = impl_.{method}(src, high, low, close);"
    " ta::ema_na_warmup_flag() = _pf_prior; return _pf_out; }\n"
)
_KC_METHODS = ("compute", "recompute")


def _kc_signature(method: str) -> str:
    return f"    ta::KCResult {method}(double src, double high, double low, double close)"


def _old_kc_class(constructor: str) -> str:
    return (
        "class _PFKC {\n"
        "    ta::KC impl_;\n"
        "public:\n"
        f"    _PFKC(int length, double mult, {constructor}\n"
        + "".join(
            _kc_signature(method) + _OLD_KC_FORWARD.replace("{method}", method)
            for method in _KC_METHODS
        )
        + "};\n"
    )


_OLD_KC = (
    "#ifdef PF_KC_HAS_USE_TRUE_RANGE\n"
    + _old_kc_class("bool use_true_range = true) : impl_(length, mult, use_true_range) {}")
    + "#else\n"
    + _old_kc_class("bool = true) : impl_(length, mult) {}")
    + "#endif\n"
)
_CHECKED_KC = (
    "class _PFKC {\n"
    "    pineforge::source::PineKc impl_;\n"
    "public:\n"
    "    _PFKC(int length, double mult, bool use_true_range = true)"
    " : impl_(length, mult, use_true_range) {}\n"
    "    void observe_owned_storage(pineforge::OwnedStorage& out) const noexcept"
    " { impl_.observe_owned_storage(out); }\n"
    + "".join(
        _kc_signature(method) + " {\n"
        "        struct _pf_seed_scope {\n"
        "            bool _pf_prior = ta::ema_na_warmup_flag();\n"
        "            _pf_seed_scope() { ta::ema_na_warmup_flag() = true; }\n"
        "            ~_pf_seed_scope() { ta::ema_na_warmup_flag() = _pf_prior; }\n"
        "        } _pf_seed;\n"
        f"        return impl_.{method}(src, high, low, close);\n"
        "    }\n"
        for method in _KC_METHODS
    )
    + "};\n"
)

_PRECALCULATE = "    void precalculate(const Bar* bars, int n) {\n"
_REPLAY = "        for (int i = 0; i < n; ++i) {\n"
_PUBLISH = "        _use_precalc = true;\n"
_CACHE_RESIZE = re.compile(r"^        (_precalc_\w+)\.resize\(n\);$", re.M)
_INVALID_LENGTH_HANDLER = (
    "            _use_precalc = true;\n"
    "        } catch (const std::exception& _pf_precalc_error) {\n"
    "            const auto* _pf_precalc_failure =\n"
    "                dynamic_cast<const pineforge::RunFailureInfo*>(&_pf_precalc_error);\n"
    "            if (!_pf_precalc_failure ||\n"
    "                _pf_precalc_failure->run_failure_code() !=\n"
    "                    pineforge::RunFailureCode::pine_invalid_argument) throw;\n"
    "            // The real bar path checks the length at the original call.\n"
)


def without_unread_ta_caches(cpp: str) -> str:
    """Remove only the old replay of indicators stepped directly on the bar.

    Work from the reference alone. Keep expression reads, requested copies
    and every line of the live callback in the byte comparison.
    """
    if _PRECALCULATE not in cpp:
        return cpp
    before, start, tail = cpp.partition(_PRECALCULATE)
    replay, end, after = tail.partition("\n    }\n\n")
    assert end, "NOT COMPARED: expected a complete replay, got no closing brace"
    caches = _CACHE_RESIZE.findall(replay)
    assert caches, "NOT COMPARED: expected replay vectors, got none"
    for cache in caches:
        member = cache.removeprefix("_precalc_")
        if f"{cache}[" in before or f" ? {member}.compute(" not in before:
            continue
        # These are the vector declaration and the cold reset emitted for it.
        before, declarations = re.subn(
            rf"^    std::vector<[^;\n]+> {cache};\n", "", before, flags=re.M
        )
        reset = f"        this->{cache} = decltype(this->{cache}){{}};\n"
        counts = declarations, before.count(reset), replay.count(f"{cache}[i] = ")
        assert counts == (1, 1, 1), f"NOT COMPARED: {cache} expected (1, 1, 1), got {counts}"
        before = before.replace(reset, "")
        # Keep other sites' writes and their surrounding loop verbatim.
        replay = re.sub(rf"^ +(?:{cache}[.\[]|{member} = ).*\n", "", replay, flags=re.M)
    if _CACHE_RESIZE.search(replay):
        return before + start + replay + end + after
    call = "        if (allow_precalculation) precalculate(bars, n);"
    assert before.count(call) == 1, f"NOT COMPARED: expected one replay call, got {before.count(call)}"
    before = before.replace(call, "        (void)bars; (void)n; (void)allow_precalculation;")
    before = before.replace(_FAILURE_HEADERS + _MATH_HEADER, _MATH_HEADER)
    # The loop used the host's input-source series even in scripts without
    # source inputs. Remove only the reads that disappear with the loop.
    for field in set(re.findall(r"\b_src_\w+_\b", replay)):
        if not re.search(rf"\b{field}\b", before):
            after = after.replace(rf'\"{field}\",', "")
    return before + after


def _with_checked_precalc(cpp: str) -> str:
    # Move publication into the successful replay. Use the historical loop
    # and cache inventory verbatim, including caches for other TA families.
    assert cpp.count(_PRECALCULATE) == 1
    start = cpp.index(_PRECALCULATE)
    end = cpp.index("\n    }\n", start) + 1
    method = cpp[start:end]
    assert method.count(_REPLAY) == 1
    assert method.endswith(_PUBLISH)
    replay_start = method.index(_REPLAY)
    replay_end = method.index("\n        }\n", replay_start) + len("\n        }\n")
    caches = _CACHE_RESIZE.findall(method[:replay_start])
    assert caches
    replay = method[replay_start:replay_end]
    guarded = "        try {\n" + "".join(
        "    " + line if line != "\n" else line for line in replay.splitlines(keepends=True)
    )
    guarded += _INVALID_LENGTH_HANDLER
    guarded += "".join(f"            {cache}.clear();\n" for cache in caches)
    guarded += "        }\n"
    return (
        cpp[:start] + method[:replay_start] + guarded
        + method[replay_end:-len(_PUBLISH)] + cpp[end:]
    )


def with_checked_ta(cpp: str, *, precalc: bool, kc: bool = False,
                    supertrend: bool = False, ema: bool | None = None) -> str:
    """Expect the checked EMA type, or the checked KC shim when kc is set.

    With ``supertrend``, the fixed-argument Supertrend adapter and the guard
    for its feature macro are expected as well. ``ema`` says whether the
    script also has an EMA object; left out, it is expected exactly when
    neither ``kc`` nor ``supertrend`` is set, as before ``supertrend``
    existed.

    Keep the reference's initializer arguments, reset getters and requested
    state. Only vectors with a reader still need a replay.
    """
    if ema is None:
        ema = not kc and not supertrend
    assert cpp.count(_MATH_HEADER) == 1
    assert _CHECKED_HEADER not in cpp
    headers = (
        _CHECKED_HEADER
        + (_SUPERTREND_GUARD if supertrend else "")
        + (_FAILURE_HEADERS if precalc else "")
    )
    cpp = cpp.replace(_MATH_HEADER, headers + _MATH_HEADER, 1)
    if kc:
        assert cpp.count(_OLD_KC) == 1
        cpp = cpp.replace(_OLD_KC, _CHECKED_KC, 1)
    if supertrend:
        cpp, changed = _SUPERTREND_TYPE.subn(
            "pineforge::source::PineFixedSupertrend", cpp
        )
        assert changed
    if ema:
        cpp, changed = _EMA_TYPE.subn("pineforge::source::PineEma", cpp)
        assert changed
    return without_unread_ta_caches(_with_checked_precalc(cpp) if precalc else cpp)


_FLAT_RANGE_HEADER = "#include <pineforge/source/pine_ta_flat_range.hpp>\n"
_CCI_HEADER = "#include <pineforge/source/pine_ta_cci.hpp>\n"
# Kernel class: the Pine source-layer type ta.sar, ta.rci or ta.cci is built
# from, and the header that declares it.
_PINE_SOURCE_TYPES = {
    "ta::SAR": ("pineforge::source::PineSar", _CHECKED_HEADER),
    "ta::RCI": ("pineforge::source::PineRci", _CHECKED_HEADER),
    "ta::CCI": ("pineforge::source::PineCci", _CCI_HEADER),
}


def _pine_layer_guard(function: str, macro: str) -> str:
    return (
        f"#ifndef {macro}\n"
        f'#error "ta.{function} requires the paired pineforge-engine Pine-layer'
        f' adapter ({macro})"\n'
        "#endif\n"
    )


# Kernel class: the guard written behind the header of its Pine source-layer
# type, for the type's feature macro.
_PINE_SOURCE_GUARDS = {
    "ta::SAR": _pine_layer_guard("sar", "PINEFORGE_HAS_PINE_SAR"),
    "ta::RCI": _pine_layer_guard("rci", "PINEFORGE_HAS_PINE_RCI"),
    "ta::CCI": _pine_layer_guard("cci", "PINEFORGE_HAS_PINE_CCI"),
}
# Kernel class: the checked fixed-length type a call with a constant, input
# or simple length is built from. The length header declares all twelve and
# defines one feature macro beside them.
_FIXED_LENGTH_TYPES = {
    "ta::RMA": "pineforge::source::PineFixedRma",
    "ta::SMA": "pineforge::source::PineFixedSma",
    "ta::RSI": "pineforge::source::PineFixedRsi",
    "ta::ATR": "pineforge::source::PineFixedAtr",
    "ta::HMA": "pineforge::source::PineFixedHma",
    "ta::VWMA": "pineforge::source::PineFixedVwma",
    "ta::MFI": "pineforge::source::PineFixedMfi",
    "ta::Highest": "pineforge::source::PineFixedHighest",
    "ta::Lowest": "pineforge::source::PineFixedLowest",
    "ta::HighestBars": "pineforge::source::PineFixedHighestBars",
    "ta::LowestBars": "pineforge::source::PineFixedLowestBars",
    "ta::DMI": "pineforge::source::PineFixedDmi",
}
_FIXED_LENGTH_GUARD = (
    "#ifndef PINEFORGE_HAS_PINE_FIXED_LENGTH\n"
    '#error "generated code requires the paired pineforge-engine fixed-length'
    ' adapters (PINEFORGE_HAS_PINE_FIXED_LENGTH)"\n'
    "#endif\n"
)
# The same for the calls whose checked type no feature macro stands for, so
# that no guard is written. The reference built ta.alma from a class of its
# own, which it wrote in two forms.
_UNGUARDED_FIXED_LENGTH_TYPES = {
    "ta::Linreg": "pineforge::source::PineFixedLinreg",
    "ta::PercentRank": "pineforge::source::PineFixedPercentrank",
    "math::Sum": "pineforge::source::PineFixedMathSum",
    "_PFALMA": "pineforge::source::PineFixedAlma",
    "ta::StdDev": "pineforge::source::PineFixedStdev",
    "ta::Variance": "pineforge::source::PineFixedVariance",
    "ta::PercentileNearestRank": "pineforge::source::PineFixedPercentileNearest",
    "ta::PercentileLinearInterpolation":
        "pineforge::source::PineFixedPercentileLinear",
}
_OLD_ALMA = "".join(
    f"{question}\n"
    "class _PFALMA {\n"
    "    ta::ALMA impl_;\n"
    "public:\n"
    f"    _PFALMA(int length, double offset, double sigma, {constructor} {{}}\n"
    "    double compute(double src) { return impl_.compute(src); }\n"
    "    double recompute(double src) { return impl_.recompute(src); }\n"
    "};\n"
    for question, constructor in (
        ("#ifdef PF_ALMA_HAS_FLOOR",
         "bool floor = false) : impl_(length, offset, sigma, floor)"),
        ("#else", "bool = false) : impl_(length, offset, sigma)"),
    )
) + "#endif\n\n"
_FIXED_LENGTH_FUNCTIONS = (
    "rma|sma|rsi|atr|hma|vwma|mfi|highest|lowest|highestbars|lowestbars|dmi|"
    "linreg|percentrank|sum|alma|stdev|variance|"
    "percentile_nearest_rank|percentile_linear_interpolation"
)
# A member of one of these calls, whatever its type: the length header is
# written for a script that has such a call, a call with a per-bar length
# included. The guard is not: it is written for a script that declares one of
# the twelve types, which is where the reference spells the kernel class.
_FIXED_LENGTH_MEMBER = re.compile(rf"_ta_(?:{_FIXED_LENGTH_FUNCTIONS})_\d")
# The kernel classes of the twelve whose row stands before ta.sar's in the
# emitter's class table (``_TA_PINE_LAYER_CLASSES``), and before ta.rci's: the
# fixed-length guard is written where the first row of a type the script
# declares stands.
_FIXED_LENGTH_BEFORE_SAR = frozenset({"ta::VWMA"})
_FIXED_LENGTH_BEFORE_RCI = frozenset({"ta::VWMA", "ta::DMI", "ta::MFI"})
# The cache of a precalculated call among them: its replay is checked.
_FIXED_LENGTH_CACHE = re.compile(
    rf"^    std::vector<[^;\n]*> _precalc__ta_(?:{_FIXED_LENGTH_FUNCTIONS})_\w+;$",
    re.M,
)
# The close before the bar, which the reference hands to ta.atr and ta.tr on
# the chart: at a call and in the replay. Their classes read it themselves
# (tests/test_sparse_atr_prev_close.py).
_PREVIOUS_CLOSE_ARGUMENTS = (
    ", prev_chart_close()",
    ", (i > 0 ? bars[i - 1].close : na<double>())",
    # expectation corrected: named in the receipt's list of what a script reads -> not named,
    # because no script reads it any more.
    '\\"prev_chart_close\\",',
)


def _before_first(cpp: str, text: str, anchors: tuple[str, ...]) -> str:
    """``text`` written before the first of ``anchors`` the C++ has."""
    for anchor in anchors:
        if anchor in cpp:
            assert cpp.count(anchor) == 1
            return cpp.replace(anchor, text + anchor, 1)
    raise AssertionError("the reference C++ has no include to write a header before")


def with_pine_source_ta(cpp: str) -> str:
    """Expect the type a fixed call is built from today where the reference
    spells its kernel class: the Pine source-layer type of ta.sar, ta.rci and
    ta.cci, and the checked fixed-length type of ta.rma, ta.sma, ta.rsi,
    ta.atr, ta.hma, ta.vwma, ta.mfi, ta.highest, ta.lowest, ta.highestbars,
    ta.lowestbars and ta.dmi, and of the calls whose type has no feature macro
    (``_UNGUARDED_FIXED_LENGTH_TYPES``). With it, where the emitter writes
    them: the type's header, the guard for the feature macro of ta.sar, ta.rci
    and ta.cci and the one for the fixed-length feature macro, and, when a
    call with a checked fixed-length type is precalculated, the failure
    headers and the invalid-length handler of the replay. ta.atr and ta.tr get
    the bar alone.

    A result type (``ta::DMIResult``) keeps its spelling. Drop replay only
    for a direct declaration that never read its vector. Apply this after
    ``with_checked_ta``, which may already have
    written the length header and the handler. A script whose only call of
    these is one the emitter declares no member for is not recognised.
    """
    for argument in _PREVIOUS_CLOSE_ARGUMENTS:
        cpp = cpp.replace(argument, "")
    cpp = cpp.replace(_OLD_ALMA, "")
    for kernel, selected in _UNGUARDED_FIXED_LENGTH_TYPES.items():
        cpp = re.sub(rf"\b{re.escape(kernel)}\b", selected, cpp)
    needed = set()
    layered = set()
    for kernel, (selected, header) in _PINE_SOURCE_TYPES.items():
        cpp, changed = re.subn(rf"\b{re.escape(kernel)}\b", selected, cpp)
        if changed:
            needed.add(header)
            layered.add(kernel)
    # The kernel classes of the twelve the reference spells: a member, a reset
    # or a factory of that class is one of the checked type today, and a
    # script that declares the type carries the guard of its feature macro.
    fixed_length = set()
    for kernel, selected in _FIXED_LENGTH_TYPES.items():
        cpp, changed = re.subn(rf"\b{re.escape(kernel)}\b", selected, cpp)
        if changed:
            fixed_length.add(kernel)
    if fixed_length or _FIXED_LENGTH_MEMBER.search(cpp):
        needed.add(_CHECKED_HEADER)
    # The emitted order: the length header and its guards, the flat-range
    # header and its guard, the cci header and its guard, the failure headers
    # of a checked replay, the math header.
    tail = (_FAILURE_HEADERS + _MATH_HEADER, _MATH_HEADER)
    if _CHECKED_HEADER in needed and _CHECKED_HEADER not in cpp:
        cpp = _before_first(cpp, _CHECKED_HEADER, (_FLAT_RANGE_HEADER,) + tail)
    # The guards behind the length header stand in the order of the emitter's
    # class table, each once: the fixed ta.supertrend adapter's, then the
    # fixed-length one where the first of its twelve types the script
    # declares stands in that table (ta.vwma before ta.sar, ta.dmi and ta.mfi
    # between ta.sar and ta.rci, the other nine after ta.rci), with ta.sar's
    # and ta.rci's own.
    guards: list[str] = []
    if fixed_length & _FIXED_LENGTH_BEFORE_SAR:
        guards.append(_FIXED_LENGTH_GUARD)
    if "ta::SAR" in layered:
        guards.append(_PINE_SOURCE_GUARDS["ta::SAR"])
    if (_FIXED_LENGTH_GUARD not in guards
            and fixed_length & _FIXED_LENGTH_BEFORE_RCI):
        guards.append(_FIXED_LENGTH_GUARD)
    if "ta::RCI" in layered:
        guards.append(_PINE_SOURCE_GUARDS["ta::RCI"])
    if fixed_length and _FIXED_LENGTH_GUARD not in guards:
        guards.append(_FIXED_LENGTH_GUARD)
    guards = [guard for guard in guards if guard not in cpp]
    if guards:
        written = _CHECKED_HEADER + _SUPERTREND_GUARD
        if written not in cpp:
            written = _CHECKED_HEADER
        assert cpp.count(written) == 1
        cpp = cpp.replace(written, written + "".join(guards), 1)
    if _CCI_HEADER in needed:
        if _CCI_HEADER not in cpp:
            cpp = _before_first(cpp, _CCI_HEADER, tail)
        cci_guard = _PINE_SOURCE_GUARDS["ta::CCI"]
        if cci_guard not in cpp:
            assert cpp.count(_CCI_HEADER) == 1
            cpp = cpp.replace(_CCI_HEADER, _CCI_HEADER + cci_guard, 1)
    if _FIXED_LENGTH_CACHE.search(cpp) and "_pf_precalc_error" not in cpp:
        if _FAILURE_HEADERS + _MATH_HEADER not in cpp:
            assert cpp.count(_MATH_HEADER) == 1
            cpp = cpp.replace(_MATH_HEADER, _FAILURE_HEADERS + _MATH_HEADER, 1)
        cpp = _with_checked_precalc(cpp)
    return without_unread_ta_caches(cpp)
