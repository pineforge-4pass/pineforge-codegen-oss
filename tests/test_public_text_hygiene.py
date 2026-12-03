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
- ``gate/``: all UTF-8 text files.
- ``scripts/``: all UTF-8 text files.

Each contiguous run of parts separated by ``-`` or ``_`` is also checked
against the exact token and prefix tables, unless the token or its qualified
form is explicitly allowed by digest.
Kept names skip prefix checks on the whole token and its runs.
"""

from __future__ import annotations

import ast
import hashlib
import io
import re
import tokenize
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("tests", "pineforge_codegen", "docs", "gate", "scripts")
SKIP_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache"})

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")
_COMPOUND_SEP_RE = re.compile(r"[-_]+")
_QUALIFIED_TOKEN_RE = re.compile(
    r"[a-z0-9_-]+(?:\[[a-z0-9_-]+\]|/[a-z0-9_-]+)(?![/\[])"
)
_TMP_PREFIX_RE = re.compile(r"/tmp/([a-z0-9_]+-|[a-z]+_[0-9]+(?![a-z0-9_.-]))")
_ALPHA_NUM_PREFIX_RE = re.compile(r"^([a-z]+)[0-9]+[a-z]?$")
_ONE_SEG_HYPHEN_RE = re.compile(r"^([a-z0-9]+-)")
_TWO_SEG_HYPHEN_RE = re.compile(r"^([a-z0-9]+-[a-z0-9]+-)")
_LETTER_SUFFIX_HYPHEN_RE = re.compile(r"^([a-z]+-)[a-z]$")
_LEADING_SEGMENT_RE = re.compile(r"([a-z]+[0-9]+)[a-z][a-z0-9]*")
_SLASH_BRANCH_RE = re.compile(r"(?<![a-z0-9_-])([a-z0-9_-]+/)[a-z0-9_-]+")

# SHA-256 digests of exact tokens (lower-cased or exact-case): digest -> neutral description.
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
    "77bbd7d3fca4abb95dbbc63fb46dd5aad58d050f9f6fcfa60473d5e480d7f92e":
        "internal engine work label (class 6)",
    "eb83f6c0045c87472b9c067ede5313587484e9fb43e107b6b97480027a08b70f":
        "internal engine work label segment (class 6)",
    "5428a09db9c9eebb52e341322d05b35cfb9644f59f80275fd5bfd44577fc4523":
        "private workflow repository name (F11)",
    "dda8954f50a923511598cf493f268527e14acffd39bf0b9b6320ddc01fc4e16f":
        "private application repository name (F11)",
    "088d576e4ee56f36a1115b4602f3a6889ce08e2d4c164630229035c0c7e78382":
        "private probe-requests repository name (F11)",
    "db5dc0c48fb8fb7ebffdc93645e5b5ed3962e73d592f3ea386210620ea7e028f":
        "unused fixture metadata key (F1)",
}

# SHA-256 digests of lower-cased allowed compound or qualified tokens: digest -> one-line reason.
ALLOWED_COMPOUND_TOKENS: dict[str, str] = {
    "204df94d45db0b9f561032467ad9bdae211cf1d07edd90bde79937141682c323":
        "GitHub App bot actor identity required by workflow admission and promotion tests",
    "4169501ce094d2c3a573152bee7901cf4c16a875f1f94e5afc20cdfa43728635":
        "runtime manifest schemaVersion identifier enforced by the library and request loaders",
    "c7b83843193d632d8f344bf76b43fee9b5d5b7a7edc26a6454c10f0c04fc9319":
        "GitHub Actions secret name the workflow tests read; a name, never a value",
    "5709b7edd1379dcd4ff8d92b5302e9d4a3b9920da9846670968d9cbbc19cab3d":
        "GitHub Actions secret name the workflow tests read; a name, never a value",
}

# SHA-256 digests of lower-cased prefixes under /tmp/<prefix> (class 1).
BANNED_TMP_PREFIXES: dict[str, str] = {
    "ffc6af8c245de806fa5cd6aefb681f64b9ec3f8e5cd1f673849af9dc2062c1b0":
        "internal job scratch path under system temp directory (class 1)",
}
DEFAULT_TMP_PREFIX_REASON = "scratch path under system temp directory (class 1)"

# SHA-256 digests of lower-cased two-token commands in tests, source comments and docs (class 4).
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

BANNED_LEADING_SEGMENTS: dict[str, str] = {
    "eb83f6c0045c87472b9c067ede5313587484e9fb43e107b6b97480027a08b70f":
        "internal engine work label segment (class 6)",
}

KEPT_NAMES: dict[str, str] = {
    "_tail_e_tapes": "kept test file name tests/_tail_e_tapes.py",
    "array_ref_args": "kept test file name tests/fixtures/tail_f_tv/array_ref_args.pine",
    "array_ref_fresh": "kept test file name tests/fixtures/tail_f_tv/array_ref_fresh.pine",
    "barmerge_values": "kept test file name tests/fixtures/tail_f_tv/barmerge_values.pine",
    "block_local_types": "kept test file name tests/fixtures/tail_f_tv/block_local_types.pine",
    "cgint6_compositions": "kept test file name tests/fixtures/cgint6_tv/cgint6_compositions.pine",
    "cgint6_const_transp": "kept test file name tests/fixtures/cgint6_tv/cgint6_const_transp.pine",
    "cgint6_tv": "spells kept fixture dir tests/fixtures/cgint6_tv",
    "cgint6_var_source": "kept test file name tests/fixtures/cgint6_tv/cgint6_var_source.pine",
    "cgint7_int_products": "kept test file name tests/fixtures/cgint7_tv/cgint7_int_products.pine",
    "cgint7_lazy": "kept test file name tests/fixtures/cgint7_tv/cgint7_lazy.pine",
    "cgint7_loop_products": "kept test file name tests/fixtures/cgint7_tv/cgint7_loop_products.pine",
    "cgint7_tv": "spells kept fixture dir tests/fixtures/cgint7_tv",
    "int_product": "kept test file name tests/fixtures/tail_f_tv/int_product.pine",
    "overload_qualifiers": "kept test file name tests/fixtures/tail_f_tv/overload_qualifiers.pine",
    "pf-tadyn-cg-scoping-and-request-security-copies":
        "fixture metrics strategy value tests/fixtures/ta_dynamic_length/scoping_copies/metrics.json",
    "pf-tadyn-cg-series-extremes":
        "fixture metrics strategy value tests/fixtures/ta_dynamic_length/series_extremes/metrics.json",
    "pf-tadyn-cg-simple-length":
        "fixture metrics strategy value tests/fixtures/ta_dynamic_length/simple_length/metrics.json",
    "pf-tadyn-cg-simple-window":
        "fixture metrics strategy value tests/fixtures/ta_dynamic_length/simple_window/metrics.json",
    "pf-tadyn-cg-supertrend-factor":
        "fixture metrics strategy value tests/fixtures/ta_dynamic_length/supertrend_factor/metrics.json",
    "tail_a_tv": "spells kept fixture dir tests/fixtures/tail_a_tv",
    "tail_e_tv": "spells kept fixture dir tests/fixtures/tail_e_tv",
    "tail_f_tv": "spells kept fixture dir tests/fixtures/tail_f_tv",
    "te_time_bb_chart": "kept test file name tests/fixtures/tail_e_tv/te_time_bb_chart.pine",
    "te_time_bb_tf": "kept test file name tests/fixtures/tail_e_tv/te_time_bb_tf.pine",
    "test_e2e_cgint3_compositions": "kept test file name tests/test_e2e_cgint3_compositions.py",
    "test_e2e_cgint4_compositions": "kept test file name tests/test_e2e_cgint4_compositions.py",
    "test_e2e_cgint5_compositions": "kept test file name tests/test_e2e_cgint5_compositions.py",
    "test_e2e_cgint6_compositions": "kept test file name tests/test_e2e_cgint6_compositions.py",
    "test_e2e_cgint7_compositions": "kept test file name tests/test_e2e_cgint7_compositions.py",
    "test_e2e_tail_f_tapes": "kept test file name tests/test_e2e_tail_f_tapes.py",
    "test_tail_f_rules": "kept test file name tests/test_tail_f_rules.py",
    "xa_watchlist": "kept test file name tests/fixtures/xsym_tv/xa_watchlist.pine",
    "xc_v5_lib": "kept test file name tests/fixtures/xsym_lib_tv/xc_v5_lib.pine",
    "xsym_a2_tv": "spells kept fixture dir tests/fixtures/xsym_a2_tv",
    "xsym_lib_tv": "spells kept fixture dir tests/fixtures/xsym_lib_tv",
    "xsym_tv": "spells kept fixture dir tests/fixtures/xsym_tv",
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


def _is_allowed_token(line: str, start: int, tok: str) -> bool:
    if _sha256(tok) in ALLOWED_COMPOUND_TOKENS:
        return True
    m_qual = _QUALIFIED_TOKEN_RE.match(line[start:].lower())
    if m_qual and _sha256(m_qual.group(0)) in ALLOWED_COMPOUND_TOKENS:
        return True
    return False


def _check_token_prefixes(tok: str, reasons: list[str]) -> None:
    for matcher, table in (
        (_ALPHA_NUM_PREFIX_RE, BANNED_ALPHA_NUM_PREFIXES),
        (_ONE_SEG_HYPHEN_RE, BANNED_ONE_SEG_HYPHEN_PREFIXES),
        (_TWO_SEG_HYPHEN_RE, BANNED_TWO_SEG_HYPHEN_PREFIXES),
        (_LETTER_SUFFIX_HYPHEN_RE, BANNED_LETTER_SUFFIX_HYPHEN_PREFIXES),
    ):
        match = matcher.match(tok)
        if match:
            desc = table.get(_sha256(match.group(1)))
            if desc and desc not in reasons:
                reasons.append(desc)


def _check_subtoken_runs(
    tok: str, reasons: list[str], *, check_prefixes: bool
) -> None:
    if "-" not in tok and "_" not in tok:
        return
    parts = [part for part in _COMPOUND_SEP_RE.split(tok) if part]
    n = len(parts)
    for start in range(n):
        for end in range(start + 1, n + 1):
            candidate = "-".join(parts[start:end])
            desc = BANNED_EXACT_TOKENS.get(_sha256(candidate))
            if desc and desc not in reasons:
                reasons.append(desc)
            if check_prefixes:
                _check_token_prefixes(candidate, reasons)


def _check_line(line: str, *, include_command_bigrams: bool = True) -> list[str]:
    lower = line.lower()
    reasons: list[str] = []

    for match in _TMP_PREFIX_RE.finditer(lower):
        desc = BANNED_TMP_PREFIXES.get(_sha256(match.group(1)), DEFAULT_TMP_PREFIX_REASON)
        if desc not in reasons:
            reasons.append(desc)

    for match in _SLASH_BRANCH_RE.finditer(lower):
        desc = BANNED_BRANCH_PREFIXES.get(_sha256(match.group(1)))
        if desc and desc not in reasons:
            reasons.append(desc)

    token_matches = list(_TOKEN_RE.finditer(line))
    tokens = [m.group(0).lower() for m in token_matches]
    for match, tok in zip(token_matches, tokens):
        check_prefixes = tok not in KEPT_NAMES
        if check_prefixes and _is_allowed_token(line, match.start(), tok):
            continue

        raw_tok = match.group(0)
        desc = BANNED_EXACT_TOKENS.get(_sha256(tok)) or BANNED_EXACT_TOKENS.get(
            _sha256(raw_tok)
        )
        if desc:
            if desc not in reasons:
                reasons.append(desc)
            continue

        _check_subtoken_runs(tok, reasons, check_prefixes=check_prefixes)
        if check_prefixes:
            _check_token_prefixes(tok, reasons)
            leading = _LEADING_SEGMENT_RE.fullmatch(tok)
            if leading:
                desc = BANNED_LEADING_SEGMENTS.get(_sha256(leading.group(1)))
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
            rel = path.relative_to(repo_root).as_posix()
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if dirname == "pineforge_codegen":
                line_iter = _iter_python_comment_lines(path, text)
            else:
                line_iter = list(enumerate(text.splitlines(), start=1))
            for lineno, line_text in line_iter:
                reasons = _check_line(line_text, include_command_bigrams=True)
                if reasons:
                    offenders.append(f"{rel}:{lineno}: {', '.join(reasons)}")
    return offenders


def test_public_text_has_no_internal_names() -> None:
    offenders = _scan_repo(REPO_ROOT)
    assert not offenders, (
        "Internal names found in public tests, source comments, docs, gate or scripts:\n"
        + "\n".join(offenders)
    )


def test_check_line_reports_digested_exact_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        BANNED_EXACT_TOKENS, _sha256("sentinel-name"), "synthetic exact token"
    )
    assert _check_line(
        "note mentioning SENTINEL-NAME here", include_command_bigrams=True
    ) == ["synthetic exact token"]
    monkeypatch.setitem(
        BANNED_EXACT_TOKENS, _sha256("sentinelKeyName"), "synthetic exact-case key"
    )
    assert _check_line(
        '  "sentinelKeyName": "v1",', include_command_bigrams=True
    ) == ["synthetic exact-case key"]
    assert _check_line(
        '{"sentinelKeyName":"v1"}', include_command_bigrams=True
    ) == ["synthetic exact-case key"]
    assert _check_line("clean public note", include_command_bigrams=True) == []


def test_check_line_catches_hyphen_and_underscore_compounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        BANNED_EXACT_TOKENS, _sha256("sentinel-name"), "synthetic exact token"
    )
    assert _check_line(
        '"field": "sentinel-name-v1"', include_command_bigrams=True
    ) == ["synthetic exact token"]
    assert _check_line(
        "uses sentinel-name-based lowering", include_command_bigrams=True
    ) == ["synthetic exact token"]
    assert _check_line(
        "flag SENTINEL_NAME enabled", include_command_bigrams=True
    ) == ["synthetic exact token"]
    assert _check_line(
        "prefix_sentinel_name_suffix", include_command_bigrams=True
    ) == ["synthetic exact token"]


def test_allowed_compound_and_qualified_tokens_bypass_subtoken_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        BANNED_EXACT_TOKENS, _sha256("sentinel-name"), "synthetic exact token"
    )
    monkeypatch.setitem(
        ALLOWED_COMPOUND_TOKENS,
        _sha256("sentinel-name-allowed"),
        "synthetic compound allow",
    )
    monkeypatch.setitem(
        ALLOWED_COMPOUND_TOKENS,
        _sha256("sentinel-name[bot]"),
        "synthetic bot allow",
    )
    monkeypatch.setitem(
        ALLOWED_COMPOUND_TOKENS,
        _sha256("sentinel-name/v1"),
        "synthetic schema allow",
    )
    assert _check_line("sentinel-name-allowed", include_command_bigrams=True) == []
    assert _check_line("actor sentinel-name[bot]", include_command_bigrams=True) == []
    assert _check_line('schema "sentinel-name/v1"', include_command_bigrams=True) == []
    assert _check_line("sentinel-name-other", include_command_bigrams=True) == [
        "synthetic exact token"
    ]
    assert _check_line("sentinel-name/v2", include_command_bigrams=True) == [
        "synthetic exact token"
    ]
    assert _check_line("sentinel-name/v1/extra", include_command_bigrams=True) == [
        "synthetic exact token"
    ]


def test_command_bigrams_are_checked_under_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BANNED_COMMAND_BIGRAMS, _sha256("cmd probe"), "synthetic command bigram"
    )
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "README.md").write_text("run cmd probe here\n", encoding="utf-8")
    assert _scan_repo(tmp_path) == ["tests/README.md:1: synthetic command bigram"]


def test_gate_is_scanned_for_digested_banned_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BANNED_EXACT_TOKENS, _sha256("sentinel-name"), "synthetic exact token"
    )
    gate_dir = tmp_path / "gate"
    gate_dir.mkdir()
    (gate_dir / "glue.py").write_text(
        "# references sentinel-name here\n", encoding="utf-8"
    )
    assert _scan_repo(tmp_path) == ["gate/glue.py:1: synthetic exact token"]


def test_scripts_are_scanned_for_digested_banned_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        BANNED_EXACT_TOKENS, _sha256("sentinel-name"), "synthetic exact token"
    )
    monkeypatch.setitem(
        BANNED_COMMAND_BIGRAMS, _sha256("cmd probe"), "synthetic command bigram"
    )
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "tool.py").write_text(
        'VALUE = "sentinel-name"\n# run cmd probe here\n', encoding="utf-8"
    )
    assert _scan_repo(tmp_path) == [
        "scripts/tool.py:1: synthetic exact token",
        "scripts/tool.py:2: synthetic command bigram",
    ]


def test_tmp_scratch_prefix_matches_any_word_hyphen() -> None:
    sample = "export --out " + "/tmp" + "/sample-run1 --json"
    assert _check_line(sample, include_command_bigrams=True) == [
        DEFAULT_TMP_PREFIX_REASON
    ]
    other = "export --out " + "/tmp" + "/work_dir-123"
    assert _check_line(other, include_command_bigrams=True) == [
        DEFAULT_TMP_PREFIX_REASON
    ]
    assert _check_line("neutral <out-dir> path", include_command_bigrams=True) == []


def test_digest_tables_are_valid_sha256_hex() -> None:
    tables = (
        BANNED_EXACT_TOKENS,
        ALLOWED_COMPOUND_TOKENS,
        BANNED_TMP_PREFIXES,
        BANNED_COMMAND_BIGRAMS,
        BANNED_ALPHA_NUM_PREFIXES,
        BANNED_ONE_SEG_HYPHEN_PREFIXES,
        BANNED_TWO_SEG_HYPHEN_PREFIXES,
        BANNED_LETTER_SUFFIX_HYPHEN_PREFIXES,
        BANNED_BRANCH_PREFIXES,
    )
    for table in tables:
        assert table
        for digest, reason in table.items():
            assert re.fullmatch(r"[0-9a-f]{64}", digest), digest
            assert isinstance(reason, str) and reason.strip(), digest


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


@pytest.mark.parametrize(
    ("table", "prefix", "sample"),
    (
        pytest.param(
            BANNED_ALPHA_NUM_PREFIXES, "sample", "before_sample27_after",
            id="alphanumeric",
        ),
        pytest.param(
            BANNED_ONE_SEG_HYPHEN_PREFIXES, "sample-", "before-sample-value-after",
            id="one-segment",
        ),
        pytest.param(
            BANNED_TWO_SEG_HYPHEN_PREFIXES, "sample-row-", "before_sample_row_value_after",
            id="two-segment",
        ),
        pytest.param(
            BANNED_LETTER_SUFFIX_HYPHEN_PREFIXES, "sample-", "before-sample-k-after",
            id="letter-suffix",
        ),
    ),
)
def test_check_line_reports_prefix_inside_compound(
    table: dict[str, str], prefix: str, sample: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(table, _sha256(prefix), "synthetic prefix")
    assert _check_line(sample, include_command_bigrams=True) == ["synthetic prefix"]


@pytest.mark.parametrize(
    ("table", "prefix", "sample"),
    (
        pytest.param(BANNED_ALPHA_NUM_PREFIXES, "sample", "note about SAMPLE27",
                     id="alphanumeric"),
        pytest.param(BANNED_ONE_SEG_HYPHEN_PREFIXES, "sample-", "note about SAMPLE-value",
                     id="one-segment"),
        pytest.param(BANNED_TWO_SEG_HYPHEN_PREFIXES, "sample-row-", "note about SAMPLE-row-value",
                     id="two-segment"),
        pytest.param(BANNED_LETTER_SUFFIX_HYPHEN_PREFIXES, "sample-", "note about SAMPLE-k",
                     id="letter-suffix"),
        pytest.param(BANNED_BRANCH_PREFIXES, "sample/", "note about SAMPLE/detail",
                     id="branch"),
    ),
)
def test_check_line_reports_digested_prefix(
    table: dict[str, str], prefix: str, sample: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(table, _sha256(prefix), "synthetic prefix")
    assert _check_line(sample, include_command_bigrams=True) == ["synthetic prefix"]
    assert _check_line("clean public note", include_command_bigrams=True) == []


def test_prefixes_are_checked_in_test_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(BANNED_ALPHA_NUM_PREFIXES, _sha256("sample"), "synthetic prefix")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "README.md").write_text(
        "clean public note\nnote about SAMPLE27\n", encoding="utf-8"
    )
    assert _scan_repo(tmp_path) == ["tests/README.md:2: synthetic prefix"]


def test_tmp_scratch_prefix_matches_letters_underscore_digits() -> None:
    sample = "export --out " + "/tmp" + "/sample_27/result.json"
    assert _check_line(sample, include_command_bigrams=True) == [
        DEFAULT_TMP_PREFIX_REASON
    ]
    other = "export --out " + "/tmp" + "/sample_27.csv"
    assert _check_line(other, include_command_bigrams=True) == []


def test_kept_name_skips_whole_and_run_prefixes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(globals(), "KEPT_NAMES", {"sample27-value": "fixture name"})
    monkeypatch.setitem(BANNED_ALPHA_NUM_PREFIXES, _sha256("sample"), "synthetic run prefix")
    monkeypatch.setitem(
        BANNED_ONE_SEG_HYPHEN_PREFIXES, _sha256("sample27-"), "synthetic token prefix"
    )
    assert _check_line("SAMPLE27-VALUE") == []


def test_kept_name_leaves_other_names_with_same_prefix_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(globals(), "KEPT_NAMES", {"sample_value": "fixture name"})
    monkeypatch.setitem(BANNED_ONE_SEG_HYPHEN_PREFIXES, _sha256("sample-"), "synthetic prefix")
    assert _check_line("sample_value") == []
    assert _check_line("sample_other") == ["synthetic prefix"]


def test_kept_name_still_reports_exact_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(globals(), "KEPT_NAMES", {"sample_value": "fixture name"})
    monkeypatch.setitem(BANNED_ONE_SEG_HYPHEN_PREFIXES, _sha256("sample-"), "synthetic prefix")
    monkeypatch.setitem(BANNED_EXACT_TOKENS, _sha256("sample-value"), "synthetic exact run")
    assert _check_line("sample_value") == ["synthetic exact run"]
    monkeypatch.setitem(BANNED_EXACT_TOKENS, _sha256("sample_value"), "synthetic exact token")
    assert _check_line("sample_value") == ["synthetic exact token"]


def test_kept_name_does_not_allow_longer_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(globals(), "KEPT_NAMES", {"sample27": "fixture name"})
    monkeypatch.setitem(BANNED_ALPHA_NUM_PREFIXES, _sha256("sample"), "synthetic prefix")
    assert _check_line("sample27") == []
    assert _check_line("sample27_more") == ["synthetic prefix"]


def test_check_line_reports_leading_segment_in_whole_identifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        globals(), "BANNED_LEADING_SEGMENTS", {_sha256("sample27"): "synthetic leading segment"}
    )
    assert _check_line("SAMPLE27Value2") == ["synthetic leading segment"]
    assert _check_line("othersample27value2") == []
    assert _check_line("sample27value2_part") == []
