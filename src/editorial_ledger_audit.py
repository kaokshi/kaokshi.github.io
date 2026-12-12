"""Offline inspection, verified snapshot and restore of a private ledger checkout."""
import argparse
from collections import Counter
from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3

from .editorial_memory import digest
from .editorial_zen_core import Core, CoreBlocked, amount
from .editorial_zen_finance_recovery import audit


def checked_bytes(path):
    # The Git store contains standalone SQLite blobs, never a live WAL database.
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise CoreBlocked("live_database_not_supported")
    raw = path.read_bytes()
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()):
            raise CoreBlocked("ledger_integrity_failed")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"jobs", "stages", "spend", "images", "bounded_uncertain_charges"} <= tables:
            raise CoreBlocked("ledger_schema_invalid")
    return raw


def copy_verified(source, target, expected):
    raw = checked_bytes(source)
    if digest(raw) != expected:
        raise CoreBlocked("ledger_digest_changed")
    # Refuse overwrite even when another process creates the destination concurrently.
    with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if checked_bytes(target) != raw:
        raise CoreBlocked("ledger_copy_failed")


def compare(core, root, statement):
    """Match normalized final RUB entries to immutable receipts. Never book a charge."""
    if not isinstance(statement, list) or not all(
            isinstance(row, dict) and isinstance(row.get("generationId"), str)
            and row["generationId"].strip() for row in statement):
        raise CoreBlocked("invalid_provider_statement")
    entries = {row["generationId"]: row for row in statement}
    if len(entries) != len(statement):
        raise CoreBlocked("duplicate_provider_entry")
    receipts = {}
    for path in (root / "articles").glob("*/requests/*.generation.json"):
        rec = json.loads(path.read_bytes())
        key = rec.get("operation")
        if not isinstance(key, str) or "/" not in key:
            raise CoreBlocked("invalid_generation_receipt")
        article, stage = key.rsplit("/", 1)
        if (rec.get("schema") != "zen-core/provider-generation-v1"
                or path != root / "articles" / digest(article) / "requests" / (stage + ".generation.json")
                or not isinstance(rec.get("generationId"), str) or not rec["generationId"].strip()):
            raise CoreBlocked("invalid_generation_receipt")
        receipts[key] = rec
    counts = Counter(rec["generationId"] for rec in receipts.values())
    report = audit(core)
    for item in report["pending"]:
        rec = receipts.get(item["operation"])
        if not rec:
            item["match"] = "missing_receipt"
            continue
        key = rec["generationId"]
        row = entries.get(key)
        if counts[key] != 1:
            item["match"] = "ambiguous_receipt"
        elif not row:
            item["match"] = "missing_statement_entry"
        elif (row.get("provider") != "RouterAI" or row.get("currency") != "RUB"
              or row.get("billingFinal") is not True or not rec.get("model")
              or row.get("model") != rec["model"]):
            item["match"] = "unverified_statement_entry"
        else:
            cost = amount(row.get("actualRub"))
            item["match"] = "over_reservation" if cost > amount(item["reservedRub"]) else "matched_for_review"
            item["statementRub"] = str(cost)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--statement", type=Path)
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--copy-to", type=Path)
    parser.add_argument("--expected-sha256")
    args = parser.parse_args()
    raw = checked_bytes(args.ledger)
    if bool(args.copy_to) != bool(args.expected_sha256):
        parser.error("--copy-to and --expected-sha256 must be used together")
    if args.copy_to:
        if digest(raw) != args.expected_sha256:
            raise CoreBlocked("ledger_digest_changed")
        copy_verified(args.ledger, args.copy_to, args.expected_sha256)
    statement = json.loads(args.statement.read_bytes(), parse_float=Decimal) if args.statement else []
    core = Core(":memory:", checkpoint=raw)
    with closing(core.db):
        report = compare(core, args.ledger.parent, statement)
    if not args.details:
        report = {"entries": report["entries"], "articles": len(report["articleCosts"]),
                  "matches": Counter(item["match"] for item in report["pending"]),
                  "reservedPendingRub": str(sum(amount(i["reservedRub"]) for i in report["pending"]))}
    print(json.dumps({"sha256": digest(raw), "report": report}))


if __name__ == "__main__":
    main()
