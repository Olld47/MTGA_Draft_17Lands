"""
src/deck_actions.py
Shared custom-deck model and action orchestration for the Deck Builder,
consumed by the desktop bridge (mtga_bridge.deck_session). Pure: owns an
immutable Deck snapshot (exposed as deck_list / sb_list) plus known_pool_size,
and every mutation / engine operation (move, clear, basics, simulate,
optimize, auto-lands, export) through explicit parameters — raw pool rows come
in as arguments, no scanner/config access. Pure — no pytauri, no viewmodels;
scanner locking, thread marshalling, and presentation stay in the adapters.

Ticket 09 convergence: the handlers were previously duplicated verbatim
between the bridge DeckSession and the pre-convergence panel (and had
drifted: the panel's simulate handler lacked the 40-card guard and handed
None to the results renderer, and its basic-land color map was a second
inline copy). This module is the single implementation both sides delegate
to.
"""

import copy
import logging
from typing import Dict, Iterable, List, Optional, Tuple

from src import constants
from src.advisor.mana_base import calculate_dynamic_mana_base, get_strict_colors
from src.card_logic import copy_deck, count_copies, stack_cards, take_copies
from src.deck import Deck

logger = logging.getLogger(__name__)

BASIC_COLOR_MAP = {
    "Plains": "W",
    "Island": "U",
    "Swamp": "B",
    "Mountain": "R",
    "Forest": "G",
}

#: (ok, message, stats, note) — ok=False means the engine operation was
#: refused and the deck is unchanged; stats is the raw simulate_deck dict on
#: success (None when the deck is not yet analyzable); note is the optimizer's
#: summary line ("" when not applicable).
SimResult = Tuple[bool, str, Optional[dict], str]


def card_sort_key(card: dict):
    return (
        card.get(constants.DATA_FIELD_CMC, 0),
        card.get(constants.DATA_FIELD_NAME, ""),
    )


class DeckActions:
    """Pure custom-deck model (the "brain" both UIs delegate to). One instance
    per panel/session; owns deck_list / sb_list / known_pool_size. Every
    method takes UI/scanner inputs as explicit parameters and returns plain
    data — no widgets, no view-models."""

    def __init__(self):
        self.deck: Deck = Deck()
        self.known_pool_size = 0

    @property
    def deck_list(self) -> List[Dict]:
        """Main-deck rows from the immutable Deck snapshot."""
        return list(self.deck.main)

    @deck_list.setter
    def deck_list(self, cards: Iterable[Dict]) -> None:
        self.deck = Deck.from_lists(cards, self.deck.sideboard)

    @property
    def sb_list(self) -> List[Dict]:
        """Sideboard rows from the immutable Deck snapshot."""
        return list(self.deck.sideboard)

    @sb_list.setter
    def sb_list(self, cards: Iterable[Dict]) -> None:
        self.deck = Deck.from_lists(self.deck.main, cards)

    # --- inbound -------------------------------------------------------------

    def import_deck(self, deck_cards: List[Dict], sb_cards: List[Dict], pool_size: int) -> None:
        self.deck = Deck.from_lists(
            copy.deepcopy(deck_cards), copy.deepcopy(sb_cards)
        )
        self.known_pool_size = pool_size

    def refresh_pool(self, raw_pool) -> None:
        """Appends newly-drafted cards to the sideboard. An empty pool resets
        the deck (a new draft emptied the pool); a pool no larger than the last
        seen size is a no-op."""
        if not raw_pool:
            self.deck = Deck()
            self.known_pool_size = 0
            return
        if len(raw_pool) <= self.known_pool_size:
            return
        self.deck = self.deck.add_picks(stack_cards(raw_pool))
        self.known_pool_size = len(raw_pool)

    # --- mutations -----------------------------------------------------------

    def move_card(self, card_name: str, to_sideboard: bool) -> None:
        """Moves one copy of `card_name` between the main deck and the
        sideboard. Unknown names are a no-op."""
        # Basics are generated, not drafted: they never enter the sideboard.
        if to_sideboard:
            moved = self.deck.move_to_sideboard(card_name)
            if moved is not self.deck and card_name in constants.BASIC_LANDS:
                moved = Deck.from_lists(
                    moved.main,
                    (c for c in moved.sideboard if c["name"] not in constants.BASIC_LANDS),
                )
            self.deck = moved
        else:
            self.deck = self.deck.move_to_main(card_name)

    def clear_deck(self) -> None:
        """Returns every non-basic card to the sideboard and drops basics
        (basics are generated, not drafted — they must not pollute the pool)."""
        cleared = self.deck.clear()
        # Basics are generated, not drafted — they must not pollute the pool.
        self.deck = Deck.from_lists(
            (),
            (c for c in cleared.sideboard if c["name"] not in constants.BASIC_LANDS),
        )

    def add_basic(self, color_name: str) -> None:
        self.deck = self.deck.add_free_land(color_name)

    def remove_basic(self, color_name: str) -> None:
        self.deck = self.deck.move_to_sideboard(color_name)

    # --- engine operations ----------------------------------------------------

    def run_simulation(self) -> SimResult:
        """Runs the 10K Monte Carlo sim. Refuses decks that simulate_deck
        cannot analyze (fewer than 40 cards)."""
        from src.advisor.simulator import simulate_deck

        stats = simulate_deck(self.deck_list, iterations=10000)
        if not stats:
            return False, "Deck must have 40 cards to analyze.", None, ""
        return True, "", stats, ""

    def auto_optimize(self) -> SimResult:
        """Runs the AI optimize pass over the current deck. On success the
        deck/sideboard are replaced and sorted (cmc, then name)."""
        from src.advisor.deck_builder import optimize_deck

        base_deck = list(self.deck_list)
        base_sb = list(self.sb_list)
        total_cards = sum(c.get("count", 1) for c in base_deck)
        if total_cards != 40:
            return (
                False,
                f"Base deck must be exactly 40 cards to optimize (currently {total_cards}).",
                None,
                "",
            )
        spells = [c for c in base_deck if "Land" not in c.get("types", [])]
        # Rank colors by mana symbols across all spell copies (WUBRG breaks
        # ties), so the archetype key matches the deck's actual color demand
        # rather than whichever color appears first in WUBRG order.
        from src.advisor.deck_builder import active_deck_colors
        from src.mana_cost import mana_color_demand

        deck_colors = active_deck_colors(mana_color_demand(spells))
        archetype_key = (
            "".join(c for c in constants.CARD_COLORS if c in deck_colors[:2])
            if deck_colors
            else "All Decks"
        )

        final_deck, final_sb, final_stats, opt_note = optimize_deck(
            base_deck, base_sb, archetype_key, deck_colors
        )
        if not final_deck:
            return False, "Failed to optimize.", None, ""
        self.deck = Deck.from_lists(
            sorted(final_deck, key=card_sort_key),
            sorted(final_sb, key=card_sort_key),
        )
        return True, "", final_stats, opt_note

    def apply_auto_lands(self) -> SimResult:
        """Strips the basics, computes the color-appropriate mana base for the
        remaining spells, fills the deck back to 40, then sims the result."""
        from src.advisor.simulator import simulate_deck

        spells = [c for c in self.deck_list if "Land" not in c.get("types", [])]
        non_basic_lands = [
            c
            for c in self.deck_list
            if "Land" in c.get("types", [])
            and "Basic" not in c.get("types", [])
            and c.get("name") not in constants.BASIC_LANDS
        ]
        if not spells:
            return False, "Add spells to the deck first.", None, ""

        deck_colors = get_strict_colors(spells) or ["W", "U", "B", "R", "G"]
        # Counted in copies, not rows: deck_list is stacked, so a row can be
        # several cards. len() here overshot the land count by one per
        # duplicate spell and produced decks larger than 40.
        total_lands_needed = 40 - count_copies(spells)

        if count_copies(non_basic_lands) > total_lands_needed:
            non_basic_lands.sort(
                key=lambda x: float(
                    x.get("deck_colors", {}).get("All Decks", {}).get("gihwr", 0.0)
                ),
                reverse=True,
            )
            non_basic_lands = take_copies(non_basic_lands, total_lands_needed)
        needed_basics = max(0, total_lands_needed - count_copies(non_basic_lands))

        basics_to_add = calculate_dynamic_mana_base(
            spells, non_basic_lands, deck_colors, forced_count=needed_basics
        )

        kept = [c for c in self.deck_list if c["name"] not in constants.BASIC_LANDS]
        self.deck = Deck.from_lists(
            kept + [dict(basic) for basic in basics_to_add], self.sb_list
        )

        stats = simulate_deck(self.deck_list, iterations=10000)
        if not stats:
            return True, "Lands applied; deck not yet 40 cards.", None, ""
        return True, "", stats, ""

    # --- export ---------------------------------------------------------------

    def export_text(self) -> str:
        """MTGA decklist export string for the current deck + sideboard."""
        return copy_deck(self.deck_list, self.sb_list)
