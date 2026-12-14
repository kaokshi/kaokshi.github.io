"""Synthetic provider contract checks. No sockets or credentials."""
import json
import unittest
from unittest.mock import patch

from src.editorial_zen_core import CoreBlocked
from src.editorial_zen_pair_provider import _result, _request, balance_record


class ProviderTest(unittest.TestCase):
    def test_exact_result_in_arbitrary_position(self):
        for raw in (b'{"id":2,"jsonrpc":"2.0","result":{"x":1.234567890123456789}}',
                    b'  {"result" : {"x":1.234567890123456789}, "id": 2, "jsonrpc": "2.0"}\n'):
            self.assertEqual(_result(raw, 2), b'{"x":1.234567890123456789}')

    def test_reject_ambiguous_envelopes(self):
        for raw in (b'{"id":true,"jsonrpc":"2.0","result":{}}',
                    b'{"id":1,"id":1,"jsonrpc":"2.0","result":{}}',
                    b'{"id":1,"error":{},"jsonrpc":"2.0","result":{}}',
                    b'{"id":1,"jsonrpc":"2.0","result":{"n":1,"n":1}}'):
            with self.assertRaises(ValueError):
                _result(raw, 1)

    def test_no_inference_endpoint(self):
        with patch("http.client.HTTPSConnection") as conn:
            for path in ("chat/completions", "images", "mcp", "//other.host"):
                with self.assertRaises(CoreBlocked):
                    _request("fixture-token", path)
            conn.assert_not_called()

    def test_balance_only_after_total_usage_schema(self):
        for desc in ("daily usage", "total per period", "usage", "total usage"):
            tools = {"tools": [{"name": "get_balance", "inputSchema": {},
                     "outputSchema": {"properties": {"usage_rub": {"description": desc}}}}]}
            with patch("src.editorial_zen_pair_provider._request", side_effect=[
                    (b'{"protocolVersion":"2025-03-26"}', "test"), (b"", "test"),
                    (json.dumps(tools).encode(), "test"), (b"{}", "test")]) as get:
                if desc == "total usage":
                    self.assertEqual(balance_record("fixture-token"), b"{}")
                    self.assertEqual(get.call_args.kwargs["rpc"]["params"], {"name": "get_balance", "arguments": {}})
                    self.assertTrue(all(c.args == ("fixture-token", "mcp") for c in get.call_args_list))
                else:
                    with self.assertRaises(CoreBlocked):
                        balance_record("fixture-token")
                    self.assertEqual(get.call_count, 3)
