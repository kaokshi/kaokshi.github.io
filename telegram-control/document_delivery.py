"""Deliver verified private packages to the configured owner for one explicit job."""
import json
import re
from urllib.request import Request
from uuid import uuid4

from src.editorial_memory import digest
from src.editorial_zen_cloud import Conflict, StorageUnavailable
from src.editorial_zen_core import CoreBlocked, STAGES
from src.editorial_zen_transport import bridge_opener


def send_document(token, owner, filename, data):
    boundary = uuid4().hex
    mime = ("text/html" if filename.endswith(".html") else "application/zip" if filename.endswith(".zip")
            else "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{owner}\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\n'
            f'Content-Type: {mime}\r\n\r\n').encode()
    body += data + f"\r\n--{boundary}--\r\n".encode()
    request = Request(f"https://api.telegram.org/bot{token}/sendDocument", data=body, method="POST",
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with bridge_opener().open(request, timeout=45) as response:
        result = json.loads(response.read(100_001))
    message = result.get("result") if isinstance(result, dict) else None
    if (not isinstance(message, dict) or result.get("ok") is not True
            or not isinstance(message.get("chat"), dict) or message["chat"].get("id") != int(owner)
            or type(message.get("message_id")) is not int or message["message_id"] <= 0):
        raise CoreBlocked("telegram_document_receipt_invalid")
    return message["message_id"]


def deliver_documents(store, articles, job, token, owner, *, send=send_document):
    if (not re.fullmatch(r"agent:[a-f0-9-]{36}", job or "")
            or not re.fullmatch(r"[1-9][0-9]{0,15}", owner or "")
            or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token or "")):
        raise CoreBlocked("telegram_document_delivery_configuration_invalid")
    counts = {"sent": 0, "unconfirmed": 0}
    for article in articles:
        match = re.fullmatch(re.escape(job) + r"/(cinema|legends|science)/([1-9])", article["id"])
        if not match or [(row["id"], row["status"]) for row in article["stages"]] != [
                (stage, "passed") for stage in STAGES]:
            continue
        prefix = "articles/" + digest(article["id"]) + "/delivery/"
        marker = prefix + "telegram.json"
        recorded, _ = store.read(marker)
        if recorded is not None:
            counts["unconfirmed"] += json.loads(recorded).get("status") != "sent"
            continue
        raw, _ = store.read(prefix + "article.docx")
        manifest, _ = store.read(prefix + "manifest.json")
        receipt = json.loads(manifest) if manifest else {}
        if (not raw or receipt.get("sha256") != digest(raw) or receipt.get("article") != article["id"]
                or receipt.get("publication_authorized") is not False or receipt.get("images") not in (7, 8)):
            raise CoreBlocked("telegram_document_manifest_invalid")
        name = f"{match[1]}-{match[2]}.docx"
        confirmed = send_once(store, marker, token, owner, name, raw, send)
        counts["sent" if confirmed else "unconfirmed"] += 1
    return counts


def send_once(store, marker, token, owner, filename, data, send):
    """Claim before transport. Only the receipt write may be retried."""
    claim = {"status": "sending", "sha256": digest(data), "claim_id": uuid4().hex}
    encoded = json.dumps(claim).encode()
    try:
        revision = store.write(marker, encoded, None)
        if revision is None:  # Older store adapters have no write receipt.
            current, revision = store.read(marker)
            if current != encoded or not revision:
                return False
    except Conflict:
        return False
    except StorageUnavailable:
        # Only this invocation knows its fresh claim ID. A competing claim cannot be adopted.
        try:
            current, revision = store.read(marker)
        except StorageUnavailable:
            return False
        if current != encoded or not revision:
            return False
    try:
        message_id = send(token, owner, filename, data)
    except (OSError, ValueError, CoreBlocked):
        return False
    if type(message_id) is not int or message_id <= 0:
        return False
    receipt = json.dumps({**claim, "status": "sent", "message_id": message_id}).encode()
    for _ in range(2):
        try:
            store.write(marker, receipt, revision)
            return True
        except (Conflict, StorageUnavailable):
            try:
                current, version = store.read(marker)
            except StorageUnavailable:
                return False
            if current == receipt:
                return True
            if current != encoded or version != revision:
                return False
    return False
