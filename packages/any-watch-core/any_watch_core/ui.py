from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

import httpx

from .thumbnails import get_renderer, thumb_hint

if TYPE_CHECKING:
    from any_watch_core.base import EpisodeItem, MediaItem

# Directory for cached provider thumbnails (posters / cover art).
THUMB_DIR = Path.home() / ".cache" / "any-watch" / "thumbnails"

# Box-drawing card dimensions (clamped to terminal width).
_CARD_MIN_WIDTH = 50
_CARD_MAX_WIDTH = 80

# Short timeout so thumbnail downloads never block selection noticeably.
_THUMB_TIMEOUT = 6.0


def prompt_selection(options: Sequence[str], prompt_text: str = "> ") -> str | None:
    """
    Interactive selection picker.
    Uses system 'fzf' if available via standard subprocess (zero external python dependencies),
    otherwise falls back to a clean numbered console menu.
    """
    if not options:
        return None

    # Try system fzf first
    if shutil.which("fzf"):
        try:
            proc = subprocess.Popen(
                ["fzf", "--prompt", f"{prompt_text} > ", "--height", "40%", "--reverse", "--cycle", "--no-sort"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            stdout, _ = proc.communicate(input="\n".join(options))
            chosen = stdout.strip()
            if chosen:
                return chosen
            return None
        except Exception:
            pass

    # Fallback to numbered console menu
    print(f"\n{prompt_text}")
    for i, opt in enumerate(options, 1):
        print(f"  [{i}] {opt}")

    while True:
        try:
            user_input = input(f"\nSelect (1-{len(options)}) [q to quit]: ").strip()
            if user_input.lower() in ("q", "quit", "exit", ""):
                return None
            idx = int(user_input) - 1
            if 0 <= idx < len(options):
                return options[idx]
            print(f"Please enter a number between 1 and {len(options)}.")
        except (ValueError, EOFError, KeyboardInterrupt):
            print()
            return None


def parse_episode_range(ep_input: str) -> list[int]:
    """Parse episode inputs like '1-3', '5', or '1,2,4' into a sorted list of integers."""
    ep_input = ep_input.strip()
    if not ep_input:
        return [1]

    results: set[int] = set()

    for part in ep_input.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            match = re.match(r"^(\d+)\s*-\s*(\d+)$", part)
            if match:
                start, end = int(match.group(1)), int(match.group(2))
                if start > end:
                    start, end = end, start
                for num in range(start, end + 1):
                    if num > 0:
                        results.add(num)
        else:
            try:
                num = int(part)
                if num > 0:
                    results.add(num)
            except ValueError:
                pass

    return sorted(results) if results else [1]


def _safe_int_ep(num_str: str | int | float) -> int | None:
    """Extract integer value from an episode number string (e.g. '01' -> 1, '40.0' -> 40)."""
    try:
        return int(float(str(num_str).strip()))
    except (ValueError, TypeError):
        m = re.search(r"(\d+)", str(num_str))
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
    return None


def episode_sort_key(ep: EpisodeItem) -> tuple[int, float, str]:
    """
    Natural sort key for EpisodeItem based on season and numeric episode number.
    Ensures episodes like Episode 40 are never ordered between Episode 3 and Episode 5.
    """
    season = getattr(ep, "season", 1) or 1
    num_str = str(getattr(ep, "number", "")).strip()
    m = re.search(r"(\d+(?:\.\d+)?)", num_str)
    val = float(m.group(1)) if m else float("inf")
    return (season, val, num_str)


def resolve_selected_episodes(episodes: Sequence[EpisodeItem], ep_spec: str) -> list[EpisodeItem]:
    """
    Resolve episode items matching an episode specification like '1', '1-3', '2,5'.
    Matches first against the episode's actual number, or falls back to 1-based index in the list.
    """
    nums = parse_episode_range(ep_spec)
    if not nums:
        return []

    # 1. Match by numeric value of ep.number (e.g. ep.number == '1', '01', '1.0')
    num_set = set(nums)
    matched = [ep for ep in episodes if _safe_int_ep(ep.number) in num_set]
    if matched:
        return matched

    # 2. Fallback: match by 1-based index in the available episodes list
    by_idx = [episodes[i - 1] for i in nums if 1 <= i <= len(episodes)]
    return by_idx


def prompt_episode_selection(episodes: Sequence[EpisodeItem]) -> list[EpisodeItem]:
    """
    Unified interactive episode selector across all modules.
    - If fzf is available: opens interactive selector with multi-selection support.
    - If fzf is not available: prints numbered episode list and supports single number or range (e.g. '1', '1-3').
    """
    if not episodes:
        return []

    if len(episodes) == 1:
        return [episodes[0]]

    options = [ep.display_name for ep in episodes]

    # 1. Try fzf with multi-selection support
    if shutil.which("fzf"):
        try:
            proc = subprocess.Popen(
                [
                    "fzf",
                    "--prompt", "Select episode > ",
                    "--height", "40%",
                    "--reverse",
                    "--cycle",
                    "--multi",
                    "--no-sort",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            stdout, _ = proc.communicate(input="\n".join(options))
            chosen_lines = [line.strip() for line in stdout.splitlines() if line.strip()]
            if chosen_lines:
                selected = []
                for line in chosen_lines:
                    if line in options:
                        selected.append(episodes[options.index(line)])
                if selected:
                    return selected
            return []
        except Exception:
            pass

    # 2. Numbered console menu fallback (supports single selection and range e.g. '1-3', '1,5')
    print(f"\nSelect episode ({len(episodes)} available):")
    for i, ep in enumerate(episodes, 1):
        print(f"  [{i}] {ep.display_name}")

    while True:
        try:
            user_input = input(
                f"\nSelect episode (1-{len(episodes)}, e.g. '1', '1-3', '1,5') [q to quit] [1]: "
            ).strip()
            if user_input.lower() in ("q", "quit", "exit"):
                return []
            if not user_input:
                return [episodes[0]]

            selected = resolve_selected_episodes(episodes, user_input)
            if selected:
                return selected
            print(f"Please enter valid episode number(s) between 1 and {len(episodes)}.")
        except (EOFError, KeyboardInterrupt):
            print()
            return []


# ---------------------------------------------------------------------------
# Thumbnail cache
# ---------------------------------------------------------------------------

def _thumb_cache_path(url: str) -> Path:
    """Return a deterministic cache path for a thumbnail URL."""
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    # Keep the original extension when possible.
    suffix = Path(url).suffix
    if not suffix or len(suffix) > 8:
        suffix = ".jpg"
    return THUMB_DIR / f"{digest}{suffix}"


def cache_thumbnail(url: str) -> str | None:
    """Download a thumbnail URL into the local cache.

    Returns the local file path, or ``None`` when the download fails or the
    URL is empty. Network errors are swallowed so a bad thumbnail never breaks
    the selection flow.
    """
    if not url:
        return None
    try:
        path = _thumb_cache_path(url)
        if path.exists():
            return str(path)
        with httpx.Client(
            headers={"User-Agent": "Mozilla/5.0"}, timeout=_THUMB_TIMEOUT, follow_redirects=True
        ) as client:
            response = client.get(url)
            if response.status_code == 200 and response.content:
                path.write_bytes(response.content)
                return str(path)
    except Exception:  # noqa: BLE001 — thumbnails are best-effort
        pass
    return None


# ---------------------------------------------------------------------------
# Visual (rich) selection mode
# ---------------------------------------------------------------------------

def _card_width(items: Sequence) -> int:
    """Pick a card width that fits the terminal and the longest title."""
    try:
        term_w = shutil.get_terminal_size(fallback=(80, 24)).columns
    except Exception:
        term_w = 80
    longest = max((len(it.title) for it in items), default=0)
    width = min(max(_CARD_MIN_WIDTH, longest + 14), _CARD_MAX_WIDTH, term_w)
    return max(width, _CARD_MIN_WIDTH)


def _wrap(text: str, width: int) -> list[str]:
    """Wrap ``text`` into lines of at most ``width`` characters."""
    words = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = f"{cur} {word}".strip()
        if len(trial) > width:
            if cur:
                lines.append(cur)
                cur = word
            else:
                lines.append(word)
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _render_card_metadata(index: int, item, width: int) -> list[str]:
    """Render the bordered card metadata lines (no thumbnail, no bottom)."""
    lines: list[str] = []
    top = f"┌{'─' * (width - 2)}┐"
    bottom = f"└{'─' * (width - 2)}┘"
    inner = width - 4  # content width inside the outer borders

    lines.append(top)

    # --- Header: number, provider/type, title, year ---
    tag = f"[{item.provider} | {item.media_type.value.upper()}]"
    yr = f" ({item.year})" if item.year else ""
    # Avoid doubling the year when it is already part of the title.
    if yr and yr in item.title:
        yr = ""
    nsfw = " [NSFW]" if item.nsfw else ""
    header = f"[{index}] {tag} {item.title}{yr}{nsfw}"
    if len(header) > inner:
        header = header[: max(inner - 1, 0)] + "…"
    lines.append(f"│ {header:<{inner}}│")

    # --- Genre / tags row ---
    tags_row = f"Genre: {', '.join(item.tags)}" if item.tags else "Genre: —"
    lines.append(f"│  {tags_row:<{inner - 2}}│")

    # --- Description row(s) ---
    if item.description:
        for dl in _wrap(item.description, inner - 6):
            lines.append(f"│     {dl:<{inner - 6}}│")
    else:
        lines.append(f"│     Synopsis: —{' ' * (inner - 15)}│")

    return lines


def _render_card_bottom(width: int) -> str:
    return f"└{'─' * (width - 2)}┘"


def prompt_visual_selection(
    items: Sequence, prompt_text: str = "Select what to watch"
) -> "MediaItem | None":
    """
    Rich visual selection mode.

    Renders one card per item with thumbnail (best-effort cached download),
    genre/tags, description, and an [NSFW] marker when applicable. The user
    picks by number (or via fzf when available on compact labels).

    Returns the chosen MediaItem, or None when the user quits.
    """
    from any_watch_core.base import MediaItem

    if not items:
        return None

    items = list(items)
    width = _card_width(items)

    # Best-effort thumbnail cache (synchronous, failures are silent).
    cached: dict[int, str | None] = {}
    for i, item in enumerate(items):
        cached[i] = cache_thumbnail(item.thumbnail) if item.thumbnail else None

    # Detect the best image renderer once (only when stdout is a TTY).
    renderer = get_renderer() if os.isatty(1) else None
    _hint_shown = False

    # Render every card.
    print(f"\n{prompt_text}")
    for i, item in enumerate(items):
        for line in _render_card_metadata(i + 1, item, width):
            print(line)

        # Inline image below the card metadata, inside the card border.
        thumb_path = cached[i]
        if renderer and renderer.available and thumb_path:
            rendered = renderer.render(thumb_path)
            if rendered:
                print(rendered, end="")
            else:
                # Renderer exists but this image failed; fall back to text row.
                label = Path(thumb_path).name
                row = f"│  Thumb: 🖼️  {label:<{width - 14}}│"
                print(row[: width])
        elif not _hint_shown and renderer and renderer.mode == "placeholder":
            print(thumb_hint().rstrip("\n"))
            _hint_shown = True

        print(_render_card_bottom(width))
        print()

    labels = [it.display_tag for it in items]

    # 1. Try system fzf first
    if shutil.which("fzf"):
        try:
            proc = subprocess.Popen(
                ["fzf", "--prompt", f"{prompt_text} > ", "--height", "40%", "--reverse", "--cycle", "--no-sort"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            stdout, _ = proc.communicate(input="\n".join(labels))
            chosen = stdout.strip()
            if chosen:
                for i, it in enumerate(items):
                    if it.display_tag == chosen:
                        return it
            return None
        except Exception:
            pass

    # 2. Numbered console menu fallback
    while True:
        try:
            user_input = input(f"\nSelect (1-{len(items)}) [q to quit]: ").strip()
            if user_input.lower() in ("q", "quit", "exit", ""):
                return None
            idx = int(user_input) - 1
            if 0 <= idx < len(items):
                return items[idx]
            print(f"Please enter a number between 1 and {len(items)}.")
        except (ValueError, EOFError, KeyboardInterrupt):
            print()
            return None
