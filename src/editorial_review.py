"""Immutable article versions, source evidence, and checks on canonical visible text."""
from collections import Counter
from decimal import Decimal
from functools import lru_cache
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import urlsplit
from threading import Lock

from .editorial_ai_check import measure_text, threshold_review
from .editorial_length import active_policy, check_length, limits
from .editorial_language_tool import serialize_match
from .editorial_memory import digest
from .editorial_no_repeat import normalize, words
from .editorial_http import Blocked, ProviderError, check_url, request
from .editorial_quality import text_style
from .editorial_channels import LEGENDS_CHANNELS
from .editorial_dzen_feed import non_reader_element

HEADING = re.compile(r"\*\*([^*\n]{2,125})\*\*")
CTA = re.compile(
    r"\b(?:подпиш(?:итесь|ись)|подписывай(?:тесь|ся)|подписаться|"
    r"следите за (?:каналом|новыми (?:историями|выпусками|статьями))|"
    r"присоединяйтесь к (?:нашему )?каналу|оформ(?:ите|ить) подписку)\b", re.I)
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def _historical_numbers(text):
    return {token.replace(",", ".") for token in NUMBER.findall(text)}


# Keep model names, dates, age ratings and ranges (PG-13, 2024-2025)
# distinct from a leading negative sign. A spaced dash may just be a bullet.
NEGATIVE_PREFIX = re.compile(r"(?<![\w-])(?:[-–]|−[^\S\r\n]*|(?:минус|minus)[^\S\r\n]+)\Z", re.I)


def _measurements(text):
    for match in NUMBER.finditer(text):
        start = match.start()
        negative = NEGATIVE_PREFIX.search(text, max(0, start - 16), start)
        value = ("-" if negative else "") + match[0].replace(",", ".")
        yield negative.start() if negative else start, match.end(), value


def numbers(text):
    return {value for _, _, value in _measurements(text)}


def _opposite(value):
    return value[1:] if value.startswith("-") else "-" + value


def _measurement_context(text):
    # normalize() discards punctuation. Keep the signed numeric tokens
    # separate so +5 in one field cannot verify -5 in an adjacent field.
    terms, offset = [], 0
    for start, end, value in _measurements(text):
        terms.extend(normalize(text[offset:start]).split())
        terms.append("#" + value)
        offset = end
    terms.extend(normalize(text[offset:]).split())
    return " " + " ".join(terms) + " "


def _signs_supported(excerpt, source):
    cited = numbers(excerpt)
    if not cited:
        return True
    available = numbers(source)
    if not cited <= available:
        return False
    if any(_opposite(value) in available for value in cited):
        return _measurement_context(excerpt) in _measurement_context(source)
    return True


LENGTH_RULE = "Русская статья, 3000–6000 непробельных знаков, ориентир 4300–4900. "
EXCEPTION_RULE = (
    "Только при конкретной необходимости раскрыть материал можно написать 6001–7000 знаков. "
    "В этом случае после статьи добавь одну служебную строку "
    "<!-- length_exception_reason: конкретная причина -->. Строка в текст статьи не входит. "
)
SECTION_REQUIREMENTS = (
    "смысловых разделов с отдельными жирными заголовками **такого вида** "
    "и коротким вступлением перед первым разделом (без заголовка). "
    "Каждый заголовок раздела обязан сопровождаться сразу следующей за ним иллюстрацией; "
    "отдельная лучшая обложка идёт сразу после оглавления и перед вступлением. "
    "При написании текста не вставляй ссылки на изображения или элементы оглавления: "
    "экспортёр добавит их после проверки, без лишних пустых абзацев. "
    "Заголовок всей статьи перед разделами не добавляй. "
    "В исходном тексте абзацы отделяй пустой строкой только для разбора структуры. "
    "Закончи естественным призывом подписаться. "
)
STRUCTURE_RULES = "Строго 6–7 " + SECTION_REQUIREMENTS
ARTICLE_REPLY = "Кроме строки обоснования объёма возвращай только текст статьи."
RULES = LENGTH_RULE + EXCEPTION_RULE + STRUCTURE_RULES + ARTICLE_REPLY
STRICT_RULES = LENGTH_RULE + STRUCTURE_RULES + "Возвращай только текст статьи."

# Owner rule of 2026-11-29 (length policy v2). The v1 strings above must stay
# byte-identical: they are part of saved, already-paid request fingerprints.
LENGTH_RULE_V2 = (
    "Русская статья, 4000–6000 непробельных знаков. Объём определяй глубиной материала: "
    "не сокращай текст до нижней границы и не подгоняй статьи под одинаковый размер; "
    "у разных статей должны различаться объём, ход изложения и наполнение. "
)
EXCEPTION_RULE_V2 = (
    "Только при конкретной необходимости раскрыть материал можно написать 6001–6500 знаков. "
    "В этом случае после статьи добавь одну служебную строку "
    "<!-- length_exception_reason: конкретная причина -->. Строка в текст статьи не входит. "
)


def v3_requirements(*, six_sections=False):
    """Article constraints, independent of the response format requested from a role."""
    structure = "Ровно шесть " + SECTION_REQUIREMENTS if six_sections else STRUCTURE_RULES
    return (LENGTH_RULE_V2.replace("4000–6000", "3000–6000")
            + EXCEPTION_RULE_V2.replace("6001–6500", "6001–7000") + structure)


def rules():
    if active_policy() == "v1":
        return RULES
    if active_policy() == "v3":
        return v3_requirements() + ARTICLE_REPLY
    return LENGTH_RULE_V2 + EXCEPTION_RULE_V2 + STRUCTURE_RULES + ARTICLE_REPLY


def strict_rules():
    # v2 keeps the strict checkpointed path but allows the justified 6001-6500 range.
    return STRICT_RULES if active_policy() == "v1" else rules()


LENGTH_NOTE = re.compile(r"\s*<!--\s*length_exception_reason:[ \t]*([^<>\n]*?)\s*-->\s*\Z")


def parse_article(raw):
    note = LENGTH_NOTE.search(raw)
    reason = None
    if note:
        raw = raw[:note.start()]
        reason = note.group(1).strip() or None
    sections = []
    intro = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        paragraph = []
        for line in block.splitlines():
            heading = HEADING.fullmatch(line.strip())
            if heading:
                if paragraph:
                    (sections[-1]["paragraphs"] if sections else intro).append(" ".join(paragraph))
                    paragraph.clear()
                sections.append({"heading": heading[1].strip(), "paragraphs": []})
            elif line.strip():
                paragraph.append(line.strip())
        if paragraph:
            (sections[-1]["paragraphs"] if sections else intro).append(" ".join(paragraph))
    return {"sections": sections, "intro": intro, "length_exception_reason": reason}


def canonical(article):
    lines = list(article["intro"])
    for section in article["sections"]:
        lines.extend([section["heading"], *section["paragraphs"]])
    return "\n".join(lines)


class ExtractSource(HTMLParser):
    """Read visible source blocks, optionally inside one balanced publisher region."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}

    def __init__(self, *, within=None):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []
        self.hidden = []
        self.within = within
        self.region = []
        self.complete = False

    def handle_starttag(self, tag, attrs):
        if self.complete or tag in self.VOID:
            return
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.append(tag)
            return
        if (tag in {"nav", "footer", "noscript", "header", "svg"}
                or non_reader_element(tag, attrs)
                or (dict(attrs).get("aria-hidden") or "").strip().casefold() == "true"):
            self.hidden.append(tag)
            return
        if self.within is not None:
            if not self.region:
                if self.within(tag, attrs):
                    self.region.append(tag)
                return
            if tag == self.region[-1]:
                self.region.append(tag)
        if tag in {"p", "li", "h1", "h2", "h3", "article"}:
            self.stack.append(tag)
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.complete:
            return
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if self.region and tag == self.region[-1]:
            self.region.pop()
            if not self.region:
                self.complete = True
                return
        if self.stack and tag == self.stack[-1]:
            self.stack.pop()
            self.parts.append(" ")

    def handle_data(self, value):
        if not self.complete and not self.hidden and (self.stack or self.region == ["title"]):
            self.parts.append(value)


def source_reader(domains, *, reuse_pages=False, prior_page=None):
    """One bounded lookup session. Neither refusals nor bytes persist across runs."""
    allowed = tuple(domains)
    stopped = {}

    @lru_cache(maxsize=12 if reuse_pages else 0)
    def read(url):
        # A local rejection (e.g. a bad scheme) is not a refusal by the host.
        check_url(url, allowed)
        host = urlsplit(url).hostname
        if host in stopped:
            raise ProviderError(stopped[host], stop=True)
        if prior_page is not None:
            cached = prior_page(url)
            if isinstance(cached, bytes) and 0 < len(cached) <= 2_500_000:
                return cached
        try:
            return request(url, allowed, timeout=12, limit=2_500_000)
        except ProviderError as exc:
            if exc.stop:
                stopped[host] = str(exc)
            raise

    return read


def sources(urls, domains, *, text_limit=15_000, reader=None):
    records = []
    read = reader if reader is not None else source_reader(domains)
    for url in dict.fromkeys(urls[:5]):
        try:
            if reader is not None:
                check_url(url, domains)
            raw = read(url)
            parser = ExtractSource()
            parser.feed(raw.decode("utf-8", "replace"))
            text = " ".join("".join(parser.parts).split())[:text_limit]
            if len(text) < 400:
                raise ProviderError("source_text_missing")
        except (ProviderError, TypeError, ValueError) as exc:
            records.append({"url": str(url), "status": "unavailable",
                            "reason": str(exc) if isinstance(exc, ProviderError) else type(exc).__name__})
            continue
        records.append({"url": url, "status": "accessible", "body_sha256": digest(raw),
                        "text": text})
    return records


WRITER_SOURCES = 3
WRITER_EXCERPT = 2000
CINEMA_WRITER_EXCERPT = 6000


def excerpt_key(text, limit):
    """Compare only what reaches the author, retaining case, signs and units."""
    return " ".join(text[:limit].split()) if isinstance(text, str) else ""


def distinct_science_bodies(records):
    """Require distinct raw responses *and* distinct passages actually sent.

    Different markup, titles or a suffix outside the writer's window cannot
    corroborate a second copy of the same text. This is not a fact check.
    """
    hashes, excerpts = set(), set()
    for row in records[:WRITER_SOURCES]:
        if not isinstance(row, dict) or row.get("status") != "accessible":
            continue
        sha, text = row.get("body_sha256"), row.get("text")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", sha):
            continue
        excerpt = excerpt_key(text, WRITER_EXCERPT)
        if excerpt:
            hashes.add(sha.lower())
            excerpts.add(excerpt)
    return len(hashes) >= 2 and len(excerpts) >= 2


def source_context(records):
    available = [(i, row) for i, row in enumerate(records, 1) if row["status"] == "accessible"][:WRITER_SOURCES]
    return "\n\n".join(f"S{i} {row['url']}\n{row['text'][:WRITER_EXCERPT]}" for i, row in available)


def quote_found(quote, source, *, legacy=False, signed=True, exact_only=False):
    """A quote is backed by the source when it appears verbatim, or when the model
    lightly paraphrased or stitched it from structured fields (for example a Wikidata
    record): at least 80% of its words and every number it contains are in the source.
    Owner decision 2026-11-29: verbatim-only matching rejected correct cinema facts."""
    numeric = numbers if signed and not legacy else _historical_numbers
    normalized = normalize(quote)
    if legacy:
        if normalized in normalize(source):
            return True
    else:
        if not normalized or not (_signs_supported(quote, source) if signed
                                  else numeric(quote) <= numeric(source)):
            return False
        if (" " + normalized + " ") in (" " + normalize(source) + " "):
            return True
    if exact_only:
        return False
    tokens = [t for t in words(quote) if len(t) >= 3]
    if len(tokens) < 3:
        return False
    vocabulary = set(words(source))
    present = sum(1 for t in tokens if t in vocabulary)
    return present / len(tokens) >= 0.8 and numeric(quote) <= numeric(source)


NAME = re.compile(r"(?<![\w])([A-ZА-ЯЁ][\w-]{2,})")


def claim_anchored(claim, sources_text, *, signed=True):
    """Fallback when the cited quote was translated or reformatted by the model:
    every number and every proper name in the claim must appear in the accessible
    sources, and the claim must contain at least one name or number to anchor it."""
    names = {normalize(m) for i, m in enumerate(NAME.findall(claim)) if not (i == 0 and claim.strip().startswith(m))}
    names = {n for n in names if n}
    numeric = numbers if signed else _historical_numbers
    values = numeric(claim)
    if not names and not values:
        return False
    corpus = " " + normalize(sources_text) + " "
    return values <= numeric(sources_text) and all(" " + n + " " in corpus for n in names)


LEGACY_FACT_CHECKERS = ("v1", "verbatim-excerpts", "verbatim-single", "v2", "v3", "v4", "v5", "v6", "v7", "v8")
CURRENT_FACT_CHECKER = "v9"

_MEASURE_UNIT = re.compile(
    r"[^\S\r\n]*(?:(?P<percent>%|процент(?:а|ов)?\b|percent\b)|"
    r"(?:°[^\S\r\n]*|(?:градус(?:а|ов)?|degrees?)[^\S\r\n]+)"
    r"(?P<scale>[cсf]|цельсия|фаренгейта|celsius|fahrenheit)\b)", re.I)


def _units_by_value(text, *, shared=False):
    """Only explicit comparable units. Do not guess scales or convert measurements."""
    units, previous = {}, None
    for start, end, value in _measurements(text):
        unit = _MEASURE_UNIT.match(text, end)
        if unit:
            scale = "%" if unit["percent"] else (
                "F" if unit["scale"].casefold().startswith(("f", "ф")) else "C")
            units.setdefault(value, set()).add(scale)
            # Only an explicit dash between adjacent numeric endpoints
            # shares a trailing unit, e.g. 15–20 °C. Never cross words.
            if shared and previous and text[previous[0]:start].strip() in {"-", "–", "—"}:
                units.setdefault(previous[1], set()).add(scale)
        previous = end, value
    return units


def _measurement_units(text, values=None):
    return {unit for value, scales in _units_by_value(text).items()
            if values is None or value in values for unit in scales}


def _unit_conflict(asserted, evidence):
    # An unspecified unit on either side is not an explicit scale conflict.
    return any(not asserted[value] <= evidence[value] for value in asserted.keys() & evidence.keys())

# v10 only. Preserve v9's exact checks/complaint strings for paid corrections.
# A whole unit is required: м is not мин, and m/s or м² is not a distance.
# Consume the entire punctuated number, even if malformed. Treating its
# trailing group as a second token could turn a seven-digit length into meters.
_LINEAR_NUMBER = re.compile(r"(?:\d{1,3}(?:[ \u00a0\u2009\u202f]\d{3})+|\d+)(?:[.,]+\d+)*(?!\d)")
_GROUPED_EN_INTEGER = re.compile(r"-?[1-9][0-9]{0,2}(?:,[0-9]{3}){2,}(?:\.[0-9]+)?")
_LINEAR_UNIT = re.compile(
    r"[^\S\r\n]*(?:(?P<km>км|километр(?:а|ов|ы|ам|е|ах|ом|ами)?|km|kilomet(?:er|re)s?)|"
    r"(?P<m>м|метр(?:а|ов|ы|ам|е|ах|ом|ами)?|m|met(?:er|re)s?)|"
    r"(?P<minute>минут(?:а|ы|у|е|ой|ам|ами|ах)?|мин|mins?|minutes?))"
    r"(?!\w|[^\S\r\n]*(?:[/^²³]|(?:per|на)\s+(?:seconds?|minutes?|hours?|секунд\w*|минут\w*|час\w*)\b))",
    re.I,
)


def _linear_measurements(text):
    """Number spans and whole-unit ends, with exact meters or distinct minutes."""
    spans, previous = {}, None

    def value(number, kind, unit):
        if unit.isascii() and _GROUPED_EN_INTEGER.fullmatch(number):
            number = number.replace(",", "")
        number = "".join(number.split())
        if not re.fullmatch(r"-?\d+(?:[.,]\d+)?", number):
            return None
        # In an English excerpt, 1,000 m is ambiguous with decimal comma.
        # Require a non-ambiguous representation instead of guessing its scale.
        if unit.isascii() and re.fullmatch(r"-?[1-9]\d{0,2},\d{3}", number):
            return None
        return ("minutes" if kind == "minute" else "meters",
                Decimal(number.replace(",", ".") + ("e3" if kind == "km" else "")))

    for num in _LINEAR_NUMBER.finditer(text):
        start, end = num.span()
        prefix = NEGATIVE_PREFIX.search(text, max(0, start - 16), start)
        if prefix:
            start = prefix.start()
        literal = ("-" if prefix else "") + num[0]
        if start and text[start - 1] in ".,":
            # No implicit leading zero or detached suffix of a longer value.
            literal = ""
        unit = _LINEAR_UNIT.match(text, end)
        if unit:
            kind, label = unit.lastgroup, unit[unit.lastgroup]
            if (label.casefold() == "m"
                    and re.search(r"\b\d+\s*h(?:ours?)?\s*$", text[max(0, start - 24):start], re.I)):
                kind = "minute"
            spans[start, end] = (unit.end(), value(literal, kind, label))
            if previous and previous[0] not in spans:
                (a, b), preceding = previous
                if text[b:start].strip() in {"-", "–", "—"}:
                    spans[a, b] = (unit.end(), value(preceding, kind, label))
        previous = (start, end), literal
    return spans


def _linear_values(spans):
    return {measure for _, measure in spans.values()}


def _non_linear_numbers(text, spans):
    return {v for a, b, v in _measurements(text) if not any(x <= a and b <= y for x, y in spans)}


def _linear_quoted(quotes, document, spans):
    """Do not match a unit in the wrong sentence or the start of a compound unit."""
    matched = set()
    for quote in quotes:
        typed = _linear_values(_linear_measurements(quote))
        if not typed:
            continue
        if None in typed or len(quote) > 1600:
            raise ValueError
        exact = r"(?<!\w)" + r"\s+".join(map(re.escape, quote.split())) + r"(?!\w)"
        if not any(typed <= {key for (start, _), (end, key) in spans.items()
                            if hit.start() <= start and end <= hit.end()}
                   for hit in re.finditer(exact, document, re.I)):
            raise ValueError
        matched.update(typed)
    return matched


def _linear_sentence_conflict(sentence, spans, verified, sources):
    for (a, b), (_, measure) in spans.items():
        linked = [values for claim, values in verified
                  if sentence.strip() in claim or any(hit.start() <= a and b <= hit.end()
                     for hit in re.finditer(re.escape(claim), sentence))]
        if measure is None or (not all(measure in values for values in linked) if linked else measure not in sources):
            return True
    return False


# Classification fields on the distributor's own title page. Editorial reviews,
# search snippets and the presence of the same number elsewhere cannot confirm them.
RATING_AUTHORITIES = (
    "paramount.com", "universalpictures.com", "warnerbros.com", "sonypictures.com",
    "20thcenturystudios.com", "searchlightpictures.com", "disney.com",
    "press.disney.co.uk", "a24films.com", "focusfeatures.com", "lionsgate.com",
    "filmratings.com", "bbfc.co.uk",
)
SHORT_FACT_AUTHORITIES = RATING_AUTHORITIES + (
    "nasa.gov", "noaa.gov", "usgs.gov", "esa.int", "si.edu", "whoi.edu",
    "nsf.gov", "noirlab.edu", "nps.gov", "usda.gov", "metoffice.gov.uk", "bas.ac.uk", "eso.org",
)
RATING_VALUE = r"[A-Z0-9]+(?:[-+][A-Z0-9]+)*\+?"
RATING_QUOTE = re.compile(rf"(?:Rated|Rating): (?P<value>{RATING_VALUE})", re.I)
RATING_CLAIM = re.compile(
    rf"(?:(?:с )?рейтинг(?:ом)?\s*[:—–]?\s+|(?:Rated|Rating): )(?P<value>{RATING_VALUE})",
    re.I,
)


# Match a whole field in either a standalone excerpt or a flattened page.
# In particular, "Not Rated: ..." is not an affirmative classification.
RATING_FIELD = re.compile(
    rf"(?:^|[.!?]\s+|\n\s*){RATING_QUOTE.pattern}"
    r"(?=$|\s+[A-Z][\w ]{0,30}:|[.!?](?:\s|$)|\n)", re.I)


def rating_field_supported(statement, quotes, evidence):
    """A long quote or a list must not bypass the distributor field check."""
    host = urlsplit(evidence["url"]).hostname or ""
    if not any(host == d or host.endswith("." + d) for d in RATING_AUTHORITIES):
        return False
    expected = statement["value"].casefold()
    cited = {match["value"].casefold() for part in quotes for match in RATING_FIELD.finditer(part)}
    return cited == {expected} and any(match["value"].casefold() == expected
                                        for match in RATING_FIELD.finditer(evidence["text"]))


# Only explicit credit fields from the two catalogue layouts. Leave ordinary
# prose, translated descriptions and the separate character list to review.
DIRECTOR_LABEL = r"режисс[её]ры?|directors?"
CAST_LABEL = r"акт[её]ры?(?: \(не имена персонажей\))?|актрис[аы]|cast|actors?|actress(?:es)?"
CREDIT = re.compile(rf"(?:(?P<director>{DIRECTOR_LABEL})|{CAST_LABEL})\s*[:—–-]\s*(?P<names>[^\r\n:]+)", re.I)
CREDIT_BREAK = re.compile(rf"[\r\n]+|(?<=\.)\s+(?=(?:{DIRECTOR_LABEL}|{CAST_LABEL})\s*[:—–-])", re.I)


def _credit_names(value):
    # Compare complete people, never independent forename/surname tokens.
    def key(name):
        folded = unicodedata.normalize("NFKC", name).casefold().replace("ё", "е")
        return " ".join(re.findall(r"[^\W_]+", folded))

    return {key(name) for name in re.split(r"[,;]|\s+(?:и|and|&)\s+", value, flags=re.I)}


def _credit_fields(text):
    fields = {}
    # Do not split initials (J. J. Sample) on the way to a flattened Cast: field.
    for line in CREDIT_BREAK.split(text):
        if line and (match := CREDIT.fullmatch(line.strip())):
            role = "director" if match["director"] else "cast"
            fields.setdefault(role, set()).update(_credit_names(match["names"]))
    return fields


def credit_supported(statement, quotes, evidence):
    """Match an explicit credit to both the cited excerpt and the same catalogue field."""
    available = _credit_fields(evidence["text"])
    if not available:
        return True
    role = "director" if statement["director"] else "cast"
    requested = _credit_names(statement["names"])
    if "" in requested or not requested <= available.get(role, set()):
        return False
    cited = set()
    for part in quotes:
        fields = _credit_fields(part)
        if not fields:
            # The editor may cite just the names, without the field heading.
            cited.update(_credit_names(part))
        elif all(names <= available.get(key, set()) for key, names in fields.items()):
            cited.update(fields.get(role, set()))
        else:
            return False
    return requested <= cited


def short_fact_supported(claim, quote, evidence):
    """Require a complete literal statement or an exact classification field."""
    if evidence["status"] != "accessible":
        return False
    url = urlsplit(evidence["url"])
    host = url.hostname or ""
    if url.scheme != "https" or not any(host == d or host.endswith("." + d) for d in SHORT_FACT_AUTHORITIES):
        return False
    boundary = r"(?:^|[.!?]\s+|\n\s*)"
    if claim == quote and re.search(boundary + re.escape(quote) + r"(?=$|\n|(?<=[.!?])\s)",
                                    evidence["text"]):
        return True
    if not any(host == d or host.endswith("." + d) for d in RATING_AUTHORITIES):
        return False
    field = RATING_QUOTE.fullmatch(quote)
    statement = RATING_CLAIM.fullmatch(claim.rstrip("."))
    if not field or not statement or field["value"].casefold() != statement["value"].casefold():
        return False
    # The source extractor flattens fields. Require a field boundary and the
    # entire code, including its suffix, instead of matching a substring.
    return bool(re.search(rf"{boundary}{re.escape(quote)}"
                          r"(?=$|\s+[A-Z][\w ]{0,30}:|[.!?](?:\s|$)|\n)",
                          evidence["text"]))


def fact_evidence(text, audit, records):
    return fact_evidence_for_version(CURRENT_FACT_CHECKER, text, audit, records)


def citable_evidence(row):
    if (not isinstance(row, dict) or row.get("status") != "accessible"
            or not isinstance(row.get("text"), str) or not row["text"].strip()
            or not isinstance(row.get("url"), str) or any(c.isspace() for c in row["url"])):
        return False
    try:
        location = urlsplit(row["url"])
        return (location.scheme == "https" and bool(location.hostname)
                and location.username is None and location.password is None
                and location.port in (443, None))
    except ValueError:
        return False


def fact_evidence_for_version(version, text, audit, records):
    if version not in (*LEGACY_FACT_CHECKERS, CURRENT_FACT_CHECKER):
        raise ValueError("fact_checker_version_unknown")
    return _fact_evidence(version, text, audit, records)


def preview_distance_evidence_v10(text, audit, records):
    """Explicit v10 research preview, not a workflow or paid-replay version."""
    return _fact_evidence("v9", text, audit, records, preview_distance=True)


def _fact_evidence(version, text, audit, records, *, preview_distance=False):
    # Keep legacy verdicts and finding strings stable for paid prompt replay.
    verbatim = version in {"verbatim-single", "verbatim-excerpts"}
    level = 0 if verbatim else int(version[1:])
    allow_short = level >= 2
    cited_only = level >= 3
    strict_fields = level >= 4
    signed = level >= 5
    numeric = numbers if signed else _historical_numbers
    verified = []
    issues = []
    source_units = {}
    linear_sources, linear_verdicts = {}, []
    corpus = "\n".join(row["text"] for row in records if isinstance(row, dict)
                       and row.get("status") == "accessible" and isinstance(row.get("text"), str)
                       and (not cited_only or citable_evidence(row)))
    claims = audit.get("claims")
    if not isinstance(claims, list) or not claims:
        return [], ["fact_evidence_missing"]
    for row in claims:
        try:
            claim = row["claim"].strip()
            source = row["source"]
            evidence = records[int(re.fullmatch(r"S([1-5])", source)[1]) - 1]
            if cited_only and not citable_evidence(evidence):
                raise ValueError
            raw_quote = row["quote"]
            # A fact can span separate lines of a source (e.g. year and director in a
            # structured record): accept up to three verbatim excerpts of the same source.
            short = False
            if isinstance(raw_quote, list) and version != "verbatim-single":
                quotes = [item.strip() for item in raw_quote]
                if not 1 <= len(quotes) <= 3:
                    raise ValueError
                # A single excerpt has the same semantics in either JSON shape.
                short = len(quotes) == 1 and len(quotes[0]) < (18 if strict_fields else 12) and allow_short
                if not short and any(len(item) < 12 for item in quotes):
                    raise ValueError
                quote = " … ".join(quotes)
            else:
                quotes = [raw_quote.strip()]
                quote = quotes[0]
                short = len(quote) < 18
                if short and not allow_short and version != "verbatim-single":
                    raise ValueError
            metric_quote = set()
            claim_numbers = numeric(claim)
            if preview_distance:
                measures = _linear_measurements(claim)
                if source not in linear_sources:
                    linear_sources[source] = _linear_measurements(evidence["text"])
                metric_quote = _linear_quoted(quotes, evidence["text"], linear_sources[source])
                if not _linear_values(measures) <= metric_quote:
                    raise ValueError
                claim_numbers = _non_linear_numbers(claim, measures)
            if strict_fields and (statement := RATING_CLAIM.fullmatch(claim.rstrip("."))):
                if not rating_field_supported(statement, quotes, evidence):
                    raise ValueError
            if level >= 6 and (statement := CREDIT.fullmatch(claim.rstrip("."))):
                if not credit_supported(statement, quotes, evidence):
                    raise ValueError
            # A second value elsewhere on the page cannot repair a citation
            # that gives the opposite sign for this measurement.
            if signed:
                claimed, cited = claim_numbers, numeric(quote)
                # A different measurement elsewhere on the same page cannot
                # replace the value in the cited excerpt. A range may share
                # one unit across both endpoints, so compare missing values only.
                if (level >= 7 and claimed - cited
                        and _measurement_units(claim, claimed - cited) & _measurement_units(quote)):
                    raise ValueError
                if level >= 8 and (claimed or cited):
                    # The same numeral can describe different quantities. A
                    # translated paraphrase must not silently turn 35 °F into
                    # 35 °C, even when the page lists both in separate places.
                    if source not in source_units:
                        source_units[source] = _units_by_value(evidence["text"], shared=True)
                    stated, extracted = _units_by_value(claim, shared=True), _units_by_value(quote, shared=True)
                    if (_unit_conflict(stated, extracted)
                            or _unit_conflict(extracted, source_units[source])
                            or _unit_conflict(stated, source_units[source])):
                        raise ValueError
                if (any(_opposite(value) in cited for value in claimed - cited)
                        or any(not _signs_supported(item, evidence["text"]) for item in quotes)):
                    raise ValueError
            # A translated claim can use fields from its own source. Never
            # credit an unavailable or unrelated S1 merely because S2 has
            # the right names or digits. Keep old complaints for paid replay.
            if cited_only and not short and (not all(normalize(item) for item in quotes)
                               or not numeric(quote) <= numeric(evidence["text"])):
                raise ValueError
            quoted = (not short and evidence["status"] == "accessible"
                      and all(quote_found(item, evidence["text"], legacy=not cited_only, signed=signed)
                              for item in quotes)
                      and claim_numbers <= set().union(numeric(evidence["text"]),
                                                        *(numeric(item) for item in quotes)))
            if verbatim:
                quoted = (not short and evidence["status"] == "accessible"
                          and all(normalize(item) in normalize(evidence["text"]) for item in quotes)
                          and numeric(claim) <= set().union(*(numeric(item) for item in quotes)))
            ok = (len(claim) > 10 and claim in text and row.get("verdict") == "supported"
                  and (short_fact_supported(claim, quote, evidence) if short and allow_short
                       else quoted or (not verbatim and claim_anchored(
                           claim, evidence["text"] if cited_only else corpus, signed=signed))))
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            claim, ok = str(row)[:100], False
            if cited_only:
                # Do not echo an entire malformed evidence object into the next prompt.
                claim = row.get("claim") if isinstance(row, dict) else None
                claim = claim.strip()[:240] if isinstance(claim, str) else "malformed_claim"
        if ok:
            verified.append({"claim": claim, "source": evidence["url"], "quote": quote})
            if preview_distance:
                linear_verdicts.append((claim, metric_quote))
        else:
            issues.append("unsupported_claim: " + claim)
    # A number that literally appears in an accessible source is supported too
    # (years, counts and dates in film records were rejected before).
    sourced = set() if verbatim else numeric(corpus)
    available_units, available_linear = None, None
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        linear = _linear_measurements(sentence) if preview_distance else {}
        values = _non_linear_numbers(sentence, linear) if linear else numeric(sentence)
        if linear and "unsupported_claim: " + sentence.strip() not in issues:
            if available_linear is None:
                available_linear = set().union(*(_linear_values(_linear_measurements(page["text"]))
                                                 for page in records if citable_evidence(page)))
            if _linear_sentence_conflict(sentence, linear, linear_verdicts, available_linear):
                issues.append("unsupported_measurement_unit: " + sentence.strip()[:240])
        supported = {value for row in verified if row["claim"] in sentence or sentence.strip() in row["claim"]
                     for value in numeric(row["claim"])} | sourced
        if values - supported:
            issues.append("unsupported_numeric_claim: " + sentence.strip()[:240])
        elif level >= 9 and values and "unsupported_claim: " + sentence.strip() not in issues:
            # An auditor can omit the measurement or stop its claim before
            # the unit. A matching numeral alone cannot resolve a direct
            # contradiction with every explicitly stated scale for that value.
            stated = _units_by_value(sentence, shared=True)
            if not stated:
                continue
            if available_units is None:
                available_units = {}
                for index, page in enumerate(records, 1):
                    if not citable_evidence(page):
                        continue
                    source = f"S{index}"
                    if source not in source_units:
                        source_units[source] = _units_by_value(page["text"], shared=True)
                    for value, units in source_units[source].items():
                        available_units.setdefault(value, set()).update(units)
            if _unit_conflict(stated, available_units):
                issues.append("unsupported_measurement_unit: " + sentence.strip()[:240])
    return verified, issues


# Explicit workflow labels are not reader-facing headings. Do not ban ordinary
# words such as "финал", "развязка", "крючок" or their use in narrative prose.
READER_HEADING_RULE = (
    " Все подзаголовки должны описывать содержание своего раздела и звучать естественно для читателя. "
    "Не оставляй рабочие метки вроде «финал-крючок», «CTA», «призыв к подписке», "
    "«блок 1» или указаний автору. Смысловые слова в настоящем контексте сохраняй."
)
WORKING_HEADING = re.compile(
    r"^(?:финал\s*[-‐‑–—/ ]\s*крючок|крючок\s+для\s+читателя|"
    r"cta|призыв\s+к\s+подписке|служебный\s+заголовок|рабочий\s+заголовок|"
    r"(?:блок|раздел)\s*\d+)(?:\s*[:‐‑–—-]\s*.*)?[.!]?$", re.I)


def is_working_heading(heading, *, version=2):
    """Match the visible label without altering the article or its pinned hashes."""
    if WORKING_HEADING.fullmatch(heading):
        return True
    if version not in (2, 3):
        return False
    value = re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", heading).strip()
    value = re.sub(r"\b(блок|раздел)\s*[№#]\s*(?=\d)", r"\1 ", value, flags=re.I)
    value = unicodedata.normalize("NFKC", value).replace("−", "-").replace("‒", "-")
    pairs = {"[": "]", "(": ")", "«": "»", "“": "”", '"': '"'}
    for _ in range(2):
        close = pairs.get(value[:1])
        if not close or close not in value[1:]:
            break
        label, _, rest = value[1:].partition(close)
        value = label.strip() + rest
    # A discretionary hyphen may be the separator, or be hidden inside a word.
    return any(WORKING_HEADING.fullmatch(value.replace("\u00ad", char)) for char in ("", "-"))


# Paragraphs need a narrower rule than headings: a bare instruction or
# an explicit CTA prefix plus an actual appeal, not a discussion of the label.
READER_PARAGRAPH_RULE = (
    " Не оставляй в абзацах отдельные рабочие метки и не ставь «CTA:» перед призывом подписаться."
)
_CTA_LABEL = r"(?:cta|призыв\s+к\s+подписке)"
_DIRECTIVE = rf"(?:{_CTA_LABEL}|финал\s*[-‐‑–—]\s*крючок)"
_PARAGRAPH_LABEL = re.compile(rf"(?:\[\s*{_DIRECTIVE}\s*\]|{_DIRECTIVE})\s*:?", re.I)
_APPEAL_PREFIX = re.compile(rf"(?:\[\s*{_CTA_LABEL}\s*\]\s*:?|{_CTA_LABEL}\s*:)\s*", re.I)


def is_working_paragraph(paragraph):
    """Compare visible text only; never strip a sentence from the article."""
    value = re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", paragraph).strip()
    value = unicodedata.normalize("NFKC", value).replace("−", "-").replace("‒", "-")
    for separator in ("", "-"):
        text = value.replace("\u00ad", separator)
        if _PARAGRAPH_LABEL.fullmatch(text):
            return True
        prefix = _APPEAL_PREFIX.match(text)
        if prefix:
            appeal = CTA.match(text[prefix.end():])
            if appeal and appeal[0].casefold() not in ("подписаться", "оформить подписку"):
                return True
    return False


def working_heading_issues(article, *, version=1):
    findings = []
    for section in article["sections"]:
        heading = section["heading"].strip()
        if is_working_heading(heading, version=version):
            findings.append("working_heading: " + heading)
    if version == 3:
        paragraphs = (p for section in article["sections"] for p in section["paragraphs"])
        if any(map(is_working_paragraph, article["intro"])) or any(map(is_working_paragraph, paragraphs)):
            findings.append("working_paragraph_marker")
    return findings


def structural_checks(article, history):
    text = canonical(article)
    sections = article["sections"]
    paragraphs = [p for section in sections for p in section["paragraphs"]]
    reason = article.get("length_exception_reason")
    chars, issue = check_length(text, reason)
    problems = []
    if issue:
        problems.append(f"article_length: {chars} ({issue})")
    # The opening image comes before the intro in the exported artifact.
    # The original prose may contain a compact pre-heading intro.
    if (not 6 <= len(sections) <= 7 or len(article["intro"]) > 2
            or any(not section["paragraphs"] for section in sections)):
        problems.append("section_structure")
    if not paragraphs or not CTA.search(paragraphs[-1]):
        problems.append("missing_cta")
    duplicates = [p for p, count in Counter(normalize(p) for p in paragraphs).items()
                  if count > 1]
    if duplicates:
        problems.append("repeated_paragraphs: " + " / ".join(p[:70] for p in duplicates))
    terms = words(text)
    similar = [title for title, old in history if terms and old
               and len(terms & old) / len(terms | old) > .52]
    if similar:
        problems.append("archive_overlap: " + " / ".join(similar[:4]))
    return {"chars_without_spaces": chars, "section_count": len(sections),
            "length_exception_reason": reason,
            "issues": problems, "style": text_style(text)}


LANGUAGE_LOCK = Lock()


def grammar(text):
    try:
        import language_tool_python
        with LANGUAGE_LOCK, language_tool_python.LanguageTool("ru") as tool:
            return {"status": "completed", "issues": [serialize_match(x) for x in tool.check(text)]}
    except Exception as exc:
        return {"status": "unavailable", "reason": type(exc).__name__}


def qa(raw, channel, history, records, editorial_audit, left, *, local_checks=None, fact_check=None):
    article = parse_article(raw)
    text = canonical(article)
    checks = structural_checks(article, history)
    checks["issues"].extend(working_heading_issues(article))
    def local(kind, evaluate, completed):
        return evaluate() if local_checks is None else local_checks(kind, text, evaluate, completed)

    detectors = (local("detectors", lambda: measure_text(text),
                       lambda result: threshold_review(result)["status"] == "completed")
                 if text.strip() and left() >= 16 * 60 else {})
    for name, result in detectors.items():
        if result.get("status") != "completed":
            detectors[name] = {**result, "status": "unavailable"}
    language = (local("grammar", lambda: grammar(text),
                      lambda result: result.get("status") == "completed")
                if text.strip() and left() >= 6 * 60 else {
                    "status": "unavailable", "reason": "deadline_or_empty"})
    if text and left() >= 150:
        try:
            verdict = editorial_audit(text, language.get("issues", []))
            if not isinstance(verdict.get("issues"), list) or any(
                    not isinstance(x, str) or not x.strip() for x in verdict["issues"]):
                raise Blocked("invalid_editorial_audit")
            editorial = {"status": "completed", "issues": verdict["issues"][:15]}
        except Blocked as exc:
            verdict = {}
            editorial = {"status": "unavailable", "reason": str(exc)}
    else:
        verdict = {}
        editorial = {"status": "unavailable", "reason": "deadline_or_empty"}
    facts, fact_issues = (fact_check or fact_evidence)(text, verdict, records) if channel in {"science", "cinema"} else ([], [])
    fact_status = ("not_applicable" if channel in LEGENDS_CHANNELS else "unavailable"
                   if editorial["status"] != "completed" else "findings" if fact_issues else "completed")
    threshold = threshold_review(detectors)
    return {**checks, "article": article, "text_sha256": digest(text), "detectors": detectors,
            "model_a": threshold, "grammar": language, "editorial": editorial,
            "facts": {"status": fact_status, "evidence": facts, "issues": fact_issues},
            "issues": checks["issues"] + editorial.get("issues", [])
            + (fact_issues if fact_status == "findings" else [])}


def improves(previous, candidate):
    """Preserve passing dimensions, require fewer problems or a closer length."""
    if previous["text_sha256"] == candidate["text_sha256"]:
        return False
    types = lambda report: Counter(issue.partition(":")[0] for issue in report["issues"])
    before, after = types(previous), types(candidate)
    if after - before:
        return False
    if any(previous[key]["status"] == "completed" and candidate[key]["status"] != "completed"
           for key in ("editorial", "grammar", "facts", "model_a")):
        return False
    if previous["facts"]["status"] == "findings" and candidate["facts"]["status"] != "completed":
        return False
    if sum(after.values()) < sum(before.values()):
        return True
    if before["article_length"]:
        minimum, standard, hard = limits()
        def distance(report):
            reason = report.get("length_exception_reason")
            maximum = hard if isinstance(reason, str) and reason.strip() else standard
            size = report["chars_without_spaces"]
            return max(minimum - size, size - maximum, 0)
        return distance(candidate) < distance(previous)
    return False
