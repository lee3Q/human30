"""Zero-Dependency HTTP Server & REST API for the Human30 Interactive Web Studio."""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from human30.cards import cohort_analytics, one_liner, render_card
from human30.catalog import list_scenarios, list_stages
from human30.counterfactual import AXIS_DESCRIPTIONS, run_counterfactual
from human30.environment import (
    DEFAULT_RULES,
    MAX_COHORT_SIZE,
    MAX_ENVIRONMENT_ROUNDS,
    MAX_ENVIRONMENT_TICKS,
    compare_environments,
    simulate_environment,
)
from human30.generator import generate_cohort, list_seeds, load_cohort, save_cohort
from human30.market import MAX_POLICY_EVALUATIONS, optimize_policy, simulate_multi_shop_market
from human30.prompt_compiler import compile_prompt
from human30.simulator import interrogate_character, run_multi_simulation, simulate_scene

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_REQUEST_BYTES = 1_048_576
MAX_SEED = 2**31 - 1
MAX_SIMULATION_TICKS = MAX_ENVIRONMENT_TICKS
MAX_SIMULATION_RUNS = 10
MAX_SIMULATION_ROUNDS = MAX_ENVIRONMENT_ROUNDS
MAX_MARKET_ITERATIONS = 50
MAX_SHOPS = 64
MAX_POLICY_GRID_VALUES = 32
MAX_POLICY_TICKS = 10
MAX_POLICY_ROUNDS = 10
MAX_INTERROGATION_QUESTION_LENGTH = 4_096
REQUEST_BODY_READ_TIMEOUT_SECONDS = 5.0
REQUEST_HEADER_READ_TIMEOUT_SECONDS = 5.0
RESPONSE_WRITE_TIMEOUT_SECONDS = 5.0
REQUEST_BODY_READ_CHUNK_SIZE = 64 * 1024
STUDIO_REQUEST_QUEUE_SIZE = 128
MAX_STUDIO_REQUEST_WORKERS = 64
VALID_PROVIDERS = frozenset({"engine", "openai", "anthropic", "openrouter", "ollama"})
VALID_STAGE_IDS = frozenset(item["id"] for item in list_stages())
VALID_SCENARIO_IDS = frozenset(item["id"] for item in list_scenarios())


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant is not supported: {value}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _bounded_int(value: Any, *, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return parsed


def _bounded_json_int(value: Any, *, name: str, minimum: int, maximum: int) -> int:
    """Accept only JSON integer values for fields whose type is part of the API contract."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _optional_text(value: Any, *, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value or None


def _bounded_text(value: Any, *, name: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if len(value) > maximum:
        raise ValueError(f"{name} must contain at most {maximum} characters")
    return value


def _validate_grid(body: dict[str, Any], key: str) -> None:
    values = body.get(key)
    if values is None:
        return
    if not isinstance(values, list):
        raise ValueError(f"{key} must be a JSON array")
    if not values:
        raise ValueError(f"{key} must contain at least one value")
    if len(values) > MAX_POLICY_GRID_VALUES:
        raise ValueError(f"{key} must contain at most {MAX_POLICY_GRID_VALUES} values")


def _validate_policy_budget(body: dict[str, Any]) -> None:
    def size(*keys: str) -> int:
        for key in keys:
            values = body.get(key)
            if values is not None:
                return len(values)
        return 3

    evaluations = size("price_grid", "prices") * size("urgency_markdowns", "urgency_grid") * size(
        "warranty_grid", "warranty_enforcements"
    )
    if evaluations > MAX_POLICY_EVALUATIONS:
        raise ValueError(f"policy grid contains at most {MAX_POLICY_EVALUATIONS} evaluations")


def _validated_choice(value: Any, *, name: str, allowed: set[str] | frozenset[str], normalizer=None) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    normalized = normalizer(value.strip()) if normalizer is not None else value.strip()
    if normalized not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"{name} must be one of: {choices}")
    return normalized


def _parse_prior_votes(
    value: Any, *, valid_ids: set[int] | None = None, max_votes: int = MAX_COHORT_SIZE,
) -> dict[int, int]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("prior_votes must be a JSON object")
    if len(value) > MAX_COHORT_SIZE:
        raise ValueError(f"prior_votes must contain at most {MAX_COHORT_SIZE} characters")
    parsed: dict[int, int] = {}
    for key, votes in value.items():
        if not isinstance(key, str) or re.fullmatch(r"[1-9][0-9]*", key) is None:
            raise ValueError("prior_votes character id must be a canonical decimal string")
        character_id = _bounded_int(
            key, name="prior_votes character id", minimum=1, maximum=MAX_COHORT_SIZE
        )
        if valid_ids is not None and character_id not in valid_ids:
            raise ValueError(f"prior_votes character id {character_id} is not in the cohort")
        if character_id in parsed:
            raise ValueError("prior_votes contains duplicate character ids")
        parsed[character_id] = _bounded_json_int(
            votes, name="prior_votes value", minimum=0, maximum=max_votes
        )
    return parsed


def get_meta() -> dict[str, Any]:
    return {
        "name": "Human30 Studio",
        "version": "2.0.0",
        "seeds": list_seeds(),
        "stages": list_stages(),
        "scenarios": list_scenarios(),
        "axes": list(AXIS_DESCRIPTIONS.values()),
        "environment_rules": dict(DEFAULT_RULES),
        "providers": [
            {"id": "engine", "label": "Built-in Psych Engine (즉시 실행 · 무료/오프라인)", "available": True},
            {"id": "openai", "label": "OpenAI API (OPENAI_API_KEY)", "available": bool(os.environ.get("OPENAI_API_KEY"))},
            {"id": "anthropic", "label": "Anthropic API (ANTHROPIC_API_KEY)", "available": bool(os.environ.get("ANTHROPIC_API_KEY"))},
            {"id": "openrouter", "label": "OpenRouter API (OPENROUTER_API_KEY)", "available": bool(os.environ.get("OPENROUTER_API_KEY"))},
            {"id": "ollama", "label": "Local Ollama (localhost:11434)", "available": True},
        ],
    }


def dispatch_api(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    """Pure dispatcher function (testable without opening sockets)."""
    if body is None:
        body = {}
    elif not isinstance(body, dict):
        return 400, {"error": "request body must be a JSON object"}
    try:
        if method == "GET" and path == "/api/meta":
            return 200, get_meta()

        m_cohort = re.match(r"^/api/cohorts/(\d+)$", path)
        if method == "GET" and m_cohort:
            seed = _bounded_int(m_cohort.group(1), name="seed", minimum=0, maximum=MAX_SEED)
            cohort = load_cohort(seed, auto_generate=True)
            return 200, cohort_analytics(cohort)

        m_char = re.match(r"^/api/cohorts/(\d+)/character/(\d+)$", path)
        if method == "GET" and m_char:
            seed = _bounded_int(m_char.group(1), name="seed", minimum=0, maximum=MAX_SEED)
            cid = _bounded_int(m_char.group(2), name="character id", minimum=1, maximum=MAX_COHORT_SIZE)
            cohort = load_cohort(seed, auto_generate=True)
            by_id = {c["id"]: c for c in cohort["characters"]}
            if cid not in by_id:
                return 404, {"error": f"Character #{cid} not found in seed {seed}"}
            char = by_id[cid]
            return 200, {
                "seed": seed,
                "id": cid,
                "one_liner": one_liner(char),
                "card_text": render_card(cohort, cid),
                "character": char,
            }

        if method == "POST" and path == "/api/cohorts/generate":
            seed = _bounded_int(body.get("seed", 7), name="seed", minimum=0, maximum=MAX_SEED)
            count = _bounded_int(body.get("count", 30), name="count", minimum=2, maximum=100)
            age_mode = str(body.get("age_mode", "default"))
            force = body.get("force", False)
            if not isinstance(force, bool):
                raise ValueError("force must be a boolean")
            cohort = generate_cohort(seed, count=count, age_mode=age_mode)
            try:
                save_cohort(cohort, force=force)
            except FileExistsError:
                return 409, {"error": f"Seed {seed} already exists. Set force=true to regenerate it."}
            return 200, {
                "cohort": cohort_analytics(cohort),
                "seeds": list_seeds(),
            }

        if method == "POST" and path == "/api/simulate":
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            stage_id = _validated_choice(
                body.get("stage_id", "S01"), name="stage_id", allowed=VALID_STAGE_IDS, normalizer=str.upper,
            )
            scenario_id = _validated_choice(
                body.get("scenario_id", "SC01"), name="scenario_id", allowed=VALID_SCENARIO_IDS, normalizer=str.upper,
            )
            custom_stimulus = _optional_text(body.get("custom_stimulus"), name="custom_stimulus")
            custom_stage_text = _optional_text(body.get("custom_stage_text"), name="custom_stage_text")
            sim_seed = _bounded_int(body.get("sim_seed", 42), name="sim_seed", minimum=0, maximum=MAX_SEED)
            tick = _bounded_int(body.get("tick", 1), name="tick", minimum=1, maximum=MAX_SIMULATION_TICKS)
            runs = _bounded_int(body.get("runs", 1), name="runs", minimum=1, maximum=MAX_SIMULATION_RUNS)
            provider = _validated_choice(
                body.get("provider", "engine"), name="provider", allowed=VALID_PROVIDERS, normalizer=str.lower,
            )
            model = _optional_text(body.get("model"), name="model")

            cohort = load_cohort(seed, auto_generate=True)
            prior_votes = _parse_prior_votes(
                body.get("prior_votes"),
                valid_ids={int(character["id"]) for character in cohort["characters"]},
                max_votes=len(cohort["characters"]),
            )
            if runs > 1:
                multi = run_multi_simulation(
                    cohort,
                    stage_id=stage_id,
                    scenario_id=scenario_id,
                    custom_stage_text=custom_stage_text,
                    custom_stimulus=custom_stimulus,
                    runs=runs,
                    base_sim_seed=sim_seed,
                    tick=tick,
                    provider=provider,
                    model=model,
                    prior_votes=prior_votes,
                )
                return 200, {"mode": "multi", "multi": multi, "scene": multi["first_run"]}
            scene = simulate_scene(
                cohort,
                stage_id=stage_id,
                scenario_id=scenario_id,
                custom_stage_text=custom_stage_text,
                custom_stimulus=custom_stimulus,
                sim_seed=sim_seed,
                tick=tick,
                provider=provider,
                model=model,
                prior_votes=prior_votes,
            )
            return 200, {"mode": "single", "scene": scene}

        if method == "POST" and path == "/api/interrogate":
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            char_id = _bounded_int(body.get("char_id", 9), name="char_id", minimum=1, maximum=MAX_COHORT_SIZE)
            question = _bounded_text(
                body.get("question", "방금 왜 그렇게 행동했나요?"),
                name="question",
                maximum=MAX_INTERROGATION_QUESTION_LENGTH,
            )
            stage_id = _validated_choice(
                body.get("stage_id", "S01"), name="stage_id", allowed=VALID_STAGE_IDS, normalizer=str.upper,
            )
            scenario_id = _validated_choice(
                body.get("scenario_id", "SC01"), name="scenario_id", allowed=VALID_SCENARIO_IDS, normalizer=str.upper,
            )
            provider = _validated_choice(
                body.get("provider", "engine"), name="provider", allowed=VALID_PROVIDERS, normalizer=str.lower,
            )
            model = _optional_text(body.get("model"), name="model")
            cohort = load_cohort(seed, auto_generate=True)
            res = interrogate_character(
                cohort,
                char_id,
                question,
                stage_id=stage_id,
                scenario_id=scenario_id,
                provider=provider,
                model=model,
            )
            return 200, res

        if method == "POST" and path == "/api/counterfactual":
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            char_id = _bounded_int(body.get("char_id", 9), name="char_id", minimum=1, maximum=MAX_COHORT_SIZE)
            axis = str(body.get("axis", "memory"))
            stage_id = _validated_choice(
                body.get("stage_id", "S01"), name="stage_id", allowed=VALID_STAGE_IDS, normalizer=str.upper,
            )
            scenario_id = _validated_choice(
                body.get("scenario_id", "SC01"), name="scenario_id", allowed=VALID_SCENARIO_IDS, normalizer=str.upper,
            )
            sim_seed = _bounded_int(body.get("sim_seed", 42), name="sim_seed", minimum=0, maximum=MAX_SEED)
            cohort = load_cohort(seed, auto_generate=True)
            res = run_counterfactual(
                cohort,
                char_id=char_id,
                axis=axis,
                stage_id=stage_id,
                scenario_id=scenario_id,
                sim_seed=sim_seed,
            )
            return 200, res

        if method == "POST" and path in ("/api/environment", "/api/environment/simulate", "/api/environment/compare"):
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            sim_seed = _bounded_int(body.get("sim_seed", 42), name="sim_seed", minimum=0, maximum=MAX_SEED)
            rounds = body.get("rounds")
            ticks = body.get("ticks")
            if rounds is not None:
                rounds = _bounded_int(rounds, name="rounds", minimum=1, maximum=MAX_SIMULATION_ROUNDS)
            if ticks is not None:
                ticks = _bounded_int(ticks, name="ticks", minimum=1, maximum=MAX_SIMULATION_TICKS)
            baseline = body.get("baseline_rules", body.get("baseline", {}))
            intervention = body.get("intervention_rules", body.get("intervention", {}))
            if baseline is None:
                baseline = {}
            if intervention is None:
                intervention = {}
            if not isinstance(baseline, dict) or not isinstance(intervention, dict):
                return 400, {"error": "baseline_rules and intervention_rules must be JSON objects"}
            is_compare = path.endswith("compare") or bool(body.get("compare")) or bool(intervention)
            if is_compare:
                result = compare_environments(
                    seed, baseline_rules=baseline, intervention_rules=intervention,
                    sim_seed=sim_seed, rounds=int(rounds) if rounds is not None else None,
                    ticks=int(ticks) if ticks is not None else None,
                )
                return 200, {
                    "mode": "compare", "result": result, "diff": result["diff"],
                    "causal_failure_attribution": result["causal_failure_attribution"],
                    "minimal_rule_adjustments": result["minimal_rule_adjustments"],
                }
            result = simulate_environment(
                seed, rules=baseline, sim_seed=sim_seed,
                rounds=int(rounds) if rounds is not None else None,
                ticks=int(ticks) if ticks is not None else None,
            )
            return 200, {"mode": "single", "result": result}

        if method == "POST" and path in (
            "/api/market", "/api/market/simulate", "/api/market/compare",
        ):
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            sim_seed = _bounded_int(body.get("sim_seed", 42), name="sim_seed", minimum=0, maximum=MAX_SEED)
            shops = body.get("shops")
            if shops is not None and not isinstance(shops, list):
                return 400, {"error": "shops must be a JSON array"}
            if shops is not None and len(shops) > MAX_SHOPS:
                return 400, {"error": f"shops must contain at most {MAX_SHOPS} items"}
            if shops is not None and any(not isinstance(shop, dict) for shop in shops):
                return 400, {"error": "each shop must be a JSON object"}
            base_rules = body.get("rules", body.get("base_rules", {}))
            if not isinstance(base_rules, dict):
                return 400, {"error": "rules and base_rules must be JSON objects"}
            result = simulate_multi_shop_market(
                seed, shops=shops, base_rules=base_rules,
                seed=seed, sim_seed=sim_seed,
                ticks=_bounded_int(body.get("ticks", 1), name="ticks", minimum=1, maximum=MAX_SIMULATION_TICKS),
                max_iterations=_bounded_int(
                    body.get("max_iterations", 12), name="max_iterations", minimum=1, maximum=MAX_MARKET_ITERATIONS,
                ),
            )
            if path.endswith("compare"):
                alternate_shops = body.get("intervention_shops", body.get("shops_b", shops))
                if alternate_shops is not None and not isinstance(alternate_shops, list):
                    return 400, {"error": "intervention_shops and shops_b must be JSON arrays"}
                if alternate_shops is not None and len(alternate_shops) > MAX_SHOPS:
                    return 400, {"error": f"intervention_shops must contain at most {MAX_SHOPS} items"}
                if alternate_shops is not None and any(not isinstance(shop, dict) for shop in alternate_shops):
                    return 400, {"error": "each intervention shop must be a JSON object"}
                intervention_rules = body.get("intervention_rules", {})
                if not isinstance(intervention_rules, dict):
                    return 400, {"error": "intervention_rules must be a JSON object"}
                intervention = simulate_multi_shop_market(
                    seed, shops=alternate_shops, base_rules=intervention_rules,
                    seed=seed, sim_seed=sim_seed,
                    ticks=_bounded_int(body.get("ticks", 1), name="ticks", minimum=1, maximum=MAX_SIMULATION_TICKS),
                    max_iterations=_bounded_int(
                        body.get("max_iterations", 12), name="max_iterations", minimum=1, maximum=MAX_MARKET_ITERATIONS,
                    ),
                )
                return 200, {
                    "mode": "compare", "baseline": result, "intervention": intervention,
                    "diff": {
                        "profit_delta": round(intervention["aggregate"]["profit"] - result["aggregate"]["profit"], 6),
                        "customer_trust_delta": round(intervention["aggregate"]["customer_trust"] - result["aggregate"]["customer_trust"], 6),
                    },
                }
            return 200, {"mode": "market", "result": result}

        if method == "POST" and path in (
            "/api/policy/optimize", "/api/environment/optimize", "/api/optimizer",
        ):
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            sim_seed = _bounded_int(body.get("sim_seed", 42), name="sim_seed", minimum=0, maximum=MAX_SEED)
            rounds = _bounded_int(body.get("rounds", 4), name="rounds", minimum=1, maximum=MAX_POLICY_ROUNDS)
            ticks = _bounded_int(body.get("ticks", 2), name="ticks", minimum=1, maximum=MAX_POLICY_TICKS)
            for grid_key in (
                "prices", "price_grid", "urgency_markdowns", "urgency_grid",
                "warranty_enforcements", "warranty_grid",
            ):
                _validate_grid(body, grid_key)
            _validate_policy_budget(body)
            base_rules = body.get("rules", body.get("base_rules", {}))
            if not isinstance(base_rules, dict):
                return 400, {"error": "rules and base_rules must be JSON objects"}
            result = optimize_policy(
                seed, base_rules=base_rules,
                prices=body.get("prices"), price_grid=body.get("price_grid"),
                urgency_markdowns=body.get("urgency_markdowns", body.get("urgency_grid")),
                warranty_enforcements=body.get("warranty_enforcements"), warranty_grid=body.get("warranty_grid"),
                seed=seed, sim_seed=sim_seed, rounds=rounds, ticks=ticks,
            )
            return 200, {"mode": "optimizer", "result": result, "pareto_frontier": result["pareto_frontier"]}

        if method == "POST" and path == "/api/prompt":
            seed = _bounded_int(body.get("seed", 1), name="seed", minimum=0, maximum=MAX_SEED)
            stage_id = _validated_choice(
                body.get("stage_id", "S01"), name="stage_id", allowed=VALID_STAGE_IDS, normalizer=str.upper,
            )
            scenario_id = _validated_choice(
                body.get("scenario_id", "SC01"), name="scenario_id", allowed=VALID_SCENARIO_IDS, normalizer=str.upper,
            )
            char_ids = body.get("char_ids")
            if char_ids is not None and not isinstance(char_ids, list):
                raise ValueError("char_ids must be a JSON array")
            if isinstance(char_ids, list):
                if len(char_ids) > MAX_COHORT_SIZE:
                    raise ValueError(f"char_ids must contain at most {MAX_COHORT_SIZE} values")
                char_ids = [
                    _bounded_int(value, name="char_id", minimum=1, maximum=MAX_COHORT_SIZE)
                    for value in char_ids
                ]
            else:
                char_ids = None
            custom_stimulus = _optional_text(body.get("custom_stimulus"), name="custom_stimulus")
            cohort = load_cohort(seed, auto_generate=True)
            res = compile_prompt(
                cohort,
                stage_id=stage_id,
                scenario_id=scenario_id,
                char_ids=char_ids,
                custom_stimulus=custom_stimulus,
            )
            return 200, res

        return 404, {"error": f"Unknown API endpoint: {method} {path}"}
    except KeyError as exc:
        return 404, {"error": str(exc)}
    except ValueError as exc:
        return 400, {"error": str(exc)}
    except Exception:
        return 500, {"error": "Internal server error"}


class StudioRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def setup(self) -> None:
        # BaseHTTPRequestHandler parses the request line and headers before
        # do_POST() can install its body deadline.  Install a socket deadline
        # first so an incomplete header cannot pin a worker forever.
        super().setup()
        try:
            self.connection.settimeout(REQUEST_HEADER_READ_TIMEOUT_SECONDS)
        except OSError:
            self.close_connection = True
            raise

    def handle(self) -> None:
        limiter = getattr(getattr(self, "server", None), "request_slots", None)
        if limiter is not None and not limiter.acquire(blocking=False):
            self.close_connection = True
            # The request line has not been parsed on this fast rejection
            # path.  Seed the fields used by send_response() and log_request()
            # so the client still receives a valid HTTP response.
            self.request_version = "HTTP/1.0"
            self.requestline = "<capacity-rejected>"
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Studio request capacity is full"})
            return
        try:
            super().handle()
        finally:
            if limiter is not None:
                limiter.release()

    def _send_bytes(self, status: int, content_type: str, payload: bytes, *, cache_control: str | None = None) -> None:
        connection = getattr(self, "connection", None)
        original_timeout: float | None = None
        if connection is not None:
            try:
                original_timeout = connection.gettimeout()
                connection.settimeout(RESPONSE_WRITE_TIMEOUT_SECONDS)
            except OSError:
                self.close_connection = True
                return
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            if cache_control is not None:
                self.send_header("Cache-Control", cache_control)
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            self.close_connection = True
        finally:
            if connection is not None:
                try:
                    connection.settimeout(original_timeout)
                except OSError:
                    self.close_connection = True

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=True).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", payload, cache_control="no-store")

    def _send_json_and_close(self, status: int, data: dict[str, Any]) -> None:
        self.close_connection = True
        self._send_json(status, data)

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
        except ValueError:
            self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Invalid request target"})
            return
        path = parsed.path
        if path in ("/", "/index.html"):
            index_file = WEB_DIR / "index.html"
            raw = index_file.read_bytes()
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", raw)
            return
        if path.startswith("/api/"):
            status, res = dispatch_api("GET", path)
            self._send_json(status, res)
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
        except ValueError:
            self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Invalid request target"})
            return
        path = parsed.path
        get_all = getattr(self.headers, "get_all", None)
        content_lengths = get_all("Content-Length") if callable(get_all) else [self.headers.get("Content-Length", "0")]
        content_lengths = content_lengths or ["0"]
        if len(content_lengths) != 1:
            self._send_json_and_close(400, {"error": "Multiple Content-Length headers are not supported"})
            return
        if "Transfer-Encoding" in self.headers:
            self._send_json_and_close(400, {"error": "Transfer-Encoding requests are not supported"})
            return
        raw_length = content_lengths[0]
        if re.fullmatch(r"[0-9]+", raw_length.strip()) is None:
            self._send_json_and_close(400, {"error": "Invalid Content-Length header"})
            return
        try:
            length = int(raw_length)
        except ValueError:
            self._send_json_and_close(400, {"error": "Invalid Content-Length header"})
            return
        if length < 0 or length > MAX_REQUEST_BYTES:
            self._send_json_and_close(413, {"error": f"Request body must be between 0 and {MAX_REQUEST_BYTES} bytes"})
            return
        if length == 0:
            raw = b"{}"
        else:
            raw_parts: list[bytes] = []
            remaining = length
            deadline = time.monotonic() + REQUEST_BODY_READ_TIMEOUT_SECONDS
            try:
                original_timeout = self.connection.gettimeout()
            except OSError:
                self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Request body read failed"})
                return
            try:
                while remaining:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0:
                        self._send_json_and_close(HTTPStatus.REQUEST_TIMEOUT, {"error": "Request body read timed out"})
                        return
                    try:
                        self.connection.settimeout(timeout)
                    except OSError:
                        self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Request body read failed"})
                        return
                    try:
                        chunk = self.rfile.read(min(remaining, REQUEST_BODY_READ_CHUNK_SIZE))
                    except socket.timeout:
                        self._send_json_and_close(HTTPStatus.REQUEST_TIMEOUT, {"error": "Request body read timed out"})
                        return
                    except OSError:
                        self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Request body read failed"})
                        return
                    if not chunk:
                        self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Request body is shorter than Content-Length"})
                        return
                    if len(chunk) > remaining:
                        self._send_json_and_close(HTTPStatus.BAD_REQUEST, {"error": "Request body exceeds Content-Length"})
                        return
                    raw_parts.append(chunk)
                    remaining -= len(chunk)
            finally:
                try:
                    self.connection.settimeout(original_timeout)
                except OSError:
                    pass
            raw = b"".join(raw_parts)
        try:
            body = json.loads(
                raw.decode("utf-8") or "{}",
                object_pairs_hook=_reject_duplicate_json_keys,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
            self._send_json(400, {"error": "Invalid JSON request body"})
            return
        status, res = dispatch_api("POST", path, body)
        self._send_json(status, res)


class StudioHTTPServer(ThreadingHTTPServer):
    """Threaded studio server with enough accept backlog for bursty clients."""

    request_queue_size = STUDIO_REQUEST_QUEUE_SIZE
    daemon_threads = False
    block_on_close = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.request_slots = threading.BoundedSemaphore(MAX_STUDIO_REQUEST_WORKERS)
        super().__init__(*args, **kwargs)


def run_studio(host: str = "127.0.0.1", port: int = 8000, open_browser: bool = False) -> None:
    server = StudioHTTPServer((host, port), StudioRequestHandler)
    url = f"http://{host}:{port}"
    print(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"  Human30 Interactive Studio running at: {url}")
    print(f"  Press Ctrl+C to stop.")
    print(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Human30 Studio...")
    finally:
        server.shutdown()
        server.server_close()
