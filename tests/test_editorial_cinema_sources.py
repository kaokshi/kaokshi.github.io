"""Offline public API fixtures and the real pre-plan hand-off. No external calls."""
from functools import lru_cache
import io
import json
from pathlib import Path
import random
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from src.editorial_cinema import CinemaAssets, SEARCHLIGHT_MEDIA_ROOT, fetch_still, has_usable_stills, registered_stills
from src.editorial_cinema_catalogue import refresh_catalogue
from src.editorial_cinema_press import parse_gallery
from src.editorial_cinema_sources import MAX_CANDIDATES, commons_stills, merge_library, wikidata_candidates
from src.editorial_http import Blocked, ProviderError
from src.editorial_images import decode_candidate
from src.editorial_length import length_policy
from src.editorial_memory import digest
from src.editorial_routerai_two_articles import evaluate_channel, UnsafeToTest
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_executor import Session
from tests.test_editorial_zen_executor import Store


@lru_cache(maxsize=32)
def jpg(seed, width=840, height=520):
    raw = io.BytesIO()
    image = Image.frombytes("L", (32, 24), random.Random(seed).randbytes(32 * 24))
    image.resize((width, height)).convert("RGB").save(raw, "JPEG")
    return raw.getvalue()


def film(qid, title, year):
    return {"qid": qid, "original_title": title, "title": title, "year": year, "stills": []}


ONE = film("Q60000001", "Test fixture Alpha", 2024)
TWO = film("Q60000002", "Synthetic Beta", 2025)


def private_entry(item):
    result = {**item, "stills": []}
    files = {}
    for i in range(7):
        raw = jpg(i)
        sha = digest(raw)
        path = f"sources/cinema/{item['qid']}/{sha}.jpg"
        files[path] = raw
        result["stills"].append({"qid": item["qid"], "year": item["year"],
            "original_title": item["original_title"], "sha256": sha, "private_path": path,
            "source_type": "licensed_still", "asset_kind": "film_still", "scene": f"Scene number {i}",
            "source_page": "https://independent.example/collection", "license": "Synthetic grant",
            "asset_url": f"https://independent.example/record/{i}", "attribution": "Fixture archive",
            "license_url": "https://independent.example/terms", "permitted_use": "dzen_editorial",
            "valid_through": "2099-12-31"})
    return result, files


def page(item, n, *, description=None, license_name="CC BY 4.0"):
    title = item["original_title"]
    metadata = {"LicenseShortName": license_name, "LicenseUrl": "https://creativecommons.org/licenses/by/4.0/",
                "Artist": "Fixture", "ImageDescription": description or f"Film still from {title} ({item['year']})"}
    return {"ns": 6, "title": f"File:example{n}.jpg", "imageinfo": [{
        "url": f"https://upload.wikimedia.org/{item['qid']}/{n}.jpg",
        "descriptionurl": f"https://commons.wikimedia.org/wiki/File:example{n}.jpg",
        "extmetadata": {key: {"value": value} for key, value in metadata.items()}}]}


def api(url, domains, **kwargs):
    parsed = urlsplit(url)
    if parsed.hostname == "commons.wikimedia.org":
        query = parse_qs(parsed.query)["gsrsearch"][0]
        item = next(item for item in (ONE, TWO) if query == f"haswbstatement:P180={item['qid']} filetype:bitmap")
        pages = [page(item, i) for i in range(7)] + [
            page(item, 7, description=f"Poster: film still from {item['title']} ({item['year']})"),
            page(item, 8, description=f"Film still from {item['title']} (1999)"),
            page(item, 9, license_name="All rights reserved"),
            page(item, 10, description="Film still from Incorrect Remake (2025)"),
            page(item, 11, description=f"Premiere of {item['title']} ({item['year']})")]
        return json.dumps({"query": {"pages": dict(enumerate(pages))}}).encode()
    if parsed.hostname == "upload.wikimedia.org":
        n = int(parsed.path.rsplit("/", 1)[1][:-4])
        assert n < 7, "unqualified photo fetched"
        return jpg(n + (10 if TWO["qid"] in url else 0))
    raise AssertionError("unexpected upstream")


def executor(store, instructions=""):
    core = CloudCore(store)
    core.access(lambda c: c.submit({"id": "test", "mode": "autonomous", "plan": {
        "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": instructions}}), change=True)
    return Session(core, "test/cinema/1")


class ReachedPlan(Exception):
    pass


def plan(session, spend, titles=()):
    with length_policy("v3"):
        evaluate_channel("cinema", spend, session.evidence, {"articles": {}}, None, Path("."),
                         [], (list(titles), []), None, checkpoints=session)


class CinemaSourcesTest(unittest.TestCase):
    def test_repeated_outages_do_not_freeze_a_catalogue_with_only_archived_films(self):
        store = Store()
        entry, files = private_entry(ONE)
        store.data.update(files)
        key = "sources/cinema-library.json"
        store.data[key] = json.dumps({ONE["qid"]: entry}).encode()
        history = [f"{ONE['original_title']} ({ONE['year']})"]
        executor(store).save("inputs/cinema-plan-titles.json", json.dumps(history).encode())
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with patch("src.editorial_cinema_sources.request", side_effect=Blocked("fixture outage")):
            for _ in range(2):
                with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                    plan(executor(store), spend, history)
            spend.chat.assert_not_called()
            pending = executor(store)
            self.assertIsNone(pending.read("inputs/cinema-sources.json"))
            self.assertIsNone(pending.read("inputs/cinema-sources-refreshed.json"))
            recovered, extra = private_entry(TWO)
            store.data.update(extra)
            store.data[key] = json.dumps({ONE["qid"]: entry, TWO["qid"]: recovered}).encode()
            with self.assertRaises(ReachedPlan):
                plan(executor(store), spend, history)
        spend.chat.assert_called_once()
        self.assertIn(TWO["qid"], spend.chat.call_args.args[3])
        self.assertNotIn(ONE["qid"], spend.chat.call_args.args[3])

    def test_fresh_plan_omits_a_film_claimed_since_the_history_snapshot(self):
        store = Store()
        library = {}
        for film_row in (ONE, TWO):
            library[film_row["qid"]], files = private_entry(film_row)
            store.data.update(files)
        store.data["sources/cinema-library.json"] = json.dumps(library).encode()
        session = executor(store)
        session.save("inputs/cinema-plan-titles.json", b"[]")

        def claim(core):
            core.submit({"id": "other", "mode": "autonomous", "plan": {
                "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}})
            core.register_title("other/cinema/1", "cinema", f"{ONE['original_title']} ({ONE['year']})")

        session.core.access(claim, change=True)
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
            with self.assertRaises(ReachedPlan):
                plan(session, spend)
        self.assertNotIn(ONE["qid"], spend.chat.call_args.args[3])
        self.assertIn(TWO["qid"], spend.chat.call_args.args[3])

    def test_paid_replays_never_change_candidates_or_rebuild_a_missing_snapshot(self):
        from src.editorial_zen_core import CoreBlocked

        entry, _ = private_entry(ONE)
        frozen = json.dumps({ONE["qid"]: entry}).encode()
        for suffix in (".json", ".generation.json", ".claudy-before.json"):
            with self.subTest(suffix=suffix):
                store = Store()
                session = executor(store)
                session.save("requests/plan" + suffix, b"{}")
                session.save("inputs/cinema-plan-titles.json", json.dumps([
                    f"{ONE['original_title']} ({ONE['year']})"]).encode())
                with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
                    with self.assertRaisesRegex(CoreBlocked, "cinema_paid_plan_snapshot_missing"):
                        session.cinema_registry()
                    session.save("inputs/cinema-sources.json", frozen)
                    self.assertEqual(session.cinema_registry(), json.loads(frozen))
                    self.assertEqual(session.read("inputs/cinema-sources.json"), frozen)
                    self.assertIsNone(session.read("inputs/cinema-sources-refreshed.json"))

    def test_unavailable_optional_library_is_not_a_source_of_verified_images(self):
        store = Store()
        store.data["sources/cinema-library.json"] = b"{"
        spend = Mock(image_price=0)
        session = executor(store)
        with patch("src.editorial_cinema_sources.request", side_effect=Blocked("fixture outage")):
            with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                plan(session, spend)
        self.assertIsNone(session.read("inputs/cinema-sources.json"))
        spend.chat.assert_not_called()

    def test_optional_library_failure_does_not_discard_a_complete_independent_kit(self):
        entry, files = private_entry(ONE)
        for malformed in (b"{", b"[]", b"null"):
            with self.subTest(malformed=malformed):
                store = Store()
                store.data.update(files)
                store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: entry}).encode()
                store.data["sources/cinema-library.json"] = malformed
                with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
                    rows = executor(store).cinema_registry()
                self.assertEqual(list(rows), [ONE["qid"]])
                self.assertEqual(len(rows[ONE["qid"]]["stills"]), 7)
                self.assertEqual(store.data["sources/cinema-library.json"], malformed)

    def test_one_unknown_source_type_does_not_drop_seven_valid_stills(self):
        entry, files = private_entry(ONE)
        entry["stills"].insert(0, {**entry["stills"][0], "source_type": []})
        store = Store()
        store.data.update(files)
        store.data["sources/cinema-library.json"] = json.dumps({ONE["qid"]: entry}).encode()
        with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
            result = executor(store).cinema_registry()
        self.assertEqual(len(result[ONE["qid"]]["stills"]), 7)

    def test_failed_or_repeated_downloads_consume_a_bounded_url_budget(self):
        for repeated in (True, False):
            attempts = []

            def transport(url, *args, **kwargs):
                if urlsplit(url).hostname == "commons.wikimedia.org":
                    pages = {i: page(ONE, 0 if repeated else i) for i in range(24)}
                    return json.dumps({"query": {"pages": pages}}).encode()
                attempts.append(url)
                return b"not a JPEG"

            self.assertEqual(list(commons_stills(ONE, transport)), [])
            with self.subTest(repeated=repeated):
                self.assertEqual(len(attempts), 1 if repeated else MAX_CANDIDATES)
                self.assertEqual(len(attempts), len(set(attempts)))

    def test_one_malformed_entity_does_not_erase_a_verified_film_in_the_same_batch(self):
        def statement(value):
            return {"mainsnak": {"datavalue": {"value": value}}}

        item = {"id": TWO["qid"], "labels": {"en": {"value": TWO["title"]}},
                "claims": {"P31": [statement({"id": "Q11424"})],
                           "P577": [statement({"precision": 11, "time": "+2025-02-01T00:00:00Z"})]}}
        for broken in (None, {"id": ONE["qid"], "claims": {"P31": [None]}}):
            raw = json.dumps({"entities": {ONE["qid"]: broken, TWO["qid"]: item}}).encode()
            with self.subTest(broken=broken):
                matches = wikidata_candidates([ONE["qid"], TWO["qid"]], Mock(return_value=raw))
                self.assertEqual(set(matches), {TWO["qid"]})

    def test_brain_receives_two_verified_films_from_separate_qid_queries_and_reuses_paid_snapshot(self):
        store = Store()
        store.data["sources/cinema.json"] = json.dumps({row["qid"]: row for row in (ONE, TWO)}).encode()
        session = executor(store)
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with patch("src.editorial_cinema_sources.request", side_effect=api) as request:
            with self.assertRaises(ReachedPlan):
                plan(session, spend)
            self.assertEqual(request.call_count, 16)
        spend.chat.assert_called_once()
        prompt = spend.chat.call_args.args[3]
        for item in (ONE, TWO):
            self.assertIn(item["qid"], prompt)
            self.assertIn(item["title"], prompt)
        self.assertNotIn("upload.wikimedia.org", prompt)
        session.save("requests/plan.generation.json", b"{}")
        del store.data["sources/cinema.json"]
        with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("paid replay")):
            snapshot = session.cinema_registry()
        for item in (ONE, TWO):
            self.assertEqual(len(snapshot[item["qid"]]["stills"]), 7)
            self.assertTrue(has_usable_stills(item, snapshot, private_read=lambda p: store.read(p)[0]))

    def test_no_purchase_or_model_call_on_duplicate_images_or_outage(self):
        store = Store()
        store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE}).encode()
        session = executor(store)
        def duplicate(url, *args, **kwargs):
            if urlsplit(url).hostname == "query.wikidata.org":
                return b'{"results":{"bindings":[]}}'
            if urlsplit(url).hostname == "www.wikidata.org":
                return b'{"entities":{}}'
            return jpg(0) if "upload.wikimedia.org" in url else api(url, *args, **kwargs)
        for transport in (duplicate, Blocked("http_429_quota_or_rate_limit")):
            spend = Mock(image_price=0)
            with patch("src.editorial_cinema_sources.request", side_effect=transport):
                with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                    plan(session, spend)
            spend.chat.assert_not_called()
            self.assertIsNone(session.read("inputs/cinema-sources.json"))
            self.assertFalse(any(k.startswith("sources/cinema/") for k in store.data))

    def test_private_kit_requires_exact_title_year_permission_and_bytes_no_remote_fetch(self):
        store = Store()
        entry, files = private_entry(ONE)
        store.data.update(files)
        store.data["sources/cinema-library.json"] = json.dumps({ONE["qid"]: entry}).encode()
        session = executor(store)
        with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
            self.assertIn(ONE["qid"], session.cinema_registry())
        valid = entry["stills"][0]
        for attrs in ({"qid": TWO["qid"]}, {"year": 2001}, {"asset_kind": "poster"},
                      {"scene": "On the set"}, {"permitted_use": "noncommercial"},
                      {"asset_url": "https://example.org/still?temporary=1"},
                      {"valid_through": "2001-01-01"}, {"attribution": ""}, {"private_path": "other"}):
            row = {**valid, **attrs}
            self.assertEqual(registered_stills(ONE, {ONE["qid"]: {"stills": [row]}}), [])
            with self.assertRaises(Blocked):
                fetch_still(row, ONE, private_read=files.get)
        with self.assertRaisesRegex(Blocked, "sha_mismatch"):
            fetch_still(valid, ONE, private_read=lambda _: b"changed")
        registry = {ONE["qid"]: {**ONE, "year": 2011}}
        merge_library(registry, store.data["sources/cinema-library.json"])
        self.assertEqual(registry[ONE["qid"]]["stills"], [])

    def test_qid_resolves_original_release_and_only_requests_identifiers(self):
        def statement(value):
            return {"mainsnak": {"datavalue": {"value": value}}}
        entity = {"id": ONE["qid"], "labels": {"en": {"value": ONE["title"]}},
                  "claims": {"P31": [statement({"id": "Q11424"})],
                             "P577": [statement({"precision": 11, "time": f"+{y}-06-01T00:00:00Z"})
                                      for y in (2025, 2024)]}}
        response = json.dumps({"entities": {ONE["qid"]: entity}}).encode()
        fetch = Mock(return_value=response)
        matches = wikidata_candidates([ONE["qid"], "not-an-id", ONE["qid"]], fetch)
        self.assertEqual(matches[ONE["qid"]]["year"], 2024)
        self.assertEqual(parse_qs(urlsplit(fetch.call_args.args[0]).query)["ids"], [ONE["qid"]])
        store = Store()
        session = executor(store, "Private directions " + ONE["qid"])
        def transport(url, *args, **kwargs):
            self.assertNotIn("Private", url)
            return response if urlsplit(url).hostname == "www.wikidata.org" else api(url, *args, **kwargs)
        with patch("src.editorial_cinema_sources.request", side_effect=transport):
            self.assertIn(ONE["qid"], session.cinema_registry())

    def test_exhausted_catalogue_uses_bounded_recent_release_transport(self):
        store = Store()
        session = executor(store)
        with patch("src.editorial_cinema_sources.request", side_effect=Blocked("unavailable")) as transport:
            self.assertEqual(session.cinema_registry(), {})
            self.assertEqual([urlsplit(call.args[0]).hostname for call in transport.call_args_list],
                             ["query.wikidata.org", "www.wikidata.org"])
            self.assertTrue(all(call.kwargs["timeout"] <= 12 for call in transport.call_args_list))

    def test_stalled_catalogue_reserves_one_of_three_slots_for_an_unused_fallback(self):
        for archived in (False, True):
            with self.subTest(archived=archived):
                store = Store()
                history = []
                if archived:
                    # An archive film needn't have a matching entry in the new ledger.
                    entry, files = private_entry(ONE)
                    store.data.update(files)
                    store.data["sources/cinema-library.json"] = json.dumps({ONE["qid"]: entry}).encode()
                    history = [f"{ONE['original_title']} ({ONE['year']})"]
                else:
                    stale = {f"Q6000200{i}": film(f"Q6000200{i}", f"Fixture missing {i}", 2025)
                             for i in range(3)}
                    store.data["sources/cinema.json"] = json.dumps(stale).encode()
                session = executor(store)
                session.save("inputs/cinema-plan-titles.json", json.dumps(history).encode())
                queries = []

                def fetch(url, *args, **kwargs):
                    if urlsplit(url).hostname == "commons.wikimedia.org":
                        query = parse_qs(urlsplit(url).query)["gsrsearch"][0]
                        queries.append(query)
                        if TWO["qid"] not in query:
                            return b'{"query":{"pages":{}}}'
                    return api(url, *args, **kwargs)

                spend = Mock(image_price=0)
                spend.chat.side_effect = ReachedPlan()
                press = [TWO["qid"]] if archived else []
                fresh = [] if archived else [{"qid": TWO["qid"]}]
                with patch("src.editorial_cinema_sources.registered_press_ids", return_value=press), \
                     patch("src.editorial_cinema_sources.recent_releases", return_value={"films": fresh}), \
                     patch("src.editorial_cinema_sources.wikidata_candidates",
                           side_effect=lambda ids, _: {TWO["qid"]: {**TWO, "stills": []}}
                           if TWO["qid"] in ids else {}), \
                     patch("src.editorial_cinema_sources.request", side_effect=fetch):
                    with self.assertRaises(ReachedPlan):
                        plan(session, spend, history)
                self.assertEqual(len(queries), 1 if archived else 3)
                self.assertEqual(len(set(queries)), len(queries))
                prompt = spend.chat.call_args.args[3]
                self.assertIn(TWO["qid"], prompt)
                self.assertNotIn(ONE["qid"], prompt)
                self.assertNotIn("Q6000200", prompt)
                spend.chat.assert_called_once()

    def test_throttled_origin_is_not_requested_again_in_the_same_search(self):
        store = Store()
        store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE, TWO["qid"]: TWO}).encode()
        # Explicit IDs prevent broadening this failure to unrelated films.
        session = executor(store, ONE["qid"] + " " + TWO["qid"])
        attempts = []

        def limited(url, *args, **kwargs):
            if urlsplit(url).hostname == "upload.wikimedia.org":
                attempts.append(url)
                raise ProviderError("http_429_quota_or_rate_limit", stop=True)
            return api(url, *args, **kwargs)
        spend = Mock(image_price=0)
        with patch("src.editorial_cinema_sources.request", side_effect=limited):
            with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                plan(session, spend)
        self.assertEqual(len(attempts), 1)
        spend.chat.assert_not_called()
        self.assertIsNone(session.read("inputs/cinema-sources.json"))

    def test_press_kit_fallback_reaches_planner_once_per_image_and_never_persists_press_bytes(self):
        from src.editorial_routerai_two_articles import cached_still
        from collections import Counter
        source = "https://press.searchlightpictures.com/test-film"
        root = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/"
        qid, title = TWO["qid"], TWO["original_title"]
        config = {qid: {"original_title": title, "year": TWO["year"], "urls": [source]}}
        slides = "".join(
            f'<img src="{root}{i}.jpg"><div class="swiper-lazy-preloader"></div></div>'
            f'<div class="caption swiper-no-swiping">Fixture in {title}. © {TWO["year"]}</div>'
            for i in range(30))
        requested = Counter()
        def transport(url, *_, **kwargs):
            requested[url] += 1
            if urlsplit(url).hostname == "query.wikidata.org":
                return b'{"results":{"bindings":[]}}'
            if urlsplit(url).hostname == "www.wikidata.org":
                self.assertEqual(parse_qs(urlsplit(url).query)["ids"], [qid])
                def claim(value):
                    return {"mainsnak": {"datavalue": {"value": value}}}
                return json.dumps({"entities": {qid: {"id": qid, "labels": {"en": {"value": title}},
                    "claims": {"P31": [claim({"id": "Q11424"})], "P577": [
                        claim({"precision": 11, "time": "+2025-01-15T00:00:00Z"})]}}}}).encode()
            if url == source:
                return slides.encode()
            self.assertTrue(url.startswith(root))
            number = int(url[len(root):-4])
            if number == 0:
                raise Blocked("oversize_response")
            return jpg(number)

        store = Store()
        store.data["sources/cinema.json"] = b"{}"
        session = executor(store)
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with patch("src.editorial_cinema._REVIEW_SOURCES") as kits, \
             patch("src.editorial_cinema_sources.request", side_effect=transport):
            kits.read_bytes.return_value = json.dumps(config).encode()
            with self.assertRaises(ReachedPlan):
                plan(session, spend)
        self.assertIn(qid, spend.chat.call_args.args[3])
        self.assertEqual(sum(v for k, v in requested.items() if k.startswith(root)), 13)
        self.assertEqual(max(requested.values()), 1)
        self.assertFalse(any(k.startswith("sources/cinema/") for k in store.data))
        self.assertFalse(any(v.startswith(b"\xff\xd8") for v in store.data.values()))
        row = json.loads(session.read("inputs/cinema-sources.json"))[qid]["stills"][0]
        self.assertEqual(cached_still({}, TWO, row, session.shared_asset)[0], jpg(1))
        guard = Mock(return_value=b"changed")
        with self.assertRaisesRegex(Blocked, "sha_mismatch"):
            fetch_still({**row, "sha256": "a" * 64}, TWO, guard, private_read=session.shared_asset)
        guard.assert_called_once()
        with self.assertRaisesRegex(Blocked, "outside_gallery"):
            fetch_still({**row, "asset_url": root.replace("test-film/", "wrong/") + "1.jpg"},
                        TWO, guard, private_read=session.shared_asset)
        # Another session must independently obtain and reverify the source.
        again = CinemaAssets(lambda _: None)
        with self.assertRaisesRegex(Blocked, "sha_mismatch"):
            fetch_still(row, TWO, guard, private_read=again)
        self.assertEqual(guard.call_count, 2)

    def test_press_cache_evicts_by_bytes_and_refuses_a_false_digest(self):
        cache = CinemaAssets(lambda _: None)
        cache.MAX_BYTES = 5
        cache.remember("A", digest(b"aa"), b"aa")
        cache.remember("B", digest(b"bbbb"), b"bbbb")
        cache.remember("C", digest(b"z"), b"y")
        self.assertEqual(list(cache.press.values()), [b"bbbb"])

    def test_press_entries_count_and_dont_get_overwritten_by_the_archive(self):
        store = Store()
        origin = Mock()
        source = ("commons_film", (), lambda: [(ONE["qid"], "synthetic", ONE)], origin)
        with patch("src.editorial_cinema_press.press_films", return_value=[
                (ONE["qid"], ONE), (ONE["qid"], TWO), (TWO["qid"], TWO)]):
            result = refresh_catalogue(store, sources=(source,), press=True)
        self.assertEqual(result, {"added": 2, "available": 2})
        origin.assert_not_called()

    def test_press_gallery_rejects_mixed_years_and_non_scenes(self):
        html = "<h1>Test fixture Alpha</h1>" + "".join(
            f'<li data-id="{i}" aria-label="Slide: Scene © 2024"><img src="https://lumiere-a.akamaihd.net/v1/images/{i}.jpg" alt="Scene">'
            for i in range(7))
        self.assertEqual(len(parse_gallery(html)["stills"]), 7)
        for label in ("Scene © 2023", "Premiere", "on the set", "BTS", "TT", "Making of", "Trailer"):
            self.assertIsNone(parse_gallery(html.replace("Scene © 2024", label, 1)))

    def test_width_at_final_export_precedes_any_model(self):
        for size in ((699, 520), (720, 1800)):
            with self.assertRaisesRegex(ValueError, "image_too_narrow"):
                decode_candidate(jpg(4, *size))
        self.assertEqual(decode_candidate(jpg(4, 700, 500))[0].size, (700, 500))
