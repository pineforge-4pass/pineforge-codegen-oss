"""Boolean observers: compare the emitted function body, not the surrounding TU."""

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.codegen.base import CodeGen
from tests._compile import compile_cpp
from tests.test_library_v5 import _body


def _emit(version, body, call="observe()"):
    source = (
        '//@version=6\nstrategy("Observers")\nimport local/Values/1 as V\n'
        f'result = V.{call}\nstrategy.entry("L", strategy.long, comment = result)\n'
    )
    library = f'//@version={version}\nlibrary("Values")\n{body}\n'
    return transpile(source, libraries={"local/Values/1": library})


def _observer(version, expression):
    cpp = _emit(version, f"export observe() => {expression}")
    return _body(cpp, "Values_v1__observe").strip()


@pytest.mark.parametrize("expression,fragment", [
    pytest.param('true == false ? "y" : "n"', "==", id="comparison"),
    pytest.param('string(true)', '"true"', id="string-cast"),
    pytest.param('str.format("{0}", true)', "_PFTvFormatValue", id="format-argument"),
    pytest.param('str.tostring(false)', '"false"', id="tostring"),
    pytest.param("str.tostring(session.isfirstbar_regular)", '"true"', id="predicate-binding"),
])
def test_defined_boolean(expression, fragment):
    """Only the library version varies. Compare the entire observer body."""
    current = _observer(6, expression)
    legacy = _observer(5, expression)
    assert fragment in current
    assert legacy == current


@pytest.mark.parametrize("positional,keyword", [
    pytest.param("na(b)", "na(x = b)", id="na"),
    pytest.param("nz(b, true)", "nz(source = b, replacement = true)", id="nz"),
    pytest.param("fixnan(b)", "fixnan(source = b)", id="fixnan"),
])
def test_boolean_source_binding(positional, keyword):
    """v6 disallows either spelling. Compare both bound bodies in v5."""
    def emitted(call):
        cpp = _emit(5, f'export observe() =>\n    bool b = na\n    {call} ? "y" : "n"')
        return _body(cpp, "Values_v1__observe")

    body = emitted(positional)
    assert "is_na(" in body
    assert body == emitted(keyword)


@pytest.mark.parametrize("scope", ["expression", "program"], ids=["expression", "program"])
def test_conversion_reachability(monkeypatch, scope):
    """Query the real bound tree while its observer is being emitted."""
    visit = CodeGen._visit_str_call
    found = []

    def observe(self, name, node):
        if name == "tostring" and getattr(self, "_active_func_name", None):
            found.append(self._contains_bool_text(node) if scope == "expression"
                         else self._has_bool_text())
        return visit(self, name, node)

    monkeypatch.setattr(CodeGen, "_visit_str_call", observe)

    def query(version):
        found.clear()
        body = _observer(version, "str.tostring(barstate.islast)")
        assert found and all(found)
        return body

    assert query(6) == query(5)


def test_boolean_history_observers():
    """One slot must transport validity through the full chain of observers."""
    cpp = _emit(5, '''export observe(float x) =>
    b = x > 0
    bool prior = b[1]
    bool changed = prior != b
    bool held = fixnan(changed)
    str.format("{0}/{1}/{2}/{3}", na(changed), nz(held, nz(b)), string(prior), str.tostring(b))''',
                "observe(close[1])")
    body = _body(cpp, "Values_v1__observe")
    assert "Series<_pf_bool>" in cpp
    assert "_pf_bool _prev_fixnan_" in cpp
    assert "_pf_bool Values_v1__observe__prior =" in body
    assert "_pf_bool Values_v1__observe__changed =" in body
    assert "_pf_bool Values_v1__observe__held =" in body
    assert "na<bool>()" not in body
    compile_cpp(cpp + """
static_assert(is_na(_pf_bool{}));
static_assert(!static_cast<bool>(_pf_bool{}));
static_assert(!is_na(_pf_bool(false)));
static_assert(is_na(_pf_bool{} == false));
static_assert(is_na(true != _pf_bool{}));
static_assert(_pf_bool(false) != _pf_bool(true));
""", label="boolean history observers")
