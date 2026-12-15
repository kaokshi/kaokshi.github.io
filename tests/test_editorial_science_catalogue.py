"""Synthetic fixtures only: the science catalogue never authors its own topics."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from src.editorial_science_catalogue import (angle_for, build_candidates, catalogue_digest,
                                             clean_text, content_region, page_description, page_title,
                                             photo_candidates, refresh_catalogue, store_catalogue)
from src.editorial_http import Blocked, ProviderError
from src.editorial_memory import digest
from src.editorial_review import sources
from src.editorial_routerai import UnsafeToTest

DOMAINS = ("nasa.gov", "noaa.gov", "nps.gov", "esa.int")


def page(title, description, body="Source body " * 120):
    return (f"<html><head><title>{title}</title>"
            f"<meta name='description' content='{description}'></head>"
            f"<body><nav>Suggested Searches</nav>"
            f"<div class='entry-content'><p>{body}</p></div></body></html>").encode()


def independent_page(url):
    return page("Publisher", url, ("Observation from " + url + ". ") * 20)


def records(urls, domains, status="accessible", text="Source body " * 120):
    return [{"url": url, "status": status, "body_sha256": digest((text + url).encode()),
             "text": f"Observation {i}. " + text} for i, url in enumerate(urls)]


class ScienceCatalogueTest(unittest.TestCase):
    def test_tides_selects_independent_visible_lunar_explanation(self):
        from src.editorial_science_catalogue import SOURCES
        entry = next(row for row in SOURCES if row["url"] == "https://oceanservice.noaa.gov/facts/tides.html")
        self.assertEqual(entry["confirm"], "https://science.nasa.gov/moon/tides/")
        primary = page("Tides", "", "Tides are caused by the gravitational pull of the moon. " * 12)
        second = page("Lunar tides", "", "The Moon’s gravity drives ocean tides on Earth. " * 13)
        with patch("src.editorial_review.request", side_effect=[primary, second]) as read:
            found = build_candidates(DOMAINS, [entry], photos=lambda q: [{}, {}])
        self.assertEqual([r["sources"] for r in found], [[entry["url"], entry["confirm"]]])
        self.assertEqual(read.call_count, 2)

    def test_tides_rejects_incidental_mentions_before_photos_or_paid_work(self):
        from src.editorial_review import WRITER_EXCERPT
        from src.editorial_science_catalogue import SOURCES
        entry = next(row for row in SOURCES if row["url"] == "https://oceanservice.noaa.gov/facts/tides.html")
        primary = page("Tides", "", "Lunar tides are driven by the gravitational pull of the Moon. " * 12)
        cause = "The Moon's gravity drives ocean tides. "
        edge = "Tides are caused by gravitational pull of the moon"
        for body in ("Low tides expose reefs. Sunlight causes bleaching. " * 16,
                     "Moon. Gravity. Causes of damage to coral. Low tides. " * 14,
                     "Tides are not caused by the gravitational pull of the moon. " * 12,
                     "The Moon’s gravity drives no tides. " * 16,
                     "x" * (WRITER_EXCERPT - len(edge) - 1) + " " + edge + "light.",
                     "Bleaching. " * WRITER_EXCERPT + cause,
                     "Reefs. " * 85 + "<span hidden>" + cause + "</span>"):
            unrelated = page("Tides", "", body)
            for pages in ([primary, unrelated], [unrelated, primary]):
                with (self.subTest(body=body[:20]), patch("src.editorial_review.request", side_effect=pages),
                      patch("src.editorial_science_catalogue.commons_photos", side_effect=AssertionError("photos"))):
                    ask = Mock(side_effect=AssertionError("paid angle"))
                    store = Mock(side_effect=AssertionError("write"))
                    result = refresh_catalogue(DOMAINS, token="fixture", source_list=[entry], ask=ask, open_store=store)
                    self.assertEqual(result["candidates"], 0)
                    ask.assert_not_called()
                    store.assert_not_called()

    def test_tides_require_an_assertion_before_photo_lookup_or_model_work(self):
        from src.editorial_review import WRITER_EXCERPT
        from src.editorial_science_catalogue import SOURCES, TIDES_PAGE
        entry = next(row for row in SOURCES if row["url"] == TIDES_PAGE)
        primary = page("Tides", "", "Tides are caused by the gravitational pull of the moon. " * 12)
        cause = "The Moon's gravity drives ocean tides"
        edge = "x" * (WRITER_EXCERPT - len(cause) - 2) + ". " + cause
        for line in (cause + "?", "If " + cause + ", check the readings.",
                     "It is not true that " + cause + ".", "There is no evidence that " + cause + ".",
                     "The statement that " + cause + " is false.", "Myth: " + cause + ".",
                     "“" + cause + "” is a misconception.", "Whether " + cause + " remains unclear.",
                     "The claim that " + cause + " is not supported.", cause + " on Earth?",
                     "The statement that tides are caused by gravitational pull of the moon is false.",
                     "That " + cause + " is not correct.", cause + " isn't true.", cause + " was not confirmed.",
                     "The authors deny that " + cause + ".", "That " + cause + " was disproved.",
                     "‘" + cause + ".’ This is incorrect.", "'" + cause + ".' This is false.",
                     edge + " is incorrect.", edge + "?", edge[1:] + "!?"):
            other = page("Fixture", "", line + " Additional observations." * 30)
            for pages in ([primary, other], [other, primary]):
                with (self.subTest(ending=line[-65:], page=pages.index(other)),
                      patch("src.editorial_review.request", side_effect=pages) as read,
                      patch("src.editorial_science_catalogue.commons_photos",
                            return_value=[self.photo(1), self.photo(2)]) as photos):
                    ask, store = Mock(return_value=self.model_reply()), Mock()
                    store.return_value.read.return_value = (None, None)
                    report = refresh_catalogue(DOMAINS, token="fixture", source_list=[entry],
                                               ask=ask, open_store=store)
                    self.assertEqual(read.call_count, 2)
                    photos.assert_not_called()
                    ask.assert_not_called()
                    store.assert_not_called()
                    self.assertEqual(report, {"candidates": 0, "written": 0, "topics": []})

    def test_tides_an_independent_assertion_can_neighbour_a_question_or_rebut_another_myth(self):
        from src.editorial_science_catalogue import SOURCES, TIDES_PAGE
        entry = next(row for row in SOURCES if row["url"] == TIDES_PAGE)
        cause = "The Moon’s gravity drives Earth’s tides"
        primary = page("Fixture A", "", "What causes tides? Tides are caused by the gravitational pull "
                                         "of the moon and sun. " + "Additional observations. " * 24)
        for passage in (cause + "? " + cause + ".",
                        "The wind explanation is false. " + cause + ". Is there another factor?",
                        "It is not the wind but " + cause + ".",
                        "Contrary to a popular myth, " + cause + ".",
                        "Wind is not the cause; " + cause + ".",
                        cause + ", not the wind."):
            second = page("Fixture B", "", passage + " Supporting observations." * 24)
            with (self.subTest(passage=passage),
                  patch("src.editorial_review.request", side_effect=[primary, second]) as read):
                photos = Mock(return_value=[{}, {}])
                rows = build_candidates(DOMAINS, [entry], photos=photos)
                self.assertEqual([r["sources"] for r in rows], [[entry["url"], entry["confirm"]]])
                self.assertEqual(read.call_count, 2)
                photos.assert_called_once_with(entry["query"])

    def test_tides_reject_a_cause_only_outside_the_material_for_the_angle(self):
        from src.editorial_science_catalogue import SOURCES, TIDES_PAGE
        entry = next(row for row in SOURCES if row["url"] == TIDES_PAGE)
        cause = "Tides are caused by the gravitational pull of the moon."
        confirm = page("Second", "", "The Moon’s gravity drives ocean tides on Earth. " * 13)
        # sources() exposes the leading note to the writer, but the angle
        # model sees only the first 4000 characters of the publisher region.
        edge = "x" * (4000 - len(cause) - 2) + ". " + cause
        for article, expected in (("What if " + cause[:-1] + "?", 0), ("Details. " * 450 + cause, 0),
                                  ("x" + edge, 0), (edge, 1)):
            primary = page("First", "", article + " Observations." * 45)
            primary = primary.replace(b"<body>", b"<body><p>" + cause.encode() + b"</p>")
            with (self.subTest(length=len(article)),
                  patch("src.editorial_review.request", side_effect=[primary, confirm]) as read):
                photos = Mock(return_value=[{}, {}])
                rows = build_candidates(DOMAINS, [entry], photos=photos)
                self.assertEqual(len(rows), expected)
                self.assertEqual(read.call_count, 2)
                self.assertEqual(photos.call_count, expected)
                if expected:
                    self.assertEqual(rows[0]["angle_source"], edge)

    def test_hidden_source_text_cannot_supply_a_new_record_or_a_catalogue_angle(self):
        entry = {"url": "https://science.nasa.gov/synthetic/a", "confirm": "https://www.nps.gov/other",
                 "query": "synthetic", "title": "Approved fallback"}
        for start, end in (("<template>", "</template>"), ("<div hidden>", "</div>"),
                           ("<div data-private>", "</div>"), ('<section aria-hidden="TRUE">', "</section>"),
                           ('<div style="display: none !important">', "</div>"),
                           ('<div style="visibility:hidden">', "</div>")):
            hidden = start + "<div class='entry-content'><div><p>" + "Unseen claim. " * 80 + "</p></div></div>" + end
            docs = [hidden.encode(), page("Independent", "Second")]
            with self.subTest(start=start), patch("src.editorial_review.request", side_effect=docs) as read:
                photos = Mock(side_effect=AssertionError("unexpected photo lookup"))
                self.assertEqual(build_candidates(DOMAINS, source_list=[entry], photos=photos), [])
                self.assertEqual(read.call_count, 2)
                photos.assert_not_called()
            self.assertEqual(content_region(hidden), "")
            with patch("src.editorial_review.request", return_value=docs[0]):
                result = sources([entry["url"]], DOMAINS)[0]
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["reason"], "source_text_missing")

    def test_visible_source_and_angle_keep_neighbours_but_not_hidden_title_or_descendants(self):
        body = "Accessible finding. " * 30
        html = ("<template><title>Hidden title</title><div class='entry-content'><p>Decoy.</p></div></template>"
                "<title>Visible &amp; verified</title><div class='entry-content'><p>Before. "
                "<span hidden><span>Not a fact.</span>Still hidden.</span><img hidden><input hidden>"
                "<strong aria-hidden='false'>After.</strong></p><div><p>" + body + "</p></div></div>"
                "<p>Outside region.</p>")
        self.assertEqual(page_title(html), "Visible & verified")
        expected = "Before. After. " + body.strip()
        self.assertEqual(content_region(html), expected)
        with patch("src.editorial_review.request", return_value=html.encode()) as read:
            record = sources(["https://science.nasa.gov/synthetic/a"], DOMAINS)[0]
        read.assert_called_once()
        self.assertEqual(record["text"], expected + " Outside region.")
        self.assertEqual(record["body_sha256"], digest(html.encode()))

    def test_byte_identical_pages_stop_before_photo_search_storage_or_model_calls(self):
        entry = {"url": "https://science.nasa.gov/synthetic/a", "confirm": "https://www.nps.gov/other",
                 "query": "synthetic"}
        ask = Mock(side_effect=AssertionError("paid angle"))
        open_store = Mock(side_effect=AssertionError("private catalogue"))
        with (patch("src.editorial_review.request", return_value=page("Publisher", "Same response")) as read,
              patch("src.editorial_science_catalogue.commons_photos", side_effect=AssertionError("photos"))):
            result = refresh_catalogue(DOMAINS, token="fixture", ask=ask, source_list=[entry], open_store=open_store)
        self.assertEqual(result, {"candidates": 0, "written": 0, "topics": []})
        self.assertEqual([call.args[0] for call in read.call_args_list], [entry["url"], entry["confirm"]])
        ask.assert_not_called()
        open_store.assert_not_called()

    def test_different_html_with_the_same_writer_excerpt_stops_before_photos_or_a_paid_angle(self):
        entry = {"url": "https://science.nasa.gov/synthetic/a", "confirm": "https://www.nps.gov/other",
                 "query": "synthetic"}
        visible = "The same measurement. " * 110
        first = page("Publisher A", "One", visible)
        for suffix in ("", " Facts outside the excerpt."):
            second = page("Publisher B", "Two", "<strong>" + visible + "</strong>" + suffix)
            self.assertNotEqual(digest(first), digest(second))
            with (self.subTest(suffix=suffix), patch("src.editorial_review.request", side_effect=[first, second]) as read,
                  patch("src.editorial_science_catalogue.commons_photos", side_effect=AssertionError("photos"))):
                result = refresh_catalogue(DOMAINS, token="fixture", source_list=[entry],
                                           ask=Mock(side_effect=AssertionError("paid angle")),
                                           open_store=Mock(side_effect=AssertionError("private catalogue")))
                self.assertEqual(result, {"candidates": 0, "written": 0, "topics": []})
                self.assertEqual(read.call_count, 2)

    def test_duplicate_or_missing_fingerprints_cannot_be_supplied_by_a_custom_verifier(self):
        entry = {"url": "https://science.nasa.gov/synthetic/a", "confirm": "https://www.nps.gov/second",
                 "query": "synthetic"}
        for sha in ("A" * 64, None, "malformed"):
            rows = records([entry["url"], entry["confirm"]], DOMAINS)
            rows[0]["body_sha256"], rows[1]["body_sha256"] = "a" * 64, sha
            with self.subTest(sha=sha):
                self.assertEqual(build_candidates(DOMAINS, [entry], verify=lambda *_: rows,
                                                  fetch_page=lambda *_: self.fail("unconfirmed topic")), [])

    def test_verified_page_bytes_drive_the_angle_and_expire_at_the_end_of_the_refresh(self):
        first, second, common = (f"https://science.nasa.gov/synthetic/{n}" for n in range(3))
        entries = [{"url": url, "confirm": common, "query": "synthetic"} for url in (first, second)]
        received = {}

        def changing(url, domains, **kwargs):
            self.assertEqual(kwargs, {"timeout": 12, "limit": 2_500_000})
            copies = received.setdefault(url, [])
            revision = f"Revision {len(copies) + 1}"
            copies.append(page(revision, "Synthetic", (revision + " source material. ") * 50 + url))
            return copies[-1]

        with (patch("src.editorial_review.request", side_effect=changing),
              patch("src.editorial_science_catalogue.request", side_effect=AssertionError("second fetch"))):
            for revision in (1, 2):
                rows = build_candidates(DOMAINS, entries, photos=lambda _: [{}] * 3)
                self.assertEqual([r["source_page"] for r in rows], [first, second])
                self.assertEqual({url: len(items) for url, items in received.items()},
                                 {first: revision, second: revision, common: revision})
                for row in rows:
                    self.assertEqual(row["publisher_title"], f"Revision {revision}")
                    self.assertIn(f"Revision {revision}", row["angle_source"])
                    for record in row["source_records"]:
                        self.assertEqual(record["body_sha256"], digest(received[record["url"]][-1]))

    def test_refusal_stops_one_host_across_a_refresh_not_other_publishers_or_later_runs(self):
        denied = "science.nasa.gov"
        entries = [{"url": f"https://{host}/synthetic/{n}", "confirm": "https://www.nps.gov/shared",
                    "query": "synthetic"} for n, host in enumerate((denied, denied, "www.esa.int"))]
        requested = []

        def answer(url, *args, **kwargs):
            requested.append(urlsplit(url).hostname)
            if requested[-1] == denied:
                raise ProviderError("http_429_quota_or_rate_limit", stop=True)
            return independent_page(url)

        with (patch("src.editorial_review.request", side_effect=answer),
              patch("src.editorial_science_catalogue.request", side_effect=AssertionError("second fetch"))):
            for attempt in (1, 2):
                rows = build_candidates(DOMAINS, entries, photos=lambda _: [{}] * 3)
                self.assertEqual([r["source_page"] for r in rows], [entries[-1]["url"]])
                self.assertEqual(requested.count(denied), attempt)
                self.assertEqual(requested.count("www.esa.int"), attempt)
                self.assertEqual(requested.count("www.nps.gov"), attempt)

    def test_article_refusals_preserve_source_positions_and_do_not_hide_another_host(self):
        urls = ["https://science.nasa.gov/one", "https://SCIENCE.NASA.GOV:443/two", "https://www.nps.gov/other"]
        for code in ("http_401_authorization", "http_402_payment_required", "http_403_forbidden",
                     "http_429_quota_or_rate_limit"):
            with patch("src.editorial_review.request", side_effect=[
                    ProviderError(code, stop=True), page("Other", "Synthetic")]) as read:
                evidence = sources(urls, DOMAINS)
            self.assertEqual([c.args[0] for c in read.call_args_list], [urls[0], urls[2]])
            self.assertEqual([r["url"] for r in evidence], urls)
            self.assertEqual([r["status"] for r in evidence], ["unavailable", "unavailable", "accessible"])
            self.assertEqual([r["reason"] for r in evidence[:2]], [code, code])

    def test_local_rejection_and_page_miss_do_not_poison_a_healthy_sibling(self):
        urls = ["http://science.nasa.gov/local", "https://science.nasa.gov/missing", "https://science.nasa.gov/good"]
        with patch("src.editorial_review.request", side_effect=[
                ProviderError("http_404_request_failed"), page("Good", "Synthetic")]) as read:
            evidence = sources(urls, DOMAINS)
        self.assertEqual([c.args[0] for c in read.call_args_list], urls[1:])
        self.assertEqual([r["status"] for r in evidence], ["unavailable", "unavailable", "accessible"])

    def test_mismatched_page_or_unbound_source_does_not_reach_photo_search(self):
        entry = {"url": "https://science.nasa.gov/first", "confirm": "https://www.nps.gov/second",
                 "query": "synthetic"}
        with patch("src.editorial_science_catalogue.source_reader",
                   return_value=Mock(side_effect=[page("v1", "a"), independent_page(entry["confirm"]), page("v2", "c")])):
            self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: self.fail("photo search")), [])
        for bad in ([None, {}], list(reversed(records([entry["url"], entry["confirm"]], DOMAINS)))):
            self.assertEqual(build_candidates(DOMAINS, [entry], verify=lambda *_: bad,
                                              fetch_page=lambda *_: self.fail("wrong source")), [])

    @staticmethod
    def photo(number, *, status="license_metadata_verified"):
        return {"source_page": f"https://commons.wikimedia.org/wiki/File:fixture{number}.jpg",
                "asset_url": f"https://upload.wikimedia.org/thumb/{number}.jpg",
                "original_asset_url": f"https://upload.wikimedia.org/original/{number}.jpg",
                "rights_status": status}

    def test_thumbnail_original_and_file_page_count_as_one_photo_without_relaxing_rights(self):
        first, last = self.photo(1), self.photo(2)
        by_original = dict(self.photo(3), original_asset_url=first["original_asset_url"])
        by_page = dict(self.photo(4), source_page=first["source_page"] + "#section", original_asset_url=None)
        by_asset = dict(self.photo(5), asset_url=first["asset_url"] + "?width=640")
        pending = self.photo(6, status="rights_review_pending")
        invalid = dict(self.photo(7), original_asset_url="https://outside.invalid/fixture.jpg")
        bad_page = dict(self.photo(8), source_page="https://upload.wikimedia.org/wiki/File:other.jpg")
        broken = dict(self.photo(9), source_page="https://commons.wikimedia.org/wiki/File:%FF.jpg")
        rows = [first, by_original, by_page, by_asset, pending, None, invalid, bad_page, broken, last]
        with patch("src.editorial_science_catalogue.commons_photos", return_value=rows):
            self.assertEqual(photo_candidates("synthetic research image"), [first, last])

    def test_two_previews_of_one_file_never_authorize_an_angle(self):
        one = self.photo(1)
        other = dict(one, asset_url="https://upload.wikimedia.org/thumb/preview.jpg")
        ask = Mock(side_effect=AssertionError("paid angle"))
        with (patch("src.editorial_review.request", side_effect=lambda url, *a, **k: independent_page(url)),
              patch("src.editorial_science_catalogue.commons_photos", return_value=[one, other]) as photos):
            report = refresh_catalogue(DOMAINS, token="fixture", ask=ask)
        self.assertTrue(photos.called)
        self.assertEqual(report, {"candidates": 0, "written": 0, "topics": []})
        ask.assert_not_called()

    @staticmethod
    def commons_result(title, path, *, host="commons.wikimedia.org", restrictions=""):
        root = "https://upload.wikimedia.org/wikipedia/commons/"
        info = {"url": root + "a/ab/" + path,
                "thumburl": root + f"thumb/a/ab/{path}/1440px-{path}",
                "descriptionurl": f"https://{host}/wiki/File:{path}",
                "extmetadata": {"Artist": {"value": "Fixture"},
                                "LicenseShortName": {"value": "CC BY 4.0"},
                                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                                "Restrictions": {"value": restrictions}}}
        hit = {"ns": 6, "title": "File:" + title, "imageinfo": [info]}
        return json.dumps({"query": {"pages": {"1": hit}}}).encode()

    def test_commons_file_aliases_across_searches_never_authorize_an_angle(self):
        entry = {"url": "https://www.nps.gov/fixture", "confirm": "https://www.esa.int/other",
                 "query": "fixture images"}
        for title, first, alias in (("Shared Star.jpg", "Shared_Star.jpg", "Shared%20Star.jpg"),
                                    ("Свет.jpg", "Свет.jpg", "%D0%A1%D0%B2%D0%B5%D1%82.jpg")):
            replies = [self.commons_result(title, path) for path in (first, alias)]
            ask, open_store = Mock(return_value=self.model_reply()), Mock()
            open_store.return_value.read.return_value = (None, None)
            with (self.subTest(title=title),
                  patch("src.editorial_review.request", side_effect=lambda url, *a, **k: independent_page(url)),
                  patch("src.editorial_images.request", side_effect=replies) as search):
                report = refresh_catalogue(DOMAINS, token="fixture", ask=ask, source_list=[entry], open_store=open_store)
                self.assertEqual(search.call_count, 2)
                self.assertEqual(report, {"candidates": 0, "written": 0, "topics": []})
                ask.assert_not_called()
                open_store.assert_not_called()

    def test_commons_identity_preserves_distinct_files_and_requires_verified_sources(self):
        first = self.commons_result("Shared Star.jpg", "Shared%20Star.jpg")
        for title, path in (("Shared+Star.jpg", "Shared+Star.jpg"), ("Shared star.jpg", "Shared_star.jpg"),
                            ("Shared%20Star.jpg", "Shared%2520Star.jpg")):
            replies = [first, self.commons_result(title, path)]
            with self.subTest(title=title), patch("src.editorial_images.request", side_effect=replies):
                rows = photo_candidates("fixture images")
                self.assertEqual([urlsplit(r["source_page"]).path for r in rows],
                                 ["/wiki/File:Shared%20Star.jpg", "/wiki/File:" + path])
        for bad in (self.commons_result("Other.jpg", "Other.jpg", host="commons.wikimedia.org.invalid"),
                    self.commons_result("Other.jpg", "Other.jpg", host="upload.wikimedia.org"),
                    self.commons_result("Other.jpg", "Other.jpg", restrictions="restricted"),
                    self.commons_result("Other.jpg", "Wrong.jpg")):
            with patch("src.editorial_images.request", side_effect=[bad, first]):
                rows = photo_candidates("fixture images")
                self.assertEqual([urlsplit(r["source_page"]).path for r in rows], ["/wiki/File:Shared%20Star.jpg"])

    def test_commons_refusal_after_good_photos_prevents_partial_replacement_and_model_calls(self):
        entries = [{"url": f"https://www.nps.gov/{n}", "confirm": "https://www.esa.int/other",
                    "query": "synthetic"} for n in (1, 2, 3)]
        ask = Mock(side_effect=AssertionError("paid angle"))
        for code in ("http_401_authorization", "http_402_payment_required", "http_403_forbidden",
                     "http_429_quota_or_rate_limit"):
            with (patch("src.editorial_review.request", side_effect=lambda url, *a, **k: independent_page(url)),
                  patch("src.editorial_science_catalogue.commons_photos",
                        side_effect=[[self.photo(1), self.photo(2)], ProviderError(code, stop=True)]) as photos,
                  self.assertRaisesRegex(ProviderError, code)):
                refresh_catalogue(DOMAINS, token="fixture", ask=ask, source_list=entries)
            self.assertEqual(photos.call_count, 2)
        ask.assert_not_called()

    def test_publisher_refusal_aborts_replacement_without_discarding_an_independent_preview(self):
        entries = [{"url": f"https://{host}/synthetic", "confirm": "https://www.esa.int/other",
                    "query": "synthetic"} for host in ("www.nps.gov", "science.nasa.gov")]
        ask = Mock(side_effect=AssertionError("paid angle"))

        def read(url, *args, **kwargs):
            if urlsplit(url).hostname == "science.nasa.gov":
                raise ProviderError("http_403_forbidden", stop=True)
            return independent_page(url)

        with (patch("src.editorial_review.request", side_effect=read),
              patch("src.editorial_science_catalogue.commons_photos", return_value=[self.photo(1), self.photo(2)])):
            report = refresh_catalogue(DOMAINS, source_list=entries)
            self.assertEqual(report, {"candidates": 1, "written": 0, "topics": []})
            with self.assertRaisesRegex(Blocked, "science_source_provider_stopped"):
                refresh_catalogue(DOMAINS, token="fixture", ask=ask, source_list=entries)
        ask.assert_not_called()

    def test_nonterminal_photo_miss_still_allows_other_variants(self):
        expected = [self.photo(1), self.photo(2)]
        with patch("src.editorial_science_catalogue.commons_photos",
                   side_effect=[ProviderError("http_404_request_failed"), expected, [], []]):
            self.assertEqual(photo_candidates("synthetic space travel"), expected)

    def test_a_topic_needs_accessible_sources_and_illustrations(self):
        entry = {"title": "Mars", "url": "https://science.nasa.gov/solar-system/mars/",
                 "confirm": "https://science.nasa.gov/earth/", "subject": "Mars",
                 "query": "mars planet surface craters rover"}
        rows = build_candidates(
            DOMAINS, [entry],
            photos=lambda query: [{"rights_status": "license_metadata_verified"}] * 3,
            fetch_page=lambda url, domains: page("Mars - NASA Science", "A short teaser."),
            verify=lambda urls, domains: records(urls, domains))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["photos"], 3)
        self.assertEqual(rows[0]["sources"],
                         ["https://science.nasa.gov/solar-system/mars/", "https://science.nasa.gov/earth/"])
        # The angle is written from the source text, not from a teaser.
        self.assertIn("Source body", rows[0]["angle_source"])

    def test_an_unreachable_source_or_thin_illustration_set_is_refused(self):
        entry = {"title": "Mars", "url": "https://science.nasa.gov/solar-system/mars/",
                 "confirm": "https://science.nasa.gov/earth/", "subject": "Mars",
                 "query": "mars planet surface craters rover"}
        fetch_page = lambda url, domains: page("Mars - NASA Science", "A short teaser.")
        verify = lambda urls, domains: records(urls, domains)
        self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: [],
                                          fetch_page=fetch_page, verify=verify), [])
        self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: [{}],
                                          fetch_page=fetch_page, verify=verify), [])
        # A second primary source that does not answer leaves the topic unusable.
        def broken(urls, domains):
            return records(urls, domains, status="unavailable")
        self.assertEqual(build_candidates(DOMAINS, [entry], photos=lambda q: [{}] * 3,
                                          fetch_page=fetch_page, verify=broken), [])

    def test_the_angle_must_be_a_russian_json_object(self):
        candidate = {"publisher_title": "Mars - NASA Science", "angle_source": "Source body",
                     "source_page": "https://science.nasa.gov/solar-system/mars/"}
        def answer(text):
            return {"choices": [{"finish_reason": "stop",
                                 "message": {"content": text}}]}
        good = answer('{"title":"Почему Марс красный","angle":"Железо в пыли окисляется, и именно это окрашивает поверхность Марса в красно-бурый цвет."}')
        row = angle_for(candidate, "token", None, lambda model, prompt: good)
        self.assertEqual(row["title"], "Почему Марс красный")
        for bad in ('{"title":"Mars","angle":"Железо в пыли окисляется, и именно это окрашивает поверхность."}',
                    '{"title":"Коротко","angle":"Железо в пыли окисляется, и именно это окрашивает поверхность."}',
                    '{"title":"Почему Марс красный","angle":"Мало."}',
                    '{"title":"Почему Марс красный"}',
                    'not json',
                    '{"title":"Почему Марс красный","angle":"Железо в пыли окисляется, и это окрашивает Марс.","extra":1}'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    angle_for(candidate, "token", None, lambda model, prompt, bad=bad: answer(bad))
        truncated = {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}
        with self.assertRaises(ValueError):
            angle_for(candidate, "token", None, lambda model, prompt: truncated)

    @staticmethod
    def draft_candidate():
        return {"publisher_title": "Fixture", "angle_source": "Source material " * 50,
                "source_page": "https://science.nasa.gov/synthetic",
                "sources": ["https://science.nasa.gov/synthetic", "https://www.nps.gov/other"], "photos": 3}

    @staticmethod
    def model_reply():
        payload = {"title": "Почему Марс красный",
                   "angle": "Железо в пыли окисляется, и именно это окрашивает поверхность Марса в красно-бурый цвет."}
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}]}

    def test_storage_errors_or_invalid_revision_stop_before_the_first_model_call(self):
        from src.editorial_zen_cloud import StorageUnavailable
        ask = Mock(side_effect=AssertionError("paid angle"))
        for previous in (None, (b"data", None), (None, "sha"), (b"initial", "incorrect")):
            store = Mock()
            store.read.return_value = previous
            with (patch("src.editorial_science_catalogue.build_candidates", return_value=[self.draft_candidate()]),
                  self.assertRaisesRegex(Blocked, "science_catalogue_revision_invalid")):
                refresh_catalogue(DOMAINS, token="fixture", ask=ask, open_store=lambda: store)
            store.write.assert_not_called()
        store.read.side_effect = StorageUnavailable("cloud_storage_unavailable")
        with (patch("src.editorial_science_catalogue.build_candidates", return_value=[self.draft_candidate()]),
              self.assertRaises(StorageUnavailable)):
            refresh_catalogue(DOMAINS, token="fixture", ask=ask, open_store=lambda: store)
        store.write.assert_not_called()
        ask.assert_not_called()

    def test_cas_conflict_keeps_the_competing_edit_without_replaying_the_model(self):
        from src.editorial_zen_cloud import Conflict, blob_sha

        store = Mock()
        current = b"before"

        def read(name):
            return current, blob_sha(current)

        def ask(model, prompt):
            nonlocal current
            current = b"competing edit"
            return self.model_reply()

        def write(name, data, previous):
            nonlocal current
            if previous != blob_sha(current):
                raise Conflict("cloud_compare_and_swap_conflict")
            current = data
            return blob_sha(data)

        store.read.side_effect = read
        store.write.side_effect = write
        model = Mock(side_effect=ask)
        with (patch("src.editorial_science_catalogue.build_candidates", return_value=[self.draft_candidate()]),
              self.assertRaisesRegex(Conflict, "cloud_compare_and_swap_conflict")):
            refresh_catalogue(DOMAINS, token="fixture", ask=model, open_store=lambda: store)
        self.assertEqual(current, b"competing edit")
        self.assertEqual(model.call_count, 1)
        store.read.assert_called_once_with("sources/science.json")
        store.write.assert_called_once()
        self.assertEqual(store.write.call_args.args[2], blob_sha(b"before"))

    def test_new_and_unchanged_catalogues_use_one_verified_read_each(self):
        from src.editorial_zen_cloud import blob_sha
        store = Mock()
        store.read.return_value = (None, None)
        store.write.side_effect = lambda name, data, previous: blob_sha(data)
        ask = Mock(return_value=self.model_reply())
        with patch("src.editorial_science_catalogue.build_candidates", return_value=[self.draft_candidate()]):
            report = refresh_catalogue(DOMAINS, token="fixture", ask=ask, open_store=lambda: store)
            store.write.assert_called_once()
            name, raw, revision = store.write.call_args.args
            self.assertEqual(name, "sources/science.json")
            self.assertIsNone(revision)
            self.assertEqual(set(json.loads(raw)[0]), {"title", "angle", "sources"})
            store.read.return_value = raw, blob_sha(raw)
            self.assertEqual(refresh_catalogue(DOMAINS, token="fixture", ask=ask, open_store=lambda: store), report)
        self.assertEqual(store.read.call_count, 2)
        self.assertEqual(store.write.call_count, 1)

    def test_dry_empty_or_refused_discovery_never_opens_the_store(self):
        open_store = Mock(side_effect=AssertionError("storage touched"))
        ask = Mock(side_effect=AssertionError("paid angle"))
        for token, sender, candidates in ((None, ask, [self.draft_candidate()]),
                                          ("", ask, [self.draft_candidate()]),
                                          ("   ", ask, [self.draft_candidate()]),
                                          ("fixture", None, [self.draft_candidate()]), ("fixture", ask, [])):
            with patch("src.editorial_science_catalogue.build_candidates", return_value=candidates):
                report = refresh_catalogue(DOMAINS, token=token, ask=sender, open_store=open_store)
                self.assertEqual(report["written"], 0)
        with (patch("src.editorial_science_catalogue.build_candidates", side_effect=Blocked("refused")),
              self.assertRaisesRegex(Blocked, "refused")):
            refresh_catalogue(DOMAINS, token="fixture", ask=ask, open_store=open_store)
        ask.assert_not_called()
        open_store.assert_not_called()

    def test_rerun_guard_only_blocks_a_paid_workflow_attempt(self):
        from src.editorial_science_catalogue import main
        with (patch("src.editorial_zen_cloud.GitHubStore", side_effect=AssertionError("storage")),
              patch("src.editorial_routerai.call", side_effect=AssertionError("paid angle")),
              patch("src.editorial_science_catalogue.build_candidates", return_value=[self.draft_candidate()]) as build,
              patch("builtins.print")):
            with (patch.dict("os.environ", {"GITHUB_RUN_ATTEMPT": "2", "ROUTERAI_API_KEY": "fixture"}),
                  self.assertRaisesRegex(Blocked, "repeated_workflow_attempt_disabled")):
                main()
            build.assert_not_called()
            with patch.dict("os.environ", {"GITHUB_RUN_ATTEMPT": "2", "ROUTERAI_API_KEY": ""}):
                main()
            build.assert_called_once()

    def test_the_catalogue_is_stored_privately_and_keeps_the_topic_contract(self):
        rows = [{"title": "Почему Марс красный", "angle": "Железо окисляется.",
                 "sources": ["https://science.nasa.gov/solar-system/mars/"], "photos": 4}]

        class Store:
            def __init__(self):
                self.data = {}
                self.reads = []
            def read(self, name):
                self.reads.append(name)
                return self.data.get(name), None
            def write(self, name, payload, rev):
                self.data[name] = payload

        store = Store()
        report = store_catalogue(store, rows)
        self.assertEqual(report, {"written": 1, "changed": True})
        # The catalogue never lands in the public repository.
        self.assertEqual(store.reads, ["sources/science.json"])
        written = json.loads(store.data["sources/science.json"])
        self.assertEqual(set(written[0]), {"title", "angle", "sources"})
        self.assertEqual(written[0]["title"], "Почему Марс красный")
        # Writing the same topics again is not a change.
        self.assertEqual(store_catalogue(store, rows), {"written": 1, "changed": False})
        with self.assertRaises(ValueError):
            store_catalogue(store, [])

    def test_page_text_is_extracted_and_unescaped(self):
        html = page("Facts About Earth", "Earth&#039;s only inhabited planet.")
        self.assertEqual(page_title(html.decode()), "Facts About Earth")
        self.assertEqual(page_description(html.decode()), "Earth's only inhabited planet.")
        self.assertEqual(clean_text("a  b\n c &amp; d"), "a b c & d")

    def test_the_digest_changes_with_the_topics(self):
        first = [{"title": "A", "sources": ["https://x/"]}]
        self.assertEqual(catalogue_digest(first), catalogue_digest([{"title": "A", "sources": ["https://x/"]}]))
        self.assertNotEqual(catalogue_digest(first), catalogue_digest([{"title": "B", "sources": ["https://x/"]}]))


if __name__ == "__main__":
    unittest.main()
