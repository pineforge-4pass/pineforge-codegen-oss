"""Empty selection arms name the chart; an invalid text there is the run's to refuse."""

import json
from pathlib import Path

import pytest

from pineforge_codegen import transpile


SOURCES = (
    ('//@version=6\nstrategy("Conditional request target")\n'
     'empty = input.bool(true, "Empty")\n'
     'tf = if empty\n'
     '    ""\n'
     'else\n'
     '    "240"\n'
     'value = request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n'
     'plot(value)\n'),
    ('//@version=6\nstrategy("Block switch request target")\n'
     'empty = input.bool(true, "Empty")\n'
     'tf = switch empty\n'
     '    true =>\n'
     '        selectedTarget = ""\n'
     '        selectedTarget\n'
     '    =>\n'
     '        selectedTarget = "240"\n'
     '        selectedTarget\n'
     'value = request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n'
     'plot(value)\n'),
    ('//@version=6\nstrategy("String selector block request target")\n'
     'routeChoice = input.string("chart", "Route", options = ["chart", "explicit"])\n'
     'chosenInterval = switch routeChoice\n'
     '    "chart" =>\n'
     '        armInterval = ""\n'
     '        armInterval\n'
     '    =>\n'
     '        armInterval = "240"\n'
     '        armInterval\n'
     'observedMean = request.security(syminfo.tickerid, chosenInterval, ta.sma(close, 3))\n'
     'plot(observedMean)\n'),
)


@pytest.fixture
def protocol():
    root = Path(__file__).resolve().parent.parent
    namespace = {}
    glue = (root / "gate" / "glue.py").read_text(encoding="utf-8")
    exec(compile(glue.replace('"/codegen"', repr(str(root))), "glue.py", "exec"),
         namespace)
    return lambda source: json.loads(namespace["transpile_json"](source))


@pytest.mark.parametrize("text", ["", "1Q"])
@pytest.mark.parametrize("pine", SOURCES)
def test_timeframe_selection_arm_reaches_registration(protocol, pine, text):
    # expectation corrected: "1Q" refused with PF-E1098 -> translated, because its words are
    # the ones TradingView stops the run with (docs/PUBLIC_CONTRACT.md), and a run can choose
    # the other arm. The registration refuses the text a run chooses.
    envelope = protocol(pine.replace('""', f'"{text}"'))
    assert envelope["ok"]
    registration = envelope["cpp"].split("register_security_eval(0, ", 1)[1]
    assert f'std::string("{text}")' in registration.split(", input_tf_", 1)[0]


@pytest.mark.parametrize("pine", SOURCES)
def test_nonempty_timeframe_selection_arm_keeps_translating(pine):
    # A nonempty literal takes the same registration path.
    assert isinstance(transpile(pine.replace('""', '"60"')), str)


def test_empty_scalar_ternary_timeframe_keeps_translating():
    pine = ('//@version=6\nstrategy("Scalar ternary target")\n'
            'pick = input.bool(true, "Pick")\n'
            'tf = pick ? "" : "240"\n'
            'value = request.security(syminfo.tickerid, tf, ta.sma(close, 3))\n'
            'plot(value)\n')
    # Preservation control: a scalar ternary never enters an if/switch arm.
    assert isinstance(transpile(pine), str)


@pytest.mark.parametrize("selection", (
    'if pick\n    ""\nelse\n    "240"',
    'switch pick\n    true => ""\n    => "240"',
    'if pick\n    "60"\nelse\n    ""',
    'switch pick\n    true => "60"\n    => ""',
    'if pick\n    localTf = ""\n    localTf\nelse\n    "240"',
    'if pick\n    string localTf = ""\n    localTf\nelse\n    "240"',
    'if pick\n    localTf = ""\n    switch pick\n        true => localTf\n        => "240"\nelse\n    "60"',
))
def test_bound_and_aliased_selections_keep_the_empty_arm(selection):
    setup = '//@version=6\nstrategy("Selection aliases")\npick = input.bool(true)\n'
    for prefix, timeframe in (
        (f"chosen = {selection}\n", "chosen"),
        (f"chosen = {selection}\naliasTf = chosen\n", "aliasTf"),
    ):
        pine = (setup + prefix +
                f'value = request.security(syminfo.tickerid, {timeframe}, close)\n'
                'plot(value)\n')
        registration = transpile(pine).split("register_security_eval(0, ", 1)[1]
        assert 'std::string("")' in registration.split(", input_tf_", 1)[0]


def test_runtime_timeframe_arm_is_not_assumed_empty():
    pine = ('//@version=6\nstrategy("Runtime timeframe arm")\n'
            'pick = input.bool(true)\nrequestedTf = input.timeframe("")\n'
            'tf = if pick\n    chosenTf = requestedTf\n    chosenTf\n'
            'else\n    "240"\n'
            'value = request.security(syminfo.tickerid, tf, close)\nplot(value)\n')
    # Preservation control: an input read is not a proven empty constant.
    assert isinstance(transpile(pine), str)


def test_nonempty_typed_local_timeframe_arm_keeps_translating():
    pine = ('//@version=6\nstrategy("Typed timeframe arm")\npick = input.bool(true)\n'
            'tf = if pick\n    string localTf = "60"\n    localTf\n'
            'else\n    "240"\n'
            'value = request.security(syminfo.tickerid, tf, close)\nplot(value)\n')
    # Preservation control: a string identity cast does not make "60" empty.
    assert isinstance(transpile(pine), str)


@pytest.mark.parametrize("selection", (
    'if pick\n    inheritedTf\nelse\n    "240"',
    'switch pick\n    true => inheritedTf\n    => "240"',
))
def test_constant_timeframe_arm_is_followed(selection):
    pine = ('//@version=6\nstrategy("Constant timeframe arm")\n'
            'pick = input.bool(true)\nbaseTf = ""\ninheritedTf = baseTf\n'
            f'tf = {selection}\n'
            'value = request.security(syminfo.tickerid, tf, close)\nplot(value)\n')
    registration = transpile(pine).split("register_security_eval(0, ", 1)[1]
    assert 'std::string("")' in registration.split(", input_tf_", 1)[0]
