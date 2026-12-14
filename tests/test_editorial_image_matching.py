"""Rules and privacy checks for the isolated visual experiment."""
from contextlib import nullcontext
import math
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

from src import editorial_images as images, editorial_visual_matching as visual
from src.editorial_http import Blocked

from src.editorial_image_benchmark import MANIFEST, read_manifest
from src.editorial_visual_matching import Scene, baseline_order, verified_order, verify_caption


class MatchingTests(unittest.TestCase):
    def test_bad_model_output_is_not_a_pass_or_a_reason_to_replace_the_image(self):
        processor, model, result, torch = Mock(return_value={}), Mock(), MagicMock(), Mock()
        model.return_value = result
        torch.inference_mode.return_value = nullcontext()
        torch.nn.functional.normalize.side_effect = lambda value, dim: value
        scores, vector = [.41678, .3, -.1], [.8, .6]
        prompts = ["scene", "topic", "unrelated"]

        def outputs(values, embedding):
            logits = result.logits_per_image
            logits.__truediv__.return_value = logits
            logits[0].__truediv__.return_value = logits[0]
            logits[0].tolist.return_value = values
            result.image_embeds[0].tolist.return_value = embedding

        with (patch.dict(sys.modules, torch=torch),
              patch.object(images, "clip_model", return_value=("model", processor, model)),
              patch.object(visual, "load_model", return_value=(processor, model))):
            outputs(scores, vector)
            self.assertEqual(images.similarity(None, prompts), ("model", [.4168, .3, -.1], vector))
            self.assertEqual(visual.compare_pixels("siglip", None, prompts), (scores, vector))
            for bad in ([math.nan, .3, -.1], [.4, .3, math.nan], [.4, math.inf, -.1],
                        [.4, .3], [*scores, 0], ["0.4", .3, -.1], [True, .3, -.1], None):
                outputs(bad, vector)
                with self.subTest(scores=bad):
                    self.assertRaisesRegex(Blocked, "visual_matcher_invalid_result", images.similarity, None, prompts)
                    for kind in ("clip", "siglip"):
                        self.assertRaisesRegex(Blocked, "visual_matcher_invalid_result",
                                               visual.compare_pixels, kind, None, prompts)
            for bad in ([], [0., 0.], [math.nan], [-math.inf], [False], [[.8, .6]], None):
                outputs(scores, bad)
                with self.subTest(vector=bad):
                    self.assertRaisesRegex(Blocked, "visual_matcher_invalid_result", images.similarity, None, prompts)
                    self.assertRaisesRegex(Blocked, "visual_matcher_invalid_result",
                                           visual.compare_pixels, "siglip", None, prompts)

    def test_fixture_covers_three_channels_and_film_frames_are_not_republished(self):
        d = read_manifest(MANIFEST)
        self.assertEqual(len(d["images"]), 30)
        self.assertTrue(all(not row["reusable"] for row in d["images"] if row.get("path")))

    def test_caption_requires_scene_details_and_fails_closed(self):
        spec = Scene("Night railway with tracks", {"subject": ["train"], "time": ["night"]}, ("bus",))
        self.assertEqual(verify_caption(spec, "A train at night")["verdict"], "supported")
        self.assertEqual(verify_caption(spec, "A train in daylight")["verdict"], "uncertain")
        self.assertEqual(verify_caption(spec, "A bus beside a train at night")["verdict"], "contradiction")
        self.assertEqual(verify_caption(spec, "No train appears at night")["verdict"], "uncertain")
        self.assertEqual(verify_caption(spec, "A train at night, without a bus")["verdict"], "supported")

    def test_experiment_ranks_all_candidates_before_selecting(self):
        spec = Scene("Night railway with tracks", {"subject": ["train"], "time": ["night"]}, ("bus",))
        rows = [{"id": "wrong", "scores": [.25, .23, .18, .12]},
                {"id": "right", "scores": [.32, .20, .12, .04]}]
        self.assertEqual(baseline_order(rows)[0]["id"], "wrong")
        order, judged = verified_order(spec, rows, {"wrong": "A bus at night", "right": "A train at night"})
        self.assertEqual([row["id"] for row in order], ["right"])
        self.assertEqual(judged[1]["caption_check"]["verdict"], "contradiction")
