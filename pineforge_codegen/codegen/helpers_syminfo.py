"""Syminfo derivation helpers for PineForge codegen.

Emits C++ inline helper functions for syminfo fields that can be derived
at codegen/runtime from the existing SymInfo struct without requiring
engine changes:

- ``_pf_derive_main_tickerid`` is retained only for byte compatibility of
  the shared preamble. Pine reads the chart ID from SymInfo (see tables.py).
- ``_pf_derive_country(tickerid)``         — lookup country by exchange prefix
  e.g., ``"NASDAQ:AAPL"`` → ``"US"``, ``"LSE:BP"`` → ``"GB"`` (ISO 3166-1)

These are emitted as ``static inline`` free functions before the
``GeneratedStrategy`` class definition. They depend only on ``<string>``
and ``<regex>`` (both already pulled in by the standard includes block).
"""


class ChartSymbol(str):
    """A SymInfo expression that identifies the chart at request setup."""


# Prefix → country lookup table used for ``syminfo.country`` derivation.
# Mirrors Pine v6 semantics best-effort; not an exhaustive list. All values
# MUST be ISO 3166-1 alpha-2 codes (Pine returns ISO codes: LSE → "GB", not
# "UK"). Prefixes with no single ISO country (pan-European EURONEXT, global
# crypto venues BINANCE/KRAKEN/BYBIT/OKX/BITMEX/DERIBIT) are intentionally
# absent — the helper returns na<std::string>() for them, matching TV's na
# for symbols without a listing country.
PREFIX_TO_COUNTRY: dict[str, str] = {
    "NASDAQ": "US",
    "NYSE": "US",
    "NYMEX": "US",
    "AMEX": "US",
    "ARCA": "US",
    "CBOE": "US",
    "CME": "US",
    "CME_MINI": "US",
    "CBOT": "US",
    "COMEX": "US",
    "OTC": "US",
    "LSE": "GB",
    "AQUIS": "GB",
    "TSE": "JP",
    "OSE": "JP",
    "HKEX": "HK",
    "SGX": "SG",
    "ASX": "AU",
    "XETRA": "DE",
    "BSE": "IN",
    "NSE": "IN",
    "COINBASE": "US",
    "UPBIT": "KR",
    "KRX": "KR",
    "KOSPI": "KR",
    "SSE": "CN",
    "SZSE": "CN",
    "JSE": "ZA",
    "BMF": "BR",
    "BMFBOVESPA": "BR",
    "B3": "BR",
    "MOEX": "RU",
    "TSX": "CA",
    "VENTURE": "CA",
    "SIX": "CH",
}

# ---------------------------------------------------------------------------
# C++ code generation
# ---------------------------------------------------------------------------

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


def _build_country_lookup_cpp() -> str:
    """Build the C++ prefix-to-country lookup table from PREFIX_TO_COUNTRY."""
    entries = []
    for prefix, country in sorted(PREFIX_TO_COUNTRY.items()):
        entries.append(f'        {{"{prefix}", "{country}"}}')
    table = ",\n".join(entries)
    return (
        "static inline std::string _pf_derive_country(const std::string& tickerid) {\n"
        "    // Lookup country by exchange prefix (text before ':').\n"
        "    std::size_t colon = tickerid.find(':');\n"
        "    std::string prefix = (colon == std::string::npos)\n"
        "        ? tickerid : tickerid.substr(0, colon);\n"
        "    static const std::unordered_map<std::string, std::string> _tbl = {\n"
        f"{table}\n"
        "    };\n"
        "    auto it = _tbl.find(prefix);\n"
        '    return (it != _tbl.end()) ? it->second : na<std::string>();\n'
        "}\n"
    )


def emit_syminfo_helpers() -> list[str]:
    """Return list of C++ lines for the syminfo derivation helper functions.

    Call this from ``_emit_includes`` (after the ``using namespace pineforge;``
    line) to inject the helpers before the ``GeneratedStrategy`` class.
    """
    lines: list[str] = []
    lines.append("// --- syminfo derivation helpers (PineForge G2) ---")
    for cpp_line in _MAIN_TICKERID_CPP.splitlines():
        lines.append(cpp_line)
    lines.append("")
    for cpp_line in _build_country_lookup_cpp().splitlines():
        lines.append(cpp_line)
    lines.append("// --- end syminfo derivation helpers ---")
    lines.append("")
    return lines
