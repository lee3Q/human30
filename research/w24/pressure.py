"""Collect and summarize paired nomination-pressure experiments in Human30."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from human30.catalog import SCENARIOS, STAGES
from human30.generator import generate_cohort
from human30.simulator import LEGACY_RANDOMNESS, PAIRED_RANDOMNESS, simulate_scene


# arm name, stream, added votes, offset from the baseline simulation seed
ARMS = (
    ("paired_replay", PAIRED_RANDOMNESS, 0, 0),
    ("paired_pressure_1", PAIRED_RANDOMNESS, 1, 0),
    ("paired_pressure_3", PAIRED_RANDOMNESS, 3, 0),
    ("paired_pressure_6", PAIRED_RANDOMNESS, 6, 0),
    ("legacy_pressure_only", LEGACY_RANDOMNESS, 6, 0),
    ("legacy_seed_only", LEGACY_RANDOMNESS, 0, 7),
    ("legacy_pressure_and_seed", LEGACY_RANDOMNESS, 6, 7),
)
FIELDS = (
    "cohort_seed", "sim_seed", "stage", "scenario", "focal_id", "arm",
    "baseline_stress", "stress_delta", "target_changed", "reflex_changed",
    "valence_delta", "arousal_delta", "public_choice_changed",
    "other_target_changes", "other_stress_changes", "other_reflex_changes",
    "vote_tally_l1", "plurality_changed", "top_vote_delta", "replay_matches",
)
METRICS = FIELDS[7:-1]
BOOTSTRAP_METRICS = ("stress_delta", "target_changed", "other_target_changes")


def _measure(baseline: dict, other: dict, focal_id: int) -> dict:
    before = {p["id"]: p for p in baseline["participants"]}
    after = {p["id"]: p for p in other["participants"]}
    first, second = before[focal_id], after[focal_id]
    others = [cid for cid in before if cid != focal_id]
    a = Counter(p["target_id"] for p in before.values())
    b = Counter(p["target_id"] for p in after.values())
    a_max, b_max = max(a.values()), max(b.values())
    a_winners = {cid for cid, count in a.items() if count == a_max}
    b_winners = {cid for cid, count in b.items() if count == b_max}
    return {
        "baseline_stress": first["stress_arousal"],
        "stress_delta": second["stress_arousal"] - first["stress_arousal"],
        "target_changed": int(first["target_id"] != second["target_id"]),
        "reflex_changed": int(first["activated_reflex"] != second["activated_reflex"]),
        "valence_delta": second["emotion"]["valence"] - first["emotion"]["valence"],
        "arousal_delta": second["emotion"]["arousal"] - first["emotion"]["arousal"],
        "public_choice_changed": int(first["public_claim_id"] != second["public_claim_id"]),
        "other_target_changes": sum(before[c]["target_id"] != after[c]["target_id"] for c in others),
        "other_stress_changes": sum(before[c]["stress_arousal"] != after[c]["stress_arousal"] for c in others),
        "other_reflex_changes": sum(before[c]["activated_reflex"] != after[c]["activated_reflex"] for c in others),
        "vote_tally_l1": sum(abs(a[c] - b[c]) for c in a.keys() | b.keys()),
        "plurality_changed": int(a_winners != b_winners),
        "top_vote_delta": b_max - a_max,
        "replay_matches": int(all(baseline[key] == other[key] for key in baseline if key != "generated_at")),
    }


def _rows(cohort_seeds: range, sim_seeds: range):
    for cohort_seed in cohort_seeds:
        cohort = generate_cohort(cohort_seed)
        ids = [p["id"] for p in cohort["characters"]]
        for sim_seed in sim_seeds:
            focal_id = ids[(cohort_seed + 7 * sim_seed) % len(ids)]
            for stage_id in STAGES:
                for scenario_id in SCENARIOS:
                    scene = {"stage_id": stage_id, "scenario_id": scenario_id, "provider": "engine"}
                    baselines = {
                        protocol: simulate_scene(cohort, **scene, sim_seed=sim_seed, randomness=protocol)
                        for protocol in (PAIRED_RANDOMNESS, LEGACY_RANDOMNESS)
                    }
                    for arm, protocol, dose, offset in ARMS:
                        intervention = simulate_scene(
                            cohort, **scene, sim_seed=sim_seed + offset, randomness=protocol,
                            prior_votes={focal_id: dose} if dose else None,
                        )
                        yield {
                            "cohort_seed": cohort_seed, "sim_seed": sim_seed,
                            "stage": stage_id, "scenario": scenario_id, "focal_id": focal_id, "arm": arm,
                            **_measure(baselines[protocol], intervention, focal_id),
                        }


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def collect(out: Path, cohort_seeds: range, sim_seeds: range) -> dict:
    root = Path(__file__).resolve().parents[2]
    sources = sorted([
        *root.glob("human30/*.py"), *root.glob("tables/*.json"),
        root / "data/personas.json", Path(__file__).resolve(),
    ])
    with out.open("x", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(_rows(cohort_seeds, sim_seeds))
    return {
        "schema_version": 1,
        "python": platform.python_version(),
        "cohort_seeds": [cohort_seeds.start, cohort_seeds.stop],
        "sim_seeds": [sim_seeds.start, sim_seeds.stop],
        "seed_range_convention": "half-open",
        "stages": list(STAGES),
        "scenarios": list(SCENARIOS),
        "arms": {
            arm: {"randomness": protocol, "prior_votes": dose, "seed_offset": offset}
            for arm, protocol, dose, offset in ARMS
        },
        "row_count": len(cohort_seeds) * len(sim_seeds) * len(STAGES) * len(SCENARIOS) * len(ARMS),
        "csv_sha256": _sha256(out),
        "source_sha256": {str(path.relative_to(root)): _sha256(path) for path in sources},
    }


def _cluster_interval(cohort_means: list[float]) -> list[float] | None:
    if len(cohort_means) < 2:
        return None
    rng = random.Random(2401)
    estimates = sorted(statistics.fmean(rng.choices(cohort_means, k=len(cohort_means))) for _ in range(1000))
    return [round(estimates[25], 6), round(estimates[974], 6)]


def summarize(data: Path) -> dict:
    groups = defaultdict(lambda: defaultdict(Counter))
    seen = defaultdict(set)
    checks = dict.fromkeys((
        "paired_replay_mismatches", "paired_other_stress_or_reflex_changes",
        "paired_nonpublic_other_target_changes", "invalid_pressure_stress_delta",
        "dose_monotonicity_failures",
    ), 0)
    expected_arms = {item[0] for item in ARMS}
    stress_by_case = defaultdict(dict)
    with data.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != list(FIELDS):
            raise ValueError("unexpected pressure CSV columns")
        for row in reader:
            arm, scenario, stage = row["arm"], row["scenario"], row["stage"]
            case = (int(row["cohort_seed"]), int(row["sim_seed"]), stage, scenario, int(row["focal_id"]))
            if arm not in expected_arms or scenario not in SCENARIOS or stage not in STAGES or arm in seen[case]:
                raise ValueError(f"unknown or duplicate arm {arm} for case {case}")
            seen[case].add(arm)
            values = {metric: int(row[metric]) for metric in METRICS}
            for stratum in ("all", scenario):
                totals = groups[stratum, arm][case[0]]
                totals.update(values)
                totals["n"] += 1
            if arm == "paired_replay":
                checks["paired_replay_mismatches"] += int(row["replay_matches"]) != 1
            if arm.startswith("paired_pressure_"):
                dose = int(arm.rsplit("_", 1)[1])
                stress_by_case[case][dose] = values["stress_delta"]
                checks["paired_other_stress_or_reflex_changes"] += bool(
                    values["other_stress_changes"] or values["other_reflex_changes"]
                )
                checks["paired_nonpublic_other_target_changes"] += (
                    scenario != "SC02" and bool(values["other_target_changes"])
                )
                # Stress is rounded and capped at 99 in the simulator.
                lower = min(99 - int(row["baseline_stress"]), int(6.5 * dose))
                upper = min(99 - int(row["baseline_stress"]), int(6.5 * dose + 0.5))
                checks["invalid_pressure_stress_delta"] += not lower <= values["stress_delta"] <= upper
    if not seen or any(arms != expected_arms for arms in seen.values()):
        raise ValueError("pressure CSV contains no cases or incomplete paired cases")
    for by_dose in stress_by_case.values():
        checks["dose_monotonicity_failures"] += not by_dose[1] <= by_dose[3] <= by_dose[6]
    summaries = {}
    for (stratum, arm), cohort_totals in sorted(groups.items()):
        clusters = [cohort_totals[seed] for seed in sorted(cohort_totals)]
        summaries.setdefault(stratum, {})[arm] = {
            "pairs": sum(c["n"] for c in clusters),
            "cohorts": len(clusters),
            "means": {
                key: round(statistics.fmean(c[key] / c["n"] for c in clusters), 6) for key in METRICS
            },
            "cluster_bootstrap_95": {
                key: _cluster_interval([c[key] / c["n"] for c in clusters]) for key in BOOTSTRAP_METRICS
            },
        }
    return {
        "schema_version": 1, "csv_sha256": _sha256(data), "cases": len(seen),
        "failed_checks": checks, "summary": summaries,
    }


def _write_report(path: Path, report: dict) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collector = commands.add_parser("collect")
    collector.add_argument("--csv", required=True, type=Path)
    collector.add_argument("--manifest", required=True, type=Path)
    collector.add_argument("--cohort-start", type=int, default=1)
    collector.add_argument("--cohorts", type=int, default=10)
    collector.add_argument("--sim-start", type=int, default=42)
    collector.add_argument("--sim-seeds", type=int, default=2)
    analysis = commands.add_parser("summarize")
    analysis.add_argument("--csv", required=True, type=Path)
    analysis.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "collect":
            if args.cohorts < 1 or args.sim_seeds < 1:
                parser.error("cohort and simulation seed counts must be positive")
            if args.manifest.exists() or args.csv.resolve() == args.manifest.resolve():
                parser.error("manifest must be a new path distinct from the CSV")
            cohorts = range(args.cohort_start, args.cohort_start + args.cohorts)
            seeds = range(args.sim_start, args.sim_start + args.sim_seeds)
            _write_report(args.manifest, collect(args.csv, cohorts, seeds))
        else:
            report = summarize(args.csv)
            _write_report(args.out, report)
            return int(any(report["failed_checks"].values()))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
