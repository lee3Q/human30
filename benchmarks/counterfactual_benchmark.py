"""Run the three flagship 30-persona environment counterfactuals.

The benchmark treats the existing environment engine as the causal unit.  Each
experiment runs the same deterministic cohort in a baseline and intervention
arm, then checks that every observed change is attributable to an explicitly
declared rule delta.  The default wall-clock budget is intentionally below one
second per experiment so this remains useful in CI and during local iteration.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
from time import perf_counter
from typing import Any, Mapping

from human30.environment import compare_environments
from human30.generator import load_cohort


MAX_RUNTIME_SECONDS = 0.95
BENCHMARK_ROUNDS: int | None = None
BENCHMARK_TICKS = 1


EXPERIMENTS: tuple[dict[str, Any], ...] = (
    {
        "id": "perishable-village-market-pricing-trust",
        "name": "Perishable Village Market Pricing/Trust",
        "question": "Do a fairer price and stronger quality evidence improve settlement and trust?",
        "baseline_rules": {"fee_rate": 0.08, "warranty_enforcement": 0.35, "hidden_defect_rate": 0.12},
        "intervention_rules": {"fee_rate": 0.02, "warranty_enforcement": 0.80, "hidden_defect_rate": 0.03},
        "rule_causes": {
            "fee_rate": "price_or_fee_relief",
            "warranty_enforcement": "trust_or_quality_evidence",
            "hidden_defect_rate": "defect_risk_reduction",
        },
    },
    {
        "id": "ai-product-pricing-privacy-consent",
        "name": "AI Product Pricing & Privacy Consent Proposal",
        "question": "What changes when an AI product lowers the price and makes its quality and consent signal explicit?",
        "baseline_rules": {"base_price": 100.0, "fee_rate": 0.08, "certified_quality": False},
        "intervention_rules": {"base_price": 82.0, "fee_rate": 0.04, "certified_quality": True},
        "rule_causes": {
            "base_price": "price_or_fee_relief",
            "fee_rate": "price_or_fee_relief",
            "certified_quality": "defect_risk_reduction",
        },
    },
    {
        "id": "team-governance-rule-change",
        "name": "Team Governance Rule Change",
        "question": "How does a shared governance rule change affect negotiation completion and fairness?",
        "baseline_rules": {"max_rounds": 2, "counter_offer_step": 0.06, "urgency_markdown": 0.0},
        "intervention_rules": {"max_rounds": 4, "counter_offer_step": 0.18, "urgency_markdown": 0.04},
        "rule_causes": {
            "max_rounds": "negotiation_rule_change",
            "counter_offer_step": "negotiation_rule_change",
            "urgency_markdown": "price_or_fee_relief",
        },
    },
)


def _changed_rule_keys(baseline: Mapping[str, Any], intervention: Mapping[str, Any]) -> set[str]:
    return {key for key in set(baseline) | set(intervention) if baseline.get(key) != intervention.get(key)}


def _assert_exact_attribution(
    experiment: Mapping[str, Any], result: Mapping[str, Any], cohort: Mapping[str, Any], original: Mapping[str, Any]
) -> dict[str, Any]:
    expected_rules = _changed_rule_keys(experiment["baseline_rules"], experiment["intervention_rules"])
    declared_causes = experiment["rule_causes"]
    if set(declared_causes) != expected_rules:
        raise AssertionError(f"{experiment['id']}: rule cause map does not cover the intervention delta")

    baseline = result["baseline"]
    intervention = result["intervention"]
    if baseline["cohort_size"] != 30 or intervention["cohort_size"] != 30:
        raise AssertionError(f"{experiment['id']}: expected 30 personas in both arms")
    if len(baseline["final_outcomes"]) != 30 or len(intervention["final_outcomes"]) != 30:
        raise AssertionError(f"{experiment['id']}: expected one final outcome per persona in both arms")
    if baseline["judgment_states"] != intervention["judgment_states"]:
        raise AssertionError(f"{experiment['id']}: intervention changed persona judgment state")
    if baseline["social_graph"] != intervention["social_graph"]:
        raise AssertionError(f"{experiment['id']}: intervention changed the social graph")
    if cohort != original:
        raise AssertionError(f"{experiment['id']}: benchmark mutated its source cohort")

    actual_rules = set(result["diff"]["rule_delta"])
    if actual_rules != expected_rules:
        raise AssertionError(f"{experiment['id']}: actual rule delta {sorted(actual_rules)} != {sorted(expected_rules)}")

    allowed_causes = set(declared_causes.values())
    for flip in result["diff"]["persona_flips"]:
        if flip["why"] not in allowed_causes:
            raise AssertionError(f"{experiment['id']}: unassigned causal label {flip['why']!r}")

    return {
        "changed_rules": sorted(actual_rules),
        "causal_labels": sorted(allowed_causes),
        "persona_flips": len(result["diff"]["persona_flips"]),
        "baseline_settlement_rate": baseline["settlement_rate"],
        "intervention_settlement_rate": intervention["settlement_rate"],
        "settlement_rate_delta": result["diff"]["settlement_rate_delta"],
    }


def run_experiment(experiment: Mapping[str, Any], *, cohort_seed: int = 1, max_seconds: float = MAX_RUNTIME_SECONDS) -> dict[str, Any]:
    cohort = load_cohort(cohort_seed)
    original = deepcopy(cohort)
    started = perf_counter()
    result = compare_environments(
        cohort,
        baseline_rules=experiment["baseline_rules"],
        intervention_rules=experiment["intervention_rules"],
        sim_seed=cohort_seed + 41,
        rounds=BENCHMARK_ROUNDS,
        ticks=BENCHMARK_TICKS,
    )
    elapsed = perf_counter() - started
    if elapsed >= max_seconds:
        raise AssertionError(f"{experiment['id']}: {elapsed:.6f}s exceeded {max_seconds:.6f}s")
    checks = _assert_exact_attribution(experiment, result, cohort, original)
    return {
        "id": experiment["id"],
        "name": experiment["name"],
        "question": experiment["question"],
        "cohort_seed": cohort_seed,
        "cohort_size": 30,
        "runtime_seconds": round(elapsed, 6),
        "max_runtime_seconds": max_seconds,
        "checks": checks,
    }


def run_suite(*, cohort_seed: int = 1, max_seconds: float = MAX_RUNTIME_SECONDS) -> dict[str, Any]:
    """Run every flagship experiment and return a JSON-serialisable receipt."""
    rows = [run_experiment(item, cohort_seed=cohort_seed, max_seconds=max_seconds) for item in EXPERIMENTS]
    return {
        "suite": "human30-counterfactual-benchmark-v1",
        "cohort_seed": cohort_seed,
        "cohort_size": 30,
        "experiment_count": len(rows),
        "all_checks_passed": True,
        "experiments": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort-seed", type=int, default=1)
    parser.add_argument("--max-seconds", type=float, default=MAX_RUNTIME_SECONDS)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)
    report = run_suite(cohort_seed=args.cohort_seed, max_seconds=args.max_seconds)
    encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.json_out:
        args.json_out.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
