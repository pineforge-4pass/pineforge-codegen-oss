"""Where integer-width, color-keyword and nested-helper rules meet existing main rules.

Several rules share lowering paths and must compose cleanly:

- color keyword binding binds ``color.new`` / ``color.rgb`` keyword arguments, and
  fractional transparency hands a transparency that is not an integer literal to the
  engine as a double: a keyword transparency takes a positional one's
  conversion (``_whole_transparency`` reads the bound argument);
- 64-bit integer arithmetic computes a run-time integer ``+ - *`` past int32 in 64 bits, and
  constant folding folds one over constants into a 64-bit literal: operands the C++
  spells as int literals keep the fold, on the chart and in a payload, and the
  run-time product applies to the rest (``_visit_binop``, the payload's
  ``BinOp``); a reassigned top-level constant past int32 (an
  ``int64_t`` slot) is no 32-bit operand, and an input's named bound reads
  the top-level constant (both ``_int_range``);
- a requested helper's integer state has its own typed series regardless
  of the width of a same-named variable in another scope;
- a payload's copy of a wide integer keeps its chart width for both
  timestamps and arithmetic. Floating results narrow with their na preserved.

TradingView's tape of ``fixtures/cgint6_tv/cgint6_compositions`` spells each
composition on every close, nested helper calls over
helper ``var`` TA lengths and color arrays included; the probe
compiled on neither parent before integration (main: a color ``array.from`` braced into doubles;
the branch: the helper's ``c := math.min(c + 1, 5)`` recursed). Two more tapes
hold a constant ``color.new`` transparency, whose fraction is cut
(``cgint6_const_transp``; the composition tape's ``a0``), and an indicator over
``var src = input.source(...)``, which reads the variable's first value
(``cgint6_var_source``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pineforge_codegen import transpile
from tests._compile import compile_cpp
from tests._e2e import Build, skip_unless_e2e_env
from tests._legacy_cpp import without_open_sample_flags
from tests._security_tapes import replay, source, tape_exits
from tests._tape_trades import Rows, assert_same_trades
from tests.test_e2e_made_chart import assert_the_recording_follows

FIXTURES = Path(__file__).parent / "fixtures" / "cgint6_tv"
NAME = "cgint6_compositions"
FIELDS = ("ca", "cb", "cc", "a0", "a1", "w", "p", "hh", "cnt", "gv")
CONST = "cgint6_const_transp"
VAR_SOURCE = "cgint6_var_source"
HEAD = '//@version=6\nstrategy("composition probe")\n'


def _field_mismatches(tape: Rows, exits: Rows) -> dict[int, set]:
    """Per field index, the (tape, engine) pairs that differ. Up to the
    tape's last exit (the replay's feed runs past it) the engine holds
    exactly the tape's trades, each exit with as many fields."""
    assert_same_trades(tape.trades, exits.trades)
    out: dict[int, set] = {}
    for ms, signal in tape.items():
        tv_fields, pf_fields = signal.split("|"), exits[ms].split("|")
        assert len(tv_fields) == len(pf_fields), (signal, exits[ms])
        for i, (tv, pf) in enumerate(zip(tv_fields, pf_fields)):
            if tv != pf:
                out.setdefault(i, set()).add((tv, pf))
    return out


@pytest.fixture(scope="module")
def tapes() -> dict[str, Rows]:
    return {name: tape_exits(name, FIXTURES) for name in (NAME, CONST, VAR_SOURCE)}


@pytest.fixture(scope="module")
def replays(tapes, tmp_path_factory) -> dict[str, Rows]:
    engine = skip_unless_e2e_env()
    base = tmp_path_factory.mktemp("compositions")
    return replay(engine, base, {name: Build(source(name, FIXTURES)) for name in tapes})


def test_the_composition_tape_replays(tapes, replays):
    tape = tapes[NAME]
    assert len(tape) == 312
    # Every composition reads as TradingView's on every exit. Expectation corrected: a0,
    # a constant color.new transparency in a var array.from, 11 -> 10, because the
    # converter now cuts its fraction, too.
    differ = _field_mismatches(tape, replays[NAME])
    assert not differ, {FIELDS[i]: sorted(v)[:3] for i, v in differ.items()}


def test_a_constant_color_new_transparency_loses_its_fraction(tapes, replays):
    """TradingView cuts the fraction of a constant ``color.new`` transparency. An
    input, a series and a ``color.rgb`` constant go through the alpha byte.
    Expectation corrected: the constants read 11, 100 and 51 -> 10, 99 and 50,
    because the converter now cuts them, too."""
    tape = tapes[CONST]
    assert len(tape) == 336
    assert_the_recording_follows(f"cgint6_tv/{CONST}", tape)
    assert not _field_mismatches(tape, replays[CONST])


def test_a_var_source_input_keeps_its_first_bar(tapes, replays):
    """``var src = input.source(close)`` read with history emitted raw Pine
    (``input``) that did not compile until history-read ``var`` initializers ran at
    their declaration. It holds the first bar's value on the chart and on the
    requested bars, as TradingView's tape shows, and ``ta.sma(src, 5)`` on the
    chart reads it, too. Expectation corrected: the last field, NaN -> a number,
    because the call is no longer worked out before the first bar has run."""
    tape = tapes[VAR_SOURCE]
    assert len(tape) == 312
    # What the first bars gave never changes, so every close says the same.
    (text,) = set(tape.values())
    assert "NaN" not in text
    assert not _field_mismatches(tape, replays[VAR_SOURCE])


@pytest.mark.parametrize("keyword, positional, conversion", [
    # Expectation corrected: (double) -> (int), because a constant loses its fraction here.
    ("color.new(color.red, transp = 10.5)", "color.new(color.red, 10.5)", "(int)_pf_color_v"),
    ("color.new(color.red, transp = k + 0.5)", "color.new(color.red, k + 0.5)", "(double)_pf_color_v"),
    ("color.new(transp = 40, color = #336699)", "color.new(#336699, 40)", "(int)_pf_color_v"),
    ("color.rgb(10, 20, 30, transp = k + 0.5)", "color.rgb(10, 20, 30, k + 0.5)", "(double)_pf_color_v"),
    ("color.rgb(blue = 30, red = 10, green = 20, transp = 60)", "color.rgb(10, 20, 30, 60)", "(int)_pf_color_v"),
])
def test_a_keyword_transparency_takes_the_positional_conversion(keyword, positional, conversion):
    def cpp_of(call: str) -> str:
        cpp = transpile(HEAD + f"k = bar_index % 50\nx = color.t({call})\nplot(x)\n")
        line = next(l for l in cpp.splitlines() if l.strip().startswith("x = "))
        return line.strip()

    assert cpp_of(keyword) == cpp_of(positional)
    assert conversion in cpp_of(keyword)


def test_a_constant_product_keeps_its_fold_beside_a_run_time_one():
    cpp = transpile(HEAD + "const int MS = 7200000\nvar int q = 400\nq += 1\n"
                    "w = q * 3600000 + 400 * MS\nplot(w)\n")
    line = next(l.strip() for l in cpp.splitlines() if l.strip().startswith("w = "))
    # Constant folding spells the constant product; run-time 64-bit arithmetic computes the
    # script variable's product in 64 bits. q is never missing, so nothing asks
    # (docs/reference/known-codegen-quirks.md, 9).
    assert "static_cast<int64_t>(2880000000LL)" in line
    assert "(static_cast<int64_t>(q) * 3600000)" in line
    assert "(400 * 7200000)" not in line and "(q * 3600000)" not in line
    compile_cpp(cpp)


def test_a_payload_keeps_the_fold_beside_the_requested_bar_index_product():
    cpp = transpile(HEAD + "int step = 2 * 60 * 60 * 1000\n"
                    'p = request.security(syminfo.tickerid, "60", bar_index * 7200000 + 400 * step)\n'
                    "plot(p)\n")
    payload = next(l.strip() for l in cpp.splitlines() if l.strip().startswith("_req_sec_0 = "))
    assert payload == ("_req_sec_0 = ((static_cast<int64_t>(_sec0_bar_index_) * 7200000) "
                       "+ static_cast<int64_t>(2880000000LL));")
    compile_cpp(cpp)


@pytest.mark.parametrize("body", [
    # Another function's local of the helper var's spelling, a 64-bit product.
    'days = input.int(30)\nh() =>\n    var int n = 0\n    n += 1\n    n\n'
    'g() =>\n    n = days * 86400000\n    n\n'
    'x = request.security(syminfo.tickerid, "60", h())\nplot(x + g())\n',
    # The same over a constant product (constant folding handles it).
    'const int MS = 7200000\nh() =>\n    var int n = 0\n    n += 1\n    n\n'
    'g() =>\n    n = 400 * MS\n    n\n'
    'x = request.security(syminfo.tickerid, "60", h())\nplot(x + g())\n',
    # A script variable of that spelling.
    'days = input.int(30)\nn = days * 86400000\nh() =>\n    var int n = 0\n    n += 1\n    n\n'
    'x = request.security(syminfo.tickerid, "60", h())\nplot(x + n)\n',
])
def test_a_helper_var_keeps_its_state_family_beside_a_wide_product(body):
    cpp = transpile(HEAD + body)
    compile_cpp(cpp)


def test_a_helper_var_keeps_its_own_width_beside_an_epoch_local():
    # These declarations share a spelling, but only g's local holds an
    # epoch. The helper's counter retains the supported int state family.
    cpp = transpile(HEAD + 'h() =>\n    var int n = 0\n    n += 1\n    n\n'
                    'g() =>\n    n = time\n    n\n'
                    'x = request.security(syminfo.tickerid, "60", h())\nplot(x + g())\n')
    declarations = {line.strip() for line in cpp.splitlines()}
    assert "int n = na<int>();" in declarations
    assert "int64_t n = current_bar_.timestamp;" in declarations
    compile_cpp(cpp)


def test_a_nested_helper_call_keeps_a_var_length_per_call():
    cpp = transpile(HEAD + "u(_x) =>\n    var int c = 1\n    c := math.min(c + 1, 5)\n"
                    "    ta.highest(_x, c)\n"
                    'x = request.security(syminfo.tickerid, "60", u(u(close)))\nplot(x)\n')
    # Nested helper specialization gives each written call its own requested TA state,
    # and helper var-length handling reads each call's var length on the requested bars.
    # expectation corrected: the names in the whole text -> those without `..._sampled`, because
    # an indicator has a flag beside it now that says whether its last sample is replaced.
    text = without_open_sample_flags(cpp)
    evaluator = text[text.index("void _eval_security_0"):text.index("void evaluate_security")]
    members = {tok for tok in evaluator.replace("(", " ").replace(".", " ").split()
               if tok.startswith("_sec0__ta_highest_")}
    assert len(members) == 2, sorted(members)
    compile_cpp(cpp)



def test_a_reassigned_wide_constant_is_no_32_bit_operand():
    # Wide constant typing gives g's slot int64_t (its declaration is past int32): the
    # product keeps the proven-present integer emission.
    cpp = transpile(HEAD + "var int g = 3000000001\ng := g + 0\n"
                    "var int z = 3000000000\nz := g * 300001\nplot(z)\n")
    assert "z = (g * 300001);" in cpp
    compile_cpp(cpp)


def test_an_input_bound_named_by_a_constant_reads_it_everywhere():
    # maxval = MAXD keeps days * 1000000 within int32 at the top level and in
    # a function whose parameter shadows MAXD alike (inside f the bound read
    # the parameter, found no constant and widened the product).
    cpp = transpile(HEAD + "MAXD = 2000\ndays = input.int(30, minval = 1, maxval = MAXD)\n"
                    "a = days * 1000000\nf(MAXD) => days * 1000000 + MAXD\nplot(a + f(1))\n")
    assert "a = (days * 1000000);" in cpp
    # The sum is never missing, so C++ makes it the double that f returns
    # (docs/reference/known-codegen-quirks.md, 9).
    assert "double f(int MAXD)" in cpp
    assert "return ((days * 1000000) + MAXD);" in cpp
    compile_cpp(cpp)


def test_a_compound_modulo_of_a_wide_product_in_a_payload_compiles():
    # w %= q * 7200000 read in a payload: it computes through std::fmod as
    # the chart does. The rest of a division by zero is missing, so w is a
    # double (docs/reference/known-codegen-quirks.md, 9).
    cpp = transpile(HEAD + "var int q = 0\nif bar_index > 5\n    q := bar_index\n"
                    "var int w = 1\nw %= q * 7200000\n"
                    'x = request.security(syminfo.tickerid, "60", w)\nplot(x)\n')
    assert "double _sec0_w = " in cpp
    body = cpp[cpp.index("void _eval_security_0"):cpp.index("void evaluate_security")]
    product = "(static_cast<int64_t>(_sec0_q) * 7200000)"
    assert (f"_sec0_w = std::fmod((double)(_sec0_w), (double)({product}));"
            in [l.strip() for l in body.splitlines()])
    compile_cpp(cpp)


def test_a_payload_copy_takes_the_product_of_a_global_it_expands():
    # w := a over a = q * 7200000: the payload expands a into its product.
    # It has the 64 bits of the copy and is never missing
    # (docs/reference/known-codegen-quirks.md, 9).
    cpp = transpile(HEAD + "var int q = 0\nif bar_index > 5\n    q := bar_index\n"
                    "a = q * 7200000\nvar int w = 0\nw := a\n"
                    'x = request.security(syminfo.tickerid, "60", w)\nplot(x)\n')
    assert "int64_t _sec0_w = 0;" in cpp
    body = cpp[cpp.index("void _eval_security_0"):cpp.index("void evaluate_security")]
    product = "(static_cast<int64_t>(_sec0_q) * 7200000)"
    assert f"_sec0_w = {product};" in [l.strip() for l in body.splitlines()]
    compile_cpp(cpp)


def test_a_block_local_shadowing_a_wide_constant_keeps_its_product_64_bit():
    # The block's int g holds bar_index. Its product can exceed int32, so
    # z needs 64-bit storage (2160000720 at bar 720) independently of the global.
    cpp = transpile(HEAD + "var int g = 3000000001\ng := g + 0\nvar int z = 0\n"
                    "if bar_index > 1\n    int g = bar_index\n    z := g * 3000001\nplot(z)\n")
    assert "int64_t z;" in cpp
    compile_cpp(cpp)


def test_a_payload_copy_of_an_arithmetic_wide_variable_holds_64_bits():
    cpp = transpile(HEAD + "var int q = 0\nif bar_index > 5\n    q := bar_index\n"
                    "var int w = 0\nw := q * 7200000\nw := 1 - q * 7200000\n"
                    "var int t0 = 0\nt0 := time\n"
                    'x = request.security(syminfo.tickerid, "60", w + t0)\nplot(x)\n')
    # w is wide only by the 64-bit product: its copy is int64_t. The product is
    # never missing, so both stores take it as it is
    # (docs/reference/known-codegen-quirks.md, 9).
    assert "int64_t _sec0_w = 0;" in cpp
    body = cpp[cpp.index("void _eval_security_0"):cpp.index("void evaluate_security")]
    product = "(static_cast<int64_t>(_sec0_q) * 7200000)"
    stores = [l.strip() for l in body.splitlines()
              if l.strip().startswith("_sec0_w = ") and product in l]
    assert stores == [f"_sec0_w = {product};", f"_sec0_w = (1 - {product});"]
    # A timestamp needs the same width as an arithmetic result.
    assert "int64_t _sec0_t0 = 0;" in cpp
    compile_cpp(cpp)
