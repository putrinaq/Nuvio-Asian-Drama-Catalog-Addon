// The configure page's settings model: no DOM here, so Node can test it (tests/config-core.test.mjs).
// It writes the same compact settings the server reads (decode_settings in drama_addon.py).

// "cn" was China, Taiwan and Hong Kong together. The server still serves it to links made before
// 1.10.0; here such a link opens as the three countries (decodeSettings).
export const COUNTRIES = [
  { id: "kr", code: "KR", name: "South Korea", short: "K-Drama" },
  { id: "chn", code: "CN", name: "China", short: "C-Drama" },
  { id: "jp", code: "JP", name: "Japan", short: "J-Drama" },
  { id: "th", code: "TH", name: "Thailand", short: "Thai Drama" },
  { id: "tw", code: "TW", name: "Taiwan", short: "Taiwanese Drama", off: true },
  { id: "hk", code: "HK", name: "Hong Kong", short: "Hong Kong Drama", off: true },
  { id: "ph", code: "PH", name: "Philippines", short: "Filipino Drama", off: true },
];
const OLD_CHINA = ["chn", "tw", "hk"];

export const SERIES_LISTS = [
  { id: "airing", letter: "a", label: "Airing now" },
  { id: "new", letter: "n", label: "New" },
  { id: "upcoming", letter: "u", label: "Upcoming" },
  { id: "popular", letter: "p", label: "Popular" },
];

export const MOVIE_LISTS = [
  { id: "new", letter: "n", label: "New" },
  { id: "upcoming", letter: "u", label: "Upcoming" },
  { id: "popular", letter: "p", label: "Popular" },
];

export const POSTER_MODES = ["pp", "tmdb", "custom"];
const PLACEHOLDER = /\{(tmdb_id|imdb_id|id|type|shape)(\??)\}/g;
const TMDB_KEY = /^(?:[0-9a-fA-F]{32}|eyJ[A-Za-z0-9_.\-]{20,1000})$/;
const MDBLIST_KEY = /^[A-Za-z0-9]{8,64}$/;

export function defaultSettings() {
  return {
    countries: COUNTRIES.map((c) => ({
      id: c.id,
      enabled: !c.off,
      series: SERIES_LISTS.map((l) => l.id),
      movies: MOVIE_LISTS.map((l) => l.id),
    })),
    trending: true,
    top: true,
    poster: "pp",
    template: "",
    tmdbKey: "",
    mdblistKey: "",
  };
}

function base64url(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromBase64url(token) {
  const padded = token.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (token.length % 4)) % 4);
  const binary = atob(padded);
  return new TextDecoder().decode(Uint8Array.from(binary, (ch) => ch.charCodeAt(0)));
}

/** A country counts as on only with at least one list. */
export function activeCountries(settings) {
  return settings.countries.filter((c) => c.enabled && (c.series.length || c.movies.length));
}

export function encodeSettings(settings) {
  const data = {
    v: 1,
    c: activeCountries(settings).map((c) => ({
      i: c.id,
      s: SERIES_LISTS.filter((l) => c.series.includes(l.id)).map((l) => l.letter).join(""),
      m: MOVIE_LISTS.filter((l) => c.movies.includes(l.id)).map((l) => l.letter).join(""),
    })),
    t: settings.top ? 1 : 0,
    p: settings.poster,
  };
  if (settings.trending) data.w = 1;
  if (settings.poster === "custom" && settings.template.trim()) data.u = settings.template.trim();
  if (settings.tmdbKey.trim()) data.tk = settings.tmdbKey.trim();
  if (settings.mdblistKey.trim()) data.mk = settings.mdblistKey.trim();
  return base64url(JSON.stringify(data));
}

/** Settings from an install link's <settings> segment. Countries it leaves out come back off. */
export function decodeSettings(token) {
  const data = JSON.parse(fromBase64url(token));
  if (!data || data.v !== 1 || !Array.isArray(data.c)) throw new Error("unknown settings");
  const settings = defaultSettings();
  const entries = data.c.flatMap((entry) => (entry.i === "cn" ? OLD_CHINA.map((i) => ({ ...entry, i })) : [entry]));
  const listed = entries.map((entry) => {
    const country = settings.countries.find((c) => c.id === entry.i);
    if (!country) throw new Error("unknown country");
    country.enabled = true;
    country.series = SERIES_LISTS.filter((l) => String(entry.s || "").includes(l.letter)).map((l) => l.id);
    country.movies = MOVIE_LISTS.filter((l) => String(entry.m || "").includes(l.letter)).map((l) => l.id);
    return country;
  });
  const unlisted = settings.countries.filter((c) => !listed.includes(c));
  unlisted.forEach((c) => (c.enabled = false));
  settings.countries = [...listed, ...unlisted];
  settings.top = data.t !== 0;
  settings.trending = data.w === 1;  // links from before 1.12.0 don't have it: off
  settings.poster = POSTER_MODES.includes(data.p) ? data.p : "pp";
  settings.template = typeof data.u === "string" ? data.u : "";
  settings.tmdbKey = typeof data.tk === "string" ? data.tk : "";
  settings.mdblistKey = typeof data.mk === "string" ? data.mk : "";
  return settings;
}

/** What the Save button keeps in the browser: everything but the keys, which stay in the link only. */
export function savedToken(settings) {
  return encodeSettings({ ...settings, tmdbKey: "", mdblistKey: "" });
}

export function rowCount(settings) {
  return activeCountries(settings).reduce((sum, c) => sum + c.series.length + c.movies.length, 0) + (settings.top ? 1 : 0) + (settings.trending ? 1 : 0);
}

/** The install link. (The plain /drama/manifest.json has the old combined China rows, so it isn't used here.) */
export function manifestUrl(origin, settings) {
  return `${origin}/drama/${encodeSettings(settings)}/manifest.json`;
}

export function appLinks(manifest) {
  const bare = manifest.replace(/^https?:\/\//, "");
  return { nuvio: `nuvio://${bare}`, stremio: `stremio://${bare}` };
}

/** Why a poster link can't be used, or null. The server checks the same (validate_template). */
export function templateProblem(template) {
  const value = template.trim();
  if (!value) return "Paste a poster link.";
  if (value.length > 600 || !/^https?:\/\/[^\s"'<>\\]+$/.test(value)) return "Use an address that starts with https://.";
  const names = [...value.matchAll(PLACEHOLDER)].map((m) => m[1]);
  if (!names.some((n) => ["tmdb_id", "imdb_id", "id"].includes(n))) return "Add {tmdb_id}, {imdb_id} or {id} so each title gets its own poster.";
  if (/[{}]/.test(value.replace(PLACEHOLDER, ""))) return "Use only {tmdb_id}, {imdb_id}, {id}, {type} and {shape}.";
  return null;
}

/** A poster link for one title (shape "poster" or "landscape"); null when it needs an ID the title lacks. */
export function fillTemplate(template, title, shape) {
  const values = {
    tmdb_id: String(title.tmdb),
    imdb_id: title.imdb || "",
    id: title.imdb || `tmdb:${title.tmdb}`,
    type: title.type,
    shape,
  };
  let missing = false;
  const url = template.trim().replace(PLACEHOLDER, (_, name, optional) => {
    const value = values[name];
    if (!value && !optional) missing = true;
    return encodeURIComponent(value).replace(/%3A/gi, ":");
  });
  return missing ? null : url;
}

/** The poster a title gets under these settings (the preview shows what the addon will send). */
export function posterFor(settings, title) {
  if (settings.poster === "tmdb") return title.tmdbPoster;
  if (settings.poster === "custom") {
    if (templateProblem(settings.template)) return null;
    return fillTemplate(settings.template, title, "poster") || title.tmdbPoster;
  }
  return title.postersPlus;
}

export function keyProblem(kind, key) {
  const value = key.trim();
  if (!value) return null;
  if (kind === "tmdb" && !TMDB_KEY.test(value)) return "A TMDB key is 32 letters and numbers, or a long read access token starting with eyJ.";
  if (kind === "mdblist" && !MDBLIST_KEY.test(value)) return "An MDBList key is letters and numbers only.";
  return null;
}

/** "K-Drama, C-Drama and Thai Drama" style summary of the countries that are on. */
export function countrySummary(settings) {
  const names = activeCountries(settings).map((c) => COUNTRIES.find((x) => x.id === c.id).short);
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** "Trending and Top rated": the rows that belong to no country. */
export function extraRows(settings) {
  return [settings.trending && "Trending", settings.top && "Top rated"].filter(Boolean).join(" and ");
}

export function moveCountry(settings, from, to) {
  const countries = [...settings.countries];
  const [moved] = countries.splice(from, 1);
  countries.splice(to, 0, moved);
  return { ...settings, countries };
}
