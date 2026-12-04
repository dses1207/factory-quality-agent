from spc.rules import Limits, Point, evaluate, max_severity, severity_floor

LIM = Limits(center=50, ucl=53, lcl=47, usl=55, lsl=45)  # sigma = 1


def pts(means):
    return [Point(f"L{i}", m, m - 0.5, m + 0.5) for i, m in enumerate(means)]


def rules(means):
    return [(v.rule, v.index) for v in evaluate(pts(means), LIM)]


def test_in_control_has_no_violations():
    assert rules([50, 50.5, 49.6, 50.2, 49.9, 50.1]) == []


def test_oos_on_single_reading_even_if_mean_is_inside():
    p = [Point("L0", 52.5, 50.0, 55.4)]
    assert {v.rule for v in evaluate(p, LIM)} == {"OOS"}  # 52.5 is inside 3 sigma, but one reading is above USL


def test_r1_beyond_three_sigma():
    assert ("R1", 2) in rules([50, 50, 53.5])


def test_r4_eight_on_one_side():
    assert ("R4", 7) in rules([50.2] * 8)


def test_trend_six_increasing():
    assert ("TREND", 5) in rules([49.0, 49.2, 49.4, 49.6, 49.8, 50.0])


def test_severity_floor_and_max():
    assert severity_floor(["R4", "OOS"]) == "P1"
    assert severity_floor(["R1", "TREND"]) == "P2"
    assert severity_floor(["R3"]) == "P3"
    assert max_severity("P3", "P1") == "P1"
