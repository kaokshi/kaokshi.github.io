"""Synthetic fixtures only. No remote service, real order, approval or delivery."""
from copy import deepcopy
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import io
import json
import random
import sqlite3

from PIL import Image

from src import editorial_rss_batch as batch
from src.editorial_memory import digest
from src.editorial_review import canonical
from src.editorial_subscription import CHANNELS
from src.editorial_zen_cloud import blob_sha
from src.editorial_zen_core import MODEL_ROLES, image_evidence, settings_canonical
from src.editorial_zen_executor import Session, json_bytes


def orders():
    models = {k: "fixture/" + k for k in MODEL_ROLES}
    reasoning = dict.fromkeys(MODEL_ROLES, "off")
    settings = {"models": {"revision": 1, "hash": digest(settings_canonical(models, reasoning)),
                           "value": models}, "reasoning": reasoning}
    intents = {}
    for i, n in enumerate((1, 3, 3, 3)):
        job = f"agent:00000000-0000-4000-8000-{i:012}"
        intents[job] = json.dumps({
            "day": None, "releaseAt": None, "instructions": "Synthetic test only", "mode": "autonomous",
            "lengthPolicy": "v3", "editorialSettings": settings,
            "items": [{"channel": ch, "count": n} for ch in batch.TARGET]})
    pins = [{"job": job, "intent_sha256": digest(raw)} for job, raw in intents.items()]
    return intents, pins


class Store:
    branch = "c" * 40

    def __init__(self, data):
        self.data, self.reads = data, []

    def read(self, name):
        self.reads.append(name)
        b = self.data.get(name)
        return (b, blob_sha(b)) if b is not None else (None, None)


def package(files, article, n):
    """Generate DOCX and cached feed using the production serializer in a temp dir."""
    channel = article.split("/")[1]
    prefix = "articles/" + digest(article) + "/"
    doc = {"intro": [f"Synthetic fixture {n}."], "sections": [
        {"heading": f"Синтетический раздел {n}x{i}", "paragraphs": [
            " ".join(f"fixture{n}x{i}x{j}" for j in range(48))]} for i in range(6)],
        "length_exception_reason": None}
    doc["sections"][-1]["paragraphs"].append(f"Подпишитесь на «{CHANNELS[channel]}».")
    chars = len("".join(canonical(doc).split()))
    source = digest("fixture" + canonical(doc))
    checks = {"text_sha256": source, "issues": [], "chars_without_spaces": chars,
              "editorial_attempts": 1, "length_exception_reason": None}
    facts = ({"status": "not_applicable", "issues": [], "evidence": []} if channel == "legends"
             else {"status": "completed", "issues": [], "evidence": [
                 {"source": f"https://example.invalid/source/{n}"}]})
    report = {"article": doc, "text_sha256": digest(canonical(doc)), "source_markdown_sha256": source,
              "issues": [], "grammar": {"status": "completed"}, "model_a": {"status": "completed"},
              "editorial": {"status": "completed", "issues": []}, "facts": facts,
              "contact_sheet": {"reviewed_set_matches": True, "advisory_passed": True},
              "detectors": {**{k: {"status": "completed", "data": {"score_percent": 12}}
                                for k in ("modernbert", "lightgbm", "transformer")},
                            "ai_accent_detector": {"status": "completed", "data": {"ai_accent_score": 0.1}}}}
    session = SimpleNamespace(quality_report=report, article=article, channel=channel,
                              read=lambda path: files.get(prefix + path),
                              save=lambda path, raw: files.__setitem__(prefix + path, raw))
    if channel == "cinema":
        session.save("inputs/cinema-evidence.json", json_bytes({"film": {"qid": "Q1"}}))
    rows = []
    with TemporaryDirectory() as tmp:
        for i in range(7):
            # Deterministic geometric JPEG fixture, deliberately not a real publication asset.
            pixels = random.Random(100 * n + i).randbytes(24 * 16)
            image = Image.frombytes("L", (24, 16), pixels).resize((768, 512), Image.Resampling.NEAREST)
            buf = io.BytesIO()
            image.convert("RGB").save(buf, format="JPEG")
            raw = buf.getvalue()
            filename = f"image-{i:02}.jpg"
            row = dict(file=filename, size=[768, 512], sha256=digest(raw), original_sha256=digest(raw),
                       section=max(i, 1), cover_score=int(i == 0), source="fixture", kind="photo",
                       ai_generated=False, rights_status="license_metadata_verified",
                       license="CC0-1.0", license_url="https://creativecommons.org/publicdomain/zero/1.0/",
                       source_page=f"https://example.invalid/image/{n}/{i}",
                       perceptual_hash=digest(pixels)[:16], match_model="fixture", image_embedding=[])
            if channel == "cinema":
                row["film_id"] = "Q1"
            (Path(tmp) / filename).write_bytes(raw)
            session.save(f"{channel}/images/{filename}", raw)
            session.save(f"{channel}/images/{filename[:-4]}.json", json_bytes(row))
            session.save(f"accepted/{i}.json", json_bytes(row))
            rows.append(row)
        report.update(image_sha256=[r["sha256"] for r in rows],
                      image_metadata_sha256=batch.metadata_sha256(rows))
        Session.evidence(session, f"{channel}/text-qa.json", json_bytes(checks))
        session.save("quality/" + digest(json_bytes(report)) + ".json", json_bytes(report))
        Session.document(session, f"Synthetic test {n}", doc, checks, rows, Path(tmp))
    return rows


class ScopeTests(TestCase):
    def test_all_orders_explicit_and_no_invented_siblings(self):
        intents, pins = orders()
        actual, missing = batch.scope_articles(pins[:1], intents.get)
        self.assertEqual(len(actual), 3)
        self.assertEqual(set(missing.values()), {9})
        articles, missing = batch.scope_articles(pins, intents.get)
        self.assertEqual(len(set(articles)), 30)
        self.assertEqual(sum(missing.values()), 0)
        for bad in ([], pins + pins[:1], [dict(pins[0], intent_sha256="e" * 64)],
                    [dict(pins[0], authorization=True)]):
            with self.subTest(size=len(bad)), self.assertRaises(batch.BatchBlocked):
                batch.scope_articles(bad, intents.get)

    def test_too_many_orders_cannot_substitute_a_channel(self):
        intents, pins = orders()
        name = pins[0]["job"]
        plan = json.loads(intents[name])
        plan["items"][0]["count"] = 2
        intents[name] = json.dumps(plan)
        pins[0]["intent_sha256"] = digest(intents[name])
        with self.assertRaisesRegex(batch.BatchBlocked, "order_overflow"):
            batch.scope_articles(pins, intents.get)

    def test_conflicts_and_omissions_fail_closed(self):
        old = [dict(channel="cinema", path="/cinema/old/")]
        guids = {ch: [] for ch in batch.TARGET}
        with self.assertRaisesRegex(batch.BatchBlocked, "public_inventory_changed"):
            batch._baseline(guids, "https://example.invalid", old)
        original = dict(body_html="<p>synthetic content here</p>", path="old", title="Old")
        with self.assertRaisesRegex(batch.BatchBlocked, "article_overlap"):
            batch._no_reuse(dict(original, title="New", path="new"), [original])
        with patch.object(batch.build, "rss", return_value=(
                '<rss version="2.0"><channel><link>https://example.invalid/cinema/</link></channel></rss>')):
            with self.assertRaisesRegex(batch.BatchBlocked, "feed_inventory_changed"):
                batch.checked_feed("cinema", old, "https://example.invalid", {}, {})

    def test_untrusted_snapshot_never_touches_output(self):
        with TemporaryDirectory() as d:
            dest = Path(d) / "private.zip"
            store = Store({})
            with self.assertRaisesRegex(batch.BatchBlocked, "snapshot_scope_invalid"):
                batch._Snapshot(store, "d" * 40)
            self.assertFalse(store.reads)
            dest.write_bytes(b"older")
            with self.assertRaisesRegex(batch.BatchBlocked, "preview_already_exists"):
                batch.stage_preview(store, {}, dest)
            self.assertEqual(dest.read_bytes(), b"older")


class PreviewTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = {}
        cls.intents, pins = orders()
        cls.articles, _ = batch.scope_articles(pins, cls.intents.get)
        db = sqlite3.connect(":memory:")
        try:
            db.executescript("CREATE TABLE jobs (id, intent); CREATE TABLE stages (article, stage, result);"
                             "CREATE TABLE images(article,slot,evidence);")
            db.executemany("INSERT INTO jobs VALUES (?,?)", cls.intents.items())
            for n, article in enumerate(cls.articles):
                rows = package(cls.files, article, n)
                db.executemany("INSERT INTO images VALUES (?,?,?)",
                               [(article, i, image_evidence(r)) for i, r in enumerate(rows)])
                checks = {"qa": dict.fromkeys(batch.QA, "passed"), "package": {"private_package": "passed"},
                          "images": {f"slot_{i}": "passed" for i in range(7)}}
                for stage in batch.STAGES:
                    result = json.dumps({"status": "passed", "checks": checks.get(stage, {})})
                    db.execute("INSERT INTO stages VALUES (?,?,?)", (article, stage, result))
            db.commit()
            cls.files[batch.STATE] = db.serialize()
        finally:
            db.close()
        cls.scope = {"schema": "private-rss-scope-v1", "private_commit": Store.branch,
                     "ledger_blob": blob_sha(cls.files[batch.STATE]), "orders": pins,
                     "public_guids": {ch: [] for ch in batch.TARGET}}

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "review.zip"
        site = ({"publication_enabled": True}, "https://example.invalid")
        self.enterContext(patch.object(batch.build, "config", return_value=site))
        self.enterContext(patch.object(batch.build, "read_posts", return_value=[]))
        self.store = Store(dict(self.files))
        self.copy = deepcopy(self.scope)

    def test_real_serializers_all_three_feeds_and_210_assets(self):
        meta = batch.stage_preview(self.store, self.copy, self.dest)
        self.assertFalse(meta["publication_authorized"])
        self.assertTrue(meta["release_hold"])
        with ZipFile(self.dest) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(sum(s.endswith(".jpg") for s in z.namelist()), 210)
            for ch in batch.TARGET:
                items = ET.fromstring(z.read(f"feeds/{ch}.xml")).findall("channel/item")
                self.assertEqual(len(items), 10)
                for item in items:
                    self.assertEqual(item.findtext("category"), "native-draft")
                    self.assertEqual(item.findtext(batch.ENCODED).count("<img "), 7)
                    self.assertIn("https://dzen.ru/", item.findtext(batch.ENCODED))

    def test_earlier_order_alone_does_not_discover_other_packages(self):
        self.copy["orders"] = self.copy["orders"][:1]
        with self.assertRaisesRegex(batch.BatchBlocked, "order_scope_incomplete"):
            batch.stage_preview(self.store, self.copy, self.dest)
        self.assertEqual(self.store.reads, [batch.STATE])
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_incomplete_last_stage_stops_before_first_private_body(self):
        db = sqlite3.connect(":memory:")
        try:
            db.deserialize(self.files[batch.STATE])
            db.execute("DELETE FROM stages WHERE article=? AND stage='package'", (self.articles[-1],))
            db.commit()
            self.store.data[batch.STATE] = db.serialize()
        finally:
            db.close()
        self.copy["ledger_blob"] = blob_sha(self.store.data[batch.STATE])
        with self.assertRaisesRegex(batch.BatchBlocked, "stage_incomplete"):
            batch.stage_preview(self.store, self.copy, self.dest)
        self.assertEqual(self.store.reads, [batch.STATE])
        self.assertFalse(self.dest.exists())

    def test_damaged_last_delivery_leaves_neither_partial_zip_nor_images(self):
        last = "articles/" + digest(self.articles[-1]) + "/delivery/article.docx"
        self.store.data[last] = b"synthetic damage"
        with self.assertRaisesRegex(ValueError, "private_package_mismatch"):
            batch.stage_preview(self.store, self.copy, self.dest)
        self.assertIn(last, self.store.reads)
        self.assertEqual(list(self.dest.parent.iterdir()), [])

    def test_exact_ledger_and_current_images_required(self):
        self.copy["ledger_blob"] = "0" * 40
        with self.assertRaisesRegex(batch.BatchBlocked, "ledger_changed"):
            batch.stage_preview(self.store, self.copy, self.dest)
        self.assertFalse(self.dest.exists())
        self.copy = deepcopy(self.scope)
        first = "articles/" + digest(self.articles[0]) + "/accepted/0.json"
        self.store.data[first] = b"{}"
        with self.assertRaises(ValueError):
            batch.stage_preview(self.store, self.copy, self.dest)
        self.assertEqual(list(self.dest.parent.iterdir()), [])
