"""Read-only private RSS preflight for one already delivered article.

This neither publishes, nor authorizes release, nor changes any article
status. It only re-reads exact private artifacts by explicit identifiers and
reports integrity and layout facts. No private article text is ever printed:
the repository and its workflow logs are readable, so only hashes, counts and
fixed codes may leave this process.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from src.editorial_rss_preflight import PreflightBlocked, inspect_private
from src.editorial_zen_cloud import GitHubStore
from src.editorial_legends_reuse import inspect_legend_reuse, ReuseBlocked

ARTICLE_RE = r"agent:[a-f0-9-]{36}/(?:science|legends|cinema)/[1-9]"
SHA_RE = r"[0-9a-f]{64}"


def summarize(result):
    """Only verifiable metadata. Never the article body or its prose."""
    feed = result.get("rss") or {}
    return {
        "schema": result.get("schema"),
        "article": result.get("article"),
        "preview_ready": result.get("preview_ready"),
        "publication_authorized": result.get("publication_authorized"),
        "public_release_status": result.get("public_release_status"),
        "text_sha256": result.get("text_sha256"),
        "docx_sha256": result.get("docx_sha256"),
        "quality_sha256": result.get("quality_sha256"),
        "source_markdown_sha256": result.get("source_markdown_sha256"),
        "qa_link_status": result.get("qa_link_status"),
        "images": len(result.get("image_sha256") or []),
        "image_sha256": result.get("image_sha256"),
        "rights_status": result.get("rights_status"),
        "body_images": len(feed.get("image_paths") or []),
        "asset_paths": feed.get("image_paths"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private RSS preflight for one article.")
    parser.add_argument("--article", required=True,
                        help="Article identifier, e.g. agent:<uuid>/science/1")
    parser.add_argument("--quality", required=True,
                        help="SHA-256 of the exact private QA report file to check")
    parser.add_argument("--legends-reuse", action="store_true",
                        help="Only audit unpublished legends gallery metadata; never authorize reuse or publication")
    args = parser.parse_args(argv)
    article, quality = args.article.strip(), args.quality.strip()
    if not re.fullmatch(ARTICLE_RE, article) or not re.fullmatch(SHA_RE, quality):
        print("RSS_PREFLIGHT_BLOCKED_invalid_identifier", flush=True)
        return 1
    store = GitHubStore(os.environ.get("EDITORIAL_PRIVATE_TOKEN"))
    try:
        if args.legends_reuse:
            triage = inspect_legend_reuse(store, article, quality)
            print(json.dumps(triage, sort_keys=True), flush=True)
            return 1 if triage["findings"] else 0
        result = inspect_private(store, article, quality)
    except (PreflightBlocked, ReuseBlocked) as exc:
        print("RSS_PREFLIGHT_BLOCKED_" + str(exc), flush=True)
        return 1
    except Exception:
        # Never leak a provider message, a path or a credential.
        print("RSS_PREFLIGHT_BLOCKED_unavailable", flush=True)
        return 1
    print(json.dumps(summarize(result), ensure_ascii=False, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
