"""Small API clients for ListenBrainz, MusicBrainz and Jellyfin."""

import time
from dataclasses import asdict
from datetime import date
from urllib.parse import quote, urlsplit

import requests

from .cache import MISSING, Cache
from .recommend import Album, OwnedAlbum

LISTENBRAINZ = "https://api.listenbrainz.org"
LISTENBRAINZ_LABS = "https://labs.api.listenbrainz.org"
MUSICBRAINZ = "https://musicbrainz.org/ws/2"
SIMILARITY_ALGORITHM = (
    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
)

TIMEOUT = 30
MAX_ATTEMPTS = 6
MAX_WAIT = 60
# Give up on MusicBrainz sooner, as ListenBrainz can stand in for it.
ATTEMPTS_WITH_FALLBACK = 4
JELLYFIN_PAGE = 500
LISTENBRAINZ_PAGE = 1000
RECORDINGS_BATCH = 50
MUSICBRAINZ_BATCH = 50

# How many days answers are kept. Jellyfin is never cached.
SIMILAR_ARTISTS_DAYS = 30
POPULAR_ALBUMS_DAYS = 14
ALBUM_DETAILS_DAYS = 30
TRACKLISTS_DAYS = 30
RECORDINGS_DAYS = 30
# Data about the user is always read fresh. The last answer is only used if that fails.
LAST_ANSWER_DAYS = 90
# Change this name when the fields of Album change, so old entries are fetched again.
ALBUM_CACHE = "album-2"


class ApiError(Exception):
    """A problem worth showing to the user as a plain message."""


class Unavailable(ApiError):
    """The server is down, busy or out of reach, so the request itself may be fine."""


class Http:
    """GET JSON, with an optional minimum interval between requests to the same host."""

    def __init__(self, user_agent, session=None, sleep=time.sleep, clock=time.monotonic):
        self.session = session or requests.Session()
        self.user_agent = user_agent
        self.sleep = sleep
        self.clock = clock
        self._last_request = {}

    def get(self, url, params=None, headers=None, interval=0.0, attempts=MAX_ATTEMPTS):
        """Return the decoded JSON, or None for 204 No Content."""
        host = urlsplit(url).netloc
        for attempt in range(1, attempts + 1):
            self._throttle(host, interval)
            try:
                response = self.session.get(
                    url,
                    params=params,
                    headers={
                        "User-Agent": self.user_agent,
                        "Accept": "application/json",
                        **(headers or {}),
                    },
                    timeout=TIMEOUT,
                )
            except requests.RequestException as error:
                raise Unavailable(f"Could not reach {host}: {error}") from error
            # MusicBrainz signals rate limiting with 503 instead of 429.
            if response.status_code in (429, 503) and attempt < attempts:
                self.sleep(_retry_delay(response, attempt))
                continue
            return _decode(response, host)

    def _throttle(self, host, interval):
        last = self._last_request.get(host)
        if last is not None:
            wait = interval - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_request[host] = self.clock()


def _retry_delay(response, attempt):
    """Wait as long as the server asks, but at least a little longer on every attempt."""
    for header in ("X-RateLimit-Reset-In", "Retry-After"):
        try:
            return min(max(float(response.headers[header]), 2**attempt), MAX_WAIT)
        except (KeyError, ValueError):
            continue
    return 2**attempt


def _decode(response, host):
    status = response.status_code
    if status == 204:
        return None
    if status in (401, 403):
        raise ApiError(f"{host} refused the request (HTTP {status}). Check the token or API key.")
    if status >= 400:
        problem = Unavailable if status == 429 or status >= 500 else ApiError
        raise problem(f"{host} answered with HTTP {status}{_error_detail(response)}")
    if "Verifying your browser" in response.text[:1000]:
        raise Unavailable(
            f"{host} answered with its browser verification page instead of data.\n"
            "It is blocking scripts right now. Wait a while and try again."
        )
    try:
        return response.json()
    except ValueError as error:
        raise ApiError(f"{host} did not answer with JSON. Is the address correct?") from error


def _error_detail(response):
    try:
        message = response.json().get("error")
    except (ValueError, AttributeError):
        message = None
    return f": {message}" if message else "."


class ListenBrainz:
    def __init__(self, http, username, token, cache=None, log=lambda message: None):
        self.http = http
        self.cache = Cache() if cache is None else cache
        self.log = log
        self.username = username
        self._auth = {"Authorization": f"Token {token}"}

    def top_artists(self, range_, count=100):
        return self._or_last_answer(
            f"top artists ({range_})", lambda: self._stats("artists", "artists", range_, count)
        )

    def top_release_groups(self, range_):
        """All albums played in that period."""
        return self._or_last_answer(
            f"played albums ({range_})", lambda: self._stats("release-groups", "release_groups", range_)
        )

    def _or_last_answer(self, name, read):
        """ListenBrainz often blocks requests for data about a user, so keep the last good answer."""
        key = f"{self.username}/{name}"
        try:
            data = read()
        except Unavailable as error:
            last = self.cache.get("last-answer", key, despite_refresh=True)
            if last is MISSING:
                raise
            self.log(
                f"  Warning: {str(error).splitlines()[0]}\n"
                f"  Using your {name} from {last['date']} instead."
            )
            return last["data"]
        self.cache.put(
            "last-answer", {key: {"date": date.today().isoformat(), "data": data}}, LAST_ANSWER_DAYS
        )
        return data

    def _stats(self, path, key, range_, limit=None):
        """The first entries of a statistic, or all of them without a limit."""
        entries = []
        while True:
            data = self._get_user(
                f"stats/user/{self._quoted_name}/{path}",
                {"range": range_, "count": limit or LISTENBRAINZ_PAGE, "offset": len(entries)},
            )
            if data is None:
                raise ApiError(
                    f"ListenBrainz has no statistics for '{self.username}' in the range '{range_}' yet. "
                    "Try another one, for example --range year."
                )
            page = data["payload"][key]
            entries += page
            # The total is called total_artist_count or total_release_group_count.
            total = data["payload"].get(f"total_{key.removesuffix('s')}_count") or 0
            if limit or not page or len(entries) >= total:
                return entries

    def fresh_releases(self, days=90):
        """Releases of the last days by artists the user listens to."""
        def read():
            data = self._get_user(
                f"user/{self._quoted_name}/fresh_releases", {"days": days, "future": "false"}
            )
            return data["payload"]["releases"] if data else []

        return self._or_last_answer("new releases", read)

    def recommended_recordings(self, count=200):
        """Songs picked for the user, as {recording MBID: score}. Empty if there are none yet."""
        def read():
            data = self._get_user(
                f"cf/recommendation/user/{self._quoted_name}/recording", {"count": count}
            )
            return {r["recording_mbid"]: r["score"] for r in data["payload"]["mbids"]} if data else {}

        return self._or_last_answer("recommended songs", read)

    def albums_of_recordings(self, mbids):
        """Returns {recording MBID: release group MBID}, without those that were not found."""
        albums = {mbid: self.cache.get("recording-album", mbid) for mbid in mbids}
        unknown = [mbid for mbid, album in albums.items() if album is MISSING]
        for start in range(0, len(unknown), RECORDINGS_BATCH):
            batch = unknown[start : start + RECORDINGS_BATCH]
            data = self._get_user(
                "metadata/recording/", {"recording_mbids": ",".join(batch), "inc": "release"}
            ) or {}
            found = {
                mbid: ((data.get(mbid) or {}).get("release") or {}).get("release_group_mbid")
                for mbid in batch
            }
            self.cache.put("recording-album", found, RECORDINGS_DAYS)
            albums.update(found)
        return {mbid: album for mbid, album in albums.items() if album}

    def album_details(self, mbids):
        """Like MusicBrainz.albums(), but cannot tell live albums, compilations or bootlegs apart."""
        found = {}
        for start in range(0, len(mbids), MUSICBRAINZ_BATCH):
            batch = mbids[start : start + MUSICBRAINZ_BATCH]
            data = self._get_user(
                "metadata/release_group/", {"release_group_mbids": ",".join(batch), "inc": "artist"}
            ) or {}
            for mbid, entry in data.items():
                group = entry.get("release_group") or {}
                if group.get("name"):
                    found[mbid] = Album(
                        mbid=mbid,
                        title=group["name"],
                        artist=(entry.get("artist") or {}).get("name") or "",
                        year=(group.get("date") or "")[:4],
                        primary_type=group.get("type") or "",
                    )
        return found

    @property
    def _quoted_name(self):
        return quote(self.username, safe="")

    def _get_user(self, path, params):
        return self.http.get(f"{LISTENBRAINZ}/1/{path}", params=params, headers=self._auth, interval=1)

    def similar_artists(self, artist_mbid):
        cached = self.cache.get("similar-artists", artist_mbid)
        if cached is not MISSING:
            return cached
        # The labs API is a separate host and needs no token, so none is sent.
        artists = self.http.get(
            f"{LISTENBRAINZ_LABS}/similar-artists/json",
            params={"artist_mbids": artist_mbid, "algorithm": SIMILARITY_ALGORITHM},
            interval=1,
        ) or []
        artists = [{key: a[key] for key in ("artist_mbid", "name", "score")} for a in artists]
        self.cache.put("similar-artists", {artist_mbid: artists}, SIMILAR_ARTISTS_DAYS)
        return artists

    def popular_release_groups(self, artist_mbid):
        """Release group MBIDs of an artist, most listened first."""
        cached = self.cache.get("popular-albums", artist_mbid)
        if cached is not MISSING:
            return cached
        groups = self.http.get(
            f"{LISTENBRAINZ}/1/popularity/top-release-groups-for-artist/{artist_mbid}",
            headers=self._auth,
            interval=1,
        ) or []
        groups = sorted(groups, key=lambda g: g.get("total_listen_count") or 0, reverse=True)
        mbids = [g["release_group_mbid"] for g in groups if g.get("release_group_mbid")]
        self.cache.put("popular-albums", {artist_mbid: mbids}, POPULAR_ALBUMS_DAYS)
        return mbids


class MusicBrainz:
    """fallback: used like albums() while MusicBrainz is unavailable. Its answers are not cached."""

    def __init__(self, http, cache=None, fallback=None, log=lambda message: None):
        self.http = http
        self.cache = Cache() if cache is None else cache
        self.fallback = fallback
        self.log = log
        self._problem = None

    def _get(self, path, params):
        """Once MusicBrainz is unavailable, it is not asked again in this run."""
        if self._problem:
            raise self._problem
        try:
            return self.http.get(
                f"{MUSICBRAINZ}/{path}", params=params, interval=1,
                attempts=ATTEMPTS_WITH_FALLBACK if self.fallback else MAX_ATTEMPTS,
            )
        except Unavailable as error:
            if self.fallback:
                self._problem = error
                self.log(
                    f"  Warning: {error}\n"
                    "  Using album details from ListenBrainz instead. Live albums, compilations and\n"
                    "  albums that are part of another one you own may show up this time."
                )
            raise

    def albums(self, mbids):
        """Look up release groups. Returns {mbid: Album}, without those that were not found."""
        wanted = {mbid: self.cache.get(ALBUM_CACHE, mbid) for mbid in mbids}
        found = {
            mbid: Album(**{**data, "secondary_types": tuple(data["secondary_types"])})
            for mbid, data in wanted.items()
            if data is not MISSING and data is not None
        }
        found.update(self._fetch([mbid for mbid, data in wanted.items() if data is MISSING]))
        return found

    def _fetch(self, mbids):
        found = {}
        for start in range(0, len(mbids), MUSICBRAINZ_BATCH):
            batch = mbids[start : start + MUSICBRAINZ_BATCH]
            try:
                data = self._get(
                    "release-group",
                    {"query": f"rgid:({' OR '.join(batch)})", "fmt": "json", "limit": 100},
                )
            except Unavailable:
                if not self.fallback:
                    raise
                found.update(self.fallback(batch))
                continue
            for group in (data or {}).get("release-groups", []):
                found[group["id"]] = Album(
                    mbid=group["id"],
                    title=group["title"],
                    artist="".join(
                        credit["name"] + (credit.get("joinphrase") or "")
                        for credit in group.get("artist-credit", [])
                    ),
                    year=(group.get("first-release-date") or "")[:4],
                    primary_type=group.get("primary-type") or "",
                    secondary_types=tuple(group.get("secondary-types") or ()),
                    official=_is_official(group.get("releases") or []),
                )
            # Unknown albums are stored as None, so they are not looked up on every run.
            self.cache.put(
                ALBUM_CACHE,
                {mbid: asdict(found[mbid]) if mbid in found else None for mbid in batch},
                ALBUM_DETAILS_DAYS,
            )
        return found

    def tracklists(self, album):
        """The track titles of every official version of an album, without duplicates."""
        cached = self.cache.get("tracklists", album.mbid)
        if cached is not MISSING:
            return cached
        try:
            data = self._get(
                "release",
                {
                    "release-group": album.mbid, "status": "official",
                    "inc": "recordings", "fmt": "json", "limit": 100,
                },
            )
        except Unavailable:
            if not self.fallback:
                raise
            return []
        versions = {
            tuple(
                track["title"]
                for medium in release.get("media") or []
                for track in medium.get("tracks") or []
            )
            for release in (data or {}).get("releases", [])
        }
        tracklists = sorted(list(version) for version in versions if version)
        self.cache.put("tracklists", {album.mbid: tracklists}, TRACKLISTS_DAYS)
        return tracklists


def _is_official(releases):
    """False if all releases are known to be bootlegs, promos or similar."""
    return not releases or any(r.get("status") in (None, "Official") for r in releases)


class Jellyfin:
    def __init__(self, http, url, api_key):
        self.http = http
        self.url = url.rstrip("/")
        self._auth = {"Authorization": f'MediaBrowser Token="{api_key}"'}

    def albums(self):
        return [
            _owned_album(item)
            for item in self._items(
                {"IncludeItemTypes": "MusicAlbum", "Fields": "ProviderIds", "SortBy": "SortName"}
            )
        ]

    def tracks(self, owned):
        """The track titles of an album."""
        if not owned.id:
            return []
        items = self._items({"IncludeItemTypes": "Audio", "ParentId": owned.id, "SortBy": "SortName"})
        return [item.get("Name") or "" for item in items]

    def _items(self, params):
        found = []
        start = 0
        while True:
            page = self.http.get(
                f"{self.url}/Items",
                params={
                    **params,
                    "Recursive": "true",
                    "StartIndex": start,
                    "Limit": JELLYFIN_PAGE,
                },
                headers=self._auth,
            )
            if not isinstance(page, dict) or "Items" not in page:
                raise ApiError("Jellyfin sent an unexpected answer. Check the url in the config.")
            items = page["Items"]
            found.extend(items)
            start += len(items)
            if not items or start >= page.get("TotalRecordCount", 0):
                return found


def _owned_album(item):
    artists = {artist["Name"] for artist in item.get("AlbumArtists") or [] if artist.get("Name")}
    if item.get("AlbumArtist"):
        artists.add(item["AlbumArtist"])
    return OwnedAlbum(
        title=item.get("Name") or "",
        artists=tuple(sorted(artists)),
        mbid=(item.get("ProviderIds") or {}).get("MusicBrainzReleaseGroup"),
        id=item.get("Id"),
    )
