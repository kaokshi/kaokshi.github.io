"""Synthetic inventory and an in-memory transport only."""
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_period import Fake
import period
import project_pin

NAME = "Fixture daily"
ID = "synthetic-opaque-id"
ROW = dict(name=NAME, hash=ID, limit_reset="daily", disabled=False, limit=50)
TOKEN = "fixture-token"


def anchor(rows):
    return project_pin.inventory_pin(json.dumps({"data": rows}), NAME)


class ProjectPinTest(unittest.TestCase):
    def test_both_admin_forms_agree_with_direct_reader_but_are_not_approval(self):
        pin = anchor([ROW])
        pages = [{"data": [{**ROW, "name": "Other", "hash": "other-id"}]}, {"data": [ROW]}]
        self.assertEqual(project_pin.inventory_pin(json.dumps(pages), NAME), pin)
        self.assertEqual(pin, period.key_id_fingerprint(ID, TOKEN))
        self.assertNotIn(ID, pin)

    def test_self_response_missing_identity_or_duplicate_inventory_never_select(self):
        for raw in ({"data": ROW}, {"data": []}, [ROW], {"data": [ROW], "next": 2},
                    {"data": [ROW, {**ROW, "name": NAME.lower(), "hash": "different"}]},
                    {"data": [ROW, {**ROW, "name": "Other"}]}):
            with self.subTest(shape=type(raw)), self.assertRaises(ValueError):
                project_pin.inventory_pin(json.dumps(raw), NAME)
        for fields in ({"name": "Other"}, {"hash": "sk-unsafe"}, {"hash": "x...x"},
                       {"hash": "***"}, {"hash": ""}, {"hash": "id "}, {"key": "token"},
                       {"disabled": True}, {"disabled": 0}, {"limit_reset": "monthly"}, {"limit": 0}):
            with self.subTest(keys=list(fields)), self.assertRaises(ValueError):
                anchor([{**ROW, **fields}])

    def test_missing_pin_is_a_free_stop(self):
        for bad in (None, False, "", "0" * 63, "z" * 64):
            fake = Fake()
            with self.assertRaises(period.StageFailure) as err:
                period.anchored_observation(TOKEN, bad, request=fake)
            self.assertEqual(err.exception.code, "project_pin_missing")
            self.assertFalse(fake.trace)

    def test_other_key_stops_before_credits_and_before_mcp(self):
        for value in (None, "wrong", ID + TOKEN):
            fake = Fake()
            if value is not None:
                fake.key["hash"] = value
            with self.assertRaises(period.StageFailure) as err:
                period.anchored_observation(TOKEN, anchor([ROW]), request=fake)
            self.assertEqual(err.exception.code, "project_key_mismatch")
            self.assertEqual(fake.trace, ["key"])

    def test_switch_after_mirror_stops_before_final_credits(self):
        fake = Fake()
        def wire(*args):
            data, sid = fake(*args)
            if args[1] == "key":
                data = dict(data, hash=ID if fake.trace.count("key") == 1 else "drift")
            return data, sid
        with self.assertRaises(period.StageFailure) as err:
            period.anchored_observation(TOKEN, anchor([ROW]), request=wire)
        self.assertEqual(err.exception.code, "project_key_mismatch")
        self.assertEqual(fake.trace.count("credits"), 1)
        self.assertEqual(fake.trace[-1], "key")

    def test_matching_identity_does_not_infer_daily_from_month_total_or_remaining(self):
        fake = Fake()
        fake.key.update(hash=ID, usage_monthly=0)
        del fake.key["usage_daily"]
        result = period.anchored_observation(TOKEN, anchor([ROW]), request=fake)
        self.assertTrue(result["independentProjectPinMatched"])
        self.assertEqual(result["status"], "hold_daily_reading_missing")
        self.assertIsNone(result["verifiedPeriodRemainderRub"])
        self.assertNotIn(ID, json.dumps(result))

    def test_full_agreement_still_has_no_authority(self):
        fake = Fake()
        fake.key.update(hash=ID)
        result = period.anchored_observation(TOKEN, anchor([ROW]), request=fake)
        self.assertEqual(result["status"], "daily_readings_agree")
        self.assertFalse(result.get("approval"))
        self.assertEqual(fake.trace.count("key"), 2)
        self.assertEqual(fake.trace.count("balance"), 1)

    def test_cli_writes_only_pin_no_overwrite_or_secrets_in_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "private-pin"
            log = io.StringIO()
            def invoke():
                buf = io.TextIOWrapper(io.BytesIO(json.dumps({"data": [ROW]}).encode()))
                with patch.object(sys, "stdin", buf), patch.object(sys, "argv", [
                        "tool", "--project", NAME, "--out", str(dest)]), \
                        redirect_stdout(log), redirect_stderr(log):
                    return project_pin.cli()
            self.assertEqual(invoke(), 0)
            self.assertEqual(dest.read_text(), anchor([ROW]))
            if os.name == "posix":
                self.assertEqual(dest.stat().st_mode & 0o077, 0)
            self.assertEqual(invoke(), 1)
            self.assertNotIn(anchor([ROW]), log.getvalue())
            self.assertNotIn(ID, log.getvalue())


if __name__ == "__main__":
    unittest.main()
