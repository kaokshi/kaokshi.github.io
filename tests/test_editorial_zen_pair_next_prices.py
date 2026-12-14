"""Synthetic fixtures only, without an account, provider request or scheduler."""
from dataclasses import replace
from decimal import Decimal
import copy
from unittest import TestCase

from src import editorial_zen_pair_next_review as preview
from src import editorial_zen_pair_next_prices as routes
from src.editorial_memory import digest
from src.editorial_routerai_two_articles import SYSTEM, json_bytes
from src.editorial_zen_core import CoreBlocked


def _fixture():
    entries = []
    for tag in ("google-vertex", "google-ai-studio"):
        for suffix, outgoing in (("", 0.0009), ("/flex", 0.00045), ("/priority", 0.0018)):
            rates = dict(prompt=0.00015, completion=outgoing, internal_reasoning=outgoing, web_search=1.2,
                         audio=0.00032, image=0.00016, input_audio_cache=0.00003, input_cache_write=0.00001,
                         input_cache_read=0.00002)
            entries.append(dict(tag=tag+suffix, pricing=rates, pricing_units={
                k: "request" if k == "web_search" else "token" for k in rates},
                status=0, context_length=64000, max_completion_tokens=12000, variable_pricings=[],
                supported_parameters=["max_tokens", "reasoning"]))
    return {"data": {"id": preview.MODEL, "endpoints": entries}}


def _prices(prompt="0.00015", completion="0.0009"):
    return json_bytes({"id": preview.MODEL, "pricing": {"prompt": prompt, "completion": completion},
                       "pricing_units": {"prompt": "token", "completion": "token"}})


class TextRouteReview(TestCase):
    def setUp(self):
        def prompt(units):
            return "a" * (units - 256 - len(SYSTEM.encode()))
        prompts = prompt(18000), prompt(16000)
        self.pair = tuple(preview._preview(i, value, "low", ["synthetic", i]) for i, value in enumerate(prompts))
        self.bodies = tuple(preview._body(v, p.max_tokens, "low") for v, p in zip(prompts, self.pair))
        self.fix = _fixture()
        self.opts = {"ledger": "a"*40, "source_revision": "b"*40,
                     "expected_scenario": preview.scenario_pin(self.pair, "a"*40, "b"*40),
                     "raw_endpoints": json_bytes(self.fix), "expected_response_sha": digest(json_bytes(self.fix)),
                     "expected_price_sha": digest(_prices()), "observed_ms": 1000, "now_ms": 31000}

    def review(self, *, changed=None, pair=None, bodies=None, **extra):
        opts = self.opts.copy()
        if changed is not None:
            raw = json_bytes(changed)
            opts.update(raw_endpoints=raw, expected_response_sha=digest(raw))
        return routes.compare_routes(self.pair if pair is None else pair, self.bodies if bodies is None else bodies,
                                     **{**opts, **extra})

    def test_exact_quote_ignores_flex_and_priority_and_never_admits(self):
        snapshot = copy.deepcopy(self.fix)
        result = self.review()
        self.assertEqual(result.prices, _prices())
        self.assertEqual(result.estimates, (Decimal("5.94"), Decimal("8.88")))
        self.assertFalse(result.executable)
        self.assertEqual(snapshot, self.fix)

    def test_price_maxima_across_default_routes_include_cache_and_never_round_down(self):
        rows = self.fix["data"]["endpoints"]
        rows[0]["pricing"].update(completion=0.00091, internal_reasoning=0.00091)
        rows[3]["pricing"]["input_cache_write"] = 0.00016000001
        with self.assertRaisesRegex(CoreBlocked, "next_price_changed"):
            self.review(changed=self.fix)
        updated = _prices("0.00016000001", "0.00091")
        result = self.review(changed=self.fix, expected_price_sha=digest(updated))
        self.assertEqual(result.prices, updated)
        self.assertEqual(result.estimates, (Decimal("6.15600018"), Decimal("9.11200016")))

    def test_unknown_default_provider_partial_duplicate_or_lost_option_is_not_priced(self):
        for fault in ("duplicate", "omitted", "alternate", "unsupported", "unit", "tiers", "fee",
                      "negative", "nonnumeric", "boolean", "reasoning", "offline", "other_model"):
            with self.subTest(fault=fault), self.assertRaises(CoreBlocked):
                data = copy.deepcopy(self.fix)
                rows = data["data"]["endpoints"]
                row = rows[3]
                if fault == "duplicate":
                    row["tag"] = rows[0]["tag"]
                elif fault == "omitted":
                    rows.pop(3)
                elif fault == "alternate":
                    row["tag"] = "other"
                elif fault == "unsupported":
                    row["supported_parameters"].remove("max_tokens")
                elif fault == "unit":
                    row["pricing_units"]["prompt"] = "request"
                elif fault == "tiers":
                    row["variable_pricings"] = [{"threshold": 1000}]
                elif fault == "fee":
                    row["pricing"]["request"] = 1
                    row["pricing_units"]["request"] = "request"
                elif fault == "negative":
                    row["pricing"]["prompt"] = -0.01
                elif fault == "nonnumeric":
                    row["pricing"]["prompt"] = "0.00015"
                elif fault == "boolean":
                    row["pricing"]["input_cache_read"] = False
                elif fault == "reasoning":
                    row["pricing"]["internal_reasoning"] = 0.001
                elif fault == "offline":
                    row["status"] = -1
                elif fault == "other_model":
                    data["data"]["id"] = "different"
                self.review(changed=data)

    def test_each_endpoint_must_support_both_actual_inputs_and_outputs(self):
        for k, v in (("max_prompt_tokens", 17999), ("max_completion_tokens", 7199),
                     ("context_length", 23199), ("max_prompt_tokens", None)):
            candidate = copy.deepcopy(self.fix)
            candidate["data"]["endpoints"][3][k] = v
            with self.assertRaises(CoreBlocked):
                self.review(changed=candidate)

    def test_full_snapshot_price_and_clock_are_independent_pins(self):
        for changes in (dict(raw_endpoints=json_bytes(self.fix)+b" "), dict(expected_price_sha="f"*64),
                        dict(observed_ms=True), dict(now_ms=31001), dict(now_ms=999),
                        dict(expected_scenario=digest("other")), dict(ledger="c"*40)):
            with self.assertRaises(CoreBlocked):
                self.review(**changes)
        tampered = b'{"data": {},' + json_bytes(self.fix).lstrip()[1:]
        with self.assertRaises(CoreBlocked):
            self.review(raw_endpoints=tampered, expected_response_sha=digest(tampered))

    def test_declared_fingerprint_cannot_redirect_even_if_scenario_is_recomputed(self):
        for field, value in (("provider", {"only": ["google-vertex/priority"]}),
                             ("service_tier", "flex"), ("service_tier", "priority"),
                             ("tools", []), ("max_tokens", 7200), ("model", preview.MODEL + "@priority")):
            data = routes.decode_evidence(self.bodies[0])
            data["body"][field] = value
            body = json_bytes(data)
            pair = (replace(self.pair[0], request_sha=digest(body)), self.pair[1])
            with self.assertRaises(CoreBlocked):
                self.review(pair=pair, bodies=(body, self.bodies[1]),
                            expected_scenario=preview.scenario_pin(pair, "a"*40, "b"*40))
        wrong = (self.pair[0], replace(self.pair[1], units=300))
        with self.assertRaises(CoreBlocked):
            self.review(pair=wrong, expected_scenario=preview.scenario_pin(wrong, "a"*40, "b"*40))

    def test_unexpected_or_substituted_request_and_over_cap_rejected(self):
        for bodies in (self.bodies[:1], self.bodies[::-1], self.bodies + (b"{}",), tuple(map(bytearray, self.bodies))):
            with self.assertRaises(CoreBlocked):
                self.review(bodies=bodies)
        self.fix["data"]["endpoints"][0]["pricing"].update(completion=0.0011, internal_reasoning=0.0011)
        with self.assertRaisesRegex(CoreBlocked, "next_quote_over_cap"):
            self.review(changed=self.fix, expected_price_sha=digest(_prices(completion="0.0011")))
