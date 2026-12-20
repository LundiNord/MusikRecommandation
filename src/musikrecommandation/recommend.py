"""Matching, scoring and filtering. Nothing in here touches the network."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass

VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"
WANTED_TYPES = {"Album", "EP"}
UNWANTED_SECONDARY_TYPES = {
    "Audio drama", "Audiobook", "Compilation", "DJ-mix", "Demo",
    "Interview", "Live", "Remix", "Spokenword",
}

_EDITION = (
    r"(?:deluxe|expanded|remaster(?:ed)?|reissue|bonus|anniversary|edition|explicit|hi-?res)"
)
# Without brackets or a dash, only strip wording that is clearly an edition name.
_PLAIN_EDITION = (
    r"(?:(?:\d+(?:st|nd|rd|th)\s+anniversary|deluxe|expanded|remastered|special|limited|"
    r"collector'?s|legacy|premium)\s+)+(?:edition|version)"
)
_DISC = r"(?:disc|cd)\s*\d+"
_EDITION_SUFFIX = re.compile(
    rf"(?:\s*\([^()]*\b{_EDITION}\b[^()]*\)|\s*\[[^\[\]]*\b{_EDITION}\b[^\[\]]*\]|"
    rf"\s+[-–—]\s[^-–—]*\b{_EDITION}\b[^-–—]*|"
    rf"\s+{_PLAIN_EDITION}|\s*[(\[]{_DISC}[)\]]|\s+{_DISC})\s*$",
    re.IGNORECASE,
)
_GUESTS = re.compile(
    r"\s*[(\[](?:with|feat|ft|featuring)\b[^()\[\]]*[)\]]|\s+(?:feat|ft|featuring)\b.*$", re.IGNORECASE
)
# Regional versions of an album often differ by a track, so not all of them have to be there.
_ENOUGH_TRACKS = 0.9
_LETTERS = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe"})


@dataclass(frozen=True)
class Album:
    mbid: str
    title: str
    artist: str
    year: str = ""
    primary_type: str = ""
    secondary_types: tuple = ()
    official: bool = True

    @property
    def url(self):
        return f"https://musicbrainz.org/release-group/{self.mbid}"

    @property
    def worth_buying(self):
        return (
            self.official
            and self.primary_type in WANTED_TYPES
            and not UNWANTED_SECONDARY_TYPES & set(self.secondary_types)
        )


@dataclass(frozen=True)
class OwnedAlbum:
    title: str
    artists: tuple
    mbid: str | None = None
    id: str | None = None


@dataclass(frozen=True)
class Recommendation:
    album: Album
    reason: str


@dataclass(frozen=True)
class SimilarArtist:
    mbid: str
    name: str
    score: float
    because_of: tuple


def normalise(text):
    """Reduce a name to lowercase letters and digits so spelling variants compare equal."""
    decomposed = unicodedata.normalize("NFKD", text).casefold().replace("&", " and ")
    plain = "".join(char for char in decomposed if char.isalnum()).translate(_LETTERS)
    # "Görlitzer" is also written "Goerlitzer" or "Gorlitzer"; reduce all three to the last.
    plain = re.sub(r"([aou])e", r"\1", plain)
    # Titles such as "( )" have no letters at all; compare those as written.
    return plain or text.strip()


def normalise_title(title):
    while (shorter := _EDITION_SUFFIX.sub("", title)) and shorter != title:
        title = shorter
    return normalise(title)


def normalise_artist(artist):
    return normalise(re.sub(r"^the\s+", "", artist.strip(), flags=re.IGNORECASE))


def normalise_track(title):
    return normalise_title(_GUESTS.sub("", title))


class Library:
    """The albums in Jellyfin, searchable by MusicBrainz ID, by artist and title, or by tracks.

    owned_tracks: returns the track titles of an OwnedAlbum.
    tracklists: returns the track titles of every version of an Album.
    Both are only called when needed, as they may be slow.
    """

    def __init__(self, albums, owned_tracks=lambda owned: [], tracklists=lambda album: []):
        self._owned_tracks = owned_tracks
        self._tracklists = tracklists
        self._known_tracks = {}
        self._by_artist = defaultdict(list)
        for album in albums:
            for artist in {normalise_artist(artist) for artist in album.artists}:
                self._by_artist[artist].append(album)
        self._mbids = {album.mbid.lower() for album in albums if album.mbid}
        self._names = {
            (normalise_artist(artist), normalise_title(album.title))
            for album in albums
            for artist in album.artists
        }

    def has(self, album):
        name = (normalise_artist(album.artist), normalise_title(album.title))
        return (
            album.mbid.lower() in self._mbids
            or name in self._names
            or self._is_part_of_another(album)
        )

    def _is_part_of_another(self, album):
        """True for "The Fame" if "The Fame Monster" is there with "The Fame" as its second disc."""
        collections = [
            tracks for owned in self._by_artist.get(normalise_artist(album.artist), [])
            if (tracks := self._tracks(owned))
        ]
        if not collections:
            return False
        versions = [{normalise_track(title) for title in titles} for titles in self._tracklists(album)]
        return any(
            len(version & tracks) >= _ENOUGH_TRACKS * len(version)
            for version in versions if version
            for tracks in collections
        )

    def _tracks(self, owned):
        if owned not in self._known_tracks:
            self._known_tracks[owned] = {normalise_track(t) for t in self._owned_tracks(owned)}
        return self._known_tracks[owned]


def played_not_owned(played, details, library, limit):
    """Most played albums that are missing from the library."""
    picks = []
    for entry in sorted(played, key=lambda e: e["listen_count"], reverse=True):
        album = details.get(entry.get("release_group_mbid"))
        if album and album.worth_buying and not library.has(album):
            count = entry["listen_count"]
            picks.append(Recommendation(album, f"{count} listen{'' if count == 1 else 's'}"))
            if len(picks) == limit:
                break
    return picks


def rank_similar_artists(seeds, similar, known_mbids):
    """Combine the similar artists of every seed into one ranking.

    seeds: top artists from ListenBrainz; similar: {seed mbid: similar artists}.
    """
    total = sum(seed["listen_count"] for seed in seeds) or 1
    scores = defaultdict(float)
    names = {}
    sources = defaultdict(list)
    for seed in seeds:
        matches = similar.get(seed["artist_mbid"], [])
        best = max((match["score"] for match in matches), default=0)
        if best <= 0:
            continue
        for match in matches:
            mbid = match["artist_mbid"]
            if mbid in known_mbids or mbid == VARIOUS_ARTISTS:
                continue
            points = seed["listen_count"] / total * match["score"] / best
            scores[mbid] += points
            names[mbid] = match["name"]
            sources[mbid].append((points, seed["artist_name"]))
    return [
        SimilarArtist(
            mbid, names[mbid], scores[mbid],
            tuple(name for _, name in sorted(sources[mbid], reverse=True)[:2]),
        )
        for mbid in sorted(scores, key=scores.get, reverse=True)
    ]


def discoveries(artists, candidates, details, library, played_mbids, limit):
    """Pick one album per similar artist: the most popular one not owned or played.

    candidates: {artist mbid: release group mbids, most popular first}.
    """
    picks = []
    chosen = set()
    for artist in artists:
        if len(picks) == limit:
            break
        for mbid in candidates.get(artist.mbid, []):
            album = details.get(mbid)
            if (
                album and album.worth_buying and mbid not in played_mbids
                and mbid not in chosen and not library.has(album)
            ):
                chosen.add(mbid)
                picks.append(
                    Recommendation(album, f"similar to {', '.join(artist.because_of)}")
                )
                break
    return picks
