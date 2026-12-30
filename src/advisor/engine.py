"""
src/advisor/engine.py
The "Compositional Brain" (v5.5 Pro-Tour Architecture)

All scoring coefficients live in ENGINE_PARAMS below — the engine reads them
and never restates a tuned value. docs/03-business-logic.md references the same
field names; change a coefficient in exactly one place (ENGINE_PARAMS).
"""

import statistics
import logging
import math
from copy import deepcopy
from dataclasses import dataclass
import numpy as np
from typing import List, Dict, Any, Tuple
from src.advisor.schema import Recommendation
from src.advisor.deck_value import marginal_values
from src import constants
from src.card_data import CardData
from src.card_utils import get_functional_cmc, overall_win_rate, pair_stats, pair_win_rate
from src.mana_cost import off_color_requirements
from src.utils import normalize_color_string

logger = logging.getLogger(__name__)

ENGINE_PARAMS_CALIBRATION = (
    "The ENGINE_PARAMS values below are heuristic hand-tuned tuning constants. "
    "Each field records the docs/03 section and the consuming branch so a "
    "change is traceable."
)


@dataclass(frozen=True)
class TargetsParams:
    """Baseline draft shape and elite thresholds."""

    total_picks: int = 45                # picks in a full draft = 3 × 15
    bomb_z_score: float = 1.5            # docs §8: elite Z threshold


@dataclass(frozen=True)
class ProgressiveParams:
    """Archetype weighting and explanation thresholds."""

    arch_reason_points: float = 5.0      # name the lane when it moves a score this far
    base_score_offset: float = 50.0      # score at the format's mean win rate
    base_score_scale: float = 15.0       # score points per SD of win rate
    power_bonus_min_z: float = 0.5       # Z floor before the power bonus counts
    estimate_reason: str = "Win rate estimated from average pick"


@dataclass(frozen=True)
class BombParams:
    """Deck-value blending and elite castability."""

    deck_value_weight: float = 1.0       # how strongly deck value moves pick scores
    elite_castability_floor: float = 0.4  # minimum castability for elite designation


@dataclass(frozen=True)
class CastabilityParams:
    """Off-color discipline across the packs."""

    off_color_mult_p2: float = 0.3       # one multiplier for every off-color card
    uncastable_double_pip_mult: float = 0.01  # double pip with <2 fixing
    double_pip_reason: str = "Uncastable (Double Pip)"


@dataclass(frozen=True)
class WheelParams:
    """Multipliers for cards likely to come back around."""

    cutoff_pick: int = 9                 # picks at/after this never wheel-check
    coeff_index_cap: int = 5             # index cap into constants.WHEEL_COEFFICIENTS
    rank0_mult: float = 0.10             # best card in the pack rarely wheels
    rank_top2_mult: float = 0.40         # top-2 pack cards rarely wheel


@dataclass(frozen=True)
class EngineParams:
    """Single source of truth for every scoring coefficient."""

    targets: TargetsParams = TargetsParams()
    progressive: ProgressiveParams = ProgressiveParams()
    bomb: BombParams = BombParams()
    castability: CastabilityParams = CastabilityParams()
    wheel: WheelParams = WheelParams()


ENGINE_PARAMS = EngineParams()


logger = logging.getLogger(__name__)


class DraftAdvisor:
    TOTAL_PICKS = 45
    BOMB_Z_SCORE = 1.5
    OFF_COLOR_MULTIPLIER = 0.3
    # Name the archetype in a card's reasons once it moves the card's score by
    # this many points (15 points is one standard deviation of win rate).
    ARCH_REASON_POINTS = 5.0
    # Add each card's value to the deck: how much it raises the deck score of
    # the pool's best quick build (src/advisor/deck_value.py). Its z over the
    # pack's distinct cards moves the card by this many SDs of the pack's
    # scores. Replaying 19 sets with ratings held out from the judge, weight 1
    # raised the simulated decks' win rate by 0.8 points (45 SEs) and left how
    # well picks match drafters' unchanged.
    # Nothing else asks what the pool is short of. Multipliers for creatures,
    # removal, 2-drops and fixing were removed once this was added: the decks
    # drafted without them were as good.
    ESTIMATE_REASON = "Win rate estimated from average pick"
    # The last pick's values: the app refreshes advice more than once a pick.
    _deck_value_memo = (None, None, None)

    # Aliases of ENGINE_PARAMS for callers/tests reading class attributes.
    TOTAL_PICKS = ENGINE_PARAMS.targets.total_picks
    BOMB_Z_SCORE = ENGINE_PARAMS.targets.bomb_z_score
    OFF_COLOR_MULTIPLIER = ENGINE_PARAMS.castability.off_color_mult_p2
    ARCH_REASON_POINTS = ENGINE_PARAMS.progressive.arch_reason_points
    DECK_VALUE_WEIGHT = ENGINE_PARAMS.bomb.deck_value_weight
    ESTIMATE_REASON = ENGINE_PARAMS.progressive.estimate_reason
    DOUBLE_PIP_REASON = ENGINE_PARAMS.castability.double_pip_reason


    def __init__(
        self,
        set_metrics,
        taken_cards: List[CardData],
        signals: Dict[str, float] = None,
    ):
        """signals is accepted but no longer scored: the desktop dashboard
        still computes it for display."""
        self.metrics = set_metrics
        self.pool = taken_cards or []

        # 1. Base statistical baselines
        self.global_mean, self.global_std = self.metrics.get_metrics("All Decks", constants.DATA_FIELD_GIHWR_ESTIMATE)
        if self.global_mean <= 0:
            self.global_mean = 54.0
        if self.global_std <= 0:
            self.global_std = 4.0

        # 2. Identify established lane
        self.main_colors, self.color_counts = self._identify_main_colors()
        self.main_archetype = (
            normalize_color_string("".join(self.main_colors[:2]))
            if len(self.main_colors) >= 2
            else "All Decks"
        )
        self.active_colors = self.main_colors

        # 3. Analyze Pool Needs
        self.pool_metrics = self._analyze_pool()

    def evaluate_pack(
        self,
        pack_cards: List[Dict],
        current_pick: int,
        current_pack: int = 1,
        cards_per_pick: int = 1,
        number_of_players: int = 8,
    ) -> List[Recommendation]:
        if not pack_cards:
            return []
        safe_pick = max(1, min(ENGINE_PARAMS.targets.total_picks, current_pick))
        pack_number = max(1, current_pack)

        pack_wrs = []
        for c in pack_cards:
            try:
                wr = overall_win_rate(c)
                if wr > 0:
                    pack_wrs.append(wr)
            except:
                continue

        pack_mean = statistics.mean(pack_wrs) if pack_wrs else self.global_mean
        pack_std = statistics.pstdev(pack_wrs) if len(pack_wrs) > 1 else self.global_std
        if pack_std <= 0:
            pack_std = self.global_std

        pack_cards_sorted = sorted(
            pack_cards,
            key=overall_win_rate,
            reverse=True,
        )
        pack_ranks = {
            str(c.get("name", "Unknown")).strip(): i
            for i, c in enumerate(pack_cards_sorted)
        }

        recommendations = []
        deck_candidates = []
        for card in pack_cards:
            try:
                name = str(card.get("name", "Unknown")).strip()
                raw_gihwr = overall_win_rate(card)
                reasons = []
                if raw_gihwr and not (
                    card["deck_colors"]["All Decks"].get("gihwr")
                ):
                    reasons.append(ENGINE_PARAMS.progressive.estimate_reason)

                # --- STEP 1: Base Score ---
                base_score = self._calculate_base_score(card)

                # --- STEP 2: Power Bonus ---
                z_score = (raw_gihwr - pack_mean) / pack_std
                power_bonus = z_score * 10 if z_score > ENGINE_PARAMS.progressive.power_bonus_min_z else 0

                # --- STEP 3: Lane ---
                # The card's win rate in the lane's pair is already the base
                # score; say so when it moved the card noticeably.
                arch_points = base_score - self._score_from_wr(raw_gihwr)
                if abs(arch_points) >= ENGINE_PARAMS.progressive.arch_reason_points:
                    word = "Better" if arch_points > 0 else "Worse"
                    reasons.append(
                        f"{word} in {self.main_archetype} ({arch_points:+.1f})"
                    )

                # --- STEP 4: Castability (Pip-Sensitive Discipline & Premium Splashing) ---
                cast_mult, cast_reason = self._calculate_castability_v5(card, pack_number)
                if cast_reason:
                    reasons.append(cast_reason)

                # --- STEP 5: Wheel chance (shown, not scored) ---
                rank_in_pack = pack_ranks.get(name, 99)
                wheel_pct = self._wheel_chance(
                    card, safe_pick, rank_in_pack,
                    pack_size=len(pack_cards),
                    cards_per_pick=cards_per_pick,
                    number_of_players=number_of_players,
                )

                # === MASTER ALGORITHM ===
                final_score = (base_score + power_bonus) * cast_mult

                is_basic_land = name in constants.BASIC_LANDS or (
                    "Basic" in card.get("types", []) and "Land" in card.get("types", [])
                )

                if is_basic_land:
                    final_score = 0.0
                    if len(pack_cards) == 1:
                        reasons = ["This is the only available option."]
                    else:
                        reasons = ["Basic Land (Skip)"]

                recommendations.append(
                    Recommendation(
                        card_name=name,
                        contextual_score=round(max(0.0, final_score), 1),
                        z_score=round(z_score, 2),
                        wheel_chance=wheel_pct,
                        reasoning=reasons,
                        is_elite=(
                            (z_score >= ENGINE_PARAMS.targets.bomb_z_score and cast_mult > ENGINE_PARAMS.bomb.elite_castability_floor)
                            if not is_basic_land
                            else False
                        ),
                        tags=card.get("tags", []),
                    )
                )
                # Quick builds can change colors. They must not promote a
                # basic land or undo the double-pip castability rule.
                if not is_basic_land and cast_reason != ENGINE_PARAMS.castability.double_pip_reason:
                    deck_candidates.append(recommendations[-1])
            except Exception as e:
                logger.warning(f"Advisor error: {e}")
                continue

        self._add_deck_value(deck_candidates, pack_cards)
        return sorted(recommendations, key=lambda x: x.contextual_score, reverse=True)

    def _add_deck_value(self, recommendations, pack_cards):
        """Move each recommendation by its card's value to the deck (in place).

        score + DECK_VALUE_WEIGHT × SD(scores) × z(value), with the SD and the
        z taken over the pack's distinct cards. A card can be left out of the
        deck, so a value below zero counts as zero. A pack whose cards all add
        the same keeps its scores."""
        scores = {}
        for rec in recommendations:
            scores.setdefault(rec.card_name, rec.contextual_score)
        if len(scores) < 2 or not self.DECK_VALUE_WEIGHT:
            return
        try:
            values = self._deck_values(pack_cards)
        except Exception as e:
            logger.warning(f"Deck value error: {e}")
            return
        values = {
            name: max(0.0, value) for name, value in values.items()
            if name in scores and isinstance(value, (int, float)) and math.isfinite(value)
        }
        if len(values) < 2:
            return
        spread = statistics.pstdev(values.values())
        if spread <= 0:
            return
        mean = statistics.fmean(values.values())
        step = self.DECK_VALUE_WEIGHT * (statistics.pstdev(scores.values()) or 1.0)
        for rec in recommendations:
            shift = step * (values.get(rec.card_name, mean) - mean) / spread
            rec.contextual_score = round(rec.contextual_score + shift, 1)
            if abs(shift) >= ENGINE_PARAMS.progressive.arch_reason_points:
                word = "Better" if shift > 0 else "Worse"
                rec.reasoning.append(f"{word} for the deck ({shift:+.1f})")

    def _deck_values(self, pack_cards):
        """{card name: value to the deck} for the pack, from the memo if the
        pick is the last one asked about."""
        # Stacked copies and ratings can change in place between refreshes.
        # Keep one snapshot, taken only when the pick changes.
        key = (self.pool, pack_cards)
        metrics, memo_key, values = DraftAdvisor._deck_value_memo
        if metrics is not self.metrics or memo_key != key:
            values = {
                str(name).strip(): value
                for name, value in marginal_values(
                    pack_cards, self.pool, self.metrics
                ).items()
            }
            DraftAdvisor._deck_value_memo = (self.metrics, deepcopy(key), values)
        return values

    def _identify_main_colors(self) -> Tuple[List[str], Dict[str, float]]:
        color_weights, color_counts = (
            {c: 0.0 for c in constants.CARD_COLORS},
            {c: 0 for c in constants.CARD_COLORS},
        )
        playable_threshold, total_pool_size = (
            self.global_mean - self.global_std,
            len(self.pool),
        )
        for idx, c in enumerate(self.pool):
            try:
                colors = c.get("colors", [])
                wr = overall_win_rate(c)
                if "Land" not in c.get("types", []):
                    for col in colors:
                        color_counts[col] += 1
                if wr < playable_threshold:
                    continue
                base_points = max(
                    0.2, 1.0 + 2.0 * ((wr - self.global_mean) / self.global_std)
                )
                recency_mult = 1.0 + (2.0 * (idx / max(1, total_pool_size)))
                for color in colors:
                    if color in color_weights:
                        color_weights[color] += base_points * recency_mult
            except:
                continue
        sorted_w = sorted(color_weights.items(), key=lambda x: x[1], reverse=True)
        main_colors = []
        if total_pool_size >= 15 and sum(color_counts.values()) > 5:
            threshold = sum(color_counts.values()) * 0.15
            leader_set = [
                v[0]
                for v in sorted(color_counts.items(), key=lambda x: x[1], reverse=True)[
                    :2
                ]
                if v[1] > 0
            ]
            for col, weight in sorted_w:
                if col in leader_set or color_counts[col] >= threshold:
                    main_colors.append(col)
        else:
            for col, weight in sorted_w:
                if weight >= 2.5:
                    main_colors.append(col)
        return main_colors[:3], color_counts

    def _analyze_pool(self) -> Dict[str, Any]:
        fixing_count = 0
        for c in self.pool:
            try:
                is_dual = "Land" in c.get("types", []) and len(c.get("colors", [])) > 1
                if "fixing_ramp" in c.get("tags", []) or is_dual:
                    fixing_count += 1
            except:
                continue
        return {"fixing_count": fixing_count}

    def _calculate_castability_v5(self, card: Dict, pack: int) -> Tuple[float, str]:
        off_color = off_color_requirements(card, self.main_colors[:2])
        # Pack 1 has no off-color penalty: the lane is still forming.
        if pack == 1 or not off_color:
            return 1.0, ""
        # Without a printed cost the pip count is unknown; keep the one-pip guess.
        pips = len(off_color) if card.get("mana_cost") else 1
        if pips >= 2 and self.pool_metrics["fixing_count"] < 2:
            return ENGINE_PARAMS.castability.uncastable_double_pip_mult, ENGINE_PARAMS.castability.double_pip_reason
        # One multiplier for every other off-color card. With deck value in the
        # score, simulated drafts end with decks about as good as under the
        # splash and fixing rules it replaced (19 sets, 500 drafts each).
        return ENGINE_PARAMS.castability.off_color_mult_p2, "Off-Color"

    def _wheel_chance(
        self,
        card: Dict,
        pick: int,
        rank_in_pack: int,
        pack_size: int = None,
        cards_per_pick: int = 1,
        number_of_players: int = 8,
    ) -> float:
        # These ALSA curves assume eight-player, one-card picks.
        # Pick-Two/custom pods need a separately calibrated model; pack-return
        # tracking still works, but don't display a misleading percentage.
        if cards_per_pick != 1 or number_of_players != 8:
            return 0.0
        # A pack comes back after 8 picks, so it needs 9+ cards now. Pick alone
        # isn't enough: 13- and 14-card packs can't wheel from picks 6 and 7.
        if pick >= ENGINE_PARAMS.wheel.cutoff_pick or (
            pack_size is not None and pack_size < ENGINE_PARAMS.wheel.cutoff_pick
        ):
            return 0.0
        try:
            alsa = float(
                card.get("deck_colors", {}).get("All Decks", {}).get("alsa", 0.0)
            )
            if alsa <= pick:
                return 0.0
            coeffs = constants.WHEEL_COEFFICIENTS[
                min(pick - 1, ENGINE_PARAMS.wheel.coeff_index_cap)
            ]
            context_prob = float(np.polyval(coeffs, alsa))
            if rank_in_pack == 0:
                context_prob *= ENGINE_PARAMS.wheel.rank0_mult
            elif rank_in_pack <= 2:
                context_prob *= ENGINE_PARAMS.wheel.rank_top2_mult
            return max(0.0, min(100.0, context_prob))
        except:
            return 0.0

    def _calculate_base_score(self, card: Dict) -> float:
        """The card's win rate in the lane's pair, or its overall one when it has
        none there, on the score scale."""
        try:
            # "All Decks" is the dataset's overall bucket, whose 0% means
            # unrated (estimates live in gihwr_estimate), not a measured zero.
            # Only a real color pair can carry a measured 0% rate.
            if len(self.main_archetype) == 2:
                rate, _ = pair_stats(card, self.main_archetype)
                wr = (
                    pair_win_rate(card, self.main_archetype)
                    if rate is not None
                    else overall_win_rate(card)
                )
            else:
                wr = overall_win_rate(card)
            return self._score_from_wr(wr)
        except:
            return 0.0

    def _score_from_wr(self, wr: float) -> float:
        """A win rate on the score scale: 50 at the format's mean, 15 points per SD."""
        return max(
            0.0,
            ENGINE_PARAMS.progressive.base_score_offset
            + ((wr - self.global_mean) / max(0.1, self.global_std))
            * ENGINE_PARAMS.progressive.base_score_scale,
        )
