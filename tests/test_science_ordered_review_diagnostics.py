"""Regression tests for the ordered science QA gate and private repair hints."""
import json
import unittest
from unittest.mock import Mock, patch

from src import editorial_routerai_two_articles as two
from src.editorial_zen_core import CoreBlocked


class OrderedScienceDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.rows = [{"file": f"image-{i:02d}.jpg", "section": max(1, i),
                      "sha256": str(i), "kind": "diagram", "scene": "scene",
                      "rights_status": "original_programmatic_graphic"} for i in range(3)]
        self.article = {"intro": ["intro"], "sections": [
            {"heading": str(i), "paragraphs": ["text"]} for i in (1, 2)]}
        self.matches = [{"slot": i, "match": True, "evidence": "consistent scene"} for i in range(3)]

    def check_review(self, raw):
        spend = Mock()
        spend.chat.return_value = raw
        with patch.object(two, "contact_sheet", return_value="placeholder"):
            return two.science_ordered_visual_review(spend, self.article, "Title", self.rows,
                                                    ["p0", "p1", "p2"], 0)

    def test_conflicting_decision_is_never_an_approval(self):
        raw = '{"passed": false,"passed": true,"best_cover_slot":0,"issues":[],"matches":' + json.dumps(self.matches) + '}'
        with self.assertRaisesRegex(CoreBlocked, "image_decision_ambiguous"):
            self.check_review(raw)

    def test_conflicting_match_is_not_an_approval(self):
        raw = json.dumps({"passed": True, "best_cover_slot": 0, "issues": [], "matches": self.matches})
        with self.assertRaisesRegex(CoreBlocked, "image_decision_ambiguous"):
            self.check_review(raw.replace('"match": true', '"match": false, "match": true', 1))

    def test_only_confirmed_slots_are_hinted_and_review_stays_rejected(self):
        self.matches[1]["match"] = False
        raw = json.dumps({"passed": False, "best_cover_slot": 0,
                          "issues": ["wrong section"], "matches": list(reversed(self.matches))})
        review = self.check_review(raw)
        self.assertFalse(review["passed"])
        self.assertEqual(two.science_ordered_mismatch_slots(review, 3), [1])

    def test_ambiguous_or_incomplete_matches_do_not_supply_repair_targets(self):
        rows = [dict(v, match=False) for v in self.matches]
        for matches in (rows[:2], [rows[0], rows[0], rows[1]], [*rows[:2], dict(rows[2], slot=True)],
                        [*rows[:2], dict(rows[2], match=0)], [*rows[:2], dict(rows[2], evidence=" ")],
                        [*rows[:2], dict(rows[2], slot=9)], [*rows[:2], None]):
            with self.subTest(matches=matches):
                self.assertEqual(two.science_ordered_mismatch_slots({"matches": matches}, 3), [])
