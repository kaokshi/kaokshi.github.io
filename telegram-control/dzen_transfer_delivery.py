"""Deliver a verified Dzen transfer ZIP to the owner; never publish."""
import json
import os
from pathlib import Path
import re
import sys
from time import time
import io
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from document_delivery import send_document
from src.editorial_dzen_transfer import transfer_zip, single_article_html
from src.editorial_memory import digest, json_bytes
from src.editorial_zen_cloud import CloudCore, GitHubStore, Conflict
from src.editorial_zen_core import (STAGES, CoreBlocked, MAX_ARTICLES_PER_ORDER)

REQUEST = "dzen-transfer/request.json"
VERSION = "transfer-v3"
SINGLE_REQUEST = "single-article/request.json"
SINGLE_VERSION = "article-v4"


def deliver_transfer_documents(store, articles, job, token, owner, *, send=send_document, single_file=False):
    if (not re.fullmatch(r"agent:[a-f0-9-]{36}", job or "")
            or not re.fullmatch(r"[1-9][0-9]{0,15}", owner or "")
            or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or "")):
        raise CoreBlocked("dzen_transfer_delivery_configuration_invalid")
    counts = {"sent": 0, "unconfirmed": 0, "alreadySent": 0}
    for article in articles:
        match = re.fullmatch(re.escape(job) + r"/(cinema|legends|science)/([1-9])", article["id"])
        if not match or [(s["id"], s["status"]) for s in article["stages"]] != [(s, "passed") for s in STAGES]:
            continue
        prefix = "articles/" + digest(article["id"]) + "/delivery/"
        version = SINGLE_VERSION if single_file else VERSION
        dest = prefix + version + "/"
        existing, _ = store.read(dest+"telegram.json")
        if existing is not None:
            counts["alreadySent" if json.loads(existing).get("status") == "sent" else "unconfirmed"] += 1
            continue
        word, _ = store.read(prefix+"article.docx")
        raw, _ = store.read(prefix+"manifest.json")
        manifest = json.loads(raw or b"{}")
        if (not word or manifest.get("article") != article["id"] or manifest.get("sha256") != digest(word)
                or manifest.get("publication_authorized") is not False or manifest.get("images") not in (7, 8)):
            raise CoreBlocked("dzen_transfer_source_not_verified")
        package = (single_article_html(word, manifest["images"], channel=match[1]) if single_file
                   else transfer_zip(word, manifest["images"], channel=match[1]))
        store.immutable(dest+("article.html" if single_file else "dzen-transfer.zip"), package)
        store.immutable(dest+"manifest.json", json_bytes({"article": article["id"],
            "sha256": digest(package), "source_docx_sha256": digest(word), "images": manifest["images"],
            "live_dzen_verified": False, "publication_authorized": False}))
        claim = {"status": "sending", "sha256": digest(package)}
        try:
            store.write(dest+"telegram.json", json_bytes(claim), None)
        except Conflict:
            counts["unconfirmed"] += 1
            continue
        _, revision = store.read(dest+"telegram.json")
        try:
            filename = f"{match[1]}-{match[2]}-article-v4.html" if single_file else f"{match[1]}-{match[2]}-dzen-v3.zip"
            mid = send(token, owner, filename, package)
        except (OSError, ValueError, CoreBlocked):
            counts["unconfirmed"] += 1
            continue
        store.write(dest+"telegram.json", json_bytes({**claim, "status": "sent", "message_id": mid}), revision)
        counts["sent"] += 1
    return counts


def deliver_single_articles(store, articles, job, token, owner, *, send=send_document):
    return deliver_transfer_documents(store, articles, job, token, owner, send=send, single_file=True)


def main():
    try:
        store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
        raw, _ = store.read(SINGLE_REQUEST)
        if raw is None:
            print("DZEN_TRANSFER_IDLE")
            return 0
        row = json.loads(raw)
        now = int(time()*1000)
        if (set(row) != {"schema", "jobId", "confirm", "issuedAt", "expiresAt"}
                or row["schema"] != "zen-core/dzen-single-article-v1" or row["confirm"] is not True
                or not re.fullmatch(r"agent:[a-f0-9-]{36}", row["jobId"])
                or type(row["issuedAt"]) is not int or type(row["expiresAt"]) is not int
                or not 0 < row["expiresAt"]-row["issuedAt"] <= 3600000
                or not row["issuedAt"]-30000 <= now <= row["expiresAt"]):
            raise CoreBlocked("dzen_transfer_request_invalid")
        articles = CloudCore(store).access(lambda c: next((j["articles"] for j in c.snapshot()["jobs"]
                                                          if j["id"] == row["jobId"]), []))
        if not 1 <= len(articles) <= MAX_ARTICLES_PER_ORDER or any(
                [(s["id"], s["status"]) for s in a["stages"]] != [(s, "passed") for s in STAGES]
                for a in articles):
            raise CoreBlocked("dzen_transfer_job_not_ready")
        result = deliver_single_articles(store, articles, row["jobId"],
            os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_OWNER_ID"))
        print(json.dumps({**result, "publicationAuthorized": False, "liveDzenVerified": False}), flush=True)
        return int(result["unconfirmed"] != 0)
    except Exception as exc:
        reason = str(exc)
        print("DZEN_TRANSFER_BLOCKED_" + (reason if isinstance(exc, (CoreBlocked, ValueError))
              and re.fullmatch(r"[a-z0-9_]{1,100}", reason) else "unavailable"), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
