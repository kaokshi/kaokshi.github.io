"""Offline fixtures for privately registering and retrieving archive footage."""
import json
import subprocess
from random import Random
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from src.editorial_cinema import fetch_still
from src.editorial_cinema_catalogue import refresh_catalogue
from src import editorial_cinema_catalogue as catalogue
from src.editorial_http import Blocked, ProviderError
from tests.test_editorial_zen_executor import Store


class ArchiveSourceRecoveryTests(unittest.TestCase):
    @staticmethod
    def binding(n):
        return {"film": {"value": f"http://www.wikidata.org/entity/Q{n}"},
                "video": {"value": f"Fixture{n}.webm"}, "title": {"value": f"Fixture {n}"},
                "release": {"value": "2024-01-02T00:00:00Z"}}

    @staticmethod
    def candidate(n):
        return f"Q{n}", f"Fixture{n}.webm", {"original_title": f"Fixture {n}", "year": 2024,
                                              "title": f"Fixture {n}"}

    @staticmethod
    def lookup(name):
        return {"asset_url": f"https://upload.wikimedia.org/{name}",
                "source_page": f"https://commons.wikimedia.org/wiki/File:{name}",
                "license": "Public domain"}

    @staticmethod
    def frames(data):
        return [(100 + n, str(n), data + bytes([n])) for n in range(12)]

    def extract_probes(self, hashes, *, stop_after=None, error=None):
        # Exercise the actual probe loop in the standard-library-only CI job.
        class Signature(int):
            def __sub__(self, other):
                return (self ^ other).bit_count()

            def __str__(self):
                return f"{self:016x}"

        def decode(raw):
            value = hashes[raw[0]]
            if value is None:
                raise ValueError("unreadable")
            return Signature(value), None

        self.assertEqual(len(hashes), 23)
        video = {"streams": [{"width": 960, "height": 540}], "format": {"duration": "300"}}
        probes = [SimpleNamespace(stdout=bytes([i])) for i in range(len(hashes))]
        if error is not None:
            probes[stop_after] = error
        run = Mock(side_effect=[SimpleNamespace(stdout=json.dumps(video).encode()), *probes])
        with (patch.dict("sys.modules", {"imagehash": SimpleNamespace(phash=lambda image: image)}),
              patch.object(catalogue, "decode_candidate", side_effect=decode) as decoder):
            try:
                return catalogue.video_frames(b"fixture", run=run)
            finally:
                self.assertEqual(run.call_count, 24 if error is None else stop_after + 2)
                self.assertEqual(decoder.call_count, 23 if error is None else stop_after)

    def test_late_probe_failure_keeps_a_complete_verified_prefix_without_retry(self):
        random = Random(401)
        independent = [random.getrandbits(64) for _ in range(23)]
        alternative = [0, 0x0F, 0x3F0] + independent[:20]
        for hashes, good, start in ((independent, 12, 0), (independent, 17, 0), (alternative, 13, 1)):
            with self.subTest(good=good):
                failure = subprocess.CalledProcessError(1, "ffmpeg", output=b"untrusted partial image")
                frames = self.extract_probes(hashes, stop_after=good, error=failure)
                self.assertEqual(frames, [(18 + 12 * i, f"{hashes[i]:016x}", bytes([i]))
                                          for i in range(start, good)])

    def test_short_or_duplicate_prefix_and_abnormal_termination_still_abort(self):
        random = Random(402)
        independent = [random.getrandbits(64) for _ in range(23)]
        for hashes, good, error in (
                (independent, 11, subprocess.CalledProcessError(1, "ffmpeg")),
                (independent[:11] + [None] * 12, 20, subprocess.CalledProcessError(1, "ffmpeg")),
                (independent[:11] + [independent[0] ^ 0x3F] * 12, 21, subprocess.CalledProcessError(1, "ffmpeg")),
                (independent, 16, subprocess.CalledProcessError(-9, "ffmpeg")),
                (independent, 16, subprocess.CalledProcessError(2, "ffmpeg")),
                (independent, 16, subprocess.TimeoutExpired("ffmpeg", 10))):
            with self.subTest(good=good, error=error), self.assertRaises(type(error)) as raised:
                self.extract_probes(hashes, stop_after=good, error=error)
            self.assertIs(raised.exception, error)

    def test_archive_rescues_twelve_compatible_frames_and_keeps_timestamp_hash_and_pixels_bound(self):
        random = Random(400)
        hashes = [0, 0x0F, 0x3F0] + [random.getrandbits(64) for _ in range(10)] + [None] * 10
        frames = self.extract_probes(hashes)
        self.assertEqual(frames, [(18 + 12 * i, f"{hashes[i]:016x}", bytes([i])) for i in range(1, 13)])
        store = Store()
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(12)], self.lookup)
        with patch.object(catalogue, "request", return_value=b"fixture") as fetch:
            result = refresh_catalogue(store, sources=(source,), extract=lambda _: frames, verify=Mock())
        fetch.assert_called_once()
        self.assertEqual(result, {"added": 1, "available": 1})
        rows = json.loads(store.data["sources/cinema.json"])["Q12"]["stills"]
        self.assertEqual([(r["timestamp_seconds"], r["perceptual_hash"], store.data[r["private_path"]])
                          for r in rows], frames)

    def test_archive_keeps_long_healthy_selection_and_never_uses_corrupt_or_duplicate_frames(self):
        random = Random(401)
        hashes = [random.getrandbits(64) for _ in range(23)]
        expected = [(18 + 12 * i, f"{value:016x}", bytes([i])) for i, value in enumerate(hashes)]
        self.assertEqual(self.extract_probes(hashes), expected)
        frames = self.extract_probes(hashes[:11] + [hashes[0] ^ 0x3F] * 6 + [None] * 6)
        self.assertEqual(frames, expected[:11])
        store = Store()
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(12)], self.lookup)
        with patch.object(catalogue, "request", return_value=b"fixture"):
            result = refresh_catalogue(store, sources=(source,), extract=lambda _: frames, verify=Mock())
        self.assertEqual(result, {"added": 0, "available": 0})
        self.assertEqual(store.data, {})

    def test_only_wikidata_entities_and_real_release_years_reach_archive_lookup(self):
        rows = [self.binding(11), {**self.binding(12), "film": {"value": "https://other.invalid/entity/Q12"}},
                {**self.binding(13), "film": {"type": "literal", "value": "http://www.wikidata.org/entity/Q13"}},
                {**self.binding(14), "film": {"value": "Q14"}},
                {**self.binding(15), "release": {"value": "2024-not-a-release"}},
                {**self.binding(16), "release": {"value": "2024-02-31T12:00:00Z"}},
                {**self.binding(18), "release": {"value": "2025-W01-1"}},
                {**self.binding(17), "film": {"type": "uri", "value": "https://www.wikidata.org/entity/Q17"},
                 "release": {"value": "2024"}}]
        data = json.dumps({"results": {"bindings": rows}}).encode()
        with patch.object(catalogue, "request", return_value=data):
            self.assertEqual(list(catalogue.film_links()), [self.candidate(11), self.candidate(17)])

    def test_partial_wikidata_rows_leave_both_healthy_films_available(self):
        first, second = self.binding(11), self.binding(12)
        second["ru"] = {"value": "Пример 12"}
        bad = [None, {}, {"film": {"value": None}}, {**first, "release": {"value": "invalid"}},
               {**first, "title": {"value": []}}, {**first, "video": {"value": None}}]
        rows = [first, *bad, second]
        store = Store()

        def feed(url, domains, **kwargs):
            if url.startswith(catalogue.QUERY):
                return json.dumps({"results": {"bindings": rows}}).encode()
            self.assertEqual(domains, (catalogue.UPLOAD,))
            return url.encode()

        source = ("commons_film", (catalogue.UPLOAD,), catalogue.film_links, self.lookup)
        verify = Mock()
        with patch.object(catalogue, "request", side_effect=feed) as fetch:
            result = refresh_catalogue(store, sources=(source,), extract=self.frames, verify=verify)
        self.assertEqual(result, {"added": 2, "available": 2})
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual([x.args[0] for x in verify.call_args_list], ["Q11", "Q12"])
        saved = json.loads(store.read("sources/cinema.json")[0])
        self.assertEqual(saved["Q12"]["title"], "Пример 12")
        self.assertEqual(saved["Q12"]["original_title"], "Fixture 12")
        self.assertEqual([len(x["stills"]) for x in saved.values()], [12, 12])

    def test_bad_lookup_and_interrupted_listing_do_not_hide_verified_results(self):
        store = Store()
        older = {"Q10": {"year": 1998, "title": "Historical", "stills": []}}
        store.data["sources/cinema.json"] = json.dumps(older).encode()

        def discover():
            yield self.candidate(10)
            yield None
            yield ("Q11", "bad", [])
            yield self.candidate(11)
            yield self.candidate(12)
            yield self.candidate(13)
            raise ValueError("provider interrupted")

        def lookup(name):
            if name == "Fixture11.webm":
                raise IndexError("missing imageinfo")
            return self.lookup(name)

        def verify(qid, *args):
            if qid == "Q12":
                raise Blocked("film_archive_identity_conflict")

        source = ("commons_film", (catalogue.UPLOAD,), discover, lookup)
        with patch.object(catalogue, "request", return_value=b"synthetic-video") as download:
            result = refresh_catalogue(store, sources=(source,), extract=self.frames, verify=verify)
        self.assertEqual(result, {"added": 1, "available": 1})
        self.assertEqual([x.args[0] for x in download.call_args_list],
                         ["https://upload.wikimedia.org/Fixture13.webm"])
        saved = json.loads(store.read("sources/cinema.json")[0])
        self.assertEqual(set(saved), {"Q10", "Q13"})
        self.assertEqual(saved["Q10"], older["Q10"])

    def test_identity_http_refusal_reaches_both_archive_loops_before_a_retry(self):
        # Exercise the actual Wikidata adapter, not an already classified exception.
        for code in (401, 402, 403, 429):
            def refuse(req, **kwargs):
                raise HTTPError(req.full_url, code, "refused", {}, None)

            store = Store()
            previous = b'{"Q201": {"year": 2024, "title": "Original"}}'
            store.data["sources/cinema.json"] = previous
            lookup = Mock(side_effect=self.lookup)
            alternate = Mock(side_effect=AssertionError("shared identity provider refused"))
            sources = (("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(n) for n in range(1, 81)], lookup),
                       ("internet_archive_film", ("archive.org",), alternate, self.lookup))
            with (self.subTest(code=code),
                  patch("src.movie_autonomous_research.urlopen", side_effect=refuse) as opened,
                  patch("time.sleep", side_effect=AssertionError("unexpected retry")),
                  patch.object(catalogue, "request", side_effect=AssertionError("video download"))):
                result = refresh_catalogue(store, sources=sources)
                self.assertEqual(result, {"added": 0, "available": 1})
                self.assertEqual(store.data, {"sources/cinema.json": previous})
                opened.assert_called_once()
                lookup.assert_called_once()
                alternate.assert_not_called()

    def test_identity_adapter_keeps_a_refusal_on_the_second_attempt_and_safe_error_codes(self):
        from src.movie_autonomous_research import WIKIDATA_API, WIKIPEDIA_API, fetch_json
        for endpoint in (WIKIDATA_API, WIKIPEDIA_API):
            for code, label in ((401, "authorization"), (402, "payment_required"),
                                (403, "forbidden"), (429, "quota_or_rate_limit")):
                refused = HTTPError(endpoint, code, "private response", {}, None)
                with (self.subTest(code=code, endpoint=endpoint),
                      patch("src.movie_autonomous_research.urlopen", side_effect=[OSError("temporary"), refused]) as read,
                      patch("time.sleep") as delay):
                    with self.assertRaises(ProviderError) as raised:
                        fetch_json(endpoint, {"action": "query"})
                    self.assertTrue(raised.exception.stop)
                    self.assertEqual(str(raised.exception), f"http_{code}_{label}")
                    self.assertEqual(read.call_count, 2)
                    self.assertEqual(read.call_args_list[0].args[0].full_url, read.call_args_list[1].args[0].full_url)
                    delay.assert_called_once_with(1)

    def test_temporary_server_failure_still_allows_one_retry_for_the_same_film(self):
        from io import BytesIO
        from src.movie_autonomous_research import WIKIDATA_API, fetch_json
        failure = HTTPError(WIKIDATA_API, 503, "temporary", {}, None)
        with (patch("src.movie_autonomous_research.urlopen", side_effect=[failure, BytesIO(b'{"ok": true}')]) as read,
              patch("time.sleep") as delay):
            self.assertEqual(fetch_json(WIKIDATA_API, {"action": "query"}), {"ok": True})
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args_list[0].args[0].full_url, read.call_args_list[1].args[0].full_url)
        delay.assert_called_once_with(1)

    def test_provider_stop_is_not_replayed_for_the_remaining_79_results(self):
        refused = Mock(side_effect=ProviderError("http_429_quota_or_rate_limit", stop=True))
        first = ("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(i) for i in range(1, 81)], refused)
        alternate = ("internet_archive_film", ("archive.org",), lambda: [self.candidate(81)],
                     lambda _: {"asset_url": "https://archive.org/download/fixture/movie.mp4",
                                "source_page": "https://archive.org/details/fixture"})
        with patch.object(catalogue, "request", return_value=b"video") as download:
            result = refresh_catalogue(Store(), sources=(first, alternate), extract=self.frames, verify=Mock())
        refused.assert_called_once()
        download.assert_called_once()
        self.assertEqual(download.call_args.args[1], ("archive.org",))
        self.assertEqual(result["added"], 1)

    def test_exact_duplicates_do_not_consume_more_lookups_and_the_list_is_bounded(self):
        same = self.candidate(12)
        items = [same, same, (same[0], same[1], {**same[2], "qid": "Q13"})]
        items.extend(self.candidate(i) for i in range(100, 200))
        lookup = Mock(return_value=None)
        source = ("commons_film", (catalogue.UPLOAD,), lambda: items, lookup)
        self.assertEqual(refresh_catalogue(Store(), sources=(source,))["added"], 0)
        self.assertEqual(lookup.call_count, catalogue.MAX_LINKS - 2)
        self.assertEqual(lookup.call_args_list[0].args[0], "Fixture12.webm")
        self.assertEqual(lookup.call_args_list[-1].args[0], "Fixture176.webm")

    def test_shared_verification_stop_does_not_authorize_another_archive_or_any_download(self):
        source = ("commons_film", (catalogue.UPLOAD,),
                  lambda: [self.candidate(11), self.candidate(12)], self.lookup)
        alternate = Mock(return_value=[])
        store = Store()
        with patch.object(catalogue, "archive_film_identity", side_effect=ProviderError("stop", stop=True)) as verify, \
                patch.object(catalogue, "request", side_effect=AssertionError("unverified download")):
            result = refresh_catalogue(store, sources=(source, ("other", (), alternate, self.lookup)))
        self.assertEqual(result["added"], 0)
        verify.assert_called_once()
        alternate.assert_not_called()
        self.assertEqual(store.data, {})

    def test_this_year_needs_a_calendar_day_before_archive_metadata_and_download(self):
        from datetime import date

        class Today(date):
            @classmethod
            def today(cls):
                return cls(2025, 6, 1)

        qid, name, identity = self.candidate(12)
        identity["year"] = 2025
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [(qid, name, identity)], self.lookup)
        for dates, ok in (([], False), (None, False), (["2025"], False), (["2025-02-29"], False),
                          (["2024-01-01"], False), (["2025-06-02"], False), (["2025-06-01"], True),
                          (["2025-06-02", "2025-05-01"], True)):
            store = Store()
            reply = {"film": {"years": [2025], "release_dates": dates}}
            with (self.subTest(dates=dates), patch("src.editorial_cinema.date", Today),
                  patch.object(catalogue, "archive_film_identity", return_value=reply),
                  patch.object(catalogue, "archive_source_record") as describe,
                  patch.object(catalogue, "request", return_value=b"synthetic-video") as download):
                result = refresh_catalogue(store, sources=(source,), extract=self.frames)
                self.assertEqual(result["added"], int(ok))
                self.assertEqual(describe.call_count, int(ok))
                self.assertEqual(download.call_count, int(ok))
                if not ok:
                    self.assertEqual(store.data, {})

    def test_real_year_gate_still_precedes_video_and_shared_store_writes(self):
        source = ("commons_film", (catalogue.UPLOAD,),
                  lambda: [self.candidate(11), self.candidate(12)], self.lookup)
        store = Store()
        with patch.object(catalogue, "archive_film_identity", side_effect=[
                {"film": {"years": [1998, 2024]}}, {"film": {"years": [2024]}}]), \
                patch.object(catalogue, "archive_source_record") as record, \
                patch.object(catalogue, "request", return_value=b"synthetic-video") as download:
            result = refresh_catalogue(store, sources=(source,), extract=self.frames)
        self.assertEqual(result["added"], 1)
        record.assert_called_once_with("https://commons.wikimedia.org/wiki/File:Fixture12.webm",
                                       expected_rights=(self.lookup("Fixture12.webm"),))
        download.assert_called_once()
        self.assertEqual(set(json.loads(store.data["sources/cinema.json"])), {"Q12"})
        self.assertFalse(any(key.startswith("sources/cinema/Q11/") for key in store.data))

    def test_a_shared_discovery_refusal_stops_both_archive_queries(self):
        store = Store()
        with patch.object(catalogue, "request", side_effect=ProviderError("quota", stop=True)) as fetch:
            self.assertEqual(refresh_catalogue(store), {"added": 0, "available": 0})
        fetch.assert_called_once()
        self.assertEqual(store.data, {})

    def test_late_catalogue_revision_conflict_is_not_silently_overwritten(self):
        from src.editorial_zen_cloud import Conflict

        store = Store()
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(12)], self.lookup)
        key = "sources/cinema.json"
        existing = {"Q10": {"year": 1998, "source_page": None}}
        store.data[key] = json.dumps(existing).encode()
        concurrent = json.dumps({**existing, "Q13": {"year": 2024}}).encode()

        def extract(raw):
            store.data[key] = concurrent
            return self.frames(raw)

        with patch.object(catalogue, "request", return_value=b"synthetic-video"):
            with self.assertRaises(Conflict):
                refresh_catalogue(store, sources=(source,), extract=extract, verify=Mock())
        self.assertEqual(store.data[key], concurrent)

    @staticmethod
    def commons_metadata(name="Fixture 12.webm", mime="video/webm"):
        from urllib.parse import quote
        component = quote(name.replace(" ", "_"), safe="")
        return {"ns": 6, "title": "File:" + name, "imageinfo": [{
            "mime": mime, "size": 5000,
            "url": "https://upload.wikimedia.org/wikipedia/commons/a/a1/" + component,
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:" + component,
            "extmetadata": {"LicenseShortName": {"value": "Public domain"}}}]}

    def test_changed_archive_metadata_or_rights_stop_before_video_and_writes(self):
        name = "Fixture12.webm"
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(12)], catalogue.commons_video)
        first = json.dumps({"query": {"pages": [self.commons_metadata(name)]}}).encode()
        for change in ("other", "restricted", "other_license", "different_original", "missing_url", "different_mime",
                       "oversized", "same"):
            page = self.commons_metadata(name)
            meta = page["imageinfo"][0]["extmetadata"]
            meta["ImageDescription"] = {"value": "Synthetic movie description for this test only."}
            info = page["imageinfo"][0]
            if change == "other":
                page["title"] = "File:Other.webm"
            if change == "different_original":
                info["url"] = info["url"].replace("/a/a1/", "/e/e7/")
            if change == "missing_url":
                del info["url"]
            if change == "different_mime":
                info["mime"] = "video/mp4"
            if change == "oversized":
                info["size"] = catalogue.MAX_VIDEO_BYTES + 1
            if change == "restricted":
                meta["Restrictions"] = {"value": "Restricted"}
            if change == "other_license":
                # Both licences are supported, but not interchangeable between checks.
                meta["LicenseShortName"] = {"value": "CC0-1.0"}
                meta["LicenseUrl"] = {"value": "https://creativecommons.org/publicdomain/zero/1.0/"}
            second = json.dumps({"query": {"pages": [page]}}).encode()
            store = Store()
            with (self.subTest(change=change),
                  patch.object(catalogue, "archive_film_identity", return_value={"film": {"years": [2024]}}),
                  patch.object(catalogue, "request", side_effect=[first, b"synthetic-video"]) as lookup,
                  patch("src.editorial_cinema.request", return_value=second) as describe):
                result = refresh_catalogue(store, sources=(source,), extract=self.frames)
                self.assertEqual(result["added"], int(change == "same"))
                self.assertEqual(lookup.call_count, 2 if change == "same" else 1)
                describe.assert_called_once()
                self.assertIn("iiprop=url%7Csize%7Cmime%7Cextmetadata", describe.call_args.args[0])
                if change != "same":
                    self.assertEqual(store.data, {})

    @staticmethod
    def archive_item(*files):
        return {"metadata": {"identifier": "fixture", "title": "Fixture", "mediatype": "movies",
                             "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
                             "description": "A complete synthetic film description."},
                "files": [{"name": "Full Film.mp4", "size": "1200"}, *files]}

    def test_pick_available_movie_not_split_private_or_malformed_neighbours(self):
        for name in ("Film-part-1.mp4", "Film_part_2.mp4", "Film.Part.01.mp4", "Film_part_1_720p.mp4",
                     "Film part 11.mp4", "Film trailer.mp4", "Film preview.mp4"):
            row = self.archive_item({"name": name, "size": "3500"},
                                    {"name": "Different.mp4", "private": "true", "size": 7000},
                                    {"name": "Oversized.mp4", "size": "9" * 5000})
            with self.subTest(name=name), patch.object(catalogue, "request", return_value=json.dumps(row).encode()) as get:
                result = catalogue.internet_archive_video("fixture")
                self.assertEqual(result["asset_url"], "https://archive.org/download/fixture/Full%20Film.mp4")
                get.assert_called_once()

    def test_conflicting_entries_do_not_allow_the_same_file_regardless_of_order(self):
        for extra in ({"size": "1550"}, {"private": True}, {"private": "unknown"}, {"size": "invalid"}):
            row = self.archive_item({"name": "Full Film.mp4", "size": "1200", **extra})
            for order in range(2):
                row["files"].reverse()
                with self.subTest(extra=extra, order=order), patch.object(catalogue, "request",
                        return_value=json.dumps(row).encode()):
                    self.assertIsNone(catalogue.internet_archive_video("fixture"))

    def test_access_or_file_change_between_checks_never_falls_through_to_download(self):
        source = ("internet_archive_film", ("archive.org",),
                  lambda: [("Q5", "fixture", {"original_title": "Fixture", "year": 2024})],
                  catalogue.internet_archive_video)
        first = json.dumps(self.archive_item()).encode()
        for change in ("private", "moved", "restricted", "dark", "missing", "same"):
            row = self.archive_item({"name": "Another.mp4", "size": "2200"})
            if change == "private":
                row["files"][0]["private"] = True
            if change == "moved":
                row["files"][0]["name"] = "Other.mp4"
            if change == "restricted":
                row["metadata"]["access-restricted-item"] = "true"
            if change == "dark":
                row["is_dark"] = True
            if change == "missing":
                del row["files"]
            store = Store()
            requests = [first, b"synthetic-video"] if change == "same" else [first]
            with (self.subTest(change=change),
                  patch.object(catalogue, "archive_film_identity", return_value={"film": {"years": [2024]}}),
                  patch.object(catalogue, "request", side_effect=requests) as lookup,
                  patch("src.editorial_cinema.request", return_value=json.dumps(row).encode()) as describe):
                result = refresh_catalogue(store, sources=(source,), extract=self.frames)
                self.assertEqual(result["added"], int(change == "same"))
                describe.assert_called_once()
                if change == "same":
                    self.assertEqual(lookup.call_args.args[0], "https://archive.org/download/fixture/Full%20Film.mp4")
                else:
                    lookup.assert_called_once()
                    self.assertEqual(store.data, {})

    def test_commons_accepts_the_bound_original_with_unicode_spaces_and_confirmed_licence(self):
        for name, mime in (("Фильм 12.webm", "video/webm"), ("Cinéma (2024).ogv", "application/ogg"),
                           ("春 の 日.ogv", "video/ogg"), ("Film_12.mp4", "video/mp4")):
            page = self.commons_metadata(name, mime)
            item = page["imageinfo"][0]
            for label, url in (("Public domain", ""), ("Public Domain", "https://creativecommons.org/publicdomain/mark/1.0/"),
                               ("CC0-1.0", "https://creativecommons.org/publicdomain/zero/1.0/")):
                item["extmetadata"] = {"LicenseShortName": {"value": label}, "LicenseUrl": {"value": url},
                                       "AttributionRequired": {"value": "False"}, "Restrictions": {"value": ""}}
                payload = json.dumps({"query": {"pages": [page]}}).encode()
                with self.subTest(name=name, label=label), patch.object(catalogue, "request", return_value=payload):
                    result = catalogue.commons_video(name)
                    self.assertEqual(result["asset_url"], item["url"])
                    self.assertEqual(result["source_page"], item["descriptionurl"])
                    self.assertEqual(result["license"], label)

    def test_conflicting_commons_video_or_rights_never_reach_identity_or_download(self):
        name = "Fixture 12.webm"
        original = self.commons_metadata()["imageinfo"][0]["url"]
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [("Q12", name, self.candidate(12)[2])],
                  catalogue.commons_video)
        for group, key, value in (
                ("page", "ns", 0), ("page", "title", "File:Other.webm"),
                ("item", "url", original.replace("Fixture_12", "Other")),
                ("item", "url", original.replace("/commons/", "/commons/thumb/")),
                ("item", "url", original.replace("Fixture_12", "Fixture_12_fragment")),
                ("item", "url", original.replace("https:", "http:")),
                ("item", "descriptionurl", "https://commons.wikimedia.org/wiki/File:Other.webm"),
                ("item", "mime", "video/mp4"), ("item", "size", True),
                ("item", "size", catalogue.MAX_VIDEO_BYTES + 1),
                ("metadata", "LicenseUrl", {"value": "https://creativecommons.org/licenses/by/4.0/"}),
                ("metadata", "Restrictions", {"value": "restricted"}),
                ("metadata", "AttributionRequired", {"value": "true"}),
                ("metadata", "Restrictions", None), ("metadata", "LicenseShortName", {"value": "CC0-1.0"})):
            page = self.commons_metadata()
            item = page["imageinfo"][0]
            {"page": page, "item": item, "metadata": item["extmetadata"]}[group][key] = value
            payload = json.dumps({"query": {"pages": [page]}}).encode()
            verify = Mock(side_effect=AssertionError("unbound source"))
            store = Store()
            with (self.subTest(group=group, key=key, value=value),
                  patch.object(catalogue, "request", return_value=payload) as request):
                result = refresh_catalogue(store, sources=(source,), extract=self.frames, verify=verify)
                self.assertEqual(result, {"added": 0, "available": 0})
                request.assert_called_once()
                verify.assert_not_called()
                self.assertFalse(store.data)

    def test_ambiguous_commons_replies_and_partial_files_are_not_silently_selected(self):
        page = self.commons_metadata()
        for pages in ([page, page], [dict(page, imageinfo=page["imageinfo"] * 2)], [None], []):
            payload = json.dumps({"query": {"pages": pages}}).encode()
            with patch.object(catalogue, "request", return_value=payload):
                self.assertIsNone(catalogue.commons_video("Fixture 12.webm"))
        with patch.object(catalogue, "request", side_effect=AssertionError("partial file lookup")):
            for name in ("Trailer.webm", "Film excerpt.ogv", "Fixture fragment.mp4", "Fixture_part_1.webm"):
                self.assertIsNone(catalogue.commons_video(name))

    def test_synthetic_archive_metadata_keeps_the_eligible_file_after_broken_entries(self):
        meta = {"metadata": {"identifier": "fixture", "mediatype": "movies",
                            "licenseurl": "https://creativecommons.org/publicdomain/zero/1.0/"},
                "files": [None, {"name": {}}, {"name": "Trailer.mp4", "size": "15000"},
                          {"name": "Fixture.mp4", "size": "11000"}]}
        with patch.object(catalogue, "request", return_value=json.dumps(meta).encode()):
            result = catalogue.internet_archive_video("fixture")
        self.assertEqual(result["asset_url"], "https://archive.org/download/fixture/Fixture.mp4")

    def test_private_catalogue_or_storage_failure_is_not_treated_as_an_empty_provider(self):
        store = Store()
        key = "sources/cinema.json"
        source = ("commons_film", (catalogue.UPLOAD,), lambda: [self.candidate(12)], self.lookup)
        with patch.object(catalogue, "request", return_value=b"video") as download:
            for raw in (b"", b"[]", b'{"Q10":null}', b'{"Q11":{"year":2024,"source_page":[]}}', b"invalid",
                        b'{"Q10":{"year":2024,"qid":"Q12"}}', b'{"Q10":{"year":2024,"film_id":"Q12"}}',
                        b'{"Q10":null,"Q10":{"year":2024}}', b'{"Q10":{"year":2023,"year":2024}}'):
                store.data[key] = raw
                with self.assertRaisesRegex(Blocked, "cinema_source_registry_invalid"):
                    refresh_catalogue(store, sources=(source,), extract=self.frames, verify=Mock())
                self.assertEqual(store.data, {key: raw})
            download.assert_not_called()
            store.data[key] = b"{}"
            with patch.object(store, "immutable", side_effect=OSError("storage failure")):
                with self.assertRaisesRegex(OSError, "storage failure"):
                    refresh_catalogue(store, sources=(source,), extract=self.frames, verify=Mock())
            self.assertEqual(store.data, {key: b"{}"})


class CatalogueTests(unittest.TestCase):
    def test_catalogue_saves_hashed_assets_and_reuses_existing_entry(self):
        store = Store()
        store.write("sources/cinema.json", json.dumps({f"Q{n}": {"year": 1998} for n in range(10, 14)}).encode(), None)
        qid = "Q555"
        film = {"qid": qid, "original_title": "Fixture", "title": "Fixture", "year": 1999}
        origin = {"asset_url": "https://upload.wikimedia.org/a.webm",
                  "source_page": "https://commons.wikimedia.org/wiki/File:A.webm", "license": "Public domain"}
        candidates = [("Q554", "Old.webm", {**film, "year": 1998}), (qid, "A.webm", film)]
        frames = [(100 + n, hex(n)[2:], bytes([n])) for n in range(12)]
        with patch("src.editorial_cinema_catalogue.request", return_value=b"video") as download:
            for count in (1, 0):
                result = refresh_catalogue(store, sources=(("commons_film", ("upload.wikimedia.org",),
                                                            lambda: candidates, lambda _: origin),),
                                           extract=lambda _: frames, verify=lambda *_: None)
                self.assertEqual(result, {"added": count, "available": 1})
            download.assert_called_once()
        raw, _ = store.read("sources/cinema.json")
        still = json.loads(raw)[qid]["stills"][0]
        self.assertEqual(fetch_still(still, film, private_read=lambda path: store.read(path)[0])[0], b"\x00")
        with self.assertRaisesRegex(Blocked, "film_still_private_path_invalid"):
            fetch_still({**still, "private_path": "ledger.sqlite"}, film, private_read=lambda _: b"\x00")
        with self.assertRaisesRegex(Blocked, "film_still_sha_mismatch"):
            fetch_still(still, film, private_read=lambda _: b"different")

    def test_cascade_continues_when_primary_provider_has_no_available_entries(self):
        store = Store()
        fallback = ("internet_archive_film", ("archive.org",),
                    lambda: [("Q5", "fixture", {"original_title": "Fixture", "year": 2025})],
                    lambda _: {"asset_url": "https://archive.org/download/fixture/example.mp4",
                               "source_page": "https://archive.org/details/fixture"})
        primary = ("commons_film", ("upload.wikimedia.org",), lambda: [], lambda _: None)
        with patch("src.editorial_cinema_catalogue.request", return_value=b"video") as download:
            result = refresh_catalogue(store, sources=(primary, fallback), verify=lambda *_: None,
                                       extract=lambda _: [(30 + n, str(n), bytes([n])) for n in range(12)])
        self.assertEqual(result["added"], 1)
        self.assertEqual(download.call_args.args[1], ("archive.org",))
        record = json.loads(store.read("sources/cinema.json")[0])["Q5"]
        self.assertEqual(record["stills"][0]["source_type"], "internet_archive_film")
