"""Local durable ZEN CORE contract. No model transport or release side effects."""
import argparse
from collections import defaultdict
import hashlib
from datetime import datetime, date, timezone, timedelta
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

try:
    from .editorial_length import CURRENT_POLICY, POLICIES
    from .editorial_no_repeat import topic_duplicate_reason
    from .editorial_channels import CHANNEL_KEYS
    from .editorial_image_provenance import metadata_sha256
except ImportError:  # imported flat from src/
    from editorial_length import CURRENT_POLICY, POLICIES
    from editorial_no_repeat import topic_duplicate_reason
    from editorial_channels import CHANNEL_KEYS
    from editorial_image_provenance import metadata_sha256

CONFIG = Path(__file__).resolve().parents[1] / "config/zen_core.json"
STAGES = ("plan", "draft", "edit", "visual_plan", "images", "qa", "package")

CHANNELS = set(CHANNEL_KEYS)
# One order holds up to three articles per registered channel.
MAX_ARTICLES_PER_ORDER = 3 * len(CHANNELS)
# Owner-confirmed scoped pilot ceiling, 2026-12-02; live owner settings may be lower.
SCOPED_PILOT_MAIN_CEILING = Decimal("500")
RESERVE_REASONS = {"images": {"missing_image", "image_correction", "required_check"},
                   "edit": {"required_correction"}, "visual_plan": {"required_check", "required_correction"},
                   "qa": {"required_check"}, "package": {"finish_started_article"}}
SEEDREAM_EDITOR_PLAN = "legends-seedream-editor-plan"
SEEDREAM_EDITOR_ROUND = "seedream-editor-recovery"
# Owner approved one fresh generation for each of these missing scenes after archival QA.
SEEDREAM_EDITOR_SLOTS = {
    "agent:733d32d2-8818-4686-bf8c-69ff8e62172d/legends/1": frozenset({0, 1, 5}),
    "agent:733d32d2-8818-4686-bf8c-69ff8e62172d/legends/2": frozenset(range(7)),
}


class CoreBlocked(ValueError):
    pass


MODEL_ROLES = ("plan", "draft", "edit", "visual_plan", "images")
REASONING_LEVELS = ("off", "low", "medium", "high")


PROVIDERS = ("routerai", "claudy")


def _check_spend_article(request_id, article):
    """Executor IDs encode job/channel/ordinal/step. Keep historical opaque keys unchanged."""
    parts = request_id.split("/", 3)
    if len(parts) == 4 and (not parts[3] or "/".join(parts[:3]) != article):
        raise CoreBlocked("ledger_operation_mismatch")


def _validate_title_record(article, channel, title):
    parts = article.split("/") if isinstance(article, str) else []
    if (len(parts) != 3 or parts[1] != channel
            or not re.fullmatch(r"[a-zA-Z0-9:_-]{1,120}", parts[0])
            or not re.fullmatch(r"[1-9][0-9]*", parts[2])
            or not isinstance(title, str) or not 4 <= len(title) <= 240):
        raise CoreBlocked("cloud_title_checkpoint_invalid")


def _validate_image_evidence(row):
    # The producer stores str(imagehash.phash(image)): 64 bits, including
    # leading zeros. Bare int(..., 16) also accepts signs and truncated hashes.
    value = row.get("perceptual_hash") if isinstance(row, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{16}", value):
        raise ValueError("image_perceptual_hash_invalid")
    for field in ("sha256", "original_sha256"):
        if not isinstance(row.get(field), str) or not re.fullmatch(r"[a-fA-F0-9]{64}", row[field]):
            raise ValueError("image_hash_invalid")
    model = row.get("match_model")
    if not isinstance(model, str) or not model or model != model.strip():
        raise ValueError("image_match_model_invalid")
    # Empty lists are the historical pHash-only format. Other falsey values
    # are not an empty vector and must not silently disable comparison.
    vector = row.get("image_embedding")
    try:
        valid = isinstance(vector, list) and all(
            type(x) in (int, float) and math.isfinite(x) for x in vector)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("image_embedding_invalid")


IMAGE_FIELDS = frozenset(("sha256", "original_sha256", "perceptual_hash", "match_model", "image_embedding"))
IMAGE_REGISTRATION = "zen-core/image-registration-v2"


def image_evidence(row, *, legacy=False):
    """Bind all accepted file metadata for new registrations, not just the pixels."""
    _validate_image_evidence(row)
    record = {key: row[key] for key in IMAGE_FIELDS}
    if not legacy and "file" in row:
        record.update(schema=IMAGE_REGISTRATION, manifest_sha256=metadata_sha256(row))
    return json.dumps(record, sort_keys=True)


def image_registration(raw):
    from .editorial_plan_contract import checkpoint_record

    saved = checkpoint_record(raw, "image_evidence_invalid")
    _validate_image_evidence(saved)
    if set(saved) != IMAGE_FIELDS:
        if (set(saved) != IMAGE_FIELDS | {"schema", "manifest_sha256"}
                or saved.get("schema") != IMAGE_REGISTRATION
                or not isinstance(saved.get("manifest_sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", saved["manifest_sha256"])):
            raise ValueError("image_evidence_invalid")
    return saved


def validate_providers(providers, models):
    """Optional per-role provider map. Present only when at least one role uses Claudy,
    so every settings envelope without it keeps its original hash and meaning."""
    from .editorial_claudy import RATES
    if (not isinstance(providers, dict) or set(providers) != set(MODEL_ROLES)
            or any(providers[r] not in PROVIDERS for r in MODEL_ROLES)
            or "claudy" not in providers.values() or providers["images"] != "routerai"
            or any(providers[r] == "claudy" and models[r] not in RATES for r in MODEL_ROLES)):
        raise CoreBlocked("invalid_editorial_settings")
    return dict(providers)


def settings_canonical(models, reasoning, providers=None):
    """Hash input shared with telegram-control/model-settings.mjs (policyHash)."""
    rows = [[r, models[r], reasoning[r]] + ([providers[r]] if providers else []) for r in MODEL_ROLES]
    return json.dumps(rows, separators=(",", ":"), ensure_ascii=False)


def validate_editorial_settings(settings):
    if not isinstance(settings, dict) or set(settings) not in ({"models", "reasoning"},
                                                                {"models", "reasoning", "providers"}):
        raise CoreBlocked("invalid_editorial_settings")
    spec = settings["models"]
    if not isinstance(spec, dict) or set(spec) != {"revision", "hash", "value"}:
        raise CoreBlocked("invalid_editorial_settings")
    revision, sha, models = spec["revision"], spec["hash"], spec["value"]
    reasoning = settings["reasoning"]
    if (type(revision) is not int or not 0 <= revision <= 2**53-1
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
            or not isinstance(models, dict) or set(models) != set(MODEL_ROLES)
            or any(not isinstance(v, str) or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,180}", v) for v in models.values())
            or models["draft"] == models["edit"]
            or not isinstance(reasoning, dict) or set(reasoning) != set(MODEL_ROLES)
            or any(level not in REASONING_LEVELS for level in reasoning.values())
            or reasoning["images"] != "off"):
        raise CoreBlocked("invalid_editorial_settings")
    providers = validate_providers(settings["providers"], models) if "providers" in settings else None
    if hashlib.sha256(settings_canonical(models, reasoning, providers).encode()).hexdigest() != sha:
        raise CoreBlocked("editorial_settings_hash_mismatch")
    checked = {"models": {"revision": revision, "hash": sha, "value": dict(models)},
               "reasoning": dict(reasoning)}
    if providers is not None:
        checked["providers"] = providers
    return checked


def amount(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise CoreBlocked("invalid_rub_amount") from None
    if not number.is_finite() or number < 0:
        raise CoreBlocked("invalid_rub_amount")
    return number


def validate_plan(plan, release_at, enabled_channels=CHANNELS):
    """Accept the existing ZEN CORE intent fields without enabling its scheduler."""
    try:
        rows = plan["items"]
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError
        channels = [row["channel"] for row in rows]
        counts = [row["count"] for row in rows]
        day = plan["day"]
        instructions = plan["instructions"]
        if day is not None and date.fromisoformat(day).isoformat() != day:
            raise ValueError
        if release_at is not None:
            instant = datetime.fromisoformat(release_at)
            if instant.utcoffset() is None:
                raise ValueError
        if (not rows or len(set(channels)) != len(rows) or set(channels) - enabled_channels
                or any(type(count) is not int or count < 1 for count in counts)
                or sum(counts) > MAX_ARTICLES_PER_ORDER
                or not isinstance(instructions, str) or len(instructions) > 1000):
            raise ValueError
    except (TypeError, ValueError, KeyError, AttributeError):
        raise CoreBlocked("invalid_core_intent") from None
    return {"items": [{"channel": channel, "count": count} for channel, count in zip(channels, counts)],
            "day": day, "instructions": instructions, "releaseAt": release_at}


class Core:
    def __init__(self, database, *, clock=None, checkpoint=None):
        self.db = sqlite3.connect(database, timeout=10)
        self.db.row_factory = sqlite3.Row
        if checkpoint is not None:
            self.db.deserialize(checkpoint)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.policy = json.loads(CONFIG.read_text())
        if self.policy.get("private_executor_available") is True and os.getenv("ZEN_CORE_PRODUCTION_ENABLED") == "true":
            self.policy["execution_enabled"] = True
        configured_channels = self.policy.get("production_channels", sorted(CHANNELS))
        if not isinstance(configured_channels, list) or any(not isinstance(c, str) or c not in CHANNELS for c in configured_channels):
            raise CoreBlocked("invalid_production_channels")
        self.channels = set(configured_channels)
        self.main = amount(self.policy["main_daily_rub"])
        self.reserve = amount(self.policy["reserve_daily_rub"])
        self.rolling_cap = amount(self.policy.get("rolling_30_day_cap_rub", "9000"))
        owner = os.getenv("ZEN_CORE_OWNER_MAIN_DAILY_RUB")
        if owner is not None:
            # Owner daily budget from ZEN CONTROL (owner decision 2026-11-29); 30 days cap at 30x.
            # The reserve and every settlement check stay unchanged.
            main = amount(owner)
            if not Decimal(1) <= main <= Decimal(10000):
                raise CoreBlocked("invalid_owner_budget")
            self.main, self.rolling_cap = main, main * 30
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, intent TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS job_modes (job TEXT PRIMARY KEY, mode TEXT NOT NULL, revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS stage_intents (id TEXT PRIMARY KEY, job TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS recovery_attempts (article TEXT NOT NULL, stage TEXT NOT NULL, count INTEGER NOT NULL, last_at INTEGER NOT NULL, PRIMARY KEY(article,stage));
            CREATE TABLE IF NOT EXISTS stages (
                article TEXT NOT NULL, stage TEXT NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(article, stage));
            CREATE TABLE IF NOT EXISTS approvals (article TEXT, stage TEXT, PRIMARY KEY(article, stage));
            CREATE TABLE IF NOT EXISTS titles (article TEXT PRIMARY KEY, channel TEXT, title TEXT);
            CREATE TABLE IF NOT EXISTS prose (article TEXT PRIMARY KEY, sha TEXT, terms TEXT);
            CREATE TABLE IF NOT EXISTS images (article TEXT, slot INTEGER, evidence TEXT,
                                               PRIMARY KEY(article, slot));
            CREATE TABLE IF NOT EXISTS reconciliations (request TEXT PRIMARY KEY, evidence_sha TEXT);
            CREATE TABLE IF NOT EXISTS bounded_uncertain_charges (
                request TEXT PRIMARY KEY, evidence_sha TEXT NOT NULL, maximum TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS spend (
                id TEXT PRIMARY KEY, day TEXT NOT NULL, article TEXT NOT NULL,
                stage TEXT NOT NULL, reason TEXT NOT NULL, slot INTEGER,
                main TEXT NOT NULL, reserve TEXT NOT NULL, actual TEXT);
        """)

    def day(self):
        return self.clock().astimezone(ZoneInfo(self.policy["timezone"])).date().isoformat()

    def submit(self, job):
        if not isinstance(job, dict):
            raise CoreBlocked("invalid_core_intent")
        job_id = job.get("id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[a-zA-Z0-9:_-]{1,120}", job_id):
            raise CoreBlocked("invalid_job_id")
        intent = validate_plan(job.get("plan"), job.get("releaseAt"), self.channels)
        mode = job.get("mode", "manual")
        if mode not in ("manual", "semi_autonomous", "autonomous"):
            raise CoreBlocked("invalid_execution_mode")
        if mode != "manual":
            intent["mode"] = mode
        if "editorialSettings" in job:
            intent["editorialSettings"] = validate_editorial_settings(job["editorialSettings"])
        legacy = json.dumps(intent, sort_keys=True, ensure_ascii=False)
        # New orders pin the current length policy. A redelivered order that was
        # stored before policies existed keeps its original (v1) intent unchanged.
        encoded = json.dumps({**intent, "lengthPolicy": CURRENT_POLICY}, sort_keys=True, ensure_ascii=False)
        with self.db:
            row = self.db.execute("SELECT intent FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                self.db.execute("INSERT INTO jobs VALUES (?, ?)", (job_id, encoded))
            elif row[0] != legacy:
                pinned = json.loads(row[0])
                if pinned.pop("lengthPolicy", None) not in POLICIES or pinned != intent:
                    raise CoreBlocked("job_id_conflict")
        return job_id

    def mode_state(self, job_id, plan):
        row = self.db.execute("SELECT mode,revision FROM job_modes WHERE job=?", (job_id,)).fetchone()
        mode, revision = (row["mode"], row["revision"]) if row else (plan.get("mode", "manual"), 0)
        # Only a missing transition has revision zero. Unknown modes must not
        # fall through the manual/semi-autonomous checks as autonomous.
        if mode not in ("manual", "semi_autonomous", "autonomous"):
            raise CoreBlocked("invalid_execution_mode")
        if row and (type(revision) is not int or not 0 < revision <= 2**53-1):
            raise CoreBlocked("invalid_mode_transition")
        return mode, revision

    def apply_mode(self, job_id, mode, revision):
        if mode not in ("manual", "semi_autonomous", "autonomous") or type(revision) is not int or not 0 < revision <= 2**53-1:
            raise CoreBlocked("invalid_mode_transition")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            job = self.db.execute("SELECT intent FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                raise CoreBlocked("unknown_job")
            plan = json.loads(job[0])
            previous, current = self.mode_state(job_id, plan)
            if revision < current or revision == current and mode != previous:
                raise CoreBlocked("stale_mode_transition")
            if revision == current:
                return
            self.db.execute("INSERT OR REPLACE INTO job_modes VALUES (?,?,?)", (job_id, mode, revision))
            # Reconfirm future human boundaries after a mode change; completed stages remain immutable.
            for article in self.articles(job_id, plan):
                self.db.execute("DELETE FROM approvals WHERE article=? AND stage NOT IN (SELECT stage FROM stages WHERE article=? AND json_extract(result,'$.status')='passed')", (article, article))

    @staticmethod
    def articles(job_id, plan):
        return [f"{job_id}/{row['channel']}/{index}"
                for row in plan["items"] for index in range(1, row["count"] + 1)]

    def article_work(self, article):
        if not isinstance(article, str) or "/" not in article:
            raise CoreBlocked("unknown_article_or_stage")
        job_id = article.split("/", 1)[0]
        job = self.db.execute("SELECT intent FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise CoreBlocked("unknown_article_or_stage")
        plan = json.loads(job[0])
        if article not in self.articles(job_id, plan):
            raise CoreBlocked("unknown_article_or_stage")
        if plan["day"] and plan["day"] > self.day():
            # Scheduler-created orders are arriving from an authenticated alarm.
            # Permit just the configured maximum preparation window across midnight.
            release = datetime.fromisoformat(plan["releaseAt"]) if plan["releaseAt"] else None
            if (not job_id.startswith("scheduled:") or not release
                    or release.astimezone(ZoneInfo(self.policy["timezone"])).date().isoformat() != plan["day"]
                    or not timedelta(0) < release - self.clock() <= timedelta(hours=24)):
                raise CoreBlocked("scheduled_job_not_due")
        rows = dict(self.db.execute("SELECT stage,result FROM stages WHERE article=?", (article,)))
        mode, revision = self.mode_state(job_id, plan)
        plan = {**plan, "mode": mode, "modeRevision": revision}
        return plan, next((stage for stage in STAGES
                           if json.loads(rows.get(stage, "{}")).get("status") != "passed"), None)

    @staticmethod
    def _validate_stage_intent(job_id, command):
        if (not isinstance(command, dict) or set(command) != {"id", "article", "stage", "mode", "modeRevision", "createdAt"}
                or type(command["modeRevision"]) is not int or not 0 <= command["modeRevision"] <= 2**53-1
                or type(command["createdAt"]) is not int
                or command["stage"] not in STAGES or not isinstance(command["article"], str)
                or not command["article"].startswith(job_id + "/")
                or command["id"] != f"stage:{command['modeRevision']}:{command['article']}:{command['stage']}"):
            raise CoreBlocked("invalid_stage_intent")
        if not (command["mode"] == "manual" or command["mode"] == "semi_autonomous"
                and command["stage"] in ("images", "package")):
            raise CoreBlocked("stale_stage_intent")

    def accept_stage_intent(self, job_id, command):
        # Acknowledgment is durable, but does not mark a stage passed or approve a paid call.
        self._validate_stage_intent(job_id, command)
        encoded = json.dumps(command, sort_keys=True)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            job = self.db.execute("SELECT intent FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                raise CoreBlocked("unknown_job")
            plan = json.loads(job[0])
            mode, revision = self.mode_state(job_id, plan)
            if mode != command["mode"] or revision != command["modeRevision"]:
                raise CoreBlocked("stale_stage_intent")
            old = self.db.execute("SELECT job,payload FROM stage_intents WHERE id=?", (command["id"],)).fetchone()
            if old:
                if old[0] != job_id or old[1] != encoded:
                    raise CoreBlocked("stage_intent_conflict")
                return
            rows = self.check_stage(command["article"], command["stage"])
            next_stage = next((s for s in STAGES if json.loads(rows.get(s, "{}")).get("status") != "passed"), None)
            if next_stage != command["stage"]:
                raise CoreBlocked("stage_not_available")
            self.db.execute("INSERT INTO stage_intents VALUES (?,?,?)", (command["id"], job_id, encoded))

    def recorded_stage_intent(self, job_id, command_id):
        """The lookup key alone does not identify the command inside a restored row."""
        row = self.db.execute("SELECT payload FROM stage_intents WHERE job=? AND id=?", (job_id, command_id)).fetchone()
        if not row:
            return None

        def unique_fields(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate_field")
            return obj

        try:
            command = json.loads(row[0], object_pairs_hook=unique_fields)
        except (ValueError, TypeError, RecursionError):
            raise CoreBlocked("invalid_stage_intent") from None
        self._validate_stage_intent(job_id, command)
        if command["id"] != command_id:
            raise CoreBlocked("invalid_stage_intent")
        return command

    def stage_acknowledgment(self, job_id, command_id):
        command = self.recorded_stage_intent(job_id, command_id)
        if command is None:
            raise CoreBlocked("stage_intent_not_recorded")
        return {"id": command_id, "modeRevision": command["modeRevision"], "status": "recorded_only"}

    def approve_stage(self, article, stage):
        if stage not in ("images", "package"):
            raise CoreBlocked("invalid_human_approval_stage")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_stage(article, stage)
            self.db.execute("INSERT OR IGNORE INTO approvals VALUES (?, ?)", (article, stage))

    def check_approval(self, article, stage):
        if not self.db.execute("SELECT 1 FROM approvals WHERE article=? AND stage=?", (article, stage)).fetchone():
            raise CoreBlocked("human_stage_approval_required")

    def title_history(self, article, channel):
        # Check both keys: filtering only by the saved channel makes a
        # misfiled topic disappear from its actual article's history.
        rows = self.db.execute("SELECT article,channel,title FROM titles "
                               "WHERE channel=? OR instr(article, ?) > 0 ORDER BY article",
                               (channel, f"/{channel}/"))
        history = []
        for owner, saved_channel, title in rows:
            if saved_channel != channel:
                raise CoreBlocked("cloud_title_checkpoint_invalid")
            _validate_title_record(owner, channel, title)
            if owner != article:
                history.append(title)
        return history

    def register_title(self, article, channel, title, *, original_titles=False):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_stage(article, "plan")
            _validate_title_record(article, channel, title)
            previous = self.db.execute("SELECT channel,title FROM titles WHERE article=?", (article,)).fetchone()
            if previous:
                if tuple(previous) != (channel, title):
                    raise CoreBlocked("cloud_title_checkpoint_invalid")
                return
            if topic_duplicate_reason(channel, title, self.title_history(article, channel),
                                      original_titles=original_titles):
                raise CoreBlocked("duplicate_topic")
            self.db.execute("INSERT INTO titles VALUES (?, ?, ?)", (article, channel, title))

    def register_prose(self, article, text):
        from .editorial_memory import digest
        from .editorial_no_repeat import words

        def checked_terms(row):
            # set(json.loads(...)) also accepts objects and strings, silently
            # comparing dictionary keys or individual characters as words.
            signature, raw = row
            if not isinstance(signature, str) or not re.fullmatch(r"[a-f0-9]{64}", signature):
                raise CoreBlocked("archive_prose_invalid")
            try:
                values = json.loads(raw)
            except (TypeError, ValueError, RecursionError):
                raise CoreBlocked("archive_prose_invalid") from None
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                raise CoreBlocked("archive_prose_invalid")
            saved = set(values)
            # A genuine short-word-only text may have no retained terms.
            if len(saved) != len(values) or saved != words(" ".join(values)):
                raise CoreBlocked("archive_prose_invalid")
            return saved

        sha = digest(text)
        terms = words(text)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_stage(article, "visual_plan")
            previous = self.db.execute("SELECT sha,terms FROM prose WHERE article=?", (article,)).fetchone()
            if previous:
                if previous[0] != sha or checked_terms(previous) != terms:
                    raise CoreBlocked("accepted_prose_immutable")
                return
            for row in self.db.execute("SELECT sha,terms FROM prose"):
                other = checked_terms(row)
                if sha == row[0] or (terms and other and len(terms & other) / len(terms | other) > .52):
                    raise CoreBlocked("archive_overlap")
            self.db.execute("INSERT INTO prose VALUES (?, ?, ?)", (article, sha, json.dumps(sorted(terms))))

    def register_image(self, article, slot, row):
        from .editorial_images import duplicate_reason

        if type(slot) is not int or not 0 <= slot <= 7:
            raise CoreBlocked("invalid_image_slot")
        try:
            encoded = image_evidence(row)
        except (ValueError, KeyError, TypeError, RecursionError):
            raise CoreBlocked("image_evidence_invalid") from None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            stages = self.check_stage(article, "images")
            previous = self.db.execute("SELECT evidence FROM images WHERE article=? AND slot=?",
                                       (article, slot)).fetchone()
            if previous:
                # Never backfill provenance from a later copy of a legacy file.
                if previous[0] != encoded and previous[0] != image_evidence(row, legacy=True):
                    raise CoreBlocked("accepted_image_immutable")
                return
            if json.loads(stages.get("images", "{}")).get("status") == "passed":
                raise CoreBlocked("stage_already_passed")
            hashes, vectors = [], []
            try:
                # A damaged older entry is not permission to skip that image
                # or silently rebuild its evidence during a new registration.
                for (raw,) in self.db.execute("SELECT evidence FROM images"):
                    saved = image_registration(raw)
                    # Compare hex values case-insensitively without rewriting
                    # the original spelling of a frozen checkpoint.
                    hashes.extend((saved[key].lower(), saved["perceptual_hash"])
                                  for key in ("sha256", "original_sha256"))
                    if saved["match_model"] == row["match_model"]:
                        vectors.append(saved["image_embedding"])
                reason = duplicate_reason(row["sha256"].lower(), row["original_sha256"].lower(),
                                          row["perceptual_hash"], row["image_embedding"], hashes, vectors)
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
                raise CoreBlocked("image_evidence_invalid") from None
            if reason:
                raise CoreBlocked(reason)
            self.db.execute("INSERT INTO images VALUES (?, ?, ?)", (article, slot, encoded))

    def check_stage(self, article, stage):
        job_id = article.split("/", 1)[0]
        job = self.db.execute("SELECT intent FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job or article not in self.articles(job_id, json.loads(job[0])) or stage not in STAGES:
            raise CoreBlocked("unknown_article_or_stage")
        rows = dict(self.db.execute("SELECT stage, result FROM stages WHERE article=?", (article,)))
        if any(json.loads(rows.get(step, "{}")).get("status") != "passed"
               for step in STAGES[:STAGES.index(stage)]):
            raise CoreBlocked("required_stage_not_passed")
        return rows

    def stage_result(self, article, stage, result):
        """Only trusted workers record check outcomes; intake JSON cannot assert a pass."""
        if result.get("status") not in {"passed", "failed", "blocked"}:
            raise CoreBlocked("invalid_stage_result")
        reason = result.get("reason")
        checks = result.get("checks", {})
        if (reason is not None and (not isinstance(reason, str) or not re.fullmatch(r"[a-z0-9_]{1,120}", reason))
                or not isinstance(checks, dict) or any(
                    not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_]{1,80}", key)
                    or value not in ("passed", "failed", "blocked", "pending")
                    for key, value in checks.items())):
            raise CoreBlocked("invalid_stage_checks")
        encoded = json.dumps({"status": result["status"], "reason": reason, "checks": checks},
                             sort_keys=True, ensure_ascii=False)
        if len(encoded) > 20000:
            raise CoreBlocked("stage_result_too_large")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = self.check_stage(article, stage)
            previous = json.loads(rows.get(stage, "{}"))
            if previous.get("status") == "passed":
                existing = {key: previous.get(key) for key in ("status", "reason", "checks")}
                if existing != json.loads(encoded):
                    raise CoreBlocked("passed_stage_immutable")
                return
            if stage == "images" and any(
                    status == "passed" and key.startswith("slot_") and checks.get(key) != "passed"
                    for key, status in previous.get("checks", {}).items()):
                raise CoreBlocked("passed_image_slot_immutable")
            if result["status"] in ("failed", "blocked"):
                payload = json.loads(encoded)
                payload["blockedAt"] = (previous.get("blockedAt") if previous.get("reason") == reason else None)
                if payload["blockedAt"] is None:
                    payload["blockedAt"] = int(self.clock().timestamp() * 1000)
                encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            payload = json.loads(encoded)
            now = int(self.clock().timestamp() * 1000)
            payload["firstRecordedAt"] = previous.get("firstRecordedAt", now)
            payload["recordedAt"] = now
            encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            self.db.execute("INSERT OR REPLACE INTO stages VALUES (?, ?, ?)", (article, stage, encoded))

    def check_billing_links(self):
        """A surviving billing reference is not permission to rebuild a lost reservation."""
        # Include older days: operation IDs do not expire with the rolling limit.
        # SQLite allows NULL in a TEXT PRIMARY KEY; one NULL in the bounds
        # table would hide unrelated pending calls from NOT IN checks.
        if self.db.execute("SELECT 1 FROM spend WHERE id IS NULL OR id = '' LIMIT 1").fetchone():
            raise CoreBlocked("ledger_billing_history_incomplete")
        # A retained bound can outlive reconciliation; a reconciliation must
        # point to a confirmed amount (including zero). Never infer either.
        links = self.db.execute("""
            SELECT s.id, b.evidence_sha FROM bounded_uncertain_charges b
            LEFT JOIN spend s ON s.id = b.request
            UNION ALL
            SELECT s.id, r.evidence_sha FROM reconciliations r
            LEFT JOIN spend s ON s.id = r.request AND s.actual IS NOT NULL
        """)
        for request, evidence in links:
            if (not isinstance(request, str) or not isinstance(evidence, str)
                    or not re.fullmatch(r"[a-f0-9]{64}", evidence)):
                raise CoreBlocked("ledger_billing_history_incomplete")

    def budget(self, day):
        self.check_billing_links()
        rows = self.db.execute("SELECT * FROM spend WHERE day=? ORDER BY rowid", (day,)).fetchall()
        main_used = sum((amount(r["main"]) for r in rows), Decimal(0))
        reserve_used = sum((amount(r["reserve"]) for r in rows), Decimal(0))
        start = (date.fromisoformat(day) - timedelta(days=29)).isoformat()
        period = self.db.execute("SELECT id,main,reserve,actual FROM spend WHERE day BETWEEN ? AND ?", (start, day)).fetchall()
        period_used = sum((amount(r["main"]) + amount(r["reserve"]) for r in period), Decimal(0))
        uncertain = {row[0] for row in self.db.execute("SELECT request FROM bounded_uncertain_charges")}
        period_metered = sum((amount(r["actual"]) for r in period if r["actual"] is not None), Decimal(0))
        def uncertain_total(entries):
            return str(sum((amount(r["main"]) + amount(r["reserve"]) for r in entries
                            if r["actual"] is None and r["id"] in uncertain), Decimal(0)))
        return {
            "rollingStart": start, "rollingCapRub": str(self.rolling_cap),
            "rollingRemainingRub": str(max(Decimal(0), self.rolling_cap - period_used)),
            "rollingMeteredRub": str(period_metered), "rollingOverrun": period_used > self.rolling_cap,
            "day": day, "timezone": self.policy["timezone"], "mainDailyRub": str(self.main),
            "mainRemainingRub": str(max(Decimal(0), self.main - main_used)),
            "reserveDailyRub": str(self.reserve), "reserveRemainingRub": str(max(Decimal(0), self.reserve - reserve_used)),
            "reserveUses": [{"requestId": r["id"], "articleId": r["article"], "reason": r["reason"],
                             "rub": r["reserve"], "pending": r["actual"] is None}
                            for r in rows if amount(r["reserve"])],
            "overrun": main_used > self.main or reserve_used > self.reserve,
            "unsettledRequest": self.db.execute(
                "SELECT id FROM spend WHERE actual IS NULL AND id NOT IN (SELECT request FROM bounded_uncertain_charges)"
            ).fetchone() is not None,
            "boundedUncertainRub": uncertain_total(rows),
            "rollingBoundedUncertainRub": uncertain_total(period),
            "meteredRub": str(sum((amount(r["actual"]) for r in rows if r["actual"] is not None), Decimal(0))),
        }

    def unsettled_in(self, channel):
        """An unknown charge stops its own channel lane (owner decision 2026-11-29:
        channels run in parallel). Budget reservations still count for every lane."""
        self.check_billing_links()
        rows = self.db.execute(
            "SELECT article FROM spend WHERE actual IS NULL AND id NOT IN (SELECT request FROM bounded_uncertain_charges)")
        return any(row[0].split("/")[1:2] == [channel] for row in rows)

    def reserve_call(self, request_id, article, stage, reason, estimate, *, slot=None, hold=0, parallel_requests=()):
        """Commit a reservation before any paid call. Unknown charges stop the lane."""
        if (not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9:_/-]{1,180}", request_id)
                or not isinstance(reason, str) or not re.fullmatch(r"[a-z0-9_]{1,80}", reason)):
            raise CoreBlocked("invalid_reservation")
        bound = amount(estimate)
        hold = amount(hold)
        if bound <= 0:
            raise CoreBlocked("invalid_reservation")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            day = self.day()
            results = self.check_stage(article, stage)
            _check_spend_article(request_id, article)
            if json.loads(results.get(stage, "{}")).get("status") == "passed":
                raise CoreBlocked("stage_already_passed")
            if self.db.execute("SELECT 1 FROM spend WHERE id=?", (request_id,)).fetchone():
                raise CoreBlocked("request_already_seen")
            budget = self.budget(day)
            if budget["overrun"]:
                raise CoreBlocked("daily_budget_overrun")
            if parallel_requests:
                if stage != "images" or len(parallel_requests) > 2:
                    raise CoreBlocked("invalid_image_batch")
                pending = self.db.execute(
                    "SELECT id,article,slot FROM spend WHERE actual IS NULL AND id NOT IN "
                    "(SELECT request FROM bounded_uncertain_charges)").fetchall()
                # A batch allows distinct images in flight, not a simultaneous
                # correction of an image whose first charge is still pending.
                if any(row["article"].split("/")[1] == article.split("/")[1]
                       and (row["article"] != article or row["id"] not in parallel_requests
                            or (slot is not None and row["slot"] == slot)) for row in pending):
                    raise CoreBlocked("unsettled_request")
            elif self.unsettled_in(article.split("/")[1]):
                raise CoreBlocked("unsettled_request")
            if budget["rollingOverrun"] or bound + hold > amount(budget["rollingRemainingRub"]):
                raise CoreBlocked("rolling_budget_exhausted")
            if stage == "images" and reason != "required_check":
                if type(slot) is not int or not 0 <= slot <= 7:
                    raise CoreBlocked("invalid_image_slot")
                previous = json.loads(results.get(stage, "{}")).get("checks", {})
                # Registration can precede both the accepted marker and the
                # stage result. Check it in the reservation transaction itself.
                if previous.get(f"slot_{slot}") == "passed" or self.db.execute(
                        "SELECT 1 FROM images WHERE article=? AND slot=?", (article, slot)).fetchone():
                    raise CoreBlocked("image_slot_already_passed")
                prior = self.db.execute("SELECT count(*) FROM spend WHERE article=? AND stage='images' AND slot=?",
                                        (article, slot)).fetchone()[0]
                job = self.db.execute("SELECT intent FROM jobs WHERE id=?", (article.split("/", 1)[0],)).fetchone()
                # Policy v2 orders get two more image attempts (owner decision 2026-11-29).
                extra = 2 if job and json.loads(job[0]).get("lengthPolicy") in {"v2", "v3"} else 0
                attempt_limit = 1 + self.policy["max_image_retries"] + extra
                if f"-{SEEDREAM_EDITOR_ROUND}-" in request_id:
                    if (slot not in SEEDREAM_EDITOR_SLOTS.get(article, ()) or extra or prior != attempt_limit
                            or request_id != f"{article}/image-{slot:02d}-{SEEDREAM_EDITOR_ROUND}-attempt-1"):
                        raise CoreBlocked("seedream_editor_attempt_not_approved")
                    attempt_limit += 1
                if prior >= attempt_limit:
                    raise CoreBlocked("image_retry_limit")
                if reason != ("image_correction" if prior else "missing_image"):
                    raise CoreBlocked("invalid_image_attempt_reason")
            elif slot is not None:
                raise CoreBlocked("unexpected_image_slot")
            quoted_main = min(bound, amount(budget["mainRemainingRub"]))
            quoted_reserve = bound - quoted_main
            if quoted_reserve and (reason not in RESERVE_REASONS.get(stage, set())
                                   or json.loads(results.get("draft", "{}")).get("status") != "passed"):
                raise CoreBlocked("reserve_only_for_started_articles")
            if (quoted_reserve > amount(budget["reserveRemainingRub"]) or
                    bound + hold > amount(budget["mainRemainingRub"]) + amount(budget["reserveRemainingRub"])):
                raise CoreBlocked("daily_budget_exhausted")
            self.db.execute("INSERT INTO spend VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                            (request_id, day, article, stage, reason, slot, str(quoted_main), str(quoted_reserve)))

    def outstanding_charge_bound(self):
        self.check_billing_links()
        rows = self.db.execute(
            "SELECT main,reserve FROM spend WHERE actual IS NULL AND id NOT IN "
            "(SELECT request FROM bounded_uncertain_charges)").fetchall()
        return sum((amount(row["main"]) + amount(row["reserve"]) for row in rows), Decimal(0))

    def checked_spend(self, request_id):
        """Check the selected reservation inside the caller's existing transaction, even on replay."""
        row = self.db.execute("SELECT * FROM spend WHERE id=?", (request_id,)).fetchone()
        if row is not None:
            _check_spend_article(row["id"], row["article"])
        return row

    def release_unsent(self, request_id):
        """Only call after a definite pre-transport denial."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.checked_spend(request_id)
            if not row or row["actual"] is not None or self.db.execute(
                    "SELECT 1 FROM bounded_uncertain_charges WHERE request=?", (request_id,)).fetchone():
                raise CoreBlocked("request_not_pending")
            self.db.execute("DELETE FROM spend WHERE id=?", (request_id,))

    def settle(self, request_id, actual):
        actual = amount(actual)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.checked_spend(request_id)
            if not row:
                raise CoreBlocked("request_not_pending")
            if row["actual"] is not None:
                if amount(row["actual"]) == actual:
                    return
                raise CoreBlocked("settlement_amount_conflict")
            reserved_main, reserved_extra = amount(row["main"]), amount(row["reserve"])
            if actual > reserved_main + reserved_extra:
                # Keep the reservation pending and block all later calls until reconciliation.
                raise CoreBlocked("actual_exceeds_reservation")
            main = min(actual, reserved_main)
            self.db.execute("UPDATE spend SET main=?, reserve=?, actual=? WHERE id=?",
                            (str(main), str(actual - main), str(actual), request_id))

    def clear_blocked_stage(self, article, stage, expected_reason):
        """Remove one blocked/failed stage record so the same stage may run again.

        Trusted-operator action only: it never marks a stage passed, never sends a
        call and never touches spend, images, approvals, titles, prose or any
        immutable artifact. Passed per-slot checks survive as a 'released' record
        so paid image slots cannot be regenerated. The removed record is returned
        as evidence.
        """
        if stage not in STAGES:
            raise CoreBlocked("unknown_article_or_stage")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            budget = self.budget(self.day())
            if self.unsettled_in(article.split("/")[1]) or budget["overrun"] or budget["rollingOverrun"]:
                raise CoreBlocked("financial_reconciliation_required")
            rows = self.check_stage(article, stage)
            previous = json.loads(rows.get(stage, "{}"))
            if previous.get("status") not in ("failed", "blocked"):
                raise CoreBlocked("stage_not_blocked")
            if previous.get("reason") != expected_reason:
                raise CoreBlocked("released_reason_mismatch")
            # Passed per-slot checks guard against paid regeneration of accepted
            # images (reserve_call, stage_result). They must survive the release.
            kept = {key: value for key, value in previous.get("checks", {}).items()
                    if value == "passed" and key.startswith("slot_")}
            if kept:
                now = int(self.clock().timestamp() * 1000)
                self.db.execute("INSERT OR REPLACE INTO stages VALUES (?, ?, ?)", (article, stage, json.dumps(
                    {"status": "released", "reason": None, "releasedReason": expected_reason, "checks": kept,
                     "firstRecordedAt": previous.get("firstRecordedAt", now), "recordedAt": now},
                    sort_keys=True)))
            else:
                self.db.execute("DELETE FROM stages WHERE article=? AND stage=?", (article, stage))
        return {"article": article, "stage": stage, "releasedReason": expected_reason,
                "previousStatus": previous["status"]}

    def retain_bounded_uncertain(self, request_id, maximum, evidence_sha):
        """Retain the full reservation after independent evidence bounds the final charge."""
        if not isinstance(evidence_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", evidence_sha):
            raise CoreBlocked("invalid_billing_evidence")
        maximum = amount(maximum)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.checked_spend(request_id)
            if not row or row["actual"] is not None:
                raise CoreBlocked("request_not_pending")
            if maximum > amount(row["main"]) + amount(row["reserve"]):
                raise CoreBlocked("billing_bound_exceeds_reservation")
            prior = self.db.execute("SELECT evidence_sha, maximum FROM bounded_uncertain_charges WHERE request=?",
                                    (request_id,)).fetchone()
            if prior:
                if prior["evidence_sha"] != evidence_sha or amount(prior["maximum"]) != maximum:
                    raise CoreBlocked("billing_bound_conflict")
                return
            self.db.execute("INSERT INTO bounded_uncertain_charges VALUES (?, ?, ?)",
                            (request_id, evidence_sha, str(maximum)))

    def reconcile(self, request_id, actual, evidence_sha):
        """Book a provider-confirmed charge without reopening its operation key."""
        if not isinstance(evidence_sha, str) or not re.fullmatch(r"[a-f0-9]{64}", evidence_sha):
            raise CoreBlocked("invalid_billing_evidence")
        actual = amount(actual)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.checked_spend(request_id)
            if not row or row["actual"] is not None:
                raise CoreBlocked("request_not_pending")
            main, reserve = amount(row["main"]), amount(row["reserve"])
            # Unapproved overages are charged to main. They cannot expand the reserve.
            extra = min(max(Decimal(0), actual - main), reserve)
            self.db.execute("UPDATE spend SET main=?, reserve=?, actual=? WHERE id=?",
                            (str(actual - extra), str(extra), str(actual), request_id))
            self.db.execute("INSERT INTO reconciliations VALUES (?, ?)", (request_id, evidence_sha))

    def snapshot(self):
        jobs = []
        with self.db:
            self.db.execute("BEGIN")
            # Read each table once inside the same transaction, including all job lanes.
            modes = {job: (mode, revision) for job, mode, revision in self.db.execute(
                "SELECT job,mode,revision FROM job_modes")}
            results = defaultdict(dict)
            slots = defaultdict(list)
            costs = defaultdict(Decimal)
            for article, stage, result in self.db.execute("SELECT article,stage,result FROM stages"):
                results[article][stage] = result
            for article, slot in self.db.execute("SELECT article,slot FROM images ORDER BY article,slot"):
                slots[article].append(slot)
            for article, actual in self.db.execute("SELECT article,actual FROM spend WHERE actual IS NOT NULL ORDER BY rowid"):
                costs[article] += amount(actual)
            for row in self.db.execute("SELECT * FROM jobs ORDER BY rowid"):
                plan = json.loads(row["intent"])
                articles = []
                for article in self.articles(row["id"], plan):
                    statuses = results[article]
                    articles.append({"id": article, "acceptedImageSlots": slots[article], "meteredRub": str(costs[article]),
                                     "stages": [{"id": stage, **json.loads(statuses.get(stage, '{"status":"not_started"}'))}
                                                for stage in STAGES]})
                # Owner instructions and private result bodies are not a control-plane payload.
                mode, revision = modes.get(row["id"], (plan.get("mode", "manual"), 0))
                jobs.append({"id": row["id"], "items": plan["items"], "day": plan["day"],
                             "releaseAt": plan["releaseAt"], "mode": mode, "modeRevision": revision,
                             "articles": articles})
            budget = self.budget(self.day())
        enabled = self.policy.get("execution_enabled") is True
        return {"schema": "zen-core/v1", "executionMode": "private_executor" if enabled else "intents_only",
                "executionEnabled": enabled,
                "publicationAuthorized": False, "rssEnabled": False, "budget": budget, "jobs": jobs}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("command", choices=("submit", "snapshot"))
    parser.add_argument("intent", nargs="?")
    args = parser.parse_args()
    core = Core(args.db)
    if args.command == "submit":
        if not args.intent:
            parser.error("submit requires a trusted intent JSON file")
        core.submit(json.loads(Path(args.intent).read_text()))
    print(json.dumps(core.snapshot(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
