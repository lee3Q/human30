"""Recovery and replay invariants for the library cohort store."""

from concurrent.futures import ThreadPoolExecutor
import json
import time

from human30 import generator


def test_auto_generated_seed_is_created_once_under_concurrent_replay(tmp_path, monkeypatch):
    original = generator.generate_cohort(123)
    calls = 0

    def slow_generate(seed):
        nonlocal calls
        calls += 1
        time.sleep(0.03)
        return original

    monkeypatch.setattr(generator, "generate_cohort", slow_generate)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: generator.load_cohort(123, runs_dir=tmp_path, auto_generate=True),
                range(8),
            )
        )

    assert calls == 1
    assert all(result == results[0] for result in results)
    assert generator.load_cohort(123, runs_dir=tmp_path) == results[0]


def test_auto_generated_seed_recovers_from_truncated_json(tmp_path):
    seed_path = tmp_path / "seed_123.json"
    seed_path.write_text('{"seed": 123, "characters": [', encoding="utf-8")

    recovered = generator.load_cohort(123, runs_dir=tmp_path, auto_generate=True)

    assert recovered["seed"] == 123
    assert json.loads(seed_path.read_text(encoding="utf-8")) == recovered


def test_auto_generated_seed_recovers_from_valid_but_incomplete_json(tmp_path):
    seed_path = tmp_path / "seed_123.json"
    seed_path.write_text(json.dumps({"seed": 123, "characters": []}), encoding="utf-8")

    recovered = generator.load_cohort(123, runs_dir=tmp_path, auto_generate=True)

    assert len(recovered["characters"]) == 30
    assert json.loads(seed_path.read_text(encoding="utf-8")) == recovered


def test_auto_generated_seed_recovers_from_a_valid_but_partial_character_array(tmp_path):
    complete = generator.generate_cohort(123)
    partial = dict(complete)
    partial["characters"] = complete["characters"][:2]
    seed_path = tmp_path / "seed_123.json"
    seed_path.write_text(json.dumps(partial), encoding="utf-8")

    recovered = generator.load_cohort(123, runs_dir=tmp_path, auto_generate=True)

    assert len(recovered["characters"]) == 30
    assert json.loads(seed_path.read_text(encoding="utf-8")) == recovered


def test_auto_generated_seed_recovers_from_duplicate_character_ids(tmp_path):
    complete = generator.generate_cohort(123)
    corrupt = dict(complete)
    corrupt["characters"] = list(complete["characters"])
    corrupt["characters"][1] = dict(corrupt["characters"][0])
    seed_path = tmp_path / "seed_123.json"
    seed_path.write_text(json.dumps(corrupt), encoding="utf-8")

    recovered = generator.load_cohort(123, runs_dir=tmp_path, auto_generate=True)

    assert len(recovered["characters"]) == 30
    assert len({character["id"] for character in recovered["characters"]}) == 30


def test_load_cohort_rejects_a_valid_json_file_for_the_wrong_seed(tmp_path):
    seed_path = tmp_path / "seed_123.json"
    seed_path.write_text(json.dumps({"seed": 999, "characters": [{"id": 1}, {"id": 2}]}), encoding="utf-8")

    try:
        generator.load_cohort(123, runs_dir=tmp_path)
    except ValueError as exc:
        assert "does not match" in str(exc)
    else:
        raise AssertionError("a saved cohort for another seed must be rejected")


def test_list_seeds_omits_a_valid_but_partial_saved_cohort(tmp_path):
    complete = generator.generate_cohort(123)
    partial = dict(complete)
    partial["characters"] = complete["characters"][:2]
    (tmp_path / "seed_123.json").write_text(json.dumps(partial), encoding="utf-8")

    assert generator.list_seeds(tmp_path) == []
