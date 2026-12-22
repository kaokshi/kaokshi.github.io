"""Discover modern films with official editorial press stills on Disney UK Press.

Owner decision 2026-11-29: the Wikimedia video catalogue has almost no films from
1999 onwards, so recent films come from official press galleries ("Film still
from <title>", editorial use). Each film is matched to exactly one Wikidata film
item by its English label and the year in the gallery copyright line. Every still
is downloaded, decoded and pinned by SHA-256; rights stay "not_checked" in the
private package exactly as for the existing press stills.
"""
from html import unescape
from itertools import chain, islice
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlencode, urlsplit

from .editorial_cinema import (DISNEY_IMAGE_CDN, DISNEY_PRESS, SEARCHLIGHT_IMAGE_CDN, SEARCHLIGHT_PRESS,
                               eligible_year, press_scene_candidate, review_source_urls, searchlight_still_asset,
                               still_title_consistent, wikidata_entity_id)
from .editorial_dzen_feed import non_reader_element
from .editorial_http import Blocked, ProviderError, check_url, request
from .editorial_memory import digest
from .editorial_no_repeat import cinema_search_key

SITEMAP = f"https://{DISNEY_PRESS}/sitemap.xml"
QUERY = "https://query.wikidata.org/sparql"
SKIP = re.compile(r"premiere|event|chapter|episode|-s[0-9]+-|-1[0-9]{2}$|-[0-9]{3}$|jeff-goldblum|muppets-now|"
                  r"high-school-musical|secrets-of-the-whales|love-victor|cast-photos|press-conference|pixar-fest|"
                  r"inside-pixar|theme-park|parks|merch")
SLIDE_LABEL = re.compile(r'<li\b[^<>]*\sdata-id="([^"]+)"[^<>]*\saria-label="Slide: ([^"]*)"[^<>]*>')
SLIDE_IMAGE = re.compile(r'<img\b[^<>]*\ssrc="(https://lumiere-a\.akamaihd\.net/v1/images/[^"]+)"'
                         r'[^<>]*\salt="([^"]*)"[^<>]*>')
PRESS_IMAGE = re.compile(r'<img\b[^<>]*\ssrc="([^"]+)"[^<>]*>\s*<div class="swiper-lazy-preloader[^>]*>'
                         r'.*?</div>\s*</div>\s*<div class="caption swiper-no-swiping">(.*?)</div>', re.S)
MAX_GALLERIES = 400
MAX_STILL_BYTES = 8_000_000


class _PressMarkup(HTMLParser):
    """Retain source spelling, but never treat hidden markup as a gallery or sitemap."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}
    BREAK = "<!--omitted-->"  # Do not join a label and an image across a removed block.

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.append(tag)
        elif (tag == "noscript" or non_reader_element(tag, attrs)
              or (dict(attrs).get("aria-hidden") or "").strip().casefold() == "true"):
            self.parts.append(self.BREAK)
            if tag not in self.VOID:
                self.hidden.append(tag)
        else:
            self.parts.append(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        depth = len(self.hidden)
        self.handle_starttag(tag, attrs)
        del self.hidden[depth:]

    def handle_endtag(self, tag):
        if not self.hidden:
            self.parts.append(f"</{tag}>")
        elif tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data.replace("<", "&lt;"))

    def handle_comment(self, data):
        if not self.hidden and "<" in data:
            self.parts.append(self.BREAK)

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


def _visible_markup(text):
    parser = _PressMarkup()
    try:
        parser.feed(text)
        parser.close()
    except (AssertionError, ValueError):
        raise ValueError("invalid_press_markup") from None
    return "".join(parser.parts)


class IdentityStopped(Blocked):
    """Press and archive discovery share the Wikidata identity endpoint."""


MAX_PRESS_SLIDES = 70
SEARCHLIGHT_PREVIEW = re.compile(
    r'<div class="bgimg-outer mediaOverlay-hook" data-meta-id="([0-9]{1,12})" data-index="([0-9]{1,2})">'
    r'\s*<div class="bgimg" style="background-image:\s*url\(\x27([^\x27<>]+)\x27\)')
SEARCHLIGHT_SLIDE = re.compile(r'<div class="swiper-slide">')
SEARCHLIGHT_POPUP = re.compile(r'swiper-popup-meta-([0-9]{1,12})$')


class _SearchlightPopupMarkup(_PressMarkup):
    """Collect only public, thumbnail-linked dialogs without un-hiding other content."""

    def __init__(self, ids):
        super().__init__()
        self.ids = ids
        self.dialogs = {}
        self.active = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            if self.active is not None:
                self.depth += 1
            elif not self.hidden and len(attrs) == 2:
                values = dict(attrs)
                match = SEARCHLIGHT_POPUP.fullmatch(values.get("id") or "")
                if (match and match[1] in self.ids
                        and re.fullmatch(r"display:\s*none\s*;?", values.get("style") or "", re.I)):
                    self.active = (match[1], self.parts)
                    self.depth = 1
                    self.parts = []
                    return
        super().handle_starttag(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        if tag == "div":
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)
        else:
            super().handle_startendtag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "div" and self.active is not None:
            self.depth -= 1
            if self.depth == 0:
                ident, outer = self.active
                self.dialogs[ident] = ("".join(self.parts) if ident not in self.dialogs and not self.hidden
                                       else None)
                self.parts, self.active = outer, None
                return
        super().handle_endtag(tag)


class _SearchlightImage(HTMLParser):
    """Read the actual img attributes, not data-alt or quoted text in a different attribute."""

    def __init__(self, asset):
        super().__init__()
        self.asset = asset
        self.alt = None  # An ambiguous image tag must not clear an earlier dispute.

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            sources = [value for name, value in attrs if name == "src"]
            alts = [value for name, value in attrs if name == "alt"]
            if sources == [self.asset] and len(alts) <= 1:
                self.alt = " ".join((alts[0] or "").split()) if alts else ""


def _searchlight_pairs(markup):
    for block in re.split(_PressMarkup.BREAK + r"|(?=<img\b)", markup, flags=re.I):
        if match := PRESS_IMAGE.match(block):
            asset, label = match.groups()
            image = _SearchlightImage(unescape(asset))
            image.feed(block[:block.index(">") + 1])
            image.close()
            yield image.asset, label, image.alt


def _linked_searchlight_pairs(body, visible, source_page):
    previews = {}
    for ident, index, image in SEARCHLIGHT_PREVIEW.findall(visible):
        group = previews.setdefault(ident, {})
        index = int(index)
        try:
            # The public grid uses thumbnail transforms. Compare origins and
            # paths only; no thumbnail URL or composed URL is ever fetched.
            preview = urlsplit(unescape(image))._replace(query="").geturl()
            searchlight_still_asset(source_page, preview)
        except (Blocked, TypeError, ValueError):
            preview = None
        group[index] = preview if index not in group else None
    previews = {ident: group for ident, group in previews.items()
                if len(group) <= MAX_PRESS_SLIDES and set(group) == set(range(len(group))) and all(group.values())}
    if not previews:
        return
    modal = _SearchlightPopupMarkup(previews)
    modal.feed(body)
    modal.close()
    if modal.active is not None:
        return  # Do not use a partial or unclosed gallery.
    for ident, fragment in modal.dialogs.items():
        if not fragment:
            continue
        cards = SEARCHLIGHT_SLIDE.split(fragment)[1:]
        if len(cards) != len(previews[ident]):
            continue
        pairs = []
        for i, card in enumerate(cards):
            images = list(_searchlight_pairs(card))
            if len(images) != 1 or images[0][0] != previews[ident][i]:
                break  # Cover, neighbor, hidden markup or a conflicting rendition.
            pairs.append(images[0])
        else:
            yield from pairs


_SEARCHLIGHT_BACKSTAGE = re.compile(r"(?<!\S)behind ?the ?scenes(?!\S)")


def _searchlight_backstage(title, label_key):
    """Recognize a separate production label, not part of the film's name."""
    if _SEARCHLIGHT_BACKSTAGE.search(title):
        # Mask explicit title mentions only, leaving other occurrences as
        # evidence. An exact label equal to the title is also neutral here.
        if label_key.strip() == title:
            return False
        label_key = re.sub(rf"(?<!\S)((?:in|from|of) ){re.escape(title)}(?!\S)", r"\1#", label_key)
    return bool(_SEARCHLIGHT_BACKSTAGE.search(label_key))


def _searchlight_credit(title, year, asset, label, *, fresh=False):
    """Unlabelled text is neutral; explicit contrary evidence disqualifies this URL."""
    if label is None or not press_scene_candidate(asset, label):
        return "disputed"
    if not label:
        return "neutral"
    years = {int(y) for y in re.findall(r"©\s*((?:18|19|20)\d{2})\b", label)}
    credit = " " + cinema_search_key(label) + " "
    if fresh and _searchlight_backstage(title, credit):
        return "disputed"
    named = " in " + title + " " in credit
    matches = still_title_consistent(title, label, year, cast=True)
    if ((years and years != {year}) or re.search(r"on (?:the )?set", label, re.I)
            or (not matches and (named or (years and " in " in credit)
                                 or not still_title_consistent(title, label, year)))):
        return "disputed"
    return "verified" if matches and named and year in years else "neutral"


def searchlight_stills(film, fetch=request, decode=None, *, capture=None, limit=None):
    """Captioned in-film photos from the registered title's official press kit."""
    title = cinema_search_key(film.get("original_title"))
    if not title:
        return []
    url = next((url for url in review_source_urls(film) if urlsplit(url).hostname == SEARCHLIGHT_PRESS), None)
    if url is None:
        return []
    if decode is None:
        from .editorial_images import decode_candidate as decode
    body = fetch(url, (SEARCHLIGHT_PRESS,), timeout=15, limit=2_500_000).decode("utf-8", "replace")
    # A missing caption must never attach the next image's caption to
    # this asset. Only an explicit src is a candidate, never data-src.
    visible = _visible_markup(body)
    slides = islice(chain(_searchlight_pairs(visible), _linked_searchlight_pairs(body, visible, url)),
                    MAX_PRESS_SLIDES)
    # Only the bounded pre-plan discovery captures new image bytes. The
    # unbounded archive supplement keeps its previous selection contract.
    fresh = capture is not None and limit is not None
    # Inspect the same bounded slide window before the first download. A
    # second caption for the same URL can contradict the first in either order.
    candidates, disputed = [], set()
    for asset, label, alt in slides:
        label = " ".join(unescape(re.sub(r"<[^>]+>", "", label)).split())
        # Only the published caption can supply the title and copyright.
        # Alt may veto an asset, never replace or complete its caption.
        credit = _searchlight_credit(title, film["year"], asset, label, fresh=fresh)
        if credit == "disputed" or _searchlight_credit(title, film["year"], asset, alt, fresh=fresh) == "disputed":
            disputed.add(asset)
        elif credit == "verified":
            candidates.append((asset, label))

    result, seen, captured = [], set(), set()
    for asset, label in candidates:
        if limit is not None and (len(result) >= limit or len(seen) >= limit * 2):
            break
        if asset in seen or asset in disputed:
            continue
        seen.add(asset)
        try:
            searchlight_still_asset(url, asset)
        except (Blocked, TypeError, ValueError):
            continue  # Local rejection is not a refusal from the CDN.
        try:
            raw = fetch(asset, (SEARCHLIGHT_IMAGE_CDN,), timeout=12, limit=MAX_STILL_BYTES)
            decode(raw)
        except (Blocked, TypeError, ValueError, OSError) as exc:
            if isinstance(exc, ProviderError) and exc.stop:
                break
            continue
        sha = digest(raw)
        if capture is not None:
            if sha in captured:
                continue
            captured.add(sha)
            capture(asset, sha, raw)
        result.append({"source_page": url, "asset_url": asset, "year": film["year"], "qid": film["qid"],
                       "original_title": film["original_title"], "source_type": "official_press",
                       "scene": label.split(". Photo by", 1)[0][:300], "sha256": sha,
                       "attribution": "Searchlight Pictures", "license_url": url})
    return result


def _disney_links(xml, *, gallery=False):
    for value in re.findall(r"<loc>([^<]+)</loc>", _visible_markup(xml)):
        url = unescape(value)
        try:
            check_url(url, (DISNEY_PRESS,))
            parsed = urlsplit(url)
        except (Blocked, ValueError):
            continue
        if parsed.hostname == DISNEY_PRESS and (not gallery or parsed.path.startswith("/gallery/")):
            yield url


def gallery_urls(fetch=request):
    """Gallery pages from the press sitemap, newest last in the file, so read it backwards."""
    index = fetch(SITEMAP, (DISNEY_PRESS,), timeout=15, limit=200_000).decode("utf-8", "replace")
    urls = []
    for sitemap in _disney_links(index):
        body = fetch(sitemap, (DISNEY_PRESS,), timeout=20, limit=3_000_000).decode("utf-8", "replace")
        urls.extend(_disney_links(body, gallery=True))
    picked = [u for u in reversed(urls) if not SKIP.search(u)]
    return list(dict.fromkeys(picked))


TITLE_SUFFIX = re.compile(r"\s*[-–:]?\s*(logos?( and | & )(key art|images)|logo|poster,? stills.*|key art( and images)?|"
                          r"images|assets|stills|photos)\s*$", re.I)
NOT_STILL = re.compile(r"logo|poster|\btt\b|key ?art|title treatment|character|teaser|banner|payoff|one.?sheet|"
                       r"billboard|social|quad|lockup|wordmark", re.I)


def film_title(html):
    heading = re.findall(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    if not heading:
        return None
    title = unescape(re.sub(r"<[^>]+>", "", heading[0])).replace(" ", " ").strip()
    for _ in range(2):
        title = TITLE_SUFFIX.sub("", title).strip()
    return title if 2 <= len(title) <= 120 else None


def landscape(url):
    region = re.search(r"region=(\d+)%2C(\d+)%2C(\d+)%2C(\d+)", url)
    return region is None or int(region[3]) >= 1.3 * int(region[4])


DISNEY_PRELOAD = re.compile(r'<link rel="preload" as="image" href="([^"]+)"')
DISNEY_FRAME_URL = re.compile(
    rf'https://{re.escape(DISNEY_IMAGE_CDN)}/v1/images/([a-z0-9_-]+)\.(?:jpe?g|png)(?:\?region=(?:\d+%2C){{3}}\d+)?',
    re.I,
)
DISNEY_ORDINAL = re.compile(r"Slide: (.*?) \| ([1-9]\d?) of ([1-9]\d?)$", re.S)
DISNEY_PAGER_TRANSFORM = re.compile(r"(?:^|;)\s*transform:translate3d\([0-9.]+%,\s*0px,\s*0px\)\s*(?:;|$)")
DISNEY_SCENE_LABEL = re.compile(r"^film still from\s+", re.I)


class _DisneyCarouselMetadata(HTMLParser):
    """Emit references only from the public carousel's numbered image cards."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.closed = []

    def handle_starttag(self, tag, attrs):
        if len(self.stack) >= 96:
            raise ValueError("disney_carousel_nesting_limit")
        values = dict(attrs)
        parent = self.stack[-1] if self.stack else ("", "", None, False)
        _, parent_role, parent_row, hidden = parent
        role, row = "", None
        hidden = hidden or len(attrs) != len(values)
        if not hidden:
            classes = (values.get("class") or "").split()
            if tag == "div" and classes == ["gallery-content"]:
                role = "container"
            elif (tag == "ul" and parent_role == "container" and classes == ["inline-gallery-slides", "current"]
                  and values.get("aria-live") == "on"):
                role, row = "carousel", []
            elif (tag == "li" and parent_role == "carousel" and "content-container" in classes
                  and values.get("aria-roledescription") == "slide"):
                ordinal = DISNEY_ORDINAL.fullmatch(values.get("aria-label") or "")
                style = values.get("style") or ""
                if (ordinal and values.get("data-index") == str(int(ordinal[2]) - 1)
                        and f"image-{int(ordinal[2]) - 1}" in classes
                        and re.fullmatch(r"[a-z0-9_-]+", values.get("data-id") or "", re.I)
                        and DISNEY_PAGER_TRANSFORM.search(style)):
                    role, row = "slide", (
                        int(ordinal[2]), int(ordinal[3]), values["data-id"], ordinal[1], [])
                    # Ignore only the animation's off-screen visibility
                    # flag on this numbered, directly nested carousel item.
                    values["style"] = re.sub(r"(^|;)\s*visibility:\s*hidden(?=\s*(?:;|$))", r"\1", style, flags=re.I)
            elif (tag == "div" and parent_role == "slide" and classes == ["image-container"]
                  and set(values) <= {"class", "aria-hidden", "style"} and values.get("aria-hidden") == "true"
                  and re.fullmatch(r"(?:display:flex;align-items:center;height:[0-9]{1,4}px)?", values.get("style") or "")):
                role, row = "image", parent_row
                del values["aria-hidden"]  # The carousel announces the labelled slide, not its decorative copy.
            hidden = (tag == "noscript" or non_reader_element(tag, list(values.items()))
                      or (values.get("aria-hidden") or "").strip().casefold() == "true")
            if not hidden:
                if role == "slide":
                    parent_row.append(row)
                elif (tag == "img" and parent_role == "image" and classes in (["gallery-image"], ["gallery-image", "fixed-height"])
                      and isinstance(values.get("src"), str) and isinstance(values.get("alt"), str)):
                    parent_row[4].append((values["src"], values["alt"]))
        if tag not in _PressMarkup.VOID:
            self.stack.append((tag, role, row, hidden))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _PressMarkup.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in _PressMarkup.VOID:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            element, role, row, hidden = self.stack[i]
            if element == tag:
                if role == "carousel" and not hidden and i == len(self.stack) - 1:
                    self.closed.append(row)
                del self.stack[i:]
                return


def _disney_carousel_records(body, visible):
    preloaded = set(map(unescape, DISNEY_PRELOAD.findall(visible)))
    if not preloaded:
        return []
    parser = _DisneyCarouselMetadata()
    try:
        parser.feed(body)
        parser.close()
    except (AssertionError, ValueError):
        return []
    albums = [records for records in parser.closed if records]
    if len(albums) != 1:
        return []
    records, result = albums[0], []
    if not 7 <= len(records) <= 70:
        return []
    for i, (n, total, ident, caption, images) in enumerate(records, 1):
        if n != i or total != len(records) or len(images) != 1:
            return []
        asset, alt = images[0]
        parsed = DISNEY_FRAME_URL.fullmatch(asset)
        if not parsed or parsed[1] != ident or asset not in preloaded:
            return []  # Never join a preview, label or rendition from a different card.
        result.append((ident, caption, asset, alt))
    return result


def _disney_frame_key(url):
    # Canonical Disney image plus an optional documented region is the same
    # photograph. Keep its actual URL intact for fetch/hashing/provenance.
    # Do not extend this equivalence to unknown CDN queries or other origins.
    if DISNEY_FRAME_URL.fullmatch(url):
        return ("disney_original", url.partition("?")[0])
    return url


def parse_gallery(html, *, pending_labels=None):
    """Film title, copyright year (if stated) and landscape film stills of a gallery page."""
    visible = _visible_markup(html)
    title = film_title(visible)
    if not title:
        return None
    slides, years = [], set()
    # HTML permits omitted </li>. Either an opening or closing tag ends
    # the previous record, even if it lacked an image or an alt attribute.
    for block in re.split(_PressMarkup.BREAK + r"|(?=</?li\b)", visible, flags=re.I):
        header = SLIDE_LABEL.match(block)
        if header is None:
            continue
        ident, caption = header.groups()
        years.update(int(y) for y in re.findall(r"©\s*((?:19|20)\d{2})", unescape(caption)))
        images = re.findall(r"<img\b[^<>]*>", block, re.I)
        if len(images) == 1 and (image := SLIDE_IMAGE.fullmatch(images[0])):
            src, alt = map(unescape, image.groups())
            slides.append((ident, unescape(caption), src, alt, False))
    linked = _disney_carousel_records(html, visible)
    # Carousel IDs validated against original filenames can also identify
    # legacy-form slides showing a different crop of the same original.
    keys = {_disney_frame_key(asset): ("disney_asset", ident) for ident, _, asset, _ in linked}

    def key_for(src):
        base = _disney_frame_key(src)
        return keys.get(base, base)

    labels_by_key = {}
    for ident, caption, asset, alt in linked:
        years.update(int(y) for y in re.findall(r"©\s*((?:19|20)\d{2})", caption))
        slides.append((ident, caption, asset, alt, True))
    # Different release years in a combined gallery are ambiguous. A majority
    # vote does not establish that the remaining stills belong to this film.
    if len(years) > 1:
        return None
    year = next(iter(years), None)
    stills, disputed = [], set()
    for ident, caption, src, alt, carousel in slides:
        key = key_for(src)
        name = urlsplit(src).path.rsplit("/", 1)[-1]
        if (NOT_STILL.search(" ".join((caption, alt, name))) or not press_scene_candidate(src, caption, alt)
                or not still_title_consistent(title, caption, year) or not still_title_consistent(title, alt, year)
                or name.lower().endswith(".png")):
            disputed.add(key)
            continue
        if carousel:
            # Newly reachable cards need both an exact still label and a
            # matching, dated published cast caption. Do not infer this
            # evidence from an unlabelled slideshow, teaser or portrait.
            if not DISNEY_SCENE_LABEL.match(alt.strip()) or year is None or not re.search(rf"©\s*{year}\b", caption):
                continue
            if not still_title_consistent(title, caption, year, cast=True):
                disputed.add(key)
                continue
        if year is None and pending_labels is not None:
            # Keep every unabridged label, not just the last duplicate.
            labels_by_key.setdefault(key, []).extend((caption, alt))
        if not landscape(src):
            # Preserve the existing strict numbered-carousel behavior. On
            # legacy slides, a portrait crop alone is not evidence against a
            # different (landscape) crop; both still need consistent labels.
            if isinstance(key, tuple) and key[0] == "disney_asset":
                disputed.add(key)
            continue
        stills.append({"id": ident, "asset_url": src, "scene": (caption.split(" | ")[0].strip() or alt)[:300]})
    seen = {}
    for row in stills:
        key = key_for(row["asset_url"])
        if key not in disputed:
            seen.setdefault(key, row)
    unique = list(seen.values())
    if year is None and pending_labels is not None:
        for key, row in seen.items():
            pending_labels[row["asset_url"]] = labels_by_key[key]
    if len(unique) < 7:
        return None
    return {"original_title": title, "year": year, "stills": unique}


# The galleries belong to Disney UK Press, so the film must be produced or distributed
# by a Disney studio; this rules out same-titled films (e.g. "Wish" 2009 vs 2023).
DISNEY_FAMILY = ("FILTER EXISTS { ?film (wdt:P272|wdt:P750) ?co. ?co rdfs:label ?cl. "
                 "FILTER(LANG(?cl) = \"en\" && REGEX(?cl, \"Disney|Marvel|Lucasfilm|Pixar|20th Century|"
                 "Searchlight|Touchstone|Hulu\", \"i\")) }")


def wikidata_film(title, year=None, fetch=request):
    """Exactly one Wikidata film with this English label (and year when known), else None.

    Returns (qid, russian_or_english_title, release_year)."""
    if year is not None and not eligible_year(year):
        return None
    label = json.dumps(title, ensure_ascii=False)
    # Apply the filter after MIN: a re-release is not the original year.
    year_filter = f"HAVING (MIN(YEAR(?d)) = {int(year)})" if year else "HAVING (MIN(YEAR(?d)) >= 1999)"
    query = ("SELECT ?film ?ru (MIN(YEAR(?d)) AS ?y) WHERE { ?film wdt:P31 wd:Q11424; rdfs:label " + label + "@en; "
             "wdt:P577 ?d. " + DISNEY_FAMILY + " OPTIONAL { ?film rdfs:label ?ru. FILTER(LANG(?ru) = \"ru\") } } "
             "GROUP BY ?film ?ru " + year_filter + " LIMIT 3")
    raw = fetch(QUERY + "?" + urlencode({"format": "json", "query": query}), ("query.wikidata.org",),
                timeout=20, limit=200_000)
    try:
        rows = json.loads(raw)["results"]["bindings"]
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 3:
        return None
    # This is an exact identity query, not a discovery list. A contradictory
    # or unparseable match must not disappear behind a later row for that QID.
    matches = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        qid = wikidata_entity_id(row.get("film"))
        value = row.get("y")
        release = value.get("value") if isinstance(value, dict) else None
        if not qid or not isinstance(release, str) or not re.fullmatch(r"[0-9]{4}", release):
            return None
        number = int(release)
        if not eligible_year(number) or year is not None and number != year:
            return None
        local = title
        if "ru" in row:
            label = row["ru"]
            local = label.get("value") if isinstance(label, dict) else None
            if not isinstance(local, str) or not local.strip():
                return None
        matches.add((qid, local, number))
    return next(iter(matches)) if len(matches) == 1 else None


def press_films(known, *, fetch=request, decode=None, limit=8):
    """Yield (qid, entry) for new films with at least seven decodable stills."""
    if decode is None:
        from .editorial_images import decode_candidate as decode
    found = 0
    for url in gallery_urls(fetch)[:MAX_GALLERIES]:
        if found >= limit:
            break
        try:
            labels = {}
            page = parse_gallery(fetch(url, (DISNEY_PRESS,), timeout=20, limit=3_000_000).decode("utf-8", "replace"),
                                 pending_labels=labels)
            if not page or (page["year"] is not None and not eligible_year(page["year"])):
                continue
        except (Blocked, KeyError, ValueError, OSError) as exc:
            if isinstance(exc, ProviderError) and exc.stop:
                return
            continue
        try:
            match = wikidata_film(page["original_title"], page["year"], fetch)
        except (Blocked, KeyError, ValueError, TypeError, AttributeError, OSError) as exc:
            if isinstance(exc, ProviderError) and exc.stop:
                raise IdentityStopped("cinema_identity_provider_stopped") from exc
            continue
        if (not match or match[0] in known or not eligible_year(match[2])
                or page["year"] is not None and page["year"] != match[2]):
            continue
        qid, title, year = match
        if page["year"] is None:
            # A gallery without a copyright date was parsed before we knew
            # which edition it names. Recheck only the surviving candidates.
            page["stills"] = [row for row in page["stills"] if row["asset_url"] in labels
                              and all(still_title_consistent(page["original_title"], label, year)
                                      for label in labels[row["asset_url"]])]
            if len(page["stills"]) < 7:
                continue
        del labels
        page["year"] = year
        stills = []
        seen_hashes = set()
        stopped = False
        for row in page["stills"]:
            asset = urlsplit(row["asset_url"])
            if asset.hostname != DISNEY_IMAGE_CDN or not asset.path.startswith("/v1/images/"):
                continue
            try:
                raw = fetch(row["asset_url"], (DISNEY_IMAGE_CDN,), timeout=20, limit=MAX_STILL_BYTES)
                decode(raw)
            except (Blocked, TypeError, ValueError, OSError) as exc:
                if isinstance(exc, ProviderError) and exc.stop:
                    stopped = True
                    break
                continue
            sha = digest(raw)
            if sha in seen_hashes:
                continue
            seen_hashes.add(sha)
            stills.append({"source_page": url, "asset_url": row["asset_url"], "year": page["year"], "qid": qid,
                           "original_title": page["original_title"], "source_type": "official_press",
                           "scene": row["scene"] or "Film still from " + page["original_title"],
                           "sha256": sha, "attribution": "Disney UK Press",
                           "license": "Editorial use only", "license_url": url})
        if len(seen_hashes) >= 7:
            known.add(qid)
            found += 1
            yield qid, {"title": title, "original_title": page["original_title"], "year": year, "stills": stills}
        if stopped:
            return  # All remaining galleries depend on this same CDN.
