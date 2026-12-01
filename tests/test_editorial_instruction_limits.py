"""Synthetic boundary tests for free-form fields, not content generation."""
import unittest
from src.editorial_plan_contract import ASSIGNMENT_MAX, STYLE_MAX, SUBJECT_MAX, BRIEF_MAX, FIX_MAX
from src.editorial_routerai_two_articles import field, plan_images, UnsafeToTest
from src.editorial_length import length_policy


class InstructionLimits(unittest.TestCase):
    def test_bounded_headroom_for_every_freeform_field(self):
        for name, limit, old in (("assignment", ASSIGNMENT_MAX, 3000), ("style", STYLE_MAX, 950),
                                  ("subject", SUBJECT_MAX, 240), ("brief", BRIEF_MAX, 900),
                                  ("fix", FIX_MAX, 1200)):
            self.assertGreater(limit, old)
            self.assertEqual(field({name: "x"*limit}, name, limit), "x"*limit)
            for invalid in ("x"*(limit+1), "   ", [], None):
                with self.assertRaisesRegex(UnsafeToTest, "editorial_field_invalid_"+name):
                    field({name: invalid}, name, limit)

    def test_long_visual_fields_do_not_bypass_anchor_or_count_checks(self):
        sections = [{"paragraphs": [f"Synthetic evidence phrase {i}"]} for i in range(6)]
        rows = [{"subject": "s"*500, "brief": "b"*2000+str(i),
                 "anchor": sections[max(0,i-1)]["paragraphs"][0]} for i in range(7)]
        audit = {"style": "s"*2500, "images": rows}
        with length_policy("v3"):
            style, scenes = plan_images(audit, sections)
            self.assertEqual(len(style), 2500)
            self.assertEqual(len(scenes), 7)
            with self.assertRaisesRegex(UnsafeToTest, "image_plan_count"):
                plan_images({**audit, "images": rows[:-1]}, sections)
            broken = [dict(x) for x in rows]
            broken[1]["anchor"] = "Unrelated completely absent words"
            with self.assertRaisesRegex(UnsafeToTest, "image_plan_anchor_outside_section"):
                plan_images({**audit, "images": broken}, sections)
