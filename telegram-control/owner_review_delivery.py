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
from delivery_evidence import ARTICLE, UNCONFIRMED, VERSIONS, package_for, prior_message
from src.editorial_memory import digest
from src.editorial_zen_cloud import GitHubStore, StorageUnavailable
from src.editorial_zen_core import CoreBlocked


def deliver(store, article_id, version, token, owner, *, send=send_document):
    """A claim must be durable before transport; only receipt writes may retry."""
    if (not re.fullmatch(r"[1-9][0-9]{0,15}", owner or "")
            or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or "")):
        raise CoreBlocked("owner_review_configuration_invalid")
    raw, kind = package_for(store, article_id, version)
    prefix = "articles/" + digest(article_id) + "/delivery/"
    marker = prefix + version + "/telegram.json"
    result = {"version": version, "article": article_id, "publicationAuthorized": False}
    message = prior_message(store, article_id, version, verified=raw)
    if message is not None:
        return {**result, "status": "alreadySent", "messageId": message}

    channel, number = ARTICLE.fullmatch(article_id).groups()
    filename = f"{channel}-{number}-{version}.{kind}"
    try:
        if not send_once(store, marker, token, owner, filename, raw, send):
            raise CoreBlocked(UNCONFIRMED)
        message = prior_message(store, article_id, version, verified=raw)
        if message is None:
            raise CoreBlocked(UNCONFIRMED)
    except StorageUnavailable:
        raise CoreBlocked(UNCONFIRMED) from None
    return {**result, "status": "sent", "messageId": message}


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
