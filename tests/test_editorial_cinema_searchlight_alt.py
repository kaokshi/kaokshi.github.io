"""Searchlight: alternative text can contradict an asset, not qualify one."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from src.editorial_cinema_press import searchlight_stills
from src.editorial_routerai_two_articles import cinema_press_supplement
from tests import test_editorial_cinema_sources as fixture


BACKSTAGE = ("Behind–the–scenes", "Behind‑the‑scenes", "Behind - the - scenes", "BehindTheScenes")


class SearchlightAltTest(unittest.TestCase):
    kit = fixture.SearchlightPublicModalTests()

    def card(self, i, attributes="", *, label=None):
        caption = self.kit.caption if label is None else label
        return (f'<img loading="lazy" src="{self.kit.root}{i}.jpg" {attributes} />'
                '<div class="swiper-lazy-preloader"></div></div>'
                f'<div class="caption swiper-no-swiping">{caption}</div>')

    def read(self, body, *, film=fixture.ONE, fresh=False):
        fetch = Mock(side_effect=lambda url, *_a, **_kw:
                     body.encode() if url == self.kit.source else url.encode())
        with patch("src.editorial_cinema_press.review_source_urls", return_value=[self.kit.source]):
            rows = searchlight_stills(film, fetch=fetch, decode=Mock(), limit=1,
                                     capture=Mock() if fresh else None)
        return rows, [call.args[0] for call in fetch.call_args_list]

    def test_conflicting_alt_disputes_same_url_in_either_order_before_download(self):
        clean = self.card(0)
        fallback = self.card(1)
        fallback_result = self.read(fallback, fresh=True)
        self.assertEqual(fallback_result[1], [self.kit.source, self.kit.root + "1.jpg"])
        for attribute in ('alt="Official poster"', "alt='Behind the scenes'", 'ALT = "Key&#32;art"',
                          'alt=poster', 'alt="Film still from Synthetic Beta"',
                          'alt="Film still from Test fixture Alpha II"',
                          'alt="Test fixture Alpha (2001), film still"', 'alt="Scene &copy; 2001"',
                          'alt="Person in Synthetic Beta. &copy; 2024"',
                          'alt="Poster" alt="Scene"'):
            conflict = self.card(0, attribute)
            for i, pair in enumerate((clean + conflict, conflict + clean)):
                with self.subTest(attribute=attribute, conflict_first=bool(i)):
                    self.assertEqual(self.read(pair + fallback, fresh=True), fallback_result)

    def test_alt_is_only_a_veto_and_does_not_change_the_sourced_caption(self):
        expected = self.read(self.card(0))
        self.assertEqual(self.read(self.card(0), fresh=True), expected)
        self.assertEqual(expected[1], [self.kit.source, self.kit.root + "0.jpg"])
        self.assertEqual(len(expected[0]), 1)
        for text in ('alt=""', 'alt="AB12 08400 v3"', 'alt="Scene on a street"', 'alt="Person in a room"',
                     'alt="Film still from Test fixture Alpha (2024)"', 'alt="Behind the scenery"',
                     'data-alt="Poster"', """title='not an alt="poster"'"""):
            with self.subTest(text=text):
                self.assertEqual(self.read(self.card(0, text), fresh=True), expected)
        for caption in ("", "Scene", "Person in Test fixture Alpha."):
            positive_alt = f'alt="{self.kit.caption}"'
            self.assertEqual(self.read(self.card(0, positive_alt, label=caption), fresh=True), ([], [self.kit.source]))

    def test_backstage_spelling_disputes_same_url_in_either_order(self):
        clean, fallback = self.card(0), self.card(1)
        expected = self.read(fallback, fresh=True)
        for label in BACKSTAGE:
            variants = (self.card(0, f'alt="{label}"'), self.card(0, label=f"{self.kit.caption}. {label}"))
            for negative in variants:
                for body in (clean + negative + fallback, negative + clean + fallback):
                    with self.subTest(label=label, negative=negative, preceded_by_clean=body.startswith(clean)):
                        self.assertEqual(self.read(body, fresh=True), expected)

    def test_backstage_words_in_the_verified_film_title_are_not_a_veto(self):
        for title in ("Archive Behind–the–Scenes", "Behind–the–Scenes", "BehindTheScenes"):
            film = fixture.film(fixture.ONE["qid"], title, fixture.ONE["year"])
            caption = f"Person in {title}. &copy; {film['year']}"
            valid = self.card(0, f'alt="Film still from {title} ({film["year"]})"', label=caption)
            with self.subTest(title=title):
                legacy = self.read(valid, film=film)
                self.assertEqual(legacy[1], [self.kit.source, self.kit.root + "0.jpg"])
                self.assertEqual(len(legacy[0]), 1)
                self.assertEqual(self.read(valid, film=film, fresh=True), legacy)
                # A separate, non-title production label still vetoes the same URL.
                invalid = self.card(0, f'alt="Behind–the–scenes: Film still from {title}"', label=caption)
                self.assertEqual(self.read(invalid, film=film, fresh=True), ([], [self.kit.source]))

    def test_archive_supplement_and_frozen_snapshot_keep_the_previous_contract(self):
        body = self.card(0, 'alt="Behind–the–scenes"')
        bytes_used = body.encode()
        fetch = Mock(side_effect=lambda url, *_a, **_kw: bytes_used if url == self.kit.source else url.encode())
        checkpoints = Mock()
        checkpoints.read.return_value = None

        def legacy_discovery(film):
            return searchlight_stills(film, fetch=fetch, decode=Mock())

        with (patch("src.editorial_cinema_press.review_source_urls", return_value=[self.kit.source]),
              patch("src.editorial_cinema_press.searchlight_stills", side_effect=legacy_discovery) as lookup):
            result = cinema_press_supplement(checkpoints, fixture.ONE, {})
            written_to, snapshot = checkpoints.save.call_args.args
            self.assertEqual(written_to, "inputs/cinema-searchlight-stills.json")
            self.assertEqual(json.loads(snapshot), result)
            assets = [item["asset_url"] for item in result[fixture.ONE["qid"]]["stills"]]
            self.assertEqual(assets, [self.kit.root + "0.jpg"])
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [self.kit.source, *assets])
            checkpoints.read.return_value = snapshot
            self.assertEqual(cinema_press_supplement(checkpoints, fixture.ONE, {}), result)
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(checkpoints.save.call_count, 1)
            self.assertEqual(fetch.call_count, 2)

    def preplan(self, count, alt, keep):
        grid, popup = self.kit.body([str(i) for i in range(count)])
        popup = popup.replace("<img src=", f'<img alt="{alt}" src=', 1)
        store = fixture.Store()
        store.data["sources/cinema.json"] = json.dumps({fixture.ONE["qid"]: fixture.ONE}).encode()
        session = fixture.executor(store, fixture.ONE["qid"])
        spend = Mock(image_price=0)
        spend.chat.side_effect = fixture.ReachedPlan()
        downloads = []

        def transport(url, *_args, **_kw):
            if url == self.kit.source:
                return (grid + popup).encode()
            if urlsplit(url).hostname == "commons.wikimedia.org":
                return b'{"query":{"pages":[]}}'
            self.assertTrue(url.startswith(self.kit.root))
            downloads.append(url)
            return fixture.jpg(int(url.removeprefix(self.kit.root).removesuffix(".jpg")))

        with (patch("src.editorial_cinema_sources.request", side_effect=transport),
              patch("src.editorial_cinema_press.review_source_urls", return_value=[self.kit.source])):
            expected = [f"{self.kit.root}{i}.jpg" for i in range(0 if keep else 1, count)]
            if len(expected) < 7:
                try:
                    fixture.plan(session, spend)
                except fixture.UnsafeToTest as exc:
                    self.assertEqual(str(exc), "cinema_verified_stills_unavailable")
                except fixture.ReachedPlan:
                    self.fail("unverified gallery reached planning")
                else:
                    self.fail("unverified gallery was not blocked")
                spend.chat.assert_not_called()
                self.assertIsNone(session.read("inputs/cinema-sources.json"))
            else:
                with self.assertRaises(fixture.ReachedPlan):
                    fixture.plan(session, spend)
                spend.chat.assert_called_once()
                chosen = json.loads(session.read("inputs/cinema-sources.json"))[fixture.ONE["qid"]]
                self.assertEqual([row["asset_url"] for row in chosen["stills"]], expected)
            self.assertEqual(downloads, expected)

    def test_modal_disagreement_cannot_count_as_the_seventh_photo_in_preplan(self):
        for count in (7, 8):
            with self.subTest(count=count):
                self.preplan(count, "Film still from Synthetic Beta", keep=False)

    def test_backstage_spelling_cannot_fill_the_seventh_slot_in_preplan(self):
        for count in (7, 8):
            for label in BACKSTAGE:
                with self.subTest(count=count, label=label):
                    self.preplan(count, label, keep=False)
        self.preplan(7, "Film still from Test fixture Alpha (2024)", keep=True)
