// Dzen Studio view of the shared editorial channel registry.
// To connect a new channel: add it to config/editorial_channels.json and to
// telegram-control/editorial-channels.mjs (a test keeps them identical), add its statistics
// route to the DZEN_STUDIO_ROUTES secret and enroll the account that owns it once:
// node scripts/zen_studio_enroll.mjs enroll <key>.
// Each channel may live on its own Yandex account; a channel without its own session uses the
// primary channel's session (the case of several channels on one account).
import {CHANNEL_REGISTRY} from "./editorial-channels.mjs";

// The Studio registry is the shared one: a new editorial channel has Studio
// statistics too, so it must not need a second list.
export const STUDIO_CHANNEL_REGISTRY = Object.freeze(CHANNEL_REGISTRY.map(channel =>
 Object.freeze({key: channel.key, title: channel.studioTitle})));
export const STUDIO_CHANNELS = Object.freeze(STUDIO_CHANNEL_REGISTRY.map(channel => channel.key));
export const PRIMARY_CHANNEL = STUDIO_CHANNELS[0];
export const validChannel = value => typeof value === "string" && STUDIO_CHANNELS.includes(value);
export const channelTitle = key => STUDIO_CHANNEL_REGISTRY.find(channel => channel.key === key)?.title || null;
// Storage key of the encrypted session used for a channel; the primary keeps the original key.
export const vaultKey = channel => channel === PRIMARY_CHANNEL ? "vault" : "vault:" + channel;
