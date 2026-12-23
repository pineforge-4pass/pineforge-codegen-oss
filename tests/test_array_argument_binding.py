"""Array operands reach the same C++ calculation in each Pine call spelling."""

import re

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp


SOURCE = '''//@version=6
strategy("Array arguments")
values = array.from(8.0, 2.0, 5.0)
peers = array.from(3.0, 9.0, 7.0)
words = array.from("left", "right")
'''


def _call(form, receiver, method, *args):
    if form == "namespace":
        return f"array.{method}({', '.join((receiver, *args))})"
    return f"{receiver}.{method}({', '.join(args)})"


def _emit(form, receiver, method, *args, result_type="float"):
    def unit(operands):
        call = _call(form, receiver, method, *operands)
        return transpile(SOURCE + f"{result_type} observed = {call}\n")

    cpp = unit(args)
    if any(" = " in arg for arg in args):
        assert cpp == unit([arg.split(" = ")[-1] for arg in args])
    line, = (line for line in cpp.splitlines() if line.lstrip().startswith("observed = "))
    return cpp, line


@pytest.mark.parametrize("form", ("namespace", "method"))
@pytest.mark.parametrize("method", ("stdev", "variance"))
@pytest.mark.parametrize("bias", ("false", "biased = false", "true", "biased = true"))
def test_dispersion_uses_the_supplied_divisor(form, method, bias):
    cpp, line = _emit(form, "values", method, bias)
    bound = re.search(r"auto (__pf_array_arg_\d+)=\((true|false)\);", line)
    assert bound and bound[2] == bias.split()[-1], line
    assert f"auto _pf_bool_v = ({bound[1]})" in line
    assert "?(double)_pf_n:((double)_pf_n-1.0)" in line
    result = "__pf_s/__pf_d-_pf_sum/_pf_n*(_pf_sum/__pf_d)"
    if method == "stdev":
        result = f"std::sqrt({result})"
    assert f"return __pf_d>0?{result}:na<double>()" in line
    compile_cpp(cpp, label=f"{form} {method} {bias}")


@pytest.mark.parametrize("form", ("namespace", "method"))
@pytest.mark.parametrize("bias", ("false", "biased = false", "true", "biased = true"))
def test_covariance_uses_the_supplied_divisor(form, bias):
    cpp, line = _emit(form, "values", "covariance", "peers", bias)
    assert "auto&&__pf_b=(peers);" in line
    assert f"const bool _pf_bool_v=({bias.split()[-1]});" in line
    assert "_pf_bool_v?__pf_n:__pf_n-1" in line
    assert "return __pf_d>0?__pf_c/__pf_d:na<double>()" in line
    compile_cpp(cpp, label=f"{form} covariance {bias}")


@pytest.mark.parametrize("form", ("namespace", "method"))
@pytest.mark.parametrize("method,order", (("max", "greater"), ("min", "less")))
@pytest.mark.parametrize("nth", ("1", "nth = 1"))
def test_extreme_reads_the_requested_rank(form, method, order, nth):
    cpp, line = _emit(form, "values", method, nth)
    assert "_pf_idx_v=(1);" in line
    assert "std::vector _pf_out(values.begin(),values.end())" in line
    # Recorded on TradingView: the requested rank stops at the last present value.
    assert "_pf_last=std::remove_if(" in line
    assert "std::min((size_t)_pf_idx_v," in line
    assert "std::nth_element(_pf_out.begin(),_pf_read,_pf_last," in line
    assert f"std::{order}<>()" in line
    assert "return (double)*_pf_read" in line
    compile_cpp(cpp, label=f"{form} {method} {nth}")


@pytest.mark.parametrize("form", ("namespace", "method"))
@pytest.mark.parametrize("separator", ('"-"', 'separator = "-"'))
def test_join_inserts_the_supplied_separator(form, separator):
    cpp, line = _emit(form, "words", "join", separator, result_type="string")
    assert 'if(__pf_i>0)__pf_r+=std::string("-"); __pf_r+=words[__pf_i]' in line
    compile_cpp(cpp, label=f"{form} join {separator}")


@pytest.mark.parametrize("form", ("namespace", "method"))
@pytest.mark.parametrize("receiver,method,args,result_type,expected", (
    ("values", "stdev", (), "float",
     "return std::sqrt(__pf_s/_pf_n-_pf_sum/_pf_n*(_pf_sum/_pf_n));"),
    ("values", "variance", (), "float", "return __pf_s/_pf_n-_pf_sum/_pf_n*(_pf_sum/_pf_n);"),
    ("values", "covariance", ("peers",), "float", "return __pf_c/__pf_n;"),
    ("values", "max", (), "float", "std::greater<>()"),
    ("values", "min", (), "float", "std::less<>()"),
    # expectation corrected: "," -> "", because join() puts nothing between the elements
    # when it is given no separator, as on TradingView.
    ("words", "join", (), "string", 'if(__pf_i>0)__pf_r+=std::string("");'),
    ("values", "join", (), "string", 'if(__pf_i>0)__pf_r+=std::string("");'),
))
def test_omitting_the_option_keeps_the_default(form, receiver, method, args, result_type, expected):
    cpp, line = _emit(form, receiver, method, *args, result_type=result_type)
    assert expected in line
    if method in {"max", "min"}:
        assert "std::min_element(values.begin(),values.end()," in line
    compile_cpp(cpp, label=f"{form} {method} default")


@pytest.mark.parametrize("form", ("namespace", "method"))
def test_required_array_operands_bind_by_name(form):
    def body(named):
        calls = (
            ("", "push", "value", "4.0"),
            ("bool present = ", "includes", "value", "4.0"),
            ("float lastIndex = ", "lastindexof", "value", "4.0"),
            ("float linear = ", "percentile_linear_interpolation", "percentage", "25"),
            ("float nearest = ", "percentile_nearest_rank", "percentage", "25"),
            ("float matchIndex = ", "binary_search", "val", "5.0"),
            ("float leftIndex = ", "binary_search_leftmost", "val", "5.0"),
            ("float rightIndex = ", "binary_search_rightmost", "val", "5.0"),
        )
        return SOURCE + "".join(
            prefix + _call(form, "values", method, f"{name} = {arg}" if named else arg) + "\n"
            for prefix, method, name, arg in calls
        )

    cpp = transpile(body(True))
    assert cpp == transpile(body(False))
    # Recorded on TradingView: each search starts with the middle element.
    assert cpp.count("_pf_needle=(5.0);") == 3
    assert cpp.count("values[_pf_pos]") >= 3
    compile_cpp(cpp, label=f"{form} named array operands")
