"""Round 2 regression coverage for concurrent and adversarial inputs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from itertools import repeat
import json

import pytest

from human30.environment import simulate_environment
from human30.generator import generate_cohort
from human30.market import optimize_policy
from human30.studio import dispatch_api


def test_same_seed_generation_is_reproducible_under_concurrent_calls():
    with ThreadPoolExecutor(max_workers=8) as pool:
        cohorts = list(pool.map(lambda _: generate_cohort(123), range(8)))

    character_payloads = {
        json.dumps(cohort["characters"], ensure_ascii=False, sort_keys=True)
        for cohort in cohorts
    }
    assert len(character_payloads) == 1


def test_environment_caps_custom_cohorts_and_bounded_graph_inputs():
    oversized = {"seed": 1, "characters": [{"id": index} for index in range(101)]}
    with pytest.raises(ValueError, match="at most 100"):
        simulate_environment(oversized)

    cohort = {"seed": 1, "characters": [{"id": 1}, {"id": 2}]}
    result = simulate_environment(
        cohort,
        rounds=1,
        ticks=1,
        social_graph={1: repeat("invalid")},
    )
    assert result["social_graph"] == {1: [], 2: []}


def test_social_graph_rejects_fractional_and_boolean_persona_ids():
    cohort = {"seed": 1, "characters": [{"id": 1}, {"id": 2}]}
    result = simulate_environment(
        cohort,
        rounds=1,
        ticks=1,
        social_graph={1.5: [2], 1: [2.5, 2], True: [2]},
    )
    assert result["social_graph"] == {1: [2], 2: [1]}


def test_empty_policy_grid_is_rejected_before_default_expansion():
    with pytest.raises(ValueError, match="at least one"):
        optimize_policy(1, price_grid=[])

    status, response = dispatch_api(
        "POST",
        "/api/policy/optimize",
        {"price_grid": [], "urgency_grid": [0.1], "warranty_grid": [0.2]},
    )
    assert status == 400
    assert "at least one" in response["error"]
