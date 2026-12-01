"""Deterministic Codbeing x Human30 market environment simulator.

The module is deliberately self contained.  It turns the existing four-layer
Human30 records into bounded, condition-dependent judgment states and runs a
small repeated market in which every decision remains inspectable.  The
simulation is a behavioural model for comparison and debugging; it does not
claim to infer real people.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import random
from typing import Any, Iterable, Mapping

from human30.generator import load_cohort


MAX_COHORT_SIZE = 100
MAX_ENVIRONMENT_ROUNDS = 20
MAX_ENVIRONMENT_TICKS = 100
MAX_SOCIAL_GRAPH_INPUT_KEYS = 256
MAX_SOCIAL_GRAPH_INPUT_NEIGHBORS = 1_024


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return round(max(low, min(high, float(value))), 6)


def _number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _rule_number(value: Any, *, name: str) -> float:
    """Parse one numeric rule without silently accepting malformed input."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _integer_value(value: Any, *, name: str) -> int:
    """Parse an integer seed without truncating fractional input."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        numeric = None
    if numeric is not None and (not math.isfinite(numeric) or not numeric.is_integer()):
        raise ValueError(f"{name} must be an integer")
    return parsed


def _persona_id(value: Any) -> int:
    """Parse one finite integer persona identifier at the input boundary."""
    if isinstance(value, bool):
        raise ValueError("persona id must be an integer")
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ValueError("persona id must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("persona id must be an integer") from exc


def _bounded_count(value: Any, *, name: str, maximum: int) -> int:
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


def _bounded_rule_integer(value: Any, *, name: str, default: int, minimum: int, maximum: int) -> int:
    """Parse integer-valued rules without silently truncating fractional input."""
    if value is None:
        value = default
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    return max(minimum, min(maximum, parsed))


def _validate_cohort(cohort: Mapping[str, Any]) -> None:
    """Reject malformed customer records before they enter the simulator."""
    characters = cohort.get("characters")
    if not isinstance(characters, list):
        raise ValueError("cohort characters must be a list")
    if len(characters) > MAX_COHORT_SIZE:
        raise ValueError(f"cohort characters must contain at most {MAX_COHORT_SIZE} items")
    seen: set[int] = set()
    for index, character in enumerate(characters):
        if not isinstance(character, Mapping):
            raise ValueError(f"cohort character {index} must be an object")
        persona_id = _persona_id(character.get("id"))
        if not 1 <= persona_id <= MAX_COHORT_SIZE:
            raise ValueError(
                f"persona id must be between 1 and {MAX_COHORT_SIZE}"
            )
        if persona_id in seen:
            raise ValueError(f"duplicate persona id: {persona_id}")
        seen.add(persona_id)


def _contains(value: Any, *needles: str) -> bool:
    text = str(value).lower()
    return any(needle.lower() in text for needle in needles)


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"false", "0", "no", "off", "uncertified"}:
            return False
        if normalized in {"true", "1", "yes", "on", "certified"}:
            return True
    if value is None:
        return default
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    raise ValueError("certified_quality must be a boolean")


def _stable_int(*parts: Any) -> int:
    raw = "|".join(str(part) for part in parts).encode("utf-8")
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big")


DEFAULT_RULES: dict[str, Any] = {
    "base_price": 100.0,
    "fee_rate": 0.08,
    "warranty_enforcement": 0.35,
    "warranty_months": 1,
    "urgency_markdown": 0.0,
    "dynamic_pricing": 0.0,
    "certified_quality": True,
    "certified_quality_bonus": 0.12,
    "hidden_defect_rate": 0.12,
    "word_of_mouth_rate": 0.28,
    "social_graph_density": 0.18,
    "counter_offer_step": 0.06,
    "seller_floor_ratio": 0.72,
    "maroo_fee_rate": 0.01,
    "maroo_fee_fixed": 210.0,
    "storage_cost_rate": 0.005,
    "unit_cost": 100.0,
    "shelf_life_hours": 72,
    "shelf_stage_hours": 24,
    "max_rounds": 4,
    "ticks": 1,
}


@dataclass(frozen=True)
class EnvironmentRules:
    """Validated policy and market parameters for one environment arm."""

    base_price: float = 100.0
    fee_rate: float = 0.08
    warranty_enforcement: float = 0.35
    warranty_months: int = 1
    urgency_markdown: float = 0.0
    dynamic_pricing: float = 0.0
    certified_quality: bool = True
    certified_quality_bonus: float = 0.12
    hidden_defect_rate: float = 0.12
    word_of_mouth_rate: float = 0.28
    social_graph_density: float = 0.18
    counter_offer_step: float = 0.06
    seller_floor_ratio: float = 0.72
    maroo_fee_rate: float = 0.01
    maroo_fee_fixed: float = 210.0
    storage_cost_rate: float = 0.005
    unit_cost: float = 100.0
    shelf_life_hours: int = 72
    shelf_stage_hours: int = 24
    max_rounds: int = 4
    ticks: int = 1

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None = None) -> "EnvironmentRules":
        if values is not None and not isinstance(values, Mapping):
            raise ValueError("environment rules must be a mapping")
        merged = dict(DEFAULT_RULES)
        if values:
            merged.update(values)
        bounded = {
            "base_price": min(1_000_000_000.0, max(0.01, _rule_number(merged["base_price"], name="base_price"))),
            "fee_rate": _clamp(_rule_number(merged["fee_rate"], name="fee_rate"), 0.0, 1.0),
            "warranty_enforcement": _clamp(_rule_number(merged["warranty_enforcement"], name="warranty_enforcement")),
            "warranty_months": _bounded_rule_integer(
                merged["warranty_months"], name="warranty_months", default=1, minimum=0, maximum=120,
            ),
            "urgency_markdown": _clamp(_rule_number(merged["urgency_markdown"], name="urgency_markdown")),
            "dynamic_pricing": max(-0.5, min(0.8, _rule_number(merged["dynamic_pricing"], name="dynamic_pricing"))),
            "certified_quality": _as_bool(merged["certified_quality"], True),
            "certified_quality_bonus": _clamp(_rule_number(merged["certified_quality_bonus"], name="certified_quality_bonus")),
            "hidden_defect_rate": _clamp(_rule_number(merged["hidden_defect_rate"], name="hidden_defect_rate")),
            "word_of_mouth_rate": _clamp(_rule_number(merged["word_of_mouth_rate"], name="word_of_mouth_rate")),
            "social_graph_density": _clamp(_rule_number(merged["social_graph_density"], name="social_graph_density")),
            "counter_offer_step": _clamp(_rule_number(merged["counter_offer_step"], name="counter_offer_step")),
            "seller_floor_ratio": _clamp(_rule_number(merged["seller_floor_ratio"], name="seller_floor_ratio")),
            "maroo_fee_rate": _clamp(_rule_number(merged["maroo_fee_rate"], name="maroo_fee_rate")),
            "maroo_fee_fixed": min(1_000_000_000.0, max(0.0, _rule_number(merged["maroo_fee_fixed"], name="maroo_fee_fixed"))),
            "storage_cost_rate": _clamp(_rule_number(merged["storage_cost_rate"], name="storage_cost_rate")),
            "unit_cost": min(1_000_000_000.0, max(0.0, _rule_number(merged["unit_cost"], name="unit_cost"))),
            "shelf_life_hours": _bounded_rule_integer(
                merged["shelf_life_hours"], name="shelf_life_hours", default=72, minimum=1, maximum=10_000,
            ),
            "shelf_stage_hours": _bounded_rule_integer(
                merged["shelf_stage_hours"], name="shelf_stage_hours", default=24, minimum=1, maximum=10_000,
            ),
            "max_rounds": _bounded_rule_integer(
                merged["max_rounds"], name="max_rounds", default=4, minimum=1, maximum=MAX_ENVIRONMENT_ROUNDS,
            ),
            "ticks": _bounded_rule_integer(
                merged["ticks"], name="ticks", default=1, minimum=1, maximum=MAX_ENVIRONMENT_TICKS,
            ),
        }
        return cls(**bounded)

    def as_dict(self) -> dict[str, Any]:
        return {
            "base_price": self.base_price,
            "fee_rate": self.fee_rate,
            "warranty_enforcement": self.warranty_enforcement,
            "warranty_months": self.warranty_months,
            "urgency_markdown": self.urgency_markdown,
            "dynamic_pricing": self.dynamic_pricing,
            "certified_quality": self.certified_quality,
            "certified_quality_bonus": self.certified_quality_bonus,
            "hidden_defect_rate": self.hidden_defect_rate,
            "word_of_mouth_rate": self.word_of_mouth_rate,
            "social_graph_density": self.social_graph_density,
            "counter_offer_step": self.counter_offer_step,
            "seller_floor_ratio": self.seller_floor_ratio,
            "maroo_fee_rate": self.maroo_fee_rate,
            "maroo_fee_fixed": self.maroo_fee_fixed,
            "storage_cost_rate": self.storage_cost_rate,
            "unit_cost": self.unit_cost,
            "shelf_life_hours": self.shelf_life_hours,
            "shelf_stage_hours": self.shelf_stage_hours,
            "max_rounds": self.max_rounds,
            "ticks": self.ticks,
        }


def _support_score(resources: Mapping[str, Any]) -> float:
    return {
        "높음": 0.9,
        "중간": 0.6,
        "낮음": 0.3,
    }.get(str(resources.get("support_network", "중간")).split(" ")[0], 0.5)


def derive_judgment_state(character: Mapping[str, Any], *, seed: int = 1) -> dict[str, Any]:
    """Map one four-layer record into a Codbeing-compatible judgment state."""
    seed = _integer_value(seed, name="seed")
    memory = character.get("memory", {}) or {}
    body = character.get("body", {}) or {}
    identity = character.get("identity", {}) or {}
    cognitive = identity.get("cognitive", {}) or {}
    attachment = memory.get("attachment", {}) or {}
    resources = memory.get("resources", {}) or {}
    ace = _number((memory.get("ace", {}) or {}).get("total"), 0)
    iq = _number(cognitive.get("iq"), 100)
    age = _number(character.get("age"), 25)
    sleep = body.get("sleep", {}) or {}
    reflex = str((memory.get("default_reflex", {}) or {}).get("primary", "균형"))
    support = _support_score(resources)
    secure = 0.12 if str(attachment.get("style", "")).lower() == "secure" else 0.0
    urgent = 0.25 + (0.14 if _contains(sleep.get("current_debt"), "부족", "빚") else 0.0)
    urgent += 0.08 if _contains(reflex, "도피", "얼어") else 0.0
    urgent += 0.06 if age < 23 else 0.0
    risk = 0.45 + (iq - 100.0) / 220.0
    risk += 0.08 if _contains(reflex, "대결") else -0.05 if _contains(reflex, "도피", "얼어") else 0.0
    risk += 0.04 if _contains((identity.get("sexuality", {}) or {}).get("desire_intensity"), "높") else 0.0
    fairness = 0.42 + min(0.2, ace * 0.035) + (0.08 if _contains(str(resources.get("meaning_source", [])), "성찰", "신앙") else 0.0)
    fairness += 0.04 if _contains(str(memory.get("bullying", {})), "방관", "죄책") else 0.0
    trust = 0.55 + secure + (support - 0.5) * 0.25 - ace * 0.035
    trust -= 0.04 if _contains(attachment.get("style"), "회피", "불안") else 0.0
    budget = max(35.0, round(72.0 + iq * 0.24 + age * 0.55 - ace * 4.5 + support * 18.0, 2))
    persona_id = _persona_id(character.get("id"))
    state = {
        "persona_id": persona_id,
        "budget": budget,
        "urgency": _clamp(urgent),
        "trust_memory": _clamp(trust),
        "risk_tolerance": _clamp(risk),
        "fairness_sensitivity": _clamp(fairness),
        "judgment_basis": [
            "affordability and urgency",
            "remembered trust and warranty evidence",
            "risk tolerance",
            "fairness sensitivity",
        ],
        "source_layers": ["body", "memory", "identity", "korea"],
        "state_seed": _stable_int(seed, persona_id),
    }
    return state


def build_judgment_states(cohort_or_seed: dict[str, Any] | int = 1, *, seed: int | None = None) -> list[dict[str, Any]]:
    cohort = load_cohort(cohort_or_seed) if not isinstance(cohort_or_seed, Mapping) else cohort_or_seed
    if not isinstance(cohort, Mapping):
        raise ValueError("cohort must be an object")
    _validate_cohort(cohort)
    source_seed = _integer_value(seed if seed is not None else cohort.get("seed", 1), name="seed")
    return [derive_judgment_state(character, seed=source_seed) for character in cohort["characters"]]


def _build_social_graph(ids: Iterable[int], seed: int, density: float) -> dict[int, list[int]]:
    ids = sorted(int(item) for item in ids)
    graph = {item: set() for item in ids}
    rng = random.Random(_stable_int("social", seed, density))
    for index, left in enumerate(ids):
        if density > 0.0 and len(ids) > 1:
            right = ids[(index + 1) % len(ids)]
            graph[left].add(right)
            graph[right].add(left)
        for right in ids[index + 1 :]:
            if rng.random() < density:
                graph[left].add(right)
                graph[right].add(left)
    return {key: sorted(value) for key, value in graph.items()}


def _normalise_social_graph(ids: Iterable[int], social_graph: Mapping[int | str, Iterable[int]]) -> dict[int, list[int]]:
    """Keep a caller supplied graph bounded to the simulated cohort."""
    allowed = {int(item) for item in ids}
    graph = {persona_id: set() for persona_id in sorted(allowed)}
    for key_index, (raw_key, raw_neighbors) in enumerate(social_graph.items()):
        if key_index >= MAX_SOCIAL_GRAPH_INPUT_KEYS:
            break
        try:
            if isinstance(raw_key, bool):
                raise ValueError
            if isinstance(raw_key, float) and (not math.isfinite(raw_key) or not raw_key.is_integer()):
                raise ValueError
            key = int(raw_key)
        except (TypeError, ValueError, OverflowError):
            continue
        if key not in allowed:
            continue
        if isinstance(raw_neighbors, (str, bytes)):
            continue
        try:
            neighbors = iter(raw_neighbors)
        except TypeError:
            continue
        for neighbor_index, raw_neighbor in enumerate(neighbors):
            if neighbor_index >= MAX_SOCIAL_GRAPH_INPUT_NEIGHBORS:
                break
            try:
                if isinstance(raw_neighbor, bool):
                    raise ValueError
                if isinstance(raw_neighbor, float) and (not math.isfinite(raw_neighbor) or not raw_neighbor.is_integer()):
                    raise ValueError
                neighbor = int(raw_neighbor)
            except (TypeError, ValueError, OverflowError):
                continue
            if neighbor in allowed and neighbor != key:
                graph[key].add(neighbor)
                graph[neighbor].add(key)
    return {key: sorted(value) for key, value in graph.items()}


def _price(rules: EnvironmentRules, tick: int, previous_adoption: float) -> float:
    dynamic = rules.dynamic_pricing * (previous_adoption - 0.5)
    return round(rules.base_price * (1.0 + rules.fee_rate + dynamic) * (1.0 - rules.urgency_markdown), 2)


def _segment(state: Mapping[str, Any]) -> str:
    if state["urgency"] >= 0.68:
        return "urgent"
    if state["fairness_sensitivity"] >= 0.68:
        return "fairness_sensitive"
    if state["trust_memory"] < 0.42:
        return "low_trust"
    if state["risk_tolerance"] >= 0.68:
        return "risk_tolerant"
    return "balanced"


def _failure_reason(
    state: Mapping[str, Any], *, price: float, perceived_quality: float, rules: EnvironmentRules,
    score: float, round_number: int, defect: bool = False,
) -> str:
    if defect:
        return "defect_shock"
    if price > state["budget"]:
        return "budget_shortfall"
    if rules.fee_rate > 0.12 and state["urgency"] < 0.55:
        return "fee_burden"
    if perceived_quality < 0.55 and state["risk_tolerance"] < 0.5:
        return "quality_uncertainty"
    if rules.warranty_enforcement < 0.3 and state["trust_memory"] < 0.5:
        return "warranty_trust_gap"
    if state["fairness_sensitivity"] > 0.7 and rules.fee_rate > 0.1:
        return "fairness_penalty"
    if round_number >= rules.max_rounds:
        return "round_exhaustion"
    return "reservation_price_gap" if score < 0.5 else "information_gap"


def _quality_observation(
    state: Mapping[str, Any], rules: EnvironmentRules, rng: random.Random, *, social_negative: float,
) -> tuple[float, bool, dict[str, Any]]:
    certified = rules.certified_quality
    defect_probability = rules.hidden_defect_rate * (0.48 if certified else 1.0)
    hidden_defect = rng.random() < defect_probability
    quality = 0.82 if certified else 0.58
    quality += rules.certified_quality_bonus if certified else 0.0
    quality -= social_negative * 0.2
    quality = _clamp(quality)
    info = {
        "claim": "certified" if certified else "uncertified",
        "certified": certified,
        "claim_quality": round(quality, 6),
        "hidden_defect": hidden_defect,
        "social_negative_signal": round(social_negative, 6),
    }
    return quality, hidden_defect, info


def _shelf_state(rules: EnvironmentRules, age_hours: int) -> tuple[str, int, bool]:
    """Return the A/B/C shelf state and expiry boundary for one unit."""
    shelf_life = rules.shelf_life_hours
    stage_hours = rules.shelf_stage_hours
    if age_hours >= shelf_life:
        return "expired", 0, True
    stage_index = min(2, age_hours // stage_hours)
    stage = ("A", "B", "C")[stage_index]
    remaining = max(0, shelf_life - age_hours)
    return stage, remaining, False


def _shelf_quality_factor(stage: str) -> float:
    return {"A": 1.0, "B": 0.92, "C": 0.78, "expired": 0.0}.get(stage, 0.0)


def _simulate_tick(
    states: list[dict[str, Any]], graph: Mapping[int, list[int]], rules: EnvironmentRules,
    *, tick: int, seed: int, previous_adoption: float, negative_signals: Mapping[int, float],
    inventory: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[int, float], dict[str, Any]]:
    current_price = _price(rules, tick, previous_adoption)
    events: list[dict[str, Any]] = []
    outcomes: list[dict[str, Any]] = []
    next_negative = dict(negative_signals)
    age_hours = max(0, int(inventory.get("age_hours", tick - 1)))
    shelf_stage, shelf_remaining, expired = _shelf_state(rules, age_hours)
    starting_units = max(0.0, float(inventory.get("units", 0.0)))
    available_units = starting_units if not expired else 0.0
    storage_cost = available_units * rules.unit_cost * rules.storage_cost_rate
    sold_units = 0
    gross_revenue = 0.0
    warranty_cost = 0.0
    forum_posts: list[dict[str, Any]] = []
    forum_exposures: list[dict[str, Any]] = []
    for state in states:
        persona_id = int(state["persona_id"])
        rng = random.Random(_stable_int(seed, tick, persona_id))
        social_negative = _clamp(negative_signals.get(persona_id, 0.0))
        quality, hidden_defect, info = _quality_observation(state, rules, rng, social_negative=social_negative)
        quality *= _shelf_quality_factor(shelf_stage)
        info.update({"shelf_stage": shelf_stage, "shelf_life_remaining_hours": shelf_remaining})
        reservation = state["budget"] * (0.48 + state["urgency"] * 0.44 + state["trust_memory"] * 0.12)
        reservation *= 1.0 + rules.warranty_enforcement * 0.08
        reservation *= 1.0 + (quality - 0.65) * (0.3 + state["risk_tolerance"] * 0.4)
        reservation -= current_price * rules.fee_rate * state["fairness_sensitivity"] * 0.12
        reservation = max(0.0, reservation)
        accepted = False
        final_price = current_price
        final_round = rules.max_rounds
        action = "rejected"
        score = 0.0
        reason = "round_exhaustion"
        transaction_completed = False
        if available_units <= sold_units:
            outcomes.append({
                "persona_id": persona_id,
                "segment": _segment(state),
                "action": "out_of_stock",
                "settled": False,
                "transaction_completed": False,
                "defect_reported": False,
                "failure_reason": "inventory_unavailable" if not expired else "expired_inventory",
                "round": 0,
                "final_price": 0.0,
                "reservation_price": 0.0,
                "decision_score": 0.0,
                "information": info,
                "judgment": {
                    "budget": state["budget"], "urgency": state["urgency"],
                    "trust_memory": state["trust_memory"], "risk_tolerance": state["risk_tolerance"],
                    "fairness_sensitivity": state["fairness_sensitivity"],
                },
            })
            continue
        for round_number in range(1, rules.max_rounds + 1):
            price = current_price if round_number == 1 else max(
                current_price * rules.seller_floor_ratio,
                current_price * (1.0 - rules.counter_offer_step * (round_number - 1)),
            )
            affordability = _clamp(state["budget"] / max(price, 1.0))
            score = (
                affordability * 0.34
                + state["urgency"] * 0.19
                + state["trust_memory"] * (0.15 + rules.warranty_enforcement * 0.12)
                + quality * 0.18
                + state["risk_tolerance"] * 0.07
                + state["fairness_sensitivity"] * (0.07 if rules.fee_rate <= 0.08 else -0.07)
            )
            proposal_event: dict[str, Any] | None = None
            if round_number == 1:
                proposal_event = {
                    "tick": tick, "round": round_number, "persona_id": persona_id,
                    "action": "proposal", "offered_price": round(price, 2),
                }
                events.append(proposal_event)
            threshold = 0.61 - rules.urgency_markdown * 0.12 - rules.warranty_enforcement * 0.04
            if score >= threshold and price <= reservation * 1.05:
                accepted = True
                transaction_completed = True
                sold_units += 1
                gross_revenue += price
                action = "accepted" if round_number == 1 else "counter_accepted"
                final_price = round(price, 2)
                final_round = round_number
                reason = "settled"
                if proposal_event is not None:
                    proposal_event["response"] = "accepted"
                elif events:
                    events.append({
                        "tick": tick, "round": round_number, "persona_id": persona_id,
                        "action": "counter_offer", "offered_price": round(price, 2),
                        "response": "accepted",
                    })
                break
            if round_number < rules.max_rounds and reservation >= price * (1.0 - rules.counter_offer_step):
                action = "counter_offer"
                final_price = round(max(reservation, price * rules.seller_floor_ratio), 2)
                if proposal_event is not None:
                    proposal_event.update({
                        "response": "counter_offer", "counter_price": final_price,
                        "reason": "reservation_price_gap",
                    })
                else:
                    events.append({
                        "tick": tick, "round": round_number, "persona_id": persona_id,
                        "action": "counter_offer", "offered_price": round(price, 2),
                        "counter_price": final_price, "reason": "iterative_concession",
                    })
                continue
            reason = _failure_reason(
                state, price=price, perceived_quality=quality, rules=rules,
                score=score, round_number=round_number,
            )
            final_round = round_number
            if proposal_event is not None:
                proposal_event["response"] = "rejected"
            events.append({
                "tick": tick, "round": round_number, "persona_id": persona_id,
                "action": "rejection" if round_number == 1 else "counter_rejected",
                "offered_price": round(price, 2), "reason": reason,
            })
            if round_number == rules.max_rounds:
                final_price = round(price, 2)
        if accepted and hidden_defect:
            reason = "defect_shock"
            action = "settled_then_defect"
            if rules.word_of_mouth_rate > 0.0:
                for neighbor in graph.get(persona_id, []):
                    next_negative[neighbor] = _clamp(next_negative.get(neighbor, 0.0) + rules.word_of_mouth_rate)
                    forum_exposures.append({
                        "source_persona_id": persona_id,
                        "target_persona_id": neighbor,
                        "signal": round(next_negative[neighbor], 6),
                        "sentiment": "negative",
                    })
            forum_posts.append({
                "persona_id": persona_id,
                "reach": graph.get(persona_id, []),
                "sentiment": "negative",
                "reason": "hidden_defect_shock",
            })
            events.append({
                "tick": tick, "round": final_round, "persona_id": persona_id,
                "action": "hidden_defect_shock", "reason": "quality_claim_failed",
                "word_of_mouth_reach": graph.get(persona_id, []),
            })
            events.append({
                "tick": tick, "round": final_round, "persona_id": persona_id,
                "action": "forum_word_of_mouth", "sentiment": "negative",
                "reach": graph.get(persona_id, []),
            })
            warranty_cost += final_price * rules.warranty_enforcement * 0.5
        defect_reported = bool(hidden_defect and accepted)
        outcomes.append({
            "persona_id": persona_id,
            "segment": _segment(state),
            "action": action,
            "settled": accepted and reason != "defect_shock",
            "transaction_completed": transaction_completed,
            "defect_reported": defect_reported,
            "failure_reason": None if accepted and reason == "settled" else reason,
            "round": final_round,
            "final_price": final_price,
            "reservation_price": round(reservation, 2),
            "decision_score": round(score, 6),
            "information": info,
            "judgment": {
                "budget": state["budget"],
                "urgency": state["urgency"],
                "trust_memory": state["trust_memory"],
                "risk_tolerance": state["risk_tolerance"],
                "fairness_sensitivity": state["fairness_sensitivity"],
            },
        })
    settled_count = sum(1 for item in outcomes if item["settled"])
    adoption = settled_count / len(outcomes) if outcomes else 0.0
    expiry_loss = starting_units * rules.unit_cost if expired else 0.0
    maroo_fee = gross_revenue * rules.maroo_fee_rate + sold_units * rules.maroo_fee_fixed
    total_cost = sold_units * rules.unit_cost + storage_cost + warranty_cost + expiry_loss
    trust_base = sum(float(item["judgment"]["trust_memory"]) for item in outcomes) / max(1, len(outcomes))
    defect_penalty = sum(1 for item in outcomes if item["defect_reported"]) / max(1, len(outcomes))
    social_penalty = sum(float(item["information"].get("social_negative_signal", 0.0)) for item in outcomes) / max(1, len(outcomes))
    customer_trust = _clamp(trust_base - defect_penalty * 0.35 - social_penalty * 0.25)
    economy = {
        "starting_inventory_units": round(float(inventory.get("units", 0.0)), 6),
        "sold_units": sold_units,
        "remaining_inventory_units": round(max(0.0, available_units - sold_units), 6),
        "inventory_stage": shelf_stage,
        "shelf_life_remaining_hours": shelf_remaining,
        "expired_units": round(starting_units if expired else 0.0, 6),
        "gross_revenue": round(gross_revenue, 6),
        "maroo_fee_rate": rules.maroo_fee_rate,
        "maroo_fee_fixed": rules.maroo_fee_fixed,
        "maroo_fee": round(maroo_fee, 6),
        "storage_cost": round(storage_cost, 6),
        "storage_cost_rate": rules.storage_cost_rate,
        "unit_cost": rules.unit_cost,
        "warranty_cost": round(warranty_cost, 6),
        "expiry_loss": round(expiry_loss, 6),
        "expiry_total_loss": round(expiry_loss, 6),
        "total_cost": round(total_cost + maroo_fee, 6),
        "profit": round(gross_revenue - total_cost - maroo_fee, 6),
        "customer_trust": customer_trust,
    }
    summary = {
        "tick": tick,
        "price": current_price,
        "outcomes": outcomes,
        "events": events,
        "settlement_count": settled_count,
        "settlement_rate": round(adoption, 6),
        "adoption_rate": round(adoption, 6),
        "failure_count": len(outcomes) - settled_count,
        "failure_reasons": dict(sorted(_counts(item["failure_reason"] for item in outcomes).items())),
        "hidden_defect_count": sum(1 for item in outcomes if item["defect_reported"]),
        "word_of_mouth_signals": dict(sorted((str(k), round(v, 6)) for k, v in next_negative.items() if v > 0)),
        "forum": {
            "posts": forum_posts,
            "exposures": forum_exposures,
            "post_count": len(forum_posts),
            "exposure_count": len(forum_exposures),
        },
        "economy": economy,
    }
    next_inventory = {
        "units": max(0.0, available_units - sold_units),
        "age_hours": age_hours + 1,
        "storage_cost": float(inventory.get("storage_cost", 0.0)) + storage_cost,
    }
    return summary, next_negative, next_inventory


def _counts(values: Iterable[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        if value is not None:
            counts[str(value)] = counts.get(str(value), 0) + 1
    return counts


def simulate_environment(
    cohort_or_seed: dict[str, Any] | int = 1,
    *,
    seed: int | None = None,
    sim_seed: int = 42,
    rules: Mapping[str, Any] | EnvironmentRules | None = None,
    rounds: int | None = None,
    ticks: int | None = None,
    social_graph: Mapping[int | str, Iterable[int]] | None = None,
) -> dict[str, Any]:
    """Run a deterministic multi-tick proposal/counter-offer environment."""
    cohort = load_cohort(cohort_or_seed) if not isinstance(cohort_or_seed, Mapping) else cohort_or_seed
    if not isinstance(cohort, Mapping):
        raise ValueError("cohort must be an object")
    cohort_seed = _integer_value(seed if seed is not None else cohort.get("seed", 1), name="seed")
    sim_seed = _integer_value(sim_seed, name="sim_seed")
    # Re-normalise instances too.  Dataclasses can be constructed directly
    # with NaN or zero shelf intervals, bypassing from_mapping() otherwise.
    config = EnvironmentRules.from_mapping(rules.as_dict() if isinstance(rules, EnvironmentRules) else rules)
    if rounds is not None:
        rounds = _bounded_count(rounds, name="rounds", maximum=MAX_ENVIRONMENT_ROUNDS)
        config = EnvironmentRules.from_mapping({**config.as_dict(), "max_rounds": rounds})
    if ticks is not None:
        ticks = _bounded_count(ticks, name="ticks", maximum=MAX_ENVIRONMENT_TICKS)
        config = EnvironmentRules.from_mapping({**config.as_dict(), "ticks": ticks})
    states = build_judgment_states(cohort, seed=cohort_seed)
    ids = [int(state["persona_id"]) for state in states]
    if social_graph is not None:
        if not isinstance(social_graph, Mapping):
            raise ValueError("social_graph must be a mapping")
        graph = _normalise_social_graph(ids, social_graph)
    else:
        graph = _build_social_graph(ids, sim_seed, config.social_graph_density)
    negative_signals: dict[int, float] = {}
    inventory: dict[str, Any] = {"units": float(len(states)), "age_hours": 0, "storage_cost": 0.0}
    tick_results: list[dict[str, Any]] = []
    previous_adoption = 0.0
    for tick in range(1, config.ticks + 1):
        result, negative_signals, inventory = _simulate_tick(
            states, graph, config, tick=tick, seed=sim_seed, previous_adoption=previous_adoption,
            negative_signals=negative_signals, inventory=inventory,
        )
        tick_results.append(result)
        previous_adoption = result["adoption_rate"]
    all_outcomes = [item for tick in tick_results for item in tick["outcomes"]]
    final_tick = tick_results[-1]
    economy_rows = [tick["economy"] for tick in tick_results]
    economy = {
        "gross_revenue": round(sum(row["gross_revenue"] for row in economy_rows), 6),
        "maroo_fee": round(sum(row["maroo_fee"] for row in economy_rows), 6),
        "maroo_fee_rate": config.maroo_fee_rate,
        "maroo_fee_fixed": config.maroo_fee_fixed,
        "storage_cost": round(sum(row["storage_cost"] for row in economy_rows), 6),
        "storage_cost_rate": config.storage_cost_rate,
        "unit_cost": config.unit_cost,
        "warranty_cost": round(sum(row["warranty_cost"] for row in economy_rows), 6),
        "expiry_loss": round(sum(row["expiry_loss"] for row in economy_rows), 6),
        "expiry_total_loss": round(sum(row["expiry_loss"] for row in economy_rows), 6),
        "sold_units": sum(row["sold_units"] for row in economy_rows),
        "expired_units": round(sum(row["expired_units"] for row in economy_rows), 6),
        "remaining_inventory_units": round(inventory["units"], 6),
        "inventory_stage": final_tick["economy"]["inventory_stage"],
        "shelf_life_remaining_hours": final_tick["economy"]["shelf_life_remaining_hours"],
        "customer_trust": final_tick["economy"]["customer_trust"],
    }
    economy["total_cost"] = round(
        economy["maroo_fee"] + economy["storage_cost"] + economy["warranty_cost"]
        + economy["expiry_loss"] + economy["sold_units"] * config.unit_cost,
        6,
    )
    economy["profit"] = round(economy["gross_revenue"] - economy["total_cost"], 6)
    result = {
        "engine": "codbeing-human30-environment-v2-round4",
        "seed": cohort_seed,
        "sim_seed": sim_seed,
        "cohort_size": len(states),
        "rules": config.as_dict(),
        "judgment_states": states,
        "social_graph": graph,
        "ticks": tick_results,
        "rounds": config.max_rounds,
        "outcomes": all_outcomes,
        "settlement_count": final_tick["settlement_count"],
        "settlement_rate": final_tick["settlement_rate"],
        "adoption_rate": final_tick["adoption_rate"],
        "failure_count": final_tick["failure_count"],
        "failure_reasons": final_tick["failure_reasons"],
        "hidden_defect_count": sum(item["hidden_defect_count"] for item in tick_results),
        "forum_posts": sum(len(tick.get("forum", {}).get("posts", [])) for tick in tick_results),
        "forum_exposures": sum(len(tick.get("forum", {}).get("exposures", [])) for tick in tick_results),
        "forum": {
            "posts": [post for tick in tick_results for post in tick.get("forum", {}).get("posts", [])],
            "exposures": [exposure for tick in tick_results for exposure in tick.get("forum", {}).get("exposures", [])],
            "post_count": sum(len(tick.get("forum", {}).get("posts", [])) for tick in tick_results),
            "exposure_count": sum(len(tick.get("forum", {}).get("exposures", [])) for tick in tick_results),
        },
        "final_outcomes": final_tick["outcomes"],
        "causal_failure_attribution": attribute_failures(result=None, outcomes=final_tick["outcomes"]),
        "economy": economy,
    }
    return result


def attribute_failures(
    result: Mapping[str, Any] | None = None, *, outcomes: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Explain failures using explicit judgment and environment evidence."""
    if outcomes is None:
        source = result or {}
        ticks = source.get("ticks", [])
        outcomes = ticks[-1].get("outcomes", []) if ticks else source.get("outcomes", [])
    rows = list(outcomes)
    by_reason = _counts(row.get("failure_reason") for row in rows)
    by_segment: dict[str, dict[str, int]] = {}
    for row in rows:
        if not row.get("settled"):
            segment = str(row.get("segment", "unknown"))
            by_segment.setdefault(segment, {})[str(row.get("failure_reason", "unknown"))] = (
                by_segment.setdefault(segment, {}).get(str(row.get("failure_reason", "unknown")), 0) + 1
            )
    ranked = sorted(by_reason.items(), key=lambda item: (-item[1], item[0]))
    primary = ranked[0][0] if ranked else None
    return {
        "total_failures": sum(by_reason.values()),
        "by_reason": dict(ranked),
        "by_segment": {key: dict(sorted(value.items())) for key, value in sorted(by_segment.items())},
        "primary_failure": primary,
        "evidence": [
            {"failure_reason": reason, "count": count, "share": round(count / max(1, len(rows)), 6)}
            for reason, count in ranked
        ],
    }


def _outcome_by_persona(result: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    outcomes = result.get("outcomes", [])
    # The final tick is the counterfactual unit of comparison.
    ticks = result.get("ticks", [])
    if ticks:
        outcomes = ticks[-1].get("outcomes", outcomes)
    return {int(row["persona_id"]): row for row in outcomes}


def _rule_delta(base: Mapping[str, Any], alt: Mapping[str, Any]) -> dict[str, Any]:
    keys = sorted(set(base) | set(alt))
    delta: dict[str, Any] = {}
    for key in keys:
        left, right = base.get(key), alt.get(key)
        if isinstance(left, bool) or isinstance(right, bool):
            if left != right:
                delta[key] = right
        elif isinstance(left, (int, float)) and isinstance(right, (int, float)) and left != right:
            delta[key] = round(float(right) - float(left), 6)
        elif left != right:
            delta[key] = right
    return delta


def _flip_reason(before: Mapping[str, Any], after: Mapping[str, Any], delta: Mapping[str, Any]) -> str:
    if before.get("settled") and not after.get("settled"):
        if delta.get("fee_rate", 0) > 0 or delta.get("base_price", 0) > 0:
            return "price_or_fee_pressure"
        return "intervention_introduced_failure"
    if not before.get("settled") and after.get("settled"):
        if delta.get("hidden_defect_rate", 0) < 0 or delta.get("certified_quality") is True:
            return "defect_risk_reduction"
        failure = before.get("failure_reason")
        if failure in {"budget_shortfall", "fee_burden"}:
            return "price_or_fee_relief"
        if failure in {"warranty_trust_gap", "quality_uncertainty", "information_gap"}:
            return "trust_or_quality_evidence"
        if failure == "fairness_penalty":
            return "fairness_sensitive_rule_change"
        return "negotiation_rule_change"
    if before.get("failure_reason") != after.get("failure_reason"):
        if any(key in delta for key in ("base_price", "fee_rate", "urgency_markdown")):
            return "price_or_fee_relief"
        if "hidden_defect_rate" in delta or delta.get("certified_quality") is True:
            return "defect_risk_reduction"
        if "warranty_enforcement" in delta:
            return "trust_or_quality_evidence"
        if any(key in delta for key in ("counter_offer_step", "max_rounds")):
            return "negotiation_rule_change"
        return "failure_mechanism_shift"
    return "no_outcome_flip"


def _candidate_rules(base: EnvironmentRules) -> list[tuple[str, dict[str, Any]]]:
    candidates = []
    for name, key, value in (
        ("base price reduction", "base_price", round(base.base_price * 0.95, 2)),
        ("fee reduction", "fee_rate", max(0.0, base.fee_rate - 0.02)),
        ("warranty enforcement", "warranty_enforcement", min(1.0, base.warranty_enforcement + 0.15)),
        ("urgency markdown", "urgency_markdown", min(1.0, base.urgency_markdown + 0.08)),
        ("certified quality", "certified_quality", True),
        ("lower hidden defect rate", "hidden_defect_rate", max(0.0, base.hidden_defect_rate - 0.05)),
        ("larger counter-offer step", "counter_offer_step", min(1.0, base.counter_offer_step + 0.04)),
    ):
        if getattr(base, key) != value:
            candidates.append((name, {key: value}))
    return candidates


def compare_environments(
    cohort_or_seed: dict[str, Any] | int = 1,
    *,
    baseline_rules: Mapping[str, Any] | EnvironmentRules | None = None,
    intervention_rules: Mapping[str, Any] | EnvironmentRules | None = None,
    baseline: Mapping[str, Any] | None = None,
    intervention: Mapping[str, Any] | None = None,
    seed: int | None = None,
    sim_seed: int = 42,
    rounds: int | None = None,
    ticks: int | None = None,
) -> dict[str, Any]:
    """Run A/B arms and attribute persona-level counterfactual flips."""
    base_rules = baseline_rules if baseline_rules is not None else (baseline or {})
    alt_rules = intervention_rules if intervention_rules is not None else (intervention or {})
    base_result = simulate_environment(
        cohort_or_seed, seed=seed, sim_seed=sim_seed, rules=base_rules, rounds=rounds, ticks=ticks,
    )
    alt_result = simulate_environment(
        cohort_or_seed, seed=seed, sim_seed=sim_seed, rules=alt_rules, rounds=rounds, ticks=ticks,
    )
    before = _outcome_by_persona(base_result)
    after = _outcome_by_persona(alt_result)
    flips = []
    for persona_id in sorted(set(before) | set(after)):
        left, right = before.get(persona_id, {}), after.get(persona_id, {})
        if left.get("settled") != right.get("settled") or left.get("failure_reason") != right.get("failure_reason"):
            flips.append({
                "persona_id": persona_id,
                "segment": right.get("segment", left.get("segment")),
                "baseline": {
                    "settled": left.get("settled"), "action": left.get("action"),
                    "failure_reason": left.get("failure_reason"),
                },
                "intervention": {
                    "settled": right.get("settled"), "action": right.get("action"),
                    "failure_reason": right.get("failure_reason"),
                },
                "why": _flip_reason(left, right, _rule_delta(base_result["rules"], alt_result["rules"])),
            })
    rate_delta = round(alt_result["settlement_rate"] - base_result["settlement_rate"], 6)
    segment_delta: dict[str, dict[str, int]] = {}
    for row in flips:
        segment = str(row["segment"])
        bucket = segment_delta.setdefault(segment, {"improved": 0, "worsened": 0, "changed": 0})
        bucket["changed"] += 1
        if row["baseline"]["settled"] is False and row["intervention"]["settled"] is True:
            bucket["improved"] += 1
        elif row["baseline"]["settled"] is True and row["intervention"]["settled"] is False:
            bucket["worsened"] += 1
    attribution = attribute_failures(base_result)
    recommendations = _recommend_rule_adjustments(
        base_result, rate_delta, cohort_or_seed=cohort_or_seed, seed=seed, rounds=rounds, ticks=ticks,
    )
    return {
        "engine": "codbeing-human30-environment-v1",
        "seed": base_result["seed"],
        "sim_seed": base_result["sim_seed"],
        "baseline": base_result,
        "intervention": alt_result,
        "diff": {
            "rule_delta": _rule_delta(base_result["rules"], alt_result["rules"]),
            "settlement_count_delta": alt_result["settlement_count"] - base_result["settlement_count"],
            "settlement_rate_delta": rate_delta,
            "adoption_rate_delta": round(alt_result["adoption_rate"] - base_result["adoption_rate"], 6),
            "failure_count_delta": alt_result["failure_count"] - base_result["failure_count"],
            "persona_flips": flips,
            "segment_delta": {key: segment_delta[key] for key in sorted(segment_delta)},
        },
        "causal_failure_attribution": attribution,
        "minimal_rule_adjustments": recommendations,
    }


def _recommend_rule_adjustments(
    result: Mapping[str, Any], observed_gain: float = 0.0, *, cohort_or_seed: dict[str, Any] | int | None = None,
    seed: int | None = None, rounds: int | None = None, ticks: int | None = None,
) -> list[dict[str, Any]]:
    rules = EnvironmentRules.from_mapping(result.get("rules", {}))
    cohort = result.get("seed", 1) if cohort_or_seed is None else cohort_or_seed
    candidate_rows: list[dict[str, Any]] = []
    for name, override in _candidate_rules(rules):
        candidate_config = {**rules.as_dict(), **override}
        candidate = simulate_environment(
            cohort,
            seed=seed if seed is not None else result.get("seed"),
            sim_seed=int(result.get("sim_seed", 42)),
            rules=candidate_config,
            rounds=rounds if rounds is not None else int(result.get("rounds", rules.max_rounds)),
            ticks=ticks if ticks is not None else len(result.get("ticks", [])) or rules.ticks,
        )
        gain = round(candidate["settlement_rate"] - result["settlement_rate"], 6)
        candidate_rows.append({
            "rule": name,
            "adjustment": _rule_delta(rules.as_dict(), candidate_config).get(next(iter(override)), override[next(iter(override))]),
            "reason": "measured improvement in settlement rate" if gain > 0 else "tested adjustment",
            "settlement_rate": candidate["settlement_rate"],
            "gain": gain,
            "raises_settlement_rate": gain > 0,
            "observed_gain": observed_gain,
        })
    improving = [row for row in candidate_rows if row["raises_settlement_rate"]]
    chosen = improving or candidate_rows
    chosen.sort(key=lambda row: (-row["gain"], abs(float(row["adjustment"])) if isinstance(row["adjustment"], (int, float)) else 0.0, row["rule"]))
    for priority, row in enumerate(chosen, start=1):
        row["priority"] = priority
    return chosen[:3]


def run_environment_simulation(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Compatibility alias for callers that prefer the longer SDK name."""
    return simulate_environment(*args, **kwargs)


def run_environment_counterfactual(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Compatibility alias for the A/B environment comparison."""
    return compare_environments(*args, **kwargs)


__all__ = [
    "DEFAULT_RULES",
    "EnvironmentRules",
    "MAX_ENVIRONMENT_ROUNDS",
    "MAX_ENVIRONMENT_TICKS",
    "attribute_failures",
    "build_judgment_states",
    "compare_environments",
    "derive_judgment_state",
    "run_environment_counterfactual",
    "run_environment_simulation",
    "simulate_environment",
]
