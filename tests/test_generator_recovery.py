"""Recovery and replay invariants for the library cohort store."""

from concurrent.futures import ThreadPoolExecutor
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
