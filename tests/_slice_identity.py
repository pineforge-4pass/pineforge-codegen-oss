"""Compare the C++ outside the two slice helpers."""

import re

from tests._legacy_cpp import legacy_tickerid_cpp
from tests._numeric_expected import prior_array_index_checks


def assert_slice_cpp(previous: str, current: str, *, book: bool) -> None:
    storage_start = "// --- end syminfo derivation helpers ---"
    if book:
        storage_end = "struct Book {"
        restore = "    static void restore(coordinator_type& value,"
        restore_tail = ("\n                        const snapshot_type& snapshot) {"
                        "\n        value.restore(snapshot);")
        next_type = "struct _PFCheckpointTraits<_PFUdtRecord_Book> {"
        next_prefix = "template <>\n"
    else:
        storage_end = "template <typename _PFValue>"
        restore = "        value = snapshot;"
        restore_tail = ""
        next_type = "class GeneratedStrategy : public pineforge::source::PineStrategyHost {"
        next_prefix = ""

    def parts(cpp, label):
        def span(marker, *, prefix="", suffix=""):
            matches = list(re.finditer("^" + re.escape(marker) + "$", cpp, re.MULTILINE))
            assert len(matches) == 1, (
                f"NOT COMPARED: {label} has {len(matches)} matches for {marker!r}, expected 1"
            )
            start = matches[0].start() - len(prefix)
            end = matches[0].end() + len(suffix)
            expected = prefix + marker + suffix
            assert cpp[start:end] == expected, (
                f"NOT COMPARED: {label} has {cpp[start:end]!r}, expected {expected!r}"
            )
            return start, end

        a = span(storage_start, suffix="\n\n")[1]
        b = span(storage_end, prefix="\n")[0]
        c = span(restore, suffix=restore_tail + "\n    }\n};\n\n")[1]
        d = span(next_type, prefix="\n" + next_prefix)[0]
        assert a < b < c < d, f"NOT COMPARED: {label} offsets {(a, b, c, d)}, expected increasing"
        return cpp[:a], cpp[a:b], cpp[b:c], cpp[c:d], cpp[d:]

    # Not in the reference: in a script that makes a window an index can name a place that
    # the window's array has lost.
    current = current.replace("_pf_slice_length(__pf_array)", "(int64_t)__pf_array.size()")
    current = current.replace(
        "_pf_slice_outside(__pf_array,__pf_raw_index,__pf_array_index,__pf_array_size)",
        "__pf_array_index<0||__pf_array_index>=__pf_array_size")
    old = parts(previous, "reference")
    # Derived, not measured: both range endpoints use the new index checks.
    new = parts(prior_array_index_checks(legacy_tickerid_cpp(current)), "current")
    for label, pieces in (("reference", old), ("current", new)):
        for name, block in zip(("storage", "checkpoint"), pieces[1::2]):
            assert block.strip(), f"NOT COMPARED: {label} {name} is {block!r}, expected C++"
    assert old[0] == new[0], "C++ before slice storage differs"
    assert old[2] == new[2], "C++ between slice storage and its checkpoint differs"
    assert old[4] == new[4], "C++ after the slice checkpoint differs"
