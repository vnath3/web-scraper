"""Tests for radius handling. Uses made-up places on purpose."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
from leadgen import places_client
from leadgen.places_client import Area, bounding_box, locate_area, within_radius

CENTRE = Area("Old Town", 20.0, 75.0)


def at(lat, lng):
    return {"latitude": lat, "longitude": lng}


class GeometryTests(unittest.TestCase):
    def test_within_radius(self):
        self.assertTrue(within_radius(at(20.0179, 75.0), CENTRE, 2000))  # ~1990 m
        self.assertFalse(within_radius(at(20.0181, 75.0), CENTRE, 2000))  # ~2013 m
        self.assertFalse(within_radius(at(20.017, 75.018), CENTRE, 2000))  # box corner
        self.assertTrue(within_radius(None, CENTRE, 2000))

    def test_box_encloses_circle(self):
        box = bounding_box(CENTRE, 2000)["rectangle"]
        self.assertAlmostEqual(box["high"]["latitude"], 20.01799, places=4)
        self.assertAlmostEqual(box["high"]["longitude"], 75.01914, places=4)
        self.assertAlmostEqual(box["low"]["latitude"], 19.98201, places=4)


class LocateTests(unittest.TestCase):
    def locate(self, places):
        with patch.object(places_client, "_get_api_key", return_value="k"), patch.object(
            places_client, "_request_with_retry", return_value={"places": places}
        ):
            return locate_area("Old Town")

    def test_prefers_locality_then_road(self):
        shop = {"displayName": {"text": "Shop"}, "location": at(1, 1), "types": ["store"]}
        road = {"displayName": {"text": "Road"}, "location": at(2, 2), "types": ["route"]}
        town = {"displayName": {"text": "Town"}, "location": at(3, 3), "types": ["political"]}
        self.assertEqual(self.locate([shop, road, town]).name, "Town")
        self.assertEqual(self.locate([shop, road]).name, "Road")
        self.assertIsNone(self.locate([]))


class PagingTests(unittest.TestCase):
    def test_follows_next_page_token(self):
        def fake(method, url, headers, body, counter, endpoint):
            # Like Google: the token is only returned when the field mask asks for it.
            page = int(body.get("pageToken", 0))
            data = {"places": [{"id": f"p{page}"}]}
            if "nextPageToken" in headers["X-Goog-FieldMask"].split(","):
                data["nextPageToken"] = str(page + 1)
            self.assertEqual(body["locationRestriction"], {"box": 1})
            return data

        with patch.object(places_client, "_get_api_key", return_value="k"), patch.object(
            places_client, "_request_with_retry", side_effect=fake
        ), patch.object(places_client.time, "sleep"):
            results = places_client.text_search("bakery", {"box": 1})
        self.assertEqual([r["place_id"] for r in results], ["p0", "p1", "p2"])


class RunTests(unittest.TestCase):
    def test_only_in_range_places_cost_a_details_call(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "c.yaml"
            config.write_text(
                "category: bakery\nlocation: Townville\nsub_areas: [Old Town, Nowhere]\nradius_meters: 2000\n"
            )
            results = [
                {"place_id": "near", "location": at(20.001, 75.0)},
                {"place_id": "far", "location": at(20.5, 75.0)},
            ]
            details = {"place_id": "near", "name": "N", "business_status": "CLOSED_PERMANENTLY"}
            with patch.object(main, "locate_area", side_effect=[CENTRE, None]), patch.object(
                main, "text_search", return_value=results
            ) as search, patch.object(
                main, "get_place_details", return_value=details
            ) as get_details, patch.object(
                main, "get_subarea_last_scraped", return_value=None
            ), patch.object(main, "mark_subarea_scraped") as mark, patch.object(
                main, "get_calls_this_month", return_value=0
            ):
                lines = list(main.run_stream(str(config)))

        self.assertEqual([c.args[0] for c in get_details.call_args_list], ["near"])
        self.assertIn("rectangle", search.call_args.kwargs["location_restriction"])
        self.assertEqual([c.args[1] for c in mark.call_args_list], ["Old Town"])
        self.assertIn("Sub-areas not found on Google: Nowhere", lines)


if __name__ == "__main__":
    unittest.main()
