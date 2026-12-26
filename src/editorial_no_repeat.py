#!/usr/bin/env python3
"""Fail-closed duplicate-topic guard for all three Zen channels.

Compares exact/near titles and known editorial topic anchors from the approved
ten-article packet and the existing cinema corpus. No model or paid API needed.
This checks TOPIC duplication, not plagiarism or semantic similarity of full prose.
"""
from difflib import SequenceMatcher
import re
import unicodedata

STOP={"почему","который","которая","которые","когда","после","перед","через",
      "история","которого","которую","только","самый","самая","ночью","ночной",
      "фильм","фильма","обзор","пересказ","сюжет","загадка","год","года","как",
      "что","это","для","или","над","под","из","без","его","она","где",
      "кто","котором","году","полный","спойлерами","со","почему","когда"}


def normalize(value):
    return " ".join(re.findall(r"[a-zа-я0-9]+",
           unicodedata.normalize("NFKC",str(value)).lower().replace("ё","е")))


def cinema_search_key(value):
    """Match original film titles in discovery, not in frozen evidence replay."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    # Combining vowel signs are part of the name (कला is not कली). Python's
    # \w drops these marks even after NFKC, making different films look alike.
    key = []
    for char in text:
        in_word = bool(key) and key[-1] != " "
        if char.isalnum() or (in_word and unicodedata.category(char).startswith("M")):
            key.append(char)
        elif in_word:
            key.append(" ")
    return "".join(key).rstrip()


def words(value):
    return {w for w in normalize(value).split() if len(w)>=4 and w not in STOP}


# Explicit high-confidence work/topic anchors; covers paraphrases that a simple
# title equality or stem overlap does not catch. Genre scoping avoids unrelated uses.
CATALOG={
    "legends":(
      ("проходн", "журнал"),
      ("последн", "электричк"),
      ("лифт", "звонк"),
      ("окно", "чердак"),
      ("двор", "фотограф"),
      ("аптек", "рек"),
      ("ключ", "кинотеатр"),
      ("девочк", "мост"),
      ("телефон", "будк"),
      ("зеркал", "переход"),
      ("ступеньк", "ноч"),
      ("автобус", "последн"),
      ("фотограф", "завтра"),
    ),
    "science":(
      ("красн", "спрайт"),
      ("свет", "мор"),  # require bioluminescence to avoid any ocean topic
      ("тихоходк",),
      ("темн", "матери"),
      ("полярн", "сияни"),
      ("бриникл",),
      ("ледян", "пальц", "мор"),
      ("камн", "пустын"),
      ("камн", "долин", "смерт"),
      ("син", "плам", "иджен"),
      ("кровав", "водопад"),
      ("ледник", "тейлор", "красн"),
      ("пульсар",),
      ("космическ", "сигнал", "интервал"),
      ("ледян", "волос"),
      ("озер", "невидим", "облак"),
      ("озер", "ньос"),
      ("облак", "свет", "потемн"),
    ),
    "cinema":(
      ("шоу", "труман"),
      ("прибытие",),
      ("интерстеллар",),
      ("остров", "проклят"),
      ("начало",),
      ("паразит",),
      ("престиж",),
      ("день", "сурк"),
      ("одержимост",),
      ("отель", "будапешт"),
    ),
}


def _catalog_match(channel, topic):
    terms=normalize(topic).split()
    for anchor in CATALOG.get(channel,()):
        if anchor==("свет","мор"):
            # The covered article is about the sea that glows. The subject is
            # named either by the glow ("свет", "светится") or by its cause
            # ("биолюминесценция"), together with the sea. A generic sea topic
            # is a different subject and must stay allowed.
            sea=any(t.startswith("мор") for t in terms)
            glow=any(t.startswith("свет") for t in terms)
            cause="биолюминесцен" in normalize(topic)
            if sea and (glow or cause):
                return True
            continue
        if all(any(t.startswith(prefix) for t in terms) for prefix in anchor):
            return True
    return False


def _title_terms(key):
    # The historic tokenizer retains words of >= 4 Latin/Cyrillic characters.
    # A shorter token in another script can still carry the whole title.
    return {word for word in key.split() if word not in STOP
            and (len(word) >= 4 or re.search(r"[^a-zа-я0-9]", word))}


# Match the specific published device, not all elevator or floor stories.
# Historical titles can use an adjective or a relative clause for the floor.
_LIFT_WORD = re.compile(r"\bлифт(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b")
_ABSENT_FLOOR = re.compile(
    r"\b(?:несуществующ(?:ий|его|ему|им|ем) этаж(?:а|у|ом|е)?"
    r"|этаж(?:а|у|ом|е)? которого (?:нет|не существует))\b"
)


def _missing_floor_lift(key):
    return bool(_LIFT_WORD.search(key) and _ABSENT_FLOOR.search(key))


def topic_duplicate_reason(channel, topic, prior_titles=(), *, original_titles=False):
    """Use full film titles only for orders which pinned the new comparison."""
    original_titles = original_titles and channel == "cinema"
    key_for = cinema_search_key if original_titles else normalize
    key=key_for(topic)
    if not key:
        return "topic_empty"
    if _catalog_match(channel,topic):
        return "previously_covered_subject"
    proposed=_title_terms(key) if original_titles else words(topic)
    # Both titles must identify the same device, in this channel only.
    absent_floor_lift = channel == "legends" and _missing_floor_lift(key)
    for old in prior_titles:
        old_key=key_for(old)
        if not old_key:
            continue
        if key==old_key:
            return "exact_previous_title"
        if absent_floor_lift and _missing_floor_lift(old_key):
            return "near_previous_topic"
        if min(len(key),len(old_key))>=16 and SequenceMatcher(None,key,old_key).ratio()>=0.82:
            return "near_previous_title"
        known=_title_terms(old_key) if original_titles else words(old)
        if len(proposed)>=2 and len(known)>=2:
            # Reordered titles can acquire a short subtitle without changing the subject.
            if (min(len(proposed), len(known)) >= 4 and (proposed <= known or known <= proposed)
                    and abs(len(proposed) - len(known)) <= 2):
                return "near_previous_topic"
            union=len(proposed|known)
            if union and len(proposed&known)/union>=0.67:
                return "near_previous_topic"
    return None
