from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.editorial_zen_core import Core, CoreBlocked, SEEDREAM_EDITOR_ROUND


class CoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "private.sqlite"
        self.now = datetime(2026, 11, 24, 20, 59, tzinfo=timezone.utc)
        self.core = Core(self.path, clock=lambda: self.now)
        self.addCleanup(self.core.db.close)
        self.intent = {"id": "test", "plan": {"items": [{"channel": "legends", "count": 2}],
                                           "day": None, "instructions": "private"}}
        self.core.submit(self.intent)

    def started(self):
        article = "test/legends/1"
        for stage in ("plan", "draft", "edit", "visual_plan"):
            self.core.stage_result(article, stage, {"status": "passed"})
        return article

    def test_operation_cannot_reserve_for_a_different_article_and_legacy_ids_still_work(self):
        article = "test/legends/1"
        for key in ("test/legends/2/plan", "test/science/1/plan", "other/legends/1/plan", "test/legends/1/"):
            with self.subTest(key=key), self.assertRaisesRegex(CoreBlocked, "ledger_operation_mismatch"):
                self.core.reserve_call(key, article, "plan", "new_article", 2)
        self.assertEqual(self.core.db.execute("SELECT count(*) FROM spend").fetchone()[0], 0)
        for key in ("opaque", article + "/plan", article + "/legacy/step"):
            self.core.reserve_call(key, article, "plan", "new_article", 2)
            self.core.settle(key, "1.25")
            self.core.settle(key, "1.25")
        self.assertEqual(self.core.budget(self.core.day())["meteredRub"], "3.75")

    def test_restored_row_cannot_settle_or_release_another_articles_reservation(self):
        article = "test/legends/1"
        op = article + "/plan"
        self.core.reserve_call(op, article, "plan", "new_article", 2)
        with self.core.db:
            self.core.db.execute("UPDATE spend SET article='test/legends/2' WHERE id=?", (op,))
        saved = self.core.db.serialize()
        for operation, args in ((self.core.release_unsent, ()), (self.core.settle, ("1.25",)),
                                (self.core.reconcile, ("1.25", "a" * 64)),
                                (self.core.retain_bounded_uncertain, ("1.80", "b" * 64))):
            with self.subTest(operation=operation.__name__), self.assertRaisesRegex(CoreBlocked, "ledger_operation_mismatch"):
                operation(op, *args)
            self.assertEqual(self.core.db.serialize(), saved)

    def test_partial_billing_links_stop_admission_without_rebuilding_history(self):
        article = "test/legends/1"
        op = article + "/plan"
        self.core.reserve_call(op, article, "plan", "new_article", "5")
        initial = self.core.db.serialize()
        for case in ("missing_bound", "missing_settled", "missing_both", "null_bound",
                     "null_settlement", "null_spend", "empty_spend", "unsettled_confirmation",
                     "null_evidence", "broken_bound_evidence"):
            with self.subTest(case=case):
                c = Core(":memory:", checkpoint=initial, clock=lambda: self.now + timedelta(days=31))
                self.addCleanup(c.db.close)
                if case in ("missing_bound", "missing_both", "unsettled_confirmation", "broken_bound_evidence"):
                    c.retain_bounded_uncertain(op, "4", "a" * 64)
                if case in ("missing_settled", "missing_both", "null_settlement",
                            "unsettled_confirmation", "null_evidence"):
                    c.reconcile(op, "3", "b" * 64)
                elif case in ("null_spend", "empty_spend"):
                    c.settle(op, "3")  # no secondary rows; only the spend key is missing
                with c.db:
                    if case.startswith("missing_"):
                        c.db.execute("DELETE FROM spend WHERE id=?", (op,))
                    elif case == "null_bound":
                        # NULL in a NOT IN subquery otherwise hides unrelated pending charges.
                        c.db.execute("INSERT INTO bounded_uncertain_charges VALUES (NULL,?,?)", ("c" * 64, "1"))
                    elif case == "null_evidence":
                        c.db.execute("UPDATE reconciliations SET evidence_sha=NULL")
                    elif case == "broken_bound_evidence":
                        c.db.execute("UPDATE bounded_uncertain_charges SET evidence_sha=?", ("x" * 64,))
                    elif case == "null_settlement":
                        c.db.execute("UPDATE reconciliations SET request=NULL")
                    elif case in ("null_spend", "empty_spend"):
                        c.db.execute("UPDATE spend SET id=?", (None if case == "null_spend" else "",))
                    else:
                        c.db.execute("UPDATE spend SET actual=NULL")
                frozen = c.db.serialize()
                # A missing pointer gives neither a confirmed cost nor permission to retry.
                request = op + "-length-retry" if c.checked_spend(op) else op
                with self.assertRaisesRegex(CoreBlocked, "ledger_billing_history_incomplete"):
                    c.reserve_call(request, article, "plan", "new_article", "3")
                for check in (lambda: c.budget(c.day()), lambda: c.unsettled_in("legends"),
                              c.outstanding_charge_bound):
                    with self.assertRaisesRegex(CoreBlocked, "ledger_billing_history_incomplete"):
                        check()
                self.assertEqual(c.db.serialize(), frozen)

    def test_old_opaque_bound_can_still_be_reconciled_without_double_counting(self):
        c, article = self.core, "test/legends/1"
        c.reserve_call("opaque", article, "plan", "new_article", "5")
        c.retain_bounded_uncertain("opaque", "4", "a" * 64)
        held = c.budget(c.day())
        self.assertEqual((held["boundedUncertainRub"], held["meteredRub"]), ("5", "0"))
        c.reconcile("opaque", "3", "b" * 64)
        c.reserve_call("zero", article, "plan", "new_article", "2")
        c.reconcile("zero", "0", "c" * 64)
        frozen = c.db.serialize()
        budget = c.budget(c.day())
        self.assertEqual((budget["boundedUncertainRub"], budget["meteredRub"]), ("0", "3"))
        self.assertEqual(c.outstanding_charge_bound(), 0)
        self.assertFalse(c.unsettled_in("legends"))
        self.assertEqual(c.db.serialize(), frozen)
        c.reserve_call("next", article, "plan", "new_article", "1")

    def test_rejects_new_work_on_extra_reserve_and_accounts_correction(self):
        article = self.started()
        self.core.reserve_call("image", article, "images", "missing_image", "300", slot=4)
        self.core.settle("image", "300")
        with self.assertRaisesRegex(CoreBlocked, "reserve_only"):
            self.core.reserve_call("new", "test/legends/2", "plan", "new_article", "1")
        self.core.reserve_call("correction", article, "images", "image_correction", "2.5", slot=4)
        self.core.settle("correction", "1.92228192")
        budget = self.core.snapshot()["budget"]
        self.assertEqual(budget["reserveRemainingRub"], "48.07771808")
        self.assertEqual(budget["reserveUses"][0]["reason"], "image_correction")

    def test_pending_reservation_is_shared_and_blocks_at_midnight(self):
        article = self.started()
        self.core.reserve_call("x", article, "images", "missing_image", "3", slot=4)
        other = Core(self.path, clock=lambda: self.now)
        self.addCleanup(other.db.close)
        self.now = datetime(2026, 11, 24, 21, tzinfo=timezone.utc)
        self.assertEqual(other.snapshot()["budget"]["day"], "2026-11-25")
        with self.assertRaisesRegex(CoreBlocked, "unsettled"):
            other.reserve_call("y", article, "images", "missing_image", "3", slot=6)
        with self.assertRaisesRegex(CoreBlocked, "exceeds_reservation"):
            other.settle("x", "3.01")
        self.assertTrue(self.core.snapshot()["budget"]["unsettledRequest"])

    def test_retry_and_already_approved_slot(self):
        article = self.started()
        # Policy v2 orders (the default for new orders) get five attempts per slot.
        for i in range(5):
            self.core.reserve_call(str(i), article, "images", "image_correction" if i else "missing_image",
                                   "2", slot=4)
            self.core.settle(str(i), "1.92228192")
        with self.assertRaisesRegex(CoreBlocked, "image_retry_limit"):
            self.core.reserve_call("sixth", article, "images", "image_correction", "2", slot=4)
        self.core.stage_result(article, "images", {"status": "blocked", "checks": {"slot_5": "passed"}})
        with self.assertRaisesRegex(CoreBlocked, "already_passed"):
            self.core.reserve_call("approved", article, "images", "missing_image", "2", slot=5)

    def test_a_bad_first_phash_cannot_poison_later_registrations(self):
        article = self.started()
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "0000ABCDEF123456", "match_model": "fixture", "image_embedding": []}
        for broken in (None, [], 123, True, "", "f", "-000000000000001", "0" * 15, "g" * 16,
                       "a" * 17, " 000000000000001", "0x00000000000000", "1" * 16 + "\n"):
            with self.subTest(broken=broken), self.assertRaisesRegex(CoreBlocked, "image_evidence_invalid"):
                self.core.register_image(article, 0, {**row, "perceptual_hash": broken})
        self.assertEqual(self.core.db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0)
        self.core.register_image(article, 0, row)
        self.core.register_image(article, 0, row)
        self.assertEqual(self.core.db.execute("SELECT evidence FROM images").fetchone()[0],
                         json.dumps(row, sort_keys=True))
        for distance in (6, 7):
            phash = int(row["perceptual_hash"], 16) ^ ((1 << distance) - 1)
            other = {**row, "sha256": "c" * 64, "original_sha256": "d" * 64, "perceptual_hash": f"{phash:016x}"}
            if distance == 6:
                with self.assertRaisesRegex(CoreBlocked, "image_duplicate"):
                    self.core.register_image(article, 1, other)
            else:
                self.core.register_image(article, 1, other)

    def test_invalid_fingerprints_and_falsey_nonvectors_are_not_new_image_evidence(self):
        article = self.started()
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        for field, invalid in (("sha256", [None, "a" * 63, "g" * 64]),
                               ("original_sha256", ["b" * 64 + "\n", [], 7]),
                               ("match_model", ["", " ", None, "fixture ", {}]),
                               ("image_embedding", ["", None, {}, 0, [True], ["1"], [float("nan")],
                                                    [float("inf")], [10 ** 500]])):
            for bad in invalid:
                with self.subTest(field=field, bad=bad), self.assertRaisesRegex(CoreBlocked, "image_evidence_invalid"):
                    self.core.register_image(article, 0, {**row, field: bad})
        self.assertEqual(self.core.db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0)

    def test_sha_comparison_preserves_case_in_history_but_catches_same_bytes_across_fields(self):
        article = self.started()
        row = {"sha256": "aB" * 32, "original_sha256": "Cd" * 32,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        self.core.register_image(article, 0, row)
        self.core.register_image(article, 0, row)
        other = {**row, "sha256": "e" * 64, "original_sha256": "f" * 64, "perceptual_hash": "c" * 16}
        for source in ("sha256", "original_sha256"):
            for target in ("sha256", "original_sha256"):
                with self.subTest(source=source, target=target), self.assertRaisesRegex(CoreBlocked, "image_duplicate"):
                    self.core.register_image(article, 1, {**other, target: row[source].swapcase()})
        self.assertEqual([r[0] for r in self.core.db.execute("SELECT evidence FROM images")],
                         [json.dumps(row, sort_keys=True)])
        self.core.register_image(article, 1, {**other, "image_embedding": [1.0, 0.0]})

    def test_title_belongs_to_the_article_channel_even_on_replay(self):
        article, other = "test/legends/1", "test/legends/2"
        title = "Свечение над старой набережной"
        with self.assertRaisesRegex(CoreBlocked, "cloud_title_checkpoint_invalid"):
            self.core.register_title(article, "science", title)
        self.assertEqual(self.core.title_history(other, "legends"), [])
        self.core.register_title(article, "legends", title)
        self.core.register_title(article, "legends", title)
        with self.assertRaisesRegex(CoreBlocked, "cloud_title_checkpoint_invalid"):
            self.core.register_title(article, "science", title)
        with self.assertRaisesRegex(CoreBlocked, "duplicate_topic"):
            self.core.register_title(other, "legends", title)
        self.assertEqual(self.core.title_history(article, "legends"), [])
        self.assertEqual(self.core.title_history(other, "legends"), [title])
        # Topic comparison is still scoped to the channel, not global.
        self.core.submit({"id": "new", "plan": {"items": [{"channel": "science", "count": 1}],
                                                "day": None, "instructions": ""}})
        self.core.register_title("new/science/1", "science", title)

    def test_misfiled_title_is_not_ignored_reassigned_or_accepted_on_resume(self):
        article, other = "test/legends/1", "test/legends/2"
        title = "Свечение над старой набережной"
        with self.core.db:
            self.core.db.execute("INSERT INTO titles VALUES (?, ?, ?)", (article, "science", title))
        for channel in ("science", "legends"):
            with self.subTest(channel=channel), self.assertRaisesRegex(CoreBlocked, "cloud_title_checkpoint_invalid"):
                self.core.title_history(other, channel)
        for key in (article, other):
            with self.subTest(key=key), self.assertRaisesRegex(CoreBlocked, "cloud_title_checkpoint_invalid"):
                self.core.register_title(key, "legends", title)
        self.assertEqual(self.core.title_history("new/cinema/1", "cinema"), [])
        self.assertEqual([tuple(r) for r in self.core.db.execute("SELECT article,channel,title FROM titles")],
                         [(article, "science", title)])

    def _prose_pair(self):
        pair = ("test/legends/1", "test/legends/2")
        for article in pair:
            for stage in ("plan", "draft", "edit"):
                self.core.stage_result(article, stage, {"status": "passed"})
        return pair

    def test_bad_archive_words_block_overlap_check_instead_of_disabling_it(self):
        first, second = self._prose_pair()
        text = "Соседняя улица вспыхнула сотнями фонарей."
        self.core.register_prose(first, text)
        for raw in ('{}', '"потеряно"', 'null', '[null]', '[1]', '[{}]', '[[]]', '[""]',
                    '["фонари", "фонари"]', '["ФОНАРИ"]', '["два слова"]', '{', None):
            with self.subTest(raw=raw):
                with self.core.db:
                    self.core.db.execute("UPDATE prose SET terms=? WHERE article=?", (raw, first))
                for article, body in ((first, text), (second, text + "!")):
                    with self.assertRaisesRegex(CoreBlocked, "archive_prose_invalid"):
                        self.core.register_prose(article, body)
                self.assertEqual([r[0] for r in self.core.db.execute("SELECT terms FROM prose")], [raw])
        with self.core.db:
            self.core.db.execute("UPDATE prose SET sha=?,terms=?", ("bad", "[]"))
        with self.assertRaisesRegex(CoreBlocked, "archive_prose_invalid"):
            self.core.register_prose(second, text)

    def test_prose_replay_checks_words_as_well_as_hash_without_rewriting_history(self):
        first, second = self._prose_pair()
        text = "После дождя на тёмной аллее зажглись фонари."
        self.core.register_prose(first, text)
        original = self.core.db.execute("SELECT terms FROM prose").fetchone()[0]
        legacy = json.dumps(json.loads(original), ensure_ascii=False, indent=2)
        with self.core.db:
            self.core.db.execute("UPDATE prose SET terms=?", (legacy,))
        self.core.register_prose(first, text)
        with self.assertRaisesRegex(CoreBlocked, "archive_overlap"):
            self.core.register_prose(second, text + "!")
        self.assertEqual([r[0] for r in self.core.db.execute("SELECT terms FROM prose")], [legacy])
        for swapped in ('["другой"]', '[]'):
            with self.core.db:
                self.core.db.execute("UPDATE prose SET terms=?", (swapped,))
            with self.assertRaisesRegex(CoreBlocked, "accepted_prose_immutable"):
                self.core.register_prose(first, text)
            self.assertEqual(self.core.db.execute("SELECT terms FROM prose").fetchone()[0], swapped)

    def test_prose_without_retained_words_keeps_exact_matching(self):
        first, second = self._prose_pair()
        self.core.register_prose(first, "Я и ты.")
        self.core.register_prose(first, "Я и ты.")
        with self.assertRaisesRegex(CoreBlocked, "archive_overlap"):
            self.core.register_prose(second, "Я и ты.")
        self.core.register_prose(second, "Летняя прогулка по аллее.")

    def test_new_image_metadata_is_immutable_without_persisting_the_source_in_the_index(self):
        article = self.started()
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": [],
               "file": "image-00.jpg", "source_page": "https://example.invalid/one", "license": "Fixture"}
        self.core.register_image(article, 0, row)
        original = self.core.db.execute("SELECT evidence FROM images").fetchone()[0]
        self.assertNotIn(row["source_page"], original)
        self.core.register_image(article, 0, dict(reversed(list(row.items()))))
        for changed in ({**row, "license": "Other"}, {**row, "source_page": "https://example.invalid/two"},
                        {k: v for k, v in row.items() if k != "file"}):
            with self.assertRaisesRegex(CoreBlocked, "accepted_image_immutable"):
                self.core.register_image(article, 0, changed)
        self.assertEqual(self.core.db.execute("SELECT evidence FROM images").fetchone()[0], original)

    def test_legacy_pixel_registration_is_not_backfilled_from_a_later_file(self):
        article = self.started()
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        self.core.register_image(article, 0, row)
        self.core.register_image(article, 0, {**row, "file": "image-00.jpg", "license": "Fixture"})
        self.assertEqual(self.core.db.execute("SELECT evidence FROM images").fetchone()[0],
                         json.dumps(row, sort_keys=True))

    def test_bad_historical_vector_cannot_disable_comparison_with_the_next_image(self):
        article = self.started()
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        damaged = json.dumps({**row, "image_embedding": {}}, sort_keys=True)
        with patch("src.editorial_zen_core.image_evidence", return_value=damaged):
            self.core.register_image(article, 0, row)
        other = {**row, "sha256": "c" * 64, "original_sha256": "d" * 64, "perceptual_hash": "c" * 16}
        with self.assertRaisesRegex(CoreBlocked, "image_evidence_invalid"):
            self.core.register_image(article, 1, other)
        self.assertEqual([r[0] for r in self.core.db.execute("SELECT evidence FROM images")], [damaged])

    def test_bad_historical_phash_blocks_instead_of_skipping_or_rewriting_history(self):
        article = self.started()
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        old = json.dumps({**row, "perceptual_hash": "bad"}, sort_keys=True)
        with patch("src.editorial_zen_core.image_evidence", return_value=old):
            self.core.register_image(article, 0, row)
        other = {**row, "sha256": "c" * 64, "original_sha256": "d" * 64, "perceptual_hash": "c" * 16}
        with self.assertRaisesRegex(CoreBlocked, "image_evidence_invalid"):
            self.core.register_image(article, 1, other)
        self.assertEqual([r[0] for r in self.core.db.execute("SELECT evidence FROM images")], [old])

    def test_other_worker_cannot_reserve_a_correction_once_the_slot_is_registered(self):
        article = self.started()
        other = Core(self.path, clock=lambda: self.now)
        self.addCleanup(other.db.close)
        self.core.reserve_call("initial", article, "images", "missing_image", "2", slot=4)
        self.core.settle("initial", "1.25")
        row = {"sha256": "a" * 64, "original_sha256": "b" * 64,
               "perceptual_hash": "1" * 16, "match_model": "fixture", "image_embedding": []}
        self.core.register_image(article, 4, row)
        before = other.snapshot()["budget"]
        with self.assertRaisesRegex(CoreBlocked, "image_slot_already_passed"):
            other.reserve_call("late", article, "images", "image_correction", "2", slot=4)
        self.assertEqual(other.snapshot()["budget"], before)
        self.assertIsNone(other.db.execute("SELECT id FROM spend WHERE id='late'").fetchone())
        other.reserve_call("review", article, "images", "required_check", "1")
        other.settle("review", "0.5")
        other.reserve_call("other", article, "images", "missing_image", "2", slot=5)
        other.settle("other", "1.25")

    def test_parallel_allowance_never_includes_the_same_pending_image_slot(self):
        article = self.started()
        self.core.reserve_call("first", article, "images", "missing_image", "1", slot=0)
        self.core.reserve_call("second", article, "images", "missing_image", "1", slot=1,
                               parallel_requests=("first",))
        before = self.core.snapshot()["budget"]
        for slot in (0, 1):
            with self.assertRaisesRegex(CoreBlocked, "unsettled_request"):
                self.core.reserve_call(f"early-{slot}", article, "images", "image_correction", "1", slot=slot,
                                       parallel_requests=("first", "second"))
        self.assertEqual(self.core.snapshot()["budget"], before)
        self.core.reserve_call("third", article, "images", "missing_image", "1", slot=2,
                               parallel_requests=("first", "second"))
        for key in ("first", "second", "third"):
            self.core.settle(key, "0.5")
        self.core.reserve_call("retry", article, "images", "image_correction", "1", slot=0)
        self.core.settle("retry", "0.5")
        self.assertEqual(self.core.snapshot()["budget"]["meteredRub"], "2.0")

    def test_owner_approved_seedream_round_preserves_retry_limits_for_other_calls(self):
        article = self.started()
        raw = self.core.db.execute("SELECT intent FROM jobs WHERE id='test'").fetchone()[0]
        with self.core.db:
            self.core.db.execute("UPDATE jobs SET intent=? WHERE id='test'",
                                 (json.dumps({**json.loads(raw), "lengthPolicy": "v1"}),))
        for i in range(3):
            operation = f"old-{i}"
            self.core.reserve_call(operation, article, "images", "image_correction" if i else "missing_image",
                                   "2", slot=4)
            self.core.settle(operation, "2")
        operation = f"{article}/image-04-{SEEDREAM_EDITOR_ROUND}-attempt-1"
        with self.assertRaisesRegex(CoreBlocked, "seedream_editor_attempt_not_approved"):
            self.core.reserve_call(operation, article, "images", "image_correction", "2", slot=4)
        with patch("src.editorial_zen_core.SEEDREAM_EDITOR_SLOTS", {article: {4}}):
            self.core.reserve_call(operation, article, "images", "image_correction", "2", slot=4)
            self.core.settle(operation, "2")
            with self.assertRaisesRegex(CoreBlocked, "request_already_seen"):
                self.core.reserve_call(operation, article, "images", "image_correction", "2", slot=4)
            with self.assertRaisesRegex(CoreBlocked, "image_retry_limit"):
                self.core.reserve_call("another", article, "images", "image_correction", "2", slot=4)
        self.assertEqual(self.core.snapshot()["budget"]["meteredRub"], "8")

    def test_rolling_cap_counts_reserve_and_releases_expired_days(self):
        article = self.started()
        # Small synthetic cap exercises the same production rule without real spending.
        from decimal import Decimal
        self.core.rolling_cap = Decimal("351")
        self.core.reserve_call("first", article, "images", "missing_image", "350", slot=4)
        self.core.settle("first", "350")
        self.now += timedelta(days=1)
        with self.assertRaisesRegex(CoreBlocked, "rolling_budget_exhausted"):
            self.core.reserve_call("too_large", article, "images", "missing_image", "2", slot=5)
        self.core.reserve_call("next", article, "images", "missing_image", "1", slot=5)
        self.core.settle("next", "0.5")
        self.assertEqual(self.core.snapshot()["budget"]["rollingRemainingRub"], "0.5")
        self.now += timedelta(days=29)
        self.assertEqual(self.core.snapshot()["budget"]["rollingRemainingRub"], "350.5")

    def test_caps_and_safe_intake(self):
        article = self.started()
        self.core.reserve_call("big", article, "images", "missing_image", "350", slot=4)
        self.core.settle("big", "350")
        with self.assertRaisesRegex(CoreBlocked, "daily_budget_exhausted"):
            self.core.reserve_call("overflow", article, "images", "missing_image", "0.01", slot=6)
        self.core.submit(self.intent)
        with self.assertRaisesRegex(CoreBlocked, "job_id_conflict"):
            self.core.submit({**self.intent, "releaseAt": "2026-11-25T14:00:00+03:00"})
        snapshot = self.core.snapshot()
        self.assertNotIn("instructions", snapshot["jobs"][0])
        self.assertFalse(snapshot["publicationAuthorized"])
        self.assertFalse(snapshot["rssEnabled"])


if __name__ == "__main__":
    unittest.main()
