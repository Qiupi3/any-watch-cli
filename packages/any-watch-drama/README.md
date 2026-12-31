# any-watch-drama

Stream Korean (KDrama), Chinese (CDrama), and other Asian dramas in your terminal from **KissKH, Dramacool, Nontongo, and NaraShika**.

```bash
any-watch-drama "Queen of Tears"
any-watch-drama "Hidden Love" -e 1-5
any-watch-drama "Crash Landing on You" --sub ind

# Pick a site
any-watch-drama "Squid Game" --site kisskh

# Interactive site picker
any-watch-drama

# List every drama site and mirror
any-watch-drama --list-sites
```

KissKH is the primary API-backed provider. Dramacool adds a current HTML search/detail catalog and resolves its episode players through KissKH's full-playback API, with an automatic FlixHQ fallback when KissKH's only source is an unavailable third-party host. NaraShika uses a GMR-based scraper with mirror domains selected automatically.
