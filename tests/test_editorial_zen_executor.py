"""Offline-only fault injection for cloud checkpoints and model transport."""
from io import BytesIO
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from src.editorial_zen_cloud import CloudCore, Conflict, GitHubStore, STATE, StorageUnavailable, blob_sha
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_executor import MODELS, classify, MeteredRouter, Pause, Session, private_photo_provenance, seed_rights_verified, verify_seed_route

class CinemaResumeCandidateTest(unittest.TestCase):
    def test_missing_early_slot_excludes_later_accepted_still_before_ranking(self):
        # Synthetic fixture: only slot 0 is missing, slot 1 is already accepted.
        # Stop at the ranking boundary, before any provider call or image decoding.
        from unittest.mock import Mock
        from src.editorial_routerai_two_articles import illustrate

        checkpoints = Mock()
        checkpoints.image.side_effect = lambda slot, path: (
            ({"original_sha256": "accepted"}, b"fixture") if slot == 1 else None
        )
        checkpoints.read_attempt_asset.return_value = None
        spend = Mock(image_price=0)
        scenes = [{"kind": "photo", "subject": "fixture", "brief": "fixture"}] * 2
        pool = [{"sha256": "accepted"}, {"sha256": "fresh"}]
        with tempfile.TemporaryDirectory() as directory:
            with patch("src.editorial_routerai_two_articles.still_candidates", return_value=pool), \
                 patch("src.editorial_routerai_two_articles.unique_stills", side_effect=lambda rows: rows), \
                 patch("src.editorial_routerai_two_articles.ranked_film_stills",
                       side_effect=RuntimeError("ranking boundary")) as rank:
                with self.assertRaisesRegex(RuntimeError, "ranking boundary"):
                    illustrate(spend, Mock(), {}, "cinema", {}, "fixture", "fixture", scenes,
                               Mock(), Path(directory), 0, [], checkpoints=checkpoints,
                               film={"qid": "fixture"}, film_registry={})
        self.assertEqual(rank.call_args.args[2], [{"sha256": "fresh"}])
        spend.chat.assert_not_called()
        spend.generate.assert_not_called()


class CinemaRankingCacheTest(unittest.TestCase):
    def test_repeated_ranking_reuses_pixels_but_scores_new_subject(self):
        from src.editorial_routerai_two_articles import ranked_film_stills

        cache = {}
        film = {"qid": "fixture", "year": 2024}
        rows = [{"sha256": "fixture-sha"}]
        with patch("src.editorial_routerai_two_articles.fetch_still",
                   return_value=(b"fixture", {"source": "fixture"})) as fetch, \
             patch("src.editorial_routerai_two_articles.decode_candidate",
                   return_value=("pixels", None)) as decode, \
             patch("src.editorial_routerai_two_articles.compare_pixels",
                   return_value=([0.8], None)) as compare:
            first = ranked_film_stills(cache, film, rows, "fixture A", None)
            self.assertEqual(ranked_film_stills(cache, film, rows, "fixture A", None), first)
            self.assertEqual(ranked_film_stills(cache, film, rows, "fixture B", None), first)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(decode.call_count, 1)
            self.assertEqual(compare.call_count, 2)


    def test_batch_gallery_scores_reuse_one_forward_pass_for_shared_frame(self):
        from src.editorial_routerai_two_articles import ranked_film_stills, warm_gallery_scores

        cache = {}
        film = {"qid": "fixture", "year": 2024}
        rows = [{"sha256": "fixture-sha"}]
        pools = [("fixture A", rows), ("fixture B", rows), ("fixture A", rows)]
        with patch("src.editorial_routerai_two_articles.fetch_still",
                   return_value=(b"fixture", {"source": "fixture"})) as fetch, \
             patch("src.editorial_routerai_two_articles.decode_candidate",
                   return_value=("pixels", None)) as decode, \
             patch("src.editorial_routerai_two_articles.compare_pixels",
                   return_value=([0.8, 0.3], None)) as compare:
            warm_gallery_scores(cache, film, pools, None)
            for subject, pool in pools:
                self.assertEqual(len(ranked_film_stills(cache, film, pool, subject, None)), 1)
            compare.assert_called_once_with("siglip", "pixels", ["fixture A", "fixture B"])
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(decode.call_count, 1)
            self.assertEqual(cache[("score", "fixture", 2024, "fixture-sha", "fixture B")], 0.3)

    def test_batch_failure_keeps_single_subject_ranking_available(self):
        from src.editorial_routerai_two_articles import ranked_film_stills, warm_gallery_scores

        cache = {}
        film = {"qid": "fixture", "year": 2024}
        rows = [{"sha256": "fixture-sha"}]
        with patch("src.editorial_routerai_two_articles.fetch_still",
                   return_value=(b"fixture", {"source": "fixture"})), \
             patch("src.editorial_routerai_two_articles.decode_candidate",
                   return_value=("pixels", None)), \
             patch("src.editorial_routerai_two_articles.compare_pixels",
                   side_effect=[RuntimeError("fixture"), ([0.8], None), ([0.3], None)]) as compare:
            warm_gallery_scores(cache, film, [("fixture A", rows), ("fixture B", rows)], None)
            for subject in ("fixture A", "fixture B"):
                self.assertEqual(len(ranked_film_stills(cache, film, rows, subject, None)), 1)
            self.assertEqual(compare.call_count, 3)


class VisualModelCacheCapacityTest(unittest.TestCase):
    def test_capacity_requires_known_memory_and_isolated_channel_lane(self):
        from src.editorial_visual_matching import visual_cache_capacity

        gib = 1024 ** 3
        free = "MemAvailable: 8388608 kB\n"
        self.assertEqual(visual_cache_capacity("cinema", free, "max", "0"), 2)
        self.assertEqual(visual_cache_capacity("cinema", free, str(8*gib), str(2*gib)), 2)
        self.assertEqual(visual_cache_capacity("cinema", free, str(8*gib), str(3*gib)), 1)
        self.assertEqual(visual_cache_capacity("cinema", "MemAvailable: 1048576 kB", "max", "0"), 1)
        self.assertEqual(visual_cache_capacity("cinema", "", "max", "0"), 1)
        self.assertEqual(visual_cache_capacity("cinema", free, "unknown", "0"), 1)
        for channel in ("science", "legends"):
            self.assertEqual(visual_cache_capacity(channel, free, "max", "0"), 2)
        self.assertEqual(visual_cache_capacity("", free, "max", "0"), 1)


class CinemaGalleryHeadroomTest(unittest.TestCase):
    def test_prefers_verified_reserve_and_keeps_fallback_if_no_reserve(self):
        from src.editorial_routerai_two_articles import cinema_options_with_headroom

        options = [{"qid": name} for name in ("seven", "nine", "duplicates")]
        pools = {"seven": [{"sha256": str(i)} for i in range(7)],
                 "nine": [{"sha256": str(i)} for i in range(9)],
                 "duplicates": [{"sha256": str(i)} for i in range(9)]}
        with patch("src.editorial_routerai_two_articles.registered_stills",
                   side_effect=lambda option, registry: pools[option["qid"]]), \
             patch("src.editorial_routerai_two_articles.has_usable_stills",
                   side_effect=lambda option, registry, **kw: option["qid"] == "nine") as verify:
            self.assertEqual(cinema_options_with_headroom(options, {}, None), [options[1]])
            self.assertEqual(verify.call_count, 2)
            self.assertTrue(all(call.kwargs["minimum"] == 9 for call in verify.call_args_list))
            verify.side_effect = None
            verify.return_value = False
            self.assertEqual(cinema_options_with_headroom(options, {}, None), options)


class CinemaGalleryResponseTest(unittest.TestCase):
    def test_recovers_single_fenced_json_without_changing_fields(self):
        from src.editorial_routerai_two_articles import cinema_gallery_response

        value = {"images": [{"slot": 5, "candidate": 6, "subject": "synthetic fixture",
                             "brief": "synthetic fixture", "anchor": "synthetic fixture"}]}
        fenced = "```json\n" + json.dumps(value) + "\n```"
        self.assertEqual(cinema_gallery_response("Synthetic explanation.\n\n" + fenced), value)
        self.assertEqual(cinema_gallery_response(json.dumps(value)), value)
        self.assertEqual(cinema_gallery_response(fenced), value)

    def test_ambiguous_or_malformed_gallery_response_is_rejected(self):
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import cinema_gallery_response

        fenced = "```json\n{}\n```"
        for text in ("Explanation\n" + fenced + "\n" + fenced,
                     "{}\n" + fenced, "Explanation\n```json\n{bad}\n```",
                     "Explanation\n```json\n[]\n```"):
            with self.subTest(text=text), self.assertRaises(UnsafeToTest):
                cinema_gallery_response(text)


class CinemaFreshGalleryTest(unittest.TestCase):
    def test_new_gallery_excludes_accepted_and_all_attempted_pixels(self):
        from unittest.mock import Mock
        from src.editorial_routerai_two_articles import cinema_gallery_recovery
        from src.editorial_memory import digest

        rejected, accepted, fresh = (digest(raw) for raw in (b"rejected", b"accepted", b"fresh"))
        film = {"qid": "fixture", "year": 2025, "original_title": "Synthetic film"}
        candidates = [{"sha256": sha} for sha in (rejected, accepted, fresh)]
        checkpoints = Mock()
        saved = {"cinema/attempts/image-01-repair-4-attempt-1.json":
                 json.dumps({"original_sha256": rejected}).encode()}
        checkpoints.read.side_effect = saved.get
        checkpoints.save.side_effect = saved.__setitem__
        spend = Mock()
        spend.chat.return_value = '{"images":[]}'
        module = "src.editorial_routerai_two_articles."
        cache = {("failed",): None}
        with patch(module + "registered_stills", return_value=candidates), \
             patch(module + "still_candidates", return_value=candidates), \
             patch(module + "warm_gallery_scores"), \
             patch(module + "ranked_film_stills", return_value=[(b"fresh", {})]) as rank, \
             patch(module + "decode_candidate", return_value=("pixels", None)), \
             patch(module + "thumbnail", return_value="fixture"), \
             patch(module + "contact_sheet", return_value="fixture"), \
             patch(module + "validate_cinema_gallery_selection", return_value=({}, {})):
            cinema_gallery_recovery(
                spend, checkpoints, {"sections": [{"heading": "Fixture", "paragraphs": ["Synthetic fixture"]}]},
                "Fixture", film, {}, [{}, {"subject": "Synthetic fixture"}], {1: {}},
                [{"original_sha256": accepted}], 0, operation="cinema-fresh-gallery-recovery",
                still_cache=cache, exclude_attempted=True)
        self.assertEqual(rank.call_args.args[2], [candidates[2]])
        self.assertEqual(json.loads(saved["inputs/cinema-fresh-gallery-recovery.json"])["candidates"], [fresh])
        self.assertNotIn(("failed",), cache)


class Store:
    def __init__(self):
        self.data = {}
        self.conflict = False

    def list(self, name, *, require_complete=False):
        return [path for path in self.data if path.startswith(name) and "/" not in path[len(name):]]

    def read(self, path):
        raw = self.data.get(path)
        return raw, blob_sha(raw) if raw is not None else None

    def write(self, path, raw, previous):
        if self.conflict:
            self.conflict = False
            raise Conflict("synthetic_conflict")
        if self.read(path)[1] != previous:
            raise Conflict("synthetic_conflict")
        self.data[path] = raw

    def immutable(self, path, raw):
        if path not in self.data:
            self.write(path, raw, None)
        elif self.data[path] != raw:
            raise CoreBlocked("immutable_conflict")


def cinema_snapshot(option):
    return {"film": {**option, "years": [option["year"]]}, "format": "review", "spoilers": False,
            "records": [
                {"url": "https://www.wikidata.org/wiki/" + option["qid"], "status": "accessible",
                 "text": "Synthetic catalogue"},
                {"url": "https://example.invalid/review", "status": "accessible", "text": "Synthetic review"}]}


class HistorySnapshotTests(unittest.TestCase):
    @staticmethod
    def article(channel):
        cloud = CloudCore(Store())
        cloud.access(lambda c: c.submit({"id": "test", "mode": "autonomous", "plan": {
            "items": [{"channel": channel, "count": 1}], "day": None, "instructions": ""}}), change=True)
        return Session(cloud, "test/" + channel + "/1")

    def test_bad_history_never_becomes_a_new_plan_or_a_partial_title_filter(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        cases = (b"{", b"[]", b'{"titles":"Known","prose":[]}', b'{"titles":[false],"prose":[]}',
                 b'{"titles":["Known"],"titles":[],"prose":[]}', b'{"titles":[],"prose":{}}',
                 b'{"titles":[],"prose":["ab"]}', b'{"titles":[],"prose":[["Known","words"]]}',
                 b'{"titles":[],"prose":[["Known",[null]]]}')
        for channel in ("cinema", "science", "legends"):
            for number, raw in enumerate(cases):
                with self.subTest(channel=channel, case=number):
                    session = self.article(channel)
                    session.save("inputs/history.json", raw)
                    before = dict(session.core.store.data)
                    transport = Mock(side_effect=AssertionError("provider"))
                    pipeline = Mock(side_effect=AssertionError("planner"))
                    with self.assertRaisesRegex(CoreBlocked, "history_snapshot_invalid"):
                        execute(session.core, session.article, "fixture", transport=transport, pipeline=pipeline,
                                guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                    transport.assert_not_called()
                    pipeline.assert_not_called()
                    self.assertEqual(session.core.store.data, before)

    def test_correction_checker_rejects_ambiguous_policy_but_keeps_all_historical_versions(self):
        from src import editorial_routerai_two_articles as two

        review = two.editorial_review
        self.assertEqual(two.correction_fact_checkers(None, paid=True), review.LEGACY_FACT_CHECKERS)
        self.assertEqual(two.correction_fact_checkers(None, paid=False), (review.CURRENT_FACT_CHECKER,))
        for paid in (True, False):
            for version in (*review.LEGACY_FACT_CHECKERS, review.CURRENT_FACT_CHECKER):
                raw = json.dumps({"version": version}).encode()
                self.assertEqual(two.correction_fact_checkers(raw, paid=paid), (version,))
            for raw in (b"", b"null", b"{}", b"[]", b'{"version":3}', b'{"version":"unknown"}',
                        b'{"version":{"version":"v1"}}', b'{"version":"v1","version":"v2"}',
                        b'{"version":"v1","extra":true}', b'{"version":', bytes([255])):
                with self.subTest(paid=paid, raw=raw), self.assertRaisesRegex(
                        CoreBlocked, "correction_fact_checker_invalid"):
                    two.correction_fact_checkers(raw, paid=paid)

    def test_bad_correction_checker_stops_before_catalogue_or_edit_even_between_stages(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        for channel in ("cinema", "science", "legends"):
            for attempt, raw in enumerate((b'{"version":"v1","version":"v2"}', b'{"version":"v99"}',
                                           b'{"version":false}', b'{'), 2):
                with self.subTest(channel=channel, attempt=attempt):
                    session = self.article(channel)
                    session.save("inputs/history.json", b'{"titles":[],"prose":[]}')
                    session.save(f"inputs/audit-correction-{attempt}-fact-checker.json", raw)
                    before = dict(session.core.store.data)
                    transport = Mock(side_effect=AssertionError("provider"))
                    pipeline = Mock(side_effect=AssertionError("planner"))
                    with self.assertRaisesRegex(CoreBlocked, "correction_fact_checker_invalid"):
                        execute(session.core, session.article, "fixture", transport=transport, pipeline=pipeline,
                                guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                    transport.assert_not_called()
                    pipeline.assert_not_called()
                    self.assertEqual(session.core.store.data, before)

    def test_invalid_science_history_pin_blocks_before_catalogue_lookup(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        session = self.article("science")
        session.save("inputs/history.json", b'{"titles":[],"prose":[],"scienceOptionsSha256":"lost"}')
        before = dict(session.core.store.data)
        transport = Mock(side_effect=AssertionError("provider"))
        with self.assertRaisesRegex(CoreBlocked, "science_catalogue_snapshot_invalid"):
            execute(session.core, session.article, "fixture", transport=transport,
                    guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
        transport.assert_not_called()
        self.assertEqual(session.core.store.data, before)

    def test_older_restored_ledger_cannot_replan_over_later_article_receipts(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        markers = ("draft.generation.json", "edit.claudy-before.json", "edit-correction-2.json",
                   "editorial_and_image_plan-length-retry.claudy-after.json", "image-02-attempt-1.json",
                   "image-03-attempt-1-qas.generation.json", "article_visual_review.claudy-settlement.json")
        for channel in ("cinema", "science", "legends"):
            for name in markers:
                session = self.article(channel)
                session.save("requests/" + name, b"saved")
                for history in (False, True):
                    with self.subTest(channel=channel, marker=name, history=history):
                        if history:
                            session.save("inputs/history.json", b'{"titles":[],"prose":[]}')
                        before = dict(session.core.store.data)
                        transport = Mock(side_effect=AssertionError("provider"))
                        reason = "article_parent_reply_missing" if history else "paid_history_snapshot_missing"
                        with self.assertRaisesRegex(CoreBlocked, reason):
                            execute(session.core, session.article, "fixture", transport=transport,
                                    guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                        transport.assert_not_called()
                        self.assertEqual(session.core.store.data, before)

    def test_ambiguous_editorial_selection_cannot_restart_an_order(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        selected = {"attempt": 0, "text_sha256": "1" * 64, "audit_sha256": "2" * 64}
        bad = [b"null", b"false", b"0", b"{}", b"[]", b"", bytes([255]),
               b'{"attempt":3,' + json.dumps(selected).encode()[1:],
               b'{"audit_sha256":"wrong",' + json.dumps(selected).encode()[1:]]
        for changes in ({"attempt": False}, {"attempt": 0.0}, {"attempt": 1}, {"attempt": 6},
                        {"text_sha256": "x" * 64}, {"audit_sha256": None}, {"extra": 1}):
            bad.append(json.dumps({**selected, **changes}).encode())
        for raw in bad:
            with self.subTest(raw=raw):
                session = self.article("legends")
                session.save("inputs/editorial-selection.json", raw)
                before = dict(session.core.store.data)
                transport = Mock(side_effect=AssertionError("provider"))
                with self.assertRaisesRegex(CoreBlocked, "editorial_selection_checkpoint_invalid"):
                    execute(session.core, session.article, "fixture", transport=transport,
                            guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                transport.assert_not_called()
                self.assertEqual(session.core.store.data, before)

    def test_selected_article_needs_the_original_and_selected_replies_including_length_retry(self):
        done = b'{"answer":{"choices":[{"finish_reason":"stop"}]}}'
        for attempt in (0, 2, 3, 4, 5):
            session = self.article("legends")
            selected = {"attempt": attempt, "text_sha256": "1" * 64, "audit_sha256": "2" * 64}
            session.save("inputs/editorial-selection.json", json.dumps(selected).encode())
            steps = ["plan", "draft", "edit", "editorial_and_image_plan"]
            if attempt:
                step = f"audit-correction-{attempt}"
                steps.extend((step, step + "-qa"))
            for step in steps:
                with self.subTest(attempt=attempt, missing=step):
                    with self.assertRaisesRegex(CoreBlocked, "article_parent_reply_missing"):
                        session.check_request_history(has_history=True)
                    if step == "draft":
                        session.save("requests/draft.json", done.replace(b"stop", b"length"))
                        session.save("requests/draft-length-retry.generation.json", b"receipt")
                        with self.assertRaisesRegex(CoreBlocked, "article_parent_reply_missing"):
                            session.check_request_history(has_history=True)
                        session.save("requests/draft-length-retry.json", done)
                    elif step == "edit":
                        session.save("requests/edit.json",
                                     b'{"provider":"claudy","httpStatus":200,"answer":{"stop_reason":"end_turn"}}')
                    else:
                        session.save("requests/" + step + ".json", done)
            session.check_request_history(has_history=True)
            with self.assertRaisesRegex(CoreBlocked, "paid_history_snapshot_missing"):
                session.check_request_history(has_history=False)

    def test_approved_selection_requires_its_saved_text_and_audit_but_allows_interrupted_pin(self):
        from src.editorial_memory import digest

        audit, text = b"synthetic audit", b"synthetic text"
        answer = b'{"answer":{"choices":[{"finish_reason":"stop"}]}}'
        for name in ("deepseek-edited.md", "marker-cleanup-edited.md", "marker-cleanup-recovered.md",
                     "deepseek-correction-3.md", "marker-cleanup-correction-3.md", "deepseek-audit-correction-4.md"):
            with self.subTest(name=name):
                session = self.article("legends")
                selected = {"attempt": 4 if "audit" in name else 0,
                            "text_sha256": digest(text), "audit_sha256": digest(audit)}
                session.save("inputs/editorial-selection.json", json.dumps(selected).encode())
                for step in ("plan", "draft", "edit", "editorial_and_image_plan", "edit-correction-3",
                             "audit-correction-4", "audit-correction-4-qa"):
                    session.save(f"requests/{step}.json", answer)
                session.next_stage = "visual_plan"
                session.check_request_history(has_history=True)
                session.next_stage = "images"
                session.save("legends/qwen-visual-plan.json", b"prior audit")
                with self.assertRaisesRegex(CoreBlocked, "editorial_selection_checkpoint_invalid"):
                    session.check_request_history(has_history=True)
                session.save(f"legends/qwen-visual-plan-{digest(audit)}.json", audit)
                with self.assertRaisesRegex(CoreBlocked, "editorial_selection_checkpoint_invalid"):
                    session.check_request_history(has_history=True)
                session.save(f"legends/{name}", text)
                session.check_request_history(has_history=True)

    def test_later_receipts_require_the_ordered_base_replies_not_every_parallel_slot(self):
        parents = ("plan", "draft", "edit", "editorial_and_image_plan")
        session = self.article("legends")
        for other in ("plan.reasoning.json", "draft.format.json", "draft-extra.generation.json", "edit.json.old"):
            session.save("requests/" + other, b"not a dispatch")
        session.check_request_history(has_history=False)
        session.save("requests/image-06-attempt-1.json", b"receipt")
        for step in parents:
            session.save("requests/" + step + ".generation.json", b"partial")
            with self.assertRaisesRegex(CoreBlocked, "article_parent_reply_missing"):
                session.check_request_history(has_history=True)
            session.save("requests/" + step + ".json", b"answer")
        session.check_request_history(has_history=True)
        fresh = self.article("legends")
        fresh.next_stage = "draft"
        with self.assertRaisesRegex(CoreBlocked, "paid_history_snapshot_missing"):
            fresh.check_request_history(has_history=False)

    def test_orphaned_film_correction_never_starts_another_step_or_rebuilds_an_input(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        stages = {"film-plan-correction": "inputs/cinema-correction-options.json",
                  "film-source-plan-correction": "inputs/cinema-source-replacement.json"}
        for step, key in stages.items():
            for suffix in (".json", ".generation.json", ".claudy-before.json", ".claudy-after.json",
                           ".claudy-settlement.json", "-length-retry.generation.json"):
                with self.subTest(step=step, suffix=suffix):
                    session = self.article("cinema")
                    session.save("requests/" + step + suffix, b"partial")
                    other = next(path for path in stages.values() if path != key)
                    session.save(other, b"unrelated input")
                    for missing, reason in (("history", "paid_history_snapshot_missing"),
                                            ("snapshot", "cinema_paid_correction_snapshot_missing"),
                                            ("parent", "cinema_correction_parent_reply_missing")):
                        if missing == "snapshot":
                            session.save("inputs/history.json", b'{"titles":[],"prose":[]}')
                        if missing == "parent":
                            session.save(key, b"input")
                        before = dict(session.core.store.data)
                        transport = Mock(side_effect=AssertionError("provider"))
                        with self.assertRaisesRegex(CoreBlocked, reason):
                            execute(session.core, session.article, "fixture", transport=transport,
                                    guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                        transport.assert_not_called()
                        self.assertEqual(session.core.store.data, before)
                    # Evidence is present, not yet approved: individual receipts
                    # and the frozen choices still have to pass their own gates.
                    session.save("requests/plan.json", b"parent")
                    session.check_cinema_corrections()

    def test_cinema_correction_inventory_checks_both_stages_in_one_fresh_listing(self):
        from src.editorial_zen_cloud import REPO, ROOT

        session = self.article("cinema")
        store = GitHubStore("fixture")
        private = {"full_name": REPO, "visibility": "private", "private": True}
        directory = ROOT + "/" + session.prefix + "requests/"

        def item(name):
            return {"type": "file", "name": name, "path": directory + name}

        other = item("film-plan-correction-extra.json")
        marker = item("film-source-plan-correction.claudy-after.json")
        with (patch.object(session.core, "store", store),
              patch.object(store, "api", side_effect=[private, [other], private, [other, marker]]) as api,
              patch.object(store, "read", return_value=(None, None)) as read):
            session.check_cinema_corrections()
            read.assert_not_called()
            self.assertEqual(api.call_count, 2)
            with self.assertRaisesRegex(CoreBlocked, "cinema_paid_correction_snapshot_missing"):
                session.check_cinema_corrections()
            self.assertEqual(api.call_count, 4)
            read.assert_called_once_with(session.prefix + "inputs/cinema-source-replacement.json")

    def test_invalid_film_titles_never_override_history_or_allow_discovery(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        for value in (b"{", b"null", b"{}", b'"Known film"', b'["  "]', b'["Original",{}]'):
            with self.subTest(value=value):
                session = self.article("cinema")
                session.save("inputs/history.json", b'{"titles":["Original"],"prose":[["Original",["term"]]]}')
                session.save("inputs/cinema-plan-titles.json", value)
                session.save("requests/plan.generation.json", b"preserve")
                before = dict(session.core.store.data)
                transport = Mock(side_effect=AssertionError("provider"))
                with self.assertRaisesRegex(CoreBlocked, "cinema_plan_titles_invalid"):
                    execute(session.core, session.article, "fixture", transport=transport,
                            guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                with self.assertRaisesRegex(CoreBlocked, "cinema_plan_titles_invalid"):
                    session.cinema_unused_options([], include_archive=True)
                transport.assert_not_called()
                self.assertEqual(session.core.store.data, before)


class CinemaCheckpointTest(unittest.TestCase):
    def setUp(self):
        from src.editorial_memory import digest
        from src.editorial_routerai_two_articles import json_bytes

        self.options = [{"qid": qid, "title": title, "original_title": title, "year": 2024}
                        for qid, title in (("Q1", "Fixture One"), ("Q2", "Fixture Two"))]
        self.plan = {**self.options[0], "film_title": "Fixture One", "format": "review", "spoilers": False}
        self.proof, self.other = map(cinema_snapshot, self.options)
        self.frozen = {"original": digest(json_bytes(self.plan)), "reason": "cinema_review_source_depth_missing",
                       "option": self.options[1], "evidence": self.other}
        self.key = "inputs/cinema-evidence.json"
        self.store = Store()
        CloudCore(self.store).access(lambda c: c.submit({"id": "fixture", "mode": "autonomous", "plan": {
            "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}}), change=True)

    def session(self):
        store = Store()
        store.data.update(self.store.data)
        return Session(CloudCore(store), "fixture/cinema/1")

    def test_executor_keeps_historical_title_inputs_across_both_provider_dispatches(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        history = "inputs/history.json"
        planned = "inputs/cinema-plan-titles.json"
        for suffix in (".json", ".generation.json", ".claudy-before.json"):
            with self.subTest(suffix=suffix):
                session = self.session()
                session.save("requests/plan" + suffix, b"synthetic")
                pipeline = Mock(side_effect=Pause("plan boundary"))

                def run():
                    with (patch("src.editorial_archive.archive", return_value=({"cinema": ["New"]}, [], [])),
                          patch("src.editorial_zen_executor.ImageIndex"),
                          patch("src.editorial_zen_executor.MeteredRouter")):
                        execute(session.core, session.article, "fixture", pipeline=pipeline,
                                guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())

                with self.assertRaisesRegex(CoreBlocked, "paid_history_snapshot_missing"):
                    run()
                pipeline.assert_not_called()
                self.assertIsNone(session.read(history))
                self.assertIsNone(session.read(planned))

                saved = json.dumps({"titles": ["Original"], "prose": [["Legacy", ["alpha", "beta"]]]}).encode()
                session.save(history, saved)
                run()
                self.assertEqual(pipeline.call_args.args[7], (["Original"], [("Legacy", {"alpha", "beta"})]))
                self.assertIsNone(session.read(planned))

                session.save(planned, json.dumps(["Pinned"]).encode())
                run()
                self.assertEqual(pipeline.call_args.args[7], (["Pinned"], [("Legacy", {"alpha", "beta"})]))
                self.assertEqual(session.read(history), saved)
                self.assertEqual(session.read("requests/plan" + suffix), b"synthetic")

    def test_bad_evidence_never_claims_a_title_or_requeries_sources(self):
        from unittest.mock import Mock
        from src.editorial_http import Blocked

        film = self.proof["film"]
        for result in (self.other, {**self.proof, "film": {**film, "original_title": "Fixture Two"}},
                       {**self.proof, "film": {**film, "year": 2023}},
                       {**self.proof, "film": {**film, "years": [2022, 2024]}},
                       {**self.proof, "spoilers": True, "detailed_plot_evidence": True},
                       {**self.proof, "format": "retelling"}, {**self.proof, "spoilers": 0},
                       {**self.proof, "detailed_plot_evidence": True},
                       {**self.proof, "records": self.other["records"]},
                       {**self.proof, "records": []}, {}, [], None, b"not-json",
                       json.dumps(self.proof).replace('"qid":', '"qid":"Q2","qid":', 1).encode(),
                       json.dumps(self.proof).replace('"text":', '"text":"other","text":', 1).encode()):
            with self.subTest(result=result):
                session = self.session()
                session.save(self.key, result if isinstance(result, bytes) else json.dumps(result).encode())
                before = dict(session.core.store.data)
                verify = Mock()
                with self.assertRaises(Blocked):
                    session.cinema_evidence(self.plan, {}, verify)
                verify.assert_not_called()
                self.assertEqual(session.core.store.data, before)
                claims = session.core.access(lambda c: c.db.execute("SELECT COUNT(*) FROM titles").fetchone()[0])
                self.assertEqual(claims, 0)

    def test_duplicate_film_identity_also_blocks_independent_image_review(self):
        session = self.session()
        raw = json.dumps(self.proof).replace('"qid":', '"qid":"Q2","qid":', 1).encode()
        session.save(self.key, raw)
        before = dict(session.core.store.data)
        row = {"film_id": "Q1", "kind": "photo", "rights_status": "not_checked"}
        with self.assertRaisesRegex(CoreBlocked, "cinema_evidence_checkpoint_invalid"):
            session._image_provenance([row])
        self.assertEqual(session.core.store.data, before)

    def test_selected_film_grant_is_rechecked_at_fresh_dispatch_for_both_providers(self):
        from datetime import date
        from unittest.mock import Mock

        class Clock(date):
            day = date(2030, 1, 1)

            @classmethod
            def today(cls):
                return cls.day

        session = self.session()
        session.save(self.key, json.dumps(self.proof).encode())
        row = {"film_id": "Q1", "kind": "photo", "rights_status": "not_checked",
               "source": "licensed_still", "permitted_use": "dzen_editorial", "valid_through": "2030-01-01"}
        rows = [row] + [dict(row, valid_through="2031-01-01") for _ in range(6)]
        stored = dict(session.core.store.data)
        session.account = Mock(side_effect=AssertionError("unexpected claim"))
        transport = Mock(return_value={"data": [{"id": name} for name in set(MODELS.values())]})
        router = MeteredRouter(session, "fixture", transport=transport, use_seedream=False,
                               balance=Mock(side_effect=AssertionError("unexpected balance check")))
        router.claudy = Mock()
        transport.reset_mock()
        with patch("src.editorial_cinema.date", Clock):
            session.preflight_visual_review(rows)
            session.permit("qa")  # The last day itself is covered.
            Clock.day = date(2030, 1, 2)
            for operation in ("article_visual_review", "article_visual_review-length-retry"):
                with self.assertRaisesRegex(CoreBlocked, "film_still_grant_invalid"):
                    router.request("cinema", operation, "brain", "/chat/completions", {}, 1)
                with self.assertRaisesRegex(CoreBlocked, "film_still_grant_invalid"):
                    router.claudy_request("cinema", operation, "brain", {}, 1)
            session.permit("package")  # No retroactive re-authorization of a paid request.
        self.assertEqual(session.core.store.data, stored)
        session.account.assert_not_called()
        router.claudy.counter.assert_not_called()
        transport.assert_not_called()

    def test_only_explicit_licensed_stills_require_a_current_grant_for_new_review(self):
        session = self.session()
        session.save(self.key, json.dumps(self.proof).encode())
        row = {"film_id": "Q1", "kind": "photo", "rights_status": "not_checked", "source": "licensed_still"}
        for grant in ({}, {"permitted_use": "personal", "valid_through": "2099-01-01"},
                      {"permitted_use": "dzen_editorial", "valid_through": "unknown"}):
            session.preflight_visual_review([{**row, **grant}])
            with self.assertRaisesRegex(CoreBlocked, "film_still_grant_invalid"):
                session.permit("qa")
        session.preflight_visual_review([dict(row, source="commons_still")])
        session.permit("qa")

    def test_replay_preserves_safe_downgrade_and_verified_detailed_mode(self):
        from unittest.mock import Mock

        plan = {**self.plan, "format": "plot_analysis", "spoilers": True}
        detailed = {**self.proof, "format": "plot_analysis", "spoilers": True, "detailed_plot_evidence": True,
                    "records": [*self.proof["records"],
                                {"url": "https://other.invalid/source", "text": "Another", "status": "accessible"}]}
        for result in (self.proof, detailed):
            session = self.session()
            verify = Mock(return_value=result)
            self.assertEqual(session.cinema_evidence(plan, {}, verify), result)
            saved = session.read(self.key)
            self.assertEqual(Session(session.core, session.article).cinema_evidence(plan, {}, verify), result)
            verify.assert_called_once_with(plan, {})
            self.assertEqual(session.read(self.key), saved)

    def test_replacement_conflicts_stop_before_correction_and_preserve_both_inputs(self):
        from unittest.mock import Mock
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import CINEMA_SOURCE_REPLACEMENT, cinema_evidence_with_replacement

        for frozen, pinned in (({**self.frozen, "evidence": self.proof}, None),
                               ({**self.frozen, "evidence": {**self.other, "spoilers": True}}, None),
                               ({**self.frozen, "option": None}, None), (b"{", None),
                               (self.frozen, self.proof), (self.frozen, b"invalid"),
                               (json.dumps(self.frozen).replace('"qid":', '"qid":"Q1","qid":', 1).encode(), None),
                               (self.frozen, json.dumps(self.other).replace('"text":', '"text":"other","text":', 1).encode()),
                               (self.frozen, {**self.other, "records": [self.other["records"][0],
                                                {**self.other["records"][1], "text": "Different"}]})):
            with self.subTest(frozen=frozen, pinned=pinned):
                session = self.session()
                data = frozen if isinstance(frozen, bytes) else json.dumps(frozen).encode()
                session.save(CINEMA_SOURCE_REPLACEMENT, data)
                if pinned is not None:
                    session.save(self.key, pinned if isinstance(pinned, bytes) else json.dumps(pinned).encode())
                before = dict(session.core.store.data)
                verify, spend = Mock(), Mock()
                with self.assertRaisesRegex(UnsafeToTest, "cinema_source_replacement_checkpoint_invalid"):
                    cinema_evidence_with_replacement(spend, session, self.plan, self.options,
                                                      {}, verify, [], 0, enabled=True)
                spend.chat.assert_not_called()
                verify.assert_not_called()
                self.assertEqual(session.core.store.data, before)

    def test_matching_pins_but_missing_correction_receipt_require_reconciliation(self):
        from unittest.mock import Mock
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import CINEMA_SOURCE_REPLACEMENT, cinema_evidence_with_replacement

        session = self.session()
        session.save(CINEMA_SOURCE_REPLACEMENT, json.dumps(self.frozen).encode())
        session.save(self.key, json.dumps(self.other, sort_keys=True).encode())
        before = dict(session.core.store.data)
        verify, spend = Mock(), Mock()
        with self.assertRaisesRegex(UnsafeToTest, "cinema_source_replacement_receipt_missing"):
            cinema_evidence_with_replacement(spend, session, self.plan, self.options, {}, verify, [], 0, enabled=True)
        spend.chat.assert_not_called()
        verify.assert_not_called()
        self.assertEqual(session.core.store.data, before)

    def test_mismatched_fresh_replacement_is_not_frozen(self):
        from unittest.mock import Mock
        from src.editorial_http import Blocked
        from src.editorial_routerai_two_articles import cinema_evidence_with_replacement

        session = self.session()
        before = dict(session.core.store.data)
        verify = Mock(side_effect=[Blocked("cinema_review_source_depth_missing"), self.proof])
        spend = Mock()
        with self.assertRaisesRegex(Blocked, "cinema_evidence_identity_mismatch"):
            cinema_evidence_with_replacement(spend, session, self.plan, self.options, {}, verify, [], 0, enabled=True)
        self.assertEqual(verify.call_count, 2)
        spend.chat.assert_not_called()
        self.assertEqual(session.core.store.data, before)

    def test_missing_evidence_after_draft_never_refetches_or_changes_a_paid_plan(self):
        from unittest.mock import Mock
        from src.editorial_http import Blocked
        from src.editorial_routerai_two_articles import CINEMA_SOURCE_REPLACEMENT, cinema_evidence_with_replacement

        for frozen in (False, True):
            for suffix in (".json", ".generation.json", ".claudy-before.json"):
                with self.subTest(frozen=frozen, suffix=suffix):
                    session = self.session()
                    if frozen:
                        session.save(CINEMA_SOURCE_REPLACEMENT, json.dumps(self.frozen).encode())
                    session.save("requests/draft" + suffix, b"fixture")
                    before = dict(session.core.store.data)
                    spend, verify = Mock(), Mock()
                    with self.assertRaisesRegex(Blocked, "cinema_evidence_checkpoint_missing_after_plan"):
                        cinema_evidence_with_replacement(spend, session, self.plan, self.options,
                                                      {}, verify, [], 0, enabled=True)
                    verify.assert_not_called()
                    spend.chat.assert_not_called()
                    self.assertEqual(session.core.store.data, before)


class SubscriptionPreflightTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.article = "cta/legends/1"
        self.cloud.access(lambda c: c.submit({
            "id": "cta", "mode": "autonomous", "plan": {
                "items": [{"channel": "legends", "count": 1}], "day": None, "instructions": ""}}), change=True)

    def test_only_saved_replies_allow_replay_not_pending_receipts_or_an_unpaid_length_retry(self):
        from unittest.mock import Mock
        from src.editorial_routerai_two_articles import _saved_text_reply, json_bytes

        session = Mock()
        data = {"requests/audit.generation.json": b"pending", "requests/audit.claudy-before.json": b"pending"}
        session.read.side_effect = data.get
        self.assertFalse(_saved_text_reply(session, "audit"))
        data["requests/audit.json"] = json_bytes({"answer": {"choices": [{"finish_reason": "length"}]}})
        self.assertFalse(_saved_text_reply(session, "audit"))
        data["requests/audit-length-retry.json"] = json_bytes({"answer": {"choices": [{"finish_reason": "stop"}]}})
        self.assertTrue(_saved_text_reply(session, "audit"))
        data["requests/audit.json"] = json_bytes({"provider": "claudy", "httpStatus": 200,
                                                 "answer": {"stop_reason": "end_turn"}})
        self.assertTrue(_saved_text_reply(session, "audit"))
        for raw in (b"[]", b"bad", b"{}", b'{"provider":"claudy","httpStatus":200}'):
            data["requests/audit.json"] = raw
            self.assertFalse(_saved_text_reply(session, "audit"))

    def _exercise_cta_stop(self, mode):
        """Real ledger and request replay, with an in-memory provider and no image work."""
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_length import length_policy
        from src.editorial_subscription import CHANNELS, approved_url, split_cta

        class ReachedVisualPlan(Exception):
            pass

        name = CHANNELS["legends"]
        raw = ("Начало истории. " + "а" * 3300 + "\n\n"
               + "\n\n".join(f"**Сцена {i+1}**\n\nСодержание {i}." for i in range(6))
               + f"\n\nПодпишитесь на «{name}».")
        edited = raw.replace(name, name + "2") if mode in ("bad_edit", "paid_history", "paid_invalid") else raw
        plan = json.dumps({"title": "История у реки", "assignment": "Рассказать историю у реки."})
        outputs = [] if mode == "no_url" else [plan, raw, edited]
        if mode in ("bad_patch", "paid_history"):
            before, after = (name, name + "2") if mode == "bad_patch" else (name + "2", name)
            outputs += [json.dumps({"issues": ["Проверить конец."], "claims": []}),
                        json.dumps({"patches": [{"before": before, "after": after}]})]
        if mode in ("blank_audit", "mixed_audit"):
            issues = ["   "] if mode == "blank_audit" else ["Проверить конец.", ""]
            outputs.append(json.dumps({"issues": issues, "claims": []}))
        if mode == "blank_recheck":
            outputs += [json.dumps({"issues": ["Уточнить призыв."], "claims": []}),
                        json.dumps({"patches": [{"before": "Подпишитесь на", "after": "Подпишитесь сегодня на"}]}),
                        json.dumps({"issues": ["  "], "claims": []})]
        success = mode in ("valid", "paid_history")
        if success or mode == "paid_invalid":
            outputs.append(json.dumps({"issues": [], "claims": []}))
        posts = []

        def transport(path, _, body=None, **kwargs):
            if path == "/models":
                rates = {"prompt": "0.000001", "completion": "0.000001"}
                return {"data": [{"id": model, "pricing": rates, "pricing_units": dict.fromkeys(rates, "token")}
                                 for model in set(MODELS.values())]}
            self.assertLess(len(posts), len(outputs), "unexpected extra provider call")
            reply = outputs[len(posts)]
            posts.append(path)
            return {"usage": {"cost": "0.0001"}, "choices": [{"finish_reason": "stop", "message": {"content": reply}}]}

        url = None if mode == "no_url" else approved_url("legends")
        for attempt in range(2):
            session = Session(self.cloud, self.article)
            report = {"articles": {}}
            # Recreate an old, settled audit of a malformed intermediate
            # draft whose subsequent paid correction was already sound.
            old = mode in ("paid_history", "paid_invalid") and attempt == 0
            matcher = (lambda text, *_: text.partition(name)) if old else split_cta
            with length_policy("v3"), patch.object(pipeline, "grammar", return_value={}), \
                    patch.object(pipeline, "plan_images", side_effect=ReachedVisualPlan), \
                    patch("src.editorial_subscription.approved_url", return_value=url), \
                    patch("src.editorial_subscription.split_cta", side_effect=matcher):
                router = MeteredRouter(session, "synthetic", transport=transport, balance=lambda _: 100,
                                       use_seedream=False)
                with self.assertRaises(ReachedVisualPlan if success or old else pipeline.UnsafeToTest) as outcome:
                    pipeline.evaluate_channel("legends", router, session.evidence, report, None, Path("."),
                                              [], ([], []), None, checkpoints=session)
            if not success and not old:
                audit_failed = mode in ("blank_audit", "mixed_audit", "blank_recheck")
                self.assertEqual(str(outcome.exception), "text_audit_invalid" if audit_failed
                                 else "article_subscription_link_missing")
                self.assertEqual(report["articles"]["legends"]["text_qa"], "failed")
                self.assertEqual(session.read("inputs/editorial-selection.json") is not None, mode == "paid_invalid")
            self.assertEqual(len(posts), len(outputs))
            self.assertEqual([r["replayed"] for r in router.report["calls"]], [bool(attempt)] * len(outputs))
            pinned = {k: v for k, v in self.store.data.items()
                      if "/requests/" in k or k.endswith("inputs/editorial-selection.json")}
            if attempt == 0:
                snapshot = pinned
            else:
                self.assertEqual(pinned, snapshot)

    def test_blank_audit_cannot_buy_a_correction_or_pass_as_empty_findings(self):
        self._exercise_cta_stop("blank_audit")

    def test_malformed_list_does_not_discard_a_real_finding(self):
        self._exercise_cta_stop("mixed_audit")

    def test_blank_recheck_does_not_buy_a_second_correction_on_the_previous_draft(self):
        self._exercise_cta_stop("blank_recheck")

    def test_cta_without_registered_url_stops_before_plan(self):
        self._exercise_cta_stop("no_url")

    def test_damaged_channel_name_stops_before_visual_audit_and_does_not_buy_a_retry(self):
        self._exercise_cta_stop("bad_edit")

    def test_correction_that_breaks_channel_name_stops_before_new_audit(self):
        self._exercise_cta_stop("bad_patch")

    def test_existing_paid_audit_can_replay_through_to_an_already_corrected_cta(self):
        self._exercise_cta_stop("paid_history")

    def test_old_approved_but_misnamed_channel_stops_before_images_without_rewriting_selection(self):
        self._exercise_cta_stop("paid_invalid")

    def test_valid_cta_still_reaches_visual_planning_with_same_paid_pin(self):
        self._exercise_cta_stop("valid")


class ScienceSourceCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.article = "fixture/science/1"
        self.cloud.access(lambda c: c.submit({
            "id": "fixture", "mode": "autonomous", "plan": {
                "items": [{"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        self.urls = ["https://www.usgs.gov/synthetic-a", "https://www.usgs.gov/synthetic-b"]
        self.domains = ["www.usgs.gov"]
        self.good = [{"url": url, "status": "accessible", "text": f"Test source {i}. " * 40,
                      "body_sha256": str(i + 1) * 64} for i, url in enumerate(self.urls)]
        self.failed = [self.good[0], {"url": self.urls[1], "status": "unavailable", "reason": "temporary"}]

    def session(self):
        return Session(self.cloud, self.article, target="plan")

    def test_executor_replays_original_order_angles_and_urls_after_catalogue_refresh(self):
        from unittest.mock import Mock
        from src.editorial_routerai_two_articles import ASTEROID_SOURCE, CAVE_SOURCE
        from src.editorial_zen_executor import execute

        topics = [{"title": "Fixture", "angle": "Synthetic", "sources": [ASTEROID_SOURCE, self.urls[1]]},
                  {"title": "Second", "angle": "Another", "sources": [CAVE_SOURCE, self.urls[0]]}]
        records = [dict(row, url=url) for row, url in zip(self.good, topics[0]["sources"])]
        plan = {"title": "Synthetic article", "assignment": "Synthetic assignment", "source_topic": "Fixture"}
        calls = []

        def transport(path, _, body=None, **kwargs):
            if path == "/models":
                rates = {"prompt": "0.000001", "completion": "0.000001"}
                return {"data": [{"id": name, "pricing": rates,
                                  "pricing_units": dict.fromkeys(rates, "token")} for name in set(MODELS.values())]}
            self.assertEqual(path, "/chat/completions")
            pinned = json.loads(self.session().read("inputs/history.json"))
            self.assertEqual(pinned["scienceOptions"], topics)
            calls.append(body)
            return {"usage": {"cost": "0.0001"}, "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(plan)}}]}

        key = "sources/science.json"
        initial = [dict(topics[0], unrelated="private"), topics[1],
                   {"title": "Photo only", "angle": "Unused", "sources": self.urls}]
        with (patch("src.editorial_archive.archive", return_value=({"science": []}, [], [])),
              patch("src.editorial_zen_executor.ImageIndex"),
              patch("src.editorial_zen_executor.sources", return_value=records) as fetch,
              patch.object(self.store, "read", wraps=self.store.read) as read):
            for rows in (initial, topics[::-1], [dict(topics[0], angle="Changed")],
                         [dict(topics[0], sources=[ASTEROID_SOURCE, self.urls[0]])], []):
                self.store.data[key] = json.dumps(rows).encode()
                execute(self.cloud, self.article, "fixture", target="plan", transport=transport,
                        balance=lambda _: 100, guard=lambda *_: 0, account=lambda *a, **k: {}, claudy=Mock())
                self.assertEqual(self.session().next_stage, "draft")
                self.assertEqual(json.loads(self.session().read("inputs/sources.json")), records)
            self.assertEqual(sum(call.args == (key,) for call in read.call_args_list), 1)
        self.assertEqual(len(calls), 1)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], topics[0]["sources"])

    def test_science_new_mars_sources_pin_before_plan_and_draft_uses_identical_bounded_views(self):
        from unittest.mock import Mock
        from src import editorial_science_source_contract as contract
        from src.editorial_zen_executor import execute

        urls = [contract.MARS, "https://science.nasa.gov/earth/facts/"]
        self.store.data["sources/science.json"] = json.dumps([
            {"title":"Red planet fixture", "angle":"Reader-facing mechanism fixture", "sources":urls}]).encode()
        opening = "Synthetic unrelated publisher navigation. " * 85
        docs = [
            "Iron minerals in the Martian dirt oxidize. With a radius of 2,106 miles (3,390 kilometers), "
            "Mars is about half the size of Earth. From an average distance of 142 million miles, sunlight arrives. "
            "A year on Mars lasts 669.6 sols.",
            "A very similar axial tilt causes seasons. Northern spring is 194 sols, northern fall 142 sols. "
            "The very thin atmosphere traps very little heat.",
            "A Mars solar day has a period of 24 hours 39 minutes. Due to orbital eccentricity seasons vary. "
            "The Mars tropical year is 668.5921 sol."]
        rows = [dict(url=u, text=u+". "+opening+b, status="accessible", body_sha256=str(i)*64)
                for i,(u,b) in enumerate(zip((contract.MARS,contract.SEASONS,contract.CLOCK),docs),1)]
        plan = dict(title="Synthetic Martian timing",assignment="A written fixture assignment",
                    source_topic="Red planet fixture")
        calls = []
        def transport(path, _, body=None, **kw):
            if path == "/models":
                rates = {"prompt":"0.000001","completion":"0.000001"}
                return {"data":[{"id":name,"pricing":rates,"pricing_units":dict.fromkeys(rates,"token")}
                                for name in set(MODELS.values())]}
            self.assertEqual(path,"/chat/completions")
            user = body["messages"][-1]["content"]
            if not isinstance(user,str):
                user = next(x["text"] for x in user if x.get("type") == "text")
            calls.append(user)
            self.assertEqual(self.session().read(contract.KEY), contract.POLICY)
            pinned = json.loads(self.session().read("inputs/history.json"))
            self.assertEqual(pinned["scienceEvidencePolicy"],1)
            self.assertEqual(pinned["scienceOptions"][0]["sources"],[row["url"] for row in rows])
            answer = json.dumps(plan) if len(calls)==1 else "Недостаточно текста."
            return {"usage":{"cost":"0.0001"},"choices":[{"finish_reason":"stop","message":{"content":answer}}]}

        kwargs = dict(transport=transport,balance=lambda _:100,guard=lambda *_:0,account=lambda *a,**k:{},claudy=Mock())
        with (patch("src.editorial_archive.archive",return_value=({"science":[]},[],[])),
              patch("src.editorial_zen_executor.ImageIndex"),patch("src.editorial_zen_executor.sources",
              return_value=rows) as read):
            execute(self.cloud,self.article,"fixture",target="plan",**kwargs)
            self.store.data["sources/science.json"] = b"[]"
            execute(self.cloud,self.article,"fixture",target="draft",**kwargs)
        self.assertEqual(self.session().next_stage,"edit")
        self.assertEqual(len(calls),2)
        self.assertIn("письменной статьи",calls[0])
        self.assertIn("194 sols",calls[1])
        self.assertIn("668.5921",calls[1])
        self.assertNotIn("669.6",calls[1])
        self.assertEqual(json.loads(self.session().read("inputs/sources.json")),rows)
        read.assert_called_once()

    def test_science_history_rejects_lost_or_changed_choices_without_renewal(self):
        from src.editorial_memory import digest
        from src.editorial_routerai_two_articles import json_bytes

        rows = [{"title": "Fixture", "angle": "Synthetic", "sources": self.urls}]
        history = {"titles": [], "prose": [], "schema": "zen-core/science-history-v1",
                   "scienceOptions": rows, "scienceOptionsSha256": digest(json_bytes(rows))}
        session = self.session()
        before = self.store.data.copy()
        with patch.object(session, "_science_catalogue", side_effect=AssertionError("catalogue refresh")):
            for field in ("schema", "scienceOptions", "scienceOptionsSha256"):
                damaged = history.copy()
                del damaged[field]
                with self.assertRaisesRegex(CoreBlocked, "science_catalogue_snapshot_invalid"):
                    session.science_options(damaged, fresh=False)
            rows[0]["sources"] = self.urls[::-1]
            with self.assertRaisesRegex(CoreBlocked, "science_catalogue_snapshot_invalid"):
                session.science_options(history, fresh=False)
        self.assertEqual(self.store.data, before)

    def test_old_science_history_is_not_backfilled_or_reinterpreted(self):
        from src.editorial_routerai_two_articles import json_bytes

        history = {"titles": ["Original"], "prose": []}
        session = self.session()
        session.save("inputs/history.json", json_bytes(history))
        session.save("requests/plan.claudy-before.json", b"{}")
        rows = [{"title": "Legacy", "angle": "The original angle", "sources": self.urls}]
        self.store.data["sources/science.json"] = json_bytes(rows)
        before = self.store.data.copy()
        self.assertEqual(session.science_options(history, fresh=False), rows)
        self.assertEqual(self.store.data, before)
        self.assertEqual(set(history), {"titles", "prose"})

    def test_no_eligible_topic_does_not_freeze_an_unusable_science_catalogue(self):
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import ASTEROID_SOURCE, json_bytes
        from src.editorial_length import length_policy

        history = {"titles": [], "prose": []}
        invalid = [{"title": "Missing sources", "angle": "Synthetic"}, None]
        good = {"title": "Fixture", "angle": "Synthetic", "sources": [ASTEROID_SOURCE, self.urls[1]]}
        with length_policy("v1"):
            self.store.data["sources/science.json"] = json_bytes(invalid)
            with self.assertRaisesRegex(UnsafeToTest, "science_topic_without_verified_diagram_template"):
                self.session().science_options(history, fresh=True)
            self.assertIsNone(self.session().read("inputs/history.json"))
            self.store.data["sources/science.json"] = json_bytes([*invalid, good])
            self.assertEqual(self.session().science_options(history, fresh=True), [good])

    def test_other_channels_never_read_an_unrelated_private_science_catalogue(self):
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        for channel in ("legends", "cinema"):
            self.cloud.access(lambda c: c.submit({
                "id": channel, "mode": "autonomous", "plan": {
                    "items": [{"channel": channel, "count": 1}], "day": None, "instructions": ""}}), change=True)
            pipeline = Mock(side_effect=Pause("plan boundary"))
            with (patch("src.editorial_archive.archive", return_value=({channel: []}, [], [])),
                  patch("src.editorial_zen_executor.ImageIndex"),
                  patch("src.editorial_zen_executor.MeteredRouter"),
                  patch.object(self.store, "read", wraps=self.store.read) as read):
                execute(self.cloud, channel + "/" + channel + "/1", "fixture", pipeline=pipeline,
                        guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                self.assertFalse(any(c.args == ("sources/science.json",) for c in read.call_args_list))
                self.assertEqual(pipeline.call_args.args[6], [])

    def test_unusable_science_choices_never_reach_the_planner_or_freeze_inputs(self):
        from unittest.mock import Mock
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import ASTEROID_SOURCE, CAVE_SOURCE, json_bytes
        from src.editorial_zen_executor import execute

        def topic(*urls, title="Fixture", angle="Original"):
            return {"title": title, "angle": angle, "sources": list(urls)}

        approved = topic(ASTEROID_SOURCE, self.urls[0])
        alias = ASTEROID_SOURCE.replace("www.esa.int", "WWW.ESA.INT:443")
        initial = self.store.data.copy()
        bad = ([topic(ASTEROID_SOURCE)], [topic(ASTEROID_SOURCE, ASTEROID_SOURCE)],
               [topic(ASTEROID_SOURCE + "#a", alias + "#b")],
               [topic(ASTEROID_SOURCE, "https://outside.invalid/synthetic")],
               [topic(ASTEROID_SOURCE, *([ASTEROID_SOURCE] * 4), self.urls[0])],
               [topic(ASTEROID_SOURCE, self.urls[0], title=" Invalid title")],
               [topic(ASTEROID_SOURCE, self.urls[0], title="A" * 181)],
               [approved, topic(CAVE_SOURCE, self.urls[0]), approved],
               [approved, dict(approved, angle="Conflicting angle")])
        for number, rows in enumerate(bad):
            with self.subTest(case=number):
                self.store.data = initial.copy()
                self.store.data["sources/science.json"] = json_bytes(rows)
                pipeline = Mock(side_effect=AssertionError("planner invoked"))
                with (patch("src.editorial_archive.archive", return_value=({"science": []}, [], [])),
                      patch("src.editorial_zen_executor.ImageIndex"),
                      patch("src.editorial_zen_executor.MeteredRouter", return_value=Mock(last_call={})),
                      patch("src.editorial_zen_executor.sources", side_effect=AssertionError("network")),
                      self.assertRaisesRegex(UnsafeToTest, "science_topic_without_verified_diagram_template")):
                    execute(self.cloud, self.article, "fixture", target="plan", pipeline=pipeline,
                            guard=lambda *_: 0, account=lambda *_: {}, claudy=Mock())
                pipeline.assert_not_called()
                self.assertIsNone(self.session().read("inputs/history.json"))
                self.assertIsNone(self.session().read("requests/plan.json"))

    def test_good_science_choices_keep_order_original_urls_and_comet_confirmation(self):
        from src.editorial_routerai_two_articles import ASTEROID_SOURCE, COMET_SOURCE, science_source_urls

        topic = {"title": "First", "angle": "Original", "sources": [ASTEROID_SOURCE, self.urls[0]]}
        other = {"title": "Second", "angle": "Second",
                 "sources": [self.urls[1] + "?page=1#note", self.urls[1] + "?page=2"]}
        comet = {"title": "Third", "angle": "Third", "sources": ["https://science.nasa.gov/solar-system/comets/"]}
        invalid = dict(topic, title="Broken", sources=[ASTEROID_SOURCE, "https://outside.invalid/b"])
        conflict = dict(topic, title="Duplicate")
        session = self.session()
        rows = [topic, invalid, conflict, other, dict(conflict, sources=self.urls), dict(topic), comet]
        with patch.object(session, "_science_catalogue", return_value=rows):
            self.assertEqual(session._new_science_topics(), [topic, other, comet])
        self.assertEqual(science_source_urls(comet), [*comet["sources"], COMET_SOURCE])
        self.assertEqual(len(comet["sources"]), 1)

    def test_preflight_is_not_reapplied_to_a_frozen_science_plan(self):
        from src.editorial_memory import digest
        from src.editorial_routerai_two_articles import json_bytes

        rows = [{"title": "Historical", "angle": "Original", "sources": [self.urls[0]]}]
        history = {"titles": [], "prose": [], "schema": "zen-core/science-history-v1",
                   "scienceOptions": rows, "scienceOptionsSha256": digest(json_bytes(rows))}
        session = self.session()
        before = self.store.data.copy()
        with patch.object(session, "_new_science_topics", side_effect=AssertionError("rewritten catalogue")):
            self.assertEqual(session.science_options(history, fresh=False), rows)
        self.assertEqual(self.store.data, before)
        # Replaying old choices does not waive the later two-source requirement.
        from unittest.mock import Mock
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import evaluate_channel
        resume = {"plan": json.dumps({"title": "Synthetic", "assignment": "Original",
                                      "source_topic": "Historical"})}
        spend = Mock(image_price=0)
        with (tempfile.TemporaryDirectory() as td,
              patch("src.editorial_zen_executor.sources", return_value=self.good[:1]),
              self.assertRaisesRegex(UnsafeToTest, "science_primary_sources_unavailable")):
            evaluate_channel("science", spend, session.evidence, {"articles": {}}, None, Path(td),
                             rows, ([], []), resume, checkpoints=session)
        self.assertIsNone(session.read("inputs/sources.json"))
        spend.chat.assert_not_called()

    def test_science_plan_outage_then_success_and_replay_never_dispatch_a_draft(self):
        from unittest.mock import Mock
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_length import length_policy
        from src.editorial_memory import digest
        from src.editorial_routerai import UnsafeToTest

        catalogue = [{"title": "Fixture", "angle": "Synthetic", "sources": self.urls}]
        resume = {"plan": json.dumps({"title": "Synthetic article", "assignment": "Synthetic assignment",
                                      "source_topic": "Fixture"})}
        spend = Mock(image_price=0)
        spend.chat.side_effect = AssertionError("paid dispatch")
        failed = pipeline.json_bytes(self.failed)
        report = f"reports/{digest(failed)}/science/sources.json"
        with tempfile.TemporaryDirectory() as td, length_policy("v3"), \
             patch("src.editorial_zen_executor.sources", side_effect=[self.failed, self.good]) as fetch:
            for attempt in range(3):
                session = self.session()
                with self.assertRaisesRegex(Pause if attempt else UnsafeToTest,
                                            "requested_stage_completed" if attempt else "science_primary_sources_unavailable"):
                    pipeline.evaluate_channel("science", spend, session.evidence, {"articles": {}}, None,
                                              Path(td), catalogue, ([], []), resume, checkpoints=session)
                expected = pipeline.json_bytes(self.good) if attempt else None
                self.assertEqual(fetch.call_count, min(2, attempt + 1))
                self.assertEqual(session.read("inputs/sources.json"), expected)
                self.assertEqual(session.read("science/sources.json"), expected)
                self.assertEqual(session.read(report), failed)
        spend.chat.assert_not_called()
        spend.generate.assert_not_called()

    def test_duplicate_fresh_pages_do_not_pin_success_or_dispatch_a_draft_and_can_recover(self):
        from unittest.mock import Mock
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_length import length_policy
        from src.editorial_memory import digest
        from src.editorial_routerai import UnsafeToTest

        duplicate = [self.good[0], dict(self.good[1], body_sha256=self.good[0]["body_sha256"])]
        raw = pipeline.json_bytes(duplicate)
        report = f"reports/{digest(raw)}/science/sources.json"
        options = [{"title": "Fixture", "angle": "Synthetic", "sources": self.urls}]
        resume = {"plan": json.dumps({"title": "Synthetic article", "assignment": "Synthetic assignment",
                                      "source_topic": "Fixture"})}
        spend = Mock(image_price=0)
        spend.chat.side_effect = AssertionError("paid dispatch")
        with tempfile.TemporaryDirectory() as td, length_policy("v3"):
            with (patch.object(pipeline, "sources", return_value=duplicate),
                  self.assertRaisesRegex(UnsafeToTest, "science_distinct_sources_unconfirmed")):
                pipeline.evaluate_channel("science", spend, Mock(), {"articles": {}}, None, Path(td),
                                          options, ([], []), resume)
            with patch("src.editorial_zen_executor.sources", side_effect=[duplicate, self.good]) as fetch:
                for attempt in range(3):
                    session = self.session()
                    reason = "requested_stage_completed" if attempt else "science_distinct_sources_unconfirmed"
                    with self.assertRaisesRegex(Pause if attempt else UnsafeToTest, reason):
                        pipeline.evaluate_channel("science", spend, session.evidence, {"articles": {}}, None,
                                                  Path(td), options, ([], []), resume, checkpoints=session)
                    self.assertEqual(session.read(report), raw)
                    expected = pipeline.json_bytes(self.good) if attempt else None
                    self.assertEqual(session.read("inputs/sources.json"), expected)
                    self.assertEqual(session.read("science/sources.json"), expected)
                    self.assertEqual(fetch.call_count, min(2, attempt + 1))
        spend.chat.assert_not_called()
        spend.generate.assert_not_called()

    def test_duplicate_visible_excerpt_does_not_freeze_new_inputs_or_rewrite_paid_ones(self):
        from src.editorial_routerai import UnsafeToTest
        from src.editorial_routerai_two_articles import json_bytes

        duplicate = [self.good[0], {**self.good[1], "text": self.good[0]["text"].replace(" ", "   ")}]
        session = self.session()
        with patch("src.editorial_zen_executor.sources", return_value=duplicate) as fetch:
            with self.assertRaisesRegex(UnsafeToTest, "science_distinct_sources_unconfirmed"):
                session.source_records(self.urls, self.domains)
            fetch.assert_called_once()
        self.assertIsNone(session.read("inputs/sources.json"))
        self.assertIsNone(session.read("science/sources.json"))
        # An order which already paid for a draft keeps its exact original evidence.
        session.save("inputs/sources.json", json_bytes(duplicate))
        session.save("science/sources.json", json_bytes(duplicate))
        session.save("requests/draft.json", b"fixture")
        before = self.store.data.copy()
        with patch("src.editorial_zen_executor.sources", side_effect=AssertionError("new lookup")):
            self.assertEqual(self.session().source_records(self.urls, self.domains), duplicate)
        self.assertEqual(self.store.data, before)

    def test_source_confirmation_must_be_in_the_window_the_writer_will_see(self):
        from src.editorial_review import distinct_science_bodies

        first, other = self.good
        self.assertTrue(distinct_science_bodies([first, first, other]))
        self.assertFalse(distinct_science_bodies([first, first, first, other]))
        same = {**other, "text": first["text"]}
        self.assertFalse(distinct_science_bodies([first, same]))
        self.assertTrue(distinct_science_bodies([first, same, other]))
        self.assertFalse(distinct_science_bodies([first, {**other, "text": " "}]))
        for left, right in (("CO", "Co"), ("−10", "+10")):
            self.assertTrue(distinct_science_bodies([{**first, "text": left}, {**other, "text": right}]))

    def test_legacy_failure_survives_recovery_before_and_after_a_stuck_input_write(self):
        from src.editorial_memory import digest
        from src.editorial_routerai_two_articles import json_bytes

        prior = json.dumps(self.failed).encode()
        good = json_bytes(self.good)
        session = self.session()
        session.save("science/sources.json", prior)
        session.save("requests/plan.json", b"{}")
        for attempt in range(2):
            with patch("src.editorial_zen_executor.sources", return_value=self.good) as fetch:
                session = self.session()
                self.assertEqual(session.source_records(self.urls, self.domains), self.good)
                self.assertEqual(fetch.call_count, 1 - attempt)
                self.assertEqual(session.read("inputs/sources.json"), good)
                self.assertEqual(session.read("science/sources.json"), prior)
                self.assertEqual(session.read(f"reports/{digest(good)}/science/sources.json"), good)

    def test_lost_inputs_after_paid_work_or_a_valid_mirror_never_refetch(self):
        with patch("src.editorial_zen_executor.sources", side_effect=AssertionError("refetch")):
            before = self.store.data.copy()
            for marker in ("draft.generation.json", "draft-length-retry.claudy-settlement.json",
                           "edit.claudy-before.json", "editorial_and_image_plan.json", "mirror", "passed"):
                with self.subTest(marker=marker):
                    self.store.data = before.copy()
                    if marker == "passed":
                        with self.assertRaises(Pause):
                            self.session().pass_stage("plan")
                    elif marker == "mirror":
                        self.session().save("science/sources.json", json.dumps(self.good).encode())
                    else:
                        self.session().save("requests/" + marker, b"{}")
                    saved = self.store.data.copy()
                    with self.assertRaisesRegex(CoreBlocked, "science_source_snapshot_missing"):
                        self.session().source_records(self.urls, self.domains)
                    self.assertEqual(self.store.data, saved)

    def test_conflicting_or_malformed_source_evidence_stays_blocked_without_mutation(self):
        good = json.dumps(self.good).encode()
        changed = [self.good[0], dict(self.good[1], text="Different source")]
        before = self.store.data.copy()
        with patch("src.editorial_zen_executor.sources", side_effect=AssertionError("refetch")):
            for primary, mirror in ((good, json.dumps(changed).encode()), (b"{", good),
                                    (good.replace(b'"url":', b'"url":"other","url":', 1), good),
                                    (good, good.replace(b'"text":', b'"text":"other","text":', 1)),
                                    (good, json.dumps(self.failed[::-1]).encode()),
                                    (json.dumps(self.failed).encode(), good),
                                    (json.dumps([self.good[0], dict(self.good[1], text="")]).encode(), good)):
                self.store.data = before.copy()
                self.session().save("inputs/sources.json", primary)
                self.session().save("science/sources.json", mirror)
                saved = self.store.data.copy()
                with self.assertRaisesRegex(CoreBlocked, "source_checkpoint_input_changed"):
                    self.session().source_records(self.urls, self.domains)
                self.assertEqual(self.store.data, saved)

    def test_paid_legacy_sources_keep_their_exact_bytes(self):
        rows = [dict(url=url, status="accessible", text="Original source") for url in self.urls]
        self.session().save("inputs/sources.json", json.dumps(rows, indent=4).encode())
        self.session().save("science/sources.json", json.dumps(rows).encode())
        self.session().save("requests/draft.json", b"{}")
        saved = self.store.data.copy()
        with patch("src.editorial_zen_executor.sources", side_effect=AssertionError("refetch")):
            self.assertEqual(self.session().source_records(self.urls, self.domains), rows)
        self.assertEqual(self.store.data, saved)


class ExecutorTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.cloud = CloudCore(self.store)
        self.article = "fixture/legends/1"
        self.intent = {"id": "fixture", "mode": "autonomous", "plan": {
            "items": [{"channel": "legends", "count": 1}], "day": None, "instructions": ""}}
        self.cloud.access(lambda c: c.submit(self.intent), change=True)
        self.calls = []
        self.fail = False

    def test_science_photo_outage_does_not_authorize_a_paid_plan_correction(self):
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_http import Blocked, ProviderError
        from src.editorial_length import length_policy

        article_id = "synthetic-photos/science/1"
        self.cloud.access(lambda c: c.submit({
            "id": "synthetic-photos", "mode": "autonomous", "plan": {
                "items": [{"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        session = Session(self.cloud, article_id, target="visual_plan")
        session.private_photo_review = True
        records = [{"url": f"https://www.usgs.gov/synthetic-{i}", "status": "accessible",
                    "text": "Synthetic source."} for i in range(2)]
        session.save("inputs/sources.json", pipeline.json_bytes(records))
        plan = {"title": "Synthetic article", "assignment": "Synthetic assignment", "source_topic": "Fixture"}
        catalogue = [{"title": "Fixture", "angle": "Synthetic", "sources": [r["url"] for r in records]}]
        resume = {"plan": json.dumps(plan), "draft": "Synthetic text.", "edited": "Synthetic text.",
                  "audit": {"issues": [], "claims": []}}
        router = MeteredRouter(session, "synthetic", transport=self.transport, balance=lambda _: 100,
                               use_seedream=False)
        article = {"intro": ["Synthetic text."], "sections": [{"heading": "Fixture", "paragraphs": []}] * 6}
        scenes = [{"kind": "diagram"}, {"kind": "photo", "query": "glacier", "subject": "glacier"}]

        def run():
            with length_policy("v3"), patch.object(pipeline, "grammar", return_value={}), \
                    patch.object(pipeline, "check_text", return_value=(article, {"issues": []})), \
                    patch("src.editorial_review.fact_evidence_for_version", return_value=([], [])), \
                    patch.object(pipeline, "fact_evidence", return_value=([], [])), \
                    patch.object(pipeline, "plan_images", return_value=("style", scenes)):
                pipeline.evaluate_channel("science", router, session.evidence, {"articles": {}}, None, Path("."),
                                          catalogue, ([], []), resume, checkpoints=session)

        with patch.object(router, "chat", side_effect=AssertionError("paid step")) as chat:
            for failure in (ProviderError("http_429_quota_or_rate_limit", stop=True),
                            ProviderError("connection_failed"), b"invalid JSON"):
                with self.subTest(failure=type(failure).__name__), \
                        patch("src.editorial_images.request", side_effect=[failure] * 2) as search:
                    with self.assertRaisesRegex(Blocked, "photo_search_unavailable") as exc:
                        run()
                    self.assertEqual(exc.exception.slots, [1])
                    search.assert_called_once()
                    chat.assert_not_called()
            saved = session.read("science/qwen-visual-plan.json")
            self.assertIsNotNone(saved)
            # A healthy response with no candidates is a different result.
            # Only then may the existing correction route run.
            with patch("src.editorial_images.request", return_value=b'{"query":{"pages":{}}}'):
                with self.assertRaisesRegex(AssertionError, "paid step"):
                    run()
            chat.assert_called_once()
            self.assertEqual(chat.call_args.args[1], "image-plan-correction")
            self.assertEqual(session.read("science/qwen-visual-plan.json"), saved)
        self.assertEqual(self.calls, [])

    def test_paid_fact_correction_replays_after_worker_stop_and_checker_upgrade(self):
        from src import editorial_review as review
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_length import length_policy

        article_id = "synthetic-facts/science/1"
        self.cloud.access(lambda c: c.submit({
            "id": "synthetic-facts", "mode": "autonomous", "plan": {
                "items": [{"channel": "science", "count": 1}], "day": None, "instructions": ""}}), change=True)
        record = {"url": "https://www.usgs.gov/synthetic", "status": "accessible",
                  "text": "Synthetic source. Water is solid."}
        records = [record, {**record, "url": "https://www.usgs.gov/synthetic-two"}]
        claim = {"claim": "Water is solid.", "source": "S1", "quote": "Water is solid.", "verdict": "supported"}
        raw = "Synthetic original text."
        corrected = "Synthetic revision. Water is solid."
        plan = {"title": "Synthetic article", "assignment": "Synthetic assignment", "source_topic": "Fixture"}
        catalogue = [{"title": "Fixture", "angle": "Synthetic", "sources": [r["url"] for r in records]}]
        resume = {"plan": json.dumps(plan), "draft": raw, "edited": raw, "audit": {"issues": [], "claims": []}}
        posts = []

        def transport(path, _, body=None, **kwargs):
            if path == "/models":
                rates = {"prompt": "0.000001", "completion": "0.000001"}
                return {"data": [{"id": model, "pricing": rates,
                                  "pricing_units": dict.fromkeys(rates, "token")} for model in set(MODELS.values())]}
            posts.append(body)
            output = corrected if len(posts) == 1 else json.dumps({"issues": [], "claims": [claim]})
            return {"usage": {"cost": "0.01"}, "choices": [{"finish_reason": "stop", "message": {"content": output}}]}

        def check_text(text, *args, **kwargs):
            return {"intro": [text], "sections": [{"heading": "Fixture", "paragraphs": []}] * 6}, {"issues": []}

        def run(*, interrupt=False, upgrade=False, veto=False):
            session = Session(self.cloud, article_id, target="visual_plan")
            if session.read("inputs/sources.json") is None:
                session.save("inputs/sources.json", pipeline.json_bytes(records))
            router = MeteredRouter(session, "synthetic", transport=transport, balance=lambda _: 100, use_seedream=False)

            def save(filename, data):
                if interrupt and filename.endswith("/deepseek-audit-correction-2.md"):
                    raise InterruptedError("synthetic worker stop")
                session.evidence(filename, data)

            versioned_check = review.fact_evidence_for_version

            def check(version, text, audit, sources):
                if version == "synthetic-v3":
                    return [], ["synthetic_current_veto"] if veto and text.startswith(corrected) else []
                return versioned_check(version, text, audit, sources)

            with length_policy("v1"), patch.object(pipeline, "check_text", side_effect=check_text), \
                    patch.object(pipeline, "grammar", return_value={}), \
                    patch.object(pipeline, "plan_images", return_value=("synthetic style", [])), \
                    patch.object(review, "CURRENT_FACT_CHECKER", "synthetic-v3" if upgrade else "v2"), \
                    patch.object(review, "fact_evidence_for_version", side_effect=check):
                expected = InterruptedError if interrupt else pipeline.UnsafeToTest if veto else Pause
                with self.assertRaises(expected) as outcome:
                    pipeline.evaluate_channel("science", router, save, {"articles": {}}, None, Path("."), catalogue,
                                              ([], []), resume, checkpoints=session)
                if veto:
                    self.assertEqual(str(outcome.exception), "qwen_text_or_source_qa_failed")
            return session, router.report["calls"]

        interrupted, _ = run(interrupt=True)
        response = interrupted.read("requests/audit-correction-2.json")
        self.assertIsNotNone(response)
        self.assertEqual(len(posts), 1)
        self.assertEqual(json.loads(interrupted.read("inputs/audit-correction-2-fact-checker.json")), {"version": "v2"})
        # The next worker understands the original complaint but uses its current
        # checker for final QA. Only the previously unsent QA request is dispatched.
        _, calls = run(upgrade=True)
        self.assertEqual([row["replayed"] for row in calls], [True, False])
        self.assertEqual(len(posts), 2)
        accepted, calls = run()
        self.assertEqual([row["replayed"] for row in calls], [True, True])
        self.assertEqual(accepted.read("requests/audit-correction-2.json"), response)
        self.assertEqual(json.loads(accepted.read("inputs/editorial-selection.json"))["attempt"], 2)
        _, calls = run(upgrade=True, veto=True)
        self.assertEqual([row["replayed"] for row in calls], [True, True])
        self.assertEqual(len(posts), 2)
        rows = self.cloud.access(lambda c: c.db.execute("SELECT actual FROM spend WHERE article=?", (article_id,)).fetchall())
        self.assertEqual([r[0] for r in rows], ["0.01", "0.01"])

    def test_seedream_only_rejects_photos_and_uses_separately_metered_recovery(self):
        session = Session(self.cloud, self.article)
        session.seedream_only = True
        with self.assertRaisesRegex(CoreBlocked, "legends_seedream_illustration_required"):
            session.accept_image(0, {"kind": "photo"}, b"fixture")
        session.require_seedream_artifact({"kind": "illustration", "model": MODELS["image"], "ai_generated": True})
        self.assertEqual(classify("image-03-seedream-recovery-attempt-1", "image"), ("images", "missing_image", 3))
        self.assertEqual(classify("image-03-seedream-recovery-attempt-2", "image"), ("images", "image_correction", 3))
        self.assertEqual(classify("image-03-seedream-recovery-attempt-2-qas", "brain"),
                         ("images", "required_check", None))
        self.assertFalse(session.pin_legacy_legends_images())
        session.save("requests/plan.json", b"fixture")
        self.assertFalse(Session(self.cloud, self.article).pin_legacy_legends_images())

    def test_visual_review_format_keeps_older_requests_and_pins_new_ones(self):
        from unittest.mock import patch
        from src.editorial_routerai_two_articles import Spend

        router = self.router()
        old = "image-00-attempt-1-qas"
        pending = "image-01-attempt-1-qas"
        archived = "image-02-attempt-1-qas"
        new = "image-03-attempt-1-qas"
        router.session.save(f"requests/{old}.json", b"{}")
        router.session.save(f"requests/{pending}.generation.json", b"{}")
        router.session.save(f"requests/{archived}.claudy-before.json", b"{}")
        with patch.object(Spend, "chat") as dispatch:
            for stage in (old, pending, archived, new):
                router.chat("legends", stage, "brain", "Synthetic prompt", 700, pictures=("fixture",))
            self.assertEqual([call.args[3] for call in dispatch.call_args_list[:3]], ["Synthetic prompt"] * 3)
            compact = dispatch.call_args.args[3]
            self.assertIn("компактный JSON", compact)
        router.session.save(f"requests/{new}.json", b"{}")
        restarted = self.router()
        with patch.object(Spend, "chat") as dispatch:
            restarted.chat("legends", new, "brain", "Synthetic prompt", 700, pictures=("fixture",))
            self.assertEqual(dispatch.call_args.args[3], compact)

    def test_pending_photo_needs_original_provenance_for_private_package(self):
        image = {"kind": "photo", "source": "Wikimedia Commons", "rights_status": "rights_review_pending",
                 "ai_generated": False, "source_page": "https://commons.wikimedia.org/wiki/File:Fixture.jpg",
                 "original_asset_url": "https://upload.wikimedia.org/fixture.jpg", "creator": "Synthetic author",
                 "sha256": "a" * 64}
        self.assertTrue(private_photo_provenance(image))
        for field, value in (("original_asset_url", "https://example.com/fixture.jpg"),
                             ("creator", ""), ("sha256", None), ("ai_generated", True)):
            self.assertFalse(private_photo_provenance({**image, field: value}))

    def test_storage_retries_get_500_but_does_not_resend_put(self):
        store = GitHubStore("fixture")
        error = HTTPError("https://api.github.com", 500, "synthetic outage", {}, None)
        with patch("src.editorial_zen_cloud.time.sleep"), patch.object(store.opener, "open",
                side_effect=[error, BytesIO(b'{"status":"ok"}')]) as transport:
            self.assertEqual(store.api("/fixture"), {"status": "ok"})
            self.assertEqual(transport.call_count, 2)
        with patch.object(store.opener, "open", side_effect=error) as transport:
            with self.assertRaisesRegex(StorageUnavailable, "cloud_storage_unavailable"):
                store.api("/fixture", {"content": "synthetic"})
            transport.assert_called_once()

    def test_storage_confirms_immutable_write_if_response_was_lost(self):
        store = GitHubStore("fixture")
        with patch.object(store, "write", side_effect=StorageUnavailable("cloud_storage_unavailable")) as write, \
                patch.object(store, "read", return_value=(b"synthetic", None)) as read:
            store.immutable("fixture", b"synthetic")
            write.assert_called_once()
            read.assert_called_once_with("fixture")

    def test_storage_distinguishes_rate_limits_from_access_denials(self):
        store = GitHubStore("fixture")
        for headers, code in (({"X-RateLimit-Remaining": "0"}, "cloud_storage_rate_limited"),
                              ({"Retry-After": "30"}, "cloud_storage_rate_limited"),
                              ({}, "cloud_http_403")):
            error = HTTPError("https://api.github.com", 403, "synthetic denial", headers, None)
            with patch.object(store.opener, "open", side_effect=error) as transport:
                with self.assertRaisesRegex(CoreBlocked, code):
                    store.api("/fixture")
                transport.assert_called_once()

    def test_session_reuses_archived_checkpoints_without_caching_misses(self):
        session = Session(self.cloud, self.article)
        with patch.object(self.store, "read", wraps=self.store.read) as read:
            self.assertIsNone(session.read("fixture.json"))
            self.store.immutable(session.prefix + "fixture.json", b"fixture")
            self.assertEqual(session.read("fixture.json"), b"fixture")
            self.assertEqual(session.read("fixture.json"), b"fixture")
            self.assertEqual(read.call_count, 3)  # two requests plus the fake store CAS

    def test_paid_visual_plan_is_matched_against_exact_historical_request(self):
        from src.editorial_memory import digest
        from src.editorial_routerai_two_articles import chat_payload, json_bytes

        router = self.router()
        plan = "Synthetic historical visual plan"
        model = router.models["brain"]
        level = router.reasoning["brain"]
        fingerprint = digest(json_bytes({"path": "/chat/completions", "body": {
            "model": model, **chat_payload(plan, 5000, level)}}))
        router.session.save("requests/image-plan-correction.json", json_bytes({"fingerprint": fingerprint}))
        self.assertTrue(router.matches_saved_visual_plan_correction(plan))
        self.assertFalse(router.matches_saved_visual_plan_correction("Altered synthetic plan"))
        self.assertEqual(self.calls, [])

    def test_last_cinema_repair_stops_after_three_distinct_candidates(self):
        self.assertEqual(classify("image-05-repair-2-attempt-2-qas", "brain"),
                         ("images", "required_check", None))
        self.assertEqual(classify("image-05-repair-2-attempt-3-qas", "brain"),
                         ("images", "required_check", None))
        with self.assertRaisesRegex(CoreBlocked, "unknown_routerai_operation"):
            classify("image-05-repair-2-attempt-4-qas", "brain")

    def test_creator_recovery_excludes_previous_gallery_and_attempts(self):
        from src.editorial_routerai_two_articles import creator_unused_stills

        attempted, previously_sent, unused = "a" * 64, "b" * 64, "c" * 64
        film = {"qid": "Q1", "original_title": "Fixture", "year": 2024}
        stills = [{**film, "sha256": sha, "source_page": "fixture", "asset_url": "fixture",
                   "scene": "fixture", "source_type": "official_press"} for sha in
                  (attempted, previously_sent, unused)]
        checkpoint = Session(self.cloud, self.article)
        checkpoint.save("cinema/attempts/image-06-attempt-1.json",
                        json.dumps({"original_sha256": attempted}).encode())
        checkpoint.save("inputs/cinema-fresh-gallery-recovery.json",
                        json.dumps({"candidates": [previously_sent]}).encode())
        self.assertEqual(creator_unused_stills(checkpoint, film, {"Q1": {"stills": stills}}),
                         {"Q1": {"stills": [stills[2]]}})

    def test_creator_studio_registry_rejects_unpinned_cdn_image(self):
        from unittest.mock import Mock
        from src.editorial_cinema import creator_studio_registry, fetch_still
        from src.editorial_http import Blocked

        film = {"qid": "Q1", "original_title": "The Creator", "year": 2023}
        row = creator_studio_registry(film)["Q1"]["stills"][0]
        download = Mock(return_value=b"not the pinned image")
        with self.assertRaisesRegex(Blocked, "film_press_asset_outside_gallery"):
            fetch_still({**row, "asset_url": row["asset_url"] + "&unverified=1"}, film, download)
        download.assert_not_called()
        with self.assertRaisesRegex(Blocked, "film_still_sha_mismatch"):
            fetch_still(row, film, download)
        download.assert_called_once()

    def test_all_classified_gallery_rounds_can_resume_with_accepted_images(self):
        from unittest.mock import Mock
        from src.editorial_cinema import CINEMA_GALLERY_ROUNDS
        from src.editorial_routerai_two_articles import illustrate

        checkpoint = Mock()
        checkpoint.image.return_value = ({"kind": "photo"}, b"fixture")
        for round_number in CINEMA_GALLERY_ROUNDS:
            with self.subTest(round_number=round_number), \
                    patch("src.editorial_routerai_two_articles.decode_candidate", return_value=(None, None)), \
                    patch("src.editorial_routerai_two_articles.thumbnail", return_value="fixture"):
                stage = f"image-00-repair-{round_number}-attempt-1-qas"
                self.assertEqual(classify(stage, "brain"), ("images", "required_check", None))
                rows, _, failed = illustrate(Mock(), Mock(), {}, "cinema", {}, "Fixture", "", [{}],
                                              Mock(), Path("."), 0, [], checkpoints=checkpoint, film={"qid": "Q1"},
                                              repairs={0: {}}, repair_round=round_number, gallery_stills={0: {}})
                self.assertEqual((len(rows), failed), (1, []))

    def test_gallery_recovery_is_a_bounded_metered_image_stage(self):
        for operation in ("cinema-gallery-recovery", "image-05-repair-3-attempt-1-qas",
                          "image-05-repair-3-attempt-1-scene-review",
                          "image-05-repair-3-attempt-1-qas-length-retry",
                          "cinema-press-gallery-recovery", "image-05-repair-4-attempt-1-qas",
                          "cinema-fresh-gallery-recovery", "image-05-repair-5-attempt-1-qas",
                          "cinema-unused-gallery-recovery", "image-05-repair-6-attempt-1-qas",
                          "cinema-creator-studio-gallery", "image-05-repair-7-attempt-1-qas",
                          "archived-photo-repair", "image-05-repair-8-attempt-3-qas",
                          "archived-diagram-repair", "image-05-repair-9-attempt-1-qas"):
            self.assertEqual(classify(operation, "brain"), ("images", "required_check", None))
        for operation in ("image-05-repair-3-attempt-2-qas", "image-05-repair-4-attempt-2-qas",
                          "image-05-repair-5-attempt-2-qas", "image-05-repair-8-attempt-4-qas", "image-05-repair-9-attempt-2-qas"):
            with self.assertRaisesRegex(CoreBlocked, "unknown_routerai_operation"):
                classify(operation, "brain")
        with self.assertRaisesRegex(CoreBlocked, "unknown_routerai_operation"):
            classify("cinema-gallery-recovery", "image")

    def transport(self, path, _, payload=None, **kwargs):
        if path == "/models":
            return {"data": [{"id": model, "pricing_units": {"image_output": "image"},
                              "pricing": {"image_output": "1.92"}} for model in MODELS.values()]}
        self.calls.append((path, payload))
        if self.fail:
            raise TimeoutError("no billing receipt")
        return {"usage": {"cost": "1.25"}, "choices": [{"message": {"content": "synthetic"},
                                                       "finish_reason": "stop"}]}

    def router(self):
        return MeteredRouter(Session(CloudCore(self.store), self.article), "fixture",
                            transport=self.transport, balance=lambda _: 100)

    def plan(self, router, message="fixture"):
        return router.request("legends", "plan", "brain", "/chat/completions", {"prompt": message}, 2)

    def test_sunburst_generation_is_pinned_metered_and_replayed(self):
        from src.editorial_routerai import SUNBURST
        from src.editorial_zen_core import settings_canonical

        models = {"plan": MODELS["brain"], "draft": MODELS["draft"], "edit": MODELS["edit"],
                  "visual_plan": MODELS["brain"], "images": SUNBURST}
        reasoning = {role: "off" for role in models}
        import hashlib
        settings = {"models": {"revision": 7, "value": models,
                               "hash": hashlib.sha256(settings_canonical(models, reasoning).encode()).hexdigest()},
                    "reasoning": reasoning}
        intent = {**self.intent, "id": "sunburst-fixture", "editorialSettings": settings}
        self.cloud.access(lambda c: c.submit(intent), change=True)
        article = "sunburst-fixture/legends/1"
        for stage in ("plan", "draft", "edit", "visual_plan"):
            self.cloud.access(lambda core: core.stage_result(article, stage, {"status": "passed"}), change=True)

        def transport(path, token, payload=None, **kwargs):
            if path == "/models":
                rows = self.transport(path, token)["data"]
                rows.append({"id": SUNBURST, "pricing": {"image_output": "0.0032", "prompt": "0.0005"},
                             "pricing_units": {"image_output": "token", "prompt": "token"},
                             "supported_aspect_ratios": ["16:9"], "supported_image_sizes": ["1K"],
                             "supported_qualities": ["medium"]})
                return {"data": rows}
            if path.endswith("/endpoints"):
                return {"data": {"endpoints": [{"provider_name": "OpenAI"}]}}
            self.calls.append((path, payload))
            return {"usage": {"cost": "0.94"}, "data": [{"b64_json": "Zml4dHVyZQ=="}]}

        retained = []
        for _ in range(2):
            session = Session(CloudCore(self.store), article)
            router = MeteredRouter(session, "fixture", transport=transport, balance=lambda _: 100)
            router.generate("legends", "image-00-attempt-1", "fixture", 0, retained.append)
        self.assertEqual(self.calls, [("/images", {
            "model": SUNBURST, "prompt": "fixture", "n": 1, "aspect_ratio": "16:9",
            "resolution": "1K", "output_format": "jpeg", "quality": "medium"})])
        self.assertEqual(retained, [b"fixture", b"fixture"])
        self.assertEqual(self.cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "0.94")

    def test_undecodable_illustration_never_buys_a_pixel_check_but_keeps_the_repair_guard(self):
        from src import editorial_routerai_two_articles as pipeline
        from src.editorial_length import length_policy
        from src.editorial_zen_executor import SEED_ROUTE
        from unittest.mock import Mock
        from base64 import b64encode

        seen = []

        def transport(path, token, body=None, **kwargs):
            if path == "/models":
                return {"data": [{"id": model, "pricing_units": {"image_output": "image",
                                  "prompt": "token", "completion": "token"},
                                  "pricing": {"image_output": "1", "prompt": "0.0001", "completion": "0.0001"}}
                                 for model in set(MODELS.values())]}
            if path == SEED_ROUTE:
                return {"data": {"endpoints": [{"tag": "seed", "country": "sg"}]}}
            if path == "/images":
                seen.append("image")
                # Different unreadable payloads keep the existing attempt limit.
                raw = b64encode(f"broken-{len(seen)}".encode()).decode()
                return {"data": [{"b64_json": raw}], "usage": {"cost": "0.4"}}
            self.assertEqual(path, "/chat/completions")
            text = body["messages"][-1]["content"]
            if "Локальная проверка" in text:
                seen.append("fix")
                answer = {"fix": "Blue door in the hallway"}
            elif "Предлагаемая замена:" in text:
                seen.append("guard")
                answer = {"compatible": True}
            else:
                self.fail("no valid pixels to send for review")
            return {"usage": {"cost": "0.01"}, "choices": [
                {"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}]}

        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        scene = {"kind": "illustration", "brief": "Door in the hall", "subject": "Door"}
        index = Mock()
        index.save.side_effect = OSError("broken image")
        for _ in range(2):
            session = Session(CloudCore(self.store), self.article)
            router = MeteredRouter(session, "synthetic", transport=transport, balance=lambda _: 100)
            with tempfile.TemporaryDirectory() as root, length_policy("v3"):
                result = pipeline.illustrate(router, session.save, {}, "legends", {"intro": ["Hall."]},
                                             "Title", "Style", [scene], index, Path(root), 0, [],
                                             checkpoints=session)
            self.assertEqual(result, ([], [], [0]))
            self.assertEqual(seen, ["image", "fix", "guard"] * 4 + ["image"])
            for n in range(1, 6):
                step = f"image-00-attempt-{n}"
                record = json.loads(session.read(f"legends/attempts/{step}-qa.json"))
                self.assertEqual((record["status"], record["review_skipped"]), ("rejected", "no_pixels"))
                self.assertNotIn("qwen", record)
                self.assertIsNone(session.read(f"requests/{step}-qas.json"))
            self.assertFalse(session.registered_images)

    def test_old_paid_continuation_requires_a_complete_chain_before_verified_replay(self):
        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        prefix = "image-00"
        attempt = prefix + "-attempt-2"

        def check():
            return session.stop_repeated_unreadable(attempt, prefix, 2)

        self.assertTrue(check())
        # A reservation without its receipt must not be mistaken for no work.
        self.cloud.access(lambda c: c.reserve_call(
            self.article + "/" + attempt + "-correction", self.article, "images", "required_check", 1),
            change=True)
        for step in (attempt + "-correction", attempt + "-retry-check", prefix + "-attempt-3"):
            with self.assertRaisesRegex(CoreBlocked, "image_attempt_artifact_integrity_failed"):
                check()
            session.save(f"requests/{step}.json", b"legacy")
        self.assertFalse(check())  # Eligibility to inspect all replies, not approval.
        self.assertEqual(self.calls, [])

    def test_missing_pixels_preserve_old_qa_and_block_orphaned_or_truncated_payments(self):
        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        step = "image-00-attempt-1-qas"
        session.save(f"requests/{step}.json", b"legacy")
        self.assertFalse(session.skip_empty_pixel_review(step))  # Normal reply verification still required.
        retry = step + "-length-retry"
        with self.assertRaisesRegex(CoreBlocked, "image_review_reply_missing_after_dispatch"):
            self.router().chat_attempt(retry, "brain", "prompt", 2000, ())
        session.save(f"requests/{retry}.json", b"retry")
        self.assertEqual(self.router().chat_attempt(retry, "brain", "prompt", 2000, ()), ("prompt", 2000))
        for n, suffix in enumerate((".generation", ".claudy-before", "-length-retry"), 1):
            other = f"image-{n:02d}-attempt-1-qas"
            session.save(f"requests/{other}{suffix}.json", b"legacy")
            with self.assertRaisesRegex(CoreBlocked, "image_review_reply_missing_after_dispatch"):
                session.skip_empty_pixel_review(other)
        charged = "image-04-attempt-1-qas"
        self.cloud.access(lambda c: c.reserve_call(
            self.article + "/" + charged, self.article, "images", "required_check", 1), change=True)
        with self.assertRaisesRegex(CoreBlocked, "image_review_reply_missing_after_dispatch"):
            session.skip_empty_pixel_review(charged)
        self.assertEqual(self.calls, [])

    def test_image_batch_reserves_each_request_before_overlapping_transport(self):
        from threading import Barrier, Lock

        session = Session(self.cloud, self.article)
        session.account_lane = "legends"
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        entered = Barrier(3, timeout=5)
        calls_lock = Lock()
        holds = {}
        def account(action, job, operation, outcome=None, *, lane, batch=None):
            with calls_lock:
                self.assertEqual(lane, "legends")
                if action == "claim":
                    self.assertTrue(batch)
                    holds[operation] = batch
                else:
                    holds.pop(operation, None)
        session.account = account

        def transport(path, token, payload=None, **options):
            if path == "/models":
                return self.transport(path, token)
            if path.endswith("/endpoints"):
                return {"data": {"endpoints": [{"tag": "seed", "country": "sg"}]}}
            entered.wait()
            self.assertEqual(len(set(holds.values())), 1)
            return {"usage": {"cost": "1.25"}, "data": [{"b64_json": "Zml4dHVyZQ=="}]}

        router = MeteredRouter(session, "fixture", transport=transport, balance=lambda _: 100)
        def work(child, slot):
            retained = []
            child.generate("legends", f"image-{slot:02d}-attempt-1", "fixture", 0, retained.append)
            return retained[0]
        self.assertEqual(router.image_slots([0, 1, 2], work), [b"fixture"] * 3)
        self.assertEqual(holds, {})
        self.assertEqual(len(router.report["calls"]), 3)
        self.assertEqual(self.cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "3.75")
        self.assertEqual(router.image_slots([0, 1, 2], work), [b"fixture"] * 3)
        self.assertEqual(sum(call["replayed"] for call in router.report["calls"]), 3)

    def test_account_hold_closes_after_settlement_and_recovers_lost_close(self):
        events = []
        def account(action, job_id, operation, outcome=None):
            events.append((action, operation, outcome))
            if action == "close":
                self.assertEqual(self.cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "1.25")
                if len(events) == 2:
                    raise CoreBlocked("synthetic_close_receipt_lost")
        def router():
            return MeteredRouter(Session(CloudCore(self.store), self.article, account=account), "fixture",
                                 transport=self.transport, balance=lambda _: 100)
        with self.assertRaisesRegex(CoreBlocked, "close_receipt_lost"):
            self.plan(router())
        self.plan(router())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([e[0] for e in events], ["claim", "close", "close"])
        self.assertEqual(events[0][1], self.article + "/plan")

    def test_racing_registration_wins_before_the_reservation_compare_and_swap(self):
        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        other = CloudCore(self.store)
        evidence = {"sha256": "a" * 64, "original_sha256": "b" * 64, "match_model": "fixture",
                    "perceptual_hash": "1" * 16, "image_embedding": []}
        write = self.store.write
        winner = []

        def register_first(path, data, revision):
            if path == STATE and not winner:
                winner.append(True)
                other.access(lambda c: c.register_image(self.article, 3, evidence), change=True)
            write(path, data, revision)

        with patch.object(self.store, "write", side_effect=register_first), \
                self.assertRaisesRegex(CoreBlocked, "image_slot_already_passed"):
            self.cloud.access(lambda c: c.reserve_call("late", self.article, "images", "missing_image",
                                                       "1", slot=3), change=True)
        self.assertEqual(winner, [True])
        self.assertIn(3, Session(other, self.article).registered_images)
        self.assertEqual(other.access(lambda c: c.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0]), 0)

    def test_cloud_conflict_retries_reservation_but_response_replays_once(self):
        self.store.conflict = True
        first = self.plan(self.router())
        self.assertEqual(self.plan(self.router()), first)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]["model"], MODELS["brain"])
        self.assertEqual(self.cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "1.25")
        with self.assertRaisesRegex(CoreBlocked, "input_changed"):
            self.plan(self.router(), "changed")

    def test_duplicate_film_is_replaced_once_from_the_remaining_frozen_catalogue(self):
        cinema_job = {"id": "cinema-fixture", "mode": "autonomous", "plan": {
            "items": [{"channel": "cinema", "count": 2}], "day": None, "instructions": ""}}
        self.cloud.access(lambda c: c.submit(cinema_job), change=True)
        first, second = ("cinema-fixture/cinema/1", "cinema-fixture/cinema/2")
        already_used = {"original_title": "First synthetic film", "year": 2025}
        alternative = {"original_title": "Second independent film", "year": 2025}
        options = [already_used, alternative]
        session = Session(self.cloud, second)
        self.assertIsNone(session.cinema_correction_options(already_used, options))
        self.cloud.access(lambda c: c.register_title(first, "cinema", "First synthetic film (2025)"),
                          change=True)
        self.assertEqual(session.cinema_correction_options(already_used, options), [alternative])
        self.assertEqual(session.cinema_correction_options(already_used, []), [alternative])
        self.assertEqual(classify("film-plan-correction", "brain"), ("plan", "required_correction", None))


    def test_cinema_source_replacement_pins_evidence_and_replays_same_request(self):
        from unittest.mock import Mock
        from src.editorial_http import Blocked
        from src.editorial_routerai_two_articles import cinema_evidence_with_replacement

        job = "source-fixture"
        self.cloud.access(lambda c: c.submit({"id": job, "mode": "autonomous", "plan": {
            "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}}), change=True)
        article = job + "/cinema/1"
        options = [
            {"qid": "Q1", "title": "Synthetic original", "original_title": "Synthetic original", "year": 2025},
            {"qid": "Q2", "title": "Synthetic alternative", "original_title": "Synthetic alternative", "year": 2024,
             "reviewSources": ["https://example.invalid/fixture"]}]
        def plan(option):
            return {**option, "film_title": option["title"], "title": option["title"],
                    "assignment": "Synthetic assignment", "format": "review", "spoilers": False}
        original, replacement = map(plan, options)
        evidence = cinema_snapshot(options[1])
        verify = Mock(side_effect=[Blocked("cinema_review_source_depth_missing"), evidence])
        calls = []

        def transport(path, token, payload=None, **kwargs):
            if path == "/models":
                return {"data": [{"id": model,
                                  "pricing_units": {"image_output": "image", "prompt": "token", "completion": "token"},
                                  "pricing": {"image_output": "1.92", "prompt": "0.0001", "completion": "0.001"}}
                                 for model in MODELS.values()]}
            calls.append(path)
            return {"usage": {"cost": "1.25"}, "choices": [{"message": {"content": json.dumps(replacement)},
                                                            "finish_reason": "stop"}]}

        def run():
            session = Session(self.cloud, article)
            spend = MeteredRouter(session, "fixture", transport=transport, balance=lambda _: 100)
            return cinema_evidence_with_replacement(spend, session, original,
                                                    options, {}, verify, [], 0, enabled=True)
        self.assertEqual(run(), (replacement, evidence))
        self.assertEqual(run(), (replacement, evidence))
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(calls, ["/chat/completions"])
        self.assertEqual(self.cloud.access(lambda c: c.snapshot())["budget"]["meteredRub"], "1.25")
        self.assertEqual(classify("film-source-plan-correction", "brain"), ("plan", "required_correction", None))
        self.assertEqual(self.cloud.access(lambda c: c.db.execute(
            "SELECT title FROM titles WHERE article=?", (article,)).fetchone()[0]),
            "Synthetic alternative (2024)")

    def test_cinema_source_replacement_does_not_run_on_paid_draft_or_manual_mode(self):
        from unittest.mock import Mock
        from src.editorial_http import Blocked
        from src.editorial_routerai_two_articles import cinema_evidence_with_replacement

        for mode, paid in (("autonomous", True), ("manual", False)):
            checkpoints = Mock(mode=mode, next_stage="plan")
            checkpoints.read.side_effect = lambda name: b"fixture" if paid and name == "requests/draft.json" else None
            checkpoints.cinema_evidence.side_effect = Blocked("cinema_review_source_depth_missing")
            spend = Mock()
            reason = "cinema_evidence_checkpoint_missing_after_plan" if paid else "cinema_review_source_depth_missing"
            with self.assertRaisesRegex(Blocked, reason):
                cinema_evidence_with_replacement(spend, checkpoints, {"qid": "Q1"},
                                                  [], {}, Mock(), [], 0, enabled=True)
            spend.chat.assert_not_called()
            checkpoints.save.assert_not_called()

    def test_image_attempt_replays_verified_source_bytes(self):
        from src.editorial_memory import digest

        session = Session(self.cloud, self.article)
        metadata = {"source": "Synthetic fixture"}
        name = "legends/attempts/image-00-attempt-1"
        self.assertIsNone(session.read_attempt_asset(name + ".source", name + ".json"))
        session.save(name + ".json", json.dumps({"asset": metadata, "original_sha256": digest(b"fixture")}).encode())
        with self.assertRaisesRegex(CoreBlocked, "image_attempt_artifact_integrity_failed"):
            session.read_attempt_asset(name + ".source", name + ".json")
        session.save(name + ".source", b"fixture")
        self.assertEqual(session.read_attempt_asset(name + ".source", name + ".json"), (b"fixture", metadata))

    def test_incomplete_or_ambiguous_attempt_does_not_read_the_pixels_or_repeat_a_request(self):
        session = Session(self.cloud, self.article)
        name = "legends/attempts/image-00-attempt-1"
        before = dict(self.store.data)
        duplicate = (b'{"original_sha256":"' + b"a" * 64 + b'","asset":{"source":"other","source":"fixture"}}')
        for raw in (b"[]", b"{", b"{}", b'{"asset":null}', b'{"asset":{}}', duplicate,
                    b'{"asset":{"source":"fixture"}}', b'{"asset":{"source":"fixture"},"original_sha256":"bad"}'):
            with self.subTest(raw=raw), patch.object(session, "read", return_value=raw) as read:
                with self.assertRaisesRegex(CoreBlocked, "image_attempt_artifact_integrity_failed"):
                    session.read_attempt_asset(name + ".source", name + ".json")
                read.assert_called_once_with(name + ".json")
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def _image_set(self, count):
        from src.editorial_memory import digest

        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        rows = [{"file": f"image-{i:02d}.jpg", "sha256": digest(f"image {i}"),
                 "original_sha256": digest(f"raw {i}"), "perceptual_hash": digest(f"hash {i}")[:16],
                 "match_model": "fixture", "image_embedding": []} for i in range(8)]
        for slot in range(count):
            self.cloud.access(lambda c: c.register_image(self.article, slot, rows[slot]), change=True)
        return session, rows

    def test_only_the_ordered_registered_set_may_finish_the_image_stage(self):
        session, rows = self._image_set(7)
        before = dict(self.store.data)
        for wrong in (rows[:6], rows, [rows[1], rows[0], *rows[2:7]], [rows[0]] * 7,
                      [{**rows[0], "file": "image-07.jpg"}, *rows[1:7]],
                      [{**rows[0], "original_sha256": "f" * 64}, *rows[1:7]]):
            with self.assertRaises(CoreBlocked):
                session.complete_images(wrong)
        with self.assertRaisesRegex(CoreBlocked, "image_slots_incomplete"):
            session.pass_stage("images", {"slot_0": "passed"})
        self.assertEqual(self.store.data, before)
        session.complete_images(rows[:7])
        final = dict(self.store.data)
        session.complete_images(rows[:7])
        self.cloud.access(lambda c: c.register_image(self.article, 0, rows[0]), change=True)
        with self.assertRaisesRegex(CoreBlocked, "stage_already_passed"):
            self.cloud.access(lambda c: c.register_image(self.article, 7, rows[7]), change=True)
        self.assertEqual(self.store.data, final)
        self.assertEqual(self.calls, [])

    def test_missing_and_invalid_slot_numbers_cannot_complete_an_image_set(self):
        session, rows = self._image_set(6)
        before = dict(self.store.data)
        for slot in (-1, 8, True, 6.0):
            with self.assertRaisesRegex(CoreBlocked, "invalid_image_slot"):
                self.cloud.access(lambda c: c.register_image(self.article, slot, rows[6]), change=True)
        with self.assertRaisesRegex(CoreBlocked, "image_slots_incomplete"):
            session.complete_images(rows[:7])
        self.assertEqual(self.store.data, before)

    def test_registration_racing_completion_rechecks_the_whole_set_on_cas_retry(self):
        session, rows = self._image_set(7)
        other = CloudCore(self.store)
        write = self.store.write
        winner = []

        def register_last(path, data, revision):
            if path == STATE and not winner:
                winner.append(True)
                other.access(lambda c: c.register_image(self.article, 7, rows[7]), change=True)
            write(path, data, revision)

        with patch.object(self.store, "write", side_effect=register_last), \
                self.assertRaisesRegex(CoreBlocked, "image_slots_incomplete"):
            session.complete_images(rows[:7])
        self.assertEqual(winner, [True])
        self.assertEqual(Session(other, self.article).next_stage, "images")
        session.complete_images(rows)
        result = json.loads(other.access(lambda c: c.check_stage(self.article, "images"))["images"])
        self.assertEqual(result["checks"], {f"slot_{i}": "passed" for i in range(8)})
        self.assertEqual(Session(other, self.article).next_stage, "qa")
        self.assertEqual(self.calls, [])

    def _concurrent_image(self, **metadata):
        from src.editorial_memory import digest

        writer = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            writer.pass_stage(stage)
        reader = Session(CloudCore(self.store), self.article)
        raw = b"synthetic retained asset"
        row = {"file": "image-00.jpg", "sha256": digest(raw), "original_sha256": digest(b"synthetic source"),
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": [1.0, 0.0]}
        row.update(metadata)
        writer.save("legends/images/image-00.jpg", raw)
        writer.save("legends/images/image-00.json", json.dumps(row).encode())
        writer.accept_image(0, row, raw)
        return reader, row, raw

    def test_stale_worker_cannot_generate_an_already_registered_image_before_stage_completion(self):
        from unittest.mock import Mock

        reader, _, _ = self._concurrent_image()
        self.assertNotIn(0, reader.registered_images)
        reader.account = Mock(side_effect=AssertionError("unexpected hold"))

        def transport(path, token, *args, **kwargs):
            if path == "/models":
                return self.transport(path, token)
            if path.endswith("/endpoints"):
                return {"data": {"endpoints": [{"tag": "seed", "country": "sg", "provider_name": "OpenAI"}]}}
            raise AssertionError("unexpected generation")

        router = MeteredRouter(reader, "fixture", transport=transport, balance=lambda _: 100)
        before = dict(self.store.data)
        with self.assertRaisesRegex(CoreBlocked, "image_slot_already_passed"):
            router.generate("legends", "image-00-attempt-1", "fixture", 0, self.calls.append)
        reader.account.assert_not_called()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.data, before)

    def test_parallel_image_registration_refreshes_once_even_after_accepted_marker_was_written(self):
        reader, row, raw = self._concurrent_image()
        self.assertNotIn(0, reader.registered_images)
        before = dict(self.store.data)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(reader.core, "access", wraps=reader.core.access) as refresh:
            for _ in range(2):
                self.assertEqual(reader.image(0, Path(directory)), (row, raw))
            refresh.assert_called_once()
        from hashlib import sha256

        manifest = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        expected = {k: v for k, v in row.items() if k != "file"}
        expected.update(schema="zen-core/image-registration-v2", manifest_sha256=sha256(manifest).hexdigest())
        self.assertEqual(reader.registered_images[0], json.dumps(expected, sort_keys=True))
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_same_pixels_cannot_hide_changed_or_ambiguous_provenance_during_restore(self):
        _, row, _ = self._concurrent_image(creator="Автор", license="Fixture", attribution="A",
                                           source_page="https://example.invalid/one", rights_status="not_checked")
        original = dict(self.store.data)
        cases = [json.dumps({**row, field: "changed"}) for field in
                 ("creator", "license", "source_page", "rights_status")]
        cases.append(json.dumps({k: v for k, v in row.items() if k != "attribution"}))
        cases.append('{"license":"other",' + json.dumps(row)[1:])
        for recovering in (False, True):
            for index, data in enumerate(cases):
                self.store.data = dict(original)
                reader = Session(CloudCore(self.store), self.article)
                name = reader.prefix + "accepted/0.json"
                if recovering:
                    del self.store.data[name]
                    name = reader.prefix + "legends/images/image-00.json"
                self.store.data[name] = data.encode()
                before = dict(self.store.data)
                with self.subTest(recovering=recovering, index=index), tempfile.TemporaryDirectory() as folder:
                    with self.assertRaisesRegex(CoreBlocked, "accepted_image_immutable"):
                        reader.image(0, Path(folder))
                    self.assertFalse(list(Path(folder).iterdir()))
                    self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_partial_or_mistyped_image_registrations_cannot_restore_either_copy(self):
        _, row, _ = self._concurrent_image()
        complete = {k: v for k, v in row.items() if k != "file"}
        broken = [json.dumps({k: v for k, v in complete.items() if k != missing}) for missing in complete]
        version = {"schema": "zen-core/image-registration-v2", "manifest_sha256": "1" * 64}
        broken.extend(json.dumps({**complete, **extra}) for extra in (
            {"schema": version["schema"]}, {"manifest_sha256": "1" * 64}, version,
            {**version, "schema": "unknown"}, {**version, "manifest_sha256": "a" * 63}))
        broken.append('{"match_model":"other",' + json.dumps(complete)[1:])
        broken.extend([json.dumps({**complete, "image_embedding": [True, False]}),
                       json.dumps({**complete, "file": row["file"]}), "null", "[]", "{"])
        for recovering in (False, True):
            reader = Session(CloudCore(self.store), self.article)
            if recovering:
                del self.store.data[reader.prefix + "accepted/0.json"]
            before = dict(self.store.data)
            with tempfile.TemporaryDirectory() as directory, \
                    patch.object(self.store, "immutable", side_effect=AssertionError("unverified restore")):
                for index, evidence in enumerate(broken):
                    with self.subTest(recovering=recovering, case=index):
                        reader.registered_images[0] = evidence
                        with self.assertRaisesRegex(CoreBlocked, "accepted_image_immutable"):
                            reader.image(0, Path(directory))
                        self.assertEqual(list(Path(directory).iterdir()), [])
            self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_matching_sidecar_and_ledger_still_need_a_complete_phash_on_resume(self):
        reader, row, _ = self._concurrent_image()
        before = dict(self.store.data)
        for value in (None, "bad", "non-hexadecimal!", "f" * 17):
            broken = {**row, "perceptual_hash": value}
            evidence = json.dumps({k: v for k, v in broken.items() if k != "file"}, sort_keys=True)
            with self.subTest(value=value), self.assertRaisesRegex(CoreBlocked, "accepted_image_immutable"):
                reader._verify_image_row(0, broken, evidence)
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_identical_but_invalid_image_metadata_is_not_a_valid_resume(self):
        reader, row, _ = self._concurrent_image()
        before = dict(self.store.data)
        for key, value in (("original_sha256", "not-a-hash"), ("match_model", ""),
                           ("image_embedding", {}), ("image_embedding", [True, False])):
            broken = {**row, key: value}
            evidence = json.dumps({k: v for k, v in broken.items() if k != "file"}, sort_keys=True)
            with self.subTest(key=key), self.assertRaisesRegex(CoreBlocked, "accepted_image_immutable"):
                reader._verify_image_row(0, broken, evidence)
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_accepted_marker_without_registration_is_not_an_unfilled_image_slot(self):
        session = Session(self.cloud, self.article)
        session.save("accepted/0.json", b"{}")
        before = dict(self.store.data)
        with tempfile.TemporaryDirectory() as directory, self.assertRaisesRegex(CoreBlocked, "accepted_image_immutable"):
            session.image(0, Path(directory))
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_recover_registered_image_after_manifest_write_interruption(self):
        from src.editorial_memory import digest

        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        raw = b"synthetic image bytes"
        sha = digest(raw)
        row = {"file": "image-00.jpg", "sha256": sha, "original_sha256": sha,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        sidecar = json.dumps(row).encode()
        session.save("legends/images/image-00.jpg", raw)
        session.save("legends/images/image-00.json", sidecar)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.assertIsNone(session.image(0, path))
            self.cloud.access(lambda c: c.register_image(self.article, 0, row), change=True)
            self.assertEqual(session.image(0, path), (row, raw))
            self.assertEqual(session.read("accepted/0.json"), sidecar)
            self.assertEqual((path / row["file"]).read_bytes(), raw)

    def test_image_plan_correction_is_a_metered_visual_check(self):
        self.assertEqual(classify("image-plan-correction", "brain"), ("visual_plan", "required_check", None))

    def test_pinned_plan_and_visual_models_send_distinct_reasoning(self):
        import hashlib
        from types import SimpleNamespace

        models = {"plan": MODELS["edit"], "draft": MODELS["draft"], "edit": MODELS["edit"],
                  "visual_plan": MODELS["brain"], "images": MODELS["image"]}
        reasoning = {"plan": "high", "draft": "low", "edit": "low", "visual_plan": "medium", "images": "off"}
        canonical = json.dumps([[role, model, reasoning[role]] for role, model in models.items()],
                               separators=(",", ":"))
        session = SimpleNamespace(plan={"editorialSettings": {
            "models": {"revision": 1, "hash": hashlib.sha256(canonical.encode()).hexdigest(), "value": models},
            "reasoning": reasoning,
        }})
        router = MeteredRouter(session, "fixture", transport=self.transport, balance=lambda _: 100)

        def reply(*args, **kwargs):
            router.report["calls"].append({})
            return {"choices": [{"message": {"content": "synthetic"}, "finish_reason": "stop"}]}

        with patch.object(router, "text_bound", return_value=2), patch.object(router, "request", side_effect=reply) as send:
            router.chat("legends", "plan", "brain", "Synthetic fixture", 100)
            router.chat("legends", "editorial_and_image_plan", "brain", "Synthetic fixture", 100)
        planning, visual = [call.args for call in send.call_args_list]
        self.assertEqual((router.models[planning[2]], planning[4]["reasoning"]),
                         (models["plan"], {"effort": "high"}))
        self.assertEqual((router.models[visual[2]], visual[4]["reasoning"]),
                         (models["visual_plan"], {"effort": "medium"}))

    def test_executor_preserves_the_slot_blocker_instead_of_generic_assembly_status(self):
        from src.editorial_zen_executor import execute

        detail = {"stage": "legends/image-03-attempt-5", "slot": 3, "attempt": 5,
                  "reason": "verified_photo_unavailable", "model": None,
                  "recommended_action": "find_source_backed_replacement"}

        def rejected(channel, router, save, report, *args, **kwargs):
            report["articles"][channel] = {"assembled": False, "blocker": detail}

        with (patch("src.editorial_zen_executor.ImageIndex"),
              self.assertRaisesRegex(CoreBlocked, "verified_photo_unavailable")):
            execute(self.cloud, self.article, "synthetic", transport=self.transport, pipeline=rejected,
                    guard=lambda *_: 0, account=lambda *_: {})
        job = self.cloud.access(lambda core: core.snapshot())["jobs"][0]
        self.assertEqual(job["articles"][0]["stages"][0]["reason"], detail["reason"])
        diagnostics = [json.loads(raw) for name, raw in self.store.data.items() if "/diagnostics/" in name]
        self.assertEqual(diagnostics, [detail])

    def test_length_retry_keeps_original_stage_and_slot_policy(self):
        self.assertEqual(classify("plan-length-retry", "brain"), ("plan", "new_article", None))
        self.assertEqual(classify("image-05-attempt-3-qas-length-retry", "brain"),
                         ("images", "required_check", None))

    def test_partial_restore_never_adds_new_text_image_or_reasoning_policies(self):
        from src.editorial_marker_cleanup import pin_contract
        from src.editorial_routerai_two_articles import pinned_legends_shot_requirements

        before = dict(self.store.data)
        visual = "editorial_and_image_plan"
        review = "image-05-attempt-4-qas"
        for stage in ("plan", "draft", "edit", visual, review):
            for suffix in (".json", ".generation.json", ".claudy-before.json", ".claudy-after.json",
                           ".claudy-settlement.json", "-length-retry.json", "-length-retry.generation.json"):
                with self.subTest(stage=stage, suffix=suffix):
                    self.store.data = dict(before)
                    router = self.router()
                    session = router.session
                    session.save("requests/" + stage + suffix, b"")
                    restored = dict(self.store.data)
                    if stage == review:
                        self.assertEqual(router.chat_reasoning(stage, "medium", True), "medium")
                    else:
                        self.assertFalse(pin_contract(session, "v3"))
                        if stage == visual:
                            self.assertFalse(pinned_legends_shot_requirements(session))
                    self.assertEqual(self.store.data, restored)
        self.assertEqual(self.calls, [])

    def test_unrelated_receipts_still_allow_new_policies_and_saved_policies_take_priority(self):
        from src.editorial_marker_cleanup import pin_contract
        from src.editorial_routerai_two_articles import pinned_legends_shot_requirements

        router = self.router()
        session = router.session
        stage = "image-05-attempt-4-qas"
        session.save("requests/plan-extra.generation.json", b"unrelated")

        def check_pins(current):
            self.assertTrue(pin_contract(current.session, "v3"))
            self.assertEqual(pinned_legends_shot_requirements(current.session), 2)
            self.assertEqual(current.chat_reasoning(stage, "medium", True), "off")

        check_pins(router)
        session.save("requests/editorial_and_image_plan.claudy-after.json", b"after")
        session.save("requests/" + stage + ".generation.json", b"generation")
        saved = dict(self.store.data)
        check_pins(self.router())
        self.assertEqual(self.store.data, saved)
        self.assertEqual(self.calls, [])

    def test_ambiguous_policy_pins_never_select_a_request_format_or_overwrite_history(self):
        stage = "article_visual_review"
        base = dict(self.store.data)
        for value in (b"true", b"false", b"1", b"0", b'false,"legacyPhotoPlan":true', b"null"):
            with self.subTest(images=value):
                self.store.data = dict(base)
                session = Session(self.cloud, self.article)
                session.save("inputs/legends-seedream-contract.json", b'{"legacyPhotoPlan":' + value + b"}")
                unchanged = dict(self.store.data)
                if value in (b"true", b"false"):
                    self.assertIs(session.pin_legacy_legends_images(), value == b"true")
                else:
                    with self.assertRaisesRegex(CoreBlocked, "invalid_legends_seedream_contract"):
                        session.pin_legacy_legends_images()
                self.assertEqual(self.store.data, unchanged)
        for raw in (b'{"reasoning":"medium","reasoning":"off"}', b'{"reasoning":"off","other":0}', b"{"):
            with self.subTest(reasoning=raw):
                self.store.data = dict(base)
                router = self.router()
                router.reasoning.update(brain="medium", visual_plan="medium")
                router.session.save(f"requests/{stage}.reasoning.json", raw)
                unchanged = dict(self.store.data)
                with patch.object(router, "request") as request, self.assertRaisesRegex(
                        CoreBlocked, "invalid_saved_reasoning_policy"):
                    router.chat("legends", stage, "brain", "fixture", 200)
                request.assert_not_called()
                self.assertEqual(self.store.data, unchanged)
        self.assertEqual(self.calls, [])

    def test_contact_review_quotes_every_byte_and_preserves_all_findings_on_length(self):
        from src.editorial_routerai_two_articles import SYSTEM

        router = self.router()
        stage = "article_visual_review"
        prompt = "Проверь все сцены. Не должно быть лиц и надписей."
        sheet = "data:image/jpeg;base64,Zml4dHVyZQ=="
        result = {"passed": False, "best_cover_slot": 4, "issues": ["0: лицо", "5: надпись"]}

        def answer(channel, op, role, path, payload, bound, *, reserve):
            router.report["calls"].append({})
            first = op == stage
            self.assertIn(op, {stage, stage + "-length-retry"})
            text, picture = payload["messages"][-1]["content"]
            self.assertEqual(picture, {"type": "image_url", "image_url": {"url": sheet}})
            self.assertTrue(text["text"].startswith(prompt + "\n"))
            self.assertEqual(text["text"].count("Верни один короткий JSON"), 1)
            self.assertIn("каждый обнаруженный недостаток", text["text"])
            self.assertEqual(payload["max_tokens"], 1536 if first else 2000)
            self.assertEqual(bound, (role, len((SYSTEM + text["text"]).encode()) + 3256,
                                     payload["max_tokens"]))
            self.assertEqual(reserve, 7)
            return {"choices": [{"finish_reason": "length" if first else "stop",
                                 "message": {"content": '{"passed":true' if first else json.dumps(result)}}]}

        with patch.object(router, "text_bound", side_effect=lambda *args: args), \
                patch.object(router, "request", side_effect=answer) as calls:
            raw = router.chat("legends", stage, "brain", prompt, 1000, pictures=(sheet,), reserve=7)
        self.assertEqual(json.loads(raw), result)
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(self.calls, [])

    def test_contact_format_is_per_attempt_and_does_not_rewrite_paid_history(self):
        stage = "article_visual_review"
        retry = stage + "-length-retry"
        sheet = ("sheet",)
        base = dict(self.store.data)
        for historic_retry in (False, True):
            self.store.data = dict(base)
            old = self.router().session
            old.save("requests/" + stage + ".json", b"historical")
            if historic_retry:
                old.save("requests/" + retry + ".generation.json", b"paid")
            before = dict(self.store.data)
            router = self.router()
            self.assertEqual(router.chat_attempt(stage, "visual_plan", "old", 1000, sheet), ("old", 1000))
            value = router.chat_attempt(retry, "visual_plan", "old", 2000, sheet)
            self.assertEqual(value == ("old", 2000), historic_retry)
            self.assertEqual(value[1], 2000)
            self.assertTrue(all(self.store.data[k] == v for k, v in before.items()))
            self.assertEqual(len(self.store.data), len(before) + int(not historic_retry))
            pinned = dict(self.store.data)
            self.assertEqual(self.router().chat_attempt(retry, "visual_plan", "old", 2000, sheet), value)
            self.assertEqual(self.store.data, pinned)
        self.store.data = dict(base)
        router = self.router()
        router.session.save("requests/" + stage + ".format.json", b"{}")
        before = dict(self.store.data)
        with self.assertRaisesRegex(CoreBlocked, "invalid_visual_review_format"):
            router.chat("legends", stage, "brain", "fixture", 1000, pictures=sheet)
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.calls, [])

    def test_short_reasoning_override_persists_without_modifying_historical_payload(self):
        router = self.router()
        stage = "image-05-attempt-3-qas"
        router.session.save(f"requests/{stage}.json", b"synthetic historical fixture")
        self.assertEqual(router.chat_reasoning(stage, "medium", True), "medium")
        new = "image-05-attempt-4-qas"
        self.assertEqual(router.chat_reasoning(new, "medium", True), "off")
        router.session.save(f"requests/{new}.json", b"synthetic replay fixture")
        self.assertEqual(self.router().chat_reasoning(new, "medium", True), "off")

    def test_deadline_blocks_new_charge_but_replays_saved_response(self):
        router = self.router()
        router.session.paid_call_cutoff = 0
        with self.assertRaisesRegex(Pause, "pilot_paid_call_deadline"):
            self.plan(router)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.cloud.access(lambda c: c.snapshot())["budget"]["unsettledRequest"])

        saved = self.plan(self.router())
        self.assertEqual(self.plan(router), saved)
        self.assertEqual(len(self.calls), 1)

    def test_checkpoint_fingerprint_keeps_the_historical_key_order(self):
        # Paid checkpoints saved since the first order hash {"model": ..., **payload}
        # with an unsorted serializer. Reordering the keys silently invalidated every
        # saved response and blocked all articles with paid_checkpoint_input_changed.
        from src.editorial_memory import digest
        from src.editorial_zen_executor import json_bytes
        self.plan(self.router(), "synthetic fixture")
        payload = {"prompt": "synthetic fixture"}
        legacy = digest(json_bytes({"path": "/chat/completions", "body": {"model": MODELS["brain"], **payload}}))
        reordered = digest(json_bytes({"path": "/chat/completions", "body": {**payload, "model": MODELS["brain"]}}))
        self.assertNotEqual(legacy, reordered, "serializer is order-sensitive; keep the order pinned")
        session = Session(CloudCore(self.store), self.article)
        self.assertEqual(json.loads(session.read("requests/plan.json"))["fingerprint"], legacy)
        self.plan(self.router(), "synthetic fixture")
        self.assertEqual(len(self.calls), 1, "a saved response replays without another paid call")

    def test_lost_reply_is_recognised_only_after_the_owner_closed_the_charge(self):
        self.fail = True
        with self.assertRaises(TimeoutError):
            self.plan(self.router())
        session = Session(CloudCore(self.store), self.article)
        self.assertFalse(session.closed_without_response("plan"), "an open charge stays a blocker")
        operation = self.article + "/plan"
        self.cloud.access(lambda c: c.retain_bounded_uncertain(operation, c.db.execute(
            "SELECT main FROM spend WHERE id=?", (operation,)).fetchone()[0], "a" * 64), change=True)
        self.assertTrue(Session(CloudCore(self.store), self.article).closed_without_response("plan"))
        self.assertFalse(session.closed_without_response("draft"))
        self.assertEqual(len(self.calls), 1)

    def test_payload_cannot_override_the_pinned_model(self):
        with self.assertRaisesRegex(CoreBlocked, "payload_must_not_choose_model"):
            self.router().request("legends", "plan", "brain", "/chat/completions",
                                  {"model": "other/model", "prompt": "synthetic"}, 2)
        self.assertEqual(self.calls, [])

    def test_live_receipt_survives_an_older_ledger_restore_without_redispatch(self):
        before = dict(self.store.data)
        router = self.router()

        def interrupted(*args, on_generation_id, **kwargs):
            self.calls.append("sent")
            on_generation_id("rai-synthetic-generation")
            raise TimeoutError("receipt persisted before the answer")

        router.transport = interrupted
        with self.assertRaises(TimeoutError):
            self.plan(router)
        receipt = router.session.prefix + "requests/plan.generation.json"
        raw = self.store.data[receipt]
        self.assertEqual(json.loads(raw)["generationId"], "rai-synthetic-generation")
        for marker in (raw, b"", b"not-json"):
            with self.subTest(marker_bytes=len(marker)):
                self.store.data = {**before, receipt: marker}
                restored = dict(self.store.data)
                retry = self.router()
                with patch.object(retry, "balance", side_effect=AssertionError("balance lookup")), \
                        self.assertRaisesRegex(CoreBlocked, "routerai_reply_missing_after_dispatch"):
                    self.plan(retry)
                self.assertEqual(self.store.data, restored)
        self.assertEqual(self.calls, ["sent"])

    def test_only_the_exact_stage_or_its_followup_freezes_a_new_request(self):
        from src.editorial_plan_contract import has_request_marker

        before = dict(self.store.data)
        for suffix in (".claudy-before.json", ".claudy-after.json", ".claudy-settlement.json",
                       "-length-retry.json", "-length-retry.generation.json"):
            with self.subTest(suffix=suffix):
                self.store.data = dict(before)
                session = self.router().session
                session.save("requests/plan" + suffix, b"evidence")
                self.assertTrue(has_request_marker(session, "plan"))
                self.assertFalse(has_request_marker(session, "draft"))
                saved = dict(self.store.data)
                with self.assertRaisesRegex(CoreBlocked, "routerai_reply_missing_after_dispatch"):
                    self.plan(self.router())
                self.assertEqual(self.store.data, saved)
        self.assertEqual(self.calls, [])

    def test_complete_replies_still_replay_and_length_retry_has_its_own_receipt(self):
        router = self.router()

        def received(*args, on_generation_id, **kwargs):
            on_generation_id("rai-synthetic-generation")
            return self.transport(*args, **kwargs)

        router.transport = received
        saved = self.plan(router)
        self.assertEqual(self.plan(self.router()), saved)
        with self.assertRaisesRegex(CoreBlocked, "paid_checkpoint_input_changed"):
            self.plan(self.router(), "changed")
        retry = ("legends", "plan-length-retry", "brain", "/chat/completions", {"prompt": "longer"}, 2)
        followup = router.request(*retry)
        self.assertEqual(self.router().request(*retry), followup)
        self.assertEqual(len(self.calls), 2)

    def test_private_request_inventory_is_exact_fresh_and_never_relies_on_truncation(self):
        from src.editorial_plan_contract import has_request_marker
        from src.editorial_zen_cloud import REPO, ROOT

        session = self.router().session
        store = GitHubStore("fixture")
        directory = ROOT + "/" + session.prefix + "requests/"
        private = {"full_name": REPO, "visibility": "private", "private": True}

        def item(name):
            return {"type": "file", "name": name, "path": directory + name}

        other = item("plan-extra.generation.json")
        marker = item("plan-length-retry.generation.json")
        with patch.object(session.core, "store", store):
            with patch.object(store, "api", side_effect=[private, [other], private, [other, marker]]) as api:
                self.assertFalse(has_request_marker(session, "plan"))
                self.assertTrue(has_request_marker(session, "plan"))
                self.assertEqual(api.call_count, 4)  # two privacy checks + two fresh directory reads
            for entries in ([other] * 1000, [{**other, "path": "different"}], [{**other, "type": "dir"}]):
                with patch.object(store, "api", side_effect=[private, entries]), \
                        self.assertRaisesRegex(CoreBlocked, "cloud_request_inventory_incomplete"):
                    has_request_marker(session, "plan")
            with patch.object(store, "api", return_value={**private, "private": False}), \
                    self.assertRaisesRegex(CoreBlocked, "cloud_repository_not_private"):
                has_request_marker(session, "plan")

    def test_private_view_probes_only_complete_fresh_scoped_request_metadata(self):
        from src.editorial_plan_contract import has_request_marker
        from src.editorial_zen_cloud import REPO, ROOT

        session = self.router().session
        source = GitHubStore("fixture")
        private = {"full_name": REPO, "visibility": "private", "private": True}
        directory = ROOT + "/" + session.prefix + "requests/"
        view = self.store
        prefixes = {session.prefix}
        view.request_inventory = source.delegate_request_inventory(view, prefixes)
        prefixes.clear()  # the scope is immutable
        def item(name):
            return {"type": "file", "name": name, "path": directory + name}
        other = item("plan-extra.generation.json")
        followup = item("plan-length-retry.claudy-settlement.json")
        with patch.object(view, "read", side_effect=AssertionError("unexpected body")), \
                patch.object(view, "list", side_effect=AssertionError("unverified listing")), \
                patch.object(view, "write", side_effect=AssertionError("unexpected mutation")), \
                patch.object(source, "api", side_effect=[private, [other], private, [other, followup],
                                                        {**private, "private": False}]) as api:
            self.assertFalse(has_request_marker(session))
            self.assertTrue(session.has_request_artifacts(iter(["requests/plan-length-retry.claudy-settlement.json"])))
            with self.assertRaisesRegex(CoreBlocked, "cloud_repository_not_private"):
                has_request_marker(session)
            route = "/contents/" + directory.rstrip("/") + "?ref=main"
            self.assertEqual([c.args[0] for c in api.call_args_list], ["", route, "", route, ""])
        for listing in ([other] * 1000, [other, other], [{**other, "path": "foreign"}],
                        [{**other, "type": "dir"}], [{**other, "name": "../plan.json"}]):
            with patch.object(source, "api", side_effect=[private, listing]), \
                    self.assertRaisesRegex(CoreBlocked, "cloud_request_inventory_incomplete"):
                has_request_marker(session)
        with patch.object(source, "api", return_value={**private, "private": False}) as api, \
                self.assertRaisesRegex(CoreBlocked, "cloud_repository_not_private"):
            source.write(session.prefix + "requests/plan.json", b"synthetic", None)
        api.assert_called_once_with("")
        # Merely finding a filename cannot make a missing response reusable.
        self.assertIsNone(session.read("requests/plan.json"))

    def test_request_inventory_refuses_confused_delegations_and_unknown_lists(self):
        from src.editorial_plan_contract import has_request_marker

        session = self.router().session
        source = GitHubStore("fixture")
        view = self.store
        foreign = Store()
        other = "articles/" + "a" * 64 + "/"
        with patch.object(source, "api", side_effect=AssertionError("out of scope")):
            for bad in (object(), source.delegate_request_inventory(foreign, {session.prefix}),
                        source.delegate_request_inventory(view, {other})):
                view.request_inventory = bad
                with self.assertRaisesRegex(CoreBlocked, "cloud_request_inventory_scope_invalid"):
                    has_request_marker(session)
            view.request_inventory = source.delegate_request_inventory(view, {session.prefix})
            for name in ("delivery/manifest.json", "requests/../plan.json"):
                with self.assertRaisesRegex(CoreBlocked, "cloud_request_inventory_scope_invalid"):
                    session.has_request_artifacts((name,))
            source.branch = "foreign"
            with self.assertRaisesRegex(CoreBlocked, "cloud_request_inventory_scope_invalid"):
                has_request_marker(session)
        del view.request_inventory
        with patch.object(view, "list", side_effect=AssertionError("unverified listing")):
            self.assertFalse(has_request_marker(session, "plan"))
            view.data[session.prefix + "requests/plan.generation.json"] = b"{}"
            self.assertTrue(has_request_marker(session, "plan"))
            with patch.object(view, "read", side_effect=CoreBlocked("read_failed")), \
                    self.assertRaisesRegex(CoreBlocked, "read_failed"):
                has_request_marker(session, "draft")

    def test_routerai_recovery_binds_reply_and_receipt_before_accounting(self):
        from decimal import Decimal
        from unittest.mock import Mock
        from src.editorial_zen_core import Core

        router = self.router()

        def transport(*args, on_generation_id, **kwargs):
            self.calls.append("sent")
            on_generation_id("rai-synthetic-123")
            return {"usage": {"cost": Decimal("1.2500")}, "result": "synthetic"}

        router.transport = transport
        with patch.object(Core, "settle", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
            self.plan(router)
        base = router.session.prefix + "requests/plan"
        receipt, reply = base + ".generation.json", base + ".json"
        saved = dict(self.store.data)
        envelope = json.loads(saved[reply])
        generation = json.loads(saved[receipt])
        cases = {
            receipt: [None, b"", b"null", b'{"operation":"other",' + saved[receipt][1:]] + [
                json.dumps({**generation, key: value}).encode()
                for key, value in (("schema", "other"), ("operation", "other/legends/1/plan"),
                                   ("model", "other"), ("fingerprint", "0" * 64),
                                   ("generationId", ""), ("generationId", "rai-other"))],
            reply: [b"not-json", saved[reply].replace(b'"cost":', b'"cost":"1.50","cost":', 1)] + [
                json.dumps({**envelope, key: value}).encode()
                for key, value in (("schema", "unknown"), ("replySha256", "0" * 64), ("provider", "claudy"),
                                   ("answer", {"usage": {"cost": "0.01"}, "result": "synthetic"}),
                                   ("answer", {**envelope["answer"], "result": "another article"}))],
        }
        for path, values in cases.items():
            for index, value in enumerate(values):
                with self.subTest(path=path[len(base):], case=index):
                    self.store.data = dict(saved)
                    if value is None:
                        del self.store.data[path]
                    else:
                        self.store.data[path] = value
                    restored = dict(self.store.data)
                    retry = self.router()
                    retry.session.account = Mock()
                    with self.assertRaisesRegex(CoreBlocked, "routerai_checkpoint_evidence_invalid"):
                        self.plan(retry)
                    self.assertEqual(self.store.data, restored)
                    retry.session.account.assert_not_called()
        self.store.data = dict(saved)
        self.assertEqual(self.plan(self.router()), envelope["answer"])
        self.assertEqual(self.calls, ["sent"])

    def test_historical_replies_with_optional_generation_and_duration_replay_unchanged(self):
        from src.editorial_zen_core import Core

        router = self.router()

        def transport(*args, on_generation_id, **kwargs):
            on_generation_id("rai-example")
            return self.transport(*args, **kwargs)

        router.transport = transport
        with patch.object(Core, "settle", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
            self.plan(router)
        saved = dict(self.store.data)
        base = router.session.prefix + "requests/plan"
        reply, receipt = base + ".json", base + ".generation.json"
        current = json.loads(saved[reply])
        for duration in (False, True):
            for header in (False, True):
                with self.subTest(duration=duration, header=header):
                    historical = {"fingerprint": current["fingerprint"], "answer": current["answer"]}
                    if duration:
                        historical["transport_seconds"] = 1.25
                    raw = json.dumps(historical).encode()
                    self.store.data = {**saved, reply: raw}
                    if not header:
                        del self.store.data[receipt]
                    self.assertEqual(self.plan(self.router()), current["answer"])
                    self.assertEqual(self.store.data[reply], raw)
        self.store.data = {**saved, reply: raw, receipt: b"{}"}
        with self.assertRaisesRegex(CoreBlocked, "routerai_checkpoint_evidence_invalid"):
            self.plan(self.router())
        self.assertEqual(len(self.calls), 1)

    def test_legacy_numeric_cost_matches_exact_settlement_without_rounding_or_resending(self):
        from src.editorial_zen_core import Core

        router = self.router()
        with patch.object(Core, "settle", side_effect=RuntimeError("fixture")), self.assertRaises(RuntimeError):
            self.plan(router)
        key = router.session.prefix + "requests/plan.json"
        pin = json.loads(self.store.data[key])["fingerprint"]
        cost = "1.00000000000000001"
        raw = ('{"fingerprint":"' + pin + '","answer":{"usage":{"cost":' + cost + '}}}').encode()
        saved = {**self.store.data, key: raw}
        op = self.article + "/plan"
        for settled in (None, cost, "1.0"):
            self.store.data = saved.copy()
            if settled:
                self.cloud.access(lambda c: c.settle(op, settled), change=True)
            if settled == "1.0":
                with self.assertRaisesRegex(CoreBlocked, "settlement_amount_conflict"):
                    self.plan(self.router())
            else:
                self.plan(self.router())
            self.assertEqual(self.cloud.access(lambda c: c.checked_spend(op)["actual"]), settled or cost)
            self.assertEqual(self.store.data[key], raw)
            self.assertEqual(len(self.calls), 1)

    def test_unknown_response_never_calls_provider_again(self):
        self.fail = True
        with self.assertRaises(TimeoutError):
            self.plan(self.router())
        self.fail = False
        with self.assertRaisesRegex(CoreBlocked, "request_already_seen"):
            self.plan(self.router())
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.cloud.access(lambda c: c.snapshot())["budget"]["unsettledRequest"])

    def test_saved_response_recovers_crash_before_settlement(self):
        from src.editorial_zen_core import Core
        with patch.object(Core, "settle", side_effect=RuntimeError("fixture crash")):
            with self.assertRaises(RuntimeError):
                self.plan(self.router())
        self.plan(self.router())
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.cloud.access(lambda c: c.snapshot())["budget"]["unsettledRequest"])

    def test_seed_catalog_does_not_establish_commercial_rights(self):
        transport = lambda *_: {"data": {"endpoints": [{"tag": "seed", "country": "sg"}]}}
        verify_seed_route("fixture", transport)
        self.assertFalse(seed_rights_verified(self.store))
        wrong_route = lambda *_: {"data": {"endpoints": [{"tag": "other", "country": "sg"}]}}
        with self.assertRaisesRegex(CoreBlocked, "seedream_route_unverified"):
            verify_seed_route("fixture", wrong_route)

    def test_seedream_attestation_must_be_unambiguous_before_commercial_use(self):
        from hashlib import sha256
        from unittest.mock import Mock
        from src.editorial_zen_executor import execute

        proof = b"synthetic evidence"
        key, body = "rights/seedream.json", "rights/seedream-commercial-evidence"
        record = {"model": MODELS["image"], "country": "sg", "provider": "seed", "via": "RouterAI",
                  "commercial_editorial_use": True, "evidence_sha256": sha256(proof).hexdigest()}
        valid = json.dumps(record).encode()
        self.store.data.update({key: valid, body: proof})
        session = Session(self.cloud, self.article)
        row = {"source": "RouterAI", "model": MODELS["image"], "rights_status": "rights_review_pending"}
        self.assertEqual(session._image_provenance([row])[0], {"rights": True})
        self.store.data[body] = b"other"
        self.assertFalse(seed_rights_verified(self.store))
        self.store.data[body] = proof

        denied = Mock(side_effect=AssertionError("unexpected provider or account access"))
        for extra in (b'"commercial_editorial_use":false', b'"evidence_sha256":"other"', b'"model":"other"'):
            with self.subTest(extra=extra), patch.object(self.store, "read", wraps=self.store.read) as reader:
                self.store.data[key] = b"{" + extra + b"," + valid[1:]
                before = self.store.data.copy()
                session.seedream_private = False
                self.assertEqual(session._image_provenance([row])[0], {"rights": False})
                session.seedream_private = True
                self.assertEqual(session._image_provenance([row])[0], {"generated_image_provenance": True})
                with patch("src.editorial_zen_executor.CONFIG") as config:
                    config.read_bytes.return_value = b'{"image_sources":"seedream"}'
                    with self.assertRaisesRegex(CoreBlocked, "seedream_commercial_terms_unverified"):
                        execute(self.cloud, self.article, "fixture", transport=denied, balance=denied,
                                guard=lambda *_: 0, account=denied, claudy=denied)
                self.assertNotIn(body, [call.args[0] for call in reader.call_args_list])
                self.assertEqual(self.store.data, before)
                denied.assert_not_called()

    def test_four_models_and_seedream_without_rights_document(self):
        import base64

        self.plan(self.router())
        session = Session(self.cloud, self.article)
        session.pass_stage("plan")
        router = self.router()
        router.request("legends", "draft", "draft", "/chat/completions", {}, 2)
        session.pass_stage("draft")
        router.request("legends", "edit", "edit", "/chat/completions", {}, 2)
        session.pass_stage("edit")
        session.pass_stage("visual_plan")
        raw = b"synthetic paid response"
        def transport(path, token, payload=None, **kwargs):
            if path.endswith("/endpoints"):
                return {"data": {"endpoints": [{"tag": "seed", "country": "sg"}]}}
            if path == "/images":
                self.calls.append((path, payload))
                return {"usage": {"cost": "1.92"},
                        "data": [{"b64_json": base64.b64encode(raw).decode()}]}
            return self.transport(path, token, payload, **kwargs)
        def generation():
            data = []
            MeteredRouter(Session(CloudCore(self.store), self.article), "fixture",
                          transport=transport, balance=lambda _: 100).generate(
                              "legends", "image-04-attempt-1", "synthetic", 0, data.append)
            return data
        self.assertEqual(generation(), [raw])
        self.assertEqual(generation(), [raw])
        self.assertEqual([body["model"] for _, body in self.calls], list(MODELS.values()))

    def test_semi_autonomous_approval_is_persistent(self):
        self.intent.update(id="semi", mode="semi_autonomous")
        self.cloud.access(lambda c: c.submit(self.intent), change=True)
        article = "semi/legends/1"
        for stage in ("plan", "draft", "edit", "visual_plan"):
            self.cloud.access(lambda c: c.stage_result(article, stage, {"status": "passed"}), change=True)
        with self.assertRaisesRegex(CoreBlocked, "human_stage"):
            Session(self.cloud, article).permit("images")
        self.cloud.access(lambda c: c.approve_stage(article, "images"), change=True)
        Session(CloudCore(self.store), article).permit("images")

    def test_image_rehydration_uses_saved_artifact_without_provider(self):
        from src.editorial_memory import digest
        session = Session(self.cloud, self.article)
        for stage in ("plan", "draft", "edit", "visual_plan"):
            session.pass_stage(stage)
        raw = b"synthetic retained asset"
        row = {"file": "image-04.jpg", "sha256": digest(raw), "original_sha256": digest(raw),
               "perceptual_hash": "ffffffffffffffff", "match_model": "fixture",
               "image_embedding": [1.0], "model": MODELS["image"], "rights_status": "rights_review_pending"}
        session.save("legends/images/image-04.jpg", raw)
        session.accept_image(4, row, raw)
        with tempfile.TemporaryDirectory() as directory:
            restored, data = Session(CloudCore(self.store), self.article).image(4, Path(directory))
            self.assertEqual(restored, row)
            self.assertEqual(data, raw)
            self.assertEqual((Path(directory) / row["file"]).read_bytes(), raw)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
