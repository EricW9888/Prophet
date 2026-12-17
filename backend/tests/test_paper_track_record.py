"""Finished paper runs are judged against chance, not by their average alone."""

from investos.services.shadow_metrics import track_record


def runs(gaps, same_day=False):
    return [
        ("2026-11-01" if same_day else f"2026-11-{i + 1:02d}", gap)
        for i, gap in enumerate(gaps)
    ]


def test_runs_that_all_beat_the_portfolio_stand_out_from_chance():
    result = track_record(runs([0.01, 0.02, 0.015, 0.01, 0.03, 0.02, 0.01, 0.02]))
    # Only the all-positive and all-negative patterns are as large: 2 of 256.
    assert result["chance_share"] == round(2 / 256, 4)
    assert result["verdict"] == "ahead"


def test_an_average_carried_by_one_big_gap_is_chance():
    result = track_record(runs([0.20, -0.01, 0.0, -0.02, 0.01, -0.01, 0.0, -0.01]))
    assert result["mean_gap"] > 0
    assert result["median_gap"] <= 0
    assert result["verdict"] == "chance"


def test_runs_started_the_same_day_count_once():
    # Eight runs from one day share one market: one group, too few to judge.
    result = track_record(runs([0.01] * 8, same_day=True))
    assert result["runs"] == 8
    assert result["groups"] == 1
    assert result["verdict"] == "too_few"
    assert result["chance_share"] is None


def test_fewer_than_six_groups_cannot_be_judged():
    result = track_record(runs([0.05, 0.04, 0.06, 0.05, 0.07]))
    assert result["verdict"] == "too_few"


def test_runs_that_all_trail_are_reported_as_behind():
    result = track_record(runs([-0.01] * 7))
    assert result["verdict"] == "behind"
    assert result["ahead"] == 0


def test_many_groups_use_a_fixed_seed():
    gaps = [0.01 * ((i % 5) - 2) for i in range(20)]
    assert track_record(runs(gaps)) == track_record(runs(gaps))
