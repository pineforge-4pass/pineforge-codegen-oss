"""Exact numeric emission fragments for preservation assertions."""

import re

from tests._checked_ta_cpp import with_every_index_checked


INT64_STORE_BRANCHES = (
    "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
    "return !std::isfinite(_pf_v) ? na<int64_t>() "
    ": _pf_v < -9223372036854775808.0 ? -std::numeric_limits<int64_t>::max() "
    ": _pf_v >= 9223372036854775808.0 ? std::numeric_limits<int64_t>::max() "
    ": (int64_t)_pf_v; "
    "else return is_na(_pf_v) ? na<int64_t>() : (int64_t)_pf_v; }()"
)

INT_STORE_BRANCHES = (
    "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
    "return !std::isfinite(_pf_v) ? na<int>() "
    ": _pf_v < -2147483648.0 ? -std::numeric_limits<int>::max() "
    ": _pf_v >= 2147483648.0 ? std::numeric_limits<int>::max() "
    ": (int)_pf_v; "
    "else if constexpr (sizeof(_pf_v) > sizeof(int)) "
    "return is_na(_pf_v) ? na<int>() : (int)std::clamp<int64_t>(_pf_v, "
    "-std::numeric_limits<int>::max(), std::numeric_limits<int>::max()); "
    "else return is_na(_pf_v) ? na<int>() : (int)_pf_v; }()"
)

# Both as they were while an infinity was the largest whole number there: it is missing
# now. ``prior_integer_casts`` reads the C++ of such a commit like today's.
INT64_STORE_BRANCHES_WITH_INFINITY = (
    "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
    "return _pf_v < -9223372036854775808.0 ? -std::numeric_limits<int64_t>::max() "
    ": _pf_v >= 9223372036854775808.0 ? std::numeric_limits<int64_t>::max() "
    ": !std::isnan(_pf_v) ? (int64_t)_pf_v : na<int64_t>(); "
    "else return is_na(_pf_v) ? na<int64_t>() : (int64_t)_pf_v; }()"
)

INT_STORE_BRANCHES_WITH_INFINITY = (
    "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
    "return _pf_v < -2147483648.0 ? -std::numeric_limits<int>::max() "
    ": _pf_v >= 2147483648.0 ? std::numeric_limits<int>::max() "
    ": !std::isnan(_pf_v) ? (int)_pf_v : na<int>(); "
    "else if constexpr (sizeof(_pf_v) > sizeof(int)) "
    "return is_na(_pf_v) ? na<int>() : (int)std::clamp<int64_t>(_pf_v, "
    "-std::numeric_limits<int>::max(), std::numeric_limits<int>::max()); "
    "else return is_na(_pf_v) ? na<int>() : (int)_pf_v; }()"
)

ROUND_WHOLE = (
    "([](double _pf_round_v) { return std::isinf(_pf_round_v) "
    "? na<double>() : std::round(_pf_round_v + 0.0); })"
)


def prior_integer_casts(cpp: str) -> str:
    """Restore only the exact guard fragments for historical byte comparisons."""
    cpp = cpp.replace(ROUND_WHOLE, "std::round")
    for older, branches in (
        (INT_STORE_BRANCHES_WITH_INFINITY, INT_STORE_BRANCHES),
        (INT64_STORE_BRANCHES_WITH_INFINITY, INT64_STORE_BRANCHES),
    ):
        for number in ("_pf_v", "_pf_idx_v"):
            cpp = cpp.replace(
                older.replace("_pf_v", number), branches.replace("_pf_v", number))
    cpp = cpp.replace(
        "if (_pf_v < -2147483648.0 || _pf_v >= 2147483648.0) return na<int>(); "
        + INT_STORE_BRANCHES, INT_STORE_BRANCHES,
    )
    cpp = cpp.replace(
        "_wide>=-(long double)std::numeric_limits<int64_t>::min()) ",
        "_wide>(long double)std::numeric_limits<int64_t>::max()) ",
    )
    cpp = cpp.replace(
        INT_STORE_BRANCHES.replace("_pf_v", "_pf_idx_v"),
        "return is_na(_pf_idx_v) ? na<int>() : (int)_pf_idx_v; }()",
    )
    for branches, target, limit in (
        (INT_STORE_BRANCHES, "int", 2147483648),
        (INT64_STORE_BRANCHES, "int64_t", 9223372036854775808),
    ):
        cpp = cpp.replace(
            branches,
            "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
            f"return (_pf_v >= -{limit}.0 && _pf_v < {limit}.0) "
            f"? ({target})_pf_v : na<{target}>(); "
            f"else return is_na(_pf_v) ? na<{target}>() : ({target})_pf_v; }}()",
        )
    return cpp


def int64_store(value: str) -> str:
    """The na-preserving store of ``value`` into an ``int64_t`` slot, spelled out.

    A floating value is range-checked against the 64-bit range (only a NaN, an
    infinity and the sentinel read as missing); an integral value keeps its na
    through the width change. This is the contract's text, written here by hand;
    it is never produced by a call of the code under test.
    """
    return f"[&](){{ auto _pf_v = ({value}); " + INT64_STORE_BRANCHES


def integer_to_double(value: str) -> str:
    """The read of a whole number that can be missing: a double, na for a missing one."""
    name = "_pf_w"
    while re.search(rf"\b{name}\b", value):
        name += "_"
    return (
        f"[&](){{ auto {name} = ({value}); "
        f"if constexpr (std::is_floating_point_v<decltype({name})> "
        f"|| std::is_same_v<decltype({name}), bool>) return (double){name}; "
        f"else return is_na({name}) ? na<double>() : (double){name}; }}()"
    )


def whole_part(value: str) -> str:
    """The whole part of a number that can be missing, held as a double. A finite one stops
    at 2 to the 63rd (docs/reference/known-codegen-quirks.md, 9), and a zero has no sign
    (docs/reference/support-contracts.md, "Sign of a zero")."""
    # expectation corrected: std::trunc(...) -> (std::trunc(...) + 0.0), because the whole
    # part of a number between -1 and 0 was a minus zero. TradingView's has no sign.
    return (
        "(std::trunc(([](double _pf_v) { return std::isfinite(_pf_v) "
        "? std::clamp(_pf_v, -9223372036854774784.0, 9223372036854775808.0) : _pf_v; })"
        f"({value})) + 0.0)"
    )


def integer_arithmetic(left: str, op: str, right: str, operation: str | None = None) -> str:
    """The older text of an operation that asked for a missing operand itself. An operand
    that can be missing is a double now, and the operation is plain
    (docs/reference/known-codegen-quirks.md, 9)."""
    if operation is None:
        operation = f"(_pna_l {op} _pna_r)"
        if op == "/":
            operation = "((double)(_pna_l) / (double)(_pna_r))"
        elif op == "%":
            operation = "std::fmod((double)(_pna_l), (double)(_pna_r))"
    value_type = f"decltype({operation})"
    if op in ("+", "-", "*"):
        # A finite integer result may equal the narrow input's na encoding.
        # Keep float operations floating, and widen both integer operands
        # before calculating, after checking their original missingness.
        value_type = (
            f"std::conditional_t<std::is_integral_v<{value_type}>, "
            f"int64_t, {value_type}>"
        )
        operation = operation.replace(
            "_pna_l", "static_cast<_pf_val_t>(_pna_l)",
        ).replace("_pna_r", "static_cast<_pf_val_t>(_pna_r)")
    predicate = (
        "[](auto _pf_v) { if constexpr (std::is_integral_v<decltype(_pf_v)> "
        "&& !std::is_same_v<decltype(_pf_v), bool>) return is_na(_pf_v); "
        "else return false; }"
    )
    return (
        f"([&]() {{ auto _pna_l = ({left}); auto _pna_r = ({right}); "
        f"using _pf_val_t = {value_type}; "
        f"return ({predicate}(_pna_l) || {predicate}(_pna_r)) "
        f"? na<_pf_val_t>() : {operation}; }}())"
    )


def wide_arithmetic(left: str, op: str, right: str) -> str:
    """Whole numbers that 64 bits may not hold any more, worked out in binary64.

    Recorded on TradingView: 9007199254741009 - 9007199254740992 is 16 there, and
    17 in whole numbers.
    """
    return (
        f"[&]() -> double {{ auto _pf_wide_l = ({left}); auto _pf_wide_r = ({right}); "
        "return (is_na(_pf_wide_l) || is_na(_pf_wide_r)) ? na<double>() "
        f": (static_cast<double>(_pf_wide_l) {op} static_cast<double>(_pf_wide_r)); }}()"
    )


def integer_store(value: str, cpp_type: str = "int") -> str:
    if cpp_type != "int":
        return (
            f"[&](){{ auto _pf_v = ({value}); return is_na(_pf_v) "
            f"? na<{cpp_type}>() : ({cpp_type})_pf_v; }}()"
        )
    return f"[&](){{ auto _pf_v = ({value}); " + INT_STORE_BRANCHES


def require_numeric_hunk(cpp: str, previous: str, expected: str) -> str:
    """Require the exact replacement, then retain an existing whole-file pin."""
    assert previous != expected
    count = cpp.count(expected)
    if count != 1:
        anchor = expected[:40]
        start = cpp.find(anchor)
        actual = cpp[start:start + 600] if start >= 0 else f"anchor absent: {anchor!r}"
        assert count == 1, (
            f"Expected one numeric fragment, found {count}.\n"
            f"EXPECTED: {expected}\nACTUAL: {actual}"
        )
    return cpp.replace(expected, previous, 1)


def prior_int_widths(cpp: str, *operands: str, names: tuple[str, ...] = ()) -> str:
    """Require 64 bits where they are due, then write the older 32 for a comparison.

    32 bits may not hold the value of an operation that begins with one of ``operands``,
    nor what ``names`` (regular expressions) keep. Recorded on TradingView: a whole
    number has 64 bits, 100000 * 100000 is exact.
    """
    for operand in operands:
        wide = f"(static_cast<int64_t>({operand}) "
        assert wide in cpp, f"NOT COMPARED: no 64 bits for an operation that begins with {operand}"
        cpp = cpp.replace(wide, f"({operand} ")
    for name in names:
        cpp, count = re.subn(rf"\bint64_t (?=(?:{name})\b)", "int ", cpp)
        assert count, f"NOT COMPARED: {name} does not keep 64 bits"
        # A value is stored in the width of what keeps it.
        cpp = re.sub(
            rf"(?m)^.*\b(?:{name}) = .*$",
            lambda line: line[0].replace(INT64_STORE_BRANCHES, INT_STORE_BRANCHES), cpp)
    return cpp


def prior_held_widths(cpp: str, *names: str, arrays: tuple[str, ...] = ()) -> str:
    """The same for the whole numbers a map or a matrix holds. ``names`` keep a
    number that was read from one, ``arrays`` its values or a row.

    Recorded on TradingView: 5000000000 in a map is exact.
    """
    cpp, count = re.subn(
        r"\b(PineMap<[^<>]+, |PineGenericMatrix<)int64_t>", r"\1int>", cpp)
    assert count, "NOT COMPARED: no map or matrix holds whole numbers of 64 bits"
    for name in arrays:
        cpp, count = re.subn(
            rf"\bstd::vector<int64_t> (?={name}\b)", "std::vector<int> ", cpp)
        assert count, f"NOT COMPARED: {name} does not keep numbers of 64 bits"
    return prior_int_widths(cpp, names=names)


def prior_missing_numbers(cpp: str, *names: str, returned: int = 0) -> str:
    """Require a double for each of ``names``, a whole number that can be missing, and a
    conversion where one is read, or given back by ``returned`` functions. Then write the
    older whole number for a comparison (docs/reference/known-codegen-quirks.md, 9)."""
    read, handed_on = map(re.escape, integer_to_double("\0").split("\0"))
    for name in names:
        cpp, count = re.subn(rf"\bdouble (?={name}\b)", "int ", cpp)
        assert count, f"NOT COMPARED: {name} is not held in a double"
        cpp = re.sub(rf"\b({name} = )0\.0;", r"\g<1>0;", cpp)
        cpp = re.sub(rf"(?m)\b({name} = )\({read}(.*){handed_on}\);$", r"\1\2;", cpp)
    cpp, count = re.subn(rf"(?m)^( *return )\({read}(.*){handed_on}\);$", r"\1\2;", cpp)
    assert count == returned, f"NOT COMPARED: {count} functions give back a converted number"
    return cpp


def without_missing_questions(older: str, *updated: str) -> str:
    """An older text without the question that each operation of whole numbers asked.

    A whole number that can be missing is a double now, and any other one is always
    there. So an operation is plain, and its result goes to its place as it is: nothing
    narrows a sum that is known to fit (docs/reference/known-codegen-quirks.md, 9).
    ``updated`` are variables that the script changes with ``+=``, ``-=`` or ``*=``: C++
    has the same operators for a number that is there.
    """
    # An operand holds no part of another question: the inner one goes first.
    marks = ("([&]() { auto _pna_l = (", "); auto _pna_r = (", "); using _pf_val_t = ")
    operand = rf"(?:(?!{'|'.join(map(re.escape, marks))}).)*?"
    # An operation can stand in the store of a whole number, or in that of a double.
    stores = [
        [re.escape(part) for part in store.split("\0")]
        for store in (
            prior_integer_casts(integer_store("\0")), prior_integer_casts(int64_store("\0")),
            integer_to_double("\0"),
        )
    ]
    opened = "|".join(f"({before})" for before, _ in stores)
    closed = "".join(f"(?({number}){after})" for number, (_, after) in enumerate(stores, 1))
    questions = []
    for op, plain in (
        ("+", "({} + {})"), ("-", "({} - {})"), ("*", "({} * {})"),
        ("/", "((double)({}) / (double)({}))"),
        ("%", "std::fmod((double)({}), (double)({}))"),
    ):
        first, second, last = map(re.escape, integer_arithmetic("\0", op, "\0").split("\0"))
        question = rf"{first}(?P<left>{operand}){second}(?P<right>{operand}){last}"
        if op in "+-*":
            # C++ of ``x += y`` can hold the sum in parentheses of its own.
            question = (rf"(?:(?:{opened})(?P<pair>\()?)?{question}"
                        rf"(?(pair)\)){closed}")
        questions.append((plain, re.compile(question)))
    found = True
    while found:
        found = False
        for plain, question in questions:
            older, count = question.subn(
                lambda part, plain=plain: plain.format(part["left"], part["right"]), older)
            found = found or count > 0
    for name in updated:
        older, count = re.subn(
            rf"(?m)^( *{name}) = \({name} ([-+*]) (.*)\);$", r"\1 \2= \3;", older)
        assert count, f"NOT COMPARED: {name} is not changed in one step"
    return older


def without_missing_reads(cpp: str, reads: int) -> str:
    """Require ``reads`` places where today's text makes a double of an earlier value, or of
    another number that can be missing. Then write each one as it lies in memory, as the
    older text read it (docs/reference/known-codegen-quirks.md, 9)."""
    read, handed_on = map(re.escape, f"({integer_to_double(chr(0))})".split("\0"))
    # The parentheses are the read's own, not those of a call or a cast.
    opened = r"(?<![\w>])" + re.escape("([&](){ auto _pf_w")
    pattern = re.compile(
        r"(?<![\w>])" + read.replace("_pf_w", "(_pf_w_*)") + rf"((?:(?!{opened}).)*?)"
        + handed_on.replace("_pf_w", r"\1"))
    count, found = 0, 1
    while found:  # A read can stand in another one: the inner one goes first.
        cpp, found = pattern.subn(lambda part: part[2], cpp)
        count += found
    assert count == reads, f"NOT COMPARED: {count} numbers are made doubles where they are read"
    return cpp


def prior_float_loop_header(cpp: str) -> str:
    """Require the new header of a single explicit float loop before comparing."""
    # Derived, not measured: only the step stop and the continuation guards move.
    steps = re.findall(r"(?m)^( *)double _for_step_(\d+) = ", cpp)
    assert len(steps) == 1, f"NOT COMPARED: expected one float step, found {len(steps)}"
    pad, ident = steps[0]
    start, end, step, down = (
        f"_for_{slot}_{ident}" for slot in ("start", "end", "step", "down")
    )
    stop = """pine_runtime_error("'step' in loop must be greater than zero");"""
    cpp = require_numeric_hunk(
        cpp,
        f"{pad}if (!is_na({step}) && {step} <= 0) {stop}\n"
        f"{pad}if (!is_na({step}) && {step} < 0) {step} = -{step};\n"
        f"{pad}if ({step} == 0) {step} = 1;\n",
        f"{pad}if ({step} <= 0) {stop}\n",
    )
    # The pass whose counter lies exactly 1e-10 beyond the end runs too.
    cpp, bounds = re.subn(r"<= ::kTvFloatStepEnd\b", "< ::kTvFloatStepEnd", cpp)
    assert bounds == 2, f"NOT COMPARED: expected two loop bounds, found {bounds}"
    return require_numeric_hunk(
        cpp,
        f" = {start}; !is_na({start}) && !is_na({end}) && !is_na({step}) && ({down} ? ",
        f" = {start}; ({down} ? ",
    )


def prior_array_index_checks(cpp: str, *, require_all: bool = False) -> str:
    """Compare literal index sites to historical C++ outside the exact changed checks."""
    cpp = with_every_index_checked(cpp)
    # Recorded on TradingView (2026-12-24): a range starts at an element of its array.
    cpp = cpp.replace("__pf_array_index_from>=__pf_array_size_index_from",
                      "__pf_array_index_from>__pf_array_size_index_from")
    # Derived, not measured: the bounds and address calculation keep their byte pins.
    sites = re.findall(
        r"using __pf_raw_(\w+)_type=std::decay_t<decltype\(__pf_raw_\1_value\)>; "
        r'[^{}\n]*\{[^{}\n]*\}\(\)\) \{ _PF_ARRAY_STOP\("index_out_of_bounds", "(\w+)", ',
        cpp,
    )
    for name, method in dict.fromkeys(sites):
        raw = f"__pf_raw_{name}"
        stop = f'_PF_ARRAY_STOP("index_out_of_bounds", "{method}", '
        present = (
            f"if([&](){{ if constexpr(std::is_floating_point_v<{raw}_type>) "
            f"return std::isnan({raw}_value); "
            f"else if constexpr(std::is_same_v<{raw}_type,bool>) return false; "
            f"else return is_na({raw}_value); }}()) {{ "
        )
        previous = (
            f"if constexpr(!std::is_same_v<{raw}_type,bool>) {{ "
            f"if(is_na({raw}_value)) "
        )
        # Recorded on TradingView (2026-12-22, percentrank 2026-12-23): these take an infinite index as the
        # greatest whole number.
        words = (
            f"std::string(\"In 'array.{method}()' function. Index \")+"
            f'({raw}_value>0?"2147483647":"-2147483648")+'
            '" is out of bounds, array size is "+std::to_string((int64_t)__pf_array.size())+"."); '
            if method in ("insert", "remove", "fill", "slice", "percentrank") else
            f"\"Division by zero encountered in the '{name}' parameter of the 'array.{method}' function.\"); "
        )
        current_error = f"if(std::isinf({raw}_value)) {stop}{words}"
        prior_error = (
            f"if(!std::isfinite({raw}_value)) {{ "
            f'std::string {raw}_text={raw}_value>0?"inf":"-inf"; '
            f'{stop}std::string("Index ")+{raw}_text+" is out of bounds. Array size is "+'
            "std::to_string((int64_t)__pf_array.size())); } "
        )
        for new, old in ((present + stop, previous + stop), (current_error, prior_error)):
            expected = sites.count((name, method))
            actual = cpp.count(new)
            assert actual == expected, (
                f"NOT COMPARED: array.{method} {name} expected {expected} fragments, found {actual}"
            )
            cpp = cpp.replace(new, old)
    # TradingView's words for a finite index out of bounds (fixtures/krunerr_tv); the
    # older text had its own.
    cpp = re.sub(
        r"""std::string\("In 'array\.\w+\(\)' function\. Index "\)\+std::to_string\("""
        r"""(\(double\)__pf_raw_\w+_value|__pf_raw_\w+)\)\+" is out of bounds, array size is "\+"""
        r"""std::to_string\((\(int64_t\)__pf_array\.size\(\)|__pf_array_size\w*)\)\+"\."\); """,
        lambda found: (
            'std::string("Index ")+' + (" " if found[1].startswith("(double)") else "")
            + f'std::to_string({found[1]})+" is out of bounds. Array size is "+'
            + f"std::to_string({found[2]})); "
        ),
        cpp,
    )
    if require_all:
        # A typed return before a stop hides that check from the site pattern.
        assert sites, "NOT COMPARED: no array index check found"
        left = re.findall(r"return std::isnan\(__pf_raw_\w+_value\); ", cpp)
        assert not left, f"NOT COMPARED: {len(left)} array index checks were not replaced"
    return cpp
