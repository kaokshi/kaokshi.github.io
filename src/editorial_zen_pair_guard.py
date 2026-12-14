"""One admission for an untouched, unscheduled cinema/science pair.

No workflow, environment reads, client, command, delivery or scheduler here.
A trusted host must verify the exact public execution head. Only the owner's
authenticated private push may attest consent; this is not a chat signature.
A Git author name, order, or model reply alone is not authority. Never put
private identifiers, pins, balances or outcomes in a public ref or its logs.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
import re
import time

from .editorial_memory import digest, json_bytes
from .editorial_plan_contract import checkpoint_record
from .editorial_zen_cloud import CloudCore, GitHubStore, REPO, blob_sha
from .editorial_zen_core import amount
from .editorial_zen_parallel import (Approval, Grant, Headroom, _Batch, _fresh, _run_batch,
                                     plan_hash, require)


CHANNELS = ("cinema", "science")
STEPS = frozenset({"plan", "draft", "edit", "editorial_and_image_plan", "article_visual_review"} |
                  {f"image-{i:02d}-attempt-1-qas" for i in range(7)})
FIELDS = frozenset("""
    schema head consentSha256 ownerConfirmed issuedAt expiresAt day job modeRevision ledgerBlob
    planSha256 originSha256 budgetSha256 fundingSha256 capKop steps publication rss telegram
""".split())


@dataclass(frozen=True)
class _Authority:
    head: str
    creation: str       # authenticated private commit, not a public workflow input
    manifest_sha256: str


@dataclass(frozen=True)
class Observation:
    """Fresh verified same-key reads and independent private reconciliation.

    prior_room is the previous envelope less prior charges (excluding this
    pair); the existing batch cap handles this pair's own cumulative usage.
    external_hold includes full maxima for ambiguous out-of-ledger claims.
    Evidence must cover ALL such claims; an unbounded one cannot be admitted.
    """
    wallet: Headroom
    mcp_credits: Decimal
    mcp_remaining: Decimal
    prior_room: Decimal
    external_hold: Decimal
    evidence_sha256: str
    rounding_hold: Decimal = Decimal(0)


def _sha(value, length=64):
    return type(value) is str and re.fullmatch("[a-f0-9]{%d}" % length, value) is not None


def manifest_path(head):
    require(_sha(head, 40))
    return "private-batches/authorizations/" + head + ".json"


def funding_pin(q):
    require(type(q) is Observation and _sha(q.evidence_sha256)
            and all(type(v) is Decimal and amount(v) >= 0 for v in (q.prior_room, q.external_hold)),
            "batch_headroom_unverified")
    return plan_hash([q.evidence_sha256, str(q.prior_room), str(q.external_hold)])


def budget_pin(c):
    # Do not lose old, out-of-window holds or accept changed evidence for
    # the same total. _Batch.exposure also rejects any unbounded operation.
    rows = list(c.db.execute(
        "SELECT b.request,b.maximum,b.evidence_sha,s.main,s.reserve,s.actual "
        "FROM bounded_uncertain_charges b LEFT JOIN spend s ON s.id=b.request ORDER BY b.request"))
    require(all(_sha(row[2]) and row[5] is None and 0 < amount(row[1]) <= amount(row[3]) + amount(row[4])
                for row in rows), "batch_unsettled")
    return plan_hash([str(c.main), str(c.rolling_cap), str(c.reserve), [tuple(r) for r in rows]])


def _window(m):
    start, end = m["issuedAt"], m["expiresAt"]
    require(type(start) is int and type(end) is int and start <= int(time.time() * 1000) < end
            and end - start <= 3_600_000, "batch_scope_changed")


def _tip(store, creation):
    ref = store.api("/git/ref/heads/main")
    require(ref["ref"] == "refs/heads/main" and ref["object"]["type"] == "commit"
            and ref["object"]["sha"] == creation)


def _push(store, start):
    # GitHub repository activity identifies the authenticated pusher, not
    # the self-declared commit author. Only the latest private main update.
    repo = store.api("")
    owner = REPO.split("/")[0]
    require(repo["full_name"] == REPO and repo["private"] is True and repo["visibility"] == "private"
            and repo["owner"]["login"] == owner and type(repo["owner"]["id"]) is int)
    rows = store.api("/activity?ref=main&per_page=1", accept="application/vnd.github+json")
    require(type(rows) is list and len(rows) == 1)
    row = rows[0]
    require(row["ref"] == "refs/heads/main" and _sha(row["before"], 40) and _sha(row["after"], 40)
            and row["before"] != row["after"])
    fields = set(row) & {"actor", "activity_type", "timestamp", "pusher", "push_type", "pushed_at"}
    if fields == {"actor", "activity_type", "timestamp"}:
        require(row["activity_type"] == "push")
        user, stamp = row["actor"], row["timestamp"]
    else:
        require(fields == {"pusher", "push_type", "pushed_at"} and row["push_type"] == "normal")
        user, stamp = row["pusher"], row["pushed_at"]
    require(user["type"] == "User" and user["login"] == owner and type(user["id"]) is int
            and user["id"] == repo["owner"]["id"] and type(stamp) is str and stamp.endswith("Z"))
    pushed = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1000
    require(start - 5000 <= pushed <= time.time() * 1000 + 5000)
    return row["before"], row["after"]


def _read(store, head):
    require(type(store) is GitHubStore and store.branch == "main")
    raw, rev = store.read(manifest_path(head))  # verified_path enforces identity and private visibility
    require(type(raw) is bytes and 0 < len(raw) <= 8192 and rev == blob_sha(raw))
    return raw


def _manifest(store, head):
    raw = _read(store, head)
    m = checkpoint_record(raw, "batch_scope_changed")
    require(set(m) == FIELDS and m["schema"] == "zen-core/private-pair-v1"
            and m["ownerConfirmed"] is True and m["head"] == head
            and _sha(m["consentSha256"]) and _sha(m["ledgerBlob"], 40)
            and all(_sha(m[k]) for k in ("planSha256", "originSha256", "budgetSha256", "fundingSha256"))
            and type(m["day"]) is str and type(m["modeRevision"]) is int and m["modeRevision"] > 0
            and type(m["capKop"]) is int and 0 < m["capKop"] <= 1_000_000
            and m["steps"] == sorted(STEPS) and all(m[k] is False for k in ("publication", "rss", "telegram"))
            and type(m["job"]) is str and re.fullmatch(
                r"agent:[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", m["job"]))
    _window(m)
    # No edits, replacements, renamed paths or mixed commits. Compare to an
    # independent authority, not a digest chosen by the file being verified.
    before, creation = _push(store, m["issuedAt"])
    path = store.verified_path(manifest_path(head))
    history = store.api("/commits?sha=main&path=" + path + "&per_page=2")
    require(type(history) is list and len(history) == 1 and history[0]["sha"] == creation)
    commit = store.api("/commits/" + creation)
    files = commit["files"]
    owner = REPO.split("/")[0]
    require(commit["sha"] == creation and commit["author"]["login"] == owner
            and commit["committer"]["login"] == owner and len(commit["parents"]) == 1
            and commit["parents"][0]["sha"] == before
            and len(files) == 1 and files[0]["filename"] == path and files[0]["status"] == "added"
            and files[0]["sha"] == blob_sha(raw))
    _tip(store, creation)
    return m, _Authority(head, creation, digest(raw))


def _origin(store, m):
    nonce = m["job"].split(":")[1]
    folder = "private-test-runs/" + nonce + "/"
    pins, rows = {}, {}
    for key in ("apply-claim", "applied", "execute-claim"):
        raw, rev = store.read(folder + key + ".json")
        require(raw and rev == blob_sha(raw))
        pins[key] = rev
        rows[key] = checkpoint_record(raw, "batch_scope_changed")
    require(plan_hash(pins) == m["originSha256"])
    for ch in CHANNELS:
        require(store.read(folder + ch + "-stage-plan.json") == (None, None))
    claim = rows["apply-claim"]
    require(all(r["run"] == claim["run"] and r["claimSha"] == plan_hash(claim)
                for r in (rows["applied"], rows["execute-claim"])))
    requests = claim["requests"]
    require(type(requests) is dict and len(requests) == 2 and nonce in requests
            and all(re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", k)
                    and row["job"] == "agent:" + k for k, row in requests.items()))
    companion = next(row["job"] for k, row in requests.items() if k != nonce)
    cap = min(amount(claim["cap"]), amount(rows["execute-claim"]["cap"]))
    return requests[nonce]["planSha"], claim["modelSha"], companion, claim["day"], cap


def _create(store, path, record):
    raw = json_bytes(record)
    sha = blob_sha(raw)
    # Unlike immutable(), a conflict must NEVER make two callers winners.
    require(store.write(path, raw, None) == sha and store.read(path) == (raw, sha))
    return raw, sha


def run_pair_once(cloud, token, head, *, guard, account, observe, transport):
    """Trusted-host adapter only. A failure burns admission; never auto-retry."""
    require(type(cloud) is CloudCore and all(callable(x) for x in (guard, account, observe, transport)))
    with localcontext() as ctx:
        ctx.prec = 64
        batch = _Pair(cloud, token, head, guard, account, observe, transport)
        result = _run_batch(batch)
        batch.receipt(result)
        return result


class _Pair(_Batch):
    def __init__(self, cloud, token, head, guard, account, observe, transport):
        self.store = cloud.store
        self.m, self.authority = _manifest(self.store, head)
        m = self.m
        self.job = m["job"]
        self.origin = _origin(self.store, m)
        self.root = "private-batches/attempts/" + digest(self.job) + "/"
        self.claim = None
        self.observations = []
        grants = tuple(Grant(f"{self.job}/{ch}/1", m["planSha256"], STEPS) for ch in CHANNELS)
        approval = Approval(m["day"], Decimal(m["capKop"]) / 100, grants)

        def verify(job, mode):
            _window(m)
            require(job == self.job and mode == "autonomous")
            revision = guard(job, mode)
            require(type(revision) is int and revision == m["modeRevision"])
            return revision

        def funds(key):
            # Called before reservation and again under the payer claim.
            require(key == token)
            q = observe(key)
            require(funding_pin(q) == m["fundingSha256"] and approval.cap <= q.prior_room <= self.previous_room,
                    "batch_headroom_unverified")
            w = q.wallet
            require(type(w) is Headroom and _fresh(w.observed_ms) and w.day == approval.day
                    and all(type(x) is Decimal and amount(x) >= 0 for x in
                            (w.credits, w.key_remaining, w.daily_limit, q.mcp_credits, q.mcp_remaining))
                    and w.credits == q.mcp_credits and w.key_remaining == q.mcp_remaining,
                    "batch_headroom_unverified")
            # Only out-of-ledger risk here; _Lane.available withholds the
            # ledger's uncertain calls exactly once from these same totals.
            require(type(q.rounding_hold) is Decimal and amount(q.rounding_hold) < Decimal("1e-12"),
                    "batch_headroom_unverified")
            hold = q.external_hold + q.rounding_hold
            net = Headroom(w.day, w.observed_ms, w.daily_limit, w.credits - hold,
                           w.key_remaining - hold)
            require(min(net.credits, net.key_remaining) >= 0, "batch_budget_exhausted")
            self.observations.append([w.observed_ms, str(w.credits), str(w.key_remaining),
                                      str(hold), q.evidence_sha256])
            return net

        def route(path, key, payload=None, **options):
            require(self.claim and key == token and cloud.store is self.store)
            if payload is not None:
                require(path == "/chat/completions")
                self.verify_admission()
                # No second payer can be armed. A journal change between
                # the second quote and transport must still stop this send.
                active = [lane for lane in self.lanes if lane.claimed and lane.sent and lane.pending]
                require(len(active) == 1)
                lane = active[0]
                require(lane.pending.bound + lane.pending.hold <= cloud.access(lane.available),
                        "batch_budget_exhausted")
                _window(m)
            return transport(path, key, payload, **options)

        super().__init__(cloud, token, approval, verify, account, funds, route)

    def verify_admission(self):
        require(self.cloud.store is self.store)
        require(digest(_read(self.store, self.authority.head)) == self.authority.manifest_sha256)
        require(self.store.read(self.root + "claim.json") == self.claim)
        _window(self.m)

    def exposure(self, c, current=None):
        # Includes the reservation CAS and the final claimed budget check.
        require(budget_pin(c) == self.m["budgetSha256"], "batch_headroom_unverified")
        return super().exposure(c, current)

    def untouched(self, c):
        intent = c.db.execute("SELECT intent FROM jobs WHERE id=?", (self.job,)).fetchone()
        require(intent is not None)
        original = checkpoint_record(intent[0], "batch_scope_changed")
        task, settings, prior, day, limit = self.origin
        require(plan_hash({k: original[k] for k in ("day", "instructions", "items")}) == task
                and plan_hash(original["editorialSettings"]) == settings and original["lengthPolicy"] == "v3"
                and c.db.execute("SELECT COUNT(*) FROM jobs WHERE json_extract(intent,'$.instructions')=?",
                                 (original["instructions"],)).fetchone()[0] == 1)
        for g in self.approval.grants:
            plan, stage = self.plan(c, g)
            require(stage == "plan" and plan["modeRevision"] == self.m["modeRevision"]
                    and plan["items"] == [{"channel": ch, "count": 1} for ch in CHANNELS]
                    and all(type(item["count"]) is int for item in plan["items"]))
        for table in ("stages", "spend", "recovery_attempts", "approvals", "images", "titles", "prose"):
            require(not c.db.execute("SELECT 1 FROM " + table + " WHERE article GLOB ?",
                                     (self.job + "/*",)).fetchone())
        require(not c.db.execute("SELECT 1 FROM stage_intents WHERE job=?", (self.job,)).fetchone())
        for table, key in (("spend", "id"), ("bounded_uncertain_charges", "request"),
                           ("reconciliations", "request")):
            require(not c.db.execute(f"SELECT 1 FROM {table} WHERE {key} GLOB ?", (self.job + "/*",)).fetchone())
        # Count already-settled companion charges only. No text, images or
        # delivery records need to be opened to check the original ceiling.
        prior_rows = list(c.db.execute(
            "SELECT id,article,day,actual,main,reserve FROM spend WHERE article GLOB ? OR id GLOB ?",
            (prior + "/*", prior + "/*")))
        require(prior_rows and all(a == prior + "/legends/1" and op.startswith(a + "/") and d == day
                and cost is not None and amount(cost) == amount(main) and not amount(reserve)
                for op, a, d, cost, main, reserve in prior_rows))
        previous_room = limit - sum(amount(row[3]) for row in prior_rows)
        free, held = self.exposure(c)
        return free, held, c.main, previous_room

    def preflight(self, lanes):
        self.lanes = lanes

        def inspect():
            return self.cloud.access(self.untouched, expected_revision=self.m["ledgerBlob"])

        self.previous_room = inspect()[3]
        require(not self.store.list(self.root, require_complete=True))
        for lane in lanes:
            old = "private-tests/" + self.job.split(":")[1] + "/sealed/" + digest(lane.grant.article) + "/"
            for folder in (old, lane.store.prefix, lane.store.private):
                require(not self.store.list(folder, require_complete=True))
        self.account_clear()
        self.guard(self.job, "autonomous")
        quote = self.funds(self.token)
        free, held, main, remaining = inspect()
        require(remaining == self.previous_room)
        require(digest(_read(self.store, self.authority.head)) == self.authority.manifest_sha256)
        _tip(self.store, self.authority.creation)
        _window(self.m)
        require(_fresh(quote.observed_ms) and quote.daily_limit == main and
                min(free, quote.credits - held, quote.key_remaining - held) >= self.approval.cap,
                "batch_budget_exhausted")
        self.claim = _create(self.store, self.root + "claim.json", {
            "schema": "zen-core/private-pair-claim-v1", "head": self.authority.head,
            "authorization": self.authority.manifest_sha256, "creation": self.authority.creation,
            "ledger": self.m["ledgerBlob"], "held": str(held), "wallet": self.observations[0]})
        self.verify_admission()
        inspect()
        super().preflight(lanes)

    def receipt(self, result):
        # Closing evidence after expiry is permitted. Never retry a missing
        # close or send an output. The original claim and receipts survive.
        require(self.store.branch == "main" and self.store.read(self.root + "claim.json") == self.claim)
        # Use the exact hashes computed by check_seal after Word/RSS/ZIP
        # verification, not a second, potentially different manifest read.
        packages = {lane.grant.article: lane.seal for lane in self.lanes if result[lane.grant.article] == "sealed"}
        _create(self.store, self.root + "result.json", {
            "schema": "zen-core/private-pair-result-v1", "claim": digest(self.claim[0]),
            "outcomes": result, "sealed": packages, "observations": self.observations})
