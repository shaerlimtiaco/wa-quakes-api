"""Unit tests for the fish passage loader and the ArcGIS Pro comparison."""

import pytest

from quakes_api.culverts import compare_to_reference, fetch_culverts, parse_culverts, to_route_id


@pytest.mark.parametrize(
    "road, expected",
    [
        ("SR 410 ", "410"),
        ("I-90; EB", "090"),
        ("US 2; ROW", "002"),
        ("I-5", "005"),
        ("SR 16; EB off-ramp", "016"),
        ("", None),
        (None, None),
    ],
)
def test_route_id_from_wsdot_road_name(road, expected):
    assert to_route_id(road) == expected


def test_parse_culverts():
    data = {
        "features": [
            {
                "attributes": {
                    "Site_Num": "994899",
                    "Road_Name": "I-90; EB",
                    "MilePost_Meas": 46.3,
                    "Cnty_Name": "King",
                    "Stream_Name": "Talapus Cr",
                    "Percent_Passable_Desc": "33",
                    "LinealGain_Meas": 262.0,
                },
                "geometry": {"x": -121.5118, "y": 47.3959},
            },
            {"attributes": {"Site_Num": "1"}, "geometry": {}},  # no location
        ]
    }
    rows, skipped = parse_culverts(data)
    assert skipped == 1
    (row,) = rows
    assert row["site_num"] == "994899"
    assert row["recorded_route_id"] == "090"
    assert (row["lon"], row["lat"]) == (-121.5118, 47.3959)


def test_fetch_asks_for_king_and_pierce_barriers_only():
    class Session:
        def get(self, url, params, timeout):
            self.params = params

            class R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"features": []}

            return R()

    s = Session()
    fetch_culverts(s)
    assert "Cnty_Name IN ('King', 'Pierce')" in s.params["where"]
    assert "Barrier_Status_Desc = 'Yes'" in s.params["where"]


def test_compare_to_arcgis_pro():
    ours = {
        "1": {"route_id": "005", "arm": 10.004, "distance_m": 10.0},  # 0.004 mi off: agrees
        "2": {"route_id": "410", "arm": 20.30, "distance_m": 30.0},  # 0.2 mi off
        "4": {"route_id": "099", "arm": 5.0, "distance_m": 5.0},  # ArcGIS said route 509
    }
    reference = [
        {"site_num": "1", "route_id": "5", "route_measure": "10.00", "distance_from_route": "33"},
        {"site_num": "2", "route_id": "410", "route_measure": "20.10", "distance_from_route": "98"},
        {"site_num": "3", "route_id": "167", "route_measure": "1.00", "distance_from_route": "5"},
        {"site_num": "4", "route_id": "509", "route_measure": "5.00", "distance_from_route": "5"},
    ]
    result = compare_to_reference(ours, reference)
    assert result["compared"] == 2
    assert result["missing"] == ["3"]
    assert result["route_mismatch"] == ["4"]
    assert result["within_001"] == 1
    assert result["within_005"] == 1
    assert result["largest"][0]["site_num"] == "2"
    assert result["largest"][0]["arm_diff"] == pytest.approx(0.2)
