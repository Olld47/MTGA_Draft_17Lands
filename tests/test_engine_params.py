"""
tests/test_engine_params.py

The scoring engine's tuning coefficients live in a single frozen annotated
config (ENGINE_PARAMS) and are referenced — never restated — by engine.py.
These tests pin the config structure, docs<->config sync, config<->engine
wiring, and that behaviour moves when a param moves.
"""

import dataclasses
import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.advisor import engine as engine_module
from src.advisor.engine import ENGINE_PARAMS, ENGINE_PARAMS_CALIBRATION, DraftAdvisor

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC = REPO_ROOT / "docs" / "03-business-logic.md"
ENGINE_SRC = (REPO_ROOT / "src" / "advisor" / "engine.py").read_text()


@pytest.fixture
def metrics():
    m = MagicMock()
    m.format_texture = {}
    m.get_metrics.return_value = (55.0, 4.0)
    return m


def _param_fields():
    fields = {}
    for group_name in [f.name for f in dataclasses.fields(ENGINE_PARAMS)]:
        group = getattr(ENGINE_PARAMS, group_name)
        for field in dataclasses.fields(group):
            fields[(group_name, field.name)] = getattr(group, field.name)
    return fields


def test_engine_params_is_frozen_annotated_config():
    assert dataclasses.is_dataclass(ENGINE_PARAMS)
    for group in dataclasses.fields(ENGINE_PARAMS):
        instance = getattr(ENGINE_PARAMS, group.name)
        assert instance.__dataclass_params__.frozen
        for field in dataclasses.fields(instance):
            assert field.type is not None, f"{group.name}.{field.name} is unannotated"


def test_every_param_group_has_docstring():
    for group in dataclasses.fields(ENGINE_PARAMS):
        cls = getattr(ENGINE_PARAMS, group.name).__class__
        assert cls.__doc__, f"{group.name} has no docstring"


def test_engine_params_calibration_debt_documented():
    assert "heuristic" in ENGINE_PARAMS_CALIBRATION.lower()
    assert "docs/03-business-logic.md" in ENGINE_SRC


def test_docs03_references_resolve_to_real_params():
    text = DOC.read_text()
    refs = re.findall(r"ENGINE_PARAMS\.(\w+)\.(\w+)", text)
    fields = _param_fields()
    unresolved = {f"{g}.{f}" for g, f in refs if (g, f) not in fields}
    assert not unresolved, f"docs/03 references unknown params: {unresolved}"


def test_every_param_is_wired_in_engine():
    refs = set(re.findall(r"ENGINE_PARAMS\.(\w+)\.(\w+)", ENGINE_SRC))
    fields = _param_fields()
    unwired = {f"{g}.{f}" for (g, f) in fields if (g, f) not in refs}
    assert not unwired, f"params never read by engine: {unwired}"


def test_off_color_multiplier_reads_from_params(metrics, monkeypatch):
    advisor = DraftAdvisor(metrics, [])
    advisor.main_colors = ["W", "U"]
    advisor.pool_metrics = {"fixing_count": 2}
    card = {"colors": ["R"], "mana_cost": "{1}{R}", "types": ["Creature"]}
    assert advisor._calculate_castability_v5(card, 2) == (0.3, "Off-Color")

    new = replace(
        ENGINE_PARAMS,
        castability=replace(ENGINE_PARAMS.castability, off_color_mult_p2=0.5),
    )
    monkeypatch.setattr(engine_module, "ENGINE_PARAMS", new)
    assert advisor._calculate_castability_v5(card, 2) == (0.5, "Off-Color")


def test_double_pip_guard_reads_fixing_count(metrics):
    advisor = DraftAdvisor(metrics, [])
    advisor.main_colors = ["W", "U"]
    card = {"colors": ["R"], "mana_cost": "{1}{R}{R}", "types": ["Creature"]}
    # Fewer than two fixing sources makes a double pip uncastable.
    for fixers in (0, 1):
        advisor.pool_metrics = {"fixing_count": fixers}
        assert advisor._calculate_castability_v5(card, 2) == (
            0.01,
            "Uncastable (Double Pip)",
        )
    advisor.pool_metrics = {"fixing_count": 2}
    assert advisor._calculate_castability_v5(card, 2) == (0.3, "Off-Color")
