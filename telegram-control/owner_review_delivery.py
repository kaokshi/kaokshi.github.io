"""Send one private article of the store to the owner for review.

The production line keeps every version of a finished article in the private
store. The owner has to see the exact file that will be published, so this
sends the named version as it is stored: the verified Word package of the
current layout, or the transfer package of an earlier one.

The send is recorded in the store, so the same version is never sent twice by
accident. Nothing is published: the article keeps `publication_authorized:
false`, and this module has no path to the site or to a feed.
"""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_delivery import send_document
from src.editorial_dzen_transfer import single_article_html, transfer_zip
from src.editorial_memory import digest
from src.editorial_zen_cloud import GitHubStore
from src.editorial_zen_core import CoreBlocked

VERSIONS = {
    "layout-v2": ("article.docx", "docx"),
    "article-v4": ("article.html", "html"),
    "transfer-v3": ("dzen-transfer.zip", "zip"),
}


def package_for(store, article_id, version):
    """The bytes of one delivery version of a private article."""
    prefix = "articles/" + digest(article_id) + "/delivery/"
    if version == "layout-v2":
        raw, _ = store.read(prefix + "article.docx")
        if raw:
            # The current layout keeps its own package under layout-v2.
            raw, _ = store.read(prefix + "layout-v2/article.docx")
        if not raw:
            raise CoreBlocked("owner_review_version_missing")
        return raw, "docx"
    if version == "article-v4":
        raw, _ = store.read(prefix + "article-v4/article.html")
        if not raw:
            raise CoreBlocked("owner_review_version_missing")
        return raw, "html"
    if version == "transfer-v3":
        raw, _ = store.read(prefix + "transfer-v3/dzen-transfer.zip")
        if not raw:
            raise CoreBlocked("owner_review_version_missing")
        return raw, "zip"
    raise CoreBlocked("owner_review_version_unknown")


def deliver(store, article_id, version, token, owner, *, send=send_document):
    """Send one article to the owner and record that it was sent."""
    if version not in VERSIONS:
        raise CoreBlocked("owner_review_version_unknown")
    raw, kind = package_for(store, article_id, version)
    prefix = "articles/" + digest(article_id) + "/delivery/"
    record = prefix + "owner-review/" + version + ".json"
    existing, _ = store.read(record)
    if existing:
        previous = json.loads(existing)
        if previous.get("status") == "sent" and previous.get("sha256") == digest(raw):
            return {"status": "alreadySent", "messageId": previous.get("messageId"),
                    "version": version, "article": article_id}
    name = article_id.split("/")[1] + "-" + article_id.split("/")[2] + "-" + version
    filename = name + {"docx": ".docx", "html": ".html", "zip": ".zip"}[kind]
    message_id = send(token, owner, filename, raw)
    store.write(record, json.dumps({
        "status": "sent", "messageId": message_id, "sha256": digest(raw),
        "version": version, "article": article_id,
        "publicationAuthorized": False,
    }, ensure_ascii=False).encode("utf-8"), None)
    return {"status": "sent", "messageId": message_id, "version": version,
            "article": article_id, "publicationAuthorized": False}


def main():
    try:
        article = os.environ.get("ARTICLE", "").strip()
        version = os.environ.get("VERSION", "layout-v2").strip()
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        result = deliver(store, article, version,
                         os.environ.get("TELEGRAM_BOT_TOKEN"),
                         os.environ.get("TELEGRAM_OWNER_ID"))
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        reason = str(exc)
        print(json.dumps({"blocked": reason if isinstance(exc, CoreBlocked)
                          else "unavailable"}, ensure_ascii=False), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
