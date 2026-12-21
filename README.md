<div align="center">

<img src="logo.jpg" alt="" width="120">

# Asian Drama & Movies

A K-drama and Asian drama catalog addon for Nuvio and Stremio. Browse and search Korean, Chinese, Japanese, Thai, Taiwanese, Hong Kong and Filipino dramas and movies
in [Nuvio](https://github.com/NuvioMedia) or Stremio.

**[Configure and install](https://nuvio.putrinaqibah.com/drama/configure)**

</div>

![Nuvio's home screen with the addon's Trending this week row](docs/nuvio-home.jpg)

## What you get

- **Trending this week:** what drama fans are watching, updated daily.
- **Rows for each country:** airing now, new, upcoming and popular dramas, plus new, upcoming and popular movies.
- **Top rated:** the highest-rated Asian dramas, whichever countries you pick.
- **Search:** find Asian dramas and movies by English or original title.
- **Genres:** filter by Romance, Historical, Medical, Thriller and more in Discover.
- **Less clutter:** web dramas, vertical short dramas and variety shows are kept out of the rows.

This is a **catalog** addon. It helps you find something to watch, but it has no streams and doesn't
change what your other addons find.

## Install

1. Open the **[configure page](https://nuvio.putrinaqibah.com/drama/configure)**.
2. Pick your countries and rows. Taiwan, Hong Kong and the Philippines are off until you turn them on.
3. Press **Install in Nuvio** or **Install in Stremio**, or copy the link and paste it into your app.

Happy with the defaults? Use this link instead. Its Chinese rows include Taiwan and Hong Kong:

```
https://nuvio.putrinaqibah.com/drama/manifest.json
```

![The configure page](docs/configure.jpg)

### Changing your options later

Your choices are stored in your install link, so an addon you've already installed doesn't change by
itself. Open the configure page, make your changes, install with the new link, then remove the old copy.
The **Save** button remembers your choices in your browser for next time.

<img src="docs/saved.jpg" alt="The pop-up after saving your options" width="260">

### Posters and your own keys

- **Posters:** PostersPlus, plain TMDB, or a link to your own poster service.
- **TMDB key** (optional): used first for your own requests.
- **MDBList key** (optional): adds IMDb, Rotten Tomatoes, Letterboxd and Metacritic scores to descriptions.

Your keys are kept only in your install link. The server doesn't store or log them. Anyone who has your
link can use your keys, so share the configure page, not your link.

## Questions

**Why is a show missing?** It may not be on TMDB yet, or it may have been filtered out as a web drama or
variety show. Try searching for it: search includes web dramas.

**Why does a title have no logo?** Neither fanart.tv nor TMDB has a suitable one yet. This is common for
new shows.

**I see every row twice.** Two copies are installed. Remove the older one.

Something else? [Open an issue](https://github.com/putrinaq/Nuvio-Asian-Drama-Catalog-Addon/issues).

## Run it yourself

Self-hosting is welcome. You need a free [TMDB API key](https://www.themoviedb.org/settings/api) and either
Docker or Python. First, get the code:

```bash
git clone https://github.com/putrinaq/Nuvio-Asian-Drama-Catalog-Addon.git
cd Nuvio-Asian-Drama-Catalog-Addon
```

### With Docker

```bash
cp .env.example .env      # then open .env and add your TMDB key
docker compose up -d
```

To update later: `git pull && docker compose up -d --build`

### With Python

Python 3.10 or newer, with nothing else to install. Pillow is optional, and lets the addon skip logos too dark
to read.

```bash
TMDB_API_KEY=your_key python3 drama_addon.py
```

### Then

Open http://localhost:5341/drama/configure and install from there.

- **Other devices:** open the page by your computer's address instead of `localhost`, for example
  `http://192.168.1.10:5341/drama/configure`. With Python, also set `LISTEN_HOST=0.0.0.0`. Some apps only accept
  HTTPS addresses.
- **On the internet:** put it behind HTTPS with a reverse proxy such as Caddy or nginx.
- **Saved lists:** Trending, Airing now, Top rated and drama genres use lists I keep on my server. Your copy
  downloads them every 6 hours. My server sees your server's IP address, but not your keys or what you watch.
- **Without that data,** those rows fall back to TMDB and drama genres stay empty. Set `MDL_LISTS_URL=` (empty)
  to turn the download off.
- `deploy/` has an example systemd service.

## Credits

Data from [TMDB](https://www.themoviedb.org) and other sources. Posters by
PostersPlus, logos from [fanart.tv](https://fanart.tv) and TMDB, ratings from [MDBList](https://mdblist.com).

This project isn't affiliated with any of them, or with Nuvio or Stremio. This product uses the TMDB API
but is not endorsed or certified by TMDB.

## License

[MIT](LICENSE). The posters in the screenshots belong to their owners.
