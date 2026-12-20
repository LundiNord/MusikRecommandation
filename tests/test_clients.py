import json

import pytest
import requests

import musikrecommandation as app
from musikrecommandation.cache import DAY, MISSING, Cache
from musikrecommandation.clients import MAX_ATTEMPTS, ApiError, Http, Jellyfin, ListenBrainz, MusicBrainz
from musikrecommandation.recommend import Album, OwnedAlbum


@pytest.fixture(autouse=True)
def cache_folder(tmp_path, monkeypatch):
    """Keep the tests away from the real cache."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "cache"


def reply(body=None, status=200, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
    response.encoding = "utf-8"
    response.headers.update(headers or {})
    return response


class FakeSession:
    """Answers with queued replies, or through a function of (url, params)."""

    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params or {}, headers))
        return self.replies(url, params or {}) if callable(self.replies) else self.replies.pop(0)


def make_http(replies, slept=None):
    return Http("test/1 ( me )", FakeSession(replies), (slept if slept is not None else []).append, lambda: 0)


def test_browser_check_is_reported_and_not_retried():
    http = make_http([reply("<!DOCTYPE html><title>Verifying your browser</title>")])
    with pytest.raises(ApiError, match="browser verification"):
        ListenBrainz(http, "me", "secret").top_artists("month")
    assert len(http.session.calls) == 1


def test_missing_statistics_suggest_another_range():
    with pytest.raises(ApiError, match="--range year"):
        ListenBrainz(make_http([reply("", 204)]), "me", "secret").top_artists("month")


def test_rate_limit_waits_and_retries():
    slept = []
    http = make_http([reply({}, 429, {"X-RateLimit-Reset-In": "7"}), reply({"ok": 1})], slept)
    assert http.get("https://example.org") == {"ok": 1}
    assert slept == [7]


def test_waits_grow_when_the_server_stays_busy():
    slept = []
    busy = [reply({}, 503, {"Retry-After": "1"}) for _ in range(3)]
    assert make_http([*busy, reply({"ok": 1})], slept).get("https://example.org") == {"ok": 1}
    assert slept == [2, 4, 8]


def test_rate_limit_gives_up():
    with pytest.raises(ApiError, match="429"):
        make_http([reply({}, 429)] * MAX_ATTEMPTS).get("https://example.org")


def test_requests_to_one_host_are_spaced():
    slept = []
    http = make_http(lambda url, params: reply({}), slept)
    for url in ("https://a.org/1", "https://b.org/1", "https://a.org/2"):
        http.get(url, interval=1)
    assert slept == [1]


def test_error_does_not_contain_the_token():
    with pytest.raises(ApiError) as error:
        ListenBrainz(make_http([reply({}, 401)]), "me", "secret").top_artists("month")
    assert "secret" not in str(error.value)


def test_jellyfin_reads_all_pages():
    items = [{"Name": f"Album {n}", "AlbumArtist": "A"} for n in range(3)]
    items[0]["ProviderIds"] = {"MusicBrainzReleaseGroup": "rg"}
    http = make_http([
        reply({"Items": items[:2], "TotalRecordCount": 3}),
        reply({"Items": items[2:], "TotalRecordCount": 3}),
    ])
    albums = Jellyfin(http, "http://jelly/", "key").albums()
    assert [a.title for a in albums] == ["Album 0", "Album 1", "Album 2"]
    assert albums[0].mbid == "rg"
    assert [params["StartIndex"] for _, params, _ in http.session.calls] == [0, 2]


def test_jellyfin_reads_tracks_of_an_album():
    http = make_http([reply({"Items": [{"Name": "One"}, {"Name": "Two"}], "TotalRecordCount": 2})])
    client = Jellyfin(http, "http://jelly", "key")
    assert client.tracks(OwnedAlbum("Album", ("A",), id="7")) == ["One", "Two"]
    assert http.session.calls[0][1]["ParentId"] == "7"
    assert client.tracks(OwnedAlbum("Album", ("A",))) == []


def test_tracklists_join_discs_and_are_cached():
    def release(*discs):
        return {"media": [{"tracks": [{"title": title} for title in disc]} for disc in discs]}

    http = make_http([reply({"releases": [release("ab", "c"), release("abc"), release("a"), {"media": [{}]}]})])
    client = MusicBrainz(http)
    album = Album("rg", "Title", "Artist")
    assert client.tracklists(album) == [["a"], ["a", "b", "c"]]
    assert client.tracklists(album) == [["a"], ["a", "b", "c"]]
    assert len(http.session.calls) == 1


def test_config_names_missing_settings(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[listenbrainz]\nusername = "me"\ntoken = " "\n[jellyfin]\nurl = "x"\napi_key = "y"\n')
    with pytest.raises(app.ConfigError) as error:
        app.load_config(path)
    assert "[listenbrainz] token" in str(error.value)
    assert "[musicbrainz] contact" in str(error.value)
    assert "username" not in str(error.value)


def test_whole_run(tmp_path, monkeypatch, capsys):
    def group(mbid, title, artist):
        return {"id": mbid, "title": title, "primary-type": "Album", "first-release-date": "1999-01-01",
                "artist-credit": [{"name": artist}]}

    def server(url, params):
        if url == "http://jelly/Items" and params.get("ParentId") == "1":
            return reply({"Items": [{"Name": "Inner Song"}, {"Name": "Bonus"}], "TotalRecordCount": 2})
        if url == "http://jelly/Items":
            return reply({"Items": [{"Id": "1", "Name": "Have It", "AlbumArtist": "Fav"}], "TotalRecordCount": 1})
        if url == "https://musicbrainz.org/ws/2/release":
            title = "Inner Song" if params["release-group"] == "inner" else "Other Song"
            return reply({"releases": [{"media": [{"tracks": [{"title": title}]}]}]})
        if url.endswith("/stats/user/me/artists"):
            return reply({"payload": {"artists": [{"artist_mbid": "fav", "artist_name": "Fav", "listen_count": 9}]}})
        if url.endswith("/stats/user/me/release-groups"):
            return reply({"payload": {"release_groups": [
                {"release_group_mbid": "have", "listen_count": 6}, {"release_group_mbid": "want", "listen_count": 3},
                {"release_group_mbid": "inner", "listen_count": 4}]}})
        if "similar-artists" in url:
            return reply([{"artist_mbid": "new", "name": "New", "score": 5}])
        if url.endswith("/top-release-groups-for-artist/new"):
            return reply([{"release_group_mbid": "minor", "total_listen_count": 1},
                          {"release_group_mbid": "hit", "total_listen_count": 8}])
        assert url == "https://musicbrainz.org/ws/2/release-group"
        return reply({"release-groups": [
            group("have", "Have It", "Fav"), group("want", "Want [It]", "Fav"),
            group("inner", "Inner", "Fav"),
            group("minor", "Minor", "New"), group("hit", "Hit", "New")]})

    session = FakeSession(server)
    monkeypatch.setattr(app, "Http", lambda agent: Http(agent, session, lambda seconds: None))
    config = tmp_path / "config.toml"
    config.write_text(
        '[listenbrainz]\nusername = "me"\ntoken = "lbtoken"\n'
        '[jellyfin]\nurl = "http://jelly"\napi_key = "jfkey"\n[musicbrainz]\ncontact = "me@example.org"\n')
    output = tmp_path / "out.md"
    app.main(["--config", str(config), "--output", str(output)])

    printed = capsys.readouterr().out
    assert "Fav - Want [It] (1999)\n    3 listens" in printed
    assert "New - Hit (1999)\n    similar to Fav" in printed
    assert "Have It" not in printed and "Minor" not in printed
    assert "Inner" not in printed  # its only track is on "Have It"
    markdown = output.read_text()
    assert "- [ ] **Fav** - [Want \\[It\\]](https://musicbrainz.org/release-group/want) (1999): 3 listens" in markdown
    assert "Hit" in markdown and "Have It" not in markdown

    def requested_again(*options):
        session.calls.clear()
        app.main(["--config", str(config), "--output", str(output), *options])
        assert output.read_text() == markdown
        return [url.rsplit("/", 1)[1] for url, _, _ in session.calls]

    first_run = list(session.calls)
    markdown = markdown.replace("- [ ] **Fav**", "- [x] **Fav**")
    output.write_text(markdown)  # requested_again() checks that the tick stays
    assert requested_again() == ["Items", "artists", "release-groups", "Items"]
    assert len(requested_again("--refresh")) == len(first_run)

    for url, _, headers in first_run:
        assert headers["User-Agent"] == "musikrecommandation/0.1.0 ( me@example.org )"
        auth = headers.get("Authorization", "")
        assert ("lbtoken" in auth) == url.startswith("https://api.listenbrainz.org/")
        assert ("jfkey" in auth) == url.startswith("http://jelly/")


def test_only_ticked_albums_are_read(tmp_path):
    path = tmp_path / "list.md"
    assert app.read_ticks(path) == set()
    link = "https://musicbrainz.org/release-group/"
    path.write_text(f"- [x] **A** - [One \\[1\\]]({link}a) (2000): 1 listen\n- [ ] **B** - [Two]({link}b)\n"
                    f"- [X] **C** - [Three]({link}c)\n- [x] something else\n[x]({link}d)\n")
    assert app.read_ticks(path) == {"a", "c"}


def test_cache_expires_and_survives_a_restart(tmp_path):
    now = [0]
    path = tmp_path / "sub" / "cache.sqlite"
    cache = Cache(path, clock=lambda: now[0])
    cache.put("kind", {"full": [1], "empty": [], "none": None}, days=30)
    cache = Cache(path, clock=lambda: now[0])
    assert [cache.get("kind", key) for key in ("full", "empty", "none")] == [[1], [], None]
    assert cache.get("other", "full") is MISSING
    now[0] = 4 * DAY
    assert cache.get("kind", "full") == [1]
    assert cache.get("kind", "empty") is MISSING and cache.get("kind", "none") is MISSING
    now[0] = 30 * DAY
    assert cache.get("kind", "full") is MISSING


def test_refresh_keeps_old_entries_for_later_runs(tmp_path):
    path = tmp_path / "cache.sqlite"
    Cache(path).put("kind", {"a": [1], "b": [2]}, days=1)
    refreshing = Cache(path, refresh=True)
    assert refreshing.get("kind", "a") is MISSING
    refreshing.put("kind", {"a": [3]}, days=1)
    assert refreshing.get("kind", "a") == [3]
    assert Cache(path).get("kind", "b") == [2]


def test_musicbrainz_only_asks_for_unknown_albums():
    def group(mbid):
        return {"id": mbid, "title": mbid, "primary-type": "Album", "secondary-types": ["Live"]}

    cache = Cache()
    http = make_http([reply({"release-groups": [group("a")]}), reply({"release-groups": [group("b")]})])
    first = MusicBrainz(http, cache).albums(["a", "gone"])
    second = MusicBrainz(http, cache).albums(["a", "gone", "b"])
    assert set(first) == {"a"} and set(second) == {"a", "b"}
    assert second["a"] == first["a"]
    assert http.session.calls[1][1]["query"] == "rgid:(b)"


def test_browser_check_is_never_cached():
    cache = Cache()
    http = make_http([
        reply("<!DOCTYPE html><title>Verifying your browser</title>"),
        reply([{"release_group_mbid": "a", "total_listen_count": 1}]),
    ])
    client = ListenBrainz(http, "me", "secret", cache)
    with pytest.raises(ApiError):
        client.popular_release_groups("artist")
    assert client.popular_release_groups("artist") == ["a"]


def test_broken_cache_file_does_not_stop_the_script(cache_folder, capsys):
    path = cache_folder / "musikrecommandation" / "cache-v1.sqlite"
    path.parent.mkdir(parents=True)
    path.write_text("this is not a database, just some text that is long enough to be read")
    app.open_cache(refresh=False).put("kind", {"a": 1}, days=1)
    assert "continuing without the cache" in capsys.readouterr().err


@pytest.mark.parametrize("statuses, wanted", [
    (["Bootleg"], False), (["Bootleg", "Promotion"], False),
    (["Bootleg", "Official"], True), (["Bootleg", None], True), ([], True),
])
def test_bootlegs_are_not_worth_buying(statuses, wanted):
    group = {"id": "a", "title": "Complete Unplugged", "primary-type": "Album",
             "releases": [{"status": status} if status else {} for status in statuses]}
    client = MusicBrainz(make_http([reply({"release-groups": [group]})]))
    assert client.albums(["a"])["a"].worth_buying is wanted
    assert client.albums(["a"])["a"].worth_buying is wanted  # from the cache
