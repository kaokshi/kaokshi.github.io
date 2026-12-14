"""No-network, no-model tests for all three channel-specific quality inspections."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import unittest
from threading import local
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import editorial_quality as q


class QualityTests(unittest.TestCase):
    def test_repeated_words_and_syntax(self):
        report = q.text_style("Дом стоял за лесом. " + "Дорога " * 10)
        self.assertIn("дорога", [x["word"] for x in report["repeated_words"]])

    def test_one_dictionary_per_worker_but_no_words_or_counts_shared_between_texts(self):
        forms = {"поезда": "поезд", "поездами": "поезд", "дороги": "дорога"}
        analyzer = Mock()
        analyzer.parse.side_effect = lambda text: [SimpleNamespace(normal_form=forms[text])]
        factory = Mock(return_value=analyzer)
        with (patch.dict(sys.modules, pymorphy3=SimpleNamespace(MorphAnalyzer=factory)),
              patch.object(q, "_MORPH", local()), patch.object(q, "getpid", return_value=123) as pid):
            first = q.morphology_repetitions(["поезда", "дороги", "после", "foreign", "дом"] * 8 + ["поездами"])
            self.assertEqual(first["repeated_lemmas"], [{"lemma": "поезд", "count": 9}, {"lemma": "дорога", "count": 8}])
            self.assertEqual(analyzer.parse.call_count, 3)
            self.assertEqual(q.morphology_repetitions(["поезда"] * 7)["repeated_lemmas"], [])
            self.assertEqual(analyzer.parse.call_count, 4)
            factory.assert_called_once()
            with ThreadPoolExecutor(max_workers=1) as pool:
                report = pool.submit(q.morphology_repetitions, ["дороги"]).result()
                self.assertEqual(report["repeated_lemmas"], [])
            self.assertEqual(factory.call_count, 2)
            pid.return_value = 456
            q.morphology_repetitions(["дороги"])
            self.assertEqual(factory.call_count, 3)

    def test_failed_or_missing_dictionary_is_neither_successful_nor_permanently_cached(self):
        factory = Mock(side_effect=[OSError("temporary"), Mock()])
        with (patch.dict(sys.modules, pymorphy3=SimpleNamespace(MorphAnalyzer=factory)),
              patch.object(q, "_MORPH", local())):
            self.assertEqual(q.morphology_repetitions([]),
                             {"status": "unavailable", "reason": "temporary", "repeated_lemmas": []})
            self.assertEqual(q.morphology_repetitions([])["status"], "completed")
            self.assertEqual(factory.call_count, 2)
            with patch.dict(sys.modules, pymorphy3=None):
                self.assertEqual(q.morphology_repetitions([])["status"], "unavailable")

    def test_subscription_and_images_are_not_scientific_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.json"
            path.write_text(json.dumps({"channel": "science",
                "body_html": '<p><a href="https://dzen.ru/sciencebox">Test</a></p>',
                "image_sources": [{"source_page": "https://example.org/image"}]}), encoding="utf-8")
            self.assertIn("science_sources_not_recorded", q.inspect_article(path)["warnings"])

    def test_external_media_and_photo_credits_do_not_replace_scientific_sources(self):
        image = "https://example.org/image.jpg"
        credit = "https://example.org/photo-credit"
        study = "https://example.org/source"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.json"
            for body, expected in (
                (f'<img src="{image}">', False),
                (f'<a href="{credit}"><img src="{image}"></a>', False),
                (f'<p><a href="{credit}">Test</a></p>', False),
                (f'<p><a href="{image}">Test</a></p>', False),
                (f'<figure><figcaption><a href="{study}">Test</a></figcaption></figure>', False),
                ('<a href="https://m.dzen.ru/sciencebox">Test</a>', False),
                (f'<p><a href="{study}"><strong>Test</strong></a></p>', True),
                (f'<p>{study}.</p>', True)):
                with self.subTest(body=body):
                    record = {"channel": "science", "body_html": body,
                              "image_sources": [{"source_page": credit}]}
                    path.write_text(json.dumps(record), encoding="utf-8")
                    report = q.inspect_article(path)
                    self.assertEqual("science_sources_not_recorded" not in report["warnings"], expected)
                    self.assertIn(credit, report["urls"])  # Link inventory stays independent.

    def test_invalid_source_fields_neither_crash_a_batch_nor_verify_evidence(self):
        study = "https://example.org/source"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.json"
            for invalid in ("https://[bad", "https://example.org:bad", "https://a@b.org/test",
                            "https://", "https://bad title", 42, [], None):
                with self.subTest(invalid=invalid):
                    record = {"channel": "science", "body_html": "", "sources": [{"url": invalid}]}
                    path.write_text(json.dumps(record), encoding="utf-8")
                    report = q.inspect_article(path)
                    self.assertIn("science_sources_not_recorded", report["warnings"])
                    self.assertEqual(report["urls"], [])
            record.update(sources=42, image_sources=42)
            path.write_text(json.dumps(record), encoding="utf-8")
            self.assertIn("science_sources_not_recorded", q.inspect_article(path)["warnings"])
            record["sources"] = [{"url": study}, {"source_page": study}, study, {"url": 42}]
            path.write_text(json.dumps(record), encoding="utf-8")
            report = q.inspect_article(path)
            self.assertNotIn("science_sources_not_recorded", report["warnings"])
            self.assertEqual(report["urls"], [study])

    def test_science_needs_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "science.json"
            path.write_text(json.dumps({"slug": "science-xx", "channel": "science",
                                        "body_html": "<p>Наука.</p>", "image_files": []}), encoding="utf-8")
            with patch.object(q, "ROOT", Path(tmp)):
                report = q.inspect_article(path)
            self.assertIn("science_sources_not_recorded", report["warnings"])

    def test_cinema_source_traceability_is_mandatory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cinema.json"
            path.write_text(json.dumps({"slug": "cinema-xx", "channel": "cinema",
                                        "body_html": "<p>Фильм.</p>", "image_files": ["frame.jpg"],
                                        "image_sources": [], "rights_reviewed": False}), encoding="utf-8")
            with patch.object(q, "ROOT", Path(tmp)):
                report = q.inspect_article(path)
            self.assertIn("film_still_source_traceability_incomplete", report["warnings"])
            self.assertIn("film_still_rights_unverified", report["warnings"])

    def test_fiction_reality_claim_needs_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legends.json"
            path.write_text(json.dumps({"slug": "story-xx", "channel": "legends",
                                        "body_html": "<p>Основано на реальных событиях.</p>"}), encoding="utf-8")
            report = q.inspect_article(path)
            self.assertIn("fiction_claim_of_reality_review", report["warnings"])

    def test_repeated_references_are_not_cover_metadata_or_copies_with_a_new_name(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(q, "ROOT", Path(tmp)):
            first, second = Path(tmp) / "one.json", Path(tmp) / "two.json"
            name, copy = "cover.jpg", "copy.jpg"
            for file in (name, copy):
                (Path(tmp) / file).write_bytes(b"fixture")
            record = {"channel": "cinema", "slug": "one-slug", "image_files": [name],
                      "cover_url": name, "image_sources": [{"file": name}],
                      "body_html": '<img src="cover.jpg">'}
            first.write_text(json.dumps(record))
            self.assertEqual(q.image_hash_audit([first, first])["duplicates"], [])
            first.write_text(json.dumps({**record, "image_files": [name, name]}))
            second.write_text(json.dumps({**record, "channel": "science", "image_files": [name, copy]}))
            report = q.image_hash_audit([first, second])
            repeated = [r for r in report["duplicates"] if r["method"] == "same_reference"]
            self.assertEqual([(r["scope"], r["slots"], r["channels"]) for r in repeated], [
                ("within_article", [0, 1], ["cinema", "cinema"]),
                ("across_articles", [1, 0], ["cinema", "science"])])
            self.assertEqual([r["images"] for r in report["sha256_duplicates"]], [[name, copy]])
            self.assertIn("repeated_image_file", q.inspect_article(first)["warnings"])

    def test_repeated_missing_reference_does_not_claim_a_verified_hash(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(q, "ROOT", Path(tmp)), patch.dict(sys.modules, PIL=None):
            article = Path(tmp) / "one.json"
            article.write_text(json.dumps({"image_files": ["missing.jpg", "missing.jpg"]}))
            report = q.image_hash_audit([article])
            self.assertEqual(report["sha256_duplicates"], [])
            self.assertEqual([r["method"] for r in report["duplicates"]], ["same_reference"])
            self.assertTrue(report["near_duplicate_status"].startswith("unavailable"))

    def test_internal_duplicate_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("a", "b"):
                path = Path(tmp) / (name + ".json")
                path.write_text(json.dumps({"slug": name, "title": "Одинаковое название", "body_html": "<p>Слова и буквы.</p>"}, ensure_ascii=False), encoding="utf-8")
                paths.append(path)
            self.assertTrue(q.similarity_report(paths))

    def test_real_publication_flag_never_modified(self):
        self.assertFalse(q.inspect_article(ROOT / "content/articles/cinema-01-truman-show-real-photos.json")["publication_authorized"])


if __name__ == "__main__":
    unittest.main()
