# any-watch-flix

Stream movies and TV shows from **FlixHQ, LK21, IDLIX, and Loklok**.

```bash
any-watch-flix "Inception"
any-watch-flix "Breaking Bad" -s 1 -e 1-3
any-watch-flix "Interstellar" --sub eng

# Pick a site (the picker shows each site's max quality)
any-watch-flix "Inception" --site idlix
any-watch-flix "Inception" --site loklok
any-watch-flix "Interstellar" --site lk21

# List every flix site and mirror
any-watch-flix --list-sites
```

Loklok uses its signed H5 API for search/metadata and softsub tracks, with
HLS playback from the free preview stream.
