import json
import unittest
from decimal import Decimal
from dataclasses import replace

from src.editorial_memory import json_bytes
from src.editorial_zen_cloud import blob_sha
from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_pair_funding import benchmark_exposure, verified_observation
from src.editorial_zen_parallel import plan_hash


class WalletTest(unittest.TestCase):
    def setUp(self):
        self.files = {}
        for scene in ("t1-X", "t1-Y", "t1-Z", "t2-X", "t2-Y", "t2-Z"):
            self.files[scene + "-claim.json"] = json_bytes({"quoteRub": "7"})
            self.files[scene + "-billing.json"] = json_bytes({"costRub": "4", "quotedRub": "7"})
        self.files["t3-Y-claim.json"] = json_bytes({"quoteRub": "9"})
        self.pin = self.fingerprint(self.files)
        self.key = dict(disabled=False, limit_reset="daily", limit=400, limit_remaining=350,
                        usage_monthly=980, usage=1940, usage_daily=50)
        self.account = dict(balance_rub="175.187", key_limit_rub=dict(
            limit_rub=400, limit_remaining_rub=350, usage_rub=1940, usage_monthly_rub=980))

    @staticmethod
    def fingerprint(files):
        return plan_hash({name: blob_sha(raw) for name, raw in files.items()})

    def observation(self, **kwargs):
        sample = dict(key_raw=json_bytes({"data": self.key}), credits_raw=b'{"data":{"credits":175.187}}',
                      mcp_raw=json_bytes({"structuredContent": self.account}), observed_ms=12345,
                      daily_limit=300, day="2026-01-14", prior_room=99, known_other_today=22,
                      exposure=benchmark_exposure(self.files, self.pin, "40"))
        return verified_observation(**{**sample, **kwargs})

    def test_partial_and_full_debits_never_release_an_unconfirmed_maximum(self):
        # Day usage is 50, not lifetime 1940. The missing bill can account
        # for 0, 4, or all 9. Never subtract settled spend from credits again.
        for other in (17, 22, 26):
            result = self.observation(known_other_today=other)
            self.assertEqual(result.external_hold, Decimal(9))
            self.assertEqual(result.wallet.credits, Decimal("175.187"))
            self.assertEqual(result.wallet.key_remaining, Decimal(350))
        for other in (16, 27):
            with self.assertRaises(CoreBlocked):
                self.observation(known_other_today=other)

    def test_lost_new_or_ambiguous_claim_never_disappears(self):
        for leaf, raw in (("t3-Y-claim.json", None), ("t1-X-billing.json", None),
                          ("t3-Y-billing.json", json_bytes({"quotedRub": "9", "costRub": "5"})),
                          ("t2-X-claim.json", json_bytes({"quoteRub": "6"}))):
            changed = dict(self.files)
            if raw is None:
                del changed[leaf]
            else:
                changed[leaf] = raw
            with self.assertRaises(CoreBlocked):
                benchmark_exposure(changed, self.pin, 40)
        with self.assertRaises(CoreBlocked):
            benchmark_exposure(self.files, self.pin, 32)
        for leaf, raw in (("t3-Z-billing.json", json_bytes({"quotedRub": 5, "costRub": 2})),
                          ("t3-Y-claim.json", b'{"quoteRub":7,"quoteRub":0}'),
                          ("t3-Y-claim.json", b'{"quoteRub":false}'),
                          ("t2-X-billing.json", b'{"quotedRub":7,"costRub":7.000000000000000001}')):
            changed = {**self.files, leaf: raw}
            with self.assertRaises(CoreBlocked):
                benchmark_exposure(changed, self.fingerprint(changed), 40)

    def test_direct_mirror_and_period_must_agree(self):
        for patch in (dict(limit_reset="monthly"), dict(disabled=0), dict(usage_daily=49),
                      dict(limit_remaining="350.000000000001"), dict(usage=50), dict(usage_monthly=0)):
            with self.assertRaises(CoreBlocked):
                self.observation(key_raw=json_bytes({"data": {**self.key, **patch}}))
        for raw in (b'{"data":{"credits":175.186999999999999999}}', b'{"data":{"credits":null}}',
                    b'{"data":{"credits":"175.187"}}',
                    b'{"data":{"credits":175.187,"credits":175.187}}', b'{"data":{"credits":NaN}}'):
            with self.assertRaises(CoreBlocked):
                self.observation(credits_raw=raw)

    def test_receipt_identity_survives_repinning(self):
        # Synthetic independent runs can share prices and model names.
        files = {}
        for i, key in enumerate(("t1-X", "t2-X")):
            identity = dict(scene=key[:2], label=key[-1], model="fixture", run=str(i),
                            scope="test", base="a", commit=str(i), referenceSha256="b", maxRub="20")
            files[key + "-claim.json"] = json_bytes(dict(identity, quoteRub="7"))
            files[key + "-billing.json"] = json_bytes(dict(
                identity, quotedRub="7", costRub="4", generationId=f"fixture-{i}"))

        def verify(rows):
            return benchmark_exposure(rows, self.fingerprint(rows), 20)

        self.assertEqual(verify(files).settled, 8)
        self.assertEqual(verify(dict(reversed(files.items()))).settled, 8)
        with self.assertRaises(CoreBlocked):
            verify({**files, "t3-X-claim.json": json_bytes({"quoteRub": "1"})})
        name = "t2-X-billing.json"
        for field in (*identity, "generationId"):
            for value in (None, "unexpected" if field != "generationId" else "fixture-0"):
                with self.subTest(field=field, value=value), self.assertRaises(CoreBlocked):
                    bill = json.loads(files[name])
                    if value is None:
                        del bill[field]
                    else:
                        bill[field] = value
                    verify({**files, name: json_bytes(bill)})

    def test_impossible_grid_is_not_a_complete_inventory(self):
        for key in ("t3-W", "u3-Y"):
            rows = {**self.files, key + "-claim.json": json_bytes({"quoteRub": "1"})}
            with self.subTest(key=key), self.assertRaises(CoreBlocked):
                benchmark_exposure(rows, self.fingerprint(rows), 40)

    def test_malformed_provider_data_fails_closed(self):
        for data in (dict(day="2026-02-29"), dict(day="0000-01-01"),
                     dict(credits_raw=b'{"data":{"credits":1e9999999999999999999999}}'),
                     dict(mcp_raw=json.dumps({"content": [{"type": "text", "text": "\ud800"}]}).encode()),
                     dict(key_raw=json_bytes({"data": {**self.key, "error": "failed"}})),
                     dict(credits_raw=b'{"data":{"credits":175.187,"isError":true}}')):
            with self.subTest(data=data), self.assertRaises(CoreBlocked):
                self.observation(**data)
        self.assertEqual(self.observation(day="2028-02-29").wallet.day, "2028-02-29")

    def test_missing_identity_or_invalid_prior_amount_is_not_coverage(self):
        sample = benchmark_exposure(self.files, self.pin, "40")
        for row in (replace(sample, evidence_sha256=""), replace(sample, settled=Decimal("-1")),
                    replace(sample, held=Decimal("NaN")), replace(sample, held=False)):
            with self.assertRaises(CoreBlocked):
                self.observation(exposure=row)

    def test_one_consistent_balance_record(self):
        content = [{"type": "text", "text": json.dumps(self.account)}]
        for row in ({"content": content}, {"content": content, "structuredContent": self.account}):
            self.assertEqual(self.observation(mcp_raw=json_bytes(row)), self.observation())
        for row in ({"isError": True, "content": content}, {"content": content * 2},
                    {"structuredContent": None, "content": content},
                    {"structuredContent": {**self.account, "balance_rub": "176"}, "content": content}):
            with self.assertRaises(CoreBlocked):
                self.observation(mcp_raw=json_bytes(row))

    def test_native_key_shape_requires_exactly_one_mirror(self):
        native = dict(self.account)
        native["key"] = native.pop("key_limit_rub")
        self.assertEqual(self.observation(mcp_raw=json_bytes({"structuredContent": native})), self.observation())
        with self.assertRaises(CoreBlocked):
            self.observation(mcp_raw=json_bytes({"structuredContent": {**native, **self.account}}))

    def test_serialized_remainder_cannot_increase_headroom(self):
        key = dict(self.key)
        del key["usage_daily"]
        raw = json_bytes({"data": key})
        observed = self.observation(key_raw=raw, known_other_today="26.000000000000001")
        self.assertEqual(observed.rounding_hold, Decimal("1e-15"))
        self.assertEqual(observed.external_hold, Decimal(9))
        with self.assertRaises(CoreBlocked):
            self.observation(known_other_today="26.000000000000001")
        for value in ("26.00000000000004", "26.000000000001", "16.999999999999999"):
            with self.assertRaises(CoreBlocked):
                self.observation(key_raw=raw, known_other_today=value)

    def test_native_mirror_disagreement_cannot_get_rounding_relief(self):
        native = dict(self.account)
        native["key"] = native.pop("key_limit_rub")
        mirror = dict(native, key={**native["key"], "limit_remaining_rub": "350.000000000000001"})
        raw = json_bytes({"data": {k: v for k, v in self.key.items() if k != "usage_daily"}})
        for data in ({"structuredContent": mirror},
                     {"structuredContent": native, "content": [{"type": "text", "text": json.dumps(mirror)}]},
                     {"structuredContent": {"balance_rub": "175.187"}}):
            with self.assertRaises(CoreBlocked):
                self.observation(key_raw=raw, mcp_raw=json_bytes(data), known_other_today="26.000000000000001")
