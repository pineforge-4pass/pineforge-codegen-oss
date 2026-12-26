"""What a live run saves of its script, and loads again.

A live run that is saved and loaded whole needs what the script keeps from one
calculation to the next. Each class in the C++ names its members in a line of
its own, ``PF_SAVED_INSIDE(Class) { visit(self.member_); }``
(pineforge/save/line.hpp in the engine). A member that does not come back is
named with the reason: ``// not saved: member_, why``.

The line of the strategy's class is made here from its declarations, and so are
those of the engine's own templates that hold a type of the script.
``tests/test_saved_state.py`` compares the lines with the members that the
classes declare.

A request keeps what it works out on its own bars in members of the strategy,
too. Only one that is made while the run goes has objects of a class of its own:
a request inside another one, or one whose symbol or timeframe the bars choose.
Each such object writes itself, and a loaded run builds it from what it wrote.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from .object_memory import _member_types


# The member in which a template of the engine keeps its values.
_KEPT_IN = {"Series": "buf", "PineMap": "storage_", "PineGenericMatrix": "storage_"}
# The engine has these lines itself.
_ENGINE_LINES = frozenset(
    text.format(element) for element in ("double", "int", "int64_t", "bool", "std::string")
    for text in ("Series<{}>", "PineMap<std::string, {}>", "PineGenericMatrix<{}>"))


def saved_line(cls: str, members: Iterable[str], *more: str, pad: str = "    ") -> list[str]:
    """The line of a class, to stand inside it. ``more`` follows the members."""
    # ``visit`` is a parameter of the line. With the indent in the same text, the check of
    # the reserved names takes it for a name that the class declares.
    return [f"{pad}PF_SAVED_INSIDE({cls}) {{",
            *(pad + f"    visit(self.{member});" for member in members),
            *(f"{pad}    {text}" for text in more),
            f"{pad}}}"]


def _reasons(left_out: dict[str, str]) -> list[str]:
    return [f"// not saved: {member}, {why}" for member, why in left_out.items()]


def _refusals(refused: dict[str, str], pad: str) -> list[str]:
    """``refused``: what a run holds while it can't be saved, and which run that is."""
    return [f'{pad}if ({held}) throw pineforge::save::Refused("a run {which} is not saved yet");'
            for held, which in refused.items()]


# Why the copies of a request are left out that know only the run they were made in.
_ONE_IS_REFUSED = "a run with one is refused"
_READS_AHEAD = "with a request that reads ahead with a map, a matrix, a point or an object"


def _templates(cpp: str, name: str) -> Iterator[str]:
    """Every ``name<...>`` in the text of a type."""
    for found in re.finditer(rf"(?<![\w:]){re.escape(name)}<", cpp):
        depth = 0
        for at in range(found.end() - 1, len(cpp)):
            depth += {"<": 1, ">": -1}.get(cpp[at], 0)
            if depth == 0:
                yield cpp[found.start():at + 1]
                break


def saved_template_lines(cg, declarations: list[str]) -> list[str]:
    """The lines of the engine's templates that hold a type of the script."""
    types = [*_member_types(cg, declarations).values(),
             *(cpp for fields in getattr(cg, "_udt_record_fields", {}).values()
               for _field, cpp in fields)]
    # The history of an array, a matrix or a map keeps the copies its bars left.
    plan = cg._history_sharing_plan()
    histories = ["_PFCollectionHistory", "_PFLocalArrayHistory",
                 *([plan.history_type] if plan is not None else [])]
    types.extend([
        f"Series<std::shared_ptr<const {text[len(name) + 1:-1]}>>"
        for name in histories for cpp in types for text in _templates(cpp, name)])
    found = dict.fromkeys(
        text for name in _KEPT_IN for cpp in types for text in _templates(cpp, name))
    return [
        f"template struct pineforge::save::Line<{text}, &{text}::{_KEPT_IN[text.partition('<')[0]]}>;"
        for text in found if text not in _ENGINE_LINES]


def saved_request_lines(cg, sec_id: int, members: list[str], copied: list[str]) -> list[str]:
    """What the class of a request that is made while the run goes adds for a saved run: a
    constructor that reads the request back, the call that writes it, and its line.

    ``copied`` gives the members the strategy's own values, as a new request begins.
    """
    cls, kept = f"_RuntimeSec{sec_id}", f"_pf_requested_kept_{sec_id}_"
    left_out = {"owner": "the strategy that it is loaded into",
                "cursor": "the host brings it back ahead of the others"}
    if f"_pf_sec_rate_{sec_id}" in members:
        left_out[f"_pf_sec_rate_{sec_id}"] = _ONE_IS_REFUSED
    refused: dict[str, str] = {}
    copies = []
    if kept in members and cg._requested_kept_by_marks(sec_id):
        left_out[kept], refused[kept] = _ONE_IS_REFUSED, _READS_AHEAD
    elif kept in members:
        copies.append(f"            {kept}.emplace(*owner_value);")  # reading needs it there
    values = ", ".join(
        ("owner(owner_value)", "cursor(owner_value->load_runtime_security_cursor(in))", *copied))
    return [
        f"        {cls}(GeneratedStrategy* owner_value, pineforge::save::Reader& in)",
        f"            : {values} {{",
        *copies,
        "            pineforge::save::read_members(in, *this);",
        "        }",
        "        bool save_state(pineforge::save::Writer& out) const override {",
        *_refusals(refused, " " * 12),
        "            owner->save_runtime_security_cursor(out, cursor);",
        "            pineforge::save::write_members(out, *this);",
        "            return true;",
        "        }",
        *saved_line(cls, (member for member in members if member not in left_out),
                    *_reasons(left_out), pad=" " * 8),
    ]


def saved_strategy_lines(cg, declarations: list[str], more: Iterable[str]) -> list[str]:
    """The line of the strategy's class with the calls that use it.

    ``more`` are the members that are declared behind the block of declarations.
    """
    left_out: dict[str, str] = {}
    if getattr(cg, "_array_journal_members", {}):
        left_out[cg._array_journal_member_name] = "what a calculation goes back to"
    left_out["_pf_script_state_checkpoint_"] = "a loaded run takes it anew"
    for member in ("_pf_setting_failed_", "_pf_setting_failure_", "_pf_setting_failure_info_"):
        left_out[member] = "a refused setting stops the run at its start"
    if cg._chart_tickerid_member:
        left_out[cg._chart_tickerid_member] = "the run sets it at its start"
    if cg._opens_symbol_feeds():
        left_out["_pf_symbol_feed_names"] = "the run sets it at its start"
    begun_anew = []
    if cg._kept_loop_count:
        kept = cg._kept_passes_member()
        left_out[kept] = "a loop of a loaded run begins with its first pass"
        begun_anew.append(f"        this->{kept} = {{}};")
    refused: dict[str, str] = {}
    if cg._bar_names_cpp is not None:
        left_out[cg._bar_names_cpp] = "a run with a name in it that still counts is refused"
        refused[f"{cg._array_bar_cpp}::living({cg._bar_names_cpp})"] = (
            "in the middle of a bar with a varip array that has two names")
    # The copies that the lines of a request run on. Reading needs them there.
    copies = []
    if cg._requested_runs:
        left_out["_pf_requested_bar_"] = "nothing between two calculations"
    for sec_id in cg._requested_runs:
        kept, by_marks = f"_pf_requested_kept_{sec_id}_", cg._requested_kept_by_marks(sec_id)
        copies.append(f"        _pf_requested_now_{sec_id}_.emplace(*this);")
        copies.append(f"        {kept}." + ("reset();" if by_marks else "emplace(*this);"))
        if by_marks:
            left_out[kept], refused[kept] = _ONE_IS_REFUSED, _READS_AHEAD
    made_in_the_run = [item["sec_id"] for item in cg._security_calls if item.get("runtime_context")]
    for sec_id in cg._requests_in_currency():
        left_out[f"_pf_sec_currency_{sec_id}"] = (
            "set ahead of each call" if sec_id in made_in_the_run else "the run sets it at its start")
        left_out[f"_pf_sec_rate_{sec_id}"] = _ONE_IS_REFUSED
        first = f"_pf_sec_rate{'d' if sec_id in made_in_the_run else ''}_{sec_id}"
        left_out[first] = _ONE_IS_REFUSED
        refused[first] = "with a request that found no rate for its currency"
    declared = [name for line in declarations if (name := cg._script_state_member_name(line)) is not None]
    checkpoint = "snapshot_script_state();"
    if cg._udt_defs:
        checkpoint = f"{cg._udt_undo_coordinator_member_name}.take_again([this] {{ {checkpoint} }});"
    return [
        "",
        *saved_line(
            "GeneratedStrategy", [name for name in (*declared, *more) if name not in left_out],
            *_reasons(left_out)),
        "    bool save_script_state(pineforge::save::Writer& out) const override {",
        *_refusals(refused, " " * 8),
        "        pineforge::save::write_members(out, *this);",
        "        out.number(_pf_script_state_checkpoint_.has_value());",
        "        return true;",
        "    }",
        "    bool load_script_state(pineforge::save::Reader& in) override {",
        *copies,
        *begun_anew,
        "        pineforge::save::read_members(in, *this);",
        f"        if (in.number<bool>()) {checkpoint}",
        "        else _pf_script_state_checkpoint_.reset();",
        "        return true;",
        "    }",
        *_loaded_requests(made_in_the_run),
    ]


def _loaded_requests(made_in_the_run: list[int]) -> list[str]:
    """The call that builds a request again, for a script that makes some while it runs."""
    if not made_in_the_run:
        return []
    return [
        "    std::unique_ptr<pineforge::RuntimeContextEvaluator> load_runtime_request(",
        "            std::uint64_t request, pineforge::save::Reader& in) override {",
        *(f"        if (request == {sec_id}) return std::make_unique<_RuntimeSec{sec_id}>(this, in);"
          for sec_id in made_in_the_run),
        "        return pineforge::source::PineStrategyHost::load_runtime_request(request, in);",
        "    }",
    ]
