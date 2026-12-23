"""PineScript v6 to C++ transpiler."""

from collections.abc import Mapping

from .lexer import Lexer
from .parser import Parser
from .analyzer import Analyzer
from .analyzer.callable_history_names import (
    restore_callable_diagnostics as _restore_authored_names,
    separate_builtin_script_declarations as _separate_builtin_script_declarations,
)
from .analyzer.qualifiers import settle_requested_direction
from .analyzer.value_bindings import ValueBindings
from .array_binding import bind_array_namespace_calls
from .codegen import CodeGen
from .codegen.capacities import validate_codegen_options as _validate_codegen_options
from .constant_places import ConstantPlaces
from .cpp_allowlist import REASONS, check_generated_cpp
from .diagnostic_codes import diagnostics_catalog, render_diagnostic
from .errors import (
    CodegenInvariantError, CompileError, Diagnostic, Level, Phase, SourceLocation,
)
from .external_requests import lower_no_data_requests
from .builtin_keywords import bind_builtin_keywords
from .finite_ta_length import expand_finite_choice_extrema_lengths
from .function_overloads import bind_scalar_overloads, bind_table_methods
from .input_keys import assign_input_keys
from .left_grouping import LeftGrouping
from .library_inline import inline_libraries, require_main_script
from .limits import (
    TimeBudget, check_ast_depth, check_source_size, ensure_recursion_headroom,
)
from .method_binding import validate_call_argument_order
from .pragmas import extract_pf_trace_pragmas
from .request_discovery import discover_requests, request_sites
from .request_feed_inventory import build_request_feed_inventory
from .security_contexts import (
    OMITTED_REQUESTS, mark_payload_helpers, omit_request_helpers,
    specialize_method_security_payloads, specialize_security_contexts,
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
              loop_timeout_ms: int | None = None):
    """Run the pipeline (``_generate_tree``) with sums and products grouped
    from the left (``left_grouping``) and constants rounded (``constant_places``).

    A refusal quotes the script as it is written: if one of the two changed the
    tree, the written tree gives the refusal, or the result if it has none."""
    budget = TimeBudget(filename)
    grouping, places = LeftGrouping(), ConstantPlaces()
    options = {"history_capacity": history_capacity, "drawing_capacity": drawing_capacity,
               "loop_timeout_ms": loop_timeout_ms}
    try:
        return _generate_tree(pine_source, check_support, filename, libraries,
                              grouping, places, budget, **options)
    except CompileError:
        if not (grouping.used or places.used):
            raise
    return _generate_tree(pine_source, check_support, filename, libraries,
                          None, None, budget, **options)


def _generate_tree(pine_source: str, check_support: bool, filename: str,
                   libraries: Mapping[str, str] | None,
                   grouping: LeftGrouping | None, places: ConstantPlaces | None,
                   budget: TimeBudget, *,
                   history_capacity: int | None, drawing_capacity: int | None,
                   loop_timeout_ms: int | None):
    """The pipeline, first without the per-call clones of functions that read
    a ``session.<flag>[k]``, as scripts compiled before such reads were
    supported; then again with the functions whose reads that C++ holds
    cloned as well, until the C++ asks for no more (a clone can make a
    caller's read reach the C++: its callers are cloned per call site, which
    can retype their parameters). A read in an argument the codegen leaves
    out never costs a clone (the clones of a function called along a deep
    call tree grow with every path to it).

    Each pass inlines the libraries the script imports before the support
    check (``library_inline``). A declaration in a top-level block whose type
    the member of its name cannot hold gets a name of its own, and the
    pipeline runs again (``block_locals``). It also runs again when the script
    copies objects whose array fields were stored apart: their types take the
    storage an object shares with its copy (``codegen/retained_alias.py``).

    Returns ``(codegen, ctx, cpp, support_diagnostics, sites)``: ``sites``
    are the requests of another symbol's data the support checker lowered
    (``request_discovery.request_sites``)."""
    _validate_codegen_options(history_capacity, drawing_capacity, loop_timeout_ms, filename)
    clones: frozenset[str] = frozenset()
    renamed: frozenset = frozenset()
    excluded_string_replays: frozenset[int] = frozenset()
    copied_types: frozenset[str] = frozenset()
    unbound_requests: set[tuple[str, int, int]] = set()
    omitted_requests: list[tuple[str, Diagnostic]] = []
    while True:
        ast, pragmas, budget = _parse_bounded(pine_source, filename, budget)
        ast = inline_libraries(ast, pine_source, libraries=libraries,
                               filename=filename, budget=budget)
        if unbound_requests:
            mark_payload_helpers(ast, unbound_requests)
        ast = bind_scalar_overloads(ast, budget=budget)
        rename_block_locals(ast, renamed)
        if omitted_requests:
            omit_request_helpers(ast, {owner for owner, _ in omitted_requests})
        support_diagnostics = [warning for _, warning in omitted_requests]
        if check_support:
            support_diagnostics.extend(_support_diagnostics(ast, filename=filename))
            _restore_authored_names(ast, support_diagnostics)
            if any(d.level == Level.ERROR for d in support_diagnostics):
                raise CompileError(support_diagnostics)
        budget.check(phase=Phase.ANALYZER)
        if grouping is not None:
            grouping.apply(ast, pragmas, filename, budget)
        bindings = ValueBindings(ast, filename, budget)
        bindings.resolve()
        settle_requested_direction(ast, bindings.declaration_bindings, filename, budget)
        if places is not None:
            places.apply(ast, bindings, budget)
        # Freeze declaration keys before request copies and TA argument text
        # lose the original input call's identity.
        assign_input_keys(ast, budget)
        sites = request_sites(ast)
        # Name a script-scope declaration apart from the built-in variable it
        # is spelled like while every read is still where the script wrote
        # it: the lowerings below copy reads into other scopes.
        authored_ast = ast
        _separate_builtin_script_declarations(ast, bindings, pragmas)
        bind_array_namespace_calls(ast)
        bind_table_methods(ast, budget)
        try:
            ast = lower_no_data_requests(ast, bindings)
            del bindings
            ast = specialize_security_contexts(ast, filename=filename)
            ast = expand_finite_choice_extrema_lengths(bind_builtin_keywords(ast))
        except CompileError as error:
            # A refusal names the variable as the script wrote it.
            if _restore_authored_names(authored_ast, error.diagnostics):
                error.args = CompileError(error.diagnostics).args
            raise
        del authored_ast
        check_ast_depth(ast, filename)
        budget.check(phase=Phase.ANALYZER)
        ctx = Analyzer(
            ast, filename=filename, budget=budget, session_clones=clones,
            excluded_string_replays=excluded_string_replays,
        ).analyze(trace_pragmas=pragmas)
        # Pine checks even the functions it never runs. Once their arguments
        # and bodies have been checked, start with a clean tree so no input,
        # call-site numbering or request registration survives their removal.
        omissions = (ast.annotations or {}).get(OMITTED_REQUESTS)
        if omissions:
            omitted_requests.extend(omissions)
            del ast, ctx, sites
            continue
        # Typed receiver dispatch is known only after analysis. Resolve method
        # payload arguments with those bindings, then type the rewritten bodies.
        try:
            specialized = specialize_method_security_payloads(
                ast, ctx.method_call_bindings, filename=filename)
        except CompileError as error:
            if _restore_authored_names(ast, error.diagnostics):
                error.args = CompileError(error.diagnostics).args
            raise
        if specialized:
            del ctx
            ast = expand_finite_choice_extrema_lengths(bind_builtin_keywords(ast))
            check_ast_depth(ast, filename)
            ctx = Analyzer(
                ast, filename=filename, budget=budget, session_clones=clones,
                excluded_string_replays=excluded_string_replays,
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
            gen = CodeGen(ctx, budget=budget, **options)
            cpp = gen.generate()
        except CompileError as error:
            if getattr(error, "limit", False):
                raise
            copied = getattr(error, "copied_types", frozenset()) - copied_types
            if copied:
                copied_types |= copied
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
            if refused - excluded_string_replays:
                excluded_string_replays = excluded_string_replays.union(refused)
                continue
            # An evaluator can already bind some parameter reads (including
            # history indices). Only ask for additional specialization when
            # emission actually needed a binding. Each site can ask once.
            request = getattr(error, "unbound_request", None)
            if request is not None and request not in unbound_requests:
                unbound_requests.add(request)
                continue
            raise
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
              loop_timeout_ms: int | None = None) -> str:
    """Transpile PineScript v6 source code to C++ code.

    Semantic rules enforced in :class:`Analyzer` (before codegen), including:
    user ``enum`` blocks must appear **above** ``input.enum(Enum.member, ...)`` uses.

    Before analysis, :func:`support_checker.check_support_or_raise` rejects
    scripts that use language constructs PineForge cannot faithfully execute
    (e.g. ``indicator()`` declarations, ``request.seed``, disallowed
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
            In milliseconds (1 to 2147483647; None selects 2000).

    Returns:
        Generated C++ source string.
    """
    _gen, _ctx, cpp, _support, _sites = _generate(
        pine_source, check_support, filename, libraries,
        history_capacity=history_capacity, drawing_capacity=drawing_capacity,
        loop_timeout_ms=loop_timeout_ms,
    )
    return cpp


def transpile_full(pine_source: str, *, check_support: bool = True,
                   filename: str = "<input>",
                   libraries: Mapping[str, str] | None = None,
                   history_capacity: int | None = None,
                   drawing_capacity: int | None = None,
                   loop_timeout_ms: int | None = None) -> dict:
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
        loop_timeout_ms=loop_timeout_ms,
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
                                     loop_timeout_ms: int | None = None) -> dict:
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
        loop_timeout_ms=loop_timeout_ms,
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
