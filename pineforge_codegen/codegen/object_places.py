"""Where a program frees objects while a calculation runs.

One place in the text of a loop is safe: the top of a pass, behind the line that
counts it. No expression is half worked out there, and what the running function
holds stands in names: its parameters, and what the open blocks have declared so
far. What the functions above it hold is older than the running function, and such
an object stays (codegen/object_memory.py).

This reads the C++ that is written, not the script, because the converter's own names
can hold objects too. The forms that it writes are listed here. A name in any other
form takes the place from the loops in its reach, and a loop inside a lambda
expression has none: their objects stay until the calculation ends.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..ast_nodes import Assignment, MemberAccess
from ..limits import iter_ast_nodes
from .helpers import _CPP_COMMENT_OR_LITERAL
from .object_memory import (
    _BLOCK, _OBJECT, NAMED_RANGE, OBJECT_MEMORY_PLACE, MemoryNames, ObjectHolders,
    _arguments, collection_cpp, collection_declarations, object_holders, object_lines,
    weighed_stores, without_object_memory,
)


class _Unlisted(Exception):
    """A text in a form that is not listed here."""


# A condition of the preprocessor, and one whose arms share a brace outside it.
_IF, _ENDIF, _SPLIT = "\x01", "\x02", "\x03"
_NO_MARKS = {ord(mark): " " for mark in (_IF, _ENDIF, _SPLIT)}
_DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(\w*)(?:\\\n|[^\n])*", re.MULTILINE)
_BRACKET = re.compile(r"[()\[\]{}]")
_CLOSE = {"(": ")", "[": "]", "{": "}"}

# The class, the next part of its text, and what is called in a text.
_CLASS = re.compile(r"^class GeneratedStrategy\b[^{;]*\{", re.MULTILINE)
_PART_OF_CLASS = re.compile(r"[;()\[\]{}]")
_CALL = re.compile(r"\b(?:\w+\.)?\w+(?=\s*\()")

# The next step through a function, the head of a block, and the line that counts a
# pass. A brace behind any other text belongs to a value or to a lambda expression.
_STEP = re.compile(r"[()\[\]{};\x01\x02]")
_HEAD = re.compile(
    r"\s*(?:else\b\s*)?(?:(for|while|if|switch|catch)\b\s*(?:constexpr\b\s*)?\(|(do|try)?\s*$)")
_BEHIND_VALUE = re.compile(r"\s*[;,.(\[]")
_PASS = re.compile(r"= _pf_loop_watchdog_\w+\.poll\(\)\s*$")
_COLON = re.compile(r"(?<!:):(?!:)")

# The parts of a declaration, in the order in which they stand.
_LEAD = re.compile(
    r"\s*(?:(?:const|constexpr|static|typename|volatile|mutable|inline)\b\s*|\[\[.*?\]\]\s*)*",
    re.DOTALL)
_NUMBER = re.compile(r"(?:(?:unsigned|signed|long|short|char|int|double|float|bool|void)\b\s*)+")
_WORD = re.compile(r"(?:::\s*)?([A-Za-z_]\w*)")
_NEXT_WORD = re.compile(r"::\s*(?:template\b\s*)?[A-Za-z_]\w*")
_MARK = re.compile(r"\s*(const\b)?\s*([&*]*)\s*(?:const\b\s*)?")
_BEHIND_NAME = r"\s*(?=[;{(,\[]|=(?!=)|$)"
_NAME = re.compile(r"([A-Za-z_]\w*)" + _BEHIND_NAME)
_NAMES = re.compile(r"\[([\w\s,]*)\]" + _BEHIND_NAME)
_NO_DECLARATION = frozenset((
    "return", "throw", "delete", "new", "else", "goto", "break", "continue", "if", "while",
    "for", "do", "switch", "try", "catch", "this"))
_OTHER_DECLARATION = frozenset((
    "struct", "class", "enum", "union", "using", "typedef", "template", "namespace",
    "extern", "case", "default"))

# A type that only another member knows, or that can be a reference without a mark.
_MEMBER_TYPE = re.compile(r"decltype\(GeneratedStrategy::(\w+)\)")
_UNSURE_TYPE = re.compile(r"(?<!std::decay_t<)decltype\(")
# What can stand behind a name: more names, a lambda expression with what it takes
# along, or nothing but another name.
_MORE_NAMES = re.compile(r"^\s*[,\[]|,\s*[&*]*\s*\w+\s*(?:=(?!=)|$)")
_CLOSURE = re.compile(r"\s*=\s*\[([^\]]*)\]")
_SAME = re.compile(r"\s*=\s*(?:this->)?\w+\s*")
_LISTS = ("std::vector<", "PineMatrix", "PineGenericMatrix<")


@dataclass
class _Condition:
    start: int                # the opening mark in the parts of the text
    depth: int                # where each arm begins
    after: int | None = None  # where the first arm ends
    other: int | None = None  # the first alternative in the text
    has_else: bool = False


def _code(cpp: str) -> str:
    """``cpp`` with blanks for comments, literals, directives and repeated heads.

    Everything else keeps its place."""
    def blank(text: str) -> str:
        return re.sub(r"[^\n]", " ", text)

    code = _CPP_COMMENT_OR_LITERAL.sub(lambda found: blank(found[0]), cpp)
    parts, stack = [], []
    at = depth = 0
    for found in _DIRECTIVE.finditer(code):
        text = code[at:found.start()]
        parts.append(text)
        depth += text.count("{") - text.count("}")
        word, mark = found[1], " "
        if word in ("if", "ifdef", "ifndef"):
            stack.append(_Condition(len(parts), depth))
            mark = _IF
        elif word in ("elif", "else", "endif"):
            if not stack:
                raise _Unlisted
            group = stack[-1]
            if group.after is not None and depth != group.after:
                raise _Unlisted
            if word == "endif":
                stack.pop()
                mark = _ENDIF
                # Keep whole blocks in every arm. When the arms open or close
                # the same block, only the first can count towards its depth.
                if depth != group.depth:
                    if group.other is None:
                        raise _Unlisted
                    parts[group.other:] = [blank("".join(parts[group.other:]))]
                    parts[group.start] = mark = _SPLIT
            else:
                if group.has_else:
                    raise _Unlisted
                group.has_else = word == "else"
                if group.other is None:
                    group.other, group.after = len(parts), depth
                depth = group.depth
        parts.extend((mark, blank(found[0][1:])))
        at = found.end()
    if stack:
        raise _Unlisted
    return "".join([*parts, code[at:]])


def _closing(code: str, at: int) -> int:
    """Where the bracket that opens at ``at`` is closed."""
    expected = []
    for found in _BRACKET.finditer(code, at):
        char = found[0]
        if char in _CLOSE:
            expected.append(_CLOSE[char])
        elif not expected or expected.pop() != char:
            raise _Unlisted
        elif not expected:
            return found.start()
    raise _Unlisted


def _outside(text: str) -> str:
    """``text`` with blanks for what stands in brackets."""
    parts, at, depth = [], 0, 0
    for found in _BRACKET.finditer(text):
        opens = found[0] in "([{"
        if opens and depth == 0:
            parts.append(text[at:found.end()])
            at = found.end()
        depth += 1 if opens else -1
        if not opens and depth == 0:
            parts.append(" " * (found.start() - at))
            at = found.start()
    return "".join([*parts, text[at:]])


def _past_arguments(text: str, at: int) -> int:
    """Behind the template arguments that begin at ``at``, if any do."""
    if not text.startswith("<", at):
        return at
    outside, depth = _outside(text), 0
    for place in range(at, len(outside)):
        depth += {"<": 1, ">": -1}.get(outside[place], 0)
        if depth == 0:
            return place + 1
    raise _Unlisted


@dataclass
class _Function:
    """A function of the class."""

    name: str
    parameters: str
    body: int     # its opening brace
    end: int      # its closing one
    plain: bool   # it is no template, and it runs on an object of the class


def _functions(code: str) -> list[_Function]:
    """The functions of the class, without the ``const`` ones: these make no object."""
    functions = []
    header = _CLASS.search(code)
    if header is None:
        raise _Unlisted
    at = begin = header.end()
    while (found := _PART_OF_CLASS.search(code, at)) is not None:
        if found[0] == "}":
            return functions
        at = found.end() if found[0] == ";" else _closing(code, found.start()) + 1
        if found[0] == "{":
            head = re.sub(r"\b(?:override|final|noexcept)\b", "",
                          code[begin:found.start()].translate(_NO_MARKS)).rstrip()
            for name in re.finditer(r"(\w+)\s*\(", head):
                if _closing(head, name.end() - 1) == len(head) - 1:
                    functions.append(_Function(
                        name[1], head[name.end():-1], found.start(), at - 1,
                        re.search(r"\b(?:static|template)\b", head[:name.start()]) is None))
                    break
        if found[0] in ";{":
            begin = at
    raise _Unlisted


def _calls(code: str, start: int, end: int) -> set[str]:
    return {found[0] for found in _CALL.finditer(code, start, end)}


def _makers(code: str, functions: list[_Function], stores) -> set[str]:
    """What makes an object when it is called."""
    makers = {f"{store}.{word}" for store in stores for word in ("create", "copy")}
    calls = [(function.name, _calls(code, function.body, function.end))
             for function in functions]
    while more := {name for name, called in calls
                   if name not in makers and not called.isdisjoint(makers)}:
        makers |= more
    return makers


def _replaced_lists(cg) -> set[str]:
    """The types of the lists that an object holds outside its record and that the
    script puts another one in the place of. A parameter can still refer to such a list
    when nothing holds it any more."""
    assigned = {cg._safe_name(node.target.member) for node, _ in iter_ast_nodes(cg.ctx.ast)
                if isinstance(node, Assignment) and isinstance(node.target, MemberAccess)}
    replaced = set()
    for fields in cg._udt_record_fields.values():
        for name, cpp in fields:
            holder, _, inner = cpp.partition("<")
            if name not in assigned:
                continue
            if holder in ("_PFArrayField", cg._retained_alias_plan.cpp_name):
                replaced.add(f"std::vector<{inner}")
            elif holder == "_PFArrayHistoryValue":
                # This one names the list itself, the others what stands in it.
                replaced.add(inner[:-1])
    return replaced


@dataclass
class _Declared:
    """What a text declares, in the order in which it stands there."""

    lead: str
    cpp: str
    mark: str
    names: list[str]
    rest: str


def _declared(text: str) -> _Declared | None:
    """The names that a text declares, or nothing when it is no declaration."""
    lead = _LEAD.match(text)
    begin = lead.end()
    word = _WORD.match(text, begin)
    if word is None or word[1] in _NO_DECLARATION:
        return None
    if word[1] in _OTHER_DECLARATION:
        raise _Unlisted
    if (number := _NUMBER.match(text, begin)) is not None:
        end = number.end()
    else:
        end = word.end()
        if word[1] == "decltype":
            opening = text.find("(", end)
            if opening < 0:
                raise _Unlisted
            end = _closing(text, opening) + 1
        end = _past_arguments(text, end)
        while (word := _NEXT_WORD.match(text, end)) is not None:
            end = _past_arguments(text, word.end())
    cpp, mark = text[begin:end].strip(), _MARK.match(text, end)
    names = ((_NAMES.match(text, mark.end()) if cpp == "auto" else None)
             or _NAME.match(text, mark.end()))
    if names is None:
        return None
    bound = re.findall(r"\w+", names[1])
    if not bound:
        raise _Unlisted
    return _Declared(lead[0] + (mark[1] or ""), cpp, mark[2], bound, text[names.end():])


@dataclass
class _Name:
    """A name of the running function."""

    form: str            # how a collection is told of it, nothing if it need not be
    behind: int | None   # where the line behind its declaration begins
    second: str = ""     # another name for it, where one in an inner block hides it


@dataclass
class _Block:
    """A block that is open where the reading stands."""

    start: int           # its head
    brace: int
    loop: bool
    read: bool = True    # every name in it so far has a listed form
    names: dict[str, _Name] = field(default_factory=dict)
    # The item and the list of a loop through a list that has no name.
    through: tuple[str, str] | None = None


class _Places:
    """Finds the places in a program and notes the changes that they need."""

    def __init__(self, cg, holders: ObjectHolders, names: MemoryNames, cpp: str):
        self.cpp, self.names, self.types = cpp, names, holders.types
        self.rules = cg._udt_undo_coordinator_cpp_name
        self.undo = f"this->{cg._udt_undo_coordinator_member_name}"
        self.weigh = "true" if weighed_stores(cg, holders) else "false"
        self.replaced = _replaced_lists(cg)
        self.changes: list[tuple[int, int, str]] = []
        self.count = 0
        try:
            self.code = _code(cpp)
            functions = _functions(self.code)
        except _Unlisted:
            # Without the whole class, collect only between calculations.
            self.code = ""
            return
        self.makers = _makers(self.code, functions, holders.stores.values())
        for function in functions:
            # A shared body can see different names under different heads.
            if self.code.find(_SPLIT, function.body, function.end) >= 0:
                continue
            if (function.plain and self.code.find(".poll()", function.body, function.end) >= 0
                    and self._makes(function.body, function.end)):
                before = len(self.changes)
                try:
                    self._read(function)
                except _Unlisted:
                    del self.changes[before:]

    def _makes(self, start: int, end: int) -> bool:
        """Whether a text can make an object."""
        return not _calls(self.code, start, end).isdisjoint(self.makers)

    def _behind(self, at: int) -> int | None:
        """Where the next line begins, if nothing else stands behind ``at`` in this one."""
        end = self.code.find("\n", at)
        return end + 1 if end >= 0 and not self.code[at + 1:end].strip() else None

    def _indent(self, at: int) -> str:
        line = self.cpp[self.cpp.rfind("\n", 0, at) + 1:at]
        return line[:len(line) - len(line.lstrip(" "))]

    def _insert(self, at: int, pad: str, *lines: str) -> None:
        text = object_lines(*(pad + line for line in lines))
        self.changes.append((at, at, "\n".join(text) + "\n"))

    def _fresh(self, stem: str) -> str:
        self.count += 1
        return f"{stem}{self.count}"

    def _read(self, function: _Function) -> None:
        """Follow a function's blocks to the passes of its loops."""
        code, entry = self.code, self._behind(function.body)
        if entry is None:
            raise _Unlisted
        root = _Block(function.body, function.body, False)
        self.blocks, self.placed = [root], False
        for text in _arguments(function.parameters):
            self._declare(root, text, entry, parameter=True)
        at = start = function.body + 1
        depth = conditions = 0
        while (found := _STEP.search(code, at, function.end)) is not None:
            char, place, at = found[0], found.start(), found.end()
            if char in "([":
                depth += 1
            elif char in ")]":
                depth -= 1
            elif char == _IF:
                conditions += 1
            elif char == _ENDIF:
                conditions -= 1
            elif char == "{":
                block = self._opened(start, place) if depth == 0 else None
                if block is not None:
                    self.blocks.append(block)
                    start = at
                    continue
                at = _closing(code, place) + 1
                if depth == 0 and _BEHIND_VALUE.match(code, at) is None:
                    self.blocks[-1].read = False
                    start = at
            elif char == "}":
                self.blocks.pop()
                start = at
            elif depth == 0:
                self._statement(start, place, conditions)
                start = at
        if self.placed:
            # The objects of the calculation before go first, where this one begins.
            between = _BLOCK.match(self.cpp, entry)
            self._insert(entry if between is None else between.end(), "        ",
                         f"auto {self.names.look} = {self.undo}.look_from_here({self.weigh});")

    def _statement(self, start: int, end: int, conditions: int) -> None:
        text = self.code[start:end].translate(_NO_MARKS)
        if _PASS.search(text) is not None:
            self._place(end)
            return
        try:
            self._declare(self.blocks[-1], text, self._behind(end), conditions)
        except _Unlisted:
            self.blocks[-1].read = False

    def _opened(self, start: int, brace: int) -> _Block | None:
        """The block that opens at ``brace``, or nothing when no head stands there."""
        text = self.code[start:brace].translate(_NO_MARKS)
        head = _HEAD.match(text)
        if head is None:
            return None
        if head[1] is None:
            return _Block(start, brace, head[2] == "do")
        begin, end = head.end(), _closing(text, head.end() - 1)
        if text[end + 1:].strip():
            return None
        block = _Block(start + head.start(1), brace, head[1] in ("for", "while"))
        if head[1] == "for":
            try:
                self._names_of_a_pass(block, start + begin, start + end)
            except _Unlisted:
                block.read = False
        elif head[1] != "catch":
            # A name that such a head declares would stand in its ``else`` as well.
            declared = _declared(text[begin:end])
            if declared is not None and declared.rest.lstrip()[:1] in ("=", "{"):
                raise _Unlisted
        return block

    def _names_of_a_pass(self, block: _Block, begin: int, end: int) -> None:
        """Note what the head of a ``for`` declares."""
        text = self.code[begin:end].translate(_NO_MARKS)
        outside, behind = _outside(text), self._behind(block.brace)
        if (first := outside.find(";")) >= 0:
            self._declare(block, text[:first], behind)
            return
        colon = _COLON.search(outside)
        if colon is None:
            raise _Unlisted
        self._declare(block, text[:colon.start()], behind)
        item = self.cpp[begin:begin + colon.start()].strip()
        value = self.cpp[begin + colon.end():end].strip()
        if re.fullmatch(r"(?:this->)?\w+", value) is None:
            if "\n" in item + value:
                raise _Unlisted
            block.through = (item, value)

    def _declare(self, block: _Block, text: str, behind: int | None,
                 conditions: int = 0, parameter: bool = False) -> None:
        """Note the names that a text declares. One that holds no object is noted too:
        it can hide one that does."""
        declared = _declared(text)
        if declared is None:
            return
        declared.cpp = _MEMBER_TYPE.sub(
            lambda other: self.types.get(other[1], other[0]), declared.cpp)
        objects = (declared.cpp == "auto" or _OBJECT in declared.cpp
                   or "decltype(" in declared.cpp)
        form = ""
        if objects or declared.mark and not parameter:
            if conditions:
                raise _Unlisted
            form = self._form(declared, parameter)
        for name in declared.names:
            block.names[name] = _Name(form, behind)

    def _form(self, declared: _Declared, parameter: bool) -> str:
        """How a collection is told of a name, with ``{0}`` for the name."""
        cpp, mark, rest = declared.cpp, declared.mark, declared.rest
        if ("static" in declared.lead or _UNSURE_TYPE.search(cpp) is not None
                or _MORE_NAMES.search(_outside(rest)) is not None):
            raise _Unlisted
        if parameter:
            if not mark or mark == "&" and cpp not in self.replaced:
                return f"{self.rules}::held({{0}})"
            raise _Unlisted
        if not mark:
            taken = _CLOSURE.match(rest)
            if taken is None or taken[1].strip() in ("", "&"):
                return f"{self.rules}::held({{0}})"
        elif mark == "&" and _SAME.fullmatch(rest) is not None:
            return ""  # what it refers to has a name of its own
        elif "const" in declared.lead or not rest.startswith("="):
            pass       # it can be the only one that holds a value, or an item of a list
        elif mark == "&" and cpp.startswith(_LISTS):
            return f"{self.rules}::referred({{0}})"
        elif mark == "&&" and cpp == "auto" and declared.names[0].startswith("__pf_array_iter_"):
            return f"{self.rules}::referred(static_cast<decltype({{0}})&&>({{0}}))"
        raise _Unlisted

    def _place(self, at: int) -> None:
        """A pass is counted at ``at``: if it can make an object, a collection may start
        behind this line, and it is told every name that stands there."""
        loop, behind = self.blocks[-1], self._behind(at)
        if (behind is None or not loop.loop or not all(block.read for block in self.blocks)
                or not self._makes(loop.start, _closing(self.code, loop.brace))):
            return
        names: dict[str, _Name] = {}
        hidden: list[tuple[str, _Name]] = []
        for block in self.blocks:
            for name, known in block.names.items():
                if name in names and names[name].form:
                    hidden.append((name, names[name]))
                names[name] = known
        if any(known.behind is None for _, known in hidden):
            return
        for name, known in hidden:
            if not known.second:
                known.second = self._fresh(self.names.hidden)
                self._insert(known.behind, self._indent(known.behind - 1),
                             f"auto& {known.second} = {name};")
        for block in self.blocks:
            if block.through is not None:
                item, value = block.through
                name, block.through = self._fresh(self.names.range), None
                self.changes.append((block.start, block.brace + 1, NAMED_RANGE.format(
                    name=name, value=value, item=item)))
                names[name] = block.names[name] = _Name(
                    f"{self.rules}::referred(static_cast<decltype({{0}})&&>({{0}}))", None)
        told = [known.form.format(name) for name, known in names.items() if known.form]
        told += [known.form.format(known.second) for _, known in hidden]
        look = self.names.look
        self._insert(behind, self._indent(at)[4:],
                     f"if ({self.undo}.due({look}))",
                     f"    this->{self.names.inside}({', '.join([look, *told])});")
        self.placed = True


def settle_object_memory(cg, cpp: str, declarations: list[str]) -> str:
    """The finished program with the C++ that frees its objects, or with none of it."""
    holders = object_holders(cg, declarations)
    if holders is None:
        return without_object_memory(cpp)
    names = MemoryNames.unused(cpp)
    places = _Places(cg, holders, names, cpp)
    parts, at = [], 0
    for start, end, text in sorted(places.changes, key=lambda change: change[:2]):
        parts.extend((cpp[at:start], text))
        at = end
    placed = "".join([*parts, cpp[at:]])
    placed = placed.replace(
        f"    void {cg._object_collect_cpp_name}();\n",
        collection_declarations(cg, names, bool(places.changes)) + "\n", 1)
    return placed.replace(OBJECT_MEMORY_PLACE, collection_cpp(
        cg, holders, names, places.code if places.changes else ""), 1)
