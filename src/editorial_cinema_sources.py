"""Bounded still discovery *before* a new cinema plan. No paid services.

Search a public film identifier, never prose, article IDs or private URLs.
A search hit is not approval: only pinned candidates may enter visual review.
"""
from datetime import date
import io
import json
import re
from time import monotonic
from urllib.parse import unquote, urlencode, urlsplit

from . import editorial_commons_images as commons
from .editorial_cinema import (COMMONS_DOMAINS, CinemaAssets, eligible_year, prepare_fresh_stills, press_scene_candidate,
                               read_cinema_index, recent_releases, registered_press_ids, registered_stills,
                               reviewed_source, still_title_consistent)
from .editorial_cinema_press import searchlight_stills
from .editorial_http import Blocked, ProviderError, check_url, request
from .editorial_images import LICENSES, NONPHOTO, RESTRICTED, decode_candidate
from .editorial_memory import digest
from .editorial_no_repeat import cinema_search_key
from .movie_autonomous_research import (FILM_CLASSES, WIKIDATA_API, claim_ids, label, matching_entity,
                                        original_title, release_dates, release_years)

MAX_FILMS_PER_PLAN = 3
MAX_CANDIDATES = 12
MINIMUM = 7
MAX_SECONDS = 75
MARKER = re.compile(r"\b(?:film still|movie still|still (?:from|of)|frame from|screen[ -]?(?:shot|cap|grab)|"
                    r"кадр из (?:кино)?фильма|кинокадр)\b", re.I)
EXCLUDE = re.compile(r"\b(?:publicity|production still|press photo|lobby card|promotional|fan art|cosplay|"
                     r"постер|афиша|премьера|фотосессия|съ[её]мочн\w*|трейлер|логотип)\b", re.I)


def needs_release_day(year):
    return year == date.today().year


def wikidata_candidates(qids, fetch):
    """Match original release, multilingual title and film class, never a remake by name."""
    ids = list(dict.fromkeys(q for q in qids if isinstance(q, str) and re.fullmatch(r"Q[1-9]\d{0,14}", q)))[:20]
    if not ids:
        return {}
    params = {"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels",
              "languages": "ru|en", "format": "json"}
    data = json.loads(fetch(WIKIDATA_API + "?" + urlencode(params), ("www.wikidata.org",),
                            timeout=8, limit=4_000_000))["entities"]
    if not isinstance(data, dict):
        return {}
    result = {}
    for qid in ids:
        # A malformed claim for one film must not discard other complete
        # entities from the same bounded request. Never infer a missing year.
        try:
            item = data.get(qid, {})
            if not matching_entity(qid, item, require_id=True) or not FILM_CLASSES.intersection(claim_ids(item, "P31")):
                continue
            years = release_years(item)
            if not years or not eligible_year(min(years)):
                continue
            if needs_release_day(min(years)) and not any(
                    d <= date.today().isoformat() for d in release_dates(item)):
                continue
            original = original_title(item)
            title = label(item)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if isinstance(original, str) and 2 <= len(original.strip()) <= 120 and title:
            result[qid] = {"title": title, "original_title": original, "year": min(years), "stills": []}
    return result


def _matching_primary(hit):
    """A valid JPEG can belong to a different file than the search metadata."""
    try:
        source, asset = map(urlsplit, (hit["source_page"], hit["asset_url"]))
        if (source.hostname != "commons.wikimedia.org" or asset.hostname != "upload.wikimedia.org"
                or any(url.query or url.fragment for url in (source, asset))):
            return False
        title = hit["title"].replace(" ", "_")
        if unquote(source.path, errors="strict").replace(" ", "_") != "/wiki/" + title:
            return False
        filename = title.removeprefix("File:")
        if not filename or "/" in filename:
            return False
        path = unquote(asset.path, errors="strict").replace(" ", "_")
        root = "/wikipedia/commons/"
        if not path.startswith(root):
            # Preserve direct upload routes: no preview may claim this exception.
            return hit["asset_url"] == hit.get("original_asset_url")
        name = re.escape(filename)
        upload = r"[0-9a-f]/[0-9a-f]{2}/" + name
        if path.startswith(root + "thumb/"):
            return bool(re.fullmatch(root + "thumb/" + upload + r"/[1-9][0-9]*px-" + name, path))
        return bool(re.fullmatch(root + upload, path))
    except ValueError:
        return False


def _matching_original(hit):
    """Only allow the exact Commons upload from which this JPEG preview was derived."""
    original = hit["original_asset_url"]
    if not original or original == hit["asset_url"]:
        return False
    try:
        full, preview, source = map(urlsplit, (original, hit["asset_url"], hit["source_page"]))
        if (full.hostname != "upload.wikimedia.org" or preview.hostname != full.hostname
                or any(url.query or url.fragment for url in (full, preview, source))):
            return False
        path = unquote(full.path, errors="strict")
        parts = re.fullmatch(r"/wikipedia/commons/([0-9a-f]/[0-9a-f]{2}/([^/]+\.jpe?g))", path, re.I)
        if not parts:
            return False
        relative, filename = parts.groups()
        title = "File:" + filename
        if (hit["title"].replace(" ", "_") != title
                or unquote(source.path, errors="strict") != "/wiki/" + title):
            return False
        expected = "/wikipedia/commons/thumb/" + relative + "/"
        return bool(re.fullmatch(re.escape(expected) + r"[1-9]\d*px-" + re.escape(filename),
                                 unquote(preview.path, errors="strict")))
    except ValueError:
        return False


def commons_stills(film, fetch):
    """Search Commons Structured Data by depicts, not an ambiguous title.
    Require positive description evidence as P180 also returns non-scene art."""
    qid = film["qid"]
    title = cinema_search_key(film.get("original_title"))
    if not title or not re.fullmatch(r"Q[1-9][0-9]*", qid) or not eligible_year(film["year"]):
        return
    query = "haswbstatement:P180=" + qid + " filetype:bitmap"
    hits = commons.search(query, limit=24, opener=lambda req, timeout: io.BytesIO(
        fetch(req.full_url, ("commons.wikimedia.org",), timeout=8, limit=3_000_000)))
    seen, attempted, decoded_pages = set(), set(), set()
    fallback = []

    def candidates():
        # Keep every existing first-choice opportunity under the shared URL
        # budget. Only spend the remainder on missing frames from the same API.
        for hit in hits["candidates"]:
            yield hit, hit["asset_url"]
        for hit in fallback:
            if len(seen) >= MINIMUM:
                break
            yield hit, hit["original_asset_url"]

    for hit, url in candidates():
        if len(attempted) >= MAX_CANDIDATES:
            break
        description = hit["description"]
        meta = " ".join((hit["title"], description, hit["categories"]))
        terms = hit["license_url"].replace("http://", "https://").removesuffix("/deed.en").rstrip("/") + "/"
        if (" " + title + " " not in " " + cinema_search_key(description) + " "
                or not still_title_consistent(title, description, film["year"])
                or not re.search(rf"\b{film['year']}\b", description)
                or not MARKER.search(description) or EXCLUDE.search(meta) or NONPHOTO.search(meta)
                or not press_scene_candidate(url, meta) or hit["restrictions"]
                or not hit["artist"] or RESTRICTED.search(hit["credit"])
                or LICENSES.get(hit["license_claimed"]) != terms):
            continue
        if url in attempted or hit["source_page"] in decoded_pages:
            continue
        if url == hit["asset_url"] and not _matching_primary(hit):
            continue
        try:
            check_url(url, COMMONS_DOMAINS)
            # Charge the URL budget on attempt, not only after a successful
            # decode. Duplicate or corrupt bytes consume network time too.
            attempted.add(url)
            raw = fetch(url, COMMONS_DOMAINS, timeout=6, limit=4_000_000)
            if raw[:2] != b"\xff\xd8":
                raise ValueError("not_jpeg")
            decode_candidate(raw)
        except (Blocked, TypeError, ValueError, OSError) as exc:
            if isinstance(exc, ProviderError) and exc.stop:
                break
            if url == hit["asset_url"] and _matching_original(hit):
                fallback.append(hit)
            continue
        sha = digest(raw)
        row = {"qid": qid, "original_title": film["original_title"], "year": film["year"],
               "asset_kind": "film_still", "source_type": "commons_still", "scene": description[:300],
               "source_page": hit["source_page"], "asset_url": url, "license_url": terms,
               "license": hit["license_claimed"], "attribution": hit["attribution"] or hit["artist"],
               "sha256": sha, "private_path": f"sources/cinema/{qid}/{sha}.jpg"}
        if not reviewed_source(row, film):
            continue
        decoded_pages.add(hit["source_page"])
        if sha not in seen:
            seen.add(sha)
            yield row, raw


def merge_library(registry, raw):
    """Supplement, never replace, an existing entry with a compatible private set."""
    # Ignore an unreadable optional index, not a storage/integrity failure.
    # No record from it is usable; the independent catalogue still has to
    # pass the same identity, source and image checks as before.
    library = read_cinema_index(raw, optional=True)
    for qid, row in library.items():
        if (not eligible_year(row["year"]) or not isinstance(row.get("stills"), list)
                or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("title", "original_title"))):
            continue
        target = registry.get(qid, row)
        if (target["original_title"], target["year"]) != (row["original_title"], row["year"]):
            continue
        film = {"qid": qid, "year": row["year"], "original_title": row["original_title"]}
        accepted = [item for item in registered_stills(film, library) if item["source_type"] == "licensed_still"]
        if accepted:
            # Whitelist the outer fields; do not carry a private agreement or arbitrary
            # top-level source_page into the archive resolver or a prompt.
            target = registry.setdefault(qid, {"title": row["title"], "year": row["year"],
                                               "original_title": row["original_title"], "stills": []})
            target["stills"] = accepted + target["stills"]


def supplement(session, registry, pending, *, fetch=None, awaiting_release=None):
    """Fill holes before plan generation. Keep usable, unused titles.
    Snapshot bytes only for successful sets, then reuse the existing private store.
    A known empty catalogue may discover fresh QIDs without hand editing a list.
    """
    deadline = monotonic() + MAX_SECONDS
    transport = fetch or request
    failures = (Blocked, KeyError, TypeError, AttributeError, IndexError, ValueError, OSError)

    shared = getattr(session, "shared_asset", None)
    stopped = shared.stopped if isinstance(shared, CinemaAssets) else set()

    def bounded(url, domains, **kwargs):
        left = deadline - monotonic()
        if left <= 0:
            raise Blocked("cinema_discovery_deadline")
        kwargs["timeout"] = min(left, kwargs.get("timeout", 8))
        host = urlsplit(url).hostname
        if host in stopped:
            raise Blocked("cinema_provider_stopped")
        try:
            return transport(url, domains, **kwargs)
        except ProviderError as exc:
            if exc.stop:
                stopped.add(host)
            raise

    def unused(rows):
        choices = [{"qid": qid, "title": v["title"], "original_title": v["original_title"], "year": v["year"]}
                   for qid, v in rows.items()]
        return session.cinema_unused_options(choices, include_archive=True) if choices else []

    # Optional public QIDs in an order select candidates without sending the
    # owner's instructions outside the project. Otherwise use the existing
    # catalogue and, only on exhaustion, Wikidata recent releases.
    requested = list(dict.fromkeys(re.findall(r"\bQ[1-9][0-9]{0,14}\b", session.instructions)))[:MAX_FILMS_PER_PLAN]

    awaiting_release = awaiting_release or {}
    identity_host = urlsplit(WIKIDATA_API).hostname

    def resolve(qids):
        if not qids or identity_host in stopped:
            return
        try:
            matches = wikidata_candidates(qids, bounded)
        except failures:
            return  # Keep independently verified kits, not unconfirmed premieres.
        for qid, entry in matches.items():
            if qid in registry:
                continue
            if qid in awaiting_release:
                local = awaiting_release[qid]
                if (entry["year"], entry["original_title"]) != (local["year"], local["original_title"]):
                    continue
                film = {"qid": qid, "year": entry["year"], "original_title": entry["original_title"]}
                if prepare_fresh_stills(film, awaiting_release, private_read=shared, downloader=bounded):
                    registry[qid] = local
                    continue
                entry = local  # Only an identity-verified partial set may be repaired.
            pending.setdefault(qid, entry)

    def opportunities():
        """Reserve a slot for discovery if all local candidates prove unusable."""
        # Coalesce owner QIDs and current-year kits into the same bounded
        # 20-ID lookup. Never resubmit one of these kits via the fallback.
        current = [row["qid"] for row in unused(awaiting_release)]
        resolve([q for q in requested if q not in registry and q not in pending
                 and (q not in awaiting_release or q in current)] + current)
        local = unused(pending)
        local.sort(key=lambda r: (r["qid"] not in requested, -r["year"]))
        available = bool(unused(registry))
        # Defer public catalogue discovery until local repair has actually failed.
        budget = MAX_FILMS_PER_PLAN if requested or available else MAX_FILMS_PER_PLAN - 1
        tried = set()
        for row in local[:budget]:
            tried.add(row["qid"])
            yield row, False
        if requested or available or unused(registry) or monotonic() >= deadline:
            return
        try:
            press_ids = registered_press_ids()
        except failures:
            press_ids = []
        fresh = list(press_ids)
        # A fresh release list cannot be used without the identity lookup.
        # Do not mark the separate catalogue host as having refused a request.
        if identity_host not in stopped:
            try:
                fresh.extend(r["qid"] for r in recent_releases(fetch=bounded)["films"])
            except failures:
                pass
        fresh = [qid for qid in fresh if qid not in pending and qid not in registry and qid not in awaiting_release]
        resolve(fresh)
        remaining = [row for row in unused(pending) if row["qid"] not in tried]
        remaining.sort(key=lambda r: (r["qid"] not in press_ids, r["qid"] not in fresh, -r["year"]))
        for row in remaining[:MAX_FILMS_PER_PLAN - len(tried)]:
            yield row, True

    for film, exhausted in opportunities():
        if monotonic() >= deadline:
            break
        qid = film["qid"]
        entry = pending[qid]
        staged = {}

        def read(path):
            return staged[path] if path in staged else session.shared_asset(path)

        assets = CinemaAssets(read, session.shared_asset.press, stopped=stopped)

        def usable():
            return prepare_fresh_stills(film, {qid: entry}, private_read=assets, minimum=MINIMUM,
                                        downloader=bounded)

        try:
            entry["stills"].extend(searchlight_stills(film, fetch=bounded, capture=assets.remember,
                                                      limit=MAX_CANDIDATES))
        except failures:
            pass
        if not usable():
            try:
                for row, raw in commons_stills(film, bounded):
                    entry["stills"].append(row)
                    staged[row["private_path"]] = raw
            except failures:
                pass
            if not usable():
                continue
        for path, raw in staged.items():
            if not any(row.get("private_path") == path for row in entry["stills"]):
                continue
            session.core.store.immutable(path, raw)
            session._assets[path] = raw
        registry[qid] = entry
        if exhausted:
            break  # One verified fallback is enough; do not download another gallery.

    # Discovery may have taken long enough for a parallel order to claim a
    # film. Compare again with the live ledger AND the pinned archive before
    # saving an unpaid snapshot. An archive-only list must not consume the
    # one refresh slot and strand later retries after a temporary outage.
    available = {row["qid"] for row in unused(registry)}
    for qid in registry.keys() - available:
        del registry[qid]
