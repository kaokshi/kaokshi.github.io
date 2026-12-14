"""Searchlight: alternative text can contradict an asset, not qualify one."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from src.editorial_cinema_press import searchlight_stills
from tests import test_editorial_cinema_sources as fixture


class SearchlightAltTest(unittest.TestCase):
    kit = fixture.SearchlightPublicModalTests()

    def card(self, i, attributes="", *, label=None):
        caption = self.kit.caption if label is None else label
        return (f'<img loading="lazy" src="{self.kit.root}{i}.jpg" {attributes} />'
                '<div class="swiper-lazy-preloader"></div></div>'
                f'<div class="caption swiper-no-swiping">{caption}</div>')

    def read(self, body):
        fetch = Mock(side_effect=lambda url, *_a, **_kw:
                     body.encode() if url == self.kit.source else url.encode())
        with patch("src.editorial_cinema_press.review_source_urls", return_value=[self.kit.source]):
            rows = searchlight_stills(fixture.ONE, fetch=fetch, decode=Mock(), limit=1)
        return rows, [call.args[0] for call in fetch.call_args_list]

    def test_conflicting_alt_disputes_same_url_in_either_order_before_download(self):
        clean = self.card(0)
        fallback = self.card(1)
        fallback_result = self.read(fallback)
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
                    self.assertEqual(self.read(pair + fallback), fallback_result)

    def test_alt_is_only_a_veto_and_does_not_change_the_sourced_caption(self):
        expected = self.read(self.card(0))
        self.assertEqual(expected[1], [self.kit.source, self.kit.root + "0.jpg"])
        self.assertEqual(len(expected[0]), 1)
        for text in ('alt=""', 'alt="AB12 08400 v3"', 'alt="Scene on a street"', 'alt="Person in a room"',
                     'alt="Film still from Test fixture Alpha (2024)"',
                     'data-alt="Poster"', """title='not an alt="poster"'"""):
            with self.subTest(text=text):
                self.assertEqual(self.read(self.card(0, text)), expected)
        for caption in ("", "Scene", "Person in Test fixture Alpha."):
            positive_alt = f'alt="{self.kit.caption}"'
            self.assertEqual(self.read(self.card(0, positive_alt, label=caption)), ([], [self.kit.source]))

    def test_modal_disagreement_cannot_count_as_the_seventh_photo_in_preplan(self):
        for count in (7, 8):
            grid, popup = self.kit.body([str(i) for i in range(count)])
            popup = popup.replace("<img src=", '<img alt="Film still from Synthetic Beta" src=', 1)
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

            with (self.subTest(count=count),
                  patch("src.editorial_cinema_sources.request", side_effect=transport),
                  patch("src.editorial_cinema_press.review_source_urls", return_value=[self.kit.source])):
                if count == 7:
                    with self.assertRaisesRegex(fixture.UnsafeToTest, "cinema_verified_stills_unavailable"):
                        fixture.plan(session, spend)
                    spend.chat.assert_not_called()
                    self.assertIsNone(session.read("inputs/cinema-sources.json"))
                else:
                    with self.assertRaises(fixture.ReachedPlan):
                        fixture.plan(session, spend)
                    spend.chat.assert_called_once()
                    chosen = json.loads(session.read("inputs/cinema-sources.json"))[fixture.ONE["qid"]]
                    self.assertEqual([row["asset_url"] for row in chosen["stills"]], downloads)
                self.assertEqual(downloads, [f"{self.kit.root}{i}.jpg" for i in range(1, count)])
