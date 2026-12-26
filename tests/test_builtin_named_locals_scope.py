"""Compare scoped builtin-named locals with reference or renamed-control C++.

Preservation rows compare complete C++, including embedded manifests;
sibling readers also retain their reference definitions. Local variants
compare diagnostics and complete C++ after renaming the local.
Compile rows using these same source builders live in
test_builtin_named_locals_compile.py. Only two checks run the emitted code:
objects that read their own fields, and a request of a local named close.
"""

import re

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.analyzer.tables import BUILTIN_VARS
from pineforge_codegen.codegen.tables import BAR_BUILTINS, BAR_FIELDS, TIME_FIELD_EXPRS
from pineforge_codegen.errors import CompileError
from pineforge_codegen.lexer import KEYWORDS
from pineforge_codegen.signatures import BUILTIN_VARIABLES
from tests import _series_sma_oracle as oracle
from tests._compile import run_emitted_tu
from tests._e2e import reference_codegen, transpile_json
from tests._legacy_cpp import (
    legacy_request_clears,
    legacy_tickerid_cpp,
    without_max_unfilled_orders,
)
from tests._numeric_expected import (
    integer_to_double, require_numeric_hunk, without_missing_questions, without_missing_reads,
)
from tests.test_helper_builtin_named_locals import CPP_REFERENCE
from tests.test_helper_series_words import _REFERENCE
from tests.test_variables_named_like_namespaces import rows


_BARE_BUILTINS = (
    set(BUILTIN_VARS) | set(BAR_BUILTINS) | set(BAR_FIELDS)
    | set(TIME_FIELD_EXPRS)
    | {name for name in BUILTIN_VARIABLES if "." not in name}
)
# Literal tokens cannot declare identifiers; dotted members are not bare names.
_LOCAL_NAMES = sorted(_BARE_BUILTINS - KEYWORDS.keys())
_HISTORY_READ = re.compile(
    rf'(?:{_REFERENCE.pattern}'
    r'|_security_helper_series_(?:str_)?\["(?:\\.|[^"\\])*"\]'
    r'|\b[A-Za-z_][A-Za-z_0-9]*)\[[1-9][0-9]*\]'
)
_BUILTIN_HISTORY = "close[1] + high[2] + open[1] + bar_index[1] + time[1]"


def _program(functions, tail, *, prelude=""):
    return '//@version=6\nstrategy("p")\n' + prelude + functions + tail


def _outer_binding_source(*, parameter):
    return _program(
        ("h(second) =>\n" if parameter else "h() =>\n")
        + "    x = close\n    y = x[1]\n    x + y + second\n",
        'v = request.security(syminfo.tickerid, "60", '
        + ("h(3))\n" if parameter else "h())\n")
        + "plot(v)\n",
        prelude="" if parameter else "second = 5\n",
    )


def _builtin_history_source(*, requested=False, global_high=False):
    return _program(
        ("h() =>\n" if requested else "f() =>\n")
        + f"    {_BUILTIN_HISTORY}\n",
        'v = request.security(syminfo.tickerid, "60", h())\nplot(v)\n'
        if requested else "plot(f())\n",
        prelude="high = 3.0\n" if global_high else "",
    )


def _chart_local_source(name, *, string):
    body = (
        f"    {name} = str.tostring(close)\n"
        f"    bb = {name}[1]\n    {name} + bb\n"
        if string else
        f"    {name} = close * 2\n"
        f"    p = {name}[1]\n    {name} + p\n"
    )
    return _program(
        "f() =>\n" + body,
        "v = f()\nplot(str.length(v))\n" if string else "plot(f())\n",
    )


def _sibling_source(name):
    return _program(
        f"f() =>\n    {name} = str.tostring(close)\n"
        f"    bb = {name}[1]\n    {name} + bb\n"
        "g() =>\n    x = close\n    y = x[1]\n    x + y + second\n",
        'v = request.security(syminfo.tickerid, "60", f())\n'
        'w = request.security(syminfo.tickerid, "60", g())\n'
        "plot(str.length(v) + w)\n",
    )


def _requested_source(body, *, string, two_sites=False, prelude=""):
    tail = 'v = request.security(syminfo.tickerid, "60", h())\n'
    if two_sites:
        tail += 'w = request.security(syminfo.tickerid, "240", h())\n'
    value = "str.length(v)" if string else "v"
    if two_sites:
        value += " + str.length(w)" if string else " + w"
    return _program(
        "h() =>\n" + body, tail + f"plot({value})\n",
        prelude="n = input.int(3)\nz = close[n]\n" + prelude,
    )


def _variant_source(name, variant, *, string):
    value = "str.tostring(close)" if string else "close"
    previous = f"{name}[1]" if string else f"nz({name}[1])"
    type_name = "string" if string else "float"
    seed = '"a"' if string else "0.0"
    empty = '""' if string else "0.0"
    constant = '"x"' if string else "1.0"
    reassigned = '"b"' if string else "1.5"
    history_body = (
        f"    {name} = {value}\n    bb = {previous}\n    {name} + bb\n"
    )
    bodies = {
        "history-free": (
            f"    {name} = {value}\n    bb = {constant}\n    {name} + bb\n"
        ),
        "typed": (
            f"    {type_name} {name} = {value}\n"
            f"    bb = {previous}\n    {name} + bb\n"
        ),
        "reassigned": (
            f"    var {type_name} {name} = {seed}\n    {name} := {reassigned}\n"
            f"    bb = {previous}\n    {name} + bb\n"
        ),
        "nested": (
            f"    r = {empty}\n    if close > open\n"
            f"        {name} = {value}\n        bb = {previous}\n"
            f"        r := {name} + bb\n    r\n"
        ),
        "tuple": (
            f"    [{name}, bb] = pair()\n    cc = {name}[1]\n"
            f"    {name} + bb + cc\n"
        ),
        "loop": f"    r = 0.0\n    for {name} = 0 to 2\n        r += {name}\n    r\n",
        "two-sites": history_body,
    }
    prelude = ""
    if variant == "tuple":
        pair = (
            "[str.tostring(close), str.tostring(open)]"
            if string else "[close, open]"
        )
        prelude = f"pair() =>\n    {pair}\n"
    return _requested_source(
        bodies[variant], string=string, two_sites=variant == "two-sites",
        prelude=prelude,
    )


def _normalize_local(cpp, name, control):
    spelling = re.escape(name)
    local = re.compile(
        rf"(?P<prefix>(?:_sec[0-9]+_[A-Za-z_][A-Za-z_0-9]*?_[0-9]+_"
        rf"|_pf_var_init_)?)"
        rf"(?:pf_safe_{spelling}|_{spelling}_|{spelling})"
        rf"(?:__pfhist[0-9]+)?(?P<suffix>(?:__pf(?:ctx|req)[0-9]+)?(?:_cs[0-9]+)?)"
    )
    identifiers = re.compile(
        r"(?P<qualified>(?:->|\.|::)\s*(?P<member>[A-Za-z_][A-Za-z_0-9]*))"
        r"|[A-Za-z_][A-Za-z_0-9]*"
    )
    # A calculation of a request reaches the members through _pf_script, and the
    # line that a saved run goes by through self (pineforge/save/strategy.hpp).
    storage_owner = re.compile(r"\b(?:this|self|GeneratedStrategy|_pf_script)\s*$")

    def rename(match):
        member = match["member"]
        if member is not None and not storage_owner.search(
            match.string, 0, match.start(),
        ):
            return match[0]
        binding = local.fullmatch(member if member is not None else match[0])
        if binding is None:
            return match[0]
        neutral = f"{binding['prefix']}aa{binding['suffix']}"
        return match[0][:-len(member)] + neutral if member is not None else neutral

    # Separate code from comments and literals before replacing identifiers.
    text = re.compile(
        r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/)""",
        re.DOTALL,
    )
    parts = text.split(cpp)
    neutral = text.split(control)
    for index in range(0, len(parts), 2):
        parts[index] = identifiers.sub(rename, parts[index])

    # Corresponding text slots require identical surrounding code. A text
    # replacement must equal that slot's control; shared literals stay intact.
    if parts[::2] == neutral[::2]:
        for index in range(1, len(parts), 2):
            candidate = identifiers.sub(rename, parts[index])
            if candidate == neutral[index]:
                parts[index] = candidate
    return "".join(parts)


@pytest.mark.parametrize("string", [False, True], ids=["numeric", "string"])
@pytest.mark.parametrize("requested", [False, True], ids=["chart", "requested"])
def test_normalizer_is_identity_for_neutral_control(string, requested):
    source = (
        _variant_source("aa", "typed", string=string)
        if requested else _chart_local_source("aa", string=string)
    )
    control = transpile(source)
    assert _normalize_local(control, "aa", control) == control


@pytest.mark.parametrize("name", ["second", "time_close"])
@pytest.mark.parametrize("form", ["plain", "prefixed", "wrapped", "history"])
def test_normalizer_renames_only_qualified_local_storage(name, form):
    spelling = {
        "plain": name,
        "prefixed": f"pf_safe_{name}",
        "wrapped": f"_{name}_",
        "history": f"{name}__pfhist1",
    }[form]
    shared = (
        "auto iterator = this->it->second;\n"
        f"auto other = object.{name} + Scope::{name} + current_bar_.{name};\n"
        f"auto unrelated = not_this->{spelling} + OtherGeneratedStrategy::{spelling};\n"
        f"visit(not_self.{spelling});\n"
    )
    cpp = (
        f"visit(self.{spelling});\n"
        f"auto &value = this->{spelling};\n"
        f"using Local = decltype(this -> {spelling});\n"
        f"using Storage = decltype(GeneratedStrategy :: {spelling});\n"
        f"auto &member = GeneratedStrategy::{spelling};\n"
        + shared
    )
    control = (
        "visit(self.aa);\n"
        "auto &value = this->aa;\n"
        "using Local = decltype(this -> aa);\n"
        "using Storage = decltype(GeneratedStrategy :: aa);\n"
        "auto &member = GeneratedStrategy::aa;\n"
        + shared
    )
    assert _normalize_local(cpp, name, control) == control


@pytest.mark.parametrize("name", ["second", "volume"])
def test_normalizer_preserves_qualified_members_and_shared_text(name):
    shared = (
        "auto item = it->second + result.first->second;\n"
        f"auto member = object.{name} + Scope::{name};\n"
        f"auto spaced = it -> {name} + object . {name} + Scope :: {name};\n"
        'if (_mode == "volume") use("second");\n'
    )
    cpp = (
        f"double {name} = 1.5;\n" + shared
        + f'auto &cell = store.try_emplace("{name}", 128).first->second;\n'
    )
    control = (
        "double aa = 1.5;\n" + shared
        + 'auto &cell = store.try_emplace("aa", 128).first->second;\n'
    )
    assert _normalize_local(cpp, name, control) == control


@pytest.mark.parametrize(
    "spelling", ["pf_safe_time_close", "_time_close_"],
    ids=["prefixed", "wrapped"],
)
def test_normalizer_accepts_escaped_local_spellings(spelling):
    cpp = f"double {spelling};\nauto value = _sec0_h_1_{spelling}_cs1;\n"
    control = "double aa;\nauto value = _sec0_h_1_aa_cs1;\n"
    assert _normalize_local(cpp, "time_close", control) == control


def test_normalizer_renames_the_copies_that_a_request_has():
    # The copy of a function and the function made for its request add a mark
    # of their own to the names of the locals.
    cpp = ("Series<double> second__pfctx1;\nSeries<double> second__pfreq1;\n"
           "swap(_pf_value_0, _pf_script.second__pfreq1_cs1);\n")
    control = ("Series<double> aa__pfctx1;\nSeries<double> aa__pfreq1;\n"
               "swap(_pf_value_0, _pf_script.aa__pfreq1_cs1);\n")
    assert _normalize_local(cpp, "second", control) == control


@pytest.mark.parametrize("cpp,control", [
    pytest.param(
        "Series<int> second__pfhist1;",
        "Series<std::string> aa;",
        id="series-type",
    ),
    pytest.param(
        "return second;",
        "return std::to_string(aa);",
        id="missing-call",
    ),
    pytest.param(
        "return pine_second(current_bar_.timestamp, syminfo_.timezone);",
        "return aa;",
        id="builtin-read",
    ),
    pytest.param(
        'note("built-in second");',
        'note("");',
        id="builtin-note",
    ),
])
def test_normalizer_retains_differences_beyond_local_spelling(cpp, control):
    assert _normalize_local(cpp, "second", control) != control


@pytest.fixture(scope="module")
def reference():
    tree = reference_codegen(CPP_REFERENCE)
    assert tree is not None, f"NOT COMPARED: the C++ reference {CPP_REFERENCE} is unavailable"
    return tree


def _reference_cpp(source, reference, tmp_path):
    pine = tmp_path / "strategy.pine"
    pine.write_text(source, encoding="utf-8")
    before = transpile_json(pine, root=reference)
    assert before["ok"], before
    return before["cpp"]


def _earlier_numbers_as_they_lie(cpp, source):
    """Today's ``cpp`` with every earlier whole number of ``source`` as it lies in memory."""
    # expectation corrected: as it lies there -> made a double where it is read, because an
    # earlier value can be missing (docs/reference/known-codegen-quirks.md, 9).
    if "bar_index[1]" not in source:
        return cpp
    cpp = without_missing_reads(cpp, source.count("bar_index[1]") + source.count("time[1]"))
    requested = "_sec0_hist_time[0]"
    if requested in cpp:  # The sum of a request reads it without parentheses of its own.
        cpp = require_numeric_hunk(cpp, requested, integer_to_double(requested))
    return cpp


@pytest.mark.parametrize("source", [
    pytest.param(_outer_binding_source(parameter=False), id="global-second-requested"),
    pytest.param(_outer_binding_source(parameter=True).replace("second", "aa"),
                 id="ordinary-parameter-requested"),
    pytest.param(_builtin_history_source(requested=True), id="requested-builtin-history"),
    pytest.param(_builtin_history_source(), id="chart-builtin-history"),
    # ``high = 3.0`` above ``f() => ... high[2] ...`` is not a preservation
    # row: the function's read is the script variable's history, which the
    # reference commit lowered to the bar's high (issue #423). That read is
    # pinned by tests/test_issue_491_shadowed_builtin_names.py
    # (test_function_reads_the_script_variables_history).
    pytest.param(
        _program("f() =>\n    close[1] + high[2] + bar_index[1]\n", "plot(f())\n"),
        id="chart-builtin-reader",
    ),
    # A numeric tuple element spelled like a built-in is not a preservation row:
    # on main its history is stored in the built-in's series type. It is pinned
    # against the renamed control by test_callable_local_diagnostics_match_renamed_control.
])
def test_outer_bindings_and_builtin_reads_keep_complete_cpp(source, reference, tmp_path):
    # expectation corrected: a sum that asks whether its numbers are missing -> the plain sum,
    # because one that can be missing is a double already (the same page).
    before = without_missing_questions(_reference_cpp(source, reference, tmp_path))
    cpp = _earlier_numbers_as_they_lie(transpile(source), source)
    assert legacy_request_clears(legacy_tickerid_cpp(cpp), before) == before
    expected_reads = _HISTORY_READ.findall(before)
    reads = _HISTORY_READ.findall(without_max_unfilled_orders(cpp))
    assert cpp.strip() and expected_reads and reads == expected_reads


def test_sibling_declaration_preserves_builtin_reader(reference, tmp_path):
    source = _sibling_source("second")
    before = _reference_cpp(source, reference, tmp_path)
    cpp = transpile(source)
    control = transpile(_sibling_source("aa"))
    assert _normalize_local(cpp, "second", control) == control
    # The declaring function changes; compare the reader and its evaluator.
    for function in ("g", "_eval_security_1"):
        definition = re.compile(
            rf"^    [^\n]+ {function}(?:_cs[0-9]+)?\([^\n]*\) \{{\n"
            rf".*?^    \}}",
            re.MULTILINE | re.DOTALL,
        )
        expected = definition.findall(before)
        assert expected, before
        assert definition.findall(cpp) == expected


def _extended_callable_local_source(name, shape):
    if shape == "method":
        return _program(
            f"method read_local(float receiver) =>\n"
            f"    {name} = receiver * 2.0\n"
            f"    nz({name}[1]) + {name}\n",
            "v = close\nplot(v.read_local())\n",
        )
    if shape == "varip":
        body = (
            f"    varip float {name} = 0.0\n"
            f"    {name} := 1.5\n    nz({name}[1]) + {name}\n"
        )
    else:
        binder, value = {
            "for-in": (name, name),
            "for-in-index": (f"[{name}, item]", f"{name} + item"),
            "for-in-value": (f"[position, {name}]", f"position + {name}"),
        }[shape]
        body = (
            "    r = 0.0\n"
            f"    for {binder} in array.from(1.5, 2.5)\n"
            f"        r += {value}\n    r\n"
        )
    return _program("h() =>\n" + body, "plot(h())\n")


@pytest.mark.parametrize("name", _LOCAL_NAMES)
def test_typed_local_refusal_retains_authored_name(name):
    def source(local):
        return _program(
            f"h() =>\n    int {local} = 1.5\n    {local}\n",
            "plot(h())\n",
        )

    with pytest.raises(CompileError) as control:
        transpile(source("aa"))
    with pytest.raises(CompileError) as subject:
        transpile(source(name))
    message = str(subject.value)
    assert f"'{name}'" in message
    assert "__pfhist" not in message
    assert message.replace(f"'{name}'", "'aa'") == str(control.value)


@pytest.mark.parametrize("name", _LOCAL_NAMES)
def test_untitled_persistent_local_input_keeps_authored_key(name):
    cpp = transpile(_program(
        f"h() =>\n    var float {name} = input.float(1.5)\n    {name}\n",
        "plot(h())\n",
    ))
    assert re.search(rf'get_input_double\("{re.escape(name)}",', cpp), cpp


_OBJECT_NAMESPACE_LOCAL_NAMES = ("dayofweek", "time", "timenow")


def _object_local_source(name):
    return _program(
        f"h() =>\n    Holder {name} = Holder.new(1.5)\n    {name}.value\n",
        "plot(h())\n",
        prelude="type Holder\n    float value\n",
    )


def test_object_local_namespace_rows_cover_the_builtin_intersection():
    from pineforge_codegen.analyzer.base import _BUILTIN_NAMESPACE_NAMES

    assert set(_OBJECT_NAMESPACE_LOCAL_NAMES) == (
        set(_LOCAL_NAMES) & _BUILTIN_NAMESPACE_NAMES
    )
    assert "second" in _LOCAL_NAMES
    assert "second" not in _BUILTIN_NAMESPACE_NAMES


def test_builtin_named_object_locals_read_their_own_fields():
    # Recorded on TradingView: each function reads its own object, even
    # when its name is also a built-in time or date.
    source = _program(
        "first() =>\n    Holder dayofweek = Holder.new(1.5)\n    dayofweek.value\n"
        "secondValue() =>\n    Holder time = Holder.new(2.5)\n    time.value\n"
        "third() =>\n    Holder timenow = Holder.new(3.5)\n    timenow.value\n",
        "float a = first()\nfloat b = secondValue()\nfloat c = third()\n"
        'strategy.entry("L", strategy.long, comment = str.tostring(a) + "/" + '
        'str.tostring(b) + "/" + str.tostring(c))\n',
        prelude="type Holder\n    float value\n",
    )
    assert rows(source, "a", "b", "c") == [(1.5, 2.5, 3.5)] * oracle.BARS


def test_non_namespace_builtin_named_object_local_matches_renamed_control():
    control = transpile(_object_local_source("aa"))
    cpp = transpile(_object_local_source("second"))
    assert control.strip()
    assert _normalize_local(cpp, "second", control) == control


# Private storage allocation and authored diagnostic spellings.
_PRIVATE_STORAGE_TOKEN = re.compile(
    r"\b(?:second|minute)__pfhist[0-9]+(?:_cs[0-9]+|__ni[0-9]+)?\b"
)


def _allocation_source(authored):
    return _program(
        "h() =>\n    second = close\n    bb = nz(second[1])\n    second + bb\n",
        'v = request.security(syminfo.tickerid, "60", h())\n'
        'w = request.security(syminfo.tickerid, "240", h())\n'
        f"plot(v + w + {authored})\n",
        prelude=f"{authored} = 7.0\n",
    )


def _multiple_declaration_source(extra=()):
    declarations = "".join(f"{name} = {value}\n" for name, value in extra)
    more = "".join(f" + {name}" for name, _ in extra)
    return _program(
        "f() =>\n"
        "    second = close\n    bb = nz(second[1])\n    second + bb\n"
        "g() =>\n"
        "    minute = open\n    second = high\n"
        "    cc = nz(minute[1]) + nz(second[1])\n    minute + second + cc\n"
        "k() =>\n"
        "    r = 0.0\n    if close > open\n"
        "        second = low\n        r := nz(second[1])\n    r\n",
        declarations + f"plot(f() + g() + k(){more})\n",
    )


_SOURCE_ORDER_WRITES = {
    "second__pfhist1": "close",
    "minute__pfhist2": "open",
    "second__pfhist3": "high",
    "second__pfhist4": "low",
}
_PRIVATE_STORAGE_CASES = [
    (
        "authored-base", _allocation_source("second__pfhist1"),
        {"second__pfhist1"},
        {"second__pfhist1", "second__pfhist2", "second__pfhist2_cs1"},
        {"second__pfhist2": "close"},
    ),
    (
        "authored-call-clone", _allocation_source("second__pfhist1_cs1"),
        {"second__pfhist1_cs1"},
        {"second__pfhist1_cs1", "second__pfhist2", "second__pfhist2_cs1"},
        {"second__pfhist2": "close"},
    ),
    (
        "authored-nested-clone", _allocation_source("second__pfhist1__ni1"),
        {"second__pfhist1__ni1"},
        {"second__pfhist1__ni1", "second__pfhist2", "second__pfhist2_cs1"},
        {"second__pfhist2": "close"},
    ),
    (
        "later-authored-base", _allocation_source("second__pfhist2"),
        {"second__pfhist2"},
        {"second__pfhist2", "second__pfhist1", "second__pfhist1_cs1"},
        {"second__pfhist1": "close"},
    ),
    (
        "plain-global", _allocation_source("zz_plain"), {"zz_plain"},
        {"second__pfhist1", "second__pfhist1_cs1"},
        {"second__pfhist1": "close"},
    ),
    (
        "source-order", _multiple_declaration_source(), set(),
        {"second__pfhist1", "minute__pfhist2", "second__pfhist3", "second__pfhist4"},
        _SOURCE_ORDER_WRITES,
    ),
    (
        "unblocked-extra-names",
        _multiple_declaration_source((
            ("second__pfhist2", 1.0), ("minute__pfhist3", 2.0),
        )),
        {"second__pfhist2", "minute__pfhist3"},
        {"second__pfhist1", "second__pfhist2", "second__pfhist3",
         "second__pfhist4", "minute__pfhist2", "minute__pfhist3"},
        _SOURCE_ORDER_WRITES,
    ),
    (
        "reserved-source-order",
        _multiple_declaration_source((
            ("minute__pfhist2", 1.0), ("second__pfhist4", 2.0),
        )),
        {"minute__pfhist2", "second__pfhist4"},
        {"second__pfhist1", "minute__pfhist2", "minute__pfhist3",
         "second__pfhist4", "second__pfhist5", "second__pfhist6"},
        {"second__pfhist1": "close", "minute__pfhist3": "open",
         "second__pfhist5": "high", "second__pfhist6": "low"},
    ),
]


@pytest.mark.parametrize(
    "case", _PRIVATE_STORAGE_CASES, ids=[case[0] for case in _PRIVATE_STORAGE_CASES],
)
def test_private_storage_reserves_authored_and_clone_names_in_source_order(case):
    case_id, source, authored, expected, writes = case
    cpp = transpile(source)
    tokens = set(_PRIVATE_STORAGE_TOKEN.findall(cpp))
    assert tokens == expected, case_id
    members = set(re.findall(r"Series<double>\s+([A-Za-z_][A-Za-z_0-9]*)", cpp))
    private_members = {name for name in members if _PRIVATE_STORAGE_TOKEN.fullmatch(name)}
    assert private_members == tokens - authored
    assert not members & authored
    for name in authored:
        assert re.search(rf"\b{re.escape(name)}\b", cpp), (case_id, name)
    for storage, field in writes.items():
        assert re.search(
            rf"\b{re.escape(storage)}\.(?:push|update)\(current_bar_\.{field}\);", cpp,
        ), (case_id, storage, field)


def _typed_private_name_refusal_source(name):
    return _program(
        "h() =>\n    minute = 1.0\n"
        f"    int {name} = 1.5\n    {name}\n",
        "plot(h())\n",
        prelude="second__pfhist1 = 7.0\n",
    )


def test_refusal_restoration_distinguishes_allocated_and_authored_private_names():
    with pytest.raises(CompileError) as renamed:
        transpile(_typed_private_name_refusal_source("second"))
    assert len(renamed.value.diagnostics) == 1
    assert renamed.value.diagnostics[0].message == (
        "An int declaration cannot initialize 'second' with a float literal."
    )
    assert "second__pfhist" not in str(renamed.value)

    # The other colliding local keeps restoration active in this script too.
    with pytest.raises(CompileError) as authored:
        transpile(_typed_private_name_refusal_source("second__pfhist1"))
    assert len(authored.value.diagnostics) == 1
    assert authored.value.diagnostics[0].message == (
        "An int declaration cannot initialize 'second__pfhist1' with a float literal."
    )
    assert "'second__pfhist1'" in str(authored.value)


# Generator refusals, collection history and requests capturing locals.
def _matrix_receiver_source(name):
    return _program(
        f"h() =>\n    {name} = 1.0\n    matrix.det({name})\n",
        "plot(h())\n",
    )


@pytest.mark.parametrize("name", _LOCAL_NAMES)
def test_generator_refusal_restores_builtin_named_local(name):
    with pytest.raises(CompileError) as control:
        transpile(_matrix_receiver_source("aa"))
    with pytest.raises(CompileError) as subject:
        transpile(_matrix_receiver_source(name))
    assert len(control.value.diagnostics) == len(subject.value.diagnostics) == 1
    expected = control.value.diagnostics[0]
    actual = subject.value.diagnostics[0]
    assert expected.phase.value == actual.phase.value == "CODEGEN"
    assert "'aa'" in expected.message
    assert actual.message == expected.message.replace("'aa'", f"'{name}'")
    assert "__pfhist" not in actual.message
    assert "__pfhist" not in str(subject.value)


def _matrix_local_history_source(name):
    # expectation corrected: matrix.det() of the matrix one bar back is refused -> taken,
    # because a function's own matrix keeps its earlier bars. math.abs() still refuses it,
    # because it needs a number.
    return _program(
        f"h() =>\n    matrix<float> {name} = matrix.new<float>(2, 2, 1.0)\n"
        f"    math.abs({name}[1])\n",
        "plot(h())\n",
    )


def test_matrix_local_history_refusal_retains_authored_receiver():
    with pytest.raises(CompileError) as control:
        transpile(_matrix_local_history_source("aa"))
    with pytest.raises(CompileError) as subject:
        transpile(_matrix_local_history_source("second"))
    assert len(control.value.diagnostics) == len(subject.value.diagnostics) == 1
    expected = control.value.diagnostics[0]
    actual = subject.value.diagnostics[0]
    assert expected.phase.value == actual.phase.value == "ANALYZER"
    assert "aa[1]" in expected.message and "math.abs" in expected.message
    assert actual.message == expected.message.replace("aa[1]", "second[1]")
    assert "__pfhist" not in actual.message
    assert "__pfhist" not in str(subject.value)


def _captured_local_request_source(name):
    return _program(
        f"f() =>\n    {name} = close\n    p = nz({name}[1])\n"
        f'    request.security(syminfo.tickerid, "60", {name} + p)\n',
        "plot(f())\n",
    )


def _replace_neutral_name(value, name):
    if isinstance(value, str):
        return re.sub(r"\baa\b", name, value)
    if isinstance(value, list):
        return [_replace_neutral_name(item, name) for item in value]
    if isinstance(value, dict):
        return {key: _replace_neutral_name(item, name) for key, item in value.items()}
    return value


def _capabilities_manifest_literal(cpp):
    literals = [
        literal for literal in re.findall(r'"(?:\\.|[^"\\\n])*"', cpp)
        if r'\"unresolved\":[' in literal
    ]
    assert len(literals) == 1, literals
    return literals[0]


def _requested_values(cpp):
    """What the first request gives on each of the oracle's bars, half an hour long here."""
    return run_emitted_tu(cpp, oracle.per_bar_driver(("_req_sec_0",), minutes=30),
                          opt="-O0", label="captured local in a request").split()


def _assert_captured_local_request(name, control, subject):
    import json

    from pineforge_codegen.support_checker import DIVERGENT_VARS

    if name == "close":
        # expectation corrected: the same C++ -> the same values, because this local's value is
        # the bar's close, and where the request stands that name means the local. The request
        # runs the function's lines on its own bars for it.
        values = _requested_values(subject["cpp"])
        assert values == _requested_values(control["cpp"])
        # The last bar completes an hour that closes at 27, after one that closed at 28.
        assert values[-1] == "55"
    else:
        assert _normalize_local(subject["cpp"], name, control["cpp"]) == control["cpp"]
    expected_messages = [diagnostic.message for diagnostic in control["diagnostics"]]
    messages = [diagnostic.message for diagnostic in subject["diagnostics"]]
    assert expected_messages
    # The support check reads names before scoping: for the few built-in names
    # it flags as divergent it warns at every read, whatever the read is bound
    # to (a global or a parameter of that name gets the same warning). Those
    # warnings are the only difference allowed, and only for those names.
    divergence = f"{name} diverges from TradingView semantics in PineForge."
    assert (divergence in messages) == (name in DIVERGENT_VARS)
    messages = [message for message in messages if message != divergence]
    assert messages == _replace_neutral_name(expected_messages, name)
    assert subject["requests"] == _replace_neutral_name(control["requests"], name)
    assert all("__pfhist" not in message for message in messages)
    for result in (control, subject):
        literal = _capabilities_manifest_literal(result["cpp"])
        assert "__pfhist" not in literal
        manifest = json.loads(json.loads(literal))
        assert manifest["requests"]


# Primitive families, collections and additional callable blocks.
_ADDITIONAL_LOCAL_SHAPES = (
    "int", "bool", "color", "array", "switch", "while",
    "method-nested", "method-typed", "method-reassigned",
)


def _additional_callable_local_source(name, shape):
    bodies = {
        "int": f"    int {name} = 3\n    {name} + 1\n",
        "bool": f"    bool {name} = close > open\n    {name} ? 1.0 : 0.0\n",
        "color": f"    color {name} = color.red\n    color.r({name})\n",
        "array": (
            f"    array<float> {name} = array.from(1.0, 2.0)\n"
            f"    array.get({name}, 0)\n"
        ),
        "switch": (
            "    r = 0.0\n    switch\n        close > open =>\n"
            f"            {name} = close\n            r := nz({name}[1])\n"
            "        => r := 1.0\n    r\n"
        ),
        "while": (
            "    r = 0.0\n    i = 0\n    while i < 2\n"
            f"        {name} = close\n        r += nz({name}[1])\n"
            "        i += 1\n    r\n"
        ),
        "method-nested": (
            "    r = 0.0\n    if receiver > 0\n"
            f"        {name} = receiver * 2.0\n"
            f"        r := nz({name}[1]) + {name}\n    r\n"
        ),
        "method-typed": (
            f"    float {name} = receiver * 2.0\n    nz({name}[1]) + {name}\n"
        ),
        "method-reassigned": (
            f"    var float {name} = 0.0\n    {name} := receiver\n"
            f"    nz({name}[1]) + {name}\n"
        ),
    }
    if shape.startswith("method-"):
        return _program(
            "method m(float receiver) =>\n" + bodies[shape],
            "v = close\nplot(v.m())\n",
        )
    return _program("h() =>\n" + bodies[shape], "plot(h())\n")


@pytest.mark.parametrize("source", [
    pytest.param(
        _program(
            "f() =>\n    hl2[1] + hlc3[2] + hlcc4[1] + ohlc4[1]\n",
            "plot(f())\n",
        ),
        id="chart-derived-price-history",
    ),
])
def test_builtin_derived_price_history_keeps_complete_cpp(source, reference, tmp_path):
    before = _reference_cpp(source, reference, tmp_path)
    cpp = transpile(source)
    assert legacy_tickerid_cpp(cpp) == before
    expected_reads = _HISTORY_READ.findall(before)
    reads = _HISTORY_READ.findall(without_max_unfilled_orders(cpp))
    assert cpp.strip() and expected_reads and reads == expected_reads


def test_callable_local_census_matches_independent_builtin_inventories():
    from pineforge_codegen.analyzer.callable_history_names import _builtin_callable_local_names

    census = _builtin_callable_local_names()
    assert census == set(_LOCAL_NAMES)
    # The allocator's clone-marker check looks for `_cs` and `__ni` inside a
    # private name. Only a census name containing one can make it fire, and
    # none does; a future name that does needs an allocation row of its own.
    assert not {name for name in census if "_cs" in name or "__ni" in name}


def test_authored_callable_text_preserves_exact_bindings_and_clone_suffixes():
    from types import SimpleNamespace

    from pineforge_codegen.analyzer.callable_history_names import authored_callable_text

    program = SimpleNamespace(annotations={
        "authored_local_names": {
            "second__pfhist1": "second", "minute__pfhist2": "minute",
        },
    })
    assert authored_callable_text(program, "'second__pfhist1' and minute__pfhist2") == (
        "'second' and minute"
    )
    assert authored_callable_text(program, "second__pfhist1_cs3") == "second_cs3"
    assert authored_callable_text(program, "second__pfhist1__ni2") == "second__ni2"
    for spelling in (
        "second__pfhist10", "second__pfhist3", "second", "minute__pfhist7_cs1",
    ):
        assert authored_callable_text(program, spelling) == spelling
    assert authored_callable_text(program, None) is None
    text = "'second__pfhist1' and minute__pfhist2_cs1"
    for annotations in ({}, None):
        assert authored_callable_text(SimpleNamespace(annotations=annotations), text) == text


def _callable_local_diagnostic_cases():
    from functools import partial

    return [
        pytest.param(
            partial(_variant_source, variant=variant, string=False),
            id=f"requested-numeric-{variant}",
        )
        for variant in (
            "history-free", "typed", "reassigned", "nested", "two-sites", "loop", "tuple",
        )
    ] + [
        pytest.param(partial(_chart_local_source, string=False), id="chart-numeric"),
    ] + [
        pytest.param(
            partial(_variant_source, variant=variant, string=True),
            id=f"requested-string-{variant}",
        )
        for variant in (
            "history-free", "typed", "reassigned", "nested", "two-sites", "tuple",
        )
    ] + [
        pytest.param(partial(_chart_local_source, string=True), id="chart-string"),
    ] + [
        pytest.param(
            partial(_extended_callable_local_source, shape=shape), id=f"extended-{shape}",
        )
        for shape in ("method", "varip", "for-in", "for-in-index", "for-in-value")
    ] + [
        pytest.param(
            partial(_additional_callable_local_source, shape=shape),
            id=f"additional-{shape}",
        )
        for shape in _ADDITIONAL_LOCAL_SHAPES
    ] + [
        pytest.param(_captured_local_request_source, id="captured-request"),
    ]


def _callable_local_diagnostics(result):
    if isinstance(result, CompileError):
        diagnostics = result.diagnostics
        status = "refused"
    else:
        diagnostics = result["diagnostics"]
        status = "accepted"
    return status, [(d.message, d.hint) for d in diagnostics]


# The support check's warning for a divergent built-in, with the name left out.
_DIVERGENCE_SUFFIX = " diverges from TradingView semantics in PineForge."


def _reads_identifier(source, name):
    """Whether the parsed script has an identifier spelled ``name``."""
    from pineforge_codegen.ast_nodes import Identifier
    from pineforge_codegen.lexer import Lexer
    from pineforge_codegen.limits import iter_ast_nodes
    from pineforge_codegen.parser import Parser

    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return any(
        isinstance(node, Identifier) and node.name == name
        for node, _depth in iter_ast_nodes(program)
    )


def _drop_divergence_warnings(name, source, status, diagnostics):
    """Check the support check's divergence warning for ``name``, then drop it.

    The support check reads names before scoping, so for the few built-ins it
    flags as divergent it warns at every read, whatever the read is bound to:
    a local of that spelling gets the warning a global of that name would, and
    a script that never reads the name gets none. Every other name must stay
    silent. A script refused after the support check reports only its own
    error, so the warning can only be required of an accepted script.
    """
    from pineforge_codegen.support_checker import DIVERGENT_VARS

    divergence = name + _DIVERGENCE_SUFFIX
    warned = any(message == divergence for message, _hint in diagnostics)
    if name not in DIVERGENT_VARS:
        assert not any(
            message.endswith(_DIVERGENCE_SUFFIX) for message, _hint in diagnostics
        )
    elif status == "accepted":
        assert warned == _reads_identifier(source, name)
    return [(message, hint) for message, hint in diagnostics if message != divergence]


@pytest.mark.parametrize("name", _LOCAL_NAMES)
@pytest.mark.parametrize("build_source", _callable_local_diagnostic_cases())
def test_callable_local_diagnostics_match_renamed_control(name, build_source):
    from pineforge_codegen import transpile_full
    case = getattr(build_source, "keywords", {})
    variant = case.get("variant")
    string = case.get("string")
    source = build_source(name)
    control_source = build_source("aa")
    chart = getattr(build_source, "func", None) is _chart_local_source
    # expectation corrected: the tuple with texts is refused -> its whole C++ is compared,
    # because a request reads a tuple of texts from its own bars.
    if chart and (name, string) not in (("second", True), ("high", False)):
        # Only the two original chart controls require successful translation.
        def outcome(text):
            try:
                return transpile_full(text)
            except CompileError as error:
                return error

        original, renamed = outcome(control_source), outcome(source)
    else:
        original = transpile_full(control_source)
        renamed = transpile_full(source)
        if build_source is _captured_local_request_source:
            _assert_captured_local_request(name, original, renamed)
        else:
            control, cpp = original["cpp"], renamed["cpp"]
            assert _normalize_local(cpp, name, control) == control
            if chart:
                assert control.strip() and _HISTORY_READ.findall(control)
            elif variant:
                assert control.strip()

    control_status, control = _callable_local_diagnostics(original)
    subject_status, subject = _callable_local_diagnostics(renamed)
    assert subject_status == control_status
    assert control
    # The neutral name is no divergent built-in: its script has no such warning.
    assert not any(message.endswith(_DIVERGENCE_SUFFIX) for message, _hint in control)
    filtered = _drop_divergence_warnings(name, source, subject_status, subject)
    expected = [
        (_replace_neutral_name(message, name), _replace_neutral_name(hint, name))
        for message, hint in control
    ]
    assert filtered == expected
    for message, hint in subject:
        assert "__pfhist" not in message
        assert hint is None or "__pfhist" not in hint


# The inliner qualifies library locals with their module and function names.
# These rows pin that qualification, leaving the pass nothing to rename.
@pytest.mark.parametrize("name", _LOCAL_NAMES)
@pytest.mark.parametrize("version,tail", [
    pytest.param(6, "v = L.f(close)\nplot(v)\n", id="v6-plain"),
    pytest.param(5, "v = L.f(close)\nplot(v)\n", id="v5-plain"),
    pytest.param(
        6,
        'v = request.security(syminfo.tickerid, "60", L.f(close))\nplot(v)\n',
        id="v6-requested",
    ),
])
def test_library_function_locals_match_renamed_control(name, version, tail):
    def library_text(local):
        return (
            f'//@version={version}\nlibrary("Lib")\n'
            f"export f(float x) =>\n    {local} = x * 2.0\n"
            f"    nz({local}[1]) + {local}\n"
        )

    source = '//@version=6\nstrategy("T")\nimport pftest/Lib/1 as L\n' + tail
    control = transpile(source, libraries={"pftest/Lib/1": library_text("aa")})
    subject = transpile(source, libraries={"pftest/Lib/1": library_text(name)})
    qualified_local = re.compile(rf"(?<=__){re.escape(name)}\b")
    assert qualified_local.sub("aa", subject) == qualified_local.sub("aa", control)
    assert "__pfhist" not in subject


# Rows for a tuple element read on the right of a reassignment, for drawing and
# user-defined-type locals read with history, and a pin of the census names that
# the support check flags as divergent.
def _outcome_with_cpp(source):
    """Status, C++ (accepted only) and (message, hint) pairs of one translation."""
    from pineforge_codegen import transpile_full

    try:
        result = transpile_full(source)
    except CompileError as error:
        status, cpp, diagnostics = "refused", None, error.diagnostics
    else:
        status, cpp, diagnostics = "accepted", result["cpp"], result["diagnostics"]
    return status, cpp, [(diagnostic.message, diagnostic.hint) for diagnostic in diagnostics]


def _renamed_diagnostics(diagnostics, name):
    return [
        (_replace_neutral_name(message, name), _replace_neutral_name(hint, name))
        for message, hint in diagnostics
    ]


def _tuple_element_reassignment_source(name):
    return _program(
        "pair() =>\n    [close, open]\n"
        "f() =>\n"
        f"    [{name}, bb] = pair()\n"
        "    var int n = 0\n"
        f"    n := {name} + 1\n    n\n",
        "plot(f())\n",
    )


@pytest.mark.parametrize("name", _LOCAL_NAMES)
def test_renamed_tuple_element_types_a_reassigned_int_like_renamed_control(name):
    # Typing the write `n := element + 1` for the int `n` looks the element up
    # in the tuple's renamed names with the name its binding records, so that
    # binding table must follow the rename. A stale name raises ValueError
    # instead of translating, and a raise fails this row.
    control_source = _tuple_element_reassignment_source("aa")
    subject_source = _tuple_element_reassignment_source(name)
    control_status, control_cpp, control = _outcome_with_cpp(control_source)
    subject_status, subject_cpp, subject = _outcome_with_cpp(subject_source)
    assert subject_status == control_status
    if control_status == "accepted":
        assert control_cpp.strip()
        assert _normalize_local(subject_cpp, name, control_cpp) == control_cpp
    assert control
    kept = _drop_divergence_warnings(name, subject_source, subject_status, subject)
    assert kept == _renamed_diagnostics(control, name)
    for message, hint in subject:
        assert "__pfhist" not in message
        assert hint is None or "__pfhist" not in hint


def _object_history_source(name, shape):
    if shape == "drawing":
        return _program(
            f"h() =>\n    label {name} = na\n    x = {name}[1]\n    1.0\n",
            "plot(h())\n",
        )
    return _program(
        f"h() =>\n    Holder {name} = Holder.new(close)\n"
        f"    y = {name}[1]\n    nz({name}.value)\n",
        "plot(h())\n",
        prelude="type Holder\n    float value\n",
    )


# A local object's history belongs to the declaration, including when
# its name also starts a built-in namespace.
_OBJECT_HISTORY_CASES = [
    pytest.param(name, shape, id=f"{shape}-{name}")
    for shape in ("drawing", "udt")
    for name in _LOCAL_NAMES
]


@pytest.mark.parametrize("name,shape", _OBJECT_HISTORY_CASES)
def test_drawing_and_object_locals_read_with_history_match_renamed_control(name, shape):
    control_source = _object_history_source("aa", shape)
    subject_source = _object_history_source(name, shape)
    control_status, control_cpp, control = _outcome_with_cpp(control_source)
    subject_status, subject_cpp, subject = _outcome_with_cpp(subject_source)
    assert subject_status == control_status
    assert control
    if control_status == "accepted":
        assert control_cpp.strip()
        assert _normalize_local(subject_cpp, name, control_cpp) == control_cpp
    kept = _drop_divergence_warnings(name, subject_source, subject_status, subject)
    assert kept == _renamed_diagnostics(control, name)
    for message, hint in subject:
        assert "__pfhist" not in message
        assert hint is None or "__pfhist" not in hint


def test_census_names_the_support_check_flags_as_divergent_are_pinned():
    from pineforge_codegen.support_checker import DIVERGENT_VARS

    # The comparison rows take their expectation from this table, so an edit
    # of the table itself is caught here against a written list.
    assert set(DIVERGENT_VARS) & set(_LOCAL_NAMES) == {
        "bar_index", "last_bar_index", "timenow",
    }
