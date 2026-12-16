"""Derive the symbol prefix and main ticker ID from the ticker ID.

The run supplies ``syminfo.country`` through ``SymInfo::country``.
An empty field represents a missing country.

``_pf_derive_main_tickerid`` retains the old active-symbol calculation
for requests on charts whose ticker ID carries data modifiers.
"""


class ChartSymbol(str):
    """A SymInfo expression that identifies the chart at request setup."""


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


REQUEST_MAIN_TICKERID_CPP = r"""
static inline std::string _pf_derive_main_tickerid(const std::string& _pf_chart,
                                                   const std::string& _pf_active) {
    // An extended ID wraps the symbol in an object. A second field carries
    // modifier data. Skip quoted keys and values, including escaped quotes.
    if (_pf_chart.empty() || _pf_chart.front() != '=') return _pf_chart;
    const auto _pf_open = _pf_chart.find_first_not_of(" \t\r\n", 1);
    if (_pf_open == std::string::npos || _pf_chart[_pf_open] != '{'
        || _pf_chart[_pf_chart.find_last_not_of(" \t\r\n")] != '}') return _pf_chart;
    std::size_t _pf_fields = 0;
    for (auto _pf_i = _pf_open + 1; _pf_i < _pf_chart.size(); ++_pf_i) {
        if (_pf_chart[_pf_i] == ':' && ++_pf_fields > 1)
            return _pf_derive_main_tickerid(_pf_active);
        if (_pf_chart[_pf_i] != '"') continue;
        while (++_pf_i < _pf_chart.size() && _pf_chart[_pf_i] != '"') {
            if (_pf_chart[_pf_i] == '\\') ++_pf_i;
        }
    }
    return _pf_chart;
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
