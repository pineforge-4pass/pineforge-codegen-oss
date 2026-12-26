"""An order has no sizing kind of its own: TradingView's compiler refuses ``qty_type``.

"The "strategy.order" function does not have an argument with the name "qty_type"".
"""

from __future__ import annotations

import pytest

from pineforge_codegen import transpile
from pineforge_codegen.errors import CompileError


@pytest.mark.parametrize("function", ["entry", "order"])
@pytest.mark.parametrize("check_support", [True, False])
def test_an_order_takes_no_qty_type(function, check_support) -> None:
    source = ('//@version=6\nstrategy("T")\n'
              f'strategy.{function}("L", strategy.long, qty = 1, qty_type = strategy.cash)\n')
    with pytest.raises(CompileError) as refused:
        transpile(source, check_support=check_support)
    diagnostic, = refused.value.diagnostics
    assert diagnostic.code == "PF-E2027"
    assert diagnostic.message == f"strategy.{function}: unknown keyword argument 'qty_type'"
    assert diagnostic.location.line == 3
