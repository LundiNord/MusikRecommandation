"""Recommend albums to buy, based on ListenBrainz and what Jellyfin already has."""

import argparse
import re
import sqlite3
import sys
import tomllib
from datetime import date
from pathlib import Path

from .cache import Cache, default_path
from .clients import ApiError, Http, Jellyfin, ListenBrainz, MusicBrainz
from .recommend import Library, discoveries, played_not_owned, rank_similar_artists

SETTINGS = {
    "listenbrainz": ("username", "token"),
    "jellyfin": ("url", "api_key"),
    "musicbrainz": ("contact",),
}
RANGES = (
    "this_week", "this_month", "this_year", "week", "month",
    "quarter", "half_yearly", "year", "all_time",
)
SEED_ARTISTS = 10
ALBUMS_PER_ARTIST = 8
TICKED = re.compile(r"^\s*- \[[xX]\].*?\]\(https://musicbrainz\.org/release-group/([^)\s]+)\)", re.MULTILINE)


class ConfigError(Exception):
    pass


def load_config(path):
    try:
        with open(path, "rb") as file:
            config = tomllib.load(file)
    except FileNotFoundError:
        raise ConfigError(
            f"{path} not found. Copy config.example.toml to {path} and fill it in."
        ) from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from None
    missing = []
    for section, keys in SETTINGS.items():
        values = config.get(section)
        for key in keys:
            value = values.get(key) if isinstance(values, dict) else None
            if not isinstance(value, str) or not value.strip():
                missing.append(f"[{section}] {key}")
    if missing:
        raise ConfigError(f"Please fill in these settings in {path}: {', '.join(missing)}")
    return {
        section: {key: config[section][key].strip() for key in keys}
        for section, keys in SETTINGS.items()
    }


def collect(listenbrainz, musicbrainz, jellyfin, range_, limit, log=lambda message: None):
    """Run the whole pipeline. Returns (played but not owned, discoveries)."""
    log("Reading albums from Jellyfin ...")
    owned = jellyfin.albums()
    log(f"  {len(owned)} albums found")
    if not owned:
        log("  Warning: no albums found, so nothing can be recognised as already owned.")
    library = Library(owned, jellyfin.tracks, musicbrainz.tracklists)

    log("Reading your listening statistics from ListenBrainz ...")
    top_artists = [a for a in listenbrainz.top_artists(range_) if a.get("artist_mbid")]
    played = listenbrainz.top_release_groups(range_)
    played_mbids = {e["release_group_mbid"] for e in played if e.get("release_group_mbid")}

    seeds = top_artists[:SEED_ARTISTS]
    log(f"Looking for artists similar to your top {len(seeds)} ...")
    similar = {s["artist_mbid"]: listenbrainz.similar_artists(s["artist_mbid"]) for s in seeds}
    known = {artist["artist_mbid"] for artist in top_artists}
    # Look at twice as many artists as needed, since some have nothing left to recommend.
    ranked = rank_similar_artists(seeds, similar, known)[: limit * 2]

    log(f"Reading popular albums of {len(ranked)} similar artists ...")
    candidates = {
        artist.mbid: listenbrainz.popular_release_groups(artist.mbid)[:ALBUMS_PER_ARTIST]
        for artist in ranked
    }

    log("Reading album details from MusicBrainz ...")
    wanted = [*sorted(played_mbids), *(mbid for mbids in candidates.values() for mbid in mbids)]
    details = musicbrainz.albums(wanted)
    return (
        played_not_owned(played, details, library, limit),
        discoveries(ranked, candidates, details, library, played_mbids, limit),
    )


def format_terminal(sections):
    lines = []
    for heading, picks in sections:
        lines += ["", heading, "-" * len(heading)]
        for number, pick in enumerate(picks, 1):
            album = pick.album
            year = f" ({album.year})" if album.year else ""
            lines.append(f"{number:2}. {album.artist} - {album.title}{year}")
            lines.append(f"    {pick.reason}")
            lines.append(f"    {album.url}")
        if not picks:
            lines.append("Nothing found.")
    return "\n".join(lines)


def _escape(text):
    return re.sub(r"([\\`*_\[\]<>#|~])", r"\\\1", text)


def read_ticks(path):
    """The MusicBrainz IDs of all albums ticked in an earlier result."""
    if not path.is_file():
        return set()
    return set(TICKED.findall(path.read_text(encoding="utf-8", errors="replace")))


def format_markdown(sections, range_, today, ticked=frozenset()):
    lines = ["# Album recommendations", "", f"{today.isoformat()}, based on: {range_}"]
    for heading, picks in sections:
        lines += ["", f"## {heading}", ""]
        for pick in picks:
            album = pick.album
            year = f" ({album.year})" if album.year else ""
            lines.append(
                f"- [{'x' if album.mbid in ticked else ' '}] **{_escape(album.artist)}** - [{_escape(album.title)}]({album.url})"
                f"{year}: {_escape(pick.reason)}"
            )
        if not picks:
            lines.append("Nothing found.")
    return "\n".join(lines) + "\n"


def _positive(text):
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="musikrecommandation", description=__doc__)
    parser.add_argument("--range", choices=RANGES, default="month", help="listening period (default: month)")
    parser.add_argument("--limit", type=_positive, default=10, help="albums per section (default: 10)")
    parser.add_argument("--output", type=Path, default=Path("recommendations.md"), help="Markdown file to write")
    parser.add_argument("--config", type=Path, default=Path("config.toml"), help="config file")
    parser.add_argument("--refresh", action="store_true", help="fetch everything again instead of using the cache")
    return parser.parse_args(argv)


def open_cache(refresh):
    path = default_path()
    try:
        return Cache(path, refresh)
    except (OSError, sqlite3.Error) as error:
        print(f"Warning: continuing without the cache in {path}: {error}", file=sys.stderr)
        return Cache()


def in_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def choose_options(args):
    """Show the menu, which changes args. Returns False if the user quit."""
    try:
        import curses
        from . import menu
    except ImportError:  # Python on Windows comes without curses.
        print("The menu is not available here, using the default options.", file=sys.stderr)
        return True
    try:
        return menu.choose(args)
    except curses.error as error:
        print(f"Cannot show the menu ({error}), using the default options.", file=sys.stderr)
        return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = parse_args(argv)
    try:
        config = load_config(args.config)
        if not argv and in_terminal() and not choose_options(args):
            return
        http = Http(f"musikrecommandation/0.1.0 ( {config['musicbrainz']['contact']} )")
        cache = open_cache(args.refresh)
        missing, new = collect(
            ListenBrainz(http, **config["listenbrainz"], cache=cache),
            MusicBrainz(http, cache),
            Jellyfin(http, **config["jellyfin"]),
            args.range,
            args.limit,
            log=lambda message: print(message, file=sys.stderr),
        )
        sections = [("You play these but don't own them", missing), ("New discoveries", new)]
        print(format_terminal(sections))
        # Read the ticks only now, in case some were added during the run.
        markdown = format_markdown(sections, args.range, date.today(), read_ticks(args.output))
        args.output.write_text(markdown, encoding="utf-8")
    except (ConfigError, ApiError, OSError) as error:
        sys.exit(f"Error: {error}")
    except sqlite3.Error as error:
        sys.exit(f"Error: problem with the cache: {error}\nYou can safely delete {default_path()}")
    except KeyboardInterrupt:
        sys.exit(130)
    print(f"\nSaved to {args.output}")
