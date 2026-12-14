"""Offline: reuse verified press HTML within one article, not across runs."""
import json
import unittest
from unittest.mock import Mock, patch

from src import editorial_cinema as cinema
from src import editorial_cinema_sources as discovery
from src import editorial_review as review
from src.editorial_http import provider_http_error
from src.editorial_memory import digest
from tests import test_editorial_cinema_sources as fixture

ONE = fixture.ONE


class CinemaPressPageReuseTest(unittest.TestCase):
    press = fixture.SearchlightPublicModalTests.source
    review = "https://www.rogerebert.com/reviews/test-fixture"

    def cycle(self, count, share, *, old_stills=()):
        helper = fixture.SearchlightPublicModalTests()
        names = [str(i) for i in range(count)]
        grid, popup = helper.body([] if old_stills else names)
        press = ("<h1>Test fixture Alpha</h1><p>" + "Synthetic studio synopsis with plot and backgrounds. " * 12
                 + "</p>" + grid + popup).encode()
        critique = ("<h1>Test fixture Alpha, a review</h1><p>" + "Independent editorial passage. " * 20 + "</p>").encode()
        staged = {helper.root + name + ".jpg": fixture.jpg(i) for i, name in enumerate(names)}
        calls = []

        def fetch(url, _domains, **_kw):
            calls.append(url)
            if url == self.press:
                return press
            if url == self.review:
                return critique
            return staged[url]

        read_private = Mock(side_effect=AssertionError("unexpected private image access"))
        session = Mock(instructions=ONE["qid"])
        session.shared_asset = cinema.CinemaAssets(read_private)
        session.cinema_unused_options.side_effect = lambda rows, **_kw: rows
        session.core.store.immutable.side_effect = AssertionError("unexpected private write")
        registry, pending = {}, {ONE["qid"]: {**ONE, "stills": list(old_stills)}}
        identity = {"film": {**ONE, "years": [2024], "cast": ["Person"], "directors": ["Director"]},
                    "documents": [{"url": "https://www.wikidata.org/wiki/" + ONE["qid"], "text": "Test credits"}]}
        plan = {"qid": ONE["qid"], "film_title": ONE["title"], "original_title": ONE["original_title"], "year": 2024,
                "format": "review", "spoilers": False, "sources": [self.press, self.review]}
        with (patch("src.editorial_cinema_press.review_source_urls", return_value=[self.press, self.review]),
              patch.object(cinema, "review_source_urls", return_value=[self.press, self.review]),
              patch.object(review, "request", side_effect=fetch),
              patch.object(discovery, "commons_stills", return_value=[]) as fallback):
            discovery.supplement(session, registry, pending, fetch=fetch)
            if count >= 7:
                result = cinema.evidence(plan, registry, resolver=lambda *_: identity, require_review_sources=2,
                                         fetch=cinema.review_source_reader(assets=session.shared_asset if share else None))
                self.assertEqual(len(cinema.registered_stills(ONE, registry)), count)
                self.assertEqual([row["url"] for row in result["records"][1:3]], [self.press, self.review])
                self.assertEqual(result["records"][1]["body_sha256"], digest(press))
                fallback.assert_not_called()
            else:
                result = None
                fallback.assert_called_once()
                self.assertFalse(registry)
        read_private.assert_not_called()
        session.core.store.immutable.assert_not_called()
        return calls, registry, result, press, session.shared_asset

    def test_verified_kit_reuses_exact_html_without_changing_records_or_stills(self):
        old, old_registry, old_proof, old_html, _ = self.cycle(7, False)
        new, new_registry, new_proof, new_html, shared = self.cycle(7, True)
        self.assertEqual(old.count(self.press), 2)
        self.assertEqual(new.count(self.press), 1)
        self.assertEqual([u for u in old if u != self.press], [u for u in new if u != self.press])
        self.assertEqual((new_registry, new_proof), (old_registry, old_proof))
        self.assertEqual(new_html, old_html)
        self.assertEqual(shared.review_page(self.press), new_html)
        self.assertIsNone(shared.review_page(self.press + "?variant=1"))
        self.assertIsNone(cinema.CinemaAssets(Mock()).review_page(self.press))

    def test_incomplete_kit_does_not_change_fallback_or_cache_text(self):
        calls, _, _, _, shared = self.cycle(6, True)
        self.assertEqual(calls.count(self.press), 1)
        self.assertIsNone(shared.review_page(self.press))

    def test_old_stills_do_not_make_a_missing_current_gallery_cacheable(self):
        _, old_registry, _, _, _ = self.cycle(7, False)
        old = old_registry[ONE["qid"]]["stills"]
        calls, new_registry, _, _, shared = self.cycle(7, True, old_stills=old)
        self.assertEqual(new_registry, old_registry)
        self.assertEqual(calls.count(self.press), 2)
        self.assertIsNone(shared.review_page(self.press))

    def test_pipeline_wires_one_session_to_evidence_without_persisting_markup(self):
        helper = fixture.SearchlightPublicModalTests()
        names = [str(i) for i in range(7)]
        grid, popup = helper.body(names)
        press = ("<h1>Test fixture Alpha</h1><p>" + "Synthetic studio synopsis with plot and backgrounds. " * 12
                 + "</p>" + grid + popup).encode()
        critique = ("<h1>Test fixture Alpha, a review</h1><p>" + "Independent editorial passage. " * 20 + "</p>").encode()
        staged = {helper.root + name + ".jpg": fixture.jpg(i) for i, name in enumerate(names)}
        calls = []

        def fetch(url, _domains, **_kw):
            calls.append(url)
            if url == self.press:
                return press
            if url == self.review:
                return critique
            return staged[url]

        store = fixture.Store()
        store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE}).encode()
        session = fixture.executor(store, ONE["qid"])
        identity = {"film": {**ONE, "years": [2024], "cast": ["Person"], "directors": ["Director"]},
                    "documents": [{"url": "https://www.wikidata.org/wiki/" + ONE["qid"], "text": "Test credits"}]}
        plan = {"qid": ONE["qid"], "film_title": ONE["title"], "original_title": ONE["original_title"], "year": 2024,
                "format": "review", "spoilers": False, "sources": [self.press, self.review],
                "title": "Свет в окне", "assignment": "Подготовь обзор синтетического фильма."}
        spend = Mock(image_price=0)

        def chat(_channel, stage, *_args, **_kwargs):
            if stage == "plan":
                return json.dumps(plan)
            if stage == "draft":
                raise fixture.ReachedPlan
            self.fail(f"unexpected paid stage: {stage}")

        def verify(proposal, registry, **kwargs):
            return cinema.evidence(proposal, registry, resolver=lambda *_: identity, **kwargs)

        spend.chat.side_effect = chat
        with (patch.object(discovery, "request", side_effect=fetch),
              patch.object(review, "request", side_effect=fetch),
              patch("src.editorial_cinema_press.review_source_urls", return_value=[self.press, self.review]),
              patch.object(cinema, "review_source_urls", return_value=[self.press, self.review]),
              patch("src.editorial_routerai_two_articles.review_source_urls", return_value=[self.press, self.review]),
              patch("src.editorial_routerai_two_articles.film_evidence", side_effect=verify),
              self.assertRaises(fixture.ReachedPlan)):
            fixture.plan(session, spend)
        self.assertEqual([url for url in calls if url in {self.press, self.review}], [self.press, self.review])
        self.assertEqual([call.args[1] for call in spend.chat.call_args_list], ["plan", "draft"])
        proof = json.loads(session.read("inputs/cinema-evidence.json"))
        self.assertEqual(proof["records"][1]["body_sha256"], digest(press))
        self.assertNotIn(press, store.data.values())
        self.assertIsNone(fixture.executor(fixture.Store()).shared_asset.review_page(self.press))

    def test_host_stop_and_allowlist_are_checked_before_touching_cached_html(self):
        shared = cinema.CinemaAssets(Mock())
        body = ("<h1>Synthetic Fixture</h1><p>" + "An accessible press note. " * 30 + "</p>").encode()
        shared.remember_review_page(self.press, body)
        sibling = "https://press.searchlightpictures.com/refused"
        with patch.object(review, "request", side_effect=provider_http_error(403)) as request:
            rows = cinema.review_source_reader(assets=shared)(
                [sibling, self.press, "http://press.searchlightpictures.com/test-film"],
                (*cinema.STUDIO_DOMAINS, cinema.DISNEY_PRESS))
        self.assertEqual([r["status"] for r in rows], ["unavailable"] * 3)
        self.assertEqual([r["reason"] for r in rows], ["http_403_forbidden", "http_403_forbidden",
                                                       "url_outside_allowed_sources"])
        self.assertEqual([c.args[0] for c in request.call_args_list], [sibling])
        shared.stopped.add(cinema.SEARCHLIGHT_PRESS)
        self.assertIsNone(shared.review_page(self.press))
        with patch.object(review, "request", return_value=body) as request:
            rows = cinema.review_source_reader(assets=shared)([self.press], cinema.STUDIO_DOMAINS)
        self.assertEqual(rows[0]["body_sha256"], digest(body))
        request.assert_called_once()

    def test_cache_is_bounded_and_never_uses_non_press_or_variants(self):
        shared = cinema.CinemaAssets(Mock())
        shared.MAX_REVIEW_PAGE_BYTES = 100
        shared.MAX_REVIEW_PAGES = 2
        for url in (self.press + "?refresh=1", self.press + "#photos", self.press + "/child",
                    self.review, "http://press.searchlightpictures.com/test-film"):
            shared.remember_review_page(url, b"fixture")
            self.assertIsNone(shared.review_page(url))
        shared.remember_review_page(self.press, b"x" * 101)
        self.assertIsNone(shared.review_page(self.press))
        for letter in ("a", "b", "c"):
            shared.remember_review_page(f"https://press.searchlightpictures.com/{letter}", b"fixture")
        self.assertIsNone(shared.review_page("https://press.searchlightpictures.com/a"))
        self.assertEqual(shared.review_page("https://press.searchlightpictures.com/c"), b"fixture")
