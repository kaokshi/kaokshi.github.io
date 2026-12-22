"""Film identity, source sufficiency and source provenance for stills for the cinema channel."""
from collections import OrderedDict
from datetime import date, datetime, timedelta
from functools import lru_cache, partial
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import quote, unquote, urlencode, urlsplit

from .editorial_commons_images import PlainText, asset_url_ok
from .editorial_memory import digest, read_json
from .editorial_no_repeat import cinema_search_key, normalize
from .editorial_http import Blocked, ProviderError, check_url, request
from .editorial_review import CINEMA_WRITER_EXCERPT, WRITER_EXCERPT, excerpt_key, source_reader, sources
from .movie_autonomous_research import (FILM_CLASSES, WIKIDATA_API, claim_ids, claim_values, fetch_json, label,
                                        linked_labels, matching_entity, movie_sources, release_dates, release_years)

FORMATS = {"retelling", "review", "critique", "plot_analysis"}
DETAILED = {"retelling", "plot_analysis"}
WIKI = ("wikimedia.org",)
STUDIO_DOMAINS = ("paramount.com", "universalpictures.com", "warnerbros.com", "sonypictures.com",
                  "20thcenturystudios.com", "searchlightpictures.com",
                  "disney.com", "a24films.com", "focusfeatures.com", "lionsgate.com", "bfi.org.uk",
                  "rogerebert.com", "rottentomatoes.com", "bbc.com", "independent.co.uk", "theguardian.com")
DISNEY_PRESS = "press.disney.co.uk"
DISNEY_IMAGE_CDN = "lumiere-a.akamaihd.net"
SEARCHLIGHT_PRESS = "press.searchlightpictures.com"
SEARCHLIGHT_IMAGE_CDN = "cdn.craft.cloud"
SEARCHLIGHT_MEDIA_ROOT = "/019dbb1d-e294-7306-bc26-5fd6f719e05c/assets/film/"
COMMONS_DOMAINS = ("commons.wikimedia.org", "upload.wikimedia.org")
COMMONS_MOVIE_FIELDS = "url|size|mime|extmetadata"
ARCHIVE_DOMAINS = ("archive.org",)
MAX_VIDEO_BYTES = 160_000_000
WIFI = "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/ru.wikipedia/all-access/"


_POLICY = json.loads((Path(__file__).resolve().parents[1] / "config/editorial_cinema_policy.json").read_text())
_REVIEW_SOURCES = Path(__file__).resolve().parents[1] / "config/editorial_cinema_review_sources.json"
MIN_RELEASE_YEAR = _POLICY["minimum_original_release_year"]
PREFERRED_RELEASE_YEARS = _POLICY["preferred_release_year_count"]


def eligible_year(year):
    return type(year) is int and MIN_RELEASE_YEAR <= year <= date.today().year


def read_cinema_index(raw, *, optional=False):
    """Do not resolve conflicting film identities or licence fields by JSON order."""
    duplicate = object()

    def fields(pairs):
        row = {}
        for key, value in pairs:
            if key in row:
                if not optional:
                    raise ValueError
                row[key] = duplicate
            else:
                row[key] = value
        return row

    def ambiguous(value):
        if isinstance(value, dict):
            return any(ambiguous(item) for item in value.values())
        if isinstance(value, list):
            return any(ambiguous(item) for item in value)
        return value is duplicate

    try:
        index = json.loads(raw, object_pairs_hook=fields)
        if not isinstance(index, dict):
            raise ValueError
        films = {}
        for qid, row in index.items():
            if (not re.fullmatch(r"Q[1-9][0-9]*", qid) or not isinstance(row, dict)
                    or row.get("qid", qid) != qid or row.get("film_id", qid) != qid
                    or type(row.get("year")) is not int or (optional and ambiguous(row))
                    or (not optional and row.get("source_page") is not None and not isinstance(row["source_page"], str))):
                if optional:
                    continue  # Keep unrelated kits in the supplemental library.
                raise ValueError
            films[qid] = row
        return films
    except (ValueError, TypeError, RecursionError):
        if optional:
            return {}
        raise Blocked("cinema_source_registry_invalid") from None


def wikidata_entity_id(binding):
    """Use a Wikidata entity URI, not an arbitrary identifier with a Q-number suffix."""
    if not isinstance(binding, dict) or binding.get("type", "uri") != "uri":
        return None
    value = binding.get("value")
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"https?://www\.wikidata\.org/entity/(Q[1-9][0-9]*)", value)
    return match[1] if match else None


def verify_original_year(year, film):
    years = film.get("years")
    if not isinstance(years, list) or not years or any(type(value) is not int for value in years):
        raise Blocked("film_original_release_unverified")
    original = min(years)
    if original < MIN_RELEASE_YEAR:
        raise Blocked("film_original_release_before_minimum")
    if year != original:
        raise Blocked("film_original_release_year_mismatch")
    return original


def verify_fresh_release(year, film):
    """Apply the article's release gate before archive download or new planning, never to paid replays."""
    today = date.today()
    if year > today.year:
        raise Blocked("film_release_not_confirmed")
    if year == today.year:
        dates = film.get("release_dates")
        for raw in dates if isinstance(dates, list) else ():
            if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
                continue
            try:
                released = date.fromisoformat(raw)
            except ValueError:
                continue
            if released.year == year and released <= today:
                break
        else:
            raise Blocked("film_release_not_confirmed")
    return verify_original_year(year, film)


def interest_signals(today=None):
    """Public audience-interest signal. Identity verification follows selection."""
    previous = (today or date.today()) - timedelta(days=2)
    url = WIFI + previous.strftime("%Y/%m/%d")
    try:
        rows = json.loads(request(url, WIKI, timeout=10, limit=2_000_000))["items"][0]["articles"]
    except (ProviderError, KeyError, IndexError, ValueError):
        return {"status": "unavailable", "articles": []}
    return {"status": "pageviews_available", "date": previous.isoformat(), "articles": [
        {"title": row["article"].replace("_", " "), "views": row["views"]}
        for row in rows[:140] if "(фильм" in row.get("article", "").casefold()
    ][:22]}


def recent_releases(today=None, *, fetch=None):
    end = today or date.today()
    start = end - timedelta(days=120)
    query = f'''SELECT DISTINCT ?film ?label ?release WHERE {{
      ?film wdt:P31 wd:Q11424; wdt:P577 ?release; rdfs:label ?label.
      FILTER(LANG(?label)="ru" && ?release >= "{start}T00:00:00Z"^^xsd:dateTime
             && ?release <= "{end}T23:59:59Z"^^xsd:dateTime)
      ?article schema:about ?film; schema:isPartOf <https://ru.wikipedia.org/>.
    }} ORDER BY DESC(?release) LIMIT 20'''
    try:
        raw = (fetch or request)("https://query.wikidata.org/sparql?" + urlencode({"query": query, "format": "json"}),
                      ("wikidata.org",), timeout=12, limit=800_000)
        rows = json.loads(raw)["results"]["bindings"]
    except (ProviderError, KeyError, TypeError, ValueError):
        return {"status": "unavailable", "films": []}
    if not isinstance(rows, list):
        return {"status": "unavailable", "films": []}
    # These are discovery hints only. Isolate a broken binding without
    # discarding healthy neighbours or admitting arbitrary Q-number suffixes.
    # The independent entity, original release and still checks remain mandatory.
    datetime_type = "http://www.w3.org/2001/XMLSchema#dateTime"
    films = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        qid = wikidata_entity_id(row.get("film"))
        label, release = row.get("label"), row.get("release")
        if not qid or not isinstance(label, dict) or not isinstance(release, dict):
            continue
        title, stamp = label.get("value"), release.get("value")
        if (not isinstance(title, str) or not title.strip() or label.get("xml:lang", "ru") != "ru"
                or label.get("type", "literal") != "literal"
                or release.get("type", "literal") not in ("literal", "typed-literal")
                or release.get("datatype", datetime_type) != datetime_type
                or not isinstance(stamp, str) or not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|\+00:00)", stamp)):
            continue
        try:
            day = datetime.fromisoformat(stamp).date()
        except ValueError:
            continue
        if start <= day <= end:
            films.append({"title": title, "date": day.isoformat(), "qid": qid})
    return {"status": "public_catalog_only", "films": films}


def _archive_reference(url):
    try:
        page = urlsplit(url) if isinstance(url, str) else None
        if (not page or page.scheme != "https" or page.username is not None or page.password is not None
                or page.port not in (None, 443) or page.query or page.fragment):
            raise Blocked("film_archive_identity_conflict")
        if page.hostname == "commons.wikimedia.org" and page.path.startswith("/wiki/File:"):
            filename = unquote(page.path.removeprefix("/wiki/File:"), errors="strict")
            if re.fullmatch(r"[^/\\\x00-\x1f]+\.(?:webm|ogv|mp4)", filename, re.I):
                return "P10", filename
        if page.hostname == "archive.org" and page.path.startswith("/details/"):
            identifier = page.path.removeprefix("/details/")
            if identifier not in (".", "..") and re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", identifier):
                return "P724", identifier
    except ValueError:
        pass
    raise Blocked("film_archive_identity_conflict")


def archive_film_identity(qid, film, get_json=fetch_json):
    """Resolve the exact catalogue QID without requiring a Russian Wikipedia page."""
    if not re.fullmatch(r"Q[1-9][0-9]*", qid or ""):
        raise Blocked("cinema_catalogue_qid_invalid")
    property_id, identifier = _archive_reference(film.get("source_page"))
    response = get_json(WIKIDATA_API, {"action": "wbgetentities", "ids": qid, "props": "claims|labels",
                                      "languages": "ru|en", "format": "json"})
    entities = response.get("entities") if isinstance(response, dict) else None
    movie = entities.get(qid) if isinstance(entities, dict) else None
    if not matching_entity(qid, movie):
        raise Blocked("film_archive_identity_conflict")
    matches = [name for name in claim_values(movie, property_id) if isinstance(name, str)]
    if property_id == "P10":
        identifier = identifier.replace("_", " ")
        matches = [name.replace("_", " ") for name in matches]
    if identifier not in matches or not FILM_CLASSES.intersection(claim_ids(movie, "P31")):
        raise Blocked("film_archive_identity_conflict")
    labels = movie.get("labels", {})
    if film["original_title"] != labels.get("en", {}).get("value"):
        raise Blocked("film_archive_title_conflict")
    directors, actors = claim_ids(movie, "P57")[:3], claim_ids(movie, "P161")[:8]
    if not directors or not actors:
        raise Blocked("film_metadata_incomplete")
    people = get_json(WIKIDATA_API, {"action": "wbgetentities", "ids": "|".join(dict.fromkeys(directors + actors)),
                                     "props": "labels", "languages": "ru|en", "format": "json"})["entities"]
    names = linked_labels(people, directors + actors)
    years = release_years(movie)
    resolved = {"qid": qid, "title": label(movie), "original_title": film["original_title"],
                "years": years, "release_dates": release_dates(movie),
                "directors": [names[q] for q in directors if names.get(q)],
                "cast": [names[q] for q in actors if names.get(q)]}
    if not resolved["directors"] or not resolved["cast"]:
        raise Blocked("film_metadata_incomplete")
    text = (f"Film: {resolved['original_title']}. Release dates (years): {', '.join(map(str, years))}. "
            f"Directors: {', '.join(resolved['directors'])}. Cast: {', '.join(resolved['cast'])}.")
    return {"film": resolved, "documents": [{"url": "https://www.wikidata.org/wiki/" + qid,
                                               "text": text, "kind": "structured_catalogue"}]}


def _commons_movie_path(url, host):
    if not asset_url_ok(url):
        return ""
    link = urlsplit(url)
    if link.hostname != host or link.query or link.fragment:
        return ""
    try:
        return unquote(link.path, errors="strict").replace(" ", "_")
    except ValueError:
        return ""


def matching_commons_movie(filename, page, item, *, expected_rights=()):
    """Bind the title, file page and exact original upload, including a re-read of a selected video."""
    expected = filename.replace(" ", "_")
    title = page.get("title")
    types = {"webm": ("video/webm",), "ogv": ("video/ogg", "application/ogg"), "mp4": ("video/mp4",)}
    if (page.get("ns") != 6 or "missing" in page or "invalid" in page or not isinstance(title, str)
            or title.replace(" ", "_") != "File:" + expected
            or item.get("mime") not in types.get(filename.rsplit(".", 1)[-1].lower(), ())
            or type(item.get("size")) is not int or not 0 < item["size"] <= MAX_VIDEO_BYTES):
        return False
    commons, upload = COMMONS_DOMAINS
    page_path = _commons_movie_path(item.get("descriptionurl"), commons)
    upload_path = _commons_movie_path(item.get("url"), upload)
    match = re.fullmatch(r"/wikipedia/commons/[0-9a-f]/[0-9a-f]{2}/([^/]+)", upload_path, re.I)
    if not match or match[1] != expected or page_path != "/wiki/File:" + expected:
        return False
    return all(isinstance(row, dict) and _commons_movie_path(row.get("asset_url"), upload) == upload_path
               for row in expected_rights)


def commons_video_rights(metadata):
    fields = ("LicenseShortName", "LicenseUrl", "Restrictions", "AttributionRequired")
    if not isinstance(metadata, dict) or any(
            key in metadata and (not isinstance(metadata[key], dict)
                                 or not isinstance(metadata[key].get("value"), str)) for key in fields):
        return None

    def field(key):
        value = metadata.get(key, {}).get("value", "")
        return value if value.strip() else ""

    if field("Restrictions") or field("AttributionRequired").strip().casefold() not in ("", "false", "0", "no"):
        return None
    label = field("LicenseShortName")
    license_url = field("LicenseUrl").replace("http://", "https://")
    if label in {"Public domain", "Public Domain"}:
        public_domain = "https://commons.wikimedia.org/wiki/Commons:Licensing#Public_domain"
        if license_url and license_url.rstrip("/") not in (
                public_domain, "https://creativecommons.org/publicdomain/mark/1.0"):
            return None
        license_url = public_domain
    elif (label.upper(), license_url) != ("CC0-1.0", "https://creativecommons.org/publicdomain/zero/1.0/"):
        return None
    return {"license": label, "license_url": license_url}


def archive_access_allowed(record):
    if not isinstance(record, dict):
        return False
    for key in ("access-restricted-item", "is_dark", "private"):
        if key in record and str(record[key]).strip().casefold() not in ("false", "0", "no"):
            return False
    return True


def archive_movie_files(item, identifier):
    """Eligible MP4s only. Two contradictory entries must not name the same download."""
    files = item.get("files") if archive_access_allowed(item) else None
    if not isinstance(files, list):
        return []
    sizes = {}
    for entry in files:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[^/\\\x00-\x1f]{1,230}\.mp4", name, re.I):
            continue
        if re.search(r"(?:excerpt|trailer|preview|\bpart 0*[1-9][0-9]*\b)", re.sub(r"[\s_.-]+", " ", name), re.I):
            continue
        digits = str(entry.get("size", "")).lstrip("0")
        size = (int(digits) if 0 < len(digits) <= len(str(MAX_VIDEO_BYTES))
                and digits.isascii() and digits.isdecimal() else 0)
        if not archive_access_allowed(entry) or size > MAX_VIDEO_BYTES or sizes.get(name, size) != size:
            size = 0
        sizes[name] = size
    return [(size, name, f"https://archive.org/download/{identifier}/{quote(name, safe='')}")
            for name, size in sizes.items() if size]


def internet_archive_rights(meta):
    if not archive_access_allowed(meta) or not isinstance(meta.get("licenseurl"), str):
        return None
    license_url = meta["licenseurl"].replace("http://", "https://").rstrip("/") + "/"
    labels = {"https://creativecommons.org/publicdomain/mark/1.0/": "Public Domain Mark",
              "https://creativecommons.org/publicdomain/zero/1.0/": "CC0 1.0"}
    if license_url not in labels:
        return None
    return {"license": labels[license_url], "license_url": license_url}


def _archive_response(url, domains, limit):
    raw = request(url, domains, limit=limit)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise Blocked("film_archive_identity_conflict") from None
    if not isinstance(data, dict) or "error" in data:
        raise Blocked("film_archive_identity_conflict")
    return raw, data


def archive_source_record(url, *, expected_rights=()):
    property_id, identifier = _archive_reference(url)
    if property_id == "P10":
        params = urlencode({"action": "query", "titles": "File:" + identifier,
                            "prop": "imageinfo", "iiprop": COMMONS_MOVIE_FIELDS if expected_rights else "extmetadata",
                            "formatversion": 2, "format": "json"})
        raw, data = _archive_response("https://commons.wikimedia.org/w/api.php?" + params, COMMONS_DOMAINS, 1_000_000)
        query = data.get("query")
        pages = query.get("pages") if isinstance(query, dict) else None
        if not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict):
            raise Blocked("film_archive_identity_conflict")
        entry = pages[0]
        title, info = entry.get("title"), entry.get("imageinfo")
        if (entry.get("ns") != 6 or "missing" in entry or "invalid" in entry or not isinstance(title, str)
                or title.replace("_", " ") != "File:" + identifier.replace("_", " ")
                or not isinstance(info, list) or len(info) != 1 or not isinstance(info[0], dict)):
            raise Blocked("film_archive_identity_conflict")
        if expected_rights and not matching_commons_movie(identifier, entry, info[0], expected_rights=expected_rights):
            raise Blocked("film_archive_asset_unavailable")
        metadata = info[0].get("extmetadata")
        rights = commons_video_rights(metadata)
        if not rights:
            raise Blocked("film_archive_rights_conflict")
        fields = [metadata[key].get("value", "") for key in ("ImageDescription", "DateTimeOriginal", "Artist")
                  if isinstance(metadata.get(key), dict)]
    else:
        raw, data = _archive_response("https://archive.org/metadata/" + identifier, ARCHIVE_DOMAINS, 2_000_000)
        metadata = data.get("metadata")
        if (not isinstance(metadata, dict) or metadata.get("identifier") != identifier
                or metadata.get("mediatype") != "movies"):
            raise Blocked("film_archive_identity_conflict")
        rights = internet_archive_rights(metadata)
        if not rights or not archive_access_allowed(data):
            raise Blocked("film_archive_rights_conflict")
        if expected_rights:
            allowed = {url for _, _, url in archive_movie_files(data, identifier)}
            if any(not isinstance(row, dict) or not isinstance(row.get("asset_url"), str)
                   or row["asset_url"] not in allowed for row in expected_rights):
                raise Blocked("film_archive_asset_unavailable")
        title = metadata.get("title")
        if not isinstance(title, str) or not title.strip():
            raise Blocked("film_archive_description_missing")
        fields = [metadata.get(key, "") for key in ("description", "date", "creator")]
    if any(not isinstance(row, dict) or row.get("license_url") != rights["license_url"]
           or str(row.get("license")).casefold() != rights["license"].casefold() for row in expected_rights):
        raise Blocked("film_archive_rights_conflict")
    parser = PlainText()
    for field in fields:
        parser.feed(" " + str(field))
    text = " ".join("".join(parser.data).split())
    if len(text) < 25:
        raise Blocked("film_archive_description_missing")
    return {"url": url, "status": "accessible", "text": title + "\n" + text[:10_000],
            "body_sha256": digest(raw), "kind": "archive_media_metadata"}


def review_source_urls(film, registry=None):
    if registry is None:
        registry = json.loads(_REVIEW_SOURCES.read_bytes())
    entry = registry.get(film["qid"], {})
    if entry.get("year") != film["year"] or entry.get("original_title") != film["original_title"]:
        return []
    return list(dict.fromkeys(entry["urls"]))


def registered_press_ids():
    """Known kits can also seed a new plan when the rolling catalogue is empty."""
    registry = json.loads(_REVIEW_SOURCES.read_bytes())
    return [qid for qid, row in registry.items()
            if eligible_year(row["year"]) and any(urlsplit(url).hostname == SEARCHLIGHT_PRESS
                                                 for url in row["urls"])]


def title_key(value):
    """Match complete title words, including non-Latin originals."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", text))


def validate_evidence_binding(plan, result):
    """Check a fresh or frozen result without fetching or rewriting paid inputs."""
    if not isinstance(plan, dict) or not isinstance(result, dict) or not isinstance(result.get("film"), dict):
        raise Blocked("cinema_evidence_checkpoint_invalid")
    film = result["film"]
    qid, year = plan.get("qid"), plan.get("year")
    title = title_key(plan.get("original_title"))
    if (not isinstance(qid, str) or not re.fullmatch(r"Q[1-9][0-9]*", qid) or film.get("qid") != qid
            or not title or title_key(film.get("original_title")) != title
            or not eligible_year(year) or type(film.get("year")) is not int or film["year"] != year):
        raise Blocked("cinema_evidence_identity_mismatch")
    verify_original_year(year, film)
    requested, spoilers = plan.get("format"), result.get("spoilers")
    if (not isinstance(requested, str) or requested not in FORMATS or type(plan.get("spoilers")) is not bool
            or type(spoilers) is not bool or (spoilers and not plan["spoilers"])
            or result.get("detailed_plot_evidence", False) is not spoilers
            or result.get("format") != ("review" if requested in DETAILED and not spoilers else requested)):
        raise Blocked("cinema_evidence_mode_mismatch")
    records = result.get("records")
    if (not isinstance(records, list) or len(records) < (3 if spoilers else 2)
            or any(not isinstance(row, dict) or row.get("status") != "accessible"
                   or not isinstance(row.get("url"), str) or not row["url"].strip()
                   or not isinstance(row.get("text"), str) or not row["text"].strip() for row in records)
            or records[0]["url"] != "https://www.wikidata.org/wiki/" + qid):
        raise Blocked("cinema_evidence_records_invalid")


def _mentions(text, names, minimum=1, *, key=cinema_search_key):
    # Keep combining signs during fresh source checks: e.g. कला and कली
    # are different words. Marks alone must not satisfy the old length gate.
    excerpt = " " + key(text) + " "
    return any(len(title_key(name)) >= minimum and " " + name + " " in excerpt for name in names)


# A review and a still can name the same remake as "Title (2001 film)"
# or "Title (фильм, 2001)". Do not infer editions from arbitrary prose.
_EDITION_DATE = r"(?:фильм\s*,\s*)?((?:18|19|20)\d{2})(?:\s+(?:film|movie))?"
_EDITION_YEAR = re.compile(rf"\(\s*{_EDITION_DATE}\s*\)|\[\s*{_EDITION_DATE}\s*\]", re.I)
_PART_NUMBER = re.compile(r"[0-9]{1,3}|ii|iii|iv|vi{0,3}|ix|xi{0,3}")
_PART_LABEL = re.compile(r"part|chapter|episode|vol(?:ume)?|часть|глава|эпизод|том")

# Restrict written ordinals and ambiguous "I" to explicit consecutive
# installment labels before a parenthesized release year. A sentence break
# or metadata separator before the label must not disqualify an earlier title.
_LABELLED_INSTALLMENT = re.compile(
    r"(?<=\w)(?:[ \t]*[:\-–—][ \t]*|[ \t]+)"
    r"(?:part|chapter|episode|vol(?:ume)?|часть|глава|эпизод|том)[ \t]+"
    r"(?:i|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"перв(?:ый|ая)|втор(?:ой|ая)|трет(?:ий|ья)|четв[её]рт(?:ый|ая))$",
    re.I,
)


def _conflicting_editions(text, year):
    """Word ends belonging to another explicit edition, not an entire review."""
    text = unicodedata.normalize("NFKC", text)
    blocked = set()
    offset = end = 0
    for marker in _EDITION_YEAR.finditer(text):
        prefix = text[offset:marker.start()].rstrip()
        words = cinema_search_key(prefix).split()
        end += len(words)
        offset = marker.start()  # Count this year as a word in the next slice.
        if not words or prefix.endswith(("©", "|", ";")):
            continue
        if int(marker[1] or marker[2]) != year:
            blocked.add(end)
        # Only an explicit numbered edition adjacent to a year, not ordinary
        # numbers in the article. A full title ending in "II" still matches.
        if _PART_NUMBER.fullmatch(words[-1]):
            blocked.add(end - 1)
            if len(words) > 1 and _PART_LABEL.fullmatch(words[-2]):
                blocked.add(end - 2)
        elif len(words) >= 3 and _PART_LABEL.fullmatch(words[-2]) and _LABELLED_INSTALLMENT.search(prefix):
            blocked.add(end - 2)
    return blocked


def _title_in_window(text, names, limit, minimum=1, *, year):
    """Recheck a full-page match within the unchanged writer excerpt."""
    # A year or part just beyond the cutoff may disqualify a title inside.
    # Never *add* a positive mention from outside the writer's excerpt.
    blocked = _conflicting_editions(text, year)
    if len(text) <= limit and not blocked:
        return True
    # A cutoff in "Fixtures" must not create a mention of "Fixture",
    # even if a genuine title appears later in the footer.
    def word_part(char):
        return char.isalnum() or unicodedata.category(char).startswith("M")

    excerpt = unicodedata.normalize("NFKC", text[:limit])
    if len(text) > limit and word_part(unicodedata.normalize("NFKC", text[limit])[0]):
        end = len(excerpt)
        while end and word_part(excerpt[end - 1]):
            end -= 1
        excerpt = excerpt[:end]
    if not blocked:
        return _mentions(excerpt, names, minimum)
    words = cinema_search_key(excerpt).split()
    for name in names:
        if len(title_key(name)) < minimum:
            continue
        title = name.split()
        size = len(title)
        if any(end not in blocked and words[end - size:end] == title for end in range(size, len(words) + 1)):
            return True
    return False


DISNEY_RELEASE_IMPRINTS = {"20thcenturystudios.com", "searchlightpictures.com"}


def _standalone_disney_assets(row):
    # The UK portal has galleries outside /gallery/, such as /lightyear-assets.
    if row.get("kind") in {"archive_media_metadata", "structured_catalogue"}:
        return False
    page = urlsplit(row["url"])
    host = page.hostname or ""
    return ((host == DISNEY_PRESS or host.endswith("." + DISNEY_PRESS))
            and re.fullmatch(r"/[a-z0-9][a-z0-9-]*-assets/?", unquote(page.path).casefold()) is not None)


def _publisher(row, *, group_studios=True):
    """Group release publishers; photo galleries never supply independent text."""
    if row.get("kind") in {"archive_media_metadata", "structured_catalogue"}:
        return None
    page = urlsplit(row["url"])
    path = unquote(page.path).casefold()
    if {"gallery", "galleries"}.intersection(path.split("/")):
        return None
    host = page.hostname or ""
    if host == DISNEY_PRESS or host.endswith("." + DISNEY_PRESS):
        if _standalone_disney_assets(row):
            return None
        return "disney.com"
    domain = next((name for name in STUDIO_DOMAINS if host == name or host.endswith("." + name)), None)
    if group_studios and domain in DISNEY_RELEASE_IMPRINTS:
        return "disney.com"
    return domain


def _independent_pair_first(rows, *, limit, visible):
    # The writer sees only three records, one of which is the film catalogue.
    # A later publisher cannot substantiate the article unless it reaches this window.
    excerpts = [excerpt_key(row.get("text"), limit) for row in rows]
    rejection = None
    for i, first in enumerate(rows):
        publisher = _publisher(first)
        if not publisher:
            continue
        for j, second in enumerate(rows[i + 1:], i + 1):
            other = _publisher(second)
            if not other:
                continue
            if other == publisher:
                if (publisher == "disney.com"
                        and _publisher(first, group_studios=False) != _publisher(second, group_studios=False)):
                    # Tightening independence cannot turn a previous hard
                    # excerpt/edition failure into a paid shortage fallback.
                    rejection = ("cinema_review_publisher_not_independent"
                                 if first["url"] in visible and second["url"] in visible
                                 else "cinema_review_title_outside_excerpt")
                continue
            if first.get("body_sha256") and first["body_sha256"] == second.get("body_sha256"):
                continue
            if first["url"] not in visible or second["url"] not in visible:
                rejection = "cinema_review_title_outside_excerpt"
                continue
            # Syndicated text can have different HTML and raw digests.
            # Keep looking for a distinct, already fetched alternative.
            if not excerpts[i] or not excerpts[j] or excerpts[i] == excerpts[j]:
                rejection = "cinema_review_excerpt_duplicate"
                continue
            # Deduplicate after finding the pair: a syndicated first
            # copy must not hide a distinct second article from that outlet.
            ordered = [first, second] + [row for k, row in enumerate(rows)
                                        if k not in (i, j) and row["url"] in visible]
            unique = {}
            for row in ordered:
                unique.setdefault(row.get("body_sha256") or row["url"], row)
            return list(unique.values()), None
    return [], rejection


def review_source_reader(*, assets=None):
    """Reuse only eligible press HTML in the current article's evidence pass."""
    prior = assets.review_page if isinstance(assets, CinemaAssets) else None
    return partial(sources, reader=source_reader((*STUDIO_DOMAINS, DISNEY_PRESS), prior_page=prior))


def _registered_titled_sources(film, fetch, registry, prefetched):
    urls = review_source_urls(film, registry)[:5]
    # The plan can already contain the registered review URLs. Do not fetch
    # a duplicate page or retry a refusal in the same verification pass.
    known = {row["url"]: row for row in prefetched if row["url"] in urls}
    missing = [url for url in urls if url not in known]
    if missing:
        known.update((row["url"], row) for row in fetch(missing, (*STUDIO_DOMAINS, DISNEY_PRESS))
                     if row["url"] in missing)
    title = cinema_search_key(film["original_title"])
    return [row for url in urls if (row := known.get(url)) and row["status"] == "accessible"
            and _mentions(row["text"], [title])]


def review_sources(film, fetch=sources, *, registry=None, prefetched=()):
    """Fetch editorial sources for the exact film, independent of the still gallery."""
    return [row for row in _registered_titled_sources(film, fetch, registry, prefetched) if _publisher(row)]


# Editorial evidence uses the first document (credits), never the optional
# Wikipedia plot. Detailed plots still need two independent approved sources.
_film_metadata = partial(movie_sources, include_plot=False)


def evidence(plan, rights_registry, resolver=_film_metadata, fetch=None, *, require_review_sources=0):
    film_title, year = plan.get("film_title"), plan.get("year")
    if (not isinstance(film_title, str) or not 2 <= len(film_title.strip()) <= 100
            or type(year) != int
            or plan.get("format") not in FORMATS or type(plan.get("spoilers")) != bool):
        raise Blocked("cinema_plan_missing_exact_identity_or_format")
    if year < MIN_RELEASE_YEAR:
        raise Blocked("film_original_release_before_minimum")
    qid = plan.get("qid")
    archive_row = rights_registry.get(qid, {})
    initial = (archive_film_identity(qid, archive_row) if archive_row.get("source_page") else
               resolver("discover", {"topic": f"«{film_title}» ({year})"}))
    identity = initial["film"]
    verify_fresh_release(year, identity)
    if not identity["directors"] or not identity["cast"]:
        raise Blocked("film_metadata_incomplete")
    if plan.get("qid") and plan["qid"] != identity["qid"]:
        raise Blocked("movie_catalog_id_conflict")
    # https://movies.disney.com/snow-white-2025 uses both the release label
    # and the full title. Keep the catalogue key for stills and reviews only
    # if this exact record confirms both. Never strip studio prefixes globally.
    if (plan.get("qid") == identity["qid"] == "Q27660145" and year == 2025
            and plan.get("original_title") == "Snow White" and film_title in ("Snow White", identity["title"])
            and identity["original_title"] in ("Disney's Snow White", "Disney’s Snow White")
            and initial.get("verified_english_titles") == ("Snow White", identity["original_title"])):
        identity = {**identity, "wikidata_work_title": identity["original_title"],
                    "original_title": plan["original_title"]}
    if plan.get("original_title") and (not title_key(plan["original_title"])
                                       or cinema_search_key(plan["original_title"]) !=
                                       cinema_search_key(identity["original_title"])):
        raise Blocked("movie_original_title_conflict")
    approved = rights_registry.get(identity["qid"], {})
    submitted = plan.get("sources", [])
    public_urls = [url for url in submitted if isinstance(url, str)] if isinstance(submitted, list) else []
    trusted = [row for row in approved.get("plot_sources", []) if row.get("reviewed") is True
               and row.get("version_year") == year and row.get("kind") == "complete_plot"]
    deep_urls = [row["url"] for row in trusted]
    stills = registered_stills({**identity, "year": year}, rights_registry)
    press_urls = [row["source_page"] for row in stills if urlsplit(row["source_page"]).hostname == DISNEY_PRESS]
    if fetch is None:
        fetch = review_source_reader()
    fetched = fetch(list(dict.fromkeys([*deep_urls, *public_urls, *press_urls])), (*STUDIO_DOMAINS, DISNEY_PRESS))
    names = [cinema_search_key(identity["title"]), cinema_search_key(identity["original_title"])]
    sources_ok = [row for row in fetched if row["status"] == "accessible" and _mentions(row["text"], names, 4)]
    limit = CINEMA_WRITER_EXCERPT if require_review_sources else WRITER_EXCERPT
    visible = {row["url"] for row in sources_ok if _title_in_window(row["text"], names, limit, 4, year=year)}
    if archive_source := approved.get("source_page"):
        expected = [row for row in stills if row["source_page"] == archive_source
                    and row["source_type"] in {"commons_film", "internet_archive_film"}]
        sources_ok.append(archive_source_record(archive_source, expected_rights=expected))
        visible.add(archive_source)  # Verified metadata, never a plot publisher.
    plots = [row for row in sources_ok if row["url"] in deep_urls and len(row["text"]) > 1200 and _publisher(row)]
    deep, rejected_plot = _independent_pair_first(plots, limit=limit, visible=visible)
    if require_review_sources and plan["spoilers"] and not deep and not rejected_plot:
        # A title-mark collision used to count as an independent plot. Its
        # removal must not trigger another fetch. Recheck only the old pair
        # boundary; never append a rejected row to visible sources.
        old = [title_key(identity["title"]), title_key(identity["original_title"])]
        collisions = [r for r in fetched if r["status"] == "accessible" and r["url"] in deep_urls
                      and r["url"] not in visible and r not in plots and _publisher(r)
                      and _mentions(r["text"], old, 4, key=title_key) and len(r["text"]) > 1200]
        if collisions:
            _, rejected_plot = _independent_pair_first(plots + collisions, limit=limit, visible=visible)
    # Never infer complete event coverage from the length of a trailer or synopsis.
    permitted_detail = bool(deep) and plan["spoilers"]
    output_format = plan["format"] if plan["format"] not in DETAILED or permitted_detail else "review"
    spoiler_mode = plan["spoilers"] and permitted_detail
    result = [{"status": "accessible", **initial["documents"][0]}]
    film = {**identity, "year": year}
    if require_review_sources and not spoiler_mode:
        # A newly disqualified plot pair must not cause another lookup or
        # paid film replacement. Downgrade using the existing evidence only.
        registered = [] if rejected_plot and plan["spoilers"] else _registered_titled_sources(film, fetch, None, fetched)
        visible.update(row["url"] for row in registered if _title_in_window(row["text"], [names[1]], limit, year=year))
        seen = {row["url"] for row in registered}
        candidates = registered + [row for row in sources_ok if row["url"] not in seen]
        editorial = [row for row in candidates if _publisher(row)]
        if require_review_sources == 2:
            editorial, rejection = _independent_pair_first(editorial, limit=limit, visible=visible)
            if rejection:
                raise Blocked(rejection)
        elif require_review_sources == 1 and editorial:
            editorial = [row for row in editorial if row["url"] in visible]
            if not editorial:
                raise Blocked("cinema_review_title_outside_excerpt")
        if not editorial or require_review_sources not in (1, 2):
            # A newly disqualified gallery is a known source mismatch, not a
            # shortage that may spend on replacing the film. Real reviews
            # found above still take precedence over this diagnostic.
            media = [row for row in candidates if _standalone_disney_assets(row)]
            if require_review_sources in (1, 2) and media:
                raise Blocked("cinema_review_media_not_independent" if any(
                    row["url"] in visible for row in media) else "cinema_review_title_outside_excerpt")
            raise Blocked("cinema_review_source_depth_missing")
        result.extend(editorial[:4])
    else:
        if not sources_ok:
            raise Blocked("film_independent_source_unavailable")
        sources_ok = [row for row in sources_ok if row["url"] in visible]
        if not sources_ok:
            raise Blocked("cinema_review_title_outside_excerpt")
        result.extend(deep if spoiler_mode else sources_ok[:4])
    return {"film": film, "format": output_format, "spoilers": spoiler_mode,
            "detailed_plot_evidence": permitted_detail, "records": result}


NON_SCENE_MARKER = re.compile(
    r"(?<![a-z0-9])(?:logo|poster|key[ _-]?art|title[ _-]?(?:card|treatment|sequence)|"
    r"teasers?|trailers?|trl|promo|tt|tl|behind[ _-]the[ _-]scenes|photocall|red[ _-]carpet|"
    r"on[ _-](?:the[ _-])?set|premiere|press[ _-]conference|making[ _-]of|bts)(?![a-z0-9])",
    re.I,
)


_STILL_TITLE = re.compile(r"\b(?:stills? (?:from|of)|frame from|screen[ -]?(?:shot|cap|grab) from|"
                          r"(?:кино)?кадр из (?:кино)?фильма)\b|(?:film|movie) still\s*:", re.I)
_STILL_PART = re.compile(r"(?:[0-9]{1,3}|ii|iii|iv|vi{0,3}|ix|xi{0,3}|part|chapter|episode|vol(?:ume)?|"
                         r"часть|глава|эпизод|том)\b")
_STILL_CREDIT = re.compile(r"©|\||\b(?:photo(?:graph)?s? by|courtesy of|copyright)\b|"
                           r"[,;]\s*(?:with|featuring|starring|directed by|с участием)\b", re.I)


def still_title_consistent(title, caption, year=None, *, cast=False):
    """Check a named film, not just a prefix shared with a sequel, on discovery only."""
    expected = cinema_search_key(title)
    if not expected or not isinstance(caption, str):
        return False
    label = " ".join(unicodedata.normalize("NFKC", caption).split())
    if not cast:
        marker = _STILL_TITLE.search(label)
        if not marker:
            # Neutral descriptions are fine; an explicit part number after
            # the title is not (e.g. "North II (2024), film still").
            if type(year) is int:
                # The copyright year does not override a conflicting edition
                # directly attached to the title. Don't infer a date from
                # ordinary numbers, a cast credit or words within the title.
                subject = _STILL_CREDIT.split(label, maxsplit=1)[0]
                for match in _EDITION_YEAR.finditer(subject):
                    if int(match[1] or match[2]) != year:
                        prefix = cinema_search_key(subject[max(0, match.start() - 512):match.start()])
                        if (" " + prefix).endswith(" " + expected):
                            return False
            tail = (" " + cinema_search_key(label) + " ").partition(" " + expected + " ")[2]
            return not _STILL_PART.match(tail)
        label = label[marker.end():]
        if _STILL_TITLE.search(label):
            return False
    subject = _STILL_CREDIT.split(label, maxsplit=1)[0].strip()
    if type(year) is int:
        subject = re.sub(rf"\s+(?:\({year}\)|\[{year}\])[.,;]?$", "", subject)
    name = cinema_search_key(subject)
    if cast:
        return (" " + name).endswith(" in " + expected)
    prefixes = ["", "the film ", "the movie "]
    if type(year) is int:
        prefixes.extend((f"the {year} film ", f"the {year} movie "))
    return any(name == prefix + expected for prefix in prefixes)


def press_scene_candidate(asset_url, *labels):
    try:
        filename = unquote(urlsplit(asset_url).path).rsplit("/", 1)[-1]
        return not NON_SCENE_MARKER.search(" ".join((filename, *labels)))
    except (TypeError, ValueError):
        return False


PRIVATE_STILL_KINDS = {"licensed_still", "commons_still"}


def current_still_grant(permitted_use, valid_through):
    """Use the same inclusive grant boundary for intake and a fresh paid review."""
    try:
        return permitted_use == "dzen_editorial" and date.fromisoformat(valid_through) >= date.today()
    except (TypeError, ValueError):
        return False


def reviewed_source(row, film):
    """Private, exact-title asset references. No arbitrary URL is fetched.
    An evidence record does not change the project's legal clearance status."""
    if (row.get("qid") != film["qid"] or not re.fullmatch(r"Q[1-9]\d*", film["qid"])
            or row.get("year") != film["year"] or row.get("original_title") != film["original_title"]
            or row.get("asset_kind") != "film_still" or not eligible_year(row["year"])
            or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("sha256", "")))
            or row.get("private_path") != f"sources/cinema/{film['qid']}/{row['sha256']}.jpg"
            or not all(isinstance(row.get(k), str) and row[k].strip() for k in (
                "scene", "attribution", "license", "source_page", "asset_url", "license_url"))):
        return False
    try:
        # Never pass temporary download tokens, account links or agreement
        # documents into a public provenance record.
        for key in ("source_page", "asset_url", "license_url"):
            url = urlsplit(row[key])
            if (url.scheme != "https" or not url.hostname or url.username or url.password
                    or url.port not in (None, 443) or url.query or url.fragment):
                return False
        if not press_scene_candidate(row["asset_url"], row["scene"]):
            return False
        if row["source_type"] == "licensed_still":
            return current_still_grant(row.get("permitted_use"), row.get("valid_through"))
        from .editorial_images import LICENSES
        return (urlsplit(row["source_page"]).hostname == "commons.wikimedia.org"
                and urlsplit(row["asset_url"]).hostname == "upload.wikimedia.org"
                and row["license_url"] == LICENSES.get(row["license"]))
    except (ValueError, KeyError, TypeError):
        return False


def registered_stills(film, registry):
    return [row for row in registry.get(film["qid"], {}).get("stills", [])
            if isinstance(row, dict) and isinstance(row.get("source_type"), str)
            and isinstance(row.get("sha256"), str)
            and row.get("qid", film["qid"]) == film["qid"]
            and row.get("film_id", film["qid"]) == film["qid"]
            and row.get("year") == film["year"] and row.get("original_title") == film["original_title"]
            and re.fullmatch(r"[a-f0-9]{64}", str(row.get("sha256", "")))
            and all(isinstance(row.get(k), str) and row[k].strip()
                    for k in ("source_page", "asset_url", "scene"))
            and (row.get("source_type") in {"official_press", "rights_holder", "commons_film", "internet_archive_film"}
                 or row.get("source_type") in PRIVATE_STILL_KINDS and reviewed_source(row, film))
            and (row["source_type"] not in {"official_press", "rights_holder"}
                 or press_scene_candidate(row["asset_url"], row["scene"]))]


def still_routes(rows):
    """One logical frame can have several independently verified locations."""
    groups = {}
    for row in rows:
        sources = groups.setdefault(row["sha256"], {})
        route = (row.get("source_type"), row.get("source_page"), row.get("asset_url"))
        if len(sources) == 3 and row.get("source_type") in PRIVATE_STILL_KINDS and not any(
                existing.get("source_type") in PRIVATE_STILL_KINDS for existing in sources.values()):
            # A long list of public mirrors must not crowd out a reviewed
            # local copy. Verification of its bytes is still mandatory.
            sources.popitem()
        if len(sources) < 3:
            sources.setdefault(route, row)
    return {sha: list(sources.values()) for sha, sources in groups.items()}


# Match the existing per-gallery record budget. Only the optional local
# rescue is bounded here; the ordinary scan retains its original behaviour.
MAX_STILL_REPAIR = 24


def distinct_still_indices(signatures, minimum):
    """Earliest compatible subset of already decoded pHashes, or no rescue."""
    if not 0 < minimum <= len(signatures) <= MAX_STILL_REPAIR:
        return ()
    values = tuple(int(signature, 16) for signature in signatures)

    @lru_cache(maxsize=1024)
    def select(remaining, need):
        if not need:
            return ()
        for pos in range(len(remaining) - need + 1):
            current = remaining[pos]
            later = tuple(i for i in remaining[pos + 1:] if (values[current] ^ values[i]).bit_count() > 6)
            tail = select(later, need - 1)
            if tail is not None:
                return (current, *tail)
        return None

    return select(tuple(range(len(values))), minimum) or ()


def _usable_still_rows(film, registry, private_read, minimum, downloader, *, fresh):
    candidates = still_routes(registered_stills(film, registry))
    if len(candidates) < minimum:
        return []

    from imagehash import phash

    from .editorial_images import decode_candidate

    signatures, sample = [], {}
    for sha, routes in candidates.items():
        for row in routes:
            try:
                raw, _ = fetch_still(row, film, downloader, private_read=private_read)
                image, _ = decode_candidate(raw)
                break
            except (Blocked, TypeError, ValueError, OSError):
                continue
        else:
            continue
        signature = phash(image)
        if fresh and len(sample) < MAX_STILL_REPAIR:
            sample.setdefault(str(signature), sha)
        if any(signature - previous <= 6 for previous in signatures):
            continue
        signatures.append(signature)
        if len(signatures) >= minimum:
            return registry[film["qid"]]["stills"]
    if not fresh:
        return []
    # Similarity is not transitive: A can block B and C even if B and C
    # are distinct. Pin the actual solution (including registration mirrors)
    # so a later scene ranking cannot put the rejected blocker back.
    shas = tuple(sample.values())
    return [row for i in distinct_still_indices(sample, minimum) for row in candidates[shas[i]]]


def has_usable_stills(film, registry, *, private_read, minimum=7, downloader=request):
    """Read-only check. Never reinterpret or rewrite an existing plan."""
    return bool(_usable_still_rows(film, registry, private_read, minimum, downloader, fresh=False))


def prepare_fresh_stills(film, registry, *, private_read, minimum=7, downloader=request):
    """Repair only a new, unpaid snapshot; leave healthy and failed sets intact."""
    rows = _usable_still_rows(film, registry, private_read, minimum, downloader, fresh=True)
    if not rows:
        return False
    registry[film["qid"]]["stills"] = rows
    return True


def still_candidates(scene, film, registry):
    query = set(normalize(scene["subject"]).split())
    groups = still_routes(registered_stills(film, registry))
    return sorted((row for routes in groups.values() for row in routes), key=lambda row: -len(
        query & set(normalize(row["scene"]).split())))


def searchlight_still_asset(source_page, asset_url):
    check_url(source_page, (SEARCHLIGHT_PRESS,))
    check_url(asset_url, (SEARCHLIGHT_IMAGE_CDN,))
    page, asset = urlsplit(source_page), urlsplit(asset_url)
    slug = page.path.removeprefix("/")
    if (page.hostname != SEARCHLIGHT_PRESS or asset.hostname != SEARCHLIGHT_IMAGE_CDN
            or not re.fullmatch(r"[a-z0-9-]+", slug) or page.query or page.fragment or asset.query or asset.fragment
            or not re.fullmatch(re.escape(SEARCHLIGHT_MEDIA_ROOT + slug + "/") + r"[A-Za-z0-9_.-]+\.jpe?g",
                                asset.path, re.IGNORECASE)):
        raise Blocked("film_press_asset_outside_gallery")


CINEMA_GALLERY_ROUNDS = (3, 4, 5, 6, 7)
CREATOR_RECOVERY_ARTICLE = "agent:fd93b4ab-8f22-47f8-a583-7e61c0a680fd/cinema/1"
CREATOR_STUDIO_GALLERY = "cinema-creator-studio-gallery"
CREATOR_STUDIO_PAGE = "https://www.20thcenturystudios.com/movies/the-creator"


def creator_studio_registry(film):
    if (film["original_title"], film["year"]) != ("The Creator", 2023):
        raise Blocked("film_still_identity_mismatch")
    path = Path(__file__).resolve().parents[1] / "config/editorial_creator_studio_stills.json"
    stills = [{**row, "original_title": film["original_title"], "year": film["year"],
               "source_page": CREATOR_STUDIO_PAGE, "source_type": "official_press",
               "attribution": "20th Century Studios"} for row in json.loads(path.read_bytes())]
    return {film["qid"]: {"stills": stills}}


class CinemaAssets:
    """One session's bounded, in-memory press bytes. Never checkpoint these caches."""
    MAX_BYTES = 96_000_000
    MAX_REVIEW_PAGES = 4
    MAX_REVIEW_PAGE_BYTES = 2_500_000

    def __init__(self, read, press=None, *, stopped=None):
        self.read = read
        self.stopped = set() if stopped is None else stopped
        self.press = OrderedDict() if press is None else press
        self._review_pages = OrderedDict()

    def remember_review_page(self, url, raw):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= self.MAX_REVIEW_PAGE_BYTES:
            return
        try:
            check_url(url, (SEARCHLIGHT_PRESS,))
            source = urlsplit(url)
        except (Blocked, TypeError, ValueError):
            return
        if (source.hostname != SEARCHLIGHT_PRESS or source.query or source.fragment
                or not re.fullmatch(r"/[a-z0-9][a-z0-9-]*", source.path)):
            return
        self._review_pages[url] = raw
        self._review_pages.move_to_end(url)
        while len(self._review_pages) > self.MAX_REVIEW_PAGES:
            self._review_pages.popitem(last=False)

    def review_page(self, url):
        if SEARCHLIGHT_PRESS in self.stopped:
            return None
        return self._review_pages.get(url)

    def __call__(self, path):
        return self.read(path)

    def remember(self, url, sha, raw):
        if len(raw) > self.MAX_BYTES or digest(raw) != sha:
            return
        self.press[url, sha] = raw
        self.press.move_to_end((url, sha))
        while sum(len(value) for value in self.press.values()) > self.MAX_BYTES:
            self.press.popitem(last=False)


def fetch_still(row, film, downloader=request, *, private_read=None):
    if (any(k in row and row[k] != film["qid"] for k in ("qid", "film_id"))
            or any(k in row and row[k] != film.get(k) for k in ("year", "original_title"))):
        raise Blocked("film_still_identity_mismatch")
    if row["source_type"] in {"official_press", "rights_holder"} and not press_scene_candidate(
            row["asset_url"], row.get("scene", "")):
        raise Blocked("film_still_not_scene")
    if row["source_type"] in PRIVATE_STILL_KINDS:
        if private_read is None or not reviewed_source(row, film):
            raise Blocked("film_still_source_evidence_invalid")
        raw = private_read(row["private_path"])
    elif row["source_type"] in {"commons_film", "internet_archive_film"}:
        domains = COMMONS_DOMAINS if row["source_type"] == "commons_film" else ARCHIVE_DOMAINS
        check_url(row["source_page"], domains)
        check_url(row["asset_url"], domains)
        path = f"sources/cinema/{film['qid']}/{row['sha256']}.jpg"
        if private_read is None or row.get("private_path") != path:
            raise Blocked("film_still_private_path_invalid")
        raw = private_read(path)
    else:
        source = urlsplit(row["source_page"])
        if row["source_type"] == "official_press" and source.hostname == DISNEY_PRESS:
            check_url(row["source_page"], (DISNEY_PRESS,))
            asset = urlsplit(row["asset_url"])
            if not source.path.startswith("/gallery/") or asset.hostname != DISNEY_IMAGE_CDN or not asset.path.startswith("/v1/images/"):
                raise Blocked("film_press_asset_outside_gallery")
            domains = (DISNEY_IMAGE_CDN,)
        elif row["source_type"] == "official_press" and row["source_page"] == CREATOR_STUDIO_PAGE:
            if row not in creator_studio_registry(film)[film["qid"]]["stills"]:
                raise Blocked("film_press_asset_outside_gallery")
            domains = (DISNEY_IMAGE_CDN,)
        elif row["source_type"] == "official_press" and source.hostname == SEARCHLIGHT_PRESS:
            searchlight_still_asset(row["source_page"], row["asset_url"])
            domains = (SEARCHLIGHT_IMAGE_CDN,)
        else:
            check_url(row["source_page"], STUDIO_DOMAINS)
            domains = STUDIO_DOMAINS
        check_url(row["asset_url"], domains)
        # Domain and gallery checks still apply to every cache hit. Only the
        # exact URL *and* content hash may reuse bytes from this article run.
        cache = private_read if isinstance(private_read, CinemaAssets) else None
        raw = cache.press.get((row["asset_url"], row["sha256"])) if cache is not None else None
        if raw is None:
            host = urlsplit(row["asset_url"]).hostname
            if cache is not None and host in cache.stopped:
                raise Blocked("cinema_provider_stopped")
            try:
                raw = downloader(row["asset_url"], domains, timeout=10)
            except ProviderError as exc:
                if cache is not None and exc.stop:
                    cache.stopped.add(host)
                raise
            if raw is not None and cache is not None:
                cache.remember(row["asset_url"], row["sha256"], raw)
    if raw is None or digest(raw) != row["sha256"]:
        raise Blocked("film_still_sha_mismatch")
    metadata = {"kind": "photo", "film_id": film["qid"], "source": row["source_type"],
                "source_page": row["source_page"], "asset_url": row["asset_url"],
                "label": "Кадр из фильма", "ai_generated": False, "rights_status": "not_checked"}
    metadata.update({key: row[key] for key in ("license", "license_url", "attribution", "timestamp_seconds",
                                                 "permitted_use", "valid_through") if key in row})
    return raw, metadata


def stills(scene, subject, path, index, film, rights_registry, downloader=request):
    for row in still_candidates(scene, film, rights_registry):
        if index.memory.time_left() < 75:
            raise Blocked("production_deadline")
        try:
            raw, metadata = fetch_still(row, film, downloader)
            return index.save(raw, metadata, scene, subject, path)
        except (ValueError, OSError, Blocked):
            continue
    raise Blocked("no_verified_official_still_for_scene")
