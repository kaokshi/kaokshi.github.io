"""Private offline preview of one scoped three-channel batch. Never a release.

Only an immutable private snapshot can supply material. No discovery of
unrelated articles, model or dispatch calls, approvals, or public writes.
"""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED
import io
import json
import os
import re
import sqlite3

from . import build
from .editorial_dzen_feed import MIN_IMAGE_WIDTH, sanitize_body, item_body
from .editorial_image_provenance import (image_record, metadata_sha256, require_release_rights,
                                         with_attribution)
from .editorial_images import duplicate_reason
from .editorial_length import article_body_text, length_policy
from .editorial_manifest import SCHEMA as MANIFEST_SCHEMA, delivery_hashes
from .editorial_memory import digest, install_new_file
from .editorial_no_repeat import normalize
from .editorial_plan_contract import checkpoint_record
from .editorial_publish import inspect_candidate, slug_of
from .editorial_review import words
from .editorial_zen_cloud import STATE, blob_sha
from .editorial_zen_core import (STAGES, Core, image_evidence, validate_editorial_settings,
                                 validate_plan)

TARGET = {"cinema": 10, "legends": 10, "science": 10}
JOB = re.compile(r"agent:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
ENCODED = "{http://purl.org/rss/1.0/modules/content/}encoded"
QA = {"language_tool", "model_a", "editorial", "facts", "image_review", "rights"}


class BatchBlocked(ValueError):
    """Only fixed reason codes may leave the private process."""


def _need(value, code):
    if not value:
        raise BatchBlocked(code)


def _hex(value, size):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{%d}" % size, value)


def scope_articles(orders, get_intent):
    """Resolve explicit ledger intents only. Counts never establish readiness."""
    _need(type(orders) is list and 1 <= len(orders) <= sum(TARGET.values()), "orders_invalid")
    jobs, articles = set(), []
    for item in orders:
        _need(type(item) is dict and set(item) == {"job", "intent_sha256"}
              and isinstance(item["job"], str) and JOB.fullmatch(item["job"])
              and _hex(item["intent_sha256"], 64) and item["job"] not in jobs, "orders_invalid")
        job = item["job"]
        raw = get_intent(job)
        _need(isinstance(raw, (bytes, str)) and digest(raw) == item["intent_sha256"], "intent_changed")
        intent = checkpoint_record(raw, "intent_invalid")
        _need(intent.get("lengthPolicy") == "v3" and "releaseAt" in intent, "order_policy_mismatch")
        validate_editorial_settings(intent.get("editorialSettings"))
        plan = validate_plan(intent, intent["releaseAt"], set(TARGET))
        jobs.add(job)
        articles.extend(Core.articles(job, plan))
    counts = Counter(a.split("/")[1] for a in articles)
    _need(all(counts[ch] <= n for ch, n in TARGET.items()), "order_overflow")
    return articles, {ch: n - counts[ch] for ch, n in TARGET.items()}


def _stages(db, article):
    rows = {s: checkpoint_record(raw, "stage_invalid") for s, raw in db.execute(
        "SELECT stage, result FROM stages WHERE article=?", (article,))}
    _need(set(rows) == set(STAGES) and all(r.get("status") == "passed" for r in rows.values()),
          "stage_incomplete")
    for row in rows.values():
        checks = row.get("checks")
        _need(isinstance(checks, dict) and all(v == "passed" for v in checks.values()),
              "stage_checks_incomplete")
    _need(QA <= rows["qa"]["checks"].keys()
          and rows["package"]["checks"].get("private_package") == "passed", "qa_or_rights_incomplete")
    return rows["images"]["checks"]


class _Snapshot:
    """Bind every exact path to one Git object and never expose a write method."""
    def __init__(self, store, commit):
        _need(_hex(commit, 40) and store.branch == commit, "snapshot_scope_invalid")
        self.store, self.commit, self.cache = store, commit, {}

    def read(self, name):
        _need(self.store.branch == self.commit, "snapshot_changed")
        if name not in self.cache:
            raw, sha = self.store.read(name)
            _need(self.store.branch == self.commit and isinstance(raw, bytes)
                  and blob_sha(raw) == sha, "snapshot_file_invalid")
            self.cache[name] = (raw, sha)
        return self.cache[name]

    def data(self, name):
        return self.read(name)[0]


def _candidate(db, snapshot, article, now, checks):
    prefix = "articles/" + digest(article) + "/"
    manifest = checkpoint_record(snapshot.data(prefix + "delivery/manifest.json"), "manifest_invalid")
    _need(manifest.get("schema") == MANIFEST_SCHEMA and manifest.get("article") == article,
          "unpinned_delivery")
    delivery_hashes(manifest)
    # The ordinary verifier also checks the DOCX, cached RSS, CTA, both text
    # versions, grammar, fact review, model checks, sidecars and gallery order.
    with length_policy("v3"):
        post = inspect_candidate(snapshot, article, publish_at=now.isoformat())
    require_release_rights(post["image_sources"])
    origin = post["publish_source"]
    cached = checkpoint_record(snapshot.data(prefix + "delivery/rss-article.json"), "cached_feed_invalid")
    _need(cached.get("publication_authorized") is False and cached.get("asset_namespace") == digest(article)
          and all(cached.get(k) == post[k] for k in ("body_html", "image_files")), "cached_feed_changed")
    quality = checkpoint_record(snapshot.data(prefix + "quality/" + origin["quality_sha256"] + ".json"),
                                "quality_invalid")
    count = len(post["image_sources"])
    rows = [image_record(snapshot.data(prefix + f"accepted/{i}.json")) for i in range(count)]
    _need(quality.get("image_metadata_sha256") == metadata_sha256(rows), "ordered_review_unpinned")
    evidence = dict(db.execute("SELECT slot, evidence FROM images WHERE article=?", (article,)))
    _need(set(evidence) == set(range(count)) and all(
        checks.get(f"slot_{i}") == "passed" and evidence[i] == image_evidence(row)
        for i, row in enumerate(rows)), "registered_images_changed")
    _need(post["publication_authorized"] is False and post["release_hold"] is True, "not_private")
    return dict(post, path=f"/{post['channel']}/{post['slug']}/", date=now), rows


def _baseline(pub, base, posts):
    _need(isinstance(pub, dict) and set(pub) == set(TARGET), "baseline_invalid")
    for ch, guids in pub.items():
        expected = sorted(base + p["path"] for p in posts if p["channel"] == ch)
        _need(isinstance(guids, list) and all(isinstance(g, str) for g in guids)
              and sorted(guids) == expected and len(set(guids)) == len(guids), "public_inventory_changed")


def _no_reuse(post, previous):
    terms = words(article_body_text(post["body_html"]))
    title = normalize(post["title"])
    _need(terms and title, "empty_article")
    for other in previous:
        _need(post["path"] != other["path"] and title != normalize(other["title"]), "article_already_used")
        prior = words(article_body_text(other["body_html"]))
        _need(len(terms & prior) <= .52 * len(terms | prior), "article_overlap")


def _add_images(z, snapshot, post, rows, widths, lengths, hashes, vectors, used):
    from PIL import Image, ImageOps
    from imagehash import phash

    channel = post["channel"]
    prefix = "articles/" + digest(post["publish_source"]["article"]) + "/" + channel + "/images/"
    for source, row in zip(post["image_sources"], rows, strict=True):
        name = source["file"]
        raw = snapshot.data(prefix + row["file"])
        sha, original = digest(raw), row["original_sha256"].lower()
        _need(sha == source["sha256"] == row["sha256"] and not {sha, original} & used,
              "image_changed_or_reused")
        with Image.open(io.BytesIO(raw)) as image:
            _need(image.format == "JPEG" and image.width * image.height <= 22_000_000, "jpeg_invalid")
            image.load()
            oriented = ImageOps.exif_transpose(image)
            _need(list(oriented.size) == row["size"] and oriented.width >= MIN_IMAGE_WIDTH, "image_size_invalid")
            perceptual = str(phash(oriented))
        reason = duplicate_reason(sha, original, perceptual, row["image_embedding"], hashes,
                                  vectors.setdefault(row["match_model"], []))
        _need(reason is None, "image_similarity_review_required")
        hashes.append((sha, perceptual))
        vectors[row["match_model"]].append(row["image_embedding"])
        used.update((sha, original))
        _need(source["path"] not in widths and name not in lengths, "asset_collision")
        widths[source["path"]] = oriented.width
        lengths[name] = len(raw)
        z.writestr(name.removeprefix("content/"), raw)


def checked_feed(ch, ordered, base, widths, lengths):
    """Reject even one silently omitted item, old or new, after the normal RSS render."""
    raw = build.rss(ch, build.CHANNELS[ch], ordered, base, widths, lengths=lengths).encode()
    root = ET.fromstring(raw)
    items = root.findall("channel/item")
    _need(root.tag == "rss" and root.get("version") == "2.0" and len(root.findall("channel")) == 1
          and root.findtext("channel/link") == f"{base}/{ch}/", "feed_channel_invalid")
    guids = [base + post["path"] for post in ordered]
    _need([i.findtext("guid") for i in items] == guids and len(set(guids)) == len(guids),
          "feed_inventory_changed")
    for node, post, guid in zip(items, ordered, guids, strict=True):
        cover = node.find("enclosure")
        names = post["image_files"]
        urls = [base + "/" + name.removeprefix("content/") for name in names]
        body = node.findtext(ENCODED)
        expected = item_body(post["title"], build.abs_content(
            with_attribution(post["body_html"], post.get("image_sources")), base))
        _need(node.findtext("link") == guid and node.findtext("title") == post["title"]
              and node.findtext("category") == "native-draft" and body == expected
              and sanitize_body(body)[1] == urls and cover is not None
              and cover.get("url") == urls[0] and cover.get("length") == str(lengths[names[0]]),
              "feed_item_changed")
    return raw


def _bound_scope(scope, store, db, previous, base):
    _need(type(scope) is dict and set(scope) == {
        "schema", "private_commit", "ledger_blob", "orders", "public_guids"}
        and scope["schema"] == "private-rss-scope-v1"
        and _hex(scope["ledger_blob"], 40), "snapshot_scope_invalid")
    _baseline(scope["public_guids"], base, previous)
    ledger = _Snapshot(store, scope["private_commit"]).data(STATE)
    _need(len(ledger) <= 20_000_000 and blob_sha(ledger) == scope["ledger_blob"], "ledger_changed")
    db.deserialize(ledger)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")

    def lookup(job):
        rows = db.execute("SELECT intent FROM jobs WHERE id=?", (job,)).fetchall()
        _need(len(rows) == 1, "order_missing")
        return rows[0][0]

    articles, missing = scope_articles(scope["orders"], lookup)
    _need(not any(missing.values()), "order_scope_incomplete")
    old = {p["slug"] for p in previous}
    _need(not any(slug_of(a) in old for a in articles), "article_already_used")
    return articles


def _assemble(z, store, scope, db, now):
    settings, base = build.config()
    _need(settings.get("publication_enabled") is True and base.startswith("https://"), "baseline_unavailable")
    previous = build.read_posts(now)
    articles = _bound_scope(scope, store, db, previous, base)
    # All ledger checks precede the first private body read.
    checks = {a: _stages(db, a) for a in articles}
    widths, lengths = build._site_images(previous)
    used = {row[k].lower() for post in previous for row in post.get("image_sources", [])
            for k in ("sha256", "original_sha256") if row.get(k)}
    hashes, vectors, additions, pins = [], {}, [], []
    for article in articles:
        snapshot = _Snapshot(store, scope["private_commit"])
        post, rows = _candidate(db, snapshot, article, now, checks[article])
        _no_reuse(post, previous + additions)
        _add_images(z, snapshot, post, rows, widths, lengths, hashes, vectors, used)
        additions.append(post)
        pins.append({"article_sha256": digest(article), "package": post["publish_source"]["package_sha256"],
                     "quality": post["publish_source"]["quality_sha256"],
                     "image_metadata": metadata_sha256(rows)})
    _need(Counter(p["channel"] for p in additions) == TARGET, "batch_count_mismatch")
    feeds = {}
    for ch in TARGET:
        ordered = [p for p in additions + previous if p["channel"] == ch]
        raw = checked_feed(ch, ordered, base, widths, lengths)
        feeds[ch] = {"sha256": digest(raw), "items": len(ordered), "new": TARGET[ch]}
        z.writestr(f"feeds/{ch}.xml", raw, compress_type=ZIP_DEFLATED)
    _need(store.branch == scope["private_commit"], "snapshot_changed")
    note = {"schema": "private-rss-preview-v1", "publication_authorized": False, "release_hold": True,
            "private_commit": scope["private_commit"], "ledger_blob": scope["ledger_blob"],
            "as_of_utc": now.isoformat(), "feeds": feeds, "delivery_pins": pins}
    z.writestr("preview.json", json.dumps(note, sort_keys=True).encode())
    return note


def stage_preview(store, scope, destination):
    """Expose only a complete verified ZIP, outside the checkout. Never overwrite."""
    target = Path(destination)
    parent = target.parent.resolve(strict=True)
    _need(target.is_absolute() and parent == target.parent and target.suffix == ".zip"
          and not parent.is_relative_to(build.BASE.resolve())
          and not any((p / ".git").exists() for p in (parent, *parent.parents))
          and not parent.stat().st_mode & 0o077, "private_directory_required")
    _need(not target.exists() and not target.is_symlink(), "preview_already_exists")
    staged = None
    try:
        with closing(sqlite3.connect(":memory:")) as db, NamedTemporaryFile(
                dir=parent, prefix=".rss-", delete=False) as tmp:
            staged = Path(tmp.name)
            with ZipFile(tmp, "w") as z:
                note = _assemble(z, store, scope, db, datetime.now(timezone.utc))
            tmp.flush()
            os.fsync(tmp.fileno())
        with ZipFile(staged) as z:
            _need(z.testzip() is None and len(z.namelist()) == len(set(z.namelist()))
                  and json.loads(z.read("preview.json")) == note, "archive_invalid")
            for ch, facts in note["feeds"].items():
                _need(digest(z.read(f"feeds/{ch}.xml")) == facts["sha256"], "archive_invalid")
        install_new_file(staged, target)
        return note
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
