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
import numpy as np
import re
from dataclasses import dataclass
from typing import List, Dict, Any, Tuple
from src.advisor.schema import Recommendation
from src.advisor.deck_value import marginal_values
from src import constants
from src.card_data import CardData
from src.advisor.mana_base import count_fixing, is_castable
from src.card_logic import get_functional_cmc
from src.mana_cost import off_color_requirements
from src.utils import normalize_color_string

logger = logging.getLogger(__name__)

# Exceptions that indicate dirty / missing data in a card dict — caught and
# skipped in all scoring loops. Structural errors (AttributeError, etc.) are
# deliberately left uncaught so they surface as visible failures.
_DIRTY_DATA_EXC = (TypeError, ValueError, KeyError)


ENGINE_PARAMS_CALIBRATION = (
    "The ENGINE_PARAMS values below are heuristic hand-tuned tuning constants. "
    "There is NO backtest or regression harness validating them: changing a "
    "value (or the branch that consumes it) has no way to measure whether the "
    "engine's recommendations got better or worse. This is acknowledged "
    "calibration debt — each field documents the docs/03 section and the "
    "consuming branch so a change is at least traceable."
)


# --- targets: draft-shape definitions & baselines (docs/03 §2, §5, §7, §8) ---
@dataclass(frozen=True)
class TargetsParams:
    """Baseline draft shape: pick counts, role targets, bomb thresholds."""

    total_picks: int = 45                # picks in a full draft = 3 × picks_per_pack
    target_early_plays: int = 7          # docs §5: "Velocity Target 7+ early plays"
    target_hard_removal: int = 3         # docs §7: hard-removal quota
    bomb_z_score: float = 1.5            # docs §8: elite / TRUE BOMB Z threshold
    iwd_premium_threshold: float = 4.5   # docs §8: IWD % above which a bomb gets its bonus
    global_mean_fallback: float = 54.0   # baseline GIHWR mean when the set has no stats
    global_std_fallback: float = 4.0     # baseline GIHWR std when the set has no stats
    early_cmc_max: int = 2               # "early play" = CMC ≤ 2
    heavy_cmc_min: int = 5               # "top-heavy" = CMC ≥ 5 (docs §5)
    playable_std_floor: float = 1.0      # z-floor (mean − 1·std) for "playable"


# --- lane: recency bias & color-lane detection (docs/03 §2) ---
@dataclass(frozen=True)
class LaneParams:
    """Recency decay and the color-weight heuristic that finds the open lane."""

    recency_base: float = 1.0            # docs §2: recency multiplier for the first drafted card
    recency_range: float = 2.0           # docs §2: linear ramp → newest card gets base + range
    color_weight_base: float = 1.0       # lane score: base points per playable card
    color_weight_gain: float = 2.0       # lane score: points gained per std above the mean WR
    color_weight_floor: float = 0.2      # lane score: floor per card so weak cards still count
    min_pool_for_lane: int = 15          # pool size before color weighting activates
    min_color_total: int = 5             # minimum drafted cards before the leader-set rule applies
    color_share_threshold: float = 0.15  # share of the pool a color needs to join the lane
    weight_floor: float = 2.5            # small-pool lane: raw weight a color must clear


# --- progressive: archetype weighting (docs/03 §3, §6) ---
@dataclass(frozen=True)
class ProgressiveParams:
    """How global vs archetype win rates blend."""

    # Score a card at its overall win rate plus a weight times how much better
    # it does in the current archetype. The weight starts at arch_weight_base
    # and grows by arch_weight_ramp / arch_ramp_picks a pick within the pack:
    # 0.65 at pick 1 and 1.21 at pick 13, the last choice in a 14-card pack.
    # It stops growing at arch_ramp_picks, at 1.3. Pick-Two drafts take two
    # cards a pick, so their pick N counts as pick 2N - 1, when as many cards
    # have left the pack. Above 1, this also covers the bonus archetype cards
    # used to get on top. Replaying 30,000 17Lands drafts twice, these weights
    # (three times the old ones) matched drafters' picks 0.2-0.3 points more
    # often than that bonus did, and following them was more closely tied to
    # drafters' wins.
    arch_weight_base: float = 0.6        # docs §3: archetype weight at pick 1
    arch_weight_ramp: float = 0.7        # docs §3: weight gained over the ramp
    arch_weight_max: float = 1.3         # docs §3: weight cap at the ramp end
    arch_ramp_picks: int = 15            # picks over which the weight ramps
    # Name the archetype in a card's reasons once it moves the card's score by
    # this many points (15 points is one standard deviation of win rate).
    arch_reason_points: float = 5.0
    min_arch_samples: int = 10           # archetype stats ignored below this sample count
    base_score_offset: float = 50.0      # docs §6: base score at the global-mean win rate
    base_score_scale: float = 15.0       # docs §6: score points per std of WR deviation
    std_floor: float = 0.1               # guards division by a near-zero std


# --- bomb: IWD / true-bomb / power-bonus math (docs/03 §8) ---
@dataclass(frozen=True)
class BombParams:
    """How game-warping cards break past the normal scoring curve."""

    iwd_mult: float = 1.15               # docs §8: TRUE BOMB IWD power multiplier
    iwd_bomb_z: float = 1.0              # docs §8: min Z alongside high IWD for the premium
    power_bonus_scale: float = 10.0      # docs §8: Z → power-bonus scale
    power_bonus_min_z: float = 0.5       # docs §8: Z floor before power bonus counts
    elite_castability_floor: float = 0.4  # docs §8: min castability for elite designation


# --- castability: sliding commitment curve & splash rules (docs/03 §4, §8) ---
@dataclass(frozen=True)
class CastabilityParams:
    """Off-color discipline across the packs, plus premium/removal splash."""

    double_pip_fixing_floor: int = 2     # docs §4: below this fixing, double-pip is uncastable
    uncastable_double_pip_mult: float = 0.01  # docs §4: double-pip off-lane penalty
    splash_fixing_floor_p2: int = 3      # docs §4: fixing sources needed to splash in pack 2
    splash_fixing_floor_p3: int = 4      # docs §4: fixing sources needed to splash in pack 3
    premium_removal_z: float = 1.0       # docs §8: Z floor for the premium-removal splash
    splash_fixing_floor_p2: int = 3      # docs §4: fixing sources needed to splash in pack 2
    splash_fixing_floor_p3: int = 4      # docs §4: fixing sources needed to splash in pack 3
    bomb_splash_mult_p2: float = 0.45    # docs §4: bomb splash multiplier in pack 2
    bomb_splash_mult_p3: float = 0.35    # docs §4: bomb splash multiplier in pack 3
    greedy_fixing_floor: int = 4         # docs §4: fixing needed for the greedy 2-pip bomb splash
    greedy_splash_mult: float = 0.30     # docs §4: greedy 2-pip bomb splash multiplier
    splashable_mult: float = 0.3         # docs §4: single off-lane pip with dedicated fixing
    off_color_mult_p2: float = 0.05      # docs §4: generic off-color penalty in pack 2
    off_color_mult_p3: float = 0.01      # docs §4: generic off-color penalty in pack 3


# --- composition: dynamic pool needs (docs/03 §5, §7) ---
@dataclass(frozen=True)
class CompositionParams:
    """Curve, creature/synergy/fixing/removal hunger, and early-play pressure."""

    creature_projection_floor: int = 13  # docs §5: projected creatures below this → needs creatures
    creature_mult: float = 1.25          # docs §5: creature-hunger multiplier
    fixing_hunger_mult: float = 1.4      # docs §5: fixing cards when off-color playables outstrip fixing
    removal_hunger_mult: float = 1.3     # docs §7: below quota → interaction panic multiplier
    early_plays_mult_cap: float = 0.5    # docs §5: max 2-drop-hunger boost
    early_plays_scale: float = 0.15      # docs §5: boost gained per missing 2-drop
    early_plays_pack1_mult: float = 1.1  # docs §5: pack-1 curve-foundation boost


# --- wheel: relative wheel logic (docs/03 §10 "Steals & Reaches" context) ---
@dataclass(frozen=True)
class WheelParams:
    """Multipliers for cards likely to come back around (fed by WHEEL_COEFFICIENTS)."""

    cutoff_pick: int = 9                 # picks at/after this never wheel-check
    coeff_index_cap: int = 5             # index cap into constants.WHEEL_COEFFICIENTS (packs 1-6)
    rank0_mult: float = 0.10             # best card in the pack rarely wheels
    rank_top2_mult: float = 0.40         # top-2 pack cards rarely wheel


@dataclass(frozen=True)
class EngineParams:
    """Single source of truth for every scoring coefficient. See
    ENGINE_PARAMS_CALIBRATION for the calibration-debt caveat."""

    targets: TargetsParams = TargetsParams()
    lane: LaneParams = LaneParams()
    progressive: ProgressiveParams = ProgressiveParams()
    bomb: BombParams = BombParams()
    castability: CastabilityParams = CastabilityParams()
    composition: CompositionParams = CompositionParams()
    wheel: WheelParams = WheelParams()


ENGINE_PARAMS = EngineParams()


class DraftAdvisor:
    # How strongly a card's value to the pool's best deck moves its score.
    DECK_VALUE_WEIGHT = 1.0
    # A double-pip off-lane card is uncastable; its value to the deck must not
    # quietly bring it back into the recommendations.
    DOUBLE_PIP_REASON = "Uncastable (Double Pip)"
    # Alias of ENGINE_PARAMS.progressive.arch_reason_points for callers/tests
    # that read the threshold off the class.
    ARCH_REASON_POINTS = 5.0
    # Last (metrics, pool/pack key, values) used by _deck_values. A snapshot of
    # the pool and pack, not their names, so in-place edits invalidate it.
    _deck_value_memo = (None, None, None)

    def __init__(
        self,
        set_metrics,
        taken_cards: List[CardData],
        signals: Dict[str, float] = None,
    ):
        """signals is accepted but no longer scored: replaying 15,000 drafts
        showed the color-signal tie-breaker did not change the advisor's picks
        (upstream e51783c). It stays in the signature because the desktop
        bridge still computes signals for the dashboard."""
        self.metrics = set_metrics
        self.pool = taken_cards or []

        # 1. Base statistical baselines
        self.global_mean, self.global_std = self.metrics.get_metrics(
            "All Decks", "gihwr"
        )
        if self.global_mean <= 0:
            self.global_mean = ENGINE_PARAMS.targets.global_mean_fallback
        if self.global_std <= 0:
            self.global_std = ENGINE_PARAMS.targets.global_std_fallback

        # 2. Identify established lane
        self.main_colors, self.color_counts = self._identify_main_colors()
        self.main_archetype = (
            normalize_color_string("".join(self.main_colors[:2]))
            if len(self.main_colors) >= 2
            else "All Decks"
        )
        self.active_colors = self.main_colors

        # 3. Analyze Pool Needs
        self.fixing_map = count_fixing(self.pool)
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
        # Express progress as cards removed, not passing rounds. In Pick-Two,
        # pick 5 has removed eight cards, just like pick 9 in a normal draft.
        effective_pick = (safe_pick - 1) * max(1, cards_per_pick) + 1

        pack_wrs = []
        for c in pack_cards:
            try:
                wr = float(
                    c.get("deck_colors", {}).get("All Decks", {}).get("gihwr", 0.0)
                )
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
            key=lambda c: float(
                c.get("deck_colors", {}).get("All Decks", {}).get("gihwr", 0.0) or 0.0
            ),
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
                stats = card.get("deck_colors", {}).get("All Decks", {})
                raw_gihwr, raw_iwd = (
                    float(stats.get("gihwr", 0.0)),
                    float(stats.get("iwd", 0.0)),
                )
                reasons = []

                # --- STEP 1: Blended Base Score ---
                base_score = self._calculate_weighted_score(card, effective_pick)

                # --- STEP 2: Bomb Detection ---
                z_score = (raw_gihwr - pack_mean) / pack_std
                iwd_mult = (
                    ENGINE_PARAMS.bomb.iwd_mult
                    if (
                        raw_iwd > ENGINE_PARAMS.targets.iwd_premium_threshold
                        and z_score > ENGINE_PARAMS.bomb.iwd_bomb_z
                    )
                    else 1.0
                )
                power_bonus = (
                    max(0, z_score * ENGINE_PARAMS.bomb.power_bonus_scale * iwd_mult)
                    if z_score > ENGINE_PARAMS.bomb.power_bonus_min_z
                    else 0
                )

                # --- STEP 3: Lane ---
                # The card's win rate in the lane's pair is already blended into
                # the base score; say so when it moved the card noticeably, then
                # favor cards in the lane's colors.
                arch_points = base_score - self._score_from_wr(raw_gihwr)
                if abs(arch_points) >= ENGINE_PARAMS.progressive.arch_reason_points:
                    word = "Better" if arch_points > 0 else "Worse"
                    reasons.append(
                        f"{word} in {self.main_archetype} ({arch_points:+.1f})"
                    )
                is_on_lane = is_castable(card, self.main_colors)
                if len(self.main_colors) >= 2 and is_on_lane:
                    base_score *= 1.1

                # --- STEP 4: Castability (Pip-Sensitive Discipline & Premium Splashing) ---
                cast_mult, cast_reason = self._calculate_castability_v5(
                    card, pack_number, effective_pick, z_score
                )
                if cast_reason:
                    reasons.append(cast_reason)

                # --- STEP 5: Composition & Synergies ---
                role_mult, role_reason = self._calculate_composition_bonus(
                    card, pack_number
                )
                if role_reason:
                    reasons.append(role_reason)

                # --- STEP 6: Wheel chance (shown, not scored) ---
                rank_in_pack = pack_ranks.get(name, 99)
                wheel_pct = self._wheel_chance(
                    card, safe_pick, rank_in_pack,
                    pack_size=len(pack_cards),
                    cards_per_pick=cards_per_pick,
                    number_of_players=number_of_players,
                )

                # === MASTER ALGORITHM ===
                final_score = (
                    (base_score + power_bonus) * cast_mult * role_mult
                )

                is_basic_land = name in constants.BASIC_LANDS or (
                    "Basic" in card.get("types", []) and "Land" in card.get("types", [])
                )

                if is_basic_land:
                    final_score = 0.0
                    if len(pack_cards) == 1:
                        reasons = ["This is the only available option."]
                    else:
                        reasons = ["Basic Land (Skip)"]

                if iwd_mult > 1.0 and final_score > 0:
                    reasons.insert(0, "TRUE BOMB (High IWD)")

                recommendations.append(
                    Recommendation(
                        card_name=name,
                        contextual_score=round(max(0.0, final_score), 1),
                        z_score=round(z_score, 2),
                        wheel_chance=wheel_pct,
                        reasoning=reasons,
                        is_elite=(
                            (
                                z_score >= ENGINE_PARAMS.targets.bomb_z_score
                                and cast_mult
                                >= ENGINE_PARAMS.bomb.elite_castability_floor
                            )
                            if not is_basic_land
                            else False
                        ),
                        tags=card.get("tags", []),
                    )
                )
                # Quick builds can change colors. They must not promote a
                # basic land or undo the double-pip castability rule.
                if not is_basic_land and cast_reason != self.DOUBLE_PIP_REASON:
                    deck_candidates.append(recommendations[-1])
            except Exception as e:
                logger.warning(f"Advisor error: {e}")
                continue

        self._add_deck_value(deck_candidates, pack_cards)
        return sorted(recommendations, key=lambda x: x.contextual_score, reverse=True)

    def _add_deck_value(self, recommendations, pack_cards):
        """Move each recommendation by its card's value to the deck (in place).

        score + DECK_VALUE_WEIGHT × SD(scores) × z(value), with the SD and the
        z taken over the pack's distinct cards. A pack whose cards all add the
        same keeps its scores."""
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
            name: value for name, value in values.items()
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
            self.global_mean - ENGINE_PARAMS.targets.playable_std_floor * self.global_std,
            len(self.pool),
        )
        for idx, c in enumerate(self.pool):
            try:
                colors = c.get("colors", [])
                wr = float(
                    c.get("deck_colors", {}).get("All Decks", {}).get("gihwr", 0.0)
                )
                if "Land" not in c.get("types", []):
                    for col in colors:
                        color_counts[col] += 1
                if wr < playable_threshold:
                    continue
                base_points = max(
                    ENGINE_PARAMS.lane.color_weight_floor,
                    ENGINE_PARAMS.lane.color_weight_base
                    + ENGINE_PARAMS.lane.color_weight_gain
                    * ((wr - self.global_mean) / self.global_std),
                )
                recency_mult = ENGINE_PARAMS.lane.recency_base + (
                    ENGINE_PARAMS.lane.recency_range * (idx / max(1, total_pool_size))
                )
                for color in colors:
                    if color in color_weights:
                        color_weights[color] += base_points * recency_mult
            except _DIRTY_DATA_EXC:
                continue
        sorted_w = sorted(color_weights.items(), key=lambda x: x[1], reverse=True)
        main_colors = []
        if (
            total_pool_size >= ENGINE_PARAMS.lane.min_pool_for_lane
            and sum(color_counts.values()) > ENGINE_PARAMS.lane.min_color_total
        ):
            threshold = sum(color_counts.values()) * ENGINE_PARAMS.lane.color_share_threshold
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
                if weight >= ENGINE_PARAMS.lane.weight_floor:
                    main_colors.append(col)
        return main_colors[:3], color_counts

    def _analyze_pool(self) -> Dict[str, Any]:
        early_plays, hard_removal_count, fixing_count = 0, 0, 0
        off_color_playables = 0
        creature_count = 0

        for c in self.pool:
            try:
                cmc, tags = get_functional_cmc(c), c.get("tags", [])
                colors = c.get("colors", [])
                types = c.get("types", [])

                if "Creature" in types:
                    creature_count += 1
                    if cmc <= ENGINE_PARAMS.targets.early_cmc_max:
                        early_plays += 1

                if "removal" in tags:
                    hard_removal_count += 1
                    if cmc <= ENGINE_PARAMS.targets.early_cmc_max and "Creature" not in types:
                        early_plays += 1
                if "fixing_ramp" in tags or ("Land" in types and len(colors) > 1):
                    fixing_count += 1

                wr = float(
                    c.get("deck_colors", {}).get("All Decks", {}).get("gihwr", 0.0)
                )

                is_off_color = False
                if self.main_colors and colors:
                    is_off_color = not is_castable(c, self.main_colors)

                if is_off_color and wr > (
                    self.global_mean
                    - ENGINE_PARAMS.targets.playable_std_floor * self.global_std
                ):
                    off_color_playables += 1
            except:
                continue
        return {
            "early_plays": early_plays,
            "hard_removal_count": hard_removal_count,
            "fixing_count": fixing_count,
            "off_color_playables": off_color_playables,
            "creature_count": creature_count,
        }

    def _calculate_composition_bonus(self, card: CardData, pack: int) -> Tuple[float, str]:
        tags, cmc = card.get("tags", []), get_functional_cmc(card)
        types = card.get("types", [])

        # 1. Creature Quota Check
        if pack >= 2 and "Creature" in types:
            projected_creatures = self.pool_metrics["creature_count"] * (
                ENGINE_PARAMS.targets.total_picks / max(1, len(self.pool))
            )
            if projected_creatures < ENGINE_PARAMS.composition.creature_projection_floor:
                return ENGINE_PARAMS.composition.creature_mult, "Critical: Needs Creatures"

        # 2. Fixing Hunger
        if "Land" in types or "fixing_ramp" in tags:
            off_color_playables = self.pool_metrics.get("off_color_playables", 0)
            fixing_count = self.pool_metrics.get("fixing_count", 0)

            if (
                pack >= 2
                and off_color_playables > 0
                and fixing_count <= off_color_playables
            ):
                return ENGINE_PARAMS.composition.fixing_hunger_mult, "Critical: Needs Fixing"

            return 1.0, ""

        # 3. Removal Check
        if (
            "removal" in tags
            and pack >= 2
            and self.pool_metrics["hard_removal_count"] < ENGINE_PARAMS.targets.target_hard_removal
        ):
            return ENGINE_PARAMS.composition.removal_hunger_mult, "Critical: Needs Removal"

        # 4. Early Interaction
        if cmc <= ENGINE_PARAMS.targets.early_cmc_max and ("Creature" in types or "removal" in tags):
            projected = self.pool_metrics["early_plays"] * (
                ENGINE_PARAMS.targets.total_picks / max(1, len(self.pool))
            )
            if projected < ENGINE_PARAMS.targets.target_early_plays:
                return (
                    (
                        1.0
                        + min(
                            ENGINE_PARAMS.composition.early_plays_mult_cap,
                            (ENGINE_PARAMS.targets.target_early_plays - projected)
                            * ENGINE_PARAMS.composition.early_plays_scale,
                        ),
                        "Critical: Needs 2-Drops",
                    )
                    if pack >= 2
                    else (ENGINE_PARAMS.composition.early_plays_pack1_mult, "Curve Foundation")
                )
        return 1.0, ""

    def _calculate_castability_v5(
        self, card: CardData, pack: int, pick: int, z_score: float
    ) -> Tuple[float, str]:
        top_2_lane = self.main_colors[:2]

        off_color = off_color_requirements(card, top_2_lane)
        is_on_lane = not off_color
        # Without a printed cost the pip count is unknown; keep the one-pip guess.
        off_color_pips = len(off_color) if card.get("mana_cost") else min(1, len(off_color))

        # Pack 1 has no off-color penalty: the lane is still forming.
        if pack == 1:
            return 1.0, ""

        if not is_on_lane:
            if (
                pack >= 2
                and off_color_pips >= 2
                and self.pool_metrics["fixing_count"]
                < ENGINE_PARAMS.castability.double_pip_fixing_floor
            ):
                return ENGINE_PARAMS.castability.uncastable_double_pip_mult, "Uncastable (Double Pip)"

            # AND across symbols, OR within each hybrid symbol. A payable
            # hybrid elsewhere cannot excuse an unrelated solid off-color pip.
            has_specific_fixing = all(
                any(self.fixing_map.get(c, 0) > 0 for c in options)
                for options in off_color
            )

            is_premium_removal = (
                "removal" in card.get("tags", [])
                and z_score >= ENGINE_PARAMS.castability.premium_removal_z
            )

            # Allow premium 1-for-1s to be splashed just like game-winning bombs
            if z_score >= ENGINE_PARAMS.targets.bomb_z_score or is_premium_removal:
                if off_color_pips == 1:
                    if has_specific_fixing or self.pool_metrics["fixing_count"] >= (
                        ENGINE_PARAMS.castability.splash_fixing_floor_p3
                        if pack == 3
                        else ENGINE_PARAMS.castability.splash_fixing_floor_p2
                    ):
                        reason = (
                            "Bomb Splash"
                            if z_score >= ENGINE_PARAMS.targets.bomb_z_score
                            else "Premium Removal Splash"
                        )
                        return (
                            (
                                ENGINE_PARAMS.castability.bomb_splash_mult_p3
                                if pack == 3
                                else ENGINE_PARAMS.castability.bomb_splash_mult_p2
                            ),
                            reason,
                        )
                elif (
                    off_color_pips == 2
                    and get_functional_cmc(card) >= ENGINE_PARAMS.targets.heavy_cmc_min
                    and z_score >= ENGINE_PARAMS.targets.bomb_z_score
                ):
                    if self.pool_metrics["fixing_count"] >= ENGINE_PARAMS.castability.greedy_fixing_floor:
                        return ENGINE_PARAMS.castability.greedy_splash_mult, "Greedy Bomb Splash"

            if off_color_pips == 1 and has_specific_fixing:
                return ENGINE_PARAMS.castability.splashable_mult, "Splashable"

            return (
                ENGINE_PARAMS.castability.off_color_mult_p3
                if pack == 3
                else ENGINE_PARAMS.castability.off_color_mult_p2,
                "Off-Color",
            )
        return 1.0, ""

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

    def _calculate_weighted_score(self, card: CardData, pick_number: int) -> float:
        try:
            stats = card.get("deck_colors", {})
            global_wr = float(stats.get("All Decks", {}).get("gihwr", 0.0))
            ramp_pick = min(pick_number, ENGINE_PARAMS.progressive.arch_ramp_picks)
            arch_weight = min(
                ENGINE_PARAMS.progressive.arch_weight_max,
                ENGINE_PARAMS.progressive.arch_weight_base
                + (ramp_pick / ENGINE_PARAMS.progressive.arch_ramp_picks)
                * ENGINE_PARAMS.progressive.arch_weight_ramp,
            )
            arch_stats = stats.get(self.main_archetype, {})
            arch_wr = float(arch_stats.get("gihwr", global_wr))

            samples = int(arch_stats.get("samples", 0))

            blended_wr = (
                (global_wr * (1.0 - arch_weight)) + (arch_wr * arch_weight)
                if (
                    arch_wr > 0
                    and samples >= ENGINE_PARAMS.progressive.min_arch_samples
                )
                else global_wr
            )

            return self._score_from_wr(blended_wr)
        except:
            return 0.0

    def _score_from_wr(self, wr: float) -> float:
        """A win rate on the score scale: 50 at the format's mean, 15 points per SD."""
        return max(
            0.0,
            ENGINE_PARAMS.progressive.base_score_offset
            + (
                (wr - self.global_mean)
                / max(ENGINE_PARAMS.progressive.std_floor, self.global_std)
            )
            * ENGINE_PARAMS.progressive.base_score_scale,
        )
