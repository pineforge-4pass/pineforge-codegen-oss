"""Expression lowering at typed and lexically bound use sites."""

from pineforge_codegen import transpile
from pineforge_codegen.analyzer import Analyzer
from pineforge_codegen.codegen import CodeGen
from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser


def _generator(body):
    source = '//@version=6\nstrategy("Bindings")\n' + body
    program = Parser(Lexer(source).tokenize(), source=source).parse()
    return CodeGen(Analyzer(program).analyze())


def test_callable_local_is_not_available_at_script_scope():
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    generator = _generator(
        "f(float x) =>\n    innerValue = x + 1\n    innerValue\n"
        "outerValue = f(close)\n"
    )
    assert generator._ident_is_resolvable("outerValue")
    assert not generator._ident_is_resolvable("innerValue")


def test_method_effects_belong_to_the_bound_receiver():
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    cpp = transpile("""//@version=6
strategy("Bound methods")
type Reader
    int n = 0
type Counter
    int n = 0
method push(Reader self) => self.n
method sample(Reader self) => self.n
method sample(Counter self) =>
    self.n += 1
    self.n
r = Reader.new()
c = Counter.new()
readPush = str.tostring(r.n) + str.tostring(r.push())
readOnly = str.tostring(r.n) + str.tostring(r.sample())
readWrite = str.tostring(c.n) + str.tostring(c.sample())
""")
    for name in ("readPush", "readOnly", "readWrite"):
        assignment = next(line for line in cpp.splitlines() if line.strip().startswith(name + " ="))
        assert ("__pf_binop_lhs_" in assignment) == (name == "readWrite")


def test_shadowed_namespace_call_can_observe_a_write():
    # TradingView's array_negative_index reads 99 before remove changes
    # the last element. The same left-to-right rule applies to methods.
    cpp = transpile("""//@version=6
strategy("Receiver order")
type Counter
    int n = 0
method abs(Counter self) => self.n
method sign(Counter self) =>
    self.n += 1
    self.n
observe(Counter math) =>
    str.tostring(math.abs()) + str.tostring(math.sign())
observed = observe(Counter.new())
""")
    expression = next(line for line in cpp.splitlines()
                      if "_udt_Counter_abs(" in line and "_udt_Counter_sign(" in line)
    assert "__pf_binop_lhs_" in expression


def test_field_write_does_not_mark_another_point_with_the_same_name():
    # TradingView accepts (p[1]).price for an unchanged point
    # (test_udt_history.py, chart_point). The local write is to another p.
    cpp = transpile("""//@version=6
strategy("Independent points")
edit() =>
    p = chart.point.from_index(bar_index, open)
    p.price := high
    p.price
p = chart.point.from_index(bar_index, close)
adjusted = edit()
earlier = (p[1]).price
plot(earlier - adjusted)
""")
    assert any("earlier = " in line and "[1].price" in line for line in cpp.splitlines())
