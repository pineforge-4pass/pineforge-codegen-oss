"""Pin the confirmed-bar receipt of a request made inside the function that declares
a local spelled like a built-in variable.

The analysis gives such a local a private spelling. The receipt renders each request's
expression as the script wrote it. Each row reads the whole receipt document back out of
the emitted C++ and compares it with the document of the same script written with a
neutral local name: the two documents must be equal except for the expression text of
the request, and the private spelling occurs nowhere. These checks do not run the
emitted code.
"""

import copy
import json

import pytest

from tests.test_builtin_named_locals_scope import _LOCAL_NAMES, _program
from tests.test_strategy_capabilities import emitted_confirmed_receipt


# The fields of a receipt request entry besides its expression.
_ENTRY_FIELDS = {
    "function", "symbol", "timeframe", "lookahead", "gaps", "heikinashi", "feed",
}

# Each payload reads the local with history; {name} is the local's spelling.
_PAYLOADS = [
    pytest.param("nz({name}[1])", id="nz-history"),
    pytest.param("{name}[1]", id="plain-history"),
]


def _receipt(local, payload):
    source = _program(
        f"f() =>\n    {local} = close\n"
        f'    request.security(syminfo.tickerid, "60", {payload.format(name=local)})\n',
        "plot(f())\n",
    )
    return emitted_confirmed_receipt(source)


def _without_expressions(receipt):
    """A deep copy of the receipt document without the request expressions."""
    stripped = copy.deepcopy(receipt)
    for entry in stripped["requests"]:
        del entry["expression"]
    return stripped


# The request works the expression out with names of its own. The receipt names what the
# script asks for, as it does for a script's own variable of a built-in's name
# (tests/test_strategy_capabilities.py).
@pytest.mark.parametrize("payload", _PAYLOADS)
@pytest.mark.parametrize("name", _LOCAL_NAMES)
def test_confirmed_bar_receipt_keeps_authored_spelling_of_builtin_named_local(name, payload):
    control = _receipt("aa", payload)
    subject = _receipt(name, payload)
    assert len(control["requests"]) == len(subject["requests"]) == 1, (control, subject)
    control_entry, subject_entry = control["requests"][0], subject["requests"][0]
    assert control_entry["expression"] == payload.format(name="aa")
    assert subject_entry["expression"] == payload.format(name=name)
    assert _ENTRY_FIELDS <= set(control_entry)
    # Everything else the document holds is the control's. The originals are left
    # untouched.
    assert _without_expressions(subject) == _without_expressions(control)
    for receipt in (control, subject):
        text = json.dumps(receipt, sort_keys=True)
        assert "__pf" not in text, text
