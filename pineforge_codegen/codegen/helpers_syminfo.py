"""Derive the symbol prefix and main ticker ID from the ticker ID.

The run supplies ``syminfo.country`` through ``SymInfo::country``.
An empty field represents a missing country.
"""

_MAIN_TICKERID_CPP = r"""
static inline std::string _pf_derive_prefix(const std::string& tickerid) {
    std::size_t colon = tickerid.find(':');
    return (colon == std::string::npos) ? tickerid : tickerid.substr(0, colon);
}

static inline std::string _pf_derive_main_tickerid(const std::string& tickerid) {
    // A numbered suffix needs both the final '!' and a nonempty base symbol.
    if (tickerid.empty() || tickerid.back() != '!') return tickerid;
    const auto bang = tickerid.size() - 1;
    auto end = bang;
    while (end && std::isdigit(static_cast<unsigned char>(tickerid[end - 1]))) --end;
    if (end == bang || end == 0 || tickerid[end - 1] == ':') return tickerid;
    return tickerid.substr(0, end);
}
""".strip()


def emit_syminfo_helpers() -> list[str]:
    """Return list of C++ lines for the syminfo derivation helper functions.

    Call this from ``_emit_includes`` (after the ``using namespace pineforge;``
    line) to inject the helpers before the ``GeneratedStrategy`` class.
    """
    lines: list[str] = []
    lines.append("// --- syminfo derivation helpers (PineForge G2) ---")
    lines.extend(_MAIN_TICKERID_CPP.splitlines())
    lines.append("// --- end syminfo derivation helpers ---")
    lines.append("")
    return lines
