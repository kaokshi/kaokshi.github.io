"""Bounded same-view evidence for new v3 science orders. No network or billing."""
import re
from decimal import Decimal

from .editorial_channels import SCIENCE_CHANNELS
from .editorial_length import active_policy
from .editorial_memory import json_bytes
from .editorial_plan_contract import checkpoint_record, has_request_marker
from .editorial_review import WRITER_EXCERPT, citable_evidence
from .editorial_zen_core import CoreBlocked

KEY = "inputs/science-evidence-windows.json"
POLICY = json_bytes({"schema": "zen-core/science-evidence-windows-v1"})
MARS = "https://science.nasa.gov/mars/facts/"
SEASONS = "https://science.nasa.gov/helio-and-you-seasons-on-earth-mars-and-beyond/"
CLOCK = "https://www.giss.nasa.gov/tools/mars24/help/notes.html"
# Same fixed URLs and same deterministic algorithm on every replay.
_MARS_PROFILE = (MARS, SEASONS, CLOCK)
# Independently searchable wording from the two specialist NASA pages, not the
# numerical error in the broad overview. Human review is required on drift.
_TARGET = {
    MARS: ("iron minerals in the martian dirt", "with a radius of", "from an average distance of"),
    SEASONS: ("194 sols", "142 sols", "very similar axial tilt", "traps very little heat"),
    CLOCK: ("668.5921 sol", "24 hours 39 minutes", "orbital eccentricity"),
}
# Require entity, orientation and units, not only coincidentally similar digits.
_QUALIFIED = {
    "194 sols": r"\bnorthern spring is (?:about )?194 sols\b.*?\bnorthern (?:fall|autumn) (?:is )?(?:only )?(?:about )?142 sols\b",
    "142 sols": r"\bnorthern spring is (?:about )?194 sols\b.*?\bnorthern (?:fall|autumn) (?:is )?(?:only )?(?:about )?142 sols\b",
    "668.5921 sol": r"\bmars tropical year\b.*?\b668\.5921 sols?\b",
    "24 hours 39 minutes": r"\bmars solar day\b.*?\b24 hours 39 minutes\b",
}
_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")
_SEP = "\n[…]\n"


def pinned(cp, channel, *, create=False):
    if cp is None or channel not in SCIENCE_CHANNELS or active_policy() != "v3":
        return False
    saved = cp.read(KEY)
    raw = cp.read("inputs/history.json")
    history = checkpoint_record(raw, "history_snapshot_invalid") if isinstance(raw, bytes) else None
    if history is not None and (saved is not None or "scienceEvidencePolicy" in history):
        if type(history.get("scienceEvidencePolicy")) is not int or history["scienceEvidencePolicy"] != 1:
            raise CoreBlocked("science_source_contract_invalid")
        if saved is None:
            raise CoreBlocked("science_source_contract_missing")
    if saved is not None:
        if saved != POLICY:
            raise CoreBlocked("science_source_contract_invalid")
        return True
    if not create or cp.next_stage != "plan" or has_request_marker(cp):
        return False
    cp.save(KEY, POLICY)
    return True


def bind_sources(row):
    """Replace only this legacy pair, before a fresh plan's immutable history."""
    if row["sources"] != [MARS, "https://science.nasa.gov/earth/facts/"]:
        return row
    return {**row, "sources": list(_MARS_PROFILE)}


def is_profile(records):
    return bool(isinstance(records, (list, tuple)) and all(isinstance(r, dict) for r in records)
                and tuple(r.get("url") for r in records) == _MARS_PROFILE)


def views(records):
    """Keep provenance/ordinal and max budget, prefer complete source sentences.

    The mark between non-contiguous spans is not source text. Fact checking still
    receives distinct records and checks each quote against the captured view.
    """
    if not is_profile(records):
        raise CoreBlocked("science_source_context_scope_invalid")
    result = []
    for row in records:
        text = row.get("text")
        if row.get("status") != "accessible" or not isinstance(text, str) or not text.strip():
            raise CoreBlocked("science_source_context_missing")
        terms = _TARGET[row["url"]]
        spans = [s for s in _BREAK.split(text) if s.strip()]
        if row["url"] == MARS:
            # This overview disagrees with the specialist clock reference. Do
            # not show either a conflicting time claim or its partial clause.
            spans = [s for s in spans if not re.search(r"\b(?:sols?|rotation|hours?|orbital period)\b", s, re.I)]
        selected = set()
        for term in terms:
            index = next((i for i, s in enumerate(spans) if term in s.casefold()
                          and (term not in _QUALIFIED or re.search(_QUALIFIED[term], s, re.I))
                          and not re.search(r"[?？！]|\b(?:myth|incorrect|wrong|refuted|not|never)\b", s, re.I)), None)
            if index is None:
                raise CoreBlocked("science_source_context_missing")
            selected.add(index)
        def render(ids):
            return _SEP.join(spans[i] for i in sorted(ids))

        if len(render(selected)) > WRITER_EXCERPT:
            raise CoreBlocked("science_source_context_too_large")
        for i in sorted({i + d for i in selected for d in (-1, 1)}):
            if 0 <= i < len(spans) and len(render(selected | {i})) <= WRITER_EXCERPT:
                selected.add(i)
        view = render(selected)
        result.append({**row, "text": view})
    return result

# A decimal comma and a thousands separator are not interchangeable. Accept a
# grouped km integer only when an explicitly paired mi/km measurement, identity,
# and quantity all agree. Never merge distant digits, round, or convert units.
_EN_N = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[0-9]{1,8})"
_RU_N = r"(?:[1-9][0-9]{0,2}(?:[ \u00a0\u202f\u2009][0-9]{3})+|[0-9]{1,8})"
_RU = re.compile(r"радиус марса (?:составляет|равен)"
                 rf" (?P<num>{_RU_N}) (?:километра(?:м)?|километров|км)", re.I)
_RADIUS = re.compile(r"With a radius of (?P<mi>" + _EN_N + r") miles \((?P<km>" + _EN_N
                     + r") kilometers\), Mars is about half the size of Earth\.", re.I)


def _localized(claim, item, records):
    match = _RU.fullmatch(claim.rstrip("."))
    if not match or not isinstance(item, dict):
        return None
    source = item.get("source")
    q = item.get("quote")
    if (not isinstance(source, str) or not re.fullmatch(r"S[1-3]", source)
            or not isinstance(q, str) or not 18 <= len(q) <= 500):
        return False
    i = int(source[1:]) - 1
    if i >= len(records):
        return False
    row = records[i]
    if row.get("status") != "accessible" or row.get("url") != MARS or not isinstance(row.get("text"), str):
        return False
    # The country-specific English grouping is explicit. Check the paired
    # miles too, including precision of the published rounded conversion.
    for sentence in _BREAK.split(row["text"].replace(_SEP, "\n")):
        sentence = sentence.strip().removeprefix("Size and Distance ")
        m = _RADIUS.fullmatch(sentence)
        if (m is None or q not in sentence or not q.startswith(m[0].split("), ")[0] + ")")
                or row["text"].count(sentence) != 1):
            continue
        mi, km = (Decimal(m[k].replace(",", "")) for k in ("mi", "km"))
        if abs(mi * Decimal("1.609344") - km) <= Decimal("1.305") and km == Decimal("".join(match["num"].split())):
            return True
    return False


def fact_review(base, text, audit, records):
    verified, issues = base(text, audit, records)
    verified, issues = list(verified), list(issues)
    claims = audit.get("claims")
    if not isinstance(claims, list):
        return verified, issues
    for row in claims:
        if not isinstance(row, dict) or not isinstance(row.get("claim"), str):
            continue
        claim = row["claim"].strip()
        if not claim or claim not in text:
            continue
        ok = _localized(claim, row, records)
        if ok is None:
            continue
        bad = "unsupported_claim: " + claim
        if not ok or row.get("verdict") != "supported":
            if bad not in issues:
                issues.append(bad)
            verified = [x for x in verified if x["claim"] != claim]
            continue
        # Do not let a valid fragment validate extra claims in the same sentence.
        # No questions, quoted/negated/counterfactual or truncated clauses.
        if (not any(line.strip() in (claim, claim + ".") for line in _BREAK.split(text))
                or sum(isinstance(x, dict) and str(x.get("claim", "")).strip() == claim for x in audit["claims"]) != 1):
            continue
        evidence = records[int(row["source"][1:]) - 1]
        if len(claim) <= 10 or not citable_evidence(evidence):
            continue
        goodrow = {"claim": claim, "source": evidence["url"], "quote": row["quote"]}
        if bad in issues:
            issues.remove(bad)
        if goodrow not in verified:
            verified.append(goodrow)
        # Clear a numeric finding only for this exact stand-alone sentence.
        for sentence in _BREAK.split(text):
            if sentence.strip().rstrip(".") == claim.rstrip("."):
                finding = "unsupported_numeric_claim: " + sentence.strip()[:240]
                if finding in issues:
                    issues.remove(finding)
    return verified, issues
