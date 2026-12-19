import gzip
import json
import os

import pytest

import replay

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
DATASET = os.path.join(ROOT, "tests", "data", "MKM_PremierDraft_Data_2024_5_3.json")


@pytest.fixture(scope="module")
def app():
    return replay.App(DATASET)


@pytest.fixture(scope="module")
def names(app):
    """Card names from the dataset, commons and uncommons first."""
    cards = app.dataset.get_card_ratings().values()
    return sorted(c["name"] for c in cards if c.get("rarity") in ("common", "uncommon"))


def draft(names, n_picks, pack_size=5):
    """A draft that takes the first card of each pack."""
    picks = []
    for i in range(n_picks):
        pack = names[i : i + pack_size]
        picks.append([1 + i // 14, 1 + i % 14, pack[0], pack, [p[2] for p in picks]])
    return {
        "id": "d1",
        "skill": 0.6,
        "games": 100,
        "wins": 7,
        "losses": 2,
        "picks": picks,
    }


def test_ranks_and_regret_of_each_pick(app, names):
    result = replay.replay_draft(app, draft(names, 3), replay.Counter())
    assert len(result["picks"]) == 3
    for pack, pick, rank, regret, gihwr_rank in result["picks"]:
        assert 0 <= rank < 5 and 0 <= gihwr_rank < 5
        assert regret >= 0 and (rank > 0 or regret == 0)
    # Too few cards for a deck.
    assert result["deck_score"] is None


def test_pool_is_in_pick_order():
    pool = replay.in_pick_order([], ["B"])
    pool = replay.in_pick_order(pool, ["A", "B"])
    # No row for the next pick: both new cards go after the known ones.
    assert replay.in_pick_order(pool, ["A", "A", "B", "C"]) == ["B", "A", "A", "C"]


def test_advisor_sees_the_pool_in_pick_order(app, names, monkeypatch):
    seen = []
    monkeypatch.setattr(
        app, "advise", lambda pack, pool, *a: seen.append([c["name"] for c in pool]) or {}
    )
    d = draft(names[::-1], 4)
    for pick in d["picks"]:
        pick[4] = sorted(pick[4])  # as the dump lists it
    replay.replay_draft(app, d, replay.Counter())
    assert seen[-1] == [p[2] for p in d["picks"][:3]]


def test_scores_a_full_pool(app, names):
    result = replay.replay_draft(app, draft(names, 30), replay.Counter())
    assert result["deck_score"] > 0
    assert 0 < result["pool_gihwr"] < 100


def test_skips_cards_missing_from_the_dataset(app, names):
    d = draft(names, 2)
    d["picks"][0][2] = "Not A Card"
    skipped = replay.Counter()
    assert len(replay.replay_draft(app, d, skipped)["picks"]) == 1
    assert skipped == {"taken card not in dataset": 1}


def test_command_line(tmp_path, names):
    drafts = tmp_path / "drafts.json.gz"
    with gzip.open(drafts, "wt") as f:
        json.dump([draft(names, 3)], f)
    out = tmp_path / "results" / "head.json"  # as in the workflow
    replay.main(
        [
            "--src",
            ROOT,
            "--drafts",
            str(drafts),
            "--dataset",
            DATASET,
            "--set",
            "MKM",
            "--label",
            "head",
            "--out",
            str(out),
        ]
    )
    result = json.loads(out.read_text())
    assert (result["set"], result["label"]) == ("MKM", "head")
    assert [d["id"] for d in result["drafts"]] == ["d1"]


def test_rank_and_regret():
    scores = {"a": 3.0, "b": 1.0, "c": 2.0}
    assert [replay.rank_of(scores, n) for n in "abc"] == [0, 2, 1]
    assert replay.regret(scores, "a") == 0
    assert replay.regret(scores, "b") == pytest.approx(2 / 0.8165, rel=1e-3)


def test_replay_binds_advisor_api_from_real_modules(app):
    """Replay binds every advisor symbol from the module that owns it.

    It used to reach all six through src.card_logic, which the desktop branch
    stopped re-exporting (import cycles). A presence-only check would let a
    wrong callable pass CI and quietly produce bad deck results, so assert
    identity for each one. The four builders are bound lazily in quick_build
    so old app copies without src.mana_cost can still be replayed; exercise
    that path too.
    """
    from src.advisor.deck_scorer import (
        calculate_holistic_score,
        identify_top_pairs,
    )

    assert app.card_logic.identify_top_pairs is identify_top_pairs
    assert app.card_logic.calculate_holistic_score is calculate_holistic_score

    # Trigger the lazy binding, then check each builder against its owner.
    from src.advisor import deck_builder

    app.quick_build(_SAMPLE_POOL)
    for name in (
        "build_variant_consistency",
        "build_variant_curve",
        "build_variant_greedy",
        "build_variant_soup",
    ):
        assert getattr(app.card_logic, name) is getattr(deck_builder, name), name


_SAMPLE_POOL = [
    {
        "name": f"Card {i}",
        "colors": ["W", "U"],
        "types": ["Creature"],
        "mana_cost": "{1}{W}",
        "cmc": 2,
        "deck_colors": {"All Decks": {"gihwr": 55.0}},
    }
    for i in range(15)
]


def test_app_facade_defers_the_builders():
    """The four variant builders are bound lazily, not in App.__init__.

    deck_builder imports src.mana_cost at module load. Copies of the app from
    before that module existed are still replayed via --src; deferring the
    builders to quick_build() keeps those copies replayable without --simulate.
    Use a fresh App: the module-scoped fixture is shared with tests that call
    quick_build() and would already have populated the facade.
    """
    fresh = replay.App(DATASET)
    for name in (
        "build_variant_consistency",
        "build_variant_curve",
        "build_variant_greedy",
        "build_variant_soup",
    ):
        assert name not in vars(fresh.card_logic), name


def test_builder_api_falls_back_to_card_logic_on_old_copies(app, monkeypatch):
    """Old copies predate src.mana_cost and re-export builders on card_logic.

    _builder_api() probes for that module so replaying an old copy via --src
    does not abort in App.__init__ or quick_build with ModuleNotFoundError.
    """
    import builtins

    from src import card_logic

    real_import = builtins.__import__

    def no_mana_cost(name, *args, **kwargs):
        if name == "src.mana_cost" or name.startswith("src.mana_cost."):
            raise ModuleNotFoundError("No module named 'src.mana_cost'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_mana_cost)
    # This branch deliberately stopped re-exporting; an old copy still has
    # them on card_logic, so stand in for that shape.
    from src.advisor import deck_builder

    for name in (
        "build_variant_consistency",
        "build_variant_curve",
        "build_variant_greedy",
        "build_variant_soup",
    ):
        monkeypatch.setattr(card_logic, name, getattr(deck_builder, name), raising=False)

    builder, builders = app._builder_api()
    assert builder is None
    for name in (
        "build_variant_consistency",
        "build_variant_curve",
        "build_variant_greedy",
        "build_variant_soup",
    ):
        assert builders[name] is getattr(card_logic, name), name
