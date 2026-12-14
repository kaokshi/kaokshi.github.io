"""Opt-in scene ranking, with pinned CPU models and independent caption evidence."""
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
import math
import os
from pathlib import Path
import re
from threading import RLock

from .editorial_performance import measure, timed
from .editorial_http import Blocked
from .editorial_channels import CHANNEL_KEYS

SIGLIP = ("google/siglip2-base-patch16-224", "75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2")
FLORENCE = ("florence-community/Florence-2-base", "00921df66db728a9ceb750f5eca43e5c203a2051")
CLIP = ("openai/clip-vit-base-patch32", "3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268")
FLORENCE_TASK = "<MORE_DETAILED_CAPTION>"
SHORTLIST = 5
MAX_CANDIDATES = 20


@dataclass(frozen=True)
class Scene:
    subject: str
    required: dict
    forbidden: tuple

    @classmethod
    def read(cls, row):
        subject, criteria, wrong = (row.get(key) for key in ("subject", "required_features", "forbidden"))
        if (not isinstance(subject, str) or not 5 <= len(subject) <= 250
                or not isinstance(criteria, dict) or not 1 <= len(criteria) <= 8
                or not isinstance(wrong, list) or not 1 <= len(wrong) <= 10):
            raise ValueError("invalid_visual_criteria")
        if any(not isinstance(group, list) or not 1 <= len(group) <= 12 for group in criteria.values()):
            raise ValueError("invalid_visual_alias_group")
        phrases = [*wrong, *(word for group in criteria.values() for word in group)]
        if any(not isinstance(phrase, str) or not phrase.strip() or len(phrase) > 90 for phrase in phrases):
            raise ValueError("invalid_visual_phrase")
        return cls(subject, criteria, tuple(wrong))


def mention(caption, phrase):
    words = re.findall(r"[^\W_]+", phrase.casefold())
    if not words:
        return False
    pattern = re.compile(r"\b" + r"[\s-]+".join(map(re.escape, words)) + r"\b")
    for match in pattern.finditer(caption.casefold()):
        prefix = caption[:match.start()].casefold()
        if not re.search(r"\b(?:no|not|without|rather than|нет|без|не)\s+(?:\w+\s+){0,3}$", prefix):
            return True
    return False


def verify_caption(scene, caption):
    contradictions = [phrase for phrase in scene.forbidden if mention(caption, phrase)]
    missing = [feature for feature, aliases in scene.required.items()
               if not any(mention(caption, phrase) for phrase in aliases)]
    verdict = "contradiction" if contradictions else "uncertain" if missing else "supported"
    return {"verdict": verdict, "missing": missing, "contradictions": contradictions, "caption": caption}


def visual_cache_capacity(channel, meminfo, cgroup_limit, cgroup_used):
    """Use two models only in an isolated channel lane with known RAM headroom."""
    if channel not in CHANNEL_KEYS:
        return 1
    try:
        available = int(re.search(r"^MemAvailable:\s+(\d+)\s+kB$", meminfo, re.M)[1]) * 1024
        if cgroup_limit.strip() != "max":
            available = min(available, int(cgroup_limit) - int(cgroup_used))
        # Conservative startup headroom for two CPU models, CLIP and article QA.
        return 2 if available >= 6 * 1024 ** 3 else 1
    except (ValueError, TypeError, IndexError, AttributeError):
        return 1


def cgroup_headroom(root, membership, meminfo):
    """Conservative available memory: apply every visible ancestor limit.

    Caller must verify a unified cgroup2 mount with filesystem root /.
    Unknown or unreadable layouts fail back to a one-model cache.
    """
    if not membership.startswith("0::/") or "\n" in membership:
        return None
    parts = membership[4:].split("/")
    if any(part in (".", "..") for part in parts):
        return None
    try:
        available = int(re.search(r"^MemAvailable:\s+(\d+)\s+kB$", meminfo, re.M)[1]) * 1024
        root = root.resolve()
        leaf = root.joinpath(*(part for part in parts if part)).resolve()
        if not leaf.is_relative_to(root):
            return None
        for group in (leaf, *leaf.parents):
            if not group.is_relative_to(root):
                break
            limit = (group / "memory.max").read_text().strip()
            used = int((group / "memory.current").read_text())
            if used < 0:
                return None
            if limit != "max":
                maximum = int(limit)
                if maximum <= 0:
                    return None
                available = min(available, maximum - used)
            if group == root:
                break
        return available
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        return None


def configured_visual_cache_capacity():
    if os.getenv("ZEN_CORE_CHANNEL") not in CHANNEL_KEYS:
        return 1
    try:
        # Only trust the unified cgroup root of the isolated runner. Unknown
        # layouts and non-Linux hosts retain the original one-model cache.
        membership = Path("/proc/self/cgroup").read_text().strip()
        root = Path("/sys/fs/cgroup")
        meminfo = Path("/proc/meminfo").read_text()
        if os.getenv("ZEN_CORE_PROFILE") == "true":
            # Never guess at a nested mount's invisible parent limits.
            mounts = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
            unified = any(len(row) > 8 and row[3] == "/" and row[4] == str(root)
                          and "-" in row and row[row.index("-") + 1] == "cgroup2"
                          for row in mounts)
            if not unified:
                return 1
            available = cgroup_headroom(root, membership, meminfo)
            return 2 if available is not None and available >= 6 * 1024 ** 3 else 1
        if membership != "0::/":
            return 1
        return visual_cache_capacity(os.getenv("ZEN_CORE_CHANNEL"), meminfo,
                                     (root / "memory.max").read_text(),
                                     (root / "memory.current").read_text())
    except OSError:
        return 1


@timed("pixel_model_load")
def _load_model(kind):
    try:
        from transformers import AutoProcessor, CLIPModel, Florence2ForConditionalGeneration, SiglipModel

        path, revision = {"clip": CLIP, "siglip": SIGLIP, "florence": FLORENCE}[kind]
        processor = AutoProcessor.from_pretrained(path, revision=revision, trust_remote_code=False,
                                                  use_fast=False)
        implementation = {"clip": CLIPModel, "siglip": SiglipModel,
                          "florence": Florence2ForConditionalGeneration}[kind]
        options = {"use_safetensors": True} if kind != "clip" else {}
        return processor, implementation.from_pretrained(path, revision=revision, **options).eval()
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        raise Blocked(f"{kind}_unavailable_{type(exc).__name__}") from exc


PIXEL_MODEL_LOCK = RLock()


@lru_cache(maxsize=1)
def _resident_models(channel, profile, pins):
    # Do not retain a separate cache for each old lane or model revision.
    return OrderedDict()


def load_model(kind):
    """Resolve the lane after import and shrink before loading under pressure."""
    with PIXEL_MODEL_LOCK:
        channel = os.getenv("ZEN_CORE_CHANNEL")
        profile = os.getenv("ZEN_CORE_PROFILE") == "true"
        models = _resident_models(channel, profile, (CLIP, SIGLIP, FLORENCE))
        capacity = 2 if channel in CHANNEL_KEYS and configured_visual_cache_capacity() == 2 else 1
        # A hit also rechecks current RAM. Evict *before* loading a third
        # model; an exception must never install a failed load or a fallback.
        hit = models.pop(kind, None)
        while len(models) >= capacity:
            models.popitem(last=False)
        models[kind] = hit if hit is not None else _load_model(kind)
        return models[kind]


def validate_visual_result(scores, embedding, count):
    """Only fresh model outputs: a finite score per prompt and a usable vector."""
    def valid(values):
        return (isinstance(values, list) and bool(values)
                and all(type(x) in (float, int) and math.isfinite(x) for x in values))

    try:
        if valid(scores) and len(scores) == count and valid(embedding) and any(embedding):
            return
    except OverflowError:
        pass
    # Invalid model output is not evidence that the image needs replacement.
    raise Blocked("visual_matcher_invalid_result")


@timed("pixel_compare")
def compare_pixels(kind, image, captions):
    import torch

    processor, model = load_model(kind)
    if kind == "clip":
        batch = processor(images=image, text=captions, padding=True, truncation=True,
                          max_length=77, return_tensors="pt")
    else:
        batch = processor(images=image, text=captions, padding="max_length", truncation=True,
                          max_length=64, return_tensors="pt")
    with torch.inference_mode():
        result = model(**batch)
        try:
            scores = result.logits_per_image[0]
            if kind == "clip":
                scores = scores / model.logit_scale.exp()
            scores = scores.tolist()
            embedding = torch.nn.functional.normalize(result.image_embeds[0], dim=0).tolist()
        except (ArithmeticError, AttributeError, IndexError, TypeError, ValueError):
            raise Blocked("visual_matcher_invalid_result") from None
        validate_visual_result(scores, embedding, len(captions))
        return ([float(value) for value in scores], embedding)


@timed("pixel_caption")
def describe_pixels(image):
    import torch

    processor, model = load_model("florence")
    inputs = processor(text=FLORENCE_TASK, images=image, return_tensors="pt")
    with measure("pixel_caption_inference"), torch.inference_mode():
        sequence = model.generate(**inputs, max_new_tokens=48, num_beams=1, do_sample=False)
    raw = processor.batch_decode(sequence, skip_special_tokens=False)[0]
    parsed = processor.post_process_generation(raw, task=FLORENCE_TASK,
                                               image_size=(image.width, image.height))
    caption = parsed.get(FLORENCE_TASK)
    if not isinstance(caption, str) or not caption.strip():
        raise Blocked("florence_caption_missing")
    return caption


def rank_key(scores):
    # SigLIP logits are model scores, never probabilities or certainty.
    scene, _, unrelated, *alternatives = scores
    return scene, scene - max([unrelated, *alternatives])


def baseline_order(rows):
    accepted = [row for row in rows if row["scores"][0] >= .19 and
                row["scores"][0] > row["scores"][2] + .015]
    return accepted


def shortlist(rows):
    usable = [row for row in rows if isinstance(row.get("scores"), (list, tuple))
              and len(row["scores"]) >= 3 and all(type(v) in (float, int) and math.isfinite(v)
                                                for v in row["scores"])]
    return sorted(usable, key=lambda row: rank_key(row["scores"]), reverse=True)[:SHORTLIST]


def verified_order(scene, rows, captions):
    judged = []
    for row in shortlist(rows):
        key = row["id"]
        judged.append({**row, "caption_check": verify_caption(scene, captions.get(key) or "")})
    accepted = [row for row in judged if row["caption_check"]["verdict"] == "supported"
                and rank_key(row["scores"])[1] > 0]
    return accepted, judged
