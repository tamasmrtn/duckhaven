"""The gate's verdicts: `uv run pytest .claude/skills/duckhaven-perf/scripts/test_analyse.py`."""

from analyse import analyse, change, verdict


def rows(factor: float, passes: int = 2, **extra) -> list[dict]:
    return [
        {
            "arm": arm,
            "scenario": "warm",
            "catalog": "ice",
            "pass": p,
            "query": f"q{q:02d}",
            "client_ms": (100 + q + p) * (factor if arm == "cand" else 1.0),
            **extra,
        }
        for arm in ("base", "cand")
        for p in range(1, passes + 1)
        for q in range(1, 23)
    ]


def test_identical_arms_pass():
    report, ok = analyse(rows(1.0), 0.03)
    assert ok and "PASS" in report


def test_slower_change_fails():
    report, ok = analyse(rows(1.2), 0.03)
    assert not ok and "| FAIL |" in report and "q01 client_ms +20%" in report


def test_one_pass_never_decides():
    assert not analyse(rows(1.0, passes=1), 0.03)[1]
    assert verdict({"delta": 0.2, "lo": 0.19, "hi": 0.21}, 0.03, 1) == "INCONCLUSIVE"


def test_noise_wider_than_margin_is_inconclusive():
    assert verdict({"delta": 0.0, "lo": -0.08, "hi": 0.08}, 0.03, 2) == "INCONCLUSIVE"


def test_slower_on_average_but_noisy_is_not_yet_a_failure():
    assert verdict({"delta": 0.07, "lo": -0.05, "hi": 0.21}, 0.03, 2) == "INCONCLUSIVE"


def test_small_but_certain_slowdown_fails():
    assert verdict({"delta": 0.02, "lo": 0.01, "hi": 0.03}, 0.03, 2) == "FAIL"


def test_new_failure_blocks():
    bad = rows(1.0) + [
        {
            "arm": "cand",
            "scenario": "warm",
            "catalog": "ice",
            "pass": 1,
            "query": "q01",
            "error": "boom",
        }
    ]
    assert not analyse(bad, 0.03)[1]


def test_no_overlap_gives_no_cell():
    assert change({("q01", 1): [1.0]}, {}) is None
