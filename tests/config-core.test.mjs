// Checks for web/static/config-core.js. Run: node tests/config-core.test.mjs
// It also prints settings tokens for the Python side to decode (tests/cross_check.py).
import * as core from "../web/static/config-core.js";

let ok = true;
const check = (label, got, want) => {
  const pass = JSON.stringify(got) === JSON.stringify(want);
  ok &&= pass;
  console.log(pass ? "OK " : "BAD", label, "->", pass ? JSON.stringify(got) : `${JSON.stringify(got)} (wanted ${JSON.stringify(want)})`);
};

const defaults = core.defaultSettings();
check("default rows", core.rowCount(defaults), 30);
check("off until chosen", defaults.countries.filter((c) => !c.enabled).map((c) => c.id), ["tw", "hk", "ph"]);
check("the link carries the settings", core.manifestUrl("https://h", defaults), `https://h/drama/${core.encodeSettings(defaults)}/manifest.json`);
const old = btoa(JSON.stringify({ v: 1, c: [{ i: "jp", s: "a", m: "" }, { i: "cn", s: "an", m: "p" }], t: 1, p: "pp" })).replace(/=+$/, "");
const opened = core.decodeSettings(old);
check("an old link's China opens as three countries", core.activeCountries(opened).map((c) => [c.id, c.series, c.movies]),
  [["jp", ["airing"], []], ...["chn", "tw", "hk"].map((id) => [id, ["airing", "new"], ["popular"]])]);
check("default summary", core.countrySummary(defaults), "K-Drama, C-Drama, J-Drama and Thai Drama");

let s = core.moveCountry(defaults, 3, 0);
s.countries[1].series = ["airing", "popular"];
s.countries[1].movies = [];
s.countries[2].enabled = false;
s.top = s.trending = false;
s.poster = "custom";
s.template = "https://posters.example/{type}/{imdb_id?}/{tmdb_id}.jpg?s={shape}";
s.tmdbKey = " 0123456789abcdef0123456789abcdef ";
s.mdblistKey = "abcDEF123456";
const token = core.encodeSettings(s);
check("token is base64url", /^[A-Za-z0-9_-]+$/.test(token), true);
const kept = core.decodeSettings(core.savedToken(s));
check("saving leaves the keys out, keeps the rest", [kept.tmdbKey, kept.mdblistKey, kept.template, core.rowCount(kept)], ["", "", s.template, core.rowCount(s)]);
const back = core.decodeSettings(token);
check("round trip: order, off country last", back.countries.map((c) => [c.id, c.enabled]), [["th", true], ["kr", true], ["jp", true], ["chn", false], ["tw", false], ["hk", false], ["ph", false]]);
check("round trip: lists", back.countries[1].series, ["airing", "popular"]);
check("round trip: keys trimmed", [back.tmdbKey, back.mdblistKey], ["0123456789abcdef0123456789abcdef", "abcDEF123456"]);
check("round trip: trending", [back.trending, core.decodeSettings(core.encodeSettings(defaults)).trending], [false, true]);
check("an older link: trending stays off", opened.trending, false);
check("extra rows", [core.extraRows(defaults), core.extraRows({ trending: true }), core.extraRows(s)], ["Trending and Top rated", "Trending", ""]);
check("round trip: rest", [back.top, back.poster, back.template], [false, "custom", s.template]);
check("rows (Thai 7 + Korea 2 + Japan 7, China off, no top row)", core.rowCount(s), 16);
check("summary", core.countrySummary(s), "Thai Drama, K-Drama and J-Drama");
check("app links", core.appLinks("https://h/drama/x/manifest.json"), { nuvio: "nuvio://h/drama/x/manifest.json", stremio: "stremio://h/drama/x/manifest.json" });

const title = { tmdb: 320406, imdb: "tt123", type: "series", tmdbPoster: "https://img/p.jpg", postersPlus: "https://pp/p.jpg" };
const noImdb = { ...title, imdb: null };
check("fill", core.fillTemplate(s.template, title, "poster"), "https://posters.example/series/tt123/320406.jpg?s=poster");
check("optional left empty", core.fillTemplate(s.template, noImdb, "landscape"), "https://posters.example/series//320406.jpg?s=landscape");
check("required missing", core.fillTemplate("https://x/{imdb_id}.jpg", noImdb, "poster"), null);
check("{id} falls back", core.fillTemplate("https://x/{id}.jpg", noImdb, "poster"), "https://x/tmdb:320406.jpg");
check("poster: PostersPlus", core.posterFor({ ...defaults }, title), "https://pp/p.jpg");
check("poster: TMDB", core.posterFor({ ...defaults, poster: "tmdb" }, title), "https://img/p.jpg");
check("poster: custom falls back to TMDB", core.posterFor({ ...defaults, poster: "custom", template: "https://x/{imdb_id}.jpg" }, noImdb), "https://img/p.jpg");
check("poster: bad custom link", core.posterFor({ ...defaults, poster: "custom", template: "nope" }, title), null);

for (const [label, value, want] of [
  ["empty", "", "Paste a poster link."],
  ["no scheme", "posters.example/{tmdb_id}", "Use an address that starts with https://."],
  ["no id", "https://x/{type}.jpg", "Add {tmdb_id}, {imdb_id} or {id} so each title gets its own poster."],
  ["unknown placeholder", "https://x/{tmdb_id}/{lang}", "Use only {tmdb_id}, {imdb_id}, {id}, {type} and {shape}."],
  ["fine", "https://x/{tmdb_id}.jpg", null],
]) check(`template: ${label}`, core.templateProblem(value), want);

check("key: tmdb fine", core.keyProblem("tmdb", "0123456789abcdef0123456789abcdef"), null);
check("key: tmdb v4", core.keyProblem("tmdb", "eyJ" + "a".repeat(40)), null);
check("key: tmdb bad", core.keyProblem("tmdb", "hello").startsWith("A TMDB key"), true);
check("key: mdblist bad", core.keyProblem("mdblist", "a b").startsWith("An MDBList key"), true);
check("key: empty is fine", core.keyProblem("mdblist", ""), null);

let none = core.defaultSettings();
none.countries.forEach((c) => (c.series = []));
none.countries.forEach((c) => (c.movies = []));
check("a country with no lists counts as off", core.activeCountries(none).length, 0);

// Tokens for the Python side to decode the same way.
console.log("TOKEN", token);
console.log("TOKEN", core.encodeSettings(core.defaultSettings()));
console.log(ok ? "ALL PASS" : "FAILURES");
process.exit(ok ? 0 : 1);
