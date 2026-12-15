"""In-memory GitHub API, real journal, fake same-key payer. No network."""
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import json
from threading import Barrier, Lock
import unittest
from unittest.mock import patch

from src.editorial_memory import digest, json_bytes
from src.editorial_zen_cloud import CloudCore, GitHubStore, REPO, ROOT, STATE, blob_sha
from src.editorial_zen_core import Core, CoreBlocked
from src.editorial_zen_pair_guard import (Observation, budget_pin, funding_pin,
                                           manifest_path, run_pair_once)
from src.editorial_zen_parallel import plan_hash
from tests.test_editorial_zen_parallel import Provider, approve, fixture_steps, now, synthetic_setup


class PairGuardTest(unittest.TestCase):
    def test_guarded_pair_in_isolation(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "pair-guard"), "private pair verified")


HEAD, CREATION = "a" * 40, "b" * 40
PATH = manifest_path(HEAD)


class Repository:
    def __init__(self, store):
        self.store, self.lock, self.race = store, Lock(), None
        self.public = self.changed = self.lost = False
        self.adds = 0
        self.actor = {"login": REPO.split("/")[0], "id": 42, "type": "User"}
        self.tip = CREATION
        self.activity = {"actor": self.actor, "activity_type": "push", "timestamp": "2026-01-14T12:00:00Z"}

    def api(self, path, payload=None, **options):
        if not path:
            return {"full_name": REPO, "private": not self.public, "visibility": "private", "owner": self.actor}
        if path == "/activity?ref=main&per_page=1":
            return [{"before": "0" * 40, "after": CREATION, "ref": "refs/heads/main", **self.activity}]
        if path == "/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.tip}}
        if path == "/commits?sha=main&path=" + ROOT + "/" + PATH + "&per_page=2":
            return [{"sha": CREATION}] * (2 if self.changed else 1)
        if path == "/commits/" + CREATION:
            who = {"login": REPO.split("/")[0]}
            return {"sha": CREATION, "author": who, "committer": who, "parents": [{"sha": "0" * 40}],
                    "files": [{"filename": ROOT + "/" + PATH, "status": "added",
                               "sha": self.store.read(PATH)[1]}]}
        prefix = "/contents/" + ROOT + "/"
        assert path.startswith(prefix)
        name = path[len(prefix):].split("?")[0]
        full = ROOT + "/" + name
        if payload is not None:
            assert payload["branch"] == "main" and "telegram" not in name and "/delivery/" not in name
            claim = name.endswith("/claim.json")
            if claim and self.race:
                self.race.wait()
            with self.lock:
                raw = base64.b64decode(payload["content"], validate=True)
                self.store.write(name, raw, payload.get("sha"))
                if claim:
                    self.adds += 1
                    if self.lost:
                        raise CoreBlocked("synthetic_write_unconfirmed")
                return {"content": {"sha": blob_sha(raw), "path": full}}
        assert path.endswith("?ref=main")
        with self.lock:
            if options.get("accept"):
                names = {p[len(name)+1:].split("/")[0] for p in self.store.data if p.startswith(name + "/")}
                return [{"name": n, "type": "file" if name + "/" + n in self.store.data else "dir",
                         "path": full + "/" + n} for n in names] or None
            raw, rev = self.store.read(name)
            if raw is not None:
                return {"path": full, "type": "file", "sha": rev, "size": len(raw),
                        "encoding": "base64", "content": base64.b64encode(raw).decode()}


def verify_pair(Fixture, Store, job, channels):
    def setup(f, stack, scope, articles, _review):
        pair = [articles[ch] for ch in ("cinema", "science")]
        root = "private-batches/attempts/" + digest(job) + "/"

        nonce = job.split(":")[1]
        prior = nonce[:-1] + "1"
        older = "agent:" + prior + "/legends/1"
        folder = "private-test-runs/" + nonce + "/"

        def seed(c):
            with c.db:
                plan = json.loads(c.db.execute("SELECT intent FROM jobs WHERE id=?", (job,)).fetchone()[0])
                plan["items"] = plan["items"][:2]
                plan["instructions"] = "Only two synthetic articles."
                c.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)",
                             (older + "/plan", scope.day, older, "plan", "older", None, "7", "0", "7"))
                c.db.execute("UPDATE jobs SET intent=? WHERE id=?", (json.dumps(plan), job))
                c.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,NULL)",
                             ("held", "2025-08-01", "other/order/2", "plan", "old", None, "21", "0"))
                c.db.execute("INSERT INTO bounded_uncertain_charges VALUES (?,?,?)", ("held", "c" * 64, "21"))
            c.apply_mode(job, "autonomous", 1)
            return plan_hash(c.article_work(pair[0])[0]), budget_pin(c), plan

        plan_pin, limits, plan = f.cloud.access(seed, change=True)
        original = dict(day=scope.day, cap="35", run="synthetic", modelSha=plan_hash(plan["editorialSettings"]),
                        requests={nonce: {"job": job, "planSha": plan_hash(
                            {k: plan[k] for k in ("items", "instructions", "day")})},
                            prior: {"job": "agent:" + prior}})

        def prior_pins(apply, cap="34"):
            link = dict(run="synthetic", claimSha=plan_hash(apply))
            pins = {}
            for key, row in (("apply-claim", apply), ("applied", link), ("execute-claim", dict(link, cap=cap))):
                raw = json_bytes(row)
                f.store.data[folder + key + ".json"] = raw
                pins[key] = blob_sha(raw)
            return plan_hash(pins)

        p = Provider(f, approve(f.cloud, pair), channels)
        sim = Repository(f.store)
        api = GitHubStore("fixture")
        api.api = sim.api
        f.cloud = CloudCore(api, clock=f.cloud.clock)
        # In-memory policy only. The isolated child has no deployment flags.
        initialize = Core.__init__

        def synthetic(self, *args, **kwargs):
            initialize(self, *args, **kwargs)
            assert not self.policy["execution_enabled"]
            self.policy = {**self.policy, "execution_enabled": True}
        stack.enter_context(patch.object(Core, "__init__", synthetic))
        w = replace(p.funds("fixture"), credits=Decimal(59))
        q = Observation(w, w.credits, w.key_remaining, Decimal(27), Decimal(13), "d" * 64)
        m = dict(schema="zen-core/private-pair-v1", ownerConfirmed=True, head=HEAD, consentSha256="e" * 64,
                 issuedAt=now()-500, expiresAt=now()+180000, job=job, day=scope.day, modeRevision=1,
                 originSha256=prior_pins(original), planSha256=plan_pin, ledgerBlob=f.store.read(STATE)[1], capKop=2500, budgetSha256=limits,
                 fundingSha256=funding_pin(q), steps=sorted(fixture_steps(pair[0])),
                 publication=False, rss=False, telegram=False)
        f.store.data[PATH] = json_bytes(m)
        observations = []

        def observe(token):
            assert token == "fixture"
            observations.append(p.current)
            if case == "post_claim" and p.current:
                return replace(q, wallet=replace(w, key_remaining=Decimal(34)), mcp_remaining=Decimal(34))
            if case == "changed_after_claim" and p.current:
                f.store.data[PATH] = b"{}"
            return q

        def run(permit=HEAD, **options):
            args = dict(guard=lambda *_: 1, observe=observe, account=p.account, transport=p.transport)
            return run_pair_once(f.cloud, "fixture", permit, **{**args, **options})

        def rejected(*args, **options):
            before = f.store.data.copy(), p.calls, list(p.claims)
            try:
                run(*args, **options)
            except CoreBlocked:
                assert before == (f.store.data, p.calls, p.claims)
                return
            raise AssertionError("admitted")

        if case == "reject":
            sim.public = True
            rejected()
            sim.public, sim.changed = False, True
            rejected()
            sim.changed = False
            api.branch = "wrong"
            rejected()
            api.branch = "main"
            rejected("b" * 40)
            sim.tip = "d" * 40
            rejected()
            sim.tip = CREATION
            activity = sim.activity
            for change in (dict(actor={**sim.actor, "id": 99}), dict(actor={**sim.actor, "login": "unknown"}),
                           dict(activity_type="force_push"), dict(ref="refs/heads/alt"), dict(after=HEAD),
                           dict(timestamp="2026-01-13T12:00:00Z"), dict(before=HEAD), dict(pusher=sim.actor)):
                sim.activity = {**activity, **change}
                rejected()
            sim.activity = activity
            for change in (dict(ownerConfirmed=1), dict(capKop=True), dict(capKop=2501), dict(consentSha256=""),
                           dict(issuedAt=now()+1), dict(expiresAt=now()), dict(expiresAt=now()+3600000),
                           dict(job="agent:" + "f" * 36), dict(modeRevision=2), dict(ledgerBlob="c" * 40),
                           dict(steps=m["steps"] + ["draft-length-retry"]), dict(day="2026-01-13"),
                           dict(publication=True), dict(telegram=True), dict(rss=0), dict(extra=True),
                           dict(planSha256="f" * 64), dict(budgetSha256="a" * 64), dict(head="b" * 40)):
                f.store.data[PATH] = json_bytes({**m, **change})
                rejected()
            f.store.data[PATH] = b'{"ownerConfirmed":false,' + json_bytes(m)[1:]
            rejected()
            del f.store.data[PATH]
            rejected()
            f.store.data[PATH] = json_bytes(m)
            for change in (dict(modelSha="a" * 64), dict(cap="31"), dict(requests={nonce: {"job": job}}),
                           dict(requests={**original["requests"], nonce: {"job": job, "planSha": "b" * 64}})):
                f.store.data[PATH] = json_bytes({**m, "originSha256": prior_pins({**original, **change})})
                rejected()
            f.store.data[PATH] = json_bytes({**m, "originSha256": prior_pins(original, cap="31")})
            rejected()
            f.store.data[PATH] = json_bytes(m)
            rejected()  # old proof changed
            prior_pins(original)
            for child in (folder + "science-stage-plan.json", "articles/" + digest(pair[0]) + "/requests/plan.generation.json",
                          "private-batches/" + digest(pair[1]) + "/manifest.json"):
                f.store.data[child] = b"old"
                rejected()
                del f.store.data[child]
            rejected(guard=lambda *_: True)
            for bad in (replace(q, mcp_remaining=Decimal(401)), replace(q, mcp_credits=Decimal(50)),
                        replace(q, wallet=replace(w, observed_ms=now()-30001)),
                        replace(q, wallet=replace(w, daily_limit=Decimal(301))),
                        replace(q, wallet=replace(w, credits=Decimal("58.999")), mcp_credits=Decimal("58.999")),
                        replace(q, wallet=replace(w, key_remaining=Decimal(58)), mcp_remaining=Decimal(58)),
                        replace(q, wallet=replace(w, credits=Decimal("NaN"))),
                        # The exact boundary must fail if even a serialization
                        # gap was retained, on either side of the wallet.
                        replace(q, rounding_hold=Decimal("1e-15")),
                        replace(q, wallet=replace(w, credits=Decimal(100), key_remaining=Decimal(59)),
                                mcp_credits=Decimal(100), mcp_remaining=Decimal(59),
                                rounding_hold=Decimal("1e-15")),
                        replace(q, rounding_hold=Decimal("-1e-15")),
                        replace(q, rounding_hold=Decimal("1e-12")), replace(q, rounding_hold=False),
                        replace(q, external_hold=Decimal(0)), replace(q, evidence_sha256="f" * 64)):
                rejected(observe=lambda _: bad)
            # Give each case an exact fresh pin: the failure must be the
            # local finance/history check, not merely a stale ledger SHA.
            original = f.store.data[STATE]
            for mode in ("daily", "rolling", "unbounded", "stage", "extra_lane", "evidence_changed",
                         "other_owner", "reconciled", "orphan_confirmation", "other_order", "lost_charge"):
                def alter(c):
                    with c.db:
                        if mode == "stage":
                            c.db.execute("INSERT INTO titles VALUES (?,?,?)", (pair[0], "cinema", "old"))
                        elif mode == "extra_lane":
                            intent = json.loads(c.db.execute("SELECT intent FROM jobs WHERE id=?", (job,)).fetchone()[0])
                            intent["items"].append({"channel": "legends", "count": 1})
                            c.db.execute("UPDATE jobs SET intent=? WHERE id=?", (json.dumps(intent), job))
                        elif mode == "other_owner":
                            c.db.execute("UPDATE spend SET id=? WHERE article=?", (pair[0] + "/plan", older))
                        elif mode == "reconciled":
                            c.db.execute("INSERT INTO reconciliations VALUES (?,?)", (pair[1] + "/edit", "5" * 64))
                        elif mode == "orphan_confirmation":
                            c.db.execute("INSERT INTO reconciliations VALUES (?,?)", (older + "/edit", "5" * 64))
                        elif mode == "lost_charge":
                            c.db.execute("DELETE FROM spend WHERE article=?", (older,))
                        elif mode == "other_order":
                            c.db.execute("INSERT INTO jobs SELECT ?, intent FROM jobs WHERE id=?", ("copy", job))
                        elif mode == "evidence_changed":
                            c.db.execute("UPDATE bounded_uncertain_charges SET evidence_sha=?", ("1" * 64,))
                        else:
                            day = scope.day if mode == "daily" else "2026-01-13"
                            total = "276" if mode == "daily" else "8976"
                            actual = None if mode == "unbounded" else total
                            c.db.execute("INSERT INTO spend VALUES (?,?,?,?,?,?,?,?,?)",
                                         ("prior", day, "other/order/1", "plan", "prior", None, total, "0", actual))
                    return plan_hash(c.article_work(pair[0])[0])
                pin = f.cloud.access(alter, change=True)
                f.store.data[PATH] = json_bytes({**m, "planSha256": pin, "ledgerBlob": f.store.read(STATE)[1]})
                rejected()
                f.store.data[STATE] = original
            assert sim.adds == 0 and not p.claims and not p.calls
            return

        if case == "source":
            sim.activity = {"pusher": sim.actor, "push_type": "normal", "pushed_at": "2026-01-14T12:00:00Z"}
            from src import editorial_review
            from tests.test_editorial_three_channels import CINEMA

            def mismatch(url, *args, **kwargs):
                page = f.source(url, *args, **kwargs)
                return page.replace(b"Test fixture Alpha", b"Test fixture Alpha (2001)") if url == CINEMA[1] else page
            stack.enter_context(patch.object(editorial_review, "request", side_effect=mismatch))
        if case == "unknown":
            p.failure = "unknown"
        if case in ("race", "lost"):
            # A lost create acknowledgement burns the claim. Even exact
            # identical bytes must never allow a second admission.
            sim.lost = case == "lost"
            if not sim.lost:
                sim.race = Barrier(2, timeout=10)

            def start():
                try:
                    return run()
                except CoreBlocked:
                    return None
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(start) for _ in range(1 if sim.lost else 2)]
                winners = [r for task in tasks if (r := task.result()) is not None]
            assert sim.adds == 1
            if sim.lost:
                assert not winners and not p.calls
                rejected()
                return
            assert len(winners) == 1
            result = winners[0]
        else:
            result = run()
        assert sim.adds == 1 and set(result) == set(pair)
        assert not any("/delivery/" in k or "telegram" in k for k in f.store.data)
        close = json.loads(f.store.data[root + "result.json"])
        assert close["claim"] == digest(f.store.data[root + "claim.json"]) and close["outcomes"] == result
        if case in ("post_claim", "unknown", "changed_after_claim"):
            assert all(state.startswith("shared_stop:") for state in result.values())
            assert p.calls == int(case == "unknown") and len(p.claims) == 1 and not p.closed
            assert f.cloud.access(lambda c: c.checked_spend(p.current)["actual"]) is None
            assert not close["sealed"]
        else:
            assert result[pair[1]] == "sealed"
            assert result[pair[0]] == ("cinema_review_title_outside_excerpt" if case == "source" else "sealed")
            assert p.calls == (13 if case == "source" else 24) and p.claims == p.closed
            initial = 2 if case == "race" else 1
            assert len(observations) == initial + 2 * p.calls and observations[initial+1::2] == p.claims
            for article in pair:
                if result[article] == "sealed":
                    folder = "private-batches/" + digest(article) + "/"
                    for leaf, key in (("article.docx", "word"), ("manifest.json", "manifest")):
                        assert digest(f.store.data[folder + leaf]) == close["sealed"][article][key]
            for op in p.closed:
                article, step = op.rsplit("/", 1)
                prefix = "articles/" + digest(article) + "/requests/" + step
                assert all(prefix + suffix in f.store.data for suffix in (".json", ".generation.json"))
        rejected()  # no second write, delivery or paid call
        assert f.cloud.access(budget_pin) == limits

    for case in ("reject", "lost", "race", "source", "post_claim", "unknown", "changed_after_claim"):
        synthetic_setup(Fixture, Store, job, channels, setup)
