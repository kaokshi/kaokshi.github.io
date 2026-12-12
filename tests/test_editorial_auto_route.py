"""Hard-gate and 20-point release routing regression tests; no live publication."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import editorial_auto_route as route


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        images = []
        sources = []
        for i in range(7):
            p = f"content/assets/test{i}.jpg"
            file = self.root / p
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"test image bytes " + str(i).encode())
            images.append(p)
            sources.append({"file": p, "license": "CC0-1.0",
                            "license_verified": True, "source_page": "https://example.org/license/" + str(i)})
        self.article = {
            "slug": "legends-test", "channel": "legends", "status": "draft",
            "title": "Тестовая оригинальная история",
            "body_html": "<p>" + "Ветер " * 900 + "</p>",
            "image_files": images,
            "image_sources": sources,
            "rights_basis": "СС0 со ссылками на авторов и лицензии",
            "auto_release_candidate": True,
            "release_hold": False,
        }
        self.patch = patch.object(route, "ROOT", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.evidence = self.make_evidence(self.article, 5)

    def make_evidence(self, article, rubert):
        dg = route.digest_article(article)
        stamp = {"status": "completed", "article_sha256": dg,
                 "report_ref": "https://github.com/kaokshi/kaokshi.github.io/actions/runs/123"}
        return {
            "ai": {**stamp, "checks": {p: {"status": "completed",
                     "score_percent": rubert if p == "transformer" else 81}
                     for p in route.REQUIRED_AI}},
            "quality": {**stamp, "checks": {p: {"status": "completed"}
                         for p in route.REQUIRED_QUALITY}},
            "factual": {**stamp, "original_fiction_confirmed": True,
                         "fiction_not_presented_as_fact": True},
            "style_warning_count": 0,
            "image_warning_count": 0,
            "source_warning_count": 0,
        }

    def test_passes_all_evidence_as_candidate_without_authorizing(self):
        result = route.decide(self.article, self.evidence)
        self.assertEqual(result["disposition"], "send_for_owner_review")
        self.assertIn("ai_auto_release_threshold_not_validated", result["blockers"])
        self.assertLess(result["risk_score"], 20)
        self.assertFalse(result["publication_authorized"])

    def test_identical_image_bytes_under_different_names(self):
        first, second = (self.root / name for name in self.article["image_files"][:2])
        second.write_bytes(first.read_bytes())
        result = route.decide(self.article, self.make_evidence(self.article, 5))
        self.assertIn("images_count_or_duplicate", result["blockers"])

    def test_image_limit_and_malformed_references(self):
        for extra in (["content/assets/8.jpg", "content/assets/9.jpg"], [{}]):
            with self.subTest(extra=extra):
                article = dict(self.article, image_files=self.article["image_files"] + extra)
                for name in extra:
                    if isinstance(name, str):
                        (self.root / name).write_bytes(name.encode())
                result = route.decide(article, self.evidence)
                self.assertIn("images_count_or_duplicate", result["blockers"])

    def test_broken_classifier_cannot_contribute_to_average(self):
        for check in (None, {"status": "error", "score_percent": 99}):
            self.evidence["ai"]["checks"]["modernbert"] = check
            result = route.decide(self.article, self.evidence)
            self.assertIn("ai_check_incomplete", result["blockers"])
            self.assertIsNone(result["model_a_index_0_100"])

    def test_duplicate_claims_and_malformed_verifications(self):
        claim = {"id": "c1", "source_urls": ["https://example.org/1"]}
        self.assertTrue(route.claims_covered([claim], ["c1"]))
        self.assertFalse(route.claims_covered([claim, claim], ["c1"]))
        self.assertFalse(route.claims_covered([claim, claim], ["c1", "c1"]))
        self.assertFalse(route.claims_covered([claim], [{}]))
        for url in (" ", "https://", "https://[", "https://example.org:invalid", "no-url"):
            self.assertFalse(route.claims_covered([dict(claim, source_urls=[url])], ["c1"]))

    def test_above_score_routes_to_human(self):
        self.evidence["style_warning_count"] = 7
        result = route.decide(self.article, self.evidence)
        self.assertIn("aggregate_risk_above_threshold", result["blockers"])
        self.assertEqual(result["disposition"], "send_for_owner_review")

    def test_model_a_above_80_requires_editorial_review(self):
        self.evidence["ai"]["checks"]["transformer"]["score_percent"] = 99
        result = route.decide(self.article, self.evidence)
        self.assertIn("model_a_editorial_review_above_80", result["blockers"])
        self.assertFalse(result["ai_rewrite_required_by_detector"])
        self.assertIn("ai_auto_release_threshold_not_validated", result["blockers"])

    def test_length_bounds_all_genres(self):
        for channel in ("legends", "science", "cinema"):
            for length, expected in ((2999, "short_text"), (3000, None),
                                     (6000, None), (6001, "length_exception_reason_missing"),
                                     (7000, "length_exception_reason_missing"), (7001, "long_text")):
                with self.subTest(channel=channel, length=length):
                    self.article["channel"] = channel
                    self.article["body_html"] = "<p>" + "а" * length + "</p>"
                    evidence = self.make_evidence(self.article, 5)
                    blockers = route.decide(self.article, evidence)["blockers"]
                    if expected:
                        self.assertIn(expected, blockers)
                    else:
                        self.assertNotIn("short_text", blockers)
                        self.assertNotIn("long_text", blockers)

    def test_justified_exception_to_7000_characters(self):
        for channel in ("legends", "science", "cinema"):
            self.article["channel"] = channel
            self.article["body_html"] = "<p>" + "а" * 7000 + "</p>"
            self.article["length_exception_reason"] = "Значимая сюжетная развязка требует дополнительных деталей."
            blockers = route.decide(self.article, self.make_evidence(self.article, 5))["blockers"]
            self.assertNotIn("length_exception_reason_missing", blockers)
            self.assertNotIn("long_text", blockers)

    def test_missing_evidence_never_passes(self):
        result = route.decide(self.article, {})
        self.assertEqual(result["disposition"], "send_for_owner_review")
        self.assertIn("factual_report_missing_or_stale", result["blockers"])

    def test_modified_text_invalidates_all_reports(self):
        self.article["body_html"] += "<p>Новое сообщение.</p>"
        result = route.decide(self.article, self.evidence)
        self.assertIn("ai_report_missing_or_stale", result["blockers"])

    def test_unverified_rights_are_hard_blocked(self):
        self.article["image_sources"][0]["license_verified"] = False
        self.evidence = self.make_evidence(self.article, 0)
        result = route.decide(self.article, self.evidence)
        self.assertIn("image_license_unverified", result["blockers"])

    def test_cinema_is_paused_even_with_perfect_evidence(self):
        self.article["channel"] = "cinema"
        self.evidence = self.make_evidence(self.article, 0)
        result = route.decide(self.article, self.evidence)
        self.assertIn("channel_paused_or_unknown", result["blockers"])

    def test_science_claim_coverage_required(self):
        self.article["channel"] = "science"
        self.article["claims"] = [{"id": "c1", "source_urls": ["https://doi.org/10.1000/test"]}]
        self.evidence = self.make_evidence(self.article, 0)
        self.evidence["factual"] = {
            "status": "completed",
            "article_sha256": route.digest_article(self.article),
            "report_ref": "https://example.org/report",
            "claim_sources_checked": True,
            "no_unresolved_factual_contradictions": True,
            "verified_claim_ids": ["c1"],
        }
        self.assertIn("ai_auto_release_threshold_not_validated",
                      route.decide(self.article, self.evidence)["blockers"])
        self.evidence["factual"]["verified_claim_ids"] = []
        self.assertIn("science_claim_coverage_missing",
                      route.decide(self.article, self.evidence)["blockers"])

    def test_comparison_models_do_not_get_unscientific_threshold(self):
        self.evidence["ai"]["checks"]["modernbert"]["score_percent"] = 99
        self.evidence["ai"]["checks"]["lightgbm"]["score_percent"] = 99
        self.assertEqual(route.decide(self.article, self.evidence)["disposition"],
                         "send_for_owner_review")
        self.evidence["ai"]["checks"]["lightgbm"]["status"] = "error"
        self.assertIn("ai_check_incomplete", route.decide(self.article, self.evidence)["blockers"])


if __name__ == "__main__":
    unittest.main()
