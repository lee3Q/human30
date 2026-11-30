"""Round 4 market, optimizer, and Studio route regression tests."""

from __future__ import annotations

from itertools import repeat

import pytest

from human30 import simulate_environment
from human30.market import optimize_policy, simulate_multi_shop_market
from human30.studio import dispatch_api


def test_forum_contagion_is_explicit_and_follows_the_supplied_graph():
    result = simulate_environment(
        1,
        sim_seed=42,
        ticks=2,
        rules={"fee_rate": 0.0, "hidden_defect_rate": 1.0, "word_of_mouth_rate": 1.0},
        social_graph={1: [2]},
    )

    posts = result["ticks"][0]["forum"]["posts"]
    exposures = result["ticks"][0]["forum"]["exposures"]
    assert posts
    assert all(post["sentiment"] == "negative" for post in posts)
    assert all(exposure["target_persona_id"] == 2 for exposure in exposures if exposure["source_persona_id"] == 1)
    assert result["forum_posts"] >= len(posts)


def test_multi_shop_market_is_deterministic_and_rejects_an_empty_market():
    shops = [
        {"shop_id": "budget", "base_price": 92, "reputation": 0.45},
        {"shop_id": "trusted", "base_price": 112, "reputation": 0.85},
    ]
    first = simulate_multi_shop_market(1, shops=shops, sim_seed=7, ticks=2)
    second = simulate_multi_shop_market(1, shops=shops, sim_seed=7, ticks=2)

    assert first == second
    assert first["equilibrium"]["type"] == "bertrand_reputation_differentiated"
    assert sum(first["allocations"].values(), [])
    assert first["aggregate"]["market_coverage"] <= 1.0
    assert all(shop["simulation"]["cohort_size"] == len(shop["customers"]) for shop in first["shops"])
    with pytest.raises(ValueError, match="at least one shop"):
        simulate_multi_shop_market(1, shops=[])


def test_multi_shop_market_rejects_non_finite_shop_inputs_and_oversized_markets():
    with pytest.raises(ValueError, match="base_price"):
        simulate_multi_shop_market(1, shops=[{"shop_id": "bad", "base_price": float("inf")}])
    with pytest.raises(ValueError, match="reputation"):
        simulate_multi_shop_market(1, shops=[{"shop_id": "bad", "reputation": None}])
    with pytest.raises(ValueError, match="at most 64"):
        simulate_multi_shop_market(1, shops=[{"shop_id": str(index)} for index in range(65)])
    with pytest.raises(ValueError, match="shop_id must be a string"):
        simulate_multi_shop_market(1, shops=[{"shop_id": []}])


def test_multi_shop_market_bounds_untrusted_shop_iterables_before_materializing_them():
    with pytest.raises(ValueError, match="at most 64"):
        simulate_multi_shop_market(1, shops=repeat({"shop_id": "unbounded"}))


def test_multi_shop_market_rejects_fractional_and_boolean_iteration_limits():
    for invalid in (1.5, True, 0):
        with pytest.raises(ValueError, match="max_iterations"):
            simulate_multi_shop_market(1, max_iterations=invalid)


def test_policy_optimizer_returns_requested_grid_and_pareto_rows():
    result = optimize_policy(
        1,
        price_grid=[90, 110],
        urgency_markdowns=[0, 0.1],
        warranty_grid=[0.2, 0.8],
        ticks=1,
    )

    assert result["evaluation_count"] == 8
    assert result["pareto_frontier"]
    for row in result["pareto_frontier"]:
        assert row["frontier_rank"] >= 1
        assert row["policy"]["base_price"] in {90.0, 110.0}


def test_policy_optimizer_caps_direct_grid_expansion():
    with pytest.raises(ValueError, match="at most 512"):
        optimize_policy(
            1,
            price_grid=range(32),
            urgency_markdowns=range(32),
            warranty_grid=range(5),
            ticks=1,
        )


def test_policy_optimizer_rejects_non_iterable_direct_grid():
    with pytest.raises(ValueError, match="policy grid must be an iterable"):
        optimize_policy(1, prices=100)


@pytest.mark.parametrize("invalid", [[100, "bad"], [100, True], [100, float("nan")]])
def test_policy_optimizer_rejects_malformed_grid_values(invalid):
    with pytest.raises(ValueError, match="finite numbers"):
        optimize_policy(1, price_grid=invalid)


def test_market_rejects_fractional_simulation_seeds():
    with pytest.raises(ValueError, match="sim_seed"):
        simulate_multi_shop_market(1, sim_seed=1.5)


def test_policy_optimizer_reports_the_bounded_price_it_evaluates():
    result = optimize_policy(
        1,
        price_grid=[-5, 2_000_000_000],
        urgency_markdowns=[0],
        warranty_grid=[0],
        ticks=1,
    )

    assert [row["policy"]["base_price"] for row in result["evaluations"]] == [0.01, 1_000_000_000.0]


def test_studio_market_and_optimizer_routes_return_reproducible_payloads():
    market_status, market = dispatch_api(
        "POST",
        "/api/market",
        {"seed": 1, "sim_seed": 7, "shops": [{"shop_id": "a", "base_price": 95}]},
    )
    assert market_status == 200
    assert market["mode"] == "market"
    assert market["result"]["shops"]

    optimizer_body = {
        "seed": 1,
        "sim_seed": 7,
        "price_grid": [90, 100],
        "urgency_grid": [0, 0.1],
        "warranty_grid": [0.2],
        "ticks": 1,
    }
    first_status, first = dispatch_api("POST", "/api/policy/optimize", optimizer_body)
    second_status, second = dispatch_api("POST", "/api/policy/optimize", optimizer_body)
    assert first_status == second_status == 200
    assert first == second
    assert first["mode"] == "optimizer"
    assert first["pareto_frontier"]


def test_studio_policy_budget_matches_alias_precedence():
    values = list(range(32))
    status, response = dispatch_api(
        "POST",
        "/api/policy/optimize",
        {
            "prices": [100],
            "price_grid": values,
            "urgency_markdowns": values,
            "urgency_grid": [0],
            "warranty_enforcements": [0],
            "warranty_grid": values,
            "ticks": 1,
        },
    )

    assert status == 400
    assert "at most 512" in response["error"]


def test_market_reports_convergence_when_the_iteration_budget_is_one():
    result = simulate_multi_shop_market(1, shops=[{"shop_id": "only"}], max_iterations=1)

    assert result["equilibrium"]["stable"] is True
