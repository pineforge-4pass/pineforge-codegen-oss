"""Unrelated callable C++ stays byte-identical to the reference tree."""

from __future__ import annotations

import pytest

from pineforge_codegen.ast_nodes import FuncDef
from pineforge_codegen.library_modules import parse_library_module
from tests._checked_ta_cpp import without_nonfinite_float_forms, without_ordered_na_predicate
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import (
    legacy_request_clears, legacy_tickerid_cpp, without_bar_count_question, without_loop_watchdog,
    without_udt_namespace,
)
from tests._numeric_expected import (
    integer_arithmetic, integer_store, prior_array_index_checks, require_numeric_hunk,
)
from tests._pine_libraries import Layout, library_text
from tests.test_builtin_named_locals_scope import (
    _builtin_history_source, _chart_local_source, _outer_binding_source,
)
from tests.test_function_overload_resolution import NAMED_DEFAULTS, PROBE
from tests.test_method_function_syntax_calls import SCALAR_SOURCE, TUPLE_SOURCE
from tests.test_udf_series_parameter_history import _SOURCE as _ARGUMENT_HISTORY


CPP_REFERENCE = "a156a7d2785c8729e54da7eb01c5d41ddd03df14"


@pytest.fixture(scope="module")
def reference():
    tree = reference_codegen(CPP_REFERENCE)
    assert tree is not None, "The pinned C++ reference commit must be available"
    return tree


_REQUESTED_HISTORY = '''//@version=6
strategy("requested UDF history scope")
history(float src) => src[1]
outer(float src) => history(src)
chart = outer(close)
requested = request.security(syminfo.tickerid, "60", outer(close))
requestedLower = request.security_lower_tf(
    syminfo.tickerid, "1", outer(close)
)
'''
_PASSED = "identity((current_bar_.close - current_bar_.open))"
_SUM = integer_store(integer_arithmetic("value", "+", "1"))
# What today's converter writes in another way: the older text, and today's, which stands once.
_MOVED = {
    # expectation corrected: ``passedResult`` takes the int definition and is 3 -> the float
    # one and is 2.5, because a parameter without a type keeps the type of each call's
    # argument (TradingView's tape: fixtures/silent2_tv, cgs2_untyped_params). The int
    # definition gets ``2`` alone now, so nothing in its sum can be missing.
    PROBE: (
        ("    int passedResult = 0;\n", "    double passedResult = 0.0;\n"),
        ("        this->passedResult = 0;\n", "        this->passedResult = 0.0;\n"),
        (f"passedResult = probe({integer_store(_PASSED)});",
         f"passedResult = pf_overload_probe_1({_PASSED});"),
        ("    int probe(int value) {\n"
         f"        return {_SUM};\n",
         "    int probe(int value) {\n"
         "        return (value + 1);\n"),
    ),
    # expectation corrected: an array's request keeps a bar for its past where ``is_complete``
    # holds -> where the bar is finished, because the feed can begin before the chart does.
    # Those bars are no part of an array, but they are the past of its first element.
    _REQUESTED_HISTORY: ((
        "        if (is_complete) {\n"
        "            _sec1_hist_close.push(bar.close);\n",
        "        if (pineforge::source::PineStrategyHost::current_request_delivery(1)"
        ".actual_complete) {\n"
        "            _sec1_hist_close.push(bar.close);\n",
    ),),
}

_SOURCES = [
    pytest.param(PROBE, (), id="scalar-overloads"),
    # expectation corrected: the definition that nobody calls, ``value + 100``, gives 64 bits
    # -> 32, as in the older text, because a parameter has the numbers that its calls give it,
    # and no call gives this one any.
    pytest.param(NAMED_DEFAULTS, (), id="named-default-overloads"),
    pytest.param(_ARGUMENT_HISTORY, (), id="ordinary-history-parameters"),
    pytest.param(
        TUPLE_SOURCE.format(receiver="self", call="holder.pair(value=x)"),
        (), id="tuple-method",
    ),
    pytest.param(
        SCALAR_SOURCE.format(receiver="self", call="holder.shifted(value=x)"),
        (), id="scalar-method",
    ),
    pytest.param(
        _builtin_history_source(), (), id="unshadowed-chart-history",
    ),
    pytest.param(
        _builtin_history_source(requested=True), (), id="requested-builtin-history",
    ),
    pytest.param(
        _outer_binding_source(parameter=False), (), id="requested-global-binding",
    ),
    pytest.param(
        _chart_local_source("close", string=False), (), id="builtin-named-local",
    ),
    pytest.param(
        '//@version=6\nstrategy("library function")\n'
        "import pftest/Base/1 as base\nv = base.twice(close)\n",
        ("pftest/Base/1",), id="imported-function",
    ),
    pytest.param(
        '//@version=6\nstrategy("library type")\n'
        "import pftest/Signals/1 as signals\n"
        "b = signals.Bar2.new(low, high)\nv = b.width()\n",
        ("pftest/Signals/1", "pftest/Base/1"), id="imported-method",
    ),
    pytest.param(_REQUESTED_HISTORY, (), id="requested-history-parameters"),
]


def _cpp_pair(source, paths, reference, tmp_path):
    layout = Layout(tmp_path)
    environment = layout.pin_all("callable-history", source, *paths)
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=reference, extra_env=environment)
    after = transpile_json(pine, extra_env=environment)
    assert before["ok"], before
    assert after["ok"], after
    cpp = after["cpp"]
    for older, today in _MOVED.get(source, ()):
        cpp = require_numeric_hunk(cpp, older, today)
    # expectation corrected: the count in a requested ``bar_index[1]`` is asked whether it is
    # missing -> added as it is, because it is a double, as the prices beside it are.
    older_cpp = without_bar_count_question(before["cpp"])
    return older_cpp, legacy_request_clears(legacy_tickerid_cpp(cpp), older_cpp)


@pytest.mark.parametrize("source,paths", _SOURCES)
def test_scripts_without_builtin_named_parameters_keep_complete_cpp(
    source, paths, reference, tmp_path,
):
    before, after = _cpp_pair(source, paths, reference, tmp_path)
    if source == _ARGUMENT_HISTORY:
        after = without_loop_watchdog(after)
    after = without_udt_namespace(without_ordered_na_predicate(after))
    # Derived, not measured: the default argument counter uses checked reads and writes.
    assert prior_array_index_checks(without_nonfinite_float_forms(after)) == before


def test_library_span_keeps_its_existing_private_names(reference, tmp_path):
    module = parse_library_module("pftest/Signals/1", library_text("pftest/Signals/1"))
    (span,) = module.functions["span"]
    assert isinstance(span, FuncDef)
    assert span.params == ["high", "low"]
    source = (
        '//@version=6\nstrategy("library parameter interface")\n'
        "import pftest/Signals/1 as signals\n"
        "v = signals.span(low = high, high = low)\n"
    )
    before, after = _cpp_pair(
        source, ("pftest/Signals/1", "pftest/Base/1"), reference, tmp_path,
    )
    # The inliner qualifies these parameters before the history pass sees them.
    assert "Signals_v1__span__high" in after
    assert "Signals_v1__span__low" in after
    assert without_udt_namespace(after) == before
