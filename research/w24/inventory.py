"""Test whether inventory carry-over mediates the PR #35 settlement reversal."""

from __future__ import annotations

import argparse
import csv
import json
import platform
import statistics
from collections import defaultdict
from pathlib import Path

from factorial import _digest, _pinned_environment


def _replay(engine, source: dict, *, replenish: bool) -> list[dict]:
    rules = engine.EnvironmentRules.from_mapping(source["rules"])
    states = source["judgment_states"]
    graph = source["social_graph"]
    negative_signals = {}
    inventory = {"units": float(len(states)), "age_hours": 0, "storage_cost": 0.0}
    previous_adoption = 0.0
    ticks = []
    for tick in range(1, rules.ticks + 1):
        if replenish:
            inventory["units"] = float(len(states))
        row, negative_signals, inventory = engine._simulate_tick(
            states, graph, rules, tick=tick, seed=source["sim_seed"],
            previous_adoption=previous_adoption, negative_signals=negative_signals, inventory=inventory,
        )
        previous_adoption = row["adoption_rate"]
        ticks.append(row)
    return ticks


def run(csv_path: Path) -> dict:
    engine, experiments, generate_cohort, head = _pinned_environment()
    means = defaultdict(list)
    checks = {"native_replay": 0, "first_tick_restock": 0}
    rows = 0
    with csv_path.open("x", encoding="utf-8", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow((
            "experiment", "cohort_seed", "sim_seed", "inventory", "rules", "tick",
            "settlement_rate", "starting_inventory", "sold_units", "out_of_stock",
        ))
        for cohort_seed in range(401, 425):
            cohort = generate_cohort(cohort_seed)
            for sim_seed in range(4001, 4004):
                for experiment in experiments:
                    name = experiment["id"]
                    paired = {}
                    for arm in ("baseline", "intervention"):
                        source = engine.simulate_environment(
                            cohort, rules=experiment[f"{arm}_rules"], sim_seed=sim_seed, ticks=4,
                        )
                        carried = _replay(engine, source, replenish=False)
                        restocked = _replay(engine, source, replenish=True)
                        checks["native_replay"] += carried != source["ticks"]
                        checks["first_tick_restock"] += carried[0] != restocked[0]
                        for inventory_name, tick_rows in (("carried", carried), ("restocked", restocked)):
                            paired[inventory_name, arm] = tick_rows
                            for row in tick_rows:
                                writer.writerow((
                                    name, cohort_seed, sim_seed, inventory_name, arm, row["tick"],
                                    row["settlement_rate"], row["economy"]["starting_inventory_units"],
                                    row["economy"]["sold_units"], row["failure_reasons"].get("inventory_unavailable", 0),
                                ))
                                rows += 1
                    for inventory_name in ("carried", "restocked"):
                        before = paired[inventory_name, "baseline"]
                        after = paired[inventory_name, "intervention"]
                        for left, right in zip(before, after, strict=True):
                            means[name, inventory_name, right["tick"]].append(
                                right["settlement_rate"] - left["settlement_rate"]
                            )
    result = {}
    for (name, inventory_name, tick), deltas in sorted(means.items()):
        result.setdefault(name, {}).setdefault(inventory_name, {})[str(tick)] = {
            "mean_settlement_rate_delta": round(statistics.fmean(deltas), 6),
            "negative_pairs": sum(delta < 0 for delta in deltas),
            "pairs": len(deltas),
        }
    return {
        "schema_version": 1,
        "engine_commit": head,
        "runner_sha256": _digest(Path(__file__)),
        "pinned_loader_sha256": _digest(Path(__file__).with_name("factorial.py")),
        "python": platform.python_version(),
        "cohort_range": [401, 425],
        "sim_seed_range": [4001, 4004],
        "seed_range_convention": "half-open",
        "csv_sha256": _digest(csv_path),
        "rows": rows,
        "failed_checks": checks,
        "summary": result,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() or args.csv.resolve() == args.out.resolve():
        parser.error("report must be a new path distinct from the CSV")
    try:
        result = run(args.csv)
        with args.out.open("x", encoding="utf-8") as output:
            json.dump(result, output, indent=2)
            output.write("\n")
    except (OSError, ValueError, ModuleNotFoundError) as exc:
        parser.error(str(exc))
    return int(any(result["failed_checks"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
