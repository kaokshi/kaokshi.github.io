"""Synthetic fixtures only: publishing a private article to the public site."""
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import editorial_publish as publish


def jpeg(width, height):
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (width, height)).save(buffer, format="JPEG")
    return buffer.getvalue()


class Store:
    """A private store with fixed artifacts."""

    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.reads = []

    def read(self, name):
        self.reads.append(name)
        return self.artifacts.get(name), None

    def list(self, name):
        prefix = name
        return sorted(key for key in self.artifacts if key.startswith(prefix)
                      and key[len(prefix):] and "/" not in key[len(prefix):])


ARTICLE = "agent:11111111-2222-3333-4444-555555555555/legends/1"
PREFIX = "articles/" + publish.digest(ARTICLE) + "/"


def artifacts(images=7, width=1440, chars=4200, reason=None, detectors=True):
    body = ("<h1>Заголовок статьи</h1><h2>Оглавление</h2>"
            "<p>Место и порядок</p><h2>Место и порядок</h2>"
            "<p>" + "а" * chars + "</p>")
    paths = []
    headings = ["Место и порядок", "Первая подмена", "Правила, выведенные опытным путём",
                "Цена любопытства", "Объяснение изнутри мира", "Утренний рейс",
                "Последняя смена"]
    for index in range(images):
        body += ("<h2>%s</h2>" % headings[index % len(headings)])
        body += '<figure><img src="/assets/legends/ns/image-%02d.jpg" alt=""></figure>' % index
        body += "<p>Текст раздела %d.</p>" % index
        paths.append(f"/assets/legends/ns/image-{index:02d}.jpg")
    text_hash = "c" * 64
    store = {
        PREFIX + "delivery/manifest.json": json.dumps({
            "article": ARTICLE, "sha256": "a" * 64, "images": images,
            "chars_without_spaces": chars, "text_sha256": text_hash,
            "publication_authorized": False,
        }).encode(),
        PREFIX + "delivery/rss-article.json": json.dumps({
            "article": ARTICLE, "body_html": body, "image_paths": paths,
            "image_files": [f"content/assets/legends/ns/image-{i:02d}.jpg"
                            for i in range(images)],
            "length_exception_reason": reason,
        }).encode(),
        PREFIX + "reports/text-qa.json": json.dumps({
            "text_sha256": text_hash, "issues": [],
            "length_exception_reason": reason, "chars_without_spaces": chars,
        }).encode(),
    }
    if detectors:
        store[PREFIX + "quality/detectors.json"] = json.dumps({
            "text_sha256": "d" * 64,
            "detectors": {name: {"status": "completed"}
                          for name in ("modernbert", "lightgbm", "transformer",
                                       "ai_accent_detector")},
        }).encode()
    for index in range(images):
        raw = jpeg(width, 810)
        store[PREFIX + f"legends/images/image-{index:02d}.jpg"] = raw
        store[PREFIX + f"legends/images/image-{index:02d}.json"] = json.dumps({
            "file": f"image-{index:02d}.jpg", "sha256": publish.digest(raw),
            "size": [width, 810], "kind": "illustration", "source": "fixture",
            "ai_generated": True, "rights_status": "rights_review_pending",
        }).encode()
        store[PREFIX + f"accepted/{index}.json"] = json.dumps({
            "file": f"image-{index:02d}.jpg", "sha256": "b" * 64,
            "kind": "illustration", "source": "RouterAI",
        }).encode()
    return store


class PublishTest(unittest.TestCase):
    def test_the_article_needs_an_owner_decision(self):
        store = Store(artifacts())
        with self.assertRaises(publish.PublishBlocked) as caught:
            publish.public_article(store, ARTICLE, owner_approved=False)
        self.assertEqual(str(caught.exception), "owner_approval_missing")

    def test_a_verified_article_becomes_a_public_record(self):
        store = Store(artifacts())
        record = publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(record["channel"], "legends")
        self.assertEqual(record["status"], "approved")
        self.assertTrue(record["publication_authorized"])
        self.assertIs(record["release_hold"], False)
        self.assertEqual(len(record["image_files"]), 7)
        self.assertEqual(record["characters_without_spaces"], 4200)
        # The slug carries the digest of the article, so two articles of the
        # same channel never overwrite each other's files.
        self.assertTrue(record["slug"].startswith("legends-01-"))
        self.assertIn(publish.digest(ARTICLE)[:12], record["slug"])
        # The provenance of every image is recorded.
        self.assertEqual(len(record["image_sources"]), 7)
        for source in record["image_sources"]:
            self.assertEqual(source["size"][0], 1440)
            self.assertEqual(len(source["sha256"]), 64)

    def test_pending_rights_are_not_upgraded(self):
        record = publish.public_article(Store(artifacts()), ARTICLE, owner_approved=True)
        self.assertEqual(record["image_rights_audit"]["rights_status_counts"],
                         {"rights_review_pending": 7})
        self.assertIsNone(record["image_sources"][0]["license"])
        self.assertEqual(record["image_sources"][0]["source"], "fixture")
        self.assertEqual(record["image_rights_audit"]["legal_clearance"],
                         "not_established_by_metadata")

    def test_mismatched_metadata_is_refused(self):
        data = artifacts()
        key = PREFIX + "legends/images/image-00.json"
        row = json.loads(data[key])
        row["sha256"] = "0" * 64
        data[key] = json.dumps(row).encode()
        with self.assertRaisesRegex(publish.PublishBlocked, "image_provenance_mismatch"):
            publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_missing_metadata_is_refused(self):
        data = artifacts()
        del data[PREFIX + "legends/images/image-00.json"]
        with self.assertRaisesRegex(publish.PublishBlocked, "image_provenance_missing"):
            publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_an_image_narrower_than_dzen_allows_is_refused(self):
        store = Store(artifacts(width=699))
        with self.assertRaises(publish.PublishBlocked) as caught:
            publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(str(caught.exception), "image_too_narrow")

    def test_a_missing_package_is_refused(self):
        store = Store({})
        with self.assertRaises(publish.PublishBlocked) as caught:
            publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(str(caught.exception), "private_package_missing")

    def test_a_package_of_another_article_is_refused(self):
        data = artifacts()
        data[PREFIX + "delivery/manifest.json"] = json.dumps({
            "article": "agent:99999999-2222-3333-4444-555555555555/legends/1",
            "images": 7, "chars_without_spaces": 4200,
            "publication_authorized": False,
        }).encode()
        store = Store(data)
        with self.assertRaises(publish.PublishBlocked) as caught:
            publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(str(caught.exception), "package_identity_mismatch")

    def test_a_long_article_needs_the_reason_of_its_order(self):
        store = Store(artifacts(chars=6300))
        with self.assertRaises(publish.PublishBlocked) as caught:
            publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(str(caught.exception), "length_exception_reason_missing")
        store = Store(artifacts(chars=6300, reason="Шесть разделов требуют развёрнутого раскрытия."))
        record = publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(record["characters_without_spaces"], 6300)

    def test_the_global_publication_flag_stays_closed(self):
        import unittest.mock as mock
        store = Store(artifacts())
        with mock.patch.object(publish, "SITE_CONFIG", Path("/nonexistent/site.json")):
            with self.assertRaises(Exception):
                publish.publish(store, ARTICLE, owner_approved=True)

    def test_the_slug_of_an_article_is_stable_and_unique(self):
        first = publish.slug_of(ARTICLE)
        self.assertEqual(first, publish.slug_of(ARTICLE))
        other = publish.slug_of("agent:11111111-2222-3333-4444-666666666666/legends/1")
        self.assertNotEqual(first, other)
        with self.assertRaises(publish.PublishBlocked):
            publish.slug_of("not-an-article")

    def test_the_article_carries_the_evidence_of_its_review(self):
        store = Store(artifacts())
        record = publish.public_article(store, ARTICLE, owner_approved=True)
        # The record names the checks that ran, with the place of their
        # reports, so the site can show which review the text passed.
        providers = {check["provider"] for check in record["ai_checks"]}
        self.assertEqual(providers, {"modernbert", "lightgbm", "transformer",
                                     "ai_accent_detector"})
        for check in record["ai_checks"]:
            self.assertEqual(check["status"], "completed")
            self.assertTrue(check["report_ref"].startswith("private-store:"))
        self.assertEqual(record["publish_source"]["article"], ARTICLE)

    def test_an_article_without_detector_evidence_is_refused(self):
        store = Store(artifacts(detectors=False))
        with self.assertRaises(publish.PublishBlocked) as caught:
            publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(str(caught.exception), "ai_evidence_missing")

    def test_the_publication_time_is_the_moment_of_the_release(self):
        store = Store(artifacts())
        record = publish.public_article(store, ARTICLE, owner_approved=True,
                                        publish_at="2026-12-07T12:00:00+00:00")
        self.assertEqual(record["publish_at"], "2026-12-07T12:00:00+00:00")

    def test_a_workflow_label_in_a_heading_never_reaches_a_feed(self):
        # A heading such as «Финал-крючок» names a step of the production, not
        # the content of the section. It must not reach a feed, whatever the
        # review of the article said.
        for label in ("Финал-крючок", "ФИНАЛ — КРЮЧОК", "CTA", "Призыв к подписке",
                      "Блок 2", "Служебный заголовок"):
            data = artifacts()
            body = json.loads(data[PREFIX + "delivery/rss-article.json"].decode())
            body["body_html"] = body["body_html"].replace(
                "<h2>Место и порядок</h2>", "<h2>%s</h2>" % label, 1)
            self.assertIn("<h2>%s</h2>" % label, body["body_html"])
            data[PREFIX + "delivery/rss-article.json"] = json.dumps(body).encode()
            store = Store(data)
            with self.subTest(label=label):
                with self.assertRaises(publish.PublishBlocked) as caught:
                    publish.public_article(store, ARTICLE, owner_approved=True)
                self.assertEqual(str(caught.exception), "working_heading_present")

    def test_an_ordinary_heading_is_not_taken_for_a_label(self):
        for heading in ("Финал рейса", "Крючок на счастье", "Развязка", "Подписка"):
            self.assertEqual(publish.working_headings("<h2>%s</h2>" % heading), [])


if __name__ == "__main__":
    unittest.main()
