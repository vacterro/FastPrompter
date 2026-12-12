"""T-1558 — persisted integer settings cannot crash window startup.

RED: the packaged negative-control run recorded
``TypeError: '<' not supported between instances of 'int' and 'str'`` at the
``last_tab_idx`` comparison in ``main.py``. Settings are written with
``str()`` and profile JSON can arrive without the SQL load-time coercion.

GREEN: one shared ``coerce_int_setting`` is used at every unsafe comparison
or index site; a non-number resolves to the key's documented default.
"""

from __future__ import annotations

from fastprompter.core.state import coerce_int_setting


def test_coerces_numeric_forms():
    assert coerce_int_setting(3) == 3
    assert coerce_int_setting("3") == 3
    assert coerce_int_setting(" 12 ") == 12
    assert coerce_int_setting(3.9) == 3
    assert coerce_int_setting(True) == 1
    assert coerce_int_setting(-1) == -1


def test_non_numbers_use_the_default():
    for value in (None, "", "x", "3.9", [], {}, object()):
        assert coerce_int_setting(value) == 0
        assert coerce_int_setting(value, -1) == -1


def test_the_startup_expression_can_no_longer_raise_on_a_string():
    # The exact shape at main.py: max(0, min(index, count - 1)).
    assert max(0, min(coerce_int_setting("0"), 4)) == 0
    assert max(0, min(coerce_int_setting("2"), 4)) == 2
    assert max(0, min(coerce_int_setting("broken"), 4)) == 0
    assert max(0, min(coerce_int_setting(None), 4)) == 0
