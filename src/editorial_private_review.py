"""Private, read-only second pass over completed packages and recorded provider costs."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
import json
import math
import re
from pathlib import Path
from statistics import median

from .editorial_ledger_audit import checked_bytes
from .editorial_memory import digest
from .editorial_no_repeat import words, normalize
from .editorial_zen_core import Core, amount


def text_signals(title, paragraphs, previous):
    flags = set()
    tokens = [words(p) for p in paragraphs]
    body = set().union(*tokens)
    if len(words(title)) >= 2 and not words(title) & body:
        flags.add("title_overlap_review")
    if any(len(a & b) >= 8 and len(a & b) / len(a | b) >= .75 for a, b in combinations(tokens, 2)):
        flags.add("repeated_paragraph_review")
    if any(len(body & other) >= 20 and len(body & other) / len(body | other) > .52 for other in previous):
        flags.add("archive_overlap_review")
    previous.append(body)
    return flags


def image_signals(rows):
    flags = set()
    for i, row in enumerate(rows):
        if row.get("section") != max(i, 1):
            flags.add("section_assignment_review")
        if row.get("scene_score_flags") is not False:
            flags.add("scene_alignment_review")
    if len(rows) >= 2 and rows[1]["cover_score"] > rows[0]["cover_score"]:
        flags.add("alternative_cover_review")
    for a, b in combinations(rows, 2):
        if (int(a["perceptual_hash"], 16) ^ int(b["perceptual_hash"], 16)).bit_count() <= 6:
            flags.add("visual_duplicate_review")
        x, y = a["image_embedding"], b["image_embedding"]
        if a["match_model"] == b["match_model"] and x and len(x) == len(y):
            similarity = sum(u*v for u,v in zip(x,y))
            if not math.isfinite(similarity) or similarity > .965:
                flags.add("visual_duplicate_review")
    return flags


def review_evidence(folder, rows):
    # Associate the independent checks with the exact accepted pixels, not just the slot.
    images = [row["sha256"] for row in rows]
    flags = set()
    reviews = [json.loads(p.read_bytes()) for p in folder.rglob("image-qa.json")]
    matching = [r["qwen"] for r in reviews if r.get("status") == "passed" and "qwen" in r
                and [item.get("sha256") for item in r["accepted_images"]] == images]
    if not matching or any(r.get("passed") is not True or r.get("issues") for r in matching):
        flags.add("contact_sheet_review")
    if any(r.get("best_cover_slot") != 0 for r in matching):
        flags.add("cover_disagreement")
    verified = set()
    for path in folder.rglob("image-*-qa.json"):
        rec = json.loads(path.read_bytes())
        i = rec.get("slot")
        if type(i) is not int or not 0 <= i < len(rows) or rec.get("original_sha256") != rows[i]["original_sha256"]:
            continue
        verdict = rec.get("qwen", {})
        if rec.get("status") == "passed" and verdict.get("passed") is True and verdict.get("evidence"):
            verified.add(i)
            if verdict.get("issues"):
                flags.add("visual_notes_review")
    if len(verified) != len(rows):
        flags.add("incomplete_pixel_evidence")
    return flags


def package_review(root):
    from docx import Document
    from docx.oxml.ns import qn
    import io
    previous, results = [], []
    for path in sorted((root / "articles").glob("*/delivery/manifest.json")):
        manifest = json.loads(path.read_bytes())
        raw = path.with_name("article.docx").read_bytes()
        folder = path.parents[1]
        if digest(raw) != manifest["sha256"] or digest(manifest["article"]) != folder.name:
            raise ValueError("package_mismatch")
        doc = Document(io.BytesIO(raw))
        paragraphs = doc.paragraphs
        images = [digest(p.part.related_parts[e.get(qn("r:embed"))].blob)
                  for p in paragraphs for e in p._p.xpath(".//a:blip")]
        rows = [json.loads((folder/"accepted"/f"{i}.json").read_bytes()) for i in range(manifest["images"])]
        if images != [row["sha256"] for row in rows]:
            raise ValueError("package_image_order_mismatch")
        flags = image_signals(rows) | review_evidence(folder, rows)
        first = next(i for i,p in enumerate(paragraphs) if p._p.xpath(".//a:blip"))
        flags.update(text_signals(paragraphs[0].text, [p.text for p in paragraphs[first:] if p.text], previous))
        headings = [paragraphs[i-1] for i in range(first+1, len(paragraphs))
                    if paragraphs[i]._p.xpath(".//a:blip") and paragraphs[i-1].style.name in ("Heading 1", "Heading 2")]
        if len(headings) != len(images)-1 or len({p.text.casefold().strip() for p in headings}) != len(headings):
            flags.add("section_sequence_review")
        if manifest["article"].split("/")[1] != "legends":
            flags.add("source_freshness_requires_recheck")
        results.append({"article": manifest["article"], "flags": sorted(flags),
                        "revisions": manifest.get("editorial_attempts")})
    return results


def model_report(db, root):
    groups = defaultdict(list)
    for operation, article, actual in db.execute("SELECT id,article,actual FROM spend WHERE actual IS NOT NULL"):
        if not operation.startswith(article + "/"):
            continue
        folder = root/"articles"/digest(article)/"requests"
        key = operation.rsplit("/", 1)[-1]
        receipt = folder/(key+".generation.json")
        reply = folder/(key+".json")
        if not receipt.is_file() or not reply.is_file():
            continue
        rec, data = json.loads(receipt.read_bytes()), json.loads(reply.read_bytes())
        if rec.get("operation") != operation or not rec.get("fingerprint") or rec["fingerprint"] != data.get("fingerprint"):
            continue
        elapsed = data.get("transport_seconds")
        if type(elapsed) not in (float, int) or not math.isfinite(elapsed) or elapsed < 0:
            continue
        groups[article.split("/")[1], rec["model"]].append((amount(actual), elapsed))
    return [{"channel": channel, "model": model, "sample": len(rows),
             "medianRub": str(median(r[0] for r in rows)), "medianSeconds": median(r[1] for r in rows)}
            for (channel, model), rows in sorted(groups.items())]


def recheck_sources(root, *, details=False):
    """Only public references are fetched. Original checkpoints stay untouched."""
    from concurrent.futures import ThreadPoolExecutor
    from .editorial_review import sources, quote_found, canonical, parse_article
    from .editorial_manifest import delivery_hashes
    from .editorial_cinema import STUDIO_DOMAINS, DISNEY_PRESS
    config = Path(__file__).resolve().parents[1] / "config/editorial_production.json"
    domains = (*json.loads(config.read_bytes())["science_source_domains"], *STUDIO_DOMAINS,
               DISNEY_PRESS, "www.wikidata.org")
    saved = defaultdict(list)
    quotes = defaultdict(set)
    references = defaultdict(set)
    unresolved = []
    for path in (root / "articles").glob("*/delivery/manifest.json"):
        folder = path.parents[1] / "inputs"
        manifest = json.loads(path.read_bytes())
        # Recheck the sealed source, not a second version with the same file name.
        source, visible = delivery_hashes(manifest)
        versions = {digest(canonical(parse_article(md.read_text(encoding="utf-8"))))
                    for md in folder.parent.rglob("*.md") if digest(md.read_bytes()) == source}
        if visible is not None and versions != {visible}:
            raise ValueError("article_text_hash_mismatch")
        for qa in (folder.parent / "quality").glob("*.json"):
            report = json.loads(qa.read_bytes())
            if (report.get("text_sha256") not in versions or report.get("facts", {}).get("status") != "completed"
                    or digest(qa.read_bytes()) != qa.stem or manifest.get("quality_sha256", qa.stem) != qa.stem):
                continue
            for fact in report.get("facts", {}).get("evidence", []):
                quotes[fact["source"]].add(fact["quote"])
                references[fact["source"], fact["quote"]].add(manifest["article"])
        for name in ("sources.json", "cinema-evidence.json"):
            file = folder / name
            if not file.exists():
                continue
            data = json.loads(file.read_bytes())
            for row in data if isinstance(data, list) else data["records"]:
                saved[row["url"]].append(row)
    def fetch(url):
        entity = re.fullmatch(r"https://www.wikidata.org/wiki/(Q[1-9][0-9]*)", url)
        if entity:
            from .movie_autonomous_research import WIKIDATA_API, fetch_json, identity_lines, release_years
            from .editorial_http import Blocked
            qid = entity[1]
            try:
                movie = fetch_json(WIKIDATA_API, {"action": "wbgetentities", "ids": qid,
                    "props": "claims|labels", "languages": "ru|en", "format": "json"})["entities"][qid]
                lines = identity_lines(qid, movie, "", release_years(movie), fetch_json)[-1]
                return {"status": "accessible", "text": "\n".join(lines)}
            except (Blocked, ValueError, KeyError, TypeError):
                return {"status": "unavailable", "reason": "catalogue_unavailable"}
        return sources([url], domains, text_limit=None)[0]
    counts = Counter()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for url, fresh in zip(saved, pool.map(fetch, saved)):
            for quote in quotes.get(url, ()):
                parts = quote.split(" … ")
                text = fresh.get("text", "")
                if text and all(normalize(part) and normalize(part) in normalize(text) for part in parts):
                    counts["quote_normalized_match"] += 1
                else:
                    status = ("quote_partial_match" if text and all(quote_found(part, text) for part in parts)
                              else "quote_requires_review")
                    counts[status] += 1
                    unresolved.append({"source": url, "status": status, "articles": sorted(references[url, quote]),
                                       "quoteSha256": digest(quote)})
            if fresh["status"] != "accessible":
                counts[fresh.get("reason", "unavailable")] += 1
            elif not all(r.get("body_sha256") for r in saved[url]):
                counts["no_comparable_hash"] += 1
            elif all(fresh["text"][:15000] == r.get("text") or fresh["body_sha256"] == r.get("body_sha256")
                     for r in saved[url]):
                counts["matching"] += 1
            else:
                counts["content_requires_review"] += 1
    counts["quote_source_not_in_checkpoint"] = sum(len(quotes[url]) for url in quotes.keys() - saved.keys())
    return {"counts": counts, "unresolved": unresolved} if details else counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--recheck-sources", action="store_true")
    args = parser.parse_args()
    packages = package_review(args.root)
    with closing(Core(":memory:", checkpoint=checked_bytes(args.root/"ledger.sqlite")).db) as db:
        models = model_report(db, args.root)
    print(json.dumps({"sourceChecks": recheck_sources(args.root, details=args.details) if args.recheck_sources else None, "packages": len(packages), "signals": Counter(f for p in packages for f in p["flags"]),
                      "timedRequests": sum(r["sample"] for r in models),
                      "publicationAuthorized": False, **({"reviews": packages, "models": models} if args.details else {})}))


if __name__ == "__main__":
    main()
