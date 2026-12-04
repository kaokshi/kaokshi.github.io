"""Narrow normalization of standalone editorial picture instructions."""
import json
import re

from .editorial_memory import digest, json_bytes
from .editorial_zen_core import CoreBlocked

RECOVERY_ARTICLE = "agent:b74de379-5366-4cee-bec4-e1de0edaf291/legends/1"
RECOVERY_REASON = "edited_text_structural_check_failed"
RECOVERY_BLOB = "a099a04c5af4fe06518979d7330c25d5e5dd63e0"
CONTRACT = "inputs/illustration-marker-cleanup.json"
CONTRACT_DATA = json_bytes({"schema": "zen-core/illustration-marker-cleanup-v1"})
MARKER = re.compile(r"^[ \t]*\[(?:Изображение|Иллюстрация|Image|Illustration):[ \t]*[^\[\]\r\n]{1,1000}\][ \t]*$", re.I)


def clean_markers(raw):
    """Remove only complete, explicit one-line picture directives, not prose."""
    lines = raw.splitlines(keepends=True)
    kept = [line for line in lines if not MARKER.fullmatch(line.rstrip("\r\n"))]
    return "".join(kept), len(lines) - len(kept)


def pin_contract(checkpoints, policy):
    if checkpoints is None or policy != "v3":
        return False
    saved = checkpoints.read(CONTRACT)
    if saved is not None:
        if saved != CONTRACT_DATA:
            raise CoreBlocked("marker_cleanup_contract_invalid")
        return True
    # Never alter prompts or output normalization of already paid legacy work.
    if any(checkpoints.read(f"requests/{stage}{suffix}") is not None
           for stage in ("plan", "draft", "edit", "editorial_and_image_plan")
           for suffix in (".json", ".generation.json", ".claudy-before.json")):
        return False
    checkpoints.save(CONTRACT, CONTRACT_DATA)
    return True


def recovery_text(raw):
    from .editorial_zen_cloud import blob_sha

    if blob_sha(raw.encode("utf-8")) != RECOVERY_BLOB:
        raise CoreBlocked("marker_cleanup_source_changed")
    cleaned, count = clean_markers(raw)
    if count != 7:
        raise CoreBlocked("marker_cleanup_source_changed")
    return cleaned


def release_recovery(store, core, article):
    """Exact owner-approved recovery: validate saved text and settled calls,
    then release only the blocked edit. Never mark it passed or issue a call."""
    from .editorial_routerai_two_articles import check_text
    from .editorial_length import length_policy

    if article != RECOVERY_ARTICLE:
        raise CoreBlocked("marker_cleanup_scope_invalid")
    plan, stage = core.article_work(article)
    states = core.check_stage(article, "edit")
    state = json.loads(states.get("edit", "{}"))
    if (stage != "edit" or plan.get("lengthPolicy") != "v3"
            or plan.get("mode") != "autonomous"
            or state.get("status") != "blocked" or state.get("reason") != RECOVERY_REASON):
        raise CoreBlocked("marker_cleanup_state_changed")
    rows = core.db.execute("SELECT id,stage,actual FROM spend WHERE article=?", (article,)).fetchall()
    expected = {article + "/" + step for step in
                ("plan", "plan-length-retry", "draft", "edit", "edit-correction-2",
                 "edit-correction-3", "edit-correction-4", "edit-correction-5")}
    if ({row[0] for row in rows} != expected
            or any(row[1] not in ("plan", "draft", "edit") or row[2] is None for row in rows)
            or core.db.execute("SELECT 1 FROM prose WHERE article=?", (article,)).fetchone()
            or core.db.execute("SELECT 1 FROM images WHERE article=?", (article,)).fetchone()):
        raise CoreBlocked("marker_cleanup_paid_scope_changed")
    prefix = "articles/" + digest(article) + "/"
    raw, sha = store.read(prefix + "legends/deepseek-edited.md")
    history, _ = store.read(prefix + "inputs/history.json")
    if raw is None or sha != RECOVERY_BLOB or history is None:
        raise CoreBlocked("marker_cleanup_source_changed")
    cleaned = recovery_text(raw.decode("utf-8"))
    prior = json.loads(history)
    with length_policy("v3"):
        parsed, checks = check_text(cleaned, "legends",
                                    [(name, set(terms)) for name, terms in prior["prose"]],
                                    final=True, strict=True, reader_headings=True)
    if checks["issues"] or len(parsed["sections"]) != 6:
        raise CoreBlocked("marker_cleanup_structural_check_failed")
    return core.clear_blocked_stage(article, "edit", RECOVERY_REASON)
