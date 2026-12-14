"""Synthetic Commons candidate overlap. No remote images, models or paid calls."""
import unittest
from unittest.mock import patch

from src import editorial_routerai_two_articles as pipeline
from src.editorial_http import Blocked, ProviderError
from src.editorial_length import length_policy


def scene(slot):
    return {"kind": "photo", "query": f"query{slot}", "subject": f"subject{slot}"}


def source(name, **overrides):
    return {"asset_url": f"https://upload.wikimedia.org/fixture/{name}.jpg",
            "domains": ("upload.wikimedia.org",), "rights_status": "license_metadata_verified",
            "credit": "fixture", **overrides}


class SciencePhotoReuseTest(unittest.TestCase):
    def test_seven_scenes_share_bytes_but_keep_independent_scores_and_order(self):
        scenes = [scene(i) for i in range(7)]

        def search(query, **kwargs):
            return [source("shared"), source(query)]

        def compare(model, image, texts):
            if image == b"shared":
                return ([0.1 if texts[0] == "subject3" else 0.7, 0.2], None)
            return ([0.9, 0.2], None)

        def fetch(url, domains, timeout):
            return url.rsplit("/", 1)[1].split(".")[0].encode()

        with (length_policy("v3"), patch.object(pipeline, "commons_photos", side_effect=search),
              patch.object(pipeline, "request", side_effect=fetch) as downloads,
              patch.object(pipeline, "decode_candidate", side_effect=lambda data: (data, None)),
              patch.object(pipeline, "compare_pixels", side_effect=compare) as scores):
            isolated = [pipeline.available_photo_pool(item, {}, True) for item in scenes]
            self.assertEqual(downloads.call_count, 14)
            downloads.reset_mock()
            scores.reset_mock()
            cache = {}
            pipeline.require_findable_photos(scenes, cache, private_review=True)
            ranked = [pipeline.available_photo_pool(item, cache, True) for item in scenes]
            self.assertEqual(ranked, isolated)
            self.assertEqual([len(pool) for pool in ranked], [2, 2, 2, 1, 2, 2, 2])
            picks = [pipeline.science_asset(item, [], 0, cache, private_review=True)[0] for item in scenes]
            self.assertEqual(picks, [item["query"].encode() for item in scenes])
            self.assertEqual(scores.call_count, 14)
            self.assertEqual(downloads.call_count, 8)

    def test_metadata_rights_and_article_boundaries_do_not_share_bytes(self):
        rows = [source("same"), source("same", credit="revised"),
                source("same", credit="revised", rights_status="rights_review_pending"), source("same")]
        replies = [b"first", b"changed", b"private", b"next article"]
        cache = {}
        with (patch.object(pipeline, "commons_photos", side_effect=lambda q, **kw: [rows[int(q[-1])]]),
              patch.object(pipeline, "request", side_effect=replies) as downloads,
              patch.object(pipeline, "decode_candidate", return_value=("pixels", None)),
              patch.object(pipeline, "compare_pixels", return_value=([0.9, 0.2], None))):
            for slot, data in enumerate(replies):
                pool = pipeline.available_photo_pool(scene(slot), cache if slot < 3 else {}, True)
                self.assertEqual(pool[0][0], data)
                self.assertEqual(pool[0][1]["rights_status"], rows[slot]["rights_status"])
            self.assertEqual(pipeline.available_photo_pool(scene(2), cache, False), [])
            self.assertEqual(downloads.call_count, 4)

    def test_outages_and_invalid_images_are_not_reused(self):
        def decode(raw):
            if raw == b"broken":
                raise ValueError("image_format")
            return raw, None

        cache = {}
        with (patch.object(pipeline, "commons_photos", return_value=[source("same")]),
              patch.object(pipeline, "request", side_effect=[ProviderError("connection_failed"),
                                                           b"broken", b"healthy"]) as downloads,
              patch.object(pipeline, "decode_candidate", side_effect=decode),
              patch.object(pipeline, "compare_pixels", return_value=([0.9, 0.2], None)) as scores):
            with self.assertRaisesRegex(Blocked, "photo_search_unavailable"):
                pipeline.available_photo_pool(scene(0), cache, False)
            self.assertEqual(pipeline.available_photo_pool(scene(1), cache, False), [])
            self.assertEqual(pipeline.available_photo_pool(scene(2), cache, False)[0][0], b"healthy")
            self.assertEqual(downloads.call_count, 3)
            scores.assert_called_once()

    def test_aborted_pool_or_unrelated_candidate_never_seeds_reuse(self):
        def search(query, **kwargs):
            return [source("shared"), source("busy")] if query == "query0" else [source("shared")]

        cache = {}
        with (patch.object(pipeline, "commons_photos", side_effect=search),
              patch.object(pipeline, "request", side_effect=[b"first", ProviderError("http_429", stop=True),
                                                           b"unrelated", b"new"]) as downloads,
              patch.object(pipeline, "decode_candidate", return_value=("pixels", None)),
              patch.object(pipeline, "compare_pixels", side_effect=[([0.9, 0.2], None),
                                                                  ([0.1, 0.2], None), ([0.9, 0.2], None)])):
            with self.assertRaisesRegex(Blocked, "photo_search_unavailable"):
                pipeline.available_photo_pool(scene(0), cache, True)
            self.assertEqual(pipeline.available_photo_pool(scene(1), cache, True), [])
            self.assertEqual(pipeline.available_photo_pool(scene(2), cache, True)[0][0], b"new")
            self.assertEqual(downloads.call_count, 4)
