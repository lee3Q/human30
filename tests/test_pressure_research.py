import csv

import pytest

from human30.counterfactual import run_counterfactual
from human30.generator import generate_cohort
from human30.simulator import PAIRED_RANDOMNESS, simulate_scene
from research.w24.pressure import FIELDS, collect, summarize


def test_world_model_receipt_matches_isolated_same_seed_scenes():
    cohort = generate_cohort(9)
    config = {"stage_id": "S04", "scenario_id": "SC02", "sim_seed": 71}
    result = run_counterfactual(cohort, char_id=5, axis="world_model", **config)
    metadata = result["manifest"]["environment"]
    assert metadata["arm_sim_seeds"] == [71, 71]
    assert metadata["arm_prior_votes"] == [{}, {"5": 6}]
    assert metadata["randomness"] == PAIRED_RANDOMNESS
    for index, votes in enumerate(({}, {5: 6})):
        replay = simulate_scene(cohort, **config, randomness=PAIRED_RANDOMNESS, prior_votes=votes)
        expected = next(p for p in replay["participants"] if p["id"] == 5)
        assert result[f"arm_{index}"] == expected


def test_pressure_collector_is_reproducible_and_checks_controls(tmp_path):
    files = [tmp_path / f"{index}.csv" for index in range(2)]
    manifests = [collect(path, range(10, 11), range(42, 43)) for path in files]
    assert manifests[0] == manifests[1]
    assert files[0].read_bytes() == files[1].read_bytes()
    report = summarize(files[0])
    assert report["cases"] == 30
    assert report["csv_sha256"] == manifests[0]["csv_sha256"]
    assert not any(report["failed_checks"].values())
    assert report["summary"]["SC01"]["paired_pressure_6"]["means"]["other_target_changes"] == 0
    assert report["summary"]["all"]["legacy_seed_only"]["means"]["other_target_changes"] > 0

    with files[0].open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    rows[0]["replay_matches"] = "0"
    with files[0].open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows[:-1])
    with pytest.raises(ValueError, match="incomplete paired cases"):
        summarize(files[0])
    with files[0].open("a", encoding="utf-8", newline="") as target:
        csv.DictWriter(target, fieldnames=FIELDS).writerow(rows[-1])
    assert summarize(files[0])["failed_checks"]["paired_replay_mismatches"] == 1
