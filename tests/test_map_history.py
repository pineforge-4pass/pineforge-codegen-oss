"""A map has a history like any other value: ``m[1]`` is the map as it was a bar before.

TradingView showed it on 23 December 2026, on 191 bars of 191, for a ``var`` map and for
one made on every bar: a key put in on this bar is missing in ``m[1]``, and a key taken
out on this bar is still there. The past of an object is the object itself, so a map in it
is read as it is now. In a block, a loop, a function, a tuple and a choice a map's history
goes as that of every other value (docs/PUBLIC_CONTRACT.md).

Every value below is worked out from ``bar_index``, 0 to 5. None stands for na.
"""

from __future__ import annotations

import math

import pytest

from pineforge_codegen import transpile
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu

BARS = 6
HEADER = '//@version=6\nstrategy("Map history"{settings})\n'

# A map with one entry, and what a map holds there.
MAKE = """\
make(float v) =>
    m = map.new<string, float>()
    m.put("bar", v)
    m
value(map<string, float> m) => na(m) ? na : m.get("bar")
made = make(bar_index)
"""

# At the end of bar n the window holds the keys n - 2 to n.
CONTENT_AND_KEYS = MAKE + """\
var window = map.new<int, float>()
window.put(bar_index, bar_index)
window.remove(bar_index - 3)
holds(map<int, float> m, int key) => na(m) ? -1 : m.contains(key) ? 1 : 0
older = window[1]
oneBack = value(made[1])
twoBack = na(made[2]) ? na : (made[2]).get("bar")
someBack = value(made[bar_index % 3])
keyPutNow = holds(window[1], bar_index)
keyTakenNow = holds(window[1], bar_index - 3)
sizeBefore = na(older) ? -1 : older.size()
sizeTwoBefore = na(window[2]) ? -1 : (window[2]).size()
sizeNow = (window[0]).size()
beforeTheRun = na(window[bar_index + 1]) ? 1 : 0
float ofACopy = na
if bar_index > 0
    own = older.copy()
    own.put(-1, 0.0)
    ofACopy := own.size() * 10 + older.size()
"""
CONTENT_AND_KEYS_VALUES = {
    "oneBack": [None, 0, 1, 2, 3, 4],
    "twoBack": [None, None, 0, 1, 2, 3],
    # 0, 1, 2, 0, 1 and 2 bars back.
    "someBack": [0, 0, 0, 3, 3, 3],
    "keyPutNow": [-1, 0, 0, 0, 0, 0],
    # On the bars 1 and 2 there is no such key yet.
    "keyTakenNow": [-1, 0, 0, 1, 1, 1],
    "sizeBefore": [-1, 1, 2, 3, 3, 3],
    "sizeTwoBefore": [-1, -1, 1, 2, 3, 3],
    "sizeNow": [1, 2, 3, 3, 3, 3],
    "beforeTheRun": [1] * BARS,
    # The copy got one key more, the past stayed as it was.
    "ofACopy": [None, 21, 32, 43, 43, 43],
}

BAR_BEFORE = [None, 0, 1, 2, 3, 4]
# What the bodies that run on the odd bars alone show: their run before.
RUN_BEFORE = [None, None, None, 1, None, 3]
EVERY_PLACE = MAKE + """\
type Reader
    int zero
method pastOf(Reader self, values) => self.zero + value(values[1])
method second(Reader self, values) => self.zero + values.get(1)
typed(map<string, float> m) => value(m[1])
untyped(m) => value(m[1])
through(m) => untyped(m=m)
past(m) => m[1]
pair(float v) => [make(v), make(v + 10)]
once(float v) =>
    held = make(v)
    value(held[1])
kept(float v) =>
    var stored = map.new<string, float>()
    before = value(stored[1])
    stored.put("bar", v)
    before
other = make(-bar_index)
alias = made
reader = Reader.new(0)
ofTyped = typed(made)
ofUntyped = untyped(made)
ofWrapped = through(m=made)
ofResult = value(past(made))
ofAlias = value(alias[1])
ofMethod = reader.pastOf(made)
ofArray = reader.second(array.from(bar_index, bar_index + 10))
ofCall = value(make(bar_index)[1])
ofChoice = value((bar_index % 2 == 0 ? made : other)[1])
[one, ten] = pair(bar_index)
ofTuple = value(ten[1])
float inBlock = na
float inCall = na
float inVar = na
if bar_index % 2 == 1
    inner = make(bar_index)
    inBlock := value(inner[1])
    inCall := once(bar_index)
    inVar := kept(bar_index)
float inLoop = 0.0
for i = 0 to 1
    turn = make(bar_index * 10 + i)
    inLoop += nz(value(turn[1]))
"""
EVERY_PLACE_VALUES = {
    "ofTyped": BAR_BEFORE,
    "ofUntyped": BAR_BEFORE,
    "ofWrapped": BAR_BEFORE,
    "ofResult": BAR_BEFORE,
    "ofAlias": BAR_BEFORE,
    "ofMethod": BAR_BEFORE,
    # The same place of a method takes an array as well.
    "ofArray": [10, 11, 12, 13, 14, 15],
    "ofCall": BAR_BEFORE,
    # An even bar chose ``made``, an odd one ``other``.
    "ofChoice": [None, 0, -1, 2, -3, 4],
    "ofTuple": [None, 10, 11, 12, 13, 14],
    "inBlock": RUN_BEFORE,
    "inCall": RUN_BEFORE,
    "inVar": RUN_BEFORE,
    # Both rounds see the last round of the bar before: 2 * ((n - 1) * 10 + 1).
    "inLoop": [0, 2, 22, 42, 62, 82],
}

# ``stock`` is one object for the whole run, ``fresh`` and ``crate`` are others on every bar.
IN_AN_OBJECT = MAKE + """\
type Shelf
    float n
    map<string, float> m
type Crate
    map<string, string> words
past(thing) => thing[1]
through(thing) => past(thing)
var stock = Shelf.new(0, map.new<string, float>())
stock.n := bar_index
stock.m.put("bar", bar_index)
fresh = Shelf.new(bar_index, make(bar_index))
crate = Crate.new(map.new<string, string>())
crate.words.put("bar", str.tostring(bar_index + 1))
shelfBefore = past(fresh)
crateBefore = past(crate)
shelfThrough = through(fresh)
crateThrough = through(crate)
float ofStock = na
float ofFresh = na
float ofShelf = na
float ofCrate = na
float throughShelf = na
float throughCrate = na
if bar_index > 0
    ofStock := (stock[1]).n * 100 + (stock[1]).m.get("bar")
    ofFresh := (fresh[1]).n * 100 + (fresh[1]).m.get("bar")
    ofShelf := shelfBefore.n * 100 + shelfBefore.m.get("bar")
    ofCrate := str.tonumber(crateBefore.words.get("bar"))
    throughShelf := shelfThrough.m.get("bar")
    throughCrate := str.tonumber(crateThrough.words.get("bar"))
"""
IN_AN_OBJECT_VALUES = {
    "ofStock": [None, 101, 202, 303, 404, 505],
    "ofFresh": [None, 0, 101, 202, 303, 404],
    "ofShelf": [None, 0, 101, 202, 303, 404],
    "ofCrate": [None, 1, 2, 3, 4, 5],
    "throughShelf": BAR_BEFORE,
    "throughCrate": [None, 1, 2, 3, 4, 5],
}

# One function takes a map of numbers in one call and a map of texts in another, an array
# of whole numbers in one and an array of decimals in another.
EVERY_KIND = """\
first(values) => values.get("k")
through(values) => first(values)
older(values) => values[1]
number(map<string, float> m) => na(m) ? na : m.get("k")
says(map<string, string> m) => na(m) ? "-1" : m.get("k")
start(values) => values.get(0)
numbers = map.new<string, float>()
numbers.put("k", bar_index + 0.25)
words = map.new<string, string>()
words.put("k", str.tostring(bar_index + 1))
ofNumbers = first(numbers)
ofWords = str.tonumber(first(words))
throughNumbers = through(numbers)
throughWords = str.tonumber(through(words))
olderNumbers = number(older(numbers))
olderWords = str.tonumber(says(older(words)))
ofWhole = start(array.from(bar_index))
ofDecimals = start(array.from(bar_index + 0.25))
"""
EVERY_KIND_VALUES = {
    "ofNumbers": [0.25, 1.25, 2.25, 3.25, 4.25, 5.25],
    "ofWords": [1, 2, 3, 4, 5, 6],
    "throughNumbers": [0.25, 1.25, 2.25, 3.25, 4.25, 5.25],
    "throughWords": [1, 2, 3, 4, 5, 6],
    "olderNumbers": [None, 0.25, 1.25, 2.25, 3.25, 4.25],
    "olderWords": [-1, 1, 2, 3, 4, 5],
    "ofWhole": [0, 1, 2, 3, 4, 5],
    "ofDecimals": [0.25, 1.25, 2.25, 3.25, 4.25, 5.25],
}

# An order that fills has the script calculate its bar once more, from the state the bar
# began with.
ORDERS = """\
if bar_index % 2 == 0
    strategy.entry("Up", strategy.long)
else
    strategy.close("Up")
"""


@pytest.mark.parametrize("script, values", [
    pytest.param(HEADER.format(settings="") + CONTENT_AND_KEYS, CONTENT_AND_KEYS_VALUES,
                 id="content_and_keys"),
    pytest.param(HEADER.format(settings=", calc_on_order_fills=true")
                 + CONTENT_AND_KEYS + ORDERS, CONTENT_AND_KEYS_VALUES,
                 id="a_bar_calculated_twice"),
    pytest.param(HEADER.format(settings="") + EVERY_PLACE, EVERY_PLACE_VALUES,
                 id="every_place"),
    pytest.param(HEADER.format(settings="") + IN_AN_OBJECT, IN_AN_OBJECT_VALUES,
                 id="in_an_object"),
    pytest.param(HEADER.format(settings="") + EVERY_KIND, EVERY_KIND_VALUES,
                 id="every_kind"),
])
def test_a_map_has_a_past(script, values):
    output = run_emitted_tu(
        transpile(script),
        oracle.per_bar_driver(tuple(values), closes=tuple(range(10, 10 + BARS))),
        opt="-O0", label="map history")
    rows = oracle.per_bar_rows(output, len(values), bars=BARS)
    for index, (name, expected) in enumerate(values.items()):
        actual = oracle.column(rows, index)
        assert [None if math.isnan(value) else value for value in actual] == expected, name
