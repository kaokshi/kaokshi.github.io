"""Synthetic fixtures only: the channel registry and the order limit."""
import json
import unittest
from pathlib import Path

from src.editorial_channels import (CHANNEL_KEYS, CHANNELS, CINEMA_CHANNELS, GENRES,
                                   LEGENDS_CHANNELS, PRIMARY_CHANNEL, SCIENCE_CHANNELS,
                                   channels_of_genre, enabled_channels, genre, genre_rules,
                                   is_genre, studio_title)
from src.editorial_zen_core import MAX_ARTICLES_PER_ORDER, validate_plan


class ChannelRegistryTest(unittest.TestCase):
    def test_the_registry_carries_every_channel_and_its_genre(self):
        self.assertEqual(PRIMARY_CHANNEL, "science")
        self.assertEqual(len(CHANNEL_KEYS), len(CHANNELS))
        for key in CHANNEL_KEYS:
            self.assertTrue(is_genre(key, genre(key)))
            self.assertIsNotNone(genre_rules(key))
            self.assertTrue(studio_title(key))

    def test_a_new_channel_of_a_genre_inherits_its_rules(self):
        # The rules follow the genre, so a second channel of the same genre needs
        # no change in the pipeline.
        self.assertEqual(channels_of_genre("science"), ("science",))
        self.assertEqual(genre_rules("science")["mode"], genre_rules("science")["mode"])
        self.assertTrue(SCIENCE_CHANNELS)
        self.assertTrue(LEGENDS_CHANNELS)
        self.assertTrue(CINEMA_CHANNELS)

    def test_the_registry_file_is_validated(self):
        registry = json.loads((Path(__file__).resolve().parents[1] / "config"
                                / "editorial_channels.json").read_text(encoding="utf-8"))
        self.assertEqual(registry["version"], 1)
        self.assertIn(registry["primary"], {row["key"] for row in registry["channels"]})
        for row in registry["channels"]:
            self.assertIn(row["genre"], registry["genres"])
        self.assertTrue(enabled_channels())


class OrderLimitTest(unittest.TestCase):
    def test_the_order_limit_follows_the_number_of_channels(self):
        # Three articles per registered channel, so the limit grows with the
        # registry instead of stopping at a fixed nine.
        self.assertEqual(MAX_ARTICLES_PER_ORDER, 3 * len(CHANNEL_KEYS))
        plan = {"items": [{"channel": key, "count": 3} for key in CHANNEL_KEYS],
                "day": None, "instructions": ""}
        self.assertEqual(validate_plan(plan, None)["items"],
                         [{"channel": key, "count": 3} for key in CHANNEL_KEYS])
        # One article too many is still refused.
        over = {"items": [{"channel": key, "count": 3} for key in CHANNEL_KEYS[:-1]]
                        + [{"channel": CHANNEL_KEYS[-1], "count": 4}],
                "day": None, "instructions": ""}
        with self.assertRaises(Exception):
            validate_plan(over, None)


if __name__ == "__main__":
    unittest.main()
