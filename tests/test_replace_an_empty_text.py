"""An empty text is found in front of every letter of a text and behind the last one.

``str.replace_all`` puts the new text at each of these finds, ``str.replace`` at the one with the
given number, and a number past the last find means the last one.
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu

# call -> the text that TradingView gives (recorded)
RECORDED = {
    'str.replace_all("abab", "", "")': "abab",
    'str.replace_all("abab", "", "x")': "xaxbxaxbx",
    'str.replace("abab", "", "x", 0)': "xabab",
    'str.replace("abab", "", "x", 1)': "axbab",
    'str.replace("abab", "", "x", 2)': "abxab",
    'str.replace("abab", "", "x", 3)': "abaxb",
    'str.replace("abab", "", "x", 4)': "ababx",
    'str.replace("abab", "", "x", 5)': "ababx",
    'str.replace("", "", "x", 0)': "x",
}
# Not asked of TradingView. A sign outside the basic plane is two letters here, as it is two of the
# parts that ``str.split`` with an empty separator gives there.
COUNTED_LIKE_THE_PARTS_OF_A_SPLIT = {
    'str.replace_all("", "", "x")': "x",
    'str.replace_all("é你", "", "-")': "-é-你-",
    'str.replace_all("a\U0001f600", "", "-")': "-a-\ud83d-\ude00-",
    'str.replace_all("a\U0001f600", "", "")': "a\U0001f600",
    'str.replace("a\U0001f600b", "", "-", 1)': "a-\U0001f600b",
    'str.replace("a\U0001f600b", "", "-", 2)': "a\ud83d-\ude00b",
    'str.replace("a\U0001f600b", "", "-", 3)': "a\U0001f600-b",
}
CALLS = [*RECORDED, *COUNTED_LIKE_THE_PARTS_OF_A_SPLIT]


@pytest.fixture(scope="module")
def printed() -> list[str]:
    """The bytes of each text, and the stops of two runs behind them."""
    script = '//@version=6\nstrategy("Empty text")\n'
    script += "".join(f"text{at} = {call}\n" for at, call in enumerate(CALLS))
    script += ('letters = input.int(8191, "Letters")\n'
               'units = str.length(str.replace_all("abab", "", str.repeat("x", letters)))\n')
    driver = r'''
#include <cstdio>
int main() {
    Bar bar{1.0, 1.0, 1.0, 1.0, 1.0, 0};
    GeneratedStrategy strategy;
    strategy.run(&bar, 1);
    for (const std::string& text : {@TEXTS@}) {
        for (const unsigned char byte : text) std::printf("%02x", byte);
        std::printf("\n");
    }
    std::printf("%d [%s]\n", static_cast<int>(strategy.units), strategy.last_error().c_str());
    GeneratedStrategy longer;
    strategy_set_input(&longer, "Letters", "8192");
    longer.run(&bar, 1);
    std::printf("[%s]\n", longer.last_error().c_str());
}
'''.replace("@TEXTS@", ", ".join(f"strategy.text{at}" for at in range(len(CALLS))))
    return run_emitted_tu(transpile(script), driver, opt="-O0", label="empty text").splitlines()


@pytest.mark.parametrize("texts", [RECORDED, COUNTED_LIKE_THE_PARTS_OF_A_SPLIT],
                         ids=["recorded", "counted-like-the-parts-of-a-split"])
def test_an_empty_text_is_found_beside_every_letter(printed: list[str], texts: dict[str, str]):
    given = {call: bytes.fromhex(line).decode("utf-8", "surrogatepass")
             for call, line in zip(CALLS, printed)}
    assert {call: given[call] for call in texts} == texts


def test_the_stop_counts_every_find(printed: list[str]):
    # Five finds: 4 + 5 * 8,191 = 40,959 and 4 + 5 * 8,192 = 40,964.
    assert printed[len(CALLS):] == [
        "40959 []", "[String is too long 40964, max allowed length is 40960.]"]
