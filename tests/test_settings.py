"""Checks for per-user settings (the configure page's server side). No network: TMDB, MDBList and the
catalogs are faked. Run: TMDB_API_KEY=x python3 -I tests/test_settings.py [path/to/drama_addon.py]"""
import base64
import contextvars
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ADDON = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "drama_addon.py")
spec = importlib.util.spec_from_file_location("addon", ADDON)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)

ok = True


def check(label, got, want):
    global ok
    ok &= got == want
    print("OK " if got == want else "BAD", label, "->", got if got == want else f"{got!r} (wanted {want!r})")


SEARCH = ["search-series", "search-movie"]  # in every manifest, last


def token(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


# --- decoding settings
full = d.decode_settings(token({
    "v": 1, "c": [{"i": "jp", "s": "an", "m": ""}, {"i": "kr", "s": "anup", "m": "p"}], "t": 0,
    "p": "custom", "u": "https://posters.example/{type}/{imdb_id?}/{tmdb_id}.jpg?s={shape}",
    "tk": "0123456789abcdef0123456789abcdef", "mk": "abcDEF123456",
}))
check("countries in the user's order", [c["id"] for c in full["countries"]], ["jp", "kr"])
check("lists from letters", (full["countries"][0]["series"], full["countries"][1]["movies"]), (["airing", "new"], ["popular"]))
check("top-rated row off", full["top"], False)
check("keys kept", (full["tmdb_key"], full["mdblist_key"]), ("0123456789abcdef0123456789abcdef", "abcDEF123456"))
check("template dropped unless custom", d.decode_settings(token({"v": 1, "c": [], "p": "tmdb", "u": "https://x/{tmdb_id}"}))["template"], "")
check("v4 TMDB token accepted", d.decode_settings(token({"v": 1, "c": [], "tk": "eyJ" + "a" * 40}))["tmdb_key"], "eyJ" + "a" * 40)

for label, data in [
    ("bad version", {"v": 2, "c": []}),
    ("unknown country", {"v": 1, "c": [{"i": "us", "s": "a"}]}),
    ("repeated country", {"v": 1, "c": [{"i": "kr", "s": "a"}, {"i": "kr", "s": "n"}]}),
    ("unknown list letter", {"v": 1, "c": [{"i": "kr", "s": "x"}]}),
    ("movie list letter 'a' (movies have no airing)", {"v": 1, "c": [{"i": "kr", "m": "a"}]}),
    ("unknown poster style", {"v": 1, "c": [], "p": "rpdb"}),
    ("custom without a link", {"v": 1, "c": [], "p": "custom"}),
    ("link without an id", {"v": 1, "c": [], "p": "custom", "u": "https://x/{type}.jpg"}),
    ("link with an unknown placeholder", {"v": 1, "c": [], "p": "custom", "u": "https://x/{tmdb_id}/{lang}.jpg"}),
    ("javascript: link", {"v": 1, "c": [], "p": "custom", "u": "javascript:alert(1)//{tmdb_id}"}),
    ("link with a quote", {"v": 1, "c": [], "p": "custom", "u": "https://x/\"{tmdb_id}"}),
    ("bad TMDB key", {"v": 1, "c": [], "tk": "nope"}),
    ("bad MDBList key", {"v": 1, "c": [], "mk": "a b"}),
]:
    try:
        d.decode_settings(token(data))
        check(f"refused: {label}", "accepted", "refused")
    except d.SettingsError:
        check(f"refused: {label}", "refused", "refused")
for label, raw in [("not base64 json", "abcdefgh"), ("bad characters", "abc+/def=="), ("too long", "a" * 3000)]:
    try:
        d.decode_settings(raw)
        check(f"refused: {label}", "accepted", "refused")
    except d.SettingsError:
        check(f"refused: {label}", "refused", "refused")

# --- manifest per settings
manifest = d.manifest_for(full)
check("manifest rows in order", [c["id"] for c in manifest["catalogs"]],
      ["jp-airing", "jp-new", "kr-airing", "kr-new", "kr-upcoming", "kr-popular", "kr-movie-popular", *SEARCH])
check("default manifest untouched", d.manifest_for(None) is d.MANIFEST, True)
check("no ownership signature unless it is set", "stremioAddonsConfig" in d.MANIFEST, False)
check("configurable", d.MANIFEST["behaviorHints"]["configurable"], True)
check("default settings = every row",
      len(d.manifest_for(d.default_settings())["catalogs"]), len(d.MANIFEST["catalogs"]))

check("plain manifest: trending, then the same 29 rows as before 1.10.0", [c["id"] for c in d.MANIFEST["catalogs"]],
      ["mdl-trending"] + [f"{p}-{k}" for p in ("kr", "cn", "jp", "th")
       for k in ("airing", "new", "upcoming", "popular", "movie-new", "movie-upcoming", "movie-popular")] + ["mdl-top", *SEARCH])
check("trending first when chosen, off in older links",
      [[c["id"] for c in d.manifest_for(d.decode_settings(token({"v": 1, "c": [], "t": 1, **w})))["catalogs"]] for w in ({"w": 1}, {})],
      [["mdl-trending", "mdl-top", *SEARCH], ["mdl-top", *SEARCH]])
split = d.decode_settings(token({"v": 1, "c": [{"i": i, "s": "a", "m": "n"} for i in ("chn", "tw", "hk", "ph")], "t": 0}))
check("separate countries", [(c["id"], c["name"]) for c in d.manifest_for(split)["catalogs"]][2:-2],
      [("tw-airing", "Taiwanese Drama · Airing now"), ("tw-movie-new", "Taiwanese Movies · New releases"),
       ("hk-airing", "Hong Kong Drama · Airing now"), ("hk-movie-new", "Hong Kong Movies · New releases"),
       ("ph-airing", "Filipino Drama · Airing now"), ("ph-movie-new", "Filipino Movies · New releases")])

# --- posters
art = {"tmdb": 320406, "imdb": "tt123", "type": "series", "poster": "/p.jpg"}
art_no_imdb = {**art, "imdb": None}
check("template filled", d.fill_template(full["template"], art, "poster"),
      "https://posters.example/series/tt123/320406.jpg?s=poster")
check("optional imdb left empty", d.fill_template(full["template"], art_no_imdb, "landscape"),
      "https://posters.example/series//320406.jpg?s=landscape")
check("{id} falls back to tmdb:", d.fill_template("https://x/{id}.jpg", art_no_imdb, "poster"), "https://x/tmdb:320406.jpg")
try:
    d.fill_template("https://x/{imdb_id}.jpg", art_no_imdb, "poster")
    check("required imdb missing raises", False, True)
except d.MissingId:
    check("required imdb missing raises", True, True)


def item():
    return {"poster": "https://pp/series/320406.jpg?shape=poster", "landscapePoster": "https://pp/landscape"}


x = item(); d.apply_poster(x, art, {"poster": "pp", "template": ""})
check("PostersPlus style keeps both", x, item())
x = item(); d.apply_poster(x, art, {"poster": "tmdb", "template": ""})
check("TMDB style", x, {"poster": "https://image.tmdb.org/t/p/w500/p.jpg"})
x = item(); d.apply_poster(x, art, {"poster": "custom", "template": "https://r/{imdb_id}.jpg"})
check("custom without {shape}: no landscape", x, {"poster": "https://r/tt123.jpg"})
x = item(); d.apply_poster(x, art_no_imdb, {"poster": "custom", "template": "https://r/{imdb_id}.jpg"})
check("custom needing a missing IMDb ID: TMDB poster", x, {"poster": "https://image.tmdb.org/t/p/w500/p.jpg"})
x = item(); d.apply_poster(x, art, full)
check("custom with {shape}: both", (x["poster"].endswith("s=poster"), x["landscapePoster"].endswith("s=landscape")), (True, True))

# --- ratings
record = {"ids": {"tmdb": 320406}, "ratings": [
    {"source": "imdb", "value": 8.123, "votes": 5000},
    {"source": "tomatoes", "value": 92, "votes": 40},
    {"source": "letterboxd", "value": 7.8, "score": 78, "votes": 900},
    {"source": "metacritic", "value": 0},
    {"source": "trakt", "value": 80, "votes": 3},
]}
check("rating summary", d.rating_summary(record),
      {"imdb": "8.1", "line": "IMDb 8.1 · Rotten Tomatoes 92% · Letterboxd 3.9"})
check("no ratings", d.rating_summary({"ratings": [{"source": "imdb", "value": 7, "votes": 2}]}), None)
d.cache_put(("mdbr", "show", 320406), d.rating_summary(record), 60)
x = {"description": "★ 7.4 · Episode 70 · MBC\n\nJudged as..."}
d.apply_ratings(x, art, "key")
check("ratings join the drama database line", x["description"],
      "★ 7.4 · Episode 70 · MBC · IMDb 8.1 · Rotten Tomatoes 92% · Letterboxd 3.9\n\nJudged as...")
check("imdbRating set", x["imdbRating"], "8.1")
x = {"description": "A story."}
d.apply_ratings(x, art, "key")
check("ratings as their own first line", x["description"], "IMDb 8.1 · Rotten Tomatoes 92% · Letterboxd 3.9\n\nA story.")
x = {"description": "A story."}
d.apply_ratings(x, {**art, "tmdb": 999}, "key")
check("unknown title queued, untouched", (x, ("show", 999) in d._pending_ratings.get("key", set())), ({"description": "A story."}, True))

# bulk fetch, then single lookups when bulk misbehaves
calls = []


def fake_call(method, path, key, payload=None):
    calls.append((method, path))
    if method == "POST" and fake_call.bulk_ok:
        return 200, [{"ids": {"tmdb": 5}, "ratings": [{"source": "imdb", "value": 7.0, "votes": 99}]}]
    if method == "POST":
        return 500, None
    return (200, {"ratings": [{"source": "imdb", "value": 6.0, "votes": 99}]}) if path.endswith("/6") else (404, None)


fake_call.bulk_ok = True
d.mdblist_call = fake_call
d.fetch_ratings("k", "show", [5, 77])
check("bulk: found title cached", d.cache_get(("mdbr", "show", 5))[1]["imdb"], "7.0")
check("bulk: missing title cached as none", d.cache_get(("mdbr", "show", 77)), (True, None))
fake_call.bulk_ok = False
calls.clear()
d.fetch_ratings("k", "show", [6, 8])
check("bulk failure: single lookups", calls, [("POST", "/tmdb/show"), ("GET", "/tmdb/show/6"), ("GET", "/tmdb/show/8")])
check("single lookup cached", d.cache_get(("mdbr", "show", 6))[1]["imdb"], "6.0")
calls.clear()
d.fetch_ratings("k", "show", [9])
check("bulk stays off for a while", calls, [("GET", "/tmdb/show/9")])

# --- personalize, redact
metas = [{"id": "tt123", "name": "A", "poster": "https://pp/x", "_art": art}]
check("default: _art dropped only", d.personalize(metas, None), [{"id": "tt123", "name": "A", "poster": "https://pp/x"}])
check("cache untouched by personalize", "_art" in metas[0], True)
check("redact", d.redact('"GET /drama/eyJ2IjoxfQabc/catalog/series/kr-new.json HTTP/1.1" 200'),
      '"GET /drama/<settings>/catalog/series/kr-new.json HTTP/1.1" 200')
check("redact hides searches", d.redact("GET /drama/eyJ2IjoxfQabc/catalog/movie/search-movie/search=my%20film&skip=20.json HTTP/1.1"),
      "GET /drama/<settings>/catalog/movie/search-movie/<search> HTTP/1.1")
check("redact leaves plain paths", d.redact("GET /drama/catalog/series/kr-new.json"), "GET /drama/catalog/series/kr-new.json")

# --- a user's TMDB key: tried first, server key when rejected, carried into worker threads
seen_keys = []


def fake_request(path, key, params):
    seen_keys.append(key)
    if key == "badkey0000000000000000000000000":
        raise d.TmdbKeyRejected(path)
    return {"key": key}


d._tmdb_request = fake_request
d.TMDB_KEY = "server"
token_var = d.TMDB_KEY_CONTEXT.set("userkey")
check("user key first", d.tmdb_json("/x"), {"key": "userkey"})
contexts = [contextvars.copy_context()]
result = []
thread = threading.Thread(target=lambda: result.append(contexts[0].run(d.tmdb_json, "/y")))
thread.start(); thread.join()
check("user key inside a worker thread", result, [{"key": "userkey"}])
d.TMDB_KEY_CONTEXT.reset(token_var)
check("no user key: server key", d.tmdb_json("/z"), {"key": "server"})
token_var = d.TMDB_KEY_CONTEXT.set("badkey0000000000000000000000000")
seen_keys.clear()
check("rejected user key: server key", (d.tmdb_json("/w"), seen_keys), ({"key": "server"}, ["badkey0000000000000000000000000", "server"]))
d.TMDB_KEY_CONTEXT.reset(token_var)

# --- routes, through a real server
real_web = d.WEB_DIR
web = tempfile.mkdtemp()
with open(os.path.join(web, "configure.html"), "w", encoding="utf-8") as f:
    f.write("<!doctype html><title>Configure</title>")
d.WEB_DIR = web
d._mdl_lists["kr-airing"] = [{"id": "tt123", "type": "series", "name": "Family Register",
                              "poster": "https://pp/series/320406.jpg?shape=poster",
                              "landscapePoster": "https://pp/l", "_art": art}]
server = d.ThreadingHTTPServer(("127.0.0.1", 0), d.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"


def get(path, method="GET", body=None):
    request = urllib.request.Request(base + path, data=body, method=method,
                                     headers={"Content-Type": "application/json"} if body else {})
    try:
        with urllib.request.urlopen(request) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


cfg = token({"v": 1, "c": [{"i": "kr", "s": "a", "m": ""}], "t": 0, "p": "tmdb"})
status, headers, raw = get("/drama/configure")
check("configure page", (status, headers.get("Referrer-Policy"), raw[:15]), (200, "no-referrer", b"<!doctype html>"))
check("configure page with settings", get(f"/drama/{cfg}/configure")[0], 200)
check("search engines: the page yes, someone's own link no",
      [get(p)[1].get("X-Robots-Tag") for p in ("/drama/configure", f"/drama/{cfg}/configure")], [None, "noindex"])
check("HEAD: headers without a body", [(s, int(h["Content-Length"]) > 0, b) for s, h, b in (get(p, "HEAD") for p in ("/drama/configure", "/drama/manifest.json", "/drama/logo.jpg"))],
      [(200, True, b"")] * 3)
check("/drama/ serves the page", get("/drama/")[0], 200)
page = open(os.path.join(real_web, "configure.html"), encoding="utf-8").read()
wanted = set(re.findall(r'(?:href|src)="(/drama/[^"?]+\.(?:js|css|jpg|svg))', page)) | {"/drama/static/config-core.js", "/drama/static/bg.jpg", "/drama/static/bg-small.jpg"}
check("every file the page uses is served", {path: get(path)[0] for path in wanted}, {path: 200 for path in wanted})
check("scripts have a script's type", get("/drama/static/configure.js")[1]["Content-Type"], "text/javascript; charset=utf-8")
check("nothing else from the folder", [get(p)[0] for p in ("/drama/static/../drama_addon.py", "/drama/static/%2e%2e/configure.html", "/drama/static/x")], [404] * 3)
status, _, raw = get(f"/drama/{cfg}/manifest.json")
check("configured manifest", (status, [c["id"] for c in json.loads(raw)["catalogs"]]), (200, ["kr-airing", *SEARCH]))
status, _, raw = get(f"/drama/{cfg}/catalog/series/kr-airing.json")
check("configured catalog: TMDB posters, no _art", json.loads(raw)["metas"],
      [{"id": "tt123", "type": "series", "name": "Family Register", "poster": "https://image.tmdb.org/t/p/w500/p.jpg"}])
status, _, raw = get("/drama/catalog/series/kr-airing.json")
check("plain catalog: PostersPlus, no _art", "_art" in json.loads(raw)["metas"][0] or json.loads(raw)["metas"][0]["poster"], "https://pp/series/320406.jpg?shape=poster")
status, _, raw = get("/drama/" + token({"v": 9}) + "/manifest.json")
check("bad settings: 400 with a reason", (status, b"can't be used" in raw), (400, True))
status, _, raw = get("/drama/api/samples")
check("samples", json.loads(raw)["titles"][0]["tmdbPoster"], "https://image.tmdb.org/t/p/w500/p.jpg")
d.check_mdblist_key = lambda key: {"ok": key == "goodkey123", "limit": 1000, "used": 12}
status, _, raw = get("/drama/api/check-mdblist", "POST", json.dumps({"key": "goodkey123"}).encode())
check("MDBList key check", json.loads(raw), {"ok": True, "limit": 1000, "used": 12})
check("check needs a body", get("/drama/api/check-mdblist", "POST", b"")[0], 400)
check("reserved word isn't settings", get("/drama/catalog/series/xx-new.json")[0], 404)
server.shutdown()

print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
