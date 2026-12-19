"""Tests for parsing USGS GeoJSON, using small hand-made features."""

from datetime import UTC, datetime

from quakes_api.usgs import parse_features, window_start


def feature(fid, time_ms=1_700_000_000_000, coords=(-122.3, 47.6, 12.5), mag=2.1):
    return {
        "id": fid,
        "properties": {"mag": mag, "place": "near Seattle", "time": time_ms, "url": "u"},
        "geometry": {"type": "Point", "coordinates": list(coords)},
    }


def test_parses_one_feature():
    (row,) = parse_features({"features": [feature("uw1")]})
    assert row["id"] == "uw1"
    assert row["lon"] == -122.3 and row["lat"] == 47.6
    assert row["depth_km"] == 12.5
    assert row["occurred_at"] == datetime.fromtimestamp(1_700_000_000, tz=UTC)


def test_duplicate_ids_are_kept_once():
    rows = parse_features({"features": [feature("uw1", mag=2.0), feature("uw1", mag=2.4)]})
    assert len(rows) == 1
    assert rows[0]["magnitude"] == 2.4  # the later copy wins


def test_skips_features_missing_time_or_coordinates():
    no_time = feature("a")
    no_time["properties"]["time"] = None
    no_coords = feature("b", coords=())
    assert parse_features({"features": [no_time, no_coords, feature("c")]})[0]["id"] == "c"


def test_missing_depth_is_none():
    (row,) = parse_features({"features": [feature("uw2", coords=(-122.3, 47.6))]})
    assert row["depth_km"] is None


def test_empty_feed():
    assert parse_features({"features": []}) == []


def test_keeps_event_type_and_review_status():
    blast = feature("uw3")
    blast["properties"].update({"type": "quarry blast", "status": "reviewed"})
    (row,) = parse_features({"features": [blast]})
    assert row["event_type"] == "quarry blast"
    assert row["review_status"] == "reviewed"


def test_window_starts_at_midnight_utc():
    now = datetime(2026, 12, 19, 6, 46, tzinfo=UTC)
    assert window_start(30, now) == datetime(2026, 11, 19, tzinfo=UTC)
