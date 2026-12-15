"""Synthetic real-executor batches. No workflow, network, secret or model."""
from contextlib import ExitStack
from dataclasses import replace
from decimal import Decimal
import json
import os
from threading import Barrier, Lock, get_ident
import time
import unittest
from unittest.mock import patch

from src.editorial_memory import digest
from src.editorial_zen_cloud import CloudCore, STATE
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_parallel import Approval, Grant, Headroom, plan_hash, run_private_batch


class ParallelRegression(unittest.TestCase):
    def test_private_batch_uses_the_isolated_real_pipeline(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "private-batch"), "private batch verified")

    def test_rehearsal_accepts_no_external_order_or_keys_and_returns_counts_only(self):
        from pathlib import Path
        import subprocess
        import sys
        import tempfile
        from scripts.zen_private_batch_offline import BLOCKED, EXPECTED

        main = Path(__file__).resolve().parents[1] / "scripts/zen_private_batch_offline.py"
        with tempfile.TemporaryDirectory() as work:
            env = dict(HOME=work, USERPROFILE=work, TMPDIR=work, TEMP=work, TMP=work)
            if os.name == "nt":
                env["SystemRoot"] = os.environ["SystemRoot"]
            isolated = ["-I", "-B"]
            for opts, flags, extra in (
                    (["-B"], [], {}), (isolated + ["-O"], [], {}), (isolated, ["--live"], {}),
                    (isolated, [], {"ROUTERAI_API_KEY": "forbidden"}),
                    (isolated, [], {"GITHUB_TOKEN": "forbidden"}),
                    (isolated, [], {"ZEN_CORE_PRODUCTION_ENABLED": "true"}), (isolated, [], {})):
                r = subprocess.run([sys.executable, *opts, str(main), *flags], env={**env, **extra},
                                   cwd=work, capture_output=True, timeout=175)
                authorized = opts == isolated and not flags and not extra
                self.assertEqual(r.returncode, 0 if authorized else 1)
                self.assertEqual(r.stderr, b"")
                self.assertEqual(json.loads(r.stdout), EXPECTED if authorized else BLOCKED)
            self.assertFalse(os.listdir(work))


def now():
    return int(time.time() * 1000)


def fixture_steps(article):
    steps = {"plan", "draft", "edit", "editorial_and_image_plan", "article_visual_review"}
    steps.update(f"image-{i:02d}-attempt-1-qas" for i in range(7))
    if "/legends/" in article:
        steps.update(f"image-{i:02d}-attempt-1" for i in range(7))
    return frozenset(steps)


def approve(cloud, articles):
    def grant(c, article):
        return Grant(article, plan_hash(c.article_work(article)[0]), fixture_steps(article))

    return cloud.access(lambda c: Approval(c.day(), Decimal("25"), tuple(grant(c, a) for a in articles)))


class Provider:
    def __init__(self, fixture, scope, channels):
        self.fixture, self.scope, self.channels = fixture, scope, channels
        self.lock = Lock()
        self.readers, self.claims, self.closed = set(), [], []
        self.barrier = Barrier(len(scope.grants), timeout=15)
        self.current = self.truncate = self.failure = None
        self.headroom = self.calls = 0

    def account(self, action, job=None, operation=None, outcome=None):
        with self.lock:
            if action == "status":
                assert self.current is None
                return {"schema": "zen-core/account-status-v1", "observedAt": now(),
                        "production": None, "chat": None, "claudyEditorial": None,
                        "productionLanes": dict.fromkeys(self.channels), "executionEnabled": True}
            assert operation.startswith(job + "/")
            row = self.fixture.cloud.access(lambda c: c.checked_spend(operation))
            assert row and Decimal(row["reserve"]) == 0
            if action == "claim":
                assert self.current is None and operation not in self.claims and row["actual"] is None
                self.current = operation
                self.claims.append(operation)
                return {"schema": "zen-core/account-v1", "claimed": True}
            assert action == "close" and self.current == operation and outcome == "settled"
            assert Decimal(row["actual"]) == Decimal("0.0001")
            self.current = None
            self.closed.append(operation)
            return {"closed": True}

    def funds(self, token):
        self.headroom += 1
        assert token == "fixture"
        remaining = Decimal("0" if self.failure == "post_claim" and self.current else "500")
        return Headroom(self.scope.day, now(), Decimal("300"), Decimal("500"), remaining)

    def transport(self, path, token, body=None, **options):
        if body is None:
            assert path == "/models" or path.endswith("/endpoints")
            if path == "/models" and self.barrier:
                with self.lock:
                    fresh = get_ident() not in self.readers
                    self.readers.add(get_ident())
                if fresh:
                    self.barrier.wait()
            return self.fixture.transport(path, token, body, **options)
        channel, step = self.fixture.operation.get()
        assert self.current and self.current.endswith(f"/{channel}/1/{step}")
        self.calls += 1
        if self.failure == "rate":
            raise CoreBlocked("routerai_http_429")
        if self.failure == "unknown":
            raise CoreBlocked("provider_usage_unavailable")
        options["on_generation_id"]("rai-" + digest(self.current)[:20])
        answer = self.fixture.transport(path, token, body, **options)
        if (channel, step) == self.truncate:
            answer["choices"][0].update(finish_reason="length", message={"content": '{"passed":'})
        return answer

    def run(self, **overrides):
        args = dict(account=self.account, guard=lambda *_: 0, transport=self.transport, funds=self.funds)
        return run_private_batch(self.fixture.cloud, "fixture", self.scope, **{**args, **overrides})


def snapshots(stack, fixture):
    # List a snapshot even while another lane adds a checkpoint.
    def listing(name, *, require_complete=False):
        assert require_complete
        return [p for p in fixture.store.data.copy() if p.startswith(name) and "/" not in p[len(name):]]
    stack.enter_context(patch.object(fixture.store, "list", side_effect=listing))


def synthetic_setup(Fixture, Store, job, channels, scenario):
    """The only grant accepted here is this committed synthetic fixture."""
    from datetime import datetime, timezone
    from tests.test_editorial_zen_executor import Store as Memory

    assert Store is Memory and job == "agent:01010101-1212-4242-a232-900090009000"
    assert channels == ("cinema", "science", "legends")
    fixed_time = datetime(2026, 1, 14, 12, tzinfo=timezone.utc)
    # This pin was computed on the reviewed fixture, never on an incoming job.
    pin = "fdc3d70e7a2db59bda71c76c32f2afa01fd0086382db576f60f22fa569a4a0e1"
    review = "article_visual_review-length-retry"
    articles = {ch: f"{job}/{ch}/1" for ch in channels}
    scope = Approval("2026-01-14", Decimal("25"), tuple(
        Grant(a, pin, fixture_steps(a) | ({review} if ch == "legends" else set()))
        for ch, a in articles.items()))

    class MemoryOnly(CloudCore):
        def access(self, operation, **options):
            assert type(self.store) is Memory
            def fixture_only(c):
                assert all(c.policy[k] is False for k in ("execution_enabled", "publication_enabled", "rss_enabled"))
                # Simulate an authorized local worker without setting a live
                # environment flag or changing the file or persisted settings.
                c.policy = {**c.policy, "execution_enabled": True}
                return operation(c)
            return super().access(fixture_only, **options)

    with ExitStack() as stack:
        stack.enter_context(patch("time.time", return_value=fixed_time.timestamp()))
        f = Fixture()
        assert type(f.store) is Memory
        f.cloud = MemoryOnly(f.store, clock=lambda: fixed_time)
        f.bad_score = False
        f.install(stack)
        snapshots(stack, f)
        return scenario(f, stack, scope, articles, review)


def rehearse(Fixture, Store, job, channels):
    def scenario(f, stack, scope, articles, review):
        provider = Provider(f, scope, channels)
        provider.truncate = ("legends", "article_visual_review")
        f.replies[review] = {"passed": True, "issues": [], "best_cover_slot": 0}
        target = dict.fromkeys(articles.values(), "sealed")
        assert provider.run() == target
        assert provider.current is None and provider.claims == provider.closed
        assert len(provider.claims) == provider.calls and set(provider.claims) == {
            g.article + "/" + step for g in scope.grants for step in g.steps}
        assert not any("/delivery/" in name or "telegram" in name for name in f.store.data)
        frozen, count = dict(f.store.data), provider.calls
        provider.barrier = None
        assert provider.run() == target and frozen == f.store.data
        manifests = {ch: json.loads(f.store.data["private-batches/" + digest(a) + "/manifest.json"])
                     for ch, a in articles.items()}
        return {"schema": "zen-core/private-rehearsal-v1", "synthetic": True,
                "sealed": {ch: m["images"] for ch, m in manifests.items()},
                "publicationAuthorized": any(m["publication_authorized"] for m in manifests.values()),
                "parallelReaders": len(provider.readers), "simulatedCharges": count,
                "authorizedReviewRetries": provider.closed.count(articles["legends"] + "/" + review),
                "newCallsOnResume": provider.calls - count}

    return synthetic_setup(Fixture, Store, job, channels, scenario)


def verify_saved_stop(Fixture, job, channels):
    """Real executor, synthetic common balance; force the stopped lane to run last on replay."""
    from threading import Event
    from src.editorial_zen_parallel import _Lane
    from tests.test_editorial_zen_executor import Store

    def scenario(f, stack, scope, articles, review):
        provider = Provider(f, scope, channels)
        provider.barrier = None
        stopped, neighbour = articles[channel], articles[other]
        run = _Lane.run

        def first(lane):
            if lane.grant.article != stopped:
                assert lane.batch.stop.wait(10)
            return run(lane)

        def empty(key):
            return replace(provider.funds(key), key_remaining=Decimal(0))

        with patch.object(_Lane, "run", first):
            outcome = provider.run(funds=empty)
        reason = "routerai_balance_insufficient"
        assert outcome[stopped] == "shared_stop:" + reason
        assert not provider.claims and not provider.calls and not f.sent
        saved = f.cloud.access(lambda c: c.check_stage(stopped, "plan"))
        assert json.loads(saved["plan"])["reason"] == reason
        frozen, quotes = dict(f.store.data), provider.headroom

        # On an unsafe replay the neighbour completes its first paid operation
        # while the original blocker has not yet been read by its worker.
        closed = Event()

        def last(lane):
            if lane.grant.article == stopped:
                assert closed.wait(10)
            elif lane.grant.article != neighbour:
                assert lane.batch.stop.wait(10)
            return run(lane)

        def account(action, *args):
            row = provider.account(action, *args)
            if action == "close":
                closed.set()
            return row

        with patch.object(_Lane, "run", last):
            replay = provider.run(account=account)
        assert not provider.calls and not provider.claims and not f.sent, (channel, provider.claims)
        assert replay == outcome and frozen == f.store.data and quotes == provider.headroom

    for index, channel in enumerate(channels):
        other = channels[(index + 1) % len(channels)]
        synthetic_setup(Fixture, Store, job, channels, scenario)

    def changing(f, stack, scope, articles, review):
        # A concurrent worker commits a stop after our admission snapshot.
        # Either it wins the reservation CAS, or our claim already exists.
        provider = Provider(f, scope, channels)
        provider.barrier = None
        stopped, payer = articles["cinema"], articles["science"]
        run, write = _Lane.run, f.store.write
        injected = False

        def stop():
            nonlocal injected
            injected = True

            def restore(c):
                c.stage_result(stopped, "plan", {"status": "blocked", "reason": reason})
                if reason == "movie_original_title_conflict":
                    # Even a plausible settled row cannot replace a receipt
                    # we never saw at admission or closed in this batch.
                    with c.db:
                        c.db.execute("INSERT INTO spend VALUES (?,?,?,'plan','new_article',NULL,'1','0','1')",
                                     (stopped + "/plan", c.day(), stopped))
            f.cloud.access(restore, change=True)

        def compete(path, raw, previous):
            if cut == "reserve" and path == STATE and not injected:
                stop()  # a new revision before compare-and-swap on our proposed reservation
            return write(path, raw, previous)

        def quote(key):
            if cut == "claim" and provider.current and not injected:
                stop()
            return provider.funds(key)

        def order(lane):
            if lane.grant.article != payer:
                assert lane.batch.stop.wait(10)
            return run(lane)

        with patch.object(f.store, "write", compete), patch.object(_Lane, "run", order):
            result = provider.run(funds=quote)
        assert injected and all(v.startswith("shared_stop:") for v in result.values())
        assert not provider.calls and not provider.closed and not f.sent
        pending = f.cloud.access(lambda c: list(map(tuple, c.db.execute("SELECT id,actual FROM spend"))))
        if reason == "movie_original_title_conflict":
            pending.remove((stopped + "/plan", "1"))
        frozen = dict(f.store.data)
        if cut == "claim":
            assert provider.claims == [payer + "/plan"] and provider.current == provider.claims[0]
            assert pending == [(provider.current, None)]
            with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_unsettled"):
                provider.run()
        else:
            assert not provider.claims and not pending
            if reason == "movie_original_title_conflict":
                with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_receipt_missing"):
                    provider.run()
            else:
                assert provider.run()[stopped] == "shared_stop:" + reason
        assert frozen == f.store.data and not provider.calls

    for reason in ("provider_usage_unavailable", "movie_original_title_conflict"):
        for cut in ("reserve", "claim"):
            synthetic_setup(Fixture, Store, job, channels, changing)

    def last_control_check(f, stack, scope, articles, review):
        from time import time
        from unittest.mock import Mock
        from src.editorial_zen_parallel import _Batch

        p = Provider(f, scope, channels)
        p.barrier = None
        payer, sibling = articles["legends"], articles["science"]
        check, run, read = _Lane.guard, _Lane.run, f.store.read
        changed, quoted = [], []
        sending_batch = None
        final_reads = 0
        check_send = _Batch.check_send

        def send_fence(batch, lane):
            nonlocal sending_batch
            sending_batch = batch
            try:
                return check_send(batch, lane)
            finally:
                sending_batch = None

        def only_payer(lane):
            return run(lane) if lane.grant.article == payer else "paused"

        def reads(path):
            nonlocal final_reads
            if sending_batch is not None and path == STATE:
                final_reads += 1
                if case == "ages_during_read":
                    clock.return_value += .010
                if case == "stop_during_read":
                    sending_batch.stop.set()
            return read(path)

        def funds(key):
            quoted.append(p.current)
            quote = p.funds(key)
            return replace(quote, observed_ms=quote.observed_ms - 29995) if case == "ages_during_read" else quote

        def after_claimed_quote(lane, job, mode):
            if lane.grant.article == payer and lane.armed and not lane.sent and not changed:
                def alter(c):
                    if case == "saved_stop":
                        c.stage_result(sibling, "plan", {"status": "blocked", "reason": "provider_usage_unavailable"})
                    elif case == "broken_billing_link":
                        with c.db:
                            c.db.execute("INSERT INTO bounded_uncertain_charges VALUES (?,?,?)",
                                         ("prior", "a" * 64, "1"))

                if case in ("saved_stop", "broken_billing_link"):
                    f.cloud.access(alter, change=True)
                changed.append(case)
            return check(lane, job, mode)

        def wire(path, key, payload=None, **options):
            if payload is not None:
                p.calls += 1
                raise TimeoutError("synthetic acknowledgement lost")
            return p.transport(path, key, payload, **options)

        clock = Mock(return_value=time())
        with patch.object(f.store, "read", reads), patch.object(_Lane, "run", only_payer),                 patch.object(_Lane, "guard", after_claimed_quote), patch("time.time", clock),                 patch.object(_Batch, "check_send", send_fence):
            outcome = p.run(funds=funds, transport=wire)
        assert outcome[payer].startswith("shared_stop:")
        assert changed == [case] and quoted == [None, payer + "/plan"] and p.headroom == 2
        assert p.calls == int(case == "intact") and final_reads == 1
        if case == "ages_during_read":
            assert outcome[payer] == "shared_stop:batch_headroom_unverified"
        assert p.claims == [payer + "/plan"] and not p.closed and not f.sent and p.current == p.claims[0]
        saved = f.cloud.access(lambda c: c.checked_spend(p.current))
        assert saved["actual"] is None

    for case in ("saved_stop", "broken_billing_link", "ages_during_read", "stop_during_read", "intact"):
        synthetic_setup(Fixture, Store, job, channels, last_control_check)

    def restored_title(f, stack, scope, articles, review):
        from src import editorial_routerai_two_articles as pipeline

        cinema, science = articles["cinema"], articles["science"]
        reason = held_reason
        run = _Lane.run

        def mismatch(proposal, registry, **kwargs):
            return f.film({**proposal, "original_title": "An unrelated original"}, registry, **kwargs)

        def one(lane):
            return run(lane) if lane.grant.article == active else "paused"

        # Start from an authentic paid local hold and two untouched siblings.
        active = cinema
        first = Provider(f, scope, channels)
        first.barrier = None
        from datetime import timedelta
        from src import editorial_review
        from src.editorial_zen_core import Core
        from tests.test_editorial_three_channels import CINEMA

        stage_result = Core.stage_result

        def staggered_clock(c, article, stage, row):
            if article != cinema or row.get("reason") != reason:
                return stage_result(c, article, stage, row)
            now = c.clock()
            # Core records blockedAt first, then samples wall time for
            # firstRecordedAt and recordedAt. A millisecond may elapse.
            with patch.object(c, "clock", side_effect=[now, now + timedelta(milliseconds=1)]):
                return stage_result(c, article, stage, row)

        def bad_source(url, *args, **kwargs):
            raw = f.source(url, *args, **kwargs)
            return raw.replace(b"Test fixture Alpha", b"Test fixture Alpha (2001)") if url == CINEMA[1] else raw

        failure = (patch.object(pipeline, "film_evidence", side_effect=mismatch) if reason.startswith("movie_")
                   else patch.object(editorial_review, "request", side_effect=bad_source))
        with patch.object(_Lane, "run", one), failure, patch.object(Core, "stage_result", staggered_clock):
            assert first.run()[cinema] == reason and first.claims == first.closed == [cinema + "/plan"]
        saved = f.cloud.access(lambda c: json.loads(c.check_stage(cinema, "plan")["plan"]))
        assert saved["blockedAt"] + 1 == saved["firstRecordedAt"] == saved["recordedAt"]
        sent = set(f.sent)
        active = science
        for sql in ("DELETE FROM stages WHERE article=?",
                    "UPDATE stages SET result=json_set(result,'$.reason','cinema_review_excerpt_duplicate') "
                    "WHERE article=?",
                    "UPDATE spend SET main='0.025',actual='0.025' WHERE article=?"):
            for claimed in (False, True):
                with patch.dict(f.store.data), patch.object(_Lane, "run", one):
                    provider = Provider(f, scope, channels)
                    provider.barrier = None
                    injected = False

                    def restore(c):
                        with c.db:
                            c.db.execute(sql, (cinema,))

                    def funds(token):
                        nonlocal injected
                        if not injected and bool(provider.current) == claimed:
                            injected = True
                            f.cloud.access(restore, change=True)
                        return provider.funds(token)

                    assert provider.run(funds=funds)[science].startswith("shared_stop:")
                    assert injected and not provider.calls and not provider.closed and f.sent == sent
                    assert provider.claims == ([science + "/plan"] if claimed else [])
                    pending = f.cloud.access(lambda c: c.checked_spend(science + "/plan"))
                    if claimed:
                        assert pending["actual"] is None and provider.current == science + "/plan"
                    else:
                        assert pending is None and provider.current is None

        # The checkpoint pins only the rejected plan, not the entire journal.
        # Both valid siblings can still advance through their ordinary stages.
        resumed = Provider(f, scope, channels)
        resumed.barrier = None
        expected = {a: reason if a == cinema else "sealed" for a in articles.values()}
        assert resumed.run() == expected and resumed.claims == resumed.closed and resumed.calls == 31
        assert cinema + "/plan" not in resumed.claims

    for held_reason in ("movie_original_title_conflict", "cinema_review_title_outside_excerpt"):
        synthetic_setup(Fixture, Store, job, channels, restored_title)

    def publishing_source_hold(f, stack, scope, articles, review):
        from src import editorial_review
        from src.editorial_zen_parallel import _Batch
        from tests.test_editorial_three_channels import SCIENCE

        science, legends = articles["science"], articles["legends"]
        p = Provider(f, scope, channels)
        p.barrier = None
        ready, opened, observed, finished = (Event() for _ in range(4))
        scan, publish, run = _Batch.recovery_stops, _Lane.verify_source_hold, _Lane.run

        def local_failure(url, *args, **kwargs):
            if url == SCIENCE[1]:
                assert opened.wait(10)
                return f.source(SCIENCE[0])
            return f.source(url, *args, **kwargs)

        def publish_hold(lane, *args):
            observed.set()
            return publish(lane, *args)

        def account(action, *args):
            row = p.account(action, *args)
            if action == "close" and args[1] == science + "/plan":
                ready.set()
            return row

        def scan_once(batch, c, *, preflight=False):
            if not preflight and not opened.is_set() and ready.is_set():
                opened.set()
                assert observed.wait(10)
                # The producer has a real hold, but cannot publish its pin
                # while a sibling is still inside this payer snapshot.
                assert not finished.wait(.15)
                assert science not in batch.saved_source_holds
            return scan(batch, c, preflight=preflight)

        def readers(lane):
            if lane.grant.article == articles["cinema"]:
                return "paused"
            if lane.grant.article == legends:
                assert ready.wait(10)
            result = run(lane)
            if lane.grant.article == science:
                finished.set()
            return result

        with patch.object(editorial_review, "request", side_effect=local_failure),                 patch.object(_Lane, "verify_source_hold", publish_hold), patch.object(_Lane, "run", readers),                 patch.object(_Batch, "recovery_stops", scan_once):
            result = p.run(account=account)
        assert observed.is_set() and finished.is_set()
        assert result[science] == "science_distinct_sources_unconfirmed" and result[legends] == "sealed"
        assert p.calls == 20 and p.claims == p.closed

    synthetic_setup(Fixture, Store, job, channels, publishing_source_hold)

    def retry(f, stack, scope, articles, review):
        # A due, bounded storage retry stays eligible. The preflight scan
        # itself must not consume one of the dispatcher's retry attempts.
        from datetime import timedelta
        scope = replace(scope, grants=(scope.grants[0],))
        key, reason = scope.grants[0].article, "cloud_storage_rate_limited"
        provider = Provider(f, scope, channels)
        instant = f.cloud.clock()
        with patch.object(f.cloud, "clock", return_value=instant - timedelta(milliseconds=elapsed)):
            f.cloud.access(lambda c: c.stage_result(key, "plan", {"status": "blocked", "reason": reason}),
                           change=True)
        frozen = dict(f.store.data)
        result = provider.run()
        count = f.cloud.access(lambda c: c.db.execute("SELECT count FROM recovery_attempts").fetchall())
        if elapsed < COOLDOWN_MS:
            assert result == {key: "shared_stop:" + reason} and not count and not provider.calls
        else:
            assert result == {key: "sealed"} and list(map(tuple, count)) == [(1,)]
            assert provider.claims == provider.closed and provider.calls == len(scope.grants[0].steps)
            frozen = dict(f.store.data)
        assert provider.run() == result and frozen == f.store.data

    from src.editorial_zen_recovery import COOLDOWN_MS
    for elapsed in (COOLDOWN_MS - 1, COOLDOWN_MS):
        synthetic_setup(Fixture, Store, job, channels, retry)


def verify_source_holds(Fixture, Store, job, channels):
    from src import editorial_cinema_sources, editorial_review, editorial_routerai_two_articles as pipeline
    from src.editorial_http import Blocked
    from src.editorial_zen_executor import Session
    from src.editorial_zen_parallel import _Lane
    from tests.test_editorial_cinema_sources import ONE, film, private_entry
    from tests.test_editorial_three_channels import CINEMA, SCIENCE

    def scenario(f, stack, scope, articles, review):
        target = articles[channel]
        p = Provider(f, scope, channels)
        p.barrier = None
        before = _Lane.run
        reason = "cinema_review_title_outside_excerpt" if channel == "cinema" else "science_distinct_sources_unconfirmed"
        replacement = {}
        original = Session.cinema_correction_options
        original_evidence = Session.cinema_evidence

        def already_used(c):
            prior = "fixture-other"
            c.submit({"id": prior, "mode": "autonomous", "plan": {
                "items": [{"channel": "cinema", "count": 1}], "day": None, "instructions": ""}})
            c.register_title(prior + "/cinema/1", "cinema", f"{ONE['original_title']} ({ONE['year']})")

        def duplicate(session, item, options):
            session.core.access(already_used, change=True)
            return original(session, item, options)

        def sources(plan, registry, **kwargs):
            if plan["qid"] == ONE["qid"]:
                return f.film(plan, registry, **kwargs)
            if plan["qid"] == replacement["film-plan-correction"]["qid"]:
                raise Blocked("cinema_review_source_depth_missing")
            proof = replacement["film-source-plan-correction"]
            return {"film": {**proof, "years": [proof["year"]]}, "format": "review", "spoilers": False,
                    "records": [{"url": "https://www.wikidata.org/wiki/" + proof["qid"],
                                 "status": "accessible", "text": "Synthetic identity"},
                                {"url": CINEMA[0], "status": "accessible", "text": "Synthetic source"}]}

        def reject_final_source(session, plan, registry, verify):
            if plan["qid"] == replacement["film-source-plan-correction"]["qid"]:
                raise Blocked(reason)  # same local result after real correction and retry accounting
            return original_evidence(session, plan, registry, verify)

        if channel == "cinema":
            # Use two old synthetic films so there is no live release or
            # discovery lookup even if other fixtures change.
            catalogue = json.loads(f.store.data["sources/cinema-library.json"])
            for index, step in enumerate(("film-plan-correction", "film-source-plan-correction"), 2):
                item = film(f"Q6000000{index}", f"Synthetic fixture {index}", 2024)
                row, files = private_entry(item)
                catalogue[item["qid"]] = row
                f.store.data.update(files)
                replacement[step] = {**item, "film_title": item["title"], "format": "review",
                                     "spoilers": False, "assignment": "Synthetic fixture", "sources": CINEMA}
                f.replies[step] = f.replies[step + "-length-retry"] = replacement[step]
            f.store.data["sources/cinema-library.json"] = json.dumps(catalogue).encode()
            stack.enter_context(patch.object(editorial_cinema_sources, "supplement", return_value=None))
            stack.enter_context(patch.object(pipeline, "film_evidence", side_effect=sources))
            stack.enter_context(patch.object(Session, "cinema_correction_options", new=duplicate))
            stack.enter_context(patch.object(Session, "cinema_evidence", new=reject_final_source))
            f.replies["plan-length-retry"] = {"title": "Synthetic fixture", "assignment": "Synthetic fixture",
                                              "source_topic": ONE["title"], "sources": CINEMA}
        else:
            from tests.test_editorial_three_channels import TITLES
            f.replies["plan-length-retry"] = {"title": TITLES["science"], "source_topic": TITLES["science"],
                                              "assignment": "Synthetic fixture"}
            stack.enter_context(patch.object(editorial_review, "request", side_effect=lambda url, *a, **k:
                                             f.source(SCIENCE[0] if url == SCIENCE[1] else url, *a, **k)))

        bases = ["plan", *replacement]
        chain = [op for base in bases for op in (base, base + "-length-retry")]
        scope = replace(scope, grants=tuple(replace(g, steps=g.steps | set(chain))
                                           if g.article == target else g for g in scope.grants))
        p.scope = scope
        active = target

        def one(lane):
            return before(lane) if lane.grant.article == active else "paused"

        def wire(path, token, body=None, **options):
            answer = p.transport(path, token, body, **options)
            if body is not None and f.operation.get()[1] in bases:
                answer["choices"][0]["finish_reason"] = "length"
            return answer

        with patch.object(_Lane, "run", one):
            assert p.run(transport=wire)[target] == reason
        assert p.claims == p.closed == [target + "/" + step for step in chain] and p.calls == len(chain)
        known = set(f.sent)
        active = articles["legends"]

        with patch.object(_Lane, "run", one):
            history = f.store.data.copy()
            folder = "articles/" + digest(target) + "/requests/"
            for step in chain:
                with patch.dict(f.store.data):
                    def forget(c):
                        with c.db:
                            c.db.execute("DELETE FROM spend WHERE id=?", (target + "/" + step,))

                    f.cloud.access(forget, change=True)
                    del f.store.data[folder + step + ".json"]
                    del f.store.data[folder + step + ".generation.json"]
                    damaged = f.store.data.copy()
                    resumed = Provider(f, scope, channels)
                    resumed.barrier = None
                    with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_recovery_required"):
                        resumed.run()
                    assert not resumed.calls and not resumed.claims and not resumed.closed
                    assert f.store.data == damaged and f.sent == known
            assert history == f.store.data
            # The intact terminal response after a length retry must not be
            # mistaken for an uncertain plan or force a new plan/model call.
            resumed = Provider(f, scope, channels)
            resumed.barrier = None
            assert resumed.run()[active] == "sealed" and resumed.calls == 19
            assert resumed.claims == resumed.closed and all(op.startswith(active + "/") for op in resumed.claims)
            active = target
            frozen = f.store.data.copy()
            assert resumed.run()[target] == reason and resumed.calls == 19 and f.store.data == frozen

    for channel in ("science", "cinema"):
        synthetic_setup(Fixture, Store, job, channels, scenario)


def verify_batches(Fixture, job, channels):
    from tests.test_editorial_zen_executor import Store
    verify_saved_stop(Fixture, job, channels)
    verify_source_holds(Fixture, Store, job, channels)
    articles = {ch: f"{job}/{ch}/1" for ch in channels}

    def setup(stack):
        f = Fixture()
        f.bad_score = False
        f.install(stack)
        snapshots(stack, f)
        stack.enter_context(patch.dict(os.environ, ZEN_CORE_PRODUCTION_ENABLED="true"))
        return f, Provider(f, approve(f.cloud, articles.values()), channels)

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected external action")

    # A fresh host must see a damaged financial history before model discovery,
    # account claims, approval pins or a first paid operation in ANY channel.
    with ExitStack() as stack:
        from src.editorial_zen_executor import execute
        f, p = setup(stack)

        def lost(c):
            with c.db:
                c.db.execute("INSERT INTO reconciliations VALUES (?,?)", ("earlier", "a" * 64))

        f.cloud.access(lost, change=True)
        frozen = f.store.data.copy()
        for a in articles.values():
            with unittest.TestCase().assertRaisesRegex(CoreBlocked, "ledger_billing_history_incomplete"):
                execute(CloudCore(f.store), a, "fixture", target="plan", guard=lambda *_: 0,
                        account=forbidden, transport=forbidden, balance=forbidden, claudy=False)
        with unittest.TestCase().assertRaisesRegex(CoreBlocked, "ledger_billing_history_incomplete"):
            p.run(account=forbidden, transport=forbidden, funds=forbidden)
        assert f.store.data == frozen and not p.claims and not p.calls and not f.sent

    with ExitStack() as stack:
        f, p = setup(stack)
        p.truncate = ("legends", "article_visual_review")
        result = p.run()
        assert result == {a: ("batch_step_not_approved" if ch == "legends" else "sealed")
                          for ch, a in articles.items()}, (result, p.claims)
        assert len(p.readers) == 3 and p.claims == p.closed and len(p.claims) == p.calls == 43
        assert all(not key.endswith("-length-retry") for key in p.claims)
        assert not any("/delivery/" in key or "telegram" in key for key in f.store.data)
        for ch, a in articles.items():
            prefix, root = "articles/" + digest(a) + "/", "private-batches/" + digest(a) + "/"
            if ch == "legends":
                assert root + "article.docx" not in f.store.data
                assert all(prefix + f"accepted/{i}.json" in f.store.data for i in range(7))
                assert f.cloud.access(lambda c: c.article_work(a)[1]) == "qa"
                continue
            # Test-only view for the existing cross-format verifier. Do not
            # write the working package into any production delivery path.
            copy = dict(f.store.data)
            copy.update({prefix + "delivery/" + k[len(root):]: v for k, v in f.store.data.items()
                         if k.startswith(root) and not k.endswith(".sha256")})
            with patch.object(f.store, "data", copy):
                assert len(f.verify(ch)) == 7
        before = f.store.data.copy(), list(p.claims), p.headroom
        p.barrier = None
        assert p.run() == result
        assert before == (f.store.data, p.claims, p.headroom)
        # An owner handoff or a second process cannot silently widen the
        # original scope, nor mistake a changed receipt for a verified replay.
        with patch.object(p, "scope", replace(p.scope, cap=Decimal("26"))):
            with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_approval_changed"):
                p.run()
        root = "private-batches/" + digest(articles["science"]) + "/"
        for name, changes in (
                ("manifest.json", {"title_sha256": "0" * 64}),
                ("manifest.json", {"editorial_attempts": True}),
                ("manifest.json", {"chars_without_spaces": 0}),
                ("rss-article.json", {"publication_authorized": 0})):
            changed = {**json.loads(f.store.data[root + name]), **changes}
            with patch.dict(f.store.data, {root + name: json.dumps(changed).encode()}):
                assert p.run()[articles["science"]] == "shared_stop:unverified"
            assert before == (f.store.data, p.claims, p.headroom)
        original = f.store.data[root + "dzen-upload.zip"]
        f.store.data[root + "dzen-upload.zip"] = b"changed"
        assert p.run()[articles["science"]] == "shared_stop:unverified"
        assert f.store.data[root + "dzen-upload.zip"] == b"changed"
        f.store.data[root + "dzen-upload.zip"] = original
        old = next(k for k in f.store.data if k.endswith("/requests/plan.json"))
        cost = json.loads(f.store.data[old])
        cost["answer"]["usage"]["cost"] = "0.9"
        f.store.data[old] = json.dumps(cost).encode()
        with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_receipt_conflict"):
            p.run()
        assert before[1:] == (p.claims, p.headroom)
    with ExitStack() as stack:
        from src.editorial_zen_parallel import _Lane
        f, p = setup(stack)
        retry = "article_visual_review-length-retry"
        selected = next(g for g in p.scope.grants if g.article == articles["legends"])
        p.scope = replace(p.scope, grants=(replace(selected, steps=selected.steps | {retry}),))
        p.truncate, p.barrier = ("legends", "article_visual_review"), None
        f.replies[retry] = {"passed": True, "issues": [], "best_cover_slot": 0}
        start = _Lane.attempt
        def interrupt(lane, *args, **kwargs):
            start(lane, *args, **kwargs)
            raise RuntimeError("interrupt after committed stage")
        with patch.object(_Lane, "attempt", interrupt):
            assert p.run() == {selected.article: "shared_stop:unverified"}
        assert p.calls == 1 and p.claims == [selected.article + "/plan"]
        original = {k: v for k, v in f.store.data.items() if "/requests/" in k}
        assert p.run() == {selected.article: "sealed"}
        assert p.calls == len(p.closed) == 20 and p.claims == p.closed
        assert p.claims[-1] == selected.article + "/" + retry
        assert all(v == f.store.data[k] for k, v in original.items())
    # A verified, article-local source mismatch is neither a shared payer
    # fault nor permission to select a replacement, even after a restart.
    from tests.test_editorial_three_channels import CINEMA, SCIENCE
    from src import editorial_review
    from src import editorial_routerai_two_articles as pipeline
    conflict = "movie_original_title_conflict"
    for channel, reason in (("cinema", conflict), ("cinema", "cinema_review_title_outside_excerpt"),
                            ("science", "science_distinct_sources_unconfirmed"),
                            ("science", "science_primary_sources_unavailable")):
        with ExitStack() as stack:
            f, p = setup(stack)
            pages = []

            def held_source(url, *args, **kwargs):
                pages.append(url)
                raw = f.source(url, *args, **kwargs)
                if channel == "cinema" and url == CINEMA[1]:
                    return raw.replace(b"Test fixture Alpha", b"Test fixture Alpha (2001)")
                if channel == "science" and url == SCIENCE[1]:
                    return b"<html></html>" if reason.endswith("unavailable") else f.source(SCIENCE[0])
                return raw

            if reason == conflict:
                # The catalogue and metadata resolver disagree even though the
                # identifier matches. Exercise the real evidence check.
                def wrong_title(proposal, registry, **kwargs):
                    return f.film({**proposal, "original_title": "An unrelated original"}, registry, **kwargs)
                stack.enter_context(patch.object(pipeline, "film_evidence", side_effect=wrong_title))
            stack.enter_context(patch.object(editorial_review, "request", side_effect=held_source))
            result = p.run()
            key = articles[channel]
            assert result == {a: reason if a == key else "sealed" for a in articles.values()}, result
            assert [op for op in p.claims if op.startswith(key + "/")] == [key + "/plan"]
            assert p.current is None and p.claims == p.closed and p.calls == len(p.claims) == 32
            assert f.cloud.access(lambda c: c.article_work(key)[1]) == "plan"
            assert not any("/delivery/" in name or "telegram" in name for name in f.store.data)
            assert all(("private-batches/" + digest(a) + "/article.docx" in f.store.data) == (a != key)
                       for a in articles.values())
            p.barrier = None
            frozen = dict(f.store.data), list(p.claims), list(pages), p.headroom
            assert p.run() == result
            assert frozen == (f.store.data, p.claims, pages, p.headroom)
            if reason != conflict:
                folder = "articles/" + digest(key) + "/requests/"
                for corruption in ("lost_both", "slot", "reason", "stage", "partial_marker"):
                    with patch.dict(f.store.data):
                        def damage(c):
                            with c.db:
                                if corruption == "lost_both":
                                    c.db.execute("DELETE FROM spend WHERE article=?", (key,))
                                elif corruption == "partial_marker":
                                    c.db.execute("UPDATE stages SET result=json_remove(result,'$.checks') "
                                                 "WHERE article=?", (key,))
                                else:
                                    column, value = {"slot": ("slot", 1), "reason": ("reason", "required_check"),
                                                     "stage": ("stage", "draft")}[corruption]
                                    c.db.execute("UPDATE spend SET " + column + "=? WHERE article=?", (value, key))

                        f.cloud.access(damage, change=True)
                        if corruption == "lost_both":
                            del f.store.data[folder + "plan.json"]
                            del f.store.data[folder + "plan.generation.json"]
                        damaged = f.store.data.copy()
                        with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_recovery_required"):
                            p.run(account=forbidden, guard=forbidden, transport=forbidden, funds=forbidden)
                        assert damaged == f.store.data
                assert frozen == (f.store.data, p.claims, pages, p.headroom)
            if reason == conflict:
                # A stale selector, a missing/changed receipt or an uncertain
                # charge must not downgrade a shared stop to a local skip.
                from src.editorial_zen_parallel import _Batch, _Lane, select_stage
                batch = _Batch(f.cloud, "fixture", p.scope, lambda *_: 0, p.account, p.funds, p.transport)
                lane = _Lane(batch, next(g for g in p.scope.grants if g.article == key))
                lane.revision = 0
                state = f.cloud.access(lambda c: select_stage(c, key))
                receipt = lane.store.prefix + "requests/plan.generation.json"
                def expect_stop():
                    with patch.object(lane, "dispatch", return_value=state):
                        outcome = lane.run()
                        assert outcome in ("shared_stop:unverified", "shared_stop:batch_scope_changed"), outcome
                        assert batch.stop.is_set()
                    batch.stop.clear()
                with patch.dict(f.store.data, {receipt: b"{}"}):
                    expect_stop()

                def change(c):
                    with c.db:
                        c.db.execute(sql, (key,))

                for sql in ("DELETE FROM stages WHERE article=?",
                            "UPDATE stages SET result='{}' WHERE article=?",
                            "UPDATE spend SET actual=NULL WHERE article=?",
                            "DELETE FROM spend WHERE article=?"):
                    with patch.dict(f.store.data):
                        f.cloud.access(change, change=True)
                        expect_stop()
                # Replay may schedule a ready neighbour before the cinema
                # worker. Reject a partial title hold before any callback.
                for sql in ("UPDATE spend SET stage='draft' WHERE article=?",
                            "UPDATE spend SET reason='required_check' WHERE article=?",
                            "UPDATE spend SET slot=1 WHERE article=?",
                            "UPDATE stages SET result=json_remove(result,'$.checks') WHERE article=?",
                            "UPDATE stages SET result=json_set(result,'$.blockedAt',0) WHERE article=?",
                            "UPDATE stages SET result=json_set(result,'$.blockedAt',"
                            "json_extract(result,'$.recordedAt')+1) WHERE article=?",
                            "UPDATE stages SET result=json_set(result,'$.firstRecordedAt',"
                            "json_extract(result,'$.recordedAt')+1) WHERE article=?",
                            "UPDATE stages SET result=json_set(result,'$.stage','draft') WHERE article=?",
                            "INSERT INTO spend SELECT id||'x',day,'other',stage,reason,slot,main,reserve,actual "
                            "FROM spend WHERE article=?",
                            "DELETE FROM spend WHERE article=?"):
                    with patch.dict(f.store.data):
                        f.cloud.access(change, change=True)
                        if sql.startswith("DELETE"):
                            del f.store.data[receipt]
                            del f.store.data[lane.store.prefix + "requests/plan.json"]
                        damaged = f.store.data.copy()
                        with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_recovery_required"):
                            p.run(account=forbidden, guard=forbidden, transport=forbidden, funds=forbidden)
                        assert damaged == f.store.data
                assert frozen == (f.store.data, p.claims, pages, p.headroom)
    with ExitStack() as stack:
        f, p = setup(stack)
        p.scope = replace(p.scope, grants=tuple(g for g in p.scope.grants if g.article == articles["cinema"]))
        p.barrier = None
        # No persisted hold: an identical message from a callback remains global.
        with patch.object(_Lane, "attempt", side_effect=CoreBlocked("cinema_review_title_outside_excerpt")):
            assert p.run() == {articles["cinema"]: "shared_stop:unverified"}
        assert not p.claims and not p.calls
    for failure, stop in (("unknown", "provider_usage_unavailable"), ("rate", "routerai_http_429"),
                          ("post_claim", "batch_budget_exhausted")):
        with ExitStack() as stack:
            f, p = setup(stack)
            p.failure = failure
            result = p.run()
            assert all(v.startswith("shared_stop:") for v in result.values()), result
            assert "shared_stop:" + stop in result.values()
            assert p.current and len(p.claims) == 1 and not p.closed
            assert p.calls == int(failure != "post_claim")
            frozen = dict(f.store.data)
            with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_unsettled"):
                p.run()
            assert f.store.data == frozen and len(p.claims) == 1


class AtomicLimits(unittest.TestCase):
    def setUp(self):
        from src.editorial_zen_core import CONFIG, settings_canonical
        from tests.test_editorial_zen_executor import Store
        env = patch.dict(os.environ, ZEN_CORE_PRODUCTION_ENABLED="true")
        env.start()
        self.addCleanup(env.stop)
        self.store = Store()
        self.cloud = CloudCore(self.store)
        models = json.loads(CONFIG.read_bytes())["future_order_models"]
        reasoning = dict.fromkeys(models, "off")
        job = {"id": "agent:12345678-9000-449a-9000-000000000001", "mode": "autonomous",
               "editorialSettings": {"models": {"value": models, "revision": 1,
                                                "hash": digest(settings_canonical(models, reasoning))},
                                     "reasoning": reasoning},
               "plan": {"day": None, "instructions": "",
                        "items": [{"channel": ch, "count": 1} for ch in ("legends", "science")]}}
        self.cloud.access(lambda c: c.submit(job), change=True)
        self.articles = ("agent:12345678-9000-449a-9000-000000000001/legends/1", "agent:12345678-9000-449a-9000-000000000001/science/1")
        self.scope = replace(approve(self.cloud, self.articles), cap=Decimal("5"))

    def lane(self, index=0):
        from src.editorial_zen_parallel import _Batch, _Lane
        def forbidden(*args):
            raise AssertionError("external action")
        batch = _Batch(CloudCore(self.store), "fixture", self.scope, forbidden, forbidden, forbidden, forbidden)
        lane = _Lane(batch, self.scope.grants[index])
        lane.quote = Headroom(self.scope.day, now(), Decimal("300"), Decimal("100"), Decimal("100"))
        lane.owns_payer = True  # separate local processes contending for one shared ledger
        return lane

    @staticmethod
    def reserve(lane, price=3, hold=0):
        a = lane.grant.article
        return lane.access(lambda c: c.reserve_call(a + "/plan", a, "plan", "new_article",
                                                    price, hold=hold), change=True)

    def test_recovery_only_repeats_known_blockers_without_payment_or_new_stage(self):
        # The earlier scan has no pending claim. Nothing may be sent or settled.
        for reason, detail, expected in (
                ("recovery_review_required", "routerai_balance_insufficient", "shared_stop:routerai_balance_insufficient"),
                ("recovery_review_required", "routerai_http_429", "shared_stop:routerai_http_429"),
                ("recovery_review_required", "private unknown detail", "shared_stop:unverified"),
                ("financial_reconciliation_required", "image_decision_ambiguous", "shared_stop:unverified"),
                ("recovery_review_required", "image_decision_ambiguous", "image_decision_ambiguous")):
            with self.subTest(reason=reason, detail=detail):
                lane = self.lane()
                lane.owns_payer = False
                frozen = dict(self.store.data)
                blocked = {"status": "blocked", "reason": reason, "recovery": {"reason": detail}}
                with patch("src.editorial_zen_parallel.dispatch_one", return_value=blocked) as dispatch:
                    self.assertEqual(lane.run(), expected)
                    dispatch.assert_called_once()
                self.assertEqual(lane.batch.stop.is_set(), expected.startswith("shared_stop:"))
                self.assertEqual(self.store.data, frozen)

    def test_partial_or_ambiguous_stage_history_cannot_resume_a_sibling(self):
        article = self.articles[1]
        for rows in (
                [("draft", '{"status":"blocked","reason":"routerai_http_429"}')],
                [("plan", '{"status":"blocked","reason":"routerai_http_429","reason":"editorial_json_invalid"}')],
                [("plan", '{"status":"blocked","reason":"routerai_http_429","status":"passed"}')],
                [("plan", '{"status":"passed","reason":"routerai_http_429"}')],
                [("plan", '{"status":"blocked","reason":"routerai_http_429"}'),
                 ("draft", '{"status":"passed"}')],
                [("plan", '{}')]):
            with self.subTest(rows=rows), patch.dict(self.store.data):
                def damage(c):
                    with c.db:
                        c.db.executemany("INSERT INTO stages VALUES (?,?,?)",
                                         [(article, stage, raw) for stage, raw in rows])
                self.cloud.access(damage, change=True)
                frozen = dict(self.store.data)
                def forbidden(*args, **kwargs):
                    self.fail("callback before verifying the common stop")
                with self.assertRaisesRegex(CoreBlocked, "batch_recovery_required"):
                    run_private_batch(self.cloud, "fixture", self.scope, guard=forbidden, account=forbidden,
                                      funds=forbidden, transport=forbidden)
                self.assertEqual(self.store.data, frozen)

    def test_second_session_restores_partial_history_during_reservation(self):
        other, write = CloudCore(self.store), self.store.write
        restored = {}

        def damage(c):
            with c.db:
                c.db.execute("INSERT INTO bounded_uncertain_charges VALUES (?,?,?)",
                             ("older", "a" * 64, "5"))

        def compete(path, raw, previous):
            if path == STATE and not restored:
                with patch.object(self.store, "write", write):
                    other.access(damage, change=True)
                restored.update(self.store.data)
            return write(path, raw, previous)

        with patch.object(self.store, "write", compete):
            with self.assertRaisesRegex(CoreBlocked, "ledger_billing_history_incomplete"):
                self.reserve(self.lane())
        self.assertTrue(restored)
        with self.assertRaisesRegex(CoreBlocked, "ledger_billing_history_incomplete"):
            self.reserve(self.lane(1))
        self.assertEqual(self.store.data, restored)

    def test_concurrent_compare_and_swap_admits_only_one_hold(self):
        from concurrent.futures import ThreadPoolExecutor
        barrier, lock = Barrier(2, timeout=10), Lock()
        original = self.store.write
        def write(path, raw, previous):
            assert path == STATE
            barrier.wait()
            with lock:
                return original(path, raw, previous)
        def compete(index):
            try:
                return self.reserve(self.lane(index)).operation
            except CoreBlocked as exc:
                return str(exc)
        with patch.object(self.store, "write", write), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(compete, (0, 1)))
        self.assertEqual(results.count("batch_unsettled"), 1)
        loser = results.index("batch_unsettled")
        winner = results[1 - loser]
        self.assertEqual(winner, self.articles[1 - loser] + "/plan")
        self.cloud.access(lambda c: c.settle(winner, "2.50"), change=True)
        with self.assertRaisesRegex(CoreBlocked, "batch_budget_exhausted"):
            self.reserve(self.lane(loser))
        self.assertEqual(self.reserve(self.lane(loser), "2.50").bound, Decimal("2.50"))

    def test_hold_key_budget_day_and_mode_are_rechecked_before_mutation(self):
        before = dict(self.store.data)
        for values in (dict(key_remaining=Decimal("2")), dict(credits=Decimal("NaN")),
                       dict(observed_ms=now() - 60000), dict(daily_limit=Decimal("310")), dict(day="stale")):
            lane = self.lane()
            lane.quote = replace(lane.quote, **values)
            with self.assertRaises(CoreBlocked):
                self.reserve(lane)
        with self.assertRaisesRegex(CoreBlocked, "batch_budget_exhausted"):
            self.reserve(self.lane(), hold=3)
        self.assertEqual(self.store.data, before)
        self.cloud.access(lambda c: c.apply_mode("agent:12345678-9000-449a-9000-000000000001", "manual", 1), change=True)
        with self.assertRaisesRegex(CoreBlocked, "batch_scope_changed"):
            self.reserve(self.lane())

    def test_unconfirmed_foreign_spend_blocks_all_and_bounded_risk_still_counts(self):
        def other(c):
            c.submit({"id": "other", "mode": "autonomous",
                      "plan": {"day": None, "instructions": "", "items": [{"channel": "cinema", "count": 1}]}})
            c.reserve_call("other/cinema/1/plan", "other/cinema/1", "plan", "new_article", "98")
        self.cloud.access(other, change=True)
        with self.assertRaisesRegex(CoreBlocked, "batch_unsettled"):
            self.reserve(self.lane())
        self.cloud.access(lambda c: c.retain_bounded_uncertain("other/cinema/1/plan", "97", "1"*64), change=True)
        with self.assertRaisesRegex(CoreBlocked, "batch_budget_exhausted"):
            self.reserve(self.lane())
        self.assertEqual(self.reserve(self.lane(), "2").bound, 2)

    def test_remaining_daily_and_rolling_each_limit_the_guard_without_reserve(self):
        lane = self.lane()
        def available(c):
            c.rolling_cap = Decimal("1")
            self.assertEqual(lane.available(c), 1)
            c.rolling_cap, c.main = Decimal("9000"), Decimal("2")
            lane.quote = replace(lane.quote, daily_limit=c.main)
            self.assertEqual(lane.available(c), 2)
        self.cloud.access(available)

    def test_source_hold_must_be_the_exact_blocked_plan_and_have_no_pending_charge(self):
        from src.editorial_zen_parallel import EVIDENCED_SOURCE_HOLDS, SOURCE_HOLDS
        for reason, channel in SOURCE_HOLDS.items():
            article = self.articles[0].replace("/legends/", "/" + channel + "/")
            for change in ("none", "stage", "revision", "channel", "status", "pending"):
                lane = self.lane()
                lane.revision = 4
                lane.owns_payer = False
                if change != "channel":
                    lane.grant = replace(lane.grant, article=article)
                if change == "pending":
                    lane.pending = object()
                record = {"stage": "draft" if change == "stage" else "plan", "reason": reason,
                          "status": "ready" if change == "status" else "blocked",
                          "modeRevision": 5 if change == "revision" else 4}
                held = {"status": "blocked", "reason": "recovery_review_required", "recovery": record}
                with self.subTest(reason=reason, change=change), patch.object(lane, "dispatch", return_value=held):
                    if reason in (EVIDENCED_SOURCE_HOLDS | {"movie_original_title_conflict"}) and change == "none":
                        # A matching exception and selector alone are not receipts.
                        self.assertTrue(lane.run().startswith("shared_stop:"))
                        self.assertTrue(lane.batch.stop.is_set())
                    else:
                        self.assertEqual(lane.run(), reason if change == "none" else "shared_stop:unverified")
                        self.assertEqual(lane.batch.stop.is_set(), change != "none")

    def test_foreign_delivery_and_writes_are_rejected(self):
        view = self.lane().store
        for path in ("ledger.sqlite", "sources/file", self.lane(1).store.prefix + "article.json",
                     view.prefix + "delivery/telegram.json", view.prefix + "../wrong"):
            with self.assertRaises(CoreBlocked):
                view.immutable(path, b"forbidden")
        self.assertEqual(set(self.store.data), {STATE})
