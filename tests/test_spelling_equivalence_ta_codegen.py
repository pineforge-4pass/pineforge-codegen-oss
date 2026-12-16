"""Equivalent Pine spellings must select the same TA storage and clocks."""

import re

import pytest

from pineforge_codegen import transpile


HEADER = '//@version=6\nstrategy("TA spelling equivalence")\n'


def _member_type(cpp):
    kernels = re.findall(r"^    (\w[\w:<>, ]*) _ta_\w+;$", cpp, re.M)
    assert len(kernels) == 1, kernels
    return kernels[0]


def _kernel(body):
    return _member_type(transpile(HEADER + body))


def _precalc(body):
    cpp = transpile(HEADER + body)
    assert re.search(r"_ta_sma_\d+\.compute\(", cpp)
    return re.findall(r"^\s*_precalc_\w+\[i\] = (.*);$", cpp, re.M)


def test_precalc_bar_source_alias():
    def source(name):
        cpp = transpile(HEADER + f"src = close\nhit = open > ta.sma({name}, 3)\n")
        replay = cpp.split("void precalculate(", 1)[-1]
        step = re.search(r"_precalc_\w+\[i\] = _ta_sma_\d+\.compute\((.*)\);", replay)
        assert step
        if step[1] == "src":
            assignment = re.search(r"^ +src = (.*);$", replay[:step.start()], re.M)
            assert assignment
            return assignment[1]
        return step[1]

    assert source("close") == source("src") == "bars[i].close"


def test_precalc_input_prefix_is_not_a_binding():
    def steps(owner):
        return _precalc(
            "type Tick\n    float price\n"
            f"{owner} = Tick.new(close)\n"
            f"hit = open > ta.sma({owner}.price, 3)\n"
        )

    assert steps("tick") == steps("inputTick") == []


def test_precalc_keyword_dependency():
    def steps(argument):
        return _precalc(
            "text = str.tostring(strategy.position_size)\n"
            f"hit = open > ta.sma(str.tonumber({argument}), 3)\n"
        )

    assert steps("text") == steps("string = text") == []


@pytest.mark.parametrize(("function", "source", "executed"), [
    # Both spellings are one call (the one-argument form is high- / low-sourced); differs from earlier main.
    ("highest", "high", "_PFExecutedExtreme<true>"),
    # Both spellings are one call (the one-argument form is high- / low-sourced); differs from earlier main.
    ("lowest", "low", "_PFExecutedExtreme<false>"),
])
def test_conditional_extreme_default_source(function, source, executed):
    def window(args):
        cpp = transpile(
            HEADER + "float result = na\n"
            "if close > open\n"
            f"    result := ta.{function}({args})\n"
        )
        # Both spellings are one call (the one-argument form is high- / low-sourced); differs from earlier main.
        assert re.search(
            rf"_ta_{function}_\d+\.compute\(bar_index_, current_bar_\.{source}\b", cpp
        )
        return _member_type(cpp)

    # Both spellings are one call (the one-argument form is high- / low-sourced); differs from earlier main.
    assert (window(f"{source}, 3") == window(f"length = 3, source = {source}")
            == window("3") == window("length = 3") == executed)


@pytest.mark.parametrize(("function", "source"), [("highest", "high"), ("lowest", "low")])
def test_extreme_default_source_with_finite_length(function, source):
    def windows(args):
        cpp = transpile(HEADER + "n = close > open ? 2 : 5\n"
                        f"result = ta.{function}({args})\n")
        return re.findall(rf"^    (\w[\w:<>, ]*) _ta_{function}_\d+;$", cpp, re.M)

    expected = [f"pineforge::source::PineFixed{function.capitalize()}"] * 2
    assert (windows(f"{source}, n") == windows(f"length = n, source = {source}")
            == windows("n") == windows("length = n") == expected)


def test_lazy_constructor_wrapper_keyword_history():
    def writes(argument):
        cpp = transpile(
            HEADER + "type Cell\n    int v\n"
            "mk(int k) => Cell.new(v = k)\n"
            f"result = bar_index > 0 ? (mk({argument})[1]).v : -1\n"
        )
        return re.findall(r"^ +if \(history_advances_new_bar\(\)\) _hist_call_\d+\.push\((.*)\);$",
                          cpp, re.M)

    positional = writes("bar_index")
    assert len(positional) == 1
    assert writes("k = bar_index") == positional


def test_input_choice_bare_math_member_is_a_series_read():
    def kernel(period):
        return _kernel(
            'mode = input.string("fast", "Mode")\n'
            f"{period} = bar_index % 3 + 2\n"
            f'result = ta.sma(close, mode == "fast" ? {period} : {period} + 1)\n'
        )

    assert kernel("windowLength") == kernel("abs") == "_PFSeriesSma"


def test_vwap_bands_bound_multiplier_in_helper():
    header = HEADER + "n = bar_index % 3 + 2\n"
    direct = transpile(header + "[mid, upper, lower] = ta.vwap(close, stdev_mult = n)\n"
                       "result = upper\n")
    helper = transpile(header + "band(int mult) =>\n"
                       "    [mid, upper, lower] = ta.vwap(close, stdev_mult = mult)\n"
                       "    upper\nresult = band(n)\n")
    assert _member_type(direct) == _member_type(helper) == "pineforge::source::SeriesVwapBands"
    assert "pineforge::source::ta_number(n)" in direct
    assert "pineforge::source::ta_number(mult)" in helper


def _method_loop(indicator, loop_method, loop_body="self.price"):
    return (
        "type Sample\n    float price\n"
        "type Quote\n    float price\n"
        "n = bar_index % 3 + 2\n"
        f"method smooth(Sample self) => {indicator}\n"
        f"method {loop_method}(Quote self) => {loop_body}\n"
        "sample = Sample.new(close)\n"
        "quote = Quote.new(open)\n"
        "result = sample.smooth()\n"
        "for i = 1 to 3\n"
        f"    result += quote.{loop_method}()\n"
    )


def test_loop_series_length_follows_resolved_method():
    indicator = "ta.wma(self.price, n)"
    direct = _kernel(_method_loop(indicator, "readPrice"))
    shared = _kernel(_method_loop(indicator, "smooth"))
    assert direct == shared == "pineforge::source::SeriesWma"


def test_loop_sma_marker_follows_resolved_method():
    def markers(method):
        sma = "ta.sma(self.price, 3)"
        cpp = transpile(HEADER + _method_loop(sma, method, sma))
        assert len(set(re.findall(r"(_ta_sma_\w+)\.compute\(", cpp))) == 2
        return re.findall(r"^ +int (_pf_ta_bar\w+) = -1;$", cpp, re.M)

    direct = markers("readPrice")
    assert len(direct) == 1
    assert markers("smooth") == direct


def test_lazy_helper_extreme_family():
    def window(expression):
        return _kernel(f"minimum() => {expression}\nhit = close > open and minimum() < open\n")

    maximum = window("-ta.highest(-close, 3)")
    minimum = window("ta.lowest(close, 3)")
    assert maximum == "_PFExecutedExtreme<true>"
    assert minimum == maximum.replace("<true>", "<false>")


def test_rollback_excludes_only_generated_precalc_members():
    def restored(name):
        cpp = transpile(
            HEADER + f"var float {name} = 0.0\n{name} += close\n"
            f"hit = {name} > ta.sma(close, 3)\n"
        )
        members = re.findall(r"this->(\w+) = _pf_script_state_checkpoint_->_pf_value_\d+;", cpp)
        assert not any(member.startswith("_precalc__ta_") for member in members)
        return [member if member != name else "total" for member in members]

    normal = restored("total")
    assert "total" in normal
    assert restored("_precalc_") == normal
