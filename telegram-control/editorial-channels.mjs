// Single registry of editorial channels, shared with the Python pipeline.
//
// config/editorial_channels.json is the source of truth. This module mirrors it
// for the Worker, which cannot read the repository at runtime, and a test
// keeps the two identical. To add a channel: append one entry to the config,
// add the channel here, and extend the mirror test.
//
// The genre carries the editorial rules, so a second channel of the same genre
// inherits them without a second list of channel keys.
export const CHANNEL_REGISTRY = Object.freeze([
 Object.freeze({key: "science", title: "За гранью очевидного", studioTitle: "За гранью очевидного",
  genre: "science", enabled: true, blurb: "Наука, космос и необычные явления природы.", accent: "#79d0e8"}),
 Object.freeze({key: "legends", title: "Легенды тёмных улиц", studioTitle: "Легенды темных улиц",
  genre: "legends", enabled: true, blurb: "Авторские городские истории с холодком.", accent: "#c8a9dc"}),
 Object.freeze({key: "cinema", title: "Кадр за Кадром", studioTitle: "Кадр за Кадром",
  genre: "cinema", enabled: true, blurb: "Кино и детали, которые остаются после титров.", accent: "#e8bc6a"}),
]);

export const CHANNELS = Object.freeze(CHANNEL_REGISTRY.map(channel => channel.key));
export const PRIMARY_CHANNEL = CHANNELS[0];
export const GENRE_REGISTRY = Object.freeze({
 science: Object.freeze({label: "научно-популярный",
  mode: "Научпоп. Выбери тему из предложенного каталога первичных источников.",
  acceptsPhotos: true, acceptsDiagrams: true, acceptsIllustrations: true}),
 legends: Object.freeze({label: "художественная городская мистика",
  mode: "Оригинальная вымышленная городская мистика без псевдодокументальных ссылок.",
  acceptsPhotos: true, acceptsDiagrams: false, acceptsIllustrations: true}),
 cinema: Object.freeze({label: "кинообзор",
  mode: "Редакционный материал о фильме. Выбери фильм только из каталога проверенных кадров.",
  acceptsPhotos: true, acceptsDiagrams: false, acceptsIllustrations: false}),
});

export const channelEntry = key => CHANNEL_REGISTRY.find(channel => channel.key === key) || null;
export const channelTitle = key => channelEntry(key)?.title || null;
export const channelGenre = key => channelEntry(key)?.genre || null;
export const genreRules = key => GENRE_REGISTRY[channelGenre(key)] || null;
export const channelsOfGenre = name => CHANNELS.filter(key => channelGenre(key) === name);
export const isChannel = value => typeof value === "string" && CHANNELS.includes(value);
