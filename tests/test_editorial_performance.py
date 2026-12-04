import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from contextvars import copy_context
from unittest.mock import patch

from src.editorial_performance import measure, profile_execution, timed


class PerformanceTest(unittest.TestCase):
    def test_scoped_profile_aggregates_workers_and_does_not_log_arguments(self):
        @timed("fixture")
        def work(secret):
            return secret

        @profile_execution
        def execute(secret, *, target):
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = [pool.submit(copy_context().run, work, secret) for _ in range(7)]
                return [f.result() for f in results]

        out = io.StringIO()
        with patch.dict(os.environ, {"ZEN_CORE_PROFILE": "true"}), redirect_stdout(out):
            self.assertEqual(execute("do-not-log-this", target="images"), ["do-not-log-this"] * 7)
        self.assertNotIn("do-not-log-this", out.getvalue())
        record = json.loads(out.getvalue())
        self.assertEqual(record["stage"], "images")
        self.assertEqual(record["metrics"]["fixture"]["count"], 7)
        self.assertTrue(record["inclusiveOverlapping"])
        self.assertGreaterEqual(record["wallSeconds"], 0)

    def test_disabled_profile_does_not_emit_and_failure_is_preserved(self):
        @profile_execution
        def execute(*, target):
            with measure("failure"):
                raise ValueError("fixture failure")

        for enabled in ("false", "true"):
            out = io.StringIO()
            with patch.dict(os.environ, {"ZEN_CORE_PROFILE": enabled}), redirect_stdout(out):
                with self.assertRaisesRegex(ValueError, "fixture failure"):
                    execute(target="qa")
            if enabled == "true":
                self.assertEqual(json.loads(out.getvalue())["metrics"]["failure"]["count"], 1)
            else:
                self.assertEqual(out.getvalue(), "")
