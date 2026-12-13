"""Build a private catalogue from films linked to complete Wikimedia Commons videos."""
import json
from datetime import date, datetime
from itertools import islice
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlencode, urlsplit

from .editorial_commons_images import asset_url_ok
from .editorial_http import Blocked, ProviderError, request
from .editorial_cinema import (MIN_RELEASE_YEAR, archive_film_identity, archive_source_record, distinct_still_indices,
                               eligible_year, verify_original_year, wikidata_entity_id)
from .editorial_images import decode_candidate
from .editorial_memory import digest

COMMONS = "commons.wikimedia.org"
UPLOAD = "upload.wikimedia.org"
QUERY = "https://query.wikidata.org/sparql"
MAX_VIDEO_BYTES = 160_000_000
MIN_ARCHIVE_FRAMES = 12
MAX_FILMS = 4
MAX_LINKS = 80
PRESS_PER_REFRESH = 10
QUERY_TEXT = """
SELECT ?film ?video ?release ?title ?ru WHERE {
  ?film wdt:P31 wd:Q11424; wdt:P10 ?video; wdt:P577 ?release; rdfs:label ?title.
  FILTER(LANG(?title) = "en" && YEAR(?release) >= MIN_YEAR && YEAR(?release) <= MAX_YEAR)
  OPTIONAL { ?film rdfs:label ?ru. FILTER(LANG(?ru) = "ru") }
} ORDER BY DESC(?release) ?film LIMIT MAX_LINKS
"""


def _field(row, name):
    item = row.get(name)
    value = item.get("value") if isinstance(item, dict) else None
    return value if isinstance(value, str) and value.strip() else ""


def linked_films(property_id):
    query = QUERY_TEXT.replace("wdt:P10", "wdt:" + property_id).replace("MAX_LINKS", str(MAX_LINKS))
    query = query.replace("MIN_YEAR", str(MIN_RELEASE_YEAR)).replace("MAX_YEAR", str(date.today().year))
    raw = request(QUERY + "?" + urlencode({"format": "json", "query": query}),
                  ("query.wikidata.org",), limit=1_000_000)
    data = json.loads(raw)
    result = data.get("results") if isinstance(data, dict) else None
    bindings = result.get("bindings") if isinstance(result, dict) else None
    if not isinstance(bindings, list):
        return
    for row in bindings[:MAX_LINKS]:
        if not isinstance(row, dict):
            continue
        qid = wikidata_entity_id(row.get("film"))
        original, link = _field(row, "title"), _field(row, "video")
        release = _field(row, "release")
        if re.fullmatch(r"[0-9]{4}", release):
            year = int(release)
        elif re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T|$)", release):
            try:
                year = datetime.fromisoformat(release).year
            except ValueError:
                continue
        else:
            continue
        if qid and original and link and eligible_year(year):
            yield qid, link, {"title": _field(row, "ru") or original,
                              "original_title": original, "year": year}


def film_links():
    for qid, url, identity in linked_films("P10"):
        name = unquote(url.rsplit("/", 1)[-1]).replace("_", " ")
        if re.search(r"\.(webm|ogv|mp4)$", name, re.I):
            yield qid, name, identity


def internet_archive_links():
    for qid, identifier, identity in linked_films("P724"):
        if re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", identifier):
            yield qid, identifier, identity


def _matching_commons_movie(filename, page, item):
    """The Wikidata filename, Commons page and original upload must agree."""
    expected = filename.replace(" ", "_")
    title = page.get("title")
    if (page.get("ns") != 6 or not isinstance(title, str)
            or title.replace(" ", "_") != "File:" + expected
            or not all(asset_url_ok(item.get(key)) for key in ("url", "descriptionurl"))):
        return False
    asset, source = urlsplit(item["url"]), urlsplit(item["descriptionurl"])
    if (asset.hostname != UPLOAD or source.hostname != COMMONS
            or asset.query or asset.fragment or source.query or source.fragment):
        return False
    try:
        page_path = unquote(source.path, errors="strict").replace(" ", "_")
        upload_path = unquote(asset.path, errors="strict").replace(" ", "_")
    except ValueError:
        return False
    match = re.fullmatch(r"/wikipedia/commons/[0-9a-f]/[0-9a-f]{2}/([^/]+)", upload_path, re.I)
    return bool(match and match[1] == expected and page_path == "/wiki/File:" + expected)


def commons_video(filename):
    if (not isinstance(filename, str) or not re.fullmatch(r"[^/\\\x00-\x1f]+\.(webm|ogv|mp4)", filename, re.I)
            or re.search(r"(?:excerpt|trailer|fragment|\bpart [1-9]\b)", filename.replace("_", " "), re.I)):
        return None
    query = urlencode({"action": "query", "titles": "File:" + filename, "prop": "imageinfo",
                       "iiprop": "url|size|mime|extmetadata", "formatversion": 2, "format": "json"})
    response = json.loads(request(f"https://{COMMONS}/w/api.php?{query}", (COMMONS,), limit=1_000_000))
    if not isinstance(response, dict) or "error" in response or not isinstance(response.get("query"), dict):
        return None
    pages = response["query"].get("pages")
    if not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict):
        return None
    info = pages[0].get("imageinfo")
    if not isinstance(info, list) or len(info) != 1 or not isinstance(info[0], dict):
        return None
    item = info[0]
    types = {"webm": ("video/webm",), "ogv": ("video/ogg", "application/ogg"), "mp4": ("video/mp4",)}
    if (not _matching_commons_movie(filename, pages[0], item)
            or item.get("mime") not in types[filename.rsplit(".", 1)[-1].lower()]
            or type(item.get("size")) is not int or not 0 < item["size"] <= MAX_VIDEO_BYTES):
        return None

    metadata = item.get("extmetadata")
    fields = ("LicenseShortName", "LicenseUrl", "Restrictions", "AttributionRequired")
    if not isinstance(metadata, dict) or any(
            key in metadata and (not isinstance(metadata[key], dict)
                                 or not isinstance(metadata[key].get("value"), str)) for key in fields):
        return None
    if (_field(metadata, "Restrictions") or
            _field(metadata, "AttributionRequired").strip().casefold() not in ("", "false", "0", "no")):
        return None
    label = _field(metadata, "LicenseShortName")
    license_url = _field(metadata, "LicenseUrl").replace("http://", "https://")
    if label in {"Public domain", "Public Domain"}:
        public_domain = f"https://{COMMONS}/wiki/Commons:Licensing#Public_domain"
        if license_url and license_url.rstrip("/") not in (
                public_domain, "https://creativecommons.org/publicdomain/mark/1.0"):
            return None
        license_url = public_domain
    elif (label.upper(), license_url) != ("CC0-1.0", "https://creativecommons.org/publicdomain/zero/1.0/"):
        return None
    return {"asset_url": item["url"], "source_page": item["descriptionurl"],
            "license": label, "license_url": license_url}


def internet_archive_video(identifier):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", identifier):
        return None
    raw = request("https://archive.org/metadata/" + identifier, ("archive.org",), limit=2_000_000)
    item = json.loads(raw)
    meta = item.get("metadata", {})
    if meta.get("identifier") != identifier or meta.get("mediatype") != "movies":
        return None
    license_url = str(meta.get("licenseurl", "")).replace("http://", "https://").rstrip("/") + "/"
    labels = {"https://creativecommons.org/publicdomain/mark/1.0/": "Public Domain Mark",
              "https://creativecommons.org/publicdomain/zero/1.0/": "CC0 1.0"}
    if license_url not in labels:
        return None
    candidates = []
    for file in item.get("files", []):
        if not isinstance(file, dict) or not isinstance(file.get("name"), str):
            continue
        name = file["name"]
        size = str(file.get("size", ""))
        if (re.fullmatch(r"[^/\\]{1,230}\.mp4", name, re.I) and name not in {"..", "."}
                and not re.search(r"(?:excerpt|trailer|preview|\bpart[ _][1-9]\b)", name, re.I)
                and size.isascii() and size.isdecimal() and 0 < int(size) <= MAX_VIDEO_BYTES):
            candidates.append((int(size), name))
    if not candidates:
        return None
    _, name = max(candidates)
    return {"asset_url": f"https://archive.org/download/{identifier}/{quote(name, safe='')}",
            "source_page": f"https://archive.org/details/{identifier}", "license": labels[license_url],
            "license_url": license_url}


def _archive_selection(frames, decoded):
    if len(frames) < MIN_ARCHIVE_FRAMES:
        # A rejected neighbour may be part of a complete set even when
        # an early frame blocks it. Reuse only already decoded frames.
        selected = distinct_still_indices([item[1] for item in decoded], MIN_ARCHIVE_FRAMES)
        if selected:
            return [decoded[i] for i in selected]
    return frames


def video_frames(video, run=subprocess.run):
    from imagehash import phash

    with TemporaryDirectory() as folder:
        source = Path(folder) / "source.video"
        source.write_bytes(video)
        args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0",
                "-show_entries", "format=duration:stream=width,height", "-of", "json", str(source)]
        probe = run(args, check=True, capture_output=True, timeout=15)
        info = json.loads(probe.stdout)
        streams = info.get("streams", [])
        duration = float(info["format"]["duration"])
        # Exclude clips and keep decode memory bounded for archive footage.
        if (len(streams) != 1 or not 300 <= duration <= 14400
                or not 300 <= streams[0]["width"] <= 2400 or not 220 <= streams[0]["height"] <= 1600):
            return []
        frames, seen, decoded = [], [], []
        for fraction in range(6, 95, 4):
            timestamp = round(duration * fraction / 100, 2)
            try:
                output = run(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
                              "-threads", "1", "-ss", str(timestamp), "-i", str(source), "-map", "0:v:0",
                              "-frames:v", "1", "-vf", "scale=960:-2:force_original_aspect_ratio=decrease",
                              "-threads", "1", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
                             check=True, capture_output=True, timeout=10).stdout
            except subprocess.CalledProcessError as exc:
                # A later frame can be unreadable even when a complete set
                # was already decoded. Stop here: no retry, no failed output.
                # Timeouts, signals and unexpected exit codes still fail closed.
                if exc.returncode != 1 or len(decoded) < MIN_ARCHIVE_FRAMES:
                    raise
                selected = _archive_selection(frames, decoded)
                if len(selected) < MIN_ARCHIVE_FRAMES:
                    raise
                return selected
            try:
                image, _ = decode_candidate(output)
            except (ValueError, OSError):
                continue
            signature = phash(image)
            frame = (timestamp, str(signature), output)
            if len(frames) < MIN_ARCHIVE_FRAMES:
                decoded.append(frame)
            if any(signature - previous <= 6 for previous in seen):
                continue
            seen.append(signature)
            frames.append(frame)
        return _archive_selection(frames, decoded)


def authorized_archives(qid, source, identity):
    checked = {**identity, "source_page": source["source_page"]}
    film = archive_film_identity(qid, checked)["film"]
    verify_original_year(identity["year"], film)
    archive_source_record(source["source_page"])


# Only isolate errors while reading optional, external provider data. Local
# storage, revision conflicts and immutable writes must never be swallowed.
SOURCE_ERRORS = (Blocked, KeyError, ValueError, TypeError, IndexError, AttributeError, OSError)


def _archive_candidates(discover):
    rows, seen = [], set()
    try:
        for row in islice(discover(), MAX_LINKS):
            if not isinstance(row, (tuple, list)) or len(row) != 3:
                continue
            qid, identifier, identity = row
            if (not isinstance(qid, str) or not re.fullmatch(r"Q[1-9][0-9]*", qid)
                    or not isinstance(identifier, str) or not identifier.strip()
                    or not isinstance(identity, dict) or not eligible_year(identity.get("year"))
                    or identity.get("qid", qid) != qid):
                continue
            original = identity.get("original_title")
            title = identity.get("title", original)
            if not all(isinstance(value, str) and value.strip() for value in (title, original)):
                continue
            key = qid, identifier, identity["year"], original, title
            if key not in seen:
                seen.add(key)
                rows.append((qid, identifier, {**identity, "title": title}))
    except ProviderError as exc:
        if exc.stop:
            raise  # Both archive lists use the same Wikidata endpoint.
    except SOURCE_ERRORS:
        pass  # Keep the valid prefix; every entry still needs full verification.
    return rows


def refresh_catalogue(store, *, sources=None, extract=video_frames, verify=authorized_archives, press=False):
    if sources is None:
        sources = (
            ("commons_film", (UPLOAD,), film_links, commons_video),
            ("internet_archive_film", ("archive.org",), internet_archive_links, internet_archive_video),
        )
    name = "sources/cinema.json"
    raw, rev = store.read(name)
    try:
        rows = json.loads(raw) if raw is not None else {}
    except (TypeError, ValueError):
        raise Blocked("cinema_source_registry_invalid") from None
    if not isinstance(rows, dict) or any(
            not re.fullmatch(r"Q[1-9][0-9]*", qid) or not isinstance(row, dict)
            or type(row.get("year")) is not int
            or (row.get("source_page") is not None and not isinstance(row["source_page"], str))
            for qid, row in rows.items()):
        raise Blocked("cinema_source_registry_invalid")
    eligible = {qid: row for qid, row in rows.items() if eligible_year(row.get("year"))}
    added = 0
    # Modern films from official press galleries first (owner decision 2026-11-29).
    # Used films stay in the catalogue; topic history excludes them at planning time.
    shared_stop = False
    if press:
        from .editorial_cinema_press import IdentityStopped, press_films
        known = set(rows)
        try:
            for qid, entry in press_films(known, limit=PRESS_PER_REFRESH):
                if qid in rows or not eligible_year(entry.get("year")):
                    continue
                rows[qid] = eligible[qid] = entry
                added += 1
        except IdentityStopped:
            shared_stop = True
        except SOURCE_ERRORS:
            pass
    known = {entry.get("source_page") for entry in eligible.values()}
    for source_type, domains, discover, lookup in sources:
        if shared_stop or len(eligible) >= MAX_FILMS:
            break
        try:
            candidates = _archive_candidates(discover)
        except ProviderError:
            break
        for qid, identifier, identity in candidates:
            if qid in rows:
                continue
            try:
                origin = lookup(identifier)
                if not origin or origin["source_page"] in known:
                    continue
                try:
                    verify(qid, origin, identity)
                except ProviderError as exc:
                    # Identity checks may use a shared service. A refusal
                    # here cannot safely be retried through another archive.
                    if exc.stop:
                        shared_stop = True
                        break
                    continue
                video = request(origin["asset_url"], domains, timeout=55, limit=MAX_VIDEO_BYTES)
                frames = extract(video)
            except ProviderError as exc:
                if exc.stop:
                    break  # Only the independent archive may still be tried.
                continue
            except SOURCE_ERRORS + (subprocess.SubprocessError,):
                continue
            if len(frames) < MIN_ARCHIVE_FRAMES:
                continue
            stills = []
            for timestamp, signature, data in frames:
                sha = digest(data)
                path = f"sources/cinema/{qid}/{sha}.jpg"
                store.immutable(path, data)
                stills.append({**identity, **origin, "source_type": source_type,
                               "scene": f"Frame at {timestamp:.2f} s", "timestamp_seconds": timestamp,
                               "perceptual_hash": signature, "sha256": sha, "private_path": path})
            rows[qid] = {**identity, "source_page": origin["source_page"], "stills": stills}
            eligible[qid] = rows[qid]
            known.add(origin["source_page"])
            added += 1
            if len(eligible) >= MAX_FILMS:
                break
    if added:
        store.write(name, json.dumps(rows, ensure_ascii=False).encode(), rev)
    return {"added": added, "available": len(eligible)}


if __name__ == "__main__":
    from os import environ
    from .editorial_zen_cloud import GitHubStore

    print(json.dumps(refresh_catalogue(GitHubStore(environ["EDITORIAL_PRIVATE_TOKEN"]), press=True)))
