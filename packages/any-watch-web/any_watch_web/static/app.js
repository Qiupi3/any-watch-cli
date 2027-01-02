/* AnyWatch Web UI — Netflix-inspired front-end for the any-watch engine. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const CATEGORY_LABELS = {
    all: "All categories",
    flix: "Movies & TV",
    anime: "Anime",
    drama: "Drama",
  };

  const CATEGORY_ICONS = {
    movie: "🎞️",
    series: "📺",
    anime: "🎌",
    drama: "📺",
  };

  const HOME_ROWS = {
    all: [
      { title: "Popular Movies & TV", category: "flix", query: "Inception", ranked: true },
      { title: "Anime Spotlight", category: "anime", query: "Solo Leveling" },
      { title: "K-Drama & C-Drama", category: "drama", query: "Queen of Tears" },
    ],
    flix: [
      { title: "Movies & TV", category: "flix", query: "Inception", ranked: true },
      { title: "More Movies & TV", category: "flix", query: "Breaking Bad" },
    ],
    anime: [
      { title: "Anime", category: "anime", query: "Solo Leveling", ranked: true },
      { title: "Anime Spotlight", category: "anime", query: "Frieren" },
    ],
    drama: [
      { title: "K-Drama & C-Drama", category: "drama", query: "Queen of Tears", ranked: true },
      { title: "More Drama", category: "drama", query: "Crash Landing on You" },
    ],
  };

  const HLS_CDNS = [
    "https://cdn.jsdelivr.net/npm/hls.js@1.5.17/dist/hls.min.js",
    "https://unpkg.com/hls.js@1.5.17/dist/hls.min.js",
    "https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js",
  ];

  const DEFAULT_HERO = {
    kicker: "ANYWATCH FEATURED",
    title: "Unlimited movies, TV shows & anime.",
    desc: "Search across every streaming site from one place. Pick a title, choose an episode, and press play — right in your browser.",
    primary: "Start Watching",
    secondary: "Discover",
  };

  const state = {
    category: "all",
    query: "",
    generation: 0,
    featured: null,
    config: { sub_language: "eng", quality: "auto" },
    searchCache: new Map(),
    modal: {
      item: null,
      episodes: [],
      selectedEpisode: null,
      loading: false,
      requestId: 0,
    },
    player: {
      data: null,
      index: 0,
      hls: null,
      loadToken: 0,
      activeToken: 0,
      preparing: false,
      videoFallbackTried: false,
      item: null,
      episode: null,
    },
    hlsPromise: null,
    toastTimer: null,
  };

  // ------------------------------------------------------------------ helpers
  async function fetchJSON(url, options) {
    const response = await fetch(url, options);
    let data = null;
    try {
      data = await response.json();
    } catch (_) {
      data = null;
    }
    if (!response.ok) {
      const message =
        (data && (data.error || data.message)) ||
        `Request failed (${response.status})`;
      throw new Error(message);
    }
    return data;
  }

  function showToast(message, neutral = false) {
    const toast = $("toast");
    toast.textContent = message;
    toast.classList.toggle("neutral", neutral);
    toast.classList.remove("hidden");
    window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(() => {
      toast.classList.add("hidden");
    }, 4200);
  }

  function typeLabel(type) {
    switch ((type || "").toLowerCase()) {
      case "movie":
        return "MOVIE";
      case "series":
        return "SERIES";
      case "anime":
        return "ANIME";
      case "drama":
        return "DRAMA";
      default:
        return (type || "TITLE").toUpperCase();
    }
  }

  function cssUrl(url) {
    return `url("${String(url).replace(/["\\\n\r]/g, (c) => `\\${c}`)}")`;
  }

  function buildFallback(item, compact = false) {
    const fallback = document.createElement("div");
    fallback.className = "card-fallback";
    if (!compact) {
      const icon = document.createElement("div");
      icon.className = "fallback-icon";
      icon.textContent = CATEGORY_ICONS[(item.media_type || "").toLowerCase()] || "🎬";
      fallback.appendChild(icon);
    }
    const title = document.createElement("div");
    title.className = "fallback-title";
    title.textContent = item.title || "Untitled";
    fallback.appendChild(title);
    return fallback;
  }

  function attachPoster(container, item, compact = false) {
    const primary = item && item.thumbnail;
    if (!primary) {
      container.appendChild(buildFallback(item || { title: "Untitled" }, compact));
      return;
    }
    const img = document.createElement("img");
    img.className = "card-poster";
    img.alt = item.title || "Poster";
    img.loading = "lazy";
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    let triedFallback = false;
    img.addEventListener("error", () => {
      const fallback = item && item.poster_fallback;
      if (!triedFallback && fallback && fallback !== primary) {
        triedFallback = true;
        img.src = fallback;
        return;
      }
      img.remove();
      container.appendChild(buildFallback(item, compact));
    });
    img.src = primary;
    container.appendChild(img);
  }

  function fillMeta(container, item) {
    container.replaceChildren();
    const add = (text, className) => {
      const span = document.createElement("span");
      if (className) span.className = className;
      span.textContent = text;
      container.appendChild(span);
      return span;
    };
    add("98% Match", "match");
    if (item.rating) add(`★ ${item.rating} IMDb`, "rating");
    if (item.year) add(String(item.year));
    add(typeLabel(item.media_type), "badge");
    if (item.quality) add(item.quality, "badge");
    add(item.provider || item.site_name || "AnyWatch");
  }

  // -------------------------------------------------------------------- hero
  function setHero(item) {
    state.featured = item || null;
    const backdrop = $("hero-backdrop");
    const kicker = document.querySelector(".hero-kicker");
    const title = document.querySelector(".hero-title");
    const desc = document.querySelector(".hero-desc");
    const actions = document.querySelector(".hero-actions");
    const primaryLabel = $("hero-primary-label");
    const secondaryLabel = $("hero-secondary-label");

    // Remove any previously injected meta row.
    const oldMeta = actions.previousElementSibling;
    if (oldMeta && oldMeta.classList.contains("hero-meta")) oldMeta.remove();

    if (item) {
      backdrop.classList.add("has-image");
      const art = item.backdrop || item.thumbnail;
      if (art) {
        backdrop.style.backgroundImage = cssUrl(art);
      } else {
        backdrop.style.backgroundImage = "";
      }
      kicker.textContent = `${CATEGORY_LABELS[item.category] || item.category || "Featured"} • ${item.provider || item.site_name || "AnyWatch"}`;
      title.textContent = item.title || "Untitled";
      const meta = document.createElement("div");
      meta.className = "hero-meta";
      fillMeta(meta, item);
      if (item.tags && item.tags.length) {
        const tags = document.createElement("span");
        tags.textContent = `• ${item.tags.slice(0, 3).join(" • ")}`;
        meta.appendChild(tags);
      }
      actions.parentNode.insertBefore(meta, actions);
      desc.textContent =
        item.description ||
        `Watch ${item.title || "this title"} from ${item.provider || item.site_name || "AnyWatch"} in the browser or your desktop player.`;
      primaryLabel.textContent = "Play";
      secondaryLabel.textContent = "More Info";
    } else {
      backdrop.classList.remove("has-image");
      backdrop.style.backgroundImage = "";
      kicker.textContent = DEFAULT_HERO.kicker;
      title.textContent = DEFAULT_HERO.title;
      desc.textContent = DEFAULT_HERO.desc;
      primaryLabel.textContent = DEFAULT_HERO.primary;
      secondaryLabel.textContent = DEFAULT_HERO.secondary;
    }
  }

  // -------------------------------------------------------------- search api
  async function fetchSearch(query, category, site) {
    const key = `${category || "all"}|${site || ""}|${query.trim().toLowerCase()}`;
    const cached = state.searchCache.get(key);
    if (cached && Date.now() - cached.at < 2 * 60 * 1000) {
      return cached.data;
    }
    const params = new URLSearchParams({ q: query });
    if (category && category !== "all") params.set("category", category);
    if (site) params.set("site", site);
    const data = await fetchJSON(`/api/search?${params.toString()}`);
    state.searchCache.set(key, { at: Date.now(), data });
    return data;
  }

  // -------------------------------------------------------------------- rows
  function cardElement(item, options = {}) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "card";
    card.setAttribute("aria-label", `${item.title} — ${item.provider}`);

    attachPoster(card, item);

    const badge = document.createElement("span");
    badge.className = "card-top-badge";
    badge.textContent = item.provider || item.site_name || "AnyWatch";
    card.appendChild(badge);

    if (options.rank) {
      const rank = document.createElement("span");
      rank.className = "card-rank";
      rank.textContent = String(options.rank);
      card.appendChild(rank);
    }

    const overlay = document.createElement("div");
    overlay.className = "card-overlay";

    const title = document.createElement("p");
    title.className = "card-overlay-title";
    title.textContent = item.title || "Untitled";
    overlay.appendChild(title);

    const meta = document.createElement("p");
    meta.className = "card-overlay-meta";
    const parts = [];
    if (item.rating) parts.push(`★ ${item.rating}`);
    if (item.year) parts.push(item.year);
    parts.push(typeLabel(item.media_type));
    if (item.tags && item.tags.length) parts.push(item.tags.slice(0, 2).join(", "));
    meta.textContent = parts.join(" • ");
    overlay.appendChild(meta);

    const play = document.createElement("span");
    play.className = "card-play";
    play.textContent = "▶ Play";
    overlay.appendChild(play);

    card.appendChild(overlay);
    card.addEventListener("click", () => openModal(item));
    return card;
  }

  function rowElement(title, items, options = {}) {
    const section = document.createElement("section");
    section.className = "row";

    const heading = document.createElement("h2");
    heading.className = "row-title";
    heading.textContent = title;
    if (options.subtitle) {
      const sub = document.createElement("span");
      sub.className = "row-sub";
      sub.textContent = options.subtitle;
      heading.appendChild(sub);
    }
    section.appendChild(heading);

    if (!items || !items.length) {
      if (options.message) {
        const msg = document.createElement("p");
        msg.className = "row-message";
        msg.textContent = options.message;
        section.appendChild(msg);
      }
      return section;
    }

    const track = document.createElement("div");
    track.className = "row-track";
    items.forEach((item, index) => {
      const opts = {};
      if (options.ranked) opts.rank = index + 1;
      track.appendChild(cardElement(item, opts));
    });
    section.appendChild(track);
    return section;
  }

  function skeletonRow(title) {
    const section = document.createElement("section");
    section.className = "row skeleton-row";
    const heading = document.createElement("h2");
    heading.className = "row-title";
    heading.textContent = title;
    section.appendChild(heading);
    const track = document.createElement("div");
    track.className = "row-track";
    for (let i = 0; i < 7; i += 1) {
      const card = document.createElement("div");
      card.className = "skeleton skeleton-card";
      track.appendChild(card);
    }
    section.appendChild(track);
    return section;
  }

  function clearRows() {
    $("rows").replaceChildren();
    $("empty-state").classList.add("hidden");
  }

  function showEmpty(title, message) {
    $("empty-title").textContent = title;
    $("empty-message").textContent = message;
    $("empty-state").classList.remove("hidden");
  }

  // ----------------------------------------------------------------- browse
  function setActiveNav(category) {
    document.querySelectorAll(".nav-link").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.category === category);
    });
  }

  async function loadBrowse(category) {
    state.category = category;
    state.query = "";
    $("search-input").value = "";
    $("search-clear").hidden = true;
    setActiveNav(category);

    const generation = ++state.generation;
    clearRows();
    setHero(null);

    const configs = HOME_ROWS[category] || HOME_ROWS.all;
    const placeholders = configs.map((cfg) => {
      const section = skeletonRow(cfg.title);
      $("rows").appendChild(section);
      return section;
    });

    let featuredSet = false;
    let anyItems = false;

    await Promise.all(
      configs.map(async (cfg, index) => {
        let items = [];
        let message = "";
        try {
          const data = await fetchSearch(cfg.query, cfg.category, null);
          items = data.results || [];
          if (!items.length && data.warnings && data.warnings.length) {
            message = data.warnings[0];
          }
        } catch (err) {
          message = err.message || "Could not load this collection.";
        }
        if (generation !== state.generation) return;

        const row = rowElement(cfg.title, items, {
          ranked: Boolean(cfg.ranked),
          subtitle: items.length ? "Curated picks" : "",
          message,
        });
        placeholders[index].replaceWith(row);

        if (items.length) {
          anyItems = true;
          if (!featuredSet) {
            featuredSet = true;
            const withArt = items.find((it) => it.thumbnail && it.description) || items[0];
            setHero(withArt);
          }
        }
      })
    );

    if (generation !== state.generation) return;
    if (!anyItems) {
      showEmpty(
        "No titles loaded",
        "The streaming sites may be unreachable right now. Try the search bar above or check your connection."
      );
    }
  }

  // ----------------------------------------------------------------- search
  async function runSearch(query) {
    const trimmed = (query || "").trim();
    if (!trimmed) {
      await loadBrowse(state.category);
      return;
    }

    state.query = trimmed;
    $("search-input").value = trimmed;
    $("search-clear").hidden = false;
    const generation = ++state.generation;

    clearRows();
    setHero(null);
    const loading = skeletonRow(`Searching for “${trimmed}”`);
    $("rows").appendChild(loading);

    let data;
    try {
      data = await fetchSearch(trimmed, state.category, null);
    } catch (err) {
      if (generation !== state.generation) return;
      loading.remove();
      showEmpty("Search failed", err.message || "Could not reach the search API.");
      return;
    }
    if (generation !== state.generation) return;

    const results = data.results || [];
    loading.remove();

    if (!results.length) {
      const hint =
        data.warnings && data.warnings.length
          ? ` ${data.warnings[0]}`
          : " Try a different spelling, title, or category.";
      showEmpty(`No results for “${trimmed}”`, `Nothing matched that search.${hint}`);
      return;
    }

    const featured =
      results.find((it) => it.thumbnail && it.description) || results[0];
    setHero(featured);

    const grouped = new Map();
    results.forEach((item) => {
      const key = item.category || "other";
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key).push(item);
    });

    const order = ["flix", "anime", "drama"];
    const keys = [
      ...order.filter((key) => grouped.has(key)),
      ...Array.from(grouped.keys()).filter((key) => !order.includes(key)),
    ];

    keys.forEach((key, index) => {
      const items = grouped.get(key);
      const label =
        keys.length === 1
          ? `Search results for “${trimmed}”`
          : CATEGORY_LABELS[key] || key;
      const row = rowElement(label, items, {
        ranked: index === 0,
        subtitle: `${items.length} title${items.length === 1 ? "" : "s"}`,
      });
      $("rows").appendChild(row);
    });
  }

  // ------------------------------------------------------------------ modal
  function closeModal() {
    $("modal").classList.add("hidden");
    if ($("player-overlay").classList.contains("hidden")) {
      document.body.classList.remove("modal-open");
    }
    state.modal.requestId += 1;
  }

  function setFact(id, label, value) {
    const el = $(id);
    if (!el) return;
    el.replaceChildren();
    if (!value) {
      el.classList.add("hidden");
      return;
    }
    el.classList.remove("hidden");
    const span = document.createElement("span");
    span.textContent = `${label}: `;
    el.appendChild(span);
    el.appendChild(document.createTextNode(String(value)));
  }

  function renderModal(item) {
    const hero = $("modal-hero");
    const art = item.backdrop || item.thumbnail;
    if (art) {
      hero.style.backgroundImage = cssUrl(art);
    } else {
      hero.style.backgroundImage = "";
    }
    $("modal-title").textContent = item.title || "Untitled";
    fillMeta($("modal-meta"), item);
    $("modal-description").textContent =
      item.description ||
      "No synopsis is available for this title from the provider.";

    setFact(
      "modal-site",
      "Provider",
      `${item.provider || item.site_name || "AnyWatch"}${item.site_name ? ` (${item.site_name})` : ""}`
    );
    setFact(
      "modal-tags",
      "Genre / tags",
      item.tags && item.tags.length ? item.tags.join(", ") : "Not provided"
    );
    setFact(
      "modal-quality",
      "Quality",
      `${item.quality ? `up to ${item.quality}` : "auto"}${item.subtitle_format ? ` · ${item.subtitle_format}` : ""}`
    );
    setFact("modal-runtime", "Runtime", item.runtime);
    setFact(
      "modal-cast",
      "Cast",
      item.cast && item.cast.length ? item.cast.join(", ") : null
    );
    setFact(
      "modal-director",
      "Director",
      item.director && item.director.length ? item.director.join(", ") : null
    );
    setFact(
      "modal-writer",
      "Writer",
      item.writer && item.writer.length ? item.writer.join(", ") : null
    );
    setFact("modal-country", "Country", item.country);
    setFact("modal-awards", "Awards", item.awards);

    const imdbP = $("modal-imdb");
    imdbP.replaceChildren();
    if (item.imdb_url) {
      imdbP.classList.remove("hidden");
      const link = document.createElement("a");
      link.href = item.imdb_url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const ratingText = item.rating ? ` · ★ ${item.rating}` : "";
      link.textContent = `View on IMDb${ratingText} ↗`;
      imdbP.appendChild(link);
    } else {
      imdbP.classList.add("hidden");
    }

    $("modal-play").disabled = true;
    $("modal-launch").disabled = true;
    $("modal-play-label").textContent = "Play";
    const episodes = $("episodes");
    episodes.replaceChildren();
    const status = document.createElement("div");
    status.className = "episode-status";
    const spinner = document.createElement("div");
    spinner.className = "spinner";
    const text = document.createElement("span");
    text.textContent = "Loading episodes…";
    status.appendChild(spinner);
    status.appendChild(text);
    episodes.appendChild(status);
  }

  function renderEpisodes(item, episodes) {
    const container = $("episodes");
    container.replaceChildren();
    $("modal-play").disabled = episodes.length === 0;
    $("modal-launch").disabled = episodes.length === 0;

    if (!episodes.length) {
      const status = document.createElement("div");
      status.className = "episode-status";
      status.textContent = "No playable episodes were returned by this provider.";
      container.appendChild(status);
      return;
    }

    state.modal.selectedEpisode = episodes[0];

    const heading = document.createElement("div");
    heading.className = "episodes-heading";
    const h3 = document.createElement("h3");
    const count = document.createElement("span");
    const isSingleMovie =
      episodes.length === 1 && (item.media_type || "").toLowerCase() === "movie";
    h3.textContent = isSingleMovie ? "Ready to play" : "Episodes";
    count.textContent = isSingleMovie
      ? item.provider || "AnyWatch"
      : `${episodes.length} episode${episodes.length === 1 ? "" : "s"}`;
    heading.appendChild(h3);
    heading.appendChild(count);
    container.appendChild(heading);

    const list = document.createElement("div");
    list.className = "episode-list";

    episodes.forEach((ep) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "episode-btn";
      const name = document.createElement("span");
      name.className = "ep-name";
      name.textContent = isSingleMovie
        ? `Play ${item.title || "movie"}`
        : ep.display_name || `Episode ${ep.number}`;
      const play = document.createElement("span");
      play.className = "ep-play";
      play.textContent = "▶ Play";
      btn.appendChild(name);
      btn.appendChild(play);
      btn.addEventListener("click", () => {
        list.querySelectorAll(".episode-btn").forEach((el) => el.classList.remove("active"));
        btn.classList.add("active");
        state.modal.selectedEpisode = ep;
        playEpisode(item, ep);
      });
      list.appendChild(btn);
    });

    container.appendChild(list);
  }

  async function openModal(item) {
    state.modal.item = item;
    state.modal.episodes = [];
    state.modal.selectedEpisode = null;
    state.modal.loading = true;
    const requestId = ++state.modal.requestId;

    renderModal(item);
    $("modal").classList.remove("hidden");
    document.body.classList.add("modal-open");

    try {
      const data = await fetchJSON(
        `/api/episodes?token=${encodeURIComponent(item.token)}`
      );
      if (requestId !== state.modal.requestId) return;
      state.modal.episodes = data.episodes || [];
      state.modal.loading = false;
      renderEpisodes(item, state.modal.episodes);
    } catch (err) {
      if (requestId !== state.modal.requestId) return;
      state.modal.loading = false;
      const container = $("episodes");
      container.replaceChildren();
      const status = document.createElement("div");
      status.className = "episode-status";
      status.textContent = err.message || "Could not load episodes.";
      container.appendChild(status);
      showToast(err.message || "Could not load episodes.");
    }
  }

  async function launchExternal() {
    const ep = state.modal.selectedEpisode;
    if (!ep) {
      showToast("No episode selected yet.", true);
      return;
    }
    const btn = $("modal-launch");
    btn.disabled = true;
    try {
      const data = await fetchJSON("/api/launch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          episode: ep.token,
          quality: state.config.quality === "auto" ? null : state.config.quality,
          sub: state.config.sub_language,
        }),
      });
      showToast(data.message || "Opening desktop player…", true);
    } catch (err) {
      showToast(err.message || "Could not launch the desktop player.");
    } finally {
      btn.disabled = false;
    }
  }

  // ----------------------------------------------------------------- player
  function ensureHls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (state.hlsPromise) return state.hlsPromise;
    state.hlsPromise = new Promise((resolve, reject) => {
      let index = 0;
      const tryNext = () => {
        if (window.Hls) {
          resolve(window.Hls);
          return;
        }
        if (index >= HLS_CDNS.length) {
          state.hlsPromise = null;
          reject(
            new Error(
              "Could not load hls.js. Check your internet connection and try again."
            )
          );
          return;
        }
        const script = document.createElement("script");
        script.src = HLS_CDNS[index++];
        script.async = true;
        script.onload = () => {
          if (window.Hls) resolve(window.Hls);
          else {
            script.remove();
            tryNext();
          }
        };
        script.onerror = () => {
          script.remove();
          tryNext();
        };
        document.head.appendChild(script);
      };
      tryNext();
    });
    return state.hlsPromise;
  }

  function cleanupPlayback() {
    state.player.preparing = true;
    if (state.player.hls) {
      try {
        state.player.hls.destroy();
      } catch (_) {
        /* ignore */
      }
      state.player.hls = null;
    }
    const video = $("video");
    video.pause();
    video.removeAttribute("src");
    video.querySelectorAll("track").forEach((track) => track.remove());
    while (video.firstChild) video.removeChild(video.firstChild);
    try {
      video.load();
    } catch (_) {
      /* ignore */
    }
  }

  function showPlayerLoading(show) {
    $("player-loading").classList.toggle("hidden", !show);
  }

  function showPlayerError(message) {
    showPlayerLoading(false);
    $("player-error-message").textContent =
      message || "The stream could not be played. The host may be down or IP-bound.";
    const total = state.player.data && state.player.data.candidates
      ? state.player.data.candidates.length
      : 1;
    $("player-next").classList.toggle("hidden", total < 2);
    $("player-error").classList.remove("hidden");
  }

  function hidePlayerError() {
    $("player-error").classList.add("hidden");
  }

  function subtitleLangCode(lang) {
    const value = (lang || "").toLowerCase();
    if (value.includes("ind") || value === "id") return "id";
    if (value.includes("eng") || value === "en") return "en";
    return value.slice(0, 5) || "und";
  }

  function addSubtitleTracks(subtitles, chosenSub) {
    const video = $("video");
    const preferred = (chosenSub || "eng").toLowerCase();
    let selectedIndex = -1;
    (subtitles || []).forEach((sub, index) => {
      const track = document.createElement("track");
      track.kind = "captions";
      track.label = sub.label || `Subtitle ${index + 1}`;
      track.srclang = subtitleLangCode(sub.lang);
      track.src = sub.url;
      const label = (sub.label || "").toLowerCase();
      const lang = (sub.lang || "").toLowerCase();
      const matches =
        lang.includes(preferred) ||
        (preferred === "ind" && (lang.includes("id") || label.includes("indo"))) ||
        (preferred === "eng" && (lang.includes("en") || label.includes("english")));
      if (matches && selectedIndex === -1) {
        track.default = true;
        selectedIndex = index;
      }
      video.appendChild(track);
    });
    if (selectedIndex === -1 && video.querySelector("track")) {
      video.querySelector("track").default = true;
      selectedIndex = 0;
    }
    // Only load the preferred track. Setting the others to "hidden" would make
    // the browser fetch every subtitle through the stream proxy eagerly.
    window.setTimeout(() => {
      if (!video.textTracks) return;
      const selected = selectedIndex >= 0 ? selectedIndex : 0;
      for (let i = 0; i < video.textTracks.length; i += 1) {
        video.textTracks[i].mode = i === selected ? "showing" : "disabled";
      }
    }, 0);
  }

  async function loadCandidate(index) {
    const data = state.player.data;
    if (!data || !data.candidates || !data.candidates.length) return;
    const safeIndex = ((index % data.candidates.length) + data.candidates.length) % data.candidates.length;
    const candidate = data.candidates[safeIndex];
    const loadToken = ++state.player.loadToken;
    state.player.activeToken = loadToken;
    state.player.index = safeIndex;
    state.player.videoFallbackTried = false;

    hidePlayerError();
    showPlayerLoading(true);
    cleanupPlayback();

    const total = data.candidates.length;
    $("player-mirror").textContent =
      total > 1 ? `Mirror ${safeIndex + 1}/${total}` : "Direct stream";

    addSubtitleTracks(candidate.subtitles, data.chosen_sub);

    const video = $("video");
    const isHls =
      candidate.kind === "hls" || /\.m3u8(?:$|[?#])/i.test(candidate.play_url || "");
    const canNativeHls = Boolean(
      video.canPlayType("application/vnd.apple.mpegurl")
    );

    if (!isHls) {
      state.player.preparing = false;
      video.src = candidate.play_url;
      video.load();
      video.play().catch(() => {
        /* autoplay can be blocked; controls remain available */
      });
      return;
    }

    // Prefer hls.js even when the browser reports native HLS support.
    // Chromium and Safari's native HLS path keeps only a short forward buffer
    // and repeatedly aborts range requests, which causes periodic stalls on
    // segmented streams. Use native HLS only when MSE/hls.js is unavailable.
    const useNativeHls = () => {
      state.player.preparing = false;
      video.src = candidate.play_url;
      video.load();
      video.play().catch(() => {});
    };

    let Hls;
    try {
      Hls = await ensureHls();
    } catch (err) {
      if (loadToken !== state.player.loadToken) return;
      if (canNativeHls) {
        useNativeHls();
        return;
      }
      showPlayerError(err.message);
      return;
    }
    if (loadToken !== state.player.loadToken) return;

    if (typeof Hls.isSupported !== "function" || !Hls.isSupported()) {
      if (canNativeHls) {
        useNativeHls();
        return;
      }
      showPlayerError("HLS playback is not supported in this browser.");
      return;
    }

    state.player.preparing = false;
    let recoveries = 0;
    let triedFallback = false;
    let triedNative = false;
    const hls = new Hls({
      maxBufferLength: 60,
      maxBufferSize: 80 * 1000 * 1000,
      backBufferLength: 30,
      capLevelToPlayerSize: true,
      subtitleDisplay: false,
      enableWorker: true,
    });
    state.player.hls = hls;

    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      if (loadToken !== state.player.loadToken) return;
      video.play().catch(() => {});
    });

    hls.on(Hls.Events.ERROR, (_event, details) => {
      if (loadToken !== state.player.loadToken) return;
      if (!details || !details.fatal) return;

      if (details.type === Hls.ErrorTypes.MEDIA_ERROR && recoveries < 1) {
        recoveries += 1;
        try {
          hls.recoverMediaError();
          return;
        } catch (_) {
          /* fall through to error */
        }
      }

      if (
        details.type === Hls.ErrorTypes.NETWORK_ERROR &&
        total > 1 &&
        !triedFallback
      ) {
        triedFallback = true;
        showToast("Mirror failed — trying the next one…", true);
        loadCandidate(safeIndex + 1);
        return;
      }

      if (canNativeHls && !triedNative) {
        triedNative = true;
        try {
          hls.destroy();
        } catch (_) {
          /* ignore */
        }
        state.player.hls = null;
        useNativeHls();
        return;
      }

      showPlayerError(
        `HLS playback error (${details.details || details.type || "unknown"}).`
      );
    });

    hls.loadSource(candidate.play_url);
    hls.attachMedia(video);
  }

  async function playEpisode(item, episode) {
    const token = ++state.player.loadToken;
    state.player.activeToken = 0;
    state.player.data = null;
    state.player.index = 0;
    state.player.item = item;
    state.player.episode = episode;

    $("player-title").textContent = item.title || "Now Playing";
    $("player-subtitle").textContent = `${episode.display_name || ""} · ${item.provider || ""}`;
    $("player-mirror").textContent = "Resolving…";
    $("player-overlay").classList.remove("hidden");
    document.body.classList.add("modal-open");
    hidePlayerError();
    showPlayerLoading(true);
    cleanupPlayback();

    const params = new URLSearchParams({ episode: episode.token });
    if (state.config.quality && state.config.quality !== "auto") {
      params.set("quality", state.config.quality);
    }
    if (state.config.sub_language) params.set("sub", state.config.sub_language);

    try {
      const data = await fetchJSON(`/api/stream?${params.toString()}`);
      if (token !== state.player.loadToken) return;
      state.player.data = data;
      if (data.fallback) {
        showToast(`Using fallback source: ${data.fallback}`, true);
      }
      await loadCandidate(0);
    } catch (err) {
      if (token !== state.player.loadToken) return;
      showPlayerError(err.message || "Could not resolve a stream for this episode.");
    }
  }

  function closePlayer() {
    state.player.loadToken += 1;
    state.player.activeToken = 0;
    cleanupPlayback();
    state.player.data = null;
    state.player.item = null;
    state.player.episode = null;
    if (state.player.hls) {
      try {
        state.player.hls.destroy();
      } catch (_) {
        /* ignore */
      }
      state.player.hls = null;
    }
    $("player-overlay").classList.add("hidden");
    if ($("modal").classList.contains("hidden")) {
      document.body.classList.remove("modal-open");
    }
  }

  function bindPlayerEvents() {
    const video = $("video");
    video.addEventListener("playing", () => showPlayerLoading(false));
    video.addEventListener("canplay", () => showPlayerLoading(false));
    video.addEventListener("error", () => {
      if (state.player.preparing) return;
      if ((state.player.loadToken || 0) !== state.player.activeToken) return;
      const data = state.player.data;
      if (
        data &&
        data.candidates &&
        data.candidates.length > 1 &&
        !state.player.videoFallbackTried
      ) {
        state.player.videoFallbackTried = true;
        showToast("Mirror failed — trying the next one…", true);
        loadCandidate(state.player.index + 1);
        return;
      }
      const err = video.error;
      const detail = err && err.message ? ` (${err.message})` : "";
      showPlayerError(`The video failed to load${detail}.`);
    });

    $("player-back").addEventListener("click", closePlayer);
    $("player-retry").addEventListener("click", () => {
      const data = state.player.data;
      if (!data) {
        if (state.player.item && state.player.episode) {
          playEpisode(state.player.item, state.player.episode);
        }
        return;
      }
      loadCandidate(state.player.index);
    });
    $("player-next").addEventListener("click", () => {
      const data = state.player.data;
      if (!data) return;
      if (!data.candidates || data.candidates.length < 2) {
        loadCandidate(state.player.index);
        return;
      }
      loadCandidate(state.player.index + 1);
    });
  }

  // ------------------------------------------------------------------- init
  function bindEvents() {
    window.addEventListener("scroll", () => {
      $("navbar").classList.toggle("scrolled", window.scrollY > 24);
    });

    document.querySelectorAll(".nav-link").forEach((btn) => {
      btn.addEventListener("click", () => {
        loadBrowse(btn.dataset.category || "all");
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    });

    document.querySelector(".logo").addEventListener("click", (event) => {
      event.preventDefault();
      loadBrowse("all");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });

    $("search-form").addEventListener("submit", (event) => {
      event.preventDefault();
      runSearch($("search-input").value);
    });

    $("search-input").addEventListener("input", () => {
      const value = $("search-input").value;
      $("search-clear").hidden = !value;
      if (!value.trim() && state.query) {
        state.query = "";
        loadBrowse(state.category);
      }
    });

    $("search-clear").addEventListener("click", () => {
      $("search-input").value = "";
      $("search-clear").hidden = true;
      loadBrowse(state.category);
      $("search-input").focus();
    });

    $("hero-search-btn").addEventListener("click", () => {
      if (state.featured) openModal(state.featured);
      else $("search-input").focus();
    });

    $("hero-discover-btn").addEventListener("click", () => {
      if (state.featured) openModal(state.featured);
      else {
        const rows = $("rows");
        rows.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });

    $("modal-close").addEventListener("click", closeModal);
    document.querySelector("[data-close-modal]").addEventListener("click", closeModal);

    $("modal-play").addEventListener("click", () => {
      const ep = state.modal.selectedEpisode;
      if (!ep || !state.modal.item) return;
      playEpisode(state.modal.item, ep);
    });

    $("modal-launch").addEventListener("click", launchExternal);

    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (!$("player-overlay").classList.contains("hidden")) {
        closePlayer();
      } else if (!$("modal").classList.contains("hidden")) {
        closeModal();
      }
    });
  }

  async function loadCatalogConfig() {
    try {
      const data = await fetchJSON("/api/catalog");
      if (data && data.config) {
        state.config = { ...state.config, ...data.config };
      }
    } catch (_) {
      /* defaults are fine */
    }
  }

  async function init() {
    bindEvents();
    bindPlayerEvents();
    await loadCatalogConfig();
    await loadBrowse("all");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
