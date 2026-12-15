"""Executable specification only: no Worker bridge, real accounts or release of spend."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from tests.test_editorial_three_channels import JOB


OP = JOB + "/science/1/plan"
ATTEMPT = "synthetic-attempt"


def seed(path):
    """Test setup only. Never auto-create an authority on read or infer one from v1."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE journal (
            operation TEXT, attempt TEXT, seq INTEGER, event TEXT, receipt TEXT,
            PRIMARY KEY (operation, seq))""")
        db.execute("INSERT INTO journal VALUES (?, ?, 1, 'reserved', NULL)", (OP, ATTEMPT))


def history(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT * FROM journal ORDER BY operation, seq").fetchall()


def advance(path, action, receipt=None, *, operation=OP, attempt=ATTEMPT):
    """One append-only test authority; receipt is the digest of already verified evidence."""
    if not attempt or not operation or (action != "settle" and receipt is not None):
        return "denied"
    reserved = [(operation, attempt, 1, "reserved", None)]
    permitted = reserved + [(operation, attempt, 2, "permitted", None)]
    cancelled = reserved + [(operation, attempt, 2, "cancelled", None)]
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT * FROM journal WHERE operation=? ORDER BY seq", (operation,)).fetchall()
        if action == "dispatch" and rows == reserved:
            event, result = "permitted", "permit"
        elif action == "cancel" and rows == reserved:
            event = result = "cancelled"
        elif action == "cancel" and rows == cancelled:
            return "replay"
        elif action == "settle" and isinstance(receipt, str) and re.fullmatch("[a-f0-9]{64}", receipt):
            if rows == permitted + [(operation, attempt, 3, "settled", receipt)]:
                return "replay"
            if rows != permitted:
                return "denied"
            event = result = "settled"
        else:
            return "denied"
        db.execute("INSERT INTO journal VALUES (?, ?, ?, ?, ?)",
                   (operation, attempt, len(rows) + 1, event, receipt))
    # A permission must never escape a failed commit, nor be returned by a replay.
    return result


class DispatchFenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "authority.sqlite"
        seed(self.path)

    def test_only_one_winner_across_independent_clients(self):
        barrier = Barrier(4, timeout=10)

        def race(action):
            barrier.wait()
            return advance(self.path, action)

        with ThreadPoolExecutor(4) as pool:
            outcomes = list(pool.map(race, ["dispatch", "cancel"] * 2))
        self.assertIn(sorted(outcomes), [
            ["denied", "denied", "denied", "permit"],
            ["cancelled", "denied", "denied", "replay"]])
        self.assertEqual(len(history(self.path)), 2)
        self.assertEqual(advance(self.path, "dispatch"), "denied")

    def test_failed_append_returns_no_permission_and_rolls_back(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TRIGGER fail_after_insert AFTER INSERT ON journal
                        BEGIN SELECT RAISE(ABORT, 'fixture interruption'); END""")
        before = history(self.path)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture interruption"):
            advance(self.path, "dispatch")
        self.assertEqual(history(self.path), before)

    def test_reopening_after_a_lost_permit_does_not_authorize_a_stale_client(self):
        self.assertEqual(advance(self.path, "settle", "a" * 64), "denied")
        # Restore a stale caller's view, NOT the authority. Never reissue a lost permit.
        [(op, token, *_)] = history(self.path)
        self.assertEqual(advance(self.path, "dispatch"), "permit")
        for action in ("cancel", "dispatch"):
            self.assertEqual(advance(self.path, action, operation=op, attempt=token), "denied")
        self.assertEqual([row[3] for row in history(self.path)], ["reserved", "permitted"])

    def test_only_the_same_receipt_digest_can_replay(self):
        self.assertEqual(advance(self.path, "dispatch"), "permit")
        self.assertEqual(advance(self.path, "dispatch"), "denied")
        self.assertEqual(advance(self.path, "cancel"), "denied")
        self.assertEqual(advance(self.path, "settle", None), "denied")
        self.assertEqual(advance(self.path, "settle", "not-a-digest"), "denied")
        self.assertEqual(advance(self.path, "settle", "a" * 64, attempt="stale"), "denied")
        self.assertEqual(advance(self.path, "settle", "a" * 64), "settled")
        frozen = history(self.path)
        self.assertEqual(advance(self.path, "settle", "a" * 64), "replay")
        self.assertEqual(advance(self.path, "settle", "b" * 64), "denied")
        self.assertEqual(advance(self.path, "cancel"), "denied")
        self.assertEqual(advance(self.path, "dispatch"), "denied")
        self.assertEqual(history(self.path), frozen)

    def test_racing_conflicting_receipts_record_only_one_digest(self):
        self.assertEqual(advance(self.path, "dispatch"), "permit")
        barrier = Barrier(2, timeout=10)

        def settle(digest):
            barrier.wait()
            return advance(self.path, "settle", digest)

        receipts = ["a" * 64, "b" * 64]
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(settle, receipts))
        self.assertCountEqual(outcomes, ["settled", "denied"])
        self.assertEqual(history(self.path)[-1], (OP, ATTEMPT, 3, "settled", receipts[outcomes.index("settled")]))

    def test_only_the_matching_unspent_attempt_can_cancel(self):
        for action in ("cancel", "dispatch"):
            self.assertEqual(advance(self.path, action, attempt="stale"), "denied")
            self.assertEqual(advance(self.path, action, operation=JOB + "/cinema/1/plan"), "denied")
        self.assertEqual(advance(self.path, "cancel"), "cancelled")
        self.assertEqual(advance(self.path, "cancel"), "replay")
        self.assertEqual(advance(self.path, "dispatch"), "denied")
        self.assertEqual(advance(self.path, "settle", "f" * 64), "denied")
        self.assertEqual(len(history(self.path)), 2)

    def test_missing_legacy_and_broken_history_never_imply_unsent(self):
        for sql in ("UPDATE journal SET attempt=NULL", "UPDATE journal SET event='v1_claim'",
                    "UPDATE journal SET seq=2", "DELETE FROM journal"):
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("UPDATE journal SET attempt=?, event='reserved', seq=1", (ATTEMPT,))
                    db.execute(sql)
                frozen = history(self.path)
                for action in ("dispatch", "cancel"):
                    self.assertEqual(advance(self.path, action), "denied")
                self.assertEqual(history(self.path), frozen)
        self.path.unlink()
        for action in ("dispatch", "cancel"):
            with self.assertRaises(sqlite3.OperationalError):
                advance(self.path, action)
        self.assertFalse(self.path.exists())


class ShadowBatchTest(unittest.TestCase):
    def test_private_batch_stop_and_lost_response_are_distinct_only_in_shadow(self):
        from tests.test_editorial_three_channels import ThreeChannelRegression
        self.assertEqual(ThreeChannelRegression.run_fixture(self, "dispatch-fence"),
                         "synthetic dispatch fence verified")


def verify_cut(Fixture, Store, job, channels):
    """Run only inside the existing no-sockets subprocess with its pinned test order."""
    from src.editorial_memory import digest
    from src.editorial_zen_core import CoreBlocked
    from src.editorial_zen_parallel import _Lane
    from tests.test_editorial_zen_parallel import Provider, synthetic_setup

    def scenario(f, stack, scope, articles, review):
        p = Provider(f, scope, channels)
        path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "authority.sqlite"
        at_quote, at_cut = Barrier(3, timeout=10), Event()
        balance, transport = _Lane.balance, _Lane.transport
        # No model calls race the comparison: cinema injects a shared stop at
        # the selected cut, legends waits, science is the only possible payer.
        snapshots, outcomes = [], []
        payer = None

        def order(lane, token):
            if not lane.owns_payer:
                at_quote.wait()
                if lane.grant.article == articles["cinema"]:
                    assert at_cut.wait(10)
                    raise CoreBlocked("batch_account_not_clear")
                if lane.grant.article == articles["legends"]:
                    assert lane.batch.stop.wait(10)
            return balance(lane, token)

        def stop():
            at_cut.set()
            assert payer.batch.stop.wait(10)
            snapshots.append((f.store.data.copy(), p.current, tuple(p.claims), tuple(p.closed)))
            outcomes.append(advance(path, "cancel"))

        def boundary(lane, endpoint, token, body=None, **options):
            nonlocal payer
            if body is not None:
                assert lane.armed and lane.claimed and not lane.sent and p.current == OP
                payer = lane
                if case == "before":
                    stop()
            return transport(lane, endpoint, token, body, **options)

        def wire(endpoint, token, body=None, **options):
            if body is None:
                return p.transport(endpoint, token, body, **options)
            if advance(path, "dispatch") != "permit":
                raise AssertionError("no one-shot permission")
            if case == "lost-permit":
                stop()
                raise TimeoutError("synthetic permit committed but not received")
            answer = f.transport(endpoint, token, body, **options)
            stop()
            if case == "lost":
                raise TimeoutError("synthetic reply lost")
            options["on_generation_id"]("rai-" + digest(OP)[:20])
            return answer

        def account(action, *args):
            response = p.account(action, *args)
            if action == "claim":
                assert p.current == OP
                seed(path)  # Only on a new synthetic claim; never backfill old rows.
            return response

        stack.enter_context(patch.object(_Lane, "balance", new=order))
        stack.enter_context(patch.object(_Lane, "transport", new=boundary))
        result = p.run(transport=wire, account=account)
        assert set(result) == set(articles.values())
        assert result[articles["cinema"]] == "shared_stop:batch_account_not_clear", result
        assert all(v.startswith("shared_stop:") for v in result.values()), result
        assert p.claims == [OP] and len(snapshots) == 1
        assert f.sent == (set() if case in {"before", "lost-permit"} else {("science", "plan")})
        assert outcomes == (["cancelled"] if case == "before" else ["denied"])
        assert advance(path, "dispatch") == "denied"
        actual = f.cloud.access(lambda c: c.checked_spend(OP)["actual"])
        if case == "valid":
            assert p.current is None and p.closed == [OP] and actual == "0.0001"
            payer.store.verify_history(articles["science"], [(OP, actual)])
            raw = payer.store.read(payer.store.prefix + "requests/plan.json")[0]
            assert advance(path, "settle", digest(raw)) == "settled"
            assert advance(path, "settle", digest(raw)) == "replay"
        else:
            assert p.current == OP and not p.closed and actual is None
            frozen = dict(f.store.data)
            with unittest.TestCase().assertRaisesRegex(CoreBlocked, "batch_unsettled"):
                p.run()
            assert frozen == f.store.data and p.claims == [OP]
        return snapshots[0]

    cuts = []
    for case in ("before", "lost-permit", "lost", "valid"):
        cuts.append(synthetic_setup(Fixture, Store, job, channels, scenario))
    assert all(cut == cuts[0] for cut in cuts[1:])  # v1: identical account + ledger + request files
