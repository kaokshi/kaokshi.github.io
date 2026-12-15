"""Offline Legends storyboard rehearsal. No storage, model, billing or delivery.

Layer this on top of the normal shot and pixel gates, not instead of them.
Observations come from the reviewer, not from matching words in the prompt.
A suggested correction never authorizes a call or changes an accepted asset.
"""
from dataclasses import asdict, dataclass
import json
import re

from .editorial_memory import digest, json_bytes
from .editorial_no_repeat import normalize
from .editorial_routerai import UnsafeToTest
from .editorial_routerai_two_articles import (LEGENDS_SHOT_RULE, field, illustration_prompt,
                                              image_decision_response, plan_images, visual_passes)
from .editorial_zen_core import CoreBlocked


PLAN_RULE = LEGENDS_SHOT_RULE + (
    'Верни также cast: {"actor_id":{"appearance":"неизменный вид и масштаб","anchor":"цитата"}}. '
    'Для каждого кадра добавь refs (идентификаторы видимых героев и предметов из cast), '
    'action (дословно из абзаца, кто что делает), view (композиция), avoid (что нельзя показывать). '
    'Все цитаты кадра бери из одного его абзаца, для обложки из вступления. '
    'Различай эпизоды действием, а не крупностью плана; меняй композицию соседних кадров. '
    'Не выдумывай детали ради разнообразия. Сохраняй приметы героев и конструкцию предметов.'
)


@dataclass(frozen=True)
class Shot:
    slot: int
    paragraph: str
    prompt: str
    action: str
    anchors: tuple
    checks: tuple  # ordered triples: issue code, observation to make, expected presence


def _require(ok, reason="legends_storyboard_invalid"):
    if not ok:
        raise UnsafeToTest(reason)


def storyboard(article, answer):
    """Prepare seven fresh, quote-bound briefs; do not migrate any existing plan."""
    _require(type(article) is dict and type(answer) is dict)
    intro, sections = article.get("intro"), article.get("sections")
    _require(type(sections) is list and len(sections) == 6 and all(type(s) is dict for s in sections))
    paragraphs = [intro, *(s.get("paragraphs") for s in sections)]
    _require(all(type(g) is list and g and all(_evidence(p) for p in g) for g in paragraphs))
    style, scenes = plan_images(answer, sections, legends_requirements_intro=" ".join(intro),
                                legends_review_version=2)
    cast = answer.get("cast")
    _require(type(cast) is dict and 1 <= len(cast) <= 16)
    identities, quotes = {}, {}
    for key, item in cast.items():
        _require(isinstance(key, str) and re.fullmatch("[a-z][a-z0-9_-]{0,31}", key)
                 and type(item) is dict and set(item) == {"appearance", "anchor"})
        quote = field(item, "anchor", 350)
        _require(len(quote) >= 8 and any(quote in p for group in paragraphs for p in group))
        identities[key] = field(item, "appearance", 180)
        quotes[key] = quote
    shots, seen, last_view = [], set(), None
    for slot, (source, scene) in enumerate(zip(answer["images"], scenes)):
        refs, avoid = source.get("refs"), source.get("avoid")
        _require(type(refs) is list and 1 <= len(refs) <= 4
                 and all(type(k) is str and k in identities for k in refs) and len(set(refs)) == len(refs)
                 and type(avoid) is list and 1 <= len(avoid) <= 3
                 and all(type(x) is str and 4 <= len(x.strip()) <= 150 for x in avoid))
        anchor = field(source, "anchor", 350)
        features = scene["must_show"]
        candidates = [p for p in paragraphs[slot] if anchor in p and all(r["anchor"] in p for r in features)]
        _require(len(candidates) == 1, "legends_storyboard_paragraph")
        action, view = field(source, "action", 180), field(source, "view", 120)
        signature = normalize(action)
        _require(len(action) >= 8 and action in candidates[0], "legends_storyboard_action_outside_paragraph")
        _require(signature and normalize(view))
        _require(signature not in seen, "legends_storyboard_repeated_action")
        _require(normalize(view) != last_view, "legends_storyboard_repeated_composition")
        seen.add(signature)
        last_view = normalize(view)
        checks = [(f"feature:{i}", f["feature"], True) for i, f in enumerate(features)]
        checks += [("composition", view, True)]
        checks += [("continuity:" + key, identities[key], True) for key in refs]
        checks += [(f"excluded:{i}", x.strip(), False) for i, x in enumerate(avoid)]
        checks.append(("artifact", "Distorted anatomy, broken geometry or physically impossible contact", False))
        locked = "\n".join(("Show: " if expected else "Exclude: ") + text for _, text, expected in checks[len(features):])
        prompt = illustration_prompt(scene["brief"], style, features) + "\nAction: " + action + "\n" + locked
        anchors = (anchor, *(f["anchor"] for f in features), *(quotes[k] for k in refs))
        shots.append(Shot(slot, candidates[0], prompt, action, anchors, tuple(checks)))
    return tuple(shots)


def review_prompt(shots, slot):
    """One frame per inspection. Compare observed action IDs, not repeated actor labels."""
    shot = shots[slot]
    return ("Судя по пикселям, какой именно эпизод изображён? Назови номер действия с нуля, "
            "-1 если ни одно не подходит, null если не различить. Кадрирование не создаёт нового действия. "
            "Тот же персонаж или предмет при другом действии — не повтор. "
            "Не выдавай текст задания за наблюдение. Для каждого признака отметь именно присутствие, "
            "включая дефекты. Не уверен: visible=null. "
            'Верни JSON {"passed":true,"issues":[],"evidence":"какое действие видно и где",'
            '"moment":0,"observations":[{"index":0,"visible":true,"evidence":"основание"}]}. '
            f"Абзац: {shot.paragraph}\nЗадание: {shot.prompt}\nДействия: " +
            json.dumps([s.action for s in shots], ensure_ascii=False) + "\nПризнаки: " +
            json.dumps([text for _, text, _ in shot.checks], ensure_ascii=False))


def review_key(shots, image, slot):
    """The host binds the exact frame, plan and question. No model-generated hashes."""
    _require(len(shots) == 7 and type(slot) is int and 0 <= slot < 7 and type(image) is bytes and image)
    return digest(json_bytes({"schema": "legends/storyboard-v1", "shot": asdict(shots[slot]),
                              "question": review_prompt(shots, slot), "image": digest(image)}))


def _evidence(value):
    return isinstance(value, str) and bool(value.strip())


def _issues(shot, raw, image):
    _require(type(raw) is str)
    verdict = image_decision_response(raw)
    try:
        # Match the gallery check's finite-JSON rule, including extra fields.
        # An unreadable verdict is a hold, never an observed defect to repair.
        json.dumps(verdict, allow_nan=False)
    except (ValueError, RecursionError):
        raise CoreBlocked("image_decision_ambiguous") from None
    rows, moment = verdict.get("observations"), verdict.get("moment")
    _require(type(rows) is list and len(rows) == len(shot.checks)
             and all(type(r) is dict and type(r.get("index")) is int and type(r.get("visible")) is bool
                     and _evidence(r.get("evidence")) for r in rows)
             and {r["index"] for r in rows} == set(range(len(shot.checks)))
             and type(moment) is int and -1 <= moment < 7
             and type(verdict.get("passed")) is bool and _evidence(verdict.get("evidence"))
             and type(verdict.get("issues")) is list and all(_evidence(i) for i in verdict["issues"]))
    observed = {r["index"]: r["visible"] for r in rows}
    problems = [kind for idx, (kind, _, expected) in enumerate(shot.checks) if observed[idx] != expected]
    if moment != shot.slot:
        problems.append("action")
    if not problems and not visual_passes(verdict, [], has_pixels=bool(image)):
        problems.append("review_rejected")
    return problems, moment


def inspect(shots, images, reports):
    """Zero-based defects and holds. This is in addition to the normal pixel gates."""
    _require(len(shots) == len(images) == len(reports) == 7)
    defects, holds, observed = {}, [], {}
    for i, (shot, report) in enumerate(zip(shots, reports)):
        _require(shot.slot == i)
        try:
            _require(type(report) is dict and report.get("key") == review_key(shots, images[i], i))
            reasons, observed[i] = _issues(shot, report.get("response"), images[i])
        except (CoreBlocked, UnsafeToTest):
            holds.append(i)
            continue
        if reasons:
            defects[i] = reasons
    for i, moment in observed.items():
        if moment != i and observed.get(moment) == moment:
            defects[i].append(f"same_moment:{moment}")
    return defects, tuple(holds)


def repair_brief(shots, images, reports, slot):
    """Propose only a rejected slot; never accept free-form fixes from a review."""
    defects, _ = inspect(shots, images, reports)
    _require(type(slot) is int and slot in defects, "legends_slot_not_rejected")
    shot = shots[slot]
    reasons = defects[slot]
    changes = [("Show" if expected else "Exclude") + ": " + text
               for kind, text, expected in shot.checks if kind in reasons]
    if "action" in reasons:
        changes.append("Show this exact action, not the same moment reframed: " + shot.action)
    _require(changes, "legends_no_specific_repair")
    return shot.prompt + "\nCorrect this frame only:\n" + "\n".join(changes)
