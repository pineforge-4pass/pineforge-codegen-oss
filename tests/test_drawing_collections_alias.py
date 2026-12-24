"""A list of drawings under a name is an array like every other one.

TradingView recordings of 2026-12-23 on a 15-minute chart: a name that takes
``line.all`` holds the list as it was at that line, a ``var`` for good, and
``lines.clear()`` empties the name's own list alone. What the lists hold is
run in test_drawing_lists_as_arrays.py. These checks read the translator's
diagnostics and emitted code; they run no program.
"""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import legacy_tickerid_cpp


KINDS = ("line", "box", "label", "linefill", "polyline", "table")
BASE = "af22f4b7d4db86ffc0d1a78e13ef15167c95552e"


def _source(body):
    return '//@version=6\nstrategy("Collection snapshots", overlay=true)\n' + body


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("use", [
    "saved.clear()",
    "array.pop(saved)",
    "array.push(saved, saved.first())",
    "saved := {kind}.all",
    "previous = saved[1]",
    "method size(array<{kind}> xs) => array.clear(xs)\nsaved.size()",
    "method indexof(array<{kind}> xs, {kind} item) => xs.size()\nn = saved.indexof(saved.first())",
    "method count(array<{kind}> xs) => xs.size()\nn = saved.count()",
    "array.insert(saved, 0, saved.first())",
    "array.concat(saved, array.new<{kind}>())",
    "other = array.copy(saved)",
    "type Holder\n    array<{kind}> items\nholder = Holder.new(saved)",
    "type Holder\n    array<{kind}> items\nholder = Holder.new()\nholder.items := saved",
])
def test_a_named_list_is_used_like_every_other_array(kind, check_support, use):
    transpile(_source(f"saved = {kind}.all\n" + use.format(kind=kind) + "\n"),
              check_support=check_support)


# A drawing has no order, an array<int> holds no drawings, and a request gives
# values, no drawings.
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("use,line,column", [
    ("array.sort(saved)", 4, 11),
    ("f(array<int> xs) => xs.size()\nn = f(saved)", 5, 7),
    ('requested = request.security(syminfo.tickerid, "60", saved)', 4, 54),
])
def test_a_named_list_is_refused_where_its_type_does_not_fit(
        kind, check_support, use, line, column):
    source = _source(f"saved = {kind}.all\n{use}\n")
    with pytest.raises(CompileError) as caught:
        transpile(source, check_support=check_support)
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PF-E2095"
    assert f"array<{kind}>" in diagnostic.message
    assert (diagnostic.location.line, diagnostic.location.col) == (line, column)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("body", [
    "grab() =>\n    snap = {kind}.all\narr = grab()\narr.clear()\n",
    "method grab(int self) =>\n    after = self + 1\n    snap = {kind}.all\n",
    "grab() =>\n    snap = {kind}.all\n    returned = snap\n",
    "arr = if bar_index == 0\n    snap = {kind}.all\n"
    "else\n    other = {kind}.all\narr.clear()\n",
    "arr = switch\n    bar_index == 0 =>\n        snap = {kind}.all\n",
    "grab() =>\n    if bar_index == 0\n        snap = {kind}.all\n",
    "arr = array.new<{kind}>()\narr := if bar_index == 0\n    snap = {kind}.all\n",
    "grab() =>\n    for i = 0 to 1\n        snap = {kind}.all\n",
])
def test_a_last_line_that_declares_a_list_gives_it(kind, check_support, body):
    transpile(_source(body.format(kind=kind)), check_support=check_support)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("body", [
    "saved = {kind}.all\ncount = saved.size()\n",
    "saved = {kind}.all\nif bar_index > 0\n    oldest = saved.get(0)\n",
    "if bar_index == 0\n    saved = {kind}.all\n",
    "switch\n    bar_index == 0 =>\n        saved = {kind}.all\n",
    "for i = 0 to 1\n    saved = {kind}.all\n",
    "measure() =>\n    saved = {kind}.all\n    saved.size()\ncount = measure()\n",
    "count = if bar_index == 0\n    saved = {kind}.all\n    saved.size()\n"
    "else\n    0\n",
    "for item in {kind}.all\n    {kind}.delete(item)\n",
    # Scripts recorded on TradingView hand the list to a function of their
    # own, walk it with a counter and search it.
    "saved = {kind}.all\nf(array<{kind}> xs) => xs.size()\nn = f(saved)\n",
    "f(xs) => array.size(xs)\nn = f(xs = {kind}.all)\n",
    "saved = {kind}.all\nfor [i, item] in saved\n    n = i\n",
    "saved = {kind}.all\nn = saved.lastindexof(saved.first())\n",
])
def test_nonpersistent_non_tail_aliases_and_iteration_remain_accepted(kind, check_support, body):
    transpile(_source(body.format(kind=kind)), check_support=check_support)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("storage", ["var", "varip"])
@pytest.mark.parametrize("hint", ["", "array<{kind}> "])
@pytest.mark.parametrize("initializer", ["{kind}.all", "original"])
def test_a_persistent_name_takes_a_list(kind, check_support, storage, hint, initializer):
    transpile(_source(
        f"original = {kind}.all\n"
        + f"{storage} {hint.format(kind=kind)}archived = {initializer.format(kind=kind)}\n"
    ), check_support=check_support)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("check_support", [True, False])
@pytest.mark.parametrize("declaration", [
    "grab(arr = {kind}.all) => 1\n",
    "method grab(int self, arr = {kind}.all) => self\n",
])
def test_a_parameter_takes_a_list_as_its_default(kind, check_support, declaration):
    transpile(_source(declaration.format(kind=kind)), check_support=check_support)


@pytest.mark.parametrize("body", [
    "observed = close + open\n",
    "h = line.new(0, 11.0, 1, 12.0)\nvalues = array.from(h)\nh.set_y1(17.0)\n",
    "observed = line.all.size()\nline.delete(line.all.first())\n",
])
def test_unrelated_and_existing_direct_read_cpp_stays_byte_identical(body, tmp_path):
    source = _source(body)
    reference = reference_codegen(BASE)
    assert reference is not None, "Restore the base commit for byte comparisons."
    path = tmp_path / "strategy.pine"
    path.write_text(source, encoding="utf-8")
    before = transpile_json(path, root=reference)
    assert before["ok"], before["diagnostics"]
    expected = before["cpp"]
    assert legacy_tickerid_cpp(transpile(source)) == expected
