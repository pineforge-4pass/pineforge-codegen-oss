## Support contracts

Persistent typed declarations parse their storage prefix separately from their
qualifier: `var const float`, `varip const int`, and the corresponding `simple`
and `series` forms retain both annotations and their existing initialization.

`request.security_lower_tf` gives an array of numbers, bools, strings or colors,
as its expression is, or of objects (below). Tuple payloads, written inline or returned by a
helper, produce one array per element. Each intrabar evaluates the tuple once
before distributing values to the independently typed arrays; clearing the
request clears every array together. Tuple-bound arrays retain collection
metadata in global and callable scopes.

A global tuple declaration read by `request.security` is sampled once in the
requested evaluator, in declaration order. Scalar and history reads share that
sample, including stateful helper results. Member history commits on completed
requested bars even when a lazy payload does not read the member on that bar.
Helper parameter bindings remain active through `na`/`nz` builtin emission in
both evaluator modes. These rules supersede the older tuple refusal limitations
described in the historical helper row below.

What a request reads is ordinary code of the script that runs on the requested
bars, and a request sees only the lines above its call. The rows below describe
an evaluator that writes this code a second time and that doesn't know every
statement. Where it refuses a request, takes a value from the chart's bar,
repeats a line that stands below the call, leaves a line out, misses bars in
the past of an expression or of a constant, calls a function that reads the
past of a variable on some of its bars only (quirk 18), holds a copy of an
indicator or of `math.sum` without the values of earlier bars (PF-E5114 if the
request can't have such lines), or calls `fixnan`, whose
last value belongs to the timeframe and to finished bars, the script is translated
once more, and the request gets lines of its own: `pf_requested1 = <payload>`
stands ahead of the statement that makes the request (`requested_lines.py`), and
the chart's writer writes it and every line that leads to it, whatever
statements they are.
That text runs on each requested bar (`codegen/requested_run.py`). The variables,
indicators and histories that it names are the request's own, and the requested
bar stands in the place of the chart's. An open bar is worked out each time from
what the bar before it left. An order, a risk rule and a line of the log in such
a statement stay the chart's to do (`tests/test_requested_statements.py`). A name
that the function around the request declares, or a block of the script, has the
value there that the lines above the request give it: a function made for the
request, `g__pfreq1`, holds those lines, and the payload is a call of it
(`security_contexts._RequestFunctions`, `tests/test_request_reads_function_locals.py`).
In an `if` or a `switch` of the script each bar of the request runs the lines
above it there that write what it reads, also where the block's condition doesn't
hold on that bar; an inner block or a loop among these
lines is worked out as anywhere (recorded on 24 December 2026, 192 of 192 bars). A
function can't write a variable of the script, so such lines stand ahead of
`pf_requested1` for this request alone (`_RequestFunctions.steps`): neither the
chart nor another request runs them (`security_contexts.step_of`,
`tests/test_requested_objects.py`). A request below the block runs the block as the
chart does, where its condition holds.
So does a request in a function that the block calls below such a line (recorded on
25 December 2026, 192 of 192 bars). Each such call has a copy of the function, whose
request has the lines above the call to itself (`_RequestFunctions.call`). Where it can't
have them, the script is refused (`PF-E3126`).
A variable without `var` that a block of the script has written above the request isn't
worked out on the requested bars where the expression is only the call of a function that
reads nothing else: it is the chart's own value, on every bar of the chart, in the block and
below it, with lookahead and without it, also behind a second function, for another market
and where a line outside of every block writes the variable again behind the block. In a
loop that writes the variable each pass has its own value there, too (all recorded). So the
call of the function stands in the place of such a request
(`requested_lines.give_charts_values`). In a loop TradingView refuses a `var` that a
function reads, and a function beside a number (recorded); so does PineForge, as it does
any other function there (`PF-E3133`).
We haven't compared timeframes shorter than the chart's, nor such a call with gaps, a
currency or a count of bars.
Every other variable is the requested bar's for such a function, too, as if its name stood
in the request: a `var`, and one that no block above the request writes, but a line outside
of every block, a line below the request or another arm of its `if` or `switch`. So is all
that a function reads which reads one of each kind, the number of the bar beside such a
variable, or has several lines, what a function reads that stands beside another value in
the expression, as in `close + reads()`, and the past of a variable, such as `v[1]` in the
function (all recorded, with a number as the other value). In a block such a request runs
the lines above it there on each of its bars, as for a variable that it names (recorded).
What only another arm of an `if` or a `switch` writes never comes to a request, nor to one
in a function that an arm calls: both have the variable as it was above the block (recorded
with an `if`; `requested_lines._Ways.beside_an_arm`). Nor does it come to them through a
line ahead of the block that works something out of the variable, such as `before = total`,
in the hours behind it either. What a line above the request in its own arm writes, `before`
has with the next requested bar, since each of these bars runs that line
(`_Ways.behind_lines_above`). Where a loop around the request changes such a variable, nobody
has recorded it, and `before` has it as the rest of the script leaves it.
Nobody has recorded what TradingView does with a list or an object that a function of the
expression reads or that only another arm changes. Where a function makes the request and
its expression calls a second one, as in `reads() => v` and `asks() =>
request.security(syminfo.tickerid, "60", reads())`, TradingView has the chart's own value
there, too (recorded for a call below the line, in the block and in a loop), and PineForge
doesn't yet. In all of these the request has the variable as the rest of the script leaves
it. Where the line and the call stand in one block or loop, a warning names the variable
(`PF-W3020`, `requested_lines.changes_unseen`).
A request in a loop is refused where its expression itself reads what the loop gives or
what a line above it there changes, as on TradingView (`PF-E3130`,
`requested_lines.loop_names_in_requests`): a counter, a variable, a field, or what a list,
a map or a matrix holds (recorded for the first three and a list). That line can stand in
an arm of an `if` or a `switch` ahead of the request's own one, and a name that the loop
declares out of any of these is refused, too, also ahead of the change (both recorded).
`PF-W3021` warns of a request in a loop that takes the whole list or object which a line
above it changes, or where that line knows it by another name, and of an object that a
line below the request changes. No recording has it: the request has what the declaration
or an earlier bar has left there.
A request in a function sees the lines of the script above the call of that
function; one that is called below different lines has a copy for each such call
(`security_contexts._placed_requests`, `tests/test_request_at_its_line.py`). These
lines run in their order: after `twice = size * 2` and then `size := close`, a request for
`twice` has twice of what `size` was on the first of the two. An evaluator works such a line
out behind the change, so the request has lines of its own
(`requested_lines._worked_out_before_a_change`). So
what the rows below refuse or leave on the chart holds only for a request (for one inside another request see "Requests inside requests") that
can't have such lines: a loop around the request, or the way to a request in a function,
changes a variable, a list or an object of the script that it reads (a line below the request in such a loop doesn't count for a variable, as on TradingView);
it reads an earlier value of a
recorded series that is refused (the row "Recorded requests");
or a part of what it gives is an object that can't be
taken apart (below). A request that makes another one, and the one that it makes, get
such lines only where one of them needs those (`_needs_requested_lines` in
`codegen/requested_run.py`) or the script is refused without them: the outer expression
becomes a line that makes the inner request, and what that one asks for a line ahead of
it (`PayloadNames.nested` in `security_contexts.py`).
Any other request that such lines read is asked where they run, on the
requested bars (`tests/test_request_reads_another_request.py`), and a recorded
series by their close (the row "Recorded requests"). The objects that
these lines make and keep are the request's own, and the
chart gets a copy of a map or a matrix, as of a list (`tests/test_requested_objects.py`).
A request gives a list, a map, a matrix or a `chart.point` by itself as it gives
one in a tuple (`security_contexts.requested_whole`). A request that reads what a line
above it puts into a map or a matrix has lines of its own
(`requested_lines._reads_what_lines_fill`): the evaluator repeats such lines for an
array alone. Each request of a script can ask
for a map or a matrix that a function makes, fills and gives back, or for an object that
holds a list, a map or a matrix. Its lines take along what can be the same one under
another name: a statement names both, or objects that hold them, and does more than read
them (`requested_run._requested_ties`). Where such statements tie a map that the function
reads to one that an earlier request gave, as `either = parts` and `either := one` do,
the later request is refused (`PF-E3019`): ask for both in one request, as a tuple.
Two names of one list stay one list there until the requested bar ends
(`tests/test_security_chart_array_in_request.py`).

TradingView works the expression of a request out wherever its line runs: on the
chart, and in each request below it (recorded with two requests of one function,
192 of 192 bars). Where that changes a list or an object of the script, the
expression stands a second time, as an ordinary line: `pf_turn1 = <payload>`,
ahead of the line with the request (`requested_lines.write_chart_turns`). The chart
runs it, and so does each request below. The request itself sees only what stands
above the line of its own, so it runs the expression once on each of its bars.
Recorded on 24 December 2026, with 192 of 192 bars for each script:

- In a block the request's own line stands ahead of the whole statement and the second
  one in the block. So the request works its expression out on each of its bars, whether
  the bar comes to the block or not, and every pass of a loop has the one value of the
  requested bar. The chart works it out on the bars that come to the line, in a loop in
  every pass. An arm of `?:`, what stands behind `and` or `or`, all conditions of an `if`
  with its `else if` or of a `switch`, and the first value of a `var` are no blocks: the
  chart works them out on every bar, and the head of a loop once. A function runs where
  the bar comes to its call, there too.
- The requests that one line writes out are one row, whatever their timeframes and
  settings: each bar of each of them works out what all of them ask for, in the order of
  the line. A function that the line calls runs behind the row. Two calls in one line
  don't see each other, and no request sees what else its line does or what a call on
  the way to it is given. What its expression takes from there it works out itself, first
  and once.
- In a function and in a block a request also runs what other requests ask for in the
  lines above it, and in the condition of a block around it, on each of its bars. In a
  block, and in a function that every bar calls, it runs those lines as well that change
  what it reads (`requested_lines._Ways.shares`). Requests in two arms of an `if` don't
  see each other.
- Two declarations of a function that ask for the same in the same words have one
  request (`requested_lines._ask_once`), also as tuples, in a block of the function and
  inside a call that both write, such as `nz()`. Where one of them says more than the
  other, and in a block of the script, each has its own (recorded on 25 December 2026).

A function made for the request holds these lines (`security_contexts._RequestFunctions`).
A script that would be refused because a request changes a list or an object is translated
once more by one rule for each step of the way to the request, in a block, in a loop or in a
function: its bars run the lines above that step, with what the requests in them ask for, and
nothing else of the step (`PayloadNames.whole_way`, `requested_lines._Ways._misses_a_change`).
So a request sees the change of a line above it in its block, its loop or its function that
calls another function with such a request, or that holds one in a block of its own. The line
is taken without the request, which nobody reads there (`_RequestFunctions._without_requests`).
It sees what a function around the call changes itself, if every bar makes that call. Two calls
in one line of a loop both have the one value of the requested bar. And a request in the
expression gets a line of its own ahead of the statement (`requested_lines._ask_ahead`). With
another symbol and an empty timeframe the chart then asks for that market in its own timeframe,
as Pine's chart does: the run needs that feed as well. These ways to a request aren't recorded
one by one: each gives what the same requests give on lines of their own
(`tests/test_requested_objects.py`).

Where no line can stand for the request, it or the chart would miss a change without a word. So
the script is refused (PF-E3126), and the message names the list or the object: where a
function that makes the request gives a `var` its first value, since nobody has recorded when
TradingView works that out; where a bar can pass by the function that changes the thing itself,
or the call that does in the line above (`?:`, `and`, `or`); where a line above changes it by
what a request gave, or a loop there that holds a request has a `break` or a `continue`; where the
condition of a block around the request calls a function with such a request; where the request
in the expression changes something, too, or reads what the script changes there; and where the
lines can't run on the requested bars. If the expression can't be worked out for the request
either, that is said first (PF-E3016, PF-E3019, PF-E3054).

If each bar makes the list or the object anew, nothing in it outlives the bar: a request
with lines of its own takes from that of its own bars, the chart reads what its bar made,
and a warning names it (PF-W3018). The same warning stands where the chart's line in a
block would take the lines from another request (`__init__._generate_requested_lines`,
`requested_run.settle_chart_turns`, `tests/test_requested_objects.py`).

TradingView refuses a value of the strategy in any argument of a request, and a
function there that places an order (CE10059). PineForge refuses what is recorded,
for every `request.*` function (PF-E2120): `strategy.position_size`,
`strategy.equity` and `strategy.initial_capital` where they are written in the
argument, and `strategy.entry` and `strategy.order` in a function that it calls,
reported at the argument (`StrategyReads.refused_in` in
`codegen/request_sources.py`).

The position, the orders and the trades belong to the chart alone, so a request
that comes to one of them in another way has the chart's value. A warning names
each such value where it stands: in the request, in a function that it calls, or
in a line above it that leads to its value or decides whether that is written
(PF-W3014). Another order in a function that a request calls, such as
`strategy.close`, places nothing there, and a warning says so (PF-W3015;
`tests/test_chart_values_in_a_request.py`).

`request.security` gives an object of the script's own type: the request asks for
the object's fields, and the chart makes the object from them
(`request_objects.lower_requested_objects`). Where the expression is that type's
constructor, `R.new(high, low)`, the fields and the defaults of the fields left
out are the parts of a tuple. Where a variable, a function or a choice gives the
object, lines of the script make and keep it on the requested bars, and a function
made for the request reads its fields there. A field holds a number, a bool, a
text, a color or a `chart.point`, an array, a matrix or a map of them, a member of an
enum, an object with such fields, or an array of such objects. Of
such an array the request gives one list for each field of its objects, and the chart
puts them together again. So it does with an array of objects by itself or in a tuple,
where lines of the script or a function make it. Where the objects of a list hold an
array, a matrix or a map themselves, the values of all of them stand in one list, one
behind the other, and a number for each object tells how many are its own
(`request_objects._Collection`). A field that has `na` in place of an
array, a matrix or a map on the requested bar has it on the chart, too: a part of the
tuple tells whether the array is there (`request_objects.ListsCanBeNa`). Before the first value, on a bar that
`gaps_on` leaves empty, and where the requested bar has no object, the object is
`na` and its fields read `na` (a bool `false`, an array empty), as a tuple's parts
do; a field of any other `na` object stops the run. An object can be a part of a tuple,
also of one that a function gives. `request.security_lower_tf` gives a list of objects,
which the chart puts together from the lists of their fields; a finer bar without an
object has an `na` in it. Refused with the reason (`PF-E3131`,
`requested_run.settle_requested_objects`; most of `request.security_lower_tf` with
`PF-E2037`): a field of another kind, such as a drawing or a map of objects, an array of
objects by itself that can be `na`, an object of a type that holds itself, an object that a
variable, a function or a choice gives to a request that can't have lines of its own, and
`request.security_lower_tf` of objects that hold a point or a map with an enum's members
for keys (`tests/test_request_object_payload.py`). With `ignore_invalid_timeframe` the
array of objects is `na` where the timeframe is too large: a second request, for `true`,
tells that.

What the script writes into a field of such an object, or of an object inside it, stays
there until the request's next value, as on TradingView: a number that the chart raises by
one on each bar is 1, 2, 3 and 4 on the four bars of an hour (recorded on 25 December 2026,
499 of 499 hours for each of the two). A script that changes an object, a list, a map or a
matrix, or looks for a value in a list, keeps the object in a variable of the chart, and the
number of the request's value tells it when to make the next one
(`request_objects._Parts._keep`). No other script can tell the two apart, and there the
chart makes the object on each of its bars. With `gaps_on` only the bar with the new value
has the object, and an hour whose value is `na` has none (both recorded on the same day). A
line that can ask for several symbols or timeframes in turn, as in a loop, keeps one object
for each of them, as on TradingView. The
variable is a map then, and the request names the symbol and the timeframe of its bars for it.
An array of objects by itself stays in the same way: one of three objects into which the chart
puts one more on each bar has 4, 5, 6 and 7 on the four bars of an hour, and its second object
counts 1, 2, 3 and 4 there, as on TradingView. The request's next
value is a new array of new objects, also where the request itself keeps one from bar to bar.

An array out of `request.security` is `na` where the request has no value: ahead of the first
one, and with `gaps_on` on each bar without a new one, as on TradingView, for arrays of
numbers and of objects. The C++ holds an empty array there. Where the
script asks `na()` of such an array, by its name or another one, through a function or a
parameter, as a part of a tuple, as a field or of a bar before, the request is asked a second
time, for `true`, and the array is `na` where that has no value either
(`requested_arrays.tell_missing_arrays`, `tests/test_requested_arrays.py`). It can be read there
as an empty one all the same: the chart begins at its first bar here, and a script that reads
the array without asking runs on. We haven't recorded what TradingView does with such a script.
Not followed: a method of the script that asks, and an array that is made of another one, as by
`array.copy(id)`, where nothing in the script tells its type; `na()` is `false` there.

The width of an indentation is four columns for a tab and one for a space.
Complete mixed tab/space nested block prefixes open blocks by that width. A line
whose width is no multiple of four continues the logical line above it, behind a
tab as behind spaces: `n := 10` with `- 3` two columns deeper on the next line is
`n := 10 - 3` (`tests/test_mixed_block_indentation.py`). A block that a tab and
one to three spaces open keeps its earlier reading pending an additional
TradingView observation: its first line opens it, and the lines at the same width
stay in it. Skipped first-body widths and an operand behind a tab, below a line
that ends in an operator, keep theirs, too; they are not newly refused as part of
the nested-block correction.

Builtin `array.slice` opens the view gate, whatever it is taken from, also a name
whose type only a call of its function tells, a part of a tuple and a row in a loop
over a matrix. Only an array has a `slice` of its own, so every call of that name
counts that means no method of the script. The gate lowers the
script's array storage to typed handles:
shared backing plus half-open windows, with composed offsets for nested slices.
Element writes share bidirectionally; `array.copy` and history freezes detach.
A window is a first place and a length in the elements of its parent, as recorded on
TradingView. What it adds (`push`, `insert`, `unshift`, `concat`) comes into the
parent at the window's place, what it removes (`pop`, `shift`, `remove`, `clear`)
goes from there, and its length follows, as does that of a window it was cut from. A
change of the parent's size moves neither number, so the window then shows whatever
stands at its places. When the parent becomes shorter than the window's end, the
window has the places that are left, and the others again when the parent has grown.
An index still goes by the window's length, and so does `last`: at a place that the
parent has lost the run stops with `pine_array_error`, whose words name the index
and the size of the parent. The limit on the elements of an array counts those of
the parent
(`tests/test_array_window_sizes.py`). When a bar is calculated again, a `varip` array
keeps its elements where they are, so a window of it that is `varip` itself stays on
it. Slice-free scripts retain
their previous emitted C++. Slice scripts use eager identity-aware checkpoints
instead of per-variable array journal/history-cache proofs.

`line.all`, `box.all`, `label.all`, `linefill.all`, `polyline.all` and `table.all`
(`drawing_all.py`) are new arrays of the live handles, oldest first, made at each
reading, as `a.copy()` makes one; every road of an array takes them. Elements keep
their drawing type: setters/deletion reach the live arena, a change of the array
only that array. Searches of any array of these drawings compare handle ids, not
points. Direct `size`, `first`, `last`, `get` keep their live-read lowering and make
no array. A drawing or an array of drawings as the whole value of a request raises
PF-E2095, as do `sort`/`join`/`every`/`some` on an array of drawings or objects.
A polyline is a handle into an arena of its own (`_pf_polylines_`), with the
collection rule of lines; no function reads its points or looks back, so its record
holds none of them. `polyline.new` and `delete` evaluate their arguments once in
parameter order.
`tests/test_drawing_collections_alias.py` checks which forms are accepted and
that unrelated emitted C++ stays byte-identical to the base commit.
`tests/test_drawing_lists_as_arrays.py` runs the forms.

Each of the nine chart positions holds at most one table. `table.new` and
`table.set_position` displace the table already there. Moving a table keeps
its identity and its place in creation order. `table.clear` clears cells,
while `table.delete` removes the table. A saved handle to a deleted or
displaced table tests `na`, even in a snapshot. A request that determines
which tables stand can affect a later count or presence test. A script that
only displays cells needs no table storage. See `tests/test_table_list.py`.

Map namespace calls and receiver methods share named-slot argument binding:
positional arguments fill the leading slots, and keywords fill the parameters
with those names, including a functional receiver named `id`. Valid keyword
forms lower as their positional twins; unknown, duplicate, missing and excess
arguments keep the existing map diagnostics. Named receivers retain the map's
value and collection result types, including direct function returns.

Several functions or methods may have one name. A call means the definition
above it whose parameters its arguments fit, by number, keyword, type and
qualifier. Of several, one is out where another is at least as narrow for every
argument and narrower for one, by type (an `int` is narrower than a `float`, any
type than none) or by qualifier (a `simple` value is narrower than a `series`).
Of those that are left the first in the script is meant: `f(3)` takes
`f(simple float v)` written before `f(series int v)`. The word `na` has no type.
It goes to a number, a `string`, a `color` or a `bool`, where it is `false`,
before a collection, a drawing or an object, and to an `int` before a `float`;
no other two types compare for it. A parameter without a type takes every value,
and its function is worked out for what each call passes. One rule
(`function_overloads`) tells them apart for the script's functions, methods, and
what an imported library exports, with the types of `written_types` and the
qualifiers of `analyzer/qualifiers.py`. A call that no definition takes raises
PF-E2095 at its line; one that passes a value of unknown type to definitions of
unlike types raises PF-E5112. A parameter without a type that holds `na` goes to
a number first, and is refused like that where none takes one.
`tests/fixtures/tail_f_tv/overload_qualifiers` records the choice by qualifier: a
literal, an input and a declaration of an input call the `simple int`
definition, `bar_index % 5` and `minute(time)` the `series int` one
(`tests/test_call_means_one_definition.py`,
`tests/test_function_overload_resolution.py`).

A function whose parameters have no types gets a body for each kind of call, and
a list that it keeps from bar to bar has the type of its own call. But any other
variable that it keeps, or whose past it reads, has one type in all of them: a
text where every call gives it one. Where one call gives it a text and another
one a number, the number's place has no room for the text, and the declaration
raises PF-E2113 (`tests/test_types_of_each_call.py`). This is a limit of
PineForge's own.

A call of a script's own function or method gives each parameter one value. It is
refused at the call where a parameter without a default is left out (PF-E2025),
where a value is one too many (PF-E2026), where a name isn't a parameter's
(PF-E2027) and where a parameter is given twice (PF-E2024). A function that the
script never calls is left out if a call in it doesn't fit, and so is one that
calls it: TradingView runs the script as if it weren't there
(`_Meanings.misfits` in `function_overloads.py`,
`tests/test_own_call_arguments.py`). The constructor of a script's own type is
held to the fields of the type in the same way, with the same codes, as on
TradingView, and can leave out each of them. In a function that nothing calls it
gets a warning.

An array of a type that neither Pine nor the script has is refused, as on
TradingView: PF-E0050 at the word in a variable, a parameter or a field written
`array<foo> xs`, and PF-E5105 at the call `array.new<foo>()`
(`tests/test_undeclared_types.py`).

A plot is no number. It is refused where TradingView's refusal is recorded: two
plots compared by `==` (PF-E2066) and `na()` of a plot (PF-E2095), both CE10123,
and a plot as the first value of a float (PF-E2107, CE10173). A variable is a
plot if its first value is one. A function that nothing calls is left alone
(`_refused_plots` in `analyzer/silent_values.py`).

Four things are left out or held as zero without a stop, and each gets a warning
at its place (`analyzer/silent_values.py`, `tests/test_silent_values.py`): a plot
that is read as a number anywhere else and a line of `hline()` that is read as
one are 0 (PF-W2016), a value of
`Type.new` that no field takes, in a function that nothing calls, is not used
(PF-W2017), any other written type with such an unknown name, as in
`foo x = 1.0` or `foo[] xs`, is ignored (PF-W2018), and a color of a version 5
library that is not written in full is 0 where a script reads the parts of a
color (PF-W2019). The warnings change no value.

User functions and typed methods share a qualifier check after argument
binding. A proven stronger argument qualifier than an explicit `simple` or
`const` parameter raises PF-E2080 at the argument's first token. Qualifier
evidence follows lexical declarations, writes, helper calls and return tails;
unknown expressions keep their existing policy. Imported v5 definitions keep
their existing handling, and linked method return qualifiers stay unknown.
`array.from` keyword elements raise PF-E2082 at the value.
These checks change no accepted script's emission. The controls in
`tests/test_series_to_simple_parameter_refusal.py` compare complete C++ to
the pinned reference.

The `strategy.risk` rules (`allow_entry_in`, `max_cons_loss_days`,
`max_drawdown`, `max_intraday_filled_orders`, `max_intraday_loss` and
`max_position_size`) must be called at global scope. A call in a function,
method or other local block raises PF-E2097 at the start of the call, matching
TradingView's CE10188. A value that changes from bar to bar, such as a price or
a request, reports PF-E2080 at the value, as TradingView refuses it with
CE10123. A rule whose value takes a bar in another way begins at its line; every
other rule holds from the first bar on, wherever its line stands: the generated
run setup applies it too. A variable the script reassigns, a result of the
strategy such as `strategy.equity`, and a function that keeps a value from call
to call or acts (an order, a drawing, a message) take a bar. A
`request.security()` of a constant is that constant, whatever its symbol and
timeframe, and so is a part of a requested tuple of constants, as on
TradingView. Read anywhere else, a request has its value from the chart's first
bar on, as recorded, where it asks for a number, for a constant such as
`strategy.direction.long`, for a name at the script's top that stands for a
number or a text and that no other line writes, for a function that gives a
number (`seven() => 7`), or for a tuple of written numbers and such constants
(`_security_stated_value`). Recorded as waiting for the first requested bar are an
input, a sum with one in it and a name that an `if` could write. For any other
value that never changes nobody has recorded it: a tuple with a name in it, a text
or `true` in the request itself, a sum of two such names, `math.pi`, a function
that gives a text or a `syminfo` value. They wait as in earlier versions.
A word that Pine does not have, written or from
an input, is taken as TradingView takes it: `allow_entry_in` stops the run with
TradingView's sentence (RE10056), and a loss limit with such a type has no
effect.

In `//@version=6` scripts and libraries, user-defined type field defaults
containing a call or an authored variable reference raise PF-E2087 at the
default expression's first token, including within operators and ternaries.
So does the default of a parameter that is a variable of the script, as on
TradingView (CE10132), and the quotient of two written numbers, such as `5 / 2`,
as the default of a parameter or a field (CE10134;
`ValueBindings._check_defaults`, `tests/test_default_argument_names.py`). A
`const` variable, a call and any other calculation, such as `1 + 2`, keep their
existing handling as the default of a parameter, and so does every default of a
function that nothing calls.
V5 sources keep their earlier handling. Builtin members, builtin variables
(for example `close`) and other calculations over literals retain their existing
handling, and a default that reads a variable declared later keeps its
PF-E2075 refusal. Constructor arguments and local initializers are unaffected;
`tests/test_field_default_refusal.py` compares accepted controls' complete
C++ to the pinned reference.

A counted `for` whose end or step reads its own counter binds that name to
the counter, including over an outer variable, parameter, block binding or
enclosing counter, and regardless of later global declarations. The start is
evaluated outside that binding; the v6 step is read once with the counter at
its default 0. TradingView measurements establish that direction is fixed
from the start and the first end read at counter 0, then a counter-dependent
end is read again at the start counter before the first continuation test.
A first end that is missing makes a counter of whole numbers go down, as in
version 1.16.0 (not recorded).
Subsequent v6 end reads follow each increment before the next iteration.
An end with no read resolved to this loop's counter gets the additional read
before the first test only if working it out changes something, as `list.pop()`,
a function that counts its calls and `math.random` do. Recorded on TradingView
with functions that write a letter each: in `for k = a() to b() by c()` the three
run once in this order, then `b` runs ahead of every pass and once more behind
the last. What a request in the end asks for is worked out once for the loop, as
recorded there too. Chart and `request.security` helper loops share this
lowering, including
loop values and `break` / `continue`. A non-na v6 step <= 0 after conversion to
the counter's type stops the run with "'step' in loop must be greater than
zero". With an na step a loop makes one pass, and then its counter is na.
The float-counter route is v6 only: positive float evidence in the start,
or an unknown start with positive float evidence in the step, selects a float
counter. A division in a loop start keeps its fraction unless it is a constant
division with an exact integer result, which keeps the int route. The float-step
refusal follows TradingView's check type (a division of two ints is int).
A start whose value has positive int evidence
keeps an int counter and its existing step narrowing. The end of a v6 loop is
never cut, whatever the counter holds: `4 / 2 to 0.5` counts 2 and 1, as recorded
on TradingView for a `simple` and a `const` 2. An end that can have a fraction or be
infinite is held in a double and tested like that of a float counter (below). A loop
from an infinite start or to an infinite end, up or down, goes on until something in it
leaves it; the loop time limit stops one that nothing leaves. A v6 loop whose start
has positive int check evidence refuses a float-typed step at the step
expression (`PF-E2079`), with the hint "Use an int step or a float counter."
Without float evidence, counters keep their existing int route, unless the start
or the step can be infinite or have a fraction: then the counter is held in a
double and counts by the float route. A finite loop over whole numbers makes the
same passes on both routes, and one by an infinite step makes that of a float
counter. A start
that holds the fraction of a whole number, as a field, an element or a parameter
can, keeps it: `helper_param` is 10.5. What
a fraction of the step alone does is not recorded; it is kept, too.
v5 library bodies keep their int counters, for which the start, the step and the
end lose their fractions, and their existing step handling; an infinite start or end
is missing there, and such a loop makes no pass (not recorded). The counter
now wins over an outer same-named variable. A chart loop that can move its own
end is left out, as on TradingView, when nothing shown or traded reads what it
makes, through any chain of names, calls and collections, and a loop that is read
is stopped at once with the loop-time error when its end is affine in its own
counter and no `break` can end it. Other generated loops, including
data-dependent loops and loops in
functions, methods and `request.security` evaluators, use the
[loop watchdog](../PUBLIC_CONTRACT.md#python-functions). It stops an
overrun at an iteration sample; it cannot interrupt a single stuck iteration.

A float-counter loop accumulates its counter by repeated double addition.
TradingView's measured loop-end rule admits a counter whose excess beyond
the end, computed as one double subtraction in the loop's direction, is
at most `1e-10`. The named value `kTvFloatStepEnd` is emitted only
when a loop takes the float route or holds its end in a double. Measured on
TradingView: `1.0 to 1e-10 by 0.25` counts five iterations, `1.0 to 1.0001e-10
by 0.25` counts four. With a counter of whole numbers `0 to 1.15 * 100`, whose
end is 114.99999999999999, counts 116 and `3 to 5e-11` counts four. Also
measured at the 0.3 scale and at counter magnitudes of about 1, 1e3, 1e6 and
1e9; no magnitude-independent constant is claimed; not a constant TradingView
publishes.
A positive infinite step leaves the counter beyond the finite bound after
one iteration; the difference comparison needs no non-finite-step guard.

The measured entry-quantity probes in `tests/fixtures/for_counter_headers` include
`end_reads_counter` = 1, `end_reads_counter_other` = 3,
`step_reads_counter` = 15, `end_reads_outer_value` = 2,
`step_reads_outer_int` = 7, `a1_shadow_end_outer_int` = 3,
`a2_shadow_step_outer_int` = 15, `a3_shadow_step_parameter` = 15,
`b1_end_counter_later_global` = 3, `sec1_end_counter_in_security` = 3,
`z1_step_nonzero_start` = 15, `float_counter_float_step` = 5,
`float_counter_no_step` = 3, `float_counter_unit_step` = 15,
`int_counter_float_end` = 15, `first_end_read_start_two_down` = 1.1,
`first_end_read_start_two_up` = 1.1, `float_counter_value` = 2.5,
`float_counter_tenth_step_to_one` = 11, `fstep_a_param_start` = 1.05,
`fstep_b_body_local_start` = 1.07 and `fstep_c_array_bounds` = 1.03. The measured
`first_end_read_start_two_zero_entries` starts its accumulator at 0 and has
zero entries. Non-positive-step probes also measure no-trade stops.
The additional inexact-step probes and export hashes are recorded in
`tradingview_quantities.json`: `0.0 to 0.3 by 0.1` counts four iterations,
while `0.0 to 2999.9999999999 by 1000.0` counts three. These rows reject
end comparisons that lose the accumulated last iteration or round the end
up before comparing it. Additional recorded counts exercise the measured
end difference in both directions and at the measured counter magnitudes.
The counter has the type of its start wherever it is handed on: to a function
without types, `twice(x)`, which gives 5 as on TradingView, into an `array.from(x)`,
and in the header itself (`tests/test_float_counter_handed_on.py`). One that starts
at half an int is an int that holds the half.
A function without types is checked once for each way the script reaches it, as on
TradingView: for `f(x)` containing `for v = x to 1.0 by 0.25`, `f(0)` is refused with
PF-E2079 at the step (recorded: CE10106) and `f(0.0)` runs. A type is followed through
the calls of other functions, and a call in a function that nothing calls forbids
nothing. Where no call tells the type of the start, a positively float step selects a
float counter without changing the parameter's own type.
Block-local/enclosing-counter bindings, end bounds that change direction during
iteration and stops inside `request.security` have no TradingView tape.
Integer-counter controls are guarded
against previous generated C++ apart from the added step-stop statement.

Per-bar `request.security` timeframes can have a closed set by value:
`codegen/timeframe_values.py` unions selection arms through pure scalar
operators, exact integral string conversions, plain indexed `str.format`
and pure v6 helpers (including inlined libraries). Unknown values,
unproved formatting, persistent timeframe storage and writes keep PF-E3111.
`limits.py` names the inventory and deterministic work bounds. The authored
timeframe still runs at the call; each value has its own registered stream.
Existing literal/input/chart-period arms retain their emitter.
The requested expression's own scalar `var` state uses independent helper
series and once seeds per registered timeframe and helper call. Expanded
arms also admit helper-local `varip` on the historical requested-bar protocol:
new requested bars carry the prior value, repeated evaluations roll back.
Outside persistent bindings use the fixed request's mutable-global replay
independently per registered stream, including aliases and history. For one that
the replay cannot carry, those of a function around the request too, each stream
runs lines of its own; one that a loop around the request changes above it is refused
with PF-E3130.
A stateful expanded evaluator cannot fall back to a chart helper call;
conditional helper declarations and unsupported state types keep their gates.
Fixed requests retain their helper-local `varip` refusal.
A numerically int declaration with a fractional write uses float storage,
whichever operator writes it (`:=`, `/=`, `+=`) and with an explicit `int` hint
too. Its first value is one of the writes: `half = n / 2`, a copy of `half` and
`int x = matrix.avg(m)` over whole numbers keep their fraction
(`tests/test_first_value_with_a_fraction.py`). Reassignments and counters share
one numeric value query and its integral-division proofs. The step check retains
the hint or initializer's type, so a widened int still refuses a float step with
PF-E2079, and it still takes a method for an `int`. The check of an argument for
an `int` parameter retains a written hint. This covers
global, callable, block and loop-body declarations, whatever else has their
name. Elements of an `array<int>`, a map and a `matrix<int>`, `int` fields and
parameters, parts of a tuple, the number a `fixnan` goes back to and variables
that take a value from one of these keep a fraction as well
(`tests/test_fraction_in_a_whole_number_place.py`): whatever is divided, a
quotient that is no fixed whole number can have one (quirk 9 of the
[known codegen quirks](known-codegen-quirks.md)).
A write that gives a float to an int variable is refused with `PF-E2107`,
whichever operator writes it, as on TradingView (CE10173): see "Declared types"
below.
Call-site return inference honors the same widening annotation, including
callable-local `var` and `varip`; an `int` return must not narrow their double
storage.
`tests/test_float_reassignment.py` and the measured reassignment fixtures pin
storage, quantities and complete unchanged integer-control C++;
`tests/test_storage_by_declaration.py` gives one name to two variables.

`na` has no type. A declaration without one cannot begin with it (`PF-E2061`), a
function cannot end in it (`PF-E2111`), and a function's parameter without a type
cannot be given it (`PF-E2112`). For a declaration an `if` or a `switch` whose
every branch ends in `na` counts as `na`; `c ? na : na` does not, it is an int. A
bool takes neither of them (`PF-E2042` to `PF-E2044`, `PF-E2066`, `PF-E2069`).
All of this is as TradingView has it (`tests/test_untyped_na_declaration.py`,
`tests/test_bool_na_values.py`). Only an `na` that the script wrote counts
(`_only_na` in `analyzer/base.py`): the one that stands for a request without
data is never refused.

What TradingView does with these is not recorded, so they are accepted: a method
that ends in `na` and a function whose every branch does (as the condition of
`?:` both are refused, `PF-E2044`), a method's parameter without a type, a
parameter without a type that has a default value, a tuple that a method or a
choice gives, a function that is never called, a declaration with a qualifier,
such as `const x = na`, `c ? na : na` written to a bool field, and `na` as the
first value of `array.new_bool()` or `matrix.new<bool>()` and in `unshift`,
`insert` and `fill` of a list of bools. A number for a bool is in "Declared types"
and "Element types" below.

Registry builtins with verified keyword names
(`IntrinsicFunc.keyword_names_verified`) declare their complete keyword set
through their signature parameters. These names are validated before lowering
and again at the shared keyword merge; unknown names report PF-E2027 at the
keyword. In Pine v6, `when` on `strategy.entry`, `strategy.order`,
`strategy.exit`, `strategy.close`, `strategy.close_all`, `strategy.cancel`
or `strategy.cancel_all` instead reports PF-E2081: Pine v6 removed the
argument, so put the condition in an `if` statement around the call.
Other names and source versions keep the generic diagnostic.
Other records keep their existing binding policy. `math.pow`
declares `base, exponent`; both named forms emit the positional expression.
Argument ordering remains the separate PF-E2074 validation.

`signatures.py` is the one table of what a built-in call takes: the arguments
in their places, which of them are needed, how fixed a value must be where that
is known, and the range of a number.
`tests/test_one_table_of_arguments.py` compares it with TradingView's names
and places. Every call of `na()`, `nz()`, `fixnan()`, the
casts `int()`, `float()`, `bool()` and `string()`, `time()`, `time_close()`,
`timestamp()`, the calendar functions such as `hour()`, `max_bars_back()` and
`input()`, of `input.*`, `math.*`, `str.*`, `strategy.*`, `strategy.risk.*`,
`syminfo.*`, `ta.*` and `timeframe.*`, of `runtime.error`, of the functions that
only show something (`plot()` and the other plots, `fill()`, `hline()`,
`bgcolor()`, `barcolor()`, `alert()`, `alertcondition()`, `log.*`, `color.*`,
`label.*`, `line.*`, `linefill.*`, `box.*`, `table.*`, `polyline.*` and
`chart.point.*`), of `request.security`,
`request.security_lower_tf`, `request.currency_rate`, `request.economic`,
`request.quandl` and `request.seed`, and `strategy()` itself, must bind to that
table, also in a function that the script never calls.
A needed argument that is missing (CE10165), an argument too many (CE10115)
and a name that the function does not have (CE10120) report PF-E1088, where no
code above names the mistake. So `strategy.entry` and `strategy.order` have no
`qty_type`, and a request has no `adjustment`, `backadjustment` or
`settlement_as_close`: these belong to `ticker.new()`. A request takes all of
its other arguments. With `ignore_invalid_timeframe = true` the array of a
`request.security_lower_tf` is `na`, and the run goes on, where its timeframe is
larger than the chart's or, in another request's expression, than that
request's. Of two timeframes the one with the larger unit is the larger, and with
one unit the one with the larger count. The warning PF-W1557 names an argument
that a run does not act on: this one where the request gives several arrays, or
where only the run knows its value. Too large a timeframe stops the run then, as
without the argument. With
`calc_bars_count` a request reads only the last bars of its series. In a
`request.security` of the chart's own symbol and timeframe the number counts
for the whole script: it runs on that many of the chart's last bars, as on
TradingView. The timeframe can be
written in any way: `"15"` counts on a chart of 15 minutes. These requests start
with the first of those bars too, so an average inside one is missing at first.
Of several such numbers the largest counts. The script runs on the whole chart
when one of these requests gives no number or one that is missing or infinite,
when `strategy()` gives a larger
one, or when a request of the chart's symbol has a timeframe that is not known
before the first bar. A number of zero or less in a `request.security` stops the
run before its first bar (RE10001). The number in `strategy()` alone changes
nothing. `str.format` takes any number of values
behind its text. An argument means the same by place and by name: `int(x = v)` is
`int(v)`, and the choices of `input.timeframe`, `input.session` and
`input.enum` may stand in the third place. `input.int` and `input.float` have
one form with a range and one with choices; a call that names both is refused.
What a library of version 5 draws isn't asked: these functions had other
arguments then, and nothing of it moves a trade.

A value of another kind than the function asks for is refused with PF-E2095 at
the value, as TradingView refuses it (CE10123): in every order and
`strategy.risk` call, in the readings of `strategy.closedtrades` and
`strategy.opentrades`, for `calc_bars_count` of a request and in `timeframe.*`.
So `strategy.risk.allow_entry_in(strategy.short)` is refused: the rule wants
`strategy.direction.short`. A whole number goes where a float is wanted, and
`na` goes everywhere. A quotient of two whole numbers counts as whole and keeps
its fraction. A value whose kind can't be told is taken, such as the result of
a function of the script. Where one of Pine's own words is wanted, such a
result is refused too if it is no text. An indicator (`ta.*`) refuses a text
where it takes a number or a flag (`ta.sma(close, "a")`); any other wrong kind
is not checked there yet.

`str.tostring()` gives the title of a member of an enum, and an empty text for an
enum that is `na`. `str.format()` takes neither and is refused with PF-E2095, as
on TradingView (CE10122); `tests/test_enum_to_string_builds.py` holds both.

`strategy()` refuses a number outside the range of its setting, as TradingView
does. `pyramiding`, `slippage` and `backtest_fill_limits_assumption` go from 0
through 1000000 (CE10041; PF-E5103 for `slippage`, else PF-E1088).
`initial_capital`, `default_qty_value`, `commission_value`, `margin_long` and
`margin_short` are not negative (CE10039; PF-E5104 for the margins, else
PF-E1088). A setting that takes a whole number goes by the type of its value:
`2.0` reports PF-E1088 (CE10123), and `6 / 2` is 3. A written negative `qty`
of `strategy.entry` (PF-E2098), `strategy.order` or `strategy.close` is refused
too, and so is a written `qty_percent` of `strategy.exit` or `strategy.close`
outside 0 through 100.

`strategy.exit()` without a price is refused, as TradingView refuses it
(CE10042). PF-E2094 stands at the argument when exactly one of `trail_points`,
`trail_price` or `trail_offset` is given without `profit`, `loss`, `limit` or
`stop`, and PF-E2100 at the call in every other case. PF-E1046 stays in the
catalog and is no longer reported.

A text for `default_qty_type` or `commission_type` in `strategy()` counts when
it is the own text of one of the setting's constants, such as
`"cash_per_order"` for `strategy.cash`. Another constant text reports PF-E5110,
as TradingView refuses it with CE10036. So does a word that is no value of
`close_entries_rule` (`"FIFO"`, `"ANY"`) or of `format` (`"inherit"`, `"price"`,
`"volume"`, `"percent"`).

`oca_type` of `strategy.entry` and `strategy.order` may come from an input, but
it holds for the whole run: a text that changes from bar to bar reports PF-E2080
(CE10123). The words of `strategy.oca` are TradingView's, `NONE`,
`ONE_CANCEL_OTHERS` and `REDUCE_SIZE`; the plain `none`, `cancel` and `reduce`
are taken too. Another word stops the run on the first bar that makes the call,
with TradingView's sentence (RE10056). An empty text counts as a missing one,
which names no group.

An aggregate `var` initializer that reads a statement-computed value (directly,
through a user helper, or through another declaration-site `var`) runs at its
declaration under the existing once flag. An earlier reassignment or collection
mutation also requires that route. A history-read UDT opens its first slot with
the typed na handle, then updates that slot at the declaration. Independent
constructors and preamble-safe aliases retain their emission; `varip` takes it
too, and callable-local initialization keeps its existing path.
`tests/test_var_initializer_statement_order.py` pins the order, trades and
persistence against paired script controls.

Numeric `matrix.sum(id1, id2)` returns a detached matrix for either a matrix or numeric scalar RHS; its existing one-argument aggregate lowering is unchanged. Scalar `matrix.diff`/`matrix.mult` also return detached matrices. `matrix.concat(id1, id2)` adds the rows of `id2` below those of `id1` in `id1` itself and gives that matrix back, as recorded on TradingView; a third argument is refused. Elements of another type are refused with PF-E2115 in `matrix.concat`, `matrix.add_row`, `matrix.add_col`, `array.concat` and `map.put_all` ("Element types" below). Only whole numbers go among decimals, as recorded on TradingView: a `matrix<int>` below a `matrix<float>`, an `array<int>` as its row or its column, and one behind an `array<float>`. They become floats, and a missing one stays missing. From a `map<string, int>` to a `map<string, float>` the C++ has no way for them yet. A second value of `matrix.sum`, `diff`, `mult` or `kron`, a second array of `array.covariance` and a searched value of `array.binary_search*` that the C++ cannot calculate with get PF-E2095, as in `m.mult(names)` with a `matrix<string>`. A type that the analysis does not know refuses nothing (`tests/test_joined_elements.py`). `matrix.mult` by an array of numbers takes the array as a matrix of one column and returns a new array, one element per row. A product whose sizes do not fit stops the run, as on TradingView. Every function of a matrix of numbers takes a `matrix<int>` as it takes a `matrix<float>`, in both call forms and on any receiver (a name, a field, a call, an element): sums, differences, products and powers of whole numbers are whole, an inverse and the eigenvectors are floats (`matrix_overloads.matrix_result_spec`), and a matrix without numbers is refused. A variable initialized from namespace `array.concat` is refused with the existing unsupported-function diagnostic. Default/index-only matrix row/column insertion fills with element na; omitted submatrix bounds, sort column and array-fill end use the collection dimensions. `tests/test_matrix_arithmetic_overloads.py` compiles and runs these overloads against the paired runtime.

Keyword arguments of the matrix methods and of the checked array methods (`get`, `set`, `insert`, `remove`, `fill`, `slice`, `percentrank`, `first`, `last`, `pop`, `shift`, `sort`, `sort_indices`, `indexof`, `unshift`) bind to their own parameter slot (`CallVisitor._collection_arg_nodes`; the slots are `MATRIX_METHOD_KWARGS` and `CHECKED_ARRAY_METHOD_KWARGS`), never shifted left over a gap: a gap before a later argument takes the omitted optional parameter's default in place (`matrix.sort(m, order = order.descending)` sorts column 0 descending, `m.submatrix(to_column = 1)` keeps every row, `a.fill(7.0, index_to = 1)` fills from 0). A keyword that names no parameter, a parameter given twice (by position and by keyword) and a gap before a required parameter are refused with the diagnostics the namespace already reports for a call that does not bind (`matrix.<method>: wrong number of arguments`; for an array method its `unknown keyword argument`, `passed both positionally and by keyword` and `missing required argument`, the typed-method templates). A call without keywords, and an array method outside the checked table, keep their arguments as written. `tests/test_arrseg_review_fixes.py` pins each keyword form against its positional twin and runs the defaulted ones. `matrix.fill` with a range (`from_row`, `to_row`, `from_column`, `to_column`) fills the cells from its first row and column up to, but not including, its last ones, as on TradingView; an end that the call leaves out is the matrix's own. A row outside the matrix and a range without a row stop the run with TradingView's words (RE10075, RE10079). For columns the same words are derived from them, and so is the stop on a missing end (`tests/test_matrix_fill_range.py`). A defaulted `submatrix` evaluates its receiver once. An index-only `add_row` / `add_col` takes any numeric index (an input, a function's result, `math.min(...)`); an argument whose type the analysis cannot resolve is told from an array by its C++ type. A bound result of `array.concat` -- `c = array.concat(a, b)`, `c = a.concat(b)` on a variable declared an array and bound once, and the `:=` reassignments of both -- keeps the unsupported-function refusal; the statement form, `matrix.concat` and a user method named `concat` are unchanged. A matrix bound to a missing history (`b = m[20]`, then `b.get(0, 0)`) raises the recorded na-matrix text (RE10053), as the history itself does; one passed on to a function still raises the engine's text.

One table, `codegen/tables.py::_INDEX_RULES`, says what an array's call does
with an index that is missing or infinite, as recorded on TradingView. A
missing index starts the range of `fill` and `slice` at the first element or
ends it after the last one, and `insert` puts its value there. Such a range
starts at an element of the array, also where it has none itself: `a.slice(0, 0)`
and `a.fill(x)` stop the run when `a` is empty, as recorded
(`tests/test_array_bounds_insert_fill_slice.py`). `remove` takes
nothing away and gives `na`, `set` writes nothing, `percentrank` reads the
first element, and `get` gives `na` for a number. An infinite index stops the
run: in `get` and `set` with "Division by zero encountered in the 'index'
parameter of the 'array.get' function.", in the others with "In
'array.insert()' function. Index 2147483647 is out of bounds, array size is
3." An infinite row or column stops a matrix's call with the first of the two
sentences, which names `rows` for a column too, and `matrix.get` gives `na` at
a missing one. `tests/test_infinite_number_rows.py` runs each of these calls.
Without a recording, and as before: `get` of a text, a bool, a color, a drawing
or an object stops the run at a missing index, and `percentrank` of an empty
array gives `na` whatever its index is.

Of an array without elements `every` is `false`, as `some` is, and `sum`,
`avg`, `min` and `max` are `na`, as recorded on TradingView
(`tests/test_array_recorded_values.py`).

`pineforge_codegen.support_checker` is the gate. Its job is to fail
loudly **before** codegen so users never get a silently miscompiled
strategy. An error raises `CompileError` (carrying every diagnostic); the
warnings and notes of a script that transpiles (support checker, then analyzer and
codegen `ctx.diagnostics` -- the codegen appends through `_codegen_warning`)
come back as `transpile_full(...)["diagnostics"]` and in `transpile_json`'s
success envelope under `diagnostics`, in the error envelope's entry format.
A note (`Level.NOTE`, since 1.5.0, raised through `SupportChecker._note`) is nonfatal and
informational. PF-W1508 and its alias PF-W1509 describe calls skipped in a
backtest. PF-W1525 to PF-W1532 describe requests used only for display or
alerts. The catalog also keeps PF-W1505, which is no longer reported.
Other visual and display diagnostics, including PF-W1502, PF-W1506,
PF-W1507 and PF-W1552, remain warnings. A `PF-E` code is an error; a
`PF-W` code can be a warning or a note, so read its declared severity.

A string default or option of the checked settings is a constant text, worked
out however the script writes it: a literal, a builtin constant that is a text
(`size.small`, `strategy.cash`), or an expression of these. A constant of a type
of its own (`order.ascending`, `plot.style_line`) is no text, and a member that
no group has is no constant. A variable gives the text that it holds where the
call stands: its declaration's, or that of the last `:=` before the call when
every write to it stands beside the declaration. This applies to
`input.string`, `input.timeframe`, `input.symbol`, `input.session` and
`input.text_area`. A write in a branch, a loop or a function, a `var` that is
written after the call, and a value that only the run computes prove no text:
such a default is refused with PF-E5096 instead of becoming an empty
default. So is, with PF-E5117, every other default of a text that can change
from bar to bar, and such a default of `input.int`, `input.float`,
`input.price`, `input.bool`, `input.time` or a plain `input()` that is no
source (`_check_input_default`). One that holds for the whole run without being
a constant, such as `syminfo.ticker`, is taken, and so is a parameter of the
function around the input. The inputs that the script declares are read ahead of
its lines, so in their defaults what its line gives a variable stands for it
(`_value_ahead`). An option that cannot be proven keeps the rule below. An unknown
string default or option marks the
input `supported=false` and publishes no choices; its unavailable default is
empty. Transpile-time input manifests reuse that descriptor's `supported`
boolean and string defaults/options; source defaults/choices and enum choices
are explicit, while enum defaults retain their member-name spelling. A typed
number or bool input publishes its default, bounds and `options=[...]` numbers
where the descriptor's C++ is a plain literal
(`checked_settings._numeric_setting_value`: a sign, a named constant the
codegen inlined, a folded `timestamp("...")`); what the receipt computes at run
time stays unpublished and is named in `KNOWN_LIMITS` of
`tests/test_input_metadata_receipt.py`, which pins every other field of every
input against the compiled receipt. A representable string default survives an
unsupported option. Legacy getters/setters and generated strategy execution
stay unchanged.

Generated run stops use `codegen/run_stops.py`'s shims. Coded helpers receive
only compile-time request provenance and closed metadata words, never computed
symbols or the English as metadata.
`runtime.error` passes its message, given by place or by name, and
`str.tonumber` evaluates its argument outside the
numeric parser's narrow catches so a run stop propagates. Run wrappers preserve
an inner exception's code; a legacy setter's first failure latches its text and
`setting_rejected` identity for both batch and native execution.

Array-history wrappers implement the same `na_stop` / `history_stop` traits
as vectors: missing array or bound matrix references report
`pine_na_reference`, and historical mutation reports `pine_array_error`.
A legacy history-element assignment outside the array reports
`pine_array_error` with reason `index_out_of_bounds` and no method.
`array.sort`'s `order`
and `indexof` / `unshift`'s `value` keywords bind like their positional twins;
a missing array-template argument is a located wrong-argument refusal, not
an internal `IndexError`. `tests/test_arrseg_coded_run_stops.py` checks the
coded path, every nullable-array trait and native `run_json` envelopes.

A change must never make a script that transpiles and compiles today fail
to transpile. A lowering that produces a value different from TradingView on
TV-valid input is a defect: fix it with the correct lowering; never keep it
with a warning.

The one exception to this rule is a located refusal: a form PineForge cannot
yet lower correctly may be refused with an error that names its source
location, instead of being lowered with a wrong value.

This exception covers only constructs PineForge refuses today. A form that compiles today keeps compiling: if its lowering is approximate, that is recorded as a defect and fixed by the correct lowering. A wrong value is never kept behind a warning, and such a form is never newly refused as unproven. A located refusal is allowed only as a labelled temporary fallback for one exact proven shape, listed as a compile gap.

The emission invariant (`AGENTS.md#emission-invariant`) states this rule for every emission path. The notes in this file describe existing behavior: a documented approximation or unsupported fallback is an implementation gap, not an exception to the invariant.

A builtin constant is a value like any other: it may stand wherever a value of
its type may stand, in a variable, an array, a field, a parameter, a
comparison, an arm of a selection or an input's options, whether or not
PineForge draws what it describes. `builtin_constants.py` holds every constant
once, with its type and its value, and analysis, emission, the proofs of
constants and the settings read it there. Most constants are texts, and a
script prints the text that TradingView prints (`size.small` is `"small"`,
`xloc.bar_time` is `"bt"`, `earnings.actual` is `"earnings_actual"`).
`backadjustment.*`, `barmerge.*`, `dayofweek.*`, `display.*` and
`settlement_as_close.*` are whole numbers. `order.*`, `plot.style_*`,
`plot.linestyle_*`, `hline.style_*`, `scale.*` and `text.format_*` have types of
their own (`sort_order` for `order.*`): such a value can be held, passed and
compared with its own kind, and what stands for it at run time does not permit a
Pine string conversion. Two formats of a text can be added
(`text.format_bold + text.format_italic`). Typed slots and operator contracts
check that identity.
Colors, the numbers of `math` and the sizing constants of a strategy have
tables of their own. A member that no group has is refused with PF-E5105 where
the program reads it. A type or an enum of the script hides the constants of
its name.
`tests/test_constants_are_values.py` and `tests/test_builtin_style_values.py`
cover the value paths, named bindings and the types of their own, including
order arguments of collection sorting.

Input defaults use the input family's Pine type and qualifier contract.
A `const color` default that a variable holds supplies its
packed value to the getter and settings descriptor before `on_bar`; the
manifest reads that descriptor. `codegen/constant_values.py` resolves lexical
bindings on the support checker's AST, after `rename_block_locals`, using
the existing bounded scalar and color evaluators. As for a string default,
the variable gives what it holds where the call stands, and a value that only
the run can tell stays a compile gap. The proof applies in every statement
context, including function bodies and switch arms. Existing direct builders
keep their lowering and metadata unless their arguments read a variable;
those use the same packed proof. Static input initialization uses
`_render_input_value`, as statement reads and settings descriptors do, so
it cannot read an uninitialized carrier member in place of that proof.

If the required evidence and value checks are unavailable for a shape, the
existing located PF-E1006 is retained as a PineForge limitation and is listed
as a compile gap. A located refusal of a spelling TradingView rejects follows
its general grammar, type and qualifier rule.

`strategy.convert_to_account` multiplies by the host's account-currency rate
in effect at the bar timestamp; `strategy.convert_to_symbol` divides by it.
Equal currency codes need no conversion. Without a usable rate the strategy
call returns its input unchanged and the run records a warning once per call
site. A script that declares no currency for its account has the one of the
chart's symbol, also inside a request of another symbol. `request.currency_rate`
asks the engine for the rate of its two currencies, whichever they are; two
equal codes give 1. If `strategy()` names no account currency,
`strategy.account_currency` written as one of the two arguments names no
currency; a variable holds the chart's. If the run has no rate, the request
stops the run, or returns `na` with one warning a run when
`ignore_invalid_currency` is true. A skipped request evaluates none of its
arguments.

A `request.security` and a `request.security_lower_tf` can name a `currency`,
for the chart's own symbol and for any other. Each requested bar is converted
from the currency of its own symbol before the expression reads it, at the rate
in effect when that bar opens (`_pf_bar_in_currency`), so what the expression
keeps from bar to bar counts in that currency too. A time and a volume stay as
they are. The symbol's own currency, `currency.NONE` and an empty text change
nothing and need no rate. Heikin-Ashi candles are formed in the symbol's own
prices and converted then. A currency that only the run knows opens the request
where its line is reached, as such a symbol does (the row "Requests of other
symbols"), and each currency has bars, history and state of its own. Where the
run has no rate for a bar, the bar has no price: the run stops where a value
that can reach a trade is read, also on a later bar, whose value can rest on the
one without a price, and a value that is only drawn is `na`. Where the currency
or the symbol changes from bar to bar, a bar that asks for another one goes on:
only a read of the past asks for the rates of all that came so far
(`_pf_sec_rated_N`). A request of the
chart's own symbol in such a currency has no data where its expression cannot
run on bars opened during the run, and PF-W1557 names its `currency`
(`tests/test_request_currency.py`).

A script that grows past `expansion_limit` while it is converted is refused,
whatever it computes: PF-E0048 at the function whose calls multiply, PF-E0049
at the value whose reads do. The number is the parts of the syntax tree that
the passes copy or write again. The pass that does so asks for them first
(`TimeBudget.expand` in `limits.py`), and for a product at once; a new pass that
writes a part of the script again asks there too. Such a refusal is final: the
script is not converted a second time in another way, and the first answer of
an earlier try does not stand in for it (`tests/test_expansion_limit.py`).

The taxonomy:


| Bucket                           | What                                                                 |
| -------------------------------- | -------------------------------------------------------------------- |
| `NO_DATA_TICKER_FUNC` (warning)  | Ids of another type of chart, `ticker.{renko,kagi,linebreak,pointfigure,modify}`: PineForge has no bars for one. Where the id can reach a trade, the run stops where it is read, as a request of the row "Requests with no data" does. It is followed through the requests that take it: one of the chart's bars and the donor of `ticker.inherit` do not need it, and read it first (`external_requests._read_id_first`); one with a lowering of its own stops the run itself. Where the id is only drawn or only names what a drawn request asks for, its text is the function's name, which is no symbol, so that request gives `na`. A request registers the symbol that `ticker.inherit`/`ticker.standard` is given unchanged, `ticker.heikinashi` is allowed for the chart's own symbol. |
| `DIVERGENT_VARS` (warning)       | Built-in variables whose value can diverge from TV. `bar_index` and `last_bar_index` warn because they depend on the fed data window; `last_bar_index` lowers to the window's true final index. |
| `BARSTATE_APPROX_VARS` (warning) | Barstate flags PineForge approximates in batch mode.                 |
| `STRATEGY_UNSUPPORTED_PARAMS`    | Per-strategy.* call kwargs that codegen drops silently. Exit alert texts (`signatures.STRATEGY_EXIT_ALERT_TEXTS`) send no alert, but can affect the order. The engine asks for the texts during the exit call when needed. Expressions that can change state or stop the run are evaluated once in Pine parameter order, even without a position. A text that needs unavailable outside data or cannot be emitted stays out of the order: no script fails for an alert (`tests/test_exit_alert_texts.py`). |
| `SUPPORTED_*` frozensets         | Per-namespace whitelist of names codegen knows how to emit.          |
| `varip` declarations             | Lowered as `var` (a historical bar executes once), with its storage and first-run latch left out of the calc_on_order_fills rollback checkpoint: TradingView rolls `var` back before a fill's recalculation and leaves `varip` alone. `tests/test_e2e_varip_coof.py` replays TradingView tapes with calc_on_order_fills on and off (`tests/fixtures/popfix_tv`). Its first value is given once in a run, also where `calc_on_every_history_tick` calculates the first bar again: a `varip` that starts in the first-bar block of `on_source_bar` stands there under `_varip_initialized`, which the checkpoint leaves out too. Its past goes by bars in every calculation: `x[1]` is the last value of the bar before, and `_varip_bar`, left out as well, tells whether this bar has its slot already. An object of a declared type goes back with the bar, also one a `varip` holds: its fields read what they read when the bar opened. One made after that has nothing to go back to and stays as it is, so where a `varip` can hold an object the store keeps those of a calculation that is taken back, and the next collection frees the ones nothing holds (`tests/test_varip_first_value.py`). A live run with `calc_on_every_tick` takes a checkpoint for each price of a bar; what an earlier price has made is new to the bar all the same (`bar_goes_on` in the store). An older object in a `varip` array, map or matrix stays as it is too, with the lists in its fields, unless a `var` or `varip` variable holds the object itself (`varip_object_marks` in `codegen/object_memory.py`). A field declared `varip` keeps what was written to it, whatever holds its object: the record's checkpoint leaves it out (`tests/test_varip_fields.py`). A `request.security` helper-local `varip` is still refused. |
| `var` initializers | A `var` initializer runs once, in statement order, on the first bar that reaches its declaration. For example, `var float fc = close` inside a block saves the close of the first bar that enters the block. Its history reads `na` until then. For a `Series<T>` member, the first-bar preamble can supply the initial value only for a top-level constant, string literal, `na` or bar field (`_series_var_init_keeps_preamble`). Otherwise the preamble supplies `na` until the declaration runs. This lets the initializer read an object field (`var int signal = direction.neutral`), an earlier global (`var float first2 = b`), a function result including `ta.*`, an input override or the selected arm of a `switch` or `if` (`tests/test_e2e_cgint5_compositions.py`). `tests/test_e2e_series_var_init.py` replays TradingView's recordings in `tests/fixtures/silent_tv`, including an override and a block. |
| `request.security` helpers | A payload inlines the user functions and typed user methods it calls on the requested bar, under a builtin call too (`nz(f())`, `close.g()`, `nz(ta.sma(close, 3))`: the expression visitor that renders the builtin hands every user call, TA site, helper-bound name and requested-bar history back to `_build_security_expr`). The body can hold one statement or several: TradingView shows the requested bar's value for both, under a builtin, under an indicator and behind a condition (`tests/test_requested_function_lines.py`). A parameter stands for what its call gives it, also where that is a variable of the script called like the parameter (`_security_hands_on`). The evaluator writes the statements of a body ahead of the payload. Those of a call under a builtin that an evaluation can skip (a ternary arm, an `and`/`or` operand) stand at the call's own place, as a function run on the spot (`_security_at_its_place`), and so do those of a call with a clock of its own (`_security_sparse_call_prelude`): its state moves only on the requested bars that reach it. That holds for every kind of request alike: of the chart's symbol or another one, of Heikin-Ashi bars, of a lower timeframe, and with a timeframe worked out while the script runs (`tests/test_conditional_calls_in_every_request.py`). A TA site reached through several helper bindings gets one variant per binding, numbered (`_v0`, `_v1`, ...) by where each binding's value is written (`_security_variant_order_key`; the signature names nodes by `id()`, whose order is memory's; `tests/test_security_variant_order.py`). A helper called on its own result (`u(u(close))`) gets a variant per written call: the variant walk's recursion guard is keyed by the call, not the helper's name, which skipped the inner call as recursion and left it reading an undeclared base member (`tests/test_e2e_security_nested_helper_call.py`). A helper local's value is re-walked under the helper-name guard still (`_security_local_rewalks`): the evaluator reads the local's C++ variable, and entering the helper again there walked every earlier local once per read, 2**n walks over a chain of n locals. A call of a pure helper (one expression over its parameters, the requested bar's fields and literals, through operators and such calls) on arguments of that kind holds nothing a prepass collects, so the payload's walks stop at it; once its inlined text is 256 characters long its value is computed once where the evaluator opens (`_pf_shared_<N>_<k>`, `_security_share_pure_call`) and every reach with the same arguments reads it, where a diamond of such helpers inlined its leaf once per path (`tests/test_security_helper_diamond.py`). An array in a payload is made and read on the requested bar, whatever fills it: one written there, a function's own, and one of the script that only its declaration fills, which each evaluation makes once (`_pf_shared_<N>_<k>`, `_security_array_value`). A variable of the script that other lines write is worked out on the requested bars by the lines above the request, whatever stands around them: an `if`, a `for`, a `while` or a `switch` (`SecurityCallInfo.lines_above`; `tests/test_requested_lines_above_the_call.py`). What only a line below the request writes has its declared value there, as on TradingView, with a warning (PF-W2014). A request in a function counts every line above the call of that function, once, and none below it. Refused above the request are a `for ... in` loop that writes such a variable, a loop that holds a `ta.*` call itself or changes a map, a field or a drawing too, a loop or a `switch` that needs a `var`, a local's past, an indicator over a local or a tuple declaration of its own for it, and a loop whose passes step what a bar has one slot for (`stateful_loops`: a called function's `var` or the past of its local, or an indicator in it that counts every call or whose input can change from pass to pass). Of an array that other lines write, a `var` one or one made on every bar, a request keeps its own copy (`_security_copied_array`), and an open bar starts again from a `var` array as the last closed bar left it. Something beside the array that only the chart knows (`strategy.position_size`) leaves the array there. Not repeated (`_security_check_array_copies`) are a line that gives the array a second name, takes a slice of it, puts it in a field or hands it to a function of the script that does more than read it (`_security_array_uses`), one that writes it in a function or inside a block used as a value, a loop that a request can't repeat, a block that declares an array of its own, and a line that needs something only the chart knows. For a `var` array, and for one that is given again with `:=`, the first of them is refused; any other array of the script stays the chart's then, and also when it stands in a field, when an indicator or another repeated line needs something only the chart knows, or when the request stands in a function and a line below the function writes the array (`_complete_security_replays`, `_security_chart_arrays`; `tests/test_security_chart_array_in_request.py`). A payload's `bar_index` is the requested bar's, the count of requested bars before it (`_sec<N>_bar_index_`, advanced where the evaluator opens a requested slot; `bar_index[k]` k requested bars back, na before the first; `tests/test_e2e_security_bar_index.py`). A global the payload reads at an offset (`g[1]`) whose value is a user function's call or a numeric operator expression keeps its history on the requested clock: the value the payload reads as `g`, pushed once per completed requested bar where the evaluator closes (a helper inlines the read at each read of its parameter), and the payload lowers such a global once per evaluator (`g - g[1]` inlined the call at each read, which advanced its TA state once per read). The line of such a global runs on every requested bar, also on one whose arm, if branch or loop doesn't read its past, so the history holds every requested bar (`_security_history_sample`). The once-per-evaluator lowering holds within the block that emitted its locals: a later read outside a helper's if branch or loop lowers the call again, except that a call with state (a TA site, a `var`, a request, a user method) whose global the payload also reads with history on the requested clock is refused where two of its lowerings can run on one requested bar, since its state would advance twice a bar (one under a builtin keeps the chart's series and never counts, and the two arms of one if never run together). The builder refused the call's history ("helper call history is only supported in the payload itself") and indexed the operator expression's C++ scalar, which did not compile (`_security_global_history_value`). That history is a double (a bool's a bool), whose na reads na -- typed from the global's `int`, the first requested bar read `na<int>()` as -2147483648 and a 64-bit integer ("Epoch ints": `g = bar_index * 86400000`, or an epoch) wrapped -- and an integer slot of the evaluator (a helper's `int` local, an int tuple element) takes it narrowed na-preserving (quirk 9; an int reaching the chart's double still reads `na<int>()` as a number). A text that a user function gives, or an expression with such a call, keeps its history as a text (`tests/test_e2e_cgint7_compositions.py`). A `request.security` inside the payload runs on the requested bars too, one of Heikin-Ashi bars like any other (`useHA ? request.security(ticker.heikinashi(syminfo.tickerid), timeframe.period, close) : close`; the row "Requests inside requests"). An `int` / `float` cast whose argument reads a helper's parameter or local (a TA length `int(math.round(_len / 2.0))`) is the builder's own where the TA constructors are planned: the expression visitor rendered the name as an unknown variable. `tests/test_security_global_history.py` replays TradingView's tapes (`tests/fixtures/tail_a_tv`). A global under a builtin call (`nz(s)`) is re-evaluated on the requested bar as a bare payload global is, when the expression map holds it and it is neither replayed state nor a per-run value (`_security_fallback_owns_global`); a per-run value is written out there (`_security_writes_out`), since a request has its own of `timeframe.*` and of its symbol's facts, and the first requested bar can come before `on_bar` gives the variable the chart's; its history there (`nz(s[1])`) is the requested bars' too (`tests/test_e2e_security_global_under_builtin.py`), and so is that of a variable the evaluator replays (`nz(held[1])`), which leaves nothing beside it on the chart (`tests/test_requested_past_of_a_variable.py`). A call under a builtin, or a method's, that the evaluator refuses (a shape a bare payload refuses, a method with a non-scalar receiver or argument) keeps the chart call alone and warns with the reason (`_security_chart_call`): the evaluator is emitted again, with everything around that call on the requested bar (`_emit_security_evaluator_requested`). What stands around a call is still all or nothing: when a builtin call also reads something else on the chart's terms (a global it does not re-evaluate, history the builder does not own, `barstate.*`: `_security_root_chart_read`) beside a call the evaluator inlines, the evaluator leaves its calls on the chart and warns. A global that a top-level tuple declaration binds reads its element of the tuple, which is worked out once on each requested bar (`_security_global_tuple_element`). Its history holds every requested bar, under a builtin call too (`tests/test_e2e_security_payload_calls.py`). History of a helper call inside a helper body the payload inlines (`h() => nz(g()[1])`) is the requested bar's, where the payload reaches it once; one it reaches twice (`h() + h()`) is refused where it is lowered (`_collect_security_expr_hist_subscripts`; `tests/test_e2e_security_helper_body_history.py`). Where a builtin call stays on the chart's bar as a whole (`barstate.*` beside it), that history is the chart's: it warns, and a TA tuple's element is refused. In a function of several lines the history of a `ta.*` call or variable holds one value for each requested bar: it is worked out before the statement that reads it, whenever the statement's block runs, and a bar that skips the block keeps the value given last (`_security_marks_before`; `tests/test_history_on_requested_bars.py`). Refused there stay the history of a `ta.*` call that gives a tuple, that of a variable such as `ta.obv` in a block that can be skipped, and one inside an arm's block of an `if` or `switch` used as a value. An inlined helper's local takes `na` of its own type and narrows to int or bool through quirk 9's na-preserving cast. A helper body may hold declarations, tuple declarations (`[m, s, h] = ta.macd(...)`, a nested helper's tuple), assignments, if-branches and bare expression statements; a local holding a `switch` whose arms are single expressions lowers to their ternary chain, which evaluates only the arm its selector takes (`tests/test_e2e_security_helper_switch.py`: it rendered as `/* unknown */`, which did not compile); a `for` or `while` loop (with `break` / `continue`) runs on the requested bar: its counter is a local, `o[i]` reads the requested bar's open `i` requested bars back, and a `for` keeps Pine's direction, step magnitude and `to` refresh; a loop's body can hold a TA call, a TA variable (`ta.obv`), a `var`, a local read with history and a call of a function that keeps such state, with the values TradingView gives them: a written call has one state, a TA call or variable takes one sample per requested bar, the last pass's, except the few that count every call (`ta.valuewhen`, `ta.rising`, `ta.falling`, `ta.percentile_linear_interpolation`, `ta.percentile_nearest_rank`: `_TA_COUNTS_EVERY_CALL_CLASSES`), a `var` goes on from pass to pass, and a history holds one slot per requested bar, with the last pass's value (`tests/test_requested_loop_state.py`); a requested bar evaluated again starts from a copy of the state the bar before it left (`_security_loop_state`), and an evaluator whose loop keeps state has no lowering on the chart to fall back to: what needs one is refused; a function called in a loop needs a request of the chart's symbol on standard bars with a fixed timeframe, and a numeric argument for each parameter it reads with history; state in a loop's header, a `varip`, a `request.*` / `strategy.*` call and, with a timeframe computed at run time, any state in a loop are refused by name ("request.security helper loops cannot hold ..."; `tests/test_e2e_security_helper_loops.py`, `tests/fixtures/tail_e_tv`), and so is state reaching the loop through a name the lowering expands where it is read: a helper parameter's argument (`h(ta.sma(close, 3), n)` computed the SMA once per iteration, and so did a TA variable, `h(ta.accdist, n)`), or a user call or a `request.*` / `strategy.*` call in a global's declaration (`cs = sm(close)`), whose own TA sites are computed once, before the payload, and read freely; a name a loop statement declares is the loop's own in its block after its declaration (its initializer and a read after its block read the enclosing name); a `for` loop's counter and every other name of the helper follow the 64-bit rule as on the chart ("Epoch ints"; `tests/fixtures/cgint7_tv/cgint7_loop_products`); a `for ... in` loop, a `switch` statement and a block arm stay refused. A function can write into an array, a matrix or a map that it made itself with a call of `array.*`, `matrix.*` or `map.*` (`matrix.set(m, 0, 0, 4.0)`, `xs.push(close)`, `last = xs.pop()`), at its top, in an if-branch and in a loop: the collection is made anew each time the requested bar is worked out, and nothing outside the call sees it (`_security_own_writes`; `tests/test_requested_function_writes.py`). Refused stay a user function called as a statement, every other call made for its effect (a drawing, a table, an order, `log.*`, `alert`, `runtime.error`), and a write into a collection that is not the function's alone (a global one, an argument, a `var`, one with a second name, one that is given another value, returned or handed to a user function) or that stands beside a read of a collection the script keeps on the chart. A function with such a write outside its blocks is not left on the chart: where another call under a builtin (`nz(f())`) would keep the chart call, the script is refused with that reason. One whose writes all stand in blocks keeps the chart call there and warns, and so does a method. Helper `var` state (int, float, bool, color, string: strings in `_security_helper_series_str_`, whole numbers with 64 bits in `_security_helper_series_int_`; a color is held packed as its exact 32-bit ARGB value in the double series, `na` as NaN, and read back as `int64_t`) belongs to its call site and advances once per requested bar that reaches the call (in a loop, on every pass); its type is that of its own declaration, whatever a same-spelled name in another callable holds (`g() => n = days * 86400000` beside a helper's `var int n`; `_security_helper_series_type`, `tests/test_e2e_cgint6_compositions.py`). A helper tuple mixes int, float, bool, string and color elements, each stored in its own family: before the first requested value and on a `gaps_on` bar completing none, a bool element reads `false`, a numeric one and a color `na` and a string one empty; a string payload returns a `std::string` and a color an `int64_t` (`codegen/value_types.py::requested_value`). A TA history index that is a literal or a bar-invariant int over inputs stands as its value, also where a parameter of the function that holds the request names it and each call of that function passes the same value (`_security_index_expression`); any other number is worked out on the requested bar and its fraction cut off (`tests/test_security_ta_input_history_offset.py`), and an index that reads a block's local or a loop counter of the code around the request is refused; an input it or a helper's TA constructor argument reads is its getter, a never-reassigned `var` input's too (`_security_var_input_call`; `tests/test_e2e_security_var_input_length.py`), since `evaluate_security` can run before `on_bar` reads the inputs; a payload divides two ints as floats. A TA length chosen by comparing an `input.string` with its options (`mode == "A" ? 5 : 10`) is input-derived, on the chart and in a payload (string literals are spelled in `_arith_expr_to_str` and blanked out of the reset path's identifier scans). The evaluator's prologue orders its TA variants so each follows the variants its arguments read, all at the evaluator's top level (a later global's TA read by a helper's TA was computed inline and again, twice a bar; `_security_prologue_order` follows what each variant's arguments can reach, and learns the reads by building each variant's arguments once, every side effect undone, only where that graph has a cycle; `tests/test_security_price_history_and_later_globals.py`, `tests/fixtures/xsym_a2_tv`). `tests/test_e2e_security_*.py` replay eight TradingView tapes (`tests/fixtures/security2_tv`). A helper local a requested TA length reads is a value of each requested bar when it is a `var`, rebinds from its own value (`c += 1`, `c := c + 1`, or through another local: `b = a` then `a := b + 1`) or is reassigned in an if arm or a loop (a local declared there shadows it): every function whose length may change by bar (`ta.highest`, `ta.sma`, the row on lengths the constructor cannot take) reads it on every call, and any other `ta.*` is refused naming the local (TradingView refuses such a length for `ta.ema`). The planner bound each to one expression: `c += 1` to the literal 1 (a constant length), `c := c + 1` to an expression reading itself (Python recursed until its stack ran out); `tests/test_e2e_security_helper_var_length.py` replays TradingView's tape (`tests/fixtures/silent_tv`). |
| `request.security` contexts | A request's symbol and timeframe are registered before the first bar. When they reach it through helper parameters, `security_contexts.specialize_security_contexts` (between the support check and the analyzer) resolves them on every call path from the top level, each parameter read in its caller's scope, down to globals, inputs, literals and built-ins: one context on every path is annotated on the request, several copy each helper on the paths once per context (`h__pfctx1`, ...; a copy's locals and loop variables are renamed too, `v__pfctx1`, since the analyzer keeps one history buffer per callable local name), and a parameter carrying one is declared `string`. It used to register the chart's timeframe (`input_tf_`), silently. A request whose timeframe or symbol is a bare parameter bound at every call site to a global expression keeps the analyzer's call-site clones (`callsite_idx`), which register a literal as a literal and anything else, an input too, as that expression (an input used to register its default, so an override was ignored), and a symbol clone its call site's Heikin-Ashi flag; a helper whose calls all pass one context is emitted once and its calls name it (they named a `f_cs0` nothing emitted: `f(string sym) => request.security(sym, "60", close[1])` did not compile; `tests/test_security_single_context_helpers.py`). A timeframe of the chart's symbol that no path fixes, such as the variable of a loop, is read where the request's line is reached, if the script's declarations and calls prove it a text (`_comes_as_text`, `tests/test_computed_request_timeframe.py`). Any other context of the chart's symbol that no registration can compute (a number for a timeframe, such a text with `dynamic_requests = false`, an overloaded helper on the path, too many paths) is refused by name, and a request whose symbol need not be the chart's is opened where its line is reached then ("Requests of other symbols"); only a function or a method that no line of the script reaches still registers the chart timeframe. A parameter of the helper that the request's payload reads is part of the context too, resolved the same way with bar series and user calls allowed: the request is copied per value and each copy's payload reads the value in the parameter's place. The evaluator never bound one: `nr(_s, _tf, _e) => request.security(_s, _tf, _e[1], ...)` read a member nothing pushed (`na`), a bare `_e` was an unknown variable, and `f(3)` and `f(6)` shared one `ta.sma(close, len)` built from the first call's length. Only a value the builder lowers on the requested bars in the read's place is put in (`_Lowered`): chart series, `ta.*` and `math.*` calls, inputs (an untitled one titled with its declaration's key), `input.source` values and stable globals built from them, a global declared after the helper too when it is a number or a bool (the copy's read carries its binding, `GLOBAL_ANNOTATION`, where the analyzer binds none: it read the chart's value; the analyzer types the name a float, so a later string keeps its refusal); a history object is a bar or price series (`hl2` to `hlcc4` too), a `ta.*` call (inline or a global's value), an `input.source` value, an inline operator expression, or a global holding a numeric operator expression or a call of a user function the builder inlines whole (one definition whose body declares plain locals and ends in an expression over its parameters, bar series and literals, through operators, single-valued `ta.*`, `math.*`, `int` / `float` / `nz` and such calls: `_inlined_function`), such a call's global also as a value; where the read is no history object, the whole value may also be such a call itself, of a function declared ahead of the helper, or a bar or price series at an offset that differs from bar to bar; no global under a builtin rendered on the chart's terms. Any other value keeps its lowering, never a refusal, and a history read of such a parameter warns that it reads `na` (not in a helper nothing reaches). A length every top-level call passes one value keeps the analyzer's single evaluator; its call-site clones for differing timeframes built every clone from the first call's length. A history offset is read that way too as long as the evaluators can read every parameter; where one cannot (`close[n]` with an input, or a value that differs from bar to bar, passed for `n`: an unknown variable before), the pipeline runs once more and each offset a payload reads from a parameter takes the caller's value like any other read (`offsets_by_value`, `tests/test_request_in_method_payload.py`). Where the script would still be refused, or every call would share one lower timeframe array, the pipeline runs once more with a function made for each such payload: it holds the payload as it is written, and every function on the way to the request and the top level has one more, which hands on the arguments as they are written there (`_RequestFunctions`, `tests/test_requests_in_functions.py`). What the script gets without them stands if it can't be translated with them. A Heikin-Ashi symbol alias declared after the helper keeps its flag. A payload may read a local of the function or method that holds its request: the value of a local that is declared once, never written again and holds a number, bool, string, color or enum member is written in the place of the read, so it is evaluated on the requested bars (`_write_local_values`); that of a `ta.*` length only in the further run, since the first one follows the local to its value, one for every call of the function. For every other one, of a function or of a block of the script (a `var`, one that is written again or read with history, a part of a tuple, a list), a function made for the request holds the lines above the request that give the name its value, under names of their own (`_RequestFunctions._lines_around`), and the receipt keeps the expression as the script wrote it (`WRITTEN_PAYLOAD_ANNOTATION`). Refused at its place, by name, stays one whose lines make a request; where a script variable has that name too, the payload reads the script variable (a limit). Ahead of all this, `requested_lines.loop_names_in_requests` refuses what a loop around the request gives (the counter, what a `for ... in` takes out of its list), what a line of the loop above the request writes, what a line below that one declares out of it, and a field that a function called there writes into an object, where the expression itself reads it (PF-E3130, on TradingView CE10052). What a call in the loop hands to a request in its function counts as a part of the expression, and so does a variable of the script that this request reads. A variable that the loop writes only below the request has its value from ahead of the loop there, in every pass (recorded on 192 of 192 bars; `requested_lines._written_below`). Where only a function that the expression calls reads such a variable, TradingView gives it the chart's value in that pass (recorded on 192 of 192 bars); that is refused with PF-E3133 for a request that stands in the loop itself. No recording has these three, and they keep the answer that they had: a name of the pass that has its value from ahead of the change, a write in another arm of the `if` or the `switch` than the request, and a function that the loop calls and whose request calls such a function. The lines of the script above a call that lead to what the payload reads are part of its context too: where calls of the function stand below different ones, each has a copy of it (`_placed_requests`, `tests/test_request_at_its_line.py`). `tests/test_request_reads_function_locals.py`; `tests/test_security_contexts.py`; `tests/test_e2e_security_nested_contexts.py` replays TradingView's nested-helper tape (`tests/fixtures/xsym_tv`), `tests/test_security_payload_params.py` two payload-parameter tapes. |
| Candles of a request | A `request.security` or `request.security_lower_tf` reads the candles its id names: the Heikin-Ashi ones for `ticker.heikinashi(<chart sym>)` and for a `ticker.inherit` of such an id, else the plain ones. `ScriptIndex.candles` gathers what an id can name: each arm of a `?:`, an `if` or a `switch`, each value written to a name, each call's argument for a parameter. An id that can name either (`useHA ? ticker.heikinashi(id) : id`) gives the program both requests (`_add_heikinashi_requests`), and the read takes the one its id names there (`_security_by_candles`), so the choice can change from bar to bar, also beside a timeframe that moves. Such an id needs no context before the first bar: it isn't refused on a call path for being a series. `ticker.heikinashi(s)` gives TradingView's text, `={"inputs":{},"symbol":...,"type":"BarSetHeikenAshi@tv-basicstudies-60!"}`, so it isn't equal to `s`; the number behind the type's name is TradingView's of December 2026. In a request of Heikin-Ashi bars `syminfo.tickerid` is that text, too (`_ticker_id_here`), and an empty id stands for it. A request, `ticker.standard`, `syminfo.prefix` and `syminfo.ticker` take the symbol out of it (`codegen/heikinashi.py`). The engine forms the candles of a `request.security`, the program those of a `request.security_lower_tf`. The run stops, and never reads plain candles instead, where the candles named can't be had: for an expression that leaves anything on the chart's bar (the row "`request.security` helpers"), and for another symbol, whose feed holds plain candles only. A request whose id always names Heikin-Ashi candles keeps the approximation of the first case, with its warning (a limit). `tests/test_request_chosen_candles.py`. |
| Requests with no data | `request.financial` / `earnings` / `dividends` / `splits` / `footprint` (`NO_DATA_REQUEST_FUNC`), `request.economic` / `quandl` / `seed` (`ABSENT_REQUEST_FUNCS`, which no manifest records) and `request.security` on another symbol, whose value reaches display and alert sinks only or that read no recorded series or feed (the next rows), read data the engine does not load. `external_requests.TradeSlice` follows the value forward: one that reaches alerts, plots, tables and logs only -- through operators, na-safe built-ins, user functions and bindings, `var` too -- is lowered to na by `lower_no_data_requests` (between the support check and `security_contexts`; a helper's bool tuple becomes `[false, false]`) with the NOTE "value reaches only display/alert sinks; lowered to na; trades are unaffected" (`Level.NOTE`, PF-W1525 to PF-W1532, raised by the support checker's `_lower_no_data_request`). Every other one -- it can reach an order, `runtime.error`, a collection, a drawing, a method, a history offset or a `break`, or its arguments do anything but compute -- is a deferred refusal: it warns "no data is pinned for this request; the run stops with an error where its value is read" (the use named in the hint) and lowers to a value whose first READ stops the run with that request named. Binding it is no read: the reads of a declaration holding the whole request (its names never reassigned) stop the run, else evaluating the request does. TradingView never evaluates a `switch` arm its selector does not take (a default arm beside one stopping the script books its trades), and a script reading a request only in such an arm runs. TradingView's tapes of a strategy with an alerts-and-table watchlist and of the same strategy without it are byte for byte one tape on BINANCE:ETHUSDT.P 15 and a US-listed stock 15 (`tests/test_external_requests.py`, `tests/fixtures/xsym_tv`). A request in a function that the script never calls is noted the same way, and its arguments are held to its signature all the same (`tests/test_uncalled_requests.py`). `PF-W1556`, which said that such a function was left out, is retired: the code stays in the catalog and is no longer emitted. |
| Requests of other symbols | A `request.security` of another symbol whose value can reach a trade reads the feed a probe's requests manifest pins for it (`PINEFORGE_REQUESTS_ROOT`; the engine's instrument feeds, `FEED_LOWERING`), with the WARNING "another symbol's bars, read from the feed the requests manifest pins for it; with none installed, the run stops with an error where its value is read". `configure_security_evaluators()` registers it by its symbol string as the run computes it before the first bar -- a literal, an input's getter, the chart's `syminfo.*` strings and operators and ternaries over them (`ScriptIndex.registration_value`), or a helper's parameter resolved on every call path (`security_contexts` owns such a request whatever its timeframe, so three symbols at two timeframes through three helper levels are six contexts) -- and its `ignore_invalid_symbol` (na for a symbol whose facts say it is invalid; without it the run stops): on the chart when the string is the chart's (the one the manifest resolves it to, else the chart's ticker id or `syminfo.ticker`; an empty string is the chart's own, the literal `""` in any request and, where the script can compute it, at run time too), on the installed feed of (symbol, timeframe) otherwise, and not at all without one, when its reads stop the run as a deferred refusal does (`_pf_sec_missing_N`), never reading the chart. Its payload runs on that symbol's own bars: history, `ta.*` state, `bar_index`, `time_close` (the host's, the feed's close) and `syminfo.*` are the requested context's, and `ta.ema` there is SMA-seeded (na until `length` values) as TradingView's is; an int tuple element is held as an na-preserving double (a millisecond stamp overflows an int); under gaps_on a chart bar the feed hands nothing reads na and the context's history carries on. A symbol that can select the chart's or another symbol's (`useOther ? "TVC:DXY" : syminfo.tickerid`) registers the same way. Where only the run knows the symbol, the timeframe, the `ignore_invalid_symbol` or the `currency` on some call path (a series, a reassigned name, a method's parameter, a block's local, a text the script puts together), no context is registered: the request is opened where its line is reached (`OPENED_ANNOTATION`, `_runtime_request_N`), with the symbol, the timeframe and the currency that come on that bar. Each combination of them keeps bars, history and state of its own, and the chart's own symbol is one of the symbols that can come. A symbol without bars for that timeframe stops the run where the value is read, and a read of a past value asks for the bars of every symbol that came so far (`_pf_sec_missed_N`). A request whose symbol can be the chart's, and whose value is only drawn (`DRAWN_LOWERING`) or whose expression no other symbol's bars can serve (`CHART_LOWERING`), reads the chart where the symbol is the chart's; for another symbol it is `na` where it is only drawn, and stops the run where its value is read otherwise. As on TradingView, where it is recorded, a missing symbol is the chart's, like an empty one: with `var string sym = na` a request for `sym` has the chart's bars also before `sym` is given a symbol. In a drawn request the chart's symbol may be one among others that come out of a name, a function or an object's field; a field (`asked.symbol`) can be every value that the script gives it, in a `new()` or in a line that writes it. A call that hands its function another symbol, as a text or as an input that starts with one, gives `na` and runs no expression. If such a request can't be translated, it is `na` with its note, and the script still translates (`SPARE_ANNOTATION`). A request of another symbol inside another request's expression, or with one in its own, reads its feed like any other (the row "Requests inside requests"). One keeps the deferred refusal, with a warning that names the reason, if its expression asks for anything but `request.security` and `request.security_lower_tf`, if it asks for `request.footprint` inside another request's expression, or if it is opened during the run and its expression cannot run there (`OpenedRequests`). `ticker.inherit(from_tickerid, symbol)` names its symbol second (`ticker_symbol_arg`; it was read as the chart's). An id of `ticker.new` with a data setting of its own (`session`, `adjustment`, `backadjustment` or `settlement_as_close`, but for an `inherit`) asks for bars that no feed holds: a request of one has no data, for the chart's own pair too (`tests/test_e2e_ticker_new.py`). A `request.security_lower_tf` takes the same decision about its symbol: of another symbol whose value can reach a trade, it reads that symbol's feed, and only without a feed do its reads stop the run; one that can select the chart's, an input that starts empty included, follows the string the run computes, so an empty input reads the chart and does not stop the run. A tuple request whose names are reassigned stops where it is evaluated (the tuple emitter never visited it, and a missing feed read na). A payload that is `request.footprint(ticks, va)` (literal whole numbers) reads the feed's `fp_delta_<ticks>_<va>` column on the requested bar (`FOOTPRINT_COLUMN_ANNOTATION`), a feed without the column being missing data, the chart's own symbol too (the chart's bars carry no footprint: it read the chart, and na); a footprint value is its delta -- a declaration, or a parameter of a helper or a method, typed `footprint`, one holding the request or a helper's call returning it, a parameter a helper's or a method's call passes one to (a method's only where the script has no `delta` method of its own) -- so `fp.delta()` and `footprint.delta(fp)` read it (`read_footprint_deltas`: they did not compile) and every other `footprint.*` member is refused by name. TradingView's footprint delta can vary with the selected date range. Use the feed only for the window in which it was recorded. A `currency` converts the bars from that symbol's own currency (`tests/test_request_currency.py`). A `barmerge` constant is a value (on 1, off 0), held and compared (`var gapStrategy = gaps ? barmerge.gaps_on : barmerge.gaps_off`, `TradingView/Request/3`); `request.security` accepts simple `barmerge.gaps_*` values for `gaps` and simple `barmerge.lookahead_*` values for `lookahead`. They may come from an input, a persistent binding, a function or a method. A request registers the choice before the first bar when it can; otherwise it reads the choice where the call runs. Different choices keep separate bars and state. A series or a member of the other group is not a valid setting (`tests/fixtures/tail_f_tv/barmerge_values`). Synthetic strategies that ask for other symbols, on 15-minute and daily charts and some with lookahead_on or gaps_on, book TradingView's trades exactly, and single requested values agree bar for bar; those recordings are kept outside this repository. `tests/test_foreign_requests.py` replays the rules on generated bars, and `tests/test_request_symbol_by_bar.py` those of a symbol or a timeframe that changes from bar to bar. |
| Requests inside requests | A request in another request's expression, in a function it calls or a variable it reads too, runs on the bars of that request, as on TradingView. There `""` and `timeframe.period` are that request's timeframe, `""` and `syminfo.tickerid` its symbol with its candles, and `close[1]` its bar before; `syminfo.main_tickerid` and `timeframe.main_period` are the chart's everywhere. With `dynamic_requests = false` in `strategy()` TradingView evaluates each request on its own and hands the inner one's value on: there `""` and `timeframe.period` are the chart's timeframe, and `""` and `syminfo.tickerid` the chart's symbol with its candles, in every request (`_security_inherits`). TradingView's recordings show that for the timeframe, on the chart's symbol, and its page on other timeframes and data ("Nested requests") says it for both. Three forms are as with dynamic requests, since no recording shows them with `false`: an inner `request.security_lower_tf`, a timeframe variable that the script's lines write again, and an id that can name another symbol, such as `input.symbol("")`, but comes out empty in another symbol's request and then means that symbol. With dynamic requests, an inner request for `syminfo.tickerid` has Heikin-Ashi bars in a request of such bars, where one for `ticker.standard(syminfo.tickerid)` has the plain ones, and it reads the other symbol's feed in a request of another symbol. Without that feed the run stops where the value is read. An inner request is set up during the run, as one whose timeframe only the run finds, once for each kind of bars that it has there (`_instance_inner_requests` in `codegen/security.py`), and the chart keeps its own beside it where it makes the same request. A function can ask for two things and work the second one out from the first: the lines that a variable has its value from go along into the second request, with the first one in them (`_RequestFunctions` in `security_contexts.py`). They can't if a parameter or a variable of the function decides what the first one asks for, or if a loop around the second one changes the variable. A `var`, or a variable whose past is read, then has the chart's value, with the warning PF-W3017, and any other variable is refused (PF-E3113). The warning PF-W3016 names an inner request that is still the chart's: a variable holds it, the call that reads the variable takes a value that only the chart has, and the outer request can't have lines of its own. Such a one has to be written as a request of its own, outside the other one, with its symbol and timeframe. With `dynamic_requests = false` the chart is where TradingView evaluates it, and no warning comes. If a loop around the outer request, or around the call of its function, changes the variable, the script is refused (PF-E3134): TradingView has one value there in every pass, worked out on the requested bar, and the chart's is another one. An object that a request gives is refused where a request of other bars reads it from a variable. Where only the script's own lines can work out what one of the two asks for, such as the past of a matrix, both have such lines (`PayloadNames.nested`). `tests/test_request_inside_request.py`, `tests/test_request_reads_another_request.py`. |
| Recorded requests | A `request.earnings` / `dividends` / `splits` / `financial` whose value can reach a trade reads the series TradingView returned per chart bar, which the requests manifest records (`chart_open_ms,value`, every bar TradingView answered non-na) under `<fn>|<symbol>|<field-or-id>|<period-or->|gaps_<on|off>|lookahead_<on|off>` (`RECORDED_LOWERING`, the workflow's `formatRecordedKey`): TradingView's report-time and fiscal-period logic is recorded, not modelled. The key's symbol is the string the run passes (`syminfo.tickerid` is the chart's symbol, as the record names it), its other parts constants of the call: the `earnings.*` / `dividends.*` / `splits.*` field (default `actual` / `gross` / `denominator`), a literal financial id and period (`FQ`, `FY`, `FH`, `TTM`), `barmerge.*` gaps and lookahead (default off; `request.financial` has none). `_pf_recorded(key, _pf_rec_missing_N)` reads the value recorded for the chart bar's open time, na where there is none, and sets the request's flag from the key computed where the request is evaluated, which its reads test (a key re-rendered at a read, in a helper, read the helper's names), with the WARNING "TradingView's values per chart bar, read from the series the requests manifest records under ...". A key nobody installed reads na where the request is bound and stops the run where it is read, as a deferred refusal does; where TradingView answers na throughout (fundamentals of a crypto chart, an arm the script never takes) the record is a header alone, which reads na and runs. A spelling no key names -- a field or id that is not a constant of the grammar, a `currency` -- keeps the deferred refusal. So does a request inside `request.security`, written there or in a helper its expression calls, whose earlier value is read there (`_past_is_read`): but for `request.dividends`, only that of a variable is recorded. Else such a request, or a `request.currency_rate`, is worked out in `request.security` on the requested bars like any other value, whether the expression has it itself, in a helper or in a variable of the script: `_pf_recorded_by_close` gives a requested bar the last value recorded for a chart bar that opens before it closes, or, where the recorded request itself has gaps, that opens in it; a rate is the one in effect when it opens; and `base[1]` is the value one requested bar before (`_security_told_at_close`). What such a request is given, its symbol or its currencies, is worked out on the requested bars too, and what stands beside the request in the expression stays there (`_security_looked_up_value`). The lines that a request takes along ask the series as its expression does (`_recorded_value_expr`). Where only the script's own lines know the symbol, as one out of a map, the request gets such lines. For one that can't have them the last chart bar tells it, and a requested bar that comes before those lines first run has the value `na`, never another symbol's (`_security_waits_for_lines`). Where the whole expression falls back to the chart's bar, a symbol that a variable holds for the whole run is still written out (`_security_fixed_names`). With lookahead in `request.security`, with gaps in the variable's own request, in `request.security_lower_tf` and in a request inside another one no chart bar tells that value. For `request.dividends` TradingView's answers there are recorded, and the past is that of the requested bar before as well. For the others they are not: their past is refused (PF-E3125), whether a variable holds the request or the expression asks for the rate itself (`_security_untold_past`), also for a request that could have lines of its own (`_reads_refused_past`). So is, but for gaps alone, the past of a calculation or a function in which such a request has a part (`_security_untold_part`). A request that is opened during the run, as in a loop over timeframes, gets such lines for the past of the others. A synthetic strategy that trades after earnings books TradingView's trades exactly on stocks from recorded answers, which are kept outside this repository; `tests/test_recorded_requests.py` checks the keys and the replay on generated records. |
| Switch arms | The support checker visits every arm of a `switch` -- its condition and its block -- as it visits an `if`'s, and judges a form there as it judges it in a line of its own. What it refuses elsewhere it refuses in every arm, with the same diagnostic, whether or not the arm is ever taken; what it takes elsewhere (a request of another symbol, a request in another currency) gets the same lowering in an arm. A call that only the running script can judge stops the run when its arm is taken, not before (`tests/test_refusals_in_every_arm.py`). A function without data (the rows `NO_DATA_TICKER_FUNC` and "Requests with no data") is refused in no arm and nowhere else (`tests/test_arm_calls_without_a_value.py`). |
| Block locals | Every declaration of the script's top level, direct or in a top-level block, is held in the class member of its name. One in a block whose type that member cannot hold (a string beside a number, a collection or an object beside another type) gets a name of its own, with every read of it in its block (`k__pfblk1`): Pine scopes it to its block. One whose history is read gets one too where another declaration has its name (`k__pfhist1`, `analyzer/callable_history_names.py`), so its history holds its own values only; so does a `var`, a collection, an object or another type over the script's own declaration of its name, which keeps the member; so does each declaration below another block's, a tuple's element or a loop's variable of its name (`separate_namesakes`). That history goes by the chart's bars: a bar that skips the block shows the value given last, as in a function (`codegen/marked_calls.py`, `tests/test_variable_history_by_bars.py`). `CodeGen.block_locals_needing_names` names the former and `transpile()` runs once more (`block_locals`), also where a read of the shared name was refused. This lets a counter `k = 0` and a string `k = array.get(names, i)` in separate blocks keep their own types. A later declaration cannot change how `b = k * 10` reads the counter. Numbers and bools share one member (`tests/fixtures/tail_f_tv/block_local_types.pine`). |
| Declared types | A value is held against the type that the script declares for its place: a variable at its first value or later, a field in `new()` or written later, a parameter of the script's own function or method, a default. `operators.REFUSED_VALUES` holds the pairs of a place and a type with the values that TradingView refuses there. Each one is recorded, and `tests/test_declared_types.py` plays them all; a pair that gets a recording gets its word there and its row in the test. Every other value is taken as in 1.16.0, unless no C++ can hold it (`operators.is_refused_value`): a text for a number, a list or a drawing for a number or a text, and a number for a text as an argument, a default or the first value of a variable inside a function or a block. Assigned to a text that is there already, a number becomes one character. The codes: `PF-E2107` at the statement of a variable or a field (TradingView CE10173 and CE10083), `PF-E2095` at an argument (CE10123), `PF-E2073` for a float given to an int parameter, `PF-E2045` for a decimal literal in an int declaration, `PF-E2093` for a default, `PF-E2063` for a bool beside a float in the blocks of an `if` that gives a declaration its first value (CE10235; a `switch` refuses every pair of kinds) and `PF-E2066` for the two in `?:`. A name without a type word has the type of its first value. The types decide, not how a value is stored: the quotient of two ints is an int and keeps its fraction, for an int parameter too, a loop's counter has the type of its start, and `syminfo.pricescale` is an int (`Analyzer._proven_operand_type`, `loop_types.pine_type_query`). A value whose type is not proven where it stands is taken. The elements of a collection have a rule of their own, below. A version 5 library keeps the casts of its version (`tests/test_declared_scalar_assignments.py`, `tests/test_float_written_to_an_int.py`). |
| Element types | What goes into an array, a matrix or a map has the type of its elements. So has a value that is looked for there, and a map's key has the type of its keys. TradingView asks for that type (CE10123): recorded are an array in place of an element (`tests/test_array_history.py`), 1.5 pushed into an array of ints, a number as the first value of an array and of a matrix of bools, and a matrix of floats joined to one of ints, and the other pairs of types follow from the same rule. Only an int goes in as another type, a float (`Analyzer._check_element_types`; `operators.is_refused_value` for the place "element"). So whole numbers go among decimals also as a whole array, a row, a column or a matrix, which is recorded, too, but not from map to map. The calls are `array.push`, `unshift`, `insert`, `set`, `fill`, `concat`, `includes`, `indexof` and `lastindexof`, `matrix.set`, `fill`, `concat`, `add_row` and `add_col`, `map.put`, `get`, `contains`, `remove` and `put_all`, and `array.new<T>()` and `matrix.new<T>()` with a first value. A variable, a field and a parameter declared with a list take no list of other elements either. A binary search takes any number. The codes: `PF-E2095` for one value, `PF-E2115` for a row, a column or a second collection, and those of declared types for a list. The types decide here, too: the quotient of two ints is an int and keeps its half in each of these calls. `na` goes in, but for the refusals of a bool's `na` above. A list of ints that only the operators know as one can hold floats (`Analyzer._proven_operand_type`). A value or a list whose type is not proven is taken: C++ turns it into the type of the elements, a decimal loses its fraction there, and a missing one stays missing. In a version 5 library a number still stands for a bool. A call checks the body of its function with the types that it gives, one level down (`tests/test_element_types.py`, `tests/test_joined_elements.py`). |
| Collections as a whole | An array, a matrix or a map goes into a variable, a field or a parameter as it is, and C++ turns none into one of another type. So PineForge refuses one that has another type in the C++ than its place: an `array<int>` where `array<float>` is declared, a matrix or the values of a map in the same way, and a collection of another kind, such as a matrix where an array is declared. TradingView asks for the declared type, too (CE10173): recorded is a matrix of ints where a matrix of floats is declared, and the other pairs of types follow from the same rule. The codes: `PF-E2117` for a variable at its first value or later and for a field in `new()` or written later, also for one value of a `?:`, an `if` or a `switch` (`_refuse_stored_collection` in `codegen/types.py`), `PF-E2095` for an argument of the script's own function or method, and `PF-E5051` for a matrix as a later value. What has the type of the place in the C++ is stored: a new array in a declaration is made with the declared elements (`array<float> x = array.from(1, 2)`), an array of whole numbers with a half in it is held as decimals, and so is what `abs()`, `standardize()`, `eigenvalues()`, `eigenvectors()`, `inv()` and `pinv()` give. TradingView types these by the elements they are made of. So where one made of whole numbers goes into a place for whole numbers, the arrays, matrices and maps of whole numbers in the script are held as decimals, too (`_plan_index_int_reads`). A variable that has the type of its new matrix, array or map in the C++, though another kind is declared, is read as what it holds (`_declared_collection`; `tests/test_collections_of_another_type.py`). |
| Array arguments | A callee's array parameter is `std::vector<T>&`: Pine arrays are references, and a callee's change to a variable's or a field's array reaches the caller. A fresh array -- a matrix row or column, `array.copy` / `from` / `new*`, `str.split`, a function's new array -- is a C++ temporary, which no `T&` takes: the call is staged (`_ordered_user_call_expr`) so it binds to a named forwarding reference, and the callee's changes stay in it, as TradingView's do (`thequantscience/XGBoostMini/1` passes `matrix.row(X, i)` to a method; `visit_call._binds_fresh_array_to_reference`). A user function's array that a variable may hold (it returns its argument, a field or a global) and a selection of a held and a fresh array are passed as the array itself, as TradingView passes them, inside a request too: the copy that C++ makes on the way is one more name of the array ("Names of an array"; `tests/test_returned_array_identity.py`, `tests/fixtures/tail_f_tv/array_ref_args` / `array_ref_fresh`). The array of a request is a temporary, too, where the chart doesn't read it in the member that holds it (another symbol, a timeframe that the run finds), and so is what `array.concat` gives for an array without a name (`visit_call._array_arg_kind`). Any other argument keeps the lowering it had (a variable, a field, `na`, a request's array in its member). In a request a function reads the array, matrix or map it was given whatever its parameter is called, through functions in between too: one of the requested bars, or one of the script (`security._security_given`; `tests/test_requested_collection_values.py`). |
| Names of an array | A variable, a parameter, a field of an object and a function's result hold an array by its name, as on TradingView: after `b = a` a push through one of them is read through both. When the bar ends the names part: from the next bar on each variable and each field that lives on has an array of its own (TradingView's tape `tests/fixtures/silent2_tv/cgs2_udt_array_fields`). C++ copies a vector where Pine gives a name, so `codegen/array_names.py` looks for a change of an array that such a copy would miss, through functions, loops and branches. The arrays of a script that has one know their names (`codegen/array_slice.py`): a copy made while a bar runs shares the elements, and the first use on a later bar parts them. A bar that is calculated several times is still one bar: a `varip`, and an object that one holds, keep their names from each calculation to the next (`_PFArrayBar::again`), and what goes back to the bar's opening has the elements of that time for itself (`tests/test_varip_first_value.py`). Every other script keeps its C++. A request holds the array that it gives until its next value, as recorded on TradingView: what the script pushes into it on one bar of the chart is there on the next one, until a later requested bar brings a new array. `request.security_lower_tf` brings new arrays with every bar of the chart, and a request whose symbol or timeframe only the run knows gives a copy at every reading. The past of an array is a copy that nothing changes; an offset that the script works out gives the array itself on a bar where it is 0 (`tests/test_array_names.py`). |
| Int products | A whole number of TradingView is a double: every sum, difference and product is rounded to 53 bits, and none ends at 64. Recorded with three generators of random numbers, `seed := (seed * 1103515245 + 12345) % 2147483648` among them, whose remainder is that of the rounded number; 2^62 * 4 is 18446744073709552000, and 9007199254740993 equals the number before it. Below 2^53 a double and a whole number of C++ are equal. So an integer `+ - *` that is known to stay below that is worked out in 32 or in 64 bits ("Epoch ints"), and any other one as a double (`types._int_operation_is_double`), whoever made the operands -- a variable, a parameter, a function's result, a field, an element of an array, a loop's variable -- and whether a `%` or `/` reads it or not (`tests/test_whole_number_width.py`). What it is stored in is a double too (quirk 9 of the [known codegen quirks](known-codegen-quirks.md)), and its Pine type stays `int`. `int()` of a float ends at 2^63, as recorded; made of constants alone it doesn't, and `int(1e19)` is 10000000000000000000 (`constant_places`). The Park-Miller step `(s * 48271) % 2147483647` stays below 2^53 (`tests/fixtures/tail_f_tv/int_product` reads 2076553157 on the sixth bar). A `request.security` payload follows the same rule (`tests/test_e2e_cgint7_compositions.py`, `tests/fixtures/cgint7_tv/cgint7_int_products`). A literal tree is folded as before (see "Epoch ints"); an int emitted as a double (`math.round`) keeps its product. |
| `time()` / `time_close()` offsets | A `bars_back` / `timeframe_bars_back` that is not a literal 0 (`time("", "", -1)` is the next bar's open) reads another bar's time through the host's `pine_time_offset` (the pair must build together): `bars_back` chart bars back, or forward when negative, then the `timeframe` bar holding that chart bar, stepped `timeframe_bars_back` of its own bars, a future bar included, as TradingView reads it (`visit_call._time_offset_call`, which binds the three overloads by their argument types, `_bind_time_call`; `tests/test_time_bar_offsets.py`, tapes `tests/fixtures/tail_e_tv/te_time_bb_chart` / `te_time_bb_tf`). Inside a request the call stands on the requested bar: `bars_back` steps over the request's own bars, and an empty `timeframe` is the requested one. It was refused (the engine had no API for another bar's time), and before that reached the C++ as the timezone string. The variable `time_close` is the host's end of the bar that is read, in a request the requested bar's (`tables.SECURITY_BAR_FIELD_EXPRS`): a week or month ends with the last session in it, as on TradingView, and not where the next one opens (`tests/test_requested_closing_time.py`). |
| Version directive                | The first line holding only `//`, `@version`, `=` and ASCII digits, with optional spaces, tabs or form feeds around each, anywhere in the script (inside a multiline string too), lines ending at `\r\n`, `\r` or `\n` -- TradingView's rule on 46 probes (`tests/test_version_directive.py`). `@Version`, `///`, trailing text, code or other comment text before it on the line, a vertical tab or no-break space, `6.0` or a carriage return inside it make it no directive. Code/comment CRLF and CR line endings are normalized before pragma extraction, lexing and parsing (`tests/test_line_endings.py`). The lexer still refuses a form feed before `//` as an unexpected character. Only v6 is supported. |
| Library imports | `import <user>/<name>/<version> [as <alias>]` parses into a user, library name, version and optional alias. An import whose alias -- else the library's name -- is one of Pine's own namespaces (`support_checker.BUILTIN_NAMESPACE_MEMBERS`), while every member the script names through it, in a call, a read or a type, is that namespace's built-in, is a no-op: compiling `import TradingView/ta/7` on TradingView links no library when only built-in `ta.*` names are called, and links it for a library-only name (`ta.dema`). Every other import is refused, naming it, unless its library's source is at hand: `transpile(..., libraries={"user/name/version": source})`, or with `libraries=None` `$PINEFORGE_PINE_LIBRARIES` (case-wide `libraries.json` + `<user>/<name>/<version>.pine`) through the script's OWN manifest `$PINEFORGE_REQUESTS_ROOT/<slug>/requests.json` (`pine_libraries`). When `transpile()` receives only the source text, it looks for a single manifest whose `probe.strategySha256` matches the source. It tries LF, CRLF and CR line endings because `read_text()` normalizes them. If no manifest matches or several do, the script cannot use a library from the shared directory. An import the manifest does not pin, a missing source, a sha mismatch or a non-open library is refused by name; with neither the argument nor the variable the refusal is today's (`tests/test_pine_libraries.py`). A resolved library is inlined before the support check (`library_inline`), so its code meets every rule the script's does: only the exports the script reaches and what they reach (transitively, through the library's own imports) enter the program, and library example code (plots, inputs) never does; every inlined top-level name, local and parameter gets a module-qualified name, and a keyword argument follows its parameter; `alias.f(...)`, `alias.T.new(...)`, `alias.E.member`, `alias.C` and `alias.T` in a type resolve into the library; an exported method keeps its name (methods bind by receiver type) and `alias.m(recv, ...)` is `recv.m(...)`; an alias equal to a built-in namespace (`ta`, `array`, `chart`, ...) reads the built-in member when one exists, else the library's, in a script and in a library that imports another; when a script names built-in members alone, the library's methods still bind if its source is at hand; an inlined function is a user function, so its state is per call site. A library keeps its own `//@version`: a v5 library is lowered by v5's rules, in its functions, in a line outside them and in a field's default (`library_v5.V5_RULES` gives every change the migration guide to v6 lists a disposition): two const ints divide as ints, rounded toward zero, and a parameter without a type is what its call passes, so a function whose division hangs on one is written once for consts and once for the rest; `and` / `or` evaluate both operands; a `for` end is fixed before the first iteration; `color.red` / `teal` / `yellow` keep their v5 values; `timeframe.period` reads `D` / `W` / `M` on a 1D / 1W / 1M chart, where v6 reads `1D` / `1W` / `1M` whichever way the chart or the request was spelled (`tests/test_period_text.py`); a negative index to `array.get` / `set` / `insert` / `remove` stops the run; `[]` on a literal, a built-in constant or a type's field reads the history of an expression that gives the value; a reassigned variable as a `ta.*` / `math.sum` length stands for its first value, if that is a const; of several keyword arguments of one name the first counts; `request.*()` runs as in v6; a bool can be na: it reads false where a bool is asked for, in the caller too, and every variable, parameter, function's result, item of a tuple and field of an object that a look at one reaches (`na()`, `nz()`, `fixnan()`, `==`, `!=`, `string()`, `str.tostring`, `str.format`, `log.*`) holds 1, 0 or na (`library_v5.carry_missing_bools`, `tests/test_library_v5_values.py`). What v5 reads differently and PineForge does not implement is refused naming the library: such a look at a bool in a collection, and `[]` on a field that holds a collection (`tests/test_library_v5.py`; `tests/test_e2e_library_v5.py` checks TradingView's trade lists for `tests/fixtures/xsym_lib_tv/xc_v5_lib.pine` on 15-minute and daily charts; `tests/test_e2e_color_tapes.py` checks every named color in the v5 strategy `color-v5-eth15` through a synthetic v5 library: a `//@version=5` script itself is refused, so a v5 library is the only v5 code the transpiler lowers). An import the script never uses links nothing (TradingView prunes it) and is dropped. A function that a library defines several times (`TradingView/Request/3` overloads `cryptoDerivativeMetric` with `simple string` and `series string` parameters) is told apart by the rule for the script's own definitions, above: the inliner brings in every definition that takes as many arguments and the same keywords, each later one under a name of its own (`Request_v3__cryptoDerivativeMetric_2`), and `function_overloads` takes out again what no call means, so that it refuses nothing; a keyword argument binds by the parameter's name as the library spells it, whichever function the inliner renamed first (a library's own `f(n = 2)` read `f`'s default once `f` was processed) (`tests/test_tail_f_rules.py`, `tests/test_call_means_one_definition.py`). A method of the script comes before a library's for the same receiver type. An unexported member and an alias equal to a script name are refused by name (`tests/test_library_inline.py`; `tests/test_e2e_library_inline.py`: a script importing the synthetic `pftest/Signals/1` books as the same code written in). A v5 library can return a color whose transparency rounds differently: `color.t` can read 91 in the engine where TradingView records 90. An import that only names built-in functions leaves the script's trades intact (`tests/test_import_builtin_namespace.py`, `tests/fixtures/xsym_tv`). |
| TF literal validation            | A timeframe is a whole number of minutes, 1 or more, or one of `S`, `D`, `W` and `M` with or without such a number before it: there is no hour letter. Any other fixed text, written in the call, held by a constant, joined from constants or passed to a helper, is refused in the words TradingView stops the run with where every run makes the call: as the `timeframe` of `request.security` / `request.security_lower_tf` (PF-E1098), in `time()`, `time_close()` and `timeframe.change()` (PF-E1099) and in `timeframe.in_seconds()` (PF-E1100). An empty string still registers the chart's timeframe. A run can pass by a call behind a branch, a loop or a short-circuited operand, and it can use another text than an input's default or the one in a ternary, `if` or `switch` arm: these are not refused, and the run that uses the text stops in the same words (at `timeframe.in_seconds()` by `timeframe_seconds_cpp` in `codegen/timeframe_from_seconds.py`, elsewhere by the engine). A request with such a text behind a branch registers nothing before the first bar. A request in a function nothing calls is not checked: it registers the chart's timeframe. Every timeframe the C++ spells is escaped (`tests/test_security_tf_literal.py`, `tests/test_security_tf_strings.py`). |
| `ta.vwap` anchor                 | Omitted-anchor VWAP and its band form keep `ta::VWAP` / `ta::VWAPBands` exactly. Every explicit scalar or band anchor, including `timeframe.change("1D")` / `("D")`, is passed per bar to the TA1 anchored VWAP shim. TradingView tapes for both a mid-session and a day-boundary start show the explicit daily form is `na` until the first day change, while omitted-anchor VWAP is finite from bar 0. |
| Input titles (codegen)           | `_check_input_titles` refuses a title that is not a compile-time string constant (TradingView: `title (const string)`) before generation; explicit titles supply override keys, with later duplicates normalized as below. |
| Input keys (codegen)             | `input_keys.assign_input_keys` reserves all provable authored titles, then assigns later explicit duplicate titles `<title>#<n>` in declaration order, starting at 2 and taking the next ordinal whose key is neither an authored title nor already assigned, before request copying and TA spelling. The first title and every untitled fallback keep their keys. `_check_input_keys` warns only about remaining collisions involving untitled fallbacks. |
| Parser syntax                    | A `ParseError` at top level or inside a block raises a located `CompileError` instead of discarding tokens. Adjacent expressions on one line (`x = 1 2`, `s = "a" "b"`) are rejected at the second token. A `switch` arm written on its `=>` line is a comma statement list, as a block's line is: TradingView runs the statements left to right and the arm's value is the last one's, a declaration's or an assignment's too (`=> runtime.error(...), ""`, the open `TradingView/Request/3` and `TradingView/LibraryCOT/5`; `parser._parse_arm_line`). A lone expression arm is the node it always was, and a call before the next arm's `=>` is never a function definition (`tests/test_tail_f_rules.py`; `tests/test_e2e_tail_f_tapes.py` replays TradingView's tapes, `tests/fixtures/tail_f_tv`, a script and `pftest/ArmLine/1` alike). |
| Bare `ta.tr`                    | The variable equals `ta.tr(false)`: it is `na` when the previous close is `na`, including bar 0. The explicit `ta.tr(true)` and `ta.atr` paths retain their own first-bar behavior. TradingView does the same on its first bar; `tests/test_e2e_bare_ta_tr.py` compares the emitted bar traces and trades with `ta.tr(false)`. |
| `ta.*` call arguments            | `_check_ta_arguments` binds every `ta.*` call to TradingView's signature (`signatures.TA_FUNCTIONS`: TradingView's parameter names, e.g. `series` for `ta.alma` / `bb` / `bbw` / `cmo` / `kc` / `kcw`, and required/optional split) and refuses what TradingView rejects: an unknown keyword, an argument too many, one given twice or a missing required one -- each used to be dropped, shifted into the next constructor slot or passed to a `compute()` that does not exist. `ta.vwap()` with no argument reads as the bare property, as it always has. |
| `ta.*` TA1 arguments | The TA1 engine computes `ta.alma` `floor`, `ta.kc` / `ta.kcw` `useTrueRange`, explicit `ta.vwap` anchors, and `ta.pivot_point_levels` `anchor` / `developing` exactly. Only omitted-anchor VWAP keeps `ta::VWAP` / `ta::VWAPBands`; every explicit anchor, including `timeframe.change("1D"|"D")`, uses `ta::AnchoredVWAP` / `ta::AnchoredVWAPBands`. The pivot free function remains only for literal/aliased `anchor=true, developing=false`; every other spelling uses `ta::PivotPointLevels`. |
| Indicators in a loop | On the chart, a call or variable of `ta.*`, or `math.sum`, that a loop can run more than once on a bar takes one sample for the bar, the last call's: each pass starts again from what the bar before left. So the loop leaves the value of the same call written once outside it with the last pass's input, as on TradingView. A length that changes from pass to pass is each pass's own (the row on lengths the constructor cannot take). This covers a call written in a loop and one in a function or method that a loop reaches through the script's calls. A `for` reads its start, its step and its list once, on entry: a call written there is not in that loop. The first call on a bar runs the class's `compute()` and notes the bar in a marker beside the member (`_pf_ta_bar...`); every later call on that bar runs `recompute()` (`_ta_step_cpp`). Six functions count every call, as a `var` does; TradingView's values are recorded for them too: `ta.valuewhen`, `ta.rising`, `ta.falling`, `ta.percentile_linear_interpolation`, `ta.percentile_nearest_rank` (`_TA_COUNTS_EVERY_CALL_CLASSES`) and `fixnan`. A call that no loop reaches keeps its C++. A loop in a requested function follows the same rule (the `request.security` helpers row). See `tests/test_ta_loop_one_sample_per_bar.py` and `tests/test_ta_sma_one_sample_per_bar.py`. |
| `timeframe.change` | Each place of `timeframe.change(tf)` keeps the time of the bar it saw last. It is true exactly when this bar is in another period than that one. The very first call answers false, on whatever bar it is. So a call behind a condition also notices a period that began on a bar that skipped it. A function called from several places keeps one time for each. In a request the bars are the requested ones. The time stands in a member of the class (`_pf_period_<n>`); a requested call that runs on every requested bar has none and compares with the requested bar before, which is the one it saw last. Several passes of a loop, or a recalculation, on one bar get the same answer. TradingView's answers at 18 places over 1400 bars are in `tests/test_timeframe_change_last_bar.py`. |
| When an indicator moves | On the chart, a call of `ta.*`, or of `math.sum`, moves when it is reached, wherever it is written: behind `and`, `or` or `?:`, in a block, in a function, in a loop. Its sums, averages, counters and windows take one value for each bar that reaches it (for the passes of a loop, see the row on loops). `source[i]` goes by the chart's bars, and a bar that skipped the call shows the value given last. The C++ names the same class and takes the same step at every place, and only a call that every bar reaches once can be worked out before the run. A call with a history mark is a variable of its block. `ta.obv`, `ta.accdist`, `ta.nvi`, `ta.pvi`, `ta.pvt`, `ta.wad`, `ta.wvad`, `ta.iii` and the variable `ta.vwap` are no calls: they move on every bar, wherever the script reads them. Only `ta.accdist` and `ta.vwap` in a function go on with the function's own calls. The scripts in `tests/fixtures/call_memory` work this out, and the check sums beside them stand for the right answers. See [known codegen quirks, items 13 and 15](known-codegen-quirks.md), `tests/test_indicator_places.py` and `tests/test_marked_calls.py`. |
| `ta.*` lengths the constructor cannot take | A length (or `ta.supertrend` factor) that is neither a compile-time constant nor an input/timeframe expression the runtime reset re-reads is lowered by its Pine qualifier (dynamic-length fixtures; engine adapters in `pineforge/source/pine_ta_length.hpp`). A simple length holds one value for the run, because no part of it takes a bar, however the script makes it: a syminfo preset, `str.*`, `nz`, a script function of any number of lines, a selection, an element of a tuple, a script-level `var` that nothing writes again (`analyzer/qualifiers.py::fixed_value_parts`, which also decides whether a `strategy.risk` rule holds from the first bar). It is worked out once, when the run is set up (`_emit_run_setup`), by calling the script's own function, and the constant-length class takes it in the first-use reset and the precalculated route: TradingView answers a simple length exactly as the constant. A `request.security` copy works the value out in its own reset, where `timeframe.*` is the request's (`_security_fixed_ctor_arg`). The resets of the chart and of every request run once, together, in the context whose bar comes first. So none of them works out an argument that reads the symbol (`syminfo.*`, `math.round_to_mintick`; `_ta_reads_the_symbol`): the chart's is worked out when the run is set up, and a requested copy's on its own first call, where the symbol is the request's. A block's or a function's own local stands for its value, whether an expression, a function, an `if`, a `switch` or a tuple of these makes it (`analyzer/call_handlers.py::_local_length_defs`); a `var`, a local that is written again and one that a loop, a method or a function's tuple makes count as series. A name counts only where it reads the top-level declaration; a value declared `series` is series, and a script-level `var` that holds a float literal is not asked. A call takes the length that its own line reads, also where a line below writes again the name that the length is, is made from (`n + 1`, or a name declared as that) or gets through a function's caller. A literal known at that line sizes the object. Any other length that is the same on every bar is read on the call's first execution (`pineforge::source::FirstCallBound<class>`, the length checked by `simple_ta_length`), and one that changes is a series length. A `request.security` copy does the same on the requested bar, where the name's declaration is the only line above the request that writes it. Where another line above writes it too, or the request stands in a function, the evaluator has no value of the request's line: a length that isn't a literal there is refused with `PF-E3107`, a flag with `PF-E3106`. One gap is left: a request in a function takes the last value of a name that its length is only made from, or that the function's caller hands over (`tests/test_length_at_its_line.py`). The length of `ta.change`, the occurrence of `ta.valuewhen` and the strengths of a pivot count from zero: a zero computes as the written one does, and a missing number or one below zero answers `na`. `ta.supertrend` passes factor and atrPeriod on the call and reads them once (`pineforge::source::PineSupertrend`: TradingView compiles a series factor but uses the first execution's). A constant or input factor and atrPeriod keep the constructor, the first-use reset and the precalculated route on `pineforge::source::PineFixedSupertrend`, which makes the same check on the call's first execution: a factor of zero or less, or an atrPeriod of zero or less, stops the run at the call with TradingView's invalid-argument text (`tests/test_supertrend_fixed_arguments.py`). A constant or input length of `ta.rma`, `ta.sma`, `ta.rsi`, `ta.atr`, `ta.hma`, `ta.vwma`, `ta.mfi`, `ta.highest`, `ta.lowest`, `ta.highestbars`, `ta.lowestbars`, `ta.range`, `ta.stoch`, `ta.wpr`, `ta.linreg`, `ta.percentrank`, `math.sum`, `ta.alma`, `ta.stdev`, `ta.variance`, `ta.percentile_nearest_rank` or `ta.percentile_linear_interpolation`, and both lengths of `ta.dmi`, keep the constructor, the first-use reset and the precalculated route on the engine's checked fixed-length types (`pineforge::source::PineFixedRma`, `PineFixedSma`, `PineFixedRsi`, `PineFixedAtr`, `PineFixedHma`, `PineFixedVwma`, `PineFixedMfi`, `PineFixedHighest`, `PineFixedLowest`, `PineFixedHighestBars`, `PineFixedLowestBars`, `PineFixedRange`, `PineFixedStoch`, `PineFixedWpr`, `PineFixedLinreg`, `PineFixedPercentrank`, `PineFixedMathSum`, `PineFixedAlma`, `PineFixedStdev`, `PineFixedVariance`, `PineFixedPercentileNearest`, `PineFixedPercentileLinear`, `PineFixedDmi`; a simple length takes the same type). Each makes the check of `simple_ta_length` on the call's first execution and then is the type it wraps, the engine's class of the call or, for `ta.vwma`, `ta.mfi` and `ta.dmi`, `PineVwma`, `PineMfi` and `PineDmiReference`: a length of zero or less stops the run at the call with TradingView's invalid-argument text for that call, where it used to compute (`tests/test_ta_fixed_length_checks.py`). Both percentiles check the percentage as well, on every call: one outside 0 to 100 stops the run. Fifteen functions have no checked type yet: `ta.wma`, `ta.bb`, `ta.bbw`, `ta.dev`, `ta.median`, `ta.mode`, `ta.correlation`, `ta.cci`, `ta.mom`, `ta.roc`, `ta.cmo`, `ta.cog`, `ta.rising`, `ta.falling` and `ta.rci`. A constant or an input length of zero or less goes on there. A simple one stops the run: the call's first execution checks the length that the set-up worked out and builds the constant-length class from it (`FirstCallBound`, `_ta_call_checks_length`), so such a call has no first-use reset and no precalculated route. The place of a call doesn't change its type: one in a block makes the same check when it is first reached (`tests/test_ta_execution_window_length_checks.py`). A series length of `ta.highest`, `ta.lowest`, `ta.highestbars`, `ta.lowestbars`, `ta.sma`, `ta.wma`, `ta.vwma`, `ta.alma`, `ta.linreg`, `ta.bb`, `ta.bbw`, `ta.stdev`, `ta.variance`, `ta.dev`, `ta.range`, `ta.median`, `ta.mode`, `ta.percentrank`, `ta.percentile_nearest_rank`, `ta.percentile_linear_interpolation`, `ta.correlation`, `math.sum`, `ta.stoch`, `ta.cci`, `ta.mfi`, `ta.mom`, `ta.change`, `ta.roc`, `ta.cmo`, `ta.wpr`, `ta.cog`, `ta.rising` or `ta.falling`, a series `leftbars` or `rightbars` of `ta.pivothigh` / `ta.pivotlow` (both overloads) and a series stdev multiplier of `ta.vwap`'s bands pass the call's inputs, its other constructor arguments and then the length (both strengths, the multiplier) on every call to the function's `pineforge::source::Series*` class (`ta.sma` through `_PFSeriesSma`; those of the four extremes, of the nearest rank and of the pivots in `pine_ta_length.hpp`; the others in the engine's `pineforge/source/pine_ta_series_ma.hpp`, `pine_ta_series_stats.hpp` and `pine_ta_series_osc.hpp`). The call does so wherever it stands: on the chart, in a loop, in a function that receives the length from its caller, in a `request.security` copy, and with a length that reads a written script-level `var`. TradingView compiles these calls. A length that never changes answers the fixed-length call's values; one that changes counts, on each call, for that call, over the bars of the context it stands in. TradingView's values are recorded for the four extremes on the chart, for `ta.sma`, `ta.wma`, `ta.stdev` and `ta.mom` in a request, for `ta.wma` and `ta.linreg` with a length the caller passes, and for `ta.wma` and `ta.variance` with a `var` set on the same bar; the other functions, and a length that changes from pass to pass of a loop, follow the same rule without a recording of their own (`tests/test_ta_series_length_classes.py`, `tests/test_ta_series_sma_binding.py`, `tests/test_codegen_ta_dynamic_length.py`). Which argument may vary by bar stands beside the argument in `signatures.py`, as TradingView wants it (`tests/fixtures/pine_v6_places.txt`). One that takes one value for the whole run and that the script shows to vary is refused at the value with `PF-E2080`, as TradingView refuses it (CE10123): the lengths of `ta.rma`/`ema`/`rsi`/`atr`/`dmi`/`macd`/`kc`/`kcw`/`hma`/`tsi`/`rci`, the `mult` of `ta.bb`/`bbw`/`kc`/`kcw`, the `offset` of `ta.linreg`, the `offset`, `sigma` and `floor` of `ta.alma`, the three arguments of `ta.sar`, the `atrPeriod` of `ta.supertrend`, the `percentage` of the two percentiles, the `occurrence` of `ta.valuewhen`, the `useTrueRange` of `ta.kc`/`kcw` and the `handle_na` of `ta.tr`. A field of an object, an element of a collection, an earlier bar's value and a request for anything but a constant count as varying. `PF-E5009` is left for a length that the script doesn't show to vary and that no class takes, such as one made of `strategy.equity`. The `biased` of `ta.stdev` and `ta.variance` is a series: one that varies goes to the same class, with a constant length too. Another argument that the script doesn't show to vary is passed on every call beside the length. Each `request.security` copy is planned from the length its own call passes (a helper call's binding, a per-call-site clone) and reads `timeframe.*` in the requested timeframe; calls of one function that pass different lengths have an evaluator each (the `request.security` contexts row). Constant- and input-length calls keep their constructor arguments byte for byte and their constructor cadence; an argument made of inputs and `timeframe.*` is one however it is written, a choice by a comparison of texts too (the `request.security` helpers row). A `request.security` copy's reset reads `timeframe.*` in the requested timeframe; for a request whose timeframe is chosen at run time, a reset whose expression reads a `timeframe.*` built-in runs when the request for each timeframe is first created, and any other reset runs once per run (`tests/test_issue_438_runtime_helper_ta_length.py`, `tests/test_issue_445_runtime_requested_length.py`). A length of another family that takes a bar stays refused in a `request.security` copy. `tests/test_e2e_ta_dynamic_length.py` exercises the five dynamic-length fixtures; `tests/test_codegen_ta_dynamic_length.py` pins the C++. |
| Chart EMA warmup | Since engine 1.15.0, `ta.ema` and the EMAs in `ta.macd`, `ta.tsi` and `ta.kc` return `na` for the first `length - 1` bars, then start from the average of the first `length` values, as on TradingView. The generated `_PFKC` and `_PFKCW` helpers enable this warmup for their own EMA and restore the previous setting afterward. With the engine run option `series_origin_ms` the script's calculations, this warmup included, start with the first bar that opens at or after that time. |
| Sign of a zero | A zero that the script works out keeps its sign, as on TradingView: of two equal zeros `math.max` takes the one without a minus sign and `math.min` the one with it, and `math.sign`, `math.floor` and `math.ceil` hand the zero on. A constant has no sign. A whole number of TradingView is a double and has a minus zero, too: that of `-n`, `n * -1` or `math.min(n, -n)`, of a rounded number such as `math.round(x - 0.4)` with a zero `x` and of a remainder such as `(n - 5) % 5` shows in the text of `str.format` and `log.*()` and counts where something is divided by it, whatever holds the number on its way there (`types._plan_minus_zeros`, `tests/test_signs_of_whole_zeros.py`): with a zero `n`, `1 / -n` is minus infinity, so that `1 / -n < 0` is true and the text is `-∞`. A loop that starts from a minus zero has it as its first number. `math.round` of a minus zero gives a plain one, and a zero of `int()`, `ta.highestbars` or `ta.lowestbars` is always plain. `str.tostring` and `array.join` write a minus zero of a whole number as `0`, as on TradingView. So does `str.format` in the text of a whole array of whole numbers; in that of floats it writes the sign, and `str.tostring` writes none in a whole array or matrix. `str.tostring(1 / -n)` is `NaN` on both. `array.from` leaves the sign out of the zeros in front of its first other value, as on TradingView, where it begins with plain zeros (`tests/test_str_format_patterns.py`). On TradingView an array or a matrix keeps the zeros it was made with until another number has stood in it: a minus zero that `array.set`, `array.fill`, `array.push`, `array.insert`, `array.unshift`, `matrix.set` or `matrix.fill` writes among plain zeros becomes a plain one, and a plain zero that `array.set` writes among minus zeros becomes a minus zero. After that, and in an array that was made empty, a minus zero stays one. `array.copy`, `array.slice` and `array.clear` keep that past, two arrays of plain zeros that `array.concat` puts together still count as one, and a matrix has one past for all its rows. Here all seven always write the zero as it comes, as 1.16.0 did; add `0.0` to the value for a plain zero. |
| Color na conversions | Packed colors use `int64_t` storage, including typed scalar, array and matrix paths, so their `na<int64_t>()` sentinel survives. `array.from` of colors is a `std::vector<int64_t>`: a color literal, a `color.*` constant, a `color.new` / `rgb` / `from_gradient` call, a conditional selecting one or a script variable bound to one types the element on both sides (`_is_color_value`, the analyzer's `_is_color_constructor`); it was read as a float, and `var array<color> A = array.from(...)` did not compile (`tests/test_e2e_color_arrays.py`, fixture `tests/fixtures/silent2_tv/cgs2_color_arrays`). `color.new` preserves an `na` base; `na` transparency becomes 100; an `na` `color.rgb` channel becomes zero, and any other one loses its fraction. Outside 0 to 255 a color of constants takes the nearer end, also where a script function takes the constants (`ConstantResolver.cut_color`); where a channel comes from the bars or an input, each keeps its last eight bits, and what it has beyond them is set in the channels behind it, red, green, blue, opacity (`_color_on_the_bars`), as on TradingView (`tests/test_color_parts.py`). The covered TradingView color probes are pinned by `tests/test_na_truthiness.py`. A finite transparency reaches the engine's `new_color` as a double, whose alpha byte is the nearest to 255 * (100 - t) / 100, as TradingView's for an input or a series transparency and `color.rgb`'s: `color.new(c, t)` at t = 10.5 reads back 11 (a truncating cast read 10; an integer literal keeps its `(int)` spelling). A constant `color.new` transparency loses its fraction, as on TradingView (`color.new(color.red, 10.5)` and `10.6` read 10, `99.5` reads 99; `tests/test_e2e_cgint6_compositions.py`, fixture `tests/fixtures/cgint6_tv/cgint6_const_transp`). `tests/test_e2e_color_tapes.py` checks the color reads in `tests/fixtures/color_tv/color-v6-eth15`. `color.new(color, transp)`, `color.rgb(red, green, blue, transp)` and `color.r` / `g` / `b` / `t(color)` bind a keyword argument to its parameter's slot, in parameter order (`_color_arg_nodes`; a keyword transparency is converted as a positional one): a keyword was dropped, so `color.new(c, transp = 40)` lowered to the color 0 (`tests/test_e2e_color_keyword_arguments.py`, fixture `tests/fixtures/silent2_tv/cgs2_color_keywords`). |
| Epoch ints | A number that is not always a finite whole number, a time that can be na among them, is a `double` (quirk 9 of the [known codegen quirks](known-codegen-quirks.md)). Any other Pine `int` slot is `int64_t` where 32 bits may not hold every number it is given (`types._int_range`, below), and where the C++ of one has 64 bits already, as what a map gives has (`types._expr_returns_wide_int`). So is each slot an epoch reaches: a name whose declaration or any reassignment gives it a wide value (an epoch builtin, such as `time`, `last_bar_time` or `strategy.closedtrades.entry_time()`, a wide name or parameter, or an expression made of one), and a declared-`int` or untyped parameter a written call feeds one (`types._wide_int_provenance`, a fixed point keyed by spelling). A time goes through what hands it on: the `source` of a `ta.*` or `math.*` function (`ta.valuewhen(c, time, 0)`, `ta.change(time)`), `nz`, `fixnan`, `math.max`, `math.min` and `math.abs`, a function of the script whatever type its result has (`skip ? na : time`), an element of an array, a map or a matrix, the variable of a `for ... in` loop over one of them, a field of a record, the `time` of a `chart.point`, and the x of a drawing (`line.get_x1`, `box.get_left`, `label.get_x`) in a script that names `xloc.bar_time`; in any other script an x is the number of a bar and keeps 32 bits (`tests/test_int64_time_storage.py`). A variable that is no `int` holds the time as a double, and so does its history (`since = ta.valuewhen(c, time, 0)`). The width used to stop at the first copy: `int sel = switch k => E2` over `const int E2 = timestamp(...)`, `alias = firstT` over `firstT := time`, and `f(int t)` called with `time` held 32 bits (1743468300000 read -288422176). `int(x)` casts to `int64_t` unless `x` is a whole number known to fit in 32 bits: an epoch has 64 bits there, and so has a float, whoever made it (`ta.cum(volume)`, a request, a function of the script, a parameter without a type: `types._int_cast_cpp_type`, `tests/test_int_cast_wide.py`). A function's or method's local declared `float` keeps a float series when an epoch reaches it (`float x = time`: `_callable_series_local_symbol` reads the function's scope, `method_<Type>_<name>` for a method, which the global lookup missed): its `Series<int64_t>` read the integer sentinel for a missing `x[1]`, so `x - x[1]` was a garbage number on the first bar instead of na (`tests/test_e2e_float_time_local.py`, tapes `tests/fixtures/silent2_tv/cgs2_float_time_local` and `cgs2_float_time_method`). `tests/test_e2e_krunerr_int64_provenance.py` replays TradingView's tape (`tests/fixtures/krunerr_tv`). Integer arithmetic over literals and the constants emitted as literals keeps 64 bits too: `400 * MS` over `const int MS = 7200000` is 2880000000 (it was the C++ `int` product, -1414967296), folded where the tree is literal after the names are inlined (`_pure_int_literal_value`, `_inlined_int_constant`) and where the emitted C++ is (`_fold_int32_overflow_cpp`: a `request.security` payload expands a global into its declaration), and every slot such a value reaches is `int64_t`: the variable it starts (`g = 3000000000`, `var int e = 300 * MS`), a copy of that (`h = g`, `k := g`), a parameter, an array and the state of a requested function. `tests/test_e2e_int64_constants.py` replays TradingView's tape (`tests/fixtures/silent_tv`). One function gives the smallest and the largest value a whole number can have (`types._int_range`), and a C++ `int` is chosen only where all of them fit in 32 bits. A number written out is itself. An `input.int` is its default, one of its `options` or a number from its `minval` to its `maxval`; a named one of them reads the top-level constant, and an end that isn't stated is the end of 32 bits, or that of 53 where the default or the other end needs more than 32. The engine stops a run on a typed number that doesn't fit the C++ type, so a setting that can be larger is read in 64 bits, and its check takes 64 (`_input_getter_for_call`). The bar index, the passes of a loop by ones and the size of a collection stay below a thousand million. A loop steps past its end once, so its variable has 64 bits too where 32 aren't known to hold the end and one step more (`_counts_in_64_bits`). A variable has the values written to it, a field those written to it, a parameter those its calls give it, a function those its last lines leave, and a name of a tuple those of each tuple it can come from; a name resolves in its own callable, whichever callable is being emitted. A function whose result has the type of its arguments gives no number beyond theirs, or 0 for a missing one (`nz`, `ta.valuewhen(c, n, 0)`); `ta.change` and `ta.range` give the distance of two. `math.max` starts at the largest of its arguments' lower ends and `math.min` ends at the least of their upper ones, so a number is bounded on both sides only where each of the two is. `math.floor`, `math.ceil` and `math.round` stay between the whole numbers around their argument. A quotient is no larger than the number that is divided by the least size of the divisor, which is one for a whole number and unknown for one with a fraction (`n / (1 / 2)`). A remainder has the sign of the number that is divided and is smaller than its divisor. A read of a name has what the conditions around it leave: in `while next <= end` the sum `next + step` ends where the largest `end` and `step` together do. That holds until a line of the block, of a loop in it or of one of its arms writes the name again, not for `next[1]`, and not where the comparison is false, unless its other side is a number written out: with a missing side every comparison is false (`read_conditions.ReadConditions`, `tests/test_whole_number_bounds.py`). What the engine hands over in an `int` can be any number of 32 bits; so can an element of a collection, which can also be what is written to any of them. A time counts with 2^50; a float made whole, a sum of elements and any other number made of them count with 2^53. A variable that only counts (`n := n + 1`, `n += won ? 1 : 0`) keeps 32 bits: it takes more steps to leave them than a chart has bars. One that goes on by a larger known step takes no more steps than that. An integer `+ - *` that may leave 32 bits is worked out in 64, and what it is stored in has 64 bits too: `days * 3600000` over `days = input.int(30)`, `bar_index * 7200000`, `total += 1500000` (`tests/test_whole_number_width.py`). One that may leave 2^53 is a double ("Int products"): `days * 86400000`, the product of two settings without bounds, `total += days`, `x := x * 2`. An operand that can be na (an earlier value, a parameter, a script variable) is read as a `double` (`types._missing_number_cpp`), so the value is na in a `double`, too, and so is each place it is written to. Where C++ keeps a whole number all the same, as in an untyped parameter that another call gives a color, the store turns it into the na of that type. In a `request.security` payload a side the builder re-evaluates as a double computes in double; the rest follows the chart's rule, a name a helper binds and a loop's variable among it, and the payload's copy of a script variable has the type of the chart's (stored na-preserving, a compound `%=` through `std::fmod`). A tuple element, a function's or method's result, an element of an int array (`_wide_int_array_names`) and a read of a UDT `int` field (`int64_t` storage, `_wide_udt_int_fields`) that may hold such a value are `int64_t` too. A map and a matrix hold every whole number in 64 bits (`types._held_type_spec`), or as a double where one that is written may leave 2^53 (`types._element_cpp_type`), and so does what comes out of them: `get()`, `values()`, `row()`, a loop's variable, the matrix or the array that a matrix function gives. An array that becomes a row or a column is copied in that type, a missing number as a missing one (`tests/test_e2e_int64_products.py`, tapes `tests/fixtures/silent2_tv/cgs2_int64_products`, `cgs2_int64_followup` and `cgs2_int64_followup2`). |
| Array and matrix history | `a[k]` of an array or a matrix variable is TradingView's read-only copy of the collection as the variable left it k bars back (`tests/fixtures/array_history_tv`). A bar that skips the declaration, in a block or a function, shows the copy left last (`open_slot_at`). A `var` array's history is the copy, one element shorter than the array it grows (`ahist_ref`), and a `var` matrix's holds the previous bar's value (`ahist_mtx`). The variable keeps its own `std::vector` or matrix member, so every other operation keeps its C++; `_pf_collection_hist_<name>` (`_PFCollectionHistory`, `pineforge_codegen/collection_history.py`) keeps the copies of one declaration: each bar that runs the declaration (each bar, for a top-level `var`) opens a slot and the bar's end closes it with a copy. Sibling blocks declaring the same name share its member, so each declaration gets a history of its own (`_pf_collection_hist_1_<name>`, ..., which no Pine name spells) and first closes the others' with the array their block left (`ahist_sibling`: one shared history read the other block's array, 336 of 336 exits wrong). What a function or a method reads, what a block declares and what is a C++ local (a loop's variable, a tuple's name in a block, a block's variable that has the name of a script variable, what an expression gives) has a `_PFLocalArrayHistory` instead, one for each written call, with one slot for each bar of the chart: a bar that skips it shows the copy left last. The slot keeps the array of a parameter or of the function itself as the call left it, a loop's as its last pass left it, and a script variable's as the bar left it, or as it stood when the variable got another array after the call; for a script variable, a bar without a call repeats the call before it, as for a number (quirk 18; `tests/test_local_array_history.py`). An expression with a history mark is a variable of its block without a name (quirk 15): `(c ? a : b)[1]` is the array that the choice gave on the bar before, with what that array held when the block ended, `f(x)[1]` is the array of the call on the bar before, and `(a[1])[1]` is what `a[1]` was on the bar before; a variable that gets another array after the choice leaves the chosen one in the slot. `CollectionHistoryChecker.decide` gives every read one outcome. Supported, outside of a request and of the functions it calls, for a variable wherever it is declared (a `var`, an array or a matrix, the names of a function's tuple), for an expression, and in a function or a method for a parameter and a script variable: a built-in reads it (`(a[1]).size()`, `array.get(a[1], 0)`, `(m[1]).get(0, 0)`, `matrix.det(m[1])`; a matrix function's new matrix has the variable's type, `matrix.copy(mi[1])` of a `matrix<int>` too); a built-in that changes it stops the run with TradingView's RE10051 text (`(a[1]).push(x)`; a zero offset is the variable itself, which changes; where `a[0]` is given to a name, a function or a field that changes it, or is written as a text, the translation starts over with `a` in its place, `array_binding.name_present_reads`); `na()` asks whether a copy exists; `str.tostring()` and `str.format()` write the copy, and stop the run where there is none, as for any array or matrix that is na (`tests/test_tv_collection_text.py`, `tests/test_collection_history_missing.py`); a `for...in` loop over it iterates the variable's current array, as TradingView's does (`ahist_loop`: `for v in b[1]` sums the current array); a variable bound to it holds a nullable reference to a copy (`_PFArrayHistoryValue` for arrays, the native na matrix for matrices), whatever reads that variable, and also where nothing does; an arm of a selection, a function's result, a tuple's place, an object's field and a parameter, with a written type or without one, take it as it is (`tests/test_arrseg_review_fixes.py`). Missing history tests true; a present empty array tests false. An unavailable literal or dynamic offset yields an na ID, distinct from an empty collection. An offset that is na reads the bar itself, as on TradingView (`tests/test_negative_history_offset_native.py`). Aliases and array-valued ternary selections preserve that ID; an array method materializing it stops with the existing na-array error. Array-ID unwrapping retains temporary values for range loops. A method on a na history stops the run (RE10052, RE10053). Refused by name, what TradingView refuses: a method straight after the history (`a[1].size()`: CE10011), a second bracket there (`a[1][0]`: CE10156, `PF-E6083`; `(a[1])[0]` is taken), an object's array, matrix or map field's history (`h.xs[1]`, `(h.xs)[1]`: CE10290, in the analyzer), an array where a number, a condition, a string or an element is expected (CE10123: an operator, `nz`, `math.*`, a value slot of an array function such as `c.push(a[1])` or `array.new<float>(2, a[1])`, `log.info`'s message, `label.new`'s text, `str.tostring` of colors; CE10173: a scalar variable or field; CE10101: an if or while condition; CE10122: `array.from`, `str.format` of colors; CE10009: a bare statement of the top level). Refused too is a change through a variable, a slice or a field that holds the history (TradingView stops there, RE10051; PineForge would change a copy). In a request and in a function that a request calls, the first translation takes only what a built-in reads of an array of the script's top level (`requested`) and refuses the rest; the second one gives the request lines of its own, where all of the above holds (`pineforge_codegen/requested_lines.py`). A request that can have none stays refused (`PF-E6062`, in a function `PF-E6067` to `PF-E6069` and `PF-E6072` to `PF-E6074`). No read takes an element of the current array for the past. The past of a loop's own variable, such as a row in `for row in m`, is refused (`PF-E5111`, CE10070). Only `xs[k] := v`, which TradingView refuses (CE10009, CE10013), keeps the element lowering, with checked bounds and a warning. A read in a function no call names is not decided, since the codegen does not emit that function (it emits every method and every function a call names, an uncalled function's call included: a read there is decided as any, and one an uncalled function hands to such a function's untyped parameter by how that body uses it). `tests/test_collection_history_missing.py` compiles and runs missing-history witnesses for arrays, matrices, UDTs and drawings, na methods, aliases, dynamic offsets and the element assignment. An object's array or matrix field read through the object's history (`(h[1]).xs.size()`) is the field as it is now (`ahist_field`), as it compiled before. A map's history is kept the same way (`COLLECTION_HISTORY_MAP_CPP`; `tests/test_map_history.py`): a copy with the keys the map had, which a map function, `na()` and a function of the script read, and which a result, a tuple's place and a field take as it is, na included. A change to it stops the run with the array's RE10051 text, a method on a missing one with `map operation on na ID` (neither was measured on TradingView), and a `for [k, v] in` loop goes over the map the variable holds now. In a request it is refused. Two gaps keep the C++ the previous build emitted, which does not compile: an element function's value of a string array's history the earlier lowering reads (`f() => str.length(array.first(s[1]))`: a character of the current array's string, held as a number, which most string consumers do not take; this matters when a variable or return value holds the result), and the history of a variable or a call the analyzer does not type as an array or a matrix (a method's or `matrix.row`'s new array, a selection of arrays, an element of a method's tuple, an array of drawings), which the checker never sees. `tests/test_array_history.py` compiles every shape and pins the refusals and where each history is kept; `tests/test_e2e_array_history.py` replays seven tapes and the runtime stops. |
| syminfo na-gap warning           | `SUPPORTED_SYMINFO` = every `SYMINFO_MEMBER_MAP` key. Every read of a field that the run declares for its symbol emits `PF-W1520`, inside a condition and outside: the field is `na` if the run supplies no value. The warning says only what the field itself returns. A number is read via `get_syminfo_metadata(...)` (pricescale, minmove, mincontract, expiration_date, fundamentals, recommendations and target prices) and a text via `get_syminfo_text(...)` (root, current_contract, isin, sector, industry), each by its Pine name; `expiration_date` is a time in milliseconds and keeps 64 bits (`tests/test_syminfo_declared_facts.py`). The emission table determines the set. `syminfo.timezone` spells an empty or `UTC` exchange zone `Etc/UTC`, TradingView's name for BINANCE's (`syminfo.timezone == "Etc/UTC"` holds there, `== "UTC"` does not); the engine calls that take the symbol's zone keep the engine's name (`tests/test_e2e_syminfo_timezone_spelling.py`, `tests/fixtures/tail_e_tv`). `syminfo.pricescale` and `syminfo.minmove` read `"pricescale"` and `"minmove"` in `runtime_overrides.syminfo_metadata` (`tests/test_syminfo_price_scale.py`). `syminfo.mincontract` reads `"mincontract"` in `runtime_overrides.syminfo_metadata`, a per-run fact beside `qty_step`; fixture readouts give TradingView's values (0.0001 ETHUSDT.P, 0.00001 BTCUSDT, 0.01 EURUSD/XAUUSD, 1 for the stock, index and futures symbols; `tests/test_e2e_syminfo_mincontract.py`). |
| Quote | `ask` and `bid` are prices like `close`: they have a history and go into functions, indicators and requests. Pine gives the quote on single ticks alone, so both are `na` on every bar (`tests/test_quote_of_a_bar.py`). `input.source(ask)` is refused, as every default that is no price of the bar (`PF-E1008`). |
| Session flags | The host answers every flag for the bar that is read: the chart's bar, or in a request the requested bar, whatever its symbol and timeframe. `session.ismarket` reads the host's `session_ismarket_`, which reads the bar at its interval's first eligible instant: its open, or the reopen for a bar that opens in a break (TradingView's TSE:7203 and CBOT:ZC1! 60-minute bars that open at 12:00 and 08:00 are in market); a D/W/M bar is in market. TradingView flags a bar by its open time (on a US-listed stock's extended-hours 60-minute chart the 09:00 bar, which holds the 09:30 open, is pre-market and the 16:00 bar post-market), reads a day mask per session day, and flags OANDA:XAUUSD's daily bars, stamped at the 17:00 ET break, in market. A run with no timeframe (one bar, none given) has its flags too. A bar in market is in neither `session.ispremarket` nor `session.ispostmarket`; off it, the engine's windows decide (`session_in_premarket` / `session_in_postmarket`, src/session_time.cpp): from 04:00 to the session day's first open and from its last close to 20:00, over every window in either order; a bar between two windows is neither, and so is every bar of an overnight or 24-hour session (the session-window handling; the windows used to read the first window only, and also held in-market bars of overnight sessions). TradingView's two-window charts TSE:7203, HKEX:700 and CBOT:ZC1! hold no off-market bar and flag none pre- or post-market (`tests/test_e2e_session_windows.py`). `session.isfirstbar` / `islastbar` read the host's `session_isfirstbar_` / `session_islastbar_`, the chart's session day, which the engine widens by the pre- and post-market bars an extended-hours chart holds (the extended-hours tape's 04:00 and 19:00 bars), and the `_regular` spellings its `session_isfirstbar_regular_` / `session_islastbar_regular_`, the regular day (10:00 and 15:00; they used to read the chart's pair). Under TSE:7203's published 15:30 end the regular day closes on the 15:15 bar, where TradingView's closes on its 15:30 bar (pinned). `tests/test_e2e_session_ismarket.py` replays TradingView tapes (public crypto tapes in `tests/fixtures/session_ismarket`; US-listed stock, US futures, forex and spot-metal tapes overlaid onto the paired engine's private `tests/codegen-fixtures/session_ismarket`) and `tests/test_e2e_session_windows.py` the three two-window charts at 15, 60 and 240 minutes, on their own bars and, for TSE:7203 and CBOT:ZC1!, aggregated from 15 minutes (the engine aggregates HKEX:700 on a 09:30-anchored grid, not TradingView's clock hours), each replay ending on the bar TradingView's chart holds next (a batch's final bar closes its session day); TradingView's HKEX:700 bars above 15 minutes, whose session day it gives two first bars (60) or makes every bar first and last (240), are pinned. |
| Session flag history | `session.<flag>[k]` is the flag k bars ago at the top level of a script, in a block and on a lazy operand too. Inside a function or a method it is the flag that this call site saw last at the bar k bars ago, whichever operand or block of the body holds the read, as a TradingView recording of a function that runs on every second bar shows; a read before the first bar is false, and so it is where a function or a variable hands the flag on (`f()[1]`), for a flag is a bool wherever it is kept. A top-level read indexes the flag's `_pf_session_hist_<flag>` Series, pushed at the top of every chart bar. A function or a method that reads a flag at an offset is emitted once per call site (the analyzer's synthetic-history statefulness) and gives the flag to its `_session_call_*` Series at entry; where a bar can skip the call, every bar opens the slot with the flag of the call before. A `request.security` expression keeps a bool `_sec<N>_expr_hist_*` Series on the requested clock for a read it reaches through its operators, a builtin call's argument, a variable with its statements, or a function or method it works out itself (a function whose only read sits in its own request.security keeps no per-call Series; the `request.security` helpers row), whatever beside it reads the chart. A requested bar that skips the read has its entry all the same: its own flag, or in a function that it does not call the one that the last call saw. The clock's words (`hour`, `dayofweek`, `time_tradingday`, ...) keep their past on the requested bars the same way, as a double whose na reads na (`_security_is_bar_word`; `tests/test_requested_past_of_a_clock_word.py`). A call that the evaluator leaves on the chart, with the helpers row's warning, has a body and a history of its own. Refused at the read are: one in a call left on the chart that stands in a variable's definition or statement, where the chart and the request would share it; and one in a method that a call can mean among several (a parameter without a type that gets objects of two types), in a function such a method calls, or in one a UDT field default calls (`session_history_unsafe`). They follow the emitted C++, not the rendered reads (`_settle_session_reads`): a refused read renders as a stand-in name, refused only if the code outside comments and literals holds it, so a read the C++ never holds (in `plot`, `alert`, a drawing's style or xloc, `color.from_gradient`, any argument the codegen drops or renders and leaves out) refuses nothing: such callables get no clone, and `transpile()` first analyzes a script without the clones of functions that read a flag at an offset, then again with the functions whose reads that C++ holds cloned as well, until it asks for no more (a clone can make a caller's read reach the C++) (`pineforge_codegen/session_reads.py`, `_generate`), so the others keep the calls they compiled with and never cost a clone (a clone could also put a wrapper's int and float calls on one variant, and a function called along a deep call tree gets one per path); a top-level one may leave an unused Series. It used to index a C++ bool and fail the compile. `tests/test_e2e_session_history.py` replays the three tapes. |
| Drawing lifetime | A deleted drawing reads like a na handle: every getter returns na, every setter does nothing and `na()` is true (a na handle's getter reads na too, instead of halting the run). A new line, box, label or polyline that makes its kind's live count reach `max_<kind>_count + 6` (default 50) deletes the oldest drawings of that kind no `var`/`varip` or history-read variable holds, until `max_<kind>_count` remain; a drawing held only by an array, an object field, a local or a plain non-var variable is collectable. Linefills go the same way, by a count of their own and by `max_lines_count` (`tests/test_drawing_lists_as_arrays.py`). Two lines have one linefill: a second `linefill.new` for them, whichever is named first, gives the one that stands. A linefill goes with either of its lines when the script deletes one; a line that is collected leaves it standing (`tests/test_linefills_go_with_their_lines.py`). The engine's arena reads a deleted record's data and evicts at exactly the cap, so the generated arenas are unbounded and the TU carries the rule (`DRAWING_LIFETIME_CPP`, `LINEFILL_CPP` and the `_pf_collect_<kind>s_` members, `codegen/drawing.py`). `line.copy`, `box.copy` and `label.copy` alone read what a deleted drawing was, so an arena keeps deleted drawings only if the script copies its kind (`_settle_drawing_arenas`). `tests/test_e2e_drawing_lifetime.py` replays TradingView's readout tapes of the scripts in `tests/fixtures/drawing_lifetime` value by value. |
| Object and drawing history | A variable of a user-defined type or a drawing type (`line`, `box`, `label`, `linefill`, `chart.point`) holds a reference, and its history holds the references it held: `(c[1]).v` reads the object `c` held one bar back as it is now (a change made through `c[1]` or after its bar shows; a map in it too, `(c[1]).m.get("k")`), a `var` object's history is the object itself, and `c[1]` is na on the first bar (TradingView's tapes, `tests/fixtures/udt_history_tv`). Such a variable whose history is read is a `Series` of its handles (`Series<Cell>`, `Series<Box>`; na is `T{}`) -- a global, a `var`, a block's or a function's local, a name that a function's tuple gives, a history parameter and a method's receiver alike (`_series_handle_type_name`, `_series_param_element_cpp_type`): it was a `Series<double>` the handles were pushed into, which did not compile. A drawing parameter or receiver read so takes its built-in methods (`(x[1]).get_top()`, emitted `None()`). Inside a function, a method and an `if` block that history goes by the chart's bars, as TradingView's does: a bar that skips the scope shows the reference held last, and so does a parameter or a typed method's receiver at a call site that skips bars (`udth_clock`, `udth_clock_method`; drawings in `tests/test_variable_history_by_bars.py`). A temporary drawing passed to a drawing parameter, which a callable takes as `T&` -- a history read, a history-read variable's current slot, a new drawing or chart point, a user call's result -- is bound through the staged call (`_binds_temporary_drawing_to_reference`, as a fresh array is); it did not compile. A field chain visits its receiver (`(o[1]).inner.v` registered no history and read the current object). The history of an expression whose value is an object -- a field holding one (`o.inner[1]`), a function's result, a ternary's selection -- is that of a variable of the block its statement stands in (`_history_value_cpp_type`): the expression is worked out whenever that block runs, the bars that skip its arm included, and a field of an object that is na is na there (`codegen/marked_calls.py`, `udth_lazy`). `==` and `!=` compare line and label references by identity, na included (a deleted one keeps its own); every other object or drawing comparison is refused, as TradingView refuses it (CE10123), and so is a comparison with na (CE10187). Refused as TradingView refuses them: a field or a method straight after the history operator (`c[1].v`: CE10011, `b[1].get_top()`: CE10010; `(c[1]).v` is the spelling), and the history of a field holding a value (`c.v[1]` and `(c.v)[1]`: CE10290). Refused here: the history of a reference inside a `request.security` expression (TradingView reads the requested timeframe's objects, which PineForge does not keep). A field read of a na object stops the run, as TradingView's does (RE10041). A `chart.point` is an object too: in a script that writes a field of one, every variable, field, element and parameter holds the point by its name (`_PFPoint`, `codegen/drawing.py`, `tests/test_point_names.py`), a write to a field of a na point stops the run, and a read of one gives na. Where no field is written the engine's value stands for the point, for there nobody can tell. `tests/test_e2e_udt_history.py` replays eleven tapes; `tests/test_udt_history.py` compiles every shape and pins the refusals. |
| `request.security` payload sources | A source input (`src = input.source(ohlc4, ...)`, a bare `input(close)`, a global name bound to one) read in a payload is the series the input selects, on the requested bar: `get_input_source` resolves the override or the default to one of the chart's source series, and the payload reads that series of `bar` (`_security_source_input_expr`). It used to read the chart's value, so `ta.rsi(src, 3)` in a payload ran on the chart's ohlc4. Its history and `hl2` / `hlc3` / `ohlc4` / `hlcc4` history advance once per requested bar like `close[1]`'s (`_sec<N>_hist_<field>`, one member per source input), directly, under a builtin call and through a helper parameter: `src[1]` was refused, `hl2[1]` read the chart's `_s_hl2`, and `hlcc4[k]` read the current bar beside a chart push of `current_bar_.hlcc4` that does not compile (on the chart too). `tests/test_e2e_security_payload_sources.py` replays three TradingView tapes (`tests/fixtures/security_sources_tv`). A helper parameter a source input is bound to is put in by `security_contexts`, where the requested bars read it as above: `h(_v) => request.security(syminfo.tickerid, "240", ta.sma(_v, 3))` called `h(src)` read an unknown variable `_v`; `tests/test_security_input_source.py` replays two more TradingView tapes and, under overrides, their twins with other source defaults (`tests/fixtures/xsym_a2_tv`). |
| Timeframes computed on the first bar | PineForge registers fixed requests in `configure_security_evaluators()` before the first bar. It expands global names into their declaration expressions and reads inputs through their getters. A name that a block declares stands for what this declaration gives it, never for a global or another block's variable of the same name (`ScriptIndex.own_value`). Where only the lines of the block know its value, the request opens at its call; with `dynamic_requests = false` it is refused. A reassigned duration such as `lowerSeconds := math.max(60, lowerSeconds)` once registered one minute instead of 72 on a daily chart because its member still held the initial value. PineForge now replays the first bar's calculation (`_security_tf_replay_prologue`) in source order: top-level declarations (including `var`), reassignments and `if` and `switch` blocks using literals, inputs, `timeframe.*` / `syminfo.*` / `format.*` / `color.*`, pure `math` / `str` / `color` calls and script functions whose values are as fixed as their arguments. Locals shadow the members, so a copy of a reassigned variable gets its value at its declaration. Members read by a function such as `pick() => mode == "Hour" ? "60" : "30"` are assigned directly. If replay cannot compute a name the timeframe reads, `request.security` and `request.security_lower_tf` open when execution reaches the call, using the value there without a warning. This includes a timeframe set in a loop or changed between two requests, even inside a function. It holds with `dynamic_requests = false`, too: TradingView gives two requests with a write between them a timeframe each there. A timeframe that moves with the bars follows the chart, even when only a call changes it: an indicator, `time("60")`, `timeframe.change("D")` or a trade's price (`_security_tf_call_moves`; `hour(0)` stays fixed). A script that would be refused with such a call treated as moving keeps it computed once, before the first bar. `tests/test_computed_request_timeframe.py` reads both kinds bar by bar. `tests/test_e2e_security_ltf_computed_tf.py` checks lower timeframes with a one-minute feed; `tests/test_request_timeframe_set_again.py` covers reassignment, with dynamic requests on and off. |
| Epoch ints through `request.security` | The requested bar's value keeps its payload's provenance (`_expr_returns_wide_int`), and a tuple declaration binds each name to the element its tuple evaluates, through the payload and a user function's final tuple (`_tuple_element_value`): `var int last := request.security(t, "60", time)` and `f_ok(int t)` fed `t2` of `[t0, t1, t2] = request.security(t, "60", f_get())` are `int64_t`. A millisecond timestamp can exceed the range of a 32-bit `int`. Narrowing it can make a valid time appear to be `na` or prevent it from matching the requested bar. A float or a bool is no epoch slot: a comparison and `and` / `or` end the provenance, and a float or bool name keeps its series type (`_series_type_for`; the analyzer types every request value float, which a double holds exactly). A quotient of whole numbers counts among the whole numbers, so an `int` slot has the bits for one: `f(int x)` called with `time / 10`. A part of a requested tuple and an element of a `request.security_lower_tf` array are `int64_t` where 32 bits may not hold them (`types._requested_in_64_bits`), and doubles where they may leave 2^53 ("Int products"). A quotient of whole numbers keeps its fraction there, written on the spot or under a name (`types._may_hold_fraction`, `tests/test_whole_number_width.py`). An array that `request.security` gives has the element type of the array that it asks for, and so has every array that meets one of the two (`codegen/array_field_width.py`, `tests/test_wide_int_arrays_and_literals.py`). `tests/test_e2e_security_epoch_int64.py` replays three TradingView tapes (`tests/fixtures/security_epoch_tv`) and scans the public sources for a security epoch narrowed to `int`. |


When extending codegen with a new Pine builtin: add to the corresponding
`SUPPORTED_*` set (or hard-reject) in `support_checker.py`, register its
signature in `signatures.py`, then wire the dispatch in
`analyzer/call_handlers.py` and `codegen/visit_call.py` (or the
namespace-specific visitor module). The cross-namespace official-surface
test will fail at PR time if you forget any of these steps.

### Array constructor sizes

`array.new<T>(size, ...)` and supported typed aliases such as
`array.new_float(size, ...)` create an empty array when `size` is `na`, and
execution continues. With `int n = na` and `a = array.new<float>(n)`,
`a.size()` returns 0. A size other than `na` stops the run if it is not finite,
is negative, or exceeds the runtime container's limit.
