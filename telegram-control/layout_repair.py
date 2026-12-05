"""Format-only repair of explicitly requested, previously verified private documents."""
import io
import json
import os
from pathlib import Path
import re
import sys
from time import time
from zipfile import ZipFile, ZIP_DEFLATED

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from docx import Document
from docx.oxml.ns import qn
from document_delivery import send_document
from src.editorial_memory import digest, json_bytes
from src.editorial_package import compact_word_layout, assert_compact_word_layout, dzen_clipboard_html
from src.editorial_zen_cloud import CloudCore, GitHubStore, Conflict
from src.editorial_zen_core import (STAGES, CoreBlocked, MAX_ARTICLES_PER_ORDER)

REQUEST = "layout-repair/request.json"
VERSION = "layout-v2"
JOB_RE = r"agent:[a-f0-9-]{36}"


def visible_signature(doc):
    """Paragraph boundaries, text, styles, hyperlinks, and ordered original image bytes."""
    blocks = []
    for p in doc.paragraphs:
        links = [(h.text, h.url) for h in p.hyperlinks]
        pictures = [digest(p.part.related_parts[node.get(qn("r:embed"))].blob)
                    for node in p._p.xpath(".//a:blip")]
        blocks.append((p.text, p.style.name, links, pictures))
    return blocks


def repair_word(raw):
    doc = Document(io.BytesIO(raw))
    signature = visible_signature(doc)
    compact_word_layout(doc)
    out = io.BytesIO()
    doc.save(out)
    result = out.getvalue()
    checked = Document(io.BytesIO(result))
    assert_compact_word_layout(checked)
    if visible_signature(checked) != signature:
        raise CoreBlocked("layout_repair_changed_content")
    return result


def repair_zip(raw, original_word, fixed_word):
    with ZipFile(io.BytesIO(raw)) as archive:
        if archive.testzip() is not None or archive.read("Статья.docx") != original_word:
            raise CoreBlocked("layout_repair_original_archive_mismatch")
        credits = json.loads(archive.read("Источники и права.json"))
        if not isinstance(credits, list) or len(credits) not in (7, 8):
            raise CoreBlocked("layout_repair_image_manifest_invalid")
        for index, row in enumerate(credits):
            name = f"images/{index:02d}.jpg"
            if row.get("file") != name or digest(archive.read(name)) != row.get("sha256"):
                raise CoreBlocked("layout_repair_image_manifest_invalid")
        corrected_text = repair_word(archive.read("Текст для вставки.docx"))
        clipboard = dzen_clipboard_html(Document(io.BytesIO(fixed_word)), credits)
        out = io.BytesIO()
        replacements = {"Статья.docx": fixed_word, "Текст для вставки.docx": corrected_text,
                        "Вставить с иллюстрациями.html": clipboard}
        with ZipFile(out, "w", compression=ZIP_DEFLATED) as result:
            for name in archive.namelist():
                result.writestr(name, replacements[name] if name in replacements else archive.read(name))
    return out.getvalue()


def process(store, token, owner, *, clock=lambda: int(time()*1000), send=send_document):
    raw, _ = store.read(REQUEST)
    if raw is None:
        return {"status": "idle"}
    req = json.loads(raw)
    if (set(req) != {"schema", "jobId", "confirm", "issuedAt", "expiresAt"}
            or req["schema"] != "zen-core/layout-repair-v1" or req["confirm"] is not True
            or not re.fullmatch(JOB_RE, req["jobId"])
            or type(req["issuedAt"]) is not int or type(req["expiresAt"]) is not int
            or not 1 <= req["expiresAt"] - req["issuedAt"] <= 3600000
            or not req["issuedAt"] - 30000 <= clock() <= req["expiresAt"]):
        raise CoreBlocked("layout_repair_request_invalid_or_expired")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or "") or not re.fullmatch(r"[1-9][0-9]{0,15}", owner or ""):
        raise CoreBlocked("layout_repair_delivery_not_configured")
    job = req["jobId"]
    articles = CloudCore(store).access(lambda c: next((j["articles"] for j in c.snapshot()["jobs"] if j["id"] == job), []))
    if not 1 <= len(articles) <= MAX_ARTICLES_PER_ORDER or any(
            [(s["id"], s["status"]) for s in a["stages"]] != [(s, "passed") for s in STAGES]
            for a in articles):
        raise CoreBlocked("layout_repair_job_not_ready")
    ready = []
    archives_repaired = 0
    legacy_word_only = 0
    for article in articles:
        aid = article["id"]
        match = re.fullmatch(re.escape(job) + r"/(cinema|legends|science)/([1-9])", aid)
        if not match:
            raise CoreBlocked("layout_repair_article_invalid")
        prefix = "articles/" + digest(aid) + "/delivery/"
        old, _ = store.read(prefix + "article.docx")
        archive, _ = store.read(prefix + "dzen-upload.zip")
        manifest_raw, _ = store.read(prefix + "manifest.json")
        receipt_raw, _ = store.read(prefix + "telegram.json")
        manifest = json.loads(manifest_raw or b"{}")
        receipt = json.loads(receipt_raw or b"{}")
        if (not old or manifest.get("article") != aid
                or manifest.get("sha256") != digest(old) or manifest.get("publication_authorized") is not False
                or manifest.get("images") not in (7, 8) or receipt.get("status") != "sent"
                or receipt.get("sha256") != digest(old)):
            raise CoreBlocked("layout_repair_source_not_verified")
        source_signature = visible_signature(Document(io.BytesIO(old)))
        picture_hashes = [image for block in source_signature for image in block[3]]
        if len(picture_hashes) != manifest["images"] or len(set(picture_hashes)) != len(picture_hashes):
            raise CoreBlocked("layout_repair_source_image_count_invalid")
        destination = prefix + VERSION + "/"
        fixed, _ = store.read(destination + "article.docx")
        if fixed is None:
            fixed = repair_word(old)
            store.immutable(destination + "article.docx", fixed)
        doc = Document(io.BytesIO(fixed))
        assert_compact_word_layout(doc)
        if visible_signature(doc) != source_signature:
            raise CoreBlocked("layout_repair_changed_content")
        # Early verified deliveries contained only the Word document. Missing
        # optional upload ZIP must not prevent a format-only repair. Do not
        # manufacture provenance or label a nonexistent archive as verified.
        fixed_zip, _ = store.read(destination + "dzen-upload.zip")
        archive_fields = {}
        if archive is not None:
            if fixed_zip is None:
                fixed_zip = repair_zip(archive, old, fixed)
                store.immutable(destination + "dzen-upload.zip", fixed_zip)
            with ZipFile(io.BytesIO(fixed_zip)) as z:
                if z.testzip() is not None or z.read("Статья.docx") != fixed:
                    raise CoreBlocked("layout_repair_archive_invalid")
            archive_fields = {"dzen_zip_sha256": digest(fixed_zip)}
            archives_repaired += 1
        else:
            if fixed_zip is not None:
                raise CoreBlocked("layout_repair_unexpected_archive")
            archive_fields = {"dzen_zip_status": "legacy_source_not_present"}
            legacy_word_only += 1
        store.immutable(destination + "manifest.json", json_bytes({
            **manifest, "sha256": digest(fixed), "previous_docx_sha256": digest(old),
            **archive_fields, "layout_version": VERSION,
            "publication_authorized": False}))
        ready.append((destination, f"{match[1]}-{match[2]}-layout-v2.docx", fixed))
    sent = already = unconfirmed = 0
    for destination, filename, data in ready:
        marker = destination + "telegram.json"
        existing, _ = store.read(marker)
        if existing is not None:
            saved = json.loads(existing)
            if saved.get("status") == "sent" and saved.get("sha256") == digest(data):
                already += 1
            else:
                unconfirmed += 1
            continue
        claim = {"status": "sending", "sha256": digest(data)}
        try:
            store.write(marker, json_bytes(claim), None)
        except Conflict:
            unconfirmed += 1
            continue
        _, revision = store.read(marker)
        try:
            mid = send(token, owner, filename, data)
        except Exception:
            unconfirmed += 1
            continue
        store.write(marker, json_bytes({**claim, "status": "sent", "message_id": mid}), revision)
        sent += 1
    return {"status": "completed" if unconfirmed == 0 else "unconfirmed",
            "repaired": len(ready), "sent": sent, "alreadySent": already,
            "archivesRepaired": archives_repaired, "legacyWordOnly": legacy_word_only,
            "unconfirmed": unconfirmed, "publicationAuthorized": False}


def main():
    try:
        result = process(GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN")),
                         os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_OWNER_ID"))
        print(json.dumps(result), flush=True)
        return 0 if result["status"] in ("completed", "idle") else 1
    except Exception as exc:
        # Never emit private content or credentials; only known fixed errors.
        reason = str(exc)
        print("LAYOUT_REPAIR_BLOCKED_" + (reason if isinstance(exc, CoreBlocked) and re.fullmatch(r"[a-z0-9_]{1,100}", reason) else "unavailable"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
