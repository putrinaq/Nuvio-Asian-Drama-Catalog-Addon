#!/usr/bin/env python3
"""A Stremio-style catalog addon of current Asian dramas and movies, from the drama database and TMDB.

    GET /drama/manifest.json
    GET /drama/catalog/<series|movie>/<catalog id>.json
    GET /drama/catalog/<series|movie>/<catalog id>/genre=<genre>&skip=<n>.json   (either or both)
    GET /drama/catalog/<series|movie>/search-<series|movie>/search=<title>&skip=<n>.json
    GET /drama/configure                    the configure page (web/configure.html)
    GET /drama/<settings>/...               the same, with one user's settings (see "Per-user settings")

For Korea, China/Taiwan, Japan and Thailand it lists what is airing now, new releases, upcoming
premieres and popular shows, plus the drama database's top-rated dramas; and new, upcoming and popular
movies (China there also covers Hong Kong).

"Airing now", "Trending" and "Top rated" come from saved lists of a drama database (MDL_LISTS_FILE, or
downloaded from MDL_LISTS_URL), else from another source of them if MDL_API_URL is set. Every show is matched to TMDB by title, year
and country, because Nuvio and other addons need a TMDB or IMDb ID; shows that don't match are
left out. That source is refreshed in the background, and while it is unavailable "Airing now"
falls back to TMDB. The other lists come from TMDB directly.

Variety, talk, reality, news, kids, documentary and animated shows are left out, so the lists stay
dramas, and so are web dramas and vertical "short dramas" (see web_drama_reason); animated, documentary and concert films are left out of the movie lists. Items carry their IMDb ID when TMDB knows it (so every other addon understands them),
otherwise "tmdb:<id>", which Nuvio resolves itself.

Posters come from PostersPlus (POSTERSPLUS_URL) and logos from fanart.tv through the logo helper on
this server (LOGO_HELPER_URL, /opt/fanart-logo), else TMDB's own (new shows rarely have a fan-made
one yet); an item carries a logo only when one of them has it.
Backgrounds, which Nuvio's home hero shows, are the sharpest wide image there is: TMDB's
full-size backdrop, else a fanart.tv background, else (series) a TMDB episode still, else the
full-size TMDB poster. PostersPlus landscape images are sent as landscapePoster for wide cards only:
they carry baked-in badges and titles, and for new titles are often a blank card.

TMDB_API_KEY (a v3 key or a v4 read token) comes from the environment and never leaves this server;
a user's own TMDB key, from their settings, is tried first for their requests.
"""

import base64
import collections
import contextvars
import datetime
import gzip
import io
import json
import statistics
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
LISTEN_HOST = os.environ.get("LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "5341"))
BASE_PATH = "/drama"

CATALOG_TTL = 3 * 3600
IDS_TTL = 7 * 24 * 3600
MAX_CACHE_ENTRIES = 20000
MAX_SKIP = 400  # 20 TMDB pages deep is plenty for "latest" lists
# The popular rows go on into everything else TMDB has: tens of thousands of titles for some
# countries, so there is a limit. Search reaches the rest.
MAX_SKIP_POPULAR = 2000
MAX_PAGES_PER_REQUEST = 25  # TMDB pages one request may read, however far down it asks to start
MAX_LISTED = 12000  # titles kept in memory over all lists (about 2.5 KB each, of 128 MB)
SEARCH_TTL = 1800
MAX_SEARCH_PAGES = 5  # TMDB pages read to find 20 titles from these countries
PAGE_SIZE = 20  # TMDB's fixed page size
UPSTREAM_TIMEOUT = 10
USER_AGENT = "asian-drama-catalog/1.0"
# Full size: the home hero spans the whole window, and w1280 is visibly soft at 1920 wide.
TMDB_ORIGINAL = "https://image.tmdb.org/t/p/original"
POSTERSPLUS_URL = os.environ.get(
    "POSTERSPLUS_URL", "https://postersplus.elfhosted.com/p/clean_notch"
).rstrip("/")
LOGO_HELPER_URL = os.environ.get("LOGO_HELPER_URL", "http://127.0.0.1:5340").rstrip("/")
LOGO_TTL = 3 * 24 * 3600
NO_LOGO_TTL = 12 * 3600
# Fallback backgrounds (only titles TMDB has no backdrop for): new ones may appear soon.
BACKGROUND_TTL = 24 * 3600

MDL_API_URL = os.environ.get("MDL_API_URL", "").rstrip("/")  # optional: another source of the same lists
# The drama database's lists and show details, collected elsewhere about once a week:
#     {"lists": {"airing/<kr|jp|cn|hk|tw|th|ph>" | "top" | "week/trending": {"updated": ISO time, "shows": [{"slug": ...}]}},
#      "genre/<country>/<genre>": {"shows": [{"slug", "title", "year", "score"}]} are optional lists,
#      "details": {<slug>: {"detail": {MDL_DETAIL_FIELDS..., "aired": "Dec 11, 2026 - Dec 25, 2026"}}}}
MDL_LISTS_FILE = os.environ.get("MDL_LISTS_FILE", "").strip()
# Without that file, the same lists are downloaded from the author's server every MDL_REFRESH, so
# someone hosting this addon never has to collect them from the drama database. Set it empty to not do so.
MDL_LISTS_URL = os.environ.get("MDL_LISTS_URL", "https://nuvio.putrinaqibah.com/drama/data/lists.json").strip()
MAX_LISTS_BYTES = 20_000_000
MDL_LISTS_COUNTRIES = ("kr", "jp", "cn", "tw", "hk", "th", "ph")
# The drama database's lists older than this are dropped, and those rows come from TMDB instead.
MDL_LISTS_MAX_AGE = 10 * 24 * 3600
MDL_TRENDING_MAX_AGE = 4 * 24 * 3600  # collected daily
MDL_REFRESH = 6 * 3600
MDL_RETRY = 30 * 60
MDL_TIMEOUT = 30
# A free hobby service: keep the load on it light.
MDL_WORKERS = 3
MDL_MATCH_TTL = 7 * 24 * 3600
MDL_NO_MATCH_TTL = 24 * 3600
# The drama database details are kept on disk (systemd StateDirectory), so a restart doesn't fetch every
# show again from the free API. Scores and popularity drift, so they are refreshed every 3 days.
STATE_DIR = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
MDL_DETAILS_FILE = os.path.join(STATE_DIR, "mdl_details.json") if STATE_DIR else None
MDL_DETAIL_TTL = 3 * 24 * 3600
MDL_DETAIL_FIELDS = (
    "title", "country", "native_title", "also_known_as", "score_details", "popularity", "original_network",
    "tags", "duration", "episodes",
)

# Animation, documentary, kids, news, reality, talk: not dramas.
EXCLUDED_GENRES = "16|99|10762|10763|10764|10767"
EXCLUDED_GENRE_IDS = {int(genre) for genre in EXCLUDED_GENRES.split("|")}
# Web dramas and vertical short dramas (the 1-3 minute phone-screen series), kept out of the
# drama lists. Matched against TMDB's lower-cased keyword and network names; see web_drama_reason.
SHORT_FORM_KEYWORDS = {
    "vertical drama", "vertical series", "vertical format", "short drama", "short length series",
    "mini drama", "micro drama", "microdrama", "short-form series",
}
# Apps that only carry short-form or web dramas.
WEB_DRAMA_NETWORKS = {
    "vigloo", "shortime", "lezhin snack", "reelshort", "dramabox", "shortmax", "flextv",
    "goodshort", "moboreels", "dramawave", "netshort", "kalos tv", "flickreels", "topshort",
    "hongguo", "heavenly", "sukfilm", "likey", "naver clip",
}
# Only scripted shows are listed. TMDB leaves many Korean variety shows without any genre (and
# typed "Scripted"), so a Korean show also needs a drama genre, in every list: every genre-less show on
# The drama database's Korean calendar was a variety show (Miss Trot For You, Boss in the Mirror). Not for
# other countries: brand-new Japanese and Thai dramas often have no TMDB genre yet (The Employee,
# Built in Love); the drama database's own tags catch the variety shows there.
DRAMA_TYPES = {"scripted", "miniseries"}
DISCOVER_TV_TYPES = "2|4"  # TMDB's ids for Miniseries | Scripted
DRAMA_GENRES = "18|35|80|9648|10765|10759|10768|10751|10766|37"
GENRE_REQUIRED_COUNTRIES = {"kr"}
# Web platforms: a show that airs only on these is a web drama. (Thai GMMTV dramas also post to
# YouTube, beside their TV channel, so YouTube alone isn't enough.)
WEB_ONLY_NETWORKS = {"youtube", "tiktok", "douyin", "kuaishou", "naver tv", "v live"}
MICRO_EPISODE_MINUTES = 10
# Korean and Thai TV dramas run 45-70 minutes, so shorter episodes there mean a web drama. Not
# applied to Japan (NHK's 15-minute morning dramas, 24-minute late-night ones) or China, nor is
# TMDB's "web series" keyword, which it also gives China's big streaming dramas.
SHORT_EPISODE_MINUTES = {"kr": 20, "th": 20}
WEB_SERIES_KEYWORD_COUNTRIES = {"kr", "th"}

# The drama database's own tags, which its users apply to web dramas more carefully than TMDB's keywords,
# but not the same way everywhere (measured on 337 shows): "Web Series" also covers China's normal
# 45-minute streaming dramas and Japan's streaming seasons, and "Short Length Series" covers
# Japan's 15-minute NHK morning dramas. So, per country:
MDL_VERTICAL_TAG = "filmed vertically"
# The drama database tags that say a show isn't a drama at all.
MDL_NON_DRAMA_TAGS = {
    "variety show", "outdoor variety show", "music show", "quiz show", "reality show", "talk show",
    "cooking show", "game show", "dating show", "survival show", "audition show", "travel show",
    "sketch comedy",
}
# TMDB keywords that say the same (Gag Concert is typed "Scripted" with genre Comedy). Only format
# words: TMDB keywords describe a story too, and "reality show" is a keyword of Final Table, a drama
# about a cooking competition.
NON_DRAMA_KEYWORDS = {"sketch comedy", "gag comedy"}
MDL_WEB_TAGS = {
    "kr": {"web series", "short length series"},
    "th": {"web series", "short length series"},
    "cn": {"short length series"},
    "jp": set(),
    "ph": {"short length series"},
}
# The drama database episode length (minutes) at or under which a show is a web drama. Only for shows of
# 4+ episodes: the drama database lists epilogues and specials separately, and they match the main show.
MDL_SHORT_MINUTES = {"kr": 19, "th": 19, "cn": 10, "jp": 12, "ph": 10}
# The drama database also tags Korean streaming originals "Web Series" (Take Charge of My Heart: Netflix,
# 63 minutes); Korean web dramas run 7-25. So there the tag counts below this length only.
MDL_WEB_SERIES_MAX_MINUTES = {"kr": 40}
# The drama database lists every Korean and Thai drama, web dramas included. A show it doesn't have, that
# TMDB has no episode length for either, is an app-only vertical drama.
MDL_REQUIRED_COUNTRIES = {"kr", "th"}
MDL_MIN_EPISODES = 4
# Looking TMDB-list shows up on the drama database (only those TMDB says too little about).
MDL_CHECK_INTERVAL = 60
MDL_VERDICT_TTL = 3 * 24 * 3600

# Animation, documentary, music (concert films): kept out of the movie lists the same way.
EXCLUDED_MOVIE_GENRES = "16|99|10402"

# Philippine lists on TMDB are full of softcore films that it doesn't mark as adult. Nearly all are by
# Vivamax (its film and series companies); the keywords are "softcore", "erotic movie", "sexploitation".
PH_WITHOUT = {"without_companies": "149142|173083", "without_keywords": "155477|190370|10053"}

# The drama database country -> (catalog id prefix, TMDB origin country).
MDL_COUNTRIES = {
    "South Korea": ("kr", "KR"),
    "Korea": ("kr", "KR"),
    "China": ("cn", "CN"),
    "Taiwan": ("cn", "TW"),
    "Hong Kong": ("cn", "HK"),
    "Japan": ("jp", "JP"),
    "Thailand": ("th", "TH"),
    "Philippines": ("ph", "PH"),
}
# "cn" is China, Taiwan and Hong Kong in one set of rows: the plain manifest's, and every link made
# before 1.10.0, so it must stay. The configure page offers the three separately, as these prefixes;
# they share the "cn" web-drama rules.
SPLIT_CHINA = {"CN": "chn", "TW": "tw", "HK": "hk"}
RULE_GROUPS = {prefix: "cn" for prefix in SPLIT_CHINA.values()}
# The plain manifest's countries. The others are only in links made on the configure page.
DEFAULT_COUNTRIES = ("kr", "cn", "jp", "th")

COUNTRIES = (
    # (catalog id prefix, label, TMDB origin countries, original languages)
    ("kr", "K-Drama", "KR", "ko"),
    ("cn", "C-Drama", "CN|TW", "zh"),
    ("jp", "J-Drama", "JP", "ja"),
    ("th", "Thai Drama", "TH", "th"),
    ("chn", "C-Drama", "CN", "zh"),
    ("tw", "Taiwanese Drama", "TW", "zh"),
    ("hk", "Hong Kong Drama", "HK", "cn|zh"),
    ("ph", "Filipino Drama", "PH", "tl"),
)
LISTS = (
    # (catalog id suffix, label)
    ("airing", "Airing now"),
    ("new", "New releases"),
    ("upcoming", "Upcoming"),
    ("popular", "Popular"),
)
MOVIE_COUNTRIES = (
    # (catalog id prefix, label, TMDB origin countries, original languages; "cn" is Cantonese)
    ("kr", "Korean Movies", "KR", "ko"),
    ("cn", "Chinese Movies", "CN|TW|HK", "zh|cn"),
    ("jp", "Japanese Movies", "JP", "ja"),
    ("th", "Thai Movies", "TH", "th"),
    ("chn", "Chinese Movies", "CN", "zh"),
    ("tw", "Taiwanese Movies", "TW", "zh"),
    ("hk", "Hong Kong Movies", "HK", "cn|zh"),
    ("ph", "Filipino Movies", "PH", "tl"),
)
MOVIE_LISTS = tuple(entry for entry in LISTS if entry[0] != "airing")
# Catalog id -> (name, Stremio type, TMDB origin countries, original languages, list kind).
CATALOGS = {
    **{
        f"{prefix}-{suffix}": (f"{label} · {list_label}", "series", countries, languages, suffix)
        for prefix, label, countries, languages in COUNTRIES
        for suffix, list_label in LISTS
    },
    **{
        f"{prefix}-movie-{suffix}": (f"{label} · {list_label}", "movie", countries, languages, suffix)
        for prefix, label, countries, languages in MOVIE_COUNTRIES
        for suffix, list_label in MOVIE_LISTS
    },
}
# Served only from the drama database; there is no TMDB equivalent.
MDL_TOP_CATALOG = "mdl-top"
MDL_TRENDING_CATALOG = "mdl-trending"
MDL_ONLY_CATALOGS = {MDL_TOP_CATALOG: "Asian Drama · Top rated",
                     MDL_TRENDING_CATALOG: "Asian Drama · Trending this week"}
# While the drama database's list is unavailable, the row is TMDB's highest-rated dramas of all four
# countries instead (the drama database's community API has been disabled by its host before).
CATALOGS[MDL_TOP_CATALOG] = (
    MDL_ONLY_CATALOGS[MDL_TOP_CATALOG], "series", "KR|CN|TW|HK|JP|TH", "ko|zh|cn|ja|th", "top",
)
# Likewise, TMDB's most popular of the recent dramas airing now.
CATALOGS[MDL_TRENDING_CATALOG] = (
    MDL_ONLY_CATALOGS[MDL_TRENDING_CATALOG], "series", "KR|CN|TW|HK|JP|TH|PH", "ko|zh|cn|ja|th|tl", "trending",
)

# Genres to filter by (Nuvio's Discover). Dramas use the drama database's: TMDB has no romance, historical
# or medical genre for series. So only rows whose shows come from the drama database's file offer them:
# airing, top rated, and popular (which then lists the drama database's most popular of that genre).
SERIES_GENRES = (
    "Romance", "Comedy", "Historical", "Fantasy", "Action", "Crime", "Mystery", "Thriller",
    "Melodrama", "Medical", "Supernatural", "Family", "Youth", "Law", "Horror", "Sci-fi",
)
MOVIE_GENRES = {  # TMDB's movie genres
    "Romance": 10749, "Comedy": 35, "Drama": 18, "Action": 28, "Crime": 80, "Mystery": 9648,
    "Thriller": 53, "Horror": 27, "Fantasy": 14, "Sci-fi": 878, "Historical": 36, "Family": 10751,
    "Adventure": 12, "War": 10752,
}


def genres_for(catalog_id):
    _name, media, *_, kind = CATALOGS[catalog_id]
    if media == "movie":
        return tuple(MOVIE_GENRES)
    return SERIES_GENRES if kind in ("airing", "popular", "top") else ()


# Search only: "isRequired" keeps them off the home screen and out of Discover.
SEARCH_CATALOGS = {"search-series": ("Asian Dramas", "series"), "search-movie": ("Asian Movies", "movie")}


def search_entries():
    return [{"type": media, "id": catalog_id, "name": name,
             "extra": [{"name": "search", "isRequired": True}, {"name": "skip"}]}
            for catalog_id, (name, media) in SEARCH_CATALOGS.items()]


def catalog_entry(catalog_id):
    name, media = CATALOGS[catalog_id][:2]
    extra = [{"name": "skip"}]
    if genres_for(catalog_id):
        extra.append({"name": "genre", "options": list(genres_for(catalog_id))})
    return {"type": media, "id": catalog_id, "name": name, "extra": extra}


MANIFEST = {
    "id": "com.putrinaqibah.asian-drama",
    "version": "1.13.4",
    "name": "Asian Drama & Movies",
    # Served by nginx straight from /opt/drama-addon/logo.jpg (512x512).
    "logo": "https://nuvio.putrinaqibah.com/drama/logo.jpg",
    "description": "Airing now, new, upcoming and popular dramas and movies from Korea, "
    "China/Taiwan/Hong Kong, Japan and Thailand. "
    "Configure it to pick countries (the Philippines too), rows, poster style and your own keys.",
    "resources": ["catalog"],
    "types": ["series", "movie"],
    "idPrefixes": ["tt", "tmdb:"],
    # What's trending, then each country's dramas and movies (K-Drama, Korean Movies, C-Drama, ...),
    # then the top rated of all countries.
    "catalogs": [
        catalog_entry(MDL_TRENDING_CATALOG),
        *(
            catalog_entry(catalog_id)
            for prefix in DEFAULT_COUNTRIES
            for media in ("series", "movie")
            for catalog_id, entry in CATALOGS.items()
            if entry[1] == media and catalog_id.startswith(f"{prefix}-")
        ),
        catalog_entry(MDL_TOP_CATALOG),
        *search_entries(),
    ],
    "behaviorHints": {"configurable": True, "configurationRequired": False},
}
# Proves to stremio-addons.net who owns the addon listed there. Only set on the server it lists.
STREMIO_ADDONS_SIGNATURE = os.environ.get("STREMIO_ADDONS_SIGNATURE", "").strip()
if STREMIO_ADDONS_SIGNATURE:
    MANIFEST["stremioAddonsConfig"] = {"issuer": "https://stremio-addons.net", "signature": STREMIO_ADDONS_SIGNATURE}


class UpstreamError(Exception):
    """TMDB failed; nothing is cached so the next request tries again."""


_cache = {}
_cache_lock = threading.Lock()


def cache_get(key):
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None or entry[0] < time.monotonic():
            _cache.pop(key, None)
            return False, None
        return True, entry[1]


def cache_put(key, value, ttl):
    with _cache_lock:
        if len(_cache) >= MAX_CACHE_ENTRIES:
            now = time.monotonic()
            for stale in [k for k, (expires, _) in _cache.items() if expires < now]:
                del _cache[stale]
            if len(_cache) >= MAX_CACHE_ENTRIES:
                _cache.clear()
        _cache[key] = (time.monotonic() + ttl, value)


def trim_lists(keep):
    """Drop the lists that expire soonest once all of them together hold over MAX_LISTED titles."""
    with _cache_lock:
        lists = sorted((expires, key, len(value["metas"])) for key, (expires, value) in _cache.items()
                       if key[0] in ("catalog", "genre", "search") and key != keep)
        total = sum(size for *_, size in lists)
        for _expires, key, size in lists:
            if total <= MAX_LISTED:
                break
            del _cache[key]
            total -= size


# The TMDB key of the user whose request this is (their settings), if they added one.
TMDB_KEY_CONTEXT = contextvars.ContextVar("tmdb_key", default="")


class TmdbKeyRejected(Exception):
    """TMDB answered 401: the key is wrong or revoked."""


def tmdb_json(path, **params):
    """TMDB's answer, with the requesting user's key if they gave one (else, or if TMDB rejects it,
    this server's), so a bad key never empties a list."""
    user_key = TMDB_KEY_CONTEXT.get()
    if user_key and user_key != TMDB_KEY:
        try:
            return _tmdb_request(path, user_key, dict(params))
        except TmdbKeyRejected:
            pass
    try:
        return _tmdb_request(path, TMDB_KEY, dict(params))
    except TmdbKeyRejected as error:
        raise UpstreamError(f"HTTP 401 for {path}") from error


def _tmdb_request(path, key, params):
    headers = {"User-Agent": USER_AGENT}
    if key.startswith("eyJ"):  # v4 read access token
        headers["Authorization"] = f"Bearer {key}"
    else:
        params["api_key"] = key
    url = f"https://api.themoviedb.org/3{path}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        if error.code == 401:
            raise TmdbKeyRejected(path) from error
        raise UpstreamError(f"HTTP {error.code} for {path}") from error
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise UpstreamError(f"{path}: {error}") from error


def discover_params(media, countries, languages, kind, today, require_genre=False):
    params = {
        "language": "en-US",
        "with_origin_country": countries,
        "with_original_language": languages,
        "include_adult": "false",
    }
    if countries == "PH":
        params.update(PH_WITHOUT)
    if media == "movie":
        params["without_genres"] = EXCLUDED_MOVIE_GENRES
        params["include_video"] = "false"
        if kind == "new":
            params["primary_release_date.gte"] = (today - datetime.timedelta(days=120)).isoformat()
            params["primary_release_date.lte"] = today.isoformat()
        elif kind == "upcoming":
            params["primary_release_date.gte"] = (today + datetime.timedelta(days=1)).isoformat()
        else:  # popular
            params["vote_count.gte"] = "20"
        params["sort_by"] = "popularity.desc"
        return params

    params["without_genres"] = EXCLUDED_GENRES
    if require_genre:
        params["with_genres"] = DRAMA_GENRES
    params["with_type"] = DISCOVER_TV_TYPES
    params["include_null_first_air_dates"] = "false"
    if kind in ("airing", "trending"):
        # An episode aired in the last week or airs in the next one.
        params["air_date.gte"] = (today - datetime.timedelta(days=7)).isoformat()
        params["air_date.lte"] = (today + datetime.timedelta(days=7)).isoformat()
        if kind == "trending":  # not the shows that have run for years, nor ones hardly anyone knows
            params["first_air_date.gte"] = (today - datetime.timedelta(days=180)).isoformat()
            params["vote_count.gte"] = "5"
        params["sort_by"] = "popularity.desc"
    elif kind == "new":
        params["first_air_date.gte"] = (today - datetime.timedelta(days=120)).isoformat()
        params["first_air_date.lte"] = today.isoformat()
        params["sort_by"] = "popularity.desc"
    elif kind == "upcoming":
        params["first_air_date.gte"] = (today + datetime.timedelta(days=1)).isoformat()
        params["sort_by"] = "popularity.desc"
    elif kind == "top":
        params["sort_by"] = "vote_average.desc"
        params["vote_count.gte"] = "300"
    else:  # popular
        params["sort_by"] = "popularity.desc"
        params["vote_count.gte"] = "20"
    return params


def tv_info(tmdb_id):
    """What the series checks need from TMDB, in one call: IMDb ID, networks, keywords, episode length."""
    cached, value = cache_get(("tvinfo", tmdb_id))
    if cached:
        return value
    details = tmdb_json(f"/tv/{tmdb_id}", append_to_response="external_ids,keywords") or {}
    runtimes = list(details.get("episode_run_time") or [])
    for episode in ("last_episode_to_air", "next_episode_to_air"):
        if (details.get(episode) or {}).get("runtime"):
            runtimes.append(details[episode]["runtime"])
    value = {
        "imdb_id": (details.get("external_ids") or {}).get("imdb_id") or None,
        "networks": [n["name"].lower() for n in details.get("networks") or [] if n.get("name")],
        "keywords": [k["name"].lower() for k in (details.get("keywords") or {}).get("results") or []],
        "runtime": statistics.median(runtimes) if runtimes else None,
        "type": (details.get("type") or "").lower(),
        "genres": [g["id"] for g in details.get("genres") or [] if g.get("id")],
    }
    cache_put(("tvinfo", tmdb_id), value, IDS_TTL)
    return value


def non_drama_reason(info, require_genre):
    """Why a series (its tv_info) is a variety, reality or talk show..., or None if it's a drama."""
    if info["type"] and info["type"] not in DRAMA_TYPES:
        return f"not a drama (TMDB type '{info['type']}')"
    if require_genre and not info["genres"]:
        return "no genre on TMDB (variety shows and unlisted web content)"
    if EXCLUDED_GENRE_IDS.intersection(info["genres"]):
        return "not a drama on TMDB (variety, reality, talk...)"
    show_type = sorted(NON_DRAMA_KEYWORDS.intersection(info["keywords"]))
    if show_type:
        return f"not a drama (TMDB keyword '{show_type[0]}')"
    return None


def web_drama_reason(tmdb_id, group, require_genre=None):
    """Why a series is a web drama, vertical short drama or no drama at all, or None if it's fine.

    group is the catalog's country prefix (kr, cn, jp, th). require_genre defaults to the TMDB-list
    rule (GENRE_REQUIRED_COUNTRIES); the drama database lists pass False.
    """
    if require_genre is None:
        require_genre = group in GENRE_REQUIRED_COUNTRIES
    info = tv_info(tmdb_id)
    reason = non_drama_reason(info, require_genre)
    if reason:
        return reason
    tags = sorted(SHORT_FORM_KEYWORDS.intersection(info["keywords"]))
    if tags:
        return f"tagged '{tags[0]}'"
    apps = sorted(WEB_DRAMA_NETWORKS.intersection(info["networks"]))
    if apps:
        return f"on {apps[0]}"
    if info["networks"] and set(info["networks"]) <= WEB_ONLY_NETWORKS:
        return f"only on {info['networks'][0]}"
    runtime = info["runtime"]
    if runtime is not None and runtime <= MICRO_EPISODE_MINUTES:
        return f"{runtime:g}-minute episodes"
    if runtime is not None and runtime < SHORT_EPISODE_MINUTES.get(group, 0):
        return f"{runtime:g}-minute episodes"
    if group in WEB_SERIES_KEYWORD_COUNTRIES and "web series" in info["keywords"]:
        return "tagged 'web series'"
    return None


def imdb_id_for(tmdb_id, media="series"):
    if media != "movie":
        return tv_info(tmdb_id)["imdb_id"]
    tmdb_type = "movie"
    cached, value = cache_get(("imdb", tmdb_type, tmdb_id))
    if cached:
        return value
    ids = tmdb_json(f"/{tmdb_type}/{tmdb_id}/external_ids") or {}
    value = ids.get("imdb_id") or None
    cache_put(("imdb", tmdb_type, tmdb_id), value, IDS_TTL)
    return value


class _KeepRedirect(urllib.request.HTTPRedirectHandler):
    """Report a redirect instead of following it: the logo helper's Location is the logo URL."""

    def redirect_request(self, *args, **kwargs):
        return None


_no_redirects = urllib.request.build_opener(_KeepRedirect)


def fanart_for(art, media, art_id):
    """The fanart.tv image URL ("logo" or "background") for a title, or None when there is none.

    A helper failure isn't cached, so the image turns up on a later request.
    """
    cached, value = cache_get((art, media, art_id))
    if cached:
        return value
    try:
        _no_redirects.open(f"{LOGO_HELPER_URL}/{art}/{media}/{urllib.parse.quote(art_id)}",
                           timeout=UPSTREAM_TIMEOUT).close()
        value = None
    except urllib.error.HTTPError as error:
        if error.code in (301, 302, 303, 307, 308):
            value = error.headers.get("Location") or None
        elif error.code == 404:
            value = None
        else:
            return None
    except (urllib.error.URLError, TimeoutError):
        return None
    cache_put((art, media, art_id), value, LOGO_TTL if value else NO_LOGO_TTL)
    return value


def art_id_for(show, imdb_id):
    """The ID PostersPlus and the logo helper look a title up by: TMDB's.

    Not the IMDb ID: a show that premiered days ago can already have one that PostersPlus doesn't
    know yet (Final Table, tt49692512, a day after its premiere: 404, while its TMDB ID worked).
    The TMDB ID is the one this addon always has.
    """
    return str(show["id"])


def episode_still_for(tmdb_id):
    """A full-size still from the show's first season, or None. Only fetched as a fallback."""
    cached, value = cache_get(("still", tmdb_id))
    if cached:
        return value
    season = tmdb_json(f"/tv/{tmdb_id}/season/1", language="en-US") or {}
    stills = [episode["still_path"] for episode in season.get("episodes") or [] if episode.get("still_path")]
    value = TMDB_ORIGINAL + stills[0] if stills else None
    cache_put(("still", tmdb_id), value, BACKGROUND_TTL)
    return value


def background_for(show, imdb_id, media):
    """The sharpest wide image for the hero and details page, or None if the title has no art."""
    if show.get("backdrop_path"):
        return TMDB_ORIGINAL + show["backdrop_path"]
    background = fanart_for("background", media, art_id_for(show, imdb_id))
    if not background and media == "series":
        background = episode_still_for(show["id"])
    if not background and show.get("poster_path"):
        # Cropped to wide by the app, but sharp, unlike the small poster it falls back to.
        background = TMDB_ORIGINAL + show["poster_path"]
    return background


# TMDB logos: English first, then language-neutral, then the title's own language; PNG only (some
# are SVG, which clients may not draw), at a size that suits a hero banner (originals reach 4320 px).
# Nuvio draws the logo on a dark banner, so dark logos are skipped (Family Register's top-voted one
# is black script); a title with only dark ones gets none, and Nuvio shows its white title text.
TMDB_LOGO_SIZE = "w500"
# Brightness = mean of each opaque pixel's strongest channel, so red or gold logos count as light.
MIN_LOGO_BRIGHTNESS = 0.4
MAX_LOGOS_TRIED = 4
try:
    from PIL import Image  # Ubuntu's python3-pil
except ImportError:  # without it every logo counts as light, as before
    Image = None


def logo_brightness(file_path):
    """0 (black) to 1 (white) for a TMDB logo, from its 92-px copy; None if it can't be read."""
    cached, value = cache_get(("logobright", file_path))
    if cached:
        return value
    value = None
    if Image is not None:
        try:
            request = urllib.request.Request(f"https://image.tmdb.org/t/p/w92{file_path}",
                                             headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT) as response:
                image = Image.open(io.BytesIO(response.read())).convert("RGBA")
            channels = [max(r, g, b) for r, g, b, a in image.getdata() if a >= 128]
            if channels:
                value = sum(channels) / len(channels) / 255
        except Exception:  # unreadable: judge it next time
            return None
    cache_put(("logobright", file_path), value, IDS_TTL)
    return value


def tmdb_logo(show, media):
    """TMDB's best logo for a title, or None. For when fanart.tv has none (most new shows)."""
    tmdb_type = "movie" if media == "movie" else "tv"
    cached, value = cache_get(("tmdblogo", tmdb_type, show["id"]))
    if cached:
        return value
    original = show.get("original_language") or ""
    languages = ["en", "null"] + ([original] if original and original != "en" else [])
    if original == "cn":  # TMDB's code for Cantonese titles, whose logos it files under Chinese
        languages.append("zh")
    images = tmdb_json(f"/{tmdb_type}/{show['id']}/images",
                       include_image_language=",".join(languages)) or {}
    rank = {language: i for i, language in enumerate(languages)}
    logos = [
        logo for logo in images.get("logos") or []
        if (logo.get("file_path") or "").lower().endswith(".png")
    ]
    logos.sort(key=lambda logo: (rank.get(logo.get("iso_639_1") or "null", len(rank)),
                                 -(logo.get("vote_average") or 0), -(logo.get("width") or 0)))
    value = None
    for logo in logos[:MAX_LOGOS_TRIED]:
        brightness = logo_brightness(logo["file_path"])
        if brightness is None and Image is not None:
            continue
        if brightness is None or brightness >= MIN_LOGO_BRIGHTNESS:
            value = f"https://image.tmdb.org/t/p/{TMDB_LOGO_SIZE}{logo['file_path']}"
            break
    cache_put(("tmdblogo", tmdb_type, show["id"]), value, LOGO_TTL if value else NO_LOGO_TTL)
    return value


def lookup_art(show, media):
    """IMDb ID, logo (fanart.tv, else TMDB) and hero background for a title (all cached)."""
    imdb_id = imdb_id_for(show["id"], media)
    logo = fanart_for("logo", media, art_id_for(show, imdb_id)) or tmdb_logo(show, media)
    return imdb_id, logo, background_for(show, imdb_id, media)


def to_meta(show, imdb_id, media="series", logo=None, background=None):
    """A catalog item for a TMDB show or movie (TMDB names their title and date fields differently)."""
    if media == "movie":
        first_air = show.get("release_date") or ""
        name = show.get("title") or show.get("original_title") or ""
    else:
        first_air = show.get("first_air_date") or ""
        name = show.get("name") or show.get("original_name") or ""
    meta = {
        "id": imdb_id or f"tmdb:{show['id']}",
        "type": media,
        "name": name,
        "poster": f"{POSTERSPLUS_URL}/{media}/{art_id_for(show, imdb_id)}.jpg?shape=poster",
        "posterShape": "poster",
        "landscapePoster": f"{POSTERSPLUS_URL}/{media}/{art_id_for(show, imdb_id)}.jpg?shape=landscape",
    }
    if logo:
        meta["logo"] = logo
    if background is None and show.get("backdrop_path"):
        background = TMDB_ORIGINAL + show["backdrop_path"]
    if background:
        # Nuvio's hero shows "banner", then "background", then landscapePoster: set it explicitly
        # so the badge-covered PostersPlus landscape never becomes the hero.
        meta["background"] = background
    if show.get("overview"):
        meta["description"] = show["overview"]
    if first_air[:4].isdigit():
        meta["releaseInfo"] = first_air[:4]
    # For per-user poster styles; personalize() drops it before an item is sent.
    meta["_art"] = {"tmdb": show["id"], "imdb": imdb_id, "type": media, "poster": show.get("poster_path") or ""}
    return meta


_catalog_locks = {catalog_id: threading.Lock() for catalog_id in CATALOGS}


def catalog_page(catalog_id, skip, genre=None):
    """Items skip..skip+PAGE_SIZE of the catalog; genre is for movies (MOVIE_GENRES).

    Titles without a poster are dropped, so TMDB pages shrink; clients page by how many items they
    have received, so the filtered list is accumulated per catalog rather than mapped page by page.
    """
    _name, media, countries, languages, kind = CATALOGS[catalog_id]
    endpoint = "/discover/movie" if media == "movie" else "/discover/tv"
    needed = skip + PAGE_SIZE
    cache_key = ("catalog", catalog_id, genre) if genre else ("catalog", catalog_id)
    with _catalog_locks[catalog_id]:
        cached, state = cache_get(cache_key)
        if not cached:
            state = {"metas": [], "next_page": 1, "total_pages": None, "seen": set()}
        pages_left = MAX_PAGES_PER_REQUEST
        params = discover_params(media, countries, languages, kind, datetime.date.today(),
                                 require_genre=kind == "trending"
                                 or catalog_id.split("-")[0] in GENRE_REQUIRED_COUNTRIES)
        if genre:
            params["with_genres"] = MOVIE_GENRES[genre]
        while len(state["metas"]) < needed:
            total_pages = state["total_pages"]
            if total_pages is not None and state["next_page"] > min(total_pages, 500):  # TMDB's last page
                if kind != "popular" or state.get("rest"):
                    break
                state.update(rest=True, next_page=1, total_pages=None)  # now those with few votes
            if kind != "popular" and state["next_page"] > MAX_SKIP // PAGE_SIZE + 1:
                break
            if not pages_left:
                break
            pages_left -= 1
            if state.get("rest"):
                params.pop("vote_count.gte", None)
                params["vote_count.lte"] = "19"
            data = tmdb_json(endpoint, page=state["next_page"], **params) or {}
            state["total_pages"] = data.get("total_pages") or 0
            shows = [
                show for show in data.get("results") or []
                if show.get("poster_path") and show.get("id") and show["id"] not in state["seen"]
            ]
            prefix = catalog_id.split("-")[0]
            group = RULE_GROUPS.get(prefix, prefix)

            def looked_up(show):
                if media != "movie":
                    if web_drama_reason(show["id"], group):
                        return None
                    checked, reason = mdl_verdict(show["id"])
                    info = tv_info(show["id"])
                    if not checked and (not info["networks"] or info["runtime"] is None):
                        # Too little on TMDB to judge: the drama database decides, from saved data now
                        # or, if it has to be fetched, in the background.
                        try:
                            reason = check_with_mdl(show, group, offline=True)
                            cache_put(("mdlweb", show["id"]), reason, MDL_VERDICT_TTL)
                        except MdlNotSaved:
                            if not state.get("rest"):  # there are thousands of those: too many to ask about
                                queue_mdl_check(show, group)
                    if reason:
                        return None
                return lookup_art(show, media)

            # Each lookup runs in a copy of this request's context, so it uses this user's TMDB key.
            contexts = [contextvars.copy_context() for _ in shows]
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda pair: pair[0].run(looked_up, pair[1]), zip(contexts, shows)))
            for show, result in zip(shows, results):
                state["seen"].add(show["id"])
                if result is None:
                    state["web_dramas"] = state.get("web_dramas", 0) + 1
                    continue
                imdb_id, logo, background = result
                state["metas"].append(to_meta(show, imdb_id, media, logo, background))
            state["next_page"] += 1  # only now: a page whose lookups failed is read again
        if not cached:
            cache_put(cache_key, state, CATALOG_TTL)
            if state.get("web_dramas"):
                log("%s: left out %d web or vertical dramas", catalog_id, state["web_dramas"])
        if needed > MAX_SKIP:
            trim_lists(cache_key)
        return state["metas"][skip:needed]


# --- Search -------------------------------------------------------------------------------------------

# Catalog id prefix -> the TMDB origin countries it covers.
ORIGINS = {prefix: set(countries.split("|")) for prefix, _label, countries, _languages in MOVIE_COUNTRIES}
# TMDB's movie search doesn't say which country a film is from, only its language.
LANGUAGE_ORIGINS = {"ko": {"KR"}, "ja": {"JP"}, "th": {"TH"}, "tl": {"PH"}, "zh": {"CN", "TW", "HK"}, "cn": {"HK", "CN"}}
_search_locks = [threading.Lock() for _ in range(16)]


def is_softcore(tmdb_id):
    """Whether PH_WITHOUT leaves this film out of the lists."""
    cached, value = cache_get(("softcore", tmdb_id))
    if cached:
        return value
    details = tmdb_json(f"/movie/{tmdb_id}", append_to_response="keywords") or {}
    companies = {str(c.get("id")) for c in details.get("production_companies") or []}
    keywords = {str(k.get("id")) for k in (details.get("keywords") or {}).get("keywords") or []}
    value = bool(companies & set(PH_WITHOUT["without_companies"].split("|"))
                 or keywords & set(PH_WITHOUT["without_keywords"].split("|")))
    cache_put(("softcore", tmdb_id), value, IDS_TTL)
    return value


def search_page(media, query, skip, prefixes):
    """Dramas or movies whose title matches, from these countries, in TMDB's order.

    Web dramas are included: someone typing a title wants that show. Variety shows and the like aren't.
    """
    origins = set().union(*(ORIGINS[prefix] for prefix in prefixes)) if prefixes else set()
    query = " ".join(query.split())[:100]
    if not query or not origins:
        return []
    excluded = {int(genre) for genre in (EXCLUDED_MOVIE_GENRES if media == "movie" else EXCLUDED_GENRES).split("|")}

    def wanted(show):
        if media == "movie":
            found = LANGUAGE_ORIGINS.get(show.get("original_language"), set())
        else:
            found = set(show.get("origin_country") or [])
        return show.get("poster_path") and found & origins and not excluded & set(show.get("genre_ids") or [])

    def looked_up(show):
        if media == "movie":
            if show.get("original_language") == "tl" and is_softcore(show["id"]):
                return None
        elif non_drama_reason(tv_info(show["id"]), "KR" in (show.get("origin_country") or [])):
            return None
        return to_meta(show, *(lambda art: (art[0], media, art[1], art[2]))(lookup_art(show, media)))

    key = ("search", media, query.casefold(), ",".join(sorted(origins)))
    with _search_locks[hash(key) % len(_search_locks)]:
        cached, state = cache_get(key)
        if not cached:
            state = {"metas": [], "next_page": 1, "total_pages": 1, "seen": set()}
        pages_left = MAX_SEARCH_PAGES
        while len(state["metas"]) < skip + PAGE_SIZE and state["next_page"] <= state["total_pages"] and pages_left:
            pages_left -= 1
            data = tmdb_json("/search/movie" if media == "movie" else "/search/tv", query=query,
                             page=state["next_page"], language="en-US", include_adult="false") or {}
            shows = [show for show in data.get("results") or [] if show["id"] not in state["seen"] and wanted(show)]
            contexts = [contextvars.copy_context() for _ in shows]
            with ThreadPoolExecutor(max_workers=8) as pool:
                metas = list(pool.map(lambda pair: pair[0].run(looked_up, pair[1]), zip(contexts, shows)))
            state["total_pages"] = min(data.get("total_pages") or 0, 500)
            state["next_page"] += 1
            state["seen"].update(show["id"] for show in shows)
            state["metas"] += [meta for meta in metas if meta]
        if not cached:
            cache_put(key, state, SEARCH_TTL)
            trim_lists(key)
        return state["metas"][skip:skip + PAGE_SIZE]


# --- the drama database, through the unofficial API ------------------------------------------------

# Catalog id -> metas, replaced whole by each refresh so readers never see a half-built list.
_mdl_lists = {}
_mdl_lists_from = 0.0  # epoch seconds: when their data left the drama database
_file_details = {}  # slug -> detail, from MDL_LISTS_FILE
_genre_lists = {}  # (country in the file, genre) -> [(slug, detail made from the list)], same file

YEAR_SUFFIX = re.compile(r"\s*\((\d{4})\)\s*$")
SEASON_SUFFIX = re.compile(r"\s*\b(?:Season|Part)\s*(\d+)\b.*$", re.IGNORECASE)
FIRST_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
CHINESE_ORIGINS = {"CN", "TW", "HK"}


def log(fmt, *args):
    sys.stderr.write(fmt % args + "\n")
    sys.stderr.flush()


def mdl_json(path):
    if not MDL_API_URL:
        raise UpstreamError("no saved lists, and MDL_API_URL is not set")
    request = urllib.request.Request(
        MDL_API_URL + path, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=MDL_TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise UpstreamError(f"HTTP {error.code} from the drama database API for {path}") from error
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise UpstreamError(f"the drama database API {path}: {error}") from error


_mdl_details = {}  # slug -> {"fetched": epoch seconds, "detail": {...}}
_mdl_details_lock = threading.Lock()


def load_mdl_details():
    if not MDL_DETAILS_FILE:
        return
    try:
        with open(MDL_DETAILS_FILE, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        log("ignoring unreadable %s: %s", MDL_DETAILS_FILE, error)
        return
    if isinstance(data, dict):
        _mdl_details.update(data)
        log("loaded %d saved the drama database details", len(data))


def save_mdl_details():
    if not MDL_DETAILS_FILE:
        return
    now = time.time()
    with _mdl_details_lock:
        fresh = {slug: entry for slug, entry in _mdl_details.items() if now - entry["fetched"] < MDL_DETAIL_TTL}
        _mdl_details.clear()
        _mdl_details.update(fresh)
    temporary = MDL_DETAILS_FILE + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(fresh, file, ensure_ascii=False)
        os.replace(temporary, MDL_DETAILS_FILE)
    except OSError as error:
        log("could not save %s: %s", MDL_DETAILS_FILE, error)


class MdlNotSaved(Exception):
    """An offline lookup needed something not saved yet; the background checker will fetch it."""


def mdl_detail(slug, offline=False):
    """The fields this addon uses from a drama's the drama database page, from disk when recent."""
    if slug in _file_details:
        return _file_details[slug]
    with _mdl_details_lock:
        entry = _mdl_details.get(slug)
    # Details saved before tags were kept are refetched once.
    if entry and time.time() - entry["fetched"] < MDL_DETAIL_TTL and "tags" in entry["detail"]:
        return entry["detail"]
    if offline:
        raise MdlNotSaved(slug)
    raw = mdl_json(f"/api/id/{urllib.parse.quote(slug)}") or {}
    detail = {field: raw[field] for field in MDL_DETAIL_FIELDS if raw.get(field) is not None}
    detail["tags"] = [tag for tag in raw.get("tags") or [] if isinstance(tag, str)]
    with _mdl_details_lock:
        _mdl_details[slug] = {"fetched": time.time(), "detail": detail}
    return detail


def mdl_minutes(duration):
    """45 from "45 min.", 70 from "1 hr. 10 min."; None when there is no length."""
    match = re.search(r"(?:(\d+)\s*hr\.?)?\s*(?:(\d+)\s*min)?", duration or "")
    if not match or not (match.group(1) or match.group(2)):
        return None
    return int(match.group(1) or 0) * 60 + int(match.group(2) or 0)


def mdl_web_reason(detail, group):
    """Why the drama database's page says a show is a web or vertical drama, or None."""
    tags = {tag.lower() for tag in detail.get("tags") or []}
    show_type = sorted(MDL_NON_DRAMA_TAGS & tags)
    if show_type:
        return f"not a drama (the drama database: tagged '{show_type[0]}')"
    if MDL_VERTICAL_TAG in tags:
        return "the drama database: filmed vertically"
    length = mdl_minutes(detail.get("duration"))
    hit = sorted(MDL_WEB_TAGS.get(group, set()) & tags)
    cap = MDL_WEB_SERIES_MAX_MINUTES.get(group)
    if "web series" in hit and cap and length is not None and length >= cap:
        hit.remove("web series")
    if hit:
        return f"the drama database: tagged '{hit[0]}'"
    episodes = first_number(str(detail.get("episodes") or ""))
    if (length is not None and episodes and episodes >= MDL_MIN_EPISODES
            and length <= MDL_SHORT_MINUTES.get(group, 0)):
        return f"the drama database: {length}-minute episodes"
    return None


def normalized_title(title):
    return re.sub(r"[\W_]+", "", (title or "").casefold())


def mdl_search(query, offline=False):
    """The drama database search results [{title, slug, year}], from disk when recent."""
    key = f"search:{query}"
    with _mdl_details_lock:
        entry = _mdl_details.get(key)
    if entry and time.time() - entry["fetched"] < MDL_DETAIL_TTL:
        return entry["detail"]["results"]
    if offline:
        raise MdlNotSaved(query)
    found = mdl_json(f"/api/search/q/{urllib.parse.quote(query, safe='')}") or {}
    results = [
        {"title": r.get("title") or "", "slug": r.get("slug") or "", "year": str(r.get("year") or "")}
        for r in found.get("results") or [] if r.get("slug")
    ]
    with _mdl_details_lock:
        _mdl_details[key] = {"fetched": time.time(), "detail": {"results": results}}
    return results


def mdl_slug_for(show, offline=False):
    """The the drama database page for a TMDB show: same title (English or original), year within one."""
    names = {normalized_title(show.get("name")), normalized_title(show.get("original_name"))} - {""}
    year = (show.get("first_air_date") or "")[:4]
    for query in dict.fromkeys(n for n in (show.get("name"), show.get("original_name")) if n):
        for result in mdl_search(query, offline):
            if normalized_title(result["title"]) not in names:
                continue
            if year.isdigit() and result["year"].isdigit() and abs(int(year) - int(result["year"])) > 1:
                continue
            return result["slug"]
    return None


# TMDB-list shows waiting for a the drama database check: tmdb id -> (show, group). Filled by
# catalog_page, worked through by mdl_web_checker, so no list ever waits on the free API.
_pending_mdl_checks = {}
_pending_lock = threading.Lock()


def mdl_verdict(tmdb_id):
    """(checked, reason): the cached the drama database verdict for a TMDB-list show."""
    cached, reason = cache_get(("mdlweb", tmdb_id))
    return cached, reason


def queue_mdl_check(show, group):
    if not MDL_API_URL:
        return
    with _pending_lock:
        _pending_mdl_checks.setdefault(show["id"], (show, group))


def check_with_mdl(show, group, offline=False):
    """The drama database's verdict on a TMDB-list show (offline: from saved data only, or MdlNotSaved)."""
    slug = mdl_slug_for(show, offline)
    if not slug:
        if group in MDL_REQUIRED_COUNTRIES and tv_info(show["id"])["runtime"] is None:
            return "not on the drama database and no episode length on TMDB"
        return None
    detail = mdl_detail(slug, offline)
    if MDL_COUNTRIES.get((detail.get("country") or "").strip(), (None,))[0] != group:
        return None
    return mdl_web_reason(detail, group)


def mdl_web_checker():
    """Looks TMDB-list shows up on the drama database, one at a time, and rebuilds lists that held a web drama."""
    while True:
        time.sleep(MDL_CHECK_INTERVAL)
        with _pending_lock:
            batch = list(_pending_mdl_checks.items())
            _pending_mdl_checks.clear()
        dirty_groups = set()
        for tmdb_id, (show, group) in batch:
            try:
                reason = check_with_mdl(show, group)
            except UpstreamError as error:
                log("The drama database check of %s postponed: %s", show.get("name"), error)
                queue_mdl_check(show, group)
                break
            except Exception as error:  # never let the checker die
                log("The drama database check of %s failed: %r", show.get("name"), error)
                continue
            cache_put(("mdlweb", tmdb_id), reason, MDL_VERDICT_TTL)
            if reason:
                log("Left out %s (tmdb %s): %s", show.get("name"), tmdb_id, reason)
                dirty_groups.add(group)
        if batch:
            save_mdl_details()
        for group in dirty_groups:
            with _cache_lock:
                for catalog_id, entry in CATALOGS.items():
                    prefix = catalog_id.split("-")[0]
                    if entry[1] == "series" and RULE_GROUPS.get(prefix, prefix) == group:
                        _cache.pop(("catalog", catalog_id), None)


EPISODE_RANGE = re.compile(r"^Episode (\d+) - (\d+)$")


def episode_label(text):
    """The calendar's episode text, with a reversed range ("Episode 25 - 24") put in order."""
    text = (text or "").strip()
    match = EPISODE_RANGE.match(text)
    if match and int(match.group(1)) > int(match.group(2)):
        return f"Episode {match.group(2)} - {match.group(1)}"
    return text


def first_number(text):
    """8.2 from "8.2 (scored by 1,312 users)", 1818 from "#1818"; None when there is none."""
    match = FIRST_NUMBER.search(text or "")
    return float(match.group().replace(",", "")) if match else None


def pick_tmdb_match(results, origin, year, later_season):
    for show in results:
        countries = set(show.get("origin_country") or [])
        if origin not in countries and not (origin in CHINESE_ORIGINS and countries & CHINESE_ORIGINS):
            continue
        aired = (show.get("first_air_date") or "")[:4]
        if year and aired.isdigit():
            # A later season keeps the show's first air date, which can be years earlier.
            if later_season and int(aired) > year:
                continue
            if not later_season and abs(int(aired) - year) > 1:
                continue
        return show
    return None


def match_mdl_drama(slug, detail=None):
    """(TMDB match with its the drama database facts, None) or (None, why the show was left out).

    detail: what a list says about the show, for those whose own page wasn't read.
    """
    cached, value = cache_get(("mdl", slug))
    if cached:
        return value

    detail = detail or mdl_detail(slug)
    value = None
    reason = f"from {(detail.get('country') or 'an unknown country').strip()}"
    country = MDL_COUNTRIES.get((detail.get("country") or "").strip())
    if country:
        group, origin = country
        raw_title = (detail.get("title") or "").strip()
        year_match = YEAR_SUFFIX.search(raw_title)
        year = int(year_match.group(1)) if year_match else None
        title = YEAR_SUFFIX.sub("", raw_title)
        season_match = SEASON_SUFFIX.search(title)
        later_season = bool(season_match and int(season_match.group(1)) > 1)
        base_title = SEASON_SUFFIX.sub("", title) or title

        show = None
        tried = set()
        for query, query_year in (
            (title, year),
            (base_title, None if later_season else year),
            (detail.get("native_title") or "", None),
        ):
            if not query or (query, query_year) in tried:
                continue
            tried.add((query, query_year))
            params = {"query": query, "language": "en-US", "include_adult": "false"}
            if query_year:
                params["first_air_date_year"] = query_year
            results = (tmdb_json("/search/tv", **params) or {}).get("results") or []
            show = pick_tmdb_match(results, origin, year, later_season)
            if show:
                break

        if not show:
            reason = "no TMDB match"
        elif not show.get("poster_path"):
            reason = "no poster on TMDB"
        elif EXCLUDED_GENRE_IDS & set(show.get("genre_ids") or []):
            reason = "not a drama on TMDB (variety, reality, talk...)"
        else:
            reason = None
            value = {
                "group": group,
                "origin": origin,
                "show": show,
                "score": first_number(detail.get("score_details")),
                "popularity": first_number(detail.get("popularity")),
                "network": (detail.get("original_network") or "").strip(),
                "genres": detail.get("genres") or [],
            }
    result = (value, reason)
    cache_put(("mdl", slug), result, MDL_MATCH_TTL if value else MDL_NO_MATCH_TTL)
    return result


def mdl_meta(match, episode=""):
    show = match["show"]
    imdb_id, logo, background = lookup_art(show, "series")
    meta = to_meta(show, imdb_id, "series", logo, background)
    meta["_genres"] = match["genres"]
    facts = []
    if match["score"]:
        facts.append(f"★ {match['score']:.1f}")
    if episode:
        facts.append(episode)
    if match["network"]:
        facts.append(match["network"])
    if facts:
        overview = meta.get("description")
        meta["description"] = " · ".join(facts) + (f"\n\n{overview}" if overview else "")
    return meta


def genre_page(catalog_id, genre, skip):
    """The drama database's most popular dramas of a genre, matched to TMDB as they are asked for."""
    prefix = catalog_id.split("-")[0]
    countries = {"cn": ("cn", "tw", "hk"), "chn": ("cn",)}.get(prefix, (prefix,))
    entries = [entry for country in countries for entry in _genre_lists.get((country, genre), [])]
    group = RULE_GROUPS.get(prefix, prefix)

    def looked_up(entry):
        slug, listed = entry
        detail = _file_details.get(slug) or listed
        match, _reason = match_mdl_drama(slug, detail)
        if not match or web_drama_reason(match["show"]["id"], group, False) or mdl_web_reason(detail, group):
            return None
        return mdl_meta(match)

    with _catalog_locks[catalog_id]:
        cached, state = cache_get(("genre", catalog_id, genre))
        if not cached:
            state = {"metas": [], "next": 0, "seen": set()}
        while len(state["metas"]) < skip + PAGE_SIZE and state["next"] < len(entries):
            batch = entries[state["next"]:state["next"] + PAGE_SIZE]
            contexts = [contextvars.copy_context() for _ in batch]
            with ThreadPoolExecutor(max_workers=8) as pool:
                metas = list(pool.map(lambda pair: pair[0].run(looked_up, pair[1]), zip(contexts, batch)))
            state["next"] += PAGE_SIZE
            for meta in metas:
                if meta and meta["_art"]["tmdb"] not in state["seen"]:
                    state["seen"].add(meta["_art"]["tmdb"])
                    state["metas"].append(meta)
        if not cached and entries:
            cache_put(("genre", catalog_id, genre), state, CATALOG_TTL)
        return state["metas"][skip:skip + PAGE_SIZE]


def genre_lists_from(data):
    """{(country, genre): [(slug, detail)]} from the file's "genre/<country>/<genre>" lists."""
    names = {"kr": "South Korea", "jp": "Japan", "cn": "China", "tw": "Taiwan", "hk": "Hong Kong",
             "th": "Thailand", "ph": "Philippines"}
    found = {}
    for list_name, entry in data["lists"].items():
        parts = list_name.split("/")
        if len(parts) == 3 and parts[0] == "genre" and parts[1] in names:
            found[parts[1], parts[2]] = [(show["slug"], {
                "title": f"{show['title']} ({show['year']})" if show.get("year") else show["title"],
                "country": names[parts[1]], "score_details": str(show.get("score") or ""),
            }) for show in entry["shows"]]
    return found


def has_ended(aired, today):
    """Whether "Dec 11, 2026 - Dec 25, 2026" is over; False when the last day isn't known."""
    try:
        return datetime.datetime.strptime((aired or "").split(" - ")[-1].strip(), "%b %d, %Y").date() < today
    except ValueError:
        return False


def read_mdl_lists():
    """The contents of MDL_LISTS_FILE, or else of MDL_LISTS_URL."""
    if MDL_LISTS_FILE:
        with open(MDL_LISTS_FILE, encoding="utf-8") as file:
            return json.load(file)
    request = urllib.request.Request(MDL_LISTS_URL, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(request, timeout=MDL_TIMEOUT) as response:
        body = response.read(MAX_LISTS_BYTES)
        if response.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as unpacked:
                body = unpacked.read(MAX_LISTS_BYTES)
    return json.loads(body)


def mdl_lists_from_file():
    """(airing {slug: ""}, top-rated slugs, trending slugs, epoch seconds) from read_mdl_lists, or None if unusable.

    The file is about a week old by the time it is replaced, so shows that have ended since are
    dropped here.
    """
    global _file_details, _genre_lists
    source = MDL_LISTS_FILE or MDL_LISTS_URL
    if not source:
        return None
    try:
        data = read_mdl_lists()
        lists = [data["lists"][f"airing/{country}"] for country in MDL_LISTS_COUNTRIES]
        made = min(datetime.datetime.fromisoformat(entry["updated"]).timestamp() for entry in lists)
        airing = [show["slug"] for entry in lists for show in entry["shows"]]
        top_slugs = [show["slug"] for show in (data["lists"].get("top") or {}).get("shows") or []]
        trending = data["lists"].get("week/trending") or {"updated": "2000-01-01", "shows": []}
        trending_age = time.time() - datetime.datetime.fromisoformat(trending["updated"]).timestamp()
        trending_slugs = [show["slug"] for show in trending["shows"]] if trending_age < MDL_TRENDING_MAX_AGE else []
        details = {slug: {"tags": [], **entry["detail"]} for slug, entry in data["details"].items()}
        genre_lists = genre_lists_from(data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        log("ignoring unusable %s: %r", source, error)
        return None
    _genre_lists = genre_lists  # the most popular romances don't go out of date like airing shows do
    if time.time() - made > MDL_LISTS_MAX_AGE:
        log("ignoring %s: its lists are %d days old", source, (time.time() - made) // 86400)
        return None
    _file_details = details
    today = datetime.date.today()
    # A show whose page couldn't be read has no details to match it by.
    airing = {slug: "" for slug in airing if slug in details and not has_ended(details[slug].get("aired"), today)}
    return (airing, [slug for slug in top_slugs if slug in details],
            [slug for slug in trending_slugs if slug in details], made)


def mdl_lists_from_api():
    """The same from the unofficial API, with the calendar's episode texts."""
    global _file_details
    _file_details = {}
    calendar = mdl_json("/api/calendar") or {}
    airing = {}  # slug -> episode text, in calendar order
    for day in (calendar.get("days") or {}).values():
        for item in day or []:
            if item.get("slug") and item["slug"] not in airing:
                airing[item["slug"]] = episode_label(item.get("episode"))
    if not airing:
        raise UpstreamError("the drama database calendar came back empty")
    today = datetime.date.today()
    # Despite its name, the API's seasonal endpoint returns the drama database's top-rated dramas.
    top = mdl_json(f"/api/seasonal/{today.year}/{(today.month - 1) // 3 + 1}") or {}
    top_slugs = [drama["slug"] for drama in top.get("dramas") or [] if drama.get("slug")]
    return airing, top_slugs, [], time.time()


def refresh_mdl_lists():
    global _mdl_lists_from
    airing, top_slugs, trending_slugs, made = mdl_lists_from_file() or mdl_lists_from_api()
    failures = []
    left_out = {}  # slug -> reason

    def matched(slug):
        try:
            match, reason = match_mdl_drama(slug)
            if match:
                web = (web_drama_reason(match["show"]["id"], match["group"])
                       or mdl_web_reason(mdl_detail(slug), match["group"]))
                if web:
                    left_out[slug] = "web or vertical drama"
                    return None
                lookup_art(match["show"], "series")  # warm the caches off the request path
            else:
                left_out[slug] = reason
            return match
        except UpstreamError as error:
            failures.append(error)
            left_out[slug] = "lookup failed"
            return None

    slugs = list(dict.fromkeys([*airing, *top_slugs, *trending_slugs]))
    with ThreadPoolExecutor(max_workers=MDL_WORKERS) as pool:
        matches = dict(zip(slugs, pool.map(matched, slugs)))
    if len(failures) > len(slugs) // 2:
        raise UpstreamError(f"{len(failures)} of {len(slugs)} lookups failed, e.g. {failures[0]}")

    lists = {f"{prefix}-airing": [] for prefix, *_ in COUNTRIES}
    seen = {catalog_id: set() for catalog_id in lists}
    by_popularity = sorted(
        (slug for slug in airing if matches.get(slug)),
        key=lambda slug: matches[slug]["popularity"] or float("inf"),
    )
    for slug in by_popularity:
        match = matches[slug]
        for prefix in dict.fromkeys((match["group"], SPLIT_CHINA.get(match["origin"], match["group"]))):
            catalog_id = f"{prefix}-airing"
            if match["show"]["id"] not in seen[catalog_id]:
                seen[catalog_id].add(match["show"]["id"])
                lists[catalog_id].append(mdl_meta(match, airing[slug]))

    for catalog_id, ranked in ((MDL_TOP_CATALOG, top_slugs), (MDL_TRENDING_CATALOG, trending_slugs)):
        lists[catalog_id], listed = [], set()
        for slug in ranked:
            match = matches.get(slug)
            if match and match["show"]["id"] not in listed:
                listed.add(match["show"]["id"])
                lists[catalog_id].append(mdl_meta(match))
    save_mdl_details()
    _mdl_lists_from = made

    reasons = collections.Counter(left_out[slug] for slug in airing if slug in left_out)
    log("The drama database airing: %d shows, %d listed; left out: %s", len(airing),
        len(airing) - sum(reasons.values()), ", ".join(f"{why} {n}" for why, n in reasons.most_common()))
    unmatched = [
        _mdl_details.get(slug, {}).get("detail", {}).get("title", slug)
        for slug in airing if left_out.get(slug) == "no TMDB match"
    ]
    if unmatched:
        log("No TMDB match: %s", "; ".join(unmatched))
    return lists, len(slugs), sum(1 for match in matches.values() if match), len(failures)


def drop_old_mdl_lists():
    """After a failed refresh: the previous lists stay, but not for ever."""
    global _mdl_lists
    if _mdl_lists and time.time() - _mdl_lists_from > MDL_LISTS_MAX_AGE:
        _mdl_lists = {}
        log("The drama database lists are too old; those rows come from TMDB until a refresh works")


def mdl_refresher():
    global _mdl_lists
    while True:
        started = time.monotonic()
        try:
            lists, total, matched_count, failed = refresh_mdl_lists()
            _mdl_lists = lists
            sizes = ", ".join(f"{catalog_id} {len(metas)}" for catalog_id, metas in lists.items())
            log("The drama database refreshed in %.0fs: %d of %d shows matched to TMDB (%d lookups failed); %s",
                time.monotonic() - started, matched_count, total, failed, sizes)
            delay = MDL_REFRESH
        except UpstreamError as error:
            log("The drama database refresh failed, keeping the previous lists: %s", error)
            drop_old_mdl_lists()
            delay = MDL_RETRY
        except Exception as error:  # never let the refresher die
            log("The drama database refresh crashed, keeping the previous lists: %r", error)
            drop_old_mdl_lists()
            delay = MDL_RETRY
        time.sleep(delay)


# --- Per-user settings: the configure page ---------------------------------------------------------
#
# Settings travel in the install URL, the way Stremio-style addons do it:
#     /drama/<settings>/manifest.json    /drama/<settings>/catalog/...    /drama/<settings>/configure
# <settings> is base64url (no padding) of the compact JSON object the configure page writes:
#     {"v": 1, "c": [{"i": "kr", "s": "anup", "m": "nup"}, ...], "t": 1, "w": 1,
#      "p": "pp" | "tmdb" | "custom", "u": "<poster link>", "tk": "<TMDB key>", "mk": "<MDBList key>"}
# c: countries in row order (a country left out is off; "cn" is China, Taiwan and Hong Kong together,
# only in links from before 1.10.0); s: its drama lists (a airing, n new,
# u upcoming, p popular); m: its movie lists (n, u, p); t: the drama database's top-rated row; w: its
# trending row (missing in links from before 1.12.0: off, so their rows stay as chosen); p: poster
# style. The keys live only in that URL: the server uses them for that request and keeps them out of
# its logs (log_message here, access_log off in nginx).

SERIES_LETTERS = {"a": "airing", "n": "new", "u": "upcoming", "p": "popular"}
MOVIE_LETTERS = {"n": "new", "u": "upcoming", "p": "popular"}
COUNTRY_PREFIXES = [prefix for prefix, *_ in COUNTRIES]
POSTER_MODES = ("pp", "tmdb", "custom")
MAX_SETTINGS_CHARS = 2048
MAX_TEMPLATE_CHARS = 600
TMDB_KEY_PATTERN = re.compile(r"^(?:[0-9a-fA-F]{32}|eyJ[A-Za-z0-9_.\-]{20,1000})$")
MDBLIST_KEY_PATTERN = re.compile(r"^[A-Za-z0-9]{8,64}$")
TEMPLATE_PLACEHOLDER = re.compile(r"\{(tmdb_id|imdb_id|id|type|shape)(\??)\}")
SETTINGS_PATH = re.compile(
    rf"^{BASE_PATH}/(?P<token>[A-Za-z0-9_-]{{8,{MAX_SETTINGS_CHARS}}})(?P<rest>/.*)$"
)
RESERVED_SEGMENTS = {"catalog", "configure", "api", "static"}
TMDB_POSTER = "https://image.tmdb.org/t/p/w500"
WEB_DIR = os.environ.get("WEB_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "web"))
# The configure page loads its own script and style, Google Fonts, and TMDB images and key checks.
# no-referrer matters: a /drama/<settings>/configure address carries the user's keys.
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' https: data:; "
        "connect-src 'self' https://api.themoviedb.org; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


class SettingsError(ValueError):
    """Settings in an install URL that can't be used."""


def default_settings():
    return {
        "countries": [
            {"id": prefix, "series": [kind for kind, _ in LISTS], "movies": [kind for kind, _ in MOVIE_LISTS]}
            for prefix in DEFAULT_COUNTRIES
        ],
        "top": True, "trending": True, "poster": "pp", "template": "", "tmdb_key": "", "mdblist_key": "",
    }


def validate_template(template):
    if len(template) > MAX_TEMPLATE_CHARS or not re.match(r"^https?://[^\s\"'<>\\]+$", template):
        raise SettingsError("the poster link must be an http(s) address")
    names = {match.group(1) for match in TEMPLATE_PLACEHOLDER.finditer(template)}
    if not names & {"tmdb_id", "imdb_id", "id"}:
        raise SettingsError("the poster link needs {tmdb_id}, {imdb_id} or {id}")
    if re.search(r"[{}]", TEMPLATE_PLACEHOLDER.sub("", template)):
        raise SettingsError("the poster link has a placeholder this addon doesn't know")


def decode_settings(token):
    """The settings in an install URL's <settings> segment, checked; SettingsError if unusable."""
    if not token or len(token) > MAX_SETTINGS_CHARS or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise SettingsError("malformed settings")
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise SettingsError("unreadable settings") from error
    if not isinstance(data, dict) or data.get("v") != 1:
        raise SettingsError("unknown settings version")
    countries, seen = [], set()
    for entry in data.get("c") or []:
        country = entry.get("i") if isinstance(entry, dict) else None
        if country not in COUNTRY_PREFIXES or country in seen:
            raise SettingsError("unknown or repeated country")
        seen.add(country)
        series, movies = str(entry.get("s") or ""), str(entry.get("m") or "")
        if set(series) - SERIES_LETTERS.keys() or set(movies) - MOVIE_LETTERS.keys():
            raise SettingsError("unknown list")
        countries.append({
            "id": country,
            "series": [kind for letter, kind in SERIES_LETTERS.items() if letter in series],
            "movies": [kind for letter, kind in MOVIE_LETTERS.items() if letter in movies],
        })
    poster = data.get("p") or "pp"
    if poster not in POSTER_MODES:
        raise SettingsError("unknown poster style")
    template = str(data.get("u") or "").strip()
    if poster == "custom":
        validate_template(template)
    else:
        template = ""
    tmdb_key = str(data.get("tk") or "").strip()
    if tmdb_key and not TMDB_KEY_PATTERN.match(tmdb_key):
        raise SettingsError("that doesn't look like a TMDB key")
    mdblist_key = str(data.get("mk") or "").strip()
    if mdblist_key and not MDBLIST_KEY_PATTERN.match(mdblist_key):
        raise SettingsError("that doesn't look like an MDBList key")
    return {
        "countries": countries, "top": bool(data.get("t", 1)), "trending": bool(data.get("w")), "poster": poster,
        "template": template, "tmdb_key": tmdb_key, "mdblist_key": mdblist_key,
    }


def manifest_for(settings=None):
    """The manifest, with only the rows these settings turn on, in their order."""
    if settings is None:
        return MANIFEST
    catalogs = [catalog_entry(MDL_TRENDING_CATALOG)] if settings["trending"] else []
    for country in settings["countries"]:
        catalogs += [catalog_entry(f"{country['id']}-{kind}") for kind in country["series"]]
        catalogs += [catalog_entry(f"{country['id']}-movie-{kind}") for kind in country["movies"]]
    if settings["top"]:
        catalogs.append(catalog_entry(MDL_TOP_CATALOG))
    return {**MANIFEST, "catalogs": catalogs + search_entries()}


class MissingId(LookupError):
    """A poster link needs an ID this title doesn't have (an IMDb ID, usually)."""


def fill_template(template, art, shape):
    values = {
        "tmdb_id": str(art["tmdb"]),
        "imdb_id": art.get("imdb") or "",
        "id": art.get("imdb") or f"tmdb:{art['tmdb']}",
        "type": art["type"],
        "shape": shape,
    }

    def replace(match):
        value = values[match.group(1)]
        if not value and not match.group(2):
            raise MissingId(match.group(1))
        return urllib.parse.quote(value, safe=":")

    return TEMPLATE_PLACEHOLDER.sub(replace, template)


def apply_poster(item, art, settings):
    mode = settings["poster"]
    if mode == "pp":
        return
    tmdb_poster = TMDB_POSTER + art["poster"] if art.get("poster") else item.get("poster")
    if mode == "custom":
        try:
            item["poster"] = fill_template(settings["template"], art, "poster")
            if "{shape" in settings["template"]:
                item["landscapePoster"] = fill_template(settings["template"], art, "landscape")
            else:
                item.pop("landscapePoster", None)
            return
        except MissingId:
            pass  # the plain TMDB poster rather than a broken link
    item["poster"] = tmdb_poster
    item.pop("landscapePoster", None)


# MDBList ratings (only for users who add an MDBList key). Fetched in the background in batches of
# up to 200 titles, one request each (the same undocumented POST /tmdb/<type> PostersPlus uses, with
# single lookups when it misbehaves), so a free key's 1,000 requests a day go a long way; a title
# shows its scores from the next time the list loads. Ratings are cached per title, shared by all
# users, whichever key fetched them.
MDBLIST_URL = "https://api.mdblist.com"
MDBLIST_BATCH = 200
MDBLIST_SINGLES = 30
MDBLIST_INTERVAL = 15
RATINGS_TTL = 24 * 3600
NO_RATINGS_TTL = 12 * 3600
MAX_PENDING_PER_KEY = 2000
_pending_ratings = {}  # MDBList key -> {(mdb type, tmdb id)}
_pending_ratings_lock = threading.Lock()
_mdblist_blocked_until = {}  # MDBList key -> epoch seconds
_mdblist_bulk_off_until = 0.0


def rating_summary(record):
    """{"imdb": "8.1", "line": "IMDb 8.1 · Rotten Tomatoes 92% · ..."} from an MDBList record, or None."""
    by_source = {(r.get("source") or "").lower(): r for r in (record or {}).get("ratings") or [] if isinstance(r, dict)}

    def number(source, field="value"):
        rating = by_source.get(source) or {}
        value = rating.get(field)
        votes = rating.get("votes")
        if not isinstance(value, (int, float)) or value <= 0:
            return None
        if isinstance(votes, (int, float)) and votes < 10:
            return None
        return value

    parts, imdb = [], None
    if number("imdb"):
        imdb = f"{number('imdb'):.1f}"
        parts.append(f"IMDb {imdb}")
    tomatoes = number("tomatoes") or number("tomatoes", "score")
    if tomatoes:
        parts.append(f"Rotten Tomatoes {round(tomatoes)}%")
    letterboxd = number("letterboxd", "score")  # out of 100 in both MDBList answers
    if letterboxd:
        parts.append(f"Letterboxd {letterboxd / 20:.1f}")
    metacritic = number("metacritic") or number("metacritic", "score")
    if metacritic:
        parts.append(f"Metacritic {round(metacritic)}")
    return {"imdb": imdb, "line": " · ".join(parts)} if parts else None


def apply_ratings(item, art, key):
    mdb_type = "movie" if art["type"] == "movie" else "show"
    cached, rating = cache_get(("mdbr", mdb_type, art["tmdb"]))
    if not cached:
        with _pending_ratings_lock:
            pending = _pending_ratings.setdefault(key, set())
            if len(pending) < MAX_PENDING_PER_KEY:
                pending.add((mdb_type, art["tmdb"]))
        return
    if not rating:
        return
    if rating.get("imdb"):
        item["imdbRating"] = rating["imdb"]
    description = item.get("description") or ""
    first, newline, rest = description.partition("\n")
    if first.startswith("★"):
        item["description"] = f"{first} · {rating['line']}{newline}{rest}"
    else:
        item["description"] = f"{rating['line']}\n\n{description}" if description else rating["line"]


def mdblist_call(method, path, key, payload=None):
    """(HTTP status, decoded JSON or None); status 0 when MDBList couldn't be reached."""
    url = f"{MDBLIST_URL}{path}?{urllib.parse.urlencode({'apikey': key})}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, TimeoutError, ValueError):
        return 0, None


def fetch_ratings(key, mdb_type, ids):
    global _mdblist_bulk_off_until
    now = time.time()
    if now >= _mdblist_bulk_off_until:
        status, body = mdblist_call("POST", f"/tmdb/{mdb_type}", key, {"ids": [str(i) for i in ids]})
        if status == 200 and isinstance(body, list):
            found = {str((r.get("ids") or {}).get("tmdb") or ""): r for r in body if isinstance(r, dict)}
            for tmdb_id in ids:
                summary = rating_summary(found.get(str(tmdb_id)))
                cache_put(("mdbr", mdb_type, tmdb_id), summary, RATINGS_TTL if summary else NO_RATINGS_TTL)
            return
        if status in (401, 403):
            _mdblist_blocked_until[key] = now + 6 * 3600
            return
        if status in (429, 503):
            _mdblist_blocked_until[key] = now + 3600
            return
        if status == 0:
            return
        _mdblist_bulk_off_until = now + 3600
        log("MDBList bulk ratings off for an hour (HTTP %s); single lookups meanwhile", status)
    for tmdb_id in ids[:MDBLIST_SINGLES]:
        status, body = mdblist_call("GET", f"/tmdb/{mdb_type}/{tmdb_id}", key)
        if status in (401, 403, 429, 503):
            _mdblist_blocked_until[key] = now + (6 * 3600 if status in (401, 403) else 3600)
            return
        if status == 200 and isinstance(body, dict):
            summary = rating_summary(body)
            cache_put(("mdbr", mdb_type, tmdb_id), summary, RATINGS_TTL if summary else NO_RATINGS_TTL)
        elif status == 404:
            cache_put(("mdbr", mdb_type, tmdb_id), None, NO_RATINGS_TTL)


def mdblist_worker():
    while True:
        time.sleep(MDBLIST_INTERVAL)
        with _pending_ratings_lock:
            batch = {key: list(wanted) for key, wanted in _pending_ratings.items()}
            _pending_ratings.clear()
        for key, wanted in batch.items():
            if _mdblist_blocked_until.get(key, 0) > time.time():
                continue
            try:
                for mdb_type in ("show", "movie"):
                    ids = [tmdb for kind, tmdb in wanted if kind == mdb_type and not cache_get(("mdbr", kind, tmdb))[0]]
                    for start in range(0, len(ids), MDBLIST_BATCH):
                        fetch_ratings(key, mdb_type, ids[start:start + MDBLIST_BATCH])
            except Exception as error:  # never let the worker die
                log("MDBList ratings failed: %r", error)


def check_mdblist_key(key):
    """What the configure page shows for an MDBList key: its daily limit and today's use."""
    if not MDBLIST_KEY_PATTERN.match(key or ""):
        return {"ok": False, "reason": "That doesn't look like an MDBList key."}
    status, body = mdblist_call("GET", "/user", key)
    if status == 200 and isinstance(body, dict):
        return {"ok": True, "limit": body.get("api_requests"), "used": body.get("api_requests_count")}
    if status in (401, 403):
        return {"ok": False, "reason": "MDBList didn't accept this key."}
    return {"ok": False, "reason": "MDBList didn't answer. Try again in a minute."}


def personalize(metas, settings):
    """The catalog items as sent: the internal _art dropped, posters and ratings per the settings."""
    out = []
    for meta in metas:
        art = meta.get("_art")
        item = {key: value for key, value in meta.items() if not key.startswith("_")}
        if settings and art:
            apply_poster(item, art, settings)
            if settings["mdblist_key"]:
                apply_ratings(item, art, settings["mdblist_key"])
        out.append(item)
    return out


def sample_titles():
    """A few titles for the configure page's poster preview: one from each country's airing list
    (the drama database's, else TMDB's)."""
    titles = []
    for catalog_id in ("kr-airing", "cn-airing", "jp-airing", "th-airing"):
        metas = _mdl_lists.get(catalog_id)
        if not metas:
            try:
                metas = catalog_page(catalog_id, 0)
            except UpstreamError:
                metas = []
        for meta in metas:
            art = meta.get("_art") or {}
            if art.get("poster"):
                titles.append({
                    "name": meta["name"], "type": art["type"], "tmdb": art["tmdb"],
                    "imdb": art.get("imdb"), "tmdbPoster": TMDB_POSTER + art["poster"],
                    "postersPlus": meta["poster"],
                })
                break
    return titles[:3]


# The page's own files, for when no web server in front of this one serves them.
STATIC_FILES = {
    f"{BASE_PATH}/logo.jpg": (os.path.join(WEB_DIR, "..", "logo.jpg"), "image/jpeg"),
    **{f"{BASE_PATH}/static/{name}": (os.path.join(WEB_DIR, "static", name), content_type) for name, content_type in (
        ("configure.js", "text/javascript; charset=utf-8"), ("config-core.js", "text/javascript; charset=utf-8"),
        ("configure.css", "text/css; charset=utf-8"), ("bg.jpg", "image/jpeg"), ("bg-small.jpg", "image/jpeg"),
        ("tmdb.svg", "image/svg+xml"))},
}
_page_cache = {"mtime": None, "body": b""}


def configure_page():
    path = os.path.join(WEB_DIR, "configure.html")
    mtime = os.path.getmtime(path)
    if _page_cache["mtime"] != mtime:
        with open(path, "rb") as file:
            _page_cache.update(mtime=mtime, body=file.read())
    return _page_cache["body"]


def redact(text):
    """A log line without the <settings> segment, which can carry users' keys, or what they search for."""
    text = re.sub(r"(/search-[a-z]+/)[^/\s]+", r"\1<search>", text)
    return re.sub(rf"({BASE_PATH}/)[A-Za-z0-9_-]{{8,}}(?=/)", r"\1<settings>", text)



CATALOG_PATH = re.compile(
    rf"^{BASE_PATH}/catalog/(?P<type>series|movie)/(?P<id>[a-z]+(?:-[a-z]+)+)"
    rf"(?:/(?P<extra>[^/]+))?\.json$"
)


SEARCH_PATH = re.compile(rf"^{BASE_PATH}/(?:[A-Za-z0-9_-]+/)?catalog/(series|movie)/search-\1/([^/]+)\.json$")


def search_request(raw_path):
    """(media, title, skip) from a search address, or None. Read before decoding, as a title may
    itself contain "&" or "/"."""
    match = SEARCH_PATH.match(raw_path)
    if not match:
        return None
    extra = dict(urllib.parse.parse_qsl(match.group(2).replace("+", "%2B")))
    skip = extra.get("skip", "0")
    if not extra.get("search") or not re.fullmatch(r"[0-9]{1,5}", skip):
        return None
    return match.group(1), extra["search"], int(skip)


def catalog_extra(text):
    """(skip, genre) from "genre=Romance&skip=20"; None if it isn't something this addon offers."""
    skip, genre = 0, None
    for part in (text or "").split("&") if text else []:
        name, _, value = part.partition("=")
        if name == "skip" and re.fullmatch(r"[0-9]{1,5}", value):
            skip = int(value)
        elif name == "genre":
            genre = value or None
        else:
            return None
    return skip, genre


class Handler(BaseHTTPRequestHandler):
    server_version = "asian-drama"
    sys_version = ""

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        settings = None
        configured = SETTINGS_PATH.match(path)
        if configured and configured.group("token") not in RESERVED_SEGMENTS:
            if configured.group("rest").rstrip("/") == "/configure":
                return self.reply_page(personal=True)  # the page reads the settings from its own address
            try:
                settings = decode_settings(configured.group("token"))
            except SettingsError as error:
                return self.reply_json({"error": f"These settings can't be used: {error}."},
                                       status=400, cache_seconds=0)
            path = BASE_PATH + configured.group("rest")

        if path.rstrip("/") in (BASE_PATH, f"{BASE_PATH}/configure"):
            return self.reply_page()
        if path in STATIC_FILES:
            return self.reply_file(*STATIC_FILES[path])
        if path == f"{BASE_PATH}/api/samples":
            return self.reply_json({"titles": sample_titles()}, cache_seconds=300)
        if path in (f"{BASE_PATH}/manifest.json", f"{BASE_PATH}/manifest.json/"):
            return self.reply_json(manifest_for(settings), cache_seconds=3600 if settings is None else 600)

        token = TMDB_KEY_CONTEXT.set(settings["tmdb_key"] if settings else "")
        try:
            return self.reply_catalog(path, settings)
        finally:
            TMDB_KEY_CONTEXT.reset(token)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path != f"{BASE_PATH}/api/check-mdblist":
            return self.reply_json({"error": "not found"}, status=404, cache_seconds=0)
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= 4096:
            return self.reply_json({"ok": False, "reason": "Bad request."}, status=400, cache_seconds=0)
        try:
            key = str(json.loads(self.rfile.read(length)).get("key") or "").strip()
        except (ValueError, AttributeError):
            return self.reply_json({"ok": False, "reason": "Bad request."}, status=400, cache_seconds=0)
        self.reply_json(check_mdblist_key(key), cache_seconds=0)

    def do_HEAD(self):
        self.do_GET()  # send_body leaves the body out

    def send_body(self, body):
        if self.command != "HEAD":
            self.wfile.write(body)

    def reply_page(self, personal=False):
        try:
            body = configure_page()
        except OSError:
            return self.reply_json({"error": "the configure page is missing"}, status=500, cache_seconds=0)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in PAGE_HEADERS.items():
            self.send_header(name, value)
        if personal:  # such an address can carry someone's keys: keep it out of search engines
            self.send_header("X-Robots-Tag", "noindex")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.send_body(body)

    def reply_file(self, file_path, content_type):
        try:
            with open(file_path, "rb") as file:
                body = file.read()
        except OSError:
            return self.reply_json({"error": "not found"}, status=404, cache_seconds=0)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.send_body(body)

    def reply_catalog(self, path, settings):
        search = search_request(urllib.parse.urlsplit(self.path).path)
        if search:
            media, title, skip = search
            prefixes = [country["id"] for country in settings["countries"]] if settings else list(ORIGINS)
            try:
                metas = search_page(media, title, skip, prefixes) if skip <= MAX_SKIP else []
            except UpstreamError as error:
                self.log_message("TMDB error for a search: %s", error)
                return self.reply_json({"metas": []}, status=502, cache_seconds=0)
            return self.reply_json({"metas": personalize(metas, settings)}, cache_seconds=600)
        match = CATALOG_PATH.match(path)
        catalog_id = match.group("id") if match else None
        known = catalog_id in CATALOGS or catalog_id in MDL_ONLY_CATALOGS
        media = CATALOGS[catalog_id][1] if catalog_id in CATALOGS else "series"
        extra = catalog_extra(match.group("extra")) if match else None
        if not known or match.group("type") != media or extra is None:
            return self.reply_json({"error": "not found"}, status=404, cache_seconds=3600)
        skip, genre = extra
        if skip > (MAX_SKIP_POPULAR if catalog_id.endswith("-popular") else MAX_SKIP) or (genre and genre not in genres_for(catalog_id)):
            return self.reply_json({"metas": []}, cache_seconds=3600)

        mdl_list = _mdl_lists.get(catalog_id)
        if genre and media == "series" and not catalog_id.endswith("-popular"):
            metas = [meta for meta in mdl_list or [] if genre in meta["_genres"]]
            metas = personalize(metas[skip:skip + PAGE_SIZE], settings)
            return self.reply_json({"metas": metas}, cache_seconds=600)
        if mdl_list:
            metas = personalize(mdl_list[skip:skip + PAGE_SIZE], settings)
            return self.reply_json({"metas": metas}, cache_seconds=600)
        try:
            if genre and media == "series":
                metas = genre_page(catalog_id, genre, skip)
            else:
                metas = catalog_page(catalog_id, skip, genre)
        except UpstreamError as error:
            self.log_message("TMDB error for %s: %s", path, error)
            return self.reply_json({"metas": []}, status=502, cache_seconds=0)
        self.reply_json({"metas": personalize(metas, settings)}, cache_seconds=600)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def reply_json(self, payload, status=200, cache_seconds=300):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", f"public, max-age={cache_seconds}" if cache_seconds else "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.send_body(body)

    def log_message(self, fmt, *args):
        sys.stderr.write(redact(fmt % args) + "\n")


def main():
    if not TMDB_KEY:
        sys.exit("TMDB_API_KEY is not set (see /etc/drama-addon.env)")
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    load_mdl_details()
    threading.Thread(target=mdl_refresher, name="mdl-refresher", daemon=True).start()
    threading.Thread(target=mdl_web_checker, name="mdl-web-checker", daemon=True).start()
    threading.Thread(target=mdblist_worker, name="mdblist-ratings", daemon=True).start()
    print(f"asian-drama addon listening on {LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
