"""Synthetic only: these comparisons never authorize even a successful quote."""
from dataclasses import replace
from decimal import Decimal as D
from unittest import TestCase
import copy

from src.editorial_cinema import review_source_urls
from src.editorial_http import Blocked
from src.editorial_memory import digest
from src.editorial_review import source_context
from src.editorial_routerai_two_articles import json_bytes
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_executor import classify
from src.editorial_zen_pair_draft_preflight import DraftReview
from src.editorial_zen_pair_guard import Observation, funding_pin, STEPS
from src.editorial_zen_parallel import Headroom, plan_hash
from src import editorial_zen_pair_next_review as z


def pages():
    texts = [
        "Tides are driven by the gravitational pull of the moon. Long-period waves and tidal range.",
        "The Moon's gravity drives ocean tides. The Moon and Sun: gravitational effects, spring tides and neap tides.",
        "Diurnal versus semidiurnal: periods between one high tide and another.",
        "The shoreline and a funnel-shaped bay; shallow channels.",
        "Navigating port entries. Coastal zone engineering and water levels.",
    ]
    rows = [{"status": "accessible", "url": url, "text": txt, "body_sha256": digest(txt)} for
            url, txt in zip(z.TIDES, texts)]
    windows = [[[0, len(txt)]] for txt in texts]
    return rows, windows


def briefing():
    rows, windows = pages()
    old = [rows[0], {"status": "accessible", "url": "https://oceanservice.noaa.gov/facts/coral_bleach.html",
                     "text": "Corals", "body_sha256": digest("Corals")}]
    task = "Explain ocean tides. Фильм для киноподборки не нужен здесь. Stick to evidence."
    prompt = task + "\n" + source_context(old)
    output = json_bytes({"assignment": task, "title": "Synthetic"}).decode()
    args = dict(prompt=prompt, reasoning="low", old_sources=json_bytes(old),
                saved_plan=json_bytes({"sha256": digest(output), "output": output}),
                old_request_sha=digest(z._body(prompt, 3600, "low")), records=rows, windows=windows,
                source_pin=plan_hash(["tides-source-windows-v1", rows, windows]))
    return DraftReview(digest("offline review"), digest(z._body(prompt, 7200, "low"))), args


def movie():
    film = dict(qid="Q27660145", year=2025, years=[2025], original_title="Snow White")
    plan = dict(**film, title="Example", assignment="Compare", format="review", spoilers=False)
    urls = ["https://www.wikidata.org/wiki/Q27660145", *review_source_urls(film)]
    rows = [{"url": url, "status": "accessible", "text": "Synthetic record " + str(i)} for i, url in enumerate(urls)]
    verified = dict(film=film, format="review", spoilers=False, records=rows)
    context = "\n\n".join(f"S{i} {r['url']}\n{r['text']}" for i, r in enumerate(rows, 1))
    output = json_bytes(plan).decode().strip()
    saved = json_bytes({"output": output, "sha256": digest(output)})
    return dict(saved_plan=saved, prompt="Example Compare\n" + context, reasoning="low", verified=verified,
                source_pin=plan_hash(verified), paid_plan_sha=digest(output))


def rates(prompt="0.000162", completion="0.000969", **other):
    values = {"prompt": prompt, "completion": completion, **other}
    return json_bytes({"id": z.MODEL, "pricing": values, "pricing_units": dict.fromkeys(values, "token")})


class DryNext(TestCase):
    def setUp(self):
        self.prev, self.science = briefing()
        self.cinema = movie()
        # Round synthetic prompt widths. No article records.
        self.pair = (replace(z.cinema(**self.cinema), units=18000),
                     replace(z.science(self.prev, **self.science), units=16000))
        self.ledger, self.rev = "a"*40, "b"*40
        self.now = 1767355200000
        wallet = Headroom("2026-01-02", self.now, D("300"), D(24), D(24))
        self.obs = Observation(wallet, D(24), D(24), D(21), D(2), digest("synthetic fees"))
        self.opts = dict(ledger=self.ledger, source_revision=self.rev,
                         expected_scenario=z.scenario_pin(self.pair, self.ledger, self.rev),
                         prices=rates(), price_pin=digest(rates()), observation=self.obs,
                         expected_funding=funding_pin(self.obs), wallet_day=wallet.day,
                         project_room=D(17), job_spent=D(4), ledger_held=D(5), unsettled=False,
                         now_ms=self.now, prices_ms=self.now, window=(self.now-1, self.now+1), previous_claims=())

    def check(self, **kw):
        return z.dry_check(self.pair, **{**self.opts, **kw})

    def test_existing_request_and_original_fragment_remain_pinned(self):
        archive = copy.deepcopy(self.science)
        proposal = z.science(self.prev, **self.science)
        self.assertEqual(proposal, z.science(self.prev, **copy.deepcopy(self.science)))
        self.assertEqual(archive, self.science)
        self.assertEqual(len({proposal.request_sha, self.prev.request_sha256, archive["old_request_sha"]}), 3)
        self.assertFalse(proposal.executable)
        self.assertEqual(proposal.suffix, "draft-source-revision-1")
        self.assertNotIn(proposal.suffix, STEPS)
        with self.assertRaisesRegex(CoreBlocked, "unknown_routerai_operation"):
            classify(proposal.suffix, "draft")

    def test_old_fingerprint_prompt_and_evidence_cannot_be_substituted(self):
        for delta in (dict(prompt=self.science["prompt"]+"!"), dict(old_request_sha=digest("other")),
                      dict(reasoning="off"), dict(source_pin=""), dict(records=self.science["records"][:-1])):
            with self.assertRaises(CoreBlocked):
                z.science(self.prev, **{**self.science, **delta})
        with self.assertRaises(CoreBlocked):
            z.science(replace(self.prev, request_sha256=self.science["old_request_sha"]), **self.science)

    def test_each_of_five_windows_bound_including_unseen_text(self):
        for i in range(5):
            for field in ("url", "text", "body_sha256", "status"):
                change = copy.deepcopy(self.science)
                change["records"][i][field] += "!"
                with self.assertRaises(CoreBlocked):
                    z.science(self.prev, **change)
            change = copy.deepcopy(self.science)
            change["windows"][i][0][1] -= 1
            with self.assertRaises(CoreBlocked):
                z.science(self.prev, **change)

    def test_wrong_source_order_or_missing_topic_fails_even_with_recomputed_hash(self):
        for bad in ("swap", "wrong_topic", "duplicate", "cutoff", "outside"):
            change = copy.deepcopy(self.science)
            rows, windows = change["records"], change["windows"]
            if bad == "swap":
                rows.reverse()
            elif bad == "wrong_topic":
                rows[1]["text"] = "Corals under heat stress. " * 10
            elif bad == "duplicate":
                rows[3]["body_sha256"] = rows[0]["body_sha256"]
            elif bad == "cutoff":
                windows[4] = [[0, 10]]
            else:
                windows[4] = [[0, 9999]]
            change["source_pin"] = plan_hash(["tides-source-windows-v1", rows, windows])
            with self.assertRaises(CoreBlocked):
                z.science(self.prev, **change)

    def test_repinning_without_the_visible_tidal_cause_fails_for_either_source(self):
        for i in (0, 1):
            with self.subTest(page=i):
                args = copy.deepcopy(self.science)
                rows, spans = args["records"], args["windows"]
                text = rows[i]["text"]
                # Keep every keyword; hide the causal link inside the gap.
                a, b = (("are", "driven") if not i else ("drives", "ocean"))
                spans[i] = [[0, text.index(a)], [text.index(b), len(text)]]
                args["source_pin"] = plan_hash(["tides-source-windows-v1", rows, spans])
                with self.assertRaisesRegex(CoreBlocked, "next_inputs_changed"):
                    z.science(self.prev, **args)

    def test_semidiurnal_suffix_is_not_a_second_visible_tidal_regime(self):
        for other in ("semidiurnal", "semi-diurnal", "semi diurnal", "semi‑diurnal"):
            with self.subTest(other=other):
                args = copy.deepcopy(self.science)
                rows, spans = args["records"], args["windows"]
                text = "A semidiurnal high tide. Another " + other + " tide."
                rows[2].update(text=text, body_sha256=digest(text))
                for sel in ([[0, len(text)]],
                            [[0, text.index("Another")], [text.rindex("diurnal"), len(text)]]):
                    spans[2] = sel
                    args["source_pin"] = plan_hash(["tides-source-windows-v1", rows, spans])
                    with self.assertRaisesRegex(CoreBlocked, "next_inputs_changed"):
                        z.science(self.prev, **args)

    def test_visible_mixed_case_cycle_labels_can_occupy_different_spans(self):
        args = copy.deepcopy(self.science)
        rows, spans = args["records"], args["windows"]
        text = rows[2]["text"]
        spans[2] = [[0, len("Diurnal")], [text.index("semidiurnal"), len(text)]]
        args["source_pin"] = plan_hash(["tides-source-windows-v1", rows, spans])
        self.assertFalse(z.science(self.prev, **args).executable)

    def test_cinema_cannot_switch_film_or_drop_publisher(self):
        for fault in ("wrong_film", "wrong_year", "no_second", "spoiler", "replaced"):
            change = copy.deepcopy(self.cinema)
            data = change["verified"]
            if fault == "wrong_film":
                data["film"]["qid"] = "Q1"
            elif fault == "wrong_year":
                data["film"]["years"] = [1937, 2025]
            elif fault == "no_second":
                data["records"].pop()
            elif fault == "spoiler":
                data["spoilers"] = True
            else:
                data["records"][2]["url"] = data["records"][1]["url"]
            change["source_pin"] = plan_hash(data)
            with self.assertRaises((CoreBlocked, Blocked)):
                z.cinema(**change)

    def test_estimates_and_stop_despite_complete_synthetic_room(self):
        decision = self.check()
        self.assertEqual(decision.estimates, (D("6.404400"), D("9.568800")))
        self.assertFalse(decision.executable)
        self.assertEqual(decision.reason, "next_owner_authorization_and_atomic_claim_required")

    def test_even_lower_price_requires_reverification(self):
        for updated in (rates("0.000161"), rates(completion="0.000970"), rates(input_cache_write="0.0006")):
            with self.assertRaisesRegex(CoreBlocked, "next_price_changed"):
                self.check(prices=updated)

    def test_individual_quote_caps_and_expensive_cache(self):
        for price in (rates(completion="0.00104"), rates(prompt="0.00024", completion="0.00075"),
                      rates(input_cache_write_1h="0.0002")):
            with self.assertRaisesRegex(CoreBlocked, "next_quote_over_cap"):
                self.check(prices=price, price_pin=digest(price))

    def test_ledger_day_envelope_holds_precision_and_pending_calls(self):
        for bad in (dict(ledger="c"*40), dict(source_revision="c"*40),
                    dict(wallet_day="2026-01-03"), dict(project_room=D("16.999999999999999999")),
                    dict(job_spent=D("4.0000000000000000001")), dict(ledger_held=D("5.0000000001")),
                    dict(unsettled=True), dict(unsettled=None), dict(prices_ms=self.now-30001)):
            with self.assertRaises(CoreBlocked):
                self.check(**bad)

    def test_wallet_and_key_limit_independently_block_even_one_missing_fraction(self):
        ob = self.obs
        low = D("23.9999999999999999999")
        for changed in (replace(ob, wallet=replace(ob.wallet, credits=low), mcp_credits=low),
                        replace(ob, wallet=replace(ob.wallet, key_remaining=low), mcp_remaining=low),
                        replace(ob, rounding_hold=D("0.00000000000001")),
                        replace(ob, wallet=replace(ob.wallet, observed_ms=self.now-30001)),
                        replace(ob, mcp_credits=low), replace(ob, external_hold=D("1"))):
            with self.assertRaises(CoreBlocked):
                self.check(observation=changed)

    def test_expired_future_reused_or_uncertain_never_proceed(self):
        n = self.now
        for window in (None, (n-100, n), (n+1, n+2), (n-3600001, n+2)):
            with self.assertRaisesRegex(CoreBlocked, "next_window_invalid"):
                self.check(window=window)
        for previous in (None, (), (b"",), ("pending",), ("settled",)):
            if previous == ():
                self.assertFalse(self.check(previous_claims=previous).executable)
            else:
                with self.assertRaisesRegex(CoreBlocked, "next_claim_exists_or_unknown"):
                    self.check(previous_claims=previous)

    def test_article_order_and_request_digest_not_swappable(self):
        a,b = self.pair
        for changed in ((b,a), (a,), (a,a), (a,replace(b,suffix="draft-length-retry")),
                        (replace(a,request_sha=digest("replacement")),b), (a,replace(b,cap_kop=1001))):
            with self.assertRaises(CoreBlocked):
                z.dry_check(changed, **self.opts)

class ClosedArchive(TestCase):
    def test_exact_three_receipts_one_snapshot_no_reopening(self):
        from tests.test_editorial_zen_pair_draft_preflight import DraftPreflightTest
        from src.editorial_zen_cloud import blob_sha
        from src.editorial_routerai_receipts import reply_proof
        from src.editorial_routerai_two_articles import chat_payload
        f = DraftPreflightTest()
        f.setUp()
        before = dict(f.store.data)
        article = f.job + "/cinema/1"
        op, model, prompt = article + "/plan", f.models["plan"], "Synthetic cinema"
        body = {"model": model, **chat_payload(prompt, 2000, "off")}
        sha = digest(json_bytes({"path": "/chat/completions", "body": body}))
        saved = movie()["saved_plan"]
        output = z.decode_evidence(saved)["output"]
        answer = {"usage": {"cost": "0.001"},
                  "choices": [{"finish_reason": "stop", "message": {"content": output}}]}
        identifier = "rai-synthetic-movie"
        records = {"plan.json": json_bytes({"fingerprint": sha, "answer": answer,
                                              **reply_proof(op, model, sha, answer, identifier)}),
                   "plan.generation.json": json_bytes({"schema": "zen-core/provider-generation-v1",
                                                       "operation": op, "model": model, "fingerprint": sha,
                                                       "generationId": identifier})}
        def verify(c):
            with c.db:
                c.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)",
                             (op, c.day(), article, "plan", "new_article", None, "0.001", "0", "0.001"))
            c.stage_result(article, "plan", {"status": "blocked", "reason": "movie_original_title_conflict"})
            raw = c.db.serialize()
            opts = dict(ledger=blob_sha(raw), movie_requests=records, saved_movie=saved,
                        movie_scope=f.args["approval"], plan_prompt=prompt, science_args=f.args)
            subject = z.archived(c, f.job, **opts)
            self.assertEqual(subject.spent, D("0.003"))
            self.assertEqual(subject.plan_sha, digest(output))
            self.assertFalse(subject.executable)
            self.assertEqual(len(subject.archived_evidence_sha), 64)
            # Even a self-consistent re-encoded receipt must not overwrite
            # the evidence pin. A reused generation ID is never valid.
            padded = {**records, "plan.json": records["plan.json"] + b" "}
            changed = z.archived(c, f.job, **{**opts, "movie_requests": padded})
            self.assertNotEqual(changed.archived_evidence_sha, subject.archived_evidence_sha)
            duplicate = z.decode_evidence(f.args["requests"]["plan.generation.json"])["generationId"]
            copied = {"plan.json": json_bytes({"fingerprint": sha, "answer": answer,
                                                **reply_proof(op, model, sha, answer, duplicate)}),
                      "plan.generation.json": json_bytes({**z.decode_evidence(records["plan.generation.json"]),
                                                          "generationId": duplicate})}
            with self.assertRaises(CoreBlocked):
                z.archived(c, f.job, **{**opts, "movie_requests": copied})
            for wrong in (dict(ledger="0"*40), dict(movie_scope=b"changed"), dict(plan_prompt=prompt+"!"),
                          dict(saved_movie=b"{}"), dict(movie_requests={"plan.json": records["plan.json"]}),
                          dict(movie_requests={**records, "draft.generation.json": b"{}"})):
                with self.assertRaises(CoreBlocked):
                    z.archived(c, f.job, **{**opts, **wrong})
            self.assertEqual(c.db.serialize(), raw)
            with c.db:
                c.db.execute("UPDATE spend SET main='0.002', actual='0.002' WHERE id=?", (op,))
            with self.assertRaises(CoreBlocked):
                z.archived(c, f.job, **{**opts, "ledger": blob_sha(c.db.serialize())})
        f.cloud.access(verify)
        self.assertEqual(f.store.data, before)
