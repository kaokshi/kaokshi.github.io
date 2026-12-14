"""Only local synthetic JPEGs; not a live visual reviewer or licensing gate."""
from io import BytesIO
import unittest
from unittest.mock import patch

import imagehash
from PIL import Image, ImageDraw

from src.editorial_legends_crops import crop_pairs, fingerprint
from tests.test_editorial_cinema_sources import jpg


def scene(seed, shift=0):
    image = Image.open(BytesIO(jpg(seed, 1200, 800))).convert("RGB")
    pen = ImageDraw.Draw(image)
    for x in range(0, 1200, 120):
        pen.line((x, 0, x, 800), fill="#30425f", width=4)
    pen.rectangle((350, 375, 850, 700), fill="#376281", outline="white", width=7)
    pen.rectangle((450 + shift, 240, 640 + shift, 415), fill="#C67D44", outline="white", width=5)
    return image


def jpeg(frame, quality=85):
    data = BytesIO()
    frame.save(data, "JPEG", quality=quality)
    with Image.open(BytesIO(data.getvalue())) as source:
        return source.convert("RGB")


def reframe(frame, box):
    crop = frame.crop(box)
    return jpeg(crop.resize((1040, round(1040 * crop.height / crop.width)), Image.Resampling.LANCZOS), 75)


class CropCheck(unittest.TestCase):
    def test_centered_shifted_and_reversed_after_resampling_and_jpeg(self):
        a, b, c = (scene(seed) for seed in (1085, 1158, 1768))
        images = [jpeg(a), reframe(b, (190, 125, 1150, 765)), jpeg(c), jpeg(scene(42)), jpeg(b),
                  reframe(a, (180, 120, 1020, 680)), reframe(c, (200, 90, 1040, 710))]
        expected = ((1, 4), (0, 5), (2, 6))
        for i, j in expected:
            self.assertGreater(imagehash.phash(images[i]) - imagehash.phash(images[j]), 6)
        originals = [im.tobytes() for im in images]
        with patch("PIL.Image.open", side_effect=AssertionError("no second decode")):
            hints = [fingerprint(im) for im in images]
            self.assertEqual([im.tobytes() for im in images], originals)
            for im in images:
                im.close()
            self.assertEqual(crop_pairs(hints), expected)

    def test_different_action_same_background_and_prop_is_not_a_crop(self):
        base = scene(2781)
        added = base.copy()
        ImageDraw.Draw(added).rectangle((500, 400, 558, 450), fill="#C67D44")
        images = [jpeg(base), jpeg(scene(2781, 13)), jpeg(scene(2781, 42)),
                  reframe(scene(2781, 128), (90, 60, 1110, 740)),
                  reframe(added, (180, 120, 1020, 680)), jpeg(scene(19)), jpeg(scene(21))]
        self.assertEqual(crop_pairs(tuple(map(fingerprint, images))), ())

    def test_flat_fields_and_incomplete_sets_are_not_positive_evidence(self):
        flat = fingerprint(Image.new("RGB", (1000, 720), "#685955"))
        self.assertEqual(crop_pairs([flat] * 7), ())
        for frames in ([flat] * 6, [flat] * 8, [flat] * 6 + [None]):
            with self.subTest(n=len(frames)), self.assertRaises(ValueError):
                crop_pairs(frames)
        for invalid in (Image.new("L", (1024, 600)), Image.new("RGB", (50, 40)), None):
            with self.assertRaises(ValueError):
                fingerprint(invalid)
