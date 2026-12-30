"""Synthetic fixtures only: publishing a private article to the public site."""
import io
import json
import sys
import unittest
from functools import lru_cache
from importlib.util import find_spec
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from src.editorial_review import canonical
from src.editorial_subscription import CHANNELS
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_executor import Session, json_bytes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import editorial_publish as publish


def jpeg(width, height, index):
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (index * 27, 128, 27)).save(buffer, format="JPEG")
    return buffer.getvalue()


class Store:
    """A private store with fixed artifacts."""

    def __init__(self, artifacts):
        self.artifacts = artifacts
        self.reads = []

    def read(self, name):
        self.reads.append(name)
        return self.artifacts.get(name), None

    def folders(self, name):
        return sorted({name + key[len(name):].split("/")[0] + "/" for key in self.artifacts
                       if key.startswith(name) and "/" in key[len(name):]})

    def list(self, name):
        prefix = name
        return sorted(key for key in self.artifacts if key.startswith(prefix)
                      and key[len(prefix):] and "/" not in key[len(prefix):])


ARTICLE = "agent:11111111-2222-3333-4444-555555555555/legends/1"
PREFIX = "articles/" + publish.digest(ARTICLE) + "/"


@lru_cache(maxsize=12)
def packaged(images=7, width=1440, chars=4200, reason=None, *, original_graphics=False,
             first_heading="Место и порядок", final_paragraph=None, first_paragraph=None,
             expect_replay_block=False, pin_images=False, pending=False):
    """Use the actual private DOCX/RSS assembly and content-addressed paths."""
    headings = [first_heading, "Первая подмена", "Правила, выведенные опытным путём",
                "Цена любопытства", "Объяснение изнутри мира", "Утренний рейс", "Последняя смена"]
    article = {"intro": [], "sections": [
        {"heading": h, "paragraphs": [f"Тестовый абзац {i}."]}
        for i, h in enumerate(headings[:images - 1])], "length_exception_reason": reason}
    article["sections"][-1]["paragraphs"].append(final_paragraph or "Подпишитесь на «" + CHANNELS["legends"] + "».")
    if first_paragraph is not None:
        article["sections"][0]["paragraphs"][0] = first_paragraph
    article["intro"].append("а" * (chars - len("".join(canonical(article).split()))))
    checks = {"text_sha256": publish.digest("raw markdown" + canonical(article)), "issues": [],
              "chars_without_spaces": chars, "editorial_attempts": 1, "length_exception_reason": reason}
    report = {"article": article, "text_sha256": publish.digest(canonical(article)),
              "source_markdown_sha256": checks["text_sha256"], "issues": [],
              "grammar": {"status": "completed"}, "model_a": {"status": "completed"},
              "editorial": {"status": "completed", "issues": []},
              "facts": {"status": "not_applicable", "issues": [], "evidence": []},
              "contact_sheet": {"reviewed_set_matches": True, "advisory_passed": original_graphics},
              "detectors": {**{k: {"status": "completed", "data": {"score_percent": 12}}
                                for k in ("modernbert", "lightgbm", "transformer")},
                            "ai_accent_detector": {"status": "completed", "data": {"ai_accent_score": 0.1}}}}
    data, rows = {}, []
    session = SimpleNamespace(quality_report=report, channel="legends", article=ARTICLE,
                              read=lambda name: data.get(PREFIX + name),
                              save=lambda name, raw: data.__setitem__(PREFIX + name, raw))
    with tempfile.TemporaryDirectory() as folder:
        for i in range(images):
            name = f"image-{i:02d}.jpg"
            raw = jpeg(width, 810, i)
            row = {"file": name, "sha256": publish.digest(raw), "size": [width, 810],
                   "kind": "illustration", "source": "fixture", "section": max(i, 1),
                   "cover_score": int(i == 0), "ai_generated": True, "rights_status": "rights_review_pending"}
            if original_graphics:
                row.update(ai_generated=False, kind="diagram", rights_status="original_programmatic_graphic")
            elif not pending:
                # The generated pending fixture is retained for explicit negative tests.
                row.update(kind="photo", ai_generated=False, rights_status="license_metadata_verified",
                           source_page="https://example.invalid/fixture", license="CC0-1.0",
                           license_url="https://creativecommons.org/publicdomain/zero/1.0/")
            if pin_images:
                # These are CLIP scores; the ordered review still chose slot zero.
                row.update(cover_score=i + .25, model="fixture", scene="Кадр " + str(i))
            rows.append(row)
            (Path(folder) / name).write_bytes(raw)
            session.save("legends/images/" + name, raw)
            session.save("legends/images/" + name[:-4] + ".json", json_bytes(row))
            session.save(f"accepted/{i}.json", json_bytes(row))
        report["image_sha256"] = [r["sha256"] for r in rows]
        if pin_images:
            report["image_metadata_sha256"] = publish.digest(
                json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        Session.evidence(session, "legends/text-qa.json", json_bytes(checks))
        session.save("quality/" + publish.digest(json_bytes(report)) + ".json", json_bytes(report))
        Session.document(session, "Тест & проверка", article, checks, rows, Path(folder))
        original = dict(data)
        # Replaying QA with new diagnostic metadata must not change paid pins.
        report["diagnostic"] = "changed"
        try:
            Session.document(session, "Тест & проверка", article, checks, rows, Path(folder))
        except CoreBlocked as exc:
            assert expect_replay_block and str(exc) == "docx_quality_version_mismatch"
        else:
            assert not expect_replay_block
        assert original == data
    return data


def artifacts(images=7, width=1440, chars=4200, reason=None, detectors=True):
    data = dict(packaged(images, width, chars, reason))
    if not detectors:
        data = {k: v for k, v in data.items() if not k.startswith(PREFIX + "quality/")}
        unpin(data)
    return data


def unpin(data):
    key = PREFIX + "delivery/manifest.json"
    manifest = json.loads(data[key])
    # A true pre-v2 manifest identifies the raw Markdown, not visible prose.
    manifest.pop("schema")
    manifest["text_sha256"] = manifest.pop("source_markdown_sha256")
    for pin in ("quality_sha256", "text_qa_sha256", "title_sha256"):
        del manifest[pin]
    data[key] = json_bytes(manifest)


class PublishTest(unittest.TestCase):
    def test_distinct_source_and_visible_digests_are_both_required_and_rechecked(self):
        from src.editorial_manifest import delivery_hashes
        from src.editorial_rss_preflight import inspect_private, PreflightBlocked
        data = artifacts()
        key = PREFIX + "delivery/manifest.json"
        manifest = json.loads(data[key])
        source, visible = delivery_hashes(manifest)
        self.assertNotEqual(source, visible)
        qa_pin = manifest["quality_sha256"]
        result = inspect_private(Store(data), ARTICLE, qa_pin)
        self.assertEqual((result["source_markdown_sha256"], result["text_sha256"]), (source, visible))
        self.assertEqual(result["qa_link_status"], "delivery_manifest_pinned")
        for mutation in ({"schema": "unknown"}, {"text_sha256": source}, {"source_markdown_sha256": visible},
                         {"title_sha256": None}, {"quality_sha256": None}, {"text_qa_sha256": None}):
            broken = {**data, key: json_bytes({**manifest, **mutation})}
            with self.subTest(mutation=mutation), self.assertRaises(publish.PublishBlocked):
                publish.public_article(Store(broken), ARTICLE, owner_approved=True)
            with self.assertRaises(PreflightBlocked):
                inspect_private(Store(broken), ARTICLE, qa_pin)

    def _resume_inputs(self, data):
        manifest = json.loads(data[PREFIX + "delivery/manifest.json"])
        report = json.loads(data[PREFIX + "quality/" + manifest["quality_sha256"] + ".json"])
        checks = json.loads(data[PREFIX + "reports/" + manifest["text_qa_sha256"] + "/legends/text-qa.json"])
        rows = [json.loads(data[PREFIX + f"accepted/{i}.json"]) for i in range(manifest["images"])]
        session = SimpleNamespace(quality_report=report, channel="legends", article=ARTICLE,
                                  read=lambda name: data.get(PREFIX + name),
                                  save=lambda name, raw: self.fail("unexpected write: " + name))
        return session, report, checks, rows

    def test_sealed_image_metadata_survives_reformatting_but_not_matching_edits_to_both_copies(self):
        from src.editorial_rss_preflight import inspect_private, PreflightBlocked

        expected = Store(artifacts())
        legacy = publish.public_article(expected, ARTICLE, owner_approved=True)
        data = dict(packaged(pin_images=True))
        accepted = PREFIX + "accepted/3.json"
        sidecar = PREFIX + "legends/images/image-03.json"
        original = json.loads(data[accepted])
        data[sidecar] = json.dumps(dict(reversed(list(original.items())))).encode()
        store = Store(data)
        current = publish.public_article(store, ARTICLE, owner_approved=True)
        self.assertEqual(current["body_html"], legacy["body_html"])
        self.assertEqual(len(store.reads), len(expected.reads))
        self.assertNotIn("image_metadata_sha256", current["publish_source"])
        self.assertEqual(current["image_rights_audit"]["legal_clearance"], "not_established_by_metadata")
        pin = current["publish_source"]["quality_sha256"]
        inspect_private(store, ARTICLE, pin)
        for paths in ((accepted,), (sidecar,), (accepted, sidecar)):
            for changed in (json_bytes({**original, "model": "other"}),
                            json_bytes({**original, "license": "unreviewed"}),
                            b'{"scene":"other",' + data[accepted][1:]):
                with self.subTest(paths=paths, sample=changed[:23]):
                    broken = {**data, **dict.fromkeys(paths, changed)}
                    before = dict(broken)
                    with self.assertRaises(publish.PublishBlocked):
                        publish.public_article(Store(broken), ARTICLE, owner_approved=True)
                    if accepted in paths:
                        with self.assertRaises(PreflightBlocked):
                            inspect_private(Store(broken), ARTICLE, pin)
                    self.assertEqual(broken, before)

    def test_replay_cannot_reseal_changed_image_metadata_even_with_a_fresh_local_report(self):
        data = dict(packaged(pin_images=True))
        session, report, checks, rows = self._resume_inputs(data)
        del data[PREFIX + "delivery/rss-article.json"]
        before = dict(data)
        rows[0]["scene"] = "Другое описание"
        with self.assertRaisesRegex(CoreBlocked, "docx_quality_version_mismatch"):
            Session.document(session, "Тест & проверка", report["article"], checks, rows, None)
        report["image_metadata_sha256"] = publish.digest(
            json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
        with self.assertRaisesRegex(CoreBlocked, "delivery_review_conflict"):
            Session.document(session, "Тест & проверка", report["article"], checks, rows, None)
        self.assertEqual(data, before)

    def test_conflicting_seal_stops_before_rebuilding_a_missing_companion(self):
        data = artifacts()
        session, report, checks, rows = self._resume_inputs(data)
        key = PREFIX + "delivery/manifest.json"
        original = data[key]
        manifest = json.loads(original)
        del data[PREFIX + "delivery/dzen-upload.zip"]
        del data[PREFIX + "delivery/rss-article.json"]

        def resume():
            Session.document(session, "Тест & проверка", report["article"], checks, rows, None)

        for mutation in ({"article": ARTICLE + "1"}, {"sha256": "a" * 64}, {"text_sha256": "b" * 64},
                         {"title_sha256": "c" * 64}, {"quality_sha256": "bad"}, {"images": 7.0},
                         {"chars_without_spaces": float(manifest["chars_without_spaces"])},
                         {"editorial_attempts": True}, {"publication_authorized": 0}):
            data[key] = json_bytes({**manifest, **mutation})
            with self.subTest(field=next(iter(mutation))), self.assertRaisesRegex(CoreBlocked, "delivery_manifest_conflict"):
                resume()
        for malformed in (b"[]", b"{", b'{"publication_authorized":true,' + original[1:]):
            data[key] = malformed
            with self.assertRaisesRegex(CoreBlocked, "delivery_manifest_conflict"):
                resume()
        data[key] = original
        del data[PREFIX + "delivery/article.docx"]
        with self.assertRaisesRegex(CoreBlocked, "delivery_manifest_conflict"):
            resume()

    def test_resume_requires_both_exact_original_reviews_not_another_good_report(self):
        data = artifacts()
        session, report, checks, rows = self._resume_inputs(data)
        key = PREFIX + "delivery/manifest.json"
        manifest = json.loads(data[key])
        # Only the historical report diagnostics may differ from the current run.
        session.quality_report = {**report, "diagnostic": "later"}
        Session.document(session, "Тест & проверка", report["article"], checks, rows, None)
        del data[PREFIX + "delivery/dzen-upload.zip"]
        del data[PREFIX + "delivery/rss-article.json"]

        for kind, mutations in (
            ("text_qa", ({"text_sha256": "a" * 64}, {"editorial_attempts": True}, {"issues": ["blocked"]},
                         {"fact_issues": ["blocked"]}, {"editorial_issues": ["blocked"]},
                         {"fact_evidence": [{"source": "other"}]})),
            ("quality", ({"text_sha256": "a" * 64}, {"source_markdown_sha256": "a" * 64},
                         {"image_sha256": report["image_sha256"][::-1]}, {"contact_sheet": {}},
                         {"grammar": {"status": "unavailable"}}, {"detectors": {}},
                         {"article": {**report["article"], "intro": ["Другой абзац"]}},
                         {"facts": {"status": "not_applicable", "evidence": [{"source": "other"}]}})),
        ):
            base = checks if kind == "text_qa" else report
            template = "reports/{}/legends/text-qa.json" if kind == "text_qa" else "quality/{}.json"
            for mutation in (None, b"wrong bytes", *mutations):
                pin = "f" * 64
                if isinstance(mutation, dict):
                    raw = json_bytes({**base, **mutation})
                    pin = publish.digest(raw)
                    data[PREFIX + template.format(pin)] = raw
                elif mutation is not None:
                    data[PREFIX + template.format(pin)] = mutation
                data[key] = json_bytes({**manifest, kind + "_sha256": pin})
                with self.subTest(kind=kind, mutation=mutation), self.assertRaisesRegex(CoreBlocked, "delivery_review_conflict"):
                    Session.document(session, "Тест & проверка", report["article"], checks, rows, None)

    def test_package_resume_checks_cached_rss_before_sealing_or_rewriting(self):
        from src.editorial_rss_body import rss_article

        data = artifacts(images=8)
        key = PREFIX + "delivery/rss-article.json"
        doc = PREFIX + "delivery/article.docx"
        word = data[doc]
        session, report, checks, rows = self._resume_inputs(data)

        def resume():
            Session.document(session, "Тест & проверка", report["article"], checks, rows, Path(folder))

        with tempfile.TemporaryDirectory() as folder:
            for row in rows:
                (Path(folder) / row["file"]).write_bytes(data[PREFIX + "legends/images/" + row["file"]])
            feed = json.loads(data[key])
            data[key] = json.dumps(feed, sort_keys=True).encode()
            resume()
            legacy = {**feed, **rss_article(word, 8, "legends", rows)}
            del legacy["asset_namespace"]
            data[key] = json_bytes(legacy)
            unpin(data)
            resume()
            del data[PREFIX + "delivery/manifest.json"]
            for change in ({"article": ARTICLE + "1"}, {"body_html": "<p>Other text</p>"},
                           {"image_paths": feed["image_paths"][::-1]}, {"image_files": []},
                           {"asset_namespace": "0" * 64}, {"source_docx_sha256": "0" * 64},
                           {"images": 8.0}, {"publication_authorized": 0}, {"publication_authorized": True}):
                with self.subTest(field=next(iter(change))), self.assertRaisesRegex(CoreBlocked, "delivery_feed_conflict"):
                    data[key] = json_bytes({**feed, **change})
                    resume()
            for raw in (b"{", b"[]", b'{"article":"other",' + json_bytes(feed)[1:],
                        json_bytes({**legacy, "body_html": feed["body_html"]})):
                data[key] = raw
                with self.assertRaisesRegex(CoreBlocked, "delivery_feed_conflict"):
                    resume()
            data[key] = json_bytes(feed)
            del data[doc]
            with self.assertRaisesRegex(CoreBlocked, "delivery_feed_conflict"):
                resume()

    def test_package_resume_checks_cached_upload_before_sealing_or_rewriting(self):
        from zipfile import ZipFile, ZipInfo

        data = artifacts()
        key = PREFIX + "delivery/dzen-upload.zip"
        session, report, checks, rows = self._resume_inputs(data)

        def resume():
            Session.document(session, "Тест & проверка", report["article"], checks, rows, None)

        def unpack(raw):
            with ZipFile(io.BytesIO(raw)) as archive:
                return {name: archive.read(name) for name in archive.namelist()}

        def pack(parts):
            buf = io.BytesIO()
            with ZipFile(buf, "w") as archive:
                for name, value in parts.items():
                    if value is not None:
                        archive.writestr(ZipInfo(name), value)
            return buf.getvalue()

        parts = unpack(data[key])
        text = "Текст для вставки.docx"
        xml = unpack(parts[text])
        # Timestamps and compression in either container are not content.
        data[key] = pack({**parts, text: pack(xml)})
        resume()
        # The first JPEG-only export had sparse shared credits and no
        # clipboard file or individual licences. Its guide pins that format.
        legacy = {name: raw for name, raw in parts.items()
                  if not name.endswith((".html", ".license.json"))}
        legacy["Перенос в Дзен.txt"] = (
            "Вставьте содержимое файла «Текст для вставки.docx» в черновик Дзена.\n"
            "Добавьте отдельные JPEG кнопкой загрузки файлов в редакторе.\n"
            "00.jpg — обложка после оглавления, 01.jpg и далее — после соответствующих подзаголовков.\n"
            "Сведения об источниках и условиях использования хранятся в отдельном JSON.\n").encode()
        credits = json.loads(legacy["Источники и права.json"])
        sparse = [{k: v for k, v in entry.items() if k in row} for row, entry in zip(rows, credits)]
        legacy["Источники и права.json"] = json.dumps(sparse, ensure_ascii=False, indent=2).encode()
        data[key] = pack(legacy)
        resume()
        del data[PREFIX + "delivery/manifest.json"]
        for name, value in (("Статья.docx", b"other"), ("images/02.jpg", parts["images/03.jpg"]),
                            ("images/05.license.json", b"{}"), ("images/04.license.json", None),
                            ("Источники и права.json", b"[]"), ("Вставить с иллюстрациями.html", None),
                            ("Вставить с иллюстрациями.html", b"<p>other</p>"), ("Перенос в Дзен.txt", b""),
                            (text, pack({**xml, "word/document.xml": b"other"})),
                            (text, pack({**xml, "word/_rels/document.xml.rels": b"other"})),
                            ("unrelated.docx", b"extra")):
            data[key] = pack({**parts, name: value})
            with self.subTest(name=name), self.assertRaisesRegex(CoreBlocked, "delivery_upload_conflict"):
                resume()
        data[key] = b"broken"
        with self.assertRaisesRegex(CoreBlocked, "delivery_upload_conflict"):
            resume()
        del data[PREFIX + "delivery/article.docx"]
        del data[PREFIX + "delivery/rss-article.json"]
        with self.assertRaisesRegex(CoreBlocked, "delivery_upload_conflict"):
            resume()

    def test_interrupted_word_must_match_review_before_deriving_an_upload_or_feed(self):
        from docx import Document
        from docx.oxml.ns import qn

        data = artifacts()
        word = PREFIX + "delivery/article.docx"
        original = data[word]
        session, report, checks, rows = self._resume_inputs(data)
        for name in ("manifest.json", "dzen-upload.zip", "rss-article.json"):
            del data[PREFIX + "delivery/" + name]
        for change in ("title", "contents", "intro", "body", "link", "url", "order", "appendix"):
            doc = Document(io.BytesIO(original))
            paragraphs = doc.paragraphs
            if change in ("title", "contents"):
                paragraphs[0 if change == "title" else 2].text = "Чужой заголовок"
            elif change in ("intro", "body"):
                prose = [p for p in paragraphs if p.style.name == "Normal" and p.text]
                prose[0 if change == "intro" else 1].text = "Подменённый абзац."
            elif change == "link":
                paragraphs[-1].text = paragraphs[-1].text
            elif change == "url":
                rid = paragraphs[-1]._p.xpath(".//w:hyperlink")[0].get(qn("r:id"))
                doc.part.rels[rid]._target = "https://dzen.ru/sciencebox"
            elif change == "order":
                pictures = [p._p.xpath(".//a:blip")[0] for p in paragraphs if p._p.xpath(".//a:blip")]
                left, right = pictures[:2]
                key = qn("r:embed")
                a, b = left.get(key), right.get(key)
                left.set(key, b)
                right.set(key, a)
            else:
                doc.add_paragraph("Посторонний материал")
            output = io.BytesIO()
            doc.save(output)
            data[word] = output.getvalue()
            with self.subTest(change=change), self.assertRaisesRegex(CoreBlocked, "docx_quality_version_mismatch"):
                Session.document(session, "Тест & проверка", report["article"], checks, rows, None)

    def test_legacy_nested_reports_and_missing_rss_use_the_exact_docx(self):
        data = artifacts(images=8)
        unpin(data)
        del data[PREFIX + "delivery/rss-article.json"]
        record = publish.public_article(Store(data), ARTICLE, owner_approved=True)
        self.assertEqual(len(record["image_files"]), 8)
        self.assertEqual(record["title"], "Тест & проверка")
        self.assertIn(record["publish_source"]["quality_sha256"], record["ai_checks"][0]["report_ref"])

    def test_unrelated_or_unfinished_reviews_never_authorize_release(self):
        for mutation in ("wrong_prose", "detector", "contact_sheet", "facts", "grammar", "editorial"):
            with self.subTest(mutation=mutation):
                data = artifacts()
                unpin(data)
                key = next(k for k in data if k.startswith(PREFIX + "quality/"))
                qa = json.loads(data.pop(key))
                if mutation == "wrong_prose":
                    qa["article"]["intro"][0] = qa["article"]["intro"][0].replace("а", "б")
                    qa["text_sha256"] = publish.digest(canonical(qa["article"]))
                elif mutation == "detector":
                    del qa["detectors"]["modernbert"]["data"]
                elif mutation == "contact_sheet":
                    qa["contact_sheet"]["reviewed_set_matches"] = False
                else:
                    qa[mutation]["status"] = "unavailable"
                raw = json_bytes(qa)
                data[PREFIX + "quality/" + publish.digest(raw) + ".json"] = raw
                with self.assertRaises(publish.PublishBlocked):
                    publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_no_fallback_to_another_review_when_a_pin_disappears_or_is_replaced(self):
        for folder in ("reports/", "quality/"):
            data = artifacts()
            k = next(k for k in data if k.startswith(PREFIX + folder))
            data[k] += b" "
            with self.assertRaisesRegex(publish.PublishBlocked, "review_digest_mismatch"):
                publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_changed_docx_cached_html_or_accepted_row_cannot_pass(self):
        for name in ("delivery/article.docx", "delivery/rss-article.json", "accepted/0.json"):
            with self.subTest(name=name):
                data = artifacts()
                key = PREFIX + name
                if name.endswith(".docx"):
                    data[key] += b"x"
                elif name.endswith("rss-article.json"):
                    obj = json.loads(data[key])
                    obj["body_html"] += "<p>Not reviewed</p>"
                    data[key] = json_bytes(obj)
                else:
                    data[key] = data[PREFIX + "accepted/1.json"]
                with self.assertRaises(publish.PublishBlocked):
                    publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_publish_requires_a_timezone_before_any_private_reads(self):
        store = Store({})
        for invalid in ("not-a-date", "2026-12-01", "2026-12-01T10:00:00",
                        "2026-12-01T10:00:00+03:60", "2026-12-01T10:00:00+03:00:01"):
            with self.assertRaisesRegex(publish.PublishBlocked, "publish_at_invalid"):
                publish.public_article(store, ARTICLE, owner_approved=True, publish_at=invalid)
        self.assertEqual(store.reads, [])

    def test_invalid_batch_time_fails_before_inventory_instead_of_returning_success(self):
        from contextlib import redirect_stdout
        from unittest.mock import Mock
        store = Mock()
        store.folders.return_value = []
        args = ["editorial_publish.py", "--owner-approved", "--all", "--dry-run",
                "--publish-at", "2026-12-08T10:00:00+03:60"]
        with tempfile.TemporaryDirectory() as directory, patch.object(sys, "argv", args), \
                patch.object(publish, "SITE_CONFIG", Path(directory) / "site.json"), \
                patch("src.editorial_zen_cloud.GitHubStore", return_value=store), \
                redirect_stdout(io.StringIO()) as output:
            publish.SITE_CONFIG.write_text('{"publication_enabled":true}')
            self.assertEqual(publish.main(), 1)
            self.assertEqual(json.loads(output.getvalue()), {"blocked": "publish_at_invalid"})
        store.folders.assert_not_called()
        store.read.assert_not_called()

    def test_broken_saved_time_is_not_a_replay_or_permission_to_restore_files(self):
        store = Store(artifacts())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "site.json"
            config.write_text('{"publication_enabled":true}')
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=root / "content/articles"):
                def issue(**kwargs):
                    return publish.publish(store, ARTICLE, owner_approved=True, **kwargs)
                path = root / issue(publish_at="2026-12-08T10:00:00.123456+03:00")["written"]
                original = path.read_bytes()
                record = json.loads(original)
                image = root / record["image_files"][0]
                image.unlink()
                store.reads.clear()
                without_time = {k: v for k, v in record.items() if k != "publish_at"}
                invalid = (None, 0, False, [], "bad", "2026-12-08T10:00:00", "2026-12-08T10:00:00+03:60")
                for update in [{}, *({"publish_at": v} for v in invalid)]:
                    damaged = json_bytes({**without_time, **update})
                    path.write_bytes(damaged)
                    for dry in (True, False):
                        with self.subTest(update=update, dry=dry), self.assertRaisesRegex(
                                publish.PublishBlocked, "^existing_release_conflict$"):
                            issue(dry_run=dry)
                        self.assertFalse(image.exists())
                        self.assertEqual(path.read_bytes(), damaged)
                        self.assertEqual(store.reads, [])
                # The local record may change while the private package is being verified.
                path.write_bytes(original)
                changed = json_bytes({**record, "publish_at": "2026-12-09T10:00:00Z"})
                read = store.read
                def race(name):
                    if not store.reads:
                        path.write_bytes(changed)
                    return read(name)
                with patch.object(store, "read", side_effect=race), self.assertRaisesRegex(
                        publish.PublishBlocked, "^existing_release_conflict$"):
                    issue()
                self.assertEqual(path.read_bytes(), changed)
                self.assertFalse(image.exists())

                path.write_bytes(original)
                self.assertTrue(issue(publish_at="2026-12-09T10:00:00Z")["unchanged"])
                self.assertEqual(path.read_bytes(), original)
                self.assertTrue(image.is_file())

    def test_bad_dates_do_not_reach_the_site_or_hide_a_valid_sibling(self):
        from datetime import datetime, timezone
        from xml.etree import ElementTree as ET
        from src import build, rss_verify
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config/site.json"
            config.parent.mkdir()
            config.write_text('{"publication_enabled":true,"site_url":"https://example.invalid"}')
            articles, site = root / "content/articles", root / "site"
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=articles), \
                    patch.multiple(build, BASE=root, ARTICLES=articles, OUT=site), \
                    patch.object(rss_verify, "SITE", site):
                result = publish.publish(Store(artifacts()), ARTICLE, owner_approved=True,
                                         publish_at="2026-12-08T10:00:00+03:00")
                record = json.loads((root / result["written"]).read_bytes())
                del record["publish_at"]
                invalid = [{}, *({"publish_at": v} for v in (
                    None, 0, False, [], "bad", "2026-12-08T10:00:00", "2026-12-08T10:00:00+03:60",
                    "2026-02-31T00:00:00Z", "2026-12-09T00:00:00Z"))]
                for i, update in enumerate(invalid):
                    (articles / f"bad-{i}.json").write_bytes(json_bytes({**record, "slug": f"bad-{i}", **update}))
                build.build(now=datetime(2026, 12, 8, 7, tzinfo=timezone.utc))
                feeds = rss_verify.validate()
                self.assertTrue(all(row["valid"] for row in feeds.values()))
                for channel in ("legends", "all"):
                    self.assertEqual(feeds[channel]["item_count"], 1)
                    item = ET.parse(site / "feeds" / (channel + ".xml")).find("channel/item")
                    self.assertTrue(item.findtext("link").endswith("/" + result["slug"] + "/"))
                    self.assertEqual(item.findtext("pubDate"), "Tue, 08 Dec 2026 10:00:00 +0300")
                self.assertFalse(list((site / "legends").glob("bad-*")))

    def test_cta_links_the_same_occurrence_in_word_transfer_and_rss_not_just_the_same_label(self):
        from src.editorial_dzen_transfer import single_article_html
        from src.editorial_subscription import approved_url
        from html import escape

        name = CHANNELS["legends"]
        before = f"Вы читаете «{name}». Подпишитесь на «"
        after = "», чтобы не пропустить продолжение."
        final = before + name + after
        target = approved_url("legends")
        expected = f'<p>{escape(before)}<a href="{target}">{name}</a>{escape(after)}</p>'
        good = packaged(final_paragraph=final)
        result = publish.public_article(Store(good), ARTICLE, owner_approved=True)
        self.assertIn(expected, result["body_html"])
        single = single_article_html(good[PREFIX + "delivery/article.docx"], 7, channel="legends")
        self.assertIn(expected, single.decode("utf-8"))

        # Both packages have matching pins, the same visible text and the
        # same destination. Only the linked occurrence in the DOCX changed.
        with patch("src.editorial_package.split_cta", return_value=final.partition(name)):
            misplaced = packaged.__wrapped__(final_paragraph=final, expect_replay_block=True)
        for cached in (True, False):
            data = dict(misplaced)
            if not cached:
                del data[PREFIX + "delivery/rss-article.json"]
            snapshot = dict(data)
            with self.subTest(cached=cached):
                with self.assertRaisesRegex(publish.PublishBlocked, "subscription_link_invalid"):
                    publish.public_article(Store(data), ARTICLE, owner_approved=True)
                self.assertEqual(data, snapshot)

    def test_preserving_a_private_named_link_is_not_release_approval(self):
        data = packaged(final_paragraph="Вы читаете «" + CHANNELS["legends"] + "».")
        with self.assertRaisesRegex(publish.PublishBlocked, "subscription_link_invalid"):
            publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_the_draft_cta_must_still_point_to_the_chosen_channel(self):
        data = artifacts()
        with patch("src.editorial_rss_preflight.approved_url", return_value="https://dzen.ru/sciencebox"):
            with self.assertRaisesRegex(publish.PublishBlocked, "subscription_link_invalid"):
                publish.public_article(Store(data), ARTICLE, owner_approved=True)

    def test_real_offline_article_cli_accepts_package_and_rejects_wrong_channel(self):
        import subprocess
        from src.editorial_dzen_transfer import single_article_html
        script = Path(__file__).resolve().parents[1] / "scripts" / "zen_dzen_draft_import.py"
        with tempfile.TemporaryDirectory() as folder:
            filename = Path(folder) / "fixture.html"
            word = artifacts()[PREFIX + "delivery/article.docx"]
            filename.write_bytes(single_article_html(word, 7, channel="legends"))
            command = [sys.executable, str(script), str(filename), "--check-only", "--channel"]
            good = subprocess.run([*command, "legends"], capture_output=True, check=True)
            result = json.loads(good.stdout)
            self.assertEqual((result["images"], result["sections"]), (7, 6))
            self.assertFalse(result["publication_authorized"])
            self.assertFalse(result["live_dzen_verified"])
            bad = subprocess.run([*command, "science"], capture_output=True)
            self.assertEqual(bad.returncode, 1)
            self.assertIn(b"subscription_channel_mismatch", bad.stderr)
            self.assertNotIn("Тест".encode(), good.stdout + bad.stderr)

    def test_release_is_idempotent_detects_reordered_sources_and_preserves_existing_files(self):
        from src import build
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "site.json"
            config.write_text('{"publication_enabled":true}', encoding="utf-8")
            store = Store(artifacts())
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=root / "content/articles"), \
                    patch.object(build, "BASE", root):
                def issue(day, **kwargs):
                    return publish.publish(store, ARTICLE, owner_approved=True,
                                           publish_at=f"2026-12-{day}T08:00:00+00:00", **kwargs)
                self.assertTrue(issue(10, dry_run=True)["dry_run"])
                self.assertFalse((root / "content").exists())
                path = root / issue(10)["written"]
                before = path.read_bytes()
                self.assertTrue(issue(11)["unchanged"])
                self.assertEqual(path.read_bytes(), before)
                record = json.loads(before)
                self.assertTrue(build.article_assets_match(record))
                self.assertFalse(build.article_assets_match({**record, "image_files": record["image_files"][::-1]}))
                self.assertFalse(build.article_assets_match({**record, "body_html": record["body_html"] + "x"}))
                image = root / record["image_files"][0]
                image.write_bytes(b"other")
                self.assertFalse(build.article_assets_match(record))
                with self.assertRaisesRegex(publish.PublishBlocked, "existing_release_conflict"):
                    issue(11)
                self.assertEqual(image.read_bytes(), b"other")
                self.assertEqual(path.read_bytes(), before)

    def test_compact_transfer_without_url_requires_the_exact_files_and_a_separate_release_gate(self):
        from datetime import datetime, timezone
        from src import build
        from copy import deepcopy
        record = publish.public_article(Store(artifacts()), ARTICLE, owner_approved=True)
        record["publish_source"]["version"] = "private-transfer-v1"
        record["image_sources"] = [{k: source[k] for k in ("file", "sha256", "size")}
                                   for source in record["image_sources"]]
        data = artifacts()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "content/articles").mkdir(parents=True)
            (root / "config").mkdir()
            (root / "config/site.json").write_text(json.dumps({
                "publication_enabled": True, "site_url": "https://example.invalid"}))
            for name in record["image_files"]:
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data[PREFIX + "legends/images/" + file.name])
            with patch.multiple(build, BASE=root, ARTICLES=root / "content/articles"):
                self.assertTrue(build.article_assets_match(record))
                for key, value in (("path", "/wrong"), ("path", None), ("source", "not-compact"),
                                   ("size", [1, 1]), ("sha256", "a" * 64)):
                    changed = deepcopy(record)
                    changed["image_sources"][1][key] = value
                    self.assertFalse(build.article_assets_match(changed))
                for field in ("article", "version"):
                    changed = deepcopy(record)
                    changed["publish_source"][field] = "other"
                    self.assertFalse(build.article_assets_match(changed))
                self.assertFalse(build.article_assets_match({**record, "image_sources": None}))
                for mode in ("held_private_transfer", "automatic_private_verified_v1"):
                    (root / "content/articles/test.json").write_text(json.dumps({**record, "release_mode": mode}))
                    self.assertEqual(build.read_posts(datetime.now(timezone.utc)), [])

    @unittest.skipUnless(find_spec("src.editorial_private_release"), "optional private release bridge not present")
    def test_combined_bridge_uses_the_real_executor_docx_and_ledger_without_publication(self):
        from datetime import datetime, timezone
        from src import build, editorial_private_release as release, editorial_release_preflight as gate
        from src.editorial_zen_core import Core, STAGES
        now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        data = dict(packaged(original_graphics=True))
        site = {"site_url": "https://example.invalid", "publication_enabled": True,
                "auto_release_enabled": True, "auto_release_active_channels": ["legends"]}
        policy = {"future_rss_delivery": {
            "project_launched": True, "currently_active": True,
            "automatic_rss_delivery_after_launch": True, "owner_launch_at": "2026-12-08T12:00:00Z"}}
        core = Core(":memory:", clock=lambda: now)
        self.addCleanup(core.db.close)
        core.submit({"id": ARTICLE.split("/")[0], "mode": "autonomous", "plan": {
            "items": [{"channel": "legends", "count": 1}], "day": None, "instructions": ""}})
        for stage in STAGES:
            if stage == "images":
                for slot in range(7):
                    row = json.loads(data[PREFIX + f"accepted/{slot}.json"])
                    core.register_image(ARTICLE, slot, {
                        **row, "original_sha256": row["sha256"], "match_model": "fixture",
                        "perceptual_hash": row["sha256"][:16], "image_embedding": []})
            checks = dict.fromkeys(gate.REQUIRED_QA, "passed") if stage == "qa" else {}
            core.stage_result(ARTICLE, stage, {"status": "passed", "checks": checks})
        stages, images = gate.ledger_evidence(core, ARTICLE)
        plan, pending = core.article_work(ARTICLE)
        self.assertIsNone(pending)
        verified = gate.audit(Store(data), ARTICLE, stages, images)
        self.assertFalse(verified["publication_authorized"])
        self.assertEqual(verified["quality_report_sha256"],
                         [json.loads(data[PREFIX + "delivery/manifest.json"])["quality_sha256"]])
        proposal = release.plan_release(Store(data), ARTICLE, plan, stages, images, site, policy, [], now=now)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            release.stage_checkout(proposal, root)
            (root / "config").mkdir()
            (root / "config/site.json").write_text(json.dumps(site))
            (root / "config/ai_revision_policy.json").write_text(json.dumps(policy))
            with patch.multiple(build, BASE=root, ARTICLES=root / "content/articles", OUT=root / "site"):
                build.build(now=now)
                proof = release.verify_built_release(proposal, root, site, policy, now)
                self.assertEqual(proof["status"], "local_build_verified")
                self.assertFalse(proof["publication_authorized"])
        self.assertEqual(core.db.execute("SELECT COUNT(*) FROM spend").fetchone()[0], 0)

    def test_revision_lanes_never_charge_a_sixth_agent_edit(self):
        from src.editorial_zen_executor import classify
        for step in ("edit-correction-6", "audit-correction-6", "assistant-semantic-recheck-1"):
            with self.assertRaises(CoreBlocked):
                classify(step, "edit")
        self.assertEqual(classify("audit-correction-5", "edit"), ("visual_plan", "required_correction", None))
        if find_spec("src.editorial_semantic_handoff") is not None:
            self.assertEqual(classify("assistant-semantic-recheck-1", "brain"),
                             ("visual_plan", "required_check", None))
        else:
            with self.assertRaises(CoreBlocked):
                classify("assistant-semantic-recheck-1", "brain")

    def test_concurrent_writers_preserve_one_complete_file(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.bin"
            start = Barrier(2)

            def save(raw):
                start.wait(timeout=10)
                try:
                    publish.write_once(path, raw)
                except publish.PublishBlocked as exc:
                    self.assertEqual(str(exc), "existing_release_conflict")
                    return None
                return raw

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(save, [b"A" * 8192, b"B" * 8192]))
            self.assertEqual(results.count(None), 1)
            winner = path.read_bytes()
            self.assertIn(winner, results)
            publish.write_once(path, winner)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_release_is_not_written_on_partial_image_upload(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "site.json"
            config.write_text('{"publication_enabled":true}', encoding="utf-8")
            store = Store(artifacts())
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=root / "content/articles"):
                write_once = publish.write_once
                def interrupt(target, data):
                    if target.name == "image-03.jpg":
                        raise OSError("test stop")
                    write_once(target, data)
                with patch.object(publish, "write_once", side_effect=interrupt):
                    with self.assertRaises(OSError):
                        publish.publish(store, ARTICLE, owner_approved=True)
                self.assertEqual(list(publish.ARTICLES.glob("*.json")), [])
                self.assertIn("written", publish.publish(store, ARTICLE, owner_approved=True))

    def test_bulk_and_single_denial_precede_inventory_or_artifact_reads(self):
        from unittest.mock import Mock

        store = Mock()
        store.folders.side_effect = AssertionError("unexpected inventory")
        store.read.side_effect = AssertionError("unexpected package read")
        with tempfile.TemporaryDirectory() as folder, patch.object(publish, "SITE_CONFIG", Path(folder) / "site.json"):
            for approval, settings, reason in (
                    (False, '{"publication_enabled":true}', "owner_approval_missing"),
                    (1, '{"publication_enabled":true}', "owner_approval_missing"),
                    (True, '{"publication_enabled":false}', "publication_disabled"),
                    (True, '{"publication_enabled":1}', "publication_disabled"),
                    (True, '{"publication_enabled":false,"publication_enabled":true}', "publication_disabled")):
                publish.SITE_CONFIG.write_text(settings)
                with self.subTest(approval=approval, settings=settings):
                    with self.assertRaisesRegex(publish.PublishBlocked, reason):
                        publish.publish_all(store, owner_approved=approval, dry_run=True)
                    with self.assertRaisesRegex(publish.PublishBlocked, reason):
                        publish.publish(store, ARTICLE, owner_approved=approval, dry_run=True)
                    with self.assertRaisesRegex(publish.PublishBlocked, reason):
                        publish.finished_articles(store, owner_approved=approval)
        store.folders.assert_not_called()
        store.read.assert_not_called()

    def test_lost_inventory_access_is_not_an_empty_or_successful_partial_scan(self):
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as folder, patch.object(publish, "SITE_CONFIG", Path(folder) / "site.json"):
            publish.SITE_CONFIG.write_text('{"publication_enabled":true}')
            store = Mock()
            store.folders.side_effect = PermissionError("private-note")
            with self.assertRaisesRegex(publish.PublishBlocked, "^private_inventory_unavailable$"):
                publish.publish_all(store, owner_approved=True, dry_run=True)
            store.read.assert_not_called()
            store.folders.side_effect = None
            store.folders.return_value = [PREFIX, "articles/" + "a" * 64 + "/"]
            store.read.side_effect = [(json_bytes({"article": ARTICLE}), None), CoreBlocked("private-note")]
            with patch.object(publish, "publish", side_effect=AssertionError("partial inventory")):
                with self.assertRaisesRegex(publish.PublishBlocked, "^private_inventory_unavailable$"):
                    publish.publish_all(store, owner_approved=True, dry_run=True)
            self.assertTrue(all(call.args[0].endswith("delivery/manifest.json") for call in store.read.call_args_list))

    def test_bad_inventory_entries_are_isolated_without_following_their_claimed_ids(self):
        data = artifacts()
        second = ARTICLE.replace("11111111", "22222222")
        second_prefix = "articles/" + publish.digest(second) + "/"
        seal = "delivery/manifest.json"
        # A second valid package without a cached feed uses its checked DOCX.
        for path, raw in artifacts(chars=4600).items():
            name = path.removeprefix(PREFIX)
            if name == "delivery/rss-article.json":
                continue
            if name == seal:
                raw = json_bytes({**json.loads(raw), "article": second})
            data[second_prefix + name] = raw
        foreign = ARTICLE.replace("11111111", "99999999")
        invalid = [b"[]", b"null", b"1", b"{", b"", b'{"article":"private-note"}',
                   json_bytes({"article": foreign}), b'{"article":"other",' + data[PREFIX + seal][1:]]
        for i, raw in enumerate(invalid):
            data["articles/" + publish.digest(str(i)) + "/" + seal] = raw
        data["articles/foreign/" + seal] = data[PREFIX + seal]
        data["articles/" + publish.digest("unfinished") + "/inputs/plan.json"] = b"{}"
        store, before = Store(data), dict(data)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "site.json"
            config.write_text('{"publication_enabled":true}')
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=root / "content/articles"), \
                    patch.object(publish, "write_once", side_effect=AssertionError("dry run wrote a file")):
                result = publish.publish_all(store, owner_approved=True, dry_run=True)
        self.assertEqual([item["article"] for item in result["published"]], sorted([ARTICLE, second]))
        self.assertTrue(all(item.get("dry_run") is True for item in result["published"]))
        self.assertCountEqual([item["reason"] for item in result["refused"]],
                              ["private_manifest_invalid"] * 7 + ["package_identity_mismatch", "private_package_folder_invalid"])
        self.assertTrue(all(item["article"] is None for item in result["refused"]))
        self.assertNotIn("private-note", json.dumps(result))
        self.assertNotIn(foreign, json.dumps(result))
        self.assertFalse(any(name.startswith(("articles/foreign/", "articles/" + publish.digest(foreign) + "/"))
                             for name in store.reads))
        self.assertTrue(all(name.endswith(seal) or name.startswith((PREFIX, second_prefix)) for name in store.reads))
        self.assertEqual(data, before)

    def test_ambiguous_or_ineligible_manifest_stops_before_word_and_review_reads(self):
        from src.editorial_rss_preflight import inspect_private, PreflightBlocked

        data = artifacts()
        key = PREFIX + "delivery/manifest.json"
        manifest = json.loads(data[key])
        for raw in (b'{"publication_authorized":true,' + data[key][1:],
                    b'{"article":"other",' + data[key][1:],
                    b'{"quality_sha256":"other",' + data[key][1:],
                    json_bytes({**manifest, "article": ARTICLE + "2"}),
                    json_bytes({**manifest, "publication_authorized": True})):
            store = Store({key: raw})
            with self.assertRaises(publish.PublishBlocked):
                publish.public_article(store, ARTICLE, owner_approved=True)
            self.assertEqual(store.reads, [key])
            store.reads.clear()
            with self.assertRaises(PreflightBlocked):
                inspect_private(store, ARTICLE, manifest["quality_sha256"])
            self.assertEqual(store.reads, [key])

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
        data = packaged(pending=True, pin_images=True)
        record = publish.inspect_candidate(Store(data), ARTICLE)
        self.assertFalse(record["publication_authorized"])
        self.assertFalse(record["rights_reviewed"])
        self.assertIs(record["release_hold"], True)
        self.assertEqual(record["status"], "draft")
        with self.assertRaisesRegex(publish.PublishBlocked, "image_rights_unconfirmed"):
            publish.public_article(Store(data), ARTICLE, owner_approved=True)
        self.assertEqual(record["image_rights_audit"]["rights_status_counts"],
                         {"rights_review_pending": 7})
        self.assertIsNone(record["image_sources"][0]["license"])
        self.assertEqual(record["image_sources"][0]["source"], "fixture")
        self.assertEqual(record["image_rights_audit"]["legal_clearance"],
                         "not_established_by_metadata")

    def test_one_unconfirmed_slot_blocks_release_even_with_the_owner_flag(self):
        data = artifacts()
        accepted = PREFIX + "accepted/5.json"
        sidecar = PREFIX + "legends/images/image-05.json"
        row = json.loads(data[accepted])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "site.json"
            config.write_text('{"publication_enabled":true}', encoding="utf-8")
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=root / "content/articles"):
                for change in ({"rights_status": None}, {"rights_status": "not_checked"},
                               {"rights_status": "rights_review_pending"}, {"rights_status": "ok"},
                               {"ai_generated": True}, {"license": "unknown"}, {"license_url": None},
                               {"license_url": "https://example.invalid/unknown"},
                               {"source_page": "https://user@example.invalid"},
                               {"rights_status": "original_programmatic_graphic"}):
                    raw = json_bytes({**row, **change})
                    for dry in (False, True):
                        with self.subTest(change=change, dry=dry), self.assertRaisesRegex(
                                publish.PublishBlocked, "image_(rights_unconfirmed|license_mismatch)"):
                            publish.publish(Store({**data, accepted: raw, sidecar: raw}), ARTICLE,
                                            owner_approved=True, dry_run=dry)
            self.assertFalse((root / "content").exists())

    def test_original_programmatic_diagrams_still_require_a_separate_decision(self):
        store = Store(packaged(original_graphics=True, pin_images=True))
        self.assertFalse(publish.inspect_candidate(store, ARTICLE)["publication_authorized"])
        with self.assertRaisesRegex(publish.PublishBlocked, "owner_approval_missing"):
            publish.public_article(store, ARTICLE)
        self.assertTrue(publish.public_article(store, ARTICLE, owner_approved=True)["rights_reviewed"])

    def test_incomplete_credits_or_broken_sidecars_block_even_before_the_first_write(self):
        from src.editorial_image_provenance import with_attribution

        accepted = PREFIX + "accepted/0.json"
        metadata = PREFIX + "legends/images/image-00.json"
        original = artifacts()
        source = {**json.loads(original[accepted]), "license": "CC-BY-SA-4.0", "source": "Fixture archive",
                  "attribution": "Example & author", "source_page": "https://example.invalid/fixture",
                  "license_url": "https://creativecommons.org/licenses/by-sa/4.0/"}
        data = {**original, accepted: json_bytes(source), metadata: json_bytes(source)}
        record = publish.public_article(Store(data), ARTICLE, owner_approved=True)
        self.assertIn("Example &amp; author", with_attribution(record["body_html"], record["image_sources"]))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "site.json"
            config.write_text('{"publication_enabled":true}', encoding="utf-8")
            invalid = [({accepted: json_bytes({**source, **change}), metadata: json_bytes({**source, **change})}, code)
                       for change, code in (({"attribution": " "}, "attribution_author_missing"),
                                            ({"license_url": None}, "attribution_url_missing"),
                                            ({"source_page": "https://[bad-url"}, "attribution_url_invalid"),
                                            ({"license_url": "https://example.invalid:bad/"},
                                             "attribution_url_invalid"))]
            invalid.extend(({metadata: raw}, "image_provenance_invalid") for raw in (b"[]", b"null", b"bad JSON"))
            with patch.multiple(publish, ROOT=root, SITE_CONFIG=config, ARTICLES=root / "content/articles"), \
                    patch.object(publish, "write_once", side_effect=AssertionError("unexpected write")) as write:
                for updates, code in invalid:
                    for dry in (True, False):
                        with self.subTest(code=code, dry=dry), self.assertRaisesRegex(publish.PublishBlocked, code):
                            publish.publish(Store({**data, **updates}), ARTICLE, owner_approved=True, dry_run=dry)
                write.assert_not_called()
            self.assertFalse((root / "content").exists())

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
                      "Блок 2", "Служебный заголовок", "Финал‑крючок", "<b>CTA</b>"):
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

    def test_decorated_workflow_heading_blocks_a_pinned_package_even_without_cached_rss(self):
        for label in ("[CTA]", "Финал−крючок", "Блок №2: текст"):
            pinned = dict(packaged(first_heading=label))
            for cached in (True, False):
                data = dict(pinned)
                if not cached:
                    del data[PREFIX + "delivery/rss-article.json"]
                original = dict(data)
                with self.subTest(label=label, cached=cached):
                    with self.assertRaisesRegex(publish.PublishBlocked, "working_heading_present"):
                        publish.public_article(Store(data), ARTICLE, owner_approved=True)
                    self.assertEqual(data, original)

    def test_plain_paragraph_marker_blocks_a_pinned_package_with_or_without_rss(self):
        cta = "Подпишитесь на «" + CHANNELS["legends"] + "»."
        for inputs in ({"first_paragraph": "[Финал-крючок]"}, {"final_paragraph": "CTA: " + cta}):
            pinned = dict(packaged(**inputs))
            for cached in (True, False):
                data = dict(pinned)
                if not cached:
                    del data[PREFIX + "delivery/rss-article.json"]
                original = dict(data)
                with self.subTest(inputs=inputs, cached=cached):
                    with self.assertRaisesRegex(publish.PublishBlocked, "working_paragraph_present"):
                        publish.public_article(Store(data), ARTICLE, owner_approved=True)
                    self.assertEqual(data, original)

    def test_reader_paragraphs_across_links_inline_markup_and_encoded_characters(self):
        for text in ("[<em>CT</em>A]&nbsp;Подпишитесь на <a>канал</a>.", "Финал&minus;крючок",
                     "Призыв к&nbsp;подписке: <strong>Подпишитесь</strong> на канал."):
            with self.assertRaisesRegex(publish.PublishBlocked, "working_paragraph_present"):
                publish.ensure_reader_text(f'<p class="note">{text}</p>')
        publish.ensure_reader_text("<p>Финал-крючок у режиссёра не удался.</p><p>[CTA] и другие термины.</p>")

    def test_visible_working_label_across_inline_markup_and_encoded_characters(self):
        for label in ("[<em>CT</em>A]", "Финал&minus;крючок", "Блок&nbsp;№2: текст", "Служебный&#8203; заголовок"):
            self.assertEqual(publish.working_headings("<h2>%s</h2>" % label), [label])
        for heading in ("Блок №2 реактора", "«CTA» в рекламе", "Крючок на счастье"):
            self.assertEqual(publish.working_headings("<h2>%s</h2>" % heading), [])

    def test_an_ordinary_heading_is_not_taken_for_a_label(self):
        for heading in ("Финал рейса", "Крючок на счастье", "Развязка", "Подписка"):
            self.assertEqual(publish.working_headings("<h2>%s</h2>" % heading), [])


if __name__ == "__main__":
    unittest.main()
