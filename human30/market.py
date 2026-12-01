"""Round 4 competitive shop and policy experiments.

The market helpers keep all choices deterministic for a fixed cohort and seed.
They consume the environment engine so shop comparisons and policy sweeps carry
the same perishable commerce and word-of-mouth accounting as a single shop.
"""

from __future__ import annotations

import math
from itertools import islice, product
from typing import Any, Iterable, Mapping, Sequence

from human30.environment import (
    EnvironmentRules,
    _clamp,
    _integer_value,
    _number,
    _stable_int,
    build_judgment_states,
    simulate_environment,
)
from human30.generator import load_cohort


MAX_SHOPS = 64
MAX_POLICY_GRID_VALUES = 32
MAX_POLICY_EVALUATIONS = 512
MAX_POLICY_ROUNDS = 10
MAX_POLICY_TICKS = 10
MAX_MARKET_ITERATIONS = 50


def _bounded_policy_count(value: Any, *, name: str, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < 1 or parsed > maximum:
        raise ValueError(f"{name} must be between 1 and {maximum}")
    return parsed


def _float_grid(values: Iterable[Any] | None, default: Sequence[float]) -> list[float]:
    explicit = values is not None
    source = default if values is None else values
    result = []
    try:
        iterator = iter(source)
    except TypeError as exc:
        raise ValueError("policy grid must be an iterable") from exc
    for index, value in enumerate(iterator):
        if index >= MAX_POLICY_GRID_VALUES:
            raise ValueError(f"policy grid contains at most {MAX_POLICY_GRID_VALUES} values")
        if isinstance(value, bool):
            raise ValueError("policy grid values must be finite numbers")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("policy grid values must be finite numbers") from exc
        if not math.isfinite(number):
            raise ValueError("policy grid values must be finite numbers")
        result.append(number)
    if result:
        return sorted(set(result))
    if explicit:
        raise ValueError("policy grid must contain at least one finite number")
    return list(default)


def _shop_rules(shop: Mapping[str, Any], base_rules: Mapping[str, Any] | None) -> dict[str, Any]:
    rules = dict(base_rules or {})
    for key in (
        "base_price", "fee_rate", "warranty_enforcement", "urgency_markdown",
        "hidden_defect_rate", "certified_quality", "certified_quality_bonus",
        "maroo_fee_rate", "maroo_fee_fixed", "storage_cost_rate", "unit_cost",
        "shelf_life_hours", "shelf_stage_hours", "word_of_mouth_rate",
    ):
        if key in shop:
            rules[key] = shop[key]
    return rules


def _normalise_shop(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"shop {index} must be an object")
    shop = dict(raw)
    raw_shop_id = shop.get("shop_id", f"shop-{index + 1}")
    if not isinstance(raw_shop_id, str):
        raise ValueError("shop_id must be a string")
    shop_id = raw_shop_id
    if not shop_id or len(shop_id) > 128:
        raise ValueError("shop_id must contain between 1 and 128 characters")

    def finite_number(value: Any, field: str) -> float:
        if isinstance(value, bool):
            raise ValueError(f"shop {shop_id} {field} must be a finite number")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"shop {shop_id} {field} must be a finite number") from exc
        if not math.isfinite(number):
            raise ValueError(f"shop {shop_id} {field} must be a finite number")
        return number

    if "base_price" in shop:
        base_price = finite_number(shop["base_price"], "base_price")
        if base_price <= 0:
            raise ValueError(f"shop {shop_id} base_price must be a finite positive number")
        shop["base_price"] = base_price
    reputation = finite_number(shop.get("reputation", 0.5), "reputation")
    if not 0.0 <= reputation <= 1.0:
        raise ValueError(f"shop {shop_id} reputation must be between 0 and 1")
    shop["reputation"] = reputation
    if "quality_signal" in shop:
        quality_signal = finite_number(shop["quality_signal"], "quality_signal")
        if not 0.0 <= quality_signal <= 1.0:
            raise ValueError(f"shop {shop_id} quality_signal must be between 0 and 1")
        shop["quality_signal"] = quality_signal
    shop["shop_id"] = shop_id
    return shop


def _shop_price(shop: Mapping[str, Any], rules: EnvironmentRules) -> float:
    base_price = _number(shop.get("base_price", rules.base_price), float("nan"))
    if not (base_price == base_price and abs(base_price) != float("inf") and base_price > 0):
        raise ValueError("shop base_price must be a finite positive number")
    base_price = min(base_price, 1_000_000_000.0)
    return round(max(0.01, base_price * (1.0 + rules.fee_rate) * (1.0 - rules.urgency_markdown)), 2)


def _customer_cohort(cohort_or_seed: dict[str, Any] | int, persona_ids: Sequence[int]) -> dict[str, Any]:
    """Build the shop simulation input from the personas allocated to a shop."""
    cohort = load_cohort(cohort_or_seed) if not isinstance(cohort_or_seed, Mapping) else cohort_or_seed
    wanted = {int(persona_id) for persona_id in persona_ids}
    characters = [character for character in cohort["characters"] if int(character["id"]) in wanted]
    return {"seed": int(cohort.get("seed", 1)), "characters": characters}


def _customer_choice(
    state: Mapping[str, Any], shops: Sequence[Mapping[str, Any]], prices: Mapping[str, float],
) -> tuple[str | None, dict[str, float]]:
    scores: dict[str, float] = {}
    for shop in shops:
        shop_id = str(shop["shop_id"])
        price = prices[shop_id]
        reputation = _clamp(float(shop.get("reputation", 0.5)))
        trust_weight = 0.14 + state["trust_memory"] * 0.24
        affordability = _clamp(state["budget"] / max(price, 1.0))
        score = (
            affordability * 0.45
            + state["urgency"] * 0.14
            + reputation * trust_weight
            + state["fairness_sensitivity"] * (0.13 if price <= state["budget"] else -0.08)
            + state["risk_tolerance"] * float(shop.get("quality_signal", reputation)) * 0.12
        )
        scores[shop_id] = round(score, 8)
    eligible = [shop_id for shop_id, score in scores.items() if score >= 0.5]
    if not eligible:
        return None, scores
    return min(eligible, key=lambda shop_id: (-scores[shop_id], prices[shop_id], shop_id)), scores


def simulate_multi_shop_market(
    cohort_or_seed: dict[str, Any] | int = 1,
    *,
    shops: Sequence[Mapping[str, Any]] | None = None,
    base_rules: Mapping[str, Any] | EnvironmentRules | None = None,
    seed: int | None = None,
    sim_seed: int = 42,
    ticks: int = 1,
    max_iterations: int = 12,
) -> dict[str, Any]:
    """Solve a deterministic Bertrand-style allocation with reputation effects."""
    sim_seed = _integer_value(sim_seed, name="sim_seed")
    if shops is None:
        supplied = [
            {"shop_id": "shop-a", "base_price": 96.0, "reputation": 0.50},
            {"shop_id": "shop-b", "base_price": 100.0, "reputation": 0.70},
        ]
    else:
        try:
            supplied = list(islice(shops, MAX_SHOPS + 1))
        except TypeError as exc:
            raise ValueError("shops must be an iterable") from exc
    if not supplied:
        raise ValueError("at least one shop is required")
    if len(supplied) > MAX_SHOPS:
        raise ValueError(f"shops must contain at most {MAX_SHOPS} items")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(supplied):
        shop = _normalise_shop(raw, index)
        shop_id = shop["shop_id"]
        if shop_id in seen:
            raise ValueError(f"duplicate shop_id: {shop_id}")
        seen.add(shop_id)
        normalized.append(shop)
    if base_rules is not None and not isinstance(base_rules, Mapping) and not isinstance(base_rules, EnvironmentRules):
        raise ValueError("base_rules must be a mapping")
    rules = base_rules.as_dict() if isinstance(base_rules, EnvironmentRules) else dict(base_rules or {})
    config = EnvironmentRules.from_mapping(rules)
    states = build_judgment_states(cohort_or_seed, seed=seed)
    prices = {str(shop["shop_id"]): _shop_price(shop, config) for shop in normalized}
    price_history: list[dict[str, float]] = []
    max_iterations = _bounded_policy_count(
        max_iterations, name="max_iterations", maximum=MAX_MARKET_ITERATIONS,
    )
    converged = False
    for iteration in range(max_iterations):
        price_history.append(dict(prices))
        shares = {shop_id: 0 for shop_id in prices}
        choices: dict[int, str | None] = {}
        for state in states:
            choice, _ = _customer_choice(state, normalized, prices)
            choices[int(state["persona_id"])] = choice
            if choice is not None:
                shares[choice] += 1
        changed = False
        proposed = dict(prices)
        for shop in normalized:
            shop_id = str(shop["shop_id"])
            rival_prices = [value for rival_id, value in prices.items() if rival_id != shop_id]
            if not rival_prices:
                continue
            reputation = float(shop.get("reputation", 0.5))
            target = min(rival_prices) - (0.5 if reputation <= 0.55 else -0.25)
            target = max(0.01, round(target, 2))
            if shares[shop_id] == 0 and target < prices[shop_id]:
                proposed[shop_id] = target
                changed = True
            elif shares[shop_id] > 0 and reputation > 0.6:
                proposed[shop_id] = round(min(prices[shop_id] + 0.5, max(prices.values())), 2)
                changed = changed or proposed[shop_id] != prices[shop_id]
        prices = proposed
        if not changed:
            converged = True
            break
    equilibrium_iteration = len(price_history)
    price_history.append(dict(prices))

    # Use the shared engine for each shop's allocated customers so fixed fees,
    # inventory loss, and word-of-mouth costs are charged to actual buyers.
    shop_rows: list[dict[str, Any]] = []
    customer_rows: list[dict[str, Any]] = []
    allocations: dict[str, list[int]] = {str(shop["shop_id"]): [] for shop in normalized}
    for state in states:
        choice, scores = _customer_choice(state, normalized, prices)
        if choice is not None:
            allocations[choice].append(int(state["persona_id"]))
        customer_rows.append({
            "persona_id": int(state["persona_id"]), "shop_id": choice,
            "scores": scores, "decision_trace": [
                {"step": "compare_prices", "prices": dict(prices)},
                {"step": "score_shops", "scores": scores},
                {"step": "select_shop", "selected": choice},
            ],
        })
    for shop in normalized:
        shop_id = str(shop["shop_id"])
        shop_simulation_rules = _shop_rules({**shop, "base_price": prices[shop_id]}, rules)
        shop_simulation_rules.update({
            "fee_rate": 0.0,
            "urgency_markdown": 0.0,
            "dynamic_pricing": 0.0,
        })
        shop_result = simulate_environment(
            _customer_cohort(cohort_or_seed, allocations[shop_id]),
            seed=seed,
            sim_seed=_stable_int(sim_seed, shop_id) % (2**31),
            rules=shop_simulation_rules,
            ticks=ticks,
        )
        units = len(allocations[shop_id])
        ratio = units / max(1, len(states))
        gross_revenue = shop_result["economy"]["gross_revenue"]
        cost = shop_result["economy"]["total_cost"]
        shop_rows.append({
            "shop_id": shop_id, "reputation": shop["reputation"], "price": prices[shop_id],
            "market_share": round(ratio, 6), "customers": allocations[shop_id],
            "settlement_rate": shop_result["settlement_rate"],
            "customer_trust": shop_result["economy"]["customer_trust"],
            "profit": round(gross_revenue - cost, 6), "gross_revenue": gross_revenue,
            "economy": shop_result["economy"], "simulation": shop_result,
        })
    total_profit = round(sum(row["profit"] for row in shop_rows), 6)
    trust = round(sum(row["customer_trust"] * row["market_share"] for row in shop_rows), 6)
    return {
        "engine": "codbeing-human30-market-v1",
        "seed": int(seed if seed is not None else (cohort_or_seed.get("seed", 1) if isinstance(cohort_or_seed, dict) else cohort_or_seed)),
        "sim_seed": sim_seed, "cohort_size": len(states),
        "shops": shop_rows, "customer_outcomes": customer_rows,
        "allocations": allocations, "prices": prices, "price_history": price_history,
        "equilibrium": {
            "type": "bertrand_reputation_differentiated", "stable": converged,
            "iterations": equilibrium_iteration, "price_war": len(normalized) > 1,
        },
        "aggregate": {"profit": total_profit, "customer_trust": trust,
                       "market_coverage": round(sum(row["market_share"] for row in shop_rows), 6)},
    }


def _is_dominated(candidate: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    return (
        other["profit"] >= candidate["profit"]
        and other["customer_trust"] >= candidate["customer_trust"]
        and (other["profit"] > candidate["profit"] or other["customer_trust"] > candidate["customer_trust"])
    )


def optimize_policy(
    cohort_or_seed: dict[str, Any] | int = 1,
    *,
    base_rules: Mapping[str, Any] | EnvironmentRules | None = None,
    prices: Iterable[Any] | None = None,
    urgency_markdowns: Iterable[Any] | None = None,
    warranty_enforcements: Iterable[Any] | None = None,
    price_grid: Iterable[Any] | None = None,
    warranty_grid: Iterable[Any] | None = None,
    seed: int | None = None,
    sim_seed: int = 42,
    rounds: int = 4,
    ticks: int = 2,
) -> dict[str, Any]:
    """Sweep policy levers and return the profit/trust Pareto frontier."""
    sim_seed = _integer_value(sim_seed, name="sim_seed")
    rounds = _bounded_policy_count(rounds, name="rounds", maximum=MAX_POLICY_ROUNDS)
    ticks = _bounded_policy_count(ticks, name="ticks", maximum=MAX_POLICY_TICKS)
    base = base_rules.as_dict() if isinstance(base_rules, EnvironmentRules) else dict(base_rules or {})
    config = EnvironmentRules.from_mapping(base)
    raw_price_values = _float_grid(
        price_grid if price_grid is not None else prices,
        (config.base_price * 0.85, config.base_price, config.base_price * 1.15),
    )
    # Keep the reported policy identical to the value consumed by
    # EnvironmentRules, which bounds base_price to this interval.
    price_values = sorted({round(max(0.01, min(1_000_000_000.0, value)), 6) for value in raw_price_values})
    urgency_values = _float_grid(urgency_markdowns, (0.0, 0.08, 0.16))
    warranty_values = _float_grid(warranty_grid if warranty_grid is not None else warranty_enforcements, (0.2, 0.55, 0.9))
    evaluation_count = len(price_values) * len(urgency_values) * len(warranty_values)
    if evaluation_count > MAX_POLICY_EVALUATIONS:
        raise ValueError(f"policy grid contains at most {MAX_POLICY_EVALUATIONS} evaluations")
    rows: list[dict[str, Any]] = []
    for price, urgency, warranty in product(price_values, urgency_values, warranty_values):
        rules = {**config.as_dict(), "base_price": price, "urgency_markdown": _clamp(urgency), "warranty_enforcement": _clamp(warranty)}
        result = simulate_environment(cohort_or_seed, seed=seed, sim_seed=sim_seed, rules=rules, rounds=rounds, ticks=ticks)
        rows.append({
            "policy": {"base_price": round(price, 6), "urgency_markdown": round(_clamp(urgency), 6), "warranty_enforcement": round(_clamp(warranty), 6)},
            "profit": result["economy"]["profit"], "customer_trust": result["economy"]["customer_trust"],
            "settlement_rate": result["settlement_rate"], "defect_count": result["hidden_defect_count"],
            "maroo_fee": result["economy"]["maroo_fee"], "expiry_loss": result["economy"]["expiry_loss"],
        })
    frontier = [row for row in rows if not any(_is_dominated(row, other) for other in rows if other is not row)]
    frontier.sort(key=lambda row: (row["customer_trust"], row["profit"], row["policy"]["base_price"]))
    for index, row in enumerate(frontier, 1):
        row["frontier_rank"] = index
    best_profit = max(rows, key=lambda row: (row["profit"], row["customer_trust"]))
    best_trust = max(rows, key=lambda row: (row["customer_trust"], row["profit"]))
    return {
        "engine": "codbeing-human30-policy-optimizer-v1", "seed": int(seed if seed is not None else (cohort_or_seed.get("seed", 1) if isinstance(cohort_or_seed, dict) else cohort_or_seed)),
        "sim_seed": sim_seed, "evaluations": rows, "evaluation_count": len(rows),
        "pareto_frontier": frontier, "frontier": frontier,
        "best_profit": best_profit, "best_customer_trust": best_trust,
        "objective": "maximize profit and customer_trust", "levers": ["base_price", "urgency_markdown", "warranty_enforcement"],
    }


run_policy_optimizer = optimize_policy
optimize_pricing_policy = optimize_policy
run_multi_shop_market = simulate_multi_shop_market
simulate_competitive_market = simulate_multi_shop_market


__all__ = [
    "optimize_policy", "optimize_pricing_policy", "run_multi_shop_market",
    "run_policy_optimizer", "simulate_competitive_market", "simulate_multi_shop_market",
]
