## Conventions

- **Type system.** `PineType` (in `symbols.py`) is intentionally small
and aligns with TradingView's primitive types. For collection /
composite types use `TypeSpec`. Codegen's `_infer_type` returns a C++
type STRING (e.g. `"std::string"`, `"PineMatrix"`) — that's what most
emission paths consume. The symbol table keeps one name per scope and a
user function lives in the global scope typed by its return, while Pine
keeps functions and variables apart: `types._variable_symbol` resolves a
variable spelled like a user function in its own function's scope
(`tests/test_e2e_function_local_name.py`).
An untyped function parameter takes each written call's type, as
TradingView compiles such a function once per argument type (tape
`fixtures/silent2_tv/cgs2_untyped_params`). What each call hands on is
read from the script's own calls inwards, body by body
(`analyzer/types.py::CallTypes`). A function that keeps nothing between
its calls is emitted once for each mixture of types that its calls hand
it (`_functions_copied_by_type`, `_number_copies_by_type`), however many
calls or paths lead there: a diamond of helpers has as many bodies of each
as it has mixtures. It keeps its one body where every call hands it the
types it is written with, or only whole numbers where that body takes a
float. A function with a state or a request is emitted once for each path
of calls, and each copy has the types of its own call. An array, a matrix,
a map and an object are types as well, each with the types of what it holds
(`_hands_over_another_kind`; `tests/test_map_history.py`). No call falls back
to the body of another one: a script whose copies would exceed
`limits.MAX_FUNCTION_COPIES_CHARS` characters of C++ is refused at the
call that needs one more (PF-E0047;
`tests/test_e2e_untyped_param_families.py`).
- **Errors.** Use `errors.CompileError` for fatal issues raised from
the transpiler. Carry `SourceLocation` so users can map back to the
Pine line/col. Diagnostics inside the support checker use
`Level.WARNING` for divergences-but-not-broken, `Level.NOTE` (`_note`)
only for the calls and requests described as notes in
[Support contracts](support-contracts.md), `Level.ERROR` otherwise.
- **UDT array fields.** TradingView holds the array a UDT field is built
from, and keeps a `var` array's value per bar: a push through `h.xs`
reaches `a`, while an object kept from an earlier bar reads the array as
it was then. A type none of whose objects outlives its bar
(`_udt_bar_local_types`: no `var` declaration, collection, other type's
field or history read holds one; a `var` holding a value that can be an
object of a type this cannot tell keeps every type, while the result of
`pick(o) => o` has the type its call gives) stores its array fields as
`_PFArrayField<T>` (`base.UDT_ARRAY_FIELD_CPP`): an alias of a top-level
`var` array no statement rebinds, else the value moved or copied in;
reads dereference it, an assignment rebinds it. Every other type keeps
the `std::vector<T>` copy it always stored. A record built each bar
copied its growing arrays and the arena kept every record: memory grew
with the square of the bars (`tests/test_e2e_udt_array_fields.py`).
A copy of an object (`a.copy()`, `T.copy(a)`) holds the arrays of its
original until the bar of the copy ends; from the next bar on each object
keeps its own. A copied type that is not bar-local therefore stores its
array fields as `_PFRetainedArrayField<T>` (`codegen/retained_alias.py`):
`share` gives the field of the copy a binding to the original's array, and
`close`, after the bar's last statement, gives it an array of its own. The
lines of a request do both on the request's own bars
(`codegen/requested_run.py`; `tests/test_requested_objects.py`).
`_reject_unsupported_udt_copy` notes a copy of a type without that storage,
and `_generate` generates the script again with these types
(`copied_types`). The copy of an `na` object of a type with array fields is
`na` (`tests/test_object_copy_array_fields.py`).
- **Names of an array.** In a script with `_arrays_have_names`
(`codegen/array_names.py`) a C++ copy of an array is one more name of it
for as long as the bar runs. What is to be a second array, such as the
past of a variable or the bars of a finer timeframe, goes through
`_own_arrays`; a value that a `T&` parameter takes, through `_named_array`.
- **Names of a point.** With `_points_have_names`, which a script that writes a
field of a `chart.point` gets, `lower_points` (`codegen/drawing.py`) puts the
handle `_PFPoint` in every place of the engine's `ChartPoint`. A field is read
with `.now()` and written through `_pf_points_.change()`, which notes the point
for a calculation that is taken back.
- **Objects are freed.** Before a calculation starts, an object that no
member of the class reaches any more gives its slot back
(`codegen/object_memory.py`). A new kind of member or field that can hold
an object needs a form there; without one, a script that uses it frees
nothing. While a calculation runs, the same happens at the top of a pass of
a loop that makes objects (`codegen/object_places.py`). That look also
starts from the names of the running function, and every object that is
older than this function stays, because the functions above it can hold it.
A request whose lines run on its own bars has objects of its own, and the
same two looks at them: as its next bar opens, and in the loops of its lines
(`codegen/requested_run.py`). A new way to declare a local name, or to write
the head of a block, needs a form there; without one, the loops in its reach
free nothing until the calculation ends. The next look waits for two new
places for each place that the last one passed, so a form that passes many
places also counts them (`visited`); a new object is one place, and one more
for each 16 numbers of its lists. With `_PF_OBJECTS_CHECKED` defined, a use
of a freed object ends the run; an ordinary program does not ask, because
every read of a field would (`tests/test_object_memory.py`,
`tests/test_objects_inside_a_calculation.py`).
- **TA tuple request helpers.** A helper whose value is a
`request.security` of a TA tuple (`htf() => request.security(t, "D",
ta.macd(...))`) returns the request's stored result struct
(`ta::MACDResult`, ...: `_tuple_record_site`, the chart's
`_ta_return_type`), which
`[m, s, h] = htf()` decomposes; it returned a `double`, which did not
compile (`tests/test_e2e_ta_tuple_request_helper.py`).
- **Methods on scalars.** A typed method called on a script scalar
(`s5.m()` over `s5 = ta.ema(close, 5)`) resolves through the receiver's
own type (`_scalar_receiver_spec`): a global scalar's UDT tombstone hid
it, and the call was emitted raw, a member call on a double, on the chart
and in a payload (`tests/test_e2e_scalar_method_global.py`).
- **Array loops.** `for v in <array>` and `for [i, v] in <array>` bind the
array once, ask for its size before each pass and take the element at the
pass's own index (`__pf_array_iter_N` / `__pf_array_index_N`). A pass can
change the array, and a push can move its elements to other memory, so the
loop holds no iterator over it (`tests/test_array_changed_in_a_loop.py`).
Where a pass can give the variable another array, the loop holds the one it
began with by a name of its own (`array_names.can_replace_arrays`).
The index is an `int`, the element a copy of its value (`value_type`: a
`std::vector<bool>` element read through `auto` is a proxy a later
`arr.set(i, ...)` in the body changes; tape
`fixtures/silent2_tv/cgs2_array_loop_bool_copy`). The form with the index was
a structured binding over the vector, which only a map's pairs admit, and did
not compile (`tests/test_e2e_array_index_loop.py`).
- **Array numbers close together.** `array.sum` sets its running total to zero
whenever it is within 1e-10 of zero, and so does the sum of products of
`array.covariance`; `array.avg` and the mean in `array.standardize` divide the
plain total. A variance is the mean
of the squares less the square of the mean (`tables._array_variance`). Equal
decimals can leave a tiny number there: below zero `array.stdev` and every score
of `array.standardize` are na. `array.indexof`, `array.lastindexof` and
`array.includes` find a float at most 1e-10 away. Sorting, the binary searches,
`array.mode`, `array.median`, `array.percentrank`, `array.min`, `array.max` and
`array.range` compare exactly. All recorded on TradingView
(`tests/test_array_recorded_values.py`).
- **Map loops.** `for [key, value] in m` holds the original map and stops
with RE10057 on the next pair if a pass adds or removes a key or clears the
map. Replacing a value lets a later pass read the new value, and changes to
`m` do not disturb a loop over `m.keys()` or `m.copy()`.
- **Unary signs.** A never-reassigned numeric name is inlined as its
literal, so a sign's operand text can start with one: `unary_sign_cpp`
(`codegen/helpers.py`) parenthesizes it there (`-NEG` over `NEG = -5` is
`(-(-5))`; it was `(--5)`, a decrement of a literal), on the chart and in
a `request.security` payload (`tests/test_e2e_negated_constants.py`).
- **Comments in emitted C++.** A comment cannot substitute for a lowering.
Apply the emission invariant (`AGENTS.md#emission-invariant`) instead of
emitting an unsupported stub or leaving a failure for the C++ compiler.
A string a script spells reaches the C++ only as a string literal's
value (`_cpp_string_escape`) or as comment text (`_cpp_comment_escape`):
escape every script-derived value where it is written into a literal or
a comment, a validated one too (`tests/test_emitted_string_literals.py`).
The string escape spells NUL as a fixed three-digit octal escape. The tests
check that benign values actually reach their emitter and that accepted samples
round-trip through the C++ literal; intentionally un-emitted metadata is separate.
`syminfo.prefix(symbol)` and `syminfo.ticker(symbol)` read their positional or
keyword argument. One reader takes every ticker ID apart, the chart's, a
requested symbol's and a text's: the engine's `source/pine_ticker_id.hpp`. The
symbol inside data settings comes first, `X:ABC` in
`={"session":"extended","symbol":"X:ABC"}`; the prefix stands before its first
colon and the ticker behind it. A prefix is empty without a colon or with no
ticker after it; a ticker without a colon is the whole symbol. `ticker.new` puts
the two together by the same rule: an empty prefix writes no colon.
`ticker.standard` gives the symbol without its data settings. The variable
`syminfo.ticker` reads the ticker that the run gives for the chart.
`syminfo.main_tickerid` is the chart's
ticker ID as the run gives it, in the expression of a request for another symbol
too; no part of it is read out of its text. Non-string lowered arguments keep
compiling and yield an empty string, including the existing string-na typing gap.
- **Helper underscores.** Codegen-internal helpers in `codegen/tables.py`
are underscore-prefixed (`_matrix_add_row`, `_merge_kwargs`); they
are not part of the package's external surface.
- **Type arguments.** A template argument and a type hint parse as the type
grammar only. `array.new<T>` and `array.from<T>` accept a Pine primitive, a
drawing/visual type, an enum the script declares, or a declared UDT; anything
else is refused before generation (and again in the emitter, because a switch
arm downgrades the checker's error to a warning). Validate nested element
types too. The parser refuses a declared array of a name that neither Pine nor
the script has (PF-E0050). Any other declaration can still write such a name:
PF-W2018 names it, and its elements are held as `double`.
A call on a user type left after its constructor, `copy` and typed
methods, an unknown method outside its receiver's own table, and a member read
on a non-user-type value are refused instead of emitted. A `chart.point` read
of `time` / `index` / `price` stays allowed. A method of an array, a map, a matrix
or a drawing on a value of another type, or of one that the emitter can't tell, is
refused with `PF-E5115`: no method name is written into the C++ as it stands.
- **Reserved names.** `codegen/helpers.py::CPP_RESERVED` carries every C++17
and C++20 keyword/operator alternative plus header macros and emitter names
that can collide. `_safe_name` allocates distinct escapes against all authored
spellings; UDT fields use the same mapping. Fixed generated state and helper
names, and numbered state families that do not allocate against authored names,
use the same escape rule. It also carries
`codegen/host_members.py::HOST_MEMBER_NAMES`, the host members the generated
class reads or writes unqualified (a script variable `session_isfirstbar_`
used to become the value of `session.isfirstbar`, and one named
`current_bar_` broke the compile). Never edit that set by hand:
`scripts/gen_host_members.py` derives it from clang's AST of the host header
the emitted C++ includes and the identifiers the emitter's string constants
spell, and `tests/test_host_member_names.py` regenerates it and checks it
against every host member a transpiled battery names. TradingView accepts
such names and keeps each built-in beside them: a US-stock tape kept in a
private repository is replayed bar for bar. Rerun the script after a lowering
starts reading a host member or the
engine's host changes. The temporaries the emitter declares in the C++ around
a user's expression (`_nz_v`, `_pna_l`, `_hv`, `_v0`, `__switch_val_N`,
`_tuple_unused_N`, ... and every name in its `_pf` / `__pf` namespace:
`helpers.is_emitter_temporary`) are escaped too, so a script name can neither
capture nor be captured by one; a new template local belongs in the `_pf_`
namespace (`tests/test_e2e_temporary_name_hygiene.py` derives the set from
emitted C++).
- **Input limits.** `limits.py` turns a crash or a hang into a located
`CompileError`; where TradingView documents a limit, ours is at least as
large. 5 MiB of source (TradingView's 5MB compilation request), 512 levels
of nesting (brackets, blocks, prefix operators, `?:`/`else if` chains and
syntax-tree depth; TradingView documents none), 64 MiB of C++ in the copies
of functions (it documents none) and a cooperative 120-second
guard (its two-minute compile limit). A pass that copies a part of the script
or writes it again asks `TimeBudget.expand` first, which refuses a script that
grows past `expansion_limit`. There is no statement-count or
statement-size budget: none guarded a crash, and TradingView counts compiled
tokens. The parser bounds the tree it builds, because freeing a tree about
4,000 levels deep overflows Pyodide's stack (fatal). A long chain of `+` and
`-`, of `*`, of `and` or of `or` is no nesting: `operator_chains.py` stores it
as a shallow tree. Code that works out floats must take its `chain_operands`
one by one. `ensure_recursion_headroom` raises Python's recursion limit to 40
frames per level and never lowers it. A per-item loop whose body scans the
whole script needs its own `self._budget.check` (the `var`-member scans in
`codegen/base.py`), and `FuncCall.annotations["call_arg_order"]` is an
`ArgOrder`, which the generic AST walkers do not enter: re-walking the
aliased arguments cost 2**depth. A walk that follows user calls must not
visit a helper once per call path: a diamond of helpers (`f1(x) => f0(x) +
f0(x)`, 22 levels) has 2**22 paths. The map-history validation and a
payload's mutable-global scan walk each body once (analyzer), a constant's
proof works out a call of the same arguments once (`ConstantResolver._call`), and
a payload's walks stop at a pure call (see "`request.security` helpers").
Across the 325 public corpus sources and
277 gate fixtures, maxima are 9,869 characters, nesting 10 and 0.05 s
(2026-09-29, main 70c2b4a, CPython 3.14 on an Apple M4 Max; 0.03 s on
2026-09-26).

