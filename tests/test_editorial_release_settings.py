"""config/site.json must actually drive the release scope and triage threshold.

The file carries auto_release_active_channels and auto_release_risk_threshold.
The routing module used to ignore both and use hardcoded constants, so a
configuration change had no effect on what could be released.
"""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import editorial_auto_route as route


class ReleaseSettingsTests(unittest.TestCase):
    def write_config(self, settings):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "site.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        return path

    def read_settings(self, path):
        with patch.object(route, "SITE_CONFIG", path):
            return route.release_settings()

    def test_shipped_config_matches_the_module_constants(self):
        active, paused, threshold = route.release_settings()
        self.assertEqual(set(active), {"legends", "science"})
        self.assertEqual(set(paused), {"cinema"})
        self.assertEqual(threshold, 20)

    def test_configured_channels_replace_the_defaults(self):
        path = self.write_config({"auto_release_active_channels": ["cinema", "legends"],
                                  "auto_release_risk_threshold": 35})
        active, paused, threshold = self.read_settings(path)
        self.assertEqual(set(active), {"cinema", "legends"})
        self.assertEqual(set(paused), {"science"})
        self.assertEqual(threshold, 35)

    def test_a_malformed_channel_list_does_not_widen_the_release_scope(self):
        path = self.write_config({"auto_release_active_channels": ["legends", "unknown"],
                                  "auto_release_risk_threshold": 50})
        active, _, threshold = self.read_settings(path)
        self.assertEqual(set(active), {"legends", "science"})
        self.assertEqual(threshold, 50)

    def test_an_out_of_range_threshold_falls_back_to_the_default(self):
        path = self.write_config({"auto_release_risk_threshold": 500})
        _, _, threshold = self.read_settings(path)
        self.assertEqual(threshold, 20)

    def test_a_missing_config_falls_back_to_the_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "absent.json"
            active, paused, threshold = self.read_settings(missing)
            self.assertEqual(set(active), {"legends", "science"})
            self.assertEqual(set(paused), {"cinema"})
            self.assertEqual(threshold, 20)

    def test_a_paused_channel_is_never_a_release_candidate(self):
        result = route.decide({"slug": "cinema-test", "channel": "cinema"},
                               {"status": "completed", "report_ref": "x"})
        self.assertIn("channel_paused_or_unknown", result["blockers"])


if __name__ == "__main__":
    unittest.main()
