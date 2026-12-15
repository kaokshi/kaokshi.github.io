"""Offline v10 overlay for one relation; not an approved checker or order route.

Input records are the exact visible source excerpts, not a way to fetch or
verify provenance. The preview can only narrow existing v10 evidence. A hold
is an unverified claim, never a proof that the science is false. No verdict
here is an authorization to write, resume, package or release anything.
"""
import re
from typing import NamedTuple

from .editorial_review import WRITER_EXCERPT, citable_evidence, preview_distance_evidence_v10


PROFILE = "lunar-tide-literal-v1"
_DUNNO = "unsupported_lunar_tide_scope"
_NEEDS_CLAIM = "missing_lunar_tide_claim"
_NO_QUOTE = "lunar_tide_quote_not_literal"
_NOT_LINKED = "lunar_tide_quote_not_linked"
_SPLIT = re.compile(r"(?:[.!?！？…]+[”»\"’)]*(?=\s|$)|\n+)")
_MOON = re.compile(r"\b(?:лун(?:а|ы|е|у|ой|ою)|лунн[а-яё]+)\b", re.I)
_TIDES = re.compile(r"\b(?:прилив(?:а|у|е|ом|ы|ов|ам|ами|ах)?|приливн[а-яё]+)\b", re.I)
_RELATION = re.compile(r"\b(?:влия[а-яё]*|воздейств[а-яё]*|вызыв[а-яё]*|вызва[а-яё]*|"
                       r"порожда[а-яё]*|обусловл[а-яё]*|созда[а-яё]*|привод[а-яё]*|возника[а-яё]*|"
                       r"связан[а-яё]*|причин[а-яё]*|коррел[а-яё]*|управля[а-яё]*|"
                       r"определя[а-яё]*|завис[а-яё]*)\b", re.I)
# Deliberately allow only a bounded noun-phrase + predicate + object. Tokens
# such as "only", "always", modal or reversing words do not silently disappear.
_RU_TIDE = r"(?:(?:океанские|морские) )?приливы"
_RU_MOON = r"(?:луна|(?:тяготение|притяжение|гравитация) луны|лунное (?:тяготение|притяжение)|лунная гравитация)"
_RU_GEN = r"(?:(?:гравитационным )?притяжением луны|тяготением луны|лунным (?:тяготением|притяжением))"
_RU_BODY = (
    rf"(?:{_RU_MOON} (?:влияет на|воздействует на|вызывает|порождает|создаёт|создает|обусловливает) {_RU_TIDE}|"
    rf"{_RU_TIDE} (?:вызваны|обусловлены) {_RU_GEN}|{_RU_TIDE} возникают из-за (?:притяжения|тяготения) луны)"
)
_RU_CAUSE = re.compile(rf"(?P<body>{_RU_BODY})(?: (?P<place>у берегов|в океане|на земле))?")
_EN_TIDE = r"(?:(?:ocean|oceanic) )?tides"
_EN_MOON_GRAVITY = r"(?:the )?moon['’]s (?:gravity|gravitational pull)"
_EN_PULL = r"(?:the )?gravitational pull of (?:the )?moon"
_EN_CAUSE = re.compile(
    rf"(?:{_EN_MOON_GRAVITY} (?P<verb>drives|causes|affects) {_EN_TIDE}|"
    rf"{_EN_TIDE} are (?:driven|caused) by {_EN_PULL}(?: and (?:the )?sun)?)"
    r"(?: (?P<place>on earth|along the coast|in the ocean))?"
)
_RETRACTION = re.compile(
    r"^(?:(?:however|однако|но),? )?(?:this|that|it|the (?:claim|statement|assertion|explanation|hypothesis)|"
    r"эта (?:гипотеза|версия)|это|данное утверждение)\b[^.!?]{0,80}"
    r"\b(?:(?:not|never) (?:true|correct|established|confirmed|supported|shown|proved)|"
    r"false|untrue|unsupported|wrong|refuted|debunked|disproved|a myth|a mistake|"
    r"неверн[а-яё]*|ложн[а-яё]*|опровергн[а-яё]*|не подтвержд[а-яё]*)\b"
)
_NON_ASSERTIVE_HEADING = re.compile(
    r"^(?:myth|misconception|hypothesis|false|disputed|the claim is disputed|"
    r"миф|заблуждение|гипотеза|опровержение)\b"
)
_AFFIRMATIVE = (".", "!", "！")
_PLACE = {"у берегов": "along the coast", "в океане": "in the ocean", "на земле": "on earth"}
# Allow safe contextual prefixes for a different myth, not arbitrary text
# before or after a match. Keep the full relation inside the actual quote.
_EN_PREFIX = re.compile(r"^(?:(?:contrary to (?:a |the )?(?:common |popular )?myth(?: about wind)?|in fact), |"
                        r"it is not (?:the )?wind but )")
_EN_SUFFIX = re.compile(r", not (?:the )?wind$")


class ClaimPreview(NamedTuple):
    status: str
    verified: tuple
    findings: tuple

    executable = False
    publication_authorized = False


def _utterances(text):
    """Yield visible spans with punctuation; a line break is not a full stop."""
    start = 0
    for hit in _SPLIT.finditer(text):
        stop = hit.end() if not hit[0].isspace() else hit.start()
        if text[start:stop].strip():
            yield text[start:stop], hit[0]
        start = hit.end()
    if text[start:].strip():
        yield text[start:], ""


def _text(value):
    return " ".join(value.split())


def _source_asserts(sentence):
    sentence = _text(sentence).casefold().rstrip(".!！").strip()
    sentence = _EN_SUFFIX.sub("", _EN_PREFIX.sub("", sentence))
    return _EN_CAUSE.fullmatch(sentence)


def _literal(quote, source):
    return bool(re.search(r"(?<!\w)" + re.escape(quote) + r"(?!\w)", _text(source)))


def _context_uncertain(utterances, i):
    # When a heading or nearby paragraph withdraws a claim, keep the match
    # uncertain. Do not propagate a myth heading through an entire document.
    if i and utterances[i - 1][1].isspace():
        if _NON_ASSERTIVE_HEADING.search(_text(utterances[i - 1][0]).casefold()):
            return True
    return any(_RETRACTION.search(_text(sentence).casefold()) for sentence, _ in utterances[i + 1:i + 3])


def _linked(quote, source, claim):
    # A true-looking fragment inside a question, quotation, conditional,
    # refutation or incomplete end-of-window is not an affirmative assertion.
    support = _source_asserts(quote)
    if not support:
        return False
    utterances = list(_utterances(source))
    # Also inspect occurrences that differ only by a clipped terminal mark:
    # selecting a period must not hide a second mention that is a refutation.
    phrase = quote.rstrip(".!！").strip().casefold()
    occurrences = [i for i, (sentence, _) in enumerate(utterances) if _literal(phrase, sentence.casefold())]
    for i in occurrences:
        sentence, ending = utterances[i]
        if ending not in _AFFIRMATIVE or not _source_asserts(sentence) or _context_uncertain(utterances, i):
            return False
    if support["verb"] == "affects" and not any(
            term in claim["body"] for term in (" влияет на ", " воздействует на ")):
        return False  # an influence is not an assertion that it causes the phenomenon
    return bool(occurrences) and (claim["place"] is None or support["place"] == _PLACE[claim["place"]])


def _oversized(row):
    if type(row) is not dict:
        return False  # v10 retains its normal finding for a malformed audit row
    parts = row.get("quote")
    parts = parts[:3] if type(parts) is list else (parts,)
    return any(type(part) is str and len(part) > WRITER_EXCERPT for part in (row.get("claim"), *parts))


def preview_science_claims(text, audit, *, visible_records, profile):
    """Require an explicit profile and the already visible source text in S1…S5 order.

    This only addresses Lunar gravity → ocean tides, with a small bilingual
    grammar. Do not treat unknown translations, polarity, adjacent refutations,
    or other scientific propositions as established by this prototype.
    """
    if profile != PROFILE:
        raise ValueError("science_claim_preview_profile_unknown")
    if (type(text) is not str or len(text) > 24_000 or type(audit) is not dict
            or type(visible_records) not in (tuple, list) or not 1 <= len(visible_records) <= 5):
        return ClaimPreview("held", (), ("science_claim_preview_input_invalid",))
    # Do not let a caller provide unseen suffixes as evidence. Inaccessible
    # entries keep their position; never shift an S-number or borrow from S2.
    if any(type(r) is not dict or (type(r.get("text")) is str and len(r["text"]) > WRITER_EXCERPT)
           for r in visible_records):
        return ClaimPreview("held", (), ("science_claim_preview_visible_window_invalid",))
    claims = audit.get("claims")
    if type(claims) is list and (len(claims) > 80 or any(_oversized(row) for row in claims)):
        return ClaimPreview("held", (), ("science_claim_preview_input_invalid",))
    try:
        vetted, v10_findings = preview_distance_evidence_v10(text, audit, visible_records)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, RecursionError):
        return ClaimPreview("held", (), ("science_claim_preview_input_invalid",))

    findings = list(v10_findings)
    utterances = list(_utterances(text))
    relevant = [(i, s.strip(), end) for i, (s, end) in enumerate(utterances)
                if _MOON.search(s) and _TIDES.search(s) and _RELATION.search(s)]
    if not relevant:
        return ClaimPreview("held" if findings else "not_assessed", (), tuple(findings))

    accepted = []
    for i, sentence, ending in relevant:
        # Bind the full assertion. Only omit terminal punctuation, not a clause
        # or a negation. A question or a cut after a multiline clause is held.
        literal_claim = sentence.rstrip(".!！").strip()
        claim = _RU_CAUSE.fullmatch(_text(literal_claim).casefold())
        complete = ending in _AFFIRMATIVE or not ending and text.strip() == sentence
        if not claim or not complete or _context_uncertain(utterances, i):
            findings.append(f"{_DUNNO}: {sentence[:240]}")
            continue
        rows = [r for r in (claims if type(claims) is list else ())
                if type(r) is dict and r.get("claim") in (sentence, literal_claim)]
        if not rows:
            findings.append(f"{_NEEDS_CLAIM}: {sentence[:240]}")
            continue
        for row in rows:
            index = re.fullmatch(r"S([1-5])", row["source"]) if type(row.get("source")) is str else None
            source = visible_records[int(index[1]) - 1] if index and int(index[1]) <= len(visible_records) else {}
            if not citable_evidence(source):
                findings.append(f"{_NO_QUOTE}: {sentence[:240]}")
                continue
            quote = row.get("quote")
            if type(quote) is list and len(quote) == 1:
                quote = quote[0]
            if type(quote) is list:
                rendered = " … ".join(item.strip() for item in quote if type(item) is str)
            elif type(quote) is str:
                rendered = quote.strip()
            else:
                continue
            key = {"claim": row["claim"], "source": source.get("url"), "quote": rendered}
            literal = _text(quote) if type(quote) is str else ""
            if not literal or not _literal(literal, source["text"]):
                findings.append(f"{_NO_QUOTE}: {sentence[:240]}")
            elif not _linked(literal, source["text"], claim):
                findings.append(f"{_NOT_LINKED}: {sentence[:240]}")
            elif key in vetted:
                accepted.append(key)
            # Never repair a failed v10 row or relax its requirements.

    # Do not advertise a v10 row about a different proposition as a
    # confirmation by this intentionally narrow relation profile.
    return ClaimPreview("held" if findings or not accepted else "confirmed_relation",
                        tuple(accepted), tuple(findings))
