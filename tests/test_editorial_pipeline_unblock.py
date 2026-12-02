"""Synthetic fixtures only: press-gallery parsing, anchor and science visual rules."""
import unittest

from src.editorial_cinema_press import film_title, parse_gallery
from src.editorial_length import length_policy
from src.editorial_routerai_two_articles import anchor_in_section


def slide(i, caption, name, alt="", region="0%2C0%2C3000%2C2000"):
    return (f'<li class="content-container" data-id="id{i}" data-index="{i}" aria-label="Slide: {caption} | {i} of 9">'
            f'<div><img class="gallery-image" src="https://lumiere-a.akamaihd.net/v1/images/{name}.jpeg?region={region}" '
            f'alt="{alt}"/></div></li>')


class PressGalleryTest(unittest.TestCase):
    def page(self, extra=""):
        rows = [slide(i, f"Actor {i} in SYNTHETIC FILM. © 2031 Fixture Studios", f"still_{i}") for i in range(8)]
        rows.append(slide(9, "Synthetic Film logo", "logo_tt"))
        rows.append(slide(10, "Character poster", "poster_a", region="0%2C0%2C2000%2C3000"))
        return "<h1>Synthetic Film Logos and Key Art</h1>" + "".join(rows) + extra

    def test_stills_are_kept_and_logos_posters_dropped(self):
        result = parse_gallery(self.page())
        self.assertEqual((result["original_title"], result["year"], len(result["stills"])), ("Synthetic Film", 2031, 8))
        self.assertTrue(all("still_" in row["asset_url"] for row in result["stills"]))

    def test_press_renamed_trailer_frames_and_title_cards_do_not_count(self):
        real = self.page()
        extras = (slide(11, "Generic label", "tl_00247")
                  + slide(12, "Synthetic Film", "synthetic_trl_frame")
                  + slide(13, "Title card", "synthetic_00001")
                  + slide(14, "Generic label", "still_14", alt="Behind the scenes"))
        self.assertEqual(parse_gallery(real + extras)["stills"], parse_gallery(real)["stills"])

    def test_too_few_stills_is_not_a_film(self):
        html = "<h1>Tiny Images</h1>" + "".join(slide(i, "x", f"s{i}") for i in range(3))
        self.assertIsNone(parse_gallery(html))
        self.assertEqual(film_title("<h1>Some Film - Poster, Stills &amp; Images</h1>"), "Some Film")


class PlanRulesTest(unittest.TestCase):
    TEXT = "Ночью во дворе загорелся старый фонарь у котельной, и тени поползли по мокрому асфальту."

    def test_anchor_paraphrase_is_accepted_only_for_new_orders(self):
        anchor = "загорелся старый фонарь у котельной"
        with length_policy("v2"):
            self.assertTrue(anchor_in_section("Загорелся  старый фонарь у котельной", self.TEXT))
            self.assertTrue(anchor_in_section("старый фонарь загорелся у котельной ночью", self.TEXT))
            self.assertFalse(anchor_in_section("пожарная машина приехала к школе", self.TEXT))
        with length_policy("v1"):
            self.assertTrue(anchor_in_section(anchor, self.TEXT))
            self.assertFalse(anchor_in_section("Загорелся  старый фонарь у котельной", self.TEXT))


if __name__ == "__main__":
    unittest.main()


class CinemaFormatTest(unittest.TestCase):
    def test_unknown_format_becomes_a_spoiler_free_review(self):
        from src.editorial_routerai_two_articles import resolve_cinema_plan
        row = {"title": "Синтетический фильм", "original_title": "Synthetic Film", "year": 2031, "qid": "Q1"}
        plan = {"film_title": row["title"], "original_title": row["original_title"], "year": 2031, "qid": "Q1",
                "format": "article", "spoilers": True}
        self.assertEqual(resolve_cinema_plan(plan, [row])["format"], "review")
        self.assertFalse(resolve_cinema_plan(plan, [row])["spoilers"])
        self.assertEqual(resolve_cinema_plan({**plan, "format": "critique"}, [row])["format"], "critique")


class ScienceDiagramFallbackTest(unittest.TestCase):
    def test_unknown_template_becomes_photo_for_new_orders(self):
        from src.editorial_routerai_two_articles import plan_images, UnsafeToTest
        sections = [{"heading": f"Раздел {i}", "paragraphs": [f"Текст раздела номер {i} про синтетический предмет."]}
                    for i in range(1, 7)]
        rows = [{"subject": f"Кадр {i}", "brief": f"Описание кадра {i}", "kind": "photo", "query": f"synthetic {i}",
                 "anchor": f"Текст раздела номер {i}" if i else "обложка"} for i in range(7)]
        rows[3] = {**rows[3], "kind": "diagram", "template": "no-such-template"}
        answer = {"style": "Синтетический стиль документальной фотографии", "images": rows}
        with length_policy("v2"):
            _, scenes = plan_images(answer, sections, science=True, licensed_photos=True)
            self.assertEqual(scenes[3]["kind"], "photo")
        with length_policy("v1"):
            with self.assertRaises(UnsafeToTest):
                plan_images(answer, sections, science=True, licensed_photos=True)


class StorageRaceTest(unittest.TestCase):
    def test_parallel_commit_race_is_retried_not_reported_as_conflict(self):
        from src.editorial_zen_cloud import Conflict, GitHubStore
        from src.editorial_zen_core import CoreBlocked
        store = GitHubStore.__new__(GitHubStore)
        state = {"writes": 0, "data": None}

        def write(name, data, previous):
            state["writes"] += 1
            if state["writes"] < 3:
                raise Conflict("cloud_compare_and_swap_conflict")
            state["data"] = data
        store.write = write
        store.read = lambda name: (state["data"], None)
        store.immutable("x", b"payload", sleep=lambda _: None)
        self.assertEqual(state["data"], b"payload")
        state.update(writes=0, data=b"other")
        with self.assertRaisesRegex(CoreBlocked, "cloud_immutable_artifact_conflict"):
            store.immutable("x", b"payload", sleep=lambda _: None)


class LaneWaiverTest(unittest.TestCase):
    def test_lane_waiver_counts_only_its_own_unsettled_charge(self):
        from tests.test_editorial_zen_executor import Store
        from src.editorial_zen_cloud import CloudCore
        from src.editorial_zen_finance_recovery import recover_owner_waived
        cloud = CloudCore(Store())
        cloud.access(lambda c: c.submit({"id": "w", "plan": {"items": [{"channel": "legends", "count": 1},
                                                                     {"channel": "science", "count": 1}],
                                                           "day": None, "instructions": ""}}), change=True)
        cloud.access(lambda c: c.reserve_call("w/legends/1/plan", "w/legends/1", "plan", "new_article", 2), change=True)
        cloud.access(lambda c: c.reserve_call("w/science/1/plan", "w/science/1", "plan", "new_article", 3), change=True)
        events = []

        def account(action, *args, lane=None):
            if action == "status":
                import time
                return {"schema": "zen-core/account-status-v1", "observedAt": int(time.time() * 1000),
                        "executionEnabled": True, "production": None, "chat": None,
                        "productionLanes": {"legends": {"id": "w", "operation": "w/legends/1/plan", "startedAt": 1}}}
            events.append((action, args, lane))
        result = recover_owner_waived(cloud, account, confirm=True, expected_reserve="2", lane="legends",
                                      allow_execution=True)
        self.assertEqual(result["status"], "owner_waived")
        self.assertEqual(events, [("close", ("w", "w/legends/1/plan", "bounded_uncertain"), "legends")])
        self.assertFalse(cloud.access(lambda c: c.unsettled_in("legends")))
        self.assertTrue(cloud.access(lambda c: c.unsettled_in("science")))
