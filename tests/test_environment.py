"""Stdlib tests for the Codbeing x Human30 environment lab."""

import json
import unittest

from human30 import compare_environments, derive_judgment_state, load_cohort, simulate_environment
from human30.studio import dispatch_api


class EnvironmentLabTests(unittest.TestCase):
    def test_judgment_state_is_bounded_and_layered(self):
        character = load_cohort(1)["characters"][0]
        state = derive_judgment_state(character, seed=1)
        self.assertEqual(state["persona_id"], character["id"])
        self.assertGreater(state["budget"], 0)
        for key in ("urgency", "trust_memory", "risk_tolerance", "fairness_sensitivity"):
            self.assertGreaterEqual(state[key], 0)
            self.assertLessEqual(state[key], 1)
        self.assertEqual(state["source_layers"], ["body", "memory", "identity", "korea"])

    def test_same_seed_is_byte_for_byte_reproducible(self):
        first = simulate_environment(1, sim_seed=77, rounds=4, ticks=3)
        second = simulate_environment(1, sim_seed=77, rounds=4, ticks=3)
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))

    def test_multi_round_events_include_proposal_counter_and_rejection(self):
        result = simulate_environment(
            1,
            sim_seed=4,
            rounds=4,
            ticks=1,
            rules={"fee_rate": 0.3, "hidden_defect_rate": 0.0},
        )
        events = result["ticks"][0]["events"]
        self.assertTrue(events)
        self.assertTrue({event["action"] for event in events} & {"proposal", "rejection", "counter_offer"})
        self.assertEqual(len(result["judgment_states"]), 30)
        self.assertTrue(result["social_graph"])

    def test_counterfactual_diff_has_persona_and_causal_math(self):
        result = compare_environments(
            1,
            baseline_rules={"fee_rate": 0.2, "warranty_enforcement": 0.1},
            intervention_rules={"fee_rate": 0.0, "warranty_enforcement": 0.9, "urgency_markdown": 0.1},
            sim_seed=42,
            rounds=4,
            ticks=2,
        )
        diff = result["diff"]
        self.assertEqual(diff["settlement_rate_delta"], round(
            result["intervention"]["settlement_rate"] - result["baseline"]["settlement_rate"], 6
        ))
        self.assertIn("by_reason", result["causal_failure_attribution"])
        for row in diff["persona_flips"]:
            self.assertIn("why", row)
            self.assertIn("baseline", row)
            self.assertIn("intervention", row)

    def test_boolean_policy_diff_and_defect_attribution_are_preserved(self):
        result = compare_environments(
            1,
            baseline_rules={"certified_quality": False, "hidden_defect_rate": 0.4},
            intervention_rules={"certified_quality": True, "hidden_defect_rate": 0.0},
            sim_seed=42,
            rounds=4,
            ticks=2,
        )
        self.assertIs(result["diff"]["rule_delta"]["certified_quality"], True)
        self.assertTrue(any(row["why"] == "defect_risk_reduction" for row in result["diff"]["persona_flips"]))

    def test_hidden_defect_word_of_mouth_reaches_next_tick(self):
        result = simulate_environment(
            1,
            sim_seed=3,
            rounds=4,
            ticks=2,
            rules={"hidden_defect_rate": 1.0, "word_of_mouth_rate": 0.7},
        )
        shock_events = [
            event
            for tick in result["ticks"]
            for event in tick["events"]
            if event["action"] == "hidden_defect_shock"
        ]
        self.assertTrue(shock_events)
        self.assertTrue(result["ticks"][1]["word_of_mouth_signals"])

    def test_zero_social_density_has_no_edges_or_contagion_exposures(self):
        result = simulate_environment(
            1,
            sim_seed=3,
            rounds=4,
            ticks=1,
            rules={"social_graph_density": 0.0, "hidden_defect_rate": 1.0, "word_of_mouth_rate": 0.0},
        )

        self.assertEqual(sum(len(neighbors) for neighbors in result["social_graph"].values()), 0)
        self.assertEqual(result["forum"]["exposure_count"], 0)

    def test_studio_rejects_non_object_environment_rules(self):
        status, response = dispatch_api(
            "POST",
            "/api/environment",
            {"baseline_rules": [], "intervention_rules": {}},
        )
        self.assertEqual(status, 400)
        self.assertIn("JSON objects", response["error"])

        status, response = dispatch_api(
            "POST",
            "/api/environment",
            {"baseline_rules": {"fee_rate": []}},
        )
        self.assertEqual(status, 400)
        self.assertIn("fee_rate", response["error"])

    def test_environment_ignores_malformed_social_graph_edges(self):
        result = simulate_environment(
            1,
            sim_seed=11,
            rounds=1,
            ticks=1,
            social_graph={1: "2", "invalid": [2], 2: [None, "bad", 1, 999999]},
        )

        self.assertEqual(result["social_graph"][1], [2])
        self.assertEqual(result["social_graph"][2], [1])

    def test_custom_cohort_rejects_invalid_and_duplicate_persona_ids(self):
        with self.assertRaisesRegex(ValueError, "duplicate persona id"):
            simulate_environment({"seed": 1, "characters": [{"id": 1}, {"id": 1}]})
        with self.assertRaisesRegex(ValueError, "persona id must be an integer"):
            simulate_environment({"seed": 1, "characters": [{"id": "unknown"}]})
        for persona_id in (0, -1, 101):
            with self.assertRaisesRegex(ValueError, "persona id must be between 1 and 100"):
                simulate_environment({"seed": 1, "characters": [{"id": persona_id}]})

    def test_studio_rejects_non_object_json_body_and_expensive_policy_grid(self):
        status, response = dispatch_api("POST", "/api/environment", [])
        self.assertEqual(status, 400)
        self.assertIn("JSON object", response["error"])

        status, response = dispatch_api(
            "POST",
            "/api/policy/optimize",
            {
                "price_grid": list(range(33)),
                "urgency_grid": [0, 0.1],
                "warranty_grid": [0.2],
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("at most 32", response["error"])

    def test_studio_rejects_unbounded_simulation_and_market_inputs(self):
        status, response = dispatch_api("POST", "/api/environment", {"ticks": 101})
        self.assertEqual(status, 400)
        self.assertIn("ticks", response["error"])

        status, response = dispatch_api("POST", "/api/environment", {"ticks": 1.5})
        self.assertEqual(status, 400)
        self.assertIn("integer", response["error"])

        status, response = dispatch_api(
            "POST", "/api/market", {"shops": [{"shop_id": str(i)} for i in range(65)]}
        )
        self.assertEqual(status, 400)
        self.assertIn("at most 64", response["error"])

        for invalid_shop in (
            {"shop_id": "bad-price", "base_price": None},
            {"shop_id": "bad-reputation", "reputation": float("nan")},
        ):
            status, response = dispatch_api("POST", "/api/market", {"shops": [invalid_shop]})
            self.assertEqual(status, 400)
            self.assertIn("shop", response["error"])

    def test_studio_environment_endpoint_uses_same_engine(self):
        status, response = dispatch_api(
            "POST",
            "/api/environment",
            {
                "seed": 1,
                "sim_seed": 9,
                "compare": True,
                "baseline_rules": {"fee_rate": 0.1},
                "intervention_rules": {"fee_rate": 0.02},
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(response["mode"], "compare")
        self.assertIn("diff", response)
        self.assertEqual(response["result"]["seed"], 1)

    def test_round4_expiry_records_remaining_goods_as_total_loss(self):
        result = simulate_environment(
            1,
            sim_seed=42,
            rounds=1,
            ticks=4,
            rules={
                "fee_rate": 1.0,
                "hidden_defect_rate": 0.0,
                "shelf_life_hours": 3,
                "shelf_stage_hours": 1,
            },
        )

        self.assertEqual(result["ticks"][-1]["economy"]["inventory_stage"], "expired")
        self.assertEqual(result["economy"]["expired_units"], 30.0)
        self.assertEqual(result["economy"]["expiry_loss"], 3_000.0)

    def test_maroo_fee_has_percentage_and_fixed_per_sale_components(self):
        result = simulate_environment(
            1,
            sim_seed=42,
            rounds=4,
            ticks=1,
            rules={"fee_rate": 0.0, "hidden_defect_rate": 0.0, "warranty_enforcement": 0.0},
        )
        economy = result["economy"]
        expected = economy["gross_revenue"] * 0.01 + economy["sold_units"] * 210.0

        self.assertGreater(economy["sold_units"], 0)
        self.assertEqual(economy["maroo_fee"], round(expected, 6))

    def test_hidden_defect_only_reaches_forum_after_a_completed_purchase(self):
        result = simulate_environment(
            1,
            sim_seed=42,
            rounds=1,
            ticks=1,
            rules={"fee_rate": 1.0, "hidden_defect_rate": 1.0},
        )
        outcomes = result["final_outcomes"]

        self.assertTrue(all(not row["transaction_completed"] for row in outcomes))
        self.assertTrue(all(not row["defect_reported"] for row in outcomes))
        self.assertEqual(result["ticks"][0]["word_of_mouth_signals"], {})

    def test_round4_shelf_states_and_hourly_storage_are_accounted(self):
        result = simulate_environment(
            1,
            sim_seed=42,
            rounds=1,
            ticks=4,
            rules={
                "fee_rate": 1.0,
                "hidden_defect_rate": 0.0,
                "shelf_life_hours": 3,
                "shelf_stage_hours": 1,
            },
        )

        self.assertEqual([tick["economy"]["inventory_stage"] for tick in result["ticks"]], ["A", "B", "C", "expired"])
        self.assertEqual(result["economy"]["storage_cost"], 45.0)
        self.assertEqual(result["economy"]["expiry_total_loss"], 3_000.0)

    def test_integer_environment_rules_reject_fractional_values(self):
        for name in ("warranty_months", "shelf_life_hours", "shelf_stage_hours", "max_rounds", "ticks"):
            with self.assertRaisesRegex(ValueError, name):
                simulate_environment(1, rules={name: 1.5})

    def test_environment_rejects_malformed_numeric_and_boolean_rules(self):
        for name, value in (("fee_rate", []), ("base_price", {"value": 100}), ("certified_quality", [])):
            with self.assertRaisesRegex(ValueError, name):
                simulate_environment(1, rules={name: value})

    def test_environment_rejects_fractional_simulation_seeds(self):
        with self.assertRaisesRegex(ValueError, "sim_seed"):
            simulate_environment(1, sim_seed=1.5)


if __name__ == "__main__":
    unittest.main()
