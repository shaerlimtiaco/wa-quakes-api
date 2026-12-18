"""Unit tests for the WSDOT highway loader: parsing and paging, no database needed."""

import pytest

from quakes_api.highways import fetch_wsdot, is_mainline, parse_routes


def feature(route_id, paths):
    return {"attributes": {"RouteID": route_id}, "geometry": {"paths": paths}}


def test_mainline_routes_have_three_characters():
    assert is_mainline("005")
    assert is_mainline("410")
    assert not is_mainline("005COABCDEF")  # a ramp or couplet
    assert not is_mainline(None)


def test_parse_keeps_measures_and_numbers_parts():
    data = {
        "features": [
            feature(
                "005",
                [
                    [[-122.4, 47.5, 0.0], [-122.3, 47.5, 4.7]],
                    [[-122.2, 47.6, 6.0], [-122.1, 47.6, 9.5]],
                ],
            ),
            feature("005RA12345", [[[-122.0, 47.0, 0.0], [-122.1, 47.1, 0.3]]]),  # ramp: dropped
        ]
    }
    rows, skipped = parse_routes(data)
    assert skipped == 0
    assert [(r["route_id"], r["part"]) for r in rows] == [("005", 0), ("005", 1)]
    assert rows[0]["wkt"] == "LINESTRING M (-122.4 47.5 0.0, -122.3 47.5 4.7)"


def test_parts_without_measures_are_skipped_and_counted():
    data = {
        "features": [
            feature("099", [[[-122.3, 47.5, None], [-122.3, 47.6, 2.0]]]),  # missing a measure
            feature("099", [[[-122.3, 47.5, 1.0]]]),  # only one vertex
            feature("099", [[[-122.3, 47.5, 1.0], [-122.3, 47.6, 2.0]]]),
        ]
    }
    rows, skipped = parse_routes(data)
    assert len(rows) == 1
    assert skipped == 2


class FakeSession:
    """Pretends to be the WSDOT service: two pages, then done."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append(params)
        page = self.pages[len(self.calls) - 1]

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return page

        return Response()


def test_fetch_pages_until_the_service_says_stop():
    one = feature("005", [[[0, 0, 0], [1, 1, 1]]])
    session = FakeSession(
        [
            {"features": [one, one], "exceededTransferLimit": True},
            {"features": [one]},
        ]
    )
    result = fetch_wsdot(session)
    assert len(result["features"]) == 3
    assert [c["resultOffset"] for c in session.calls] == [0, 2]
    assert session.calls[0]["returnM"] == "true"  # without this, there are no measures
    assert session.calls[0]["outSR"] == 4326


def test_fetch_reports_a_service_error():
    session = FakeSession([{"error": {"code": 400, "message": "bad query"}}])
    with pytest.raises(RuntimeError, match="WSDOT service error"):
        fetch_wsdot(session)
