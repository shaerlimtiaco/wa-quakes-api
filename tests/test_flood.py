"""Unit tests for flood zone classification and the comparison with published results."""

import pytest

from quakes_api.flood import classify, compare_exposure


@pytest.mark.parametrize(
    "zone, subtype, expected",
    [
        ("AE", "FLOODWAY", (1, "100-year")),
        ("A", None, (1, "100-year")),
        ("VE", None, (1, "100-year")),
        ("X", "0.2 PCT ANNUAL CHANCE FLOOD HAZARD", (2, "500-year")),
        ("X", "AREA WITH REDUCED FLOOD RISK DUE TO LEVEE", (3, "Levee-protected")),
        ("X", "AREA OF MINIMAL FLOOD HAZARD", (None, None)),
        ("D", None, (None, None)),
        (None, None, (None, None)),
        # Real files: pandas reads an empty cell as NaN (a float), not None
        ("AE", float("nan"), (1, "100-year")),
        ("X", float("nan"), (None, None)),
        (float("nan"), float("nan"), (None, None)),
        # 100-year wins even if the subtype also mentions a levee
        ("AE", "AREA WITH REDUCED FLOOD RISK DUE TO LEVEE", (1, "100-year")),
    ],
)
def test_classify(zone, subtype, expected):
    assert classify(zone, subtype) == expected


def exposure(**kw):
    base = {
        "year_100": 0,
        "year_500": 0,
        "levee": 0,
        "total": 0,
        "city_sqmi": 10.0,
        "sqmi_100": 0.0,
        "sqmi_500": 0.0,
        "sqmi_levee": 0.0,
    }
    return {**base, **kw}


def test_compare_exposure():
    ours = {
        "Kent": exposure(
            year_100=502,
            year_500=36,
            levee=762,
            total=1300,
            city_sqmi=34.42,
            sqmi_100=3.03,
            sqmi_500=0.13,
            sqmi_levee=1.52,
        ),
        "Renton": exposure(year_100=119, year_500=1300, levee=1, total=1420),  # off by one
    }
    buildings_ref = [
        {"name": "Kent", "year_100": "502", "year_500": "36", "levee": "762", "total": "1300"},
        {"name": "Renton", "year_100": "119", "year_500": "1301", "levee": "1", "total": "1421"},
        {"name": "Fife", "year_100": "86", "year_500": "20", "levee": "1212", "total": "1318"},
    ]
    land_ref = [{"NAME": "Kent", "pct_100yr": "8.8", "pct_500yr": "0.4", "pct_levee": "4.4"}]
    result = compare_exposure(ours, buildings_ref, land_ref)
    assert result["buildings_matched"] == 1  # Renton is off by one; Fife wasn't computed
    assert [r["match"] for r in result["buildings"]] == [True, False, False]
    assert result["land_matched"] == 1
