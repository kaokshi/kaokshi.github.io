// The Worker and the Python pipeline must know the same channels and the same
// genres. A registry that drifts between the two runtimes would let a channel
// be planned in one and refused in the other.
import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {CHANNEL_REGISTRY, CHANNELS, GENRE_REGISTRY, PRIMARY_CHANNEL, channelGenre, channelsOfGenre} from "./editorial-channels.mjs";

const config = JSON.parse(readFileSync(new URL("../config/editorial_channels.json", import.meta.url), "utf8"));

test("the Worker registry and the Python registry are identical", () => {
 assert.equal(config.version, 1);
 assert.equal(config.primary, PRIMARY_CHANNEL);
 assert.deepEqual(config.channels.map(channel => ({
  key: channel.key, title: channel.title, studioTitle: channel.studioTitle,
  genre: channel.genre, enabled: channel.enabled, blurb: channel.blurb, accent: channel.accent,
 })), CHANNEL_REGISTRY.map(channel => ({...channel})));
 assert.deepEqual(Object.entries(config.genres).map(([key, rules]) => [key, {...rules}]),
                  Object.entries(GENRE_REGISTRY).map(([key, rules]) => [key, {...rules}]));
 assert.ok(CHANNELS.includes(PRIMARY_CHANNEL), "the primary channel is a registered channel");
});

test("every registered channel belongs to a known genre", () => {
 for (const channel of CHANNEL_REGISTRY) {
  assert.ok(Object.hasOwn(GENRE_REGISTRY, channel.genre), channel.key + " has an unknown genre");
  assert.ok(channel.key.length > 0 && channel.title.length > 0);
 }
});

test("a genre covers every channel that asks for it", () => {
 for (const genre of Object.keys(GENRE_REGISTRY)) {
  const members = channelsOfGenre(genre);
  assert.ok(members.length > 0, genre + " has no channel");
  for (const key of members) assert.equal(channelGenre(key), genre);
 }
});

test("a new channel joins a genre without a second list", () => {
 // The rules follow the genre, so a channel added to an existing genre needs
 // no change in the Worker modules that read the registry.
 assert.deepEqual(channelsOfGenre("science"), CHANNELS.filter(key => channelGenre(key) === "science"));
});
