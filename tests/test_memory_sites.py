"""What a program states about its lists, for a host that sizes its memory.

Every expected row is written by hand from the script. ``var`` says that a list
lives from bar to bar: a name of the script's global part does, with the word
``var`` or without it, because the class keeps it.
"""

import json
import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.run_stops import LIST_MEMORY_BEGIN, LIST_MEMORY_END


NOTHING = {
    "version": 1, "recalculates": False, "lists_in_objects": False,
    "longest_list": 0, "longest_label": 0, "longest_pattern": 0,
    "session_texts_made": False, "lists": [],
}
NUMBERS = "var a = array.new<float>()\na.push(close)\nk = bar_index % 5\n"
KEPT = "var kept = array.from(1.0, 2.0)\n"


def _list(entry=8, *, text=False, var=False, history=0):
    return {"bytes": entry, "text": text, "var": var, "history": history}


def _program(body, declaration='strategy("lists")', **options):
    return transpile(f"//@version=6\n{declaration}\n{body}", **options)


def _check(cpp, **expected):
    """The whole document; only the order of its lists says nothing."""
    receipt = cpp.split("strategy_memory_sites_receipt(", 1)[1]
    text = re.search(r'checked_settings::receipt\(("(?:[^"\\]|\\.)*"), json, capacity', receipt)[1]
    document = json.loads(json.loads(text))
    for lists in (document["lists"], expected.setdefault("lists", [])):
        lists.sort(key=lambda row: sorted(row.items()))
    assert document == {**NOTHING, **expected}


@pytest.mark.parametrize("declaration, options, recalculates", [
    ('strategy("lists")', {}, False),
    ('strategy("lists", calc_on_order_fills = true)', {}, True),
    # The support check refuses an indicator, so its program is written without it.
    ('indicator("lists")', {"check_support": False}, False),
], ids=["a strategy", "one that calculates again", "an indicator"])
def test_a_script_without_a_list_states_none(declaration, options, recalculates):
    cpp = _program("plot(close)\n", declaration, **options)
    _check(cpp, recalculates=recalculates)
    assert cpp.count(LIST_MEMORY_BEGIN) == cpp.count(LIST_MEMORY_END) == 1
    block = cpp.split(LIST_MEMORY_BEGIN)[1].split(LIST_MEMORY_END)[0]
    assert "uint32_t strategy_memory_sites_api_version(void) { return 1u; }" in block
    assert block.count("strategy_memory_sites") == cpp.count("strategy_memory_sites") == 2


LISTS = {
    "kept from bar to bar": (NUMBERS, None, [_list(var=True)]),
    "made in a function that three places call": (
        "total(float x) =>\n    a = array.new<float>(3, x)\n    a.sum()\n"
        "s = total(close) + total(open) + total(high)\n",
        3, [_list(), _list(), _list()]),
    "read one bar back": (
        NUMBERS + "s = bar_index > 20 ? array.sum(a[1]) : 0.0\n",
        None, [_list(var=True, history=2)]),
    "read ten bars back": (
        NUMBERS + "s = bar_index > 20 ? array.sum(a[10]) : 0.0\n",
        None, [_list(var=True, history=11)]),
    # Nothing names the offset, so the program keeps as many as TradingView's
    # manual allows: 5000 bars back and the current one.
    "read at an offset of the run": (
        NUMBERS + "s = bar_index > 20 ? array.sum(a[k]) : 0.0\n",
        None, [_list(var=True, history=5001)]),
    "of texts and of bools": (
        'var words = array.new<string>(2, "x")\nvar flags = array.new<bool>(4, false)\n'
        "n = words.size() + flags.size()\n",
        4, [_list(32, text=True, var=True), _list(1, var=True)]),
    # A polyline holds a 64-bit ID. Only scripts that delete polylines
    # need the pointer to the live IDs as well, in both lists and copies.
    "of polyline IDs": (
        "var paths = array.new<polyline>(2)\nn = array.size(array.copy(paths))\n",
        2, [_list(8, var=True), _list(8)]),
    "of polylines that can be deleted": (
        "var paths = array.new<polyline>(2)\nn = array.size(array.copy(paths))\n"
        "polyline.delete(paths.first())\n",
        2, [_list(16, var=True), _list(16)]),
    # The result of the request, and the name the script gives it.
    "of a lower timeframe": (
        'a = request.security_lower_tf(syminfo.tickerid, "1", close)\nn = a.size()\n',
        None, [_list(var=True), _list(var=True)]),
    # The call makes a list, and the name keeps another: no call makes one longer.
    "of three values, never longer": (
        "a = array.from(open, close, high)\nm = a.max()\n",
        3, [_list(var=True), _list()]),
}


@pytest.mark.parametrize("body, longest, lists", LISTS.values(), ids=list(LISTS))
def test_the_lists_a_script_names(body, longest, lists):
    _check(_program(body), longest_list=longest, lists=lists)


def test_a_list_in_a_user_type():
    _check(_program(
        "type Holder\n    array<float> values\n"
        "holder = Holder.new(array.new<float>(2, close))\nx = holder.values.get(0)\n"),
        lists_in_objects=True, longest_list=2, lists=[_list()])


def test_a_user_type_without_a_list_is_told_too():
    # The run decides how many zones there are: none of them has a row.
    _check(_program("type Zone\n    float top\nzone = Zone.new(close)\nx = zone.top\n"),
           lists_in_objects=True)


@pytest.mark.parametrize("line, longest, kept, made", [
    ("n = array.size(array.copy(kept))\n", 2, 0, [_list()]),
    ("b = kept[1]\nn = b.size()\n", 2, 2, [_list(), _list(var=True)]),
    ("n = array.size(array.new<float>(5))\n", 5, 0, [_list()]),
    # The run ends this list or not: where a list ends is its caller's setting.
    ("n = array.size(array.new<float>(200000))\n", 200000, 0, [_list()]),
    ('n = array.size(str.split("a,b", ","))\n', None, 0, [_list(32, text=True)]),
    ("m = map.new<string, float>()\nn = array.size(map.keys(m))\n",
     None, 0, [_list(32, text=True)]),
    ("m = matrix.new<float>(2, 3, 0.0)\nn = array.size(matrix.row(m, 0))\n",
     None, 0, [_list()]),
], ids=["copy", "past value", "new", "new and long", "split", "keys", "row"])
def test_a_call_that_makes_a_list_has_a_row(line, longest, kept, made):
    _check(_program(KEPT + line), longest_list=longest,
           lists=[_list(var=True, history=kept), *made])


@pytest.mark.parametrize("body, expected", [
    ('if close > open\n    strategy.entry("Long", strategy.long, comment = "in")\n'
     '    alert("closed higher")\nstrategy.close("Long", comment = "leave now")\n',
     {"longest_label": len("closed higher")}),
    # Two of its five letters take two bytes each.
    ('NAME = "Größe"\nstrategy.entry(NAME, strategy.long)\n', {"longest_label": 7}),
    ('strategy.entry("L" + str.tostring(bar_index), strategy.long)\n', {"longest_label": None}),
    ('name = input.string("Long")\nstrategy.entry(name, strategy.long)\n',
     {"longest_label": None}),
    ('word = str.match("abc", "[a-c]+")\n', {"longest_pattern": len("[a-c]+")}),
    ('pattern = input.string("[a-c]+")\nword = str.match("abc", pattern)\n',
     {"longest_pattern": None}),
], ids=["texts", "a named text", "a made text", "a text of the settings",
        "a pattern", "a pattern of the settings"])
def test_the_longest_text_is_known_when_the_script_spells_it(body, expected):
    _check(_program(body), **expected)


@pytest.mark.parametrize("body, made", [
    ('t = time("D", "0930-1600")\n', False),
    ('hours = input.session("0930-1600")\n'
     "inside(string text) => not na(time(timeframe.period, text))\n"
     'a = inside(hours)\nb = inside("1000-1100")\n', False),
    ('hours = "0930-160" + str.tostring(bar_index % 10)\nt = time("D", hours)\n', True),
], ids=["a constant", "an input and a constant", "made at run time"])
def test_a_session_text_made_at_run_time_is_told_apart(body, made):
    _check(_program(body), session_texts_made=made)
