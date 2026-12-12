"""Synthetic fixtures only. No providers, account writes or real deliveries."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from src.editorial_ledger_audit import compare, copy_verified
from src.editorial_length import active_policy, check_length, length_policy
from src.editorial_memory import digest
from src.editorial_zen_core import Core, CoreBlocked
from src.editorial_review import improves
from src.editorial_no_repeat import topic_duplicate_reason
from src.editorial_visual_matching import Scene, verified_order


class LedgerTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.core = Core(":memory:")
        self.addCleanup(self.core.db.close)
        self.core.submit({"id": "test", "plan": {"items": [{"channel": "science", "count": 9}],
                                                  "day": None, "instructions": ""}})
        self.article = "test/science/1"
        self.key = self.article + "/plan"
        self.core.reserve_call(self.key, self.article, "plan", "new_article", "2.5")

    def test_snapshot_restore_preserves_pending_and_rejects_overwrite(self):
        raw = self.core.db.serialize()
        src, backup, restored = [self.root / name for name in ("source", "backup", "restored")]
        src.write_bytes(raw)
        copy_verified(src, backup, digest(raw))
        with self.assertRaises(FileExistsError):
            copy_verified(src, backup, digest(raw))
        with self.assertRaises(CoreBlocked):
            copy_verified(backup, restored, "a" * 64)
        copy_verified(backup, restored, digest(raw))
        other = Core(":memory:", checkpoint=restored.read_bytes())
        self.addCleanup(other.db.close)
        self.assertEqual(other.snapshot(), self.core.snapshot())
        with self.assertRaisesRegex(CoreBlocked, "already_seen"):
            other.reserve_call(self.key, self.article, "plan", "new_article", "2.5")

    def test_statement_only_matches_final_unique_provider_receipt(self):
        raw = self.core.db.serialize()
        item = {"generationId": "synthetic", "provider": "RouterAI", "model": "fixture",
                "actualRub": "1.25", "billingFinal": True, "currency": "RUB"}
        def check(**changes):
            return compare(self.core, self.root, [{**item, **changes}])["pending"][0]["match"]
        self.assertEqual(check(), "missing_receipt")
        folder = self.root / "articles" / digest(self.article) / "requests"
        folder.mkdir(parents=True)
        (folder / "plan.generation.json").write_text(json.dumps({
            "schema": "zen-core/provider-generation-v1", "operation": self.key,
            "generationId": "synthetic", "model": "fixture"}))
        self.assertEqual(check(), "matched_for_review")
        self.assertEqual(check(currency="USD"), "unverified_statement_entry")
        self.assertEqual(check(model="other"), "unverified_statement_entry")
        self.assertEqual(check(billingFinal=False), "unverified_statement_entry")
        self.assertEqual(check(actualRub="2.51"), "over_reservation")
        with self.assertRaises(CoreBlocked):
            compare(self.core, self.root, [item, item])
        self.assertEqual(raw, self.core.db.serialize())

    def test_nine_articles_preserve_cost_and_reservations(self):
        self.core.settle(self.key, "1.23")
        self.core.reserve_call("test/science/2/plan", "test/science/2", "plan", "new_article", "2")
        costs = compare(self.core, self.root, [])["articleCosts"]
        self.assertEqual(costs[self.article], {"confirmedRub": "1.23", "reservedPendingRub": "0"})
        self.assertEqual(costs["test/science/2"], {"confirmedRub": "0", "reservedPendingRub": "2"})
        articles = self.core.snapshot()["jobs"][0]["articles"]
        self.assertEqual(len(articles), 9)
        self.assertEqual([a["meteredRub"] for a in articles], ["1.23"] + ["0"] * 8)


class QualityTest(unittest.TestCase):
    def test_nine_concurrent_policies(self):
        barrier = Barrier(9, timeout=10)
        def run(policy):
            with length_policy(policy):
                barrier.wait()
                result = active_policy(), check_length("x" * 3500)[1]
                barrier.wait()
            return result
        policies = ["v1", "v2", "v3"] * 3
        with ThreadPoolExecutor(max_workers=9) as pool:
            self.assertEqual(list(pool.map(run, policies)),
                             [(v, "short_text" if v == "v2" else None) for v in policies])

    def test_unavailable_facts_do_not_resolve_findings(self):
        base = {k: {"status": "completed"} for k in ("editorial", "grammar", "model_a")}
        base.update(text_sha256="a"*64, facts={"status": "findings"}, issues=["unsupported_claim"])
        after = dict(base, text_sha256="b"*64, facts={"status": "unavailable"}, issues=[])
        self.assertFalse(improves(base, after))
        self.assertTrue(improves(base, dict(after, facts={"status": "completed"})))

    def test_length_progress_uses_standard_limit_without_justification(self):
        base = {k: {"status": "completed"} for k in ("editorial", "grammar", "model_a", "facts")}
        base.update(text_sha256="a"*64, chars_without_spaces=6700, issues=["article_length"])
        self.assertTrue(improves(base, dict(base, text_sha256="b"*64, chars_without_spaces=6300)))

    def test_reordered_synthetic_tokens(self):
        self.assertEqual(topic_duplicate_reason("science", "dddd cccc bbbb aaaa eeee ffff",
                                                ["aaaa bbbb cccc dddd"]), "near_previous_topic")

    def test_missing_caption_and_invalid_visual_scores(self):
        scene = Scene("fixture", {"tag": ["метка"]}, ("ошибка",))
        rows = [{"id": k, "scores": [1, 0, 0]} for k in ("ok", "missing", "negated", "invalid")]
        rows[-1]["scores"][0] = float("inf")
        accepted, _ = verified_order(scene, rows, {"ok": "метка", "negated": "не метка", "invalid": "метка"})
        self.assertEqual([r["id"] for r in accepted], ["ok"])
