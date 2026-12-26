"""What our probe scripts say on made prices, worked out from the rule that each one probes.

Every script here has also run on TradingView. Where its list of trades is at hand, another test
holds our run to it. This one needs no recording: the script runs on a made chart
(``tests/_made_chart.py``), and each close must carry the text that follows from the script and
from its rule. Below the rule stands beside each script, and the text is a function of the bar's
number. Most scripts enter on every even bar and close on every odd one.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from tests._e2e import Build, execute_all, ok
from tests._made_chart import (
    BAR_MS, BARS, LOT, START_MS, bar_of, close, closing_texts, engine_or_skip, made_trades, open_,
    write_chart,
)
from tests._pine_libraries import Layout


FIXTURES = Path(__file__).parent / "fixtures"
HOUR = 4  # in bars
DAY = 24 * HOUR
DAY_MS = DAY * BAR_MS


def _fields(*values: object) -> str:
    """The scripts join what they read with a ``|``; a missing number is spelled ``na``."""
    return "|".join("na" if value is None else str(value) for value in values)


def _digits(*answers: bool) -> str:
    return "".join("1" if answer else "0" for answer in answers)


def _hour(bar: int) -> int:
    """The hour of the day in which the bar opens."""
    return bar // HOUR % 24


def _requested(bar: int, length: int) -> int | None:
    """The number of the requested bar that a request without lookahead reads: the last one of
    ``length`` chart bars that has closed with this bar. Before the first one there is none."""
    number = (bar + 1) // length - 1
    return None if number < 0 else number


def _rises(bar: int) -> bool:
    """Made bars open where the last one closed, so a bar that rises also closes above it."""
    return close(bar) > open_(bar)


# ---------------------------------------------------------------------------
# The history of arrays and matrices
# ---------------------------------------------------------------------------

def _array_history(bar: int) -> str:
    """The history of an array is a copy of it, taken at the end of the bar that it names."""
    if bar < 2:
        return "-1|-1|-1|-1|-1|-1|-1|true"  # the script reads from its third bar on
    return _fields(
        1,       # an array that has just got an element was one shorter
        -1,      # and ended with what the last bar put in behind its read
        1,       # an array made anew on every bar held the number before this one
        1,       # and one element
        2,       # a variable that is set twice keeps the second array of its bar
        bar,     # for...in goes over the array of this bar, whatever offset it names
        1,       # a variable that is set to its own history holds the last bar's array
        "true",  # the first bar had no array before it
    )


def _matrix_history(bar: int) -> str:
    if bar < 2:
        return "-1|-1|-1|-1|x|true"
    return _fields(
        -1,       # the cell of the last bar held its number, one less than now
        1, 2,     # the matrices of one and of two bars ago
        21,       # two rows and one column
        bar - 1,  # the last bar's number, kept as a text
        "true",   # no matrix before the first bar
    )


def _loops_over_history(bar: int) -> str:
    if bar < 3:
        return "-1|-1|-1|-1|-1|-1"
    return _fields(
        bar,      # over b[1]: the one element of this bar's array
        bar - 1,  # over a variable that holds b[1]: the last bar's array
        bar,      # over b[2]
        bar,      # over b[1] with the index, which is 0
        bar + 1,  # over the history of an array that gets an element on every bar
        bar - 1,  # over a copy of b[1]
    )


def _more_array_history(bar: int) -> str:
    if bar < 3:
        return "-1|-1|-1|-1|-1|-1|-1"
    last = bar - 1
    return _fields(
        2,                   # an array that got a second element behind its first line
        2,                   # the array of an if block, which got one behind the read
        bar % 3,             # an offset that changes, 0 for this bar's array
        last * 100 + 2,      # a variable that holds the history: its number and its size
        (bar - 2) * 10 + 2,  # a function that is given the history of two bars ago
        # An array that is made anew on every fourth bar and gets an element on each:
        # its size, and the number of the bar that made it.
        (last % 4 + 2) * 100 + (last - last % 4) % 100,
        0,                   # an array of objects holds the objects, as they are now
    )


def _array_history_in_functions(bar: int) -> str:
    """In a function it is the array of the last call, in a block that of its last run."""
    last = bar - 1
    return _fields(last, 1, 3 * last, 2 * last, 5 * last, 7 * (bar - 2) if bar > 1 else -1)


def _receiver_history(bar: int) -> str:
    """A method reads what the last call was made on: one bar ago, and two bars ago where only
    every second bar calls it."""
    return _fields(bar - 1, 100 * (bar - 2) if bar > 1 else -1)


# ---------------------------------------------------------------------------
# The history of objects and drawings
# ---------------------------------------------------------------------------

def _line_identity(bar: int) -> str:
    """Lines and labels are compared by identity, and no line equals no line."""
    on_the_first_bar = _digits(
        True,   # a new line isn't the missing one before it
        False,  # nor equal to it
        True,   # no line and no line are equal
        True,   # no line isn't the new one
    )
    on_this_bar = _digits(
        True,   # a new line isn't the one of the bar before
        True,   # a ``var`` line is the one of the bar before
        True,   # the same for a new label
        True,   # and for a ``var`` label
        False,  # the ``var`` line isn't the new line
        True,   # a second name of the new line is that line
        True,   # no line equals no line
        True,   # and isn't a line
        True,   # a line equals itself, also where it is deleted
        True,   # the lines of two bars differ
    )
    return f"{on_the_first_bar}|{on_this_bar}"


def _object_history(bar: int) -> str:
    """The history of an object is the object itself, read as it is now."""
    last = bar - 1
    found = None if last % 3 else last  # this one is made on every third bar
    if bar < 2:
        return _fields(-1, -1, -1, -1, -1, found, "true")
    return _fields(
        0,       # a ``var`` object has the same total through its history
        1,       # the object of two bars ago keeps the 1 that the last bar added to it
        1,       # the last bar's object holds its number, one less than now
        2,       # a variable that is set twice keeps the second object of its bar
        0,       # the object inside the last bar's object holds ten times its number
        found,
        "true",  # the first bar had no object before it
    )


def _box_history(bar: int) -> str:
    if bar < 3:
        return "x|x|-1|-1|-1"
    last = bar - 1
    return _fields(
        "na" if bar % 4 == 1 else "live",              # every fourth bar deletes the last box
        "na" if bar % 4 == 3 and bar > 3 else "live",  # so a box of three bars ago may be gone
        0, 0,                                          # a line and a label of earlier bars
        last - last % 3,                               # the box that every third bar draws
    )


def _parameter_history(bar: int) -> int:
    """``x[2]`` of a parameter counts the bars of the chart. Only every third bar calls the
    function, so two bars ago the parameter was still that of the last call."""
    if bar % 3 != 1:
        return -2
    return bar - 3 if bar > 1 else -1


def _drawings_as_parameters(bar: int) -> str:
    last = bar - 1
    return _fields(
        last, last, 3 * last,  # a box as receiver, a box and a line as parameters
        last,                  # the last bar's box, handed on
        2 * bar,               # a ``var`` box is this bar's, also through its history
        5 * bar,               # a new box
        last,                  # a method called on the last bar's box
        3,                     # the lines of two bars lie three apart
    )


def _object_history_in_functions(bar: int) -> str:
    before = bar - 2 if bar > 1 else None  # the last run of what every second bar runs
    return _fields(bar - 1, -1 if before is None else 100 * before, 3 * (bar - 1), bar - 1,
                   -1 if before is None else 7 * before)


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------

TWO_HOURS_MS = 7_200_000
MODULUS = 2_147_483_647


def _generator(steps: int) -> int:
    """The state of the scripts' random numbers after so many steps from 42."""
    return 42 * pow(48271, steps, MODULUS) % MODULUS


def _whole_number_products(bar: int) -> str:
    """Every product keeps its 64 bits."""
    month = 30 * DAY_MS
    return _fields(month, month, bar, bar * TWO_HOURS_MS, 30, month, 3_000_000_000, month,
                   3_000_000_000, 6_000_000_000, 3_000_000_000)


def _missing_factors(bar: int) -> str:
    """A product with a missing factor is missing, and not a large negative number."""
    asked = _requested(bar, HOUR)
    own, theirs = (None if hour is None or hour % 3 == 0 else hour
                   for hour in (_hour(bar), None if asked is None else asked % 24))
    return _fields(4500, 63, own, "nonneg", own, theirs)


def _products_in_loops_and_functions(bar: int) -> str:
    asked = _requested(bar, HOUR)
    return _fields(15, 4, 30, 1.5, None if asked is None else asked % 24)


def _remainders_and_quotients(bar: int) -> str:
    state, count, asked = _generator(bar + 1), 401 + bar, _requested(bar, HOUR)
    return _fields(
        state, state,                              # one in a variable, one in an array
        count * TWO_HOURS_MS,
        count * TWO_HOURS_MS % 1_000_000_007,
        f"{count * 3 / 2:g}",                      # whole numbers divide with their fraction
        2_592_000,                                 # thirty days in seconds
        "NaN",                                     # a missing factor
        (bar + 7) * 48271 % MODULUS,
        (asked - 1) * DAY_MS,                      # the requested bar before the last one
        DAY_MS,                                    # and the step between two of them
        asked * DAY_MS % 1_000_000_007,
    )


def _products_in_loops(bar: int) -> str:
    """The same two sums over a loop's counter, on the requested hour and on the chart."""
    def sums(last: int) -> tuple[int, int]:
        return (sum(i * DAY_MS for i in range(last + 1)),
                sum(i * 1_000_000_007 % MODULUS for i in range(last + 1)))
    return _fields(*sums(_requested(bar, HOUR) % 40), *sums(bar % 40))


# ---------------------------------------------------------------------------
# Colors
# ---------------------------------------------------------------------------

def from_its_byte(transparency: float) -> int:
    """A color keeps its transparency in one byte, and ``color.t`` reads it back as a whole
    number. Both steps go to the nearest one."""
    byte = int(255 * (100 - transparency) / 100 + 0.5)
    return int(100 - 100 * byte / 255 + 0.5)


def _transparencies(bar: int) -> str:
    """``color.new`` cuts the fraction of a constant transparency. An input, a value that
    changes and each transparency of ``color.rgb`` go through the byte as they are."""
    through = from_its_byte(10.5)
    return _fields(10, 10, 10, 10, 10, 10, through, 20, 10, 10, 0, 99, 50, through, through, 10,
                   through)


def _color_arrays(bar: int) -> str:
    # Red, green, blue and transparency of each element, and behind them the four sizes added up.
    chosen = "10,11,12,80" if _rises(bar) else "13,14,15,0"
    return _fields("30,144,255,0", "16,32,48,40", "10,20,30,60", "16,32,48,20", chosen,
                   "1,2,3,40", 3 + 2 + 2 + 2)


def _color_keywords(bar: int) -> str:
    base, transparency = ("30,144,255", 20) if _rises(bar) else ("255,140,0", 80)
    return _fields("30,144,255,40", f"{base},60", "10,20,30,80", "200,100,50,20",
                   f"{base},{transparency}", "5,6,7,40", "51,102,153,60", "30,144,255,40",
                   "10,20,30,80")


# ---------------------------------------------------------------------------
# Times and requests
# ---------------------------------------------------------------------------

def _clock(minutes: int) -> str:
    """So many minutes behind the chart's first bar, as the scripts write a time."""
    return (dt.datetime(2025, 4, 1) + dt.timedelta(minutes=minutes)).strftime("%m%d-%H%M")


def _weekday(bar: int) -> int:
    """1 is Sunday. The chart begins on a Tuesday."""
    return (bar // DAY + 2) % 7 + 1


def _offsets_on_the_chart(bar: int) -> str:
    """An offset below zero is a bar to come. A bar's close is the next one's open."""
    opens = (0, 1, 1, 2, 5, -1)
    closes = (1, 0)
    return _fields(*(_clock(15 * (bar + ahead)) for ahead in opens),
                   *(_clock(15 * (bar + ahead + 1)) for ahead in closes), _weekday(bar + 1))


def _offsets_in_a_timeframe(bar: int) -> str:
    """The first offset counts chart bars, the second one bars of the timeframe."""
    now, hour, day = 15 * bar, 60, 1440

    def opened(minutes: int, length: int) -> int:
        return minutes - minutes % length

    return _fields(
        _clock(now),
        _clock(opened(now, hour)), _clock(opened(now + 15, hour)),
        _clock(opened(now, hour) + hour), _clock(opened(now, hour) - hour),
        _clock(opened(now, day)), _clock(opened(now + 15, day)),
        _clock(opened(now, day) + day), _clock(opened(now, day) - day),
        _clock(opened(now, day) + 2 * day),  # the close of the next day
        "0407-0000",                         # the next week begins on Monday the 7th
        "0501-0000",                         # the next month
        _clock(opened(now - 15, day) + day),
    )


def _requested_bar_numbers(bar: int) -> str:
    """A request counts its own bars, from 0 on."""
    hour, four_hours = _requested(bar, HOUR), _requested(bar, 4 * HOUR)
    if hour is None:
        return _fields(None, None, None, None, None, bar, bar)
    return _fields(hour, four_hours, hour + 1, 2 * hour, hour - 1 if hour else None, bar, bar)


def _requested_times(bar: int) -> str:
    """A time that a request gives keeps every bit, in a variable and in a parameter."""
    hour = _requested(bar, HOUR)
    if hour is None:
        return "0|0|na|-1"
    return _fields(
        START_MS + hour * HOUR * BAR_MS,           # the open of the last hour that has closed
        hour + 1,                                  # how often it has changed
        "ok" if hour > 1 else "na",                # whether there was an hour two before it
        15 * bar - 60 * (hour - 1) if hour else -1,  # the age of the one before it, in minutes
    )


# ---------------------------------------------------------------------------
# Blocks, arms and functions
# ---------------------------------------------------------------------------

def _arms_with_a_declaration(bar: int) -> str:
    """A declaration and the arm's value on one line: twice the hour and 1, and a 5."""
    hour = _hour(bar)
    return _fields(0 if hour % 2 else 2 * hour + 1, 1 if hour % 3 else 5)


def _arms_with_commas(bar: int) -> str:
    """Statements that a comma joins run from left to right, and an arm gives its last one."""
    seq = steps = pushed = first_count = second_count = 0
    for past in range(bar + 1):
        hour, quarter = _hour(past), past % HOUR
        if hour % 3 == 0:
            seq = (seq * 10 + 1) % 1000
        elif hour % 3 == 1:
            seq += 7
        if quarter == 0:
            pushed, first_count, second_count = pushed + 2, first_count + 1, second_count + 10
        elif quarter == 1:
            first_count += 2
        else:
            second_count += 1
        steps += 2 if hour % 2 else 1
    hour = _hour(bar)
    return _fields(
        2 * seq if hour % 3 == 0 else seq,
        "O" if hour % 2 else "E",
        "m15",
        pushed, 1,  # how many numbers the array holds, and the last one of them
        first_count, second_count,
        -1 if hour % 2 else second_count,
        -steps if hour % 2 else 100 * steps,
    )


def _arrays_as_arguments(bar: int) -> str:
    """What a function puts into the array that it is given is in the caller's array. A row of a
    matrix, a copy and an array made for the call are their own."""
    calls = bar + 1
    return _fields(
        calls, calls,                    # the sizes of a variable's array and of a field's
        4, 4,                            # a row of three numbers and one more
        3 * calls + 2,                   # the sum of a copy of the first one, whose numbers are 3
        1 + 2 + 3 + 2, 10 + 2,           # arrays made for the call
    )


def _overloads(bar: int) -> str:
    """The overload for a value that never changes adds 100, the other one 900."""
    return _fields(7 + 100, 3 + 100, 6 + 100, bar % 5 + 900, 15 + 900)


def _hour_text(bar: int) -> str:
    return ("Pall|true", "Ponce_per_bar|false", "Ponce_per_bar_close|false")[_hour(bar) % 3]


def _calls_behind_a_lazy_edge(bar: int) -> str:
    """A call whose history is read runs on every bar, also where nothing reads it. So one bar
    back it was the number of the last bar, not that of the last read, and it is never missing.
    Every third bar reads it, in a function and at the top level."""
    # In front, the first bar of each of two sessions: from midnight on, and from eight on.
    opens = _digits(bar % DAY == 0, bar % DAY == 8 * HOUR)
    return _fields(opens, "000-", "0-") if bar % 3 else _fields(opens, "1001", "01")


# The script -> the text of the close that bar number ``bar`` places.
TEXTS = {
    "array_history_tv/ahist_ref": _array_history,
    "array_history_tv/ahist_mtx": _matrix_history,
    "array_history_tv/ahist_loop": _loops_over_history,
    "array_history_tv/ahist_more": _more_array_history,
    "array_history_tv/ahist_fn": _array_history_in_functions,
    "array_history_tv/ahist_method": _receiver_history,
    # Two if blocks name an array x each, and each x has a history of its own: one element from
    # two bars ago, and four from three bars ago.
    "array_history_tv/ahist_sibling":
        lambda bar: _fields(1002 if bar > 1 else -1, 4003 if bar > 2 else -1),
    # The history of an object is the object that the variable held, read as it is now. A new
    # object of the bar before holds that bar's number in its array (the difference is 1), one
    # element, and ten times that number in its matrix. A ``var`` object's array and matrix are the
    # ones of this bar.
    "array_history_tv/ahist_field": lambda bar: "1|1|0|0|0|0",
    # A whole number in a float field is that number, given by a constructor or assigned later. A
    # missing one, here on every third bar, stays missing. The other fields hold what was put in,
    # in one of them the bar's number and 1.
    "array_history_tv/uctor_float": lambda bar: f"0|{'0' if bar % 3 else 'na'}|1|0|0",
    "array_history_tv/uassign_float": lambda bar: f"{'0' if bar % 3 else 'na'}|0",

    "udt_history_tv/udth_ref": _object_history,
    "udt_history_tv/udth_line_eq": _line_identity,
    # A box is read as it is now as well: what the last bar set through the history holds. Only
    # even bars delete one, so the box of two bars ago is there.
    "udt_history_tv/udth_box":
        lambda bar: "-1|-1|-1|x|true" if bar < 2 else "0|0|-1|live|true",
    "udt_history_tv/udth_box2": _box_history,
    "udt_history_tv/udth_clock":
        lambda bar: _fields(_parameter_history(bar), _parameter_history(bar)),
    "udt_history_tv/udth_clock_method": lambda bar: str(_parameter_history(bar)),
    "udt_history_tv/udth_drawparam": _drawings_as_parameters,
    # The history of a field, of a call and of a choice is what each of them gave on the last
    # bar, an even one: the first of the two objects.
    "udt_history_tv/udth_expr": lambda bar: _fields(bar - 1, 7 * (bar - 1), 2 * (bar - 1)),
    # The same in an arm that the last bar didn't take. Its choice gave the second object.
    "udt_history_tv/udth_lazy": lambda bar: _fields(bar - 1, 7 * (bar - 1), 3 * (bar - 1)),
    "udt_history_tv/udth_fn": _object_history_in_functions,
    # A ``var`` object of a function is one object for each call in the script, read as it is now.
    # The object in a field and the chosen one are those of the last bar.
    "udt_history_tv/udth_fn2":
        lambda bar: _fields(bar, 100 * bar, 10 * (bar - 1), 2 * (bar - 1)),
    "udt_history_tv/udth_method": _receiver_history,

    # A loop reads each element when it comes to it, and setting its slot afterwards doesn't change
    # what was read. Two are true, or three on a bar that rises; behind the loop all are turned.
    "silent2_tv/cgs2_array_loop_bool_copy": lambda bar: "3|0" if _rises(bar) else "2|1",
    "silent2_tv/cgs2_color_arrays": _color_arrays,
    "silent2_tv/cgs2_color_keywords": _color_keywords,
    # A local float that holds the time is missing before the first bar. Later it grows by a bar.
    "silent2_tv/cgs2_float_time_local": lambda bar: _fields(None, -1, BAR_MS, BAR_MS),
    "silent2_tv/cgs2_float_time_method": lambda bar: _fields(None, -1, BAR_MS, BAR_MS),
    "silent2_tv/cgs2_int64_products": _whole_number_products,
    "silent2_tv/cgs2_int64_followup": _missing_factors,
    "silent2_tv/cgs2_int64_followup2": _products_in_loops_and_functions,
    # A sign in front of -5, once doubled, of -2.5 and of -5 again.
    "silent2_tv/cgs2_negated_constants": lambda bar: _fields(10, -5, 2.5, 5),
    # An object holds the array itself, so what is put in through it is in the array. One that is
    # kept for later bars has the array as it was on its own bar. The script keeps three.
    "silent2_tv/cgs2_udt_array_fields":
        lambda bar: _fields(bar + 2, 1, bar + 1, bar + 1, 1, min(bar + 1, 3)),
    "silent_tv/cgs_int64_const":
        lambda bar: _fields(*[400 * TWO_HOURS_MS] * 3, *[300 * TWO_HOURS_MS] * 2, 3_000_000_000,
                            4_000_000_000, -300 * TWO_HOURS_MS, 400 * TWO_HOURS_MS),
    "cgint6_tv/cgint6_const_transp": _transparencies,
    "cgint7_tv/cgint7_int_products": _remainders_and_quotients,
    "cgint7_tv/cgint7_loop_products": _products_in_loops,

    # Only the chosen arm runs, and it counts the bars since the day began.
    "xsym_tv/xa_default_arm": lambda bar: str(bar % DAY + 1),
    # ``string(na)`` and an ``na`` arm are missing texts, spelled ``-``.
    "xsym_lib_tv/xc_string_cast_na": lambda bar: "UPx-HI" if _rises(bar) else "----",
    "xsym_lib_tv/xc_string_na": lambda bar: "UPUP-HI-1-" if _rises(bar) else "DN-DN-LO0-",
    "xsym_lib_tv/xc_string_tuple_select":
        lambda bar: "HI---HI-" if _rises(bar) else "-LO----",

    # Each argument runs once on every bar, so no count is ahead of or behind the bars.
    "open_items_tv/from_gradient_args": lambda bar: _fields(0, 0, 0, 0, 0, 0, bar),
    # The same for 26 places, but two never run: the right side of an ``and`` whose left side is
    # false, and an arm that isn't taken. Then a text three times, and three and three elements.
    "w2_trio_tv/eval_counts":
        lambda bar: _fields(*[0] * 21, -(bar + 1), -(bar + 1), 0, 0, 0, "ab,ab,ab", 3 + 3),
    "open_items_tv/sec_bar_index": _requested_bar_numbers,
    "security_epoch_tv/w9sec_epoch_security": _requested_times,

    "lazy_call_history/tg-lazyhist-btc15": _calls_behind_a_lazy_edge,
    "popfix_tv/alert_freq_values": _hour_text,
    # Without a calculation on every fill a ``varip`` number counts like a ``var`` one.
    "popfix_tv/varip_coof_off": lambda bar: "X0",
    # With one, each fill adds a calculation that a ``var`` number forgets and a ``varip`` one
    # keeps. The entry's fill starts the first calculation of its bar, and that one places the
    # exit. So the exit counts the two fills of every trade before it, and none of its own.
    "popfix_tv/varip_coof_on": lambda bar: f"X{2 * ((bar - DAY) // (4 * HOUR))}",
    # The script writes the smallest contract and 2.3456789 cut to whole ones.
    "w2_trio_tv/mincontract_exit": lambda bar: "mincontract=0.25|floored=2.25",

    # The inputs have the types of their defaults: a text, and 3, to which it adds 1.
    "tail_e_tv/te_generic_input": lambda bar: "pf-tag|4",
    "tail_e_tv/te_syminfo_timezone":
        lambda bar: f"Etc/UTC|MADE:CHART|15|true|15|true|etc|-|{_hour(bar)}:{_weekday(bar)}",
    "tail_e_tv/te_time_bb_chart": _offsets_on_the_chart,
    "tail_e_tv/te_time_bb_tf": _offsets_in_a_timeframe,

    "tail_f_tv/arm_commas_decl": _arms_with_a_declaration,
    "tail_f_tv/arm_commas": _arms_with_commas,
    # Behind the results the sizes of the arrays, and of the matrix's row.
    "tail_f_tv/array_ref_args":
        lambda bar: _fields(_arrays_as_arguments(bar), 2 * (bar + 1), bar + 1, bar + 1, 3, bar + 1),
    "tail_f_tv/array_ref_fresh":
        lambda bar: _fields(_arrays_as_arguments(bar), bar + 1, bar + 1, 3),
    # 0, 10 and 20 added up, and three texts with their places.
    "tail_f_tv/block_local_types": lambda bar: "30|A0B1C2",
    "tail_f_tv/int_product":
        lambda bar: _fields(_generator(bar + 1), _generator(bar + 1), 3_000_000_000,
                            _generator(bar + 1) % 995),
    "tail_f_tv/overload_qualifiers": _overloads,
    # The same two scripts with these lines in a library.
    "library_scripts/arm_line_import": _arms_with_commas,
    "library_scripts/overloads_import": _overloads,
}
LIBRARIES = {
    "library_scripts/arm_line_import": "pftest/ArmLine/1",
    "library_scripts/overloads_import": "pftest/Overloads/1",
}

# The bars that place a close. The last bar's order has no next bar to be filled on.
EVERY_ODD_BAR = range(1, BARS - 1, 2)
FROM_NOON_ON = range(12 * HOUR + 1, BARS - 1, 2)
ONCE_AN_HOUR = range(1, BARS - 1, HOUR)
EVERY_SIX_HOURS = range(1, BARS - 1, 6 * HOUR)
CLOSING_BARS = {
    "lazy_call_history/tg-lazyhist-btc15": range(1, BARS - 1),
    "cgint7_tv/cgint7_int_products": FROM_NOON_ON,
    "cgint7_tv/cgint7_loop_products": FROM_NOON_ON,
    "open_items_tv/from_gradient_args": EVERY_SIX_HOURS,
    "w2_trio_tv/eval_counts": EVERY_SIX_HOURS,
    "w2_trio_tv/mincontract_exit": EVERY_SIX_HOURS,
    "popfix_tv/alert_freq_values": range(2, BARS - 1, HOUR),
    # From the second day on it enters every four hours. Its exit lies 4.00 away on both sides, and
    # every made close is farther than that from the one before.
    "popfix_tv/varip_coof_off": range(DAY + 1, BARS - 1, 4 * HOUR),
    # This one is out on the bar of its entry already, which is the bar behind the entry's order.
    "popfix_tv/varip_coof_on": range(DAY, BARS - 1, 4 * HOUR),
    **{f"tail_f_tv/{name}": ONCE_AN_HOUR for name in (
        "arm_commas_decl", "arm_commas", "array_ref_args", "array_ref_fresh", "block_local_types",
        "int_product", "overload_qualifiers")},
    **dict.fromkeys(LIBRARIES, ONCE_AN_HOUR),
}
# What a script asks of its symbol.
SYMBOL = {
    "tail_e_tv/te_syminfo_timezone":
        {"syminfo_strings": {"tickerid": "MADE:CHART", "ticker": "CHART"}},
    "w2_trio_tv/mincontract_exit": {"facts": {"mincontract": 0.25}},
}

# The script -> the names of its entries, all of them on the fourth bar, which opens at 00:45.
FOURTH_BAR_MS = START_MS + 3 * BAR_MS
ENTRY_NAMES = {
    # A number below zero counts from the end. Of 10, 20, 30, 40, 50 the script reads the last and
    # the first one, sets 44 for 40, puts 45 in front of 50, takes the third one from the end out
    # and puts a 5 in front of all. Then it reads two texts and two fractions, and at last it sets
    # the 50 to 99, takes it out and names what is left.
    "krunerr_tv/array_negative_index": [
        "g1=50|g5=10", "s1=10,20,30,44,45,50", "r=44|s2=10,20,30,45,50", "s3=5,10,20,30,45,50",
        "s4=yx|s5=3.5,1.5", "s6=99,50,99,5,10,20,30,45",
    ],
    # Every time keeps its bits: the first bar's close, and the fourth bar's open three times.
    "krunerr_tv/int64_cast": [
        f"it={FOURTH_BAR_MS}|first={START_MS + BAR_MS}", f"ts={FOURTH_BAR_MS}|fid={FOURTH_BAR_MS}",
    ],
    # The same through a switch, a choice, a copy, another name, a parameter and a sum.
    "krunerr_tv/int64_provenance": [
        f"sel={FOURTH_BAR_MS}|tern={FOURTH_BAR_MS}|hit=true",
        f"copy={START_MS}|alias={START_MS}",
        f"f={FOURTH_BAR_MS}|g={START_MS}|p={FOURTH_BAR_MS + 1}",
    ],
    # What the script says about the chart. Its two other entries name the symbol.
    "krunerr_tv/env_facts": ["tf=15|m=15|min=true|d=false|std=true"],
}

# The script -> its entries. Each one carries a difference: its side has the sign, and its size is
# the rest and one more. The difference is what a function read, less what the chart has: the
# number of this bar, or a price of the last one. The calls stand eight bars apart, at 10:00 and
# at 12:00, where nothing else is said.
DIFFERENCES = {
    # What a function reads back is what its last call saw, also for bar_index. Prices keep the
    # history of the chart.
    "function_global_history/w8e-r4-fn-global-history": {"DV": -8, "DN": -8, "DB": -8, "DC": 0},
    "function_global_history/w8e-r5-fn-builtin-history":
        {"DO": 0, "DH": 0, "DL": 0, "DV": 0, "DT": 0, "DHL": 0},
    # Calls at 10:00, 11:00 and 12:00. The first one skips the read, and it counts all the same.
    "function_global_history/w9-fn-history-conditional":
        {"H11": -4, "H12": -4, "I11": -4, "I12": -4, "J11": -4},
    "function_global_history/w9-fn-history-model": {
        "A": -7,         # two bars ago it was still the call at 10:15
        "B1": -8,        # each place in the script that calls has a history of its own,
        "B2": -4,        # this one called at 11:00
        "C": -8,         # a function that calls another one
        "D": -80 + 2,    # ten times the number, and 2 from the last pass of the loop at 10:00
        "E": -8,         # the value that the call saw, not what the bar set behind it
        "G": -1,         # the same on every bar
    },
}

# The script -> what its first entry buys: so many units, or the whole lots that so much money pays
# for. A setting that a script leaves out has its default of Pine v6: a capital of 100,000, sizes in
# percent of the equity, and a value of 100 for every kind of size.
FIRST_SIZES = {
    "strategy_defaults/tvd-all-omit-v6-eth15": ("money", 100_000),
    "strategy_defaults/tvd-cap-omit-v6-eth15": ("money", 100_000),     # names 100 percent
    "strategy_defaults/tvd-qty-value1-v6-eth15": ("money", 10_000),    # names 1 and a million
    "strategy_defaults/tvd-qty-typecash-v6-eth15": ("money", 100),     # names cash and a million
    "strategy_defaults/tvd-qty-typefixed-v6-eth15": ("units", 100),    # names units and a million
    "strategy_defaults/tvd-qty-fixed1-v6-eth15": ("units", 1),         # these two name all three
    "strategy_defaults/tvd-cap-x1m-v6-eth15": ("money", 1_000_000),
}

SIZES = "nonfinite_int_tv/int_inf"
# How that script compares two whole numbers, in its own order. The first one is infinite: above
# -5, 0 and 5, not below, and neither equal to 0 nor unequal. The second one is missing: neither
# above nor below, neither equal nor unequal. Both are written as NaN, both are ``na``, and
# ``nz(_, -1)`` replaces both.
INFINITE_AND_MISSING = _fields(
    "i=" + _digits(True, True, True, True, False, False, False, False) + ",NaN,true,-1",
    "n=" + _digits(False, False, False, False) + ",NaN,true,-1")
DAILY_COUNT = "security_epoch_tv/w9sec_epoch_var_int_daily"


def assert_the_recording_follows(script: str, recording: dict[int, str]) -> None:
    """Every close of a recording says what the rule gives for the bar that placed it. The
    recorded charts begin with the same bar as the made one."""
    for filled, text in recording.items():
        bar = bar_of(filled) - 1
        assert text == TEXTS[script](bar), f"{script}, bar {bar}"


def texts_on_the_made_chart(script: str) -> set[str]:
    """All that a script can say whose text depends on whether a bar rises."""
    return {TEXTS[script](bar) for bar in EVERY_ODD_BAR}


def _source(script: str) -> str:
    path = FIXTURES / f"{script}.pine"
    # A script that has a folder of its own is named strategy.pine there.
    return (path if path.is_file() else FIXTURES / script / "strategy.pine").read_text(
        encoding="utf-8")


@pytest.fixture(scope="module")
def runs(request, tmp_path_factory):
    """Every script that a selected case asks for, built and run once."""
    engine = engine_or_skip()
    base = tmp_path_factory.mktemp("made_chart")
    chart = write_chart(base / "chart.csv")
    scripts = {item.callspec.params["script"] for item in request.session.items
               if item.path == request.path}
    layout = Layout(base / "libraries")
    builds = {}
    for script in sorted(scripts):
        source = _source(script)
        env = (layout.pin_all(Path(script).name, source, LIBRARIES[script])
               if script in LIBRARIES else {})
        builds[script] = Build(source, env=tuple(env.items()))
    return engine, base, chart, execute_all(engine, chart, base, builds)


@pytest.mark.parametrize("script", list(TEXTS))
def test_every_close_says_what_the_rule_gives(runs, script):
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    expected = {bar: TEXTS[script](bar) for bar in CLOSING_BARS.get(script, EVERY_ODD_BAR)}
    assert closing_texts(engine, base / script, chart, **SYMBOL.get(script, {})) == expected


@pytest.mark.parametrize("script", list(ENTRY_NAMES))
def test_every_entry_has_the_name_that_the_rule_gives(runs, script):
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    names = [trade["entry_id"] for trade in made_trades(engine, base / script, chart)]
    if script == "krunerr_tv/env_facts":
        names = [name for name in names if name.startswith("tf=")]
    assert sorted(names) == sorted(ENTRY_NAMES[script])


@pytest.mark.parametrize("script", list(DIFFERENCES))
def test_every_size_carries_the_difference_that_the_rule_gives(runs, script):
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    differences = {
        trade["entry_id"]: (round(trade["qty"], 8) - 1) * (1 if trade["is_long"] else -1)
        for trade in made_trades(engine, base / script, chart)}
    assert differences == DIFFERENCES[script]


@pytest.mark.parametrize("script", list(FIRST_SIZES))
def test_a_setting_that_is_left_out_has_its_default(runs, script):
    """Every script buys when a short average of the closes crosses a long one from below. The order
    is worked out at that bar's close, and a made bar opens where the last one closed."""
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    first = min(made_trades(engine, base / script, chart), key=lambda trade: trade["entry_time"])
    price, lot = open_(bar_of(first["entry_time"])), Decimal(str(LOT))
    kind, amount = FIRST_SIZES[script]
    size = amount if kind == "units" else Decimal(amount) / price // lot * lot
    assert (first["entry_price"], round(first["qty"], 8)) == (price, float(size))


@pytest.mark.parametrize("script", [SIZES])
def test_a_size_that_is_no_number_is_the_default(runs, script):
    """An order for an infinite or a missing size takes the script's default, 0.01. The first order
    names a size of its own. Each hour has one of eight orders, and every ninth hour has none."""
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    orders = ("C", "FINF", "IINF", "GINF", "FNA", "INA", "INAF", "NINF")
    turns = [hour % 24 % 9 for hour in range(BARS // HOUR)]
    expected = [(orders[turn], 0.02 if turn == 0 else 0.01, INFINITE_AND_MISSING)
                for turn in turns if turn < len(orders)]
    assert [(trade["entry_id"], round(trade["qty"], 8), trade["exit_comment"])
            for trade in made_trades(engine, base / script, chart)] == expected


@pytest.mark.parametrize("script", [DAILY_COUNT])
def test_a_requested_time_in_a_whole_number_counts_the_hours_of_a_day(runs, script):
    """The script counts the hours that have closed since the day began. It enters with the third
    one and closes with the sixth, and each order is filled on the next bar."""
    engine, base, chart, outcomes = runs
    ok(outcomes, script)
    assert [(bar_of(trade["entry_time"]), bar_of(trade["exit_time"]))
            for trade in made_trades(engine, base / script, chart)] == [
        (day * DAY + 3 * HOUR, day * DAY + 6 * HOUR) for day in range(3)]
