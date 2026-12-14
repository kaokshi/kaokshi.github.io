"""Scene-level mixed image discovery, generation, visual matching and cover selection."""
from collections import Counter
from functools import lru_cache
import io
import math
import json
from pathlib import Path
import re
from threading import Lock
from urllib.parse import quote, urlencode

from . import editorial_commons_images as commons
from .editorial_memory import digest, read_json, write, write_json
from .editorial_http import Blocked, ProviderError, request
from .editorial_dzen_feed import MIN_IMAGE_WIDTH
from .editorial_performance import timed
from .editorial_channels import CINEMA_CHANNELS, SCIENCE_CHANNELS

COMMONS = ("commons.wikimedia.org", "upload.wikimedia.org")
NASA = ("images-api.nasa.gov", "images-assets.nasa.gov", "images.nasa.gov")
NASA_TERMS = "https://www.nasa.gov/nasa-brand-center/images-and-media/"
NONPHOTO = re.compile(
    r"illustration|artist.s (?:impression|concept)|artwork|rendering|infographic|graphic|"
    r"diagram|ai.generated|synthetic image|computer.generated|simulation|montage|"
    r"drawing|generated with|concept art|collage|blender|diagramm", re.I)
RESTRICTED = re.compile(r"all rights reserved|copyright(?:ed| notice)|third.party|©|editorial use only", re.I)
LICENSES = {
    **{f"CC-{code.upper()}-{version}": f"https://creativecommons.org/licenses/{code}/{version}/"
       for code in ("by", "by-sa") for version in ("2.0", "2.5", "3.0", "4.0")},
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
}


def validate_plan(plan, section_count, channel, settings, *, licensed_photos=False):
    """Check a visual plan against the same contract the production route applies.

    The production plan lives in editorial_routerai_two_articles.plan_images and
    is enforced before any paid stage. This function is the offline twin of that
    check: it verifies the same layout, the same per-channel media rules and the
    same limits, so a plan accepted offline cannot fail later in the paid route.
    """
    blocks = plan.get("images")
    # Each story has one independent cover immediately after the contents, then
    # exactly one distinct illustration immediately below every section heading.
    if not 6 <= section_count <= 7:
        raise Blocked("image_plan_layout_requires_six_or_seven_sections")
    if (not isinstance(blocks, list) or len(blocks) != section_count + 1
            or not settings["minimum_images"] <= len(blocks) <= settings["maximum_images"]):
        raise Blocked("image_plan_count")
    subject = plan.get("subject")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 240:
        raise Blocked("image_plan_subject")
    sections, descriptions, kinds = set(), set(), set()
    # Mirror the media rules the production route applies in plan_images.
    if channel in CINEMA_CHANNELS:
        allowed, required = {"photo"}, {"photo"}
    elif licensed_photos and channel in SCIENCE_CHANNELS:
        allowed, required = {"photo", "diagram"}, {"photo", "diagram"}
    elif licensed_photos:
        allowed, required = {"photo"}, {"photo"}
    elif channel in SCIENCE_CHANNELS:
        allowed, required = {"illustration", "photo", "diagram"}, {"illustration", "photo", "diagram"}
    else:
        allowed, required = {"illustration"}, {"illustration"}
    for row in blocks:
        if not isinstance(row, dict):
            raise Blocked("image_plan_entry_invalid")
        section, kind = row.get("section"), row.get("kind")
        if type(section) != int or section not in range(1, section_count + 1):
            raise Blocked("image_plan_section_invalid")
        if kind not in allowed:
            raise Blocked("image_plan_kind_invalid")
        if any(not isinstance(row.get(k), str) or not 5 <= len(row[k].strip()) <= limit
               for k, limit in (("subject", 180), ("brief", 900))):
            raise Blocked("image_plan_brief_invalid")
        if kind == "photo" and (not isinstance(row.get("query"), str)
                                or not 2 <= len(row["query"].strip()) <= 130):
            raise Blocked("image_plan_query_invalid")
        brief = row["brief"].casefold().strip()
        if brief in descriptions:
            raise Blocked("image_plan_duplicate_prompt")
        sections.add(section)
        descriptions.add(brief)
        kinds.add(kind)
    distribution = Counter(row["section"] for row in blocks)
    if distribution[1] != 2 or any(distribution[i] != 1 for i in range(2, section_count + 1)):
        raise Blocked("image_plan_layout_distribution")
    if len(sections) != section_count:
        raise Blocked("image_plan_missing_section_or_medium")
    if kinds != required:
        raise Blocked("licensed_photos_required" if required == {"photo"} and channel != "science"
                      else "science_visual_mix_required")


def commons_photos(query, *, private_review=False, discovery_cache=None):
    """Reuse only parsed search metadata. Reapply the requested filter on every pass."""
    query = query + " filetype:bitmap" if len(query) < 133 else query
    discovery_cache = {} if discovery_cache is None else discovery_cache
    if query not in discovery_cache:
        try:
            hits = commons.search(query, limit=12, opener=lambda req, timeout: io.BytesIO(
                request(req.full_url, COMMONS, timeout=timeout, limit=3_000_000)))
        except commons.InvalidResponse:
            raise ProviderError("invalid_commons_response") from None
        discovery_cache[query] = hits["candidates"]
    rows = discovery_cache[query]
    matched = [row for row in rows if commons.matching_primary(row)]
    if rows and not matched:
        # Conflicting source metadata is not evidence that the query was
        # wrong. Never turn it into a reason to buy a new visual plan.
        raise ProviderError("invalid_commons_response")
    for row in matched:
        meta = " ".join(row[k] for k in ("title", "description", "categories"))
        terms = row["license_url"].replace("http://", "https://").removesuffix("/deed.en")
        verified = (row["license_claimed"] in LICENSES
                    and terms.rstrip("/") + "/" == LICENSES[row["license_claimed"]]
                    and row["artist"] and not row["restrictions"])
        if NONPHOTO.search(meta) or RESTRICTED.search(row["credit"]):
            continue
        if private_review and (row["restrictions"] or not row["artist"] or not row["license_claimed"]
                               or RESTRICTED.search(row["license_label"])):
            continue
        yield {"kind": "photo", "source": "Wikimedia Commons", "source_page": row["source_page"],
               "asset_url": row["asset_url"], "creator": row["artist"], "credit": row["credit"],
               "rights_status": "license_metadata_verified" if verified else "rights_review_pending",
               "license": row["license_claimed"], "license_url": terms,
               "attribution": row["attribution"] or row["artist"],
               "description": row["title"] + ": " + row["description"],
               "original_asset_url": commons.compatible_original(row), "domains": COMMONS}


def nasa_photos(query):
    params = urlencode({"q": query, "media_type": "image", "page_size": 14})
    url = "https://images-api.nasa.gov/search?" + params
    result = json.loads(request(url, NASA, timeout=15, limit=3_000_000))
    for item in result.get("collection", {}).get("items", []):
        meta = (item.get("data") or [{}])[0]
        description = f"{meta.get('title', '')}: {meta.get('description', '')}"
        author = meta.get("photographer") or meta.get("secondary_creator") or ""
        asset = next((x.get("href") for x in item.get("links", [])
                      if x.get("rel") == "preview"), None)
        if (not meta.get("nasa_id") or not asset or NONPHOTO.search(description)
                or RESTRICTED.search(description) or meta.get("copyright")):
            continue
        # NASA's general policy has exceptions. Review the specific credit before approval.
        yield {"kind": "photo", "source": "NASA Image and Video Library",
               "source_page": "https://images.nasa.gov/details/" + quote(meta["nasa_id"], safe=""),
               "asset_url": asset, "creator": author, "credit": meta.get("center", ""),
               "rights_status": "rights_review_pending", "license": "NASA media guidelines",
               "license_url": NASA_TERMS, "attribution": author,
               "description": description[:1300],
               "asset_manifest": "https://images-api.nasa.gov/asset/" + quote(meta["nasa_id"], safe=""),
               "domains": NASA}


@lru_cache(maxsize=1)
@timed("clip_model_load")
def clip_model():
    try:
        from transformers import CLIPModel, CLIPProcessor
        model_id = "openai/clip-vit-base-patch32"
        processor = CLIPProcessor.from_pretrained(model_id, use_fast=False)
        return model_id, processor, CLIPModel.from_pretrained(model_id).eval()
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        raise Blocked("visual_matcher_unavailable_" + type(exc).__name__) from None


VISUAL_LOCK = Lock()


def warm_visual_matcher():
    with VISUAL_LOCK:
        clip_model()


@timed("clip_similarity")
def similarity(image, captions):
    from .editorial_visual_matching import validate_visual_result

    try:
        with VISUAL_LOCK:
            import torch
            model_id, processor, model = clip_model()
            batch = processor(text=captions, images=image, return_tensors="pt", padding=True,
                              truncation=True, max_length=77)
            with torch.inference_mode():
                result = model(**batch)
                scores = (result.logits_per_image / model.logit_scale.exp())[0].tolist()
                embedding = result.image_embeds[0].tolist()
    except (ArithmeticError, AttributeError, IndexError):
        raise Blocked("visual_matcher_invalid_result") from None
    except (ImportError, OSError, ValueError, RuntimeError, TypeError) as exc:
        raise Blocked("visual_matcher_unavailable_" + type(exc).__name__) from None
    validate_visual_result(scores, embedding, len(captions))
    return model_id, [round(x, 4) for x in scores], [round(x, 4) for x in embedding]


def image_hashes(path):
    from PIL import Image, ImageOps
    import imagehash
    # A concurrent replacement must not mix a new digest with old pixels.
    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as image:
        return digest(raw), str(imagehash.phash(ImageOps.exif_transpose(image)))


def decode_candidate(raw):
    from PIL import Image, ImageOps, ImageStat

    with Image.open(io.BytesIO(raw)) as file:
        if file.width * file.height > 22_000_000 or min(file.size) < 480:
            raise ValueError("image_dimensions")
        if file.format not in ("JPEG", "PNG", "WEBP") or getattr(file, "is_animated", False):
            raise ValueError("image_format")
        image = ImageOps.exif_transpose(file).convert("RGB")
    # Reject the final displayed size *before* CLIP, paid review or any save.
    # Width alone is insufficient: tall portraits shrink to fit the 1200px cap.
    if image.width < MIN_IMAGE_WIDTH or image.width * 1200 < MIN_IMAGE_WIDTH * image.height:
        raise ValueError("image_too_narrow")
    contrast = ImageStat.Stat(image.convert("L")).stddev[0]
    if contrast < 15:
        raise ValueError("image_low_contrast")
    return image, contrast


def duplicate_reason(sha, raw_sha, phash, embedding, hashes, vectors):
    if any(previous in (sha, raw_sha) or (int(phash, 16) ^ int(near, 16)).bit_count() <= 6
           for previous, near in hashes):
        return "image_duplicate"
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in embedding):
        return "image_embedding_invalid"
    for previous in vectors:
        if not previous or not embedding:
            continue  # Historical records may only carry perceptual hashes.
        if len(embedding) != len(previous):
            return "image_embedding_incompatible"
        similarity = sum(a * b for a, b in zip(embedding, previous))
        if not math.isfinite(similarity):
            return "image_embedding_invalid"
        if similarity > .965:
            return "image_semantically_near_duplicate"
    return None


class ImageIndex:
    def __init__(self, memory, archive):
        self.memory = memory
        self.archive = []
        for path in archive:
            try:
                self.archive.append(image_hashes(path))
            except (OSError, ValueError):
                continue

    def save(self, raw, metadata, scene, subject, path, *, require_scene_score=True, inspect_pixels=None):
        import imagehash
        image, contrast = decode_candidate(raw)
        if inspect_pixels is not None:
            # One decode per candidate. A third-party pixel processor must
            # never change what we score, hash or write to the final file.
            inspect_pixels(image.copy())
        model, scores, embedding = similarity(image, [scene["subject"], subject,
                                            "an unrelated image with no connection with this topic"])
        scene_score_flags = scores[0] < .19 or scores[0] <= scores[2] + .015
        if require_scene_score and scene_score_flags:
            raise ValueError("image_scene_match_below_threshold")
        quality = (min(1, image.width / 1200) * .3
                   + min(1, contrast / 60) * .25
                   + max(0, 1 - abs(image.width / image.height - 1.5)) * .45)
        image.thumbnail((1440, 1200))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=89, optimize=True)
        rendered = buffer.getvalue()
        raw_sha, sha, phash = digest(raw), digest(rendered), str(imagehash.phash(image))
        with self.memory.lock:
            hashes = list(self.archive)
            vectors = []
            for existing in self.memory.root.glob("*/*/images/*.json"):
                if existing != path.with_suffix(".json"):
                    row = read_json(existing)
                    hashes.extend([(row["sha256"], row["perceptual_hash"]),
                                   (row["original_sha256"], row["perceptual_hash"])])
                    if row.get("match_model") == model and row.get("image_embedding"):
                        vectors.append(row["image_embedding"])
            reason = duplicate_reason(sha, raw_sha, phash, embedding, hashes, vectors)
            if reason:
                raise ValueError(reason)
            row = {**metadata, "file": path.name, "sha256": sha, "original_sha256": raw_sha,
                   "perceptual_hash": phash, "size": list(image.size), "match_model": model, "image_embedding": embedding,
                   "scene_similarity": scores[0], "topic_similarity": scores[1],
                   "scene_score_flags": scene_score_flags,
                   "cover_score": round(scores[1] * 2 + scores[0] * .3 + quality * .3, 4),
                   "section": scene["section"], "scene": scene["subject"]}
            write(path, rendered)
            write_json(path.with_suffix(".json"), row)
            self.memory.save()
        return row


def photo(scene, subject, path, index, *, experimental=False):
    if experimental:
        from .editorial_image_experiment import ranked_photo

        return ranked_photo(scene, subject, path, index)
    warm_visual_matcher()
    had_candidate = False
    errors = []
    for find in (commons_photos, nasa_photos):
        if index.memory.time_left() < 70:
            raise Blocked("production_deadline")
        try:
            for n, row in enumerate(find(scene["query"])):
                if n >= 5 or index.memory.time_left() < 40:
                    break
                had_candidate = True
                try:
                    raw = request(row["asset_url"], row.pop("domains"), timeout=10)
                    row["availability"] = "downloaded"
                    return index.save(raw, row, scene, subject, path)
                except (ValueError, OSError, ProviderError) as exc:
                    errors.append(str(exc) if isinstance(exc, ProviderError) else type(exc).__name__)
        except (ProviderError, ValueError, OSError) as exc:
            errors.append(str(exc) if isinstance(exc, ProviderError) else type(exc).__name__)
    detail = "photo_candidates_rejected" if had_candidate else "no_traceable_photo_found"
    raise Blocked(detail + (": " + ", ".join(dict.fromkeys(errors)) if errors else ""))


def select_cover(rows):
    populated = Counter(row["section"] for row in rows)
    eligible = [row for row in rows if row["section"] == 1 or populated[row["section"]] > 1]
    if not eligible:
        return None
    return max(eligible, key=lambda row: (row["cover_score"], row["sha256"]))["file"]
