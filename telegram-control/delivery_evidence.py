"""Read-only evidence shared by manual and batch delivery of private versions."""
import io
import json
import re
from zipfile import BadZipFile, ZipFile

from src.editorial_memory import digest
from src.editorial_zen_core import CoreBlocked

VERSIONS = {
    "layout-v2": ("article.docx", "docx"),
    "article-v4": ("article.html", "html"),
    "transfer-v3": ("dzen-transfer.zip", "zip"),
}
ARTICLE = re.compile(r"[A-Za-z0-9:_-]{1,120}/(cinema|legends|science)/([1-9])")
UNCONFIRMED = "owner_review_delivery_unconfirmed"


def _object(raw, error):
    try:
        row = json.loads(raw)
    except (ValueError, TypeError):
        raise CoreBlocked(error) from None
    if not isinstance(row, dict):
        raise CoreBlocked(error)
    return row


def _format_matches(raw, kind):
    # HTML and ZIP derivatives have the same manifest shape. A renamed file
    # plus its own sidecar must not be sent under a different version.
    if kind == "html":
        return raw.startswith(b"<!doctype html>")
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            names = set(archive.namelist())
    except (BadZipFile, ValueError):
        return False
    if kind == "docx":
        return "word/document.xml" in names
    return {"manifest.json", "Статья для просмотра.docx", "Перенос в Дзен.html"} <= names


def package_for(store, article_id, version):
    """Verify both the original delivery and this exact immutable derivative."""
    if version not in VERSIONS:
        raise CoreBlocked("owner_review_version_unknown")
    if not isinstance(article_id, str) or not ARTICLE.fullmatch(article_id):
        raise CoreBlocked("owner_review_article_invalid")
    prefix = "articles/" + digest(article_id) + "/delivery/"
    file, kind = VERSIONS[version]
    dest = prefix + version + "/"
    raw, _ = store.read(dest + file)
    if not isinstance(raw, bytes) or not raw:
        raise CoreBlocked("owner_review_version_missing")
    error = "owner_review_manifest_invalid"
    manifest = _object(store.read(dest + "manifest.json")[0], error)
    source = _object(store.read(prefix + "manifest.json")[0], error)
    word, _ = store.read(prefix + "article.docx")
    if (not isinstance(word, bytes) or not word
            or source.get("sha256") != digest(word) or manifest.get("sha256") != digest(raw)
            or not _format_matches(word, "docx") or not _format_matches(raw, kind)
            or source.get("images") != manifest.get("images")
            or any(row.get("article") != article_id or row.get("publication_authorized") is not False
                   or type(row.get("images")) is not int or row["images"] not in (7, 8)
                   for row in (source, manifest))):
        raise CoreBlocked(error)
    if version == "layout-v2":
        if manifest.get("layout_version") != version or manifest.get("previous_docx_sha256") != source["sha256"]:
            raise CoreBlocked(error)
    elif (manifest.get("source_docx_sha256") != source["sha256"]
          or manifest.get("live_dzen_verified") is not False):
        raise CoreBlocked(error)
    return raw, kind


def _message_id(raw, expected_sha, article_id, version, *, legacy=False):
    row = _object(raw, UNCONFIRMED)
    message = row.get("messageId" if legacy else "message_id")
    if (row.get("status") != "sent" or row.get("sha256") != expected_sha
            or type(message) is not int or message <= 0):
        raise CoreBlocked(UNCONFIRMED)
    if legacy and (row.get("article") != article_id or row.get("version") != version
                   or row.get("publicationAuthorized") is not False):
        raise CoreBlocked(UNCONFIRMED)
    return message


def prior_message(store, article_id, version, *, verified=None):
    """None only means both paths are empty. Conflicting evidence stays put."""
    prefix = "articles/" + digest(article_id) + "/delivery/"
    previous, _ = store.read(prefix + "owner-review/" + version + ".json")
    current, _ = store.read(prefix + version + "/telegram.json")
    if previous is None and current is None:
        return None
    if verified is None:
        verified, _ = package_for(store, article_id, version)
    expected = digest(verified)
    messages = set()
    if previous is not None:
        messages.add(_message_id(previous, expected, article_id, version, legacy=True))
    if current is not None:
        messages.add(_message_id(current, expected, article_id, version))
    if len(messages) != 1:
        raise CoreBlocked(UNCONFIRMED)
    return messages.pop()


def batch_receipt(store, article_id, version):
    """Do not reconstruct, overwrite or send a version with unresolved proof."""
    try:
        message = prior_message(store, article_id, version)
    except CoreBlocked:
        return "unconfirmed"
    return "alreadySent" if message is not None else None
