"""Versioned authoring contract for one missing cinema intro. No content generation here."""
from difflib import SequenceMatcher
import re
import unicodedata

from .editorial_length import active_policy
from .editorial_memory import json_bytes
from .editorial_no_repeat import normalize
from .editorial_plan_contract import has_request_marker
from .editorial_routerai import UnsafeToTest

KEY = "inputs/cinema-intro-only-contract.json"
V1 = json_bytes({"schema": "zen-core/cinema-intro-only-v1"})


def pinned(cp):
    if cp is None or active_policy() != "v3":
        return False
    saved = cp.read(KEY)
    if saved is not None:
        if saved != V1:
            raise UnsafeToTest("cinema_intro_contract_invalid")
        return True
    if cp.next_stage != "plan" or has_request_marker(cp):
        return False  # Never rewrite paid fingerprints or retrofit historical orders.
    cp.save(KEY, V1)
    return True


def prompt(body, title, facts, problem):
    rules = (
        'В исходном тексте шесть разделов, но нет вступления перед первым заголовком. '
        'Напиши только один новый короткий вводный абзац по предоставленным источникам, '
        'без новых непроверяемых фактов, спойлеров, прямых цитат, пересказа первого абзаца и повторов. '
        'Не возвращай статью, заголовок, список, patches или любые изменения разделов. '
        'Редакция вставит твой абзац перед текстом и сохранит исходные шесть разделов без изменений. '
        'Верни только JSON {"intro":"..."}: читательский текст 40–650 символов, без разметки и переносов. '
    )
    if problem:
        rules += ('Предыдущая попытка отклонена. ' +
                  {'invalid_intro': 'Нужен один абзац в единственном поле intro, без других полей и разметки. ',
                   'repeats_body': 'Она цитировала или повторяла абзац основного текста; напиши самостоятельный вводный абзац. ',
                   'structural_qa': 'После вставки не прошла проверка текста; сократи вступление и исключи повторы и рабочие метки. '}[problem])
    return f"{rules}\nТема: {title}\n{facts}\nНеизменяемый основной текст:\n{body}"


def candidate(body, article, reply, parse):
    """Return a prefixed original, or a controlled model-error code. All QA still follows."""
    try:
        row = parse(reply, duplicate_blocker="editorial_patch_ambiguous")
    except UnsafeToTest:
        return None, "invalid_intro"  # ambiguity is CoreBlocked and must propagate
    line = row.get("intro")
    if (set(row) != {"intro"} or not isinstance(line, str) or line != line.strip() or not 40 <= len(line) <= 650
            or len(line.splitlines()) != 1 or any(unicodedata.category(c).startswith("C") for c in line)
            or re.search(r'[*_#<>\[\]{}`]|(?:https?://|www\.)', line, re.I)):
        return None, "invalid_intro"
    words = normalize(line).split()
    if not words:
        return None, "invalid_intro"
    for row in article["sections"]:
        for paragraph in row["paragraphs"]:
            other = normalize(paragraph).split()
            match = SequenceMatcher(None, words, other, autojunk=False)
            longest = match.find_longest_match().size
            if (other and (longest == len(words) or (longest == len(other) and len(other) >= 8)
                           or match.ratio() >= .80 or longest >= 15)):
                return None, "repeats_body"
    return line + "\n\n" + body, None
