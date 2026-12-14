#!/usr/bin/env python3
"""Read-only three-channel editorial quality audit. No approval or publication writes.

Local heuristics are advisory. Explicit flags for unavailable integrations are never
reported as a successful LanguageTool/URL/license/fact check.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
from html.parser import HTMLParser
from io import BytesIO
import json
from os import getpid
import re
from pathlib import Path
from stat import S_ISREG
from threading import local
from urllib.parse import urlparse

if __package__:
    from .editorial_ai_check import extract_text, ROOT, CONTENT
    from .editorial_dzen_feed import non_reader_element
    from .editorial_length import check_article_length
else:
    from editorial_ai_check import extract_text, ROOT, CONTENT
    from editorial_dzen_feed import non_reader_element
    from editorial_length import check_article_length

try:
    from .editorial_channels import (CHANNEL_KEYS, CINEMA_CHANNELS, LEGENDS_CHANNELS,
                                    SCIENCE_CHANNELS)
except ImportError:  # imported flat from src/
    from editorial_channels import (CHANNEL_KEYS, CINEMA_CHANNELS, LEGENDS_CHANNELS,
                                SCIENCE_CHANNELS)

CHANNELS = set(CHANNEL_KEYS)
STOPWORDS = {"который", "которая", "которые", "потому", "однако", "сейчас", "только", "после", "перед", "через", "когда", "потом", "снова", "можно", "очень", "этого", "также"}
CLICHES = ("не просто", "на самом деле", "стоит отметить", "важно понимать",
           "в современном мире", "таким образом", "в заключение", "погрузимся в")


def _tokens(text):
    try:
        from razdel import tokenize
        return [x.text.lower() for x in tokenize(text) if any(ch.isalpha() for ch in x.text)]
    except ImportError:
        return re.findall(r"[а-яёa-z]+", text.lower())


_MORPH = local()


def _russian_dictionary():
    """Reuse only the initialized analyzer on this worker, never article data."""
    import pymorphy3
    factory = pymorphy3.MorphAnalyzer
    pid = getpid()
    if getattr(_MORPH, "pid", None) != pid or _MORPH.factory is not factory:
        _MORPH.analyzer = factory()  # A failed load is not cached.
        _MORPH.factory, _MORPH.pid = factory, pid
    return _MORPH.analyzer


def morphology_repetitions(tokens):
    """Count repeated Russian lemmas; report unavailable if pymorphy3 is absent."""
    try:
        morph = _russian_dictionary()
    except (ImportError, OSError, ValueError) as exc:
        return {"status": "unavailable", "reason": str(exc)[:150], "repeated_lemmas": []}
    lemmas = Counter()
    # Counter preserves first occurrence order, including ties between lemmas.
    # This frequency table is local to one text and contains no cross-order state.
    for word, count in Counter(tokens).items():
        if len(word) < 5 or word in STOPWORDS or not re.fullmatch(r"[а-яё]+", word):
            continue
        lemmas[morph.parse(word)[0].normal_form] += count
    return {"status": "completed",
            "repeated_lemmas": [{"lemma": word, "count": count}
                                for word, count in lemmas.most_common(12) if count >= 8]}


def text_style(text):
    tokens = _tokens(text)
    long_sentences = []
    sentences = re.split(r"(?<=[.!?])\s+", text)
    for i, sentence in enumerate(sentences, 1):
        n = len(_tokens(sentence))
        if n > 35:
            long_sentences.append({"sentence": i, "words": n})
    words = [x for x in tokens if len(x) >= 5 and x not in STOPWORDS]
    counts = Counter(words)
    repeated = [{"word": w, "count": n} for w, n in counts.most_common(15) if n >= 8]
    return {
        "tokenizer": "razdel" if _razdel_available() else "regex_fallback",
        "words": len(tokens),
        "long_sentences": long_sentences[:30],
        "repeated_words": repeated[:12],
        "russian_morphology": morphology_repetitions(tokens),
        "cliche_occurrences": {term: len(re.findall(re.escape(term), text.lower())) for term in CLICHES if term in text.lower()},
        "note": "Suggestions to edit for clarity, not authorship evidence.",
    }


def _razdel_available():
    try:
        import razdel
        return True
    except ImportError:
        return False


URL_TEXT = re.compile(r"""https?://[^\s"'<>]+""", re.I)
MEDIA = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|bmp|tiff?|avif|mp4|webm)$", re.I)


def web_link(value, *, factual=False):
    """Filter broken records without aborting the rest of the advisory batch."""
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f]", value):
        return False
    try:
        location = urlparse(value)
        host = (location.hostname or "").rstrip(".")
        if (not host or location.username is not None or location.password is not None
                or location.scheme not in {"https", "http"}
                or location.port not in (None, 443 if location.scheme == "https" else 80)):
            return False
    except ValueError:
        return False
    return not factual or (location.scheme == "https" and host != "dzen.ru"
                           and not host.endswith(".dzen.ru") and not MEDIA.search(location.path))


class _PublicMarkup(HTMLParser):
    """Exclude hidden body URLs from both source credit and the external link list."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}

    def __init__(self, body):
        super().__init__()
        self.body, self.start = body, 0
        self.parts, self.hidden = [], []
        self.line_offsets = [0] + [m.end() for m in re.finditer("\n", body)]

    def _index(self):
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.append(tag)
            return
        if (tag in {"head", "noscript"} or non_reader_element(tag, attrs)
                or any(name == "aria-hidden" and (value or "").strip().casefold() == "true"
                       for name, value in attrs)):
            start = self._index()
            self.parts.append(self.body[self.start:start])
            self.start = start + len(self.get_starttag_text())
            if tag not in self.VOID:
                self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
            if not self.hidden:
                self.start = max(self.start, self.body.find(">", self._index()) + 1)

    def handle_comment(self, data):
        if not self.hidden:
            start = self._index()
            self.parts.append(self.body[self.start:start])
            end = self.body.find(">", start + len(data) + 2)
            self.start = end + 1 if end != -1 else len(self.body)

    def visible(self):
        # Slice the original text. Reconstructing entities changes plain query
        # strings like ?a=1&b=2 into different addresses.
        self.feed(self.body)
        self.close()
        if not self.hidden:
            self.parts.append(self.body[self.start:])
        return " ".join(self.parts)


class ProseLinks(HTMLParser):
    """Only links in visible prose can supplement the explicit bibliography."""

    SKIP = {"figure", "figcaption", "video", "audio", "svg", "script", "style", "template"}

    def __init__(self):
        super().__init__()
        self.urls = set()
        self.depth = 0
        self.href = None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1
        if tag == "a":
            self.href = dict(attrs).get("href")
        elif tag == "img":
            self.href = None

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.depth = max(0, self.depth - 1)
        if tag == "a":
            self.href = None

    def handle_data(self, data):
        if not self.depth and data.strip():
            if self.href:
                self.urls.add(self.href)
            else:
                self.urls.update(x.rstrip(".,);") for x in URL_TEXT.findall(data))


def source_items(article, key):
    rows = article.get(key)
    return rows if isinstance(rows, list) else []


def article_urls(article, *, factual=False):
    body = article.get("body_html") or ""
    visible = _PublicMarkup(body).visible()
    images = [row for row in source_items(article, "image_sources") if isinstance(row, dict)]
    if factual:
        photos = {row[k] for row in images for k in ("source_page", "asset_url", "license_url")
                  if isinstance(row.get(k), str)}
        parser = ProseLinks()
        parser.feed(visible)
        parser.close()
        urls = list(parser.urls - photos)
    else:
        # Filtering must not invent a URL or broaden external checks.
        public = set(URL_TEXT.findall(visible))
        urls = [x.rstrip(".,);") for x in URL_TEXT.findall(body) if x in public]
        urls.extend(row.get("source_page") for row in images)
    for item in source_items(article, "sources"):
        if isinstance(item, dict):
            urls.extend(item.get(key) for key in ("url", "source_page"))
        elif isinstance(item, str):
            urls.append(item)
    return sorted({x for x in urls if web_link(x, factual=factual)})


def image_slots(article):
    """Preserve original slot numbers, even around malformed references."""
    rows = article.get("image_files", [])
    if not isinstance(rows, list):
        return [], [(None, "invalid_image_list")]
    valid, invalid = [], []
    for slot, filename in enumerate(rows):
        if (not isinstance(filename, str) or not filename.strip() or "\x00" in filename
                or Path(filename).is_absolute() or ".." in Path(filename).parts):
            invalid.append((slot, "invalid_image_reference"))
        else:
            valid.append((slot, filename))
    return valid, invalid


def inspect_article(path):
    article = json.loads(path.read_text(encoding="utf-8"))
    channel = article.get("channel")
    text = extract_text(article.get("body_html", ""))
    chars, length_issue = check_article_length(article.get("body_html", ""), article.get("length_exception_reason"))
    slots, invalid = image_slots(article)
    imgs = [name for _, name in slots]
    sources = source_items(article, "image_sources")
    photo_refs = [item.get("file") for item in sources if isinstance(item, dict)]
    problems = [reason for _, reason in invalid]
    if channel not in CHANNELS:
        problems.append("unknown_channel")
    if length_issue:
        problems.append("short_article" if length_issue == "short_text" else length_issue)
    if len(imgs) < 7:
        problems.append("fewer_than_seven_images")
    if len(set(imgs)) != len(imgs):
        problems.append("repeated_image_file")
    missing = [s for s in imgs if not (ROOT / s).is_file()]
    if missing:
        problems.append("missing_image_files")
    if imgs and (not article.get("rights_reviewed") or not article.get("rights_basis")):
        problems.append("image_rights_need_manual_review")
    if channel in CINEMA_CHANNELS:
        # Fact-checking plot details and licensing film stills remain HUMAN tasks.
        if not sources or any(s not in photo_refs for s in imgs):
            problems.append("film_still_source_traceability_incomplete")
        if not article.get("rights_reviewed"):
            problems.append("film_still_rights_unverified")
    elif channel in SCIENCE_CHANNELS:
        # A channel subscription or a photo credit is not a factual source.
        if not article_urls(article, factual=True):
            problems.append("science_sources_not_recorded")
    elif channel in LEGENDS_CHANNELS:
        if re.search(r"\b(основано на реальных событиях|подлинная история)\b", text.lower()):
            problems.append("fiction_claim_of_reality_review")
    return {
        "slug": article.get("slug", path.stem),
        "channel": channel,
        "characters_without_whitespace": chars,
        "images": {"count": len(imgs), "missing": missing, "sources_recorded": len(sources),
                   "rights_reviewed": article.get("rights_reviewed") is True},
        "urls": article_urls(article),
        "style": text_style(text),
        "warnings": sorted(set(problems)),
        "publication_authorized": False,
        "human_review_needed": channel in ("cinema", "science") or bool(problems),
    }


def similarity_report(entries):
    """Internal duplicate detection across all three channels; not web plagiarism."""
    documents = []
    for path in entries:
        a = json.loads(path.read_text(encoding="utf-8"))
        text = extract_text(a.get("body_html", "")).lower()
        words = set(re.findall(r"[а-яё]{5,}", text))
        documents.append((a.get("slug", path.stem), a.get("title", ""), words))
    similar = []
    for i, (slug, title, words) in enumerate(documents):
        for slug2, title2, words2 in documents[i + 1:]:
            if not words or not words2:
                continue
            overlap = len(words & words2) / len(words | words2)
            title_score = SequenceMatcher(None, title.lower(), title2.lower()).ratio()
            if overlap >= .57 or title_score >= .82:
                similar.append({"a": slug, "b": slug2, "lexical_jaccard": round(overlap, 4),
                                "title_similarity": round(title_score, 4)})
    return similar


def image_hash_audit(paths):
    """Hash the same bytes once per path and report incomplete coverage."""
    try:
        from PIL import Image
        import imagehash
    except ImportError:
        imagehash = None

    def fingerprints(path):
        try:
            info = path.stat()
            if not S_ISREG(info.st_mode):
                return None, None, "read_failed"
            raw = path.read_bytes()
        except FileNotFoundError:
            return None, None, "missing_file"
        except (OSError, ValueError):
            return None, None, "read_failed"
        if len(raw) != info.st_size:
            return None, None, "incomplete_read"
        if not raw:
            return None, None, "empty_file"
        exact = hashlib.sha256(raw).hexdigest()
        if imagehash is None:
            return exact, None, None
        try:
            with Image.open(BytesIO(raw)) as image:
                return exact, imagehash.phash(image), None
        except ImportError:  # Optional numerical dependency loaded by phash.
            return exact, None, "visual_hash_unavailable"
        except (OSError, ValueError, Image.DecompressionBombError):
            return exact, None, "decode_failed"

    repeated, duplicates, hashes, unverified = [], [], [], []
    references, seen, by_path = {}, {}, {}
    # Only declared editorial slots count. The first slot also appears in
    # cover metadata, RSS enclosures and credits; these are not new usages.
    for path in dict.fromkeys(paths):
        a = json.loads(path.read_text(encoding="utf-8"))
        slug, channel = a.get("slug", path.stem), a.get("channel")
        slots, invalid = image_slots(a)
        unverified.extend({"article": slug, "channel": channel, "slot": slot, "image": None, "reason": reason}
                          for slot, reason in invalid)
        for slot, filename in slots:
            if filename in references:
                other, prior_slug, prior_channel, prior_slot = references[filename]
                # A repeated reference is not proof of duplicate bytes. It
                # remains visible even if the image is missing or undecodable.
                repeated.append({"method": "same_reference",
                                 "scope": "within_article" if other == path else "across_articles",
                                 "articles": [prior_slug, slug], "channels": [prior_channel, channel],
                                 "slots": [prior_slot, slot], "images": [filename, filename]})
            references[filename] = (path, slug, channel, slot)
            f = ROOT / filename
            # Keep only signatures for this audit, not the underlying bytes.
            if f not in by_path:
                by_path[f] = fingerprints(f)
            digest, visual, failure = by_path[f]
            if failure:
                unverified.append({"article": slug, "channel": channel, "slot": slot,
                                   "image": filename, "reason": failure})
            if digest is not None:
                if digest in seen and seen[digest][1] != filename:
                    duplicates.append({"method": "sha256", "articles": [seen[digest][0], slug],
                                       "images": [seen[digest][1], filename]})
                seen[digest] = (slug, filename)
            if visual is not None:
                hashes.append((slug, filename, visual))

    report = {"duplicates": repeated + duplicates, "sha256_duplicates": duplicates}
    if unverified:
        report["unverified"] = unverified
    if imagehash is None:
        report["near_duplicate_status"] = "unavailable (Pillow/imagehash not installed)"
        return report
    if not hashes and any(row["reason"] == "visual_hash_unavailable" for row in unverified):
        report["near_duplicate_status"] = "unavailable (visual hash dependency not installed)"
        return report
    perceptual = []
    for i, (slug, name, h) in enumerate(hashes):
        for slug2, name2, h2 in hashes[i + 1:]:
            dist = h - h2
            if name != name2 and dist <= 5:
                perceptual.append({"method": "perceptual_hash", "distance": dist,
                                   "articles": [slug, slug2], "images": [name, name2]})
    report["duplicates"].extend(perceptual)
    report["near_duplicate_status"] = "partial" if unverified else "completed"
    report["scanned_images"] = len(hashes)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--slug", help="Check a single existing article")
    parser.add_argument("--output", default=str(ROOT / "editorial-quality-reports"))
    args = parser.parse_args()
    all_files = sorted(CONTENT.glob("*.json"))
    selected = [p for p in all_files if p.stem == args.slug] if args.slug else all_files
    if not selected:
        parser.error("No matching articles found")
    dest = Path(args.output)
    dest.mkdir(parents=True, exist_ok=True)
    results = [inspect_article(p) for p in selected]
    urls = sorted(set(u for row in results for u in row["urls"]))
    # URL checker consumes only external URLs provided by articles.
    (dest / "links.txt").write_text("\n".join(urls) + ("\n" if urls else ""), encoding="utf-8")
    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "schema": "editorial-quality-v1",
        "channel_coverage": sorted(set(row["channel"] for row in results if row["channel"])),
        "results": results,
        "internal_similar_articles": similarity_report(all_files),
        "image_duplicates": image_hash_audit(all_files),
        "external_links_count": len(urls),
        "external_links_verified": False,
        "grammar_verified": False,
        "film_facts_verified": False,
        "science_facts_verified": False,
        "image_rights_verified_by_this_check": False,
        "ai_detection_separate_workflow": "editorial-ai-checks.yml",
        "publication_authorized": False,
    }
    (dest / "quality-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"articles": len(results), "channels": report["channel_coverage"],
                      "warnings": sum(len(x["warnings"]) for x in results),
                      "similarity_pairs": len(report["internal_similar_articles"]),
                      "links": len(urls), "image_duplicates": len(report["image_duplicates"].get("duplicates", [])),
                      "near_duplicate_status": report["image_duplicates"]["near_duplicate_status"],
                      "unverified_image_slots": len(report["image_duplicates"].get("unverified", [])),
                      "publication_authorized": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
