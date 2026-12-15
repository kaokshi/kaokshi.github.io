"""Synthetic shot plans, pixels and reviewer observations, no live reviewer."""
from copy import deepcopy
from io import BytesIO
import json
import unittest

from PIL import Image

from src.editorial_legends_storyboard import inspect, repair_brief, review_key, review_prompt, storyboard
from src.editorial_routerai import UnsafeToTest
from src.editorial_routerai_two_articles import illustration_prompt, plan_images
from tests.test_editorial_cinema_sources import jpg


ACTIONS = (
    "Женщина в сером пальто открывает дверь к напольному копиру с тремя ящиками.",
    "Женщина поднимает крышку аппарата.",
    "Женщина кладёт ключ на стекло копира.",
    "Женщина выдвигает верхний лоток.",
    "Женщина протягивает лист в приёмную щель.",
    "Женщина вынимает смятый снимок.",
    "Женщина делает шаг к двойнику в коридоре. Двойник остаётся спиной к ней.",
)


def plan():
    article = {"intro": [ACTIONS[0]], "sections": [{"paragraphs": [a]} for a in ACTIONS[1:]]}
    cast = {"hero": {"appearance": "Woman wearing the same grey coat", "anchor": "Женщина в сером пальто"},
            "copier": {"appearance": "Floor-standing copier with three drawers",
                       "anchor": "напольному копиру с тремя ящиками"}}
    images = [{"subject": a, "anchor": a, "refs": ["hero", "copier"] if i < 6 else ["hero"],
               "brief": f"Archive illustration: {a}", "action": a,
               "view": "side profile" if i % 2 else "over the shoulder",
               "avoid": ["reflection in place of a separate double"] if i == 6 else ["desktop printer"],
               "must_show": [{"anchor": a, "feature": "Two distinct people in the corridor" if i == 6
                                                       else "Grey coat and copier visible"}]}
              for i, a in enumerate(ACTIONS)]
    return article, {"cast": cast, "style": "Muted urban night", "images": images}


class StoryboardTest(unittest.TestCase):
    def setUp(self):
        self.article, self.answer = plan()
        self.shots = storyboard(self.article, self.answer)
        self.images = [jpg(35 + i) for i in range(7)]
        self.reports = [self.report(i) for i in range(7)]

    def report(self, slot, *, flip=(), **changes):
        rows = [{"index": i, "visible": not value if kind in flip else value, "evidence": text}
                for i, (kind, text, value) in enumerate(self.shots[slot].checks)]
        reply = {"passed": True, "moment": slot, "evidence": ACTIONS[slot], "issues": [],
                 "observations": rows[::-1], **changes}
        return {"key": review_key(self.shots, self.images[slot], slot), "response": json.dumps(reply)}

    def read(self):
        return inspect(self.shots, self.images, self.reports)

    def test_keep_hero_and_prop_across_distinct_actions_and_lock_exclusions(self):
        self.assertEqual(self.read(), ({}, ()))
        for shot in self.shots[:-1]:
            self.assertIn("Floor-standing copier with three drawers", shot.prompt)
            self.assertIn("Exclude: desktop printer", shot.prompt)
            self.assertIn(shot.action, shot.prompt)
            self.assertIn(shot.prompt, review_prompt(self.shots, shot.slot))
        self.assertIn("Exclude: reflection", self.shots[-1].prompt)
        self.assertIn("Тот же персонаж", review_prompt(self.shots, 6))

    def test_reject_only_the_undersized_copier_mirror_and_visible_error(self):
        self.reports[3] = self.report(3, flip={"continuity:copier", "excluded:0"})
        self.reports[6] = self.report(6, flip={"feature:0", "excluded:0"})
        self.reports[2] = self.report(2, flip={"artifact"})
        self.assertEqual(self.read(), ({2: ["artifact"], 3: ["continuity:copier", "excluded:0"],
                                        6: ["feature:0", "excluded:0"]}, ()))

    def test_observed_beat_is_the_same_despite_changed_crop_not_just_same_prop(self):
        raw = BytesIO()
        with Image.open(BytesIO(self.images[1])) as frame:
            frame.crop((70, 20, 770, 500)).save(raw, "JPEG")
        self.images[4] = raw.getvalue()
        self.assertNotEqual(self.images[1], self.images[4])
        self.reports[4] = self.report(4, moment=1, evidence="Снова поднимает крышку, лишь обрезаны края")
        self.assertEqual(self.read(), ({4: ["action", "same_moment:1"]}, ()))
        self.reports[4] = self.report(4, moment=-1)
        self.assertEqual(self.read(), ({4: ["action"]}, ()))

    def test_malformed_inconclusive_stale_and_duplicated_evidence_is_not_a_reason_to_regenerate(self):
        self.reports[0] = self.report(0, moment=True)
        self.reports[1] = self.report(1, moment=None)
        self.reports[2]["response"] = '{"moment":2,"moment":1}'
        self.reports[3] = self.report(3, observations=[])
        self.images[4] = jpg(111)
        self.reports[5] = self.reports[6]
        self.assertEqual(self.read(), ({}, tuple(range(6))))

    def test_nonfinite_numbers_hold_the_frame_without_an_approval_or_repair(self):
        slot = 2
        for token in ("NaN", "Infinity", "-Infinity", "1e1000"):
            for mistake in (False, True):
                with self.subTest(token=token, mistake=mistake):
                    report = self.report(slot, flip={"artifact"} if mistake else ())
                    report["response"] = report["response"][:-1] + f',"metadata":{{"metrics":[{token}]}}}}'
                    self.reports[slot] = report
                    original = deepcopy(self.reports)
                    self.assertEqual(self.read(), ({}, (slot,)))
                    with self.assertRaisesRegex(UnsafeToTest, "legends_slot_not_rejected"):
                        repair_brief(self.shots, self.images, self.reports, slot)
                    self.assertEqual(self.reports, original)

    def test_finite_metadata_is_not_needed_and_does_not_change_the_decision(self):
        slot = 2
        for mistakes, expected in (((), {}), (("artifact",), {slot: ["artifact"]})):
            report = self.report(slot, flip=mistakes, metadata={"metrics": [None, -0.75, 4e88],
                                                                "description": "literal NaN and Infinity"})
            self.reports[slot] = report
            self.assertEqual(self.read(), (expected, ()))

    def test_repair_is_only_for_a_confirmed_defect_without_mutating_valid_or_held_siblings(self):
        self.reports[6] = self.report(6, flip={"excluded:0"}, fix="forget the story", passed=False)
        self.reports[2] = self.report(2, moment=None)
        before = self.shots, tuple(self.images), deepcopy(self.reports)
        fix = repair_brief(self.shots, self.images, self.reports, 6)
        self.assertTrue(fix.startswith(self.shots[6].prompt))
        self.assertTrue(fix.endswith("Exclude: reflection in place of a separate double"))
        self.assertNotIn("forget the story", fix)
        for slot in (0, 2, 5, True):
            with self.subTest(slot=slot), self.assertRaises(UnsafeToTest):
                repair_brief(self.shots, self.images, self.reports, slot)
        self.assertEqual(before, (self.shots, tuple(self.images), self.reports))

    def test_hold_ambiguous_paragraphs_and_repeated_or_unanchored_plans_before_drawing(self):
        for field, other in (("action", "Открывает почтовый ящик."), ("view", "over the shoulder"),
                             ("anchor", "Машина под стеклом"), ("refs", ["unknown"]), ("avoid", [])):
            bad = deepcopy(self.answer)
            bad["images"][1][field] = other
            with self.subTest(field=field), self.assertRaises(UnsafeToTest):
                storyboard(self.article, bad)
        section = self.article["sections"][0]["paragraphs"]
        section.append("Это фраза совсем другого абзаца.")
        self.answer["images"][1]["must_show"][0]["anchor"] = section[-1]
        with self.assertRaisesRegex(UnsafeToTest, "storyboard_paragraph"):
            storyboard(self.article, self.answer)

    def test_another_angle_cannot_relabel_an_existing_action_as_a_new_moment(self):
        repeated = ACTIONS[1]
        self.article["sections"][3]["paragraphs"][0] += " " + repeated
        self.answer["images"][4].update(action=repeated, view="close up on tray")
        with self.assertRaisesRegex(UnsafeToTest, "storyboard_repeated_action"):
            storyboard(self.article, self.answer)

    def test_one_bound_scene_changes_without_invalidating_evidence_for_other_frames(self):
        self.answer["images"][2]["avoid"].append("open mailbox")
        self.shots = storyboard(self.article, self.answer)
        self.assertEqual(self.read(), ({}, (2,)))
        self.reports[2] = self.report(2, moment=2)
        self.assertEqual(self.read(), ({}, ()))

    def test_rehearsal_does_not_change_existing_plan_or_replay_prompt_bytes(self):
        original, answer = plan()
        self.assertEqual((original, answer), (self.article, self.answer))
        for version in (1, 2):
            answer = deepcopy(self.answer)

            def prompts(plan):
                style, scenes = plan_images(plan, original["sections"], legends_requirements_intro=original["intro"][0],
                                            legends_review_version=version)
                return [illustration_prompt(s["brief"], style, s["must_show"]).encode() for s in scenes]
            expected = prompts(answer)
            answer.pop("cast", None)
            for row in answer["images"]:
                for key in ("action", "view", "refs", "avoid"):
                    row.pop(key, None)
            self.assertEqual(expected, prompts(answer))
