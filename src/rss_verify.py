#!/usr/bin/env python3
"""Verify built RSS feeds for each channel against the Dzen contract.

Never populates or publishes a feed. The checks follow the Dzen specification
for a publisher feed: the mandatory elements of an item, the category values
that carry the publication method, the format, the indexing and the
commenting mode, and the element set of the article text.
"""
from pathlib import Path
from xml.etree import ElementTree as ET
import json
import re
import sys

if __package__:
    from .editorial_dzen_feed import has_non_reader_markup, headline_problem
else:
    from editorial_dzen_feed import has_non_reader_markup, headline_problem

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
FEEDS = {"cinema", "legends", "science", "all"}
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
REQUIRED_CATEGORIES = ("native-draft", "format-article", "index", "comment-all")
ALLOWED_TAGS = frozenset({
    "p", "a", "b", "i", "u", "s", "h1", "h2", "h3", "h4",
    "blockquote", "ul", "ol", "li", "figure", "figcaption", "img",
})


def validate():
    result = {}
    for channel in sorted(FEEDS):
        path = SITE / "feeds" / (channel + ".xml")
        if not path.is_file():
            result[channel] = {"valid": False, "reason": "missing_feed"}
            continue
        try:
            root = ET.parse(path).getroot()
            target = root.find("channel")
            if root.tag != "rss" or target is None or not target.findtext("title"):
                raise ValueError("Not a valid RSS 2.0 channel")
            items = target.findall("item")
            # An article appears in both its channel and the combined feed;
            # only an identity repeated within one feed is a collision.
            identities = {"guid": set(), "link": set()}
            for item in items:
                problems = item_problems(item)
                if problems:
                    raise ValueError(",".join(problems))
                for name, seen in identities.items():
                    value = item.findtext(name).strip()
                    if value in seen:
                        raise ValueError(f"{name}_duplicate")
                    seen.add(value)
            result[channel] = {"valid": True, "item_count": len(items)}
        except (ET.ParseError, OSError, ValueError) as exc:
            result[channel] = {"valid": False, "reason": str(exc)}
    return result


def item_problems(item):
    """The fixed codes of the problems of one item of a Dzen feed."""
    problems = []
    for name in ("title", "link", "guid", "pubDate"):
        if not (item.findtext(name) or "").strip():
            problems.append(f"{name}_missing")
        elif name in ("guid", "link") and len(item.findall(name)) != 1:
            problems.append(f"{name}_ambiguous")
    categories = [row.text for row in item.findall("category")]
    for value in REQUIRED_CATEGORIES:
        if value not in categories:
            problems.append(f"category_{value}_missing")
    whole = item.findtext(CONTENT_NS + "encoded")
    if not whole:
        problems.append("content_encoded_missing")
        return problems
    issue = headline_problem(item.findtext("title"), whole)
    if issue:
        problems.append(issue)
    for tag in re.findall(r"<\s*/?\s*([a-zA-Z0-9]+)", whole):
        if tag.lower() not in ALLOWED_TAGS:
            problems.append(f"tag_{tag.lower()}_not_allowed")
            break
    else:
        if has_non_reader_markup(whole):
            problems.append("non_reader_markup")
    if item.find("enclosure") is None:
        problems.append("enclosure_missing")
    return problems


if __name__ == "__main__":
    checks = validate()
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    if not all(row["valid"] for row in checks.values()):
        sys.exit(1)
