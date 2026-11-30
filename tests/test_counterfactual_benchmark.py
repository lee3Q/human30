from benchmarks.counterfactual_benchmark import EXPERIMENTS, run_suite


def test_flagship_suite_covers_three_30_persona_counterfactuals():
    report = run_suite(max_seconds=0.95)

    assert report["all_checks_passed"] is True
    assert report["experiment_count"] == 3
    assert [row["name"] for row in report["experiments"]] == [item["name"] for item in EXPERIMENTS]
    assert all(row["cohort_size"] == 30 for row in report["experiments"])
    assert all(row["checks"]["changed_rules"] for row in report["experiments"])
    assert all(row["runtime_seconds"] < row["max_runtime_seconds"] for row in report["experiments"])

