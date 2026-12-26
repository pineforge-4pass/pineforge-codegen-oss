## Pipeline

`transpile()` runs six passes in this order; respect the order when
adding work:

Before these passes, `_parse_bounded` checks the original source size and
constructs the lexer, which folds CRLF to LF, including inside strings, and
lone CR code/comment line endings. A lone CR inside a string is kept as data
and does not end an unterminated-string recovery. Its normalized source goes
to pragma extraction and the parser too; direct `Lexer` callers share the rule.

Before lowering, `method_binding.validate_call_argument_order` checks each v6
call and declaration: a positional argument after a keyword raises PF-E2074
at that expression's first token. `_parse_bounded`, direct `Analyzer` clients
and v6 library parsing share this rule, including unused bodies and parameter
defaults; imported v5 subtrees keep their existing policy.

The words `int`, `float`, `bool` and `string` are names as well
(`parser.NAME_TOKENS`). A script may give them to a variable, a function, a
method, a parameter, a loop's variable, a field or a member of an enum, but
not to a type or an enum. In call argument lists each of them followed by `=`
is an argument label. The parser records the token text as the label and
retains written argument order and source locations.

1. `pragmas.extract_pf_trace_pragmas` — pulls `// @pf-trace name=expr`
  comments out before the lexer strips comments.
2. `Lexer` → `Parser` → `Program` AST. Before the support check,
  `library_inline.inline_libraries` inlines the libraries the script imports,
  `function_overloads.separate_builtin_types` gives a type named like a
  built-in namespace (`type line`) a private name, and with it each written
  type, `line.new(...)` and `line.copy(object)` that follow the declaration,
  `function_overloads.bind_scalar_overloads` gives every definition of a
  repeated name, and the calls that mean it, a name of its own (a function
  that v5 reads in two ways, for a const and for another argument, is written
  twice), `library_v5.carry_missing_bools` writes a bool of v5 as 1, 0 or na
  where the library tells a missing one from false, and
  `block_locals.rename_block_locals` names apart the block declarations a
  previous run asked for. `analyzer.qualifiers.write_requested_constants` then
  writes the constant in the place of a request of one, or of a name of a
  requested tuple of them, that an argument with one value for the whole run,
  such as a risk rule's, is made of.
3. `support_checker.check_support_or_raise` — rejects any Pine surface
  PineForge cannot faithfully execute (see "Support contracts" below).
4. `analyzer.value_bindings.ValueBindings` resolves authored value uses through
  scopes with declaration positions before request lowering, retaining their
  exact bindings through copies. Every block and callable owns its declarations;
  an initializer precedes its binding, and a counted-loop binder follows its
  start but precedes its end/step. Callable parameters and field labels cannot
  bind defaults. A callable parameter default that is an earlier global raises
  PF-E2087, as on TradingView, unless that global is a `const` one, has the
  name `na`, or nothing calls the callable; so does the quotient of two written
  numbers, such as `5 / 2`. Type field defaults containing calls or authored
  variables raise PF-E2087 in `//@version=6` scripts and libraries; v5 sources
  keep their earlier handling.
  A qualifier with no visible value binding falls back to its namespace/type
  handler, including after a block-local declaration's scope ends.
  Unavailable authored declarations use PF-E2075, inaccessible block bindings
  PF-E2054, and missing write targets PF-E2020; a write to a script variable in
  a callable raises PF-E2110, and a later direct global in a callable keeps
  PF-E2053. Wholly unknown reads and strategy declaration
  constants retain their existing diagnostic handlers.
  `ValueBindings.binding_of(node)` returns the binding the walk annotated on an identifier (kind and declaring callable); it performs no resolution.
  Beside a value named like a namespace or like one of the script's types, a
  call of a function which that namespace or type has is still that function,
  as on TradingView: `math.abs(x)` beside `float math`
  (`namespace_calls.NamespaceCalls`). Any other name is a method of the value.
  With those bindings, `constant_places.ConstantPlaces` rounds constants where
  TradingView does. What a script makes of constants alone, through names and
  through its own functions, is worked out with all digits and reaches the
  running script with 16 places: `1.0 / 7.0` is 0.1428571428571428 and
  `(1.0 / 7.0) * 7.0` is 1. A number nearer to zero than 0.001 and the default of
  an input keep all digits. The constant takes the place of its calculation only
  where the C++ would hold another number. If a later pass refuses the tree with
  its constants worked out, the pipeline runs once more on the tree as written.
  After the constants, `left_grouping.LeftGrouping` groups sums and products in
  parentheses on the right side from the left, as TradingView works them out
  (`x + (y - z)` is `(x + y) - z`); two constants stay one value. The order
  counts: `0.1 * (0.2 * x)` becomes `(0.1 * 0.2) * x`, and that product isn't
  rounded. An operation that it changes keeps the one the script wrote
  (`operator_chains.as_written`), and a refusal quotes that one.
  Then, before any request lowering,
  `analyzer.callable_history_names.separate_builtin_script_declarations` gives
  a declaration of the script's top level, blocks or loops that is named like a
  built-in variable, and exactly the uses bound to it, a private spelling
  (`hour__pfvar1`) where the built-in would otherwise answer for it, or it for
  the built-in: the script body reads the history of that spelling, or the
  built-in's value too, in a function above the declaration or outside its block
  (a declaration below such a read among the script's own lines is refused, as on
  TradingView: `PF-E2116`, `ValueBindings._check_shadowed_built_ins`), or the name
  is a price series or a built-in variable that is a namespace root as well
  (`dayofweek`), or a method of the value would read as a call of a namespace
  (`math.bump()`). A user method (`dayofweek.double()`) or a collection
  method (`dayofweek.push(close)`) follows its bound receiver. Reads
  bound to the built-in, namespace constants
  (`dayofweek.monday`) and every other declaration keep their spelling;
  diagnostics and untitled input keys show the name the script wrote. The
  private spelling is the analysis's: the C++ member keeps the name the
  script wrote unless the class needs that name for something else, such as
  the built-in's own history (`NamingHelper._initialise_safe_names`).
  `ValueBindings` also records the written type of each method call's receiver
  (`written_types.WrittenTypes`), which tells a table's methods from those of
  another value that shares its name. `function_overloads.bind_table_methods`
  then makes a script's own method on a table a function whose first parameter
  is the table: a table has no C++ value to dispatch on.
  Last, `unread_results.mark_unread_results` marks the last lines of the
  functions whose result no call reads: an object or a collection set there is
  not given out.
5. `Analyzer.analyze()` → `AnalyzerContext` (type inference, scope
  resolution, per-call-site TA bookkeeping, security registration). Five
  AST passes run before it: `external_requests.lower_no_data_requests`
  (requests the support checker lowered), `requested_arrays.
  tell_missing_arrays` (the `na` of an array that a request has not given yet),
  `request_objects.
  lower_requested_objects` (a request of an object, as one of its fields),
  `security_contexts.specialize_security_contexts` (helper request contexts)
  and `builtin_keywords`
  (keyword arguments of the built-ins without a namespace, type casts included,
  of `math.*`, `timeframe.*`, the `strategy.closedtrades` /
  `strategy.opentrades` accessors and `matrix.new` in parameter order, a
  skipped parameter that declares a literal default taking it; the helper
  copies `security_contexts` made included. `input`, `time`, `time_close` and
  `timestamp` keep their names, which their lowerings read).
  Where a declaration whose history is read shares its name with another one,
  `callable_history_names.separate_shared_histories` gives it, and exactly the
  uses bound to it, a private spelling (`mark__pfhist1`), and the analysis
  runs once more on the renamed tree. `separate_shared_members` does the same
  for the other declarations that one class member cannot hold together.
  `separate_namesakes` does it before the walk: for a variable below a
  parameter, a local or a loop's variable of its name, for one whose own value
  reads the one of its name further out, and where a whole number that a write
  gives a fraction shares its name. A variable that hides what a default reads,
  where a call leaves that argument out, takes a private name there too, and a
  parameter that does so in `separate_builtin_callable_locals`: the default
  reads the names around its own function, and its C++ stands in the call.
  In the walk a branch of an `if`, a `while` or a `switch` that declares a name
  declared around it too has a scope of its own, in a function as in the
  script. A question about a read in it that comes after the branch finds the
  variable by its declaration.
6. `CodeGen(ctx).generate()` → C++ source string.

After visiting the body, the analyzer registers indexed built-in variables in
trace pragmas with the same history buffers as body reads. Codegen reads
`ctx.pf_trace_pragmas` to emit the trace calls at the end of `on_bar`.

`_generate` runs (2)-(6) first without the per-call clones of functions that
read a `session.<flag>[k]` (the calls they had before such reads were
supported), then again with the functions whose reads that C++ holds cloned
as well (`session_clones`), until the C++ asks for no more: a clone can make
a caller's read reach the C++. A read in an argument the codegen leaves out
never costs a clone, which along a deep call tree grow with every path.

Where the codegen would refuse a parameter that a request's evaluator cannot
read, `_generate` runs (2)-(6) once more: each history offset a payload reads
from a parameter then takes the caller's value (`security_contexts`,
`offsets_by_value`).

Where a request's evaluator refuses the script, takes a value from the chart's
bar, repeats a line that stands below the call, leaves a line out, or misses bars
in the past of an expression or of a constant, or where the chart has to work out
what a request asks for as well, `_generate` runs (2)-(6) once
more: `requested_lines.write_requested_lines` makes what those requests ask for
lines of the script, after `builtin_keywords` and, for a request behind a method,
once more after the analysis. Before that `requested_lines.write_chart_turns` has
written the lines that the chart runs, and `security_contexts` has made a function
for each of these payloads that takes a parameter, or a name that the function or
the block around its request declares. `codegen/requested_run.py` takes these
lines out of the chart's calculation and runs them on the requested bars. A
request whose lines can't run there is left out, and what the script got first
stands if none is left. Where the chart has such lines in a block, (2)-(6) run
without those first. If the expression of a request makes another one, and that
first answer is a refusal or leaves a request without the lines that it needs,
(2)-(6) run once more, with lines for both of them (`PayloadNames.nested`).

Where the C++ writes a field of a `chart.point`, `_generate` runs (2)-(6) again,
and everything that holds a point then holds it by its name
(`points_have_names`, `codegen/drawing.py`).

Before it writes a line, the codegen asks `codegen/array_names.py` whether the
script changes an array that the C++ would hold as two. The copies of an array
are names of one array in such a script (`codegen/array_slice.py`); every other
script keeps plain vectors.

Where a pass refuses a request that is opened while the bars run, `_generate`
runs (2)-(6) again with that request lowered like one without data
(`external_requests.OpenedRequests`).

