"""Human30 — Empirical 4-Layer Human Cohort Generator & Dual-Surface Multi-Agent Behavioral Simulator."""

from human30.cards import cohort_analytics, compute_rankings, make_card, one_liner, render_card
from human30.catalog import get_scenario, get_stage, list_scenarios, list_stages
from human30.counterfactual import run_counterfactual
from human30.environment import (
    DEFAULT_RULES,
    EnvironmentRules,
    attribute_failures,
    build_judgment_states,
    compare_environments,
    derive_judgment_state,
    run_environment_counterfactual,
    run_environment_simulation,
    simulate_environment,
)
from human30.evaluate import InvalidPair, evaluate
from human30.generator import generate_cohort, list_seeds, load_cohort, load_personas, load_tables, save_cohort
from human30.paired import AXES, build_run, digest
from human30.prompt_compiler import compile_prompt
from human30.market import (
    optimize_policy,
    optimize_pricing_policy,
    run_multi_shop_market,
    run_policy_optimizer,
    simulate_competitive_market,
    simulate_multi_shop_market,
)
from human30.simulator import interrogate_character, run_multi_simulation, simulate_scene

__version__ = "2.0.0"

__all__ = [
    "AXES",
    "DEFAULT_RULES",
    "EnvironmentRules",
    "InvalidPair",
    "__version__",
    "build_run",
    "cohort_analytics",
    "attribute_failures",
    "build_judgment_states",
    "compare_environments",
    "compile_prompt",
    "compute_rankings",
    "digest",
    "derive_judgment_state",
    "evaluate",
    "generate_cohort",
    "get_scenario",
    "get_stage",
    "interrogate_character",
    "list_scenarios",
    "list_seeds",
    "list_stages",
    "load_cohort",
    "load_personas",
    "load_tables",
    "make_card",
    "optimize_policy",
    "optimize_pricing_policy",
    "one_liner",
    "render_card",
    "run_counterfactual",
    "run_environment_counterfactual",
    "run_environment_simulation",
    "run_multi_shop_market",
    "run_policy_optimizer",
    "run_multi_simulation",
    "save_cohort",
    "simulate_scene",
    "simulate_environment",
    "simulate_competitive_market",
    "simulate_multi_shop_market",
]
