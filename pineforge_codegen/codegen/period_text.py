"""The text of ``timeframe.period`` and ``timeframe.main_period`` in version 6.

TradingView, recorded on the chart and in requests: a single day, week or month
has its number, also when the unit was written alone. Every other period reads
as it was written. A function, because the text can stand inside ``decltype``.
"""

PERIOD_TEXT_NAME = "_pf_period_text"
PERIOD_TEXT_MARKER = "/* __PINEFORGE_PERIOD_TEXT__ */"


def period_text_cpp(name: str) -> str:
    return f"""static inline std::string {name}(const std::string& _pf_period) {{
    return _pf_period == "D" || _pf_period == "W" || _pf_period == "M"
        ? "1" + _pf_period : _pf_period;
}}"""
