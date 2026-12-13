"""Send one verified, named private file to the configured owner for review.

Use the same per-version Telegram claim as the layout and transfer workers.
An uncertain send is held for reconciliation, never repeated automatically.
This is not an exactly-once guarantee from Telegram. No publication or RSS.
"""
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_delivery import send_document, send_once
from src.editorial_memory import digest
from src.editorial_zen_cloud import GitHubStore, StorageUnavailable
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


def deliver(store, article_id, version, token, owner, *, send=send_document):
    """A claim must be durable before transport; only receipt writes may retry."""
    if (not re.fullmatch(r"[1-9][0-9]{0,15}", owner or "")
            or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or "")):
        raise CoreBlocked("owner_review_configuration_invalid")
    raw, kind = package_for(store, article_id, version)
    prefix = "articles/" + digest(article_id) + "/delivery/"
    marker = prefix + version + "/telegram.json"
    previous, _ = store.read(prefix + "owner-review/" + version + ".json")
    current, _ = store.read(marker)
    expected = digest(raw)
    result = {"version": version, "article": article_id, "publicationAuthorized": False}
    if previous is not None or current is not None:
        # Never overwrite a historical receipt, or treat a pending claim
        # on one delivery path as permission to resend on the other one.
        messages = set()
        if previous is not None:
            messages.add(_message_id(previous, expected, article_id, version, legacy=True))
        if current is not None:
            messages.add(_message_id(current, expected, article_id, version))
        if len(messages) != 1:
            raise CoreBlocked(UNCONFIRMED)
        return {**result, "status": "alreadySent", "messageId": messages.pop()}

    channel, number = ARTICLE.fullmatch(article_id).groups()
    filename = f"{channel}-{number}-{version}.{kind}"
    try:
        if not send_once(store, marker, token, owner, filename, raw, send):
            raise CoreBlocked(UNCONFIRMED)
        saved, _ = store.read(marker)
    except StorageUnavailable:
        raise CoreBlocked(UNCONFIRMED) from None
    return {**result, "status": "sent", "messageId": _message_id(saved, expected, article_id, version)}


def main():
    try:
        article = os.environ.get("ARTICLE", "").strip()
        version = os.environ.get("VERSION", "layout-v2").strip()
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        result = deliver(store, article, version,
                         os.environ.get("TELEGRAM_BOT_TOKEN"),
                         os.environ.get("TELEGRAM_OWNER_ID"))
        print(json.dumps({key: result[key] for key in ("status", "version", "publicationAuthorized")}),
              flush=True)
        return 0
    except Exception as exc:
        reason = str(exc)
        safe = isinstance(exc, CoreBlocked) and re.fullmatch(r"[a-z0-9_]{1,100}", reason)
        print(json.dumps({"blocked": reason if safe else "unavailable"}), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
