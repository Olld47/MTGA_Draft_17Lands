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

The v5.5 Engine abandons rigid heuristics in favor of a fluid, context-aware model. It simulates high-level drafting by shifting its focus from global card quality to specific archetype performance as the draft progresses, while enforcing a sliding commitment curve to prevent late-draft indecision.

---

## 2. Lane Detection (Sunk Cost Evasion)

The engine does not "lock in" colors based on the first few picks. It uses recency bias to ensure that recent high-quality picks outweigh early mistakes.

- **Formula:** `Score = Base Z-Score * Recency Multiplier`
- **Recency Multiplier:** scales linearly from `ENGINE_PARAMS.lane.recency_base`x for the first drafted card up to `ENGINE_PARAMS.lane.recency_base` + `ENGINE_PARAMS.lane.recency_range`x for the most recent card.
- **Effect:** If you pivot from Red to Blue in Pack 2, the "Gravity" of your Red picks decays rapidly, allowing the Advisor to suggest the correct Blue cards for your current UX reality.

---

## 3. Archetype Gravity (Pair Performance)

Instead of evaluating a card globally (e.g., its win rate across all 17Lands users), the engine identifies your leading "Color Pair" (e.g., Blue-Black/UB) and prioritizes data for that specific pairing.

- **Gravity Logic:** The engine scores all 10 possible color pairs based on the weighted power of cards in your pool and the presence of "Gold" cards that reward specific pairs.
- **Progressive Weighting:** the archetype weight starts at `ENGINE_PARAMS.progressive.arch_weight_base` (global win rate dominates early) and grows by `ENGINE_PARAMS.progressive.arch_weight_ramp` per pick, capped at `ENGINE_PARAMS.progressive.arch_weight_max`; archetype stats are ignored below `ENGINE_PARAMS.progressive.min_arch_samples` samples.
- **No Synergy bonus.** A separate archetype-synergy multiplier was removed: replaying 15,000 drafts showed switching it off left the advisor's agreement with drafters, and its relation to event wins, unchanged (upstream `e51783c`). The pair weight above already carries a card's archetype performance.

---

## 4. Color Commitment and Castability

Pack 1 carries **no off-color penalty**. Replaying 15,000 drafts showed the
pack-1 sliding scale did not change the advisor's picks, so it was removed
(upstream `e51783c`); a drafter should take the best card while the lane is
still open. Off-color discipline starts in pack 2.

| Phase      | Logic Name | Behavior                                                                                       |
| :--------- | :--------- | :--------------------------------------------------------------------------------------------- |
| **Pack 1** | Stay Open  | No penalty at any pick.                                                                        |
| **Pack 2** | Soft Lock  | Off-color cards drop to `ENGINE_PARAMS.castability.off_color_mult_p2` unless they are bombs (splash rules in §8). |
| **Pack 3** | Hard Lock  | Off-color cards drop to `ENGINE_PARAMS.castability.off_color_mult_p3` so the pool stays playable. |

A double-pip off-lane card with fewer than
`ENGINE_PARAMS.castability.double_pip_fixing_floor` fixing sources is treated as
uncastable (`ENGINE_PARAMS.castability.uncastable_double_pip_mult`).

**Late-signal capitalization was removed.** The pack-1 "this card fell later
than its ALSA" bonus did not change the advisor's picks in the same replay and
is gone; the wheel percentage in §6 is still shown for information.

---

## 5. Compositional Math & Dynamic Needs

Modern Limited is dictated by "Mana Velocity" and "Mana Stability."

- **Velocity Target:** `ENGINE_PARAMS.targets.target_early_plays`+ "Early Plays" (CMC ≤ `ENGINE_PARAMS.targets.early_cmc_max` Creatures or cheap interaction).
- **Velocity Hunger:** The engine projects your final early-play count based on your current pool relative to the remaining picks in the draft. If the projection is below target entering Pack 2, early plays receive a "Critical: Needs 2-Drops" multiplier up to `1.0 + ENGINE_PARAMS.composition.early_plays_mult_cap`, scaled by `ENGINE_PARAMS.composition.early_plays_scale` per missing early play (Pack 1 gets the milder `ENGINE_PARAMS.composition.early_plays_pack1_mult`).
- **No top-heavy penalty.** The "Curve Too Heavy" dampener (0.7x for expensive cards after four heavy drops) was removed: it did not change the advisor's picks in a 15,000-draft replay (upstream `e51783c`). The creature, removal, fixing and early-play needs below remain.
- **Dynamic Fixing Hunger:** The engine actively monitors whether you are drafting a highly synergistic 2-color deck, or moving towards a "Good Stuff" 3/4-color splash strategy. If the number of drafted off-color playables exceeds your dedicated fixing tools (dual lands, treasures, dorks) by Pack 2, fixing cards receive a massive `ENGINE_PARAMS.composition.fixing_hunger_mult` "Critical: Needs Fixing" multiplier.

---

## 6. Wheel Chance (Shown, Not Scored)

The engine estimates each card's chance of coming back from its ALSA and its rank in the pack, and shows it in the Wheel column. It doesn't change the card's score. Packs with fewer than 9 cards, and picks 9 and later, show no chance. The existing curves assume eight-player, one-card picks: Pick-Two and other pod sizes show no percentage until a suitable model exists. This does not disable the scanner's pack-return tracker.

**Removed rules.** Two heuristic blocks that used to live here were deleted
after the same replay showed they did not change the picks: **Value Over
Replacement** (and the format-texture count only it read) and **Archetype
Glue** (a common/uncommon lane-overperformance bonus). Cards are judged by their
win rates and the need multipliers in §5, not by a separate role-scarcity or
glue score.

---

## 7. Semantic Role Analysis (Interaction)

The app parses Scryfall community tags to understand a card's functional role. The artifact, graveyard and counters synergy multipliers and their three ETL tag queries were removed in 4.32 because those tags were absent from the checked datasets. Custom datasets carrying those tags no longer receive the corresponding bonuses.

- **Hard Removal Quota:** Targets `ENGINE_PARAMS.targets.target_hard_removal`+ removal spells. If the pool is lacking entering Pack 2, interaction cards receive a `ENGINE_PARAMS.composition.removal_hunger_mult` panic multiplier. The opposite rule — a "Removal Saturated" penalty once the quota was exceeded — was removed (upstream `e51783c`): past the quota, another removal spell is judged like any other card.
- **Trick Diminishing Returns:** documented intent — combat tricks and Auras are intended to be capped with a diminishing-returns penalty, but that branch is **not yet wired into `engine.py`** (no trick cap currently exists; the tuning constant is deliberately absent from `ENGINE_PARAMS` until the feature lands).

---

## 8. True Bomb Detection (IWD Injection)

- **Logic:** A card is tagged as a **TRUE BOMB** only if its Z-Score is above `ENGINE_PARAMS.bomb.iwd_bomb_z` AND its **Improvement When Drawn (IWD)** is above `ENGINE_PARAMS.targets.iwd_premium_threshold`%. TRUE BOMBs then multiply their power bonus by `ENGINE_PARAMS.bomb.iwd_mult`, where the raw power bonus itself scales as Z × `ENGINE_PARAMS.bomb.power_bonus_scale` once Z clears `ENGINE_PARAMS.bomb.power_bonus_min_z`.
- **Effect:** Distinguishes between "Great Filler" and "Game-Warping Power." These cards receive a power bonus that overrides the Sliding Commitment Curve, allowing for late-draft splashes (`ENGINE_PARAMS.targets.bomb_z_score` marks the elite threshold for both TRUE BOMB and the splash rules below).
- **Splash tiers** (per `ENGINE_PARAMS.castability`): bombs splash at `ENGINE_PARAMS.castability.bomb_splash_mult_p2` / `ENGINE_PARAMS.castability.bomb_splash_mult_p3` once fixing clears `ENGINE_PARAMS.castability.splash_fixing_floor_p2` / `ENGINE_PARAMS.castability.splash_fixing_floor_p3`; premium removal splashes at the same tier; a greedy two-pip bomb splashes at `ENGINE_PARAMS.castability.greedy_splash_mult` with `ENGINE_PARAMS.castability.greedy_fixing_floor` fixing; a single off-lane pip with dedicated fixing splashes at `ENGINE_PARAMS.castability.splashable_mult`. Double off-lane pips with no fixing are uncastable (`ENGINE_PARAMS.castability.uncastable_double_pip_mult`).

---

## 9. Value to the Deck

The score also asks how much each card would add to the deck the pool can make.

- **Deck value:** V(pool) is the deck score (section 10C) of the best of Suggest Deck's quick builds for the pool. These are the consistency, curve and greedy builds for each leading color pair, plus the soup build. Splash colors are priced as Suggest Deck prices them. A card's value to the deck is V(pool + card) − V(pool).
- **Early picks:** Until the pool is full, it is padded with stand-in cards so the builds always have about 23 spells to choose from. There are `round(23 × (41 − cards taken) / 42)` of them: 22 at the first pick, none at the last. Each is a colorless 3-mana creature rated at the set's average GIH WR. Early on, a card adds value when it beats an average card and fits the pool's colors; the padding fades out as real cards replace it.
- **Blend.** Basic lands and spells marked **Uncastable (Double Pip)** keep their original scores. For the remaining distinct cards, multiply each deck value's z-score by the standard deviation of the original scores (weight `1.0`). If all scores are tied, use a scale of one point. Cards without a value keep their scores. Equal deck values leave the order unchanged. Moves of at least five points appear in the card's reasons, for example **Better for the deck (+7.4)**. Scores can drop below zero.
- The experiments below measured the original blend before the 4.36 exclusions for basic lands and uncastable spells.
- **Evidence:** 17Lands ratings were split by draft into two halves. With and without this term, the advisor drafted 500 fresh drafts per set in 19 sets on one half, and the other half judged its decks (run 46734820138). Weight 1 raised the simulated decks' win rate by 0.80 points (45 standard errors), positive in every set. Rerun on 4.35, with the helper as released, every draft's result repeated (run 47402320882). Rank regret, which measures how far below the advisor's top card the drafters' own picks fell, did not get worse (−1.2 SEs). The deck score values nonbasic lands at zero in a deck of two colors or fewer, and the term drafts about one fewer land card per draft. Priced by their 17Lands draw effect against the basics they replace (run 46782062870), the lands its decks give up cost 0.27 points, so the gain net of lands is 0.53 points (24 SEs). A land term in deck value is the planned follow-up.
- **Cost.** About 0.25 s per pick on average (0.6 s at the 95th percentile). A refresh can reuse the last calculation when the metrics object, pool and pack are unchanged. A change to a copy count or a card's ratings invalidates the calculation.

---

## 10. Interactive Deck Building & AI Optimization

### A. Frank Karsten Mana Base Engine ("Auto-Lands")

Users can click a single button to perfectly balance their lands using Pro-Tour heuristics:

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
