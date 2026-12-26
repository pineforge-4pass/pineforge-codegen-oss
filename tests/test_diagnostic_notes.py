"""Real Python/browser interfaces for the explicitly bounded NOTE migration."""

import json
import copy
import hashlib
import re
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from pineforge_codegen import diagnostics_catalog, transpile_full
from pineforge_codegen.errors import CompileError, Level
from pineforge_codegen.errors import Diagnostic, Phase, SourceLocation
from pineforge_codegen.diagnostic_codes import classify, parse_template, render, render_diagnostic
from tests._checked_ta_cpp import with_checked_ta
from tests._legacy_cpp import legacy_tickerid_cpp, without_order_forms, without_trade_history_policy
from tests._own_lines import no_own_lines
from tests._reference_hunks import with_hunk


FIXTURES = Path(__file__).parent / "fixtures" / "diagnostic_notes"
CASES = json.loads((FIXTURES / "interfaces.json").read_text())["cases"]
MATH_CASES = json.loads((FIXTURES / "interfaces.json").read_text())["math_keyword_cases"]
DELTA = json.loads((FIXTURES / "delta.json").read_text())
NOTE_CODES = set(DELTA["severity_changes"])
TEXT_DELTAS = {
    **DELTA["text_changes"],
    # Engine 1.15.0 changed the default. Keep the historical message and hint
    # from the frozen catalog delta, and check the new explanation just as strictly.
    "PF-W1505": {
        **DELTA["text_changes"]["PF-W1505"],
        "explanation": (
            "PineForge no longer reports this note. Since engine 1.15.0, a chart EMA "
            "starts by default with the average of the first length values."
        ),
    },
    "PF-W2001": {
        "message": (
            "Untyped parameter ''{param}'' of callable ''{callee}'' receives {shared} "
            "and {incoming} at its written calls; a copy per call path would exceed "
            "{max_family_variants} copies and four per written call, so the calls share "
            "one body. When calls mix only int and float, PineForge converts int arguments "
            "to float. Other mixtures keep the type of the first call. Declare the "
            "parameter type to choose it."
        ),
        "explanation": (
            "The copy limit makes calls share one parameter type. If the arguments are "
            "all int or float and any is float, the parameter takes float. Other "
            "combinations keep the first argument type."
        ),
    },
    # expectation corrected: the short lists of types -> every type of a value, because arrays, maps
    # and matrices hold the same types (pineforge_codegen/codegen/value_types.py).
    "PF-E1002": {
        "message": (
            "{context}: the value type of a map must be a type of Pine or of the script, "
            "and not another collection."
        ),
        "explanation": (
            "The values of a map have one type: float, int, bool, string, color, a drawing type, "
            "chart.point, an enum or an object type of the script. An array, a matrix or another "
            "map is no such type; put the collection into a field of an object."
        ),
    },
    "PF-E1059": {
        "message": (
            "The value type of a map must be a type of Pine or of the script, "
            "and not another collection."
        ),
        "explanation": (
            "The value type of map.new can be float, int, bool, string, color, a drawing type, "
            "chart.point, an enum or an object type of the script. An array, a matrix or another "
            "map is no such type; put the collection into a field of an object."
        ),
    },
    "PF-E1062": {
        "message": "matrix<{t}>: the element type must be a type of Pine or of the script.",
        "explanation": (
            "The elements of a matrix have one type: float, int, bool, string, color, a drawing "
            "type, chart.point, an enum or an object type of the script. The name between the "
            "angle brackets is none of these."
        ),
    },
    "PF-W1002": {
        "message": (
            "{context}: the value type of a map must be a type of Pine or of the script, "
            "and not another collection."
        ),
        "explanation": (
            "Releases up to 1.16.0 gave this warning inside a switch arm for a map whose values "
            "were not float, int, bool or string. Later ones refuse a collection as the value of "
            "a map in every arm, with PF-E1002."
        ),
    },
    "PF-W1059": {
        "message": (
            "The value type of a map must be a type of Pine or of the script, "
            "and not another collection."
        ),
        "explanation": (
            "Releases up to 1.16.0 gave this warning inside a switch arm for a map.new whose "
            "values were not float, int, bool or string. Later ones refuse a collection as the "
            "value of a map in every arm, with PF-E1059."
        ),
    },
    "PF-W1062": {
        "message": "matrix<{t}>: the element type must be a type of Pine or of the script.",
        "explanation": (
            "Releases up to 1.16.0 gave this warning inside a switch arm for a matrix whose "
            "elements were not float, int, bool, string, color or an object of the script. Later "
            "ones refuse an unknown element type in every arm, with PF-E1062."
        ),
    },
    # A tuple that a request reads can hold a color as well.
    "PF-E2033": {
        "message": (
            "request.security tuple-return helpers support two or more int, float, bool, string "
            "or color elements; inferred {tuple_size} element(s) [{inferred_types}]"
        ),
        "explanation": (
            "A function called inside request.security that gives a tuple has to give two or more "
            "int, float, bool, string or color values. PineForge read another shape here: a single "
            "value, or one of another type, such as an object or a drawing."
        ),
    },
    # The error covers every built-in function now, and a number out of its range.
    "PF-E1088": {
        "explanation": (
            "The call has an argument that TradingView's function does not have, lacks "
            "one that it needs, or gives one a value that TradingView does not take, "
            "such as a number outside its range."
        ),
    },
    # A request of another symbol reads the bars that the host has for it. What PineForge lacks are
    # other types of chart, and other sessions and adjustments of a symbol.
    **{code: {"explanation": sentence} for code, sentence in {
        "PF-W1028": (
            "ticker.kagi builds a Kagi symbol, and PineForge has no bars of that type of chart. "
            "The run stops where a trade reads the value."),
        "PF-W1029": (
            "ticker.linebreak builds a Line Break symbol, and PineForge has no bars of that type of "
            "chart. The run stops where a trade reads the value."),
        "PF-W1030": (
            "ticker.modify gives a symbol another session or another adjustment, and PineForge has "
            "no bars for it. The run stops where a trade reads the value."),
        "PF-W1031": (
            "ticker.new builds another symbol identifier. PineForge no longer reports this warning."),
        "PF-W1032": (
            "ticker.pointfigure builds a Point and Figure symbol, and PineForge has no bars of that "
            "type of chart. The run stops where a trade reads the value."),
        "PF-W1033": (
            "ticker.renko builds a Renko symbol, and PineForge has no bars of that type of chart. "
            "The run stops where a trade reads the value."),
    }.items()},
    # The calls of a script's own functions are held to these four as well, not only a method's.
    **{code: {"explanation": sentence} for code, sentence in {
        "PF-E2024": (
            "A call gives the same parameter both by position and by keyword; pass it only once."),
        "PF-E2025": (
            "A call omits a parameter that has no default value; pass an argument for it."),
        "PF-E2026": (
            "A call passes more positional arguments than the function or method has parameters; "
            "remove the extra arguments."),
        "PF-E2027": (
            "A call uses a keyword argument name that the function or method does not declare; "
            "check the parameter spelling."),
    }.items()},
    # expectation corrected: both sentences described an older version, because a function takes maps
    # of two kinds by now, and an array or a map has a history nearly everywhere.
    **{code: {"explanation": sentence} for code, sentence in {
        "PF-E2030": (
            "The function reads an earlier value of a parameter without a type, such as x[1]. One "
            "call gives it a map and another a value of another kind, and PineForge can't keep both "
            "in one function. Write a function for each kind."),
        "PF-W5012": (
            "PineForge keeps no history of this array or map here and reads the element that it has "
            "now, so the result can differ from TradingView."),
    }.items()},
    # Most requests can run a loop that keeps state now. The text says the ways out for the others.
    **{f"PF-E{number}": {
        "explanation": (
            "Most requests can run such a loop on the requested bars. This one cannot. Compute the "
            "value before the loop, or ask for it in a request of its own."
        ),
    } for number in range(3030, 3040)},
    # Most requests can run such a function now. The text says the way out for the others.
    # expectation corrected: both texts sent the user around copy(), which such a request runs now.
    "PF-E3026": {
        "hint": (
            "Write the function without for ... in, break, continue and a switch on a line of its own."
        ),
        "explanation": (
            "Most requests run such a function with the lines of the script on their own bars. This "
            "one can't. Write the function without for ... in, break, continue and a switch on a "
            "line of its own."
        ),
    },
    # Such a request had no way out in its text.
    "PF-E3054": {
        "explanation": (
            "The request.security expression reads something that PineForge knows on the chart's bar "
            "alone. In a block, a loop or a function, write the request on a line of its own ahead "
            "of it."
        ),
    },
    # Most requests keep such a copy now. The text says the way out for the others.
    "PF-E6062": {
        "message": (
            "{label} inside a request.security expression is not supported in PineForge here: "
            "TradingView reads the copies the requested timeframe''s bars left, and this request "
            "cannot run the script''s lines on its own bars to keep them. Ask for that value in a "
            "request.security of its own at the top level of the script."
        ),
        "explanation": (
            "A request keeps an earlier array, matrix or map where the script's lines can run on "
            "the requested bars. Here they cannot. Ask for the value in a request of its own at the "
            "top level of the script."
        ),
    },
    # The warnings are left to such a request, too.
    **{f"PF-W{number}": {
        "explanation": (
            f"{asked} This one cannot. {given}"
        ),
    } for number, asked, given in (
        (3006, "Most requests run such a function on the requested bars.",
         "The function then runs on the chart's bar, where its value can differ from TradingView's."),
        (3009, "Most requests run such a method on the requested bars.",
         "The method then runs on the chart's bar, where its value can differ from TradingView's."),
        (3010, "Most requests run such calls on the requested bars.",
         "The calls then run on the chart's bar, where their values can differ from TradingView's."),
        (3012, "The request reads an earlier value of a variable from a tuple declaration. "
               "Most requests keep it on the requested bars.",
         "The value is then the chart's and can differ from TradingView's."),
        (3013, "The request reads an earlier value of a variable inside a built-in call. "
               "Most requests keep it on the requested bars.",
         "The value is then the chart's and can differ from TradingView's."),
    )},
    # Retired: every request reads the value at its own line.
    "PF-W3001": {
        "explanation": (
            "PineForge no longer reports this warning. A request reads the timeframe "
            "that stands at its own line, also with dynamic_requests = false."
        ),
    },
    # Retired: a request reads its timeframe when it runs.
    **{code: {"explanation": "PineForge no longer reports this error. " + sentence} for code, sentence in {
        "PF-E3006": "An arm of a switch may give a timeframe that only the run knows: the request reads it when it runs.",
        "PF-E3008": "The selector of a switch that picks a timeframe may be a value that only the run knows: the request reads its timeframe when it runs.",
        "PF-E3009": "A case of a switch that picks a timeframe may be a value that only the run knows: the request reads its timeframe when it runs.",
    }.items()},
}
BEFORE = json.loads((FIXTURES / "catalog.before.json").read_text())["codes"]
PRODUCT_BEFORE = json.loads((FIXTURES / "product.before.json").read_text())
CATALOG_ENTRY_ADDITIONS = {
    # TradingView can read a function's own na for an argument that an order leaves out.
    "PF-E2105": {
        "severity": "error",
        "area": "analysis",
        "message": (
            "TradingView accepts the name na for a variable, but then reads that "
            "variable wherever {function_name} leaves out an argument, such as the {argument}."
        ),
        "hint": "Give the variable another name, for example na_value.",
        "explanation": (
            "When a function has its own variable named na, TradingView can use its "
            "value for an argument that an order outside the function leaves out. "
            "For example, na = close in a function can set the quantity of an order "
            "below it to the closing price."
        ),
        "args": {"function_name": {"kind": "identifier"}, "argument": {"kind": "text"}},
        "user_message": "TradingView can use na for the omitted {argument} in {function_name}.",
    },
    # Multiplication and nz can read the same constant differently on TradingView.
    "PF-E2106": {
        "severity": "error",
        "area": "analysis",
        "message": (
            "TradingView reads a constant named na as the missing value in some "
            "places and as its value in others."
        ),
        "hint": "Give the variable another name, for example na_value.",
        "explanation": (
            "When na names a constant or a parameter given a constant, multiplying "
            "it can give a missing value even when nz reads the constant itself."
        ),
        "args": {},
        "user_message": "TradingView sometimes reads a constant named na as a missing value.",
    },
    # TradingView runs the script without asking for data in an uncalled function.
    # Retired: such a request is noted like any other whose value nothing reads.
    "PF-W1556": {
        "severity": "warning",
        "area": "support",
        "message": (
            "PineForge leaves out {function}() because the script never calls it. "
            "Calling it would cause this error: {reason}"
        ),
        "hint": None,
        "explanation": (
            "A request in a function the script never calls needs no data. "
            "The warning explains why PineForge could not run the request."
        ),
        "args": {"function": {"kind": "identifier"}, "reason": {"kind": "text"}},
        "user_message": (
            "PineForge leaves out {function}() because the script never calls it. "
            "Calling it would cause an error."
        ),
    },
    # The call is right on TradingView, and only this use of the argument has no effect here.
    "PF-W1557": {
        "severity": "warning",
        "area": "support",
        "message": "{name} does not act on this ''{parameter}'' in PineForge.",
        "hint": (
            "Give the argument a value that is known before the first bar. With "
            "ignore_invalid_timeframe, also request each array by itself: a tuple of arrays "
            "cannot be na."
        ),
        "explanation": (
            "PineForge takes the call, but the run cannot follow this argument. Without "
            "ignore_invalid_timeframe a timeframe that is too large stops the run. Without "
            "currency the request has no data: its value is na where it is only drawn, and the "
            "run stops where a trade reads it."
        ),
        "args": {"name": {"kind": "identifier"}, "parameter": {"kind": "identifier"}},
        "user_message": (
            "PineForge takes this call to {name}, but does not act on its ''{parameter}''."
        ),
    },
    # Pine v6 type casting and TradingView CE10173 for a typed variable.
    "PF-E2107": {
        "severity": "error",
        "area": "analysis",
        "message": (
            'Cannot assign a value of the "{actual}" type to the "{name}" variable. '
            'The variable is declared with the "{declared}" type. '
            'Use a value such as {example}.'
        ),
        "hint": None,
        # expectation corrected: the two sentences on the type and on a quotient -> these,
        # because the explanation says the same in fewer words.
        "explanation": (
            "Pine converts an int to a float on its own, and nothing else "
            "between ints, floats, strings, bools and colors. A declared type holds "
            "for the first value and for later ones, and so does the type of a first "
            "value without a declared type. A quotient of two ints is an int there "
            "and keeps its fraction."
        ),
        "args": {
            "actual": {"kind": "type"},
            "name": {"kind": "identifier"},
            "declared": {"kind": "type"},
            "example": {"kind": "text"},
        },
        "user_message": (
            '"{name}" needs a {declared} value, but this expression has type '
            '"{actual}". Try {example}.'
        ),
    },
    # Expectation corrected for #560: PF-E5100 covers declarations with only void arms.
    "PF-E5100": {
        "severity": "error",
        "area": "codegen",
        "message": "This {kind} returns no value, so it cannot initialize a variable.",
        "hint": "Give every branch a value, or use the selection as a statement.",
        "explanation": (
            "TradingView refuses a variable declaration initialized by an if or switch "
            "whose present arms all return nothing (CE10098)."
        ),
        "args": {"kind": {"kind": "vocab", "values": ["if", "switch"]}},
        "user_message": "This {kind} must return a value to initialize a variable.",
    },
    # Expectation corrected for #561: PF-E5101 covers reassignments with only void arms.
    "PF-E5101": {
        "severity": "error",
        "area": "codegen",
        "message": "This {kind} returns no value, so it cannot be used in a reassignment.",
        "hint": "Give every branch a value, or use the selection as a statement.",
        "explanation": (
            "TradingView refuses reassignment from an if whose present arms all return "
            "nothing (CE10173). PineForge applies the same rule to switch."
        ),
        "args": {"kind": {"kind": "vocab", "values": ["if", "switch"]}},
        "user_message": "This {kind} must return a value for reassignment.",
    },
    # Expectation corrected for #517: PF-E5102 covers requested selection stores.
    # Expectation corrected for #538: any value type in a declaration arm or a reassignment's first arm.
    # Expectation corrected: a request that reads the assigned variable, too, is converted, because
    # TradingView runs it (fixtures/request_replay_tv/README.md, R-G).
    "PF-E5102": {
        "severity": "error",
        "area": "codegen",
        "message": (
            "This {kind} returns no assignable value when request.security reads a variable "
            "written in one of its arms (TradingView {tv_code})."
        ),
        "hint": "Move the store to a separate statement outside the assigned selection.",
        "explanation": (
            "TradingView takes an assigned if or switch for void when the script reads its value "
            "and a request reads only a variable stored in an arm (for a reassignment: a value of "
            "any type in its first arm, or a string in any arm). It reports CE10098 for a "
            "declaration and CE10173 for a reassignment."
        ),
        "args": {
            "kind": {"kind": "vocab", "values": ["if", "switch"]},
            "tv_code": {"kind": "vocab", "values": ["CE10098", "CE10173"]},
        },
        "user_message": (
            "This {kind} writes a variable read by request.security, so its result cannot be assigned."
        ),
    },
    # Expectation corrected for #556: PF-W2013 declares the tuple history fallback.
    "PF-W2013": {
        "severity": "warning",
        "area": "analysis",
        "message": (
            "request.security does not replay ''{name}'' because its tuple declaration "
            "cannot be replayed with history; the request reads the chart history "
            "instead, so the requested value may differ from TradingView''s."
        ),
        "hint": None,
        "explanation": (
            "The request reads an earlier value of a variable from a tuple declaration. Most "
            "requests keep it on the requested bars. This one cannot. The value is then the chart's "
            "and can differ from TradingView's."
        ),
        "args": {"name": {"kind": "identifier"}},
        "user_message": (
            "request.security uses the chart history of ''{name}'' because its tuple "
            "declaration cannot be replayed with history, so the value may differ "
            "from TradingView''s."
        ),
    },
    # Reserved builtin-enum identity copied from the stock-generated catalog.
    "PF-E2093": {
        "severity": "error",
        "area": "analysis",
        "message": "Cannot use {actual} as {expected} for {context}.",
        "hint": None,
        "explanation": "A text cannot be the default of a number, nor a number the default of a text; convert the value, for example with str.tostring(). A built-in enum is a type of its own wherever it is used.",
        "args": {
            "actual": {
                "kind": "identifier",
            },
            "expected": {
                "kind": "identifier",
            },
            "context": {
                "kind": "identifier",
            },
        },
        "user_message": "Cannot use {actual} as {expected} for {context}.",
    },
    # Pine v6's order-condition migration has its own stable identity.
    "PF-E2081": {
        "severity": "error",
        "area": "analysis",
        "message": "{key}: the ''{name}'' argument was removed in Pine v6; place the order conditionally with an if statement around the call",
        "hint": 'if close > open\n    strategy.entry("L", strategy.long)',
        "explanation": "Pine v6 removed the when argument from strategy order functions. Put the condition in an if statement around the call instead.",
        "args": {"key": {"kind": "identifier"}, "name": {"kind": "identifier"}},
        "user_message": "Pine v6 removed ''{name}'' from {key}; wrap the call in an if statement.",
    },
    "PF-E5084": {
        "severity": "error",
        "area": "codegen",
        "message": "TradingView accepts strategy.default_entry_qty(); PineForge does not support it yet: it requires a default-quantity query on the engine strategy host.",
        "hint": "Use the default quantity of strategy.entry() by omitting qty.",
        "explanation": "The generated strategy host does not expose the quantity calculation previously emitted as calc_qty. A host query is needed to implement default_entry_qty; omit qty on strategy.entry to use the engine's default sizing.",
        "args": {},
        "user_message": "The engine strategy host needs a query for the default entry quantity.",
    },
    "PF-E5085": {
        "severity": "error",
        "area": "codegen",
        "message": "polyline.all requires an engine polyline handle and live drawing arena.",
        "hint": None,
        "explanation": "The paired engine has no Polyline handle or DrawingArena<PolylineRec>. A live polyline collection cannot be represented by a numeric placeholder.",
        "args": {},
        "user_message": "The engine needs a polyline handle and live drawing arena.",
    },
    # The uses that docs/PUBLIC_CONTRACT.md names for the lists of live drawings.
    "PF-E5086": {
        "severity": "error",
        "area": "codegen",
        "message": "Drawing collection ''{kind}.all'' only supports direct size(), first(), last() and get() reads.",
        "hint": None,
        "explanation": "Drawing collections are read-only views of live handles. size(), first(), last() and get() read them directly; a search, a loop, a non-var name and a function of the script take a copy of the list. Every other use, such as changing or storing the list, is refused.",
        "args": {"kind": {"kind": "identifier"}},
        "user_message": "Read ''{kind}.all'' directly, search it, loop over it or pass it to a function of the script; it cannot be changed or stored.",
    },
    "PF-E5091": {
        "severity": "error",
        "area": "codegen",
        "message": "Unsupported TA constructor length ''{a}'' for ta.{func_name}: it is neither a compile-time constant nor derived from an input, so PineForge cannot size the indicator buffer. TradingView accepts a series length for ta.{func_name}(); PineForge does not support it yet.",
        "hint": "Use a literal, an input.*() value, or arithmetic over those for TA constructor arguments.",
        "explanation": "A TA indicator's length is neither a constant nor derived from an input, so PineForge cannot size its buffer. TradingView compiles a series length for this function, so this is a limit of PineForge, not an error in the script; use a literal, an input or arithmetic on those.",
        "args": {"a": {"kind": "identifier"}, "func_name": {"kind": "identifier"}},
        "user_message": "PineForge cannot size ta.{func_name} from a series length, which TradingView accepts.",
    },
    "PF-E5092": {
        "severity": "error",
        "area": "codegen",
        "message": "Unsupported TA constructor length ''{a}'' for ta.{func_name}: it is neither a compile-time constant nor derived from an input, so PineForge cannot size the indicator buffer. TradingView accepts a series length for ta.{func_name}(); PineForge does not support it yet.",
        "hint": "Use a literal, an input.*() value, or arithmetic over those for TA lengths.",
        "explanation": "A TA indicator's length is not a literal and not derived from an input, so PineForge cannot size its buffer. TradingView compiles a series length for this function, so this is a limit of PineForge, not an error in the script; use a literal, an input or arithmetic on those.",
        "args": {"a": {"kind": "identifier"}, "func_name": {"kind": "identifier"}},
        "user_message": "PineForge cannot size ta.{func_name} from a series length, which TradingView accepts.",
    },
}
# Codes added after this snapshot: the continuation and indentation errors
# (PF-E0038, PF-E0039), the trailing comma and mixed indentation errors
# (PF-E0040 to PF-E0042), the import refusals with a hint (PF-E2040,
# PF-E2041), the bool-cannot-be-na errors (PF-E2042 to PF-E2044), the
# int/float and numeric-condition errors (PF-E2045, PF-E2046), the source
# syntax errors (PF-E0043 to PF-E0045), the string literal that is not
# valid Unicode (PF-E0046), the string
# source of nz and fixnan (PF-E2047), the operator errors (PF-E2048 to
# PF-E2052), the function definition scope errors (PF-E2053 to PF-E2060), the
# untyped na declaration error (PF-E2061), the bool and type mismatch errors
# (PF-E2066 to PF-E2079), the parameter qualifier and variadic keyword errors
# (PF-E2080, PF-E2082), the type field default error (PF-E2087), the
# strategy.default_entry_qty price type errors
# (PF-E2083 to PF-E2086) and the strategy() declaration errors (PF-E5080 to
# PF-E5082), the missing value lowering error (PF-E5083) and the requested
# selection errors (PF-E3102 to PF-E3105 and PF-E3110), including an unmeasured empty
# requested-timeframe arm, the two math keyword refusals (PF-E5089, PF-E5090),
# the max_bars_back refusal (PF-E5093) and the capacity option errors
# (PF-E5094, PF-E5095, PF-E5097, PF-E5098).
CATALOG_ADDITIONS = {"PF-E0038", "PF-E0039", "PF-E0040", "PF-E0041", "PF-E0042",
                     "PF-E2040", "PF-E2041", "PF-E2042", "PF-E2043", "PF-E2044",
                     "PF-E2045", "PF-E2046", "PF-E2047", "PF-E2048", "PF-E2049",
                     "PF-E2050", "PF-E2051", "PF-E2052", "PF-E2053", "PF-E2054",
                     "PF-E2055", "PF-E2056", "PF-E2057", "PF-E2058", "PF-E2059",
                     "PF-E2060", "PF-E2061", "PF-E2062", "PF-E2063", "PF-E2064",
                     "PF-E2065", "PF-E0043", "PF-E0044", "PF-E0045",
                     "PF-E0046",  # A string literal that is not valid Unicode.
                     "PF-E0047",  # More copies of functions than one conversion holds.
                     "PF-E0048", "PF-E0049",  # A script grows past expansion_limit while it is converted.
                     "PF-E0050",  # An array of a type that nobody declares (TradingView CE10149).
                     "PF-E2066", "PF-E2067", "PF-E2068", "PF-E2069",
                     "PF-E2070", "PF-E2071", "PF-E2072", "PF-E2073",
                     "PF-E2074",  # Positional arguments after keyword arguments.
                     "PF-E2075",  # A name read where its declaration is not visible.
                     "PF-E2076", "PF-E2077", "PF-E2078",
                     "PF-E2079",  # A float step against a loop counter with int start evidence.
                     "PF-E2080",  # An argument qualifier exceeds its parameter's contract.
                     "PF-E2082",  # Keyword elements in array.from.
                     "PF-E2083", "PF-E2084", "PF-E2085", "PF-E2086",  # A non-numeric strategy.default_entry_qty price.
                     "PF-E2087",  # A type field default contains a call or authored variable.
                     "PF-E2088", "PF-E2089", "PF-E2090", "PF-E2091", "PF-E2092",  # Pine v6 forms that TradingView refuses and PineForge translated.
                     "PF-E2094",  # A single trailing level in strategy.exit (TradingView CE10042).
                     "PF-E2097",  # A global-scope-only built-in called in local scope.
                     "PF-E2098",  # A negative literal strategy.entry qty (TradingView CE10039).
                     "PF-E2099",  # A negative literal strategy.risk.max_position_size contracts (TradingView CE10039).
                     "PF-E2100",  # TradingView CE10042.
                     # TradingView's "To Pine Script version 6", Introduction:
                     # v5, earlier versions and scripts without a directive.
                     "PF-E2102", "PF-E2103", "PF-E2104",
                     "PF-E2108",  # A TradingView library with no resolver reason.
                     "PF-E2109",  # The Pine Editor can only convert scripts from v3 on.
                     "PF-E2110",  # A function assigns to a variable of the script (TradingView CE10088).
                     "PF-E2111",  # A function ends in na (TradingView CE10096).
                     "PF-E2112",  # A parameter without a type is given na (TradingView CE10189).
                     "PF-E2113",  # A function without types keeps a text and a number in one variable.
                     "PF-E2114",  # The past of a literal or of a built-in constant (TradingView CE10167).
                     "PF-E2115",  # A matrix, a row or an array joined to one of other elements.
                     "PF-E2116",  # The name of a built-in variable that is read above (CE10190).
                     "PF-E2117",  # An array, a matrix or a map in a place for one of another type.
                     "PF-E2120",  # What a request can't take from the strategy (TradingView CE10059).
                     "PF-E2140",  # A name declared twice in one scope (TradingView CE10095).
                     "PF-E2150",  # A built-in that gives nothing where a value is needed.
                     "PF-E2151",  # Another number of names than of values.
                     "PF-E2152",  # The name of a group, a type, an enum or a function as a value.
                     "PF-E3102", "PF-E3103", "PF-E3104", "PF-E3105", "PF-E3110",
                     "PF-E3111",
                     "PF-E3112",  # A declared parameter whose argument the request cannot evaluate.
                     "PF-E3106", "PF-E3107",  # A requested TA argument whose variable another line writes.
                     "PF-E3108", "PF-E3109", "PF-E3113",  # What a request takes from the chart's bar.
                     "PF-E3114", "PF-E3115", "PF-E3116", "PF-E3117",  # A request's symbol or timeframe from a function's own variable or another request.
                     "PF-E3118",  # An array in a request and the past of a variable named like a bar's field.
                     # A request whose context PineForge cannot follow to the call: a variable of
                     # the function, a value of one pass of a loop, a name that the script changes.
                     "PF-E3119", "PF-E3120", "PF-E3121", "PF-E3122", "PF-E3123", "PF-E3124",
                     "PF-E3125",  # The past, in a request, of one that only the chart's bars have.
                     "PF-W2016",  # A plot or a line of hline() read as a number.
                     "PF-W2017",  # A constructor's value that no field gets.
                     "PF-W2018",  # A written type that neither Pine nor the script has.
                     "PF-W2019",  # A color of a version 5 library that is not written in full.
                     "PF-W2020",  # A request that names the ticker without its exchange.
                     "PF-W3014", "PF-W3015",  # What a request takes from the strategy, and an order in it.
                     "PF-W3016",  # A request inside another one that cannot run on its bars.
                     "PF-W3017",  # A variable of its function that a request gets from the chart.
                     # A list or an object that a request changes, and the chart from there can't.
                     "PF-E3126", "PF-W3018",
                     # A variable that a request reads through a function, below a line that changes it.
                     "PF-W3020",
                     "PF-W3021",  # A list or an object that a request in a loop names itself.
                     "PF-E3127",  # Recorded data in a request, asked with what only the chart's bar has.
                     "PF-E3129",  # One request for a selection's value and for what an arm stores.
                     "PF-E3130",  # What a loop gives or changes in the expression of a request (CE10052).
                     "PF-E3131",  # An object that a request can't hand to the chart.
                     "PF-E3133",  # A request calls a function that reads what its loop changes.
                     "PF-E3134",  # A variable out of another request, which only the chart has.
                     "PF-E3135",  # A request in a @pf-trace comment that has no value there.
                     "PF-E5093",  # max_bars_back(): num must resolve to a positive compile-time integer.
                     "PF-E5094",  # A capacity option must be an integer of at least its minimum, or None.
                     "PF-E5095",  # A constant history offset cannot fit history_capacity.
                     "PF-E5096",  # A string input's variable default cannot be resolved to one constant string.
                     "PF-E5097",  # history_capacity is outside the native Series constructor's range.
                     "PF-E5098",  # drawing_capacity is outside the native int64 limit argument's range.
                     "PF-E5103",  # Constant strategy slippage outside [0, 1000000] (TradingView CE10041).
                     "PF-E5104",  # Negative constant strategy margin (TradingView CE10039).
                     "PF-E5105",  # An undeclared identifier includes its namespace.
                     "PF-E5106",  # The object has no field with this name.
                     "PF-E5107",  # A function call omits a required parameter.
                     "PF-E5108",  # The named function does not exist.
                     "PF-E5109",  # An array store needs 64 bits but its elements hold 32.
                     "PF-E5110",  # A strategy() setting's text is none of its values (TradingView CE10036).
                     "PF-E5111",  # A loop counter has no history values (TradingView CE10070).
                     "PF-E5112",  # The argument types of a call fit several definitions of its name.
                     "PF-E6083",  # A history bracket straight after another one (TradingView CE10156).
                     "PF-E5114",  # A copy of an indicator or of math.sum without its state.
                     "PF-E5115",  # A method that the value does not have (TradingView CE10271).
                     "PF-E5117",  # An input's default that follows the bars (TradingView CE10123).
                     "PF-E5080", "PF-E5081", "PF-E5082", "PF-E5083", "PF-W1553",
                     "PF-W1554",  # strategy() calc_on_every_history_tick = true is not emulated.
                     "PF-W1555",  # An exit's alert text sends no alert but is part of its order.
                     "PF-W1558",  # Values that a log call names beyond arg1, or arg1 without arg0.
                     "PF-E1098", "PF-W1098",  # A request's text that is no timeframe (TradingView RE10061).
                     "PF-E1099", "PF-W1099",  # The same text in time() and the functions beside it.
                     "PF-E1100", "PF-W1100",  # The same text in timeframe.in_seconds().
                     } | set(CATALOG_ENTRY_ADDITIONS)
CATALOG_ADDITIONS.update(DELTA.get("added_codes", ()))
CATALOG_ADDITIONS |= set(DELTA["catalog_additions"])
# A refusal of the support checker has a warning with its number: PF-W1nnn is
# PF-E1nnn's text. Read off the live catalog, so a twin added later is covered
# by the sentence tests below without an edit here.
TWINS = sorted("PF-W" + code[4:] for code in diagnostics_catalog()["codes"] if code.startswith("PF-E1"))
# Up to 1.16.0 the support check only warned of what it found in an arm of a switch. It judges an
# arm like any other line now. So nothing gives these warnings any more, except for the id of
# another type of chart: that one warns wherever it stands.
CHART_TYPE_IDS = {"PF-W1028", "PF-W1029", "PF-W1030", "PF-W1032", "PF-W1033"}
NO_LONGER = "PineForge no longer reports this warning."
ARM_CLAUSE = "; inside a switch arm PineForge warns instead and keeps the arm's lowering."
ARM_DELTAS = {
    code: {"explanation": entry["explanation"].replace(ARM_CLAUSE, ". " + NO_LONGER)}
    for code, entry in BEFORE.items()
    # The others have a new text of their own, PF-W1085 in LOOKAHEAD_MIGRATION.
    if entry["explanation"].endswith(ARM_CLAUSE) and code not in {*TEXT_DELTAS, "PF-W1085"}
}
TEXT_DELTAS.update(ARM_DELTAS)
# These hints named syminfo.ticker beside syminfo.tickerid. TradingView can take another exchange's
# market for the ticker alone, so the id stands alone.
ID_ALONE = ("PF-W1500", "PF-W1523", "PF-W1531", "PF-W1532", "PF-W1539", "PF-W1540", "PF-W1551",
            "PF-W1552")
TEXT_DELTAS.update({
    code: {**TEXT_DELTAS.get(code, {}),
           "hint": BEFORE[code]["hint"].replace(" or syminfo.ticker for", " for")
                                       .replace(", syminfo.ticker)", ")")}
    for code in ID_ALONE
})

# The lookahead migration changes presentation for two existing identities.
# Keep both historical files intact and verify each old and new field exactly.
LOOKAHEAD_MIGRATION = {
    "PF-E1085": {
        "hint": (
            "Codegen only recognizes the barmerge.lookahead_* literal; other values are silently treated as lookahead_off.",
            "Use barmerge.lookahead_* constants selected by values fixed before the first bar."),
        "explanation": (
            "The lookahead argument of request.security must be written literally as barmerge.lookahead_on or barmerge.lookahead_off, the only forms PineForge reads.",
            "request.security accepts barmerge.lookahead_on or barmerge.lookahead_off directly or through immutable simple or input-selected values fixed before the first bar; series-dependent or mutable selections are unsupported."),
        "user_message": (
            "request.security lookahead requires barmerge.lookahead_on or barmerge.lookahead_off "
            "selected by immutable simple or input values fixed before the first bar."),
    },
    "PF-W1085": {
        "hint": (
            "Codegen only recognizes the barmerge.lookahead_* literal; other values are silently treated as lookahead_off.",
            "Use barmerge.lookahead_* constants selected by values fixed before the first bar."),
        "explanation": (
            "The lookahead argument of request.security must be written literally as barmerge.lookahead_on or barmerge.lookahead_off, the only forms PineForge reads; inside a switch arm PineForge warns instead and keeps the arm's lowering.",
            "request.security accepts barmerge.lookahead_on or barmerge.lookahead_off directly or through immutable simple or input-selected values fixed before the first bar. PineForge no longer reports this warning."),
        "user_message": (
            "request.security lookahead needs an immutable simple or input-selected enum. "
            "PineForge no longer reports this warning."),
    },
}

# Allow only the exact corrected hint when comparing with the historical catalog.
HINT_CORRECTIONS = {
    "PF-W1544": (
        "PineForge replays the values TradingView returned on the chart''s own bars "
        "(chart_open_ms,value). If the recording has no value for a bar, "
        "the request returns na for that bar."
    ),
    # The old hint helped nobody whose number is out of range or not a whole one.
    **dict.fromkeys(("PF-E1088", "PF-W1088"), (
        "Go by the brackets at the end of the message: they show TradingView''s list of "
        "arguments, or its own words."
    )),
    # These three had none.
    **dict.fromkeys(("PF-E1062", "PF-W1062"),
                    "Check how the type is spelled, or declare it with `type`."),
    "PF-E2033": (
        "For a single value leave the square brackets out. For an object ask for its fields."
    ),
    # The old hint said that PineForge requests nothing but the chart's own symbol.
    **{f"PF-{letter}{number}": (
        f"Leave ticker.{name}() out and ask for the symbol itself, as in "
        'request.security(syminfo.tickerid, "D", close); the values are then those of its '
        "ordinary bars."
    ) for number, name in {
        1028: "kagi", 1029: "linebreak", 1030: "modify", 1032: "pointfigure", 1033: "renko",
    }.items() for letter in "EW"},
}

# The kinds of collection a history message can name; a map has a history too.
BEFORE_MAP_HISTORY = ["array", "matrix"]
HISTORY_KINDS = ["array", "map", "matrix"]

# The warnings and notes of a call that only draws or alerts. The older catalogs didn't say it.
VISUAL_ONLY = {"PF-W1502", "PF-W1506", "PF-W1507", "PF-W1508", "PF-W1509", "PF-W1553"}

# The cases in which another symbol's feed is read
# (docs/reference/support-contracts.md, "Requests of other symbols").
FEED_CASES = {code: [
    "it is request.security",
    "its expression can run on bars chosen during the run",
    "its expression holds no request but request.security and request.security_lower_tf",
    "its gaps and lookahead are barmerge constants",
    "its request.footprint is outside another request's expression",
    "its request.footprint states ticks_per_row and va_percent as literal whole numbers",
] for code in ("PF-W1531", "PF-W1539")}


def _assert_catalog_delta(catalog):
    catalog = copy.deepcopy(catalog)
    said = {code: entry.pop("visual_only") for code, entry in catalog.items() if "visual_only" in entry}
    assert set(said) == {code for code in catalog if code.startswith("PF-W")}
    assert {code for code, only_draws in said.items() if only_draws} == VISUAL_ONLY
    assert set(catalog) == set(BEFORE) | CATALOG_ADDITIONS
    for code, expected in CATALOG_ENTRY_ADDITIONS.items():
        assert catalog[code] == expected, code
    assert set(DELTA["catalog_additions"]) == {"PF-E5088", "PF-E5089", "PF-E5090"}
    expected_additions = dict(DELTA["catalog_additions"])
    # Expectation corrected for #560: PF-E5088's explanation names PF-E5100.
    expected_additions["PF-E5088"] = {
        **expected_additions["PF-E5088"],
        "explanation": (
            "TradingView refuses a consumed if or switch with a value arm and a "
            "terminal void arm (CE10235). Only present arms count. PF-E5100 covers "
            "variable declarations whose present arms all return nothing (CE10098)."
        ),
    }
    assert {code: catalog[code] for code in expected_additions} == expected_additions
    changed = set()
    for code, old in BEFORE.items():
        entry = dict(catalog[code])
        template = entry.pop("user_message")
        assert isinstance(template, str) and template.strip() == template
        assert template.endswith(".") and "\n" not in template
        assert len(template) <= 180
        parts = parse_template(template)
        names = {p[0] for p in parts if isinstance(p, tuple)}
        assert names <= set(old["args"]), code
        assert any(isinstance(p, str) and p.strip(" .") for p in parts), code
        if entry["severity"] != old["severity"]:
            changed.add(code)
            expected = DELTA["severity_changes"][code]
            assert (old["severity"], entry["severity"]) == (expected["before"], expected["after"])
            assert template == expected["user_message"]
            entry["severity"] = old["severity"]
        if code in LOOKAHEAD_MIGRATION:
            migration = LOOKAHEAD_MIGRATION[code]
            assert template == migration["user_message"], code
            for field in ("hint", "explanation"):
                before, after = migration[field]
                assert old[field] == before, (code, field)
                assert entry[field] == after, (code, field)
                entry[field] = before
        for field, expected in TEXT_DELTAS.get(code, {}).items():
            assert entry[field] == expected, (code, field)
            entry[field] = old[field]
        if code in HINT_CORRECTIONS:
            assert entry["hint"] == HINT_CORRECTIONS[code], code
            entry["hint"] = old["hint"]
        for name, argument in old["args"].items():
            if argument.get("values") == BEFORE_MAP_HISTORY:
                assert entry["args"][name]["values"] == HISTORY_KINDS, (code, name)
                entry["args"] = {**entry["args"], name: argument}
        if code in FEED_CASES:
            assert entry["args"]["blocker"] == {"kind": "vocab", "values": FEED_CASES[code]}, code
            entry["args"] = {**entry["args"], "blocker": old["args"]["blocker"]}
        assert entry == old, code
    assert changed == NOTE_CODES


def test_exact_catalog_delta_and_legacy_pin():
    catalog = diagnostics_catalog()["codes"]
    _assert_catalog_delta(catalog)
    legacy = json.loads((FIXTURES / "diagnostic_codes_pin.legacy.json").read_text())["codes"]
    current = json.loads((FIXTURES.parent / "diagnostic_codes_pin.json").read_text())["codes"]
    assert set(legacy) == set(BEFORE)
    assert set(current) == set(catalog)
    assert set(current) - set(legacy) == CATALOG_ADDITIONS
    assert current["PF-E2093"] == "b2d5cd10ea46245c7a9e31ff15db9db7d8538221d5443c9cc15ba0013a19e93f"
    assert set(LOOKAHEAD_MIGRATION) == {"PF-E1085", "PF-W1085"}
    # expectation corrected: 87 -> 81, because PF-W1028 to PF-W1033 have explanations of their own.
    assert len(ARM_DELTAS) == 81
    assert {code: set(fields) for code, fields in TEXT_DELTAS.items()} == {
        **dict.fromkeys(ARM_DELTAS, {"explanation"}),
        **{f"PF-W{number}": {"explanation"} for number in range(1028, 1034)},
        "PF-E1002": {"message", "explanation"},
        "PF-E1059": {"message", "explanation"},
        "PF-E1062": {"message", "explanation"},
        "PF-E1088": {"explanation"},
        "PF-E2024": {"explanation"},
        "PF-E2025": {"explanation"},
        "PF-E2026": {"explanation"},
        "PF-E2027": {"explanation"},
        "PF-E2030": {"explanation"},
        "PF-E2033": {"message", "explanation"},
        "PF-E2037": {"message", "explanation"},
        "PF-E3004": {"explanation"},
        "PF-E3006": {"explanation"},
        "PF-E3007": {"explanation"},
        "PF-E3008": {"explanation"},
        "PF-E3009": {"explanation"},
        "PF-E3016": {"message", "hint", "explanation"},
        "PF-E3019": {"message", "hint", "explanation"},
        "PF-E3026": {"hint", "explanation"},
        **{f"PF-E{number}": {"explanation"} for number in range(3030, 3040)},
        "PF-E3054": {"explanation"},
        "PF-E6062": {"message", "explanation"},
        "PF-E6067": {"message"},
        "PF-E6068": {"message"},
        "PF-E6069": {"message"},
        "PF-E6072": {"message"},
        "PF-E6073": {"message"},
        "PF-E6074": {"message"},
        "PF-W1002": {"message", "explanation"},
        "PF-W1059": {"message", "explanation"},
        "PF-W1062": {"message", "explanation"},
        **dict.fromkeys(ID_ALONE, {"hint"}),
        "PF-W1500": {"message", "hint", "explanation"},
        "PF-W1505": {"message", "hint", "explanation"},
        "PF-W1520": {"message", "explanation"},
        "PF-W1521": {"message", "explanation"},
        "PF-W1522": {"message", "explanation"},
        "PF-W1523": {"message", "hint", "explanation", "args"},
        "PF-W2001": {"message", "explanation"},
        "PF-W3001": {"explanation"},
        **dict.fromkeys(("PF-W3006", "PF-W3009", "PF-W3010", "PF-W3012", "PF-W3013"),
                        {"explanation"}),
        # No line of the program says these any more.
        **dict.fromkeys(("PF-W3004", "PF-W3005", "PF-W3007", "PF-W3008", "PF-W3011"),
                        {"explanation"}),
        "PF-W5010": {"message", "explanation"},
        "PF-W5012": {"explanation"},
    }
    # The meaning pin includes the message and hint, not the explanation.
    pinned_text = {code for code, fields in TEXT_DELTAS.items()
                   if "message" in fields or "hint" in fields}
    assert {code for code in legacy if legacy[code] != current[code]} == (
        NOTE_CODES | set(LOOKAHEAD_MIGRATION) | pinned_text | set(HINT_CORRECTIONS))
    # Historical pins describe the snapshot, including PF-W1505's old text.
    for code, entry in BEFORE.items():
        meaning = json.dumps([entry["severity"], entry["message"], entry.get("hint"),
                              sorted(entry["args"])], ensure_ascii=False)
        assert hashlib.sha256(meaning.encode()).hexdigest() == legacy[code]


def test_catalog_legacy_bytes_only_have_the_declared_delta():
    path = Path(__file__).resolve().parents[1] / "pineforge_codegen" / "diagnostics_catalog.json"
    catalog = diagnostics_catalog()["codes"]
    _assert_catalog_delta(catalog)
    restored = []
    for line in path.read_text().splitlines(keepends=True):
        match = re.match(r'  "(PF-[EW][0-9]{4})": ', line)
        if match:
            code = match[1]
            if code in CATALOG_ADDITIONS:
                continue
            field = ', "user_message": ' + json.dumps(catalog[code]["user_message"], ensure_ascii=False)
            assert line.count(field) == 1
            line = line.replace(field, "")
            if code.startswith("PF-W"):
                field = ', "visual_only": ' + json.dumps(code in VISUAL_ONLY)
                assert line.count(field) == 1, code
                line = line.replace(field, "")
            if code in NOTE_CODES:
                line = line.replace('"severity": "note"', '"severity": "warning"', 1)
            if code in LOOKAHEAD_MIGRATION:
                for name in ("hint", "explanation"):
                    before, after = LOOKAHEAD_MIGRATION[code][name]
                    old_field = json.dumps(name) + ": " + json.dumps(before, ensure_ascii=False)
                    new_field = json.dumps(name) + ": " + json.dumps(after, ensure_ascii=False)
                    assert line.count(new_field) == 1, (code, name)
                    line = line.replace(new_field, old_field, 1)
            for name, after in TEXT_DELTAS.get(code, {}).items():
                field = f'"{name}": ' + json.dumps(after, ensure_ascii=False)
                old_field = f'"{name}": ' + json.dumps(BEFORE[code][name], ensure_ascii=False)
                assert line.count(field) == 1, (code, name)
                line = line.replace(field, old_field, 1)
            if code in HINT_CORRECTIONS:
                field = '"hint": ' + json.dumps(HINT_CORRECTIONS[code], ensure_ascii=False)
                old_field = '"hint": ' + json.dumps(BEFORE[code]["hint"], ensure_ascii=False)
                assert line.count(field) == 1, code
                line = line.replace(field, old_field, 1)
            line = line.replace(json.dumps(HISTORY_KINDS), json.dumps(BEFORE_MAP_HISTORY))
            if code in FEED_CASES:
                field = json.dumps(FEED_CASES[code])
                assert line.count(field) == 1, code
                line = line.replace(field, json.dumps(BEFORE[code]["args"]["blocker"]["values"]), 1)
        restored.append(line)
    assert "".join(restored).encode() == (FIXTURES / "catalog.before.json").read_bytes()


@pytest.mark.parametrize("mutation", ["message", "hint", "explanation", "args", "severity", "user_message",
                                      "visual_only"])
def test_catalog_delta_rejects_malformed_candidate(mutation):
    bad = copy.deepcopy(diagnostics_catalog()["codes"])
    # A genuine warning outside the migration is the positive control's subject.
    entry = bad["PF-W1503"]
    entry[mutation] = ({"invented": {"kind": "text"}} if mutation == "args"
                       else "note" if mutation == "severity"
                       else "An invented {argument}." if mutation == "user_message"
                       else "changed")
    with pytest.raises((AssertionError, KeyError)):
        _assert_catalog_delta(bad)


def test_catalog_delta_rejects_unknown_code():
    catalog = copy.deepcopy(diagnostics_catalog()["codes"])
    _assert_catalog_delta(catalog)
    for code, template in (
        ("PF-E9999", "PF-E2093"),
        ("PF-W9999", "PF-W1503"),
    ):
        assert code not in catalog
        candidate = copy.deepcopy(catalog)
        candidate[code] = copy.deepcopy(catalog[template])
        with pytest.raises(AssertionError):
            _assert_catalog_delta(candidate)


@pytest.mark.parametrize("code", ["PF-E1085", "PF-W1085"])
@pytest.mark.parametrize("field", [
    "message", "hint", "explanation", "args", "severity", "area", "user_message",
])
def test_lookahead_migration_rejects_undeclared_changes(code, field):
    bad = copy.deepcopy(diagnostics_catalog()["codes"])
    bad[code][field] = ({"invented": {"kind": "text"}} if field == "args"
                        else "note" if field == "severity" else "changed")
    with pytest.raises((AssertionError, KeyError)):
        _assert_catalog_delta(bad)


@pytest.mark.parametrize("code", ("PF-E5089", "PF-E5090"))
@pytest.mark.parametrize("mutation", [
    "message", "hint", "explanation", "args", "severity", "user_message",
])
def test_math_catalog_delta_rejects_malformed_candidate(code, mutation):
    bad = copy.deepcopy(diagnostics_catalog()["codes"])
    bad[code][mutation] = ({"invented": {"kind": "text"}} if mutation == "args" else "changed")
    with pytest.raises(AssertionError):
        _assert_catalog_delta(bad)


@pytest.mark.parametrize("field", ["message", "hint", "explanation"])
def test_catalog_delta_rejects_undeclared_ema_text(field):
    bad = copy.deepcopy(diagnostics_catalog()["codes"])
    _assert_catalog_delta(bad)
    bad["PF-W1505"][field] = "An undeclared EMA text change."
    with pytest.raises(AssertionError):
        _assert_catalog_delta(bad)


@pytest.mark.parametrize("code", sorted(NOTE_CODES))
def test_stable_note_identity_uses_declared_severity(code):
    entry = diagnostics_catalog()["codes"][code]
    args = {name: (7 if spec["kind"] == "number" else
                   spec["values"][0] if spec["kind"] == "vocab" else
                   "台灣 <>& '\" {not_an_argument}") for name, spec in entry["args"].items()}
    message, hint = render_diagnostic(code, args)
    # These legacy templates differ only in the argument's name; the existing
    # text classifier chooses the lower stable code at the specificity tie.
    expected_code = "PF-W1508" if code == "PF-W1509" else code
    expected_args = {"name": args["full"]} if code == "PF-W1509" else args
    assert classify("note", message, hint) == (expected_code, expected_args)
    assert classify("warning", message, hint)[0] != code
    assert classify("error", message, hint)[0] != code
    d = Diagnostic(Level.NOTE, Phase.ANALYZER, SourceLocation("例.pine", 3, 2, 8), message, hint)
    assert d.code == expected_code and d.args == expected_args
    assert d.user_message == diagnostics_catalog()["codes"][expected_code]["user_message"]
    assert render(d.user_message, expected_args)


def test_uncatalogued_note_retains_existing_nonfatal_identity():
    message, hint = "未知 '\" <x> {v}\nmessage", "hint 🐍"
    diagnostic = Diagnostic(Level.NOTE, Phase.ANALYZER, SourceLocation("x", 1, 1, 2), message, hint)
    assert diagnostic.code == "PF-W0000"
    assert diagnostic.level.value == "note"
    assert diagnostic.args == {"message": message, "hint": hint}
    entry = diagnostics_catalog()["codes"]["PF-W0000"]
    assert entry["severity"] == BEFORE["PF-W0000"]["severity"] == "warning"
    assert diagnostic.user_message == entry["user_message"]
    assert diagnostic.user_message != "{message}"
    namespace = {}
    path = Path(__file__).resolve().parents[1] / "gate" / "glue.py"
    exec(compile(path.read_text(), str(path), "exec"), namespace)
    wire = json.loads(json.dumps(namespace["_diagnostic_entries"]([diagnostic])))[0]
    assert wire["severity"] == "note" and wire["code"] == "PF-W0000"
    assert wire["message"] == message + " — " + hint
    assert wire["user_message"] == diagnostic.user_message


def test_receiver_compatibility_vectors():
    """Executable contract examples, not an app implementation or app E2E."""
    cases = json.loads((FIXTURES / "receiver.json").read_text())["cases"]
    for case in cases:
        severity = case["severity"] if case["severity"] in {"error", "warning", "note"} else "warning"
        assert severity == case["expected_severity"]
        assert render(case["user_message"], case["args"]) == case["expected_text"]


def _glue():
    namespace = {}
    path = Path(__file__).resolve().parents[1] / "gate" / "glue.py"
    exec(compile(path.read_text(), str(path), "exec"), namespace)
    return namespace["transpile_json"]


def test_note_enum_and_catalog_short_sentences():
    assert "NOTE" in Level.__members__, "missing NOTE severity"
    assert Level.NOTE.value == "note"
    catalog = diagnostics_catalog()["codes"]
    assert catalog
    for code, entry in catalog.items():
        assert entry.get("user_message"), f"missing user_message: {code}"


@pytest.mark.parametrize("case", MATH_CASES, ids=lambda case: case["name"])
def test_math_keyword_interfaces_keep_exact_diagnostics(case):
    assert {row["diagnostic"]["code"] for row in MATH_CASES} == {"PF-E5089", "PF-E5090"}
    source = (FIXTURES / case["fixture"]).read_text()
    assert source == case["source"]
    expected = case["diagnostic"]
    with pytest.raises(CompileError) as caught:
        transpile_full(source, filename=case["fixture"])
    diagnostic, = caught.value.diagnostics
    assert {
        "severity": diagnostic.level.value, "phase": diagnostic.phase.value,
        "location": asdict(diagnostic.location),
        "message": diagnostic.message, "hint": diagnostic.hint,
        "code": diagnostic.code, "args": diagnostic.args,
        "user_message": diagnostic.user_message,
    } == expected
    assert (diagnostic.message, diagnostic.hint) == render_diagnostic(
        expected["code"], expected["args"],
    )
    location = expected["location"]
    assert json.loads(_glue()(source)) == {
        "ok": False,
        "error": f"<input>:{location['line']}:{location['col']}: {expected['message']}",
        "diagnostics": [{
            "line": location["line"], "col": location["col"], "endCol": location["end_col"],
            "message": expected["message"] + " — " + expected["hint"],
            "severity": expected["severity"], "code": expected["code"],
            "args": expected["args"], "user_message": expected["user_message"],
        }],
    }


def _interface_case(case):
    """Retire PF-W1505 on the frozen side only, keeping every other row in order."""
    name = case["name"]
    rows = PRODUCT_BEFORE["interfaces"][name]["python"]
    wire = json.loads(PRODUCT_BEFORE["wire"][name])
    text = PRODUCT_BEFORE["text"].get(name)
    if "PF-W1505" not in case["controls"]:
        return case, rows, wire, text

    # Both snapshots start with the old EMA note. chart_ema already has a
    # second note for plot(x), so it still exercises the note severity.
    assert rows[0]["code"] == wire["diagnostics"][0]["code"] == "PF-W1505"
    rows = rows[1:]
    wire["diagnostics"] = wire["diagnostics"][1:]
    controls = dict(case["controls"])
    controls["PF-W1508"] = controls.pop("PF-W1505")
    case = {**case, "controls": controls}
    if name == "error_with_note":
        # Use the frozen visual_only call and its two rows at the same line
        # and column. The request.tape error stays on line 4 in every format.
        call = "t = table.new(position.top_right, 1, 1)"
        case["source"] = case["source"].replace("x = ta.ema(close, 20)", call)
        visual = PRODUCT_BEFORE["interfaces"]["visual_only"]
        rows = visual["python"] + rows
        wire["diagnostics"] = visual["envelope"]["diagnostics"] + wire["diagnostics"]
        # The opening parenthesis of table.new is at column 14 on line 3.
        message = rows[0]["message"]
        old = f'<input>:3:11: {BEFORE["PF-W1505"]["message"]}; '
        new = f"<input>:3:14: {message}; "
        wire["error"] = new + wire["error"].removeprefix(old)
        text = {
            "error": new + text["error"].removeprefix(old),
            "format": (f"warning[ANALYZER]: {message}\n  --> <input>:3:14\n"
                       f"    |\n 3 | {call}\n    |              ^\n\n"
                       + text["format"].split("\n\n", 1)[1]),
        }
    return case, rows, wire, text


def _without_risk_setup(cpp):
    """Remove the risk limits set before the first bar; the frozen text has none."""
    head, mark, rest = cpp.partition("    void prepare_script_run(")
    body, close, tail = rest.partition("\n    }")
    body = re.sub(r"^        set_pine_risk_\w+\([^\n]*\n", "", body, flags=re.M)
    return head + mark + body + close + tail


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_real_interfaces_keep_notes_and_short_sentences(case):
    case, expected_python, expected_wire, text = _interface_case(case)
    source = case["source"]
    failure = None
    try:
        diagnostics = transpile_full(source)["diagnostics"]
        ok = True
    except CompileError as exc:
        diagnostics, ok = exc.diagnostics, False
        failure = exc
    envelope = json.loads(_glue()(source))
    assert ok == envelope["ok"] == case["ok"]
    assert len(diagnostics) == len(envelope["diagnostics"])
    for code, control in case["controls"].items():
        selected = [d for d in diagnostics if d.code == code]
        assert selected, f"real product control did not emit {code}"
        assert all(d.level.value == control["after"] for d in selected)
    if not ok:
        assert any(d.level == Level.ERROR for d in diagnostics)
    for diagnostic, entry in zip(diagnostics, envelope["diagnostics"]):
        assert entry["code"] == diagnostic.code
        assert entry["severity"] == diagnostic.level.value
        assert entry["args"] == diagnostic.args
        assert entry["user_message"] == diagnostic.user_message
        assert entry["user_message"] == diagnostics_catalog()["codes"][diagnostic.code]["user_message"]
        assert entry["message"] == (diagnostic.message + " — " + diagnostic.hint
                                    if diagnostic.hint else diagnostic.message)
    normalized = copy.deepcopy(envelope)
    python_rows = []
    for d, row in zip(diagnostics, normalized["diagnostics"]):
        row.pop("user_message")
        level = "warning" if d.code in NOTE_CODES else d.level.value
        row["severity"] = level
        python_rows.append({"severity": level, "phase": d.phase.value,
                            "location": asdict(d.location) if d.location else None,
                            "message": d.message, "hint": d.hint, "code": d.code, "args": d.args})
    assert python_rows == expected_python
    if "cpp" in normalized and "cpp" in expected_wire:
        normalized["cpp"] = _without_risk_setup(
            without_trade_history_policy(legacy_tickerid_cpp(normalized["cpp"])))
        expected_wire["cpp"] = without_order_forms(
            without_trade_history_policy(expected_wire["cpp"]))
        # The frozen chart EMA fixture includes precalculation. Expect the
        # checked EMA type and guarded replay together on the frozen side.
        if "ta::EMA " in expected_wire["cpp"]:
            expected_wire["cpp"] = with_checked_ta(expected_wire["cpp"], precalc=True)
        if case["name"] == "display_request":
            # expectation corrected: na<double>() -> the same as a float, because a request
            # without data gives a number, whatever its place holds. Its value stays na.
            expected_wire["cpp"] = with_hunk(
                expected_wire["cpp"],
                ("        x = na<double>();\n", "        x = (double)(na<double>());\n"), 1)
    assert json.dumps(normalized) == json.dumps(expected_wire)
    if failure:
        assert str(failure) == text["error"]
        legacy_levels = [replace(d, level=Level.WARNING) if d.code in NOTE_CODES else d for d in diagnostics]
        assert CompileError(legacy_levels).format(source) == text["format"]
        if any(d.level == Level.NOTE for d in diagnostics):
            assert "note[ANALYZER]:" in failure.format(source)


# -- Warning twins: the sentence says what the warning does ---------------------------
#
# PF-W1nnn is PF-E1nnn's template as a warning, and the generator creates a twin
# as a copy of the error's entry. Authoring both with one sentence is the easy
# mistake -- the first authoring copied each error's sentence into its twin, and
# it said PineForge refused a call in a script that had just transpiled. Each
# twin needs a sentence of its own. A code is never removed, so a twin stays when
# nothing gives it any more, and then its sentence says so.

# The twins that still come: for an id of another type of chart, and for bar_index,
# last_bar_index and timenow.
GIVEN_TWINS = CHART_TYPE_IDS | {f"PF-W{number}" for number in range(1067, 1073)}

REFUSAL = re.compile(r"\b(?:refus|reject)\w*", re.IGNORECASE)
TRADINGVIEW_REFUSAL = re.compile(r"\bTradingView (?:refus|reject)\w*", re.IGNORECASE)


def _asserts_refusal(template):
    """Whether a sentence says something is refused. What TradingView refuses is a
    fact about TradingView (``a call TradingView rejects``) and may stay."""
    return bool(REFUSAL.search(TRADINGVIEW_REFUSAL.sub("", template)))


def _assert_twin_sentence(catalog, twin_code):
    error_code = "PF-E" + twin_code[4:]
    twin, error = catalog[twin_code], catalog[error_code]
    sentence = twin["user_message"]
    assert twin["severity"] == "warning", twin_code
    assert sentence != error["user_message"], f"{twin_code} copies the sentence of {error_code}"
    assert not _asserts_refusal(sentence), (twin_code, sentence)
    if twin_code in GIVEN_TWINS:
        assert re.search(r"\bwarns?\b", sentence), (twin_code, sentence)
    assert (NO_LONGER in sentence) == (twin_code not in GIVEN_TWINS), (twin_code, sentence)
    for text in (sentence, twin["explanation"]):
        # An arm of a switch is judged like any other line.
        assert "only warns" not in text and "warns instead" not in text, (twin_code, text)


def test_every_switch_arm_twin_is_covered():
    catalog = diagnostics_catalog()["codes"]
    assert len(TWINS) >= 97 and len(set(TWINS)) == len(TWINS)
    assert all(code in catalog for code in TWINS)
    assert GIVEN_TWINS <= set(TWINS)


@pytest.mark.parametrize("twin_code", TWINS)
def test_switch_arm_twin_sentence_is_its_own_and_is_not_a_refusal(twin_code):
    _assert_twin_sentence(diagnostics_catalog()["codes"], twin_code)


def test_no_nonfatal_sentence_claims_a_refusal():
    """A warning or a note means the script transpiled."""
    for code, entry in diagnostics_catalog()["codes"].items():
        if entry["severity"] != "error":
            assert not _asserts_refusal(entry["user_message"]), (code, entry["user_message"])


@pytest.mark.parametrize("sentence, refuses", [
    ("PineForge cannot load external seed data feeds, so request.seed is refused.", True),
    ("PineForge has no implementation of this ta.* function, so the call is refused instead "
     "of compiling to a silent stub.", True),
    ("A call whose arguments match none of TradingView''s signatures is refused, "
     "as TradingView refuses it.", True),
    ("The timeframe string of request.security is not a valid Pine timeframe, "
     "so PineForge rejects it.", True),
    ("TradingView rejects a method call written straight after a history index, x[k].method().", False),
    ("The missing str.repeat count produces an empty string for a call TradingView rejects.", False),
    ("PineForge cannot load external seed data feeds, so request.seed cannot return any. "
     "In a switch arm PineForge only warns and keeps the arm''s lowering.", False),
])
def test_refusal_wording_detector(sentence, refuses):
    assert _asserts_refusal(sentence) is refuses


@pytest.mark.parametrize("twin_code", ["PF-W1003", "PF-W1013", "PF-W1027", "PF-W1090", "PF-W1096"])
def test_twin_check_rejects_the_sentence_copied_from_the_error(twin_code):
    catalog = diagnostics_catalog()["codes"]
    catalog[twin_code]["user_message"] = catalog["PF-E" + twin_code[4:]]["user_message"]
    with pytest.raises(AssertionError):
        _assert_twin_sentence(catalog, twin_code)


@pytest.mark.parametrize("twin_code, sentence", [
    # refusal wording ahead of the right ending
    ("PF-W1027", f"request.seed is refused. {NO_LONGER}"),
    # a warning that no longer comes, and doesn't say so
    ("PF-W1027", "PineForge cannot load external seed data feeds, so request.seed cannot return any."),
    # what was so up to 1.16.0
    ("PF-W1003", f"In a switch arm PineForge only warns and keeps the arm''s lowering. {NO_LONGER}"),
    # one that still comes, and says that it doesn't
    ("PF-W1067", f"PineForge warns that bar_index differs. {NO_LONGER}"),
])
def test_twin_check_rejects_other_false_sentences(twin_code, sentence):
    catalog = diagnostics_catalog()["codes"]
    catalog[twin_code]["user_message"] = sentence
    with pytest.raises(AssertionError):
        _assert_twin_sentence(catalog, twin_code)


HEAD = '//@version=6\nstrategy("T", overlay = true)\n'
TAIL = 'if x > 0\n    strategy.entry("L", strategy.long)\n'
# A call without data in an arm that a run may never take.
ARM_RENKO = (HEAD + 'k = bar_index % 2\nid = switch k\n'
             '    0 => ticker.renko(syminfo.tickerid, "ATR", 10)\n'
             '    => "chart"\nx = str.length(id)\n' + TAIL)
# TradingView accepts the alignment as a string, even outside the label.
ARM_TEXT_CONSTANT = (HEAD + 'm = close > open ? "L" : "R"\nta_ = switch m\n'
                     '    "L" => text.align_left\n    "R" => text.align_right\n'
                     'if barstate.islast\n    label.new(bar_index, close, "x", textalign = ta_)\n'
                     'x = 1\n' + TAIL)
REFUSED_CALLS = {
    "in a switch arm": (HEAD + 'x = switch bar_index % 2\n    0 => fixnan(close, 2)\n'
                        '    => 1.0\n' + TAIL),
    "outside": HEAD + 'x = fixnan(close, 2)\n' + TAIL,
}


def test_alignment_in_a_switch_arm_needs_no_warning():
    envelope = json.loads(_glue()(ARM_TEXT_CONSTANT))
    assert envelope["ok"] is True
    assert not any(e["code"] == "PF-W1078" for e in envelope["diagnostics"])


def test_a_call_without_data_in_an_arm_warns_with_a_sentence_that_says_so():
    code = "PF-W1033"
    out = transpile_full(ARM_RENKO)  # a refusal would raise CompileError
    assert out["cpp"]
    found = [d for d in out["diagnostics"] if d.code == code]
    assert found and any("ticker.renko" in d.message for d in found), \
        [(d.code, d.message) for d in out["diagnostics"]]
    sentence = diagnostics_catalog()["codes"][code]["user_message"]
    assert "switch arm" in sentence and re.search(r"\bwarns?\b", sentence)
    assert not _asserts_refusal(sentence)
    for d in found:
        assert d.level == Level.WARNING
        assert d.user_message == sentence
    envelope = json.loads(_glue()(ARM_RENKO))
    assert envelope["ok"] is True
    wire = [e for e in envelope["diagnostics"] if e["code"] == code]
    assert len(wire) == len(found)
    assert all(e["severity"] == "warning" and e["user_message"] == sentence for e in wire)
    # Nothing an accepted script carries says that something was refused.
    assert not [e["code"] for e in envelope["diagnostics"] if _asserts_refusal(e["user_message"])]


@pytest.mark.parametrize("place", sorted(REFUSED_CALLS))
def test_a_refused_call_has_the_error_sentence_wherever_it_stands(place):
    source = REFUSED_CALLS[place]
    catalog = diagnostics_catalog()["codes"]
    with pytest.raises(CompileError) as refused:
        transpile_full(source)
    errors = [d for d in refused.value.diagnostics if d.code == "PF-E1088"]
    assert errors, [(d.code, d.message) for d in refused.value.diagnostics]
    assert all(d.level == Level.ERROR for d in errors)
    assert errors[0].user_message == catalog["PF-E1088"]["user_message"]
    assert errors[0].user_message != catalog["PF-W1088"]["user_message"]
    envelope = json.loads(_glue()(source))
    assert envelope["ok"] is False
    assert any(e["code"] == "PF-E1088" and e["severity"] == "error" for e in envelope["diagnostics"])


# expectation corrected: an array of an earlier bar in a request is refused with PF-E6062
# -> taken, because the request keeps it on its own bars. So is a matrix now, except in a
# request without lines of its own (pineforge_codegen/codegen/requested_run.py).
MATRIX_HISTORY_IN_REQUEST = (
    '//@version=6\nstrategy("shape", overlay = true, max_lines_count = 500)\n'
    "m = matrix.new<float>(1, 1, close)\n"
    'r = request.security(syminfo.tickerid, "60", matrix.get(m[1], 0, 0))\n'
    "if r > 0\n"
    '    strategy.entry("L", strategy.long)\n')


def test_array_history_in_a_request_is_described_as_array_history_not_references():
    """A request without lines of its own keeps no matrix of an earlier bar: PF-E6062.
    PF-E3043 describes user-defined types and drawings instead.
    """
    catalog = diagnostics_catalog()["codes"]
    with no_own_lines(), pytest.raises(CompileError) as refused:
        transpile_full(MATRIX_HISTORY_IN_REQUEST)
    found = [d for d in refused.value.diagnostics if d.code == "PF-E6062"]
    assert found, [(d.code, d.message) for d in refused.value.diagnostics]
    assert all("inside a request.security expression" in d.message for d in found)
    sentence = catalog["PF-E6062"]["user_message"]
    assert all(d.level == Level.ERROR and d.user_message == sentence for d in found)
    assert "array" in sentence and "matrix" in sentence and "request.security" in sentence
    for text in (sentence, catalog["PF-E6062"]["explanation"], found[0].message):
        assert "user-defined" not in text and "drawing" not in text
        assert "of its own" in text  # The way out, which works: this one has such lines.
    assert transpile_full(MATRIX_HISTORY_IN_REQUEST)["cpp"]
    assert sentence != catalog["PF-E3043"]["user_message"]
    with no_own_lines():
        envelope = json.loads(_glue()(MATRIX_HISTORY_IN_REQUEST))
    assert envelope["ok"] is False
    assert {e["user_message"] for e in envelope["diagnostics"] if e["code"] == "PF-E6062"} == {sentence}


# -- A call PineForge skips: the sentence names the call and says it does nothing -----
#
# PF-W1508 (a bare call) and PF-W1509 (the same template, spelled for a namespaced one)
# first said "{name} is not drawn in backtests.". The support checker emits the note for
# alert() and alertcondition() as well as plot() and table.new(), and an alert draws
# nothing on a chart, so the sentence described a drawing that never existed.
# "{name}() does nothing in a backtest." holds for every call the note covers. `name` is
# the call's bare or dotted name and never carries parentheses (the checker spells
# "{name}(...)" itself, SupportChecker._visit_FuncCall), so the template's "()" is the
# only pair a rendered sentence has.

NO_EFFECT_TEMPLATES = {"PF-W1508": "{name}() does nothing in a backtest.",
                       "PF-W1509": "{full}() does nothing in a backtest."}
# (script, the name its note carries): the two calls the old sentence was wrong for, and
# plot and table.new, which the note always covered.
NO_EFFECT_CASES = [
    pytest.param(HEAD + 'alert("go", alert.freq_once_per_bar)\n', "alert", id="alert"),
    pytest.param(HEAD + 'alertcondition(close > open, "up", "close is above open")\n',
                 "alertcondition", id="alertcondition"),
    pytest.param(HEAD + "plot(close)\n", "plot", id="plot"),
    pytest.param(HEAD + "t = table.new(position.top_right, 1, 1)\n", "table.new", id="table_new"),
]


@pytest.mark.parametrize("source, name", NO_EFFECT_CASES)
def test_a_skipped_call_note_names_the_call_and_says_it_does_nothing(source, name):
    template = NO_EFFECT_TEMPLATES["PF-W1508"]
    sentence = f"{name}() does nothing in a backtest."
    out = transpile_full(source)
    notes = [d for d in out["diagnostics"] if d.code == "PF-W1508"]
    assert len(notes) == 1, [(d.code, d.message) for d in out["diagnostics"]]
    note = notes[0]
    # Identity, level, arguments and the English text are what they were.
    assert note.level == Level.NOTE
    assert note.args == {"name": name}
    assert note.message == f"{name}(...) has no effect in PineForge backtests (visual only)."
    assert note.hint is None
    # user_message is the raw catalog template; a receiver renders it with args as text.
    assert note.user_message == template
    assert render(note.user_message, note.args) == sentence
    envelope = json.loads(_glue()(source))
    assert envelope["ok"] is True
    wire = [e for e in envelope["diagnostics"] if e["code"] == "PF-W1508"]
    assert len(wire) == 1
    assert wire[0]["severity"] == "note"
    assert wire[0]["args"] == {"name": name}
    assert wire[0]["message"] == note.message
    assert wire[0]["user_message"] == template
    assert render(wire[0]["user_message"], wire[0]["args"]) == sentence


def test_the_alias_template_is_the_same_sentence_over_its_own_argument():
    """PF-W1509 is never classified (the text classifier picks PF-W1508 where the two
    templates tie), but it is a catalog entry a receiver can be handed."""
    catalog = diagnostics_catalog()["codes"]
    for code, argument in (("PF-W1508", "name"), ("PF-W1509", "full")):
        entry = catalog[code]
        assert entry["severity"] == "note" and list(entry["args"]) == [argument], code
        assert entry["user_message"] == NO_EFFECT_TEMPLATES[code], code
        assert "drawn" not in entry["user_message"], code
        assert render(entry["user_message"], {argument: "table.new"}) == \
            "table.new() does nothing in a backtest."
    assert (catalog["PF-W1509"]["user_message"].replace("{full}", "{name}")
            == catalog["PF-W1508"]["user_message"])
