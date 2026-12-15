"""Receiver traversal for footprint calls."""

from pineforge_codegen.lexer import Lexer
from pineforge_codegen.parser import Parser
from pineforge_codegen.support_checker import SupportChecker


def _parse(body):
    source = '//@version=6\nstrategy("Members")\n' + body
    return Parser(Lexer(source).tokenize(), source=source).parse()


def test_footprint_receivers_reach_the_identifier_visitor():
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    visited = []

    class Recorder(SupportChecker):
        def _visit_Identifier(self, node):
            visited.append(node.name)
            super()._visit_Identifier(node)

    program = _parse("""read(footprint footprint) => footprint.delta()
other(footprint fp) => footprint.delta(fp)
""")
    assert Recorder(program).check() == []
    assert visited == ["footprint", "footprint", "fp"]


def test_vwap_literal_anchors_use_the_same_check():
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    anchors = []

    class Recorder(SupportChecker):
        def _check_ta_vwap_anchor(self, node):
            anchors.append(node.args[1].args[0].value)
            super()._check_ta_vwap_anchor(node)

    program = _parse("""a = ta.vwap(close, timeframe.change("D"))
b = ta.vwap(close, timeframe.change("1D"))
c = ta.vwap(close, timeframe.change("1W"))
""")
    assert Recorder(program).check() == []
    assert anchors == ["D", "1D", "1W"]
    assert not hasattr(SupportChecker, "_VWAP_DAILY_ANCHOR_TFS")


def test_vwap_reassigned_anchor_uses_ordinary_bindings():
    # Derived from the general path (no special case); no TradingView reading; internal: no visible output
    program = _parse("""var bool vAnchor = timeframe.change("D")
vAnchor := timeframe.change("1W")
vValue = ta.vwap(close, vAnchor)
""")
    checker = SupportChecker(program)
    assert checker.check() == []
    declaration, assignment, result = program.body[-3:]
    binding = checker._security_symbol_refs[id(result.value.args[1])]
    assert checker._security_symbol_defs[binding] is declaration.value
    assert checker._security_symbol_rebinds[binding] == [assignment.value]
    assert not hasattr(checker, "_persistent_decl_names")
    assert not hasattr(checker, "_is_daily_timeframe_change")
