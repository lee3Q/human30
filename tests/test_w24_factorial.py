import pytest

from research.w24.factorial import CELLS, METRICS, _effects


def test_factorial_main_effects_and_pair_interactions():
    cells = {}
    for cell in CELLS:
        a, b, c = map(int, cell)
        cells[cell] = dict.fromkeys(METRICS, 10 + 2 * a - b + 4 * a * b + 6 * a * c)
    effects = _effects(cells, ["a", "b", "c"])
    assert {key: row["settlement_rate"] for key, row in effects.items()} == pytest.approx({
        "bundle": 11,
        "a": 7, "b": 1, "c": 3,
        "a × b": 4, "a × c": 6, "b × c": 0,
    })
