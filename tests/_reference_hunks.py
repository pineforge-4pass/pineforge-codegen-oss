"""Exact C++ that a later rule changed, written into an earlier generator's output.

The earlier generators run at test time, so their text can't be pinned again.
Only the earlier text is edited; the output under test is compared as it is.
"""

# Missing numbers: an array sum adds only present numbers.
SUM_A = (
    "(a.empty()?na<double>():std::accumulate(a.begin(),a.end(),0.0))",
    "[&](){ double _pf_sum=0.0; size_t _pf_n=0; "
    "for(size_t _pf_i=0;_pf_i<a.size();++_pf_i){ auto _pf_value=a[_pf_i]; "
    "if(is_na(_pf_value)) continue; _pf_sum+=_pf_value; ++_pf_n; } "
    "if(!_pf_n) return na<double>(); return _pf_sum; }()",
)
SUM_B = (
    "(b.empty()?na<double>():std::accumulate(b.begin(),b.end(),0.0))",
    "[&](){ double _pf_sum=0.0; size_t _pf_n=0; "
    "for(size_t _pf_i=0;_pf_i<b.size();++_pf_i){ auto _pf_value=b[_pf_i]; "
    "if(is_na(_pf_value)) continue; _pf_sum+=_pf_value; ++_pf_n; } "
    "if(!_pf_n) return na<double>(); return _pf_sum; }()",
)

# Missing numbers: a search never finds a missing element or a missing needle.
INCLUDES_A_1 = (
    "(std::find(a.begin(), a.end(), 1) != a.end())",
    "([&](const auto& _pf_needle){ auto _pf_missing=[](const auto& _pf_value){ "
    "if constexpr(std::is_signed_v<std::decay_t<decltype(_pf_value)>>) "
    "return is_na(_pf_value); else return false; }; "
    "if(_pf_missing(_pf_needle)) return -1.0; const size_t _pf_size=a.size(); "
    "for(size_t _pf_i=0;_pf_i<_pf_size;++_pf_i){ "
    "const size_t _pf_pos=_pf_i; const auto& _pf_item=a[_pf_pos]; "
    "if(!_pf_missing(_pf_item) && _pf_item==_pf_needle) return (double)_pf_pos; "
    "} return -1.0; }((1))>=0)",
)

# Missing numbers: covariance counts only pairs with both numbers present.
COVARIANCE_AA = (
    "int __pf_n=std::min(aa.size(),__pf_b.size()); if(__pf_n<=0) return na<double>(); "
    "double __pf_ma=0,__pf_mb=0; for(int __pf_i=0;__pf_i<__pf_n;__pf_i++){"
    "__pf_ma+=aa[__pf_i];__pf_mb+=__pf_b[__pf_i];} __pf_ma/=__pf_n;__pf_mb/=__pf_n; "
    "double __pf_c=0; for(int __pf_i=0;__pf_i<__pf_n;__pf_i++)"
    "__pf_c+=(aa[__pf_i]-__pf_ma)*(__pf_b[__pf_i]-__pf_mb); ",
    "int __pf_n=0; double __pf_ma=0,__pf_mb=0; "
    "for(size_t _pf_i=0;_pf_i<std::min(aa.size(),__pf_b.size());++_pf_i){ "
    "auto _pf_value=aa[_pf_i]; auto _pf_peer=__pf_b[_pf_i]; "
    "if(is_na(_pf_value)||is_na(_pf_peer)) continue; "
    "__pf_ma+=_pf_value; __pf_mb+=_pf_peer; ++__pf_n; } "
    "if(!__pf_n) return na<double>(); __pf_ma/=__pf_n;__pf_mb/=__pf_n; "
    "double __pf_c=0; "
    "for(size_t _pf_i=0;_pf_i<std::min(aa.size(),__pf_b.size());++_pf_i){ "
    "auto _pf_value=aa[_pf_i]; auto _pf_peer=__pf_b[_pf_i]; "
    "if(is_na(_pf_value)||is_na(_pf_peer)) continue; "
    "__pf_c+=(_pf_value-__pf_ma)*(_pf_peer-__pf_mb); } ",
)

# str.format: an argument number of 10000 or more stops the run.
FORMAT_INDEX = (
    "            const size_t _pf_value = static_cast<size_t>(_pf_digit - '0');\n"
    "            if (index > (std::numeric_limits<size_t>::max() - _pf_value) / 10) {\n"
    "                _PF_STRING_STOP(\"format_index_overflow\", \"stoul\");\n"
    "            }\n"
    "            index = index * 10 + _pf_value;\n"
    "        }\n",
    "            index = index * 10 + static_cast<size_t>(_pf_digit - '0');\n"
    "            // An argument number is a 32-bit integer.\n"
    "            if (index > static_cast<size_t>(std::numeric_limits<int>::max())) {\n"
    "                _PF_STRING_STOP(\"format_index_overflow\",\n"
    "                                (\"can't parse argument number: \" + index_text).c_str());\n"
    "            }\n"
    "        }\n"
    "        // Below this limit a number without its argument stays as text.\n"
    "        if (index >= 10000) {\n"
    "            _PF_STRING_STOP(\"format_index_overflow\",\n"
    "                            (std::to_string(index)\n"
    "                             + \" exceeds the ArgumentIndex implementation limit\").c_str());\n"
    "        }\n",
)


def with_hunk(reference: str, hunk: tuple[str, str], count: int) -> str:
    """Replace one exact old text, which must occur exactly ``count`` times."""
    old, new = hunk
    found = reference.count(old)
    assert found == count, f"NOT COMPARED: expected {count} earlier fragments, found {found}: {old}"
    assert new not in reference, f"NOT COMPARED: the earlier text already has {new}"
    return reference.replace(old, new)
