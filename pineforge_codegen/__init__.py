"""PineScript v6 to C++ transpiler."""

from collections.abc import Mapping

from .lexer import Lexer
from .parser import Parser
from .analyzer import Analyzer
from .analyzer.callable_history_names import (
    restore_callable_diagnostics as _restore_authored_names,
    separate_builtin_script_declarations as _separate_builtin_script_declarations,
)
from .analyzer.qualifiers import write_requested_constants
from .analyzer.value_bindings import ValueBindings
from .array_binding import PresentReads, bind_array_namespace_calls, name_present_reads
from .codegen import CodeGen
from .codegen.capacities import validate_codegen_options as _validate_codegen_options
from .codegen.requested_run import NoRequestedRun
from .codegen.types import selection_queries as _selection_queries
from .constant_places import ConstantPlaces
from .cpp_allowlist import REASONS, check_generated_cpp
from .diagnostic_codes import diagnostics_catalog, render_diagnostic
from .errors import (
    CodegenInvariantError, CompileError, Diagnostic, Level, Phase, SourceLocation,
)
from .external_requests import OpenedRequests, lower_no_data_requests
from .builtin_keywords import bind_builtin_keywords
from .function_overloads import bind_scalar_overloads, bind_table_methods
from .input_keys import assign_input_keys
from .left_grouping import LeftGrouping
from .library_inline import inline_libraries, require_main_script
from .library_v5 import carry_missing_bools
from .limits import (
    TimeBudget, check_ast_depth, check_source_size, ensure_recursion_headroom,
)
from .method_binding import validate_call_argument_order
from .pragmas import extract_pf_trace_pragmas
from .request_discovery import discover_requests, request_sites
from .request_feed_inventory import build_request_feed_inventory
from .request_objects import ListsCanBeNa, lower_requested_objects
from .requested_arrays import tell_missing_arrays
from .requested_lines import (
    give_charts_values, loop_names_in_requests, requests_without_lines, write_chart_turns,
    write_requested_lines,
)
from .security_contexts import (
    PayloadNames, request_key, specialize_method_security_payloads, specialize_security_contexts,
)
from .block_locals import rename_block_locals
from .support_checker import check_support as _support_diagnostics
from .support_checker import check_support_or_raise


def _parse_bounded(pine_source: str, filename: str, budget: TimeBudget | None = None):
    ensure_recursion_headroom()
    check_source_size(pine_source, filename)
    budget = budget or TimeBudget(filename)
    # Normalize once before the pre-pass; all stages use the lexer's text.
    lexer = Lexer(pine_source, filename=filename, budget=budget)
    # The directive is already bound, even if the body cannot be tokenized.
    require_main_script(lexer.tokens, filename)
    pine_source = lexer.source
    pragmas = extract_pf_trace_pragmas(
        pine_source, filename=filename, budget=budget,
    )
    budget.check(phase=Phase.LEXER)
    tokens = lexer.tokenize()
    budget.check(phase=Phase.LEXER)
    ast = Parser(tokens, filename=filename, budget=budget).parse()
    check_ast_depth(ast, filename)
    budget.check(phase=Phase.PARSER)
    validate_call_argument_order(ast, filename=filename)
    return ast, pragmas, budget


def _generate(pine_source: str, check_support: bool, filename: str,
              libraries: Mapping[str, str] | None = None, *,
              history_capacity: int | None = None,
              drawing_capacity: int | None = None,
              loop_timeout_ms: int | None = None,
              expansion_limit: int | None = None):
    """Translate the script (``_generate_named``). A request it opens while it
    runs, and whose expression no pass can lower for bars chosen then, is no
    reason to refuse it: the translation starts over with that request given
    up (``OpenedRequests``). It also starts over where an object of a request
    can have ``na`` in place of an array (``ListsCanBeNa``)."""
    opened = OpenedRequests()
    script = (pine_source, check_support, filename, libraries,
              TimeBudget(filename, expansion_limit), opened)
    options = {"history_capacity": history_capacity, "drawing_capacity": drawing_capacity,
               "loop_timeout_ms": loop_timeout_ms, "na_lists": frozenset()}
    while True:
        try:
            return _generate_named(script, options)
        except ListsCanBeNa as found:
            options["na_lists"] |= found.fields
        except CompileError as error:
            if not opened.refused(error):
                raise


def _generate_named(script: tuple, options: dict):
    """Run the pipeline (``_generate_tree``), and once more where a request
    needs lines of the script on the requested bars, or refuses the script
    (``_generate_requested_lines``). Failing that, once more with functions
    made for the requests (``security_contexts._RequestFunctions``) where a
    payload takes a name of the function around its request and the first
    translation refuses the script or gives every call one value. What the
    script gets first stands if none of them can translate it. A refusal that
    waits for the C++ knows the requests that need such lines
    (``_settle_unread_names``); any other one leaves each of them in question.
    If a script is refused all the same, or a request is left without the lines
    that it needs, a request inside another one gets lines too
    (``PayloadNames.nested``).
    The translation that stands says what its requests change without the chart
    (``settle_chart_turns``), and which of them give an object that the chart
    can't get (``settle_requested_objects``). Where the script would be refused and a
    request changes a list or an object, a last one follows the whole way to each request
    (``_generate_whole_way``)."""
    payloads = PayloadNames()
    result = refusal = None
    try:
        result = _generate_tree(*script, payloads=payloads, **options)
    except CompileError as error:
        if getattr(error, "limit", False) or not payloads.requests:
            raise
        refusal = error
    wanted = (result[0].requests_to_run if refusal is None
              else getattr(refusal, "requests_to_run", payloads.requests))
    answer = _generate_requested_lines(script, options, wanted | payloads.hiding, payloads)
    if answer is None and (payloads.wrong or refusal is not None and payloads.left):
        try:
            answer = _generate_tree(*script, payloads=PayloadNames(made=True), **options)
        except Exception as error:  # noqa: BLE001 -- the first answer stands unless out of budget
            if getattr(error, "limit", False):
                raise
    first = answer or result
    if payloads.asks_inside and (first is None or first[0].requests_to_run):
        nested = _generate_requested_lines(
            script, options, payloads.requests, payloads, nested=True)
        # No line of the chart changes what an inner request changes (``turnless``).
        if nested is not None and not nested[0].turnless and (
                first is None or not nested[0].requests_to_run):
            answer = nested
    try:
        if answer is None:
            if refusal is not None:
                raise refusal
            answer = result
        answer[0].settle_chart_turns()
        answer[0].settle_requested_objects()
    except CompileError:
        answer = _generate_whole_way(script, options, payloads, wanted)
        if answer is None:
            raise
    return answer


def _generate_whole_way(script: tuple, options: dict, payloads: PayloadNames, wanted):
    """The translation in which each request runs the lines above every step of the way to
    it (the docstring of ``requested_lines``), for a script that is refused without it.
    ``payloads`` of the first translation knows the requests that change a list or an object
    (``turnless``). A request inside another one gets lines, too, if none of the two changes
    anything without the chart. None where there is no such request or no such translation, or
    where the chart or a request would still miss a change."""
    changing = {request_key(request) for request, *_change in payloads.turnless}
    for nested in (False, True) if changing else ():
        answer = _generate_requested_lines(
            script, options, wanted | payloads.hiding | changing, payloads,
            nested=nested, whole_way=True) if payloads.asks_inside or not nested else None
        if answer is None or nested and any(
                anew is not None for _request, _name, anew, _place in answer[0].turnless):
            continue
        try:
            answer[0].settle_chart_turns()
            answer[0].settle_requested_objects()
        except CompileError:
            continue
        return answer
    return None


def _generate_requested_lines(script: tuple, options: dict, wanted, found: PayloadNames, *,
                              nested: bool = False, whole_way: bool = False):
    """The translation in which lines of the script work out what the requests
    ``wanted`` ask for (``requested_lines``), None where there is none. A
    request whose lines can't run on the requested bars is left out, and the
    others are tried again. ``found`` says whether a payload can need a function made
    for it, and is told whether such a function makes a request itself.
    ``nested``: a request inside another one gets lines, too. ``whole_way``: as in
    ``PayloadNames``; each request that a change reaches gets lines, and any can need
    such a function.

    What the chart works out in a line that a bar can pass by can take the lines
    from a request below it. Then the chart leaves that out, and a warning says so
    (``settle_chart_turns``)."""
    runs, left_out, every_bar_alone = set(wanted), set(), False
    while runs:
        payloads = PayloadNames(made=found.left or whole_way, runs=frozenset(runs), nested=nested,
                                every_bar_alone=every_bar_alone, whole_way=whole_way)
        try:
            answer = _generate_tree(*script, payloads=payloads, **options)
        except ListsCanBeNa:
            raise
        except NoRequestedRun as error:
            stopped = runs & error.requests
        except Exception as error:  # noqa: BLE001 -- the first answer stands
            if getattr(error, "grown", False) and not nested and not whole_way:
                raise
            if getattr(error, "limit", False):
                return None
            lines = {(at.file, at.line) for finding in getattr(error, "diagnostics", ())
                     if finding.level == Level.ERROR and (at := finding.location) is not None}
            # A refusal inside a function names the request that needs it, too.
            place = getattr(error, "request_place", None)
            stopped = {request for request in runs if request[:2] in lines or request == place}
        else:
            more = set(answer[0].requests_to_run)
            if whole_way:
                more.update(request_key(request) for request, *_change in answer[0].turnless)
            if more := more - runs - left_out:
                runs |= more
                continue
            if not payloads.turns_passed_by or runs.isdisjoint(answer[0].requests_to_run):
                return answer
        finally:
            found.asks_inside = found.asks_inside or payloads.asks_inside
        if payloads.turns_passed_by:
            every_bar_alone = True
            continue
        if not stopped:
            return None
        left_out |= stopped
        runs -= stopped
    return None


def _generate_tree(*script, **options):
    """Run the pipeline (``_run_pipeline``) with constants rounded
    (``constant_places``).

    A refusal quotes the script as it is written: if the rounding changed the
    tree, the written tree gives the refusal, or the result if it has none.
    A script that has grown past its limit grows the same way again.

    It runs again with ``a`` for each ``a[0]`` that has to be the array itself
    (``array_binding.name_present_reads``)."""
    places, present = ConstantPlaces(), frozenset()
    while True:
        try:
            return _run_pipeline(*script, places=places, present=present, **options)
        except PresentReads as found:
            present |= found.reads
        except CompileError as error:
            if places is None or not places.used or getattr(error, "grown", False):
                raise
            places = None


def _run_pipeline(pine_source: str, check_support: bool, filename: str,
                  libraries: Mapping[str, str] | None, budget: TimeBudget,
                  opened: OpenedRequests, *, places: ConstantPlaces | None,
                  present: frozenset, payloads: PayloadNames,
                  history_capacity: int | None, drawing_capacity: int | None,
                  loop_timeout_ms: int | None, na_lists: frozenset = frozenset()):
    """The pipeline, first without the per-call clones of functions that read
    a ``session.<flag>[k]``, as scripts compiled before such reads were
    supported; then again with the functions whose reads that C++ holds
    cloned as well, until the C++ asks for no more (a clone can make a
    caller's read reach the C++: its callers are cloned per call site, which
    can retype their parameters). A read in an argument the codegen leaves
    out never costs a clone (the clones of a function called along a deep
    call tree grow with every path to it).

    Each pass inlines the libraries the script imports before the support
    check (``library_inline``), and groups sums and products from the left
    after it (``left_grouping``). A declaration in a top-level block whose type
    the member of its name cannot hold gets a name of its own, and the
    pipeline runs again (``block_locals``). It also runs again when the script
    copies objects whose array fields were stored apart: their types take the
    storage an object shares with its copy (``codegen/retained_alias.py``).
    And once more when a field write or array search needs point identity: then
    everything that holds a point holds it by its name (``codegen/drawing.py``).
    Where it would refuse a parameter that a request's evaluator cannot read,
    it runs once more, and each history offset a payload reads from a
    parameter takes the caller's value (``security_contexts``). Where it would
    refuse a script whose request takes a timeframe that only a call such as
    ``time("60")`` moves, it starts again with that timeframe worked out once,
    before the first bar. And it runs again without the requests ``opened``
    gives up, and with 64 bits for an array of 32 that a number is written to
    which may not fit.

    Returns ``(codegen, ctx, cpp, support_diagnostics, sites)``: ``sites``
    are the requests of another symbol's data the support checker lowered
    (``request_discovery.request_sites``)."""
    _validate_codegen_options(history_capacity, drawing_capacity, loop_timeout_ms, filename,
                              budget.expansion_limit)
    clones: frozenset[str] = frozenset()
    renamed: frozenset = frozenset()
    excluded_string_replays: frozenset[int] = frozenset()
    copied_types: frozenset[str] = frozenset()
    wide_stores: frozenset = frozenset()
    points_have_names = False
    offsets_by_value = False
    timeframes_move = True
    while True:
        budget.forget_sizes()
        ast, pragmas, budget = _parse_bounded(pine_source, filename, budget)
        payloads.clear(pragma.expr_node for pragma in pragmas)
        ast = inline_libraries(ast, pine_source, libraries=libraries,
                               filename=filename, budget=budget)
        name_present_reads(ast, present)
        ast = bind_scalar_overloads(ast, budget=budget)
        carry_missing_bools(ast, budget)
        rename_block_locals(ast, renamed)
        write_requested_constants(ast, filename, budget)
        support_diagnostics = []
        if check_support:
            support_diagnostics = _support_diagnostics(
                ast, filename=filename, given_up=opened.given_up)
            _restore_authored_names(ast, support_diagnostics)
            if any(d.level == Level.ERROR for d in support_diagnostics):
                raise CompileError(support_diagnostics)
        budget.check(phase=Phase.ANALYZER)
        bindings = ValueBindings(ast, filename, budget)
        bindings.resolve()
        if places is not None:
            places.apply(ast, bindings, budget)
        # After the constants: it puts some side by side that the script keeps apart.
        grouping = LeftGrouping()
        grouping.apply(ast, pragmas, filename, budget)
        if grouping.used:
            bindings = ValueBindings(ast, filename, budget)
            bindings.resolve()
        # Freeze declaration keys before request copies and TA argument text
        # lose the original input call's identity.
        assign_input_keys(ast, budget)
        sites = request_sites(ast, payloads.traced)
        give_charts_values(ast)
        # No later pass has another way for them.
        if refused := loop_names_in_requests(ast, payloads.traced):
            _restore_authored_names(ast, refused)
            raise CompileError(refused)
        # Name a script-scope declaration apart from the built-in variable it
        # is spelled like while every read is still where the script wrote
        # it: the lowerings below copy reads into other scopes.
        authored_ast = ast
        _separate_builtin_script_declarations(ast, bindings, pragmas)
        bind_array_namespace_calls(ast)
        bind_table_methods(ast, budget)
        try:
            ast = lower_no_data_requests(ast, bindings)
            tell_missing_arrays(ast)
            lower_requested_objects(ast, payloads, na_lists)
            write_chart_turns(ast, payloads)
            del bindings
            ast = specialize_security_contexts(
                ast, filename=filename, offsets_by_value=offsets_by_value, budget=budget,
                payloads=payloads)
            ast = bind_builtin_keywords(ast)
            write_requested_lines(ast, payloads)
        except CompileError as error:
            opened.read(ast)
            # A refusal names the variable as the script wrote it.
            if _restore_authored_names(authored_ast, error.diagnostics):
                error.args = CompileError(error.diagnostics).args
            raise
        opened.read(ast)
        del authored_ast
        check_ast_depth(ast, filename)
        budget.check(phase=Phase.ANALYZER)
        ctx = Analyzer(
            ast, filename=filename, budget=budget, session_clones=clones,
            excluded_string_replays=excluded_string_replays, present_reads=present,
        ).analyze(trace_pragmas=pragmas)
        # Typed receiver dispatch is known only after analysis. Resolve request
        # contexts and payloads with those bindings, then type the rewritten bodies.
        try:
            specialized = specialize_method_security_payloads(
                ast, ctx.method_call_bindings, filename=filename,
                offsets_by_value=offsets_by_value, budget=budget, payloads=payloads)
        except CompileError as error:
            opened.read(ast)
            if _restore_authored_names(ast, error.diagnostics):
                error.args = CompileError(error.diagnostics).args
            raise
        if specialized:
            # Only now can a method argument turn out to vary from bar to bar.
            opened.read(ast)
        # The requests that methods lead to can have lines of their own now.
        specialized |= write_requested_lines(ast, payloads, ctx.method_call_bindings)
        if left := requests_without_lines(ast, payloads):
            raise NoRequestedRun(left)
        if specialized:
            del ctx
            ast = bind_builtin_keywords(ast)
            check_ast_depth(ast, filename)
            ctx = Analyzer(
                ast, filename=filename, budget=budget, session_clones=clones,
                excluded_string_replays=excluded_string_replays, present_reads=present,
            ).analyze(trace_pragmas=pragmas)
        budget.check(phase=Phase.ANALYZER)
        try:
            options = {}
            if history_capacity is not None:
                options["history_capacity"] = history_capacity
            if drawing_capacity is not None:
                options["drawing_capacity"] = drawing_capacity
            if loop_timeout_ms is not None:
                options["loop_timeout_ms"] = loop_timeout_ms
            if copied_types:
                options["copied_types"] = copied_types
            if wide_stores:
                options["wide_stores"] = wide_stores
            if na_lists:
                options["na_lists"] = na_lists
            if points_have_names:
                options["points_have_names"] = True
            if not timeframes_move:
                ctx.moving_timeframe_calls = None
            with _selection_queries():
                gen = CodeGen(ctx, budget=budget, **options)
                try:
                    cpp = gen.generate()
                except (CompileError, CodegenInvariantError) as error:
                    # What is refused can be a read that has the type of another
                    # block's variable. With names of their own it has its own.
                    if (getattr(error, "limit", False)
                            or not gen.block_locals_needing_names - renamed):
                        raise
                    cpp = None
        except CompileError as error:
            if getattr(error, "limit", False):
                if _restore_authored_names(ast, error.diagnostics):
                    error.args = CompileError(error.diagnostics).args
                raise
            copied = getattr(error, "copied_types", frozenset()) - copied_types
            if copied:
                copied_types |= copied
                continue
            wide = getattr(error, "wide_stores", frozenset()) - wide_stores
            if wide:
                wide_stores |= wide
                continue
            # Some refusals need more than a statement (e.g. a helper's
            # bindings or a TA constructor). Ask the actual evaluator. If
            # shared member setup failed before an evaluator was reached,
            # retry with the original inventories. A genuine error still
            # propagates from that lowering; no partial C++ or state is kept.
            origin = getattr(error, "string_replay_origin", None)
            refused = ({origin} if origin is not None else {
                call.string_replay_origin for call in ctx.security_calls
                if call.string_replay_origin is not None
            })
            if refused <= excluded_string_replays:
                if offsets_by_value or not getattr(error, "unread_in_payload", False):
                    if not ctx.moving_timeframe_calls:
                        raise
                    timeframes_move = offsets_by_value = False
                    copied_types = excluded_string_replays = frozenset()
                    continue
                offsets_by_value = True
                # A function copied for its values numbers the requests anew.
                excluded_string_replays = frozenset()
                continue
            excluded_string_replays = excluded_string_replays.union(refused)
            continue
        except CodegenInvariantError as error:
            node_kind = error.node_kind
            location = getattr(error.node, "loc", None)
            if location is None:
                raise RuntimeError(
                    f"Internal error: AST node '{node_kind}' has no source "
                    "location for its missing value lowering."
                ) from error
            raise CompileError([Diagnostic(
                level=Level.ERROR, phase=Phase.CODEGEN, location=location,
                message=f"Internal error: no value lowering for AST node '{node_kind}'.",
                hint="Report this translator error to PineForge.",
            )]) from error
        budget.check(phase=Phase.CODEGEN)
        apart = gen.block_locals_needing_names - renamed
        if apart:
            renamed |= apart
            del ast, ctx, gen, cpp, sites
            continue
        if gen.needs_point_names:
            points_have_names = True
            del ast, ctx, gen, cpp, sites
            continue
        needed = gen.session_functions_needing_clones
        if not needed:
            findings = check_generated_cpp(cpp)
            if findings:
                raise CompileError([
                    Diagnostic(
                        level=Level.ERROR,
                        phase=Phase.CODEGEN,
                        location=SourceLocation(file=filename, line=1, col=1, end_col=1),
                        message=REASONS[finding.rule],
                        hint="Report this generated C++ allowlist failure to PineForge.",
                    )
                    for finding in findings[:20]
                ])
            gen.turnless, gen.unseen = payloads.turnless, payloads.unseen
            return gen, ctx, cpp, support_diagnostics, sites
        # Only uncloned functions ask, so the set grows each time and the
        # loop ends by the time every function that reads a flag at an
        # offset is cloned.
        if needed <= clones:
            raise AssertionError("a cloned function asked for session clones again")
        clones |= needed
        del ast, ctx, gen, cpp, sites


def transpile(pine_source: str, *, check_support: bool = True, filename: str = "<input>",
              libraries: Mapping[str, str] | None = None,
              history_capacity: int | None = None,
              drawing_capacity: int | None = None,
              loop_timeout_ms: int | None = None,
              expansion_limit: int | None = None) -> str:
    """Transpile PineScript v6 source code to C++ code.

    Semantic rules enforced in :class:`Analyzer` (before codegen), including:
    user ``enum`` blocks must appear **above** ``input.enum(Enum.member, ...)`` uses.

    Before analysis, :func:`support_checker.check_support_or_raise` rejects
    scripts that use language constructs PineForge cannot faithfully execute
    (e.g. ``indicator()`` declarations, a function Pine does not have, disallowed
    ``request.security`` parameters) and warns about approximated ones (e.g.
    ``bar_index``). Pass ``check_support=False`` to bypass this gate
    (experimental; intended for tests of legacy fixtures only).

    ``// @pf-trace name=expr`` pragmas are extracted from ``pine_source``
    via a pre-pass (the lexer strips comments before the parser sees them)
    and attached to the analyzer context for codegen. See
    :mod:`pineforge_codegen.pragmas` for the syntax.

    Args:
        pine_source: PineScript v6 source string.
        check_support: When True (default) the support checker runs after
            parsing and raises ``CompileError`` on any unsupported feature
            before semantic analysis or codegen.
        filename: Source name threaded into every ``SourceLocation`` so the
            ``file:line:col`` shown in ``CompileError`` (both ``str()`` and
            :meth:`~pineforge_codegen.errors.CompileError.format`) points back
            at the caller's file. Defaults to ``"<input>"``.
        libraries: The sources of the Pine libraries the script imports,
            by import path (``{"user/name/version": source_text}``); each
            import the script uses is inlined from its source (see
            :mod:`pineforge_codegen.library_inline`). ``None`` (default)
            reads them from ``$PINEFORGE_PINE_LIBRARIES`` through the
            script's own requests manifest under ``$PINEFORGE_REQUESTS_ROOT``
            (see :mod:`pineforge_codegen.pine_libraries`); with neither, an
            import is refused as before.
        history_capacity: Optional integer retention capacity (at least 2).
            Pine directives and literal constructor requirements keep priority.
            Dynamic reads use the existing coded runtime limit; see PUBLIC_CONTRACT.md.
        drawing_capacity: Optional live drawing bound (at least 1), separate
            from Pine collection counts, checked per collected type after
            collection. Typed stops require the paired engine catalog value.
        loop_timeout_ms: Wall time available to each entry of a loop. Its deadline
            is checked every 256 iterations across entries to that loop on a chart bar.
            In milliseconds (1 to 2147483647; None selects 60000).
        expansion_limit: How far the script may grow while it is converted (at
            least 1; None selects ``limits.DEFAULT_EXPANSION_LIMIT``): the parts
            of its syntax tree that are copied or written again, as those of a
            function that keeps state are for each way that leads to it. A
            script that grows further is refused; see PUBLIC_CONTRACT.md.

    Returns:
        Generated C++ source string.
    """
    _gen, _ctx, cpp, _support, _sites = _generate(
        pine_source, check_support, filename, libraries,
        history_capacity=history_capacity, drawing_capacity=drawing_capacity,
        loop_timeout_ms=loop_timeout_ms, expansion_limit=expansion_limit,
    )
    return cpp


def transpile_full(pine_source: str, *, check_support: bool = True,
                   filename: str = "<input>",
                   libraries: Mapping[str, str] | None = None,
                   history_capacity: int | None = None,
                   drawing_capacity: int | None = None,
                   loop_timeout_ms: int | None = None,
                   expansion_limit: int | None = None) -> dict:
    """Transpile like :func:`transpile`, plus the host-UI input manifest.

    Runs the pipeline (Lexer -> Parser -> support check -> Analyzer ->
    CodeGen.generate) once, again while the C++ holds a
    ``session.<flag>[k]`` read of a function not yet cloned for it (see
    ``_generate``), and returns the generated C++ alongside the data the
    cloud Studio needs to auto-build a backtest "override params" form:

    - ``cpp``: the generated C++ source (identical to :func:`transpile`).
    - ``inputs``: a list of ``InputDef`` dicts (one per global-scope
      ``input(...)`` / ``input.*(...)`` call, inline calls included, in
      source order). Each has ``title`` / ``type`` / ``default`` /
      ``supported`` (the checked-settings receipt's flag) and optionally
      ``min`` / ``max`` / ``step`` / ``options`` (omitted when the
      corresponding signature argument is absent or is not a literal the
      receipt holds); an ``input.symbol`` entry also has ``kind: "symbol"``.
      An ``input.color`` has ``type: "color"`` and an unsigned packed
      ``0xAARRGGBB`` integer default when its color expression is literal-foldable.
      See :meth:`CodeGen.extract_input_manifest`.
    - ``strategyParams``: the literal ``strategy(...)`` kwargs the analyzer
      surfaced (e.g. ``initial_capital``, ``pyramiding``).
    - ``diagnostics``: the warnings and notes (:class:`~pineforge_codegen.errors.Diagnostic`,
      ``Level.WARNING`` / ``Level.NOTE``) the support checker and the analyzer raised for a
      script that transpiled -- e.g. a read of ``bar_index``. An
      error still raises ``CompileError``, which carries nonfatal diagnostics too.
    - ``requests``: every request site that reads another symbol's feed,
      by line: its symbol and timeframe as registration computes them
      before the first bar (``literal`` / ``input`` / ``computed`` /
      ``unresolvable``; ``literal`` / ``chart`` / ``input`` / ``computed``),
      ``lookahead``, ``gaps`` and ``ignore_invalid_symbol``. A site lowered
      to ``na`` (its value reaches display sinks only) or in a helper
      nothing reaches is not listed. See
      :mod:`pineforge_codegen.request_discovery`.

    Args mirror :func:`transpile`.

    Returns:
        ``{"cpp": str, "inputs": list[dict], "strategyParams": dict,
        "diagnostics": list[Diagnostic], "requests": list[dict]}``.
    """
    gen, ctx, cpp, support_diagnostics, sites = _generate(
        pine_source, check_support, filename, libraries,
        history_capacity=history_capacity, drawing_capacity=drawing_capacity,
        loop_timeout_ms=loop_timeout_ms, expansion_limit=expansion_limit,
    )
    return {
        "cpp": cpp,
        "inputs": gen.extract_input_manifest(),
        "strategyParams": dict(ctx.strategy_params),
        "diagnostics": [d for d in (*support_diagnostics, *ctx.diagnostics)
                        if d.level in (Level.WARNING, Level.NOTE)],
        "requests": discover_requests(gen, ctx, sites),
    }


def transpile_with_request_inventory(pine_source: str, *, check_support: bool = True,
                                     filename: str = "<input>",
                                     libraries: Mapping[str, str] | None = None,
                                     primary_chart_timeframe: str | None = None,
                                     history_capacity: int | None = None,
                                     drawing_capacity: int | None = None,
                                     loop_timeout_ms: int | None = None,
                                     expansion_limit: int | None = None) -> dict:
    """Transpile like :func:`transpile_full`, plus the request-feed inventory
    bound to the C++ it returns (``pineforge_codegen.request_feed_inventory``).

    Runs the pipeline once (``_generate``) and returns six keys, the five
    :func:`transpile_full` returns computed from that one generation by the
    same expressions, and the inventory:

    - ``cpp``: the generated C++ source (identical to :func:`transpile`).
    - ``inputs``: the input manifest, as :func:`transpile_full` lists it.
    - ``strategyParams``: the literal ``strategy(...)`` kwargs, as
      :func:`transpile_full` lists them.
    - ``diagnostics``: the warnings and notes, as :func:`transpile_full` lists
      them.
    - ``requests``: the other-symbol feed projection of
      :func:`transpile_full` (``request_discovery.discover_requests``). It
      leaves out the same-ticker requests, so it is not the strategy's
      complete request list.
    - ``request_feed_inventory``: the request-feed inventory bound to ``cpp``
      (``build_request_feed_inventory``). It lists every bar request the
      compiled strategy can make, same ticker included, from the same
      registration context as ``requests``. Its ``artifact_sha256`` is null
      until the trusted compile pipeline binds it after linking with
      :func:`pineforge_codegen.request_feed_inventory.bind_request_feed_inventory`.

    :func:`transpile` and :func:`transpile_full` are unchanged.

    Args mirror :func:`transpile_full`, plus:
        primary_chart_timeframe: The chart timeframe the compiled artifact is
            bound to, as a wire token (a request that reads the chart's own
            timeframe is then that token; without it, ``unknown``). A value
            that is no wire token raises ``RequestFeedInventoryError``.

    Returns:
        ``{"cpp": str, "inputs": list[dict], "strategyParams": dict,
        "diagnostics": list[Diagnostic], "requests": list[dict],
        "request_feed_inventory": dict}``.
    """
    gen, ctx, cpp, support_diagnostics, sites = _generate(
        pine_source, check_support, filename, libraries,
        history_capacity=history_capacity, drawing_capacity=drawing_capacity,
        loop_timeout_ms=loop_timeout_ms, expansion_limit=expansion_limit,
    )
    return {
        "cpp": cpp,
        "inputs": gen.extract_input_manifest(),
        "strategyParams": dict(ctx.strategy_params),
        "diagnostics": [d for d in (*support_diagnostics, *ctx.diagnostics)
                        if d.level in (Level.WARNING, Level.NOTE)],
        "requests": discover_requests(gen, ctx, sites),
        "request_feed_inventory": build_request_feed_inventory(
            gen, ctx, sites, cpp, primary_chart_timeframe=primary_chart_timeframe),
    }
