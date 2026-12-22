"""A matrix function takes the result of a call as its matrix.

``matrix.det(make())`` reads the matrix that ``make()`` returns, and the call
runs once, as it does for a matrix that was given a name first.
"""

import pytest

from pineforge_codegen import transpile
from tests._compile import run_emitted_tu


HEADER = '//@version=6\nstrategy("matrix of a call")\n'

# The matrix [[4, 1], [1, 3]].
MAKE = ("make() =>\n"
        "    m = matrix.new<float>(2, 2, 1.0)\n"
        "    matrix.set(m, 0, 0, 4.0)\n"
        "    matrix.set(m, 1, 1, 3.0)\n"
        "    m\n")

# Three 15-minute bars.
DRIVER = r'''
#include <iostream>
int main() {
    GeneratedStrategy strategy;
    pineforge::Bar bars[] = {
        {100.0, 104.0, 99.0, 101.0, 10.0, 1743466500000LL},
        {101.0, 105.0, 98.0, 102.0, 11.0, 1743467400000LL},
        {102.0, 106.0, 97.0, 103.0, 12.0, 1743468300000LL},
    };
    strategy.run(bars, 3, "15", "15");
    if (!strategy.last_error().empty()) {
        std::cerr << strategy.last_error();
        return 2;
    }
    std::cout << strategy.observed << '\n';
}
'''


def _observed(body):
    out = run_emitted_tu(transpile(HEADER + MAKE + body), DRIVER, opt="-O0",
                         label="matrix of a call")
    return out.strip()


@pytest.mark.parametrize("body, expected", [
    # The eigenvalues of a matrix add up to its trace, 4 + 3.
    pytest.param("observed = matrix.is_symmetric(make()) ? 1 : 0\n", "1",
                 id="is_symmetric"),
    pytest.param("observed = math.round(array.sum(matrix.eigenvalues(make())))\n", "7",
                 id="eigenvalues"),
    pytest.param("check() =>\n"
                 "    matrix.is_symmetric(make()) ? "
                 "math.round(array.sum(matrix.eigenvalues(make()))) : 0\n"
                 "observed = check()\n", "7", id="in a function"),
    # A requested function of several statements can't call matrix.set, so this
    # one has a single line: four ones, with the eigenvalues 0 and 2.
    pytest.param("ones() => matrix.new<float>(2, 2, 1.0)\n"
                 'observed = request.security(syminfo.tickerid, "15", '
                 "matrix.is_symmetric(ones()) ? "
                 "math.round(array.sum(matrix.eigenvalues(ones()))) : 0)\n", "2",
                 id="in a request"),
    # One push for each of the three bars: the call runs once.
    pytest.param("var calls = array.new<int>()\n"
                 "counted() =>\n"
                 "    array.push(calls, 1)\n"
                 "    m = matrix.new<float>(2, 2, 1.0)\n"
                 "    m\n"
                 "symmetric = matrix.is_symmetric(counted())\n"
                 "observed = array.size(calls) * 10 + (symmetric ? 1 : 0)\n", "31",
                 id="runs once"),
])
def test_a_matrix_function_reads_the_result_of_a_call(body, expected):
    assert _observed(body) == expected


# Every function that needs a float matrix, with the value it has here:
# det = 4 * 3 - 1 * 1 = 11; the elements are 4, 1, 1, 3; the inverse is
# [[3, -1], [-1, 4]] / 11, whose elements add up to 5 / 11; the square is
# [[17, 7], [7, 10]]; the Kronecker product adds up to 9 * 9.
EVERY_FUNCTION = [
    ("matrix.det(make()) * 100", 1100),
    ("matrix.trace(make())", 7),
    ("matrix.rank(make())", 2),
    ("matrix.avg(make()) * 100", 225),
    ("matrix.min(make())", 1),
    ("matrix.max(make())", 4),
    ("matrix.mode(make())", 1),
    ("array.sum(matrix.eigenvalues(make()))", 7),
    ("matrix.elements_count(matrix.eigenvectors(make()))", 4),
    ("matrix.sum(matrix.inv(make())) * 100", 45),
    ("matrix.sum(matrix.pinv(make())) * 100", 45),
    ("matrix.sum(matrix.diff(make(), make()))", 0),
    ("matrix.sum(matrix.mult(make(), make()))", 41),
    ("matrix.sum(matrix.pow(make(), 2))", 41),
    ("matrix.sum(matrix.kron(make(), make()))", 81),
    ("matrix.is_square(make()) ? 1 : 0", 1),
    ("matrix.is_identity(make()) ? 1 : 0", 0),
    ("matrix.is_diagonal(make()) ? 1 : 0", 0),
    ("matrix.is_antidiagonal(make()) ? 1 : 0", 0),
    ("matrix.is_symmetric(make()) ? 1 : 0", 1),
    ("matrix.is_antisymmetric(make()) ? 1 : 0", 0),
    ("matrix.is_triangular(make()) ? 1 : 0", 0),
    ("matrix.is_stochastic(make()) ? 1 : 0", 0),
    ("matrix.is_binary(make()) ? 1 : 0", 0),
    ("matrix.is_zero(make()) ? 1 : 0", 0),
]


def test_every_float_matrix_function_takes_a_call():
    body = "observed = " + ' + "," + '.join(
        f"str.tostring(math.round({expr}))" for expr, _ in EVERY_FUNCTION) + "\n"
    assert _observed(body) == ",".join(str(value) for _, value in EVERY_FUNCTION)


# Each method reads the matrix that the one before it returns. The inverse is
# [[3, -1], [-1, 4]] / 11 and the square [[17, 7], [7, 10]].
CHAINS = [
    ("make().inv().get(1, 1) * 1100", 400),
    ("make().transpose().copy().get(0, 1)", 1),
    ("make().mult(make()).row(0).sum()", 24),
    ("make().pow(2).col(1).get(1)", 10),
    ("make().inv().inv().eigenvalues().sum()", 7),
    ("(bar_index > 0 ? make() : make().inv()).inv().get(0, 1) * 1100", -100),
    ("make().inv().inv().corner()", 4),
    # A name keeps what the last method returns.
    ("kept.get(1, 1) * 1100", 400),
    ("first.get(0, 0)", 4),
    # The element keeps the type of the matrix: a missing int, and a text.
    ("na(matrix.new<int>(1, 2, na).transpose().get(1, 0)) ? 1 : 0", 1),
    ('str.length(matrix.new<string>(1, 2, "abc").transpose().get(1, 0))', 3),
]


def test_a_method_reads_the_matrix_another_method_returns():
    body = ("method corner(matrix<float> m) => m.get(0, 0)\n"
            "kept = make().inv()\n"
            "var first = make().inv().inv()\n"
            "observed = " + ' + "," + '.join(
                f"str.tostring(math.round({expr}))" for expr, _ in CHAINS) + "\n")
    assert _observed(body) == ",".join(str(value) for _, value in CHAINS)
