"""The prefix and the ticker of a ticker ID, asked from the engine's reader.

The run supplies ``syminfo.country`` through ``SymInfo::country``.
An empty field represents a missing country.
"""


class ChartSymbol(str):
    """A SymInfo expression that identifies the chart at request setup."""


_PREFIX_CPP = r"""
// The parts of a ticker ID, as the engine reads it (pine_ticker_id.hpp).
static inline std::string _pf_derive_prefix(const std::string& tickerid) {
    return ::pineforge::source::ticker_id_prefix(tickerid);
}

static inline std::string _pf_derive_ticker(const std::string& tickerid) {
    return ::pineforge::source::ticker_id_ticker(tickerid);
}

// A symbol that is no text, such as a bare na, has neither.
template <typename _PFSymbol>
static inline std::string _pf_derive_prefix(const _PFSymbol&) { return std::string(); }

template <typename _PFSymbol>
static inline std::string _pf_derive_ticker(const _PFSymbol&) { return std::string(); }
""".strip()


def emit_syminfo_helpers() -> list[str]:
    """Return list of C++ lines for the syminfo derivation helper functions.

    Call this from ``_emit_includes`` (after the ``using namespace pineforge;``
    line) to inject the helpers before the ``GeneratedStrategy`` class.
    """
    lines: list[str] = []
    lines.append("// --- syminfo derivation helpers (PineForge G2) ---")
    lines.extend(_PREFIX_CPP.splitlines())
    lines.append("// --- end syminfo derivation helpers ---")
    lines.append("")
    return lines
