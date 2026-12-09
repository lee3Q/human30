"""Ablate the three bundled rule interventions from the pinned Human30 PR #35."""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import platform
import statistics
import subprocess
from collections import defaultdict
from pathlib import Path


PR_HEAD = "064beb4fb8d2a519a238a9c49e5df5cf7618408c"
METRICS = (
    "settlement_rate", "customer_trust", "sold_units", "defect_reports", "profit",
    "starting_inventory", "out_of_stock", "expired_inventory",
)
COLS = ("experiment", "cohort_seed", "sim_seed", "cell", "tick", *METRICS)
CELLS = tuple("".join(bits) for bits in itertools.product("01", repeat=3))


def _effects(cells: dict[str, dict], factors: list[str]) -> dict:
    effects = {name: {} for name in ("bundle", *factors)}
    interactions = {
        f"{factors[first]} × {factors[second]}": (first, second)
        for first, second in itertools.combinations(range(3), 2)
    }
    effects.update({name: {} for name in interactions})
    for metric in METRICS:
        effects["bundle"][metric] = cells["111"][metric] - cells["000"][metric]
        for index, factor in enumerate(factors):
            effects[factor][metric] = sum(
                (-1 if cell[index] == "0" else 1) * row[metric] for cell, row in cells.items()
            ) / 4
        for name, (first, second) in interactions.items():
            effects[name][metric] = sum(
                (1 if cell[first] == cell[second] else -1) * row[metric] for cell, row in cells.items()
            ) / 2
    return effects


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _pinned_environment():
    # Import from the caller's pinned PR checkout for the benchmark definitions and engine.
    from benchmarks.counterfactual_benchmark import EXPERIMENTS
    from human30 import environment
    from human30.generator import generate_cohort

    engine_checkout = Path(environment.__file__).resolve().parents[1]
    git = ["git", "-C", str(engine_checkout)]
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if head != PR_HEAD or subprocess.check_output([*git, "status", "--porcelain"], text=True).strip():
        raise ValueError("run against a clean detached checkout of PR #35 at " + PR_HEAD)
    return environment, EXPERIMENTS, generate_cohort, head


def run(csv_path: Path, *, cohort_start: int, cohorts: int, sim_start: int, sim_seeds: int) -> dict:
    environment, experiments, generate_cohort, head = _pinned_environment()
    factors_by_experiment = {e["id"]: sorted(e["rule_causes"]) for e in experiments}
    checks = {"changed_rules": 0, "judgment_state_drift": 0, "social_graph_drift": 0, "cohort_mutations": 0}
    effects = defaultdict(lambda: defaultdict(list))
    row_count = 0

    with csv_path.open("x", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=COLS, lineterminator="\n")
        writer.writeheader()
        for cohort_seed in range(cohort_start, cohort_start + cohorts):
            cohort = generate_cohort(cohort_seed)
            before_cohort = json.dumps(cohort, sort_keys=True, ensure_ascii=False)
            for sim_seed in range(sim_start, sim_start + sim_seeds):
                for experiment in experiments:
                    name = experiment["id"]
                    factors = factors_by_experiment[name]
                    cells_by_tick = defaultdict(dict)
                    for cell in CELLS:
                        enabled = {key for key, bit in zip(factors, cell, strict=True) if bit == "1"}
                        config = experiment["baseline_rules"] | {
                            key: experiment["intervention_rules"][key] for key in enabled
                        }
                        result = environment.simulate_environment(cohort, rules=config, sim_seed=sim_seed, ticks=4)
                        if cell == "000":
                            baseline = result
                        else:
                            changed = {key for key, value in result["rules"].items() if value != baseline["rules"][key]}
                            checks["changed_rules"] += changed != enabled
                            checks["judgment_state_drift"] += result["judgment_states"] != baseline["judgment_states"]
                            checks["social_graph_drift"] += result["social_graph"] != baseline["social_graph"]
                        sold = defects = profit = 0
                        for tick in result["ticks"]:
                            sold += tick["economy"]["sold_units"]
                            defects += tick["hidden_defect_count"]
                            profit += tick["economy"]["profit"]
                            row = {
                                "settlement_rate": tick["settlement_rate"],
                                "customer_trust": tick["economy"]["customer_trust"],
                                "sold_units": sold,
                                "defect_reports": defects,
                                "profit": round(profit, 6),
                                "starting_inventory": tick["economy"]["starting_inventory_units"],
                                "out_of_stock": tick["failure_reasons"].get("inventory_unavailable", 0),
                                "expired_inventory": tick["failure_reasons"].get("expired_inventory", 0),
                            }
                            cells_by_tick[tick["tick"]][cell] = row
                            writer.writerow({
                                "experiment": name, "cohort_seed": cohort_seed, "sim_seed": sim_seed,
                                "cell": cell, "tick": tick["tick"], **row,
                            })
                            row_count += 1
                    for tick, cells in cells_by_tick.items():
                        for contrast, metrics in _effects(cells, factors).items():
                            for metric, value in metrics.items():
                                effects[name, tick, contrast, metric][cohort_seed].append(value)
            checks["cohort_mutations"] += json.dumps(cohort, sort_keys=True, ensure_ascii=False) != before_cohort

    summary = {}
    for (name, tick, contrast, metric), batches in sorted(effects.items()):
        means = [statistics.fmean(batch) for batch in batches.values()]
        by_tick = summary.setdefault(name, {}).setdefault(str(tick), {})
        by_tick.setdefault(contrast, {})[metric] = {
            "mean": round(statistics.fmean(means), 6),
            "min_cohort_mean": round(min(means), 6),
            "max_cohort_mean": round(max(means), 6),
            "negative_cohort_means": sum(value < -1e-9 for value in means),
        }
    return {
        "schema_version": 2,
        "engine_commit": head,
        "runner_sha256": _digest(Path(__file__)),
        "python": platform.python_version(),
        "cohort_range": [cohort_start, cohort_start + cohorts],
        "sim_seed_range": [sim_start, sim_start + sim_seeds],
        "seed_range_convention": "half-open",
        "factors_by_experiment": factors_by_experiment,
        "csv_sha256": _digest(csv_path),
        "rows": row_count,
        "failed_checks": checks,
        "summary": summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cohort-start", type=int, default=201)
    parser.add_argument("--cohorts", type=int, default=48)
    parser.add_argument("--sim-start", type=int, default=2001)
    parser.add_argument("--sim-seeds", type=int, default=3)
    args = parser.parse_args()
    if args.cohorts < 1 or args.sim_seeds < 1:
        parser.error("cohort and simulation seed counts must be positive")
    if args.out.exists() or args.csv.resolve() == args.out.resolve():
        parser.error("report must be a new path distinct from the CSV")
    try:
        report = run(
            args.csv, cohort_start=args.cohort_start, cohorts=args.cohorts,
            sim_start=args.sim_start, sim_seeds=args.sim_seeds,
        )
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except (OSError, ValueError, ModuleNotFoundError) as exc:
        parser.error(str(exc))
    return int(any(report["failed_checks"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
