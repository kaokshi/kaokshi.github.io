"""Build a science topic catalogue from verified primary sources.

The topic and its factual basis come from the source page itself: the title
and the description are read from the publisher, and the source text is what
the article later has to stay grounded in. Nothing is invented here.

The Russian angle is written by the project's editorial model, because a
machine-written topic list would be a second, weaker source of truth. The
model only rewrites a given primary source into a topic and an angle; it may
not add a fact that the source text does not contain.

Every candidate must pass the same gates the article pipeline applies later:
an accessible primary source, at least one approved source in the production
domain list, and enough rights-verified Commons photographs to illustrate the
slots. A topic that cannot be illustrated never enters the catalogue.
"""
import html as html_module
import json
import re
from urllib.parse import unquote, urlsplit

from .editorial_commons_images import asset_url_ok
from .editorial_http import Blocked, ProviderError, request
from .editorial_images import commons_photos
from .editorial_memory import digest
from .editorial_review import ExtractSource, WRITER_EXCERPT, distinct_science_bodies, source_reader, sources
from .editorial_routerai_two_articles import photo_queries

DOMAINS = "config/editorial_production.json"
CATALOGUE_PATH = "sources/science.json"
ANGLE_EXCERPT = 4000

# New catalogue entries only. Never change a saved order's prompt or records.
TIDES_PAGE = "https://oceanservice.noaa.gov/facts/tides.html"
# Both approved pages explain lunar gravity in the author's *visible* excerpt.
# Fail closed on moved/rewritten content; this is a topic guard, not fact QA.
_TIDE_CAUSE = re.compile(
    r"\btides?\s+(?:are|is)\s+(?:caused|driven)\s+by\s+(?:the\s+)?gravitational pull of (?:the )?moon\b"
    r"|\bmoon['’]s (?:gravity|gravitational pull) (?:drives|causes)\s+(?:earth['’]s\s+)?(?:ocean\s+)?tides?\b",
    re.I,
)

# Keep the lexical match above unchanged for pinned review windows. New
# catalogue entries need an assertion, not a quoted myth or a question.
_TIDE_DISPUTE = re.compile(
    r"""["“”«»‘]|(?<!\w)['’]|['’](?!\w)|"""
    r"\b(?:myth|misconception|false(?:ly|hood)?|incorrect(?:ly)?|untrue|wrong(?:ly)?|misleading|"
    r"deny|denies|denied|disputed|unconfirmed|unsupported|debunked|refuted|disprov(?:ed|en))\b|"
    r"(?:\bnot|n['’]t) (?:true|correct|confirmed|supported)\b", re.I)
_TIDE_PREMISE = re.compile(
    r"\b(?:if|unless|whether|suppose|imagine|neither|no|not|never|cannot|doubt|hypothesis|possibility|"
    r"(?:claim|theory|assumption|idea|statement) that)\b|n['’]t\b", re.I)


def _asserts_tide_cause(text, limit):
    """Narrow publisher drift guard, not a general entailment check."""
    start = 0
    # Require the entire sentence, including its punctuation. Look one
    # character past the cut only to detect a split ending such as !?
    for stop in re.finditer(r"[.!?！？…]+", text[:limit + 1]):
        sentence = text[start:stop.start()]
        start = stop.end()
        if start > limit or stop[0] not in {".", "!", "！"}:
            continue
        for cause in _TIDE_CAUSE.finditer(sentence):
            # A different explanation can be rejected *before* this one.
            before = re.split(r";|\bbut\b", sentence[:cause.start()], flags=re.I)[-1]
            before = re.sub(r"^\s*(?:(?:contrary to|despite) [^,;]+|no),", "", before, flags=re.I)
            if not (_TIDE_PREMISE.search(before) or _TIDE_DISPUTE.search(before)
                    or _TIDE_DISPUTE.search(sentence, cause.end())):
                return True
    return False


# Primary sources already approved for the science channel. Each entry names
# the publisher page that carries the topic and the second page that confirms
# it, so an article always has at least two independent accessible records.
#
# The topics already used by the archive are deliberately absent: comets,
# asteroids, speleothems and coral bleaching are covered, and a repeated
# subject is refused by the duplicate-topic guard.
SOURCES = (
    {"title": "Facts About Earth",
     "url": "https://science.nasa.gov/earth/facts/",
     "confirm": "https://science.nasa.gov/earth/earth-observatory/",
     "subject": "Earth from space",
     "query": "earth planet from space blue"},
    {"title": "Mars",
     "url": "https://science.nasa.gov/mars/facts/",
     "confirm": "https://science.nasa.gov/earth/facts/",
     "subject": "Mars",
     "query": "mars planet surface craters rover"},
    {"title": "Jupiter",
     "url": "https://science.nasa.gov/jupiter/",
     "confirm": "https://science.nasa.gov/earth/facts/",
     "subject": "Jupiter",
     "query": "jupiter planet gas giant clouds"},
    {"title": "Saturn",
     "url": "https://science.nasa.gov/saturn/",
     "confirm": "https://science.nasa.gov/earth/facts/",
     "subject": "Saturn",
     "query": "saturn planet rings moon"},
    {"title": "Plate tectonics",
     "url": "https://www.nps.gov/subjects/geology/plate-tectonics.htm",
     "confirm": "https://science.nasa.gov/earth/facts/",
     "subject": "Tectonic plates",
     "query": "plate tectonic boundary continent"},
    {"title": "Tides",
     "url": TIDES_PAGE,
     "confirm": "https://science.nasa.gov/moon/tides/",
     "subject": "Tide",
     "query": "tide ocean shore water level"},
    {"title": "Earth Observatory",
     "url": "https://science.nasa.gov/earth/earth-observatory/",
     "confirm": "https://science.nasa.gov/earth/facts/",
     "subject": "Earth from space",
     "query": "earth from space satellite"},
    {"title": "Asteroid Facts",
     "url": "https://science.nasa.gov/solar-system/asteroids/facts/",
     "confirm": "https://science.nasa.gov/earth/facts/",
     "subject": "Asteroid",
     "query": "asteroid rock space"},
    {"title": "Near-Earth objects and planetary defence",
     "url": "https://www.esa.int/Space_Safety/Planetary_Defence",
     "confirm": "https://science.nasa.gov/solar-system/asteroids/facts/",
     "subject": "Observatory telescope",
     "query": "telescope observatory dome night"},
)

# A topic needs more than one photograph: the article plans a cover and one
# image per section, and the visual review rejects an article whose slots do
# not match their section.
MIN_PHOTOS = 3
MIN_VERIFIED = 2


def clean_text(value):
    return re.sub(r"\s+", " ", html_module.unescape(value or "")).strip()


# The publisher page carries the topic in its content region. The navigation
# above it is not material, and an angle written from the navigation describes
# the website instead of the subject.
CONTENT_MARKERS = ("entry-content", "ArticleTextGroup", "inner_content", "site-main", "main")

# Page furniture that means the content region was not found.
NAVIGATION_MARKERS = ("who we are", "mission leadership", "member states", "governance",
                      "esa directorates", "suggested searches", "site menu", "skip to",
                      "main navigation", "footer__text", "cookie preferences")


def looks_like_navigation(text):
    """True when the extracted text is site furniture rather than a subject."""
    lowered = text.casefold()
    hits = sum(1 for marker in NAVIGATION_MARKERS if marker in lowered)
    return hits >= 2


def content_region(html):
    """Select a visible content region without discarding its parent context."""
    for marker in CONTENT_MARKERS:
        selector = re.compile(rf"\b{re.escape(marker)}\b", re.I)
        if not selector.search(html):
            continue
        def matches(tag, attrs):
            return tag != "title" and selector.search(dict(attrs).get("class") or "")
        parser = ExtractSource(within=matches)
        parser.feed(html)
        parser.close()
        if parser.complete:
            return clean_text("".join(parser.parts))
    return ""


def page_title(html):
    parser = ExtractSource(within=lambda tag, attrs: tag == "title")
    parser.feed(html)
    parser.close()
    # HTMLParser already decoded the title's character references once.
    return " ".join("".join(parser.parts).split()) if parser.complete else None


def page_description(html):
    for pattern in (r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
                    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\'](.*?)["\']'):
        match = re.search(pattern, html, re.S | re.I)
        if match:
            return clean_text(match.group(1))
    return None


def fetch(url, domains):
    """Download one approved page; a failure is never a topic."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("invalid_science_source_url")
    return request(url, domains, timeout=20, limit=2_500_000)


def candidate_records(urls, domains, *, reader=None):
    """Verify the primary sources exactly the way an article would."""
    records = sources(urls, domains, reader=reader)
    if any(row["status"] != "accessible" for row in records) or not distinct_science_bodies(records):
        raise ValueError("science_primary_sources_unavailable")
    return records


def photo_candidates(query):
    """Rights-verified Commons photographs for one topic."""
    seen, verified = set(), []
    for variant in photo_queries(query):
        try:
            for row in commons_photos(variant):
                if not isinstance(row, dict):
                    continue
                urls = [row.get("asset_url"), row.get("source_page")]
                if row.get("original_asset_url") is not None:
                    urls.append(row["original_asset_url"])
                if not all(asset_url_ok(url) for url in urls):
                    continue
                # A preview and the original are not two independent photos.
                # Also retain the file page identity when the API omits the original.
                keys = {(p.hostname, p.path) for p in map(urlsplit, urls)}
                # Match the validated Commons title as matching_primary does.
                # Keep decoded keys separate: %2520 and %20 are different names.
                page = urlsplit(row["source_page"])
                if page.hostname != "commons.wikimedia.org":
                    continue
                try:
                    file_page = unquote(page.path, errors="strict").replace(" ", "_")
                except UnicodeDecodeError:
                    continue
                if not file_page.startswith("/wiki/File:"):
                    continue
                keys.add(("commons-file", file_page))
                repeated = not seen.isdisjoint(keys)
                seen.update(keys)
                if not repeated and row.get("rights_status") == "license_metadata_verified":
                    verified.append(row)
        except ProviderError as exc:
            if exc.stop:
                # The same Commons provider serves all variants and topics.
                # Abandon this refresh before model calls or a partial replacement.
                raise
            continue
        except (Blocked, ValueError, KeyError, OSError):
            continue
    return verified


def build_candidates(domains, source_list=SOURCES, photos=photo_candidates, fetch_page=fetch,
                     verify=candidate_records, *, for_replacement=False):
    """Topics whose sources are accessible and whose slots can be illustrated."""
    candidates = []
    seen_pages = set()
    # In the default path the title and angle must come from the very bytes
    # already verified for this candidate, not a second version of the page.
    reader = source_reader(domains, reuse_pages=True) if verify is candidate_records and fetch_page is fetch else None

    def read_for_verification(url):
        try:
            return reader(url)
        except ProviderError as exc:
            if for_replacement and exc.stop:
                # Read-only discovery may still inspect independent publishers.
                # A replacement must not erase the refused publisher's topics.
                raise Blocked("science_source_provider_stopped") from None
            raise

    for entry in source_list:
        urls = [entry["url"], entry["confirm"]]
        if entry["url"] in seen_pages:
            continue
        try:
            records = verify(urls, domains, reader=read_for_verification) if reader else verify(urls, domains)
        except (ValueError, KeyError, TypeError):
            continue
        # Check the records here as well, so an injected verifier cannot let an
        # unanswered source through.
        if (not isinstance(records, list) or len(records) != len(urls)
                or any(not isinstance(row, dict) or row.get("status") != "accessible" for row in records)
                or [row.get("url") for row in records] != urls or not distinct_science_bodies(records)):
            continue
        tides = entry["url"] == TIDES_PAGE
        if tides and not all(_asserts_tide_cause(row["text"], WRITER_EXCERPT) for row in records):
            continue
        try:
            raw = reader(entry["url"]) if reader else fetch_page(entry["url"], domains)
            if reader and digest(raw) != records[0].get("body_sha256"):
                continue
            html = raw.decode("utf-8", "replace")
        except (Blocked, ValueError, OSError):
            continue
        title = page_title(html) or entry["title"]
        # The angle is written from the page's own content region, so it can
        # never describe the navigation instead of the subject.
        material = content_region(html)
        # A page that is still navigation has no topic to offer.
        if not title or len(material) < 400 or looks_like_navigation(material):
            continue
        # A heading or note outside this region cannot support the angle.
        if tides and not _asserts_tide_cause(material, ANGLE_EXCERPT):
            continue
        verified = photos(entry["query"])
        if len(verified) < MIN_VERIFIED:
            continue
        seen_pages.add(entry["url"])
        candidates.append({
            "title": title,
            "publisher_title": title,
            "angle_source": material[:ANGLE_EXCERPT],
            "sources": urls,
            "source_records": [{"url": row["url"], "status": row["status"],
                                "body_sha256": row.get("body_sha256")} for row in records],
            "photos": len(verified),
            "source_page": entry["url"],
        })
    return candidates


def catalogue_digest(rows):
    """A stable identity for the catalogue content."""
    return digest(json.dumps([{"title": row["title"], "sources": row["sources"]}
                               for row in rows], ensure_ascii=False, sort_keys=True))


ANGLE_SCHEMA = ('Верни JSON {"title":"заголовок на русском","angle":"угол на русском"}. '
                'Заголовок — один вопрос или утверждение о том, что происходит. '
                'Угол — два-три предложения о механизме, которые раскрывает источник. '
                'Не добавляй фактов, которых нет в тексте источника, и не называй конкретных '
                'чисел, животных или объектов, если их там нет.')

# A title has to name the subject. A single generic word is not a topic.
GENERIC_TITLE = {"коротко", "тема", "вопрос", "загадка", "наука", "история", "обзор",
                  "разбор", "статья", "материал", "сюжет", "ответ"}


def specific_title(value):
    """True when the title names a subject rather than a placeholder."""
    words = [word for word in re.findall(r"[а-яёА-ЯЁ]+", value.casefold()) if len(word) >= 3]
    if not words:
        return False
    meaningful = [word for word in words if word not in GENERIC_TITLE]
    if not meaningful:
        return False
    # A single word is allowed only when it is long enough to name a subject.
    return len(meaningful) >= 2 or len(meaningful[0]) >= 5



def angle_prompt(candidate):
    """The exact material the editorial model may rewrite."""
    return (f"Источник: {candidate['source_page']}\n"
            f"Заголовок издателя: {candidate['publisher_title']}\n"
            f"Описание издателя: {candidate['angle_source']}\n"
            + ANGLE_SCHEMA)


def angle_for(candidate, token, model, ask):
    """The editorial model rewrites one verified source into a Russian topic.

    The model may only rephrase the source. A reply that is not a JSON object
    with a Russian title and angle is refused, and the candidate is dropped
    rather than repaired by hand.
    """
    answer = ask(model, angle_prompt(candidate))
    choice = answer["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise ValueError("science_angle_incomplete")
    text = choice["message"]["content"].strip()
    if text.startswith("```json"):
        text = text[7:]
    if text.endswith("```"):
        text = text[:-3]
    try:
        row = json.loads(text.strip())
    except ValueError:
        raise ValueError("science_angle_invalid") from None
    if (not isinstance(row, dict) or set(row) != {"title", "angle"}
            or not isinstance(row["title"], str) or not 4 <= len(row["title"].strip()) <= 180
            or not isinstance(row["angle"], str) or not 60 <= len(row["angle"].strip()) <= 900
            or not re.search(r"[А-Яа-яЁё]", row["title"])
            or not specific_title(row["title"])):
        raise ValueError("science_angle_invalid")
    return {"title": row["title"].strip(), "angle": row["angle"].strip()}


def refresh_catalogue(domains, token=None, ask=None, source_list=SOURCES, model=None, *, open_store=None):
    """Rebuild the science catalogue from verified sources.

    With a provider transport the editorial model writes the Russian topic and
    angle. Without one, the publisher titles are returned as candidates and
    the catalogue is not rewritten, because a Russian topic is editorial
    content and must not be written by hand.
    """
    paid = ask is not None and isinstance(token, str) and bool(token.strip())
    candidates = build_candidates(domains, source_list, for_replacement=paid)
    if not paid or not candidates:
        return {"candidates": len(candidates), "written": 0, "topics": []}
    # Check the private destination after discovery, but before any model
    # calls. A competing edit during generation must win the final CAS.
    if open_store is not None:
        from .editorial_zen_cloud import blob_sha
        store = open_store()
        previous = store.read(CATALOGUE_PATH)
        if (not isinstance(previous, tuple) or len(previous) != 2 or
                (previous != (None, None) and
                 (not isinstance(previous[0], bytes) or previous[1] != blob_sha(previous[0])))):
            raise Blocked("science_catalogue_revision_invalid")
    topics = []
    for candidate in candidates:
        try:
            angle = angle_for(candidate, token, model, ask)
        except (ValueError, KeyError, TypeError, IndexError):
            continue
        topics.append({**candidate, **angle})
    if topics and open_store is not None:
        store_catalogue(store, topics, previous=previous)
    return {"candidates": len(candidates), "written": len(topics),
            "topics": [{"title": row["title"], "angle": row["angle"],
                         "sources": row["sources"], "photos": row["photos"]} for row in topics]}


def store_catalogue(store, topics, name=CATALOGUE_PATH, *, previous=None):
    """Publish the verified topics into the private store.

    The catalogue holds editorial topic material, so it stays in the private
    store next to the other private sources rather than in the public
    repository.
    """
    if not isinstance(topics, list) or not topics:
        raise ValueError("science_catalogue_empty")
    payload = json.dumps([{"title": row["title"], "angle": row["angle"],
                           "sources": row["sources"]} for row in topics],
                         ensure_ascii=False, sort_keys=True).encode()
    raw, rev = store.read(name) if previous is None else previous
    if raw == payload:
        return {"written": len(topics), "changed": False}
    store.write(name, payload, rev)
    return {"written": len(topics), "changed": True}


def main():
    import os

    from .editorial_routerai import call
    from .editorial_routerai_two_articles import chat_payload
    from .editorial_zen_cloud import GitHubStore

    api_key = os.environ.get("ROUTERAI_API_KEY", "")
    # A GitHub rerun cannot prove which replies were already charged before
    # a failed save. Dry discovery and a separate, new run remain available.
    if api_key.strip() and os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        raise Blocked("repeated_workflow_attempt_disabled")
    with open(DOMAINS, encoding="utf-8") as config:
        domains = json.load(config)["science_source_domains"]

    model = "anthropic/claude-sonnet-5.5"

    def ask(model, prompt):
        return call("/chat/completions", api_key,
                    {"model": model, **chat_payload(prompt, 600, "off")}, timeout=120)

    report = refresh_catalogue(domains, token=api_key, ask=ask if api_key else None, model=model,
                               open_store=lambda: GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN")))
    print(json.dumps({"candidates": report["candidates"], "written": report["written"],
                      "publication_authorized": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
