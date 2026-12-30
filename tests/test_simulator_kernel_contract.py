"""
tests/test_simulator_kernel_contract.py

Characterization tests for the simulator's two test seams:
- simulate_deck(deck_list, iterations, seed): the public statistical interface.
- _castable_on_turn: fixed-hand castability decisions.

These pin the exact observed values of representative decks before the numba
kernel buffer refactor, so any behavioral drift during refactoring is caught
without coupling tests to internal kernel signatures.
"""

import numpy as np
import pytest

from src.advisor.simulator import (
    MAX_SOURCES,
    _castable_on_turn,
    _parse_deck_to_arrays,
    simulate_deck,
)
from tests.test_simulator import FETCH, MIRE, make_card


def _card(name, count=1, **kwargs):
    return make_card(name, count=count, **kwargs)


def _cast_with_fixed_order(deck, seen, turn):
    from src.advisor.simulator import _buffers

    arrays = _parse_deck_to_arrays(deck)
    return _castable_on_turn(
        arrays,
        np.arange(len(arrays.is_land)),
        0,
        seen,
        turn,
        _buffers(len(arrays.is_land)),
    )


# --- Seam 1: simulate_deck -------------------------------------------------


def _mono_red():
    return [
        _card("Mountain", 17, types=["Land"], colors=["R"]),
        _card("Red 2-Drop", 15, cmc=2, mana_cost="{1}{R}"),
        _card("Red 3-Drop", 8, cmc=3, mana_cost="{2}{R}"),
    ]


def _gw_ramp():
    return [
        _card("Forest", 12, types=["Land"], colors=["G"]),
        _card("Plains", 10, types=["Land"], colors=["W"]),
        _card("Llanowar Elves", 4, cmc=1, mana_cost="{G}"),
        _card("Bear", 8, cmc=2, mana_cost="{1}{G}"),
        _card("Knight", 6, cmc=3, mana_cost="{2}{W}"),
        _card("Angel", 4, cmc=5, mana_cost="{3}{W}{W}"),
        _card("Filler", 6, cmc=6, mana_cost="{6}"),
    ]


def _fetch_split():
    return [
        _card("Forest", 10, types=["Land"], colors=["G"]),
        _card("Evolving Wilds", 5, types=["Land"], text=FETCH),
        _card("Blue 3-Drop", 20, cmc=3, mana_cost="{1}{U}{U}"),
        _card("Filler", 5, cmc=7, mana_cost="{7}"),
    ]


def _tapped_dual():
    return [
        _card("Island", 9, types=["Land"], colors=["U"]),
        _card("Mountain", 8, types=["Land"], colors=["R"]),
        _card(
            "Searing Spear", 8, cmc=2, types=["Instant"],
            mana_cost="{1}{R}", tags=["removal"],
        ),
        _card("Counterspell", 7, cmc=2, types=["Instant"], mana_cost="{1}{U}"),
        _card("Tapped Dual", 8, types=["Land"], text="({T}: Add {U} or {R}.)"),
        _card("Filler", 8, cmc=6, mana_cost="{6}"),
    ]


@pytest.mark.parametrize(
    "deck_name, build, expected",
    [
        (
            "mono_red",
            _mono_red,
            {
                "mulligans": 12.216666666666667,
                "screw_t3": 9.35,
                "screw_t4": 24.366666666666667,
                "flood_t5": 28.616666666666667,
                "cast_t2": 98.3,
                "cast_t3": 79.78333333333333,
                "cast_t4": 0.0,
                "curve_out": 0.0,
                "removal_t4": 0.0,
                "color_screw_t3": 0.0,
                "avg_hand_size": 6.8495,
            },
        ),
        (
            "gw_ramp",
            _gw_ramp,
            {
                "mulligans": 11.4,
                "screw_t3": 8.916666666666668,
                "screw_t4": 22.483333333333334,
                "flood_t5": 31.6,
                "cast_t2": 71.83333333333334,
                "cast_t3": 57.733333333333334,
                "cast_t4": 0.0,
                "curve_out": 0.0,
                "removal_t4": 0.0,
                "color_screw_t3": 4.966666666666667,
                "avg_hand_size": 6.8565,
            },
        ),
        (
            "fetch_split",
            _fetch_split,
            {
                "mulligans": 17.433333333333334,
                "screw_t3": 14.516666666666666,
                "screw_t4": 34.849999999999994,
                "flood_t5": 16.900000000000002,
                "cast_t2": 0.0,
                "cast_t3": 0.0,
                "cast_t4": 0.0,
                "curve_out": 0.0,
                "removal_t4": 0.0,
                "color_screw_t3": 85.41666666666666,
                "avg_hand_size": 6.79,
            },
        ),
        (
            "tapped_dual",
            _tapped_dual,
            {
                "mulligans": 10.066666666666666,
                "screw_t3": 4.066666666666666,
                "screw_t4": 10.95,
                "flood_t5": 52.11666666666667,
                "cast_t2": 97.05,
                "cast_t3": 0.0,
                "cast_t4": 0.0,
                "curve_out": 0.0,
                "removal_t4": 87.55,
                "color_screw_t3": 0.0,
                "avg_hand_size": 6.87,
            },
        ),
    ],
)
def test_simulate_deck_preserves_seeded_statistics(deck_name, build, expected):
    assert simulate_deck(build(), iterations=6000, seed=0) == pytest.approx(expected)


# --- Seam 2: _castable_on_turn --------------------------------------------


@pytest.mark.parametrize(
    "case_name, deck, seen, turn, expected",
    [
        (
            "fetch_distinct_targets",
            [
                _card("Evolving Wilds", 2, types=["Land"], text=FETCH),
                _card("Forest", 1, types=["Land"], colors=["G"]),
                _card("Island", 1, types=["Land"], colors=["U"]),
                _card("Blue Spell", 1, cmc=2, mana_cost="{U}{U}"),
                _card("Filler", 35, cmc=7, mana_cost="{7}"),
            ],
            8,
            2,
            (True, False),
        ),
        (
            "tapped_land_delays",
            [
                _card(
                    "Tapped Isle", 4, types=["Land"],
                    text="This land enters tapped. ({T}: Add {U}.)",
                ),
                _card("Island", 2, types=["Land"], colors=["U"]),
                _card("Blue 2-Drop", 4, cmc=2, mana_cost="{1}{U}"),
                _card("Filler", 30, cmc=7, mana_cost="{7}"),
            ],
            9,
            2,
            (True, True),
        ),
        (
            "fetched_land_enters_tapped",
            [
                _card("Mire", 2, types=["Land"], text=MIRE),
                _card("Swamp", 6, types=["Land"], colors=["B"]),
                _card("Black 2-Drop", 5, cmc=2, mana_cost="{1}{B}"),
                _card("Filler", 27, cmc=7, mana_cost="{7}"),
            ],
            9,
            2,
            (True, True),
        ),
        (
            "ramp_and_filter",
            [
                _card("Forest", 3, types=["Land"], colors=["G"]),
                _card("Llanowar Elves", 2, cmc=1, mana_cost="{G}"),
                _card(
                    "Prophetic Prism", 2, cmc=2, mana_cost="{1}",
                    text="{1}, {T}: Add one mana of any color.",
                ),
                _card("Red 2-Drop", 4, cmc=2, mana_cost="{1}{R}"),
                _card("Filler", 29, cmc=7, mana_cost="{7}"),
            ],
            9,
            2,
            (True, True),
        ),
    ],
)
def test_castability_preserves_fixed_hand_decisions(
    case_name, deck, seen, turn, expected
):
    assert tuple(_cast_with_fixed_order(deck, seen, turn)) == expected
