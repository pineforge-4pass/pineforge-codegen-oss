"""The generated C++ without what a live run saves of its script.

Each class names its members for that, and the strategy's class has two calls
more, or three (codegen/saved_state.py). A script computes the same with and
without them, so an earlier text is compared with today's text without them. What
they do is tested in ``test_saved_state.py``.
"""

import re

_CALLS = re.compile(
    r"^\n    PF_SAVED_INSIDE\(GeneratedStrategy\) \{\n(?:.*\n)*?    \}\n"
    r"    bool save_script_state\(.*\n(?:.*\n)*?    \}\n"
    r"    bool load_script_state\(.*\n(?:.*\n)*?    \}\n"
    r"(?:    std::unique_ptr<pineforge::RuntimeContextEvaluator> load_runtime_request\(\n"
    r"(?:.*\n)*?    \}\n)?", re.M)
# The same of a request that is made while the run goes.
_CALLS_OF_A_REQUEST = re.compile(
    r"^        _RuntimeSec\d+\(GeneratedStrategy\* owner_value, pineforge::save::Reader& in\)\n"
    r"(?:.*\n)*?        \}\n"
    r"        bool save_state\(.*\n(?:.*\n)*?        \}\n", re.M)
_LINE_INSIDE = re.compile(r"^( *)PF_SAVED_INSIDE\(\w+\) \{\n(?:.*\n)*?\1\}\n", re.M)
_ONE_LINE = re.compile(
    r"^(?:#include <pineforge/(?:save/\w+|source/save_ta)\.hpp>"
    r"|template struct pineforge::save::Line<.*>;"
    r"|PF_SAVED\(\w+, \w+\);"
    r"| *// not saved: .*)\n", re.M)
# The order receipt lists the calls of the engine that the class answers or makes.
# With them a loaded run takes its checkpoint anew. Beside a varip object the
# function says more, was there before, and stays.
_TAKEN_ANEW = re.compile(
    r"^    // `take` takes the checkpoint of a loaded run anew\.\n"
    r"    template <typename _PFTake>\n"
    r"    void take_again\(_PFTake take\) \{\n"
    r"(?:        // object memory: begin\n(?:.*\n)*?        // object memory: end\n)?"
    r"        take\(\);\n"
    r"(?:        // object memory: begin\n(?:.*\n)*?        // object memory: end\n)?"
    r"    \}\n", re.M)
_IN_THE_RECEIPT = re.compile(
    r'\\"(?:load_runtime_request|(?:load|save)_(?:runtime_security_cursor|script_state))\\",')


def without_saved_state(cpp: str) -> str:
    """An earlier text stays as it is."""
    for pattern in (_CALLS, _CALLS_OF_A_REQUEST, _LINE_INSIDE, _ONE_LINE, _IN_THE_RECEIPT,
                    _TAKEN_ANEW):
        cpp = pattern.sub("", cpp)
    return cpp
