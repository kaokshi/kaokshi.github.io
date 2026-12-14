"""Offline public API fixtures and the real pre-plan hand-off. No external calls."""
from datetime import date
from functools import lru_cache
from itertools import combinations
import io
import json
from pathlib import Path
import random
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from src.editorial_cinema import (CinemaAssets, SEARCHLIGHT_MEDIA_ROOT, fetch_still, has_usable_stills,
                                  recent_releases, registered_stills)
from src.editorial_cinema_catalogue import refresh_catalogue
from src.editorial_cinema_press import parse_gallery, searchlight_stills
from src.editorial_cinema_sources import MAX_CANDIDATES, commons_stills, merge_library, wikidata_candidates
from src.editorial_http import Blocked, ProviderError
from src.editorial_images import decode_candidate
from src.editorial_length import length_policy
from src.editorial_memory import digest
from src.editorial_routerai_two_articles import evaluate_channel, UnsafeToTest
from src.editorial_zen_cloud import CloudCore
from src.editorial_zen_executor import Session
from tests.test_editorial_zen_executor import Store, cinema_snapshot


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


class CurrentReleasePlanTests(unittest.TestCase):
    def setUp(self):
        from datetime import date

        class Today(date):
            @classmethod
            def today(cls):
                return cls(2026, 6, 1)

        self.enterContext(patch("src.editorial_cinema.date", Today))
        self.enterContext(patch("src.editorial_cinema_sources.date", Today))
        self.movie = film("Q60000003", "Current Year Film", 2026)

    @staticmethod
    def response(item, day="2026-06-01", precision=11):
        def statement(value):
            return {"mainsnak": {"datavalue": {"value": value}}}

        entity = {"id": item["qid"], "labels": {"en": {"value": item["original_title"]}},
                  "claims": {"P31": [statement({"id": "Q11424"})],
                             "P577": [statement({"time": "+" + day + "T00:00:00Z", "precision": precision})]}}
        return json.dumps({"entities": {item["qid"]: entity}}).encode()

    def session(self, *, other=False, requested="", press=False):
        store = Store()
        entry, files = private_entry(self.movie)
        if press:
            entry["stills"] = [AlternativeStillSourceTests.press(row, str(i)) for i, row in enumerate(entry["stills"])]
        store.data.update(files)
        registry = {self.movie["qid"]: entry}
        if other:
            registry[ONE["qid"]], files = private_entry(ONE)
            store.data.update(files)
        store.data["sources/cinema.json"] = json.dumps(registry).encode()
        return executor(store, requested)

    def test_calendar_proof_precedes_press_download_and_payment_and_is_not_retried_as_discovery(self):
        for result in (self.response(self.movie, precision=9), self.response(self.movie, precision=10),
                       self.response(self.movie, "2026-06-02"), self.response(self.movie, "2026-02-30"),
                       self.response(self.movie, "2025-01-01"),
                       self.response({**self.movie, "original_title": "Another Film"})):
            session = self.session(press=True)
            spend = Mock(image_price=0)
            qid = self.movie["qid"]
            with (self.subTest(result=result), patch("src.editorial_cinema_sources.request", return_value=result) as api,
                  patch("src.editorial_cinema_sources.registered_press_ids", return_value=[qid]),
                  patch("src.editorial_cinema_sources.recent_releases", return_value={"films": [{"qid": qid}]}),
                  self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable")):
                plan(session, spend)
            api.assert_called_once()
            self.assertEqual(urlsplit(api.call_args.args[0]).hostname, "www.wikidata.org")
            spend.chat.assert_not_called()
            self.assertIsNone(session.read("inputs/cinema-sources.json"))

    def test_one_identity_refusal_stops_all_fallbacks_but_an_older_verified_set_survives(self):
        for other in (False, True):
            session = self.session(other=other)
            with (self.subTest(other=other),
                  patch("src.editorial_cinema_sources.request", side_effect=ProviderError("http_429", stop=True)) as api,
                  patch("src.editorial_cinema_sources.registered_press_ids", return_value=[TWO["qid"]]),
                  patch("src.editorial_cinema_sources.recent_releases") as discover):
                self.assertEqual(list(session.cinema_registry()), [ONE["qid"]] if other else [])
                self.assertEqual(list(session.cinema_registry()), [ONE["qid"]] if other else [])
            api.assert_called_once()
            discover.assert_not_called()
            self.assertEqual(session.shared_asset.stopped, {"www.wikidata.org"})

    def test_release_batch_prefers_requested_ids_without_exceeding_existing_cap_or_retrying_overflow(self):
        qids = [f"Q7000{i:04}" for i in range(25)]
        store = Store()
        entries = {qid: film(qid, f"Current film {i}", 2026) for i, qid in enumerate(qids)}
        store.data["sources/cinema.json"] = json.dumps(entries).encode()
        session = executor(store, f"{qids[-1]} {qids[-1]} {ONE['qid']}")
        with patch("src.editorial_cinema_sources.request", return_value=b'{"entities": {}}') as api:
            self.assertEqual(session.cinema_registry(), {})
        api.assert_called_once()
        ids = parse_qs(urlsplit(api.call_args.args[0]).query)["ids"][0].split("|")
        self.assertEqual(ids, [qids[-1], ONE["qid"], *qids[:18]])

    def test_verified_press_frames_are_downloaded_only_after_identity_not_as_fallback(self):
        session = self.session(press=True)
        hosts = []

        def upstream(url, domains, **kwargs):
            link = urlsplit(url)
            hosts.append(link.hostname)
            if link.hostname == "www.wikidata.org":
                return self.response(self.movie)
            self.assertEqual(link.hostname, "paramount.com")
            return jpg(int(link.path.rsplit("/", 1)[-1].removesuffix(".jpg")))

        with patch("src.editorial_cinema_sources.request", side_effect=upstream):
            kits = session.cinema_registry()
        self.assertEqual(hosts, ["www.wikidata.org"] + ["paramount.com"] * 7)
        self.assertEqual(len(kits[self.movie["qid"]]["stills"]), 7)

    def test_release_today_shares_the_requested_batch_and_paid_replay_keeps_the_kit(self):
        qid = self.movie["qid"]
        session = self.session(requested=f"{TWO['qid']} {qid}")
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with (patch("src.editorial_cinema_sources.request", return_value=self.response(self.movie)) as api,
              self.assertRaises(ReachedPlan)):
            plan(session, spend)
        api.assert_called_once()
        self.assertEqual(parse_qs(urlsplit(api.call_args.args[0]).query)["ids"], [TWO["qid"] + "|" + qid])
        spend.chat.assert_called_once()
        self.assertIn(qid, spend.chat.call_args.args[3])
        frozen = session.read("inputs/cinema-sources.json")
        self.assertEqual(len(json.loads(frozen)[qid]["stills"]), 7)
        session.save("requests/plan.generation.json", b"{}")
        with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("paid replay")):
            self.assertEqual(session.cinema_registry(), json.loads(frozen))
        self.assertEqual(session.read("inputs/cinema-sources.json"), frozen)


class RecentReleaseDiscoveryTests(unittest.TestCase):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2025, 2, 1)

    @staticmethod
    def binding(item):
        return {"film": {"type": "uri", "value": "http://www.wikidata.org/entity/" + item["qid"]},
                "label": {"type": "literal", "xml:lang": "ru", "value": item["title"]},
                "release": {"type": "literal", "datatype": "http://www.w3.org/2001/XMLSchema#dateTime",
                            "value": "2025-01-15T00:00:00Z"}}

    def test_only_valid_recent_bindings_are_forwarded_within_the_original_limit(self):
        valid = self.binding(TWO)
        bad = [None, {}, {**valid, "label": {"value": " "}}, {**valid, "release": None},
               {**valid, "film": {"value": "https://example.invalid/" + ONE["qid"]}},
               {**valid, "release": {"value": "2025-01-15T00:00:00Z", "datatype": "text"}}]
        for stamp in ("2024-01-01T00:00:00Z", "2025-02-02T00:00:00Z", "2025-01-32T00:00:00Z", "2025"):
            bad.append({**valid, "release": {"value": stamp}})
        rows = bad + [valid] + [None] * (19 - len(bad)) + [self.binding(ONE)]
        fetch = Mock(return_value=json.dumps({"results": {"bindings": rows}}).encode())
        result = recent_releases(self.Today.today(), fetch=fetch)
        self.assertEqual(result["films"], [{"qid": TWO["qid"], "title": TWO["title"], "date": "2025-01-15"}])
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs, {"timeout": 12, "limit": 800_000})
        for payload in (None, {}, {"results": None}, {"results": {"bindings": {}}}):
            fetch = Mock(return_value=json.dumps(payload).encode())
            self.assertEqual(recent_releases(self.Today.today(), fetch=fetch), {"status": "unavailable", "films": []})
            fetch.assert_called_once()

    def test_one_bad_neighbour_does_not_hide_a_complete_verified_set(self):
        hosts = []
        def transport(url, *args, **kwargs):
            host = urlsplit(url).hostname
            hosts.append(host)
            if host == "query.wikidata.org":
                unrelated = {**self.binding(ONE), "film": {"value": "https://example.invalid/" + ONE["qid"]}}
                return json.dumps({"results": {"bindings": [None, self.binding(TWO), unrelated]}}).encode()
            if host == "www.wikidata.org":
                self.assertEqual(parse_qs(urlsplit(url).query)["ids"], [TWO["qid"]])
                return CurrentReleasePlanTests.response(TWO, day="2025-01-15")
            return api(url, *args, **kwargs)

        session = executor(Store())
        with (patch("src.editorial_cinema.date", self.Today), patch("src.editorial_cinema_sources.date", self.Today),
              patch("src.editorial_cinema_sources.registered_press_ids", return_value=[]),
              patch("src.editorial_cinema_sources.request", side_effect=transport)):
            result = session.cinema_registry()
        self.assertEqual(list(result), [TWO["qid"]])
        self.assertEqual(len(result[TWO["qid"]]["stills"]), 7)
        self.assertEqual(hosts, ["query.wikidata.org", "www.wikidata.org", "commons.wikimedia.org"]
                         + ["upload.wikimedia.org"] * 7)


class FreshFrameSelectionTests(unittest.TestCase):
    @staticmethod
    def pictures():
        # A is close to B and C, but B and C are outside the pHash threshold.
        result = [jpg(0)]
        for seed in (11, 7):
            with Image.open(io.BytesIO(jpg(0))) as base, Image.open(io.BytesIO(jpg(seed))) as other:
                output = io.BytesIO()
                Image.blend(base, other, .2).save(output, "JPEG")
                result.append(output.getvalue())
        return result + [jpg(i) for i in range(1, 6)]

    def kit(self):
        template = private_entry(ONE)[0]["stills"][0]
        rows, files = [], {}
        for i, raw in enumerate(self.pictures()):
            sha = digest(raw)
            path = f"sources/cinema/{ONE['qid']}/{sha}.jpg"
            files[path] = raw
            rows.append({**template, "sha256": sha, "private_path": path,
                         "asset_url": f"https://independent.example/record/{i}"})
        return rows, files

    def test_only_the_compatible_subset_and_its_mirrors_reach_a_fresh_plan(self):
        from imagehash import phash
        from src.editorial_cinema import still_candidates

        rows, files = self.kit()
        signatures = [phash(decode_candidate(raw)[0]) for raw in files.values()]
        self.assertTrue(all(signatures[0] - sig <= 6 for sig in signatures[1:3]))
        self.assertTrue(all(a - b > 6 for a, b in combinations(signatures[1:], 2)))
        mirror = {**rows[1], "asset_url": "https://independent.example/record/mirror"}
        frozen = {ONE["qid"]: {**ONE, "stills": rows + [mirror]}}
        original = json.dumps(frozen).encode()
        self.assertFalse(has_usable_stills(ONE, frozen, private_read=files.get))
        store = Store()
        store.data.update(files)
        store.data["sources/cinema.json"] = original
        session = executor(store, ONE["qid"])
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("unnecessary discovery")):
            with self.assertRaises(ReachedPlan):
                plan(session, spend)
        spend.chat.assert_called_once()
        saved = session.read("inputs/cinema-sources.json")
        snapshot = json.loads(saved)
        self.assertEqual(snapshot[ONE["qid"]]["stills"], [rows[1], mirror, *rows[2:]])
        self.assertTrue(has_usable_stills(ONE, snapshot, private_read=files.get))
        ranked = still_candidates({"subject": "Scene number 0"}, ONE, snapshot)
        self.assertEqual({r["sha256"] for r in ranked}, {r["sha256"] for r in rows[1:]})
        self.assertEqual(store.data["sources/cinema.json"], original)
        session.save("requests/plan.generation.json", b"{}")
        self.assertEqual(session.cinema_registry(), snapshot)
        self.assertEqual(session.read("inputs/cinema-sources.json"), saved)

    def test_fresh_commons_snapshot_saves_only_chosen_bytes_without_refetching(self):
        photos = self.pictures()
        store = Store()
        store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE}).encode()
        session = executor(store, ONE["qid"])

        def transport(url, *args, **kwargs):
            if urlsplit(url).hostname == "commons.wikimedia.org":
                pages = {i: page(ONE, i) for i in range(len(photos))}
                return json.dumps({"query": {"pages": pages}}).encode()
            return photos[int(urlsplit(url).path.rsplit("/", 1)[1][:-4])]

        with patch("src.editorial_cinema_sources.request", side_effect=transport) as fetch:
            snapshot = session.cinema_registry()
        self.assertEqual(fetch.call_count, 1 + len(photos))
        self.assertEqual([r["sha256"] for r in snapshot[ONE["qid"]]["stills"]], list(map(digest, photos[1:])))
        self.assertNotIn(f"sources/cinema/{ONE['qid']}/{digest(photos[0])}.jpg", store.data)
        self.assertTrue(has_usable_stills(ONE, snapshot, private_read=store.data.get))

    def test_healthy_rejected_and_paid_inputs_are_not_rewritten(self):
        from src.editorial_cinema import distinct_still_indices, prepare_fresh_stills

        rows, files = self.kit()
        original = {ONE["qid"]: {**ONE, "stills": rows}}
        snapshot = json.dumps(original).encode()
        healthy = {ONE["qid"]: {**ONE, "stills": rows[1:] + rows[:1]}}
        before = json.dumps(healthy)
        reader = Mock(side_effect=files.get)
        self.assertTrue(prepare_fresh_stills(ONE, healthy, private_read=reader))
        self.assertEqual(reader.call_count, 7)
        self.assertEqual(json.dumps(healthy), before)
        files[rows[2]["private_path"]] = b"changed"
        self.assertFalse(prepare_fresh_stills(ONE, original, private_read=files.get))
        self.assertEqual(json.dumps(original).encode(), snapshot)
        self.assertEqual(distinct_still_indices(["0", "3f"], 2), ())
        self.assertEqual(distinct_still_indices(["0", "7f"], 2), (0, 1))
        self.assertEqual(distinct_still_indices(["0", "7f"] * 13, 2), ())
        session = executor(Store())
        session.save("inputs/cinema-sources.json", snapshot)
        session.save("requests/plan.claudy-before.json", b"{}")
        with patch("src.editorial_zen_executor.prepare_fresh_stills", side_effect=AssertionError("paid replay")):
            self.assertEqual(session.cinema_registry(), original)
        self.assertEqual(session.read("inputs/cinema-sources.json"), snapshot)


class AlternativeStillSourceTests(unittest.TestCase):
    @staticmethod
    def press(row, name):
        return {**{k: row[k] for k in ("qid", "year", "original_title", "sha256", "scene")},
                "source_type": "rights_holder", "source_page": "https://paramount.com/fixture",
                "asset_url": f"https://paramount.com/fixture/{name}.jpg"}

    def test_resumed_attempt_keeps_the_registered_route_without_a_new_download_or_review(self):
        from src import editorial_routerai_two_articles as pipeline

        entry, files = private_entry(ONE)
        backup = entry["stills"][0]
        press = self.press(backup, "first")
        raw, grant = fetch_still(backup, ONE, private_read=files.get)
        _, public = fetch_still(press, ONE, downloader=lambda *_args, **_kw: raw)
        registry = {ONE["qid"]: {**entry, "stills": [press, backup]}}
        before = json.dumps(registry)
        checkpoints = Mock()
        checkpoints.image.return_value = None
        checkpoints.shared_asset.side_effect = AssertionError("unexpected private lookup")
        spend = Mock(image_price=0)
        save = Mock(side_effect=RuntimeError("verified_attempt"))
        scene = {"kind": "photo", "subject": "Scene number 0", "brief": "Synthetic scene"}

        def resume(data, metadata, pinned):
            checkpoints.read_attempt_asset.return_value = (data, metadata)
            pipeline.illustrate(spend, save, {}, "cinema", {}, "Fixture", "fixture", [scene],
                                Mock(), Path("."), 0, [], checkpoints=checkpoints, film=ONE,
                                film_registry=pinned)

        with patch.object(pipeline, "ranked_film_stills", side_effect=AssertionError("repeat search")), \
                patch.object(pipeline, "decode_candidate", side_effect=AssertionError("premature review")):
            for metadata in (grant, public):
                with self.assertRaisesRegex(RuntimeError, "verified_attempt"):
                    resume(raw, metadata, registry)
            self.assertEqual(save.call_count, 2)
            save.reset_mock()
            invalid = [(raw, {**grant, key: value}, registry) for key, value in (
                ("film_id", TWO["qid"]), ("source_page", press["source_page"]), ("license", "changed"),
                ("attribution", "wrong"), ("ai_generated", 0), ("permitted_use", "other"),
                ("valid_through", "2100-01-01"))]
            invalid.extend([(raw + b"changed", grant, registry),
                            (raw, grant, {ONE["qid"]: {"stills": [press]}}),
                            (raw, grant, {ONE["qid"]: {"stills": [{**backup, "valid_through": "2000-01-01"}]}})])
            for i, args in enumerate(invalid):
                with self.subTest(case=i), self.assertRaisesRegex(UnsafeToTest, "image_attempt_artifact_integrity_failed"):
                    resume(*args)
        save.assert_not_called()
        checkpoints.shared_asset.assert_not_called()
        spend.chat.assert_not_called()
        spend.generate.assert_not_called()
        self.assertEqual(json.dumps(registry), before)

    def test_preflight_ranking_and_gallery_recover_one_photo_via_its_verified_alternate(self):
        from src import editorial_routerai_two_articles as pipeline

        entry, files = private_entry(ONE)
        backup = entry["stills"][0]
        primary = self.press(backup, "unavailable")
        entry["stills"] = [primary] * 30 + entry["stills"] + [backup]
        registry = {ONE["qid"]: entry}
        before = json.dumps(registry)
        for failure in (TimeoutError("fixture"), b"modified bytes"):
            with self.subTest(failure=type(failure).__name__):
                self._verify_sources(pipeline, backup, registry, files, failure)
        self.assertEqual(json.dumps(registry), before)

    def _verify_sources(self, pipeline, backup, registry, files, failure):
        from src.editorial_cinema import still_candidates

        down = Mock(side_effect=failure) if isinstance(failure, Exception) else Mock(return_value=failure)
        assets = CinemaAssets(files.get)
        self.assertTrue(has_usable_stills(ONE, registry, private_read=assets, downloader=down))
        down.assert_called_once()
        down.reset_mock()
        rows = still_candidates({"subject": "Scene number 0"}, ONE, registry)
        cache = {}

        def fetch(row, film, private_read):
            return fetch_still(row, film, down, private_read=private_read)

        with patch.object(pipeline, "fetch_still", side_effect=fetch), \
                patch.object(pipeline, "compare_pixels",
                             side_effect=lambda model, image, subjects: ([0.75] * len(subjects), None)) as scores:
            pools = [(subject, pipeline.gallery_pool(rows)) for subject in ("fixture A", "fixture B")]
            pipeline.warm_gallery_scores(cache, ONE, pools, assets)
            for subject, pool in pools:
                ranked = pipeline.ranked_film_stills(cache, ONE, pool, subject, assets)
                self.assertEqual(len(ranked), 7)
                self.assertEqual(len({digest(raw) for raw, _ in ranked}), 7)
                actual = next(meta for raw, meta in ranked if digest(raw) == backup["sha256"])
                self.assertEqual(actual["source"], "licensed_still")
                self.assertEqual(actual["asset_url"], backup["asset_url"])
                self.assertEqual(actual["attribution"], backup["attribution"])
                self.assertEqual(actual["rights_status"], "not_checked")
            self.assertEqual(scores.call_count, 7)
            down.assert_called_once()

    def test_failed_or_valid_route_never_authenticates_another_registration(self):
        from src.editorial_routerai_two_articles import cached_still

        entry, files = private_entry(ONE)
        source = entry["stills"][0]
        cache = {}
        self.assertIsNotNone(cached_still(cache, ONE, source, files.get))
        for changed in ({"year": 2001}, {"qid": TWO["qid"]}, {"original_title": "Another film"},
                        {"valid_through": "2000-01-01"}, {"private_path": "wrong-path"}):
            with self.subTest(field=next(iter(changed))):
                self.assertIsNone(cached_still(cache, ONE, {**source, **changed}, files.get))
        other = {**source, "attribution": "Another verified archive"}
        self.assertEqual(cached_still(cache, ONE, other, files.get)[1]["attribution"], other["attribution"])
        self.assertIsNone(cached_still(cache, {**ONE, "original_title": "Another film"}, source, files.get))

    def test_provider_stop_applies_to_other_urls_but_not_to_private_verified_files(self):
        entry, files = private_entry(ONE)
        first = self.press(entry["stills"][0], "one")
        second = self.press(entry["stills"][1], "two")
        down = Mock(side_effect=ProviderError("synthetic_stop", stop=True))
        assets = CinemaAssets(files.get)
        for row in (first, second):
            with self.assertRaises(Blocked):
                fetch_still(row, ONE, down, private_read=assets)
        down.assert_called_once()
        self.assertEqual(fetch_still(entry["stills"][0], ONE, down, private_read=assets)[0], jpg(0))
        with self.assertRaises(ProviderError):
            fetch_still(first, ONE, down, private_read=CinemaAssets(files.get))
        self.assertEqual(down.call_count, 2)

    def test_frozen_selection_accepts_alternates_only_for_the_chosen_pixels(self):
        from src import editorial_routerai_two_articles as pipeline

        entry, files = private_entry(ONE)
        backup = entry["stills"][0]
        selected = self.press(backup, "chosen")
        entry["stills"].append(selected)
        checkpoint, spend = Mock(), Mock(image_price=0)
        checkpoint.image.return_value = None
        checkpoint.read_attempt_asset.return_value = None
        checkpoint.shared_asset = CinemaAssets(files.get)
        scene = {"kind": "photo", "subject": "Synthetic", "brief": "Synthetic"}
        with patch.object(pipeline, "ranked_film_stills", side_effect=ReachedPlan) as rank:
            with self.assertRaises(ReachedPlan):
                pipeline.illustrate(spend, Mock(), {}, "cinema", {}, "Fixture", "", [scene],
                                    Mock(), Path("."), 0, [], checkpoints=checkpoint, film=ONE,
                                    film_registry={ONE["qid"]: entry}, repairs={0: scene},
                                    repair_round=3, gallery_stills={0: selected})
        self.assertEqual(rank.call_args.args[2], [selected, backup])
        spend.chat.assert_not_called()
        spend.generate.assert_not_called()
        checkpoint.save.assert_not_called()

    def test_too_many_mirrors_do_not_crowd_out_a_reviewed_local_copy(self):
        from src.editorial_cinema import still_routes

        entry, files = private_entry(ONE)
        backup = entry["stills"][0]
        entry["stills"][:0] = [self.press(backup, i) for i in range(50)]
        routes = still_routes(entry["stills"])[backup["sha256"]]
        self.assertEqual(len(routes), 3)
        self.assertIn(backup, routes)
        down = Mock(side_effect=TimeoutError("fixture"))
        self.assertTrue(has_usable_stills(ONE, {ONE["qid"]: entry},
                                         private_read=CinemaAssets(files.get), downloader=down))
        self.assertEqual(down.call_count, 2)

    def test_gallery_budget_prefers_distinct_pixels_and_never_uses_more_than_24_records(self):
        from src.editorial_routerai_two_articles import gallery_pool

        entry, _ = private_entry(ONE)
        origin = entry["stills"][0]
        variants = [self.press(origin, i) for i in range(50)]
        distinct = [{**origin, "sha256": digest(str(i))} for i in range(25)]
        self.assertEqual(gallery_pool(variants + distinct), [variants[0], *distinct[:23]])
        few = gallery_pool(variants + distinct[:2])
        self.assertEqual(len(few), 5)
        self.assertEqual(len({row["sha256"] for row in few}), 3)


class CommonsResponseTests(unittest.TestCase):
    @staticmethod
    def results(*rows):
        return json.dumps({"query": {"pages": dict(enumerate(rows))}}).encode()

    def test_discovery_keeps_unknown_claims_for_review_and_drops_invalid_links(self):
        from src import editorial_commons_images as commons

        good = page(ONE, 1, license_name="Other")
        thumb = "https://upload.wikimedia.org/preview.jpg"
        good["imageinfo"][0]["thumburl"] = thumb
        rows = [good]
        for url in (None, {}, "https://[bad-url", "https://upload.wikimedia.org:bad/x",
                    "https://example.org/x", "http://upload.wikimedia.org/x"):
            invalid = page(ONE, 2)
            invalid["imageinfo"][0]["url"] = url
            rows.append(invalid)
        hits = commons.search("glacier", opener=lambda *a, **k: io.BytesIO(self.results(*rows)))
        self.assertEqual(hits["count"], 1)
        self.assertFalse(hits["publication_authorized"])
        self.assertEqual(hits["candidates"][0]["asset_url"], thumb)
        self.assertIsNone(hits["candidates"][0]["license_claimed"])
        self.assertFalse(hits["candidates"][0]["license_verified"])
        self.assertEqual(commons.search("glacier", opener=lambda *a, **k: io.BytesIO(b"{}"))["count"], 0)

    def test_bad_rows_do_not_hide_a_complete_verified_cinema_kit(self):
        bad_thumb = page(ONE, 90)
        bad_thumb["imageinfo"][0]["thumburl"] = "https://[bad-url"
        bad_original = page(ONE, 91)
        bad_original["imageinfo"][0].update(thumburl="https://upload.wikimedia.org/other.jpg", url=["invalid"])
        invalid = [bad_thumb, bad_original, page(ONE, 92, license_name="All rights reserved")]
        raw = self.results(*invalid, *(page(ONE, i) for i in range(7)))
        store = Store()
        store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE}).encode()
        session = executor(store, ONE["qid"])
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        downloads = []

        def transport(url, *args, **kwargs):
            if urlsplit(url).hostname == "commons.wikimedia.org":
                return raw
            downloads.append(url)
            return api(url, *args, **kwargs)

        with patch("src.editorial_cinema_sources.request", side_effect=transport):
            with self.assertRaises(ReachedPlan):
                plan(session, spend)
        self.assertEqual(downloads, [page(ONE, i)["imageinfo"][0]["url"] for i in range(7)])
        saved = json.loads(session.read("inputs/cinema-sources.json"))[ONE["qid"]]["stills"]
        self.assertEqual([x["asset_url"] for x in saved], downloads)
        spend.chat.assert_called_once()

    def test_unknown_licences_neither_stop_nor_qualify_for_the_private_pool(self):
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_zen_executor import private_photo_provenance

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        unknown = [page(ONE, i, license_name=label) for i, label in
                   enumerate(("", "All rights reserved", "unrecognized"))]
        restricted = page(ONE, 3)
        restricted["imageinfo"][0]["extmetadata"]["Restrictions"] = {"value": "No use"}
        pending = page(ONE, 4, license_name="PD")
        del pending["imageinfo"][0]["extmetadata"]["LicenseUrl"]
        for verified in (False, True):
            with self.subTest(verified=verified):
                extra = [page(ONE, 5)] if verified else []
                raw = self.results(*unknown, restricted, pending, *extra)
                with patch("src.editorial_images.request", return_value=raw) as search, \
                        patch.object(pipeline, "request", side_effect=api) as assets, \
                        patch.object(pipeline, "compare_pixels", return_value=([0.8, 0.1], None)):
                    cache = {}
                    pool = pipeline.available_photo_pool(scene, cache, private_review=True)
                    public = pipeline.available_photo_pool(scene, cache, private_review=False)
                search.assert_called_once()
                self.assertEqual(public, pool if verified else [])
                self.assertEqual(len(pool), 1)
                image, row = pool[0]
                self.assertEqual(image, jpg(5 if verified else 4))
                self.assertEqual(row["rights_status"], "license_metadata_verified" if verified
                                 else "rights_review_pending")
                self.assertEqual(private_photo_provenance({**row, "sha256": digest(image)}), not verified)
                assets.assert_called_once()

    def test_seven_private_scenes_share_only_one_search_per_distinct_query(self):
        from src import editorial_routerai_two_articles as pipeline

        scenes = [{"kind": "photo", "query": f"Soviet apartment building{i} entrance evening",
                   "subject": f"building {i}"} for i in range(7)]
        expected = {q for scene in scenes for q in pipeline.photo_queries(scene["query"])}
        with patch("src.editorial_images.request", return_value=self.results()) as search, \
                patch.object(pipeline, "request", side_effect=AssertionError("unexpected download")):
            cache = {}
            with self.assertRaisesRegex(UnsafeToTest, "image_plan_photo_unavailable") as exc:
                pipeline.require_findable_photos(scenes, cache, private_review=True)
            self.assertEqual(exc.exception.slots, list(range(7)))
            urls = [call.args[0] for call in search.call_args_list]
            self.assertEqual(len(urls), len(expected))
            self.assertEqual(len(urls), len(set(urls)))
            self.assertEqual(pipeline.available_photo_pool(scenes[0], cache, False), [])
            self.assertEqual(search.call_count, len(expected))

    def test_changed_metadata_is_rechecked_in_a_new_run_never_reclassified_in_place(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        restricted = page(ONE, 0)
        restricted["imageinfo"][0]["extmetadata"]["Restrictions"] = {"value": "No use"}
        responses = [self.results(restricted), self.results(page(ONE, 0))]
        with patch("src.editorial_images.request", side_effect=responses) as search, \
                patch.object(pipeline, "request", side_effect=api) as assets, \
                patch.object(pipeline, "compare_pixels", return_value=([0.8, 0.1], None)):
            cache = {}
            self.assertEqual(pipeline.available_photo_pool(scene, cache, False), [])
            self.assertEqual(pipeline.available_photo_pool(scene, cache, True), [])
            assets.assert_not_called()
            search.assert_called_once()
            self.assertEqual(pipeline.available_photo_pool(scene, {}, True)[0][0], jpg(0))
            self.assertEqual(search.call_count, 2)
            assets.assert_called_once()

    def test_shared_metadata_does_not_transfer_a_relevance_verdict_to_another_subject(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "ice"}
        cache = {}
        scores = [([0.8, 0.1], None), ([0.1, 0.7], None)]
        with patch("src.editorial_images.request", return_value=self.results(page(ONE, 1))) as search, \
                patch.object(pipeline, "request", side_effect=api), \
                patch.object(pipeline, "compare_pixels", side_effect=scores) as matcher:
            self.assertEqual(pipeline.available_photo_pool(scene, cache, True)[0][0], jpg(1))
            self.assertEqual(pipeline.available_photo_pool({**scene, "subject": "sand"}, cache, True), [])
            search.assert_called_once()
            self.assertEqual([call.args[2][0] for call in matcher.call_args_list], ["ice", "sand"])

    def test_a_failed_lookup_never_becomes_a_cached_empty_result(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        cache = {}
        with patch("src.editorial_images.request", side_effect=[b"bad JSON", self.results()]) as search:
            with self.assertRaisesRegex(Blocked, "photo_search_unavailable"):
                pipeline.available_photo_pool(scene, cache, True)
            self.assertEqual(search.call_count, 1)
            self.assertEqual(pipeline.available_photo_pool(scene, cache, True), [])
            self.assertEqual(search.call_count, 2)

    def test_a_failing_download_can_yield_to_another_candidate_but_not_to_paid_repair(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        cases = (([ProviderError("connection_failed"), jpg(1)], 2, True),
                 ([ProviderError("http_429", stop=True), jpg(1)], 1, False),
                 ([ProviderError("connection_failed")] * 2, 2, False))
        for replies, count, ok in cases:
            raw = self.results(page(ONE, 0), page(ONE, 1))
            with self.subTest(count=count, ok=ok), patch("src.editorial_images.request", return_value=raw) as api, \
                    patch.object(pipeline, "request", side_effect=replies) as assets, \
                    patch.object(pipeline, "compare_pixels", return_value=([0.8, 0.1], None)):
                cache = {}
                if ok:
                    result = pipeline.available_photo_pool(scene, cache, True)
                    self.assertEqual([body for body, _ in result], [jpg(1)])
                else:
                    with self.assertRaisesRegex(Blocked, "photo_search_unavailable"):
                        pipeline.available_photo_pool(scene, cache, True)
                    self.assertNotIn(("pool", "glacier", "glacier"), cache)
                self.assertEqual(assets.call_count, count)
                api.assert_called_once()

    def test_unavailable_visual_matcher_does_not_reject_the_scene(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        for failure in (Blocked("siglip_unavailable"), ImportError("torch"), RuntimeError("model"),
                        ([0.7], None), ([float("nan"), 0.1], None)):
            with self.subTest(failure=type(failure).__name__), \
                    patch("src.editorial_images.request", return_value=self.results(page(ONE, 0))), \
                    patch.object(pipeline, "request", return_value=jpg(0)), \
                    patch.object(pipeline, "compare_pixels", side_effect=[failure]) as matcher:
                with self.assertRaisesRegex(Blocked, "photo_matcher_unavailable"):
                    pipeline.require_findable_photos([scene], {}, private_review=True)
                matcher.assert_called_once()

    def test_invalid_envelopes_fail_as_unavailable_before_image_evaluation(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        bad = (b"[]", b'{"query":null}', b'{"query":{"pages":[]}}', b"not-json",
               b'{"error":{"code":"busy"}}', b'{"query":{"pages":{}}, "error":{}}')
        for raw in bad:
            with self.subTest(raw=raw), patch("src.editorial_images.request", return_value=raw), \
                    patch.object(pipeline, "request", side_effect=AssertionError("unexpected download")):
                with self.assertRaisesRegex(Blocked, "photo_search_unavailable") as exc:
                    pipeline.require_findable_photos([scene], {}, private_review=True)
                self.assertEqual(exc.exception.slots, [0])


def thumbnail(item, n, width=1440):
    row = page(item, n)
    info = row["imageinfo"][0]
    root = "https://upload.wikimedia.org/wikipedia/commons/"
    filename = f"example{n}.jpg"
    info["url"] = root + "a/ab/" + filename
    info["thumburl"] = root + "thumb/a/ab/" + filename + f"/{width}px-" + filename
    return row


class CommonsThumbnailTests(unittest.TestCase):
    def collect(self, rows, replies):
        attempts = []

        def fetch(url, domains, **kwargs):
            if urlsplit(url).hostname == "commons.wikimedia.org" and urlsplit(url).path == "/w/api.php":
                return CommonsResponseTests.results(*rows)
            attempts.append(url)
            self.assertEqual(kwargs, {"timeout": 6, "limit": 4_000_000})
            value = replies.get(url, b"not a JPEG")
            if isinstance(value, Exception):
                raise value
            return value

        return list(commons_stills(ONE, fetch)), attempts

    def test_only_visible_description_can_confirm_a_frame_before_download(self):
        title, year = ONE["original_title"], ONE["year"]
        good = f"Film still from {title} ({year})"
        labels = (f"<template>{good}</template>", f"<script>Film still from</script> {title} ({year})",
                  f"Film still from <span hidden>{title}</span> ({year})",
                  f'Film still from {title} <span aria-hidden="true">({year})</span>',
                  f"<span hidden>Poster</span>{good}", good, good,
                  f"<p>Film still from <i>{title}</i> ({year})</p>")
        rows = [thumbnail(ONE, n) for n in range(len(labels))]
        for row, text in zip(rows, labels):
            row["imageinfo"][0]["extmetadata"]["ImageDescription"]["value"] = text
        rows[5]["imageinfo"][0]["extmetadata"]["Restrictions"] = {"value": "<span hidden>Limited use</span>"}
        rows[6]["imageinfo"][0]["extmetadata"]["Credit"] = {"value": "<span hidden>All rights reserved</span>"}
        visible = rows[-1]["imageinfo"][0]["thumburl"]
        accepted, attempts = self.collect(rows, {visible: jpg(8)})
        self.assertEqual(attempts, [visible])
        self.assertEqual([row["scene"] for row, _ in accepted], [good])

    def test_science_rejects_other_file_metadata_before_scoring_or_a_paid_replan(self):
        from src import editorial_routerai_two_articles as pipeline

        scene = {"kind": "photo", "query": "glacier", "subject": "glacier"}
        first, second = thumbnail(ONE, 1), thumbnail(ONE, 2)
        first["imageinfo"][0]["thumburl"] = second["imageinfo"][0]["thumburl"]
        second["imageinfo"][0]["descriptionurl"] = first["imageinfo"][0]["descriptionurl"]
        with (patch("src.editorial_images.request", return_value=CommonsResponseTests.results(first, second)) as search,
              patch.object(pipeline, "request", side_effect=AssertionError("unexpected download")),
              patch.object(pipeline, "compare_pixels", side_effect=AssertionError("unexpected scoring"))):
            with self.assertRaisesRegex(Blocked, "photo_search_unavailable"):
                pipeline.require_findable_photos([scene], {}, private_review=True)
            search.assert_called_once()

    def test_valid_science_preview_keeps_its_rights_but_not_an_unrelated_original(self):
        from src import editorial_images as images

        good, unrelated, conflict = [thumbnail(ONE, n) for n in range(3)]
        correct = good["imageinfo"][0]["url"]
        changed = unrelated["imageinfo"][0]
        changed["url"] = changed["url"].replace("a/ab/", "c/cd/")
        changed["extmetadata"]["LicenseShortName"] = {"value": "PD"}
        del changed["extmetadata"]["LicenseUrl"]
        conflict["title"] = "File:Another.jpg"
        cache = {}
        raw = CommonsResponseTests.results(conflict, good, unrelated)
        with patch.object(images, "request", return_value=raw) as search:
            for private in (True, False):
                rows = list(images.commons_photos("glacier", private_review=private, discovery_cache=cache))
                self.assertEqual([row["original_asset_url"] for row in rows], [correct, None])
                self.assertEqual([row["rights_status"] for row in rows],
                                 ["license_metadata_verified", "rights_review_pending"])
                self.assertEqual(rows[1]["asset_url"], changed["thumburl"])
            search.assert_called_once()

    def test_real_preplan_pins_the_original_only_after_other_previews(self):
        rows = [thumbnail(ONE, i) for i in range(7)]
        info = [r["imageinfo"][0] for r in rows]
        primary = [r["thumburl"] for r in info]
        original = info[0]["url"]
        images = {url: jpg(i) for i, url in enumerate(primary)}
        images[original] = images.pop(primary[0])
        for failure, valid in ((b"not a JPEG", True), (ProviderError("unavailable"), True),
                               (jpg(1, width=320), True), (ProviderError("quota", stop=True), False)):
            with self.subTest(failure=type(failure).__name__, valid=valid):
                store = Store()
                store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE}).encode()
                session = executor(store, ONE["qid"])
                spend = Mock(image_price=0)
                spend.chat.side_effect = ReachedPlan()
                attempts = []

                def fetch(url, domains, **kwargs):
                    if urlsplit(url).hostname == "commons.wikimedia.org":
                        return CommonsResponseTests.results(*rows)
                    attempts.append(url)
                    if url == primary[0]:
                        if isinstance(failure, Exception):
                            raise failure
                        return failure
                    return images[url]

                with patch("src.editorial_cinema_sources.request", side_effect=fetch):
                    if not valid:
                        with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                            plan(session, spend)
                        self.assertEqual(attempts, primary[:1])
                        self.assertIsNone(session.read("inputs/cinema-sources.json"))
                        spend.chat.assert_not_called()
                        continue
                    with self.assertRaises(ReachedPlan):
                        plan(session, spend)
                self.assertEqual(attempts, primary + [original])
                spend.chat.assert_called_once()
                saved = json.loads(session.read("inputs/cinema-sources.json"))[ONE["qid"]]["stills"]
                self.assertEqual([r["asset_url"] for r in saved], primary[1:] + [original])
                self.assertEqual(saved[-1]["source_page"], info[0]["descriptionurl"])
                self.assertEqual(saved[-1]["sha256"], digest(jpg(0)))
                self.assertEqual(store.data[saved[-1]["private_path"]], jpg(0))

    def test_never_try_an_unrelated_original_even_when_a_preview_fails(self):
        original = thumbnail(ONE, 1)["imageinfo"][0]["url"]
        for change in ({"url": original.replace("a/ab/", "c/cd/")},
                       {"url": original.replace("example1", "another")},
                       {"url": original + "?temporary=yes"}, {"url": original + "#other"},
                       {"url": original.replace("upload.", "commons.")},
                       {"descriptionurl": "https://commons.wikimedia.org/wiki/File:another.jpg"},
                       {"thumburl": original.replace("example1", "1440px-example1")}):
            row = thumbnail(ONE, 1)
            info = row["imageinfo"][0]
            info.update(change)
            with self.subTest(change=change):
                hits, attempts = self.collect([row], {info["url"]: jpg(1)})
                self.assertEqual(hits, [])
                # Invalid fallback metadata leaves a valid preview usable.
                # A conflict in the page or display URL stops before download.
                self.assertEqual(attempts, [info["thumburl"]] if "url" in change else [])

    def test_good_jpeg_for_another_file_is_never_tried_or_staged(self):
        healthy = thumbnail(ONE, 3)
        good = healthy["imageinfo"][0]["thumburl"]
        url = thumbnail(ONE, 2)["imageinfo"][0]["thumburl"]
        for key, value in (
                ("title", "File:Other.jpg"), ("descriptionurl", "https://commons.wikimedia.org/wiki/File:Other.jpg"),
                ("thumburl", url.replace("example2.jpg/", "other.jpg/")),
                ("thumburl", url.replace("px-example2", "px-other")),
                ("thumburl", url.replace("example2", "%6ft%68er")),
                ("thumburl", url.replace("example2", "path%2Fexample2")),
                ("thumburl", url.replace("1440px", "0px")), ("thumburl", url + "#fragment"),
                ("thumburl", url + "?temporary=yes")):
            row = thumbnail(ONE, 2)
            info = row["imageinfo"][0]
            (row if key == "title" else info)[key] = value
            with self.subTest(key=key, value=value):
                hits, attempts = self.collect([row, healthy], {info["thumburl"]: jpg(2), good: jpg(3)})
                self.assertEqual(attempts, [good])
                self.assertEqual([(item["source_page"], raw) for item, raw in hits],
                                 [(healthy["imageinfo"][0]["descriptionurl"], jpg(3))])

    def test_only_same_file_well_formed_unicode_and_current_evidence_can_fall_back(self):
        from urllib.parse import quote

        row = thumbnail(ONE, 2)
        info = row["imageinfo"][0]
        row["title"] = "File:Кадр À.jpeg"
        for key in ("url", "thumburl", "descriptionurl"):
            info[key] = info[key].replace("example2.jpg", quote("Кадр_À.jpeg"))
        routes = [info["thumburl"], info["url"]]
        hits, attempts = self.collect([row], {routes[1]: jpg(2)})
        self.assertEqual(attempts, routes)
        self.assertEqual(hits[0][0]["asset_url"], routes[1])
        self.assertEqual(hits[0][1], jpg(2))
        for key, value in (("Artist", ""), ("Restrictions", "restricted"),
                           ("LicenseShortName", "Other"), ("ImageDescription", "Film still from another film")):
            invalid = thumbnail(ONE, 3)
            invalid["imageinfo"][0]["extmetadata"][key] = {"value": value}
            self.assertEqual(self.collect([invalid], {}), ([], []))
        info["thumburl"] = routes[0].replace("1440px", "960px")
        second = json.loads(json.dumps(row))
        second["imageinfo"][0]["thumburl"] = routes[0]
        hits, attempts = self.collect([row, second], {routes[1]: jpg(2)})
        self.assertEqual(attempts, [info["thumburl"], *routes])
        self.assertEqual(len(hits), 1)

    def test_no_retries_after_quota_and_no_original_for_decoded_or_duplicate_frames(self):
        rows = [thumbnail(ONE, i) for i in range(4)]
        urls = [row["imageinfo"][0]["thumburl"] for row in rows]
        hits, attempts = self.collect(rows, {urls[1]: ProviderError("stop", stop=True)})
        self.assertEqual(hits, [])
        self.assertEqual(attempts, urls[:2])
        hits, attempts = self.collect(rows, {url: jpg(0) for url in urls})
        self.assertEqual(len(hits), 1)
        self.assertEqual(attempts, urls)
        alternate = thumbnail(ONE, 0, width=960)
        alternate_url = alternate["imageinfo"][0]["thumburl"]
        hits, attempts = self.collect([rows[0], alternate], {alternate_url: jpg(3)})
        self.assertEqual(len(hits), 1)
        self.assertEqual(attempts, [urls[0], alternate_url])

    def test_no_extra_download_for_seven_good_previews_and_one_shared_attempt_limit(self):
        rows = [thumbnail(ONE, i) for i in range(MAX_CANDIDATES - 1)]
        info = [row["imageinfo"][0] for row in rows]
        urls = [r["thumburl"] for r in info]
        hits, attempts = self.collect(rows[:8], {url: jpg(i) for i, url in enumerate(urls[1:8])})
        self.assertEqual(len(hits), 7)
        self.assertEqual(attempts, urls[:8])
        hits, attempts = self.collect(rows, {})
        self.assertEqual(hits, [])
        self.assertEqual(attempts, urls + [info[0]["url"]])
        self.assertEqual(len(attempts), MAX_CANDIDATES)


class PressIdentityTests(unittest.TestCase):
    @staticmethod
    def resolve(rows, year=2024):
        from src.editorial_cinema_press import wikidata_film

        raw = json.dumps({"results": {"bindings": rows}}).encode()
        return wikidata_film("Test fixture Alpha", year, fetch=Mock(return_value=raw))

    def test_press_identity_accepts_one_consistent_match_not_the_last_result(self):
        row = {"film": {"type": "uri", "value": "https://www.wikidata.org/entity/Q11"}, "y": {"value": "2024"}}
        local = {**row, "ru": {"value": "Фильм"}}
        self.assertEqual(self.resolve([row]), ("Q11", "Test fixture Alpha", 2024))
        self.assertEqual(self.resolve([local, local]), ("Q11", "Фильм", 2024))
        for conflict in ({"film": {"value": "http://www.wikidata.org/entity/Q12"}},
                         {"ru": {"value": "Другой фильм"}}, {"y": {"value": "2022"}}):
            other = {**local, **conflict}
            with self.subTest(field=next(iter(conflict))):
                self.assertIsNone(self.resolve([local, other], year=None))
                self.assertIsNone(self.resolve([other, local], year=None))

    def test_no_truncated_year_foreign_entity_or_malformed_local_title(self):
        row = {"film": {"value": "http://www.wikidata.org/entity/Q11"}, "y": {"value": "2024"}}
        for change in ({"film": {"value": "https://other.invalid/entity/Q11"}},
                       {"film": {"value": "Q11"}}, {"y": {"value": "2023"}}, {"y": {"value": 2024.5}},
                       {"ru": {"value": ["not a title"]}}, {"ru": {"value": " "}}, {"ru": None}):
            with self.subTest(field=next(iter(change))):
                self.assertIsNone(self.resolve([{**row, **change}]))
        for malformed in (None, {}, [None], [row, None], [], [row, row, row, row]):
            with self.subTest(rows=malformed):
                self.assertIsNone(self.resolve(malformed))

    def test_caption_edition_after_identity_lookup_rechecks_unabridged_labels_without_refetch(self):
        from src import editorial_cinema_press as press

        url = "https://" + press.DISNEY_PRESS + "/gallery/test"
        conflict = "The North (2001), film still"
        for bad in ((conflict, "Scene"), ("Scene", conflict), ("Scene " * 52 + conflict, "Scene"),
                    ("The North (2024)", "Actor (2001)")):
            for valid in (6, 7):
                with self.subTest(bad=bad, valid=valid):
                    labels = [("Scene", "Scene")] * valid + [bad]
                    assets = [f"https://{press.DISNEY_IMAGE_CDN}/v1/images/{i}.jpg" for i in range(len(labels))]
                    page = "<h1>The North</h1>" + "".join(
                        f'<li data-id="{i}" aria-label="Slide: {caption}"><img src="{assets[i]}" alt="{alt}">'
                        for i, (caption, alt) in enumerate(labels))
                    calls = []

                    def fetch(address, domains, **kwargs):
                        calls.append(address)
                        if address == url:
                            return page.encode()
                        if address.startswith(press.QUERY + "?"):
                            row = {"film": {"value": "http://www.wikidata.org/entity/Q11"}, "y": {"value": "2024"}}
                            return json.dumps({"results": {"bindings": [row]}}).encode()
                        self.assertIn(address, assets)
                        return address.encode()

                    expected = assets[:-1] if any(conflict in label for label in bad) else assets
                    if len(expected) < 7:
                        expected = []
                    with patch.object(press, "gallery_urls", return_value=[url]):
                        result = list(press.press_films(set(), fetch=fetch, decode=Mock()))
                    self.assertEqual(calls[0], url)
                    self.assertTrue(calls[1].startswith(press.QUERY + "?"))
                    self.assertEqual(calls[2:], expected)
                    self.assertEqual([s["asset_url"] for _, film in result for s in film["stills"]], expected)

    def test_disputed_gallery_url_cannot_be_cleared_by_another_caption_or_alt(self):
        from src import editorial_cinema_press as press

        url = "https://" + press.DISNEY_PRESS + "/gallery/test"
        assets = [f"https://{press.DISNEY_IMAGE_CDN}/v1/images/{i}.jpg" for i in range(8)]

        def slide(i, caption="Scene", alt="Scene"):
            return f'<li data-id="{i}" aria-label="Slide: {caption}{stamp}"><img src="{assets[i]}" alt="{alt}">'

        def fetch(address, domains, **kwargs):
            if address == url:
                return page.encode()
            if address.startswith(press.QUERY + "?"):
                row = {"film": {"value": "http://www.wikidata.org/entity/Q11"}, "y": {"value": "2024"}}
                return json.dumps({"results": {"bindings": [row]}}).encode()
            calls.append(address)
            return address.encode()

        for stamp in ("", " © 2024"):
            for valid in (6, 7):
                base = "<h1>The North</h1>" + "".join(slide(i) for i in range(valid))
                for extra, keep in ((slide(7, "Poster"), False), (slide(7, alt="Frame from The North II"), False),
                                    (slide(7, "The North (2001), film still"), False),
                                    (slide(7, "The North (2001 film), film still"), False),
                                    (slide(7, alt="«The North» [фильм, 2001]"), False),
                                    (slide(7, alt="The North (2024 film)"), True),
                                    (slide(7, alt="The North [2001]"), False), (slide(7), True),
                                    ("<div hidden>" + slide(7, "Poster") + "</div>", True)):
                    for pair in (slide(7) + extra, extra + slide(7)):
                        page, calls = base + pair, []
                        expected = assets[:valid] + ([assets[7]] if keep else [])
                        if len(expected) < 7:
                            expected = []
                        with self.subTest(page=pair, valid=valid), patch.object(
                                press, "gallery_urls", return_value=[url]):
                            result = list(press.press_films(set(), fetch=fetch, decode=Mock()))
                            self.assertEqual(calls, expected)
                            self.assertEqual([s["asset_url"] for _, film in result for s in film["stills"]], expected)

    def test_conflicting_release_years_never_start_image_downloads(self):
        from src import editorial_cinema_press as press

        url = "https://" + press.DISNEY_PRESS + "/gallery/test"
        page = "<h1>Test fixture Alpha</h1>" + "".join(
            f'<li data-id="{i}" aria-label="Slide: Scene © 2024">'
            f'<img src="https://lumiere-a.akamaihd.net/v1/images/{i}.jpg" alt="Scene">'
            for i in range(7))
        rows = [{"film": {"value": "http://www.wikidata.org/entity/Q11"}, "y": {"value": y}}
                for y in ("2022", "2024")]
        calls = []

        def fetch(address, domains, **kwargs):
            calls.append(address)
            if address == url:
                return page.encode()
            self.assertTrue(address.startswith(press.QUERY + "?"))
            return json.dumps({"results": {"bindings": rows}}).encode()

        known = {"Q10"}
        with patch.object(press, "gallery_urls", return_value=[url]):
            self.assertEqual(list(press.press_films(known, fetch=fetch, decode=Mock())), [])
        self.assertEqual(known, {"Q10"})
        self.assertEqual(len(calls), 2)


class PressBackoffTests(unittest.TestCase):
    def refresh(self, refused, at=1, *, stop=True):
        from collections import Counter
        from src import editorial_cinema_press as press

        counts = Counter()
        base = "https://" + press.DISNEY_PRESS
        page = "<h1>Test fixture Alpha</h1>" + "".join(
            f'<li data-id="{i}" aria-label="Slide: Scene © 2024">'
            f'<img src="https://lumiere-a.akamaihd.net/v1/images/{i}.jpg" alt="Scene">'
            for i in range(9))
        identity = {"film": {"value": "http://www.wikidata.org/entity/" + ONE["qid"]},
                    "y": {"value": "2024"}}

        def fetch(url, domains, **kwargs):
            if url == press.SITEMAP:
                return f"<loc>{base}/gallery-index.xml</loc>".encode()
            if url == base + "/gallery-index.xml":
                return "".join(f"<loc>{base}/gallery/test-{i}</loc>" for i in range(4)).encode()
            if url.startswith(base + "/gallery/"):
                key, raw = "gallery", page.encode()
            elif url.startswith(press.QUERY + "?"):
                key, raw = "identity", json.dumps({"results": {"bindings": [identity]}}).encode()
            else:
                self.assertEqual(urlsplit(url).hostname, press.DISNEY_IMAGE_CDN)
                key, raw = "photo", url.encode()
            counts[key] += 1
            if key == refused and counts[key] == at:
                raise ProviderError("http_429_quota_or_rate_limit" if stop else "connection_failed", stop=stop)
            return raw

        store, archive = Store(), Mock(return_value=[])
        original = press.press_films
        with patch.object(press, "press_films", side_effect=lambda known, **kw: original(
                known, fetch=fetch, decode=lambda raw: None, **kw)):
            result = refresh_catalogue(store, sources=(("commons_film", (), archive, None),), press=True)
        records = json.loads(store.data.get("sources/cinema.json", b"{}"))
        self.assertEqual(result["added"], len(records))
        return counts, archive.call_count, records.get(ONE["qid"], {}).get("stills", [])

    def test_invalid_sitemap_links_are_filtered_locally_before_provider_calls(self):
        from src import editorial_cinema_press as press

        base = "https://" + press.DISNEY_PRESS
        calls = []

        def fetch(url, domains, **kwargs):
            calls.append(url)
            if url == press.SITEMAP:
                return f"<loc>https://[bad-url</loc><loc>{base}/approved.xml</loc>".encode()
            self.assertEqual(url, base + "/approved.xml")
            return (f"<loc>{base}/gallery/valid</loc><loc>https://other.invalid/gallery/no</loc>"
                    f"<loc>{base}/not/gallery/no</loc><loc>{base}:bad/gallery/no</loc>").encode()

        self.assertEqual(press.gallery_urls(fetch), [base + "/gallery/valid"])
        self.assertEqual(calls, [press.SITEMAP, base + "/approved.xml"])

    def test_explicit_stop_ends_only_dependent_lookups(self):
        for target in ("gallery", "identity", "photo"):
            with self.subTest(target=target):
                calls, archive, rows = self.refresh(target)
                self.assertEqual(calls[target], 1)
                self.assertEqual(calls["gallery"], 1)
                # The archive also uses Wikidata, but neither Disney host.
                self.assertEqual(archive, int(target != "identity"))
                self.assertEqual(rows, [])

    def test_refusal_keeps_complete_verified_sets_only(self):
        for target, at, size in (("photo", 7, 0), ("photo", 8, 7), ("identity", 2, 9), ("gallery", 2, 9)):
            with self.subTest(target=target, at=at):
                calls, archive, rows = self.refresh(target, at)
                self.assertEqual(calls[target], at)
                self.assertEqual(calls["gallery"], 1 if target == "photo" else 2)
                self.assertEqual(archive, int(target != "identity"))
                self.assertEqual(len({r["sha256"] for r in rows}), size)
                self.assertTrue(all(r["qid"] == ONE["qid"] and r["year"] == ONE["year"] for r in rows))

    def test_transient_error_skips_one_item_not_the_whole_gallery(self):
        for target in ("gallery", "identity", "photo"):
            with self.subTest(target=target):
                calls, archive, rows = self.refresh(target, stop=False)
                self.assertGreater(calls[target], 1)
                self.assertEqual(archive, 1)
                self.assertEqual(len(rows), 8 if target == "photo" else 9)

    def test_searchlight_keeps_valid_prefix_and_skips_foreign_links_without_stopping_the_host(self):
        source = "https://press.searchlightpictures.com/test-film"
        root = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/"
        assets = [root + str(i) + ".jpg" for i in range(9)]
        slides = "".join(
            f'<img src="{asset}"><div class="swiper-lazy-preloader"></div></div>'
            '<div class="caption swiper-no-swiping">Person in Test fixture Alpha. © 2024</div>'
            for asset in ["https://other.invalid/unused.jpg", *assets])
        for stop in (True, False):
            downloads = []

            def fetch(url, domains, **kw):
                if url == source:
                    return slides.encode()
                self.assertIn(url, assets)
                downloads.append(url)
                if len(downloads) == 3:
                    raise ProviderError("test_refusal", stop=stop)
                return url.encode()

            with self.subTest(stop=stop), patch("src.editorial_cinema_press.review_source_urls", return_value=[source]):
                rows = searchlight_stills(ONE, fetch=fetch, decode=lambda raw: None)
                self.assertEqual(downloads, assets[:3] if stop else assets)
                self.assertEqual([r["asset_url"] for r in rows], assets[:2] if stop else assets[:2] + assets[3:])


class FreshArchiveQueueTests(unittest.TestCase):
    @staticmethod
    def candidate(entry, qid):
        # Distinct films sharing one provider, not a conflict within a film.
        return {**entry, "qid": qid, "stills": [{**row, "qid": qid} for row in entry["stills"]]}

    @staticmethod
    def archive():
        entry, files = private_entry(ONE)
        entry["source_page"] = "https://archive.org/details/fixture"
        license_url = "https://creativecommons.org/publicdomain/mark/1.0/"
        for row in entry["stills"]:
            row.update(source_type="internet_archive_film", source_page=entry["source_page"],
                       asset_url="https://archive.org/download/fixture/Full.mp4",
                       license="Public Domain Mark", license_url=license_url)
        metadata = {"metadata": {"identifier": "fixture", "title": ONE["title"], "mediatype": "movies",
                                 "description": "A sufficiently long synthetic film description.",
                                 "licenseurl": license_url}, "files": [{"name": "Full.mp4", "size": "1200000"}]}
        return entry, files, metadata

    def test_preflight_filters_stale_archive_links_before_the_plan_and_can_recover(self):
        for problem in ("private", "missing", "licence", "detached", "different_page"):
            entry, files, metadata = self.archive()
            good = json.dumps(metadata).encode()
            original = json.dumps({ONE["qid"]: entry}).encode()
            if problem == "private":
                metadata["files"][0]["private"] = True
            if problem == "missing":
                metadata["files"] = []
            if problem == "licence":
                metadata["metadata"]["licenseurl"] = "https://creativecommons.org/publicdomain/zero/1.0/"
            if problem == "detached":
                del entry["source_page"]
            if problem == "different_page":
                entry["stills"][3]["source_page"] = "https://archive.org/details/another"
            store = Store()
            store.data.update(files)
            store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: entry}).encode()
            spend = Mock(image_price=0)
            spend.chat.side_effect = ReachedPlan()
            with (self.subTest(problem=problem), patch("src.editorial_cinema_sources.supplement"),
                  patch("src.editorial_zen_executor.archive_film_identity", return_value={"film": {"years": [2024]}}),
                  patch("src.editorial_cinema.request", return_value=json.dumps(metadata).encode()) as read):
                session = executor(store)
                with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                    plan(session, spend)
                spend.chat.assert_not_called()
                self.assertIsNone(session.read("inputs/cinema-sources.json"))
                self.assertEqual(read.call_count, int(problem != "detached"))
                store.data["sources/cinema.json"] = original
                read.return_value = good
                with self.assertRaises(ReachedPlan):
                    plan(executor(store), spend)
                spend.chat.assert_called_once()
                self.assertIn(ONE["qid"], spend.chat.call_args.args[3])

    def test_identity_refusal_stops_all_dependent_lookups_only_for_this_session(self):
        entry, files, metadata = self.archive()
        store = Store()
        store.data.update(files)
        key = "sources/cinema.json"
        store.data[key] = json.dumps({f"Q{n}": self.candidate(entry, f"Q{n}") for n in range(1, 13)}).encode()
        session = executor(store)
        with (patch("src.editorial_zen_executor.archive_film_identity",
                    side_effect=ProviderError("http_429_quota_or_rate_limit", stop=True)) as verify,
              patch("src.editorial_cinema.request", side_effect=AssertionError("archive")),
              patch("src.editorial_cinema_sources.request", side_effect=AssertionError("fresh IDs"))):
            self.assertEqual(session.cinema_registry(), {})
            self.assertEqual(session.cinema_registry(), {})
            verify.assert_called_once()
            self.assertEqual(session.shared_asset.stopped, {"www.wikidata.org"})
            self.assertIsNone(session.read("inputs/cinema-sources.json"))
        store.data[key] = json.dumps({ONE["qid"]: entry}).encode()
        with (patch("src.editorial_zen_executor.archive_film_identity", return_value={"film": {"years": [2024]}}),
              patch("src.editorial_cinema.request", return_value=json.dumps(metadata).encode()) as read):
            self.assertIn(ONE["qid"], executor(store).cinema_registry())
            read.assert_called_once()

    def test_archive_refusal_does_not_hide_existing_independent_material_or_repeat(self):
        entry, _, _ = self.archive()
        independent, files = private_entry(TWO)
        for stop in (True, False):
            store = Store()
            store.data.update(files)
            entries = {f"Q{n}": self.candidate(entry, f"Q{n}") for n in range(1, 13)}
            entries[TWO["qid"]] = independent
            store.data["sources/cinema.json"] = json.dumps(entries).encode()
            session = executor(store)
            with (self.subTest(stop=stop),
                  patch("src.editorial_zen_executor.archive_film_identity",
                        return_value={"film": {"years": [2024]}}) as verify,
                  patch("src.editorial_cinema.request", side_effect=ProviderError("synthetic", stop=stop)) as read,
                  patch("src.editorial_cinema_sources.request", side_effect=AssertionError("unexpected discovery"))):
                result = session.cinema_registry()
                self.assertEqual(list(result), [TWO["qid"]])
                self.assertEqual(read.call_count, 1 if stop else 12)
                self.assertEqual(verify.call_count, read.call_count)
                self.assertEqual(session.shared_asset.stopped, {"archive.org"} if stop else set())

    def test_one_archive_can_still_supply_the_other_film_after_a_refusal(self):
        archive, files, archive_doc = self.archive()
        commons, other_files = private_entry(TWO)
        commons["source_page"] = "https://commons.wikimedia.org/wiki/File:Second.webm"
        for row in commons["stills"]:
            row.update(source_type="commons_film", source_page=commons["source_page"],
                       asset_url="https://upload.wikimedia.org/wikipedia/commons/a/a1/Second.webm",
                       license="Public domain", license_url="https://commons.wikimedia.org/wiki/Commons:Licensing#Public_domain")
        meta = {"ImageDescription": {"value": "Synthetic description of the separate second film."},
                "LicenseShortName": {"value": "Public domain"}}
        info = {"url": commons["stills"][0]["asset_url"], "descriptionurl": commons["source_page"],
                "size": 5000, "mime": "video/webm", "extmetadata": meta}
        commons_doc = {"query": {"pages": [{"ns": 6, "title": "File:Second.webm", "imageinfo": [info]}]}}
        docs = {"commons.wikimedia.org": commons_doc, "archive.org": archive_doc}
        for refused, available in ((archive, commons), (commons, archive)):
            host = urlsplit(refused["source_page"]).hostname
            allowed = urlsplit(available["source_page"]).hostname
            store = Store()
            store.data.update(files)
            store.data.update(other_files)
            rows = {refused["qid"]: refused, "Q993": self.candidate(refused, "Q993"),
                    available["qid"]: available}
            store.data["sources/cinema.json"] = json.dumps(rows).encode()
            session = executor(store)
            calls = []

            def metadata(url, *args, **kwargs):
                calls.append(urlsplit(url).hostname)
                if calls[-1] == host:
                    raise ProviderError("http_403_forbidden", stop=True)
                return json.dumps(docs[calls[-1]]).encode()

            def identity(qid, row):
                return {"film": {"years": [row["year"]]}}

            with (self.subTest(host=host), patch("src.editorial_zen_executor.archive_film_identity",
                                                 side_effect=identity) as verify,
                  patch("src.editorial_cinema.request", side_effect=metadata),
                  patch("src.editorial_cinema_sources.request", side_effect=AssertionError("unexpected discovery"))):
                self.assertEqual(list(session.cinema_registry()), [available["qid"]])
                self.assertEqual(calls, [host, allowed])
                self.assertEqual(verify.call_count, 2)
                self.assertEqual(session.shared_asset.stopped, {host})

    def test_archive_plan_waits_for_current_year_premiere_without_pinning_the_failed_attempt(self):
        from datetime import date

        class Today(date):
            @classmethod
            def today(cls):
                return cls(2025, 6, 1)

        entry, files, metadata = self.archive()
        entry["year"] = 2025
        for row in entry["stills"]:
            row["year"] = 2025
        store = Store()
        store.data.update(files)
        store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: entry}).encode()
        spend = Mock(image_price=0)
        spend.chat.side_effect = ReachedPlan()
        with (patch("src.editorial_cinema.date", Today), patch("src.editorial_cinema_sources.supplement"),
              patch("src.editorial_zen_executor.archive_film_identity") as identity,
              patch("src.editorial_cinema.request", return_value=json.dumps(metadata).encode()) as describe):
            for dates in ([], ["2025-06-02"], ["2024-06-01"]):
                identity.return_value = {"film": {"years": [2025], "release_dates": dates}}
                session = executor(store)
                with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                    plan(session, spend)
                self.assertIsNone(session.read("inputs/cinema-sources.json"))
                describe.assert_not_called()
                spend.chat.assert_not_called()
            identity.return_value = {"film": {"years": [2025], "release_dates": ["2025-06-01"]}}
            with self.assertRaises(ReachedPlan):
                plan(executor(store), spend)
            describe.assert_called_once()
            spend.chat.assert_called_once()

    def test_paid_archive_snapshot_is_not_rechecked_or_rewritten(self):
        entry, _, _ = self.archive()
        frozen = json.dumps({ONE["qid"]: entry}, indent=2).encode()
        session = executor(Store())
        session.save("inputs/cinema-sources.json", frozen)
        session.save("requests/plan.json", b"synthetic")
        with (patch("src.editorial_zen_executor.archive_film_identity", side_effect=AssertionError("lookup")),
              patch("src.editorial_cinema.request", side_effect=AssertionError("metadata"))):
            self.assertEqual(session.cinema_registry(), json.loads(frozen))
        self.assertEqual(session.read("inputs/cinema-sources.json"), frozen)
        self.assertIsNone(session.read("inputs/cinema-sources-refreshed.json"))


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

    def test_original_titles_are_distinct_in_fresh_plans_and_frozen_on_replay(self):
        from src.editorial_routerai_two_articles import CINEMA_CONTRACT, cinema_source_version, json_bytes

        candidate = film(ONE["qid"], "朝の海 7", 2024)
        history = ["夜の町 ７ (2024)"]
        for version, marker in ((1, ".json"), (2, ".generation.json"), (3, ".claudy-before.json")):
            with self.subTest(version=version):
                store = Store()
                library = {}
                for row in (candidate, TWO):
                    library[row["qid"]], files = private_entry(row)
                    store.data.update(files)
                store.data["sources/cinema-library.json"] = json.dumps(library).encode()
                session = executor(store)
                session.save("inputs/cinema-plan-titles.json", json.dumps(history).encode())
                if version < 3:
                    session.save(CINEMA_CONTRACT, json_bytes({"schema": f"zen-core/cinema-review-source-v{version}"}))

                def proposed(checkpoint):
                    spend = Mock(image_price=0)
                    spend.chat.side_effect = ReachedPlan()
                    with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
                        with self.assertRaises(ReachedPlan):
                            plan(checkpoint, spend, history)
                    spend.chat.assert_called_once()
                    return spend.chat.call_args

                first = proposed(session)
                self.assertEqual(cinema_source_version(session), version)
                self.assertEqual(candidate["qid"] in first.args[3], version == 3)
                self.assertIn(TWO["qid"], first.args[3])
                self.assertEqual("двух разных издателей" in first.args[3], version >= 2)
                session.save("requests/plan" + marker, b"frozen")
                saved = session.read("inputs/cinema-review-options.json")
                del store.data["sources/cinema-library.json"]
                again = Session(CloudCore(store), "test/cinema/1")
                self.assertEqual(proposed(again), first)
                self.assertEqual(again.read("inputs/cinema-review-options.json"), saved)

    def test_title_identity_contract_keeps_the_two_publisher_requirement(self):
        from src.editorial_routerai_two_articles import CINEMA_CONTRACT, json_bytes

        for version, required in ((1, 1), (2, 2), (3, 2)):
            with self.subTest(version=version):
                store = Store()
                row, files = private_entry(ONE)
                store.data.update(files)
                store.data["sources/cinema-library.json"] = json.dumps({ONE["qid"]: row}).encode()
                session = executor(store)
                if version < 3:
                    session.save(CINEMA_CONTRACT, json_bytes({"schema": f"zen-core/cinema-review-source-v{version}"}))
                spend = Mock(image_price=0)
                spend.chat.return_value = json.dumps({"source_topic": ONE["title"], "title": "Свет в окне",
                                                       "assignment": "Подготовь обзор синтетического фильма."})
                with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")), \
                        patch("src.editorial_routerai_two_articles.film_evidence", side_effect=ReachedPlan) as verify:
                    with self.assertRaises(ReachedPlan):
                        plan(session, spend)
                spend.chat.assert_called_once()
                verify.assert_called_once()
                self.assertEqual(verify.call_args.kwargs["require_review_sources"], required)
                self.assertTrue(callable(verify.call_args.kwargs["fetch"]))

    def test_alternative_film_does_not_retry_a_refused_review_host(self):
        from src.editorial_cinema import evidence
        from src.editorial_http import provider_http_error
        from src.editorial_routerai_two_articles import CINEMA_SOURCE_REPLACEMENT

        store = Store()
        library = {}
        for film in (ONE, TWO):
            library[film["qid"]], files = private_entry(film)
            store.data.update(files)
        store.data["sources/cinema-library.json"] = json.dumps(library).encode()
        session, spend = executor(store), Mock(image_price=0)
        base = "https://www.rogerebert.com/"
        spend.chat.return_value = json.dumps({"source_topic": ONE["title"], "title": "Свет в окне",
                                              "assignment": "Подготовь обзор синтетического фильма.",
                                              "sources": [base + "submitted"]})

        def urls(movie, *_):
            return [base + movie["qid"]]

        def verify(proposal, registry, **kwargs):
            item = library[proposal["qid"]]
            identity = {"film": {**item, "years": [item["year"]], "cast": ["Actor"], "directors": ["Director"]},
                        "documents": [{"url": "https://www.wikidata.org/wiki/" + item["qid"], "text": "Catalogue"}]}
            return evidence(proposal, registry, resolver=lambda *_: identity, **kwargs)

        with patch("src.editorial_routerai_two_articles.film_evidence", side_effect=verify) as check, \
                patch("src.editorial_cinema.review_source_urls", side_effect=urls), \
                patch("src.editorial_routerai_two_articles.review_source_urls", side_effect=urls), \
                patch("src.editorial_cinema_sources.request", side_effect=AssertionError("other network")), \
                patch("src.editorial_review.request", side_effect=provider_http_error(429)) as get:
            with self.assertRaisesRegex(Blocked, "cinema_review_source_depth_missing"):
                plan(session, spend)
        self.assertEqual([c.args[0]["qid"] for c in check.call_args_list], [ONE["qid"], TWO["qid"]])
        self.assertEqual([c.args[0] for c in get.call_args_list], [base + "submitted"])
        spend.chat.assert_called_once()
        self.assertIsNone(session.read(CINEMA_SOURCE_REPLACEMENT))

    def test_lost_policy_never_changes_a_frozen_request_into_an_older_prompt(self):
        from src.editorial_routerai_two_articles import CINEMA_CONTRACT, CINEMA_REVIEW_OPTIONS, json_bytes

        title_pin = "inputs/title-audit-contract.json"
        for version in (1, 2, 3):
            for lost, reason in ((CINEMA_CONTRACT, "cinema_options_contract_missing"),
                                 (title_pin, "cinema_title_contract_missing")):
                with self.subTest(version=version, lost=lost):
                    store = Store()
                    session = executor(store)
                    if lost != CINEMA_CONTRACT:
                        session.save(CINEMA_CONTRACT, json_bytes({"schema": f"zen-core/cinema-review-source-v{version}"}))
                    if lost != title_pin:
                        session.save(title_pin, json_bytes({"schema": "zen-core/title-audit-contract-v1"}))
                    session.save(CINEMA_REVIEW_OPTIONS, json_bytes([ONE]))
                    session.save("requests/plan.claudy-before.json", b"unresolved")
                    before = dict(store.data)
                    spend = Mock(image_price=0)
                    with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")):
                        with self.assertRaisesRegex(UnsafeToTest, reason):
                            plan(session, spend)
                    spend.chat.assert_not_called()
                    self.assertEqual(store.data, before)

    def test_original_title_agrees_in_filter_correction_and_atomic_claim(self):
        from src.editorial_routerai_two_articles import cinema_key, pinned_cinema_source_contract
        from src.editorial_zen_core import CoreBlocked

        for previous, same, other in (("朝の海 7", "朝の海 ７", "夜の町 7"),
                                      ("映画 Alpha", "映画 ALPHA", "資料 Alpha"),
                                      ("कला", "कला", "कली"), ("Été", "E\u0301te\u0301", "Té")):
            with self.subTest(previous=previous):
                session = executor(Store())
                self.assertEqual(pinned_cinema_source_contract(session), 3)

                def prior(core):
                    core.submit({"id": "other", "mode": "autonomous", "plan": {
                        "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}})
                    core.register_title("other/cinema/1", "cinema", f"{previous} (2024)")

                session.core.access(prior, change=True)
                duplicate = film(ONE["qid"], same, 2024)
                candidate = film(TWO["qid"], other, 2024)
                options = [duplicate, candidate]
                self.assertEqual(session.cinema_unused_options(options), [candidate])
                self.assertIsNone(session.cinema_correction_options(candidate, options))
                self.assertEqual(session.cinema_correction_options(duplicate, options), [candidate])
                with self.assertRaisesRegex(CoreBlocked, "duplicate_topic"):
                    session.register_topic(cinema_key(duplicate))
                session.register_topic(cinema_key(candidate))
                session.register_topic(cinema_key(candidate))
                self.assertEqual(session.core.access(lambda c: c.title_history("other/cinema/1", "cinema")),
                                 [cinema_key(candidate)])

    def test_invalid_film_index_stops_before_discovery_or_plan_on_initial_and_paid_reads(self):
        from src.editorial_zen_core import CoreBlocked

        entry, files = private_entry(ONE)
        qid = ONE["qid"]

        def encoded(**changes):
            return json.dumps({qid: {**entry, **changes}}).encode()

        good = encoded()
        invalid = (b"{", b"[]", b'{"Q1":null}', encoded(year=True), encoded(stills=None), encoded(source_page=[]),
                   encoded(title=" "), encoded(original_title=""), encoded(qid=TWO["qid"]),
                   encoded(film_id=TWO["qid"]), b'{"' + qid.encode() + b'":null,' + good[1:],
                   good.replace(b'"license":', b'"license":"denied","license":', 1))
        for source in ("fresh", "paid", "refreshed"):
            for number, raw in enumerate(invalid):
                with self.subTest(source=source, number=number):
                    store = Store()
                    store.data.update(files)
                    session = executor(store)
                    if source == "fresh":
                        reason = "cinema_source_registry_invalid"
                        store.data["sources/cinema.json"] = raw
                    else:
                        reason = "cinema_source_checkpoint_invalid"
                        session.save("requests/plan.json", b"{}")
                        session.save("inputs/cinema-sources.json", raw if source == "paid" else good)
                        if source == "refreshed":
                            session.save("inputs/cinema-sources-refreshed.json", raw)
                    before = dict(store.data)
                    spend = Mock(image_price=0)
                    with (patch("src.editorial_cinema_sources.supplement", side_effect=AssertionError("search")),
                          patch("src.editorial_cinema_sources.request", side_effect=AssertionError("remote")),
                          patch("src.editorial_zen_executor.archive_film_identity", side_effect=AssertionError("ID"))):
                        with self.assertRaisesRegex(CoreBlocked, reason):
                            plan(session, spend)
                    spend.chat.assert_not_called()
                    for key, value in before.items():
                        if key != "ledger.sqlite":
                            self.assertEqual(store.data[key], value)
                    if source != "refreshed":
                        self.assertIsNone(session.read("inputs/cinema-sources-refreshed.json"))

    def test_ambiguous_optional_film_never_displaces_an_independent_kit(self):
        first, _ = private_entry(ONE)
        second, _ = private_entry(TWO)
        second.pop("qid")  # Legacy rows can be keyed only by the outer identifier.
        raw = json.dumps({ONE["qid"]: first, TWO["qid"]: second}).encode()
        for bad in (b'{"' + ONE["qid"].encode() + b'":null,' + raw[1:],
                    raw.replace(b'"license":', b'"license":"denied","license":', 1),
                    json.dumps({ONE["qid"]: {**first, "qid": TWO["qid"]}, TWO["qid"]: second}).encode()):
            registry = {}
            merge_library(registry, bad)
            self.assertEqual(list(registry), [TWO["qid"]])
            self.assertEqual(registry[TWO["qid"]]["stills"], second["stills"])

    def test_saved_review_and_correction_are_subsets_of_the_verified_film_list(self):
        from src.editorial_routerai_two_articles import CINEMA_CONTRACT, CINEMA_REVIEW_OPTIONS, json_bytes
        from src.editorial_zen_core import CoreBlocked

        third = film("Q60000003", "Third fixture", 2023)
        registry = {row["qid"]: private_entry(row)[0] for row in (ONE, TWO, third)}
        first, second, last = [{k: v for k, v in row.items() if k != "stills"} for row in (ONE, TWO, third)]
        second["reviewSources"] = ["https://example.invalid/saved"]
        full = json_bytes([second, first, last])
        good = json_bytes([second])
        reply = json.dumps({"source_topic": first["title"], "title": "Synthetic", "assignment": "A film review."})
        invalid = [b"{", b"null", b"[]", json_bytes(second), json_bytes([second, second]),
                   good.replace(b'"qid":', b'"qid":"Q5","qid":', 1),
                   json_bytes([{**second, "qid": "Q5"}]), json_bytes([{**second, "title": "Another film"}]),
                   json_bytes([{**second, "year": float(second["year"])}]),
                   json_bytes([{**second, "reviewSources": "mixed"}]), json_bytes([{**second, "extra": True}]),
                   json_bytes([last, second])]
        for correction in (False, True):
            cases = invalid.copy()
            if correction:
                cases.extend([json_bytes([first]), json_bytes([{**second, "reviewSources": ["https://example.invalid/new"]}])])
            for index, raw in enumerate([good, *cases]):
                with self.subTest(correction=correction, index=index):
                    session = executor(Store())
                    session.cinema_registry = Mock(return_value=registry)
                    session.save(CINEMA_CONTRACT, json_bytes({"schema": "zen-core/cinema-review-source-v3"}))
                    session.save("inputs/title-audit-contract.json", json_bytes({"schema": "zen-core/title-audit-contract-v1"}))
                    session.save("requests/plan.json", b"synthetic")
                    session.save(CINEMA_REVIEW_OPTIONS, full if correction else raw)
                    key = "inputs/cinema-correction-options.json" if correction else CINEMA_REVIEW_OPTIONS
                    if correction:
                        session.save(key, raw)
                    spend = Mock(image_price=0)
                    spend.chat.side_effect = [reply, ReachedPlan()] if correction else [ReachedPlan()]
                    with (patch("src.editorial_routerai_two_articles.cinema_options_with_headroom",
                                side_effect=AssertionError("ranking")),
                          patch("src.editorial_routerai_two_articles.review_source_urls",
                                side_effect=AssertionError("lookup"))):
                        if index:
                            reason = "cinema_correction_options_invalid" if correction else "cinema_review_options_invalid"
                            with self.assertRaisesRegex((CoreBlocked, UnsafeToTest), reason):
                                plan(session, spend)
                            self.assertEqual(spend.chat.call_count, int(correction))
                        else:
                            with self.assertRaises(ReachedPlan):
                                plan(session, spend)
                            self.assertEqual(spend.chat.call_count, 1 + int(correction))
                            self.assertIn("https://example.invalid/saved", spend.chat.call_args.args[3])
                    self.assertEqual(session.read(key), raw)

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

    def test_both_still_sources_keep_original_script_and_never_just_a_sequel_number(self):
        source = "https://press.searchlightpictures.com/test-film"
        asset = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/frame.jpg"
        for title, caption, valid in (("朝の海", "朝の海", True), ("朝の海", "夜の町", False),
                                      ("朝の海 7", "夜の町 7", False), ("朝の海 7", "朝の海 70", False),
                                      ("朝の海 7", "朝の海 ７", True), ("Été", "E\u0301te\u0301", True),
                                      ("कला", "कला", True), ("कला", "कली", False),
                                      ("Клён", "Клен", True), ("!!!", "!!!", False),
                                      ("The North", "The North 2", False), ("The North", "The North II", False),
                                      ("The North", "The North: Part Two", False),
                                      ("The North", "The North: The Return", False),
                                      ("The North", "The North (2001)", False),
                                      ("朝の海", "朝の海 ７", False), ("Клён", "Клен: Часть вторая", False),
                                      ("The North 2", "The North ２", True),
                                      ("The North: Part Two", "The North: Part Two", True),
                                      ("Moon 2049", "Moon 2049", True), ("A. B. C.", "A. B. C.", True)):
            with self.subTest(title=title, caption=caption):
                row = film(ONE["qid"], title, 2024)
                slide = (f'<img src="{asset}"><div class="swiper-lazy-preloader"></div></div>'
                         f'<div class="caption swiper-no-swiping">Person in {caption}. © 2024</div>')
                candidate = page(row, 1, description=f"Film still from {caption} (2024)")
                downloads = []

                def fetch(url, *args, **kwargs):
                    self.assertNotEqual(title, "!!!", "no lookup for an empty title key")
                    if url == source:
                        return slide.encode()
                    if urlsplit(url).hostname == "commons.wikimedia.org":
                        return json.dumps({"query": {"pages": {"1": candidate}}}).encode()
                    downloads.append(url)
                    return jpg(1)

                with patch("src.editorial_cinema_press.review_source_urls", return_value=[source]):
                    press = searchlight_stills(row, fetch=fetch, decode=lambda _: None)
                commons = list(commons_stills(row, fetch))
                self.assertEqual((len(press), len(commons)), (int(valid), int(valid)))
                self.assertEqual(downloads, [asset, candidate["imageinfo"][0]["url"]] if valid else [])
                if valid:
                    self.assertEqual(press[0]["original_title"], title)
                    self.assertEqual(commons[0][0]["original_title"], title)

    def test_new_caption_matching_never_rebuilds_paid_sources_or_evidence(self):
        for planned, saved, suffix in (("Été", "E\u0301te\u0301", ".json"),
                                       ("朝の海 ７", "朝の海 7", ".generation.json"),
                                       ("कला", "कला", ".claudy-before.json")):
            with self.subTest(title=planned, marker=suffix):
                store = Store()
                row = film(ONE["qid"], saved, 2024)
                entry, files = private_entry(row)
                store.data.update(files)
                session = executor(store)
                evidence = cinema_snapshot(row)
                request = {**row, "original_title": planned, "format": "review", "spoilers": False}
                pinned = {"inputs/cinema-sources.json": json.dumps({row["qid"]: entry}).encode(),
                          "inputs/cinema-evidence.json": json.dumps(evidence).encode(),
                          "requests/plan" + suffix: b"frozen", "requests/draft" + suffix: b"frozen"}
                for path, data in pinned.items():
                    session.save(path, data)
                verify = Mock(side_effect=AssertionError("paid replay"))
                with patch("src.editorial_cinema_sources.request", side_effect=AssertionError("no fetch")):
                    registry = session.cinema_registry()
                    self.assertEqual(registry[row["qid"]], entry)
                    self.assertEqual(session.cinema_evidence(request, registry, verify), evidence)
                verify.assert_not_called()
                self.assertEqual({path: session.read(path) for path in pinned}, pinned)
                self.assertIsNone(session.read("inputs/cinema-sources-refreshed.json"))

    def test_only_the_matching_seven_frame_kit_can_reach_planning(self):
        row = film(ONE["qid"], "朝の海 7", 2024)
        for caption, valid in (("朝の海 7", True), ("夜の町 7", False)):
            with self.subTest(caption=caption):
                store = Store()
                store.data["sources/cinema.json"] = json.dumps({row["qid"]: row}).encode()
                session = executor(store, row["qid"])
                spend = Mock(image_price=0)
                spend.chat.side_effect = ReachedPlan()
                downloads = []

                def transport(url, *args, **kwargs):
                    if urlsplit(url).hostname == "commons.wikimedia.org":
                        pages = {i: page(row, i, description=f"Film still from {caption} (2024)") for i in range(7)}
                        return json.dumps({"query": {"pages": pages}}).encode()
                    downloads.append(url)
                    return api(url, *args, **kwargs)

                with patch("src.editorial_cinema_sources.request", side_effect=transport):
                    if valid:
                        with self.assertRaises(ReachedPlan):
                            plan(session, spend)
                        spend.chat.assert_called_once()
                        self.assertEqual(len(downloads), 7)
                        saved = json.loads(session.read("inputs/cinema-sources.json"))[row["qid"]]
                        self.assertEqual(len(saved["stills"]), 7)
                        self.assertEqual(saved["original_title"], row["original_title"])
                    else:
                        with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                            plan(session, spend)
                        spend.chat.assert_not_called()
                        self.assertEqual(downloads, [])
                        self.assertIsNone(session.read("inputs/cinema-sources.json"))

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

    def test_gallery_skips_an_explicitly_different_film_or_part_in_either_caption(self):
        def slide(i, caption="Scene", alt="Scene"):
            return (f'<li data-id="{i}" aria-label="Slide: {caption} © 2024">'
                    f'<img src="https://lumiere-a.akamaihd.net/v1/images/{i}.jpg" alt="{alt}">')

        valid = ("<h1>The North</h1>" + "".join(slide(i) for i in range(5))
                 + slide(5, "Film still from The North | Photo by Fixture")
                 + slide(6, alt="Кадр из фильма «The North» (2024)"))
        expected = parse_gallery(valid)
        self.assertEqual(len(expected["stills"]), 7)
        for bad in ("Film still from Another Movie", "Film still from The North II",
                    "Кадр из фильма «The North: Часть вторая»", "Frame from The North 3",
                    "Movie still from The North (2001)", "Still of The North II (2024)",
                    "The North II (2024), film still", "Кинокадр из фильма «The North 2» (2024)",
                    "The North (2001), film still", "The North [2001], movie still",
                    "«The North» (２００１), кинокадр"):
            with self.subTest(bad=bad):
                self.assertEqual(parse_gallery(valid + slide(7, bad) + slide(8, alt=bad)), expected)
                self.assertIsNone(parse_gallery(valid.replace("Film still from The North", bad)))

    def test_explicit_cast_credit_accepts_the_full_title_before_credit_and_rejects_a_sequel(self):
        from src.editorial_cinema import still_title_consistent

        for name in ("North", "North II", "North: Part Two", "North 2024", "A Film in Paris"):
            with self.subTest(name=name):
                self.assertTrue(still_title_consistent(name, f"Person in {name}. Photo by Fixture. © 2024",
                                                       2024, cast=True))
                self.assertTrue(still_title_consistent(name, f"Film still from {name}, starring a cast member",
                                                       2024))
                self.assertFalse(still_title_consistent(name, f"Person in {name} 2. © 2024", 2024, cast=True))
                self.assertFalse(still_title_consistent(name, f"Кадр из фильма «{name} 2» (2024)", 2024))
        self.assertTrue(still_title_consistent("Été", "Scene on the beach © 2024", 2024))
        self.assertTrue(still_title_consistent("The North", "Film still from the 2024 film The North", 2024))
        self.assertTrue(still_title_consistent("The North", "The North (2024), film still", 2024))

    def test_title_year_conflict_beats_copyright_before_any_commons_asset_request(self):
        from src.editorial_cinema import still_title_consistent

        entry = film(ONE["qid"], "The North", 2024)
        for note in ("The North (2001), film still", "The North [2001], movie still",
                     "The North (2001 film), film still", "«The North» (фильм, 2001), кинокадр",
                     "«The North» (２００１), кинокадр"):
            item = page(entry, 1, description=note + " © 2024")
            calls = []

            def fetch(url, *args, **kwargs):
                calls.append(urlsplit(url).hostname)
                self.assertEqual(calls, ["commons.wikimedia.org"])
                return json.dumps({"query": {"pages": {"1": item}}}).encode()

            with self.subTest(note=note):
                self.assertEqual(list(commons_stills(entry, fetch)), [])
                self.assertEqual(calls, ["commons.wikimedia.org"])

        for title, caption in (("The North", "The North (2024), film still | Photo by Another (2001)"),
                               ("The North", "The North (фильм, 2024), кинокадр | The North (2001 film)"),
                               ("The North", "The North (2001 votes), film still © 2024"),
                               ("The North", "Archive (2001), The North (2024), film still"),
                               ("Moon 2049", "Moon 2049, film still © 2024"),
                               ("Room (1984)", "Room (1984) [2024], film still")):
            with self.subTest(title=title):
                self.assertTrue(still_title_consistent(title, caption, 2024))

    def test_incomplete_slides_never_borrow_a_neighboring_image_or_label(self):
        root = "https://lumiere-a.akamaihd.net/v1/images/"

        def slide(n, label="Scene", image=True, close=True):
            media = f'<img src="{root}{n}.jpg" alt="Scene">' if image else ""
            return f'<li data-id="{n}" aria-label="Slide: {label} © 2024">' + media + ("</li>" if close else "")

        valid = "<h1>Test fixture Alpha</h1>" + "".join(slide(i) for i in range(7))
        expected = parse_gallery(valid)
        for broken in (slide(7, image=False), slide(7, image=False, close=False),
                       slide(7).replace(' alt="Scene"', ""), slide(7).replace(" src=", " data-src="),
                       slide(7).replace(" alt=", " data-alt=")):
            with self.subTest(broken=broken):
                self.assertEqual(parse_gallery(valid + broken + slide(8, "Trailer")), expected)
                self.assertEqual(parse_gallery(valid + broken + slide(8)), parse_gallery(valid + slide(8)))
        self.assertIsNone(parse_gallery(valid + slide(8, image=False).replace("2024", "2023")))

    def test_disputed_press_url_is_excluded_in_either_order_before_any_download(self):
        source = "https://press.searchlightpictures.com/test-film"
        root = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/"
        valid = "Person in Test fixture Alpha. © 2024"

        def card(n, text=valid):
            return (f'<img src="{root}{n}.jpg"><div class="swiper-lazy-preloader"></div></div>'
                    f'<div class="caption swiper-no-swiping">{text}</div>')

        for label, keep in ((valid, True), ("Scene", True), ("Person in Other. © 2024", False),
                            ("Test fixture Alpha (2001 film), film still", False),
                            ("Film still from Other", False), ("Scene © 2024", True),
                            (valid.replace("Alpha", "Alpha II"), False), (valid + " Poster", False),
                            (valid.replace("2024", "2001"), False), (valid + " © 2001", False)):
            for pair in (card(0, label) + card(0), card(0) + card(0, label)):
                with self.subTest(label=label, pair=pair), patch("src.editorial_cinema_press.review_source_urls",
                                                                 return_value=[source]):
                    fetch = Mock(side_effect=[(pair + card(1)).encode(), b"first", b"second"])
                    rows = searchlight_stills(ONE, fetch=fetch, decode=Mock(), limit=1)
                    expected = root + ("0.jpg" if keep else "1.jpg")
                    self.assertEqual([call.args[0] for call in fetch.call_args_list], [source, expected])
                    self.assertEqual([row["asset_url"] for row in rows], [expected])

    def test_press_missing_caption_does_not_authorize_the_wrong_download(self):
        source = "https://press.searchlightpictures.com/test-film"
        root = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/"
        caption = '<div class="caption swiper-no-swiping">Person in Test fixture Alpha. © 2024</div>'

        def media(n):
            return f'<img src="{root}{n}.jpg"><div class="swiper-lazy-preloader"></div></div>'

        for broken in (media(0), media(0) + caption.removesuffix("</div>"),
                       media(0).replace(" src=", " data-src=") + caption):
            with self.subTest(broken=broken), patch("src.editorial_cinema_press.review_source_urls",
                                                     return_value=[source]):
                fetch = Mock(side_effect=[(broken + media(1) + caption).encode(), b"synthetic"])
                rows = searchlight_stills(ONE, fetch=fetch, decode=lambda raw: None)
                self.assertEqual([call.args[0] for call in fetch.call_args_list], [source, root + "1.jpg"])
                self.assertEqual([row["asset_url"] for row in rows], [root + "1.jpg"])

    def test_inactive_gallery_and_sitemap_markup_never_supply_an_asset_or_page(self):
        from src.editorial_cinema_press import DISNEY_PRESS, _disney_links

        source = "https://press.searchlightpictures.com/test-film"
        root = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/"
        kit = (f'<img src="{root}0.jpg"/><div class="swiper-lazy-preloader"></div></div>'
               '<div class="caption swiper-no-swiping">Person in Test fixture Alpha. &copy; 2024</div>')
        slide = ('<li data-id="0" aria-label="Slide: Scene © 2024">'
                 '<img src="https://lumiere-a.akamaihd.net/v1/images/0.jpg" alt="Scene"></li>')
        gallery = "<h1>Test fixture Alpha</h1>" + "".join(slide.replace("0.jpg", f"{i}.jpg")
                                                          for i in range(1, 8))
        page = f"https://{DISNEY_PRESS}/gallery/"
        wrappers = (("<!--", "-->"), ("<script>", "</script>"), ("<style>", "</style>"),
                    ("<template>", "</template>"), ("<noscript>", "</noscript>"),
                    ("<div hidden><div>", "</div></div>"), ("<div data-private>", "</div>"),
                    ('<div style="display:none">', "</div>"), ('<div aria-hidden="true">', "</div>"))
        for start, end in wrappers:
            with self.subTest(container=start), patch("src.editorial_cinema_press.review_source_urls",
                                                      return_value=[source]):
                self.assertEqual(parse_gallery(start + "<h1>Wrong</h1>" + slide + end + gallery),
                                 parse_gallery(gallery))
                feed = start + f"<loc>{page}hidden</loc>" + end + f"<loc>{page}live</loc>"
                self.assertEqual(list(_disney_links(feed, gallery=True)), [page + "live"])
                body = start + kit + end + kit.replace("0.jpg", "1.jpg")
                fetch = Mock(side_effect=[body.encode(), b"fixture"])
                rows = searchlight_stills(ONE, fetch=fetch, decode=lambda raw: None)
                self.assertEqual([call.args[0] for call in fetch.call_args_list], [source, root + "1.jpg"])
                self.assertEqual([row["asset_url"] for row in rows], [root + "1.jpg"])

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


class SearchlightPublicModalTests(unittest.TestCase):
    source = "https://press.searchlightpictures.com/test-film"
    root = "https://cdn.craft.cloud" + SEARCHLIGHT_MEDIA_ROOT + "test-film/"
    caption = "Person in Test fixture Alpha. &copy; 2024"

    def body(self, names, labels=()):
        images = [self.root + name + ".jpg" for name in names]
        grid = "".join(
            f'<div class="bgimg-outer mediaOverlay-hook" data-meta-id="123" data-index="{i}">'
            f'<div class="bgimg" style="background-image: url(\x27{asset}?fit=contain&amp;width=800\x27);"></div></div>'
            for i, asset in enumerate(images))
        slides = "".join(
            f'<div class="swiper-slide"><div class="wrapper"><div class="inner"><img src="{asset}">'
            '<div class="swiper-lazy-preloader"></div></div><div class="caption swiper-no-swiping">'
            f'{labels[i] if i < len(labels) else self.caption}</div></div></div>'
            for i, asset in enumerate(images))
        popup = ('<div id="swiper-popup-meta-123" style="display: none"><div class="swiper">'
                 '<div class="swiper-wrapper">' + slides + '</div></div></div>')
        return grid, popup

    def test_only_the_matching_public_searchlight_grid_can_bind_modal_captions(self):
        grid, popup = self.body(["one", "two"])
        cases = {
            "public": (grid, popup, ["one", "two"]),
            "plain_hidden": (grid, popup.replace(' id="swiper-popup-meta-123"', ""), []),
            "different_dialog": (grid, popup.replace("meta-123", "meta-456"), []),
            "no_grid": ("", popup, []),
            "hidden_grid": ("<div hidden>" + grid + "</div>", popup, []),
            "hidden_parent": (grid, "<div aria-hidden=\"true\">" + popup + "</div>", []),
            "template_popup": (grid, "<template>" + popup + "</template>", []),
            "private_dialog": (grid, popup.replace("<div id=", "<div data-private id=", 1), []),
            "extra_css": (grid, popup.replace("display: none", "display: none; visibility: hidden"), []),
            "ambiguous_dialog": (grid, popup * 2, []),
            "unclosed_dialog": (grid, popup.removesuffix("</div>"), []),
            "wrong_preview_index": (grid.replace('data-index="1"', 'data-index="2"'), popup, []),
            "duplicate_preview_index": (grid.replace('data-index="1"', 'data-index="0"'), popup, []),
            "wrong_path": (grid, popup.replace("two.jpg", "three.jpg"), []),
            "wrong_order": (grid, popup.replace("one.jpg", "tmp.jpg").replace("two.jpg", "one.jpg")
                            .replace("tmp.jpg", "two.jpg"), []),
            "foreign_thumb": (grid.replace("cdn.craft.cloud", "unlisted.invalid"), popup, []),
            "temporary_asset": (grid, popup.replace("one.jpg", "one.jpg?token=short"), []),
            "src_missing": (grid, popup.replace(" src=", " data-src=", 1), []),
            "hidden_caption": (grid, popup.replace('<div class="caption', '<div hidden class="caption', 1), []),
            "other_release": (grid, popup.replace("2024", "2023", 1), ["two"]),
            "other_edition": (grid, popup.replace("Alpha. &copy;", "Alpha (1999 film). &copy;", 1), ["two"]),
            "sequel": (grid, popup.replace("Alpha. &copy;", "Alpha 2. &copy;", 1), ["two"]),
            "on_the_set": (grid, popup.replace(" in Test", " on the set of Test", 1), ["two"]),
            "poster": (grid, popup.replace("Person in Test", "Poster: Person in Test", 1), ["two"]),
        }
        for kind, (grid_html, dialog_html, names) in cases.items():
            body = (grid_html + dialog_html).encode()
            fetch = Mock(side_effect=lambda url, *args, **kwargs: body if url == self.source else url.encode())
            with self.subTest(kind=kind), patch("src.editorial_cinema_press.review_source_urls",
                                                return_value=[self.source]):
                rows = searchlight_stills(ONE, fetch=fetch, decode=lambda raw: None)
                expected = [self.root + name + ".jpg" for name in names]
                self.assertEqual([row["asset_url"] for row in rows], expected)
                self.assertEqual([c.args[0] for c in fetch.call_args_list], [self.source, *expected])
                self.assertTrue(all(row["license_url"] == self.source and "license" not in row for row in rows))

    def test_real_preplan_entry_still_requires_seven_distinct_same_film_photos(self):
        for mode, needed in (("matching", 7), ("wrong_year", 6), ("duplicate_bytes", 7), ("wrong_title", 6)):
            grid, popup = self.body([str(i) for i in range(7)])
            if mode == "wrong_year":
                popup = popup.replace("2024", "2023", 1)
            if mode == "wrong_title":
                popup = popup.replace("Alpha", "Alpha II", 1)
            store = Store()
            store.data["sources/cinema.json"] = json.dumps({ONE["qid"]: ONE}).encode()
            session = executor(store, ONE["qid"])
            spend = Mock(image_price=0)
            spend.chat.side_effect = ReachedPlan()
            downloads = []

            def transport(url, *args, **kwargs):
                if url == self.source:
                    return (grid + popup).encode()
                if url.startswith(self.root):
                    downloads.append(url)
                    n = int(url.removeprefix(self.root).removesuffix(".jpg"))
                    return jpg(0 if mode == "duplicate_bytes" else n)
                if urlsplit(url).hostname == "commons.wikimedia.org":
                    return b'{"query":{"pages":[]}}'
                raise AssertionError("unexpected upstream: " + url)

            with (self.subTest(mode=mode),
                  patch("src.editorial_cinema_sources.request", side_effect=transport),
                  patch("src.editorial_cinema_press.review_source_urls", return_value=[self.source])):
                if mode == "matching":
                    with self.assertRaises(ReachedPlan):
                        plan(session, spend)
                    spend.chat.assert_called_once()
                    chosen = json.loads(session.read("inputs/cinema-sources.json"))[ONE["qid"]]
                    self.assertEqual(len(chosen["stills"]), 7)
                    self.assertEqual(len({row["sha256"] for row in chosen["stills"]}), 7)
                else:
                    with self.assertRaisesRegex(UnsafeToTest, "cinema_verified_stills_unavailable"):
                        plan(session, spend)
                    spend.chat.assert_not_called()
                    self.assertIsNone(session.read("inputs/cinema-sources.json"))
                self.assertEqual(len(downloads), needed)


class DisneyPublicCarouselTests(unittest.TestCase):
    root = "https://lumiere-a.akamaihd.net/v1/images/"
    base = "https://press.disney.co.uk/gallery/"

    def body(self, title="Test fixture Alpha", loc="alpha", count=7, *, names=None, labels=(), years=()):
        images = names if names is not None else [f"{loc}-{i}" for i in range(count)]
        links, parts = [], []
        for i, ident in enumerate(images):
            src = self.root + ident + f".jpeg?region={i}%2C0%2C1600%2C900"
            cast, alt = labels[i] if i < len(labels) else (f"Person in {title}", f"Film still from {title}")
            year = years[i] if i < len(years) else 2024
            links.append(f'<link rel="preload" as="image" href="{src}">')
            parts.append(
                f'<li class="content-container item- image-{i} image" data-id="{ident}" data-index="{i}" '
                f'aria-roledescription="slide" aria-label="Slide: {cast}. Photo by Studio. &copy; {year} '
                f'| {i + 1} of {len(images)}" style="display:block;position:absolute;visibility:hidden;'
                f'transform:translate3d({100 * i}%, 0px, 0px)">'
                '<div class="image-container " aria-hidden="true" style="display:flex;align-items:center;height:702px">'
                f'<img class="gallery-image fixed-height" src="{src}" alt="{alt}"/></div></li>')
        return ('<head>' + "".join(links) + '</head><h1>' + title + ' Images</h1>'
                '<div class="gallery-content"><ul class="inline-gallery-slides current" aria-live="on">'
                + "".join(parts) + '</ul></div>')

    def test_only_confirmed_published_carousel_records_extend_disney_coverage(self):
        page = self.body()
        found = parse_gallery(page)
        self.assertIsNotNone(found)
        self.assertEqual(found["year"], 2024)
        self.assertEqual([row["id"] for row in found["stills"]], [f"alpha-{i}" for i in range(7)])
        cases = {
            "no_preload": page.replace('rel="preload"', 'rel="other"'),
            "different_preload": page.replace("alpha-1.jpeg", "beta-1.jpeg", 1),
            "different_linked_original": page.replace(
                'class="gallery-image fixed-height" src="' + self.root + "alpha-1.jpeg",
                'class="gallery-image fixed-height" src="' + self.root + "beta-1.jpeg"),
            "missing_source": page.replace(" src=", " data-src=", 1),
            "wrong_index": page.replace('data-index="1"', 'data-index="8"'),
            "wrong_total": page.replace("2 of 7", "2 of 8", 1),
            "extra_image": page.replace('</div></li>', '<img class="gallery-image" src="" alt=""></div></li>', 1),
            "over_nested": "<div>" * 100 + page + "</div>" * 100,
            "hidden_album": page.replace('<div class="gallery-content">', '<div class="gallery-content" hidden>'),
            "hidden_preview": page.replace("<head>", "<head><template>").replace("</head>", "</template></head>"),
            "private_slide": page.replace('<li class="content-container', '<li data-private class="content-container', 1),
            "not_a_normal_carousel": page.replace('aria-live="on"', 'aria-live="off"'),
            "display_none_slide": page.replace("display:block", "display:none", 1),
            "display_none_image_wrapper": page.replace("display:flex", "display:none", 1),
            "disputed_image_wrapper": page.replace('class="image-container "', 'data-private class="image-container "', 1),
            "wrong_year_in_one": self.body(years=(2023,)),
            "wrong_title_in_caption": self.body(labels=(("Person in Synthetic Beta", "Film still from Test fixture Alpha"),)),
            "wrong_title_in_alt": self.body(labels=(("Person in Test fixture Alpha", "Film still from Synthetic Beta"),)),
            "wrong_part": self.body(labels=(("Person in Test fixture Alpha", "Film still from Test fixture Alpha II"),)),
            "BTS": self.body(labels=(("Person on the set of Test fixture Alpha", "Film still from Test fixture Alpha"),)),
            "empty_alts": page.replace("Film still from Test fixture Alpha", ""),
            "neutral_promotional_alt": page.replace("Film still from Test fixture Alpha", "Person as Yelena", 1),
            "only_six_ids": self.body(names=["alpha-0"] * 2 + [f"alpha-{i}" for i in range(1, 6)]),
            "different_film_in_repeat_crop": self.body(names=["alpha-0"] * 2 + [f"alpha-{i}" for i in range(1, 7)],
                labels=(("Person in Test fixture Alpha", "Film still from Test fixture Alpha"),
                        ("Person in Synthetic Beta", "Film still from Test fixture Alpha"))),
        }
        for kind, body in cases.items():
            with self.subTest(kind=kind):
                self.assertIsNone(parse_gallery(body))

    def test_public_catalogue_cannot_use_another_films_frame_to_make_the_seventh(self):
        from src import editorial_cinema_press as press

        first_title, second_title = ONE["title"], "Synthetic Beta"
        allowed_names = [f"beta-{i}" for i in range(7)]
        second_body = self.body(second_title, "beta")
        for foreign in ("label", "asset-pointer"):
            if foreign == "label":
                labels = [(f"Person in {first_title}", f"Film still from {first_title}")] * 6 + [
                     (f"Person in {second_title}", f"Film still from {second_title}")]
                first_body = self.body(first_title, labels=labels, names=[f"alpha-{i}" for i in range(6)] + ["beta-6"])
            else:
                first_body = self.body(first_title).replace(
                    'class="gallery-image fixed-height" src="' + self.root + "alpha-6.jpeg",
                    'class="gallery-image fixed-height" src="' + self.root + "beta-6.jpeg")
            calls = []
            expected_assets = [self.root + name + f".jpeg?region={i}%2C0%2C1600%2C900"
                               for i, name in enumerate(allowed_names)]

            def fetch(url, hosts, **kwargs):
                if url == self.base + "a":
                    return first_body.encode()
                if url == self.base + "b":
                    return second_body.encode()
                if url.startswith(press.QUERY + "?"):
                    calls.append("identity")
                    q = parse_qs(urlsplit(url).query)["query"][0]
                    self.assertIn(second_title, q)
                    return json.dumps({"results": {"bindings": [
                        {"film": {"value": "https://www.wikidata.org/entity/" + TWO["qid"]},
                         "y": {"value": "2024"}}]}}).encode()
                self.assertIn(url, expected_assets)
                calls.append(url)
                return url.encode()

            with self.subTest(foreign=foreign), patch.object(press, "gallery_urls", return_value=[
                    self.base + "a", self.base + "b"]):
                result = list(press.press_films(set(), fetch=fetch, decode=lambda _: None))
                self.assertEqual([qid for qid, row in result], [TWO["qid"]])
                self.assertEqual(calls, ["identity", *expected_assets])
                stills = result[0][1]["stills"]
                self.assertEqual([row["asset_url"] for row in stills], expected_assets)
                self.assertTrue(all(row["license"] == "Editorial use only" for row in stills))
