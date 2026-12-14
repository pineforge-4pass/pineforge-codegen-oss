"""Exact numeric emission fragments for preservation assertions."""

import re


INT64_STORE_BRANCHES = (
    "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
    "return (_pf_v >= -9223372036854775808.0 && _pf_v < 9223372036854775808.0) "
    "? (int64_t)_pf_v : na<int64_t>(); "
    "else return is_na(_pf_v) ? na<int64_t>() : (int64_t)_pf_v; }()"
)


def int64_store(value: str) -> str:
    """The na-preserving store of ``value`` into an ``int64_t`` slot, spelled out.

    A floating value is range-checked against the 64-bit range (a NaN or an
    out-of-range value reads the integer na); an integral value keeps its na
    through the width change. This is the contract's text, written here by hand;
    it is never produced by a call of the code under test.
    """
    return f"[&](){{ auto _pf_v = ({value}); " + INT64_STORE_BRANCHES


def integer_to_double(value: str) -> str:
    return (
        f"[&](){{ auto _pf_w = ({value}); "
        "if constexpr (std::is_floating_point_v<decltype(_pf_w)> "
        "|| std::is_same_v<decltype(_pf_w), bool>) return (double)_pf_w; "
        "else return is_na(_pf_w) ? na<double>() : (double)_pf_w; }()"
    )


def integer_arithmetic(left: str, op: str, right: str, operation: str | None = None) -> str:
    """Pin original operand guards and the family used before the calculation."""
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


def integer_store(value: str, cpp_type: str = "int") -> str:
    if cpp_type != "int":
        return (
            f"[&](){{ auto _pf_v = ({value}); return is_na(_pf_v) "
            f"? na<{cpp_type}>() : ({cpp_type})_pf_v; }}()"
        )
    return (
        f"[&](){{ auto _pf_v = ({value}); "
        "if constexpr (std::is_floating_point_v<decltype(_pf_v)>) "
        "return (_pf_v >= -2147483648.0 && _pf_v < 2147483648.0) "
        "? (int)_pf_v : na<int>(); "
        "else return is_na(_pf_v) ? na<int>() : (int)_pf_v; }()"
    )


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


def with_inclusive_float_loop(reference: str) -> str:
    """Update the single explicit float loop in a #317 reference."""
    loops = re.findall(r"(?m)^( *)for \(double (\w+) = _for_start_(\d+); ", reference)
    assert len(loops) == 1, f"NOT COMPARED: expected one float loop, found {len(loops)}"
    pad, counter, ident = loops[0]
    start, end, step, down = (
        f"_for_{slot}_{ident}" for slot in ("start", "end", "step", "down")
    )
    stop = """pine_runtime_error("'step' in loop must be greater than zero");"""
    old_steps = (
        f"{pad}if (!is_na({step}) && {step} <= 0) {stop}\n"
        f"{pad}if (!is_na({step}) && {step} < 0) {step} = -{step};\n"
        f"{pad}if ({step} == 0) {step} = 1;\n"
    )
    old_end = (
        f"!is_na({start}) && !is_na({end}) && !is_na({step}) && "
        f"({down} ? (({end} - {counter}) < ::kTvFloatStepEnd)"
        f" : (({counter} - {end}) < ::kTvFloatStepEnd))"
    )
    # Derived from recorded rule: a float for loop visits while the counter is within
    # 1e-10 of its end (inclusive); the old text had no TradingView reading.
    inclusive_end = (
        f"!std::isnan({counter} - {end}) && "
        f"({down} ? ::_pf_float_ge({counter}, {end}) : ::_pf_float_le({counter}, {end}))"
    )
    for old, new in (
        ("static constexpr double kTvFloatStepEnd = 1e-10;\n\n", ""),
        (old_steps, f"{pad}if ({step} <= 0) {stop}\n"),
        (old_end, inclusive_end),
    ):
        count = reference.count(old)
        assert count == 1, f"NOT COMPARED: expected one {old!r} in reference, found {count}"
        reference = reference.replace(old, new, 1)
    return reference


def prior_array_index_checks(cpp: str, *, require_all: bool = False) -> str:
    """Compare literal index sites to historical C++ outside the exact changed checks."""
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
        current_error = (
            f"if(std::isinf({raw}_value)) {stop}"
            f"\"Division by zero encountered in the '{name}' parameter of the 'array.{method}' function.\"); "
        )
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
    if require_all:
        # A typed return before a stop hides that check from the site pattern.
        assert sites, "NOT COMPARED: no array index check found"
        left = re.findall(r"return std::isnan\(__pf_raw_\w+_value\); ", cpp)
        assert not left, f"NOT COMPARED: {len(left)} array index checks were not replaced"
    return cpp
