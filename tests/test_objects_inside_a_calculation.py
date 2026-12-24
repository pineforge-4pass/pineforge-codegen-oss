"""An object goes inside a calculation too, once nothing can reach it any more.

Every script in ``HELD`` makes 20,000 objects or more in the loops of each
calculation and holds a few of them, each row in another way. The program that
runs it stops where it uses a freed object. It must end well, and give the total,
the trades and the drawings of the same program without the lines that free
objects: that one keeps every object, so it cannot lose one that is still used.
"""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen import object_memory, object_places
from tests._compile import run_emitted_tu
from tests.test_object_memory import _BARS, CHECKED, HEAD


def test_alternative_heads_share_one_body_at_its_original_position():
    for member in ("""\
#ifdef EXTRA
    template <typename T>
    void visit(T value) noexcept {
#else
    void visit() noexcept {
#endif
        work();
    }
""", """\
#if FIRST
  #ifndef SIMPLE
    void visit(int value) {
  #else
    void visit() {
  #endif
#elif SECOND
    void visit(double value) {
#else
    void visit(bool value) {
#endif
#if FAST
        if (ready()) {
#else
        if (waiting()) {
#endif
            work("}");
        }
    }
"""):
        cpp = "class GeneratedStrategy {\n" + member + "    void next() {}\n};\n"
        code = object_places._code(cpp)
        assert len(code) == len(cpp)
        # The first head opens the shared body. The next member starts after
        # its closing brace, even with two ways to open the block inside it.
        assert [(f.name, f.body, f.end) for f in object_places._functions(code)] == [
            ("visit", cpp.index("{", cpp.index("visit")), cpp.index("}\n    void next")),
            ("next", cpp.index("{}"), cpp.index("{}") + 1),
        ]


def test_an_unreadable_class_keeps_objects_until_the_next_calculation(monkeypatch):
    unfinished = "class GeneratedStrategy {\n    void visit() {}\n"
    with pytest.raises(object_places._Unlisted):
        object_places._functions(unfinished)

    # Only the reader loses the end of the class. The emitted loop stays in place.
    monkeypatch.setattr(object_places, "_code", lambda cpp: unfinished)
    cpp = transpile(HEAD + MANY + "total += many(20000)\n")
    assert ".poll();" in cpp
    assert "_pf_free_inside_" not in cpp
    assert "this->_pf_free_objects_();" in cpp
    assert "void GeneratedStrategy::_pf_free_objects_()" in cpp


# A calculation begins with fewer than 4,096 objects that nothing holds: were there
# more, they would go first. They stay while it runs and count as kept, so its looks
# wait for at most twice as many new ones. A pass of a loop here makes fewer than
# 1,000.
MOST_IN_USE = 3 * 4096 + 1_000

_DRIVER = _BARS + r'''
int main() {
    const auto bars = hourly_bars(@BARS@, 3);
    GeneratedStrategy strategy;
    strategy.run(bars.data(), static_cast<int>(bars.size()));
    std::printf("%zu\n", @OBJECTS@);
    std::printf("%s|%.17g\n", strategy.last_error().c_str(),
                static_cast<double>(strategy.total));
    for (int i = 0; i < strategy.trade_count(); ++i) {
        const auto trade = strategy.get_trade(i);
        std::printf("trade %lld %lld %.17g %.17g %.17g\n",
                    static_cast<long long>(trade.entry_time),
                    static_cast<long long>(trade.exit_time),
                    trade.entry_price, trade.exit_price, trade.qty);
    }
    for (const auto id : strategy._pf_labels_.order()) {
        const Label mark{id};
        std::printf("label %lld %.17g %s\n",
                    static_cast<long long>(pf_label_get_x(strategy._pf_labels_, mark)),
                    pf_label_get_y(strategy._pf_labels_, mark),
                    pf_label_get_text(strategy._pf_labels_, mark).c_str());
    }
}
'''
_STORE = re.compile(r"^    _PFUdtArena<.*> (\w+)\{&\w+\};$", re.MULTILINE)
# A trade and a drawing that follow from the total.
RESULTS = '''label mark = label.new(bar_index, total, str.tostring(total))
if bar_index % 2 == 0
    strategy.entry("L", strategy.long, qty = 1 + total % 7)
else
    strategy.close("L")
'''


def _run(cpp, count, *, bars=5, opt="-O0"):
    """The objects at the end of a run, and what the run gave: its error and its total,
    its trades and its labels.

    ``count`` is ``used`` for the objects in use, or ``size`` for the slots. A store
    never gives a slot back, so these are the most objects that were in use at any
    moment. A program that stops at a freed object never uses a slot again."""
    stores = _STORE.findall(cpp)
    assert stores
    driver = (_DRIVER.replace("@BARS@", str(bars))
              .replace("@OBJECTS@", " + ".join(f"strategy.{name}.{count}()" for name in stores)))
    objects, *results = run_emitted_tu(
        cpp, driver, opt=opt, label="objects inside a calculation").splitlines()
    return int(objects), results


# Makes objects that nothing holds, in a function of its own.
MANY = '''many(int n) =>
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top
    sum
'''
ADD = '''add(Zone one, float sum, Zone two) =>
    one.top + sum + two.top
'''
PAIR = '''pair(float x) =>
    [Zone.new(x), x]
top_of(Zone one) =>
    one.top
'''
BOOK = '''type Book
    array<Zone> zones
'''
ZONES_OF = '''zones_of(float x) =>
    array<Zone> made = array.from(Zone.new(x), Zone.new(x + 1.0))
    made
'''

# How an object is held while the others come and go. A name in the body of a loop is a
# local of the calculation; one that stands outside every block is a member of the class.
HELD = {
    "a name outside the loop": '''for once = 1 to 1
    held = Zone.new(close)
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + held.top
        if i % 7000 == 0
            held := Zone.new(i)
''',
    "a list": '''for once = 1 to 1
    stock = array.from(Zone.new(close))
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + stock.first().top + stock.last().top
        if i % 7000 == 0
            stock.push(Zone.new(i))
''',
    "a map": '''for once = 1 to 1
    stock = map.new<string, Zone>()
    stock.put("a", Zone.new(close))
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + stock.get("a").top
        if i % 7000 == 0
            stock.put("a", Zone.new(i))
''',
    "a matrix": '''for once = 1 to 1
    stock = matrix.new<Zone>(2, 2, Zone.new(close))
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + stock.get(1, 0).top + stock.get(0, 1).top
        if i % 7000 == 0
            stock.set(1, 0, Zone.new(i))
''',
    "a past value": '''made = Zone.new(close)
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top + (bar_index > 0 ? (made[1]).top : 0.0)
''',
    "a past value in a function": '''before(float x) =>
    made = Zone.new(x)
    float sum = 0.0
    for i = 1 to 20000
        loose = Zone.new(i)
        sum += loose.top + (na(made[1]) ? 0.0 : (made[1]).top)
    sum
total += before(close)
''',
    "a var": '''var Zone held = Zone.new(close)
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top + held.top
    if i % 7000 == 0
        held := Zone.new(i)
''',
    "a var and its past value": '''var Zone held = Zone.new(close)
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top + held.top + (na(held[1]) ? 0.0 : (held[1]).top)
held := Zone.new(close + 1.0)
''',
    "a var of a function": '''keep(int n) =>
    var Zone held = Zone.new(0.5)
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top + held.top
        if i % 7000 == 0
            held := Zone.new(i)
    sum
total += keep(20000)
''',
    "a varip": '''varip held = Zone.new(close)
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top + held.top
    if i % 7000 == 0
        held := Zone.new(i)
''',
    # Such an object is na, and so are its fields. No day ends in this run.
    "an object that its request has not given yet": '''
asked = request.security(syminfo.tickerid, "D", Zone.new(close))
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top + nz(asked.top, close)
''',
    # Nothing holds the object itself, only another object does.
    "a field of an object": '''for once = 1 to 1
    outer = Zone.new(close, Zone.new(open))
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + outer.next.top
        if i % 7000 == 0
            outer.next := Zone.new(i)
''',
    "a list in an object in a list": BOOK + '''for once = 1 to 1
    shelf = array.from(Book.new(array.from(Zone.new(close))))
    for i = 1 to 20000
        loose = Zone.new(i)
        book = shelf.first()
        total += loose.top + book.zones.last().top
        if i % 7000 == 0
            book.zones.push(Zone.new(i))
''',
    "a map in an object": '''type Shelf
    map<string, Zone> zones
for once = 1 to 1
    shelf = Shelf.new(map.new<string, Zone>())
    shelf.zones.put("a", Zone.new(close))
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + shelf.zones.get("a").top
        if i % 7000 == 0
            shelf.zones.put("a", Zone.new(i))
''',
    "two objects that point at each other": '''for once = 1 to 1
    ring = Zone.new(close)
    ring.next := Zone.new(open, ring)
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + ring.next.next.top + ring.next.top
''',
    # A tree in every pass, and one that a name holds at its lowest node only.
    "one node of a tree": '''type Node
    float width
    Node up = na
    Node left = na
    Node right = na
grow(float width) =>
    root = Node.new(width)
    root.left := Node.new(width + 1.0, root)
    root.right := Node.new(width + 2.0, root)
    root.left.left := Node.new(width + 3.0, root.left)
    root.left.left
for once = 1 to 1
    node = grow(close)
    for i = 1 to 5000
        loose = grow(i)
        total += loose.up.up.right.width + node.up.up.right.width + node.up.up.left.left.width
''',
    "a part of a tuple": PAIR + '''for once = 1 to 1
    [made, seen] = pair(close)
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + top_of(made) + seen
''',
    "a tuple outside every block": PAIR + '''[made, seen] = pair(close)
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top + top_of(made) + seen
''',
    "a copy": '''for once = 1 to 1
    first = Zone.new(close)
    held = first.copy()
    for i = 1 to 20000
        loose = held.copy()
        loose.top := i
        total += loose.top + held.top
''',
    # The object that owns the list has no name any more. Its list still has one.
    "the list of an object without a name": BOOK + '''for once = 1 to 1
    book = Book.new(array.from(Zone.new(close)))
    zones = book.zones
    book := Book.new(array.new<Zone>())
    for i = 1 to 20000
        loose = Zone.new(i)
        total += loose.top + zones.first().top
    total += book.zones.size()
''',
    "the times of an object without a name": '''type Stamps
    array<int> times
since(int n) =>
    owner = Stamps.new(array.from(time))
    times = owner.times
    owner := Stamps.new(array.new<int>())
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top + times.first() / 3600000 + times.size()
        if i % 7000 == 0
            times.push(time + i)
    sum + owner.times.size()
total += since(20000)
''',
    "one of two lists": '''gather(array<Zone> one, array<Zone> two, int n) =>
    chosen = n % 2 == 0 ? one : two
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top + chosen.last().top
        if i % 7000 == 0
            chosen.push(Zone.new(i))
    sum
for once = 1 to 1
    lows = array.from(Zone.new(close))
    highs = array.from(Zone.new(open))
    total += gather(lows, highs, 20000)
    total += lows.last().top + highs.last().top
''',
    # Nothing but the outer loop holds the list that it goes through.
    "the list that a loop goes through": BOOK + '''for once = 1 to 1
    book = Book.new(array.from(Zone.new(close), Zone.new(open)))
    for zone in book.zones
        book := Book.new(array.new<Zone>())
        for i = 1 to 10000
            loose = Zone.new(i)
            total += loose.top
        total += zone.top
''',
    # A list that can be na stands outside of the object, and only the object holds it.
    "a list that can be na and a loop goes through": BOOK + '''for once = 1 to 1
    book = Book.new(array.from(Zone.new(close), Zone.new(open)))
    for zone in book.zones
        book := Book.new()
        for i = 1 to 10000
            loose = Zone.new(i)
            total += loose.top
        total += zone.top
''',
    "an object that a pass takes out of its list": BOOK + '''for once = 1 to 1
    book = Book.new(array.from(Zone.new(close), Zone.new(open)))
    for zone in book.zones
        book.zones.shift()
        for i = 1 to 20000
            loose = Zone.new(i)
            total += loose.top
        total += zone.top
        break
    total += book.zones.first().top
''',
    "a list without a name that a loop goes through": ZONES_OF + '''for zone in zones_of(close)
    for i = 1 to 10000
        loose = Zone.new(i)
        total += loose.top
    total += zone.top
''',
    "a list that a loop goes through with its positions": ZONES_OF + '''
for [at, zone] in zones_of(close)
    for i = 1 to 10000
        loose = Zone.new(i)
        total += loose.top
    total += zone.top + at
''',
    "the pairs of a map": '''for once = 1 to 1
    stock = map.new<string, Zone>()
    stock.put("a", Zone.new(close))
    stock.put("b", Zone.new(open))
    for [key, zone] in stock
        for i = 1 to 10000
            loose = Zone.new(i)
            total += loose.top
        total += zone.top
''',
    "the rows of a matrix": '''for once = 1 to 1
    stock = matrix.new<Zone>(2, 2, Zone.new(close))
    stock.set(1, 1, Zone.new(open))
    for row in stock
        for i = 1 to 10000
            loose = Zone.new(i)
            total += loose.top
        total += row.last().top
''',
    "a while loop": '''for once = 1 to 1
    held = Zone.new(close)
    int left = 20010
    while left > 0
        loose = Zone.new(left)
        left -= 1
        if left % 3 == 0
            continue
        total += loose.top + held.top
        if left < 5
            break
    total += held.top
''',
    "nested loops": '''for i = 1 to 100
    held = Zone.new(i)
    for j = 1 to 300
        loose = Zone.new(j)
        if j % 3 == 0
            continue
        if j > 290
            break
        total += loose.top + held.top
    total += held.top
''',
    "a break and a continue right behind a new object": '''for once = 1 to 1
    Zone last = na
    for i = 1 to 30000
        last := Zone.new(i)
        if i % 3 == 0
            continue
        last := Zone.new(i + 1)
        if i == 20000
            break
        total += last.top
    total += last.top
''',
    "a name that an inner one hides": '''for once = 1 to 1
    held = Zone.new(close)
    for i = 1 to 2
        held = Zone.new(i)
        for j = 1 to 10000
            loose = Zone.new(j)
            total += loose.top + held.top
    total += held.top
''',
    # A loop has a value as the last line of an arm. The object that it leaves has lost
    # the one that held it.
    "the value of a loop": '''for once = 1 to 1
    Zone made = if close > 0
        for i = 1 to 20000
            loose = Zone.new(i, Zone.new(i + 1))
            loose.next
    else
        Zone.new(0.0)
    total += made.top
''',
    "an if and a switch as values inside the pass": '''for once = 1 to 1
    held = Zone.new(close)
    for i = 1 to 200
        Zone picked = if i % 2 == 0
            for j = 1 to 200
                Zone.new(j)
        else
            held
        Zone chosen = switch i % 3
            0 => picked
            1 => Zone.new(i)
            => held
        total += picked.top + chosen.top
''',
    "the value of a function that ends in an if": '''picked(float x) =>
    if x > 0
        held = Zone.new(x)
        float sum = 0.0
        for i = 1 to 20000
            loose = Zone.new(i)
            sum += loose.top + held.top
        Zone.new(sum)
    else
        Zone.new(0.0)
made = picked(close)
total += made.top
''',
    # No name of the running function holds the next ones, only a caller does.
    "an argument": '''with_one(Zone held, int n) =>
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top + held.top
    sum
total += with_one(Zone.new(close), 20000)
''',
    "an argument that waits for the next one": MANY + ADD + '''
total += add(Zone.new(close), many(20000), Zone.new(open))
''',
    "an argument that waits in every pass of a loop": MANY + ADD + '''for i = 1 to 100
    total += add(Zone.new(close), many(300), Zone.new(i))
''',
    "a result that waits for the next one": '''last_of(int n) =>
    Zone last = na
    for i = 1 to n
        loose = Zone.new(i, Zone.new(i + 1))
        last := loose.next
    last
three = array.from(last_of(5), last_of(20000), last_of(7))
total += three.first().top + three.get(1).top + three.last().top
''',
    "a name two functions further up": MANY + '''middle(int n) =>
    inner = Zone.new(n)
    sum = many(n)
    sum + inner.top
outer(float x) =>
    held = Zone.new(x)
    sum = middle(20000)
    sum + held.top
total += outer(close)
''',
    "a function called in every pass": MANY + '''for once = 1 to 1
    held = Zone.new(close)
    for i = 1 to 2000
        total += many(10) + held.top
''',
    "what a function puts into a list of its caller": '''gather(array<Zone> stock, int n) =>
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top
        if i % 7000 == 0
            stock.push(Zone.new(i))
    sum
for once = 1 to 1
    kept = array.new<Zone>()
    total += gather(kept, 20000)
    total += kept.first().top + kept.last().top
''',
    "what a function puts into an object of its caller": '''attach(Zone holder, int n) =>
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top
        if i % 7000 == 0
            holder.next := Zone.new(i)
    sum
for once = 1 to 1
    kept = Zone.new(close)
    total += attach(kept, 20000)
    total += kept.next.top
''',
    "a method that calls the one of another type": '''type Leaf
    float width
type Tree
    Leaf leaf
    float width
method weigh(Leaf self, int n) =>
    float sum = 0.0
    for i = 1 to n
        loose = Zone.new(i)
        sum += loose.top + self.width
    sum
method weigh(Tree self, int n) =>
    float sum = 0.0
    for i = 1 to n
        loose = Tree.new(Leaf.new(i), i)
        sum += loose.leaf.weigh(3) + loose.width + self.leaf.width
    sum
for once = 1 to 1
    tree = Tree.new(Leaf.new(close), open)
    total += tree.weigh(5000)
''',
}


@pytest.mark.parametrize("body", HELD.values(), ids=list(HELD))
def test_a_held_object_stays_while_the_others_go(body):
    cpp = transpile(HEAD + body + RESULTS)
    in_use, results = _run(CHECKED + cpp, "used")
    assert results[0].startswith("|")  # no error, so no use of a freed object
    assert in_use <= MOST_IN_USE

    made, kept_results = _run(object_memory.without_object_memory(cpp), "size")
    assert made >= 100_000             # five calculations with 20,000 or more
    assert [line.split()[0] for line in results[1:]] == ["trade"] * 2 + ["label"] * 5
    assert results == kept_results


def test_a_list_goes_with_the_object_that_held_it():
    cpp = transpile(HEAD + '''type Numbers
    array<float> xs
if bar_index == 1
    Numbers b = Numbers.new(array.new<float>(1000, 1.0))
    for i = 1 to 20000
        b := Numbers.new(array.new<float>(1000, i))
        total += array.get(b.xs, 999)
''' + RESULTS)
    slots, results = _run(cpp, "size", bars=3)
    # Each pass adds its own number: 20,000 * 20,001 / 2.
    assert results[0] == "|200010000"
    # An object with 1,000 numbers counts as 1 + 1,000 / 16 places, so 65 of them reach
    # the 4,096 of a look. It weighs them when they are twice as many as the last time.
    # A run that is given 64 MiB for its own data (docs/pages/memory-management.md of
    # the engine, "auto") has room for 8,388 lists of 8,000 bytes.
    assert slots <= 2 * 65 + 1


@pytest.mark.parametrize("body, bars", [
    ('''for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top
''', 10),
    (MANY + '''if bar_index == 1
    for i = 1 to 10
        total += many(20000)
''', 3),
], ids=["calculations", "calls"])
def test_what_is_left_behind_does_not_add_up(body, bars):
    # The objects that one calculation or one call leaves stay while the next one runs.
    # The look that frees them must not wait longer because of that.
    slots, results = _run(transpile(HEAD + body + RESULTS), "size", bars=bars)
    # Ten times the numbers from 1 to 20,000.
    assert results[0] == "|2000100000"
    assert slots <= MOST_IN_USE


def test_a_fill_takes_back_a_calculation_that_freed_objects():
    # A list that lives from bar to bar gets two objects of every calculation, and each
    # of them holds another one. Each fill makes the calculation of its bar again.
    bars = 20
    cpp = transpile(HEAD.replace('"objects"', '"objects", calc_on_order_fills = true')
                    + BOOK + '''varip int runs = 0
runs += 1
var Book book = Book.new(array.new<Zone>())
for i = 1 to 20000
    loose = Zone.new(i)
    total += loose.top
    if i % 8000 == 0
        book.zones.push(Zone.new(bar_index, loose))
while book.zones.size() > 5
    book.zones.shift()
label mark = label.new(bar_index, runs, str.tostring(book.zones.first().next.top))
if bar_index % 2 == 0
    strategy.entry("L", strategy.long, qty = 1 + (total + book.zones.last().top) % 7)
else
    strategy.close("L")
''')
    in_use, results = _run(CHECKED + cpp, "used", bars=bars)
    assert results[0].startswith("|")
    assert in_use <= MOST_IN_USE
    _, kept_results = _run(object_memory.without_object_memory(cpp), "size", bars=bars)
    assert results == kept_results
    # The label of the last bar stands at the number of calculations.
    assert float(results[-1].split()[2]) > bars


# Behind each calculation: whether the requested bar is still open, so that the request can
# go back, and how many objects the chart has and how many the request.
_REQUEST_DRIVER = _BARS + r'''
struct Observer : GeneratedStrategy {
    void on_source_bar(const Bar& bar) override {
        GeneratedStrategy::on_source_bar(bar);
        std::printf("%s %zu %zu\n", _pf_requested_kept_0_ ? "open" : "whole",
                    _pf_udt_Zone.@COUNT@(), _pf_requested_now_0_->@OWN@.@COUNT@());
    }
};
int main() {
    const auto bars = hourly_bars(@BARS@, 3);
    Observer strategy;
    strategy.run(bars.data(), static_cast<int>(bars.size()), "60", "60");
    std::printf("%s|%.17g\n", strategy.last_error().c_str(), static_cast<double>(strategy.total));
}
'''


@pytest.mark.parametrize("passes, asked, bars, states", [
    # The requested bar is worked out on each bar of the chart. As long as it is open, it
    # begins each time with the object that the bar before it left.
    (20_000, '"240", held.top, gaps = barmerge.gaps_on, lookahead = barmerge.lookahead_on', 12,
     {"open", "whole"}),
    # Too few objects for a look in the loop. What the request frees between two of its bars
    # must not count for the chart, which has to look for its own.
    (3_000, '"60", held.top', 20, {"whole"}),
], ids=["in a loop of its lines", "between two of its bars"])
def test_a_request_and_the_chart_free_their_own_objects(passes, asked, bars, states):
    # The request runs the lines above it on its own bars, with objects of its own. The one
    # that it holds is read again on its next bar.
    cpp = transpile(HEAD + f'''var Zone held = Zone.new(0.0)
for price in array.from(close)
    for i = 1 to {passes}
        loose = Zone.new(price)
        if i == {passes}
            held := Zone.new(held.top + loose.top)
asked = request.security(syminfo.tickerid, {asked})
total += nz(asked)
''')
    own = re.search(r"decltype\(GeneratedStrategy::_pf_udt_Zone\) (_pf_value_\d+);", cpp)[1]

    def run(program, count):
        *lines, result = run_emitted_tu(
            program, _REQUEST_DRIVER.replace("@BARS@", str(bars)).replace("@OWN@", own)
            .replace("@COUNT@", count), opt="-O0", label="objects of a request").splitlines()
        return [line.split() for line in lines], result

    rows, result = run(CHECKED + cpp, "used")
    assert result.startswith("|")  # no error, so no use of a freed object
    assert {state for state, *_ in rows} == states
    assert max(int(count) for _, *counts in rows for count in counts) <= MOST_IN_USE

    kept_rows, kept_result = run(object_memory.without_object_memory(cpp), "size")
    assert result == kept_result
    assert min(map(int, kept_rows[-1][1:])) > MOST_IN_USE


def test_a_loop_that_makes_no_object_stays_as_it_was():
    cpp = transpile(HEAD + '''var held = Zone.new(close)
for i = 1 to 3
    total += held.top
''')
    assert ".poll();\n" in cpp
    assert "_pf_objects" not in cpp
    assert "_pf_free_inside_" not in cpp


def test_a_name_that_holds_objects_in_an_unknown_form_keeps_them(monkeypatch):
    monkeypatch.delitem(object_memory._FORMS, "std::tuple")
    cpp = transpile(HEAD + HELD["a tuple outside every block"] + RESULTS)
    assert "this->_pf_free_inside_(" in cpp
    objects, results = _run(cpp, "size", bars=1)
    # The numbers from 1 to 20,000, and twice the close of the first bar, 100, in each pass.
    assert results[0] == "|204010000"
    # One object in each pass and the one of the tuple, all in one calculation.
    assert objects == 20_001


def test_a_name_that_is_declared_in_an_unknown_way_keeps_the_objects_of_its_loops(monkeypatch):
    source = HEAD + HELD["one of two lists"]
    known = transpile(source)
    assert re.search(r"std::vector<::pfudt::pf_safe_Zone>& chosen = ", known)
    monkeypatch.setattr(object_places, "_LISTS", ())
    unknown = transpile(source)
    # The loop outside the function has no such name in its reach.
    place = "this->_pf_free_inside_("
    assert known.count(place) > unknown.count(place) == 1
