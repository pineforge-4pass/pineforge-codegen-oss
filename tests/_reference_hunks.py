"""Exact C++ that a later rule changed, written into an earlier generator's output.

The earlier generators run at test time, so their text can't be pinned again.
Only the earlier text is edited; the output under test is compared as it is.
"""

import re

# An array sum adds only present numbers and clears a total close to zero.
SUM_A = (
    "(a.empty()?na<double>():std::accumulate(a.begin(),a.end(),0.0))",
    "[&](){ double _pf_sum=0.0; size_t _pf_n=0; "
    "for(size_t _pf_i=0;_pf_i<a.size();++_pf_i){ auto _pf_value=a[_pf_i]; "
    "if(is_na(_pf_value)) continue; _pf_sum+=_pf_value; "
    "if(std::fabs(_pf_sum)<=1e-10) _pf_sum=0; ++_pf_n; } "
    "if(!_pf_n) return na<double>(); return _pf_sum; }()",
)
SUM_B = (
    "(b.empty()?na<double>():std::accumulate(b.begin(),b.end(),0.0))",
    "[&](){ double _pf_sum=0.0; size_t _pf_n=0; "
    "for(size_t _pf_i=0;_pf_i<b.size();++_pf_i){ auto _pf_value=b[_pf_i]; "
    "if(is_na(_pf_value)) continue; _pf_sum+=_pf_value; "
    "if(std::fabs(_pf_sum)<=1e-10) _pf_sum=0; ++_pf_n; } "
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

# every() asks first whether the array has elements: without one it is false.
EVERY_A = (
    "std::all_of(a.begin(),a.end(),[](auto _pf_raw){ "
    "using _pf_val_t=typename std::decay_t<decltype(a)>::value_type; _pf_val_t v=_pf_raw; "
    "if constexpr(std::is_same_v<_pf_val_t,bool>) return v; "
    "else return !is_na(v) && v!=0; })",
    "(!a.empty()&&std::all_of(a.begin(),a.end(),[](auto _pf_raw){ "
    "using _pf_val_t=typename std::decay_t<decltype(a)>::value_type; _pf_val_t v=_pf_raw; "
    "if constexpr(std::is_same_v<_pf_val_t,bool>) return v; "
    "else return !is_na(v) && v!=0; }))",
)

# Covariance counts only pairs with both numbers present and clears a total
# close to zero.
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
    "__pf_c+=(_pf_value-__pf_ma)*(_pf_peer-__pf_mb); "
    "if(std::fabs(__pf_c)<=1e-10) __pf_c=0; } ",
)

# "The scale sets the number of decimal places": pineforge/str_utils.hpp, "mintick".
PRICE_TEXT = (
    'std::string("mintick"), syminfo_mintick_)',
    'std::string("mintick"), syminfo_mintick_, true, get_syminfo_metadata("pricescale"))',
)


def with_hunk(reference: str, hunk: tuple[str, str], count: int) -> str:
    """Replace one exact old text, which must occur exactly ``count`` times."""
    old, new = hunk
    found = reference.count(old)
    assert found == count, f"NOT COMPARED: expected {count} earlier fragments, found {found}: {old}"
    assert new not in reference, f"NOT COMPARED: the earlier text already has {new}"
    return reference.replace(old, new)


def with_the_engines_session_flag(reference: str, reads: int) -> str:
    """Take out the session test that the earlier text had for a run without a timeframe,
    with its ``reads`` uses.

    The engine answers for every bar now, in such a run too
    (tests/test_e2e_session_ismarket.py, one bar without a timeframe).
    """
    reference, found = re.subn(
        r"\nstruct _PFSessionMarket \{\n.*?\n\};\n\n", "", reference, flags=re.S)
    assert found == 1, f"NOT COMPARED: expected 1 earlier session test, found {found}"
    for part, count, today in (
        ("    mutable _PFSessionMarket _pf_session_market_;\n", 1, ""),
        ("(script_tf_.empty() ? _pf_session_market_(syminfo_.session, syminfo_.timezone, "
         "script_tf_, current_bar_.timestamp) : session_ismarket_)", reads, "session_ismarket_"),
        ('\\"pine_session_ismarket\\",', 1, ""),
        ('\\"script_tf_\\",', 1, ""),
    ):
        found = reference.count(part)
        assert found == count, f"NOT COMPARED: expected {count} earlier fragments, found {found}: {part}"
        reference = reference.replace(part, today)
    return reference


def with_host_read(reference: str, name: str) -> str:
    """Name one more host member in the receipt's sorted list."""
    lists = re.findall(r'\\"host_reads\\":\[([^\]]*)\]', reference)
    assert len(lists) == 1, f"NOT COMPARED: expected 1 list of host reads, found {len(lists)}"
    names = re.findall(r'\\"(\w+)\\"', lists[0])
    assert name not in names, f"NOT COMPARED: the earlier list already has {name}"
    more = ",".join(f'\\"{each}\\"' for each in sorted([*names, name]))
    return with_hunk(reference, (lists[0], more), 1)
