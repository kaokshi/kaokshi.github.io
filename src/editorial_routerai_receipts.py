"""Pure checks for stored RouterAI answers and optional generation headers."""
from decimal import Decimal
import hashlib
import json
import re


SCHEMA = "zen-core/routerai-reply-v1"


def reply_proof(operation, model, fingerprint, answer, identifier):
    """Correlate the full saved answer with its operation, input and receipt.

    This detects inconsistent restores; it is not a provider signature.
    Decimal values are persisted as strings by the existing checkpoint encoder.
    """
    raw = json.dumps([SCHEMA, operation, model, fingerprint, answer, identifier],
                     sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return {"schema": SCHEMA, "requestModel": model, "replySha256": hashlib.sha256(raw.encode()).hexdigest()}


def decode_evidence(raw, *, parse_float=float):
    """One interpretation of every field, including nested usage and generation IDs."""
    def unique_fields(pairs):
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("duplicate_field")
        return record

    return json.loads(raw, object_pairs_hook=unique_fields, parse_float=parse_float)


def recorded_cost(raw, usage):
    """Read old JSON numeric costs without changing the reply used for its digest.

    Current replies store exact decimals as strings. Only legacy decimal
    literals need another decode. Callers still enforce their own billing gates.
    """
    cost = usage.get("cost") if isinstance(usage, dict) else None
    if raw is not None and isinstance(cost, float):
        try:
            return decode_evidence(raw, parse_float=Decimal)["answer"]["usage"]["cost"]
        except (ValueError, TypeError, KeyError, RecursionError, ArithmeticError):
            return None
    return cost


def verified_reply(record, receipt, operation, model, fingerprint):
    """Require matching evidence before accounting or accepting image bytes."""
    if (not isinstance(record, dict) or not isinstance(record.get("answer"), dict)
            or not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
            or record.get("fingerprint") != fingerprint or "provider" in record):
        return False
    # A worker recovering an account hold knows the operation, not the
    # reconstructed prompt. The normal executor additionally checks its pin.
    if "schema" in record:
        pinned = record.get("requestModel")
        if not isinstance(pinned, str) or not pinned or (model is not None and model != pinned):
            return False
        model = pinned
    identifier = None
    if receipt is not None:
        try:
            generation = decode_evidence(receipt)
        except (ValueError, TypeError, RecursionError):
            return False
        if not isinstance(generation, dict):
            return False
        identifier = generation.get("generationId")
        if (generation.get("schema") != "zen-core/provider-generation-v1"
                or generation.get("operation") != operation
                or not isinstance(generation.get("model"), str) or not generation["model"]
                or (model is not None and generation["model"] != model)
                or generation.get("fingerprint") != fingerprint or not isinstance(identifier, str)
                or not re.fullmatch(r"rai-[A-Za-z0-9_-]{1,180}", identifier)):
            return False
    if "schema" not in record:
        # Both historical writers predate the digest. Headers were optional.
        return set(record) <= {"fingerprint", "answer", "transport_seconds"}
    if record["schema"] != SCHEMA:
        return False
    expected = reply_proof(operation, model, fingerprint, record["answer"], identifier)
    return record.get("replySha256") == expected["replySha256"]
