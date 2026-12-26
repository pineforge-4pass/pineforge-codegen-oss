## File map

```
pineforge_codegen/
├── lexer.py                        Token stream
├── parser.py / ast_nodes.py        Pine v6 AST
├── limits.py                      Located source/complexity/time/growth budgets
├── builtin_keywords.py             Keyword arguments of the built-ins without
│                                   a namespace, math, timeframe.*, the trade
│                                   accessors and matrix.new rewritten to
│                                   their positions after the support check
│                                   (TradingView's parameter order)
├── loop_types.py                   Counted-loop counter-family evidence,
│                                   shared by analyzer and emitter, with a
│                                   memo per declaration in each query;
│                                   its value query alone sees fractional
│                                   reassignment storage before analysis;
│                                   check types retain hints or initializers.
├── left_grouping.py                Sums and products in parentheses on the
│                                   right side, grouped from the left as
│                                   TradingView works them out, before the
│                                   analysis.
├── constant_places.py              Constants worked out with all digits and
│                                   handed to the running script with 16
│                                   places, as TradingView does, before the
│                                   analysis.
├── constant_functions.py           exp, log and the angle functions of those
│                                   constants, with the last digit that
│                                   TradingView gives them.
├── operator_chains.py              The shallow tree of a long chain of one
│                                   operator, its operands in order, and the
│                                   written form of an operation that the
│                                   grouping changed.
├── pragmas.py                      // @pf-trace extraction
├── library_modules.py              A Pine library source parsed as a
│                                   module: its library() declaration,
│                                   exports, own //@version, imports.
├── pine_libraries.py               Where an imported library's source
│                                   comes from: libraries= or the
│                                   script's own requests manifest
│                                   (env contract), sha-verified.
├── library_inline.py               Inlines the libraries a script
│                                   reaches, before the support check:
│                                   reachability, module-qualified
│                                   names, alias/method resolution.
├── block_locals.py                 A top-level block declaration whose
│                                   type the member of its name cannot
│                                   hold, named apart (a second run).
├── namespace_calls.py              Whose function X.f(...) is beside a
│                                   value named X: the namespace's, the
│                                   type's, or a method of the value.
├── library_v5.py                   v5 rules for the code of an inlined
│                                   v5 library: V5_RULES gives every
│                                   v5->v6 change a disposition
│                                   (lowered, refused, not applicable).
├── external_requests.py            Requests with no data (other symbols,
│                                   fundamentals): the trade slice that
│                                   lowers a display-only one to na, and
│                                   the run-time missing-data reads of one
│                                   lowered onto pinned data.
├── request_objects.py              request.security of an object of the
│                                   script's own type: a request of its
│                                   fields, and the object made on the
│                                   chart.
├── requested_arrays.py             An array that request.security has not
│                                   given yet is na, where the script asks.
├── security_contexts.py            request.security symbol/timeframe
│                                   and the helper parameters a payload
│                                   reads, resolved through helper call
│                                   paths (one context per value, and per
│                                   set of lines above the call) before
│                                   the analyzer; the functions made for
│                                   payloads that read names of the
│                                   function or block around them. What
│                                   registration cannot compute it refuses
│                                   for the chart's symbol, and opens
│                                   during the run for another one.
├── requested_lines.py              What a request asks for, written as a
│                                   line of the script ahead of it
│                                   (codegen/requested_run.py runs it).
├── request_discovery.py            transpile_full()'s requests: the
│                                   other symbols' feeds a script reads,
│                                   keyed as registration computes them or
│                                   as the script names them (after
│                                   generation; the C++ unchanged).
├── session_reads.py                The reads of a built-in name's past
│                                   (session.<flag>[k], ta.tr[1]) and the calls of
│                                   timeframe.change the generated C++ holds
│                                   (analyzer and codegen share it).
├── builtin_constants.py            The one table of Pine's builtin constants:
│                                   the type and the value of each, read by
│                                   analysis, emission and input proofs.
├── signatures.py                   Pine v6 builtin signature registry
│                                   (TA / math / str / strategy / input /
│                                    map / built-ins) — single source of
│                                    truth for kwargs + return types.
├── support_checker.py              SUPPORTED_* whitelists + NO_DATA_*
│                                   tables; raises CompileError for any
│                                   construct codegen would otherwise
│                                   silently miscompile.
├── symbols.py                      PineType / TypeSpec / Symbol / Scope
│                                   / SymbolTable
├── tv_input_choices.py             input.string options metadata
├── errors.py                       CompileError + SourceLocation +
│                                   Diagnostic + Level / Phase
├── diagnostic_codes.py             Stable diagnostic codes: a Diagnostic's
│                                   code/args are read off its text by the
│                                   ICU templates of diagnostics_catalog.json
│                                   (scripts/gen_diagnostics_catalog.py adds a
│                                   code per new template; the pin in
│                                   tests/fixtures/diagnostic_codes_pin.json
│                                   never changes a code's meaning).
├── pine_spelling.py                String-literal-safe helpers for the Pine
│                                   spellings of TA ctor args (inline
│                                   input calls kept whole; see quirk 10)
├── method_binding.py               Typed Pine methods inventoried before
│                                   analysis, bound in source order.
├── function_overloads.py           Which definition of a repeated name a call
│                                   means, by type and qualifier: each one gets
│                                   a name of its own before the support check.
├── written_types.py                The type a script's declarations show for
│                                   a method's receiver: a table, which has no
│                                   C++ value, is told by it.
├── unread_results.py               The functions whose result no call reads:
│                                   they do not give out the object or the
│                                   collection their last line sets.
├── analyzer/
│   ├── base.py        (~10.8k loc) Analyzer class — workhorse.
│   ├── call_handlers.py            Per-call-namespace lowering helpers.
│   ├── contracts.py                AnalyzerContext + sub-info dataclasses.
│   ├── growth.py                   Asks how far a script grows before the
│   │                               analyzer copies the state of a function
│   │                               or follows the names a request reads.
│   ├── silent_values.py            Finds what the C++ leaves out or holds
│   │                               as zero, for a warning at its place.
│   ├── tables.py                   TA_CLASS_MAP, TA_PERIOD_ARG,
│   │                               TA_TUPLE_RETURNS, TA_MULTI_CTOR,
│   │                               TA_NO_CTOR, BUILTIN_VARS, BAR_FIELDS,
│   │                               SKIP_FUNCS.
│   ├── types.py                    Type-inference utilities.
│   └── diagnostics.py              Analyzer warning/error emission.
└── codegen/
    ├── base.py        (~8.1k loc)  CodeGen class — class-member layout,
    │                               include set, _matrix_vars / _array_vars
    │                               / _map_vars detection.
    ├── emit_top.py                 #include block, extern "C" wrappers,
    │                               strategy_create / run_backtest_full /
    │                               strategy_set_input layouts; the
    │                               strategy_declares_bar_magnifier()
    │                               export of a script that declares
    │                               use_bar_magnifier = true (the host
    │                               picks the feed and run parameters).
    ├── visit_stmt.py               Statement-level visitors (var decl,
    │                               assign, if/for/while/switch).
    ├── visit_expr.py               Expression-level visitors (literals,
    │                               operators, ternary, member access).
    ├── visit_call.py               Function-call dispatch: writes the C++
    │                               for each of Pine's functions.
    ├── marked_calls.py             Calls and expressions with a history mark,
    │                               written before their statement, and the
    │                               variables whose history a bar can skip.
    ├── ta.py                       TA call-site allocation + compute()
    │                               vs recompute() emission.
    ├── security.py    (~16.9k loc) request.security / _lower_tf plumbing.
    ├── requested_run.py            Runs the chart's own text of a request's
    │                               lines on the requested bars, with the
    │                               request's copies of what they name.
    ├── request_sources.py          What the value of a request comes from:
    │                               the values of the strategy among it are
    │                               the chart's, and a warning names them.
    │                               The support checker refuses those that
    │                               TradingView refuses.
    ├── tables.py      (~2.3k loc)  Static dispatch tables: BAR_BUILTINS,
    │                               TA_*, ARRAY_METHODS, MAP_METHODS,
    │                               MATRIX_METHODS, MATRIX_RETURNING_METHODS,
    │                               MATH_FUNC_MAP, STR_FUNC_MAP, …
    ├── types.py                    Codegen-side type inference
    │                               (_infer_type returns a C++ type STRING
    │                               like "std::string" / "double" / "int" /
    │                               "PineMatrix"). Used to gate emission
    │                               choices that the analyzer's PineType
    │                               enum is too coarse for.
    ├── read_conditions.py          The comparisons that hold where the script
    │                               reads a name, for the bounds of a whole
    │                               number.
    ├── value_types.py              The types that one value can have, and how
    │                               the C++ holds each and a missing one.
    ├── tv_number_format.py         TU-local numeric formatter emitted for
    │                               str.tostring / str.format / log.* /
    │                               array.join of floats.
    ├── tv_string_units.py          TU-local UTF-16 unit counting and cutting
    │                               emitted for str.length / str.pos /
    │                               str.substring.
    ├── input.py                    input.* / `input()` lowering.
    ├── constant_fold.py            Bounded numeric folding of constructor
    │                               expressions, without Python execution.
    ├── date_text.py                timestamp(text): the reader of a text that
    │                               is known before the first bar, and the C++
    │                               reader of one that can change.
    ├── settled_texts.py            Which of these two a text goes to: the
    │                               texts the script alone decides, followed
    │                               through names, functions and tuples.
    ├── lent_texts.py               The names and comments of trades, which the
    │                               C++ reads where the engine keeps them, and
    │                               the places that make a string of one.
    ├── loop_passes.py              Finds the loops over closed trades that go
    │                               on behind the passes that they have made,
    │                               and the C++ class that keeps those.
    ├── drawing.py                  Drawing objects as data (line / box /
    │                               label / linefill arenas) and their
    │                               lifetime rules (DRAWING_LIFETIME_CPP,
    │                               LINEFILL_CPP).
    ├── helpers_syminfo.py          The C++ helpers that ask the engine for the
    │                               prefix and the ticker of a ticker ID.
    ├── heikinashi.py               C++ helpers that tell which candles a
    │                               ticker id names and form the candles of
    │                               a lower timeframe.
    ├── memory_sites.py             The strategy_memory_sites receipt: the
    │                               lists a program can hold at one time,
    │                               noted where the emitter writes them.
    ├── object_memory.py            Frees the objects of a script's own
    │                               types: one form for each kind of holder.
    ├── object_places.py            Finds the loops that free objects while a
    │                               calculation runs, and the names that hold
    │                               objects there.
    ├── array_names.py              Finds the scripts that change an array which
    │                               the C++ would hold as two; their copies of
    │                               an array are names of it (array_slice.py).
    ├── host_members.py             GENERATED by scripts/gen_host_members.py:
    │                               the host members the generated class
    │                               reads (reserved script names).
    └── helpers.py                  CPP_RESERVED + small text helpers.
tests/
├── _compile.py                     Helper that runs `g++ -fsyntax-only`
│                                   against the engine headers; reads
│                                   PINEFORGE_ENGINE_INCLUDE (else a sibling
│                                   checkout), PINEFORGE_EIGEN_INCLUDE,
│                                   PINEFORGE_GENERATED_INCLUDE,
│                                   PINEFORGE_ENGINE_LIB and CXX.
│                                   Cleanly skips when env is missing.
│                                   STRATEGY_FP_FLAGS (-ffp-contract=off,
│                                   as the engine builds) goes on every
│                                   compile that emits a strategy TU.
├── _e2e.py                         Shared harness of the test_e2e_*.py
│                                   modules: transpile through gate/glue.py
│                                   transpile_json, build the TU against the
│                                   built runtime, run the engine's
│                                   run_strategy.py on the corpus 15m feed
│                                   (inputs.json overrides, @pf-trace);
│                                   reference_codegen() transpiles with
│                                   another commit's codegen (git archive).
├── _list_memory.py                 A program's text without its list checks,
│                                   its strategy_memory_sites receipt, the
│                                   list ends in its settings receipt, the
│                                   end of its strings and what frees its
│                                   objects, for tests that pin older text.
├── test_compile_smoke.py           Hand-picked Pine snippets that hit
│                                   every dispatch lane; 5 regression
│                                   tests for once-broken paths
│                                   (year(time), matrix-returning methods,
│                                    str.format double-wrap, a cloned
│                                    no-ctor TA through a dead caller,
│                                    top-level fixnan vs a function's).
├── test_compile_corpus.py          Parametrized over every
│                                   corpus/<bucket>/<strategy>/strategy.pine
│                                   from a sibling pineforge-engine
│                                   checkout; collection size follows
│                                   the checked-out public corpus (314 of
│                                   its 325 strategy.pine files at engine
│                                   main 35db01c8: the 11 in deeper
│                                   directories are not collected).
├── test_official_surface.py        Locks SUPPORTED_* and signatures.* to
│                                   the Pine v6 official inventory
│                                   (sourced from user-pinescript-docs MCP).
├── test_ta_official_surface.py     Same idea, ta.*-specific (predates
│                                   the cross-namespace file).
├── test_support_checker.py         Per-rule support-checker behaviour.
├── test_codegen_new.py     (~2k loc)  Substring assertions on emitted C++.
├── test_signatures.py              Signature-registry unit tests.
└── test_{lexer,parser,analyzer,symbols,errors,…}.py
```

