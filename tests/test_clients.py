import json
import re
from datetime import date

import pytest
import requests

import musikrecommandation as app
from musikrecommandation.cache import DAY, MISSING, Cache
from musikrecommandation.clients import (
    ALBUM_CACHE, MAX_ATTEMPTS, ApiError, Http, Jellyfin, ListenBrainz, MusicBrainz,
)
from musikrecommandation.recommend import Album, OwnedAlbum


@pytest.fixture(autouse=True)
def cache_folder(tmp_path, monkeypatch):
    """Keep the tests away from the real cache and the real list of rejected albums."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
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


def test_all_played_albums_are_read_page_by_page():
    def page(*names):
        return reply({"payload": {"release_groups": list(names), "total_release_group_count": 3}})

    http = make_http([page("a", "b"), page("c")])
    assert ListenBrainz(http, "me", "secret").top_release_groups("month") == ["a", "b", "c"]
    assert [params["offset"] for _, params, _ in http.session.calls] == [0, 2]
    # A wrong total must not lead to endless requests.
    assert ListenBrainz(make_http([page("a"), page()]), "me", "secret").top_release_groups("month") == ["a"]


def test_only_the_top_artists_are_read():
    http = make_http([reply({"payload": {"artists": ["a"] * 100, "total_artist_count": 700}})])
    assert len(ListenBrainz(http, "me", "secret").top_artists("month")) == 100


def test_no_recommended_songs_yet():
    assert ListenBrainz(make_http([reply("", 204)]), "me", "secret").recommended_recordings() == {}


def test_albums_of_recordings_are_cached():
    http = make_http([
        reply({"a": {"release": {"release_group_mbid": "rg"}}, "b": {"release": {}}}),
        reply({"d": {"release": {"release_group_mbid": "other"}}}),
    ])
    client = ListenBrainz(http, "me", "secret")
    assert client.albums_of_recordings(["a", "b", "c"]) == {"a": "rg"}
    assert client.albums_of_recordings(["a", "b", "c", "d"]) == {"a": "rg", "d": "other"}
    assert [params["recording_mbids"] for _, params, _ in http.session.calls] == ["a,b,c", "d"]


def test_listenbrainz_stands_in_while_musicbrainz_is_busy():
    def server(url, params):
        if "musicbrainz.org" in url:
            return reply({}, 503)
        return reply({"a": {"artist": {"name": "Pur"}, "release_group": {
            "name": "Abenteuerland", "date": "1995-09-01", "type": "Album"}}, "b": {}})

    http, cache, warnings = make_http(server), Cache(), []
    client = MusicBrainz(http, cache, ListenBrainz(http, "me", "secret").album_details, warnings.append)
    expected = {"a": Album("a", "Abenteuerland", "Pur", "1995", "Album")}
    assert client.albums(["a", "b"]) == expected
    asked = len([url for url, _, _ in http.session.calls if "musicbrainz.org" in url])
    # MusicBrainz is left alone for the rest of the run, and the user is told once.
    assert client.albums(["a", "b"]) == expected and client.tracklists(expected["a"]) == []
    assert len([url for url, _, _ in http.session.calls if "musicbrainz.org" in url]) == asked
    assert len(warnings) == 1
    # Less precise details must not stay in the cache.
    assert cache.get(ALBUM_CACHE, "a") is MISSING and cache.get("tracklists", "a") is MISSING


def test_fallback_is_not_used_for_refused_requests():
    client = MusicBrainz(make_http([reply({}, 400)]), fallback=lambda mbids: {})
    with pytest.raises(ApiError, match="400"):
        client.albums(["a"])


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


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Runs the script against a fake server. broken: parts of addresses that answer with an error."""
    broken = set()

    def group(mbid, title, artist):
        return {"id": mbid, "title": title, "primary-type": "Album", "first-release-date": "1999-01-01",
                "artist-credit": [{"name": artist}]}

    groups = [
        group("have", "Have It", "Fav"), group("want", "Want [It]", "Fav"),
        group("inner", "Inner", "Fav"), group("fresh", "Fresh", "Fav"), group("more", "More", "Fav"),
        group("song", "Song Album", "Other"),
        group("minor", "Minor", "New"), group("hit", "Hit", "New")]

    def server(url, params):
        if any(part in url for part in broken):
            return reply({}, 500)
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
        if url.endswith("/user/me/fresh_releases"):
            return reply({"payload": {"releases": [
                {"release_group_mbid": mbid, "release_group_primary_type": "Album",
                 "release_date": "2026-12-01", "confidence": 1} for mbid in ("want", "fresh")]}})
        if url.endswith("/cf/recommendation/user/me/recording"):
            return reply({"payload": {"mbids": [
                {"recording_mbid": "s1", "score": 0.9}, {"recording_mbid": "s2", "score": 0.8}]}})
        if url.endswith("/metadata/recording/"):
            return reply({"s1": {"release": {"release_group_mbid": "fresh"}},
                          "s2": {"release": {"release_group_mbid": "song"}}})
        if url.endswith("/metadata/release_group/"):
            return reply({g["id"]: {
                "artist": {"name": g["artist-credit"][0]["name"]},
                "release_group": {"name": g["title"], "date": g["first-release-date"], "type": "Album"},
            } for g in groups if g["id"] in params["release_group_mbids"].split(",")})
        if url.endswith("/top-release-groups-for-artist/fav"):
            return reply([{"release_group_mbid": mbid, "total_listen_count": 1} for mbid in ("have", "want", "more")])
        if url.endswith("/top-release-groups-for-artist/new"):
            return reply([{"release_group_mbid": "minor", "total_listen_count": 1},
                          {"release_group_mbid": "hit", "total_listen_count": 8}])
        assert url == "https://musicbrainz.org/ws/2/release-group"
        return reply({"release-groups": [g for g in groups if g["id"] in params["query"]]})

    session = FakeSession(server)
    monkeypatch.setattr(app, "Http", lambda agent: Http(agent, session, lambda seconds: None))
    config = tmp_path / "config.toml"
    config.write_text(
        '[listenbrainz]\nusername = "me"\ntoken = "lbtoken"\n'
        '[jellyfin]\nurl = "http://jelly"\napi_key = "jfkey"\n[musicbrainz]\ncontact = "me@example.org"\n')

    def start(output, *options):
        session.calls.clear()
        app.main(["--config", str(config), "--output", str(output), *options])
        return list(session.calls)

    start.broken = broken
    return start


def titles(output):
    """The album titles below each heading."""
    sections = output.read_text().split("\n## ")[1:]
    return [re.findall(r"\*\* - \[(.*?)\]\(", section) for section in sections]


def test_whole_run(tmp_path, run, capsys):
    output = tmp_path / "out.md"
    first_run = run(output)

    printed = capsys.readouterr().out
    assert "Fav - Want [It] (1999)\n    3 listens" in printed
    assert "New - Hit (1999)\n    similar to Fav" in printed
    assert "Have It" not in printed and "Minor" not in printed
    assert "Inner" not in printed  # its only track is on "Have It"
    markdown = output.read_text()
    assert "- [ ] **Fav** - [Want \\[It\\]](https://musicbrainz.org/release-group/want) (1999): 3 listens" in markdown
    # "Want" and "Fresh" are candidates for several lists, but only appear in the first one.
    assert titles(output) == [["Want \\[It\\]"], ["Fresh"], ["More"], ["Song Album"], ["Hit"]]

    def requested_again(*options):
        calls = run(output, *options)
        assert output.read_text() == markdown
        return [url.rsplit("/", 1)[1] for url, _, _ in calls]

    markdown = markdown.replace("- [ ] **Fav**", "- [x] **Fav**")
    output.write_text(markdown)  # requested_again() checks that the tick stays
    assert requested_again() == ["Items", "artists", "release-groups", "Items", "fresh_releases", "recording"]
    assert len(requested_again("--refresh")) == len(first_run)

    for url, _, headers in first_run:
        assert headers["User-Agent"] == "musikrecommandation/0.1.0 ( me@example.org )"
        auth = headers.get("Authorization", "")
        assert ("lbtoken" in auth) == url.startswith("https://api.listenbrainz.org/")
        assert ("jfkey" in auth) == url.startswith("http://jelly/")


@pytest.mark.parametrize("broken, empty", [("fresh_releases", 1), ("cf/recommendation", 3), ("metadata/recording", 3)])
def test_extra_lists_may_fail(tmp_path, run, capsys, broken, empty):
    run.broken.add(broken)
    run(tmp_path / "out.md")
    assert "Warning: leaving this list empty" in capsys.readouterr().err
    found = titles(tmp_path / "out.md")
    assert found[empty] == [] and found[0] and found[2] and found[4] == ["Hit"]


def test_run_without_musicbrainz(tmp_path, run, capsys):
    output = tmp_path / "out.md"
    run.broken.add("musicbrainz.org")
    run(output)
    assert capsys.readouterr().err.count("Using album details from ListenBrainz") == 1
    # "Inner" is part of "Have It", which only MusicBrainz knows.
    assert titles(output) == [["Inner", "Want \\[It\\]"], ["Fresh"], ["More"], ["Song Album"], ["Hit"]]
    run.broken.clear()
    run(output)
    assert titles(output)[0] == ["Want \\[It\\]"]


@pytest.mark.parametrize("options", [[], ["--refresh"]])
def test_last_answers_are_used_while_listenbrainz_blocks(tmp_path, run, capsys, options):
    output = tmp_path / "out.md"
    run(output)
    before = output.read_text()
    run.broken.add("/user/me/")
    capsys.readouterr()
    run(output, *options)
    assert output.read_text() == before
    warnings = capsys.readouterr().err
    for name in ("top artists (month)", "played albums (month)", "new releases", "recommended songs"):
        assert f"Using your {name} from {date.today().isoformat()} instead." in warnings
    # Nothing is known about another period yet, and one period must not pass for another.
    with pytest.raises(SystemExit, match="HTTP 500"):
        run(output, "--range", "year")


def test_browser_check_uses_the_last_answer_of_the_same_user():
    def page():
        return reply("<!DOCTYPE html><title>Verifying your browser</title>")

    cache = Cache()
    http = make_http([reply({"payload": {"artists": ["a"]}}), page(), page()])
    assert ListenBrainz(http, "me", "secret", cache).top_artists("month") == ["a"]
    assert ListenBrainz(http, "me", "secret", cache).top_artists("month") == ["a"]
    with pytest.raises(ApiError, match="browser verification"):
        ListenBrainz(http, "you", "secret", cache).top_artists("month")


def test_rejected_albums_stay_away(tmp_path, run):
    output, other = tmp_path / "out.md", tmp_path / "other.md"
    run(output)
    output.write_text(re.sub(r"- \[ \](.*(Want|More))", r"- [-]\1", output.read_text()))
    for target, options in ((output, []), (output, ["--refresh"]), (other, [])):
        run(target, *options)
        assert titles(target) == [[], ["Fresh"], [], ["Song Album"], ["Hit"]]

    # Rejecting another one keeps the first two, and deleting a line undoes it.
    output.write_text(output.read_text().replace("- [ ] **New**", "- [-] **New**"))
    run(output)
    rejected = app.rejected_path()
    assert list(app.read_marks(rejected, "-")) == ["want", "more", "hit"]
    lines = rejected.read_text().splitlines()
    rejected.write_text("\n".join(line for line in lines if "/more)" not in line))
    run(output)
    assert titles(output)[2] == ["More"]
    # With the last line break gone, new lines must still go on their own line.
    output.write_text(output.read_text().replace("- [ ] **Other**", "- [-] **Other**"))
    run(output)
    assert list(app.read_marks(rejected, "-")) == ["want", "hit", "song"]


def test_album_rejected_during_the_run(tmp_path, run, monkeypatch):
    output = tmp_path / "out.md"
    run(output)
    collect = app.collect

    def slow_collect(*args, **kwargs):
        sections = collect(*args, **kwargs)
        output.write_text(output.read_text().replace("- [ ] **New**", "- [-] **New**"))
        return sections

    monkeypatch.setattr(app, "collect", slow_collect)
    run(output)
    assert titles(output)[4] == []
    assert list(app.read_marks(app.rejected_path(), "-")) == ["hit"]


def test_only_marked_albums_are_read(tmp_path):
    path = tmp_path / "list.md"
    assert app.read_marks(path, "xX") == {}
    link = "https://musicbrainz.org/release-group/"
    path.write_text(f"- [x] **A** - [One \\[1\\]]({link}a) (2000): 1 listen\n- [ ] **B** - [Two]({link}b)\n"
                    f"- [X] **C** - [Three]({link}c)\n- [x] something else\n[x]({link}d)\n"
                    f"- [-] **E** - [Five]({link}e) (2001): 2 listens\n")
    assert set(app.read_marks(path, "xX")) == {"a", "c"}
    assert app.read_marks(path, "-") == {"e": f"- [-] **E** - [Five]({link}e) (2001): 2 listens"}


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
