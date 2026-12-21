"""Checks for the weekly the drama database file (MDL_LISTS_FILE). No network: TMDB is faked.
Run: TMDB_API_KEY=x python3 -I tests/test_mdl_lists.py [path/to/drama_addon.py]"""
import datetime
import gzip
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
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
    print("OK " if got == want else "BAD", label, "" if got == want else f"-> {got!r} (wanted {want!r})")


today = datetime.date.today()


def day(offset):
    return (today + datetime.timedelta(days=offset)).strftime("%b %d, %Y")


check("ended yesterday", d.has_ended(f"{day(-30)} - {day(-1)}", today), True)
check("ends today: still airing", d.has_ended(f"{day(-30)} - {day(0)}", today), False)
check("no last day known", (d.has_ended(f"{day(-30)} - ?", today), d.has_ended(None, today)), (False, False))

ORIGINS = {"South Korea": "KR", "Japan": "JP", "China": "CN", "Hong Kong": "HK", "Taiwan": "TW", "Thailand": "TH", "Philippines": "PH"}
SHOWS = {  # slug -> (list, country, popularity, tags, last day)
    "1-popular": ("kr", "South Korea", "#10", [], 5),
    "2-less-popular": ("kr", "South Korea", "#900", [], 5),
    "3-ended": ("kr", "South Korea", "#5", [], -2),
    "4-web": ("kr", "South Korea", "#6", ["Short Length Series"], 5),
    "5-hk": ("hk", "Hong Kong", "#7", [], 5),
    "6-tw": ("tw", "Taiwan", "#8", [], 5),
    "7-unread": ("th", "Thailand", "#9", [], 5),
    "8-ph": ("ph", "Philippines", "#11", [], 5),
    "9-china": ("cn", "China", "#12", [], 5),
}


def saved(age_days=0, trending_days=0):
    made = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=age_days)
    lists = {f"airing/{c}": {"updated": made.isoformat(timespec="seconds"), "shows": []} for c in d.MDL_LISTS_COUNTRIES}
    for slug, (country, *_) in SHOWS.items():
        lists[f"airing/{country}"]["shows"].append({"slug": slug})
    lists["top"] = {"updated": made.isoformat(timespec="seconds"), "shows": [{"slug": "2-less-popular"}, {"slug": "3-ended"}]}
    lists["week/trending"] = {"updated": (made - datetime.timedelta(days=trending_days)).isoformat(timespec="seconds"),
                              "shows": [{"slug": s} for s in ("6-tw", "4-web", "7-unread", "1-popular", "8-ph")]}
    details = {slug: {"fetched": 0, "detail": {
        "title": f"Show {slug[0]} ({today.year})", "country": country, "native_title": None, "duration": "60 min.",
        "episodes": "16", "aired": f"{day(-20)} - {day(last)}", "original_network": "tvN",
        "score_details": "8.3 (scored by 714 users)", "popularity": popularity, "tags": tags,
        "genres": ["Romance", "Comedy"] if slug == "2-less-popular" else ["Crime"],
    }} for slug, (_, country, popularity, tags, last) in SHOWS.items() if slug != "7-unread"}
    # Popular romances: 1 has its own page saved, 4 is a web drama by its page, the others are known
    # from the list only.
    for country, numbers in {"kr": (4, *range(101, 130), 1), "cn": (9,), "hk": (5,)}.items():
        lists[f"genre/{country}/Romance"] = {"updated": "x", "shows": [
            {"slug": next((slug for slug in SHOWS if slug.startswith(f"{n}-")), f"{n}-listed"),
             "title": f"Show {n}", "year": today.year, "score": 9.1} for n in numbers]}
    return {"lists": lists, "details": details}


def write(data):
    with open(d.MDL_LISTS_FILE, "w", encoding="utf-8") as file:
        json.dump(data, file)


def fake_tmdb(path, **params):
    asked.append((path, params))
    if path == "/discover/movie":
        return {"total_pages": 1, "results": [{"id": 7, "title": "Film", "poster_path": "/p.jpg", "backdrop_path": "/b.jpg"}]}
    if path == "/search/tv":
        number = int(params["query"].split()[1])
        country = next((SHOWS[slug][1] for slug in SHOWS if slug.startswith(f"{number}-")), "South Korea")
        return {"results": [{"id": number, "name": params["query"], "origin_country": [ORIGINS[country]],
                             "first_air_date": f"{today.year}-01-01", "poster_path": "/p.jpg", "backdrop_path": "/b.jpg"}]}
    return {"type": "Scripted", "genres": [{"id": 18}], "networks": [{"name": "tvN"}], "episode_run_time": [60]}


def no_api(path):
    api_calls.append(path)
    raise d.UpstreamError("HTTP 402")


api_calls, asked = [], []
d.tmdb_json, d.mdl_json, d.fanart_for = fake_tmdb, no_api, lambda *args: None
d.MDL_LISTS_FILE = os.path.join(tempfile.mkdtemp(), "lists.json")


def names(lists, catalog_id):
    return [meta["name"] for meta in lists[catalog_id]]


write(saved())
lists, *_ = d.refresh_mdl_lists()
check("Korea: by popularity; ended and web dramas left out", names(lists, "kr-airing"), ["Show 1", "Show 2"])
check("old links: Hong Kong and Taiwan with China", names(lists, "cn-airing"), ["Show 5", "Show 6", "Show 9"])
check("and each on its own", [names(lists, f"{c}-airing") for c in ("chn", "tw", "hk", "ph")], [["Show 9"], ["Show 6"], ["Show 5"], ["Show 8"]])
check("a show without details is left out", names(lists, "th-airing"), [])
check("top rated keeps its order, ended shows too", names(lists, "mdl-top"), ["Show 2", "Show 3"])
check("trending: its own order, any country, no web dramas", names(lists, "mdl-trending"), ["Show 6", "Show 1", "Show 8"])
write(saved(trending_days=5))
check("trending over 4 days old: TMDB instead; the rest stays",
      (names(d.refresh_mdl_lists()[0], "mdl-trending"), len(d.refresh_mdl_lists()[0]["kr-airing"])), ([], 2))
write(saved())
d.refresh_mdl_lists()
check("score and network in the description", lists["kr-airing"][0]["description"], "★ 8.3 · tvN")
check("the unofficial API isn't asked", api_calls, [])
check("the lists' age is the file's", abs(time.time() - d._mdl_lists_from) < 60, True)


# --- logos
d.logo_brightness = lambda file_path: 0.9
d.tmdb_json = lambda path, **params: {"logos": [{"iso_639_1": "zh", "file_path": "/zh.png"}] if "zh" in params["include_image_language"] else []}
check("a Cantonese film gets its Chinese logo; a Japanese one doesn't",
      [d.tmdb_logo({"id": i, "original_language": lang}, "movie") for i, lang in ((1, "cn"), (2, "ja"))],
      ["https://image.tmdb.org/t/p/w500/zh.png", None])
d.tmdb_json = fake_tmdb

# --- genres
by_id = {c["id"]: {e["name"]: e.get("options") for e in c["extra"]} for c in d.MANIFEST["catalogs"]}
check("rows offering genres", sorted({i.split("-", 1)[1] for i, extra in by_id.items() if "genre" in extra}),
      ["airing", "movie-new", "movie-popular", "movie-upcoming", "popular", "top"])
check("Nuvio's genre and skip together", d.catalog_extra("genre=Sci-fi&skip=20"), (20, "Sci-fi"))
check("skip alone, nothing, something else", [d.catalog_extra(t) for t in ("skip=40", None, "search=x", "skip=x")],
      [(40, None), (0, None), None, None])

d._mdl_lists = lists
server = d.ThreadingHTTPServer(("127.0.0.1", 0), d.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


def get(path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/drama/catalog/{path}.json") as r:
            return [meta["name"] for meta in json.load(r)["metas"]]
    except urllib.error.HTTPError as error:
        return error.code


first, second = get("series/kr-popular/genre=Romance"), get("series/kr-popular/genre=Romance&skip=20")
check("popular romances: the drama database's order, web drama left out", first, [f"Show {n}" for n in range(101, 121)])
check("the next page", second, [f"Show {n}" for n in range(121, 130)] + ["Show 1"])
check("%26 between extras works too", get("series/kr-popular/genre=Romance%26skip=20"), second)
check("old links' China: all three countries", get("series/cn-popular/genre=Romance"), ["Show 9", "Show 5"])
check("China and Hong Kong on their own", [get(f"series/{c}-popular/genre=Romance") for c in ("chn", "hk")], [["Show 9"], ["Show 5"]])
check("airing by genre", [get(f"series/kr-airing/genre={g}") for g in ("Romance", "Crime", "Horror")], [["Show 2"], ["Show 1"], []])
check("top rated by genre", get("series/mdl-top/genre=Comedy"), ["Show 2"])
check("unknown genre: empty; unknown extra: 404", (get("series/kr-popular/genre=Nope"), get("series/kr-popular/search=x")), ([], 404))
check("a genre row without a list yet: empty", get("series/th-popular/genre=Romance"), [])
asked.clear()
check("movies by genre", get("movie/kr-movie-popular/genre=Romance"), ["Film"])
check("asks TMDB for that genre", asked[0][1]["with_genres"], 10749)
asked.clear()
get("movie/ph-movie-popular")
check("Philippine films: Vivamax left out", asked[0][1]["without_companies"], "149142|173083")
asked.clear()
get("movie/kr-movie-popular")
check("only there", "without_companies" in asked[0][1], False)
check("the plain movie row is kept apart", "with_genres" in asked[0][1], False)
with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/drama/catalog/series/kr-airing.json") as r:
    check("internal fields aren't sent", [k for k in json.load(r)["metas"][0] if k.startswith("_")], [])

# --- search, and scrolling far down (d.tmdb_json is replaced for these)
def film(i, **more):
    return {"id": i, "title": f"Film {i}", "name": f"Show {i}", "poster_path": "/p.jpg", "backdrop_path": "/b.jpg", **more}


def search_tmdb(path, **params):
    asked.append((path, params))
    if path == "/search/tv":
        return {"total_pages": 1, "results": [film(1, origin_country=["KR"]), film(2, origin_country=["US"]),
                film(3, origin_country=["JP"]), film(4, origin_country=["KR"], genre_ids=[10764]), film(5, origin_country=["KR"])]}
    if path == "/search/movie":
        return {"total_pages": 1, "results": [film(1, original_language="ko"), film(2, original_language="en"),
                film(3, original_language="tl"), film(4, original_language="tl"), film(5, original_language="cn")]}
    if path == "/movie/3":
        return {"production_companies": [{"id": 149142}]}
    if path == "/tv/5":
        return {"type": "Talk Show"}
    if path == "/tv/1":
        return {"type": "Scripted", "genres": [{"id": 18}], "networks": [{"name": "YouTube"}]}  # a web drama
    if path == "/tv/3":
        return {"type": "Scripted", "genres": [{"id": 18}]}
    if path == "/discover/movie":
        few = "vote_count.lte" in params
        if fail and params["page"] == 2 and not few:
            raise d.UpstreamError("down")
        first = (5000 if few else 1000) + params["page"] * 100
        return {"total_pages": 30 if few else 2, "results": [film(i) for i in range(first, first + 20)]}
    return {}


with d._cache_lock:
    d._cache.clear()
d.tmdb_json, fail = search_tmdb, False
check("search dramas: these countries, web dramas too, no reality or talk shows", get("series/search-series/search=x"), ["Show 1", "Show 3"])
check("search movies: by language, no softcore", get("movie/search-movie/search=x"), ["Film 1", "Film 4", "Film 5"])
asked.clear()
get("movie/search-movie/search=Me%20%26%20You%2F2%3F")
check("titles with & / and ? arrive whole", asked[0][1]["query"], "Me & You/2?")
asked.clear()
get("movie/search-movie/search=x")
check("the same search again: from memory", asked, [])
check("a search needs a title and the right type", (get("movie/search-movie"), get("series/search-movie/search=x")), (404, 404))
check("only the countries someone picked", [m["name"] for m in d.search_page("series", "x", 0, ["jp"])], ["Show 3"])
check("no countries, no search", d.search_page("series", "x", 0, []), [])

page = lambda skip: get(f"movie/jp-movie-popular/skip={skip}")
fail = True
check("TMDB fails halfway", (len(page(0)), page(20)), (20, 502))
fail = False
check("the page that failed isn't lost", page(20)[0], "Film 1200")
check("then titles with few votes", page(40)[0], "Film 5100")
page(300)
check("past the old limit of 400", (page(600)[0], len(page(620))), ("Film 7900", 20))
check("the end", page(640), [])
with d._cache_lock:
    d._cache.clear()
asked.clear()
check("a jump far down reads 25 pages at most", (page(1980), sum(p == "/discover/movie" for p, _ in asked)), ([], 25))
check("other rows still stop at 400", get("movie/jp-movie-new/skip=420"), [])
for i in range(4):
    d.cache_put(("catalog", f"big{i}"), {"metas": [0] * 5000}, 100 + i)
d.trim_lists(("catalog", "big0"))
check("too many titles in memory: the soonest to expire go", [d.cache_get(("catalog", f"big{i}"))[0] for i in range(4)], [True, False, True, True])
with d._cache_lock:
    d._cache.clear()
d.tmdb_json = fake_tmdb
server.shutdown()


# --- hosted by someone else: the lists come from MDL_LISTS_URL
class Download(io.BytesIO):
    headers = {"Content-Encoding": "gzip"}


lists_file, d.MDL_LISTS_FILE = d.MDL_LISTS_FILE, ""
real_open, downloads = urllib.request.urlopen, []


def download(request, timeout):
    downloads.append((request.full_url, request.get_header("Authorization")))
    return Download(gzip.compress(json.dumps(saved()).encode()))


urllib.request.urlopen = download
check("without a file: downloaded", (names(d.refresh_mdl_lists()[0], "kr-airing"), downloads), (["Show 1", "Show 2"], [(d.MDL_LISTS_URL, None)]))
lists_url, d.MDL_LISTS_URL = d.MDL_LISTS_URL, ""
api_calls.clear()
try:
    d.refresh_mdl_lists()
except d.UpstreamError:
    pass
check("switched off: nothing downloaded", (len(downloads), api_calls), (1, ["/api/calendar"]))
urllib.request.urlopen, d.MDL_LISTS_FILE, d.MDL_LISTS_URL = real_open, lists_file, lists_url


def falls_back(label):
    api_calls.clear()
    try:
        d.refresh_mdl_lists()
        check(label, "used", "refused")
    except d.UpstreamError:
        check(label, api_calls, ["/api/calendar"])


write(saved(age_days=11))
falls_back("a file over 10 days old: the API instead")
write({"lists": {}})
falls_back("an incomplete file: the API instead")
with open(d.MDL_LISTS_FILE, "w", encoding="utf-8") as file:
    file.write('{"lists": ')
falls_back("a broken file: the API instead")
os.remove(d.MDL_LISTS_FILE)
falls_back("no file: the API instead")

d._mdl_lists, d._mdl_lists_from = lists, time.time() - 9 * 86400
d.drop_old_mdl_lists()
check("lists 9 days old stay after a failure", d._mdl_lists is lists, True)
d._mdl_lists_from = time.time() - 11 * 86400
d.drop_old_mdl_lists()
check("lists 11 days old give way to TMDB", d._mdl_lists, {})

check("popular genres outlive the airing lists", bool(d._genre_lists), True)

print("ALL PASS" if ok else "FAILURES")
sys.exit(0 if ok else 1)
