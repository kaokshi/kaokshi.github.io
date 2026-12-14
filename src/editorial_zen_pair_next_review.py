"""Local, offline comparison of two next text operations. No grants.

No token, HTTP, client, mutations, release, environment reads or scheduler.
The caller supplies old receipts verified at one immutable revision, exact
prompts replayed by evaluate_channel, and independently pinned observations.
No output is a ticket, and no function returns an executable decision.
"""
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, localcontext
import re

from .editorial_cinema import validate_evidence_binding, review_source_urls
from .editorial_memory import digest
from .editorial_review import (WRITER_EXCERPT, CINEMA_WRITER_EXCERPT,
                               source_context, citable_evidence)
from .editorial_routerai_receipts import decode_evidence
from .editorial_routerai_two_articles import SYSTEM, chat_payload, json_bytes
from .editorial_science_catalogue import _TIDE_CAUSE, TIDES_PAGE
from .editorial_zen_cloud import blob_sha
from .editorial_zen_core import amount
from .editorial_zen_pair_draft_preflight import DraftReview, _check_reply, review_draft
from .editorial_zen_pair_guard import STEPS, Observation, budget_pin, funding_pin
from .editorial_zen_parallel import Headroom, plan_hash, require


TIDES = (TIDES_PAGE, "https://science.nasa.gov/moon/tides/") + tuple(
    "https://oceanservice.noaa.gov/education/tutorial_tides/tides" + tail + ".html"
    for tail in ("07_cycles", "08_othereffects", "09_monitor"))
TOPICS = (("long-period", "tides", "tidal range"),
          ("moon", "gravitational", "sun", "spring tides", "neap tides"),
          ("semidiurnal", "diurnal", "high tide"),
          ("bay", "shoreline", "shallow"),
          ("navigating", "coastal zone engineering"))
_TIDE_CYCLE = re.compile(r"\b(semi[\s\u00ad\u2010-\u2015-]*)?diurnal\b", re.I)
REVISION = "draft-source-revision-1"
MODEL = "google/gemini-3.5-flash"
NOTE = (" Правило точности: два прилива характерны для многих побережий, но не для всех. "
        "Не обещай один ритм везде. Не указывай точные сантиметры или скорость прихода воды без прямой опоры "
        "в выдержках. Объясни сдвиг по лунным суткам. Не выноси задания для иллюстратора в текст.")
# What-if ceilings, not instructions to spend.
ONLY = (("cinema", "draft", 3600, 700), ("science", REVISION, 7200, 1000))


def _hash(value, length=64):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{%d}" % length, value) is not None


def _check(ok):
    require(ok, "next_inputs_changed")


@dataclass(frozen=True, repr=False)
class Comparison:
    channel: str
    suffix: str
    units: int
    max_tokens: int
    cap_kop: int
    request_sha: str
    evidence_sha: str
    executable = False


@dataclass(frozen=True, repr=False)
class Snapshot:
    ledger: str
    archived_evidence_sha: str
    plan_sha: str
    science_review: DraftReview
    spent: Decimal
    ledger_held: Decimal
    room: Decimal
    main: Decimal
    day: str
    executable = False


def archived(core, job, *, ledger, movie_requests, saved_movie, movie_scope, plan_prompt, science_args):
    """Read-only transaction on one exact snapshot, never an old authorization replay."""
    _check(blob_sha(core.db.serialize()) == ledger and core.policy["timezone"] == "Europe/Moscow"
           and core.policy["rss_enabled"] is core.policy["publication_enabled"] is False)
    science_review = review_draft(core, job, **science_args)
    article = job + "/cinema/1"
    plan, stage = core.article_work(article)
    _check(stage == "plan" and plan == core.article_work(job + "/science/1")[0])
    original = core.check_stage(article, stage)
    held = decode_evidence(original["plan"])
    _check(set(original) == {"plan"} and held["status"] == "blocked"
           and held["reason"] == "movie_original_title_conflict")
    _check(movie_scope == science_args["approval"]
           and set(movie_requests) == {"plan.json", "plan.generation.json"})
    settings = plan["editorialSettings"]
    models, reasoning = settings["models"]["value"], settings["reasoning"]
    _check(models["draft"] == MODEL and reasoning["draft"] == "low")
    day, sent, choice, movie_id = _check_reply(core, article, "plan", models["plan"], movie_requests)
    science_ids = {decode_evidence(science_args["requests"][op + ".generation.json"])["generationId"]
                   for op in ("plan", "draft")}
    _check(len(science_ids) == 2 and movie_id not in science_ids)
    evidence_sha = plan_hash(["comparison-archive-v1", ledger, science_review.evidence_sha256,
                              original, digest(movie_scope), digest(saved_movie),
                              {name: digest(raw) for name, raw in movie_requests.items()}])
    plan_body = {"model": models["plan"], **chat_payload(plan_prompt, 2000, reasoning["plan"])}
    _check(sent == digest(json_bytes({"path": "/chat/completions", "body": plan_body}))
           and choice["finish_reason"] == "stop")
    output = choice["message"]["content"].strip()
    _check(decode_evidence(saved_movie) == {"output": output, "sha256": digest(output)})
    rows = list(core.db.execute("SELECT id,day,actual FROM spend WHERE article GLOB ? OR id GLOB ?",
                                (job + "/*", job + "/*")))
    _check(len(rows) == 3 and {row[0] for row in rows} == {
        article + "/plan", job + "/science/1/plan", job + "/science/1/draft"}
        and all(row[1] == day and row[2] is not None for row in rows))
    for table in ("images", "prose", "approvals", "recovery_attempts"):
        _check(not core.db.execute(f"SELECT 1 FROM {table} WHERE article GLOB ?", (job + "/*",)).fetchone())
    _check(not core.db.execute("SELECT 1 FROM stage_intents WHERE job=?", (job,)).fetchone())
    with localcontext() as ctx:
        ctx.prec = 72
        budget_pin(core)
        budget = core.budget(core.day())
        _check(not any(budget[k] for k in ("overrun", "rollingOverrun", "unsettledRequest")))
        held = sum((_money(amount(m)) + _money(amount(r)) for m, r in core.db.execute(
            "SELECT main,reserve FROM spend WHERE actual IS NULL")), Decimal(0))
        spent = sum(_money(amount(row[2])) for row in rows)
        room = min(amount(budget["mainRemainingRub"]), amount(budget["rollingRemainingRub"]))
        _check(blob_sha(core.db.serialize()) == ledger)
        return Snapshot(ledger, evidence_sha, digest(output), science_review, spent, held, room, core.main, core.day())


def _body(prompt, cap, reasoning):
    _check(type(prompt) is str and prompt and reasoning == "low")
    return json_bytes({"path": "/chat/completions",
                       "body": {"model": MODEL, **chat_payload(prompt, cap, reasoning)}})


def _preview(index, prompt, reasoning, proof):
    ch, suffix, tokens, cap = ONLY[index]
    units = len((SYSTEM + prompt).encode()) + 256
    fingerprint = digest(_body(prompt, tokens, reasoning))
    return Comparison(ch, suffix, units, tokens, cap, fingerprint, plan_hash(proof))


def _clips(records, windows, expected):
    # Source text and article-visible spans are both bound, even where an
    # unseen change would otherwise leave the request fingerprint intact.
    _check(type(records) is list and type(windows) is list and len(records) == len(windows) == 5)
    _check(plan_hash(["tides-source-windows-v1", records, windows]) == expected)
    seen, lines = set(), []
    for i, (row, selected, url, words) in enumerate(zip(records, windows, TIDES, TOPICS), 1):
        _check(citable_evidence(row) and row["url"] == url)
        sha = row.get("body_sha256")
        _check(_hash(sha) and sha not in seen)
        seen.add(sha)
        text = row["text"]
        if i <= 2:
            match = _TIDE_CAUSE.search(text)
            _check(match and match.end() <= WRITER_EXCERPT)
        _check(type(selected) is list and 1 <= len(selected) <= 8)
        prior, fragments = 0, []
        for span in selected:
            _check(type(span) is list and len(span) == 2 and all(type(n) is int for n in span))
            start, end = span
            _check(prior <= start < end <= len(text) and text[start:end].strip())
            fragments.append(text[start:end].strip())
            prior = end
        visible = " … ".join(fragments)
        _check(len(visible) <= WRITER_EXCERPT and all(word in visible.casefold() for word in words))
        # Test matches on the full page, but count only complete spans the
        # author can see. A cut through "semidiurnal" cannot manufacture a
        # second, diurnal regime. Nor may ellipses assemble a missing cause.
        def shown(match):
            return any(a <= match.start() and match.end() <= b for a, b in selected)

        if i <= 2:
            _check(any(shown(m) for m in _TIDE_CAUSE.finditer(text)))
        if i == 3:
            _check({bool(m[1]) for m in _TIDE_CYCLE.finditer(text) if shown(m)} == {True, False})
        lines.append(f"S{i} {url}\n{visible}")
    return "\n\n".join(lines)


def science(previous, *, prompt, reasoning, old_sources, saved_plan, old_request_sha,
            records, windows, source_pin):
    """Derive a distinct read-only proposal, never a modified old retry."""
    _check(type(previous) is DraftReview and not previous.executable and REVISION not in STEPS)
    _check(_hash(previous.evidence_sha256) and digest(_body(prompt, 3600, reasoning)) == old_request_sha
           and digest(_body(prompt, 7200, reasoning)) == previous.request_sha256)
    archived = decode_evidence(old_sources)
    _check(len(archived) == 2 and archived[0]["url"] == TIDES_PAGE
           and archived[1]["url"] == "https://oceanservice.noaa.gov/facts/coral_bleach.html")
    previous_text = source_context(archived)
    old = decode_evidence(saved_plan)
    _check(old["sha256"] == digest(old["output"]))
    assignment = decode_evidence(old["output"])["assignment"]
    _check(prompt.count(assignment) == prompt.count(previous_text) == 1)
    updated, count = re.subn(r"Фильм для киноподборки[^.\n]{1,140}\. ", "", assignment)
    _check(count == 1 and not re.search(r"\bфильм|\bкиноподборк", updated, re.I))
    context = _clips(records, windows, source_pin)
    _check(records[0] == archived[0])
    draft = prompt.replace(assignment, updated + NOTE).replace(previous_text, context)
    _check("coral_bleach" not in draft and all(draft.count(url) == 1 for url in TIDES))
    result = _preview(1, draft, reasoning, ["tides-guidance-v1", previous.evidence_sha256,
                                          old_request_sha, previous.request_sha256, source_pin, digest(NOTE)])
    _check(len({old_request_sha, previous.request_sha256, result.request_sha}) == 3)
    return result


def cinema(*, saved_plan, prompt, reasoning, verified, source_pin, paid_plan_sha):
    """Accept only the existing no-spoiler title after production identity/source QA."""
    _check(_hash(paid_plan_sha) and plan_hash(verified) == source_pin)
    record = decode_evidence(saved_plan)
    _check(record["sha256"] == digest(record["output"]) == paid_plan_sha)
    plan = decode_evidence(record["output"])
    validate_evidence_binding(plan, verified)
    film, rows = verified["film"], verified["records"]
    _check((film["qid"], film["year"], film["original_title"]) == ("Q27660145", 2025, "Snow White")
           and verified["format"] == "review" and verified["spoilers"] is False
           and plan["spoilers"] is False and plan["format"] == "review")
    _check(len(rows) == 3 and [r["url"] for r in rows[1:]] == review_source_urls(film)
           and len({digest(r["text"]) for r in rows}) == 3 and all(citable_evidence(r) for r in rows))
    visible = "\n\n".join(f"S{i} {row['url']}\n{row['text'][:CINEMA_WRITER_EXCERPT]}"
                          for i, row in enumerate(rows, 1))
    _check(prompt.count(visible) == 1 and plan["title"] in prompt and plan["assignment"] in prompt)
    return _preview(0, prompt, reasoning, ["cinema-review-v1", paid_plan_sha, source_pin])


def scenario_pin(pair, ledger, source_revision):
    _check(type(pair) is tuple and len(pair) == 2 and _hash(ledger, 40) and _hash(source_revision, 40))
    for item, scope in zip(pair, ONLY):
        _check(type(item) is Comparison and item.executable is False
               and (item.channel, item.suffix, item.max_tokens, item.cap_kop) == scope
               and all(type(x) is int for x in (item.max_tokens, item.cap_kop, item.units))
               and 256 < item.units < 1_000_000 and _hash(item.request_sha) and _hash(item.evidence_sha))
    _check(pair[0].request_sha != pair[1].request_sha)
    return plan_hash(["comparison-v1", ledger, source_revision, MODEL,
                      [[p.channel, p.suffix, p.units, p.max_tokens, p.cap_kop,
                        p.request_sha, p.evidence_sha] for p in pair]])


def _money(x):
    require(type(x) is Decimal and x.is_finite() and 0 <= x < 10**12
            and -36 <= x.as_tuple().exponent <= 12, "next_unverified_money")
    return x


def estimate(pair, raw_prices, expected_price_pin):
    # A sealed, normalized, same-model unit quote, never a public price screenshot.
    require(type(raw_prices) is bytes and digest(raw_prices) == expected_price_pin, "next_price_changed")
    row = decode_evidence(raw_prices, parse_float=Decimal)
    require(type(row) is dict and set(row) == {"id", "pricing", "pricing_units"}
            and row["id"] == MODEL, "next_price_changed")
    prices, units = row["pricing"], row["pricing_units"]
    require(type(prices) is dict and type(units) is dict and set(prices) == set(units)
            and {"prompt", "completion"} <= prices.keys() <= {
                "prompt", "completion", "input_cache_write", "input_cache_write_1h"}
            and all(v == "token" for v in units.values()), "next_price_changed")
    with localcontext() as ctx:
        ctx.prec = 72
        values = {k: _money(amount(v)) for k, v in prices.items()}
        require(all(v > 0 for v in values.values()), "next_price_changed")
        completion = values.pop("completion")
        estimates = tuple(x.units * max(values.values()) + x.max_tokens * completion for x in pair)
        require(all(v <= Decimal(x.cap_kop) / 100 for v, x in zip(estimates, pair)), "next_quote_over_cap")
        return estimates


@dataclass(frozen=True)
class Stop:
    estimates: tuple = field(repr=False)
    reason = "next_owner_authorization_and_atomic_claim_required"
    executable = False


def dry_check(pair, *, ledger, source_revision, expected_scenario, prices, price_pin,
              observation, expected_funding, wallet_day, project_room, job_spent,
              unsettled, ledger_held, now_ms, prices_ms, window, previous_claims):
    """Check negative cases only. No permit creation/acceptance or admission.
    project_room = minimum verified current project/rolling room, net of ledger holds;
    prior_room in Observation excludes this pair, so subtract all prior pair costs.
    previous_claims is a complete read-only inventory (unknown is never empty).
    """
    _check(scenario_pin(pair, ledger, source_revision) == expected_scenario)
    require(type(previous_claims) is tuple and previous_claims == (), "next_claim_exists_or_unknown")
    require(type(now_ms) is int and now_ms > 0 and type(window) is tuple and len(window) == 2
            and all(type(t) is int for t in window) and window[0] <= now_ms < window[1]
            and window[1] - window[0] <= 3_600_000, "next_window_invalid")
    require(datetime.fromtimestamp(now_ms // 1000, ZoneInfo("Europe/Moscow")).date().isoformat() == wallet_day,
            "next_observation_changed")
    require(type(observation) is Observation and type(observation.wallet) is Headroom and unsettled is False,
            "next_unsettled")
    w = observation.wallet
    require(all(type(t) is int and 0 <= now_ms-t <= 30_000 for t in (w.observed_ms, prices_ms))
            and w.day == wallet_day and funding_pin(observation) == expected_funding,
            "next_observation_changed")
    require(_money(w.credits) == _money(observation.mcp_credits)
            and _money(w.key_remaining) == _money(observation.mcp_remaining)
            and _money(observation.rounding_hold) < Decimal("1e-12"), "next_observation_changed")
    estimates = estimate(pair, prices, price_pin)
    with localcontext() as ctx:
        ctx.prec = 72
        holds = _money(ledger_held) + _money(observation.external_hold) + observation.rounding_hold
        room = min(_money(project_room), _money(w.daily_limit),
                   _money(observation.prior_room) - _money(job_spent),
                   w.credits - holds, w.key_remaining - holds)
        # Compare full hypothetical envelopes, not rounded estimates.
        require(room >= sum(Decimal(x.cap_kop) / 100 for x in pair), "next_room_insufficient")
    return Stop(estimates)
