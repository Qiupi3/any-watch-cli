# any-watch-web 🎬

Netflix-style browser UI for the **any-watch** streaming engine.

The web module is a thin UI layer: search, episode lookup, stream resolution,
subtitle proxying and external-player support are all powered by the existing
`any-watch-core` engine and the category providers (`any-watch-flix`,
`any-watch-anime`, `any-watch-drama`).

## Run

```bash
# after installing the wheels (or `uv run` from the repo)
any-watch-web
any-watch web
```

Then open <http://127.0.0.1:8765>.

### Options

| Flag | Default | Description |
|---|---|---|
| `--host` | `127.0.0.1` | Interface to bind |
| `--port` | `8765` | Port to listen on |
| `--open` | off | Open the UI in the default browser |
| `-v`, `--version` | | Show the package version |

## Features

* Netflix-inspired dark UI with hero billboard, horizontal poster rows,
  hover cards, detail modal and full-screen player.
* Best-effort IMDb metadata enrichment (poster, backdrop, synopsis, IMDb
  rating, genres, cast, director, runtime, country, awards, IMDb link) using
  IMDb's public suggestion endpoint + Cinemeta; falls back to provider metadata
  when offline. Disable with `ANY_WATCH_NO_IMDB=1`.
* Search across every provider (or limit to a category / site).
* Episode picker and quality/subtitle selection.
* HLS playback via hls.js (loaded on demand) and direct MP4 playback.
* Subtitles served through the core `StreamProxy`, with referer handling.
* Automatic mirror fallback when a provider returns alternate streams.
* "Play in desktop player" button that delegates to the core `mpv`/`vlc`/`iina`
  launcher.
