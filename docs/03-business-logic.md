# Business Logic & Scoring Specification: "Compositional Brain" (v5.5 Pro)

**Version:** 5.5 | **Architecture:** Pro-Tour Context Engine & Archetype Gravity

> **Calibration debt (read before tuning).** Every tuned number in the *advisor
> engine* sections below lives in **`ENGINE_PARAMS`** (`src/advisor/engine.py`,
> module constant) — this spec references field names, it does not restate
> values. These values are **heuristic hand-tuning with no backtest / regression
> harness**: changing a coefficient (or the branch that consumes it) cannot
> currently be measured against recommendation quality. See
> `ENGINE_PARAMS_CALIBRATION`. If you change a value, change it in exactly one
> place (`ENGINE_PARAMS`), not here and not in the engine body.
>
> **Not covered: §9C (deck score).** The deck score's weights live in
> **`WEIGHTS`** (`src/advisor/deck_scorer.py`), not `ENGINE_PARAMS`, and they
> *are* fitted — to about 915,000 17Lands Premier Draft decks
> (`Tools/DeckScoreFit`). Change a deck-score weight there, in exactly one place,
> and refit rather than hand-tuning it.

---

## 1. Introduction

The v5.5 Engine scores each card in a pack from its win rate in the lane's pair, a power bonus for exceptional cards, one off-color multiplier from pack two, and its value to the best deck the pool can build. Coefficients live in `ENGINE_PARAMS` in `src/advisor/engine.py`, not as literals in the scoring methods.

---

## 2. Lane Detection

`_identify_main_colors` finds the established lane from the cards drafted so far. Its colors set `main_archetype`, the pair whose win rate becomes the base score, and the reference for off-color checks.

## 3. Base Score and Archetype Gravity

`_calculate_base_score` uses `pair_win_rate(card, main_archetype)`, which shrinks the pair's win rate toward the card's overall rate by `n / (n + PAIR_RATE_GAMES)` (1000 games), so a pair with few games does not dominate the score. Both go through `overall_win_rate(card)`, which falls back to `gihwr_estimate` while 17Lands has fewer than 500 games in hand. `_score_from_wr` maps a win rate onto the score scale: `ENGINE_PARAMS.progressive.base_score_offset` (50) at the format's mean, `ENGINE_PARAMS.progressive.base_score_scale` (15) points per standard deviation. When the pair's win rate moves the score by at least `ENGINE_PARAMS.progressive.arch_reason_points` (5.0), the reason names the pair.

## 4. Color Commitment and Castability

Pack 1 has no off-color penalty while the lane is still forming. From pack two, `_calculate_castability_v5` applies one multiplier, `ENGINE_PARAMS.castability.off_color_mult_p2` (0.3), to every off-color card. A card with two or more off-color mana symbols when `pool_metrics["fixing_count"] < 2` is treated as uncastable (`0.01`, `ENGINE_PARAMS.castability.double_pip_reason`). Off-color pip counting uses `off_color_requirements` so hybrid costs need only one payable color. The tiered splash, bomb-splash, premium-removal and greedy-splash rules were removed after 19 sets × 500 simulated drafts showed the single multiplier plus deck value produced decks about as good (`#309`, `#322`).

## 5. Power Bonus and Elite Designation

`z_score` compares the card's `overall_win_rate` to the pack's mean and standard deviation. A card above `ENGINE_PARAMS.progressive.power_bonus_min_z` gains `z_score × 10`, with no separate IWD multiplier (`#323`). A card is marked elite when its Z-score reaches `ENGINE_PARAMS.targets.bomb_z_score` (1.5) and its castability multiplier clears `ENGINE_PARAMS.bomb.elite_castability_floor` (0.4).

## 6. Wheel Chance (Shown, Not Scored)

`_wheel_chance` estimates the return probability from ALSA and the card's rank in the pack, and shows it in the Wheel column without changing the score. Packs with fewer than `ENGINE_PARAMS.wheel.cutoff_pick` (9) cards, and picks at or after 9, show no chance. Only eight-player, one-card drafts get a percentage; the curves assume that format. Rank 0 is scaled by `ENGINE_PARAMS.wheel.rank0_mult` (0.10) and ranks 1–2 by `ENGINE_PARAMS.wheel.rank_top2_mult` (0.40).

## 7. Early Win-Rate Estimates

17Lands hides a card's win rate until it has 500 games in hand. `add_win_rate_estimates` in `src/card_utils.py` fits a line from average pick to win rate on rated cards (0.25 SD earlier per pick, average pick 4.5) and writes the estimate to `gihwr_estimate` — a separate field that never overwrites `gihwr`. `overall_win_rate` reads `gihwr` first and `gihwr_estimate` second. Scores use the estimate; tables show only 17Lands' own numbers. An estimated card gets `ENGINE_PARAMS.progressive.estimate_reason` in its reasons.

## 8. Value to the Deck

`_add_deck_value` (weight `ENGINE_PARAMS.bomb.deck_value_weight`, 1.0) moves each recommendation by `SD(scores) × z(value)` where `value` comes from `marginal_values` — the change in the pool's best quick-build score if that card were picked. Basic lands and uncastable double-pip spells are excluded from `deck_candidates` so deck value cannot promote them. The calculation is memoized on `(metrics, pool, pack)` and invalidates when copy counts or ratings change. A reason of "Better/Worse for the deck" is added when the shift reaches `ENGINE_PARAMS.progressive.arch_reason_points` (5.0).

## 9. Removed Heuristics

The measured-data replay sequence (`#256`–`#275`, `#297`–`#302`, `#320`–`#324`) removed the separate bonuses for creatures, removal, fixing, two-drops and high IWD, the composition multipliers, the on-lane bonus, pack-1 off-color pressure, Curve Too Heavy, Removal Saturated, Synergy/Glue, VOR, late-signal capitalization, the 0.8x wheel multiplier, the Tempo build, and the second-place promotion of Safe Core. See `docs/agents/` experiments and `Tools/AdvisorReplay` for the underlying measurements.

---

## 10. Interactive Deck Building & AI Optimization

### A. Frank Karsten Mana Base Engine ("Auto-Lands")

Auto Lands assigns basic lands to meet the deck's colored mana requirements.

- **Pip Volume Calculation:** Counts the exact number of specific colored mana symbols.
- **Universal Fixer Detection:** Explicitly identifies Treasure-makers, Fetchlands, and "Any Color" dorks.
- **Hybrid Mana Resolution:** Pays hybrid mana (e.g., `{W/U}`) with a color the deck already plays; `{2/U}` and `{U/P}` never force a color. Castability, splash checks, mana allocation and deck labels share these rules; see [hybrid-mana.md](hybrid-mana.md).
- **Allocation (4.33):** Auto Lands uses the pip-based mana allocation rule directly, without simulating land permutations. It fills `max(0, 40 − spell copies)` land slots, retains nonbasics that fit, moves trimmed nonbasic copies to the sideboard, and replaces the basics.
- **Splash Starvation Protection:** Strictly caps basic land allocations for splash colors to prevent main-color starvation.

### B. Monte Carlo Simulation

Evaluates the user's custom deck by running a 10,000-game Monte Carlo simulation.

- Simulates every card copy for decks of 40 cards or more; larger decks are no longer truncated to 40 (4.33). Decks smaller than 40 are not simulated.
- Applies pro-level London mulligan heuristics.
- Calculates probabilities for `cast_t2/t3/t4`, Mana Screw, Mana Flood, and Color Screw.
- **Mana filters** (Prophetic Prism, Chromatic Star), whose mana abilities cost as much mana as they make, count toward the colors a deck can cast but not toward its mana. Signets, Sol Ring, mana dorks and Treasure makers stay ramp.
- **Repeatable results:** Every deck uses the same fixed random seed, and cards are put in a canonical order first, so a deck always gets the same results and card order or names don't change them.

### C. Deck Score & Estimated Record

The deck builder ranks its candidate builds by a deck score. The score is
`BASE_SCORE` plus one term per feature in `WEIGHTS`, all in
`src/advisor/deck_scorer.py`:

`75 + 12 × card quality + 3.1 if two colors or fewer − 2.5 per missing fixing card − 10 per missing spell`

Twelve points are one standard deviation of card quality, so every other weight
is expressed in the same unit — what the feature is worth, measured in card
quality.

- **Card quality** is the mean **overall** win rate of the deck's spells, in
  standard deviations from the format mean. A card's win rate *in the deck's
  pair* is deliberately not used: that number also carries how the pair does as
  a whole, so scoring builds of different pairs on it over-rewarded the pair.
  A card with no overall rate falls back to `get_card_rating()`, and the
  builders still use the pair rate to choose cards within a pair.
- **Missing fixing:** for decks of 3+ colors, fixing cards short of one per
  color beyond the first.
- **Missing spells:** spells short of a full deck for the pool size, less one.

`deck_features()` returns the per-feature values; `calculate_holistic_score()`
folds them through `WEIGHTS` and renders `NOTES` as the human-readable
breakdown (`Rock-Solid Mana`, `Greedy Mana Strain`, `Incomplete Deck`).
Card quality is the base of the score, so it gets no note.

The weights were fit to about 915,000 17Lands Premier Draft decks over twenty
sets, comparing players of similar skill (`Tools/DeckScoreFit`). Curve, evasion
and tribal adjustments were worth about zero once card quality was counted, so
the score leaves them out — and so was a bonus for a 3+ color deck with domain
payoffs and four fixing cards, which is why it no longer exists. The
missing-fixing weight is fit instead to which candidate builds drafters chose;
see [the deck builder's suggestions before and after](logs/deck-builder-before-after.md).

Because these weights were fitted rather than hand-tuned, changing one means
refitting — not eyeballing. (They are not part of `ENGINE_PARAMS`; see the
calibration note at the top of this document.)

The Monte Carlo simulation's rates are shown with each build and don't change its score.

The **estimated record** (`[Est: 3.5 wins]`) is the expected number of wins for a deck of that score. The score is converted to a game win rate by a fitted logistic map (`WIN_LOG_ODDS_AT_BASE` at `BASE_SCORE`, plus `WIN_LOG_ODDS_PER_POINT` per point above it), and `estimate_record()` then computes expected wins for the event shape: in Premier Draft, an event that ends at 7 wins or 3 losses (`expected_wins(7, 3)`); in Traditional Draft, three best-of-three matches (the chance of winning two games out of three).

### D. On-Demand AI Auto-Optimizer

The deck builder ranks its candidate builds by a deck score:

`75 + 12 × card quality + color adjustment − 2.5 per missing fixing card − 10 per missing spell`

- **Card quality** is the mean overall win rate of the deck's spells, in standard deviations from the format mean. The scorer uses its rating fallback when overall data is missing. The builders also use pair win rates to choose cards within a pair.
- **Color adjustment** is 0 for up to two colors with no splash, −1.5 plus another −0.4 per splash spell copy for up to two main colors with a splash, −3.3 for three main colors, and −5.0 for three main colors with a splash or at least four main colors. A spell counts once per copy if its card colors include any declared splash color. The splash terms appear together in the deck's score notes.
- **Missing fixing:** for decks of 3+ colors, fixing cards short of one per color beyond the first.
- **Missing spells:** spells short of a full deck for the pool size, less one.

The weights were fit to about 915,000 17Lands Premier Draft decks over twenty sets, comparing players of similar skill (`Tools/DeckScoreFit`). Curve, evasion, tribal and supported-domain adjustments were worth about zero once card quality was counted, so the score leaves them out. Version 4.33 switched the fit to overall ratings and removed the supported-domain bonus. Version 4.34 uses decks of up to two colors as the baseline and refits the color adjustments and score-to-record calibration. The missing-fixing weight is fit instead to which candidate builds drafters chose; see [the deck builder's suggestions before and after](logs/deck-builder-before-after.md).

Since 4.33, the Monte Carlo simulation's rates are shown with each build and don't change its score; color screw, mana screw and flood penalties are removed.

Draft suggestions generate Consistent, splash and Domain / Soup candidates; the Tempo candidate is removed in 4.33. The best Safe Core is promoted to first place only when within six score points of the leader; otherwise it stays in score order. There is no longer a separate promotion to second place. Sealed Studio still generates its Aggro/Tempo shell using the quick curve builder.

The **estimated record** (`[Est: 3.5 wins]`) converts the score to game-win log odds using `0.1503 + 0.05048 × (score − 75)`. It then estimates wins in a Premier Draft event that ends at 7 wins or 3 losses, or in three best-of-three Traditional Draft matches.

Version 4.35 adds a deck-value helper for advisor development. For each distinct card in a pack, it measures how much adding one copy changes the pool's best quick-build score. It tries consistency, curve, splash and soup builds. Early pools receive colorless three-mana creatures rated at the set mean, starting with 22 before the first pick and reaching zero by the last. Both sides of a comparison use the same fillers. Stacked pool entries contribute every copy, and a supplied tier list can rate a card that lacks win-rate data. Live draft picks continue to use the existing advisor score.

### D. On-Demand AI Auto-Optimizer

The Auto-Optimize button makes one swap, **Power Up**, in a background task.

- The two colors with the most mana symbols among the deck's spell copies determine the GIH win-rate table. Equal pip counts follow WUBRG order. Sideboard spells may use any active spell color, including a splash. Each spell uses its pair rating when available, then its All Decks rating. The lowest-rated main-deck spell and the highest-rated eligible sideboard spell exchange one copy only when both have data and the incoming rate is higher.
- No simulation chooses the swap. The resulting deck is simulated over 10,000 games for display.
- Through 4.34 the button simulated up to six kinds of one-card change (Power Up, Curve Lower, 16 or 18 lands, Fix Mana Base, Optimize Mana) over 500 games each and kept the best by a weighted fitness. On 346,299 17Lands decks from 19 sets, always making the Power Up swap raised the deck score by 0.75 win rate points [0.70, 0.79] more than that. A rerun on 345,704 fresh decks repeated it with the guard: +0.75 [0.71, 0.80] over the old button. The guard blocks a swap in 0.84% of decks; on those the plain swap lowered the score by 0.16 on average. A second rerun on 4.34's deck score (with the splash price), 208,567 more fresh decks from 14 sets, gave +0.72 [0.68, 0.77]; the guard blocked 0.95% of swaps, which lowered the score by 0.17 on average. The deck score can't price lands, so the land swaps that were dropped are unjudged; Auto Lands handles the mana base.

---

## 11. Post-Draft Analysis & Dashboard

Transitions into a Post-Draft Recap tracking:

- **Holistic Pool Grading:** Evaluated on a realistic 100-point scale.
- **Steals & Reaches:** Compares exact Pack/Pick against global ALSA/ATA. The pack-1 "wheel" discount lives in `ENGINE_PARAMS.wheel` (pick cutoff, rank multipliers, and the wheeling-card multiplier) and is driven by `WHEEL_COEFFICIENTS` in `src/constants/wheel.py` (re-exported by the `src/constants` package aggregator).
- **Tribal Synergy:** Dynamically queries the MTGA SQLite database for `SubType` enumerators to highlight tribal synergies.

---

## 12. Sealed Studio & Shell Generation

Added in v4.15, the application includes a dedicated workspace for Sealed deckbuilding.

- **AI Shell Generator:** Because Sealed pools contain 90+ cards, it's difficult to find the correct lane manually. The AI evaluates the pool and generates the Top 3 mathematically optimal 40-card shells on demand:
  1. **Safe 2-Color:** The best 2-color pair, built from its strongest playables.
  2. **Greedy Splash:** Automatically forces the best off-color Bomb into the deck, adding the pool's useful fixing lands. Its score uses the same splash adjustment as draft suggestions.
  3. **Aggro/Tempo:** Filters the secondary best color pair through a strict CMC penalty to build a low-to-the-ground deck.
- **Visual Deckbuilder:** A 1-to-1 recreation of the MTGA client's column-based (CMC sorted) drag-and-drop workspace, complete with real-time image caching via the `ThreadPoolExecutor`.


## 12. Evidence and Historical Rating Models

The [six-rule experiment](../experiments/2026-11-03-rule-targets/RESULTS.md)
adds creature, removal and early-play shortfall tests to the original three
rules. Its supported associations do not establish the advisor's multiplier
sizes or show that the thresholds themselves improve picks.

The [rating experiment](../experiments/2026-11-03-rating-parts/RESULTS.md)
compares predictions for held-out two-color decks with folds grouped by draft.
The [pair-parts experiment](../experiments/2026-11-08-pair-parts/RESULTS.md)
separates a pair's overall level from a card's fit within it. Whole-deck
prediction and within-pack ranking answer different questions; these results
do not directly prescribe replacement pick weights.

The tools retain the pre-4.32 shrunk rating under the historical name `engine`
so committed reports remain reproducible. The current advisor's unshrunk pair
rate corresponds to the `no-shrinkage` variant, not that historical baseline.


The [joint-removal replay](../experiments/2026-11-15-joint-removals/RESULTS.md)
compares the combined simplifications with an earlier engine. Its pools used
card-column order, and whole-format ratings include the replayed drafts.
The [lane-accuracy experiment](../experiments/2026-11-15-lane-accuracy/RESULTS.md)
measures agreement with the colors drafters played, not the best possible colors.
It identified the pool-order discrepancy fixed in AdvisorReplay for 4.33.
The live lane rule is unchanged; a stronger card-count yardstick in this
experiment is not a shipped replacement.

AdvisorReplay's holdout mode compares ratings rebuilt from the same game dump
with and without the sampled drafts' games. Its draft simulation lets each
advisor pick from the logged packs, models wheel swaps, and uses the base scorer
to grade both resulting decks. The simulation reports estimated game win rates
under those assumptions. See the [AdvisorReplay guide](../Tools/AdvisorReplay/README.md).
