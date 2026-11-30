"""Guard against re-introducing internal names into public tests, comments and docs.

Every banned token, token prefix, branch prefix or two-word command is compared
only by its lower-cased SHA-256 digest so this public test file does not spell
the banned names itself.

Scope:
- ``tests/``: all UTF-8 text files except hashed ``.pine`` fixture sources.
- ``pineforge_codegen/``: Python ``#`` comments and docstrings only (non-comment
  product code lines are excluded, so internal component names remain allowed in
  product code).
- ``docs/``: all UTF-8 text files.

Kept fixture directory names and referenced test filenames are single tokens
containing underscores or distinct prefixes and are unaffected.
"""

from __future__ import annotations

import ast
import hashlib
import io
import re
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("tests", "pineforge_codegen", "docs")
SKIP_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache"})

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")
_TMP_PREFIX_RE = re.compile(r"/tmp/([a-z0-9]+-)")
_ALPHA_NUM_PREFIX_RE = re.compile(r"^([a-z]+)[0-9]+[a-z]?$")
_ONE_SEG_HYPHEN_RE = re.compile(r"^([a-z0-9]+-)")
_TWO_SEG_HYPHEN_RE = re.compile(r"^([a-z0-9]+-[a-z0-9]+-)")
_LETTER_SUFFIX_HYPHEN_RE = re.compile(r"^([a-z]+-)[a-z]$")
_SLASH_BRANCH_RE = re.compile(r"(?<![a-z0-9_-])([a-z0-9_-]+/)[a-z0-9_-]+")

# SHA-256 digests of lower-cased exact tokens: digest -> neutral description.
BANNED_EXACT_TOKENS: dict[str, str] = {
    "e583cd947ea124f9ecb7e5c6b7277b4bdb18b6f42808d5912b74d03da1dcf7c6":
        "internal tracking id in fixture title (class 2)",
    "589a13d209532c44c385ca267527650785f24399fe463a0ce88389e3e18a81a9":
        "internal compiler component name (class 3)",
    "224a0fb1706a8983dad79a1a5e5eefe818775f6cec2a7a65d7126577014b8477":
        "internal drawing-lifetime tracking id (class 5)",
    "0725b03b3ef7ddc11cfdbf33d05d0d9a0f2bb0fd620d41b10fc96e2b830f32ee":
        "internal security-helper tracking id (class 5)",
    "765eb65b95b2c498543ce2c94c6b2080e2bb60bc9736bb6eb44b8a89babc88ad":
        "internal epoch-width tracking id (class 5)",
    "4bcf50c541b883d181c39680af65e933cca926eb8d8603d93beef50176711d83":
        "internal runtime-error work name (class 6)",
    "7b1f95a337ba00e7a2d0da6ed12ffcc3512f3b94a6e617d9f333003227084a26":
        "internal dynamic-length work name (class 6)",
    "1e81541e415d0c88518d1fbcc6a094731cf4d71a9d9ce07b62fbed1b5cd76916":
        "internal strategy-defaults work name (class 6)",
    "00c7a3170d02ef8209301d1736ba6b52b9ede89fa5db86c1a3a4889ba6753971":
        "internal cross-symbol design work name (class 6)",
    "c92c44e03bfde4113309afdf1e33956f1d6f2361795a364b38d826d2ea09b42b":
        "internal lowering-trio work name (class 6)",
}

# SHA-256 digests of lower-cased prefixes under /tmp/<prefix> (class 1).
BANNED_TMP_PREFIXES: dict[str, str] = {
    "ffc6af8c245de806fa5cd6aefb681f64b9ec3f8e5cd1f673849af9dc2062c1b0":
        "internal job scratch path under system temp directory (class 1)",
}

# SHA-256 digests of lower-cased two-token commands in source comments and docs (class 4).
BANNED_COMMAND_BIGRAMS: dict[str, str] = {
    "493c4aa780802c266855de3e6c484e02e240471ccd686909916a1bd6312dcd97":
        "internal lab command name (class 4)",
}

# SHA-256 digests of lower-cased work-name prefixes (classes 5 and 6).
BANNED_ALPHA_NUM_PREFIXES: dict[str, str] = {
    "0ed1e9a20f6b4e4989dd03d62d53f665e2cd047e3010167bee312609aaff819e":
        "internal integration-batch work name prefix (class 6)",
}
BANNED_ONE_SEG_HYPHEN_PREFIXES: dict[str, str] = {
    "288b666d5a428515d58cedd675ef39f4ccc897506798237c961994c6e391863d":
        "internal codegen tracking id prefix (classes 2, 5, 6)",
    "19fe28e406c3c717d8ee2b4021a373eacc32976bbfb68cb17b25b5cd3e73727e":
        "internal cross-symbol work name prefix (class 6)",
}
BANNED_TWO_SEG_HYPHEN_PREFIXES: dict[str, str] = {
    "bec3b17b448b7fc2265e60ee520cc0851b32bcc141a828a6bdb8c2107ecbb36c":
        "internal wave-9 tracking id prefix (classes 5, 6)",
    "c12a5b70e778da84c524a10f6adc6c1339f8b6122a8663fedc1ee02f48c0616d":
        "internal wave-2 tracking id prefix (class 6)",
}
BANNED_LETTER_SUFFIX_HYPHEN_PREFIXES: dict[str, str] = {
    "95db559a685be65fa3a1fc1f2407ff20618798d6cf0237c3c05cb878e4fc4f93":
        "internal single-letter tail work name prefix (class 6)",
}
BANNED_BRANCH_PREFIXES: dict[str, str] = {
    "bf93d5af4c21941591132080775a8a9c6e375ee371fde5e061c3a554af86a6ff":
        "internal codegen branch name prefix (class 6)",
}


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _iter_python_comment_lines(path: Path, text: str) -> list[tuple[int, str]]:
    """Return ``(1-based line number, text)`` for Python comments and docstrings."""
    lines = text.splitlines()
    entries: list[tuple[int, str]] = []
    docstring_lines: set[int] = set()

    tree = ast.parse(text, filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_node = node.body[0]
                start = doc_node.lineno
                end = doc_node.end_lineno or start
                for lineno in range(start, end + 1):
                    if 1 <= lineno <= len(lines) and lineno not in docstring_lines:
                        docstring_lines.add(lineno)
                        entries.append((lineno, lines[lineno - 1]))

    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            lineno = tok.start[0]
            if lineno not in docstring_lines:
                entries.append((lineno, tok.string))

    entries.sort(key=lambda item: item[0])
    return entries


def _check_line(line: str, *, include_command_bigrams: bool) -> list[str]:
    lower = line.lower()
    reasons: list[str] = []

    for match in _TMP_PREFIX_RE.finditer(lower):
        desc = BANNED_TMP_PREFIXES.get(_sha256(match.group(1)))
        if desc and desc not in reasons:
            reasons.append(desc)

    for match in _SLASH_BRANCH_RE.finditer(lower):
        desc = BANNED_BRANCH_PREFIXES.get(_sha256(match.group(1)))
        if desc and desc not in reasons:
            reasons.append(desc)

    tokens = _TOKEN_RE.findall(lower)
    for tok in tokens:
        desc = BANNED_EXACT_TOKENS.get(_sha256(tok))
        if desc:
            if desc not in reasons:
                reasons.append(desc)
            continue

        m_alnum = _ALPHA_NUM_PREFIX_RE.match(tok)
        if m_alnum:
            desc = BANNED_ALPHA_NUM_PREFIXES.get(_sha256(m_alnum.group(1)))
            if desc and desc not in reasons:
                reasons.append(desc)

        m_one = _ONE_SEG_HYPHEN_RE.match(tok)
        if m_one:
            desc = BANNED_ONE_SEG_HYPHEN_PREFIXES.get(_sha256(m_one.group(1)))
            if desc and desc not in reasons:
                reasons.append(desc)

        m_two = _TWO_SEG_HYPHEN_RE.match(tok)
        if m_two:
            desc = BANNED_TWO_SEG_HYPHEN_PREFIXES.get(_sha256(m_two.group(1)))
            if desc and desc not in reasons:
                reasons.append(desc)

        m_let = _LETTER_SUFFIX_HYPHEN_RE.match(tok)
        if m_let:
            desc = BANNED_LETTER_SUFFIX_HYPHEN_PREFIXES.get(_sha256(m_let.group(1)))
            if desc and desc not in reasons:
                reasons.append(desc)

    if include_command_bigrams:
        for i in range(len(tokens) - 1):
            desc = BANNED_COMMAND_BIGRAMS.get(_sha256(f"{tokens[i]} {tokens[i + 1]}"))
            if desc and desc not in reasons:
                reasons.append(desc)

    return reasons


def _iter_target_files(root: Path) -> list[Path]:
    files: list[Path] = []
    if not root.exists():
        return files
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if root.name == "tests" and path.suffix == ".pine":
            continue
        if root.name == "pineforge_codegen" and path.suffix != ".py":
            continue
        files.append(path)
    return files


def _scan_repo(repo_root: Path = REPO_ROOT) -> list[str]:
    offenders: list[str] = []
    for dirname in SCAN_DIRS:
        root = repo_root / dirname
        for path in _iter_target_files(root):
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(repo_root).as_posix()
            if dirname == "pineforge_codegen":
                line_iter = _iter_python_comment_lines(path, text)
                include_cmd = True
            elif dirname == "docs":
                line_iter = list(enumerate(text.splitlines(), start=1))
                include_cmd = True
            else:
                line_iter = list(enumerate(text.splitlines(), start=1))
                include_cmd = False
            for lineno, line_text in line_iter:
                reasons = _check_line(line_text, include_command_bigrams=include_cmd)
                if reasons:
                    offenders.append(f"{rel}:{lineno}: {', '.join(reasons)}")
    return offenders


def test_public_text_has_no_internal_names() -> None:
    offenders = _scan_repo(REPO_ROOT)
    assert not offenders, (
        "Internal names found in public tests, source comments or docs:\n"
        + "\n".join(offenders)
    )


def test_product_code_non_comment_lines_are_not_scanned(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""module doc"""\n'
        'VALUE = "code-token"\n'
        'def fn():\n'
        '    """fn doc"""\n'
        '    return VALUE  # trailing comment\n',
        encoding="utf-8",
    )
    extracted = _iter_python_comment_lines(sample, sample.read_text(encoding="utf-8"))
    assert extracted == [
        (1, '"""module doc"""'),
        (4, '    """fn doc"""'),
        (5, "# trailing comment"),
    ]


def test_hashed_pine_sources_are_skipped(tmp_path: Path) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "probe.pine").write_text("// hashed fixture\n", encoding="utf-8")
    (tests_dir / "README.md").write_text("# Fixture\n", encoding="utf-8")
    found = [p.name for p in _iter_target_files(tests_dir)]
    assert found == ["README.md"]
