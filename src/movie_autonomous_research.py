#!/usr/bin/env python3
"""Autonomous, evidence-bound film research for the cinema draft queue.

Uses official public Wikidata and MediaWiki APIs only. No keys, scraping,
film downloads, copyrighted still extraction, or publication. This is
source retrieval, not proof that every fictional event happened on screen.
"""
from datetime import date
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen

from .editorial_http import Blocked, provider_http_error

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIPEDIA_API = "https://ru.wikipedia.org/w/api.php"
USER_AGENT = "ZenEditorialCinemaResearch/1.0 (source-checking; public articles)"
MAX_BYTES = 1_000_000
FILM_CLASSES = {"Q11424", "Q24869"}  # film, feature film


def movie_identity(topic):
    """Extract a specific film name from the local autonomous planner's task."""
    if not isinstance(topic, str) or not topic.strip():
        raise Blocked("Cinema task has no film title")
    # The planner passes «title» (release year). A number inside the
    # actual name (1917, Blade Runner 2049) is never the release field.
    quoted = re.search(r'«([^«»]{2,100})»|"([^"]{2,100})"', topic)
    if quoted:
        name = (quoted[1] or quoted[2]).strip()
        outside = topic[:quoted.start()] + " " + topic[quoted.end():]
    else:
        raw = re.split(r"\s+[—–-]\s+|\s*\(\s*(?:19|20)\d{2}\s*\)", topic, maxsplit=1)[0]
        outside = topic[len(raw):]
        name = re.sub(r"^(?:фильм|фильма|обзор фильма|пересказ фильма|рецензия на фильм)\s+", "", raw.strip(), flags=re.I)
    if not 2 <= len(name) <= 100 or re.search(r'[«»"]', outside if quoted else topic):
        raise Blocked("Cinema task has no unambiguous film title")
    years = sorted(set(re.findall(r"\b(?:19|20)\d{2}\b", outside)))
    if len(years) > 1:
        raise Blocked("Cinema task has no unambiguous release year")
    return name, int(years[0]) if years else None



def fetch_json(endpoint, params):
    url = endpoint + "?" + urlencode(params)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=12) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("API response too large")
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("error"):
                raise ValueError("Invalid API response")
            return result
        except OSError as exc:
            # HTTPError is an OSError too. Preserve an explicit provider stop
            # so the archive runner will not retry it for every candidate.
            if isinstance(exc, HTTPError):
                failure = provider_http_error(exc.code)
                if failure.stop:
                    raise failure from None
            if attempt == 0:
                # The first Wikimedia endpoint failure can be transient.
                # Retry once with the SAME factual source, without guessing
                # film identity or substituting generated claims.
                from time import sleep
                sleep(1)
                continue
            raise Blocked("Film source API unavailable: " + type(exc).__name__) from exc
        except (ValueError, TypeError) as exc:
            raise Blocked("Film source API unavailable: " + type(exc).__name__) from exc


def _statements(entity, property_id):
    claims = entity.get("claims") if isinstance(entity, dict) else None
    rows = claims.get(property_id) if isinstance(claims, dict) else None
    return rows if isinstance(rows, list) else []


def _snak_value(snak):
    if not isinstance(snak, dict) or snak.get("snaktype", "value") != "value":
        return None
    data = snak.get("datavalue")
    return data.get("value") if isinstance(data, dict) else None


def _active_value(statement):
    # Older snapshots omit rank. Only stated, active values can establish
    # film identity, a credit, or any of its attached characters.
    if not isinstance(statement, dict) or statement.get("rank", "normal") not in ("normal", "preferred"):
        return None
    return _snak_value(statement.get("mainsnak"))


def claim_values(entity, property_id):
    for statement in _statements(entity, property_id):
        value = _active_value(statement)
        if value is not None:
            yield value


def _entity_id(value):
    qid = value.get("id") if isinstance(value, dict) else None
    return qid if isinstance(qid, str) and re.fullmatch(r"Q[1-9][0-9]*", qid) else None


def claim_ids(entity, property_id):
    return [qid for value in claim_values(entity, property_id) if (qid := _entity_id(value))]


def original_title(entity):
    """Use the same current title for fresh article research and still selection."""
    for value in claim_values(entity, "P1476"):
        text = value.get("text") if isinstance(value, dict) else None
        if isinstance(text, str) and text.strip():
            return text
    return entity.get("labels", {}).get("en", {}).get("value")


def _english_title_pair(qid, movie):
    """Attest a label and a single active work title on the same explicit entity, never aliases."""
    label = movie["labels"].get("en")
    statements = _statements(movie, "P1476")
    title = _active_value(statements[0]) if len(statements) == 1 else None
    if (matching_entity(qid, movie, require_id=True) and isinstance(label, dict) and isinstance(title, dict)
            and label.get("language") == title.get("language") == "en"):
        return label.get("value"), title.get("text")


def _imdb_id(entity):
    return next((value for value in claim_values(entity, "P345")
                 if isinstance(value, str) and re.fullmatch(r"tt[0-9]{7,9}", value)), None)


def _release_times(entity):
    """Do not lose a possible earlier release by salvaging a later date from a damaged record."""
    times = []
    for row in _statements(entity, "P577"):
        if not isinstance(row, dict):
            return []
        if row.get("rank") == "deprecated":
            continue
        snak = row.get("mainsnak")
        if (isinstance(snak, dict) and snak.get("snaktype") in ("novalue", "somevalue")
                and "datavalue" not in snak):
            continue
        value = _active_value(row)
        if not isinstance(value, dict):
            return []
        precision = value.get("precision")
        if type(precision) is not int or not 0 <= precision <= 14:
            return []
        if precision < 9:
            continue
        raw = value.get("time")
        if not isinstance(raw, str) or not re.fullmatch(
                r"\+[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z", raw):
            return []
        times.append((raw, precision))
    return times


def release_dates(entity):
    """Wikidata P577 at day precision. Future dates never prove a release."""
    dates = []
    for raw, precision in _release_times(entity):
        if precision >= 11:
            try:
                dates.append(date.fromisoformat(raw[1:11]).isoformat())
            except ValueError:
                continue
    return sorted(set(dates))


def release_years(entity):
    return [int(raw[1:5]) for raw, _ in _release_times(entity)]


def matching_entity(qid, entity, *, require_id=False):
    """Some older label responses omit id. Explicit conflicts never identify a film or person."""
    if not isinstance(entity, dict) or "missing" in entity or "invalid" in entity:
        return False
    return entity.get("id", None if require_id else qid) == qid


def label(entity):
    labels = entity.get("labels", {})
    if not isinstance(labels, dict):
        return None
    for language in ("ru", "en"):
        row = labels.get(language)
        value = row.get("value") if isinstance(row, dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def linked_labels(entities, ids):
    if not isinstance(entities, dict):
        return {}
    return {qid: label(entities[qid]) for qid in ids if matching_entity(qid, entities.get(qid))}


def _matching_title(entity, title):
    needle = title.casefold().replace("ё", "е")
    names = [v.get("value", "") for v in entity.get("labels", {}).values()]
    names.extend(a.get("value", "") for group in entity.get("aliases", {}).values() for a in group)
    return any(isinstance(name, str) and name.casefold().replace("ё", "е") == needle for name in names)


def _plot_document(wiki_title, get_json):
    page_data = get_json(WIKIPEDIA_API, {
        "action": "query", "prop": "extracts", "explaintext": 1,
        "format": "json", "formatversion": 2, "redirects": 1,
        "titles": wiki_title,
    })
    pages = page_data.get("query", {}).get("pages", [])
    page = pages[0] if isinstance(pages, list) and pages else {}
    extract = page.get("extract", "") if isinstance(page, dict) else ""
    match = re.search(r"(?ms)^==\s*(?:Сюжет|Содержание)\s*==\s*(.*?)(?=^==\s*[^=]|\Z)", extract)
    plot = match.group(1).strip() if match else ""
    plot_url = "https://ru.wikipedia.org/wiki/" + quote(wiki_title.replace(" ", "_"))
    return {"url": plot_url, "title": "Описание сюжета: " + wiki_title,
            "text": plot[:18000], "kind": "secondary"}


def movie_sources(task, payload, *, get_json=fetch_json, include_plot=True):
    """Return retrieved documents only after identifying one concrete film.

    Never uses Wikipedia plot overlap as a factual 'verified' claim verdict.
    """
    if task != "discover":
        raise ValueError("Cinema research supports only discover")
    title, requested_year = movie_identity(payload.get("topic"))
    search = get_json(WIKIDATA_API, {
        "action": "wbsearchentities", "search": title, "language": "ru",
        "uselang": "ru", "type": "item", "limit": 8, "format": "json",
    })
    candidates = [item.get("id") for item in search.get("search", [])
                  if isinstance(item, dict) and re.fullmatch(r"Q[1-9][0-9]*", str(item.get("id", "")))]
    if not candidates:
        raise Blocked("No film found in Wikidata")
    data = get_json(WIKIDATA_API, {
        "action": "wbgetentities", "ids": "|".join(candidates[:8]),
        "props": "claims|labels|aliases|sitelinks", "languages": "ru|en",
        "format": "json",
    })
    entities = data.get("entities", {})
    matches = []
    for qid in candidates:
        entity = entities.get(qid)
        if not matching_entity(qid, entity) or not (FILM_CLASSES & set(claim_ids(entity, "P31"))):
            continue
        if not _matching_title(entity, title):
            continue
        years = release_years(entity)
        if requested_year is not None and requested_year not in years:
            continue
        wiki_title = entity.get("sitelinks", {}).get("ruwiki", {}).get("title")
        if isinstance(wiki_title, str) and wiki_title:
            matches.append((qid, entity, wiki_title, years))
    if len(matches) != 1:
        raise Blocked("Film identity ambiguous or no Russian plot source")
    qid, movie, wiki_title, years = matches[0]
    plot_documents = [_plot_document(wiki_title, get_json)] if include_plot else []
    movie_name, directors, cast, cast_roles, fact_lines = identity_lines(qid, movie, title, years, get_json)
    identity_url = "https://www.wikidata.org/wiki/" + qid
    result = {
        "status": "source_documents_retrieved_not_plot_verified",
        "film": {"qid": qid, "title": movie_name,
                 "title_ru": movie.get("labels", {}).get("ru", {}).get("value"),
                 "original_title": original_title(movie) or movie_name,
                 "imdb_id": _imdb_id(movie),
                 "years": years, "release_dates": release_dates(movie),
                 "directors": directors, "cast": cast, "cast_roles": cast_roles,
                 "wikipedia_title": wiki_title},
        "documents": [
            {"url": identity_url, "title": "Wikidata: " + movie_name,
             "text": "\n".join(fact_lines), "kind": "secondary"},
            *plot_documents,
        ],
        "plot_events_verified_against_film": False,
        "character_roles_verified": False,
        "publication_authorized": False,
    }
    if not include_plot and (pair := _english_title_pair(qid, movie)):
        result["verified_english_titles"] = pair
    return result


def identity_lines(qid, movie, title, years, get_json):
    if not matching_entity(qid, movie):
        raise Blocked("movie_catalog_id_conflict")
    # P453 is a character-role qualifier of an individual cast (P161) claim,
    # not an actor name. Keep the mapping attached to its actual actor statement.
    director_ids = claim_ids(movie, "P57")[:3]
    actor_ids = claim_ids(movie, "P161")[:8]
    character_pairs = []
    for statement in _statements(movie, "P161")[:8]:
        actor_id = _entity_id(_active_value(statement))
        if not actor_id:
            continue
        qualifiers = statement.get("qualifiers")
        roles = qualifiers.get("P453") if isinstance(qualifiers, dict) else None
        if not isinstance(roles, list):
            continue
        for role in roles[:2]:
            if role_id := _entity_id(_snak_value(role)):
                character_pairs.append((actor_id, role_id))
    linked = director_ids + actor_ids
    linked += [role for _, role in character_pairs]
    people = {}
    if linked:
        names = get_json(WIKIDATA_API, {
            "action": "wbgetentities", "ids": "|".join(dict.fromkeys(linked)),
            "props": "labels", "languages": "ru|en", "format": "json",
        }).get("entities", {})
        people = linked_labels(names, linked)
    directors = [people[q] for q in director_ids if people.get(q)]
    cast = [people[q] for q in actor_ids if people.get(q)]
    cast_roles = [{"actor": people[actor], "character": people[role]}
                  for actor, role in character_pairs if people.get(actor) and people.get(role)]
    movie_name = label(movie) or title
    fact_lines = [f"Фильм: {movie_name}", "Wikidata ID: " + qid]
    if years:
        fact_lines.append("Даты первого показа (годы в карточке): " + ", ".join(map(str, years[:5])))
    if directors:
        fact_lines.append("Режиссёры: " + ", ".join(directors))
    if cast:
        fact_lines.append("Актёры (не имена персонажей): " + ", ".join(cast))
    if cast_roles:
        fact_lines.append("Актёры и роли по отдельным утверждениям Wikidata P161/P453 (возможны ошибки): " +
                          "; ".join(row["actor"] + " — " + row["character"] for row in cast_roles))
    return movie_name, directors, cast, cast_roles, fact_lines
