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


def test_same_environment_is_reproducible_under_concurrent_calls():
    expected = simulate_environment(1, sim_seed=77, rounds=4, ticks=2)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda _: simulate_environment(1, sim_seed=77, rounds=4, ticks=2), range(16))
        )

    assert all(result == expected for result in results)


def test_direct_simulation_and_policy_workloads_have_bounded_limits():
    with pytest.raises(ValueError, match="ticks must be between 1 and 100"):
        simulate_environment(1, ticks=101)
    with pytest.raises(ValueError, match="ticks must be between 1 and 10"):
        optimize_policy(1, price_grid=[100], urgency_markdowns=[0], warranty_grid=[0], ticks=11)


def test_social_graph_key_iteration_is_bounded():
    class EndlessGraph(dict):
        def __init__(self):
            super().__init__()
            self.seen = 0

        def items(self):
            for index in range(100_000):
                self.seen += 1
                yield index, []

    graph = EndlessGraph()
    result = simulate_environment(1, rounds=1, ticks=1, social_graph=graph)

    assert result["cohort_size"] == 30
    assert graph.seen == 257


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


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/prompt", {"seed": -1}),
        ("/api/prompt", {"char_ids": [float("inf")]}),
        ("/api/interrogate", {"seed": float("inf")}),
        ("/api/counterfactual", {"sim_seed": float("inf")}),
    ],
)
def test_studio_rejects_non_finite_and_out_of_range_ids(path, body):
    status, response = dispatch_api("POST", path, body)

    assert status == 400
    assert "integer" in response["error"] or "between" in response["error"]


@pytest.mark.parametrize(
    "prior_votes",
    [
        {"9": float("inf")},
        {"9": -1},
        {"101": 1},
        {"9": 1.5},
        {"09": 1, "9": 2},
        {str(index): 1 for index in range(1, 102)},
        [],
    ],
)
def test_studio_rejects_malformed_prior_votes(prior_votes):
    status, response = dispatch_api("POST", "/api/simulate", {"prior_votes": prior_votes})

    assert status == 400
    assert "prior_votes" in response["error"]


def test_studio_rejects_prior_votes_for_missing_characters_and_noncanonical_ids():
    for prior_votes in ({"31": 1}, {" 9": 1}, {"09": 1}):
        status, response = dispatch_api("POST", "/api/simulate", {"prior_votes": prior_votes})

        assert status == 400
        assert "prior_votes" in response["error"]


def test_studio_rejects_unknown_simulation_choices():
    for field, value in (("stage_id", "S999"), ("scenario_id", "SC999"), ("provider", "not-a-provider")):
        status, response = dispatch_api("POST", "/api/simulate", {field: value})

        assert status == 400
        assert field in response["error"]


def test_studio_rejects_non_array_prompt_character_ids():
    status, response = dispatch_api("POST", "/api/prompt", {"char_ids": {"9": 1}})

    assert status == 400
    assert "char_ids" in response["error"]


def test_studio_bounds_character_ids_in_get_paths():
    status, response = dispatch_api("GET", "/api/cohorts/1/character/101")

    assert status == 400
    assert "character id" in response["error"]


@pytest.mark.parametrize("field", ["custom_stage_text", "custom_stimulus"])
@pytest.mark.parametrize("value", [True, 1, 1.5, float("nan"), {"text": "bad"}, ["bad"]])
def test_studio_rejects_non_string_custom_simulation_text(field, value):
    status, response = dispatch_api("POST", "/api/simulate", {field: value})

    assert status == 400
    assert response["error"] == f"{field} must be a string"


@pytest.mark.parametrize("question", [None, True, 42, {"text": "bad"}, ["bad"]])
def test_studio_rejects_non_string_interrogation_questions(question):
    status, response = dispatch_api("POST", "/api/interrogate", {"question": question})

    assert status == 400
    assert response["error"] == "question must be a string"


def test_studio_bounds_interrogation_question_length():
    from human30.studio import MAX_INTERROGATION_QUESTION_LENGTH

    status, response = dispatch_api(
        "POST",
        "/api/interrogate",
        {"question": "?" * (MAX_INTERROGATION_QUESTION_LENGTH + 1)},
    )

    assert status == 400
    assert "question must contain at most" in response["error"]


def test_multi_simulation_preserves_custom_stage_and_prior_votes():
    status, response = dispatch_api(
        "POST",
        "/api/simulate",
        {
            "runs": 2,
            "tick": 7,
            "custom_stage_text": "ROUND18_STAGE_SENTINEL",
            "custom_stimulus": "ROUND18_STIMULUS_SENTINEL",
            "prior_votes": {"9": 1},
        },
    )

    assert status == 200
    scene = response["scene"]
    assert scene["tick"] == 7
    assert scene["stage"]["title"] == "ROUND18_STAGE_SENTINEL"
    assert scene["scenario"]["prompt_stimulus"] == "ROUND18_STIMULUS_SENTINEL"


def test_studio_rejects_multi_simulation_runs_above_engine_limit():
    status, response = dispatch_api("POST", "/api/simulate", {"runs": 11})

    assert status == 400
    assert "runs" in response["error"]


def test_prompt_rejects_non_string_custom_stimulus():
    status, response = dispatch_api("POST", "/api/prompt", {"custom_stimulus": {"bad": True}})

    assert status == 400
    assert response["error"] == "custom_stimulus must be a string"
