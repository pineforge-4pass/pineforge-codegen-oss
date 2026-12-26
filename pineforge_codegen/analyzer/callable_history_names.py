"""Private spellings for callable bindings and colliding history storage."""

from collections import Counter, defaultdict
import re

from ..ast_nodes import (
    ForInStmt, ForStmt, FuncCall, FuncDef, Identifier, MemberAccess, MethodDef,
    StrategyDecl, Subscript, TupleAssign, VarDecl,
)
from ..lexer import NAME_KEYWORDS
from ..limits import iter_ast_nodes
from ..errors import Phase
from ..pine_spelling import AUTHORED_SCRIPT_NAMES
from .tables import BUILTIN_VARS


# The annotation key of the map from a private declaration spelling to the
# spelling the script authored; the code generator and the analyzer read it.
AUTHORED_LOCAL_NAMES = "authored_local_names"
# Set on a declaration whose history has a private name: the position of each
# such name among those it declares. A request's copy of a function spells
# them in another way.
OWN_HISTORY_NAMES = "own_history_names"
# Set on a program whose script-scope declarations were named apart from the
# built-ins, so a later pass over the same tree leaves them as they are.
_SCRIPT_NAMES_SEPARATED = "pf_script_builtin_names_separated"
_AUTHORED_KEYWORDS = "authored_callable_keywords"
_PARAMETER_ALIASES = "callable_parameter_aliases"
_CLONE_SUFFIX = re.compile(r"_cs|__ni")
# What ``security_contexts`` puts behind the name of a function that it copies
# for a request, or makes for one.
_REQUEST_COPY = re.compile(r"__pf(?:ctx|req)\d+")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


def _builtin_callable_local_names() -> set[str]:
    """Bare builtin variable spellings that can declare callable bindings."""
    from .. import signatures as sigs
    from ..codegen.tables import BAR_BUILTINS, BAR_FIELDS, TIME_FIELD_EXPRS
    from ..lexer import KEYWORDS

    return (
        set(BUILTIN_VARS) | set(BAR_BUILTINS) | set(BAR_FIELDS)
        | set(TIME_FIELD_EXPRS)
        | {name for name in sigs.BUILTIN_VARIABLES if "." not in name}
    ) - KEYWORDS.keys()


def _syntax_with_defaults(program):
    """Visit syntax and the callable defaults stored outside syntax children."""
    roots = [program]
    while roots:
        for node, _ in iter_ast_nodes(roots.pop()):
            yield node
            if isinstance(node, (FuncDef, MethodDef)):
                roots.extend(
                    value for value in
                    (node.annotations or {}).get("param_defaults", ())
                    if value is not None
                )


def separate_builtin_callable_locals(program, bindings) -> bool:
    """Give builtin-shadowing callable declarations ordinary, private names.

    Lexical bindings distinguish parameters, body declarations, globals and
    uses preceding a declaration. Reuse that inventory at every block depth,
    before any type or storage inventory consumes the raw spelling. A value
    whose method reads as a namespace's (``math.twice()``) takes one too, and
    so does a parameter that hides what a default reads (``hiding_a_default``;
    ``separate_namesakes`` names the other variables that do).
    """
    from .value_bindings import _declared_names

    builtin_names = (_builtin_callable_local_names() | NAME_KEYWORDS
                     | set(bindings.namespace_like_receivers.values()))
    colliding = set()
    parameter_owners = set()
    for scope in bindings.scopes:
        if bindings.budget is not None:
            bindings.budget.check(phase=Phase.ANALYZER)
        if scope.callable is None:
            continue
        for name, declarations in scope.declarations.items():
            if bindings.budget is not None:
                bindings.budget.check(phase=Phase.ANALYZER)
            if name not in builtin_names:
                continue
            for declaration in declarations:
                if bindings.budget is not None:
                    bindings.budget.check(phase=Phase.ANALYZER)
                if declaration.kind in ("parameter", "local", "loop"):
                    colliding.add((declaration.declaration, name))
                    if declaration.kind == "parameter":
                        parameter_owners.add(declaration.declaration)
    hiding = bindings.hiding_a_default()
    for node in program.body:
        if isinstance(node, (FuncDef, MethodDef)):
            own = hiding.intersection((id(node), name) for name in node.params)
            if own:
                colliding |= own
                parameter_owners.add(id(node))
    if not colliding:
        return False

    private_clone = re.compile(
        r"((?:" + "|".join(re.escape(name) for name in sorted({name for _, name in colliding}))
        + r")__pfhist[0-9]+)(?:_cs|__ni)"
    )
    taken = set()
    clone_bases = set()
    declarations = []
    # Preserve body declaration order; also reserve names and keyword labels
    # in defaults when allocating private parameter spellings.
    nodes = (_syntax_with_defaults(program) if parameter_owners
             else (node for node, _ in iter_ast_nodes(program)))
    for node in nodes:
        if bindings.budget is not None:
            bindings.budget.check(node.loc, Phase.ANALYZER)
        spellings = []
        for attr in ("name", "var", "member"):
            value = getattr(node, attr, None)
            if isinstance(value, str):
                spellings.append(value)
        for attr in ("params", "names", "vars", "members"):
            spellings.extend(value for value in (getattr(node, attr, None) or [])
                             if isinstance(value, str))
        if parameter_owners and isinstance(node, FuncCall):
            spellings.extend(node.kwargs)
        for spelling in spellings:
            taken.add(spelling)
            clone = private_clone.match(spelling)
            if clone is not None:
                clone_bases.add(clone[1])
        local_names = [
            name for name in _declared_names(node)
            if (id(node), name) in colliding
        ]
        if local_names:
            declarations.append((node, local_names))

    names = {}
    sequence = 0
    for node, local_names in declarations:
        for name in local_names:
            while True:
                if bindings.budget is not None:
                    bindings.budget.check(node.loc, Phase.ANALYZER)
                sequence += 1
                storage = f"{name}__pfhist{sequence}"
                # Reserve both directions of the existing clone namespace
                # rule without scanning all authored names per declaration.
                if (storage not in taken and storage not in clone_bases
                        and not any(
                            storage[:match.start()] in taken
                            for match in _CLONE_SUFFIX.finditer(storage)
                        )):
                    break
            taken.add(storage)
            names[(id(node), name)] = storage

    bindings.rename_declarations(names)
    authored = dict((program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}))
    for node, local_names in declarations:
        if bindings.budget is not None:
            bindings.budget.check(node.loc, Phase.ANALYZER)
        originals = {names[(id(node), name)]: name for name in local_names}
        node.annotations = {
            **(node.annotations or {}), AUTHORED_LOCAL_NAMES: originals,
        }
        authored.update(originals)
        if isinstance(node, (FuncDef, MethodDef)):
            node.params = [names.get((id(node), name), name) for name in node.params]
        elif isinstance(node, VarDecl):
            node.name = names[(id(node), node.name)]
        elif isinstance(node, TupleAssign):
            node.names = [names.get((id(node), name), name) for name in node.names]
        elif isinstance(node, ForStmt):
            node.var = names[(id(node), node.var)]
        elif isinstance(node, ForInStmt):
            if node.var:
                node.var = names.get((id(node), node.var), node.var)
            if node.vars:
                node.vars = [names.get((id(node), name), name) for name in node.vars]
    program.annotations = {
        **(program.annotations or {}), AUTHORED_LOCAL_NAMES: authored,
    }
    if parameter_owners:
        # Scalar overload identities have already been selected. Unsplit
        # groups retain their existing lookup; binders can rebind the written
        # keys when analysis and emission select different declarations.
        groups = defaultdict(list)
        for node in program.body:
            if isinstance(node, FuncDef):
                groups[node.name].append(node)
        functions = {}
        for name, definitions in groups.items():
            if not any(id(node) in parameter_owners for node in definitions):
                continue
            aliases = {}
            for node in definitions:
                aliases.update(
                    (node.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
                )
            functions[name] = definitions[-1], aliases
        for node in _syntax_with_defaults(program):
            if bindings.budget is not None:
                bindings.budget.check(node.loc, Phase.ANALYZER)
            if (not isinstance(node, FuncCall) or not node.kwargs
                    or not isinstance(node.callee, Identifier)):
                continue
            selected = functions.get(node.callee.name)
            if selected is None:
                continue
            definition, aliases = selected
            node.annotations = {
                **(node.annotations or {}), _PARAMETER_ALIASES: aliases,
            }
            remap_callable_keywords(node, definition)
    return True


def _method_receiver(call: FuncCall, method_names: set[str]) -> Identifier | None:
    """The bare value whose type supplies a user or collection method."""
    callee = call.callee
    if (isinstance(callee, MemberAccess) and callee.member in method_names
            and isinstance(callee.object, Identifier)):
        return callee.object
    return None


def _rename_declared(node, name: str, storage: str) -> None:
    """Spell ``name`` as ``storage`` where ``node`` declares it."""
    if isinstance(node, VarDecl):
        node.name = storage
    elif isinstance(node, TupleAssign):
        node.names = [storage if bound == name else bound for bound in node.names]
    elif isinstance(node, ForStmt):
        node.var = storage
    elif isinstance(node, ForInStmt):
        if node.var == name:
            node.var = storage
        if node.vars:
            node.vars = [storage if bound == name else bound for bound in node.vars]


def _rename_value_reads(root, names, method_names, budget=None) -> None:
    """Rename reads in a trace or setting just as in the script body.

    Bare function names and namespace constants keep their labels; the
    receiver of a method is a value read.
    """
    from .base import _BUILTIN_NAMESPACE_NAMES

    nodes = [node for node, _ in iter_ast_nodes(root)]
    labels = {
        id(node.object) for node in nodes
        if isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
        and node.object.name in _BUILTIN_NAMESPACE_NAMES
    }
    for node in nodes:
        if isinstance(node, FuncCall):
            if isinstance(node.callee, Identifier):
                labels.add(id(node.callee))
            elif (receiver := _method_receiver(node, method_names)) is not None:
                labels.discard(id(receiver))
    for node in nodes:
        if budget is not None:
            budget.check(node.loc, Phase.ANALYZER)
        if (isinstance(node, Identifier) and id(node) not in labels
                and node.name in names):
            node.name = names[node.name]


def separate_builtin_script_declarations(program, bindings, trace_pragmas=()) -> bool:
    """Name apart the script-scope declarations a built-in would answer for.

    A declaration of the script's top level, of one of its blocks or of one of
    its loops may take a built-in variable's name. Pine then binds every later
    read in its scope to the declaration and every other read to the built-in
    (``ValueBindings``). Generated storage and several lowerings are keyed by
    spelling instead, so the built-in answered for the declaration, or the
    declaration for the built-in, in three cases:

    * the script body reads the history of that spelling, the declaration's
      or the built-in's: one Series member of that spelling held both, and
      the built-in is pushed into it on every bar;
    * the script reads the built-in's value as well, in a function above the
      declaration or outside its block (beside it, a line above, TradingView
      refuses that): a request finds what a name holds by its spelling,
      so ``hour`` in it gave the ``hour = 9`` that stands further down;
    * its name is a built-in variable the type visit resolves by spelling
      before it consults a declaration (``Analyzer._visit_Identifier``): a
      price series (``tables.BAR_FIELDS``), whose bare read is lowered to
      the bar's field and marked as the script's only inside a callable; or
      a built-in variable that is a namespace root as well (``dayofweek``),
      whose bare read is left to the namespace handler with no binding, so
      the emitter lowers it to the built-in.

    Such a declaration, and exactly the uses bound to it, take a private
    spelling, including the receiver of a user or collection method.
    Reads bound to the built-in and namespace constants below the
    declaration (``dayofweek.monday``) keep their spelling.
    Any other declaration keeps its spelling, and a script without such a
    declaration its C++. A declaration under a namespace root that is not a
    built-in variable (``math``, ``size``, ``text``) is not one of these: no
    built-in value answers for its reads, which the emitter and the lexical
    binder already resolve to the declaration. It is named apart only where
    a method of its value reads as a namespace's, ``math.twice()``.

    This runs once per program, on the authored tree, before a lowering copies
    a read into another scope. Two readers are outside the lexical inventory:
    a trace expression, which is evaluated at the top level after the script
    body and so reads the last top-level declaration of a name, and a
    ``strategy()`` setting, which reads the declarations above it. A trace's
    history read counts as the script body's does for every declaration of
    its spelling but the one the trace reads.
    """
    from ..codegen.tables import ARRAY_METHODS, MAP_METHODS, MATRIX_METHODS
    from .base import _NAMESPACE_PREFIX_IDENTIFIERS
    from .tables import BAR_FIELDS
    from .value_bindings import _declared_names

    notes = program.annotations or {}
    if notes.get(_SCRIPT_NAMES_SEPARATED):
        return False
    budget = bindings.budget
    namespace_like = set(bindings.namespace_like_receivers.values())
    builtin_names = _builtin_callable_local_names() | NAME_KEYWORDS | namespace_like
    candidates = {}
    for scope in bindings.scopes:
        if budget is not None:
            budget.check(phase=Phase.ANALYZER)
        if scope.callable is not None or scope.kind not in ("global", "block"):
            continue
        for name, declarations in scope.declarations.items():
            if name not in builtin_names:
                continue
            for declaration in declarations:
                if declaration.kind in ("global", "local", "loop"):
                    candidates[(declaration.declaration, name)] = declaration
    if not candidates:
        return False
    program.annotations = {**notes, _SCRIPT_NAMES_SEPARATED: True}

    declared = {}
    taken = set()
    history = set()
    built_in = set()
    method_names = {stmt.name for stmt in program.body if isinstance(stmt, MethodDef)}
    method_names.update(ARRAY_METHODS, MAP_METHODS, MATRIX_METHODS)
    value_receivers = set(bindings.namespace_like_receivers)
    for node in _syntax_with_defaults(program):
        if budget is not None:
            budget.check(node.loc, Phase.ANALYZER)
        for attr in ("name", "var", "member"):
            value = getattr(node, attr, None)
            if isinstance(value, str):
                taken.add(value)
        for attr in ("params", "names", "vars", "members"):
            taken.update(value for value in (getattr(node, attr, None) or [])
                         if isinstance(value, str))
        if isinstance(node, FuncCall):
            taken.update(node.kwargs)
            receiver = _method_receiver(node, method_names)
            if receiver is not None:
                value_receivers.add(id(receiver))
        if _declared_names(node):
            declared[id(node)] = node
        if (isinstance(node, Identifier)
                and bindings.declaration_bindings.get(id(node), node) is None):
            # A read that no declaration is visible to.
            built_in.add(node.name)
        if (isinstance(node, Subscript) and isinstance(node.object, Identifier)
                and id(node.object) in bindings.declaration_bindings):
            # The Series member of a spelling exists once the script reads
            # that spelling's history: the declaration's, or the built-in's
            # (a read no declaration is visible to). A read bound to a
            # callable's own declaration is not one: that declaration gets
            # a private spelling of its own (above).
            key = bindings.declaration_bindings[id(node.object)]
            if key is None or key in candidates:
                history.add(node.object.name)
    spelled = ((set(BAR_FIELDS) | _NAMESPACE_PREFIX_IDENTIFIERS | NAME_KEYWORDS)
               & builtin_names | namespace_like)
    # A trace expression is no node of the program tree. It is evaluated at
    # the top level after the script body, so its ``name[k]`` reads the last
    # top-level declaration of ``name``, or the built-in when the top level
    # declares none. The Series member of that spelling then exists as it
    # does for a body read, and any other declaration of the spelling (a
    # block's, a loop's) would write into it. The declaration the trace reads
    # is not named apart on the trace's account: its own push is that
    # member's only write already (``CodeGen._prepare_trace_history``).
    last_top_level = {}
    for key, declaration in candidates.items():
        if declaration.kind != "global":
            continue
        previous = last_top_level.get(key[1])
        if previous is None or candidates[previous].position < declaration.position:
            last_top_level[key[1]] = key
    traced_history = set()
    for pragma in trace_pragmas or ():
        for node, _ in iter_ast_nodes(pragma.expr_node):
            if budget is not None:
                budget.check(node.loc, Phase.ANALYZER)
            if isinstance(node, Subscript) and isinstance(node.object, Identifier):
                traced_history.add(node.object.name)
    selected = sorted(
        (key for key in candidates
         if key[0] in declared
         and (key[1] in spelled or key[1] in history or key[1] in built_in
              or (key[1] in traced_history
                  and last_top_level.get(key[1]) != key))),
        # Source order determines allocation, never id().
        key=lambda key: candidates[key].position,
    )
    if not selected:
        return False

    names = {}
    sequence = 0
    for key in selected:
        while True:
            if budget is not None:
                budget.check(phase=Phase.ANALYZER)
            sequence += 1
            storage = f"{key[1]}__pfvar{sequence}"
            # Cloning appends _csN / __niN. Protect the derived namespace too.
            if not any(
                storage == used
                or used.startswith((storage + "_cs", storage + "__ni"))
                or storage.startswith((used + "_cs", used + "__ni"))
                for used in taken
            ):
                break
        taken.add(storage)
        names[key] = storage

    # Typed method dispatch needs the bound variable's type and value.
    # The same qualifier in a member read (dayofweek.monday) is a label.
    bindings.rename_declarations(names, value_receivers=value_receivers)
    authored = {}
    renamed_at = {}
    for (node_id, name), storage in names.items():
        node = declared[node_id]
        _rename_declared(node, name, storage)
        node.annotations = {
            **(node.annotations or {}),
            AUTHORED_SCRIPT_NAMES: {
                **(node.annotations or {}).get(AUTHORED_SCRIPT_NAMES, {}),
                storage: name,
            },
        }
        authored[storage] = name
        renamed_at.setdefault(node_id, {})[name] = storage
    program.annotations = {
        **(program.annotations or {}),
        # Diagnostics and input keys restore the authored spelling from here.
        AUTHORED_LOCAL_NAMES: {
            **(program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}), **authored,
        },
        AUTHORED_SCRIPT_NAMES: authored,
    }

    # The trace's reads of a top-level declaration named apart follow it.
    traced = {
        name: names[key] for name, key in last_top_level.items() if key in names
    }
    if traced:
        for pragma in trace_pragmas or ():
            _rename_value_reads(pragma.expr_node, traced, method_names, budget)

    visible = {}
    for statement in program.body:
        if isinstance(statement, StrategyDecl):
            if visible:
                _rename_value_reads(statement, visible, method_names, budget)
        elif isinstance(statement, (VarDecl, TupleAssign)):
            for bound in _declared_names(statement):
                visible.pop(bound, None)
            visible.update(renamed_at.get(id(statement), {}))
    return True


def authored_callable_parameters(definition):
    """The public keyword spellings, in unchanged parameter order."""
    names = (definition.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
    return [names.get(name, name) for name in definition.params]


def remap_callable_keywords(call, definition=None, *, param_names=None):
    """Bind authored keywords to one selected callable's private parameters.

    Methods call this only after receiver dispatch. Retain the written keys
    across repeated analysis or a different typed specialization of the call.
    Plain-function default binding supplies its parameter list and uses the
    call's overload aliases, including when emission selects another definition.
    Values and their recorded evaluation order keep their original identities.
    Unknown keys retain their authored spelling for the existing binders.
    """
    if not call.kwargs:
        return
    previous = (call.annotations or {}).get(_AUTHORED_KEYWORDS, {})
    known = (call.annotations or {}).get(_PARAMETER_ALIASES, {})
    if definition is not None:
        names = (definition.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
        param_names = definition.params
    else:
        names = known
    if not names and not previous:
        return
    aliases = {names.get(name, name): name for name in param_names}
    rewritten = {}
    authored = {}
    for keyword, value in call.kwargs.items():
        original = previous.get(keyword, keyword)
        private = aliases.get(original, original)
        rewritten[private] = value
        authored[private] = original
    call.kwargs = rewritten
    call.annotations = {
        **(call.annotations or {}), _AUTHORED_KEYWORDS: authored,
        _PARAMETER_ALIASES: {**known, **names},
    }


def authored_callable_text(program, text):
    """Restore source names only in diagnostics and input binding keys."""
    if text is None:
        return text
    text = _REQUEST_COPY.sub("", text)
    names = (program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {})
    if not names:
        return text

    def authored(match):
        spelling = match[0]
        if spelling in names:
            return names[spelling]
        for suffix in _CLONE_SUFFIX.finditer(spelling):
            original = names.get(spelling[:suffix.start()])
            if original is not None:
                return original + spelling[suffix.start():]
        return spelling

    return _IDENTIFIER.sub(authored, text)


def restore_callable_diagnostics(program, diagnostics) -> bool:
    """Keep private declaration spellings out of analyzer diagnostics."""
    if not (program.annotations or {}).get(AUTHORED_LOCAL_NAMES):
        return False
    changed = False
    for diagnostic in diagnostics:
        message = authored_callable_text(program, diagnostic.message)
        hint = authored_callable_text(program, diagnostic.hint)
        changed |= message != diagnostic.message or hint != diagnostic.hint
        diagnostic.message = message
        diagnostic.hint = hint
    return changed


def _script_declarations(program, bindings):
    """Each declared name in source order, as ``(id(node), name)``, with its
    node and the body the node stands in; the spellings in use; and the
    qualifiers that read a value. A callable declares its own parameters.
    """
    from ..codegen.tables import ARRAY_METHODS, MAP_METHODS, MATRIX_METHODS
    from .base import _BUILTIN_NAMESPACE_NAMES
    from .value_bindings import _declared_names

    method_names = {stmt.name for stmt in program.body if isinstance(stmt, MethodDef)}
    method_names.update(ARRAY_METHODS, MAP_METHODS, MATRIX_METHODS)
    declared = {}
    taken = set()
    value_receivers = set()
    for statement in program.body:
        body = statement if isinstance(statement, (FuncDef, MethodDef)) else program
        for node, _ in iter_ast_nodes(statement):
            if bindings.budget is not None:
                bindings.budget.check(node.loc, Phase.ANALYZER)
            for attr in ("name", "var", "member"):
                value = getattr(node, attr, None)
                if isinstance(value, str):
                    taken.add(value)
            for attr in ("params", "names", "vars", "members"):
                taken.update(v for v in (getattr(node, attr, None) or [])
                             if isinstance(v, str))
            if isinstance(node, FuncCall):
                receiver = _method_receiver(node, method_names)
                if receiver is not None:
                    value_receivers.add(id(receiver))
            elif (isinstance(node, MemberAccess) and isinstance(node.object, Identifier)
                    and node.object.name not in _BUILTIN_NAMESPACE_NAMES):
                value_receivers.add(id(node.object))
            for name in _declared_names(node):
                declared.setdefault((id(node), name), (node, body))
    return declared, taken, value_receivers


def _name_apart(program, bindings, declared, taken, value_receivers, keys) -> None:
    """Give each declaration in ``keys``, and exactly the uses bound to it, a
    private name. ``keys`` come in source order: it determines the names."""
    names = {}
    sequence = 0
    for key in keys:
        # If `value` is taken, every suffix on `value_cs1` still looks
        # like a copy of `value`. Start at the first such base instead.
        stem = key[1]
        for suffix in _CLONE_SUFFIX.finditer(stem):
            base = stem[:suffix.start()]
            if base in taken:
                stem = base
                break
        while True:
            if bindings.budget is not None:
                bindings.budget.check(declared[key][0].loc, Phase.ANALYZER)
            sequence += 1
            storage = f"{stem}__pfhist{sequence}"
            # Neither this name nor a copy of it may already be in use.
            if not any(
                storage == used
                or used.startswith((storage + "_cs", storage + "__ni"))
                for used in taken
            ):
                break
        taken.add(storage)
        names[key] = storage

    # A namespace constant (``size.small``) below a variable ``size`` keeps
    # its spelling.
    bindings.rename_declarations(names, value_receivers=value_receivers)
    authored = dict((program.annotations or {}).get(AUTHORED_LOCAL_NAMES, {}))
    for key, storage in names.items():
        name = key[1]
        _rename_declared(declared[key][0], name, storage)
        authored[storage] = authored.get(name, name)
    program.annotations = {
        **(program.annotations or {}),
        # Diagnostics restore the authored spelling from here, also when a
        # request copied an already renamed body.
        AUTHORED_LOCAL_NAMES: authored,
    }


def separate_shared_members(program, bindings, keys) -> None:
    """Give each declaration in ``keys`` a name, and so storage, of its own.

    ``keys`` holds ``(id(declaration), name)`` of the declarations that one
    class member cannot hold beside another declaration of their name.
    """
    declared, taken, value_receivers = _script_declarations(program, bindings)
    place = {key: index for index, key in enumerate(declared)}
    _name_apart(program, bindings, declared, taken, value_receivers,
                sorted(keys, key=place.__getitem__))


def separate_namesakes(program, bindings, widened) -> None:
    """Keep a variable apart from its namesakes where they can't share a name.

    A declaration takes a private name in four cases:

    * it stands below a parameter, a local or a loop's variable of its name.
      Some of these are C++ locals and some are class members, and a member
      is written and read past a local, not behind it;
    * its own value reads the variable of its name further out, which in C++
      would read the new variable;
    * a write gives a whole number of its name a fraction (``widened``, by
      identity). That one has another type than its declaration says; or
    * it hides what the default of an argument reads (``hiding_a_default``).

    The script's own variables keep the written name, which a trace and a
    setting read. A parameter, a loop's variable and an element of a tuple
    keep it too in the first three cases: each is a C++ local of its own.
    """
    apart = bindings.below_a_namesake() | bindings.reads_a_namesake()
    hiding = bindings.hiding_a_default()
    if not widened and not apart and not hiding:
        return
    declared, taken, value_receivers = _script_declarations(program, bindings)
    count = Counter(name for _, name in declared)
    names = {name for node_id, name in declared
             if node_id in widened and count[name] > 1}
    own = {id(stmt) for stmt in program.body}
    keys = [key for key, (node, _) in declared.items()
            if key in hiding or isinstance(node, VarDecl) and key[0] not in own
            and (key in apart or key[1] in names)]
    if keys:
        _name_apart(program, bindings, declared, taken, value_receivers, keys)


def separate_shared_histories(
    program, bindings, histories, over_maps, maps, requested,
) -> bool:
    """Give each history that shares its name a name, and a buffer, of its own.

    A history is kept in a class member spelled like its declaration.
    ``histories`` holds every declaration whose history is read, as
    ``(id(declaration), name)``. Wherever such a declaration stands, it takes
    a private name if another declaration of its name

    * stands in the same body, a callable's or the script's own;
    * has a member of its own: a variable of the script or a ``var``; or
    * has its history read as well.

    The script's variables, each ``var`` and the parameters keep the written
    name. Where a parameter or a ``var`` keeps a history in a callable, the
    other declarations of its name in that callable take a private name
    instead: the emitter knows a callable's names, not their declarations.
    ``over_maps`` lists the histories whose name the script gives a map too.

    A ``var`` gives the written name up in two cases: its history is read and
    is in ``over_maps``; or it holds a map (``maps``, the callables' own) and
    a parameter keeps a history of its name. Beside any other declaration of
    its name ``separate_shared_members`` names it.

    Two kinds of histories are no reason for a private name outside their
    own kind. Beside a method's, a function's or a block's keeps the written
    name, and the method's gives way. One in a function that only requests
    reach (``requested``) is no member: the request's evaluator keeps it,
    under the function and the declaration.
    """
    from .value_bindings import _declared_names

    declared, taken, value_receivers = _script_declarations(program, bindings)
    own_member = {
        id(stmt) for stmt in program.body if isinstance(stmt, (VarDecl, TupleAssign))
    }
    var_names = set()
    for (node_id, name), (node, _) in declared.items():
        if isinstance(node, VarDecl) and (node.is_var or node.is_varip):
            own_member.add(node_id)
            var_names.add(name)

    # A loop's own variable keeps no history. In the script's body it is a C++
    # local and gives way only to a map or a ``var`` of its name; in a callable
    # the emitter would count its name among the callable's histories.
    histories = {
        key for key in histories & declared.keys()
        if key in over_maps or key[1] in var_names or declared[key][1] is not program
        or not isinstance(declared[key][0], (ForStmt, ForInStmt))
    }
    in_body = Counter((name, id(body)) for (_, name), (_, body) in declared.items())
    member_names = {name for node_id, name in declared if node_id in own_member}
    every_history = Counter()
    member_histories = Counter()
    kept_in = set()
    for key in histories:
        node, body = declared[key]
        name = key[1]
        every_history[name] += 1
        if node is body or not (
                isinstance(body, MethodDef)
                or isinstance(body, FuncDef) and body.name in requested):
            member_histories[name] += 1
        if node is body or (body is not program and key[0] in own_member):
            kept_in.add((name, id(body)))
    of_parameters = {key[1] for key in histories if declared[key][0] is declared[key][1]}

    apart = []
    for key, (node, body) in declared.items():
        node_id, name = key
        if node is body:
            continue
        if node_id in own_member:
            shared = (key in maps and name in of_parameters
                      or key in histories and key in over_maps)
        elif key in histories:
            rivals = every_history if isinstance(body, MethodDef) else member_histories
            shared = (name in member_names or in_body[name, id(body)] > 1
                      or rivals[name] > 1 or key in over_maps)
        else:
            shared = (name, id(body)) in kept_in
        if shared:
            apart.append(key)

    if not apart:
        return False
    for key in apart:
        if key in histories:
            node, _ = declared[key]
            notes = node.annotations or {}
            node.annotations = {
                **notes, OWN_HISTORY_NAMES: (
                    *notes.get(OWN_HISTORY_NAMES, ()), _declared_names(node).index(key[1]),
                ),
            }
    _name_apart(program, bindings, declared, taken, value_receivers, apart)
    return True
