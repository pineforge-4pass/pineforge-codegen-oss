"""Tests for ta.vwap(source, anchor, stdev_mult) → 3-tuple codegen.

Verifies that the dual-overload vwap dispatch routes 3-arg calls to the
VWAPBands tuple-return path and emits correct C++ field accesses, on the
chart and in a request.security.
"""
import re
import pytest
from pineforge_codegen import transpile
from pineforge_codegen.support_checker import CompileError
from tests import _series_sma_oracle as oracle
from tests._compile import compile_cpp, run_emitted_tu

PRELUDE = '//@version=6\nstrategy("T")\n'


def _transpile(src: str) -> str:
    """Transpile Pine source and return generated C++."""
    return transpile(src)


def _has_no_errors(src: str) -> bool:
    try:
        transpile(src)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Basic tuple unpack: [vw, ub, lb] = ta.vwap(close, ta.change(time, "1D"), 2)
# ---------------------------------------------------------------------------

def test_vwap_3arg_compiles():
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2.0)
if close > ub
    strategy.entry("long", strategy.long)
"""
    compile_cpp(_transpile(src), label="3-arg ta.vwap tuple unpack")


def test_vwap_3arg_uses_vwapbands_class():
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2.0)
if close > ub
    strategy.entry("long", strategy.long)
"""
    cpp = _transpile(src)
    # Verify VWAPBands is instantiated as a class member
    assert "ta::VWAPBands" in cpp, "Expected ta::VWAPBands member in generated C++"


def test_vwap_3arg_emits_vwap_field():
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2.0)
if vw > 0
    strategy.entry("long", strategy.long)
"""
    cpp = _transpile(src)
    # Should see .vwap field access in the generated code
    assert ".vwap" in cpp, "Expected .vwap field access in generated C++"


def test_vwap_3arg_emits_upper_lower_fields():
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2.0)
if close > ub or close < lb
    strategy.entry("long", strategy.long)
"""
    cpp = _transpile(src)
    assert ".upper" in cpp, "Expected .upper field access in generated C++"
    assert ".lower" in cpp, "Expected .lower field access in generated C++"


def test_vwap_3arg_stdev_mult_in_ctor():
    """stdev_mult (2.0) should appear in the VWAPBands member constructor call.

    The generated initializer list looks like: _ta_vwap_bands_1(2)
    so we search for the member name pattern followed by the stdev_mult value.
    """
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2.0)
if close > ub
    strategy.entry("long", strategy.long)
"""
    cpp = _transpile(src)
    # Explicit anchors use the TA1 anchored bands shim.
    assert re.search(r"_ta_vwap_anchored_bands_\d+\(2", cpp), \
        "Expected _ta_vwap_anchored_bands_N(2...) in initializer list"


def test_vwap_1arg_still_scalar():
    """1-arg ta.vwap(close) must still produce a scalar (no tuple)."""
    src = PRELUDE + """\
v = ta.vwap(close)
if close > v
    strategy.entry("long", strategy.long)
"""
    cpp = _transpile(src)
    assert "ta::VWAP" in cpp, "1-arg vwap should use ta::VWAP, not ta::VWAPBands"
    assert "ta::VWAPBands" not in cpp, "1-arg vwap must not create VWAPBands instance"


def test_vwap_1arg_and_3arg_coexist():
    """Both forms can appear in the same script."""
    src = PRELUDE + """\
v_scalar = ta.vwap(close)
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2.0)
if close > ub and close > v_scalar
    strategy.entry("long", strategy.long)
"""
    assert _has_no_errors(src)
    cpp = _transpile(src)
    assert "ta::VWAP" in cpp
    assert "ta::VWAPBands" in cpp


def test_vwap_3arg_with_integer_stdev_mult():
    """stdev_mult can be an integer (auto-converted to float in Pine)."""
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(close, timeframe.change("1D"), 2)
if close < lb
    strategy.entry("long", strategy.long)
"""
    assert _has_no_errors(src)


def test_vwap_3arg_kwargs():
    """3-arg form should work with keyword arguments."""
    src = PRELUDE + """\
[vw, ub, lb] = ta.vwap(source=close, anchor=timeframe.change("1D"), stdev_mult=1.5)
if close > ub
    strategy.entry("long", strategy.long)
"""
    assert _has_no_errors(src)


def test_vwap_bare_property():
    """Bare property form ta.vwap (no parens) should compile and compute from hlc3, volume, timestamp."""
    src = PRELUDE + """\
v = ta.vwap
if close > v
    strategy.entry("long", strategy.long)
"""
    assert _has_no_errors(src)
    cpp = _transpile(src)
    assert "ta::VWAP" in cpp
    # The bare property is the VWAP of hlc3 (tests/test_vwap_property_source.py).
    assert "compute(((current_bar_.high + current_bar_.low + current_bar_.close) / 3.0), current_bar_.volume, current_bar_.timestamp PF_VWAP_SESSION_ANCHOR_ARGS(syminfo_.timezone, syminfo_.session))" in cpp


# ---------------------------------------------------------------------------
# The bands in a request.security
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("call", [
    "ta.vwap(close, stdev_mult = m)",
    "ta.vwap(close, close == 10, stdev_mult = m)",
], ids=["omitted-anchor", "anchor"])
def test_each_request_of_a_function_keeps_its_own_multiplier(call):
    """The bands lie ``stdev_mult`` standard deviations on each side of the
    average. The first two bars close at 10 and 12 with a volume of 1, so
    their average is 11 and their deviation 1: the upper band lies 1 above it
    for the multiplier 1 and 3 above it for the multiplier 3. The deviation of
    the first bar alone is 0."""
    cpp = _transpile(
        PRELUDE
        + "width(float m) =>\n"
        + f"    [vw, ub, lb] = {call}\n"
        + "    ub - vw\n"
        + 'float one = request.security(syminfo.tickerid, "1", width(1.0))\n'
        + 'float three = request.security(syminfo.tickerid, "1", width(3.0))\n'
    )
    members = ("one", "three")
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(members), opt="-O0",
                       label="requested ta.vwap multipliers"),
        len(members))
    assert rows[:2] == [(0.0, 0.0), (1.0, 3.0)]


def test_a_multiplier_from_the_symbol_sets_the_bands_without_an_anchor():
    """The same two bars. The symbol of the run is a crypto one, so the upper
    band lies 3 deviations above the average."""
    cpp = _transpile(
        PRELUDE
        + '[vw, ub, lb] = ta.vwap(close, stdev_mult = syminfo.type == "crypto" ? 3.0 : 1.0)\n'
        + "width = ub - vw\n"
        + "plot(width)\n"
    )
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(("width",)), opt="-O0",
                       label="ta.vwap multiplier from the symbol"),
        1)
    assert rows[:2] == [(0.0,), (3.0,)]


def test_a_later_write_does_not_change_the_multiplier_of_an_earlier_call():
    """The same two bars. The name holds 1 at the call's line and 3 only from a
    later line on, so the upper band lies 1 deviation above the average
    (docs/reference/support-contracts.md, the row on lengths: "A call takes
    the length that its own line reads")."""
    cpp = _transpile(
        PRELUDE
        + "m = 1.0\n"
        + "[vw, ub, lb] = ta.vwap(close, stdev_mult = m)\n"
        + "m := 3.0\n"
        + "width = ub - vw\n"
        + "plot(width)\n"
    )
    rows = oracle.per_bar_rows(
        run_emitted_tu(cpp, oracle.per_bar_driver(("width",)), opt="-O0",
                       label="ta.vwap multiplier written later"),
        1)
    assert rows[:2] == [(0.0,), (1.0,)]


@pytest.mark.parametrize(
    "symbol", ["syminfo.tickerid", '"PF:B"'], ids=["chart", "other-symbol"])
def test_a_requested_band_tuple_is_cleared_as_the_type_it_is_kept_in(symbol):
    """A chart bar without a new requested value clears the request. The
    request of an anchored band call keeps the bands' own result type, so the
    cleared value is of that type too."""
    cpp = _transpile(PRELUDE + f"""\
[vw, ub, lb] = request.security({symbol}, "60", ta.vwap(close, close > open, 2.0))
if close > ub
    strategy.entry("long", strategy.long)
""")
    clear = cpp.split("void clear_security(int sec_id)", 1)[1].split("\n    }", 1)[0]
    assert "_req_sec_0 = ta::VWAPBandsResult{" in clear
    compile_cpp(cpp, label="requested ta.vwap band tuple")
